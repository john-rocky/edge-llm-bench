"""Small record builds. Mutate the writer, never the evidence used by the checker."""
import json
import sys
import unittest
from contextlib import redirect_stderr
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import choose, for_page, leave_out, make
from next.page import check_drawn
from next.tests import test_two_macs as mac


def visible(view):
    return {(name, row["id"]) for row in view["rows"] for cell in row["cells"].values()
            for name, picks in cell.get("show", {}).items() if picks}


def keys(items):
    return {(item["view"], item["row"]) for item in items}


def files(folder):
    return {f.name: f.read_bytes() for f in folder.iterdir()}


class Omission(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root / "results/raw"
        self.out = self.root / "page"
        self.report = self.root / "page.left-out.json"
        mac.records(self.raw, mac.M4)
        mac.records(self.raw, mac.M5)

    def build(self, mutate=None, draw=None, day=1, code=0, extra=()):
        original = choose.choose
        page = make.page
        self.rounds = []

        def planted(*args, **kwargs):
            view, pairs, where = original(*args, **kwargs)
            self.clean = deepcopy(view)
            if mutate:
                mutate(view)
            self.first = deepcopy(view)
            return view, pairs, where

        def drawing(command, *args, **kwargs):
            if not kwargs.get("drawn"):
                return page(command, *args, **kwargs)
            # The drawn page is not checked here. Each test gives its own findings, and the real Report runs below.
            self.stage = Path(command[2])
            view = json.loads((self.stage / "view.json").read_bytes())
            self.rounds.append(view)
            return draw(view, len(self.rounds)) if draw else []

        log = StringIO()
        with patch.object(make, "RAW", self.raw), patch.object(make, "page", drawing), \
                patch.object(choose, "choose", side_effect=planted) as called, redirect_stderr(log):
            rc = make.main(["--records", str(self.raw), "--out", str(self.out),
                            "--made-at", f"2027-01-{day:02d}T00:00:00Z", *map(str, extra)])
        self.log = log.getvalue()
        self.assertEqual(rc, code, self.log[:1000])
        if code == 0:
            called.assert_called_once()
            self.view = json.loads((self.out / "view.json").read_bytes())
            self.assertNotIn("differs", self.view)
            expected = ["folders.json does not confirm that all records came from this tree's results/raw."] if "--records" in extra else []
            self.assertEqual(make.not_to_publish(self.out), expected)
        self.audit = json.loads(self.report.read_bytes())

    def change(self, view, count=1):
        for row in view["rows"]:
            for rt, cell in row["cells"].items():
                by_number = {}
                for mode, shown in cell.get("show", {}).items():
                    for i in shown.values():
                        by_number.setdefault(i, set()).add(mode)
                for i, modes in by_number.items():
                    if len(modes) == count:
                        self.bad = i
                        self.lost = {(v, row["id"]) for v in modes}
                        view["numbers"][str(i)]["values"]["decode_tps"]["v"] = 9876543
                        return
        self.fail("sample needs a number in %d views" % count)

    def test_a_single_choice(self):
        self.build(self.change)
        self.assertEqual(keys(self.view["withheld"]), self.lost)
        self.assertEqual(keys(self.audit["rows"]), self.lost)
        self.assertEqual(visible(self.first) - visible(self.view), self.lost)
        self.assertEqual(set(self.view["withheld"][0]), {"view", "row", "since"})
        self.assertIn("9876543", self.report.read_text())

    def test_no_word_tells_of_a_number_that_is_left_out(self):
        """Fastest shows a quicker file, and the words of Newest name its number. When a check leaves that number out, the page still comes out, without these words."""
        src = next(self.raw.glob("2026-12-29-gpu-long/*-gpu-long-new-0.jsonl"))
        r = json.loads(src.read_text())
        r.update(id=r["id"] + "-quick", timestamp="2026-12-27T15:10:00Z", modelRevision="f2d6f9ca53a254cc379437c49e4b2eb447f779df",
                 model=dict(sha256=mac.ALTERNATE, id="unsloth/Qwen3-0.6B-GGUF", hfRepoId="unsloth/Qwen3-0.6B-GGUF", primaryFile="Qwen3-0.6B-Q4_K_M.gguf"))
        for p in r["passes"]:
            p["decodeTokensPerSecond"] *= 1.5
        mac.write(self.raw / "2026-12-27-gpu-long/quick.jsonl", json.dumps(r) + "\n")

        def named(view):
            return [(row["id"], rt, mode, w["number"]) for row in view["rows"] for rt, cell in row["cells"].items()
                    for mode, words in cell.get("beside", {}).items() for w in words if isinstance(w, dict) and "number" in w]

        def wrong(view):
            (row, rt, _, self.bad), = [x for x in named(view) if x[2] == "newest"]
            cell, = [r["cells"][rt] for r in view["rows"] if r["id"] == row]
            self.assertIn(self.bad, cell["show"]["fastest"].values())
            view["numbers"][str(self.bad)]["values"]["prefill_tps"]["v"] = 9876543
            self.lost = {("fastest", row)}

        self.build(wrong)
        self.assertEqual(keys(self.view["withheld"]), self.lost)
        self.assertEqual(self.audit["numbers"], [self.bad])
        self.assertTrue(any(x[3] != self.bad for x in named(self.clean)))
        self.assertEqual(named(self.view), [x for x in named(self.clean) if x[3] != self.bad])          # the words about another number stay
        before = {(row["id"], rt): cell["show"]["newest"] for row in self.clean["rows"] for rt, cell in row["cells"].items() if cell["show"].get("newest")}
        after = {(row["id"], rt): cell["show"]["newest"] for row in self.view["rows"] for rt, cell in row["cells"].items() if cell.get("show", {}).get("newest")}
        self.assertEqual(before, after)
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                self.assertNotEqual(cell.get("beside"), {})

    def test_the_clock_of_a_row_follows_the_numbers_that_stay(self):
        """A row is named after the clocks of the numbers it shows. The one that a check leaves out names it no more, here and in the check."""
        from types import SimpleNamespace as Some
        from next.check import table
        numbers = {1: dict(first_text=True), 2: {}, 3: dict(first_text=True)}
        for gone, flags in (((), dict(mixed_clocks=True)), ((1, 3), {}), ((2,), dict(first_text=True)), ((1,), dict(mixed_clocks=True)), ((1, 2, 3), {})):
            with self.subTest(gone=gone):
                row = dict(id="r", mixed_clocks=True, cells={rt: dict(all=[i], show=dict(newest=dict(prefill_tps=i)))
                                                             for rt, i in (("a", 1), ("b", 2), ("c", 3))})
                view = dict(numbers={str(i): dict(n) for i, n in numbers.items()}, rows=[row])
                journal = object.__new__(leave_out.Journal)
                journal.numbers, journal.rows, journal.releases, journal.names = set(gone), {}, (), {}
                journal.scrub(view)
                self.assertEqual({k: v for k, v in row.items() if k.endswith(("text", "clocks"))}, flags)
                replay = Some(book=Some(views=["newest"], rows={"k": "abc"}, names={"k": "r"}), places={
                    ("k", "newest", rt): Some(picks=dict(prefill_tps=Some(id=i, first_text=bool(numbers[i])))) for rt, i in (("a", 1), ("b", 2), ("c", 3))})
                self.assertEqual(table.row_clock(replay, "k", removed=set(gone)), next(iter(flags), None))
                self.assertIsNone(table.row_clock(replay, "k", absent={("newest", "r")}))

    def test_written_files(self):
        self.build()
        before = files(self.out)
        for name in (make.VIEW, make.INDEX, make.PAIRS, make.INPUTS, make.WATCH):
            def damage(view, n):
                path = self.stage / name
                if name in (make.VIEW, make.INDEX):
                    title = view["title"].encode()
                    self.assertIn(title, path.read_bytes())
                    path.write_bytes(path.read_bytes().replace(title, b"Another title"))
                else:
                    path.write_text('{"extra": true}' if name == make.WATCH else '[{}]')
                return []

            with self.subTest(name=name):
                self.build(draw=damage, day=2, code=1)
                self.assertIn("The new page was not published:", self.log)
                self.assertIn(name, self.audit["passes"][-1][0]["text"])
                self.assertEqual(files(self.out), before)

    def test_watch_cannot_change_the_table(self):
        from next import watch
        original = watch.watch

        def wrong(view, *args, **kwargs):
            answer = original(view, *args, **kwargs)
            view["machines"][0]["label"] = "Another machine"
            return answer

        with patch.object(watch, "watch", wrong):
            self.build(code=1)
        self.assertIn("The new page was not published:", self.log)
        self.assertEqual({name for name in (make.VIEW, make.INDEX)
                          if any(name in f["text"] for f in self.audit["passes"][-1])},
                         {make.VIEW, make.INDEX})

    def test_private_scan_waits_for_a_clean_pass(self):
        def draw(view, n):
            if n == 1:
                with (self.stage / make.INDEX).open("a") as page:
                    page.write("<!-- serial: hidden -->")
                return [dict(row=view["rows"][0]["id"], text="bad line")]
            return []

        self.build(draw=draw)
        self.assertEqual(len(self.rounds), 2)
        self.assertNotIn(b"serial: hidden", files(self.out)[make.INDEX])

    def test_processor_with_spaces(self):
        path = next(self.raw.rglob("cedar-cpu-short-llama.jsonl"))
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), processor="neural engine")))
        self.build()
        self.assertIn(dict(id="neural-engine", label="neural engine"), self.view["processors"])
        self.assertTrue(any(r["processor"] == "neural-engine" for r in self.view["rows"]))

    def test_the_check_reads_the_set_notes_when_the_reader_misses_them(self):
        path = next(self.raw.rglob("cedar-cpu-short-llama.jsonl"))
        row = json.loads(path.read_bytes())
        row["device"]["systemVersion"] = "27.1"
        path.write_text(json.dumps(row))
        notes = path.parent / "session_provenance.txt"
        original = make.read_folders

        def missed(*args):
            result = original(*args)
            notes.write_text("BuildVersion: 26A428\nBuildVersion: 26A5406e\n")
            return result

        with patch.object(make, "read_folders", missed):
            self.build()
        issues = [f for f in self.audit["passes"][0] if "test version" in f["text"]]
        self.assertEqual(len(issues), 1)
        issue, = issues
        self.assertIn(path.stem, issue["launch"])
        self.assertEqual(self.audit["numbers"], [issue["number"]])

    def test_a_second_records_folder_cannot_borrow_the_first_folders_build(self):
        (self.raw / "session_provenance.txt").write_text("BuildVersion: 26A5406e\n")
        extra = self.root / "other"
        extra.mkdir()
        path = next(self.raw.rglob("cedar-cpu-short-llama.jsonl"))
        row = json.loads(path.read_bytes())
        row["device"]["systemVersion"] = "27.1"
        path = self.raw / "first.jsonl"
        path.write_text(json.dumps(dict(row, id="first")))
        (extra / "a.jsonl").write_text(json.dumps(dict(row, id="other")))
        self.build(extra=["--records", extra])
        receipts = json.loads((self.out / "inputs.json").read_bytes())
        self.assertEqual([r["source"] for r in receipts if "test version" in (r["why"] or "")],
                         [path.relative_to(self.raw).as_posix()])
        self.assertTrue(next(r["to"] for r in receipts if r["source"].endswith("other/a.jsonl")))
        self.assertEqual(self.audit["numbers"], [])

    def test_fault_without_a_shared_day(self):
        next(self.raw.rglob("cedar-cpu-short-llama.jsonl")).unlink()

        def wrong(view):
            shown = visible(view)
            self.rid = next(r for v,r in shown if ("day",r) not in shown)
            row = next(r for r in view["rows"] if r["id"] == self.rid)
            row["coverage"]["day"] = [5, 6]
            view["list"] = {v["id"]: [r["id"] for r in view["rows"] if (v["id"], r["id"]) in shown]
                            for v in view["views"]}
            view["totals"] = {v: len(ids) for v,ids in view["list"].items()}

        self.build(wrong)
        lost = {(v, self.rid) for v,ids in self.first["list"].items() if self.rid in ids}
        self.assertEqual(keys(self.view["withheld"]), lost)
        self.assertEqual(keys(self.audit["rows"]), lost)
        self.assertEqual(self.audit["count"], len(lost))
        self.assertNotIn("day", next(r for r in self.view["rows"] if r["id"] == self.rid)["coverage"])
        self.assertEqual(self.view["withheld_parts"], [])
        for v,ids in self.first["list"].items():
            kept = [r for r in ids if r != self.rid]
            self.assertEqual(self.view["list"][v], kept)
            self.assertEqual(self.view["totals"][v], len(kept))
            self.assertEqual(self.view["withheld_of"][v], len(ids))

    def test_an_absent_view_cannot_push_the_loss_over_half(self):
        journal = leave_out.Journal()
        rows = [dict(id=r, cells={"cpu":dict(show={v:{"speed":i} for v in ("newest","fastest")})},
                     coverage={"day":[5,6]}, **dict.fromkeys(leave_out.NAMES, "one"))
                for i,r in enumerate(("a","b"), 1)]
        view = dict(rows=rows, views=[dict(id=v) for v in ("newest","fastest","day")], numbers={})
        journal.begin(view, {}, {})
        self.assertIsNone(journal.collect([dict(row="a", view="day", text="Wrong coverage")]))
        kept, _, _ = journal.filter(view, [], [])
        self.assertNotIn("day", kept["rows"][0]["coverage"])
        self.assertEqual(visible(kept), {("newest","b"), ("fastest","b")})
        self.assertEqual(keys(kept["withheld"]), {("newest","a"), ("fastest","a")})
        self.assertEqual(kept["withheld_of"], {"newest":2, "fastest":2, "day":0})
        reason = journal.collect([dict(row="b", view="newest", text="Wrong coverage")])
        self.assertEqual(reason, "3 of 4 rows left out, more than half")

    def test_previous_page_in_a_later_time_zone(self):
        self.build(self.change, day=2)
        self.build(self.change, day=1)
        self.assertEqual(self.view["withheld"][0]["since"], "2027-01-01")
        self.assertEqual(self.audit["rows"][0]["since"], "2027-01-01")

    def test_no_reason_left_on_a_withheld_row(self):
        def wrong(view):
            cell = next(iter(view["rows"][0]["cells"].values()))
            cell["why"]["*"] = "The run failed"

        self.build(wrong)
        row = self.view["rows"][0]
        self.assertEqual(keys(self.view["withheld"]), {(v["id"],row["id"]) for v in self.view["views"]})
        self.assertFalse(any(c.get("why") for c in row["cells"].values()))

    def test_log_counts_hidden_numbers(self):
        def wrong(view):
            shown = {i for r in view["rows"] for v,rt,m,i in leave_out.shown(r)}
            self.bad = min(set(map(int,view["numbers"])) - shown)
            view["numbers"][str(self.bad)]["values"]["decode_tps"]["v"] = 9876543

        self.build(wrong)
        self.assertEqual(self.audit["numbers"], [self.bad])
        self.assertEqual(self.log.splitlines()[-2:], ["0 rows left out.", "1 hidden number removed."])

    def test_b_since_and_return(self):
        self.build(self.change)
        self.build(self.change, day=2)
        self.assertEqual(self.view["withheld"][0]["since"], "2027-01-01")
        self.build(day=3)
        self.assertEqual(self.view["withheld"], [])
        self.assertNotIn("withheld_day", self.view)

    def half(self, view, n):
        places = sorted(visible(view))
        self.assertFalse(len(places) % 2)
        return [dict(row=r, views=[v], text="bad") for v,r in places[:len(places)//2 + n]]

    def test_c_half(self):
        self.build(draw=lambda v,n: self.half(v, 0) if n == 1 else [])
        self.assertEqual(len(self.view["withheld"])*2, len(visible(self.first)))
        before = files(self.out)
        self.build(draw=lambda v,n: self.half(v, 1) if n == 1 else [], code=1)
        self.assertIn("more than half", self.log)
        self.assertEqual(before, files(self.out))

    def test_shared_fields(self):
        self.build()
        before = files(self.out)

        def wrong(view):
            for name in ("measures", "machines", "processors", "models", "tasks",
                         "runtimes", "conditions", "views"):
                view[name][0]["label"] = "wrong " + name
            del view["measures"][0]["digits"]

        self.build(wrong, code=1)
        findings, = self.audit["passes"]
        self.assertIn("The new page was not published: " + findings[0]["text"], self.log)
        self.assertGreaterEqual(len(findings), 9)
        self.assertFalse(any("replacement" in f for f in findings))
        self.assertFalse(self.audit["parts"])
        self.assertEqual(files(self.out), before)

    def test_all_views(self):
        for views in (["*"], [], ["day", "*"]):
            with self.subTest(views=views):
                def issue(v, n):
                    return [dict(text="common reason", row=v["rows"][0]["id"], views=views)] if n == 1 else []
                self.build(draw=issue)
                rid = self.first["rows"][0]["id"]
                self.assertEqual(keys(self.view["withheld"]), {(v,r) for v,r in visible(self.first) if r == rid})

    def test_input_evidence(self):
        from next.check import stand_in, table
        from next.check.tests.test_table import catalog, launch
        for field in ("bits", "began"):
            with self.subTest(field=field):
                xs = [launch(1, col=4, bits_label="Q4", bits_told=True),
                      launch(2, col=8, bits_label="Q8", bits_told=True)]
                if field == "bits":
                    xs[0]["conditions"]["bits"] = "3"
                else:
                    xs[0]["began"] = "2026-03-09"
                lists = catalog()
                docs = stand_in.produce(xs, lists, dict(orders=False))
                bad, = next(e["to"] for e in docs[2] if e["source"] == "1.json")
                found = table.faults(xs, lists, *docs, dict(orders=False))
                self.assertEqual({e.get("number") for e in found}, {bad})
                j = leave_out.Journal()
                j.begin(docs[0], found.inventory, {})
                j.collect(found)
                self.assertTrue(j.rows)
                self.assertEqual(set(j.rows), j.homes[bad])
                self.assertEqual(j.numbers, {bad})

    def test_record_address_and_swapped_receipts(self):
        from next.check import stand_in, table
        from next.check.tests.test_table import catalog, launch
        xs = [launch(1), launch(2, col=2)]
        lists = catalog()
        docs = stand_in.produce(xs, lists, dict(orders=False))
        a, b = docs[2]
        records = [dict(e, to=[x["id"]]) for e,x in zip(docs[2],xs)]
        where = {x["id"]:e["to"] for e,x in zip(docs[2],xs)}

        def record_issue(launches, files, errors):
            errors.locate(record=(a["source"],a["record"]))
            errors.append("A record disagrees")
            errors.locate()

        def run():
            return table.faults(xs, lists, *docs, dict(orders=False), where=where, records=records)

        with patch.object(table, "check_bits", record_issue):
            issue, = run()
            self.assertEqual(issue["number"], a["to"][0])
            self.assertTrue(issue["row"] and issue["views"])
        a["to"], b["to"] = b["to"], a["to"]
        self.assertTrue(any("shows to" in e["text"] and "row" not in e and "number" not in e for e in run()))

    def test_missing_number(self):
        from next.check import stand_in, table
        from next.check.tests.test_table import catalog, launch
        xs = [launch(1), launch(2, col=2)]
        lists = catalog()
        docs = stand_in.produce(xs[1:], lists, dict(orders=False))
        findings = table.faults(xs, lists, *docs, dict(orders=False))
        missing, = [f for f in findings if "launches ['1'] need one distinct number" in f["text"]]
        self.assertNotIn("number", missing)
        self.assertNotEqual(missing["row"], docs[0]["rows"][0]["id"])
        self.assertEqual(set(missing["views"]), {"newest", "fastest"})
        self.assertFalse(any("number" in f for f in findings))

    def test_drawn_id(self):
        grid = object.__new__(check_drawn.Grid)
        grid.mids, grid.opened, grid.withheld, grid.colour = [], set(), {}, False
        grid.green_boxes, grid.green_by_row = set(), {}
        grid.s = dict(sort="", view="day")
        rows = [dict(id=r, model=r) for r in "ab"]

        def check(ids):
            report = grid.report = check_drawn.Report(buffered=True)
            report.state = grid.s
            report.line = False
            grid.head = lambda th, row, last: report.same("name", th.text(), row["id"], row)
            lines = []
            for rid in ids:
                tr = check_drawn.Element("tr", {"data-line":rid})
                th = check_drawn.Element("th", {"scope":"row"}, tr)
                th.children.append(rid)
                tr.children.append(th)
                lines.append(tr)
            grid.body(rows[:], [], lines, rows[0], set(), [], width=1)
            return [(f.get("row"), f.get("of")) for f in report.findings]

        for ids in ("b", "aab", "cb"):
            with self.subTest(ids=ids):
                self.assertEqual(check(ids), [(None,None)])
        self.assertEqual(check("ba"), [(None,"list")])

    def test_name_collision(self):
        def wrong(view):
            bad, good = view["rows"][:2]
            bad.update({k:good[k] for k in leave_out.NAMES})
        self.build(wrong)
        original = self.clean["rows"][0]
        self.assertEqual(keys(self.view["withheld"]), {(v,r) for v,r in visible(self.clean) if r == original["id"]})
        for key in leave_out.NAMES:
            self.assertEqual(self.view["rows"][0][key], original[key])

    def test_public_omissions(self):
        self.build(self.change)
        before = files(self.out)
        public = leave_out.Journal.public
        for field in ("withheld_of", "since", "withheld", "withheld_parts"):
            def forge(j, view):
                public(j, view)
                if j.rows:
                    if field == "withheld_of":
                        view[field]["day"] -= 1
                    elif field == "since":
                        view["withheld"][0]["since"] = "2026-01-01"
                    elif field == "withheld":
                        view[field].clear()
                    else:
                        view[field].append(dict(of="list", view="day"))
            with self.subTest(field=field), patch.object(leave_out.Journal, "public", forge):
                self.build(self.change, day=2, code=1)
                self.assertIn("The new page was not published:", self.log)
                self.assertTrue(any("withheld" in f["text"] for f in self.audit["passes"][-1]))
                self.assertEqual(files(self.out), before)

    def test_four_passes(self):
        def moving(v,n):
            return [dict(text="moving", row=v["rows"][n-1]["id"], views=["day"])] if n <= 4 else []
        self.build(draw=moving, code=1)
        self.assertEqual(len(self.audit["passes"]), 4)
        self.assertIn("The new page was not published: moving", self.log)
        self.assertFalse(self.out.exists())

    def test_no_list_value(self):
        def wrong(view):
            next(m for m in view["machines"] if m["id"] == mac.M4)["link"] = "wrong"

        self.build(wrong, code=1)
        self.assertIn("The new page was not published:", self.log)
        self.assertEqual(self.audit["rows"], [])
        self.assertFalse(self.out.exists())

    def test_label_changed_during_placement(self):
        original = for_page.place

        def wrong(*args):
            placed = original(*args)
            placed["measures"][0]["label"] = "wrong"
            return placed

        with patch.object(for_page, "place", wrong):
            self.build(code=1)
        self.assertIn("The new page was not published: measures.0.label", self.log)
        self.assertFalse(self.out.exists())

    def test_string_day(self):
        self.build(draw=lambda v,n: [dict(row=v["rows"][0]["id"], views=["day"], text="bad")] if n == 1 else [])
        self.assertIsInstance(self.first["rows"][0]["day"], str)
        self.assertNotIn("day", self.view["rows"][0])
        self.assertEqual(self.view["rows"][1]["day"], self.first["rows"][1]["day"])
        self.assertEqual(self.audit["passes"][-1], [])

    def test_duplicate_row(self):
        self.build(lambda v: v["rows"].append(deepcopy(v["rows"][0])))
        ids = [r["id"] for r in self.view["rows"]]
        self.assertEqual(ids, [r["id"] for r in self.clean["rows"]])
        self.assertEqual(keys(self.view["withheld"]), {(v,r) for v,r in visible(self.clean) if r == ids[0]})
        self.assertFalse(any(r == ids[0] for v,r in visible(self.view)))
        numbers = [i for r in self.view["rows"] for c in r["cells"].values() for i in c["all"]]
        self.assertCountEqual(numbers, map(int, self.view["numbers"]))
        self.assertEqual(self.audit["passes"][-1], [])

    def test_other_receipt(self):
        original = leave_out.receipts

        def forged(inputs, removed):
            original(inputs, removed)
            other = next(e for e in inputs if e["to"] and not e["why"])
            self.source = other["source"]
            other["why"] = "left out by a check"

        with patch.object(leave_out, "receipts", forged):
            self.build(self.change, code=1)
        self.assertIn("The new page was not published:", self.log)
        self.assertFalse(self.out.exists())
        self.assertTrue(any(self.source in f["text"] for f in self.audit["passes"][1]))

    def empty_newest(self, v, n):
        return [dict(row=r, views=[m], text="bad") for m,r in sorted(visible(v)) if m == "newest"]

    def summaries(self, view):
        rows = {v["id"]: [r["id"] for r in view["rows"]] for v in view["views"]}
        view.update(list=rows, totals={v: len(ids) for v,ids in rows.items()})

    def test_d_empty_view(self):
        self.build(self.summaries, self.empty_newest)
        self.assertEqual(self.view["views"], self.first["views"])
        self.assertEqual(self.view["withheld_of"], self.first["totals"])
        self.assertEqual(visible(self.view), {(v,r) for v,r in visible(self.first) if v != "newest"})
        for field in ("list", "totals"):
            self.assertEqual(self.view[field], {v:x for v,x in self.first[field].items() if v != "newest"})
        self.assertEqual(self.audit["passes"][-1], [])

    def test_not_yet_after_empty_view(self):
        next(self.raw.rglob("birch-gpu-short-mlx.jsonl")).unlink()
        self.build(draw=self.empty_newest)
        before, = self.first["not_yet"]
        self.assertEqual((before["at"], before["machine"]), (mac.M4, mac.M5))
        self.assertIn("newest", before["views"])
        remaining = {v:x for v,x in before["views"].items() if v != "newest"}
        self.assertEqual(self.view["not_yet"], [dict(before, views=remaining)])
        self.assertEqual(self.view["views"], self.first["views"])
        self.assertEqual(self.audit["passes"][-1], [])

    def test_build_day_is_private(self):
        self.build(self.change)
        self.assertNotIn("withheld_day", self.view.keys())
        self.assertEqual(self.audit["day"], "2027-01-01")

    def test_e_lists_and_record(self):
        layer = self.root / "lists"
        self.build(extra=["--lists", layer], code=1)
        self.assertIn("cannot be read", self.log)
        layer.mkdir()
        (layer / "options.jsonl").write_text('{"id":"inside","value":"oops"}')
        self.build(extra=["--lists", layer], code=1)
        self.assertIn("inside", self.log)
        self.assertFalse(self.out.exists())
        (self.raw / "bad.jsonl").write_text("{")
        self.build()
        self.assertIn("bad.jsonl", (self.out / "inputs.json").read_text())

    def test_f_parts(self):
        for both in (False, True):
            def totals(view):
                view["totals"] = {"newest": -3}
                view["list"] = {"newest": ["unknown"]}
                if both:
                    self.change(view)
            def faults(v,n):
                return [dict(of=k, views=["newest"], text="wrong "+k)
                        for k in ("totals","list") if v.get(k)]
            self.build(totals, faults)
            for k in ("totals","list"):
                self.assertFalse(self.view.get(k))
                self.assertIn(dict(of=k, view="newest"), self.view["withheld_parts"])
                self.assertIn("wrong "+k, self.report.read_text())
            self.assertEqual(bool(self.view["withheld"]), both)

    def test_g_runtime_sums(self):
        def wrong(v,n):
            return [dict(row=v["rows"][0]["id"], views=["newest"], runtimes=[rt], text="wrong")
                    for rt in ("litert-lm", "llama.cpp")] if n == 1 else []
        self.build(draw=wrong)
        missing = visible(self.first) - visible(self.view)
        self.assertEqual(keys(self.audit["rows"]), missing)
        self.assertEqual(self.audit["count"], len(missing))
        self.assertEqual(self.audit["by_runtime"], {"litert-lm":1, "llama.cpp":1})
        self.assertTrue(self.audit["rows"][0]["hidden"])

    def test_h_shared_number(self):
        self.build(lambda v: self.change(v, 2))
        self.assertEqual(keys(self.view["withheld"]), self.lost)
        self.assertNotIn(str(self.bad), self.view["numbers"])
        for data in files(self.out).values():
            self.assertNotIn(b"9876543", data)
        self.assertIn("left out by a check", (self.out / "inputs.json").read_text())
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                self.assertNotIn(self.bad, cell.get("history", []) + cell.get("all", []))

    def test_h_copies_keep_their_source(self):
        for path in list(self.raw.rglob("*.jsonl")):
            path.with_name("z-copy-" + path.name).write_bytes(path.read_bytes())
        self.build(self.change)
        entries = json.loads((self.out / "inputs.json").read_bytes())
        originals = {r["source"] for r in entries if r["why"] == "left out by a check"}
        self.assertTrue(originals)
        for source in originals:
            copy = next(r for r in entries if r["source"].endswith("z-copy-" + Path(source).name))
            self.assertEqual(copy["went"], "duplicate")
            self.assertNotIn(self.bad, copy["to"])
            self.assertIn("Duplicate of " + source, copy["why"])
            self.assertIn("left out by a check", copy["why"])
        self.assertEqual(self.audit["passes"][-1], [])

    def test_i_drawing(self):
        def drawing(v,n):
            report = check_drawn.Report(buffered=True)
            report.state = {"view":"day"}
            if n == 1:
                report.fault("printed value", 4, 3, v["rows"][0], "mlx")
            return report.findings
        self.build(draw=drawing)
        self.assertEqual(keys(self.view["withheld"]), {("day", self.first["rows"][0]["id"])})

    def test_j_failed_day(self):
        self.build(self.change)
        self.build(day=2, draw=lambda v,n: self.half(v,1), code=1)
        before = self.out / "view.json"
        self.out = self.root / "other"
        self.build(self.change, day=3, extra=["--before", before, "--report", self.report])
        self.assertEqual(self.view["withheld"][0]["since"], "2027-01-01")
        self.assertEqual(keys(self.audit["three_days"]), self.lost)

    def test_k_growing(self):
        def drawing(v,n):
            if n == 2:
                return [dict(row=v["rows"][0]["id"], views=["day"], text="second"),
                        dict(row=next(iter(self.lost))[1], views=["newest"], text="another view")]
            return []
        self.build(self.change, drawing)
        self.assertEqual(len(self.rounds), 3)
        self.assertEqual(len(keys(self.view["withheld"])), 3)
        self.assertEqual(len(self.audit["passes"]), 3)

    def test_k_history_after_placement(self):
        original = for_page.place

        def reappear(*args):
            view = original(*args)
            if view.get("withheld"):
                row = next(r for r in view["rows"] if r["id"] == next(iter(self.lost))[1])
                row["cells"]["llama.cpp"].setdefault("history", []).append(self.bad)
            return view

        with patch.object(for_page, "place", reappear):
            self.build(self.change)
        self.assertEqual(len(self.rounds), 3)
        self.assertEqual(keys(self.view["withheld"]), self.lost)
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                self.assertNotIn(self.bad, cell.get("history", []))

    def test_k_subtract_only_the_missing_places(self):
        def summaries(view):
            self.summaries(view)
            self.change(view)

        self.build(summaries)
        self.assertEqual(self.view["withheld_parts"], [])
        for v,ids in self.view["list"].items():
            self.assertEqual(self.view["totals"][v], len(ids))
            self.assertEqual(set(ids), {r for mode,r in visible(self.view) if mode == v})

    def test_l_repeat(self):
        self.build(draw=lambda v,n: [dict(row=v["rows"][0]["id"], views=["day"], text="repeated")], code=1)
        self.assertEqual(len(self.rounds), 2)
        self.assertIn("The new page was not published: repeated", self.log)

    def test_repeat_with_new_finding(self):
        def draw(v, n):
            if n > 2:
                return []
            return [dict(row=r["id"], views=["day"], text="still wrong") for r in v["rows"][:n]]
        self.build(draw=draw, code=1)
        self.assertEqual(len(self.rounds), 2)
        self.assertEqual(len(self.audit["passes"][-1]), 2)
        self.assertIn("The new page was not published: still wrong", self.log)

    def test_m_all_fifty(self):
        report = check_drawn.Report(buffered=True)
        for i in range(50):
            report.fault("printed value", 1, 2, {"id":str(i)}, "a")
        self.assertEqual({e["row"] for e in report.findings}, set(map(str,range(50))))

    def test_n_inventory(self):
        def missing(view):
            row = view["rows"].pop()
            self.removed = row
            other = deepcopy(row)
            other["id"] = "page-only"
            # A distinct extra row, separate from the name collision tested above.
            other["machine"] = next(m["id"] for m in view["machines"] if m["id"] not in (mac.M4, mac.M5))
            other.pop("coverage", None)
            for c in other["cells"].values():
                c["show"].pop("day", None)
                c.setdefault("why", {})["day"] = "Not measured yet"
            view["rows"].append(other)
        self.build(missing)
        self.assertEqual(self.view["withheld_of"], {"day":10, "newest":11, "fastest":11})
        row, = [r for r in self.view["rows"] if r["id"] == self.removed["id"]]
        self.assertEqual(row["machine"], self.removed["machine"])
        self.assertFalse(row["cells"])

    def test_o_clean(self):
        self.build()
        self.assertEqual(self.view["withheld"], [])
        self.assertEqual(self.view["withheld_parts"], [])
        self.assertEqual(self.view["withheld_of"], dict.fromkeys(("newest","day","fastest"),10))
        self.assertEqual(self.view.keys() - self.clean.keys(),
                         {"changes","withheld","withheld_parts","withheld_of"})
        self.assertEqual(len(self.rounds), 1)

    def test_p_repeatable(self):
        self.build(self.change)
        expected = files(self.out)
        expected.pop(make.MANIFEST)
        audit = self.report.read_bytes()
        self.out = self.root / "other"
        self.build(self.change, extra=["--report", self.report])
        got = files(self.out)
        got.pop(make.MANIFEST)
        self.assertEqual(got, expected)
        self.assertEqual(audit, self.report.read_bytes())

    def test_unlocated(self):
        self.build(draw=lambda v,n: [dict(text="unlocated")], code=1)
        self.assertIn("The new page was not published: unlocated", self.log)
        self.assertEqual(self.audit["parts"], [])

    def test_a_private_word_in_the_output_stops_publication(self):
        path = next(self.raw.rglob("cedar-gpu-long-new-0.jsonl"))
        private = "serial number: zq77341"
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), program=private)) + "\n")
        self.build()
        receipt, = [e for e in self.view["left_out"] if e["source"].endswith(path.name)]
        self.assertEqual(receipt["launches"], 0)
        self.assertEqual(receipt["why"], "A word in this record is not for publication.")
        before = files(self.out)
        read_folders = make.read_folders

        def leak(*args):        # in the data itself: a file that differs from the data stops the page earlier
            *rest, folders = read_folders(*args)
            return *rest, dict(folders, other=private)

        with patch.object(make, "read_folders", leak):
            self.build(day=2, code=1)
        self.assertIn("Private home folder or serial number in folders.json", self.log)
        self.assertNotIn("zq77341", self.log + self.report.read_text())
        self.assertEqual(files(self.out), before)

    def test_private(self):
        self.build()
        before = files(self.out)
        place = for_page.place

        def late(*args):
            view = place(*args)
            view["rows"][0]["other"] = "serial number: zq77341"
            return view

        with patch.object(for_page, "place", late):
            self.build(code=1)
        self.assertIn("The new page was not published:", self.log)
        self.assertNotIn("zq77341", self.log + self.report.read_text())
        self.assertEqual(files(self.out), before)


if __name__ == "__main__":
    unittest.main()
