"""Small slices of the published records, through the real chooser and checks."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import make, read
from next.tests.support import PUBLIC

SET = "2026-12-30-dashboard-v1-s26-gpu-warm4-android"
FILE = SET + "/app-path-android/a.json"
AT = "2026-12-30T00:00:00Z"
BASE = "https://github.com/john-rocky/edge-llm-bench/blob/main/results/raw/"


class Folders(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.raw = self.root / "results/raw"
        self.mine = self.root / "b/results"
        self.other = self.root / "a/results"
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        self.out = self.root / "page"
        # Stand in for just the location of this checkout's public data.
        raw = patch.object(make, "RAW", self.raw, create=True)
        raw.start()
        self.addCleanup(raw.stop)
        sample = PUBLIC / "results/raw" / SET / "app-path-android"
        for folder, pattern in ((self.raw, "litert-lm-gpu*LFM2.5-350M*07-06-50*run1.json"),
                                (self.mine, "llama.cpp-gpu*LFM2.5-350M*06-12-54*run1.json")):
            (folder / FILE).parent.mkdir(parents=True)
            source, = sample.glob(pattern)
            shutil.copyfile(source, folder / FILE)
        shutil.copytree(self.raw, self.other)

    def cli(self, *folders, tty=False, stdout=False, drawn=0, code=0):
        args = ["--out", str(self.out), "--made-at", AT]
        for folder in folders:
            argument = folder.relative_to(self.root).as_posix() if isinstance(folder, Path) else folder
            args.extend(["--records", argument])
        err, out = StringIO(), StringIO()
        page = make.page

        def check(command, *args, **kwargs):
            # Control the final status independently of Node. The builder,
            # table and placement checks all run on the actual records.
            if kwargs.get("drawn"):
                self.assertEqual(command[0], "next/page/check_drawn.py")
                return [{"text": "a drawing difference"}] if drawn else []
            return page(command, *args, **kwargs)

        with redirect_stdout(out), patch.object(out, "isatty", return_value=stdout), \
                redirect_stderr(err), patch.object(err, "isatty", return_value=tty), \
                patch.dict(os.environ, NODE=sys.executable), patch.object(make, "page", check):
            status = make.main(args)
        self.assertEqual(status, code, err.getvalue())
        self.stages = out.getvalue().splitlines()
        known = ("reading records", "choosing numbers from", "checking the table", "page: ")
        self.assertEqual([line for line in self.stages if not line.startswith(known) and "values compared with" not in line], [])
        return err.getvalue().splitlines()

    def with_orders(self, *bounds):
        """Lists of one's own that ask for the comparisons, which the lists of this checkout leave out, and that can hold a bound."""
        lists = self.root / "mine/lists"
        lists.mkdir(parents=True)
        (lists / "options.jsonl").write_text(json.dumps({"id": "orders", "value": True}), encoding="utf-8")
        if bounds:
            (lists / "bounds.jsonl").write_text("\n".join(map(json.dumps, bounds)), encoding="utf-8")
        return patch.dict(os.environ, BENCH_MINE=str(lists))

    def data(self, name):
        return json.loads((self.out / name).read_bytes())

    def sources(self):
        return {n["source"] for n in self.data(make.VIEW)["numbers"].values()}

    def test_the_build_says_how_many_values_it_compared(self):
        """Also when no row is left out, so that a build without this check can be told from one with it."""
        said = lambda: [line for line in self.stages if "values compared with" in line]
        shutil.copytree(PUBLIC / "results/raw/2027-01-02-week-Mac17,14-executorch-v1.7.0", self.root / "c/results/one")
        records = [json.loads(p.read_bytes()) for p in (self.root / "c/results/one").glob("[0-9]*.json")]
        self.assertEqual(self.cli("c/results"), ["0 rows left out."])
        one = said()
        self.assertRegex(one[0], rf"\A[1-9][\d,]* values compared with {len(records)} of {len(records)} records\.\Z")
        self.assertEqual(len(one), 1)
        # A record of the older form has no passes to compare.
        self.cli("a/results", "c/results")
        self.assertEqual(said(), [one[0].replace(f"of {len(records)}", f"of {len(records) + 1}")])
        # Here a first reply and the later ones are two launches. Each holds every value of the record, and a value counts once.
        shutil.copytree(PUBLIC / "results/raw/2027-01-02-week-Mac17,14-executorch-mlx-v1.7.0", self.root / "d/results/two")
        two = [json.loads(p.read_bytes()) for p in (self.root / "d/results/two").glob("[0-9]*.json")]
        self.cli("d/results")
        # Four values of each pass go on: the Decode speed, two readings of the memory and one time.
        self.assertEqual(said(), [f"{4 * sum(len(r['passes']) for r in two)} values compared with {len(two)} of {len(two)} records."])
        with patch.object(make.module("check.table"), "check_records", return_value=[]):
            self.cli("c/results")
        self.assertEqual(said(), [f"0 values compared with 0 of {len(records)} records."])

    def test_compare(self):
        checked = Mock(wraps=make.checker())
        with patch.object(make, "checker", return_value=checked):
            self.cli("a/results", "./b/results/")
        checked.assert_called_once()
        self.assertEqual({x["runtime"] for x in checked.call_args.args[0]}, {"litert-lm", "llama.cpp"})
        self.assertEqual(self.data("folders.json"), {
            "form": 1, "folders": [{"argument": "a/results", "tree": False},
                                   {"argument": "./b/results/", "tree": False}]})
        both = {"litert-lm", "llama.cpp"}
        view = self.data(make.VIEW)
        self.assertTrue(any(all(row["cells"].get(rt, {}).get("all") for rt in both) for row in view["rows"]))
        self.assertEqual(self.sources(), {FILE, "b/results/" + FILE})
        left, right = self.data(make.INPUTS)
        self.assertEqual([left["source"], right["source"]], [FILE, "b/results/" + FILE])
        compared = self.data(make.WATCH)["meta"]["compared"]
        self.assertEqual({c["runtime"] for c in compared}, both)
        self.assertEqual(self.data(make.PAIRS), [])
        with self.with_orders():
            self.cli("a/results", "./b/results/")
        self.assertEqual([r["to"] for r in self.data(make.INPUTS)], [left["to"], right["to"]])
        self.assertTrue(any({p["a"], p["b"]} & set(left["to"]) and
                            {p["a"], p["b"]} & set(right["to"]) for p in self.data(make.PAIRS)))

    def table(self, *folders):
        self.cli(*folders)
        view = self.data(make.VIEW)
        # Compare whole cells (including best, history and shown), the
        # measurements and the actual orders and reasons in pairs.json.
        for n in view["numbers"].values():
            del n["source"], n["session"]
        return view["rows"], view["numbers"], self.data(make.PAIRS)

    def test_swapped(self):
        self.assertEqual(self.table(self.other, self.mine), self.table(self.mine, self.other))
        self.assertEqual(self.sources(), {FILE, "b/results/" + FILE})

    def test_two_orders_give_one_table_to_the_byte(self):
        # Two launches that nothing but their ids can part: which one is shown must not hang on the order either.
        self.save("first/x.json", "z", "one", 50)
        self.save("second/x.json", "a", "two", 50)
        whole = []
        for folders in (("first", "second"), ("second", "first")):
            self.cli(*folders)
            view = self.data(make.VIEW)
            self.assertEqual(view["made"]["source"], "first")
            whole.append((view, self.data(make.PAIRS), sorted(self.data(make.INPUTS), key=lambda r: r["source"])))
            self.assertEqual([f["argument"] for f in self.data("folders.json")["folders"]], list(folders))
        self.assertEqual(*whole)
        self.assertEqual({r["source"] for r in whole[0][2]}, {"x.json", "second/x.json"})

    def test_copies(self):
        shutil.copyfile(self.other / FILE, self.mine / FILE)
        shutil.copyfile(self.other / FILE, (self.mine / FILE).with_name("copy.json"))
        for folders in ((self.other, self.mine), (self.mine, self.other)):
            self.cli(*folders)
            original, = [r for r in self.data(make.INPUTS) if r["went"] == "number"]
            copies = [r for r in self.data(make.INPUTS) if r is not original and r["went"] != "number"]
            # The folder whose name comes first as text owns the original and has no name in front, typed first or last.
            self.assertEqual(original["source"], FILE)
            self.assertEqual(self.sources(), {FILE})
            self.assertEqual(len(copies), 2)
            for copy in copies:
                self.assertEqual(copy, dict(original, source=copy["source"], went="duplicate",
                                            why="Duplicate of " + FILE))

    def save(self, path, ident, group, speed, day=25, minute=0):
        """A record in the new form, laid at this path below the folder of the test."""
        from next.tests.test_new import record
        obj = record(id=ident, set=group, machine="desk", system="Android 16", unit="0123456789",
                     file={"name": "test", "mark": "name:test"}, start=f"2026-12-{day}T18:{minute:02}:00Z", command=None)
        obj["passes"][0]["values"]["decode_tps"]["v"] = speed
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj), encoding="utf-8")

    def test_only_the_launch_beyond_the_build_clock_is_left_out(self):
        for i in range(4):
            self.save(f"runs/{i}.json", str(i), "day", 10, day=31 if i == 3 else 30, minute=i)
        self.cli("runs")
        view = self.data(make.VIEW)
        *good, bad = self.data(make.INPUTS)
        self.assertEqual([r["went"] for r in good], ["number"] * 3)
        self.assertEqual((bad["went"], bad["to"]), ("left-out", []))
        self.assertIn("more than a day", bad["why"])
        self.assertEqual([x["why"] for x in view["left_out"]], [bad["why"]])
        self.assertEqual([n["runs"] for n in view["numbers"].values()], [3])

    def test_a_part_of_a_set_copied(self):
        # Two launches of one day, one of them in both folders: which launches stand together is no matter of the order.
        self.save("first/x.json", "a", "day", 10)
        self.save("second/x.json", "a", "day", 10)
        self.save("second/y.json", "b", "day", 90, minute=1)
        forward = self.table("first", "second")
        self.assertEqual(forward, self.table("second", "first"))
        self.assertEqual({r["source"]: r["went"] for r in self.data(make.INPUTS)}, {"x.json": "number", "second/x.json": "duplicate", "second/y.json": "number"})

    def test_a_copied_set_that_does_not_count(self):
        shutil.copyfile(self.other / FILE, self.mine / FILE)
        (self.mine / SET / "SPREAD_ONLY.txt").touch()
        forward = self.table(self.other, self.mine)
        self.assertEqual(len(forward[1]), 2)      # the first reply and the later one
        self.assertEqual(forward, self.table(self.mine, self.other))

    def test_the_tree_carries_no_name_wherever_it_stands(self):
        outputs = []
        for folders in ((self.raw, self.mine), (self.mine, self.raw)):
            self.cli(*folders)
            view, inputs = self.data(make.VIEW), self.data(make.INPUTS)
            self.assertEqual(self.sources(), {BASE + FILE, "b/results/" + FILE})
            self.assertEqual({r["source"] for r in inputs}, {FILE, "b/results/" + FILE})
            view.pop("made")
            outputs.append((view, self.data(make.PAIRS), sorted(inputs, key=lambda r: r["source"])))
        self.assertEqual(*outputs)

    def test_names_that_meet_stop_the_run(self):
        self.save("a/x.json", "a", "b/day", 10)
        self.save("b/y.json", "b", "day", 90, day=27)
        self.save("left/right/x.json", "a", "s", 10)
        self.save("right/x.jsonl", "b", "s", 90)
        for folders, name in ((("a", "b"), "b/day"), (("left", "right"), "right/x")):
            for typed in (folders, folders[::-1]):
                line, = self.cli(*typed, code=2)
                for word in (*folders, name, "another name"):
                    self.assertIn(word, line)
                self.assertFalse(self.out.exists())
        for folder in ("a", "b", "left", "right"):      # each by itself is a table as before
            self.cli(folder)

    def test_legacy_comparison_only_for_complete_tree(self):
        for folders, said in (((self.raw,), "ran"), ((self.raw, self.mine), "ran"), ((self.mine, self.raw), "ran"),
                              ((self.mine,), "ran, "), ((self.other, self.mine), "ran, "), ((self.raw / SET,), "ran, ")):
            checked = Mock(wraps=make.checker())
            with patch.object(make, "checker", return_value=checked):
                self.cli(*folders)
            result = self.data(make.MANIFEST)["checks"][make.TABLE]
            self.assertEqual(result, "ran")
            self.assertEqual(checked.call_args.kwargs.get("today"), None if said == "ran" else False)
            reasons = make.not_to_publish(self.out)
            self.assertEqual(len(reasons), int(folders not in ((self.raw,), (self.raw / SET,))), reasons)

    def test_tree_copy_keeps_bound(self):
        # Three passes per side and a clear lead, so the bound is the
        # reason the table withholds an order.
        sample = PUBLIC / "results/raw" / SET / "app-path-android"
        for root, runtime, already in [(self.raw, "litert-lm", "07-06-50"),
                                       (self.mine, "llama.cpp", "06-12-54")]:
            for path in sample.glob(runtime + "-gpu*LFM2.5-350M*run1.json"):
                data = json.loads(path.read_bytes())
                if root == self.mine:
                    data["metrics"]["decodeTokensPerSecond"] = 70
                target = root / FILE
                if already not in path.name:
                    target = target.with_name(path.name)
                target.write_text(json.dumps(data), encoding="utf-8")
        copy = (self.mine / FILE).with_name("copy.json")
        shutil.copyfile(self.raw / FILE, copy)
        bound = {"id": "test bound", "launch": FILE[:-5], "measure": "decode_tps",
                 "low": 1, "high": 9999, "because": "uncertain clock",
                 "settle": "Measure again.", "for": "order"}
        with self.with_orders(bound):
            forward = self.table(self.raw, self.mine)
            reverse = self.table(self.mine, self.raw)
        original = FILE
        ledger = {r["source"]: r for r in self.data(make.INPUTS)}
        self.assertEqual(ledger[original]["went"], "number")
        self.assertEqual(ledger["b/results/" + FILE.replace("a.json", "copy.json")]["why"], "Duplicate of " + original)
        self.assertIn("uncertain clock", json.dumps(forward[2]))
        self.assertEqual(forward, reverse)

    def test_a_line_of_a_list_speaks_of_a_launch_of_the_tree(self):
        """Bounds refer to launches from this checkout even if an external folder reuses a launch ID."""
        sample = PUBLIC / "results/raw" / SET / "app-path-android"
        for root in (self.raw, self.other):
            for path in sample.glob("*-gpu*LFM2.5-350M*run1.json"):
                data = json.loads(path.read_bytes())
                if path.name.startswith("llama.cpp"):
                    data["metrics"]["decodeTokensPerSecond"] = 70
                (root / FILE).with_name(path.name).write_text(json.dumps(data), encoding="utf-8")
            (root / FILE).unlink()
        first, = (p for p in (self.raw / SET).rglob("litert-lm*07-06-50*.json"))
        bound = {"id": "test bound", "launch": first.relative_to(self.raw).with_suffix("").as_posix(), "measure": "decode_tps", "low": 1, "high": 9999,
                 "because": "uncertain clock", "settle": "Measure again.", "for": "order"}
        said = {}
        with self.with_orders(bound):
            for name, folders in dict(tree=[self.raw], other=[self.other], part=[self.raw / SET]).items():
                self.cli(*folders)
                pairs = self.data(make.PAIRS)
                self.assertTrue(pairs, name)
                said[name] = "uncertain clock" in json.dumps(pairs)
        self.assertEqual(said, dict(tree=True, other=False, part=True))

    def test_several_records_one_file(self):
        a = json.loads((self.other / FILE).read_bytes())
        b = json.loads((self.mine / FILE).read_bytes())
        (self.mine / FILE).write_text(json.dumps([a, b]), encoding="utf-8")
        self.cli(self.other, self.mine)
        _, first, second = self.data(make.INPUTS)
        self.assertEqual(first["source"], second["source"])
        self.assertNotEqual(first["record"], second["record"])
        self.assertEqual([first["went"], second["went"]], ["duplicate", "number"])

    def test_source_collision(self):
        clash = self.other / "b/results" / FILE
        clash.parent.mkdir(parents=True)
        shutil.copyfile(self.raw / FILE, clash)
        lines = self.cli(self.other, self.mine, code=2)
        self.assertEqual(len(lines), 1)
        for word in ("b/results/" + FILE, "--records a/results", "--records b/results", "another name"):
            self.assertIn(word, lines[0])
        self.assertFalse(self.out.exists())

    def test_same_id_different_content_and_days(self):
        obj = json.loads((self.raw / FILE).read_bytes())
        obj["timestamp"] = "2026-12-27T18:00:00Z"
        (self.mine / FILE).write_text(json.dumps(obj), encoding="utf-8")
        self.cli(self.raw, self.mine)
        numbers = self.data(make.VIEW)["numbers"].values()
        self.assertEqual({(n["source"], n["day"]) for n in numbers},
                         {(BASE + FILE, "2026-12-29"), ("b/results/" + FILE, "2026-12-27")})
        self.assertEqual(len({n["session"] for n in numbers}), 2)

    def test_one_folder(self):
        # With only results/raw, pass the tree argument without a prefix or a map of originals.
        with patch.object(read, "read", wraps=read.read) as asked:
            self.cli(self.raw)
        (folder, _), options = asked.call_args
        self.assertEqual((asked.call_count, folder.resolve(), options), (1, self.raw, {"tree": "", "made_at": AT}))
        self.assertEqual(self.data("folders.json"), {
            "form": 1, "folders": [{"argument": "results/raw", "tree": True}]})
        self.assertIn("folders.json", self.data(make.MANIFEST)["outputs"])

    def test_address_by_location(self):
        elsewhere = self.root / "other/results/raw"
        elsewhere.parent.mkdir(parents=True)
        self.mine.rename(elsewhere)
        self.cli(elsewhere)
        self.assertEqual(self.sources(), {FILE})
        self.cli(elsewhere, self.raw)
        self.assertEqual(self.sources(), {"other/results/raw/" + FILE, BASE + FILE})
        self.assertEqual([r["source"] for r in self.data(make.INPUTS)], ["other/results/raw/" + FILE, FILE])
        self.cli(self.raw / SET)
        self.assertEqual(make.not_to_publish(self.out), [])
        self.assertEqual(self.sources(), {BASE + FILE})

    def test_links(self):
        alias = self.root / "alias"
        try:
            alias.symlink_to(self.mine, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        self.cli(alias)
        self.assertEqual(self.sources(), {FILE})
        self.assertEqual(len(self.cli(self.mine, alias, code=2)), 1)
        alias.unlink()
        alias.symlink_to(self.raw, target_is_directory=True)
        self.cli(alias)
        self.assertEqual(self.sources(), {BASE + FILE})
        with patch.object(make, "RAW", alias):
            self.cli(self.raw)
        self.assertEqual(self.sources(), {BASE + FILE})
        self.assertEqual(make.not_to_publish(self.out), [])

    def test_file_link_leaves_tree(self):
        path = self.raw / FILE
        path.unlink()
        try:
            path.symlink_to(self.mine / FILE)
        except OSError as error:
            self.skipTest(str(error))
        self.cli(self.raw)
        self.assertEqual(self.sources(), {FILE})
        self.assertTrue(make.not_to_publish(self.out))

    def test_local_session(self):
        (self.mine / SET / "SPREAD_ONLY.txt").touch()
        self.cli(self.raw, self.mine)
        self.assertEqual(self.sources(), {BASE + FILE})
        left, right = self.data(make.INPUTS)
        self.assertEqual(left["went"], "number")
        self.assertEqual(right["went"], "left-out")
        self.assertIn("spread", right["why"])
        self.assertEqual({e["source"] for e in self.data(make.VIEW)["left_out"]}, {"b/results/" + FILE})

    def test_receipts(self):
        for folder in (self.raw, self.mine):
            (folder / SET / "broken.json").write_text("{", encoding="utf-8")
        for folders in ((self.raw, self.mine), (self.mine, self.raw)):
            self.cli(*folders)
            self.assertEqual([e["source"] for e in self.data(make.VIEW)["left_out"]],
                             [BASE + SET + "/broken.json", "b/results/" + SET + "/broken.json"])

    def test_publication_and_recovery(self):
        for folders in [(self.mine,), (self.raw, self.mine)]:
            self.cli(*folders)
            reasons = make.not_to_publish(self.out)
            self.assertEqual(len(reasons), 1)
            self.assertIn("results/raw", reasons[0])
        self.cli(self.raw)
        self.assertEqual(make.not_to_publish(self.out), [])
        obj = self.data(make.MANIFEST)
        # Reconstruct a verified pre-folders inventory.
        obj["outputs"].remove("folders.json")
        del obj["files"]["folders.json"]
        (self.out / "folders.json").unlink()
        (self.out / make.MANIFEST).write_text(json.dumps(obj), encoding="utf-8")
        reasons = make.not_to_publish(self.out)
        self.assertEqual(len(reasons), 1)
        self.assertIn("results/raw", reasons[0])
        self.out.rename(make.siblings(self.out)[0])
        self.assertIn("was put back", self.cli(self.raw)[0])
        self.assertEqual(make.not_to_publish(self.out), [])

    def test_changed_folders_refused(self):
        self.cli(self.mine)
        path = self.out / "folders.json"
        path.write_text("{}", encoding="utf-8")
        with self.assertRaises(make.Refusal):
            make.not_to_publish(self.out)
        self.assertEqual(len(self.cli(self.raw, code=2)), 1)
        self.assertEqual(path.read_bytes(), b"{}")

    def test_terminal(self):
        # A file that takes the output gets the stages and the page's path too.
        for stdout, tty in ((True, False), (False, False), (False, True)):
            self.assertEqual(self.cli(self.mine, stdout=stdout, tty=tty), ["0 rows left out."])
            self.assertEqual(self.stages[0], "reading records …")
            self.assertEqual(self.stages[-1], "page: " + str(self.out / make.INDEX))
        self.assertEqual(self.cli(self.mine, tty=True, drawn=1, code=1)[-1],
                         "The new page was not published: a drawing difference")
        before = (self.out / make.INDEX).read_bytes()
        with patch.dict(make.OPTIONAL, {make.BUILD: "missing.py"}):
            lines = self.cli(self.mine, tty=True, code=1)
        self.assertEqual((self.out / make.INDEX).read_bytes(), before)
        self.assertFalse(any(line.startswith("page: ") for line in lines))

    def test_checkout_and_absolute_argument(self):
        checkout = self.root / "other"
        private = checkout / "results/raw"
        private.parent.mkdir(parents=True)
        self.mine.rename(private)
        self.cli(self.raw, checkout)
        self.assertEqual(self.sources(), {BASE + FILE, "other/" + FILE})
        self.cli(str(checkout))
        self.assertEqual(self.sources(), {FILE})
        self.assertEqual(self.data("folders.json")["folders"][0],
                         {"argument": make.nameless(str(checkout)), "tree": False})

    def typed(self, places):
        """The folders of this test, given to the command as if they lay where these arguments say."""
        real = make.RecordsFolder

        def folder(argument):
            made = real(argument)
            if argument in places:
                made.path = made.root = places[argument]
            return made
        change = patch.object(make, "RecordsFolder", folder)
        change.start()
        self.addCleanup(change.stop)

    def test_the_name_of_a_person_stays_out(self):
        self.typed({"/home/ada/runs": self.mine, r"C:\Users\Ada Lovelace\runs": self.mine})
        self.cli(self.raw, "/home/ada/runs", code=0)
        self.assertEqual(self.sources(), {BASE + FILE, "~/runs/" + FILE})
        self.assertEqual(self.data("folders.json")["folders"][1], {"argument": "~/runs", "tree": False})
        for path in self.out.iterdir():
            self.assertNotIn(b"home/ada", path.read_bytes(), path.name)
        self.cli("/home/ada/runs")      # alone it is the base: no name in front, and none in the small file
        self.assertEqual(self.sources(), {FILE})
        self.assertEqual(self.data("folders.json")["folders"], [{"argument": "~/runs", "tree": False}])
        if os.sep == "/":
            self.assertEqual(make.RecordsFolder("/Users/ada/runs/").name, "~/runs")
        self.assertEqual(make.RecordsFolder("C:/Users/Ada Lovelace/runs").name, "~/runs")
        self.assertEqual(make.RecordsFolder("/data/runs").name, "/data/runs")
        for typed, name in {"/media/ada/stick/runs": "~/stick/runs", "/run/media/ada/stick": "~/stick", "/data/home/ada/runs": "~/runs",
                            "c:/users/ada/runs": "~/runs", "C:/Users/Ada Lovelace": "~", "/home/ada": "~", "media/ada/runs": "media/ada/runs"}.items():
            self.assertEqual(make.RecordsFolder(typed).name, name)
        self.assertEqual(make.RecordsFolder("c:\\users\\ada\\runs").argument, "~\\runs")
        for home, name in (("/home/ada", "~"), ("/home/ada/runs", "runs")):      # nor is it the source of the table
            args = Mock(records=[Mock(path=Mock(resolve=lambda: home), root=Path(home), **{})], made_at=AT, made_source=None, made_link=None)
            args.records[0].name = "x"
            self.assertEqual(make.made(args, None)["source"], name)

    def test_two_checkouts_keep_two_names(self):
        self.typed({"/home/ada/edge-llm-bench": self.mine, "/home/ada/edge-llm-bench-2": self.other})
        path = self.other / FILE
        obj = json.loads(path.read_bytes())
        obj["metrics"]["decodeTokensPerSecond"] = 71
        path.write_text(json.dumps(obj), encoding="utf-8")
        self.cli(self.raw, "/home/ada/edge-llm-bench", "/home/ada/edge-llm-bench-2")
        self.assertEqual([r["source"] for r in self.data(make.INPUTS)],
                         [FILE, "~/edge-llm-bench/" + FILE, "~/edge-llm-bench-2/" + FILE])

    def test_two_people_with_one_name(self):
        self.typed({"/home/ada/runs": self.mine, "/home/eve/runs": self.other})
        line, = self.cli("/home/ada/runs", "/home/eve/runs", code=2)
        self.assertIn("/home/ada/runs", line)
        self.assertIn("/home/eve/runs", line)
        self.assertFalse(self.out.exists())

    def test_refusals(self):
        old = self.out
        for bad, out in [(self.mine, self.mine / "page"), (self.mine, self.mine.parent),
                         ("./results/raw/", old), (self.raw, old), (self.raw / SET, old), (self.raw.parent, old),
                         (self.root / "absent", old), (self.mine / FILE, old)]:
            with self.subTest(bad=bad, out=out):
                self.out = out
                before = set(self.root.rglob("*"))
                self.assertEqual(len(self.cli(self.raw, bad, code=2)), 1)
                self.assertEqual(set(self.root.rglob("*")), before)

    def test_interrupt(self):
        self.cli(self.raw)

        def snapshot():
            return {p: p.read_bytes() for p in self.out.iterdir()}

        before = snapshot()
        visited = []
        original = read.read

        def stop(folder, *args, **kwargs):
            visited.append(folder.resolve())
            if folder.resolve() == self.mine:
                raise KeyboardInterrupt
            return original(folder, *args, **kwargs)

        with patch.object(read, "read", stop), self.assertRaises(KeyboardInterrupt):
            self.cli(self.raw, self.mine)
        self.assertEqual(visited, [self.raw, self.mine])
        self.assertEqual(snapshot(), before)
        self.assertFalse(any(self.root.glob(".*")))


if __name__ == "__main__":
    unittest.main()
