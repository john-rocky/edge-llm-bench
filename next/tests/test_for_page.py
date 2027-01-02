"""What next/for_page.py lays into a table that is chosen already."""
from pathlib import Path
import copy
import subprocess
import sys
import json
import re
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import for_page, read_lists

STEPS = [[99.95, 0], [9.995, 1], [0, 2]]


def view(**more):
    return dict(numbers={}, rows=[], runtimes=[], measures=[], views=[], conditions=[], **more)


def number(runtime="a", **more):
    return dict(runtime=runtime, release="1", order=None, source="", **more)


class PromptClocks(unittest.TestCase):
    def test_recorded_clocks_of_shown_and_older_numbers(self):
        from next import read
        from next.choose import choose
        from scripts.frozen_records import unpack
        root = Path(__file__).resolve().parents[2]
        book = read_lists.read(root / "next/lists")
        with TemporaryDirectory() as folder:
            unpack(root / "scripts/testdata/records", Path(folder))
            launches, _ = read.read(Path(folder) / "results/raw", book)
        timed = [(p["values"], p["prompt_tokens"]) for x in launches for p in x["passes"] if p.get("first_text") and "prefill_tps" in p["values"]]
        self.assertTrue(timed)
        for values, tokens in timed:
            self.assertAlmostEqual(values["prefill_tps"]["v"] * values["ttft_ms"]["v"] / 1000, tokens, delta=tokens * 1e-4)
        page, _, where = choose(launches, book)
        clocks = {str(i): x["first_token"]["window"] for x in launches if isinstance(where[x["id"]], list) for i in where[x["id"]]}
        self.assertEqual(len(clocks), 26)
        for key, n in page["numbers"].items():
            self.assertEqual(n.get("first_text", False), clocks[key] == "call to first text", n["source"])
        # Three rows show only text clocks but have a package time in Details.
        self.assertEqual(sum(bool(row.get("first_text")) for row in page["rows"]), 3)
        self.assertEqual(sum(bool(row.get("mixed_clocks")) for row in page["rows"]), 5)


class NewReleases(unittest.TestCase):
    def setUp(self):
        self.data = view(made={"at": "2027-01-02T00:15:00+09:00"})
        self.data.update(machines=[dict(id="studio", kind="Mac"), dict(id="book", kind="Mac")],
                         processors=[dict(id="gpu"), dict(id="cpu")], views=[dict(id="newest"), dict(id="fastest")],
                         runtimes=[dict(id="llama.cpp", label="llama.cpp"), dict(id="mlx", label="MLX")])
        self.old = dict(runtime="llama.cpp", release="b9", order=[9], day="2026-12-01")
        self.new = dict(self.old, release="b10", order=[10], day="2026-12-27")
        self.entry = dict(machine="studio", processor="gpu", runtime="llama.cpp", release="b10", since="2026-12-27")
        self.base = dict(machine="kind:Mac", runtime="llama.cpp", release="b9")
        self.move = dict(self.base, release="b10", since="2027-01-01")

    def row(self, *numbers, machine="studio", processor="gpu", runtime="llama.cpp"):
        ids = []
        for n in numbers:
            ids.append(len(self.data["numbers"]) + 1)
            self.data["numbers"][str(ids[-1])] = dict(n, runtime=runtime)
        cell = dict(all=ids, show={"newest": {"decode": ids[0]}, "fastest": {"decode": ids[-1]}})
        self.data["rows"].append(dict(id=str(ids[0]), machine=machine, processor=processor, cells={runtime: cell}))

    def made(self, **lists):
        return for_page.add(copy.deepcopy(self.data), [], lists)

    def test_six_days_across_new_year_and_only_fastest_shows_it(self):
        self.row(self.old, self.new)
        self.assertEqual(self.made().get("new_releases"), [self.entry])

    def test_seven_days_since_the_first_number_in_any_row(self):
        self.row(self.new, self.old)
        self.assertEqual(self.made().get("new_releases"), [self.entry])
        self.row(dict(self.new, day="2026-12-26"))
        self.assertNotIn("new_releases", self.made())

    def test_one_release_or_two_first_measured_on_the_same_day(self):
        self.row(self.new)
        self.row(self.new, dict(self.old, day=self.new["day"]), machine="book")
        self.assertNotIn("new_releases", self.made())
        self.row(self.old)
        self.assertEqual(self.made().get("new_releases"), [self.entry])

    def test_only_the_highest_order_and_no_future_days(self):
        self.row(self.new, dict(self.new, release="tomorrow", day="2027-01-03", order=[20]), self.old)
        self.assertEqual(self.made().get("new_releases"), [self.entry])
        self.data["numbers"]["2"]["day"] = "2026-12-15"
        self.assertNotIn("new_releases", self.made())

    def test_the_day_is_the_one_written_beside_the_number(self):
        self.row(dict(self.old, began="2026-12-02"), dict(self.new, began="2026-12-28"))
        self.assertEqual(self.made().get("new_releases"), [dict(self.entry, since="2026-12-28")])
        self.data["numbers"]["2"]["began"] = "2027-01-03"
        self.assertNotIn("new_releases", self.made())
        self.data["numbers"]["2"]["began"] = None
        self.assertEqual(self.made()["new_releases"], [self.entry])

    def test_unordered_counts_as_another_release_only(self):
        self.row(dict(self.old, order=None), self.new, dict(self.new, release="build", day="2027-01-01", order=None))
        self.assertEqual(self.made().get("new_releases"), [self.entry])
        self.data["numbers"]["2"]["order"] = None
        self.assertNotIn("new_releases", self.made())

    def test_two_names_of_one_release(self):
        """The Python package says 10 where the source says b10. What was measured under the other name keeps its day."""
        self.row(self.old, dict(self.new, day="2026-12-10"), dict(self.new, release="10"))
        self.assertNotIn("new_releases", self.made())
        self.data["numbers"]["2"]["day"] = "2026-12-28"
        self.assertEqual(self.made()["new_releases"], [self.entry])

    def test_apart_and_withheld_cannot_supply_a_first_day(self):
        self.row(self.new, dict(self.new, day="2026-12-01", apart="set aside"), self.old)
        self.row(dict(self.new, day="2026-12-03"))
        self.data["withheld"] = [dict(view=v["id"], row="4", since="2027-01-01") for v in self.data["views"]]
        self.assertEqual(self.made().get("new_releases"), [self.entry])
        self.data["numbers"]["3"]["apart"] = "set aside"
        self.assertNotIn("new_releases", self.made())

    def test_words_alone_do_not_set_a_number_apart(self):
        self.row(self.new, dict(self.old, words=["also measured"]))
        self.data["kept_beside"] = [dict(why="also measured")]
        self.assertEqual(self.made()["new_releases"], [self.entry])

    def test_programs_and_places_in_list_order(self):
        self.row(self.new, self.old, machine="book")
        self.row(self.new, self.old, processor="cpu")
        for program in ("mlx-swift", "mlx-lm"):
            self.row(dict(self.new, program=program), dict(self.old, program=program), runtime="mlx")
        self.row(self.new, self.old)
        lists = {"runtimes": {"mlx": {"counted_apart": ["mlx-lm", "mlx-swift"]}}}
        py, swift = [dict(self.entry, runtime="mlx", program=p) for p in ("mlx-lm", "mlx-swift")]
        move = dict(self.move, runtime="mlx", program="mlx-lm", processor="gpu", release="b9")
        self.assertEqual(self.made(**lists, standards=[move]).get("new_releases"), [
            self.entry, dict(py, release="b9", since=self.old["day"], regular_since=move["since"]), swift,
            dict(self.entry, processor="cpu"), dict(self.entry, machine="book")])

    def test_a_program_beside_those_counted_apart(self):
        name = self.entry["runtime"]
        lists = {"runtimes": {name: {"counted_apart": ["engine-gpu"]}, "engine-gpu": {"runtime": name, "optional": True}}}
        for processor, program in (("cpu", "engine-cli"), ("gpu", "engine-gpu")):
            self.row(dict(self.new, program=program), dict(self.old, program=program), processor=processor)
        main, gpu = dict(self.entry, processor="cpu"), dict(self.entry, program="engine-gpu")
        self.assertEqual(self.made(**lists).get("new_releases"), [gpu, main])
        # The line without a program or processor belongs to the first one.
        self.assertEqual(self.made(**lists, standards=[self.base, self.move]).get("new_releases"),
                         [gpu, dict(main, regular_since=self.move["since"], before="b9")])
        # Shared and separate orders can both advance on the same processor.
        self.row(dict(self.new, day="2026-12-29"), self.old)
        made = self.made(**lists)
        self.assertEqual(made["runtimes"][0]["counted_apart"], ["engine-gpu"])
        self.assertEqual(made["new_releases"], [gpu, dict(self.entry, since="2026-12-29"), main])

    def test_regular_move_to_a_release_measured_weeks_ago(self):
        self.row(dict(self.new, day="2026-12-10"), self.old)
        self.assertEqual(self.made(standards=[self.base, self.move]).get("new_releases"),
                         [dict(self.entry, since="2026-12-10", regular_since="2027-01-01", before="b9")])
        for lines in ([self.base], [dict(self.move, since="2026-12-26")], [dict(self.move, since="2027-01-03")]):
            self.assertNotIn("new_releases", self.made(standards=lines))

    def test_before_needs_a_number_of_this_runtime(self):
        self.row(self.new)
        self.row(self.old, runtime="mlx")
        lines = [self.base, self.move]
        moved = dict(self.entry, regular_since=self.move["since"])
        self.assertEqual(self.made(standards=lines)["new_releases"], [moved])
        self.row(self.old, processor="cpu")
        self.assertEqual(self.made(standards=lines)["new_releases"], [dict(moved, before="b9")])

    def test_program_move_looks_for_before_in_its_own_release_order(self):
        self.row(self.old)
        self.row(dict(self.new, program="mlx-swift"), runtime="mlx")
        runtimes = {"mlx": {"counted_apart": ["mlx-lm", "mlx-swift"]}, "mlx-swift": {"runtime": "mlx"}}
        lines = [dict(line, runtime="mlx-swift") for line in (self.base, self.move)]
        moved = dict(self.entry, runtime="mlx", program="mlx-swift", regular_since=self.move["since"])
        self.assertEqual(self.made(runtimes=runtimes, standards=lines)["new_releases"], [moved])
        self.row(dict(self.old, program="mlx-lm"), runtime="mlx")
        self.assertEqual(self.made(runtimes=runtimes, standards=lines)["new_releases"], [moved])
        self.row(dict(self.old, program="mlx-swift"), runtime="mlx", machine="book")
        self.assertEqual(self.made(runtimes=runtimes, standards=lines)["new_releases"], [dict(moved, before="b9")])

    def test_own_standard_holds_while_the_kind_moves(self):
        self.row(self.new, self.old)
        self.row(self.new, self.old, machine="book")
        lines = [self.move, dict(self.base, machine="studio")]
        self.assertEqual(self.made(standards=lines)["new_releases"],
                         [self.entry, dict(self.entry, machine="book", regular_since=self.move["since"])])

    def test_step_back_for_the_kind_after_a_move_on_one_machine(self):
        for machine in ("book", "studio"):
            self.row(self.new, self.old, machine=machine)
        self.row(dict(self.old, release="b8", order=[8]), machine="book")
        back = dict(self.base, since="2027-01-02")
        lines = [back, dict(self.move, machine="studio"), dict(self.base, release="b8"),
                 dict(self.move, since="2027-01-03")]
        entry = dict(self.entry, since=self.old["day"], release="b9", regular_since=back["since"])
        self.assertEqual(self.made(standards=lines).get("new_releases"),
                         [dict(self.entry, regular_since=self.move["since"], before="b8"),
                          dict(entry, machine="book", before="b8")])

    def test_processor_wins_on_the_same_day(self):
        self.row(self.new, self.old)
        self.row(self.new, self.old, processor="cpu")
        lines = [self.move, dict(self.move, processor="gpu", release="b9")]
        moved = dict(self.entry, regular_since=self.move["since"])
        self.assertEqual(self.made(standards=lines).get("new_releases"),
                         [dict(moved, release="b9", since=self.old["day"]), dict(moved, processor="cpu")])

    def test_one_history_and_the_day_before_each_change(self):
        from next import standard
        self.row(self.new, self.old)
        self.row(self.new, self.old, machine="book")
        first = dict(self.move, machine="*", since="2026-12-31")
        lines = [dict(self.base, machine="*"), first, self.move, dict(self.move, machine="studio", since="2027-01-02")]
        with patch.object(standard, "history", wraps=standard.history) as history, \
                patch.object(standard, "for_place", wraps=standard.for_place) as lookup:
            entries = self.made(standards=lines)["new_releases"]
        history.assert_called_once()
        self.assertEqual(lookup.call_count, 7)
        self.assertEqual(entries, [dict(self.entry, machine=m, regular_since=first["since"], before="b9")
                                   for m in ("studio", "book")])

    def test_broken_standard_keeps_first_measurement(self):
        self.row(self.new, self.old)
        with TemporaryDirectory() as folder:
            lines = [self.base, self.move, dict(self.move, since="2026-12-32")]
            Path(folder, "standards.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
            lists = read_lists.read(Path(for_page.__file__).parent / "lists", folder)
            self.assertEqual(for_page.new_releases(self.data, lists), [self.entry])

    def test_import_both_ways(self):
        folder = Path(for_page.__file__).parent
        script = """
import sys, json
sys.path.insert(0, sys.argv[1])
from importlib import import_module
page = import_module(sys.argv[2] + "for_page")
lists = import_module(sys.argv[2] + "read_lists").read(sys.argv[3], sys.argv[4])
print(json.dumps(page.new_releases(json.load(sys.stdin), lists)))
"""
        self.data["machines"][0]["id"] = "Mac16,9"
        self.row(self.new, self.old, machine="Mac16,9")
        with TemporaryDirectory() as overlay:
            lines = [self.base, self.move, dict(self.base, machine="Mac16,9", release="b10"),
                     dict(self.move, machine="Mac16,9", release="b9")]
            Path(overlay, "standards.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
            for path, prefix in ((folder.parent, "next."), (folder, "")):
                with self.subTest(prefix=prefix):
                    run = subprocess.run([sys.executable, "-IB", "-c", script, path, prefix, folder / "lists", overlay],
                                         input=json.dumps(self.data), capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertEqual(json.loads(run.stdout), [dict(self.entry, machine="Mac16,9", release="b9",
                                     since=self.old["day"], before="b10", regular_since=self.move["since"])])

    def test_same_release_twice(self):
        self.row(self.new, self.old)
        first = dict(self.move, machine="studio", since="2026-12-30")
        self.assertEqual(self.made(standards=[self.base, self.move, first])["new_releases"],
                         [dict(self.entry, regular_since=first["since"], before="b9")])
        self.assertEqual(self.made(standards=[dict(self.base, release="b10"), self.move])["new_releases"],
                         [self.entry])

    def test_missing_and_empty_list(self):
        self.row(self.new, self.old)
        self.assertEqual(self.made(), self.made(standards=[]))
        self.assertEqual(self.made().get("new_releases"), [self.entry])
        self.data.update(new_releases=[self.entry], rows=[])
        self.assertNotIn("new_releases", self.made())

    def test_sample(self):
        sample = Path(for_page.__file__).parent / "page/samples/41-new-releases.json"
        self.data = json.loads(sample.read_text(encoding="utf-8"))
        expected = self.data.pop("new_releases")
        gpu = dict(self.base, machine="book", processor="gpu")
        lines = [gpu, dict(gpu, release="b10", since="2027-01-01"), dict(gpu, processor="cpu", since="2027-01-02")]
        runtimes = {"llama.cpp": {}, "mlx": {"counted_apart": ["mlx-lm", "mlx-swift"]}}
        self.assertEqual(self.made(runtimes=runtimes, standards=lines).get("new_releases"), expected)


class ForPage(unittest.TestCase):
    def test_links(self):
        ways = [{"label": "Older page", "link": "https://example.com/older"}, {"label": "Records", "link": "https://example.com/records"}]
        lists = {"options": {"links": {"id": "links", "value": ways}}}
        before = copy.deepcopy(lists)
        made = for_page.add(view(), [], lists)
        self.assertEqual(made["links"], ways)
        made["links"][0]["label"] = "changed later"
        self.assertEqual(lists, before)
        for none in ({}, {"options": {}}, {"options": {"links": {"id": "links", "value": []}}}):
            self.assertNotIn("links", for_page.add(view(links=[{"label": "from before"}]), [], none))

    def test_a_measure_has_digits_without_the_list(self):
        """Supply default precision only when the measures list is absent. Leave missing digits in an existing list for validation."""
        given = dict(view(), measures=[dict(id="rate", label="rate", better="high"), dict(id="lag", label="lag", better="low", digits=0)])
        self.assertEqual([m.get("digits") for m in for_page.add(copy.deepcopy(given), [], {})["measures"]], [STEPS, 0])
        self.assertEqual([m.get("digits") for m in for_page.add(copy.deepcopy(given), [], {"measures": {}})["measures"]], [None, 0])

    def test_a_command_is_one_text(self):
        cases = {
            ("run", "--file", "/Users/ada/a b.gguf", "/home/ada/x", "--out=/Users/ada/z"): 'run --file "~/a b.gguf" ~/x --out=~/z',
            ("C:\\Users\\ada\\y.gguf", "D:\\Users\\Ada L\\my files\\y", "C:/Users/ada/y", "/mnt/c/Users/ada/y"): '~\\y.gguf "~\\my files\\y" ~/y ~/y',
            ("--prompt", 'Say "hi"\nnow\r\nor later', "", 4): '--prompt "Say \\"hi\\"\\nnow\\nor later" "" 4',
            ("--dir", "/Users/ada", "--at=/home/ada"): "--dir ~ --at=~",
            ("/data/home/ada/x", "/data/Users/ada", "./Users/ada/x", "/homes/ada/x", "~/Users/x"): "/data/home/ada/x /data/Users/ada ./Users/ada/x /homes/ada/x ~/Users/x",
            ("--text", "In /home/ada and in /home/bob/x."): '--text "In ~ and in ~/x."',
            # the checkout of this program, whatever its folder is called, is where a command starts; a folder for passing files has its usual name
            ("/Users/ada/code/edge-llm-bench/scripts/run.py", "--out=/home/ada/w/edge-llm-bench-wt-new.2/results/a b.json", "--root", "/Users/ada/code/edge-llm-bench-x"): 'scripts/run.py "--out=results/a b.json" --root .',
            ("C:\\Users\\ada\\edge-llm-bench\\models\\y.gguf", "/Users/ada/not-edge-llm-bench/x", "/Users/ada/edge-llm-benchmark/x"): 'models\\y.gguf ~/not-edge-llm-bench/x ~/edge-llm-benchmark/x',
            ("--stage", "/var/folders/ab/c_d0000gn/T/stage-1/m", "/private/var/folders/a/b/T/z"): "--stage $TMPDIR/stage-1/m $TMPDIR/z",
        }
        for given, said in cases.items():
            with self.subTest(given=given):
                self.assertEqual(for_page.add(dict(view(), numbers={"1": number(command=list(given))}), [], {})["numbers"]["1"]["command"], said)
        old = "old --file /Users/ada/models/a b.gguf 'C:\\Users\\ada\\y' --at \"/home/ada\" x  y"
        made = for_page.add(dict(view(), numbers={"1": number(command=old), "2": number()}, left_out=[{"what": "x", "command": ["/home/ada/run"]}]), [], {})
        self.assertEqual(made["numbers"]["1"]["command"], "old --file ~/models/a b.gguf '~\\y' --at \"~\" x  y")
        self.assertNotIn("command", made["numbers"]["2"])
        self.assertEqual(made["left_out"][0]["command"], "~/run")

    def test_a_cell_without_a_number_may_have_no_list(self):
        for nothing in ({}, {"all": None}, {"all": []}):
            data = dict(view(), rows=[{"id": "r", "machine": "m", "cells": {"a": dict(nothing, why={"*": "never tried"})}}], runtimes=[{"id": "a", "label": "A"}])
            made = for_page.place(for_page.add(copy.deepcopy(data), [], {}), {})
            self.assertEqual(made["rows"][0]["cells"], data["rows"][0]["cells"])

    def test_a_group_has_the_measures_of_this_table(self):
        """The page stops at a group with an unknown measure, with fewer than two or with the name of a measure; a table of other records may have any of the three."""
        groups = {i: {"id": i, "label": i.title(), "measures": list(ms)} for i, ms in (("both", "ab"), ("more", "abc"), ("one", "ac"), ("none", "cd"), ("a", "ab"))}
        data = view()
        data["measures"] = [{"id": i, "label": i, "better": "high", "digits": STEPS} for i in "ab"]
        made = for_page.add(copy.deepcopy(data), [], {"together": groups})
        self.assertEqual([(g["id"], g["measures"]) for g in made["together"]], [("both", ["a", "b"]), ("more", ["a", "b"])])
        made["together"][0]["measures"].append("x")
        self.assertEqual(groups["both"]["measures"], ["a", "b"])
        self.assertNotIn("together", for_page.add(copy.deepcopy(data), [], {"together": {i: groups[i] for i in ("one", "none", "a")}}))

    def test_measures_without_an_order(self):
        """No mark between two runtimes and no sentence comes from such a measure; a sentence names its measures unless its reason holds for all with an order."""
        names = {"speed": "Decode", "first": "First token", "memory": "Memory"}
        data = view(together=None)
        data.update(runtimes=[{"id": i, "label": i.upper()} for i in "ab"], measures=[{"id": i, "label": x, "better": "high", "digits": STEPS} for i, x in names.items()], views=[{"id": "newest"}],
                    numbers={"1": number("a", values={m: {"v": 11} for m in names}), "2": number("b", values={m: {"v": 10} for m in names})},
                    rows=[{"id": "r", "cells": {r: {"all": [i], "show": {"newest": dict.fromkeys(names, i)}} for i, r in ((1, "a"), (2, "b"))}}])
        pair = lambda m, order, **more: dict(row="r", view="newest", measure=m, a=1, b=2, may=order != "open", order=order, why="too few runs" if order == "open" else "", **more)
        lists = {"measures": {"speed": {"id": "speed"}, "first": {"id": "first", "between": True}, "memory": {"id": "memory", "between": False}}}
        for given, sentences, marks in (
                ([pair("speed", "open"), pair("first", "open")], ["A and B: too few runs"], None),
                ([pair("speed", "open"), pair("first", "a")], ["A and B, Decode: too few runs"], ["first"]),
                ([pair("speed", "a"), pair("first", "a"), pair("memory", "a")], None, ["speed", "first"]),
                ([pair("speed", "a"), pair("first", "a"), pair("memory", "open")], None, ["speed", "first"])):
            made = for_page.add(copy.deepcopy(data), given, lists)
            with self.subTest(given=[(p["measure"], p["order"]) for p in given]):
                self.assertEqual([m.get("between") for m in made["measures"]], [None, None, False])
                self.assertEqual(made["rows"][0].get("open", {}).get("newest"), sentences)
                self.assertEqual(made["rows"][0]["cells"]["a"].get("best_in", {}).get("a~b", {}).get("newest"), marks)
                self.assertEqual(list(made["rows"][0].get("gap", {}).get("all", {}).get("newest", {})), marks or [])

    def distances(self, given, better="high", own=90, **values):
        """A row of three runtimes, of which `a` stands first: number 1 is its own, 2 and 3 are the shown ones of `b` and `c`, 4 and 5 older ones of them that the view does not show.
        given = (a, b, may), or in the place of may the side that is ahead by the values alone, where the ends of an estimate leave the order open: such a pair is compared."""
        values = {1: own, **{int(k[1:]): x for k, x in values.items()}}
        runtime = {1: "a", 2: "b", 3: "c", 4: "b", 5: "c"}
        data = view(orders=True)
        data.update(runtimes=[{"id": i, "label": i.upper()} for i in "abc"], measures=[{"id": "m", "label": "M", "better": better, "digits": STEPS}], views=[{"id": "newest"}],
                    numbers={str(i): number(runtime[i], values={"m": {"v": x}}) for i, x in values.items()},
                    rows=[{"id": "r", "cells": {r: {"all": [i for i in values if runtime[i] == r], "show": {"newest": {"m": i}}} for r, i in (("a", 1), ("b", 2), ("c", 3)) if i in values}}])
        pairs = [dict(row="r", view="newest", measure="m", a=a, b=b, may=may is True, order="same" if may is True else "open", why={True: "", False: "too few runs"}.get(may, "an estimate that does not decide it"),
                      **({"strongest": True} if b > 3 else {}), **({} if isinstance(may, bool) else {"for_best": may})) for a, b, may in given]
        return for_page.add(data, pairs, {})["rows"][0]

    def test_why_no_distance_stands_there(self):
        """Only what is not compared is said, with the two runtimes and the reason. Two that only an estimate keeps from an order are compared: their distance stands there."""
        def made(given, **values):
            row = self.distances(given, **values)
            for compare in set(row.get("gap", {})) & set(row.get("refused", {})):
                self.fail(f"{compare}: a distance, and why there is none")
            return {c: table["newest"]["m"] for c, table in row.get("refused", {}).items()}
        few = "{}: too few runs".format
        self.assertEqual(made([(1, 2, False), (1, 3, False)], n2=100, n3=80), {"all": [few("A and B"), few("A and C")], "a~b": [few("A and B")], "a~c": [few("A and C")]})
        self.assertEqual(made([(1, 2, False), (1, 3, True)], n2=100, n3=80), {"all": [few("A and B")], "a~b": [few("A and B")]})          # the best other one may not be compared
        self.assertEqual(made([(1, 2, False), (1, 3, True)], n2=70, n3=80), {"a~b": [few("A and B")]})          # with all of them the best other one may be: its distance stands there
        self.assertEqual(made([(1, 2, True), (1, 5, "b"), (1, 3, True)], n2=100, n3=80, n5=120), {})          # a hidden one is ahead: not a word
        self.assertEqual(made([(1, 2, False), (1, 3, True), (1, 5, "b")], n2=70, n3=80, n5=120), {"a~b": [few("A and B")]})
        self.assertEqual(made([(1, 2, "b"), (1, 3, "a")], n2=100, n3=80), {})
        self.assertEqual(made([(1, 2, "b"), (1, 3, False)], n2=100, n3=120), {"all": [few("A and C")], "a~c": [few("A and C")]})
        self.assertEqual(made([(2, 3, False)], n2=100, n3=80), {})          # of two others
        self.assertEqual(made([(1, 2, True), (1, 3, True)], n2=100, n3=80), {})

    def test_right_answers_between_two(self):
        """Beside a mark between two runtimes stands how many answers of the other one are right, where that is more than 5 of 100 more; the words for all runtimes name the best of all, which may be a third."""
        def made(own, other, beside=(), order="b", lists={}, hidden=False):
            data = view()
            data.update(runtimes=[{"id": i, "label": i.upper()} for i in "ab"], measures=[{"id": "m", "label": "M", "better": "high", "digits": STEPS}], views=[{"id": "newest"}],
                        numbers={str(i): number(r, values={"m": {"v": x}}, answers=said) for i, r, x, said in ((1, "a", 90, other), (2, "b", 100, own))},
                        rows=[{"id": "r", "machine": "m1", "cells": {r: {"all": [i], "show": {"newest": {"m": i}}} for i, r in ((1, "a"), (2, "b"))}}])
            data["rows"][0]["cells"]["b"]["beside"] = {"newest": list(beside)}
            before = copy.deepcopy(data)
            pairs = [dict(row="r", view="newest", measure="m", a=1, b=2, may=True, order=order, why="")]
            if hidden:          # the shown number of the other runtime has no answers told, a stronger one that the view hides has
                data["numbers"].update({"1": number("a", values={"m": {"v": 90}}), "3": number("a", values={"m": {"v": 99}}, answers=other)})
                before = copy.deepcopy(data)
                pairs.append(dict(pairs[0], a=3, strongest=True))
            made = for_page.add(data, pairs, lists)
            self.assertEqual({r: cell.get("beside") for r, cell in made["rows"][0]["cells"].items()}, {r: cell.get("beside") for r, cell in before["rows"][0]["cells"].items()})
            placed = for_page.place(made, lists)
            return {r: cell["beside_in"] for r, cell in placed["rows"][0]["cells"].items() if "beside_in" in cell}
        said = {"text": "answers right: 126 of 300; A: 152 of 300", "measure": "m"}
        few, many = "126 of 300 right, by the same test", "152 of 300 right, by the same test"
        self.assertEqual(made(few, many), {"b": {"a~b": {"newest": [said]}}})
        self.assertEqual(made(few, many, lists={"words": {1: {"text": "answers right: *", "place": "head"}}}), {"b": {"a~b": {"newest": [dict(said, head=True)]}}})
        self.assertEqual(made(few, many, beside=[dict(said, text="answers right: 126 of 300; C: 167 of 300")]), {"b": {"a~b": {"newest": [said]}}})
        self.assertEqual(made(few, many, beside=[said]), {})          # the words for all runtimes say it already
        self.assertEqual(made(few, "141 of 300 right, by the same test"), {})          # 5 of 100 more is not more than 5
        self.assertEqual(made(few, None), {})
        self.assertEqual(made(few, many, order="a"), {})          # no mark, nothing to say
        self.assertEqual(made(many, few), {})
        self.assertEqual(made(few, many, hidden=True), {"b": {"a~b": {"newest": [dict(said, text="answers right: 126 of 300; A, in a number that is not shown: 152 of 300")]}}})

    def test_two_earlier_machines_behind_a_newer_one(self):
        """Compare each earlier machine separately with the newer one in list order. Count results shown by the newer machine in any view."""
        def row(machine, task, model, **shown):
            return {"id": f"{machine} {task} {model}", "machine": machine, "processor": "gpu", "task": task, "model": model, "condition": "4bit",
                    "cells": {runtime: {"show": {view: {"decode_tps": 1} if there else {} for view, there in views.items()}} for runtime, views in shown.items()}}
        def view(rows):
            ids = lambda names: [{"id": name, "label": name} for name in names.split()]
            return {"machines": ids("new old older"), "processors": ids("cpu gpu"), "tasks": ids("t1 t2"), "views": ids("newest day"), "models": ids("m1 m2"),
                    "runtimes": ids("a b c"), "measures": [dict(id="decode_tps", label="decode_tps", digits=STEPS)], "conditions": ids("4bit"), "numbers": {"1": {"runtime": "a", "release": "r", "order": None, "day": "2026-12-30", "values": {"decode_tps": {"v": 1}}}}, "rows": rows}
        both, newest = dict(newest=True, day=True), dict(newest=True, day=False)
        rows = [row("new", "t1", "m1", a=both, b=newest), row("new", "t2", "m2", a=both), row("old", "t1", "m1", a=both, b=both), row("old", "t1", "m2", c=newest, b=newest),
                row("older", "t1", "m1", a=newest), row("older", "t2", "m1", c=both)]
        lists = {"machines": {"new": {"id": "new"}, "old": {"id": "old", "behind": "new"}, "older": {"id": "older", "behind": "new"}, "gone": {"id": "gone", "behind": "new"}}}
        made = for_page.add(view(rows), [], lists)
        entry = lambda task, at, views: {"machine": "new", "processor": "gpu", "task": task, "at": at, "views": views}
        self.assertEqual(made["not_yet"], [entry("t1", "old", {"newest": {"m2": ["b", "c"]}}),
                                           entry("t2", "older", {"newest": {"m1": ["c"]}, "day": {"m1": ["c"]}})])
        self.assertEqual([m.get("behind") for m in made["machines"]], [None, "new", "new"])
        alone = for_page.add(view([r for r in rows if r["machine"] != "new"]), [], lists)          # the newer machine is not on the page
        self.assertNotIn("not_yet", alone)
        self.assertFalse([m for m in alone["machines"] if "behind" in m])
        # The page cannot nest groups of machines. Follow each chain to the newest machine with rows.
        lists["machines"]["older"]["behind"] = "old"
        chain = for_page.add(view(rows), [], lists)
        self.assertEqual([m.get("behind") for m in chain["machines"]], [None, "new", "new"])
        without = for_page.add(view([r for r in rows if r["machine"] != "old"]), [], lists)
        self.assertEqual({m["id"]: m.get("behind") for m in without["machines"] if m["id"] != "old"}, {"new": None, "older": "new"})

        # Two more generations follow the last one with rows. Neither can take its place yet.
        lists["machines"]["new"]["behind"] = "gone"
        del lists["machines"]["gone"]["behind"]
        early = for_page.add(view([r for r in rows if r["machine"] in ("older", "old")]), [], lists)
        self.assertEqual([m.get("behind") for m in early["machines"]], [None, None, "old"])

    def test_the_widths_of_the_choice_are_handed_on(self):
        """The page must use the chooser's threshold for green marks without recalculating it."""
        given = view()
        self.assertNotIn("widths", for_page.add(copy.deepcopy(given), [], {"widths": {1: dict(machine="*", processor="*", measure="*", task="*", percent=5)}}))
        given["widths"] = [dict(machine="m", processor="gpu", task="t", measure="speed", percent=7.5)]
        self.assertEqual(for_page.add(copy.deepcopy(given), [], {})["widths"], given["widths"])

    def test_gap(self):
        """The first runtime against the best other number that it is compared with, a hidden stronger one included."""
        def made(given, **values):
            return {c: table["newest"]["m"] for c, table in self.distances(given, **values).get("gap", {}).items()}
        same = [(1, 2, True), (1, 3, True)]
        self.assertEqual(made(same, n2=100, n3=80), {"all": {"pct": -10.0, "to": 2}, "a~b": {"pct": -10.0, "to": 2}, "a~c": {"pct": 12.5, "to": 3}})
        self.assertEqual(made(same, better="low", n2=100, n3=80), {"all": {"pct": -11.11111, "to": 3}, "a~b": {"pct": 11.11111, "to": 2}, "a~c": {"pct": -11.11111, "to": 3}})
        self.assertEqual(made([*same, (1, 5, True)], n2=100, n3=80, n5=120)["all"], {"pct": -25.0, "to": 5})             # the stronger one that the view hides
        self.assertEqual(made([*same, (1, 5, False)], n2=100, n3=80, n5=120)["all"], {"pct": -10.0, "to": 2})            # it may not be compared: it counts nowhere
        self.assertEqual(made([(1, 2, False), (1, 3, True)], n2=100, n3=80), {"a~c": {"pct": 12.5, "to": 3}})            # a better one stands in the line, not compared
        self.assertEqual(made([(1, 2, False), (1, 3, True)], n2=70, n3=80)["all"], {"pct": 12.5, "to": 3})
        self.assertEqual(made([(1, 2, False), (1, 4, True)], n2=100, n4=120), {})                                        # only a hidden one may be compared
        self.assertEqual(made([*same, (1, 5, "b")], n2=100, n3=80, n5=120), {"all": {"pct": -25.0, "to": 5}, "a~b": {"pct": -10.0, "to": 2}, "a~c": {"pct": -25.0, "to": 5}})      # an estimate among them keeps no distance back
        self.assertEqual(made([(1, 2, "b"), (1, 3, "a")], n2=100, n3=80), {"all": {"pct": -10.0, "to": 2}, "a~b": {"pct": -10.0, "to": 2}, "a~c": {"pct": 12.5, "to": 3}})
        self.assertEqual(made([(2, 3, True)], n2=100, n3=80), {})
        self.assertEqual(made(same, own=0, n2=100, n3=80), {})

    def test_a_pair_whose_order_alone_is_withheld(self):
        """A caution can keep the order of two compared numbers unsaid. The distance between them is printed all the same, and the line does not say that they were not compared."""
        data = view()
        data.update(runtimes=[{"id": i, "label": i.upper()} for i in "ab"], measures=[{"id": "m", "label": "M", "better": "high", "digits": STEPS}], views=[{"id": "newest"}],
                    numbers={str(i): number(r, values={"m": {"v": x}}) for i, r, x in ((1, "a", 90), (2, "b", 100))},
                    rows=[{"id": "r", "cells": {r: {"all": [i], "show": {"newest": {"m": i}}} for i, r in ((1, "a"), (2, "b"))}}])
        pair = dict(row="r", view="newest", measure="m", a=1, b=2, may=True, order="open", why="measured on different days", for_best="b")
        row, = for_page.add(data, [pair], {})["rows"]
        self.assertEqual({c: gap["newest"]["m"] for c, gap in row["gap"].items()}, dict.fromkeys(("all", "a~b"), {"pct": -10.0, "to": 2}))
        self.assertNotIn("open", row)

    def test_a_pair_across_two_columns(self):
        """Where the table compares two of its columns, such a pair counts for the marks and the distance of both rows; where it does not, it changes nothing."""
        def made(value, **pair):
            cell = lambda i: {"all": [i], "show": {"newest": {"m": i}}}
            data = view()
            data.update(runtimes=[{"id": i, "label": i.upper()} for i in "ab"], measures=[{"id": "m", "label": "M", "better": "high", "digits": STEPS}], views=[{"id": "newest"}],
                        numbers={str(i): number(r, values={"m": {"v": x}}) for i, r, x in ((1, "a", 90), (2, "b", 100), (3, "a", value))},
                        rows=[{"id": "r", "cells": {"a": cell(1), "b": cell(2)}}, {"id": "s", "cells": {"a": cell(3)}}])
            one = dict(row="r", view="newest", measure="m", a=1, b=2, may=True, order="b", why="")
            return [({r: c["best_in"]["a~b"]["newest"] for r, c in row["cells"].items() if "best_in" in c}, row.get("gap", {}).get("all", {}).get("newest", {}).get("m"), row.get("open"))
                    for row in for_page.add(data, [one, dict(one, row="s", row_b="r", a=3, **pair)], {})["rows"]]
        alone = ({"b": ["m"]}, {"pct": -10.0, "to": 2}, None)
        self.assertEqual(made(120, may=True, order="a", why=""), [({}, {"pct": -10.0, "to": 2}, None), ({"a": ["m"]}, {"pct": 20.0, "to": 2}, None)])
        self.assertEqual(made(80, may=True, order="b", why=""), [alone, ({}, {"pct": -20.0, "to": 2}, None)])
        self.assertEqual(made(120, may=False, order="open", why="Reply: later beside first"), [alone, ({}, None, None)])
        by_an_estimate = dict(may=False, order="open", why="an estimate that does not decide it", for_best="a")          # compared all the same
        self.assertEqual(made(120, **by_an_estimate), [({}, {"pct": -10.0, "to": 2}, None), ({"a": ["m"]}, {"pct": 20.0, "to": 2}, None)])
        self.assertEqual(made(120, veto=[3], **by_an_estimate), [({}, {"pct": -10.0, "to": 2}, None), ({}, {"pct": 20.0, "to": 2}, None)])

    def test_what_was_kept_beside_its_set(self):
        """Records that lie beside a set are counted in a list of their own: nothing of them is said to be left out, and their address is laid like the others."""
        own, other = ({"what": what, "why": why, "launches": 2, "source": source} for what, why, source in (("one", "Stopped.", "x/1.json"), ("two", "kept beside its set, not counted in it", "x/beside/2.json")))
        lists = {"options": {"source_base": {"value": "https://example.org/raw/"}}}
        for data in (dict(left_out=[own], kept_beside=[dict(other, numbers=3)]), dict(kept_beside=[dict(other, numbers=3)]), dict(left_out=[own]), {}):
            made = for_page.add(copy.deepcopy(dict(view(), rows=[], runtimes=[], **data)), [], lists)
            self.assertEqual([entry["source"] for entry in made.get("kept_beside", ())], ["https://example.org/raw/x/beside/2.json"] if "kept_beside" in data else [])
            placed = for_page.place(made, lists)
            for key in ("left_out", "kept_beside"):
                self.assertEqual(placed.get(key), made.get(key))
                self.assertEqual([entry["what"] for entry in placed.get(key, ())], [entry["what"] for entry in data.get(key, ())])

    def test_a_runtime_that_no_list_names(self):
        two = lambda: dict(view(), runtimes=[{"id": "a", "label": "A"}, {"id": "own", "label": "own"}])
        self.assertEqual(for_page.add(two(), [], {"runtimes": {"a": {"id": "a"}}})["runtimes"], [{"id": "a", "label": "A"}, {"id": "own", "label": "own", "listed": False}])
        self.assertEqual(for_page.add(two(), [], {})["runtimes"], two()["runtimes"])          # without the list nobody can say it

    def test_the_usual_line_that_a_line_stands_under(self):
        columns = {"4": {"id": "4"}, "4+first": {"id": "4+first", "under": "4"}, "8+first": {"id": "8+first", "under": "8"}}
        three = [{"id": c, "label": c} for c in ("4", "4+first", "8+first", "own")]
        made = for_page.add(dict(view(), conditions=three), [], {"columns": columns})["conditions"]
        self.assertEqual([(c["id"], c["listed"], c.get("under")) for c in made],
                         [("4", True, None), ("4+first", True, "4"), ("8+first", True, None), ("own", False, None)])          # no line of 8 is in this table

    def test_where_a_word_stands(self):
        lists = {"words": {x["text"]: x for x in ({"text": "another day", "place": "details", "views": ["newest"]}, {"text": "whether * has not been measured", "place": "details"},
                                                  {"text": "whether it rains has not been measured", "place": "head"}, {"text": "estimate", "place": "beside"},
                                                  {"text": "*: 7 of *", "place": "never fits"}, {"text": "answers right: *", "place": "head"})}}
        words = ["another day", {"measure": "m", "text": "whether it rains has not been measured"}, "estimate", {"text": "estimate", "measure": "m"}, "whether it rains",
                 "answers right: 1 of 3; B: 2 of 3", {"measure": "m", "text": "answers right: 0 of 3; B: 2 of 3"}]
        aside = {"text": "another day", "details": True}
        said = [aside, {"measure": "m", "text": "whether it rains has not been measured", "details": True}, "estimate", {"text": "estimate", "measure": "m"}, "whether it rains",
                {"text": "answers right: 1 of 3; B: 2 of 3", "head": True}, {"measure": "m", "text": "answers right: 0 of 3; B: 2 of 3", "head": True}]
        given = view()
        given["rows"] = [{"id": "r", "machine": "m", "cells": {"a": {"all": [1], "beside": {"newest": words, "day": words[:2]}}, "b": {"all": [2], "beside": {"newest": words[:1]}}, "c": {"all": []}}}]
        before = copy.deepcopy(given)
        self.assertEqual(for_page.place(given, lists), dict(before, rows=[{"id": "r", "machine": "m", "cells": {"a": {"all": [1], "beside": {"newest": said, "day": [words[0], said[1]]}}, "b": {"all": [2], "beside": {"newest": [aside]}}, "c": {"all": []}}}]))
        self.assertEqual(given, before)          # the check has read this one
        self.assertEqual(for_page.place(given, {}), before)

    def test_a_word_about_another_runtime(self):
        """`{runtime}` is the label of a runtime of the view, and every `*` any text."""
        lists = {"words": {str(i): x for i, x in enumerate((
            {"text": "{runtime}: another day*", "place": "details"}, {"text": "{runtime}: *", "place": "head"}, {"text": "slower than * by *", "place": "head"}))}}
        given = view()
        given["runtimes"] = [{"id": "a", "label": "A (c++)"}, {"id": "b", "label": "B"}]
        words = ["faster: 144", "B: faster: 144", "B: another day (Dec 24)", "A (c++): file not public", "A (cc): file not public", "C: faster: 1", "slower than B by 3 %", "slower than B"]
        given["rows"] = [{"id": "r", "machine": "m", "cells": {"a": {"all": [1], "beside": {"newest": words}}}}]
        made = for_page.place(given, lists)["rows"][0]["cells"]["a"]["beside"]["newest"]
        head = [e["text"] for e in made if isinstance(e, dict) and "head" in e]
        self.assertEqual([e for e in made if isinstance(e, dict) and "head" not in e], [{"text": "B: another day (Dec 24)", "details": True}])
        self.assertEqual((head, [e for e in made if isinstance(e, str)]),
                         (["B: faster: 144", "A (c++): file not public", "slower than B by 3 %"], ["faster: 144", "A (cc): file not public", "C: faster: 1", "slower than B"]))
        del given["runtimes"][1]
        self.assertEqual(for_page.place(dict(given, runtimes=[]), lists)["rows"][0]["cells"]["a"]["beside"]["newest"], [w if w != "slower than B by 3 %" else {"text": w, "head": True} for w in words])

    def test_the_labels_behind_a_width(self):
        """A warning about a width inferred from a label must include the file labels for the runtime it names, or for the cell's runtime by default."""
        word = "bits as labelled, not read from the file"
        given = view()
        given["runtimes"] = [{"id": "a", "label": "A"}, {"id": "b", "label": "B: x"}]
        given["measures"] = [{"id": "m", "label": "M"}, {"id": "s", "label": "S"}]
        given["numbers"] = {"1": {"runtime": "a", "release": "1"}, "2": {"runtime": "b", "release": "1", "labels": ["Q4", "4-bit"]}, "3": {"runtime": "b", "release": "1", "labels": ["4-bit", "INT4 (int8 inside)"]}}
        given["rows"] = [{"id": "r", "machine": "m", "cells": {
            "a": {"show": {"newest": {"m": 1, "s": 1}}, "beside": {"newest": [{"text": "B: x: " + word, "measure": "s"}, "B: x: other"]}, "beside_in": {"a~b": {"newest": [{"text": "B: x: " + word, "measure": "m"}]}}},
            "b": {"show": {"newest": {"m": 2, "s": 3}, "day": {"m": 2}}, "beside": {"newest": [word], "day": [word, "far"]}}}}]
        before = copy.deepcopy(given)
        for lists in ({}, {"words": {"1": {"text": word, "place": "head"}, "2": {"text": "{runtime}: " + word, "place": "head"}}}):
            cells = for_page.place(given, lists)["rows"][0]["cells"]
            labels = lambda entries: [e.get("labels") if isinstance(e, dict) else None for e in entries]
            self.assertEqual(labels(cells["a"]["beside"]["newest"]), [["4-bit", "INT4 (int8 inside)"], None])
            self.assertEqual(labels(cells["a"]["beside_in"]["a~b"]["newest"]), [["Q4", "4-bit"]])
            self.assertEqual(labels(cells["b"]["beside"]["newest"]), [["Q4", "4-bit", "INT4 (int8 inside)"]])
            self.assertEqual(labels(cells["b"]["beside"]["day"]), [["Q4", "4-bit"], None])
        self.assertEqual(given, before)

    def test_a_short_form_for_the_head(self):
        """`short` of a line of `words`: what the head says instead of the whole text; its `*` and its `{runtime}` are what the first ones of the text stand for."""
        lists = {"words": {str(i): x for i, x in enumerate((
            {"text": "up to * % apart: *", "place": "head", "short": "up to *% is the same"}, {"text": "{runtime}: another form *", "place": "head", "short": "{runtime}: faster in another form"},
            {"text": "far", "place": "details", "short": "f"}, {"text": "{runtime}: *", "place": "head"}))}}
        given = view()
        given["runtimes"] = [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]
        words = ["up to 20 % apart: it moves", {"measure": "m", "text": "B: another form was 1.2 times as fast"}, "far", "B: near"]
        given["rows"] = [{"id": "r", "machine": "m", "cells": {"a": {"all": [1], "beside": {"newest": words}}}}]
        self.assertEqual(for_page.place(given, lists)["rows"][0]["cells"]["a"]["beside"]["newest"], [
            {"text": words[0], "head": True, "short": "up to 20% is the same"}, dict(words[1], head=True, short="B: faster in another form"), {"text": "far", "details": True}, {"text": "B: near", "head": True}])

    def test_every_reason_of_an_end_has_its_own_lines(self):
        """A sentence of `bounds` says where a number could lie, and why. Each reason of that list has a line of `words` for each form of the sentence, so a new reason without its lines is seen here and not on the page."""
        folder = Path(for_page.__file__).with_name("lists")
        read = lambda name: [json.loads(x) for x in (folder / name).read_text(encoding="utf-8").splitlines() if x.strip()]
        patterns = [(line["text"], for_page._pattern(line["text"], ("R", "S (c)"))) for line in read("words.jsonl")]
        reasons = {(line["because"], bool(line.get("estimated"))) for line in read("bounds.jsonl")} | {("the number shown is an estimate", False)}
        self.assertGreater(len(reasons), 10)
        forms = lambda why, guess, way: (f"could be {way}, at {'an estimated ' * guess}1,427 ({why})", f"could be a little {way} than shown ({why})", f"could be {way} ({why})")
        without = set()
        for why, guess in reasons:
            said = (*forms(why, guess, "slower"), *forms(why, guess, "faster"), f"as shown ({why})")
            # Of a number next to it only the better end is told (the choice): the other one takes no green from its neighbour.
            for text in (*said, *("S (c): " + one for one in forms(why, guess, "faster"))):
                line = next((name for name, pattern in patterns if pattern.fullmatch(text)), None)
                if line is None or line.endswith("(*)"):
                    without.add(text)
        self.assertEqual(sorted(without), [])

        # The short form of a reason is one and the same in every form of the sentence, with and without a name.
        brackets = {}
        for line in read("words.jsonl"):
            found = re.fullmatch(r"(?:\{runtime\}: )?(?:could be .*?|as shown) \((.*)\)", line["text"])
            if found:
                brackets.setdefault(found[1], set()).add(line.get("short", line["text"]).partition(" (")[2])
        self.assertEqual({why: short for why, short in brackets.items() if len(short) > 1}, {})

    def test_every_word_of_the_lists_has_its_own_line(self):
        """What a list can write beside a number has a line of `words` of its own, with and without a runtime's name, and no line takes any sentence: a new word without its line is seen here and not on the page."""
        folder = Path(for_page.__file__).with_name("lists")
        read = lambda name: [json.loads(x) for x in (folder / name).read_text(encoding="utf-8").splitlines() if x.strip()]
        lines = read("words.jsonl")
        labels = ("S (c)", *(json.loads(path.read_text(encoding="utf-8")).get("label", path.stem) for path in sorted((folder / "runtimes").glob("*.json"))))
        find = lambda text: next((line for line in lines if for_page._pattern(line["text"], labels).fullmatch(text)), None)
        self.assertIsNone(find("a sentence that nobody wrote"))
        self.assertIsNone(find("S (c): a sentence that nobody wrote"))
        cautions = {line[key] for line in read("cautions.jsonl") for key in ("says", "unknown") if line.get(key)}
        asides = {line["id"]: line for line in read("asides.jsonl")}
        self.assertGreater(len(cautions | set(asides)), 40)
        said = {text for text in cautions | set(asides) if text != "*"}
        named = {text: [text, "S (c): " + text] for text in said}
        own = lambda text: text.replace("*", "7 of these")
        self.assertEqual(sorted(text for texts in named.values() for text in texts if not find(own(text))), [])

        # A word that does something to a number in a comparison stands in sight beside it, never in Details alone.
        moves = cautions | {id for id, line in asides.items() if line.get("order") or not line["compare"]}
        hidden = {text for text in moves & said for text in named[text] if find(own(text)).get("place") == "details"}
        self.assertEqual(sorted(hidden), [])

    def test_a_short_form_keeps_whose_number_and_which_way(self):
        """A line of `words` with `short`: the runtime that the text names first, and faster, slower or "may be", stand in the short form too, and nothing of it is new there."""
        def lost(line):
            text, short = line["text"], line["short"]
            ways = {"faster": ("faster", "times as fast"), "slower": ("slower",), "only perhaps": ("may be", "might")}
            return [way for way, words in ways.items() if any(w in text for w in words) != any(w in short for w in words)] + (
                ["whose"] if text.startswith("{runtime}: ") != short.startswith("{runtime}: ") else [])
        path = Path(for_page.__file__).with_name("lists") / "words.jsonl"
        lines = [line for line in map(json.loads, path.read_text(encoding="utf-8").splitlines()) if "short" in line]
        self.assertEqual([(line["text"], lost(line)) for line in lines if lost(line)], [])
        planted = {"text": "{runtime}: another form may be faster *", "short": "faster in another form"}, {"text": "another form was up to * times as fast", "short": "another form"}
        self.assertEqual([lost(line) for line in planted], [["only perhaps", "whose"], ["faster"]])

    def test_executorch_short_names(self):
        path = Path(for_page.__file__).parent / "lists/short_names.jsonl"
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        release = dict(runtime="executorch", release="v1.7.0")
        self.assertIsNone(for_page._listed_name(dict(release, program="llama_main"), lines))
        self.assertEqual(for_page._listed_name(dict(release, program="executorch-mlx"), lines), "MLX v1.7.0")

    def test_short_names(self):
        lines = [("a", "main@*", "main *"), ("a", "main@b7*", "never read"), ("a", "1.2.3", "1.2"), ("b", "*-dev", "* dev")]
        lists = {"short_names": {(r, release): {"runtime": r, "release": release, "label": label} for r, release, label in lines}}

        def made(*given):
            data = view()
            data["numbers"] = {str(i): dict(number(r), release=release, **({"label": label} if label else {})) for i, (_, r, release, label) in enumerate(given)}
            data["rows"] = [{"id": f"r{i}", "machine": machine, "cells": {r: {"all": [i]}}} for i, (machine, r, _, _) in enumerate(given)]
            return [n.get("label") for n in for_page.place(data, lists)["numbers"].values()]
        self.assertEqual(made(("m", "a", "main@b7c4", None), ("m", "a", "1.2.3", None), ("m", "a", "1.2.31", None), ("m", "b", "main@b7c4", None), ("m", "b", "9-dev", None)),
                         ["main b7c4", "1.2", None, None, "9 dev"])
        self.assertEqual(made(("m", "a", "main@b7c4", "the nightly")), ["the nightly"])                                        # the line of the release itself wins
        self.assertEqual(made(("m", "a", "1.2.3", None), ("m", "a", "1.2", None), ("m", "b", "1.2", None)), [None, None, None])          # another release has that name
        self.assertEqual(made(("m", "a", "1.2.3", None), ("m", "a", "other", "1.2")), [None, None])                             # so has the list of releases itself
        self.assertEqual(made(("m", "b", "b7-snapdragon", "b7"), ("m", "b", "b7", None), ("n", "b", "b7-snapdragon", "b7")), [None, None, "b7"])
        self.assertEqual(made(("m", "a", "1.2.3", None), ("n", "a", "1.2", None)), ["1.2", None])                               # on another machine it may
        self.assertEqual(made(("m", "a", "1.2.3", None), ("m", "a", "1.2.3", None)), ["1.2", "1.2"])
        self.assertEqual(made(("m", "a", "A", "K"), ("m", "a", "B", "K"), ("m", "a", "C", "A"), ("m", "a", "D", "C"), ("n", "a", "C", "A")), [None, None, None, None, "A"])          # a name that is given up can be another's

    def test_two_builds_of_one_release(self):
        """A release and the build of it are two facts of a number. The two together have a name of their own on every machine."""
        def made(*given):
            data = view()
            data["numbers"] = {str(i): dict(number("b"), release="b7", **({"label": label} if label else {}), **({"settings": {"build": build}} if build else {})) for i, (_, label, build) in enumerate(given)}
            data["rows"] = [{"id": f"r{i}", "machine": machine, "cells": {"b": {"all": [i]}}} for i, (machine, _, _) in enumerate(given)]
            return [n.get("label") for n in for_page.place(data, {})["numbers"].values()]
        self.assertEqual(made(("m", None, "snapdragon"), ("m", None, None), ("n", None, "snapdragon")), ["b7 snapdragon", None, None])
        self.assertEqual(made(("m", "b7 Snapdragon", "snapdragon"), ("m", None, None)), ["b7 Snapdragon", None])
        self.assertEqual(made(("m", "seven", "cuda"), ("m", "seven", "vulkan"), ("m", "seven", "cuda")), ["b7 cuda", "b7 vulkan", "b7 cuda"])
        self.assertEqual(made(("m", "seven", "cuda"), ("n", "seven", "vulkan")), ["seven", "seven"])

    def test_the_view_holds_no_object_of_a_list(self):
        lists = {"together": {"speed": {"id": "speed", "label": "Speed", "measures": ["m", "n"]}}, "options": {"links": {"id": "links", "value": [{"label": "A", "link": "https://example.com/"}]}}}
        before = copy.deepcopy(lists)
        made = for_page.add(dict(view(), measures=[{"id": i, "label": i, "better": "high", "digits": STEPS} for i in "mn"]), [], lists)
        made["together"][0]["measures"].append("x")
        made["links"][0]["label"] = "B"
        self.assertEqual(lists, before)

    def test_notes_in_the_order_of_the_list(self):
        phones = {"kind": ["Android"], "one_day": False}
        lists = {"notes": {"B": {"title": "B", "text": "b", "link": "https://example.com/"}, "A": {"title": "A", "text": "a", "table": phones, "about": "for the readers of the list"}}}
        made = for_page.add(view(), [], lists)["notes"]
        self.assertEqual(made, [{"title": "B", "text": "b", "link": "https://example.com/"}, {"title": "A", "text": "a", "table": phones}])
        self.assertIsNot(made[1]["table"], phones)
        self.assertNotIn("notes", for_page.add(dict(view(), notes=made), [], {}))


class Own(unittest.TestCase):
    """Which numbers of a runtime count for what is said of its cell."""

    def test_the_history_is_that_of_the_cells_own_number(self):
        number = lambda program, release: dict(runtime="r", program=program, release=".".join(map(str, release)), order=list(release), settings={}, history_rep=True, file={"mark": program})
        numbers = {"1": number("python", (0, 32, 5)), "2": number("swift", (0, 33, 0)), "3": number("python", (0, 31, 0)), "4": number("swift", (0, 30, 0))}
        for newest, want in (({"prefill_tps": 2, "decode_tps": 1, "total_ms": 1}, [1, 3]), ({"prefill_tps": 1, "total_ms": 2}, [2, 4]), ({"prefill_tps": 2, "memory_mb": 1}, [1, 3]),
                             ({"prefill_tps": 2, "memory_steady_mb": 1, "memory_mb": 2}, [2, 4]), ({"prefill_tps": 2, "decode_tps": 1}, [2, 4]), ({}, [])):
            self.assertEqual(for_page._history({"show": {"newest": newest}, "all": [2, 1, 3, 4]}, numbers), want, newest)

    def test_the_history_keeps_to_one_file(self):
        """A file known by its name alone can be another one in another release."""
        def history(*marks):
            numbers = {str(i): dict(runtime="r", program="p", release=f"v{i}", order=[i], settings={}, history_rep=True, file={"mark": mark}) for i, mark in enumerate(marks, 1)}
            return for_page._history({"show": {"newest": {"decode_tps": len(marks)}}, "all": list(range(len(marks), 0, -1))}, numbers)
        self.assertEqual(history("x", "x", "x"), [3, 2, 1])
        self.assertEqual(history("x", "y", "x"), [3, 1])
        self.assertEqual(history("rev:a", "rev:a"), [2, 1])
        self.assertEqual(history("name:a", "name:a"), [2])

    def test_a_runtime_whose_numbers_were_all_set_apart(self):
        def choices(**own):
            v = dict(view(), runtimes=[{"id": "a", "label": "A"}, {"id": "b", "label": "B"}])
            v["numbers"] = {"1": dict(runtime="a"), "2": dict(runtime="b", **own)}
            v["rows"] = []
            return [c["id"] for c in for_page.add(v, [], {})["compares"]]
        self.assertEqual(choices(), ["all", "a~b"])
        self.assertEqual(choices(apart="another build"), ["all"])

    def test_every_pair_in_a_table_of_numbers(self):
        """Without orders no runtime is the one that the others stand against."""
        for orders, want in ((True, ["all", "a~b", "a~d"]), (False, ["all", "a~b", "a~d", "b~d"])):
            v = dict(view(), rows=[], orders=orders, runtimes=[{"id": t, "label": t.upper()} for t in "abcd"], numbers={str(i): dict(runtime=t) for i, t in enumerate("dab")})
            made = for_page.add(v, [], {})["compares"]
            self.assertEqual([c["id"] for c in made], want)
            self.assertEqual(made[-1], {"id": want[-1], "label": " and ".join(want[-1].upper().split("~")), "runtimes": want[-1].split("~")})


class Names(unittest.TestCase):
    """The printed name of a release when a runtime has two programs that count their releases apart."""

    def test_a_line_for_one_program(self):
        lines = [dict(runtime="r", program="python", release="*", label="py *")]
        for program, release, own, want in (("python", "0.33.0", None, "py 0.33.0"), ("swift", "0.33.0", None, None), (None, "0.33.0", None, None), ("python", "0.33.0", "own", "own")):
            number = {"runtime": "r", "release": release, **({"program": program} if program else {}), **({"label": own} if own else {})}
            self.assertEqual(for_page._listed_name(number, lines), want, (program, own))
        self.assertEqual(for_page._listed_name({"runtime": "r", "program": "swift", "release": "main@1"}, [dict(runtime="r", release="main@*", label="main *")]), "main 1")          # a line without a program holds for all of them


class Words(unittest.TestCase):
    def setUp(self):
        self.data = view()
        self.data["runtimes"] = [{"id": r, "label": label} for r, label in zip("abc", ("A", "A+", "C"))]
        self.data["measures"] = [{"id": m, "label": m.upper(), "better": "high", "digits": STEPS} for m in "xyz"]
        self.data["views"] = [{"id": v} for v in ("newest", "day")]
        self.data["numbers"] = {str(i): number(r, values={m: {"v": i} for m in "xyz"}) for i, r in enumerate("abcab", 1)}
        self.cells = {r: {"show": {"newest": {"y": i, "x": i}, "day": {"x": i}}} for i, r in enumerate("abc", 1)}
        self.cells["a"]["show"]["newest"]["y"] = 4
        self.data["rows"] = [{"id": "r", "machine": "box", "cells": self.cells}]

    def pair(self, why, **more):
        return dict(dict(row="r", view="newest", measure="x", a=1, b=2, order="open", may=False, why=why), **more)

    def placed(self, words, lines, pairs):
        self.cells["a"]["beside"] = {"newest": words}
        lists = {"words": {i: dict({"place": "beside"}, **line) for i, line in enumerate(lines)}}
        before = copy.deepcopy((self.data, pairs, lists))
        made = for_page.place(self.data, lists, pairs)
        self.assertEqual((self.data, pairs, lists), before)
        return made["rows"][0]["cells"]["a"]

    def held(self, words, lines, pairs):
        entries = self.placed(words, lines, pairs)["beside"]["newest"]
        return [e.get("holds") if isinstance(e, dict) else None for e in entries]

    def test_first_whole_line_in_this_view(self):
        lines = [dict(text="skip *", place="head", short="left *"), dict(text="* of *", place="head", short="count *", holds=["few"])]
        words = ["skip 2 of 3", "2 of 3", " of "]
        self.cells["a"]["beside_in"] = {"a~b": {"day": words[:1]}}
        lines[0]["views"] = ["newest"]
        cell = self.placed(words, lines, [self.pair("few"), self.pair("few", view="day")])
        self.assertEqual(cell["beside"]["newest"], [
            dict(text=words[0], head=True, short="left 2 of 3"), dict(text=words[1], head=True, short="count 2", holds=["x"]),
            dict(text=words[2], head=True, short="count ", holds=["x"])])
        self.assertEqual(cell["beside_in"]["a~b"]["day"], [dict(text=words[0], head=True, short="count skip 2", holds=["x"])])
        self.assertEqual(self.held(["skip", "xskip", "skip 2"], [dict(text="skip")], []), [None, ["x", "y"], ["x", "y"]])

    def test_what_stands_behind_a_name_is_asked_by_itself(self):
        lines = [dict(text="skip *", place="head", short="left *"), dict(text="* of *", place="head", short="count *", holds=["few"]),
                 dict(text="late", place="details"), dict(text="{runtime}: *", place="head", short="of {runtime}")]
        # The place and the short form go by the whole word, what it holds by its rest; what goes to the details holds nothing either way.
        self.assertEqual(self.placed(["A+: 2 of 3", "A+: skip 2 of 3", "A+: fan off", "A+: late"], lines, [self.pair("few")])["beside"]["newest"], [
            dict(text="A+: 2 of 3", head=True, short="count A+: 2", holds=["x"]), dict(text="A+: skip 2 of 3", head=True, short="count A+: skip 2"),
            dict(text="A+: fan off", head=True, short="of A+", holds=["x", "y"]), dict(text="A+: late", head=True, short="of A+")])

    def test_always_and_unlisted(self):
        words = ["risk", "new", dict(text="risk", measure="z"), dict(text="new", measure="y")]
        lines = [dict(text="risk", holds="always")]
        self.assertEqual(self.placed(words, lines, None)["beside"]["newest"], words)
        self.assertEqual(self.placed(words, lines, [])["beside"]["newest"], [
            dict(text="risk", holds=["x", "y"]), dict(text="new", holds=["x", "y"]),
            dict(words[2], holds=["z"]), dict(words[3], holds=["y"])])
        del self.cells["a"]["show"]["newest"]
        self.assertEqual(self.held(words, lines, []), [None, None, ["z"], ["y"]])

    def test_letter_without_holding_a_measure(self):
        text = "60% 2 bit, 37% 4 bit, 2% 8 bit"
        lines = [dict(text="*% * bit", place="head", letter=True)]
        self.cells["a"]["beside_in"] = {"a~b": {"day": [dict(text=text, measure="x")]}}
        for pairs in (None, []):
            cell = self.placed([text], lines, pairs)
            word = dict(text=text, head=True, letter=True)
            self.assertEqual(cell["beside"]["newest"], [word])
            self.assertEqual(cell["beside_in"]["a~b"]["day"], [dict(word, measure="x")])

    def test_a_spoiled_reply_has_a_letter(self):
        """The star also stands for answers that nobody has checked yet. Who sees the table alone must read below it what is wrong with a reply."""
        lines = list(read_lists.read(Path(for_page.__file__).parent / "lists")["words"].values())
        for word in ("the reply is garbled", "the reply repeats itself", "the reply never mentions what was asked"):
            with self.subTest(word):
                both = [word, "C: " + word]        # the page moves the second one to C's number
                self.assertEqual(self.placed(both, lines, None)["beside"]["newest"], [dict(text=x, head=True, letter=True) for x in both])
        # A reply that repeats itself is told of a number twice, by its remark and by what holds its order back: one name, so the page shows one letter.
        circles = "the reply went round in circles"
        self.assertEqual(self.placed([circles, "C: " + circles], lines, None)["beside"]["newest"],
                         [dict(text=who + circles, head=True, letter=True, short=who + "the reply repeats itself") for who in ("", "C: ")])

    def test_details_never_hold(self):
        words = ["note", dict(text="note", measure="x")]
        cell = self.placed(words, [dict(text="note", place="details", holds="always")], [self.pair("note")])
        self.assertEqual(cell["beside"]["newest"], [dict(text="note", details=True), dict(words[1], details=True)])

    def test_replacing_holds_leaves_the_original_alone(self):
        words = [dict(text="slow", measure="x", holds=["x"])]
        for pairs in (None, []):
            self.assertEqual(self.placed(words, [dict(text="slow")], pairs)["beside"]["newest"], [dict(text="slow", measure="x")])

    def test_measure_and_number(self):
        words = ["slow", dict(text="slow", measure="y"), dict(text="slow", measure="z"), "wrong"]
        pairs = [self.pair("slow", a=2, b=4, measure="y"), self.pair("slow", b=3), self.pair("slow"), self.pair("wrong", measure="y")]
        self.assertEqual(self.held(words, [dict(text="*")], pairs), [["x", "y"], ["y"], None, None])

    def test_only_shown_open_pairs_here(self):
        for changes in (dict(row="s"), dict(row_b="s"), dict(view="day"), dict(order="same"), dict(order="a"),
                        dict(a=4), dict(b=5), dict(a=2, b=3), dict(b=1), dict(strongest=True)):
            with self.subTest(changes=changes):
                self.assertEqual(self.held(["slow"], [dict(text="slow")], [self.pair("slow", **changes)]), [None])

    def test_prefix_and_extra_reasons(self):
        words = ["slow", "slow, again", "low", "no", "other", "p.q", "why"]
        lines = [dict(text="slow", holds=["other"]), dict(text="no", holds=["absent", "a * b*end"]),
                 dict(text="other", holds=["p.q"]), dict(text="*")]
        pairs = [self.pair("start; slow, today; a  b and end!; pxq; unknown: why"),
                 self.pair("other", a=4, measure="y", may=True, for_best="b")]
        self.assertEqual(self.held(words, lines, pairs), [["x", "y"], None, None, ["x"], ["y"], None, None])

    def test_runtime_label_and_subject(self):
        words = ["slow", "A: slow", "A+: slow", "C: slow", "A+: late", "late", "A+: same", "C: same"]
        lines = [dict(text="{runtime}: *"), dict(text="*")]
        pairs = [self.pair("A+: slow; A: late; same"), self.pair("A: slow", measure="y", a=4, b=3)]
        self.assertEqual(self.held(words, lines, pairs), [["y"], ["y"], ["x"], None, None, ["x"], ["x"], None])

    def test_runtime_in_a_reason(self):
        words = ["note", "A+: note", "C: note"]
        lines = [dict(text="*note", holds=["{runtime} ran * times"])]
        pairs = [self.pair("A+ ran 3 times today"), self.pair("A ran 4 times", measure="y", a=4, b=3)]
        self.assertEqual(self.held(words, lines, pairs), [["y"], ["x"], None])

    def test_beside_in_only_this_comparison(self):
        self.cells["a"]["beside_in"] = {c: {"newest": ["slow"]} for c in ("a~b", "a~c")}
        cell = self.placed(["slow"], [dict(text="slow")], [self.pair("slow", a=3, b=1)])
        self.assertEqual(cell["beside_in"]["a~b"]["newest"], ["slow"])
        self.assertEqual(cell["beside_in"]["a~c"]["newest"], [dict(text="slow", holds=["x"])])
        self.assertEqual(cell["beside"]["newest"], [dict(text="slow", holds=["x"])])

    def added(self, pairs, lists=None):
        return for_page.add(copy.deepcopy(self.data), pairs, lists or {})["rows"][0]

    def test_decided_mark_and_open_order(self):
        pairs = [self.pair("same; later", measure="y", a=4, may=True, for_best="b"),
                 self.pair("first", view="day", may=True, for_best="a"),
                 self.pair("third", b=3, may=True, for_best="a"),
                 self.pair("same; once; once", a=2, b=1, may=True, for_best="a")]
        row = self.added(pairs)
        self.assertEqual(row["undecided"], {"newest": ["A and A+: same", "A and A+, X: once", "A and A+, Y: later", "A and C, X: third"],
                                            "day": ["A and A+: first"]})
        self.assertNotIn("open", row)
        self.assertIn("gap", row)
        self.assertNotIn("refused", row)

    def test_an_estimate_that_decides_the_mark_is_compared(self):
        pairs = [self.pair("estimate", for_best="b"), self.pair("estimate", measure="y", a=4, may=True, for_best="b")]
        row = self.added(pairs)
        self.assertNotIn("open", row)
        self.assertEqual(row["undecided"], {"newest": ["A and A+: estimate"]})
        self.assertEqual(self.added([self.pair("estimate")])["open"], {"newest": ["A and A+, X: estimate"]})
        self.assertEqual(self.held(["estimate"], [dict(text="estimate")], pairs), [["x", "y"]])

    def test_no_sentence_in_both_fields(self):
        marked = self.pair("slow; late", may=True, for_best="a")
        row = self.added([marked, self.pair("slow")])
        self.assertEqual(row["open"], {"newest": ["A and A+, X: slow"]})
        self.assertEqual(row["undecided"], {"newest": ["A and A+, X: late"]})
        self.assertNotIn("undecided", self.added([marked], {"measures": {"x": {"between": False}}}))

    def test_no_undecided_without_a_shown_decision(self):
        self.data["rows"][0]["undecided"] = {"newest": ["old"]}
        pair = self.pair("slow", may=True, for_best="b")
        for changes in (dict(may=False, for_best=None), dict(order="a"), dict(row_b="s"), dict(strongest=True),
                        dict(a=4), dict(b=5), dict(measure="y")):
            with self.subTest(changes=changes):
                self.assertNotIn("undecided", self.added([dict(pair, **changes)]))
        self.assertNotIn("undecided", self.added([]))

    def test_undecided_whoever_gets_the_mark(self):
        """An open order whose mark is decided for one side, for both or without a word on it: its reasons stand there."""
        for side in ("a", "b", "same", None):
            pair = {k: x for k, x in self.pair("slow", may=True, for_best=side).items() if x is not None}
            with self.subTest(side):
                self.assertEqual(self.added([pair])["undecided"], {"newest": ["A and A+, X: slow"]})

    def test_words_of_a_change(self):
        lists = {"measures": {"x": {"worse": "up"}, "y": {"between": False, "improved": "down"}}}
        made = for_page.add(self.data, [], lists)
        self.assertEqual([{k: m[k] for k in ("worse", "improved") if k in m} for m in made["measures"]],
                         [{"worse": "up"}, {"improved": "down"}, {}])


if __name__ == "__main__":
    unittest.main()
