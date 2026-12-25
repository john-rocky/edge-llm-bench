#!/usr/bin/env python3
"""./bench runs on Python 3.9, the one macOS brings (docs/setup.md). Nothing is measured, no device, no account.

- Every Python file git tracks, the tests apart, is read for what 3.9 does not have: `X | None` where it is evaluated, `match`, newer names and
  arguments of the standard library. A compiler does not see these, and a file that is imported late fails only when it is needed.
- Every ./bench command starts with --help, and those that can say what they would do (--list, --dry-run) go through to their end.

In CI this runs on Python 3.9. On a newer Python the first half finds the same, the second one only that the commands start.
"""
import ast
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OLDEST = (3, 9)
PAGES = ("README.md", "docs/setup.md")
OWN_PYTHON = {      # these run in another Python, which they ask for themselves
    "scripts/executorch/release_package.py": "a virtual environment with Python 3.12",
    "tools/uzu-lalamo-source-spec/": "its pyproject.toml asks for 3.12",
    "windows/litertlm_package_windows.py": "the Python on the PC beside Google's package, 3.11 or later",
}
FIX = "from __future__ import annotations"
TYPES = {"int", "str", "float", "bool", "bytes", "bytearray", "complex", "object", "type", "list", "dict", "set", "frozenset", "tuple"}
NAMES = {       # the first Python that has it
    "sys.orig_argv": "3.10", "sys.stdlib_module_names": "3.10", "itertools.pairwise": "3.10", "types.NoneType": "3.10", "types.UnionType": "3.10",
    "typing.TypeAlias": "3.10", "typing.ParamSpec": "3.10", "typing.TypeGuard": "3.10", "dataclasses.KW_ONLY": "3.10",
    "inspect.get_annotations": "3.10", "statistics.correlation": "3.10", "statistics.covariance": "3.10",
    "statistics.linear_regression": "3.10", "contextlib.aclosing": "3.10", "hashlib.file_digest": "3.11", "datetime.UTC": "3.11",
    "enum.StrEnum": "3.11", "contextlib.chdir": "3.11", "asyncio.TaskGroup": "3.11", "asyncio.timeout": "3.11", "typing.Self": "3.11",
    "typing.Never": "3.11", "typing.assert_never": "3.11", "typing.Required": "3.11", "typing.NotRequired": "3.11", "math.cbrt": "3.11",
    "math.exp2": "3.11", "operator.call": "3.11", "itertools.batched": "3.12", "typing.override": "3.12", "math.sumprod": "3.12",
}
MODULES = {"tomllib": "3.11"}
BUILTINS = {"aiter": "3.10", "anext": "3.10", "ExceptionGroup": "3.11", "BaseExceptionGroup": "3.11"}
METHODS = {"bit_count": "3.10", "hardlink_to": "3.10", "assertNoLogs": "3.10", "add_note": "3.11", "enterContext": "3.11",
           "enterClassContext": "3.11"}
ARGUMENTS = {
    "zip": {"strict": "3.10"}, "dataclasses.dataclass": {"slots": "3.10", "kw_only": "3.10", "weakref_slot": "3.11"}, "dataclasses.field": {"kw_only": "3.10"},
    "glob.glob": {"root_dir": "3.10", "dir_fd": "3.10", "include_hidden": "3.11"}, "glob.iglob": {"root_dir": "3.10", "include_hidden": "3.11"},
    "os.path.realpath": {"strict": "3.10"}, "tempfile.TemporaryDirectory": {"ignore_cleanup_errors": "3.10", "delete": "3.12"},
    "tempfile.NamedTemporaryFile": {"delete_on_close": "3.12"}, "warnings.catch_warnings": {"action": "3.11", "category": "3.11"},
    "subprocess.run": {"process_group": "3.11"}, "subprocess.Popen": {"process_group": "3.11"}, "shutil.rmtree": {"onexc": "3.12"},
    **{f"bisect.{name}": {"key": "3.10"} for name in ("bisect", "bisect_left", "bisect_right", "insort", "insort_left", "insort_right")},
}


class Newer(ast.NodeVisitor):
    """What a file holds that Python 3.9 does not have: [(line, what)]"""

    def __init__(self, text):
        self.found, self.names, self.function = set(), {}, False
        try:
            tree = ast.parse(text, feature_version=OLDEST)
        except SyntaxError as error:
            self.found.add((error.lineno, f"does not parse: {error.msg}"))
            return
        self.kept_as_text = any(isinstance(node, ast.ImportFrom) and node.module == "__future__" and any(n.name == "annotations" for n in node.names)
                                for node in tree.body)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.names.update({n.asname or n.name.partition(".")[0]: n.name if n.asname else n.name.partition(".")[0] for n in node.names})
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                self.names.update({n.asname or n.name: f"{node.module}.{n.name}" for n in node.names})
        self.visit(tree)

    def note(self, node, what, since=None):
        self.found.add((node.lineno, f"{what} is new in Python {since}" if since else what))

    def full(self, node):
        """`dt.UTC` as datetime.UTC, for a name that an import brought or a builtin"""
        if isinstance(node, ast.Name):
            return self.names.get(node.id, node.id)
        return f"{self.full(node.value)}.{node.attr}" if isinstance(node, ast.Attribute) else "?"

    def annotation(self, node):
        if node is None or self.kept_as_text:
            return
        if any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr) for n in ast.walk(node)):
            self.note(node, f"`|` between types is evaluated here: write `{FIX}` as the first import")
        else:
            self.visit(node)

    def visit_FunctionDef(self, node):
        a = node.args
        for part in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
            self.annotation(part and part.annotation)
        self.annotation(node.returns)
        for part in (*node.decorator_list, *a.defaults, *(d for d in a.kw_defaults if d)):
            self.visit(part)
        self.scope(node.body, True)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        for part in (*node.decorator_list, *node.bases, *node.keywords):
            self.visit(part)
        self.scope(node.body, False)

    def scope(self, body, function):
        before, self.function = self.function, function
        for node in body:
            self.visit(node)
        self.function = before

    def visit_AnnAssign(self, node):
        if not self.function:       # Python never evaluates it inside a function
            self.annotation(node.annotation)
        self.visit(node.target)
        if node.value:
            self.visit(node.value)

    def visit_If(self, node):
        if "version_info" in ast.dump(node.test):       # the file asks for the version itself
            return
        self.generic_visit(node)

    def visit_BinOp(self, node):
        def is_type(x):
            x = x.value if isinstance(x, ast.Subscript) else x
            return isinstance(x, ast.Constant) and x.value is None or isinstance(x, ast.Name) and x.id in TYPES or self.full(x).startswith("typing.")
        if isinstance(node.op, ast.BitOr) and (is_type(node.left) or is_type(node.right)):
            self.note(node, "`|` between types is evaluated here, and this is no annotation: use typing.Union, or a tuple in isinstance")
        self.generic_visit(node)

    def visit_Import(self, node):
        for name in node.names:
            if name.name in MODULES:
                self.note(node, name.name, MODULES[name.name])

    def visit_ImportFrom(self, node):
        if node.module in MODULES:
            self.note(node, node.module, MODULES[node.module])
        for name in node.names:
            if f"{node.module}.{name.name}" in NAMES:
                self.note(node, f"{node.module}.{name.name}", NAMES[f"{node.module}.{name.name}"])

    def visit_Attribute(self, node):
        name = self.full(node)
        since = NAMES.get(name) or METHODS.get(node.attr)
        if since:
            self.note(node, name if name in NAMES else f".{node.attr}", since)
        self.generic_visit(node)

    def visit_Name(self, node):
        if node.id in BUILTINS and node.id not in self.names and isinstance(node.ctx, ast.Load):
            self.note(node, node.id, BUILTINS[node.id])

    def visit_Call(self, node):
        known = ARGUMENTS.get(self.full(node.func), {})
        for argument in node.keywords:
            if argument.arg in known:
                self.note(node, f"{self.full(node.func)}({argument.arg}=)", known[argument.arg])
        self.generic_visit(node)


def python_files():
    """The tracked Python files that have to run on 3.9. Not these: what lies under results/ belongs to its record and is never run
    again, and the tests of .github/tests.tsv run in CI on a newer Python, except for one that a page tells people to start."""
    pages = "".join((ROOT / page).read_text(encoding="utf-8") for page in PAGES)
    tests = {name for name in re.findall(r"[\w/.-]+\.py", (ROOT / ".github/tests.tsv").read_text(encoding="utf-8")) if name not in pages}
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], check=True, stdout=subprocess.PIPE).stdout.decode().split("\0")
    for name in names:
        path = ROOT / name
        if not name or name.startswith("results/") or name.startswith(tuple(OWN_PYTHON)) or name in tests or not path.is_file():
            continue
        if name.endswith(".py"):
            yield name
        elif not path.suffix:
            with open(path, "rb") as fh:
                if re.match(rb"#!.*python", fh.readline(100)):
                    yield name


class FilesTest(unittest.TestCase):
    def test_no_file_needs_a_newer_python(self):
        names = list(python_files())
        self.assertIn("bench", names)
        self.assertGreater(len(names), 200)
        found = [f"{name}:{line}: {what}" for name in names for line, what in sorted(Newer((ROOT / name).read_text(encoding="utf-8")).found)]
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_the_files_with_a_python_of_their_own_are_there(self):
        self.assertEqual([name for name in OWN_PYTHON if not (ROOT / name).exists()], [])

    def test_what_is_found(self):
        for text in ("def f(a: set[str] | None): pass", "def f(*, a: 'int' | None = None): pass", "def f() -> int | None: pass", "async def f(*a: int | str): pass",
                     "a: int | None = None", "class A:\n    a: str | None = None", "class A:\n    def f(self, a: str | None): pass",
                     "def f():\n    def g(a: int | None): pass", f"{FIX}\nA = dict[str, int] | None", f"{FIX}\nisinstance(a, int | str)",
                     "match a:\n    case 1: pass", "import tomllib", "import hashlib as h\nh.file_digest(a, 'sha256')", "from itertools import pairwise",
                     "import datetime\ndatetime.UTC", "zip(a, b, strict=True)", "from dataclasses import dataclass\n@dataclass(slots=True)\nclass A: pass",
                     "import warnings\nwarnings.catch_warnings(action='ignore')", "(5).bit_count()", "import sys\nsys.orig_argv", "raise ExceptionGroup('a', [])"):
            with self.subTest(text):
                self.assertEqual(len(Newer(text).found), 1, Newer(text).found)

    def test_what_3_9_has(self):
        for text in (f"{FIX}\ndef f(a: set[str] | None) -> int | None: pass", f"{FIX}\nclass A:\n    a: int | None = None", "def f():\n    a: int | None = None",
                     "def f(a: 'int | None'): pass", "a = {1} | {2}", "a |= b", "a = re.M | re.S", "def f(a: list[str]): pass", "if (n := 1): pass",
                     "import sys\nif sys.version_info >= (3, 11):\n    import tomllib", "zip(a, b)", "'a'.removeprefix('b')", "f(strict=True)"):
            with self.subTest(text):
                self.assertEqual(Newer(text).found, set())


class CommandsTest(unittest.TestCase):
    def start(self, *command, codes=(0,), or_said=None):
        with tempfile.TemporaryDirectory(prefix="python39-") as home:
            environment = {name: value for name, value in os.environ.items() if not name.startswith(("BENCH_", "GOOGLE_", "CLOUDSDK_"))}
            done = subprocess.run([sys.executable, *command], cwd=ROOT, env={**environment, "HOME": home, "PYTHONDONTWRITEBYTECODE": "1"},
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=400)
        text = done.stdout.decode("utf-8", "replace")
        self.assertNotIn("Traceback", text, f"{' '.join(command)}\n{text[-3000:]}")
        self.assertIn(done.returncode, (*codes, 1) if or_said and or_said in text else codes, f"{' '.join(command)}\n{text[-3000:]}")
        self.assertTrue(text.strip(), f"{' '.join(command)} says nothing")
        return text

    def named(self, pattern):
        return sorted({name for page in PAGES for name in re.findall(pattern, (ROOT / page).read_text(encoding="utf-8"))})

    def test_every_bench_command_starts(self):
        commands = re.findall(r"^    ([a-z][a-z-]+)(?:  |$)", self.start("bench", "--help"), re.M)
        named = self.named(r"\./bench ([a-z][a-z-]+)")
        self.assertGreater(len(named), 10)
        self.assertEqual(sorted(set(named) - set(commands)), [], "a page names a command that ./bench --help does not list")
        for command in commands:
            with self.subTest(command):
                self.assertIn("usage", self.start("bench", command, "--help").lower())

    def test_every_script_a_page_names_starts(self):
        scripts = self.named(r"python3 ([\w/.-]+\.py)")
        self.assertGreater(len(scripts), 1)
        for script in scripts:
            with self.subTest(script):
                self.start(script, "--help")

    def test_the_plans(self):
        """Through to the end, with the files that are imported late. A sentence on what this computer lacks is an answer too. A week that asks
        for the releases of today ends with 1 where nobody answers."""
        for command, codes in ((["compare", "--list"], (0, 2)), (["compare", "Qwen/Qwen3-0.6B", "--set", "w4", "--dry-run"], (0, 1, 2)), (["doctor"], (0, 1)),
                               (["doctor", "--platform", "ddp"], (0, 1)), (["cloud-week", "--dry-run"], (0,)), (["cloud-week", "--first", "--dry-run"], (0,)),
                               (["cloud-week", "--first", "--device", "iphone16pro-18-3", "--dry-run"], (0,)),
                               (["matrix", "matrices/ddp-first-run.cells", "--ddp", "akita-35", "--dry-run"], (0,))):
            with self.subTest(" ".join(command)):
                self.start("bench", *command, codes=codes, or_said="The newest index of releases could not be fetched" if command[0] == "cloud-week" else None)


if __name__ == "__main__":
    unittest.main()
