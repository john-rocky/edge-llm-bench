"""Planted faults: each has to be named."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from check import plain, stand_in, table
from check.tests import fields as f


def tag(field, i):
    return field[:2] + str(i)


def line(field, i, **extras):
    return {f.ID: tag(field, i), f.LABEL: field.title() + " " + str(i), **extras}


def catalog():
    data = {f.INDEX[k]: [line(k, 1)] for k in f.BASE}
    data.update({
        f.RUNTIMES: [line(f.RUNTIME, i, kinds=["binary"], runner="matrix") for i in (2, 1, 3)],
        f.COLUMNS: [line(f.CONDITION, i, when={f.BITS: str(i)}) for i in (1, 2)],
        f.MEASURES: [{f.ID: m, f.LABEL: m, f.BETTER: b, f.UNIT: u,
                      f.DIGITS: [[99.95, 0], [9.995, 1], [0, 2]]}
                     for m, b, u in ((f.DECODE, f.HIGH, "t/s"), (f.TOTAL, f.LOW, "ms"))],
        f.FACTS: [{f.ID: f.BITS, f.LABEL: "bit", f.APART: True},
                  {f.ID: "flag", f.LABEL: "Flag", f.USUAL: False, f.APART: True},
                  {f.ID: "tone", f.LABEL: "Tone", f.APART: False}],
        f.WIDTHS: [dict(machine="ma1",processor="*",measure="*",task="*",percent=5)],
        f.VIEWS: [{f.ID: m, f.LABEL: m.title()} for m in f.MODES],
        f.ANSWERS: [{f.MARK: "name:" + str(i), f.OK: i != 9, f.TEXT: "checked " + str(i)}
                    for i in (1, 2, 9)]})
    return data


def reading(v, how=f.TIMED):
    return {f.V: v, f.HOW: how}


def sample(speed=100, ms=50, how=f.TIMED, counts=True, role="later"):
    data = {f.DECODE: reading(speed, how)}
    if ms is not None:
        data[f.TOTAL] = reading(ms)
    return {f.ROLE: role, f.COUNTS: counts, f.VALUES: data}


def launch(i, rt=1, day=1, rel=1, speed=100, ms=50, col=1, mark=1, **keys):
    date = f"2026-03-{day:02}"
    return {**{k: tag(k, 1) for k in f.BASE}, f.ID: str(i), f.RUNTIME: tag(f.RUNTIME, rt),
            f.START: date + "T01:00:00Z", f.DAY: date, f.SET: date + "-s",
            f.SOURCE: [str(i) + ".json"], f.UNIT: "u", f.SYSTEM: "os", f.PROGRAM: "p",
            f.RELEASE: "v" + str(rel), f.ORDER: [rel] if rel is not None else None,
            f.FILE: {f.MARK: "name:" + str(mark), f.NAME: str(mark), f.PUBLIC: True,
                     f.BITS: str(col)}, f.SETTINGS: {}, f.CONDITIONS: {f.BITS: str(col)},
            f.NOTES: [], f.CONTEXT: 1024, f.DRAFT: None, "purpose":"run", "command":"go", f.PASSES: [sample(speed, ms)], f.BROKEN: None, **keys}


def example(case):
    data, opt = catalog(), {}
    a, b = launch(1), launch(2, rt=2, speed=90, ms=60)
    xs = [a, b]
    if case == "no launches":
        xs = []
    elif case == "one runtime":
        xs = [a]
    elif case == "two directions":
        pass
    elif case == "precise values":
        a[f.PASSES] = [sample(99.9364), sample(99.9472)]
    elif case == "medians":
        a[f.PASSES] = [sample(v) for v in (2, 10, 11, 14, 20)] + [sample(500, counts=False)]
        xs.append(launch(3, speed=51))
    elif case == "timed with estimates":
        a[f.PASSES] = [sample(999, how=f.ESTIMATE), sample(2)]
        xs.append(launch(3, passes=[sample(800, how=f.ESTIMATE)]))
    elif case == "only estimates":
        a[f.PASSES] = [sample(80, how=f.ESTIMATE)]
        a["passes"][0]["values"]["decode_tps"].update(low=20, high=120)
    elif case == "derive total":
        p = sample(4, None)
        p.update({f.REPLY: 5, f.VALUES: {**p[f.VALUES], f.TTFT: reading(7, f.ESTIMATE)}})
        a[f.PASSES] = [p]
    elif case == "complete before newer":
        data[f.MACHINES][0]["complete"] = {"*":{"launches":2}}
        xs += [launch(3), launch(4, day=2, rel=9, ms=10)]
    elif case == "count passes":
        data[f.MACHINES][0]["complete"] = {"*":{"passes":2}}
        b[f.PASSES].append(sample(43, counts=False))
        a[f.PASSES].append(sample(44))
    elif case == "build fallback":
        xs = [launch(1, rel=None), b]
    elif case == "build loses":
        xs.append(launch(3, day=3, rel=None, ms=1))
    elif case == "older release faster":
        xs.append(launch(3, day=2, rel=2, ms=150, speed=80))
    elif case == "older set faster":
        xs.append(launch(3, day=2, ms=100, speed=80))
    elif case == "variant after set":
        xs.extend([launch(3, day=2, ms=100), launch(4, day=1, ms=80, mark=2)])
    elif case == "missing times":
        xs = [launch(1, ms=None), launch(2, rt=2, ms=None)]
    elif case == "tie by mark":
        xs.append(launch(3, mark=2))
    elif case == "shared day":
        xs.extend([launch(3, day=3), launch(4, day=2, rt=2), launch(5, day=2, rt=3)])
    elif case == "reasons":
        b[f.MODEL] = tag(f.MODEL, 3)
        data[f.REASONS] = [{**{k: a[k] for k in (f.MACHINE, f.PROCESSOR)},
                            f.RUNTIME: b[f.RUNTIME], f.TEXT: "General"},
                           {**{k: a[k] for k in (f.MACHINE, f.PROCESSOR, f.MODEL)},
                            f.RUNTIME: b[f.RUNTIME], f.TEXT: "Specific"}]
    elif case == "broken reason":
        b[f.MODEL] = tag(f.MODEL, 3)
        xs.append(launch(3, rt=2, broken="Stopped."))
    elif case in ("private", "inside"):
        data[f.MACHINES][0][f.PUBLIC] = False
        opt["inside"] = case == "inside"
    elif case == "usual and apart":
        a[f.CONDITIONS].update(flag=False, tone="warm")
        b[f.CONDITIONS].update(tone="cool")
        a[f.PASSES][0][f.ROLE] = "first"
        b[f.NOTES] = ["Heat rose."]
    elif case == "new column":
        a[f.CONDITIONS].update(extra=8)
        b[f.CONDITIONS].update(extra=8)
    elif case == "new ids":
        for k in f.BASE + (f.RUNTIME,):
            a[k] = tag(k, 7)
        a[f.PASSES][0][f.VALUES]["novel"] = reading(8)
    elif case == "settings and units":
        xs.extend([launch(3, settings={"x": 1}), launch(4, unit="y"), launch(5, system="old"),
                   launch(6, program="other"), launch(7, settings={"x": True})])
    elif case == "across bits":
        xs = [a, launch(2, rt=2, col=2)]
        opt["across"] = ["bits"]
    elif case == "different days":
        xs = [a, launch(2, rt=2, day=2)]
        data["views"][0]["apart"] = ["day"]
    elif case == "widths":
        b[f.PASSES] = [sample(100, ms=60)]
        a[f.PASSES] = [sample(110, ms=50)]
        data[f.WIDTHS] = [{f.MACHINE: "*", f.PROCESSOR: "*", f.MEASURE: "*", f.PERCENT: 40},
                          {f.MACHINE: a[f.MACHINE], f.PROCESSOR: "*", f.MEASURE: f.DECODE, f.PERCENT: 10},
                          {f.MACHINE: a[f.MACHINE], f.PROCESSOR: a[f.PROCESSOR],
                           f.MEASURE: f.TOTAL, f.PERCENT: 1}]
    elif case == "per measure":
        xs.append(launch(3, mark=2, day=2, speed=200, ms=300))
        opt["fastest_by"] = "measure"
    elif case == "unchecked":
        xs = [launch(1, mark=9), b]
        b[f.FILE][f.PUBLIC] = False
        xs.append(launch(3, mark=1, ms=100))
    elif case == "forbid across":
        b["conditions"]["bits"] = "2"
    elif case == "multi source":
        a[f.SOURCE].append("second.json")
    elif case == "missing field":
        del a[f.PROCESSOR]
    elif case == "across days open":
        xs.extend([launch(3, col=2, day=2), launch(4, col=2, rt=2, day=2)])
    elif case == "empty passes":
        a[f.PASSES] = []
    elif case == "unknown usual":
        b[f.CONDITIONS]["flag"] = 0
    elif case == "offset ordering":
        a[f.START] = a[f.DAY] + "T09:00:00+03:00"
        xs.append(launch(3, start=a[f.DAY]+"T07:00:00Z", set="a", ms=100))
    else:
        raise AssertionError(case)
    return xs, data, opt


CASES = ("no launches|one runtime|two directions|precise values|medians|timed with estimates|only estimates|"
         "derive total|complete before newer|count passes|build fallback|build loses|"
         "older release faster|older set faster|variant after set|missing times|tie by mark|shared day|reasons|"
         "broken reason|private|inside|usual and apart|new column|new ids|settings and units|"
         "across bits|different days|widths|per measure|unchecked|multi source|missing field|"
         "across days open|empty passes|unknown usual|offset ordering").split("|")


def number(view, lid=1):
    return next(int(k) for k, n in view[f.NUMBERS].items() if str(lid) in n[f.LAUNCHES])


def cell(view, rt=1, row=0):
    return view[f.ROWS][row][f.CELLS][tag(f.RUNTIME, rt)]


def shown(view, mode=f.NEWEST, m=f.DECODE, rt=1):
    return cell(view, rt)[f.SHOW][mode].get(m)


class RightFiles(unittest.TestCase):
    def verify(self, case):
        xs, lists, opt = example(case)
        docs = stand_in.produce(xs, lists, opt)
        before = json.dumps(docs)
        self.assertEqual([], plain.faults(xs, lists, *docs, opt))
        self.assertEqual([], table.faults(xs[::-1], lists, *docs, opt))
        self.assertEqual(before, json.dumps(docs))
        self.assertEqual(before, json.dumps(stand_in.produce(xs[::-1], lists, opt)))

    def test_arithmetic(self):
        def values(case):
            view = stand_in.produce(*example(case))[0]
            return view[f.NUMBERS][str(number(view))][f.VALUES]
        self.assertEqual(values("medians")[f.DECODE], {f.V: 31, f.LOW: 11, f.HIGH: 51, f.HOW: f.TIMED, "runs":2, "passes":6})
        self.assertEqual(values("timed with estimates")[f.DECODE][f.V], 650.25)
        self.assertEqual(values("derive total")[f.TOTAL], {f.V: 1007, f.LOW: None, f.HIGH: None,
                                                           f.HOW: f.ESTIMATE, "runs":1, "passes":1, "made":True})

    def test_witnesses(self):
        for case, newest, fast in (("complete before newer", 1, 1), ("older set faster", 3, 3),
                                   ("variant after set", 4, 4), ("tie by mark", 1, 1),
                                   ("offset ordering", 3, 3), ("build loses", 1, 1)):
            view = stand_in.produce(*example(case))[0]
            self.assertEqual(shown(view), number(view, newest), case)
            self.assertEqual(shown(view, f.FASTEST), number(view, fast), case)
        view = stand_in.produce(*example("per measure"))[0]
        self.assertEqual(shown(view, f.FASTEST), number(view, 3))
        self.assertEqual(shown(view, f.FASTEST, f.TOTAL), number(view))
        view = stand_in.produce(*example("shared day"))[0]
        self.assertIsNone(shown(view, f.DAY))
        self.assertEqual(view[f.ROWS][0]["coverage"], {"day":[2,3]})
        self.assertEqual(shown(view, f.DAY, rt=2), number(view, 4))

    def test_eligibility(self):
        view, pairs, _ = stand_in.produce(*example("widths"))
        self.assertEqual({(p[f.MEASURE], p[f.ORDER]) for p in pairs}, {(f.DECODE, "same"), (f.TOTAL, "b")})
        self.assertEqual(cell(view, 2)[f.BEST][f.NEWEST], [f.DECODE])
        view, pairs, _ = stand_in.produce(*example("across bits"))
        self.assertEqual(cell(view)[f.BEST][f.NEWEST], [f.DECODE, f.TOTAL])
        self.assertTrue(pairs and all(p[f.MAY] and p[f.ORDER] == "same" for p in pairs if p["view"] != "day"))
        view = stand_in.produce(*example("different days"))[0]
        self.assertNotIn("newest",cell(view)[f.BEST])
        view = stand_in.produce(*example("settings and units"))[0]
        self.assertEqual(len(view[f.NUMBERS]), 7)


for name in CASES:
    setattr(RightFiles, "test_valid_" + name.replace(" ", "_"), lambda self, c=name: self.verify(c))


class Publication:
    def __init__(self, case):
        self.xs, self.data, self.opt = example(case)
        self.docs = copy.deepcopy(stand_in.produce(self.xs, self.data, self.opt))
        self.view, self.pairs, self.inputs = self.docs
        self.row = self.view[f.ROWS][0]
        self.c = cell(self.view)
        self.other = cell(self.view, 2) if tag(f.RUNTIME, 2) in self.row[f.CELLS] else None
        self.i = number(self.view)
        self.numbers = self.view[f.NUMBERS]
        self.n = self.numbers[str(self.i)]
        self.v = self.n[f.VALUES][f.DECODE]

    def problems(self, check=table.faults):
        return [e["text"] if isinstance(e, dict) else e for e in check(self.xs, self.data, *self.docs, self.opt)]

    def replace(self, mode, lid, metric=f.DECODE):
        self.c[f.SHOW][mode][metric] = number(self.view, lid)

    def swap(self, field):
        self.c[field], self.other[field] = self.other[field], self.c[field]

    def switch_input(self, lid, to):
        entry = next(x for x in self.inputs if x[f.SOURCE] == str(lid)+".json")
        entry[f.TO] = [number(self.view, to)]


# Each test starts from fresh, independently checked files. Require a specific
# diagnostic, never a parser exception or merely a nonempty error list.
MUTATIONS = []


def plant(title, edit, message, case="two directions", local=True, invariant=False):
    MUTATIONS.append((title, edit, message, case, local, invariant))


plant("percent", lambda p: p.v.update(v=p.v[f.V]*1.01), "outside", invariant=True)
plant("rounded", lambda p: p.v.update(v=round(p.v[f.V], 2)), "launches give", "precise values")
plant("mean_of_passes", lambda p: p.v.update(v=34.4), "launches give", "medians")
plant("low", lambda p: p.v.update(low=5), "shows low")
plant("high", lambda p: p.v.update(high=201), "shows high")
plant("outside", lambda p: p.v.update(low=200), "outside", invariant=True)
plant("nan", lambda p: p.v.update(v=float("nan")), "finite", invariant=True)
plant("boolean_value", lambda p: p.v.update(v=True), "finite")
plant("estimate_as_timed", lambda p: p.v.pop(f.HOW), "shows how", "only estimates")
plant("timed_as_estimate", lambda p: p.v.update(how=f.ESTIMATE), "shows how")
plant("wrong_total", lambda p: p.n[f.VALUES][f.TOTAL].update(v=1257), "launches give", "derive total")
plant("forgot_measure", lambda p: p.n[f.VALUES].pop(f.DECODE), "shows measures")
plant("made_up_measure", lambda p: p.n[f.VALUES].update(other=p.v), "shows measures")
plant("wrong_runs", lambda p: p.n.update(runs=2), "shows runs")
plant("wrong_pass_count", lambda p: p.n.update(passes=8), "shows passes")
plant("incomplete_flag", lambda p: p.n.update(complete=False), "shows complete")
plant("settings", lambda p: p.n.update(settings={"x": 1}), "shows settings")
plant("file", lambda p: p.n[f.FILE].update(mark="wrong"), "file mark")
plant("release", lambda p: p.n.update(release="later"), "shows release")
plant("session", lambda p: p.n.update(session="other"), "shows session")
plant("program", lambda p: p.n.update(program="other"), "shows program")
plant("unit", lambda p: p.n.update(unit="other"), "shows unit")
plant("system", lambda p: p.n.update(system="other"), "shows system")
plant("answers", lambda p: p.n.update(answers="ok"), "shows answers")
plant("wrong_source", lambda p: p.n.update(source="2.json"), "shows source")
plant("wrong_launches", lambda p: p.n[f.LAUNCHES].append("2"), "wrong launches")
plant("swapped_runtimes", lambda p: p.swap(f.ALL), "different runtime", invariant=True)
plant("wrong_row", lambda p: cell(p.view, 1, 1)[f.ALL].append(p.i), "shows all", "across days open")
plant("duplicate_number", lambda p: p.c[f.ALL].append(p.i), "occurs 2 times", invariant=True)
plant("unplaced_number", lambda p: p.c[f.ALL].clear(), "occurs 0 times", invariant=True)
plant("absent_number", lambda p: p.numbers.pop(str(p.i)), "is missing for launch")
plant("invented_number", lambda p: p.numbers.update({"912": p.n}), "a launch group", local=False, invariant=True)
plant("missing_row", lambda p: p.view[f.ROWS].pop(), "rows in list order")
plant("extra_row", lambda p: p.view[f.ROWS].append(p.row), "occurs twice",local=False)
plant("row_sort", lambda p: p.view[f.ROWS].reverse(), "in list order", "across days open")
plant("missing_cell", lambda p: p.row[f.CELLS].pop(tag(f.RUNTIME, 2)), "shows runtimes", "reasons")
plant("extra_cell", lambda p: p.row[f.CELLS].update(extra=p.c), "shows runtimes")
plant("all_order", lambda p: p.c[f.ALL].reverse(), "after older", "older set faster")
plant("lost_launch_claim", lambda p: p.n[f.LAUNCHES].clear(), "wrong launches", invariant=True)
plant("dropped_source_field", lambda p: p.n.pop(f.SOURCE), "shows source")
plant("lost_launch", lambda p: p.inputs.pop(0), "expected once in inputs", local=False, invariant=True)
plant("lost_source", lambda p: p.inputs.pop(1), "expected once in inputs", "multi source", False, True)
plant("duplicate_source", lambda p: p.inputs.append(p.inputs[0]), "expected once in inputs", local=False, invariant=True)
plant("two_numbers", lambda p: p.inputs[0][f.TO].append(number(p.view, 2)), "exactly one", invariant=True)
plant("mixed_releases", lambda p: p.switch_input(4, 1), "mixes different", "complete before newer", invariant=True)
plant("mixed_settings", lambda p: p.switch_input(3, 1), "mixes different", "settings and units", invariant=True)
plant("mixed_unit", lambda p: p.switch_input(4, 1), "mixes different", "settings and units", invariant=True)
plant("mixed_system", lambda p: p.switch_input(5, 1), "mixes different", "settings and units", invariant=True)
plant("mixed_program", lambda p: p.switch_input(6, 1), "mixes different", "settings and units", invariant=True)
plant("mixed_file", lambda p: p.switch_input(3, 1), "mixes different", "tie by mark", invariant=True)
plant("split_sources", lambda p: p.inputs[1].update(to=[number(p.view, 2)]), "2 destinations", "multi source", invariant=True)
plant("wrong_record", lambda p: p.inputs[0].update(record="2"), "wrong launch", invariant=True)
plant("wrong_destination", lambda p: p.inputs[0].update(went=f.LEFT), "exactly one", invariant=True)
plant("lost_broken", lambda p: p.view[f.LEFT_OUT].clear(), "left out count", "broken reason", False)
plant("bad_exclusion", lambda p: p.inputs[-1].update(why="bad"), "must be left out", "broken reason", False)
plant("hidden_complete", lambda p: p.replace(f.NEWEST, 4), "selection", "complete before newer")
plant("old_release", lambda p: p.replace(f.NEWEST, 1), "selection", "older release faster")
plant("older_set", lambda p: p.replace(f.NEWEST, 1), "selection", "older set faster")
plant("wrong_variant", lambda p: p.replace(f.NEWEST, 3), "selection", "variant after set")
plant("wrong_tie", lambda p: p.replace(f.NEWEST, 3), "selection", "tie by mark")
plant("slower", lambda p: p.replace(f.FASTEST, 1), "selection", "older set faster")
plant("unchecked_file", lambda p: p.replace(f.FASTEST, 1), "selection", "unchecked")
plant("measure_mode", lambda p: p.replace(f.FASTEST, 1), "selection", "per measure")
plant("mixed_fastest", lambda p: p.replace(f.FASTEST, 1, f.TOTAL), "selection", "older set faster")
plant("older_day", lambda p: p.row.update(day="2026-03-01"), "newest shared day", "shared day")
plant("two_days", lambda p: p.replace(f.DAY, 3), "different day", "older set faster", invariant=True)
plant("k_of_n", lambda p: p.row.update(coverage={"day":[3,3]}), "coverage", "shared day")
plant("without_sentence", lambda p: p.c[f.WHY].clear(), "lacks a sentence", "one runtime", invariant=True)
plant("wrong_reason", lambda p: p.other[f.WHY].update(newest="General"), "Specific", "reasons")
plant("lost_run_note", lambda p: p.other[f.BESIDE].clear(), "1 of 2 runs", "complete before newer")
plant("invented_first_pass", lambda p: p.c[f.BESIDE].update(newest=["first pass"]), "beside", "usual and apart")
plant("lost_note", lambda p: p.numbers[str(number(p.view,2))].pop("notes"), "Heat rose", "usual and apart")
plant("lost_build", lambda p: p.c[f.BESIDE].clear(), "not a release", "build fallback")
plant("lost_value", lambda p: p.c[f.SHOW][f.NEWEST].pop(f.DECODE), "selection")
plant("show_string", lambda p: p.c[f.SHOW][f.NEWEST].update(decode_tps=str(p.i)), "selection")
plant("best_too_many", lambda p: p.other[f.BEST].update(newest=[f.DECODE]), "shows best")
plant("best_too_few", lambda p: p.c[f.BEST].clear(), "shows best")
plant("best_duplicate", lambda p: p.c[f.BEST][f.NEWEST].append(f.TOTAL), "shows best")
plant("best_unlisted", lambda p: p.c[f.BEST].update(day=[f.TOTAL]), "cannot be best", "new column", invariant=True)
plant("estimate_best", lambda p: p.c[f.BEST][f.NEWEST].insert(0, f.DECODE), "shows best", "only estimates")
plant("build_best", lambda p: p.c[f.BEST].clear(), "shows best", "build fallback")
plant("incomplete_best", lambda p: p.other[f.BEST].update(newest=[f.TOTAL]), "shows best", "count passes")
plant("best_across", lambda p: p.c[f.BEST].clear(), "shows best", "across bits")
plant("best_same_day", lambda p: p.c[f.BEST].update(newest=[f.TOTAL]), "shows best", "different days")
plant("width_boundary", lambda p: p.other[f.BEST].clear(), "shows best", "widths")
plant("open_compared", lambda p: p.pairs[0].update(may=True), "shows may", "forbid across")
plant("compared_open", lambda p: p.pairs[0].update(may=False), "shows may")
plant("pair_order", lambda p: p.pairs[0].update(order="a"), "shows order")
plant("pair_reversed", lambda p: p.pairs[0].update(a=p.pairs[0][f.B], b=p.pairs[0][f.A]), "reversed pair")
plant("pair_missing", lambda p: p.pairs.pop(), "missing from pairs")
plant("pair_extra", lambda p: p.pairs.append(p.pairs[0]), "repeats numbers")
plant("pair_row", lambda p: p.pairs[0].update(row="invalid"), "shows row")
plant("pair_why", lambda p: p.pairs[0].update(why="other"), "bit:", "forbid across")
plant("pair_estimate", lambda p: p.pairs[0].update(order="same"), "shows order", "only estimates")
plant("pair_unlisted", lambda p: p.pairs[0].update(why=""), "this column is not", "new column")
plant("unlisted_facts", lambda p: p.view[f.CONDITIONS][-1][f.WHEN].clear(), "shows when", "new column", False)
plant("column_listed", lambda p: p.view[f.CONDITIONS][-1].update(listed=True), "shows listed", "new column", False)
plant("column_extra", lambda p: p.view[f.CONDITIONS].append({f.ID: "extra", f.LABEL: "extra", f.LISTED: False}), "conditions in list order", local=False)
plant("missing_catalog", lambda p: p.view[f.MEASURES].pop(), "measures in list order", local=False)
plant("wrong_label", lambda p: p.view[f.MODELS][0].update(label="wrong"), "shows label", local=False)
plant("wrong_catalog_order", lambda p: p.view[f.RUNTIMES].reverse(), "in list order", local=False)
plant("home_nested", lambda p: p.n.update(extra={"text": "/home/someone/dir"}), "home folder", local=False, invariant=True)
plant("windows_path", lambda p: p.pairs[0].update(extra=r"C:\Users\someone\file"), "home folder", local=False, invariant=True)
plant("serial_field", lambda p: p.inputs[0].update(serialNumber="123456"), "serial number", local=False, invariant=True)
plant("serial_text", lambda p: p.view[f.NOTES].append({f.TEXT: "S/N: abcdef"}), "serial number", local=False, invariant=True)


# Record, row-inventory and pair-set errors can exist even without a cell location.
GLOBAL = {"missing_row","row_sort","two_numbers","wrong_record","wrong_destination","split_sources",
          "pair_reversed","pair_extra"}
class Faults(unittest.TestCase):
    def verify(self, title, edit, message, case, local, invariant):
        p = Publication(case)
        self.assertEqual(p.problems(), [])
        edit(p)
        for check in [table.faults] + ([plain.faults] if invariant else []):
            errors = p.problems(check)
            self.assertFalse(any("Expected well-formed" in x for x in errors), errors)
            hits = [e for e in errors if message in e]
            self.assertTrue(hits, (title, message, errors))
            if local and title not in GLOBAL:
                self.assertTrue(any("Row " in e and "view " in e and "number" in e for e in hits), hits)


for mutation in MUTATIONS:
    setattr(Faults, "test_fault_" + mutation[0], lambda self, args=mutation: self.verify(*args))


class Interface(unittest.TestCase):
    def test_handwritten_page(self):
        # No producer. Exercise consecutive ids, source paths,
        # implicit timed values, a cross-midnight start and null pair reasons.
        xs = [launch(1, rt=2, speed=96), launch(2, speed=100)]
        xs[0][f.START] = "2026-03-02T00:04:05+01:00"
        data = catalog()
        view = {k: copy.deepcopy(v) for k, v in data.items() if k in f.INDEX.values()}
        view[f.VIEWS][-1][f.ONE_DAY] = True
        view[f.CONDITIONS] = [{f.ID: c[f.ID], f.LABEL: c[f.LABEL],"listed":True} for c in data[f.COLUMNS]]
        row = {k: xs[0][k] for k in f.BASE}
        # The address of a row is the hash of what it holds, written out here by hand.
        held = '["ma1","pr1","mo1","ta1",[["bits","1"]]]'
        result = "r" + hashlib.sha256(held.encode()).hexdigest()[:10]
        # 96 beside 100 is 4 percent behind, and the two whole times are the same.
        apart = {mode: {f.DECODE: {"pct": -4.0, "to": 2}, f.TOTAL: {"pct": 0.0, "to": 2}} for mode in f.MODES}
        row.update({f.ID: result, f.CONDITION: data[f.COLUMNS][0][f.ID], f.CELLS: {}, "gap": {"all": apart, "ru2~ru1": apart},
                    f.DAY: "2026-03-01", "coverage": {f.DAY: [2,2]}})
        view["compares"] = [dict(id="all",label="All runtimes"),
                            dict(id="ru2~ru1",label="Runtime 2 and Runtime 1",runtimes=["ru2","ru1"])]
        view.update({f.CONTRACT: 3, f.MADE: {f.AT: "2026-04-01T00:00:00Z", f.SOURCE: "", f.LINK: ""},
                     f.NUMBERS: {}, f.ROWS: [row], f.LEFT_OUT: [], f.NOTES: []})
        inputs = []
        for x, i, rate in zip(xs, [1, 2], [96, 100]):
            inputs.append({f.SOURCE: x[f.SOURCE][0], f.RECORD: None, f.WENT: f.NUMBER,
                           f.TO: [i], f.WHY: None})
            view[f.NUMBERS][str(i)] = {
                f.RUNTIME: x[f.RUNTIME], f.RELEASE: "v1", f.RUNS: 1, f.DAY: "2026-03-01",
                f.SESSION: "2026-03-01-s", f.ANSWERS: "checked 1",
                f.FILE: {f.NAME: "1", f.MARK: "name:1", f.BITS: "1"},
                f.SOURCE: x[f.SOURCE][0],
                f.VALUES: {m: {f.V: value, f.LOW: value, f.HIGH: value,"runs":1,"passes":1}
                           for m, value in ((f.DECODE, rate), (f.TOTAL, 50))}}
            row[f.CELLS][x[f.RUNTIME]] = {
                f.ALL: [i], "history":[i],
                "best_in":{"ru2~ru1":{mode:[f.DECODE,f.TOTAL] for mode in f.MODES}}, f.SHOW: {mode: {f.DECODE: i, f.TOTAL: i} for mode in f.MODES},
                f.BEST: {mode: [f.DECODE, f.TOTAL] for mode in f.MODES}}
            view["numbers"][str(i)].update(program="p", unit="u",system="os",context=1024,
                 watch=dict(launches=[dict(id=x["id"],start=x["start"],values={f.DECODE:rate,f.TOTAL:50})],
                            order=[1],way={},out={},prompt_tokens=None,reply_tokens=None,
                            complete={f.DECODE:True,f.TOTAL:True}),
                 passes=1, checked=True, order=[1], conditions={"bits":"1"},command="go",purpose="run",records=1)
        pairs = [{f.A: 1, f.B: 2, f.MAY: True, f.WHY: None, f.ORDER: "same", "factor": 1, "by": [],
                  "width": 5, "width_key": "ma1/*/*/*", f.ROW: result, f.MEASURE: m, f.VIEW: v}
                 for v in f.MODES for m in (f.DECODE, f.TOTAL)]
        self.assertEqual([], table.faults(xs, data, view, pairs, inputs, {}))

    def test_published_number_order(self):
        p = Publication("two directions")
        # Reflect every id consistently. Only the numbering order is wrong.
        p.view[f.NUMBERS] = {str(3-int(k)): v for k, v in p.numbers.items()}
        for c in p.row[f.CELLS].values():
            c[f.ALL] = [3-i for i in c[f.ALL]]
            c["history"] = [3-i for i in c["history"]]
            for selected in c[f.SHOW].values():
                for m in selected:
                    selected[m] = 3-selected[m]
        for entry in p.inputs:
            entry[f.TO][0] = 3-entry[f.TO][0]
        for distance in (d for views in p.row["gap"].values() for measures in views.values() for d in measures.values()):
            distance["to"] = 3-distance["to"]
        for pair in p.pairs:
            pair[f.A], pair[f.B] = 3-pair[f.A], 3-pair[f.B]
        issues = p.problems()
        self.assertEqual(1, len(issues), issues)
        self.assertIn("numbered out of", issues[0])

    def test_reported_locations(self):
        p = Publication("two directions")
        p.v[f.V] = 101
        output = " ".join(p.problems())
        for token in ("Row ", "view newest/fastest/day", f"number {p.i}", "101", "100"):
            self.assertIn(token, output)
        p = Publication("complete before newer")
        p.switch_input(4, 1)
        self.assertIn("release", " ".join(p.problems()))

    def test_private_text_not_echoed(self):
        p = Publication("two directions")
        p.n.setdefault(f.SETTINGS,{})["serial_number"] = "privatevalue"
        p.n[f.NOTES] = ["serial number: xyz123", "file:///Users/secretname/private"]
        errors = " ".join(p.problems())
        self.assertIn("serial number",errors)
        self.assertNotIn("xyz123", errors)
        self.assertNotIn("secretname", errors)
        self.assertNotIn("privatevalue", errors)

    def test_extensions_and_wildcard(self):
        p = Publication("reasons")
        p.other[f.WHY] = {"*": "Specific"}
        p.n["extension"] = {"nested": "public"}
        p.inputs.append({f.SOURCE: "bad.json", f.RECORD: None, f.WENT: "unreadable",
                         f.TO: [], f.WHY: "Unreadable JSON"})
        self.assertEqual([], p.problems())

    def test_malformed_branches(self):
        p = Publication("two directions")
        p.c[f.SHOW] = {f.NEWEST: []}
        p.n[f.VALUES] = None
        p.view[f.MODELS][0][f.ID] = []
        p.pairs[0][f.ORDER] = "open"
        errors = " ".join(p.problems())
        for message in ("wrong form", "values object", "text id", "shows order"):
            self.assertIn(message, errors)
        self.assertNotIn("Cannot read", errors)

    def test_made_argument(self):
        p = Publication("two directions")
        p.opt[f.AT] = "2026-01-01T00:00:00Z"
        self.assertIn("publication time", p.problems()[0])

    def test_cli(self):
        p = Publication("two directions")
        with TemporaryDirectory(dir=ROOT) as tmp:
            root = Path(tmp)
            lists = root / "lists"
            lists.mkdir()
            for key, seq in p.data.items():
                (lists / (key + ".jsonl")).write_text("".join(json.dumps(x)+"\n" for x in seq))
            (root / "launches").write_text("".join(json.dumps(x)+"\n" for x in p.xs))
            args = [sys.executable, "-B", "check/table.py", "--lists", str(lists), "--launches", str(root / "launches")]
            for name, obj in zip(("view", "pairs", "inputs"), p.docs):
                (root / name).write_text(json.dumps(obj))
                args.extend(["--" + name, str(root / name)])
            good = subprocess.run(args, cwd=ROOT, text=True, capture_output=True)
            self.assertEqual((good.returncode, good.stdout, good.stderr), (0, "", ""))
            p.v[f.V] = 101
            (root / "view").write_text(json.dumps(p.view))
            bad = subprocess.run(args, cwd=ROOT, text=True, capture_output=True)
            self.assertEqual((bad.returncode, bad.stderr), (1, ""))
            self.assertIn("launches give 100", bad.stdout)

    def test_duplicate_definition(self):
        p = Publication("two directions")
        p.data[f.MODELS].append(p.data[f.MODELS][0])
        self.assertIn(tag(f.MODEL, 1), p.problems()[0])

    def test_multiple_discrepancies(self):
        p = Publication("two directions")
        p.v[f.V] = 1000
        p.pairs.pop()
        p.c[f.BEST].clear()
        p.inputs.pop()
        output = "\n".join(p.problems())
        for what in ("launches give", "missing from pairs", "shows best", "expected once in inputs"):
            self.assertIn(what, output)


if __name__ == "__main__":
    unittest.main()
