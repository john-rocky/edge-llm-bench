#!/usr/bin/env python3
"""Compare the settings table with made-up releases and pages, without the network."""
import collections
import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import engine_defaults as defaults
import fastest_forms
import release_watch as watch


def found(name, newest, why=None):
    return watch.Found(name, name, [], newest, None, True, why, "", [])


class EngineDefaults(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        os.makedirs(os.path.join(self.root, "methodology"))
        self.pages = {}
        change = patch.object(watch, "said_by", self.said_by)
        change.start()
        self.addCleanup(change.stop)

    def said_by(self, cmd, what):
        if cmd[-1] not in self.pages:
            raise watch.NotRead(f"{what}: no answer")
        return self.pages[cmd[-1]]

    def test_all_engine_sources(self):
        counts, bare = collections.Counter(), []
        with open(os.path.join(defaults.ROOT, defaults.TABLE), encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
        for i, row in enumerate(rows, 2):
            refs = []
            for part, group in defaults.references(row, defaults.ROOT):
                if not group:
                    self.assertTrue(os.path.exists(os.path.join(defaults.ROOT, part.partition(":")[0])), part)
                for r in group:
                    self.assertFalse(os.path.exists(os.path.join(defaults.ROOT, r.path)), r)
                    self.assertIn(r.name, defaults.REPOS)
                refs.extend(group)
            counts.update({r.name for r in refs})
            if not refs:
                bare.append(i)
        self.assertEqual((len(rows), len(bare)), (127, 49))
        self.assertEqual(counts, {"litert-lm": 29, "llama.cpp": 25, "executorch": 7, "onnxruntime-genai": 7, "mlx-swift-lm": 4, "mlx-lm": 4, "mlx-vlm": 3})

    def test_which_versions(self):
        versions = defaults.versions(defaults.ROOT, {}, fastest_forms.table())
        self.assertIn("b13642", versions["llama.cpp"])
        self.assertIn("v1.6.0", versions["executorch"])
        self.assertIn("v0.17.1", versions["onnxruntime-genai"])
        self.assertNotIn("v0.33.0", versions["mlx-lm"])     # the core
        for directory in ("android", "windows", "ops", "matrices"):
            os.mkdir(os.path.join(self.root, directory))
        for path, tag in (("android/engine-pins.json", "b10-snapdragon"), ("windows/engine-pins.json", "b11-win-cpu-x64"),
                          ("ops/linux-engines.json", "b12"), ("ops/beside-pins.json", "b13")):
            (Path(self.root) / path).write_text(json.dumps({"llama.cpp": {tag: {}}}))
        (Path(self.root) / "matrices/test.cells").write_text("android llama.cpp m t engine-build=b14 beside=b15 # beside=b99\n")
        latest = found("llama.cpp", "b16")._replace(pins=["b9"])
        versions = defaults.versions(self.root, {latest.name: latest}, [])
        self.assertEqual(versions["llama.cpp"], {f"b{i}" for i in range(9, 17)})

    def test_moved_changed_and_gone(self):
        def check(old, new, first=1, last=None):
            ref = defaults.Ref("llama.cpp", "b1", "file", first, last or first)
            return defaults.compare(ref, "b2", defaults.File(old), defaults.File(new))

        moved = check("a\nx = 3\ny = 2\nb", "x=3\n\ny = 2\na\nb", 2, 3)
        self.assertEqual((moved.why, moved.new.first, moved.new.last), ("", 1, 3))
        self.assertFalse(check("int x = 1;", "int y = 1;").why)
        for value in ("2", "-1", "AUTO", "1 + 1"):
            self.assertTrue(check("int x = 1;", f"int x = {value};").why)
        self.assertTrue(check('name = "a b"', 'name = "ab"').why)
        self.assertIsNone(check("a\nx=1\nb", "a\nb", 2).new)
        self.assertTrue(check("a\nx=1\nb\nx=1", "a\nx=2\nb\nx=1", 2).why)
        for condition, indent in (("#ifdef ARM", ""), ("if (ARM) {", "  "), ("if ARM:", "  ")):
            before = condition + "\n" + indent + "a\n" + indent + "x=1"
            changed = check(before, before.replace("ARM", "OTHER"), 3)
            self.assertEqual(changed.why, "condition changed")
            self.assertIn("OTHER", changed.after)
        self.assertTrue(check("x=1", "#if ARM\nx=1\n#endif").why)
        self.assertFalse(check("x=1", "#if ARM\ny=2\n#endif\nx=1").why)

    def settings_table(self):
        path = Path(self.root) / defaults.TABLE
        path.write_text("runtime\tsetting\twe_pass\tmakers_default\twhere\tsource\tnames\n"
                        "llama.cpp\tthreads\t4\t2\tCPU\tb1 and b2 run.py:1, ours/run.py:2\t-t\n"
                        "llama.cpp\tcache\tunset\ton\tCPU\tb1 run.py:2\t-cache\n"
                        "llama.cpp\tstep\t16\t8\tCPU\tb1 run.py:3,4-5\t-s\n"
                        "llama.cpp\tmask\t4\t0\tCPU\tours/run.py:1\t-m\n")
        (Path(self.root) / "ours").mkdir()
        (Path(self.root) / "ours/run.py").touch()
        (Path(self.root) / "run.py").touch()      # explicit version still names the maker's file
        url = "https://raw.githubusercontent.com/ggml-org/llama.cpp/"
        self.pages[url + "b1/run.py"] = self.pages[url + "b2/run.py"] = "t=2\nc=on\ns=8\na\nb"
        self.pages[url + "b3/run.py"] = "header\nt=3\nc=off\ns=8\na\nb"
        return path

    def test_morning_and_take_defaults(self):
        path = self.settings_table()
        with patch.object(watch, "look", side_effect=AssertionError("asked twice")):
            words = defaults.report(self.root, [found("llama.cpp", "b3")])
        self.assertEqual(len(words), 1)
        self.assertLess(words[0].index("cache"), words[0].index("threads"))
        self.assertIn("engine_defaults.py", words[0])
        self.assertEqual(words[0].count("b3"), 1)
        r, bare = defaults.read(self.root, {"llama.cpp": ["b2", "b3"]})
        self.assertEqual(bare, ["5 llama.cpp mask"])
        self.assertEqual([x.old.tag for x in r[1].changes], ["b1", "b2"])
        unread, _ = defaults.read(self.root, {"llama.cpp": ["b4"]})
        self.assertFalse(defaults.take(self.root, r + unread, []))
        old = path.read_text().splitlines()
        self.assertEqual(defaults.take(self.root, r, []), [4])
        self.assertEqual(path.read_text().splitlines()[:3], old[:3])
        self.assertIn("b3 run.py:4,5-6", path.read_text())
        r, _ = defaults.read(self.root, {"llama.cpp": ["b3"]})
        self.assertEqual(defaults.take(self.root, r, [2]), [2])
        self.assertIn("b3 run.py:2, ours/run.py:2", path.read_text())
        self.assertEqual(path.read_text().splitlines()[2], old[2])

    def test_two_projects_and_commits(self):
        path = Path(self.root) / defaults.TABLE
        path.write_text("runtime\tsetting\twe_pass\tsource\nMLX\treply limit\t20\tmlx-lm bd0c171 a.py:1, mlx-swift-lm e186200 b.swift:2\n")
        targets = {"mlx-lm": ["v0.32.2"], "mlx-swift-lm": ["3.33.0"]}
        url = "https://api.github.com/repos/ml-explore/"
        python = url + "mlx-lm/compare/bd0c171...v0.32.2?per_page=1"
        swift = url + "mlx-swift-lm/compare/e186200...3.33.0?per_page=1"
        self.pages[swift] = json.dumps({"status": "behind"})
        self.pages[python] = json.dumps({"status": "ahead", "base_commit": {"sha": "bd0c171" + "0" * 33}})
        for tag in ("bd0c171" + "0" * 33, "v0.32.2"):
            self.pages[f"https://raw.githubusercontent.com/ml-explore/mlx-lm/{tag}/a.py"] = "limit=20"
        reviews, bare = defaults.read(self.root, targets)
        self.assertEqual(([x.name for x in reviews], bare), (["mlx-lm"], []))
        del self.pages[swift]
        self.assertFalse(defaults.take(self.root, defaults.read(self.root, targets)[0], []))
        self.assertEqual(defaults.take(self.root, reviews, []), [2])
        self.assertIn("mlx-lm v0.32.2 a.py:1, mlx-swift-lm e186200 b.swift:2", path.read_text())

    def test_no_answer_and_a_missing_file(self):
        path = self.settings_table()
        old = path.read_bytes()
        words = defaults.report(self.root, [found("llama.cpp", "b4")])
        self.assertIn("not looked at", words[0])
        self.assertIn("threads", words[0])
        self.assertEqual(defaults.report(self.root, [found("llama.cpp", "b2")]), [])

        def missing(cmd, what):
            if "/b4/" in what:
                raise watch.NotRead("curl exit 22: 404")
            return self.said_by(cmd, what)

        with patch.object(watch, "said_by", missing):
            r, _ = defaults.read(self.root, {"llama.cpp": ["b4"]})
        self.assertEqual(r[0].changes[0].why, "file gone")
        with self.assertRaises(ValueError):
            defaults.take(self.root, r, [2])
        self.assertEqual(path.read_bytes(), old)

    def test_one_line(self):
        path = self.settings_table()
        url = "https://raw.githubusercontent.com/ggml-org/llama.cpp/"
        self.pages[url + "b4/run.py"] = self.pages[url + "b3/run.py"]
        latest = found("llama.cpp", "b4")._replace(pins=["b3"])
        path.write_text(path.read_text().replace("step\t16\t8\tCPU\tb1 run.py:3,4-5", "threads\t8\t2\tGPU\tb1 run.py:1"))
        words, = defaults.report(self.root, [latest])
        self.assertIn("llama.cpp b3 and b4", words)
        self.assertEqual(words.count("threads"), 1)
        self.assertIn("left to the engine", words)
        self.assertNotIn("(2)", words)
        with path.open("a") as fh:
            for i in range(40):
                fh.write(f"llama.cpp\toption-{i}\t4\t2\tCPU\tb1 run.py:1\t-t\n")
        words, = defaults.report(self.root, [latest])
        self.assertLessEqual(len(words), 300)
        self.assertIn(f"{40 - words.count('option-')} more", words)
        self.assertIn("engine_defaults.py", words)
        with patch.object(defaults, "read", side_effect=RuntimeError("broken\n" + "x" * 500)):
            words, = defaults.report(self.root, [latest])
        self.assertLessEqual(len(words), 300)
        self.assertIn("broken", words)
        self.assertNotIn("\n", words)

    def test_partial_reading(self):
        self.settings_table()
        latest = found("llama.cpp", "b4")._replace(pins=["b3"])
        words, = defaults.report(self.root, [latest])
        self.assertEqual(words.count("llama.cpp"), 1)
        self.assertEqual(words.count("cache"), 1)
        self.assertLess(words.index("cache"), words.index("not looked at"))
        self.assertIn("b4", words.partition("not looked at")[2])
        words, = defaults.report(self.root, [found("llama.cpp", None, "no answer")._replace(pins=["b3"])])
        self.assertIn("llama.cpp b3: ", words)
        self.assertIn("llama.cpp: latest release", words.partition("not looked at")[2])
        releases = [found("llama.cpp", None, "no answer"), found("uzu", None, "no answer")]
        words, = defaults.report(self.root, releases)
        self.assertIn("llama.cpp", words)
        self.assertNotIn("uzu", words)
        with patch.object(defaults, "ROOT", self.root), patch.object(watch, "look", return_value=releases), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(defaults.main([]), 2)
            self.assertIn("no answer", out.getvalue())

    def test_local_versions(self):
        path = self.settings_table()
        with patch.object(defaults, "ROOT", self.root), patch.object(watch, "look", side_effect=AssertionError("network")), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            for runtime in ("LiteRT-LM", "ExecuTorch"):
                path.write_text("runtime\tsetting\twe_pass\tmakers_default\twhere\tsource\n"
                                f"{runtime}\tcache\tunset\ton\tCPU\tv1.1 run.py:1\n")
                folder = Path(self.root) / defaults.REPOS[runtime.lower()].replace("/", "__")
                for tag, value in (("v1.0", "off"), ("v1.1", "on"), ("v1.2", "on")):
                    (folder / tag).mkdir(parents=True)
                    (folder / tag / "run.py").write_text("cache=" + value)
                args = ["--makers", self.root]
                self.assertEqual(defaults.main(args + ["--version", runtime, "v1.0"]), 0)
                self.assertIn("cache=off", out.getvalue())
                self.assertEqual(defaults.main(args + ["--take"]), 0)
                self.assertIn("v1.2 run.py:1", path.read_text())

    def test_program(self):
        self.settings_table()
        file = Path(self.root) / "report.json"
        with patch.object(defaults, "ROOT", self.root), patch.object(watch, "look", return_value=[found("llama.cpp", "b3")]) as look, \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(defaults.main(["--json", str(file)]), 0)
            self.assertRegex(out.getvalue(), r"t=2 +\| +2  t=3")
            self.assertEqual(json.loads(file.read_text())["reviews"][0]["changes"][0]["new"]["first"], 2)
            out.seek(0)
            out.truncate()
            self.assertEqual(defaults.main(["--version", "llama.cpp", "b2"]), 0)
            self.assertEqual(len(out.getvalue().splitlines()), 1)
            self.assertEqual(defaults.main(["--version", "llama.cpp", "b4", "--json", str(file)]), 2)
            self.assertIn("no answer", out.getvalue())
            self.assertTrue(json.loads(file.read_text())["not_read"])
            look.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
