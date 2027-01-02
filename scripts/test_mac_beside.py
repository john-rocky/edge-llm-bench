#!/usr/bin/env python3
"""Two Mac programs in one session: scripts/mac_beside.py, its place in bench_matrix_mac.sh, the second program of
`./bench setup mac --beside`, the cells rows and the readers that must not take a beside record for a pinned one.
Stand-in programs (a script that writes records), a stand-in release index; no Mac program, no model, no network (runs
on Linux).

  python3 scripts/test_mac_beside.py
"""
import argparse
import collections
import contextlib
import csv
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import bench_setup  # noqa: E402
import build_summary  # noqa: E402
import dashboard_job  # noqa: E402
import mac_beside  # noqa: E402
import mac_build  # noqa: E402
import mac_program  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard  # noqa: E402
import run_mac_matrix  # noqa: E402
import validate_cells  # noqa: E402

LM_COMMIT = "a" * 40
MODELS = {"litert-lm": "org/m-litert", "llama.cpp": "org/m-GGUF/Q4", "mlx-swift": "org/m-4bit"}
TASK = "short-chat"
RUNS = 3
# old and new decode speeds; the stand-in adds nothing by chance
SPEED = {"pinned": 100.0, "second": 110.0}

PROGRAM = '''#!/usr/bin/env python3
"""A stand-in yardstick. what.json beside it says what it is; $STANDIN says what its n-th launch does; $STANDIN_LOG
gets a line per launch."""
import datetime, json, os, signal, sys, time, uuid
from pathlib import Path
here = Path(__file__).resolve().parent
what = json.loads((here / "what.json").read_text())
args = sys.argv[1:]
if args == ["version"]:
    print(f"yardstick flavor={what['flavor']} harness={what['harness']}"); sys.exit(0)
if args == ["list", "--json"]:
    print(json.dumps({"models": what["models"]})); sys.exit(0)
assert args[0] == "run", args
opt = dict(zip(args[1::2], args[2::2]))
log = Path(os.environ["STANDIN_LOG"])
launch = len(log.read_text().splitlines()) + 1 if log.exists() else 1
do = json.loads(os.environ.get("STANDIN", "{}")).get(str(launch), {})
beside = here / "engine-pins.json"  # the program takes the file beside it before the one it is told (EnginePins.swift)
pins_file = str(beside) if beside.is_file() else os.environ.get("BENCH_ENGINE_PINS_FILE")
pins = json.loads(Path(pins_file).read_text()) if pins_file else {}
runtime, model = opt["--runtime"], opt["--model-id"]
counts = next((v for k, v in opt.items() if k.endswith("-native-benchmark")), None)  # the forced-count call: no prompt, no reply
if do.get("hang") == "deaf":  # before its first word, so that nothing ends it between two of them
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(number, signal.SIG_IGN)
with log.open("a") as stream:
    stream.write(json.dumps({"program": what["name"], "runtime": runtime, "out": opt["--output"], "pins": pins_file,
                             "caches": os.environ.get("BENCH_LITERT_CACHE_DIR"), "timeout": os.environ.get("CELL_TIMEOUT")}) + "\\n")
if runtime == "litert-lm" and os.environ.get("BENCH_LITERT_CACHE_DIR"):
    (Path(os.environ["BENCH_LITERT_CACHE_DIR"]) / "m_mldrift_weight_cache.bin").write_bytes(b"w")
if do.get("hang"):
    log.with_name("hangs").write_text(str(os.getpid()))
    time.sleep(120)
if do.get("exit"):
    print("error: stand-in failure", file=sys.stderr); sys.exit(do["exit"])
for run in range(int(opt["--runs"]) - do.get("short", 0)):
    record = {"schemaVersion": 1, "id": str(uuid.uuid4()).upper(), "runtime": runtime,
              "task": f"native-benchmark-{counts}" if counts else opt["--task"],
              "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
              "engineVersion": do.get("stamp", (pins.get(runtime) or {}).get("version")),
              "engineArtifact": (pins.get(runtime) or {}).get("artifact"), "modelRevision": "rev1",
              "model": {"id": model, "hfRepoId": model, "primaryFile": do.get("file", "m.bin"), "quantization": "q4"},
              "parameters": {"maxTokens": 128, "temperature": 0, "topP": 1},
              "device": {"modelIdentifier": "Mac16,9", "systemVersion": "27.0", "buildConfiguration": "Release"},
              "conditions": {"promptVersion": do.get("prompt_version", "v1"), "protocolFlags": do.get("flags", [])},
              "outputSample": "On-device inference keeps the data of a person on the phone and answers without a network.",
              "metrics": {"coldRun": run == 0, "decodeTokensPerSecond": do.get("decode", what["decode"]) + run * do.get("step", 0),
                          "promptTokensPerSecond": 1000.0, "firstTokenLatencyMS": 50, "memoryPeakTotalMB": 900,
                          "promptTokenCount": do.get("prompt", int(counts.split("x")[0]) if counts else 30),
                          "generatedTokenCount": int(counts.split("x")[1]) if counts else 128, "initialThermalState": do.get("heat", "nominal"),
                          "contextTokensConfigured": 2048, "harnessStamp": what["harness"], "stopReason": do.get("stop", "length")}}
    if counts:
        del record["parameters"], record["outputSample"], record["metrics"]["stopReason"]
        record["conditions"] = {"instrument": f"{runtime} nativeBenchmark via yardstick"}
        if runtime == "mlx-swift":
            record["conditions"]["mlxPrefillSplit"] = do.get("split", "1023+1")
    with open(opt["--output"], "a") as stream:
        stream.write(json.dumps(record) + "\\n")
'''


def program(folder, name, versions, harness="r4", flavor="mac-release", models=MODELS, xcode="27A1", release=False,
            repos=None, code=None):
    """A stand-in program: `versions` = (LiteRT-LM, llama.cpp, MLX Swift). A published one has the release's list of files,
    one that was built here (`code`: what of the benchmark is in it) says so in BUILD.json."""
    folder.mkdir(parents=True)
    litert, llama, mlx = versions
    listed = {rt: [{"id": m, "hfRepoId": (repos or {}).get(rt, m), "quantization": "q4", "displayName": m}]
              for rt, m in models.items()}
    pins = {"litert-lm": {"version": litert, "artifact": f"mac.zip@{litert}"}, "llama.cpp": {"version": llama}, "mlx-swift": {"version": LM_COMMIT}}
    for runtime, version in (("llama.cpp", llama), ("mlx-swift", mlx)):
        if folder.name.startswith(f"own-{runtime}-"):  # as scripts/build_mac_beside.py names it
            pins[runtime] = {"version": version, "artifact": f"{runtime} {version} as it was built"}
    files = {"yardstick": PROGRAM, "what.json": json.dumps({"name": name, "harness": harness, "flavor": flavor,
                                                          "decode": SPEED[name], "models": listed}),
             "engine-pins.json": json.dumps(pins),
             "Package.resolved": json.dumps({"pins": [{"identity": "mlx-swift", "state": {"version": mlx}},
                                                      {"identity": "mlx-swift-lm", "state": {"revision": LM_COMMIT}}]})}
    for file, text in files.items():
        (folder / file).write_text(text)
    plist = folder / "mlx-swift_Cmlx.bundle" / "Contents" / "Info.plist"
    plist.parent.mkdir(parents=True)
    plist.write_bytes(plistlib.dumps({"DTXcodeBuild": xcode, "DTSDKBuild": "26A1"}))
    (folder / "yardstick").chmod(0o755)
    if code:
        (folder / "BUILD.json").write_text(json.dumps({
            "schema": 1, "recipe": "scripts/build_yardstick_mac.sh", "commit": "c" * 40, "code": code, "mlx-swift": mlx,
            **({"llama.cpp": llama} if folder.name.startswith("own-llama.cpp") else {}),
            "mlx-swift-lm": LM_COMMIT, "program_sha256": hashlib.sha256((folder / "yardstick").read_bytes()).hexdigest(),
            "xcode": xcode, "sdk": "26A1", "built": "2026-01-01"}))
    if release or code:
        names = sorted(p for p in folder.rglob("*") if p.is_file())
        (folder / ("BUNDLE.sha256" if release else mac_build.FILES)).write_text("".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {'./' if release else ''}{p.relative_to(folder)}\n" for p in names))
    return folder / "yardstick"


def published(*rows):
    """releases/index.json with (tag, archive names, LiteRT-LM, llama.cpp, MLX Swift) of each Mac release."""
    index = {"schema": 1, "releases": [], "latest": {"macos-arm64": {}}}
    for tag, archives, litert, llama, mlx in rows:
        index["releases"].append({
            "tag": tag, "platform": "macos-arm64",
            "engines": {"litert-lm": {"version": litert}, "llama.cpp": {"version": llama}, "mlx-swift": {"version": mlx}},
            "archives": [{"name": f"{name}.tar.gz", "bytes": 10, "sha256": "0" * 64} for name in archives]})
        index["latest"]["macos-arm64"][litert] = {"standard": {"tag": tag, "archives": [f"{n}.tar.gz" for n in archives]}}
    return index


OLD, NEW = ("v1.0.0", "b100", "0.33.0"), ("v1.1.0", "b200", "0.34.0")
TAGS = dict(zip(MODELS, NEW))


def lines(*runtimes, options=f"runs={RUNS}"):
    out = []
    for rt in runtimes or MODELS:
        out += [f"mac {rt} {MODELS[rt]} {TASK} {options}", f"mac {rt} {MODELS[rt]} {TASK} {options} beside={TAGS[rt]}"]
    return out


class Checkout(unittest.TestCase):
    """A copy of what the runner reads, a pinned stand-in program (an own build), a second one (a release) and one with the
    new MLX Swift (an own build too)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()  # macOS: /var is a link, and the runner prints the real path
        self.repo = self.work / "repo"
        shutil.copytree(REPO / "scripts", self.repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("prompts/text", "schema", "android/scripts"):
            shutil.copytree(REPO / name, self.repo / name)
        for name in ("android/bench/parsers.py", "ops/dashboard-v1/schedule.json", "environment.lock.json"):
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / name, self.repo / name)
        (self.repo / "releases").mkdir()
        self.index(("macos-new", ["new"], *NEW))
        self.pinned = program(self.repo / ".build/dd-mac/Build/Products/Release", "pinned", OLD, flavor="xcodebuild",
                              code="same")
        self.second = program(self.repo / ".build/beside/new", "second", NEW, release=True)
        self.own = self.own_build("1", code="same")
        self.register({"0.34.0": {"program_sha256": hashlib.sha256(self.own.read_bytes()).hexdigest()}})
        self.log = self.work / "launches"
        self.camp = self.work / "raw" / "camp"
        (self.work / "tmp").mkdir()
        # the runner asks this computer for its temporary folder and for heavy work beside it: neither belongs in a test
        for name, text in (("getconf", f'echo "{self.work}/tmp/"'),
                           # ps.<n> = the processes this computer has after n launches
                           ("ps", 'case "$1" in -Awwo) echo "S init" ;; *) echo "0.0 1 0 init"; '
                                  f'n=$(cat "{self.work}/launches" 2>/dev/null | wc -l); '
                                  f'cat "{self.work}/ps.$((n))" 2>/dev/null || : ;; esac')):
            tool = self.work / "bin" / name
            tool.parent.mkdir(exist_ok=True)
            tool.write_text(f"#!/bin/sh\n{text}\n")
            tool.chmod(0o755)
        self.path = f"{self.work}/bin:{os.environ['PATH']}"

    def own_build(self, name, versions=(*OLD[:2], NEW[2]), **more):
        return program(self.repo / f".build/beside/own-mlx-swift-0.34.0-{name}", "second", versions, flavor="xcodebuild", **more)

    def own_llama(self, **more):
        """The second program with the new llama.cpp, built here as well and registered."""
        folder = self.repo / ".build/beside/own-llama.cpp-b200-1"
        shutil.rmtree(folder, ignore_errors=True)
        built = program(folder, "second", (OLD[0], NEW[1], OLD[2]), flavor="xcodebuild", **{"code": "same", **more})
        self.register({}, {"b200": {"program_sha256": hashlib.sha256(built.read_bytes()).hexdigest()}})
        return built

    def register(self, entries, llama=None):
        (self.repo / "ops/beside-pins.json").write_text(json.dumps({"mlx-swift": entries, "llama.cpp-mac": llama or {}}))

    def index(self, *rows):
        (self.repo / "releases/index.json").write_text(json.dumps(published(*rows)))

    def runner(self, *cells, launches=None, **env):
        """What starts one run of the Mac runner over these lines."""
        path = self.work / "x.cells"
        path.write_text("\n".join(cells) + "\n")
        self.log.unlink(missing_ok=True)
        return dict(
            args=["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(path)], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, env={
                **{k: v for k, v in os.environ.items() if k == "BENCH_TEST_COMPILED" or not k.startswith(("BENCH_", "YS_", "DD_"))},
                "CAMPAIGN": "camp", "BENCH_COOLDOWN": "0", "BASE_COOLDOWN": "0", "GATE_COOLDOWN": "0", "TMPDIR": str(self.work / "tmp"),
                "PATH": self.path,
                "STANDIN_LOG": str(self.log), "STANDIN": json.dumps(launches or {}), "GUARD_WAIT": "0", "LEG_MARK": "",
                "RESULTS": "", "BENCH_EXTRA_CATALOG": "", **env})

    def run_cells(self, *cells, launches=None, **env):
        """One run over these lines; every launch as (program, runtime, file, …) in its order."""
        done = subprocess.run(**self.runner(*cells, launches=launches, **env))
        self.output = done.stdout
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])
        out = self.repo / "results/raw/camp"
        self.camp = out
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def told(self, name="BESIDE.txt"):
        path = self.camp / name
        return path.read_text().splitlines() if path.exists() else []

    def captures(self):
        return {p.name: [json.loads(line) for line in p.read_text().splitlines()] for p in sorted(self.camp.glob("*.jsonl"))}

    def pairs(self):
        path = self.camp / "beside_pairs.json"
        return json.loads(path.read_text())["pairs"] if path.exists() else []


def slug(rt):
    return f"{rt}_{MODELS[rt]}_{TASK}".replace("/", "_").replace(".", "_")


def pins(releases):
    """The tables ask which release is pinned (render_leaderboard.newer_than_pin): here it is one of the made-up ones, not this checkout's. A runtime
    without a made-up one keeps its own: the stored records of any week can bring it into the tables."""
    made_up, own = dict(zip(MODELS, releases)), render_leaderboard._pin
    return patch.object(render_leaderboard, "_pin", lambda platform, runtime: made_up.get(runtime) or own(platform, runtime))


class Pair(Checkout):
    def test_the_release_runner_uses_seconds_when_given(self):
        # No beside budget in whole minutes. The remaining seconds allow this pair.
        ran = self.run_cells(*lines("llama.cpp"), BENCH_BESIDE_MINUTES="0", BENCH_BESIDE_SECONDS="59")
        self.assertEqual([x["program"] for x in ran], ["pinned", "second", "second", "pinned"], self.told())

    def test_old_new_new_old_and_where_each_record_lands(self):
        ran = self.run_cells(*lines())
        self.assertEqual([(x["program"], x["runtime"]) for x in ran],
                         [(p, rt) for rt in MODELS for p in ("pinned", "second", "second", "pinned")], self.output)
        captures = self.captures()
        for rt, was, tag in zip(MODELS, OLD, NEW):
            with self.subTest(rt):
                pinned, beside = f"{slug(rt)}.jsonl", f"{slug(rt)}_beside{tag.replace('.', '_')}.jsonl"
                old_stamp = LM_COMMIT if rt == "mlx-swift" else was
                self.assertEqual([r["engineVersion"] for r in captures.pop(pinned)], [old_stamp] * RUNS)
                self.assertEqual([r["engineVersion"] for r in captures.pop(beside)], [tag] * 2 * RUNS)
                again = self.camp / "beside" / f"{beside[:-len('.jsonl')]}.old2.jsonl"
                self.assertEqual({json.loads(x)["engineVersion"] for x in again.read_text().splitlines()}, {old_stamp})
        self.assertEqual(captures, {})
        self.assertEqual((self.told("FAILURES.txt"), self.told("SKIPPED.txt"), self.told("FLAGGED.txt")), ([], [], []))
        self.assertEqual([p["order"] for p in self.pairs()], [["old", "new", "new", "old"]] * 3)
        for pair in self.pairs():
            self.assertTrue(pair["counts"])
            self.assertEqual((pair["old"]["decode"], pair["new"]["decode"], pair["changePct"]["decode"],
                              pair["old"]["warmRuns"], pair["new"]["warmRuns"]), (100.0, 110.0, 10.0, 4, 4))
            starts = [x["started"] for x in pair["launches"]]
            self.assertEqual(starts, sorted(starts))
        text = "\n".join(self.told())
        self.assertIn(f"PAIR litert-lm {MODELS['litert-lm']} {TASK} beside=v1.1.0: decode 100.0 -> 110.0 tok/s (+10.0 %", text)
        self.assertIn("NOTE llama.cpp beside=b200: the second program also has another LiteRT-LM v1.0.0 -> v1.1.0, "
                      "MLX Swift 0.33.0 -> 0.34.0, which this line does not run", text)
        self.assertIn("NOTE litert-lm beside=v1.1.0: built with another build flavor: xcodebuild -> mac-release", text)

    def test_a_program_without_the_text_option_is_told_with_its_reason(self):
        import not_run
        task = "native-benchmark-1024x256"
        rows = [f"mac litert-lm {MODELS['litert-lm']} {task} runs={RUNS}{more}" for more in (" native-prompt=text", " native-prompt=text beside=v1.1.0", "")]
        self.assertEqual([x["runtime"] for x in self.run_cells(*rows)], ["litert-lm"], self.output)
        said = self.told("SKIPPED.txt")
        name = "litert-lm" + not_run.TEXT, MODELS["litert-lm"], task
        self.assertEqual({key: why for key, [(why, _)] in not_run.skip_lines(said).items()},
                         {(*name, None, None): not_run.TOO_OLD, (*name, "v1.1.0", None): not_run.TOO_OLD}, said)
        self.assertEqual(self.told("FAILURES.txt"), [])
        with patch.object(dashboard_job, "ROOT", str(self.work)), patch.object(dashboard_job, "cells_measured", self.count(rows)):
            listed = dashboard_job.rows_not_run(os.path.relpath(self.camp, self.work), "rows.cells", "mac", "FakeM")
        self.assertEqual([(d["row"], d["why"], d["again"]) for d in listed], [(rows[0], not_run.TOO_OLD, not_run.NO)])

    def count(self, rows):
        """dashboard_job.cells_measured's answer for these rows, the last of them with its records."""
        (self.work / "rows.cells").write_text("\n".join(rows) + "\n")
        want = dashboard_job.cells_wanted(dashboard_job.load_cells(str(self.work / "rows.cells")), "mac")
        return lambda *_, **__: (want, collections.Counter({key: RUNS for key, cell in want.items() if not cell["opts"].get("native-prompt")}))

    def test_no_reader_of_the_campaign_meets_the_second_pinned_launch(self):
        self.run_cells(*lines("litert-lm"))
        inside = {json.loads(x)["id"] for p in (self.camp / "beside").glob("*.jsonl") for x in p.read_text().splitlines()}
        self.assertEqual(len(inside), RUNS)
        rows = list(build_summary.iter_device_records([str(self.camp.parent)]))
        self.assertEqual(len(rows), 3 * RUNS)
        self.assertFalse(inside & {r["id"] for _, r in rows})
        found = [r["id"] for _, r, _ in run_mac_matrix.campaign_records(self.camp)]
        self.assertEqual((len(found), inside & set(found)), (3 * RUNS, set()))
        pinned = [r for p, r in rows if not render_dashboard.is_beside_capture("mac", r["runtime"], r["model"]["id"], r["task"], p)]
        self.assertEqual({r["engineVersion"] for r in pinned}, {"v1.0.0"})
        self.assertEqual(len(pinned), RUNS)

    def test_the_table_shows_the_pinned_speed_in_the_pinned_cell(self):
        """From the runner's own files to the table's cells; also when the new release's lines are gone again."""
        self.run_cells(*lines())
        path, count = build_summary.build_device([str(self.camp.parent)], str(self.work / "summary"))
        self.assertEqual(count, 3 * 3 * RUNS)
        # MLX times the 127 steps after its first token. The fixture's b100 predates that clock in llama.cpp.
        pinned = {rt: 100.0 * 127 / 128 if rt == "mlx-swift" else 100.0 for rt in MODELS}
        both = {**pinned, **{f"{rt} {tag}": 110.0 * 127 / 128 if rt == "mlx-swift" else 110.0 for rt, tag in TAGS.items()}}
        for cells, want in ((lines(), both), (lines()[::2], pinned)):
            (self.work / "page.cells").write_text("\n".join(cells) + "\n")
            with patch.object(render_dashboard, "ROOT", str(self.work)), pins(OLD):
                out, _ = render_dashboard.build(str(self.work / "page.cells"), str(self.work / "none.json"), 10,
                                                datetime.date.today(), path, [str(self.camp.parent)])
            self.assertEqual({c["arm"]: c["decode_tps"] for c in out}, want)

    def test_a_pin_moved_by_hand_leaves_the_pinned_cells_their_numbers(self):
        """The pin is now the release that the beside= lines still name: the capture's name decides, not the stamp."""
        self.run_cells(*lines())
        path, _ = build_summary.build_device([str(self.camp.parent)], str(self.work / "summary"))
        with open(path, newline="") as stream:
            rows = list(csv.DictReader(stream))
        for r in rows:
            if "_beside" not in r["source"]:
                r["engine_version"] = TAGS[r["runtime"]]
        with open(path, "w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        (self.work / "page.cells").write_text("\n".join(lines()) + "\n")
        raw = [str(self.camp.parent)]
        with patch.object(render_dashboard, "ROOT", str(self.work)), pins(NEW):
            out, _ = render_dashboard.build(str(self.work / "page.cells"), str(self.work / "none.json"), 10,
                                            datetime.date.today(), path, raw)
        # MLX times the 127 steps after its first token. The fixture's b100 predates that clock in llama.cpp.
        pinned = {rt: 100.0 * 127 / 128 if rt == "mlx-swift" else 100.0 for rt in MODELS}
        self.assertEqual({c["arm"]: c["decode_tps"] for c in out if c["arm"] in MODELS}, pinned)
        with self.subTest("the history of the table"), pins(NEW):
            history = render_dashboard_html.history_rows(json.loads(json.dumps(out)), path, raw)
            self.assertEqual({(h["arm"], h["decode_tps"]) for h in history}, {(arm, round(speed, 2)) for arm, speed in pinned.items()})
        for rt in MODELS:
            page = [dict(r, task=render_leaderboard.HEADLINE_TASK, source=r["source"].replace(TASK, render_leaderboard.HEADLINE_TASK))
                    for r in rows if r["runtime"] == rt]
            claims = {("mac", rt, MODELS[rt]): [(TAGS[rt], {})]}
            with self.subTest("the leaderboard", runtime=rt), pins(NEW), \
                    patch.object(render_leaderboard, "load", lambda name: page if name == "device-runs.csv" else []), \
                    patch.object(render_leaderboard, "beside_tags", lambda: (claims, {})):
                text = render_leaderboard.generate()
                speeds = ("99.2", "109.1") if rt == "mlx-swift" else ("100.0", "110.0")
                for speed in speeds:
                    self.assertIn(speed, text)

    def test_other_work_beside_one_release_is_a_note(self):
        note = "NOTE llama.cpp beside=b200: other programs used the CPU beside the launches (old new new old): "
        for after, want in (((1, 2), ["nothing; WindowServer:395%; WindowServer:396%; nothing"]), ((0, 1, 2, 3), [])):
            with self.subTest(after):
                for n in range(4):
                    (self.work / f"ps.{n}").write_text(f"{394 + n}.0 4242 1 /System/Library/PrivateFrameworks/SkyLight.framework/Resources/WindowServer\n" if n in after else "")
                self.run_cells(*lines("llama.cpp"))
                self.assertEqual([x[len(note):] for x in self.told() if x.startswith(note)], want)
                self.assertEqual([x["busyOthers"] for x in self.pairs()[0]["launches"]],
                                 [[f"WindowServer:{394 + n}%"] if n in after else [] for n in range(4)])
                self.assertTrue(self.pairs()[0]["counts"])
                shutil.rmtree(self.camp)

    def test_the_second_program_has_its_own_caches_and_leaves_none(self):
        ran = self.run_cells(*lines("litert-lm"))
        self.assertIsNone(ran[0]["caches"])
        self.assertIsNone(ran[3]["caches"])
        self.assertEqual(ran[1]["caches"], ran[2]["caches"])
        self.assertTrue(ran[1]["caches"].startswith(str(self.work / "tmp")), ran[1])
        self.assertFalse(Path(ran[1]["caches"]).exists())

    def test_the_pinned_line_is_the_same_with_and_without_its_twin(self):
        with_twin = self.run_cells(*lines("llama.cpp"), CAMPAIGN="camp")[0]
        shutil.rmtree(self.camp)
        alone = self.run_cells(lines("llama.cpp")[0])
        self.assertEqual(alone, [with_twin])
        self.assertFalse((self.camp / "BESIDE.txt").exists())

    def test_a_second_run_of_the_campaign_measures_nothing_again(self):
        self.run_cells(*lines("llama.cpp"))
        before = self.captures()
        self.assertEqual(self.run_cells(*lines("llama.cpp")), [])
        self.assertEqual(self.captures(), before)

    def test_a_pair_measured_again_keeps_the_earlier_capture(self):
        self.run_cells(*lines("llama.cpp"))
        name = f"{slug('llama.cpp')}_besideb200.jsonl"
        first = (self.camp / name).read_text()
        self.run_cells(*lines("llama.cpp"), FORCE="1")
        self.assertEqual((self.camp / f"{name}.stopped1").read_text(), first)
        self.assertEqual(len(self.captures()[name]), 2 * RUNS)
        self.assertNotIn(self.captures()[name][0]["id"], first)

    def test_a_refused_pair_still_says_what_its_launches_gave(self):
        slow = {"decode": 80.0, "step": 8.0}
        told = self.refused("launch-failed", launches={"2": slow, "3": slow})
        self.assertRegex(told, r"launch 2 of 4 \(new\) says SPREAD \S+; decode by launch, not counted: old 100\.0, new 92\.0, new 92\.0, old 100\.0 tok/s\)")
        self.assertIn("not counted: old 100.0", self.pairs()[0]["detail"])

    def test_a_refused_pair_names_a_launch_without_a_speed(self):
        self.assertIn("not counted: old 100.0, new none, ", self.refused("launch-failed", launches={"2": {"exit": 1}}))

    def refused(self, word, *cells, count=None, **more):
        """The pair is refused with this word; the pinned capture stands and nothing of the pair is in the campaign."""
        ran = self.run_cells(*(cells or lines("llama.cpp")), **more)
        told = [x for x in self.told() if not x.startswith("NOTE ")]
        self.assertEqual(len(told), 1, told or self.output[-2000:])
        self.assertIn(f"REFUSED llama.cpp {MODELS['llama.cpp']} {TASK} beside=b200 reason={word} (", told[0])
        self.assertEqual({r["engineVersion"] for r in self.captures()[f"{slug('llama.cpp')}.jsonl"]}, {"b100"})
        self.assertEqual(len(self.captures()), 1, "no capture of the new release")
        self.assertEqual((self.told("FAILURES.txt"), self.told("FLAGGED.txt")), ([], []))
        self.assertEqual([(p["counts"], p["reason"]) for p in self.pairs()], [(False, word)])
        if count is not None:
            self.assertEqual(len(ran), count, ran)
        return told[0]

    def replace_second(self, *args, **more):
        shutil.rmtree(self.second.parent)
        self.second = program(self.second.parent, "second", *args, release=True, **more)

    def test_refused_before_a_launch(self):
        """Nothing of the pair starts when the programs cannot be compared."""
        cases = (("not-here", lambda: shutil.rmtree(self.second.parent)),
                 ("damaged", lambda: (self.second.parent / "engine-pins.json").write_text("{}")),
                 ("not-published", lambda: self.index(("macos-new", ["new"], "v1.1.0", "b300", "0.34.0"))),
                 ("other-version", lambda: self.replace_second(("v1.1.0", "b300", "0.34.0"))),
                 ("other-protocol", lambda: self.replace_second(NEW, harness="r5")),
                 ("other-flavor", lambda: self.replace_second(NEW, flavor="spm-lite")),
                 ("model-unknown", lambda: self.replace_second(NEW, models={"litert-lm": "org/m-litert"})),
                 ("other-model", lambda: self.replace_second(NEW, repos={"llama.cpp": "org/elsewhere"})))
        stub = self.repo / "scripts/bench_setup.py"
        stub.write_text(stub.read_text().replace('if __name__ == "__main__":', 'if __name__ == "__main__":\n    sys.exit("setup: no network")'))
        for word, change in cases:
            with self.subTest(word):
                shutil.rmtree(self.second.parent, ignore_errors=True)
                self.second = program(self.second.parent, "second", NEW, release=True)
                self.index(("macos-new", ["new"], *NEW))
                change()
                shutil.rmtree(self.repo / "results", ignore_errors=True)
                self.refused(word, count=1)

    def test_refused_when_both_programs_have_the_same_version(self):
        (self.pinned.parent / "engine-pins.json").write_text(json.dumps({"llama.cpp": {"version": "b200"}}))
        self.run_cells(*lines("llama.cpp"))
        self.assertIn("reason=same-version (both programs have llama.cpp b200)", self.told()[-1])
        self.assertEqual(list(self.captures()), [f"{slug('llama.cpp')}.jsonl"])

    def test_refused_when_nothing_names_the_pinned_version(self):
        (self.pinned.parent / "engine-pins.json").write_text("{}")
        self.run_cells(*lines("llama.cpp"))
        self.assertIn("reason=pinned-version-unknown", self.told()[-1])

    def test_refused_after_the_launches(self):
        """What only the records show: the pair is set aside whole, and the launches stay as evidence."""
        cases = (("launch-failed", {"2": {"exit": 1}}, 2), ("launch-failed", {"3": {"short": 1}}, 4),
                 ("launch-failed", {"4": {"decode": 0}}, 4), ("other-stamp", {"3": {"stamp": "b100"}}, 4),
                 ("other-run", {"2": {"file": "other.bin"}, "3": {"file": "other.bin"}}, 4),
                 ("other-run", {"2": {"prompt_version": "v2"}, "3": {"prompt_version": "v2"}}, 4),
                 ("other-prompt", {"2": {"prompt": 60}, "3": {"prompt": 60}}, 4),
                 ("run-ended", {"3": {"stop": "error"}}, 4), ("run-ended", {"4": {"flags": ["timeout"]}}, 4),
                 ("run-ended", {"2": {"flags": ["never-heard-of"]}}, 4),
                 ("drift", {"4": {"decode": 90.0}}, 4), ("drift", {"3": {"decode": 150.0}}, 4))
        for word, launches, count in cases:
            with self.subTest(word=word, launches=launches):
                shutil.rmtree(self.repo / "results", ignore_errors=True)
                self.refused(word, launches=launches, count=count)
                self.assertTrue(list((self.camp / "beside").glob("*.new*.jsonl")) or launches.get("2", {}).get("exit"))

    def test_a_small_change_of_the_prompt_is_a_note(self):
        self.run_cells(*lines("llama.cpp"), launches={"2": {"prompt": 31}, "3": {"prompt": 31}})
        self.assertIn("NOTE llama.cpp beside=b200: the prompt has 30 -> 31 tokens", self.told())
        self.assertTrue(self.pairs()[0]["counts"])

    def test_the_forced_counts_have_pairs_too(self):
        """native-benchmark-1024x256, the task the page compares first: the same launches, by each engine's own call."""
        task = "native-benchmark-1024x256"
        rows = [x.replace(TASK, task) for x in lines(options=f"runs={RUNS} context-tokens=2048")]
        ran = self.run_cells(*rows)
        turn = ["pinned", "second", "second", "pinned"]
        self.assertEqual([x["program"] for x in ran], turn + ["pinned", "second"] + turn * 2)
        self.assertEqual([(p["runtime"], p["task"], p["counts"]) for p in self.pairs()], [(rt, task, True) for rt in MODELS])
        new = {name: rows for name, rows in self.captures().items() if "_beside" in name}
        self.assertEqual(len(new), 3)
        for name, records in new.items():
            self.assertIn(f"_{task}_ctx2048_beside", name)
            self.assertEqual({r["task"] for r in records}, {task})
        shutil.rmtree(self.repo / "results")
        self.run_cells(*rows[-2:], launches={"2": {"split": "1024"}, "3": {"split": "1024"}})
        self.assertIn('reason=other-run (conditions.mlxPrefillSplit is "1023+1" and "1024")', self.told()[-1])

    def long(self, *runtimes, task="long-context-1024-gen256", **env):
        """One run over these runtimes' lines with a long prompt."""
        self.long_name = lambda rt: slug(rt).replace(TASK, task) + "_ctx2048"
        return self.run_cells(*(x.replace(TASK, task) for x in lines(*runtimes, options=f"runs={RUNS} context-tokens=2048")), **env)

    def test_a_long_prompt_gives_litert_lm_three_launches_a_side(self):
        three, two = ["old", "new", "new", "old", "old", "new"], ["old", "new", "new", "old"]
        for task in ("long-context-1024-gen256", "native-benchmark-1024x256"):
            with self.subTest(task):
                ran = self.long(task=task)
                self.assertEqual([(x["runtime"], {"pinned": "old", "second": "new"}[x["program"]]) for x in ran],
                                 [(rt, side) for rt in MODELS for side in (three if rt == "litert-lm" else two)], self.output)
                pairs = {p["runtime"]: p for p in self.pairs()}
                self.assertEqual({rt: (p["counts"], p["order"], len(p["launches"])) for rt, p in pairs.items()},
                                 {rt: (True, three, 6) if rt == "litert-lm" else (True, two, 4) for rt in MODELS})
                capture = self.captures()[f"{self.long_name('litert-lm')}_besidev1_1_0.jsonl"]
                self.assertEqual([r["id"] for r in capture],
                                 [i for x in pairs["litert-lm"]["launches"] if x["side"] == "new" for i in x["ids"]])
                self.assertEqual((len(capture), pairs["litert-lm"]["new"]["warmRuns"]), (3 * RUNS, 6))
                self.assertEqual(sorted(p.name.split(".")[-2] for p in (self.camp / "beside").glob("litert-lm*.jsonl")), ["old2", "old3"])
                self.assertIn(", old new new old old new, 6 and 6 warm runs", "\n".join(self.told()))
                shutil.rmtree(self.camp)

    def test_where_the_third_launch_begins(self):
        count = lambda rt, task: len(mac_beside.turns(rt, task))
        self.assertEqual([count("litert-lm", f"native-benchmark-{n}x256") for n in (128, 1023, 1024, 31744)], [3, 3, 5, 5])
        self.assertEqual([count("litert-lm", t) for t in ("short-chat", "long-context-31744-gen256")], [3, 5])
        self.assertEqual({count(rt, "long-context-1024-gen256") for rt in ("llama.cpp", "mlx-swift")}, {3})
        self.assertEqual([len(mac_beside.turns("litert-lm", "native-benchmark-1024x256", b)) for b in ("", "gpu", "cpu")], [5, 5, 3])

    def test_a_long_prompt_on_the_cpu_keeps_two_launches_a_side(self):
        """The same model and task on both backends, in one run."""
        task = "native-benchmark-1024x256"
        on = lambda b: [x.replace(TASK, task) for x in lines("litert-lm", options=f"runs={RUNS} backend={b} context-tokens=2048")]
        ran = self.run_cells(*on("gpu"), *on("cpu"))
        self.assertEqual(len(ran), 6 + 4, self.output)
        self.assertEqual([(p["counts"], p["order"]) for p in self.pairs()],
                         [(True, ["old", "new", "new", "old", "old", "new"]), (True, ["old", "new", "new", "old"])], self.told())
        self.assertEqual(sorted(len(rows) for name, rows in self.captures().items() if "_beside" in name), [2 * RUNS, 3 * RUNS])

    def test_a_launch_in_the_middle_that_fell_out_is_drift(self):
        """The first and the last launch of a release agree, the one between them does not."""
        for launch, side, speeds in (("4", "pinned", "100.0, 90.0, 100.0"), ("3", "new", "110.0, 90.0, 110.0")):
            with self.subTest(side):
                self.assertEqual(len(self.long("litert-lm", launches={launch: {"decode": 90.0}})), 6)
                self.assertIn(f"reason=drift (the {side} release itself gave {speeds} tok/s in its launches)", self.told()[-1])
                self.assertEqual(list(self.captures()), [f"{self.long_name('litert-lm')}.jsonl"])
                shutil.rmtree(self.camp)
        self.long("litert-lm", launches={"4": {"decode": 103.0}, "5": {"decode": 99.0}})
        self.assertEqual(self.pairs()[0]["driftPct"]["old"]["decode"], -3.9)  # 103 -> 99, not 100 -> 99

    def test_a_third_launch_that_fails_refuses_the_pair(self):
        ran = self.long("litert-lm", launches={"6": {"exit": 1}})
        self.assertEqual(len(ran), 6)
        self.assertIn("reason=launch-failed (launch 6 of 6 (new) says", self.told()[-1])
        self.assertEqual(len(self.captures()), 1)

    def test_a_pair_of_two_launches_a_side_is_read_beside_one_of_three(self):
        """A campaign whose LiteRT-LM pair ran as old new new old, then a run of today's order into the same campaign."""
        script = self.repo / "scripts/mac_beside.py"
        today = script.read_text()
        script.write_text(today.replace('MORE = (("old", "old3"), ("new", "new3"))', "MORE = ()"))
        self.assertEqual(len(self.long("litert-lm")), 4)
        script.write_text(today)
        self.assertEqual(len(self.long("litert-lm", task="native-benchmark-1024x256")), 6)
        self.assertEqual([len(p["order"]) for p in self.pairs()], [4, 6])
        rows = list(build_summary.iter_device_records([str(self.camp.parent)]))
        new = [r for p, r in rows if render_dashboard.is_beside_capture("mac", r["runtime"], r["model"]["id"], r["task"], p)]
        self.assertEqual((len(rows), len(new)), (2 * RUNS + 5 * RUNS, 5 * RUNS))
        self.assertEqual({r["engineVersion"] for r in new}, {"v1.1.0"})

    def test_another_compiler_is_a_note_for_a_library_that_comes_built(self):
        self.replace_second(NEW, xcode="27B9")
        self.run_cells(*lines("llama.cpp"))
        self.assertTrue(self.pairs()[0]["counts"])
        self.assertIn("NOTE llama.cpp beside=b200: built with another Xcode: 27A1 -> 27B9", self.told())

    def test_an_mlx_pair_needs_two_programs_that_differ_in_mlx_alone(self):
        rebuild = lambda **more: (shutil.rmtree(self.own.parent), self.own_build("1", **more))
        no_word = lambda: (self.pinned.parent / "BUILD.json").unlink()

        def unnamed():
            """What the build itself writes: the commit of mlx-swift-lm, which both programs have."""
            pins, listed = self.own.parent / "engine-pins.json", self.own.parent / mac_build.FILES
            was = mac_build.sha256(pins)
            pins.write_text(json.dumps({**json.loads(pins.read_text()), "mlx-swift": {"version": LM_COMMIT}}))
            listed.write_text(listed.read_text().replace(was, mac_build.sha256(pins)))
        cases = (("other-compiler", "Xcode is 27A1 and 27B9", lambda: rebuild(code="same", xcode="27B9")),
                 ("other-code", "the two programs differ in the benchmark's own code", lambda: rebuild(code="moved")),
                 ("code-unknown", "the pinned program does not say what it was built from", no_word),
                 ("not-registered", "ops/beside-pins.json names no Mac program with MLX Swift 0.34.0", lambda: self.register({})),
                 ("not-built", "no Mac program with MLX Swift 0.34.0 was built here", lambda: shutil.rmtree(self.own.parent)),
                 ("other-stamp", "would not name MLX Swift 0.34.0", unnamed),
                 ("damaged", "engine-pins.json in", lambda: (self.own.parent / "engine-pins.json").write_text("{}")))
        kept = {path: path.read_bytes() for path in (self.pinned.parent / "BUILD.json", self.repo / "ops/beside-pins.json")}
        for word, text, change in cases:
            with self.subTest(word):
                shutil.rmtree(self.own.parent, ignore_errors=True)
                self.own = self.own_build("1", code="same")
                for path, data in kept.items():
                    path.write_bytes(data)
                change()
                shutil.rmtree(self.repo / "results", ignore_errors=True)
                ran = self.run_cells(*lines("mlx-swift", "llama.cpp"))
                self.assertEqual([x["program"] for x in ran], ["pinned", "pinned", "second", "second", "pinned"])
                told = [x for x in self.told() if x.startswith(("PAIR", "REFUSED"))]
                self.assertEqual([x.split()[:2] for x in told], [["REFUSED", "mlx-swift"], ["PAIR", "llama.cpp"]])
                self.assertIn(f"reason={word} (", told[0])
                self.assertIn(text, told[0])
                self.assertEqual(self.told("FAILURES.txt"), [])

    def test_a_program_of_an_older_build_says_nothing(self):
        """BUILD.json of the build before this one names another file by its SHA-256."""
        with self.pinned.open("a") as stream:
            stream.write("# built again\n")
        self.run_cells(*lines("mlx-swift"))
        self.assertIn("reason=code-unknown", self.told()[-1])

    def test_every_record_of_an_mlx_pair_has_the_words_of_the_program_that_ran(self):
        self.run_cells(*lines("mlx-swift"))
        sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        name = f"{slug('mlx-swift')}_beside0_34_0.jsonl"
        self.assertEqual({(r["engineVersion"], r["engineArtifact"]) for r in self.captures()[name]}, {("0.34.0", "mlx-swift 0.34.0 as it was built")})
        self.assertEqual({r["engineArtifact"] for r in self.captures()[f"{slug('mlx-swift')}.jsonl"]}, {None})
        self.assertEqual([f["program_sha256"] for f in self.pairs()[0]["programs"].values()], [sha(self.pinned), sha(self.own)])
        self.assertEqual([x for x in self.told() if x.startswith("NOTE")], [])

    def test_the_build_that_fits_the_pinned_program_runs(self):
        """The pinned program was built again from newer code, and so was the second one: the entry still names the first."""
        shutil.rmtree(self.pinned.parent)
        self.pinned = program(self.pinned.parent, "pinned", OLD, flavor="xcodebuild", code="moved")
        self.own_build("2", code="moved")
        os.utime(self.own.parent)  # the build that does not fit is the newest folder
        self.register({"0.34.0": {"program_sha256": "0" * 64}})
        self.run_cells(*lines("mlx-swift"))
        self.assertTrue(self.pairs()[0]["counts"], self.told())
        self.assertIn(f"NOTE mlx-swift beside=0.34.0: another build than the one ops/beside-pins.json names, from {'c' * 9}", self.told())

    def test_pairs_in_turns_retry_only_the_missing_pair(self):
        rows = lines("llama.cpp", "mlx-swift", options=f"runs={RUNS} turns=chat")
        ran = self.run_cells(*rows, launches={"1": {"exit": 1}})
        self.assertEqual([r["program"] for r in ran], ["pinned"] * 2 + ["second"] * 2 + ["pinned"] * 3 + ["second"] * 2 + ["pinned"])
        self.assertEqual(sum(pair["counts"] for pair in self.pairs()), 2)

    def test_a_pinned_line_that_failed_has_no_pair(self):
        ran = self.run_cells(*lines("llama.cpp"), launches={"1": {"exit": 1}})
        self.assertEqual(len(ran), 1)
        self.assertEqual(len(self.told("FAILURES.txt")), 1)
        self.assertIn("reason=pinned-line", self.told()[-1])

    def test_a_pinned_capture_of_an_earlier_run_has_no_pair(self):
        """The pair compares launches of one session, minutes apart."""
        self.run_cells(lines("llama.cpp")[0])
        self.assertEqual(self.run_cells(*lines("llama.cpp")), [])
        self.assertIn("reason=pinned-line (its pinned line did not run and pass right before it in this run)", self.told()[-1])
        self.assertEqual(len(self.captures()), 1)

    def test_a_flagged_pinned_line_has_no_pair(self):
        ran = self.run_cells(*lines("llama.cpp"), launches={"1": {"decode": 0}, "2": {"decode": 0}})
        self.assertEqual([x["program"] for x in ran], ["pinned", "pinned"])  # the line and its one re-run
        self.assertIn("reason=pinned-line (the pinned program's own capture says DEAD 3)", self.told()[-1])

    def test_the_time_of_all_pairs_is_bounded_and_the_pinned_lines_all_run(self):
        ran = self.run_cells(*lines(options=f"runs={RUNS} cooldown=1"), BENCH_BESIDE_MINUTES="0")
        self.assertEqual([x["program"] for x in ran], ["pinned"] * 3)
        self.assertEqual(sum("reason=no-time (3 more launches take about" in x for x in self.told()), 3)
        self.assertEqual(len(self.captures()), 3)
        shutil.rmtree(self.camp)
        ran = self.long("litert-lm", "llama.cpp", BENCH_BESIDE_MINUTES="0", BENCH_COOLDOWN="1", BASE_COOLDOWN="1")
        self.assertEqual([x["program"] for x in ran], ["pinned"] * 2)
        self.assertEqual([re.search(r"no-time \((\d) more", x)[1] for x in self.told()], ["5", "3"])

    def test_a_launch_of_a_pair_cannot_outlast_the_time_of_the_pairs(self):
        ran = self.run_cells(*lines("llama.cpp"), BENCH_BESIDE_MINUTES="1", CELL_TIMEOUT="500")
        self.assertEqual(ran[0]["timeout"], "500")
        self.assertTrue(all(0 < int(x["timeout"]) <= 60 for x in ran[1:]), ran)

    def test_a_step_that_breaks_leaves_its_line_too(self):
        broken = self.repo / "scripts/mac_beside.py"
        broken.write_text("import no_such_module\n")
        ran = self.run_cells(*lines("llama.cpp"))
        self.assertEqual([x["program"] for x in ran], ["pinned"])
        self.assertEqual(self.told(), [f"REFUSED llama.cpp {MODELS['llama.cpp']} {TASK} beside=b200 reason=check-failed "
                                       "(mac_beside.py turns ended with exit 1)"])
        self.assertEqual(len(self.captures()), 1)

    def test_no_pair_in_round_mode(self):
        ran = self.run_cells(*lines("llama.cpp"), ROUNDS="2")
        self.assertEqual([x["program"] for x in ran], ["pinned", "pinned"])
        self.assertIn("reason=round-mode", self.told()[-1])

    def test_a_pair_that_was_cut_off_starts_again_and_loses_nothing(self):
        left = self.repo / "results/raw/camp/beside" / f"{slug('llama.cpp')}_besideb200.new1.jsonl"
        left.parent.mkdir(parents=True)
        left.write_text('{"cut": "off"}\n')
        self.run_cells(*lines("llama.cpp"))
        self.assertTrue(self.pairs()[0]["counts"])
        self.assertEqual(left.with_name(left.name + ".stopped1").read_text(), '{"cut": "off"}\n')
        self.assertEqual(len(self.captures()[f"{slug('llama.cpp')}_besideb200.jsonl"]), 2 * RUNS)

    def test_dry_run_starts_and_writes_nothing(self):
        path = self.work / "x.cells"
        path.write_text("\n".join(lines("llama.cpp")) + "\n")
        done = subprocess.run(["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(path), "--dry-run"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              env={**os.environ, "CAMPAIGN": "camp", "STANDIN_LOG": str(self.log), "PATH": self.path})
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn(f"DRY-RUN beside=b200: after the pinned launch new new old; new = {self.second}, old = {self.pinned}", done.stdout)
        self.assertFalse(self.log.exists())
        self.assertFalse((self.repo / "results/raw/camp").exists())

    def test_weekly_dry_run_counts_pairs_once(self):
        path = self.work / "x.cells"
        cells = (REPO / "matrices/dashboard-text-v1-mac-u.cells").read_text()
        for binary in (self.pinned, self.second, self.own):
            catalog = binary.with_name("what.json")
            data = json.loads(catalog.read_text())
            for rt, model in set(re.findall(r"^mac (\S+) (\S+)", cells, re.M)):
                data["models"][rt].append(dict(data["models"][rt][0], id=model, hfRepoId=model))
            catalog.write_text(json.dumps(data))
            manifest = binary.with_name("BUNDLE.sha256" if binary == self.second else mac_build.FILES)
            digest = hashlib.sha256(catalog.read_bytes()).hexdigest()
            manifest.write_text(re.sub(r"(?m)^[a-f0-9]+(?=  (?:\./)?what\.json$)", digest, manifest.read_text()))
        path.write_text(cells.replace("beside=b13683", "beside=b200").replace("beside=0.33.1", "beside=0.34.0"))
        done = subprocess.run(["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(path), "--dry-run"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              env={**os.environ, "CAMPAIGN": "camp", "STANDIN_LOG": str(self.log), "PATH": self.path})
        self.assertEqual(done.returncode, 0, done.stdout)
        plans = re.findall(r"after the pinned launch ([a-z ]+);", done.stdout)
        self.assertEqual(done.stdout.count(" run --runtime ") + sum(len(plan.split()) for plan in plans), 49, done.stdout)
        self.assertEqual(done.stdout.count("only if a launch is missing"), 8)
        self.assertFalse(self.log.exists())

    def test_dry_run_names_the_launches_of_each_backend(self):
        path = self.work / "x.cells"
        path.write_text("".join(x.replace(TASK, "native-benchmark-1024x256") + "\n" for b in ("gpu", "cpu")
                                for x in lines("litert-lm", options=f"runs={RUNS} backend={b} context-tokens=2048")))
        done = subprocess.run(["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(path), "--dry-run"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              env={**os.environ, "CAMPAIGN": "camp", "STANDIN_LOG": str(self.log), "PATH": self.path})
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(re.findall(r"after the pinned launch ([a-z ]+);", done.stdout), ["new new old old new", "new new old"], done.stdout)


class OwnLlama(Checkout):
    """The second program with a newer llama.cpp that was built here, from the pinned program's own commit."""

    def test_it_goes_before_a_published_one_and_its_records_have_its_words(self):
        own = self.own_llama()
        ran = self.run_cells(*lines("llama.cpp"))
        self.assertEqual([x["program"] for x in ran], ["pinned", "second", "second", "pinned"])
        new = self.pairs()[0]["programs"]["new"]
        sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual((new["program_sha256"], new["release"], self.pairs()[0]["counts"]), (sha(own), None, True))
        records = self.captures()[f"{slug('llama.cpp')}_besideb200.jsonl"]
        self.assertEqual({(r["engineVersion"], r["engineArtifact"]) for r in records}, {("b200", "llama.cpp b200 as it was built")})
        self.assertEqual([x for x in self.told() if x.startswith("NOTE")], [])  # llama.cpp is the one difference

    def test_what_refuses_it_and_when_a_published_one_runs(self):
        gone = lambda: self.index(("macos-new", ["new"], "v1.1.0", "b300", "0.34.0"))
        remove = lambda: shutil.rmtree(self.repo / ".build/beside/own-llama.cpp-b200-1")
        no_word = lambda: (self.pinned.parent / "BUILD.json").unlink()
        damage = lambda: (self.repo / ".build/beside/own-llama.cpp-b200-1/engine-pins.json").write_text("{}")
        cases = (("other-code", "the two programs differ in the benchmark's own code: run python3 scripts/build_mac_beside.py b200",
                  lambda: self.own_llama(code="moved")),
                 ("other-code", "the two programs differ in Xcode", lambda: self.own_llama(xcode="27B9")),
                 ("damaged", "is not as it was built", damage),
                 ("not-built", "no Mac program with llama.cpp b200 was built here", lambda: (gone(), remove())),
                 ("not-published", "none was built here: run python3 scripts/build_mac_beside.py b200 --register", lambda: (gone(), self.register({}))),
                 ("code-unknown", "the pinned program does not say what it was built from", lambda: (gone(), no_word())),
                 (None, "macos-new", remove), (None, "macos-new", lambda: self.register({})), (None, "macos-new", no_word))
        kept = (self.pinned.parent / "BUILD.json").read_bytes()
        for word, text, change in cases:
            with self.subTest(word=word, text=text):
                self.own_llama()
                (self.pinned.parent / "BUILD.json").write_bytes(kept)
                self.index(("macos-new", ["new"], *NEW))
                change()
                shutil.rmtree(self.repo / "results", ignore_errors=True)
                ran = self.run_cells(*lines("llama.cpp"))
                self.assertEqual(len(ran), 1 if word else 4, self.told())
                if word:
                    self.assertIn(f"reason={word} (", self.told()[-1])
                    self.assertIn(text, self.told()[-1])
                else:
                    self.assertEqual((self.pairs()[0]["counts"], self.pairs()[0]["programs"]["new"]["release"]), (True, text))


class Sick(Checkout):
    """A new release that does not run costs its own pairs, and not many of them."""
    TASKS = (TASK, "native-benchmark-1024x256", "native-benchmark-256x64")

    def three(self, launches):
        """Three pairs of llama.cpp, then one of LiteRT-LM: which program ran for whom."""
        rows = [x.replace(TASK, task) for task in self.TASKS for x in lines("llama.cpp")] + lines("litert-lm")
        shutil.rmtree(self.repo / "results", ignore_errors=True)
        ran = self.run_cells(*rows, launches=launches)
        self.assertEqual((len(self.captures()) - sum(p["counts"] for p in self.pairs()), self.told("FAILURES.txt")), (4, []))
        other = [x["program"] for x in ran if x["runtime"] == "litert-lm"]
        self.assertEqual(other, ["pinned", "second", "second", "pinned"])
        return [x["program"] for x in ran if x["runtime"] == "llama.cpp"], [p.get("reason") for p in self.pairs()]

    def test_after_two_pairs_that_its_launch_ended_it_starts_no_more(self):
        for launches, reasons, last in (
                ({"2": {"exit": 1}, "4": {"exit": 1}}, ["launch-failed", "launch-failed", "program-failed", None], ["pinned", "second", "pinned"]),
                ({"3": {"stop": "error"}, "7": {"decode": 0}}, ["run-ended", "launch-failed", "program-failed", None], ["second", "pinned", "pinned"])):
            with self.subTest(launches):
                ran, said = self.three(launches)
                self.assertEqual((said, ran[-3:]), (reasons, last))
                self.assertIn("reason=program-failed (2 pairs of this session ended in a failed launch of this release", "\n".join(self.told()))

    def test_two_models_it_cannot_run_leave_the_others_their_pairs(self):
        rows = [x.replace(TASK, task) for task in (*self.TASKS, "native-benchmark-128x64") for x in lines("llama.cpp")]
        self.run_cells(*rows, launches={"2": {"exit": 1}, "8": {"exit": 1}})
        self.assertEqual([p.get("reason") for p in self.pairs()], ["launch-failed", None, "launch-failed", None])

    def test_one_failure_a_warm_machine_and_the_pinned_program_do_not_count(self):
        warm = {"heat": "serious"}
        for launches, reasons in (({"2": {"exit": 1}}, ["launch-failed", None, None, None]),
                                  ({"2": warm, "3": warm, "6": warm, "7": warm}, ["launch-failed", "launch-failed", None, None]),
                                  ({"4": {"exit": 1}, "8": {"exit": 1}}, ["launch-failed", "launch-failed", None, None])):
            with self.subTest(launches):
                self.assertEqual(self.three(launches)[1], reasons)

    def test_a_launch_may_take_three_times_the_pinned_one_and_a_minute(self):
        ran = self.run_cells(*lines("llama.cpp", "mlx-swift"))
        self.assertEqual([ran[n]["timeout"] for n in (0, 4)], [None, None])    # the weekly lines keep their own limit
        limits = [int(x["timeout"]) for n in (0, 4) for x in ran[n + 1:n + 4]]
        self.assertEqual((len(limits), all(60 <= limit < 1800 for limit in limits)), (6, True), limits)  # without the rule: 1800


def gnu_timeout():
    """GNU's timeout, the program a Mac gets from Homebrew. Ubuntu 26.04 calls it gnutimeout: its plain timeout is another
    program, which refuses to run under the name gtimeout."""
    for name in ("gtimeout", "gnutimeout", "timeout"):
        path = shutil.which(name)
        if path and "GNU coreutils" in subprocess.run([path, "--version"], capture_output=True, text=True).stdout:
            return path
    return None


class Stopped(Checkout):
    """The runner is told to stop, or a launch reaches its time limit, while the engine hangs."""

    def tools(self):
        """GNU's gtimeout (where it is installed) and the stand-in, one after the other the only gtimeout."""
        tool = self.work / "bin/gtimeout"
        for real in (gnu_timeout(), str(REPO / "scripts/lib/stand-in/gtimeout")):
            if real:
                tool.unlink(missing_ok=True)
                tool.symlink_to(real)
                yield real

    def limit_the_hanging_launch(self, real):
        """That gtimeout behind a script that leaves nothing to the speed of the machine: a limit that ends the first launch
        before its engine has started to hang is doubled and tried again, and the launches after it have ten minutes."""
        tool, hangs = self.work / "bin/gtimeout", self.work / "hangs"
        tool.unlink()
        tool.write_text(f"""#!/bin/sh
flags="$1 $2" limit=$3; shift 3
[ ! -s "{hangs}" ] || limit=600
while :; do
  "{real}" $flags "$limit" "$@"; code=$?
  [ $code != 0 ] && [ ! -s "{hangs}" ] && [ "$limit" -lt 600 ] || exit $code
  limit=$((limit * 2))
done
""")
        tool.chmod(0o755)

    def engine(self, seconds):
        """The hanging engine's process id, once it has started."""
        path, end = self.work / "hangs", time.monotonic() + seconds
        while not (path.exists() and path.read_text()) and time.monotonic() < end:
            time.sleep(0.05)
        pid = int(path.read_text())
        path.unlink()
        return pid

    def gone(self, pid, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.05)
        os.kill(pid, signal.SIGKILL)
        return False

    def test_no_engine_outlives_a_runner_that_is_stopped(self):
        # what the time limit of the job, a cut of its session and Ctrl-C do: a signal to the runner's process group
        for tool in self.tools():
            for hang, seconds in (("obeys", 8), ("deaf", 30)):
                with self.subTest(hang, gtimeout=tool), subprocess.Popen(
                        **self.runner(lines("llama.cpp")[0], launches={"1": {"hang": hang}}), start_new_session=True) as run:
                    pid = self.engine(300)
                    os.killpg(run.pid, signal.SIGTERM)
                    self.assertTrue(self.gone(pid, seconds), "the engine still runs")
                    run.stdout.close()

    def test_the_next_run_takes_away_the_caches_of_a_runner_that_was_killed(self):
        left = lambda: sorted((self.work / "tmp").glob("beside-caches.*"))
        with subprocess.Popen(**self.runner(*lines("litert-lm"), launches={"2": {"hang": "obeys"}}), start_new_session=True) as run:
            self.engine(300)
            os.killpg(run.pid, signal.SIGKILL)
            run.stdout.close()
        self.assertEqual(len(left()), 1)
        used = self.work / "tmp" / f"beside-caches.{os.getpid()}.abcdef"  # of a runner that still runs
        used.mkdir()
        self.run_cells(lines("mlx-swift")[0])
        self.assertEqual(left(), [used])

    def test_an_engine_that_ignores_its_time_limit_ends_and_the_next_line_runs(self):
        for tool in self.tools():
            shutil.rmtree(self.repo / "results/raw/camp", ignore_errors=True)
            self.limit_the_hanging_launch(tool)
            ran = self.run_cells(lines("llama.cpp")[0], lines("mlx-swift")[0], launches={"1": {"hang": "deaf"}}, CELL_TIMEOUT="2")
            self.assertEqual([x["runtime"] for x in ran], ["llama.cpp", "mlx-swift"], tool)
            # an engine that nobody ends wakes up in the end and writes its records
            self.assertEqual(list(self.captures()), [f"{slug('mlx-swift')}.jsonl"], tool)
            self.assertTrue(self.gone(self.engine(1), 1))
            self.assertEqual(len(self.told("FAILURES.txt")), 1)


class Fetch(Checkout):
    """The second program comes by itself; the same failure twice waits for a person."""

    def setUp(self):
        super().setUp()
        shutil.rmtree(self.second.parent)
        self.tries = self.work / "tries"
        self.answer("exit 2", "setup: no network")

    def answer(self, end, text):
        """What the setup command does when the runner calls it."""
        (self.repo / "scripts/bench_setup_call.sh").write_text(f'echo "$@" >> {self.tries}\necho "{text}"\n{end}\n')
        real = (REPO / "scripts/bench_setup.py").read_text()
        (self.repo / "scripts/bench_setup.py").write_text(real.replace(
            'if __name__ == "__main__":', 'if __name__ == "__main__":\n    sys.exit(subprocess.call(["bash", '
            'str(Path(__file__).with_name("bench_setup_call.sh")), *sys.argv[1:]]))'))

    def test_two_tries_then_a_person(self):
        for tries in (1, 2, 2, 2):
            shutil.rmtree(self.repo / "results", ignore_errors=True)
            ran = self.run_cells(*lines("llama.cpp"))
            self.assertEqual([x["program"] for x in ran], ["pinned"])
            self.assertEqual(self.tries.read_text().splitlines(), ["mac --beside b200"] * tries)
            note = [x for x in self.told() if x.startswith("NOTE")]
            self.assertEqual(len(note), 1, self.told())
            self.assertIn("reason=not-here", self.told()[-1])
        self.assertIn("2 tries ended the same way (setup: no network): a person runs ./bench setup mac --beside b200", note[0])
        self.answer("exit 2", "setup: another cause")
        (self.repo / ".build/beside/.failed.json").write_text(json.dumps({"b200": {"cause": "x", "tries": 1}}))
        self.run_cells(*lines("llama.cpp"))
        self.assertEqual(json.loads((self.repo / ".build/beside/.failed.json").read_text())["b200"]["tries"], 1)

    def test_a_repaired_download_can_run_automatically(self):
        for repair in ("new index", "publisher repaired"):
            with self.subTest(repair=repair):
                self.index(("macos-new", ["new"], *NEW))
                shutil.rmtree(self.second.parent, ignore_errors=True)
                self.answer("exit 2", "setup: no network")
                for _ in range(2):
                    shutil.rmtree(self.repo / "results", ignore_errors=True)
                    self.run_cells(*lines("llama.cpp"))
                failed = mac_beside.failed_fetches(self.repo)
                self.assertEqual(json.loads(failed.read_text())["b200"]["tries"], 2)
                if repair == "new index":
                    self.index(("macos-repaired", ["repaired"], *NEW))
                else:
                    state = json.loads(failed.read_text())
                    state["b200"]["last"] = "2020-01-01T00:00:00"
                    failed.write_text(json.dumps(state))
                ready = self.work / "ready"
                shutil.rmtree(ready, ignore_errors=True)
                program(ready, "second", NEW, release=True)
                dest = self.second.parent.with_name("repaired") if repair == "new index" else self.second.parent
                self.answer(f"cp -R {ready} {dest}", "done")
                shutil.rmtree(self.repo / "results", ignore_errors=True)
                ran = self.run_cells(*lines("llama.cpp"))
                self.assertEqual([x["program"] for x in ran], ["pinned", "second", "second", "pinned"], self.told())
                self.assertEqual(json.loads(failed.read_text()), {})

    def test_it_comes_and_the_pair_runs(self):
        ready = self.work / "ready"
        program(ready, "second", NEW, release=True)
        self.answer(f"mkdir -p {self.second.parent.parent} && cp -R {ready} {self.second.parent}", "done")
        ran = self.run_cells(*lines("llama.cpp"))
        self.assertEqual([x["program"] for x in ran], ["pinned", "second", "second", "pinned"], self.output[-2000:])
        self.assertIn("cooldown", self.output.split("CELL llama.cpp")[0])  # the first line waits after a download


class Setup(Checkout):
    """./bench setup mac --beside: a program of its own folder, which nothing takes for the pinned one."""

    def setUp(self):
        super().setUp()
        check = patch.object(bench_setup, "check_mac")
        check.start()
        self.addCleanup(check.stop)

    def setup(self, tag):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            bench_setup.setup_beside(tag, root=self.repo)
        return out.getvalue()

    def test_it_never_is_the_program_to_run(self):
        shutil.rmtree(self.pinned.parent)
        self.assertIsNone(mac_program.find(self.repo, {}))
        self.assertIn("Already here, nothing downloaded.", self.setup("b200"))
        self.assertIn("Only cells lines with beside=b200 run it", self.setup("b200"))
        self.assertIsNone(mac_program.find(self.repo, {}))

    def test_stops(self):
        for tag, words in (("b999", "names no Mac program with llama.cpp b999"), ("newest", "takes one release"),
                           ("v9.0.0", "names no Mac program with LiteRT-LM v9.0.0"),
                           ("0.34.0", "python3 scripts/build_mac_beside.py 0.34.0 --register")):
            with self.subTest(tag), self.assertRaisesRegex(bench_setup.Stop, words):
                self.setup(tag)
        (self.second.parent / "what.json").write_text("{}")
        with self.assertRaisesRegex(bench_setup.Stop, r"is damaged \(./what.json\).*--beside b200 again"):
            self.setup("b200")

    def test_which_archive(self):
        self.index(("macos-1", ["one"], "v1.0.0", "b100", "0.33.0"), ("macos-3", ["three"], "v1.1.0", "b100", "0.33.0"),
                   ("macos-2", ["two", "two-other-gpu"], "v1.0.5", "b100", "0.33.0"))
        name = lambda rt, tag: mac_program.beside_archive(rt, tag, self.repo)[1]["name"]
        self.assertEqual((name("litert-lm", "v1.0.0"), name("llama.cpp", "b100")),
                         ("one.tar.gz", "three.tar.gz"))  # the newest release with that engine
        with self.assertRaisesRegex(ValueError, "several Mac programs with LiteRT-LM v1.0.5 and none as the default"):
            name("litert-lm", "v1.0.5")


class Rows(unittest.TestCase):
    """The cells files, and who takes which record."""

    def check(self, *cells, said=0):
        """`said`: 0 the errors, 1 the warnings of the list."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.cells"
            path.write_text("\n".join(cells) + "\n")
            return (validate_cells.validate_file(str(path))[said], validate_cells.measured_mac_rows(str(path)),
                    validate_cells.measured_mac_rows(str(path), pairs=True), render_dashboard.load_cells(str(path)))

    def test_a_pair_is_the_two_lines_one_after_the_other(self):
        line, twin = lines("litert-lm", options="context-tokens=2048 runs=4")
        other = lines("llama.cpp")[0]
        self.assertEqual(self.check(line, twin)[0], [])
        self.assertEqual(self.check(*(x.replace(TASK, "native-benchmark-1024x256") for x in (line, twin)))[0], [])
        self.assertEqual(self.check(line + " anchor=1", "# a comment", "android llama.cpp m short-chat", twin)[0], [])
        for cells, words in (((twin,), "right after its pinned line"), ((line, other, twin), "right after its pinned line"),
                             ((line, twin.replace("runs=4", "runs=2")), "with the same options"),
                             ((line, twin, twin.replace("v1.1.0", "v1.2.0")), "right after its pinned line"),
                             ((line, twin.replace("v1.1.0", "b200")), "is no release of litert-lm"),
                             ((line, twin + " anchor=1"), "is no anchor"),
                             ((line.replace(TASK, "vl-describe-catcouch-gen64"),
                               twin.replace(TASK, "vl-describe-catcouch-gen64")), "for native-benchmark-, short-chat and long-context-")):
            with self.subTest(cells):
                errors = self.check(*cells)[0]
                self.assertTrue(any(words in e for e in errors), errors)

    def test_an_mlx_line_without_its_program_is_said_and_stops_no_list(self):
        for programs, count in (({"0.34.0"}, 0), ({"0.33.1"}, 1)):
            with self.subTest(programs), patch.object(validate_cells, "mlx_programs", lambda: programs):
                self.assertEqual(self.check(*lines("mlx-swift"))[0], [])
                warnings = [w for w in self.check(*lines("mlx-swift"), said=1)[0] if "beside=" in w]
                self.assertEqual(len(warnings), count, warnings)
        self.assertIn("beside=0.34.0 is no mlx-swift release in ops/beside-pins.json (registered: 0.33.1)", warnings[0])

    def test_no_session_waits_for_a_pair(self):
        _, must, all_rows, cells = self.check(*lines())
        self.assertEqual((len(must), len(all_rows)), (3, 6))
        with tempfile.TemporaryDirectory() as tmp, patch.object(dashboard_job, "ROOT", tmp):
            (Path(tmp) / "x.cells").write_text("\n".join(lines()) + "\n")
            self.assertEqual(len(dashboard_job.mac_rung_cells("x.cells")), 3)
            with patch.object(dashboard_job, "sitting_rows", return_value=[]):
                self.assertEqual(dashboard_job.cells_with_records("raw/x", "x.cells", "mac", "Mac16,9"), (3, 0))

    def test_a_rung_carries_the_pair_of_its_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            schedule = root / "schedule.json"
            schedule.write_text(json.dumps({"devices": {"m": {"platform": "mac", "parts": [
                {"tag": "a", "cells": "part.cells", "rungs": ["one.cells", "two.cells"]}]}}}))
            (root / "part.cells").write_text("\n".join(lines("litert-lm", "llama.cpp")) + "\n")
            (root / "one.cells").write_text("\n".join(lines("litert-lm")) + "\n")
            (root / "two.cells").write_text(lines("llama.cpp")[0] + "\n")
            errors = validate_cells.check_rungs(["a"], str(schedule), root)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("missing 1 x mac llama.cpp", errors[0])

    def test_whose_capture(self):
        beside = render_dashboard.is_beside_capture
        for arm, name in (("litert-lm", "litert-lm_org_m_1_short-chat_besidev1_1_0.jsonl"),
                          ("litert-lm-cpu", "litert-lm_org_m_1_short-chat_cpu_ctx2048_besidev1_1_0.jsonl"),
                          ("llama.cpp", "llama_cpp_org_m_1_short-chat_ctx2048_besideb200.jsonl"),
                          ("mlx-swift", "mlx-swift_org_m_1_short-chat_beside0_34_0.jsonl")):
            with self.subTest(name):
                self.assertTrue(beside("mac", arm, "org/m.1", TASK, f"results/raw/c/{name}"))
                self.assertFalse(beside("mac", arm, "org/m.1", TASK, f"results/raw/c/{name.split('_beside')[0]}.jsonl"))
        cells = self.check(*lines("litert-lm", options="backend=cpu context-tokens=2048"))[3]
        name = "litert-lm_org_m-litert_short-chat_cpu_ctx2048"
        owner = lambda n: dashboard_job.beside_cell_of(cells, "mac", "litert-lm-cpu", MODELS["litert-lm"], TASK, n)
        self.assertEqual(owner(f"{name}_besidev1_1_0.jsonl")["opts"]["beside"], "v1.1.0")
        self.assertIsNone(owner(f"{name}.jsonl"))

    def test_a_part_can_give_its_pairs_more_time(self):
        """beside_minutes of a part: the runner gets it, and the session's place in the queue is that much longer. A part
        with pairs that names none gets the runner's default there. One without pairs gets nothing: an ExecuTorch line with
        beside= is a line like any other, and expected_hours has it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            anchor = f"mac mlx-swift {MODELS['mlx-swift']} short-chat anchor=1 runs=3"
            for name in ("anchors.cells", "page.cells", "n.cells", "t.cells"):
                (root / name).write_text("\n".join([anchor, *lines("litert-lm")]) + "\n")
            (root / "p.cells").write_text("\n".join([anchor, lines("litert-lm")[0], "# beside=v1.1.0 is not measured here"]) + "\n")
            other = f"mac executorch own-export/m {TASK} backend=mlx local=1 file=m.pte recipe=r beside=v1.5.2"
            (root / "e.cells").write_text("\n".join([anchor, lines("litert-lm")[0], other]) + "\n")
            part = lambda tag, **more: {"tag": tag, "cells": str(root / f"{tag}.cells"), "expected_hours": 1, **more}
            dev = {"platform": "mac", "display": "m", "identifier": "M", "queue": {"lane": "x", "mem_gb": 1},
                   "parts": [part("n", beside_minutes=35.5), part("t"), part("p"), part("e")]}
            schedule = {"cells": str(root / "page.cells"), "anchors": str(root / "anchors.cells"), "devices": {"m": dev}}
            told = {}
            with patch.dict(dashboard_job.PREFLIGHT, {"mac": lambda d, dry, files: {"free_gb": 100}}), \
                    patch.object(dashboard_job, "sitting_left", return_value=None), \
                    patch.object(dashboard_job, "LOG_DIR", tmp):
                for tag in ("n", "t"):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        dashboard_job.attempt(schedule, "m", dev, 1, argparse.Namespace(suffix=None, dry_run=True, cells=None, part=tag))
                    told[tag] = [x for x in out.getvalue().splitlines() if "bench matrix " in x and f"/{tag}.cells" in x]
                for tag in ("n", "t"):      # without the new releases, whatever the part says of their minutes
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        dashboard_job.attempt(schedule, "m", dev, 1, argparse.Namespace(suffix=None, dry_run=True, cells=None, part=tag, no_beside=True))
                    self.assertEqual(["BENCH_BESIDE_MINUTES='0'" in x or "BENCH_BESIDE_MINUTES=0" in x for x in out.getvalue().splitlines()
                                      if "bench matrix " in x and f"/{tag}.cells" in x], [True], out.getvalue())
            self.assertEqual([("BENCH_BESIDE_MINUTES='35'" in line) for tag in ("n", "t") for line in told[tag]], [True, False], told)
            (root / "band_queue.py").write_text(
                "import sys\na = sys.argv[1:]\nif a[0] == 'list': print('[]')\n"
                "if a[0] == 'add': print('hold', a[a.index('--hold-max') + 1])\n")
            with patch.dict(os.environ, {"BENCH_QUIET_TOOLS": tmp}), contextlib.redirect_stdout(io.StringIO()):
                hold = {tag: dashboard_job.queue_sittings(schedule, [{"key": "m", "state": "queue", "todo": [tag]}])["m"]
                        for tag in ("n", "t", "p", "e")}
            default = re.search(r"BENCH_BESIDE_MINUTES:-(\d+)}", (REPO / "scripts/bench_matrix_mac.sh").read_text())[1]
            self.assertEqual([int(hold[tag].rsplit(" ", 1)[1]) for tag in ("p", "e", "n", "t")],
                             [5940, 5940, 5940 + 35 * 60, 5940 + int(default) * 60])
            self.assertEqual(dashboard_job.beside_minutes({"expected_hours": 1}), 0)

    def test_the_ledgers_words(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(dashboard_job, "ROOT", tmp):
            self.assertEqual(dashboard_job.beside_words(["none"]), "")
            (Path(tmp) / "BESIDE.txt").write_text("NOTE x\nPAIR a\nREFUSED b reason=drift (x)\nREFUSED c reason=drift (y)\n"
                                                  "REFUSED d reason=not-here (z)\n")
            self.assertEqual(dashboard_job.beside_words(["."]),
                             "; new release beside the pinned one: 1 pair, 3 refused (drift x2, not-here)")


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main())
