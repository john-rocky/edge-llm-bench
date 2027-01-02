"""Examples and checks for the bench lists."""

import json
import re
import os
import subprocess
import sys
import time
import timeit
from statistics import median
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

if __package__:
    from . import read_lists as bench
else:
    import read_lists as bench

HERE = Path(__file__).resolve().parent
MODEL = {"id": "m", "label": "Example 2B", "base": "example/model"}
FILE = {"id": "f", "model": "m", "kind": "new", "from": "local", "facts": {"size": 2}}
RUNTIME = {"id": "example-engine", "label": "Example engine", "kinds": ["new"]}
FACT = {"id": "size", "label": "Size", "apart": True}
COLUMN = {"id": "small", "label": "Small", "when": {"size": 2}}


class Folder(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mine = self.root / "mine"
        self.mine.mkdir()

    def put(self, name, *entries, folder=None):
        path = (folder or self.root) / (name + ".jsonl")
        text = "".join((e if isinstance(e, str) else json.dumps(e)) + "\n" for e in entries)
        path.write_text(text, encoding="utf-8")
        return path


class Reader(Folder):
    def test_aside_machine(self):
        self.put("machines", dict(id="desk", label="Desktop", kind="Mac"))
        for machine in ("desk", "kind:Mac", "*", "lost", 1, None):
            with self.subTest(machine=machine):
                self.put("asides", dict(id="warm", label="Warm", machine=machine))
                book = bench.read(self.root)
                self.assertEqual(bool(book.faults), machine in ("lost", 1, None))
                self.assertFalse(book.notes)

    def test_withheld(self):
        self.put("machines", dict(id="desk", label="Desktop", kind="Mac"))
        self.put("measures", dict(id="decode_tps", label="Reply", digits=2))
        self.put("runtimes", dict(RUNTIME, runner="matrix"))
        line = dict(id="delay", machine="kind:Mac", tasks=["question", "chat-*"],
                    measures=["decode_tps"], unless={"reply_wait": .2}, says="This reply needs a short wait.")
        self.put("withheld", line)
        extra = dict(line, id="saved", machine="desk", reply="later", runtime=RUNTIME["id"], unless={"kept_files":"read"})
        self.put("withheld", extra, folder=self.mine)
        book = bench.read(self.root, self.mine)
        self.assertFalse(book.faults)
        self.assertEqual(book["withheld"], {"delay":line, "saved":extra})
        for change in (dict(machine="kind:Other"), dict(machine="lost"), dict(runtime=[]), dict(runtime="lost"),
                       dict(tasks="*"), dict(tasks=[]), dict(tasks=[" "]), dict(tasks=[1]), dict(reply="both"),
                       dict(measures=["speed"]), dict(measures=[]), dict(measures="decode_tps"), dict(says=" "),
                       dict(unless=None), dict(unless={}), dict(unless={"":1}), dict(unless={"x":[]}),
                       dict(unless={"x":1, "y":1}), dict(task="chat")):
            with self.subTest(change=change):
                self.put("withheld", dict(extra, **change), folder=self.mine)
                book = bench.read(self.root, self.mine)
                self.assertEqual(book["withheld"], {"delay":line})
                self.assertIn("withheld.jsonl:1:", book.faults[0])

    def test_night_without_the_optional_program(self):
        cpu = json.loads((HERE / "lists/runtimes/executorch.json").read_bytes())
        del cpu["counted_apart"], cpu["file_names"]
        cpu["also"]["executorch-mlx"] = "gpu"
        for line in (cpu, dict(id="executorch-mlx", out=True), dict(RUNTIME, id="executorch-mlx", runner="matrix")):
            with self.subTest(line=line["id"]):
                self.put("runtimes", line, folder=self.mine)
                book = bench.read(HERE / "lists", self.mine)
                self.assertEqual([], book.faults)
                self.assertIn("mac-python", book["nights"])

    def test_nights(self):
        self.put("models", MODEL)
        self.put("processors", dict(id="cpu", label="CPU"))
        self.put("tasks", dict(id="ask", label="Ask"))
        self.put("machines", *(dict(id=k, label=k, kind="Linux") for k in ("one", "two")))
        engine = dict(RUNTIME, runner="matrix", settings=dict(context=["-c", "{value}"]))
        self.put("runtimes", engine)
        when = dict(model=["m"], bits="4", task="ask", processor=["cpu"])
        good = dict(id="own", machine="kind:Linux", when=when, days=7, trial=True, set=dict(context=2048))
        self.put("nights", good)
        own = dict(good, machine=["one"], days=3)
        self.put("nights", own, folder=self.mine)
        self.assertEqual({"own":own}, bench.read(self.root, self.mine)["nights"])
        bad = [dict(good, when={k:v for k,v in when.items() if k != missing}) for missing in when]
        bad += [dict(good, when=dict(when, **change)) for change in (
            dict(file="f"), dict(model="unknown"), dict(task=[]), dict(bits=4), dict(bits="four"), dict(build="fake"), dict(runtime="none"), dict(processor=True))]
        bad += [dict(good, **change) for change in (dict(days=0), dict(days=True), dict(days=1.5),
                dict(trial=1), dict(machine="twoo"), dict(machine=[]), dict(set=dict(contex=1)), dict(extra=1))]
        bad.append({k:v for k,v in good.items() if k!="days"})
        for line in bad:
            with self.subTest(line=line):
                self.put("nights", line, folder=self.mine)
                book = bench.read(self.root, self.mine)
                self.assertIn("nights.jsonl:1:", book.faults[0])
                self.assertEqual(good, book["nights"]["own"])
        for every in (0, 0.1, "7", True):
            self.put("runtimes", dict(engine, every=every))
            self.assertIn("every", bench.read(self.root).faults[0])

    def test_personal_package_fault(self):
        path = self.put("packages", "{", folder=self.mine)
        with patch.dict(os.environ, BENCH_MINE=str(self.mine)):
            book = bench.read(self.root, self.mine)
        self.assertFalse(book.broken)
        self.assertIn(str(path), book.faults[0])
        self.assertIn(book.faults[0], book.bad_packages)
        guide = (HERE / "lists/README.md").read_text(encoding="utf-8")
        self.assertIn("`.bad_packages`", guide)

    def test_packages(self):
        names = {"mlx":"1", "mlx-lm":"2"}
        line = dict(runtime="mlx", release="1", packages=names, pip="26.3.1")
        self.put("runtimes", json.loads((HERE / "lists/runtimes/mlx.json").read_bytes()))
        for bad in [dict(line, pip=""), dict(line, pip=1), dict(line, packages=[]),
                    *(dict(line, packages=p) for p in ({"mlx":"1"}, dict(names, mlx="2"),
                                                       dict(names, extra="1"), {"mlx":"1","mlx-lm":2}))]:
            with self.subTest(bad=bad):
                self.put("packages", bad)
                book = bench.read(self.root)
                self.assertEqual({}, book["packages"])
                self.assertEqual(1, len(book.faults))
                self.assertIn("packages.jsonl:1:", book.faults[0])
                self.assertNotIn(". Give", book.faults[0])
        self.put("packages", line)
        self.put("packages", line, folder=self.mine)
        self.assertEqual(line, bench.read(self.root, self.mine)["packages"]["mlx","1"])
        for bad in (dict(line, packages={"mlx":"1","mlx-lm":"3"}), dict(line, release="v1", pip="25")):
            self.put("packages", bad, folder=self.mine)
            with self.assertRaisesRegex(bench.BrokenList, "packages.jsonl:1"):
                bench.read(self.root, self.mine)

    def test_measure_digits(self):
        invalid = [None, [], [[1, 0]], [[0, 1], [0, 2]], [[1, 1], [2, 1], [0, 0]],
                   [[False, 1]], [[0]], [["0", 2]], [1], [[0, 0, 2]]]
        for count in (-1, 101, 1.5, True):
            invalid.extend([count, [[0, count]]])
        for fields in [{}, *(dict(digits=d) for d in invalid)]:
            with self.subTest(fields=fields):
                self.put("measures", dict(id="flow", label="Flow rate", **fields))
                lists = bench.read(self.root)
                self.assertTrue(any("flow" in fault and "digits" in fault for fault in lists.faults))
                self.assertNotIn("flow", lists["measures"])
        good = [dict(id=str(i), label="Reading", digits=digits)
                for i, digits in enumerate((0, 100, [[0, 100]], [[4.5, 2], [0, 1]]))]
        self.put("measures", *good)
        lists = bench.read(self.root)
        self.assertEqual((lists.faults, lists.notes), ([], []))
        self.assertEqual(list(lists["measures"].values()), good)

    def test_shipped_digits(self):
        steps = [[99.95, 0], [9.995, 1], [0, 2]]
        self.assertEqual({m["id"]: m.get("digits") for m in bench.read(HERE / "lists")["measures"].values()},
                         dict(decode_tps=steps, prefill_tps=steps, ttft_ms=0, memory_mb=0, total_ms=0, memory_steady_mb=0))

    def test_defaults_in_rules(self):
        entry = dict(RUNTIME, run=["{program}"], reads=dict(reply="stdout"), settings=dict(threads=["-t", "{value}"]),
                     programs={"linux-x64": dict(program="example")})
        good = dict(set=dict(threads=3))
        for bad in (None, {}, [None], [{}], [{"set": {}}], [dict(good, whne={})], [dict(good, when={"model": []})],
                    [dict(good, when={"runtime": "x"})], [dict(good, when={"form": "v1"})], [dict(good, when={"from": "main-1a2b3c"})],
                    [dict(good, when={"through": "main"})], [dict(set=dict(threds=3))], [dict(set=dict(before="taskset"))],
                    [dict(set=dict(environment={}))], [dict(set=dict(environment={"bad": "x"}))]):
            with self.subTest(bad):
                path = self.put("runtimes", "#", dict(entry, defaults=bad))
                book = bench.read(self.root)
                self.assertEqual({}, book["runtimes"])
                self.assertIn(f"{path}:2:", book.faults[0])
                self.assertIn("defaults", book.faults[0])
        self.put("runtimes", entry)
        rule = dict(when={"runtime": [entry["id"]]}, set={"threds": 2})
        path = self.put("machines", dict(id="desk", label="Desk", defaults=[rule]),
                        dict(id="other", label="Other", defaults=[dict(rule, when={"runtime": "absent"})]))
        book = bench.read(self.root)
        self.assertEqual(["other"], list(book["machines"]))
        self.assertIn(f"{path}:1:", book.faults[0])
        self.assertIn("threds", book.faults[0])
        self.assertEqual([], book.notes)

    def test_replies_per_start(self):
        for bad in (0, -1, True, 1.5, "2", None):
            with self.subTest(bad):
                path = self.put("machines", dict(id="desk", label="Desk", replies=2), dict(id="lap", label="Lap", replies=bad))
                lists = bench.read(self.root)
                self.assertEqual([], lists.notes)
                self.assertEqual(2, lists["machines"]["desk"]["replies"])
                self.assertEqual([f'{path}:2: invalid replies. Give a positive whole number such as "replies": 2.'], lists.faults)

    def test_max_file_bytes(self):
        for bad in (0, -1, True, 1.5, "2", None):
            with self.subTest(bad):
                path = self.put("machines", dict(id="one", label="One", max_file_bytes=1),
                                dict(id="two", label="Two", max_file_bytes=bad))
                lists = bench.read(self.root)
                self.assertEqual([f"{path}:2: invalid max_file_bytes. Give a positive whole number."], lists.faults)
                self.assertEqual([], lists.notes)
                self.assertEqual(1, lists["machines"]["one"]["max_file_bytes"])

    def test_keep_free_gb(self):
        good = dict(id="one", label="One", keep_free_gb=2), dict(id="two", label="Two", keep_free_gb=3.5)
        for bad in (1.99, -1, True, "3", None, 10**6 + 1):
            with self.subTest(bad):
                path = self.put("machines", *good, dict(id="bad", label="Bad", keep_free_gb=bad))
                lists = bench.read(self.root)
                self.assertEqual([2, 3.5], [m["keep_free_gb"] for m in lists["machines"].values()])
                self.assertEqual([f"{path}:3: invalid keep_free_gb. Give a number from 2 to 1000000."], lists.faults)

    def test_private_machine_with_a_fault(self):
        # Without its line, it would look like one that may be shown.
        line = dict(id="one", label="One", public=False)
        for fault in (dict(keep_free_gb=1), dict(rest=-1), dict(replies=0), dict(defaults=3)):
            for before in (False, True):
                with self.subTest(fault, before=before):
                    self.put("machines", *([dict(id="one", label="One")] if before else []))
                    self.put("machines", dict(line, **fault), folder=self.mine)
                    with self.assertRaisesRegex(bench.BrokenList, "private machine"): bench.read(self.root, self.mine)
        self.put("machines", dict(line, public="false"), folder=self.mine)
        with self.assertRaisesRegex(bench.BrokenList, "invalid public"): bench.read(self.root, self.mine)
        self.put("machines", line)
        self.put("machines", dict(id="one", label="One"), folder=self.mine)
        self.assertNotIn("public", bench.read(self.root, self.mine)["machines"]["one"])      # a later line that is right decides

    def test_inventory(self):
        lists = bench.read(HERE / "lists")
        self.assertEqual([], lists.faults)
        self.assertEqual([], lists.notes)
        # Reading takes about six times as long as parsing the same lines, on an idle machine and on a full one.
        lines = [line for path in (HERE / "lists").rglob("*.jsonl") for line in path.read_bytes().splitlines() if line.strip()]
        with patch.dict(os.environ, BENCH_MINE=str(self.mine)):
            read, parsed = (median(timeit.repeat(f, timer=time.process_time, number=n, repeat=5)) / n
                            for f, n in ((bench.read, 1), (lambda: [json.loads(line) for line in lines], 5)))
        self.assertLess(read, 15 * parsed)
        files = lists["files"].values()
        for name in ("models", "runtimes", "files"):        # as many as there are lines: none hides another
            self.assertEqual(sum(bool(line.strip()) for line in (HERE / "lists" / (name + ".jsonl")).read_bytes().splitlines()), len(lists[name]), name)
        # A line that gets lost makes the list and the count shorter together. These two may only move the good way.
        self.assertGreaterEqual(len(files), 870)
        self.assertLessEqual(sum("bits" not in f.get("facts", {}) for f in files), 30)
        self.assertEqual({k for e in lists["runtimes"].values() for k in e["kinds"]}, {f["kind"] for f in files})
        self.assertEqual(set(), {f.get("facts", {}).get("bits") for f in files} - {"4", "8", "16", None})
        for f in files:
            self.assertNotIn("runtime", f)
            self.assertIs(f, lists.file_of(f["mark"]))
            self.assertRegex(f["mark"], r"^(sha256:[a-f0-9]{64}|rev:.+@[a-f0-9]{40}(/.+)?|name:.+/.+)$")
            if "revision" in f:
                org, repo, path = f["from"][3:].split("/", 2)
                mark = f'rev:{org}/{repo}@{f["revision"]}'
                if path:
                    self.assertIsNone(lists.file_of(mark))
                    mark += "/" + path
                self.assertIs(f, lists.file_of(mark))
            for alias in f["also"]:
                self.assertIs(f, lists.file_of(alias))
                if alias.startswith("rev:") and "/" not in alias.split("@")[1]:
                    self.assertEqual("mlx", f["kind"])
            if "facts" in f and "told_by" not in f and not f["mark"].startswith("name:"):
                self.assertIn("bits per weight", f["make_up"])
            if f["kind"] in ("mlx", "onnx", "coreai"):
                self.assertTrue(f["from"].endswith("/"))
        self.assertEqual("8", lists["files"]["qwen3-0.6b/gguf/Q8_0"]["facts"]["bits"])
        for m in lists["models"].values():      # a name, not the address of a copy
            self.assertRegex(m["label"], r"^[A-Z][^/]*$")
            self.assertRegex(m["base"], r"^[^/]+/[^/]+$")
            self.assertEqual(m["id"], lists.model_of(m["base"]))
        for name in ("Qwen3-1.7B-Q4_0-pure.gguf", "Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf"):
            self.assertEqual("qwen3-1.7b", lists.model_of("mlboydaisuke/edge-llm-bench-files/" + name))

    def test_program_key(self):
        row = dict(runtime="example-engine", release="*", label="Any")
        self.put("short_names", dict(row, program="one"), row)
        self.put("short_names", dict(row, program="two"), dict(row, program="one", label="Mine"), folder=self.mine)
        lists = bench.read(self.root, self.mine)
        key = ("example-engine", "*")
        self.assertEqual([(*key, "one"), key, (*key, "two")], list(lists["short_names"]))
        self.assertEqual("Mine", lists["short_names"][(*key, "one")]["label"])
        self.assertNotIn("no field", str(lists.notes))
        self.put("short_names", dict(row, program=[]))
        self.assertIn("invalid program", bench.read(self.root).faults[0])

    def test_marks(self):
        self.put("models", MODEL)
        a = dict(FILE, mark="name:a", also=["name:x", "name:y"])
        b = dict(FILE, id="b", mark="name:b", also=["name:y"])
        path = self.put("files", a, b, dict(a, id="bad"))
        with self.assertRaisesRegex(bench.BrokenList, f"{re.escape(str(path))}:3: duplicate mark 'name:a'"):
            bench.read(self.root)
        lists = bench.read(self.root, broken="keep")
        self.assertEqual(["f", "b"], list(lists["files"]))
        self.assertIn(f"{path}:3: duplicate mark 'name:a'", lists.faults[0])
        # A line of another folder is only left out.
        self.put("files", a, b)
        self.put("files", dict(a, id="bad"), folder=self.mine)
        lists = bench.read(self.root, self.mine)
        self.assertEqual((["f", "b"], 1), (list(lists["files"]), len(lists.faults)))
        (self.mine / "files.jsonl").unlink()
        self.assertIn("ambiguous alias 'name:y'", str(lists.notes))
        self.assertIsNone(lists.file_of("name:y"))
        self.assertIsNone(lists.file_of("unknown"))
        self.assertIs(lists.file_of("name:a"), lists.file_of("name:x"))
        self.assertEqual(b, lists.file_of("name:b"))
        self.put("files", {"id": "b", "out": True}, folder=self.mine)
        self.assertEqual(a, bench.read(self.root, self.mine).file_of("name:y"))

    def test_model_of_a_repository(self):
        self.put("models", dict(MODEL, base="example/Example"), dict(MODEL, id="n", also=["Example N"]))
        one = dict(FILE, **{"from": "hf:example/one/a.gguf"})
        self.put("files", one, dict(one, id="b", **{"from": "hf:example/both/a.gguf"}),
                 dict(one, id="c", model="n", **{"from": "hf:example/both/b/c.gguf"}))
        lists = bench.read(self.root)
        self.assertEqual(["m", "m", "m", "n", None, None], [lists.model_of(r) for r in (
            "example/one", "example/one/a", "example/Example", "Example N", "example/both", "example/unknown")])
        self.assertEqual(["m", "n", "n", "n", None], [lists.model_of(r) for r in (
            "hf:example/both/a.gguf", "example/both/b/c.gguf", "example/both/b/other", "example/both/b/", "example/both/z")])

    def test_one_file_alone_and_with_a_draft(self):
        self.put("models", MODEL)
        alone = dict(FILE, mark="sha256:" + "a" * 64)
        pair = dict(alone, id="pair", **{"with": {"draft": "small.gguf"}})
        path = self.put("files", alone, pair, dict(pair, id="again"))
        lists = bench.read(self.root, broken="keep")
        self.assertEqual(["f", "pair"], list(lists["files"]))
        self.assertIs(lists.file_of("sha256:" + "a" * 64), lists["files"]["f"])
        self.assertIn(f"{path}:3: duplicate mark 'sha256:aaa", lists.faults[0])

    def test_runtime_files(self):
        row = dict(RUNTIME, runner="matrix")
        self.put("runtimes", row)
        folder = self.mine / "runtimes"
        folder.mkdir()
        path = folder / "example-engine.json"
        path.write_text(json.dumps(dict(row, label="New"), indent=2), encoding="utf-8")
        (folder / "other.json").write_text(json.dumps(row), encoding="utf-8")
        (folder / "bad.json").write_text('{\n"bad":}', encoding="utf-8")
        with self.assertRaisesRegex(bench.BrokenList, "bad.json:2: column 7 has invalid JSON"):
            bench.read(self.root, self.mine)
        lists = bench.read(self.root, self.mine, broken="keep")
        self.assertEqual("New", lists["runtimes"]["example-engine"]["label"])
        self.assertEqual(f"{path}:1", lists.where("runtimes", "example-engine"))
        self.assertIn('other.json:1: wrong runtime id. Use "id":"other"', str(lists.faults))
        self.assertIn("bad.json:2: column 7 has invalid JSON", str(lists.faults))
        self.put("runtimes", row, folder=self.mine)
        with self.assertRaisesRegex(bench.BrokenList, "example-engine.json:1: duplicate key"):
            bench.read(self.mine)

    def test_runtime_order(self):
        row = dict(RUNTIME, runner="matrix")
        slot = {"id": row["id"]}
        folder = self.root / "runtimes"
        folder.mkdir()
        path = folder / "example-engine.json"
        path.write_text(json.dumps(row), encoding="utf-8")
        tail = dict(row, id="z")
        index = self.put("runtimes", slot, tail)
        lists = bench.read(self.root)
        self.assertEqual(["example-engine", "z"], list(lists["runtimes"]))
        self.assertEqual(f"{path}:1", lists.where("runtimes", row["id"]))
        for duplicate in [slot, row]:
            self.put("runtimes", slot, duplicate)
            with self.assertRaisesRegex(bench.BrokenList, "runtimes.jsonl:2: duplicate key 'example-engine'"):
                bench.read(self.root)
        self.put("runtimes", slot, tail)
        self.assertEqual(row, bench.remove_line(self.root, "runtimes", row["id"]))
        self.assertFalse(path.exists())
        self.assertEqual(tail, json.loads(index.read_text(encoding="utf-8")))
        with self.assertRaisesRegex(ValueError, "missing runtimes/example-engine.json. Write it"):
            bench.add_line(self.root, "runtimes", slot)
        self.put("runtimes", slot)
        self.assertIn(f"{index}:1: missing runtimes/example-engine.json", bench.read(self.root).faults[0])
        path.write_text(json.dumps(slot), encoding="utf-8")
        self.assertIn(f"{path}:1: missing label", bench.read(self.root).faults[0])

    def test_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(HERE.parent / "mine" / "lists", bench._mine())
        path = self.put("facts", dict(FACT, id="bits"), folder=self.mine)
        with patch.dict(os.environ, BENCH_MINE=str(self.mine)):
            lists = bench.read()
        self.assertIn("models", lists)
        self.assertEqual(f"{path}:1", lists.where("facts", "bits"))
        self.assertEqual(FACT["label"], lists["facts"]["bits"]["label"])

    def test_overlay(self):
        self.put("extra", {"id": "a"}, {"id": "b"}, {"id": "c"})
        self.put("empty")
        entry = {"id": "b", "extra": ["é", 2], "model": "x"}
        path = self.put("extra", "# comment", "", entry, {"id": "a", "out": True},
                        {"id": "d"}, folder=self.mine)
        lists = bench.read(str(self.root), self.mine)
        self.assertNotIn("models", lists)
        self.assertEqual({}, lists["empty"])
        self.assertEqual(["b", "c", "d"], list(lists["extra"]))
        self.assertEqual(entry, lists["extra"]["b"])
        self.assertEqual(f"{path}:3", lists.where("extra", "b"))
        self.assertIn(f"{path}:3: replaces 'b'", "\n".join(lists.notes))
        self.assertNotIn("model", str(lists.notes))
        self.assertFalse(lists.faults)

    def test_keys(self):
        self.put("answers", {"mark": "a", "ok": False})
        self.put("widths", {"machine": "a", "processor": "b", "measure": "c", "task": "d", "percent": 5, "least": 10})
        self.put("reasons", {"machine": "a", "processor": "b", "runtime": "c", "model": "d", "text": "No file"})
        lists = bench.read(self.root)
        self.assertFalse(lists.faults)
        self.assertIn("a", lists["answers"])
        self.assertIn(("a", "b", "c", "d"), lists["widths"])
        self.assertIn(("a", "b", "c", "d"), lists["reasons"])

    def test_standards_keep_same_day_lines_for_each_place(self):
        base = dict(runtime="mlx", machine="kind:Mac", release="1")
        move = dict(base, processor="gpu", program="mlx-lm", release="2", since="2026-12-30")
        clash = dict(move, release="3")
        self.put("standards", base, move, clash)
        local = dict(base, release="0")
        self.put("standards", local, folder=self.mine)
        lists = bench.read(self.root, self.mine)
        self.assertFalse(lists.faults)
        self.assertEqual(list(lists["standards"].values()), [local, move, clash])

    def test_bad_standards_without_a_place(self):
        place = dict(runtime="mlx", machine="kind:Mac")
        self.put("standards", place, "{", [], dict(runtime="mlx"), dict(machine="kind:Mac"))
        with self.assertRaises(bench.BrokenList):
            bench.read(self.root)
        lists = bench.read(self.root, broken="keep")
        self.assertEqual([error for _, _, error in lists.bad_standards], lists.faults)
        self.assertEqual([row for _, row, _ in lists.bad_standards], [place, {}, {}, {}, {}])

    def test_kinds(self):
        self.put("models", MODEL, dict(MODEL, id="n"), folder=self.mine)
        self.put("files", FILE, dict(FILE, id="g", model="n"), dict(FILE, id="h", kind="other"))
        a = dict(RUNTIME, runner="matrix")
        b = dict(RUNTIME, id="b", run=["{program}"], reads={"rate": "(.*)"})
        self.put("runtimes", a, b)
        lists = bench.read(self.root, self.mine)
        self.assertFalse(lists.faults)
        self.assertEqual([FILE], lists.files_for("example-engine", "m"))
        self.assertEqual(["f", "g"], [f["id"] for f in lists.files_for(b)])
        self.assertEqual([a, b], lists.runtimes_for("f"))
        self.assertEqual([], lists.runtimes_for(lists["files"]["h"]))
        self.assertIn("no runtime reads 'other'", str(lists.notes))
        self.assertIn("unknown fact 'size'", str(lists.notes))

    def test_bad_overlay(self):
        self.put("models", MODEL)
        self.put("files", FILE)
        self.put("files", dict(FILE, model="x"), folder=self.mine)
        lists = bench.read(self.root, self.mine)
        self.assertIn("unknown model 'x'", str(lists.faults))
        self.assertEqual(FILE, lists["files"]["f"])
        self.assertNotIn("replaces", str(lists.notes))

    def test_bad_marks(self):
        for change, word in ((dict(mark=[]), "mark"), (dict(mark="sha256:35fe34321ea9b1ea"), "mark 'sha256:35fe34321ea9b1ea'"), (dict(also="a"), "also"), (dict(also=["a", 0]), "also"), ({"with": ["a"]}, "with"),
                             ({"with": {"draft": None}}, "with")):
            with self.assertRaisesRegex(ValueError, f"files.jsonl:1: invalid {word}[.]"):
                bench.add_line(self.root, "files", dict(FILE, **change))

    def test_a_file_made_for_some_places(self):
        """What its own page names. The places of this kind of machine decide, and where the page names none of them, all its places do."""
        gpu, on_a_mac = {"processor": "gpu"}, {"machine": "kind:Mac", "processor": "gpu"}
        both = [dict(machine="kind:" + kind, processor=cpu) for kind, cpu in (("Android", "gpu"), ("Windows", "cpu"), ("Linux", "cpu"))]
        for places, kind, processor, instead in (
                ([], "Mac", "cpu", ()), ([gpu], "Mac", "gpu", ()), ([gpu], "Android", "cpu", ("gpu",)), ([gpu], "Android", "npu", ("gpu",)),
                ([gpu], "Windows", "igpu", ()), ([on_a_mac], "Android", "gpu", ()), ([on_a_mac], "Android", "cpu", ("gpu",)),
                (both, "Android", "cpu", ("gpu",)), (both, "Android", "gpu", ()), (both, "Windows", "cpu", ()), (both, "Windows", "gpu", ("cpu",)),
                (both, "Mac", "cpu", ()), (both, "Mac", "npu", ("gpu", "cpu")), ([both[0], {"machine": "kind:Windows"}], "Windows", "npu", ()),
                ([{"machine": "my phone", "processor": "npu"}, both[0]], "Android", "npu", ())):
            with self.subTest(places, kind=kind, processor=processor):
                self.assertEqual(instead, bench.made_elsewhere(dict(FILE, made_for=places), "my phone", kind, processor))
        self.assertEqual((), bench.made_elsewhere(FILE, "my phone", "Android", "cpu"))
        # A wrong place is named, and the line stands without the field.
        self.put("models", MODEL)
        self.put("processors", {"id": "gpu", "label": "GPU"})
        path = self.put("files", dict(FILE, made_for=[{"processor": "graphics"}]), dict(FILE, id="g", made_for=both[:1]))
        lists = bench.read(self.root)
        self.assertEqual([f"{path}:1: made_for names no processor: 'graphics'. The line stands without it."], lists.faults)
        self.assertEqual([None, both[:1]], [f.get("made_for") for f in lists["files"].values()])

    def test_program_that_is_no_text(self):
        self.put("models", MODEL)
        self.put("runtimes", dict(RUNTIME, runner="matrix"))
        for value in (None, 1, [None], [RUNTIME["id"], 1]):
            path = self.put("files", dict(FILE, made_for=[dict(runtime=value)], first_on=[dict(runtime=value)]))
            lists = bench.read(self.root)
            self.assertEqual(2, sum("needs the ids of runtimes" in f and "The line stands without it." in f for f in lists.faults), lists.faults)
            file, = lists["files"].values()
            self.assertFalse({"made_for", "first_on"} & file.keys())

    def test_program_in_a_file_place(self):
        self.put("models", MODEL)
        engine = dict(RUNTIME, runner="matrix")
        self.put("runtimes", engine, dict(engine, id="second"))
        first = [{"runtime": "second"}]
        both = [{"runtime": [RUNTIME["id"], "second"]}]
        bad = [{"runtime": ["second", "unknown"]}]
        path = self.put("files", dict(FILE, first_on=first, made_for=both),
                        dict(FILE, id="g", first_on=bad, made_for=[{"runtime": "other"}]), dict(FILE, id="h", beside_on="kind:Mac"))
        lists = bench.read(self.root)
        self.assertRegex(lists.faults.pop(), r":3: beside_on .* The line stands without it\.$")
        self.assertNotIn("beside_on", lists["files"]["h"])
        self.assertEqual([f"{path}:2: {field} names no runtime: '{key}'. Nothing runs under that id."
                          for field, key in (("first_on", "unknown"), ("made_for", "other"))], lists.faults)
        row = lists["files"]["g"]
        self.assertEqual([True, False, False], [not bench.left_out(row, "desk", "Windows", "gpu", p) for p in ("second", RUNTIME["id"], "another")])
        row = lists["files"]["f"]
        for program in (RUNTIME["id"], "second", "another"):
            here = "desk", "Windows", "gpu", program
            self.assertEqual(program == "second", bench.is_here(row["first_on"][0], *here))
            self.assertEqual(program == "another", bool(bench.made_elsewhere(row, *here)))

    def test_unknown_fields(self):
        path = self.put("machines", dict(MODEL, threds=2), dict(MODEL, id="other", threds=4))
        self.put("tasks", dict(MODEL, promp="file"))
        self.put("runtimes", dict(RUNTIME, runner="matrix", procesors={}, programs={"linux-x64": {"progam": "file", "builds": {"cuda": {"archve": "file"}}}}))
        for name, row in (("answers", dict(mark="x", ok=True)), ("options", dict(id="title", value="x")),
                          ("sets", dict(set="x")), ("releases", dict(runtime="x", release="x")),
                          ("widths", dict(machine="*", processor="*", measure="*", task="*", percent=5)),
                          ("reasons", dict(machine="*", processor="*", runtime="*", model="*", text="why")),
                          ("processors", MODEL), ("measures", dict(MODEL, digits=0)), ("views", MODEL), ("asides", MODEL),
                          ("publishers", MODEL)):
            self.put(name, dict(row, extra=True))
        book = bench.read(self.root)
        self.assertEqual(2, book["machines"]["m"]["threds"])
        self.assertEqual(1, book.notes.count(f"{path}:1: machines has no field 'threds'. It is kept. Did you mean 'threads'?"))
        for key in ["prompt", "processors", "program"]:
            self.assertIn(f"Did you mean '{key}'?", " ".join(book.notes))
        self.assertIn("runtimes.programs.linux-x64.builds.cuda has no field 'archve'. It is kept. Did you mean 'archive'?", " ".join(book.notes))
        self.assertEqual(11, sum("has no field 'extra'" in note for note in book.notes))

    def test_a_column_under_another(self):
        """It has the facts of that column and the unusual value of one more. A wrong "under" is named, and the line stands without it."""
        rows = [json.loads(line) for line in (HERE / "testdata/tables/under.jsonl").read_text(encoding="utf-8").splitlines()]
        right = [row["line"] for row in rows if not row["says"]]
        self.put("facts", *(dict(id=k, label=k, apart=True, **usual) for k, usual in (
            ("bits", {}), ("reply", {"usual": "later"}), ("draft", {"usual": False}), ("cooled", {"usual": False}))))
        self.put("columns", *right)
        lists = bench.read(self.root)
        self.assertEqual(([], right), (lists.faults, list(lists["columns"].values())))
        for row in rows[len(right):]:
            with self.subTest(row["line"]):
                path = self.put("columns", row["line"], folder=self.mine)
                lists = bench.read(self.root, self.mine)
                fault, = lists.faults
                self.assertTrue(fault.startswith(f"{path}:1: under ") and row["says"] in fault, fault)
                self.assertEqual({k: v for k, v in row["line"].items() if k != "under"}, lists["columns"][row["line"]["id"]])

    def test_a_machine_behind_the_one_that_took_its_place(self):
        """The newest one on the page is the answer, however many machines came one after the other. Nothing in the lists has to change
        for a machine that is not shown, and a wrong name is said while the line stands without it."""
        def put(**behind):
            return self.put("machines", *(dict(id=m, label=m, kind="Mac", **{k: v for k, v in [("behind", behind.get(m))] if v}) for m in ("old", "new", "newest")))
        put(old="new", new="newest")
        lists = bench.read(self.root)
        self.assertEqual(([], []), (lists.faults, lists.notes))
        for shown, before_it in ((("old", "new", "newest"), "newest"), (("old", "newest"), "newest"), (("new", "old"), "new"), (("old",), None), ((), None)):
            with self.subTest(shown):
                self.assertEqual(before_it, lists.stands_behind("old", shown))
        self.assertIsNone(lists.stands_behind("newest", ("old", "new", "newest")))
        self.assertIsNone(lists.stands_behind("nobody's", ("old", "new", "newest")))
        for wrong, line, says in ((dict(old="old"), 1, "names the machine itself"), (dict(old=["new"]), 1, "needs the id of another machine"),
                                  (dict(old="new", new="newest", newest="old"), 1, "names 'new', which stands behind this machine itself")):
            with self.subTest(wrong):
                path = put(**wrong)
                lists = bench.read(self.root)
                self.assertEqual([f"{path}:{line}: behind {says}. The line stands without it."], lists.faults)
                self.assertNotIn("behind", lists["machines"]["old"])
                self.assertEqual({m: b for m, b in wrong.items() if m != "old"}, {m: row["behind"] for m, row in lists["machines"].items() if "behind" in row})
        path = put(old="nwe")           # a slip of the pen, or a machine that somebody took out of the own lists
        lists = bench.read(self.root)
        self.assertEqual(([], [f"{path}:1: behind names 'nwe', and no list has this machine."], None), (lists.faults, lists.notes, lists.stands_behind("old", ("old", "new"))))

    def test_fields_of_the_shipped_lines_are_known(self):
        """Allow the fields used in the bundled lists and flag unexpected fields in local overrides."""
        shipped = self.root / "lists"
        shipped.mkdir()
        self.put("extra", dict(id="a", percent=5), folder=shipped)
        self.put("machines", dict(MODEL, lab=False), folder=shipped)
        path = self.put("extra", dict(id="b", percnt=5), folder=self.mine)
        self.put("machines", dict(MODEL, id="own", lab=True), folder=self.mine)
        with patch.object(bench, "_HERE", self.root):
            lists = bench.read(shipped, self.mine)
        self.assertEqual([f"{path}:1: extra has no field 'percnt'. It is kept. Did you mean 'percent'?"], lists.notes)

    def test_layers(self):
        """Check that layers() puts personal lists after bundled lists and applies additional folders in argument order."""
        first, second = self.root / "first", self.root / "second"
        for folder, label in ((self.mine, "own"), (first, "first"), (second, "second")):
            folder.mkdir(exist_ok=True)
            self.put("machines", dict(id="desk", label=label), dict(id=label, label=label), folder=folder)
        with patch.dict(os.environ, BENCH_MINE=str(self.mine)):
            self.assertEqual([HERE / "lists", self.mine], bench.layers())
            self.assertEqual([HERE / "lists", self.mine, first, second], bench.layers(str(first), second))
            machines = bench.read(*bench.layers(first, second))["machines"]
            self.assertEqual(bench.read(), bench.read(*bench.layers()))
        self.assertEqual("second", machines["desk"]["label"])
        self.assertLessEqual({"own", "first", "second"}, machines.keys())

    def test_two_ids_and_the_way_to_the_folder(self):
        """The reader recognizes the personal list folder by either its absolute or its relative path."""
        self.mine.mkdir(exist_ok=True)
        self.put("models", dict(id="toy", label="Toy"), folder=self.mine)
        line = dict(model="toy", kind="gguf", mark="sha256:" + "a" * 64, facts={"bits": "4"})
        self.put("files", {**line, "id": "x", "from": "one.gguf"}, {**line, "id": "other", "from": "two.gguf"}, folder=self.mine)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.mine.parent)
        for ways in ((self.mine.name, self.mine), (self.mine, self.mine.name)):
            with patch.dict(os.environ, BENCH_MINE=str(ways[0])):
                self.assertEqual(([], ["x", "other"]), (lambda lists: (lists.faults, [k for k in lists["files"] if k in ("x", "other")]))(bench.read(HERE / "lists", ways[1])))

    def test_words_for_each_value(self):
        """A heading that the program makes says each value in the words of the list. The headings of the shipped columns use the same ones."""
        words = {"first": "first reply", "after start-up": "first reply after a start-up run", "*": "{value} reply"}
        self.put("facts", dict(id="bits", label="Bits", words="{value} bit", apart=True), dict(id="reply", label="Reply", words=words, usual="later", apart=True),
                 dict(id="mode", label="Mode", words={"fast": "in a hurry"}, usual="plain", apart=True))
        lists = bench.read(self.root)
        for reply, label in (("first", "3 bit, first reply"), ("after start-up", "3 bit, first reply after a start-up run"), ("second", "3 bit, second reply"), ("later", "3 bit")):
            self.assertEqual(label, bench.column_of(lists, {"bits": "3", "reply": reply}).label)
        # Without a text for the others a value stands as it does without any words.
        self.assertEqual(["3 bit, in a hurry", "3 bit, Mode slow"], [bench.column_of(lists, {"bits": "3", "mode": m}).label for m in ("fast", "slow")])
        shipped = bench.read(HERE / "lists")
        for name, reply in (("4bit+first", "first"), ("4bit+after-start-up", "after start-up")):
            made = bench.column_of(shipped, {"bits": "3", "reply": reply})
            self.assertEqual((False, shipped["columns"][name]["label"].replace("4 bit", "3 bit")), (made.listed, made.label))

    def test_a_word_with_a_part_of_its_own(self):
        """A line of `asides` may leave a part of its word open. The line with the very text goes first, then the longest."""
        keys = ("still rising *", "still rising: *", "still rising: pass 5 *", "still rising here", "* of the battery", "plain")
        self.put("asides", *(dict(id=key, label=key, views=["*"], compare=True) for key in keys))
        lists = bench.read(self.root)
        self.assertEqual([], lists.faults)
        for text, key in (("still rising here", "still rising here"), ("still rising there", "still rising *"), ("still rising: pass 5 over 4", "still rising: pass 5 *"),
                          ("less than 20 % of the battery", "* of the battery"), ("plain", "plain"), ("plainly", None), ("still rising", None), (" of the battery", "* of the battery")):
            with self.subTest(text):
                self.assertEqual(key, (bench.aside_of(lists, text) or {}).get("id"))
        self.assertIsNone(bench.aside_of(bench.Lists(), "plain"))

    def test_lines(self):
        """What a line may say, one by one: it stays, it is left out, or nobody can go on with the list."""
        table = [json.loads(line) for line in (HERE / "testdata/tables/list-lines.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertLessEqual({"stays", "left out", "broken"}, {row["wanted"] for row in table})
        self.put("columns", dict(id="8bit", label="8 bit", when={"bits": "8"}))     # what the lines of the table name
        self.put("measures", dict(id="decode_tps", label="Reply speed", digits=2), dict(id="ttft_ms", label="First token", digits=0))
        self.put("models", dict(id="m", label="M"))
        self.put("machines", dict(id="desk", label="Desk", kind="Mac"))
        self.put("processors", dict(id="cpu", label="CPU"), dict(id="gpu", label="GPU"))
        self.put("runtimes", dict(id="mlx", label="MLX", kinds=["mlx"], runner="matrix"))
        self.put("facts", dict(id="bits", label="Bits", apart=True), dict(id="reply", label="Reply", usual="later", apart=True))
        self.put("files", dict(id="m/mlx/4bit", model="m", kind="mlx", mark="name:org/m-4bit", also=["name:m-4bit-old"], **{"from": "hf:org/m-4bit"}))
        for row in table:
            name, line, says = row["list"], row["line"], row.get("says")
            with self.subTest(list=name, line=line):
                path = self.put(name, line, folder=self.mine)
                self.addCleanup(path.unlink, missing_ok=True)
                lists = bench.read(self.root, self.mine, broken="keep")
                there = [r for r in lists[name].values() if lists.where(name, bench.key_of(name, r)).startswith(str(path))]
                self.assertEqual([row.get("line_then", line)] if row["wanted"] == "stays" else [], there)
                self.assertEqual(bool(says), bool(lists.faults), lists.faults)
                self.assertFalse([n for n in lists.notes if "has no field" in n], lists.notes)
                if says:
                    self.assertRegex(lists.faults[0], "^" + re.escape(str(path)) + ":1: .*" + re.escape(says))
                if row["wanted"] == "broken":
                    with self.assertRaisesRegex(bench.BrokenList, re.escape(says)):
                        bench.read(self.root, self.mine)
                path.unlink()

    def test_the_address_of_a_row(self):
        """It holds the facts of the column, not its name, so that nobody loses a link who lists the column or renames it."""
        def rows(name):
            return map(json.loads, (HERE / "testdata/tables" / name).read_text(encoding="utf-8").splitlines())
        shipped = bench.read(HERE / "lists")
        for row in rows("row-ids.jsonl"):
            place = [row[k] for k in ("machine", "processor", "model", "task")]
            for facts in (row["facts"], dict(reversed(row["facts"].items()))):
                self.assertEqual(row["id"], bench.row_id(*place, facts))
        for row in rows("column-ids.jsonl"):
            with self.subTest(row["conditions"]):
                column = bench.column_of(shipped, row["conditions"], "llama.cpp", "desk")
                self.assertEqual((row["id"], row["listed"], row.get("label", column.label)), (column.id, column.listed, column.label))

    def test_made_ids_are_as_many_as_their_facts(self):
        shipped = bench.read(HERE / "lists")
        same = [{"bits": None}, {"bits": ""}, {}]
        others = [{"a=b": "c"}, {"a": "b=c"}, {"a": "b"}, {"x": "1+y=2"}, {"x": "1", "y": "2"}, {"x": "1%2By"}, {"x": "1+y"}, {"bits": "null"}, {"x": "\u96fb\u8a71 1"}]
        self.assertEqual(1, len({bench.column_of(shipped, c).id for c in same}))
        ids = {bench.column_of(shipped, c).id for c in [same[0], *others]}
        self.assertEqual(1 + len(others), len(ids))
        for name in ids:        # an id that the lists themselves would take, and that stands in an address
            self.assertNotRegex(name, r'[\s",~|]')

    def test_optional_release_alias(self):
        book = bench.read(HERE / "lists")
        book["releases"] = {("executorch","v1.8.0"):dict(order=[1],label="v1.7.0")}
        self.assertEqual(("1.8.0",None),bench.release_of(book,"executorch-mlx","v1.8.0"))
        book["releases"]["executorch-mlx","v1.8.0"] = dict(order=[2],label="v1.8.1")
        self.assertEqual(("1.8.1",None),bench.release_of(book,"executorch-mlx","v1.8.0"))

    def test_one_release_in_two_spellings(self):
        shipped = bench.read(HERE / "lists")
        for row in map(json.loads, (HERE / "testdata/tables/release-texts.jsonl").read_text(encoding="utf-8").splitlines()):
            with self.subTest(row):
                if "one" in row:
                    self.assertEqual(row["one"], bench.release_text(row["written"]))
                else:
                    (a, *first), (b, *second) = (bench.release_of(shipped, row["runtime"], row[k]) for k in "ab")
                    self.assertEqual((row["one_release"], row["builds"]), (a == b, first + second))
        self.assertNotEqual(bench.release_text("b13368"), bench.release_text("b13368-snapdragon"))
        self.assertEqual(("version-2", ""), (bench.release_text("version-2"), bench.release_text(None)))
        self.put("releases", dict(runtime="a", release="v0.21.0", label="theirs"), dict(runtime="a", release="b13368"), dict(runtime="a", release="b13368-snapdragon"))
        self.put("releases", dict(runtime="a", release="0.21.0", label="mine"), folder=self.mine)
        lines = bench.read(self.root, self.mine)["releases"]
        self.assertEqual(3, len(lines))
        self.assertEqual([("a", "v0.21.0"), ("a", "b13368"), ("a", "b13368-snapdragon")], list(lines))
        for name in ("v0.21.0", "0.21.0"):
            self.assertEqual("mine", lines["a", name]["label"])
            self.assertEqual("mine", lines.get(("a", name))["label"])
            self.assertIn(("a", name), lines)
        self.assertNotIn(("a", "0.21"), lines)
        self.assertEqual("none", lines.get(("b", "0.21.0"), "none"))
        self.assertEqual({}, lines.get(("a", None), {}))
        with self.assertRaises(KeyError):
            lines["a", "0.21"]
        lines["a", "v3"] = added = {"label": "added by a program"}
        self.assertIs(added, lines.get(("a", "v3")))
        del lines["a", "v0.21.0"]
        self.assertNotIn(("a", "0.21.0"), lines)
        self.put("releases", dict(runtime="a", release="v1.0"), dict(runtime="a", release="1.0"))
        with self.assertRaisesRegex(bench.BrokenList, "releases.jsonl:2: duplicate key"):
            bench.read(self.root)

    def test_a_mark_twice_in_one_line(self):
        self.put("models", MODEL)
        path = self.put("files", dict(FILE, mark="name:a/b/c", also=["name:a/b/c", "name:a/b/d"]))
        lists = bench.read(self.root)
        self.assertEqual(["name:a/b/d"], lists["files"]["f"]["also"])
        self.assertEqual([f"""{path}:1: "also" repeats 'name:a/b/c', which the line has already. Take it out of "also"."""], lists.faults)

    def test_keys_of_the_lists_of_words(self):
        self.put("notes", dict(title="How to read this", text="Higher is faster."))
        self.put("words", dict(text="context *", place="details"))
        lists = bench.read(self.root)
        self.assertEqual(([], ["How to read this"], ["context *"]), (lists.faults, list(lists["notes"]), list(lists["words"])))

    def test_the_tables_of_a_note(self):
        self.put("machines", dict(id="desk", label="Desk", kind="Mac"))
        for table, fault in ((dict(kind=["Android"], one_day=False), ""), (dict(machine=["desk"]), ""), (dict(machine=["desk"], kind=["Mac"], one_day=True), ""),
                             (dict(machine=["dsk"]), "unknown machine 'dsk'"), *((t, "invalid table") for t in (
                                 {}, [], dict(one_day=True), dict(kind=["Mac"]), dict(machine=[]), dict(machine="desk"), dict(machine=["desk"], kind=[]), dict(machine=["desk"], one_day=1)))):
            with self.subTest(table=table):
                self.put("notes", dict(title="A", text="B", table=table))
                lists = bench.read(self.root)
                self.assertEqual((fault in "\n".join(lists.faults), len(lists.faults), len(lists["notes"])), (True, bool(fault), not fault))

    def test_a_note_follows_its_machine(self):
        """A machine that falls out takes the line of the note with it, and the line before that one stands again."""
        note = dict(title="A", text="B")
        self.put("machines", dict(id="desk", label="Desk", kind="Mac"))
        self.put("notes", note)
        self.put("machines", dict(id="lap", label="Lap", defaults=[{}]), folder=self.mine)
        self.put("notes", dict(note, table=dict(machine=["lap"])), folder=self.mine)
        lists = bench.read(self.root, self.mine, broken="keep")
        self.assertEqual((list(lists["machines"]), lists["notes"]["A"]), (["desk"], note))
        self.assertIn("unknown machine 'lap'", "\n".join(lists.faults))
        self.put("notes", dict(note, mark="x"), folder=self.mine)          # a field without a meaning here is kept
        self.assertEqual(bench.read(self.root, self.mine, broken="keep")["notes"]["A"], dict(note, mark="x"))

    def test_letter_only_true_in_the_head(self):
        good = dict(text="mixed", place="head", letter=True)
        self.put("words", good)
        lists = bench.read(self.root)
        with self.subTest(valid=True):
            self.assertEqual((lists.faults, lists.notes), ([], []))
            self.assertEqual(lists["words"]["mixed"], good)
        for edit in [dict(place="details"), *(dict(letter=x) for x in (False, None, 1, "true"))]:
            with self.subTest(edit=edit):
                self.put("words", dict(good, **edit))
                lists = bench.read(self.root)
                self.assertIn("letter", "\n".join(lists.faults))
                self.assertNotIn("mixed", lists["words"])

    def test_bad_optional_fields(self):
        good, bad = dict(MODEL, also=["old"]), [dict(MODEL, id="x", also=None), dict(MODEL, id="y", also={"a": 1}), dict(MODEL, id="z", base={})]
        path = self.put("models", good, *bad, dict(MODEL, id="last", another=1))
        self.put("runtimes", dict(RUNTIME, runner="matrix", also=["old"]))
        for broken in ("stop", "keep"):
            lists = bench.read(self.root, broken=broken)
            self.assertEqual((["m", "last"], 4), (list(lists["models"]), len(lists.faults)))
            self.assertIn(f"{path}:4: invalid base", "\n".join(lists.faults))
            self.assertIn(f"{path}:5: models has no field 'another'. It is kept.", lists.notes)
        self.assertEqual("m", lists.model_of("old"))
        for text in ("1e999", "NaN"):
            (self.root / "widths.jsonl").write_text('{"machine":"a","processor":"b","measure":"c","task":"d","percent":%s}\n' % text)
            with self.assertRaisesRegex(bench.BrokenList, "widths.jsonl:1: .*Use a finite number"):
                bench.read(self.root)

    def test_line_separator_inside_a_text(self):
        (self.root / "models.jsonl").write_bytes('{"id":"m","label":"a\u2028b"}\r\n{"id":"n"}\r\n'.encode())
        lists = bench.read(self.root)
        self.assertEqual("a\u2028b", lists["models"]["m"]["label"])
        self.assertIn("models.jsonl:2: missing label", lists.faults[0])

    def test_one_content_in_two_models(self):
        self.put("models", MODEL, dict(MODEL, id="n"))
        path = self.put("files", dict(FILE, mark="name:a"), dict(FILE, id="b", model="n", mark="name:a", **{"with": {"draft": "x"}}))
        with self.assertRaisesRegex(bench.BrokenList, f"{re.escape(str(path))}:2: duplicate mark"):
            bench.read(self.root)

    def test_bad_text(self):
        path = self.put("extra", '{"id":"n","x":NaN}')
        path.write_bytes(path.read_bytes() + b'{"id":"\xff"}\n{"id":"ok"}')
        lists = bench.read(self.root, broken="keep")
        self.assertEqual(["ok"], list(lists["extra"]))
        self.assertIn("column 15", lists.faults[0])
        self.assertIn("Save as UTF-8", lists.faults[1])

    def test_bad_lines(self):
        path = self.put("models", '{"id":}', '  []', {}, {"id": "bad"}, MODEL,
                        dict(MODEL, label="duplicate"), dict(MODEL, id="last"))
        with self.assertRaises(bench.BrokenList) as caught:
            bench.read(self.root)
        lines = str(caught.exception).splitlines()
        self.assertEqual(3, len(lines))
        self.assertIn(f"{path}:1: column 7 has invalid JSON", lines[0])
        self.assertIn(f"{path}:2: column 3 needs a JSON object. Use braces.", lines[1])
        self.assertEqual(f"{path}:6: duplicate key 'm'. Use a different key.", lines[2])
        lists = bench.read(self.root, broken="keep")
        self.assertEqual(["m", "last"], list(lists["models"]))
        self.assertEqual(MODEL, lists["models"]["m"])
        for n, words in enumerate(["column 7", "column 3 needs a JSON object", "id",
                                   "missing label", "duplicate key 'm'"], 1):
            self.assertIn(f"{path}:{6 if n == 5 else n}: ", lists.faults[n - 1])
            self.assertIn(words, lists.faults[n - 1])

    def test_bad_references(self):
        self.put("models", MODEL)
        self.put("files", FILE)
        self.put("models", {"id": "m", "out": True}, folder=self.mine)
        self.put("facts", FACT, dict(FACT, id="aside", apart=False))
        self.put("columns", dict(COLUMN, id="a", when={"x": 1}),
                 dict(COLUMN, id="b", when={"aside": 1}), COLUMN,
                 dict(COLUMN, id="c", when={"size": "2"}))
        with self.assertRaisesRegex(bench.BrokenList, "unknown fact 'x'"):
            bench.read(self.root, self.mine)
        lists = bench.read(self.root, self.mine, broken="keep")
        self.assertFalse(lists["files"])
        self.assertEqual(["small"], list(lists["columns"]))
        for words in ["unknown model 'm'", "unknown fact 'x'", '"apart":false', 'same "when"']:
            self.assertIn(words, "\n".join(lists.faults))

    def test_same_when(self):
        self.put("facts", FACT, dict(FACT, id="a"))
        self.put("columns", dict(COLUMN, when={"size": 2, "a": True}),
                 dict(COLUMN, id="b", when={"a": "true", "size": 2.0}))
        lists = bench.read(self.root)
        self.assertEqual(["small"], list(lists["columns"]))
        self.assertIn('same "when"', lists.faults[0])

    def test_required(self):
        for name, row, fields in [
            *((n, MODEL, "id label") for n in "models machines processors tasks views asides".split()),
            ("measures", dict(MODEL, digits=0), "id label digits"),
            ("widths", dict(machine="a", processor="b", measure="c", task="d", percent=5),
             "machine processor measure task percent"),
            ("answers", dict(mark="a", ok=True), "mark ok"),
            ("options", dict(id="x", value=False), "id value"),
            ("allowances", dict(id="a", fact="size"), "id"),
            ("reasons", dict(machine="a", processor="b", runtime="r", model="m", text="None"),
             "machine processor runtime model text"),
            ("usuals", dict(fact="a", runtime="*", machine="*", usual=False), "fact runtime machine usual"),
            ("releases", dict(runtime="a", release="b"), "runtime release"),
            ("sets", dict(set="a"), "set"), ("publishers", dict(id="a"), "id"),
            ("files", FILE, "id model kind from"),
            ("facts", FACT, "id label apart"),
            ("columns", COLUMN, "id label when"),
            ("runtimes", dict(RUNTIME, runner="matrix"), "id label kinds"),
        ]:
            for field in fields.split():
                with self.subTest(name=name, field=field):
                    bad = row.copy()
                    del bad[field]
                    path = self.put(name, bad)
                    lists = bench.read(self.root)
                    self.assertFalse(lists[name])
                    self.assertIn(f"{path}:1: missing", lists.faults[0])
                    self.assertIn(f'"{field}"', lists.faults[0])
                    path.unlink()

    def test_types(self):
        self.put("runtimes", dict(RUNTIME, run=["x"]), dict(RUNTIME, id="b", reads={}),
                 dict(RUNTIME, id="c", kinds=[[]], runner="matrix"))
        self.put("files", dict(FILE, model=[]), dict(FILE, id="g", facts=[]))
        self.put("facts", dict(FACT, apart="false"))
        self.put("columns", dict(COLUMN, when=[]))
        lists = bench.read(self.root)
        self.assertEqual(7, len(lists.faults))
        self.assertEqual(2, sum('both "run" and "reads"' in f for f in lists.faults))
        self.assertFalse(any(lists.values()))

    def test_cli(self):
        def run(*args):
            return subprocess.run([sys.executable, "-B", str(HERE / "read_lists.py"), *args],
                                  env=dict(os.environ, BENCH_MINE=str(self.mine)),
                                  capture_output=True, encoding="utf-8")
        missing = str(self.root / "missing")
        result = run("check", missing)
        self.assertEqual(0, result.returncode)
        self.assertIn(f"{missing} is missing", result.stdout)
        self.put("files", FILE, {})
        result = run("check", str(self.root), missing)
        self.assertEqual(1, result.returncode)
        for words in ["files.jsonl:1", "unknown model 'm'", "files.jsonl:2", "is missing"]:
            self.assertIn(words, result.stdout)
        self.put("models", "{")
        result = run("check", str(self.root))
        self.assertNotEqual(0, result.returncode)
        self.assertIn("models.jsonl:1: column 2 has invalid JSON", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        result = run("column", "bits=4", "kv_cache=8bit")
        self.assertEqual(0, result.returncode)
        self.assertEqual("4 bit, KV cache 8bit", json.loads(result.stdout)["label"])


class Columns(unittest.TestCase):
    def setUp(self):
        self.lists = bench.read(HERE / "lists")

    def column(self, **facts):
        return bench.column_of(self.lists, facts)

    def test_usual(self):
        for bits in (4, 4.0, "4"):
            for draft in (False, "false"):
                self.assertEqual(bench.Column("4bit", "4 bit", True, {"bits": "4"}),
                                 self.column(system="x", draft=draft, bits=bits, context="usual"))
        self.assertEqual("8bit", self.column(bits=8).id)

    def test_first_content(self):
        self.assertEqual("bits bits_told draft reply context thinking kv_cache gpu_help cooled own_build prompt ynnpack threads rest draft_kind draft_most build system unit".split(),
                         list(self.lists["facts"]))
        columns = []
        kinds = [({}, "", ""), (dict(draft=True), "+draft", ", with a draft model"),
                 (dict(reply="first"), "+first", ", first reply"),
                 (dict(draft=True, reply="first"), "+draft+first", ", with a draft model, first reply"),
                 (dict(reply="after start-up"), "+after-start-up", ", first reply after a start-up run")]
        for extra, suffix, words in kinds:
            for bits in (4, 8):
                col = self.column(bits=bits, **extra)
                self.assertTrue(col.listed)
                self.assertEqual(f"{bits}bit{suffix}", col.id)
                self.assertEqual(f"{bits} bit{words}", col.label)
                columns.append(col.id)
        # The same with a context that is not a usual one: two runtimes with one length share a column, and two lengths stay apart.
        for extra, suffix, words in kinds:
            for bits in (4, 8):
                name = f"{bits}bit{suffix}+context"
                for tokens in (2523, 4123):
                    col = self.column(bits=bits, context=tokens, **extra)
                    self.assertEqual((True, f"{name}|context={tokens}", f"{bits} bit{words}, context ({tokens})"), (col.listed, col.id, col.label))
                columns.append(name)
                without = {**self.lists, "columns": {k: v for k, v in self.lists["columns"].items() if k != name}}
                self.assertFalse(bench.column_of(without, dict(extra, bits=bits, context=4123)).listed)
        self.assertEqual(columns, list(self.lists["columns"]))
        defaults = dict(reply="later", context="usual", thinking=False, kv_cache="usual", gpu_help=False,
                        cooled=False, prompt="usual", own_build=False, bits_told=False, draft=False, unit="a", system="b")
        self.assertEqual(self.column(bits=4), self.column(bits=4, **defaults))
        beside = {"unit", "system", "thinking", "own_build", "bits_told"}
        self.assertEqual(self.column(bits=4), self.column(bits=4, **dict.fromkeys(beside, "other")))
        for fact in defaults.keys() - beside:
            self.assertIn(fact, self.column(bits=4, **{fact: "other"}).facts)
            self.assertEqual(self.column(bits=4), self.column(bits=4, **{fact: "usual"}))
        col = self.column(bits=4, draft=True, reply="first", kv_cache="8bit")
        self.assertFalse(col.listed)
        self.assertEqual("4 bit, with a draft model, first reply, KV cache 8bit", col.label)

    def test_list_defaults(self):
        self.lists["usuals"] = {("context", "r", "*"): {"usual": [512, "1024"]}}
        for value in (None, "512", 1024, "usual"):
            self.assertEqual("4bit", bench.column_of(self.lists, dict(bits=4, context=value), "r").id)
        self.assertEqual("4bit", bench.column_of(self.lists, dict(bits=4), "r").id)
        self.assertNotEqual("4bit", bench.column_of(self.lists, dict(bits=4, context=2048), "r").id)

    def test_the_first_sets_of_one_mac(self):
        """Only Mac16,9 groups the 1,024-token context reserved by early LiteRT-LM runs in the standard column."""
        for machine, name in (("Mac16,9", "4bit"), ("iPhone18,1", "4bit+context|context=1024"), ("Another Mac", "4bit+context|context=1024")):
            self.assertEqual(name, bench.column_of(self.lists, dict(bits=4, context=1024), "litert-lm", machine).id)

    def test_usuals(self):
        keys = [("context", "*", "*"), ("context", "*", "m"),
                ("context", "r", "*"), ("context", "r", "m")]
        self.lists["usuals"] = {k: {"usual": i} for i, k in enumerate(keys)}
        for usual, (runtime, machine) in enumerate([(None, None), ("a", "m"), ("r", "b"), ("r", "m")]):
            def column(value):
                return bench.column_of(self.lists, dict(bits=4, context=value, unit="x"), runtime, machine)
            self.assertEqual("4bit", column(str(usual)).id)
            self.assertNotEqual("4bit", column(usual + 1).id)
        del self.lists["usuals"][keys[-1]]
        self.assertEqual("4bit", bench.column_of(self.lists, dict(bits=4, context=2), "r", "m").id)

    def test_missing_is_not_wild(self):
        self.lists["columns"]["any"] = dict(COLUMN, id="any", when={"bits": "*"})
        self.assertFalse(self.column().listed)

    def test_specificity(self):
        self.assertEqual("8bit+draft", self.column(bits=8, draft=True).id)
        one, two = self.column(bits=8, draft="x"), self.column(bits=8, draft="y")
        self.assertEqual(("8bit+draft|draft=x", True), (one.id, one.listed))
        self.assertTrue(one.label.endswith(" (x)"))
        first, last = self.column(bits=4, draft=True), self.column(bits="16")
        self.assertEqual([first, one, two, last], bench.columns_in_order(self.lists, [last, two, one, first]))
        self.lists["columns"]["both"] = dict(COLUMN, id="both", when={"draft": True, "bits": 4.0})
        self.assertEqual("both", self.column(bits="4", draft="true").id)
        self.assertEqual("4bit+draft|draft=x", self.column(bits=4, draft="x").id)
        self.assertEqual("x", self.column(bits=4, draft="x").facts["draft"])
        self.assertFalse(self.column(bits=4, draft=True, kv_cache=1).listed)
        self.assertFalse(self.column(bits=4, unknown=False).listed)

    def test_exact_fact_set(self):
        self.lists["columns"] = {"x": dict(COLUMN, id="x", when={"bits": 4, "draft": "*"})}
        self.assertFalse(self.column(bits=4).listed)
        self.assertFalse(self.column(bits=4, context=1).listed)
        self.assertFalse(self.column(bits=4, draft=True, kv_cache=1).listed)
        self.assertFalse(self.column(bits=8, draft=True).listed)

    def test_missing(self):
        column = self.column()
        self.assertFalse(column.listed)
        self.assertEqual("bits not told", column.label)
        self.assertEqual({"bits": None}, column.facts)
        self.assertNotEqual(column.id, self.column(bits="None").id)
        # What does not apply, an empty text and the word usual make no column.
        for nothing in (None, "", "usual"):
            self.assertEqual(column.id, self.column(unknown=nothing).id)
            self.assertEqual(self.column(bits=4).id, self.column(bits=4, draft=nothing).id)
        self.assertEqual("bits not told", self.column(bits="").label)

    def test_words(self):
        self.lists["facts"]["size"] = FACT
        c = self.column(z=0, size=1, context=512, draft="x", a=False, bits=6)
        self.assertEqual("6 bit, with a draft model, context 512, Size 1, a false, z 0", c.label)

    def test_ids(self):
        c = self.column(bits=6, x="a,b=2 :/+#雪", y=True)
        self.assertEqual("bits=6+x=a%2Cb%3D2%20%3A%2F%2B%23\u96ea+y=true", c.id)
        self.assertEqual(c.id, self.column(y="true", x="a,b=2 :/+#雪", bits="6").id)
        self.lists["columns"][c.id] = dict(COLUMN, id=c.id)
        self.assertNotEqual(c.id, self.column(**c.facts).id)
        cases = [{"x": "1,y=2"}, {"x": "1", "y": "2"}, {"x=1,y": "2"},
                 {"x": "1&y=2"}, {"x": "1+y=2"}, {"x": "1-y-2"}, {"x": "[1]"}, {"x": [1]}]
        self.assertEqual(len(cases), len({self.column(**case).id for case in cases}))

    def test_order(self):
        ordered = [self.column(bits=4), self.column(bits=8), self.column(bits=4, draft="x"),
                   self.column(bits=2), self.column(bits=10), self.column(bits=4, draft="x", kv_cache=2),
                   self.column(bits=4, kv_cache="a"), self.column(bits=4, kv_cache="b"),
                   self.column(bits=4, a=1), self.column(bits=4, z=1)]
        self.assertEqual(ordered, bench.columns_in_order(self.lists, reversed(ordered)))

    def test_order_ties(self):
        first = self.column(bits=4, kv_cache="a")._replace(label="Z", facts={"kv_cache": "a", "bits": "4"})
        second = first._replace(id="b", label="A", facts={"bits": "4", "kv_cache": "b"})
        last = second._replace(id="a", label="B")
        self.assertEqual([first, second, last], bench.columns_in_order(self.lists, [last, second, first]))


class Edits(Folder):
    def test_runtime_overlay(self):
        entry = dict(RUNTIME, runner="matrix", about="x" * 301)
        self.put("runtimes", dict(RUNTIME, runner="matrix"))
        bench.add_line(self.mine, "runtimes", entry)
        self.assertEqual(entry, bench.read(self.root, self.mine)["runtimes"][entry["id"]])
        self.assertEqual(entry, bench.remove_line(self.mine, "runtimes", entry["id"]))
        bench.add_line(self.mine, "runtimes", {"id": entry["id"], "out": True})
        self.assertFalse(bench.read(self.root, self.mine)["runtimes"])
        self.assertTrue(bench.remove_line(self.mine, "runtimes", entry["id"])["out"])

    def test_long_runtime(self):
        row = dict(RUNTIME, runner="matrix", about="")
        row["about"] = "é" * (300 - len(json.dumps(row, separators=(",", ":"))))
        for suffix, file in [("", "runtimes.jsonl"), ("x", "runtimes/example-engine.json")]:
            entry = dict(row, about=row["about"] + suffix)
            path = self.root / file
            self.assertEqual(f"{path}:1", bench.add_line(self.root, "runtimes", entry))
            self.assertEqual(entry, bench.read(self.root)["runtimes"]["example-engine"])
            with self.assertRaisesRegex(ValueError, "duplicate key"):
                bench.add_line(self.root, "runtimes", entry)
            self.assertEqual(entry, bench.remove_line(self.root, "runtimes", "example-engine"))
            self.assertFalse(path.exists() and path.read_bytes())
        self.assertFalse(path.exists())
        with self.assertRaisesRegex(ValueError, "invalid runtime id. Use a file name"):
            bench.add_line(self.root, "runtimes", dict(entry, id="../outside", about="x" * 301))

    def test_composite_edits(self):
        for name, row, key in [
            ("usuals", dict(fact="size", machine="m", runtime="*", usual=0), ("size", "*", "m")),
            ("options", dict(id="across", value=[]), "across"),
            ("allowances", dict(id="longer", fact="size", up_to=2), "longer"),
            ("releases", dict(runtime="r", release="v", order=None, label="version 1"), ("r", "v")),
            ("reasons", dict(machine="m", processor="p", runtime="r", model="a", text="None"),
             ("m", "p", "r", "a")),
            ("sets", dict(set="trial", conditions={"size": 2}, purpose="cell"), "trial"),
            ("publishers", dict(id="example"), "example"),
        ]:
            bench.add_line(self.root, name, row)
            self.assertEqual({key: row}, bench.read(self.root)[name])
            with self.assertRaisesRegex(ValueError, "duplicate key"):
                bench.add_line(self.root, name, row)
            self.assertEqual(row, bench.remove_line(self.root, name, key))
            self.assertFalse(bench.read(self.root)[name])

    def test_broken_folder(self):
        path = self.put("models", "[]", MODEL)
        self.put("options", "{")
        before = path.read_bytes()
        for bad, words in [(MODEL, "duplicate key 'm'"), ([], "needs a JSON object"),
                           ({"id": "b"}, "missing label"), (dict(MODEL, x=float("inf")), "invalid entry")]:
            with self.assertRaisesRegex(ValueError, "models.jsonl:3: .*" + words):
                bench.add_line(self.root, "models", bad)
            self.assertEqual(before, path.read_bytes())
        row = dict(MODEL, id="b")
        bench.add_line(self.root, "models", row)
        self.assertEqual(row, bench.remove_line(self.root, "models", "b"))
        self.assertEqual(before, path.read_bytes())
        self.put("models", {"id": "m"})
        with self.assertRaisesRegex(ValueError, "models.jsonl:2: duplicate key 'm'"):
            bench.add_line(self.root, "models", MODEL)

    def test_bytes(self):
        path = self.root / "extra.jsonl"
        before = b'# comment\r\n\n {"id":"a"} \r\n# end'
        path.write_bytes(before)
        entry = {"id": "é"}
        self.assertEqual(f"{path}:5", bench.add_line(self.root, "extra", entry))
        self.assertTrue(path.read_bytes().startswith(before + b"\n"))
        self.assertEqual(entry, bench.remove_line(self.root, "extra", "é"))
        self.assertEqual(before + b"\n", path.read_bytes())
        bench.remove_line(self.root, "extra", "a")
        self.assertEqual(b"# comment\r\n\n# end\n", path.read_bytes())

    def test_refusals(self):
        path = self.put("models", MODEL)
        before = path.read_bytes()
        for name, entry, words in [
            ("models", MODEL, "models.jsonl:2: duplicate key 'm'"),
            ("models", {"id": "x"}, "missing label"),
            ("runtimes", RUNTIME, 'both "run" and "reads"'),
            ("columns", COLUMN, "unknown fact 'size'"),
            ("files", dict(FILE, model="x"), "unknown model 'x'"),
        ]:
            with self.assertRaisesRegex(ValueError, words):
                bench.add_line(self.root, name, entry)
        self.assertEqual(before, path.read_bytes())
        self.assertFalse((self.root / "columns.jsonl").exists())
        self.put("files", FILE, dict(FILE, id="g", model="x"))
        with self.assertRaisesRegex(ValueError, "files.jsonl:2: .*unknown model 'x'"):
            bench.remove_line(self.root, "files", "g")
        with self.assertRaisesRegex(ValueError, "no entry 'absent'"):
            bench.remove_line(self.root, "files", "absent")

    def test_references(self):
        self.put("models", MODEL)
        self.put("facts", FACT)
        self.put("files", FILE)
        for name, key in [("models", "m"), ("facts", "size")]:
            with self.assertRaisesRegex(ValueError, "used by 'f' at .*files.jsonl:1"):
                bench.remove_line(self.root, name, key)
        self.assertEqual(FILE, bench.remove_line(self.root, "files", "f"))
        self.put("columns", COLUMN)
        with self.assertRaisesRegex(ValueError, "used by 'small' at .*columns.jsonl:1"):
            bench.remove_line(self.root, "facts", "size")
        row = dict(machine="a", processor="b", measure="c", task="d", percent=5)
        bench.add_line(self.root, "widths", row)
        self.assertEqual(row, bench.remove_line(self.root, "widths", ("a", "b", "c", "d")))

    def test_composite_reference(self):
        self.put("measures", {"id": "c", "label": "Count", "digits": 0})
        self.put("widths", dict(machine="a", processor="b", measure="c", task="*", percent=5))
        with self.assertRaisesRegex(ValueError, "used by .*widths.jsonl:1"):
            bench.remove_line(self.root, "measures", "c")

    def test_personal(self):
        with patch.dict(os.environ, BENCH_MINE=str(self.mine)):
            bench.add_line(self.mine, "files", dict(FILE, model="qwen3-0.6b"))
            self.assertIn("f", bench.read()["files"])
            with self.assertRaisesRegex(ValueError, 'same "when"'):
                bench.add_line(self.mine, "columns", dict(COLUMN, when={"bits": 4}))

    def test_atomic(self):
        path = self.put("extra", {"id": "a"})
        before = path.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                bench.add_line(self.root, "extra", {"id": "b"})
            with self.assertRaisesRegex(OSError, "interrupted"):
                bench.remove_line(self.root, "extra", "a")
        self.assertEqual(before, path.read_bytes())

    def test_lock(self):
        subprocess.run([sys.executable, "-B", "-c",
                        "import os, sys, pathlib, read_lists\n"
                        "with read_lists._locked(pathlib.Path(sys.argv[1])): os._exit(0)",
                        str(self.root)], cwd=HERE, check=True)
        barrier = Barrier(2, timeout=120)

        def write(prefix):
            for i in range(5):
                barrier.wait()
                bench.add_line(self.root, "extra", {"id": prefix + str(i)})

        with ThreadPoolExecutor(max_workers=1) as pool:
            other = pool.submit(write, "a")
            write("b")
            other.result()
        self.assertEqual(10, len(bench.read(self.root)["extra"]))


class Shipped(unittest.TestCase):
    """The lists that come with the program agree with each other."""
    lists = Path(__file__).with_name("lists")

    def lines(self, name):
        return [json.loads(line) for line in (self.lists / name).read_text(encoding="utf-8").splitlines() if line]

    def test_executorch_gemma4(self):
        lists = bench.read(self.lists)
        file, = lists.files_for("executorch", "gemma-4-e2b-it")
        folder = "hf:mlboydaisuke/edge-llm-bench-executorch/gemma-4-E2B-it/"
        self.assertEqual(folder + "gemma-4-E2B-it-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte", file["from"])
        # The source changed its tokenizer after this export, so the address names the version.
        self.assertEqual({"tokenizer":"https://huggingface.co/google/gemma-4-E2B-it/resolve/3e22461f65e89153144f8adb70e3b8c2cc9845a7/tokenizer.json"}, file["with"])
        self.assertEqual(3964857088, file["bytes"])
        self.assertEqual("sha256:f1db0147579216e39dad7c747ebc9331fb44b9165330805ee2bb12a1a213f384", file["mark"])
        self.assertTrue(file.get("public", True))
        self.assertEqual(["executorch"], [e["id"] for e in lists.runtimes_for(file)])
        self.assertIn("ExecuTorch", lists["measures"]["decode_tps"]["about"])
        self.assertIn("all reply tokens", lists["notes"]["How speeds are timed"]["text"])

    def test_mixed_bits_have_a_letter(self):
        letters = [line for line in self.lines("words.jsonl") if "letter" in line]
        self.assertIn("*% * bit", [line["text"] for line in letters])
        for line in letters:
            self.assertIs(line["letter"], True, line)
            self.assertEqual(line["place"], "head", line)

    def test_a_machine_that_took_the_place_of_another_stands_before_it(self):
        """The order of the lines is the order on the page: the newer machine first, and the earlier one behind it, of the same kind."""
        rows = self.lines("machines.jsonl")
        order, seen = {m["id"]: n for n, m in enumerate(rows)}, []
        for m in rows:
            if "behind" in m:
                newer = rows[order[m["behind"]]]
                seen.append((m["id"], newer["id"]))
                self.assertLess(order[newer["id"]], order[m["id"]])
                self.assertEqual(newer["kind"], m["kind"])
        self.assertIn(("Mac16,9", "Mac17,14"), seen)

    def test_a_machine_that_no_line_names_has_the_usual_lengths_of_its_runtime(self):
        """The lengths that count as usual on a new machine are those that the list gives this runtime on any machine:
        without them two runtimes that start with different lengths would stand in two columns there."""
        usuals = {(u["runtime"], u["machine"]): u["usual"] for u in self.lines("usuals.jsonl") if u["fact"] == "context"}
        general, granted = usuals["*", "*"], {}
        for (runtime, machine), usual in usuals.items():
            if "*" not in (runtime, machine):
                granted.setdefault(runtime, set()).update(usual)
        self.assertGreater(len(granted), 5)
        for runtime, usual in granted.items():
            usual.discard(20)       # what an old tool wrote on one phone; nobody reserves 20 tokens
            if runtime == "litert-lm":
                usual.discard(1024)     # Keep the early Mac16,9 exception out of the default for new machines.
            with self.subTest(runtime=runtime):
                self.assertEqual(sorted(usual), usuals.get((runtime, "*"), general))

    def test_engine_and_runtime_aliases_agree_about_the_processor(self):
        engines = {json.loads(p.read_text(encoding="utf-8"))["id"]: json.loads(p.read_text(encoding="utf-8")) for p in (self.lists / "runtimes").glob("*.json")}
        seen = 0
        for line in self.lines("today_names.jsonl"):
            says = (engines.get(line["runtime"], {}).get("also") or {}).get(line.get("name"))
            if isinstance(says, str) and line.get("processor"):
                seen += 1
                self.assertEqual(line["processor"], says, line["id"])
        self.assertGreater(seen, 5)

    def test_a_name_of_several_contents_tells_the_part_they_hold_below_its_width(self):
        def parts(file):
            return {int(b): float(s) for b, s in re.findall(r"(\d+) bit (\d+(?:\.\d+)?)", file.get("make_up", "").split(";")[0])}
        files = self.lines("files.jsonl")
        for name in (f for f in files if f["mark"].startswith("name:")):
            same = [f for f in files if f["from"].rstrip("/") == name["from"].rstrip("/") and f["mark"].startswith("sha256:") and parts(f)]
            width = int(name["facts"]["bits"]) if name.get("facts", {}).get("bits", "").isdigit() else 0
            below = {b for f in same for b, s in parts(f).items() if b < width and s >= .1}
            self.assertEqual(below, {b for b, s in parts(name).items() if b < width and s >= .1}, name["id"])

    def test_every_file_that_was_measured_and_read_is_listed(self):
        marks = {m for f in self.lines("files.jsonl") for m in [f["mark"], *f["also"]]}
        self.assertIn("sha256:b808b328d845a600a33c5295f93d9217487317bd334dbc91b2a8d50e26e60ad0", marks)


class Times(unittest.TestCase):
    """How many times its value a number would be: a line of bounds says it, and what asks for the line gets it as it stands."""
    def read(self, *times):
        with TemporaryDirectory() as folder:
            row = dict(launch="a/1", measure="decode_tps", low=1, high=None, because="x", **{"for": "order"})
            lines = [json.dumps(dict(row, id=f"b{n}", **({} if t is None else {"times": t}))) for n, t in enumerate(times)]
            Path(folder, "bounds.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            Path(folder, "measures.jsonl").write_text('{"id": "decode_tps", "label": "Reply speed", "unit": "tokens/s", "better": "higher", "digits": 2}\n', encoding="utf-8")
            return bench.read(folder)
    def test_arrives_as_it_stands(self):
        lists = self.read(1.0425, 1, None)
        self.assertEqual([], lists.faults)
        self.assertEqual([], [n for n in lists.notes if "times" in n])
        self.assertEqual([1.0425, 1, None], [lists["bounds"][f"b{n}"].get("times") for n in range(3)])
        self.assertEqual("order", lists["bounds"]["b0"]["for"])
    def test_other_than_a_number_above_0(self):
        for wrong in (0, -1, "1.04", True, [1]):
            with self.subTest(wrong):
                fault, = self.read(wrong).faults
                self.assertIn("bounds.jsonl:1: ", fault)
                self.assertIn("times", fault)


class SharedPlatforms(unittest.TestCase):
    def test_what_every_mac_does(self):
        """Without these lines the nights of a Mac go on, but their first replies give no time again."""
        book = bench.read(HERE / "lists")
        asked = bench.platform_settings(book, "a Mac that no list names", "Mac")
        self.assertEqual({k: asked.get(k) for k in ("start_before", "keep_litert", "reply_wait")}, dict(start_before="same", keep_litert=True, reply_wait=None))
        for kind in ("Linux", "Windows", "Android", "iPhone"):
            self.assertNotIn("start_before", bench.platform_settings(book, "another", kind))


if __name__ == "__main__":
    unittest.main()
