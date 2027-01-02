#!/usr/bin/env python3
"""The test driver on small files, and the parts of each real file."""
import collections
import concurrent.futures
import gzip
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import every_test_runs

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
RUNS = Path("results/summary/device-runs.csv")
TEST = """import os
import unittest
import in_parts

class Letters(unittest.TestCase):
    def test_a(self):
        print("first")

    def test_b(self):
        self.fail("red")

    @unittest.skip("away")
    def test_c(self):
        self.fail()

    def test_d(self):
        os._exit(0)

if __name__ == "__main__":
    raise SystemExit(in_parts.main())
"""


class Driver(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = self.root / "scripts/example.py"
        self.script.parent.mkdir()
        self.script.write_text(TEST)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"PYTHONPATH": str(SCRIPTS)}     # a hook names the real repository there
        self.env.pop("BENCH_TEST_COMPILED", None)

    def call(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", self.script, *args], cwd=self.root, env=self.env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertEqual(p.returncode, code, p.stdout)
        return p.stdout

    def test_parts(self):
        self.assertEqual(self.call("--names", "--part", "2/2").splitlines(), ["Letters.test_b", "Letters.test_d"])
        self.assertIn("2 of 2 cases ran", self.call("--jobs", "2", "--part", "1/2"))
        said = self.call("-v", "Letters.test_a")
        self.assertIn("test_a", said)
        self.assertIn("1 of 1 cases ran", said)
        self.assertIn("Letters.test_b", self.call("--part", "2/4", "--jobs", "2", code=1))
        self.assertIn("empty", self.call("--names", "--part", "5/5", code=2))
        for part in ("0/2", "2/1", "1/0", "no"):
            self.call("--part", part, code=2)
        self.call("--jobs", "0", code=2)

    def test_exit_zero_in_the_middle(self):
        said = self.call("Letters.test_d", code=1)
        self.assertIn("0 of 1 cases ran", said)
        self.assertIn("Letters.test_d", said)
        said = self.call("--jobs", "2", "Letters.test_a", "Letters.test_d", code=1)
        self.assertIn("1 of 2 cases ran", said)
        self.assertIn("Letters.test_d", said)
        stopped = self.call("-f", "Letters.test_b", "Letters.test_a", code=1)
        self.assertIn("1 of 2 cases ran", stopped)
        self.assertIn("Did not run: Letters.test_a", stopped)

    def test_named(self):
        self.script.write_text("""import in_parts

def run(names):
    for name in names:
        print("ran", name)
    return int("four" in names)

if __name__ == "__main__":
    raise SystemExit(in_parts.main(["one", "two", "three", "four"], run))
""")
        self.assertEqual(self.call("--names", "--part", "1/2"), "one\nthree\n")
        said = self.call("--part", "2/2", "--jobs", "2", code=1)
        for word in ("ran two", "ran four", "2 of 2 cases ran"):
            self.assertIn(word, said)

    def test_cache(self):
        cache = self.root / "compiled"
        other = self.root / "other"
        other.mkdir()
        (other / "sitecustomize.py").write_text("import os\nos.cpu_count = lambda: 4\n")
        self.env.update(BENCH_TEST_COMPILED=str(cache), PYTHONPATH=os.pathsep.join((str(other), str(SCRIPTS))))
        source = b"def fail():\n    raise ValueError('here')\n"
        self.script.write_text("""import in_parts
import subprocess
import sys
in_parts.once()
code = 'import os, sample, in_parts; assert os.cpu_count() == 4; sample.fail()'
sys.exit(subprocess.call([sys.executable, '-B', '-c', code], cwd=sys.argv[1]))
""")

        def check(name):
            folder = self.root / name
            folder.mkdir()
            path = folder / "sample.py"
            path.write_bytes(source)
            said = self.call(str(folder), code=1)
            self.assertIn(f'File "{path}", line 2', said)
            self.assertIn("ValueError: here", said)
            self.assertNotIn("Error in sitecustomize", said)

        check("one")
        file, = cache.glob(hashlib.sha1(source).hexdigest() + ".*")
        good = file.read_bytes()
        stamp = file.stat().st_mtime_ns
        check("two")
        self.assertEqual(file.stat().st_mtime_ns, stamp)
        file.write_bytes(good[:12])
        check("three")
        self.assertGreater(file.stat().st_size, 12)

    def test_small(self):
        for name in ("in_parts.py", "frozen_records.py", "testdata/once/sitecustomize.py"):
            target = self.script.parent / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SCRIPTS / name, target)
        runs = self.root / RUNS
        runs.parent.mkdir(parents=True)
        runs.write_text("large")
        sample = self.script.parent / "testdata/records" / RUNS.with_suffix(".csv.gz")
        sample.parent.mkdir(parents=True)
        sample.write_bytes(gzip.compress(b"small"))
        for root, value in ((self.root, "real"), (sample.parents[2], "old")):
            (root / "matrices").mkdir()
            (root / "matrices/list.cells").write_text(value)
        edit = self.script.with_name("edit.py")
        edit.write_text("word = 'old'")
        self.script.write_text("""import in_parts
import os
from pathlib import Path
import subprocess
import sys
import unittest

class Small(unittest.TestCase):
    def test_copy(self):
        import edit
        self.assertEqual(edit.word, "new")
        self.assertEqual(Path(edit.__file__).resolve().parent, Path.cwd() / "scripts")
        self.assertEqual(Path("results/summary/device-runs.csv").read_text(), "small")
        cells = Path("matrices/list.cells")
        self.assertEqual(cells.read_text(), "real")
        self.assertEqual(cells.resolve().parent, Path.cwd() / "matrices")
        subprocess.run(["git", "rev-parse", "HEAD"], check=True)
        subprocess.run([sys.executable, "-B", "-c", "import edit; print(edit.word)"], cwd="scripts", check=True)
        print(os.environ["BENCH_TEST_COMPILED"])

if __name__ == "__main__":
    sys.exit(in_parts.main(small=True))
""")
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "before"]):
            subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True)
        edit.write_text("word = 'new'")
        said = self.call("--jobs", "2")
        self.assertIn("new", said.splitlines())
        self.assertNotIn("Error in sitecustomize", said)
        cache, = [Path(line) for line in said.splitlines() if Path(line).name.startswith("compiled-")]
        self.assertFalse(cache.exists())
        self.assertEqual(runs.read_text(), "large")

    def test_git_says_the_same_of_the_small_checkout(self):
        # A program that asks whether something was changed here must not hear that the whole checkout was.
        commands = [["git", "describe", "--always", "--dirty"], ["git", "status", "--porcelain", "--untracked-files=no"],
                    ["git", "status", "--porcelain", "--", ".", ":!results/raw"], ["git", "log", "-1", "--format=%H"]]
        code = "import frozen_records, subprocess, sys; root = frozen_records.checkout(small=True)\n" \
               f"for command in {commands}: subprocess.run(command, cwd=root, check=True)"
        small = subprocess.run([sys.executable, "-B", "-c", code], cwd=SCRIPTS, env=self.env, stdout=subprocess.PIPE, text=True, check=True).stdout
        here = "".join(subprocess.run(command, cwd=ROOT, env=self.env, stdout=subprocess.PIPE, text=True, check=True).stdout for command in commands)
        self.assertEqual(small, here)


class Table(unittest.TestCase):
    def names(self, command):
        p = subprocess.run([sys.executable, *command, "--names"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        names = p.stdout.splitlines()
        self.assertTrue(names, command)
        return names

    def test_each_case_once(self):
        rows, problems = every_test_runs.read_table(ROOT)
        self.assertEqual(problems, [])
        files = collections.defaultdict(list)
        for row in rows:
            words = shlex.split(row.command)
            if "--part" in words:
                files[row.file].append(words[words.index(row.file):])
        self.assertTrue(files)

        def without(command):
            i = command.index("--part")
            return [*command[:i], *command[i + 2:]]

        commands = [command for parts in files.values() for command in (without(parts[0]), *parts)]
        with concurrent.futures.ThreadPoolExecutor(os.cpu_count()) as pool:      # a hundred starts of Python
            held = dict(zip(map(tuple, commands), pool.map(self.names, commands)))
        for file, parts in files.items():
            with self.subTest(file):
                whole = held[tuple(without(parts[0]))]
                self.assertEqual(len(set(whole)), len(whole))
                together = []
                for part in parts:
                    k, n = map(int, part[part.index("--part") + 1].split("/"))
                    names = held[tuple(part)]
                    self.assertEqual(names, whole[k - 1::n])
                    together.extend(names)
                self.assertCountEqual(together, whole)


if __name__ == "__main__":
    unittest.main()
