#!/usr/bin/env python3
"""A weekly comparison with the Android runner's saved engine output and a phone in a temporary folder."""
import fcntl
import hashlib
import json
import os
import py_compile
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import settings
import this_phone
import android
import bench_setup
import release
import run_campaign
import run_cell

with patch.dict(os.environ):
    import selftest

ROOT = Path(settings.ROOT)
ROW = ("android litert-lm org/Tiny native-benchmark-1024x256 backend=cpu regime=warm "
       "file=tiny.litertlm context-tokens=2048 runs=2 cooldown=0 turns=tiny")


class StandIn(unittest.TestCase):
    def setUp(self):
        tmp, state, dev, raw, env, _, model, _ = selftest.phone(False)
        self.addCleanup(shutil.rmtree, tmp)
        self.top, self.state, self.dev, self.raw = map(Path, (tmp, state, dev, raw))
        self.env = dict(env, BENCH_LOCK_DIR=tmp, HOME=tmp, GATE_RETRY="0", CAMPAIGN="test")
        if "PYTHONPYCACHEPREFIX" not in os.environ:
            self.env.pop("PYTHONPYCACHEPREFIX", None)
        self.cells = self.top / "list.cells"
        self.cells.write_text(ROW + "\n")
        self.files = self.top / "list.files.json"
        self.files.write_text(json.dumps({"org/Tiny": {"tiny.litertlm": {
            "local": model, "sha256": run_cell.sha256_file(model), "bytes": Path(model).stat().st_size}}}))


class Phone(StandIn):
    def test_the_runner_keeps_the_lock_and_the_listed_file(self):
        with (self.top / "edge-llm-bench-android-FAKESELF.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ran = subprocess.run([sys.executable, run_campaign.__file__, self.cells, "--week-files", self.files,
                                  "--lock-fd", str(lock.fileno())], env=self.env, pass_fds=(lock.fileno(),),
                                 text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(ran.returncode, 0, ran.stdout)
        record = json.loads(next(self.raw.rglob("*.json")).read_text())
        self.assertEqual(record["model"]["sha256"], run_cell.sha256_file(self.top / "fake_model.litertlm"))
        self.assertNotIn("serialSha256", record["device"])


# Keep the Android runner's engine consoles, file markers and probes. Add USB,
# the storage and memory readings, and a way to interrupt a running engine.
USB = r'''
driver = main


def main(args):
    if args == ["devices"]:
        print("List of devices attached")
        print(os.environ.get("PHONES", "FAKESELF device"))
        return 0
    if args[:2] == ["-s", "FAKESELF"] and args[2] == "shell":
        cmd = " ".join(args[3:])
        if cmd.startswith("settings ") and not cmd.startswith("settings get"):
            open(STATE + "/changed", "w").write(cmd)
            return 0
        if cmd == "cat /proc/meminfo":
            print("MemTotal: 8000000 kB")
        elif cmd.startswith("dumpsys SurfaceFlinger"):
            print(os.environ.get("GPU", "GLES: Mali"))
        elif cmd.startswith("df -k"):
            short = os.environ.get("SMALL") and os.path.exists(mp(DEV + "/models/org_Tiny_tiny.litertlm"))
            print("disk 100000000 90000000", 10000000 if short else 80000000, "10% /data")
        elif cmd == "dumpsys battery" and os.environ.get("FLAT"):
            print("level: 4\nstatus: 4\nUSB powered: true")
        elif cmd == "dumpsys thermalservice" and os.environ.get("HOT"):
            print("Thermal Status: 4")
        elif cmd.startswith("cd ") and "&& sha256sum " in cmd:
            for name in cmd.split("&& sha256sum ")[1].split()[:-3]:
                p = mp(cmd.split()[1] + "/" + name)
                if os.path.isfile(p):
                    data = open(p, "rb").read()
                    print(data[7:].decode() if data.startswith(b"sha256=") else hashlib.sha256(data).hexdigest(), name)
        elif cmd.startswith("cat ") and ".setup-" in cmd:
            return 0
        elif "===ENGINE_OUTPUT===" in cmd:
            with open(STATE + "/starts", "a") as out:
                print("other" if "org_Other" in cmd else "tiny", file=out)
            if os.environ.get("STOP") and "org_Other" in cmd:
                import time
                time.sleep(60)
            return driver(args)
        else:
            return driver(args)
        return 0
    return driver(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''
LLAMA = ("android llama.cpp org/Tiny-GGUF native-benchmark-1024x256 file=tiny.gguf "
         "context-tokens=2048 runs=1 cooldown=0 turns=tiny")


class Week(StandIn):
    def setUp(self):
        super().setUp()
        body = self.top / "fake_adb.py"
        body.write_text(body.read_text().split('if __name__ == "__main__":')[0] + USB)
        py_compile.compile(str(body), str(body) + "c", doraise=True)
        self.env.update(BENCH_RELEASES_INDEX=str(ROOT / "releases/index.json"), BENCH_ANDROID_BIN_DIR=str(self.top / "builds"))
        for k in ("BENCH_RAW_ROOT", "BENCH_ANDROID_SERIAL", "BENCH_CLOUD_PROJECT", "BENCH_CLOUD_BUCKET", "GITHUB_EVENT_NAME",
                  "EDGE_LLM_BENCH_SCHEDULED", "BENCH_TEST_LOCK_DIR"):
            self.env.pop(k, None)
        self.results = self.top / "cloud-week-results"
        self.config = self.top / settings.FILE
        self.options = {"devices": ["this-phone"], "lists": {"this-phone": str(self.cells)}, "new_releases": False}
        self.cells.write_text("\n".join([ROW, LLAMA, ROW.replace("Tiny", "Other").replace("tiny", "other")]) + "\n")
        listed = {}
        cache = self.top / ".cache/edge-llm-bench/this-phone"
        cache.mkdir(parents=True)
        for row in self.cells.read_text().splitlines():
            repo, file = this_phone.key(row)
            digest = hashlib.sha256(file.encode()).hexdigest()
            (cache / digest).write_text(file)
            listed[repo] = {file: {"bytes": len(file), "sha256": digest, "revision": "a" * 40}}
        self.files.write_text(json.dumps(listed))
        for build in bench_setup.android_builds(ROOT, ""):
            for name, sha in build.files.items():
                target = Path(build.phone_dir.replace(run_cell.DEV_DIR, str(self.dev))) / name
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_text("sha256=" + sha)

    def start(self, *args, **env):
        if self.options is not None:
            self.config.write_text(json.dumps(self.options))
        return subprocess.Popen([sys.executable, ROOT / "bench", "cloud-week", *args], cwd=self.top, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(self.env, **env))

    def week(self, *args, **env):
        proc = self.start(*args, **env)
        text = proc.communicate(timeout=90)[0]
        self.assertEqual(proc.returncode, 0, text)
        self.assertNotIn("FAKESELF", text)
        return text

    def doc(self):
        return json.loads(next(self.results.glob("raw/*/SESSION.json")).read_text())

    def test_two_models_and_the_page(self):
        text = self.week(SMALL="1")
        self.assertIn("complete", text)
        for step in ("litert-lm/cpu org/Tiny", "llama.cpp org/", "round 1/"):
            self.assertRegex(text, rf"(?m)^\d\d:\d\d:\d\d   {step}")
        doc = self.doc()
        self.assertEqual(doc["device_name"], "FakePhone FakeSoC")
        self.assertEqual(doc["device"], "this-phone")
        self.assertEqual(doc["rows_with_records"], 3)
        self.assertEqual([j["name"] for j in doc["jobs"]], ["tiny", "other"])
        self.assertFalse((self.dev / "models/org_Tiny_tiny.litertlm").exists())
        self.assertIn("FakePhone", (self.results / "page/index.html").read_text())
        self.assertIn("FakePhone", (self.results / "page/digest.txt").read_text())
        self.assertIn("nothing due", self.week())
        file = next(self.results.glob("raw/*/app-path-android/*.json"))
        record = json.loads(file.read_text())
        record["device"]["ddp"] = {"deviceId": "rented"}
        rented = this_phone.android.build_summary.device_row(str(file), record, {}, campaign="rented")
        self.assertEqual(rented["device"], doc["device_identifier"] + " (DDP rented)")
        self.assertIn("llama.cpp", next(self.results.glob("raw/*/runner.log")).read_text())
        self.assertIn("FakePhone", (self.results / "summary/device-runs.csv").read_text())
        for file in self.results.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"FAKESELF", file.read_bytes(), str(file))

    def test_a_cut_while_copying_leaves_only_whole_models(self):
        folder = self.top / "app-path-android"
        folder.mkdir()
        record = folder / "one.json"
        pending = self.top / ".pending"
        for done in (True, False):
            record.write_text("{}")
            pending.write_text(json.dumps({"name": "tiny", "files": [record.name]}))
            this_phone.finish_copy(self.top, [{"name": "tiny"}] if done else [])
            self.assertEqual(record.exists(), done)
            self.assertFalse(pending.exists())

    def test_a_cut_costs_only_the_unfinished_model(self):
        proc = self.start(STOP="1")
        try:
            for _ in range(600):
                path = self.state / "starts"
                if proc.poll() is not None or path.exists() and "other" in path.read_text():
                    break
                time.sleep(0.1)
            proc.terminate()
            text = proc.communicate(timeout=20)[0]
            self.assertIn("cut off", text)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        self.assertFalse((self.state / "changed").exists())
        self.assertEqual(len(self.doc()["jobs"]), 1)
        self.assertIn("stopped", self.doc()["rows_without_number"][0]["reason"])
        before = path.read_text().splitlines()
        self.assertEqual(before[-1], "other")
        self.assertIn("open: 1 rows", self.week(FLAT="1"))
        self.assertIn("complete", self.week())
        self.assertEqual(path.read_text().splitlines(), before + ["other", "other"])
        self.assertEqual(len(self.doc()["jobs"]), 2)

    def test_a_phone_that_cannot_start(self):
        for env, why in (({"PHONES": ""}, "attached"), ({"PHONES": "FAKESELF unauthorized"}, "allow USB debugging"),
                         ({"PHONES": "FAKESELF device\nSECOND device"}, "this-phone.serial"),
                         ({"HOT": "1", "THERMAL_WAIT": "1"}, "too hot"), ({"FLAT": "1"}, "low and not charging")):
            with self.subTest(why=why):
                text = self.week(**env)
                self.assertIn("partial", text)
                self.assertIn(why, text)
                self.assertIn("open: 3 rows" if "HOT" in env or "FLAT" in env else "goes on at the next call", text)
        with (self.top / "edge-llm-bench-android-FAKESELF.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("benchmark is running", self.week())
        self.assertFalse((self.state / "starts").exists())
        self.assertFalse(list(self.results.glob("raw/*/runner.log")))
        self.assertEqual(len(list(self.results.glob("state/*/claim.json"))), 1)

    def test_a_missing_pin_takes_its_twin(self):
        from unittest.mock import Mock
        ctx = Mock(settings={"this-phone": {"hours": 1, "start": "00:00", "end_by": "01:00"}, "gpu_memory": False}, scheduled=False)
        ctx.folder.return_value = self.top / "run"
        ctx.stopped.return_value = False
        rows = [r for pin, tag in ((LLAMA, "b99999"), (ROW, "v9.1.0"))
                for r in (pin + f" engine-build={tag} beside={tag}", pin)]
        planned = dict(parts=[dict(rows=rows, name="tiny")], model="FakePhone", skips=[], extra_pins={},
                       listed=json.loads(self.files.read_text()))
        missing = {LLAMA: "llama-bench", ROW: "litert_lm_advanced_main"}
        with patch.dict(os.environ, self.env), patch.object(this_phone, "serial_of", return_value="FAKESELF"), \
                patch.object(this_phone, "shell", return_value="FakePhone"), patch.object(run_campaign, "low_battery", return_value=False), \
                patch.object(run_campaign, "wait_nominal"), patch.object(this_phone, "install", return_value=missing), \
                patch.object(this_phone, "make_room"), patch.object(this_phone, "measure", return_value={"missing": []}) as measure, \
                patch.object(this_phone, "save", return_value={"open": False}) as save:
            this_phone.run(ctx, planned)
            measure.assert_not_called()
            chat = LLAMA.replace("native-benchmark-1024x256", "short-chat")
            keep = [chat, chat + " engine-build=b99999 beside=b99999"]
            planned["parts"][0]["rows"] = rows + keep
            this_phone.run(ctx, planned)
            self.assertEqual(measure.call_args.args[2]["rows"], keep)
        self.assertEqual({m["row"]: m["reason"] for m in save.call_args.args[4][0]["missing"]},
                         {r: missing[pin] + " is missing" for pin in missing for r in rows if r.startswith(pin)})

    def test_a_release_runs_beside_the_pin(self):
        import fake_cloud
        import test_week
        self.fake = fake_cloud.Fake(self.top / "release", serve=False)
        tag = "v0.22.0"
        test_week.WeekTest.index(self, [tag])
        for label in (tag, tag + "-pregpu"):
            folder = self.fake.litert(label, 100, 10, pinned=False)
            shutil.copytree(folder, self.dev / "engines" / label)
        self.cells.write_text(ROW + "\n")
        self.options["new_releases"] = True
        self.env.update(BENCH_RELEASES_INDEX=self.fake.index, BENCH_ANDROID_BIN_DIR=str(self.fake.bin))
        self.assertIn("complete", self.week())
        doc = self.doc()
        self.assertEqual(doc["beside"], {"litert-lm": tag})
        self.assertEqual(doc["engines"]["litert-lm"], [run_cell.load_pins()["android_pins"]["litert-lm"], tag])
        self.assertIn("beside=" + tag, doc["jobs"][0]["rows"][1])

    def test_the_schedule_uses_the_phones_hours(self):
        import schedule
        self.options["this-phone"] = {"start": "03:12", "end_by": "03:13"}
        self.config.write_text(json.dumps(self.options))
        self.assertEqual(schedule.start_of(self.config), (3, 12))
        if time.strftime("%H:%M") == "03:12":
            self.options["this-phone"] = {"start": "04:12", "end_by": "04:13"}
        self.assertIn("measures from", self.week(EDGE_LLM_BENCH_SCHEDULED="1"))
        self.assertFalse((self.state / "starts").exists())

    def test_fetch_checks_the_download_without_a_phone(self):
        import io
        import week
        self.cells.write_text(ROW + "\n")
        self.config.write_text(json.dumps(self.options))
        cache = self.top / ".cache/edge-llm-bench/this-phone"
        target = cache / hashlib.sha256(b"tiny.litertlm").hexdigest()
        target.unlink()
        with patch.dict(os.environ, dict(self.env, PHONES=""), clear=True), \
                patch.object(this_phone.files, "ask", return_value=io.BytesIO(b"tiny.litertlm")), \
                patch.object(bench_setup, "host_folder") as build:
            self.assertEqual(week.main(["--settings", str(self.config), "--fetch"]), 0)
        self.assertEqual(target.read_bytes(), b"tiny.litertlm")
        self.assertEqual(build.call_count, 1)
        self.assertFalse((self.state / "starts").exists())

    def test_another_build_stays(self):
        tool = self.dev / "llama-cli"
        tool.write_text("another build")
        self.assertIn("./bench setup android --replace", self.week())
        self.assertEqual(tool.read_text(), "another build")
        self.assertFalse((self.state / "starts").exists())

    def test_the_first_list_with_and_without_a_phone(self):
        args = "--first", "--device", "this-phone", "--dry-run"
        self.options = None
        self.assertIn("partial", self.week(*args[:-1], PHONES=""))
        text = self.week(*args, PHONES="")
        self.assertIn("No phone is attached", text)
        self.assertIn("Qwen3.5", text)
        self.assertIn("Adreno GPUs only", self.week(*args))
        text = self.week(*args, GPU="GLES: Adreno")
        self.assertNotIn("left out", text)
        self.assertEqual(text.count("-snapdragon"), 2)
        self.options = {"this-phone": {"memory_share": 0.01, "serial": "FAKESELF"}}
        self.assertIn("too large", self.week(*args, PHONES="FAKESELF device\nSECOND device"))

    def test_the_week_uses_the_android_order_and_count(self):
        self.options = {"devices": ["this-phone"], "new_releases": False, "models": {"android": 1}}
        path = ROOT / settings.LISTS["android"]

        def listed(executorch):     # the rows of the day's list, in the order that the week takes them
            return [row for row in release.taken_first(path, android.rows_of(path, executorch)) if not release.is_second(row)]

        def models(rows):
            return list(dict.fromkeys(release.label_of(row.strip()) for row in rows if row.strip().startswith("android ")))
        self.assertEqual(models(self.week("--dry-run").splitlines()), models(listed(False))[:1])
        names, third = models(listed(True)), models(row for row in listed(True) if row.startswith("android executorch "))
        if not third:       # every model with an ExecuTorch file can be stopped
            return
        count = 1 + names.index(third[0])
        self.options.update(models=count, executorch=True)
        text = self.week("--dry-run")
        self.assertIn("android executorch", text)
        self.assertLessEqual(set(models(text.splitlines())), set(names[:count]))


if __name__ == "__main__":
    unittest.main()
