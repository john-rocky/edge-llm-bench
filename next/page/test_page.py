"""Contract checks with generated measurements. Run with NODE set to Node's path."""

import contextlib
from copy import deepcopy
from html.parser import HTMLParser
import importlib.util
import io
import json
import re
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from next.page.contract import faults
sys.path.insert(0, str(HERE))
import build

NODE = os.environ.get("NODE") or shutil.which("node")
STEPS = [[99.95, 0], [9.995, 1], [0, 2]]
ASSETS = ("build.py", "check_words.py", "page.js", "page.css", "words.json")
WORDS = json.loads((HERE / "words.json").read_text(encoding="utf-8"))


def setUpModule():
    if not NODE:
        raise unittest.SkipTest("Node draws the page: put it on PATH or name it in NODE")


def item(key, label, **extra):
    return dict(id=key, label=label, **extra)


def fixture():
    numbers = {}

    def cell(rt, index, rate, delay, same=True):
        for offset in range(3):
            n = index + offset
            numbers[str(n)] = dict(
                runtime=rt, release=f"rev-{n}", day="2026-12-27" if offset == 0 else "2025-01-02",
                session=f"s-{n}", runs=3, context=2048, settings={"threads": 4},
                file=dict(name="model.bin", link="https://example.org/file", bits="fine", mark="abc"),
                draft=None, answers="two right", notes=["Sunny"], command="bench --size 1",
                source="https://example.org/record", future={"array": [False, 1]},
                values={
                    "speed": dict(v=rate + offset, low=rate - 1, high=rate + 2),
                    "time": dict(v=delay, how="estimate"),
                })
        show = {"now": dict(speed=index, time=index), "peak": dict(speed=index + 1, time=index)}
        if same:
            show["aligned"] = dict(speed=index, time=index)
        return dict(all=[index, index + 1, index + 2], show=show,
                    why={} if same else {"aligned": "Skipped on that date."},
                    beside={"peak": ["earlier build"]})

    def row(key, model, condition, cells, device="box", processor="unit", task="test"):
        return dict(id=key, machine=device, processor=processor, task=task,
                    model=model, condition=condition, day="2026-12-27", cells=cells)

    z = cell("z", 0, 138, 50)
    # This is deliberately not the highest speed.
    z["best"] = {"now": ["speed"], "aligned": ["time"]}
    rows = [
        row("b", "second", "cold", {"a": cell("a", 30, 30, 10)}),
        row("a", "first", "cold", {"z": cell("z", 20, 200, 80),
                                    "a": dict(all=[], show={}, why={"*": "No run finished."})}),
        row("z", "first", "warm", {"a": cell("a", 10, 300, 10, False), "z": z}),
        row("y", "second", "warm", {"z": cell("z", 40, 145, 15)}),
        row("extra", "second", "cold", {"off": cell("off", 50, 1, 5)}, "alt", "u2", "t2"),
    ]
    return dict(
        contract=1, made=dict(at="2026-12-29T12:00:00Z", source="fixture", link="https://example.org"),
        measures=[item("speed", "Speed", unit="per second", better="high", digits=STEPS),
                  item("time", "Time", unit="s", better="low", digits=0)],
        views=[item("now", "Recent"), item("peak", "Peak"), item("aligned", "Together", one_day=True)],
        machines=[item("idle", "Idle"), item("box", "Box"), item("alt", "Other")],
        processors=[item("unit", "Unit"), item("u2", "Second unit")],
        tasks=[item("test", "Test"), item("t2", "Other test")],
        models=[item("first", "Qwen3-4B"), item("second", "Alpha")],
        conditions=[item("warm", "Warm"), item("cold", "Cold")],
        runtimes=[item("z", "Zulu"), item("a", "Able"), item("off", "Away")],
        rows=rows, numbers=numbers,
        left_out=[dict(what="Trial", why="Stopped", source="https://example.org/trial")],
        notes=[dict(title="Method", text="Repeat twice.")],
    )


def extended():
    data = fixture()
    data.update(contract=2, title="Bench report", legend="Green marks a tie or win.",
                compares=[item("whole", "Everyone"), item("az", "Both", runtimes=["a", "z"]),
                          item("two", "Two", runtimes=["off", "z"])])
    data["views"][0]["about"] = "Most recent run."
    data["conditions"].append(item("other", "Other setting", listed=False))
    rows = data["rows"]
    data["numbers"]["60"] = dict(data["numbers"]["50"], release="rev-60")
    rows.append(dict(rows[2], id="v", condition="other", cells=rows[4]["cells"]))
    rows[2]["cells"]["off"] = dict(all=[60], show={key: dict(speed=60, time=60)
                                                    for key in ("now", "peak", "aligned")})
    rows[2]["cells"]["a"]["best_in"] = {"az": {"now": ["speed"]}}
    rows[2]["open"] = {"now": ["Too few runs.", "Retry tomorrow."], "peak": ["No overlap."]}
    data["changes"] = [
        {"row": row, "runtime": rt, "measure": "speed", "from": n + 1, "to": n,
         "way": way, "percent": percent}
        for row, rt, n, way, percent in [("b", "a", 30, "faster", 5),
                                        ("extra", "off", 50, "slower", 10.1),
                                        ("v", "off", 50, "slower", 11.8),
                                        ("z", "z", 0, "slower", 0.55)]
    ]
    data["left_out"].extend([
        dict(what="Elsewhere", why="Stopped", machine="alt"),
        dict(what="Later", why="Stopped", task="t2"),
        dict(what="Another unit", why="Stopped", processor="u2"),
        dict(what="One", why="Stopped", model="first"),
        dict(what="Two", why="Stopped", model="second"),
    ])
    return data


def overview():
    data = extended()
    data.update(contract=3, together=[item("both", "Speed and time", measures=["speed", "time"])])
    rows = data["rows"]
    # Only the unlisted line has numbers for this runtime in the first table.
    rows[5]["cells"] = deepcopy(rows[5]["cells"])
    del data["numbers"]["60"]
    rows[2]["cells"]["off"] = dict(all=[], why={"*": "No record."})
    data["runtimes"].append(item("never", "Absent"))
    rows[1]["cells"]["never"] = dict(all=[], why={"*": "Unavailable."})
    rows[2].update(day={"aligned": "2026-12-27"}, coverage={"aligned": [1, 2]})
    for rt in ("a", "z"):
        cell = rows[2]["cells"][rt]
        cell["history"] = cell["all"]
    rows[2]["cells"]["z"]["beside"]["now"] = [dict(measure="time", text="First pass")]
    return data


def grid(count):
    """Two complete columns per measure, with a different model on each line."""
    data = fixture()
    data.update(contract=3, rows=[], numbers={}, models=[], views=data["views"][:1],
                runtimes=data["runtimes"][:2],
                together=[item("both", "Speed and time", measures=["speed", "time"])])
    for i in range(count):
        key = str(i)
        data["models"].append(item(key, "Model " + key))
        cells = {}
        for j, rt in enumerate(("z", "a")):
            n = 2 * i + j
            data["numbers"][str(n)] = dict(runtime=rt, release="main", day="2026-12-27", runs=1,
                                           values=dict(speed=dict(v=100 + n), time=dict(v=10 + n)))
            cells[rt] = dict(all=[n], show={"now": dict(speed=n, time=n)}, beside={"now": []})
        data["rows"].append(dict(id=key, model=key, condition="warm", machine="box",
                                 processor="unit", task="test", cells=cells))
    return data


def replaced():
    data = grid(9)
    data["machines"][1].update(behind="alt", label='Old <&" box', kind="old")
    data["conditions"][1]["listed"] = False
    data["models"][1]["label"] = 'Model <1 & "one"'
    data["runtimes"][1]["label"] = "A&B"
    data["compares"] = [item("all", "All"), item("az", "Both", runtimes=["a", "z"])]
    data["legend"] = "One legend"
    data["notes"].append(dict(title="Table", text="Old method", table=dict(kind=["old"], one_day=False)))
    rows = data["rows"]
    rows[0]["machine"] = "alt"
    rows[2]["condition"] = "cold"
    rows.append(dict(rows[1], machine="alt", id="new", cells={"z": rows[1]["cells"]["z"]}))
    models = {str(i): ["z", "a"] for i in range(1, 9)}
    models["1"] = ["a"]
    data["not_yet"] = [dict(machine="alt", processor="unit", task="test", at="box", views={"now": models})]
    return data


class Element:
    def __init__(self, tag, attrs=()):
        self.tag = tag
        self.attrs = dict(attrs)
        self.children = []

    @property
    def text(self):
        return "".join(c if isinstance(c, str) else c.text for c in self.children)

    def find(self, tag, attr=None):
        hits = []
        for child in self.children:
            if isinstance(child, Element):
                if child.tag == tag and (attr is None or attr in child.attrs):
                    hits.append(child)
                hits.extend(child.find(tag, attr))
        return hits

    @property
    def elements(self):
        return [child for child in self.children if isinstance(child, Element)]

    def releases(self):
        head = self.find("thead")[0]
        _, second = head.find("tr")
        return [small.text for th in second.find("th") for small in th.find("small")]

    def columns(self):
        return [(b.attrs["data-by"], b.attrs["data-sort"]) for b in self.find("button", "data-sort")]

    def lines(self):
        return [tr.attrs.get("data-line") or tr.attrs["data-withheld"] for tr in self.find("tr") if {"data-line", "data-withheld"} & tr.attrs.keys()]

    def values(self):
        return {(td.attrs["data-row"], td.attrs["data-runtime"], td.attrs["data-measure"]): td
                for td in self.find("td", "data-row")}

    def places(self):
        return {(td.attrs["data-row"], td.attrs["data-runtime"]): td
                for td in self.find("td", "data-row")}


class Parser(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.root = Element("root")
        self.stack = [self.root]
        self.feed(markup)
        self.close()
        if len(self.stack) != 1:
            raise ValueError(self.stack[-1].tag)

    def handle_starttag(self, tag, attrs):
        node = Element(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in ("input", "br", "wbr", "col", "meta"):
            self.stack.append(node)

    def handle_endtag(self, tag):
        if self.stack.pop().tag != tag:
            raise ValueError(tag)

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def node(view, code, /, **state):
    """Run code on the page's program. A table here has its orders unless a test says otherwise: most of these tests are of them."""
    if isinstance(view, dict):
        view = {"orders": True, **view}
    script = """
        const p = require("./page.js");
        const words = require("./words.json");
        const {view, state, carried} = JSON.parse(require("fs").readFileSync(0, "utf8"));
        const result = (() => { %s })();
        process.stdout.write(JSON.stringify(result));
    """ % code
    result = subprocess.run(
        [NODE, "--single-threaded", "--v8-pool-size=1", "-e", script],
        cwd=HERE, input=json.dumps(dict(view=view, state=state, carried=build.folded(view) if "rows" in view else None)),
        capture_output=True, encoding="utf-8", timeout=120)
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class NewReleaseTests(unittest.TestCase):
    studio = dict(machine="Studio", processor="GPU")
    llama = dict(studio, runtime="llama.cpp", release="b10", since="Dec 27")
    one = WORDS["releaseFirst"] + ". " + WORDS["releaseOne"]
    partial = (WORDS["releaseFirst"] + ". " + WORDS["releaseSome"]).format(**llama, n=1, total=2)
    swift = one.format(**studio, runtime="MLX Swift", release="0.33.1", since="Dec 29")
    py = one.format(**studio, runtime="MLX py", release="0.33.0", since="Dec 30")
    regular = WORDS["releaseFirst"] + WORDS["releaseRegular"]
    moved = (regular + WORDS["releaseBefore"] + ". " + WORDS["releaseAll"]).format(
        runtime="llama.cpp", release="b10", machine="Book", processor="GPU", since="Dec 10", regular="Jan 1", before="b9", total=2)
    first = (regular + ". " + WORDS["releaseOne"]).format(
        runtime="llama.cpp", release="b9", machine="Book", processor="CPU", since="Dec 1", regular="Jan 2")

    def setUp(self):
        self.view = json.loads((HERE / "samples/41-new-releases.json").read_text(encoding="utf-8"))

    def lines(self, **state):
        page = Parser(node(self.view, "return p.draw(view, state, words);", **state)).root
        lines = page.find("p", "data-new-release")
        self.assertFalse(page.find("footer")[0].find("p", "data-new-release"))
        table = None
        for element in page.elements:
            if element.attrs.get("class") == "scroll":
                table = element.find("table")[0].attrs["data-part"]
            elif element in lines:
                entry = self.view["new_releases"][int(element.attrs["data-new-release"])]
                self.assertEqual(table, entry["machine"] + " " + entry["processor"])
            elif not {"data-said", "data-note"}.intersection(element.attrs):
                table = None
        return [(p.attrs["data-new-release"], p.text) for p in lines]

    def test_part_all_and_only_row_on_both_machines(self):
        self.assertEqual(self.lines(), [("0", self.partial), ("2", self.swift), ("3", self.moved), ("4", self.first)])

    def test_move_with_and_without_before(self):
        self.assertEqual(self.lines(machine="book", processor="gpu"), [("3", self.moved)])
        self.assertEqual(self.lines(processor="cpu"), [("4", self.first)])

    def test_shared_notice_without_a_notice_for_the_other_program(self):
        self.view["runtimes"][0]["counted_apart"] = ["other"]
        self.view["numbers"]["7"].update(program="other", release="b10", label="Other")
        self.view["numbers"]["1"]["program"] = "cli"
        self.assertEqual(self.lines(machine="studio")[0], ("0", self.one.format(**self.llama)))
        self.view["numbers"]["1"]["program"] = "other"
        self.assertEqual(self.lines(machine="studio"), [("2", self.swift)])

    def test_only_fastest_shows_one_program_and_no_row_shows_llama(self):
        self.assertEqual(self.lines(machine="studio", view="fastest"), [("1", self.py), ("2", self.swift)])
        self.assertEqual(self.lines(machine="book", view="fastest"), [])

    def test_search_fold_and_measure_keep_counts_of_the_view(self):
        self.assertEqual(self.lines(find="absent"), [])
        for choices in (dict(find="Reed"), dict(others=True), dict(measure="decode_tps")):
            with self.subTest(choices=choices):
                self.assertEqual(self.lines(machine="studio", **choices), [("0", self.partial), ("2", self.swift)])

    def test_pair_does_not_limit_the_notes(self):
        self.view["runtimes"].append(item("other", "Other"))
        self.view["numbers"]["14"] = dict(self.view["numbers"]["2"], runtime="other")
        self.view["rows"][0]["cells"]["other"] = dict(all=[14], show={"newest": {"decode_tps": 14}})
        self.view["compares"] = [item("all", "All"), item("pair", "Pair", runtimes=["llama.cpp", "other"])]
        self.assertEqual(self.lines(machine="studio", compare="pair"), [("0", self.partial), ("2", self.swift)])

    def test_future_number_does_not_count(self):
        self.view["numbers"]["7"]["day"] = "2027-01-03"
        self.assertEqual(self.lines(machine="studio")[0][1], self.one.format(**self.llama))

    def test_only_tables_of_the_chosen_task_but_count_the_whole_place(self):
        self.view["tasks"].append(item("chat", "Chat"))
        for row in self.view["rows"][3:]:
            row["task"] = "chat"
        self.assertEqual(self.lines(task="text"), [("0", self.partial), ("2", self.swift), ("3", self.moved)])
        self.assertEqual(self.lines(task="chat"), [("3", self.moved), ("4", self.first)])

    def test_left_out_row_does_not_count(self):
        self.view.update(withheld=[dict(row="r2", view="newest", since="2026-12-30")], withheld_of={"newest": 5})
        self.assertEqual(self.lines(machine="studio"), [("0", self.one.format(**self.llama)), ("2", self.swift)])

    def test_labels_and_old_dates_as_on_the_page(self):
        self.view["machines"][1]["label"] = "Book <2>"
        self.view["new_releases"][3]["since"] = "2025-12-10"
        for n in self.view["numbers"].values():
            if n["release"] == "b10":
                n["label"] = "b10 & GPU"
        expected = self.moved.replace("b10", "b10 & GPU").replace("Book", "Book <2>").replace("Dec 10", "Dec 10, 2025")
        self.assertEqual(self.lines(machine="book", processor="gpu"), [("3", expected)])

    def test_optional_field_and_entry_form(self):
        entries = self.view.pop("new_releases")
        self.assertEqual(faults(self.view), [])
        self.assertEqual(faults(dict(self.view, new_releases=[])), [])
        self.assertEqual(faults(dict(self.view, new_releases=entries)), [])
        first = entries[0]
        for bad in (None, [None], [first, first], [dict(first, machine="lost")], [dict(first, processor="lost")],
                    [dict(first, runtime="lost")], [dict(first, program="")], [dict(first, release=None)],
                    [dict(first, since="2026-02-29")], [dict(first, regular_since="yesterday")],
                    [dict(first, before="b8")], [dict(entries[3], before="")]):
            with self.subTest(bad=bad):
                errors = faults(dict(self.view, new_releases=bad))
                self.assertTrue(errors and all(e.startswith("new_releases") for e in errors), errors)


class WithheldTests(unittest.TestCase):
    line = ("Left out of this view since {day}: an automatic check of this row did not pass. "
            "It returns when the check passes.")
    one = "An automatic check left out 1 of the {N} rows that this view has for all machines, models and tasks. It is marked where it would stand."
    many = "An automatic check left out {n} of the {N} rows that this view has for all machines, models and tasks. Each is marked where it would stand."

    def setUp(self):
        self.view = json.loads((HERE / "samples/12-withheld.json").read_text(encoding="utf-8"))
        self.first, self.missing = self.view["withheld"]
        self.made = "Dec 29"          # the day of the build

    def draw(self, **state):
        return Parser(node(self.view, "return p.draw(view, state, words);", **state)).root

    def trs(self, page):
        return [tr for tr in page.find("tr") if {"data-line", "data-withheld"} & tr.attrs.keys()]

    def test_row(self):
        page = self.draw(open=["r1"], others=True)
        self.assertEqual(page.lines(), ["r1", "r3", "r2"])
        row = self.trs(page)[0]
        self.assertEqual([x.tag for x in row.elements], ["th", "td"])
        head, cell = row.elements
        self.assertEqual(head.text, "Qwen3-4B4 bit")
        self.assertEqual(cell.text, self.line.format(day="Dec 28"))
        self.assertEqual(cell.attrs["colspan"], "3")
        self.assertFalse(row.find("button") + row.find("sup") + row.find("b") + row.find("td", "data-row"))
        self.assertFalse(page.find("tr", "data-details") + page.find("tr", "data-more-of"))
        self.assertEqual(node(self.view, 'return p.readAddress(view, "#open=r1,r2").open;'), ["r2"])
        other = self.draw(view="fastest", open=["r1"])
        self.assertEqual(len(other.find("tr", "data-more-of")), 3)
        self.assertEqual(other.places()["r1", "mlx"].find("b")[0].text, "42.0")
        self.assertNotIn("automatic check", other.text)

    def test_a_row_of_one_view(self):
        page = self.draw(view="day")
        self.assertEqual(page.lines(), ["r1", "r3", "r2"])
        head, cell = self.trs(page)[1].elements
        self.assertEqual(head.text, "Qwen3-4B8 bit")
        self.assertEqual(cell.text, self.line.format(day="Dec 31, 2025"))
        self.assertEqual(cell.attrs["colspan"], "3")
        self.assertNotIn("r3", self.draw().lines())

    def test_columns(self):
        self.view = json.loads((HERE / "samples/30-distance.json").read_text(encoding="utf-8"))
        row = self.view["rows"][1]
        del row["gap"]
        row["cells"]["litert-lm"]["show"].clear()
        self.view.update(withheld=[dict(self.missing, row="r2", view="newest")], withheld_of={"newest": 3},
                         together=[item("both", "Both", measures=["decode_tps", "ttft_ms"])])
        page = self.draw(sort="*")
        self.assertEqual(page.lines(), ["r1", "r2"])
        self.assertEqual(len(page.columns()), 8)
        cell, = self.trs(page)[1].find("td")
        self.assertEqual(cell.attrs["colspan"], "8")

    def test_changes(self):
        self.view["numbers"]["7"] = dict(self.view["numbers"]["1"], values={"decode_tps": {"v": 40}})
        self.view["rows"][0]["cells"]["mlx"]["all"].append(7)
        self.view["changes"] = [{"row": "r1", "runtime": "mlx", "measure": "decode_tps",
                                 "from": 7, "to": 1, "way": "faster", "percent": 5}]
        self.assertFalse(self.draw(changes="all").find("button", "data-change"))
        self.assertEqual(len(self.draw(view="fastest", changes="all").find("button", "data-change")), 1)

    def test_choices(self):
        for key in ("machine", "processor", "task"):
            self.view[key + "s"].append(item("other", "Other " + key))
            self.view["rows"][1][key] = "other"
        choices = dict(view="day", machine="other", processor="other", task="other", find="qwen 3")
        page = self.draw(**choices)
        self.assertEqual(page.lines(), ["r3"])
        self.assertIn("Other machine · Other processor", page.find("thead")[0].text)
        self.assertEqual(page.find("td")[0].attrs["colspan"], "1")
        self.assertNotIn("r3", self.draw(**dict(choices, find="reed")).lines())
        self.assertNotIn("r3", self.draw(view="day", machine="studio").lines())
        self.assertNotIn("r3", self.draw(view="day", processor="gpu").lines())
        self.assertNotIn("r3", self.draw(view="day", task="text-1k").lines())

    def test_runtime_sort(self):
        self.view["compares"] = [item("all", "All"), item("yes", "With", runtimes=["mlx", "litert-lm"]),
                                 item("no", "Without", runtimes=["mlx", "llama-cpp"])]
        self.assertEqual(self.draw(view="day", compare="yes").lines(), ["r1", "r3", "r2"])
        self.assertEqual(self.draw(view="day", compare="no", others=True).lines(), ["r1", "r2"])
        self.assertEqual(self.draw(view="day", sort="mlx").lines(), ["r2", "r1", "r3"])
        self.assertEqual(self.draw(sort="mlx").lines(), ["r2", "r1"])

    def test_the_way_to_a_left_out_line(self):
        """A model that is looked for elsewhere: the way says "all runtimes" where the two that are compared are no choice."""
        self.view["machines"].append(item("phone", "Phone"))
        self.view["compares"] = [item("all", "All"), item("two", "Two", runtimes=["mlx", "llama-cpp"])]
        row = next(r for r in self.view["rows"] if r["id"] == "r3")
        row.update(machine="phone", model="reed-1b")
        row["cells"] = {"mlx": dict(all=[7])}
        self.view["numbers"]["7"]["runtime"] = "mlx"
        self.view["withheld"] = [dict(view=v["id"], row="r3", since="2026-12-28") for v in self.view["views"]]
        self.view["withheld_of"] = {v["id"]: 3 for v in self.view["views"]}
        self.view["rows"][-1]["model"] = "qwen3-4b"
        for compare, said in (("two", "Phone · GPU · Text, 1K in, 256 out (All)"), ("all", "Phone · GPU · Text, 1K in, 256 out")):
            way, = [a for a in self.draw(machine="studio", compare=compare, find="reed").find("a", "data-place")]
            self.assertEqual(way.text, said)
            self.assertNotIn("compare=two", way.attrs["href"])

    def test_a_left_out_line_folds_nothing_and_is_not_folded(self):
        """A left-out line decides nothing about the others, and stands where it would, also where the others of its kind are folded."""
        self.view["conditions"][1]["under"] = "4bit"
        self.view["withheld"] = [dict(view="newest", row="r1", since="2026-12-28")]
        self.view["withheld_of"] = {"newest": 3}
        r3 = self.view["rows"][1]
        r3["cells"]["litert-lm"]["show"] = {v: {"decode_tps": 7} for v in ("newest", "fastest", "day")}
        page = self.draw()
        self.assertEqual(page.lines(), ["r1", "r3", "r2"])          # below a line with the same runtime it would be folded
        self.assertFalse(page.find("button", "data-folded"))
        self.assertEqual(self.draw(view="fastest").lines(), ["r1", "r2"])
        self.view["withheld"][0]["row"] = "r3"
        r3["cells"]["litert-lm"]["show"].pop("newest")
        self.view["rows"][0]["cells"]["litert-lm"]["show"]["newest"] = {"decode_tps": 3}
        for kind in ("under", "listed"):
            with self.subTest(kind=kind):
                self.assertEqual(self.draw().lines(), ["r2", "r1", "r3"])
                self.view["conditions"][1] = item("8bit", "8 bit", listed=False)

    def test_columns_and_the_word_alone_come_from_the_lines_with_numbers(self):
        r1, r3, r2 = self.view["rows"]
        self.view["numbers"]["9"] = dict(self.view["numbers"]["7"], runtime="core")
        self.view["runtimes"].append(item("core", "Core"))
        r1["cells"]["core"] = dict(all=[9])
        r3["cells"]["litert-lm"]["show"] = {"newest": {"decode_tps": 7}}
        self.view["withheld"] = [dict(view="newest", row="r1", since="2026-12-28"), dict(view="day", row="r3", since="2026-12-28")]
        page = self.draw()
        self.assertEqual(len(page.columns()), 3)          # none for the fourth runtime, which only the left-out line has
        r2["cells"] = {"mlx": r2["cells"]["mlx"]}
        r3["model"] = "reed-1b"
        self.assertFalse(self.draw().find("tr", "data-alone"))          # nothing with two numbers stands above
        for row in (r2, r3):
            self.view["withheld"].append(dict(view="newest", row=row["id"], since="2026-12-28"))
            for cell in row["cells"].values():
                cell.get("show", {}).pop("newest", None)
        self.view["withheld_of"]["newest"] = 4
        self.view["rows"].append(dict(r2, id="r4", condition="8bit"))
        self.assertEqual([self.draw().lines(), len(self.draw().columns())], [["r1", "r2", "r3"], 4])          # left-out lines alone: their own columns

    def test_a_table_of_left_out_lines_without_any_number(self):
        self.view["machines"].append(item("phone", "Phone"))
        self.view["rows"][1].update(machine="phone", cells={})
        self.view["withheld"].append(dict(view="newest", row="r3", since="2026-12-28"))
        self.view["withheld_of"]["newest"] = 3
        page = self.draw(machine="phone")
        row, = self.trs(page)
        self.assertEqual([td.attrs["colspan"] for td in row.find("td")], ["1"])
        self.assertEqual([th.attrs.get("colspan") for th in page.find("thead")[0].find("th")], ["2"])          # one head over both cells
        # What is looked for has its numbers on the other machine, for the measure that is chosen by itself.
        way, = self.draw(machine="phone", find="reed").find("a", "data-place")
        self.assertTrue(way.text.startswith("Studio workstation"))

    def test_the_way_to_numbers_beside_a_left_out_line(self):
        """Where a model has numbers, these decide what the way shows: the pair only when one line has both, folded lines opened."""
        r1, r3, r2 = self.view["rows"]
        self.view["machines"].append(item("phone", "Phone"))
        self.view["conditions"][1]["listed"] = False
        self.view["compares"] = [item("all", "All"), item("two", "Two", runtimes=["mlx", "llama-cpp"])]
        r2["machine"] = "phone"
        self.view["rows"].append(dict(r2, id="r4", condition="8bit", cells={"mlx": dict(all=[7], show={"newest": {"decode_tps": 7}})}))
        self.view["numbers"]["7"]["runtime"] = "mlx"
        r3["cells"] = {}
        for cell in r2["cells"].values():
            cell["show"].pop("newest")
        self.view["withheld"] = [dict(view="newest", row="r2", since="2026-12-28")]
        way, = self.draw(machine="studio", compare="two", find="reed").find("a", "data-place")
        self.assertTrue(way.text.endswith("(All)"))
        self.assertIn("others=1", way.attrs["href"])
        self.assertNotIn("compare=two", way.attrs["href"])
        self.view["rows"].pop()
        way, = self.draw(machine="studio", compare="two", find="reed").find("a", "data-place")          # the left-out line alone keeps the pair
        self.assertEqual(["(All)" in way.text, "others=1" in way.attrs["href"], "compare=two" in way.attrs["href"]], [False, False, True])

    def test_a_runtime_without_a_number_is_told_beside_a_left_out_line(self):
        r1, r3, r2 = self.view["rows"]
        r2["cells"].pop("litert-lm")
        r3["cells"]["litert-lm"]["why"]["newest"] = "Not measured."
        self.assertIn("LiteRT-LM (Not measured.)", self.draw().find("tfoot")[0].text)

    def test_the_reason_stays_where_left_out_lines_alone_are_seen(self):
        """Their columns are lent: the lines behind the fold still say why a runtime has no number."""
        r1, r3, r2 = self.view["rows"]
        self.view["conditions"][1]["listed"] = False
        r3["condition"] = r2["condition"] = "8bit"
        for row in (r3, r2):
            row["cells"]["litert-lm"] = {"why": {"*": "Not measured."}}
        self.view["withheld"] = [e for e in self.view["withheld"] if e["row"] == "r1"]
        page = self.draw(find="qwen")
        self.assertEqual([tr.attrs.get("data-withheld") for tr in self.trs(page)], ["r1"])
        self.assertIn("LiteRT-LM (Not measured.)", page.find("tfoot")[0].text)

    def test_a_line_without_numbers_beside_a_left_out_line(self):
        """Its own places say why they are empty: nothing under the table, and nothing about numbers in Details."""
        r1, r3, r2 = self.view["rows"]
        self.view["rows"].remove(r2)
        for id, cell in r3["cells"].items():
            r3["cells"][id] = {"why": {"*": "Not measured."}}
        page = self.draw(others=True, open=["r3"])
        self.assertEqual([tr.attrs.get("data-withheld") for tr in self.trs(page)], ["r1", None])
        self.assertTrue(page.columns())
        self.assertNotIn("No numbers here", page.text)
        detail, = page.find("tr", "data-details")
        self.assertFalse(detail.find("li"))

    def test_the_way_opens_the_lines_with_the_measure_that_was_chosen(self):
        """The phone offers Decode alone. At the studio a listed line has Prompt, and Decode stands behind the fold."""
        self.view = json.loads((HERE / "samples/40-withheld.json").read_text(encoding="utf-8"))
        qwen, reed, lark = self.view["rows"]
        self.view["machines"].append(item("phone", "Phone"))
        qwen["machine"] = "phone"
        self.view["measures"].append(item("prompt", "Prompt", unit="tokens/s", better="high", digits=1))
        self.view["together"] = [item("speed", "Speed", measures=["decode_tps", "prompt"])]
        for cell in (cell for row in self.view["rows"] for cell in row["cells"].values()):
            cell.setdefault("why", {})["*"] = "Other measure unavailable."
        for cell in reed["cells"].values():
            ref, = cell["all"]
            self.view["numbers"][str(ref)]["values"]["prompt"] = {"v": 300}
            cell["show"]["newest"] = {"prompt": ref}
        lark["model"] = "reed-1b"
        lark["cells"]["mlx"]["show"] = {"newest": {"decode_tps": 7}}
        del lark["cells"]["mlx"]["why"]["newest"]
        self.view["withheld"] = [e for e in self.view["withheld"] if (e["row"], e["view"]) != ("r3", "newest")]
        self.assertEqual(faults(self.view), [])
        way, = self.draw(machine="phone", measure="speed", find="Reed").find("a", "data-place")
        self.assertIn("others=1", way.attrs["href"])

    def test_an_opened_line_is_as_wide_as_a_table_without_columns(self):
        r1, r3, r2 = self.view["rows"]
        self.view["machines"].append(item("phone", "Phone"))
        r1.update(machine="phone", cells={})
        self.view["rows"].append(dict(r2, id="r4", machine="phone", cells={"mlx": {"why": {"*": "Missing here."}}}))
        page = self.draw(machine="phone", open=["r4"], others=True)
        widths = [sum(int(c.attrs.get("colspan", 1)) for c in tr.elements) for name in ("data-line", "data-details", "data-withheld")
                  for tr in page.find("tr", name)]
        self.assertEqual(widths, [2, 2, 2])

    def test_what_else_can_stand_in_the_file(self):
        """An empty list of runtimes means all of them, a line's own field of this name means nothing, and a difference in a left-out line is not told."""
        self.view["compares"] = [item("all", "All", runtimes=[]), item("two", "Two", runtimes=["llama-cpp", "litert-lm"])]
        self.view["rows"][1].update(model="reed-1b", cells={"mlx": dict(all=[7])}, withheld=True)
        self.view["numbers"]["7"]["runtime"] = "mlx"
        self.view["machines"].append(item("phone", "Phone"))
        self.view["rows"][1]["machine"] = "phone"
        self.view["rows"][2]["model"] = "qwen3-4b"
        self.assertNotIn("r3", self.draw(machine="phone").lines())
        self.view["withheld"].append(dict(view="newest", row="r3", since="2026-12-28"))
        self.view["withheld_of"]["newest"] = 3
        self.assertTrue(self.draw(machine="studio", compare="two", find="reed").find("a", "data-place"))
        self.view["differs"] = [dict(row="r1", runtime="mlx", view="newest", text="42.3 there"), dict(text="one more")]
        page = self.draw()
        self.assertNotIn("42.3", page.text)
        self.assertEqual([li.attrs["data-differ"] for li in page.find("li", "data-differ")], ["1"])
        self.assertIn("42.3", self.draw(view="fastest").text)
        self.view["differs"] = {}
        self.assertTrue(self.draw().lines())

    def test_count(self):
        for sentence in (self.line, self.one, self.many):
            self.assertIn(sentence, WORDS.values())
        page = self.draw(find="reed")
        count, = page.find("p", "data-left-out")
        self.assertEqual(count.text, self.one.format(N=2))
        self.assertLess(page.elements.index(count), page.elements.index(next(
            el for el in page.elements if el.attrs.get("class") == "scroll")))
        self.assertEqual(self.draw(view="day").find("p", "data-left-out")[0].text, self.one.format(N=3))
        self.view["withheld"].append(dict(self.missing, view="newest"))
        self.view["withheld_of"]["newest"] = 1214
        count, = self.draw(find="nothing").find("p", "data-left-out")
        self.assertEqual(count.text, self.many.format(n=2, N="1,214"))
        self.assertFalse(self.draw(view="fastest").find("p", "data-left-out"))

    def test_catalogs(self):
        for key, said in (("view", "view: unknown is not listed in views"), ("row", "row: unknown is no row of the table")):
            with self.subTest(key=key):
                view = deepcopy(self.view)
                view["withheld"][0][key] = "unknown"
                self.assertEqual(faults(view)[0], "withheld[0]." + said)

    def test_which_runtimes_a_place_belongs_to(self):
        """Those with a number in the row in any view; where no number is left of it, every choice shows the place."""
        self.view["compares"] = [item("all", "All"), item("no", "Without", runtimes=["mlx", "llama-cpp"])]
        self.assertNotIn("r3", self.draw(view="day", compare="no", others=True).lines())
        self.view["rows"][1]["cells"] = {}
        self.assertIn("r3", self.draw(view="day", compare="no", others=True).lines())

    def test_a_row_whose_numbers_went(self):
        """A number that a check found wrong leaves the file: its cell can be short, or empty, and a row can have no cell."""
        for cells in ({"litert-lm": {"all": [], "why": {"newest": "Not shown.", "fastest": "Not shown."}}}, {"litert-lm": {"all": []}}, {}):
            for id in ("r1", "r3"):
                with self.subTest(cells=cells, row=id):
                    view = deepcopy(self.view)
                    row = next(r for r in view["rows"] if r["id"] == id)
                    row["cells"] = cells
                    view["withheld"] = [e for e in view["withheld"] if e["row"] != id] + [
                        dict(view=v["id"], row=id, since="2026-12-28") for v in view["views"]]
                    view["withheld_of"] = {v["id"]: 3 for v in view["views"]}
                    used = {n for r in view["rows"] for c in r["cells"].values() for n in c["all"]}
                    view["numbers"] = {k: n for k, n in view["numbers"].items() if int(k) in used}
                    self.assertEqual(faults(view), [])
                    for v in view["views"]:
                        page = Parser(node(view, "return p.draw(view, {view:'%s', others:true, open:['%s']}, words);" % (v["id"], id))).root
                        self.assertIn(id, page.lines())
                        self.assertFalse(page.find("tr", "data-details"))

    def test_duplicate(self):
        self.view["withheld"].append(self.first)
        self.assertEqual(faults(self.view), ["withheld[2]: row r1 is already withheld in view newest"])

    def test_number(self):
        self.view["rows"][0]["cells"]["litert-lm"]["show"]["newest"] = dict(decode_tps=3)
        self.assertEqual(faults(self.view), ["withheld[0]: row r1 still shows a number in view newest"])

    def test_date(self):
        self.first["since"] = "2026-02-29"
        self.assertEqual(faults(self.view), ["withheld[0].since: expected a real date in YYYY-MM-DD form"])

    def test_future(self):
        self.first["since"] = "2026-12-30"
        self.assertEqual(faults(self.view), ["withheld[0].since: later than the page's day 2026-12-29"])

    def test_missing_total(self):
        del self.view["withheld_of"]["day"]
        self.assertEqual(faults(self.view), ["withheld_of.day: missing row count for this view"])
        del self.view["withheld_of"]
        self.assertEqual(faults(self.view), [f"withheld_of.{key}: missing row count for this view"
                                            for key in ("newest", "day")])

    def test_totals(self):
        self.view["withheld_of"]["day"] = True
        self.assertEqual(faults(self.view), ["withheld_of.day: expected a nonnegative integer"])
        self.view["withheld_of"] = []
        self.assertEqual(faults(self.view), ["withheld_of: expected an object"])

    def test_two_unknown_views_of_a_row_that_is_not_there(self):
        self.view["withheld"] += [dict(view=v, row="r9", since="2026-12-28") for v in ("x", "y", "newest")]
        said = faults(self.view)
        self.assertEqual(sorted(said), sorted(["withheld[2].view: x is not listed in views", "withheld[3].view: y is not listed in views"] +
                                              [f"withheld[{i}].row: r9 is no row of the table" for i in (2, 3, 4)]))          # no double, no count of them

    def test_small_total(self):
        self.view["withheld"].append(dict(self.missing, view="newest"))
        self.view["withheld_of"]["newest"] = 1
        self.assertEqual(faults(self.view), ["withheld_of.newest: expected 3 to 3: the rows withheld and those with a number, at most every row"])

    def test_reason(self):
        cell = self.view["rows"][0]["cells"]["mlx"]
        del cell["why"]
        self.assertEqual(faults(self.view), [])
        del cell["show"]["fastest"]
        del cell["best"]["fastest"]
        self.assertIn("view fastest: decode_tps has neither", faults(self.view)[0])

    def test_escaping(self):
        label = 'A <b> & "B"'
        self.view["models"][0]["label"] = self.view["conditions"][1]["label"] = label
        page = self.draw(view="day", find=label)
        self.assertIn("r3", page.lines())
        head = self.trs(page)[1].find("th")[0]
        self.assertEqual(head.text, label * 2)
        self.assertFalse(head.find("b"))
        self.assertEqual(head.find("span", "data-model")[0].attrs["title"], label)

    def test_orders(self):
        self.view = json.loads((HERE / "samples/09-best.json").read_text(encoding="utf-8"))
        self.view.update(withheld=[self.first], withheld_of={"newest": 2})
        for cell in self.view["rows"][0]["cells"].values():
            del cell["show"]["newest"]
            cell.get("best", {}).pop("newest", None)
        for ordered in (True, False):
            with self.subTest(orders=ordered):
                self.view["orders"] = ordered
                page = Parser(node(self.view, """
                    if (!view.orders) delete view.orders;
                    return p.draw(view, {colour:true, open:["r1"]}, words);
                """)).root
                self.assertIn(self.one.format(N=2), page.text)
                row = self.trs(page)[0]
                self.assertEqual(row.find("td")[0].text, self.line.format(day="Dec 28"))
                self.assertFalse(row.find("button") + row.find("b") + row.find("sup"))
                self.assertFalse(page.find("tr", "data-details"))
        self.assertEqual(faults(self.view), [])

    def test_a_view_without_any_row(self):
        """All rows of the view are out: one sentence in place of the tables, and the other views stay."""
        self.view["withheld_of"]["newest"] = 1
        self.view["withheld_parts"] = [dict(of="totals", view="newest")]
        page = self.draw()
        self.assertEqual([(p.attrs["data-left-out"], p.text) for p in page.find("p", "data-left-out")],
                         [("view", f"This view is not shown: an automatic check on {self.made} did not pass for its rows.")])
        self.assertEqual(self.trs(page), [])
        self.assertTrue(page.find("select"))
        self.assertTrue(self.trs(self.draw(view="fastest")))

    def test_parts_that_belong_to_no_row(self):
        self.view["withheld_parts"] = [dict(of="list", view="newest"), dict(of="list", view="fastest"),
                                       dict(of="totals", view="fastest")]
        said = lambda view: [p.text for p in self.draw(view=view).find("p", "data-left-out")]
        part = lambda of: f"An automatic check of {of} did not pass on {self.made}."
        self.assertEqual(said("newest"), [self.one.format(N=2), part("a list on this page")])
        # No row of this view is out, which the two that speak of the rows' sums and lists say.
        stands = " The rows are not affected."
        self.assertEqual(said("fastest"), [part("a list on this page") + stands, part("the totals") + stands])
        self.assertEqual(said("day"), [self.one.format(N=3)])
        self.assertEqual(faults(self.view), [])

    def test_wrong_parts(self):
        good = dict(of="list", view="day")
        for parts, said in (([dict(of="rows", view="day")], "withheld_parts[0].of: expected totals or list"),
                            ([dict(of="layout", view="day")], "withheld_parts[0].of:"),
                            ([dict(of="page", view="day")], "withheld_parts[0].of:"),
                            ([dict(of="list")], "withheld_parts[0].view: expected"), ([dict(of="list", view="x")], "withheld_parts[0].view: x is not listed in views"),
                            ([good, good], "withheld_parts[1]: list is already named for view day"),
                            ([[[]]][0], "withheld_parts[0]: expected an object")):
            with self.subTest(parts=parts):
                self.view["withheld_parts"] = parts
                self.assertTrue(faults(self.view)[0].startswith(said), faults(self.view))


class PlainTests(unittest.TestCase):
    """A table without its orders: numbers, their conditions, and one colour that a reader asks for."""

    # What only a comparison needs, by where it stands in the file.
    ORDERING = dict(view=("compared", "changes", "unsettled", "unordered", "widths"), row=("gap", "refused", "open", "undecided"),
                    cell=("best", "best_in", "beside_in"))

    def setUp(self):
        self.view = fixture()
        self.view["orders"] = False
        for measure in self.view["measures"]:
            if measure["id"] == "speed":
                measure["id"] = "decode_tps"
        for number in self.view["numbers"].values():
            number["values"]["decode_tps"] = number["values"].pop("speed")
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                cell.pop("best", None)
                for picks in cell["show"].values():
                    if "speed" in picks:
                        picks["decode_tps"] = picks.pop("speed")

    def draw(self, **state):
        return Parser(node(self.view, "return p.draw(view, state, words);", **state)).root

    def green(self, root):
        found = [(td.attrs["data-row"], td.attrs["data-runtime"], td.attrs["data-measure"]) for td in root.find("td", "data-row")
                 for span in td.find("span") if "best" in span.attrs.get("class", "").split()]
        return sorted(found)

    def speeds(self, **by_runtime):
        """The first view's Decode numbers of line z."""
        for rt, value in by_runtime.items():
            cell = next(row for row in self.view["rows"] if row["id"] == "z")["cells"][rt]
            self.view["numbers"][str(cell["show"]["now"]["decode_tps"])]["values"]["decode_tps"] = dict(v=value)

    def record(self, rt):
        cell = next(row for row in self.view["rows"] if row["id"] == "z")["cells"][rt]
        return self.view["numbers"][str(cell["show"]["now"]["decode_tps"])]

    def test_no_order_is_drawn_whatever_the_file_holds(self):
        """The same page as from a file without them: also in an opened line, in every view and with every list open."""
        whole = overview()
        whole["orders"] = False
        whole["unordered"] = [dict(runtime="z", numbers=1, of=3)]
        bare = deepcopy(whole)
        held = 0
        for name, items in (("view", [bare]), ("row", bare["rows"]), ("cell", [cell for row in bare["rows"] for cell in row["cells"].values()])):
            for entry in items:
                for key in self.ORDERING[name]:
                    held += entry.pop(key, None) is not None
        self.assertGreater(held, 4)
        code = "return state.all.map(s => p.draw(view, s, words));"
        states = [dict(view=v["id"], open=[row["id"] for row in whole["rows"]], others=True, changes="all", left=True) for v in whole["views"]]
        drawn = node(whole, code, all=states)
        self.assertEqual(drawn, node(bare, code, all=states))
        for text in drawn:
            root = Parser(text).root
            self.assertEqual(self.green(root), [])
            for tag, attr in (("td", "data-gap"), ("button", "data-change"), ("p", "data-unordered"), ("table", "data-compared"), ("small", "data-width")):
                self.assertEqual(root.find(tag, attr), [])
            for word in ("unresolved", "undecided", "changes", "newReleases", "behind", "versus", "unlisted", "green"):
                self.assertNotIn(WORDS[word], root.text)

    def test_the_colour_is_asked_for(self):
        """300 beside 138: nothing without the switch, the fastest with it, and nothing again."""
        self.assertEqual(self.green(self.draw()), [])
        button, = self.draw().find("button", "aria-pressed")[:1]
        self.assertEqual((button.attrs["data-set"], button.attrs["aria-pressed"], button.text), ("colour:1", "false", WORDS["colour"]))
        self.assertNotIn(WORDS["aboutColour"], self.draw().text)
        root = self.draw(colour=1)
        self.assertEqual(self.green(root), [("z", "a", "decode_tps")])
        button, = root.find("button", "aria-pressed")[:1]
        self.assertEqual((button.attrs["aria-pressed"], button.text), ("true", WORDS["noColour"]))
        self.assertIn(WORDS["aboutColour"], root.text)
        self.assertEqual(self.green(self.draw(colour=False)), [])

    def test_five_percent_of_the_fastest_and_no_more(self):
        self.speeds(a=52.0, z=49.399)
        self.assertEqual(self.green(self.draw(colour=1)), [("z", "a", "decode_tps")])
        for other, both in ((95.0, True), (94.99, False), (96, True), (100, True)):
            with self.subTest(other=other):
                self.speeds(a=100.0, z=other)
                self.assertEqual(self.green(self.draw(colour=1)), [("z", rt, "decode_tps") for rt in ("a", "z")[:1 + both]])
        self.speeds(a=1.0, z=0.95)          # the edge itself, which no binary number hits
        self.assertEqual(len(self.green(self.draw(colour=1))), 2)
        self.speeds(a=0.3, z=0.28499)
        self.assertEqual(len(self.green(self.draw(colour=1))), 1)
        self.speeds(a=100.0, z=94.999999999)
        self.assertEqual(len(self.green(self.draw(colour=1))), 1)

    def test_no_runtime_stands_out(self):
        """No head of a column looks different from the others, and none says what is best; a table with its orders has both."""
        for orders in (False, True):
            with self.subTest(orders=orders):
                self.view["orders"] = orders
                root = self.draw(measure="decode_tps")
                heads = root.find("button", "data-sort")
                self.assertEqual(any("home" in span.attrs.get("class", "").split() for b in heads for span in b.find("span")), orders)
                self.assertEqual({b.attrs["title"].split(" · ")[-1] for b in heads}, {WORDS["sort" if orders else "sortHere"]})

    def test_a_table_with_orders_keeps_its_stars(self):
        """An `uncoloured` changes nothing where the table says itself what is green."""
        self.view["orders"] = True
        before = self.draw().text
        self.record("a")["uncoloured"] = ["passes"]
        self.assertEqual(self.draw().text, before)

    def test_a_number_alone_has_no_colour(self):
        lines = {row for row, _, _ in self.green(self.draw(colour=1, others=True))}
        self.assertEqual(lines, {"z"})
        del next(row for row in self.view["rows"] if row["id"] == "z")["cells"]["z"]
        self.assertEqual(self.green(self.draw(colour=1)), [])

    def test_the_four_reasons(self):
        for reason in ("answers", "unchecked", "passes", "estimate"):
            with self.subTest(reason=reason):
                self.setUp()
                self.speeds(a=100.0, z=97.0)
                self.record("z")["uncoloured"] = [reason]
                self.assertEqual(self.green(self.draw(colour=1)), [] if reason == "unchecked" else [("z", "a", "decode_tps")])
                self.record("z").pop("uncoloured")
                self.record("a")["uncoloured"] = [reason]          # the fastest one: the line has no colour, and the slower one is not the best
                self.assertEqual(self.green(self.draw(colour=1)), [])
                self.speeds(a=97.0, z=97.0)          # as fast as the fastest
                self.assertEqual(self.green(self.draw(colour=1)), [])
        self.record("a")["uncoloured"] = []
        self.assertEqual(len(self.green(self.draw(colour=1))), 2)

    def test_no_green_where_only_some_speeds_followed_a_pause(self):
        self.speeds(a=100.0, z=97.0)
        for a, z, lit in ((True, False, 0), (False, True, 0), (True, True, 2), (False, False, 2)):
            with self.subTest(a=a, z=z):
                self.record("a")["paused"], self.record("z")["paused"] = a, z
                self.assertEqual(len(self.green(self.draw(colour=1))), lit)

    def test_a_row_waits_for_the_answers_of_its_fastest_files(self):
        """An unchecked speed within 5% of the fastest keeps the whole row plain, even with a broken reply. Other reasons do so only for a leader."""
        for other, reasons, lit in ((95.0, ["unchecked"], ""), (95.0, ["unchecked", "passes"], ""), (95.0, ["answers", "unchecked"], ""), (94.99, ["unchecked"], "a"),
                                    (95.0, ["answers"], "a"), (95.0, ["passes"], "a"), (95.0, None, "az")):
            with self.subTest(other=other, reasons=reasons):
                self.speeds(a=100.0, z=other)
                self.record("z")["uncoloured"] = reasons or []
                self.assertEqual(self.green(self.draw(colour=1)), [("z", rt, "decode_tps") for rt in lit])
        self.speeds(a=57.0, z=56.2)
        self.record("z")["uncoloured"] = ["answers"]
        self.assertEqual(self.green(self.draw(colour=1)), [("z", "a", "decode_tps")])

    def test_a_runtime_that_was_not_measured_that_day(self):
        """Its number in the newest view can take a green away in the view of one day, and nothing else. It needs no column, only to be one of the runtimes."""
        self.view["views"][0]["pick"] = self.view["views"][2]["pick"] = "newest"
        line = next(row for row in self.view["rows"] if row["id"] == "z")
        other = next(row for row in self.view["rows"] if row["id"] == "extra")["cells"]["off"]["show"]["now"]["decode_tps"]
        self.view["numbers"]["70"] = deepcopy(self.view["numbers"][str(other)])
        line["cells"]["off"] = dict(all=[70], show=dict(now=dict(decode_tps=70, time=70)), why=dict(aligned="Not measured that day"))
        for rt in ("a", "z"):
            shows = line["cells"][rt]["show"]
            shows["aligned"] = dict(shows["now"])
        absent = self.view["numbers"]["70"]
        def lit(mode="aligned", **state):
            return "".join(rt for _, rt, _ in self.green(self.draw(colour=1, view=mode, **state)))
        for speeds, reasons, newest, its, green in (
                ((100.0, 97.0), (), 90.0, (), "az"), ((100.0, 97.0), (), 101.0, (), "az"), ((100.0, 97.0), (), 103.0, (), "a"), ((100.0, 97.0), (), 106.0, (), ""),
                ((95.0, 20.0), (), 100.0, (), "a"), ((94.99, 20.0), (), 100.0, (), ""),          # exactly at the edge, and behind it
                ((100.0, 97.0), (), 101.0, ("unchecked",), ""), ((100.0, 97.0), (), 100.0, ("passes",), ""), ((100.0, 97.0), (), 99.0, ("unchecked", "answers"), "az"),
                ((100.0, 99.0), ("passes",), 101.0, (), ""),          # no green of the day, and none by the other one
                ((100.0, 97.0), ("unchecked",), 106.0, (), "")):
            with self.subTest(speeds=speeds, reasons=reasons, newest=newest, its=its):
                self.speeds(a=speeds[0], z=speeds[1])
                self.record("a")["uncoloured"], absent["uncoloured"] = list(reasons), list(its)
                absent["values"]["decode_tps"] = dict(v=newest)
                self.assertEqual(lit(), green)
        self.speeds(a=100.0, z=97.0)
        self.record("a")["uncoloured"], absent["uncoloured"] = [], []
        absent["values"]["decode_tps"] = dict(v=200.0)
        self.assertEqual((lit(), lit("now")), ("", "off"))          # the other view shows it, and there it is the fastest itself
        self.view["views"].reverse()
        self.assertEqual(lit(), "")          # a view of one day is never the newest one, also where it stands first
        self.view["runtimes"] = [rt for rt in self.view["runtimes"] if rt["id"] != "off"]
        self.assertEqual(lit(), "az")          # not among the runtimes, no part
        del line["cells"]["z"]["show"]["aligned"]["decode_tps"]
        absent["values"]["decode_tps"] = dict(v=20.0)
        self.assertEqual(lit(), "")          # one number of that day

    def test_the_line_below_says_who_took_a_green_away(self):
        """Also where that runtime has no column. One line for the table, in the order of its lines."""
        self.view["views"][0]["pick"] = "newest"
        lines = {row["id"]: row for row in self.view["rows"]}
        for line in lines["z"], lines["y"]:
            line["cells"] = {rt: dict(all=[n], show={key: dict(decode_tps=n) for key in ("now", "aligned")}) for rt, n in (("a", 10), ("z", 0))}
            line["cells"]["off"] = dict(all=[50], show=dict(now=dict(decode_tps=50)), why=dict(aligned="Not measured that day"))
        self.speeds(a=100.0, z=97.0)
        absent = self.view["numbers"]["50"]
        def told(mode="aligned", **state):
            return [p.text for p in self.draw(**dict(dict(colour=1, view=mode), **state)).find("p", "data-less")]
        say = WORDS["lessGreen"].format(view="Recent") + ": "
        one, two = "Qwen3-4B Warm: Away, ", "Alpha Warm: Away, "
        plain = f" ({WORDS['plainToo']})"          # only where the line would have a green without the reason
        for newest, its, text in ((101.0, [], None), (103.0, [], "103 per second"), (200.0, ["passes"], "200 per second"), (105.0, ["passes"], "105 per second" + plain),
                                  (100.0, ["unchecked"], "100 per second" + plain), (106.0, ["unchecked"], "106 per second"), (99.0, ["unchecked"], None)):
            with self.subTest(newest=newest, its=its):
                absent["values"]["decode_tps"], absent["uncoloured"] = dict(v=newest), its
                self.assertEqual(told(), [say + one + text + "; " + two + text] if text else [])
        absent["values"]["decode_tps"] = dict(v=200.0, how="estimate", low=190.0, high=210.0)
        self.assertEqual(told(), [say + one + "200 per second (estimate); " + two + "200 per second (estimate)"])
        for state in (dict(colour=0), dict(mode="now"), dict(mode="peak"), dict(measure="time")):
            self.assertEqual(told(**state), [], state)
        self.view["views"][0]["label"] = "$& first"          # a label stands as it is
        self.assertTrue(told()[0].startswith(WORDS["lessGreen"].format(view="$& first") + ": "))
        self.record("a")["uncoloured"] = ["passes"]          # no green of the day that another runtime could take
        self.assertEqual(told(), [])

    def test_a_faster_set_of_runs_takes_the_green_of_the_others(self):
        """A word beside a number can name a faster set of the same runtime. Its speed takes the green of the others where they are not within 5% of it."""
        line = next(row for row in self.view["rows"] if row["id"] == "z")
        ids = {rt: line["cells"][rt]["show"]["now"]["decode_tps"] for rt in ("a", "z")}
        for n, rt in ((81, "a"), (82, "z")):
            self.view["numbers"][str(n)] = deepcopy(self.view["numbers"][str(ids[rt])])
            line["cells"][rt]["all"].append(n)
            line["cells"][rt]["show"]["aligned"] = dict(line["cells"][rt]["show"]["now"])
        def drawn(a=None, z=None, mode="now"):
            for n, rt, speed in ((81, "a", a), (82, "z", z)):
                word = dict(text="quicker before", measure="decode_tps", head=True, letter=True, number=n)
                line["cells"][rt]["beside"] = {v: [word] for v in ("now", "aligned")} if speed else {}
                self.view["numbers"][str(n)]["values"]["decode_tps"] = dict(v=speed or 1.0)
            page = self.draw(colour=1, view=mode)
            return "".join(rt for _, rt, _ in self.green(page)), [p.text for p in page.find("p", "data-less")]
        say = WORDS["lessGreenFaster"] + ": Qwen3-4B Warm: "
        self.speeds(a=100.0, z=90.0)
        for faster, green, text in ((95.0, "a", None), (105.26, "a", None), (105.27, "", "Zulu, 105 per second"), (200.0, "", "Zulu, 200 per second")):
            with self.subTest(faster=faster):
                self.assertEqual(drawn(z=faster), (green, [say + text] if text else []))
        self.assertEqual(drawn(a=200.0), ("a", []))          # its own faster set takes nothing from it
        self.speeds(a=100.0, z=97.0)
        self.assertEqual(drawn(), ("az", []))
        self.assertEqual(drawn(z=200.0), ("z", [say + "Zulu, 200 per second"]))
        self.assertEqual(drawn(a=150.0, z=200.0), ("", [say + "Zulu, 200 per second"]))          # the fastest one is named
        self.assertEqual(drawn(z=200.0, mode="aligned"), ("az", []))          # a view of one day compares that day alone

    def test_a_dash_names_the_newest_number(self):
        line = next(row for row in self.view["rows"] if row["id"] == "z")
        line["cells"]["off"] = dict(all=[50], show=dict(now=dict(decode_tps=50, time=50)), why=dict(aligned="Not measured that day"))
        for rt in ("a", "z"):
            line["cells"][rt]["show"]["aligned"] = dict(line["cells"][rt]["show"]["now"])
        beside = next(row for row in self.view["rows"] if row["id"] == "y")
        beside["cells"]["off"] = dict(all=[50], show=dict(aligned=dict(decode_tps=50, time=50)))          # so that its column stands
        def titles(**state):
            return {td.attrs["data-measure"]: td.attrs["title"] for td in self.draw(**state).find("td", "data-why")
                    if (td.attrs["data-row"], td.attrs["data-runtime"]) == ("z", "off")}
        plain = titles(view="aligned")
        self.assertEqual(set(plain.values()), {"Not measured that day"})          # no view says that its numbers are the newest
        self.view["views"][0]["pick"] = self.view["views"][2]["pick"] = "newest"
        for colour in (0, 1):
            for measure, value in (("decode_tps", "1.00 per second"), ("time", "5 s (estimate)")):
                with self.subTest(colour=colour, measure=measure):
                    self.assertEqual(titles(view="aligned", measure=measure, colour=colour)[measure], f"Not measured that day. Recent: {value}.")
        del self.view["numbers"]["50"]["values"]["time"]["how"]
        self.assertEqual(titles(view="aligned", measure="time")["time"], "Not measured that day. Recent: 5 s.")
        line["cells"]["off"]["why"]["aligned"] = "It stopped."
        self.assertEqual(titles(view="aligned", measure="time")["time"], "It stopped. Recent: 5 s.")
        self.assertEqual(titles(view="now"), {})
        self.assertNotIn("Recent: ", " ".join(titles(view="peak").values()))

    def test_unchecked_stars(self):
        """The slower speed is always unchecked. Only the faster one can be green."""
        from next.tests.test_choose import LISTS, choose, estimate, read_lists, run, sample

        lists = read_lists.read(LISTS)
        lists["machines"]["tulip"]["complete"] = {"*": dict(launches=1, passes=2)}
        lists["asides"] = {"it repeats": dict(id="it repeats", label="it repeats", spoiled=True)}
        two = [sample(100)] * 2
        cases = [
            (run("unchecked", mark="twig", passes=two), ["unchecked"]),
            (run("short", mark="twig", passes=two[:1]), ["unchecked", "passes"]),
            (run("estimate", mark="twig", passes=[sample(estimate(100, 99, 101))] * 2), ["unchecked", "estimate"]),
            (run("both", mark="twig", passes=[sample(estimate(100, 99, 101))]), ["unchecked", "passes", "estimate"]),
            (run("broken", mark="twig", passes=two, asides=["it repeats"]), ["answers", "unchecked"]),
            (run("failed", mark="bark", passes=two), ["answers"]),
            (run("right", passes=two), None),
        ]
        for fast, reasons in cases:
            slow = run("slow", "ash", mark="twig", passes=[sample(94)] * 2)          # too slow to hold the row back
            view, _, where = choose([fast, slow], lists, dict(orders=False), dict(at="2026-03-01T00:00:00Z"))
            view["orders"] = False
            row, = view["rows"]
            for cell in row["cells"].values():
                cell.pop("beside", None)  # Only the reasons for no colour can give these numbers a star.
            off, on, again = node(view, MachineTests.screen + """
                click({open:view.rows[0].id});
                const off=main.html;
                click({set:"colour:1"});
                const on=main.html;
                click({set:"colour:1"});
                return [off, on, main.html];
            """)
            self.assertEqual(off, again)
            for colour, html in ((False, off), (True, on)):
                with self.subTest(case=fast["id"], colour=colour):
                    page = Parser(html).root
                    details, = page.find("tr", "data-details")
                    self.assertEqual(details.attrs["data-details"], row["id"])
                    unchecked = {tr.attrs["data-number"] for tr in details.find("tr", "data-more-of") if "answers not checked" in tr.text}
                    self.assertEqual(unchecked, {str(where[x["id"]][0]) for x in (fast, slow) if x["file"]["mark"] == "twig"})
                    self.assertEqual(self.green(page), [(row["id"], "reed", "decode_tps")] if colour and not reasons else [])
                    stars = {rt for (_, rt), td in page.places().items() if td.find("button", "data-star")}
                    expected = {"ash"} if colour else set()
                    if reasons and (colour or reasons != ["unchecked"]):
                        expected.add("reed")
                    self.assertEqual(stars, expected)
                    self.assertEqual([p.text for p in page.find("p", "data-stars")], ["* " + WORDS["star"]] if expected else [])
            with self.subTest(case=fast["id"]):
                self.assertEqual(view["numbers"][str(where[fast["id"]][0])].get("uncoloured"), reasons)
                self.assertEqual(view["numbers"][str(where["slow"][0])]["uncoloured"], ["unchecked"])

    def test_unchecked_keeps_other_marks(self):
        cells = self.view["rows"][2]["cells"]
        for rt in ("a", "z"):
            self.record(rt)["uncoloured"] = ["unchecked"]
        cells["a"]["beside"]["now"] = [dict(text="Trial", letter=True)]
        cells["z"]["beside"]["now"] = ["Another day"]
        for colour in (False, True):
            page = self.draw(colour=colour, measure="decode_tps")
            letter = page.places()["z", "a"]
            self.assertTrue(letter.find("sup"))
            self.assertFalse(letter.find("button", "data-star"))
            self.assertTrue(page.places()["z", "z"].find("button", "data-star"))

    def test_ground_in_details_only(self):
        text = "another public file may decode faster and was not timed in this task: a Q4_0 file"
        ground = "on the desktop (rev 2), with 1,024 tokens in and 256 out, it beat <default> in speed & memory use"
        note = dict(text=text, head=True, letter=True, measure="decode_tps", ground=ground)
        self.view["rows"][2]["cells"]["z"]["beside"]["now"] = [note]
        page = self.draw(open=["z"])
        cell = page.places()["z", "z"]
        self.assertEqual([s.text for s in cell.find("sup")], ["a"])
        self.assertEqual(cell.attrs["title"], "rev-0 · Dec 27 · " + text)
        line, = page.find("p", "data-mark")
        self.assertEqual((line.text, line.attrs["title"]), ("a " + text, text))
        details, = page.find("tr", "data-details")
        self.assertEqual([li.text for li in details.find("li", "data-about")], [f"Zulu · {text} ({ground})"])
        self.assertEqual(page.text.count(ground), 1)          # whole at once, however long
        self.assertFalse(details.find("li", "data-about")[0].find("summary"))

    def test_a_ground_leaves_the_star(self):
        """A word with a ground says nothing of why a number has no colour; one about bits, or unchecked answers alone, as before."""
        file = dict(text="another file was not timed", head=True, letter=True, measure="decode_tps", ground="faster on a desktop")
        bits = dict(text="37% 4 bit", letter=True)
        for reasons, words, colour, star in (
                (["passes"], [file], False, True), (["passes"], [file], True, True), (["passes", "unchecked"], [file], True, True),
                (["unchecked"], [file], True, False), (["unchecked"], [file], False, False), (["passes"], [bits], True, False),
                (["passes"], [bits, file], True, False), ([], [file], True, False)):
            with self.subTest(reasons=reasons, words=len(words), colour=colour):
                self.record("z")["uncoloured"] = reasons
                self.view["rows"][2]["cells"]["z"]["beside"]["now"] = words
                cell = self.draw(colour=colour, measure="decode_tps").places()["z", "z"]
                self.assertTrue(cell.find("sup"))
                self.assertEqual(bool(cell.find("button", "data-star")), star)

    def test_one_letter_for_two_grounds(self):
        text = "another file was not timed"
        grounds = {"z": "faster on a desktop", "y": "faster on a phone"}
        for row in self.view["rows"][2:4]:
            note = dict(text=text, head=True, letter=True, measure="decode_tps", ground=grounds[row["id"]])
            row["cells"]["z"]["beside"]["now"] = [note]
        page = self.draw(open=list(grounds))
        self.assertEqual([p.text for p in page.find("p", "data-mark")], ["a " + text])
        for row in grounds:
            self.assertEqual([s.text for s in page.places()[row, "z"].find("sup")], ["a"])
        about = {li.attrs["data-about"]: li.text for li in page.find("li", "data-about")}
        for row, ground in grounds.items():
            self.assertEqual(about[row + " z"], f"Zulu · {text} ({ground})")

    def test_bytes_without_ground(self):
        note = dict(text="earlier build", head=True)
        self.view["rows"][2]["cells"]["z"]["beside"]["now"] = [note, "warm start"]
        code = "return p.draw(view, state, words);"
        before = node(self.view, code, open=["z"])
        line = '<li data-about="z z"><strong>Zulu</strong> · earlier build · warm start</li>'
        self.assertEqual(before.count(line), 1)
        note["ground"] = "newer build failed"
        after = node(self.view, code, open=["z"])
        expected = line.replace("earlier build", "earlier build (newer build failed)")
        self.assertEqual(after, before.replace(line, expected))

    def test_no_other_measure_has_the_colour(self):
        self.view.update(contract=3, together=[item("both", "Both", measures=["decode_tps", "time"])])
        root = self.draw(colour=1, measure="both")
        self.assertEqual({measure for _, _, measure in self.green(root)}, {"decode_tps"})
        root = self.draw(colour=1, measure="time")
        self.assertEqual(self.green(root), [])
        self.assertFalse(root.find("p", "class") and any(p.attrs["class"] == "colour" for p in root.find("p", "class")))

    def test_the_switch_stands_in_the_address(self):
        code = "return [p.address(view, state), p.address(view, {}), p.readAddress(view, '#colour=1').colour, p.readAddress(view, '').colour, p.readAddress(view, '#colour=0').colour];"
        self.assertEqual(node(self.view, code, colour=True), ["#colour=1", "", True, False, False])
        self.view["orders"] = True
        self.assertEqual(node(self.view, code, colour=True), ["", "", False, False, False])

    def test_several_as_fast_as_the_fastest(self):
        """Three numbers: two equal ones at the top are both green, and none is where one of them has a mark."""
        third = deepcopy(next(row for row in self.view["rows"] if row["id"] == "extra")["cells"]["off"])
        next(row for row in self.view["rows"] if row["id"] == "z")["cells"]["off"] = third
        self.speeds(a=100.0, z=100.0, off=99.0)
        self.assertEqual({rt for _, rt, _ in self.green(self.draw(colour=1, machine="box"))}, {"a", "z", "off"})
        self.record("off")["uncoloured"] = ["passes"]
        self.assertEqual({rt for _, rt, _ in self.green(self.draw(colour=1, machine="box"))}, {"a", "z"})
        self.speeds(off=100.0)
        self.assertEqual(self.green(self.draw(colour=1, machine="box")), [])

    def test_a_number_without_colour_keeps_its_star(self):
        """More than half of the numbers say the same: it stands below the table once, and still beside each number that the colour passes over."""
        rows = []
        for i in range(8):
            row = deepcopy(next(row for row in self.view["rows"] if row["id"] == "z"))
            row.update(id=f"z{i}", model=f"m{i}")
            rows.append(row)
        self.view["models"] = [item(f"m{i}", f"Model {i}") for i in range(8)]
        self.view["rows"] = rows
        self.view["contract"] = 3
        for row in rows:
            for cell in row["cells"].values():
                cell["beside"] = {"now": ["1 of 3 passes"]}
        number = rows[0]["cells"]["a"]["show"]["now"]["decode_tps"]
        starred = lambda root: {(row, rt) for (row, rt), td in root.places().items() if td.find("button", "data-star")}  # noqa: E731
        for state in ({}, dict(colour=1)):
            root = self.draw(measure="decode_tps", **state)
            self.assertIn("1 of 3 passes (16 of 16 numbers)", root.text)
            self.assertEqual(starred(root), set())
        self.view["numbers"][str(number)]["uncoloured"] = ["passes"]          # one number that all eight lines show
        for state in ({}, dict(colour=1)):
            root = self.draw(measure="decode_tps", **state)
            self.assertIn("1 of 3 passes (16 of 16 numbers)", root.text)
            self.assertEqual(starred(root), {(f"z{i}", "a") for i in range(8)})
            self.assertIn(WORDS["star"], root.text)
            self.assertEqual(starred(self.draw(measure="time", **state)), set())

    def test_the_colour_counts_the_runtimes_shown(self):
        """The fastest of three; with two of them chosen, by hand or by a link, the faster one of these."""
        self.view = extended()
        self.view["orders"] = False
        text = json.dumps(self.view).replace('"speed"', '"decode_tps"')
        self.view = json.loads(text)
        self.view["conditions"][-1]["listed"] = True
        cells = next(row for row in self.view["rows"] if row["id"] == "z")["cells"]
        for rt, value in dict(a=60.0, z=52.0, off=80.0).items():
            self.view["numbers"][str(cells[rt]["show"]["now"]["decode_tps"])]["values"]["decode_tps"] = dict(v=value)
        of_line = lambda root: {rt for row, rt, _ in self.green(root) if row == "z"}  # noqa: E731
        self.assertEqual(of_line(self.draw(colour=1, measure="decode_tps")), {"off"})
        self.assertEqual(of_line(self.draw(colour=1, measure="decode_tps", compare="az")), {"a"})
        linked = node(self.view, "return p.draw(view, p.readAddress(view, '#colour=1&compare=az'), words);")
        self.assertEqual(of_line(Parser(linked).root), {"a"})

    def test_the_values_move_no_line_and_no_column(self):
        """Lines and columns stand in the order of the lists: other values, and the colour, leave them where they are."""
        shape = lambda root: (root.lines(), list(root.values()), [th.text for th in root.find("th")])  # noqa: E731
        first = shape(self.draw())
        self.assertEqual(shape(self.draw(colour=1)), first)
        for number in self.view["numbers"].values():
            number["values"] = {key: dict(v=1000 - value["v"]) for key, value in number["values"].items()}
        self.assertEqual(shape(self.draw()), first)
        self.assertEqual(shape(self.draw(colour=1)), first)

    def test_what_no_list_names_is_shown_and_counted(self):
        """It is not called uncompared where nothing is compared, and the colour counts it like any other."""
        self.view = json.loads(json.dumps(extended()).replace('"speed"', '"decode_tps"'))
        self.view["orders"] = False
        next(rt for rt in self.view["runtimes"] if rt["id"] == "a")["listed"] = False
        root = self.draw(colour=1, others=True, measure="decode_tps")
        self.assertIn(("z", "a", "decode_tps"), self.green(root))
        self.assertIn(WORDS["unusual"], next(tr for tr in root.find("tr", "data-line") if tr.attrs["data-line"] == "v").find("th")[0].text)
        self.assertIn(WORDS["unusual"], next(b for b in root.find("button", "data-sort") if b.attrs["data-sort"] == "a").attrs["title"])

    def test_two_runtimes_can_be_chosen(self):
        self.view = extended()
        self.view["orders"] = False
        root = self.draw(compare="az")
        self.assertEqual({rt for _, rt, _ in root.values()}, {"a", "z"})
        label, = [node for node in root.find("label") if node.find("select") and node.find("select")[0].attrs["name"] == "compare"]
        self.assertEqual(label.children[0], WORDS["runtimeChoice"])
        self.assertFalse(root.find("td", "data-gap"))


class PageTests(unittest.TestCase):
    def setUp(self):
        self.view = fixture()

    def draw(self, **state):
        return Parser(node(self.view, "return p.draw(view, state, words);", **state)).root

    def test_prompt_clock_in_the_menu_table_and_details(self):
        from next import read_lists
        from next.choose import choose
        from next.read.new import launches
        from next.tests.test_choose import run, sample

        book = read_lists.read(HERE.parent / "lists")
        code, fixed = "short-chat-code-gen256", "native-benchmark-20x128"
        records = [run(kind + task, "executorch", machine=kind, kind=kind, task=task, reply_wait=.2,
                       passes=[dict(sample(10, 3000, prefill_tps=100, ttft_ms=300), outside=dict(first_text_ms=350))])
                    for kind in ("Mac", "iPhone", "Linux") for task in (code, fixed)]
        fresh = launches([(x["id"], x["source"][0], x) for x in records], book)
        self.view, _, _ = choose(fresh, book, made=dict(at="2027-01-01T00:00:00Z"))
        for row in self.view["rows"]:
            text = row["machine"] != "Linux" and row["task"] == code
            name = "First text" if text else "First token"
            end = "first visible text" if text else "token"
            page = self.draw(machine=row["machine"], task=row["task"], measure="ttft_ms", open=[row["id"]])
            self.assertIn(name, page.find("th", "data-group")[0].text)
            self.assertIn(name + " (ms)", page.find("table")[1].text)
            for option in page.find("option"):
                if option.attrs["value"] in ("ttft_ms", "prefill_tps"):
                    self.assertIn(end, option.attrs["title"])
            if text:
                self.assertNotIn("First token", page.text)
                # The note under the page tells of both clocks. The table and its menu name only the one that was used.
                for said in (*(t.text for t in page.find("table")), *(o.attrs.get("title", "") for o in page.find("option")), *(h.attrs.get("title", "") for h in page.find("th"))):
                    self.assertNotIn("until the first output token", said)
                self.assertIn("first visible text", page.find("footer")[0].text)
        together = self.draw(machine="*", task=code, measure="prefill_tps")
        for table in together.find("table", "data-part"):
            end = "token" if table.attrs["data-part"].startswith("Linux ") else "first visible text"
            self.assertIn(end, table.find("th", "data-group")[0].attrs["title"])

    def test_old_prompt_time_beside_first_text(self):
        from next import read_lists
        from next.choose import choose
        from next.read.new import launches
        from next.tests.test_choose import run, sample

        book = read_lists.read(HERE.parent / "lists")
        p = sample(10, 3000, ttft_ms=54)
        old = run("old", "mlx", kind="Mac", machine="Mac", task="short-chat", reply_wait=.2, context=None, passes=[p])
        fresh = dict(old, runtime="llama.cpp", passes=[dict(p, outside=dict(first_text_ms=125))])
        new, = launches([("new", "new.json", fresh)], book)
        self.view, _, _ = choose([old, new], book, dict(orders=False), made=dict(at="2027-01-01T00:00:00Z"))
        row, = self.view["rows"]
        page = self.draw(measure="ttft_ms", open=[row["id"]])
        self.assertIn("First text or token", page.find("th", "data-group")[0].text)
        lines = page.find("tr", "data-more-of")
        self.assertEqual(len(lines), 2)
        for line in lines:
            n = self.view["numbers"][line.attrs["data-number"]]
            name = "First token" if n["runtime"] == "mlx" else "First text"
            self.assertIn(name, line.find("td")[3].text)
            self.assertIn(name, page.values()[row["id"], n["runtime"], "ttft_ms"].attrs["title"])

    def assert_value(self, td, best):
        box, = td.elements
        self.assertEqual(box.tag, "div")
        self.assertIn([e.tag for e in box.elements], (["span", "span"], ["span", "span", "small"]))
        number, marks = box.elements[:2]
        self.assertEqual(number.attrs["class"], "n best" if best else "n")
        value, = number.elements
        self.assertEqual((value.tag, value.attrs["class"]), ("b", "v"))
        self.assertEqual(td.find("b"), [value])
        self.assertEqual(number.text, value.text)
        self.assertEqual(marks.attrs["class"], "m")
        self.assertFalse(td.find("sup"))
        return value.text

    def test_exact_numbers_and_best_in_all_views(self):
        for mode in self.view["views"]:
            for measure in self.view["measures"]:
                key, mid = mode["id"], measure["id"]
                with self.subTest(view=key, measure=mid):
                    result = self.draw(view=key, measure=mid)
                    places = result.places()
                    self.assertEqual(len(result.find("td", "data-row")), 8)
                    self.assertEqual(len(places), 8)
                    for row in self.view["rows"][:4]:
                        for rt in ("z", "a"):
                            cell = row["cells"].get(rt, {})
                            expected = cell.get("show", {}).get(key, {}).get(mid)
                            td = places[row["id"], rt]
                            if expected is None:
                                self.assertIn("data-why", td.attrs)
                                self.assertNotIn("data-number", td.attrs)
                                self.assertFalse(td.find("b"))
                            else:
                                self.assertEqual(td.attrs["data-number"], str(expected))
                                best = mid in cell.get("best", {}).get(key, [])
                                value = self.assert_value(td, best)
                                raw = self.view["numbers"][str(expected)]["values"][mid]["v"]
                                self.assertEqual(value, f"{raw}.0" if mid == "speed" and raw < 100 else str(raw))
                    self.assertFalse(result.find("tr", "data-more-of"))

    def test_a_cell_without_a_number_may_have_no_list(self):
        """What says nothing is left out, and missing and null are read alike: the page is the same."""
        rows = json.loads((HERE / "samples/20-overview.json").read_text(encoding="utf-8"))
        for source in (self.view, rows):
            bare, null = deepcopy(source), deepcopy(source)
            some = 0
            for view, value in ((bare, False), (null, True)):
                for row in view["rows"]:
                    for cell in row["cells"].values():
                        if not cell["all"]:
                            some += 1
                            cell.pop("all")
                            if value:
                                cell["all"] = None
            code = "return [{}, {others: true, open: state.open}].map(s => p.draw(view, s, words));"
            opened = [r["id"] for r in source["rows"][:6]]
            if source is rows:
                self.assertGreater(some, 0)
            whole = node(source, code, open=opened)
            self.assertEqual(node(bare, code, open=opened), whole)
            self.assertEqual(node(null, code, open=opened), whole)

    def test_reasons_and_dash(self):
        cells = self.draw(view="aligned").places()
        for row, reason in [("z", "Skipped on that date."), ("a", "No run finished."), ("y", WORDS["missing"])]:
            self.assertEqual(cells[row, "a"].text, WORDS["dash"])
            self.assertEqual(cells[row, "a"].attrs["title"], reason)

    def test_days_and_small_type(self):
        result = self.draw(view="aligned")
        for tr in result.find("tr"):
            if tr.places():
                self.assertEqual(tr.text.count("Dec 27"), 1)
                self.assertIn("Dec 27", tr.find("th")[0].text)
        self.assertEqual(result.releases(), ["rev-0", "rev-30"])
        for td in result.find("td", "data-number"):
            release = "rev-" + td.attrs["data-number"]
            self.assertEqual(td.attrs["title"], release)
            self.assertEqual([s.text for s in td.find("small")],
                             [] if release in ("rev-0", "rev-30") else [release])
        peak = self.draw(view="peak")
        self.assertEqual(peak.releases(), ["rev-1", "rev-11"])
        head = peak.find("tr", "data-line")[0].find("th")[0]
        self.assertEqual([s.text for s in head.find("small")], ["Jan 2, 2025"])
        place = peak.places()["z", "z"]
        self.assertEqual(place.attrs["title"], "rev-1 · Jan 2, 2025 · earlier build")
        self.assertEqual(place.text, "139*")
        self.assertFalse(place.find("small"))
        self.assertNotIn("estimate", self.draw(measure="time").places()["z", "z"].text)

    def test_contract_one_place_order_and_headers(self):
        result = self.draw()
        self.assertEqual(list(result.places()), [(r, t) for r in "zayb" for t in "za"])
        self.assertEqual(result.text.count("Qwen3-4B"), 2)
        self.assertEqual(result.text.count("Alpha"), 2)
        self.assertNotIn("Away", result.text)
        self.assertEqual([x.text for x in result.find("span", "title") if "data-model" not in x.attrs], ["Warm", "Cold"] * 2)
        self.assertEqual([b.text for b in result.find("thead")[0].find("button")], ["Zulu", "Able"])
        self.assertEqual(len(result.find("button", "data-open")), 4)
        self.assertEqual(result.find("h1")[0].text, WORDS["title"])
        self.assertNotIn(WORDS["compare"], result.text)
        self.assertFalse(result.find("tr", "data-part") + result.find("svg"))

    def test_runtime_tags(self):
        self.view = extended()
        self.view["runtimes"][1]["label"] = "One Long & Uncut Runtime"
        page = self.draw()
        head, = page.find("thead")
        first, second = head.find("tr")
        group, = first.find("th", "data-group")
        self.assertEqual((group.attrs["data-group"], group.text), ("speed", "Speed per second"))
        columns = second.find("th")
        self.assertEqual(len(columns), 3)
        for th, rt in zip(columns, self.view["runtimes"]):
            button, release = th.elements
            self.assertEqual((button.tag, button.attrs["data-sort"], button.attrs["data-by"]),
                             ("button", rt["id"], "speed"))
            tag, = button.elements
            self.assertEqual((tag.tag, tag.attrs["class"]), ("span", "rt home" if rt["id"] == "z" else "rt"))
            self.assertEqual(tag.text, rt["label"])
            self.assertEqual([(e.tag, e.text) for e in tag.elements],
                             [("span", word) for word in rt["label"].split()])
            self.assertEqual(release.tag, "small")
        other = self.draw(machine="alt").find("button", "data-sort")[0]
        self.assertEqual((other.text, other.elements[0].attrs["class"]), ("Away", "rt"))

    def test_green_key(self):
        self.view = extended()
        self.view["rows"][4]["task"] = "test"

        def check(head, name, marked):
            first = head.find("th")[0]
            key = "best, or too close to call"
            self.assertEqual(first.text, name + (key if marked else ""))
            self.assertEqual(head.text.count(key), int(marked))
            if marked:
                small, = first.find("small")
                bold, = small.elements
                self.assertEqual((small.attrs["class"], bold.tag, bold.attrs["class"], bold.text),
                                 ("key", "b", "n best", key))

        first, second = self.draw().find("thead")
        check(first, "Box · Unit", True)
        check(second, "Other · Second unit", False)
        for state, marked in [({"measure": "time"}, False), ({"find": "Alpha"}, False),
                              ({"compare": "az"}, True), ({"compare": "two"}, False)]:
            check(self.draw(**state).find("thead")[0], "Box · Unit", marked)
        del self.view["rows"][2]["cells"]["z"]["best"]
        check(self.draw(compare="az").find("thead")[0], "Box · Unit", True)
        check(self.draw().find("thead")[0], "Box · Unit", False)

    def test_column_releases(self):
        self.view = grid(4)
        label = "Unabridged name of a release"
        for i, release in enumerate(["first", "other", "other", "first"]):
            self.view["numbers"][str(2 * i)]["release"] = release
            if i:
                self.view["numbers"][str(2 * i + 1)].update(release="second", label=label)
        # Raw rows start at the other release. Sorting by Able also puts it first.
        self.view["rows"].append(self.view["rows"].pop(0))
        self.view["numbers"]["3"]["values"]["speed"]["v"] = 200
        for state, order in [({}, "0123"), ({"sort": "a", "by": "speed"}, "1320")]:
            page = self.draw(**state)
            self.assertEqual(page.lines(), list(order))
            self.assertEqual(page.releases(), ["first", label, "first", label])
            for key, td in page.values().items():
                row, rt, _ = key
                expected = ["other"] if rt == "z" and row in "12" else []
                if rt == "a" and row == "0":
                    expected = ["main"]
                self.assertEqual([s.text for s in td.find("small")], expected, key)
        for row in self.view["rows"]:
            cell = row["cells"]["a"]
            del cell["show"]["now"]["time"]
            cell["why"] = {"*": "No clock."}
        self.assertEqual(self.draw().releases(), ["first", label, "first", ""])
        self.view = overview()
        peak = self.draw(view="peak")
        self.assertEqual(peak.releases(), ["rev-1", "rev-11", "rev-0", "rev-10"])
        self.assertEqual(peak.values()["a", "z", "speed"].find("small")[0].text, "rev-21")
        self.assertEqual(peak.values()["a", "z", "time"].find("small")[0].text, "rev-20 · Dec 27")

    def test_day_and_release_exceptions(self):
        self.view = overview()
        numbers = self.view["numbers"]
        cells = self.view["rows"][2]["cells"]
        # Three places share a day, including two using the same record.
        cells["z"]["show"]["now"]["speed"] = 1
        numbers["1"].update(day="2026-12-23", label="special")
        for i in ("20", "40"):
            numbers[i]["release"] = "usual"
        page = self.draw()
        self.assertEqual(page.releases(), ["usual", "rev-10", "usual", "rev-10"])
        line = page.find("tr", "data-line")[0]
        self.assertEqual(line.find("th")[0].text, "Qwen3-4BWarmDec 27Details")
        values = line.values()
        place = values["z", "z", "speed"]
        self.assertEqual(place.attrs["title"], "rev-1 · Dec 23")
        small, = place.find("small")
        self.assertEqual([(e.tag, e.text, e.attrs.get("class")) for e in small.elements],
                         [("span", "special", None), ("span", " · ", "dot"), ("span", "Dec 23", "date")])
        self.assertEqual(values["z", "z", "time"].find("small")[0].text, "rev-0")
        self.assertFalse(values["z", "a", "speed"].find("small"))
        # Remove the first place. Speed at Able precedes Time at Zulu.
        del cells["z"]["show"]["now"]["speed"]
        del cells["z"]["best"]["now"]
        cells["z"]["why"]["now"] = {"speed": "Skipped."}
        cells["a"]["show"]["now"]["time"] = 11
        numbers["11"]["day"] = "2026-12-21"
        cells["z"]["show"]["now"]["time"] = 2
        numbers["2"]["day"] = "2026-12-22"
        line = self.draw().find("tr", "data-line")[0]
        self.assertEqual([s.text for s in line.find("th")[0].find("small")], ["Dec 27"])
        self.assertEqual(line.values()["z", "a", "time"].find("small")[0].text, "Dec 21")
        one = self.draw(measure="time").find("tr", "data-line")[0]
        self.assertEqual([s.text for s in one.find("th")[0].find("small")], ["Dec 22"])
        self.assertEqual(one.values()["z", "a", "time"].find("small")[0].text, "Dec 21")

    def test_consecutive_model_names(self):
        for state, order, tags in [({}, "zayb", ["strong", "span", "strong", "span"]),
                                   ({"sort": "z"}, "ayzb", ["strong"] * 4),
                                   ({"sort": "z", "measure": "time"}, "yzab", ["strong", "strong", "span", "strong"])]:
            page = self.draw(**state)
            self.assertEqual(page.lines(), list(order))
            for tr, row, tag in zip(page.find("tr", "data-line"), order, tags):
                head, = tr.find("th")
                name, = head.find("strong", "data-model") + head.find("span", "data-model")
                model = "Qwen3-4B" if row in "za" else "Alpha"
                condition = "Warm" if row in "zy" else "Cold"
                self.assertEqual((name.tag, name.text), (tag, model))
                self.assertEqual(head.text, model + condition + "Dec 27Details")
                self.assertEqual(head.find("button")[0].attrs["data-open"], row)

    def test_sort(self):
        for state, order in [
            (dict(sort="z"), "ayzb"),
            (dict(sort="z", measure="time"), "yzab"),
            (dict(sort="a"), "zbay"),
            (dict(sort=""), "zayb"),
        ]:
            with self.subTest(state=state):
                self.assertEqual([r for r, rt in self.draw(**state).places() if rt == "z"], list(order))

    def test_incomplete_group_and_different_days(self):
        self.view["rows"].pop(0)
        self.view["rows"][0]["day"] = "2026-12-26"
        self.view["numbers"]["20"]["day"] = "2026-12-26"
        result = self.draw(view="aligned")
        self.assertEqual(list(result.places()), [(r, "z") for r in "zay"])          # the other runtime has no number in this view: it is named under the table
        self.assertIn("No numbers here: ", result.find("table", "data-part")[0].find("tfoot")[0].text)
        heads = [x.text for x in result.find("th") if x.attrs.get("scope") == "row"]
        self.assertIn("WarmDec 27Details", heads[0])
        self.assertIn("ColdDec 26Details", heads[1])
        self.assertEqual(heads[2].count("Dec 27"), 1)

    def test_model_search(self):
        for query in ("qwen3 4b", "3_4", " QW.eN-3_4b ", "Qwen3–4b"):
            self.assertEqual(list(self.draw(find=query).places()), [(r, t) for r in "za" for t in "za"])
        result = self.draw(find="xyz")
        self.assertIn(WORDS["nowhere"], result.text)
        self.assertFalse(result.find("table") + result.find("a", "data-place"))
        self.view = overview()          # a model that has numbers elsewhere: the page says where, and the address leads there
        result = self.draw(machine="alt", processor="u2", task="t2", find="qwen3")
        link, = result.find("a", "data-place")
        self.assertEqual((link.text, result.find("p", "role")[0].text), ("Box · Unit · Test", "Not in this table. See Box · Unit · Test"))
        there = dict(pair.split("=") for pair in link.attrs["href"][1:].split("&"))
        self.assertEqual({(tr.attrs["data-line"]) for tr in self.draw(**there).find("tr", "data-line")}, {"a", "z", "v"} & {(tr.attrs["data-line"]) for tr in self.draw(find="qwen3").find("tr", "data-line")})

    def test_control_choices(self):
        for state, used, absent in [
            ({}, ["machine:*", "processor:*", "task:test", "measure:speed", "view:now"],
             ["machine:idle"]),
            (dict(machine="alt", processor="unit", view="peak"),
             ["machine:alt", "processor:u2", "task:t2", "measure:speed", "view:peak"],
             ["processor:unit", "task:test"]),
        ]:
            result = self.draw(**state)
            options = result.find("option")
            self.assertEqual([o.attrs["data-set"] for o in options if "selected" in o.attrs], used)
            self.assertFalse(set(absent).intersection(o.attrs["data-set"] for o in options))
            self.assertIn("Machine", result.text)
        self.assertEqual(list(result.places()), [("extra", "off")])

    def test_optional_columns(self):
        for n in self.view["numbers"].values():
            for key in list(n):
                if key not in ("runtime", "release", "day", "values"):
                    del n[key]
            n.update(settings={}, draft={"name": ""}, known={"file": "list"}, notes=[])
        result = self.draw(open=["z"])
        table = result.find("table")[1]
        self.assertEqual([h.text for h in table.find("th")],
                         ["Runtime", "Release", "Day", "Speed (per second)", "Time (s)"])
        self.assertEqual(table.attrs["style"], "width:550px")
        self.assertEqual(result.text.count("No command was recorded for these numbers."), 1)
        self.view["numbers"]["1"]["command"] = "run"
        result = self.draw(open=["z"])
        self.assertNotIn("No command", result.text)
        self.assertEqual(result.text.count("not recorded"), 5)
        self.assertEqual(len(result.find("button", "data-copy")), 1)

    def test_zero_estimate_bound(self):
        speed = self.view["numbers"]["0"]["values"]["speed"]
        speed.update(low=0, high=8181, how="estimate")
        def extent():
            return self.draw(open=["z"]).find("tr", "data-more-of")[0].find("td")[3].text
        self.assertEqual(extent(), "138up to 8,181")
        del speed["how"]
        self.assertEqual(extent(), "1380.00–8,181")

    def test_mark_only_lists_partial_measures(self):
        def marks(view):
            return [r.find("td")[0].text for r in self.draw(view=view, open=["z"]).find("tr", "data-more-of")[:3]]
        self.assertEqual(marks("now"), ["ZuluIn the table above", "Zulu", "Zulu"])
        self.assertEqual(marks("peak"), ["ZuluIn the table above · Time", "ZuluIn the table above · Speed", "Zulu"])
        del self.view["numbers"]["1"]["values"]["time"]
        self.assertEqual(marks("peak")[1], "ZuluIn the table above")

    def test_a_value_over_fewer_runs_than_its_record(self):
        """A record counts its runs once. A value that was taken over fewer of them says so itself."""
        self.view["numbers"]["0"].update(runs=4, passes=12)
        for own, said in ((dict(runs=3, passes=9), "3 · 9 passes"), (dict(passes=1), "1 pass"), ({}, "")):
            with self.subTest(own=own):
                view = deepcopy(self.view)
                view["numbers"]["0"]["values"]["speed"].update(own)
                page = Parser(node(view, "return p.draw(view, state, words);", open=["z"])).root
                record = page.find("table")[1].find("tr", "data-more-of")[0]
                self.assertEqual([s.text for s in record.find("small") if "pass" in s.text], [said] if said else [])

    def test_a_day_that_goes_past_midnight(self):
        """The line of a day says when its records began, as Details does, and the day they count to only where they do not say."""
        row = next(r for r in self.view["rows"] if r["id"] == "z")
        row["cells"]["a"]["show"]["aligned"] = dict(speed=10)
        head = lambda: next(tr for tr in self.draw(view="aligned").find("tr") if tr.attrs.get("data-line") == "z").find("th")[0].text
        for first, second, said in ((None, None, "Dec 27"), ("28", "28", "Dec 28"), ("27", "28", "Dec 27–Dec 28")):
            with self.subTest(first=first, second=second):
                for key, began in (("0", first), ("10", second)):
                    if began:
                        self.view["numbers"][key]["began"] = "2026-12-" + began
                self.assertEqual(head(), "Qwen3-4BWarm" + said + "Details")

    def test_runs_and_passes(self):
        self.view["numbers"]["0"].update(passes=1)
        self.view["numbers"]["1"].update(passes=3)
        table = self.draw(open=["z"]).find("table")[1]
        self.assertEqual([row.find("td")[4].text for row in table.find("tr", "data-more-of")[:3]],
                         ["3 · 1 pass", "3 · 3 passes", "3"])
        self.assertNotIn("passes:", table.text)

    def test_bit_shares(self):
        raw = "2 bit 0.60, 4 bit 0.40 in each of the 3 files"
        for i, bits in enumerate(["2 bit 0.6034, 4 bit 0.3746, 8 bit 0.0220; 3.444 bits per weight",
                                  "4 bit 1.00; 4.5 bits per weight", raw,
                                  "2 bit 0.0995, 6 bit 0.9005; 6 bits per weight"]):
            self.view["numbers"][str([0, 1, 2, 10][i])]["file"]["bits"] = bits
        table = self.draw(open=["z"]).find("table")[1]
        self.assertEqual(table.find("th")[7].attrs["style"], "width:170px")
        self.assertEqual([r.find("td")[7].text for r in table.find("tr", "data-more-of")[:4]],
                         ["60% 2 bit, 37% 4 bit, 2.2% 8 bit · 3.444 bits per weight",
                          "4 bit · 4.5 bits per weight", raw, "10% 2 bit, 90% 6 bit · 6 bits per weight"])

    def test_scroll_cues(self):
        result = self.draw(open=["z"])
        boxes = [d for d in result.find("div") if d.attrs.get("class") in ("scroll", "records")]
        self.assertEqual([box.children[0].tag for box in boxes], ["table", "table"])
        css = (HERE / "page.css").read_text()
        for edge in ("before", "after"):
            self.assertIn(f":is(.scroll.narrow, .records)::{edge}", css)
        self.assertIn("animation-timeline: scroll(nearest inline)", css)
        self.assertIn("pointer-events: none", css)

    def test_sticky_head_and_tight_columns(self):
        css = (HERE / "page.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.narrow[^{}]*\{[^}]*overflow-x: auto")
        self.assertRegex(css, r"\.narrow \{[^}]*max-height: 100d?vh")
        self.assertIn("[data-part] > thead { position: sticky; top: 0", css)
        self.assertIn(".rt span { white-space: nowrap", css)
        self.assertIn(".tight .rt::after { content: none", css)
        self.assertRegex(css, r"\.rt \{[^}]*padding: 3px 12px 3px 2px;")          # the sign of sorting is clear of the name
        self.assertRegex(css, r"\.records\) > table \{ grid-area: 1 / 1; align-self: start; \}")          # a stretched table ends below its box
        self.assertIn(".tight .dot { display: none", css)

        def size(selector):
            rule = re.search(re.escape(selector) + r" \{[^}]*font-size: (\d+)px", css)
            return int(rule.group(1))
        self.assertLess(size(".tight .rt"), size(".rt"))

    def test_tight_day_below_short_release(self):
        self.view = grid(3)
        self.view["numbers"]["1"].update(release="r", day="2026-12-01")
        td = self.draw(measure="speed").places()["0", "a"]
        small, = td.find("small")
        self.assertEqual([s.text for s in small.elements], ["r", " · ", "Dec 1"])
        # At 99px both texts fit side by side. Wrapping alone won't separate them.
        css = (HERE / "page.css").read_text(encoding="utf-8")
        rules = re.findall(r"\.tight \[data-row\] small[^{}]*\{([^}]*)\}", css)
        self.assertRegex(" ".join(rules), r"flex-(?:direction|flow):\s*column|display:\s*grid|"
                                          r"(?:width|inline-size|flex-basis):\s*100%|flex:[^;]*100%")

    def test_sort_cues(self):
        css = (HERE / "page.css").read_text()
        self.assertIn('.rt::after { content: "↕" / ""', css)
        for by, order, arrow in [("time", "ascending", "↑"), ("speed", "descending", "↓")]:
            page = self.draw(sort="z", measure=by)
            head, = page.find("th", "aria-sort")
            self.assertEqual(head.attrs["aria-sort"], order)
            self.assertIn(f'[aria-sort={order}] .rt::after {{ content: "{arrow}" / ""', css)

    def test_swift_package(self):
        word = "with mlx-swift-lm 3.33.0"
        self.view["numbers"]["0"].update(program="mlx-swift", release="0.33.1", words=[word], packages={"mlx-swift":"0.33.1","mlx-swift-lm":"3.33.0"})
        row = next(r for r in self.view["rows"] if r["id"] == "z")
        row["cells"]["z"]["beside"]["now"] = [dict(text=word, details=True)]
        page = self.draw(view="now", measure="speed", open=["z"])
        cell = page.places()["z", "z"]
        self.assertIn(word, cell.attrs["title"])
        self.assertNotIn("*", cell.text)
        self.assertIn(word, page.find("tr", "data-details")[0].text)
        self.assertNotIn(word, self.draw(view="peak").places()["z", "z"].attrs["title"])

    def test_details(self):
        ids = [0, 1, 2, 10, 11, 12]
        result = self.draw(view="peak", open=["z"])
        details = result.find("tr", "data-more-of")
        self.assertEqual(len(result.find("table")), 2)
        self.assertEqual([(r.attrs["data-more-of"], int(r.attrs["data-number"])) for r in details],
                         [("z", n) for n in ids])
        self.assertEqual([r.attrs["data-shown"] for r in details], ["time", "speed", ""] * 2)
        for i, row in zip(ids, details):
            self.assertEqual("In the table above" in row.text, i % 10 in (0, 1))
            for part in ("future", "array false, 1", "model.bin", "fine", "abc", "2048",
                         "threads 4", "two right", "Sunny", "bench --size 1", "Copy", f"s-{i}"):
                self.assertIn(part, row.text)
            self.assertEqual([a.attrs["href"] for a in row.find("a")],
                             ["https://example.org/file", "https://example.org/record"])
        self.assertIn("137–140", details[0].text)
        self.assertIn("50", details[0].text)

    def test_text_escaping(self):
        html = '</script><img src="bad"><i>test & "one"</i>'
        self.view["models"][0].update(label=html, link="javascript:alert(1)")
        self.view["numbers"]["0"].update(command=html, notes=[html])
        self.view["numbers"]["0"][html] = 50
        self.view["conditions"][0].update(label=html, about=html)
        result = self.draw(open=["z"])
        self.assertFalse(result.find("img") + result.find("i") + result.find("script"))
        self.assertGreaterEqual(result.text.count(html), 3)
        short = html[:39] + "…"
        name = result.find("strong", "title")[0]
        self.assertEqual((name.text, name.attrs["title"]), (short, html))
        self.assertIn(short, result.find("span", "title")[0].text)
        self.assertEqual(result.find("code")[0].text, html)
        self.assertFalse(any("javascript:" in a.attrs["href"] for a in result.find("a")))

    def test_notes_and_exclusions(self):
        self.view = extended()
        result = self.draw()
        self.assertIn("Repeat twice.", result.find("footer")[0].text)
        self.assertIn("Left out (5)", result.text)
        self.assertNotIn("Trial", result.text)
        self.assertFalse(result.find("li"))
        for state, expected in [
            ({}, [0, 1, 3, 4, 5]),
            (dict(machine="box"), [0, 4, 5]),
            (dict(find="qwe.n"), [0, 1, 3, 4]),
            (dict(find="none"), [0, 1, 3]),
            (dict(machine="alt"), list(range(6))),
            (dict(machine="*", processor="*", find="alpha"), [0, 1, 3, 5]),
        ]:
            result = self.draw(left=True, **state)
            self.assertIn(f"Left out ({len(expected)})", result.text)
            items = result.find("li", "data-left")
            self.assertEqual([int(li.attrs["data-left"]) for li in items], expected)
            self.assertEqual(items[0].text, "Trial Record")
            self.assertEqual(items[0].find("a")[0].attrs["href"], "https://example.org/trial")

    def test_address(self):
        self.view = extended()
        state = dict(machine="*", processor="*", task="test", measure="time", view="peak",
                     compare="az", find="3_4 & +#", sort="z", by="time", open=["z", "a"],
                     others=True, changes=True, left=True)
        query, restored, empty, changed, other = node(self.view, """
            const q = p.address(view, state);
            const unknown = p.readAddress(view, '#machine=other&task=x&view=x&measure=y&compare=q&sort=q&open=bogus&changes=yes&left=2');
            return [q, p.readAddress(view, q), p.address(view, unknown), p.address(view, {machine:"alt"}),
                    p.readAddress(view, "#machine=*&processor=*&task=t2&open=z,extra&compare=az")];
        """, **state)
        self.assertEqual(restored, dict(state, colour=False))
        self.assertEqual(empty, "")
        self.assertEqual(changed, "#machine=alt&processor=u2&task=t2")
        self.assertEqual(query[0], "#")
        self.assertEqual(parse_qs(query[1:]), dict(others=["1"], measure=["time"],
                                                   view=["peak"], compare=["az"], find=[state["find"]],
                                                   sort=["z"], open=["z,a"], changes=["1"], left=["1"]))
        self.assertEqual(other["task"], "t2")
        self.assertEqual(other["open"], ["extra"])
        self.assertEqual(other["compare"], "whole")

    def test_open_across_search(self):
        hidden, address, restored = node(self.view, """
            const q = p.address(view, {open:["z","z","extra"], find:"alpha"});
            const got = p.readAddress(view, q);
            return [p.draw(view, got, words), q, p.draw(view, {...got, find:""}, words)];
        """)
        self.assertEqual(address, "#find=alpha&open=z")
        self.assertFalse(Parser(hidden).root.find("tr", "data-more-of"))
        self.assertEqual(len(Parser(restored).root.find("tr", "data-more-of")), 6)

    def test_event_handlers_and_history(self):
        # Exercise the non-module entry point with only the DOM calls it uses.
        self.view = extended()
        queries, snapshots, scrolled = node(self.view, """
            const handlers = {};
            const listen = (key, fn) => { handlers[key] = fn; };
            const alone = {closest(){return null;}, querySelector(){return null;}};
            const field = {...alone, dataset:{}, name:"find", value:"3_4", focus(){}, setSelectionRange(){}};
            const scrolled = [];
            const target = {...alone, dataset:{open:"v"}, focus(){}, scrollIntoView(){scrolled.push("v");}};
            const theme = {};
            const main = {
                addEventListener:listen,
                querySelector(q){return q === "[data-theme-button]" ? theme : null;},
                querySelectorAll(q){return /button|data-open/.test(q) ? [field, target] : [];}
            };
            const location = new URL("file:///results/index.html?key=abc%20XYZ&view=peak");
            const queries = [];
            const history = {pushState(_state, _name, url){
                location.href = new URL(url, location).href;
                if (location.search !== "?key=abc%20XYZ&view=peak") throw Error("query changed");
                queries.push(location.hash);
            }};
            const document = {
                documentElement:{dataset:{}},
                getElementById(id){return {textContent:JSON.stringify({view: carried, words}[id])};},
                querySelector(){return main;}
            };
            require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"), {
                document, window:{addEventListener:listen}, history, location, URL, URLSearchParams
            });
            function click(dataset){
                handlers.click({target:{closest(){return {...alone, dataset};}}});
            }
            const snapshots = [main.innerHTML];
            click({themeButton:""});
            if (document.documentElement.dataset.theme !== "dark" || theme.textContent !== words.light)
                throw Error("theme");
            click({sort:"z", by:"speed"});
            snapshots.push(main.innerHTML);
            click({sort:"z", by:"speed"});
            snapshots.push(main.innerHTML);
            handlers.change({target:{...alone, dataset:{}, name:"view", value:"peak", matches(){return true;}}});
            click({star:"z"});
            snapshots.push(main.innerHTML);
            click({open:"z"});
            handlers.input({target:field});
            snapshots.push(main.innerHTML);
            location.hash = queries[3];
            handlers.popstate();
            snapshots.push(main.innerHTML);
            location.hash = "#compare=az&find=alpha";
            handlers.hashchange();
            snapshots.push(main.innerHTML);
            click({set:"changes:all"});
            click({change:"2"});
            snapshots.push(main.innerHTML);
            click({set:"left:1"});
            snapshots.push(main.innerHTML);
            click({set:"left:1"});
            click({set:"changes:1"});
            return [queries,snapshots,scrolled];
        """)
        self.assertEqual(queries, ["#sort=z", "", "#view=peak", "#view=peak&open=z",
                                   "#view=peak", "#view=peak&find=3_4",
                                   "#compare=az&find=alpha&changes=all", "#open=v&changes=all",
                                   "#open=v&changes=all&left=1", "#open=v&changes=all", "#open=v"])
        initial, sorted_page, reset, opened, filtered, restored, linked, revealed, left = snapshots
        self.assertEqual(initial, reset)
        self.assertEqual(next(iter(Parser(sorted_page).root.places())), ("a", "z"))
        self.assertEqual(opened, restored)
        self.assertEqual([r.attrs["data-details"] for r in Parser(opened).root.find("tr", "data-details")], ["z"])
        self.assertIn("Zulu · earlier build", Parser(opened).root.text)
        self.assertEqual(len(Parser(opened).root.find("tr", "data-more-of")), 7)
        self.assertEqual(len(Parser(filtered).root.places()), 6)
        self.assertFalse(Parser(linked).root.places())
        self.assertIn("Nothing to compare: Box · Unit (2 lines)", Parser(linked).root.text)
        self.assertEqual([r.attrs["data-more-of"] for r in Parser(revealed).root.find("tr", "data-more-of")],
                         ["v"] * 3)
        self.assertEqual(scrolled, ["v"])
        self.assertEqual(len(Parser(left).root.find("li", "data-left")), 5)

    def test_letters_find_their_place_and_names_are_not_cut(self):
        first, narrow, wide, one = node(overview(), """
            const events={}, listen=(key, fn)=>{events[key]=fn;}, seen=[];
            const style=()=>{const own={}; return {own, setProperty(k,v){own[k]=v;}, removeProperty(k){delete own[k];}};};
            // three columns of numbers: [the column's place in the line, digits, what letters and star need]
            const cells=[[1,40,26],[1,44,38],[2,44,20],[2,44,8],[3,60,8]].map(([cellIndex,digits,need])=>{
                const css=style();
                const mark={need, get scrollWidth(){return Math.max(this.need,this.clientWidth);},
                    get clientWidth(){return parseInt(css.own["--marks"]) || 24;}};
                return {cellIndex, offsetWidth:103, style:css, getBoundingClientRect(){return {width:this.offsetWidth};},
                    querySelector:q=>q===".m"?mark:q===".v"?{offsetWidth:digits}:null};
            });
            const names=[[50,48],[48,48]].map(([scrollWidth,clientWidth])=>({scrollWidth,clientWidth}));
            const lines=names.map(name=>({on:new Set(), classList:{add(k){lines.find(l=>l.classList===this).on.add(k);},remove(k){lines.find(l=>l.classList===this).on.delete(k);}},
                                          querySelectorAll:()=>[name]}));
            const cols=[0,1,2,3].map(()=>({style:{}})), table={dataset:{part:"box unit"}, offsetWidth:900, style:{}, querySelectorAll:q=>q==="col"?cols:[]};
            const box={dataset:{}, firstElementChild:table, offsetWidth:900, clientWidth:900, classList:{toggle(k,on){box[k]=on;}}, style:style(),
                       querySelectorAll:q=>q==="td[data-number]"?cells:q==="[data-row]"?cells:[], closest:()=>null};
            const main={addEventListener:listen, querySelector:()=>({}), querySelectorAll:q=>q===".scroll"?[box]:q==="[data-line]"?lines:[]};
            const document={documentElement:{dataset:{}}, querySelector:()=>main, getElementById:id=>({textContent:JSON.stringify({view: carried, words}[id])})};
            const look=()=>[cells.map(c=>c.style.own["--marks"]??""), cols.map(c=>c.style.width??""), table.style.minWidth, lines.map(l=>l.on.has("two")), box.tight];
            require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"), {document, window:{addEventListener:listen},
                history:{}, location:new URL("file:///results/index.html"), URLSearchParams, localStorage:{getItem(){return "light";}}});
            seen.push(look());
            for (const [width, room, last] of [[80,46],[103,50],[114,50,88]]) {
                for (const c of cells) c.offsetWidth=c.cellIndex===3 && last || width;
                if (last) cells[1].querySelector(".m").need=20;
                names[0].clientWidth=room;
                events.resize();
                seen.push(look());
            }
            return seen;
        """)
        self.assertEqual(first, [["38px", "38px", "", "", ""], ["", "", "", ""], "", [True, False], False])          # the widest of a column for all of it
        self.assertEqual(narrow, [["38px", "38px", "", "", ""], ["", "89px", "", "91px"], "920px", [True, False], True])          # 44 digits, 7 around them and 38 do not go into 80, nor do 60 with the usual 24
        self.assertEqual(wide, [["38px", "38px", "", "", ""], ["", "", "", ""], "", [False, False], False])          # nothing of the narrow window stays
        self.assertEqual(one, [["26px", "26px", "", "", ""], ["", "", "", "91px"], "903px", [False, False], True])          # one narrow column makes the whole table tight

    def test_date_uses_only_the_room_it_needs(self):
        sizes = node(grid(3), """
            const events={}, listen=(key,fn)=>{events[key]=fn;};
            const style=()=>({setProperty(k,v){this[k]=v;},removeProperty(k){delete this[k];}});
            const rect=width=>({width,getBoundingClientRect(){return {width:this.width};}});
            const date={...rect(63),parentElement:rect(80)};
            const cells=[38,24].map((scrollWidth,i)=>({
                ...rect(80), cellIndex:1, get offsetWidth(){return Math.round(this.width);}, style:style(),
                querySelector(q) {
                    if(q===".m") return {scrollWidth,clientWidth:24};
                    if(q===".v") return {offsetWidth:27};
                    return i && q===".date" ? date : null;
                }
            }));
            const cols=[{style:{}},{style:{}}];
            const table={style:{},offsetWidth:400,querySelectorAll:q=>q==="col"?cols:[]};
            const box={firstElementChild:table,offsetWidth:400,clientWidth:400,style:style(),
                classList:{toggle(k,v){box[k]=v;}},querySelectorAll:()=>cells};
            const main={addEventListener:listen,querySelector:()=>({}),querySelectorAll:q=>q===".scroll"?[box]:[]};
            const document={documentElement:{dataset:{}},querySelector:()=>main,
                getElementById:id=>({textContent:JSON.stringify({view: carried, words}[id])})};
            require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"),
                {document,window:{addEventListener:listen},location:new URL("file:///index.html"),URLSearchParams});
            function fit(width,day,borrowed=0) {
                for(const cell of cells) cell.width=width;
                date.parentElement.width=width+borrowed;
                date.width=day;
                events.resize();
                return [cols[1].style.width,table.style.minWidth,box.tight];
            }
            return [fit(80,63),fit(80,75.2),fit(100,63),fit(100,63,27),fit(100,54),fit(80,40),
                    fit(100.25,54.25),fit(100.75,54.9)];
        """)
        # Tight dates can use the space under the marks. Beside a number a wide table already has 27 px more.
        self.assertEqual(sizes, [["", "", True], ["81px", "401px", True],
                                 ["109px", "409px", False], ["", "", False],
                                 ["", "", False], ["", "", True], ["", "", False], ["101px", "401px", False]])

    def test_the_small_line_ends_under_the_digits(self):
        """The place for the letters is as wide in the style as the script sets it, for the digits and for the small line below them; only beside another number that line begins further left."""
        css = (HERE / "page.css").read_text(encoding="utf-8")
        rule = lambda selector: re.search(rf"^{re.escape(selector)} {{(.*?)}}", css, re.M | re.S).group(1)
        self.assertIn("grid-template-columns: minmax(0, 1fr) var(--marks, 24px)", rule("[data-row] > div"))
        around = int(re.search(r"padding: 0 (\d+)px", rule(".n")).group(1))
        tight = int(re.search(r"padding-right: (\d+)px", rule(".tight .n")).group(1))
        self.assertIn(f"padding-right: calc(var(--marks, 24px) + {around}px)", rule("[data-row] small"))
        self.assertIn(f"padding-right: calc(var(--marks, 24px) + {tight}px)", rule(".tight [data-row] small"))
        self.assertNotIn("margin-left", rule("[data-row] small"))
        records = self.draw(open=["z"]).find("tr", "data-number")
        self.assertTrue(records[1].find("small"))
        self.assertFalse(any("data-line" in row.attrs for row in records))
        offset = ":where([data-line]) > [data-number] + [data-number] small"
        self.assertEqual(re.findall(r"^(.+) \{ margin-left: -27px;", css, re.M), [offset])
        self.assertLess(css.index(offset), css.index(".tight [data-row] small"))
        self.assertIn("margin-left: 0;", rule(".tight [data-row] small"))
        for name in (".tight [data-row] small", ".two [data-row] small"):
            self.assertIn("flex-direction: column", rule(name))
        self.view = grid(3)
        self.view["numbers"]["1"].update(release="v0.20.7", day="2025-12-28")
        self.view["numbers"]["3"]["day"] = "2026-12-28"
        places = self.draw(measure="speed").places()
        cell = places["0", "a"]
        self.assertEqual(cell.find("small")[0].text, "v0.20.7 · Dec 28, 2025")
        self.assertEqual(cell.attrs["title"], "v0.20.7 · Dec 28, 2025")
        for row, date in [("0", "Dec 28, 2025"), ("1", "Dec 28")]:
            small, = places[row, "a"].find("small")
            day = small.elements[-1]
            self.assertEqual((day.attrs.get("class"), day.text), ("date", date))
        for prop in ("max-width: 100%", "overflow: hidden", "text-overflow: ellipsis"):
            self.assertIn(prop, rule("[data-row] small > :first-child:not(.date)"))
        self.assertIn("flex: none", rule("[data-row] small > *"))
        self.assertIn("margin-left: auto", rule(".tight [data-row] .date"))
        left = int(re.search(r"padding: 0 \d+px 0 (\d+)px", rule(".n")).group(1))
        self.assertIn(f"tight ? {tight + left} : {around + left}", (HERE / "page.js").read_text(encoding="utf-8"))

    def test_the_file_begins_with_its_first_tables(self):
        view = overview()
        view["machines"] += [dict(view["machines"][0], id="old", label="Old", behind=view["machines"][0]["id"]), dict(view["machines"][0], id="far", label="Far")]
        at = lambda id, machine, **more: dict(view["rows"][0], id=id, machine=machine, **more)
        view["rows"] = [at(f"r{i}", view["machines"][0]["id"]) for i in range(44)] + [at("o", "old"), at("w", "far"), at("t", "old", task="t2")]
        whole, first, plain, linked, again, back, later = node(view, """
            function open(hash, type) {
                const events={}, drawn=[], theme={}, seen=[], listen=(key, fn)=>{events[key]=fn;};
                // The fold that the file carries stands there when the page first draws itself.
                const button={}, fold={dataset:{behind:"old"}, open:false};
                let html=null;
                const main={addEventListener:listen, querySelector(){return theme;},
                            querySelectorAll(q){return html===null && q==="details" ? [fold] : q.includes("summary") ? [button] : [];},
                            set textContent(text){seen.push(text);}, set innerHTML(text){html=text; drawn.push(text);}};
                const root={dataset:{early:""}};
                const document={documentElement:root, querySelector(){return main;}, addEventListener:listen,
                    getElementById(id){return ready && {textContent:JSON.stringify({view: carried, words}[id])};}};
                let ready=false;
                require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"), {
                    document, window:{addEventListener:listen}, history:{pushState(){}}, location:new URL("file:///index.html"+hash), URL, URLSearchParams,
                    localStorage:{getItem(){return "dark";}}, performance:{getEntriesByType(){return [{type}];}}
                });
                const early=[root.dataset.theme, button.inert, "early" in root.dataset, drawn.length, seen];
                ready=true;
                events.DOMContentLoaded();
                return {early, drawn, events};
            }
            const shown=({early, drawn})=>({early, drawn}), last=open("", "navigate");
            last.events.change({target:{name:"task", value:"t2", dataset:{}, closest(){return null;}, querySelector(){return null;}, matches(){return true;}}});
            return [p.draw(view, {}, words), p.first(view, words), shown(open("", "navigate")), shown(open("#open=w", "navigate")),
                    shown(open("", "reload")), shown(open("", "back_forward")), [last.drawn[1], p.draw(view, {task:"t2"}, words)]];
        """)
        self.assertTrue(whole.startswith(first))
        # The folded tables of an earlier machine count, and come with their machine.
        self.assertEqual(Parser(first).root.lines(), [*(f"r{i}" for i in range(44)), "o"])
        self.assertEqual(plain, dict(early=["dark", True, False, 0, []], drawn=[whole]))
        # An address of its own, and a page that is opened again at its place, show nothing else first.
        self.assertEqual(linked["early"], ["dark", True, False, 0, [""]])
        self.assertIn("w", Parser(linked["drawn"][0]).root.lines())
        self.assertEqual([again, back], [dict(early=linked["early"], drawn=[whole])] * 2)
        # A fold that the file carried is no choice of the reader's.
        self.assertIn("<details data-behind=\"old\" open>", later[1])
        self.assertEqual(*later)

    def test_table_buttons_focus_and_theme(self):
        view = overview()
        view["rows"].append(dict(view["rows"][0], id="w", task="t2"))
        queries, focused, theme, pages = node(view, """
            const events={}, queries=[], focused=[], pages=[], theme={};
            const listen=(key, fn)=>{events[key]=fn;};
            const location=new URL("file:///results/index.html");
            const history={pushState(state,name,url){
                location.href=new URL(url,location).href;
                queries.push(location.hash);
            }};
            const localStorage={getItem(){return "light";},setItem(key,value){theme[key]=value;}};
            const cell={offsetWidth:99};
            const box={querySelectorAll(q){return q==="[data-row]"?[cell]:[];},
                       scrollLeft:80,offsetWidth:350,clientWidth:335,closest(){return null;},classList:{toggle(key,on){box[key]=on;}},
                       style:{setProperty(key,value){box[key]=value;}}};
            const table={dataset:{part:"box unit"}, parentElement:box, offsetWidth:800, style:{},
                         querySelectorAll(q){return q==="col"?[]:[control];}};
            box.firstElementChild=table;

            const main={addEventListener:listen, querySelector(q){return q==="[data-theme-button]"?theme:null;},
                        querySelectorAll(q){return q.startsWith(".scroll")?[box]:q==="details"||q==="[data-line]"?[]:
                            q.startsWith("button")?[control]:[table];}};
            const document={documentElement:{dataset:{}}, querySelector(){return main;},
                getElementById(id){return {textContent:JSON.stringify({view: carried, words}[id])};}};
            const control={focus(){focused.push(this.dataset);}, scrollIntoView(){},
                           closest(q){return q==="button"?this:table;}};
            require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"), {
                document, window:{addEventListener:listen}, history, location, URLSearchParams, localStorage
            });
            if (!box.narrow || box.tabIndex!==0 || theme.textContent!==words.dark) throw Error("load");
            if (box["--bar"]!=="15px") throw Error("the words of the head reach below the bar");
            if (!box.tight) throw Error("99px column");
            for (const dataset of [{themeButton:""},{sort:"z",by:"time"},{sort:"z",by:"time"},
                                   {folded:"1"},{open:"z"},{folded:"1"},{task:"t2"}]) {
                control.dataset=dataset;
                events.click({target:control});
                pages.push(main.innerHTML);
            }
            if (box.scrollLeft!==80) throw Error("scroll");
            // The column width and the overflow of the table can change independently.
            for (const [width, column, narrow, tight] of [
                [799,100,true,false], [800,99,false,true], [1280,128,false,false], [350,80,true,true]
            ]) {
                box.offsetWidth=width;
                box.clientWidth=width-15;
                cell.offsetWidth=column;
                events.resize();
                if (box.narrow!==narrow || (box.tabIndex===0)!==narrow) throw Error("box "+width);
                if (box.tight!==tight) throw Error("column "+column);
            }
            return [queries,focused,theme,pages];
        """)
        self.assertEqual(queries, ["#sort=z&by=time", "", "#others=1", "#open=z&others=1", "#open=z", "#task=t2"])
        self.assertEqual(focused, [dict(sort="z", by="time")]*2 + [dict(folded="1"), dict(open="z"), dict(folded="1"), dict(task="t2")])
        self.assertEqual(theme, dict(theme="dark", textContent="Light"))
        self.assertEqual(Parser(pages[1]).root.lines(), list("yzab"))
        self.assertIn("v", Parser(pages[3]).root.lines())
        self.assertEqual(Parser(pages[-1]).root.lines(), ["w", "extra"])
        last = Parser(pages[-2]).root
        self.assertNotIn("v", last.lines())
        self.assertEqual(last.find("tr", "data-details")[0].attrs["data-details"], "z")

    def test_all_order_search_and_sort(self):
        self.view["contract"] = 2
        base = self.view["rows"][:4]
        self.view["rows"] = []
        parts = ["box unit", "box u2", "alt unit", "alt u2"]
        for i in reversed(range(4)):
            machine, processor = parts[i].split()
            for row in base:
                self.view["rows"].append(dict(row, machine=machine, processor=processor, id=str(i) + row["id"]))
        for state, expected, order in [
            ({}, parts, "zayb"), (dict(find="qwen"), parts, "za"),
            (dict(sort="z"), parts, "ayzb"), (dict(sort="a", find="qwen"), parts, "za"),
            (dict(machine="alt"), parts[2:], "zayb"), (dict(processor="unit"), parts[::2], "zayb"),
        ]:
            result = self.draw(**{"machine": "*", "processor": "*", **state})
            self.assertEqual(len(result.find("table")), len(expected))
            heads = result.find("table", "data-part")
            self.assertEqual([tr.attrs["data-part"] for tr in heads], expected)
            self.assertIn(" · ", heads[0].text)
            self.assertEqual([r for r, rt in result.places() if rt == "z"],
                             [str(parts.index(name)) + r for name in expected for r in order])
            if "sort" not in state or "find" in state:
                self.assertEqual(result.text.count("Qwen3-4B"), 2 * len(expected))
            for select in result.find("select")[:2]:
                choice = select.find("option")[0]
                self.assertEqual((choice.attrs["value"], choice.text), ("*", "All"))

    def test_compare_with_a_comma_in_a_runtime(self):
        view = extended()
        view["compares"][1] = item("a~engine,2", "Both", runtimes=["a", "engine,2"])
        view["runtimes"][0]["id"] = "engine,2"
        for row in view["rows"]:
            if "z" in row["cells"]:
                row["cells"]["engine,2"] = row["cells"].pop("z")
        for number in view["numbers"].values():
            if number["runtime"] == "z":
                number["runtime"] = "engine,2"
        self.assertEqual(node(view, """
            const link = p.address(view, {compare: "a~engine,2"});
            return [link, "#compare=a,engine,2"].map(h => p.readAddress(view, h).compare);
        """), ["a~engine,2"] * 2)

    def test_compare(self):
        self.view = extended()
        full = self.draw(compare="whole", others=True)
        pair = self.draw(compare="az", open=["z"], others=True)
        self.assertIn(("v", "off"), full.places())
        self.assertEqual(list(pair.places()), [(r, t) for r in "zayb" for t in "za"])
        self.assertEqual([tr.attrs["data-number"] for tr in pair.find("tr", "data-more-of")],
                         ["0", "1", "2", "10", "11", "12"])
        for result, winner in [(full, "z"), (pair, "a")]:
            for rt in "za":
                self.assert_value(result.places()["z", rt], rt == winner)
        # No fallback to best for a pair without best_in.
        self.assert_value(self.draw(compare="two", others=True).places()["z", "z"], False)
        self.view["rows"][4]["cells"] = dict(self.view["rows"][4]["cells"],
                                              z=dict(all=[], why={"*": "Skipped"}))
        other = self.draw(machine="alt", compare="two")
        self.assertEqual([o.attrs["value"] for o in other.find("select")[-1].find("option")], ["whole"])
        self.view["compares"] = self.view["compares"][:1]
        self.assertNotIn("compare", [el.attrs["name"] for el in self.draw().find("select")])

    def test_compare_draws_lines_with_both(self):
        self.view = extended()
        pair = self.draw(compare="az")
        self.assertEqual(pair.lines(), ["z"])
        folded, = pair.find("button", "data-folded")
        self.assertEqual(folded.attrs["data-folded"], str(len(self.draw(compare="az", others=True).lines()) - 1))
        # One of two chosen measures is enough, and a table without such a line is only named.
        first = dict(self.view["rows"][0]["cells"])
        first["a"] = dict(first["a"], show={"now": {}, "peak": {}}, best={}, best_in={}, why={"*": "Skipped"})
        self.view["rows"].append(dict(self.view["rows"][0], id="far", machine="alt", cells=first))
        both = self.draw(compare="az", machine="*", processor="*")
        self.assertEqual([t.attrs["data-part"] for t in both.find("table", "data-part")], ["box unit"])
        self.assertIn("alt unit", [s.attrs["data-apart"] for s in both.find("span", "data-apart")])
        named = both.find("button", "data-folded")[-1]
        self.assertTrue(named.text.startswith("Nothing to compare: "), named.text)
        self.assertEqual(named.attrs["aria-pressed"], "false")
        everything = self.draw(compare="az", machine="*", processor="*", others=True)
        self.assertFalse(everything.find("span", "data-apart"))
        self.assertIn("far", everything.lines())
        self.assertIn("far", self.draw(compare="az", machine="*", processor="*", open=["far"]).lines())

    def test_long_release_and_words_of_one_measure(self):
        digits = "0123456789abcdef" * 2 + "01234567"
        number = self.view["numbers"]["0"]
        for release, short in ((digits, digits[:9]), ("build " + digits + ", main", "build " + digits[:9] + ", main"),
                               ("one 1.0.0 + another 2.0.0 + third 3.0.0", "one 1.0.0 + another 2.0.0…"), ("v0.21.0", "v0.21.0")):
            number["release"] = release
            self.view["numbers"]["30"]["release"] = release
            page = self.draw()
            place = page.places()["z", "z"]
            self.assertEqual(page.releases()[0], short)
            other = page.places()["b", "a"]
            self.assertEqual(other.find("small")[0].text, short)
            self.assertEqual(other.attrs["title"], release + " · Dec 27")
            self.assertFalse(place.find("small"))
            self.assertEqual(place.attrs["title"], release + " · Dec 27")
        self.assertIn("v0.21.0", self.draw(open=["z"]).find("tr", "data-details")[0].text)
        self.view["rows"][2]["cells"]["z"]["beside"]["now"] = [
            "for all", dict(text="for one", measure="speed"), dict(text="elsewhere", measure="time")]
        for measure, word in [("speed", "for one"), ("time", "elsewhere")]:
            place = self.draw(measure=measure).places()["z", "z"]
            self.assertEqual(place.attrs["title"], "v0.21.0 · Dec 27 · for all · " + word)
            self.assertEqual(len(place.find("button", "data-star")), 1)
            self.assertFalse(place.find("small"))

    def test_packages(self):
        self.view = extended()
        names = ["mlx 0.32.3 with mlx-lm 0.32.0", "mlx 0.33.0 with mlx-lm 0.32.2"]
        self.view["changes"][0]["facts"] = dict(packages=names)
        self.view["numbers"]["0"].update(words=["answers not checked", "with mlx-lm 0.32.2"], packages={"mlx":"0.33.0","mlx-lm":"0.32.2"})
        words = ["older release", "with mlx-lm 0.32.2", "a newer release has no complete set yet"]
        row = next(r for r in self.view["rows"] if r["id"] == "z")
        row["cells"]["z"]["beside"]["now"] = [dict(text=w, details=True) for w in words]
        result = self.draw(changes=True, open=["z"])
        line = result.find("button", "data-change")[0].text
        for name in names:
            self.assertIn(name, line)
        cell = result.places()["z", "z"]
        self.assertIn(" · ".join(words), cell.attrs["title"])
        self.assertNotIn("answers not checked", cell.attrs["title"])
        self.assertIn("with mlx-lm 0.32.2", result.find("tr", "data-details")[0].text)
        self.assertFalse(cell.find("button", "data-star"))

    def test_changes(self):
        self.view = extended()
        result = self.draw()
        self.assertIn("Changes · Zulu: 1 worse · Able: 1 better · Away: 1 worse", result.text)
        self.assertFalse(result.find("button", "data-change"))
        result = self.draw(changes=True, machine="*", processor="*", find="alpha", compare="az")
        changes = result.find("button", "data-change")
        self.assertEqual([b.attrs["data-change"] for b in changes], ["0"])
        for text in ("Box · Unit", "Alpha", "Cold", "Able", "Speed", "31.0 (rev-31)",
                     "30.0 (rev-30)", "5.0% faster"):
            self.assertIn(text, changes[0].text)
        local = self.draw(changes=True).find("button", "data-change")
        self.assertIn("12% slower", local[1].text)
        self.assertIn("0.6% slower", local[2].text)
        other = self.draw(machine="alt", changes=True)
        self.assertIn(": 1 worse", other.text)
        self.assertNotIn("better", other.text)
        self.assertEqual([b.attrs["data-change"] for b in other.find("button", "data-change")], ["1"])
        self.view["changes"] = self.view["changes"][1:2]
        page = self.draw()
        self.assertIn("Changes · none with these choices", page.text)
        self.assertEqual([b.attrs["data-set"] for b in page.find("button", "data-set")
                          if b.attrs["data-set"].startswith("changes:")], ["changes:all"])
        self.assertFalse(page.find("button", "data-change"))
        self.assertEqual(self.draw(changes="all").find("button", "data-change")[0].attrs["data-change"], "0")
        self.view["changes"] = []
        self.assertNotIn(WORDS["changes"], self.draw().text)

    def test_changes_elsewhere(self):
        self.view = extended()
        self.view["unsettled"] = [dict(self.view["changes"][i], changed=None, percent=8) for i in (1, 3)]
        self.view["tasks"][1]["label"] = "Other <test>"
        for choice, local in [(dict(machine="box"), [0, 2, 3, 5]), (dict(processor="u2"), [1, 4]),
                              (dict(task="t2"), [1, 4]), (dict(find="al_pha"), [0]),
                              (dict(compare="az"), [0, 3, 5])]:
            with self.subTest(choice=choice):
                away = [i for i in range(6) if i not in local]
                for mode in (False, True, "all"):
                    page = self.draw(changes=mode, **choice)
                    section, = [e for e in page.elements if e.attrs.get("class") == "changes"]
                    buttons = section.find("button")
                    head, more = section.find("button", "data-set")
                    self.assertEqual(head.attrs["data-set"], "changes:1")
                    self.assertEqual(head.attrs["aria-pressed"], str(bool(mode)).lower())
                    self.assertEqual(head.attrs["aria-expanded"], head.attrs["aria-pressed"])
                    self.assertEqual(more.attrs["data-set"], "changes:all")
                    self.assertEqual(more.attrs["aria-pressed"], str(mode == "all").lower())
                    self.assertEqual(more.text, f"{len(away)} more with other choices")
                    self.assertEqual(buttons.index(more), 1 + (len(local) if mode else 0))
                    lines = section.find("button", "data-change")
                    self.assertEqual([int(b.attrs["data-change"]) for b in lines],
                                     (local if mode else []) + (away if mode == "all" else []))
                    if mode == "all":
                        for i, line in zip(away, lines[len(local):]):
                            prefix = "Other · Second unit · Other <test>" if i in (1, 4) else "Box · Unit · Test"
                            self.assertTrue(line.text.startswith(prefix + " · "), line.text)
                        if "compare" in choice:
                            self.assertEqual(head.text, "Changes · Zulu: 1 worse, 1 worse, not settled · Able: 1 better")

    def test_no_button_without_changes_elsewhere(self):
        self.view = extended()
        self.view["changes"].pop(1)
        for mode in (False, True, "all"):
            buttons = self.draw(changes=mode).find("button", "data-set")
            self.assertNotIn("changes:all", [b.attrs["data-set"] for b in buttons])
            self.assertEqual(buttons[0].attrs["aria-pressed"], str(bool(mode)).lower())

    def test_changes_addresses(self):
        states = node(extended(), """
            return ["1", "all"].map(value => {
                const state = p.readAddress(view, "#find=Alpha&changes=" + value);
                return [state.changes, p.address(view, state)];
            });
        """)
        self.assertEqual(states, [[True, "#find=Alpha&changes=1"], ["all", "#find=Alpha&changes=all"]])

    def test_values_used_for_changes(self):
        self.view = extended()
        entry = self.view["changes"][0]
        self.view["numbers"]["31"]["label"] = "old <build>"
        self.view["unsettled"] = [dict(entry, way="slower", changed=None, percent=5.01, from_value=99.96, to_value=18.375)]
        entry.update(from_value=7.125, to_value=12.34)
        lines = self.draw(changes=True).find("button", "data-change")
        self.assertIn("7.13 (old <build>) → 12.3 (rev-30) · 5.0% faster", lines[0].text)
        self.assertIn("100 (old <build>) → 18.4 (rev-30) · 5.0% slower", lines[-1].text)
        self.assertIn("139 (rev-1) → 138 (rev-0)", lines[-2].text)

    def test_a_change_by_another_clock_says_so(self):
        """Identify changes calculated from engine timings or launch medians when the table shows different values."""
        self.view = extended()
        entry = self.view["changes"][0]
        self.view["unsettled"] = [dict(entry, way="slower", changed=None, percent=8, clock="engine", from_value=40, to_value=36.8)]
        plain, *_, unsettled = self.draw(changes=True).find("button", "data-change")
        self.assertNotIn("clock", plain.text)
        self.assertIn("40.0 (rev-31) → 36.8 (rev-30) by the engine's own clock · 8.0% slower", unsettled.text)
        entry["clock"] = "launches"
        self.assertIn("31.0 (rev-31) → 30.0 (rev-30) using the median across launches · 5.0% faster", self.draw(changes=True).find("button", "data-change")[0].text)
        entry["clock"] = "engine"
        self.assertIn("31.0 (rev-31) → 30.0 (rev-30) by the engine's own clock · 5.0% faster", self.draw(changes=True).find("button", "data-change")[0].text)

    def test_why_it_is_not_settled(self):
        """Only unsettled changes show a note. List any other differences before the reason the result is uncertain."""
        self.view = extended()
        entry = dict(self.view["changes"][0], way="slower", percent=8, changed=None)
        self.view["unsettled"] = [dict(entry, why="One night <cannot> judge it."), dict(entry, what=["file: b now"], why="Two."), dict(entry, why=None)]
        self.view["changes"] = [dict(self.view["changes"][0], why="settled", what=["x"])]
        lines = self.draw(changes=True).find("button", "data-change")
        self.assertEqual([[s.text for s in line.find("small", "data-what")] for line in lines], [[], ["One night <cannot> judge it."], ["file: b now · Two."], []])

    def test_every_change_elsewhere_is_drawn(self):
        """Show all 130 changes outside the current selection, including those past the first 100."""
        self.view = extended()
        self.view["changes"] = [self.view["changes"][0]] * 130
        lines = self.draw(changes="all", find="nothing fits").find("button", "data-change")
        self.assertEqual([int(line.attrs["data-change"]) for line in lines], list(range(130)))

    def test_what_changed_follows_the_unsettled_line(self):
        self.view = extended()
        entry = dict(self.view["changes"][1], changed="settings")
        self.view["unsettled"] = [dict(entry, what=["size < 5 & <b>new</b>", "other file"]), dict(entry, what=[])]
        page = self.draw(changes="all")
        line = page.find("button", "data-change")[-2]
        what, = page.find("small", "data-what")
        self.assertIs(line.elements[-1], what)
        self.assertEqual(what.elements, [])
        self.assertEqual(what.text, "size < 5 & <b>new</b> · other file")
        self.assertIn("not settled: a setting changed too", line.text)

    def test_only_the_list_decides_what_is_unsettled(self):
        self.view = extended()
        change = self.view["changes"][0]
        self.view["changes"] = [dict(change, open=True, in_turns=False, changed="file", what=["extra"])]
        self.view["unsettled"] = [dict(change, open=False, changed=None, way="slower", percent=8)]
        page = self.draw(changes=True)
        self.assertIn("Changes · Able: 1 better, 1 worse, not settled", page.text)
        settled, unsettled = page.find("button", "data-change")
        self.assertTrue(settled.text.endswith(WORDS["notInTurns"]), settled.text)
        self.assertFalse(settled.find("small", "data-what"))
        self.assertTrue(unsettled.text.endswith(" · not settled"), unsettled.text)

    def test_word_of_a_change(self):
        self.view = extended()
        self.view["changes"][0]["word"] = "less memory"
        result = self.draw(changes=True, machine="*", processor="*")
        lines = result.find("button", "data-change")
        self.assertTrue(lines[0].text.endswith(" · 5.0% less memory"), lines[0].text)
        self.assertNotIn("faster", lines[0].text)
        self.assertTrue(lines[1].text.endswith("% slower"), lines[1].text)
        self.assertIn("Changes · Zulu: 1 worse · Able: 1 better · Away: 1 worse", result.text)

    def test_short_name_of_a_release(self):
        self.view = extended()
        release, name = "ca661dc6885f8603e911746838b60d312439a368", "3.33.0"
        self.view["numbers"]["0"].update(release=release, label=name)
        self.view["rows"][2]["cells"]["z"]["history"] = [0, 1]
        result = self.draw(open=["z"], changes=True)
        place = result.places()["z", "z"]
        self.assertEqual(result.releases()[0], name)
        self.assertFalse(place.find("small"))
        self.assertEqual(place.attrs["title"], release + " · Dec 27")
        lines = {tr.attrs["data-number"]: tr for tr in result.find("tr", "data-more-of")}
        self.assertEqual(lines["0"].find("td")[1].text, name + release)
        self.assertEqual(lines["1"].find("td")[1].text, "rev-1")
        self.assertNotIn("label", lines["0"].text)
        plot = result.find("svg", "data-history")[0]
        self.assertIn(name, [t.text for t in plot.find("text")])
        self.assertIn(release, [t.text for t in plot.find("title")])
        change, = [b for b in result.find("button", "data-change") if b.attrs["data-change"] == "3"]
        self.assertIn(f"({name})", change.text)
        self.assertNotIn(release, change.text)

    def test_exclusions_of_a_runtime_that_is_not_compared(self):
        self.view = extended()
        self.view["left_out"].append(dict(what="Third", why="Stopped", runtime="off"))
        for compare, count in (("whole", 6), ("az", 5), ("two", 6)):
            result = self.draw(compare=compare, left=True)
            self.assertIn(f"Left out ({count})", result.text)
            self.assertEqual("Third" in result.text, count == 6)

    def test_history(self):
        self.view = extended()
        cells = self.view["rows"][2]["cells"]
        cells["off"]["history"] = [60]
        cells["a"]["history"] = [10, 11]
        numbers = self.view["numbers"]
        for i in range(3, 6):
            numbers[str(i)] = deepcopy(numbers["2"])
            cells["z"]["all"].append(i)
        for i in range(6):
            numbers[str(i)]["release"] = f"b1336{i}-snapdragon"
        cells["z"]["history"] = list(range(6))
        del numbers["2"]["values"]["time"]
        del numbers["11"]["values"]["time"]
        result = self.draw(open=["z"])
        plots = result.find("svg", "data-history")
        self.assertEqual([svg.attrs["data-history"] for svg in plots], ["z z speed", "z a speed"])
        for svg, ids in zip(plots, [[5, 4, 3, 2, 1, 0], [11, 10]]):
            circles = svg.find("circle", "data-number")
            self.assertEqual([int(c.attrs["data-number"]) for c in circles], ids)
            x = [int(c.attrs["cx"]) for c in circles]
            self.assertEqual(x, sorted(set(x)))
            self.assertLessEqual(int(svg.attrs["height"]), 120)
            self.assertEqual([t.text for t in svg.find("title")], [numbers[str(i)]["release"] for i in ids])
            self.assertEqual(len(svg.find("text")), len(ids) * 2)
        self.assertEqual([t.text for t in plots[0].find("text")][::2], ["140"] * 4 + ["139", "138"])
        plot, = self.draw(open=["z"], measure="time").find("svg", "data-history")
        self.assertEqual([int(c.attrs["data-number"]) for c in plot.find("circle")], [5, 4, 3, 1, 0])

    def test_head_and_open_sentences(self):
        self.view = extended()
        result = self.draw()
        self.assertEqual(result.find("h1")[0].text, "Bench report")
        self.assertIn("Most recent run. · Green marks a tie or win.", result.text)
        self.assertIn("Other settingnot comparedDec 27Details", self.draw(others=True).text)
        self.assertNotIn("Too few runs.", result.text)
        opened = self.draw(open=["z"])
        self.assertIn("Not comparedToo few runs.Retry tomorrow.", opened.text)
        other = self.draw(open=["z"], view="peak")
        self.assertNotIn("Too few runs.", other.text)
        self.assertIn("No overlap.", other.text)

    def test_all_matching_measurement_links(self):
        self.view = grid(2)
        self.view["links"] = [dict(label=str(i), link=f"https://example.org/{i}", at=at)
                              for i, at in enumerate((["command"], ["model", "command"], ["model"]))]
        for state, expected in ((dict(open=["0"]), ["0", "1"]), (dict(find="absent"), ["1", "2"])):
            page = self.draw(**state)
            self.assertEqual([a.attrs["data-way"] for a in page.find("a", "data-way")], expected)
            self.assertIn(" · ".join(expected), page.text)

    def test_ways_to_other_pages(self):
        view = json.loads((HERE / "samples/27-links.json").read_text(encoding="utf-8"))
        markup = lambda: node(view, "return p.draw(view, state, words);")
        ways = Parser(markup()).root.find("header")[0].find("a", "data-link")
        self.assertEqual([(a.attrs["data-link"], a.attrs["href"], a.text) for a in ways],
                         [("0", "https://example.com/older?a=1&b=2", "Older page"), ("1", "https://example.org/records", "<All> records")])
        view["links"] = []
        empty = markup()
        self.assertNotIn("data-link", empty)
        del view["links"]
        self.assertEqual(markup(), empty)

    def test_value_with_two_unknown_ends(self):
        self.view = overview()
        self.view["numbers"]["0"]["values"]["time"] = dict(v=50, low=None, high=None, how="estimate")
        self.view["numbers"]["0"]["records"] = 3
        result = self.draw(open=["z"])
        line, = [tr for tr in result.find("tr", "data-more-of") if tr.attrs["data-number"] == "0"]
        self.assertEqual(line.find("td")[4].text, "50")
        self.assertIn("Records: 3", line.text)

    def test_more_and_draft(self):
        self.view = extended()
        nums = self.view["numbers"]
        nums["0"].update(draft="plain", program="program name", system="system name", unit="u123",
                         known={"draft": "name", "bits": "list"}, custom={"threads": 2, "mode": "slow"},
                         sources=["https://example.org/1", "https://example.org/2"])
        nums["1"].update(draft=dict(name="Tiny", link="https://example.org/draft", threads=2, rate=1),
                         known={"warm": "list"})
        result = self.draw(open=["z"])
        table = result.find("table")[1]
        self.assertEqual([th.text for th in table.find("th")], [
            "Runtime", "Release", "Day", "Speed (per second)", "Runs", "Answers", "File", "Bits",
            "Command", "Settings", "Context", "Draft", "Notes", "Time (s)", "More", "Record"])          # what a reader needs to run it again before the measures that were not chosen
        rows = table.find("tr", "data-more-of")
        self.assertEqual(rows[0].attrs["data-shown"], "speed time")
        cells = [r.find("td") for r in rows[:3]]
        self.assertEqual([c[11].text for c in cells], ["plain", "Tinythreads 2, rate 1", "—"])
        self.assertEqual(cells[1][11].find("a")[0].attrs["href"], "https://example.org/draft")
        for told, drawn in ((dict(threads=2), "threads 2"), (dict(name="", threads=2), "threads 2"), (dict(name="", link="https://example.org/draft", threads=2), "threads 2"), ({}, "—")):
            nums["1"]["draft"] = told
            cell = self.draw(open=["z"]).find("table")[1].find("tr", "data-more-of")[1].find("td")[11]
            self.assertEqual((cell.text, cell.find("a")), (drawn, []), told)          # nobody told its name
        more = [d.text for d in cells[0][14].find("div")]
        for line in ("read from a name: draft", "Records: 2", "Session: s-0", "Program: program name",
                     "Unit: u123", "System: system name", "custom: threads 2, mode slow"):
            self.assertIn(line, more)
        self.assertNotIn("read from a name", cells[1][14].text)

    def test_no_rows(self):
        self.view = extended()
        self.view.update(rows=[], numbers={}, changes=[])
        result = self.draw(machine="*", processor="*", open=["z"], changes=True, left=True)
        self.assertFalse(result.find("table"))
        self.assertIn(WORDS["empty"], result.text)
        self.assertIn("Trial", result.text)
        self.assertFalse(result.find("button", "data-change"))

    def test_missing_day(self):
        self.view = extended()
        for row in self.view["rows"][:2]:
            if row["id"] == "b":
                del row["day"]
            else:
                row["day"] = None
            for cell in row["cells"].values():
                cell["show"].pop("aligned", None)
                cell["why"]["aligned"] = "No shared day."
        result = self.draw(view="aligned", others=True)
        for tr in result.find("tr"):
            if any(row in ("a", "b") for row, rt in tr.places()):
                self.assertNotIn("Dec", tr.text)
                self.assertTrue({td.attrs["title"] for td in tr.find("td")} <= {"No shared day.", "Not measured yet"})
                self.assertFalse(tr.find("td", "data-number"))
        self.assertIn("No numbers here: Able", result.find("table", "data-part")[0].find("tfoot")[0].text)          # the runtime that is no column in this view; two different reasons, so none is printed

    def test_unusual_ids_and_zero_history(self):
        self.view = extended()
        self.view["views"].append(item("constructor", "Another view"))
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                cell.setdefault("why", {})["*"] = "Unavailable"
        row = self.view["rows"][2]
        row["cells"]["z"]["history"] = [0, 1, 2]
        for i in range(3):
            self.view["numbers"][str(i)]["values"]["time"]["v"] = 0
        result = self.draw(view="constructor", open=["z"], measure="time")
        self.assertEqual("Unavailable", result.places()["z", "z"].attrs["title"])
        plot, = result.find("svg")
        self.assertEqual({c.attrs["cy"] for c in plot.find("circle")}, {plot.find("line")[0].attrs["y1"]})
        self.assertFalse(result.find("td", "data-number"))

    def test_rounding(self):
        values = node(self.view, """
            return [99.95, 99.96, 9.995, 2.5, 1234567, 9.994, 99.94, 0, 999.5, 1.005, 12.35].map(
                n => p.formatValue(n, view.measures[n === 2.5 ? 1 : 0]));
        """)
        self.assertEqual(values, ["100", "100", "10.0", "3", "1,234,567", "9.99", "99.9", "0.00", "1,000", "1.01", "12.4"])

    def test_decimal_steps(self):
        examples = [
            (STEPS, [9.994, 9.995, 99.94, 99.95, 999.95, 0, -0.0, -9.995, -99.95, 1234.5, -1.005],
             ["9.99", "10.0", "99.9", "100", "1,000", "0.00", "0.00", "-10.0", "-100", "1,235", "-1.01"]),
            ([[10, 3], [0, 2]], [9.999, -10, 10.0005], ["10.00", "-10.000", "10.001"]),
            ([[0, 100]], [1.005], ["1.005" + "0" * 97]),
            (0, [-1234.5, 2.5], ["-1,235", "3"]),
            (100, [1e308], ["100" + ",000" * 102 + "." + "0" * 100]),
        ]
        for digits, values, expected in examples:
            measure = dict(digits=digits)
            with self.subTest(digits=digits, program="page"):
                self.assertEqual(node(measure, "return state.values.map(x => p.formatValue(x, view));",
                                      values=values), expected)
            with self.subTest(digits=digits, program="table"):
                from next import output
                self.assertEqual([output.formatted(x, measure) for x in values], expected)

    def test_table_and_page_print_a_value_alike(self):
        """The table and the page each have a formatter; both follow the steps of the shipped list."""
        from next import output

        lines = (HERE.parent / "lists/measures.jsonl").read_text(encoding="utf-8").splitlines()
        measures = {m["id"]: m for m in map(json.loads, filter(str.strip, lines))}
        values = {0, 9.994, 9.995, 99.94, 99.95, 999.4, 999.5, 999.95, 1234.5, -0.001, -9.995, -1234.5}
        for path in sorted((HERE / "samples").glob("*.json")):
            for number in json.loads(path.read_text(encoding="utf-8"))["numbers"].values():
                values |= {x[k] for x in number["values"].values() for k in ("v", "low", "high") if x.get(k) is not None}
        cases = [(m, x) for m in measures for x in sorted(values)]
        page = node(measures, "return state.cases.map(([m, x]) => p.formatValue(x, view[m]));", cases=cases)
        self.assertEqual(page, [output.formatted(x, measures[m]) for m, x in cases])

    def test_new_names(self):
        self.view["runtimes"].append(item("next", "New runtime"))
        self.view["conditions"].append(item("night", "Overnight"))
        self.view["measures"].append(item("flow", "Flow", unit="L", better="low", digits=3))
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                for show in cell["show"].values():
                    show["flow"] = show["speed"]
        for number in self.view["numbers"].values():
            number["values"]["flow"] = {"v": 13.4}
        self.view["numbers"]["77"] = dict(self.view["numbers"]["0"], runtime="next")
        show = {v["id"]: dict(speed=77, time=77, flow=77) for v in self.view["views"]}
        self.view["rows"].append(dict(self.view["rows"][2], id="new", condition="night",
                                      cells={"next": dict(all=[77], show=show)}))
        result = self.draw(measure="flow")
        self.assertEqual(result.places()["new", "next"].find("b")[0].text, "13.400")
        for label in ["New runtime", "Overnight", "Flow (L)"]:
            self.assertIn(label, result.text)

    def test_first_choices_and_partial_groups(self):
        self.view = overview()
        self.view["measures"].extend([item(k, k, unit="", better="low", digits=STEPS) for k in ("extra", "unused")])
        self.view["together"].insert(0, item("partial", "Partial", measures=["unused", "extra"]))
        self.view["numbers"]["52"]["values"]["extra"] = dict(v=0)
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                cell.setdefault("why", {})["*"] = "No result."
        result = self.draw()
        self.assertEqual([[o.attrs["value"] for o in s.find("option")] for s in result.find("select")], [
            ["*", "box", "alt"], ["*", "unit", "u2"], ["test", "t2"],
            ["partial", "both", "speed", "time", "extra"], ["now", "peak", "aligned"],
            ["whole", "az", "two"]])
        self.assertEqual([o.attrs["value"] for o in result.find("option") if "selected" in o.attrs],
                         ["*", "*", "test", "partial", "now", "whole"])
        self.assertFalse(result.lines())
        opened = self.draw(others=True)
        self.assertEqual([h.attrs["data-group"] for h in opened.find("th", "data-group")], ["extra"])
        self.assertTrue(all("data-why" in td.attrs for td in opened.values().values()))
        self.view["rows"].pop()
        self.view["changes"] = []
        self.view["rows"][2]["cells"]["off"] = self.view["rows"][4]["cells"]["off"]
        self.view["rows"].pop()
        self.view["machines"] = self.view["machines"][1:2]
        self.view["left_out"] = []
        del self.view["numbers"]["52"]["values"]["extra"]
        single = self.draw(machine="*", processor="*", measure="partial")
        self.assertEqual([[o.attrs["value"] for o in s.find("option")] for s in single.find("select")][:4],
                         [["box"], ["unit"], ["test"], ["both", "speed", "time"]])
        self.assertEqual([h.attrs["data-group"] for h in single.find("th", "data-group")], ["speed", "time"])

    def test_folded_runtime_and_table_counts(self):
        self.view = overview()
        result = self.draw()
        table, = result.find("table", "data-part")
        self.assertEqual(table.attrs["data-part"], "box unit")
        self.assertEqual(len(table.find("thead")[0].find("tr")), 2)
        self.assertEqual(table.columns(), [(m, rt) for m in ("speed", "time") for rt in ("z", "a")])
        self.assertEqual(table.lines(), list("zayb"))
        self.assertIn("No numbers here: Absent", table.text)
        self.assertNotIn("Away", table.text)
        for state in [dict(others=True), dict(open=["v"])]:
            table, = self.draw(**state).find("table", "data-part")
            self.assertEqual(table.columns(), [(m, rt) for m in ("speed", "time") for rt in ("z", "a", "off")])
            self.assertEqual(table.lines(), list("zavyb"))
            self.assertIn("not compared", table.text)
        self.assertEqual(self.draw(others=True).find("button", "data-folded")[0].attrs["aria-pressed"], "true")
        self.assertIn(("time", "off"), self.draw(find="Alpha", others=True).columns())
        self.assertNotIn("Absent", self.draw(compare="two", others=True).find("table")[0].text)
        self.view["rows"][3]["cells"]["z"]["show"].pop("now")
        self.view["rows"][3]["cells"]["z"]["why"]["now"] = "No selection."
        for state, count in [({}, 2), (dict(find="Alpha"), 1), (dict(view="peak"), 1)]:
            folded, = self.draw(**state).find("button", "data-folded")
            self.assertEqual(folded.attrs["data-folded"], str(count))
            self.assertEqual(folded.attrs["aria-pressed"], "false")
        self.assertNotIn("y", self.draw().lines())
        self.assertIn("y", self.draw(view="peak").lines())
        self.assertFalse(self.draw(view="peak", find="Alpha").find("button", "data-folded"))

    def test_a_runtime_without_a_number_of_the_chosen_measure_is_no_column(self):
        """It is named under the table with its reason, as one without any number is; the opened line still has all its numbers. Where no runtime has such a number, the columns stay."""
        self.view = overview()
        for row in self.view["rows"]:
            cell = row["cells"].get("a")
            for picks in (cell or {}).get("show", {}).values():
                picks.pop("time", None)
            if cell:
                cell.get("best", {}).get("now", ["time"]).remove("time") if "time" in cell.get("best", {}).get("now", []) else None
                cell["why"] = {"*": "Not part of this measurement" if cell["all"] else "Not measured yet"}          # a line without any number of it does not hide the reason
        table = lambda **state: self.draw(**state).find("table", "data-part")[0]
        self.assertEqual(table().columns(), [(m, rt) for m in ("speed", "time") for rt in ("z", "a")])          # it has the other measure
        self.assertNotIn("No numbers here: a", table().find("tfoot")[0].text.lower())
        self.assertEqual(table(measure="speed").columns(), [("speed", "z"), ("speed", "a")])
        self.assertEqual(table(measure="time").columns(), [("time", "z")])
        label = next(rt["label"] for rt in self.view["runtimes"] if rt["id"] == "a")
        self.assertIn(f"{label} (Not part of this measurement)", table(measure="time").find("tfoot")[0].text)
        row = next(r for r in self.view["rows"] if "a" in r["cells"] and r["cells"]["a"]["all"] and "z" in r["cells"])
        releases = {self.view["numbers"][str(i)]["release"] for i in row["cells"]["a"]["all"]}
        opened = table(measure="time", open=[row["id"]]).find("tr", "data-details")[0].text
        self.assertTrue(all(release in opened for release in releases), releases)

    def test_a_runtime_without_a_number_names_the_task_that_has_one(self):
        self.view = overview()
        self.view["rows"].append(dict(self.view["rows"][0], id="w", task="t2", cells={"never": dict(all=[50], show={"now": {"speed": 50}})}))
        said = lambda **state: self.draw(**state).find("table", "data-part")[0].find("tfoot")[0]
        self.assertIn("No numbers here: Absent (Unavailable.). See Other test", said().text)
        self.assertEqual([b.attrs["data-task"] for b in said().find("button", "data-task")], ["t2"])
        self.assertFalse(said(view="peak").find("button", "data-task"))                                       # no number of it in this view
        self.assertFalse(said(measure="time").find("button", "data-task"))                                    # nor of this measure
        self.view["rows"][-1]["processor"] = "u2"
        self.assertFalse(said().find("button", "data-task"))                                                  # another processor is another table

    def test_only_folded_and_missing_measure(self):
        self.view = overview()
        self.view["rows"][4].update(task="test", condition="other")
        first, second = self.draw().find("table", "data-part")
        self.assertEqual(second.attrs["data-part"], "alt u2")
        self.assertIn("Other · Second unit", second.text)
        self.assertFalse(second.columns() or second.lines())
        self.assertEqual(second.find("button", "data-folded")[0].attrs["data-folded"], "1")
        self.assertEqual(self.draw(others=True).find("table")[1].columns(), [("speed", "off"), ("time", "off")])
        self.view["changes"] = []
        for n in self.view["numbers"].values():
            del n["values"]["time"]
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                for show in cell.get("show", {}).values():
                    show.pop("time")
                cell.pop("best", None)
                cell.setdefault("why", {})["*"] = "No delay."
        result = self.draw()
        self.assertEqual(result.columns(), [("speed", "z"), ("speed", "a")])
        self.assertEqual([opt.attrs["value"] for opt in result.find("select")[3].find("option")], ["both", "speed"])

    def test_the_ways_of_a_search_beside_a_comparison(self):
        """A way keeps the two runtimes only where the model has a number of both; elsewhere it leads to all of them, and says so. A name that some line has is never said to be unknown."""
        self.view = json.loads((HERE / "samples/30-distance.json").read_text(encoding="utf-8"))
        first = self.view["rows"][0]
        self.view["tasks"] += [item("text-2k", "Long text"), item("text-4k", "Longer text")]
        self.view["models"].append(item("other-1b", "Other 1B"))
        some = lambda *names: {rt: deepcopy(first["cells"][rt]) for rt in names}
        self.view["rows"] += [dict(deepcopy(first), id="o1", model="other-1b", task="text-2k", cells=some("llama.cpp", "mlx"), gap={}),
                              dict(deepcopy(first), id="o2", model="other-1b", task="text-4k", cells=some("litert-lm", "mlx"), gap={})]
        ways = lambda **state: [(a.text, sorted(parse_qs(a.attrs["href"][1:]).items())) for a in self.draw(find="Other", **state).find("a", "data-place")]
        everywhere = ways()
        self.assertEqual([text.rsplit(" · ", 1)[1] for text, _ in everywhere], ["Long text", "Longer text"])
        self.assertFalse([1 for _, state in everywhere if "compare" in dict(state)])
        pair = ways(compare="litert-lm~mlx")
        self.assertEqual([text.rsplit(" · ", 1)[1] for text, _ in pair], ["Long text (All runtimes)", "Longer text"])
        self.assertEqual([dict(state).get("compare") for _, state in pair], [None, ["litert-lm~mlx"]])
        # A line that is folded there is no place to lead to: the way opens the folded lines of that table.
        self.assertFalse([1 for _, state in everywhere + pair if "others" in dict(state)])
        self.view["conditions"].append(item("trial", "Trial", listed=False))
        self.view["rows"][-2]["condition"] = self.view["rows"][-1]["condition"] = "trial"
        for states, compared in ((ways(), {}), (ways(compare="litert-lm~mlx"), {"compare": "litert-lm~mlx"})):
            self.assertEqual([dict(state).get("others") for _, state in states], [["1"], ["1"]])
            for _, state in states:
                self.assertTrue(self.draw(**{key: value[0] for key, value in state}).find("td", "data-number"), state)
        self.view["rows"][-1]["condition"] = first["condition"]
        self.assertEqual([dict(state).get("others") for _, state in ways()], [["1"], None])
        self.view["rows"][-2]["condition"] = first["condition"]
        nowhere, unused = WORDS["nowhere"], WORDS["unused"]
        for row in self.view["rows"][-2:]:
            for cell in row["cells"].values():
                cell["show"]["newest"].pop("ttft_ms", None)
        self.assertIn(unused, self.draw(find="Other", measure="ttft_ms").text)
        self.assertNotIn(nowhere, self.draw(find="Other", measure="ttft_ms").text)
        self.view["rows"] = self.view["rows"][:-2]
        self.assertIn(nowhere, self.draw(find="Other").text)

    def test_places_and_about(self):
        self.view = overview()
        release = "branch " + "0123456789abcdef" * 2 + " with another change"
        self.view["numbers"]["0"]["release"] = release
        cells = self.view["rows"][2]["cells"]
        cells["a"]["show"]["now"].pop("time")
        cells["a"]["why"]["now"] = {"speed": "Unused."}
        cells["a"]["why"]["*"] = {"time": "No time."}
        cells["a"]["beside"]["now"] = ["Older"]
        result = self.draw(open=["z", "a", "b"])
        values = result.values()
        speed, time = [values["z", "z", m] for m in ("speed", "time")]
        self.assertEqual(speed.attrs["title"], release + " · Dec 27")
        self.assertEqual(time.attrs["title"], release + " · Dec 27 · First pass")
        head = result.find("thead")[0]
        self.assertEqual([s.text for s in head.find("tr")[1].find("small")][::2],
                         ["branch 012345678 with ano…"] * 2)
        self.assertFalse(time.find("small") + speed.find("small"))
        self.assertFalse(speed.find("button"))
        self.assertEqual([b.attrs["data-star"] for b in time.find("button")], ["z"])
        self.assertNotIn("First pass", head.text + time.text)
        self.assertFalse(self.draw(measure="speed", find="Alpha").find("button", "data-star"))
        self.assertEqual(values["z", "a", "time"].attrs["title"], "No time.")
        self.assertEqual(values["z", "a", "time"].text, "—")
        self.assertEqual([r.attrs["data-details"] for r in result.find("tr", "data-details")], ["z", "a", "b"])
        notes = {li.attrs["data-about"]: li.text for li in result.find("li", "data-about")}
        self.assertIn("Time: First pass", notes["z z"])
        self.assertIn("Speed: Older · Time: No time.", notes["z a"])
        self.assertEqual(notes["a a"].count("No run finished."), 1)
        self.assertNotIn("Speed:", notes["a a"])
        self.assertIn(WORDS["missing"], notes["b z"])
        one = self.draw(measure="time", open=["z"])
        self.assertIn("About the numbers shown", one.text)
        self.assertEqual([li.text for li in one.find("li", "data-about")], ["Zulu · First pass", "Able · No time."])
        self.assertEqual([s.attrs["data-history"] for s in result.find("svg")],
                         ["z z speed", "z z time", "z a speed", "z a time"])
        self.assertEqual(result.find("svg")[0].find("title")[-1].text, release)
        self.assertEqual(len(result.find("svg")[0].find("text")[-1].text), 12)

    def test_specific_reasons_and_coverage(self):
        self.view = overview()
        cell = self.view["rows"][1]["cells"]["a"]
        cell["why"] = {"now": {"speed": "Skipped."}, "*": {"time": "No clock.", "speed": "Old."}}
        result = self.draw(open=["a"])
        self.assertEqual([result.values()["a", "a", m].attrs["title"] for m in ("speed", "time")],
                         ["Skipped.", "No clock."])
        self.assertIn("Speed: Skipped. · Time: No clock.", result.text)
        self.assertEqual(self.draw(view="peak").values()["a", "a", "speed"].attrs["title"], "Old.")
        aligned = self.draw(view="aligned")
        line = aligned.find("tr", "data-line")[0]
        self.assertIn("Dec 27 · 1 of 2 runtimes", line.find("th")[0].text)
        self.assertEqual(line.text.count("Dec 27"), 1)
        self.assertEqual(line.values()["z", "z", "speed"].attrs["title"], "rev-0")

    def test_sort_two_measures_and_multiple_tables(self):
        self.view = overview()
        row = self.view["rows"][4]
        row.update(task="test")
        self.view["rows"].append(dict(row, id="before", model="first"))
        sorted_page = self.draw(sort="z", by="time")
        self.assertEqual(sorted_page.lines(), list("yzab") + ["before", "extra"])
        self.assertEqual([b.attrs["data-by"] for b in sorted_page.find("button", "data-sort")
                          if b.attrs["aria-pressed"] == "true"], ["time"])
        self.assertEqual(self.draw(sort="a", by="time").lines(), list("zbay") + ["before", "extra"])
        self.assertEqual(self.draw(sort="z", by="bogus").lines(), list("ayzb") + ["before", "extra"])
        self.assertEqual(self.draw().lines(), list("zayb") + ["before", "extra"])

    def test_detail_measures_ranges_and_long_text(self):
        self.view = overview()
        self.view["measures"].append(item("watts", "Power", unit="W", better="low", digits=STEPS))
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                cell.setdefault("why", {})["*"] = "No power."
        self.view["numbers"]["30"]["values"]["watts"] = dict(v=9)
        record = self.view["numbers"]["0"]
        record["values"]["time"].update(low=40, high=None)
        record["values"]["speed"].update(low=None)
        record.update(command=None, words=["Keep first"], settings={"a": {"b": 4, "c": None}},
                      future={"d": {"e": 5}}, source="../local/run.txt", long="x"*161, exact="y"*160)
        result = self.draw(open=["z", "b"])
        first, second = result.find("tr", "data-details")
        self.assertNotIn("Power", first.text)
        self.assertIn("Power (W)", second.text)
        record = first.find("tr", "data-more-of")[0]
        self.assertIn("from 40", record.text)
        self.assertIn("up to 140", record.text)
        self.assertIn("a.b 4, a.c —", record.text)
        self.assertIn("future: d.e 5", record.text)
        self.assertIn("Keep firstSunny", record.find("td")[12].text)
        self.assertEqual(record.find("td")[-1].text, "Path../local/run.txt")
        self.assertFalse(record.find("td")[-1].find("a") + record.find("button", "data-copy"))
        fields, long, path = record.find("details")
        self.assertEqual([d.find("summary")[0].text for d in (fields, path)], ["4 fields", "Path"])
        self.assertEqual(long.find("summary")[0].text, "x"*80 + "…")
        self.assertIn("x"*161, long.text)

    def test_differs_and_launches(self):
        self.view = overview()
        self.view.update(differs=[dict(text="Check again", row="z", runtime="a", measure="time", view="peak"),
                                  dict(text="Another count")])
        self.view["left_out"][0].update(launches=12, source="runs/local")
        result = self.draw(machine="alt", left=True)
        self.assertEqual("Checked by a second program, which got another answer in 1 cell and 1 other place", result.find("summary")[0].text)
        head, = result.find("p", "data-differs-count")
        self.assertEqual(head.text, result.find("summary")[0].text)
        lines = result.find("li", "data-differ")
        self.assertEqual([li.attrs["data-differ"] for li in lines], ["0", "1"])
        for word in ["Box", "Unit", "Qwen3-4B", "Warm", "Able", "Time", "Peak", "Check again"]:
            self.assertIn(word, lines[0].text)
        self.assertEqual(lines[1].text, "Another count")
        self.assertIn("Left out (17)", result.text)
        left = result.find("li", "data-left")[0]
        self.assertIn("Trial (12 launches) Pathruns/local", left.text)
        self.assertFalse(left.find("a"))
        button, = result.find("button", "data-theme-button")
        self.assertEqual(button.text, WORDS["dark"])          # the file opens light; its button names the other ground

    def test_left_reasons(self):
        self.view["left_out"] += [dict(what="Two", why="Later", launches=4),
                                  dict(what="Three", why="Stopped", launches=2),
                                  dict(what="Four", why="Other", launches=3),
                                  dict(what="Five", why="Once")]
        self.assertFalse(self.draw().find("details", "data-why"))
        folds = self.draw(left=True).find("details", "data-why")
        self.assertEqual([d.find("summary")[0].text for d in folds],
                         ["Later (4 launches)", "Stopped (3 launches)", "Other (3 launches)", "Once (1 launch)"])
        self.assertEqual([[li.attrs["data-left"] for li in d.find("li")] for d in folds],
                         [["1"], ["0", "2"], ["3"], ["4"]])

    def test_left_out_lines_that_no_choice_would_open(self):
        self.view = overview()
        self.view["left_out"] = [dict(what="Another kind", why="Another kind of measurement", launches=0)]
        button, = [b for b in self.draw().find("button", "data-set") if b.attrs["data-set"] == "left:1"]
        self.assertEqual(button.text, "Left out")          # a line without a launch has nothing to count, but it can be read
        self.assertEqual([li.attrs["data-left"] for li in self.draw(left=True).find("li", "data-left")], ["0"])
        self.view["left_out"] = [dict(what="Speech", why="Another kind of measurement", machine="box", task="speech", launches=2), dict(what="Elsewhere", why="Stopped", machine="alt")]
        self.view["tasks"].append(item("speech", "Speech"))          # a task that no line of the table has: no choice of the page would name it
        self.assertEqual([li.text for li in self.draw(left=True, machine="box").find("li", "data-left")], ["Speech (2 launches)"])
        self.assertIn("Left out (2)", self.draw(machine="box").text)
        self.assertIn("Left out (1)", self.draw(machine="alt").text)

    def test_differs_position(self):
        self.view = extended()
        self.view["differs"] = [dict(text="Check again")]
        for machine in self.view["machines"]:
            machine["kind"] = "Laptop"
        self.view["notes"].append(dict(title="Hidden", text="Table note",
                                       table=dict(kind=["Laptop"], one_day=False)))
        rows = self.view["rows"]
        rows[4]["task"] = "test"
        for row, rt in [(rows[2], "z"), (rows[4], "off")]:
            row["cells"][rt]["beside"]["now"] = ["Caution"]

        def order(**state):
            page = self.draw(**state)
            about, = [e for e in page.find("p") if e.attrs.get("class") == "about"]
            self.assertEqual(about.text, "Most recent run. · Green marks a tie or win.")
            details, = page.find("details", "data-differs")
            self.assertEqual(details.attrs["class"], "differs")
            self.assertEqual(details.find("summary")[0].text,
                             "Checked by a second program, which got another answer in 1 place")
            result = []
            for e in page.elements:
                if "data-said" in e.attrs:
                    self.assertEqual(e.text, "* measured with a caveat, see Details")
                    result.append("said")
                elif "data-note" in e.attrs:
                    self.assertEqual((e.tag, e.attrs["data-note"], e.text), ("p", "1", "Table note"))
                    result.append("note")
                elif e.attrs.get("class") == "scroll":
                    result.append(e.find("table")[0].attrs["data-part"])
                else:
                    result.append(e.attrs.get("class", e.tag))
            return result

        start = ["header", "p", "controls"]
        first = ["box unit", "said", "note", "about", "differs"]
        end = ["changes", "footer"]
        self.assertEqual(order(machine="box"), start + first + end)
        self.view["views"][1]["about"] = "At peak."
        peak = self.draw(view="peak")
        self.assertEqual([p.text for p in peak.find("p") if p.attrs.get("class") == "about"],
                         ["At peak. · Green marks a tie or win."])
        self.assertEqual(order(), start + first + ["alt u2", "said", "note"] + end)
        self.assertEqual(order(find="absent"), start + ["p", "about", "differs"] + end)
        rows[4]["condition"] = "other"
        self.assertEqual(order(), start + first + ["alt u2"] + end)

    def test_about_when_no_pair_has_a_table(self):
        self.view = extended()
        self.view["differs"] = [dict(text="Check again")]
        page = self.draw(compare="az", find="Alpha")
        self.assertFalse(page.find("table"))
        self.assertIn("Nothing to compare: Box · Unit (2 lines)", page.text)
        self.assertEqual([e.attrs.get("class", e.tag) for e in page.elements],
                         ["header", "p", "controls", "apart", "about", "differs", "changes", "footer"])

    def test_differences_are_counted_by_cell(self):
        self.view = overview()
        cell = lambda row, runtime, view="peak": dict(text="Again", row=row, runtime=runtime, measure="time", view=view)
        for entries, said in (([cell("z", "a"), cell("z", "a", "now")], "1 cell"), ([cell("z", "a"), cell("z", "z")], "2 cells"),
                              ([dict(text="Again", row="z")], "1 place"), ([dict(text="A"), dict(text="B", runtime="a")], "2 places"),
                              ([cell("z", "a"), cell("b", "a"), dict(text="A"), dict(text="B")], "2 cells and 2 other places")):
            self.view["differs"] = entries
            with self.subTest(said=said):
                result = self.draw()
                self.assertEqual(result.find("summary")[0].text, WORDS["differs"] + " " + said)
                self.assertEqual(len(result.find("li", "data-differ")), len(entries))

    def test_distance_to_the_best_other(self):
        self.view = overview()
        self.view["compares"] = [item("all", "All runtimes"), item("z~a", "Zulu and Able", runtimes=["z", "a"])]
        number = dict(z=11, a=11, y=31)          # the second and the third stand in another line
        far = dict(z=-12.345, a=3.26, y=0.04)
        for row in self.view["rows"][:4]:
            if row["id"] in far:
                row["gap"] = {"all": {"peak": {"speed": {"pct": far[row["id"]], "to": number[row["id"]]}}}, "z~a": {"peak": {"speed": {"pct": 1234.5, "to": number[row["id"]]}}}}
        page = self.draw(view="peak")
        self.assertEqual(page.columns(), [("speed", "z"), ("speed", "a"), ("speed", "*"), ("time", "z"), ("time", "a")])
        places = {td.attrs["data-gap"]: td for td in page.find("td", "data-gap")}
        self.assertEqual({r: td.find("b")[0].text if td.find("b") else td.text for r, td in places.items()}, dict(z="−12%", a="+3.3%", y="0%", b=WORDS["dash"]))
        shown = page.values()["z", "a", "speed"]
        self.assertEqual(places["z"].attrs["data-to"], shown.attrs["data-number"])
        self.assertEqual(places["z"].find("small")[0].text, "Able")
        self.assertRegex(places["z"].attrs["title"], "^Able .+ · .+ · " + shown.find("b")[0].text + "$")
        self.assertEqual([places[r].find("small")[0].text for r in "ay"], ["Able 301, Warm", "Able 31.0, Cold"])
        self.assertNotIn("data-to", places["b"].attrs)
        head, = page.find("button", "data-sort")[2:3]
        self.assertEqual((head.text, head.attrs["title"]), ("Zulu vs best other", "Zulu ahead (+) or behind (−) · Sort furthest behind first"))
        for tr in page.find("tr"):          # every line has as many places as the table has columns
            cells = [c for c in tr.children if isinstance(c, Element)]
            if "data-line" in tr.attrs:
                self.assertEqual(len(cells), 6)
        table, = page.find("table", "data-part")[:1]
        self.assertEqual(len(table.find("col")), 6)
        self.assertIn("--count:5", table.attrs["style"])
        sorted_page = self.draw(view="peak", sort="*")
        self.assertEqual(sorted_page.lines()[:4], list("zyab"))          # the furthest behind first, a line without the distance last
        self.assertEqual([(b.attrs["data-sort"], b.attrs["data-by"]) for b in sorted_page.find("button", "data-sort") if b.attrs["aria-pressed"] == "true"], [("*", "speed")])
        self.assertEqual(self.draw(view="peak", sort="*", by="time").lines()[:4], list("zyab"))          # time has none: the first measure that has one
        self.assertEqual(self.draw(view="now", sort="*").lines(), self.draw(view="now").lines())
        pair = self.draw(view="peak", compare="z~a", open=["z"])
        self.assertIn("Zulu vs Able", [b.text for b in pair.find("button", "data-sort")])
        self.assertIn("+1,235%", pair.text)
        self.assertEqual(pair.find("tr", "data-details")[0].find("td")[0].attrs["colspan"], "6")
        self.assertFalse(self.draw(view="now").find("td", "data-gap"))

    def test_a_best_number_that_the_line_does_not_show(self):
        self.view = overview()
        self.view["compares"] = [item("all", "All runtimes"), item("z~a", "Zulu and Able", runtimes=["z", "a"])]
        rows = {row["id"]: row for row in self.view["rows"]}
        rows["z"]["gap"] = {"all": {"now": {"speed": {"pct": -54.3, "to": 12}}}}
        rows["a"]["gap"] = {"all": {"now": {"speed": {"pct": 3.2, "to": 31}}, "peak": {"speed": {"pct": 3.2, "to": 31}}}}
        place = lambda row, **state: next(td for td in self.draw(**state).find("td", "data-gap") if td.attrs["data-gap"] == row)
        said = lambda: place("z").find("small")[0].text
        self.assertEqual(said(), "Able rev-12: 302")          # the line shows rev-10, 300
        ten, twelve = (self.view["numbers"][i] for i in ("10", "12"))
        kept, twelve["file"] = twelve.get("file"), {"name": "another"}
        self.assertEqual(said(), "Able rev-12: 302, other file")
        twelve["file"] = kept
        twelve["values"]["speed"]["v"] = 300.2
        self.assertEqual(said(), "Able")          # it reads like the number of the line
        twelve["values"]["speed"]["v"], twelve["release"], twelve["file"] = 302, ten["release"], {"name": "another"}
        self.assertEqual(said(), "Able 302, other file")
        twelve["file"], twelve["day"] = ten.get("file"), "2026-12-20"
        self.assertEqual(said(), "Able 302, Dec 20")
        twelve["release"], twelve["day"] = "rev-12", ten["day"]
        self.assertEqual(place("a").find("small")[0].text, "Able 31.0, Cold")
        # two numbers side by side and no distance between them: that is said, with its reasons; one alone has nothing to say
        rows["z"]["refused"] = {"all": {"peak": {"speed": ["Zulu and Able: too few runs", "Zulu and Off: no overlap"], "time": ["Zulu and Able: another clock"]}}}
        self.assertEqual((place("z", view="peak").text, place("z", view="peak").attrs["title"]), ("not compared", "Zulu and Able: too few runs · Zulu and Off: no overlap"))
        self.assertEqual((place("y").text, place("y").attrs.get("title")), (WORDS["dash"], None))
        # A number that the view hides keeps the distance back: the two shown ones were compared, so nothing is said.
        del rows["z"]["refused"]
        self.assertEqual((place("z", view="peak").text, place("z", view="peak").attrs.get("title")), (WORDS["dash"], None))
        rows["z"]["refused"] = {"z~a": {"peak": {"speed": ["Zulu and Able: too few runs"]}}}
        self.assertEqual(place("z", view="peak").text, WORDS["dash"])
        self.assertFalse(self.draw(view="peak", compare="z~a").find("td", "data-gap"))          # no distance on any line: no such column
        heads = lambda **state: [b.text for b in self.draw(**state).find("button", "data-sort")]
        self.assertEqual(heads(compare="z,a"), heads(compare="z~a"))          # as a reader writes it by hand
        self.assertIn("Zulu vs best other", heads())
        self.assertNotEqual(heads(compare="z,a"), heads())

    def test_distance_when_the_rival_has_no_shown_value(self):
        self.view = json.loads((HERE / "samples/30-distance.json").read_text(encoding="utf-8"))
        rival = self.view["rows"][0]["cells"]["llama.cpp"]
        del rival["show"]["newest"]["decode_tps"]
        rival["best"]["newest"].remove("decode_tps")
        rival["why"] = {"*": {"decode_tps": "No selection."}}
        page = self.draw()
        self.assertNotIn(("r1", "llama.cpp"), page.places())
        gap = page.find("td", "data-gap")[0]
        self.assertEqual(gap.attrs["data-to"], "2")
        self.assertEqual(gap.find("small")[0].text, "llama.cpp 125")

    def test_the_distances_of_the_sample(self):
        self.view = json.loads((HERE / "samples/30-distance.json").read_text(encoding="utf-8"))

        def far(**state):
            return [(td.attrs["data-gap"], td.attrs["data-by"], *(x.text for tag in ("b", "small") for x in td.find(tag))) for td in self.draw(**state).find("td", "data-gap")]
        self.assertEqual(far(), [("r1", "decode_tps", "−20%", "llama.cpp"), ("r2", "decode_tps", "−52%", "llama.cpp 125, 4 bit")])
        self.assertEqual(far(measure="ttft_ms"), [("r1", "ttft_ms", "−20%", "llama.cpp")])
        self.assertFalse(far(measure="peak_mb"))
        self.assertEqual(far(compare="litert-lm~mlx")[0], ("r1", "decode_tps", "+25%", "MLX"))
        self.assertEqual(far(compare="litert-lm~mlx", measure="ttft_ms")[0], ("r1", "ttft_ms", "+60%", "MLX"))
        self.assertNotIn(WORDS["tie"], str([td.attrs["title"] for td in self.draw().find("td", "data-to")]))
        self.view["rows"][0]["cells"]["litert-lm"]["best"] = {"newest": ["decode_tps"]}          # a tie: green, and yet behind
        self.assertEqual([WORDS["tie"] in td.attrs["title"] for td in self.draw().find("td", "data-to")], [True, False])

    def test_numbers_without_an_earlier_build(self):
        self.view = overview()
        self.view["unordered"] = [dict(runtime="z", numbers=2, of=5), dict(runtime="off", numbers=1234, of=5678)]
        said = "Not compared with an earlier build: 2 of 5 numbers of Zulu, 1,234 of 5,678 numbers of Away. These builds have no release number."
        closed, opened = self.draw(), self.draw(changes=True)
        self.assertNotIn(said, closed.text)          # the head of the changes stands there, and the sentence ends their list
        self.assertTrue(opened.find("section")[0].text.endswith(said))
        self.assertNotIn(said, opened.find("footer")[0].text)
        pair = self.draw(changes=True, compare="az").text
        self.assertIn("2 of 5 numbers of Zulu. These", pair)
        self.assertNotIn("1,234", pair)
        self.view["changes"] = []
        self.assertIn(said, self.draw().find("footer")[0].text)
        del self.view["unordered"]
        self.assertNotIn(WORDS["noEarlier"], self.draw().text)

    def test_change_points_to_different_build(self):
        self.view = extended()
        self.view["changes"][0]["shown"] = False
        lines = self.draw(changes=True).find("button", "data-change")
        self.assertTrue(lines[0].text.endswith("faster, the table shows another build, file or setting"))
        self.assertNotIn("another build", lines[1].text)

    def test_a_change_that_different_days_decided(self):
        self.view = extended()
        plain = [b.text for b in self.draw(changes=True).find("button", "data-change")]
        self.view["changes"][0].update(in_turns=False, shown=False)          # with the word on the table's own build in front of it
        self.view["changes"][1]["in_turns"] = True
        said = [b.text for b in self.draw(changes=True).find("button", "data-change")]
        self.assertEqual(said[0], f"{plain[0]}, {WORDS['notShown']} · not measured in turns: measurements of different days")
        self.assertEqual(said[1:], plain[1:])
        self.assertNotIn("in turns", self.draw().text)          # the head of the list counts it like the others

    def test_a_change_of_another_variant(self):
        self.view = json.loads((HERE / "samples/32-variant.json").read_text(encoding="utf-8"))
        said = "Qwen3-4B · 4 bit · llama.cpp, build: vulkan · Decode (tokens/s) 50.0 (b6) → 54.0 (b7) · 8.0% faster"
        line = lambda: self.draw(changes=True).find("button", "data-change")[0].text
        self.assertEqual(line(), said + ", the table shows another build, file or setting")
        self.assertIn("Changes · llama.cpp: 1 better", self.draw().text)          # it counts like the others
        del self.view["changes"][0]["shown"]
        self.assertEqual(line(), said)

    def test_a_first_reply_stands_under_its_usual_line(self):
        self.view = json.loads((HERE / "samples/34-first-reply.json").read_text(encoding="utf-8"))

        def seen(**state):
            page = self.draw(**state)
            return " ".join(page.lines()), [b.attrs["data-folded"] for b in page.find("button", "data-folded")]
        # r6: one runtime, and the model has a usual line of other bits. r7: two runtimes side by side, and no usual line of these bits (r8 has others).
        self.assertEqual(seen(), ("r1 r8 r7 r3 r5", ["3"]))          # r4 has no number in this view, so r5 has nothing to stand under
        self.assertEqual(seen(view="fastest"), ("r1 r8 r7 r3 r4 r5", ["2"]))          # r5 has the only number of its runtime for this model
        self.assertEqual(seen(measure="ttft_ms"), ("r2 r6 r3 r5 r7", ["3"]))          # only a first reply has it
        self.assertEqual(seen(others=True), ("r1 r2 r6 r8 r7 r3 r4 r5", ["3"]))
        self.assertEqual(seen(open=["r2"]), ("r1 r2 r8 r7 r3 r5", ["2"]))
        self.assertEqual(seen(open=["r4"]), ("r1 r8 r7 r3 r4 r5", ["2"]))          # to open a line without a number folds nothing under it
        self.assertEqual(seen(find="0.6"), ("r5", ["1"]))
        self.view["conditions"][0]["under"] = self.view["conditions"][1].pop("under")          # the other way round: a usual line is what no other stands above
        self.assertEqual(seen()[0], "r1 r2 r8 r7 r3 r5")
        for condition in self.view["conditions"]:
            condition.pop("under", None)
        self.assertEqual(seen(), ("r1 r2 r6 r8 r7 r3 r5", ["1"]))
        self.view["conditions"][0]["listed"] = False
        self.view["conditions"][1]["under"] = "4bit"
        self.assertEqual(seen(), ("r7 r6 r3 r5", ["4"]))          # a usual line that is folded itself takes nothing with it; r6 is a usual line now, and r2 goes below it

    def test_models_that_can_be_compared_stand_first(self):
        self.view = json.loads((HERE / "samples/34-first-reply.json").read_text(encoding="utf-8"))
        rows = lambda **state: [tr.attrs.get("data-line") or tr.text for tr in self.draw(**state).find("tr") if {"data-line", "data-alone"} & set(tr.attrs)]
        self.assertEqual(rows(), ["r1", "r8", "r7", "One runtime per line", "r3", "r5"])
        self.assertEqual(rows(others=True), ["r1", "r2", "r6", "r8", "r7", "One runtime per line", "r3", "r4", "r5"])          # the lines of a model stay together, and no model moves
        self.assertEqual(rows(measure="ttft_ms"), ["r2", "r6", "r3", "r5", "r7"])          # nobody to compare with: the order of the lists, and no line between
        self.assertEqual(rows(sort="litert-lm"), rows(sort="litert-lm", others=False))
        self.assertNotIn("One runtime per line", rows(sort="litert-lm"))
        self.assertEqual(rows(find="0.6"), ["r5"])
        # A line that is drawn on request can have two runtimes where no usual line of its model has: then the sentence would not be true.
        self.view["conditions"].append(item("trial", "Trial", listed=False))
        self.view["rows"].append(dict(deepcopy(self.view["rows"][0]), id="r9", model="qwen3-0.6b", condition="trial"))
        self.assertEqual(rows(), ["r1", "r8", "r7", "One runtime per line", "r3", "r5"])
        self.assertEqual(rows(others=True), ["r1", "r2", "r6", "r8", "r7", "r3", "r4", "r5", "r9"])

    def assert_stars(self, page, expected):
        actual = set()
        for key, td in page.values().items():
            buttons = td.find("button")
            self.assertEqual(len(buttons), int(key in expected), key)
            if buttons:
                actual.add(key)
                button, = buttons
                self.assertEqual(button.attrs["data-star"], key[0])
                self.assertEqual((button.text, button.attrs["aria-label"]), ("*", "measured with a caveat, see Details"))
                self.assertEqual(td.elements[0].elements[1].elements, [button])
            self.assertFalse(td.find("sup"))
        self.assertEqual(actual, set(expected))
        self.assertEqual(len(page.find("button", "data-star")), len(actual))
        lines = page.find("p", "data-stars")
        self.assertEqual([p.text for p in lines], ["* measured with a caveat, see Details"] if expected else [])
        if expected:
            self.assertEqual([s.text for s in lines[0].find("sup")], ["*"])
            self.assertEqual(page.find("div", "data-said")[0].elements[0], lines[0])

    def test_one_star_for_several_words(self):
        cell = self.view["rows"][2]["cells"]["z"]
        cell["beside"]["now"] = ["speed 12", dict(head=True, text="Fixed"), "speed 13",
                                 dict(text="speed 12", measure="speed"), dict(text="Private", details=True)]
        page = self.draw(sort="a")
        self.assert_stars(page, [("z", "z", "speed")])
        td = page.places()["z", "z"]
        self.assertEqual(td.text, "138*")
        words = "speed 12 · Fixed · speed 13 · Private"
        self.assertEqual(td.attrs["title"], "rev-0 · Dec 27 · " + words)
        self.assertFalse(td.find("small"))
        self.assertEqual(len(page.find("thead")[0].find("tr")), 2)
        for word in words.split(" · "):
            self.assertNotIn(word, page.text)
        opened = self.draw(sort="a", open=["z"])
        self.assertEqual([li.text for li in opened.find("li", "data-about")], ["Zulu · " + words])

    def test_words_follow_the_other_runtime(self):
        self.view = overview()
        cells = self.view["rows"][2]["cells"]
        words = ["Able: first", dict(head=True, text="Able: second", measure="speed")]
        cells["z"]["beside"]["now"] = words
        for state, measures in [({}, ["speed", "time"]), ({"measure": "speed"}, ["speed"]),
                                ({"compare": "az"}, ["speed", "time"]), ({"sort": "a"}, ["speed", "time"])]:
            page = self.draw(**state)
            self.assert_stars(page, [("z", "a", m) for m in measures])
            for m in measures:
                carrier = page.values()["z", "z", m]
                self.assertEqual(carrier.attrs["title"], "rev-0 · Dec 27 · Able: first" +
                                 (" · Able: second" if m == "speed" else ""))
                self.assertFalse(carrier.find("small"))
        del cells["a"]["show"]["now"]["time"]
        cells["a"]["why"]["now"] = {"time": "No clock."}
        for state in [{}, {"compare": "az"}]:
            page = self.draw(**state)
            self.assert_stars(page, [("z", "a", "speed"), ("z", "z", "time")])
            self.assertEqual(page.values()["z", "z", "time"].attrs["title"], "rev-0 · Dec 27 · Able: first")
            self.assertEqual(page.values()["z", "a", "time"].text, WORDS["dash"])
        single = self.draw(measure="time")
        self.assert_stars(single, [("z", "z", "time")])
        self.assertEqual(single.places()["z", "z"].attrs["title"], "rev-0 · Dec 27 · Able: first")

    def test_borrowed_warning_can_end_with_a_local_warning(self):
        self.view = grid(1)
        cells = self.view["rows"][0]["cells"]
        cells["z"]["beside"]["now"] = ["fan was off"]
        cells["a"]["beside"]["now"] = ["Zulu: fan was off", "Zulu: another fan was off"]
        title = self.draw(measure="speed").places()["0", "z"].attrs["title"]
        self.assertEqual(title.split(" · ")[2:], ["fan was off", "Zulu: another fan was off"])

    def test_comparison_words_follow_the_named_runtime(self):
        self.view = overview()
        cells = self.view["rows"][2]["cells"]
        cells["z"]["beside"]["now"] = [dict(text="Private", details=True)]
        cells["z"]["beside_in"] = {"az": {"now": [dict(text="Able: slow start", measure="time")]}}
        pair = self.draw(compare="az", open=["z"])
        self.assert_stars(pair, [("z", "a", "time")])
        self.assertEqual(pair.values()["z", "z", "time"].attrs["title"],
                         "rev-0 · Dec 27 · Private · Able: slow start")
        self.assertEqual(pair.values()["z", "z", "speed"].attrs["title"], "rev-0 · Dec 27 · Private")
        self.assertIn("Zulu · Private · Time: Able: slow start", pair.text)
        for state in [{}, {"compare": "az", "measure": "speed"}]:
            page = self.draw(open=["z"], **state)
            self.assert_stars(page, [])
            self.assertNotIn("slow start", page.text)

    def test_undrawn_and_excluded_runtimes(self):
        self.view = overview()
        cell = self.view["rows"][2]["cells"]["z"]
        cell["beside"]["now"] = ["Away: another run"]
        page = self.draw(open=["z"])
        self.assertNotIn(("speed", "off"), page.columns())
        self.assert_stars(page, [("z", "z", "speed"), ("z", "z", "time")])
        self.assertEqual(page.values()["z", "z", "speed"].attrs["title"], "rev-0 · Dec 27 · Away: another run")
        self.assertIn("Zulu · Away: another run", page.text)
        pair = self.draw(compare="az", open=["z"])
        self.assert_stars(pair, [])
        self.assertNotIn("another run", pair.text)
        self.assertEqual(pair.values()["z", "z", "speed"].attrs["title"], "rev-0 · Dec 27")
        self.assertFalse(pair.find("div", "data-said"))

    def test_words_of_the_head_sample(self):
        self.view = json.loads((HERE / "samples/35-head-words.json").read_text(encoding="utf-8"))
        self.view["compares"].append(item("llama.cpp~mlx", "llama.cpp and MLX", runtimes=["llama.cpp", "mlx"]))
        turns = "not measured in turns"
        programs = "other programs ran beside it"
        form = "another public form of MLX may be faster here too"
        own = [turns, "another day", programs]
        other = ["LiteRT-LM: " + programs, form, turns]
        both = {"litert-lm": own, "llama.cpp": other}
        for state, expected in [({}, both), ({"sort": "llama.cpp"}, both),
                                ({"measure": "ttft_ms"}, {"litert-lm": own, "llama.cpp": [turns]}),
                                ({"compare": "litert-lm~mlx"}, {"litert-lm": own}),
                                ({"compare": "llama.cpp~mlx"}, {"llama.cpp": [form, turns]})]:
            page = self.draw(open=["r1"], **state)
            measure = state.get("measure", "decode_tps")
            self.assert_stars(page, [("r1", rt, measure) for rt in expected])
            self.assertEqual(len(page.find("thead")[0].find("tr")), 2)
            for rt, entries in expected.items():
                td = page.places()["r1", rt]
                self.assertEqual(td.attrs["title"].split(" · ")[2:], entries)
                for word in entries:
                    self.assertNotIn(word, td.text + page.find("thead")[0].text)
            self.assertEqual({li.attrs["data-about"]: li.text.split(" · ")[1:]
                              for li in page.find("li", "data-about")},
                             {"r1 " + rt: entries for rt, entries in expected.items()})

    def test_words_that_stand_in_the_details(self):
        self.view = json.loads((HERE / "samples/36-details-words.json").read_text(encoding="utf-8"))

        def said(**state):
            page = self.draw(open="r3", **state)
            cells = {td.attrs["data-runtime"]: td for td in page.find("td", "data-number") if td.attrs.get("data-row") == "r3"}
            opened = {li.attrs["data-about"].split()[1]: li.text for li in page.find("li", "data-about")}
            return {rt: (td.attrs["title"], "".join(x.text for x in td.find("small")), len(td.find("button")), opened.get(rt, "")) for rt, td in cells.items()}, page
        cells, page = said()
        title, small, buttons, opened = cells["litert-lm"]
        alone = "answers right: 126 of 300; llama.cpp: 167 of 300"          # between LiteRT-LM and MLX it says nothing any more: 126 of 300 beside no other count
        source = self.view
        self.view = deepcopy(source)
        row = next(r for r in self.view["rows"] if r["id"] == "r3")
        row["cells"]["litert-lm"]["beside"]["newest"][1]["text"] = alone
        self.assertIn(alone, said()[0]["litert-lm"][0])
        filtered = said(compare="litert-lm~mlx")[0]["litert-lm"]
        self.assertEqual(filtered[2], 0)
        for place in filtered:
            self.assertNotIn("126 of 300", str(place))
        self.view = source
        for word in ("answers not checked", "answers right: 126 of 300; llama.cpp: 167 of 300; MLX: 158 of 300"):
            self.assertIn(word, title)
            self.assertIn(word, opened)
            self.assertNotIn(word, small)
        self.assertEqual(buttons, 1)
        self.assertEqual(cells["mlx"][2], 0)
        for text in (cells["mlx"][0], cells["mlx"][3]):
            self.assertIn("LiteRT-LM: another day (Dec 24)", text)
        self.assertNotIn("answers not checked", self.draw(others=True).text)
        # two runtimes are compared: nobody speaks of the third, and what stands after its part is not lost
        cells, page = said(compare="litert-lm~mlx")
        self.assertEqual(cells["litert-lm"][3],
                         "LiteRT-LM · answers not checked · answers right: 126 of 300; MLX: 158 of 300")
        title, small, buttons, opened = cells["litert-lm"]
        for text in (title, opened):
            self.assertIn("answers right: 126 of 300; MLX: 158 of 300", text)
            self.assertNotIn("llama.cpp", text)
        self.view["compares"].append({"id": "llama.cpp~mlx", "label": "llama.cpp and MLX", "runtimes": ["llama.cpp", "mlx"]})
        for cell in said(compare="llama.cpp~mlx")[0].values():          # a text about LiteRT-LM alone
            self.assertNotIn("LiteRT-LM", "".join(map(str, cell)))

    def test_short_forms_keep_whole_texts(self):
        self.view = json.loads((HERE / "samples/38-short-words.json").read_text(encoding="utf-8"))
        self.view["compares"].append(item("litert-lm~llama.cpp", "Both", runtimes=["litert-lm", "llama.cpp"]))
        for compare in ("all", "litert-lm~llama.cpp"):
            page = self.draw(compare=compare, open=["r1"])
            opened = {li.attrs["data-about"]: li.text for li in page.find("li", "data-about")}
            for rt in ("litert-lm", "llama.cpp"):
                td = page.places()["r1", rt]
                notes = self.view["rows"][0]["cells"][rt]["beside"]["newest"]
                for entry in notes:
                    if isinstance(entry, dict) and "short" in entry:
                        present = compare == "all" or not entry["text"].startswith("MLX: ")
                        for text in (td.attrs["title"], opened["r1 " + rt]):
                            self.assertEqual(entry["text"] in text, present)
                            self.assertNotIn(entry["short"], text)
                        self.assertNotIn(entry["text"], td.text)
            self.assert_stars(page, [("r1", rt, "decode_tps") for rt in
                                     (["litert-lm", "llama.cpp", "mlx"] if compare == "all" else ["litert-lm", "llama.cpp"])])

    def test_a_name_has_borders_in_every_script(self):
        """The label of a runtime inside a longer word names nobody, whatever script the letter before or behind it is of."""
        self.view = json.loads((HERE / "samples/39-two-compared.json").read_text(encoding="utf-8"))
        cell = self.view["rows"][0]["cells"]["litert-lm"]
        cell["beside"]["newest"] = [{"text": text, "measure": "decode_tps", "head": True} for text in ("éMLX settings", "MLXé settings", "MLX２ settings", "xMLX settings", "MLX settings")]
        page = self.draw(compare="litert-lm~llama.cpp", open=["r1"])
        title = page.places()["r1", "litert-lm"].attrs["title"]
        about, = page.find("li", "data-about")
        for text in (title, about.text):
            self.assertEqual(text.split(" · ")[-4:],
                             ["éMLX settings", "MLXé settings", "MLX２ settings", "xMLX settings"])
            self.assertNotIn("MLX settings", text.split(" · "))

    def test_a_word_that_names_a_third_runtime_is_left_out_of_a_comparison(self):
        """Wherever the name stands in the word; the first runtime that a word names is the one that it speaks of."""
        self.view = json.loads((HERE / "samples/30-distance.json").read_text(encoding="utf-8"))
        self.view["runtimes"].append(item("litert", "LiteRT"))
        self.view["compares"].append(item("litert-lm~llama.cpp", "LiteRT-LM and llama.cpp", runtimes=["litert-lm", "llama.cpp"]))
        better, away = "not compared with a better one: llama.cpp 108", "a faster one is not shown: MLX py 0.32.5, 470 on 2026-12-20"
        recipe, plain = "another public form of llama.cpp was measured here, up to 1.2 times as fast (the maker's MLX recipe)", "context 8,192"
        own = "LiteRT-LM reads one repeated token, llama.cpp a text"
        self.view["rows"][0]["cells"]["litert-lm"]["beside"] = {"newest": [better, away, recipe, plain, own]}
        title = lambda **state: next(td for td in self.draw(**state).find("td", "data-row") if (td.attrs["data-row"], td.attrs["data-runtime"]) == ("r1", "litert-lm")).attrs["title"]
        for state, there in (({}, [better, away, recipe, plain, own]), ({"compare": "litert-lm~mlx"}, [away, plain, own]), ({"compare": "litert-lm~llama.cpp"}, [better, recipe, plain, own])):
            with self.subTest(state=state):
                self.assertTrue(title(**state).endswith(" · ".join(["", *there])), title(**state))
                self.assertEqual([text in title(**state) for text in (better, away, recipe, plain, own)], [text in there for text in (better, away, recipe, plain, own)])
                about, = [li for li in self.draw(open=["r1"], **state).find("li", "data-about") if li.attrs["data-about"] == "r1 litert-lm"]
                self.assertEqual([text in about.text for text in (better, away, recipe)], [text in there for text in (better, away, recipe)])

    def test_words_of_one_comparison_alone(self):
        self.view = json.loads((HERE / "samples/30-distance.json").read_text(encoding="utf-8"))
        self.view["compares"].append(item("litert-lm~llama.cpp", "LiteRT-LM and llama.cpp", runtimes=["litert-lm", "llama.cpp"]))
        cell = self.view["rows"][0]["cells"]["mlx"]
        cell["beside"] = {"newest": [{"text": "answers right: 126 of 300; llama.cpp: 167 of 300", "measure": "decode_tps", "head": True}]}
        cell["beside_in"] = {"litert-lm~mlx": {"newest": [{"text": "answers right: 126 of 300; LiteRT-LM: 152 of 300", "measure": "decode_tps", "head": True}]}}
        for state, note in [({}, "answers right: 126 of 300; llama.cpp: 167 of 300"),
                            ({"compare": "litert-lm~mlx"}, "answers right: 126 of 300; LiteRT-LM: 152 of 300"),
                            ({"compare": "litert-lm~mlx", "measure": "ttft_ms"}, None),
                            ({"compare": "litert-lm~llama.cpp"}, None)]:
            page = self.draw(open=["r1"], **state)
            self.assert_stars(page, [("r1", "mlx", "decode_tps")] if note else [])
            self.assertEqual([li.text for li in page.find("li", "data-about")], ["MLX · " + note] if note else [])
            if ("r1", "mlx") in page.places():
                title = page.places()["r1", "mlx"].attrs["title"]
                self.assertEqual(title.split(" · ")[2:], [note] if note else [])

    def assert_common(self, page, lines):
        self.assertEqual([p.text for p in page.find("p", "data-common")], lines)
        stars = page.find("p", "data-stars")
        if lines or stars:
            said, = page.find("div", "data-said")
            self.assertEqual(said.elements, stars + page.find("p", "data-common"))
        else:
            self.assertFalse(page.find("div", "data-said"))

    def test_letter_without_holds_is_never_common(self):
        self.view = grid(6)
        self.view["compares"] = [item("all", "All"), item("az", "Both", runtimes=["a", "z"])]
        first = self.view["rows"][0]
        first["cells"]["z"]["best"] = {"now": ["speed"]}
        first["gap"] = {"all": {"now": {"speed": dict(pct=-100 / 101, to=1)}}}
        first["cells"]["z"]["beside"]["now"] = [dict(text="limit", measure="speed", holds=["speed"])]
        before = self.draw(sort="z")
        bits = "60% 2 bit, 37% 4 bit, 2% 8 bit"
        for row in self.view["rows"]:
            row["cells"]["z"]["beside"]["now"].extend([dict(text=bits, head=True, letter=True), "shared"])
        first["cells"]["a"]["beside"]["now"] = [dict(text="other <file>", measure="time", head=True, letter=True)]
        page = self.draw(sort="z")
        self.assertEqual([p.text for p in page.find("p", "data-mark")], ["a limit", "b " + bits, "c other <file>"])
        self.assertEqual([p.text for p in page.find("p", "data-common")], ["Zulu: shared (12 of 12 numbers)"])
        self.assertFalse(page.find("button", "data-star"))
        for key, td in page.values().items():
            row, rt, measure = key
            if rt == "z":
                self.assertIn(bits, td.attrs["title"])
                expected = ["a,b" if row == "0" and measure == "speed" else "b"]
            else:
                expected = ["c"] if row == "0" and measure == "time" else []
            self.assertEqual([s.text for s in td.find("sup")], expected, key)
        self.assertEqual(page.lines(), before.lines())
        self.assertEqual(page.values()["0", "z", "speed"].elements[0].elements[0].attrs["class"], "n best")
        self.assertTrue(before.find("td", "data-to"))
        self.assertEqual([td.text for td in page.find("td", "data-gap")], [td.text for td in before.find("td", "data-gap")])

    def test_labels_that_a_word_rests_on(self):
        """The labels stand behind the word, as they are written: below the table every label once, in the title and in Details those of the number."""
        self.view = grid(6)
        said, sign = "as labelled", '4-bit "QAT" <b>'
        for i, row in enumerate(self.view["rows"]):
            row["cells"]["z"]["beside"]["now"] = [dict(text=said, head=True, letter=True, labels=["Q4_K_M", sign] if i % 2 else [sign])]
        first = self.view["rows"][0]
        first["cells"]["a"]["beside"]["now"] = [dict(text="Zulu: " + said, head=True, letter=True, labels=["Q4_0"])]
        page = self.draw(open=["0"])
        self.assertEqual([p.text for p in page.find("p", "data-mark")], [f'a {said}: "{sign}" / "Q4_0" / "Q4_K_M"'])
        self.assertFalse(page.find("button", "data-star"))
        self.assertIn(f'{said}: "{sign}"', page.values()["0", "z", "speed"].attrs["title"])
        self.assertNotIn("Q4_K_M", page.values()["0", "z", "speed"].attrs["title"])
        self.assertIn(f'{said}: "Q4_K_M" / "{sign}"', page.values()["1", "z", "speed"].attrs["title"])
        self.assertTrue(any(f'{said}: "{sign}"' in li.text for li in page.find("li", "data-about")), [li.text for li in page.find("li", "data-about")])
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                for entry in cell.get("beside", {}).get("now", []):
                    if isinstance(entry, dict):
                        entry.pop("labels", None)
        self.assertEqual([p.text for p in self.draw().find("p", "data-mark")], ["a " + said])

    def test_labels_of_two_numbers_at_one_place(self):
        """Another runtime's word stays at the number that carries it where that runtime has none; the number's own word and labels stay beside it. The labels come in the order of the numbers they stand at."""
        self.view = grid(3)
        said, rows = "as labelled", self.view["rows"]
        def word(text, *labels):
            return dict(text=text, head=True, letter=True, labels=list(labels))
        del rows[0]["cells"]["z"]
        self.view["numbers"].pop("0")
        rows[0]["cells"]["a"]["beside"]["now"] = [word(said, "own"), word("Zulu: " + said, "other")]
        rows[1]["cells"]["z"]["beside"]["now"] = [word(said, "first"), word("Able: " + said, "last")]
        rows[1]["cells"]["a"]["beside"]["now"] = [word(said, "middle")]
        page = self.draw()
        self.assertEqual([p.text for p in page.find("p", "data-mark")], [f'a {said}: "own" / "first" / "last" / "middle"', f'b Zulu: {said}: "other"'])
        self.assertEqual([s.text for s in page.values()["0", "a", "speed"].find("sup")], ["a,b"])

    def test_common_thresholds(self):
        for count, total, common in [(5, 5, False), (5, 6, False), (5, 9, False), (6, 6, True),
                                     (6, 11, True), (6, 12, False), (6, 13, False)]:
            with self.subTest(count=count, total=total):
                self.view = grid(total)
                for i, row in enumerate(self.view["rows"]):
                    del row["cells"]["a"]
                    del self.view["numbers"][str(2 * i + 1)]
                    if i < count:
                        row["cells"]["z"]["beside"]["now"] = ["estimate"]
                page = self.draw(measure="speed")
                self.assert_common(page, [f"estimate ({count} of {total} numbers)"] if common else [])
                self.assert_stars(page, [] if common else [(str(i), "z", "speed") for i in range(count)])

    def test_a_word_with_a_number_that_holds_elsewhere_is_never_common(self):
        self.view = grid(6)
        stars = lambda page: sorted((b.attrs["data-star"], at[1:]) for at, place in page.values().items() for b in place.find("button", "data-star"))
        for text in ("amount: 2", "amount: {}"):          # a letter in one column; in the other one a star, whether the lines name one number or each its own
            for row in self.view["rows"]:
                row["cells"]["z"]["beside"]["now"] = [dict(text=text.format(row["id"]), holds=["time"])]
            page = self.draw()
            self.assertEqual([p.text for p in page.find("p", "data-common")], [])
            self.assertEqual(stars(page), [(str(i), ("z", "speed")) for i in range(6)])
        for row in self.view["rows"]:
            row["cells"]["z"]["beside"]["now"] = ["amount: 2"]          # nothing held anywhere: said once
        page = self.draw()
        self.assertEqual([p.text for p in page.find("p", "data-common")], ["Zulu: amount: 2 (12 of 12 numbers)"])
        self.assertEqual(stars(page), [])

    def test_common_for_table_before_columns(self):
        self.view = grid(6)
        for i, row in enumerate(self.view["rows"]):
            row["cells"]["z"]["beside"]["now"] = ["shared"]
            if not i:
                row["cells"]["a"]["beside"]["now"] = [dict(text="shared", measure="speed"), "local"]
        page = self.draw()
        self.assert_common(page, ["shared (13 of 24 numbers)"])
        self.assert_stars(page, [("0", "a", "speed"), ("0", "a", "time")])
        self.assertEqual(page.values()["0", "a", "speed"].attrs["title"], "main · Dec 27 · shared · local")
        self.assertEqual(page.values()["2", "z", "time"].attrs["title"], "main · Dec 27 · shared")
        self.assertEqual(page.text.count("shared"), 1)
        self.assert_common(self.draw(measure="speed"), ["shared (7 of 12 numbers)"])

    def test_common_for_runtime_and_measure(self):
        self.view = grid(10)
        for i, row in enumerate(self.view["rows"]):
            notes = row["cells"]["z"]["beside"]["now"]
            if i < 6:
                notes.extend(["estimate", dict(measure="time", text="cold clock")])
            if i == 6:
                notes.append(dict(measure="speed", text="estimate"))
            if i < 5:
                notes.append(dict(measure="speed", text="cold clock"))
            if i == 9:
                row["cells"]["a"]["beside"]["now"] = ["estimate"]
        page = self.draw()
        self.assert_common(page, ["Zulu: estimate (13 of 20 numbers)", "Zulu, time: cold clock (6 of 10 numbers)"])
        self.assert_stars(page, [(str(i), "z", "speed") for i in range(5)] +
                          [("9", "a", "speed"), ("9", "a", "time")])
        page = self.draw(measure="time")
        self.assert_common(page, ["Zulu: estimate (6 of 10 numbers)", "Zulu: cold clock (6 of 10 numbers)"])
        self.assert_stars(page, [("9", "a", "time")])

    def test_common_in_only_one_measure(self):
        for count, total, common in [(5, 6, False), (6, 11, True), (6, 12, False), (6, 13, False)]:
            with self.subTest(count=count, total=total):
                self.view = grid(total)
                for row in self.view["rows"][:count]:
                    row["cells"]["a"]["beside"]["now"] = [dict(measure="speed", text="estimate")]
                page = self.draw()
                self.assert_common(page, ["Able, speed: estimate (6 of 11 numbers)"] if common else [])
                self.assert_stars(page, [] if common else [(str(i), "a", "speed") for i in range(count)])

    def test_common_skips_empty_columns_and_dashes(self):
        self.view = grid(12)
        for i, row in enumerate(self.view["rows"]):
            cell = row["cells"]["z"]
            if i < 6:
                cell["beside"]["now"] = ["estimate"]
            del cell["show"]["now"]["time"]
            if i == 11:
                del cell["show"]["now"]["speed"]
            cell["why"] = {"*": "Skipped."}
        page = self.draw()
        self.assert_common(page, ["Zulu: estimate (6 of 11 numbers)"])
        self.assert_stars(page, [])

    def test_common_short_forms_at_the_named_runtime(self):
        self.view = grid(6)
        for i, row in enumerate(self.view["rows"]):
            row["cells"]["z"]["beside"]["now"] = [
                dict(text=f"Able: ran with {i + 2} threads", head=True, short="Able: threaded")]
            row["cells"]["a"]["beside"]["now"] = ["threaded", dict(text="private", details=True)]
        page = self.draw(measure="speed", open=["0"])
        self.assert_common(page, ["Able: threaded (6 of 6 numbers)"])
        self.assert_stars(page, [])
        self.assertEqual(page.places()["0", "z"].attrs["title"], "main · Dec 27 · Able: ran with 2 threads")
        self.assertEqual([li.text for li in page.find("li", "data-about")],
                         ["Zulu · Able: ran with 2 threads", "Able · threaded · private"])
        for row in self.view["rows"]:
            row["cells"]["a"] = dict(all=row["cells"]["a"]["all"], why={"*": "Skipped."})
        page = self.draw(measure="speed")
        self.assert_common(page, ["Able: threaded (6 of 6 numbers)"])
        self.assert_stars(page, [])

    def test_details_alone_and_no_words(self):
        self.view = grid(6)
        for row in self.view["rows"]:
            row["cells"]["z"]["beside"]["now"] = [dict(text="private", details=True)]
        page = self.draw()
        self.assert_stars(page, [])
        self.assert_common(page, [])
        self.assertNotIn("private", page.text)
        self.assertEqual(page.values()["0", "z", "time"].attrs["title"], "main · Dec 27 · private")
        self.assertIn("Zulu · private", self.draw(open=["0"]).text)
        self.view = fixture()
        page = self.draw()
        self.assert_stars(page, [])
        self.assert_common(page, [])

    def test_a_note_of_some_tables(self):
        self.view = json.loads((HERE / "samples/33-table-note.json").read_text(encoding="utf-8"))
        note = self.view["notes"][1]
        page = self.draw()
        table, = page.find("table", "data-part")
        body, = table.find("tbody")
        self.assertTrue(body.lines())
        paragraph, = page.find("p", "data-note")
        self.assertEqual((paragraph.attrs, paragraph.text), ({"data-note": "1"}, note["text"]))
        self.assertNotIn(note["text"], table.text)
        self.assertEqual([h.text for h in page.find("footer")[0].find("h2")], ["How it was measured"])
        self.assertEqual(page.text.count(note["text"]), 1)
        self.assertNotIn(note["title"], page.text)
        self.assertFalse(self.draw(find="nothing like this").find("p", "data-note"))
        for kind, one_day, there in (("iPhone", False, True), ("Mac", False, False), (None, False, False), ("Android", True, False)):
            self.view["machines"][0].update(kind=kind)
            self.view["views"][0].update(one_day=one_day)
            self.assertEqual(note["text"] in self.draw().text, there, (kind, one_day))
        here = self.view["machines"][0]["id"]
        for table, there in ((dict(machine=[here]), (True, True)), (dict(machine=["other", here], one_day=True), (False, True)),
                             (dict(machine=["other"]), (False, False)), (dict(machine=[here], kind=["Mac"]), (False, False)), (dict(machine=[here], kind=["iPhone"]), (True, True))):
            note["table"] = table
            for one_day in (False, True):
                self.view["machines"][0].update(kind="iPhone")
                self.view["views"][0].update(one_day=one_day)
                self.assertEqual([p.text for p in self.draw().find("p", "data-note")], [note["text"]] * there[one_day], (table, one_day))

    def test_a_note_can_lead_somewhere(self):
        self.view = json.loads((HERE / "samples/29-unlisted-runtime.json").read_text(encoding="utf-8"))
        result = self.draw()
        foot = result.find("footer")[0]
        self.assertEqual([(a.attrs["href"], a.text) for a in foot.find("a")], [("https://example.com/records", "All records")])
        self.assertEqual([h.text for h in foot.find("h2")], ["All records", "How it was measured"])
        self.assertIn("41", result.find("tbody")[0].text)
        self.assertIn("1 of 1 runtimes", result.text)
        self.assertEqual([b.attrs["title"] for b in result.find("button", "data-sort")], ["MLX · Sort best first", "new-engine · not compared · Sort best first"])

    def test_complete_state(self):
        self.view = overview()
        state = dict(machine="box", processor="unit", task="test", measure="both", view="peak",
                     compare="az", find="U • +&=", sort="a", by="time", open=["z", "v"],
                     others=True, changes=True, left=True)
        address, restored, first, unknown, initial = node(self.view, """
            const q = p.address(view, state);
            return [q, p.readAddress(view, q), p.address(view, {sort:"z", by:"speed"}),
                p.readAddress(view, "#sort=nobody&by=time&others=no"), p.readAddress(view, "")];
        """, **state)
        # A runtime whose numbers all stand on folded lines keeps the sort until they are shown.
        self.assertEqual(node(self.view, 'const s = p.readAddress(view, "#sort=off&by=time"); return [s.sort, s.by];'), ["off", "time"])
        self.assertEqual(restored, dict(state, colour=False))
        self.assertEqual(parse_qs(address[1:]), dict(machine=["box"], processor=["unit"], view=["peak"],
                         compare=["az"], find=[state["find"]], sort=["a"], by=["time"], open=["z,v"],
                         others=["1"], changes=["1"], left=["1"]))
        self.assertEqual(first, "#sort=z")
        self.assertEqual(unknown, initial)
        self.assertEqual(initial, dict(machine="*", processor="*", task="test", measure="both", view="now",
                                      compare="whole", find="", sort="", by="", open=[],
                                      others=False, colour=False, changes=False, left=False))

    def test_reason_fold_redraw(self):
        self.view["left_out"] = [dict(what="One", why="Stopped", model="first", launches=5),
                                 dict(what="Two", why="Retry", launches=3),
                                 dict(what="Three", why="Stopped")]
        # A filter changes the leading reason and which item first names it.
        result = node(self.view, r"""
            const events={}, listen=(key,fn)=>{events[key]=fn;};
            const location=new URL("file:///results/index.html#left=1");
            let folds=[];
            const main={
              set innerHTML(html) {
                folds=Array.from(html.matchAll(/<details data-why="\d+">.*?<li data-left="(\d+)">/g),
                  ([,left])=>({left,hasAttribute:k=>k==="data-why",querySelector:()=>({dataset:{left}})}));
              },
              addEventListener:listen, querySelector:()=>({}), querySelectorAll:q=>q==="details"?folds:[]
            };
            const document={documentElement:{dataset:{}},querySelector:()=>main,
              getElementById:id=>({textContent:JSON.stringify({view: carried, words}[id])})};
            require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"),
              {document,window:{addEventListener:listen},location,URL,URLSearchParams});
            folds[0].open=true;
            location.hash="#left=1&find=Alpha";
            events.hashchange();
            return folds.map(f=>[f.left,f.open]);
        """)
        self.assertEqual(result, [["1", False], ["2", True]])

    def test_words_exist(self):
        source = (HERE / "page.js").read_text(encoding="utf-8")
        # Local arrays and maps called words have methods, the dictionary has only data.
        keys = set(re.findall(r"\bwords\.([a-zA-Z]+)\b(?!\s*\()", source))
        keys.update(["machine", "processor", "task", "measure", "view", "compare", "slower", "faster"])
        self.assertFalse(keys - WORDS.keys())
        self.assertEqual(len(WORDS["months"]), 12)
        self.assertTrue({"session", "program", "unit", "system", "sources", "known"} <= WORDS["fields"].keys())

    def test_source_has_no_fixed_names(self):
        banned = ("LiteRT|llama|MLX|Core AI|ExecuTorch|ONNX|Qwen|Gemma|LFM|MiniCPM|Phi|"
                  "iPhone|Pixel|Galaxy|Mac|Windows|GPU|NPU|CPU|4 bit|8 bit|GGUF|INT4|FP16|safetensors").split("|")
        for name in ASSETS:
            data = (HERE / name).read_text(encoding="utf-8").casefold()
            if name == "words.json":  # One sentence tells what the repeated runs of these records showed.
                data = data.replace(WORDS["aboutColour"].casefold(), "")
            for word in banned:
                self.assertIsNone(re.search(rf"(?<![a-z]){re.escape(word.casefold())}(?![a-z])", data), f"{word} in {name}")


class ComparedTests(unittest.TestCase):
    def setUp(self):
        self.view = overview()
        self.view["machines"][1]["label"] = 'Box <&" one>'
        self.count = dict(of=7, worse=1, better=0, little=2, open=0, apart=3, alone=1, older=1234)
        self.first = dict(runtime="z", release="rev-0", machines=["idle", "box"], measures={"speed": self.count})
        self.other = dict(self.first, release="rev-1", machines=["alt"],
                          measures={"time": dict(self.count, older=0)})
        self.view["compared"] = [self.first, self.other]

    def draw(self, **state):
        return Parser(node(self.view, "return p.draw(view, state, words);", **state)).root

    def test_first_per_runtime_and_program_in_list_order(self):
        self.first["program"] = self.other["program"] = "one"
        self.view["compared"] = [dict(self.first, runtime="a"), self.first, self.other,
                                 dict(self.first, program="two", release="next"),
                                 dict(self.other, program="two", release="last")]
        self.view["numbers"]["0"]["label"] = "Newest"
        page = self.draw(compare="two", view="peak", measure="time", find="absent")
        main, more = page.find("table", "data-compared")
        self.assertEqual([th.text.removesuffix('Idle, Box <&" one>') for th in main.find("tbody")[0].find("th")],
                         ["Zulu Newest", "Zulu next (two)", "Able rev-0 (one)"])
        self.assertEqual([th.text for th in more.find("tbody")[0].find("th")],
                         ["Zulu rev-1Other", "Zulu last (two)Other"])
        self.assertEqual([m.text for m in more.find("small", "data-on")], ["Other", "Other"])
        fold, = page.find("details", "data-compared-more")
        self.assertNotIn("open", fold.attrs)
        self.assertEqual(fold.find("summary")[0].text, "2 more, on machines whose newest release is an older one")
        self.assertEqual(fold.find("table"), [more])

    def test_same_release_in_two_orders(self):
        self.view["runtimes"][0]["counted_apart"] = ["other"]
        self.view["numbers"]["0"].update(program="cli", label="Shared")
        self.view["numbers"]["1"].update(program="other", release="rev-0", label="Separate", began="2026-12-10")
        self.view["compared"] = [self.first, dict(self.first, program="other")]
        self.view["unordered"] = [dict(runtime="z", program="other", numbers=1, of=2)]
        page = self.draw(machine="box", changes=True)
        table, = page.find("table", "data-compared")
        heads = table.find("tbody")[0].find("th")
        self.assertIn("Sharedfirst measured Dec 27", heads[0].text)
        self.assertIn("Separatefirst measured Dec 10", heads[1].text)
        self.assertIn("1 of 2 numbers of Zulu (other)", page.text)

    def test_program_names_disambiguate_releases_across_machines(self):
        self.first["program"] = "A"
        self.other["program"] = "B"
        self.view["numbers"]["0"]["label"] = self.view["numbers"]["1"]["label"] = "Shared"
        table, = self.draw(machine="alt").find("table", "data-compared")
        head, = table.find("tbody")[0].find("th")
        self.assertEqual(head.text, "Zulu Shared (B)Other")

    def test_no_fold_without_extra_releases(self):
        self.view["compared"] = [self.first]
        page = self.draw()
        self.assertEqual(len(page.find("small", "data-on")), 1)
        self.assertFalse(page.find("details", "data-compared-more"))
        self.assertIn(WORDS["newReleasesAbout"], page.text)

    def test_five_whole_machine_labels_below_the_release(self):
        self.view["machines"].extend([item("long", "L" * 150), item("last", "Last")])
        self.first["machines"] = [m["id"] for m in self.view["machines"]]
        self.view["compared"] = [self.first]
        for state in ({}, dict(machine="box")):
            page = self.draw(**state)
            table, = page.find("table", "data-compared")
            head, = table.find("tbody")[0].find("th")
            on, = head.find("small", "data-on")
            self.assertIs(head.children[-1], on)
            self.assertEqual(on.text, 'Idle, Box <&" one>, Other, ' + "L" * 150 + ', Last')

    def test_long_names_wrap_within_fixed_columns(self):
        css = (HERE / "page.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"body \{[^}]*overflow-wrap: anywhere")
        self.assertRegex(css, r"table \{[^}]*table-layout: fixed")
        self.assertIn(".compared table:has([data-on]) { width: 100%", css)
        self.assertIn(".compared table:has([data-on]) .rt span { white-space: normal", css)
        self.assertIn(".compared small { display: block", css)

    def test_selected_machine_keeps_all_names_and_totals(self):
        page = self.draw(machine="box")
        table, = page.find("table", "data-compared")
        self.assertFalse(page.find("details", "data-compared-more"))
        self.assertEqual([s.text for s in table.find("small", "data-on")], ['Idle, Box <&" one>'])
        self.assertEqual(table.find("td")[0].text,
                         "3 of 7 compared: 1 slower, 0 faster, 2 about the same"
                         "Not compared: 3 measured in another way or with another file, 1 with no older number. 1,234 more still with an older release.")
        self.assertNotIn("title", table.find("td")[0].attrs)

    def test_selected_machine_explanation(self):
        page = self.draw(machine="alt")
        self.assertIn("The newest release that the tables show for this machine. The counts are for all the machines that its line names. "
                      "A number is compared where an older release ran the same file here, measured in the same way.", page.text)
        self.assertNotIn(WORDS["newReleasesAbout"], page.text)

    def test_selected_machine_brings_its_release_out_of_the_fold(self):
        page = self.draw(machine="alt")
        table, = page.find("table", "data-compared")
        self.assertFalse(page.find("details", "data-compared-more"))
        self.assertEqual([th.text for th in table.find("tbody")[0].find("th")], ["Zulu rev-1first measured Jan 2, 2025Other"])
        self.assertEqual([td.text for td in table.find("td")], ["—", "3 of 7 compared: 1 slower, 0 faster, 2 about the same"
                                                                 "Not compared: 3 measured in another way or with another file, 1 with no older number."])

    def test_no_matching_release_hides_the_section(self):
        self.view["compared"] = [self.first]
        page = self.draw(machine="alt")
        self.assertFalse(page.find("table", "data-compared"))
        self.assertNotIn(WORDS["newReleases"], page.text)

    def test_the_head_says_when_green_ends(self):
        def head():
            return [(th.attrs["data-group"], small.text)
                    for th in self.draw(measure="both").find("th", "data-group")
                    for small in th.find("small", "data-width")]

        self.assertEqual(head(), [])
        place = dict(machine="box", processor="unit", task="test")
        speed = dict(place, measure="speed")
        self.view["widths"] = [speed, dict(place, measure="time", percent=2.5)]
        for percent, distance in [(5, "4.8"), (10, "9.1"), (15, "13"), (20, "17"),
                                  (25, "20"), (30, "23"), (80, "44"), (2.5, "2.4")]:
            with self.subTest(percent=percent):
                speed["percent"] = percent
                self.assertEqual(head(), [("speed", f"green to about {distance}% behind the best"),
                                          ("time", f"green to about 2.4% behind the best")])
        self.view["measures"][0]["between"] = False
        self.assertEqual(head(), [("time", f"green to about 2.4% behind the best")])
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                cell.pop("best", None), cell.pop("best_in", None)
        self.assertEqual(head(), [])

    def test_what_looks_worse_and_is_not_settled(self):
        """After the changes that are settled, those with another file or setting: counted by themselves, each with what changed, and each a way to its line."""
        self.view = extended()
        plain = [b.text for b in self.draw(changes=True).find("button", "data-change")]
        entry = {k: v for k, v in self.view["changes"][0].items() if k not in ("in_turns", "word")}
        entry.update(way="slower", percent=8, from_value=50, to_value=46, clock="engine")
        self.view["unsettled"] = [dict(entry, changed="file"), dict(entry, changed="settings", shown=False)]
        spec = importlib.util.spec_from_file_location("contract_of_the_page", HERE / "contract.py")
        contract = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(contract)
        before = {k: v for k, v in self.view.items() if k != "unsettled"}
        self.assertEqual(contract.faults(self.view), contract.faults(before))
        self.assertIn("Able: 1 better, 2 worse, not settled", self.draw().text)
        lines = self.draw(changes=True).find("button", "data-change")
        self.assertEqual([b.text for b in lines[:len(plain)]], plain)
        self.assertEqual([b.attrs["data-change"] for b in lines[len(plain):]], [str(len(self.view["changes"]) + i) for i in range(2)])
        self.assertTrue(lines[-2].text.endswith("slower · not settled: the file changed too"), lines[-2].text)
        self.assertTrue(lines[-1].text.endswith(WORDS["notShown"] + " · not settled: a setting changed too"), lines[-1].text)
        self.view["unsettled"][1].update(changed="unsure")
        self.assertEqual(contract.faults(self.view), contract.faults(before))
        self.assertTrue(self.draw(changes=True).find("button", "data-change")[-1].text.endswith(" · not settled: the records do not say whether the file is the same"))
        self.view["unsettled"][0].update(changed=None, in_turns=False)          # nothing changed but the release, and too little was measured
        self.assertTrue(self.draw(changes=True).find("button", "data-change")[-2].text.endswith("slower · not settled"))
        self.assertEqual(contract.faults(self.view), contract.faults(before))
        self.view["unsettled"][0]["changed"] = "weather"
        self.assertTrue(any("unsettled[0].changed" in fault for fault in contract.faults(self.view)))
        view = dict(overview(), compared=[dict(self.first, measures={"speed": dict(self.count, again=4)})])          # of 3 that were measured in another way
        self.assertTrue(any("again: expected a whole number" in fault for fault in contract.faults(view)), contract.faults(view))

    def test_since_when_a_release_is_measured(self):
        """Beside a release the day of its first number here, of its own program alone; without a day nothing is said."""
        self.view["compared"] = [self.first]
        said = lambda: [s.text for s in self.draw().find("small", "data-since")]
        mine = [n for n in self.view["numbers"].values() if (n["runtime"], n["release"]) == ("z", "rev-0")]
        self.assertTrue(mine)
        for number in mine:
            number["day"] = "2026-12-27"
        self.view["numbers"]["990"] = dict(mine[0], day="2026-12-20", program="other")
        self.view["numbers"]["991"] = dict(mine[0], day="2026-12-24", program="this")
        self.assertEqual(said(), ["first measured Dec 20"])
        self.view["numbers"]["990"]["began"] = "2026-12-21"
        self.assertEqual(said(), ["first measured Dec 21"])
        self.first["program"] = "this"
        self.assertEqual(said(), ["first measured Dec 24"])
        self.first["program"] = "nobody"
        self.assertEqual(said(), [])

    def test_unsettled_ones_stand_beside_those_not_compared(self):
        self.count.update(again=2)
        self.view["compared"] = [self.first]
        said = self.draw().find("table", "data-compared")[0].find("td")[0].text
        self.assertIn("3 measured in another way or with another file (2 of them more than 5% slower, not settled), 1 with no older number.", said)

    def test_an_empty_part_is_not_said(self):
        """Of what was not compared only the parts that there are: "0 measured in another way" says nothing."""
        self.view["compared"] = [self.first]
        said = lambda: self.draw().find("table", "data-compared")[0].find("td")[0].find("small")[0].text
        for apart, alone, again, expected in ((0, 4, None, "Not compared: 4 with no older number."), (4, 0, None, "Not compared: 4 measured in another way or with another file."),
                                              (4, 0, 2, "Not compared: 4 measured in another way or with another file (2 of them more than 5% slower, not settled).")):
            self.count.update(apart=apart, alone=alone, **({} if again is None else {"again": again}))
            with self.subTest(apart=apart, alone=alone, again=again):
                self.assertTrue(said().startswith(expected), said())
        self.count.update(of=3, apart=0, alone=0, again=0)
        self.assertNotIn("Not compared", self.draw().find("table", "data-compared")[0].find("td")[0].text)

    def test_unsettled_link_keeps_the_choice(self):
        self.count.update(again=2)
        self.view["measures"][0]["worse"] = "more <time>"
        state = dict(machine="box", view="peak", compare="az", find="a & b", open=["z"], changes=True, left=True)
        words = "2 of them more than 5% more <time>, not settled"
        page = self.draw(**state)          # a file without the list has nowhere to lead to: the words stand, the link does not
        self.assertFalse(page.find("a", "data-unsettled"))
        self.assertIn(f"({words})", page.text)
        self.view["unsettled"] = [dict(row="1", runtime="a", measure="speed", way="slower", percent=8, changed=None, **{"from": 1, "to": 2})]
        page = self.draw(**state)
        link, = page.find("a", "data-unsettled")
        self.assertEqual(link.text, words)
        self.assertEqual(link.attrs["href"], "#machine=box&processor=unit&view=peak&compare=az&find=a+%26+b&open=z&changes=all&left=1")
        self.count["again"] = 0
        self.assertFalse(self.draw().find("a", "data-unsettled"))

    def test_release_link_brings_the_list_into_view(self):
        self.count.update(again=2)
        result = node(self.view, MachineTests.screen + """
            visit("#find=Alpha");
            const calls=[];
            const first={focus(){calls.push("focus");},scrollIntoView(){calls.push("scroll");}};
            main.querySelector=q=>q===".changes button"?first:{};
            const target={closest:q=>q==="a[data-unsettled]"?target:null};
            function follow(ctrlKey){
                events.click({target,ctrlKey,preventDefault(){calls.push("follow");}});
            }
            follow(true);
            follow(false);
            follow(false);
            return [entries.map(e=>e.hash),calls,main.html];
        """)
        self.assertEqual(result[0], ["#find=Alpha&changes=all"])
        self.assertEqual(result[1], ["follow", "focus", "scroll"] * 2)
        self.assertEqual(len(Parser(result[2]).root.find("button", "data-change")), 4)

    def test_undecided_numbers_that_are_worse(self):
        self.view["compared"] = [self.first]
        self.count.update(of=18, open=11, open_worse=3, again=2)
        self.view["unsettled"] = [dict(row="1", runtime="a", measure="speed", way="slower", percent=8, changed=None, **{"from": 1, "to": 2})]
        cell, = self.draw().find("table", "data-compared")[0].find("td")
        self.assertIn("14 of 18 compared: 1 slower, 0 faster, 2 about the same, 11 undecided (3 of them more than 5% slower)", cell.text)
        link, = cell.find("a", "data-unsettled")
        self.assertEqual(link.text, "2 of them more than 5% slower, not settled")
        self.view["measures"][0]["worse"] = "more <memory>"
        cell, = self.draw().find("table", "data-compared")[0].find("td")
        self.assertIn("11 undecided (3 of them more than 5% more <memory>)", cell.text)
        self.count.update(open_worse=0)
        zero = self.draw().text
        self.assertNotIn("undecided (", zero)
        del self.count["open_worse"]
        self.assertEqual(self.draw().text, zero)

    def test_older_even_when_none_compared(self):
        self.count.update(of=0, worse=0, little=0, apart=0, alone=0)
        self.first["measures"]["time"] = dict(self.count, older=0)
        del self.other["measures"]["time"]["older"]
        main, more = self.draw().find("table", "data-compared")
        self.assertEqual([td.text for td in main.find("td")],
                         ["0 of 0 compared1,234 more still with an older release.", "0 of 0 compared"])
        self.assertNotIn("older release", more.text)

    def test_remember_open_and_closed_after_choices(self):
        states = node(self.view, """
            const events={}, listen=(key,fn)=>{events[key]=fn;}, location=new URL("file:///index.html");
            let fold;
            const main={addEventListener:listen, querySelector:()=>({}),
                set innerHTML(html) {
                    fold=html.includes("<details data-compared-more>") ?
                        {dataset:{comparedMore:""}, open:false, hasAttribute:()=>false, closest:()=>null} : null;
                },
                querySelectorAll:q=>q==="details" && fold ? [fold] : []
            };
            const document={documentElement:{dataset:{}},querySelector:()=>main,
                getElementById:id=>({textContent:JSON.stringify({view: carried, words}[id])})};
            require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"),
                {document,window:{addEventListener:listen},location,URL,URLSearchParams});
            function visit(hash){location.hash=hash; events.hashchange(); return fold?.open;}
            if (!fold) return [];
            fold.open=true;
            const states=[visit("#view=peak"), visit("#machine=box"), visit("")];
            fold.open=false;
            return [...states, visit("#measure=time")];
        """)
        self.assertEqual(states, [True, None, True, False])


class MachineTests(unittest.TestCase):
    def setUp(self):
        self.view = replaced()

    def draw(self, **state):
        return Parser(node(self.view, "return p.draw(view, state, words);", **state)).root

    def follow(self, notice):
        link, = notice.find("a", "data-place")
        state = node(self.view, "return p.readAddress(view, state.href);", href=link.attrs["href"])
        return state, self.draw(**state)

    def test_widths_only_measured_while_open(self):
        sizes = node(self.view, """
            const events={}, sizes=[];
            function listen(key,fn,capture) {
                if (key==="toggle" && !(capture===true || capture?.capture)) throw Error("toggle does not bubble");
                events[key]=fn;
            }
            const fold={dataset:{behind:"box"}, open:false};
            const closest=q=>q.includes("behind") ? fold : null;
            const style={setProperty(k,v){this[k]=v;}, removeProperty(k){delete this[k];}};
            const cell={cellIndex:1, style, offsetWidth:80, getBoundingClientRect(){return {width:this.offsetWidth};}, querySelector:q=>q===".m" ?
                {scrollWidth:38,clientWidth:24} : q===".v" ? {offsetWidth:44} : null};
            const first={}, second={};          // two lines, each with its distance
            let gaps=[];
            const table={dataset:{part:"box unit"}, style:{}, offsetWidth:400,
                querySelectorAll:q=>q==="col"?[{style:{}},{style:{}}]:gaps};
            const check=()=>{if(!fold.open) throw Error("measured inside a closed fold");};
            const box={closest, style, firstElementChild:table, offsetWidth:350, clientWidth:335,
                classList:{toggle(k,v){box[k]=v;}}, querySelectorAll(){check(); return [cell];}};
            const name={scrollWidth:50,clientWidth:48};
            const line={closest, classList:{add(){line.two=true;},remove(){check(); line.two=false;}},
                querySelectorAll(){check(); return [name];}};
            const main={addEventListener:listen,querySelector:()=>({}),querySelectorAll:q=>
                q==="details"?[fold]:q.startsWith(".scroll")?[box]:q==="[data-line]"?[line]:[]};
            const document={documentElement:{dataset:{}}, querySelector:()=>main,
                getElementById:id=>({textContent:JSON.stringify({view: carried, words}[id])})};
            require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"),
                {document,window:{addEventListener:listen},location:new URL("file:///index.html"),URLSearchParams});
            for (const width of [80,110]) {
                cell.offsetWidth=width; name.clientWidth=width-32;
                events.resize();
                fold.open=true; events.toggle({target:fold});
                sizes.push([box.narrow,box.tight,style["--marks"],table.style.minWidth,line.two]);
                fold.open=false; events.toggle({target:fold});
            }
            // A distance that is wider than the numbers gives what a column needs, 9 px here, before the table grows.
            cell.offsetWidth=80;
            for (const wide of [84,95]) {
                gaps=[{parentNode:first,offsetWidth:wide},{parentNode:second,offsetWidth:wide}];
                fold.open=true; events.toggle({target:fold});
                sizes.push(table.style.minWidth);
                fold.open=false; events.toggle({target:fold});
            }
            return sizes;
        """)
        self.assertEqual(sizes, [[True, True, "38px", "409px", True], [True, False, "38px", "", False], "405px", ""])

    # Replace the DOM on every render so that stale focus, scroll and fold state cannot pass.
    screen = r"""
        const events={}, listen=(key,fn)=>{events[key]=fn;}, location=new URL("file:///index.html");
        const entries=[];
        const history={state:null, pushState(state,name,url){
            location.hash=url;
            this.state=state;
            entries.push({hash:location.hash,state});
        }};
        const log=[], table={dataset:{part:"box unit"}};
        let fold, box, button, dataset={open:"1"};
        const main={addEventListener:listen,querySelector:()=>({}),
            set innerHTML(html) {
                this.html=html;
                const match=html.match(/<details data-behind="box"( open)?>/);
                fold=match && {dataset:{behind:"box"}, open:!!match[1]};
                box={firstElementChild:table,scrollLeft:0,scrollTop:0,closest:()=>null};
                const parent=dataset.open==="new"?null:fold;
                button={dataset, closest(q){return q==="button"?this:q.includes("behind")?parent:q==="[data-part]"?table:null;},
                    focus(){if(this!==button || parent?.open===false) throw Error("stale or hidden"); log.push(this.dataset);},
                    scrollIntoView(){}};
            },
            querySelectorAll(q){
                if (q==="details") return fold?[fold]:[];
                if (q===".scroll, .records") return box?[box]:[];
                if (q==="[data-part]") return [table];
                return q.startsWith("button") || q==="[data-open]"?[button]:[];
            }
        };
        const document={documentElement:{dataset:{}},querySelector:()=>main,
            getElementById:id=>({textContent:JSON.stringify({view: carried, words}[id])})};
        function load() {
            fold=box=null;
            require("vm").runInNewContext(require("fs").readFileSync("page.js","utf8"),
                {document,window:{addEventListener:listen},location,history,URLSearchParams});
        }
        load();
        function visit(hash){location.hash=hash; history.state=null; events.hashchange(); return fold?.open;}
        function traverse({hash,state}) {
            location.hash=hash;
            history.state=state;
            events.popstate({state});
            events.hashchange();
            return fold?.open;
        }
        function click(data){button.dataset=dataset=data; events.click({target:button});}
    """

    def test_explicit_and_default_fold_states_across_choices(self):
        states = node(self.view, self.screen + """
            const states=[fold.open, visit("#find=Model2"), visit("")];
            fold.open=true;
            states.push(visit("#machine=alt"), visit(""), visit("#find=Model2"));
            fold.open=false;
            states.push(visit("#find=Model3"),visit(""),visit("#open=2"));
            return states;
        """)
        self.assertEqual(states, [False, True, False, None, True, True, False, False, True])

    def test_history_reveals_only_drawn_targets_without_saving_a_choice(self):
        states = node(self.view, self.screen + """
            visit("#open=2");
            fold.open=false;
            const hidden=visit("#find=Model3&open=2");
            const shown=visit("#open=2");
            return [hidden, shown, visit(""), visit("#find=Model3")];
        """)
        self.assertEqual(states, [False, True, False, False])

    def test_history_keeps_a_machine_closed_with_details_still_drawn(self):
        self.view["views"].extend([item("day", "Same day"), item("fast", "Fastest")])
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                cell["show"].update(day=cell["show"]["now"], fast=cell["show"]["now"])
        states = node(self.view, self.screen + """
            fold.open=true;
            click({open:"1"});
            fold.open=false;
            events.toggle({target:fold});
            function select(value) {
                events.change({target:{name:"view",value,dataset:{},matches:()=>true,closest:()=>null,querySelector:()=>null}});
                return fold.open;
            }
            const choices=[select("day"),select("fast")];
            const [,day,fast]=entries;
            return [choices, day.hash, fast.hash, traverse(day), traverse(fast), visit("#open=1")];
        """)
        self.assertEqual(states, [[False, False], "#view=day&open=1", "#view=fast&open=1", False, False, True])

    def test_reload_reads_the_address_and_traversal_reads_the_entry(self):
        result = node(self.view, self.screen + """
            fold.open=true;
            click({open:"1"});
            click({sort:"z",by:"speed"});
            load();
            return [fold.open, traverse(entries[0]), traverse(entries[1])];
        """)
        self.assertEqual(result, [True, False, False])

    def test_controls_keep_focus_and_scroll_in_open_fold(self):
        self.view["rows"] += [dict(r, id="other-" + r["id"], task="t2") for r in self.view["rows"]]
        result = node(self.view, self.screen + """
            fold.open=true;
            box.scrollLeft=80; box.scrollTop=117;
            click({open:"1"}); click({sort:"z",by:"speed"}); click({task:"t2"});
            return [log,box.scrollLeft,box.scrollTop,fold.open];
        """)
        self.assertEqual(result, [[dict(open="1"), dict(sort="z", by="speed"), dict(task="t2")], 80, 117, True])

    def test_change_elsewhere_and_back(self):
        result = node(extended(), self.screen + """
            visit("#machine=box&processor=unit&compare=az&find=qwen");
            click({set:"changes:all"});
            const before=main.html;
            dataset={open:"extra"};
            events.click({target:{closest:()=>({dataset:{change:"1"},closest:()=>null})}});
            const after=main.html;
            traverse(entries[0]);
            const back=main.html===before;
            traverse(entries[1]);
            const forward=main.html===after;
            click({set:"changes:all"});
            click({set:"changes:1"});
            return [entries.map(e=>e.hash),back,forward,after];
        """)
        hashes, back, forward, after = result
        target = "#machine=alt&processor=u2&task=t2&open=extra"
        self.assertEqual(hashes, ["#machine=box&processor=unit&compare=az&find=qwen&changes=all",
                                  target + "&changes=all", target + "&changes=1", target])
        self.assertTrue(back and forward)
        self.assertEqual([r.attrs["data-details"] for r in Parser(after).root.find("tr", "data-details")], ["extra"])

    def test_click_unsettled_after_changes(self):
        view = extended()
        view["unsettled"] = [dict(view["changes"].pop(1), changed="file")]
        before, after = node(view, self.screen + """
            visit("#machine=box&changes=all");
            const before=main.html;
            dataset={open:"extra"};
            events.click({target:{closest:()=>({dataset:{change:"3"},closest:()=>null})}});
            return [before, main.html];
        """)
        lines = Parser(before).root.find("button", "data-change")
        self.assertEqual([b.attrs["data-change"] for b in lines], ["0", "1", "2", "3"])
        self.assertIn("not settled", lines[-1].text)
        details, = Parser(after).root.find("tr", "data-details")
        self.assertEqual(details.attrs["data-details"], "extra")

    def test_change_elsewhere_keeps_all_and_matching_filters(self):
        view = extended()
        view["rows"].append(dict(view["rows"][2], id="also", task="t2"))
        address = node(view, self.screen + """
            visit("#compare=two&find=al_pha&changes=all");
            dataset={open:"extra"};
            events.click({target:{closest:()=>({dataset:{change:"1"},closest:()=>null})}});
            return location.hash;
        """)
        self.assertEqual(address, "#task=t2&compare=two&find=al_pha&open=extra&changes=all")

    def test_change_reopens_a_closed_machine_before_focus(self):
        self.view["changes"] = [dict(row="2", runtime="z", measure="speed", way="faster", percent=1,
                                     **{"from": 4, "to": 4})]
        result = node(self.view, self.screen + """
            visit("#changes=1");
            dataset={open:"2"};
            events.click({target:{closest:q=>q==="button"?{dataset:{change:"0"},closest:()=>null}:null}});
            return [log, fold.open, location.hash];
        """)
        self.assertEqual(result, [[dict(open="2")], True, "#open=2&changes=1"])

    def test_history_reveals_only_the_row_a_change_jumped_to(self):
        self.view["changes"] = [dict(row=row, runtime="z", measure="speed", way="faster", percent=1,
                                     **{"from": n, "to": n}) for row, n in [("2", 4), ("new", 2)]]
        result = node(self.view, self.screen + """
            visit("#changes=1");
            function jump(i, open) {
                dataset={open};
                events.click({target:{closest:()=>({dataset:{change:i},closest:()=>null})}});
            }
            jump("0","2");
            fold.open=false;
            events.toggle({target:fold});
            jump("1","new");
            const [oldRow,newRow]=entries;
            return [fold.open, traverse(oldRow), traverse(newRow), traverse({hash:"#open=2",state:null})];
        """)
        self.assertEqual(result, [False, True, False, True])

    def test_long_list_escapes_names_and_reaches_every_model(self):
        page = self.draw()
        newer, old = page.find("table", "data-part")
        note, = newer.find("tfoot")[0].find("small", "data-not-yet")
        self.assertEqual(note.text, 'Not measured on this machine yet: Model <1 & "one" (A&B), '
                                    'Model 2, Model 3, Model 4, Model 5 and 3 more. See Old <&" box')
        self.assertIn('Model <1 & "one": A&B', note.attrs["title"])
        self.assertIn("Model 8: Zulu, A&B", note.attrs["title"])
        self.assertFalse(old.find("small", "data-not-yet"))
        self.assertNotIn("2", old.lines())
        state, there = self.follow(note)
        self.assertTrue(state["others"])
        self.assertEqual(set(there.lines()), set("12345678"))
        self.assertFalse(there.find("details", "data-behind"))

    def test_search_pair_and_sort_survive_the_way(self):
        query = dict(find='mOdel<1 &', compare="az", others=True, sort="a", measure="time")
        page = self.draw(**query)
        notice, = page.find("small", "data-not-yet")
        state, there = self.follow(notice)
        self.assertEqual({k: state[k] for k in query}, query)
        self.assertEqual(there.lines(), ["1"])
        self.assertEqual(notice.attrs["title"], 'Model <1 & "one": A&B')
        self.assertFalse(self.draw(find="model0").find("small", "data-not-yet"))
        self.assertFalse(self.draw(find="model3").find("small", "data-not-yet"))

    def test_missing_runtimes_named_even_when_measurement_hidden(self):
        for held in (False, True):
            with self.subTest(held=held):
                if held:
                    self.view["rows"][-1]["cells"]["z"] = dict(all=[2], why={"*": "Held."})
                page = self.draw(machine="alt", compare="az", find="one")
                self.assertFalse(page.lines())
                notice, = page.find("small", "data-not-yet")
                self.assertIn('Model <1 & "one" (A&B)', notice.text)

    def test_only_the_named_runtime_is_on_a_folded_condition(self):
        row = self.view["rows"][1]
        self.view["rows"].append(dict(row, id="hidden", condition="cold", cells={"a": row["cells"].pop("a")}))
        page = self.draw(find="one")
        notice, = page.find("small", "data-not-yet")
        state, there = self.follow(notice)
        self.assertTrue(state["others"])
        self.assertEqual(there.lines(), ["1", "hidden"])
        self.assertIn(("hidden", "a", "speed"), there.values())

    def test_link_checks_each_member_of_a_measure_group(self):
        row = self.view["rows"][1]
        hidden = row["cells"].pop("a")
        self.view["rows"].append(dict(row, id="hidden", condition="cold", cells={"a": hidden}))
        self.view["numbers"]["20"] = dict(self.view["numbers"]["3"], values={"time": dict(v=50)})
        row["cells"]["a"] = dict(all=[20], show={"now": dict(time=20)})

        def follow_group():
            notice, = self.draw(machine="alt", find="one").find("small", "data-not-yet")
            return self.follow(notice)

        state, there = follow_group()
        self.assertTrue(state["others"])
        self.assertEqual(there.values()["hidden", "a", "speed"].attrs["data-number"], "3")
        self.assertEqual(there.values()["1", "a", "time"].attrs["data-number"], "20")
        # A second time alone adds no missing measure.
        del hidden["show"]["now"]["speed"]
        self.assertFalse(follow_group()[0]["others"])

    def test_link_opens_only_for_a_chosen_measure(self):
        row = self.view["rows"][1]
        cell = row["cells"].pop("a")
        self.view["rows"].append(dict(row, id="hidden", condition="cold", cells={"a": cell}))
        row["cells"]["a"] = dict(all=[3], show={"now": dict(time=3)}, why={"*": "No speed."})
        notice, = self.draw(machine="alt", find="one", measure="speed").find("small", "data-not-yet")
        state, there = self.follow(notice)
        self.assertTrue(state["others"])
        self.assertEqual(there.values()["hidden", "a", "speed"].attrs["data-number"], "3")

        del row["cells"]["a"], cell["show"]["now"]["time"]
        cell["why"] = {"*": "No time."}
        notice, = self.draw(machine="alt", find="one", measure="time").find("small", "data-not-yet")
        self.assertFalse(self.follow(notice)[0]["others"])

    def test_pair_excludes_a_third_runtime_from_both_lists(self):
        data = self.view
        data["runtimes"].append(item("third", "Third"))
        row = data["rows"][1]
        row["cells"]["third"] = dict(all=[20], show={"now": dict(speed=20, time=20)})
        data["numbers"]["20"] = dict(data["numbers"]["2"], runtime="third")
        data["not_yet"][0]["views"]["now"]["1"].append("third")
        note, = self.draw(find="one").find("small", "data-not-yet")
        self.assertIn("A&B, Third", note.text)
        note, = self.draw(find="one", compare="az", others=True).find("small", "data-not-yet")
        self.assertNotIn("Third", note.text + note.attrs["title"])
        self.assertIn("A&B", note.text)

    def test_missing_cell_is_specific_to_its_processor(self):
        rows = self.view["rows"]
        rows.append(dict(rows[-1], processor="u2", id="second"))
        rows.append(dict(rows[1], machine="alt", processor="u2", id="measured", condition="cold"))
        page = self.draw(machine="alt", measure="speed", others=True)
        self.assertIn("data-yet", page.places()["new", "a"].attrs)
        self.assertNotIn("data-yet", page.places()["second", "a"].attrs)

    def test_cell_uses_every_view_but_notice_uses_the_choice(self):
        self.view["views"].append(item("later", "Later"))
        self.view["rows"][-1] = deepcopy(self.view["rows"][-1])
        for row in self.view["rows"]:
            for cell in row["cells"].values():
                if row["machine"] == "alt":
                    cell["show"]["later"] = cell["show"]["now"]
                else:
                    cell["why"] = {"later": "Not on this day."}
        page = self.draw(machine="alt", view="later", measure="speed")
        self.assertFalse(page.find("small", "data-not-yet"))
        cell = page.places()["new", "a"]
        self.assertIn("data-yet", cell.attrs)
        self.assertEqual((cell.text, cell.attrs["title"]), (WORDS["yet"], WORDS["notYet"]))

    def test_pair_with_no_joint_line_and_named_machine_without_table(self):
        page = self.draw(compare="az", find="model2")
        self.assertFalse(page.find("details", "data-behind"))
        self.assertEqual([el.attrs["data-apart"] for el in page.find("span", "data-apart")], ["box unit"])
        page = self.draw(machine="alt", compare="az", find="model2")
        status, = page.find("p", "role")
        notice, = page.find("small", "data-not-yet")
        self.assertLess(page.elements.index(status), page.elements.index(notice))
        state, there = self.follow(notice)
        self.assertEqual((state["compare"], state["others"], there.lines()), ("az", True, ["2"]))
        self.assertFalse(there.find("details", "data-behind"))

    def test_task_and_processor_with_no_newer_rows(self):
        entry = self.view["not_yet"][0]
        for row in self.view["rows"]:
            if row["machine"] == "box":
                row.update(task="t2", processor="u2")
        entry.update(task="t2", processor="u2")
        entry["views"]["now"]["1"] = ["z", "a"]
        page = self.draw(machine="alt", processor="u2", task="t2", compare="az", find="model2")
        self.assertFalse(page.find("table"))
        note, = page.find("small", "data-not-yet")
        state, there = self.follow(note)
        self.assertEqual([state[k] for k in ("machine", "processor", "task", "compare")], ["box", "u2", "t2", "az"])
        self.assertEqual(there.lines(), ["2"])
        page = self.draw(task="t2")
        fold, = page.find("details", "data-behind")
        self.assertIn("open", fold.attrs)
        self.assertEqual(page.text.count("One legend"), 1)

    def test_missing_tables_distinguish_the_processor_of_each_link(self):
        data = self.view
        data["not_yet"] = []
        for processor in ("unit", "u2"):
            data["rows"].append(dict(data["rows"][3], id=processor, processor=processor, task="t2"))
            data["not_yet"].append(dict(machine="alt", processor=processor, task="t2", at="box",
                                        views={"now": {"3": ["z", "a"]}}))
        page = self.draw(machine="alt", task="t2")
        notes = page.find("small", "data-not-yet")
        self.assertEqual([b.text for b in page.find("b")], ["Unit", "Second unit"])
        self.assertEqual([self.follow(note)[0]["processor"] for note in notes], ["unit", "u2"])

    def test_named_machine_has_only_one_of_two_processor_tables(self):
        data = self.view
        data["rows"].append(dict(data["rows"][3], id="extra", processor="u2"))
        data["not_yet"].append(dict(data["not_yet"][0], processor="u2", views={"now": {"3": ["z", "a"]}}))
        page = self.draw(machine="alt")
        table, = page.find("table", "data-part")
        self.assertEqual(len(page.find("small", "data-not-yet")), 2)
        first, second = page.find("small", "data-not-yet")
        self.assertEqual(table.find("small", "data-not-yet"), [first])
        extra, = [e for e in page.elements if e.attrs.get("class") == "missing"]
        self.assertLess(page.text.index(first.text), page.text.index(extra.text))
        self.assertEqual(extra.find("b")[0].text, "Second unit")
        self.assertEqual(self.follow(second)[0]["processor"], "u2")
        self.assertEqual(len(self.draw(machine="alt", processor="unit").find("small", "data-not-yet")), 1)

    def test_two_earlier_machines_and_several_processors(self):
        data = self.view
        data["machines"][0]["behind"] = "alt"
        data["machines"].insert(2, item("fourth", "Fourth"))
        row = data["rows"][3]
        for machine, processor in [("box", "u2"), ("alt", "u2"), ("idle", "unit"), ("fourth", "unit")]:
            data["rows"].append(dict(row, machine=machine, processor=processor, id=machine + processor))
        data["not_yet"].insert(0, dict(data["not_yet"][0], at="idle", views={"now": {"3": ["z", "a"]}}))
        page = self.draw()
        self.assertEqual([t.attrs["data-part"] for t in page.find("table", "data-part")],
                         ["fourth unit", "alt unit", "alt u2", "idle unit", "box unit", "box u2"])
        first, second = page.find("details", "data-behind")
        self.assertEqual([f.attrs for f in (first, second)], [{"data-behind": "idle"}, {"data-behind": "box"}])
        self.assertEqual(second.find("summary")[0].text, 'Old <&" box: 2 tables')
        self.assertEqual([n.text for n in second.find("p", "data-note")], ["Old method"] * 2)
        self.assertEqual([n.text for n in page.find("a", "data-place")], ["Idle", 'Old <&" box'])
        self.assertEqual(page.text.count("One legend"), 1)
        first, second = self.draw(open=["2"]).find("details", "data-behind")
        self.assertNotIn("open", first.attrs)
        self.assertIn("open", second.attrs)
        self.assertIn("2", second.lines())

    def test_fold_keeps_its_own_letters_and_buttons_under_sort(self):
        for i in [3, 5]:
            self.view["rows"][i]["cells"]["z"]["beside"]["now"] = [dict(text=str(i), holds=["speed"])]
        for sort in ["", "z"]:
            page = self.draw(sort=sort)
            fold, = page.find("details", "data-behind")
            named = self.draw(machine="box", sort=sort)
            self.assertEqual(fold.lines(), named.lines())
            self.assertEqual([p.text for p in fold.find("p", "data-mark")], ["a 3", "b 5"])
            self.assertEqual(fold.find("button", "data-folded")[0].attrs["data-folded"], "1")
        self.assertIn("2", self.draw(others=True).lines())


class BuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        for name in ASSETS:
            shutil.copyfile(HERE / name, self.work / name)
        (self.work / "contract.py").write_text(
            'from json import load\n\n\ndef read(stream):\n    return load(stream), []\n\n\n'
            'def faults(view):\n    return view.get("errors", [])\n', encoding="utf-8")
        self.out = self.work / "out"

    def build(self, view):
        (self.work / "fixture.json").write_text(json.dumps(view), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", "build.py", "--view", "fixture.json", "--out", "out"],
            cwd=self.work, capture_output=True, encoding="utf-8", timeout=120)

    def test_build_faults(self):
        view = fixture()
        view["errors"] = ["The first row has no model.", "The second row has no day."]
        result = self.build(view)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr.splitlines(), view["errors"])
        self.assertFalse(self.out.exists())

    def test_a_number_that_stands_twice(self):
        shutil.copyfile(HERE / "contract.py", self.work / "contract.py")
        (self.work / "fixture.json").write_text('{"numbers": {"1": {}, "1": {}}}', encoding="utf-8")
        result = subprocess.run([sys.executable, "-B", "build.py", "--view", "fixture.json", "--out", "out"],
                                cwd=self.work, capture_output=True, encoding="utf-8", timeout=120)
        self.assertEqual(result.returncode, 2)
        self.assertIn("duplicate key", result.stderr)
        self.assertFalse(self.out.exists())

    def test_the_page_carries_a_shared_value_once(self):
        """page.js gets back every number and every note beside a cell, and builds a number only when it is asked for."""
        for path in sorted((HERE / "samples").glob("*.json")):
            view = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(view, dict) or "numbers" not in view:
                continue
            got = node(view, """
                const whole = p.unfolded(carried), early = Object.values(Object.getOwnPropertyDescriptors(whole.numbers)).filter(d => !d.get).length;
                return {whole, early};
            """)
            self.assertEqual(got["whole"], {"orders": True, **view}, path.name)
            self.assertEqual([list(n) for n in got["whole"]["numbers"].values()], [sorted(n) for n in view["numbers"].values()], path.name)
            self.assertEqual(got["early"], 0)
        file = dict(name="<a>", link="https://example.org/" + "x" * 200)
        view["numbers"] = {str(i): dict(file=file, v=i) for i in range(50)}
        self.assertEqual(build.inline(build.folded(view)).count("x" * 200), 1)

    def test_build_offline(self):
        view = overview()
        view.update(title="Data <test> & details")
        view["made"]["source"] = "unique-marker </script><script>bad()</script>"
        result = self.build(view)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"index.html", "view.json"})
        self.assertEqual((self.out / "view.json").read_bytes(), (self.work / "fixture.json").read_bytes())
        page = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertEqual(page.count("unique-marker"), 2)          # the first tables and the data
        root = Parser(page).root
        self.assertEqual(root.find("html")[0].attrs["data-theme"], "light")
        self.assertIn("data-early", root.find("html")[0].attrs)
        self.assertEqual(root.find("title")[0].text, view["title"])
        policy, = root.find("meta", "http-equiv")
        self.assertEqual(policy.attrs["http-equiv"], "Content-Security-Policy")
        self.assertEqual(policy.attrs["content"],
                         "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
        script, data, words = root.find("script")
        self.assertEqual(json.loads(data.text), build.folded(view))
        self.assertEqual(json.loads(words.text), WORDS)
        self.assertEqual(script.text, (HERE / "page.js").read_text(encoding="utf-8"))
        self.assertEqual(root.find("style")[0].text, (HERE / "page.css").read_text(encoding="utf-8"))
        self.assertFalse(root.find("link") + root.find("script", "src"))
        start, end = page.index("<main>") + 6, page.index("</main>")
        self.assertEqual(page[start:end], node(dict(view, orders=False), "return p.first(view, words);"))
        # A Node that dies once is asked again.
        once = self.work / "once"
        once.write_text(f'#!/bin/sh\n[ -e "$0.used" ] || {{ : > "$0.used"; exit 9; }}\nexec "{os.environ.get("NODE") or shutil.which("node")}" "$@"\n')
        once.chmod(0o755)
        with mock.patch.dict(os.environ, {"NODE": str(once)}):
            self.assertEqual(self.build(view).returncode, 0)
        self.assertEqual((self.out / "index.html").read_text(encoding="utf-8"), page)
        # Windows turns the line ends of a text file around, and the check compares the program letter for letter.
        words = ["build.py", "--view", str(self.work / "fixture.json"), "--out", str(self.out)]
        with mock.patch.object(Path, "write_text", side_effect=AssertionError("written as text")), mock.patch.object(sys, "argv", words), \
                mock.patch.object(build, "faults", lambda *a, **k: []), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(build.main(), 0)
        for missing in {"NODE": "", "PATH": ""}, {"NODE": shutil.which("false")}, {"NODE": str(self.work / "nowhere")}:          # no Node, one that cannot draw the page, one that is not there
            with mock.patch.dict(os.environ, missing):
                self.assertEqual(self.build(view).returncode, 0)
            self.assertEqual((self.out / "index.html").read_text(encoding="utf-8"), page[:start] + page[end:])


if __name__ == "__main__":
    unittest.main()
