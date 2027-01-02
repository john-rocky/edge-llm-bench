#!/usr/bin/env python3
"""The iPhones of ./bench cloud-week against stand-ins: a phone that installs and starts the made-up apps of a job, and the
cloud of fake_cloud.py. No account, no network, no Mac.

    python3 scripts/cloud_week/test_iphone.py [-k name]
"""
import csv
import io
import json
import os
from pathlib import Path
import plistlib
import re
import sys
import tempfile
import time
import types
import unittest
import uuid
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/cloud_week"), str(ROOT / "ios/ddp")]
import cloud
import fake_cloud
import iphone
import session
import settings
from test_published_app import index_of, make_bundle
import test_week

PHONE = "iphone16pro-18-3"
SAID = "On-device AI means that the phone runs the model by itself: your words stay on it, and it works offline."
QWEN = {"litert-lm": "litert-community/Qwen3-1.7B", "llama.cpp": "mlboydaisuke/edge-llm-bench-files/Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf",
        "mlx-swift": "Qwen/Qwen3-1.7B-MLX-4bit"}
FILES = {"litert-community/Qwen3-1.7B": ["Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"],
         "mlboydaisuke/edge-llm-bench-files": ["Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf"],
         "Qwen/Qwen3-1.7B-MLX-4bit": ["config.json", "model.safetensors"]}
BITS = {"litert-lm": "INT4 (dynamic, block-32 weights, FP32 act; GPU-graph build)", "llama.cpp": "body Q4_0; embedding Q4_0; head Q4_0",
        "mlx-swift": "body 4-bit group 128; embedding 4-bit group 128"}       # as the apps write them
TEXT = "ios {0} {1} short-chat runs=2 context-tokens=2048 turns=qwen"
FORCED = "ios {0} {1} native-benchmark-1024x256 runs=2 cool-wait=30 context-tokens=2048 turns=qwen"


class Phones(fake_cloud.Fake):
    """An iPhone beside the Android phones. crash = {a runtime or the number of a launch: "", "memory" or "says why"}: that app ends
    before its first run. warm = the runtimes whose runs start on a warm phone. damage = {the end of a file's name: what the platform
    copies back in its place, made from the record}. slower = {a version, or "next" for each start after the one before it: its part of the speed}.
    again = the numbers of the launches that do the work of the launch before them once more."""
    crash, warm, damage, slower, again = {}, (), {}, {}, ()

    def phone(self, key, job):
        if "iosXcTest" not in job["action"]:
            return super().phone(key, job)

        def data(one):
            return self.objects[one["gcsInputFile"]["path"].split("/", 3)[3]]
        push, pull = (action[name] for action, name in zip(job["allocationConfig"]["deviceConfigs"][0]["actions"],
                                                           ("iosPushFiles", "iosPullFiles")))
        assert len(push["fileConfigs"]) <= 50
        documents = {(f["bundleId"], f["destinationPath"]): data(f["sourceFile"]) for f in push["fileConfigs"]}
        assert {p["devicePath"] for p in pull["paths"]} == {"/Documents/results", "/Documents/out"}
        base = f"automation/sessions/{key}/{job['displayName']}/execution-000"
        log, bundles, there = ["Dec 23 kernel: iPhone SERIAL-OF-THE-PHONE starts"], set(), {}
        installed = set()        # the lab installs each app folder only once per job
        with zipfile.ZipFile(io.BytesIO(data(job["action"]["iosXcTest"]["testsZip"]))) as z:
            manifest = plistlib.loads(z.read(next(n for n in z.namelist() if n.endswith(".xctestrun"))))
            for n, target in enumerate(manifest["TestConfigurations"][0]["TestTargets"]):
                app = target["TestHostPath"].replace("__TESTROOT__/", "")
                z.getinfo(f"{app}/_CodeSignature/CodeResources")        # an app without a signature is refused
                if app not in installed:
                    files = {i.filename[len(app) + 1:]: i for i in z.infolist() if i.filename.startswith(f"{app}/")}
                    there = self.install(files, z, there)
                    installed.add(app)
                bundles.add(plistlib.loads(there["Info.plist"][2])["CFBundleIdentifier"])
                assert len(bundles) == 1, "another bundle id is another folder on the phone"
                if n not in self.again:
                    given = target["TestingEnvironmentVariables"]
                self.launch(json.loads(given["YARDSTICK_DDP_ARGS"]), json.loads(there["engine-pins.json"][2]), documents,
                            f"{base}/artifacts", n, given["YARDSTICK_DDP_LAUNCH"], log)
        self.objects[f"{base}/system.log"] = "\n".join(log).encode()
        self.objects[f"{base}/BenchmarkAppDDP-2026-12-23.ips"] = b'{"crashReporterKey": "SERIAL-OF-THE-PHONE"}'

    @staticmethod
    def install(files, z, there):
        """The app over the one that is there, {name: (size, date, bytes)}: a file of the same size and date is left as it is."""
        return {name: there[name] if there.get(name, ())[:2] == (i.file_size, i.date_time) else (i.file_size, i.date_time, z.read(i))
                for name, i in files.items()}

    def launch(self, words, pins, documents, out, n, name, log):
        """One start of a published app: a record per run, in the app's own form."""
        said = dict(zip(words, words[1:]))
        runtime, model, task = said["--runtime"], said["--model-id"], said["--task"]
        assert any(path.startswith(f"/Documents/models/{runtime}/") for _, path in documents), "no model file on the phone"
        done = {f"{name}.console.txt": "YARDSTICK_NOTE made up", f"{name}.thermal_gate.txt": "waited_s=90\nstate=nominal\ntimed_out=0\n"}
        crash = self.crash.get(n, self.crash.get(runtime))
        if pins["engine"] != iphone.published_app.ENGINES[runtime]:
            done = {f"{name}.yardstick.done": "2", f"{name}.console.txt": f"YARDSTICK_FATAL runtime={runtime} not_available"}
        elif crash is not None:
            if crash == "memory":
                log.append("Dec 23 kernel: memorystatus: BenchmarkAppDDP [77] exceeded mem limit: ActiveHard 3376 MB (fatal)")
            elif crash == "says why":
                done = {f"{name}.yardstick.done": "8", f"{name}.console.txt": "x\nYARDSTICK_FATAL model_file_missing path=Documents/a"}
        else:
            version = pins["version"]
            done[f"{name}.yardstick.done"] = "0"
            label = runtime + ("-cpu" if said.get("--litert-backend") == "cpu" else "")
            day, part = time.strftime("%Y-%m-%d", time.gmtime(1798000000 + self.ahead)), self.slower.get("next", 1) ** n * self.slower.get(version, 1)
            for run in range(int(said["--runs"])):
                record = {
                    "id": str(uuid.uuid4()), "schemaVersion": 1, "runtime": label, "engineVersion": version, "task": task,
                    "timestamp": f"{day}T03:{n:02d}:{run:02d}Z",
                    "model": {"id": model, "hfRepoId": "/".join(model.split("/")[:2]), "quantization": BITS[runtime]},
                    "device": {"modelIdentifier": "iPhone17,1", "systemVersion": "18.3.2"}, "conditions": {"run": run + 1},
                    "metrics": {"coldRun": run == 0, "initialThermalState": "fair" if runtime in self.warm else "nominal",
                                "contextTokensConfigured": int(said["--context-tokens"]), "promptTokenCount": 1024, "generatedTokenCount": 256,
                                "promptTokensPerSecond": (1234.5 + n) * part, "decodeTokensPerSecond": (67.25 + n) * part, "firstTokenLatencyMS": 12.5}}
                if not task.startswith("native-"):
                    record["outputSample"] = SAID
                elif said.get("--native-prompt") == "text":
                    record["conditions"]["nativePrompt"] = "text"
                file = f"{label}_{model.replace('/', '_')}_{task}_{n}-{run}.json"
                done[file] = next((change for end, change in self.damage.items() if file.endswith(end)), json.dumps)(record)
        self.objects.update({f"{out}/{file}": text if isinstance(text, bytes) else text.encode() for file, text in done.items()})


class LaunchTest(unittest.TestCase):
    def test_launches_that_the_lab_did_not_answer(self):
        launches = [{"row": name, "launch": name, "label": name, "model": "org/a", "task": "short-chat"}
                    for name in ("first", "middle", "last")]
        written = {"first": [], "middle": [{"timestamp": "2030-01-02T03:04:05Z"}], "last": []}
        old = "the app ended before its first run was over"
        lab = "the phone lab's test service did not answer when the app started. This row has no number this time"
        with tempfile.TemporaryDirectory() as temp:
            def reasons(*lines):
                Path(temp, "system.log").write_text("".join(f"{line} EDOServiceGenericException\n" for line in lines))
                return iphone.why_not({"launches": launches}, written, {}, {name: [""] for name, runs in written.items() if runs}, {}, Path(temp), "")
            self.assertEqual(reasons("BenchmarkAppDDP", "BenchmarkAppDDP"), {"first": lab, "middle": "", "last": lab})
            # one line and two silent launches: the log does not say which one it was. A line of another program does not count
            self.assertEqual(reasons("BenchmarkAppDDP", "Other[8]"), {"first": old, "middle": "", "last": old})
            written["first"] = [{"timestamp": "2030-01-02T03:03:05Z"}]
            self.assertEqual(reasons("BenchmarkAppDDP"), {"first": "", "middle": "", "last": lab})

    def test_mlx_step_of_the_list(self):
        source = ROOT / "matrices/ddp-iphone-first-v1.cells"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "my.cells"
            path.with_suffix(".files.json").write_bytes(source.with_suffix(".files.json").read_bytes())
            for suffix, step in (("", "package"), (" mlx-native-step=512", "512")):
                path.write_text(source.read_text().rstrip() + suffix + "\n")
                rows = iphone.rows(str(path))
                self.assertEqual([r["argv"].count("--mlx-native-step") for r in rows], [0, 0, 1])
                args = rows[-1]["argv"]
                self.assertEqual(args[args.index("--mlx-native-step") + 1], step)


class ExtraComparison(unittest.TestCase):
    def test_the_extra_release_alternates_and_yields_to_the_budget(self):
        old, new = "v0.21.0", "v0.22.0"
        row = {"runtime": "litert-lm", "row": "ios litert-lm a/b short-chat turns=x", "turns": "x", "argv": ["x"]}
        group, = iphone.jobs_of([row], old, new, {(row["row"], new)}, again={row["row"]: old})
        self.assertEqual([(one["release"], one["row"].split()[-1]) for one in group], [(new, "turns=x"), (old, "beside=v0.21.0")])
        self.assertEqual([[one["release"] for one in iphone.in_turns(group, first)] for first in (False, True)], [[old, new], [new, old]])
        self.assertEqual([one["release"] for one in iphone.that_run(group, beside=False)], [new])
        self.assertEqual(iphone.jobs_of([row], new, None, (), again={row["row"]: old})[0], [{**row, "release": new}], "the newer one is the pinned one by now")


class IphoneTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="iphone-week-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.fake = Phones(self.folder / "fake")
        self.addCleanup(self.fake.server.server_close)
        self.addCleanup(self.fake.server.shutdown)
        self.apps = self.folder / "apps"
        self.apps.mkdir()
        os.environ["BENCH_IOS_APPS_DIR"] = str(self.apps)
        self.publish({"v0.21.0": self.bundle("v0.21.0")})
        self.write([form.format(rt, model) for form in (TEXT, FORCED) for rt, model in QWEN.items()])
        self.settings()

    def bundle(self, version, **more):
        return make_bundle(self.apps, f"bundle-{version}", {
            "litert": version, "llamacpp": "b12986", "mlx": "0.33.0"}, **more)

    def publish(self, bundles):
        (self.fake.folder / "index.json").write_text(json.dumps(index_of(bundles)))

    def write(self, rows):
        (self.folder / "my.cells").write_text("\n".join(rows) + "\n")
        (self.folder / "my.files.json").write_text(json.dumps({
            repo: {name: self.fake.model(repo, name, f"{repo} {name}".encode()) for name in names} for repo, names in FILES.items()}))

    def settings(self, **more):
        (self.folder / "cloud-week.json").write_text(json.dumps({
            "project": "made-up-project", "bucket": "gs://made-up-bucket", "devices": [PHONE], "lists": {"iphone": "my.cells"},
            "new_models": False, "dollars_per_minute": settings.PRICE, **more}))

    def week(self, *arguments, code=0):
        got, text = self.fake.week(self.folder / "cloud-week.json", *arguments)
        self.assertEqual(got, code, text)
        self.assertNotRegex(text, r"made-up-(project|bucket)|1234\.5|67\.25", "a name of the account or a speed is in the log")
        return text

    def results(self):
        """(SESSION.json, {(runtime, task, engine): its records}) of the newest folder"""
        folder = sorted(self.folder.glob("cloud-week-results/raw/*-ios"))[-1]
        records = {}
        for path in sorted((folder / "app-path-ios").glob("*.json")):
            r = json.loads(path.read_text())
            records.setdefault((r["runtime"], r["task"], r["engineVersion"]), []).append(r)
        return json.loads((folder / "SESSION.json").read_text()), records

    # ------------------------------------------------------------ the week
    def test_three_runtimes_on_one_phone(self):
        text = self.week()
        self.assertEqual(len(self.fake.paid), 1, "one job, one phone")
        self.assertIn("run 0001: complete; 4.0 minutes, 0.33 of ", text)
        doc, records = self.results()
        self.assertEqual((doc["device_name"], doc["state"], doc["rows_with_records"], doc["rows_without_number"]),
                         ("iPhone 16 Pro", "complete", 6, []))
        self.assertEqual(doc["engines"], {"litert-lm": ["v0.21.0"], "llama.cpp": ["b12986"], "mlx": ["0.33.0"]})
        self.assertEqual((doc["pins"] or {}).get("commit"), (session.pins_now(0) or {}).get("commit"), "the version pins of the plan")
        self.assertEqual({key: len(found) for key, found in records.items()}, {
            (runtime, task, version): 2 for runtime, version in (("litert-lm", "v0.21.0"), ("llama.cpp", "b12986"), ("mlx-swift", "0.33.0"))
            for task in ("short-chat", "native-benchmark-1024x256")})
        chat, forced = records["mlx-swift", "short-chat", "0.33.0"][1], records["litert-lm", "native-benchmark-1024x256", "v0.21.0"][0]
        self.assertEqual(chat["conditions"]["textCheck"]["status"], "PASS")
        self.assertNotIn("textCheck", forced["conditions"])
        self.assertEqual(forced["device"]["ddp"], {"deviceId": PHONE, "displayName": "iPhone 16 Pro"})
        ddp = forced["conditions"]["ddp"]
        self.assertEqual((ddp["sessionId"], ddp["launch"], ddp["launches"], ddp["runIndex"]),
                         (self.fake.paid[0], "04-litert-lm-v0.21.0-native-benchmark-1024x256", 6, 1))
        self.assertEqual((ddp["argv"][-2:], ddp["gate"]), (["--native-cool-wait", "30"], "OK"))
        self.assertEqual((ddp["modelFiles"][0]["file"], ddp["modelFiles"][0]["sha256"]), (FILES[QWEN["litert-lm"]][0], ddp["modelSha256"]))
        page = (self.folder / "cloud-week-results/page/index.html").read_text()
        self.assertNotIn("whether anybody can download", page)
        # the page's way from a number to the row and the command that made it
        self.assertEqual(forced["conditions"]["engineCommand"], "BenchmarkAppDDP " + " ".join(ddp["argv"]))
        rows = next(self.folder.glob("cloud-week-results/raw/*-ios/list.cells")).read_text()
        self.assertEqual(rows, (self.folder / "my.cells").read_text())
        self.assertIn("nothing due", self.week())
        self.assertEqual(len(self.fake.paid), 1)

    def test_return_to_an_engine_after_another_app(self):
        # The weekly list goes out and back. Both LiteRT-LM backends use the same app.
        order = ["litert-lm", "litert-lm-cpu", "llama.cpp", "mlx-swift"]
        rows = []
        for form, labels in ((TEXT, order), (FORCED, reversed(order))):
            for label in labels:
                runtime = label.removesuffix("-cpu")
                rows.append(form.format(runtime, QWEN[runtime]) + (" backend=cpu" if label.endswith("-cpu") else ""))
        self.write(rows)
        self.week()
        doc, records = self.results()
        self.assertEqual((len(self.fake.paid), doc["rows_with_records"], doc["rows_without_number"]), (1, 8, []))
        self.assertEqual({(label, task): len(runs) for (label, task, _), runs in records.items()},
                         {(label, task): 2 for label in order for task in ("short-chat", "native-benchmark-1024x256")})

    def phone_logs(self):
        """How often a job's log of the whole phone was fetched."""
        return sum(name.endswith("system.log") for name in self.fake.fetched)

    def test_what_names_the_phone_or_the_account_stays_in_the_bucket(self):
        """Also when the phone's log was needed: a runtime without a word fetches it, and only that."""
        self.week()
        self.assertEqual(self.phone_logs(), 0, "over 100 MB for a job, and nobody asks for it")
        self.fake.crash, self.fake.ahead = {"mlx-swift": ""}, self.fake.ahead + 7 * test_week.DAY
        self.assertIn("iphone16pro-18-3-qwen: an app ended without a word, the phone's log is fetched, 0 MB", self.week(code=1))
        self.assertEqual(self.phone_logs(), 1)
        self.assertTrue(any(b"SERIAL-OF-THE-PHONE" in data for name, data in self.fake.objects.items() if name.endswith("system.log")))
        for path in (self.folder / "cloud-week-results").rglob("*"):
            if path.is_file():
                self.assertNotIn(b"SERIAL-OF-THE-PHONE", path.read_bytes(), path)
        for path in (self.folder / "cloud-week-results" / "raw").rglob("*"):       # what can be published; the digest links to the page
            if path.is_file() and path.name != "digest.txt":
                for name in (b"made-up-bucket", b"made-up-project"):
                    self.assertNotIn(name, path.read_bytes(), path)

    def test_a_warm_phone_is_a_mark_and_no_gap(self):
        self.fake.warm = ("mlx-swift",)
        self.week()
        doc, records = self.results()
        self.assertEqual((doc["state"], doc["rows_with_records"]), ("complete", 6))
        self.assertEqual({key[0]: {r["conditions"]["ddp"]["gate"] for r in found} for key, found in records.items()},
                         {"litert-lm": {"OK"}, "llama.cpp": {"OK"}, "mlx-swift": {"HOT fair,fair"}})
        flagged = next(self.folder.glob("cloud-week-results/raw/*-ios/FLAGGED.txt")).read_text().splitlines()
        self.assertEqual([line.split(" (")[0] for line in flagged], [
            f"GATE_FAIL mlx-swift {QWEN['mlx-swift']} {task} first='HOT fair,fair'" for task in ("short-chat", "native-benchmark-1024x256")])

    def test_a_row_that_ran_twice_in_the_place_of_the_next_one(self):
        """The row that did not run says why, and the other one has the runs of its own launch and no more. A second launch whose
        first record is lost is one too. Two launches of one app after each other are all right by themselves."""
        there_and_back = [TEXT.format(*one) for one in QWEN.items()] + [FORCED.format(*one) for one in reversed(QWEN.items())]
        self.write(there_and_back)
        self.assertIn("run 0001: complete", self.week())
        self.fake.again = (3,)
        for week, damage in enumerate(({}, {"short-chat_3-0.json": lambda record: b"{"}), 1):
            with self.subTest(damage=damage):
                self.fake.damage, self.fake.ahead = damage, week * 7 * 86400
                text = self.week(code=1)
                self.assertIn("iphone16pro-18-3-qwen: the phone ran 03-mlx-swift-short-chat 2 times, the first one counts\n", text)
                doc, records = self.results()
                self.assertEqual((doc["state"], doc["rows_with_records"], doc["records"]), ("partial", 5, 10))
                self.assertEqual([(r["row"], r["reason"]) for r in doc["rows_without_number"]], [(there_and_back[3], iphone.TWICE)])
                chat = records["mlx-swift", "short-chat", "0.33.0"]
                self.assertEqual([(r["timestamp"][-6:], r["conditions"]["launchIndex"], r["conditions"]["ddp"].get("runIndex")) for r in chat],
                                 [("02:00Z", 3, 1), ("02:01Z", 3, 2)])
                self.assertIn(iphone.TWICE, (self.folder / "cloud-week-results/page/digest.txt").read_text())
        self.assertEqual(self.phone_logs(), 0, "the records say it")

    def test_runs_kept_from_a_warm_phone_are_said(self):
        """They count, for a lab phone is not paid for a second time; the last line and the file name them every week, and the command of the
        setting tell gets them when the week before did not say the same."""
        self.fake.warm = ("mlx-swift",)
        (self.folder / "tell.sh").write_text('cat "$1" >> told.txt\n')
        self.settings(tell="sh tell.sh")
        said = (f"{PHONE}: 2 rows count although the check for heat and spread did not pass them: mlx-swift {QWEN['mlx-swift']} short-chat, "
                f"mlx-swift {QWEN['mlx-swift']} native-benchmark-1024x256.")
        self.assertIn(f"run 0001: less than was asked: {said[:-1]}; ", self.week().splitlines()[-1])
        self.assertEqual(self.results()[0]["less"], [said])
        self.assertEqual((self.folder / "told.txt").read_text().splitlines().count(said), 1)
        self.fake.ahead += 7 * test_week.DAY
        self.assertIn(f"run 0002: less than was asked: {said[:-1]}; ", self.week().splitlines()[-1])
        self.assertEqual(self.results()[0]["less"], [said])
        self.assertEqual((self.folder / "told.txt").read_text().count("although the check"), 1, "one fall, one message")
        self.fake.warm, self.fake.ahead = ("mlx-swift", "llama.cpp"), self.fake.ahead + 7 * test_week.DAY
        self.week()
        self.assertEqual((self.folder / "told.txt").read_text().count("although the check"), 2, "another model on a warm phone is news")

    def test_one_runtime_ends_early_and_the_others_count(self):
        self.fake.crash = {"litert-lm": "memory"}
        text = self.week(code=1)
        doc, records = self.results()
        self.assertEqual((doc["state"], doc["rows_with_records"]), ("partial", 4))
        self.assertEqual({r["reason"] for r in doc["rows_without_number"]}, {"the app needs more memory than an iPhone gives it"})
        self.assertEqual({key[0] for key in records}, {"llama.cpp", "mlx-swift"})
        self.assertIn("more memory", text)
        self.assertEqual(self.phone_logs(), 1)
        self.week()
        self.assertEqual(len(self.fake.paid), 1, "a job that ran is not paid twice")

    def test_the_phone_starts_another_engines_app(self):
        row = TEXT.format("litert-lm", QWEN["litert-lm"])
        self.write([TEXT.format("llama.cpp", QWEN["llama.cpp"]), row])
        # Keep the first app on the phone even when the lab gets a fresh folder.
        self.fake.install = lambda files, z, there: there or Phones.install(files, z, there)
        why = "the phone started another engine's app"
        self.assertIn(why, self.week(code=1))
        doc, _ = self.results()
        self.assertEqual((doc["state"], doc["rows_with_records"], doc["rows_without_number"]),
                         ("partial", 1, [{"row": row, "reason": why}]))
        self.assertIn(b"YARDSTICK_FATAL runtime=litert-lm not_available",
                      [data for name, data in self.fake.objects.items() if name.endswith(".console.txt")])
        self.assertIn(b"2", [data for name, data in self.fake.objects.items() if name.endswith(".yardstick.done")])

    def test_an_app_says_itself_what_went_wrong(self):
        self.fake.crash = {"mlx-swift": "says why"}
        self.week(code=1)
        doc, records = self.results()
        self.assertEqual({r["reason"] for r in doc["rows_without_number"]}, {"model_file_missing path=Documents/a"})
        ddp = records["llama.cpp", "short-chat", "b12986"][0]["conditions"]["ddp"]
        self.assertEqual((ddp["thermalGateWaitedSeconds"], ddp["thermalGateTimedOut"], ddp["thermalGateState"]), (90, False, "nominal"))

    def test_a_newer_release_runs_beside_the_pinned_one(self):
        self.publish({"v0.21.0": self.apps / "bundle-v0.21.0.tar.gz", "v0.22.0": self.bundle("v0.22.0")})
        self.week()
        doc, records = self.results()
        self.assertEqual(doc["beside"], {"litert-lm": "v0.22.0"})
        self.assertEqual(sorted(doc["engines"]["litert-lm"]), ["v0.21.0", "v0.22.0"])
        self.assertEqual((len(self.fake.paid), doc["rows_with_records"], len(records)), (1, 8, 8))
        self.assertEqual([row.split()[1:4:2] + row.split()[-1:] for row in doc["jobs"][0]["rows"][:2]],
                         [["litert-lm", "short-chat", "turns=qwen"], ["litert-lm", "short-chat", "beside=v0.22.0"]])
        self.assertEqual(len(records["litert-lm", "short-chat", "v0.22.0"]), 2)

    def test_a_release_for_the_iphone_alone_has_the_limit_of_a_release(self):
        """Its Android archives can come later than its iPhone app."""
        self.publish({"v0.21.0": self.apps / "bundle-v0.21.0.tar.gz", "v0.22.0": self.bundle("v0.22.0")})
        pinned = iphone.job("a", iphone.jobs_of(iphone.rows(str(self.folder / "my.cells")), "v0.21.0", None)[0])["most_minutes"]
        self.settings(dollars_per_week={"normal": round((pinned + 3.1) * 0.083, 2), "release": 40})     # the pinned rows alone, or all
        self.assertIn("limit 40; nothing was billed", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])
        self.assertRegex(self.week().splitlines()[-1], r"run 0001: complete; 4\.0 minutes, 0\.33 of 40 dollars")
        self.assertEqual(self.results()[0]["rows_with_records"], 8)
        self.assertIsNone(iphone.newer_app({"latest": {}}))

    def test_the_two_releases_change_places(self):
        """The newer one runs second in one pair and first in the next, and the other way round in the run after."""
        self.publish({"v0.21.0": self.apps / "bundle-v0.21.0.tar.gz", "v0.22.0": self.bundle("v0.22.0")})
        places = []
        for _ in range(2):
            self.week()
            _, records = self.results()
            places.append({key[1:]: {r["conditions"]["launchIndex"] for r in found} for key, found in records.items() if key[0] == "litert-lm"})
            self.fake.ahead += 7 * 86400
        chat, forced = "short-chat", "native-benchmark-1024x256"
        self.assertEqual(places, [
            {(chat, "v0.21.0"): {1}, (chat, "v0.22.0"): {2}, (forced, "v0.22.0"): {5}, (forced, "v0.21.0"): {6}},
            {(chat, "v0.22.0"): {1}, (chat, "v0.21.0"): {2}, (forced, "v0.21.0"): {5}, (forced, "v0.22.0"): {6}}])
        with open(self.folder / "cloud-week-results" / "summary" / "device-runs.csv", newline="") as fh:
            rows = [(r["task"], r["engine_version"], int(r["launch_index"])) for r in csv.DictReader(fh) if r["runtime"] == "litert-lm"]
        self.assertEqual(sorted(set(rows)), sorted({(*key, place) for week in places for key, found in week.items() for place in found}))

    def test_a_slower_second_start_is_no_slower_release(self):
        """One run cannot tell the two from each other. The next one, in the other order, can: it takes the first word back, or makes it sure."""
        self.publish({"v0.21.0": self.apps / "bundle-v0.21.0.tar.gz", "v0.22.0": self.bundle("v0.22.0")})
        self.write([FORCED.format("litert-lm", QWEN["litert-lm"]).replace("runs=2", "runs=4")])
        (self.folder / "tell.sh").write_text('cat "$1" >> told.txt\n')
        for name, slower, second in (("start", "next", 0), ("version", "v0.22.0", 1)):
            with self.subTest(name):
                self.settings(tell="sh tell.sh", name=name, results=f"results-{name}")
                self.fake.slower = {slower: 0.8}
                told = []
                for _ in range(2):
                    (self.folder / "told.txt").write_text("")
                    self.week()
                    told.append((self.folder / "told.txt").read_text())
                    self.fake.ahead += 7 * 86400
                self.assertRegex(told[0], r"Not decided yet: 2\d % lower in one session; the next session is ")
                self.assertNotIn("Slower", told[0])
                self.assertEqual(len(re.findall(r"Slower: LiteRT-LM v0\.22\.0 is 2\d % slower", told[1])), second, told[1])
                self.assertEqual(len(re.findall(r"Not confirmed: the 2\d % fall of 2\d Dec did not come back\. ", told[1])), 1 - second, told[1])

    def test_a_newer_release_runs_alone_after_two_runs_with_both(self):
        self.publish({"v0.21.0": self.apps / "bundle-v0.21.0.tar.gz", "v0.22.0": self.bundle("v0.22.0")})
        self.fake.crash = {1: "memory"}         # the second launch: the first row of the newer app
        self.week(code=1)
        self.fake.crash = {}
        for beside in ([True, True], [True, False], [False, False]):
            self.fake.ahead += 7 * 86400
            self.week()
            doc, _ = self.results()
            pairs = [any("beside=v0.22.0" in row for row in doc["jobs"][0]["rows"] if f" {task} " in row) for task in ("short-chat", "native-benchmark-1024x256")]
            self.assertEqual((pairs, doc["rows_with_records"]), (beside, 6 + sum(beside)))
        self.assertEqual((doc["engines"]["litert-lm"], doc["beside"], doc["money"]["limit"]), (["v0.22.0"], {}, settings.LIMITS["normal"]))

    def course(self, old, new, *parts):
        """One week for each part of the older release's speed that the newer one reads -> [(the releases that ran, in their order, what was told, was the job red)]."""
        self.publish({old: self.apps / f"bundle-{old}.tar.gz", new: self.bundle(new)})
        self.write([FORCED.format("litert-lm", QWEN["litert-lm"]).replace("runs=2", "runs=4")])
        (self.folder / "tell.sh").write_text('cat "$1" >> told.txt\n')
        self.settings(tell="sh tell.sh")
        out, news = [], lambda: len(list(self.folder.glob("*/log/*-news-*.txt")))
        for part in parts:
            self.fake.slower, before = {new: part}, news()
            (self.folder / "told.txt").write_text("")
            self.week()
            _, records = self.results()
            places = [key[2] for key, found in sorted(records.items(), key=lambda one: one[1][0]["conditions"]["launchIndex"])]
            out.append((places, (self.folder / "told.txt").read_text(), news() > before))
            self.fake.ahead += 7 * 86400
        return out

    def test_a_newer_release_that_is_slower_again_beside_the_older_one(self):
        """It was back at the old speed alone, and that was told. The run with both says that it is not, once, and ends the job red."""
        old, new = "v0.21.0", "v0.22.0"
        places, told, red = zip(*self.course(old, new, 0.7, 0.7, 1.05, 0.7, 0.7, 0.7))
        self.assertEqual((list(places), red), ([[old, new], [new, old], [new], [old, new], [new], [new]], (True, True, False, True, False, False)), told)
        self.assertIn("alone it is back at the old speed since ", told[2])
        self.assertRegex(told[3], r"^Still slower: LiteRT-LM v0\.22\.0 is 30 % slower .*\. Alone it had read ")
        self.assertEqual(told[4:], ("", ""))

    def test_an_older_release_runs_once_more_beside_a_newer_one(self):
        """The newer one was slower beside it in two runs, ran alone and is back at the old speed. They change places as before, and with less
        money the newer one alone is left."""
        old, new = "v0.21.0", "v0.22.0"
        places, told, _ = zip(*self.course(old, new, 0.7, 0.7, 1.05, 1.05, 1.05))
        self.assertEqual(list(places), [[old, new], [new, old], [new], [old, new], [new]], told)
        self.assertIn("alone it is back at the old speed since ", told[2])
        self.assertRegex(told[3], "No longer slower: LiteRT-LM .* with ")
        self.assertEqual(told[4], "")

    def test_the_money_is_short_for_a_newer_release(self):
        """The pinned rows get their numbers, in a job without the newer app."""
        self.publish({"v0.21.0": self.apps / "bundle-v0.21.0.tar.gz", "v0.22.0": self.bundle("v0.22.0")})
        listed = iphone.rows(str(self.folder / "my.cells"))
        alone, whole = (iphone.job(PHONE, iphone.jobs_of(listed, "v0.21.0", newer)[0])["most_minutes"] for newer in (None, "v0.22.0"))
        self.assertLess(alone, whole)
        self.settings(dollars_per_week=round((alone + 3.1) * 0.083, 2))
        self.assertIn("over the limit, without the new version: iphone16pro-18-3-qwen", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])
        text = self.week(code=3)
        self.assertIn("iphone16pro-18-3-qwen: sent without its new versions, ", text)
        doc, records = self.results()
        self.assertEqual((doc["state"], doc["rows_planned"], doc["rows_with_records"], doc["engines"]["litert-lm"]), ("complete", 8, 6, ["v0.21.0"]))
        self.assertEqual({(r["row"].split()[-1], r["reason"][:14]) for r in doc["rows_without_number"]}, {("beside=v0.22.0", "over the limit")})
        self.assertEqual({r["conditions"]["ddp"]["launches"] for found in records.values() for r in found}, {6})

    def test_a_damaged_record_costs_its_own_run_only(self):
        def without(*names):
            return lambda record: json.dumps({k: v for k, v in record.items() if k not in names})
        self.fake.damage = {
            "litert-lm_litert-community_Qwen3-1.7B_short-chat_0-1.json": lambda record: json.dumps(record)[:300],       # cut short
            "short-chat_1-0.json": without("timestamp"), "short-chat_1-1.json": lambda record: b"\xff\xfe\x00",         # a whole row
            "short-chat_2-0.json": lambda record: "", "256_3-0.json": lambda record: json.dumps([record]),
            "256_4-1.json": lambda record: json.dumps({**record, "metrics": {**record["metrics"], "decodeTokensPerSecond": "67.25 a"}}),
            "256_5-0.json": lambda record: json.dumps({**record, "model": {"name": "no id"}})}
        text = self.week(code=1)
        doc, records = self.results()
        self.assertEqual((doc["state"], doc["rows_with_records"], doc["records"]), ("partial", 5, 5))
        self.assertEqual({key[:2]: len(found) for key, found in records.items()}, {
            (runtime, task): 1 for task in ("short-chat", "native-benchmark-1024x256") for runtime in QWEN if (runtime, task) != ("llama.cpp", "short-chat")})
        file = f"llama.cpp_{QWEN['llama.cpp'].replace('/', '_')}_short-chat_1-0.json"
        self.assertEqual([(r["row"], r["reason"]) for r in doc["rows_without_number"]],
                         [(TEXT.format("llama.cpp", QWEN["llama.cpp"]), f"{file} does not count: it is damaged, without timestamp")])
        for name, why in (("short-chat_0-1", "not readable as JSON"), ("short-chat_1-1", "not readable as JSON"), ("short-chat_2-0", "not readable as JSON"),
                          ("256_3-0", "its fields do not have the expected form"), ("256_4-1", "its fields do not have the expected form"),
                          ("256_5-0", "its fields do not have the expected form")):
            self.assertRegex(text, rf"{name}\.json does not count: it is damaged, {why}")
        self.assertNotIn("runIndex", records["litert-lm", "short-chat", "v0.21.0"][0]["conditions"]["ddp"], "one run is missing: which one is this?")
        for name in ("summary/device-runs.csv", "page/index.html", "page/digest.txt"):
            self.assertTrue((self.folder / "cloud-week-results" / name).is_file(), name)
        self.week()
        self.assertEqual(len(self.fake.paid), 1, "the numbers of the phone are not paid for again")

    def test_a_row_whose_runs_do_not_count_has_no_number_and_says_why(self):
        """A flag, or a reply that is empty, keeps a run out of every number, whatever speed it has: the row then has no number, and the
        count, the reason and the exit code say so. One run that counts is enough, and a mark that only tells something changes nothing."""
        def flag(name):
            return lambda record: json.dumps({**record, "conditions": {**record["conditions"], "protocolFlags": [name]}})
        qwen = f"mlx-swift_{QWEN['mlx-swift'].replace('/', '_')}"
        for form, launch, damage, runs, why in (
                (FORCED, "native-benchmark-1024x256_5", flag("stop-error"), 2, "none of its runs counts: it did not end as it should (stop-error)"),
                (FORCED, "native-benchmark-1024x256_5", flag("stop-error"), 1, ""), (FORCED, "native-benchmark-1024x256_5", flag("cpu-capped"), 2, ""),
                (TEXT, "short-chat_2", lambda record: json.dumps({**record, "outputSample": ""}), 2, "none of its runs counts: its text check failed")):
            with self.subTest(launch, runs=runs, why=why):
                self.setUp()        # a phone and an account of their own: a second week would not be due yet
                self.fake.damage = {f"{qwen}_{launch}-{n}.json": damage for n in range(runs)}
                text = self.week(code=1 if why else 0)
                doc, _ = self.results()
                self.assertEqual((doc["state"], doc["rows_with_records"]), ("partial", 5) if why else ("complete", 6))
                row = form.format("mlx-swift", QWEN["mlx-swift"])
                self.assertEqual([r["row"] for r in doc["rows_without_number"]], [row] if why else [])
                self.assertTrue(all(r["reason"].startswith(why) for r in doc["rows_without_number"]), doc["rows_without_number"])
                self.assertIn(why or "complete, 6 of 6 rows have a number", text)

    def test_a_record_that_no_row_asked_for_is_named(self):
        """One of another version, for example: it counts for no row, and the log and the results say so."""
        self.fake.damage = {"short-chat_0-1.json": lambda record: json.dumps({**record, "engineVersion": "v0.20.0"})}
        why = "short-chat_0-1.json does not count: no row of this job is litert-lm v0.20.0 with a context of 2048 tokens"
        self.assertIn(why, self.week(code=1))
        doc, _ = self.results()
        self.assertEqual((doc["state"], doc["rows_with_records"], doc["records"]), ("partial", 6, 11))
        self.assertIn(why, doc["jobs"][0]["reason"])

    def test_two_context_sizes_are_both_on_the_page(self):
        """The faster one stands in front, and the model's entry names its size. The other one stands under "Other files of these models"."""
        listed = [form.format(runtime, QWEN[runtime]).replace("context-tokens=2048", f"context-tokens={size}") for size in (2048, 4096)
                  for form in (TEXT, FORCED) for runtime in ("litert-lm", "llama.cpp")]
        self.write(listed)
        self.week()
        page = (self.folder / "cloud-week-results/page/index.html").read_text()
        rows = [re.sub(r"<[^>]+>|\s", " ", row) for row in re.findall(r"<tr.*?</tr>", page, re.S)]

        def speeds(of):     # the decode speeds of the two runtimes in the rows that begin like this or name this size
            return {two for words in rows if re.search(of, words) and (two := tuple(re.findall(r" (\d\d\.\d) ", words)))}
        self.assertEqual(speeds(r"context of 2,048 tokens"), {("67.2", "68.2"), ("69.2", "70.2")})
        self.assertEqual(speeds(r"^\s*Qwen3-1\.7B\s+\d\d\.\d"), {("71.2", "72.2"), ("73.2", "74.2")})
        self.assertEqual(len(re.findall(r"Front file for [^<]*<code>[^<]*</code> \([^)]*\), context of 4,096 tokens\.", page)), 4)
        self.fake.crash = {4: ""}           # a week later the first app with the larger context ends early
        self.fake.ahead += 7 * 86400
        self.week(code=1)
        doc, _ = self.results()
        self.assertEqual((doc["rows_with_records"], doc["records"]), (7, 14))
        self.assertEqual([(r["row"], r["reason"]) for r in doc["rows_without_number"]],
                         [(listed[4], "the app ended before its first run was over")], "the runs of the other size are not its runs")
        found = {}
        for path in sorted(self.folder.glob("cloud-week-results/raw/*-ios"))[-1].glob("app-path-ios/*.json"):
            r = json.loads(path.read_text())
            ddp = r["conditions"]["ddp"]
            found.setdefault((int(ddp["launch"][:2]), r["metrics"]["contextTokensConfigured"], ddp["argv"][ddp["argv"].index("--context-tokens") + 1]), []).append(ddp["runIndex"])
        self.assertEqual({key: sorted(runs) for key, runs in found.items()},
                         {(n, size, str(size)): [1, 2] for n, size in enumerate([2048] * 4 + [4096] * 4, 1) if n != 5})

    def test_what_the_app_cannot_do_is_refused_by_name(self):
        def row(runtime, words, form=TEXT):
            return f"{form.format(runtime, QWEN[runtime])} {words}".strip()
        good = [row("litert-lm", ""), row("mlx-swift", "")]
        bad = {row("litert-lm", "backend=cpu ynnpack=1"): "the published iPhone app of litert-lm cannot do ynnpack=1",
               row("litert-lm", "output-cap=drain max-tokens=64", FORCED): "the published iPhone app of litert-lm cannot do output-cap=drain max-tokens=64",
               row("llama.cpp", "").replace("runs=2", "runs=0"): "the published iPhone app of llama.cpp cannot do runs=0",
               row("llama.cpp", "", FORCED).replace("context-tokens=2048 ", ""):
                   "it names no context-tokens= of its own, and nothing else tells it from another row of its job",
               row("litert-lm", "").replace(QWEN["litert-lm"], "org/Unknown"):
                   "the published iPhone app of litert-lm does not know this model, and models/extra-catalog.json has no entry for it"}
        self.write([*good, *bad, row("llama.cpp", "", FORCED)])
        text = self.week("--dry-run")
        for why in bad.values():
            self.assertIn(f": {why}", text)
        self.assertEqual((self.fake.paid, self.fake.objects), ([], {}))
        text = self.week(code=1)
        for why in bad.values():
            self.assertLess(text.index(f"left out: "), text.index(why), "before the first job")
            self.assertLess(text.index(why), text.index("qwen: "), "before the first job")
        doc, records = self.results()
        self.assertEqual((doc["state"], doc["rows_with_records"], doc["records"]), ("partial", 3, 6))
        self.assertEqual({r["row"]: r["reason"] for r in doc["rows_without_number"]}, bad)
        self.write(list(bad)[:1])
        self.fake.ahead += 7 * 86400
        self.assertIn("cannot do ynnpack=1", self.week(code=4))
        self.assertEqual(len(self.fake.paid), 1, "nothing is left to measure, nothing is paid")

    def test_an_app_without_the_text_option_costs_only_its_text_rows(self):
        rows = [form.format(rt, model) for form in (TEXT, FORCED) for rt, model in QWEN.items()]
        asks = FORCED.format("litert-lm", QWEN["litert-lm"]) + " native-prompt=text"
        words = "Rows that ask for a text (native-prompt=text) are left out, and cost nothing, where the app does not know them."
        self.write(rows)
        self.assertNotIn(words, self.week("--dry-run"))
        self.write([asks if row in asks else row for row in rows])
        self.assertIn(words, self.week("--dry-run"))        # it has no app at hand, so it counts the row
        self.assertEqual((self.fake.paid, self.fake.objects), ([], {}))
        said = self.week(code=1)
        self.assertNotIn(words, said)
        doc, records = self.results()
        self.assertEqual(doc["rows_without_number"], [{"row": asks, "reason": iphone.published_app.NO_TEXT}])
        self.assertEqual((len(self.fake.paid), doc["rows_with_records"], doc["records"]), (1, 5, 10))
        self.assertLess(said.index(iphone.published_app.NO_TEXT), said.index("qwen: "), "before the first job")
        self.assertNotIn(("litert-lm", "native-benchmark-1024x256", "v0.21.0"), records)
        self.fake.ahead += 7 * 86400
        self.publish({"v0.21.0": self.bundle("v0.21.0", text=b"\0YARDSTICK_DDP_ARGS\0--native-prompt\0")})
        self.week()
        doc, records = self.results()
        self.assertEqual((doc["rows_without_number"], len(records["litert-lm", "native-benchmark-1024x256", "v0.21.0"])), ([], 2))

    def test_a_release_without_the_text_option_beside_another(self):
        """Which launches a job keeps, and what is said, when one of the two releases does not know the option."""
        text = b"\0YARDSTICK_DDP_ARGS\0--native-prompt\0"
        old, new = "v0.21.0", "v0.22.0"
        asks, other = FORCED.format("litert-lm", QWEN["litert-lm"]) + " native-prompt=text", TEXT.format("litert-lm", QWEN["litert-lm"])
        self.write([asks, other])
        listed = iphone.rows(str(self.folder / "my.cells"))
        both = [(old, True), (new, True)]
        for knows, course, runs, skipped, less in (
                ((), {}, [], [old, new], 0), ((new,), {}, [], [old, new], 0), ((old,), {}, [old], [new], 0), ((old, new), {}, [old, new], [], 0),
                ((new,), {"finished": True, "again": {iphone.release.same_row(asks)[0]: old}}, [new], [], 1),
                ((old,), {"finished": True, "again": {iphone.release.same_row(asks)[0]: old}}, [], [new, old], 0)):
            with self.subTest(knows=knows, course=course):
                bundles = {tag: self.bundle(tag, **({"text": text} if tag in knows else {})) for tag, _ in both}
                jobs, ctx = iphone.jobs_of(listed, old, new, **course), types.SimpleNamespace(less=[])
                iphone.without_text(ctx, jobs, bundles)
                mine = [row for group in jobs for row in group if row.get("nativePrompt")]
                self.assertEqual([row["release"] for row in mine if "skip" not in row], runs)
                self.assertEqual([row["release"] for row in mine if row.get("skip") == iphone.published_app.NO_TEXT], skipped)
                self.assertEqual(len(ctx.less), less)
                self.assertFalse([row for group in jobs for row in group if "skip" in row and not row.get("nativePrompt")])

    def test_one_command_for_an_android_phone_and_an_iphone(self):
        android = [test_week.counted(row) + " turns=tiny" for row in (test_week.LITERT.format(test_week.CPU, "tiny"), test_week.LLAMA.format("", "tiny"))]
        (self.folder / "android.cells").write_text("\n".join(android) + "\n")
        (self.folder / "android.files.json").write_text(json.dumps({
            f"org/Tiny{kind}": {f"tiny.{end}": self.fake.model(f"org/Tiny{kind}", f"tiny.{end}", end.encode())} for kind, end in (("", "litertlm"), ("-GGUF", "gguf"))}))
        both = {"devices": ["m1q-36", PHONE], "lists": {"android": "android.cells", "iphone": "my.cells"}}
        self.settings(**both, dollars_per_week=5)
        text = self.week()
        self.assertRegex(text.splitlines()[-1], r"run 0001: complete; 8\.0 minutes, 0\.66 of 5 dollars; page: ")
        self.assertEqual(sorted(json.loads(path.read_text())["device_name"] for path in self.folder.glob("cloud-week-results/raw/*/SESSION.json")),
                         ["Galaxy S26", "iPhone 16 Pro"])
        page, digest = ((self.folder / "cloud-week-results/page" / name).read_text() for name in ("index.html", "digest.txt"))
        for name in ("Galaxy S26", "iPhone 16 Pro"):
            self.assertIn(name, page)
        self.assertLessEqual(len(digest.strip().splitlines()), 5, digest)
        self.assertRegex(digest, r"iPhone 16 Pro.* and Galaxy S26")
        # one limit for both: it takes the last model of the last phone. Two jobs are paid 0.33 each, the third could cost `most`
        most = float(re.search(r"iphone16pro-18-3-qwen: sent, .* at most ([\d.]+) dollars", text)[1])
        self.write([form.format(rt, model).replace("turns=qwen", f"turns={turns}") for turns in ("qwen", "again")
                    for form in (TEXT, FORCED) for rt, model in QWEN.items() if (turns == "qwen") == (form == TEXT)])
        self.settings(**both, name="less", dollars_per_week=round(most + 0.5, 2))
        self.week(code=3)
        self.assertEqual([re.sub(r"^elb-0001-|-1-[0-9a-f]{8}$", "", name) for name in self.fake.paid[2:]], ["m1q-36-tiny", "iphone16pro-18-3-qwen"])

    def test_a_job_that_was_cut_off_says_so(self):
        launches = [{"row": name, "launch": name, "label": name, "model": "org/a", "task": "short-chat"} for name in ("first", "second", "third", "fourth")]
        record = {"metrics": {"decodeTokensPerSecond": 1.5}}
        written = {"first": [record], "second": [], "third": [record], "fourth": []}
        counts = {"first": [""], "third": ["", "it did not end as it should"]}      # one run that counts is a number
        said = iphone.why_not({"launches": launches}, written, {}, counts, {}, self.folder / "nothing here", "the time of the test is over")
        self.assertEqual(said, {"first": "", "second": "the app ended before its first run was over", "third": "",
                                "fourth": "the time of the test is over"})

    def test_a_file_that_is_gone_costs_its_own_rows_only(self):
        self.fake.hub_says = {"Qwen3-1.7B-Q4_0-pure": 404}
        self.assertRegex(self.week("--dry-run", code=1), r"left out: .*llama\.cpp.*Qwen3-1\.7B-Q4_0-pure\S*: the Hub answers HTTP 404\n")
        self.week(code=1)
        doc, records = self.results()
        self.assertEqual((doc["state"], doc["rows_with_records"], doc["records"]), ("partial", 4, 8))
        self.assertEqual({(r["row"].split()[1], r["reason"].split(": ")[-1]) for r in doc["rows_without_number"]},
                         {("llama.cpp", "the Hub answers HTTP 404")})
        self.assertEqual({key[0] for key in records}, {"litert-lm", "mlx-swift"})

    def test_the_first_models_of_the_own_list(self):
        """As on the Android phones: so many as the settings say, and as many of them as the phone's part of the money pays for,
        without the rows of a new version: those fall before a model does (cloud.py)."""
        names = ["one", "two", "three", "four"]
        listed = [{**row, "turns": turns, "row": row["row"].replace("turns=qwen", f"turns={turns}")}
                  for turns in names for row in iphone.rows(str(self.folder / "my.cells"))]
        pinned = iphone.job(PHONE, iphone.jobs_of(listed, "v0.21.0", None)[0])["minutes"] * 0.083
        for models, dollars, want in ((3, 100, 3), (4, 4.1 * pinned, 4), (4, 2.5 * pinned, 2), (4, 0.01, 1)):
            ctx = types.SimpleNamespace(device=PHONE, phones=2, settings={"models": models}, cloud=types.SimpleNamespace(limit=dollars * 2 / 1.25, price=0.083))
            for newer in (None, "v0.22.0"):
                jobs, later, over = iphone.first_jobs(ctx, iphone.jobs_of(listed, "v0.21.0", newer))
                self.assertEqual(([group[0]["turns"] for group in jobs], list(over), later), (names[:want], names[want:models], names[models:]))
                self.assertEqual({len(group) for group in over.values()} - {6}, set(), "the pinned rows alone")

    def test_no_two_jobs_have_one_name(self):
        """Two files of one repository and two tasks of one model, all without turns=."""
        rows = [form.format(rt, model).removesuffix(" turns=qwen") for form in (TEXT, FORCED) for rt, model in QWEN.items()]
        self.write(rows)
        self.week()
        doc, _ = self.results()
        self.assertEqual((len(self.fake.paid), doc["rows_with_records"], len({job["name"] for job in doc["jobs"]})), (6, 6, 6))

    def test_our_newest_list_names_a_model_of_a_later_version(self):
        """The model takes no other model's place. Every run says that it went without it, and nobody has to do anything at once: exit code 0."""
        new = [form.format("litert-lm", "org/Unknown").replace("turns=qwen", "turns=next") for form in (TEXT, FORCED)]
        self.write([*new, *(TEXT.format(rt, model) for rt, model in QWEN.items())])
        (self.folder / "tell.sh").write_text('cat "$1" >> told.txt\n')
        self.settings(models=1, tell="sh tell.sh")
        with mock.patch.dict(os.environ, FAKE_OWN_LIST="1"):
            for _ in range(2):
                self.assertRegex(self.week().splitlines()[-1], rf"run \d+: less than was asked: next cannot be measured on {PHONE}: {iphone.release.AHEAD}; ")
                doc, _ = self.results()
                self.assertEqual((doc["state"], doc["rows_with_records"], doc["rows_without_number"]),
                                 ("complete", 3, [{"row": row, "reason": iphone.release.AHEAD} for row in new]))
                self.fake.ahead += 7 * 86400
            self.assertIn(f"left out: 2 rows of org/Unknown: {iphone.release.AHEAD}", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])
        told = [line for line in (self.folder / "told.txt").read_text().splitlines() if iphone.release.AHEAD in line]
        self.assertEqual(told, [f"next cannot be measured on {PHONE}: {iphone.release.AHEAD}."] * 2)
        self.assertEqual(list(self.folder.glob("cloud-week-results/log/*-news-*.txt")), [], "no red job")

    def test_a_row_whose_runs_do_not_count_has_no_number(self):
        """The app wrote speeds, and both runs of one launch answered with fewer tokens than the row asks for: no page takes a number from them. The
        run said "6 of 6 rows have a number", exit code 0. With one such run the other one is the number."""
        def short(record):
            return json.dumps({**record, "metrics": {**record["metrics"], "generatedTokenCount": 200}})
        for name, files, rows, code in (("one", ["_3-0.json"], 6, 0), ("both", ["_3-0.json", "_3-1.json"], 5, 1)):
            self.fake.damage = dict.fromkeys(files, short)
            self.settings(name=name, results=f"results-{name}")
            text = self.week(code=code)
            self.assertIn(f"{rows} of 6 rows have a number, ", text)
            doc = json.loads(next(self.folder.glob(f"results-{name}/raw/*/SESSION.json")).read_text())
            self.assertEqual([(r["row"].split()[1], r["reason"]) for r in doc["rows_without_number"]],
                             [("litert-lm", why := "none of its runs counts: it did not end as it should (decode-token-count-mismatch)")] if code else [])
            self.assertIn(f"run 0001: a part is missing: {PHONE}-qwen: {why}; " if code else "run 0001: complete; ", text.splitlines()[-1])

    def test_no_app_of_the_pinned_release_is_published(self):
        """The iPhone then runs the newest app below it, or the oldest there is, and the run says so."""
        for version in ("v0.20.0", "v0.22.0"):
            self.publish({version: self.bundle(version)})
            self.settings(name=version.replace(".", ""), results=f"results-{version}")
            self.assertIn(f": less than was asked: No iPhone app of LiteRT-LM v0.21.0 is published, so the iPhone runs {version}; ", self.week().splitlines()[-1])

    def test_a_model_the_money_does_not_pay_for(self):
        """It is named, and the run does not end as complete."""
        self.write([TEXT.format("litert-lm", QWEN["litert-lm"]).replace("turns=qwen", "backend=cpu turns=one"),
                    *(form.format(rt, model) for form in (TEXT, FORCED) for rt, model in QWEN.items())])
        jobs = [iphone.job(PHONE, group) for group in iphone.jobs_of(iphone.rows(str(self.folder / "my.cells")), "v0.21.0", None)]
        limit = settings.LIMITS["normal"]
        price = limit / (jobs[0]["most_minutes"] + cloud.MARGIN_MIN)       # the first one fits at its most, both together do not
        self.assertGreater(sum(job["minutes"] for job in jobs) * price, 1.25 * limit)
        self.settings(dollars_per_minute=price)
        with mock.patch.dict(os.environ, FAKE_OWN_LIST="1"):
            self.assertIn(f"over the limit, not measured: {PHONE}-qwen", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])
            text = self.week(code=3)
        self.assertIn("run 0001: the limit cut the list", text.splitlines()[-1])
        doc, _ = self.results()
        self.assertEqual((doc["state"], doc["rows_planned"], doc["rows_with_records"], len(self.fake.paid)), ("complete", 7, 1, 1))
        self.assertEqual([r["reason"] for r in doc["rows_without_number"]], [f"over the limit of {limit} dollars by the estimate"] * 6)

    def test_no_phone(self):
        self.fake.behave = {"qwen": "no phone"}
        text = self.week(code=4)
        self.assertIn("no phone came", text)
        doc, records = self.results()
        self.assertEqual((records, doc["money"]["billed"], len(doc["rows_without_number"])), ({}, 0, 6))

    def test_a_bundle_with_a_wrong_hash_costs_nothing(self):
        index = index_of({"v0.21.0": self.apps / "bundle-v0.21.0.tar.gz"})
        index["releases"][0]["archives"][0]["sha256"] = "0" * 64
        (self.fake.folder / "index.json").write_text(json.dumps(index))
        os.environ["BENCH_RELEASES_DOWNLOAD"] = self.apps.as_uri() + "/.."
        self.addCleanup(os.environ.pop, "BENCH_RELEASES_DOWNLOAD")
        (self.folder / "ios-v0.21.0").symlink_to(self.apps)
        self.assertIn(f"the index says {'0' * 64}: not used", self.week(code=4))
        self.assertEqual(self.fake.paid, [])

    def test_an_app_of_the_old_way_costs_nothing(self):
        """It takes its words from a file: two launches could be mixed up."""
        self.publish({"v0.21.0": self.bundle("v0.21.0", text=b"\0yardstick_args.json\0")})
        self.assertIn("its litert-lm app takes no words from the test manifest, so two launches could be mixed up: not used", self.week(code=4))
        self.assertEqual(self.fake.paid, [])

    def test_a_start_that_is_cut_off_is_taken_up(self):
        self.fake.behave = {"qwen": 3}      # the job takes three seconds
        start = self.fake.start(self.folder / "cloud-week.json")
        until = time.time() + 60
        while not self.fake.paid and time.time() < until:
            time.sleep(0.05)
        start.kill()
        start.communicate()
        self.fake.ahead += 16 * 60          # the lease of the dead start runs out
        self.assertIn("run 0001: complete", self.week())
        self.assertEqual(len(self.fake.paid), 1, "the job of the first start counts")
        self.assertEqual(self.results()[0]["rows_with_records"], 6)

    # ------------------------------------------------------------ the list
    def test_the_lists_of_this_repository(self):
        """Every model has a row or a reason for each runtime, three runs that count, and files that fit into one job."""
        for name in ("weekly", "first"):
            path = ROOT / f"matrices/ddp-iphone-{name}-v1.cells"
            found, listed = iphone.rows(str(path)), json.loads(path.with_suffix(".files.json").read_text())
            self.assertEqual([row["row"] for row in found if row.get("refused")], [])
            for group in iphone.jobs_of(found, "v0.21.0", None):
                self.assertEqual({row["runtime"] for row in group}, {"litert-lm", "llama.cpp", "mlx-swift"}, group[0]["turns"])
                runs = iphone.that_run(group)
                self.assertGreaterEqual(min(row["runs"] for row in runs), 4, "the first run of a launch does not count")
                self.assertLessEqual(len(iphone.once(runs)) + len(runs) + 1, iphone.PUSH_LIMIT)
            named = {(f["hub"]["repo"], f["hub"]["file"]) for row in found for f in row.get("files", [])}
            self.assertEqual(named, {(repo, file) for repo, files in listed.items() for file in files}, "a file no row uses")

    def test_the_name_of_a_phone(self):
        for device, name in (("iphone16pro-18-3", "iPhone 16 Pro"), ("iphone17promax-26-5", "iPhone 17 Pro Max"), ("iphonese3-18-4", "iphonese3-18-4")):
            self.assertEqual(iphone.device_name(device), name)
            self.assertEqual(settings.kind_of(device), "iphone")


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(small=True, verbosity=2))
