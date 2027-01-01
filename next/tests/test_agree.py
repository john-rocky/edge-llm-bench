"""Run with python3 -IB next/tests/test_agree.py. All input is made here."""
import ast
import csv
from collections import Counter
import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal as D
from itertools import product
from pathlib import Path

NEXT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(NEXT))
import agree

A, H, L, X = "agree", "ours higher", "ours lower", "not compared"
DEFAULT = dict(machine="*", processor="*", task="*", measure="*", percent=5)
BASE = dict(source="lab", machine="a-1", processor="p", task="t", model="mini", runtime="rt",
            measure="rate", value="1024.5", unit="tok/s", bits="4", draft="no", reply="later",
            release="v0.21.0", file="main", context="2048")


def fixture():
    steps = [[99.95, 0], [9.995, 1], [0, 2]]
    view = dict(contract=2, machines=[dict(id="a-1", label="Desk One", kind="box"),
                                    dict(id="b", label="A 1"), dict(id="c", label="Twin"),
                                    dict(id="d", label="Twin")],
                processors=[dict(id="p", label="Main Core"), dict(id="q")],
                tasks=[dict(id="t", label="Small Chat"), dict(id="long")],
                runtimes=[dict(id="rt", label="Runner Plus"), dict(id="other")],
                measures=[dict(id="rate", label="Speed", better="high", unit="tokens/s", digits=steps),
                          dict(id="lag", label="First Token", better="low", unit="ms", digits=0),
                          dict(id="size", label="Space", better="low", unit="MB", digits=steps)],
                models=[], rows=[], numbers={})
    for i, (name, bits, speed) in enumerate([
            ("mini", "4", 1024.5), ("pair", 4, 138.24), ("pair", "8", 95.145),
            ("wide", "fp16", 9.995), ("split", 4, 77), ("empty", 4, 33), ("helper", 8, 84),
            ("short", 4, 67), ("guess", 4, 30), ("other", 4, 1024.5)], 1):
        if i != 3:
            view["models"].append(dict(id=name, label=name + " Model"))
        newest = dict(rate=i, lag=i, size=i)
        cell = dict(all=[i], show=dict(newest=newest), beside={}, why={})
        view["rows"].append(dict(id=str(i), machine="b" if i == 10 else "a-1", processor="p",
                                 task="t", model=name, condition=str(bits), cells={"rt": cell}))
        facts = dict(bits=bits, draft=i == 7, reply="later", context="usual")
        view["numbers"][str(i)] = dict(runtime="rt", conditions=facts, release="v0.21.0",
            file=dict(name="main", mark="mark", bits="8 mixed"), day="2026-12-27",
            context=2048, system="old", settings=dict(threads=4), words=[],
            values=dict(rate=dict(v=speed), lag=dict(v=20), size=dict(v=1073.741824)))
    ns = view["numbers"]
    for i, release, mark in [(11, "V0.20.RC", "old"), (12, "v0.20.rc", "archive"), (13, "v0.19", "prior")]:
        ns[str(i)] = dict(ns["1"], release=release, file=dict(name="main", mark=mark),
                          values=dict(rate=dict(v=95.145), lag=dict(v=8.554)))
    view["rows"][0]["cells"]["rt"].update(all=[1, 11, 12, 13], history=[1, 12])
    ns["14"] = dict(ns["5"], values=dict(lag=dict(v=8.554)))
    split = view["rows"][4]["cells"]["rt"]
    split["all"].append(14)
    split["show"]["newest"]["lag"] = 14
    view["rows"][5]["cells"]["rt"].update(show={}, why={"*": "Unavailable"})
    ns["8"]["words"] = ["1 of 3 passes"]
    ns["9"]["values"]["rate"].update(how="estimate", low=20, high=40)
    return view


def write_tsv(path, rows):
    keys = dict.fromkeys(k for row in rows for k in row)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, keys, delimiter="\t", quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(rows)


def write_list(folder, name, rows):
    (folder / (name + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in rows))


class Comparison(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.input = self.folder / "theirs.tsv"
        self.path = self.folder / "view.json"
        self.output = self.folder / "output"
        self.names, self.lists = None, {}
        self.v = fixture()
        self.ns = self.v["numbers"]
        self.cells = [r["cells"]["rt"] for r in self.v["rows"]]
        write_list(self.folder, "widths", [DEFAULT])
        write_tsv(self.input, [BASE])

    def result(self, *changes):
        write_tsv(self.input, [BASE | d for d in changes])
        return agree.report(agree.Table(self.v, [self.folder], self.names, self.lists), self.input)

    def one(self, **changes):
        return self.result(changes)["lines"][0]

    def cli(self, error="", *args):
        self.path.write_text(json.dumps(self.v))
        cmd = [sys.executable, "-IB", agree.__file__, "--view", self.path, "--lists", self.folder,
               "--theirs", self.input, "--out", self.output, *args]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if error:
            self.assertEqual(p.returncode, 2, p.stderr)
            self.assertEqual(len(p.stderr.splitlines()), 1, p.stderr)
            self.assertIn(error, p.stderr)
            return
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads((self.output / "agree.json").read_text())
        fields = "source line verdict sure ours our_value their_value percent width differs not_named fits why".split()
        with (self.output / "agree.tsv").open(newline="") as f:
            reader = csv.DictReader(f, delimiter="\t")
            self.assertEqual(reader.fieldnames, fields)
            self.assertEqual(list(reader), [{k: str(r[k]) for k in fields} for r in data["lines"]])
        return data["lines"]

    def test_spreadsheet(self):
        row = dict(BASE, source='lab "Z"', note='two\tparts', extra="kept", empty="", last="")
        write_tsv(self.input, [row])
        self.assertEqual(self.cli()[0]["theirs"], row)
        row["value"] = "1,024.5"
        write_tsv(self.input, [row])
        result = self.cli()[0]
        self.assertEqual((result["theirs"], result["verdict"]), (row, A))

    def test_grouping(self):
        write_tsv(self.input, [dict(BASE, value=s) for s in ("1,024.5", "1,024,500e-3")])
        for r in self.cli():
            self.assertEqual((r["verdict"], D(r["their_value"])), (A, D("1024.5")))

    def test_trailing_blanks(self):
        for header in ("", "\t\t"):
            self.input.write_text("\t".join(BASE) + header + "\n" + "\t".join(BASE.values()) + "\t\t\n")
            self.assertEqual(self.cli()[0]["verdict"], A)

    def test_quoted_newline(self):
        note = 'one\r\ntwo "quoted"'
        write_tsv(self.input, [dict(BASE, note=note), BASE])
        a, b = self.cli()
        self.assertEqual((a["theirs"]["note"], b["line"]), (note, 4))

    def test_bad_record(self):
        for bad in ("1,02.5", "12,34,567", "1_000", "NaN", "Infinity", "1 2"):
            write_tsv(self.input, [BASE, dict(BASE, value=bad)])
            self.cli("theirs.tsv:3")
        for unit in ("Mb", "GB", "seconds", "junk"):
            write_tsv(self.input, [dict(BASE, unit=unit)])
            self.cli("theirs.tsv:2")
        for tail in ('"unclosed', 'one\ttwo', '\t'.join(BASE.values()) + '\textra'):
            self.input.write_text("\t".join(BASE) + "\n" + tail)
            self.cli("theirs.tsv:2")
        self.input.write_text("\t".join(BASE) + "\tvalue\n")
        self.cli("theirs.tsv:1")
        self.input.write_text("value\n1\n")
        self.cli("theirs.tsv:1")

    def test_corrupt_gzip(self):
        path = self.folder / "broken.gz"
        path.write_bytes(bytes.fromhex("1f8b0800000000000000ff"))
        self.cli("broken.gz:1", "--view", path)

    def test_broken_view(self):
        self.ns["1"]["values"]["rate"]["v"] = float("nan")
        write_tsv(self.input, [dict(BASE, model="pair")])
        self.cli("view.json:1")
        self.v = fixture()
        self.v["rows"][0]["machine"] = "absent"
        self.cli("view.json:1")
        self.v = fixture()
        self.v["measures"].append(dict(id="rate", label="duplicate", unit="ms", digits=0))
        self.cli("view.json:1")
        self.v = fixture()
        self.v["rows"][0]["cells"]["rt"]["show"]["newest"]["unlisted"] = 1
        self.cli("view.json:1")

    def test_ambiguous_hint_on_page(self):
        data = self.result(dict(model="pair", bits="", value=95))
        self.assertIn("fits:", agree.markdown(**data))
        data = self.result(dict(model="pair", bits="", value=95), dict(model="pair", bits="", value=138))
        page = agree.markdown(**data)
        self.assertIn("2 not compared", page)
        for r in data["lines"]:
            self.assertIn(r["fits"], page)

    def test_bad_value_on_unknown_name(self):
        write_tsv(self.input, [dict(BASE, model="missing", value="bad")])
        self.cli("theirs.tsv:2")

    def test_spellings_and_priority(self):
        for machine in ("a-1", "A 1", "a_.1", "Desk.ONE", "dEsK_oNe"):
            r = self.one(machine=machine, model="mini-model", task="SMALL.chat", runtime="runner_plus",
                         processor="Main.Core", measure="sPeEd")
            self.assertEqual((r["ours"], r["verdict"]), (1, A))
        self.assertEqual(self.one(machine="missing")["why"], 'we have no machine called "missing"')
        self.names = self.folder / "names.tsv"
        aliases = [dict(kind="machine", theirs="A 1", ours="b"), dict(kind="task", theirs="1024/256", ours="t")]
        write_tsv(self.names, aliases)
        self.assertEqual(self.one(task="1024/256", model="other")["ours"], 10)
        write_tsv(self.names, aliases + [dict(aliases[0], ours="a-1")])
        r = self.one()
        self.assertEqual((r["verdict"], r["why"]), (X, 'we have several machines called "a-1": a-1, b'))
        aliases = [dict(kind=k, theirs="external." + k, ours=BASE[k]) for k in agree.KINDS]
        write_tsv(self.names, aliases)
        self.assertEqual(self.one(**{k: "External_" + k for k in agree.KINDS})["ours"], 1)
        self.names = None
        self.v["machines"].append(dict(id="a_1"))
        r = self.one(machine="A.1")
        self.assertEqual((r["verdict"], r["why"]), (X, 'we have several machines called "A.1": a-1, a_1'))
        self.assertEqual(self.one(machine="a-1")["ours"], 1)

    def test_shared_names(self):
        self.assertEqual(self.one(model="lost")["why"], 'we have no model called "lost"')
        for kind in ("model", "task", "runtime"):
            self.v[kind + "s"].extend([dict(id="item2", label="Twin"), dict(id="item1", label="Twin")])
        for kind in ("machine", "model", "task", "runtime"):
            with self.subTest(kind=kind):
                r = self.one(**{kind: "twin"})
                ids = "c, d" if kind == "machine" else "item1, item2"
                self.assertEqual((r["verdict"], r["ours"]), (X, ""))
                self.assertEqual(r["why"], f'we have several {kind}s called "twin": {ids}')
        self.v["models"].extend(dict(id=i, label="Twin") for i in ("item6", "item5", "item4", "item3"))
        self.assertEqual(self.one(model="Twin")["why"],
                         'we have several models called "Twin": item1, item2, item3, item4, item5 and 1 more')

    def test_typographic_dashes(self):
        self.assertEqual(self.one(machine="Desk–One", task="Small\u00a0Chat", runtime="Runner‑Plus")["ours"], 1)

    def test_bits(self):
        for bits in ("int4", "4-bit", "Q4_0", "004"):
            with self.subTest(bits=bits):
                self.assertEqual(self.one(bits=bits)["verdict"], A)
        with self.subTest(direction="ours"):
            self.assertEqual(self.one(model="wide", bits="16", value=10)["verdict"], A)
        self.ns["1"]["conditions"]["bits"] = "Q4_0"
        self.assertEqual(self.one(bits="fp16")["why"], "they measured 16 bit, ours are 4 bit")

    def test_mark_alone(self):
        r = self.one(file="", file_mark="mark")
        self.assertEqual((r["not_named"], r["sure"]), ("", "same"))
        r = self.one(file="", file_mark="old", release="", value=95)
        self.assertEqual((r["ours"], r["not_named"]), (11, "release"))

    def test_release(self):
        with self.subTest(shown=True):
            self.assertEqual(self.one(release="0.21.0")["sure"], "same")
        for tag, mark, ref in [("0.20.RC", "", 12), ("V0.20.rc", "old", 11), ("V0.19", "", 13)]:
            with self.subTest(tag=tag):
                r = self.one(release=tag, value=95, file_mark=mark)
                self.assertEqual((r["ours"], r["verdict"], r["sure"]), (ref, A, "same"))
        self.assertEqual(self.one(release="0.20", file_mark="old")["ours"], 1)

    def test_one_release(self):
        """What is one release is asked of the lists: they and the choice of the numbers use the same function."""
        for a, b, one in [("v0.21.0", "0.21.0", True), ("V0.21.0", "0.21.0", True), ("v0.21.0", "v0.16.0", False), ("b13368", "b13800", False),
                          ("b13368", "b13368-snapdragon", False), ("vega-3", "ega-3", False), ("main-da28df6aa", "main-da28df6aa-pregpu", False)]:
            with self.subTest(a=a, b=b):
                self.assertEqual((agree.same("release", a, b), agree.same("release", b, a)), (one, one))

    def test_a_build_in_the_release(self):
        """`b13368-win-vulkan-x64` is release b13368 and build vulkan: the number of that build is taken, and another build is a difference."""
        self.lists = {"runtimes": {"rt": {"release_texts": [{"names": "(b[0-9]+)-win-vulkan-x64", "build": "vulkan"}, {"names": "(b[0-9]+)-win-cpu-x64", "build": "cpu"},
                                                            {"names": "(b[0-9]+)-win-cuda-[0-9.]+-x64", "build": "cuda"}]}}}
        self.ns["1"].update(release="b13800", settings=dict(build="vulkan"))
        self.ns["12"].update(release="b13368", settings=dict(build="cuda"))
        self.ns["13"].update(release="b13368", settings=dict(build="vulkan"))
        for tag, settings, ref, sure in [("b13800", "", 1, "same"), ("b13368-win-vulkan-x64", "", 13, "same"), ("B13368-win-cuda-13.5-x64", "", 12, "same"),
                                         ("b13368", "build=vulkan", 13, "same"), ("b13368", "", 12, "same"), ("b13800-win-cpu-x64", "", 1, "differs")]:
            with self.subTest(tag=tag, settings=settings):
                r = self.one(release=tag, settings=settings, value=1024.5 if ref == 1 else 95)
                self.assertEqual((r["ours"], r["verdict"], r["sure"]), (ref, A, sure))
        self.assertEqual(r["differs"], "settings.build: theirs cpu, ours vulkan")
        self.assertEqual(self.one(release="b13368-win-cpu-x64")["differs"], "release: theirs b13368, ours b13800; settings.build: theirs cpu, ours vulkan")
        for file in (dict(file="model.gguf"), dict(file_mark="sha256:" + "1" * 64)):
            with self.subTest("a file of their own does not take the build away", **file):
                r = self.one(release="b13368-win-vulkan-x64", value=95, **file)
                self.assertEqual((r["ours"], r["verdict"], r["sure"], "settings.build" in r["differs"]), (13, A, "differs", False))
        with self.subTest("the file parts two numbers of one release and build"):
            self.ns["12"].update(settings=dict(build="vulkan"))
            self.assertEqual([self.one(release="b13368-win-vulkan-x64", file_mark=mark, value=95)["ours"] for mark in ("archive", "prior", "none")], [12, 13, 12])
        with self.subTest("a number of another build gets no word of theirs"):
            data = self.result(dict(release="b13800-win-cpu-x64", value=1024.5))
            self.assertEqual((data["lines"][0]["verdict"], data["lines"][0]["sure"], data["numbers"]), (A, "differs", {}))
            self.assertEqual(list(self.result(dict(release="b13800-win-vulkan-x64", value=1024.5))["numbers"]), ["1"])
        with self.subTest("two builds in one line"), self.assertRaises(SystemExit):
            self.one(release="b13368-win-vulkan-x64", settings="build=cpu")

    def test_words_that_name_their_measure(self):
        """A word of a cell is a text or an entry with its measure; one about another measure says nothing here."""
        for words, why in [([dict(text="2 of 3 passes", measure="rate")], "2 of 3 passes"), ([dict(text="2 of 3 passes", measure="lag")], ""),
                           (["Speed: 2 of 3 passes", dict(text="LiteRT-LM: other programs ran beside it", measure="rate", place="head")], "2 of 3 passes")]:
            with self.subTest(words=words):
                self.cells[0]["beside"] = dict(newest=words)
                r = self.one()
                self.assertEqual((r["verdict"], r["why"] if why else ""), (X, why) if why else (A, ""))

    def test_the_reason_for_one_measure(self):
        """A cell gives one reason for all that it does not show, or one for each measure."""
        for why, told in ((dict(newest={"rate": "It ran on", "lag": "Not part"}), "It ran on"), ({"*": {"rate": "It ran on"}}, "It ran on"),
                          (dict(newest={"lag": "Not part"}), "not in our table")):
            with self.subTest(why=why):
                self.cells[0]["show"]["newest"].pop("rate", None)
                self.cells[0]["why"] = why
                self.assertEqual(self.one()["why"], told)

    def test_history(self):
        self.assertEqual(self.one(release="v0.20.rc", value=95)["ours"], 12)
        r = self.one(release="v0.19", file="absent", value=95)      # the release that they named, and its file is another one
        self.assertEqual((r["ours"], r["sure"], r["differs"]), (13, "differs", "file: theirs absent, ours main"))
        self.ns["12"]["values"].clear()
        r = self.one(release="v0.20.rc")
        self.assertEqual((r["ours"], r["why"]), (12, "no value for rate"))

    def test_split(self):
        self.assertEqual(self.one(model="split", value=77)["ours"], 5)
        r = self.one(model="split", measure="lag", unit="s", value=".008554")
        self.assertEqual((r["ours"], r["verdict"]), (14, A))
        self.assertEqual(self.one(model="empty")["why"], "Unavailable")
        self.assertEqual(self.one(runtime="other")["why"], "not in our table")

    def test_omitted_empty_all(self):
        self.cells[5].clear()
        self.cells[5]["why"] = {"newest": "No rates"}
        self.assertEqual(self.one(model="empty")["why"], "No rates")
        self.cells[1]["show"] = {}
        self.cells[1].pop("all")
        self.assertEqual(self.one(model="pair", bits=8, value=150)["verdict"], L)

    def test_warning_for_one_measure(self):
        self.cells[4]["beside"]["newest"] = ["First Token: 2 of 3 runs"]
        self.assertEqual(self.one(model="split", value=77)["verdict"], A)
        r = self.one(model="split", measure="lag", unit="ms", value=9)
        self.assertEqual((r["ours"], r["verdict"]), (14, X))
        self.assertIn("2 of 3 runs", r["why"])
        self.ns["14"].pop("words")
        self.assertEqual(self.one(model="split", measure="lag", unit="ms", value=9)["verdict"], X)

    def test_warning_in_words_and_hints(self):
        for i in ("11", "12", "13"):
            self.ns[i]["words"] = ["Speed: 1 of 3 passes"]
        self.assertFalse(self.one(value=95)["fits"].startswith("fits:"))
        self.assertEqual(self.one(release="v0.19", value=95)["verdict"], X)

    def test_incomplete(self):
        self.assertEqual(self.one(model="short")["why"], "1 of 3 passes")
        self.cells[0]["beside"]["newest"] = ["2 of 4 runs"]
        self.assertEqual(self.one()["verdict"], A)
        self.ns["1"].pop("words")
        self.assertEqual(self.one()["why"], "2 of 4 runs")

    def test_facts(self):
        for value in ("NONE", "No", "0", "false"):
            self.assertEqual(self.one(draft=value)["verdict"], A)
        self.assertEqual(self.one(model="helper", bits=8, draft="any", value=84)["verdict"], A)
        self.assertEqual(self.one(draft="yes")["verdict"], X)
        self.assertEqual(self.one(reply="first")["verdict"], X)
        self.ns["1"]["conditions"].pop("reply")
        self.assertIn("we do not say our reply", self.one(reply="first")["why"])
        self.ns["1"]["conditions"].update(custom="green", bits=None)
        self.assertIn("we do not say our bits", self.one(custom="green")["why"])
        self.assertEqual(self.one(custom="blue")["verdict"], X)
        self.assertIn("we do not say our custom", self.one(model="pair", custom="blue")["why"])
        self.assertEqual(self.one(model="pair", bits=16)["why"], "they measured 16 bit, ours are 4 bit, 8 bit")

    def test_confidence(self):
        r = self.one(day="2025-02-02", **{"settings.threads": "123"})
        self.assertEqual(r["sure"], "same")
        self.assertIn("day", r["differs"])
        self.assertNotIn("threads", r["differs"])
        r = self.one(context="4096", file="absent", release="future", file_mark="other",
                     settings="threads=8; sampler=greedy", system="new")
        self.assertEqual(r["sure"], "differs")
        for key in ("release", "context", "file", "file_mark", "threads", "system"):
            self.assertIn(key + ":", r["differs"])
        self.assertNotIn("sampler", r["differs"])
        self.ns["1"]["conditions"]["context"] = 2048
        self.assertEqual(self.one(context=4096)["verdict"], X)

    def test_unknown_length(self):
        self.ns["1"]["context"] = "usual"
        r = self.one()
        self.assertNotIn("context", r["differs"])
        self.assertIn("we do not say our context", r["why"])

    def test_nonpositive_or_missing_value(self):
        for value in (0, -10, ""):
            r = self.one(value=value)
            self.assertEqual((r["ours"], r["verdict"]), ("", X))
        for value in (None, {}, {"v": None}, {"v": 0}):
            self.ns["1"]["values"]["rate"] = value
            r = self.one()
            self.assertEqual((r["ours"], r["verdict"], r["why"]), (1, X, "no value for rate"))

    def test_precision_and_boundaries(self):
        self.ns["1"]["values"]["rate"]["v"] = "105.0000000000000000000001"
        self.assertEqual(self.one(value=100)["verdict"], H)
        write_list(self.folder, "widths", [dict(DEFAULT, least=6)])
        self.assertEqual(self.one(value=100)["verdict"], A)
        write_list(self.folder, "widths", [])
        self.assertEqual(self.one()["why"], "no width is known")

    def test_estimate(self):
        for t, expected in [(19, H), (20, A), (42, A), ("42.00001", L)]:
            self.assertEqual(self.one(model="guess", value=t)["verdict"], expected)
        self.ns["9"]["values"]["rate"]["high"] = None
        self.assertEqual(self.one(model="guess", value=200)["verdict"], A)
        self.assertEqual(self.one(measure="size", unit="GiB", value=1)["verdict"], A)

    def test_overlay(self):
        exact = {k: BASE[k] for k in ("processor", "machine", "measure", "task")}
        private = self.folder / "mine"
        private.mkdir()
        write_list(self.folder, "widths", [DEFAULT, dict(exact, task="*", percent=11), dict(exact, percent=7)])
        write_list(private, "widths", [dict(exact, percent=4)])
        write_list(private, "measures", [dict(id="rate", label="New label", unit="tokens/s", digits=2)])
        (private / "models.jsonl").write_text("bad")
        write_tsv(self.input, [dict(BASE, measure="New label")])
        self.assertEqual(self.cli("", "--lists", private)[0]["width"], "4")
        write_list(private, "widths", [dict(exact, out=True)])
        self.assertEqual(self.cli("", "--lists", private)[0]["width"], "11")
        write_list(self.folder, "widths", [DEFAULT, DEFAULT])
        self.cli("widths.jsonl:2")

    def test_hints(self):
        for i in range(15, 20):
            self.ns[str(i)] = dict(self.ns["1"], values=dict(rate=dict(v=i)), settings={str(j): 1 for j in range(20-i)})
            self.cells[0]["all"].append(i)
        self.ns["19"]["words"] = ["1 of 3 passes"]
        write_list(self.folder, "widths", [dict(DEFAULT, percent=20)])
        f = self.one(value=17)["fits"]
        self.assertEqual([s.split()[0] for s in f[6:].split("; ")], ["18.0", "17.0", "16.0"])
        self.assertEqual(self.one()["fits"], "")

    def test_hint_equivalence(self):
        self.cells[0]["all"] = [1, 11, 12, 13]
        self.ns["13"] = dict(self.ns["1"], release="0.21.0", values=dict(rate=dict(v=95)))
        self.assertIn("same recorded details", self.one(value=95)["fits"])

    def test_text_helper(self):
        self.ns["13"]["draft"] = "assistant"
        self.assertIn("assistant", self.one(value=95)["fits"])

    def test_ambiguity(self):
        self.ns["3"]["file"] = dict(name="backup", mark="unique")
        data = self.result(dict(model="pair", bits="", value=95, file_mark="unique"))
        r = data["lines"][0]
        self.assertEqual((r["verdict"], r["ours"]), (X, ""))
        self.assertIn("4 bit 138, 8 bit 95.1", r["why"])
        self.assertIn("fits: 95.1 (8 bit", r["fits"])
        self.assertIn(r["fits"], agree.markdown(**data))

    def test_reader_rounding(self):
        data = self.result(*(dict(value=v) for v in ("9.995", "0.555", "99.96", "13.25", "9.996", "1,234.5")))
        page = agree.markdown(**data)
        self.assertEqual(page.count("1,025 vs 10.0 "), 2)
        for s in ("1,025 vs 0.56 ", "1,025 vs 100 ", "1,025 vs 13.3 ", "1,025 vs 1,235 "):
            self.assertIn(s, page)
        self.assertIn("1,025", agree.markdown(lines=[], counts=Counter({H: 1025})))
        self.assertIn("ours higher 10,145%", agree.markdown(**self.result(dict(value=10))))
        self.assertIn("ours higher 13.2%", agree.markdown(**self.result(dict(value=905))))
        self.assertIn("ours higher 5.62%", agree.markdown(**self.result(dict(value=970))))
        self.assertIn("fits: 1,025", self.one(release="v0.19", value=1024)["fits"])
        self.assertEqual(data["lines"][0]["our_value"], "1024.5")
        self.assertEqual(data["lines"][0]["their_value"], "9.995")

    def test_first_token(self):
        self.ns["1"]["values"]["lag"]["v"] = 65.5
        token = dict(measure="First Token", unit="ms", value="65.5")
        data = self.result(token, dict(token, value=80), dict(token, model="wide", bits=16), dict(token, value=50))
        page = agree.markdown(**data)
        self.assertIn("66 vs 80 · ours lower 18.1%", page)
        self.assertIn("20 vs 66 · ours lower", page)
        self.assertIn("66 vs 50 · ours higher 31.0%", page)
        self.assertEqual(data["counts"], {A: 1, H: 1, L: 2})
        self.assertEqual(data["lines"][1]["percent"], "-18.125")
        self.assertEqual(data["lines"][0]["their_value"], "65.5")
        self.assertEqual(data["lines"][0]["our_value"], "65.5")

    def test_list_digits(self):
        self.ns["1"]["values"]["lag"]["v"] = 65.5
        write_list(self.folder, "measures", [dict(id="lag", label="First Token", unit="ms", digits=1)])
        write_tsv(self.input, [dict(BASE, measure="first token", unit="s", value=".12345")])
        r, = self.cli()
        self.assertIn("65.5 vs 123.5 ", (self.output / "agree.md").read_text())
        self.assertEqual(D(r["their_value"]), D("123.45"))
        self.assertEqual(set(r), set(agree.FIELDS) | {"theirs"})

    def test_custom_steps(self):
        write_list(self.folder, "measures", [dict(id="rate", label="Speed", digits=[[95.145, 3], [0, 0]])])
        data = self.result(dict(model="pair", bits="", value=95), dict(value="95.1449"))
        self.assertIn("4 bit 138.240, 8 bit 95.145", data["lines"][0]["why"])
        self.assertIn("fits: 95.145 ", data["lines"][0]["fits"])
        self.assertIn("1,024.500 vs 95 ", agree.markdown(**data))

    def test_added_measure(self):
        self.v["measures"].append(dict(id="pause", label="Pause", unit="ms", better="low", digits=2))
        self.ns["1"]["values"]["pause"] = dict(v=4.125)
        self.cells[0]["show"]["newest"]["pause"] = 1
        write_list(self.folder, "measures", [dict(id="pause", label="Pause", unit="ms", digits=[[4, 3], [0, 1]])])
        data = self.result(dict(measure="Pause", unit="ms", value="2.25"))
        self.assertIn("4.125 vs 2.3 ", agree.markdown(**data))

    def test_half_away_from_zero(self):
        measure = dict(id="custom", digits=[[10, 1], [0, 2]])
        for value, shown in [("12.25", "12.3"), ("-12.25", "-12.3"), ("-2.125", "-2.13")]:
            with self.subTest(value=value):
                self.assertEqual(agree.pretty(value, measure), shown)

    def test_missing_digits(self):
        write_list(self.folder, "measures", [dict(id="lag", label="First Token", unit="ms")])
        self.cli("measures.jsonl:1: Missing digits for lag")
        write_list(self.folder, "measures", [])
        self.v["measures"].append(dict(id="custom", label="New", unit="ms"))
        self.cli("Missing digits for custom")

    def test_digits_do_not_decide(self):
        write_list(self.folder, "widths", [dict(DEFAULT, percent=0)])
        self.ns["1"]["values"]["lag"]["v"] = 65.6
        rows = [dict(measure="lag", unit="ms", value=v) for v in ("65.5", "65.6", "65.7")]
        data = self.result(*rows)
        self.assertEqual(agree.markdown(**data).count("66 vs 66 "), 2)
        self.assertEqual([r["verdict"] for r in data["lines"]], [H, A, L])
        self.v["measures"][1]["digits"] = 3
        self.assertEqual(data, self.result(*rows))

    def test_full_percent(self):
        write_tsv(self.input, [dict(BASE, value="1000000000000000")])
        self.assertEqual(D(self.cli()[0]["percent"]), D("-99.99999999989755"))

    def test_report_order_and_cut(self):
        data = self.result(dict(value=950, file=""), dict(value=100, file="bad"), dict(value=960),
                           dict(value=940), *[dict(value=800, file="") for _ in range(80)],
                           *[dict(model=str(i)) for i in range(80)])
        page = agree.markdown(**data).splitlines()
        self.assertLessEqual(len(page), 60)
        self.assertIn("line 5 ", page[1])
        self.assertIn("line 4 ", page[2])
        self.assertIn("line 3 ", page[3])
        self.assertIn("more differences", "\n".join(page))
        self.assertIn("more reasons", page[-1])

    def test_order_index_and_value_independence(self):
        rows = [dict(source=str(i), value=v) for i, v in enumerate((800, 1024, 1300))]
        rows += [dict(source="history", release="v0.19"), dict(source="skip", model="unknown")]
        a = self.result(*rows)
        self.assertEqual(a["numbers"]["1"]["rate"], dict(word="both", lines=[2, 3, 4]))
        def pairs(data):
            return [(r["ours"], r["verdict"]) for r in data["lines"]]
        self.assertEqual(pairs(a), pairs(self.result(*reversed(rows)))[::-1])
        for n in self.ns.values():
            n["values"] = {"rate": {"v": 1}}
        self.assertEqual([i for i, _ in pairs(a)], [i for i, _ in pairs(self.result(*rows))])

    def test_no_early_values(self):
        class Guard(dict):
            def __getitem__(self, key):
                if key == "values":
                    raise AssertionError("early value read")
                return super().__getitem__(key)
            def get(self, key, default=None):
                return self[key] if key in self else default
        self.v["numbers"] = {i: Guard(n) for i, n in self.ns.items()}
        table = agree.Table(self.v, [], None)
        self.assertEqual(table.lookup(self.cells[:1], "rate", dict(BASE, release="v0.19"), []), [13])

    def test_limits(self):
        source = Path(agree.__file__).read_text()
        self.assertLess(len(source.splitlines()), 360)
        for n in ast.walk(ast.parse(source)):
            if isinstance(n, ast.FunctionDef):
                self.assertLessEqual(n.end_lineno - n.lineno + 1, 40, n.name)

@unittest.skipUnless((NEXT / "choose.py").is_file(), "optional next/choose.py absent")
class Chooser(unittest.TestCase):
    def test_width_and_endpoints(self):
        import choose
        view = fixture()
        widths = [DEFAULT, dict(DEFAULT, machine="kind:box", percent=8),
                  dict(DEFAULT, processor="q", measure="rate", percent=7),
                  dict(DEFAULT, machine="b", measure="lag", percent=6, least=10),
                  dict(DEFAULT, machine="a-1", task="long", percent=3),
                  dict(DEFAULT, machine="a-1", processor="p", percent=4),
                  dict(DEFAULT, machine="a-1", processor="p", measure="lag", percent=2),
                  dict(DEFAULT, machine="a-1", processor="p", measure="lag", task="t", percent=1)]
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            write_list(Path(tmp), "widths", widths)
            table = agree.Table(view, [Path(tmp)], None)
        lists = {k + "s": v for k, v in table.catalog.items()}
        oracle = choose.Table(dict(lists, widths=table.widths), {}, None)
        alike = dict.fromkeys(choose.F.DIFFERENCES)
        for machine, p, m, t in product(view["machines"], *[table.catalog[k] for k in ("processor", "measure", "task")]):
            key = dict(machine=machine["id"], processor=p, task=t, context=None)
            w = agree.width(table.widths, machine, p, m, t)
            self.assertEqual(w, oracle.width(key, m), (key, m))
            high, low = (H, L) if table.catalog["measure"][m]["better"] == "high" else (L, H)
            for how, lo, hi in [("timed", 30, 150), ("estimate", 80, 130),
                                ("estimate", None, 130), ("estimate", 80, None)]:
                a = dict(key, values={m: dict(how=how, v=100, low=lo, high=hi)})
                for x in map(D, "1 70 75 80 95 100 105 105.001 110 110.1 136.5 140 141".split()):
                    b = dict(key, values={m: dict(how="timed", v=x)})
                    sides = choose.scoring.outcomes(oracle, {**alike, **a}, {**alike, **b}, m, [], None)
                    near = choose.scoring.near(oracle, {**alike, **a}, {**alike, **b}, m)     # no order is stated so close together
                    expected = A if near else high if sides == {"a"} else low if sides == {"b"} else A
                    self.assertEqual(agree.verdict(a, m, x, w)[0], expected, (m, a, x, w))


if __name__ == "__main__":
    unittest.main()
