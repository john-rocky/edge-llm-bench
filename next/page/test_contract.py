"""Run with python3 -m unittest page.test_contract or from the page folder."""

import hashlib
import io
import json
import re
import runpy
import subprocess
import sys
import time
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __package__:
    from .contract import faults, read
else:
    from contract import faults, read


PAGE = Path(__file__).resolve().parent
SAMPLES = PAGE / "samples"
LARGE = SAMPLES / "11-large.py"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


BROKEN = {
    "01-duplicate": "models[1]: duplicate id qwen3-4b, first listed at models[0]",
    "02-orphan": "numbers[2]: no cell names this number in all",
    "03-runtime": "rows[0] (qwen3-4b, 4bit), runtime quartz-next.all[0]: number 1 belongs to runtime mlx",
    "04-order": "rows[0] (qwen3-4b, 4bit), runtime mlx.all[1]: number 1 is newer than the preceding number, put newest first",
    "05-day": "rows[0] (qwen3-4b, 4bit), runtime llama-cpp, view day: decode_tps names number 2 from 2026-12-23, but the row's day is 2026-12-27",
    "06-value": "rows[0] (qwen3-4b, 4bit), runtime llama-cpp, view fastest: energy_j names number 2, which has no value for it",
    "07-gap": "rows[0] (qwen3-4b, 4bit), runtime quartz-next, view newest: decode_tps has neither a shown number nor a reason in why",
    "08-range": "numbers[1].values.decode_tps: v lies outside the range from low to high",
    "09-compares": "compares: expected a list",
    "10-compare-entry": "compares[0]: expected an object",
    "11-compare-id": "compares[1]: id must be a nonempty string",
    "12-compare-duplicate": "compares[1]: duplicate id all, first listed at compares[0]",
    "13-compare-label": "compares[1].label: expected nonempty text",
    "14-compare-first": "compares[0].runtimes: the first comparison must name no runtimes",
    "15-compare-size": "compares[1].runtimes: expected a list of at least two runtimes",
    "16-compare-runtime": "compares[1].runtimes[0]: missing is not listed in runtimes",
    "17-compare-repeat": "compares[1].runtimes[1]: mlx is listed twice",
    "18-best-in": "rows[0] (qwen3-4b, 4bit), runtime mlx.best_in: expected an object",
    "19-best-compare": "rows[0] (qwen3-4b, 4bit), runtime mlx.best_in.missing: missing is not listed in compares",
    "20-best-first": "rows[0] (qwen3-4b, 4bit), runtime mlx.best_in.all: use best for the first comparison",
    "21-best-runtime": "rows[0] (qwen3-4b, 4bit), runtime mlx.best_in.other: comparison does not include runtime mlx",
    "22-best-views": "rows[0] (qwen3-4b, 4bit), runtime mlx.best_in.pair: expected an object",
    "23-best-view": "rows[0] (qwen3-4b, 4bit), runtime mlx, view missing.best_in.pair: missing is not listed in views",
    "24-best-list": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best_in.pair: expected a list",
    "25-best-measure": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best_in.pair[0]: missing is not listed in measures",
    "26-best-repeat": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best_in.pair[1]: decode_tps is listed twice",
    "27-best-unshown": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best_in.pair[0]: ttft_ms has no shown number",
    "28-history": "rows[0] (qwen3-4b, 4bit), runtime mlx.history: expected a list",
    "29-history-integer": "rows[0] (qwen3-4b, 4bit), runtime mlx.history[0]: expected an integer number id",
    "30-history-outside": "rows[0] (qwen3-4b, 4bit), runtime mlx.history[0]: number 2 is outside all",
    "31-history-repeat": "rows[0] (qwen3-4b, 4bit), runtime mlx.history[1]: number 1 is listed twice",
    "33-history-release": "rows[0] (qwen3-4b, 4bit), runtime mlx.history[1]: release 2.6 is listed twice",
    "34-open": "rows[0] (qwen3-4b, 4bit).open: expected an object",
    "35-open-view": "rows[0] (qwen3-4b, 4bit).open.missing: missing is not listed in views",
    "36-open-list": "rows[0] (qwen3-4b, 4bit).open.newest: expected a list",
    "37-open-text": "rows[0] (qwen3-4b, 4bit).open.newest[0]: expected nonempty text",
    "38-no-day": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.show: cannot show numbers without a row day",
    "39-changes": "changes: expected a list",
    "40-change-entry": "changes[0]: expected an object",
    "41-change-row": "changes[0].row: missing is not listed in rows",
    "42-change-runtime": "changes[0].runtime: missing is not listed in runtimes",
    "43-change-cell": "changes[0].runtime: row r1 has no cell for llama-cpp",
    "44-change-measure": "changes[0].measure: missing is not listed in measures",
    "45-change-integer": "changes[0].from: expected an integer number id",
    "46-change-from": "changes[0].from: number 3 is outside the cell's all",
    "47-change-to": "changes[0].to: number 3 is outside the cell's all",
    "48-change-way": "changes[0].way: expected slower or faster",
    "49-change-percent": "changes[0].percent: expected a finite number above zero",
    "50-change-from-value": "changes[0].from: number 2 has no value for ttft_ms",
    "51-change-to-value": "changes[0].to: number 1 has no value for ttft_ms",
    "52-listed": "conditions[0].listed: expected true or false",
    "53-title": "title: expected text",
    "54-legend": "legend: expected text",
    "55-left-machine": "left_out[0].machine: missing is not listed in machines",
    "56-left-processor": "left_out[0].processor: missing is not listed in processors",
    "57-left-task": "left_out[0].task: missing is not listed in tasks",
    "58-left-model": "left_out[0].model: missing is not listed in models",
    "59-left-launches": "left_out[0].launches: expected a nonnegative integer",
    "60-draft": "numbers[1].draft: expected text, an object or null",
    "61-draft-name": "numbers[1].draft.name: expected text",
    "62-draft-link": "numbers[1].draft.link: expected an HTTPS URL or an empty string",
    "63-sources": "numbers[1].sources: expected a list",
    "64-sources-link": "numbers[1].sources[0]: expected an HTTPS URL",
    "65-known": "numbers[1].known: expected an object",
    "66-known-text": "numbers[1].known.draft: expected nonempty text",
    "67-together": "together: expected a list",
    "68-together-entry": "together[0]: expected an object",
    "69-together-id": "together[0]: id must be a nonempty string",
    "70-together-duplicate": "together[1]: duplicate id speed, first listed at together[0]",
    "71-together-collision": "together[0].id: decode_tps is already a measure id",
    "72-together-label": "together[0].label: expected nonempty text",
    "73-together-list": "together[0].measures: expected a list of at least two measures",
    "74-together-size": "together[0].measures: expected a list of at least two measures",
    "75-together-measure": "together[0].measures[1]: missing is not listed in measures",
    "76-together-repeat": "together[0].measures[1]: decode_tps is listed twice",
    "77-differs": "differs: expected a list",
    "78-differs-entry": "differs[0]: expected an object",
    "79-differs-text": "differs[0].text: expected nonempty text",
    "80-differs-row": "differs[0].row: missing is not listed in rows",
    "81-differs-runtime": "differs[0].runtime: missing is not listed in runtimes",
    "82-differs-measure": "differs[0].measure: missing is not listed in measures",
    "83-differs-view": "differs[0].view: missing is not listed in views",
    "84-differs-cell": "differs[0].runtime: row r1 has no cell for llama-cpp",
    "85-day-form": "rows[0] (qwen3-4b, 4bit).day: expected a real date in YYYY-MM-DD form",
    "86-day-view": "rows[0] (qwen3-4b, 4bit).day.missing: missing is not listed in views",
    "87-day-ordinary": "rows[0] (qwen3-4b, 4bit).day.newest: newest is not a one_day view",
    "88-day-date": "rows[0] (qwen3-4b, 4bit).day.newest: expected a real date in YYYY-MM-DD form",
    "89-day-absent": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.show: cannot show numbers without a row day",
    "90-day-mismatch": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest: decode_tps names number 1 from 2026-12-27, but the row's day is 2026-12-26",
    "91-coverage": "rows[0] (qwen3-4b, 4bit).coverage: expected an object",
    "92-coverage-view": "rows[0] (qwen3-4b, 4bit).coverage.missing: missing is not listed in views",
    "93-coverage-ordinary": "rows[0] (qwen3-4b, 4bit).coverage.newest: newest is not a one_day view",
    "94-coverage-list": "rows[0] (qwen3-4b, 4bit).coverage.newest: expected a list of two counts",
    "95-coverage-size": "rows[0] (qwen3-4b, 4bit).coverage.newest: expected a list of two counts",
    "96-coverage-integer": "rows[0] (qwen3-4b, 4bit).coverage.newest: expected two nonnegative integers",
    "97-coverage-negative": "rows[0] (qwen3-4b, 4bit).coverage.newest: expected two nonnegative integers",
    "98-coverage-order": "rows[0] (qwen3-4b, 4bit).coverage.newest: the first count exceeds the second",
    "99-why-form": "rows[0] (qwen3-4b, 4bit), runtime mlx.why.newest: expected a nonempty explanation",
    "100-why-measure": "rows[0] (qwen3-4b, 4bit), runtime mlx.why.newest.missing: missing is not listed in measures",
    "101-why-text": "rows[0] (qwen3-4b, 4bit), runtime mlx.why.newest.decode_tps: expected a nonempty explanation",
    "102-why-fallback": "rows[0] (qwen3-4b, 4bit), runtime mlx.why.*.decode_tps: expected a nonempty explanation",
    "103-why-gap": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest: prefill_tps has neither a shown number nor a reason in why",
    "105-range-lower": "numbers[1].values.decode_tps: v lies outside the range from low to high",
    "106-range-upper": "numbers[1].values.decode_tps: v lies outside the range from low to high",
    "107-number-source": "numbers[1].source: expected nonempty text",
    "108-left-source": "left_out[0].source: expected nonempty text",
    "109-command": "numbers[1].command: expected text",
    "110-words": "numbers[1].words: expected a list",
    "111-words-text": "numbers[1].words[1]: expected nonempty text",
    "112-links": "links: expected a list",
    "113-links-label": "links[0].label: expected nonempty text",
    "114-links-address": "links[0].link: expected an HTTPS URL",
    "115-measure-between": "measures[1]: between must be true or false",
    "117-runtime-listed": "runtimes[1].listed: expected true or false",
    "118-unlisted-runtime-best": "rows[0] (qwen3-4b, 4bit), runtime new-engine: a runtime that is compared with nothing has a best number",
    "119-distance-percent": "rows[0] (qwen3-4b, 4bit).gap.all.newest.decode_tps: the two numbers give -20, not -12.5",
    "120-distance-own": "rows[0] (qwen3-4b, 4bit).gap.all.newest.decode_tps: number 1 is of no other runtime of this comparison",
    "121-distance-line": "rows[0] (qwen3-4b, 4bit).gap.all.newest.decode_tps: number 6 stands in no line that this one is compared with",
    "122-distance-missing": "rows[1] (qwen3-4b, 8bit).gap.all.newest.ttft_ms: litert-lm shows no number here",
    "123-distance-between": "rows[0] (qwen3-4b, 4bit).gap.all.newest.peak_mb: this measure has no order between two runtimes",
    "124-distance-trial": "rows[2] (qwen3-4b, trial).gap.all.newest.decode_tps: a distance where nothing is compared",
    "125-runtime-star": "runtimes[3]: id * is reserved for sorting by the distance",
    "126-unordered-count": "unordered[0]: numbers and of must be whole numbers, numbers above 0 and not above of",
    "127-unordered-twice": "unordered[1].runtime: mlx is listed twice",
    "128-change-variant": "changes[0].variant: expected nonempty text",
    "129-change-shown": "changes[0].shown: expected true or false",
    "130-note-table": "notes[1].table: expected kind, a list of texts, and one_day, true or false, or machine, a list of texts, with or without these",
    "131-under-nothing": "conditions[1].under: expected the id of another condition, one without under",
    "132-under-twice": "conditions[2].under: expected the id of another condition, one without under",
    "133-head-form": "rows[0] (qwen3-4b, 4bit), runtime llama.cpp.beside.newest[0].head: expected true or false",
    "134-word-measure": "rows[0] (qwen3-4b, 4bit), runtime litert-lm.beside.newest[0].measure: expected a nonempty string id from measures",
    "135-details-form": "rows[2] (qwen3-4b, trial), runtime litert-lm.beside.newest[0].details: expected true or false",
    "136-two-places": "rows[2] (qwen3-4b, trial), runtime litert-lm.beside.newest[0].details: a word stands in the head or in the details, not in both",
    "137-estimate-ends": "numbers[1].values.decode_tps: low is greater than high",
    "138-short-alone": "rows[0] (qwen3-4b, 4bit), runtime litert-lm.beside.newest[3].short: only a word of the head has a short form",
    "139-short-unnamed": "rows[0] (qwen3-4b, 4bit), runtime litert-lm.beside.newest[4].short: expected to begin with MLX: , as the text does",
    "140-refused-empty": "rows[0] (qwen3-4b, 4bit).refused.litert-lm~llama.cpp.newest.decode_tps: expected at least one reason",
    "141-refused-distance": "rows[0] (qwen3-4b, 4bit).refused.all.newest.decode_tps: a distance stands here already",
    "142-beside-first": "rows[0] (qwen3-4b, 4bit), runtime mlx.beside_in.all: use beside for the first comparison",
    "143-beside-runtime": "rows[0] (qwen3-4b, 4bit), runtime llama.cpp.beside_in.litert-lm~mlx: comparison does not include runtime llama.cpp",
    "144-refused-twice": "rows[0] (qwen3-4b, 4bit).refused.litert-lm~llama.cpp.newest.decode_tps[1]: said twice",
    "145-refused-no-order": 'rows[0] (qwen3-4b, 4bit).refused.litert-lm~llama.cpp.newest.peak_mb: peak_mb has no order between two runtimes',
    "146-beside-twice": "rows[0] (qwen3-4b, 4bit), runtime mlx.beside_in.litert-lm~mlx.newest[1]: said twice",
    "116-best-between": "rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best[1]: peak_mb has no order between two runtimes",
}


class ComparedTests(unittest.TestCase):
    def setUp(self):
        self.view = load(SAMPLES / "21-folded.json")
        self.ids = [m["id"] for m in self.view["machines"]]
        self.count = dict(of=3, worse=1, better=0, little=1, open=0, apart=0, alone=1)
        measure = self.view["measures"][0]["id"]
        self.entry = dict(runtime=self.view["runtimes"][0]["id"], release="new",
                          machines=self.ids[:1], measures={measure: self.count})
        self.view["compared"] = [self.entry]

    def assert_fault(self, text):
        self.assertIn(text, "\n".join(faults(self.view)))

    def test_disjoint_releases_per_program(self):
        self.entry["program"] = "one"
        self.view["compared"].extend([dict(self.entry, program="two"),
                                      dict(self.entry, release="old", machines=self.ids[1:])])
        self.assertEqual(faults(self.view), [])
        del self.entry["program"]
        self.view["runtimes"][0]["counted_apart"] = ["one", "two"]
        self.assertEqual(faults(self.view), [])
        self.entry["program"] = "other"
        self.assert_fault("program")

    def test_shared_and_named_releases(self):
        rt = self.view["runtimes"][0]
        rt["counted_apart"] = ["one"]
        note = dict(machine=self.ids[0], processor=self.view["processors"][0]["id"],
                    runtime=rt["id"], release="r1", since="2027-01-02")
        count = dict(runtime=rt["id"], numbers=1, of=2)
        for key, entry in (("compared", self.entry), ("new_releases", note), ("unordered", count)):
            self.view[key] = [entry, dict(entry, program="one")]
            self.assertEqual(faults(self.view), [])
            self.view[key].append(dict(entry))
            self.assert_fault(key + "[2]")
            self.view[key].pop()
        for bad in ("one", [None], ["one", "one"]):
            rt["counted_apart"] = bad
            self.assert_fault("counted_apart")

    def test_machines_on_every_entry(self):
        other = dict(self.entry, runtime=self.view["runtimes"][1]["id"])
        self.view["compared"].append(other)
        del self.entry["machines"]
        self.assert_fault("compared[0].machines")
        self.entry["machines"] = other.pop("machines")
        self.assert_fault("compared[1].machines")

    def test_nonempty_machine_list(self):
        for value in ([], self.ids[0], None, {}, 1):
            with self.subTest(value=value):
                self.entry["machines"] = value
                self.assert_fault("compared[0].machines")

    def test_known_machine_ids(self):
        for value in ("unknown", None, [], {}, 1):
            with self.subTest(value=value):
                self.entry["machines"] = [value]
                self.assert_fault("compared[0].machines")

    def test_machine_once_per_list(self):
        self.entry["machines"] *= 2
        self.assert_fault("compared[0].machines")

    def test_machine_catalog_order(self):
        self.entry["machines"] = self.ids
        self.assertEqual(faults(self.view), [])
        self.entry["machines"] = self.ids[::-1]
        self.assert_fault("compared[0].machines")

    def test_machine_has_one_newest_release(self):
        self.view["compared"].append(dict(self.entry, release="old", machines=self.ids))
        self.assert_fault("compared[1].machines")

    def test_release_once_even_when_machines_differ(self):
        self.view["compared"].append(dict(self.entry, machines=self.ids[1:]))
        self.assert_fault("compared[1].release")

    def test_older_requires_machines_even_at_zero(self):
        del self.entry["machines"]
        self.count["older"] = 0
        self.assert_fault(".older")

    def test_older_is_a_nonnegative_integer(self):
        for value in (-1, 0.5, True, None, "1", []):
            with self.subTest(value=value):
                self.count["older"] = value
                self.assert_fault(".older")

    def test_older_outside_the_six(self):
        self.view["compared"].append(dict(self.entry, release="old", machines=self.ids[1:]))
        self.count["older"] = 10
        self.assertEqual(faults(self.view), [])
        self.count["of"] += 10
        self.assert_fault("the six add up to 3")


class Replacements(unittest.TestCase):
    def setUp(self):
        self.data = load(SAMPLES / "21-folded.json")
        self.data["machines"][0]["behind"] = "pocket"
        self.entry = dict(machine="pocket", at="studio", processor="gpu", task="text-1k", views={
            "newest": {"qwen3-4b": ["mlx"], "reed-1b": ["mlx"]},
            "fastest": {"qwen3-4b": ["mlx"], "reed-1b": ["mlx"], "lark-2b": ["mlx"]}})
        self.data["not_yet"] = [self.entry]

    def test_presence_in_any_condition_and_measure(self):
        data = self.data
        data["rows"].reverse()
        data["rows"][0]["condition"] = "4bit"
        data["measures"].append(dict(data["measures"][0], id="other"))
        for row in data["rows"]:
            for cell in row["cells"].values():
                cell["why"] = {"*": "No number."}
        # The newer machine has only a different measure of another condition.
        data["numbers"]["5"]["values"] = {"other": {"v": 0}}
        data["rows"][0]["cells"]["llama-cpp"]["show"] = {v: {"other": 5} for v in self.entry["views"]}
        self.assertEqual(faults(data), [])

    def test_all_alone_counts_as_measured(self):
        cell = self.data["rows"][-1]["cells"]["llama-cpp"]
        del cell["show"]
        cell["why"] = {"*": "Held."}
        self.assertEqual(faults(self.data), [])
        self.entry["views"]["newest"]["reed-1b"].append("llama-cpp")
        self.assertIn("not_yet[0]", faults(self.data)[0])

    def test_replacements_in_earlier_contracts(self):
        for version in (1, 2):
            data = dict(self.data, contract=version)
            self.assertEqual(faults(data), [])
            with self.subTest(version=version, field="not_yet"):
                stale = deepcopy(data)
                stale["not_yet"][0]["views"]["newest"]["reed-1b"].append("llama-cpp")
                self.assertIn("not_yet[0]", str(faults(stale)))
            with self.subTest(version=version, field="behind"):
                bad = deepcopy(data)
                del bad["not_yet"]
                bad["machines"][0]["behind"] = "studio"
                self.assertIn("machines[0].behind", str(faults(bad)))

    def test_no_difference_means_no_field(self):
        data = self.data
        del data["machines"][0]["behind"], data["not_yet"]
        data["machines"][1]["behind"] = "studio"
        self.assertEqual(faults(data), [])
        for empty in ([], None, {}, "", False, [None]):
            data["not_yet"] = empty
            self.assertIn("not_yet", faults(data)[0])

    def test_no_extra_or_empty_branches(self):
        views = self.entry["views"]
        for value in (None, {}, dict(views, extra={}), dict(views, newest=dict(views["newest"], extra=[])),
                      {"newest": {"qwen3-4b": "mlx"}}, {"newest": {"qwen3-4b": [["mlx"]]}}):
            with self.subTest(value=value):
                self.entry["views"] = value
                self.assertIn("not_yet", faults(self.data)[0])

    def test_one_entry_per_earlier_machine_processor_and_task(self):
        data = self.data
        data["machines"].insert(0, dict(id="other", label="Other", behind="pocket"))
        data["rows"].append(dict(data["rows"][0], id="r5", machine="other"))
        views = {v: {"qwen3-4b": ["mlx"]} for v in self.entry["views"]}
        extra = dict(self.entry, at="other", views=views)
        data["not_yet"].insert(0, extra)
        self.assertEqual(faults(data), [])
        data["not_yet"].reverse()
        self.assertIn("at other", faults(data)[0])
        data["not_yet"] = [dict(extra, views={v: pairs}) for v, pairs in views.items()] + [self.entry]
        self.assertIn("fastest", faults(data)[0])

    def produce(self, data, **behind):
        sys.path.insert(0, str(PAGE.parent))
        try:
            import for_page
        finally:
            sys.path.pop(0)
        for_page._machines(data, {"machines": {old: dict(behind=new) for old, new in behind.items()}})

    def test_sorted_machine_handoff(self):
        """The file is written with sorted keys, so "fastest" and "lark-2b" come first there and last in the lists."""
        saved = json.loads(json.dumps(self.data, sort_keys=True))
        views = saved["not_yet"][0]["views"]
        self.assertNotEqual((list(views), list(views["fastest"])), (list(self.entry["views"]), list(self.entry["views"]["fastest"])))
        self.assertEqual(faults(saved), [])
        pairs = views["newest"]["qwen3-4b"]
        for wrong in ([], pairs + pairs, ["llama-cpp", *pairs]):
            with self.subTest(wrong=wrong):
                views["newest"]["qwen3-4b"] = wrong
                self.assertIn("not_yet[0]", faults(saved)[0])

    def test_newer_machine_orders_distinct_pairs(self):
        data = self.data
        for machine, index, number in (("mobile", 3, 6), ("desktop", 0, 7)):
            data["machines"].append(dict(id=machine, label=machine))
            row = deepcopy(data["rows"][index])
            row.update(machine=machine, id=machine)
            cell, = row["cells"].values()
            data["numbers"][str(number)] = deepcopy(data["numbers"][str(cell["all"][0])])
            cell["all"] = [number]
            for shown in cell["show"].values():
                shown["decode_tps"] = number
            data["rows"].append(row)
        self.produce(data, studio="mobile", desktop="pocket")
        self.assertEqual([e["machine"] for e in data["not_yet"]], ["pocket", "mobile"])
        self.assertEqual(faults(data), [])
        data["not_yet"].reverse()
        self.assertIn("not_yet[0]", faults(data)[0])

    def test_only_the_earlier_machine_needs_no_row(self):
        self.data["machines"].append(dict(id="unused", label="Unused", behind="pocket"))
        self.assertEqual(faults(self.data), [])
        for bad in [None, [], {}, False, "studio", "unused"]:
            self.data["machines"][-1]["behind"] = bad
            self.assertIn("machines[2].behind", faults(self.data)[0])

    def test_tables_in_catalog_order_and_each_once(self):
        data = self.data
        data["processors"].insert(0, dict(id="other", label="Other"))
        data["rows"][2]["processor"] = "other"
        self.entry["views"]["fastest"].pop("lark-2b")
        extra = dict(self.entry, processor="other", views={"fastest": {"lark-2b": ["mlx"]}})
        data["not_yet"].insert(0, extra)
        self.assertEqual(faults(data), [])
        data["not_yet"].reverse()
        self.assertIn("other", faults(data)[0])
        data["not_yet"] = [extra, extra, self.entry]
        self.assertIn("not_yet[1]", faults(data)[0])


class Samples(unittest.TestCase):
    def test_good(self):
        files = sorted(SAMPLES.glob("*.json"))
        self.assertIn(SAMPLES / "12-withheld.json", files)
        self.assertEqual([p.name[:2] for p in files if p.name != "12-withheld.json"],
                         [f"{i:02}" for i in range(1, 42) if i != 11])
        for path in files:
            with self.subTest(sample=path.name):
                view = load(path)
                index = int(path.name[:2])
                self.assertEqual(view["contract"], 3 if index >= 20 else 2 if 13 <= index <= 18 else 1)
                before = deepcopy(view)
                self.assertEqual(faults(view), [])
                self.assertEqual(view, before)

    def test_large(self):
        output = subprocess.check_output([sys.executable, str(LARGE)])
        view = json.loads(output)
        self.assertEqual(hashlib.sha256(output).hexdigest(),
                         "cce265533a11b6a2fe79a5fca09b95ed0db72eb464d11b73dc2405c5eecc2173")
        self.assertEqual(len(view["rows"]), 400)
        self.assertEqual(len({r["machine"] for r in view["rows"]}), 1)
        self.assertEqual(faults(view), [])

    def test_speed(self):
        generate = runpy.run_path(str(LARGE))["generate"]
        view = generate(750)
        self.assertEqual((len(view["rows"]), len(view["numbers"])), (1500, 12000))
        start = time.process_time()
        errors = faults(view)
        elapsed = time.process_time() - start
        self.assertEqual(errors, [])
        self.assertLess(elapsed, 5.0)      # a loop inside a loop would take minutes

    def test_large_contract_two(self):
        output = subprocess.check_output([sys.executable, str(LARGE), "2"])
        view = json.loads(output)
        self.assertEqual(hashlib.sha256(output).hexdigest(),
                         "0aa6fd9284ba3df62aeaa30f40718fbaad5c9114b0dd5fe34c074c266d452aa5")
        self.assertEqual(view["contract"], 2)
        for field, size in (("rows", 1500), ("numbers", 12000), ("compares", 5),
                            ("changes", 200), ("left_out", 3000)):
            self.assertEqual(len(view[field]), size, field)
        cells = [c for r in view["rows"] for c in r["cells"].values()]
        self.assertTrue(all(len(c["history"]) == 2 for c in cells))
        self.assertEqual({k for c in cells for k in c.get("best_in", {})},
                         {pair["id"] for pair in view["compares"][1:]})
        start = time.process_time()
        errors = faults(view)
        elapsed = time.process_time() - start
        self.assertEqual(errors, [])
        self.assertLess(elapsed, 5.0)

    def test_large_contract_three(self):
        output = subprocess.check_output([sys.executable, str(LARGE), "3"])
        view = json.loads(output)
        self.assertEqual(view["contract"], 3)
        for field, size in (("rows", 1500), ("numbers", 12000), ("compares", 5), ("tasks", 30),
                            ("conditions", 70), ("measures", 110), ("changes", 200), ("left_out", 3000)):
            self.assertEqual(len(view[field]), size, field)
        self.assertEqual(sum(c.get("listed") is False for c in view["conditions"]), 60)
        self.assertTrue(all(len(n["values"]) == 3 for n in view["numbers"].values()))
        for field in ("task", "condition"):
            self.assertEqual({r[field] for r in view["rows"]}, {e["id"] for e in view[field + "s"]})
        self.assertTrue(view["together"] and view["differs"])
        self.assertTrue(all(isinstance(r["day"], dict) and r["coverage"] for r in view["rows"]))
        start = time.process_time()
        errors = faults(view)
        elapsed = time.process_time() - start
        self.assertEqual(errors, [])
        self.assertLess(elapsed, 3.0)

    def test_overview(self):
        output = subprocess.check_output([sys.executable, str(SAMPLES / "20-overview.py")])
        self.assertEqual(output, (SAMPLES / "20-overview.json").read_bytes())
        view = json.loads(output)
        hidden = {c["id"] for c in view["conditions"] if c.get("listed") is False}
        self.assertEqual(len(hidden), 2)
        text = [r for r in view["rows"] if r["task"] == view["tasks"][0]["id"]]
        self.assertEqual(len(view["rows"]) - len(text), 2)
        tables = {}
        folded = Counter()
        for row in text:
            table = row["machine"], row["processor"]
            if row["condition"] in hidden:
                folded[table] += 1
            else:
                tables.setdefault(table, []).append(row)
        self.assertEqual(list(map(len, tables.values())), [7, 8, 13, 2])
        self.assertEqual(folded, {("pocket", "gpu"): 3, ("studio", "gpu"): 6})
        for rows, counts in zip(tables.values(), [[6, 6], [8, 8, 3, 3], [13, 12, 11, 4, 2, 2], [2]]):
            totals = Counter()
            for row in rows:
                for runtime, cell in row["cells"].items():
                    totals[runtime] += len(cell["all"])
            self.assertEqual(sorted((n for n in totals.values() if n), reverse=True), counts)
        gpu = tables["pocket", "gpu"]
        self.assertEqual(sum(len(r["cells"]) == 2 for r in gpu), 5)
        cpu = tables["pocket", "cpu"]
        self.assertTrue(any("swift-run" in r["cells"] for r in cpu))
        self.assertFalse(any(r["cells"].get("swift-run", {}).get("all") for r in cpu))
        group = set(view["together"][0]["measures"])
        self.assertEqual(len(group), 2)
        self.assertTrue(all(set(n["values"]) == group for n in view["numbers"].values()))
        notes = [note for r in view["rows"] for c in r["cells"].values()
                 for note in c.get("beside", {}).get("newest", [])]
        self.assertEqual(3 * len(notes), len(view["numbers"]))
        self.assertEqual(sum(isinstance(n, dict) for n in notes), 1)
        self.assertTrue(any(re.fullmatch("[a-f0-9]{40}", n["release"]) for n in view["numbers"].values()))

    def test_sample_boundaries(self):
        folded = load(SAMPLES / "21-folded.json")
        self.assertIn(130, [len(c["label"]) for c in folded["conditions"]])
        report = load(SAMPLES / "24-ranges.json")["numbers"]["1"]["report"]
        self.assertEqual(len(report), 700)
        self.assertTrue(all(ch in report for ch in '"<&'))
        view = load(SAMPLES / "25-measures.json")
        self.assertEqual(len(view["measures"]), 12)
        text = view["tasks"][0]["id"]
        available = {m for r in view["rows"] if r["task"] == text for c in r["cells"].values()
                     for key in c["all"] for m in view["numbers"][str(key)]["values"]}
        self.assertEqual(available, {"decode_tps", "prefill_tps", "ttft_ms"})
        self.assertTrue(any(len(available.intersection(g["measures"])) == 1 for g in view["together"]))
        self.assertEqual(len(load(SAMPLES / "26-differs.json")["differs"]), 4)

    def test_broken(self):
        directory = SAMPLES / "broken"
        self.assertEqual({p.stem for p in directory.glob("*.json")}, set(BROKEN))
        readme = (SAMPLES / "README.md").read_text(encoding="utf-8")
        for name, sentence in BROKEN.items():
            with self.subTest(sample=name):
                self.assertEqual(faults(load(directory / (name + ".json"))), [sentence])
                self.assertIn(sentence, readme)

    def test_cli(self):
        for filename, code, expected in [
            ("01-night.json", 0, ""),
            ("14-compare.json", 0, ""),
            ("20-overview.json", 0, ""),
            ("broken/103-why-gap.json", 2, BROKEN["103-why-gap"]),
            ("broken/49-change-percent.json", 2, BROKEN["49-change-percent"]),
            ("broken/06-value.json", 2, BROKEN["06-value"]),
            ("README.md", 2, "cannot read JSON"),
        ]:
            with self.subTest(filename=filename):
                result = subprocess.run([sys.executable, str(PAGE / "contract.py"), str(SAMPLES / filename)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, code, result.stderr)
                if filename.endswith(".json"):
                    self.assertEqual(result.stdout.strip(), expected)
                    self.assertEqual(result.stderr, "")
                else:
                    self.assertIn(expected, result.stderr)

    def test_the_tables_of_a_note(self):
        view = load(SAMPLES / "33-table-note.json")
        for table, good in ((dict(machine=["studio"]), True), (dict(machine=["studio"], kind=["Android"], one_day=True), True), (dict(kind=["Android"]), False),
                            (dict(one_day=True), False), (dict(machine=[]), False), (dict(machine="studio"), False), (dict(machine=["studio"], one_day=1), False)):
            view["notes"][1]["table"] = table
            self.assertEqual(faults(view), [] if good else [BROKEN["130-note-table"]], table)

    def test_one_day_follows_the_flag(self):
        view = load(SAMPLES / "broken/05-day.json")
        for entry in view["views"]:
            if entry.get("one_day"):
                entry["id"] = "shared-date"
        for cell in view["rows"][0]["cells"].values():
            cell["show"]["shared-date"] = cell["show"].pop("day")
        self.assertEqual(faults(view), [BROKEN["05-day"].replace("view day", "view shared-date")])
        for entry in view["views"]:
            entry.pop("one_day", None)
        del view["rows"][0]["day"]
        self.assertEqual(faults(view), [])

    def test_explanation_only(self):
        view = load(SAMPLES / "07-reasons.json")
        cell = view["rows"][1]["cells"]["mlx"]
        del cell["show"]
        self.assertEqual(faults(view), [])
        cell["best"] = {"newest": ["decode_tps"]}
        self.assertEqual(faults(view), [
            "rows[1] (reed-1b, 4bit), runtime mlx, view newest.best[0]: decode_tps has no shown number"
        ])

    def test_duplicate_raw_number_keys(self):
        _, errors = read(io.StringIO('{"numbers":{"1":{},"1":{}}}'))
        self.assertEqual(errors, ["view.numbers: duplicate key 1"])
        _, errors = read(io.StringIO('{"rows":[{"z":1,"z":2},{"a":1,"a":2}],"numbers":{"1":{},"1":{}}}'))
        self.assertEqual(errors, ["view.rows[0]: duplicate key z", "view.rows[1]: duplicate key a",
                                  "view.numbers: duplicate key 1"])


DELETE = object()


def change(view, path, replacement):
    """Paths use dots and list offsets. Object keys, including number ids, stay strings."""
    fields = path.split(".")
    for field in fields[:-1]:
        view = view[int(field) if isinstance(view, list) else field]
    key = int(fields[-1]) if isinstance(view, list) else fields[-1]
    if replacement is DELETE:
        del view[key]
    else:
        view[key] = replacement


CELL = "rows.0.cells.mlx."
NUMBER = "numbers.1."
VALUE = NUMBER + "values.decode_tps."
# Each case must find the specified problem, even if it also breaks other references.
BAD_EDITS = [
    ("contract", True, "contract: expected the integer 1"),
    ("contract", DELETE, "contract: expected the integer 1"),
    ("made", [], "made: expected an object"),
    ("made.at", "2026-02-29T00:00:00Z", "made.at"),
    ("made.source", None, "made.source"),
    ("made.link", "http://example.org", "made.link"),
    ("machines.0.id", "", "machines[0]: id"),
    ("processors.0.id", [], "processors[0]: id"),
    ("tasks.0.id", "   ", "tasks[0]: id"),
    ("models.1.id", "qwen3-4b", "models[1]: duplicate id"),
    ("models.0.link", "javascript:void(0)", "models[0].link"),
    ("runtimes.0.link", "https://", "runtimes[0].link"),
    ("runtimes.0.label", 2, "runtimes[0].label"),
    ("views.0.one_day", 1, "one_day must be"),
    ("views.0.id", "*", "reserved"),
    ("conditions.0", None, "conditions[0]: expected an object"),
    ("measures.0.better", "small", "better must be"),
    ("measures.0.unit", False, "unit must be"),
    ("measures.1.digits", -1, "digits must be"),
    ("measures.1.digits", 1.5, "digits must be"),
    ("measures.1.digits", 101, "digits must be"),
    ("rows", {}, "rows: expected a list"),
    ("rows.0", "row", "rows[0]: expected an object"),
    ("rows.0.id", DELETE, "id must be a nonempty string"),
    ("rows.0.id", "r2", "duplicate id r2"),
    ("rows.1.condition", "4bit", "same machine, processor, task, model and condition"),
    ("rows.0.day", DELETE, ".day: expected a real date"),
    ("rows.0.day", "2026-02-29", ".day: expected a real date"),
    ("rows.0.cells", [], ".cells: expected an object"),
    ("rows.0.cells.unlisted", {"all": [], "why": {"*": "Unavailable."}}, "not listed in runtimes"),
    ("rows.0.cells.mlx", 0, "runtime mlx: expected a cell object"),
    (CELL + "all", "1", ".all: expected a list"),
    (CELL + "all", None, "names number 1, which is outside all"),          # no list is one without a number, so this cell may show none
    (CELL + "all", [1, 1], "number 1 is listed twice"),
    (CELL + "all", [1, 999], "number 999 does not exist"),
    (CELL + "all", [1, 2], "belongs to runtime llama-cpp"),
    (CELL + "all.0", True, "all[0]: expected an integer"),
    (CELL + "all.0", "1", "all[0]: expected an integer"),
    (CELL + "show", [], ".show: expected an object"),
    (CELL + "show.newest", [], "view newest.show: expected an object"),
    (CELL + "show.unknown", {}, "unknown is not listed in views"),
    (CELL + "show.newest.unknown", 1, "unknown is not listed in measures"),
    (CELL + "show.newest.ttft_ms", DELETE, "ttft_ms has neither"),
    (CELL + "show.newest.decode_tps", 6, "number 6, which is outside all"),
    (CELL + "show.newest.decode_tps", 999, "number 999, which does not exist"),
    (CELL + "show.newest.decode_tps", 1.0, "decode_tps must name a number"),
    (CELL + "show.newest.decode_tps", [], "decode_tps must name a number"),
    (CELL + "show.day.decode_tps", DELETE, "decode_tps has no shown number"),
    (CELL + "why", {"*": "   "}, "why.*: expected a nonempty explanation"),
    (CELL + "why", {"other": "No run."}, "other is not listed in views"),
    (CELL + "best.newest", "decode_tps", "best: expected a list"),
    (CELL + "best.newest", ["unknown"], "unknown is not listed in measures"),
    (CELL + "best.newest", ["decode_tps"] * 2, "decode_tps is listed twice"),
    (CELL + "best.unknown", [], "unknown is not listed in views"),
    (CELL + "beside", {"unknown": ["warm"]}, "unknown is not listed in views"),
    (CELL + "beside", {"day": [True]}, "beside.day[0]"),
    (CELL + "beside", {"day": ["warm", {"measure": "decode_tps"}]}, "beside.day[1].text"),
    (CELL + "beside", {"day": [{"text": "warm"}]}, "beside.day[0].measure"),
    (CELL + "beside", {"day": [{"text": "warm", "measure": "unknown"}]}, "beside.day[0].measure"),
    ("numbers", [], "numbers: expected an object"),
    ("numbers.1", None, "numbers[1]: expected an object"),
    ("numbers.01", {}, "number id must be a decimal integer"),
    (NUMBER + "runtime", "unknown", "unknown is not listed in runtimes"),
    (NUMBER + "release", 0, "numbers[1].release"),
    (NUMBER + "day", "20261227", "numbers[1].day"),
    (NUMBER + "day", "2026-12-28", "but the row's day is 2026-12-27"),
    (NUMBER + "file.link", "https://[bad", "numbers[1].file.link"),
    (NUMBER + "file", [], "numbers[1].file: expected an object"),
    (NUMBER + "source", "", "numbers[1].source"),
    (NUMBER + "runs", False, "numbers[1].runs"),
    (NUMBER + "settings", [], "numbers[1].settings"),
    (NUMBER + "notes", ["a", {}], "numbers[1].notes[1]"),
    (NUMBER + "uncoloured", [], "numbers[1].uncoloured"),
    (NUMBER + "uncoloured", ["unknown"], "numbers[1].uncoloured"),
    (NUMBER + "uncoloured", ["unchecked", "unchecked"], "numbers[1].uncoloured"),
    (NUMBER + "values", DELETE, "numbers[1].values: expected an object"),
    (NUMBER + "values.bogus", {"v": 0}, "bogus is not listed in measures"),
    (NUMBER + "values.decode_tps", DELETE, "number 1, which has no value for it"),
    (NUMBER + "values.decode_tps", 123, "expected an object with a numeric v"),
    (VALUE + "v", "99.96", "decode_tps.v: expected a finite"),
    (VALUE + "v", True, "decode_tps.v: expected a finite"),
    (VALUE + "v", float("nan"), "decode_tps.v: expected a finite"),
    (VALUE + "v", -0.5, "decode_tps.v: expected a finite"),
    (VALUE + "v", 3, "v lies outside"),
    (VALUE + "high", float("inf"), "decode_tps.high: expected a finite"),
    (VALUE + "low", -1, "decode_tps.low: expected a finite"),
    (VALUE + "low", 110, "low is greater"),
    (VALUE + "low", DELETE, "both low and high"),
    ("notes.0.text", DELETE, "notes[0].text"),
    ("left_out.0.source", None, "left_out[0].source"),
]
for catalog in ("machines", "processors", "tasks", "models", "conditions", "runtimes", "measures", "views"):
    BAD_EDITS.append((catalog, DELETE, f"{catalog}: expected a list"))
for dimension in ("machine", "processor", "task", "model", "condition"):
    BAD_EDITS.append(("rows.0." + dimension, "unknown", f"unknown is not listed in {dimension}s"))

# These edits change optional fields or preserve the required relationships in the view.
GOOD_EDITS = [
    ("extra", {"link": "not a URL"}),
    ("models.0.extra", [False, 2]),
    ("rows.0.extra", None),
    (CELL + "extra", "unrecognized"),
    ("rows.1.cells.litert-lm", {"why": {"*": "Unavailable."}}),          # a cell without a number may have no list
    (NUMBER + "extra", {"nested": [None, {"runtime": "anything"}]}),
    (NUMBER + "uncoloured", ["unchecked"]),
    (NUMBER + "uncoloured", ["unchecked", "passes", "estimate"]),
    (NUMBER + "uncoloured", ["answers", "unchecked", "passes", "estimate"]),
    (VALUE + "extra", "new data"),
    ("made.link", ""),
    ("models.0.link", DELETE),
    ("measures.1.digits", [[0, 100]]),
    (CELL + "best", DELETE),
    (CELL + "all", [1, 6]),  # Same runtime and day. Only 1 is shown in this cell.
    (NUMBER + "values.decode_tps", {"v": 0, "low": 0, "high": 0}),
]


class Mutations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = load(SAMPLES / "01-night.json")

    def test_digits_in_every_contract(self):
        invalid = [None, DELETE, [], [[1, 0]], [[0, 1], [0, 2]], [[1, 1], [2, 1], [0, 0]],
                   [[False, 1]], [[0]], [["0", 2]], [1], [[0, 0, 2]]]
        for count in (-1, 101, 1.5, True):
            invalid.extend([count, [[0, count]]])
        for sample in ("05-runtime", "13-all", "20-overview"):
            view = load(SAMPLES / (sample + ".json"))
            measure = view["measures"][0]
            for digits in invalid:
                with self.subTest(sample=sample, digits=digits):
                    change(view, "measures.0.digits", digits)
                    self.assertTrue(any("digits" in error and measure["id"] in error for error in faults(view)))
            for digits in (0, 100, [[0, 100]], [[4.5, 2], [0, 1]]):
                with self.subTest(sample=sample, digits=digits):
                    measure["digits"] = digits
                    self.assertEqual(faults(view), [])

    def test_detected(self):
        self.assertGreaterEqual(len(BAD_EDITS), 40)
        for path, replacement, message in BAD_EDITS:
            with self.subTest(path=path, change=replacement):
                view = deepcopy(self.original)
                change(view, path, replacement)
                self.assertIn(message, "\n".join(faults(view)))

    def test_harmless(self):
        for path, replacement in GOOD_EDITS:
            with self.subTest(path=path):
                view = deepcopy(self.original)
                change(view, path, replacement)
                self.assertEqual(faults(view), [])

    def test_multiple_faults(self):
        view = deepcopy(self.original)
        change(view, "made.link", "ftp://example.org")
        change(view, "rows.1.task", [])
        change(view, "numbers.18.values.ttft_ms.v", None)
        errors = faults(view)
        self.assertEqual(len(errors), 3)
        for place in ("made.link", "rows[1]", "numbers[18].values.ttft_ms.v"):
            self.assertIn(place, "\n".join(errors))

    def test_unexpected_types(self):
        for bad in (None, "view", True, [], 1.5):
            self.assertEqual(faults(bad), ["view: expected an object"])
        for path in ("views.0.id", "rows.0.machine", CELL + "best.newest.0",
                     CELL + "all.0", CELL + "show.newest.decode_tps", VALUE + "v"):
            for bad in (None, [], {}, True, 10**5000):
                with self.subTest(path=path, kind=type(bad)):
                    view = deepcopy(self.original)
                    change(view, path, bad)
                    self.assertTrue(faults(view))


PAIR = CELL + "best_in.mlx~llama-cpp"
DRAFT = "numbers.3.draft"
BAD_V2_EDITS = {
    "13-all": [
        ("contract", 2.0, "contract: expected"),
        ("contract", 4, "contract: expected"),
        ("title", None, "title: expected text"),
        ("rows.6.task", "missing", "rows[6]"),
    ],
    "14-compare": [
        ("legend", [], "legend: expected text"),
        ("compares", {}, "compares: expected a list"),
        ("compares.1", False, "compares[1]: expected an object"),
        ("compares.0.runtimes", ["mlx"], "compares[0].runtimes"),
        ("compares.1.id", [], "compares[1]: id"),
        ("compares.2.id", "all", "compares[2]: duplicate id"),
        ("compares.1.label", DELETE, "compares[1].label"),
        ("compares.1.about", 2, "compares[1].about"),
        ("compares.1.runtimes", DELETE, "compares[1].runtimes"),
        ("compares.1.runtimes", ["mlx"], "at least two"),
        ("compares.1.runtimes", ["mlx", "llama-cpp", "quartz-next"], "a comparison names two runtimes"),
        ("compares.1.runtimes", ["mlx", "mlx"], "mlx is listed twice"),
        ("compares.1.runtimes.1", "unknown", "unknown is not listed in runtimes"),
        (CELL + "best_in", None, "best_in: expected an object"),
        (CELL + "best_in.unknown", {}, "unknown is not listed in compares"),
        (CELL + "best_in.all", {}, "use best for the first"),
        (CELL + "best_in.llama-cpp~quartz-next", {}, "does not include runtime mlx"),
        (PAIR, [], "best_in.mlx~llama-cpp: expected an object"),
        (PAIR + ".other", [], "other is not listed in views"),
        (PAIR + ".newest", {}, "best_in.mlx~llama-cpp: expected a list"),
        (PAIR + ".newest", ["unknown"], "unknown is not listed in measures"),
        (PAIR + ".newest", ["decode_tps"] * 2, "decode_tps is listed twice"),
        (CELL + "show.newest", {}, "best_in.mlx~llama-cpp[0]: decode_tps has no shown number"),
        ("rows.2.open", [], ".open: expected an object"),
        ("rows.2.open.*", [], "* is not listed in views"),
        ("rows.2.open.newest", "reason", ".open.newest: expected a list"),
        ("rows.2.open.newest.0", "  ", ".open.newest[0]: expected nonempty text"),
    ],
    "15-history": [
        ("rows.0.day", None, "cannot show numbers without a row day"),
        ("rows.0.day", DELETE, "cannot show numbers without a row day"),
        (CELL + "history", 2, ".history: expected a list"),
        (CELL + "history.0", "1", "history[0]: expected an integer"),
        (CELL + "history", [9], "number 9 is outside all"),
        (CELL + "history", [1, 1], "history[1]: number 1 is listed twice"),
        ("numbers.8.release", "2.6", "release 2.6 is listed twice"),
    ],
    "16-changes": [
        ("changes", {}, "changes: expected a list"),
        ("changes.1", None, "changes[1]: expected an object"),
        ("changes.0.row", "missing", "missing is not listed in rows"),
        ("changes.0.runtime", "mlx", "mlx is not listed in runtimes"),
        ("changes.2.runtime", "quartz-next", "row r2 has no cell for quartz-next"),
        ("changes.0.measure", "unknown", "unknown is not listed in measures"),
        ("changes.0.from", 6, "changes[0].from: number 6 is outside"),
        ("changes.0.to", 3, "changes[0].to: number 3 is outside"),
        ("changes.0.to", 1.0, "changes[0].to: expected an integer"),
        ("numbers.2.values.decode_tps", DELETE, "changes[0].from: number 2 has no value"),
        ("numbers.5.values.ttft_ms", DELETE, "changes[2].to: number 5 has no value"),
        ("changes.0.way", "better", "changes[0].way"),
        ("changes.0.in_turns", None, "changes[0].in_turns: expected true or false"),
        ("changes.0.in_turns", 0, "changes[0].in_turns: expected true or false"),
        ("changes.0.percent", 0, "changes[0].percent"),
        ("changes.0.percent", -0.1, "changes[0].percent"),
        ("changes.0.percent", float("nan"), "changes[0].percent"),
        ("changes.0.percent", float("inf"), "changes[0].percent"),
        ("changes.0.percent", 200, "changes[0].percent"),
        ("changes.1.measure", "ttft_ms", "changes[1].percent"),
    ],
    "17-draft": [
        ("conditions.1.listed", 0, "conditions[1].listed"),
        (DRAFT, True, "numbers[3].draft: expected text"),
        (DRAFT + ".name", None, "numbers[3].draft.name: expected text"),
        (DRAFT + ".link", "relative", "numbers[3].draft.link"),
        ("numbers.3.sources", {}, "numbers[3].sources: expected a list"),
        ("numbers.3.sources.1", "relative", "numbers[3].sources[1]"),
        ("numbers.3.known", [], "numbers[3].known: expected an object"),
        ("numbers.3.known.bits", 0, "numbers[3].known.bits"),
    ],
    "18-left": [
        ("left_out.0." + key, "missing", f"left_out[0].{key}: missing is not listed in {key}s")
        for key in ("machine", "processor", "task", "model")
    ] + [("left_out.1.launches", bad, "left_out[1].launches") for bad in (-1, True, 1.2, "2")],
}
GOOD_V2_EDITS = {
    "13-all": [("title", DELETE), ("rows.0.day", None)],
    "14-compare": [
        ("legend", DELETE), ("compares.0.runtimes", []),
        (CELL + "best_in", DELETE), (PAIR + ".newest", []),
        ("rows.2.open", DELETE), ("rows.2.open.newest", ["One.", "Two."]),
    ],
    "15-history": [
        (CELL + "history", DELETE), (CELL + "history", []), (CELL + "history", [3, 6]), (CELL + "history", [2, 1]),
        (CELL + "all", [6, 5, 4, 3, 2, 1]), ("rows.1.day", DELETE),
    ],
    "16-changes": [
        ("changes", DELETE), ("changes.0.way", "faster"),
        ("changes.0.in_turns", False), ("changes.0.in_turns", True),
        ("changes.1.other", {}),
    ],
    "17-draft": [
        ("conditions.1.listed", DELETE), (DRAFT, None), (DRAFT, "Mini"), (DRAFT + ".link", DELETE),
        (DRAFT + ".name", DELETE), (DRAFT + ".name", ""),
        (DRAFT + ".other", 7), ("numbers.3.known", {"other": "record"}),
        ("numbers.3.sources", []), ("numbers.3.fan_profile", {"new": [1, 2]}),
    ],
    "18-left": [("left_out.0.launches", 0), ("left_out.0.machine", "slate"), ("left_out.0.model", DELETE)],
    "19-old": [("compares", False), (CELL + "best_in", 1), ("rows.2.open", "bad")],
}


REASONS = "rows.1.cells.quartz-next.why."
BAD_V3_EDITS = {
    "20-overview": [
        ("contract", 3.0, "contract: expected"),
        ("together", None, "together: expected a list"),
        ("together.0", [], "together[0]: expected an object"),
        ("together.0.id", DELETE, "together[0]: id"),
        ("together.0.id", "prefill_tps", "already a measure id"),
        ("together.0.label", " ", "together[0].label"),
        ("together.0.measures", DELETE, "at least two measures"),
        ("together.0.measures", ["decode_tps"], "at least two measures"),
        ("together.0.measures.1", "decode_tps", "decode_tps is listed twice"),
        ("together.0.measures.1", "speed", "speed is not listed in measures"),
        ("rows.0.cells.litert-lm.show.newest.speed", 1, "speed is not listed in measures"),
    ],
    "21-folded": [
        ("conditions.1.listed", 0, "conditions[1].listed"),
        ("rows.2.cells.mlx.why", {}, "view newest: decode_tps has neither"),
        ("rows.0.day", {"fastest": "2026-12-27"}, ".day.fastest: fastest is not a one_day view"),
        ("rows.0.coverage", {"newest": [1, 2]}, ".coverage.newest: newest is not a one_day view"),
    ],
    "22-why": [
        (REASONS + "*.prefill_tps", DELETE, "prefill_tps has neither"),
        (REASONS + "newest.decode_tps", " ", "why.newest.decode_tps: expected"),
        (REASONS + "newest.bad", "Skipped.", "bad is not listed in measures"),
        (REASONS + "other", {}, "other is not listed in views"),
        (REASONS + "*.decode_tps", [], "why.*.decode_tps: expected"),
        ("rows.0.cells.llama-cpp.why.newest", 3, "why.newest: expected"),
        ("rows.2.cells.mlx.why.*", {"decode_tps": "Skipped."}, "prefill_tps has neither"),
    ],
    "23-days": [
        ("rows.0.day", DELETE, "cannot show numbers without a row day"),
        ("rows.0.day.recent", DELETE, "view recent.show: cannot show"),
        ("rows.0.day.baseline", "2026-02-29", ".day.baseline: expected a real date"),
        ("rows.0.day.recent", "2025-12-31", "view recent: decode_tps names number 1 from 2026-12-27"),
        ("rows.0.day.unknown", "2026-12-27", "unknown is not listed in views"),
        ("rows.0.day", "2026-12-27", "view baseline: decode_tps names number 2 from 2025-12-31"),
        ("rows.0.coverage", [], ".coverage: expected an object"),
        ("rows.0.coverage.unknown", [0, 0], "unknown is not listed in views"),
        ("rows.0.coverage.recent", [2, 1], "first count exceeds"),
        ("rows.0.coverage.recent", [0, 0], "the line shows numbers of 2 of 3 runtimes"),
        ("rows.0.coverage.recent", [1, 2, 3], "list of two counts"),
        ("rows.1.cells.llama-cpp.why.baseline", {}, "view baseline: decode_tps has neither"),
    ] + [("rows.0.coverage.baseline", counts, "two nonnegative integers")
         for counts in ([True, 1], [0, False], [0, 3.0], [-1, 1], [1.5, 3], [0, "1"])],
    "24-ranges": [
        (VALUE + "v", None, ".v: expected a finite"),
        (VALUE + "high", DELETE, "needs both low and high"),
        (NUMBER + "values.prefill_tps.high", 403, "v lies outside"),
        (NUMBER + "values.prefill_tps.low", 405, "v lies outside"),
        (NUMBER + "command", 0, "command: expected text"),
        (NUMBER + "words", None, "words: expected a list"),
        (NUMBER + "words.0", 9, "words[0]: expected"),
        (NUMBER + "source", " ", "source: expected nonempty text"),
        (NUMBER + "sources", ["local/run"], "sources[0]: expected an HTTPS URL"),
    ],
    "25-measures": [
        ("together.1.id", "speed", "duplicate id speed"),
        ("together.1.measures.0", "missing", "missing is not listed in measures"),
        (CELL + "show.newest.ttft_ms", 1, "which has no value for it"),
        (CELL + "why.*", {"ttft_ms": "Skipped."}, "energy_j has neither"),
    ],
    "26-differs": [
        ("differs", {}, "differs: expected a list"),
        ("differs.2", False, "differs[2]: expected an object"),
        ("differs.0.text", DELETE, "differs[0].text"),
        ("differs.1.text", " ", "differs[1].text"),
        ("differs.0.runtime", "llama-cpp", "row r1 has no cell for llama-cpp"),
        ("differs.1.runtime", "missing", "missing is not listed in runtimes"),
    ] + [("differs.0." + key, "missing", f"differs[0].{key}: missing is not listed in {key}s")
         for key in ("row", "runtime", "measure", "view")],
}

GOOD_V3_EDITS = {
    "20-overview": [("together", []), ("together", DELETE), ("together.0.extra", None),
                    ("together.0.measures", ["prefill_tps", "decode_tps"])],
    "21-folded": [("conditions.1.listed", True), ("rows.0.day", {}), ("rows.0.coverage", {})],
    "22-why": [
        (REASONS + "newest", {}), (REASONS + "*", "No result."),
        (REASONS + "*.decode_tps", DELETE), (REASONS + "newest", "No result."),
        ("differs", [{"text": "No record.", "runtime": "llama-cpp", "row": "r1"}]),
    ],
    "23-days": [
        ("rows.1.day", "2026-12-24"), ("rows.0.coverage", DELETE),
        ("rows.1.coverage.baseline", [0, 1]),
    ],
    "24-ranges": [
        (VALUE + "high", 9.995), (VALUE + "high", 9), (NUMBER + "values.prefill_tps.low", 404), (VALUE + "high", None),
        (NUMBER + "words", []), (NUMBER + "words", DELETE), (NUMBER + "command", ""),
        (NUMBER + "source", "record with spaces"), (NUMBER + "settings.cache.limits", None),
    ],
    "25-measures": [("together.1.measures", ["load_ms", "ttft_ms", "decode_tps"])],
    "26-differs": [
        ("differs", DELETE), ("differs", []), ("differs.0.extra", []),
        ("differs.0.row", DELETE), ("differs.1.runtime", "mlx"),
    ],
}


class VersionEdits(unittest.TestCase):
    def test_detected(self):
        for sample, cases in {**BAD_V2_EDITS, **BAD_V3_EDITS}.items():
            original = load(SAMPLES / (sample + ".json"))
            for path, value, message in cases:
                with self.subTest(sample=sample, path=path, value=value):
                    view = deepcopy(original)
                    change(view, path, value)
                    self.assertIn(message, "\n".join(faults(view)))

    def test_harmless(self):
        for sample, cases in {**GOOD_V2_EDITS, **GOOD_V3_EDITS}.items():
            original = load(SAMPLES / (sample + ".json"))
            for path, value in cases:
                with self.subTest(sample=sample, path=path, value=value):
                    view = deepcopy(original)
                    change(view, path, value)
                    self.assertEqual(faults(view), [])

    def test_compatibility(self):
        old = load(SAMPLES / "19-old.json")
        self.assertEqual(old, dict(load(SAMPLES / "14-compare.json"), contract=1))
        old.update(compares=False, title={}, legend=7, changes="bad",
                   left_out=[dict(what="Run", why="Stopped.", machine=[], processor=0,
                                  task=None, model={}, launches=-1)])
        old["conditions"][0]["listed"] = "bad"
        old["rows"][0]["open"] = 1
        old["rows"][0]["cells"]["mlx"].update(history={}, best_in=False)
        old["numbers"]["1"].update(draft=3, sources=False, known=[])
        self.assertEqual(faults(old), [])
        self.assertTrue(faults(dict(old, contract=2)))

    def test_unexpected_types(self):
        fields = {
            "14-compare": ["compares.1.runtimes.0", "compares.0.id", PAIR + ".newest.0",
                           "rows.2.open.newest.0"],
            "15-history": [CELL + "history.0", "numbers.1.release"],
            "16-changes": ["changes.0." + k for k in ("row", "runtime", "measure", "from", "to", "way", "percent")],
            "17-draft": [DRAFT + ".name", DRAFT + ".link", "numbers.3.sources.0", "numbers.3.known.bits"],
            "18-left": ["left_out.0.machine", "left_out.0.launches"],
            "22-why": [REASONS + "*.decode_tps", "together.0.id", "together.0.measures.0"],
            "23-days": ["rows.1.day.recent", "rows.0.coverage.recent.0"],
            "24-ranges": [NUMBER + "words.0", NUMBER + "source"],
            "26-differs": ["differs.0." + k for k in ("text", "row", "runtime", "measure", "view")],
        }
        for sample, paths in fields.items():
            original = load(SAMPLES / (sample + ".json"))
            for path in paths:
                for bad in (None, [], {}, True, 10**5000):
                    with self.subTest(sample=sample, path=path, kind=type(bad)):
                        view = deepcopy(original)
                        change(view, path, bad)
                        self.assertTrue(faults(view))

    def test_letter_only_true_with_head(self):
        view = load(SAMPLES / "16-changes.json")
        cell = next(iter(view["rows"][0]["cells"].values()))
        note = dict(text="mixed", measure="decode_tps", head=True, letter=True)
        cell["beside"] = {"newest": [note]}
        self.assertEqual(faults(view), [])
        for field, bad in [("head", DELETE), ("head", False), *(("letter", x) for x in (False, 1, None, "true"))]:
            with self.subTest(field=field, bad=bad):
                edited = deepcopy(note)
                change(edited, field, bad)
                cell["beside"]["newest"] = [edited]
                self.assertIn("beside.newest[0].letter", "\n".join(faults(view)))

    def test_ground_only_with_head(self):
        view = load(SAMPLES / "16-changes.json")
        cell = view["rows"][0]["cells"]["llama-cpp"]
        note = dict(text="earlier build", measure="decode_tps", ground="newer build failed")
        head = dict(note, head=True)
        cell["beside"] = {"newest": [head, dict(head, measure="ttft_ms", letter=True)]}
        self.assertEqual(faults(view), [])
        path = "rows[0] (qwen3-4b, 4bit), runtime llama-cpp.beside.newest"
        cell["beside"]["newest"] = [head, dict(head, ground="newer build unavailable")]
        self.assertEqual(faults(view), [path + "[1]: said twice"])
        for bad in (None, False, 1, [], {}, "", " \t"):
            with self.subTest(ground=bad):
                cell["beside"]["newest"] = [dict(head, ground=bad)]
                self.assertEqual(faults(view), [path + "[0].ground: expected nonempty text"])
        for bad in (note, dict(note, head=False), dict(note, head=1), dict(note, details=True)):
            with self.subTest(note=bad):
                cell["beside"]["newest"] = [bad]
                self.assertIn(path + "[0].ground:", "\n".join(faults(view)))

    def test_the_set_of_runs_that_a_word_is_about(self):
        view = load(SAMPLES / "16-changes.json")
        cell = view["rows"][0]["cells"]["llama-cpp"]
        known = cell["all"][0]
        other = next(int(i) for i in view["numbers"] if int(i) not in cell["all"])
        at = "rows[0] (qwen3-4b, 4bit), runtime llama-cpp.beside.newest[0].number: "
        def said(number, **more):
            cell["beside"] = {"newest": [dict(dict(text="faster before", measure="decode_tps", head=True, number=number), **more)]}
            return faults(view)
        self.assertEqual(said(known), [])
        for bad, text in ((other, "is outside all"), (10 ** 6, "does not exist"), (str(known), "by its integer id"), (None, "by its integer id"), (True, "by its integer id")):
            with self.subTest(bad=bad):
                self.assertTrue(any(f.startswith(at) and text in f for f in said(bad)), faults(view))
        del view["numbers"][str(known)]["values"]["decode_tps"]
        self.assertTrue(any(f.startswith(at) and "has no value for it" in f for f in said(known)), faults(view))

    def test_unsettled_form(self):
        view = load(SAMPLES / "16-changes.json")
        entry = dict(view["changes"].pop(), percent=5.001, changed=None)
        old, new = (view["numbers"][str(entry[end])]["values"][entry["measure"]] for end in ("from", "to"))
        new["v"] = old["v"] * 1.05001
        view["changes"][0]["open"] = True
        for good in (entry, dict(entry, changed="file"), dict(entry, changed="settings", in_turns=False), dict(entry, changed=None, in_turns=True), dict(entry, why="One night."), dict(entry, why=None)):
            self.assertEqual(faults(dict(view, unsettled=[good])), [])
        for field, bad in [("changed", DELETE), ("changed", "other"), ("way", "faster"),
                           ("percent", 1), ("percent", 5), ("percent", "6"), ("percent", float("inf")),
                           ("in_turns", 0), ("clock", "wall"), ("clock", None), ("clock", "launches"), ("clock", "engine"), ("why", ""), ("why", 3), ("to", entry["from"])]:
            with self.subTest(field=field, bad=bad):
                edited = entry.copy()
                change(edited, field, bad)
                errors = faults(dict(view, unsettled=[edited]))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"unsettled[0].{field}:", errors[0])

    def test_labels_behind_a_width(self):
        """Require unique, nonempty labels for the note about bit width taken from labels. Reject labels on other notes."""
        view = load(SAMPLES / "16-changes.json")
        name = view["runtimes"][0]["label"]
        cell = next(c for r in view["rows"] for c in r["cells"].values())
        def said(entry):
            cell["beside"] = {"newest": [dict(entry, measure=view["measures"][0]["id"]) if isinstance(entry, dict) else entry]}
            return [x.split(":")[0].rpartition(".")[2] for x in faults(view)]
        placed = dict(head=True, letter=True)
        for text in ("bits as labelled, not read from the file", name + ": bits as labelled, not read from the file"):
            for good in (["Q4_K_M"], ["Q4_K_M", "4-bit <QAT>"]):
                self.assertEqual(said({"text": text, "labels": good, **placed}), [])
                for away in placed:
                    self.assertIn("labels", said({k: v for k, v in dict(placed, text=text, labels=good).items() if k != away}))
            for bad in ([], [""], [" "], ["a", "a"], ["a", 4], "a", None, {"a": 1}):
                self.assertEqual(said({"text": text, "labels": bad, **placed}), ["labels"], bad)
            self.assertEqual(said({"text": text}), ["labels"])
            self.assertEqual(said(text), ["labels"])
        self.assertEqual(said({"text": "another day", "labels": ["Q4_K_M"]}), ["labels"])
        self.assertEqual(said({"text": "another day"}), [])

    def test_percent_of_a_change_follows_from_its_two_values(self):
        """Check that the reported percentage matches the two values used for the change, allowing for rounding."""
        view = load(SAMPLES / "16-changes.json")
        entry = view["changes"][0]
        self.assertEqual(faults(view), [])
        for factor in (1.01, .99, 2):
            with self.subTest(factor=factor):
                edited = deepcopy(view)
                edited["changes"][0]["percent"] = entry["percent"] * factor
                self.assertEqual([x.split(":")[0] for x in faults(edited)], ["changes[0].percent"])
        loss = dict(entry, way="slower", changed=None, percent=8.0, from_value=50, to_value=46, clock="engine")
        self.assertEqual(faults(dict(view, unsettled=[loss])), [])
        self.assertEqual([x.split(":")[0] for x in faults(dict(view, unsettled=[dict(loss, percent=8.1)]))], ["unsettled[0].percent"])
        old, new = 53.98764349, 51.01234651          # the table keeps seven digits of a value, the percent was worked out before
        values = [view["numbers"][str(entry[end])]["values"][entry["measure"]] for end in ("from", "to")]
        for value, whole in zip(values, (old, new)):
            value["v"] = float(f"{whole:.7g}")
        entry["percent"] = 100 * abs(new / old - 1)
        self.assertEqual(faults(view), [])
        for ends in (dict(to=entry["from"]), ):
            self.assertIn("changes[0].to", [x.split(":")[0] for x in faults(dict(view, changes=[dict(entry, **ends)]))])
        zero = deepcopy(view)
        zero["numbers"][str(entry["from"])]["values"][entry["measure"]]["v"] = 0
        self.assertEqual([x.split(":")[0] for x in faults(zero)], ["changes[0].percent"])
        entry["percent"] += .001
        self.assertEqual([x.split(":")[0] for x in faults(view)], ["changes[0].percent"])

    def test_two_values_and_whose_clock_they_are(self):
        """Require a clock exactly when at least one value used for a change differs from the table beyond rounding tolerance."""
        view = load(SAMPLES / "16-changes.json")
        entry = view["changes"][0]
        shown = [view["numbers"][str(entry[k])]["values"][entry["measure"]]["v"] for k in ("from", "to")]
        entry.update(from_value=shown[0], to_value=shown[1])
        entry.pop("clock", None)
        self.assertEqual(faults(view), [])
        entry["clock"] = "engine"
        self.assertEqual([x.split(":")[0] for x in faults(view)], ["changes[0].clock"])
        for value in (shown[1] * 1.01, shown[1] * .99):
            entry.update(to_value=value, percent=100 * abs(value / shown[0] - 1))
            for clock in ("engine", "launches"):
                entry["clock"] = clock
                self.assertEqual(faults(view), [])
            del entry["clock"]
            self.assertEqual([x.split(":")[0] for x in faults(view)], ["changes[0].clock"])
        late = dict(entry, way="slower", from_value=50, to_value=46, percent=8.0, changed=None, clock="launches")
        entry.update(to_value=shown[1], percent=100 * abs(shown[1] / shown[0] - 1))
        self.assertEqual([x.split(":")[0] for x in faults(dict(view, unsettled=[late]))], ["unsettled[0].clock"])
        self.assertEqual(faults(dict(view, unsettled=[dict(late, clock="engine")])), [])

    def test_change_with_two_release_orders(self):
        view = load(SAMPLES / "16-changes.json")
        entry = view["changes"][0]
        rt = next(r for r in view["runtimes"] if r["id"] == entry["runtime"])
        rt["counted_apart"] = ["other"]
        view["numbers"][str(entry["to"])]["program"] = "other"
        self.assertIn("changes[0]: the two numbers have separate release orders", faults(view))

    def test_values_used_for_changes(self):
        for name in ("changes", "unsettled"):
            view = load(SAMPLES / "16-changes.json")
            entry = dict(view["changes"][0], from_value=1, to_value=0.25, percent=75, clock="engine")
            if name == "unsettled":
                entry.update(changed=None, percent=75)
            view[name] = [entry]
            self.assertEqual(faults(view), [])
            for field in ("from_value", "to_value"):
                for bad in (DELETE, None, False, True, 0, -0.5, "1", [], {}, float("inf"), float("nan"), 10**400):
                    with self.subTest(name=name, field=field, bad=bad):
                        edited = deepcopy(view)
                        change(edited, name + ".0." + field, bad)
                        errors = faults(edited)
                        self.assertEqual(len(errors), 1, errors)
                        self.assertIn(f"{name}[0].{field}:", errors[0])

    def test_what_changed(self):
        view = load(SAMPLES / "16-changes.json")
        entry = dict(view["changes"][-1], changed="file")
        view["unsettled"] = [entry]
        for good in ([], ["a < b", "other file"]):
            entry["what"] = good
            self.assertEqual(faults(view), [])
        for bad in (None, {}, "file", 3, False, [None], ["file", 0], [" "], [""]):
            with self.subTest(what=bad):
                entry["what"] = bad
                self.assertIn("unsettled[0].what", "\n".join(faults(view)))

    def test_open_worse_is_part_of_open(self):
        view = load(SAMPLES / "22-why.json")
        counts = dict(of=5, worse=1, better=0, little=0, open=3, apart=1, alone=0)
        view["compared"] = [dict(runtime=view["runtimes"][0]["id"], release="new", measures={"decode_tps": counts})]
        for value in (0, 1, 3):
            counts["open_worse"] = value
            self.assertEqual(faults(view), [])
        for bad in (-1, 4, 1.0, 1.5, True, False, "1", None, [], {}):
            with self.subTest(value=bad):
                counts["open_worse"] = bad
                self.assertIn("compared[0].measures.decode_tps.open_worse:", "\n".join(faults(view)))
        counts.update(open="3", open_worse=1)
        self.assertIn("expected whole numbers", "\n".join(faults(view)))

    def test_missing_fields_in_change(self):
        original = load(SAMPLES / "16-changes.json")
        for field in ("row", "runtime", "measure", "from", "to", "way", "percent"):
            with self.subTest(field=field):
                view = deepcopy(original)
                del view["changes"][0][field]
                errors = faults(view)
                self.assertEqual(len(errors), 1)
                self.assertTrue(errors[0].startswith(f"changes[0].{field}:"), errors)

    def test_old_versions_with_new_fields(self):
        for version in (1, 2):
            view = load(SAMPLES / "19-old.json")
            view.update(contract=version, together=False, differs=5)
            view["rows"][0]["coverage"] = {"unknown": [-1, True]}
            view["numbers"]["1"]["words"] = {}
            self.assertEqual(faults(view), [])
            for path, value, message in (
                ("rows.0.day", {"newest": "2026-12-27"}, ".day: expected a real date"),
                (CELL + "why", {"*": {"decode_tps": "None."}}, ".why.*: expected"),
                (NUMBER + "command", None, ".command: expected text"),
                (NUMBER + "values.decode_tps", {"v": 2, "low": None, "high": 2}, ".low: expected"),
                (NUMBER + "values.decode_tps", {"v": 2, "low": 1, "high": None}, ".high: expected"),
            ):
                with self.subTest(version=version, path=path):
                    edited = deepcopy(view)
                    change(edited, path, value)
                    errors = faults(edited)
                    self.assertEqual(len(errors), 1)
                    self.assertIn(message, errors[0])

    def test_source_in_all_versions(self):
        for version in (1, 2, 3):
            view = load(SAMPLES / "01-night.json")
            view["contract"] = version
            for path in ("made.source", "left_out.0.source", NUMBER + "source"):
                with self.subTest(version=version, path=path):
                    for value in ("local file", "//example.org", "https://example.org:bad/"):
                        change(view, path, value)
                        self.assertEqual(faults(view), [])
                    for value in ("", "  ", None, 2):
                        change(view, path, value)
                        self.assertEqual(len(faults(view)), 1)
                    change(view, path, "record")
            view["made"]["link"] = "record"
            self.assertIn("made.link: expected an HTTPS URL", faults(view)[0])

    def test_file_order(self):
        view = load(SAMPLES / "26-differs.json")
        view["differs"][0] = {"view": [], "runtime": "missing", "row": {}, "text": None}
        view["numbers"]["1"].update(words=[1, 2], command=False)
        view["numbers"]["2"]["release"] = None
        view["numbers"] = dict(reversed(view["numbers"].items()))
        view["rows"][0]["cells"]["mlx"].update(why={"*": {"decode_tps": 1}}, history=[88])
        view["rows"][0]["coverage"] = []
        view["made"] = {"link": "bad", "source": [], "at": "yesterday"}
        view = dict(reversed(view.items()))
        places = [message.split(": ", 1)[0] for message in faults(view)]
        self.assertEqual(places, [
            "differs[0].view", "differs[0].runtime", "differs[0].row", "differs[0].text",
            "numbers[2].release", "numbers[1].words[0]", "numbers[1].words[1]", "numbers[1].command",
            "rows[0] (qwen3-4b, 4bit), runtime mlx.why.*.decode_tps",
            "rows[0] (qwen3-4b, 4bit), runtime mlx.history[0]",
            "rows[0] (qwen3-4b, 4bit).coverage", "made.link", "made.source", "made.at",
        ])

    def test_order_with_orphans_and_punctuation(self):
        view = load(SAMPLES / "24-ranges.json")
        view["numbers"] = {"7": view["numbers"]["1"], **view["numbers"]}
        view["numbers"]["2"].update(words=[0])
        view["rows"][0]["cells"]["mlx"]["why"] = {"*": {"z.[]": "No.", "a\nb": "No."}}
        errors = faults(view)
        self.assertEqual(len(errors), 4)
        for place, error in zip(("why.*.z.[]", "why.*.a\\nb", "numbers[7]: no cell", "numbers[2].words"), errors):
            self.assertIn(place, error)
            self.assertNotIn("\n", error)


def benchmark_names():
    # Use the short names below and the names in the bundled samples.
    names = {"qwen3-4b", "gemma-4-e4b-it", "mlx", "litert-lm", "llama.cpp",
             "mac-studio-m4-max", "Mac Studio (M4 Max)", "Pixel 8a", "pixel-8a"}
    for path in SAMPLES.glob("*.json"):
        sample = load(path)
        for catalog in ("runtimes", "models", "machines"):
            for entry in sample[catalog]:
                names.update((entry["id"], entry["label"]))
    return names


class DataDrivenPage(unittest.TestCase):
    def test_no_benchmark_names(self):
        words = {name: re.compile(r"(?<!\w)" + re.escape(name.casefold()) + r"(?!\w)") for name in benchmark_names()}
        hits = []
        for path in PAGE.iterdir():
            if not path.is_file() or path.stem.startswith("test_") or path.stem.endswith("_test"):
                continue
            if path.suffix not in (".py", ".js", ".css") and path.name != "words.json":
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                folded = line.casefold()
                for name, word in words.items():
                    if word.search(folded):
                        hits.append(f"{path.name}:{i} contains {name!r}")
        self.assertFalse(hits, "\n".join(sorted(hits)))


if __name__ == "__main__":
    unittest.main()

