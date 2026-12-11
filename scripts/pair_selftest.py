#!/usr/bin/env python3
"""Exercise the public pair commands using temporary schema-v1 campaigns."""
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAIR = ROOT / "scripts/pair.py"
ARMS = ("litert-lm-gpu", "llama.cpp-gpu")


def write(path, value):
    path.write_text(json.dumps(value, indent=2))


def pin(directory, spec, content, path_key="path", hash_key="sha256"):
    data = json.dumps(content, sort_keys=True).encode()
    sha = hashlib.sha256(data).hexdigest()
    path = directory / (sha + ".json")
    path.write_bytes(data)
    spec.update({path_key: path.name, hash_key: sha})


def pin_score(directory, spec, model_sha, **overrides):
    content = {"score": spec["score"], "n": spec["n"], "yardstick": "fixture-greedy", "model_sha256": model_sha}
    pin(directory, spec, dict(content, **overrides))


def fixture(directory):
    pair = json.loads((ROOT / "pairs/example.pair.json").read_text())
    for arm, runtime in zip(pair["arms"], ARMS):
        for mapping in (pair["bits"], pair["accuracy"]["arms"]):
            mapping[runtime] = mapping.pop(arm["runtime"])
        arm["runtime"] = runtime
        pin_score(directory, pair["accuracy"]["arms"][runtime], arm["file"]["sha256"])
    pin_score(directory, pair["accuracy"]["reference"], "c" * 64)
    pair["device"] = {"modelIdentifier": "fixture", "serial_key": "PAIR_TEST_SERIAL"}
    pair["basis"].update(cooldown_s=0, max_gap_s=300)
    records, logs = [], []
    pins = {}
    for i in range(6):
        side = i % 2
        arm = pair["arms"][side]
        name = ARMS[side]
        engine = arm["version"]["fixed"]
        sha = ("a", "b")[side] * 64
        key = ("litert_lm_advanced_main_sha256", "llama_bench_sha256")[side]
        pins[name.removesuffix("-gpu")] = {engine: {key: sha, "engine_version": engine}}
        file = arm["file"]
        bits = pair["bits"][name]["groups"].copy()
        quality = {"reference_model_sha256": "c" * 64, "yardstick": "fixture-greedy", "score": 2, "n": 3}
        record = {"schemaVersion": 1, "runtime": name, "id": f"trial-{i}",
                  "timestamp": f"2026-01-01T00:0{i}:10Z", "task": "native-benchmark-1024x256",
                  "device": {"modelIdentifier": "fixture", "serial": "fixture", "batteryState": "unplugged"},
                  "model": {"id": "fixture/model", "quantization": "fixture", "file": file["name"],
                            "sha256": file["sha256"], "bytes": 64, "bits": bits},
                  "engineVersion": engine, "engineArtifact": sha, "accuracy": quality,
                  "provenance": {"modelShaSource": "device", "rawLog": f"trial-{i}.log"},
                  "metrics": {"promptTokenCount": 1024, "generatedTokenCount": 256, "firstEver": False,
                              "coldRun": False, "initialThermalState": "nominal", "finalThermalState": "nominal",
                              "decodeTokensPerSecond": (1.014, 1.005)[side], "promptTokensPerSecond": (1234, 617)[side]},
                  "conditions": {"engineBuild": engine, "engineCommand": "engine --benchmark",
                                 "contextTokens": 2048, "inputKind": "synthetic", "sampler": "greedy",
                                 "chatTemplate": "bare", "thinking": False, "elapsedSeconds": 4,
                                 "deviceReservation": {"startedAt": "2026-01-01T00:00:00Z",
                                                "endedAt": "2026-01-01T01:00:00Z"},
                                 "cpuMaxFreqMHz": {"policy0": {"min": 200, "hw": 200}}}}
        records.append(record)
        if side:
            tests = [{"n_prompt": p, "n_gen": n, "n_depth": d, "devices": "GPUOpenCL",
                      "backends": "OpenCL,HTP", "n_gpu_layers": 99} for p, n, d in ((1024, 0, 0), (0, 256, 1024))]
            log = json.dumps(tests)
        else:
            log = ("Choose backend: gpu\nDynamically loaded GPU accelerator(libLiteRtClGlAccelerator.so) registered.\n"
                   "BenchmarkInfo:\nPrefill Turn 1: Processed 1024 tokens\nDecode Turn 1: Processed 256 tokens\n")
        logs.append(log + f"\ntrial {i}\n")
    write(directory / "pins.json", pins)
    return pair, records, logs


def execute(*argv, rc=0):
    proc = subprocess.run([sys.executable, *map(str, argv)], capture_output=True, text=True,
                          env=dict(os.environ, PAIR_TEST_SERIAL="fixture"))
    output = (proc.stdout + proc.stderr).strip()
    print(f"exit {proc.returncode}  {output}", flush=True)
    assert proc.returncode == rc, (argv, output)
    return output


def run_tests(tmp):
    base, original, raw = fixture(tmp)
    campaign = tmp / "campaign"
    campaign.mkdir()
    path, report, out = tmp / "test.pair.json", tmp / "check.json", tmp / "table"
    args = [path, campaign, "--pins", tmp / "pins.json"]

    def files(pair, records, logs, target=campaign):
        write(path, pair)
        for i, (r, log) in enumerate(zip(records, logs)):
            write(target / f"trial-{i}.json", r)
            (target / f"trial-{i}.log").write_text(log)

    def check(expected, pair=None, records=None, logs=None, field=None):
        files(base if pair is None else pair, original if records is None else records, raw if logs is None else logs)
        execute(PAIR, "check", *args, "--json", report, rc=int(bool(expected)))
        result = json.loads(report.read_text())
        assert result["blocked"] == sorted(expected), result["verdict"]
        if expected:
            diag = result.pop("diagnostic_not_quotable")
            assert "checks" not in result and "records" not in result and not result["values"]
            result.update(diag)
        if field:
            failures = {e["field"] for entries in result["checks"].values() for e in entries
                        if e["status"] in ("MISMATCH", "UNWITNESSED") and not e.get("accepted")}
            assert failures == {field}, failures
            print("isolated:", field)
        return result

    check([])
    newest = copy.deepcopy(base)
    for arm in newest["arms"]:
        arm["version"] = "newest-release"
    check([], pair=newest)
    p = copy.deepcopy(base)
    recs = copy.deepcopy(original)
    spec = p["bits"][ARMS[0]]
    manifest = {"groups": spec.pop("groups"), "source": spec["source"], "model_sha256": recs[0]["model"]["sha256"]}
    pin(tmp, spec, manifest, "manifest", "manifest_sha256")
    for r in recs[::2]:
        del r["model"]["bits"]
    check([], pair=p, records=recs)
    legacy = copy.deepcopy(p)
    legacy_manifest = dict(manifest)
    legacy_manifest["sha256"] = legacy_manifest.pop("model_sha256")
    pin(tmp, legacy["bits"][ARMS[0]], legacy_manifest, "manifest", "manifest_sha256")
    check([], pair=legacy, records=recs)
    for change in ({"manifest_sha256": None}, {"manifest_sha256": "b" * 64}, {"manifest": "absent.json"}):
        mutant = copy.deepcopy(p)
        mutant["bits"][ARMS[0]].update(change)
        check(["UNWITNESSED:bits-unmatched"], pair=mutant, records=recs)
    pin(tmp, spec, dict(manifest, model_sha256="f" * 64), "manifest", "manifest_sha256")
    check(["UNWITNESSED:bits-unmatched"], pair=p, records=recs, field="model.bits or pinned model manifest")
    manifest["groups"]["text_decoder_blocks"] = 8
    pin(tmp, spec, manifest, "manifest", "manifest_sha256")
    check(["MISMATCH:bits-unmatched"], pair=p, records=recs,
          field=f"declared tensor group text_decoder_blocks ({ARMS[0]} / {ARMS[1]})")
    check([])
    execute(ROOT / "bench", "pair", "table", *args, "--out", out)
    execute(ROOT / "bench", "--", "pair", "check", *args)
    provenance = out / "provenance.json"
    prov = json.loads(provenance.read_text())
    assert prov["row_kind"] == "synthetic-protocol"
    assert "internal, one sitting" in (out / "TABLE.md").read_text()
    assert len(prov["values"]) == 6
    assert all(v["records"] and all(hashlib.sha256((campaign / r["path"]).read_bytes()).hexdigest() == r["sha256"]
                                   for r in v["records"]) for v in prov["values"])
    assert [v["printed"] for v in prov["values"] if v["metric"] == "decode"] == ["1.01", "1.01", "1.01x"]
    print((out / "TABLE.md").read_text())
    execute(PAIR, "quote-check", out / "TABLE.md", provenance)
    draft = tmp / "draft.md"
    draft.write_text("On 2026-01-01, b99999-snapdragon: 1,234.00 tok/s, 1.01 times at 1,024 tokens.")
    execute(PAIR, "quote-check", draft, provenance, "--allow", "1024", "2026-01-01", "b99999-snapdragon")
    assert "real-text provenance" in execute(PAIR, "quote-check", draft, provenance, "--allow", "1024", "2026-01-01", "b99999-snapdragon",
                                             "--claim", "real-text", rc=1)
    draft.write_text("12,345.6 and 1.01% and 1.00x and 1024.7 and -1.01 tok/s and 1024 tok/s.")
    rejected = execute(PAIR, "quote-check", draft, provenance, "--allow", "1024", rc=1)
    assert all("untraced: " + value in rejected.splitlines() for value in ("12,345.6", "1.01%", "1.00x", "1024.7", "-1.01 tok/s", "1024 tok/s"))

    for slug, block, key, value in [
        ("tokens-off", "metrics", "promptTokenCount", 1098), ("context-off", "conditions", "contextTokens", 4096),
        ("input-off", "conditions", "inputKind", "prompt"),
        ("failed-run", "conditions", "exitCode", 1),
        ("regime-mixed", "metrics", "coldRun", True), ("spread", "metrics", "decodeTokensPerSecond", 50),
        ("power", "device", "batteryState", "charging"), ("bits-unmatched", "model", "bits", {"text_decoder_blocks": 8}),
        ("device-off", "device", "modelIdentifier", "other"), ("out-of-band", "conditions", "deviceReservation",
            {"startedAt": "2026-01-02T00:00:00Z", "endedAt": "2026-01-02T01:00:00Z"})]:
        recs = copy.deepcopy(original)
        for r in recs[::2] if slug == "regime-mixed" else recs[:1]:
            r[block][key] = value
        check(["MISMATCH:" + slug], records=recs, field={
            "regime-mixed": "regime per run", "bits-unmatched": "model.bits or manifest groups.text_decoder_blocks",
            "failed-run": "conditions.exitCode"}.get(slug))

    recs = copy.deepcopy(original)
    p = copy.deepcopy(base)
    p["arms"][0]["file"]["sha256"] = "e" * 64
    check(["MISMATCH:file-sha"], pair=p, field="model.sha256")
    recs[0]["engineVersion"] = "v7.0.0"
    check(["MISMATCH:engine-off"], records=recs)
    logs = raw.copy()
    logs[1] = logs[1].replace("GPUOpenCL", "HTP0")
    check(["MISMATCH:backend-off"], logs=logs)
    partial = json.loads(logs[1].splitlines()[0])
    partial[0]["n_gpu_layers"] = "unrecorded"
    logs[1] = json.dumps(partial)
    check(["MISMATCH:backend-off", "UNWITNESSED:backend-off"], logs=logs)
    logs[1] = raw[1].replace('"n_depth": 1024', '"n_depth": 0')
    check(["MISMATCH:tokens-off"], logs=logs)
    logs[1] = logs[1].replace('"n_depth": 0', '"n_depth": null', 1)
    check(["MISMATCH:tokens-off", "UNWITNESSED:tokens-off"], logs=logs)
    recs = copy.deepcopy(original)
    for i, r in enumerate(recs[::2] + recs[1::2]):
        r["timestamp"] = original[i]["timestamp"]
    check(["MISMATCH:not-one-sitting"], records=recs)
    recs = copy.deepcopy(original)
    recs[1]["conditions"]["elapsedSeconds"] = 62
    check(["MISMATCH:overlap"], records=recs)
    p = copy.deepcopy(base)
    del p["accuracy"]["arms"][ARMS[1]]
    check(["UNWITNESSED:accuracy-missing"], pair=p)
    p = copy.deepcopy(base)
    p["accuracy"]["arms"][ARMS[1]]["score"] = 1
    recs = copy.deepcopy(original)
    for r in recs[1::2]:
        r["accuracy"]["score"] = 1
    pin_score(tmp, p["accuracy"]["arms"][ARMS[1]], p["arms"][1]["file"]["sha256"])
    check(["MISMATCH:accuracy-apart"], pair=p, records=recs, field="reference score minus arm score")
    # Same fall on a registered accelerator arm and on a non-exempt runtime.
    recs = copy.deepcopy(original)
    recs[1]["conditions"].update(cpuMaxFreqMHz={"policy0": {"min": 100, "hw": 200}},
                                 protocolFlags=["cpu-capped"])
    check([], records=recs)
    p = copy.deepcopy(base)
    p["arms"][1]["runtime"] = "llama.cpp"
    for mapping in (p["bits"], p["accuracy"]["arms"]):
        mapping["llama.cpp"] = mapping.pop(ARMS[1])
    for r in recs[1::2]:
        r["runtime"] = "llama.cpp"
    check(["MISMATCH:capped"], pair=p, records=recs)

    prompt = copy.deepcopy(base)
    (tmp / "sample.txt").write_text("fixture prompt")
    prompt_sha = hashlib.sha256((tmp / "sample.txt").read_bytes()).hexdigest()
    prompt["basis"]["input"] = {"kind": "prompt", "sha256": prompt_sha, "file": "sample.txt"}
    recs = copy.deepcopy(original)
    for r in recs:
        r["conditions"].update(inputKind="prompt", textCheck={"status": "PASS"}, engineCommand="engine --prompt")
        r["provenance"].update(promptSha256=prompt_sha, promptFile="sample.txt")
    prompt_logs = [("load: using device GPUOpenCL (fixture)\nload: OpenCL model buffer size = 10 MiB\n"
                    "load: offloaded 4/4 layers to GPU" if i % 2 else log.split("BenchmarkInfo:")[0])
                   + f"\ntrial {i}" for i, log in enumerate(raw)]
    check([], pair=prompt, records=recs, logs=prompt_logs)
    check(["MISMATCH:input-off"], pair=prompt, records=recs)
    for key, value, slug, field in (("thinking", True, "template-off", "conditions.thinking"),
                                   ("chatTemplate", "other", "template-off", "conditions.chatTemplate"),
                                   ("sampler", "random", "sampler-off", "conditions.sampler"),
                                   ("textCheck", {"status": "FAIL"}, "text-off", "conditions.textCheck.status")):
        mutant = copy.deepcopy(recs)
        mutant[0]["conditions"][key] = value
        check(["MISMATCH:" + slug], pair=prompt, records=mutant, logs=prompt_logs, field=field)
    for key, value in (("promptFile", "other.txt"), ("promptSha256", "e" * 64)):
        mutant = copy.deepcopy(recs)
        mutant[0]["provenance"][key] = value
        check(["MISMATCH:input-digest"], pair=prompt, records=mutant, logs=prompt_logs, field="provenance." + key)
    recs[0]["conditions"]["sampler"] = "random"
    del recs[1]["conditions"]["sampler"]
    check(["MISMATCH:sampler-off", "UNWITNESSED:sampler-off"], pair=prompt, records=recs, logs=prompt_logs)

    recs = copy.deepcopy(original)
    for i, value in enumerate(("engine-default", "llama-bench-managed", "n/a (native)", "unrecorded")):
        recs[i]["conditions"]["contextTokens"] = value
    check(["UNWITNESSED:context-off"], records=recs)

    recs = copy.deepcopy(original)
    for r in recs:
        r["device"]["batteryState"] = "charging"
        del r["metrics"]["firstEver"]
        r["conditions"].update(sampler="engine-default", textCheck={"status": "FAIL"})
    result = check([], records=recs)
    assert result["findings"] == sorted("N/A:" + s for s in ("template-off", "sampler-off", "input-digest", "text-off"))
    execute(PAIR, "table", *args, "--out", out)
    assert "charging" in (out / "TABLE.md").read_text()
    recs[1]["metrics"]["finalThermalState"] = "serious"
    check(["MISMATCH:power"], records=recs)
    p = copy.deepcopy(base)
    p["bits"][ARMS[0]]["groups"]["output"] = 8
    recs = copy.deepcopy(original)
    for r in recs[::2]:
        r["model"]["bits"]["output"] = 8
    result = check(["UNWITNESSED:bits-unmatched"], pair=p, records=recs)
    assert any("output" in e["field"] for e in result["checks"]["bits-unmatched"] if e["status"] == "UNWITNESSED")

    p = copy.deepcopy(base)
    p["accuracy"]["arms"][ARMS[1]]["score"] = 3
    recs = copy.deepcopy(original)
    for r in recs[1::2]:
        r["accuracy"]["score"] = 3
    pin_score(tmp, p["accuracy"]["arms"][ARMS[1]], p["arms"][1]["file"]["sha256"])
    check([], pair=p, records=recs)
    p["accuracy"]["arms"][ARMS[1]]["yardstick"] = "different-questions"
    for r in recs[1::2]:
        r["accuracy"]["yardstick"] = "different-questions"
    pin_score(tmp, p["accuracy"]["arms"][ARMS[1]], p["arms"][1]["file"]["sha256"], yardstick="different-questions")
    check(["MISMATCH:accuracy-apart"], pair=p, records=recs, field="score file yardstick")
    for field in ("reference", "max_loss"):
        p = copy.deepcopy(base)
        p["accuracy"][field] = None
        check(["UNWITNESSED:accuracy-limit"], pair=p)

    p = copy.deepcopy(base)
    recs = copy.deepcopy(original)
    slug = "context-off"
    del recs[1]["conditions"]["contextTokens"]
    recs[0]["conditions"]["contextTokens"] = 4096
    mark = {"slug": slug, "arm": ARMS[1], "file_sha256": base["arms"][1]["file"]["sha256"],
            "audience": "internal", "expires": "9999-12-31", "reason": "Missing context record.", "decided_by": "test"}
    other = dict(mark, arm=ARMS[0], file_sha256=base["arms"][0]["file"]["sha256"])
    p["accepted"] = [mark, other]
    check(["MISMATCH:context-off"], pair=p, records=recs)
    execute(PAIR, "table", *args, "--out", out, rc=1)
    assert not json.loads(provenance.read_text())["values"] and "tok/s" not in (out / "TABLE.md").read_text()
    recs[0]["conditions"]["contextTokens"] = 2048
    check([], pair=p, records=recs)
    execute(PAIR, "table", *args, "--out", out)
    assert mark["reason"] in (out / "TABLE.md").read_text()
    for change, reason in (({"expires": "2000-01-01"}, "expired"), ({"audience": "public"}, "different audience"),
                           ({"file_sha256": "e" * 64}, "SHA-256"), (other, "no eligible")):
        p["accepted"] = [dict(mark, **change)]
        result = check(["UNWITNESSED:context-off"], pair=p, records=recs)
        assert reason in result["ignored"][0]
    p["accepted"] = [mark, dict(other, slug="spread")]
    recs[0]["metrics"].pop("promptTokensPerSecond")
    check(["UNWITNESSED:spread"], pair=p, records=recs)
    p.update(held=True, held_reason="Fixture hold.")
    files(p, recs, raw)
    execute(PAIR, "table", *args, "--out", out, rc=1)
    assert not json.loads(provenance.read_text())["values"] and (out / "TABLE.md").read_text().endswith("| HELD |\n")

    second = tmp / "another-campaign"
    second.mkdir()
    two = [path, campaign, second, "--pins", tmp / "pins.json"]
    p = copy.deepcopy(base)
    for audience in ("team", "public"):
        p["audience"] = audience
        check(["UNWITNESSED:one-sitting-only"], pair=p)
    files(p, original, raw, second)
    assert "MISMATCH:not-one-sitting" in execute(PAIR, "check", *two, rc=1)
    later = json.loads(json.dumps(original).replace("2026-01-01", "2026-01-02"))
    later_logs = [log + "\nlater capture" for log in raw]
    for r in later:
        r["id"] += "-later"
        r["metrics"]["promptTokensPerSecond"] *= 1.02
    files(p, later, later_logs, second)
    execute(PAIR, "check", *two)
    execute(PAIR, "table", *two, "--out", out)
    prov = json.loads(provenance.read_text())
    assert len(prov["values"]) == 18
    assert {v["cohort"] for v in prov["values"]} == {"Sitting 1", "Sitting 2", "Pooled"}
    pooled = next(v for v in prov["values"] if (v["cohort"], v["arm"], v["metric"]) == ("Pooled", ARMS[0], "prefill"))
    assert pooled["printed"] == "1246.34" and {r["sitting"] for r in pooled["records"]} == {1, 2}
    execute(PAIR, "quote-check", out / "TABLE.md", provenance, "--claim", "protocol")
    later[0]["metrics"]["initialThermalState"] = "serious"
    files(p, later, later_logs, second)
    assert "MISMATCH:power" in execute(PAIR, "table", *two, "--out", out, rc=1)
    assert not json.loads(provenance.read_text())["values"]
    later[0]["metrics"]["initialThermalState"] = "nominal"
    p["basis"]["sitting_tolerance_pct"] = None
    files(p, later, later_logs, second)
    assert "UNWITNESSED:sittings-apart" in execute(PAIR, "check", *two, rc=1)
    p["basis"]["sitting_tolerance_pct"] = 5
    for r in later[::2]:
        r["metrics"]["promptTokensPerSecond"] *= 2
    files(p, later, later_logs, second)
    assert "MISMATCH:sittings-apart" in execute(PAIR, "table", *two, "--out", out, rc=1)
    assert not json.loads(provenance.read_text())["values"]
    print("Testing partial raw-log evidence and file-bound acceptances")
    for broken in ("null", '{"n_prompt":'):
        tests = json.loads(raw[1].splitlines()[0])
        tests[0]["n_prompt"] = 1098
        logs = raw.copy()
        logs[1] = "[" + json.dumps(tests[0]) + ", " + broken + "]"
        p = copy.deepcopy(base)
        p["accepted"] = [dict(mark, slug=slug) for slug in ("tokens-off", "backend-off")]
        result = check(["MISMATCH:tokens-off", "UNWITNESSED:tokens-off"], pair=p, logs=logs)
        entries = result["checks"]["tokens-off"]
        assert any(e["value"] == 1098 and e["status"] == "MISMATCH" for e in entries)
        assert not any(m["slug"] == "tokens-off" for m in result["marks"])
    for block, key, value in (("device", "batteryState", 42), ("device", "batteryState", "unclassified"),
                               ("metrics", "initialThermalState", "unclassified"),
                               ("metrics", "finalThermalState", ["nominal"])):
        recs = copy.deepcopy(original)
        for r in recs:
            r[block][key] = value
        check(["UNWITNESSED:power"], records=recs, field=block + "." + key)
    for block, key, value in (("device", "batteryState", float("nan")),
                               ("metrics", "decodeTokensPerSecond", float("inf"))):
        recs = copy.deepcopy(original)
        for r in recs:
            r[block][key] = value
        files(base, recs, raw)
        assert "invalid-input" in execute(PAIR, "table", *args, "--out", out, rc=1)
    recs = copy.deepcopy(original)
    recs[0]["conditions"] = None
    files(base, recs, raw)
    assert "invalid-input" in execute(PAIR, "check", *args, rc=1)

    print("Testing the exact spread boundary")
    recs = copy.deepcopy(original)
    for r in recs[::2]:
        r["metrics"]["decodeTokensPerSecond"] = 20
    recs[4]["metrics"]["decodeTokensPerSecond"] = 21
    check([], records=recs)
    trial = campaign / "trial-4.json"
    trial.write_text(trial.read_text().replace('"decodeTokensPerSecond": 21,',
                                                '"decodeTokensPerSecond": 21.000000000000000001,'))
    assert execute(PAIR, "check", *args, rc=1).splitlines()[0] == "NO NUMBER (MISMATCH:spread)"

    print("Testing blocked output and free text")
    recs = copy.deepcopy(original)
    del recs[1]["conditions"]["contextTokens"]
    recs[0]["conditions"]["contextTokens"] = 4096
    for key in ("reason", "decided_by"):
        p = copy.deepcopy(base)
        p["accepted"] = [dict(mark, **{key: "Earlier value 888 tok/s and 2.5x."})]
        result = check(["MISMATCH:context-off", "UNWITNESSED:context-off"], pair=p, records=recs)
        assert "unsafe decision text" in result["ignored"][0]
        output = execute(PAIR, "table", *args, "--out", out, rc=1)
        for content in (output, report.read_text(), (out / "TABLE.md").read_text(), provenance.read_text()):
            assert "Earlier value" not in content
    p["accepted"] = [dict(mark, reason="Reviewed on 2026-01-01.", decided_by="reviewer")]
    result = check(["MISMATCH:context-off"], pair=p, records=recs)
    output = execute(PAIR, "table", *args, "--out", out, rc=1)
    assert all("Reviewed on 2026-01-01." in text and "reviewer" in text
               for text in (output, (out / "TABLE.md").read_text()))
    assert json.loads(provenance.read_text())["values"] == []
    draft.write_text("1234 tok/s")
    for source in (provenance, report):
        assert "untraced: 1234" in execute(PAIR, "quote-check", draft, source, rc=1)

    print("Testing strict definitions")
    files(base, original, raw)
    for extra in ("unknown", "accepted_unwitnessed"):
        write(path, dict(base, **{extra: []}))
        assert "invalid-input" in execute(PAIR, "check", *args, rc=1)
    p = copy.deepcopy(base)
    p["arms"][0]["file"]["other"] = True
    write(path, p)
    assert "invalid-input" in execute(PAIR, "check", *args, rc=1)
    path.write_text(json.dumps(base).replace('"held": false', '"held": true, "held": false'))
    assert "repeated JSON key" in execute(PAIR, "check", *args, rc=1)

    print("Testing foreign and duplicate records")
    foreign = campaign / "extra.json"
    write(foreign, dict(original[0], runtime="third-engine"))
    check(["MISMATCH:foreign-record"], field="runtime")
    check([], pair=dict(base, ignore_runtimes={"third-engine": "Captured separately."}))
    foreign.unlink()
    logs = raw.copy()
    logs[2] = raw[0]
    check(["MISMATCH:duplicate-run"], logs=logs, field="raw log sha256")
    files(base, original, raw)
    rows = [campaign / f"trial-{i}.json" for i in (0, 1)]
    jsonl = campaign / "combined.jsonl"
    lines = [json.dumps(json.loads(row.read_bytes())).encode() for row in rows]
    jsonl.write_bytes(b"\n".join(lines) + b"\n")
    for row in rows:
        row.unlink()
    execute(PAIR, "check", *args, "--json", report)
    refs = [r for r in json.loads(report.read_text())["records"] if r["path"] == jsonl.name]
    assert [r["record_sha256"] for r in refs] == [hashlib.sha256(line).hexdigest() for line in lines]
    assert all(r["sha256"] == hashlib.sha256(jsonl.read_bytes()).hexdigest() for r in refs)
    jsonl.unlink()
    # Exact copies necessarily also repeat timestamps if those exist. Feed
    # each identity alone to the same checker used across campaign directories.
    from pair import Audit, Run, check_duplicates
    for separate in (False, True):
        for field in ("runtime and timestamp", "record sha256", "raw log sha256", "run id"):
            data = {"runtime": ARMS[0]}
            if field == "runtime and timestamp":
                data["timestamp"] = original[0]["timestamp"]
            if field == "run id":
                data["id"] = "same"
            a = Run(data, "a", "one", "", "a.log", "first", 1)
            b = Run(data.copy(), "b", "one" if field == "record sha256" else "two",
                    "", "b.log", "first" if field == "raw log sha256" else "second", 2 if separate else 1)
            audit = Audit()
            check_duplicates(audit, [[a], [b]] if separate else [[a, b]])
            assert [(e["field"], e["status"]) for e in audit.checks["duplicate-run"]] == [(field, "MISMATCH")]
            print("isolated duplicate:", field, "across" if separate else "within")

    print("Testing independent accuracy and release witnesses")
    for ref in (True, False):
        for change in ("missing path", "missing hash", "wrong hash", "wrong model", "missing yardstick", "bad JSON"):
            p = copy.deepcopy(base)
            spec = p["accuracy"]["reference"] if ref else p["accuracy"]["arms"][ARMS[1]]
            if change == "missing path":
                spec["path"] = None
            elif change in ("missing hash", "wrong hash"):
                spec["sha256"] = None if change == "missing hash" else "e" * 64
            elif change == "bad JSON":
                (tmp / "bad-score.json").write_bytes(b"{")
                spec.update(path="bad-score.json", sha256=hashlib.sha256(b"{").hexdigest())
            else:
                content = json.loads((tmp / spec["path"]).read_text())
                if change == "wrong model":
                    content["model_sha256"] = "e" * 64
                else:
                    del content["yardstick"]
                pin(tmp, spec, content)
            check(["UNWITNESSED:accuracy-limit" if ref else "UNWITNESSED:accuracy-missing"], pair=p,
                  field="reference score file" if ref else "arm score file")
    pins_path = tmp / "pins.json"
    pins_text = pins_path.read_text()
    pins = json.loads(pins_text)
    del pins["llama.cpp"][base["arms"][1]["version"]["fixed"]]["engine_version"]
    write(pins_path, pins)
    check(["UNWITNESSED:engine-off"], field="registry release")
    pins_path.write_text(pins_text)

    print("Testing acceptance scope at check and quote time")
    recs = copy.deepcopy(original)
    del recs[1]["model"]["sha256"]
    p = dict(base, accepted=[dict(mark, slug="file-sha")])
    result = check(["UNWITNESSED:file-sha", "UNWITNESSED:accuracy-missing"], pair=p, records=recs)
    assert not result["marks"] and any("SHA-256" in message for message in result["ignored"])
    recs = copy.deepcopy(original)
    del recs[1]["conditions"]["contextTokens"]
    for audience in ("team", "public"):
        p = dict(base, audience=audience, accepted=[dict(mark, audience=audience)])
        files(p, recs, raw)
        fresh = json.loads(json.dumps(original).replace("2026-01-01", "2026-01-02"))
        for r in fresh:
            del r["id"]
        files(p, fresh, later_logs, second)
        execute(PAIR, "table", *two, "--out", out)
        prov = json.loads(provenance.read_text())
        assert len(prov["marks"]) == 1
        draft.write_text("2x")
        execute(PAIR, "quote-check", draft, provenance)
        for change, message in (({"expires": "2000-01-01"}, "expired"),
                                ({"audience": "internal"}, "different audience"),
                                ({"file_sha256": "e" * 64}, "SHA-256")):
            stale = copy.deepcopy(prov)
            stale["marks"][0].update(change)
            write(provenance, stale)
            assert message in execute(PAIR, "quote-check", draft, provenance, rc=1)
    check([])
    execute(PAIR, "table", *args, "--out", out)
    for text in ("x2", "×2", "twice", "double"):
        draft.write_text(text)
        execute(PAIR, "quote-check", draft, provenance)
    for text in ("x1.014", "×1.014", "half"):
        draft.write_text(text)
        assert "untraced:" in execute(PAIR, "quote-check", draft, provenance, rc=1)
    for text in ("1,01", "1.01 / 1.01", "1.01·1.01", "1:01", "1/2", "1_234", "1 234", "1’234", "12,34,567", "2k", "1½"):
        draft.write_text(text)
        assert "unparsed-number:" in execute(PAIR, "quote-check", draft, provenance, rc=1)
    draft.write_text("1.01 / 1024")
    assert "unparsed-number:" in execute(PAIR, "quote-check", draft, provenance, "--allow", "1024", rc=1)
    # Removing a word from extraction must fail even when that ratio was
    # quotable on the OK fixture.
    blocked = tmp / "blocked.json"
    write(blocked, {"verdict": "NO NUMBER", "row_kind": "synthetic-protocol", "values": []})
    draft.write_text("1024 tokens per second")
    assert "untraced:" in execute(PAIR, "quote-check", draft, blocked, "--allow", "1024", rc=1)
    for text in ("twice", "double", "half", "x2", "×2"):
        draft.write_text(text)
        assert "untraced:" in execute(PAIR, "quote-check", draft, blocked, rc=1)
    draft.write_text("The real text is faster.")
    assert "real-text provenance" in execute(PAIR, "quote-check", draft, provenance, "--claim", "real-text", rc=1)

    execute(PAIR, "table", *args, "--out", out)
    execute(PAIR, "table", path, "--out", out, rc=2)
    assert "NO NUMBER (invalid-input)" in (out / "TABLE.md").read_text()
    assert json.loads(provenance.read_text())["verdict"] == "NO NUMBER (invalid-input)"
    print("Testing atomic replacement and independent cleanup after a rename failure")
    import pair as commands
    replace = os.replace
    for name, survivor in (("TABLE.md", "provenance.json"), ("provenance.json", "TABLE.md")):
        execute(PAIR, "table", *args, "--out", out)
        attempts = []
        def fail_rename(src, dst):
            attempts.append((Path(src), Path(dst)))
            if Path(dst) == out / name:
                raise OSError("injected rename failure")
            return replace(src, dst)
        with patch("os.replace", side_effect=fail_rename), patch.dict(os.environ, PAIR_TEST_SERIAL="fixture"):
            assert commands.main(["table", *map(str, args), "--out", str(out)]) == 1
        assert any(src.parent == out and src != dst and dst.name == name for src, dst in attempts)
        assert not (out / name).exists() and "NO NUMBER (invalid-input)" in (out / survivor).read_text()
    print("Testing output revocation when one destination cannot be replaced")
    for name, survivor in (("TABLE.md", "provenance.json"), ("provenance.json", "TABLE.md")):
        execute(PAIR, "table", *args, "--out", out)
        dest = out / name
        dest.unlink()
        dest.mkdir()
        assert "cannot revoke" in execute(PAIR, "table", *args, "--out", out, rc=1)
        assert "NO NUMBER (invalid-input)" in (out / survivor).read_text()
        dest.rmdir()
    files(base, original, raw)
    (campaign / "trial-0.json").write_text("{")
    execute(PAIR, "table", *args, "--out", out, rc=1)
    assert json.loads(provenance.read_text())["verdict"] == "NO NUMBER (invalid-input)"
    print("PASS: finding kinds, power, accuracy, bits, regimes, sitting medians, scoped decisions, held output and quote checks.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        run_tests(Path(td))
