#!/usr/bin/env python3
"""Device-free checks of the monthly long-input lists: what they hold (scripts/long_inputs.py), when they are due
(scripts/dashboard_job.py, dashboard_plan.py) and how a .litertlm file's context length is read (litertlm_context.py).

  python3 scripts/test_long_inputs.py
"""
import hashlib
import copy
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import dashboard_job as dj  # noqa: E402
import night_report  # noqa: E402
import litertlm_context as lc  # noqa: E402
import long_inputs as li  # noqa: E402
import model_list as ml  # noqa: E402
import validate_cells as vc  # noqa: E402

SCHEDULE = json.loads((ROOT / "ops" / "dashboard-v1" / "schedule.json").read_text())
MONDAY = datetime.datetime(2027, 1, 11, tzinfo=datetime.timezone.utc)


def rows_of(text):
    return [ln.split() for ln in text.splitlines() if ln and not ln.startswith("#")]


def opts(row):
    return dict(o.split("=", 1) for o in row[4:])


def runs_of(text):
    """The rows a sitting measures: no anchor, nothing excluded."""
    return [r for r in rows_of(text) if not {"anchor", "exclude"} & set(opts(r))]


class Lists(unittest.TestCase):
    def setUp(self):
        self.d = ml.load()
        self.published = {p.relative_to(ROOT).as_posix(): t for p, t in li.lists(self.d, ml).items()}
        for model_id, _ in li.MODELS:       # a model that has left the weekly lists is back for these tests
            ml.find(self.d, model_id).pop("retired", None)
        self.lists = {p.relative_to(ROOT).as_posix(): t for p, t in li.lists(self.d, ml).items()}

    def test_mac_front_changes_no_phone_list(self):
        d = ml.load()

        def phones():
            return {p: text for p, text in ml.generated(d).items() if any(k in p.name for k in ("android", "ios", "ddp"))}
        before = phones()
        sets = [*li.MODELS, *((m["id"], "w8") for m in d["models"])]        # a model of these lists, while one is still measured
        m, f = next((m, f) for i, s in sets if not (m := ml.find(d, i)).get("retired") and (f := ml.pick(m, s, "litert-lm", "gpu", "android")))
        m["files"].insert(0, dict(f, file="0000-Mac-front.litertlm", mac_front=True))
        self.assertEqual(phones(), before)

    def test_the_schedule_names_every_list_once_and_outside_the_week(self):
        monthly = [e["cells"] for d in SCHEDULE["devices"].values() for e in d.get("monthly") or []]
        self.assertEqual([f for f in monthly if monthly.count(f) > 1], [])
        self.assertEqual(set(self.lists) - set(monthly), set())      # a list may also be written by hand: then the program does not make it
        self.assertEqual([f for f in monthly if not (ROOT / f).is_file()], [])
        weekly = {e["cells"] for d in SCHEDULE["devices"].values() for f in ("parts", "split", "extra_cells") for e in d.get(f) or []}
        self.assertEqual(set(monthly) & weekly, set())

    def test_every_row_fits_its_context_and_every_file_is_the_weekly_one(self):
        lists = {"mac": "mac-weekly-v1.cells", "android": "dashboard-tracked-v1-android.cells"}
        weekly = {p: {(r[1], r[2], opts(r).get("file")) for r in rows_of(
            (ROOT / "matrices" / file).read_text())} for p, file in lists.items()}
        for name, text in self.published.items():
            if li.STOPPED in text and not runs_of(text):
                continue
            contexts = {opts(r).get("context-tokens") for r in runs_of(text)} - {None}
            self.assertEqual(len(contexts), 1, name)        # one context for the answers and the speeds
            for r in runs_of(text):
                with self.subTest(list=name, row=" ".join(r[:4])):
                    # llama-bench sizes its own context
                    self.assertEqual("context-tokens" in opts(r), (r[0], r[1], r[3][:6]) != ("android", "llama.cpp", "native"))
                    self.assertLessEqual(li.asked(r[3]), int(*contexts))
                    self.assertIn((r[1], r[2], opts(r).get("file")), weekly[r[0]])

    def test_a_mac_uses_the_weekly_file_and_a_phone_uses_the_same_bits_file(self):
        m = ml.find(self.d, "qwen3.5-0.8b")
        s = dict(li.MODELS)[m["id"]]
        runtime = "llama.cpp"
        weekly = ml.week_files(self.d, m, "mac")[1][runtime, ""]
        same_bits = ml.pick(ml.phone_files(m)[0], s, runtime, "gpu", "android")
        self.assertNotEqual(ml.ref_of(weekly), ml.ref_of(same_bits))

        def files(d, model, platform):
            way, found, *rest = week_files(d, model, platform)
            return (way, {**found, (runtime, ""): same_bits}, *rest)
        week_files = ml.week_files
        with tempfile.TemporaryDirectory() as tmp, patch.object(li, "ROOT", Path(tmp)):     # the Mac ran the phone's file first
            path = li.list_path("mac", li.LENGTHS[0])
            path.parent.mkdir()
            with patch.object(ml, "week_files", side_effect=files):
                before = li.lists(self.d, ml)[path]
            path.write_text(before)
            mac = rows_of("\n".join(li.rows(self.d, m, s, "mac", li.LENGTHS[0], ml)))
        phone = rows_of("\n".join(li.rows(self.d, m, s, "android", li.PHONE_LENGTHS[0], ml)))
        runs, gone = [r for r in mac if "exclude" not in opts(r)], [r for r in mac if "exclude" in opts(r)]
        self.assertEqual({r[2] for r in runs if r[1] == runtime}, {ml.catalog_id(weekly, ml.compiled_ids())})
        # the file that ran here before keeps its last number: its rows stay, excluded with a reason that says so
        self.assertEqual({(r[2], opts(r)["exclude"]) for r in gone if r[1] == runtime}, {(ml.catalog_id(same_bits, ml.compiled_ids()), li.REPLACED)})
        self.assertEqual(sorted(r[3] for r in gone if r[1] == runtime), sorted(r[3] for r in runs if r[1] == runtime))
        self.assertIn(li.REPLACED, vc.KEEPS_LAST_NUMBER)
        self.assertEqual({(r[2], opts(r)["file"]) for r in phone if r[1] == runtime}, {(same_bits["repo"], same_bits["file"])})

    def test_a_list_holds_an_answer_row_for_every_speed_row(self):
        for name, text in self.lists.items():
            arm = {t: sorted((r[1], r[2], opts(r).get("backend", ""), opts(r).get("engine-build", "")) for r in runs_of(text)
                             if r[3].startswith(t)) for t in ("native-benchmark-", "long-context-")}
            self.assertEqual(arm["native-benchmark-"], arm["long-context-"], name)
            # a file that is too short for a length keeps its row, excluded
            short = {r[1] for r in rows_of(text) if opts(r).get("exclude", "").startswith("bundle-kv-")}
            self.assertGreaterEqual(len({a[0] for a in arm["long-context-"]} | short), 3 if "-mac-" in name else 2, name)

    def test_a_newer_file_that_waits_for_its_answers(self):
        """The phone's rows keep the older file, by its commit, as the weekly ones do; once the newer one passed, they run that."""
        d = copy.deepcopy(self.d)
        m = next(m for m in d["models"] if m["id"] == li.MODELS[0][0])
        m.pop("beside", None)
        f = li.arms(d, m, li.MODELS[0][1], "android", ml)[0][2]
        f = next(x for x in m["files"] if ml.ref_of(x) == ml.ref_of(f))
        old, answers = copy.deepcopy(f), f["answers"]
        f.update(sha256="b" * 64, revision="c" * 40, answers={})
        m["beside"] = [{"old": old, "new": ml.ref_of(f), "since": "2026-12-24"}]
        with patch.object(li, "FILES", {**li.FILES, "b" * 64: li.FILES.get(old["sha256"], (32770, 1, (1,))), old["sha256"]: (32770, 1, (1,))}):
            for passed, revision in ((False, old["revision"]), (True, "c" * 40)):
                f["answers"] = answers if passed else {}
                with self.subTest(passed=passed):
                    text = "\n".join(t for p, t in li.lists(d, ml).items() if p.name.endswith(f"s26-4k-{m['id']}.cells"))
                    mine = [r for r in runs_of(text) if r[1] == "litert-lm"]
                    self.assertTrue(mine)
                    self.assertEqual({(opts(r)["file"], opts(r)["revision"]) for r in mine}, {(old["file"], revision)})

    def test_every_long_row_of_a_phone_has_the_battery_stop_and_no_other_list_has(self):
        for name, text in self.lists.items():
            for r in rows_of(text):
                long_row = "-s26-" in name and not {"anchor", "exclude"} & set(opts(r))
                self.assertEqual(opts(r).get("battery-max"), str(li.BATTERY_MAX) if long_row else None, " ".join(r))
        named = {p.relative_to(ROOT).as_posix() for p in (ROOT / "matrices").glob("*.cells")
                 if any(" battery-max=" in line.partition("#")[0] for line in p.read_text().splitlines())}
        self.assertEqual(named, {n for n, text in self.published.items() if "-s26-" in n and runs_of(text)})

    def test_the_battery_stop_is_for_a_phones_text_and_speed_rows(self):
        row = "litert-lm litert-community/Qwen3.5-0.8B {} backend=cpu file=x.litertlm context-tokens=4096 battery-max={}"
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "x.cells"
            for platform, task, limit, more, wrong in (
                    ("android", "native-benchmark-3072x256", "36", "", None), ("mac", "native-benchmark-3072x256", "36", "", "is for android rows"),
                    ("android", "endurance-chat-10m", "36", "", "is for android rows"), ("android", "short-chat", "36", " anchor=1", "is for android rows"),
                    ("android", "native-benchmark-3072x256", "60", "", "is not between 25 and 45"), ("android", "short-chat", "36.5", "", "not an integer")):
                path.write_text(f"{platform} {row.format(task, limit)}{more}\n")
                errors = [e for e in vc.validate_file(str(path))[0] if "battery-max" in e]
                self.assertEqual(len(errors), bool(wrong), (platform, task, limit, errors))
                self.assertTrue(not wrong or wrong in errors[0], errors)

    def test_every_build_is_the_pin_tables(self):
        pins = json.loads(li.PINS.read_text())

        def builds(texts):
            return {(r[1], opts(r)["engine-build"]) for t in texts for r in rows_of(t) if "engine-build" in opts(r)}
        want = {(rt, pins["android_pins"][rt] + tail) for rt, tail in (("litert-lm", "-pregpu"), ("llama.cpp", "-snapdragon"))}
        want.add(("llama.cpp", li.llama_gpu_build(pins)))
        self.assertEqual(builds(self.lists.values()), want)
        self.assertTrue(all(label in pins[rt] for rt, label in want))
        with tempfile.TemporaryDirectory() as td:
            other = Path(td) / "pins.json"
            pins["android_pins"].update({"llama.cpp": "b20000", "litert-lm": "v9.0.0"})
            pins["llama.cpp"]["b20000-snapdragon"] = {}         # and no GPU build of v9.0.0
            other.write_text(json.dumps(pins))
            with patch.object(li, "PINS", other):
                made = li.lists(self.d, ml)
        phone = [t for p, t in made.items() if "s26" in p.name]
        self.assertEqual(builds(phone), {("llama.cpp", "b20000-snapdragon")})
        # llama.cpp's CPU rows run the release's Snapdragon file as its GPU rows do; LiteRT-LM's name no build
        for t in [*phone, *(t for n, t in self.lists.items() if "-s26-" in n)]:
            named = {(r[1], opts(r).get("backend", "cpu")): "engine-build" in opts(r) for r in runs_of(t) if "exclude" not in opts(r)}
            self.assertEqual({k: v for k, v in named.items() if k[1] == "cpu"}, {("litert-lm", "cpu"): False, ("llama.cpp", "cpu"): True})
        for t in phone:
            self.assertEqual({opts(r).get("exclude") for r in rows_of(t) if r[1] == "litert-lm" and opts(r)["backend"] == "gpu"}
                             - {li.NOT_TRIED, li.RESTARTED}, {"no-v9.0.0-pregpu-in-android-engine-pins.json"})

    def test_the_phone_says_why_it_has_no_16k_and_32k(self):
        left = {}
        for name, text in self.lists.items():
            for r in rows_of(text):
                if opts(r).get("exclude", li.REPLACED) != li.REPLACED:
                    arm = (r[1], opts(r).get("backend", ""))
                    left.setdefault((name.split("-s26-")[1], r[3]), {})[arm] = opts(r)["exclude"]
                    self.assertFalse(r[1] == "litert-lm" and "engine-build" in opts(r), r)    # pin_bump.py moves no excluded row
        every = [("litert-lm", "gpu"), ("llama.cpp", "gpu"), ("litert-lm", "cpu"), ("llama.cpp", "")]
        want = {(f"8k-{m}.cells", n.speed): dict.fromkeys(every, li.NOT_TRIED) for m, _ in li.MODELS for n in li.LENGTHS[2:]}
        for m, _ in li.MODELS:      # the one that is known: a GPU run of LiteRT-LM with a cache of 32,771 tokens
            want[f"8k-{m}.cells", "native-benchmark-31744x256"]["litert-lm", "gpu"] = li.RESTARTED
        self.assertEqual(left, want)

    def test_every_file_that_ran_on_the_mac_keeps_its_last_number(self):
        """The weekly file changes twice: the rows of both earlier files stay, excluded, and a list that is written again stays as it is."""
        m, n, runtime, week_files = ml.find(self.d, "qwen3.5-0.8b"), li.LENGTHS[0], "llama.cpp", ml.week_files
        seen, texts = [], []
        with tempfile.TemporaryDirectory() as tmp, patch.object(li, "ROOT", Path(tmp)):
            path = li.list_path("mac", n)
            path.parent.mkdir()
            for change in range(3):
                def files(d, model, platform):
                    way, found, *rest = week_files(d, model, platform)
                    if model is m and change:
                        found = {**found, (runtime, ""): dict(found[runtime, ""], repo=f"org/Repo{change}", file=f"file{change}.gguf", sha256=str(change) * 64)}
                    return (way, found, *rest)
                with patch.object(ml, "week_files", side_effect=files):
                    seen.append(ml.catalog_id(files(self.d, m, "mac")[1][runtime, ""], ml.compiled_ids()))
                    for _ in range(2):
                        texts.append(li.lists(self.d, ml)[path])
                        path.write_text(texts[-1])
                self.assertEqual(texts[-1], texts[-2])
        rows = [r for r in rows_of(texts[-1]) if r[1] == runtime and "Qwen3-1.7B" not in r[2]]
        self.assertEqual(len(set(seen)), 3)
        self.assertEqual({(r[2], r[3], opts(r).get("exclude")) for r in rows},
                         {(model, task, None if model == seen[-1] else li.REPLACED) for model in seen for task in (n.answers, n.speed)})

    def test_a_file_too_short_keeps_its_row_with_the_length_it_holds(self):
        short = {sha: (4096, *rest) for sha, (_, *rest) in li.FILES.items()}
        with patch.object(li, "FILES", short):
            made = {p.name: t for p, t in li.lists(self.d, ml).items()}
        for name, needed in (("mac-4k", {}), ("mac-8k", {"native": 7424, "long-c": 8103})):
            for r in rows_of(made[f"dashboard-longinput-v1-{name}.cells"])[1:]:
                if opts(r).get("exclude") == li.REPLACED:
                    continue
                want = needed.get(r[3][:6]) if r[1] == "litert-lm" else None
                self.assertEqual(opts(r).get("exclude"), want and f"bundle-kv-4096-entries-{want}-needed", " ".join(r[:4]))

    def test_the_weekly_tables_are_written_whatever_these_lists_lack(self):
        with patch.object(li, "FILES", {}):
            made = li.lists(self.d, ml)
        for text in made.values():
            for r in rows_of(text)[1:]:
                if opts(r).get("exclude") not in (li.NOT_TRIED, li.RESTARTED, li.REPLACED):
                    self.assertEqual(opts(r).get("exclude"),
                                     "context-length-of-this-file-not-read-yet" if r[1] == "litert-lm" else None)
        missing = copy.deepcopy(self.d)
        for model_id, _ in li.MODELS:
            m = ml.find(missing, model_id)
            m["files"] = [f for f in m["files"] if f["runtime"] != "llama.cpp"]
        made = li.lists(missing, ml)
        for text in made.values():
            self.assertEqual(len(rows_of(text)), 1)     # the anchor
            self.assertIn("# no rows, no file that passed the answer check: llama.cpp", text)
        without_week = copy.deepcopy(self.d)
        ml.find(without_week, li.MODELS[0][0]).update({"week": {"skip": "no weekly comparison"}})
        for path, text in li.lists(without_week, ml).items():
            if "-mac-" in path.name:
                self.assertIn("# no rows, no file that passed the answer check: litert-lm, llama.cpp, mlx-swift", text)
        fewer = copy.deepcopy(self.d)
        fewer["models"] = [m for m in fewer["models"] if m["id"] != li.MODELS[0][0]]
        self.assertEqual(li.lists(fewer, ml), {})


    def test_a_stopped_model_has_no_rows_on_the_mac_and_on_the_phone(self):
        """docs/model-list.md: a stopped model's rows leave every list, and nobody is asked to run a list that holds none."""
        def part(text, m):
            return text.partition(f"# --- {m['name']} ---")[2].partition("\n# --- ")[0].strip()
        ids, phone = [i for i, _ in li.MODELS], sorted(name for name in self.lists if "-s26-" in name)
        entries = [{"tag": f"l{n}", "cells": name} for n, name in enumerate(phone)]
        for stopped in ([ids[0]], [ids[1]], ids):
            d = copy.deepcopy(self.d)
            for i in stopped:
                ml.find(d, i)["retired"] = {"date": "2027-01-02", "reason": "a test"}
            made = {p.relative_to(ROOT).as_posix(): t for p, t in li.lists(d, ml).items()}
            self.assertEqual(made.keys(), self.lists.keys())        # the schedule names every list
            own = {name for name in phone if name.endswith(tuple(f"-{i}.cells" for i in stopped))}
            self.assertEqual(len(own), len(li.PHONE_LENGTHS) * len(stopped))
            for name, text in made.items():
                with self.subTest(stopped=stopped, list=name):
                    if name in own:
                        self.assertEqual((len(rows_of(text)), "MiB" in text), (1, False))       # the anchor
                        self.assertIn(li.STOPPED, text)
                    elif name in phone:
                        self.assertEqual(text, self.lists[name])
                    else:
                        for m in (ml.find(d, i) for i in ids):
                            self.assertEqual(part(text, m), li.STOPPED if m["id"] in stopped else part(self.lists[name], m))
            self.assertEqual(self.due(entries, made), set(phone) - own)
        self.assertEqual(self.due(entries, self.lists), set(phone))

    def due(self, entries, texts, ran=()):
        """The lists of these entries that the Galaxy S26 is asked for when those of `ran` have run this month."""
        dev, at = SCHEDULE["devices"]["s26"], "2027-01-05"
        camps = {f"results/raw/{at}-dashboard-v1-s26-{e['tag']}-android": e["cells"] for e in entries if e["cells"] in ran}
        records = [{"campaign": c, "platform": "android", "device": dev["identifier"], "timestamp": f"{at}T06:00:00Z"} for c in camps]
        with tempfile.TemporaryDirectory() as tmp, patch.object(li, "ROOT", Path(tmp)):
            (Path(tmp) / "matrices").mkdir()
            for e in entries:
                (Path(tmp) / e["cells"]).write_text(texts[e["cells"]])
            return {e["cells"] for e in li.due(dj, "s26", dict(dev, monthly=entries), MONDAY, records, dict.fromkeys(camps, True), set(), camps)}

    def test_a_list_is_due_while_the_phone_has_a_row_to_run_in_it(self):
        name = next(n for n in self.lists if "-s26-" in n)
        anchor, row = next(r for r in self.lists[name].splitlines() if " anchor=" in r), "android llama.cpp org/Tiny-GGUF long-context-8192-gen256 file=t.gguf"
        for more, asked in ((None, False), ("", True), (" exclude=too-large", False), (" exclude-on=s26:too-large", False), (" exclude-on=pixel8a:too-large", True),
                            (" manual=1", False)):
            with self.subTest(more=more):
                text = anchor + "\n" + ("" if more is None else row + more + "\n")
                self.assertEqual(self.due([{"tag": "l", "cells": name}], {name: text}), {name} if asked else set())
                # a list that ran and has nothing to run since then: its sitting is not taken for one of the other list
                two = [{"tag": "l", "cells": name}, {"tag": "k", "cells": "matrices/other.cells"}]
                self.assertEqual(self.due(two, {name: text, "matrices/other.cells": f"{anchor}\n{row}\n"}, ran=[name]), {"matrices/other.cells"})


class Month(unittest.TestCase):
    """A monthly list comes after every weekly part, and once a month."""
    DEV = {"platform": "mac", "identifier": "M", "parts": [{"tag": "t", "cells": "matrices/t.cells"},
                                                          {"tag": "q", "cells": "matrices/q.cells", "own_set": "matrices/q.cells"}],
           "monthly": [{"tag": "l4", "cells": "matrices/l4.cells", "own_set": "matrices/l4.cells", "expected_hours": 1}]}

    def pending(self, dev, sessions, monday=MONDAY):
        parts = dj.device_parts(dev)
        seen = [(monday + datetime.timedelta(days=d), f"camp-{f}-{d}") for f, d in sessions]
        cells = {f"camp-{f}-{d}": f"matrices/{f}.cells" for f, d in sessions}
        covered = dj.part_sessions(parts, sorted(seen, reverse=True), cells, "matrices/whole.cells")
        return dj.parts_pending(parts, covered, monday)

    def test_after_the_week_and_once_a_month(self):
        self.assertEqual(self.pending(self.DEV, []), ["t", "q", "l4"])
        self.assertEqual(self.pending(self.DEV, [("t", 1)])[0], "q")            # a weekly part is always the next one
        self.assertEqual(self.pending(self.DEV, [("t", 1), ("q", 2)]), ["l4"])
        self.assertEqual(self.pending(self.DEV, [("t", 1), ("q", 2), ("l4", 3)]), [])
        self.assertEqual(self.pending(self.DEV, [("t", 1), ("q", 2), ("l4", -7)]), [])      # last week, the same month
        self.assertEqual(self.pending(self.DEV, [("t", 1), ("q", 2), ("l4", -14)]), ["l4"])  # the month before

    def test_a_run_belongs_to_the_month_of_its_weeks_monday(self):
        """docs/dashboard-recurring-job-v1.md: 30 December and 2 January are both December's, 4 January is January's."""
        first, second = (datetime.datetime(*d, tzinfo=datetime.timezone.utc) for d in ((2026, 12, 28), (2027, 1, 4)))

        def owed(monday, ran):
            at = (datetime.datetime(*ran, tzinfo=datetime.timezone.utc) - monday).days
            return "l4" in self.pending(self.DEV, [("t", 1), ("q", 2), ("l4", at)], monday)
        for ran, december, january in (((2026, 12, 2), True, True), ((2026, 12, 7), False, True), ((2026, 12, 30), False, True),
                                       ((2027, 1, 2), False, True), ((2027, 1, 3), False, True), ((2027, 1, 4), False, False)):
            with self.subTest(ran=ran):
                self.assertEqual((owed(first, ran), owed(second, ran)), (december, january))
        for monday in (second + datetime.timedelta(days=7 * i) for i in range(4)):
            self.assertFalse(owed(monday, (2027, 1, 6)), monday)
        self.assertTrue(owed(datetime.datetime(2027, 2, 1, tzinfo=datetime.timezone.utc), (2027, 1, 31)))

    def test_a_sitting_by_hand_after_a_done_week_repeats_a_weekly_part(self):
        done = {"t": [(MONDAY + datetime.timedelta(days=2), "a")], "q": [(MONDAY + datetime.timedelta(days=3), "b")],
                "l4": [(MONDAY + datetime.timedelta(days=1), "c")]}
        args = type("A", (), {"cells": None, "part": None})()
        with patch.object(dj, "part_sessions", return_value=done), patch.object(dj, "device_sessions", return_value={"m": []}):
            part, why = dj.sitting_part({"cells": "matrices/whole.cells"}, "m", self.DEV, args, now=MONDAY + datetime.timedelta(days=4),
                                        rows=[], admitted={}, skip=set(), session_cells={}, session_gate={})
        self.assertEqual(part["tag"], "t", why)

    def test_a_phones_week_never_names_a_monthly_list(self):
        dev = SCHEDULE["devices"]["s26"]
        self.assertEqual(dj.device_parts(dev), [])
        monthly = {e["cells"] for e in dev["monthly"]}
        self.assertFalse(monthly & set(dj.plan_left(SCHEDULE, dev, [], {}, MONDAY)["extras"]))
        # who asks for one list finds it, with its catalog
        own = dict(dev, monthly=[dict(e, extra_catalog="models/own.json") for e in dev["monthly"]])
        self.assertEqual({dj.entry_catalog(own, f) for f in monthly}, {"models/own.json"})
        self.assertTrue(monthly <= night_report.weekly_files(SCHEDULE), "a sitting of one by hand is of a list the schedule has")
        # nor may one hold a model file on the phone that the week wants the room of
        self.assertFalse(monthly & {e["cells"] for e in dj.dashboard_plan.plan_entries(dev)})

    def test_what_is_due_on_a_phone(self):
        dev = SCHEDULE["devices"]["s26"]
        first = dev["monthly"][0]
        camp = "results/raw/2027-01-05-dashboard-v1-s26-l4a-android"
        record = {"campaign": camp, "platform": "android", "device": dev["identifier"], "timestamp": "2027-01-05T06:00:00Z"}

        def due(admitted, monday=MONDAY):
            return [e["tag"] for e in li.due(dj, "s26", dev, monday, [record], admitted, set(), {camp: first["cells"]})]
        everything = [e["tag"] for e in dev["monthly"]]
        with patch.object(li, "has_runs", return_value=True):       # also those of a model that left the weekly lists
            self.assertEqual(due({camp: True}), everything[1:])
            self.assertEqual(due({camp: False}), everything)
            self.assertEqual(due({camp: True}, datetime.datetime(2027, 2, 1, tzinfo=datetime.timezone.utc)), everything)


class FileContext(unittest.TestCase):
    def test_a_prime_length_is_sized_at_load_and_a_plain_one_is_fixed(self):
        def read(length, default=4096):
            kv = [["kv_cache_k_0", [1, 8, length, 128], [], 0], ["kv_cache_v_0", [1, 8, 128, length], [], 0]]
            return lc.summary({"default": default, "mask": {length: 1}, "open_mask": False, "prefill": {"p1": 1024, "p2": 128}, "kv": kv})
        self.assertEqual([(r["limit"], r["form"]) for r in map(read, (32771, 4096, 4099, 2048))],
                         [(32770, "sized at load"), (4096, "fixed"), (4098, "sized at load"), (2048, "fixed")])
        self.assertEqual((read(32771)["prefill"], read(32771)["kv_bytes_per_token"]), ([128, 1024], 2 * 8 * 128 * 4))

    def test_a_prime_number_of_blocks_is_sized_at_load_too(self):
        """Four tokens a block: a file with 262,147 blocks has a mask of 1,048,588 places, which is no prime."""
        def read(blocks, length):
            kv = [["kv_cache_k_0", [1, 8, length, 128], [], 0], ["kv_cache_idx_block_k_0", [1, blocks, 128], [], 0]]
            got = lc.summary({"default": 4096, "mask": {length: 1}, "open_mask": False, "prefill": {"p1": 128}, "kv": kv})
            return got["limit"], got["form"]
        self.assertEqual([read(1031, 4124), read(1024, 4096), read(1031, 4096)], [(4124, "sized at load"), (4096, "fixed"), (4096, "fixed")])

    def test_cache_bytes(self):
        for kind, size in ((18, 128), (99, None), (1, 128)):
            kv = [["kv_cache_k_0", [1, 128, 64], [], kind]]
            if kind == 1:
                kv.append(["kv_cache_idx_block_k_0", [1, 128], [], 2])
            with self.subTest(kind=kind):
                got = lc.summary({"default": 128, "mask": {128: 1}, "open_mask": False, "prefill": {}, "kv": kv})
                self.assertEqual(got["kv_bytes_per_token"], size)

    def test_listed_local_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.litertlm"
            path.write_bytes(b"other")
            sha = hashlib.sha256(b"listed").hexdigest()
            with patch.object(lc, "read", return_value={}) as read, patch.object(lc, "summary", return_value={}):
                got = lc.one(str(path), sha)
                read.assert_not_called()
                self.assertIn(sha, got["error"])
                self.assertIn(hashlib.sha256(b"other").hexdigest(), got["error"])

    def test_cache_types_in_an_existing_entry(self):
        from test_model_bits_pte import Flat, Memory, u32

        t = Flat(b"TFL3")
        names = ["kv_cache_k_0", "kv_cache_global_v_0", "kv_cache_idx_block_k_0", "mask"]
        inputs = [t.table({0: t.string(name), 1: u32(i)}) for i, name in enumerate(names)]
        tensors = [t.table({0: t.vector([1, 128], "i"), 1: bytes([kind])}) for kind in (1, 9, 2, 0)]
        sig = t.table({0: t.vector(inputs), 2: t.string("decode")})
        model = t.finish({2: t.vector([t.table({0: t.vector(tensors)})]), 7: t.vector([sig])})
        h = Flat(b"")
        item = h.table({0: h.string("model_type"), 2: h.table({0: h.string("tf_lite_prefill_decode")})})
        section = h.table({0: h.vector([item]), 1: u32(512), 2: u32(512 + len(model))})
        header = h.finish({1: h.table({0: h.vector([section])})})
        file = (b"LITERTLM" + bytes(16) + u32(512) + bytes(4) + header).ljust(512, b"\0") + model
        with tempfile.TemporaryDirectory() as tmp, patch.object(lc, "TABLE", Path(tmp) / "table.json"):
            lc.TABLE.write_text('{"sha": {"tokens": 128, "fixed": true, "commits": ["old"]}}')
            ref = "org/model/test.litertlm"
            files = {"test.litertlm": {"sha256": "sha", "size": len(file)}}
            with patch.object(lc, "listed_shas", return_value={ref: "sha"}), patch.object(sys, "argv", ["litertlm_context.py", "--write", ref]), \
                    patch.object(lc.mb, "hub_files", return_value=("old", files)) as hub, patch.object(lc.mb, "HubFile", return_value=Memory(file)):
                self.assertEqual(lc.main(), 0)
                self.assertEqual(lc.main(), 0)
                with patch.object(sys, "argv", ["litertlm_context.py", "--write", "--need", "129", ref]):
                    self.assertEqual(lc.main(), 1)
                hub.assert_called_once_with("org/model")
            self.assertEqual(lc.listed()["sha"], dict(tokens=128, fixed=True, commits=["old"], read_from=ref,
                                                      kv_types=["FLOAT16", "INT8"]))

    def test_max_num_tokens_of_the_metadata(self):
        # field 1 (bytes, skipped), field 5 = 4096, field 7 = 1
        self.assertEqual(lc.metadata_tokens(b"\x0a\x02hi" + b"\x28\x80\x20" + b"\x38\x01"), 4096)
        self.assertIsNone(lc.metadata_tokens(b"\x38\x01"))


if __name__ == "__main__":
    unittest.main()
