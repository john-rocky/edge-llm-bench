#!/usr/bin/env python3
"""./bench cloud-week from its first call to its last line, against the stand-ins of fake_cloud.py. No account, no network.

    python3 scripts/cloud_week/test_week.py                 every test, in up to six processes side by side
    python3 scripts/cloud_week/test_week.py --part 2/4      the second of four parts alone, in one process
    python3 scripts/cloud_week/test_week.py -k name         as unittest does, with its names and options
"""
import concurrent.futures
import contextlib
import hashlib
import http.server
import io
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_cloud
import android
import iphone
import cloud
import cloud_week_import
import cloud_week_import_selftest as fixtures
import store
import files
import release
import run_ddp
import run_lines
import session
import settings
from store import Folder, write_doc  # noqa: E402
import short_waits  # noqa: E402
import week
from validate_cells import parse_line

RETRY_S, LOOK_S = run_ddp.RETRY_S, run_ddp.LOOK_S      # as the program has them: setUpModule shortens them
DAY = 86400
ROW = "context-tokens=2048 runs=1 cooldown=0"
LITERT = f"android litert-lm org/Tiny native-benchmark-1024x256 {{0}} regime=warm file={{1}}.litertlm {ROW}"
LLAMA = f"android llama.cpp org/Tiny-GGUF native-benchmark-1024x256 {{0}} file={{1}}.gguf {ROW}"


def counted(row):
    """The row with launches that count: LiteRT-LM's first one after an install does not, and with one launch a week has no number."""
    return row.replace("runs=1", "runs=3")


CPU, GPU = "backend=cpu", "backend=gpu engine-build=v0.21.0-pregpu"
PTE = "Qwen3-Tiny-ET1.5.1-xnnpack-8da4w-g32-emb4g32-ctx2048"
# the ExecuTorch build a row without engine-build= runs on: it moves with the pin, the model file above does not
ET = json.loads(Path(settings.ROOT, "android/engine-pins.json").read_text())["android_pins"]["executorch"]
EXECUTORCH = (f"android executorch own-export/{PTE} native-benchmark-1024x256 backend=xnnpack local=1 file={PTE}.pte "
              f"recipe=et1.5.1-xnnpack-8da4w-g32-emb4 {ROW}")

# what Google says when it turns an account away
NAMES = "denied on projects/made-up-project (project number 123456789012) for gs://made-up-bucket/x"


def setUpModule():
    unittest.addModuleCleanup(short_waits.shorten(run_ddp, release, files, cloud, week, waits=(0.05, 0.05, 0.1)))      # run_week does the same in its process


class WeekTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        environment = mock.patch.dict("os.environ")
        environment.start().pop("CI", None)     # these tests may run on a CI runner themselves; a test about one sets CI
        os.environ.pop("GITHUB_EVENT_NAME", None)
        os.environ.pop("GITHUB_RUN_ATTEMPT", None)
        os.environ.pop(week.SCHEDULED, None)    # so every start here is a person's
        self.addCleanup(environment.stop)
        folder = tempfile.TemporaryDirectory(prefix="cloud-week-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.fake = fake_cloud.Fake(self.folder / "fake")
        self.addCleanup(self.fake.server.server_close)
        self.addCleanup(self.fake.server.shutdown)
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu", LLAMA.format("", "tiny") + " turns=cpu",
                         LITERT.format(GPU, "tiny") + " turns=gpu"])
        self.index()
        self.put("hook.sh", '#!/bin/sh\necho "$1" >> hooked.txt\n')
        self.put("tell.sh", '#!/bin/sh\ncat "$1" >> told.txt\n')
        self.settings()

    # ------------------------------------------------------------ what a test sets
    def put(self, name, text):
        (self.folder / name).write_text(text)

    def lines(self, name):
        path = self.folder / name
        return path.read_text().splitlines() if path.is_file() else []

    def counted_rows(self):
        """The three rows of setUp, each with a number."""
        return [counted(row) for row in (LITERT.format(CPU, "tiny") + " turns=cpu", LLAMA.format("", "tiny") + " turns=cpu", LITERT.format(GPU, "tiny") + " turns=gpu")]

    def write_list(self, rows, name="my"):
        self.put(f"{name}.cells", "\n".join(rows) + "\n")
        files = {}
        for row in rows:
            words = row.split()
            file = next(w for w in words if w.startswith("file="))[5:]
            if words[1] == "executorch":
                files[words[2]] = {file: self.made_file(file)}
                continue
            files.setdefault(words[2], {})[file] = self.fake.model(words[2], file, f"weights of {file}".encode())
        self.put(f"{name}.files.json", json.dumps(files))

    def made_file(self, file):
        """An ExecuTorch file on the Hub as the list names it: its place, its tokenizer and how it was made."""
        repo, at = "org/Made", {}
        for key, name in (("pte", file), ("tokenizer", "tokenizer.json"), ("how", "HOW_MADE.md")):
            at[key] = {"file": f"Tiny/{name}", **self.fake.model(repo, f"Tiny/{name}", f"content of {name}".encode())}
        return {**at["pte"], "repo": repo, "tokenizer": at["tokenizer"], "how": at["how"], "made_from": {"repo": "org/Tiny", "revision": "0" * 40}}

    def settings(self, **more):
        self.put("cloud-week.json", json.dumps({
            "project": "made-up-project", "bucket": "gs://made-up-bucket", "devices": ["m1q-36", "tokay-35"],
            "lists": {"android": "my.cells"}, "hook": "sh hook.sh", "tell": "sh tell.sh", "new_models": False,
            "dollars_per_week": 30, "dollars_per_minute": settings.PRICE, **more}))

    def index(self, litert=(), llama=None):
        """The published list of releases, with these LiteRT-LM versions."""
        self.fake.folder.joinpath("index.json").write_text(json.dumps({
            "releases": [{"tag": f"litert-lm-{tag}", "platform": "android-arm64", "prerelease": False,
                          "engines": {"litert-lm": {"version": tag}}, "archives": [
                {"name": f"litert-lm-{tag}{kind}-android-arm64.tar.gz", "bytes": 1, "sha256": "0" * 64} for kind in ("", "-pregpu")]}
                for tag in litert],
            "latest": {"android-arm64": {tag: {
                build: {"tag": f"litert-lm-{tag}", "archives": [f"litert-lm-{tag}{kind}-android-arm64.tar.gz"]}
                for build, kind in (("standard", ""), ("pregpu", "-pregpu"))} for tag in litert}},
            **({"upstream": {"llama.cpp": llama}} if llama else {})}))

    def week(self, *arguments, code=0):
        got, text = self.fake.week(self.folder / "cloud-week.json", *arguments)
        self.assertEqual(got, code, text)
        self.assertNotRegex(text, r"made-up-(project|bucket)", "a name of the account is in the log")
        self.assertTrue(text.splitlines()[-1].startswith("cloud-week: "), text)
        self.no_speed(text)
        return text

    def no_speed(self, text):
        """No measured speed in what the command prints: the log may be public."""
        for path in self.folder.glob("cloud-week-results/raw/*/app-path-android/*.json"):
            metrics = json.loads(path.read_text())["metrics"]
            for name in ("promptTokensPerSecond", "decodeTokensPerSecond"):
                if metrics.get(name):
                    self.assertNotIn(f"{metrics[name]:g}", text, f"{name} of {path.name} is in the log")

    def no_names(self):
        """Neither the project nor the bucket in the results folder and in the text for tell. Only the page's address holds the bucket."""
        for path in [*self.folder.glob("cloud-week-results/**/*"), self.folder / "told.txt"]:
            if path.is_file():
                text = path.read_bytes().replace(b"https://storage.cloud.google.com/made-up-bucket/", b"")
                self.assertNotRegex(text, rb"made-up-(project|bucket)|123456789012", f"a name of the account is in {path.name}")

    def session(self, part):
        found = sorted(self.folder.glob(f"cloud-week-results/raw/*{part}*/SESSION.json"))
        return json.loads(found[-1].read_text())

    def listed(self):
        """The rows of the newest run, as they were started."""
        return sorted(self.folder.glob("cloud-week-results/raw/*/list.cells"))[-1].read_text().splitlines()

    def state(self, name):
        """The documents below state/ whose name ends so."""
        return {key.split("/state/")[1]: json.loads(data) for key, data in self.fake.objects.items()
                if "/state/" in key and key.endswith(name)}

    def wait_for(self, what, seconds=250):
        end = time.time() + seconds
        while not what():
            self.assertLess(time.time(), end, "waited too long")
            time.sleep(0.05)

    # ------------------------------------------------------------ the line of a run
    def the_lines(self):
        """The lines of runs.tsv without the day, which is checked against the run's end; the bucket has the same lines."""
        here = self.lines("cloud-week-results/runs.tsv")
        there = {key.split("/state/")[1].split("/")[0]: data.decode() for key, data in self.fake.objects.items() if key.endswith("/line.tsv")}
        self.assertEqual(here[0], week.RUN_HEAD)
        self.assertEqual([f"{ln}\n" for ln in here[1:]], [there[run] for run in sorted(there)])
        for run, ln in zip(sorted(there), here[1:]):
            self.assertEqual(ln.split("\t")[0], time.strftime("%Y-%m-%d", time.gmtime(self.state("end.json")[f"{run}/end.json"]["ended"])))
            self.assertIsNotNone(run_lines.key_of(ln), "the form that goes out: scripts/run_lines.py")
        return [ln.split("\t")[1:] for ln in here[1:]]

    def test_a_run_that_is_over_leaves_one_line(self):
        self.settings(alive='sh "alive command.sh"')
        self.put("alive command.sh", 'cat "$1" >> alive.txt\n')
        self.week()
        self.assertEqual(self.the_lines(), [["cloud phone", "person", "complete", "6"]])
        self.week()     # nothing due: no line
        self.assertEqual(len(self.the_lines()), 1)
        self.fake.ahead += 7 * DAY
        with mock.patch.dict("os.environ", {week.SCHEDULED: "1"}):
            self.week()
        self.assertEqual(self.the_lines()[1], ["cloud phone", "schedule", "complete", "6"])
        self.fake.ahead += 7 * DAY
        with mock.patch.dict("os.environ", {"GITHUB_EVENT_NAME": "schedule"}):
            self.week()
        self.assertEqual(self.the_lines()[2][1], "schedule")
        self.fake.ahead += 7 * DAY
        with mock.patch.dict("os.environ", {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
            self.week()
        self.assertEqual(self.the_lines()[3][1], "person")
        self.fake.ahead += 7 * DAY
        with mock.patch.dict("os.environ", {"GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "2"}):   # "Re-run jobs": a person
            self.week()
        self.assertEqual(self.the_lines()[4][1], "person")
        self.assertEqual([line.split()[1] for line in self.lines("alive.txt")], ["complete", "complete"])
        self.no_names()

    # ------------------------------------------------------------ the week
    def test_a_week_then_nothing_then_the_next_week(self):
        text = self.week()
        self.assertEqual(len(self.fake.paid), 4, self.fake.paid)
        self.assertRegex(text.splitlines()[-1], r"run 0001: complete; 16\.0 minutes, 1\.33 of 30 dollars; page: \S+/index\.html; text: \S+/digest\.txt; this program is of \d+ \w+ 20\d\d, \d+ days old$")
        doc = self.session("m1q-36")
        self.assertEqual((doc["state"], doc["rows_with_records"], doc["rows_without_number"]), ("complete", 3, []))
        self.assertEqual(doc["money"]["billed"], round(2 * 4 * 0.083, 2))
        self.assertEqual(len(self.lines("hooked.txt")), 2, "the hook gets each complete folder once")
        self.assertEqual(self.lines("told.txt"), [], "nothing changed, nobody is told")
        names = {name for name in self.fake.objects if name.startswith("edge-llm-bench/week/")}
        self.assertEqual(sum(name.startswith("edge-llm-bench/week/raw/") for name in names), 2)
        self.assertIn("edge-llm-bench/week/summary/0001.csv", names)
        self.assertEqual({method for method, _ in self.fake.calls} - {"GET", "POST", "PUT"}, set(), "nothing is deleted")
        for _ in range(2):
            self.assertIn("nothing due", self.week())
        self.assertEqual(len(self.fake.paid), 4, "a week is paid once")
        self.fake.ahead += 7 * DAY - 3600       # the scheduler comes an hour early
        self.assertIn("run 0002: complete", self.week())
        self.assertEqual(len(self.fake.paid), 8)
        self.assertEqual(len(self.lines("hooked.txt")), 4)

    def test_the_page_knows_where_the_files_of_my_list_came_from(self):
        self.settings(devices=["m1q-36"])
        self.write_list(self.counted_rows())
        self.week()
        page = self.folder / "cloud-week-results" / "page" / "index.html"
        self.assertIn("Tiny", page.read_text())
        self.assertNotIn("whether anybody can download", page.read_text())

    def test_first_is_one_phone_once(self):
        (self.folder / "matrices").mkdir()
        self.write_list([LITERT.format(CPU, "tiny") + " turns=first", LLAMA.format("", "tiny") + " turns=first"],
                        "matrices/ddp-first-v1")
        text = self.week("--first")
        self.assertEqual(len(self.fake.paid), 1)
        self.assertRegex(text.splitlines()[-1], r"run 0001: complete; 4\.0 minutes, 0\.33 of 30 dollars")
        self.assertEqual(self.session("first-m1q-36")["rows_without_number"], [])
        self.assertIn("has its first result", self.week("--first"))
        self.assertEqual(len(self.fake.paid), 1, "--first a second time is not a second bill")
        self.assertIn("run 0002: complete", self.week())        # the week is due all the same

    def test_an_upload_that_is_cut_off_leaves_nothing(self):
        """A start may be killed in the middle of an upload. The bucket of these tests then holds no empty file."""
        with socket.create_connection(self.fake.server.server_address) as line:
            line.sendall(b"POST /upload/storage/v1/b/made-up-bucket/o?uploadType=media&name=half HTTP/1.1\r\nContent-Length: 10\r\n\r\nfour")
            line.shutdown(socket.SHUT_WR)
            self.assertEqual(line.recv(100), b"")
        self.assertNotIn("half", self.fake.objects)

    def test_cut_off_and_taken_up(self):
        over = threading.Event()
        self.fake.behave["cpu"] = over.is_set
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: len(self.fake.paid) >= 2)
        process.send_signal(signal.SIGTERM)
        text = process.communicate(timeout=250)[0]
        over.set()
        self.assertEqual(process.returncode, 1, text)
        self.assertIn("was cut off here; its jobs in the cloud go on, and the next call takes it up", text.splitlines()[-1])
        self.assertIn("run 0001: complete", self.week())
        self.assertEqual(len(self.fake.paid), 4, "the jobs of the first start are not paid again")
        self.assertEqual(len(self.lines("hooked.txt")), 2)

    def test_killed_without_a_word(self):
        over = threading.Event()
        self.fake.behave["cpu"] = over.is_set
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: len(self.fake.paid) >= 2)
        process.kill()
        process.communicate()
        over.set()
        self.assertIn("another start works on run 0001", self.week())
        self.fake.ahead += 16 * 60          # its lease has run out
        self.assertIn("run 0001: complete", self.week())
        self.assertEqual(len(self.fake.paid), 4)

    def test_two_starts_and_a_lost_answer(self):
        self.fake.lose_answers = 3
        one, two = (self.fake.start(self.folder / "cloud-week.json") for _ in range(2))
        texts = [p.communicate(timeout=200)[0].splitlines()[-1] for p in (one, two)]
        self.assertEqual([one.returncode, two.returncode], [0, 0], texts)
        self.assertEqual(sum("run 0001: complete" in t for t in texts), 1, texts)
        self.assertEqual(sum("another start" in t for t in texts), 1, texts)
        self.assertEqual(len(self.fake.paid), 4, "a create whose answer was lost is asked for again, and is one session")

    # ------------------------------------------------------------ the money
    def test_the_limit_cuts_the_last_model_on_the_last_phone(self):
        self.write_list([LITERT.format(CPU, "tiny") + " turns=a", LITERT.format(CPU, "tiny").replace("org/Tiny", "org/Other") + " turns=b"])
        # a job costs 0.33 and at most 0.083 x (its time limit of 10 minutes + 3) = 1.08: three fit into 1.80
        self.settings(dollars_per_week=1.8)
        text = self.week(code=3)
        self.assertEqual([re.sub(r"^elb-0001-|-1-[0-9a-f]{8}$", "", s) for s in sorted(self.fake.paid)],
                         ["m1q-36-a", "m1q-36-b", "tokay-35-a"])
        self.assertIn("the limit cut the list", text.splitlines()[-1])
        self.assertIn("over the limit, not measured: tokay-35-b", text)
        doc = self.session("tokay-35")
        self.assertEqual([(r["row"].split()[2], r["reason"]) for r in doc["rows_without_number"]],
                         [("org/Other", "over the limit of 1.8 dollars")])
        self.assertLessEqual(doc["money"]["week_so_far"], 1.8)
        self.assertEqual(len(self.lines("hooked.txt")), 2, "what was measured goes out")
        self.assertIn("nothing due", self.week())

    def test_a_model_the_money_does_not_pay_for(self):
        """Of the bench's own list, by the estimate and before anything is sent: here the minute gets dearer after the first week."""
        self.write_list([LITERT.format(CPU, "tiny") + " turns=a", *(
            row.replace("org/Tiny", "org/Other").replace("runs=1 cooldown=0", "runs=3 cooldown=300") + " turns=b"
            for row in (LITERT.format(CPU, "tiny"), LLAMA.format("", "tiny")))])
        (self.fake.tools / "sleep").write_text('#!/bin/sh\n[ "$1" = 300 ] || exec /bin/sleep "$1"\n')      # nobody waits five minutes
        (self.fake.tools / "sleep").chmod(0o755)
        with mock.patch.dict("os.environ", FAKE_OWN_LIST="1"):
            self.settings(devices=["m1q-36"])
            self.assertIn("run 0001: complete", self.week())
            self.settings(devices=["m1q-36"], dollars_per_minute=2)
            for run in ("0002", "0003"):
                self.fake.ahead += 7 * DAY
                self.assertIn(f"run {run}: the limit cut the list; 4.0 minutes, 8.00 of 30 dollars", self.week(code=3).splitlines()[-1])
                doc = self.session("m1q-36")
                self.assertEqual((doc["state"], doc["rows_planned"], doc["rows_with_records"], doc["list"]["over_limit"]), ("complete", 3, 1, ["b"]))
                self.assertEqual([(r["row"].split()[1], r["reason"]) for r in doc["rows_without_number"]],
                                 [(runtime, "over the limit of 30 dollars by the estimate") for runtime in ("litert-lm", "llama.cpp")])
                told = [line for line in self.lines("told.txt") if "gave no number for what had one before: " in line]
                self.assertEqual(len(told), 1, "told once, not every week")
            text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1]
        self.assertEqual(text.splitlines()[-1], "cloud-week: dry run, nothing was started or billed")
        self.assertEqual(told, ["m1q-36 gave no number for what had one before: all rows of b (over the limit of 30 dollars by the estimate)."])
        self.assertIn("\n  not in this week, over the limit by the estimate: b\n", text)
        self.assertNotIn("left out", text)
        self.assertIn("over the limit, not measured: m1q-36-b", text)
        self.assertNotIn("all jobs are within the limit", text)
        self.assertEqual(len(self.fake.paid), 4)

    def test_a_second_job_with_each_runtimes_own_file(self):
        """On the first phone alone, beside the first models and not one of them; and the first to be left out when a week would pass its cost limit."""
        self.write_list([LITERT.format(CPU, "tiny") + " turns=a", LITERT.format(CPU, "tiny").replace("org/Tiny", "org/Other") + " turns=b",
                         LITERT.format(CPU, "own") + " turns=a-own", LLAMA.format("", "own") + " turns=a-own"])
        paid = lambda: [re.sub(r"^elb-000\d-|-1-[0-9a-f]{8}$", "", name) for name in self.fake.paid]  # noqa: E731
        self.settings(models=1)
        with mock.patch.dict("os.environ", FAKE_OWN_LIST="1"):
            text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1]
            self.assertEqual(text.count("  not in this week, further down in the list: b\n"), 2, text)
            self.settings(models={"m1q-36": 1})
            self.assertEqual(self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1].count("further down in the list: b\n"), 1)
            self.settings(models=1)
            self.assertIn("run 0001: complete", self.week())
            self.assertEqual(sorted(paid()), ["m1q-36-a", "m1q-36-a-own", "tokay-35-a"])
            self.assertEqual([self.session(phone)["rows_with_records"] for phone in ("m1q-36", "tokay-35")], [3, 1])
            self.settings(models=1, dollars_per_week=1.5)       # a job costs 0.33 and at most 1.08: two fit
            self.fake.ahead += 7 * DAY
            self.assertIn("run 0002: the limit cut the list", self.week(code=3))
        self.assertEqual(sorted(paid()[3:]), ["m1q-36-a", "tokay-35-a"])
        self.assertIn("m1q-36 gave no number for what had one before: all rows of a-own (over the limit of 1.5 dollars).", self.lines("told.txt"))

    def test_the_money_of_the_first_run_counts_for_the_week(self):
        (self.folder / "matrices").mkdir()
        self.write_list([LITERT.format(CPU, "tiny") + " turns=first"], "matrices/ddp-first-v1")
        self.settings(dollars_per_week=1.2)
        self.week("--first")
        self.assertIn("run 0002: the limit cut the list; 0.0 minutes, 0.33 of 1.2 dollars", self.week(code=3).splitlines()[-1])
        self.assertEqual(len(self.fake.paid), 1)
        self.assertIn("nothing due", self.week())       # tried again after six hours, not before

    def test_a_lower_limit_holds_for_a_run_that_has_begun(self):
        self.fake.hub_says["tiny"] = 503
        self.assertIn("the Hub sends no more data", self.week(code=1).splitlines()[-1])
        self.assertEqual({c["limit"] for c in self.state("claim.json").values()}, {30})
        self.fake.hub_says.clear()
        self.settings(dollars_per_week=0.5)
        self.assertIn("run 0001: the limit cut the list; 0.0 minutes, 0.00 of 0.5 dollars", self.week(code=3).splitlines()[-1])
        self.assertEqual(self.fake.paid, [])

    def test_the_price_of_april_2027(self):
        """The limit holds without a hand: a minute counts what Google's list names for the day. A month before, and when it comes, it is told."""
        self.settings(devices=["m1q-36"], dollars_per_minute=None)
        begin, seen = settings.NEXT_FROM - time.time() - 36 * DAY, []
        for week_ in range(8):          # 36, 29, 22, 15, 8 and 1 days before, 6 and 13 after
            self.fake.ahead = begin + week_ * 7 * DAY
            self.week()
            seen.append((self.session("m1q-36")["money"]["price_per_minute"], sum("this program counts" in line for line in self.lines("told.txt"))))
        self.assertEqual(seen, [(0.083, 0)] * 2 + [(0.083, 1)] * 4 + [(0.2, 2)] * 2)
        self.assertEqual(set(self.lines("told.txt")), {
            "From 1 April 2027 on, this program counts 0.2 dollars for a minute on a cloud phone, as Google's price list says, and not 0.083. The limit of "
            "30 dollars stays and pays for fewer models then. For the same rows, dollars_per_week has to be about 72."})

    def test_the_limit_cuts_a_model_on_every_phone(self):
        self.same_first_models(Path(settings.ROOT, "matrices"))
        few = self.same_first_models(Path(settings.ROOT, "scripts/testdata/cloud-week"))
        self.assertGreaterEqual(few, min(settings.DEFAULTS["models"].values()) - 1)

    def same_first_models(self, folder):
        parts, listed = {}, {}
        for phone, begins in (("m1q-36", "android "), ("iphone16pro-18-3", "ios ")):
            weekly = Path(folder, Path(settings.LISTS[settings.kind_of(phone)]).name).read_text().splitlines()
            every = [line for line in weekly if line.startswith(begins)]
            listed[phone] = set(map(release.label_of, every))
            rows, _ = release.first_models(every, settings.models_of(settings.DEFAULTS, phone))
            parts[phone] = [{"rows": list(job)} for _, job in itertools.groupby(rows, lambda row: release.options(row)["turns"])]
        jobs = week.in_order(parts)
        models = [release.model_of(job["rows"]) for job in jobs if not release.is_second(job["rows"][0])]
        self.assertEqual(models, sorted(models, key=models.index), "the jobs of one model stand together")
        # a model that one kind of phone has no file for stands in one list alone; the others stand in the same order
        both = set.intersection(*listed.values())
        first, other = ([name for name in dict.fromkeys(release.label_of(job["rows"][0]) for job in part) if name in both] for part in parts.values())
        few = min(len(first), len(other))
        self.assertEqual(first[:few], other[:few], "the first models of our two lists are the same")
        self.assertTrue(all(release.is_second(job["rows"][0]) for job in jobs[len(models):]), "a model's second job stands behind all others")
        return few

    def test_the_number_of_models_for_a_kind_of_phone(self):
        for given, want in ((3, (3, 3, 3)), (settings.DEFAULTS["models"], (6, 4, 4)), ({}, (6, 4, 4)), ({"iphone": 3}, (6, 4, 3)), ({"android": 6}, (6, 6, 4)),
                            ({"tokay-35": 6}, (6, 6, 4)), ({"iphone": 2, "tokay-35": 1}, (6, 1, 2)), ({"android": 6, "tokay-35": 4}, (6, 4, 4))):
            self.assertEqual(tuple(settings.models_of({"models": given}, x) for x in ("m1q-36", "tokay-35", "iphone16pro-18-3")), want, given)

    def test_the_texts_name_the_defaults(self):
        """A limit or a phone that changes in settings.py changes here too, or a reader sets up another week than the one that runs."""
        normal, new = settings.LIMITS["normal"], settings.LIMITS["release"]
        guide, readme = (" ".join(Path(settings.ROOT, name).read_text().split()) for name in ("docs/cloud-week.md", "README.md"))
        self.assertIn(f"`dollars_per_week` is the limit: {normal} dollars, and {new} in a week with a new release.", guide)
        self.assertIn(f"costs at most {normal} dollars. A new LiteRT-LM release is measured beside the old one for two weeks, "
                      f"or for up to four when the two could not be compared, and each of these weeks costs at most {new}.",
                      readme)
        self.assertIn(f"a week at most {normal} ({new} with a new LiteRT-LM release)", readme)
        self.assertIn(f'set `"dollars_per_week": {json.dumps(settings.NEXT_LIMITS)}`', guide)
        self.assertIn(f"| `dollars_per_minute` | `{settings.PRICE}`, from April 2027 `{settings.NEXT_PRICE}` |", guide)
        for key in ("dollars_per_week", "devices", "days_between_runs", "models"):
            self.assertIn(f"| `{key}` | `{json.dumps(settings.DEFAULTS[key])}` |", guide)

    # ------------------------------------------------------------ the bench's own lists
    def test_the_lists_of_this_repository(self):
        """Each names the pinned builds, says how large its files are, and has launches enough for an order."""
        pins = json.loads(Path(settings.ROOT, "android/engine-pins.json").read_text())["android_pins"]
        for path in (settings.LISTS["android"], settings.FIRST_LISTS["android"]):
            path = Path(settings.ROOT, path)
            rows, named = android.rows_of(path, True), json.loads(path.with_suffix(".files.json").read_text())
            self.assertEqual(release.as_pinned(rows, {"android_pins": pins}, self.fail), rows)
            self.assertEqual(android.listed_files(str(path), rows), (named, {}))    # every file of the list, and no question to the Hub
            for row in rows:
                _, runtime, model, task, opts = parse_line(row)
                self.assertRegex(named[model][opts["file"]]["sha256"], "^[0-9a-f]{64}$", row)
                cache = runtime == "litert-lm" or opts.get("backend") == "gpu" and not task.startswith("native-benchmark")
                self.assertGreaterEqual(int(opts["runs"]) - cache, 3, f"three launches count: {row}")
                self.assertTrue(opts["turns"], row)

    def test_a_list_can_name_the_models_that_a_week_takes_first(self):
        """The rows stay where they are, for a version from before this line: it reads the newest list too, and takes the first models of the file."""
        labels = lambda rows: list(dict.fromkeys(map(release.label_of, rows)))  # noqa: E731
        rows = [f"{LITERT.format(CPU, name)} turns={name}" for name in ("a", "b", "c", "a-own")]
        self.write_list(rows)
        path = self.folder / "my.cells"
        self.assertEqual(release.taken_first(path, rows), rows, "a list whose head names none")
        path.write_text(f"# A list.\n{release.TAKEN_FIRST} a, c\n" + path.read_text())
        self.assertEqual((android.rows_of(path), release.taken_first(path, rows)), (rows, [rows[0], rows[2], rows[1], rows[3]]))
        for path in (Path(settings.ROOT, settings.LISTS["android"]), Path(settings.ROOT, "scripts/testdata/cloud-week/ddp-weekly-v1.cells")):
            rows = android.rows_of(path)
            now = release.taken_first(path, rows)
            self.assertEqual((sorted(now), [row for row in now if release.is_second(row)]), (sorted(rows), [row for row in rows if release.is_second(row)]))
            for line in path.read_text().splitlines():
                if line.startswith(release.TAKEN_FIRST):
                    names = [name.strip() for name in line.removeprefix(release.TAKEN_FIRST).split(",")]
                    self.assertEqual(labels(now)[:len(names)], names, "the models that the head of the list names come first")
        self.assertLess(labels(now).index("gemma-4-e4b"), labels(rows).index("gemma-4-e4b"), "it is taken earlier than it stands")

    def test_the_first_models_of_a_list(self):
        rows = [LITERT.format(CPU, "tiny") + " turns=a", LLAMA.format("", "tiny") + " turns=a", LITERT.format(CPU, "b") + " turns=b",
                LITERT.format(CPU, "c").replace("org/Tiny", "org/Other")]
        self.assertEqual(release.first_models(rows, 1), (rows[:2], ["b", "other"]))
        self.assertEqual(release.first_models(rows, 5), (rows, []))
        for limit, models in ((9, 3), (7.2, 3), (7, 2), (4, 1), (0.1, 1)):      # a phone's part of 9 dollars is 3, and a quarter more
            self.assertEqual(release.affordable(rows, {"a": 1, "b": 1, "other": 1}, limit, 3), models, limit)
        own = LITERT.format(CPU, "own") + " turns=a-own"
        self.assertEqual(release.first_models([*rows, own], 1), ([*rows[:2], own], ["b", "other"]), "a second job is no model")
        self.assertEqual(release.affordable([*rows, own], {"a": 1, "b": 1, "other": 1}, 9, 3), 3)
        named = [*rows[:3], f"{rows[2]} beside=own-one-0123abcd", rows[3], f"{rows[3]} beside=own-one-0123abcd"]
        self.assertEqual(release.affordable(named, {"a": 1, "b": 1, "other": 1}, 0.1, 3), 2, "up to the first model with a build of one's own")
        self.assertEqual(release.affordable([*named, f"{rows[3]} beside=own-two-0123abcd"], {"a": 1, "b": 1, "other": 1}, 0.1, 3), 3, "with each of them")

    def test_a_short_limit_takes_new_versions_before_models(self):
        jobs = [{"name": name.upper(), "minutes": 2, "pinned_only": {"name": name, "minutes": 1}} for name in "abc"]
        for limit, want in ((7, "ABC"), (6.9, "ABc"), (5.4, "Abc"), (4.4, "abc"), (3.4, "ab"), (2.4, "a"), (1.4, "")):
            money = SimpleNamespace(limit=limit, price=1, most=lambda job: 1.5 * job["minutes"])
            self.assertEqual("".join(form["name"] for form in cloud.Cloud.forms(money, jobs) if form), want, limit)

    def test_a_short_limit_takes_second_jobs_first(self):
        jobs = [{"name": name.upper(), "minutes": 2, "pinned_only": {"name": name, "minutes": 1}} for name in "abs"]
        jobs[2]["second"] = jobs[2]["pinned_only"]["second"] = True
        for limit, want in ((7, "ABS"), (6.9, "ABs"), (5.4, "AB"), (4.9, "Ab"), (3.4, "ab"), (2.4, "a")):
            money = SimpleNamespace(limit=limit, price=1, most=lambda job: 1.5 * job["minutes"])
            self.assertEqual("".join(form["name"] for form in cloud.Cloud.forms(money, jobs) if form), want, limit)

    def test_the_money_gets_short_in_a_week_with_a_new_release(self):
        """The last job goes out without its new version, and every pinned row gets its number. A start that takes the run up
        finds the same job."""
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        # with minutes between two launches a launch more or less counts; this phone does not wait them out
        self.write_list([row.replace("cooldown=0", "cooldown=420" if "gpu" in row else "cooldown=150") for row in self.lines("my.cells")])
        (self.fake.tools / "sleep").write_text('#!/bin/sh\n[ "$1" = 420 ] || [ "$1" = 150 ] || exec /bin/sleep "$1"\n')
        (self.fake.tools / "sleep").chmod(0o755)
        self.settings(devices=["m1q-36"], dollars_per_week={"normal": 1, "release": 2.35})
        self.assertIn("over the limit, without the new version: m1q-36-gpu", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])
        over = threading.Event()
        self.fake.behave["gpu"] = over.is_set
        with mock.patch.object(fake_cloud, "MINUTES", 10):
            process = self.fake.start(self.folder / "cloud-week.json")
            self.wait_for(lambda: len(self.fake.paid) == 2)
            process.kill()
            process.communicate()
            self.fake.ahead += 16 * 60          # the lease of the dead start runs out
            over.set()
            text = self.week(code=3)
        doc = self.session("m1q-36")
        self.assertEqual((doc["state"], doc["rows_planned"], doc["rows_with_records"], len(self.fake.paid)), ("complete", 5, 4, 2))
        self.assertEqual([(r["row"].split()[-1], r["reason"]) for r in doc["rows_without_number"]], [("beside=v0.22.0", "over the limit of 2.35 dollars")])
        self.assertEqual([len(job["rows"]) for job in doc["jobs"]], [3, 1])
        self.assertIn("the limit cut the list", text.splitlines()[-1])

    def test_the_money_gets_short_for_a_row_on_the_cpu(self):
        """Without the new version beside it, the pinned row has one start less in the text. It is the same row, and it has its number."""
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        # with minutes between two launches a launch more or less counts; this phone does not wait them out
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1 cooldown=0", "runs=2 cooldown=300") + " turns=cpu"])
        (self.fake.tools / "sleep").write_text('#!/bin/sh\n[ "$1" = 300 ] || exec /bin/sleep "$1"\n')
        (self.fake.tools / "sleep").chmod(0o755)
        self.settings(devices=["m1q-36"])
        self.week()
        most = float(re.search(r"\n  m1q-36-cpu +1 +\S+ +\S+ +(\S+)", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])[1])
        self.fake.ahead += 7 * DAY
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.settings(devices=["m1q-36"], dollars_per_week={"normal": 1, "release": round(most + 0.02, 2)})
        self.assertIn("sent without its new versions", self.week(code=3))
        doc = self.session("m1q-36")
        self.assertEqual((doc["rows_planned"], doc["rows_with_records"]), (2, 1))
        self.assertEqual([r["row"].split()[-1] for r in doc["rows_without_number"]], ["beside=v0.22.0"])
        self.assertEqual([line for line in self.lines("told.txt") if "gave no number" in line and "v0.22.0" not in line], [])

    def test_a_list_that_is_newer_than_the_pins(self):
        said, pins = [], {"android_pins": {"litert-lm": "v0.20.0", "llama.cpp": "b13368"}}
        rows = [LITERT.format(GPU, "tiny"), LITERT.format(CPU, "tiny"), LLAMA.format("backend=gpu engine-build=b13368-snapdragon", "tiny")]
        self.assertEqual(release.as_pinned(rows, pins, said.append), [rows[0].replace("v0.21.0-pregpu", "v0.20.0-pregpu"), *rows[1:]])
        self.assertEqual(said, ["the list names v0.21.0-pregpu; this version of the bench runs its pinned v0.20.0-pregpu"])

    # ------------------------------------------------------------ what goes wrong on the way
    def test_no_phone_comes(self):
        self.settings(devices=["m1q-36"])
        self.fake.behave["cpu"] = "no phone"
        text = self.week(code=1)
        self.assertEqual(sum("-cpu-" in s for s in self.fake.paid), 2, "tried once more, then given up")
        self.assertIn("no phone came", text)
        self.assertRegex(text.splitlines()[-1], r"run 0001: a part is missing: m1q-36-cpu\S*: no phone came")
        self.assertNotIn(" more, see above", text.splitlines()[-1], "one job is one thing that is missing")
        doc = self.session("m1q-36")
        self.assertEqual((doc["state"], doc["money"]["billed"]), ("partial", 0.33), "waiting for a phone costs nothing")
        self.assertEqual(len(doc["rows_without_number"]), 2)
        self.assertEqual(len(self.lines("hooked.txt")), 1, "a folder with some numbers goes out")

    def test_no_phone_comes_and_the_start_is_killed(self):
        """A job's time is counted from the day the platform took it, not from the last start of the command."""
        self.settings(devices=["m1q-36"])
        self.fake.behave["cpu"], self.fake.jump = "no phone", 0
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: len(self.state(".made.json")) == 2)
        process.kill()
        process.communicate()
        self.fake.behave["cpu"] = 1
        self.fake.ahead += 3600
        text = self.week()
        self.assertRegex(text, r"m1q-36-cpu: not over after \d+ minutes, cancelled")
        self.assertIn("run 0001: complete", text)
        self.assertEqual(sum("-cpu-" in s for s in self.fake.paid), 2, "the job is tried once more")

    def test_the_platform_fails_once(self):
        self.settings(devices=["m1q-36"])
        self.fake.behave["cpu"] = "error"
        self.assertIn("the phone could not be reached", self.week(code=1))
        self.assertEqual(sum("-cpu-" in s for s in self.fake.paid), 2)
        self.fake.behave["cpu"] = "fail"
        self.fake.ahead += 7 * DAY
        self.assertIn("the program did not start", self.week(code=1))
        self.assertEqual(sum("-0002-" in s and "-cpu-" in s for s in self.fake.paid), 1, "a job that ran is not paid twice")

    def test_a_row_that_crashes(self):
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu", LLAMA.format("", "crash") + " turns=cpu"])
        self.settings(devices=["m1q-36"])
        self.assertIn("run 0001: a part is missing: m1q-36: 1 row ran and gave no number; ", self.week(code=1).splitlines()[-1])
        doc = self.session("m1q-36")
        self.assertEqual((doc["state"], doc["rows_with_records"]), ("partial", 1))
        self.assertEqual([r["reason"] for r in doc["rows_without_number"]], ["every run failed, exit code 3"])

    def test_two_files_of_one_model(self):
        """Their records have one name up to the time: the job that failed has none."""
        rows = [row + f" turns={file}" for file in ("w4", "w8") for row in (LITERT.format(CPU, file), " ".join(LLAMA.format("", file).split()))]
        self.write_list(rows)
        self.settings(devices=["m1q-36"])
        self.fake.behave["w8"] = "fail"
        self.week(code=1)
        doc = self.session("m1q-36")
        self.assertEqual([(r["row"], r["reason"]) for r in doc["rows_without_number"]],
                         [(row, "the program did not start") for row in (rows[2], rows[3] + " engine-build=b13368-snapdragon")])
        files = list(self.folder.glob("cloud-week-results/raw/*/app-path-android/*.json"))
        self.assertEqual((doc["rows_with_records"], doc["records"], len(files)), (2, 2, 2))
        self.assertRegex(self.lines("told.txt")[0], r"is not complete on m1q-36: m1q-36-w8: the program did not start\.$")

    def test_no_two_jobs_have_one_name(self):
        """Results and money hang on it. Two files of one model without turns=, two labels alike in the letters that a name can
        hold, and two that differ in a dot: six jobs, six numbers. A row that stands there twice stops before anything is paid."""
        long = "the-same-words-in-the-first-forty-letters-"
        labels = ["", "", f" turns={long}1", f" turns={long}2", " turns=q3.5", " turns=q3-5"]
        rows = [LITERT.format(CPU, f"file{n}") + label for n, label in enumerate(labels)]
        self.settings(devices=["m1q-36"])
        self.write_list([*rows, rows[0]])
        self.assertIn("nothing was billed: my.cells:7: duplicate cell (first at line 1)", self.week(code=2))
        self.write_list(rows)
        self.week()
        doc = self.session("m1q-36")
        self.assertEqual((len(self.fake.paid), doc["rows_with_records"], doc["rows_without_number"]), (6, 6, []))
        names = [job["name"] for job in doc["jobs"]]
        self.assertEqual((len(set(names)), [name for name in names if len(name) > 40]), (6, []))

    def test_a_long_label_with_a_new_version_beside_it(self):
        """The job without the new version has the name of the whole one, or the limit would drop the model and not the version."""
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.write_list([LITERT.format(CPU, file) + f" turns=the-same-words-in-the-first-forty-letters-{file}" for file in ("w4", "w8")])
        self.settings(devices=["m1q-36"])
        self.week()
        plan, = self.state("plan-m1q-36.json").values()
        self.assertEqual([(len(part["rows"]), len(part["pinned_only"]["rows"]), part["pinned_only"]["name"] == part["name"],
                           cloud.plain(part["rows"][0]) == cloud.plain(part["pinned_only"]["rows"][0])) for part in plan["parts"]],
                         [(2, 1, True, True)] * 2)

    def test_executorch_in_turns_with_the_others(self):
        self.fake.executorch(ET, 1250, 4080)
        self.write_list([row + " turns=cpu" for row in (LITERT.format(CPU, "tiny"), " ".join(LLAMA.format("", "tiny").split()), EXECUTORCH)])
        self.settings(devices=["m1q-36"])
        self.assertIn("run 0001: complete", self.week())
        doc = self.session("m1q-36")
        self.assertEqual((doc["rows_with_records"], doc["rows_without_number"], len(self.fake.paid)), (3, [], 1))
        self.assertEqual(doc["engines"], {"executorch": [ET], "litert-lm": ["v0.21.0"], "llama.cpp": ["b13368-snapdragon"]})
        got = json.loads(next(self.folder.glob("cloud-week-results/raw/*/app-path-android/executorch*.json")).read_text())
        self.assertEqual((got["metrics"]["promptTokensPerSecond"], got["metrics"]["decodeTokensPerSecond"]), (819.2, 62.5))
        self.assertEqual(got["model"]["sha256"], hashlib.sha256(f"content of {PTE}.pte".encode()).hexdigest(), "read on the phone")
        self.assertIn(f"org/Made@main/Tiny/{PTE}.pte", got["provenance"]["modelProvenance"])
        self.assertEqual(got["conditions"]["warm"], False)
        self.assertNotIn("text", " ".join(got.get("flags") or []))

    def test_executorch_only_when_the_settings_ask_for_it(self):
        self.fake.executorch(ET, 1250, 4080)
        plain = [row + " turns=cpu" for row in (LITERT.format(CPU, "tiny"), " ".join(LLAMA.format("", "tiny").split()))]
        waiting = f"{settings.ASKED} {EXECUTORCH} turns=cpu"
        self.write_list([*plain, EXECUTORCH])
        self.put("my.cells", "\n".join([*plain, waiting.replace("runs=1 cooldown=0", "runs=9 cooldown=60")]) + "\n")
        seen = {}
        for on in (None, False, True):
            self.settings(devices=["m1q-36"], **({} if on is None else {"executorch": on}))
            code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
            self.assertEqual(code, 0, text)
            seen[on] = [line.partition("about ")[::2] for line in text.splitlines() if "about " in line and " dollars" in line]
        self.assertEqual(seen[None], seen[False], "it is off without a word")
        (_, off), (_, other) = seen[False]
        self.assertEqual([words for words, _ in seen[True]], ["", "without ExecuTorch: "])
        self.assertEqual((seen[True][0][1].split(" dollars")[0], seen[True][1][1]), (other.split(" dollars")[0], off.split(" at ")[0]))
        self.assertGreater(float(other.split()[2]), float(off.split()[2]))
        self.put("my.cells", "\n".join([*plain, waiting]) + "\n")
        self.settings(devices=["m1q-36"])
        self.assertIn("run 0001: complete", self.week())
        doc = self.session("m1q-36")
        self.assertEqual((doc["rows_with_records"], doc["rows_without_number"], sorted(doc["engines"])), (2, [], ["litert-lm", "llama.cpp"]))
        self.settings(devices=["m1q-36"], executorch=True)
        self.fake.ahead += 7 * DAY
        self.assertIn("run 0002: complete", self.week())
        self.assertEqual(sorted(self.session("m1q-36")["engines"]), ["executorch", "litert-lm", "llama.cpp"])
        self.settings(devices=["m1q-36"], executorch="yes")
        self.assertIn("executorch: true or false", self.week(code=2))

    def test_no_price_for_an_executorch_that_cannot_be_had(self):
        """Who has not asked for it reads one line about it and no failure."""
        self.fake.pins["android_pins"]["executorch"] = ET
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu", EXECUTORCH])
        self.put("my.cells", f"{LITERT.format(CPU, 'tiny')} turns=cpu\n{settings.ASKED} {EXECUTORCH} turns=cpu\n")
        self.settings(devices=["m1q-36"])
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        said = [line for line in text.splitlines() if re.search("executorch|et_native", line, re.I)]
        self.assertEqual((code, said), (0, ['with ExecuTorch too ("executorch": true in the settings): no price, its engine build could not be fetched']))
        self.settings(devices=["m1q-36"], executorch=True)
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual(code, 1, text)
        self.assertIn(f"the rows of ExecuTorch {ET}: its build could not be fetched", text)
        self.assertIn("without ExecuTorch: about ", text)

    def test_the_other_price_beside_a_build_that_cannot_be_used(self):
        self.fake.executorch(ET, 1250, 4080)
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu", EXECUTORCH])
        self.put("my.cells", f"{LITERT.format(CPU, 'tiny')} turns=cpu\n{settings.ASKED} {EXECUTORCH} turns=cpu\n")
        for on in (False, True):
            self.settings(devices=["m1q-36"], executorch=on, engines=[
                {"label": "mine", "archive": "gs://made-up-builds/builds/no-such-file.tar.gz", "sha256": "0" * 64}])
            code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
            self.assertEqual((code, text.count("the build mine of the settings could not be used")), (1, 2), text)     # when it is asked for, and at the end
            self.assertRegex(text, r"(?m)^with(out)? ExecuTorch.*: about \d+ minutes, \d+\.\d\d dollars$")

    def test_a_dry_run_without_a_sign_in_prices_a_build_of_your_own(self):
        """Its archive cannot be read then: its rows are priced with the files of the pinned release, and the plan says so."""
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu", LLAMA.format("", "tiny") + " turns=cpu"])
        self.settings(devices=["m1q-36"], engines=[{"label": "mine", "archive": "gs://made-up-builds/builds/mine.tar.gz", "sha256": "a" * 64}])
        (self.fake.tools / "gcloud").write_text("#!/bin/sh\necho 'no account' >&2; exit 1\n")
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertRegex(text, r"\n  m1q-36-cpu +3 ")        # LiteRT-LM, llama.cpp and the build of your own
        self.assertIn("\n  The build mine of the settings was not read, because there is no sign-in here: the price counts it like "
                      "LiteRT-LM v0.21.0-pregpu, and its archive is not checked.\n", text)
        self.assertNotIn("could not be used", text)

    def test_the_list_of_the_bench_runs_executorch_only_when_asked(self):
        path = Path(settings.ROOT, settings.LISTS["android"])
        off, on = android.rows_of(path), android.rows_of(path, True)
        third = [row for row in on if row.split()[1] == "executorch"]       # none once its models are stopped
        self.assertEqual([row for row in on if row not in off], third)
        self.assertEqual(([row for row in on if row in off], settings.waits(path)), (off, bool(third)))
        self.assertEqual(iphone.model_list.WEEK_ASKED, settings.ASKED, "the mark that model_list.py writes is the one that a week reads")
        for n, row in enumerate(on):
            if row.split()[1] == "executorch":      # behind the CPU rows of its own job
                self.assertEqual((release.label_of(on[n - 1]), "backend=gpu" in on[n - 1]), (release.label_of(row), False))

    def test_the_list_of_the_bench_runs_dry_on_the_stand_in(self):
        fixed = Path(settings.ROOT, "scripts/testdata/cloud-week/ddp-weekly-v1.cells")       # has ExecuTorch rows among its first six models
        for path, lists in ((Path(settings.ROOT, settings.LISTS["android"]), {}), (fixed, {"android": str(fixed)})):
            for row in android.rows_of(path, True):
                words = row.split()
                self.fake.model(words[2], next(w for w in words if w.startswith("file="))[5:], b"a made-up model")
            self.settings(devices=["m1q-36"], lists=lists)
            with mock.patch.dict("os.environ", FAKE_OWN_LIST="1"):
                code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
            self.assertEqual(code, 0, text)
        self.assertRegex(text, r"(?m)^with ExecuTorch too .*: no price, its engine build could not be fetched$")

    def test_an_executorch_build_that_cannot_be_had(self):
        """It costs its own rows alone; so does a file that the list does not name."""
        self.fake.pins["android_pins"]["executorch"] = ET
        rows = [row + " turns=cpu" for row in (LITERT.format(CPU, "tiny"), EXECUTORCH)]
        self.write_list(rows)
        self.settings(devices=["m1q-36"])
        self.week(code=1)
        doc = self.session("m1q-36")
        self.assertEqual((doc["state"], doc["rows_with_records"], [r["row"] for r in doc["rows_without_number"]]), ("partial", 1, rows[1:]))
        self.assertRegex(self.lines("told.txt")[0], f"the rows of ExecuTorch {ET}: its build could not be fetched")
        self.fake.executorch(ET, 1250, 4080)
        files = json.loads((self.folder / "my.files.json").read_text())
        self.put("my.files.json", json.dumps({repo: names for repo, names in files.items() if not repo.startswith("own-export/")}))
        self.fake.ahead += 7 * DAY
        self.week()
        self.assertEqual([r["reason"] for r in self.session("m1q-36")["rows_without_number"]],
                         [android.REASONS["executorch-model-not-on-this-host"]])

    def test_an_executorch_row_that_a_listed_file_cannot_run(self):
        listed, named, alias = android.run_ddp.run_cell.parsers.executorch_listed, self.made_file(f"{PTE}.pte"), "et1.5.1-xnnpack-8da4w-g32-emb4"
        got = listed(named, f"{PTE}.pte", "native-benchmark-1024x256", alias)
        self.assertEqual((got["native"], got["contextTokens"], got["prompt"]), ((1024, 256), 2048, None))
        for file, task, name, words in ((f"{PTE}.pte", "short-chat", alias, "native-benchmark rows"),
                                        ("gemma-4-E2B-it-ET1.5.1-ctx2048.pte", "native-benchmark-1024x256", alias, "of Qwen 3 exports only"),
                                        ("Qwen3-Tiny.pte", "native-benchmark-1024x256", alias, "does not end in -ctx<N>.pte"),
                                        (f"{PTE}.pte", "native-benchmark-1024x256", "et9", "'et9' has no label")):
            with self.assertRaisesRegex(ValueError, words):
                listed(named, file, task, name)

    def test_the_build_of_executorch_from_its_archive(self):
        names = {"et_native_bench": b"a program", "llama_main": b"another", "NOTICE.txt": b"notice", "THIRD_PARTY_LICENSES.txt": b"licences"}
        info = {"runners": {name: {"commit": "c" * 40} for name in ("et_native_bench", "llama_main")}}
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            for name, data in {**names, "BUILD_INFO.json": json.dumps(info).encode(), "SHA256SUMS": b""}.items():
                one = tarfile.TarInfo(f"build/{name}")
                one.size = len(data)
                tar.addfile(one, io.BytesIO(data))
        sha = {name: hashlib.sha256(data).hexdigest() for name, data in names.items()}
        archive = {"name": "build.tar.gz", "bytes": len(packed.getvalue()), "sha256": "", "variant": "xnnpack", "files": sha}
        index = {"releases": [{"tag": "android-executorch-v1.5.1", "archives": [archive]}]}
        give = mock.patch.object(release.side_build_fetch.pin_bump, "download_archive",
                                 lambda tag, row, path, pause=None: path.write_bytes(packed.getvalue()))
        with give:
            archive["files"] = {**sha, "llama_main": "0" * 64}
            with self.assertRaisesRegex(ValueError, "llama_main is not the listed file"):
                release.fetch(str(self.folder / "bin"), "executorch", "v1.5.1", index, self.lines)
            self.assertEqual(list((self.folder / "bin").iterdir()), [], "nothing of it stays")
            archive["files"] = sha
            entry = release.fetch(str(self.folder / "bin"), "executorch", "v1.5.1", index, self.lines)
        self.assertEqual((entry["requested_tag"], entry["commit"], entry["et_native_bench_sha256"]), ("v1.5.1", "c" * 40, sha["et_native_bench"]))
        folder = self.folder / "bin/executorch-v1.5.1"
        self.assertEqual({p.name for p in folder.iterdir()}, {*names, "BUILD_INFO.json", "SHA256SUMS", release.ENTRY})
        self.assertEqual([bool((folder / name).stat().st_mode & 0o100) for name in ("et_native_bench", "NOTICE.txt")], [True, False])
        self.assertEqual(release.fetch(str(self.folder / "bin"), "executorch", "v1.5.1", {}, self.lines), entry, "fetched once")

    def test_a_file_the_hub_does_not_give(self):
        """It costs its own rows, on every phone, and nothing else."""
        self.write_list([LITERT.format(CPU, "tiny") + " turns=a", LLAMA.format("", "gone") + " turns=a", LITERT.format(CPU, "other") + " turns=b"])
        self.fake.hub_says["gone"] = 404
        text = self.week(code=1)
        self.assertIn("run 0001: a part is missing: m1q-36: org/Tiny-GGUF/gone.gguf: the Hub answers HTTP 404 (and 1 more, see above); 16.0 minutes", text.splitlines()[-1])
        for phone in ("m1q-36", "tokay-35"):
            doc = self.session(phone)
            self.assertEqual((doc["rows_with_records"], [r["reason"] for r in doc["rows_without_number"]]),
                             (2, ["org/Tiny-GGUF/gone.gguf: the Hub answers HTTP 404"]))
        self.assertRegex(self.lines("told.txt")[0], r"is not complete on m1q-36: org/Tiny-GGUF/gone\.gguf: the Hub answers HTTP 404\.$")

    def test_a_model_that_is_not_public(self):
        """HF_TOKEN opens its repository, with my.files.json beside the list and without. Without the token it costs its own rows and no
        others, and the dry run says so. The token stands in no line and in no file."""
        self.settings(devices=["m1q-36"])
        self.fake.private["me/Mine"] = token = "hf_made-up"
        for name, listed in (("mine", True), ("other", False)):
            why = f"me/Mine/{name}.litertlm: the Hub answers HTTP 401, and HF_TOKEN is not set"
            self.write_list([LITERT.format(CPU, "tiny") + " turns=a", LITERT.format(CPU, name).replace("org/Tiny", "me/Mine") + " turns=b"])
            if not listed:
                (self.folder / "my.files.json").unlink()
            for given in ("", f"{token}\n"):
                with mock.patch.dict("os.environ", HF_TOKEN=given):
                    code, plan = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
                    text = self.week(code=0 if given else 1)
                self.assertEqual((code, f"left out: litert-lm me/Mine native-benchmark-1024x256 backend=cpu: {why}\n" in plan, plan.count("m1q-36-")),
                                 (0, False, 2) if given else (1, True, 1), plan)
                self.assertEqual([row["reason"] for row in self.session("m1q-36")["rows_without_number"]], [] if given else [why])
                self.assertNotIn(token, plan + text)
                self.fake.ahead += 7 * DAY
        with mock.patch.dict("os.environ", HF_TOKEN="hf_of-somebody-else"):
            self.assertIn("me/Mine/other.litertlm: the Hub answers HTTP 401, with your HF_TOKEN\n", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])
        self.assertEqual(len([line for line in self.lines("told.txt") if "is not complete on m1q-36: me/Mine/" in line]), 2)
        self.fake.hub_says = {"Mine": 503, "Tiny": 503}
        self.fake.calls.clear()
        self.assertEqual(self.fake.week(self.folder / "cloud-week.json", "--dry-run")[0], 2)
        self.assertEqual(len(self.fake.calls), 4, "three tries for the first file, and one for the other")
        self.assertEqual([path for path in self.folder.rglob("*") if path.is_file() and token.encode() in path.read_bytes()], [])
        self.assertEqual([name for name, data in self.fake.objects.items() if token.encode() in data], [])
        with mock.patch.dict("os.environ", HF_TOKEN=f"{token}\x07"), self.assertRaisesRegex(files.NoFile, "^HF_TOKEN holds a character that no token has$"):
            files.token()

    def test_the_hub_is_down(self):
        self.fake.hub_says["tiny"] = 503
        for _ in range(2):
            self.assertIn("the Hub sends no more data", self.week(code=1).splitlines()[-1])
        self.assertEqual(self.fake.paid, [])
        self.fake.ahead += 2 * DAY
        text = self.week(code=1)
        self.assertRegex(text, r"run 0001: no number: m1q-36: .*the Hub sends no more data.*; 0\.0 minutes", "it is not waited for for ever")
        self.assertIn("run 0002 stopped: ", text.splitlines()[-1], "a run without a number is tried again")
        self.assertRegex(self.lines("told.txt")[0], "has no number from m1q-36 .*the Hub sends no more data")
        self.fake.hub_says.clear()
        self.fake.ahead += DAY
        self.assertIn("run 0002: complete", self.week())

    def test_a_number_that_is_not_there_any_more(self):
        self.settings(devices=["m1q-36"])
        self.week()
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        for build, what, name, gpu in (
                ("v0.22.0", "what is new in the list", "litert-lm v0.22.0", [("v0.21.0-pregpu", None), ("v0.22.0-pregpu", "v0.22.0")]),
                ("v0.21.0", "what had one before", "litert-lm", [("v0.22.0-pregpu", None)])):
            (self.fake.out / f"{build}.litert").write_text("cannot load the model\n")
            for _ in range(2):
                self.fake.ahead += 7 * DAY
                self.week(code=1)
                told = [line for line in self.lines("told.txt") if f"gave no number for {what}: " in line]
                self.assertEqual(len(told), 1, "told once, not every week")
            self.assertIn(f": {name} org/Tiny native-benchmark-1024x256 backend=cpu (", told[0])
            builds = [(release.options(row).get("engine-build"), release.options(row).get("beside")) for row in self.listed()]
            self.assertEqual(builds, [(None, None), ("v0.22.0", "v0.22.0"), ("b13368-snapdragon", None), *gpu],
                             "beside each other for two weeks, and longer only where the new version has no number")

    def test_a_row_whose_speed_does_not_count_has_no_number_and_says_why(self):
        """A flag keeps its run out of every number: the count, the text and the exit code say so, whatever speed it printed."""
        self.write_list([LITERT.format(CPU, "tiny"), LLAMA.format("", "tiny")])
        self.settings(devices=["tokay-35"])
        self.assertIn("complete, 2 of 2 rows have a number", self.week())
        for build in ("b14000", "b14000-snapdragon"):       # a release has both
            self.fake.llama(build, 822.5, 91.25, pinned=False, cpu=7)
        self.index(litert=["v0.21.0"], llama="b14000")
        (self.fake.out / "b14000.prompt").write_text(fake_cloud.bench_json(1000, 0, 822.5, 1, False))
        self.fake.ahead += 7 * DAY
        self.assertIn("partial, 2 of 3 rows have a number", self.week(code=1))
        self.assertEqual([line for line in self.lines("told.txt") if "gave no number" in line], [
            "tokay-35 gave no number for what is new in the list: llama.cpp b14000 org/Tiny-GGUF native-benchmark-1024x256 "
            "(it printed a speed that does not count: another token count than the cell's)."])

    def test_a_number_of_another_builds_cpu_library_stands_with_that_reason(self):
        """It is in no comparison of the versions. One whose program does not say its library counts on these phones, with a remark in its
        record."""
        self.write_list([LITERT.format(CPU, "tiny"), LLAMA.format("", "tiny")])
        self.settings(devices=["tokay-35"])
        self.week()
        for build in ("b14000", "b14000-snapdragon"):
            self.fake.llama(build, 822.5, 191.25, pinned=False)
        file, said = self.fake.out / "b14000.prompt", "app-path-android/llama.cpp*__besideb14000_*.json"
        whole = file.read_text()
        flags = lambda: [json.loads(path.read_text())["conditions"].get("protocolFlags") for path in sorted(self.folder.rglob(said))]     # noqa: E731
        file.write_text(f"load_backend: loaded CPU backend from {fake_cloud.DEV_DIR}/libggml-cpu-one.so\n{whole}")
        self.index(litert=["v0.21.0"], llama="b14000")
        self.fake.ahead += 7 * DAY
        self.assertIn("complete, 3 of 3 rows have a number", self.week())
        self.assertTrue(flags() and all(found == ["engine-part-of-another-build"] for found in flags()), flags())
        text = (self.folder / "cloud-week-results" / "page" / "digest.txt").read_text()
        self.assertIn("Not comparable with b13368: llama.cpp b14000 on the Pixel 9 (cloud), CPU, 2 numbers: with b14000 llama.cpp loaded a CPU "
                      "library from another build in these runs, so this number does not show this version.", text)
        self.assertIn("not ranked", text)
        self.assertNotRegex(text, r"(?m)^(Faster|Slower|Not decided yet).*b14000")
        file.write_text(whole)
        self.fake.ahead += 7 * DAY
        self.assertIn("complete, 3 of 3 rows have a number", self.week())
        self.assertIn(["engine-part-unread"], flags())

    def test_a_row_of_which_only_the_launch_that_builds_the_file_cache_ran_has_no_number(self):
        """The page shows none: each later launch crashed, as with a version that cannot load its own cache. Where no other launch failed, the
        number of such a launch stands, with a note."""
        rows = [LITERT.format(CPU, "once").replace("runs=1", "runs=4") + " turns=a", LITERT.format(CPU, "tiny") + " turns=b"]
        self.write_list(rows)
        self.settings(devices=["m1q-36"])
        self.assertIn("partial, 1 of 2 rows have a number", self.week(code=1))
        why = "only the launch that builds the engine's file cache printed a speed, and another one failed"
        self.assertEqual([(r["row"], r["reason"]) for r in self.session("m1q-36")["rows_without_number"]], [(rows[0], why)])
        folder = next(self.folder.glob("cloud-week-results/raw/*m1q-36*"))
        doc, records = cloud_week_import.read_folder(str(folder))       # Refused when it counts other rows than the week did
        self.assertEqual((len(records), doc["rows_with_records"]), (doc["records"], 1))

    def test_a_new_version_that_runs_nothing_is_one_name(self):
        """And not a dozen rows for each model: a chat takes no longer text."""
        rows = [form.format(more, "tiny").replace("org/Tiny", f"org/{name}") + f" turns={name}" for name in ("a", "b")
                for form, more in ((LITERT, CPU), (LITERT, GPU), (LLAMA, ""))]
        self.write_list(rows)
        self.settings(devices=["m1q-36"])
        for build in ("v0.22.0", "v0.22.0-pregpu"):
            self.fake.litert(build, 501.25, 33.75, pinned=False)
            (self.fake.out / f"{build}.litert").write_text("cannot load the model\n")
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.week(code=1)
        self.assertEqual([line for line in self.lines("told.txt") if "gave no number" in line], [
            "m1q-36 gave no number for what is new in the list: all rows of a, b with litert-lm v0.22.0 (it ran and printed no speed)."])

    def test_what_the_limit_leaves_out_is_told_in_the_second_week(self):
        """And every fourth week after the first. A model that never had a number too."""
        self.write_list([LITERT.format(CPU, "tiny") + " turns=a", *(
            row.replace("org/Tiny", "org/Other").replace("runs=1 cooldown=0", "runs=3 cooldown=300") + " turns=b"
            for row in (LITERT.format(CPU, "tiny"), LLAMA.format("", "tiny")))])
        self.settings(devices=["m1q-36"], dollars_per_minute=2)
        with mock.patch.dict("os.environ", FAKE_OWN_LIST="1"):
            for run in range(1, 10):
                self.week(code=3)
                told = [line for line in self.lines("told.txt") if "gave no number" in line]
                self.assertEqual(len(told), (run > 1) + (run - 1) // 4, run)
                self.fake.ahead += 7 * DAY
        self.assertEqual(set(told), {"m1q-36 gave no number for what the limit leaves out week after week: all rows of b (over the limit of 30 dollars by the estimate)."})

    def test_a_model_that_leaves_the_list_is_told(self):
        """Of the bench's own list, which changes without a hand: a new model stands above it, or it is taken out."""
        a, b, c = (LITERT.format(CPU, "tiny").replace("org/Tiny", f"org/{name}") + f" turns={name}" for name in "abc")
        self.settings(devices=["m1q-36"], models=2)
        with mock.patch.dict("os.environ", FAKE_OWN_LIST="1"):
            for rows in ([a, b], [c, a, b], [c, a, b], [c]):
                self.write_list(rows)
                self.week()
                self.fake.ahead += 7 * DAY
        self.assertEqual([line for line in self.lines("told.txt") if "gave no number" in line], [
            f"m1q-36 gave no number for what had one before: litert-lm org/{name} native-benchmark-1024x256 backend=cpu ({why})."
            for name, why in (("b", "it is no longer one of the first 2 models of the list"), ("a", "it is no longer in the list"))])

    def test_a_damaged_file_in_the_bucket(self):
        """The speeds of an earlier week cannot be read, so nobody would hear of a fall since then. Every run says so, until the file is gone."""
        self.settings(devices=["m1q-36"])
        name = "edge-llm-bench/week/raw/2026-12-01-cloud-week-m1q-36-android.tar.gz"
        self.fake.objects[name] = b"not a tar"
        words = f"The results in {name} cannot be read, so nothing is compared with them"
        for run in ("0001", "0002"):
            text = self.week(code=1)
            self.assertIn("not readable (ReadError), left out", text)
            self.assertIn(f"run {run}: a part is missing: {words}; 8.0 minutes", text.splitlines()[-1])
            self.assertEqual(self.lines("told.txt")[-1], f"{words}. Put a good copy of this file into the bucket, or delete it there.")
            self.assertEqual(self.session("m1q-36")["less"], self.lines("told.txt")[-1:])
            self.fake.ahead += 7 * DAY
        self.assertEqual(len(self.lines("told.txt")), 2)
        del self.fake.objects[name]
        self.assertIn("run 0003: complete; ", self.week())
        self.assertNotIn("less", self.session("m1q-36"))

    def test_less_than_was_asked_is_said_every_time(self):
        """None of these runs is "complete", and somebody is told. Two of them end with exit code 1 and a red job, every week until it is put right: a
        release of which one of two archives is there, and a list that names the pinned build while a newer one is out. An account that may not
        write over the newest page ends with 0."""
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        half = "LiteRT-LM v0.22.0 is published with one of its two Android builds only, so this run does not measure it", " A run measures it once both are there."
        named = ("LiteRT-LM v0.22.0 is not measured beside 1 row of the list, because engine-build= names another build there",
                 ' Take engine-build= out, or set "new_releases": false.')
        page = ("This account may not write over a file in the bucket, so page/index.html, page/digest.txt, page/changes.json there are still of an earlier run",
                " The right for it is storage.objects.delete.")
        row = LITERT.format(CPU, "tiny")
        for name, rows, (words, cure), code in (("half", [row], half, 1), ("named", [row.replace(CPU, f"{CPU} engine-build=v0.21.0"), LITERT.format(GPU, "tiny")], named, 1),
                                                ("page", [row], page, 0)):
            self.index(litert=["v0.21.0"] if name == "page" else ["v0.21.0", "v0.22.0"])
            if name == "half":
                path = self.fake.folder / "index.json"
                index = json.loads(path.read_text())
                del index["latest"]["android-arm64"]["v0.22.0"]["pregpu"]
                path.write_text(json.dumps(index))
            self.fake.overwrites = name != "page"
            self.settings(devices=["m1q-36"], name=name, results=f"results-{name}")
            self.write_list(rows)
            for run in ("0001", "0002"):
                with self.subTest(name=name, run=run):
                    before = len(self.lines("told.txt"))
                    said = (name, run) != ("page", "0001")      # the first page is written over nothing
                    text = self.week(code=code)
                    self.assertRegex(text.splitlines()[-1], rf"run {run}: complete; " if not said else
                                     rf"run {run}: {'a part is missing' if code else 'less than was asked'}: {re.escape(words)}; ")
                    self.assertEqual(self.lines("told.txt")[before:before + 1], [words + "." + cure] if said else [])
                    self.assertEqual(len(list(self.folder.glob(f"results-{name}/log/{run}-news-*.txt"))), code, "it turns the job of cloud-week.yml red")
                    self.assertEqual("1 rows have no row of the new release beside them" in text, name == "named", text)
                    self.fake.ahead += 7 * DAY

    def test_a_misspelled_row_stops_before_anything_is_paid(self):
        """It would be no row of any device, and the run would end as complete. No run is begun, so the repaired list is measured on the same day."""
        good, other = LITERT.format(CPU, "tiny"), LITERT.format(CPU, "other")
        self.write_list([good, other.replace("android", "adnroid"), other.replace("context-tokens", "context-tokns")])
        for arguments in (["--dry-run"], [], []):
            self.assertRegex(self.week(*arguments, code=2).splitlines()[-1],
                             "nothing was billed: my.cells:2: unknown platform 'adnroid'; my.cells:3: unknown option key 'context-tokns'$")
        self.assertEqual((self.fake.paid, self.state("claim.json"), len(self.lines("told.txt"))), ([], {}, 1), "told once a day")
        self.write_list([good, other])
        self.assertIn("run 0001: complete; ", self.week())

    def test_the_hook_fails(self):
        self.put("hook.sh", '#!/bin/sh\necho "" >> hooked.txt; echo "speed 31.75"; exit 7\n')
        text = self.week(code=1)
        self.assertRegex(text.splitlines()[-1], r"run 0001: complete; .*; the command of the setting hook failed for \S+-m1q-36-android "
                                                r"\(exit code 7\), \S+-tokay-35-android \(exit code 7\)$")
        self.assertRegex(self.lines("told.txt")[0], r"^The command of the setting hook failed for \S+-m1q-36-android \(exit code 7\), .*\. It gets a folder once")
        self.assertIn("nothing due", self.week())
        self.assertEqual((len(self.lines("hooked.txt")), len(self.lines("told.txt"))), (2, 1), "neither again")

    def test_stop(self):
        self.fake.behave.update({"cpu": 300, "gpu": 300})
        self.assertIn("nothing runs", self.week("--stop"))
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: len(self.fake.paid) == 4)
        text = self.week("--stop")
        self.assertIn("is told to stop", text)
        self.assertEqual(text.splitlines()[-1], "cloud-week: run 0001: stopped", "it waits until the other start has ended the run")
        text = process.communicate(timeout=250)[0]
        self.assertEqual(process.returncode, 4, text)
        self.assertIn("stopped with --stop", text)
        self.assertEqual(self.the_lines()[-1][1:3], ["person", "stopped: by hand"])
        self.assertEqual(len(self.fake.paid), 4, "a stopped job is not sent again")

    def test_stop_after_a_start_that_was_killed(self):
        self.fake.behave.update({"cpu": 300, "gpu": 300})
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: len(self.fake.paid) == 4)
        process.kill()
        process.communicate()
        process = self.fake.start(self.folder / "cloud-week.json", "--stop")
        time.sleep(1)
        self.assertIsNone(process.poll(), "the lease of the killed start still counts")
        self.fake.ahead += 16 * 60
        text = process.communicate(timeout=250)[0]
        self.assertEqual((process.returncode, sum(s["cancel"].is_set() for s in self.fake.sessions.values())), (0, 4), text)
        self.assertIn("run 0001: stopped", text.splitlines()[-1])

    # ------------------------------------------------------------ what the platform answers, and what it means for the money
    def test_a_refused_look_does_not_end_a_job(self):
        self.fake.behave["cpu"] = 2
        self.fake.instead = [{"method": "GET", "part": "-cpu-", "status": s, "times": n} for s, n in ((403, 2), (400, 2), (404, 3))]
        text = self.week()
        self.assertIn("HTTP 403 made up; asked again later", text)
        self.assertRegex(text.splitlines()[-1], r"run 0001: complete; 16\.0 minutes, 1\.33 of 30 dollars")
        self.assertEqual(len(self.fake.paid), 4)
        self.assertIn("nothing due", self.week())

    def test_the_platform_takes_no_job(self):
        self.fake.instead = [{"method": "POST", "part": "elb-", "status": 429, "times": 10 ** 6, "wait": 120}]
        text = self.week(code=4)
        self.assertIn("the platform took no job for 45 minutes (HTTP 429 made up)", text)
        self.assertEqual(self.fake.paid, [])
        self.assertEqual(self.session("m1q-36")["money"]["billed"], 0)
        self.fake.instead = []
        self.assertIn("nothing due", self.week())
        self.fake.ahead += 6 * 3600
        self.assertIn("run 0002: complete; 16.0 minutes, 1.33 of 30 dollars", self.week())
        self.assertEqual(len(self.fake.paid), 4)

    def test_a_job_waits_for_a_place(self):
        self.fake.instead = [{"method": "POST", "part": "-gpu-", "status": 429, "times": 6, "wait": 500}]
        self.fake.behave["cpu"] = lambda: not self.fake.instead[0]["times"]
        self.assertIn("run 0001: complete", self.week(), "it waits as long as another job of the run is there")
        self.assertEqual(len(self.fake.paid), 4)

    def nothing_usable(self, part, status, words="made up"):
        """Four jobs run, and from now on the platform answers a look at some of them with this status."""
        over = threading.Event()
        self.fake.behave.update({"cpu": over.is_set, "gpu": over.is_set})
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: len(self.fake.paid) == 4)
        self.fake.instead = [{"method": "GET", "part": part, "status": status, "times": 10 ** 6, "wait": 900, "words": words}]
        over.set()
        text = process.communicate(timeout=250)[0]
        self.assertEqual(process.returncode, 1, text)
        self.wait_for(lambda: all(s["doc"]["sessionReport"]["status"]["statusType"] == "DONE" for s in self.fake.sessions.values()))
        return text

    def test_nothing_usable_is_heard(self):
        text = self.nothing_usable("elb-", 403, NAMES)
        self.assertIn("says nothing usable about", text.splitlines()[-1])
        self.assertNotIn("0001/end.json", self.state("end.json"), "the run stays open")
        self.assertEqual(self.lines("told.txt"), [], "the next call may heal it")
        self.fake.ahead += DAY
        self.put("tell.sh", "#!/bin/sh\nexit 7\n")
        self.week(code=1)
        self.put("tell.sh", '#!/bin/sh\ncat "$1" >> told.txt\n')
        for _ in range(2):          # once, by the first start whose command works
            self.assertIn("says nothing usable about", self.week(code=1))
        self.assertRegex(self.lines("told.txt")[0], r"^The run of \d+ \w+ is not finished: the platform says nothing usable about .*HTTP 403")
        self.no_names()
        self.fake.instead = []
        self.assertIn("run 0001: complete; 16.0 minutes, 1.33 of 30 dollars", self.week())
        self.assertEqual((len(self.fake.paid), len(self.lines("told.txt"))), (4, 1))

    def test_a_job_that_somebody_deleted(self):
        """The platform shows three jobs and not the fourth: its most is counted, and the numbers of the others go out."""
        text = self.nothing_usable("m1q-36-gpu", 404)
        self.assertIn("m1q-36-gpu: nobody says what it did and cost (HTTP 404 made up), counted as 13.0 minutes, 1.08 dollars", text)
        self.assertRegex(text.splitlines()[-1], r"run 0001: a part is missing: m1q-36-gpu: nobody says .*; 25\.0 minutes, 2\.08 of 30 dollars")
        self.assertEqual((len(self.fake.paid), len(self.lines("hooked.txt"))), (4, 2))
        self.assertRegex(self.lines("told.txt")[0], r"is not complete on m1q-36: m1q-36-gpu: nobody says what it did and cost")
        self.assertIn("nothing due", self.week())

    def test_the_last_job_is_deleted(self):
        """No other job runs any more. The platform still shows those that are over, so this one is gone and not the sign-in."""
        self.settings(devices=["m1q-36"])
        self.fake.behave["gpu"] = 300
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: self.state("-cpu.1.end.json"))
        process.kill()
        process.communicate()
        self.fake.ahead += 16 * 60          # its lease has run out
        self.fake.instead = [{"method": "GET", "part": "-gpu-", "status": 404, "times": 10 ** 6, "wait": 900}]
        text = self.week(code=1)
        self.assertIn("m1q-36-gpu: nobody says what it did and cost (HTTP 404 made up), counted as 13.0 minutes, 1.08 dollars", text)
        self.assertEqual(len(self.lines("hooked.txt")), 1, "the numbers of the other job go out")
        self.assertIn("nothing due", self.week())

    def test_nobody_ever_says_what_the_jobs_did(self):
        """For example the settings name another project while a run is open."""
        self.nothing_usable("-0001-", 404)
        self.fake.ahead += 8 * DAY
        text = self.week()
        self.assertRegex(text, r"run 0001: no number: m1q-36: .* \(and 1 more, see above\); 52\.0 minutes, 4\.32 of 30 dollars")
        self.assertIn("run 0002: complete; 16.0 minutes, 1.33 of 30 dollars", text.splitlines()[-1], "the next week begins all the same")
        told = self.lines("told.txt")
        self.assertRegex(told[0], "did not end in its week")
        self.assertRegex(told[1], r"has no number from m1q-36 \(nobody says what it did and cost \(HTTP 404 made up\)\)")

    def test_stop_when_nobody_says_what_the_jobs_do(self):
        self.nothing_usable("elb-", 403)
        self.assertIn("run 0001: stopped; 52.0 minutes, 4.32 of 30 dollars", self.week("--stop").splitlines()[-1])
        self.assertTrue(all(s["cancel"].is_set() for s in self.fake.sessions.values()), "told to end all the same")

    def cut_before_the_platform_has_a_job(self):
        self.fake.instead = [{"method": "POST", "part": "elb-", "status": None, "times": 10 ** 6}]
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: sum("/jobs/" in name for name in self.fake.objects) == 4)
        process.kill()
        process.communicate()
        self.fake.instead = []

    def test_cut_off_before_the_platform_had_the_jobs(self):
        self.cut_before_the_platform_has_a_job()
        self.fake.ahead += DAY
        text = self.week()
        self.assertNotIn("cancelled", text)
        self.assertIn("run 0001: complete; 16.0 minutes, 1.33 of 30 dollars", text)
        self.assertEqual(len(self.fake.paid), 4)

    def test_stop_hands_nothing_in(self):
        self.cut_before_the_platform_has_a_job()
        self.fake.ahead += DAY
        self.assertIn("run 0001: stopped; 0.0 minutes", self.week("--stop"))
        self.assertEqual(self.fake.paid, [])
        self.fake.ahead += DAY
        self.assertIn("nothing due", self.week(), "who stops a week does not get it the next night")
        self.assertEqual((self.fake.paid, self.lines("told.txt")), ([], []))

    def test_a_run_nobody_ended_in_its_week(self):
        over = threading.Event()
        self.fake.behave.update({"cpu": over.is_set, "gpu": over.is_set})
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: len(self.fake.paid) == 4)
        process.kill()
        process.communicate()
        over.set()
        self.wait_for(lambda: all(s["doc"]["sessionReport"]["status"]["statusType"] == "DONE" for s in self.fake.sessions.values()))
        self.fake.behave.clear()
        self.fake.ahead += 8 * DAY
        text = self.week()
        self.assertIn("run 0001: complete; 16.0 minutes, 1.33 of 30 dollars", text, "what was paid is fetched")
        self.assertIn("run 0002: complete", text.splitlines()[-1], "and the new week begins with the same call")
        self.assertEqual((len(self.fake.paid), len(self.lines("hooked.txt"))), (8, 4))
        self.assertIn("did not end in its week", self.lines("told.txt")[0])

    # ------------------------------------------------------------ who hears of it
    def test_a_week_without_a_number_is_told(self):
        self.fake.behave["cpu"] = self.fake.behave["gpu"] = "no phone"
        for run in (1, 2, 3):
            self.week(code=4)
            self.assertEqual(len(self.lines("told.txt")), run)
            self.fake.ahead += DAY
        self.assertRegex(self.lines("told.txt")[0], r"^The run of \d+ \w+ has no number from m1q-36 \(no phone came: .*\), tokay-35 \(no")
        self.assertIn("nothing due", self.week(), "two more tries, then the next week")

    def test_a_start_that_fails_is_told_once_a_day(self):
        (self.fake.tools / "gcloud").write_text("#!/bin/sh\necho 'no account made-up-project' >&2; exit 1\n")
        for _ in range(2):
            self.week(code=2)
        self.assertEqual(len(self.lines("told.txt")), 1)
        self.assertRegex(self.lines("told.txt")[0], "^The weekly run did not start. Nothing was billed: ")
        self.assertNotIn("made-up-project", self.lines("told.txt")[0])

    def test_a_start_whose_results_are_on_a_disk_that_is_away_is_told_once_a_day(self):
        home = self.folder / "home"
        home.mkdir()
        self.settings(results="/Volumes/Jo Example SSD/results")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            for arguments in (), (), ("--fetch",):
                text = self.week(*arguments, code=2)
                self.assertIn("not connected: the disk Jo Example SSD\n", text)
                self.assertEqual(text.splitlines()[-1], "cloud-week: nothing was billed: the results folder lies on a disk that is not connected")
        self.assertEqual(self.lines("told.txt"), ["The weekly run did not start. Nothing was billed: the results folder lies on a disk that is not connected"])
        self.assertEqual((self.fake.paid, self.fake.objects), ([], {}))

    def test_a_start_that_fails_and_cannot_be_told_is_told_later_that_day(self):
        (self.fake.tools / "gcloud").write_text("#!/bin/sh\necho 'no account made-up-project' >&2; exit 1\n")
        self.put("tell.sh", "#!/bin/sh\nexit 7\n")
        self.assertRegex(self.week(code=2).splitlines()[-1], r"nothing was billed: .*; the command of the setting tell failed \(exit code 7\)$")
        self.put("tell.sh", '#!/bin/sh\ncat "$1" >> told.txt\n')
        for _ in range(2):
            self.assertNotIn("setting tell failed", self.week(code=2))
        self.assertEqual(len(self.lines("told.txt")), 1)

    def test_a_bucket_that_does_not_exist(self):
        self.settings(bucket="gs://made-up-bukket")
        self.assertRegex(self.week(code=2).splitlines()[-1],
                         r"nothing was billed: there is no bucket made-up-bukket\. .* gcloud storage buckets create gs://made-up-bukket ")
        with mock.patch.dict(os.environ, CI="true"):
            text = self.week(code=2)
            self.assertNotIn("made-up-bukket", text)
            self.assertIn("there is no bucket <bucket>.", text)
        self.assertEqual((self.fake.paid, self.fake.objects), ([], {}))

    def test_an_account_that_can_start_no_phone(self):
        """It is told so before anything goes up. No run is written down, so the next start begins one."""
        self.fake.service = False
        self.assertIn("Device Run is off in this project. Turn it on: gcloud services enable devicerun", self.week(code=2).splitlines()[-1])
        self.fake.service, rights, self.fake.rights = True, self.fake.rights, ["devicerun.sessions.get"]
        self.assertIn("this account lacks devicerun.sessions.create, devicerun.sessions.delete in this project.", self.week(code=2).splitlines()[-1])
        self.assertEqual((self.fake.paid, self.fake.objects), ([], {}))
        self.fake.rights = rights
        self.fake.instead = [{"method": "GET", "part": "no-such-session", "status": 403, "times": 1}]
        self.assertIn("Device Run turns this account away: made up", self.week(code=2).splitlines()[-1])
        self.assertIn("run 0001: complete", self.week())

    def test_the_log_hides_the_project_and_the_bucket(self):
        log = week.Log({"project": "made-up-project", "bucket": "gs://made-up-bucket/part"})
        for words in ("Device Run API has not been used in project 123456789012 before or it is disabled. Enable it by visiting "
                      "https://console.developers.google.com/apis/api/devicerun.googleapis.com/overview?project=123456789012 then retry.",
                      "Quota exceeded for quota metric 'Requests' of service 'devicerun.googleapis.com' for consumer 'project_number:123456789012'.",
                      "denied on resource //devicerun.googleapis.com/projects/123456789012/locations/global", "Project number: 123456789012",
                      "no access for project '123456789012'", "overview?x=1&url=%3Fproject%3D123456789012",
                      "service-123456789012@gcp-sa-devicerun.iam.gserviceaccount.com", "123456789012-compute@developer.gserviceaccount.com",
                      "edge-llm-bench@made-up-project.iam.gserviceaccount.com may not read gs://made-up-bucket/part/x"):
            self.assertNotRegex(log.clean(words), r"123456|made-up", words)
        line = "run 0001: complete; 16.0 minutes, 1.33 of 30 dollars; page: week/page/0001.html"
        self.assertEqual(log.clean(line), line)
        said = 'denied on "projects/made-up-project" (or it may not exist), and on "projects/another" of project 123456789012'
        self.assertEqual(json.loads(log.clean(json.dumps({"projectNumber": 123, "said": said}))), {"projectNumber": 123, "said": (
            'denied on "projects/<project>" (or it may not exist), and on "projects/<project>" of project <number>')}, "a session's document stays one")

    def test_the_results_folder_hides_the_project_and_the_bucket(self):
        """It may be published, and its page too. Google's words for a refusal hold the names."""
        self.fake.instead = [{"method": "POST", "part": "-gpu-", "status": 403, "times": 10 ** 6, "words": NAMES}]
        self.week(code=1)
        self.assertIn("HTTP 403 denied on projects/<project>", json.dumps(self.session("m1q")))
        self.no_names()

    def test_an_error_of_a_device_hides_the_project_and_the_bucket(self):
        this = week.Week.__new__(week.Week)
        this.s, this.run = {"project": "made-up-project", "bucket": "gs://made-up-bucket", "results": str(self.folder / "cloud-week-results")}, "0001"
        this.log = week.Log(this.s)
        answer = this.ask("m1q-36", mock.Mock(side_effect=SystemExit(NAMES)))
        self.assertEqual((answer["state"], answer["why"]), ("failed", "denied on projects/<project> (project number <number>) for gs://<bucket>/x"))
        self.assertIn("SystemExit: denied on projects/<project>", (self.folder / "cloud-week-results/log/0001.txt").read_text())
        self.no_names()

    def test_nobody_is_signed_in(self):
        (self.fake.tools / "gcloud").write_text('#!/bin/sh\necho "ERROR: ($2) made up" >&2; exit 1\n')
        self.assertIn("nothing was billed: gcloud has no valid sign-in here. Run: gcloud auth login (ERROR: (print-access-token) made up; ERROR: "
                      "(application-default) made up)", self.week(code=2).splitlines()[-1])
        with mock.patch.dict(run_ddp._TOKEN_CACHE, {"use_adc": None, "token": None}), \
                mock.patch.object(run_ddp.subprocess, "run", side_effect=FileNotFoundError("gcloud")), \
                self.assertRaisesRegex(SystemExit, "gcloud is not on this computer: https://"):
            run_ddp.access_token()

    def test_a_late_start_is_told(self):
        self.week()
        self.fake.ahead += 10 * DAY
        self.week()
        self.assertRegex(self.lines("told.txt")[0], r"^The run that was due on \d+ \w+ began on \d+ \w+\.")

    def test_a_text_that_does_not_go_out_is_sent_again(self):
        """By every later start until it does, on another computer too: the bucket keeps it."""
        self.settings(devices=["m1q-36"])
        self.week()
        self.put("tell.sh", '#!/bin/sh\necho "$1" >> tried.txt; exit 7\n')
        self.fake.ahead += 10 * DAY         # a late start is news
        text = self.week(code=1)
        self.assertIn("the command of the setting tell failed (exit code 7)", text)
        self.assertRegex(text.splitlines()[-1], r"run 0002: complete; .* did not go out, the next start sends it again$")
        shutil.rmtree(self.folder / "cloud-week-results")
        self.fake.ahead += DAY
        self.assertRegex(self.week(code=1).splitlines()[-1], r"nothing due: .* did not go out, the next start sends it again$")
        self.put("tell.sh", '#!/bin/sh\ncat "$1" >> told.txt\n')
        for late in (True, False):
            self.fake.ahead += DAY
            text = self.week()
            self.assertRegex(text.splitlines()[-1], r"nothing due: the next run may begin \S+$")
            self.assertEqual("m1q-36: the text of run 0002 for the setting tell went out late, at try 3" in text, late, text)
        self.assertRegex("\n".join(self.lines("told.txt")), r"^The run that was due on \d+ \w+ began on \d+ \w+\.$")
        self.assertEqual((len(self.lines("tried.txt")), len(self.fake.paid)), (2, 4))

    def test_not_finished_is_told_only_while_it_is_true(self):
        self.nothing_usable("elb-", 403)
        self.put("tell.sh", "#!/bin/sh\nexit 7\n")
        self.fake.ahead += DAY
        self.assertRegex(self.week(code=1), "the command of the setting tell failed")
        self.put("tell.sh", '#!/bin/sh\ncat "$1" >> told.txt\n')
        self.fake.instead = []
        self.assertIn("run 0001: complete", self.week().splitlines()[-1])
        self.assertEqual(self.lines("told.txt"), [])

    def test_what_a_results_folder_says(self):
        self.week()
        doc, first = self.session("m1q-36"), min(s["doc"]["sessionReport"]["jobReports"][0]["executionReports"][0]["startTime"]
                                                 for s in self.fake.sessions.values())
        self.assertLessEqual(doc["started"][:19], first[:19], "the run began before its first job did")
        for path in (self.folder / "cloud-week-results" / "raw").rglob("*"):
            if path.is_file():
                self.assertNotIn(b"made-up-project", path.read_bytes(), path)
                self.assertNotIn(b"made-up-bucket", path.read_bytes(), path)
        text = next((self.folder / "cloud-week-results" / "raw").glob("*/digest.txt")).read_text()
        self.assertIn("page/0001.html", text, "the page by its name in the bucket")

    def test_git_leaves_settings_and_results_out(self):
        """git add -A in a public fork."""
        ignored = (Path(settings.ROOT) / ".gitignore").read_text().splitlines()
        news = re.search(r">> (\S+)", (Path(settings.ROOT) / "docs/examples/tell.sh").read_text())[1]
        daily = json.loads((Path(settings.ROOT) / "docs/examples/cloud-daily.json").read_text())["results"]
        for name in ("cloud-week.json", f"{settings.DEFAULTS['results']}/", "cloud-daily.json", f"{daily}/", news):
            self.assertIn(name, ignored)

    def test_the_commit_that_measured(self):
        self.settings(devices=["m1q-36"])
        self.week()
        self.assertEqual(self.session("m1q-36")["bench_commit"], session.bench_commit())
        root = self.folder / "bench"
        (root / "inside").mkdir(parents=True)
        (root / "file").write_text("one")
        self.assertIsNone(session.bench_commit(root), "no git")
        self.assertEqual(session.bench_age(time.time(), root), "")

        def git(*words):
            return subprocess.run(["git", "-C", root, "-c", "user.name=a", "-c", "user.email=a@b.example", *words], check=True,
                                  capture_output=True, text=True).stdout.strip()
        for words in (("init", "-q"), ("add", "file"), ("commit", "-q", "-m", "one"), ("tag", "v1")):
            git(*words)
        self.assertEqual(session.bench_commit(root), git("rev-parse", "HEAD"))
        self.assertRegex(session.bench_age(time.time() + 400 * DAY, root), r"^; this program is of \d+ \w+ 20\d\d, 400 days old$")
        self.assertIsNone(session.bench_commit(root / "inside"), "a copy in somebody else's repository")
        (root / "file").write_text("two")
        self.assertEqual(session.bench_commit(root), git("rev-parse", "HEAD") + "-dirty")

    def test_the_version_pins_of_the_plan(self):
        self.settings(devices=["m1q-36"])
        self.week()
        pins = self.session("m1q-36")["pins"] or {}
        self.assertEqual(pins.get("commit"), (session.pins_now(0) or {}).get("commit"))
        self.assertLessEqual(pins.get("at", ""), self.session("m1q-36")["started"])
        for said in ({"commit": "0" * 40, "at": "2026-01-01T00:00:00Z"}, None):       # None: a plan of the days before they were noted
            self.fake.ahead += 7 * DAY
            self.fake.behave["cpu"], paid = 3, len(self.fake.paid)
            process = self.fake.start(self.folder / "cloud-week.json")
            self.wait_for(lambda: len(self.fake.paid) > paid)
            process.send_signal(signal.SIGTERM)
            process.communicate(timeout=60)
            key = sorted(name for name in self.fake.objects if name.endswith("/plan-m1q-36.json"))[-1]
            plan = {name: value for name, value in json.loads(self.fake.objects[key]).items() if name != "pins"}
            self.fake.objects[key] = json.dumps({**plan, **({"pins": said} if said else {})}).encode()
            self.week()
            self.assertEqual(self.session("m1q-36")["pins"], said, "a later start of the run keeps the pins of its plan")

    def test_the_version_pins_of_a_checkout(self):
        root = self.folder / "bench"
        for name in ("android", "windows"):
            (root / name).mkdir(parents=True)

        def git(*words):
            return subprocess.run(["git", "-C", root, "-c", "user.name=a", "-c", "user.email=a@b.example", *words], check=True,
                                  capture_output=True, text=True).stdout.strip()
        self.assertIsNone(session.pins_now(0, root), "no git")
        for name in (*session.PIN_FILES, "other"):
            (root / name).write_text("one")
        for words in (("init", "-q"), ("add", "."), ("commit", "-q", "-m", "one")):
            git(*words)
        first = git("rev-parse", "HEAD")
        (root / "other").write_text("two")
        self.assertEqual(session.pins_now(0, root), {"commit": first, "at": "1970-01-01T00:00:00Z"}, "another changed file is no matter")
        git("commit", "-q", "-am", "two")
        self.assertEqual(session.pins_now(0, root)["commit"], first, "the commit of the pins, not the newest one")
        for name in session.PIN_FILES:
            (root / name).write_text("two")
            self.assertIsNone(session.pins_now(0, root), f"{name} is changed here")
            git("checkout", "-q", name)

    def test_the_short_text_lies_in_the_bucket(self):
        """Beside the page, as files with their data: the newest one, and that of each run."""
        self.settings(devices=["m1q-36"])
        self.write_list(self.counted_rows())
        texts = []
        for run, way, code in (("0001", {}, 0), ("0002", {"cpu": "fail", "gpu": "fail"}, 4)):
            self.fake.behave.update(way)
            with mock.patch.dict("os.environ", CI="true"):       # on a computer that is gone afterwards
                self.assertIn(f"/week/page/{run}.html; text: https://storage.cloud.google.com/<bucket>/edge-llm-bench/week/page/{run}.txt; this program is of ",
                              self.week(code=code).splitlines()[-1])
            for name in ("index.html", "digest.txt", "changes.json"):
                here = (self.folder / "cloud-week-results" / "page" / name).read_bytes()
                for there in (name, run + Path(name).suffix):
                    self.assertEqual(self.fake.objects[f"edge-llm-bench/week/page/{there}"], here, there)
            self.assertEqual(json.loads(here)["run"], run)
            texts.append(self.fake.objects[f"edge-llm-bench/week/page/{run}.txt"].decode())
            self.fake.ahead += 7 * DAY
        self.assertRegex(texts[1], "no new number.*3 sent rows gave no number", "a week without a number says so")
        self.assertNotIn("no new number", texts[0])

    def test_a_page_that_could_not_be_made(self):
        """The records go out, somebody is told, and the page and the text of the week before do not pass for this week's."""
        self.settings(devices=["m1q-36"])
        self.write_list(self.counted_rows())
        self.week()
        self.settings(devices=["m1q-36"], subject="made-up")        # a runtime that neither of them knows
        self.fake.ahead += 7 * DAY
        self.assertRegex(self.week(code=1).splitlines()[-1],
                         r"run 0002: a part is missing; 8\.0 minutes, 0\.66 of 30 dollars; not made: the page, the short text; this program is of ")
        there = {name.split("/week/")[1] for name in self.fake.objects if "/week/" in name}
        self.assertEqual({name for name in there if name.startswith(("page/0002", "summary/0002"))}, {"summary/0002.csv"})
        self.assertEqual((sum(name.startswith("raw/") for name in there), len(self.lines("hooked.txt"))), (2, 2))
        self.assertIn(b"made-up", self.fake.objects["edge-llm-bench/week/log/0002.txt"], "the reason, for who comes later")
        self.assertRegex("\n".join(self.lines("told.txt")), r"^The run of \d+ \w+ has its records, but the page \(.*made-up.*\) and the short "
                                                            r"text \(.*made-up.*\) could not be made\.$")
        self.settings(devices=["m1q-36"])
        page = self.folder / "cloud-week-results/page/index.html"
        page.unlink()
        page.mkdir()                                                # nobody can write this file
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4")])       # one run alone is no number that the short text names
        self.fake.ahead += 7 * DAY
        self.assertRegex(self.week(code=1).splitlines()[-1], r"run 0003: a part is missing; .*; not made: the page; this program is of ")
        self.assertNotIn("edge-llm-bench/week/page/0003.html", self.fake.objects)
        text = self.fake.objects["edge-llm-bench/week/page/0003.txt"].decode()
        self.assertIn("LiteRT-LM v0.21.0 on Galaxy S26", text)
        self.assertNotIn("://", text, "no address of a page that is not there")

    def test_wrong_settings_bill_nothing(self):
        for more, words in (({"bukket": "gs://x"}, "unknown setting bukket"), ({"devices": []}, "devices"), ({"project": ""}, "project"),
                            ({"models": {"androit": 6}}, "androit is no device"), ({"models": {"android": 0}}, "models"), ({"models": True}, "models"),
                            ({"days_between_runs": 0}, "days_between_runs"), ({"engines": [{"label": "x"}]}, "engines"),
                            ({"gpu_memory": "yes"}, "gpu_memory"), ({"alive": []}, "alive: a command as one string"),
                            ({"engines": [{"label": "head", "archive": "gs://x/y", "sha256": digit * 64} for digit in "ab"]},
                             "engines: two builds are called head"),
                            ({"engines": [{"label": label, "archive": "gs://x/y", "sha256": "a" * 64} for label in ("head", "again")]},
                             "engines: two builds have the same archive"),
                            ({"engines": [{"label": "head", "archive": "gs://x/y", "sha256": "a" * 64}], "devices": ["iphone16pro-18-3"]},
                             "engines: a build of your own runs on Android phones alone")):
            self.settings(**more)
            self.assertIn(words, self.week(code=2))
        with mock.patch.object(settings, "HERE", "/nowhere"), self.assertRaisesRegex(SystemExit, "cannot measure on m1q-36"):
            self.settings(devices=["m1q-36"])
            settings.load(self.folder / "cloud-week.json")
        self.put("cloud-week.json", "{")
        self.assertIn("not valid JSON", self.week(code=2))
        self.assertEqual(self.fake.calls, [])

    def test_the_two_values_are_missing(self):
        one, other = settings.FROM_ENV.values()
        for env, words in (({}, f"{one} and {other} are not set, "), ({one: "made-up-project"}, f"{other} is not set, "), ({other: "x"}, f"{one} is not set, ")):
            with self.assertRaisesRegex(SystemExit, f"^{words}and there is no cloud-week.json"):
                settings.load("cloud-week.json", env=env)
        settings.load("cloud-week.json", env={one: "made-up-project", other: "made-up-bucket"})
        settings.load("cloud-week.json", dry_run=True, env={})

    def test_a_settings_file_that_is_not_there(self):
        """A slip in its name does not begin the default week, which costs more than a small one."""
        with mock.patch.dict("os.environ", {"BENCH_CLOUD_PROJECT": "made-up-project", "BENCH_CLOUD_BUCKET": "made-up-bucket"}):
            for more in ((), ("--dry-run",)):
                code, text = self.fake.week(self.folder / "cloud-dayly.json", *more)
                self.assertEqual((code, text), (2, f"cloud-week: {self.folder}/cloud-dayly.json: there is no such file\n"))
            (self.folder / "cloud-week.json").unlink(missing_ok=True)
            text = self.fake.week(self.folder / "cloud-week.json", "--first", "--device", "this-mac")[1]
            self.assertIn("/cloud-week.json here: every setting has its default", text)
        self.assertEqual(self.fake.calls, [])

    # ------------------------------------------------------------ the GPU memory
    def test_the_gpu_memory_is_read_when_asked(self):
        for asked in (False, True):
            with self.subTest(gpu_memory=asked):
                self.setUp()
                self.settings(devices=["m1q-36"], **({"gpu_memory": True} if asked else {}))
                self.week()
                plan, = self.state("plan-m1q-36.json").values()
                sent = {part["name"].rsplit("-", 1)[1]: [
                    a for a in part["request"]["sessionConfig"]["jobConfigs"][0]["action"]["androidNativeBinary"]["args"]
                    if a.startswith("--gpu_memory=")] for part in plan["parts"]}
                self.assertEqual(sent, {"cpu": [], "gpu": ["--gpu_memory=a"] if asked else []})
                said = {}
                for path in self.folder.glob("cloud-week-results/raw/*/app-path-android/*.json"):
                    rec = json.loads(path.read_text())
                    said.setdefault(rec["runtime"], set()).add(rec["conditions"].get("gpuMemory", {}).get("absent"))
                gpu, = said.pop("litert-lm-gpu")
                self.assertEqual("switched off" in gpu, not asked, gpu)
                self.assertEqual(set().union(*said.values()), {None}, "a CPU row speaks of GPU memory")

    # ------------------------------------------------------------ new builds
    def test_a_new_release_beside_the_pinned_one(self):
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.settings(devices=["m1q-36"])
        self.assertIn("litert-lm v0.22.0 is newer than v0.21.0: measured beside it until two runs can compare them, in four runs at most, then alone", self.week())
        doc = self.session("m1q-36")
        self.assertEqual((doc["beside"], doc["rows_with_records"], len(self.fake.paid)), ({"litert-lm": "v0.22.0"}, 5, 2))
        self.assertEqual(doc["engines"]["litert-lm"], ["v0.21.0", "v0.22.0"])
        self.assertEqual({c["releases"].get("litert-lm") for c in self.state("claim.json").values()}, {"v0.22.0"})

    def test_without_new_releases_nobody_asks_what_is_published(self):
        """The run then goes by the index of this checkout, and what is published later does not reach it."""
        self.fake.index = f"{self.fake.url}/releases/index.json"
        for new, arguments in ((True, ["--dry-run"]), (False, ["--dry-run"]), (False, [])):
            self.settings(devices=["m1q-36"], new_releases=new)
            self.fake.calls.clear()
            code, text = self.fake.week(self.folder / "cloud-week.json", *arguments)
            self.assertEqual((code, ("GET", "/releases/index.json") in self.fake.calls), (0, new), text)
        self.assertIn("run 0001: complete", text)

    def test_a_new_version_on_the_cpu_starts_once_more(self):
        """So does the pinned row beside it. Without the new version the list is as it was written."""
        rows = [row.replace("runs=1", f"runs={runs}") for row, runs in ((LITERT.format(CPU, "tiny"), 4), (LLAMA.format("", "tiny"), 3), (LITERT.format(GPU, "tiny"), 4))]
        out, *_ = release.with_twins(rows, {}, ["own-a", "own-b"], {}, self.fail)
        self.assertEqual([(opts.get("beside", ""), opts["runs"]) for opts in map(release.options, out)],
                         [("", "5"), ("own-a", "5"), ("own-b", "5"), ("", "3"), ("", "4"), ("own-a", "4"), ("own-b", "4")])
        self.assertEqual(release.alone(out), rows)
        self.assertEqual(week.same_row(out[0]), week.same_row(rows[0]), "one row from week to week")

    def test_a_new_release_is_paid_twice_once(self):
        """After two weeks with numbers from both versions the new one runs alone, with the limit of every week. So it does on a computer
        that has nothing but the bucket. The next release stands beside the pinned one again."""
        self.settings(devices=["m1q-36"], dollars_per_week={"normal": 30, "release": 40})
        self.fake.litert("v0.23.0", 551.25, 34.75, pinned=False)
        self.fake.litert("v0.23.0-pregpu", 2601.25, 86.75, pinned=False)
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        seen = []
        for tags in (["v0.21.0"], *[["v0.21.0", "v0.22.0"]] * 4, *[["v0.21.0", "v0.22.0", "v0.23.0"]] * 2):
            self.index(litert=tags)
            shutil.rmtree(self.folder / "cloud-week-results", ignore_errors=True)
            self.week()
            doc = self.session("m1q-36")
            seen.append((doc["money"]["limit"], doc["rows_planned"], doc["rows_with_records"], doc["engines"]["litert-lm"], doc["beside"]))
            self.fake.ahead += 7 * DAY
        self.assertEqual(seen, [(30, 3, 3, ["v0.21.0"], {}), *[(40, 5, 5, ["v0.21.0", "v0.22.0"], {"litert-lm": "v0.22.0"})] * 2,
                                (30, 3, 3, ["v0.22.0"], {}), (30, 3, 3, ["v0.22.0"], {}),
                                *[(40, 5, 5, ["v0.21.0", "v0.23.0"], {"litert-lm": "v0.23.0"})] * 2])
        self.assertEqual([line for line in self.lines("told.txt") if "gave no number" in line], [])
        self.assertRegex(self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1], r"\n  m1q-36-gpu +1 (.*\n)*.*, limit 30; ")

    def test_a_fall_that_one_night_cannot_decide(self):
        """The new release reads the prompt 18 % slower. The first week says that the next one decides, the second week decides, and its
        last line says so too: who starts the command by hand or by cron has no other sign."""
        self.settings(devices=["m1q-36"])
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=3") + " turns=cpu"])
        self.fake.litert("v0.22.0", 330.25, 31.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2001.25, 81.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        told, last = [], []
        for _ in range(3):
            last.append(self.week().splitlines()[-1])
            told.append(self.lines("told.txt")[sum(map(len, told)):])
            self.fake.ahead += 7 * DAY
        self.assertEqual([" than before: " in line for line in last], [False, True, False], last)
        self.assertRegex(last[1], r"run 0002: complete; 1 number is slower than before: prompt speed of LiteRT-LM v0\.22\.0 with [^;]+, CPU; ")
        self.assertRegex("\n".join(told[0]), r"Not decided yet: .*18 % lower in one session")
        self.assertRegex("\n".join(told[1]), r"LiteRT-LM v0\.22\.0 is 18 % slower .*than v0\.21\.0.*in 2 sessions at least 12 hours apart")
        self.assertEqual((told[2], self.session("m1q-36")["engines"]["litert-lm"]), ([], ["v0.22.0"]))

    def test_a_week_whose_pair_does_not_count(self):
        """The same fall. In the second week two starts of the new version print nothing: two are too few to judge it, so the third week decides."""
        self.settings(devices=["m1q-36"])
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=3") + " turns=cpu"])
        self.fake.litert("v0.22.0-pregpu", 2001.25, 81.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        told, seen = [], []
        for n in range(4):
            folder = self.fake.litert("v0.22.0", 330.25, 31.75, pinned=False)
            if n == 1:
                for tool in folder.glob("litert_lm_*main"):
                    count = '"$FAKE_OUTPUT/starts"'
                    tool.write_text(tool.read_text().replace('cat "$FAKE_OUTPUT', f'echo x >> {count}; [ "$(wc -l < {count})" -gt 2 ] || exit 0\ncat "$FAKE_OUTPUT'))
            self.week()
            told.append(self.lines("told.txt")[sum(map(len, told)):])
            doc = self.session("m1q-36")
            seen.append((doc["engines"]["litert-lm"], len(doc["pairs_not_counted"])))
            self.fake.ahead += 7 * DAY
        both = ["v0.21.0", "v0.22.0"]
        self.assertEqual(seen, [(both, 0), (both, 1), (both, 0), (["v0.22.0"], 0)])
        self.assertNotRegex("\n".join(told[1]), "slower|on 2 nights")
        self.assertRegex("\n".join(told[2]), r"LiteRT-LM v0\.22\.0 is 18 % slower .*than v0\.21\.0.*in 2 sessions at least 12 hours apart")

    def test_how_long_the_pinned_build_runs_beside_a_newer_one(self):
        """Until two of its nights count: four at most. A row with fewer starts than a pair needs cannot wait for one that counts. An iPhone
        needs both orders among those that count."""
        other = "iphone16pro-18-3"
        for phone, runs, counts, over in (*(("m1q-36", *case) for case in ((3, "11", 2), (3, "101", 3), (3, "0011", 4), (3, "0000", 4), (3, "10", None),
                                                                            (3, "000", None), (1, "00", 2))), (other, 3, "11", 2), (other, 3, "1010", 4), (other, 3, "011", 3)):
            with self.subTest(f"{phone} {runs} {counts}"), tempfile.TemporaryDirectory() as results:
                rows = [LITERT.format(CPU, "tiny").replace("runs=1", f"runs={runs}") + more for more in ("", " engine-build=v0.22.0 beside=v0.22.0")]
                ended = None
                for n, good in enumerate(counts, 1):
                    folder = Path(results, "raw", f"2026-12-{n:02d}-cloud-week-{phone}-android")
                    folder.mkdir(parents=True)
                    (folder / "list.cells").write_text("\n".join(rows))
                    (folder / "SESSION.json").write_text(json.dumps({
                        "device": phone, "started": f"2026-12-{n:02d}T00:00:00Z", "rows_without_number": [],
                        "jobs": [{"rows": rows[::-1] if phone == other and n % 2 else rows}],
                        "pairs_not_counted": [] if good == "1" else rows[1:]}))
                    if week.measured_beside(results, phone):
                        ended = ended or n
                self.assertEqual(ended, over)

    def test_a_release_that_is_back_alone_runs_beside_the_older_one_once_more(self):
        """The new one first, within the limit of every week. The older one is an extra: a short limit leaves it out, which is told once and
        ends no job red, and the next run tries again."""
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        # with minutes between two launches a launch more or less counts; this phone does not wait them out
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1 cooldown=0", "runs=4 cooldown=300") + " turns=cpu"])
        (self.fake.tools / "sleep").write_text('#!/bin/sh\n[ "$1" = 300 ] || exec /bin/sleep "$1"\n')
        (self.fake.tools / "sleep").chmod(0o755)
        self.settings(devices=["m1q-36"])
        most = float(re.search(r"\n  m1q-36-cpu +1 +\S+ +\S+ +(\S+)", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])[1])
        self.index(litert=["v0.21.0", "v0.22.0"])
        old, new, short, seen, said = "v0.21.0", "v0.22.0", round(most + 0.02, 2), [], []
        for speed, limit in ((120.0, 30), (120.0, 30), (402.0, 30), (402.0, short), (402.0, 30)):
            self.fake.litert(new, speed, 31.75, pinned=False)
            self.settings(devices=["m1q-36"], dollars_per_week=limit)
            before, red = len(self.lines("told.txt")), len(list(self.folder.glob("*/log/*-news-*.txt")))
            text = self.week()
            doc, rows = self.session("m1q-36"), [release.options(row) for row in self.listed()]
            seen.append((doc["engines"]["litert-lm"], [(row.get("engine-build"), row.get("beside"), row["runs"]) for row in rows], doc["rows_with_records"],
                         [*doc.get("again", {}).values()], doc["money"]["limit"], "sent without the older version beside the new one, about " in text,
                         len(list(self.folder.glob("*/log/*-news-*.txt"))) - red))
            said.append("\n".join(self.lines("told.txt")[before:]))
            self.fake.ahead += 7 * DAY
        first, alone, again = [(None, None, "5"), (new, new, "5")], [(new, None, "4")], [(new, None, "5"), (old, old, "5")]
        self.assertEqual(seen, [([old, new], first, 2, [], 30, False, 1), ([old, new], first, 2, [], 30, False, 1), ([new], alone, 1, [], 30, False, 0),
                                ([new], again, 1, [old], short, True, 0), ([old, new], again, 2, [old], 30, False, 0)])
        self.assertIn("alone it is back at the old speed since ", said[2])
        left = f"litert-lm v0.21.0 org/Tiny native-benchmark-1024x256 backend=cpu (over the limit of {short} dollars)"
        self.assertEqual(said[3], f"m1q-36 gave no number for an older version that was to run once more beside a release: {left}.")
        self.assertIn("No longer slower: LiteRT-LM prompt speed with ", said[4])
        results = self.folder / "cloud-week-results"
        *_, cut, last = sorted(results.glob("raw/*"))
        self.assertEqual(week.alone_again(str(results), "week", "m1q-36"), {}, "a run with both has settled it")
        shutil.rmtree(last)
        self.assertEqual([*week.alone_again(str(results), "week", "m1q-36").values()], [old], "the limit left it out, so the next run tries again")
        # what the text of that run says, and of one more after it with the same limit
        ask, more = SimpleNamespace(s=settings.load(self.folder / "cloud-week.json"), series="week", older={}, claim={"kind": "week"}), cut.with_name(f"more-{cut.name}")
        shutil.copytree(cut, more)
        doc = json.loads((cut / "SESSION.json").read_text())
        (more / "SESSION.json").write_text(json.dumps({**doc, "run": "0005", "started": session.iso(cloud.when(doc["started"]) + DAY)}))
        self.assertEqual([week.Week.no_more(ask, "m1q-36", {"folders": [str(folder)]}) for folder in (cut, more)], [([], [], [], [], [left]), ([], [], [], [], [])])
        shutil.rmtree(more)
        self.settings(devices=["m1q-36"], dollars_per_week=short)
        self.assertIn("over the limit, without the older version beside the new one: m1q-36-cpu",
                      self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])

    def test_a_folder_without_its_last_file(self):
        """A run that broke off left it: the dry run does not end there."""
        (self.folder / "cloud-week-results/raw/2026-12-01-cloud-week-m1q-36-android").mkdir(parents=True)
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual(code, 0, text)

    def test_two_files_of_a_model(self):
        """pair= in turns: in a second job, behind the models; it is the model's own and takes no new version. Without one of the files the other
        row is left out too, and never the phone."""
        two = [LITERT.format(GPU, name).replace("runs=1", "runs=2") + " turns=tiny-own pair=tiny-files" for name in ("tiny", "newer")]
        self.write_list([*two, LITERT.format(CPU, "tiny") + " turns=tiny", LITERT.format(CPU, "other") + " turns=other"])
        self.settings(devices=["m1q-36"])
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.assertEqual(release.first_models(two + self.lines("my.cells")[2:], 1), (two + self.lines("my.cells")[2:3], ["other"]))
        self.week()
        doc = self.session("m1q-36")
        self.assertEqual([(job["name"], len(job["rows"])) for job in week.in_order({"m1q-36": doc["jobs"]})],
                         [("m1q-36-tiny", 2), ("m1q-36-other", 2), ("m1q-36-tiny-own", 2)])
        records = [json.loads(path.read_text()) for path in self.folder.glob("cloud-week-results/raw/*/app-path-android/*.json")]
        self.assertEqual({(r["model"]["file"], r["conditions"]["ddp"]["pairSide"]) for r in records if "pair" in r["conditions"]["ddp"]},
                         {("org_Tiny_tiny.litertlm", "a"), ("org_Tiny_newer.litertlm", "b")})
        self.fake.ahead += 7 * DAY
        self.write_list([row.replace("newer", "gone") for row in self.lines("my.cells")])
        self.fake.hub_says["gone"] = 404
        self.week(code=1)
        doc = self.session("m1q-36")
        self.assertEqual({(release.options(r["row"])["file"], r["reason"]) for r in doc["rows_without_number"]},
                         {("tiny.litertlm", android.HALF), ("gone.litertlm", "org/Tiny/gone.litertlm: the Hub answers HTTP 404")})
        self.assertEqual([job["name"] for job in doc["jobs"]], ["m1q-36-tiny", "m1q-36-other"])

    def test_a_job_has_a_place_for_26_rows(self):
        """Two new releases and a build of one's own, for a model with twelve rows: the last of the list go, and never the phone."""
        pins = {"android_pins": {"litert-lm": "v0.21.0", "llama.cpp": "b13368"}, "litert-lm": {}, "llama.cpp": {}}
        rows = [LITERT.format(CPU, f"file{n}") + f" turns={label}" for label in "ab" for n in range(12)]
        out, dropped, _ = release.with_twins(rows, {}, ["own-1", "own-2"], pins, self.fail)
        self.assertEqual([sum(release.label_of(row) == label for row in out) for label in "ab"], [26, 26])
        self.assertEqual([release.options(row)["file"] for row in dropped if release.label_of(row) == "a"],
                         [f"file{n}.litertlm" for n in range(11, 6, -1) for _ in range(2)])
        self.assertEqual({same for same, build in map(release.same_row, out) if not build}, {release.same_row(row)[0] for row in rows}, "every pinned row")

    def test_a_missing_file_in_a_week_with_a_new_release(self):
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.settings(devices=["m1q-36"])
        self.write_list([LITERT.format(CPU, "tiny") + " turns=a", LITERT.format(CPU, "gone") + " turns=a"])
        self.fake.hub_says["gone"] = 404
        self.week(code=1)
        doc, why = self.session("m1q-36"), "org/Tiny/gone.litertlm: the Hub answers HTTP 404"
        self.assertEqual((doc["rows_planned"], doc["rows_with_records"], doc["records"]), (4, 2, 4))
        self.assertEqual([(release.options(r["row"]).get("beside"), r["reason"]) for r in doc["rows_without_number"]], [(None, why), ("v0.22.0", why)])

    def test_a_new_llama_cpp_beside_the_pinned_one(self):
        """On the CPU and on the GPU of a Qualcomm chip, where both run the build for Snapdragon."""
        self.fake.llama("b20000", 171.25, 71.25, pinned=False)
        self.fake.llama("b20000-snapdragon", 801.25, 61.25, pinned=False)
        self.index(llama="b20000")
        self.settings(devices=["m1q-36"])
        self.write_list([LLAMA.format("", "tiny") + " turns=cpu", LITERT.format(CPU, "tiny") + " turns=cpu",
                         LLAMA.format("backend=gpu engine-build=b13368-snapdragon", "tiny") + " turns=gpu", LITERT.format(GPU, "tiny") + " turns=gpu"])
        text = self.week()
        self.assertIn("llama.cpp b20000 is newer than b13368: measured beside it until two runs can compare them, in four runs at most, then alone", text)
        self.assertNotIn("no row of the new release", text)
        doc = self.session("m1q-36")
        self.assertEqual((doc["beside"], doc["rows_with_records"], len(self.fake.paid)), ({"llama.cpp": "b20000"}, 6, 2))
        self.assertEqual(doc["engines"]["llama.cpp"], ["b13368-snapdragon", "b20000-snapdragon"])
        seen = {}
        for path in self.folder.glob("cloud-week-results/raw/*/app-path-android/llama.cpp*.json"):
            record = json.loads(path.read_text())
            said = record["conditions"]
            self.assertEqual("-ngl 0 --device none" in said["engineCommand"], said["ggmlDevice"] == "none")
            self.assertNotIn("FA_GMEM", json.dumps(record).upper(), "on a rented phone no row runs with on-chip attention")
            seen.setdefault((record["engineVersion"], said["ggmlDevice"], said["nGpuLayers"]), set()).add(record["metrics"]["decodeTokensPerSecond"])
        self.assertEqual(seen, {("b13368-snapdragon", "none", 0): {61.25}, ("b13368-snapdragon", "GPUOpenCL", 99): {51.25},
                                ("b20000-snapdragon", "none", 0): {71.25}, ("b20000-snapdragon", "GPUOpenCL", 99): {61.25}})

    def test_the_build_of_llama_cpp_for_the_chip_of_the_phone(self):
        """A row on the CPU that names no build gets the one for Snapdragon where the chip is Qualcomm's. A row that names one keeps it."""
        pins = {"android_pins": {"llama.cpp": "b13368"}, "llama.cpp": {"b13368": {}, "b13368-snapdragon": {}}}
        plain, *others = [LLAMA.format(more, "tiny") for more in ("", "engine-build=b13368", "ubatch=512", "backend=gpu engine-build=b13368-snapdragon")]
        others.append(LITERT.format(CPU, "tiny"))
        for device, want in (("m1q-36", f"{plain} engine-build=b13368-snapdragon"), ("tokay-35", plain)):
            self.assertEqual(release.on_this_phone([plain, *others], device, pins), [want, *others], device)
        del pins["llama.cpp"]["b13368-snapdragon"]
        self.assertEqual(release.on_this_phone([plain], "m1q-36", pins), [plain], "a release without that build")

    def test_two_commits_of_one_file_in_one_job(self):
        """The older one has a name of its own in the row, on the phone and in the records; the Hub is asked for the name it knows."""
        rows = [LITERT.format(CPU, name) + " turns=cpu" for name in ("tiny", "tiny_at-1111111")]
        self.write_list(rows)
        files = json.loads((self.folder / "my.files.json").read_text())
        old = self.fake.model("org/Tiny", "tiny.litertlm@" + "1" * 40, b"weights of before")
        del self.fake.hub["org/Tiny/tiny_at-1111111.litertlm"]
        files["org/Tiny"]["tiny_at-1111111.litertlm"] = {**old, "revision": "1" * 40, "name": "tiny.litertlm"}
        self.put("my.files.json", json.dumps(files))
        self.settings(devices=["m1q-36"])
        self.week()
        doc = self.session("m1q-36")
        self.assertEqual((doc["rows_with_records"], doc["rows_without_number"], len(self.fake.paid)), (2, [], 1))
        records = [json.loads(p.read_text())["model"] for p in self.folder.glob("cloud-week-results/raw/*/app-path-android/*.json")]
        self.assertEqual({(r["file"], r["sha256"]) for r in records},
                         {(f"org_Tiny_{name}", entry["sha256"]) for name, entry in files["org/Tiny"].items()})

    def test_the_older_file_of_the_own_list_gets_no_row_of_another_build(self):
        rows = [LITERT.format(CPU, name) + " turns=a" for name in ("tiny", "older")] + [LITERT.format(CPU, "tiny") + " turns=b"]
        for own, want in ((True, [0, 0, 1, 2, 2]), (False, [0, 0, 1, 1, 2, 2])):
            got, *_ = release.with_twins(rows, {}, ["own-build"], {}, self.fail, own_list=own)
            names = [(w["file"], w["turns"]) for w in map(release.options, rows)]
            self.assertEqual([names.index((w["file"], w["turns"])) for w in map(release.options, got)], want)

    def test_two_files_of_the_own_list_go_to_a_new_release_together(self):
        """After two nights the newer release runs alone. On two builds the two files could not be compared."""
        pins = json.loads((Path(settings.ROOT) / "android" / "engine-pins.json").read_text())
        pins["litert-lm"]["v99.0.0"] = json.loads(re.sub(r'"[0-9a-f]{64}"', f'"{"9" * 64}"', json.dumps(pins["litert-lm"]["v0.21.0"])))
        rows = [LITERT.format(CPU, name) + " turns=a" for name in ("tiny", "older")]
        got, *_ = release.with_twins(rows, {"litert-lm": "v99.0.0"}, [], pins, self.fail,
                                    {(release.same_row(rows[0])[0], "v99.0.0")}, own_list=True)
        self.assertEqual([(w["file"], w.get("engine-build"), "beside" in w) for w in map(release.options, got)],
                         [("tiny.litertlm", "v99.0.0", False), ("older.litertlm", "v99.0.0", False)])

    def test_a_new_llama_cpp_with_one_of_its_two_files(self):
        """The Snapdragon archive is not there yet: the phone that runs it measures the pinned release alone, its row is named with the
        reason, and the other phone measures both releases. The next week finds the file, and both phones have both."""
        self.fake.llama("b20000", 171.25, 71.25, pinned=False)
        curl = self.fake.tools / "curl"         # the release's page has no such archive
        curl.write_text("#!/bin/sh\necho 'curl: (22) The requested URL returned error: 404' >&2\nexit 22\n")
        curl.chmod(0o755)
        self.index(llama="b20000")
        self.settings(devices=["tokay-35", "m1q-36"])
        row = LLAMA.format("", "tiny") + " turns=cpu"
        self.write_list([row, LITERT.format(CPU, "tiny") + " turns=cpu"])
        text = self.week(code=1)
        plain, linked = self.session("tokay-35"), self.session("m1q-36")
        self.assertEqual((plain["state"], plain["rows_without_number"], plain["beside"], plain["engines"]["llama.cpp"]),
                         ("complete", [], {"llama.cpp": "b20000"}, ["b13368", "b20000"]))
        self.assertEqual((linked["state"], linked["rows_with_records"], linked["beside"], linked["engines"]["llama.cpp"]),
                         ("partial", 2, {}, ["b13368-snapdragon"]))
        (gone,), why = linked["rows_without_number"], "llama.cpp b20000 is new, but its build b20000-snapdragon could not be fetched"
        self.assertEqual(release.same_row(gone["row"]), (release.same_row(row)[0], "b20000-snapdragon"))
        self.assertTrue(gone["reason"].startswith(why), gone)
        self.assertRegex(text, r"b20000-snapdragon could not be fetched .*: 1 rows have no row of the new release beside them")
        told = [line for line in self.lines("told.txt") if "b20000-snapdragon" in line]
        self.assertEqual(len(told), 1, told)
        self.assertRegex(told[0], rf"is not complete on m1q-36: {why}")
        self.fake.llama("b20000-snapdragon", 171.25, 71.25, pinned=False)
        self.fake.ahead += 7 * DAY
        self.week()
        for phone, builds in (("tokay-35", ["b13368", "b20000"]), ("m1q-36", ["b13368-snapdragon", "b20000-snapdragon"])):
            doc = self.session(phone)
            self.assertEqual((doc["state"], doc["beside"], doc["engines"]["llama.cpp"]), ("complete", {"llama.cpp": "b20000"}, builds), phone)

    def test_which_rows_a_missing_file_of_a_new_llama_cpp_holds_up(self):
        """What a row runs on the phone decides, never the phone's name: its own word first, then the phone's setting."""
        pins = json.loads(json.dumps(release.run_cell.load_pins()))
        pinned, new = pins["android_pins"]["llama.cpp"], "b99999"
        there = {}
        for build, sha in ((new, "a"), (f"{new}-snapdragon", "b")):       # each file of a release is its own
            old = pins["llama.cpp"][build.replace(new, pinned)]
            there[build] = {**{k: sha * 64 if k.endswith("_sha256") else v for k, v in old.items()}, "engine_version": build,
                            "so_files": dict.fromkeys(old["so_files"], sha * 64)}
        cpu, gpu = LLAMA.format("", "tiny") + " turns=cpu", LLAMA.format(f"backend=gpu engine-build={pinned}-snapdragon", "tiny") + " turns=gpu"

        def run(setting, *missing):
            def fetch(_, runtime, label, *__):
                if label in missing:
                    raise RuntimeError("404")
                return there[label] if label in there else None
            said = []
            device = "m1q-36" if setting else "tokay-35"        # a phone with a Snapdragon chip runs that file whatever its setting says
            ctx = SimpleNamespace(device=device, own_list=False, index={}, settings={"new_releases": True, "engines": []},
                                  log=said.append, measured=(), alone_versions={}, again={}, less=[])
            phone = release.run_ddp.device_entry(device)["identifier"]
            with mock.patch.object(release, "fetch", fetch), mock.patch.object(release, "newer", lambda *_: {"llama.cpp": new}), \
                    mock.patch.object(release, "half_there", lambda *_: None), \
                    mock.patch.object(release.run_cell, "load_pins", lambda *_: json.loads(json.dumps(pins))), \
                    mock.patch.dict(release.run_cell.phone_settings.LLAMA_CPU, {phone: {"file": setting, "ubatch": None}}):
                rows, _, versions, lost, skips = release.prepare([cpu, gpu], ctx, str(self.folder))
            beside = ["cpu" if "turns=cpu" in row else "gpu" for row in rows if "beside" in release.options(row)]
            return beside, ["cpu" if "turns=cpu" in skip["row"] else "gpu" for skip in skips], versions, lost, {skip["reason"] for skip in skips}
        plain, linked = new, f"{new}-snapdragon"
        why = {label: f"llama.cpp {new} is new, but its build {label} could not be fetched (404)" for label in (plain, linked)}
        both = {"llama.cpp": new}
        for setting, missing, want in (("", (), (["cpu", "gpu"], [], both, [])), ("snapdragon", (), (["cpu", "gpu"], [], both, [])),
                                       ("", (linked,), (["cpu"], ["gpu"], both, [why[linked]])), ("snapdragon", (linked,), ([], ["cpu", "gpu"], {}, [why[linked]])),
                                       ("", (plain,), (["gpu"], ["cpu"], both, [why[plain]])), ("snapdragon", (plain,), (["cpu", "gpu"], [], both, [])),
                                       ("", (plain, linked), ([], [], {}, [f"llama.cpp {new} is new, but its build could not be fetched (404)"]))):
            with self.subTest(setting=setting, missing=missing):
                *got, reasons = run(setting, *missing)
                self.assertEqual(tuple(got), want)
                self.assertEqual(reasons, set(want[3]) if want[1] else set())

    def test_a_new_llama_cpp_runs_alone_with_the_file_of_the_phone(self):
        """Once both have their numbers, the new release has the row for itself. It stays with the kind of file that it ran before: else
        the next week would show a fall that is the file's."""
        row, gpu = LLAMA.format("", "tiny") + " turns=cpu", LLAMA.format("backend=gpu engine-build=b13368-snapdragon", "tiny") + " turns=gpu"
        self.fake.llama("b20000", 171.25, 71.25)
        self.fake.llama("b20000-snapdragon", 801.25, 61.25)
        pins = self.fake.pins
        done = {(release.same_row(row)[0], "b20000"), (release.same_row(gpu)[0], "b20000-snapdragon")}
        with mock.patch.dict(release.run_cell.phone_settings.LLAMA_CPU, {"one": {"file": "snapdragon", "ubatch": None},
                                                                         "two": {"file": "", "ubatch": 60}}, clear=True):
            for phone, build, ubatch in (("one", "b20000-snapdragon", None), ("two", "b20000", "60"), (None, "b20000", None)):
                (cpu, other), *_ = release.with_twins([row, gpu], {"llama.cpp": "b20000"}, [], pins, self.fail, done, phone=phone)
                alone, *_ = release.with_twins([row, gpu], {"llama.cpp": "b20000"}, [], pins, self.fail, phone=phone,
                                              alone_versions={"llama.cpp": "b20000"})
                self.assertEqual(alone, [cpu, other], phone)
                opts = release.options(cpu)
                self.assertEqual((opts.get("engine-build"), opts.get("ubatch"), opts.get("beside")), (build, ubatch, None), phone)
                self.assertEqual(release.options(other)["engine-build"], "b20000-snapdragon")
                self.assertEqual(release.build_of(cpu, pins, phone), ("llama.cpp", build), "the build that is fetched for it")
                self.assertEqual(release.same_row(cpu), release.same_row(row), "the same row to the week")
            self.assertEqual([release.build_of(row, pins, phone)[1] for phone in ("one", "two", None)], ["b13368-snapdragon", "b13368", "b13368"])
            # a row that names the plain file: beside it the first phone would run the new release's other file
            named, said = LLAMA.format("engine-build=b13368", "tiny") + " turns=cpu", []
            for phone, n in (("one", 1), ("two", 2), (None, 2)):
                out, _, left = release.with_twins([named], {"llama.cpp": "b20000"}, [], pins, said.append, phone=phone)
                self.assertEqual((len(out), len(left)), (n, 2 - n), phone)
            self.assertIn("the other file of a newer release", said[0])

    def test_a_fall_that_waits_for_a_second_night_names_the_next_run(self):
        """The new release is slower in every pair of launches, and one night calls nothing. The short text and changes.json say it with
        the day of the next weekly run."""
        self.fake.litert("v0.22.0", 330.0, 33.5, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.settings(devices=["m1q-36"])
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4") + " turns=cpu"])
        text = self.week()
        page = self.folder / "cloud-week-results" / "page"
        found = json.loads((page / "changes.json").read_text())
        began = next(iter(self.state("claim.json").values()))["epoch"]
        self.assertEqual(found["next_session"], time.strftime("%Y-%m-%d", time.gmtime(began + 7 * DAY)))
        self.assertNotIn("not decided", text.lower(), "the log may be public")
        (fall,) = [c for c in found["open"] if c["tell"]]
        said = f"ot decided yet: 18 % lower in one session (4 of 4 pairs the same way); the next session is {int(found['next_session'][8:])} "
        self.assertEqual((found["tell"], found["changed"], fall["metric"]), (True, False, "prefill_tps"))
        self.assertIn(said, fall["said"])
        for name in ("digest.txt", "index.html"):
            self.assertIn(said, (page / name).read_text().replace("\u00a0", " "))
        self.assertEqual((self.folder / "told.txt").read_text().replace("\u00a0", " ").count(said), 1, "the command of the setting tell gets it")

    def test_a_new_llama_cpp_runs_on_its_own_cpu_part(self):
        """The pinned build has a better one for this phone, as when a release drops a kind of processor. Neither the new build nor the
        ones for Snapdragon, all in one job, may take it. The first phone runs the general build only where a row
        names a step (ubatch=), which that file alone has here, and so does the new release beside it."""
        for build, cpu in (("b13368", 7), ("b20000", 6), ("b20000-snapdragon", None)):
            self.fake.llama(build, 171.25, 71.25, pinned=build == "b13368", cpu=cpu)
        self.index(llama="b20000")
        self.settings(devices=["m1q-36", "tokay-35"])
        self.write_list([LLAMA.format("", "tiny") + " turns=cpu", LITERT.format(CPU, "tiny") + " turns=cpu",
                         LLAMA.format("ubatch=512", "other") + " turns=other",
                         LLAMA.format("backend=gpu engine-build=b13368-snapdragon", "tiny") + " turns=cpu"])
        self.week()
        for device, want in (("m1q-36", {"b13368": {""}, "b20000": {"b20000"}, "b13368-snapdragon": set(), "b20000-snapdragon": set()}),
                             ("tokay-35", {"b13368": {""}, "b20000": {"b20000"}})):
            seen = {}
            for path in self.folder.glob(f"cloud-week-results/raw/*-{device}-*/app-path-android/llama.cpp*.json"):
                engine = json.loads(path.read_text())["engineVersion"]
                seen.setdefault(engine, set()).update(re.findall(
                    r"loaded CPU backend from /data/local/tmp/llmbench/(?:engines/(\S+?)/)?\S*libggml-cpu-one\.so", path.with_suffix(".log").read_text()))
            self.assertEqual(seen, want, device)

    def test_a_list_for_a_newer_program(self):
        """The newest list may hold an option that this version does not know. Then the list of the checkout counts, and not none."""
        (self.folder / "matrices").mkdir()
        here, folder, said = str(self.folder / "my.cells"), str(self.folder / "newest"), []
        with mock.patch.object(release, "INDEX", f"file://{self.folder}/releases/index.json"), mock.patch.object(release, "ours", lambda path: True):
            self.write_list([LITERT.format(CPU, "tiny") + " an-option-of-next-year=1"], "matrices/my")
            self.assertEqual(release.newest_list(here, folder, said.append), (here, self.TOO_NEW))
            self.assertRegex(said[0], r"^my\.cells: the newest one is for a newer version of this program \(my\.cells:1: .*an-option-of-next-year.*\), the one of this checkout counts$")
            self.write_list([LITERT.format(GPU, "other")], "matrices/my")
            found, older = release.newest_list(here, folder, said.append)
            self.assertEqual((android.rows_of(found), older), ([LITERT.format(GPU, "other")], ""))
            shutil.copy(found, here)
            self.assertEqual(release.newest_list(here, folder, said.append), (found, ""), "the same rows: nothing to say")
            self.write_list([LITERT.format(GPU, "other"), LITERT.format(GPU, "mine") + " turns=my-model"])
            release.newest_list(here, folder, said.append)
        self.assertEqual([line.partition(": ")[2] for line in said[1:]], [
            'the list beside BENCH_RELEASES_INDEX counts, not the one here, which also has cpu, gpu. To measure the one here, set "new_models": false',
            'the list beside BENCH_RELEASES_INDEX counts, not the one here, which also has my-model. To measure the one here, set "new_models": false'])

    def test_the_list_in_the_minutes_after_a_push(self):
        """The host of the files still has the older list under the name "main". The one of main's newest commit counts, and how the
        list here stands to it is said from the history of the clone, or not at all."""
        class Old(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                asked.append(self.path)
                body = served.get(self.path) if asked.count(self.path) > late else None
                self.send_response(200 if body is not None else 503 if "refs" in self.path else 404)
                self.end_headers()
                self.wfile.write(body or b"")

            def log_message(self, *_):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Old)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host, root, asked, late = f"http://127.0.0.1:{server.server_port}", self.folder / "clone", [], 0
        old, new, mine = (f"{LITERT.format(CPU, name)} turns={name}\n" for name in ("tiny", "other", "mine"))

        def commit(text):
            (root / "matrices/my.cells").write_text(text)
            for words in (["add", "."], ["commit", "-q", "--allow-empty", "-m", "a list"]):
                subprocess.run(["git", "-C", root, "-c", "user.name=a", "-c", "user.email=a@b.example", *words], check=True)
            return subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        def newest():
            said.clear()
            path, older = release.newest_list(str(root / "matrices/my.cells"), str(self.folder / "newest"), said.append)
            return Path(path).read_text(), older
        (root / "matrices").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", root], check=True)
        before, sha = commit(old), commit(new)
        refs = "/o/bench/info/refs?service=git-upload-pack"
        served = {"/o/bench/main/matrices/my.cells": old.encode(), f"/o/bench/{sha}/matrices/my.cells": new.encode(),
                  refs: f"003e{'b2' * 20} refs/heads/a\n003d{sha} refs/heads/main\n0000".encode()}
        said, head = [], f"my.cells: the list of main at its newest commit, {sha[:9]}, counts, not the one here"
        cure = 'To measure the one here, set "new_models": false'
        with mock.patch.multiple(release, INDEX=f"{host}/o/bench/main/releases/index.json", RAW=host, GIT=host, ROOT=str(root),
                                 RETRY_S=(0, 0), ours=lambda path: True):
            self.assertEqual((newest(), said), ((new, ""), []), "a clone at main's newest commit")
            late = 2
            self.assertEqual((newest(), said), ((new, ""), []), "the host knows the new sha only when it is asked again")
            late = 0
            commit(mine)
            self.assertEqual((newest(), said), ((new, ""), [f"{head}, which also has mine. The one here builds on that commit. {cure}"]))
            subprocess.run(["git", "-C", root, "checkout", "-q", "--detach", before], check=True)
            self.assertEqual((newest(), said), ((new, ""), [f"{head}, which also has tiny. This clone does not have that commit yet. {cure}"]))
            commit(old + mine)
            self.assertEqual((newest(), said), ((new, ""), [f"{head}, which also has tiny, mine. This clone does not have that commit yet. {cure}"]),
                             "an old clone with a commit of one's own on top, made after main's")
            with mock.patch.object(session, "of_git", lambda *_: None):
                self.assertEqual((newest(), said), ((new, ""), [f"{head}, which also has tiny, mine. {cure}"]), "a folder without git")
            (root / "matrices/my.cells").write_text(old)
            self.assertEqual((newest(), said), ((new, ""), [f"{head}, which also has tiny. The one here has changes that are in no commit. {cure}"]))
            for answer in (None, b"0000"):
                served[refs] = answer
                self.assertEqual(newest(), (old, "The newest list of models could not be fetched, so this run measures the list of its own version."))
                self.assertRegex(said[0], r"^my\.cells: the newest one could not be fetched \(the newest commit of main: .+\), the one of this checkout counts$")
        self.assertNotIn("/o/bench/main/matrices/my.cells", asked)

    def test_the_second_week_answers_the_first(self):
        """A release that is much slower is told after one session, as not decided yet. The next week calls it, the one after that has nothing
        to tell, and where the next week does not show the fall that is told too: each once. A fall that comes again after that is a new one.
        The end of a fall is no red job (cloud-week.yml looks for */log/*-news-*.txt). Asked for one of these runs after the last, ./bench
        digest --run says what that run said."""
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4") + " turns=cpu"])
        once = "Not decided yet: 70 % lower in one session (4 of 4 pairs the same way); "
        for name, course in (("holds", ((120.0, once, True), (120.0, "Slower: LiteRT-LM v0.22.0 is 70 % slower ", True), (120.0, "", False),
                                        # without the older release nobody can say that it is over; the week after this one has both once more
                                        (402.0, "alone it is back at the old speed since ", False),
                                        (120.0, ". Alone it had read 402 on ", True), (120.0, "", False))),
                             ("gone", ((120.0, once, True), (402.0, "Not confirmed: the 70 % fall of ", False), (402.0, "", False))),
                             # the older release has left the run in the third week
                             ("again", ((120.0, once, True), (402.0, "Not confirmed: the 70 % fall of ", False), (120.0, ". It had recovered on ", True)))):
            self.settings(devices=["m1q-36"], name=name, results=f"results-{name}")
            for week, (speed, said, red) in enumerate(course):
                self.fake.litert("v0.22.0", speed, 31.75, pinned=False)      # the reply is as fast as the older one's
                before, news = len("\n".join(self.lines("told.txt"))), set(self.folder.glob("*/log/*-news-*.txt"))
                self.week()
                told = "\n".join(self.lines("told.txt"))[before:]
                self.assertTrue(said in told if said else not told, (name, week, told))
                self.assertEqual(set(self.folder.glob("*/log/*-news-*.txt")) != news, red, (name, week))
                self.fake.ahead += 7 * DAY
        results = self.folder / "results-holds"
        for folder, said in zip(sorted((results / "raw").iterdir()), (once, "Slower: LiteRT-LM v0.22.0 is 70 % slower ", "", "")):
            asked = subprocess.run([sys.executable, os.path.join(settings.ROOT, "bench"), "digest", "--results", results, "--run", folder.name],
                                   capture_output=True, text=True)
            words = (results / "page/digest.txt").read_text()
            self.assertEqual((asked.returncode, words, said in words), (10 if "Slower" in said else 0, (folder / "digest.txt").read_text(), True),
                             (folder.name, asked.stdout, asked.stderr))

    TOO_NEW = ("The newest list of models is for a newer version of this program, so this run measures the list of its own version. "
               "Write the sha of a newer commit into your workflow, or update your clone.")

    def test_the_list_is_of_the_same_commit_as_the_limit(self):
        """A model that a later commit adds does not reach a run by itself: the longer list would meet the limit of the older version."""
        (self.fake.folder / "matrices").mkdir()
        self.fake.index = f"{self.fake.url}/releases/index.json"
        newest = [LITERT.format(CPU, "tiny") + " turns=tiny", LITERT.format(CPU, "other") + " turns=other"]
        self.write_list(newest)
        for name in ("my.cells", "my.files.json"):
            shutil.copy(self.folder / name, self.fake.folder / "matrices" / name)
        self.write_list(newest[:1])
        self.settings(devices=["m1q-36"])
        path = self.folder / "cloud-week.json"
        path.write_text(json.dumps({key: value for key, value in json.loads(path.read_text()).items() if key != "new_models"}))
        with mock.patch.dict("os.environ", FAKE_OWN_LIST="1"):
            self.week()
        self.assertEqual((self.session("m1q-36")["rows_with_records"], self.session("m1q-36")["list"].get("older")), (1, None))

    def test_a_list_for_a_newer_program_is_told_every_week(self):
        """The model that only the newest list has is gone from the week, and the week is no plain "complete". Nobody is told in a week with
        the newest list, before and after. A list that is not there any more is the same; one that the network holds back has its own words."""
        (self.fake.folder / "matrices").mkdir()
        self.fake.index = f"{self.fake.url}/releases/index.json"
        self.settings(devices=["m1q-36"], new_models=True)
        good = [LITERT.format(CPU, "tiny") + " turns=tiny", LITERT.format(CPU, "other") + " turns=other"]
        self.write_list(good)
        shutil.copy(self.folder / "my.files.json", self.fake.folder / "matrices/my.files.json")
        self.write_list(good[:1])
        newest = self.fake.folder / "matrices/my.cells"
        with mock.patch.dict("os.environ", FAKE_OWN_LIST="1"):
            for last, rows, text in (("", 2, []), *[(" an-option-of-next-year=1", 1, [self.TOO_NEW])] * 3, ("", 2, []), (None, 1, [self.TOO_NEW]),
                                     (503, 1, ["The newest list of models could not be fetched, so this run measures the list of its own version."])):
                if last is None:
                    newest.unlink()
                elif last == 503:
                    self.fake.hub_says["my.cells"] = 503
                else:
                    newest.write_text("\n".join(good) + last + "\n")
                before = self.lines("told.txt")
                line = self.week(code=1 if text else 0).splitlines()[-1]
                doc = self.session("m1q-36")
                self.assertEqual((doc["rows_with_records"], self.lines("told.txt")[len(before):], doc["list"].get("older"), doc.get("less", [])),
                                 (rows, text, {"list of models": text[0]} if text else None, text))
                self.assertRegex(line, r"run \d+: a part is missing: The newest list of models .* its own version; " if text else r"run \d+: complete; ")
                self.fake.ahead += 7 * DAY

    def test_the_checkout_of_these_tests_holds_no_later_release(self):
        """The repository's own index names a release from the day it comes out, before the pins move to it."""
        index = json.loads((fake_cloud.ROOT / "releases/index.json").read_text())
        for builds in index["latest"].values():
            builds["v99.0.0"] = {}
        index["upstream"]["llama.cpp"] = "b99999"
        held = fake_cloud.index_at(index, self.fake.pins["android_pins"])
        self.assertEqual((held["upstream"]["llama.cpp"], [p for p, builds in held["latest"].items() if "v99.0.0" in builds]), ("b13368", []))
        self.assertIn("v0.21.0", held["latest"]["android-arm64"])

    def test_a_run_that_cannot_look_for_new_releases_says_so_every_week(self):
        """A release is out and slower, and the index that names it cannot be fetched, or has a form of a later version. When it is back, the
        release is measured."""
        self.fake.litert("v0.22.0", 201.25, 16.5, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.fake.index = f"{self.fake.url}/releases/index.json"
        self.settings(devices=["m1q-36"])
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4") + " turns=cpu"])
        words = "The newest index of releases {}, so this run measures no release that came out after this program.{}"
        lost, later = ("could not be fetched", ""), release.LATER
        for (why, cure), status, page in ((lost, 503, None), (lost, None, "<html>a page of the line in between"), (later, 404, None),
                                          (later, None, '{"releases": "in another form"}'), ((None, None), None, None)):
            self.index(litert=["v0.21.0", "v0.22.0"])
            self.fake.hub_says = {"index.json": status} if status else {}
            if page:
                (self.fake.folder / "index.json").write_text(page)
            before = self.lines("told.txt")
            code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
            self.assertEqual((code, f"less than was asked, so this plan ends with exit code 1\n  {words.format(why, cure)}\n" in text), (bool(why), bool(why)), text)
            line, told = self.week(code=1 if why else 0).splitlines()[-1], self.lines("told.txt")[len(before):]
            self.assertRegex(line, r"run \d+: a part is missing: The newest index of releases .* after this program; " if why else r"run \d+: complete; ")
            self.assertEqual([text for text in told if "index of releases" in text], [words.format(why, cure)] if why else [])
            self.assertEqual(self.session("m1q-36")["engines"]["litert-lm"], ["v0.21.0"] if why else ["v0.21.0", "v0.22.0"])
            self.fake.ahead += 7 * DAY
        self.assertRegex("\n".join(told), "Not decided yet: 50 % lower|Slower: LiteRT-LM")

    def test_the_dry_run_of_a_week_with_a_new_release(self):
        """It names the limit the run will have, and --first stays what it is."""
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.settings(devices=["m1q-36"], dollars_per_week={"normal": 7, "release": 9})
        (self.folder / "matrices").mkdir()
        self.write_list([LITERT.format(CPU, "tiny") + " turns=first"], "matrices/ddp-first-v1")
        for litert, limit, rows in ((["v0.21.0"], 7, 3), (["v0.21.0", "v0.22.0"], 9, 5)):
            self.index(litert=litert)
            for more, dollars, count in (([], limit, rows), (["--first"], 7, 1)):
                code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run", *more)
                self.assertEqual(code, 0, text)
                self.assertIn(f"limit {dollars}; nothing was billed", text)
                jobs = re.findall(r"^  m1q-36-\S+ +(\d+) .* (\S+)$", text, re.M)
                self.assertEqual((sum(int(n) for n, _ in jobs), {model for _, model in jobs}), (count, {"Tiny"}), text)
        self.assertEqual(self.fake.paid, [])
        self.assertIn("of 9 dollars", self.week())

    def test_the_dry_run_says_what_a_warm_phone_may_add(self):
        """The lab holds the clock of the Galaxy S26 down: a run on its CPU waits for it. No other phone, and no job without a row on the CPU."""
        said = "Galaxy S26: a run on the CPU waits until the phone is back at its usual clock; on cool phones that takes no time, on warm ones up to {} minutes, {} dollars more\n"
        rows = [LITERT.format(CPU, "tiny") + " turns=a", LITERT.format(GPU, "tiny") + " turns=a"]
        self.settings(dollars_per_minute=0.1)
        for lines, minutes, dollars in ((rows, 2, "0.20"), (rows[1:], 0, "")):       # two launches on the CPU: at least the 120 s of any job
            self.write_list(lines)
            code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
            self.assertEqual((code, text.count("back at its usual clock"), said.format(minutes, dollars) in text), (0, bool(minutes), bool(minutes)), text)
        # the money is enough by the estimate, and not when the first job waits two minutes
        self.write_list([*rows, LITERT.format(CPU, "own") + " turns=b"])
        for limit, line in ((1.4, "if all of them wait that long, over the limit of 1.4 dollars, not measured: m1q-36-b\n"), (2, "")):
            self.settings(devices=["m1q-36"], dollars_per_minute=0.1, dollars_per_week=limit)
            code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
            self.assertEqual((code, "by the estimate all jobs are within the limit" in text, "if all of them wait" in text, line in text), (0, True, bool(line), True), text)

    def test_the_dry_run_names_the_models_that_wait(self):
        """The end of a generated list, once a list and each reason once."""
        self.settings()
        self.assertNotIn("followed, but", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])
        with open(self.folder / "my.cells", "a") as fh:
            fh.write("\n# Not in this list yet:\n#   Big A: its files with the same bits are 16.9 GB; this run takes files of up to 4.5 GB\n#   Small: no LiteRT-LM file of it is in this list\n"
                     "#   Big B (Q2_0): its files are 5.1 GB; this run takes files of up to 4.5 GB\n")
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual((code, text.splitlines()[-4:]), (0, [
            "followed, but not in the list for android yet:", "  files over the 4.5 GB of this run: Big A (16.9 GB), Big B (Q2_0) (5.1 GB)",
            "  no LiteRT-LM file of it is in this list: Small", "cloud-week: dry run, nothing was started or billed"]))

    def test_why_a_runtime_has_no_row_is_said_and_is_no_news(self):
        """A row with exclude= is not measured: its reason stands in the dry run and in the session, and the short text, which
        would repeat it every week, leaves it out."""
        why = "android llama.cpp org/Tiny native-benchmark-1024x256 exclude=no-public-file-with-the-same-bits turns=cpu"
        unmeasured = why.replace("org/Tiny", "org/Other").replace("turns=cpu", "turns=other")
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu"])
        with open(self.folder / "my.cells", "a") as fh:     # such a row names no file
            fh.write(f"{why}\n{unmeasured}\n")
        self.settings(devices=["m1q-36"])
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertIn("\n  left out: llama.cpp org/Tiny native-benchmark-1024x256: no public file with the same bits\n", text)
        self.assertNotIn("org/Other", text)
        self.assertIn("run 0001: complete", self.week())
        self.assertEqual([(r["row"], r["reason"]) for r in self.session("m1q-36")["rows_without_number"]],
                         [(why, "no public file with the same bits")])
        results = self.folder / "cloud-week-results/page"
        said = (results / "digest.txt").read_text()
        self.assertNotIn("No number", said)
        found = json.loads((results / "changes.json").read_text())["without_number"]
        self.assertEqual([(m["runtime"], m["reason"], m["never"]) for m in found], [("llama.cpp", "no public file with the same bits", True)])

    def test_an_unknown_phone_is_answered_with_the_phones_by_name(self):
        self.settings()
        code, text = self.fake.week(self.folder / "cloud-week.json", "--first", "--dry-run", "--device", "pixel-10-pro")
        self.assertEqual(code, 2, text)
        self.assertRegex(text.splitlines()[-1], r"--device pixel-10-pro: not in android/ddp/devices\.json, which has .*Galaxy S26 \(m1q-36\).*Pixel 8a \(akita-34, akita-35\)")

    def test_the_other_price_names_what_the_limit_takes_from_it(self):
        """A week with ExecuTorch can cost less than one without it, for a job that no longer fits."""
        self.fake.executorch(ET, 1250, 4080)
        rows = [LITERT.format(CPU, "tiny") + " turns=cpu", LITERT.format(CPU, "own") + " turns=cpu-own"]
        long = EXECUTORCH.replace("runs=1 cooldown=0", "runs=9 cooldown=30") + " turns=cpu"
        self.write_list([*rows, long])
        self.put("my.cells", "\n".join([*rows, f"{settings.ASKED} {long}"]) + "\n")
        self.settings(devices=["tokay-35"], dollars_per_week=1.55)
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertIn("by the estimate all jobs are within the limit", text)
        self.assertRegex(text, r"(?m)^with ExecuTorch too .*: about \d+ minutes, [0-9.]+ dollars, without tokay-35-cpu-own \(over the limit\)$")
        self.settings(devices=["tokay-35"], dollars_per_week=100)
        self.assertRegex(self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1], r"(?m)^with ExecuTorch too .* dollars$")

    def test_the_dry_run_says_a_reason_once(self):
        gpu = "backend=gpu engine-build=b13368-snapdragon"
        self.write_list([LITERT.format(CPU, "tiny"), LLAMA.format(gpu, "tiny"), LLAMA.format(gpu, "other")])
        self.settings(devices=["tokay-35"])
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertIn("  left out: 2 rows of llama.cpp: llama.cpp's GPU build runs on Adreno GPUs only, this phone has none\n", text)
        self.write_list([LITERT.format(CPU, "tiny") + " no-such-option=1"])
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual(code, 2, text)
        self.assertRegex(text.splitlines()[-1], "^cloud-week: nothing was billed: .*no-such-option")

    def test_a_private_build_from_a_bucket(self):
        folder = self.fake.litert("own-main-0a1b2c3-SHA", 451.25, 35.75, pinned=False)
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            tar.add(folder, "build")
        sha = hashlib.sha256(packed.getvalue()).hexdigest()
        self.fake.objects["builds/main.tar.gz"] = packed.getvalue()
        engine = {"label": "main-0a1b2c3", "archive": "gs://made-up-builds/builds/main.tar.gz", "sha256": sha}
        self.settings(devices=["m1q-36"], engines=[engine])
        self.week()
        doc = self.session("m1q-36")
        self.assertIn(f"own-main-0a1b2c3-{sha[:8]}", doc["engines"]["litert-lm"])
        self.assertEqual((doc["rows_with_records"], doc["rows_without_number"]), (5, []))
        self.assertEqual(self.lines("told.txt"), [])

    def own(self, label, *speeds):
        """One build for the setting engines, in its bucket."""
        folder, packed = self.fake.litert(f"own-{label}", *speeds, pinned=False), io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            tar.add(folder, "build")
        self.fake.objects[f"builds/{label}.tar.gz"] = packed.getvalue()
        return {"label": label, "archive": f"gs://made-up-builds/builds/{label}.tar.gz", "sha256": hashlib.sha256(packed.getvalue()).hexdigest()}

    def dry(self):
        """(exit code, the text, {job: the most dollars it can cost}, {job: its estimated dollars}) of --dry-run"""
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        jobs = re.findall(r"(?m)^  (m1q-36-\S+|tokay-35-\S+) +\d+ +\S+ +(\S+) +(\S+)", text)
        return code, text, {name: float(most) for name, _, most in jobs}, {name: float(cost) for name, cost, _ in jobs}

    def test_the_limit_takes_no_own_build_from_a_model(self):
        """The pinned release and the build of one's own are measured together or not at all; the last model falls whole, and is told by the
        build's name."""
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu", LITERT.format(GPU, "tiny") + " turns=gpu"])
        engine = self.own("main-0a1b2c3", 451.25, 35.75)
        self.settings(devices=["m1q-36"], engines=[engine])
        _, _, most, cost = self.dry()
        self.settings(devices=["m1q-36"], engines=[engine], dollars_per_week=round(cost["m1q-36-cpu"] + most["m1q-36-gpu"] - 0.02, 2))
        code, text, _, _ = self.dry()
        self.assertIn("\nover the limit, not measured, neither the release nor your build main-0a1b2c3: m1q-36-gpu\n", text)
        self.assertEqual((code, "without the new" in text), (0, False), text)
        text = self.week(code=3)
        self.assertIn("the limit cut the list; over the limit, neither the release nor your build main-0a1b2c3: m1q-36-gpu; ", text.splitlines()[-1])
        doc = self.session("m1q-36")
        self.assertEqual([(len(job["rows"]), job["state"]) for job in doc["jobs"]], [(2, "complete"), (2, "failed")])
        self.assertEqual(doc["rows_with_records"], 2)
        self.assertEqual({(release.options(r["row"])["turns"], r["reason"][:14]) for r in doc["rows_without_number"]}, {("gpu", "over the limit")})

    def test_a_new_release_falls_before_an_own_build(self):
        """Money for the build or for the new release: the build is measured, beside the pinned release. The limit that is enough for it
        without a new release is enough with one, and a cent less stops the week in both."""
        self.write_list([row.replace("runs=1 cooldown=0", "runs=2 cooldown=300") for row in (LITERT.format(CPU, "tiny") + " turns=cpu", LITERT.format(GPU, "tiny") + " turns=gpu")])
        (self.fake.tools / "sleep").write_text('#!/bin/sh\n[ "$1" = 300 ] || exec /bin/sleep "$1"\n')
        (self.fake.tools / "sleep").chmod(0o755)
        engine = self.own("main-0a1b2c3", 451.25, 35.75)
        self.settings(devices=["m1q-36"], engines=[engine])
        _, _, alone, cost = self.dry()
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        _, _, both, _ = self.dry()
        self.assertGreater(both["m1q-36-cpu"], alone["m1q-36-cpu"] + 0.3)
        for limit, code in ((alone["m1q-36-cpu"] + 0.01, 0), (alone["m1q-36-cpu"] - 0.02, 2)):
            self.settings(devices=["m1q-36"], engines=[engine], dollars_per_week=round(limit, 2))
            got, text, _, _ = self.dry()
            self.assertEqual(got, code, text)
        self.settings(devices=["m1q-36"], engines=[engine], dollars_per_week=round(cost["m1q-36-cpu"] + alone["m1q-36-gpu"] + 0.05, 2))
        without = "over the limit, without the new release, because your build main-0a1b2c3 comes first: m1q-36-cpu, m1q-36-gpu"
        self.assertIn(f"\n{without}\n", self.dry()[1])
        line = self.week(code=3).splitlines()[-1]       # the first job ends below its estimate, so the second one has the money for all three
        self.assertIn(f"the limit cut the list; {without.removesuffix(', m1q-36-gpu')}; ", line)
        doc = self.session("m1q-36")
        self.assertEqual([([release.options(row).get("beside", "")[:5] for row in job["rows"]], {release.options(row)["runs"] for row in job["rows"]}, job["state"])
                          for job in doc["jobs"]], [(["", "own-m"], {"3"}, "complete"), (["", "v0.22", "own-m"], {"2"}, "complete")])
        self.assertEqual([(release.options(r["row"])["beside"], r["reason"][:14]) for r in doc["rows_without_number"]], [("v0.22.0", "over the limit")])

    def test_the_table_of_the_dry_run_adds_up_to_its_sum(self):
        """The columns hold what the limit leaves: a job without its new version has the smaller amount, and one that falls has none, but its
        line says what it would cost."""
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.write_list([row.replace("runs=1 cooldown=0", "runs=2 cooldown=300") for row in (LITERT.format(CPU, "tiny") + " turns=cpu", LITERT.format(GPU, "tiny") + " turns=gpu")])

        def table(limit, code=0):
            self.settings(devices=["m1q-36"], dollars_per_week=limit)
            got, text, most, cost = self.dry()
            self.assertEqual(got, code, text)
            minutes, dollars = re.search(r"(?m)^about (\d+) minutes, (\S+) dollars", text).groups()
            rows = re.findall(r"(?m)^  m1q-36-\S+ +\d+ +(\S+) ", text)
            self.assertAlmostEqual(sum(map(float, rows)), float(minutes), delta=0.61)
            self.assertAlmostEqual(sum(cost.values()), float(dollars), delta=0.0151)
            return text, most, cost
        _, alone, old = table(30)
        self.index(litert=["v0.21.0", "v0.22.0"])
        text, most, cost = table(30)
        self.assertEqual((len(cost), "over the limit" in text, "new version" in text), (2, False, False), text)
        text, _, fell = table(round(cost["m1q-36-cpu"] + most["m1q-36-gpu"] - 0.02, 2))
        self.assertEqual(fell, {"m1q-36-cpu": cost["m1q-36-cpu"], "m1q-36-gpu": old["m1q-36-gpu"]}, text)
        self.assertRegex(text, r"(?m)^  m1q-36-cpu +2 .* Tiny$")
        self.assertRegex(text, r"(?m)^  m1q-36-gpu +1 .* Tiny, without the new version$")
        text, _, left = table(round(old["m1q-36-cpu"] + alone["m1q-36-gpu"] - 0.02, 2))
        self.assertEqual(left, {"m1q-36-cpu": old["m1q-36-cpu"]}, text)
        self.assertRegex(text, rf"(?m)^  m1q-36-gpu +- +- +- +-  Tiny, over the limit \({cost['m1q-36-gpu']:.2f} dollars, {most['m1q-36-gpu']:.2f} at most\)$")
        self.assertIn("\nover the limit, not measured: m1q-36-gpu\n", text)

    def test_what_fell_and_what_was_not_had_stand_in_one_line(self):
        """The limit takes a model from a build of one's own, and the new release is published with one of its two archives: the last line says both,
        each once."""
        self.fake.litert("v0.22.0", 501.25, 33.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        path = self.fake.folder / "index.json"
        index = json.loads(path.read_text())
        del index["latest"]["android-arm64"]["v0.22.0"]["pregpu"]
        path.write_text(json.dumps(index))
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu", LITERT.format(GPU, "tiny") + " turns=gpu"])
        engine = self.own("main-0a1b2c3", 451.25, 35.75)
        self.settings(devices=["m1q-36"], engines=[engine])
        _, _, most, cost = self.dry()
        self.settings(devices=["m1q-36"], engines=[engine], dollars_per_week=round(cost["m1q-36-cpu"] + most["m1q-36-gpu"] - 0.02, 2))
        half = "LiteRT-LM v0.22.0 is published with one of its two Android builds only, so this run does not measure it"
        text = self.dry()[1]
        self.assertIn("\nover the limit, not measured, neither the release nor your build main-0a1b2c3: m1q-36-gpu\n", text)
        self.assertIn(f"\nless than was asked, so this plan ends with exit code 1\n  {half}. A run measures it once both are there.\n", text)
        line = self.week(code=1).splitlines()[-1]
        self.assertIn(f"run 0001: a part is missing: {half}; over the limit, neither the release nor your build main-0a1b2c3: m1q-36-gpu; ", line)
        self.assertEqual((line.count("m1q-36-gpu"), line.count("v0.22.0")), (1, 1), line)

    def test_a_limit_without_room_for_an_own_build_stops_before_anything_is_paid(self):
        """The smallest limit it names is enough, and a cent less is not. With it the next start begins at once."""
        engine = self.own("main-0a1b2c3", 451.25, 35.75)
        self.settings(engines=[engine])
        most = self.dry()[2]["m1q-36-cpu"]
        self.settings(engines=[engine], dollars_per_week=0.1)
        code, text, _, _ = self.dry()
        said = re.search(r"\ncloud-week: nothing was billed: a limit of 0\.1 dollars leaves no job for your build main-0a1b2c3; "
                         r"the smallest limit that is enough is (\S+) dollars \(dollars_per_week\)\n$", text)
        self.assertTrue(said, text)
        self.assertEqual(code, 2)
        self.assertAlmostEqual(float(said[1]), most, delta=0.0101)
        for limit in (0.1, round(float(said[1]) - 0.01, 2)):
            self.settings(engines=[engine], dollars_per_week=limit)
            line = self.week(code=2).splitlines()[-1]
            self.assertEqual(line, f"cloud-week: nothing was billed: a limit of {limit:g} dollars leaves no job for your build main-0a1b2c3; "
                                   f"the smallest limit that is enough is {said[1]} dollars (dollars_per_week)")
            self.assertEqual((self.fake.paid, self.state("claim.json")), ([], {}))
        self.settings(engines=[engine], dollars_per_week=float(said[1]))
        self.assertIn("; over the limit, neither the release nor your build main-0a1b2c3: m1q-36-gpu, tokay-35-cpu, tokay-35-gpu; ",
                      self.week(code=1).splitlines()[-1], "the second phone has no number at all")
        self.assertEqual({label for label in self.session("m1q-36")["engines"]["litert-lm"] if label.startswith("own-")},
                         {f"own-main-0a1b2c3-{engine['sha256'][:8]}"})

    def test_the_limit_is_lower_than_when_the_run_with_an_own_build_began(self):
        """A start that was cut off before its first job, and a lower limit at the next one: nothing is handed in. A run with a job on its
        way goes on, and so does the end of one that was stopped or whose week is over."""
        jobs, ran = [{"name": "a", "minutes": 2, "rows": [f"{LITERT.format(CPU, 'a')} beside=own-one-0123abcd"]}], []
        store = Folder(str(self.folder / "store"))
        money = SimpleNamespace(limit=1, price=1, paid=0, open={}, shut="", most=lambda job: 3, run_all=ran.append)
        money.forms = lambda jobs, spent: cloud.Cloud.forms(money, jobs, spent)
        this = SimpleNamespace(cloud=money, store=store, run="0001", stopped=lambda: False, aside=contextlib.nullcontext, ask=lambda device, call: call(device),
                               driver=lambda device: SimpleNamespace(plan=lambda ctx: {"parts": jobs}, run=lambda ctx, planned: {}), answer=lambda device, answer: answer)
        with mock.patch.object(week, "Context"):
            with self.assertRaisesRegex(SystemExit, "^a limit of 1 dollars leaves no job for your build one; the smallest limit that is enough is 3.00 dollars"):
                week.Week.measure(this, ["m1q-36"])
            self.assertEqual(ran, [])
            for change in ({"stopped": lambda: True}, {"cloud": SimpleNamespace(**{**vars(money), "shut": cloud.LEFT})}):
                week.Week.measure(SimpleNamespace(**{**vars(this), **change}), ["m1q-36"])
            write_doc(store, "state/0001/jobs/a.1.sent.json", {})
            week.Week.measure(this, ["m1q-36"])
        self.assertEqual(ran, [jobs] * 3)

    def test_the_first_job_with_each_own_build_counts_for_the_smallest_limit(self):
        def row(name, *labels):
            return [LITERT.format(CPU, name), *(f"{LITERT.format(CPU, name)} beside=own-{label}-0123abcd" for label in labels)]
        jobs = [{"name": "a", "minutes": 2, "rows": row("a")}, {"name": "b", "minutes": 2, "rows": row("b", "one")},
                {"name": "c", "minutes": 2, "rows": row("c", "one", "two")}]
        for limit, spent, want in ((7, 0, ""), (6.9, 0, "two; the smallest limit that is enough is 7.00 "), (4.9, 0, "one and two; the smallest limit that is enough is 7.00 "),
                                   (7, 1, "two; the smallest limit that is enough is 8.00 dollars (dollars_per_week), 1.00 dollars of it for what other runs ")):
            money = SimpleNamespace(limit=limit, price=1, paid=spent, open={}, most=lambda job: 1.5 * job["minutes"])
            money.forms = lambda jobs, spent, money=money: cloud.Cloud.forms(money, jobs, spent)
            words = week.without_a_job(money, jobs)
            self.assertIn(want, words) if want else self.assertEqual(words, "")

    def told(self):
        """What the command of the setting tell got since the last look."""
        path = self.folder / "told.txt"
        text = path.read_text() if path.is_file() else ""
        path.write_text("")
        return text

    def test_slower_names_a_command_with_the_file_of_that_run(self):
        """The newest changes.json is another one a week later. The run's own stays in the bucket, and a folder that may be published names no bucket."""
        import engine_bisect
        self.fake.litert("v0.22.0", 120.0, 33.5, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.settings(devices=["m1q-36"])
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4") + " turns=cpu"])
        self.week()
        self.assertNotIn("bench bisect", self.told(), "not decided yet")
        self.fake.ahead += 7 * DAY
        # the run made a page and a text at an earlier start, for another device, and one start died between its two files: nothing there is written over
        earlier = {"edge-llm-bench/week/page/0002.json": b'{"schema": "bench-changes.v1", "cells": []}', "edge-llm-bench/week/page/0002-2.html": b"half a start"}
        self.fake.objects.update(earlier)
        self.week()
        self.assertEqual({name: self.fake.objects[name] for name in earlier}, earlier)
        page = (self.folder / "cloud-week-results" / "page" / "index.html").read_bytes()
        self.assertEqual(self.fake.objects["edge-llm-bench/week/page/0002-3.html"], page)
        told = "\n".join(self.lines("told.txt"))
        self.assertIn("/edge-llm-bench/week/page/0002-3.html", told, "the page of the same start")
        self.assertIn("page/0002-3.html", sorted((self.folder / "cloud-week-results" / "raw").glob("*/digest.txt"))[-1].read_text())
        slower, command = re.search(r"(?m)^(Slower: LiteRT-LM v0\.22\.0 is .*)\n(Which change in v0\.22\.0 made it slower\? .*)$", self.told()).groups()
        name, number = re.search(r": \./bench bisect gs://made-up-bucket/(edge-llm-bench/week/page/0002-3\.json):(\d+) --route ddp:m1q-36 --dry-run$", command).groups()
        with tempfile.TemporaryDirectory() as scratch:
            path = os.path.join(scratch, "0002.json")
            Path(path).write_bytes(self.fake.objects[name])
            _, _, fall = engine_bisect.listed_fall(path, int(number))
        self.assertEqual((fall["bad"], fall["decided"], f"{-fall['pct']:.0f} % slower" in slower), ("v0.22.0", True, True), slower)
        copies = sorted((self.folder / "cloud-week-results" / "raw").glob("*/digest.txt"))
        text = copies[-1].read_text()
        self.assertNotIn("made-up-bucket", text)
        self.assertIn(f"./bench bisect {copies[-1].parent.resolve()}/changes.json:{number} ", text.replace(str(self.folder), str(self.folder.resolve())))

    def test_a_fall_in_its_first_session_is_told(self):
        """Nothing counts as changed yet, and the next session is a week away: somebody hears of it now."""
        self.fake.litert("v0.22.0", 330.0, 33.5, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2501.25, 85.75, pinned=False)
        self.index(litert=["v0.21.0", "v0.22.0"])
        self.settings(devices=["m1q-36"])
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4") + " turns=cpu"])
        self.week()
        self.assertEqual(self.session("m1q-36")["changed"], [])
        self.assertRegex(self.told(), r"Not decided yet: 18 % lower in one session \(4 of 4 pairs the same way\); the next session is \d+ \w+ \d{4}\. LiteRT-LM prompt speed with ")
        self.assertIn("nothing due", self.week())
        self.assertEqual(self.told(), "")

    def test_a_fall_of_the_same_version_is_told(self):
        """Half the prompt speed and no new version: told in the first run as not decided yet, and as lower in the second."""
        self.settings(devices=["m1q-36"])
        self.write_list([f"{row} turns=a".replace("runs=1", "runs=4") for row in (LITERT.format(CPU, "tiny"), LLAMA.format("", "tiny"))])
        self.week()
        self.fake.litert("v0.21.0", 200.5, 31.75)
        for said in ("", r"Not decided yet: 50 % lower in one session; the next session is \d+ \w+ \d{4}\. LiteRT-LM v0\.21\.0 prompt speed with .* read 200 tokens per "
                         r"second, the run before \(\d+ \w+\) 401\.", r"(?m)^Lower: LiteRT-LM v0\.21\.0 prompt speed with .* 50 % lower with the same version in 2 runs in a row\."):
            told = self.told()
            self.assertRegex(told, said) if said else self.assertEqual(told, "")
            self.fake.ahead += 7 * DAY
            self.week()
        self.assertEqual(self.told(), "", "said once")

    def test_a_version_that_keeps_crashing_in_some_runs(self):
        """The other runs give its number, so no row is lost and no number changed."""
        self.settings(devices=["m1q-36"])
        self.write_list([LITERT.format(CPU, "flaky").replace("runs=1", "runs=4") + " turns=cpu"])
        for number in range(1, 7):
            if number == 6:
                (self.fake.out / "recovered").touch()
            last = self.week().splitlines()[-1]
            self.assertEqual((self.session("m1q-36")["state"], self.session("m1q-36")["rows_without_number"]), ("complete", []))
            if number < 6:
                self.assertRegex(last, r"less than was asked: 1 of 4 runs of LiteRT-LM v0\.21\.0 with .*, CPU failed \(exit code 139\)")
            else:
                self.assertIn("complete", last)
                self.assertNotIn("failed", last)
            told = self.told()
            if number in (1, 2, 5):
                self.assertRegex(told, r"Some runs ended with an error: LiteRT-LM v0\.21\.0 with .*, CPU, 1 of 4 runs \(exit code 139\)\.")
            else:
                self.assertEqual(told, "")
            self.fake.ahead += 7 * DAY

    def test_a_row_that_the_list_leaves_out_has_its_reason(self):
        """A row with exclude= is a note of the list: it comes into the records with its words, for the models that this phone measures, and is no news."""
        note = LLAMA.format("backend=gpu engine-build=b13368-snapdragon exclude=its-file-is-too-large-for-this-phone", "tiny") + " turns=tiny"
        self.settings(devices=["m1q-36"], models=1)
        self.write_list([LITERT.format(CPU, "tiny") + " turns=tiny", note, LITERT.format(CPU, "other") + " turns=other", note.replace("tiny", "other")])
        with mock.patch.dict("os.environ", FAKE_OWN_LIST="1"):
            self.assertIn("left out: llama.cpp org/Tiny-GGUF native-benchmark-1024x256 backend=gpu: its file is too large for this phone\n", self.fake.week(self.folder / "cloud-week.json", "--dry-run")[1])
            self.assertIn("run 0001: complete; ", self.week())
        doc = self.session("m1q-36")
        self.assertEqual((doc["rows_planned"], doc["rows_with_records"], doc["rows_without_number"]),
                         (2, 1, [{"row": note, "reason": "its file is too large for this phone"}]))
        self.assertEqual(self.lines("told.txt"), [])

    def test_an_own_build_that_got_slower_is_told(self):
        folder = self.fake.litert("own-tenth", 40.125, 3.175, pinned=False)
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            tar.add(folder, "build")
        self.fake.objects["builds/tenth.tar.gz"] = packed.getvalue()
        self.settings(devices=["m1q-36"], engines=[{"label": "tenth", "archive": "gs://made-up-builds/builds/tenth.tar.gz",
                                                  "sha256": hashlib.sha256(packed.getvalue()).hexdigest()}])
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4") + " turns=cpu"])
        self.week()
        self.assertRegex(self.told(), r"Not decided yet: 90 % lower in one session \(4 of 4 pairs the same way\); .* LiteRT-LM \(own build tenth\) ")
        self.fake.ahead += 7 * DAY
        self.week()
        self.assertRegex(self.told(), r"Slower: LiteRT-LM \(own build tenth\) is 90 % slower in ")

    def test_a_nightly_build_that_loses_what_it_had_won_is_told(self):
        """Above the release in both weeks. The label is the same in both, the archive behind it is another one."""
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4") + " turns=cpu"])
        for name, prompt in (("own-one", 520.25), ("own-two", 410.25)):
            packed = io.BytesIO()
            with tarfile.open(fileobj=packed, mode="w:gz") as tar:
                tar.add(self.fake.litert(name, prompt, 31.75, pinned=False), "build")
            self.fake.objects["builds/nightly.tar.gz"], news = packed.getvalue(), set(self.folder.glob("*/log/*-news-*.txt"))
            self.settings(devices=["m1q-36"], engines=[{"label": "nightly", "archive": "gs://made-up-builds/builds/nightly.tar.gz",
                                                      "sha256": hashlib.sha256(packed.getvalue()).hexdigest()}])
            self.week()
            told = self.told()
            self.assertEqual("Lower than in the run before: " in told, name == "own-two", told)
            self.fake.ahead += 7 * DAY
        self.assertRegex(told, r"prompt speed with Tiny on the Galaxy S26 \(cloud\), CPU: 520 with \w{8} \(\d+ \w+\), 410 tokens per second with \w{8} \(\d+ \w+\), 21 % lower; "
                               r"the release beside it, v0\.21\.0, read 401 both times")
        self.assertRegex(told, r"The own build nightly is another archive than on \d+ \w+ 20\d\d \(\w{8}, before \w{8}\)\.")
        self.assertNotEqual(set(self.folder.glob("*/log/*-news-*.txt")), news)

    def test_a_model_file_that_changed_on_the_hub_is_told(self):
        """The list took what the Hub has under the same name now, and no run has both files."""
        self.write_list([LITERT.format(CPU, "tiny").replace("runs=1", "runs=4") + " turns=cpu"])
        self.settings(devices=["m1q-36"])
        self.week()
        files, speeds, news = json.loads((self.folder / "my.files.json").read_text()), self.fake.out / "v0.21.0.litert", set(self.folder.glob("*/log/*-news-*.txt"))
        files["org/Tiny"]["tiny.litertlm"] = self.fake.model("org/Tiny", "tiny.litertlm", b"weights of today")
        self.put("my.files.json", json.dumps(files))
        speeds.write_text(speeds.read_text().replace("401.25", "240.25"))
        self.fake.ahead += 7 * DAY
        self.week()
        self.assertRegex(self.told(), r"The model file changed: LiteRT-LM prompt speed with Tiny on the Galaxy S26 \(cloud\), CPU: 401 with file \w{8} \(\d+ \w+\), "
                                      r"240 tokens per second with file \w{8} \(\d+ \w+\), 40 % lower; the two files were not measured side by side\.")
        self.assertNotEqual(set(self.folder.glob("*/log/*-news-*.txt")), news)

    def test_a_first_run_between_two_weeks_hides_no_lost_number(self):
        self.week()
        (self.folder / "matrices").mkdir()
        self.write_list([LITERT.format(CPU, "tiny") + " turns=first"], "matrices/ddp-first-v1")
        self.fake.ahead += 2 * DAY
        self.week("--first")
        (self.fake.out / "v0.21.0.litert").write_text("cannot load the model\n")
        self.fake.ahead += 5 * DAY
        self.week(code=1)
        self.assertEqual(len([line for line in self.lines("told.txt") if re.match(r"m1q-36 gave no number for what had one before: litert-lm ", line)]), 1)

    def test_an_own_build_that_gives_no_number_is_told(self):
        """In the first week it stands in the settings, and not in every week after it. So is a pinned row that never gives one."""
        folder = self.fake.litert("own-broken", 451.25, 35.75, pinned=False)
        for build in ("own-broken", "v0.21.0"):
            (self.fake.out / f"{build}.litert").write_text("cannot load the model\n")
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            tar.add(folder, "build")
        self.fake.objects["builds/broken.tar.gz"] = packed.getvalue()
        self.settings(devices=["m1q-36"], engines=[{"label": "broken", "archive": "gs://made-up-builds/builds/broken.tar.gz",
                                                  "sha256": hashlib.sha256(packed.getvalue()).hexdigest()}])
        for _ in range(2):
            self.week(code=1)
            self.assertEqual(self.session("m1q-36")["rows_with_records"], 2)
            told = [line for line in self.lines("told.txt") if "gave no number" in line]
            self.assertEqual(len(told), 1)
            self.fake.ahead += 7 * DAY
        self.assertRegex(told[0], r"^m1q-36 gave no number for what is new in the list: litert-lm org/Tiny .* backend=cpu \(.*\); "
                                  r"litert-lm own-broken-\w{8} org/Tiny .* backend=cpu \(.*\); litert-lm own-broken-\w{8} org/Tiny .* backend=gpu \(.*\)\.$")

    def test_an_own_build_beside_a_release_without_a_number(self):
        """Its speed says nothing alone. The text says that, in the first run too, and names the build as the settings do."""
        folder, packed = self.fake.litert("own-tenth", 401.25, 31.75, pinned=False), io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            tar.add(folder, "build")
        self.fake.objects["builds/tenth.tar.gz"] = packed.getvalue()
        self.settings(devices=["m1q-36"], engines=[{"label": "tenth", "archive": "gs://made-up-builds/builds/tenth.tar.gz",
                                                  "sha256": hashlib.sha256(packed.getvalue()).hexdigest()}])
        self.write_list([counted(LITERT.format(CPU, "tiny")) + " turns=cpu", counted(LLAMA.format("", "tiny")) + " turns=cpu"])
        (self.fake.out / "v0.21.0.litert").write_text("no speed in here\n")
        self.week(code=1)
        self.assertEqual(self.lines("told.txt")[0], "m1q-36 gave no number for what is new in the list: litert-lm org/Tiny native-benchmark-1024x256 backend=cpu "
                                                    "(it ran and printed no speed, so nothing stands beside your build tenth).")

    def test_a_wrong_archive_costs_its_own_rows(self):
        folder = self.fake.litert("own", 451.25, 35.75, pinned=False)
        (folder / "litert_lm_advanced_main").unlink()
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            tar.add(folder, "build")
        engines = []
        for label, data in (("half", packed.getvalue()), ("text", b"no archive"), ("old", b"x"), ("gone", None)):
            if data:
                self.fake.objects[f"builds/{label}.tar.gz"] = data
            engines.append({"label": label, "archive": f"gs://made-up-builds/builds/{label}.tar.gz",
                            "sha256": "0" * 64 if label == "old" else hashlib.sha256(data or b"").hexdigest()})
        self.settings(devices=["m1q-36"], engines=engines)
        words = {"half": "no litert_lm_advanced_main", "text": "(not a gzip file|could not be opened)", "old": "not the one with the listed sha256", "gone": "not in its bucket"}
        code, text = self.fake.week(self.folder / "cloud-week.json", "--dry-run")
        self.assertEqual(code, 1, text)
        for told in (text, self.week(code=1), "\n".join(self.lines("told.txt"))):
            for label, why in words.items():
                self.assertRegex(told, rf"the build {label} of the settings could not be used \(.*{why}")
            self.assertNotIn(str(self.folder), told, "a path of this computer")
        self.assertEqual((self.session("m1q-36")["rows_with_records"], len(self.fake.paid)), (3, 2))


class DryPlans:
    """Run the real planner with stand-ins for the engine files and release index."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        self.fake = fake_cloud.Fake(self.folder / "fake", serve=False)
        self.fake.executorch(ET, 1250, 4080)
        for suffix in ("", "-pregpu"):
            self.fake.litert("v0.22.0" + suffix, 500, 35, pinned=False)
        for suffix in ("", "-snapdragon"):
            self.fake.llama("b14000" + suffix, 800, 90)
        # Android's older selftest selects one pass. This estimate must include both.
        os.environ.update(BENCH_TWO_PASS="1", BENCH_ANDROID_BIN_DIR=str(self.fake.bin))
        pins = self.folder / "pins.json"
        pins.write_text(json.dumps(self.fake.pins))
        os.environ["BENCH_TEST_PINS"] = str(pins)
        load = week.run_cell.load_pins
        for patch in (mock.patch.object(week.run_cell, "TWO_PASS", True),
                      mock.patch.object(week.run_cell, "load_pins", lambda serial=None: load("FAKESELF")),
                      mock.patch.object(release, "INDEX", self.fake.index)):
            patch.start()
            self.addCleanup(patch.stop)

    def fixed_lists(self):
        # list_of looks beside the settings first. Make that folder the checkout for release.ours too.
        shutil.copytree(Path(settings.ROOT, "scripts/testdata/cloud-week"), self.folder / "matrices")
        # A stopped model leaves models/extra-catalog.json, and no iPhone plan could take it then.
        for patch in (mock.patch.object(release, "ROOT", str(self.folder)),
                      mock.patch.object(iphone.model_list, "CATALOG", self.folder / "matrices/extra-catalog.json")):
            patch.start()
            self.addCleanup(patch.stop)

    def plan(self, kind, **given):
        tags = ["v0.21.0", "v0.22.0"] if kind in ("litert-lm", "both") else ["v0.21.0"]
        WeekTest.index(self, tags, "b14000" if kind in ("llama.cpp", "both") else None)
        path = Path(self.fake.index)
        index = json.loads(path.read_text())
        index["latest"]["ios-arm64"] = dict.fromkeys(tags, {})
        path.write_text(json.dumps(index))
        config = self.folder / settings.FILE
        config.write_text(json.dumps({"dollars_per_minute": settings.PRICE, **given}))
        # The first call prices the requested jobs. Later calls also price warm phones and ExecuTorch.
        with mock.patch.object(week, "within_the_limit", wraps=week.within_the_limit) as price, contextlib.redirect_stdout(io.StringIO()) as out:
            code = week.main(["--settings", str(config), "--dry-run"])
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        run, paid = price.call_args_list[0].args
        return text, run.cloud, week.in_order(paid)


class DefaultWeek(DryPlans, unittest.TestCase):
    def test_bad_cloud_values_name_their_source(self):
        self.fixed_lists()
        path = self.folder / settings.FILE
        for key, bad in (("project", "bad id"), ("bucket", "https://bucket")):
            name = settings.FROM_ENV[key]
            for dry in (False, True):
                with self.assertRaisesRegex(SystemExit, f"^{name}: "):
                    settings.load(path, dry_run=dry, env={name: bad})
            path.write_text(json.dumps({"project": "my-project", "bucket": "my-bucket"}))
            with self.assertRaisesRegex(SystemExit, f"^{name}: "):
                settings.load(path, env={name: bad})
            path.write_text(json.dumps({"project": "my-project", key: bad}))
            with self.assertRaisesRegex(SystemExit, f"^{path}: {key}: "):
                settings.load(path, env={name: ""})
            path.unlink()


    def test_the_readme_says_where_to_run_the_cloud_commands(self):
        instructions = Path(settings.ROOT, "README.md").read_text().split("## Compare on cloud phones")[1]
        self.assertIn("top of your clone", instructions.split("export BENCH_CLOUD_PROJECT")[0])

    def test_a_missing_bucket_names_only_the_bucket_and_only_here(self):
        self.fixed_lists()
        config = self.folder / settings.FILE
        config.write_text(json.dumps({"project": "my-project", "bucket": "gs://my-bukket/private"}))
        with mock.patch.object(run_ddp, "access_token", return_value="unused"), mock.patch("store.http", return_value=(404, {}, b"")):
            for ci in (False, True):
                os.environ.pop("CI", None)
                if ci:
                    os.environ["CI"] = "true"
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(week.main(["--settings", str(config)]), 2)
                text = out.getvalue()
                self.assertNotRegex(text, r"my-project|private")
                self.assertEqual(text.count("my-bukket"), 0 if ci else 2, text)
                self.assertEqual(text.count("<bucket>"), 2 if ci else 0, text)

    def test_the_dry_run_names_the_runtimes_of_each_job(self):
        self.fixed_lists()
        text, _, jobs = self.plan("normal", executorch=True)
        for job in jobs:
            line = next(line for line in text.splitlines() if line.startswith("  " + job["name"] + " "))
            self.assertEqual(int(line.split()[1]), len(job["rows"]))
            for runtime, label in (("litert-lm", "LiteRT-LM"), ("llama.cpp", "llama.cpp"), ("mlx-swift", "MLX"), ("executorch", "ExecuTorch")):
                self.assertEqual(label in line, any(r.split()[1] == runtime for r in job["rows"]), line)

    def test_the_default_dry_run_stays_under_the_readme_estimate(self):
        text, _, _ = self.plan("normal")
        dollars = re.search(r"(?m)^about \d+ minutes, ([\d.]+) dollars", text)[1]
        self.assertIn("about 33 dollars", Path(settings.ROOT, "README.md").read_text())
        self.assertIn("by the estimate all jobs are within the limit", text)
        self.assertLess(float(dollars), 33)

    def check_default_models(self, kind, text, jobs):
        # Read the request independently of the jobs that survived the spending limit.
        choice = release.week_list({**settings.DEFAULTS, "default_week": True}, "week", [] if kind == "normal" else [kind])
        first_android = next(d for d in settings.PHONES if settings.kind_of(d) == "android")
        whole = {}
        for device in settings.PHONES:
            phone = settings.kind_of(device)
            path = Path(settings.ROOT, settings.LISTS[phone])
            rows = release.taken_first(path, android.rows_of(path)) if phone == "android" else [
                line for line in path.read_text().splitlines() if line.startswith("ios ")]
            count = settings.models_of(choice, device)
            models = list(dict.fromkeys(release.label_of(row) for row in rows if not release.is_second(row)))[:count]
            self.assertCountEqual([release.label_of(job["rows"][0]) for job in jobs
                                   if job["name"].startswith(device + "-") and not job.get("second")], models, device)
            whole[phone] = max(whole.get(phone, 0), count + len(choice["skipped_models"].get(device, [])))
            if device == first_android:
                second = {release.options(row)["turns"] for row in rows if release.is_second(row)} - set(settings.ASIDE[kind])
                self.assertEqual([job["name"] for job in jobs if job.get("second")],
                                 [cloud.slug(f"{device}-{model}{release.OWN}") for model in models if model + release.OWN in second])

        notes = [line for line in text.splitlines() if line.startswith("Outside the default week")]
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("dollars_per_week", notes[0])
        for (phone, _), (model, _) in settings.NOT_MEASURED.items():
            self.assertIn(phone, notes[0])
            self.assertIn(model, notes[0])
        for phone, count in whole.items():
            self.assertIn(f'"{phone}": {count}', notes[0])

    def test_default_weeks_fit_and_cost_what_the_guide_says(self):
        guide = Path(settings.ROOT, "docs/cloud-week.md").read_text().split("## What it costs")[1].split("\n## ")[0]
        table = {name: (minutes, dollars) for name, minutes, dollars in re.findall(r"^\| (.+?) \| (\d+) \| (\d+\.\d\d) \|$", guide, re.M)}
        printed = {}
        for kind, name in (("normal", "A week on a Galaxy S26, an iPhone 16 Pro and a Pixel 9"),
                           ("litert-lm", "The three phones, with a new LiteRT-LM release beside the old one"),
                           ("llama.cpp", "The three phones, with a new llama.cpp release beside the old one")):
            text, money, jobs = self.plan(kind)
            printed[name] = re.search(r"(?m)^about (\d+) minutes, ([\d.]+) dollars", text).groups()
            with self.subTest(week=kind):
                self.assertEqual(money.limit, 36 if kind == "normal" else 55)
                self.assertIn("by the estimate all jobs are within the limit", text)
                self.assertNotRegex(text, r"(?m)^over the limit")
                self.assertNotIn("less than was asked", text)
                self.check_default_models(kind, text, jobs)
                self.assertEqual({row.split()[1] for job in jobs for row in job["rows"] if "beside=" in row},
                                 set() if kind == "normal" else {kind})
            with self.subTest(margin=kind):
                for job in jobs:
                    self.assertTrue(money.fits(job), job["name"])
                    self.assertGreaterEqual(money.limit - money.paid - money.most(job), 1 - 1e-9, job["name"])
                    money.paid += job["minutes"] * money.price
            if kind == "normal":
                extra = re.search(r"(?m)^with ExecuTorch too .*about (\d+) minutes, ([\d.]+) dollars", text)
                listed = android.rows_of(Path(settings.ROOT, settings.LISTS["android"]), True)
                self.assertEqual(bool(extra), any(row.startswith("android executorch ") for row in listed), "its price is told when the list has its rows")
            if kind != "llama.cpp":
                single = self.plan(kind, devices=["iphone16pro-18-3"])[0]
                printed["The iPhone alone" + (", with it" if kind == "litert-lm" else "")] = re.search(
                    r"(?m)^about (\d+) minutes, ([\d.]+) dollars", single).groups()
        if extra:
            printed['The three phones, with ExecuTorch too (`"executorch": true`)'] = extra.groups()
        if table != printed:
            self.fail("Expected rows in docs/cloud-week.md\n" + "\n".join(
                f"| {name} | {minutes} | {dollars} |" for name, (minutes, dollars) in printed.items()))


class ImportWeeks(unittest.TestCase):
    """The bucket's real list and read calls against the stand-in, without a server."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.top = Path(fixtures.checkout(tmp.name))
        self.raw = self.top / "results/raw"
        self.fake = fake_cloud.Fake(self.root / "fake", serve=False)
        self.config = self.root / "phones.json"
        self.config.write_text(json.dumps(dict(project="made-up-project", bucket="made-up-bucket/mine", name="daily")))
        self.prefix = "mine/edge-llm-bench/daily/raw/"

    def get(self, method, url, **kw):
        self.assertEqual(method, "GET")
        parts = fake_cloud.urlsplit(url)
        query = {k: v[0] for k, v in fake_cloud.parse_qs(parts.query).items()}
        status, body = self.fake.storage(method, parts.path, query, None, {})
        return status, {}, body if isinstance(body, bytes) else json.dumps(body).encode()

    def take(self, *flags, code=0):
        said = io.StringIO()
        with mock.patch.object(cloud_week_import, "ROOT", str(self.top)), mock.patch.object(store, "http", self.get), \
                contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            result = cloud_week_import.main(["--new", str(self.config), *flags])
        text = said.getvalue()
        self.assertNotRegex(text, "made-up-(project|bucket)")
        self.assertEqual(result, code, text)
        return text.splitlines()

    def put(self, name, data):
        self.fake.objects[self.prefix + name + ".tar.gz"] = data

    def test_one_week_here_then_nothing_new(self):
        self.assertEqual(self.take(), ["cloud-week import: nothing new"])
        self.put(fixtures.ULTRA, fixtures.packed(fixtures.make(self.root, fixtures.ULTRA)))
        self.assertIn("would be taken", self.take("--check")[0])
        self.assertFalse((self.raw / fixtures.ULTRA).exists())
        self.assertEqual(self.take(), [f"cloud-week import: {fixtures.ULTRA}: taken"])
        self.assertIn(fixtures.ULTRA, fixtures.git(self.top, "ls-tree", "-d", "--name-only", "HEAD", "results/raw/"))
        self.fake.fetched.clear()
        self.put(fixtures.SECOND, fixtures.packed(fixtures.make(self.root, fixtures.SECOND)))
        self.assertEqual(self.take("--no-post"), [f"cloud-week import: {fixtures.ULTRA}: was here",
                                                 f"cloud-week import: {fixtures.SECOND}: taken (--no-post)"])
        self.assertEqual(self.take("--no-post"), ["cloud-week import: nothing new"])
        self.assertEqual(self.fake.fetched, [self.prefix + fixtures.SECOND + ".tar.gz"])

    def test_the_bucket_reports_the_records_left_out(self):
        folder = fixtures.make(self.root, fixtures.ULTRA)
        fixtures.record(lambda r: r["model"].update(sha256=None))(folder)
        self.put(fixtures.ULTRA, fixtures.packed(folder))
        self.assertIn("1 record excluded", self.take("--check")[0])
        self.assertIn("1 record excluded", self.take("--no-post")[0])

    def test_an_older_archive_needs_the_outputs_and_scrubs_them(self):
        folder = Path(fixtures.make(self.root, fixtures.ULTRA))
        def old(info):
            return None if info.isdir() and info.name.startswith(fixtures.ULTRA + "/ddp/") else info
        self.put(fixtures.ULTRA, fixtures.packed(str(folder), select=old))
        self.assertIn("session outputs are no longer in the bucket", self.take("--no-post", code=1)[0])
        self.assertFalse((self.raw / fixtures.ULTRA).exists())
        for path in (folder / "ddp").rglob("turns.txt"):
            base = "mine/automation/sessions/" + str(path.parent.relative_to(folder / "ddp"))
            self.fake.objects[base + "/turns.txt"] = path.read_bytes()
            self.fake.objects[base + "/provenance.txt"] = b"ro.serialno: TESTPHONE0001\n"
            self.fake.objects[base + "/run1_logcat.txt"] = b"phone TESTPHONE0001 on 192.168.10.21\n"
            self.fake.objects[base + "/system.log"] = b"TESTPHONE0001"
            log = base.partition("/execution-")[0] + "/execution-1/logcat.txt"
            self.fake.objects[log] = b"x" * (1 << 20)
        self.fake.objects[base + "/../../../../outside"] = b"bad"
        self.assertIn("not taken", self.take("--check", code=1)[0])
        del self.fake.objects[base + "/../../../../outside"]
        # The logs of the whole phone stay in the bucket and do not count toward the limit.
        with mock.patch.object(cloud_week_import.archives, "MAX_BYTES", 1 << 20):
            with mock.patch.object(cloud_week_import.archives, "LEFT_OUT", re.compile("no such name")):
                self.assertIn("not taken: session outputs: too many", self.take("--check", code=1)[0])
            self.assertEqual(self.take("--no-post"), [f"cloud-week import: {fixtures.ULTRA}: taken (--no-post)"])
        taken = self.raw / fixtures.ULTRA
        self.assertFalse((taken / "ddp-raw").exists())
        self.assertEqual(json.loads((taken / "ddp/scrub.json").read_text())["total"]["files"], 0)
        self.assertIn("ro.serialnoSha256", next(taken.rglob("provenance.txt")).read_text())
        self.assertFalse(any(name.endswith(("/system.log", "logcat.txt")) for name in self.fake.fetched))

    def test_an_unpublished_phone_with_and_without_another_repository(self):
        name = fixtures.ULTRA.replace("pa3q-35", "tokay-35")
        folder = Path(fixtures.make(self.root, fixtures.ULTRA)).rename(self.root / "raw" / name)
        for path in folder.rglob("*.json"):
            path.write_text(path.read_text().replace("pa3q-35", "tokay-35").replace("Galaxy S25 Ultra", "Pixel 9"))
        self.put(name, fixtures.packed(str(folder)))
        head = fixtures.git(self.top, "rev-parse", "HEAD")
        self.assertEqual(self.take("--no-post"), [f"cloud-week import: {name}: not taken: unpublished device, no other repository set"])
        self.assertFalse((self.raw / name).exists())
        peer = self.root / "peer"
        fixtures.git(self.root, "init", "-q", "-b", "main", str(peer))
        fixtures.git(peer, "config", "user.name", "test")
        fixtures.git(peer, "config", "user.email", "test@example.com")
        other = cloud_week_import.other_repository
        fixtures.dump(self.top / other.LOCAL, {"other_repository": {"path": str(peer), "devices": ["pixel8a"]}})
        other._routes.pop(str(self.top), None)
        self.assertEqual(self.take(), [f"cloud-week import: {name}: taken"])
        self.assertTrue((peer / "results/raw" / name / "SESSION.json").is_file())
        self.assertIn(name, fixtures.git(peer, "show", "HEAD:results/summary/device-runs.csv"))
        self.assertEqual(fixtures.git(self.top, "rev-parse", "HEAD"), head)
        self.assertFalse(fixtures.git(self.top, "status", "--porcelain", "--", "results/raw"))
        self.assertEqual(self.take(), ["cloud-week import: nothing new"])

    def test_a_refusal_between_two_good_weeks(self):
        for name in (fixtures.SECOND, fixtures.ULTRA):
            self.put(name, fixtures.packed(fixtures.make(self.root, name)))
        self.put("2026-12-21-cloud-week-made-up-bucket-android", b"broken")
        lines = self.take("--no-post", code=1)
        self.assertEqual(len(lines), 3)
        self.assertIn(fixtures.ULTRA + ": taken", lines[0])
        self.assertIn("not taken: cannot unpack", lines[1])
        self.assertIn(fixtures.SECOND + ": taken", lines[2])
        for name in (fixtures.SECOND, fixtures.ULTRA):
            self.assertTrue((self.raw / name / "SESSION.json").is_file())
        with mock.patch.object(self, "get", side_effect=store.StoreError(NAMES)):
            self.assertIn("cannot list", self.take(code=2)[0])


class PhoneArchives(unittest.TestCase):
    def test_session_outputs_travel_with_the_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = SimpleNamespace(store=Folder(Path(tmp, "bucket")), made=[], unmade={})
            for system in ("android", "ios"):
                folder = Path(tmp, f"2026-12-01-cloud-week-phone-{system}")
                base = "ddp/session/job/execution-000/"
                keep = ["SESSION.json", "ddp/session-1.json", base + ("ddp-out/run1_logcat.txt" if system == "android" else "artifacts/run.json")]
                logs = ["logcat.txt", "system.log", "crash.ips", "crash.ips.gz", ".DS_Store", "._file"]
                for rel in keep + [base + log for log in logs] + ["ddp-raw/run1_logcat.txt"]:
                    path = folder / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(rel)
                week.Week.into_bucket(run, [str(folder)])
                with tarfile.open(fileobj=io.BytesIO(run.store.read(f"raw/{folder.name}.tar.gz"))) as tar:
                    found = {m.name.partition("/")[2]: tar.extractfile(m).read().decode() for m in tar if m.isfile()}
                self.assertEqual(found, {rel: rel for rel in keep})
                self.assertEqual({rel for rel in found if not rel.endswith("_logcat.txt")}, set(cloud_week_import.files_of(str(folder))[0]))


class ExtraComparison(unittest.TestCase):
    def test_only_the_last_solo_row_of_this_device_is_retried(self):
        row = LITERT.format(CPU, "tiny")
        with tempfile.TemporaryDirectory() as root:
            for n in (1, 2):
                folder = Path(root) / "raw" / f"day{n}-cloud-week-m1q-36-android"
                folder.mkdir(parents=True)
                (folder / "SESSION.json").write_text(json.dumps({"started": str(n), "device": "m1q-36"}))
                def item(sitting):
                    return {"row": row, "before": {"engine": "v0.21.0"}, "now": {"sitting": sitting}, "tell": False}
                found = {"back_alone": [item("another-phone"), *([item(folder.name)] if n == 1 else [])]}
                (folder / "changes.json").write_text(json.dumps(found))
                self.assertEqual(week.alone_again(root, "week", "m1q-36"), {release.same_row(row)[0]: "v0.21.0"} if n == 1 else {})


    def newer_pins(self):
        """The builds this repository pins, with LiteRT-LM v99.0.0 and llama.cpp b99999 beside them: other files, the same kinds of builds."""
        pins = json.loads((Path(settings.ROOT) / "android" / "engine-pins.json").read_text())
        pins["android_pins"].update({"litert-lm": "v0.21.0", "llama.cpp": "b13368"})
        for runtime, was, now in (("litert-lm", "v0.21.0", "v99.0.0"), ("llama.cpp", "b13368", "b99999")):
            for label in [one for one in pins[runtime] if one in (was, f"{was}-pregpu", f"{was}-snapdragon")]:
                newer = label.replace(was, now)
                entry = re.sub(r'"[0-9a-f]{64}"', f'"{len(label):064x}"', json.dumps(pins[runtime][label]).replace(was, now))
                pins[runtime][newer] = {**json.loads(entry), "engine_version": newer.removesuffix("-pregpu")}
        return pins

    def test_the_row_of_an_older_version_that_runs_once_more(self):
        """Behind the newer one that runs alone, on the build of the same kind. Without it the list is that of any other week."""
        rows = [LITERT.format(CPU, "tiny"), LITERT.format(GPU, "tiny"), LLAMA.format("backend=gpu engine-build=b13368-snapdragon", "tiny")]
        same = [release.same_row(row)[0] for row in rows]
        both = {(same[0], "v99.0.0"), (same[1], "v99.0.0"), (same[2], "b99999-snapdragon")}
        again = {same[0]: "v0.21.0", same[1]: "v0.21.0", same[2]: "b13368-snapdragon"}

        def twins(versions={"litert-lm": "v99.0.0", "llama.cpp": "b99999"}, measured=both, **more):
            return release.with_twins(rows, versions, [], self.newer_pins(), self.fail, measured, **more)[0]
        got = twins(again=again)
        self.assertEqual([(w["engine-build"], w.get("beside"), w["runs"]) for w in map(release.options, got)], [
            ("v99.0.0", None, "2"), ("v0.21.0", "v0.21.0", "2"), ("v99.0.0-pregpu", None, "1"), ("v0.21.0-pregpu", "v0.21.0", "1"),
            ("b99999-snapdragon", None, "1"), ("b13368-snapdragon", "b13368-snapdragon", "1")])
        self.assertEqual((release.alone(got), release.again_in(got, again)), (twins(), again))
        for older in (again, {same[0]: "v0.20.0"}):
            self.assertEqual(twins(measured=(), again=older), twins(measured=()), "two run anyway, and no third one beside them")
        self.assertEqual(twins(versions={}, again=again), rows, "the row runs the older one itself")

    def test_an_older_version_that_cannot_be_had_does_not_end_the_week(self):
        row, pins = LITERT.format(CPU, "tiny"), json.dumps(self.newer_pins())
        what, why = release.same_row(row)[0], "litert-lm v0.21.0: no published archive of this build"
        for gone, builds, less, said in (((), ["v99.0.0", "v0.21.0"], [], ["v0.21.0 runs once more beside the newer release in 1 row, so that one run has both"]),
                                         (("v0.21.0",), ["v99.0.0"], [[False, "LiteRT-LM v0.21.0 was to run once more beside the newer release, but its build "
                                                                              f"could not be fetched ({why})."]], [])):
            def fetch(bin_dir, runtime, label, index, log, gone=gone):
                if label in gone:
                    raise SystemExit(why)
            log = []
            ctx = SimpleNamespace(own_list=False, device="m1q-36", index={}, settings={"new_releases": True, "engines": []}, less=[], log=log.append,
                                  measured={(what, "v99.0.0")}, alone_versions={}, again={what: "v0.21.0"})
            with mock.patch.multiple(release, newer=lambda *_: {"litert-lm": "v99.0.0"}, half_there=lambda *_: "", fetch=fetch), \
                    mock.patch.object(release.run_cell, "load_pins", lambda *_: json.loads(pins)):
                rows, *_ = release.prepare([row], ctx, "/nowhere")
            self.assertEqual(([release.options(one)["engine-build"] for one in rows], ctx.less, log), (builds, less, said))


class EarlierRun(unittest.TestCase):
    def test_a_look_at_a_job_of_an_earlier_run_ends_within_the_lease(self):
        """Nobody renews the lease while the platform is asked what the job of a run that stopped has cost."""
        tmp, slept = tempfile.TemporaryDirectory(prefix="earlier-"), []
        self.addCleanup(tmp.cleanup)
        store = Folder(tmp.name)
        cloud.write_doc(store, "state/first/jobs/a-1.sent.json", {"session": "elb-first-a-1", "most_dollars": 1.0})
        with mock.patch.object(run_ddp, "RETRY_S", RETRY_S), mock.patch.object(run_ddp, "LOOK_S", LOOK_S), mock.patch.object(run_ddp, "access_token", return_value="t"), \
                mock.patch.object(run_ddp.urllib.request, "urlopen", side_effect=OSError("away")), mock.patch.object(run_ddp.time, "sleep", side_effect=slept.append), \
                mock.patch("sys.stderr", io.StringIO()), self.assertRaises(OSError):
            cloud.Cloud({"dollars_per_minute": 0.1, "dollars_per_week": 5.0, "project": "p"}, store, "second", {"nonce": "n"}, None, ["first"], print)
        self.assertGreater(len(slept), 3)
        self.assertLess(sum(slept), cloud.LEASE_S - cloud.RENEW_S)


class WhyNotTest(unittest.TestCase):
    """android.why_not on the records of one row alone, without a cloud."""

    def test_the_log_counts_rows_the_plan_left_out_apart(self):
        self.assertEqual(session.row_counts(14, 19, 0, 5), "14 of 19 rows have a number, the plan left out 5 rows")
        self.assertEqual(session.row_counts(17, 27, 9, 1), "17 of 27 rows have a number, 9 sent rows gave no number, the plan left out 1 row")
        self.assertEqual(session.row_counts(2, 2, 0, 0), "2 of 2 rows have a number")

    def why(self, *launches, exit_code=None):
        """launches = one tuple each: the reply speed of its passes, None for a pass that did not come. A tuple of one is a launch
        that does its task once and names no pass."""
        with tempfile.TemporaryDirectory(prefix="why-not-") as folder:
            records = []
            for n, passes in enumerate(launches, 1):
                for i, speed in enumerate(passes, 1):
                    records.append((f"cell_2026-12-24T01-02-0{n}_run{n}_iter{i}.json", {
                        "runtime": "litert-lm-cpu", "engineVersion": "v0.21.0", "model": {"id": "org/Tiny"}, "task": "short-chat-128",
                        "timestamp": f"2026-12-24T01:02:0{n}Z", "device": {"systemName": "Android"}, "provenance": {},
                        "metrics": {"decodeTokensPerSecond": speed} if speed else {},
                        "conditions": {"ddp": {"sessionId": "s1"}, "iterationIndex": i,
                                       **({"countedPass": 2} if len(passes) > 1 else {})}}))
            if exit_code is not None:
                (Path(folder) / "s1/x/ddp-out/a").mkdir(parents=True)
                (Path(folder) / "s1/x/ddp-out/a/run1.exit").write_text(f"{exit_code}\n")
            cell = {"stem": "cell", "cell": {"opts": {}}}
            return android.why_not(cell, {"session": {"jobs": [{"cells": [cell]}]}},
                                   {"session": "s1", "state": "complete", "reason": ""}, records, folder)

    def test_the_table_counts_the_same_pass_as_the_session(self):
        record = {"runtime": "litert-lm-cpu", "model": {"id": "org/Tiny"}, "task": "short-chat-128",
                  "device": {"systemName": "Android"}, "conditions": {"ddp": {"sessionId": "s1"}, "iterationIndex": 1},
                  "metrics": {"decodeTokensPerSecond": 20.0}}
        def counts():
            row = session.build_summary.device_row("one/records/run.json", record, {}, campaign="one")
            return session.judge.has_number([session.build_summary.as_csv_row(row)])
        self.assertEqual(session.why_no_cell([("one/records/run.json", record)]), "")
        self.assertTrue(counts())
        record["conditions"].update(countedPass=2, iterationIndex=2)
        self.assertTrue(counts())

    def test_the_pass_that_counts(self):
        second = "only the first answer of a launch printed a speed, and the second one counts"
        self.assertEqual(self.why((20.0, None), (21.0, None)), second)
        self.assertEqual(self.why((20.0, None), (21.0, None), exit_code=3), "every run failed, exit code 3")
        self.assertEqual(self.why((20.0, None), (21.0, 19.0)), "", "one launch gave its second answer")
        self.assertEqual(self.why((None, 19.0)), "", "the pass that counts is there")

    def test_a_launch_of_one_pass(self):
        self.assertEqual(self.why((20.0,)), "")
        self.assertEqual(self.why((None,)), "it ran and printed no speed")
        self.assertEqual(self.why((None, None)), "it ran and printed no speed")


class FolderTest(unittest.TestCase):
    def test_a_leftover_part_cannot_change_a_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Folder(tmp)
            name = "state/run.json"
            path = Path(tmp, name)
            self.assertTrue(folder.create(name, b'{"run": 1}'))
            part = path.with_name(f"{path.name}.{os.getpid()}.part")
            os.link(path, part)
            folder.create(name, b'{"run": 2}')
            self.assertEqual(folder.read(name), b'{"run": 1}', "an old part changed the stored document")
            self.assertEqual(folder.list("state"), [(name, len(b'{"run": 1}'))])
            self.assertFalse(folder.create(name, b'{"run": 2}'))
            self.assertTrue(folder.create(name, b'{"run": 1}'))


class TellTest(unittest.TestCase):
    """The command of the setting tell alone, with a store in a folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="tell-")
        self.addCleanup(folder.cleanup)
        self.folder, self.store = Path(folder.name), Folder(f"{folder.name}/store")
        self.s = {"tell": "sh tell.sh", "folder": folder.name, "results": folder.name}
        (self.folder / "log").mkdir()
        (self.folder / "text").write_text("news\n")
        (self.folder / "told.txt").touch()
        self.command('cat "$1" >> told.txt')

    def command(self, line):
        (self.folder / "tell.sh").write_text(f"{line}\n")

    def tell(self):
        return week.tell(self.s, lambda line: None, self.store, "0002", "m1q-36", str(self.folder / "text"))

    def again(self, ahead=0):
        """The next start, so many seconds later -> (is all out, what the command got until now)"""
        with mock.patch.object(self.store, "now", lambda: time.time() + ahead):
            return week.tell_again(self.s, lambda line: None, self.store, ["0002"]), (self.folder / "told.txt").read_text()

    def test_a_text_of_a_run_long_ago_still_goes_out(self):
        """A start looks at the runs of two weeks; a text that never went out is found beside them."""
        self.command("exit 7")
        self.assertFalse(self.tell())
        self.command('cat "$1" >> told.txt')
        for _ in range(2):
            self.assertTrue(week.tell_again(self.s, lambda line: None, self.store, []))
        self.assertEqual((self.folder / "told.txt").read_text(), "news\n")

    def test_an_old_text_that_never_goes_out_does_not_fail_the_starts_that_follow(self):
        """It is tried at each start, and the newer ones before it go out; one older than it waits behind it."""
        for run, text in (("0001", "first"), ("0002", "refused"), ("0003", "third")):
            self.command("exit 7")
            path = self.folder / "news.txt"
            path.write_text(text + "\n")
            self.assertFalse(week.tell(self.s, lambda line: None, self.store, run, "run", str(path)))
        self.command('if grep -q refused "$1"; then exit 7; fi; cat "$1" >> told.txt')
        for _ in range(2):
            with mock.patch.object(week, "call", wraps=week.call) as called:
                self.assertTrue(week.tell_again(self.s, lambda line: None, self.store, []))
            self.assertLessEqual(called.call_count, 2)
        self.assertEqual((self.folder / "told.txt").read_text(), "third\n")

    def test_two_starts_at_a_time_send_it_once(self):
        self.command("exit 7")
        self.assertFalse(self.tell())
        self.command('cat "$1" >> told.txt')
        with mock.patch.object(self.store, "list", return_value=self.store.list("state/0002/tell/")):   # both have looked before
            self.assertEqual([self.again() for _ in range(2)], [(True, "news\n")] * 2)

    def test_a_start_that_dies_during_the_call(self):
        with mock.patch.object(week, "call", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.tell()
        self.assertEqual(self.again(week.CALL_S), (True, ""), "the command may still be at work")
        for _ in range(2):
            self.assertEqual(self.again(DAY), (True, "news\n"))

    def test_what_keeps_a_mac_busy_is_told_once_a_run(self):
        """Also when the command fails: at the next start the load may be over."""
        one = SimpleNamespace(s=self.s, log=lambda line: None, store=self.store, run="0002", claim={"epoch": 1798044000})
        for _ in range(2):
            week.Week.waits(one, "Other programs use 1.5 processor cores (mds_stores 1.5), since 01:00.", False)
        self.assertRegex((self.folder / "told.txt").read_text(), r"^The run of \d+ \w+: Other programs use 1\.5 processor cores \(mds_stores 1\.5\), since 01:00\.\n$")
        week.Week.waits(one, "It goes on.", True)
        self.assertEqual(len((self.folder / "told.txt").read_text().splitlines()), 2, "that it goes on after all is told too")
        self.command("exit 7")
        one.run = "0003"
        week.Week.waits(one, "Other programs use 1.5 processor cores (mds_stores 1.5), since 01:00.", False)
        self.command('cat "$1" >> told.txt')
        for runs in (["0003"], []):     # [] = it is an older run by now
            self.assertEqual((week.tell_again(self.s, one.log, self.store, runs), len((self.folder / "told.txt").read_text().splitlines())), (True, 2))
        self.assertNotIn("0003", week.unsent(self.store))


class StandInTest(unittest.TestCase):
    """./bench cloud-week --first --stand-in as a reader starts it: the real program and the real list, in a folder of the reader's."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="reader-")
        self.addCleanup(folder.cleanup)
        self.here, self.temp = Path(folder.name, "here"), Path(folder.name, "temp")
        self.here.mkdir()
        self.temp.mkdir()
        # a reader whose own project is set: none of it may take part
        self.env = {**os.environ, "TMPDIR": str(self.temp), "PYTHONUNBUFFERED": "1", "BENCH_CLOUD_PROJECT": "a-real-project",
                    "BENCH_CLOUD_BUCKET": "a-real-bucket"}

    def start(self):
        command = [sys.executable, os.path.join(settings.ROOT, "bench"), "cloud-week", "--first", "--stand-in"]
        return subprocess.Popen(command, cwd=self.here, env=self.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True)

    def test_the_last_line_names_only_files_that_were_made(self):
        import stand_in
        page, text = self.here / "page/index.html", self.here / "page/digest.txt"
        page.parent.mkdir()
        page.touch()
        line = stand_in.last_line(self.here, 1)
        self.assertIn(f"page: {page}", line)
        self.assertIn("not made: the short text", line)
        self.assertNotIn("text:", line)
        self.assertNotIn("digest.txt", line)
        text.touch()
        self.assertIn(f"text: {text}", stand_in.last_line(self.here, 0))

    def test_two_at_once_each_end_with_a_page_and_a_text_that_say_they_are_made_up(self):
        for process in [self.start() for _ in range(2)]:
            text = process.communicate(timeout=280)[0]
            self.assertEqual(process.returncode, 0, text)
            self.assertIn("run 0001: complete", text)
            self.assertNotIn("a-real-", text)
            last = text.splitlines()[-1]
            self.assertTrue(last.startswith("cloud-week: made-up numbers from the stand-in: "), text)
            page, short = (self.here / re.search(rf" {kind}: ([^;]+);", last)[1] for kind in ("page", "text"))
            self.assertRegex(page.read_text(), r"<body[^>]*><p [^>]*>MADE-UP NUMBERS FROM THE STAND-IN\.")
            self.assertTrue(short.read_text().startswith("Made-up numbers from the stand-in: "), short.read_text())
            self.assertNotIn("made-up-bucket", short.read_text(), "no address that leads nowhere")
            self.assertIn("body 8, output 8, embedding 8 bits", page.read_text())
            self.assertNotIn("whether anybody can download", page.read_text())
            self.assertNotIn("not known to have the same bits", page.read_text())
            results = short.parent.parent
            (folder,) = os.listdir(results / "raw")
            files = Path(settings.ROOT, settings.FIRST_LISTS["android"]).with_suffix(".files.json")
            expected = {(f["sha256"], f["bytes"]) for repo in json.loads(files.read_text()).values() for f in repo.values()}
            models = [json.loads(p.read_text())["model"] for p in (results / "raw" / folder / "app-path-android").glob("*.json")]
            self.assertEqual({(m["sha256"], m["bytes"]) for m in models}, expected)
            subprocess.run([sys.executable, os.path.join(settings.ROOT, "bench"), "digest", "--results", results, "--run", folder], check=True, capture_output=True)
            self.assertTrue(short.read_text().startswith("Made-up numbers from the stand-in: "), short.read_text())    # the words of the run's folder
        self.assertEqual(sorted(path.name for path in self.here.iterdir()), ["cloud-week-stand-in", "cloud-week-stand-in-2"])
        self.assertEqual(list(self.temp.iterdir()), [], "nothing is left beside the reader's folder")

    @unittest.skipIf(os.geteuid() == 0, "root may write everywhere")
    def test_in_a_folder_that_cannot_be_written_to_it_says_so_in_one_line(self):
        self.here.chmod(0o500)
        self.addCleanup(self.here.chmod, 0o700)
        process = self.start()
        text = process.communicate(timeout=60)[0]
        self.assertEqual((process.returncode, len(text.splitlines())), (1, 1), text)
        self.assertIn("cloud-week: no folder can be made here (Permission denied)", text)

    def test_every_temporary_folder_lies_in_its_own(self):
        """A part that a stop ends at once does not clean up after itself: what it made then goes with the folder of the stand-in."""
        hook, made = self.here.parent / "hook", self.here.parent / "made.txt"
        hook.mkdir()
        (hook / "sitecustomize.py").write_text(      # Python runs this first, in every process of the run
            "import os, tempfile\n"
            "make = tempfile.mkdtemp\n"
            "def mkdtemp(*args, **more):\n"
            "    path = make(*args, **more)\n"
            "    with open(os.environ['MADE'], 'a') as fh:\n"
            "        fh.write(path + '\\n')\n"
            "    return path\n"
            "tempfile.mkdtemp = mkdtemp\n")
        self.env.update(PYTHONPATH=str(hook), MADE=str(made))
        process = self.start()
        text = process.communicate(timeout=280)[0]
        self.assertEqual(process.returncode, 0, text)
        temp = os.path.realpath(self.temp) + os.sep
        inside = [os.path.realpath(p)[len(temp):] for p in made.read_text().splitlines() if os.path.realpath(p).startswith(temp)]
        own = [p for p in inside if os.sep not in p]        # of the folders right in TMPDIR, the stand-in's is the one
        self.assertEqual([p.startswith("cloud-week-stand-in-") for p in own], [True], inside)
        self.assertGreater(len(inside), 1, "the parts of the run make theirs below it")

    def test_stopped_by_hand_it_leaves_nothing(self):
        process = self.start()
        for line in process.stdout:
            if " run 0001" in line:
                break
        os.killpg(process.pid, signal.SIGINT)
        text = process.communicate(timeout=60)[0]
        self.assertEqual(process.returncode, 1, text)
        self.assertIn("stopped, and nothing of it is left", text)
        self.assertEqual((list(self.here.iterdir()), list(self.temp.iterdir())), ([], []), text)


class WeekUpgrade(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Folder(temp.name)
        self.path = Path(temp.name, settings.FILE)
        self.s = settings.load(self.path, dry_run=True, env={})

    def test_an_older_claim_keeps_its_counts_and_a_job_already_sent(self):
        now = self.store.now()
        claim = {"kind": "week", "started": session.iso(now), "epoch": now, "nonce": "earlier",
                 "devices": list(settings.PHONES), "lists": {}, "limit": 55, "releases": {"litert-lm": "v0.22.0"}}
        write_doc(self.store, "state/0001/claim.json", claim)
        # One phone already has a plan. Its fifth model went out with the old release alone.
        phone = "iphone16pro-18-3"
        name = phone + "-qwen3-1-7b"
        small = {"name": name, "minutes": 19.2, "most_minutes": 34}
        saved = {"parts": [{**small, "pinned_only": small, "minutes": 25.1}]}
        write_doc(self.store, f"state/0001/plan-{phone}.json", saved)
        write_doc(self.store, f"state/0001/jobs/{name}.1.sent.json", {"session": "original", "pinned_only": True, "most_dollars": 3.071})
        runs = week.known_runs(self.store, self.s)
        run, found = week.choose(self.store, self.s, runs, {})
        self.assertEqual(run, "0001")
        resumed = week.Week(self.s, self.fail, self.store, run, found, mock.Mock(), runs, {})
        self.assertEqual([settings.models_of(resumed.s, d) for d in settings.PHONES], [6, 5, 5])
        self.assertEqual(resumed.cloud.spent(), 3.071)
        plan = resumed.driver(phone).plan(week.Context(resumed, phone))
        self.assertEqual(plan, saved)
        looked = []

        def finish(item):
            looked.append(item.sent["session"])
            item.state = "over"

        with mock.patch.object(resumed.cloud, "_look", finish):
            resumed.cloud.run_all(plan["parts"])
        self.assertEqual(looked, ["original"])
        self.assertEqual(resumed.cloud.ran(plan["parts"][0]), small)
        # There was no saved Android plan yet. Only the first second job ran, on the pinned version.
        ctx = week.Context(resumed, "m1q-36")
        rows = [LITERT.format(CPU, "tiny") + f" turns={job}" for job in ("a", "qwen3.5-0.8b-own", "lfm3-1.7b-own")]
        pairs = [line for row in rows for line in (row, row + " beside=v0.22.0")]
        self.assertEqual(release.legacy_rows(pairs, ctx), [*pairs[:2], release.runs_more(rows[1], -1)])

    def test_a_choice_is_kept_even_if_it_equals_the_default(self):
        for key in ("models", "devices", "dollars_per_week", "engines"):
            self.path.write_text(json.dumps({key: settings.DEFAULTS[key]}))
            s = settings.load(self.path, dry_run=True, env={})
            self.assertEqual(release.week_list(s, "week", {}), {"models": s["models"]})
        for kind in ("first", "release"):
            self.assertNotIn("omitted", release.week_list(self.s, kind, {}))


class WeekVariants(DryPlans, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.fixed_lists()

    def test_the_default_weeks_by_name(self):
        for kind, seconds in (("normal", []), ("litert-lm", ["m1q-36-qwen3-5-0-8b-own", "m1q-36-lfm3-1-7b-own"]), ("llama.cpp", ["m1q-36-qwen3-5-0-8b-own"])):
            with self.subTest(week=kind):
                text, _, jobs = self.plan(kind)
                self.assertEqual([sum(job["name"].startswith(device + "-") and not job.get("second") for job in jobs)
                                  for device in settings.PHONES], [6, 4, 3 if kind == "litert-lm" else 4])
                self.assertEqual([job["name"] for job in jobs if job.get("second")], seconds)
                note, = [line for line in text.splitlines() if line.startswith("Outside the default week")]
                for words in ("Qwen3 1.7B", "iPhone 16 Pro", "Pixel 9", "dollars_per_week", '"android": 6', '"iphone": 5'):
                    self.assertIn(words, note)

    def test_only_a_cut_to_the_requested_week_gives_code_three(self):
        """Use the ordinary plans, billing the estimate or the estimate plus every wait on a warm phone."""
        dry, _, _ = self.plan("normal")
        s = settings.load(self.folder / settings.FILE, dry_run=True, env={})

        def finish(item):
            minutes = (week.warm(item.job) if hot else item.job)["minutes"]
            report = {"result": {"resultType": "PASSED"}, "billingReport": {"physicalDeviceDuration": minutes * 60}}
            run.cloud._finish(item, {"sessionReport": report}, "")

        def answer(ctx, planned):
            folder = ctx.folder(settings.kind_of(ctx.device))
            os.makedirs(folder)
            self.assertEqual(planned["list"]["omitted"], claim["omitted"])
            results = [ctx.cloud._result(ctx.cloud.items[job["name"]]) for job in planned["parts"]]
            numbers = {row: result["reason"] for result in results for row in result["rows"]}
            return session.finish(ctx, folder, planned, results, numbers, [], store.now())

        for hot in (False, True):
            store = Folder(self.folder / str(hot))
            s["results"] = str(self.folder / f"results-{hot}")
            log = week.Log(s)
            log.out = io.StringIO()
            index = release.index_for(s)
            with mock.patch.object(cloud, "may_start"):
                name, claim = week.choose(store, s, {}, index)
            run = week.Week(s, log, store, name, claim, mock.Mock(), {}, index, dry_run=True)
            with mock.patch.object(run.cloud, "_look", finish), mock.patch.object(run, "pages", return_value=False), \
                    mock.patch.object(run, "into_bucket"), mock.patch.object(run.driver("m1q-36"), "run", answer), \
                    mock.patch.object(run.driver("iphone16pro-18-3"), "run", answer):
                code, line = run.go()
            self.assertEqual(code, 3 if hot else 0, (line, log.out.getvalue()))
            self.assertIn(claim["omitted"], dry)
            self.assertEqual(log.out.getvalue().count(claim["omitted"]), 1)
            self.assertEqual("over the limit, not measured: m1q-36-qwen3-1-7b" in log.out.getvalue(), hot)

    def test_a_job_returns_without_starting_another_comparison(self):
        # The last two weeks have finished comparing this release. The Pixel's LFM3 job
        # was outside those weeks, so it has no earlier pair of its own.
        with mock.patch.object(week, "still_beside", return_value=[]):
            text, money, jobs = self.plan("litert-lm")
        self.assertIn("by the estimate all jobs are within the limit", text)
        self.assertEqual(money.limit, 36)
        pixel = next(job for job in jobs if job["name"] == "tokay-35-lfm3-1-7b")
        iphone = next(job for job in jobs if job["name"].startswith("iphone"))
        for row in iphone["launches"]:
            self.assertEqual(row["release"], "v0.22.0" if row["runtime"] == "litert-lm" else "v0.21.0")
        self.assertNotIn("pinned_only", pixel)
        self.assertTrue(all("engine-build=v0.22.0" in row for row in pixel["rows"] if row.split()[1] == "litert-lm"))

    def test_asking_for_the_whole_android_list(self):
        for limit in (39, 40):
            text, _, jobs = self.plan("normal", models={"android": 6}, dollars_per_week=limit)
            self.assertNotIn("Outside the default week", text)
            self.assertIn("tokay-35-qwen3-1-7b", [job["name"] for job in jobs])
            self.assertEqual("over the limit, not measured: m1q-36-lfm3-1-7b-own" in text, limit == 39)
            self.assertEqual("by the estimate all jobs are within the limit" in text, limit == 40)

    def test_two_releases_keep_the_comparisons_in_the_first_jobs(self):
        text, money, jobs = self.plan("both")
        self.assertIn("by the estimate all jobs are within the limit", text)
        self.assertEqual(money.limit, 55)
        self.assertFalse(any(job.get("second") for job in jobs))
        self.assertEqual({row.split()[1] for job in jobs for row in job["rows"] if "beside=" in row}, {"llama.cpp", "litert-lm"})


def all_tests():
    classes = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    return [test for tests in classes for test in tests]


def run_part(words):
    """--part K/N, every N-th test from the K-th on -> the exit code."""
    k, n = (int(x) for x in words.split("/"))
    if not 1 <= k <= n:
        sys.exit(f"--part {words}: the first number goes from 1 to the second")
    return 0 if unittest.TextTestRunner().run(unittest.TestSuite(all_tests()[k - 1::n])).wasSuccessful() else 1


def side_by_side():
    """-> the exit code of all tests: 1 when a part fails, and when the parts together ran fewer tests than there are."""
    count, at_once = len(all_tests()), min(6, os.cpu_count() or 1)
    parts = min(count, 4 * at_once)      # four for each process, so that a long test holds up no other
    ran, failed = 0, []
    with concurrent.futures.ThreadPoolExecutor(at_once) as pool:
        def run(k):
            return subprocess.run([sys.executable, *(["-B"] if sys.dont_write_bytecode else []), __file__, "--part", f"{k}/{parts}"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        for k, part in enumerate(pool.map(run, range(1, parts + 1)), 1):
            print(part.stdout, end="", flush=True)
            said = re.findall(r"^Ran (\d+) tests? in ", part.stdout, re.M)
            ran += int(said[-1]) if said else 0
            failed += [f"{k}/{parts}"] if part.returncode or not said else []
    print(f"\n{ran} of {count} tests ran, in {parts} parts" + (f"; FAILED: --part {', --part '.join(failed)}" if failed else ""))
    return 1 if failed or ran != count else 0


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.exit(side_by_side())
    if sys.argv[1] == "--part":
        sys.exit(run_part(sys.argv[2]))
    unittest.main()
