#!/usr/bin/env python3
"""The first look at a new release (first_look.py): when it is due, what it runs, what it may cost. No account, no network.

    python3 scripts/cloud_week/test_first_look.py [-k name]
"""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import first_look
import settings
import run_cell
import week
from store import Folder
import test_week              # not its class: unittest would run the tests of the week here too
from test_week import CPU, DAY, GPU, LITERT, LLAMA
from validate_cells import parse_line

HOUR = 3600
NEW = {"litert-lm": "v0.22.0"}
S = {**settings.DEFAULTS, "folder": "", "first_look": True, "devices": ["iphone16pro-18-3", "m1q-36", "tokay-35"]}
CPU_KEY = "litert-lm-cpu org_Tiny_tiny.litertlm native-benchmark-1024x256"
E2B = "litert-lm-cpu litert-community_gemma-4-E2B-it-litert-lm_gemma-4-E2B-it.litertlm native-benchmark-1024x256"      # as a record names it
NAMES = [first_look.run_name("litert-lm", "v0.22.0", n) for n in range(1, 5)]


def claim(hour, releases=NEW, numbers=True, moved=None, dollars=1.0, kind="week", limit=3, open=False, stopped=False):
    """A run as week.py's known_runs() gives it, one hour long."""
    end = {"numbers": numbers, "stopped": stopped, "ended": (hour + 1) * HOUR, "dollars": dollars, "moved": moved or {}}
    return {"kind": kind, "devices": ["m1q-36"], "epoch": hour * HOUR, "releases": releases, "limit": limit, "end": None if open else end}


def look(hour, **more):
    return claim(hour, kind="release", **more)


def fixed_list():
    """Both models of a look, whatever is stopped in the published list today."""
    return mock.patch.dict(settings.LISTS, android="scripts/testdata/cloud-week/ddp-weekly-v1.cells")


class Due(unittest.TestCase):
    """The rule alone. Times are hours; the last week without the release began at hour 0."""

    def setUp(self):
        fixed = fixed_list()
        fixed.start()
        self.addCleanup(fixed.stop)

    def due(self, now, runs=None, s=S, releases=NEW):
        return first_look.due(s, releases, {"0001": claim(0, {}), **(runs or {})}, now * HOUR)

    def test_a_new_release_is_due_at_once_on_the_first_android_phone(self):
        got = self.due(2)
        self.assertEqual(got["run"], NAMES[0])
        self.assertRegex(got["run"], r"^f[0-9a-f]{6}$")
        self.assertEqual((got["settings"]["devices"], got["settings"]["releases"]), (["m1q-36"], NEW))
        self.assertEqual(got["settings"]["lists"], {"android": settings.LISTS["android"]})

    def test_off_and_nothing_new(self):
        self.assertFalse(settings.DEFAULTS["first_look"], "the switch is off until somebody turns it on")
        self.assertIsNone(self.due(2, s={**S, "first_look": False}))
        self.assertIsNone(self.due(2, releases={}))
        self.assertIsNone(self.due(2, s={**S, "devices": ["iphone16pro-18-3", "this-mac"]}))

    def test_once(self):
        self.assertIsNone(self.due(40, {NAMES[0]: look(2)}))
        self.assertIsNone(self.due(40, {NAMES[0]: look(2, open=True)}), "a look that is not over")
        self.assertIsNone(self.due(40, {NAMES[0]: look(2, numbers=False, stopped=True)}), "a person stopped it")

    def test_each_runtime_has_its_own(self):
        both = {**NEW, "llama.cpp": "b14000"}
        self.assertEqual(self.due(2, releases=both)["settings"]["releases"], NEW)
        got = self.due(4, {NAMES[0]: look(2)}, releases=both)
        self.assertEqual(got["settings"]["releases"], {"llama.cpp": "b14000"})

    def test_a_week_that_carries_the_release_is_the_first_night(self):
        self.assertIsNone(self.due(9, {"0002": claim(3)}))
        self.assertIsNone(self.due(9, {"0002": claim(3, open=True)}))
        self.assertIsNotNone(self.due(9, {"0002": claim(3, numbers=False)}), "it ended without a number")
        self.assertIsNotNone(self.due(9, {"0002": claim(3, {"litert-lm": "v0.21.5"})}), "it carried another release")
        self.assertEqual(self.due(24, {"0002": claim(3, moved={"m1q-36": [E2B]})})["run"], NAMES[0])

    def test_twelve_hours_later_what_moved(self):
        runs = {NAMES[0]: look(2, moved={"m1q-36": [E2B]})}
        self.assertIsNone(self.due(23.9, runs), "12 hours later, but the same day of the records")
        got = self.due(24, runs)
        late = {NAMES[0]: look(20, moved={"m1q-36": [E2B]})}
        self.assertIsNone(self.due(32.9, late), "another day, but not 12 hours later")
        self.assertIsNotNone(self.due(33, late))
        self.assertEqual((got["run"], got["settings"]["devices"], got["settings"]["only"]),
                         (NAMES[1], ["m1q-36"], {"m1q-36": [E2B]}))
        self.assertIsNone(self.due(99, {**runs, NAMES[1]: look(24)}), "two nights are there")
        self.assertIsNone(self.due(99, {**runs, "0002": claim(24)}), "a week was the second night")
        self.assertIsNotNone(self.due(99, {**runs, "0002": claim(5)}), "a week too soon after it is no second night")

    def test_a_week_moved_something_that_a_look_cannot_repeat(self):
        """Another model, a build of llama.cpp that no look measures, another phone, the other release."""
        both, llama = {**NEW, "llama.cpp": "b14000"}, "{} ggml-org_gemma-4-E2B-it-GGUF_gemma-4-E2B-it-Q4_0.gguf native-benchmark-1024x256"
        for moved in ({"m1q-36": [E2B.replace("E2B", "E4B")]}, {"m1q-36": [llama.format("llama.cpp-gpu")]}, {"tokay-35": [E2B]}):
            self.assertIsNone(self.due(24, {"0002": claim(3, both, moved=moved)}, releases=both), moved)
        got = self.due(24, {"0002": claim(3, both, moved={"m1q-36": ["something else", llama.format("llama.cpp")], "tokay-35": [E2B]})}, releases=both)
        self.assertEqual((got["settings"]["releases"], got["settings"]["only"]), ({"llama.cpp": "b14000"}, {"m1q-36": [llama.format("llama.cpp")]}))

    def test_one_purse(self):
        self.assertEqual(self.due(2)["settings"]["dollars_per_week"], 3.5)
        runs = {NAMES[0]: look(2, dollars=1.8, moved={"m1q-36": [E2B]})}
        self.assertEqual(self.due(24, runs)["settings"]["dollars_per_week"], 3.2)
        self.assertIsNone(self.due(24, {NAMES[0]: look(2, dollars=5, moved={"m1q-36": [E2B]})}), "it is empty")
        self.assertIsNone(self.due(2, s={**S, "dollars_per_release": 0}))
        self.assertEqual(self.due(24, {NAMES[0]: look(2, dollars=0.664, moved={"m1q-36": [E2B]})})["settings"]["dollars_per_week"], 4.33,
                         "never rounded up")
        silent = look(2, numbers=False)
        del silent["end"]["dollars"]
        self.assertEqual(self.due(15, {NAMES[0]: silent})["settings"]["dollars_per_week"], 2, "an end without its sum")

    def test_a_look_without_a_number_is_tried_once_more(self):
        runs = {NAMES[0]: look(2, numbers=False, dollars=0.5)}
        self.assertIsNone(self.due(8.9, runs))
        self.assertEqual((self.due(9, runs)["run"], self.due(9, runs)["settings"]["dollars_per_week"]), (NAMES[1], 3.5))
        self.assertIsNone(self.due(99, {**runs, NAMES[1]: look(9, numbers=False)}))
        first = {NAMES[0]: look(2, moved={"m1q-36": [E2B]})}
        self.assertIsNone(self.due(25, {**first, NAMES[1]: look(24, numbers=False)}))
        self.assertEqual(self.due(31, {**first, NAMES[1]: look(24, numbers=False)})["run"], NAMES[2])
        self.assertIsNone(self.due(99, {**first, NAMES[1]: look(24, numbers=False), NAMES[2]: look(31, numbers=False)}))

    def test_the_week_begins_on_its_day(self):
        """A week began this many hours ago, and the next one is due after 156."""
        with mock.patch.object(week.release, "newer", lambda index, pins: NEW), mock.patch.object(week.cloud, "may_start", lambda project: None):
            for days, ago, kind in ((7, 119.9, "release"), (7, 120.1, None), (7, 155.9, None), (7, 156.1, "week"),
                                    (3, 23.9, "release"), (3, 24.1, None), (2, 1, None), (1, 1, None)):
                with tempfile.TemporaryDirectory() as folder:
                    store = Folder(folder)
                    run, got = week.choose(store, {**S, "days_between_runs": days}, {"0001": claim(store.now() / HOUR - ago, {})}, {})
                    self.assertEqual(run and got["kind"], kind, f"{ago} hours after a week, {days} days between two")

    def test_a_new_price_is_told_by_the_week(self):
        """With the limit of the week, also when a look was the first run after the day."""
        at = settings.NEXT_FROM / HOUR
        runs = {run: {**one, "lists": {}, "only": None, "nonce": ""} for run, one in (("0001", claim(at - 5 * 24)), (NAMES[0], look(at + 1)), ("0002", claim(at + 48)))}
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "log").mkdir()
            s = {**S, "project": "made-up-project", "bucket": "gs://made-up-bucket", "results": folder}
            for run, told in ((NAMES[0], False), ("0002", True)):
                one = week.Week(s, week.Log(s), Folder(folder), run, runs[run], None, runs, {}, True)
                path = one.news(["m1q-36"], {"m1q-36": {"state": "complete", "folders": []}}, "")
                self.assertEqual("this program counts" in (Path(path).read_text() if path else ""), told, run)

    def test_the_claim_names_the_look_alone(self):
        both = {**NEW, "llama.cpp": "b14000"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(week.release, "newer", lambda index, pins: both), \
                mock.patch.object(week.cloud, "may_start", lambda project: None):
            store = Folder(folder)
            now = store.now() / HOUR
            for runs, only in (({}, None), ({NAMES[0]: look(now - 26, moved={"m1q-36": [E2B]})}, {"m1q-36": [E2B]})):
                run, got = week.choose(store, S, {"0001": claim(now - 30, {}), **runs}, {})
                self.assertEqual((run, got["kind"], got["releases"], got["only"]), (NAMES[len(runs)], "release", NEW, only),
                                 "the other runtime was not measured: it is still due")
                self.assertEqual(json.loads(store.read(f"state/{run}/claim.json"))["releases"], NEW)

    def test_a_look_takes_its_own_release_and_nothing_else(self):
        got = first_look.alone({"kind": "release", "releases": NEW, "only": None})
        self.assertEqual(got, {"look": NEW, "only": None, "engines": [], "new_models": False})
        self.assertEqual(first_look.alone({"kind": "week", "releases": NEW, "only": None}), {})


class Moved(unittest.TestCase):
    def moved(self, old, new, other=(), **more):
        def record(version, prompt, reply, file="org_Tiny_tiny.litertlm"):
            return {"runtime": "litert-lm-cpu", "model": {"id": "org/Tiny", "file": file}, "task": "native-benchmark-1024x256", "engineVersion": version,
                    "metrics": {"promptTokensPerSecond": prompt, "decodeTokensPerSecond": reply},
                    "conditions": {"exitCode": 0, "protocolFlags": ["cpu-capped"], **more}}
        records = [record("v0.21.0", *x) for x in old] + [record("v0.22.0", *x) for x in new] + [record("main-0a1b2c3", 1, 1)] * 3 + [record(*x, "org_Tiny_other.litertlm") for x in other]
        return first_look.moved(records, {"litert-lm": "v0.21.0"}, NEW)

    def test_what_a_second_night_can_answer(self):
        old = [(100, 30), (101, 30.1), (102, 30.2)]
        self.assertEqual(self.moved(old, [(80, 30), (81, 30.1), (82, 30.2)]), [CPU_KEY])
        self.assertEqual(self.moved(old, [(100, 33), (101, 33.1), (102, 33.2)]), [CPU_KEY], "the reply alone")
        self.assertEqual(self.moved(old, [(103, 30), (103, 30.1), (103.5, 30.2)]), [], "apart, by less than the rule asks")
        self.assertEqual(self.moved(old, [(80, 30), (81, 30.1), (100.5, 30.2)]), [], "the runs overlap: no night after it can call it")
        self.assertEqual(self.moved(old, [(80, 30), (81, 30.1)]), [], "two runs")
        self.assertEqual(self.moved(old, [(80, 30), (81, 30.1), (82, 30.2)], [("v0.22.0", 200, 60)]), [CPU_KEY], "another file of the model")
        self.assertEqual(self.moved(old, [(80, 30), (81, 30.1), (82, 30.2)], exitCode=1), [])
        self.assertEqual(self.moved(old, [(80, 30), (81, 30.1), (82, 30.2)], protocolFlags=["backend-not-registered"]), [])

    def test_the_other_file_of_a_llama_cpp_release(self):
        """Its records say b13368-snapdragon, and the pin and the release have the bare name."""
        records = [{"runtime": "llama.cpp", "model": {"id": "org/Tiny-GGUF", "file": "tiny.gguf"}, "task": "native-benchmark-1024x256", "engineVersion": version,
                    "metrics": {"promptTokensPerSecond": speed + n}, "conditions": {"exitCode": 0}}
                   for version, speed in (("b13368-snapdragon", 100), ("b14000-snapdragon", 80)) for n in range(3)]
        self.assertEqual(first_look.moved(records, {"llama.cpp": "b13368"}, {"llama.cpp": "b14000"}), ["llama.cpp tiny.gguf native-benchmark-1024x256"])


class Lists(unittest.TestCase):
    def test_the_rows_are_those_of_the_week(self):
        """Two models, one task: on the CPU and the GPU for LiteRT-LM, on the CPU for llama.cpp. Each alone in its job."""
        self.rows_of_a_look()
        with fixed_list():
            self.assertEqual(self.rows_of_a_look(), {"gemma-4-e2b", "qwen3.5-0.8b"})

    def rows_of_a_look(self):
        week.check_lists({**S, "devices": ["m1q-36"]})     # even a row outside the look can keep the week from starting
        with open(Path(settings.ROOT, settings.LISTS["android"])) as fh:
            weekly = [line.strip() for line in fh if line.startswith("android ")]
        followed = {week.release.options(row)["turns"] for row in weekly} & {"gemma-4-e2b", "qwen3.5-0.8b"}
        pins = run_cell.load_pins()["android_pins"]
        plain = lambda row: re.sub(r" turns=\S+", "", row)      # noqa: E731
        for runtime, jobs in (("litert-lm", ["gemma-4-e2b-cpu", "gemma-4-e2b-gpu", "qwen3.5-0.8b-cpu", "qwen3.5-0.8b-gpu"]),
                              ("llama.cpp", ["gemma-4-e2b-cpu", "qwen3.5-0.8b-cpu"])):
            rows = first_look.short(weekly, runtime)
            self.assertEqual([week.release.options(row)["turns"] for row in rows], [job for job in jobs if job.rpartition("-")[0] in followed])
            self.assertEqual(set(map(plain, rows)) - set(map(plain, weekly)), set(), "word for word, but for the job")
            for row in week.release.as_pinned(rows, run_cell.load_pins(), lambda line: None):
                _, name, _, task, opts = parse_line(row)
                self.assertEqual((name, task), (runtime, first_look.TASK))
                self.assertGreaterEqual(int(opts["runs"]), 3, "fewer than three runs of a build are no answer")
                self.assertEqual(re.sub("-(pregpu|snapdragon)$", "", opts.get("engine-build", pins[runtime])), pins[runtime],
                                 "a row of another build gets no new one beside it")
            self.assertEqual(len(first_look.listed(S, "m1q-36", runtime)), len(rows))
        return followed


class Command(unittest.TestCase):
    """./bench cloud-week from the release to the second night, against the stand-ins of fake_cloud.py."""
    for _name in ("put", "lines", "write_list", "settings", "week", "no_speed", "session", "state", "wait_for"):
        locals()[_name] = vars(test_week.WeekTest)[_name]

    def setUp(self):
        test_week.WeekTest.setUp(self)
        os.environ["FAKE_OWN_LIST"] = "1"       # the rows of a look are those of the bench's own list

    def index(self, tags=(), llama=None):
        """The published list of releases with these LiteRT-LM versions, both Android builds of each, and this llama.cpp."""
        kinds = {"standard": "", "pregpu": "-pregpu"}
        def archive(tag, kind):
            return f"litert-lm-{tag}{kind}-android-arm64.tar.gz"
        (self.fake.folder / "index.json").write_text(json.dumps({
            "releases": [{"tag": tag + kind, "platform": "android-arm64", "prerelease": False, "engines": {"litert-lm": {"version": tag}},
                          "archives": [{"name": archive(tag, kind), "bytes": 1, "sha256": "0" * 64}]} for tag in tags for kind in kinds.values()],
            "latest": {"android-arm64": {tag: {name: {"tag": tag + kind, "archives": [archive(tag, kind)]} for name, kind in kinds.items()}
                                         for tag in tags}}, **({"upstream": {"llama.cpp": llama}} if llama else {})}))

    def weekly(self, *rows):
        """The bench's weekly list as the looks read it, with a model that they leave to the week; a week of the tests runs my.cells."""
        rows = [row.replace("runs=1", "runs=3") + f" turns={first_look.MODELS[0]}" for row in rows]
        self.write_list([*rows, LITERT.format(CPU, "other") + " turns=other"], "matrices/ddp-weekly-v1")

    def begin(self, **more):
        """A week is over, then a made-up v0.22.0 comes out: faster prompts on the CPU, the same on the GPU."""
        (self.folder / "matrices").mkdir()
        self.weekly(LITERT.format(CPU, "tiny"), LITERT.format(GPU, "tiny"))
        self.settings(first_look=True, **more)
        self.assertIn("run 0001: complete", self.week())
        self.fake.paid.clear()
        self.index(["v0.22.0"])

    def test_the_day_and_the_second_night(self):
        self.write_list([row.format(what, "tiny").replace("runs=1", "runs=3") + f" turns={turns}"       # a week with the rows of the look
                         for row, what, turns in ((LITERT, CPU, "cpu"), (LITERT, GPU, "gpu"))])
        self.begin(devices=["m1q-36"], models=1)
        self.fake.litert("v0.22.0", 501.25, 31.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 2001.25, 81.75, pinned=False)
        text = self.week()
        self.assertRegex(text.splitlines()[-1], rf"run {NAMES[0]}: complete; 8\.0 minutes, 0\.66 of 3\.5 dollars")
        self.assertEqual(len(self.fake.paid), 2)
        doc = self.session("cloud-release-m1q-36")
        self.assertEqual((doc["rows_with_records"], doc["beside"], doc["engines"]), (4, NEW, {"litert-lm": ["v0.21.0", "v0.22.0"]}))
        parts = self.state(f"{NAMES[0]}/plan-m1q-36.json").popitem()[1]["parts"]
        self.assertEqual([part["name"] for part in parts if "pinned_only" in part], [], "the old build alone is paid for nothing")
        end = self.state(f"{NAMES[0]}/end.json").popitem()[1]
        self.assertEqual((end["moved"], end["dollars"]), ({"m1q-36": [CPU_KEY]}, 0.664))
        self.assertIn("nothing due", self.week())
        self.fake.ahead += 25 * HOUR
        text = self.week()
        self.assertRegex(text.splitlines()[-1], rf"run {NAMES[1]}: complete; 4\.0 minutes, 0\.33 of 4\.33 dollars")
        self.assertEqual(len(self.fake.paid), 3, "only the job that moved")
        self.assertNotIn("gave no number", "\n".join(self.lines("told.txt")), "the other one was left out on purpose")
        self.assertIn("The plan left out 1 row.", "\n".join(self.lines("told.txt")))
        self.fake.ahead += DAY
        self.assertIn("nothing due", self.week())

    def test_a_pinned_build_that_prints_no_speed_is_told(self):
        """The other half of such a pair is paid for nothing."""
        self.begin(devices=["m1q-36"])
        self.fake.litert("v0.22.0", 401.25, 31.75, pinned=False)
        self.fake.litert("v0.22.0-pregpu", 3001.25, 81.75, pinned=False)
        (self.fake.out / "v0.21.0.litert").write_text("nothing\n")
        self.week(code=1)
        self.assertEqual(len(self.fake.paid), 2)
        told = [line for line in self.lines("told.txt") if "this look" in line or "gave no number" in line]
        self.assertEqual(told, ["No answer from this look at litert-lm v0.22.0 on m1q-36 for litert-lm org/Tiny native-benchmark-1024x256 "
                                "backend=cpu (it ran and printed no speed): the pinned version gave no speed there."])
        words = re.search(r'^CLOUD_LOOK = "(.+?)"', (Path(settings.ROOT) / "scripts/night_report.py").read_text(), re.M).group(1)
        self.assertTrue(told[0].startswith(words), "the morning check finds the line by these words")
        self.put("told.txt", "")
        self.fake.ahead += 25 * HOUR
        self.week()
        self.assertEqual(len(self.fake.paid), 3, "the GPU moved")
        self.assertNotRegex("\n".join(self.lines("told.txt")), "this look|gave no number", "told once")
        reasons = {row["reason"] for row in self.session("cloud-release-m1q-36")["rows_without_number"]}
        self.assertEqual(reasons, {first_look.STILL})

    def test_a_job_over_the_limit_is_no_lost_answer(self):
        self.begin(devices=["m1q-36"], dollars_per_release=1.9)
        for build in ("v0.22.0", "v0.22.0-pregpu"):
            self.fake.litert(build, 401.25, 31.75, pinned=False)
        self.week(code=3)
        self.assertEqual(len(self.fake.paid), 1)
        self.assertEqual({row["reason"] for row in self.session("cloud-release-m1q-36")["rows_without_number"]}, {"over the limit of 1.33 dollars"})
        self.assertNotIn("this look", "\n".join(self.lines("told.txt")), "it was not sent and not paid")

    def test_the_purse_holds_when_no_session_ends(self):
        """The platform takes every cancel and ends nothing: what each job can have cost at most counts as spent."""
        self.begin(devices=["m1q-36"], dollars_per_release=4)
        for build in ("v0.22.0", "v0.22.0-pregpu"):
            self.fake.litert(build, 501.25, 31.75, pinned=False)
        self.fake.behave.update({"cpu": 10 ** 6, "gpu": 10 ** 6})
        answer = self.fake.device_run
        self.fake.device_run = lambda method, path, query, body: (
            (200, {}) if path.endswith(":cancel") else answer(method, path, query, body))
        for _ in range(3):
            process = self.fake.start(self.folder / "cloud-week.json")
            while process.poll() is None:
                self.fake.ahead += 1200
                time.sleep(0.5)
            process.communicate()
            self.fake.ahead += 7 * HOUR
        most = {name: doc["most_dollars"] for name, doc in self.state("sent.json").items() if re.match(r"f\w+/jobs/", name)}
        end = self.state(f"{NAMES[0]}/end.json").popitem()[1]
        self.assertEqual(end["dollars"], round(sum(d for name, d in most.items() if name.startswith(NAMES[0])), 4))
        self.assertEqual(len(self.fake.paid), 3, "the second look has the money for one job")
        self.assertLessEqual(sum(most.values()), 4)

    def test_a_look_that_is_open_when_the_week_is_due(self):
        """Its jobs never get an answer again. The week's start closes it and then begins the week."""
        self.begin(devices=["m1q-36"])
        for build in ("v0.22.0", "v0.22.0-pregpu"):
            self.fake.litert(build, 501.25, 31.75, pinned=False)
        self.fake.ahead += 4 * DAY
        self.fake.behave.update({"cpu": 1, "gpu": 1})
        process = self.fake.start(self.folder / "cloud-week.json")
        self.wait_for(lambda: len(self.fake.paid) == 2)
        self.fake.instead = [{"method": "GET", "part": f"elb-{NAMES[0]}", "status": 500, "times": 10 ** 6, "wait": 900}]
        process.communicate(timeout=60)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(self.state(f"{NAMES[0]}/end.json"), {}, "the next start asks again")
        self.fake.ahead = 7 * DAY
        text = self.week()
        self.assertIn(f"run {NAMES[0]}: no number", text)
        self.assertIn("run 0002: complete", text.splitlines()[-1])
        self.assertIn("did not end in 36 hours", self.lines("told.txt")[0])
        self.assertGreater(self.state(f"{NAMES[0]}/end.json").popitem()[1]["dollars"], 2, "nobody said what it cost")

    def test_a_look_does_not_wait_longer_than_a_day_for_a_file(self):
        self.begin(devices=["m1q-36"])
        for build in ("v0.22.0", "v0.22.0-pregpu"):
            self.fake.litert(build, 501.25, 31.75, pinned=False)
        rows = [LITERT.format(CPU, name).replace("runs=1", "runs=3") + f" turns={model}" for name, model in zip(("tiny", "late"), first_look.MODELS)]
        self.write_list(rows, "matrices/ddp-weekly-v1")
        self.fake.hub_says["late"] = 503
        self.week(code=1)
        self.assertEqual(self.fake.paid, [], "the next start may find it")
        self.fake.ahead += DAY
        self.week(code=1)
        self.assertEqual(len(self.fake.paid), 1, "the other row is measured")
        self.assertEqual(len(self.state(f"{NAMES[0]}/end.json")), 1)

    def test_two_new_releases_on_one_day(self):
        """A look at each, one after the other. The second has other rows than the first, and none of them is lost."""
        self.begin(devices=["m1q-36"])
        self.weekly(LITERT.format(CPU, "tiny"), LITERT.format(GPU, "tiny"), LLAMA.format("", "tiny"))
        self.index(["v0.22.0"], llama="b14000")
        for build in ("v0.22.0", "v0.22.0-pregpu"):
            self.fake.litert(build, 401.25, 31.75, pinned=False)
        for build in ("b14000", "b14000-snapdragon"):
            self.fake.llama(build, 161.25, 61.25, pinned=False)
        second = first_look.run_name("llama.cpp", "b14000", 1)
        for run in (NAMES[0], second):
            self.assertIn(f"run {run}: complete", self.week())
        self.assertEqual(self.session("cloud-release-m1q-36-r")["beside"], {"llama.cpp": "b14000"})
        self.assertNotIn("gave no number", "\n".join(self.lines("told.txt")))

    def test_a_row_that_the_week_after_a_look_lost_is_told(self):
        self.write_list([LITERT.format(CPU, "tiny") + " turns=cpu", LLAMA.format("", "tiny") + " turns=cpu"])
        self.begin(devices=["m1q-36"])
        for build in ("v0.22.0", "v0.22.0-pregpu"):
            self.fake.litert(build, 501.25, 31.75, pinned=False)
        self.assertIn(f"run {NAMES[0]}: complete", self.week())
        self.put("told.txt", "")
        self.fake.ahead += 7 * DAY
        for said in self.fake.out.glob("b13368*"):       # the plain file and the one for Snapdragon phones
            said.write_text("nothing\n")
        self.week(code=1)
        self.assertRegex("\n".join(self.lines("told.txt")), r"m1q-36 gave no number for what had one before: llama\.cpp org/Tiny-GGUF")
        self.assertNotIn("this look", "\n".join(self.lines("told.txt")), "it was a week")

    def test_a_look_that_was_cut_off_keeps_its_release(self):
        self.begin(devices=["m1q-36"])
        self.settings(first_look=True, devices=["m1q-36"],      # a build of the settings is not part of a look
                      engines=[{"label": "main-0a1b2c3", "archive": "gs://made-up-bucket/none.tar.gz", "sha256": "0" * 64}])
        for tag in ("v0.22.0", "v0.23.0"):
            for build in (tag, f"{tag}-pregpu"):
                self.fake.litert(build, 501.25, 31.75, pinned=False)
        self.index(["v0.22.0", "v0.23.0"])
        now = round(self.fake.now())
        self.fake.objects[f"edge-llm-bench/week/state/{NAMES[0]}/claim.json"] = json.dumps({
            "kind": "release", "started": "2026-12-23T00:00:00Z", "epoch": now, "nonce": "0", "devices": ["m1q-36"], "limit": 3,
            "lists": {"android": settings.LISTS["android"]}, "releases": NEW, "only": None}).encode()
        self.assertIn(f"run {NAMES[0]}: complete", self.week())
        self.assertEqual([json.loads(path.read_text())["engines"]["litert-lm"] for path in
                          sorted(self.folder.glob("cloud-week-results/raw/*cloud-release-m1q-36*/SESSION.json"))],
                         [["v0.21.0", "v0.22.0"], ["v0.21.0", "v0.23.0"]], "the newer release then gets a look of its own")

    def test_a_build_that_cannot_be_had_costs_nothing(self):
        self.begin()
        for hours in (0, 7, 7):
            self.fake.ahead += hours * HOUR
            text = self.week(code=4 if hours < 7 or not self.state(f"{NAMES[1]}/end.json") else 0)
        self.assertEqual(self.fake.paid, [])
        self.assertIn("nothing due", text)
        self.assertEqual(len(self.state(f"{NAMES[1]}/end.json")), 1, "tried once more, then left to the week")

    def test_settings(self):
        for wrong, word in (({"first_look": 1}, "first_look"), ({"name": "release"}, "not first or release"), ({"dollars_per_release": "5"}, "dollars_per_release"),
                            ({"first_look": True, "new_releases": False}, "first_look: needs new_releases")):
            self.settings(**wrong)
            self.assertIn(word, self.week(code=2))


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(small=True))
