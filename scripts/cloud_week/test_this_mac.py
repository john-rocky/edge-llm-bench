#!/usr/bin/env python3
"""python3 scripts/cloud_week/test_this_mac.py: the weekly run on a Mac, with a stand-in for the program and the Mac.

The Mac runner, the staging of the model files, the gate and the reply check are the real ones, so this runs on Linux too.
"""
import contextlib
import datetime
import errno
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import compare  # noqa: E402
import mac_list  # noqa: E402
import measured_files  # noqa: E402
import model_files  # noqa: E402
import model_list  # noqa: E402
import quiet_mac  # noqa: E402
import schedule  # noqa: E402
import session  # noqa: E402
import this_mac  # noqa: E402

os.environ.pop("CI", None)       # on GitHub the log names no program of the owner; the test that is about this sets it itself

GB = 10 ** 9
ANCHOR = "mlx-community/Qwen3-0.6B-4bit"
MODELS = {  # two models of the real list, so that the runner's own check of the rows knows their names
    "Qwen/Qwen3.5-0.8B": ("Qwen3.5 0.8B", [
        ("litert-lm", "litert-community/Qwen3.5-0.8B", "Qwen3.5-0.8B_dynamic_wi8_afp32.litertlm"),
        ("llama.cpp", "ggml-org/Qwen3.5-0.8B-GGUF", "Qwen3.5-0.8B-Q8_0.gguf"),
        ("mlx-swift", "mlx-community/Qwen3.5-0.8B-8bit", "")]),
    "LiquidAI/LFM3-1.7B": ("LFM3-1.7B", [
        ("litert-lm", "litert-community/LFM3-1.7B-LiteRT", "LFM3-1.7B_int8_ekv2048.litertlm"),
        ("llama.cpp", "LiquidAI/LFM3-1.7B-GGUF", "LFM3-1.7B-Q8_0.gguf"),
        ("mlx-swift", "LiquidAI/LFM3-1.7B-MLX-8bit", "")]),
    "Qwen/Qwen3-0.6B": ("Qwen3-0.6B", [("mlx-swift", ANCHOR, "")]),
}
CELLS = f"""mac mlx-swift {ANCHOR} short-chat anchor=1 runs=3
mac litert-lm litert-community/Qwen3.5-0.8B/Qwen3.5-0.8B_dynamic_wi8_afp32 short-chat runs=4 context-tokens=2048
mac llama.cpp ggml-org/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q8_0 short-chat runs=4 context-tokens=2048
mac mlx-swift mlx-community/Qwen3.5-0.8B-8bit short-chat runs=4 context-tokens=2048 exclude=no-reader-for-it
mac litert-lm litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_int8_ekv2048 native-benchmark-1024x256 runs=4 context-tokens=2048
mac llama.cpp LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-Q8_0 native-benchmark-1024x256 runs=4 context-tokens=2048
"""
# The stand-in program: writes records of the real form. $FAKE/<runtime> holds what its next launches do, a line each.
PROGRAM = r'''#!/usr/bin/env python3
import json, os, sys, time, uuid
from pathlib import Path
if sys.argv[1] == "version":
    print("yardstick stand-in flavor=xcode harness=r4")
    sys.exit()
if sys.argv[1] == "list":
    print(json.dumps({"models": json.load(open(os.environ["BENCH_EXTRA_CATALOG"]))}))
    sys.exit()
pins = json.load(open(os.environ["BENCH_ENGINE_PINS_FILE"]))
a = dict(zip(sys.argv[2::2], sys.argv[3::2]))
if a["--output"].endswith("/build.jsonl"):
    sys.exit()  # the pass that only writes LiteRT-LM's weight cache (bench_matrix_mac.sh build_weight_cache): not one of the row's launches
fake, runtime, model = Path(os.environ["FAKE"]), a["--runtime"], a["--model-id"]
with (fake / "calls").open("a") as f:
    f.write(f"{runtime} {model}\n")
todo = fake / runtime
lines = todo.read_text().splitlines() if todo.exists() else []
act = lines.pop(0) if lines else "ok"
todo.write_text("".join(x + "\n" for x in lines))
if act == "silent":
    sys.exit(17)
if act == "crash":
    sys.exit("error: the engine ended")
entry = next(e for e in json.load(open(os.environ["BENCH_EXTRA_CATALOG"]))[runtime] if e["id"] == model)
root = Path(os.environ["BENCH_MODELS_DIR"]) / runtime / (model if runtime == "mlx-swift" else entry["hfRepoId"]).replace("/", "__")
if not (root / (entry["primaryFile"] or "config.json")).exists():
    sys.exit(f"error: Missing staged model at {root}")
task = next(("native-benchmark-" + v for k, v in a.items() if k.endswith("native-benchmark")), a["--task"])
heat = "serious" if act == "hot" else "nominal"
if act == "torn":
    open(a["--output"], "a").write('{"schemaVersion": 1, "id": "x')
    sys.exit("error: ended")
speeds = [90, 100, 80, 100] if act == "spread" else [90, 100, 101, 100]
half = a.get("--litert-drafter")    # with or without the helper model in LiteRT-LM's file: an arm of its own
half = a.get("--mlx-drafter", half)
helped = {"speculativeDecoding": half == "on"} if half else {}
if half == "on":
    helped["drafter"] = {"guessedTokens": 90, "acceptedTokens": 45, "acceptedPct": 50.0, "tokensPerRound": 2.5}
if a.get("--mlx-drafter") == "on":
    helper = a["--mlx-drafter-model"]
    draft = root.parent / helper.replace("/", "__")
    assert (draft / "config.json").is_file() and (draft / "model.safetensors").is_file()
    helped["drafter"]["repo"] = helper
if act == "unasked":
    helped["drafter"] = {"guessedTokens": 1}
if act == "missing":
    helped.pop("drafter")
if act == "stopped":
    helped["drafter"]["passthroughReason"] = "stopped"
with open(a["--output"], "a") as out:
    for i in range(int(a["--runs"])):
        if act == "hang" and i == 2:
            os.setpgid(0, 0)  # as gtimeout does on a Mac: a signal to the runner's process group does not come here
            (fake / "hanging").write_text(str(os.getpid()))
            time.sleep(600)
        text = "The library opens at nine on Monday, and the reading room upstairs stays open until late in the evening."
        out.write(json.dumps({"schemaVersion": 1, "id": str(uuid.uuid4()), "task": task, "runtime": runtime + (f"-drafter-{half}" if half else ""),
            "engineVersion": pins.get(runtime, {}).get("version", "v0"), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "outputSample": text, "modelRevision": "a" * 40,
            "device": {"modelIdentifier": "Mac16,1", "systemName": "macOS", "isLowPowerModeEnabled": act == "low power"},
            "model": {"id": model, "hfRepoId": entry["hfRepoId"], "primaryFile": entry["primaryFile"]},
            "metrics": {"decodeTokensPerSecond": speeds[i], "promptTokensPerSecond": 1000, "coldRun": i == 0,
                "generatedTokenCount": 256, "promptTokenCount": 1024, "firstTokenLatencyMS": 100, "loadTimeSeconds": 1,
                "initialThermalState": heat, "finalThermalState": heat},
            "parameters": {"maxTokens": 256}, "conditions": helped}) + "\n")
        out.flush()
'''


class FakeMac:
    """A Mac whose clock runs only when somebody sleeps or a launch passes, with other programs on demand."""
    cores = 8

    def __init__(self, at="2026-12-23T01:00:10"):
        self.now = datetime.datetime.fromisoformat(at).timestamp()
        self.slept_away, self.busy, self.gpu_used, self.swapped = 0.0, 0.0, 0.0, 0
        self.state = {}      # fields of a Reading that differ from a quiet Mac
        self.cpu = 0.1       # processor cores and share of the GPU other programs use from now on
        self.gpu_share = 0.0
        self.waits = []
        self.on_sleep = lambda: None

    def pass_time(self, seconds, cpu=None, gpu=None):
        self.now += seconds
        self.busy += seconds * (self.cpu if cpu is None else cpu)
        self.gpu_used += seconds * (self.gpu_share if gpu is None else gpu)

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.pass_time(seconds)
        self.on_sleep()

    def clock(self):
        return self.now

    def gpu(self):
        return self.read().gpu

    def read(self):
        return quiet_mac.Reading(**{**dict(
            awake=self.now - self.slept_away, clock=self.now, ticks=(int(self.busy * 100), 0, 0, 0), own=0.0,
            cpu={7: (self.busy, "mds_stores")}, gpu={"0x1": (self.gpu_used, "WindowServer")}, swapped=self.swapped,
            available=20 * GB, pressure=1, heat=0, mains=True, low_power=False, idle=4000.0, backup=False), **self.state})


class WeekTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        self.fake = self.top / "fake"
        self.fake.mkdir()
        program = self.top / "yardstick"
        program.write_text(PROGRAM)
        program.chmod(0o755)
        (self.top / "engine-pins.json").write_text(json.dumps({"litert-lm": {"version": "v9"}}))
        self.cells = self.top / "week.cells"
        self.cells.write_text(CELLS)
        self.data, known = self.model_files()
        bits = self.top / "bits.json"
        bits.write_text(json.dumps(known))
        home = self.top / "home"
        home.mkdir()
        # The runner's guard reads the machine's process list: here it reads one of a quiet Mac, so a job of this machine changes no test.
        ps = self.top / "quiet" / "ps"
        ps.parent.mkdir()
        ps.write_text(f'#!/bin/sh\n[ "$*" = "-Awwo stat=,command=" ] && {{ echo "S /sbin/launchd"; exit 0; }}\nPATH="{os.environ["PATH"]}" exec ps "$@"\n')
        ps.chmod(0o755)
        environment = {"PATH": f"{ps.parent}{os.pathsep}{os.environ['PATH']}", "HOME": str(home),
                       "FAKE": str(self.fake), "YS_BIN": str(program), "BASE_COOLDOWN": "0",
                       "HF_HOME": str(self.top / "hf"), "HF_HUB_CACHE": str(self.top / "hf/hub"),
                       "BENCH_MODELS_DIR": str(self.top / "models")}
        self.memory, self.disk, self.free = 16 * this_mac.GIB, 1000 * GB, 900 * GB
        self.fetch_published = compare.fetch_published
        for change in (patch.dict(os.environ, environment), patch.object(this_mac, "WORK", self.top / "work"),
                       patch.object(model_files, "BITS_FILE", bits),
                       patch.object(model_list, "load", lambda: self.data),
                       patch.object(compare, "memory_bytes", lambda: self.memory),
                       patch.object(this_mac.bench_setup, "check_mac"),
                       patch.object(compare, "fetch_published", side_effect=AssertionError("unexpected download")),
                       patch.object(this_mac.shutil, "disk_usage", lambda folder: SimpleNamespace(free=self.free, total=self.disk))):
            change.start()
            self.addCleanup(change.stop)
        for name in ("BENCH_RAW_ROOT", "BENCH_ENGINE_PINS_FILE", "DD_MAC", this_mac.SCHEDULED):
            os.environ.pop(name, None)  # patch.dict puts them back
        self.mac = FakeMac()
        self.log, self.notices = [], []
        self.during = []  # what other programs do in the next launches: (cores, share of the GPU, fields)
        original = this_mac.Session.start_runner
        def start_runner(session, *args):
            end = original(session, *args)
            cores, gpu, change = self.during.pop(0) if self.during else (None, None, None)
            self.mac.pass_time(20, cores, gpu)
            if change:
                change()
            now = self.mac.read()
            return now._replace(gpu={**end.gpu, **now.gpu})
        change = patch.object(this_mac.Session, "start_runner", start_runner)
        change.start()
        self.addCleanup(change.stop)

    def model_files(self, wanted=MODELS):
        """Tiny model files in the Hub's own layout, and the model list that names them."""
        models, known = [], {}
        for base, (name, files) in wanted.items():
            entry = {"id": name.lower(), "base": base, "name": name, "params_b": 1, "thinking": False, "released": "2026-12-01", "why": [], "licence": {"read": True}, "files": []}
            for runtime, repo, file in files:
                folder = self.top / "hf/hub" / ("models--" + repo.replace("/", "--")) / "snapshots" / ("a" * 40)
                folder.mkdir(parents=True)
                if file:
                    (folder / file).write_bytes(repo.encode())
                else:
                    for part in ("config.json", "tokenizer_config.json", "tokenizer.json"):
                        (folder / part).write_text('{"model_type": "qwen3"}')
                    (folder / "model.safetensors").write_bytes(repo.encode())
                key = compare.answer_check.content_key(folder / file)
                known[key] = {"groups": {"body": {"forms": {"INT8": 1.0}}}}
                entry["files"].append({"runtime": runtime, "repo": repo, "file": file, "sha256": key, "set": "w8",
                                       "revision": "a" * 40, "bytes": 2 * GB, "shards": 1, "answers": {}})
            models.append(entry)
        return {"models": models, "week": {"max_file_bytes": {"mac": 40 * GB}}}, known

    def go(self, run="0001", newest=False, **settings):
        ctx = SimpleNamespace(older={}, less=[], own_list=False, new_mac_list=newest, settings={"lists": {"this-mac": str(self.cells)}, "this-mac": settings}, run=run,
                              date="2026-12-23", device="this-mac", results=self.top / "results", log=self.log.append,
                              dry_run=False, tell=lambda text, goes_on: self.notices.append(text))
        self.ctx = ctx
        result = this_mac.run(ctx, mac=self.mac)
        folders = [Path(f) for f in result["folders"]]
        return result, folders[-1] if folders else None  # the folder of this night

    def size(self, name, gb):
        for model in self.data["models"]:
            for file in model["files"]:
                if file["file"] == name:
                    file["bytes"] = int(gb * GB)

    def session(self, folder):
        return json.loads((folder / "SESSION.json").read_text())

    def calls(self):
        path = self.fake / "calls"
        return path.read_text().splitlines() if path.exists() else []

    # ------------------------------------------------------------ the whole path
    def test_python_file(self):
        f = self.data["models"][0]["files"][0]
        row = f"mac litert-lm-python {f['repo']} short-chat file={f['file']} revision="
        self.cells.write_text(row + f["revision"])
        _, (item,), _ = this_mac.read_list(self.cells)
        file, = item.files
        self.assertEqual((file["runtime"], file["sha256"]), ("litert-lm-python", f["sha256"]))
        self.cells.write_text(row + "b" * 40)
        _, (item,), _ = this_mac.read_list(self.cells)
        self.assertIn("litert-lm-python", item.out)

    def test_gguf_pair_fetches_counts_and_drops_both_files_once(self):
        target = "LiquidAI/LFM3-1.7B-GGUF"
        repo = "LiquidAI/LFM3-1.7B-DFlash2-GGUF"
        helper = repo + "/LFM3-1.7B-DFlash2-Q4_0.gguf"
        self.cells.write_text("".join(f"mac llama.cpp {target}/LFM3-1.7B-Q8_0 short-chat runs=4 drafter={half} drafter-file={helper}\n"
                                      for half in ("off", "on")))
        _, (item,), _ = this_mac.read_list(self.cells)
        model, draft = item.files
        self.assertEqual((model["repo"], model["revision"]), (target, "a" * 40))
        self.assertEqual((draft["ref"], draft["repo"], draft["revision"], draft["bytes"]),
                         (helper, repo, "d061c25fbbc1c516a1e0ff077e0195bf860d2277", 231948000))
        (compare.snapshot(model) / model["file"]).unlink()
        disk = {}
        self.assertFalse(this_mac.disk_short(item, item.files, disk))
        self.assertIn(model["bytes"] + draft["bytes"], [size for size, _, _ in disk.values()])

        def download(file):
            folder = compare.snapshot(file)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / file["file"]).write_bytes(file["repo"].encode())

        with patch.object(compare, "fetch_published", side_effect=download) as fetched:
            self.assertFalse(this_mac.fetch(item.files, self.log.append))
            self.assertEqual(fetched.call_count, 2)
        self.assertTrue(all(this_mac.in_cache(f) for f in item.files))
        this_mac.delete_fetched(item.files, [], self.log.append)
        self.assertFalse(any(this_mac.in_cache(f) for f in item.files))

    def test_inside_gguf_uses_one_pinned_file_from_the_new_list(self):
        repo, name = "other/helper", "model.gguf"
        mid = repo + "/model"
        row = f"mac llama.cpp {mid} short-chat runs=4"
        self.cells.write_text("".join(f"{row} drafter={half}\n" for half in ("off", "on")))
        model = self.data["models"][0]
        entry = dict(where="inside", model=model["id"], bytes=len(repo), revision="b" * 40,
                     sha256=hashlib.sha256(repo.encode()).hexdigest())
        tables = {"tracked-models.json": self.data, "file-bits.json": {}, "drafters.json": {"llama.cpp": {repo: {name: entry}}}}
        extra = this_mac.newest_tables(self.cells, "origin", lambda url, sure: json.dumps(tables[Path(url).name]).encode())
        self.assertEqual(this_mac.release.validate_file(self.cells, **extra)[0], [])
        _, (item,), _ = this_mac.read_list(self.cells, newest=True)
        file, = item.files
        self.assertEqual((item.name, item.base, file["model_id"], file["revision"], file["sha256"]),
                         (model["name"], model["base"], mid, entry["revision"], entry["sha256"]))
        disk = {}
        self.assertFalse(this_mac.disk_short(item, item.files, disk))
        self.assertEqual(sum(size for size, _, _ in disk.values()), len(repo))

        def download(file):
            folder = compare.snapshot(file)
            folder.mkdir(parents=True)
            (folder / name).write_bytes(repo.encode())

        with patch.object(compare, "fetch_published", side_effect=download) as fetched:
            self.assertFalse(this_mac.fetch(item.files, self.log.append))
            fetched.assert_called_once()
        self.assertTrue(this_mac.in_cache(file))
        this_mac.delete_fetched(item.files, [], self.log.append)
        self.assertFalse(this_mac.in_cache(file))
        self.cells.write_text(row + "\n")
        with self.assertRaisesRegex(ValueError, "no file for llama.cpp"):
            this_mac.read_list(self.cells, newest=True)

    def test_mlx_helper_is_fetched_checked_counted_and_removed(self):
        self.measure_mlx_helper("LiquidAI/LFM2.5-2.6B-DSpark")

    def test_a_helper_only_in_the_newest_commit_is_fetched_and_both_halves_run(self):
        self.measure_mlx_helper("example/Only-At-Head", newest=True)

    def test_a_helper_goes_after_two_holds(self):
        self.measure_mlx_helper("LiquidAI/LFM2.5-2.6B-DSpark", held=True)

    def measure_mlx_helper(self, helper, newest=False, held=False):
        target, revision = "LiquidAI/LFM2.5-2.6B-MLX-4bit", "b" * 40
        more, known = self.model_files({"LiquidAI/LFM2.5-2.6B": ("LFM2.5", [("mlx-swift", target, "")])})
        self.data["models"] += more["models"]
        bits = self.top / "bits.json"
        bits.write_text(json.dumps({**json.loads(bits.read_text()), **known}))
        self.cells.write_text("".join(f"mac mlx-swift {target} short-chat runs=4 drafter={half} drafter-file={helper}\n"
                                      for half in ("off", "on")))
        content = {"config.json": b'{"model_type": "qwen3"}', "model.safetensors": b"helper weights"}
        shas = {name: hashlib.sha256(data).hexdigest() for name, data in content.items()}
        weights, digest = content["model.safetensors"], compare.model_bits.content_key(shas)
        entry = {"where": "beside", "revision": revision, "bytes": len(weights), "sha256": digest, "shards": 1}
        table = self.top / "drafters.json"
        table.write_text(json.dumps({"mlx-swift": {target: {helper: entry}}}))
        if newest:
            local, remote = self.top / "checkout/drafters.json", "https://example.invalid/repo/" + "c" * 40
            local.parent.mkdir()
            local.write_text("{}")
            tables = {"tracked-models.json": json.dumps(self.data).encode(), "file-bits.json": bits.read_bytes(),
                      "drafters.json": table.read_bytes()}
            self.assertTrue(this_mac.release.validate_file(self.cells)[0])
            requested = []

            def get(url, sure):
                self.assertTrue(sure)
                requested.append(url)
                return tables[url.rsplit("/", 1)[-1]]

            with patch.object(this_mac, "DRAFTERS", local):
                extra = this_mac.newest_tables(self.cells, remote, get)
            self.assertEqual(requested, [f"{remote}/models/{name}" for name in tables])
            self.assertEqual(this_mac.release.validate_file(self.cells, **extra)[0], [])
            table = local
        with patch.object(this_mac, "DRAFTERS", table), patch.object(compare, "fetch_published", self.fetch_published), \
                patch.object(compare.model_bits, "hub_files", return_value=(revision, {
                    "config.json": {"size": len(content["config.json"])},
                    "model.safetensors": {"size": len(weights), "sha256": shas["model.safetensors"]}})) as hub, \
                patch.object(compare.model_bits, "open_hub", side_effect=lambda url: io.BytesIO(content[url.rsplit("/", 1)[-1]])):
            if held:
                with patch.object(this_mac.Session, "start_runner", side_effect=quiet_mac.NoMemory("busy")):
                    self.assertTrue(self.go(keep_files=False)[0]["open"])
                    paths = list(map(Path, this_mac.fetched()))
                    self.assertTrue(paths and all(path.exists() for path in paths))
                    self.assertFalse(self.go(keep_files=False)[0]["open"])
                    self.assertFalse(any(path.exists() for path in paths))
                    self.assertEqual(this_mac.fetched(), {})
                return
            result, folder = self.go(keep_files=False, newest=newest)
        self.assertEqual(result["state"], "complete", self.log)
        hub.assert_called_once_with(helper, revision)
        session = self.session(folder)
        self.assertEqual(session["rows_with_records"], 2)
        (job,) = session["jobs"]
        self.assertEqual([f["sha256"] for f in job["model_files"] if f["repo"] == helper], [digest])
        runs = [json.loads(line) for path in folder.glob("*.jsonl") for line in path.read_text().splitlines()]
        self.assertEqual({r["runtime"] for r in runs}, {"mlx-swift-drafter-off", "mlx-swift-drafter-on"})
        self.assertEqual({r["conditions"]["drafter"]["repo"] for r in runs if r["conditions"]["speculativeDecoding"]}, {helper})
        self.assertFalse((self.top / "hf/hub" / ("models--" + helper.replace("/", "--"))).exists())

    def test_the_page_knows_which_files_the_mac_checked(self):
        rows = [r for r in CELLS.splitlines() if "Qwen3.5-0.8B" in r]
        self.cells.write_text("\n".join(r.split(" exclude=")[0] for r in rows) + "\n")
        _, folder = self.go()
        (job,) = self.session(folder)["jobs"]
        _, items, _ = this_mac.read_list(self.cells)
        expected = [{k: f[k] for k in ("runtime", "model_id", "repo", "revision", "file", "sha256", "bytes")}
                    for f in items[0].files]
        self.assertEqual(len(expected), 3)
        self.assertEqual(job["model_files"], expected)
        for name in job["captures"]:
            self.assertNotIn("sha256", json.loads((folder / name).read_text().splitlines()[0])["model"])

        results, page = self.top / "results", self.top / "page.html"
        def build():
            subprocess.run([sys.executable, str(this_mac.ROOT / "bench"), "page", "--results", str(results),
                            "--out", str(page)], check=True, capture_output=True, text=True)
            return page.read_text()

        text = build()
        self.assertIn("MLX (Swift package)", text)
        self.assertNotIn("whether anybody can download", text)

        # Stage a file supplied from outside the Hub cache, through the local staging path.
        file = self.data["models"][0]["files"][0]
        source = compare.snapshot(file) / file["file"]
        local = self.top / "own" / source.name
        local.parent.mkdir()
        shutil.copyfile(source, local)
        bits = dict.fromkeys(("format", "groups", "bpw", "tied_head"))
        file.update(local=str(local), parts=[local.name], bits=bits)
        self.mac.pass_time(3600)
        with patch.object(compare.model_bits, "read_model", return_value=bits):
            _, folder = self.go(run="0002")
        line = self.session(folder)["jobs"][0]["model_files"][0]
        self.assertEqual(line, {**expected[0], "repo": "", "revision": ""})
        self.assertNotIn(str(self.top), json.dumps(line))
        self.assertIn("whether anybody can download", build())

    def test_a_long_python_mlx_row_resumes_after_a_stop(self):
        from test_mlxlm_mac import entry, fake_venv

        venv, libraries = fake_venv(self.top, "mlx", "0.32.5", "0.32.5", "0.32.2", 1.0)
        python = venv / "bin/python"
        lock = self.top / "lock.json"
        lock.write_text(json.dumps({"arms": {"mlx-lm": {"mac": entry(venv, "0.32.5", libraries)}}}))
        python.write_text(python.read_text().rstrip() + f' --lock "{lock}"\n')
        task = "long-context-32768-gen256"
        row = f"mac mlx-lm {ANCHOR} {task} revision={'a' * 40} runs=1 cooldown=7"
        self.cells.write_text(row + "\n")
        _, items, _ = this_mac.read_list(self.cells)
        item, = items
        short = row.replace(task, "long-context-2048-gen256")
        self.assertGreater(item.seconds(row), item.seconds(short))
        self.assertGreater(item.memory(row), item.memory(short))
        ctx = SimpleNamespace(older={}, less=[], own_list=False, settings={"lists": {"this-mac": str(self.cells)}},
                              run="0001", results=self.top / "results", dry_run=True, log=self.log.append)
        launch = this_mac.Session.start_runner

        def stop_after_capture(session, cell, env):
            launch(session, cell, env)
            raise quiet_mac.TimeUp("the session was stopped")

        with patch.dict(os.environ, MLXLM_PYTHON=str(python)):
            part, = this_mac.plan(ctx, mac=self.mac)["parts"]
            self.assertEqual((part["rows"], part["download_gb"], part["minutes"]), ([row], 0, round(item.minutes(), 1)))
            with patch.object(this_mac.Session, "start_runner", stop_after_capture):
                result, stopped = self.go()
            self.assertEqual(result["state"], "partial")
            self.assertEqual(len(list(stopped.glob("*.jsonl.cut*"))), 1)
            self.mac.pass_time(3600)
            result, completed = self.go()
        self.assertEqual(result["state"], "complete", self.log)
        measured, = self.session(completed)["jobs"][0]["launches"]
        self.assertEqual((measured["row"], measured["gate"]), (row, "OK"))
        self.assertEqual(measured["seconds_estimated"], round(item.seconds(row)))

    def test_a_quiet_week(self):
        result, folder = self.go()
        self.assertEqual((result["state"], result["line"]), ("complete", "2 models measured"), self.log)
        self.assertEqual(folder.name, "2026-12-23-cloud-week-this-mac-mac")
        session = self.session(folder)
        self.assertEqual((session["schema"], session["run"], session["admitted"], session["platform"]),
                         ("cloud-week-session.v1", "0001", True, "mac"))
        self.assertEqual((session["rows_planned"], session["rows_with_records"]), (5, 4))
        self.assertEqual([r["reason"] for r in session["rows_without_number"]], ["no reader for it"])
        self.assertEqual(session["engines"], {"litert-lm": ["v9"]})
        self.assertEqual(len(list(folder.glob("*.jsonl"))), 5)  # the anchor and four rows
        self.assertEqual(len(self.calls()), 5)
        self.assertEqual(self.calls()[0], f"mlx-swift {ANCHOR}")
        self.assertTrue((folder / "text_screen.json").is_file())
        log = json.loads((folder / "quiet_log.json").read_text())
        self.assertEqual([e["disturbed"] for e in log], [[]] * 5)
        self.assertEqual(sorted(p.name for p in (self.top / "work").iterdir()), ["running"])
        # the model files of the Hub cache were linked, never moved
        self.assertTrue(all(compare.published_source({**f, "model_id": f["repo"]})
                            for m in self.data["models"] for f in m["files"]))

    def helper_rows(self):
        repo, file = "litert-community/gemma-4-E2B-it-litert-lm", "gemma-4-E2B-it.litertlm"     # models/drafters.json: a helper inside
        more, known = self.model_files({"google/gemma-4-E2B-it": ("Gemma 4 E2B", [("litert-lm", repo, file)])})
        self.data["models"] += more["models"]
        bits = self.top / "bits.json"
        bits.write_text(json.dumps({**json.loads(bits.read_text()), **known}))
        self.cells.write_text("".join(f"mac litert-lm {repo} short-chat runs=4 context-tokens=2048 drafter={half}\n" for half in ("off", "on")))

    def test_the_retry_names_its_half(self):
        self.helper_rows()
        (self.fake / "litert-lm").write_text("hot\nhot\n")
        _, folder = self.go()
        self.assertIn(" drafter=off first=", (folder / "FLAGGED.txt").read_text())

    def test_the_wrong_half_is_tried_again(self):
        self.helper_rows()
        (self.fake / "litert-lm").write_text("unasked\nmissing\nunasked\nstopped\n")
        _, folder = self.go()
        session = self.session(folder)
        self.assertEqual(session["rows_with_records"], 0)
        self.assertEqual([line["reason"] for line in session["rows_without_number"]],
                         ["drafter-ran-unasked", "drafter-did-not-run"])
        self.assertEqual([line["launches"] for line in session["jobs"][0]["launches"]], [2, 2])

    def test_a_list_of_ones_own_with_and_without_a_helper_model(self):
        """The list has both halves of the pair. The runner gets one row at a time, and its own check of the list sees one half."""
        self.helper_rows()
        result, folder = self.go()
        self.assertEqual((result["state"], result["line"]), ("complete", "1 model measured"), (folder / "runner.log").read_text()[-800:])
        self.assertEqual(self.session(folder)["rows_with_records"], 2)
        ran = {json.loads(line)["runtime"] for path in folder.glob("*.jsonl") for line in path.read_text().splitlines()}
        self.assertEqual((len(list(folder.glob("*.jsonl"))), ran), (2, {"litert-lm-drafter-off", "litert-lm-drafter-on"}))
        self.cells.write_text(self.cells.read_text().splitlines(True)[1])       # a run of several nights reads its list anew each night
        with self.assertRaisesRegex(SystemExit, "drafter=on stands alone"):
            this_mac.plan(self.ctx, mac=self.mac)

    def test_nothing_is_measured_twice_in_one_run(self):
        self.go()
        count = len(self.calls())
        result, folder = self.go()
        self.assertEqual((result["state"], result["line"], folder.name),
                         ("complete", "2 models measured", "2026-12-23-cloud-week-this-mac-mac"))
        self.assertEqual(len(self.calls()), count)
        result, folder = self.go(run="0002")  # the next week
        self.assertEqual((result["state"], folder.name), ("complete", "2026-12-23-cloud-week-this-mac-r2-mac"))
        self.assertEqual(len(self.calls()), 2 * count)

    def test_a_disturbed_launch_is_taken_again(self):
        self.during = [(None, None, None), (3.0, None, None), (0.1, 0.2, None)]  # the anchor, then CPU, then GPU
        result, folder = self.go()
        self.assertEqual(result["state"], "complete", self.log)
        first = self.session(folder)["jobs"][0]["launches"][0]
        self.assertEqual((first["state"], first["launches"], first["disturbed"]), ("measured", 3, 2))
        aside = sorted(p.name.split(".jsonl.")[1] for p in folder.glob("*.disturbed*"))
        self.assertEqual(aside, ["disturbed", "disturbed2"])
        self.assertEqual(len(list(folder.glob("*.jsonl"))), 5)
        self.assertTrue(any("3.0 processor cores (mds_stores 3.0)" in line for line in self.log), self.log)
        self.assertTrue(any("20 % of the GPU (WindowServer 20.0 %)" in line for line in self.log), self.log)

    def test_a_row_that_stays_disturbed_has_a_reason_and_no_number(self):
        self.during = [(None, None, None)] + [(3.0, None, None)] * 3
        result, folder = self.go()
        self.assertEqual(result["line"], "2 models measured, 1 row without a number")
        session = self.session(folder)
        self.assertEqual(session["jobs"][0]["launches"][0]["state"], "disturbed")
        self.assertIn("other programs used 3.0 processor cores", session["rows_without_number"][0]["reason"])
        self.assertEqual(session["rows_with_records"], 3)

    def test_the_speed_never_decides(self):
        """Runs that disagree on a quiet Mac are repeated once, as in every Mac run, and then kept with a flag."""
        (self.fake / "litert-lm").write_text("spread\nspread\n")
        result, folder = self.go()
        self.assertEqual(result["state"], "complete", self.log)
        launch = self.session(folder)["jobs"][0]["launches"][0]
        self.assertEqual((launch["launches"], launch["disturbed"], launch["state"]), (2, 0, "measured"))
        self.assertTrue(launch["gate"].startswith("SPREAD"))
        self.assertEqual(len(list(folder.glob("*.attempt1"))), 1)
        self.assertIn("(retry kept; ⚠ downstream)", (folder / "FLAGGED.txt").read_text())
        self.assertIn(this_mac.GATE_REST, self.mac.waits)
        self.assertEqual(launch["seconds"], 20 + quiet_mac.WINDOW + 20 + this_mac.GATE_REST)

    def test_the_reason_is_the_error_of_the_program(self):
        """After a launch come LiteRT-LM's log of its own end and the runner's notes on the weight cache."""
        said = """=== CELL litert-lm / org/model / long-context-1024-gen256 ctx=2048 runs=4 round=1 (18:10:33) ===
error: Input token ids are too long. Exceeding the maximum number of tokens allowed: 1369 >= 1280
INFO: [accelerator_registry.cc:43] DestroyAccelerator: ptr=0x79f46eeb80, name=NpuAccelerator
the program ended with code 1
this launch wrote the weight cache itself: firstEver
dropped a weight cache: ~/caches/model_mldrift_weight_cache.bin

=== campaign dir: results/raw/week ===
FAIL litert-lm org/model long-context-1024-gen256 ctx=2048 round=1
"""
        session = SimpleNamespace(printed=lambda start: said, runner_code=1)
        self.assertIn("1369 >= 1280", this_mac.Session.last_words(session, 0))
        said = "\n".join(line for line in said.splitlines() if not line.startswith("error:"))
        self.assertEqual(this_mac.Session.last_words(session, 0), "the program ended with code 1")

    def test_a_crash_in_mlx_gives_the_error_above_the_notes_of_the_compiler(self):
        said = """=== CELL mlx-swift / org/model / long-context-1024-gen256 ctx=2048 runs=4 round=1 (18:10:33) ===
MLX/ErrorHandler.swift:345: Fatal error: [metal::Device] Unable to build metal library from source
mlx/backend/metal/kernels/steel/attn/kernels/steel_attention_nax.h:950:122: error: reference to overloaded function could not be resolved
[[kernel, max_total_threads_per_threadgroup(WM * WN * 32)]] void attention_nax_dsplit(
                                                                 ^

 at mlx-swift/Source/Cmlx/mlx-c/mlx/c/transforms.cpp:15
the program ended with code 133

=== campaign dir: results/raw/week ===
"""
        session = SimpleNamespace(printed=lambda start: said, runner_code=1)
        self.assertEqual(this_mac.Session.last_words(session, 0),
                         "MLX/ErrorHandler.swift:345: Fatal error: [metal::Device] Unable to build metal library from source")

    def test_a_model_with_an_unexplained_row_is_still_open(self):
        item = SimpleNamespace(base="model")
        job = {"base": item.base, "rows": ["one", "two"], "state": "complete",
               "launches": [{"row": "one", "state": "measured"}]}
        before = [(None, {"jobs": [job]})]
        self.assertEqual(this_mac.still_open([item], before), [item])
        job["launches"].append({"row": "two", "state": "failed", "reason": ""})
        self.assertEqual(this_mac.still_open([item], before), [item])
        job["launches"][-1]["reason"] = "the program ended with code 17"
        self.assertEqual(this_mac.still_open([item], before), [])

    def test_a_failed_launch_runs_again_after_the_other_models(self):
        (self.fake / "llama.cpp").write_text("crash\n")
        result, folder = self.go()
        self.assertEqual(len(self.calls()), 6)
        self.assertEqual(self.calls()[-1], self.calls()[2])
        self.assertEqual(result["line"], "2 models measured")
        job = self.session(folder)["jobs"][0]
        self.assertEqual(len(job["captures"]), 2)
        self.assertEqual([line["state"] for line in job["launches"]], ["measured", "measured", "left out"])
        self.assertEqual(job["launches"][1]["launches"], 2)

    def test_the_last_failure_gives_its_end_code(self):
        self.cells.write_text(CELLS.splitlines()[1] + "\n")
        (self.fake / "litert-lm").write_text("crash\nsilent\n")
        result, folder = self.go()
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.session(folder)["rows_without_number"][0]["reason"], "the program ended with code 17")

    def test_no_retry_after_end_by(self):
        self.cells.write_text(CELLS.splitlines()[1] + "\n")
        (self.fake / "litert-lm").write_text("crash\n")
        result, folder = self.go(end_by="01:01")
        self.assertEqual(len(self.calls()), 1)
        self.assertFalse(result["open"])
        self.assertEqual(self.session(folder)["rows_without_number"][0]["reason"], "error: the engine ended")

    def test_a_crash_is_a_reason(self):
        (self.fake / "llama.cpp").write_text("crash\nok\ncrash\n")
        result, folder = self.go()
        launch = self.session(folder)["jobs"][0]["launches"][1]
        self.assertEqual((launch["state"], launch["launches"]), ("failed", 2))
        self.assertEqual(launch["reason"], "error: the engine ended")
        self.assertEqual(result["line"], "2 models measured, 1 row without a number")

    def test_the_night_ends_inside_a_model(self):
        self.during = [(None, None, None), (None, None, None), (None, None, lambda: self.mac.pass_time(6 * 3600))]
        result, folder = self.go()
        self.assertEqual(result["state"], "partial")
        session = self.session(folder)
        self.assertEqual(result["folders"], [str(folder)])
        self.assertEqual([(j["name"], j["state"], len(j["captures"])) for j in session["jobs"]],
                         [("Qwen3.5 0.8B", "complete", 2), ("LFM3-1.7B", "left", 0)])
        self.assertIn("hours of the settings are over", session["jobs"][1]["reason"])
        # the next night takes the model that is missing, and only that one
        self.mac = FakeMac("2026-12-24T01:00:10")
        before = len(self.calls())
        result, second = self.go()
        self.assertEqual(result["state"], "complete", self.log)
        self.assertEqual([j["name"] for j in self.session(second)["jobs"]], ["LFM3-1.7B"])
        self.assertEqual(len(self.calls()) - before, 3)  # the anchor of the new session and two rows

    def test_half_a_model_is_set_aside(self):
        self.during = [(None, None, None), (None, None, lambda: self.mac.pass_time(6 * 3600))]
        result, folder = self.go()
        self.assertEqual((result["state"], self.session(folder)["admitted"]), ("partial", False))
        self.assertEqual(len(list(folder.glob("*.jsonl"))), 1)      # the anchor
        self.assertEqual(len(list(folder.glob("*.jsonl.cut"))), 1)  # the one row that was measured

    def test_a_model_that_does_not_fit_waits(self):
        """What the end of the hours cuts off is thrown away. So a long model does not start in a night that is nearly over, and a shorter
        one takes its place. The next night begins with the long one, even when it is longer than the hours."""
        self.cells.write_text(CELLS + f"mac mlx-swift {ANCHOR} native-benchmark-1024x256 runs=4 context-tokens=2048\n")
        with patch.dict(mac_list.SECONDS, {"LiquidAI/LFM3-1.7B": 3000}):
            result, folder = self.go(end_by="01:30")
            jobs = self.session(folder)["jobs"]
            self.assertEqual([(j["name"], j["state"], len(j["launches"])) for j in jobs],
                             [("Qwen3.5 0.8B", "complete", 3), ("LFM3-1.7B", "left", 0), ("Qwen3-0.6B", "complete", 1)])
            self.assertRegex(jobs[1]["reason"], r"^about \d+ minutes, and \d\d are left$")
            self.assertFalse(jobs[1].get("held"))
            self.assertEqual((result["state"], list(folder.glob("*.cut*"))), ("partial", []))
            self.mac = FakeMac("2026-12-24T01:00:10")
            result, folder = self.go(end_by="01:30")
        self.assertEqual(result["state"], "complete", self.log)
        self.assertEqual([j["name"] for j in self.session(folder)["jobs"]], ["LFM3-1.7B"])

    def test_the_pace_of_this_night_counts(self):
        """By the estimate the second model fits, and the launches of this night take six times as long."""
        self.during = [(None, None, lambda: self.mac.pass_time(280))] * 3
        result, folder = self.go(end_by="01:20")
        self.assertEqual([j["state"] for j in self.session(folder)["jobs"]], ["complete", "left"], self.log)

    def test_each_launch_rests_once(self):
        """Before LiteRT-LM's launch the runner writes the weight cache in a pass of its own, and rests after it. So only the look for
        quiet comes before that pass, and the row's rest does not come twice."""
        sleep = self.top / "quiet/sleep"        # the runner's own rest stands in its log, and takes no time here
        sleep.write_text('#!/bin/sh\necho "slept $1" >&2\n')
        sleep.chmod(0o755)
        self.cells.write_text(CELLS.replace(" runs=4", " runs=4 cooldown=60"))
        rest, look = this_mac.REST, quiet_mac.WINDOW
        _, folder = self.go()
        self.assertEqual(self.mac.waits, [rest, look, 60, look, 60])
        self.assertEqual([line.get("seconds") for job in self.session(folder)["jobs"] for line in job["launches"]],
                         [20 + look, 80, None, 20 + look, 80])
        passes = (folder / "runner.log").read_text().split("=== weight cache of ")[1:]
        self.assertEqual(len(passes), 2)
        for part in passes:
            self.assertRegex(part.split("=== CELL ")[0], r"=== cooldown 60s ===\nslept 60\n")
        self.mac.waits.clear()
        with patch.dict(os.environ, {"BENCH_LITERT_CACHE_KEEP": "1"}):      # then the runner makes no such pass, and does not rest
            _, folder = self.go(run="0002")
        self.assertEqual(self.mac.waits, [rest, 60, 60, 60, 60])
        self.assertNotIn("slept 60", (folder / "runner.log").read_text())
        row, llama = CELLS.splitlines()[1:3]
        self.assertTrue(this_mac.runner_rests(row, ""))
        for other, twin in ((row, row + " beside=v9"), (row + " backend=npu", ""), (llama, ""), (row.replace("short-chat", "vl-short"), "")):
            self.assertFalse(this_mac.runner_rests(other, twin), other)

    def test_a_signal_ends_the_engine_and_keeps_what_is_whole(self):
        (self.fake / "llama.cpp").write_text("ok\nhang\n")
        def stop():
            while not (self.fake / "hanging").exists():
                time.sleep(0.1)
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=stop, daemon=True).start()
        original = this_mac.compare_screen.end_session
        with self.assertRaises(SystemExit), \
                patch.object(this_mac.compare_screen, "end_session", lambda child: original(child) or "Still running: x"):
            self.go()
        self.assertIn("Still running: x", self.log[-1])
        folder, = (self.top / "results/raw").iterdir()
        session = self.session(folder)
        self.assertEqual([j["state"] for j in session["jobs"]], ["complete", "left"])
        self.assertEqual((session["state"], session["admitted"], session["ended"] is None), ("partial", True, False))
        self.assertEqual(len(list(folder.glob("*.jsonl.cut"))), 2)
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.fake / "hanging").read_text()), 0)
        self.assertEqual((self.top / "work/running").read_text(), "")  # no number that another program may get
        self.assertEqual(sorted(p.name for p in (self.top / "work").iterdir()), ["running"])

    def test_a_power_cut_is_closed_by_the_next_start(self):
        _, folder = self.go()
        session = self.session(folder)
        job = session["jobs"][1]
        job.update(state="running", captures=job["captures"][:1])  # what the file says while the second row runs
        session.update(ended=None, state="partial")
        (folder / "SESSION.json").write_text(json.dumps(session))
        (self.top / "work" / folder.name / "models").mkdir(parents=True)
        result, second = self.go()
        self.assertEqual(result["state"], "complete", self.log)
        first = self.session(folder)
        self.assertEqual([j["state"] for j in first["jobs"]], ["complete", "left"])
        self.assertEqual((len(list(folder.glob("*.jsonl"))), len(list(folder.glob("*.cut")))), (3, 2))
        self.assertEqual([j["name"] for j in self.session(second)["jobs"]], ["LFM3-1.7B"])

    # ------------------------------------------------------------ what a model needs
    def test_too_little_memory(self):
        self.size("LFM3-1.7B-Q8_0.gguf", 32.9)
        self.size("LFM3-1.7B_int8_ekv2048.litertlm", 29.4)
        self.memory = 36 * this_mac.GIB
        result, folder = self.go()
        self.assertEqual((result["state"], result["line"]), ("complete", "1 model measured, 1 left out on this Mac"))
        reasons = [r["reason"] for r in self.session(folder)["rows_without_number"]]
        self.assertEqual(reasons, ["no reader for it", "too large for this Mac: 29.4 GB file, 36 GB memory",
                                   "too large for this Mac: 32.9 GB file, 36 GB memory"])
        self.assertEqual(self.go()[0]["line"], "1 model measured, 1 left out on this Mac")  # no other night changes it
        self.memory = 48 * this_mac.GIB  # one of the two fits: it gets its numbers, the other its reason
        self.mac.state = {"available": 45 * GB}
        result, folder = self.go(run="0002")
        job = self.session(folder)["jobs"][1]
        self.assertEqual([(line["state"], line.get("reason")) for line in job["launches"]],
                         [("measured", None), ("left out", "too large for this Mac: 32.9 GB file, 48 GB memory")])
        result, folder = self.go(run="0003", memory_share=0.65)
        self.assertEqual((result["line"], self.session(folder)["rows_with_records"]), ("2 models measured", 4))

    def test_a_skipped_row_keeps_its_planned_content(self):
        row = next(row for row in CELLS.splitlines() if "LFM3-1.7B-Q8_0" in row)
        self.cells.write_text(row + "\n")
        self.size("LFM3-1.7B-Q8_0.gguf", 32.9)
        _, items, _ = this_mac.read_list(self.cells)
        sha = items[0].files[0]["sha256"]
        _, folder = self.go()
        job, = self.session(folder)["jobs"]
        launch, = job["launches"]
        self.assertEqual((job["state"], launch["row"], launch["state"]), ("skipped", row, "left out"))
        self.assertIn("too large for this Mac", launch["reason"])
        self.assertEqual(launch.get("planned_sha256"), sha)

    def test_the_memory_a_file_held_goes_before_its_size(self):
        self.size("Qwen3.5-0.8B-Q8_0.gguf", 32.9)
        self.memory = 36 * this_mac.GIB
        self.mac.state = {"available": 27 * GB}
        result, folder = self.go()
        self.assertEqual((result["state"], result["line"]), ("complete", "2 models measured"), self.log)
        session = self.session(folder)
        self.assertEqual([(n["row"].split()[1], n["note"]) for n in session["rows_with_note"]], [
            ("llama.cpp", "the file (32.9 GB) is larger than this Mac's free memory (27.0 GB), partly read from disk")])
        self.assertEqual(len(list(folder.glob("*.jsonl.trial"))), 1)
        self.assertEqual(len(self.calls()), 6)  # the trial beside the anchor and four rows
        # the trial fails: the row says why, and the file is not started again
        (self.fake / "llama.cpp").write_text("crash\n")
        self.size("Qwen3.5-0.8B-Q8_0.gguf", 40)
        result, folder = self.go(run="0002")
        line, = [x for x in self.session(folder)["jobs"][0]["launches"] if " llama.cpp " in x["row"]]
        self.assertEqual((line["state"], line["reason"]), ("left out", "the file (40.0 GB) is larger than this Mac's "
                         "memory, partly read from disk, and its trial run failed: error: the engine ended"))

    def test_a_small_mac_tries_a_file_without_a_record(self):
        """It never has the whole file and 2 GB more free: half of its memory is enough to try."""
        self.size("LFM3-1.7B-Q8_0.gguf", 5)
        self.memory = 8 * this_mac.GIB
        self.mac.state = {"available": 4.4 * GB}
        result, folder = self.go()
        self.assertEqual((result["state"], result["line"]), ("complete", "2 models measured"), self.log)
        self.assertEqual([n["note"] for n in self.session(folder)["rows_with_note"]],
                         ["the file (5.0 GB) is larger than this Mac's free memory (4.4 GB), partly read from disk"])
        self.assertEqual(len(list(folder.glob("*.jsonl.trial"))), 1)

    def test_memory_other_programs_hold(self):
        self.mac.state = {"available": GB}
        result, folder = self.go()
        self.assertEqual(result["state"], "partial")
        self.assertIn("1.0 GB of memory are free and this model needs", self.session(folder)["jobs"][0]["reason"])
        self.assertLess(self.mac.now - FakeMac().now, 3600)  # a quarter of an hour a model, not the whole night
        self.assertTrue(result["open"])
        for _ in range(2):  # two nights are enough, and a third call says the same
            result, _ = self.go()
            self.assertEqual((result["state"], result["open"], len(result["folders"])), ("failed", False, 2))
            self.assertIn("no number for Qwen3.5 0.8B (1.0 GB of memory are free", result["line"])
            self.assertIn("no number for LFM3-1.7B (1.0 GB of memory are free", result["line"])

    def test_a_model_without_memory_is_named_beside_the_others(self):
        self.size("LFM3-1.7B-Q8_0.gguf", 6)
        self.memory, self.mac.state = 32 * this_mac.GIB, {"available": 5 * GB}
        self.assertEqual(self.go()[0]["state"], "partial")
        result, _ = self.go()
        self.assertEqual((result["state"], result["open"], len(result["folders"])), ("partial", False, 2))
        self.assertIn("1 model measured, no number for LFM3-1.7B (5.0 GB of memory are free", result["line"])
        self.assertEqual(len(result["lost"]), 1)

    def test_a_hot_or_uneven_run_carries_a_note(self):
        (self.fake / "litert-lm").write_text("hot\nhot\n")
        (self.fake / "llama.cpp").write_text("hot\n")  # its second launch is fine
        result, folder = self.go()
        self.assertEqual(result["state"], "complete", self.log)
        note, = self.session(folder)["rows_with_note"]
        self.assertEqual((note["row"].split()[1], note["note"]), (
            "litert-lm", "measured twice, and the second time the Mac was already hot when a run began"))
        self.assertEqual(len(list(folder.glob("*.attempt1"))), 2)

    def test_a_program_that_used_the_gpu_and_ended(self):
        # a game that runs only while the second program does: neither reading around that launch has it
        def started():
            return len(self.calls()) if (self.fake / "calls").exists() else 0
        over = []
        self.mac.on_sleep = lambda: over.append(1) if started() == 2 else None
        self.mac.gpu = lambda: {"0x9": (5.0, "Game")} if started() == 2 and not over else {}
        with patch.object(this_mac, "GPU_LOOK", 0), patch.object(this_mac, "LOOK", 0.01):
            result, folder = self.go()
        first = self.session(folder)["jobs"][0]["launches"][0]
        self.assertEqual((result["state"], first["launches"], first["disturbed"]), ("complete", 2, 1), self.log)
        self.assertTrue(any("of the GPU (Game" in line for line in self.log), self.log)

    def test_records_that_say_low_power(self):
        (self.fake / "litert-lm").write_text("low power\n")
        result, folder = self.go()
        first = self.session(folder)["jobs"][0]["launches"][0]
        self.assertEqual((result["state"], first["launches"], first["disturbed"]), ("complete", 2, 1))
        self.assertIn("  set aside: Low Power Mode was on", self.log)

    def test_on_its_battery_the_night_ends(self):
        self.mac.state = {"mains": False}
        with patch.object(this_mac, "awake", contextlib.nullcontext), \
                patch.object(this_mac.subprocess, "Popen", side_effect=AssertionError("nothing may start")):
            result, folder = self.go()
        self.assertEqual((result["state"], result["open"], result["line"], folder),
                         ("partial", True, "this Mac runs on its battery", None))
        self.assertEqual(self.mac.waits, [])
        self.mac.state = {}
        self.during = [(None, None, None)] * 3 + [(None, None, lambda: self.mac.state.update(mains=False))]
        result, folder = self.go()
        self.assertEqual([j["state"] for j in self.session(folder)["jobs"]], ["complete", "left"])
        self.assertIn("this Mac runs on its battery", result["line"])
        self.assertLess(self.mac.now - FakeMac().now, 3600)

    def test_the_folder_names_no_person_and_no_program(self):
        os.environ["HOME"] = str(self.top)  # the program and the work folder lie in the home folder, as on a real Mac
        self.during = [(None, None, None), (3.0, 0.5, None)]
        _, folder = self.go()
        self.assertTrue(any("mds_stores 3.0" in line for line in self.log))  # the log tells the owner which one it was
        self.assertIn("yardstick: ~/yardstick", (folder / "runner.log").read_text())
        for file in folder.rglob("*"):
            if file.is_file():
                text = file.read_text()
                self.assertFalse("mds_stores" in text or "WindowServer" in text or str(Path.home()) in text, file.name)

    def test_the_list_is_cut_by_disk_and_by_time(self):
        self.size("LFM3-1.7B-Q8_0.gguf", 5)
        result, folder = self.go(disk_gb=6)  # the first model takes 4 GB, the second would take 7
        self.assertEqual((result["state"], result["line"]), ("complete", "1 model measured, 1 left out on this Mac"))
        reasons = [self.session(folder)["jobs"][1]["reason"]]
        self.assertIn("left out: 7 GB of files do not fit into what is left of the 6 GB of a week (disk_gb)", reasons[0])
        result, folder = self.go(run="0002", hours=0.05)
        self.assertEqual((result["state"], result["line"]), ("complete", "1 model measured, 1 left out on this Mac"))
        reasons.append(self.session(folder)["jobs"][1]["reason"])
        self.assertIn("do not fit into what is left of the 0.05 hours of a week (hours)", reasons[1])
        with patch.object(sys, "path", [*sys.path, str(HERE.parent / "history_page")]):
            import words    # the page knows these sentences and names the model at its top
        self.assertEqual([words.limit_of(reason) for reason in reasons], ["over the limit of 6 GB of files a week", "over the limit of 0.05 hours a week"])

    def test_a_finished_model_takes_its_share_before_a_skipped_one(self):
        self.cells.write_text(CELLS.split("\n", 1)[1] + f"mac mlx-swift {ANCHOR} short-chat runs=3\n")
        self.size("Qwen3.5-0.8B-Q8_0.gguf", 5)
        self.size("", 1)
        with patch.object(this_mac.Session, "too_long", side_effect=["", "next night"]):
            _, folder = self.go(disk_gb=6)
        self.assertEqual([j["state"] for j in self.session(folder)["jobs"]], ["skipped", "complete", "left"])
        self.mac.pass_time(86400)
        result, folder = self.go(disk_gb=8)
        self.assertEqual([j["name"] for j in self.session(folder)["jobs"]], ["Qwen3-0.6B"])
        self.assertEqual(result["state"], "complete")

    def test_a_finished_pin_keeps_its_launch_count(self):
        a, b = [this_mac.Item(dict(name=n, base=n)) for n in "ab"]
        for item, seconds in ((a, 80), (b, 100)):
            item.files = [dict(bytes=1, ref=item.base, runtime="litert-lm")]
            item.rows = [f"mac litert-lm org/{item.name} short-chat runs=4"]
            item.launch_seconds = seconds - this_mac.REST - this_mac.OVERHEAD
        limits = dict(hours=421 / 3600, disk_gb=1, beside_models=1)
        with patch.object(this_mac, "twin", lambda row, tag, lock: row + " beside=" + tag):
            self.assertEqual(this_mac.cut([a, b], limits, 1, "new", done={"b": b.rows[:]}), [])
        self.assertEqual([len(i.rows) for i in (a, b)], [2, 1])

    def test_a_later_night_rechecks_the_weekly_limits(self):
        self.size("LFM3-1.7B-Q8_0.gguf", 5)
        for run, small, large in (("0001", {"disk_gb": 6}, {"disk_gb": 12}),
                                  ("0002", {"hours": 0.05}, {"hours": 6})):
            with self.subTest(limit=small):
                first, folder = self.go(run=run, **small)
                self.assertEqual(first["line"], "1 model measured, 1 left out on this Mac")
                self.log.clear()
                self.mac.pass_time(86400)
                self.assertEqual(self.go(run=run, **small), (first, folder))
                self.assertFalse(any("left out" in line for line in self.log))
                self.mac.pass_time(86400)
                result, folder = self.go(run=run, **large)
                self.assertEqual(result["line"], "2 models measured")
                self.assertEqual(len(result["folders"]), 2)
                self.assertEqual([j["name"] for j in self.session(folder)["jobs"]], ["LFM3-1.7B"])

    def test_a_slow_mac_measures_less_from_its_second_week_on(self):
        line = {"state": "measured", "seconds": 303, "seconds_estimated": 100}
        jobs = [{"state": "complete", "launches": [line, {"state": "failed"}]},
                {"state": "left", "launches": [{**line, "seconds": 9}]}]
        self.assertEqual((this_mac.pace([]), this_mac.pace([(None, {"jobs": jobs})])), (1, 3))

    def test_downloads_and_waiting_do_not_make_a_mac_slow(self):
        """A week with three hours of download and four hours in which another program kept the Mac busy."""
        fetch = this_mac.fetch
        def slow(absent, say):
            self.mac.pass_time(3 * 3600)
            return fetch(absent, say)
        self.mac.state = {"idle": 5.0}
        def leave():
            if self.mac.now - FakeMac().now > 4 * 3600:
                self.mac.state = {}
        self.mac.on_sleep = leave
        with patch.object(this_mac, "fetch", slow):
            result, folder = self.go(end_by="23:00")
        self.assertEqual(result["state"], "complete", self.log)
        jobs = self.session(folder)["jobs"]
        self.assertGreater(jobs[0]["minutes"], 180)
        lines = [line for job in jobs for line in job["launches"] if line["state"] == "measured"]
        self.assertTrue(all(50 <= line["seconds"] < 90 and line["seconds_estimated"] > 30 for line in lines), lines)
        result, folder = self.go(run="0002", hours=0.1)
        self.assertEqual(result["line"], "2 models measured", self.log)

    def test_a_start_that_cannot_measure_reads_no_model_file(self):
        self.go()
        self.ctx.run = "0002"
        with patch.object(compare, "missing_models", side_effect=AssertionError("reads whole files")):
            self.mac.state = {"mains": False}
            planned = this_mac.plan(self.ctx, mac=self.mac)
            self.assertEqual((planned["state"], planned["open"], planned["line"]), ("partial", True, "this Mac runs on its battery"))
            self.mac = FakeMac("2026-12-23T09:30:00")
            with patch.dict(os.environ, {this_mac.SCHEDULED: "1"}):
                planned = this_mac.plan(self.ctx, mac=self.mac)
            self.assertEqual((planned["state"], planned["line"]), ("partial", "this Mac measures from 01:00 to 07:00 only"))
        self.assertEqual(len(this_mac.plan(self.ctx, mac=self.mac)["parts"]), 2)  # by hand it runs at any hour

    def test_replies_that_could_not_be_checked_are_no_result(self):
        with patch.object(this_mac.run_mac_matrix, "screen_campaign", side_effect=ValueError("no checker")):
            result, folder = self.go()
        self.assertEqual((result["state"], result["open"], self.session(folder)["admitted"]), ("failed", False, False))
        self.assertIn("no number for LFM3-1.7B (the replies could not be checked: no checker)", result["line"])

    def test_a_record_cut_off_while_it_was_written(self):
        (self.fake / "llama.cpp").write_text("torn\nok\ntorn\n")
        result, folder = self.go()
        self.assertEqual(result["line"], "2 models measured, 1 row without a number", self.log)
        launch = self.session(folder)["jobs"][0]["launches"][1]
        self.assertEqual((launch["state"], launch["reason"]), ("failed", this_mac.TORN))
        self.assertEqual(len(list(folder.glob("*.jsonl.cut*"))), 2)

    def test_too_little_disk(self):
        self.free = 4 * GB
        result, folder = self.go()
        self.assertEqual(result["state"], "partial")
        self.assertIn("4.0 GB free and 7.6 GB are needed", self.session(folder)["jobs"][0]["reason"])
        self.assertEqual(self.calls(), [])
        result, _ = self.go()  # two nights are enough
        self.assertEqual((result["state"], result["open"]), ("failed", False))
        self.assertIn("no number for LFM3-1.7B (the disk has 4.0 GB free", result["line"])

    def test_a_download_leaves_room_on_the_disk(self):
        item = SimpleNamespace(files=[])
        with patch.object(compare, "cache_need", return_value=(0, 0)):
            for disk, stays in ((100, 20), (500, 50), (2000, 100)):
                self.disk = disk * GB
                for free, words in ((stays + 9, f"{stays} GB that stay free"), (stays + 11, "")):
                    with self.subTest(disk=disk, free=free):
                        self.free = free * GB
                        self.assertIn(words, reason := this_mac.disk_short(item, [{"bytes": 10 * GB}]))
                        self.assertEqual(bool(reason), bool(words))
            self.free = 6 * GB  # nothing to download: the owner filled the disk, and the week goes on
            self.assertEqual(this_mac.disk_short(item, []), "")

    # ------------------------------------------------------------ a disk without room for the whole week
    def crowded(self, *absent, free=29):
        """The files of these models' entries are not here yet, and the disk has `free` GB before any of them. The last download, 8 GB beside
        the 20 that stay free, fits only alone. -> {ref: its paths}, and what was downloaded."""
        self.disk, content, sizes, downloads = 100 * GB, {}, {}, []
        for file in absent:
            ref, folder = model_list.ref_of(file), compare.snapshot(dict(file, model_id=file["repo"]))
            paths = [folder / name for name in model_list.shards(file)] if file["file"] else sorted(folder.iterdir())
            content[ref], sizes[ref] = {path: path.read_bytes() for path in paths}, file["bytes"]
            shutil.rmtree(folder)

        def fetch(file):
            downloads.append(file["ref"])
            for path, data in content[file["ref"]].items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

        def disk_usage(_):
            here = sum(size for ref, size in sizes.items() if all(map(os.path.lexists, content[ref])))
            return SimpleNamespace(free=free * GB - here, total=self.disk)

        for change in (patch.object(compare, "fetch_published", fetch), patch.object(this_mac.shutil, "disk_usage", disk_usage)):
            change.start()
            self.addCleanup(change.stop)
        return {ref: list(paths) for ref, paths in content.items()}, downloads

    def two_models(self, *rows):
        """A list of the anchor, these rows and the llama.cpp row of the second model, 8 GB. -> that file and the first model's."""
        lines = CELLS.splitlines()
        self.cells.write_text("\n".join(lines[n] for n in (0, *rows, 5)) + "\n")
        last = self.data["models"][1]["files"][1]
        last["bytes"] = 8 * GB
        return last, self.data["models"][0]["files"]

    def deleted(self):
        return [line.split()[1].rstrip(",") for line in self.log if line.startswith("Deleted ")]

    def test_a_disk_with_room_for_one_model_at_a_time(self):
        last, (first, *_) = self.two_models(1)
        anchor = self.data["models"][2]["files"][0]
        anchor["bytes"] = 0
        paths, downloads = self.crowded(anchor, first, last)
        _, folder = self.go()
        self.assertEqual([(job["state"], job.get("held")) for job in self.session(folder)["jobs"]], [("complete", None), ("left", True)])
        self.assertEqual(self.deleted(), [])        # the files stay unless the settings say otherwise
        shutil.rmtree(paths[model_list.ref_of(first)][0].parents[2])
        for run in ("0002", "0003"):
            self.log.clear()
            downloads.clear()
            result, _ = self.go(run=run, keep_files=False)
            self.assertEqual((result["state"], result["line"]), ("complete", "2 models measured"), self.log)
            self.assertEqual(downloads, [model_list.ref_of(first), model_list.ref_of(last)])
            self.assertEqual(self.deleted(), downloads)
            for ref in downloads:
                self.assertFalse(paths[ref][0].parents[2].exists())     # and no empty folder stays
            self.assertTrue(all(path.exists() for path in paths[ANCHOR]))
        self.assertEqual(set(this_mac.fetched()), {str(path) for path in paths[ANCHOR]})

    def test_a_file_that_the_week_did_not_download_stays(self):
        last, (first, second, mlx) = self.two_models(1, 2)
        paths, downloads = self.crowded(first, second, last, free=90)
        ref, other = map(model_list.ref_of, (first, second))
        (here,), (there,) = paths[ref], paths[other]
        original, blob = compare.fetch_published, self.top / "blob"
        blob.write_bytes(second["repo"].encode())
        there.parent.mkdir(parents=True)
        there.symlink_to(blob)      # as the Hub's own program leaves it

        def changed(file):
            original(file)
            if file["ref"] == ref:
                here.with_name("notes.txt").write_text("mine")
        with patch.object(compare, "fetch_published", changed):
            self.go(keep_files=False)
        self.assertEqual((downloads, self.deleted()), ([ref, model_list.ref_of(last)],) * 2)
        self.assertTrue(there.is_symlink() and blob.exists() and here.with_name("notes.txt").exists())
        self.assertFalse(here.exists())
        self.go(run="0002", keep_files=True)
        os.utime(here, ns=(1, 1))       # the owner has replaced it since
        self.log.clear()
        self.go(run="0003", keep_files=False)
        self.assertEqual(self.deleted(), [model_list.ref_of(last)])
        self.assertTrue(here.exists())

    def test_a_download_stays_while_something_opens_it_again(self):
        """A row that is tried once more after the last model, and a file that a later model has too."""
        last, (first, *_) = self.two_models(1)
        paths, downloads = self.crowded(first, last, free=90)
        ref, read_list, seen = model_list.ref_of(first), this_mac.read_list, []

        def shared(*args):
            anchor, items, catalog = read_list(*args)
            later = this_mac.Item({"name": "Later", "base": "later"})
            later.rows = [row.replace("short-chat", "native-benchmark-1024x256") for row in items[0].rows]
            later.files, later.anchor = items[0].files, items[0].anchor
            return anchor, [*items, later], catalog

        for run, crash, listed in (("0001", "crash\n", read_list), ("0002", "", shared)):
            with self.subTest(run):
                self.log.clear()
                downloads.clear()
                (self.fake / "litert-lm").write_text(crash)
                with patch.object(this_mac, "read_list", listed):
                    result, folder = self.go(run=run, keep_files=False)
                self.assertEqual({job["state"] for job in self.session(folder)["jobs"]}, {"complete"}, self.log)
                self.assertEqual((downloads, self.deleted()), ([ref, model_list.ref_of(last)], [model_list.ref_of(last), ref]))
                self.assertFalse(paths[ref][0].exists())

    def test_resume_after_the_last_save_before_deletion(self):
        last, _ = self.two_models()
        paths, downloads = self.crowded(last, free=90)
        with patch.object(this_mac, "delete_fetched") as asked:
            self.assertEqual(self.go(keep_files=False)[0]["state"], "complete")
        self.assertNotIsInstance(getattr(asked.call_args[0][2], "__self__", None), this_mac.Session)    # the last look is over all nights
        path, = paths[downloads[0]]
        self.assertTrue(path.exists())
        self.go(keep_files=False)
        self.assertFalse(path.exists())
        self.assertEqual(this_mac.fetched(), {})

    def test_the_next_night_finds_the_download_and_deletes_it(self):
        last, (first, *_) = self.two_models(1)
        paths, downloads = self.crowded(first, last)
        measured = this_mac.Session.start_runner

        def night_ends(session, row, env):
            if "LFM3" in row:
                raise quiet_mac.TimeUp("the hours of the settings are over")
            return measured(session, row, env)
        with patch.object(this_mac.Session, "start_runner", night_ends):
            _, folder = self.go(keep_files=False)
        self.assertEqual([job["state"] for job in self.session(folder)["jobs"]], ["complete", "left"], self.log)
        self.assertTrue(paths[model_list.ref_of(last)][0].exists())
        result, _ = self.go(keep_files=False)
        self.assertEqual((result["state"], downloads), ("complete", [model_list.ref_of(first), model_list.ref_of(last)]), self.log)
        self.assertEqual(self.deleted(), downloads)

    def test_a_download_that_breaks_off_is_known(self):
        """The first of two parts arrived: it is this program's, and the folder of a file that was here before is not."""
        file = dict(self.data["models"][1]["files"][1], ref="x", model_id="x", file="q8/x-00001-of-00002.gguf", shards=2)
        one, two = (compare.snapshot(file) / name for name in model_list.shards(file))

        def breaks(_):
            one.parent.mkdir(parents=True)
            one.write_bytes(b"1")
            raise ConnectionResetError("reset")
        with patch.object(compare, "fetch_published", breaks):
            self.assertTrue(this_mac.fetch([file], self.log.append))
        self.assertEqual(list(this_mac.fetched()), [str(one)])
        with patch.object(compare, "fetch_published", lambda _: two.write_bytes(b"2")):
            self.assertEqual(this_mac.fetch([file], self.log.append), "")
        this_mac.delete_fetched([file], [], self.log.append)
        self.assertEqual((one.parent.exists(), one.parents[1].is_dir(), this_mac.fetched()), (False, True, {}))

    def test_what_lay_in_the_folder_of_a_download_stays(self):
        folder = self.top / "hf/hub/models--x--y/snapshots" / ("a" * 40)
        folder.mkdir(parents=True)
        (folder / "config.json").write_text("{}")
        file = {"ref": "x/y", "model_id": "x/y", "repo": "x/y", "file": "", "runtime": "mlx-swift", "revision": "a" * 40, "bytes": GB}
        with patch.object(compare, "fetch_published", lambda _: (folder / "model.safetensors").write_bytes(b"1")):
            self.assertEqual(this_mac.fetch([file], self.log.append), "")
        beside = {**file, "ref": "x/y/z.gguf", "file": "z.gguf", "runtime": "llama.cpp", "shards": 1}      # in the same folder, for a later model
        with patch.object(compare, "fetch_published", lambda _: (folder / "z.gguf").write_bytes(b"2")):
            this_mac.fetch([beside], self.log.append)
        this_mac.delete_fetched([file], [beside], self.log.append)
        self.assertEqual({path.name for path in folder.iterdir()}, {"config.json", "z.gguf"})
        this_mac.delete_fetched([beside], [], self.log.append)
        self.assertEqual([path.name for path in folder.iterdir()], ["config.json"])

    def test_a_damaged_list_of_downloads_costs_no_file(self):
        last, (first, *_) = self.two_models(1)
        paths, _ = self.crowded(first, last, free=90)
        self.go()
        ref, ledger = model_list.ref_of(first), this_mac.WORK / this_mac.FETCHED
        for run, content in (("0002", ""), ("0003", "[]"), ("0004", '{"half')):
            with self.subTest(content):
                ledger.write_text(content)
                result, _ = self.go(run=run, keep_files=False)
                self.assertEqual((result["line"], self.deleted()), ("2 models measured", []), self.log)
        shutil.rmtree(paths[ref][0].parent)
        ledger.unlink()
        with patch.object(this_mac, "write_json", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertEqual(this_mac.fetch([dict(first, ref=ref, model_id=first["repo"])], self.log.append), "")
        self.assertEqual((paths[ref][0].exists(), this_mac.fetched()), (True, {}))

    def test_the_file_of_the_first_row_stays_when_a_model_has_it_too(self):
        last, _ = self.two_models()
        rows = self.cells.read_text().splitlines()
        rows.insert(1, f"mac mlx-swift {ANCHOR} native-benchmark-1024x256 runs=4 context-tokens=2048")
        self.cells.write_text("\n".join(rows) + "\n")
        paths, downloads = self.crowded(self.data["models"][2]["files"][0], last, free=90)
        for run in ("0001", "0002"):
            result, _ = self.go(run=run, keep_files=False)
            self.assertEqual(result["line"], "2 models measured", self.log)
        self.assertEqual((downloads, self.deleted()), ([ANCHOR] + [model_list.ref_of(last)] * 2, [model_list.ref_of(last)] * 2))

    def test_no_download_by_day_when_the_files_do_not_stay(self):
        self.go()
        self.ctx.settings["this-mac"] = {"keep_files": False}
        with self.assertRaisesRegex(SystemExit, "the night downloads each model itself"):
            this_mac.fetch_all(self.ctx)

    def test_a_missing_file_is_fetched_and_a_dead_network_is_a_reason(self):
        target = next((self.top / "hf/hub").glob("models--LiquidAI--LFM3-1.7B-GGUF/snapshots/*/*.gguf"))
        content = target.read_bytes()
        target.unlink()
        with patch.object(compare, "fetch_published", side_effect=ConnectionResetError("reset")):
            result, folder = self.go()
        self.assertEqual((result["state"], self.session(folder)["jobs"][1]["state"]), ("partial", "left"))
        with patch.object(compare, "fetch_published", lambda file: target.write_bytes(content)):
            self.assertEqual(this_mac.fetch_all(self.ctx), [])
            self.assertTrue(target.exists())
            result, _ = self.go()
        self.assertEqual(result["state"], "complete", self.log)

    def on_a_disk(self, *repos):
        """The Hub folders of these repositories on a disk of its own -> what takes that disk away, and what brings it back."""
        disk, away = self.top / "Volumes/Jo Example SSD", self.top / "taken away"
        disk.mkdir(parents=True)
        for repo in repos:
            folder = self.top / "hf/hub" / ("models--" + repo.replace("/", "--"))
            folder.rename(disk / folder.name)
            folder.symlink_to(disk / folder.name)
        for change in (patch.object(measured_files, "VOLUMES", str(self.top / "Volumes")),
                       patch.object(measured_files, "is_mounted", os.path.isdir),
                       patch.object(compare.os, "link", side_effect=OSError(errno.EXDEV, "another disk"))):
            change.start()
            self.addCleanup(change.stop)
        return lambda: disk.exists() and disk.rename(away), lambda: away.rename(disk)

    def when(self, line, take):
        """The disk goes at the moment the log gets this line."""
        class Log(list):
            def append(self, new):
                super().append(new)
                if new.startswith(line):
                    take()
        self.log = Log()

    def left_behind(self, ref="ggml-org/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q8_0.gguf"):
        """A night without the first model: it waits, without its disk's name in the results, and the other one is measured."""
        result, folder = self.go()
        left, measured = self.session(folder)["jobs"]
        self.assertEqual((left["state"], left["reason"], left["launches"], left.get("held", False)),
                         ("left", f"{ref} lies on a disk that is not connected", [], False), self.log)
        self.assertEqual((result["state"], measured["state"], len(measured["captures"])), ("partial", "complete", 2), self.log)
        self.assertIn("  not connected: the disk Jo Example SSD", self.log)
        self.assertNotIn("Jo Example", str(result) + (folder / "SESSION.json").read_text())

    def test_a_disk_taken_away_between_two_rows_of_a_model(self):
        self.during = [(None, None, None)] * 3 + [(None, None, self.on_a_disk("LiquidAI/LFM3-1.7B-GGUF")[0])]
        result, folder = self.go()
        self.assertEqual((result["state"], result["line"]), ("partial", "2 models measured, 1 row without a number"), self.log)
        before, after = self.session(folder)["jobs"][1]["launches"]
        self.assertEqual((before["state"], after["state"], after["reason"]), (
            "measured", "failed", "LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-Q8_0.gguf lies on a disk that is not connected"))

    def test_a_disk_taken_away_before_the_trial_of_a_large_file(self):
        self.size("LFM3-1.7B-Q8_0.gguf", 5)
        self.memory = 8 * this_mac.GIB
        self.mac.state = {"available": 4.4 * GB}
        self.during = [(None, None, None)] * 3 + [(None, None, self.on_a_disk("LiquidAI/LFM3-1.7B-GGUF")[0])]
        _, folder = self.go()
        line = self.session(folder)["jobs"][1]["launches"][1]
        self.assertEqual((line["state"], line["reason"]), ("left out", "the file (5.0 GB) is larger than this Mac's free memory (4.4 GB), partly read from disk, and its trial "
                                                           "run failed: LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-Q8_0.gguf lies on a disk that is not connected"), self.log)

    def test_a_disk_taken_away_after_the_plan(self):
        """Also on a Mac whose own disk has little room: the model is not given up after two nights, and comes when its disk is back."""
        self.free = 40 * GB
        take, bring_back = self.on_a_disk("ggml-org/Qwen3.5-0.8B-GGUF")
        self.when("Qwen3.5 0.8B: ", take)
        self.left_behind()
        part, = this_mac.plan(SimpleNamespace(**{**vars(self.ctx), "dry_run": True}), mac=self.mac)["parts"]
        self.assertIn("on a disk that is not connected", part["note"])
        self.assertIn("on a disk that is not connected", this_mac.fetch_all(self.ctx)[0])
        for night in (24, 25):
            self.mac = FakeMac(f"2026-12-{night}T01:00:10")
            self.assertEqual(self.go()[0]["state"], "partial", self.log)
        bring_back()
        self.log, self.mac = [], FakeMac("2026-12-26T01:00:10")
        self.assertEqual(self.go()[0]["state"], "complete", self.log)

    def test_a_disk_taken_away_while_its_files_are_read(self):
        (take, _), stage = self.on_a_disk("ggml-org/Qwen3.5-0.8B-GGUF"), compare.stage_models

        def staged(root, files):
            take()
            stage(root, files)
        with patch.object(compare, "stage_models", staged):
            self.left_behind()

    def test_a_disk_with_all_files_of_a_model_taken_away_during_its_first_launch(self):
        self.when("litert-lm litert-community/Qwen3.5", self.on_a_disk("ggml-org/Qwen3.5-0.8B-GGUF", "litert-community/Qwen3.5-0.8B")[0])
        self.left_behind("litert-community/Qwen3.5-0.8B/Qwen3.5-0.8B_dynamic_wi8_afp32.litertlm")

    def test_only_the_anchor_on_a_disk_that_is_away(self):
        self.on_a_disk(ANCHOR)[0]()
        result, folder = self.go()
        self.assertEqual((result["line"], self.session(folder)["mac"]["anchor"]), ("2 models measured", "none"), self.log)
        self.assertEqual(this_mac.fetch_all(self.ctx), [])

    def test_no_program_and_no_network(self):
        with patch.dict(os.environ), patch.object(this_mac.bench_setup, "setup_mac",
                                                  side_effect=this_mac.bench_setup.Stop("no network")):
            del os.environ["YS_BIN"]
            result, folder = self.go()
            self.assertNotIn("YS_BIN", os.environ)
        self.assertEqual((result["state"], result["line"], folder), ("partial", "no network", None))

    def test_a_build_of_this_checkout_is_never_taken(self):
        """The released program is, and the environment is as before afterwards."""
        released = self.top / "released"
        released.mkdir()
        for name in ("yardstick", "engine-pins.json"):
            shutil.copy(self.top / name, released / name)
        (released / "engine-pins.json").write_text(json.dumps({"litert-lm": {"version": "v9-released"}}))
        with patch.dict(os.environ), patch.object(this_mac.bench_setup, "setup_mac") as setup, \
                patch.object(this_mac.mac_program, "unpacked", return_value=released):
            del os.environ["YS_BIN"]
            result, folder = self.go()
            self.assertNotIn("YS_BIN", os.environ)
        setup.assert_called_once()
        self.assertEqual((result["state"], self.session(folder)["engines"]), ("complete", {"litert-lm": ["v9-released"]}))

    # ------------------------------------------------------------ waiting
    def test_it_waits_until_the_mac_is_quiet(self):
        self.mac.state = {"idle": 5.0}
        def leave():
            if len(self.mac.waits) == 10:
                self.mac.state = {}
        self.mac.on_sleep = leave
        result, _ = self.go()
        self.assertEqual(result["state"], "complete")
        self.assertEqual(sum("somebody uses the keyboard" in line for line in self.log), 1)  # said once, not every look

    def test_a_load_that_stays(self):
        """A service that does not go away: five minutes, then every row beside it, marked, and one line at the end."""
        self.mac.cpu = 1.5
        result, folder = self.go()
        self.assertEqual((result["state"], len(self.calls())), ("complete", 5), self.log)
        self.assertEqual(self.notices, ["Other programs use 1.5 processor cores (mds_stores 1.5), since 01:00. That load is steady, so the run goes on "
                                     "beside it, and every number says so."])
        self.assertEqual([line for line in self.log if "since 01:00" in line], self.notices, "once, not at every launch")
        session = self.session(folder)
        self.assertEqual([r["note"] for r in session["rows_with_note"]], ["other programs used 1.5 processor cores beside it"] * 4)
        self.assertEqual(result["line"], "2 models measured, 4 rows measured beside other programs, up to 1.5 processor cores, and marked")
        self.assertLess(self.mac.now - FakeMac().now, 1200)
        captures = [json.loads(line) for file in folder.glob("*.jsonl") for line in file.read_text().splitlines()]
        self.assertEqual({r["conditions"]["busyCoresBeforeLaunch"] for r in captures}, {1.5})

    def test_a_load_on_top_of_the_one_that_stays(self):
        self.mac.cpu = 1.5
        self.during = [(None, None, None), (2.4, None, None), (2.6, None, None)]      # its own line is one core on this Mac, so 2.5 here
        result, folder = self.go()
        self.assertEqual(result["state"], "complete", self.log)
        log = json.loads((folder / "quiet_log.json").read_text())
        self.assertEqual([bool(e["disturbed"]) for e in log[:4]], [False, False, True, False])

    def test_a_part_of_the_load_that_goes_takes_the_lines_with_it(self):
        self.mac.cpu = 1.9
        def less():
            self.mac.cpu = 0.9
        self.during = [(None, None, less), (2.4, None, None)]      # 2.4 would do beside 1.9, and not beside 0.9
        result, folder = self.go()
        self.assertEqual(result["state"], "complete", self.log)
        log = json.loads((folder / "quiet_log.json").read_text())
        self.assertEqual([bool(e["disturbed"]) for e in log[:3]], [False, True, False])
        self.assertEqual({r["note"] for r in self.session(folder)["rows_with_note"]}, {"other programs used 0.9 processor cores beside it"})

    def test_a_steady_load_that_is_too_much(self):
        """More than a quarter of the eight cores."""
        self.mac.cpu = 2.1
        result, folder = self.go(end_by="02:00")
        self.assertEqual((result["state"], self.calls()), ("partial", []))
        self.assertEqual(self.notices, ["Other programs use 2.1 processor cores (mds_stores 2.1), since 01:00. That is too much to measure beside, so the run "
                                     "waits until they are done, until 02:00 at the latest."])

    def test_no_later_launch_beside_too_much(self):
        """1.9 cores are steady, and half a core more would do for the next launch, were it not for the quarter: 2.0 here."""
        self.mac.cpu = 1.9
        def more():
            self.mac.cpu = 2.2
        self.during = [(None, None, more)]
        result, folder = self.go(end_by="03:00")
        self.assertEqual((result["state"], len(self.calls())), ("partial", 1))

    def test_no_program_of_the_owner_is_named_in_the_results(self):
        """In what the Mac runner writes, too: `ps` names a program here that no Mac has."""
        tools = self.top / "tools"
        tools.mkdir()
        (tools / "ps").write_text(f"""#!/bin/sh
case "$*" in *pcpu=,pid=*) echo "150.0 7 1 /Applications/Secret Editor";; *) exec {shutil.which("ps")} "$@";; esac
""")
        (tools / "ps").chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}):
            _, folder = self.go()
        texts = [file.read_text(errors="replace") for file in folder.rglob("*") if file.is_file()]
        self.assertTrue(any("another app:150%" in text for text in texts))
        self.assertFalse(any("Secret Editor" in text for text in texts))
        self.assertIn("Secret Editor", (folder.parent.parent / "log/other-programs.local.txt").read_text(), "the owner can still look it up")

    def test_a_log_that_others_read_names_no_program_of_the_owner(self):
        used = [("Secret Editor", 1.5), ("mds_stores", 0.5), (this_mac.quiet_mac.REST, 0.4)]
        for where, want in (({"CI": "true"}, "another app 1.5"), ({"CI": ""}, "Secret Editor 1.5")):
            with patch.dict(os.environ, where):
                self.assertEqual(this_mac.quiet_mac.names(used, ""), f" ({want}, mds_stores 0.5, {this_mac.quiet_mac.REST} 0.4)")

    def test_no_rest_beyond_the_hours(self):
        """Eight minutes of rest and the end of the hours in between: it ends there and does not sleep first."""
        (self.fake / "litert-lm").write_text("spread\n")
        result, folder = self.go(end_by="01:04")
        self.assertIn("the hours of the settings are over", result["line"])
        self.assertNotIn(this_mac.GATE_REST, self.mac.waits)

    def test_a_load_that_comes_and_goes_is_told_after_five_minutes(self):
        self.mac.cpu = 1.5
        self.mac.on_sleep = lambda: setattr(self.mac, "cpu", 4.0 if len(self.mac.waits) // 10 % 2 else 1.5)
        result, folder = self.go(end_by="03:00")
        self.assertEqual((result["state"], self.calls()), ("partial", []))
        self.assertEqual(len(self.notices), 1)
        self.assertRegex(self.notices[0], r"^Other programs use \d\.\d processor cores \(mds_stores \d\.\d\), since 01:00\. "
                                       r"The run waits until they are done, until 03:00 at the latest\.$")
        self.assertIn(self.notices[0], self.log)
        self.assertLess(len(self.log), 10)

    def test_a_strict_mac_that_never_gets_quiet(self):
        self.mac.cpu = 1.5
        result, folder = self.go(quiet={"strict": 1})
        self.assertEqual((result["state"], self.calls()), ("partial", []))
        self.assertIn("the hours of the settings are over; other programs use 1.5 processor cores, since 01:00", result["line"])
        self.assertTrue(any("other programs use 1.5 processor cores (mds_stores 1.5)" in line for line in self.log))
        self.assertIn("The run waits until they are done, until 07:00 at the latest.", self.notices[0])
        self.assertLess(len(self.log), 10)
        self.assertFalse(self.session(folder)["admitted"])

    def test_a_scheduled_start_keeps_to_the_hours(self):
        self.mac = FakeMac("2026-12-23T09:30:00")  # the Mac slept through the night and woke in the morning
        with patch.dict(os.environ, {this_mac.SCHEDULED: "1"}):
            result, folder = self.go()
        self.assertEqual((result["state"], folder, self.calls()), ("partial", None, []))
        self.assertEqual(self.go()[0]["state"], "complete")  # by hand it runs at any hour

    def test_two_at_a_time(self):
        with this_mac.alone():
            self.assertEqual((self.top / "work/running").read_text(), f"{os.getpid()}\n")
            self.assertEqual(self.go()[0], {"state": "partial", "folders": [], "open": True,
                                            "line": "another weekly run is going on on this Mac"})
        with patch.object(compare, "timing_window", side_effect=ValueError("the Mac is measured by another")):
            self.assertEqual(self.go()[0]["line"], "the Mac is measured by another")

    def test_a_stop_of_the_weekly_command_goes_through(self):
        """It has a handler of its own: a stopped night is no failed week."""
        class Cut(BaseException):
            pass
        def cut(*_):
            raise Cut
        before = signal.signal(signal.SIGTERM, cut)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        self.during = [(None, None, None), (None, None, lambda: os.kill(os.getpid(), signal.SIGTERM))]
        with self.assertRaises(Cut):
            self.go()
        folder, = (self.top / "results/raw").iterdir()
        self.assertEqual((self.session(folder)["state"], self.session(folder)["ended"] is None), ("partial", False))

    # ------------------------------------------------------------ settings, list, plan
    def test_settings(self):
        for settings, message in (({"stat": "01:00"}, "has no setting stat"), ({"start": "1"}, "a time like 01:00"),
                                  ({"memory_share": 60}, "a number like 0.6"),
                                  ({"disk_gb": 0}, "a number above 0"),
                                  ({"keep_files": 0}, "keep_files is true or false"),
                                  ({"quiet": {"cpu": 1}}, "have no cpu"), ({"quiet": {"drop_cpu_cores": -1}}, "from 0")):
            with self.subTest(settings), self.assertRaisesRegex(ValueError, message):
                self.go(**settings)

    def test_a_model_of_a_newer_list(self):
        self.cells.write_text("mac litert-lm nobody/none short-chat\n" + "\n".join(CELLS.splitlines()[:2]) + "\n")
        result, folder = self.go()
        self.assertEqual((result["state"], result["line"]), ("complete", "1 model measured, 1 left out on this Mac"))
        self.assertIn("this checkout does not know the file", self.session(folder)["rows_without_number"][0]["reason"])

    def test_the_download_counts_a_separate_anchor_once(self):
        ctx = SimpleNamespace(older={}, less=[], own_list=True, settings={"lists": {"this-mac": str(self.cells)}},
                              run="0001", results=self.top / "results", log=self.log.append, dry_run=True)
        weights = next((self.top / "hf/hub").glob("models--mlx-community--Qwen3-0.6B-4bit/snapshots/*/model.safetensors"))
        weights.rename(self.top / "away")
        def downloads():
            return [part["download_gb"] for part in this_mac.plan(ctx)["parts"]]
        self.assertEqual(downloads(), [2.0, 0.0])
        self.cells.write_text(CELLS + CELLS.splitlines()[0].replace(" anchor=1", "") + "\n")
        self.assertEqual(downloads(), [2.0, 0.0, 0.0])
        self.assertFalse(self.calls())

    def test_the_plan_adds_up_the_downloads(self):
        ctx = SimpleNamespace(older={}, less=[], own_list=True, settings={"lists": {"this-mac": str(self.cells)}},
                              run="0001", results=self.top / "results", log=self.log.append, dry_run=True)
        self.free = 160 * GB
        with patch.object(compare, "missing_models", side_effect=lambda files, _: [dict(files[0], bytes=45 * GB)]), \
                patch.object(compare, "cache_need", return_value=(self.top, 15 * GB)):
            planned = this_mac.plan(ctx, mac=self.mac)
        first, second = planned["parts"]
        self.assertEqual(first["note"], "")
        self.assertIn("205.0 GB are needed", second["note"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            this_mac.show(planned)
        self.assertIn("Free disk for all models: 205.0 GB", out.getvalue())
        self.assertFalse(self.calls())

    def test_the_plan_starts_nothing(self):
        self.size("LFM3-1.7B-Q8_0.gguf", 12)
        self.size("LFM3-1.7B_int8_ekv2048.litertlm", 12)
        self.go(run="0")  # gives self.ctx
        calls = len(self.calls())
        self.ctx.run = "0001"
        planned = this_mac.plan(self.ctx, mac=self.mac)
        self.assertEqual([(p["name"], len(p["rows"]), p["download_gb"]) for p in planned["parts"]],
                         [("Qwen3.5 0.8B", 2, 0.0)])
        self.assertEqual(len(planned["skips"]), 3)
        self.assertEqual(len(self.calls()), calls)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            this_mac.show(planned)
        self.assertIn("Qwen3.5 0.8B: 2 launches", out.getvalue())

    def test_hours(self):
        def end(now, start="01:00", end_by="07:00", scheduled=True):
            at = datetime.datetime.fromisoformat(f"2026-12-23T{now}").timestamp()
            until = this_mac.end_time({"start": start, "end_by": end_by}, at, scheduled)
            return until and datetime.datetime.fromtimestamp(until).strftime("%d %H:%M")
        self.assertEqual(end("01:00:03"), "23 07:00")
        self.assertIsNone(end("07:00:00"))
        self.assertIsNone(end("00:59:00"))
        self.assertEqual(end("23:30", "23:00", "06:00"), "24 06:00")
        self.assertEqual(end("02:00", "23:00", "06:00"), "23 06:00")
        self.assertIsNone(end("12:00", "23:00", "06:00"))
        self.assertEqual(end("12:00", scheduled=False), "23 18:00")


class CommandTest(WeekTest):
    """The whole command, ./bench cloud-week, with this Mac as its only device."""

    def setUp(self):
        super().setUp()
        import week
        self.week, self.said = week, io.StringIO()
        self.file = self.top / "cloud-week.json"
        (self.top / "tell.sh").write_text(f'cat "$1" >> "{self.top}/told"\n')
        self.tell = f"sh {self.top}/tell.sh"
        self.write()
        for change in (patch.object(this_mac.quiet_mac, "Mac", lambda: self.mac),
                       patch.object(week.release, "read_index", lambda: {"latest": {}, "releases": []})):
            change.start()
            self.addCleanup(change.stop)
        for name in (signal.SIGTERM, signal.SIGHUP):    # the command sets both for its process
            self.addCleanup(signal.signal, name, signal.getsignal(name))

    def write(self, **more):
        self.file.write_text(json.dumps({"devices": ["this-mac"], "results": "results",
                                         "lists": {"this-mac": str(self.cells)}, **more}))

    def a_week_later(self, weeks=1):
        clock = time.time
        with patch.object(time, "time", lambda: clock() + 8 * weeks * 24 * 3600):
            return self.command()

    def command(self, *arguments):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = self.week.main(["--settings", str(self.file), *arguments])
        self.printed = said.getvalue()
        return code, said.getvalue().splitlines()[-1] if said.getvalue() else ""

    def told(self):
        path = self.top / "told"
        return path.read_text().splitlines() if path.exists() else []

    def second_program(self, tag="v0.22.0", program=PROGRAM):
        folder = self.top / "second"
        folder.mkdir(exist_ok=True)
        (folder / "yardstick").write_text(program)
        (folder / "yardstick").chmod(0o755)
        (folder / "engine-pins.json").write_text(json.dumps({"litert-lm": {"version": tag}}))
        (folder / "BUNDLE.sha256").write_text("".join(
            f"{compare.answer_check.sha256(folder / name)}  {name}\n" for name in ("yardstick", "engine-pins.json")))
        return [str(folder), "second"]

    def one_pair(self, seconds=3600):
        import mac_look
        _, items, catalog = this_mac.read_list(self.cells)
        ctx = SimpleNamespace(older={}, less=[], run="look", settings={"name": "week", "this-mac": {}},
                              results=self.top / "results", log=self.log.append)
        return mac_look.sit(ctx, self.mac, self.mac.clock() + seconds, mac_look.pairs(items, "litert-lm", 1, 1, "v0.22.0")[-1:],
                            catalog, self.cells, {"runtime": "litert-lm", "tag": "v0.22.0"}, self.second_program())

    def test_a_disturbance_in_the_third_launch_repeats_the_whole_pair(self):
        import mac_look
        original = mac_look.PairSession.reading

        def reading(session, event, gpu):
            if event == b"E":
                self.mac.pass_time(10, cpu=3 if len(session.log) == 2 else 0)
            original(session, event, gpu)

        with patch.object(mac_look.PairSession, "reading", reading):
            folder = self.one_pair()
        self.assertEqual(len(self.calls()), 8, (folder / "runner.log").read_text())
        self.assertEqual(len(self.mac.waits), 8)
        self.assertTrue(json.loads((folder / "quiet_log.json").read_text())[2]["disturbed"])
        pair, = json.loads((folder / "beside_pairs.json").read_text())["pairs"]
        self.assertTrue(pair["counts"])
        self.assertEqual(len(list(folder.glob("*.jsonl.disturbed"))), 2)
        self.assertIn("beside=v0.22.0", (folder / "list.cells").read_text())
        self.assertTrue(self.session(folder)["admitted"])
        self.assertEqual(self.session(folder)["look"]["tag"], "v0.22.0")
        for path in folder.rglob("*.jsonl"):
            self.assertEqual(json.loads(path.read_text().splitlines()[0])["conditions"]["macLook"], "v0.22.0")

    def test_the_hours_end_in_the_middle_of_a_pair(self):
        folder = self.one_pair(seconds=70)
        self.assertEqual(len(self.calls()), 2)
        self.assertFalse(json.loads((folder / "beside_pairs.json").read_text())["pairs"])
        self.assertFalse(list(folder.rglob("*.jsonl")))
        self.assertIn("hours", self.session(folder)["jobs"][0]["reason"])

    def test_only_moves_and_gaps_need_a_second_night(self):
        import first_look
        import mac_changes
        row = CELLS.splitlines()[1]

        def example(n, speed):
            key = row.replace("Qwen3.5", f"example{n}")
            both = first_look.both({"old": [100] * 4, "new": [speed] * 4 if speed else []})
            return key, {"name": f"example{n}", "device": "Mac", "start": "2026-01-01T01:00:00Z",
                         "speeds": {"decode": both} if speed else {}, "reason": "" if speed else "cut"}

        now = dict(example(n, speed) for n, speed in enumerate([200, 50, 103, None, 104]))
        text, again = mac_changes.report("litert-lm", "v0.22.0", 1, now, {}, self.top)
        self.assertIn("1 faster, 1 slower, 1 unchanged, 2 no answer", text)
        self.assertIn("100 to 200 tok/s (+100.0 %)", text)
        self.assertIn("100 to 50 tok/s (-50.0 %)", text)
        self.assertIn("second night", text)
        self.assertEqual(again, [key for key in now if "example2" not in key])
        self.assertIn("cut", (self.top / "look.tsv").read_text())
        later = {k: dict(now[k], start="2026-01-02T01:00:00Z") for k in again}
        text, last = mac_changes.report("litert-lm", "v0.22.0", 2, later, now, self.top)
        self.assertIn("2 faster, 1 slower, 0 unchanged, 1 no answer", text)
        self.assertFalse(last)
        self.assertEqual(mac_changes.report("litert-lm", "v0.22.0", 1, dict([example(0, 100)]), {}, self.top)[1], [])

    def publish(self, tag="v0.22.0", program=PROGRAM):
        """A new archive only the public index knows, after a week with numbers."""
        import mac_look
        import test_mac_beside
        old = mac_look.mac_program.checkout_versions()
        (self.top / "engine-pins.json").write_text(json.dumps({k: {"version": v} for k, v in old.items()}))
        self.write(tell=self.tell, dollars_per_release=0)
        self.index = test_mac_beside.published(("second", ["second"], tag, old["llama.cpp"], tag))
        self.results = self.top / "results"
        week = self.results / "state/0001"
        week.mkdir(parents=True, exist_ok=True)
        this_mac.write_json(week / "claim.json", {"kind": "week", "epoch": self.mac.now - 86400, "devices": ["this-mac"],
                                                 "started": self.week.session.iso(self.mac.now - 86400), "releases": {}})
        this_mac.write_json(week / "end.json", {"numbers": True})
        for change in (patch.object(self.week.release, "read_index", lambda: self.index),
                       patch.object(self.week.Folder, "now", lambda store: self.mac.now),
                       patch.object(mac_look.mac_program, "beside_root", return_value=self.top)):
            change.start()
            self.addCleanup(change.stop)
        self.second_program(tag, program)

    def test_a_look_by_day_and_by_night(self):
        self.mac.now = datetime.datetime(2026, 12, 23, 1, 0, 10, tzinfo=datetime.timezone.utc).timestamp()     # the second night: another UTC day
        self.publish(program=PROGRAM.replace("speeds[i]", "speeds[i] + (4 if 'LFM3' in model else 0)"))
        self.assertEqual(self.command("--dry-run")[0], 0, self.printed)
        for word in ("v0.22.0", "6 launches", "minutes", "to download", "short-chat"):
            self.assertIn(word, self.printed)
        self.assertNotIn("llama.cpp", self.printed)
        self.assertFalse((self.results / "state/mac-week").exists())
        source = self.top / "second"
        source.rename(self.top / "program")
        packed = shutil.make_archive(str(self.top / "archive"), "gztar", self.top, "program")
        with patch.object(compare, "missing_models", wraps=compare.missing_models) as checked, \
                patch.object(this_mac.bench_setup, "fetch", return_value=Path(packed)) as fetched:
            self.assertEqual(self.command("--fetch")[0], 0, self.printed)
            self.assertEqual(fetched.call_args.args[1], "second.tar.gz")
            self.assertTrue((source / ".cloud-look").is_file())
            self.assertEqual([f["runtime"] for call in checked.call_args_list for f in call.args[0]], ["litert-lm"] * 2)
        self.assertFalse(self.calls())
        self.assertEqual(self.command()[0], 0, self.printed)
        folder, = (self.results / "raw").iterdir()
        self.assertTrue(folder.name.endswith("-this-mac-mac-look"))
        self.assertIn("1 unchanged, 1 no answer", self.told()[0])
        self.assertIn("104", self.told()[1])
        self.assertIn("check 1 configuration at", self.told()[2])
        self.assertEqual(len(self.calls()), 10)
        self.assertIn("v0.22.0", (self.results / "page/index.html").read_text())
        self.assertTrue((folder / "changes.json").exists())
        self.mac.pass_time(13 * 3600)
        self.assertIn("nothing due", self.command()[1])
        self.mac.pass_time(11 * 3600)
        self.assertEqual(self.command()[0], 0, self.printed)
        self.assertEqual(len(self.calls()), 16)
        self.assertIn("night 2: 1 faster", self.told()[-2])
        self.assertIn("nothing due", self.command()[1])
        self.assertEqual(self.command("--release", "litert-lm=v0.22.0", "--dry-run")[0], 0)
        self.assertIn("short-chat", self.printed)

    def test_no_look_during_a_week_or_in_its_last_day_and_a_half(self):
        self.publish()
        self.mac.pass_time(96 * 3600)
        self.assertIn("nothing due", self.command()[1])
        self.assertNotIn("v0.22.0", self.printed)
        self.mac.pass_time(36 * 3600)
        self.mac.state = {"mains": False}
        self.assertIn("open: 6 rows, the next call goes on", self.command()[1])
        self.assertEqual(json.loads((self.results / "state/0002/claim.json").read_text())["releases"], {})
        self.assertIn("open: 6 rows, the next call goes on", self.command()[1])
        self.assertFalse(self.calls())

    def test_another_measurement_leaves_the_look_for_later(self):
        self.publish()
        with patch.object(compare, "timing_window", side_effect=ValueError("another measurement")):
            for _ in range(3):
                code, line = self.command()
                self.assertEqual(code, 0)
                self.assertIn("another measurement", line)
        self.assertFalse(self.told() or self.calls())
        self.assertEqual(self.command("--dry-run")[0], 0)
        self.assertIn("v0.22.0", self.printed)

    def test_the_week_in_a_bucket_leaves_its_date_for_the_mac(self):
        import settings
        self.publish()
        self.write(devices=["m1q-36", "this-mac"])
        s = settings.load(self.file, dry_run=True)
        runs = self.week.known_runs(self.week.Folder(s["results"]), s)
        self.week.remember_week(s, runs)
        log = self.week.Log(s)
        with patch.object(self.week, "known_runs", side_effect=AssertionError("asked about the phones")):
            with contextlib.redirect_stdout(self.said):
                self.assertEqual(self.week.mac_look(s, log, self.index, dry_run=True), (0, "dry run"))
            self.assertIn("v0.22.0", self.said.getvalue())
            self.assertEqual(self.week.mac_look(s, log, self.index, fetch=True), (0, "everything is here"))
            runs["0001"]["end"] = None
            self.week.remember_week(s, runs)
            self.assertIsNone(self.week.mac_look(s, log, self.index, dry_run=True))
        self.assertFalse(self.calls())

    def test_the_same_download_failure_twice_waits_for_a_person(self):
        for cause in ("archive cannot be fetched", "wrong checksum", "disk full"):
            with self.subTest(cause):
                self.publish()
                with patch.object(this_mac.bench_setup, "place_program", side_effect=this_mac.bench_setup.Stop(cause)) as got:
                    for command in (["--release", "litert-lm=v0.22.0"], []):
                        self.assertEqual(self.command(*command)[0], 4)
                        self.assertIn(cause, self.told()[-1])
                    self.assertIn("nothing due", self.command()[1])
                    self.assertEqual(got.call_count, 2)
        self.assertFalse(self.calls())

    def test_no_pair_fits_either_night(self):
        self.publish()
        self.write(tell=self.tell, **{"this-mac": {"hours": 0.001}})
        for words in ("a second night will try again", "the look ends here"):
            self.assertEqual(self.command()[0], 4)
            self.assertIn(words, self.told()[-1])
            self.mac.pass_time(86400)
        self.assertIn("nothing due", self.command()[1])
        self.assertFalse(self.calls())

    def test_an_incompatible_program_gets_only_two_nights(self):
        for change, why in ((PROGRAM.replace("harness=r4", "harness=other"), "measurement code"),
                            (PROGRAM.replace('if sys.argv[1] == "list":', 'if sys.argv[1] == "list": sys.exit()\nif False:'),
                             "does not list")):
            with self.subTest(why):
                self.publish(program=change)
                self.cells.write_text(CELLS.splitlines()[1] + "\n")
                for command in (["--release", "litert-lm=v0.22.0"], []):
                    self.assertEqual(self.command(*command)[0], 4, self.printed)
                    self.assertIn(why, self.told()[-1])
                    self.mac.pass_time(86400)
                self.assertIn("ends here", self.told()[-1])
                self.assertIn("nothing due", self.command()[1])

    def test_a_newer_release_ends_an_older_look_and_removes_only_its_download(self):
        import mac_look
        self.publish()
        folder = self.top / "second"
        (folder / ".cloud-look").touch()
        past = {"v0.22.0": {"folder": "second", "night": 2}}
        said, = mac_look.retire(past, {}, {"litert-lm": "v9.1.0"})
        self.assertIn("v9.1.0", said)
        self.assertFalse(folder.exists())
        self.assertTrue(past["v0.22.0"]["finished"])
        self.second_program()
        mac_look.retire(past, {"litert-lm": "v0.22.0"}, {})
        self.assertTrue(folder.exists())
        (folder / ".cloud-look").touch()
        mac_look.retire(past, {"litert-lm": "v0.22.0"}, {})
        self.assertFalse(folder.exists())

    def test_a_cut_look_keeps_only_the_finished_pair(self):
        import mac_look
        self.publish()
        original = mac_look.PairSession.reading

        def stop(session, event, gpu):
            original(session, event, gpu)
            if event == b"E" and len(session.log) == 7:
                raise self.week.Cut()

        with patch.object(mac_look.PairSession, "reading", stop):
            self.assertEqual(self.command()[0], 1)
        folder, = (self.results / "raw").iterdir()
        self.assertEqual([job["state"] for job in self.session(folder)["jobs"]], ["complete", "left"])
        self.assertEqual(len(list(folder.glob("*.jsonl.cut"))), 1)
        self.assertEqual(self.command()[0], 0, self.printed)
        self.assertEqual(len(self.calls()), 11)
        self.assertIn("2 unchanged", self.told()[0])
        self.assertIn("nothing due", self.command()[1])
        self.assertEqual(self.command("--release", "litert-lm=v0.22.0")[0], 0)
        self.assertEqual(len(self.calls()), 21)

    def test_a_week_without_a_release_has_the_same_plan_and_list(self):
        self.assertEqual(self.command("--dry-run")[0], 0)
        before = self.printed
        self.write(first_look=False)
        self.assertEqual(self.command("--dry-run")[0], 0)
        self.assertEqual(self.printed.encode(), before.encode())
        self.write(new_releases=False)
        with patch.object(self.week.release, "read_index", side_effect=AssertionError("asked about releases")):
            self.assertEqual(self.command()[0], 0)
        folder, = (self.top / "results/raw").iterdir()
        self.assertNotIn("look", self.session(folder))
        self.assertEqual((folder / "list.cells").read_bytes(), CELLS.partition("\n")[2].encode())

    def test_the_mac_does_not_change_the_phone_plans_or_requests(self):
        import test_week
        test_week.DryPlans.setUp(self)

        def plan(devices):
            _, _, jobs = test_week.DryPlans.plan(self, "litert-lm", devices=devices, lists={"this-mac": str(self.cells)})
            self.assertTrue(jobs and all(job["request"] for job in jobs))
            return json.dumps(jobs).encode()

        with patch.object(self.week.release, "read_index", self.week.release.own_index):
            self.assertEqual(plan(["m1q-36"]), plan(["m1q-36", "this-mac"]))

    def test_only_the_mac_looks_by_default(self):
        import settings
        for devices in (["this-mac"], ["m1q-36", "this-mac"]):
            for given, phone, mac in (({}, False, True), ({"first_look": False}, False, False),
                                      ({"first_look": True}, True, True), ({"new_releases": False}, False, False)):
                self.write(devices=devices, dollars_per_release=0, **given)
                s = settings.load(self.file, dry_run=True)
                self.assertEqual((s["first_look"], s["mac_first_look"]), (phone, mac))

    def test_only_the_latest_published_mac_programs(self):
        import mac_look
        import test_mac_beside
        old = mac_look.mac_program.checkout_versions()
        new, later = "v0.22.0", "v9.1.0"
        index = test_mac_beside.published(("one", ["one"], new, "b99999", later),
                                          ("two", ["two"], later, old["llama.cpp"], later))
        latest = mac_look.newest(index, old)
        self.assertEqual(latest, {"litert-lm": later, "llama.cpp": "b99999"})
        self.assertEqual(mac_look.due(latest, {}, 0), ("litert-lm", later))
        self.assertIsNone(mac_look.due(latest, {later: {"after": 1}}, 0))
        self.assertEqual(mac_look.due(latest, {later: {"finished": True}}, 0), ("llama.cpp", "b99999"))
        self.assertEqual(mac_look.newest(index, latest), {})
        index["latest"]["macos-arm64"][later] = {"other": True}
        index["releases"][0]["platform"] = "android-arm64"
        self.assertEqual(mac_look.newest(index, old), {"litert-lm": new})
        index["latest"].clear()
        self.assertEqual(mac_look.newest(index, old), {})

    def test_a_look_counts_all_the_launches_in_list_order(self):
        import mac_look
        self.cells.write_text(CELLS + CELLS.splitlines()[1].replace("short-chat", "long-context-1024-gen256") + "\n")
        _, items, _ = this_mac.read_list(self.cells)
        first, long, short = mac_look.pairs(items, "litert-lm", 1, 1, "v0.22.0")
        self.assertEqual([i.rows[0].split()[3] for i in (first, long, short)], list(mac_look.TASKS))
        self.assertEqual([mac_look.launches(i.rows[0]) for i in (first, long, short)], [6, 6, 4])
        self.assertEqual([f["runtime"] for f in first.files], ["litert-lm"])
        self.assertEqual(mac_look.launches(first.rows[0] + " backend=cpu"), 4)
        one, two, three = mac_look.pairs(items, "litert-lm", 0.1, 1, "v0.22.0")
        self.assertTrue(one.files)
        self.assertFalse(two.files or three.files)
        self.assertIn("whole pair", three.why_not(three.rows[0]))
        this_mac.cut(items, {"disk_gb": 4, "hours": 1}, 1)
        left = mac_look.pairs(items, "litert-lm", 1, 1, "v0.22.0")[0]
        self.assertEqual(left.why_not(left.rows[0]), items[1].out["litert-lm"])

    def test_a_list_in_turns_is_measured_one_row_at_a_time(self):
        rows = CELLS.splitlines()
        self.cells.write_text("\n".join(row + " turns=q08" if "Qwen3.5-0.8B" in row else row for row in rows) + "\n")
        code, _ = self.command("--dry-run")
        self.assertEqual(code, 0, self.printed)
        plan = self.printed
        code, line = self.command()
        folder, = (self.top / "results/raw").glob("*-mac")
        self.assertEqual(code, 0, line + "\n" + (folder / "runner.log").read_text())
        self.assertEqual(self.session(folder)["rows_with_records"], 4)
        self.assertEqual(plan.count("2 rows will run one after the other, without turns"), 1, plan)
        self.assertEqual(self.printed.count("2 rows measured one after the other, without turns"), 1, self.printed)

    def test_this_mac_by_itself(self):
        """this_mac.py is a command of its own too, without week.py."""
        for words in (["--dry-run"], ["--fetch"], []):
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertEqual(this_mac.main(["--settings", str(self.file), "--run", "0001", *words]), 0, words)
        self.assertIn("\n2 models measured\n", said.getvalue())
        self.assertIn(f"Records: {self.top}/results/raw/", said.getvalue())

    def test_a_model_that_the_week_cannot_hold_is_named(self):
        """Of a list of one's own every model was asked for: the last line, the exit code and one line of the text say which is left out,
        every week. Of the bench's list a Mac takes what its settings hold: the model is told once, as new in the list, and the run is complete."""
        self.size("LFM3-1.7B-Q8_0.gguf", 5)
        said = "this-mac: LFM3-1.7B is left out: 7 GB of files do not fit into what is left of the 6 GB of a week (disk_gb)"
        self.write(tell=self.tell, **{"this-mac": {"disk_gb": 6}})
        code, line = self.command()
        self.assertEqual(code, 1, line)
        self.assertIn(f"run 0001: a part is missing: {said}", line)
        self.assertEqual([one for one in self.told() if "LFM3" in one], [f"{said}."])
        code, line = self.a_week_later()
        self.assertEqual(code, 1, line)
        self.assertEqual(len([one for one in self.told() if one == f"{said}."]), 2, "a list of one's own: every week")

    def test_an_open_week_measures_a_model_after_the_limit_rises(self):
        self.size("Qwen3.5-0.8B-Q8_0.gguf", 7)

        def next_night(item, job, *_):
            job.update(state="left", reason="the hours of the settings are over")

        with patch.object(this_mac.Session, "model", side_effect=next_night):
            for limit in (6, 7):
                self.write(**{"this-mac": {"disk_gb": limit}})
                self.assertEqual(self.command(), (0, "cloud-week: open: 2 rows, the next call goes on"))
                if limit == 7:
                    self.assertNotIn("left out", self.printed)
                self.mac.pass_time(86400)
        self.write(**{"this-mac": {"disk_gb": 14}})
        code, line = self.command()
        self.assertEqual(code, 0, self.printed)
        self.assertIn("run 0001: complete", line)
        self.assertIn("this-mac: 2 models measured", self.printed)

    def test_a_model_of_the_bench_list_that_a_mac_does_not_hold_is_told_once(self):
        self.size("LFM3-1.7B-Q8_0.gguf", 5)
        self.write(tell=self.tell, new_models=False, **{"this-mac": {"disk_gb": 6}})
        with patch.object(self.week.release, "ours", lambda path: True):
            for run, later in (("0001", self.command), ("0002", self.a_week_later)):
                code, line = later()
                self.assertEqual(code, 0, line)
                self.assertIn(f"run {run}: complete", line)
        self.assertEqual(len([one for one in self.told() if "lfm3" in one.lower()]), 1, self.told())

    def python_rows(self, repo, first=False):
        rows = "".join(f"mac mlx-lm {repo} {task} runs=3 revision={'a' * 40}\n" for task in ("long-context-1024-gen256", "short-chat"))
        anchor, _, rest = CELLS.partition("\n")
        self.cells.write_text(f"{anchor}\n{rows}{rest}" if first else CELLS + rows)

    def test_the_python_package_of_mlx_is_an_extra(self):
        """`./bench setup` does not make its environment. Where nobody made it, the week of the bench's list is complete without its rows, and
        their files are not fetched. Only a Mac that had numbers from it hears of it, once."""
        models = {m["base"]: m["files"] for m in self.data["models"]}
        away = "mlx-community/Not-Here-4bit"     # a download would fail the test
        models["Qwen/Qwen3-0.6B"].append(dict(models["Qwen/Qwen3-0.6B"][0], repo=away))
        self.python_rows(away)
        self.write(tell=self.tell, new_models=False)
        said = lambda: "\n".join(self.told()).count(session.NO_PYTHON_MLX)  # noqa: E731
        with patch.object(self.week.release, "ours", lambda path: True):
            code, line = self.command("--dry-run")
            self.assertEqual(code, 0, line)
            self.assertIn(f"left out: 2 rows of mlx-lm: {session.NO_PYTHON_MLX}", self.printed)
            code, line = self.command()
            self.assertEqual(code, 0, line)
            self.assertIn("run 0001: complete", line)
            folder, = (self.top / "results/raw").glob("*-cloud-week-this-mac-mac")
            doc = self.session(folder)
            rows = [r for r in doc["rows_without_number"] if r["row"].startswith("mac mlx-lm ")]
            self.assertEqual([r["reason"] for r in rows], [session.NO_PYTHON_MLX] * 2)
            self.assertEqual(said(), 0)
            text = (self.top / "results/page/digest.txt").read_text()
            self.assertIn("The plan left out 3 rows.", text)
            self.assertNotIn("sent row", text)
            self.assertIn(session.NO_PYTHON_MLX, (self.top / "results/page/index.html").read_text().replace("&#x27;", "'"))

            doc["rows_without_number"] = [r for r in doc["rows_without_number"] if r not in rows]   # as if they had been measured
            (folder / "SESSION.json").write_text(json.dumps(doc))
            for weeks in (1, 2):
                code, line = self.a_week_later(weeks)
                self.assertEqual(code, 0, line)
                self.assertIn(f"run 000{weeks + 1}: complete", line)
                self.assertEqual(said(), 1, self.told())

    def test_an_extra_that_is_left_out_is_no_cause_of_a_failure(self):
        """Every program of the model fails: the last line and the message name why, and not the package that nobody set up."""
        models = {m["base"]: m["files"] for m in self.data["models"]}
        models["LiquidAI/LFM3-1.7B"].append(dict(models["Qwen/Qwen3-0.6B"][0], repo="mlx-community/Not-Here-4bit"))
        self.python_rows("mlx-community/Not-Here-4bit")
        for runtime in ("litert-lm", "llama.cpp"):
            (self.fake / runtime).write_text("ok\n" + "crash\n" * 6)
        with patch.object(self.week.release, "ours", lambda path: True):
            code, line = self.command()
        self.assertEqual(code, 1, line)
        self.assertIn("no number for LFM3-1.7B (error: the engine ended);", line)
        self.assertNotIn("Python package", line)

    def test_a_python_environment_that_is_there_is_tried(self):
        """Also a broken one, and one that MLXLM_PYTHON names: the runner says what is wrong with it."""
        self.python_rows(ANCHOR)
        item, = (one for one in this_mac.read_list(self.cells)[1] if any(f["runtime"] == "mlx-lm" for f in one.files))
        python = Path(os.path.expanduser(self.environment()["venv"])) / "bin/python"
        with patch.dict(os.environ, MLXLM_PYTHON="/nowhere/python"):
            this_mac.without_python_mlx([item])
        python.parent.mkdir(parents=True)
        python.symlink_to("/nowhere/python")
        this_mac.without_python_mlx([item])
        self.assertEqual((item.out, len(item.files)), ({}, 1))
        shutil.rmtree(python.parent.parent)
        this_mac.without_python_mlx([item])
        self.assertEqual((item.out, item.files), ({"mlx-lm": session.NO_PYTHON_MLX}, []))

    def test_the_python_rows_of_a_list_of_ones_own_were_asked_for(self):
        self.python_rows(ANCHOR)
        code, line = self.command()
        self.assertEqual(code, 1, line)
        self.assertIn("run 0001: a part is missing: this-mac: no number for Qwen3-0.6B (SKIPPED mlx-lm ", line)

    def test_both_packages_of_mlx_on_one_file_that_is_the_anchor_too(self):
        """The model is the first of the session: its folder is the anchor's, and both packages load it."""
        self.python_rows(ANCHOR, first=True)
        with self.cells.open("a") as stream:
            stream.write(f"mac mlx-swift {ANCHOR} native-benchmark-1024x256 runs=3\n")
        code, line = self.command()
        self.assertEqual(code, 1, line)
        self.assertIn("this-mac: 2 rows ran and gave no number", line)      # the Python rows: this machine has no environment
        folder, = (self.top / "results/raw").glob("*-cloud-week-this-mac-mac")
        first = self.session(folder)["jobs"][0]
        self.assertEqual((first["name"], first["state"]), ("Qwen3-0.6B", "complete"))
        self.assertEqual([x["state"] for x in first["launches"]], ["failed", "failed", "measured"])
        self.assertEqual(self.calls()[:2], [f"mlx-swift {ANCHOR}"] * 2)
        self.assertEqual({(f["runtime"], f["model_id"]) for f in first["model_files"]}, {("mlx-lm", ANCHOR), ("mlx-swift", ANCHOR)})

    def test_a_folder_that_both_packages_of_mlx_load_takes_its_room_once(self):
        self.python_rows(ANCHOR)
        with self.cells.open("a") as stream:
            stream.write(f"mac mlx-swift {ANCHOR} native-benchmark-1024x256 runs=3\n")
        item, = (one for one in this_mac.read_list(self.cells)[1] if any(f["runtime"] == "mlx-lm" for f in one.files))
        size, = {f["bytes"] for f in item.files}
        self.assertEqual(len(item.files), 2)
        self.assertEqual(this_mac.cut([item], {"disk_gb": 1.5 * size / 1e9, "hours": 6}, 1), [])
        self.assertEqual([name for name, _ in this_mac.cut([item], {"disk_gb": 0.9 * size / 1e9, "hours": 6}, 1)], ["Qwen3-0.6B"])

    def environment(self):
        return json.loads((this_mac.ROOT / "environment.lock.json").read_text())["arms"]["mlx-lm"]["mac"]

    def test_the_guide_names_the_registered_environment(self):
        entry, guide = self.environment(), (this_mac.ROOT / "docs/weekly-on-your-mac.md").read_text()
        self.assertIn(f"python{entry['python'].rpartition('.')[0]} -m venv {entry['venv']}\n", guide)
        self.assertIn(f"{entry['venv']}/bin/pip install --only-binary=:all: -r {entry['spec']}\n", guide)
        self.assertIn(f"delete the folder `{entry['venv']}`", guide)

    def test_a_row_that_other_programs_disturb_is_named(self):
        self.write(tell=self.tell)
        self.during = [(None, None, None)] + [(3.0, None, None)] * 3
        code, line = self.command()
        self.assertEqual(code, 1, line)
        self.assertRegex(line, r"run 0001: a part is missing: this-mac: no number for 1 row of [^,]+, disturbed by other programs 3 times \(other programs used")
        self.assertEqual(len(self.told()), 1, self.told())
        self.assertIn("is not complete on this-mac: no number for 1 row of ", self.told()[0])

    def scheduled(self, **more):
        os.environ.update({this_mac.SCHEDULED: "1", "GITHUB_EVENT_NAME": ""})
        self.write(alive='sh "still here.sh"', **more)
        (self.top / "still here.sh").write_text('cat "$1" >> signs\n')
        return self.top / "signs"

    def test_alive_after_each_start_even_between_weeks(self):
        signs = self.scheduled(days_between_runs=3)
        self.mac.pass_time(9 * 3600)  # slept through the night
        self.assertEqual(self.command(), (0, "cloud-week: open: 4 rows, the next call goes on"))
        self.assertIn("measures from", self.printed)
        self.mac = FakeMac()
        time.sleep(1)  # the lease is given back in whole seconds
        self.assertIn("complete", self.command()[1])
        self.assertIn("nothing due", self.command()[1])
        claim = json.loads((self.top / "results/state/0001/claim.json").read_text())
        until = self.week.session.iso(claim["epoch"] + 60 * 3600)
        self.assertTrue(self.printed.rstrip().endswith(until))
        now = self.week.session.iso(time.time())
        lines = signs.read_text().splitlines()
        self.assertEqual([line.partition(" ")[2] for line in lines], ["pending -", f"complete {until}", f"idle {until}"])
        for line in lines:
            stamp = line.split()[0]
            self.assertLessEqual(claim["started"], stamp)
            self.assertLessEqual(stamp, now)
            datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")

    def test_alive_when_the_results_disk_is_away_and_quiet_by_hand(self):
        signs = self.scheduled(results="/Volumes/Absent/results", tell=self.tell)
        for _ in range(2):
            self.assertEqual(self.command()[0], 2)
        self.assertEqual(len(self.told()), 1)  # tell says it only once a day
        os.environ.pop(this_mac.SCHEDULED)
        self.assertEqual(self.command()[0], 2)
        os.environ.update(GITHUB_EVENT_NAME="schedule", GITHUB_RUN_ATTEMPT="2")
        self.assertEqual(self.command()[0], 2)
        os.environ["GITHUB_RUN_ATTEMPT"] = "1"
        self.assertEqual(self.command()[0], 2)
        self.assertEqual([line.split()[1:] for line in signs.read_text().splitlines()], [["disk", "-"]] * 3)

    def test_alive_with_no_command_or_a_wrong_one(self):
        self.write(results="/Volumes/Absent/results")
        with patch.dict(os.environ, {this_mac.SCHEDULED: "1", "GITHUB_EVENT_NAME": ""}), patch.object(self.week, "call") as call:
            self.assertEqual(self.command()[0], 2)
            self.write(alive=[])
            self.assertIn("alive: a command as one string", self.command()[1])
            call.assert_not_called()

    def test_alive_when_another_start_has_the_run_or_this_one_is_cut(self):
        signs = self.scheduled()
        with patch.object(self.week.cloud.Lease, "take", return_value=False):
            self.assertEqual(self.command()[0], 0)
        with patch.object(self.week.Week, "go", side_effect=self.week.Cut):
            self.assertEqual(self.command()[0], 1)
        self.assertEqual([line.split()[1:] for line in signs.read_text().splitlines()], [["busy", "-"], ["cut", "-"]])

    def test_alive_after_a_week_with_numbers_missing(self):
        expected = []
        for code, word in ((1, "partial"), (3, "limit"), (4, "failed")):
            signs = self.scheduled(results=word)
            answer = this_mac.answer("partial" if code == 1 else "failed", "no number", more=False)
            with patch.object(this_mac, "plan", return_value={**answer, "cut": code == 3}):
                self.assertEqual(self.command()[0], code, self.printed)
            claim = json.loads((self.top / word / "state/0001/claim.json").read_text())
            # Without a single number the schedule tries again after six hours.
            expected.append([word, self.week.session.iso(claim["epoch"] + (156 if code == 1 else 6) * 3600)])
            self.assertEqual([line.split()[1:] for line in signs.read_text().splitlines()], expected)

    def test_alive_when_the_week_breaks_off(self):
        signs = self.scheduled()
        with patch.object(self.week.Week, "go", side_effect=OSError("private program in /home/me")):
            self.assertEqual(self.command()[0], 1)
        self.assertIn("stopped", self.printed)
        self.assertRegex(signs.read_text(), r"^\S+ error -\n\Z")

    def test_alive_cannot_change_the_answer(self):
        self.scheduled()
        for command, reason in (("exit 7", "exit code 7"), ("exec sleep 5", "TimeoutExpired")):
            (self.top / "still here.sh").write_text(f"echo private\n{command}\n")
            with patch.object(self.week, "ALIVE_S", 0.3):
                code, last = self.command()
            self.assertEqual(code, 0, last)
            self.assertIn("complete" if command == "exit 7" else "nothing due", last)
            self.assertIn(f"setting alive failed ({reason})", self.printed)
            self.assertNotIn("private", self.printed)

    def test_a_week_once(self):
        code, line = self.command()
        self.assertEqual(code, 0, line)
        self.assertIn("run 0001: complete", line)
        folder, = (self.top / "results/raw").iterdir()
        session = self.session(folder)
        self.assertEqual((session["run"], session["rows_with_records"]), ("0001", 4))
        self.assertEqual(session["bench_commit"], this_mac.bench_commit(this_mac.ROOT))
        self.assertEqual((folder / "list.cells").read_text().splitlines(), CELLS.splitlines()[1:])
        calls = len(self.calls())
        code, line = self.command()
        self.assertEqual((code, len(self.calls())), (0, calls), line)
        self.assertIn("nothing due", line)

    def test_bench_becomes_the_run(self):
        """As a child of bench it would go on alone, with its engine, when a signal ends bench."""
        loader = importlib.machinery.SourceFileLoader("bench_command", str(this_mac.ROOT / "bench"))
        bench = importlib.util.module_from_spec(importlib.util.spec_from_loader("bench_command", loader))
        loader.exec_module(bench)
        with patch.object(os, "execv", side_effect=SystemExit) as become, patch.object(sys, "argv", ["bench", "cloud-week", "--stop"]), \
                self.assertRaises(SystemExit):
            bench.main()
        become.assert_called_once_with(bench.PY, [bench.PY, str(this_mac.ROOT / "scripts/cloud_week/week.py"), "--stop"])

    def test_a_stop_while_the_disk_of_the_results_is_away(self):
        """What runs there cannot be read, so it does not say that nothing runs."""
        self.write(results="/Volumes/Jo Example SSD/results")
        code, line = self.command("--stop")
        self.assertEqual((code, line), (2, "cloud-week: nothing was billed: the results folder lies on a disk that is not connected"))

    def test_a_signal_during_a_finalizer_ends_the_start(self):
        """Python drops the exception of the handler there, and the week would go on to its end."""
        class Connection:
            def __del__(self):
                signal.raise_signal(signal.SIGTERM)

        def run(ctx, planned):
            Connection()
            ctx.keep()
            self.fail("this start goes on")
        for name in (signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, name, signal.getsignal(name))
        with patch.object(this_mac, "run", run), patch.object(sys, "unraisablehook", lambda *_: None):
            code, line = self.command()
        self.assertEqual(code, 1)
        self.assertIn("run 0001 was cut off here; the next call takes it up", line)

    def test_a_start_under_nohup_goes_on_when_its_connection_closes(self):
        """nohup starts a program with SIGHUP ignored."""
        real = this_mac.run

        def run(ctx, planned):
            signal.raise_signal(signal.SIGHUP)
            return real(ctx, planned)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        with patch.object(this_mac, "run", run):
            code, line = self.command()
        self.assertEqual(code, 0, line)
        self.assertIn("run 0001: complete", line)

    def test_a_week_of_two_nights(self):
        hook = self.top / "hook.sh"
        hook.write_text(f'echo "$1" >> "{self.top}/hooked"\n')
        self.write(hook=f"bash {hook}")
        self.during = [(None, None, None)] * 3 + [(None, None, lambda: self.mac.pass_time(6 * 3600))]
        code, line = self.command()
        self.assertEqual(code, 0)
        self.assertEqual(line, "cloud-week: open: 2 rows, the next call goes on")
        time.sleep(1)  # the command gives its run back with a time in whole seconds
        code, line = self.command()
        self.assertIn("run 0001: complete", line)
        runs = [self.session(folder)["run"] for folder in (self.top / "results/raw").iterdir()]
        self.assertEqual(runs, ["0001", "0001"])
        closed = json.loads((self.top / "results/state/0001/device-this-mac.json").read_text())
        both = sorted(f.name for f in (self.top / "results/raw").iterdir())
        self.assertEqual(sorted(closed["folders"]), both)
        self.assertEqual(sorted(Path(line).name for line in (self.top / "hooked").read_text().splitlines()), both)

    def test_a_model_that_has_no_number_any_more_is_told(self):
        """Week 1 takes two nights, with a model in each. In week 2 the list has turned round, and the model of the first
        night finds no room any more. The list is the bench's here: one of one's own is named every week."""
        ours = patch.object(self.week.release, "ours", lambda path: True)
        ours.start()
        self.addCleanup(ours.stop)
        self.write(tell=self.tell, new_models=False)
        self.during = [(None, None, None)] * 3 + [(None, None, lambda: self.mac.pass_time(6 * 3600))]
        self.command()
        time.sleep(1)  # as above
        self.assertIn("run 0001: complete", self.command()[1])
        self.assertFalse((self.top / "told").exists(), "a row that the list itself leaves out (exclude=) is no news")
        anchor, *rows = CELLS.splitlines()
        self.cells.write_text("\n".join([anchor, *rows[3:], *rows[:3]]) + "\n")
        self.write(tell=self.tell, new_models=False, **{"this-mac": {"disk_gb": 5}})
        self.assertIn("run 0002: complete", self.a_week_later()[1], self.printed)
        told = (self.top / "told").read_text()
        self.assertEqual(told, "this-mac gave no number for what had one before: all rows of qwen3.5-0.8b (left out: 4 GB of "
                               "files do not fit into what is left of the 5 GB of a week (disk_gb)).\n")

    def test_new_models_over_the_same_limit_are_told_in_one_line(self):
        """Each has a size of its own. A first week with the bench's list leaves out two dozen of them."""
        for file, size in (("Qwen3.5-0.8B-Q8_0.gguf", 3), ("LFM3-1.7B-Q8_0.gguf", 5)):
            self.size(file, size)
        self.write(tell=self.tell, new_models=False, **{"this-mac": {"disk_gb": 2}})
        with patch.object(self.week.release, "ours", lambda path: True):
            self.command()
        text = "".join(self.told())
        self.assertIn("all rows of qwen3.5-0.8b, lfm3-1.7b (over the limit of 2 GB of files a week (disk_gb))", text)
        self.assertNotIn("left out: ", text)

    def test_a_row_that_was_started_and_gave_no_number_is_told_once(self):
        """And the row that the list itself leaves out (exclude=) is not named beside it."""
        self.write(tell=self.tell)
        for run, go in (("0001", self.command), ("0002", self.a_week_later)):
            (self.fake / "llama.cpp").write_text("crash\n" * 9)
            code, line = go()
            self.assertEqual(code, 1, line)
            self.assertIn(f"run {run}: a part is missing: this-mac: 2 rows ran and gave no number", line)
            self.assertIn("error: the engine ended", (self.top / "results/page/digest.txt").read_text())
            self.assertEqual((self.top / "told").read_text(), "this-mac gave no number for what is new in the list: "
                             "llama.cpp ggml-org/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q8_0 short-chat (error: the engine ended); "
                             "llama.cpp LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-Q8_0 native-benchmark-1024x256 (error: the engine ended).\n")

    def test_what_the_second_night_measured_is_not_told(self):
        """Week 1 takes one night, week 2 takes two: the first of them has no number for the model of the second."""
        self.write(tell=self.tell)
        self.assertIn("run 0001: complete", self.command()[1])
        self.during = [(None, None, None)] * 3 + [(None, None, lambda: self.mac.pass_time(6 * 3600))]
        self.assertEqual(self.a_week_later()[1], "cloud-week: open: 2 rows, the next call goes on")
        time.sleep(1)  # as above
        self.assertIn("run 0002: complete", self.a_week_later()[1])
        self.assertFalse((self.top / "told").exists())

    def test_a_week_that_nobody_ended(self):
        """The first night left a model, and the Mac was off until the next week."""
        self.write(tell=self.tell)
        self.during = [(None, None, None)] * 3 + [(None, None, lambda: self.mac.pass_time(6 * 3600))]
        self.command()
        code, line = self.a_week_later()
        self.assertIn("run 0002: complete", line, self.printed)
        self.assertIn("did not end in its week", (self.top / "told").read_text())

    def test_plan_and_download(self):
        self.assertEqual(self.command("--dry-run")[0], 0)
        self.write(**{"this-mac": {"disk_gb": 5}})
        self.assertEqual(self.command("--dry-run")[0], 1)   # of a list of one's own every model was asked for
        self.assertIn("\n  not in this week, further down in the list: LFM3-1.7B\n", self.printed)
        self.assertNotIn("LFM3-1.7B_int8", self.printed)  # one name, not a line for each of its rows
        self.write()
        self.assertEqual(self.command("--fetch"), (0, "cloud-week: everything is here"))
        self.assertEqual(self.calls(), [])

    def test_a_wrong_setting_is_one_line(self):
        self.write(**{"this-mac": {"stat": "01:00"}})
        for argument in ("--dry-run", "--fetch"):
            code, line = self.command(argument)
            self.assertEqual(code, 2)
            self.assertIn("this-mac has no setting stat", line)

    def test_another_computer_is_one_line(self):
        with patch.object(this_mac.bench_setup, "check_mac", side_effect=this_mac.bench_setup.Stop("This is not a Mac.")):
            self.assertEqual(self.command("--dry-run")[0], 2)


# the tests of the driver alone are run once, by WeekTest
for _name in [n for n in dir(WeekTest) if n.startswith("test_")]:
    setattr(CommandTest, _name, None)


class ListTest(unittest.TestCase):
    def test_the_list_is_what_the_generator_writes(self):
        self.assertEqual(mac_list.CELLS.read_text(), mac_list.text(),
                         "run python3 scripts/cloud_week/mac_list.py write")

    def test_an_exclusion_never_selects_the_file(self):
        mid = "litert-community/gemma-4-E2B-it-litert-lm/gemma-4-E2B-it-gpu"
        active = f"mac litert-lm {mid} long-context-1024-gen256 runs=4 context-tokens=2048"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "list.cells"
            for name in ("gemma-4-E2B-it.litertlm", "missing.litertlm"):
                skip = f"mac litert-lm {mid} short-chat runs=4 file={name} exclude=too-large"
                for rows in ([active, skip], [skip, active]):
                    path.write_text("\n".join(rows) + "\n")
                    _, (item,), catalog = this_mac.read_list(path)
                    self.assertEqual(item.rows, rows)
                    file, = item.files
                    self.assertEqual(catalog["litert-lm"][0]["primaryFile"], file["file"])
                    self.assertNotEqual(file["file"], name)
                    line = item.skipped(skip, item.why_not(skip))
                    self.assertEqual(line["reason"], "too large")
                    self.assertEqual(bool(line["planned_sha256"]), name != "missing.litertlm")
                    self.assertNotEqual(line["planned_sha256"], file["sha256"])

    def test_an_excluded_helper_does_not_prevent_a_new_week(self):
        mid = "litert-community/gemma-4-E2B-it-litert-lm/gemma-4-E2B-it-gpu"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mac-weekly-v1.cells"
            path.write_text(f"mac mlx-swift {ANCHOR} short-chat anchor=1 runs=3\n"
                            "mac mlx-swift Qwen/Qwen3-1.7B-MLX-4bit native-benchmark-1024x256 runs=4 context-tokens=2048\n"
                            f"mac litert-lm {mid} short-chat runs=4 file=gemma-4-E2B-it.litertlm drafter=on exclude=too-large\n")
            extra = this_mac.newest_tables(path, this_mac.ROOT, lambda name, sure: Path(name).read_bytes())
            self.assertEqual(extra, {"mac_week": [], "drafter_table": this_mac.drafters.load_table(this_mac.DRAFTERS)})
            self.assertEqual(this_mac.release.validate_file(path, **extra)[0], [])
            path.write_text(path.read_text().replace(" exclude=too-large", ""))
            self.assertIn("no helper model", this_mac.release.validate_file(path, **extra)[0][0])

    def test_a_drafter_pair_runs_the_named_file(self):
        mid = "litert-community/gemma-4-E2B-it-litert-lm/gemma-4-E2B-it-gpu"
        file = "gemma-4-E2B-it.litertlm"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pair.cells"
            rows = "".join(f"mac litert-lm {mid} short-chat runs=4 file={file} drafter={half}\n" for half in ("off", "on"))
            path.write_text(rows)
            self.assertEqual(this_mac.release.validate_file(path)[0], [])
            _, items, catalog = this_mac.read_list(path)
            self.assertEqual(catalog["litert-lm"][0]["primaryFile"], file)
            self.assertEqual(items[0].files[0]["file"], file)
            self.assertEqual(items[0].planned["litert-lm", mid], items[0].files[0]["sha256"])
            path.write_text(rows.replace(file, "missing.litertlm"))
            with self.assertRaisesRegex(ValueError, "missing.litertlm"):
                this_mac.read_list(path)
            path.write_text(rows + rows.splitlines(True)[0].replace(f" file={file}", ""))
            with self.assertRaisesRegex(ValueError, "cannot run both"):
                this_mac.read_list(path)

    def test_every_row_has_a_file(self):
        anchor, items, catalog = this_mac.read_list(mac_list.CELLS)
        self.assertEqual(anchor, model_list.MAC_ANCHOR)
        jobs = model_list.week("mac")["jobs"]
        self.assertEqual([len(i.rows) for i in items], [len(job["rows"]) for job in jobs])
        self.assertEqual([sorted(f["sha256"] for f in i.files) for i in items],
                         [sorted(f["sha256"] for f in job["files"]) for job in jobs])
        for item in items:
            python = [row for row in item.rows if row.split()[1] == "mlx-lm"]
            expected = item.base in ("Qwen/Qwen3-0.6B", "Qwen/Qwen3-1.7B", "Qwen/Qwen3-4B")
            self.assertEqual({row.split()[1] for row in item.rows}, set(model_files.RUNTIMES) | ({"mlx-lm"} if expected else set()), item.name)
            if expected:
                self.assertEqual([row.split()[3] for row in python], [model_list.WEEK_TEXT, model_list.WEEK_SHORT])
                file, = [f for f in item.files if f["runtime"] == "mlx-lm"]
                self.assertEqual(file["model_id"], python[0].split()[2])
                with patch.object(compare, "memory_bytes", return_value=16 * mac_list.GIB):
                    self.assertGreater(item.memory(python[0]), 0)
                for row in python:
                    self.assertIn("runs=3", row)
                    self.assertIn("revision=" + file["revision"], row)
        self.assertLessEqual(sum(len(i.files) for i in items), sum(len(entries) for entries in catalog.values()))

    def test_lighter_files_fit_in_the_first_default_week(self):
        """A file that another one has replaced in the list keeps its day in `lighter_since` for a while, and waits for nothing."""
        items = this_mac.read_list(mac_list.CELLS)[1]
        listed = {f["sha256"] for item in items for f in item.files}
        first = {sha for m in model_list.load()["models"] for sha, day in m.get("lighter_since", {}).items() if day and sha in listed}
        if not first:
            self.skipTest("no file of the list waits for its first week")
        this_mac.cut(items, this_mac.SETTINGS, 1)
        self.assertFalse(first - {f["sha256"] for item in items for f in item.files})

    def test_what_each_mac_runs(self):
        """A Mac keeps to its settings, starts at the top, and says of every other model why not."""
        for size in (8, 16, 24, 48):
            with self.subTest(size):
                items = this_mac.read_list(mac_list.CELLS)[1]
                for item in items:
                    item.fit(size * mac_list.GIB, mac_list.MEMORY_SHARE)
                this_mac.cut(items, this_mac.SETTINGS, 1)
                self.assertTrue(items[0].files)
                self.assertLessEqual(sum(f["bytes"] for i in items for f in i.files), 200 * GB)
                self.assertLessEqual(sum(i.minutes() for i in items), 6 * 60)
                for item in items:
                    self.assertTrue(item.files or all(map(item.why_not, item.rows)), item.name)

    def test_reasons_in_words(self):
        self.assertEqual(mac_list.in_words("no-file-with-the-same-bits"), "no file with the same bits")
        self.assertEqual(mac_list.too_large(5 * GB, 13, 16 * mac_list.GIB),
                         "too large for this Mac: it holds 13 GB of memory while it runs, 16 GB memory")
        self.assertEqual(mac_list.too_large(33 * GB, 21, 36 * mac_list.GIB), "")


PS = """    1     0 1729:46.44 /sbin/launchd
 1067     1 3208:15.98 /System/Library/PrivateFrameworks/SkyLight.framework/Resources/WindowServer
  500     1   0:04.10 python3
  501   500   0:01.00 /bin/bash
  502   501   0:02.00 yardstick
99527     1   0:00.11 /Applications/With Space.app/Contents/MacOS/With Space
"""
VM = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                  1000.
Pages active:                                1853980.
Pages inactive:                              2000.
Pages speculative:                             300.
Pages purgeable:                               40.
"Translation faults":                   252852109367.
Swapouts:                                    3632707.
"""
AGX = """+-o AGXDeviceUserClient  <class AGXDeviceUserClient, id 0x100001464, !registered, !matched, active, busy 0, retain 5>
    {
      "AppUsage" = ()
      "IOUserClientCreator" = "pid 1071, runningboardd"
    }

+-o AGXDeviceUserClient  <class AGXDeviceUserClient, id 0x100001512, !registered, !matched, active, busy 0, retain 5>
    {
      "AppUsage" = ({"API"="Metal","lastSubmittedTime"=3108610753048541,"accumulatedGPUTime"=35824313663041},{"API"="Metal","lastSubmittedTime"=2364837032345916,"accumulatedGPUTime"=22645750})
      "IOUserClientCreator" = "pid 1067, WindowServer"
      "CommandQueueCount" = 2
    }
"""


class QuietTest(unittest.TestCase):
    limits = quiet_mac.rules({}, 16)

    def reading(self, **changes):
        return FakeMac().read()._replace(**changes)

    def test_what_macos_prints(self):
        table, own = quiet_mac.process_table(PS, 500)
        self.assertEqual((sorted(table), own), ([1, 1067, 99527], {500, 501, 502}))
        self.assertAlmostEqual(table[1067][0], 3208 * 60 + 15.98)
        self.assertEqual((table[1067][1], table[99527][1]), ("WindowServer", "With Space"))
        gpu = quiet_mac.gpu_table(AGX, {500})
        self.assertEqual(gpu["0x100001464"], (0.0, "runningboardd"))
        self.assertAlmostEqual(gpu["0x100001512"][0], 35824.336308791)
        self.assertEqual(sorted(quiet_mac.gpu_table(AGX, {1067})), ["0x100001464"])
        self.assertEqual(quiet_mac.memory_table(VM), (16384 * 3340, 16384 * 3632707))

    def test_load(self):
        before = self.reading(ticks=(2 ** 32 - 100, 50, 7, 0), own=3.0, cpu={5: (10.0, "a"), 6: (50.0, "gone")})
        after = before._replace(awake=before.awake + 10, clock=before.clock + 70, ticks=(1900, 550, 900, 0), own=8.0,
                                cpu={5: (14.0, "a"), 8: (6.0, "MTLCompilerService"), 9: (3.0, "new")})
        seen = quiet_mac.load(before, after)
        # 25 s of processor time over the wrap of the counter, 5 s of them ours and 6 s a helper's
        self.assertAlmostEqual(seen.cores, 1.4)
        self.assertEqual(seen.programs, [("a", 0.4), ("new", 0.3), (quiet_mac.REST, 0.7)])
        self.assertAlmostEqual(seen.slept, 60)
        self.assertIsNone(quiet_mac.load(before._replace(gpu={}), after._replace(gpu={})).gpu_percent)

    def test_reasons_to_wait(self):
        mac = FakeMac()
        before = mac.read()
        mac.sleep(30)
        now = mac.read()
        seen = quiet_mac.load(before, now)
        self.assertEqual(quiet_mac.not_yet(seen, now, self.limits, 20 * GB), [])
        for change, words in (({"heat": 1}, "hot"), ({"mains": False}, "battery"), ({"low_power": True}, "Low Power"),
                              ({"idle": 119.0}, "keyboard"), ({"backup": True}, "Time Machine"),
                              ({"pressure": 2}, "memory is short"), ({"available": 19 * GB}, "19.0 GB of memory")):
            with self.subTest(change):
                reason, = quiet_mac.not_yet(seen, now._replace(**change), self.limits, 20 * GB)
                self.assertIn(words, reason)
        self.assertIn("0.6 processor cores", quiet_mac.not_yet(seen._replace(cores=0.6), now, self.limits)[0])
        self.assertIn("3 % of the GPU", quiet_mac.not_yet(seen._replace(gpu_percent=3), now, self.limits)[0])

    def test_reasons_to_throw_a_launch_away(self):
        before = self.reading()
        after = before._replace(awake=before.awake + 10, clock=before.clock + 10)
        self.assertEqual(quiet_mac.disturbed(before, after, self.limits), [])
        for change, words in (({"ticks": (2900 + before.ticks[0], 0, 0, 0)}, "2.9 processor cores"),
                              ({"gpu": {"0x1": (0.6, "Game")}}, "6 % of the GPU (Game 6.0 %)"),
                              ({"swapped": 5 * 10 ** 8}, "moved 500 MB"), ({"clock": before.clock + 60}, "slept for 50 s"),
                              ({"mains": False}, "cable"), ({"low_power": True}, "Low Power")):
            with self.subTest(change):
                reason, = quiet_mac.disturbed(before, after._replace(**change), self.limits)
                self.assertIn(words, reason)
        self.assertEqual(quiet_mac.disturbed(before, after._replace(swapped=5 * 10 ** 7), self.limits), [])
        # touching the Mac during a launch does not spoil it by itself
        self.assertEqual(quiet_mac.disturbed(before, after._replace(idle=1.0), self.limits), [])

    def test_the_line_follows_the_size_of_the_mac(self):
        self.assertEqual([quiet_mac.rules({}, n)["drop_cpu_cores"] for n in (4, 8, 10, 16)], [1.0, 1.0, 1.25, 2.0])
        self.assertEqual(quiet_mac.rules({"drop_cpu_cores": 3}, 16)["drop_cpu_cores"], 3)

    def test_what_macos_says(self):
        said = {"pmset -g batt": "Now drawing from 'Battery Power'\n -InternalBattery-0 81%", "pmset -g": " lowpowermode 1",
                "vm_stat": VM, "ps -Axo pid=,ppid=,time=,comm=": PS, "ioreg -r -c AGXDeviceUserClient -w0": AGX,
                "notifyutil -g com.apple.system.thermalpressurelevel": "com.apple.system.thermalpressurelevel level 2",
                "sysctl -n kern.memorystatus_vm_pressure_level": "2", "tmutil status": "Backup session status:\n Running = 1;",
                "ioreg -c IOHIDSystem -r -d 1 -w0": '  "HIDIdleTime" = 7000000000'}
        mac = quiet_mac.Mac.__new__(quiet_mac.Mac)
        mac.say, mac.ticks, mac.used = (lambda *words: said[" ".join(words)]), (lambda: (0, 0, 0, 0)), (lambda pid: 0.0)
        now = mac.read()
        self.assertEqual((now.mains, now.low_power, now.heat, now.pressure, now.idle, now.backup), (False, True, 2, 2, 7, True))
        said.update({"pmset -g batt": "Now drawing from 'AC Power'\n", "pmset -g": " lowpowermode 0", "tmutil status": "Running = 0;"})
        now = mac.read()
        self.assertEqual((now.mains, now.low_power, now.backup), (True, False, False))

    @unittest.skipUnless(sys.platform == "darwin", "reads a Mac")
    def test_this_mac(self):
        reading = quiet_mac.Mac().read()
        self.assertGreater(reading.available, 0)
        self.assertGreater(len(reading.cpu), 10)
        self.assertTrue(reading.gpu)

    @unittest.skipUnless(sys.platform == "darwin", "reads a Mac")
    def test_an_engine_that_ended_is_not_another_program(self):
        """Its processor time is in no list of processes any more; counted as somebody else's it would spoil the launch."""
        mac = quiet_mac.Mac()
        burn = f"{sys.executable} -c 'import time\nwhile time.process_time() < 1: pass'"
        before = mac.read()
        with subprocess.Popen(["bash", "-c", f"{burn}; echo; sleep 5"], stdout=subprocess.PIPE) as runner:
            runner.stdout.readline()
            self.assertGreater(mac.read().own - before.own, 0.9)
            runner.kill()


# Stand-ins for the three programs that hold a schedule. Each keeps its state in $STATE and logs its calls there.
HOLDERS = {
    "launchctl": r"""echo "launchctl $*" >> "$STATE/calls"
case "$1" in
  bootstrap) [ -e "$STATE/refuse" ] && { echo "Bootstrap failed: 125"; exit 125; }; cp "$3" "$STATE/loaded" ;;
  bootout) rm "$STATE/loaded" 2>/dev/null || exit 3 ;;
  print) [ -e "$STATE/loaded" ] || exit 113; printf '\truns = 4\n\tlast exit code = 1\n' ;;
esac""",
    "systemctl": r"""echo "systemctl $*" >> "$STATE/calls"
case "$2" in
  show-environment) [ ! -e "$STATE/no-systemd" ] ;;
  enable) [ ! -e "$STATE/refuse" ] || { echo "Unit is bad"; exit 1; } ;;
  show) echo 0 ;;
esac""",
    "crontab": r"""if [ "$1" = -l ]; then cat "$STATE/crontab" 2>/dev/null || { echo "no crontab for you"; exit 1; }; exit; fi
cat > "$STATE/new" && mv "$STATE/new" "$STATE/crontab" """,
}


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        (self.top / "bin").mkdir()
        for name, body in HOLDERS.items():
            (self.top / "bin" / name).write_text("#!/bin/bash\n" + body + "\n")
            (self.top / "bin" / name).chmod(0o755)
        self.settings = self.top / "my week.json"
        self.settings.write_text('{"this-mac": {"start": "02:30"}}')
        change = patch.dict(os.environ, {"HOME": str(self.top), "STATE": str(self.top), "HF_TOKEN": "secret",
                                         "PATH": f"{self.top / 'bin'}:/usr/bin:/bin"})
        change.start()
        self.addCleanup(change.stop)
        for name in schedule.CARRIED[1:] + ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
            os.environ.pop(name, None)

    def do(self, word, platform="linux"):
        out = io.StringIO()
        with patch.object(schedule.sys, "platform", platform), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            code = schedule.main([word, "--settings", str(self.settings)])
        self.assertNotIn("secret", out.getvalue())
        return code, out.getvalue()

    def test_a_mac(self):
        self.assertEqual(self.do("--schedule-status", "darwin"), (1, "There is no schedule.\n"))
        self.assertEqual(self.do("--remove-schedule", "darwin"), (0, "There was no schedule.\n"))
        for _ in range(2):  # a second time replaces the first
            code, said = self.do("--install-schedule", "darwin")
            self.assertEqual(code, 0, said)
        file = self.top / "Library/LaunchAgents/com.edge-llm-bench.cloud-week.plist"
        self.assertIn(str(file), said)
        self.assertIn("at 02:30", said)
        self.assertIn("pmset repeat wakeorpoweron MTWRFSU 02:25:00", said)
        agent = plistlib.loads(file.read_bytes())
        self.assertEqual(agent["ProgramArguments"],
                         [str(schedule.ROOT / "bench"), "cloud-week", "--settings", str(self.settings)])
        self.assertEqual((agent["StartCalendarInterval"], agent["ProcessType"], agent["RunAtLoad"]),
                         ({"Hour": 2, "Minute": 30}, "Interactive", False))
        self.assertEqual(sorted(agent["EnvironmentVariables"]), ["EDGE_LLM_BENCH_SCHEDULED", "PATH"])
        self.assertIn("started 4 times since the last login, last exit code 1", self.do("--schedule-status", "darwin")[1])
        self.assertIn("one repeating wake-up: this command replaces one of your own", said)
        repo = model_list.week("mac")["jobs"][0]["files"][0]["repo"]
        model = self.top / ".cache/huggingface/hub" / ("models--" + repo.replace("/", "--"))
        (model / "blobs").mkdir(parents=True)
        (model / "blobs/x").write_bytes(b"x" * 10 ** 8)
        said = self.do("--remove-schedule", "darwin")[1]
        self.assertIn("sudo pmset repeat cancel", said)
        self.assertIn(f"Still on the disk, 0.1 GB: the model files of the list. Other programs may use them too. To delete:\n  rm -r {model}\n", said)
        self.assertFalse(file.exists() or (self.top / "loaded").exists())

    def test_a_mac_that_refuses(self):
        (self.top / "refuse").touch()
        code, said = self.do("--install-schedule", "darwin")
        self.assertEqual(code, 2)
        self.assertIn("Log in at this Mac's own screen", said)
        self.assertEqual(list((self.top / "Library/LaunchAgents").iterdir()), [])
        (self.top / "refuse").unlink()
        self.assertEqual(self.do("--install-schedule", "darwin")[0], 0)
        file, = (self.top / "Library/LaunchAgents").iterdir()
        before = file.read_text()
        self.settings.write_text('{"this-mac": {"start": "04:00"}}')
        (self.top / "refuse").touch()
        self.assertEqual(self.do("--install-schedule", "darwin")[0], 2)
        self.assertEqual(file.read_text(), before)  # a refused change leaves the schedule that was there

    def test_folders_macos_guards(self):
        with patch.object(schedule, "ROOT", self.top / "Documents/bench"):
            self.assertIn("This checkout lies in ~/Documents", self.do("--install-schedule", "darwin")[1])

    def test_systemd(self):
        code, said = self.do("--install-schedule")
        self.assertEqual(code, 0, said)
        units = self.top / ".config/systemd/user"
        timer = units / "edge-llm-bench-cloud-week.timer"
        service = (units / "edge-llm-bench-cloud-week.service").read_text()
        self.assertIn("OnCalendar=*-*-* 02:30:00\nPersistent=true", timer.read_text())
        self.assertIn(f'ExecStart="{schedule.ROOT / "bench"}" "cloud-week" "--settings" "{self.settings}"', service)
        self.assertIn('Environment="EDGE_LLM_BENCH_SCHEDULED=1"', service)
        if shutil.which("systemd-analyze", path="/usr/bin:/bin"):  # the real reader of these two files
            checked = subprocess.run(["systemd-analyze", "verify", "--user", "--man=no", str(timer)],
                                     capture_output=True, text=True)
            self.assertNotIn("edge-llm-bench", checked.stderr)
        self.assertEqual(self.do("--schedule-status")[0], 0)
        self.assertEqual(self.do("--remove-schedule")[0], 0)
        self.assertEqual(list(units.iterdir()), [])
        self.assertEqual(self.do("--schedule-status")[0], 1)
        self.assertEqual(self.do("--install-schedule")[0], 0)
        before = timer.read_text()
        self.settings.write_text('{"this-mac": {"start": "04:00"}}')
        (self.top / "refuse").touch()
        self.assertEqual(self.do("--install-schedule")[0], 2)
        self.assertEqual(timer.read_text(), before)
        self.assertEqual(self.do("--remove-schedule")[0], 0)
        self.assertEqual(self.do("--install-schedule")[0], 2)
        self.assertEqual(list(units.iterdir()), [])

    def test_cron(self):
        (self.top / "no-systemd").touch()
        (self.top / "crontab").write_text("0 4 * * * my own line\n")
        for _ in range(2):
            self.assertEqual(self.do("--install-schedule")[0], 0)
        lines = (self.top / "crontab").read_text().splitlines()
        self.assertEqual((len(lines), lines[0]), (2, "0 4 * * * my own line"))
        self.assertTrue(lines[1].startswith(f"30 2 * * * cd {schedule.ROOT} && "))
        self.assertIn(f"cloud-week --settings '{self.settings}' >> ", lines[1])
        self.assertEqual(self.do("--schedule-status")[0], 0)
        self.assertEqual(self.do("--remove-schedule")[0], 0)
        self.assertEqual((self.top / "crontab").read_text(), "0 4 * * * my own line\n")
        self.assertEqual(self.do("--remove-schedule"), (0, "There was no schedule.\n"))

    def test_settings_first(self):
        self.settings.unlink()
        self.assertEqual(self.do("--install-schedule")[0], 2)
        self.settings.write_text('{"this-mac": {"start": "2:30"}}')
        self.assertIn("a time like 01:00", self.do("--install-schedule")[1])


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(small=True))
