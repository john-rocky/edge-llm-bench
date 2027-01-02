"""The check after the page on a small page made here: what it names, what it leaves alone, and that it says no speed."""
from contextlib import redirect_stdout
import copy
import hashlib
import http.client
import io
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
import after_page

NEW, OLD = "2027-01-02-week-X-engine-2.0", "2026-12-25-week-X-engine-2.0"
SPEED, PROMPT, FIRST, PEAK, STEADY = 812.375, 4321.125, 51.625, 1733.5, 1601.25
VALUES = dict(decode_tps=SPEED, prefill_tps=PROMPT, ttft_ms=FIRST, memory_mb=PEAK, memory_steady_mb=STEADY)
FILE = {"name": "model.bin", "mark": "sha256:aa"}


def one(role="later", counts=True, more=None, **values):
    return dict(role=role, counts=counts, values={k: {"v": v} for k, v in values.items()}, **(more or {}))


def number(day, **more):
    return {"release": "2.0", "file": FILE, "day": day, "began": day, "words": [], "settings": {}, "conditions": {"reply": "later"},
            "values": {k: {"v": v} for k, v in VALUES.items()}} | more


class AfterPage(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.records = Path(self.temp.name) / "raw"
        ids = ["r1.1", "r1.2", "r1.3"]
        self.write(NEW, "plan", dict(rows=[dict(id="r1", asked=dict(runtime="engine"), launches=[dict(id=x) for x in ids])]))
        self.launches = [dict(launch=x, passes=[one("first", **{k: v * 3 for k, v in VALUES.items()}), one(**VALUES)]) for x in ids]
        self.lay()
        self.before = [dict(source=f"{OLD}/0001.json", to=[1], went="number")]
        self.inputs = self.before + [dict(source=f"{NEW}/000{i}.json", to=[2], went="number") for i in (1, 2, 3)]
        self.view = dict(numbers={"1": number("2026-12-25"), "2": number("2027-01-02")},
                         rows=[dict(id="ra", machine="X", model="m", processor="gpu", task="short", condition="4bit", cells=dict(engine=dict(all=[1, 2])))])

    def write(self, name, file, doc):
        (self.records / name).mkdir(parents=True, exist_ok=True)
        (self.records / name / f"{file}.json").write_text(json.dumps(doc), encoding="utf-8")

    def lay(self):
        for i, launch in enumerate(self.launches, 1):
            self.write(NEW, f"000{i}", launch)

    def check(self, *words, view=None):
        new, found, notes = after_page.check(view or self.view, self.inputs, self.before, self.records)
        self.assertEqual(new, [NEW])
        lines = [line for some in found.values() for line in some]
        self.assertEqual(len(lines), len(words), lines)
        for word, line in zip(words, lines):
            self.assertIn(word, line)
        return notes

    def shift(self, target, **times):
        for measure, factor in times.items():
            self.view["numbers"][target]["values"][measure]["v"] *= factor

    def test_good(self):
        self.assertEqual(self.check(), ["Counted again from the records: 5 values. Held against an older number: 5 values."])

    def test_launches(self):
        self.launches[1]["broken"] = "it ended with code 1"
        self.lay()
        self.check("engine: 1 of 3 launches left no whole record")
        (self.records / NEW / "0003.json").unlink()
        self.inputs.pop()
        self.check("engine: 2 of 3 launches left no whole record")

    def test_a_set_that_the_page_does_not_count(self):
        reason = dict(to=[], went="left-out", why="Measured on a test version of the system, or not known to be a released one.")
        for more, some, words in ((dict(to=[], went="duplicate", why="Duplicate of 2027-01-02-week-Y/0001.json"), 3, ["3 of 3 records are taken for copies of others"]),
                                  (dict(to=[], went="duplicate", why="Duplicate of 2027-01-02-week-Y/0001.json"), 1, ["1 of 3 records are taken for copies"]),
                                  (dict(to=[], went="unreadable", why="Not JSON"), 3, ["3 of 3 records are not readable for the page"]),
                                  (reason | dict(why="A trial"), 3, ["none of its 3 records gives a number: A trial"]), (reason | dict(why="A trial"), 2, []), (reason, 3, [])):
            with self.subTest(more=more, some=some):
                inputs, view = copy.deepcopy(self.inputs), copy.deepcopy(self.view)
                for row in self.inputs[1:1 + some]:
                    row.update(more)
                if some == 3:
                    del self.view["numbers"]["2"]
                    self.view["rows"][0]["cells"]["engine"]["all"] = [1]
                self.check(*words)
                self.inputs, self.view = inputs, view

    def test_a_set_that_is_not_on_the_page(self):
        del self.view["numbers"]["2"]
        self.view["rows"][0]["cells"]["engine"]["all"] = [1]
        due = {OLD, NEW, "2026-10-01-other-session"}      # the last two forms: one without a plan has a check of its own
        for before in (self.before, self.inputs):      # never there, or there on an earlier day
            new, found, _ = after_page.check(self.view, self.before, before, self.records, due=due)
            self.assertEqual((new, found), ([NEW], {NEW: ["the page has none of its records"]}))
        self.assertEqual(after_page.check(self.view, self.before, self.before, self.records)[:2], ([], {}))

    def test_an_older_set_that_the_page_stops_counting(self):
        before = copy.deepcopy(self.inputs)
        self.assertEqual(after_page.check(self.view, self.inputs, before, self.records, due={NEW})[:2], ([], {}))
        for row in self.inputs[1:4]:
            row.update(to=[], went="duplicate", why="Duplicate of 2027-01-02-week-Y/0001.json")
        del self.view["numbers"]["2"]
        self.view["rows"][0]["cells"]["engine"]["all"] = [1]
        self.assertEqual(after_page.check(self.view, self.inputs, before, self.records, due={NEW})[:2],
                         ([NEW], {NEW: ["3 of 3 records are taken for copies of others"]}))
        self.assertEqual(after_page.check(self.view, self.inputs, self.inputs, self.records, due={NEW})[:2], ([], {}))      # said once

    def test_page_shows_something_else(self):
        self.shift("2", decode_tps=1.1)
        self.check("number 2, decode_tps: the records are -9.1 %")

    def test_far_from_the_older_number(self):
        for factor, memory, words in ((1 / 1.19, 1 / 1.29, []), (1 / 1.21, 1, ["decode_tps: +21 %"]), (1, 1 / 1.31, ["memory_mb: +31 %"]), (1.3, 1, ["decode_tps: -23 %"])):
            with self.subTest(factor=factor, memory=memory):
                view = copy.deepcopy(self.view)
                self.shift("1", decode_tps=factor, memory_mb=memory)
                self.check(*(f"{w} from {OLD}" for w in words))
                self.view = view

    def test_a_place_that_swings_more(self):
        lists = Path(self.temp.name) / "lists"
        lists.mkdir()
        row = dict(machine="phone", processor="cpu", task="chat")
        self.assertEqual(after_page.usual(lists)(row, "engine", "ttft_ms"), 20)      # no lists here
        place = dict(use="place", machine="phone", processor="cpu", task="short")
        lines = [place | dict(runtime="engine", measure="prefill_tps", percent=35.7), place | dict(runtime="*", measure="prefill_tps", percent=28),
                 place | dict(runtime="*", measure="decode_tps", percent=9), dict(machine="*", processor="cpu", measure="decode_tps", percent=531)]
        (lists / "swings.jsonl").write_text("\n".join(map(json.dumps, lines)) + "\n", encoding="utf-8")
        (lists / "tasks.jsonl").write_text('{"id":"chat","family":"short"}\n{"id":"book","family":"long"}\n', encoding="utf-8")
        limit = after_page.usual(lists)
        for runtime, measure, task, percent in (("engine", "prefill_tps", "chat", 35.7), ("engine", "ttft_ms", "chat", 35.7), ("other", "ttft_ms", "chat", 28),
                                                ("engine", "decode_tps", "chat", 20), ("engine", "memory_mb", "chat", 30), ("engine", "prefill_tps", "book", 20)):
            self.assertEqual(limit(row | dict(task=task), runtime, measure), percent)
        self.view["rows"][0] |= row
        self.shift("1", prefill_tps=1 / 1.3, ttft_ms=1 / 1.3)
        self.check("prefill_tps: +30 %", "ttft_ms: +30 %")
        self.assertEqual(after_page.check(self.view, self.inputs, self.before, self.records, limit)[1], {})

    def test_only_numbers_made_the_same_way(self):
        self.shift("1", decode_tps=2)
        self.check("decode_tps: -50 %")
        good = self.view["numbers"]["1"]
        self.view["numbers"]["2"]["settings"] = dict(build="vulkan", threads=8)
        for more in (dict(words=["not the published package"]), dict(words=["cache switched off"]), dict(settings=dict(build="cuda")),
                     dict(settings=dict(threads=4)), dict(release="1.9"), dict(file=dict(FILE, mark="sha256:bb")), dict(conditions=dict(reply="first")),
                     dict(conditions=dict(reply="later", thinking="on")), dict(context=4096), dict(paused=True)):
            with self.subTest(more=more):
                self.view["numbers"]["1"] = good | more
                self.check()
        self.view["numbers"]["1"] = good | dict(release="v2.0", settings=dict(build="vulkan"))
        self.check("decode_tps: -50 %")
        self.view["numbers"]["1"], self.view["numbers"]["2"]["paused"] = good | dict(paused=True), True
        self.check("decode_tps: -50 %")
        self.view["numbers"]["2"]["paused"] = False
        self.shift("1", memory_mb=0.5)
        self.check("memory_mb: +100 %")      # a pause is no reason for another memory

    def test_the_last_older_number_counts(self):
        self.view["numbers"]["3"] = number("2026-12-20")
        self.view["rows"][0]["cells"]["engine"]["all"].append(3)
        self.before.append(dict(source="2026-12-20-week-X/0001.json", to=[3], went="number"))
        self.inputs.append(self.before[-1])
        self.shift("3", decode_tps=2)
        self.check()

    def test_shared_memory_is_named_once(self):
        row = copy.deepcopy(self.view["rows"][0]) | dict(id="rb", condition="4bit+first", cells=dict(engine=dict(all=[3, 4])))
        self.view["rows"].append(row)
        self.view["numbers"] |= {"3": number("2026-12-25", conditions=dict(reply="first")), "4": number("2027-01-02", conditions=dict(reply="first"))}
        for measure, factor in VALUES.items():
            self.view["numbers"]["3"]["values"][measure]["v"] = self.view["numbers"]["4"]["values"][measure]["v"] = factor * 3
        self.before[0]["to"] = [1, 3]
        for entry in self.inputs[1:]:
            entry["to"] = [2, 4]
        for target in "13":
            self.shift(target, memory_mb=0.5)
        self.check("memory_mb: +100 %")

    def test_pooled_with_older_sets_and_older_forms(self):
        self.inputs.append(dict(source=f"{OLD}/0002.json", to=[2], went="number"))
        self.assertIn("number 2 also comes from older sets: not counted again", self.check())
        self.inputs.append(dict(source="2027-01-02-other-session/report.json", to=[], went="left-out"))     # no plan: another form
        self.check()

    def test_rules_of_the_page(self):
        text = dict(outside=dict(first_text_ms=80.0), prompt_tokens=40)
        launch = dict(passes=[one(more=text, **VALUES), one(memory_mb=9000.0), one(counts=False, **{k: 1.0 for k in VALUES})])
        self.assertEqual(after_page.rightly("memory_mb", "later", [launch]), [PEAK])      # passes that hold both values, where some do
        self.assertIn(500.0, after_page.rightly("prefill_tps", "later", [launch]))       # 40 tokens in 80 ms
        self.assertIn(80.0, after_page.rightly("ttft_ms", "later", [launch]))
        made = dict(kept_files="made", passes=[one("start-up run", ttft_ms=900.0)])
        read = dict(kept_files="read", passes=[one("start-up run", ttft_ms=100.0)])
        self.assertEqual(after_page.rightly("ttft_ms", "start-up", [made, read]), [500.0, 100.0])
        self.assertEqual(after_page.rightly("decode_tps", "later", [dict(passes=[one(decode_tps=x) for x in (1.0, 2.0, 30.0)]),
                                                                  dict(passes=[one(decode_tps=4.0)])]), [3.0])

    def run_main(self, page, before=None, *more):
        """The whole program, with the two pages given in the place of the address."""
        def answer(address, timeout):
            name = address.split("?")[0].removeprefix("https://page/")
            files = (before or self.files(self.view, self.before)) if name.startswith("before/") else page
            if name == "waits.json" and name not in files:
                raise urllib.error.HTTPError(address, 404, "Not Found", {}, None)
            return io.BytesIO(files[name.removeprefix("before/")])
        said, out = io.StringIO(), {k: str(Path(self.temp.name) / k) for k in ("GITHUB_STEP_SUMMARY", "GITHUB_OUTPUT")}
        with patch.object(after_page, "WAIT", 0), patch("urllib.request.urlopen", answer), patch.dict(os.environ, out), redirect_stdout(said):
            self.assertEqual(after_page.main(["https://page/", "--records", str(self.records), *more]), 0)
        return said.getvalue(), *(Path(path).read_text(encoding="utf-8") for path in out.values())

    def files(self, view, inputs):
        files = {"view.json": json.dumps(view).encode(), "inputs.json": json.dumps(inputs).encode()}
        return files | {"files.json": json.dumps({k: hashlib.sha256(v).hexdigest() for k, v in files.items()}).encode()}

    def test_what_it_says(self):
        said, summary, output = self.run_main(self.files(self.view, self.inputs))
        self.assertEqual(output, "said=0 of 1 new sets differ\n")
        for factor in (0.5, 1.7):
            self.shift("2", **dict.fromkeys(VALUES, factor))
        said, summary, output = self.run_main(self.files(self.view, self.inputs))
        self.assertTrue(said.startswith("1 of 1 new sets differ\n"))
        self.assertIn(NEW, summary)
        self.assertEqual(output.splitlines()[-1], "said=1 of 1 new sets differ")
        shown = {f"{v:.{d}f}" for n in self.view["numbers"].values() for v in (x["v"] for x in n["values"].values()) for d in (0, 1, 2, 3)}
        shown |= {f"{v:.{d}f}" for v in VALUES.values() for d in (0, 1, 2, 3)}
        self.assertFalse([x for x in shown if len(x) > 2 and x in said + summary + output], "a speed stands in the public log")

    def test_the_sets_that_the_run_began_with(self):
        sets = Path(self.temp.name) / "sets"
        self.view["made"] = dict(at="2027-01-02T12:00:00+09:00")
        del self.view["numbers"]["2"]
        self.view["rows"][0]["cells"]["engine"]["all"] = [1]
        page = self.files(self.view, self.before)
        more = "--sets", str(sets), "--since"
        self.assertTrue(self.run_main(page, None, *more, "2027-01-02T02:59:00Z")[0].startswith("The new sets were not checked: FileNotFoundError\n"))
        sets.write_text(f"results/raw/{OLD}\nresults/raw/{NEW}\n", encoding="utf-8")
        self.assertTrue(self.run_main(page, None, *more, "2027-01-02T02:59:00Z")[0].startswith(f"1 of 1 new sets differ\n- {NEW}\n  - the page has none of its records\n"))
        said = self.run_main(page, None, *more, "2027-01-02T03:01:00Z")[0]      # the address still gives the page before
        self.assertEqual(said, "The new sets were not checked: OlderPage\nThe address still gives the page before.\n")

    def test_the_job_lays_every_set_with_a_plan(self):
        """A set without its files here is passed over in silence, and the folder of one that a person began says no week."""
        job = Path(__file__).resolve().parents[2] / ".github/workflows/after-page.yml"
        lines = [line.strip() for line in job.read_text(encoding="utf-8").splitlines() if line.strip().startswith("/")]
        for name in (NEW, "2027-01-02-again-101"):
            for file in ("plan.json", "0001.json"):
                with self.subTest(name=name, file=file):
                    self.assertTrue(any(PurePosixPath("/results/raw", name, file).match(line) for line in lines))

    def test_after_page_names_waiting_sets(self):
        """None of the sets that wait is a finding, and the first line counts those that somebody or something has to settle."""
        names = [f"2027-01-02-week-X-engine-{i}" for i in (1, 2, 3)]
        sets = Path(self.temp.name) / "sets"
        sets.write_text("".join(f"results/raw/{name}\n" for name in (OLD, NEW, *names)), encoding="utf-8")
        for name in names:
            self.write(name, "plan", dict(rows=[]))
        self.view["made"] = dict(at="2027-01-02T12:00:00+09:00")
        entries = [dict(set=name, needs=needs, why=f"decode 100.0 -> {SPEED}") for name, needs in zip(names, ("person", "second evening", "nothing"))]
        page = self.files(self.view, self.inputs)
        page["waits.json"] = json.dumps(dict(made=self.view["made"]["at"], waits=entries, went=[])).encode()
        said, _, output = self.run_main(page, None, "--sets", str(sets))
        self.assertEqual(output, "said=0 of 1 new sets differ, 1 set waits for a person, 1 for a second evening\n")
        self.assertIn(f"Waits, needs nothing: {names[2]}\n", said)
        self.assertNotIn("812", said)
        page["waits.json"] = json.dumps(dict(made="2027-01-01T12:00:00+09:00", waits=entries, went=[])).encode()      # of the page before
        self.assertIn("not checked: OlderPage", self.run_main(page, None, "--sets", str(sets))[2])
        words = after_page.waiting
        self.assertEqual([words(entries[:1] * 2), words(entries[1:]), words(entries[2:]), words([])],
                         ["2 sets wait for a person", "1 set waits for a second evening", "", ""])

    def test_files_of_two_builds(self):
        page = self.files(self.view, self.inputs)
        page["inputs.json"] = b"[]"
        said, _, output = self.run_main(page)
        self.assertEqual(output, "said=The new sets were not checked: ValueError\n")

    def test_an_answer_that_is_cut_leaves_the_run_green(self):
        class Cut(io.BytesIO):
            def read(self, *size):
                raise http.client.IncompleteRead(b"812.375", 9)
        page = self.files(self.view, self.inputs)
        with patch.object(io, "BytesIO", Cut):
            said, _, output = self.run_main(page)
        self.assertEqual(output, "said=The new sets were not checked: IncompleteRead\n")
        self.assertNotIn("812", said)


if __name__ == "__main__":
    unittest.main()
