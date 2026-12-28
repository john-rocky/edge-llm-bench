#!/usr/bin/env python3
"""Tests of ./bench versions: the whole command on a stand-in phone (android/bench/selftest.py's), with made-up builds.

    python3 scripts/test_versions.py [-k name]
"""
import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

import versions
from test_changed import entry, moves
from versions import ROOT
import pin_bump
import release
import run_cell
import selftest

FILE = "tiny.litertlm"
# What the stand-in phone of the Android self-test does not know yet. STATE/speeds.json gives each build its prompt and reply speed; STATE/hot
# keeps the phone warm; STATE/lost_after = the cable goes after so many launches; STATE/slow = seconds that a launch takes. A record tells
# its time in whole seconds, and launches with one time count as one. So a launch waits until a second has passed since the last one.
MORE = '''
_engine, _shell, _main, JITTER = engine, shell, main, (1.0, 1.004, 0.997, 1.002, 0.995)


def read(name, other):
    path = os.path.join(STATE, name)
    return json.load(open(path)) if os.path.exists(path) else other


def engine(cmd):
    import contextlib, io, time
    count = read("launches", 0)
    json.dump(count + 1, open(os.path.join(STATE, "launches"), "w"))
    time.sleep(max(0, min(1, read("ended", 0) + 1 - time.time())))
    label = re.search(r"/engines/([^/ ]+)/", cmd).group(1)
    prompt, reply = (speed * JITTER[count %% 5] for speed in read("speeds.json", {})[label])
    if read("slow", 0):
        open(os.path.join(STATE, "running"), "w").write(DEV + "/engines/" + label + "/tool --with=words")
        time.sleep(read("slow", 0))
        os.remove(os.path.join(STATE, "running"))
    with contextlib.redirect_stdout(io.StringIO()) as said:
        code = _engine(cmd)
    text = re.sub(r"(Prefill Speed: )[0-9.]+", lambda m: m[1] + str(prompt), said.getvalue())
    text = re.sub(r"(Decode Speed: )[0-9.]+", lambda m: m[1] + str(reply), text)
    if "llama-bench" in cmd:
        at = text.index("\\n[\\n") + 1
        tests = json.loads(text[at:text.rindex("]") + 1])
        for test in tests:
            test["avg_ts"] = reply if test["n_gen"] else prompt
            test["samples_ts"] = [test["avg_ts"]] * len(test["samples_ts"])
        text = text[:at] + json.dumps(tests, indent=2) + text[text.rindex("]") + 1:]
    if "/llama-" in cmd:        # what the sampler finds in the running program: its CPU part, from the build's own folder
        part = f"CPUPART {DEV}/engines/{label}/lib/libggml-cpu-android_armv9.2_2.so \\n"
        text = text.replace("===ENGINE_OUTPUT===", part + "===ENGINE_OUTPUT===", 1)
    if label in read("broken", []):
        text, code = "Segmentation fault\\nEXIT_CODE=139\\n", 0
    sys.stdout.write(text)
    json.dump(time.time(), open(os.path.join(STATE, "ended"), "w"))
    return code


def shell(cmd):
    if cmd.startswith("ls -d "):
        print("\\n".join(p for p in cmd.split()[2:] if p.startswith(DEV) and os.path.exists(mp(p))))
        return 0
    if cmd.startswith("chmod "):
        return 0
    if cmd.startswith("mkdir -p ") and " && mv " in cmd:
        for step in cmd.split(" && "):
            if shell(step):
                return 1
        return 0
    if cmd.startswith("mv "):
        os.rename(*map(mp, cmd.split()[1:]))
        return 0
    if cmd.startswith("getprop ro.product.cpu.abi"):
        print("arm64-v8a")
        return 0
    if "dumpsys thermalservice" in cmd and read("hot", 0):
        print("Thermal Status: 3")
        return 0
    running = os.path.join(STATE, "running")
    if cmd.startswith("ps -A"):
        print("  PID ARGS\\n    1 init\\n" + ("  4711 " + open(running).read() if os.path.exists(running) else ""))
        return 0
    if cmd.startswith("kill -9 "):
        open(os.path.join(STATE, "killed"), "w").write(cmd)
        os.remove(running)
        return 0
    return _shell(cmd)


def main(argv):
    if argv == ["devices"]:
        print("List of devices attached\\n" + "\\n".join(name + "\\tdevice" for name in read("phones", ["FAKESELF"])))
        return 0
    if read("launches", 0) >= read("lost_after", 10 ** 6):
        sys.stderr.write("adb: device 'FAKESELF' not found\\n")
        return 1
    if argv[2:] == ["get-state"]:
        print("device")
        return 0
    return _main(argv)


if __name__ == "__main__":'''


def stand_in(folder):
    """A phone in folder/state, and its adb in folder/bin -> the state folder."""
    state, tools = Path(folder) / "state", Path(folder) / "bin"
    (state / "dev").mkdir(parents=True)
    tools.mkdir()
    text = selftest.FAKE_ADB.replace('\n\nif __name__ == "__main__":', MORE)
    names = "on_task", "off_task", "bench_htp0", "side_lines", "npu_lines"
    (tools / "stand_in_phone.py").write_text(text % {"state": str(state), **{name: getattr(selftest, name.upper()) for name in names}})
    # imported, not run: Python compiles it once and not at each of the hundreds of calls
    (tools / "adb").write_text(f"#!{sys.executable} -S\nimport sys\nsys.path.insert(0, {str(tools)!r})\nimport stand_in_phone\n"
                               "sys.exit(stand_in_phone.main(sys.argv[1:]))\n")
    (tools / "adb").chmod(0o755)
    (state / "schedule.json").write_text("[]")
    return state


def build(folder, name, gpu=False):
    """A made-up LiteRT-LM build: files whose bytes say which build they are of."""
    folder.mkdir(parents=True)
    files = ["litert_lm_main", "litert_lm_advanced_main", "libwebgpu_dawn.so"] + (["libLiteRtClGlAccelerator.so"] if gpu else [])
    for file in files:
        (folder / file).write_text(f"{file} of {name}")
    return folder


class VersionsTest(unittest.TestCase):
    OLD, NEW = "v9.1.0", "v9.2.0"

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name).resolve()
        self.state = stand_in(self.work)
        (self.work / FILE).write_text("weights")
        self.bin, self.served = self.work / "android-bin", {}
        self.index = {"schema": 1, "latest": {"android-arm64": {}}, "releases": []}
        for tag in (self.OLD, self.NEW):
            for variant in ("standard", "pregpu"):
                self.publish(tag, variant)
        path = self.work / "index.json"
        path.write_text(json.dumps(self.index))
        env = {"PATH": f"{self.work / 'bin'}{os.pathsep}{os.environ['PATH']}", "BENCH_LOCK_DIR": str(self.work), "THERMAL_WAIT": "1", "CPUCAP_WAIT": "1",
               "EDGE_LLM_BENCH_DEVICE_IDS": str(self.work / "device_ids.json"), "BENCH_VERSIONS_POLL": "0.2", "HF_HUB_OFFLINE": "1"}
        gone = {"BENCH_EXTRA_PINS": "", "BENCH_ANDROID_SERIAL": ""}
        # The stand-in has no history. Give its neighbours fixed swings so a recount
        # cannot change which verdicts the same eight percent has to exercise.
        places = {("other", processor, None, "long", metric): dict(processor=processor, prompt="long", metric=metric, pairs=1, sizes=[swing])
                  for processor, metric, swing in (("GPU", "decode", 5), ("GPU", "prefill", 20), ("CPU", "decode", 150))}
        for patched in (mock.patch.object(versions.changed, "places", lambda: places), mock.patch.dict(os.environ, {**env, **gone}), mock.patch.object(run_cell, "ANDROID_BIN_DIR", str(self.bin)),
                        mock.patch.object(release, "INDEX", str(path)), mock.patch.object(pin_bump, "urlopen", self.urlopen),
                        mock.patch.object(versions, "POLL_S", 0.2)):
            patched.start()
            self.addCleanup(patched.stop)
        for name in gone:
            del os.environ[name]
        # Made-up counts of another phone stand in for the repository's own, which move with every new count: a fall of 8 % shows in one
        # night in the GPU's reply speed and not in its prompt speed, and on the CPU one version alone has more than doubled.
        counts = moves(*(entry("Another phone", processor, "long", metric, sizes=[size, size]) for processor, metric, size in (
            ("GPU", "decode", 4.0), ("GPU", "prefill", 9.0), ("CPU", "decode", 150.0), ("CPU", "prefill", 60.0))))
        counts.__enter__()
        self.addCleanup(counts.__exit__, None, None, None)
        self.speeds(**{self.OLD: (1000, 50), self.NEW: (1000, 50)})

    def publish(self, tag, variant):
        label = tag + ("-pregpu" if variant == "pregpu" else "")
        name = f"litert-lm-{label}-android-arm64"
        folder = build(self.work / "made" / name, label, variant == "pregpu")
        sums = [f"{pin_bump.sha256_file(p)}  {p.name}" for p in sorted(folder.iterdir())]
        (folder / "SHA256SUMS").write_text("\n".join(sums) + "\n")
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            tar.add(folder, name)
        data, release_tag = packed.getvalue(), f"android-litert-lm-{label}"
        self.served[pin_bump.release_url(release_tag, f"{name}.tar.gz")] = data
        row = {"name": f"{name}.tar.gz", "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        self.index["releases"].append({"tag": release_tag, "archives": [row]})
        self.index["latest"]["android-arm64"].setdefault(tag, {})[variant] = {"tag": release_tag, "archives": [f"{name}.tar.gz"]}

    def urlopen(self, url, timeout=None):
        answer = io.BytesIO(self.served[url if isinstance(url, str) else url.full_url])
        answer.headers = {"Content-Length": str(len(answer.getvalue()))}
        return answer

    def set(self, name, value):
        (self.state / name).write_text(json.dumps(value))

    def speeds(self, **builds):
        """The speeds of each version, on whichever processor it runs."""
        self.set("speeds.json", {label: pair for name, pair in builds.items() for label in (name, f"{name}-pregpu", f"{name}-snapdragon")})

    def run_it(self, *words, code=0, runs=5, model=None):
        """The command with a file of this computer as the model -> its text."""
        old, new, *more = words or (self.OLD, self.NEW)
        argv = [old, new, "--model", str(model or self.work / FILE), "--runs", str(runs), "--rest", "0", "--results", str(self.work / "results"), *more]
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            got = versions.main(argv)
        self.assertEqual(got, code, out.getvalue() + self.log())
        if os.environ.get("SHOW"):
            print(out.getvalue(), file=sys.stderr)
        return out.getvalue()

    def log(self):
        return "".join(p.read_text()[-6000:] for p in sorted((self.work / "results").glob("raw/*/run.log"))[-1:])

    def sittings(self):
        return sorted((self.work / "results").glob("raw/*"))

    def records(self):
        return [json.loads(p.read_text()) for p in sorted((self.work / "results").glob("raw/*/app-path-android/*.json"))]

    def a_day_earlier(self):
        """What is measured so far is of the night before."""
        def back(text):
            at = datetime.datetime.fromisoformat(text.replace("Z", "+00:00")) - datetime.timedelta(hours=24)
            return at.isoformat().replace("+00:00", "Z") if text.endswith("Z") else at.isoformat()
        for path in (self.work / "results").glob("raw/*/app-path-android/*.json"):
            doc = json.loads(path.read_text())
            doc["timestamp"] = back(doc["timestamp"])
            path.write_text(json.dumps(doc))
        for path in (self.work / "results").glob("raw/*/SESSION.json"):
            doc = json.loads(path.read_text())
            path.write_text(json.dumps({**doc, "started": back(doc["started"]), "run": "night-before"}))
            path.parent.rename(path.parent.with_name("night-before"))

    # ---------------------------------------------------------------- the verdict

    def test_a_fall_of_twenty_percent_is_found_and_none_is_invented(self):
        self.speeds(**{self.OLD: (1000, 50), self.NEW: (1000, 40)})
        text = self.run_it(code=10)
        self.assertRegex(text, r"(?m)^Reply speed, tokens per second: v9\.1\.0 50\.0 \(49\.\d to 50\.\d, 5 runs\), "
                               r"v9\.2\.0 40\.0 \(39\.\d to 40\.\d, 5 runs\): 20 % slower, one session so far\.$")
        self.assertRegex(text, r"(?m)^Prompt speed, tokens per second: .*: no change of more than 5 %, one session so far\.$")
        self.assertRegex(text, r"(?m)^Memory, MB: .*: no change of more than 5 %, one session so far\.$")
        self.assertRegex(text, r"What to do now: to confirm it on a second night, the same command again after \d\d:\d\d on \d+ \w+\.")
        self.assertIn("  10 of 10  v9.2.0: prompt 995, reply 39.8 tokens per second\n", text)
        order = (self.sittings()[0] / "app-path-android/launch_order.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(line)["cell"].split("beside=")[1].split()[0] for line in order],
                         [self.OLD, self.NEW, self.NEW, self.OLD] * 2 + [self.OLD, self.NEW])
        self.assertTrue((self.work / "results/page/index.html").is_file())
        self.a_day_earlier()
        self.speeds(**{self.OLD: (1000, 50), self.NEW: (1000, 50)})
        text = self.run_it(code=0, runs=3)
        self.assertEqual(text.count(": no change."), 3)
        self.assertIn("\nNot confirmed: the 20 % fall of ", text)
        self.assertNotIn("What to do now", text)
        self.assertEqual(len(self.records()), 16)
        self.assertEqual(text.count("already on the phone"), 2)
        # another processor in the same folder has the verdict of its own runs
        self.speeds(**{self.OLD: (700, 20), self.NEW: (700, 20)})
        text = self.run_it(self.OLD, self.NEW, "--backend", "cpu", code=0, runs=3)
        self.assertRegex(text, r"Reply speed, tokens per second: v9\.1\.0 (19\.9|20\.\d) .*: no change of more than 5 %, one session so far\.")

    def test_one_night_can_decide_reply_speed_but_leave_prompt_speed_open(self):
        self.speeds(**{self.OLD: (1000, 50), self.NEW: (920, 46)})
        text = self.run_it(code=10, runs=3)
        self.assertRegex(text, r"Reply speed.*: 8 % slower, one session so far")
        self.assertRegex(text, r"Prompt speed.*: not decided yet: 8 % lower")

    def test_what_one_night_cannot_decide_a_second_one_does(self):
        self.speeds(**{self.OLD: (1000, 50), self.NEW: (920, 50)})
        text = self.run_it(code=3, runs=3)
        self.assertRegex(text, r"Prompt speed.*: not decided yet: 8 % lower; one session so far; not enough history on this device yet")
        self.assertRegex(text, r"What to do now: the same command again after \d\d:\d\d on \d+ \w+\. A second night decides it")
        self.a_day_earlier()
        text = self.run_it(code=10, runs=3)
        self.assertRegex(text, r"Prompt speed.*: 8 % slower, on 2 nights\.")
        self.assertNotIn("What to do now", text)

    def test_a_small_fall_and_another_file_of_the_same_name(self):
        """Four percent with every run below: one night does not call it and says so. A second night with another file of that name is none."""
        self.speeds(**{self.OLD: (1000, 50), self.NEW: (1000, 48)})
        text = self.run_it(code=0, runs=3)
        self.assertRegex(text, r"Reply speed.*: no change of more than 5 %, one session so far; every run is lower, by 4 %\.")
        self.assertRegex(text, r"What to do now: to know whether the 4 % are real, the same command again after \d\d:\d\d on \d+ \w+\. "
                               r"Two nights call a change of more than 3 %\.")
        self.a_day_earlier()
        (self.work / "newer").mkdir()
        (self.work / "newer" / FILE).write_text("a second conversion")
        text = self.run_it(code=0, runs=3, model=self.work / "newer" / FILE)
        self.assertRegex(text, r"Reply speed.*: no change of more than 5 %, one session so far; every run is lower, by 4 %\.")
        self.assertEqual({r["model"]["id"] for r in self.records()},
                         {versions.model(str(p), "litert-lm", "gpu")[0] for p in (self.work / FILE, self.work / "newer" / FILE)})

    def test_llama_cpp_on_the_processor(self):
        for tag in ("b90001", "b90002"):
            folder, files = self.bin / f"llama-{tag}", {}
            folder.mkdir(parents=True)
            for name in ("llama-cli", "llama-bench", "libllama.so"):
                (folder / name).write_text(f"{name} of {tag}")
                files[name] = hashlib.sha256(f"{name} of {tag}".encode()).hexdigest()
            (folder / release.ENTRY).write_text(json.dumps({"llama_cli_sha256": files["llama-cli"], "llama_bench_sha256": files["llama-bench"],
                                                           "so_files": {"libllama.so": files["libllama.so"]}}))
        (self.work / "tiny.gguf").write_text("weights")
        there = self.state / "dev/engines/b90001"
        for name in ("bin/llama-cli", "lib/libllama.so"):
            (there / name).parent.mkdir(parents=True)
            shutil.copyfile(self.bin / "llama-b90001" / Path(name).name, there / name)
        cli = there / "bin/llama-cli"
        kept = cli.stat().st_ino
        self.speeds(b90001=(300, 50), b90002=(300, 46))
        text = self.run_it("b90001", "b90002", code=3, runs=3, model=self.work / "tiny.gguf")
        self.assertEqual((cli.stat().st_ino, cli.read_text()), (kept, "llama-cli of b90001"))
        self.assertRegex(text, r"Reply speed.*: b90001 (49|50)\.\d .*, b90002 4[56]\.\d .*: not decided yet: 8 % lower; one session cannot judge this")
        self.assertEqual({(r["runtime"], r["engineVersion"]) for r in self.records()}, {("llama.cpp", "b90001"), ("llama.cpp", "b90002")})

    # ---------------------------------------------------------------- a build of one's own

    def test_an_own_build(self):
        """A folder, its archive and an address: the name says what is in the file, and the release beside it has the same kind of GPU library."""
        self.speeds(**{self.OLD: (1000, 50)})
        mine = build(self.work / "mine", "my change", gpu=True)
        name, sha = versions.own_name(versions.packed(mine))
        label = f"own-{name}-{sha[:8]}"
        self.set("speeds.json", {f"{self.OLD}-pregpu": (1000, 50), label: (1000, 40)})
        text = self.run_it(self.OLD, str(mine), code=10, runs=3)
        self.assertRegex(text, r"Reply speed.*: v9\.1\.0 50\.\d .*, the own build (39|40)\.\d .*: 20 % slower, one session so far\.")
        self.assertEqual({r["engineVersion"] for r in self.records()}, {self.OLD, label})
        self.assertEqual(list(json.loads((self.work / "results/pins.json").read_text())["litert-lm"]), [label, f"{self.OLD}-pregpu"])
        os.utime(mine / "litert_lm_main", (1, 1))
        self.assertEqual(versions.own_name(versions.packed(mine)), (name, sha), "the same files have the same name")
        # an archive, and a build whose GPU part is compiled in: the release's build of that kind stands beside it
        plain, packed = build(self.work / "plain", "another change"), self.work / "plain.tar.gz"
        with tarfile.open(packed, "w:gz") as tar:
            tar.add(plain, "some-folder")
        name, sha = versions.own_name(packed.read_bytes())
        self.set("speeds.json", {self.OLD: (1000, 50), f"own-{name}-{sha[:8]}": (1000, 50)})
        with mock.patch.object(versions.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(packed.read_bytes())):
            text = self.run_it(self.OLD, "https://example.com/plain.tar.gz", "--results", str(self.work / "second"), runs=3)
        self.assertEqual(text.count(": no change of more than 5 %, one session so far."), 3)
        self.assertIn(f"engine-build={self.OLD} beside={self.OLD}\n", next((self.work / "second").glob("raw/*/list.cells")).read_text())

    def test_a_model_that_is_here_needs_no_hub(self):
        """A file of the Hub's cache is measured without the Hub's package; one that is not there names what to install, before any fetch."""
        sha = hashlib.sha256(b"weights").hexdigest()
        cache = self.work / "hf" / "hub" / "models--someone--tiny"
        for folder in ("blobs", "refs", "snapshots/abc"):
            (cache / folder).mkdir(parents=True)
        (cache / "blobs" / sha).write_text("weights")
        (cache / "refs" / "main").write_text("abc")
        (cache / "snapshots" / "abc" / FILE).symlink_to(f"../../blobs/{sha}")
        with mock.patch.dict(sys.modules, {"huggingface_hub": None}), mock.patch.dict(os.environ, {"HF_HOME": str(self.work / "hf")}):
            os.environ.pop("HF_HUB_CACHE", None)
            self.assertIn("pip install huggingface_hub, then the same command again", self.run_it(code=2, model="someone/other/" + FILE))
            self.assertFalse(self.bin.exists())
            text = self.run_it(code=0, runs=3, model="someone/tiny/" + FILE)
        self.assertIn(f"The model {FILE}: copied to the phone", text)
        self.assertEqual({(r["model"]["id"], r["model"]["sha256"]) for r in self.records()}, {("someone/tiny", sha)})

    def test_an_own_build_that_is_none(self):
        """What cannot run is refused before anything is fetched, and leaves nothing behind. The one program that is started is enough."""
        import pins_add
        pointers = {"litert_lm_advanced_main": b"x", "liba.so": pins_add.LFS_POINTER + b" more"}
        for name, files, said in (("empty", {}, "has no litert_lm_advanced_main. A build of your own is the folder with that program"),
                                  ("main-only", {"litert_lm_main": b"x", "liba.so": b"x"}, "has no litert_lm_advanced_main"),
                                  ("pointers", pointers, "git-lfs has not fetched liba.so")):
            folder = self.work / name
            folder.mkdir()
            for file, data in files.items():
                (folder / file).write_bytes(data)
            for more in ((), ("--dry-run",)):
                with self.subTest(name=name, more=more):
                    self.assertIn(said, self.run_it(self.OLD, str(folder), *more, code=2))
        build(self.work / "above" / "build", "a build one folder further down")
        self.assertIn("has no litert_lm_advanced_main", self.run_it(self.OLD, str(self.work / "above"), code=2))
        self.assertIn("is no folder and no .tar.gz, or is damaged", self.run_it(self.OLD, str(self.work / FILE), code=2))
        self.assertFalse(self.bin.exists())
        self.untouched()
        alone = self.work / "alone"
        alone.mkdir()
        (alone / "litert_lm_advanced_main").write_text("what one build target gives")
        label, entry = versions.own_build(str(alone))
        self.assertEqual((sorted(k for k in entry if k.endswith("_sha256")), entry["so_files"]), (["litert_lm_advanced_main_sha256"], {}))
        self.assertIsNone(run_cell.side_build_problem(versions.host_build("litert-lm", label), {"litert-lm": {label: entry}}))

    def test_an_own_build_with_the_files_of_a_release(self):
        pins, copy = {}, build(self.work / "copy", self.NEW)
        entry = release.build_entry("v8.0.0", str(copy))
        real = run_cell.load_pins
        with mock.patch.object(run_cell, "load_pins", lambda *a: {**real(*a), "litert-lm": {**real(*a)["litert-lm"], "v8.0.0": entry, **pins}}):
            text = self.run_it(self.OLD, str(copy), code=2)
        self.assertIn("holds the files of LiteRT-LM v8.0.0: to compare that release, give its version", text)
        self.untouched()

    # ---------------------------------------------------------------- what goes wrong

    def test_the_cable_goes(self):
        self.set("lost_after", 7)
        self.speeds(**{self.OLD: (1000, 50), self.NEW: (1000, 40)})
        text = self.run_it(code=1)
        self.assertIn("Ended before its time: the phone was lost: check the cable. 6 of 10 launches are measured and kept.", text)
        self.assertRegex(text, r"Reply speed.*3 runs.*3 runs\): 20 % slower, one session so far\.")
        self.assertEqual(len(self.records()), 6, "the seventh ended without the phone")
        self.a_day_earlier()
        self.set("launches", 0)
        self.set("lost_after", 3)
        text = self.run_it(code=1)
        self.assertIn("2 of 10 launches are measured and kept", text)
        self.assertRegex(text, r"Reply speed.*3 runs.*3 runs\): 20 % slower, one session so far \(measured on \d+ \w+ \d{4}; this run has too few\)\.")
        self.assertRegex(text, r"What to do now: to confirm it on a second night, the same command again\.\n")

    def test_the_phone_stays_warm(self):
        self.set("hot", 1)
        with mock.patch.dict(os.environ, {"THERMAL_WAIT": "0"}):       # the runner looks every 30 s, however short the wait is
            text = self.run_it(code=1)
        self.assertIn("Ended before its time: the phone stayed too warm", text)
        self.assertEqual(text.count("still warm after the wait"), 4)
        self.assertEqual((len(self.records()), "4 of 10 launches are measured and kept" in text), (4, True))
        self.assertEqual(text.count("cannot tell: fewer than 3 counted runs"), 3)
        self.assertIn("What to do now: the same command again. A verdict needs three counted runs", text)

    def test_a_person_stops_it(self):
        """Ctrl-C during the fourth launch: three are kept, and the program that still ran on the phone is ended."""
        seen = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, seen)

        def stop():
            while len(list((self.work / "results").glob("raw/*/app-path-android/*.json"))) < 3:     # counted, not read: one may be half written
                time.sleep(0.05)
            self.set("slow", 60)
            while not (self.state / "running").exists():
                time.sleep(0.05)
            os.kill(os.getpid(), signal.SIGINT)
        threading.Thread(target=stop, daemon=True).start()
        text = self.run_it(code=130)
        done = len(self.records())
        self.assertIn(f"Ended before its time: you stopped it. {done} of 10 launches are measured and kept.", text)
        self.assertGreaterEqual(done, 3)
        self.assertEqual((self.state / "killed").read_text(), "kill -9 4711")
        self.assertFalse((self.state / "running").exists())

    def test_a_version_that_does_not_start(self):
        self.set("broken", [f"{self.NEW}-pregpu"])
        text = self.run_it(code=1)
        self.assertRegex(text, r"Ended before its time: v9\.2\.0 gave no number in its first 3 launches\. The last one said: Segmentation fault \(the "
                               r"whole text: \S+\.log\)\. [34] of 10 launches")
        self.assertIn("of 10  v9.2.0: no number\n", text)
        self.assertRegex(text, r"Reply speed.*: no verdict, v9\.2\.0 gave no number that counts\.")
        self.assertRegex(text, r"1 sent row gave no number\. LiteRT-LM v9\.2\.0 with tiny-[0-9a-f]{8} on the FakePhone, GPU: the runtime stopped with an error \(exit code 139\)\.")

    def test_another_build_under_the_name_stays(self):
        there = self.state / "dev/engines" / f"{self.NEW}-pregpu"
        there.mkdir(parents=True)
        (there / "litert_lm_advanced_main").write_text("somebody's own")
        text = self.run_it(code=2)
        self.assertIn(f"adb -s FAKESELF shell rm -rf /data/local/tmp/llmbench/engines/{self.NEW}-pregpu, then the same command again", text)
        self.assertEqual([p.name for p in there.iterdir()], ["litert_lm_advanced_main"])
        self.assertEqual(self.sittings(), [])

    def test_another_build_in_the_folder_here(self):
        """A folder of android/bin whose files are not the published ones, or of which nobody can tell, is refused before anything is sent,
        and stays as it is."""
        listed, wrong = "v0.20.2-pregpu", "a build of the day before"
        self.assertIn(listed, run_cell.load_pins()["litert-lm"])
        for name in ("v0.20.2", "v0.21.0"):
            self.publish(name, "pregpu")
        (self.work / "index.json").write_text(json.dumps(self.index))
        for name in (f"{self.NEW}-pregpu", "v0.21.0-pregpu", listed):
            here = self.bin / name
            here.mkdir(parents=True)
            for file in ("litert_lm_main", "litert_lm_advanced_main", "libLiteRtClGlAccelerator.so"):
                (here / file).write_text(wrong)
        self.assertIn(f"{self.bin}/{self.NEW}-pregpu was not fetched by this repository, and nothing here tells whether it is the published "
                      f"{self.NEW}-pregpu: move that folder away, then the same command again", self.run_it(code=2))
        self.assertRegex(self.run_it("v0.20.2", "v0.21.0", code=2), rf"{self.bin}/{listed} is not the published {listed} "
                         r"\(.*litert_lm_advanced_main differs from android/engine-pins\.json.*\): move that folder away, then the same command again")
        self.assertEqual((here / "litert_lm_advanced_main").read_text(), wrong)
        self.untouched()

    def test_the_phone_is_in_use(self):
        import fcntl
        with open(self.work / "edge-llm-bench-android-FAKESELF.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("A benchmark is running on the phone FAKESELF: wait until it ends. Then the same command again", self.run_it(code=2))
        self.assertEqual(self.sittings(), [])

    def test_which_phone(self):
        self.set("phones", [])
        self.assertIn("No phone is attached", self.run_it(code=2))
        self.set("phones", ["FAKESELF", "TWO"])
        self.assertRegex(self.run_it(code=2), r"2 phones are attached: FAKESELF \(FakePhone\), TWO \(FakePhone\)\. Name one: "
                                              r"\./bench versions v9\.1\.0 v9\.2\.0 --model \S+ .*--device FAKESELF\n")
        self.assertIn("No phone THREE is attached (attached: FAKESELF, TWO). Give one of them to --device, or leave it out",
                      self.run_it(self.OLD, self.NEW, "--device", "THREE", code=2))
        (self.work / "device_ids.json").write_text('{"mine": {"serial": "FAKESELF"}}')
        self.assertEqual(versions.phone("mine", ""), ("FAKESELF", "FakePhone"))

    # ---------------------------------------------------------------- before anything is fetched

    def untouched(self):
        self.assertFalse((self.state / "push_log").exists())
        self.assertEqual(self.sittings(), [])

    def test_what_is_refused(self):
        model = str(self.work / FILE)
        for words, said in (((self.NEW, self.OLD), f"the older one comes first, ./bench versions {self.OLD} {self.NEW} --model {model}"),
                            ((self.OLD, "9.1.0"), "the same version as 9.1.0: give two different ones"),
                            (("v7.0.0", self.NEW), "v7.0.0 has no published Android build. There are v9.1.0, v9.2.0."),
                            (("./mine", self.NEW), "A build of your own goes in place of NEW: ./bench versions v0.21.0 ./mine --model"),
                            ((self.OLD, "./nowhere"), "./nowhere: no such file, and no release. NEW is a release"),
                            (("b1", self.NEW), "give two versions of one engine"), (("b1", str(self.work)), "can be a LiteRT-LM one only"),
                            ((self.OLD, self.NEW, "--engine", "llama.cpp"), "leave --engine out")):
            with self.subTest(words=words):
                self.assertIn(said, self.run_it(*words, code=2))
        for model, said in (("no-such-model", "not in the list of models"), ("a/b/c.gguf", "LiteRT-LM needs a .litertlm file"),
                            ("qwen3-0.8b", "The nearest names: qwen3.5-0.8b")):
            with self.subTest(model=model):
                self.assertIn(said, self.run_it(code=2, model=model))
        self.assertIn("--runs 2: the rule needs 3 counted runs", self.run_it(code=2, runs=2))
        self.untouched()

    def test_dry_run(self):
        """No phone, no download; the list is one that ./bench matrix takes, and its two lines differ in the build only."""
        import validate_cells
        self.served.clear()
        self.set("phones", [])
        text = self.run_it(self.OLD, self.NEW, "--dry-run")
        self.assertIn(f"litert-lm-{self.OLD}-pregpu-android-arm64.tar.gz, ", text)
        self.assertRegex(text, r"10 launches, 5 of each version, in turns, 0 s rest between two: about \d+ minutes?")
        self.assertRegex(text, rf"Nothing was fetched\. To measure it: \./bench versions {self.OLD} {self.NEW} --model \S+ --runs 5 --rest 0 --results \S+\n$")
        lines = [line.strip() for line in text.splitlines() if line.startswith("  android ")]
        self.assertEqual(lines[0].replace(self.OLD, self.NEW), lines[1])
        (self.work / "a.cells").write_text("\n".join(lines))
        errors, _ = validate_cells.validate_file(str(self.work / "a.cells"))
        self.assertEqual([e for e in errors if "no litert-lm entry" not in e and "engine-pins" not in e], [])
        self.assertIn("own-", self.run_it(self.OLD, str(build(self.work / "mine", "my change")), "--dry-run"))
        self.assertIn("own-ITS-SHA256", self.run_it(self.OLD, "https://example.com/a.tar.gz", "--dry-run"))
        self.assertFalse(self.bin.exists())
        self.untouched()

    def test_the_file_of_a_listed_model(self):
        for name in ("qwen3-0.6b", "Qwen/Qwen3-0.6B", "litert-community/Qwen3-0.6B", "litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"):
            model_id, file, size = versions.model(name, "litert-lm", "gpu")
            self.assertEqual((model_id, file, size > 10 ** 8), ("litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", True), name)
        folders = set()
        for name in ("LiquidAI/LFM2.5-230M-GGUF/LFM2.5-230M-Q4_0.gguf", "unsloth/LFM2.5-230M-GGUF/LFM2.5-230M-Q4_0.gguf"):
            model_id, file, _ = versions.model(name, "llama.cpp", "cpu")
            folders.add(versions.results_name("Pixel", "serial", "llama.cpp", "cpu", "b1", "b2", model_id, file))
        self.assertEqual(len(folders), 2, "one file name in two repositories is two models")
        self.assertEqual(versions.model("unsloth/Qwen3-0.6B-GGUF", "llama.cpp", "cpu")[0], "unsloth/Qwen3-0.6B-GGUF")


if __name__ == "__main__":
    unittest.main()
