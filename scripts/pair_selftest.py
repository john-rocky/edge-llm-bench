#!/usr/bin/env python3
"""Exercise the public pair commands using temporary schema-v1 campaigns."""
import concurrent.futures
import contextlib
import copy
import datetime as dt
import io
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAIR = ROOT / "scripts/pair.py"
ARMS = ("litert-lm-gpu", "llama.cpp-gpu")
NATIVE_ARMS = ("llama.cpp-npu", "llama.cpp-gpu")
sys.path.insert(0, str(ROOT / "android/bench"))
from parsers import LLAMA_BENCH_CONTEXT_BASIS, LLAMA_BENCH_SAMPLER  # noqa: E402  (what run_cell.py writes on a llama-bench record)

# What android/bench/run_cell.py writes for the fixture's two arms of a 1024 x 256 synthetic row:
# llama-bench sizes its cache per test, P + D = 1280 with its basis; a LiteRT-LM row on --regime warm
# says so in conditions.regime, and its console holds the warmup and the measured BenchmarkInfo.
LLAMA_BENCH_CONTEXT = {"contextTokens": 1024 + 256, "contextTokensBasis": LLAMA_BENCH_CONTEXT_BASIS}


def litert_warm_log(prefill=1024, decode=256, iterations=2):
    """A LiteRT-LM --regime warm console: one BenchmarkInfo per iteration, then v0.18.0's Aggregated
    block (a median with the per-iteration labels, never an iteration)."""
    block = f"BenchmarkInfo:\nPrefill Turn 1: Processed {prefill} tokens\nDecode Turn 1: Processed {decode} tokens\n"
    return ("Choose backend: gpu\nDynamically loaded GPU accelerator(libLiteRtClGlAccelerator.so) registered.\n"
            + block * iterations
            + "Aggregated BenchmarkInfo (median):\nPrefill Turn 1: Processed 9 tokens\nDecode Turn 1: Processed 9 tokens\n")


def write(path, value):
    path.write_text(json.dumps(value, indent=2))


def reseal_member(path):
    # Exercise inner evidence checks independently of the outer file hash.
    marker = path.parent / "COMPLETE"
    document = json.loads(marker.read_text())
    document["files"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    write(marker, document)
    manifest = path.parent / ".pair-writes"
    receipt = manifest.with_name(".pair-writes." + hashlib.sha256(manifest.read_bytes()).hexdigest())
    entries = json.loads(manifest.read_bytes())
    entries["files"]["COMPLETE"]["sha256"] = hashlib.sha256(marker.read_bytes()).hexdigest()
    write(manifest, entries)
    receipt.rename(manifest.with_name(".pair-writes." + hashlib.sha256(manifest.read_bytes()).hexdigest()))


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
        model = directory / arm["file"]["name"]
        model.write_bytes(runtime.encode().ljust(64))
        arm["file"]["sha256"] = hashlib.sha256(model.read_bytes()).hexdigest()
        pin_score(directory, pair["accuracy"]["arms"][runtime], arm["file"]["sha256"])
    pin_score(directory, pair["accuracy"]["reference"], "c" * 64)
    # the A-vs-A spread file the example's basis.noise names, pinned beside the definition
    noise = pair["basis"]["noise"]
    pin(directory, noise, {"device": "fixture", "build": "fixture", "decode_pct": noise["decode_pct"],
                           "prefill_pct": noise["prefill_pct"]}, "source", "sha256")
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
        if side:
            pins["llama.cpp"][engine]["llama_cli_sha256"] = sha
        file = arm["file"]
        bits = pair["bits"][name]["groups"].copy()
        quality = {"reference_model_sha256": "c" * 64, "yardstick": "fixture-greedy", "score": 2, "n": 3}
        record = {"schemaVersion": 1, "runtime": name, "id": f"trial-{i}",
                  "timestamp": f"2026-01-01T00:0{i}:10Z", "task": "native-benchmark-1024x256",
                  "device": {"modelIdentifier": "fixture", "serialSha256": hashlib.sha256(b"fixture").hexdigest(),
                             "batteryState": "unplugged"},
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
            record["conditions"].update(LLAMA_BENCH_CONTEXT)
            tests = [{"n_prompt": p, "n_gen": n, "n_depth": d, "devices": "GPUOpenCL",
                      "backends": "OpenCL,HTP", "n_gpu_layers": 99} for p, n, d in ((1024, 0, 0), (0, 256, 1024))]
            log = json.dumps(tests)
        else:
            record["conditions"]["regime"] = "warm"
            log = litert_warm_log()
        logs.append(log + f"\ntrial {i}\n")
    write(directory / "pins.json", pins)
    return pair, records, logs


def native_pair(directory, base, records, logs):
    """Both Android llama-bench backends stamp warm in-process repetitions."""
    pair = copy.deepcopy(base)
    captures = copy.deepcopy(records)
    raw = list(logs)
    first, second = pair["arms"]
    rt = NATIVE_ARMS[0]
    for mapping in (pair["bits"], pair["accuracy"]["arms"]):
        mapping[rt] = mapping.pop(first["runtime"])
    new_file = "first.gguf"
    shutil.copyfile(directory / first["file"]["name"], directory / new_file)
    first.update(runtime=rt, backend="HTP0", version={"fixed": "b100001-snapdragon", "why": "Fixture release."})
    first["file"]["name"] = new_file
    registry = json.loads((directory / "pins.json").read_text())
    tag = first["version"]["fixed"]
    registry["llama.cpp"][tag] = dict(registry["llama.cpp"][second["version"]["fixed"]], engine_version=tag)
    write(directory / "pins.json", registry)
    for i in range(0, len(captures), 2):
        r = captures[i]
        r.update(runtime=rt, engineVersion=tag, engineArtifact=captures[i + 1]["engineArtifact"])
        r["conditions"]["engineBuild"] = tag
        # a llama-bench capture, as the other arm's: P + D with its basis, no LiteRT-LM regime field
        r["conditions"].pop("regime", None)
        r["conditions"].update(LLAMA_BENCH_CONTEXT)
        r["model"]["file"] = new_file
        raw[i] = logs[i + 1].replace("GPUOpenCL", "HTP0").replace(f"trial {i + 1}", f"trial {i}")
    return pair, captures, raw


STARTED = set()  # (command, exit code) that went through the program itself


def execute(program, *argv, rc=0):
    """pair.py with these arguments -> what it prints. The first call of each command and exit code starts the program, as a
    person does; the others call its main() here, which saves the start of Python and its imports two hundred times."""
    argv = [str(a) for a in argv]
    if (argv[0], rc) not in STARTED:
        STARTED.add((argv[0], rc))
        proc = subprocess.run([sys.executable, str(program), *argv], capture_output=True, text=True,
                              env=dict(os.environ, PAIR_TEST_SERIAL="fixture"))
        code, output = proc.returncode, proc.stdout + proc.stderr
    else:
        import pair
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, PAIR_TEST_SERIAL="fixture"), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = pair.main(argv)
            except SystemExit as error:
                code = error.code
        code, output = code or 0, out.getvalue() + err.getvalue()
    output = output.strip()
    print(f"exit {code}  {output}", flush=True)
    assert code == rc, (argv, output)
    return output


def add_manifests(directory, pair):
    for arm in pair["arms"]:
        spec = pair["bits"][arm["runtime"]]
        manifest = dict(groups=spec["groups"], source=spec["source"], model_sha256=arm["file"]["sha256"])
        pin(directory, spec, manifest, "manifest", "manifest_sha256")


def fixture_witnesses(commands):
    # These synthetic captures explicitly supply the fields absent in today's
    # runners. Change only the fixture writer's capabilities inside the test.
    return {key: {kind: () for kind in inputs} for key, inputs in commands.RUNNER_MISSING.items()}


def table_bench(tmp):
    """Two arms' records in a campaign folder, and what the tables of checks do with them."""
    base, original, raw = fixture(tmp)
    campaign = tmp / "campaign"
    campaign.mkdir()
    path, report, out = tmp / "test.pair.json", tmp / "table/check.json", tmp / "table"
    args = [path, campaign, "--pins", tmp / "pins.json"]

    def files(pair, records, logs, target=campaign):
        write(path, pair)
        for i, (r, log) in enumerate(zip(records, logs)):
            write(target / f"trial-{i}.json", r)
            (target / f"trial-{i}.log").write_text(log)

    def check(expected, pair=None, records=None, logs=None, field=None):
        files(base if pair is None else pair, original if records is None else records, raw if logs is None else logs)
        execute(PAIR, "check", *args, "--out", out, "--json", report, rc=int(bool(expected)))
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

    return base, original, raw, campaign, path, report, out, args, files, check, tmp / "draft.md", out / "provenance.json"


def check_findings(tmp):
    base, original, raw, campaign, path, report, out, args, files, check, draft, provenance = table_bench(tmp)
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
    prov = json.loads(provenance.read_text())
    assert prov["row_kind"] == "synthetic-protocol"
    assert "internal, one sitting" in (out / "TABLE.md").read_text()
    assert len(prov["values"]) == 6
    assert all(v["records"] and all(hashlib.sha256((campaign / r["path"]).read_bytes()).hexdigest() == r["sha256"]
                                   for r in v["records"]) for v in prov["values"])
    assert [v["printed"] for v in prov["values"] if v["metric"] == "decode"] == ["1.01", "1.01", "1.01x"]
    print((out / "TABLE.md").read_text())
    execute(PAIR, "quote-check", out / "TABLE.md", provenance)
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

    ended = "flags that end the run (run_flags.py), and what speaks against its reply"
    # a flag that ends the run, or that no reader knows, blocks the pair; one that tells something does not (run_flags.py)
    for flag, blocked in (("engine-timeout", ["MISMATCH:failed-run"]), ("engine-melted", ["MISMATCH:failed-run"]),
                          ("engine-part-of-another-build-b7", ["MISMATCH:failed-run"]), ("engine-part-not-said", ["MISMATCH:failed-run"]),
                          ("end-state-unavailable", [])):
        recs = copy.deepcopy(original)
        recs[0]["conditions"]["protocolFlags"] = [flag]
        check(blocked, records=recs, field=ended if blocked else None)
    # what the stored reply says: one side repeats itself, and both do, which is no pair either
    for stuck in (original[:1], original):
        recs = copy.deepcopy(original)
        for r in recs[:len(stuck)]:
            r.update(task="long-context-1024-gen256", decodedText="The phone runs the model by itself and stays offline. " * 40)
        found = check(["MISMATCH:failed-run"], records=recs)["checks"]["failed-run"]
        assert sum(e["field"] == ended and e["value"] == ["reply-repeats-itself"] for e in found) == len(stuck), found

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
    # Same fall on a registered accelerator arm and on a CPU runtime: a long input (1,024 tokens, this
    # fixture's task) counts on both, as on the leaderboard; a short one on the CPU does not.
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
    check([], pair=p, records=recs)
    for r in recs:
        r["task"] = "native-benchmark-512x256"
    check(["MISMATCH:capped"], pair=p, records=recs)

    prompt = copy.deepcopy(base)
    (tmp / "sample.txt").write_text("fixture prompt")
    prompt_sha = hashlib.sha256((tmp / "sample.txt").read_bytes()).hexdigest()
    prompt["basis"]["input"] = {"kind": "prompt", "sha256": prompt_sha, "file": "sample.txt"}
    recs = copy.deepcopy(original)
    for r in recs:
        r["conditions"].update(inputKind="prompt", textCheck={"status": "PASS"}, engineCommand="engine --prompt")
        r["provenance"].update(promptSha256=prompt_sha, promptFile="sample.txt")
        # a llama-cli prompt capture sizes the basis context (-c), with no llama-bench basis
        if r["conditions"].pop("contextTokensBasis", None):
            r["conditions"]["contextTokens"] = 2048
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


def check_decisions(tmp):
    base, original, raw, campaign, path, report, out, args, files, check, draft, provenance = table_bench(tmp)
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
    p.update(held=True, held_reason="Fixture reservation.")
    files(p, recs, raw)
    execute(PAIR, "table", *args, "--out", out, rc=1)
    assert not json.loads(provenance.read_text())["values"] and (out / "TABLE.md").read_text().endswith("| HELD |\n")

    second = tmp / "another-campaign"
    second.mkdir()
    two = [path, campaign, second, "--pins", tmp / "pins.json"]
    public, captures, public_logs = native_pair(tmp, base, original, raw)
    p = copy.deepcopy(public)
    for audience in ("shared", "public"):
        p["audience"] = audience
        check(["UNWITNESSED:one-sitting-only", "UNWITNESSED:plan-missing"], pair=p, records=captures, logs=public_logs)
    add_manifests(tmp, p)
    write(path, p)
    def plan_current():
        import pair as commands
        with patch.object(commands, "RUNNER_MISSING", fixture_witnesses(commands)):
            assert commands.main(list(map(str, ["plan", path, "--pins", tmp / "pins.json",
                                                "--files-dir", tmp, "--out", out]))) == 0
    plan_current()
    two += ["--out", out, "--plan", out / "plan.json"]
    files(p, captures, public_logs, second)
    assert "MISMATCH:not-one-sitting" in execute(PAIR, "check", *two, rc=1)
    later = json.loads(json.dumps(captures).replace("2026-01-01", "2026-01-02"))
    later_logs = [log + "\nlater capture" for log in public_logs]
    for r in later:
        r["id"] += "-later"
        r["metrics"]["promptTokensPerSecond"] *= 1.02
    files(p, later, later_logs, second)
    execute(PAIR, "check", *two)
    execute(PAIR, "table", *two, "--out", out)
    prov = json.loads(provenance.read_text())
    assert len(prov["values"]) == 18
    assert {v["cohort"] for v in prov["values"]} == {"Sitting 1", "Sitting 2", "Pooled"}
    pooled = next(v for v in prov["values"] if (v["cohort"], v["arm"], v["metric"]) == ("Pooled", NATIVE_ARMS[0], "prefill"))
    assert pooled["printed"] == "1246.34" and {r["sitting"] for r in pooled["records"]} == {1, 2}
    execute(PAIR, "quote-check", out / "TABLE.md", provenance, "--claim", "protocol")
    later[0]["metrics"]["initialThermalState"] = "serious"
    files(p, later, later_logs, second)
    assert "MISMATCH:power" in execute(PAIR, "table", *two, "--out", out, rc=1)
    assert not json.loads(provenance.read_text())["values"]
    later[0]["metrics"]["initialThermalState"] = "nominal"
    p["basis"]["sitting_tolerance_pct"] = None
    files(p, later, later_logs, second)
    assert "UNWITNESSED:sittings-apart" in execute(PAIR, "check", *two[:-2], rc=1)
    p["basis"]["sitting_tolerance_pct"] = 5
    for r in later[::2]:
        r["metrics"]["promptTokensPerSecond"] *= 2
    files(p, later, later_logs, second)
    plan_current()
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
    assert "untraced: 1234" in execute(PAIR, "quote-check", draft, provenance, rc=1)
    assert "regenerate with pair table" in execute(PAIR, "quote-check", draft, report, rc=1)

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
    execute(PAIR, "check", *args, "--out", out, "--json", report)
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
    recs = copy.deepcopy(captures)
    del recs[1]["conditions"]["contextTokens"]
    for audience in ("shared", "public"):
        p = dict(public, audience=audience, accepted=[dict(mark, audience=audience)])
        add_manifests(tmp, p)
        files(p, recs, public_logs)
        plan_current()
        fresh = json.loads(json.dumps(captures).replace("2026-01-01", "2026-01-02"))
        for r in fresh:
            del r["id"]
        files(p, fresh, later_logs, second)
        execute(PAIR, "table", *two, "--out", out)
        prov = json.loads(provenance.read_text())
        assert len(prov["marks"]) == 1
        draft.write_text("2x")
        execute(PAIR, "quote-check", draft, provenance)
        original_bytes = provenance.read_bytes()
        for change, message in (({"expires": "2000-01-01"}, "expired"),
                                ({"audience": "internal"}, "different audience"),
                                ({"file_sha256": "e" * 64}, "SHA-256")):
            stale = copy.deepcopy(prov)
            stale["marks"][0].update(change)
            write(provenance, stale)
            reseal_member(provenance)
            assert message in execute(PAIR, "quote-check", draft, provenance, rc=1)
        provenance.write_bytes(original_bytes)
        reseal_member(provenance)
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
    blocked_out = tmp / "blocked-report"
    blocked = blocked_out / "provenance.json"
    recs = copy.deepcopy(original)
    recs[0]["metrics"]["coldRun"] = True
    files(base, recs, raw)
    execute(PAIR, "table", *args, "--out", blocked_out, rc=1)
    draft.write_text("1024 tokens per second")
    assert "untraced:" in execute(PAIR, "quote-check", draft, blocked, "--allow", "1024", rc=1)
    for text in ("twice", "double", "half", "x2", "×2"):
        draft.write_text(text)
        assert "untraced:" in execute(PAIR, "quote-check", draft, blocked, rc=1)
    files(base, original, raw)
    draft.write_text("The real text is faster.")
    assert "real-text provenance" in execute(PAIR, "quote-check", draft, provenance, "--claim", "real-text", rc=1)

    import pair as commands
    print("Testing the llama-bench context rule")
    rule = f"({commands.LLAMA_BENCH_CACHE_RULE})"
    check([])  # the llama.cpp records carry P + D = 1280 with the llama-bench basis; the basis says 2048
    for i, change, field in ((1, {"contextTokens": 2048}, f"conditions.contextTokens {rule}"),
                             (1, {"contextTokensBasis": None}, "conditions.contextTokens"),
                             (0, {"contextTokens": 1280, "contextTokensBasis": LLAMA_BENCH_CONTEXT_BASIS},
                              "conditions.contextTokens")):
        # a llama-bench record off P + D; P + D without the basis (exact equality); a LiteRT-LM record
        # at 1280, even with the llama-bench basis, keeps the exact equality
        recs = copy.deepcopy(original)
        recs[i]["conditions"].update(change)
        if recs[i]["conditions"].get("contextTokensBasis", "") is None:
            del recs[i]["conditions"]["contextTokensBasis"]
        check(["MISMATCH:context-off"], records=recs, field=field)
    # a record whose log does not hold the repetitions keeps its mean, and check says so (same-pass-rule)
    recs = copy.deepcopy(original)
    recs[1]["conditions"]["sampler"] = LLAMA_BENCH_SAMPLER
    check(["UNWITNESSED:regime-mixed"], records=recs, field="the repetition its rates are")
    p = copy.deepcopy(base)
    p["basis"]["context_tokens"] = 1024  # P + D = 1280 no longer fits
    recs = copy.deepcopy(original)
    for r in recs[::2]:
        r["conditions"]["contextTokens"] = 1024
    check(["MISMATCH:context-off"], pair=p, records=recs, field=f"P + D within basis.context_tokens {rule}")
    files(base, original, raw)
    execute(PAIR, "table", *args, "--out", out)
    assert "llama.cpp-gpu ran llama-bench, which sizes its cache per test" in (out / "TABLE.md").read_text()
    assert json.loads(provenance.read_text())["context_disclosure"] == [
        {"arm": ARMS[1], "rule": commands.LLAMA_BENCH_CACHE_RULE, "recorded_context_tokens": [1280],
         "prefill_plus_decode": 1280, "basis_context_tokens": 2048}]
    execute(PAIR, "quote-check", out / "TABLE.md", provenance)

    print("Testing the LiteRT-LM warm witness")
    for iterations in (1, 3):
        logs = raw.copy()
        logs[0] = litert_warm_log(iterations=iterations) + "\ntrial 0\n"
        check(["MISMATCH:regime-mixed"], logs=logs, field="BenchmarkInfo iterations (warmup, measured)")
    recs = copy.deepcopy(original)
    recs[0]["conditions"]["regime"] = "cold-process"
    check(["MISMATCH:regime-mixed"], records=recs, field="conditions.regime")

    print("Testing the noise width")
    for change in ({"decode_pct": 0}, {"prefill_pct": -1}, {"decode_pct": "2"}, {"sha256": "e" * 64},
                   {"source": "absent.json"}, {"sha256": None}):
        p = copy.deepcopy(base)
        p["basis"]["noise"].update(change)
        check(["UNWITNESSED:noise-unwitnessed"], pair=p, field="basis.noise")
    p = copy.deepcopy(base)
    p["basis"]["noise"]["other"] = 1
    write(path, p)
    assert "invalid-input" in execute(PAIR, "check", *args, rc=1)
    for audience in ("shared", "public"):
        p = copy.deepcopy(public)
        p["audience"] = audience
        del p["basis"]["noise"]
        check(["UNWITNESSED:noise-missing", "UNWITNESSED:one-sitting-only", "UNWITNESSED:plan-missing"],
              pair=p, records=captures, logs=public_logs)
    p = copy.deepcopy(base)
    del p["basis"]["noise"]
    check([], pair=p)  # an internal row may go without
    execute(PAIR, "table", *args, "--out", out)
    prov = json.loads(provenance.read_text())
    assert [v["within_noise"] for v in prov["values"] if v["arm"] == "A/B"] == [None, None]
    assert "within noise" not in (out / "TABLE.md").read_text()
    # decode A/B exactly 1.01: within a 1 % noise (equality is within), outside 0.99 %
    recs = copy.deepcopy(original)
    for i, r in enumerate(recs):
        r["metrics"]["decodeTokensPerSecond"] = (101, 100)[i % 2]
    for width, within in ((0.99, False), (1, True)):
        p = copy.deepcopy(base)
        p["basis"]["noise"]["decode_pct"] = width
        files(p, recs, raw)
        execute(PAIR, "table", *args, "--out", out)
        prov = json.loads(provenance.read_text())
        ratios = {v["metric"]: v for v in prov["values"] if v["arm"] == "A/B"}
        assert ratios["decode"]["within_noise"] is within and ratios["prefill"]["within_noise"] is False
        assert ratios["decode"]["printed"] == "1.01x" + (" (within noise)" if within else "")
        assert ("| 1.01x (within noise) |" in (out / "TABLE.md").read_text()) is within
    execute(PAIR, "quote-check", out / "TABLE.md", provenance)
    for text, refused in (("Decode: 1.01x.", "within-noise: 1.01x"),
                          ("Decode is faster on A.", "within-noise: decode: Decode is faster on A."),
                          ("A is slower.", "within-noise: decode: A is slower."),
                          ("Decode: 1.01 times the other arm.", "within-noise: 1.01 times")):
        draft.write_text(text)
        assert refused in execute(PAIR, "quote-check", draft, provenance, rc=1).splitlines()
    for text in ("Decode: 1.01x (within noise).", "Prefill is faster on A: 2.00x."):
        draft.write_text(text)
        execute(PAIR, "quote-check", draft, provenance)
    template = tmp / "noise-template.md"
    template.write_text(f"[[pair:test.{ARMS[0]}.ratio.decode]]")
    execute(PAIR, "fill", template, provenance, "--out", "filled.md")
    assert (out / "filled.md").read_text().strip() == "1.01x (within noise)"
    prov = json.loads(provenance.read_text())
    for v in prov["values"]:
        if v["arm"] == "A/B" and v["metric"] == "decode":
            v["within_noise"] = False  # a mark that disagrees with the ratio and its noise
    assert commands.quote_check("Prefill is faster.", prov, [], "protocol") == 1
    files(base, original, raw)

    execute(PAIR, "table", *args, "--out", out)
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    for positional in ([], [path]):
        execute(PAIR, "table", *positional, "--out", out, rc=2)
        assert {p.name: p.read_bytes() for p in out.iterdir()} == before
    print("Testing publication failures and retrying retired output")
    import pair as commands
    replace = os.replace
    for name in ("TABLE.md", "provenance.json"):
        execute(PAIR, "table", *args, "--out", out)
        old_bytes = (out / name).read_bytes()
        def fail_rename(src, dst):
            if Path(dst) == out / name:
                raise OSError("injected rename failure")
            return replace(src, dst)
        with patch("os.replace", side_effect=fail_rename), patch.dict(os.environ, PAIR_TEST_SERIAL="fixture"):
            assert commands.main(["table", *map(str, args), "--out", str(out)]) == 1
        assert (out / name).read_bytes() == old_bytes and not (out / "COMPLETE").exists()
        execute(PAIR, "quote-check", draft, provenance, rc=1)
    for name, survivor in (("TABLE.md", "provenance.json"), ("provenance.json", "TABLE.md")):
        execute(PAIR, "table", *args, "--out", out)
        old_bytes = (out / survivor).read_bytes()
        dest = out / name
        dest.unlink()
        dest.mkdir()
        assert str(dest) in execute(PAIR, "table", *args, "--out", out, rc=1)
        assert (out / survivor).read_bytes() == old_bytes and dest.is_dir()
        dest.rmdir()
    files(base, original, raw)
    (campaign / "trial-0.json").write_text("{")
    execute(PAIR, "table", *args, "--out", out, rc=1)
    assert not (out / "COMPLETE").exists()
    print("PASS: finding kinds, power, accuracy, bits, regimes, sitting medians, scoped decisions, held output and quote checks.")


TABLES = {"findings": check_findings, "decisions": check_decisions}


class PairFixture:
    """An isolated release, registry, record set and output tree for one case."""

    def __init__(self, root):
        import pair
        self.commands = pair
        self.witnesses = fixture_witnesses(pair)
        self.root = root
        self.pairs = root / "pairs/local"
        self.pairs.mkdir(parents=True)
        self.path = self.pairs / "example.pair.json"
        self.out = root / "results/pairs/example"
        self.report = self.out
        self.plan_file = self.out / "plan.json"
        self.prov = self.report / "provenance.json"
        self.snapshot = root / "upstream.json"
        self.saved = root / "offline"
        self.saved.mkdir()
        self.pins = self.pairs / "pins.json"
        self.registry_file = root / "android/engine-pins.json"
        self.registry_file.parent.mkdir()
        write(self.registry_file, {})
        shutil.copyfile(ROOT / "environment.lock.json", root / "environment.lock.json")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "environment.lock.json", "android/engine-pins.json"], check=True)
        base, records, logs = fixture(self.pairs)
        self.mixed = copy.deepcopy(base)
        add_manifests(self.pairs, self.mixed)
        self.pair, self.records, self.logs = native_pair(self.pairs, base, records, logs)
        self.prompt_name = "long-context-1024-gen256.txt"
        shutil.copyfile(ROOT / "prompts/text" / self.prompt_name, self.pairs / self.prompt_name)
        canonical = root / "prompts/text" / self.prompt_name
        canonical.parent.mkdir(parents=True)
        shutil.copyfile(self.pairs / self.prompt_name, canonical)
        add_manifests(self.pairs, self.pair)
        self.registry = json.loads(self.pins.read_text())
        for arm in self.pair["arms"]:
            arm["build"] = arm["version"]["fixed"]
        self.old_build = self.pair["arms"][0]["build"]
        self.old, self.new = self.old_build.removesuffix("-snapdragon"), "b100002"
        self.new_build = self.new + "-snapdragon"
        self.pair["arms"][0]["version"] = "newest-release"
        self.now = dt.datetime.now(dt.timezone.utc)
        self.observation = dict(tag=self.old, fetched_at=self.now.isoformat(), published_at=self.now.isoformat(),
                                artifact_available=True, channel="b-build", target_artifact=self.asset(self.old))
        self.update_snapshot()
        self.save_releases([self.release(self.old)])
        self.campaign = root / "campaign"
        self.later = root / "later"
        for folder in (self.campaign, self.later):
            folder.mkdir()
            for i, (r, log) in enumerate(zip(self.records, self.logs)):
                if folder == self.later:
                    r = json.loads(json.dumps(r).replace("2026-01-01", "2026-01-02"))
                    r["id"] += "-later"
                    log += "\nlater capture"
                write(folder / f"trial-{i}.json", r)
                (folder / f"trial-{i}.log").write_text(log)
        self.template = root / "template"
        self.template.write_text(f"[[pair:example.{NATIVE_ARMS[0]}.decode]]")
        self.output = self.out / "filled"
        self.definition()

    def definition(self):
        write(self.path, self.pair)

    @staticmethod
    def asset(tag):
        return f"llama-{tag}-bin-android-arm64-snapdragon.tar.gz"

    def update_snapshot(self, **changes):
        if "tag" in changes:
            changes.setdefault("target_artifact", self.asset(changes["tag"]))
        write(self.snapshot, {NATIVE_ARMS[0]: dict(self.observation, **changes)})

    @property
    def home_snapshot(self):
        return self.out / "releases.snapshot.json"

    def release(self, tag, available=True, **updates):
        return dict({"tag_name": tag, "published_at": self.now.isoformat(),
                     "tarball_url": "source" if available else "", "assets": [{"name": self.asset(tag)}] if available else []}, **updates)

    def save_releases(self, releases, rt=None, **updates):
        write(self.saved / ((rt or NATIVE_ARMS[0]) + ".json"),
              dict({"fetched_at": self.now.isoformat(), "releases": releases}, **updates))

    def register(self):
        self.registry["llama.cpp"][self.new_build] = dict(self.registry["llama.cpp"][self.old_build], engine_version=self.new_build)
        write(self.pins, self.registry)

    def call(self, *args, rc=0):
        stream = io.StringIO()
        with patch.object(self.commands, "ROOT", self.root), patch.object(self.commands, "RUNNER_MISSING", self.witnesses), contextlib.redirect_stdout(stream), \
                contextlib.redirect_stderr(stream):
            try:
                code = self.commands.main(list(map(str, args)))
            except SystemExit as error:
                code = error.code
        output = stream.getvalue()
        print(f"exit {code}  {args[0]}  {output}", end="", flush=True)
        assert code == rc, (args, code, rc, output)
        return output

    def plan(self, blocked=None, *, files=True):
        self.definition()
        options = ["--files-dir", self.pairs] if files else []
        if self.snapshot.exists():
            options += ["--snapshot", self.snapshot]
        self.call("plan", self.path, "--out", self.out, "--pins", self.pins, *options, rc=int(bool(blocked)))
        assert self.plan_file.is_file(), "expected a diagnostic plan"
        result = json.loads(self.plan_file.read_text())
        assert result["blocked"] == ([blocked] if blocked else []), result["blocked"]
        files = self.commands.committed_files(self.out)
        assert ("QUEUE.txt" in files) == (blocked is None)
        assert ("example.cells" in files) == (blocked is None)
        return result

    def table(self, rc=0, *, approved=True, out=None):
        argv = ["table", self.path, self.campaign]
        if self.pair["audience"] != "internal":
            argv.append(self.later)
        if approved:
            argv += ["--plan", self.plan_file]
        return self.call(*argv, "--out", out or self.report, "--pins", self.pins, rc=rc)

    def fill(self, *options, rc=0):
        return self.call("fill", self.template, self.prov, "--out", self.output, *options, rc=rc)

    def quote(self, rc=0):
        return self.call("quote-check", self.output, self.prov, rc=rc)

    def watch(self, rc=0, *extra):
        return self.call("watch", "--pairs-dir", self.pairs, "--offline", self.saved,
                         "--files-dir", self.pairs, "--pins", self.pins, *extra, rc=rc)

    def approve(self, audience="internal"):
        self.pair["audience"] = audience
        self.plan()
        self.table()
        self.fill()

    def mark(self, **updates):
        self.out.mkdir(parents=True, exist_ok=True)
        self.commands.write_text(self.out / "STALE.json", self.commands.json_text(dict({"runtime": NATIVE_ARMS[0], "shown": self.old, "newest": self.new,
                                             "seen_at": self.now.isoformat()}, **updates)), "stale:" + str(self.path.resolve()))

    def seed_outputs(self, directory=None):
        directory = directory or self.out
        directory.mkdir(parents=True, exist_ok=True)
        for name in ("example.cells", "other.cells", "QUEUE.txt", "TABLE.md", "PLAN.md"):
            (directory / name).write_text("old output")
        for name in ("plan.json", "provenance.json"):
            write(directory / name, {})

    def retired(self, directory=None):
        directory = directory or self.out
        assert not (directory / "COMPLETE").exists(), directory


CASES = {}


def case(name):
    def register(function):
        CASES[name] = function
        return function
    return register


def cases(names):
    """Register parameterized cases; each invocation gets its own directory."""
    def register(function):
        for name in names.split():
            CASES[name] = lambda f, n=name: function(f, n)
        return function
    return register


@cases("mark-old mark-accepted mark-pending mark-new mark-empty mark-malformed")
def stale_plan(f, name):
    f.mark()
    if name == "mark-new":
        f.register()
        f.pair["arms"][0]["build"] = f.new_build
        f.update_snapshot(tag=f.new)
        f.plan()
        return
    if name in ("mark-empty", "mark-malformed"):
        write(f.out / "STALE.json", {} if name == "mark-empty" else {"runtime": NATIVE_ARMS[0]})
        assert "STALE.json" in f.call("plan", f.path, "--out", f.out, rc=1)
        f.retired()
        return
    if name == "mark-accepted":
        f.update_snapshot(tag=None)
        f.pair["accepted"] = [dict(slug="version-stale", arm=NATIVE_ARMS[0], audience="internal", expires="9999-12-31",
                                   file_sha256=f.pair["arms"][0]["file"]["sha256"],
                                   decided_by="reviewer", reason="Offline.")]
        f.definition()
    if name == "mark-pending":
        f.update_snapshot(tag=f.new, artifact_available=False)
    out = f.out
    f.call("plan", f.path, "--pins", f.pins, "--files-dir", f.pairs, "--upstream", f.snapshot, "--out", out, rc=1)
    plan = json.loads((out / "plan.json").read_text())
    assert "MISMATCH:version-stale" in plan["blocked"] and not (out / "QUEUE.txt").exists()


@cases("table-lock fill-lock")
def locked_write(f, name):
    import fcntl
    f.mark()
    f.table(approved=False)
    original_install, original_read = f.commands.install, f.commands.read_json
    target = f.report / "TABLE.md" if name == "table-lock" else f.output
    inspected = set()

    def inspect(operation):
        fd = os.open(f.out, os.O_RDONLY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                inspected.add(operation)
            else:
                raise AssertionError(f"watch can mark during {operation}")
        finally:
            os.close(fd)

    def install(source, dest, previous):
        if Path(dest) == target:
            inspect("write")
        return original_install(source, dest, previous)

    def read(path):
        if path == f.out / "STALE.json":
            inspect("read")
        return original_read(path)

    with patch.object(f.commands, "install", side_effect=install), patch.object(f.commands, "read_json", side_effect=read):
        if name == "table-lock":
            f.table(approved=False)
        else:
            f.fill()
    assert inspected == {"read", "write"}


@cases("plan-verdict plan-blocked plan-checks plan-definition plan-arms plan-resolved plan-snapshot plan-age plan-edited")
def invalid_approval(f, name):
    f.pair["audience"] = "shared"
    if name == "plan-verdict":
        (f.pairs / f.pair["arms"][0]["file"]["name"]).unlink()
        plan = f.plan("UNWITNESSED:file-sha")
    else:
        plan = f.plan()
    if name == "plan-verdict":
        assert plan["verdict"] != "OK"
    elif name == "plan-blocked":
        plan["blocked"] = ["MISMATCH:plan-off"]
    elif name == "plan-checks":
        plan["checks"]["file-sha"][0]["status"] = "MISMATCH"
    elif name == "plan-definition":
        plan["pair_sha256"] = "0" * 64
    elif name == "plan-arms":
        plan["resolved"]["other"] = plan["resolved"][NATIVE_ARMS[0]]
    elif name == "plan-resolved":
        plan["resolved"][NATIVE_ARMS[0]]["model_id"] = "other"
    elif name == "plan-snapshot":
        with f.home_snapshot.open("a") as handle:
            handle.write(" ")
    elif name == "plan-age":
        plan["created_at"] = (f.now - dt.timedelta(days=2)).isoformat()
    else:
        plan["created_at"] = (f.now - dt.timedelta(minutes=1)).isoformat()
    if name != "plan-edited":
        plan["evidence_sha256"] = f.commands.evidence_digest(plan)
    write(f.plan_file, plan)
    reseal_member(f.plan_file)
    assert "MISMATCH:plan-off" in f.table(rc=1)
    assert not f.prov.exists()


@cases("prov-findings prov-verdict prov-plan-missing prov-plan-changed prov-plan-digest prov-edited prov-resealed-values prov-self-digest prov-table prov-deleted-table")
def invalid_provenance(f, name):
    f.approve("public")
    before = f.output.read_bytes()
    prov = json.loads(f.prov.read_text())
    if name == "prov-findings":
        prov["findings"].append("MISMATCH:plan-off")
    elif name == "prov-verdict":
        prov["checks"]["engine-off"][0]["status"] = "MISMATCH"
        prov["findings"] = sorted([*prov["findings"], "MISMATCH:engine-off"])
        prov["blocked"] = ["MISMATCH:engine-off"]
    elif name == "prov-plan-missing":
        f.plan_file.unlink()
    elif name == "prov-plan-changed":
        with f.plan_file.open("a") as handle:
            handle.write(" ")
    elif name == "prov-plan-digest":
        prov["plan_sha256"] = None
    elif name == "prov-self-digest":
        prov["rounding"] = "edited description"
    elif name in ("prov-edited", "prov-resealed-values"):
        value = next(v for v in prov["values"] if v["cohort"] == "Pooled" and v["metric"] == "decode")
        value.update(unrounded="42", printed="42.00")
    elif name == "prov-table":
        table = f.report / "TABLE.md"
        table.write_text("edited\n" + table.read_text())
    else:
        (f.report / "TABLE.md").unlink()
    if name not in ("prov-edited", "prov-self-digest"):
        prov["evidence_sha256"] = f.commands.evidence_digest(prov)
    write(f.prov, prov)
    reseal_member(f.prov)
    f.fill(rc=1)
    f.quote(rc=1)
    assert f.output.read_bytes() == before


@case("dotted-hole")
def dotted_hole(f):
    # The same legacy spelling denotes the ratio of 'arm' or the rate of 'arm.ratio'.
    f.approve()
    values = json.loads(f.prov.read_text())["values"]
    assert all(set(v["key"]) == {"pair", "arm", "metric"} for v in values)
    assert f.commands.hole_key("example.arm.ratio.decode", "example", ["other", "arm.ratio"]) == (
        "example", "arm.ratio", "decode")
    for arm, metric in (("arm.ratio", "decode"), ("arm", "ratio.decode")):
        assert f.commands.hole_key(f"example|{arm}|{metric}", "example", ["arm", "arm.ratio"]) == (
            "example", arm, metric)
    try:
        f.commands.hole_key("example.arm.ratio.decode", "example", ["arm", "arm.ratio"])
    except ValueError as error:
        assert "ambiguous" in str(error)
    else:
        raise AssertionError("ambiguous hole selected a value")

    # Build a table directly for these labels. The record parser currently
    # supports a smaller set of real engine IDs than the template language.
    pair = copy.deepcopy(f.pair)
    names = dict(zip(NATIVE_ARMS, ("arm", "arm.ratio")))
    for arm in pair["arms"]:
        old = arm["runtime"]
        arm["runtime"] = names[old]
        for mapping in (pair["bits"], pair["accuracy"]["arms"]):
            mapping[names[old]] = mapping.pop(old)
    write(f.path, pair)
    runs = []
    for i, record in enumerate(f.records):
        source = f.campaign / f"trial-{i}.json"
        write(source, dict(record, runtime=names[record["runtime"]]))
        runs.append(f.commands.Run(f.commands.read_json(source), source.name, f.commands.file_hash(source),
                                   "", "", "", 1))
    audit = f.commands.Audit()
    audit.add("fixture", runs, "synthetic records", True, True, True)
    decision = f.commands.apply_decisions(pair, audit, runs)
    report = dict(decision, checks=audit.checks, records=[], pair_sha256=f.commands.file_hash(f.path))
    with patch.object(f.commands, "ROOT", f.root):
        f.commands.table(pair, f.path, [runs], report, f.report)
    f.template.write_text("[[pair:example.arm.ratio.decode]]")
    assert "ambiguous" in f.fill(rc=1)
    f.template.write_text("[[pair:example|arm|ratio.decode]] and [[pair:example|arm.ratio|decode]]")
    f.fill()
    assert f.output.read_text() == "1.01x and 1.01", f.output.read_text()


@cases("revoke-plan-usage revoke-table-usage revoke-watch-usage revoke-watch-input revoke-watch-definition "
       "revoke-watch-held revoke-watch-attention revoke-watch-uptodate revoke-foreign-cells revoke-unlink "
       "revoke-plan-input revoke-table-input queue-edited cells-edited queue-recheck")
def retirement(f, name):
    f.plan()
    if name in ("revoke-plan-usage", "revoke-table-usage", "revoke-watch-usage"):
        if name == "revoke-watch-usage":
            f.call("watch", "--pairs-dir", f.pairs, "--unknown", rc=2)
        else:
            cmd = "plan" if name == "revoke-plan-usage" else "table"
            f.call(cmd, f.path, "--out=" + str(f.out), "--unknown", rc=2)
        assert f.commands.committed_files(f.out)
        return
    elif name == "revoke-watch-input":
        f.pins.write_text("{")
        marker = f.commands.file_version(f.out / "COMPLETE")
        f.watch(1)
        assert f.commands.file_version(f.out / "COMPLETE") == marker
        line = shlex.split((f.out / "QUEUE.txt").read_text())
        assert "refused" in f.call("run-cell-guard", f.plan_file, *line[4:], rc=3)
        return
    elif name == "revoke-watch-definition":
        f.path.write_text("{")
        assert "NOTE:" in f.watch(4)
    elif name == "revoke-watch-held":
        f.pair.update(held=True, held_reason="Waiting.", reservation_held_until=(f.now + dt.timedelta(days=1)).isoformat())
        f.definition()
        f.call("plan", f.path, "--pins", f.pins, "--upstream", f.snapshot, "--files-dir", f.pairs, rc=1)
        assert "held" in f.watch()
    elif name == "revoke-watch-attention":
        f.save_releases([f.release(f.new, False)])
        assert "asset-pending" in f.watch(4)
    elif name == "revoke-watch-uptodate":
        f.table(out=f.out)
        assert "up-to-date" in f.watch()
        assert "TABLE.md" in f.commands.committed_files(f.out)
        return
    elif name in ("revoke-foreign-cells", "revoke-unlink"):
        target = f.out / "other.cells"
        if name == "revoke-unlink":
            target.mkdir()
        else:
            target.write_bytes(b"my notes")
        assert str(target) in f.call("plan", f.path, rc=1)
        assert target.is_dir() if name == "revoke-unlink" else target.read_bytes() == b"my notes"
    elif name in ("revoke-plan-input", "revoke-table-input"):
        f.path.write_text("{")
        marker = f.commands.file_version(f.out / "COMPLETE")
        if name == "revoke-plan-input":
            f.call("plan", f.path, "--out", f.out, rc=1)
        else:
            f.call("table", f.path, f.campaign, "--out", f.out, rc=1)
        assert marker == f.commands.file_version(f.out / "COMPLETE")
        assert "incomplete" in f.call("quote-check", f.output, f.out / "provenance.json", rc=1)
        return
    else:
        f.plan()
        if name == "queue-recheck":
            (f.pairs / f.pair["arms"][0]["file"]["name"]).unlink()
            assert "UNWITNESSED:file-sha" in f.watch(4)
            assert "QUEUE.txt" not in f.commands.committed_files(f.out)
            return
        (f.out / ("example.cells" if name == "cells-edited" else "QUEUE.txt")).write_text("changed")
        assert "unowned report file" in f.watch(4)
    f.retired()


@cases("snapshot-future-fetch snapshot-future-release snapshot-expired snapshot-channel snapshot-target snapshot-null "
       "snapshot-entry snapshot-lower snapshot-older-rc snapshot-stable-rc")
def snapshot_invalid(f, name):
    future = (f.now + dt.timedelta(days=1)).isoformat()
    changes, reason = {
        "snapshot-future-fetch": ({"fetched_at": future}, "fetch time"),
        "snapshot-future-release": ({"published_at": future}, "publication time"),
        "snapshot-expired": ({"fetched_at": "2000-01-01T00:00:00Z"}, "fetch time"),
        "snapshot-channel": ({"channel": "nightly"}, "channel"),
        "snapshot-target": ({"target_artifact": "other"}, "target artifact"),
        "snapshot-null": ({"tag": None}, "tag"),
        "snapshot-entry": ({}, "malformed"),
        "snapshot-lower": ({"tag": "b99000"}, "lower"),
        "snapshot-older-rc": ({"tag": "b99000-rc2", "artifact_available": False}, "lower"),
        "snapshot-stable-rc": ({"tag": "b100002-rc1"}, "prerelease"),
    }[name]
    f.update_snapshot(**changes)
    if name == "snapshot-entry":
        write(f.snapshot, {NATIVE_ARMS[0]: []})
    result = f.plan("UNWITNESSED:version-stale")
    assert any(reason in e["field"] and e["status"] == "UNWITNESSED" for e in result["checks"]["version-stale"])


@cases("offline-date offline-no-date offline-empty offline-absent offline-source stable-preview nightly-preview "
       "equal-version-time equal-build-time preview-order")
def observed_releases(f, name):
    if name == "preview-order":
        key = f.commands.tag_order
        for base in ("v0.20.10", "b13132"):
            assert key(base + "-dev1") < key(base + "-rc2") < key(base + "-rc11") < key(base)
            assert key(base + "-nightly.2") < key(base + "-nightly.10") < key(base)
        assert key("b100-alpha2") < key("b100-alpha11") < key("b100")
        assert key("b100-snapdragon") == key("b100")
        return
    if name in ("offline-date", "offline-no-date"):
        saved = f.saved / (NATIVE_ARMS[0] + ".json")
        if name == "offline-date":
            f.save_releases([f.release(f.old)], fetched_at="2000-01-01T00:00:00Z")
        else:
            write(saved, [f.release(f.old)])
        os.utime(saved, None)
        assert "UNWITNESSED:version-stale" in f.watch(4)
        return
    if name == "offline-empty":
        f.save_releases([])
    elif name == "offline-absent":
        # Nonempty release list, but no published release in the arm's channel.
        f.save_releases([f.release(f.old, draft=True)])
    elif name == "offline-source":
        f.save_releases([f.release(f.old)], fetch_host="fixture-fetcher", fetch_command=["release-reader"])
    elif name == "stable-preview":
        f.save_releases([f.release(f.new + "-dev1"), f.release(f.old)])
    elif name == "nightly-preview":
        f.pair["arms"][0]["channel"] = "nightly"
        f.definition()
        f.save_releases([f.release(f.new + "-rc2", prerelease=True)])
    elif name == "equal-version-time":
        f.pair = f.mixed
        f.pair["arms"][0].update(version="newest-release", build="v8.0.0")
        f.definition()
        f.save_releases([f.release("v9.0.2"), f.release("v9.0.10")], ARMS[0])
    elif name == "equal-build-time":
        f.pair["arms"][0]["version"] = {"fixed": f.old_build, "why": "Fixture release."}
        f.pair["arms"][1]["version"] = "newest-release"
        f.definition()
        f.save_releases([f.release("b99999"), f.release("b100000")], NATIVE_ARMS[1])
    if name in ("offline-empty", "offline-absent"):
        assert "UNWITNESSED:version-stale" in f.watch(4)
        assert json.loads(f.home_snapshot.read_text())[NATIVE_ARMS[0]]["tag"] is None
    elif name in ("nightly-preview", "equal-version-time", "equal-build-time"):
        f.watch(4)
        tag = ("b100000" if name == "equal-build-time" else "v9.0.10" if name == "equal-version-time"
               else f.new + "-rc2")
        rt = {"equal-build-time": NATIVE_ARMS[1], "equal-version-time": ARMS[0]}.get(name, NATIVE_ARMS[0])
        assert json.loads(f.home_snapshot.read_text())[rt]["tag"] == tag
    else:
        assert "up-to-date" in f.watch()
        observation = json.loads(f.home_snapshot.read_text())[NATIVE_ARMS[0]]
        assert observation["tag"] == f.old
        if name == "offline-source":
            assert observation.get("fetch_host") == "fixture-fetcher" and observation.get("fetch_command") == ["release-reader"]
            assert observation.get("read_host") and "--offline" in observation.get("read_command", [])


@cases("registry-release binary-sha archive-inference generic-binary bench-not-cli newest-with-plan newest-no-plan")
def registry_witness(f, name):
    arm = f.pair["arms"][1]
    entry = f.registry["llama.cpp"][arm["build"]]
    if name in ("newest-with-plan", "newest-no-plan"):
        if name == "newest-with-plan":
            f.plan()
        f.register()
        f.table(rc=1, approved=name == "newest-with-plan")
        assert json.loads(f.prov.read_text())["blocked"] == ["MISMATCH:engine-off"]
        return
    if name == "bench-not-cli":
        entry["llama_cli_sha256"] = "f" * 64
        write(f.pins, f.registry)
        # A prompt record with the stage-one SHA still passes the record gate.
        f.pair = f.mixed
        prompt = f.pairs / f.prompt_name
        sha = f.commands.file_hash(prompt)
        f.pair["basis"].update(regime="cold", input={"kind": "prompt", "file": f.prompt_name, "sha256": sha})
        original, records, logs = fixture(f.pairs)
        write(f.pins, f.registry)
        for i, r in enumerate(records):
            r["conditions"].update(inputKind="prompt", engineCommand="engine --prompt", textCheck={"status": "PASS"})
            if r["conditions"].pop("contextTokensBasis", None):
                r["conditions"]["contextTokens"] = 2048  # llama-cli's -c, no llama-bench basis
            r["metrics"]["coldRun"] = True
            r["provenance"].update(promptSha256=sha, promptFile=f.prompt_name)
            log = ("load: using device GPUOpenCL (fixture)\nload: OpenCL model buffer size = 10 MiB\n"
                   "load: offloaded 4/4 layers to GPU" if i % 2 else logs[i].split("BenchmarkInfo:")[0])
            write(f.campaign / f"trial-{i}.json", r)
            (f.campaign / f"trial-{i}.log").write_text(log + f"\ntrial {i}\n")
        f.definition()
        f.table(approved=False)
        return
    if name in ("registry-release", "archive-inference"):
        del entry["engine_version"]
        if name == "archive-inference":
            entry["artifact"] = "llama-b99999-bin-android-arm64-snapdragon.tar.gz"
        field = "registry release"
    else:
        sha = entry.pop("llama_bench_sha256")
        if name == "generic-binary":
            entry["binary_sha256"] = sha
        field = "registry binary sha256"
    write(f.pins, f.registry)
    result = f.plan("UNWITNESSED:binary-witness")
    failures = [e["field"] for e in result["checks"]["binary-witness"] if e["status"] != "PASS"]
    assert failures == [field]
    f.table(rc=1, approved=False)
    assert json.loads(f.prov.read_text())["blocked"] == ["UNWITNESSED:engine-off"]


@cases("fixed-reason record-label stale-label literal-list")
def markdown_gate(f, name):
    arm = f.pair["arms"][1]
    if name == "fixed-reason":
        arm["version"]["why"] = "Observed 888 tok/s"
        f.definition()
        f.call("plan", f.path, rc=1)
        assert not (f.out / "PLAN.md").exists()
        f.table(rc=1, approved=False)
    elif name == "record-label":
        filename = "sample-888.gguf"
        (f.pairs / arm["file"]["name"]).rename(f.pairs / filename)
        arm["file"]["name"] = filename
        f.definition()
        for i in (1, 3, 5):
            record = f.records[i]
            record["model"]["file"] = filename
            write(f.campaign / f"trial-{i}.json", record)
        f.table(approved=False)
        assert filename in (f.report / "TABLE.md").read_text()
        return
    elif name == "stale-label":
        f.mark(shown="old | 888 tok/s")
        f.table(rc=1, approved=False)
    else:
        f.approve()
        prov = json.loads(f.prov.read_text())
        text = (f.report / "TABLE.md").read_text()
        text = text.removesuffix(f.commands.value_binding(prov) + "\n")
        prov["literals"] = []
        text += f.commands.value_binding(prov) + "\n"
        prov["table_sha256"] = f.commands.digest(text.encode())
        assert f.commands.quote_check(text, prov, [], "protocol") == 1
        return
    assert not (f.report / "TABLE.md").exists() and not (f.report / "COMPLETE").exists()


@cases("protect-snapshot protect-fill protect-plan protect-table protect-alias protect-usage protect-child protect-json")
def protected_output(f, name):
    target = f.registry_file if name != "protect-fill" else f.root / "environment.lock.json"
    original = target.read_bytes()
    if name == "protect-snapshot":
        f.call("watch", "--pairs-dir", f.pairs, "--offline", f.saved, "--snapshot", target, rc=2)
    elif name == "protect-fill":
        f.approve()
        f.call("fill", f.template, f.prov, "--out", target, rc=1)
    elif name == "protect-json":
        f.call("check", f.path, f.campaign, "--json", target, rc=1)
    else:
        path = f.registry_file.parent
        if name == "protect-alias":
            path = f.root / "alias"
            path.symlink_to(f.registry_file.parent, target_is_directory=True)
        if name == "protect-child":
            path = path / "other"
        if name == "protect-table":
            output = f.call("table", f.path, f.campaign, "--out", path, rc=1)
        else:
            if name == "protect-usage":
                assert "--bad" in f.call("plan", f.path, "--out", path, "--bad", rc=2)
                assert original == target.read_bytes() and not (path / "PLAN.md").exists()
                return
            output = f.call("plan", f.path, "--out", path, rc=1)
        assert "protected destination" in output and not (path / "PLAN.md").exists()
    assert original == target.read_bytes()


@cases("runner-warm runner-cold runner-ios device-missing device-selected")
def runner_basis(f, name):
    if name == "device-selected":
        f.plan()
        argv = shlex.split((f.out / "QUEUE.txt").read_text())
        assert argv[:3] == ["./bench", "pair", "run-cell-guard"] and (f.root / argv[3]).samefile(f.plan_file)
        assert argv[4:7] == ["--", "./bench", "matrix"] and (f.root / argv[7]).samefile(f.out / "example.cells")
        assert argv[8:] == ["--campaign", argv[9]] and argv[9].startswith("pair-example-")
        plan = json.loads(f.plan_file.read_text())
        assert plan["runner_env"] == {"BENCH_ANDROID_SERIAL": "fixture", "BENCH_EXTRA_PINS": "pairs/local/pins.json"}
        return
    if name == "device-missing":
        f.pair["device"]["serial_key"] = "UNSET_DEVICE_SERIAL"
        with patch.dict(os.environ, UNSET_DEVICE_SERIAL=""):
            f.plan("UNWITNESSED:device-off")
        return
    if name == "runner-ios":
        f.pair["device"]["platform"] = "ios"
        f.pair["basis"]["runs"] = 1
        tag = f.old
        lock_path = f.root / "environment.lock.json"
        lock = json.loads(lock_path.read_text())
        lock["arms"]["llama.cpp"]["ios"] = {"tag": tag, "artifact_sha256": "c" * 64}
        write(lock_path, lock)
        for arm in f.pair["arms"]:
            arm.update(build=tag, version={"fixed": tag, "why": "Fixture release."})
        plan = f.plan("MISMATCH:runner-cannot-honor")
        assert {e["field"] for e in plan["checks"].get("runner-cannot-honor", [])} == {"launcher ignores model file"}
        return
    f.pair = f.mixed
    regime = name.split("-")[1]
    f.pair["basis"]["regime"] = regime
    if regime == "warm":
        # LiteRT-LM's native-benchmark row honors warm through regime=warm (run_cell.py --regime warm);
        # llama-bench is warm by itself and its P + D cache fits the basis context
        plan = f.plan()
        assert not plan["checks"].get("runner-cannot-honor")
        assert [e["status"] for e in plan["checks"]["context-off"]] == ["PASS"]
        rows = (f.out / "example.cells").read_text().splitlines()
        assert ["regime=warm" in row.split() for row in rows] == [True, False], rows
        return
    plan = f.plan("MISMATCH:runner-cannot-honor")
    assert [e["arms"] for e in plan["checks"]["runner-cannot-honor"]] == [[ARMS[1]]]
    # a cold basis writes no regime= on the LiteRT-LM row: its cells bytes stay what they were
    with patch.object(f.commands, "ROOT", f.root):
        row = f.commands.matrix_row(f.pair, f.pair["arms"][0], plan["resolved"][ARMS[0]],
                                    f.pairs / f.pair["arms"][0]["file"]["name"], "native-benchmark-1024x256")
    assert "regime=" not in row and " litert-lm " in row, row


@cases("wrong-basename planned-model-id planned-binary planned-version planned-build planned-model-sha matrix-off "
       "watch-blocked-retake watch-retake watch-signing watch-build watch-pending new-format")
def isolated_gates(f, name):
    if name == "wrong-basename":
        paths = {a["file"]["name"]: str(f.pairs / a["file"]["name"]) for a in f.pair["arms"]}
        wanted = f.pair["arms"][0]["file"]["name"]
        wrong = f.pairs / "wrong.litertlm"
        shutil.copyfile(paths[wanted], wrong)
        paths[wanted] = str(wrong)
        (f.root / "ops").mkdir()
        write(f.root / "ops/local-paths.json", paths)
        plan = f.plan("MISMATCH:file-sha", files=False)
        assert [e["field"] for e in plan["checks"]["file-sha"] if e["status"] != "PASS"] == ["file.name"]
    elif name.startswith("planned-"):
        plan = f.plan()
        r = f.records[0]
        pin = plan["resolved"][NATIVE_ARMS[0]]
        if name == "planned-model-id":
            r["provenance"]["harness"] = "android/bench/run_cell.py"
            r["model"]["file"] = pin["model_id"].replace("/", "_") + "_" + pin["file"]
            r["model"]["id"] = "unrelated"
        elif name == "planned-binary":
            r["engineArtifact"] = "f" * 64
        elif name == "planned-version":
            r["engineVersion"] = "v7.0.0"
        elif name == "planned-build":
            r["conditions"]["engineBuild"] = "v7.0.0"
        else:
            r["model"]["sha256"] = "f" * 64
        write(f.campaign / "trial-0.json", r)
        report = f.out / "checks.json"
        f.call("check", f.path, f.campaign, "--pins", f.pins, "--plan", f.plan_file, "--json", report, rc=1)
        entries = json.loads(report.read_text())["diagnostic_not_quotable"]["checks"]["plan-off"]
        expected = {"model-id": "model.id", "binary": "binary_sha256", "version": "version",
                    "build": "build", "model-sha": "model_sha256"}[name.removeprefix("planned-")]
        assert [e["field"] for e in entries if e["status"] == "MISMATCH"] == [expected]
    elif name == "matrix-off":
        f.pair["arms"][0]["model_id"] = "bad token"
        f.plan("MISMATCH:matrix-off")
    elif name.startswith("watch-"):
        if name in ("watch-retake", "watch-blocked-retake"):
            f.register()
        if name == "watch-blocked-retake":
            (f.pairs / f.pair["arms"][0]["file"]["name"]).unlink()
        if name == "watch-signing":
            f.pair["device"]["platform"] = "ios"
            f.definition()
        release = f.release(f.new, available=name != "watch-pending")
        if name == "watch-signing":
            release["assets"] = [{"name": f"llama-{f.new}-xcframework.zip"}]
        f.save_releases([release])
        if name == "watch-retake":
            assert f"retake-needed {NATIVE_ARMS[0]} {f.old_build} -> {f.new}" in f.watch(3)
            assert f"engine-build={f.new_build}" in (f.out / "example.cells").read_text()
            assert json.loads(f.plan_file.read_text())["runner_env"]["BENCH_ANDROID_SERIAL"] == "fixture"
            assert json.loads(f.plan_file.read_text())["upstream_sha256"] == f.commands.file_hash(f.home_snapshot)
            for i in (0, 2, 4):
                r = f.records[i]
                r["engineVersion"] = r["conditions"]["engineBuild"] = f.new_build
                write(f.campaign / f"trial-{i}.json", r)
            f.table()
            assert "STALE" not in (f.report / "TABLE.md").read_text()
        else:
            output = f.watch(4)
            expected = {"watch-pending": "asset-pending", "watch-signing": "needs-signing",
                        "watch-build": "build-needed", "watch-blocked-retake": "plan blocked: UNWITNESSED:file-sha"}
            assert expected[name] in output and not (f.out / "QUEUE.txt").exists()
    else:
        args = ["new", "next", "--from", f.path, "--arm-file", f"{NATIVE_ARMS[0]}=test.unknown,{'a'*64},32"]
        message = f.call(*args)
        assert f"format-unsupported {NATIVE_ARMS[0]}: tensor manifest (.unknown)" in message.splitlines()
        assert f"accuracy-pending {NATIVE_ARMS[1]}: tensor manifest (.gguf)" in message.splitlines()
        assert "owner-decision: sitting tolerance" in message
        scaffold = json.loads((f.pairs / "next.pair.json").read_text())
        assert all(scaffold[k] is None for k in ("bits", "accuracy", "reference"))
        assert scaffold["arms"][0]["file"]["bytes"] == 32 and scaffold["basis"]["sitting_tolerance_pct"] is None
        f.call(*args, rc=1)


@cases("plan-stale plan-pending plan-fixed plan-file-missing plan-file-size plan-file-hash plan-bits "
       "plan-manifest plan-score plan-limit plan-prompt-missing plan-prompt-sha plan-reference "
       "plan-llama-context plan-noise-missing plan-noise-sha plan-noise-internal")
def preflight(f, name):
    arm = f.pair["arms"][0]
    local = f.pairs / arm["file"]["name"]
    slug = None
    if name.startswith("plan-prompt-"):
        f.pair["basis"].update(regime="cold", input={"kind": "prompt", "file": f.prompt_name,
                                                     "sha256": f.commands.file_hash(f.pairs / f.prompt_name)})
    if name == "plan-stale":
        f.update_snapshot(tag=f.new)
        slug = "MISMATCH:version-stale"
    elif name == "plan-pending":
        f.update_snapshot(tag=f.new, artifact_available=False)
    elif name == "plan-fixed":
        arm["version"] = {"fixed": f.old_build, "why": "Reviewed " + f.old_build}
        f.snapshot.unlink()
    elif name == "plan-file-missing":
        local.unlink()
        slug = "UNWITNESSED:file-sha"
    elif name in ("plan-file-size", "plan-file-hash"):
        local.write_bytes(bytes(64 if name == "plan-file-hash" else 65))
        slug = "MISMATCH:file-sha"
    elif name == "plan-bits":
        f.pair["bits"][NATIVE_ARMS[0]]["groups"]["text_decoder_blocks"] = 8
        slug = "MISMATCH:bits-unmatched"
    elif name == "plan-manifest":
        f.pair["bits"][NATIVE_ARMS[0]]["manifest"] = None
        slug = "UNWITNESSED:bits-unmatched"
    elif name == "plan-score":
        f.pair["accuracy"]["arms"][NATIVE_ARMS[0]]["path"] = None
        slug = "UNWITNESSED:accuracy-missing"
    elif name == "plan-limit":
        f.pair["accuracy"]["max_loss"] = 0
        slug = "MISMATCH:accuracy-limit"
    elif name == "plan-prompt-missing":
        (f.pairs / f.prompt_name).unlink()
        slug = "UNWITNESSED:input-missing"
    elif name == "plan-prompt-sha":
        f.pair["basis"]["input"]["sha256"] = "f" * 64
        slug = "MISMATCH:input-missing"
    elif name == "plan-llama-context":
        # llama-bench would size a P + D = 1280 cache: a basis context below it fails before the phone
        f.pair["basis"]["context_tokens"] = 1024
        slug = "MISMATCH:context-off"
    elif name == "plan-noise-missing":
        f.pair["audience"] = "shared"
        del f.pair["basis"]["noise"]
        slug = "UNWITNESSED:noise-missing"
    elif name == "plan-noise-sha":
        f.pair["basis"]["noise"]["sha256"] = "f" * 64
        slug = "UNWITNESSED:noise-unwitnessed"
    elif name == "plan-noise-internal":
        del f.pair["basis"]["noise"]  # an internal row may plan without it
    else:
        f.pair["reference"] = dict(what="release", url_or_id="reference", sha256="a" * 64)
        arm["reference_sha256"] = "b" * 64
        slug = "MISMATCH:reference-off"
    result = f.plan(slug)
    if name == "plan-pending":
        assert result["resolved"][NATIVE_ARMS[0]]["build"] == f.old_build and "tag seen, artifact pending" in (f.out / "PLAN.md").read_text()
    if name == "plan-fixed":
        f.table()
        assert "Reviewed " + f.old in (f.report / "TABLE.md").read_text()


@cases("fill-digits fill-typed fill-unknown fill-claim fill-fresh fill-expired fill-blocked stale-internal stale-shared stale-public")
def draft_gate(f, name):
    audience = name.removeprefix("stale-") if name.startswith("stale-") else "internal"
    if name == "fill-expired":
        f.pair["bits"][NATIVE_ARMS[0]]["manifest"] = None
        f.pair["accepted"] = [dict(slug="bits-unmatched", arm=NATIVE_ARMS[0], file_sha256=f.pair["arms"][0]["file"]["sha256"],
                                   audience="internal", expires="9999-12-31", reason="Awaiting evidence.", decided_by="reviewer")]
    f.approve(audience)
    before = f.output.read_bytes()
    if name == "fill-digits":
        metrics = [(NATIVE_ARMS[0], "version"), (NATIVE_ARMS[1], "file"), (NATIVE_ARMS[0], "prefill"), (NATIVE_ARMS[1], "decode"),
                   (NATIVE_ARMS[0], "ratio.prefill"), (NATIVE_ARMS[0], "ratio.decode")]
        f.template.write_text("\n".join(f"[[pair:example.{rt}.{metric}]]" for rt, metric in metrics))
        f.fill("--claim", "protocol", "--fresh", "--upstream", f.snapshot)
        table = (f.report / "TABLE.md").read_text()
        assert all(line in table for line in f.output.read_text().splitlines())
    elif name == "fill-typed":
        f.template.write_text(f"1.01 and [[pair:example.{NATIVE_ARMS[0]}.decode]]")
        f.fill(rc=1)
    elif name == "fill-unknown":
        for spec in ("example.unknown.decode", f"example.{NATIVE_ARMS[0]}.memory", f"other.{NATIVE_ARMS[0]}.decode"):
            f.template.write_text(f"[[pair:{spec}]]")
            f.fill(rc=1)
    elif name == "fill-claim":
        f.fill("--claim", "real-text", rc=1)
    elif name == "fill-fresh":
        other = f.root / "fresh.json"
        write(other, {NATIVE_ARMS[0]: dict(f.observation, tag=f.new, target_artifact=f.asset(f.new))})
        assert "version-stale" in f.fill("--fresh", other, rc=1)
    elif name == "fill-blocked":
        r = f.records[0]
        r["metrics"]["coldRun"] = True
        write(f.campaign / "trial-0.json", r)
        f.table(rc=1)
        f.fill(rc=1)
    elif name == "fill-expired":
        prov = json.loads(f.prov.read_text())
        prov["marks"][0]["expires"] = "2000-01-01"
        prov["evidence_sha256"] = f.commands.evidence_digest(prov)
        write(f.prov, prov)
        reseal_member(f.prov)
        assert "expired" in f.fill(rc=1)
    else:
        f.mark()
        if audience == "internal":
            f.table()
            assert "STALE" in (f.report / "TABLE.md").read_text()
            f.fill()
            assert "Stale comparison." in f.output.read_text()
        else:
            assert "STALE" in f.fill(rc=1)
            assert "STALE" in f.quote(rc=1)
            assert "MISMATCH:version-stale" in f.table(rc=1)
    if name not in ("fill-digits", "stale-internal"):
        assert f.output.read_bytes() == before



@cases("runner-prompt-regime runner-prompt-binary runner-extra-pins")
def runner_details(f, name):
    if name == "runner-extra-pins":
        write(f.registry_file, {"llama.cpp": {f.old_build: f.registry["llama.cpp"][f.old_build]}})
        f.plan("MISMATCH:runner-cannot-honor")
        return
    if name == "runner-prompt-regime":
        f.pair = f.mixed
    else:
        f.registry["llama.cpp"][f.old_build]["llama_cli_sha256"] = "c" * 64
        write(f.pins, f.registry)
    f.pair["basis"].update(regime="cold", input={"kind": "prompt", "file": f.prompt_name,
                                                 "sha256": f.commands.file_hash(f.pairs / f.prompt_name)})
    plan = f.plan("MISMATCH:runner-cannot-honor")
    expected = "runner regime" if name == "runner-prompt-regime" else "launched CLI / required bench binary"
    assert [e["field"] for e in plan["checks"]["runner-cannot-honor"] if e["status"] == "MISMATCH"] == [expected]


@cases("live-reader-error live-fetch-identity")
def live_reader(f, name):
    # Exercise the live path with the release reader replaced at its API boundary.
    args = ["watch", "--pairs-dir", f.pairs, "--pins", f.pins]
    with patch.object(f.commands, "fetch_releases") as reader:
        if name == "live-reader-error":
            reader.side_effect = OSError("upstream unavailable")
            assert "UNWITNESSED:version-stale" in f.call(*args, rc=4)
        else:
            reader.return_value = [f.release(f.old)]
            assert "up-to-date" in f.call(*args)
            entry = json.loads(f.home_snapshot.read_text())[NATIVE_ARMS[0]]
            assert entry.get("fetch_host") == f.commands.socket.gethostname()
            assert entry.get("fetch_command") == reader.call_args.args[0]


@cases("watch-valid-queue watch-completed-retake watch-asset-name watch-asset-state")
def more_watch(f, name):
    if name == "watch-valid-queue":
        f.plan()
        assert "up-to-date" in f.watch()
        assert f.plan_file.is_file(), "up-to-date must revalidate and retain the valid queue"
        plan = json.loads(f.plan_file.read_text())
        assert plan["upstream_sha256"] == f.commands.file_hash(f.home_snapshot)
        assert plan["queue_sha256"] == f.commands.file_hash(f.out / "QUEUE.txt")
    elif name == "watch-completed-retake":
        f.register()
        f.save_releases([f.release(f.new)])
        f.watch(3)
        for i in (0, 2, 4):
            r = f.records[i]
            r["engineVersion"] = r["conditions"]["engineBuild"] = f.new_build
            write(f.campaign / f"trial-{i}.json", r)
        f.table(out=f.out)
        assert "up-to-date" in f.watch()
        assert "up-to-date" in f.watch()
        assert "TABLE.md" in f.commands.committed_files(f.out)
        assert "QUEUE.txt" not in f.commands.committed_files(f.out)
    else:
        asset = {"name": "other.tar.gz"} if name == "watch-asset-name" else {"name": f.asset(f.new), "state": "open"}
        f.save_releases([f.release(f.new, assets=[asset])])
        assert "asset-pending" in f.watch(4)
        assert json.loads(f.home_snapshot.read_text())[NATIVE_ARMS[0]]["artifact_available"] is False


@cases("no-plan-stage-one android-record-basename numeric-version-hole")
def record_compatibility(f, name):
    if name == "no-plan-stage-one":
        (f.root / "environment.lock.json").unlink()
        f.table(approved=False)
        return
    if name == "numeric-version-hole":
        tag = "8.0"
        f.pair["arms"][0]["version"] = {"fixed": tag, "why": "Fixture release."}
        f.pair["arms"][0]["build"] = tag
        f.registry["llama.cpp"][tag] = dict(f.registry["llama.cpp"][f.old_build], engine_version=tag)
        write(f.pins, f.registry)
        for i in (0, 2, 4):
            r = f.records[i]
            r["engineVersion"] = r["conditions"]["engineBuild"] = tag
            write(f.campaign / f"trial-{i}.json", r)
        f.approve()
        f.template.write_text(f"Release [[pair:example.{NATIVE_ARMS[0]}.version]]")
        f.fill()
        assert f.output.read_text() == "Release 8.0"
        f.template.write_text(f"[[pair:example.{NATIVE_ARMS[0]}.version]] tok/s")
        f.fill(rc=1)
        return
    plan = f.plan()
    pin = plan["resolved"][NATIVE_ARMS[0]]
    r = f.records[0]
    r["provenance"]["harness"] = "android/bench/run_cell.py"
    r["model"]["id"] = pin["model_id"]
    r["model"]["file"] = pin["model_id"].replace("/", "_") + "_" + pin["file"]
    write(f.campaign / "trial-0.json", r)
    f.table()
    r["model"]["file"] = "other_" + pin["file"]
    write(f.campaign / "trial-0.json", r)
    assert "MISMATCH:file-sha" in f.table(rc=1)


@cases("revoke-invalid-id watch-invalid-filename")
def invalid_destinations(f, name):
    f.seed_outputs()
    if name == "revoke-invalid-id":
        f.call("plan", f.pairs / "invalid name.pair.json", "--out", f.out, rc=1)
        f.retired()
    elif name == "watch-invalid-filename":
        write(f.pairs / "bad name.pair.json", f.pair)
        # Neither an invalid filename nor a malformed prior queue may skip retirement.
        f.watch(4)
        f.retired()


@cases("semver-downgrade malformed-watch-mark")
def approval_inputs(f, name):
    if name == "semver-downgrade":
        pin = dict(policy="newest-release", version="v0.20.10", channel="nightly", target_artifact="source")
        for tag in ("v0.20.2-rc1", "v0.20.2-dev", "v0.20.10-nightly.11"):
            entry = dict(f.observation, channel="nightly", target_artifact="source", tag=tag, artifact_available=False)
            assert f.commands.freshness(pin, entry, 24) == ("unwitnessed", "upstream tag is lower than the pin")
    else:
        f.plan()
        write(f.out / "STALE.json", {})
        assert "invalid-input" in f.watch(4)
        f.retired()


@cases("case-repository case-tracked-child case-reserved case-results")
def case_paths(f, name):
    repo = f.root / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for rel in ("android/engine-pins.json", "environment.lock.json", "results/summary.json"):
        target = repo / rel
        target.parent.mkdir(exist_ok=True)
        write(target, {})
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    alias = f.root / "CHECKOUT"
    with patch.object(f.commands, "ROOT", repo):
        if name == "case-results":
            dest = alias / "Results/PAIRS/example"
            try:
                assert f.commands.safe_destination(dest) == dest
            except ValueError as error:
                raise AssertionError(f"refused the pair output root: {error}") from error
            return
        if name == "case-reserved":
            paths = [repo / "Results/Pairs" / n for n in ("TABLE.MD", "pRoVeNaNcE.JSON", "A.CELLS", "complete")]
        elif name == "case-repository":
            paths = [alias / "android/engine-pins.json", alias / "ENVIRONMENT.LOCK.JSON"]
        else:
            paths = [alias / "ANDROID/new/output"]
        for path in paths:
            try:
                f.commands.standalone_destination(path)
            except ValueError as error:
                assert "reserved" in str(error) or "protected" in str(error)
            else:
                raise AssertionError(f"accepted protected path {path}")


@cases("alias-plan-links alias-table-links plan-definition-location")
def linked_paths(f, name):
    alias = f.root / "nested/alias"
    alias.parent.mkdir()
    alias.symlink_to(f.root, target_is_directory=True)
    if name == "plan-definition-location":
        f.plan()
        other = f.root / "copy"
        shutil.copytree(f.pairs, other)
        result = f.call("table", other / f.path.name, f.campaign, "--plan", f.plan_file,
                        "--pins", f.pins, "--out", f.report, rc=1)
        assert "belongs to another definition" in result
        return
    if name == "alias-plan-links":
        f.call("plan", f.path, "--pins", f.pins, "--upstream", f.snapshot, "--files-dir", f.pairs,
               "--out", alias / f.out.relative_to(f.root))
        plan = json.loads(f.plan_file.read_text())
        assert (f.out / plan["snapshot_file"]).exists() and (f.out / plan["snapshot_file"]).samefile(f.home_snapshot)
        assert (f.out / plan["definition_file"]).samefile(f.path)
    else:
        f.plan()
        f.table(out=alias / f.report.relative_to(f.root))
        prov = json.loads(f.prov.read_text())
        assert (f.report / prov["definition_file"]).samefile(f.path)
        assert (f.report / prov["plan_file"]).samefile(f.plan_file)
        f.fill()


@case("fetch-lock-timeout")
def fetch_lock_timeout(f):
    import fcntl
    f.plan()
    def upstream(command, **options):
        assert command[:2] == ["gh", "api"] and 0 < options.get("timeout", 0) <= 60
        fd = os.open(f.out, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise AssertionError("watch still has its lock during fetch") from error
        finally:
            os.close(fd)
        raise subprocess.TimeoutExpired(command, options["timeout"])
    with patch.object(subprocess, "check_output", side_effect=upstream) as fetch:
        message = f.call("watch", "--pairs-dir", f.pairs,
                         "--files-dir", f.pairs, "--pins", f.pins, rc=4)
        fetch.assert_called_once()
    assert "UNWITNESSED:version-stale" in message
    f.retired()


@case("abbreviated-output")
def abbreviated_output(f):
    f.seed_outputs()
    custom = f.root / "other"
    msg = f.call("plan", f.path, "--ou", custom, "--files-dir", f.pairs,
                 "--upstream", f.snapshot, "--pins", f.pins, rc=2)
    assert "--ou" in msg and not custom.exists()
    assert (f.out / "QUEUE.txt").read_text() == "old output"


@cases("lock-retirement destination-retirement")
def early_retirement(f, name):
    f.plan()
    if name == "lock-retirement":
        def fail(directory):
            raise OSError(f"unavailable lock: {directory}")
        with patch.object(f.commands, "output_lock", side_effect=fail):
            assert "unavailable lock" in f.call("table", f.path, f.campaign, rc=1)
    else:
        target = f.registry_file.parent
        marker = f.commands.file_version(f.out / "COMPLETE")
        assert "protected destination" in f.call("table", f.path, f.campaign, "--out", target, rc=1)
        assert f.commands.file_version(f.out / "COMPLETE") == marker
        return
    f.retired()


@cases("guard-success guard-model guard-stale guard-plan guard-cells guard-command guard-registry guard-snapshot")
def guarded_queue(f, name):
    plan = f.plan()
    queue = shlex.split((f.out / "QUEUE.txt").read_text())
    assert queue[:3] == ["./bench", "pair", "run-cell-guard"] and queue[4] == "--"
    args = [queue[2], f.root / queue[3], *queue[4:]]
    if name == "guard-model":
        (f.pairs / f.pair["arms"][0]["file"]["name"]).write_bytes(b"x" * 64)
    elif name == "guard-stale":
        f.mark()
    elif name == "guard-plan":
        plan["verdict"] = "HELD"
        write(f.plan_file, plan)
    elif name == "guard-cells":
        (f.out / "example.cells").write_text("different cells")
    elif name == "guard-command":
        args[-1] += "-different"
    elif name == "guard-registry":
        f.register()
    elif name == "guard-snapshot":
        f.home_snapshot.write_bytes(b"{}")
    with patch("os.execve", return_value=0) as launch, patch("os.chdir"), patch.dict(os.environ, ROUNDS="wrong"):
        if name == "guard-success":
            f.call(*args)
            launch.assert_called_once()
            exe, argv, environment = launch.call_args.args
            assert exe == "./bench" and argv == queue[5:]
            assert environment["BENCH_ANDROID_SERIAL"] == plan["device_serial"] == "fixture"
            assert "ROUNDS" not in environment
            assert "BENCH_EXTRA_PINS" in environment and (f.root / environment["BENCH_EXTRA_PINS"]).samefile(f.pins)
        else:
            finding = {"guard-model": "MISMATCH:file-sha", "guard-stale": "MISMATCH:version-stale",
                       "guard-registry": "MISMATCH:engine-off"}.get(name, "MISMATCH:plan-off")
            assert finding in f.call(*args, rc=3)
            launch.assert_not_called()


@cases("receipt-record receipt-jsonl receipt-log receipt-arm-score receipt-reference receipt-manifest receipt-registry")
def evidence_receipt(f, name):
    ref = f.campaign / "trial-0.json"
    if name == "receipt-jsonl":
        target = ref.with_suffix(".jsonl")
        target.write_text(json.dumps(json.loads(ref.read_text())) + "\n")
        ref.unlink()
    else:
        target = {"receipt-record": ref, "receipt-log": ref.with_suffix(".log"),
                  "receipt-arm-score": f.pairs / f.pair["accuracy"]["arms"][NATIVE_ARMS[0]]["path"],
                  "receipt-reference": f.pairs / f.pair["accuracy"]["reference"]["path"],
                  "receipt-manifest": f.pairs / f.pair["bits"][NATIVE_ARMS[0]]["manifest"],
                  "receipt-registry": f.pins}[name]
    # No plan: approval of the row itself has to witness this input.
    f.table(approved=False)
    f.fill()
    before = f.output.read_bytes()
    receipts = json.loads(f.prov.read_text())["evidence_files"]
    assert any(not Path(r["path"]).is_absolute() and (f.report / r["path"]).samefile(target)
               and r["sha256"] == f.commands.file_hash(target) for r in receipts)
    with target.open("ab") as handle:
        handle.write(b" ")
    assert "MISMATCH:evidence-changed" in f.fill(rc=1)
    assert "MISMATCH:evidence-changed" in f.quote(rc=1)
    target.unlink()
    missing = "MISMATCH:evidence-changed" if name in ("receipt-record", "receipt-jsonl") else "UNWITNESSED:evidence-missing"
    assert missing in f.fill(rc=1)
    assert missing in f.quote(rc=1)
    assert f.output.read_bytes() == before


@case("legacy-provenance")
def legacy_provenance(f):
    f.table(approved=False)
    prov = json.loads(f.prov.read_text())
    del prov["checks"]
    write(f.prov, prov)
    reseal_member(f.prov)
    assert "regenerate with pair table" in f.fill(rc=1)
    assert "regenerate with pair table" in f.quote(rc=1)


@case("watch-foreign-labels")
def foreign_labels(f):
    f.table(out=f.out, approved=False)
    foreign = f.pairs / "other.pair.json"
    other = f.out.parent / "other"
    f.register()
    newer = copy.deepcopy(f.pair)
    newer["arms"][0]["build"] = f.new_build
    write(foreign, newer)
    for i in (0, 2, 4):
        r = f.records[i]
        r["engineVersion"] = r["conditions"]["engineBuild"] = f.new_build
        write(f.campaign / f"trial-{i}.json", r)
    f.call("table", foreign, f.campaign, "--pins", f.pins, "--out", other)
    for filename in ("TABLE.md", "provenance.json"):
        shutil.copyfile(other / filename, f.out / filename)
    # The copied row is valid in its own report.
    assert f.commands.provenance_input(other / "provenance.json")["labels"][NATIVE_ARMS[0]]["version"] == f.new_build
    assert not f.commands.committed_files(f.out)
    f.save_releases([f.release(f.new)])
    assert "unowned report file" in f.watch(4)
    f.retired()


@cases("serial-plan serial-mismatch serial-absent serial-raw first-run-absent")
def planned_device(f, name):
    f.plan()
    with patch.dict(os.environ, PAIR_TEST_SERIAL="different"):
        if name == "serial-plan":
            # The records' serialSha256 matches the planned serial.
            f.table()
            return
        for i, r in enumerate(f.records):
            if name == "serial-absent":
                del r["device"]["serialSha256"]
            elif name == "serial-mismatch":
                r["device"]["serialSha256"] = hashlib.sha256(b"different").hexdigest()
            elif name == "serial-raw":
                # The right serial, unhashed, is not a witness.
                del r["device"]["serialSha256"]
                r["device"]["serial"] = "fixture"
            else:
                del r["metrics"]["firstEver"]
            write(f.campaign / f"trial-{i}.json", r)
        expected = {"serial-absent": "UNWITNESSED:device-off", "serial-mismatch": "MISMATCH:device-off",
                    "serial-raw": "UNWITNESSED:device-off", "first-run-absent": "UNWITNESSED:regime-mixed"}[name]
        assert expected in f.table(rc=1)
        assert json.loads(f.prov.read_text())["blocked"] == [expected]


@cases("writer-android-native writer-android-prompt writer-ios registry-maximum")
def real_writer(f, name):
    if name == "registry-maximum":
        f.register()
        p = f.plan("MISMATCH:engine-off")
        assert any(e["field"] == "registry maximum release" and e["expected"] == f.new_build
                   for e in p["checks"]["engine-off"])
        return
    f.witnesses = f.commands.RUNNER_MISSING
    if name == "writer-android-prompt":
        f.pair = f.mixed
        f.pair["basis"].update(regime="cold", input={"kind": "prompt", "file": f.prompt_name,
                                                     "sha256": f.commands.file_hash(f.pairs / f.prompt_name)})
    elif name == "writer-ios":
        f.pair = f.mixed
        f.pair["device"]["platform"] = "ios"
    f.definition()
    written = {"model.bytes", "conditions.deviceReservation", "device.serialSha256", "accuracy.reference_model_sha256",
               "accuracy.yardstick", "accuracy.score", "accuracy.n", "metrics.firstEver=false"}
    if name == "writer-android-native":
        # The Android runner now writes every field a synthetic row needs.
        assert "runner-witness-missing" not in f.plan()["checks"]
        return
    finding = "UNWITNESSED:runner-witness-missing"
    output = f.call("plan", f.path, "--upstream", f.snapshot, "--files-dir", f.pairs, "--pins", f.pins, rc=1)
    assert finding in output and not (f.out / "QUEUE.txt").exists() and not list(f.out.glob("*.cells"))
    checks = json.loads(f.plan_file.read_text())["checks"]["runner-witness-missing"]
    for arm in f.pair["arms"]:
        entries = [e for e in checks if e["arms"] == [arm["runtime"]]]
        assert len(entries) == 1 and entries[0]["required"]
        fields = set(entries[0]["expected"])
        if name == "writer-android-prompt":
            assert {"provenance.promptFile", "provenance.promptSha256"} <= fields
            assert not fields & (written | {"conditions.contextTokens"})
            if arm["runtime"].startswith("litert-lm"):
                assert {"conditions.sampler", "conditions.chatTemplate", "conditions.thinking"} <= fields
        else:
            assert written | {"provenance.modelShaSource"} <= fields


@cases("digit-file digit-capture acceptance-words")
def labels_and_prose(f, name):
    if name == "acceptance-words":
        assert f.commands.safe_decision_text("The quality review finished faster.")
        for text in ("double", "twice", "half", "triple", "x-times", "percent", "three times faster",
                     "two-fold slower", "faster by twenty", "a half on 2026-01-01"):
            mark = {"reason": text, "decided_by": "reviewer"}
            assert f.commands.mark_problem(mark, "internal", {}) == "unsafe decision text", text
        return
    arm = f.pair["arms"][0]
    filename = "Gemma-4-E2B-Q4_K_M.gguf"
    (f.pairs / arm["file"]["name"]).rename(f.pairs / filename)
    arm["file"]["name"] = filename
    arm["model_id"] = "catalog/model-2"
    f.plan()
    printed = "catalog_model-2_" + filename if name == "digit-capture" else filename
    for i in (0, 2, 4):
        r = f.records[i]
        r["model"]["file"] = printed
        if name == "digit-capture":
            r["model"]["id"] = arm["model_id"]
            r["provenance"]["harness"] = "android/bench/run_cell.py"
        write(f.campaign / f"trial-{i}.json", r)
    f.table()
    f.template.write_text(f"[[pair:example.{NATIVE_ARMS[0]}.file]]")
    f.fill()
    assert f.output.read_text() == printed
    f.quote()
    f.output.write_text(printed.replace("E2B", "E3B"))
    assert "unparsed-number" in f.quote(rc=1)


@case("nested-json")
def nested_json(f):
    f.plan()
    marker = f.commands.file_version(f.out / "COMPLETE")
    f.path.write_text("[" * 2500 + "0" + "]" * 2500)
    text = f.call("plan", f.path, rc=1)
    assert "invalid-input" in text and "Traceback" not in text
    # Different Python builds allow different nesting depths. Exercise the
    # decoder's recursion exception even on builds which parsed this input.
    with patch.object(f.commands, "decode_json", side_effect=RecursionError("nested JSON")):
        text = f.call("plan", f.path, rc=1)
        assert "invalid-input" in text and "nested JSON" in text
    assert f.commands.file_version(f.out / "COMPLETE") == marker
    line = shlex.split((f.out / "QUEUE.txt").read_text())
    assert "refused" in f.call("run-cell-guard", f.plan_file, *line[4:], rc=3)


@cases("publish-plan publish-table incomplete-plan incomplete-table")
def completion(f, name):
    if name.startswith("publish"):
        target = f.out if name == "publish-plan" else f.report
        order = []
        original = os.link
        def observe(source, dest):
            if Path(dest).parent == target and not Path(dest).name.startswith(".pair-"):
                order.append(Path(dest).name)
                assert Path(source).parent.samefile(target)
                if Path(dest).name in ("QUEUE.txt", "example.cells"):
                    assert (target / "plan.json").is_file()
                if Path(dest).name == "provenance.json":
                    assert (target / "TABLE.md").is_file()
            return original(source, dest)
        with patch("os.link", side_effect=observe):
            if name == "publish-plan":
                f.plan()
            else:
                f.table(approved=False)
        assert order[-1] == "COMPLETE", order
        assert set(order[:-1]) - {"releases.snapshot.json"} == set(json.loads((target / "COMPLETE").read_text())["files"])
    elif name == "incomplete-plan":
        f.plan()
        argv = shlex.split((f.out / "QUEUE.txt").read_text())
        (f.out / "COMPLETE").unlink()
        with patch("os.execve", side_effect=AssertionError("incomplete queue launched")):
            assert "incomplete" in f.call("run-cell-guard", f.plan_file, *argv[4:], rc=3)
        f.retired()
    else:
        f.table(approved=False)
        (f.report / "COMPLETE").unlink()
        assert "incomplete" in f.fill(rc=1)
        f.retired(f.report)


@cases("held-current held-expired held-no-reservation")
def held_reservation(f, name):
    f.pair.update(held=True, held_reason="Scheduled.")
    if name != "held-no-reservation":
        f.pair["reservation_held_until"] = (f.now + dt.timedelta(days=1 if name == "held-current" else -1)).isoformat()
    f.definition()
    if name == "held-current":
        assert "held Scheduled." in f.watch()
    else:
        assert "UNWITNESSED:reservation-expired-or-missing" in f.watch(4)
    f.retired()


@case("queue-dispatch")
def queue_dispatch(f):
    f.plan()
    # Dispatch the generated line and let the guard exec a fixture matrix receiver.
    # The receiver prints its arguments and device and returns a distinctive status.
    bench = f.root / "bench"
    bench.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\nfrom pathlib import Path\n"
        "if sys.argv[1:2] == ['pair']:\n"
        f"    sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        "    import pair\n    pair.ROOT = Path.cwd()\n"
        "    sys.exit(pair.main(sys.argv[2:]))\n"
        "assert sys.argv[1] == 'matrix'\n"
        "print(json.dumps([sys.argv[1:], os.environ['BENCH_ANDROID_SERIAL']]))\n"
        "sys.exit(17)\n")
    bench.chmod(0o755)
    line = shlex.split((f.out / "QUEUE.txt").read_text())
    result = subprocess.run(line, cwd=f.root, text=True, capture_output=True, timeout=600)
    print("fixture receiver:", result.returncode, result.stdout, result.stderr)
    assert result.returncode == 17 and json.loads(result.stdout) == [line[6:], "fixture"]


@case("retired-queue-keeps-table")
def retired_queue_keeps_table(f):
    f.plan()
    argv = shlex.split((f.out / "QUEUE.txt").read_text())
    f.table(out=f.out)
    table = f.out / "TABLE.md"
    content = table.read_bytes()
    with patch("os.execve", side_effect=AssertionError("retired queue launched")):
        f.call("run-cell-guard", f.plan_file, *argv[4:], rc=3)
    assert table.is_file() and table.read_bytes() == content and (f.out / "provenance.json").is_file()


@cases("interrupted-plan interrupted-table")
def interrupted_write(f, name):
    # Stop immediately after one real rename. No finally block runs in this writer.
    f.plan()
    command = ["plan", f.path, "--pins", f.pins, "--upstream", f.snapshot, "--files-dir", f.pairs]
    queue = shlex.split((f.out / "QUEUE.txt").read_text())
    destination = f.out / "example.cells"
    if name == "interrupted-table":
        command = ["table", f.path, f.campaign, "--pins", f.pins, "--out", f.report]
        destination = f.report / "TABLE.md"
    driver = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import pair
pair.ROOT = Path(sys.argv[2])
pair.RUNNER_MISSING = {key: {kind: () for kind in modes} for key, modes in pair.RUNNER_MISSING.items()}
install = pair.install
def stop_after(source, target, previous):
    install(source, target, previous)
    if Path(target) == Path(sys.argv[3]):
        os._exit(73)
pair.install = stop_after
sys.exit(pair.main(sys.argv[4:]))
"""
    result = subprocess.run([sys.executable, "-c", driver, str(ROOT / "scripts"), str(f.root), str(destination),
                             *map(str, command)], text=True, capture_output=True, timeout=600)
    print("interrupted writer:", result.returncode, result.stdout, result.stderr)
    assert result.returncode == 73 and not (destination.parent / "COMPLETE").exists()
    if name == "interrupted-plan":
        assert f.plan_file.exists() and (f.out / "QUEUE.txt").is_file()
        f.call("run-cell-guard", f.plan_file, *queue[4:], rc=3)
    else:
        assert not f.prov.exists()
        assert "incomplete output" in f.fill(rc=1)
    f.retired(destination.parent)
    if name == "interrupted-plan":
        f.plan()
    else:
        f.table(approved=False)
    assert f.commands.committed_files(destination.parent)


@case("receipt-retargeted-log")
def retargeted_log(f):
    log = f.campaign / "trial-0.log"
    old = log.rename(f.campaign / "original.log")
    log.symlink_to(old)
    f.table(approved=False)
    f.fill()
    log.unlink()
    log.symlink_to(f.campaign / "trial-1.log")
    assert "MISMATCH:evidence-changed" in f.quote(rc=1)


@case("guard-retargeted-model")
def retargeted_model(f):
    arm = f.pair["arms"][0]
    model = f.pairs / arm["file"]["name"]
    original = model.rename(f.pairs / "storage.gguf")
    model.symlink_to(original)
    f.plan()
    cells = (f.out / "example.cells").read_text().splitlines()
    assert ("file=" + str(model.relative_to(f.root))) in cells[0].split()
    model.unlink()
    model.symlink_to(f.pairs / f.pair["arms"][1]["file"]["name"])
    argv = shlex.split((f.out / "QUEUE.txt").read_text())
    with patch("os.execve", side_effect=AssertionError("changed model launched")):
        assert "MISMATCH:file-sha" in f.call("run-cell-guard", f.plan_file, *argv[4:], rc=3)


@case("watch-lock-failure")
def watch_lock_failure(f):
    f.plan()
    f.table()
    second = f.pairs / "second.pair.json"
    shutil.copyfile(f.path, second)
    independent = f.out.parent / "second"
    f.call("plan", second, "--upstream", f.snapshot, "--files-dir", f.pairs, "--pins", f.pins)
    f.call("table", second, f.campaign, "--plan", independent / "plan.json", "--pins", f.pins, "--out", independent)
    version = f.commands.file_version(independent / "COMPLETE")
    lock = f.commands.output_lock

    def unavailable(directory):
        if directory.samefile(f.out):
            raise OSError(f"unavailable lock: {directory}")
        return lock(directory)

    with patch.object(f.commands, "output_lock", side_effect=unavailable):
        message = f.watch(4)
    assert "unavailable lock" in message and "second: up-to-date" in message.splitlines()
    assert version and f.commands.file_version(independent / "COMPLETE") == version
    f.retired()


@cases("campaign-added campaign-removed campaign-changed")
def campaign_membership(f, name):
    f.pair["audience"] = "shared"
    ignored = "other-engine"
    f.pair["ignore_runtimes"] = {ignored: "Outside this comparison."}
    folder = f.later / "nested"
    folder.mkdir()
    path = folder / "other.jsonl"
    foreign = dict(f.records[0], runtime=ignored)
    if name != "campaign-added":
        path.write_text(json.dumps(foreign) + "\n")
    f.approve("shared")
    before = f.output.read_bytes()
    membership = json.loads(f.prov.read_text())["campaigns"]
    assert len(membership) == 2
    second = membership[1]
    assert not Path(second["directory"]).is_absolute() and (f.report / second["directory"]).samefile(f.later)
    if name == "campaign-added":
        path = folder / "foreign.json"
        write(path, dict(foreign, runtime="unlisted-engine"))
    else:
        assert second["files"]["nested/other.jsonl"] == f.commands.file_hash(path)
        if name == "campaign-removed":
            path.unlink()
        else:
            path.write_text(json.dumps(dict(foreign, id="new-id")) + "\n")
    for message in (f.quote(rc=1), f.fill(rc=1)):
        assert "MISMATCH:evidence-changed" in message and path.name in message and "run pair table again" in message
    assert f.output.read_bytes() == before


@case("campaign-directory-link")
def campaign_directory_link(f):
    original = f.campaign
    f.campaign = f.root / "current"
    f.campaign.symlink_to(original, target_is_directory=True)
    f.table(approved=False)
    f.fill()
    other = f.root / "replacement"
    shutil.copytree(original, other)
    write(other / "foreign.json", dict(f.records[0], runtime="unlisted-engine"))
    f.campaign.unlink()
    f.campaign.symlink_to(other, target_is_directory=True)
    for message in (f.quote(rc=1), f.fill(rc=1)):
        assert "MISMATCH:evidence-changed" in message and "campaign path now points elsewhere" in message


@case("sibling-live-definition")
def sibling_live_definition(f):
    f.plan()
    f.table(out=f.out)
    before = {p.name: p.read_bytes() for p in f.out.iterdir()}
    other = f.root / "other-definitions"
    shutil.copytree(f.pairs, other)
    second = (other / f.path.name).rename(other / "second.pair.json")
    f.call("plan", second, "--upstream", f.snapshot, "--pins", f.pins, "--files-dir", other)
    assert {p.name: p.read_bytes() for p in f.out.iterdir()} == before
    f.call("quote-check", f.out / "TABLE.md", f.out / "provenance.json")


@case("home-name-collision")
def home_name_collision(f):
    f.plan()
    before = {p.name: p.read_bytes() for p in f.out.iterdir()}
    other = f.root / "other-definitions"
    shutil.copytree(f.pairs, other)
    path = other / f.path.name
    message = f.call("plan", path, "--upstream", f.snapshot, "--pins", f.pins, "--files-dir", other, rc=1)
    assert "belongs to another definition" in message
    message = f.call("watch", "--pairs-dir", other,
                     "--offline", f.saved, "--pins", f.pins, "--files-dir", other, rc=4)
    assert "belongs to another definition" in message
    assert {p.name: p.read_bytes() for p in f.out.iterdir()} == before


@cases("stage-one-spaced-file stage-one-markdown-file")
def stage_one_filename(f, name):
    filename = "Gemma 4 E2B.gguf" if name == "stage-one-spaced-file" else "Gemma 4 | E``2B.gguf"
    span = "`Gemma 4 E2B.gguf`" if name == "stage-one-spaced-file" else r"``` Gemma 4 \| E``2B.gguf ```"
    arm = f.pair["arms"][0]
    (f.pairs / arm["file"]["name"]).rename(f.pairs / filename)
    arm["file"]["name"] = filename
    f.definition()
    for i in (0, 2, 4):
        f.records[i]["model"]["file"] = filename
        write(f.campaign / f"trial-{i}.json", f.records[i])
    f.call("check", f.path, f.campaign, "--pins", f.pins)
    f.table(approved=False)
    table = f.report / "TABLE.md"
    assert span in table.read_text()
    f.call("quote-check", table, f.prov)
    f.template.write_text(f"[[pair:example.{NATIVE_ARMS[0]}.file]]")
    f.fill()
    assert f.output.read_text() == filename
    f.quote()
    for bad in (filename.replace("4", "5"), filename + ".bak", filename + " 888 tok/s"):
        f.output.write_text(bad)
        f.quote(rc=1)


@case("output-resolution-error")
def output_resolution_error(f):
    loop = f.root / "loop"
    loop.symlink_to(loop)
    message = f.call("table", f.path, f.campaign, "--out", loop, rc=1)
    assert "invalid-input" in message and str(loop) in message
    # pathlib's exception differs between Python versions and filesystems.
    resolve = Path.resolve
    for error in (OSError("resolution failed"), RuntimeError("symlink loop")):
        def fail(path, *args, **kwargs):
            if path == f.output:
                raise error
            return resolve(path, *args, **kwargs)
        with patch.object(Path, "resolve", fail):
            message = f.call("check", f.path, f.campaign, "--json", f.output, rc=1)
        assert "invalid-input" in message and str(f.output) in message


@cases("foreign-personal-cells foreign-table")
def foreign_report_member(f, name):
    f.plan()
    line = shlex.split((f.out / "QUEUE.txt").read_text())
    foreign = f.out / ("personal.cells" if name == "foreign-personal-cells" else "TABLE.md")
    foreign.write_bytes(b"My own file\r\n\x00\xff")
    original = foreign.read_bytes()
    old_queue = (f.out / "QUEUE.txt").read_bytes()
    for operation in (
            lambda: f.call("plan", f.path, "--out", f.out, rc=1),
            lambda: f.table(out=f.out, approved=False, rc=1),
            lambda: f.watch(4)):
        assert str(foreign) in operation() and foreign.read_bytes() == original
    f.call("table", "--out", f.out, rc=2)
    with patch.object(f.commands, "output_lock", side_effect=OSError("unavailable lock")):
        f.call("table", f.path, f.campaign, "--out", f.out, rc=1)
    with patch("os.execve", side_effect=AssertionError("retired queue launched")):
        assert "retired or incomplete" in f.call("run-cell-guard", f.plan_file, *line[4:], rc=3)
    assert foreign.read_bytes() == original and (f.out / "QUEUE.txt").read_bytes() == old_queue


@case("retired-readers")
def retired_readers(f):
    f.approve()
    line = shlex.split((f.out / "QUEUE.txt").read_text())
    preserved = {p: p.read_bytes() for p in f.out.iterdir() if p.name != "COMPLETE"}
    original_definition = f.path.read_bytes()
    f.path.write_bytes(b"{")
    f.watch(4)
    assert all(p.read_bytes() == contents for p, contents in preserved.items())
    f.path.write_bytes(original_definition)
    assert f.commands.INCOMPLETE in f.watch(4)
    with patch("os.execve", side_effect=AssertionError("retired queue launched")):
        for msg in (f.call("run-cell-guard", f.plan_file, *line[4:], rc=3), f.fill(rc=1), f.quote(rc=1),
                    f.table(rc=1)):
            assert f.commands.INCOMPLETE in msg
    f.update_snapshot()
    f.plan()
    f.table()
    f.fill()
    f.quote()


@case("manifest-members")
def manifest_members(f):
    f.plan()
    marker = json.loads((f.out / "COMPLETE").read_text())
    assert marker["definition_file"] == str(f.path)
    assert marker["definition_realpath"] == str(f.path.resolve())
    assert marker["pair_sha256"] == f.commands.file_hash(f.path)
    assert marker["files"] == {name: f.commands.file_hash(f.out / name)
                               for name in ("PLAN.md", "plan.json", "example.cells", "QUEUE.txt")}
    line = shlex.split((f.out / "QUEUE.txt").read_text())
    changed = f.out / "PLAN.md"
    changed.write_text("My replacement plan")
    assert f.commands.INCOMPLETE in f.table(rc=1)
    with patch("os.execve", side_effect=AssertionError("incomplete plan launched")):
        assert f.commands.INCOMPLETE in f.call("run-cell-guard", f.plan_file, *line[4:], rc=3)
    assert str(changed) in f.call("plan", f.path, rc=1)
    assert changed.read_text() == "My replacement plan"


@case("retired-different-pair")
def retired_different_pair(f):
    f.plan()
    f.commands.retire_outputs(f.out, f.path)
    f.path.unlink()
    other = f.root / "second.pair.json"
    write(other, f.pair)
    old = (f.out / "plan.json").read_bytes()
    marker = f.commands.file_version(f.out / "COMPLETE")
    assert str(f.out) in f.call("plan", other, "--out", f.out, rc=1)
    assert f.commands.file_version(f.out / "COMPLETE") == marker
    f.watch()
    assert (f.out / "plan.json").read_bytes() == old
    f.retired()


@case("foreign-standalone")
def foreign_standalone(f):
    f.approve()
    foreign = f.out / "notes.json"
    write(foreign, {"my": "notes"})
    original = foreign.read_bytes()
    assert str(foreign) in f.call("fill", f.template, f.prov, "--out", foreign, rc=1)
    assert str(foreign) in f.call("check", f.path, f.campaign, "--json", foreign, rc=1)
    assert foreign.read_bytes() == original


@case("campaign-ancestor-link")
def campaign_ancestor_link(f):
    old = f.root / "old"
    old.mkdir()
    f.campaign.rename(old / "captures")
    current = f.root / "current"
    current.symlink_to(old, target_is_directory=True)
    f.campaign = current / "captures"
    f.table(approved=False)
    f.fill()
    f.quote()
    new = f.root / "new"
    shutil.copytree(old, new)
    current.unlink()
    current.symlink_to(new, target_is_directory=True)
    for message in (f.quote(rc=1), f.fill(rc=1)):
        assert "MISMATCH:evidence-changed" in message and "campaign path now points elsewhere" in message


@case("campaign-report")
def campaign_report(f):
    f.report = f.campaign / "report"
    f.output = f.report / "filled"
    f.prov = f.report / "provenance.json"
    for _ in range(2):
        f.table(approved=False)
        f.fill()
        f.quote()
        captured = json.loads(f.prov.read_text())["campaigns"][0]["files"]
        assert set(captured) == {f"trial-{i}.json" for i in range(len(f.records))}
    added = f.report / "extra.json"
    write(added, {})
    for message in (f.fill(rc=1), f.quote(rc=1)):
        assert "MISMATCH:evidence-changed" in message and added.name in message


@cases("unrelated-bad-marker unrelated-unreadable-definition unrelated-malformed-definition")
def unrelated_bad_output(f, name):
    f.plan()
    other = f.out.parent / "other"
    other_path = f.pairs / "other.pair.json"
    write(other_path, f.pair)
    f.call("plan", other_path, "--pins", f.pins, "--files-dir", f.pairs, "--upstream", f.snapshot)
    if name == "unrelated-bad-marker":
        damaged = other / "COMPLETE"
        damaged.write_bytes(b"this is a user's marker, not JSON")
    elif name == "unrelated-unreadable-definition":
        damaged = other_path
        damaged.unlink()
        damaged.mkdir()
    else:
        damaged = other_path
        damaged.write_bytes(b"{")
    f.plan()
    msg = f.watch(4)
    assert "NOTE:" in msg and str(other_path) in msg
    assert f.commands.committed_files(f.out)
    if damaged.is_file():
        assert not damaged.read_text().endswith("\n")


@case("check-malformed-json")
def malformed_check(f):
    f.path.write_bytes(b"{")
    output = f.out / "diagnostics/check.json"
    for _ in range(2):
        message = f.call("check", f.path, f.campaign, "--json", output, rc=1)
        verdict = "NO NUMBER (invalid-input)"
        diagnostic = json.loads(output.read_text())
        assert diagnostic == {"verdict": verdict, "error": diagnostic["error"], "values": [], "builds": []}
        assert diagnostic["error"] and f"{verdict}: {diagnostic['error']}" in message
    foreign = output.with_name("foreign")
    foreign.write_bytes(b"My file")
    foreign.replace(output)
    assert "unowned output file" in f.call("check", f.path, f.campaign, "--json", output, rc=1)
    assert output.read_bytes() == b"My file"


@cases("quote-code-pipe quote-ellipsis quote-code-line-break")
def quoted_basename(f, name):
    filename = "Mini 4 | E2B.gguf" if name == "quote-code-pipe" else "model-7.gguf"
    if name == "quote-code-line-break":
        filename = "Model 437 pack.gguf"
    arm = f.pair["arms"][0]
    arm["file"]["name"] = filename
    f.definition()
    for i in (0, 2, 4):
        f.records[i]["model"]["file"] = filename
        write(f.campaign / f"trial-{i}.json", f.records[i])
    f.table(approved=False)
    if name == "quote-code-line-break":
        for text in ("`Model\n437 pack.gguf`", "`` Model 437\r\npack.gguf ``"):
            f.output.write_text(text)
            f.quote()
        for text in ("`Model\n438 pack.gguf`", "`Model\n\n437 pack.gguf`", "Model\n437 pack.gguf", "`Model\n437 pack.gguf` 888 tok/s"):
            f.output.write_text(text)
            f.quote(rc=1)
        return
    for text in (f"Read `{filename}`.", f"Use `` {filename} ``.", filename + "...",
                 f"File:`{filename}`.", f"(`{filename}`)", f"`{filename}` was used.",
                 f"Read `{filename}`", f"`{filename}`, again!", f"`{filename}`..."):
        f.output.write_text(text)
        f.quote()
    for text in (f"`{filename}.bak`", "other-" + filename, filename + "...bak", f"File:``{filename}`.", f"`{filename}` 888 tok/s"):
        f.output.write_text(text)
        f.quote(rc=1)


@cases("foreign-marker malformed-owned-marker linked-marker")
def preserve_marker(f, name):
    f.approve()
    marker = f.out / "COMPLETE"
    if name == "foreign-marker":
        marker.write_text('{"files":["plan.json"]}\n')
    elif name == "malformed-owned-marker":
        data = json.loads(marker.read_text())
        data["files"]["../../personal.cells"] = "a" * 64
        write(marker, data)
    else:
        original = marker.rename(f.root / "original-marker")
        marker.symlink_to(original)
    contents = marker.read_bytes()
    for msg in (f.call("plan", f.path, rc=1), f.table(out=f.out, rc=1), f.watch(4)):
        assert str(marker) in msg and marker.read_bytes() == contents
    assert marker.is_symlink() == (name == "linked-marker")


@case("retire-keeps-foreign-files")
def retire_keeps_foreign_files(f):
    f.plan()
    f.path.write_bytes(b"{")
    personal = f.out / "personal.cells"
    table = f.out / "TABLE.md"
    personal.write_bytes(b"My cells\x00\r\n")
    table.write_bytes(b"My table\r\n")
    old = {p: p.read_bytes() for p in f.out.iterdir() if p.name != "COMPLETE"}
    f.watch(4)
    f.retired()
    assert all(p.is_file() and p.read_bytes() == data for p, data in old.items())


@case("exclusive-report-create")
def exclusive_report_create(f):
    target = f.report / "TABLE.md"
    link = os.link

    def insert_file(source, dest):
        if Path(dest) == target:
            # Identical bytes in a different inode do not prove we installed it.
            target.write_bytes(Path(source).read_bytes())
        return link(source, dest)

    with patch("os.link", side_effect=insert_file):
        message = f.table(approved=False, rc=1)
    assert target.name in message and target.is_file()
    original = target.stat()
    assert str(target) in f.table(approved=False, rc=1)
    assert os.path.samestat(original, target.stat())
    f.retired(f.report)


def watch_second_arm(f):
    f.pair["arms"][1].update(version="newest-release", build=f.old_build)
    f.save_releases([f.release(f.old)], NATIVE_ARMS[1])
    for i in (1, 3, 5):
        r = f.records[i]
        r["engineVersion"] = r["conditions"]["engineBuild"] = f.old_build
        write(f.campaign / f"trial-{i}.json", r)


FLOW_LAYOUTS = ("flow-campaign", "flow-separate", "flow-other-definitions")
FLOW_CASES = {layout + suffix: (layout, kind) for layout in FLOW_LAYOUTS
              for suffix, kind in (("", "watched"), ("-user-both", "user-both"), ("-owned-both", "owned-both"))}


@cases(" ".join(FLOW_CASES))
def documented_flow(f, name):
    layout, kind = FLOW_CASES[name]
    if layout == "flow-other-definitions":
        f.pairs = f.pairs.rename(f.root / "alternate-definitions")
        f.path = f.pairs / f.path.name
        f.pins = f.pairs / f.pins.name
        f.out = f.report = f.root / "custom-home"
        f.plan_file = f.out / "plan.json"
        f.output = f.out / "filled.md"
        f.prov = f.out / "provenance.json"
    # A watch can collect both arms before one is fixed for the published comparison.
    if kind == "owned-both":
        watch_second_arm(f)
    f.definition()
    watch_args = ["--out", f.out]
    plan_args = ["plan", f.path, "--files-dir", f.pairs, "--pins", f.pins, "--out", f.out]
    if kind == "user-both":
        data = {rt: f.observation for rt in NATIVE_ARMS}
        data["unused"] = {"memo": "retained input bytes"}
        f.snapshot.write_bytes((json.dumps(data, indent=4) + "\r\n").encode())
        f.snapshot.chmod(0o444)
        plan_args += ["--snapshot", f.snapshot]
        original_snapshot = f.snapshot.read_bytes()
        snapshot_version = f.commands.file_version(f.snapshot)
        f.call(*plan_args)
    else:
        f.watch(0, *watch_args)
        original_snapshot = f.home_snapshot.read_bytes()
        if kind == "owned-both":
            f.pair["arms"][1]["version"] = {"fixed": f.old_build, "why": "Fixture release."}
            f.definition()
    keys = set(json.loads(original_snapshot))
    expected = {NATIVE_ARMS[0]} if kind == "watched" else set(NATIVE_ARMS)
    assert keys == (expected | {"unused"} if kind == "user-both" else expected)
    if layout == "flow-campaign":
        for path in f.campaign.iterdir():
            path.rename(f.out / path.name)
        f.campaign = f.out
    sentence = f.root / "sentence.md"

    def publish():
        assert "OK" in f.call(*plan_args).splitlines()
        assert "OK" in f.call("check", f.path, f.campaign, "--out", f.out, "--plan", f.plan_file,
                              "--pins", f.pins).splitlines()
        assert "OK" in f.table().splitlines()
        plan = json.loads(f.plan_file.read_bytes())
        assert plan["snapshot_file"] == f.home_snapshot.name
        assert plan["upstream_sha256"] == f.commands.digest(original_snapshot)
        assert f.home_snapshot.read_bytes() == original_snapshot

    for turn in (1, 2):
        print(f"FLOW {name} pass {turn}")
        publish()
        marker = f.report / "COMPLETE"
        version = f.commands.file_version(marker)
        for _ in range(3):
            assert "example: up-to-date" in f.watch(0, *watch_args).splitlines()
            assert version and f.commands.file_version(marker) == version, "watch retired or rewrote the report"
            assert f.home_snapshot.read_bytes() == original_snapshot
            if kind == "user-both":
                assert f.snapshot.read_bytes() == original_snapshot and f.commands.file_version(f.snapshot) == snapshot_version
        lines = (f.report / "TABLE.md").read_text().splitlines()
        row = next(line for line in lines if line.startswith("| Pooled | Prefill |"))
        text = f"Prefill was {row.split('|')[3].strip()} tok/s."
        if turn == 1:
            sentence.write_text(text)
        assert sentence.read_text() == text
        assert f.call("quote-check", sentence, f.prov).strip() == "OK"
        assert f.fill().strip() == "OK"
        assert f.output.read_text().strip()

    print(f"FLOW {name} changed capture and recovery")
    with (f.campaign / "trial-0.json").open("a") as capture:
        capture.write("\n")
    message = f.watch(4, *watch_args)
    assert "stale" in message.lower() and "trial-0.json" in message
    f.call("quote-check", sentence, f.prov, rc=1)
    publish()
    assert f.call("quote-check", sentence, f.prov).strip() == "OK"


@cases("invalid-table-missing-plan invalid-table-unreadable-plan invalid-table-wrong-pair invalid-table-wrong-file")
def invalid_table(f, name):
    f.plan()
    f.table(out=f.out)
    plan = f.plan_file
    if name == "invalid-table-missing-plan":
        plan = f.root / "missing/plan.json"
    elif name == "invalid-table-unreadable-plan":
        plan.chmod(0)
    elif name == "invalid-table-wrong-file":
        plan = f.out / "unrelated.json"
        plan.write_bytes(f.plan_file.read_bytes())
    else:
        other = f.pairs / "other.pair.json"
        write(other, f.pair)
        f.path = other

    def state():
        return {p.relative_to(f.root): f.commands.file_version(p) for p in f.root.rglob("*")}

    before = state()
    try:
        with contextlib.ExitStack() as stack:
            if name == "invalid-table-unreadable-plan" and os.access(plan, os.R_OK):
                # A privileged test process can read mode 000. Exercise the same I/O error.
                file_open = Path.open
                def deny_open(path, *args, **kwargs):
                    if path == plan:
                        raise PermissionError(str(path))
                    return file_open(path, *args, **kwargs)
                stack.enter_context(patch.object(Path, "open", deny_open))
            for dest in (f.out, f.root / "absent/nested"):
                assert "invalid-input" in f.call("table", f.path, f.campaign, "--out", dest,
                                                 "--plan", plan, "--pins", f.pins, rc=1)
                assert state() == before
    finally:
        if name == "invalid-table-unreadable-plan":
            plan.chmod(0o600)
    assert f.commands.committed_files(f.out)


@cases("foreign-inode-table foreign-inode-snapshot foreign-inode-marker foreign-inode-manifest")
def foreign_inode(f, name):
    f.plan()
    f.table(out=f.out)
    if name == "foreign-inode-snapshot":
        target = f.home_snapshot
        run = lambda: f.watch(4)
    else:
        target = f.out / {"foreign-inode-table": "TABLE.md", "foreign-inode-marker": "COMPLETE",
                          "foreign-inode-manifest": ".pair-writes"}[name]
        run = lambda: f.call("plan", f.path, "--upstream", f.snapshot, "--pins", f.pins,
                             "--files-dir", f.pairs, rc=1)
    replacement = f.root / "replacement"
    data = target.read_bytes()
    replacement.write_bytes(data)
    assert not target.samefile(replacement)
    replacement.replace(target)
    before = f.commands.file_version(target)
    message = run()
    assert str(target) in message and "inode" in message
    assert f.commands.file_version(target) == before and target.read_bytes() == data
    if name == "foreign-inode-snapshot":
        f.retired()


@case("watch-independent-snapshot")
def independent_snapshot(f):
    f.approve()
    report = f.commands.file_version(f.report / "COMPLETE")
    plan = f.commands.file_version(f.plan_file)
    f.snapshot.write_bytes(b"{")
    for _ in range(2):
        assert "up-to-date" in f.watch()
        assert f.commands.file_version(f.plan_file) == plan
        assert f.commands.file_version(f.report / "COMPLETE") == report
        f.quote()


@case("campaign-owned-metadata")
def owned_campaign(f):
    f.plan()
    for path in f.campaign.iterdir():
        path.rename(f.out / path.name)
    f.campaign = f.out
    f.table()
    mark = f.out / "STALE.json"
    f.commands.write_text(mark, f.commands.json_text({"runtime": NATIVE_ARMS[0], "shown": "b100000",
                          "newest": f.old, "seen_at": f.now.isoformat()}), "stale:" + str(f.path.resolve()))
    check = f.out / "checks.json"
    f.call("check", f.path, f.campaign, "--json", check, "--pins", f.pins, "--plan", f.plan_file)
    f.output = f.out / "filled.json"
    f.fill()
    f.quote()
    assert all((f.out / n).is_file() for n in ("STALE.json", ".pair-writes",
               "releases.snapshot.json", "plan.json", "checks.json", "filled.json"))
    expected = {f"trial-{i}.json" for i in range(len(f.records))}
    assert {p.name for p in f.commands.capture_paths(f.out)} == expected
    replacement = f.root / "user.json"
    replacement.write_bytes(check.read_bytes())
    replacement.replace(check)
    assert {p.name for p in f.commands.capture_paths(f.out)} == expected | {check.name}
    assert check.name in f.quote(rc=1)


@cases("alias-loop-definition alias-dangling-definition")
def broken_alias(f, name):
    alias = f.pairs / "bad.pair.json"
    alias.symlink_to(alias if name == "alias-loop-definition" else f.root / "missing")
    message = f.call("plan", f.path, "--upstream", f.snapshot, "--files-dir", f.pairs, "--pins", f.pins)
    assert str(alias) not in message
    assert "OK" in message.splitlines()
    f.table(out=f.out)
    for _ in range(2):
        message = f.watch(4)
        assert any(line.startswith("NOTE:") and str(alias) in line for line in message.splitlines())
        assert "example: up-to-date" in message.splitlines()
    assert f.commands.committed_files(f.out) and alias.is_symlink()


@case("ownership-identity")
def ownership_identity(f):
    alias = f.root / "definitions"
    alias.symlink_to(f.pairs, target_is_directory=True)
    alternate = f.pairs / "EXAMPLE.pair.json"
    if not alternate.exists():
        os.link(f.path, alternate)
    unrelated = f.root / "example.pair.json"
    unrelated.write_bytes(f.path.read_bytes())
    recorded = "report:" + str(f.path)
    for path in (alias / f.path.name, alternate):
        assert f.commands.same_owner(recorded, "report:" + str(path))
    assert not f.commands.same_owner(recorded, "report:" + str(unrelated))
    f.plan()
    f.path = alias / alternate.name
    f.table(out=f.out)
    member = f.out / "TABLE.md"
    variant = member.with_name("table.MD")
    if not variant.exists():
        os.link(member, variant)
    receipts = f.commands.inventory(f.out)
    if len([p for p in f.out.iterdir() if p.name.casefold() == member.name.casefold()]) == 2:
        # Model a directory with a single visible spelling, using real inode comparisons.
        with patch.object(Path, "iterdir", return_value=iter([variant])):
            assert f.commands.receipt_name(variant, receipts) == member.name
        assert f.commands.receipt_name(variant, receipts) == variant.name
        assert "unowned report file" in f.table(out=f.out, rc=1)
        assert member.samefile(variant)
    else:
        assert f.commands.receipt_name(variant, receipts) == member.name
        f.table(out=f.out)


def report_tree(directory):
    return {p.relative_to(directory): (p.read_bytes() if p.is_file() else None,
                                       p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_ctime_ns)
            for p in (directory, *directory.rglob("*"))}


@cases("edited-marker-bytes edited-manifest-bytes")
def edited_metadata(f, name):
    f.plan()
    f.table()
    check = f.out / "check.json"
    cmd = ("check", f.path, f.campaign, "--pins", f.pins, "--json", check)
    f.call(*cmd)
    target = f.out / {"edited-marker-bytes": "COMPLETE", "edited-manifest-bytes": ".pair-writes"}[name]
    with target.open("ab") as handle:
        handle.write(b"\n")
    before = report_tree(f.out)
    for run in (lambda: f.call("plan", f.path, "--upstream", f.snapshot, "--files-dir", f.pairs,
                               "--pins", f.pins, rc=1), lambda: f.call(*cmd, rc=1), lambda: f.watch(4)):
        message = run()
        assert "invalid-input" in message and str(target) in message
        assert report_tree(f.out) == before


@cases("edited-diagnostic-manifest edited-check-result edited-filled-draft edited-watch-snapshot edited-stale-mark")
def edited_standalone(f, name):
    if name in ("edited-diagnostic-manifest", "edited-check-result"):
        out = f.out / "diagnostics/check.json"
        command = ("check", f.path, f.campaign, "--json", out, "--pins", f.pins)
        f.call(*command)
        target = out if name == "edited-check-result" else f.out / ".pair-writes"
        f.path.write_bytes(b"{")
        run = lambda: f.call(*command, rc=1)
    elif name == "edited-filled-draft":
        f.approve()
        target = f.output
        run = lambda: f.fill(rc=1)
    elif name == "edited-watch-snapshot":
        f.watch()
        target = f.home_snapshot
        run = lambda: f.watch(4)
    else:
        f.plan()
        f.save_releases([f.release(f.new, available=False)])
        f.watch(4)
        target = f.out / "STALE.json"
        run = lambda: f.watch(4)
    with target.open("ab") as stream:
        stream.write(b"\n")
    version, data = f.commands.file_version(target), target.read_bytes()
    message = run()
    assert str(target) in message and "invalid-input" in message
    assert target.read_bytes() == data and f.commands.file_version(target) == version


@case("edited-custom-manifest")
def edited_custom_manifest(f):
    f.out = f.report = f.root / "custom"
    f.plan_file = f.out / "plan.json"
    f.plan()
    f.table()
    target = f.report / ".pair-writes"
    with target.open("ab") as handle:
        handle.write(b"\n")
    before = report_tree(f.out)
    for message in (f.call("plan", f.path, "--upstream", f.snapshot, "--pins", f.pins,
                           "--files-dir", f.pairs, "--out", f.out, rc=1), f.watch(4, "--out", f.out)):
        assert "invalid-input" in message and str(target) in message
    assert report_tree(f.out) == before


@cases("foreign-check foreign-diagnostic foreign-nested-diagnostic foreign-retired-diagnostic")
def foreign_diagnostic(f, name):
    f.plan()
    f.table(out=f.out)
    if name == "foreign-retired-diagnostic":
        f.commands.retire_outputs(f.out, f.path)
    other = f.pairs / "other.pair.json"
    if name == "foreign-check":
        write(other, f.pair)
    else:
        other.write_bytes(b"{")
    dest = f.out / ("nested/check.json" if name == "foreign-nested-diagnostic" else "check.json")
    before = report_tree(f.out)
    message = f.call("check", other, f.campaign, "--pins", f.pins, "--json", dest, rc=1)
    assert "invalid-input" in message and str(f.out) in message
    assert report_tree(f.out) == before
    assert not (f.out.parent / "other").exists()


ISOLATION = ("definition marker manifest replay-json replay-assets replay-entry replay-source draft prerelease capture "
             "fill check live-assets live-cache").split()


@cases(" ".join("two-pair-" + scenario for scenario in ISOLATION))
def two_pairs(f, name):
    scenario = name.removeprefix("two-pair-")
    # B watches the first runtime. A watches the second runtime in the same release repository.
    f.approve()
    healthy = report_tree(f.out)
    a = copy.deepcopy(f.pair)
    a["arms"][0]["version"] = {"fixed": f.old_build, "why": "Fixture release."}
    a["arms"][1].update(version="newest-release", build=f.old_build)
    if scenario == "live-assets":
        a["arms"][1]["channel"] = "nightly"
    path = f.pairs / "a.pair.json"
    write(path, a)
    home = f.out.parent / "a"
    campaign = shutil.copytree(f.campaign, f.root / "a-captures")
    for i in (1, 3, 5):
        record = copy.deepcopy(f.records[i])
        record["engineVersion"] = record["conditions"]["engineBuild"] = f.old_build
        write(campaign / f"trial-{i}.json", record)
    f.save_releases([f.release(f.old)], NATIVE_ARMS[1])
    assert "a: up-to-date" in f.watch().splitlines()
    assert json.loads((home / "releases.snapshot.json").read_bytes()).keys() == {NATIVE_ARMS[1]}
    assert json.loads(f.home_snapshot.read_bytes()).keys() == {NATIVE_ARMS[0]}
    f.call("plan", path, "--files-dir", f.pairs, "--pins", f.pins)
    f.call("table", path, campaign, "--plan", home / "plan.json", "--pins", f.pins)
    a_prov = home / "provenance.json"
    f.call("quote-check", home / "TABLE.md", a_prov)
    original = report_tree(home)
    if scenario in ("definition", "marker", "manifest", "replay-json", "capture"):
        edited = {"definition": path, "marker": home / "COMPLETE", "manifest": home / ".pair-writes",
                  "replay-json": f.saved / (NATIVE_ARMS[1] + ".json"), "capture": campaign / "trial-0.json"}[scenario]
        edited.write_bytes(b"{" if scenario in ("definition", "replay-json") else edited.read_bytes() + b"\n")
    elif scenario == "replay-assets":
        f.save_releases([f.release(f.old, assets={})], NATIVE_ARMS[1])
    elif scenario == "replay-entry":
        f.save_releases([None, f.release(f.old)], NATIVE_ARMS[1])
    elif scenario == "replay-source":
        f.save_releases([f.release(f.old, tarball_url={})], NATIVE_ARMS[1])
    elif scenario in ("draft", "prerelease"):
        f.save_releases([{scenario: True}, {scenario: True, "tag_name": " "}, f.release(f.old)], NATIVE_ARMS[1])
    elif scenario == "fill":
        template = f.root / "a-template"
        template.write_text(f"[[pair:a.{NATIVE_ARMS[1]}.decode]]")
        f.call("fill", template, a_prov, "--out", "filled.md")
        assert (home / "filled.md").read_text().strip()
    elif scenario == "check":
        f.call("check", path, campaign, "--plan", home / "plan.json", "--pins", f.pins, "--json", "check.json")
        assert json.loads((home / "check.json").read_bytes())["verdict"] == "OK"
    ok = scenario in ("draft", "prerelease", "fill", "check", "live-cache")
    for turn in range(1, 4):
        rc = 0 if ok else 4
        if scenario.startswith("live-"):
            def fetch(command):
                releases = [f.release(f.old)]
                if scenario == "live-assets":
                    releases.append(f.release(f.new + "-rc1", prerelease=True, assets={}))
                return releases
            with patch.object(f.commands, "fetch_releases", side_effect=fetch) as reader:
                message = f.call("watch", "--pairs-dir", f.pairs, "--files-dir", f.pairs, "--pins", f.pins, rc=rc)
            assert reader.call_count == 1
        else:
            message = f.watch(rc)
        assert "example: up-to-date" in message.splitlines()
        assert report_tree(f.out) == healthy
        assert f.quote().strip() == "OK"
        if ok:
            assert "a: up-to-date" in message.splitlines()
            assert f.call("quote-check", home / "TABLE.md", a_prov).strip() == "OK"
            if scenario in ("draft", "prerelease"):
                assert report_tree(home) == original
        else:
            assert "NOTE:" in message and str(path) in message
            if turn == 1 and scenario in ("replay-assets", "live-assets"):
                assert "malformed release assets" in message
            f.call("quote-check", home / "TABLE.md", a_prov, rc=1)
        print(f"ISOLATION {scenario} watch {turn}: exit {rc}, B up-to-date, B unchanged, B quote 0 OK")


@case("nested-output-receipt")
def nested_output_receipt(f):
    f.approve()
    dest = f.out / "Drafts" / "filled.json"
    f.call("fill", f.template, f.prov, "--out", dest)
    alternate = f.out / "drafts"
    candidate = alternate / dest.name
    if alternate.exists():
        f.call("fill", f.template, f.prov, "--out", candidate)
    else:
        alternate.mkdir()
        os.link(dest, candidate)
        before = report_tree(f.out)
        assert "unowned output file" in f.call("fill", f.template, f.prov, "--out", candidate, rc=1)
        assert report_tree(f.out) == before


@case("home-refusals")
def home_refusals(f):
    f.approve()
    original = report_tree(f.out)
    other = f.pairs / "other.pair.json"
    write(other, f.pair)
    options = ("--snapshot", f.snapshot, "--files-dir", f.pairs, "--pins", f.pins)
    for dest in (f.out, f.out / "nested", f.root, f.campaign, f.out.parent):
        before = report_tree(dest) if dest.exists() else None
        assert "invalid-input" in f.call("plan", other, "--out", dest, *options, rc=1)
        assert (report_tree(dest) if dest.exists() else None) == before
    alias = f.out / "outside"
    alias.symlink_to(f.campaign, target_is_directory=True)
    for file in (f.root / "new/result.json", alias / "result.json"):
        for command in (("fill", f.template, f.prov, "--out", file),
                        ("check", f.path, f.campaign, "--json", file)):
            assert "invalid-input" in f.call(*command, rc=1)
            assert not file.exists()
    alias.unlink()
    assert not (f.root / "new").exists()
    assert {k: v for k, v in report_tree(f.out).items() if k.parts} == {k: v for k, v in original.items() if k.parts}


def side_by_side():
    """Each long table and every twenty-odd cases in a process of its own, four at a time."""
    names = list(CASES)
    jobs = [[t] for t in TABLES] + [names[i::10] for i in range(10)]
    with tempfile.TemporaryDirectory() as compiled, concurrent.futures.ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        env = {**os.environ, "PYTHONPYCACHEPREFIX": compiled}   # modules are compiled once for all
        env.pop("PYTHONDONTWRITEBYTECODE", None)

        def run(job):
            return subprocess.run([sys.executable, __file__, *job], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        failed, missing = [], []
        for job, p in zip(jobs, pool.map(run, jobs)):
            print(p.stdout, end="", flush=True)
            passed = set(re.findall(r"PASS (\S+)$", p.stdout, re.M))
            missing += [name for name in job if name not in passed]
            failed += [job] if p.returncode else []
    assert not failed and not missing, f"not passed: {' '.join(missing)}"
    print(f"selftest OK ({len(CASES)} cases and {len(TABLES)} tables)")


def main():
    names = sys.argv[1:]
    if names == ["--list"]:
        print("\n".join(CASES))
        return
    if not names:
        return side_by_side()
    with patch.dict(os.environ, PAIR_TEST_SERIAL="fixture"):
        for name in names:
            if name in TABLES:
                with tempfile.TemporaryDirectory() as directory:
                    TABLES[name](Path(directory))
                print("PASS", name, flush=True)
                continue
            print("CASE", name, flush=True)
            with tempfile.TemporaryDirectory() as directory:
                CASES[name](PairFixture(Path(directory)))
            print("PASS", name, flush=True)


if __name__ == "__main__":
    main()
