"""Small invented weeks, including a change that ended long ago."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __name__ == "__main__":
    from frozen_records import checkout
    checkout()

import week_fits


ANCHOR = "android llama.cpp m/anchor short-chat anchor=1"
LLAMA = "android llama.cpp m/A short-chat"
LITERT = "android litert-lm m/A short-chat backend=cpu"


class WeekTests(unittest.TestCase):
    def cells(self, name, *rows):
        path = self.folder / (name + ".cells")
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return str(path)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.half = {"cells": self.cells("half", ANCHOR, LLAMA), "expected_hours": 2}
        self.old = {"cells": self.cells("old", ANCHOR, LLAMA, LITERT), "tag": "old", "timeout_hours": 2}
        self.new = {"cells": self.cells("new", ANCHOR, LLAMA, LITERT), "tag": "new", "instead_of": ["old"],
                    "expected_hours": 1, "timeout_hours": 1.15}
        self.change = {"first": [self.new]}
        phone = {"platform": "android", "split": [self.half], "extra_cells": [self.old], "timeout_hours": 3}
        self.week = {"cells": self.cells("whole", ANCHOR, LLAMA), "anchors": self.cells("anchors", ANCHOR),
                     "slots": [{"at": "02:00", "device": "auto"}] + [
                         {"at": "02:00", "device": "auto", "only": key} for key in ("a", "b")],
                     "devices": {"a": phone, "b": dict(phone, extra_cells=[])},
                     "for_now": {"until": "2000-01-01T00:00", "devices": {"a": self.change}}}

        self.phone = phone
        self.stderr = io.StringIO()
        stderr = mock.patch("sys.stderr", self.stderr)
        stderr.start()
        self.addCleanup(stderr.stop)

    def data(self, field, content):
        path = self.folder / (field + ".json")
        path.write_text(json.dumps(content), encoding="utf-8")
        patch = mock.patch.object(week_fits, field, path)
        patch.start()
        self.addCleanup(patch.stop)

    def clean(self):
        self.assertEqual(week_fits.week_problems(self.week), [])

    def found(self, *words):
        problems = week_fits.week_problems(self.week)
        self.assertTrue(any(all(w in p for w in words) for p in problems), (words, problems))

    def finding(self, *words):
        problems = week_fits.week_problems(self.week)
        self.assertEqual(len(problems), 1, problems)
        for word in words:
            self.assertIn(word, problems[0])

    def test_partial_and_absent(self):
        self.assertEqual(week_fits.week_problems(self.week), [])
        del self.week["for_now"]
        self.assertEqual(week_fits.week_problems(self.week), [])
        self.half["cells"] = self.cells("half", ANCHOR, LLAMA + " exclude-on=b:large", LITERT + " exclude=off")
        self.week["cells"] = self.half["cells"]
        self.finding("b half", "no payload")

    def test_anchor(self):
        self.new["cells"] = self.cells("new", LLAMA, ANCHOR, LITERT)
        self.finding("a new", "anchor")

    def test_instead_of(self):
        other = LLAMA.replace("m/A", "m/B")
        self.old["cells"] = self.cells("old", ANCHOR, LLAMA, LITERT, other)
        self.finding("a old", "loses", "m/B", "new")
        self.change["first"].append(dict(self.new, tag="more", cells=self.cells("more", ANCHOR, other, LITERT.replace("m/A", "m/B"))))
        self.assertEqual(week_fits.week_problems(self.week), [])

    def test_engines(self):
        self.new["cells"] = self.cells("new", ANCHOR, LLAMA, LITERT + " exclude-on=a:large")
        self.new.pop("instead_of")
        self.change["rests"] = {"old": "optional"}
        self.finding("a new", "both engines")
        self.new["cells"] = self.cells("new", ANCHOR, LLAMA, LLAMA + " engine-build=b9 beside=b9")
        self.assertEqual(week_fits.week_problems(self.week), [])

    def test_limit(self):
        self.new["timeout_hours"] = 1.14
        self.finding("a new", "time limit", "1.15")

    def test_week_before_and_waiting(self):
        self.change["week"] = {"split": [self.half], "extra_cells": [self.old], "timeout_hours": 2}
        self.week["devices"]["a"]["extra_cells"] = []
        self.new["waits_for"] = "b9"
        self.finding("a half", "time limit")

    def test_recorded_length(self):
        stages = {"matrix|" + self.new["cells"]: [7200]}
        self.data("LENGTHS", {"lengths": {"a": {"stages": stages}}})
        self.finding("a new", "time limit", "2.30")
        self.new["expected_hours"] = 0.01
        self.found("a new", "expected_hours")

    def test_waiting_replacement(self):
        self.new["waits_for"] = "b9"
        self.old["cells"] = self.cells("old", ANCHOR, LLAMA, LITERT, LLAMA.replace("m/A", "m/B"))
        self.assertEqual(week_fits.week_problems(self.week), [])
        self.new["cells"] = self.cells("new", ANCHOR, LLAMA, LITERT, LLAMA + " engine-build=b9 beside=b9")
        self.finding("a old", "loses", "m/B")

    def test_split_moves(self):
        other = LLAMA.replace("m/A", "m/B") + " exclude-on=b:large"
        self.week["cells"] = self.cells("whole", ANCHOR, LLAMA, other)
        half = {"cells": self.cells("second", ANCHOR, other), "expected_hours": 2}
        self.phone.update(split=[self.half, half], timeout_hours=5)
        self.change["set"] = ["half"]
        self.clean()
        self.phone["timeout_hours"] = 4.59  # two 2 h halves need 4.6 h, extras do not share
        self.found("a second", "time limit", "2.30")
        self.phone["timeout_hours"] = 4.6
        self.clean()
        half["timeout_hours"] = 1
        self.finding("a second", "time limit")

    def test_startup_keeps_going(self):
        self.clean()
        self.week["slots"].append(self.week["slots"][0])
        self.week.update(no_send_window={}, pc_send_limit={"mb_per_s": -1}, anchors="gone.cells")
        self.phone.update(hold="lock", release_by="8:00")
        self.new["extra_catalog"] = ""
        self.week["devices"]["desk"] = {"platform": "mac", "parts": [dict(self.half, tag="anchor")]}
        problems = week_fits.week_problems(self.week)
        for word in ("twice", "release_by", "no_send_window", "pc_send_limit", "gone.cells", "extra_catalog", "check_parts"):
            self.assertEqual(len([p for p in problems if word in p]), 1, (word, problems))

    def test_both_startups(self):
        job = week_fits.job
        original = json.dumps(self.week)
        for name in ("check_parts", "without_gone", "check_extra_catalogs", "check_release_by", "check_slots",
                     "check_for_now", "check_send_limit", "check_no_send"):
            with self.subTest(name=name), mock.patch.object(job, name, wraps=getattr(job, name)) as check:
                self.clean()
                self.assertEqual(check.call_count, 2)
        self.assertEqual(json.dumps(self.week), original)
        self.new["extra_catalog"] = ""
        self.finding("extra_catalog", "a.extra_cells")

    def test_coverage_with_guests(self):
        self.clean()
        self.phone["in_parts"] = [self.cells("guest", ANCHOR, LITERT)]
        self.found("a split", "in no part", "litert")
        self.phone["split"] = [dict(self.half, cells=self.cells("withguest", ANCHOR, LITERT, LLAMA))]
        self.clean()
        self.cells("withguest", ANCHOR, LLAMA, LITERT, LITERT)
        self.found("a split", "in two parts")
        self.cells("withguest", ANCHOR.replace("anchor ", "other "), LLAMA, LITERT)
        self.found("a split", "session anchor")

    def test_parts_and_order(self):
        anchor, first, last = (r.replace("android", "ios") for r in (ANCHOR, LLAMA, LITERT))
        self.cells("whole", ANCHOR, LLAMA, anchor, first, last)
        parts = [{"tag": "t", "cells": self.cells("whole-ios-t", anchor, first)},
                 {"tag": "z", "cells": self.cells("whole-ios-z", anchor, last)}]
        self.week["devices"]["other"] = {"platform": "iphone", "auto": False, "parts": parts}
        self.clean()
        parts.reverse()
        self.found("other parts", "first")
        parts.reverse()
        parts[0]["tag"] = "m"
        self.found("t list first")
        parts[0]["tag"] = "t"
        parts[-1]["tag"] = "t"
        self.found("unique tag")
        parts.pop()
        self.found("other parts", "in no part")
        self.cells("whole-ios-t", anchor, last, first)
        self.found("other parts", "order")

    def test_hosts(self):
        self.week["devices"]["lab"] = {"platform": "linux", "clear_hours": [
            {"weekday": "sun", "from": "01:00", "until": "03:00"}]}
        slot = {"device": "auto", "at": "02:00", "only": "lab", "weekday": "sun"}
        self.week["slots"].append(slot)
        self.clean()
        self.week["slots"].append(dict(slot, at="02:15"))
        self.finding("lab", "same weekday")
        self.week["slots"].pop()
        slot["weekday"] = "wed"
        self.finding("lab", "sun")
        self.week["slots"].pop()
        self.found("lab", "no firing")

    def test_dedicated_lists(self):
        parts = [{"tag": name, "cells": self.cells(name, f"windows llama.cpp m/{name} short-chat"),
                  "expected_hours": 1.5} for name in ("one", "two")]
        self.week["devices"]["pc"] = {"platform": "windows", "parts": parts, "release_by": "10:00"}
        self.week["slots"] += [{"device": "auto", "only": "pc", "at": "08:00", "weekday": d} for d in ("tue", "fri")]
        self.clean()
        self.week["slots"].pop()
        self.found("pc", "weekday firings too short")
        self.cells("two", "windows llama.cpp m/one short-chat")
        self.found("pc", "rows in two lists")
        self.cells("two", ANCHOR)
        self.found("pc", "no windows row")

    def test_hold_and_own_firing(self):
        self.phone["release_by"] = "05:00"
        self.finding("a", "hold")
        self.phone["hold"] = "lock"
        self.clean()
        self.week["slots"].pop(1)
        self.finding("a", "no firing")
        self.phone["auto"] = False
        self.clean()

    def test_different_tasks_processors_models_and_builds(self):
        self.new.pop("instead_of")
        for rows in [(LLAMA, LITERT.replace("short-chat", "native-benchmark-1024x256")),
                     (LLAMA, LITERT.replace("cpu", "gpu")), (LLAMA, LITERT.replace("m/A", "m/B")),
                     (LLAMA + " beside=b9 engine-build=b9",),
                     (LLAMA + " engine-build=b9", LLAMA + " beside=b9 engine-build=b9")]:
            with self.subTest(rows=rows):
                self.cells("new", ANCHOR, *rows)
                self.found("a new", "short-chat", "CPU", "two distinct builds")
        self.cells("new", ANCHOR, LLAMA + " engine-build=b8", LLAMA + " engine-build=b9")
        self.clean()
        self.cells("new", ANCHOR, LITERT.replace("m/A", "m/anchor"))
        self.clean()

    def test_npu_counts(self):
        del self.week["for_now"]
        self.old["tag"] = "npu1k-x"
        gpu = LITERT.replace("cpu", "gpu")
        npu = LITERT.replace("cpu", "npu")
        self.cells("old", ANCHOR, gpu, npu + " engine-build=b1")
        self.clean()
        self.cells("old", ANCHOR, gpu, npu + " engine-build=b1", npu + " engine-build=b2")
        self.finding("npu1k-x", "2 NPU", "1 GPU")
        self.old["tag"] = "old"
        self.cells("old", ANCHOR, gpu)
        self.cells("new", ANCHOR, gpu, npu)
        self.week["for_now"] = {"until": "2000-01-01T00:00", "devices": {"a": self.change}}
        self.found("GPU partners", "temporary")

    def test_retry_setting(self):
        self.new["env"] = {"GATE_RETRY": "1"}
        self.finding("new", "GATE_RETRY")
        self.new["env"]["GATE_RETRY"] = "0"
        self.clean()
        self.phone["monthly"] = [dict(self.new, tag="monthly", cells=self.cells("month", ANCHOR, LLAMA, LITERT),
                                      env={"GATE_RETRY": "1"})]
        self.finding("monthly", "GATE_RETRY")

    def test_protocol(self):
        task = "native-benchmark-1024x256"
        cpu, other = (r.replace("short-chat", task) for r in (LLAMA, LITERT))
        path = self.cells("protocol", cpu, other, cpu.replace("m/A", "m/B") + " exclude-on=a:large")
        self.old.update(tag="tracked7")
        del self.week["for_now"]
        self.cells("old", ANCHOR, other)
        extras = self.phone["extra_cells"]
        extras.insert(0, {"cells": self.cells("native", ANCHOR, cpu), "tag": "native-z", "every_week": True})
        with mock.patch.object(week_fits, "PROTOCOL", path):
            self.clean()
            extras.reverse()
            self.finding("protocol", "first")
            extras.reverse()
            self.cells("old", ANCHOR, cpu)
            self.found("missing protocol", "litert")
            self.cells("native", ANCHOR, LLAMA)
            self.found("wrong protocol task")

    def test_native_rounds(self):
        self.data("NATIVE", {"phones": {"a": {"llama.cpp x.gguf": {"seconds": 1}}}})
        self.new.update(tag="native-new", expected_hours=0.01)
        self.new.pop("instead_of")
        self.cells("new", ANCHOR, LLAMA + " file=x.gguf runs=3 cooldown=300",
                   LLAMA + " file=x.gguf engine-build=b9 beside=b9")
        self.finding("native-new", "expected_hours")
        self.new.update(expected_hours=1, timeout_hours=2)
        self.clean()

    def test_no_history(self):
        self.clean()
        self.assertEqual(self.stderr.getvalue().splitlines(), ["a: no length on record", "b: no length on record"])
        self.new["timeout_hours"] = 0.1
        self.finding("time limit")

    def test_staging(self):
        self.data("ROOM", {"a": {"free_gb": 12}})
        self.week.update(evening_send={"from": "22:00", "until": "01:00"}, no_send_window={"from": "02:00", "to": "07:00"},
                         pc_send_limit={"mb_per_s": 1, "phones": ["a", "b"]})
        self.phone["free_floor_gib"] = 6
        self.new["min_free_gb"] = 5
        self.clean()
        self.phone["free_floor_gib"] = 7
        self.finding("a", "free_floor_gib")
        self.phone["free_floor_gib"] = 6
        self.week["evening_send"]["until"] = "00:30"
        self.finding("a", "evening_send")
        self.week["no_send_window"] = {"from": "21:30", "to": "02:00"}
        self.found("no_send_window")

    def test_staging_uses_unique_files(self):
        self.data("LENGTHS", {"lengths": {}, "sizes": {"m_A_a.gguf": 2_000_000_000}})
        self.data("ROOM", {"a": {"free_gb": 4}})
        self.new.pop("instead_of")
        self.cells("new", ANCHOR, LLAMA + " file=a.gguf", LLAMA + " file=a.gguf engine-build=b9 beside=b9")
        self.phone["free_floor_gib"] = 1
        self.clean()
        self.phone["free_floor_gib"] = 2
        self.finding("a:", "free_floor_gib", "2 GB")

    def test_partial_history(self):
        # Only one of these two lists has a duration. It alone can miss the deadline.
        self.phone.update(hold="lock", release_by="07:00")
        self.data("LENGTHS", {"lengths": {"a": {"stages": {"matrix|" + self.week["anchors"]: [90],
                                                           "matrix|" + self.half["cells"]: [3600]}}}})
        self.clean()
        self.assertEqual(self.stderr.getvalue().count("a: no length on record"), 1)
        self.phone["release_by"] = "02:01"
        self.found("a:", "nights", "half")

    def test_iphone_window(self):
        anchor, row = ANCHOR.replace("android", "ios"), LLAMA.replace("android", "ios")
        self.cells("whole", ANCHOR, LLAMA, anchor, row)
        part = {"cells": self.cells("small", anchor, row), "tag": "z", "expected_hours": 1}
        phone = {"platform": "iphone", "hold": "lock", "release_by": "07:00", "parts": [part]}
        self.week["devices"]["fruit"] = phone
        self.week["slots"].append({"at": "05:30", "device": "auto", "only": "fruit"})
        self.data("LENGTHS", {"lengths": {"fruit": {"stages": {"matrix|" + self.week["anchors"]: [120],
                                                               "matrix|" + part["cells"]: [3600]}}}})
        self.clean()
        part["expected_hours"] = 1.5
        self.finding("fruit z", "cannot finish")
        part["expected_hours"] = 0.01
        self.finding("fruit z", "expected_hours")
        part["expected_hours"] = 1
        phone["auto_window"] = "06:00-07:00"
        self.finding("fruit", "outside")

    def test_what_the_job_refuses_at_its_start(self):
        self.assertEqual(week_fits.week_problems(self.week, week_fits.refused), [])
        self.week["slots"] = [{"at": "02:00", "device": "auto"}] * 2
        self.assertEqual(len(week_fits.week_problems(self.week, week_fits.refused)), 1)
        self.week.pop("slots")
        self.week["devices"]["a"]["release_by"] = "8:00"
        problem, = week_fits.week_problems(self.week, week_fits.refused)
        self.assertIn("release_by", problem)

    def test_command(self):
        path = self.folder / "week.json"

        def run():
            path.write_text(json.dumps(self.week), encoding="utf-8")
            return subprocess.run([sys.executable, week_fits.__file__, str(path)], text=True, capture_output=True)
        self.assertEqual(run().returncode, 0)
        self.new["timeout_hours"] = 1
        self.new["cells"] = self.cells("new", LLAMA, LITERT)
        result = run()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(result.stdout.splitlines()), 2)
        self.week["for_now"]["until"] = "tomorrow"
        self.finding("for_now: until")



class SampleTests(unittest.TestCase):
    """The same, fixed matrices as the program tests, including their device exclusions."""

    def setUp(self):
        root = week_fits.DATA.resolve() / "nights"
        self.week = json.loads((root / "week.json").read_text())
        self.week["for_now"] = json.loads((root / "one-version.json").read_text())
        for module in (week_fits.job, week_fits.job.dashboard_plan):
            patch = mock.patch.object(module, "ROOT", str(root))
            patch.start()
            self.addCleanup(patch.stop)
        self.d = self.week["devices"]

    def test_change_is_optional(self):
        self.assertEqual(week_fits.week_problems(self.week), [])
        del self.week["for_now"]
        self.assertEqual(week_fits.week_problems(self.week), [])

    def test_coverage_and_retry(self):
        self.d["s26"]["split"].pop(1)
        self.d["s26"]["split"][0]["env"]["GATE_RETRY"] = "1"
        self.d["iphone18pro"]["parts"].pop(1)
        self.d["pixel8a"]["extra_cells"].reverse()
        self.d["pixel11pro"]["split"].reverse()
        self.week["slots"] = [s for s in self.week["slots"] if s.get("only") != "winpc"]
        problems = week_fits.week_problems(self.week)
        for key, word in (("s26", "in no part"), ("s26", "GATE_RETRY"), ("iphone18pro", "in no part"),
                          ("pixel8a", "first"), ("pixel11pro", "first"), ("winpc", "no firing")):
            self.assertTrue(any(key in p and word in p for p in problems), (key, word, problems))

    def test_hours(self):
        self.d["pixel8a"]["release_by"] = "05:31"
        self.d["iphone18pro"]["release_by"] = "05:31"
        self.d["iphone18pro"]["parts"][1]["expected_hours"] = 0.01
        self.d["s26"]["extra_cells"][0]["expected_hours"] = 0.01
        self.d["pixel8a"]["free_floor_gib"] = 1000
        self.week["no_send_window"] = {"from": "01:00", "to": "23:59"}
        problems = week_fits.week_problems(self.week)
        for key, word in (("pixel8a", "nights"), ("iphone18pro b1", "expected_hours"), ("iphone18pro", "cannot finish"),
                          ("s26 native-e2b", "expected_hours"), ("pixel8a", "free_floor_gib"), ("s26", "no_send_window")):
            self.assertTrue(any(key in p and word in p for p in problems), (key, word, problems))

    def test_phone_process_limits(self):
        self.d["s26"]["timeout_hours"] = 5
        self.d["iphone18pro"]["timeout_hours"] = 0.1
        problems = week_fits.week_problems(self.week)
        for part in ("s26 b2", "iphone18pro b1"):
            self.assertTrue(any(part in p and "time limit" in p for p in problems), problems)

    def test_idle_between_firings(self):
        phone = self.d["iphone18pro"]
        with tempfile.TemporaryDirectory() as tmp:
            for part, tag in zip(phone["parts"][:2], ("t2", "b3")):
                rows = [r for r in Path(week_fits.job.ROOT, part["cells"]).read_text().splitlines() if r.startswith("ios ")]
                middle = 1 + len(rows[1:]) // 2
                for name, lines in ((part["tag"], rows[:middle]), (tag, rows[:1] + rows[middle:])):
                    Path(tmp, name + ".cells").write_text("\n".join(lines) + "\n")
                part["cells"] = str(Path(tmp, part["tag"] + ".cells"))
                phone["parts"].append(dict(part, tag=tag, cells=str(Path(tmp, tag + ".cells")), expected_hours=0.9))
            slot = next(s for s in self.week["slots"] if s.get("only") == "iphone18pro")
            self.week["slots"].append(dict(slot, at="06:30"))
            problems = week_fits.week_problems(self.week)
            self.assertTrue(any("iphone18pro" in p and "firings" in p for p in problems), problems)
            phone["auto_idle_hours"] = 0
            self.week["slots"][-1]["at"] = "07:55"
            self.assertTrue(any("firings" in p for p in week_fits.week_problems(self.week)))
            phone.update(auto_window="05:00-14:00", release_by="14:00", auto_idle_hours=4)
            self.week["slots"][-1]["at"] = "11:00"
            self.assertEqual(week_fits.week_problems(self.week), [])

    def test_duplicate_campaign_tag(self):
        extras = self.d["pixel8a"]["extra_cells"]
        last = next(e for e in extras if e["tag"] == "tracked6")
        for tag in ("tracked1", "t"):
            last["tag"] = tag
            problems = week_fits.week_problems(self.week)
            self.assertTrue(any("pixel8a" in p and "duplicate tag " + tag in p for p in problems), problems)

    def test_missing_monthly_list(self):
        monthly = self.d["s26"]["monthly"]
        entry = next(m for m in monthly if m["tag"] == "x2c")
        monthly.remove(entry)
        for moved in (False, True):
            if moved:
                self.d["pixel11pro"]["monthly"] = [entry]
            problems = week_fits.week_problems(self.week)
            self.assertTrue(any("s26" in p and "monthly" in p and entry["cells"] in p for p in problems), problems)

    def test_monthly_list_belongs_to_the_longest_android_key(self):
        entry = next(m for m in self.d["s26"]["monthly"] if m["tag"] == "x2c")
        source = Path(week_fits.job.ROOT, entry["cells"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, source.name.replace("s26-", "s26-lab-"))
            path.write_bytes(source.read_bytes())
            week = dict(self.week, cells=str(Path(tmp, "whole.cells")))
            lab = dict(entry, cells=str(path), own_set=str(path))
            self.d["s26-lab"] = dict(platform="android", auto=False, monthly=[lab])
            self.assertEqual(list(week_fits.monthly_lists(week)), [])
            self.d["s26"]["monthly"].append(self.d["s26-lab"]["monthly"].pop())
            self.assertEqual(list(week_fits.monthly_lists(week)), [f"s26-lab {path.parent.name}/{path.name}: no monthly entry"])

    def test_monthly_inventory_needs_a_phone_and_a_pair(self):
        entry = next(m for m in self.d["s26"]["monthly"] if m["tag"] == "x2c")
        self.d["s26"]["monthly"].remove(entry)
        source = Path(week_fits.job.ROOT, entry["cells"])
        rows = source.read_text().splitlines()
        for name, payload in ((source.name.replace("android-", ""), rows),
                              (source.name, [rows[0], *rows[1::2]])):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                Path(tmp, name).write_text("\n".join(payload))
                week = dict(self.week, cells=str(Path(tmp, "whole.cells")))
                problems = list(week_fits.monthly_lists(week))
                self.assertTrue(any(name in p for p in problems), problems)

    def test_monthly_list_waits_only_without_a_whole_pair_on_its_phone(self):
        entry = next(m for m in self.d["s26"]["monthly"] if m["tag"] == "x2c")
        source = Path(week_fits.job.ROOT, entry["cells"])
        rows = source.read_text().splitlines()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, source.name)
            week = dict(self.week, cells=str(Path(tmp, "whole.cells")))
            self.d["s26"]["monthly"].remove(entry)
            # Anchor, then three LiteRT-LM / llama.cpp pairs in increasing context order.
            for phone, held, missing in (("pixel8a", [6], True), ("s26", [6], True),
                                         ("s26", [1, 2, 6], True), ("s26", [2, 3, 6], False)):
                with self.subTest(phone=phone, held=held):
                    off = f" exclude-on={phone}:memory-on-the-cpu-not-measured-yet"
                    path.write_text("\n".join(row + (off if i in held else "") for i, row in enumerate(rows)))
                    problems = list(week_fits.monthly_lists(week))
                    self.assertEqual(bool(problems), missing, problems)

    def test_daytime(self):
        lengths = json.loads(week_fits.LENGTHS.read_text())
        lengths["lengths"]["s26"]["by_day"] = []
        with mock.patch.object(week_fits, "LENGTHS", mock.Mock(read_text=lambda: json.dumps(lengths))):
            problems = week_fits.week_problems(self.week)
        self.assertTrue(any("s26" in p and "nights" in p for p in problems), problems)

    def test_unknown_part(self):
        self.d["iphone18pro"]["parts"].append({"tag": "future", "own_set": "other", "expected_hours": 1,
                                             "cells": "matrices/dashboard-text-v1.cells"})
        with mock.patch("sys.stderr", new_callable=io.StringIO) as notes:
            self.assertEqual(week_fits.week_problems(self.week), [])
        self.assertEqual(notes.getvalue().splitlines(), ["iphone18pro: no length on record"])


if __name__ == "__main__":
    unittest.main()
