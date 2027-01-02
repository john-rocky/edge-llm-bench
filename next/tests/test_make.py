"""Test make.py with an isolated package for each case."""
import ast
from contextlib import contextmanager, ExitStack
from datetime import datetime
import errno
import importlib
import inspect
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent, indent
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

NEXT = Path(__file__).resolve().parents[1]
DATA = {"view.json", "pairs.json", "inputs.json", "folders.json"}
STANDARD = DATA | {".next-make.outputs"}
ALL_OUTPUTS = DATA | {"index.html", "watch.json"}
NO_PAGE = "No page was built (next/page/build.py is absent)."
NO_LISTS = "next/read_lists.py is absent."
NO_FIELDS = "next/for_page.py is absent."
NO_WATCH = "next/watch.py is absent."
MISSING = [NO_FIELDS, NO_WATCH, NO_PAGE]
EPOCH = "1970-01-01T00:00:00Z"
STAGES = r"\A(reading records …\n(choosing numbers from \d+ records? …\n(checking the table …\n([\d,]+ values compared with [\d,]+ of [\d,]+ records\.\npage: .+\n)?)?)?)?\Z"

# All variants, including failing ones, use these same heads.
HEADS = {
    "read_lists": ("read_lists.py", 'read(*folders, broken="stop", _changes=None)'),
    "read": ("read/__init__.py", "read(folder, lists=None, *, originals=None, prefix='', scope='', tree=None, made_at=None)"),
    "went": ("read/__init__.py", "went(records, where)"),
    "choose": ("choose.py", "choose(launches, lists, options=None, made=None, *, source=None, records=None)"),
    "faults": ("check/table.py", "faults(launches, lists, view, pairs, inputs, options=None, *, where=None, records=None, today=None, omitted=None)"),
    "placed": ("check/placement.py", "placed(seen, written, lists)"),
    "add": ("for_page.py", "add(view, pairs, lists)"),
    "watch": ("watch.py", "watch(view, lists, before=None)"),
}
PLACE = "def place(view, lists, pairs=None):\n"  # optional second call to for_page.place


def placing(body):
    return PLACE + indent(dedent(body).strip(), "    ") + "\n"


def function(name, body):
    return "def " + HEADS[name][1] + ":\n" + indent(dedent(body).strip(), "    ") + "\n"


# A tiny overlay fixture shared by the keyed reader and the fallback adapter.
LISTS = """
import json

KEYS = {}

def load(paths):
    tables = {}
    for folder in paths:
        if not folder.is_dir():
            raise ValueError(f"{folder} is missing")
        for path in sorted(folder.glob("*.jsonl")):
            table = tables.setdefault(path.stem, {})
            local = {}
            for line in path.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                if not isinstance(item, dict) or item["id"] in local:
                    raise ValueError("invalid row")
                local[item["id"]] = item
            table.update(local)
    return {key: list(rows.values()) for key, rows in tables.items()}
"""

READ_LISTS = """
from .lists import load
return {key: {row["id"]: row for row in rows} for key, rows in load(folders).items()}
"""

READ = """
import json
assert isinstance(lists, dict) and all(isinstance(t, dict) for t in lists.values())
launches, records = [], []
for path in sorted(folder.glob("*.json*")):
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            launch = json.loads(line)
        except ValueError:
            records.append(dict(source=path.name, record=None, went="unreadable", to=[], why="bad input",
                                set=folder.name))
            continue
        launches.append(launch)
        records.append(dict(source=path.name, record=launch["id"], went="number", to=[launch["id"]], why=None))
return sorted(launches, key=lambda x: x["id"], reverse=True), records
"""

# Simulate a reader that omits set for records with no launches.
READ_NO_SET = READ.replace(""",
                                set=folder.name""", "")
assert READ_NO_SET != READ

WENT = """
return [dict(r, to=[i for key in r["to"] for i in where[key]]) for r in records]
"""

CHOOSE = """
assert all(isinstance(t, dict) for t in lists.values())
numbers = {str(i): x for i, x in enumerate(launches, 1)}
where = {x["id"]: [int(i)] for i, x in numbers.items()}
view = dict(numbers=numbers, made=made, supplied=options, tasks=list(lists.get("tasks", {}).values()))
pairs = [{"a": 2, "b": 1}] if len(numbers) > 1 else []
return view, pairs, where
"""

CHECK = """
assert options == view["supplied"]
assert where == {x["id"]: [i] for i, x in enumerate(launches, 1)}
return []
"""


def record(rid, runtime="juniper", speed=23):
    return dict(id=rid, runtime=runtime, speed=speed)


def snapshot(root, out):
    def content(path):
        if path.name.endswith(".next-make.lock"):  # the locked byte is unreadable
            info = path.stat()
            return info.st_ino, info.st_size, info.st_mtime_ns
        return path.read_bytes() if path.is_file() else None

    return {path.relative_to(root): content(path)
            for path in root.rglob("*") if path != out and out not in path.parents}


def tree(root, ignore=()):
    """Track contents, identity and timestamps, including hidden and nested entries."""
    result = {}
    for path in root.rglob("*"):
        if path.parent == root and path.name in ignore:
            continue
        info = path.lstat()
        if path.is_symlink():
            content = os.readlink(path)
        else:
            content = path.read_bytes() if path.is_file() else None
        result[path.relative_to(root)] = (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, content)
    return result


def as_on_windows(stack):
    """Also installed by sitecustomize before the command and its builder start."""
    import builtins
    import fcntl
    import io
    import os
    from pathlib import Path
    import signal
    import subprocess
    import sys
    import tempfile
    import types

    def change(obj, name, value):
        if hasattr(obj, name):
            stack.callback(setattr, obj, name, getattr(obj, name))
        else:
            stack.callback(delattr, obj, name)
        setattr(obj, name, value)

    def hide(obj, names):
        for name in names.split():
            if hasattr(obj, name):
                stack.callback(setattr, obj, name, getattr(obj, name))
                delattr(obj, name)

    def locking(fd, mode, count):
        assert mode == crt.LK_NBLCK and count == 1 and os.lseek(fd, 0, os.SEEK_CUR) == 0
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PermissionError(13, "Permission denied") from None

    crt = types.ModuleType("msvcrt")
    crt.LK_NBLCK = 2
    crt.locking = locking
    stack.callback(sys.modules.update, {"fcntl": fcntl})
    stack.callback(sys.modules.pop, "msvcrt")
    sys.modules.update(fcntl=None, msvcrt=crt)
    hide(signal, "pthread_sigmask sigpending sigwait sigtimedwait sigwaitinfo pthread_kill")
    change(signal, "SIGBREAK", signal.SIGUSR1)
    hide(os, "O_NOFOLLOW O_NONBLOCK")
    start = subprocess.Popen.__init__

    def windows_start(child, *args, **kwargs):
        if kwargs.get("preexec_fn") is not None:
            raise ValueError("preexec_fn is not supported on Windows platforms")
        start(child, *args, **kwargs)

    change(subprocess.Popen, "__init__", windows_start)
    change(tempfile, "TemporaryFile", tempfile.NamedTemporaryFile)

    # Keep no references to streams. fdopen() inherits the fd from os.open.
    # Discard stale entries at the point of use, including a reused descriptor.
    opened = {}

    def recording(original):
        def wrapper(file, *args, **kwargs):
            result = original(file, *args, **kwargs)
            if not isinstance(file, int):
                fd = result if isinstance(result, int) else result.fileno()
                opened[fd] = Path(os.fsdecode(file)).resolve(), os.fstat(fd)
            return result
        return wrapper

    for module in (os, io, builtins):
        change(module, "open", recording(module.open))
    # Python 3.9 and 3.10 keep a reference of their own for Path.open() (3.10: to io.open, so a file
    # opened through a Path was not recorded there and its removal was not refused). Record through it too.
    import pathlib
    accessor = getattr(pathlib, "_NormalAccessor", None)
    if accessor is not None and "open" in vars(accessor):
        change(accessor, "open", staticmethod(recording(vars(accessor)["open"])))

    def guard(name):
        path = Path(os.fsdecode(name))
        try:
            entry = path.lstat()
        except FileNotFoundError:
            return
        for fd, (file, info) in list(opened.items()):
            try:
                live = os.path.samestat(info, os.fstat(fd))
            except OSError:
                live = False
            if not live:
                del opened[fd]
            elif os.path.samestat(entry, info) or path.absolute() in file.parents:
                raise PermissionError(13, "Permission denied", str(path))

    def guarded(original, move):
        def wrapper(source, *args, **kwargs):
            guard(source)
            if move:
                guard(args[0])
            return original(source, *args, **kwargs)
        return wrapper

    # Old pathlib caches its OS functions. Check both layers.
    for obj in (os, Path):
        for name in ("unlink", "rename", "replace"):
            change(obj, name, guarded(getattr(obj, name), name != "unlink"))
    change(os, "remove", os.unlink)


def fail_one_read(fingerprint, target):
    pending = [target]

    def read(path):
        if pending and path == pending[0]:
            pending.pop()
            raise PermissionError("temporarily unreadable")
        return fingerprint(path)
    return read


# Run inside the private package. Stop immediately after the selected syscall
# (or immediately before the first move / retirement), bypassing all finallys.
def old_diagnostics(args, out, before, began):
    """Construct an older builder's staging area to exercise crash recovery.
    New refusals never install diagnostics, even on a first build.
    """
    from next import make
    with make.Stage() as stage:
        folder = stage.mkdir(make.siblings(out)[1])
        dest = stage.mkdir(folder / make.REJECTED)
        launches, raw = make.call("read.read", args.records[0].path, {})
        view, pairs, where = make.call("choose.choose", launches, {}, {}, {})
        for name,data in zip(make.DATA, (view, pairs, raw, {})):
            make.write(stage, dest / name, data)
        if (make.HERE / "watch.py").exists():
            make.write(stage, dest / make.WATCH, {})
        if "faults" in args.legacy:
            make.write(stage, dest / make.FAULTS, {})
        if "draft" in args.legacy:
            draft = folder / make.PAGE
            draft.mkdir()
            (draft / make.INDEX).write_bytes(b"draft")
        files = {k:v for k,v in before[1].items() if k in make.OUTPUTS} if before else {}
        files.update(stage.inventory(folder, make.DIAGNOSTICS))
        make.write_manifest(stage, folder / make.MANIFEST, files, dict.fromkeys(make.CHECKS, "unknown"))
        make.publish(out, folder, before, True)
    return 1


def legacy_builder(flags):
    def build(args, *rest):
        args.legacy = flags
        return old_diagnostics(args, *rest)
    return build


STOPPED = inspect.getsource(fail_one_read) + inspect.getsource(old_diagnostics) + inspect.getsource(legacy_builder) + """
import os, signal, sys
from pathlib import Path
from next import make

mode, at, *args = sys.argv[1:]
if mode.startswith("legacy"):
    make.build = legacy_builder(mode)
    mode = "swap"
count = 0

def stop():
    if mode == "interrupt":
        signal.raise_signal(signal.SIGINT)
        raise AssertionError("SIGINT was lost")
    os._exit(37)

def counted(method):
    def step(*args, **kwargs):
        global count
        result = method(*args, **kwargs)
        count += 1
        if str(count) == at:
            stop()
        return result
    return step

if mode == "swap":
    if at == "retire":
        make.Publication.retire = lambda *a: stop()
    elif at == "0":
        make.Publication.move = lambda *a: stop()
    else:
        make.Publication.move = counted(make.Publication.move)
elif mode == "refused":
    plan = make.recovery_plan
    def refused(out):
        if at == "unreadable":
            old, _ = make.siblings(out)
            make.fingerprint = fail_one_read(make.fingerprint, old / "not-built/view.json")
        try:
            return plan(out)
        except make.Refusal:
            stop()  # The failed proof must precede even the first removal.
    make.recovery_plan = refused
elif mode == "retiring":
    unlink = Path.unlink
    def remove(path):
        unlink(path)
        if path.name == make.MANIFEST:
            stop()
    Path.unlink = remove
else:
    os.rename = counted(os.rename)
    Path.unlink = counted(Path.unlink)
    Path.rmdir = counted(Path.rmdir)

try:
    sys.exit(make.main(args))
except KeyboardInterrupt:
    if mode != "interrupt":
        raise
    sys.exit(38)
"""


class Make(unittest.TestCase):
    simulate = False

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "repo"
        self.next = self.root / "next"
        self.put(self.next / "__init__.py", "")
        shutil.copyfile(NEXT / "make.py", self.next / "make.py")
        shutil.copyfile(NEXT / "leave_out.py", self.next / "leave_out.py")
        self.report = self.root.parent / "private.json"
        self.put(self.next / "lists/__init__.py", LISTS)
        self.put(self.next / "check/__init__.py", "")
        self.put(self.next / "check/plain.py", "import re\nPRIVATE = re.compile('(?!)')\n")
        self.part("read_lists", READ_LISTS)
        self.reader(READ, WENT)
        self.part("choose", CHOOSE)
        self.part("faults", CHECK)
        self.part("placed", "return []")
        self.put(self.next / "page/check_drawn.py", """
import sys
from pathlib import Path
_, dist, folder, jobs, count, flag = sys.argv
assert flag == "--findings"
print('{"ran":true,"findings":[]}')
assert (dist, jobs) == ("--dist", "--jobs") and count in "1234"
assert all((Path(folder) / name).is_file() for name in ("index.html", "view.json"))
""")
        self.records = self.root / "records"
        self.records.mkdir()
        self.out = self.root / "out"
        self.env = os.environ.copy()
        for key in ("BENCH_MINE", "PYTHONPATH", "GIT_DIR", "GIT_WORK_TREE"):
            self.env.pop(key, None)
        if self.env.get("BENCH_TEST_COMPILED"):
            self.env["PYTHONPATH"] = str(NEXT.parent / "scripts/testdata/once")
        # The drawn-page double needs no Node installation.
        self.env.update(GIT_CEILING_DIRECTORIES=str(self.root.parent), NODE=sys.executable)

        if self.simulate:
            helpers = self.root.parent / "windows"
            self.put(helpers / "sitecustomize.py", inspect.getsource(as_on_windows) +
                     "from contextlib import ExitStack\nas_on_windows(ExitStack())\n")
            self.env["PYTHONPATH"] = str(helpers)
            stack = ExitStack()
            self.addCleanup(stack.close)
            as_on_windows(stack)

        # Replace even a cached next package, including every cached child.
        # Cleanup restores the caller's modules and search path after interrupts too.
        for change in (patch.dict(sys.modules), patch.object(sys, "path", [str(self.root), *sys.path]),
                       patch.object(sys, "dont_write_bytecode", True)):
            change.start()
            self.addCleanup(change.stop)
        for key in list(sys.modules):
            if key == "next" or key.startswith("next."):
                del sys.modules[key]
        self.addCleanup(self.assert_private_imports)
        self.make = importlib.import_module("next.make")

    def assert_private_imports(self):
        for name, module in list(sys.modules.items()):
            if name == "next" or name.startswith("next."):
                for place in [module.__file__] if module.__file__ else module.__path__:        # a folder without __init__.py, like next/page, has no file of its own
                    self.assertTrue(Path(place).resolve().is_relative_to(self.next), name)

    def reader(self, read, went):
        self.put(self.next / "read/__init__.py", 'TEST_SYSTEM = "test system"\n' + function("read", read) + function("went", went))

    def part(self, name, body, preamble=""):
        if name == "faults":
            body = 'session_roots = options.pop("session_roots")\n' + dedent(body)
        self.put(self.next / HEADS[name][0], preamble + function(name, body))

    def test_no_real_parts_imported(self):
        self.part("add", 'view.update(contract=3)\nreturn view')
        self.part("watch", 'return {"changes": []}')
        self.run_local()
        for name in ("read_lists", "read", "choose", "check.table", "for_page", "watch", "lists"):
            self.assertIn("next." + name, sys.modules)
        self.assert_private_imports()

    def test_stand_in_signatures(self):
        def signature(path, name):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            node, = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == name]
            return ast.dump(node.args)

        # The page is an executable.
        for part in ("add", "watch"):
            self.part(part, "pass")
        real = NEXT / "for_page.py"
        if real.is_file() and "\ndef place(" in real.read_text(encoding="utf-8"):
            self.put(self.next / "for_page.py", function("add", "pass") + placing("pass"))
            self.assertEqual(signature(self.next / "for_page.py", "place"), signature(real, "place"))
        for key, (path, head) in HEADS.items():
            if not (NEXT / path).is_file():
                self.skipTest(f"real {path} unavailable for AST comparison")
            name = head.split("(")[0]
            with self.subTest(path=path, function=name):
                self.assertEqual(signature(self.next / path, name), signature(NEXT / path, name))

    def put(self, path, text):
        # Some test doubles for for_page.place omit the pairs parameter. Use the same
        # signature as placing() so their bodies reach the placement audit.
        if path == self.next / "for_page.py":
            text = text.replace("def place(view, lists):\n", PLACE)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)

    def save(self, name, obj):
        self.put(self.records / name, json.dumps(obj))

    def cli(self, *args, code=0, cwd=None, out_arg=None, stamp=True):
        before = snapshot(self.root, self.out)
        if stamp and "--made-at" not in args:  # the same bytes at every run, unless a test asks for the clock
            args = ("--made-at", EPOCH, *args)
        result = subprocess.run(
            [sys.executable, "-B", self.next / "make.py",
             "--records", self.records, "--out", out_arg or self.out, "--report", self.report, *args],
            cwd=cwd or self.root, capture_output=True, encoding="utf-8", timeout=120, env=self.env)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertRegex(result.stdout, STAGES)
        self.said = result.stdout
        self.assertEqual(snapshot(self.root, self.out), before)
        return result.stderr

    def findings(self):
        return json.loads(self.report.read_bytes())["passes"][0]

    def files(self):
        return {path.name: path.read_bytes() for path in self.out.iterdir() if path.is_file()}

    def data(self, name):
        return json.loads((self.out / name).read_bytes())

    def test_without_page(self):
        self.save("a.json", record("one"))
        self.save("b.json", record("two", "pine", 19))
        self.put(self.records / "bad.json", "{")
        self.assertEqual(self.cli().splitlines(), MISSING)
        self.assertEqual(self.findings(), [])
        self.assertEqual(set(self.files()), STANDARD)
        self.assertEqual(self.data("view.json")["numbers"],
                         {"1": record("one"), "2": record("two", "pine", 19)})
        self.assertEqual(self.data("pairs.json"), [{"a": 2, "b": 1}])
        self.assertEqual(self.data("inputs.json"), [
            dict(source="a.json", record="one", went="number", to=[1], why=None),
            dict(source="b.json", record="two", went="number", to=[2], why=None),
            dict(source="bad.json", record=None, went="unreadable", to=[], why="bad input", set="records")])

    def test_record_destinations(self):
        entries = [
            dict(source="one", record="alpha", went="number", to=[1], why=None),
            dict(source="two", record="beta", went="number", to=[1], why=None),
            dict(source="three", record=None, went="duplicate", to=[], why="already counted"),
            dict(source="more", record=1, went="left-out", to=[], why="skipped"),
            dict(source="more", record=2, went="unreadable", to=[], why="broken"),
        ]
        self.reader('return [{"id": "shared"}], ["ledger"]',
                    f'assert records == ["ledger"] and where == {{"shared": [1]}}\nreturn {entries!r}')
        self.cli()
        self.assertEqual(set(self.files()), STANDARD)
        self.assertEqual(self.data("inputs.json"), entries)

    # By default, at records the command's start time with its UTC offset, and source
    # names the records folder. Both accept overrides and a link can be supplied. No external command is needed.
    def test_made_is_the_start_time_and_the_folder_name(self):
        start = datetime.now().astimezone().replace(microsecond=0)
        self.cli(stamp=False)
        end = datetime.now().astimezone()
        made = self.data("view.json")["made"]
        self.assertEqual(set(made), {"at", "source"})
        self.assertEqual(made["source"], "records")
        self.assertRegex(made["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        at = datetime.fromisoformat(made["at"])
        self.assertEqual(at.utcoffset(), start.utcoffset())
        self.assertLessEqual(start, at)
        self.assertLessEqual(at, end)

    def test_made_arguments_give_the_same_bytes(self):
        given = ("--made-at", "2026-12-30T09:00:00+09:00", "--made-source", "edge-llm-bench of 30 December",
                 "--made-link", "https://example.invalid/records")
        self.save("a.json", record("one"))
        self.cli(*given)
        first = self.files()
        self.assertEqual(self.data("view.json")["made"], {
            "at": "2026-12-30T09:00:00+09:00", "source": "edge-llm-bench of 30 December",
            "link": "https://example.invalid/records"})
        self.cli(*given)
        second = self.files()
        for files in (first, second):
            files.pop(self.make.MANIFEST)
        self.assertEqual(first, second)

    def test_made_at_needs_a_date_a_time_and_an_offset(self):
        for text in ("yesterday", "2026-12-30", "2026-12-30T09:00:00", "2026-13-40T09:00:00Z", "0",
                     "2026-12-30T00:00:00+24:00", "2026-12-30T00:00:00+09:60"):
            with self.subTest(text=text):
                error, = self.cli("--made-at", text, code=2).splitlines()
                self.assertIn("argument --made-at: invalid timestamp value", error)
        self.assertFalse(self.out.exists())
        self.cli("--made-at", "2026-12-30T00:00:00.5Z")
        self.assertEqual(self.data("view.json")["made"]["at"], "2026-12-30T00:00:00.5Z")

    @unittest.skipUnless(shutil.which("git"), "git is unavailable")
    def test_made_asks_no_other_program(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", self.root, *args], env=self.env, text=True).strip()

        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        git("init", "-q")
        git("-c", "user.name=Test", "-c", "user.email=test@localhost",
            "commit", "-qm", "records", "--allow-empty")
        git("remote", "add", "origin", str(self.root.parent / "upstream.git"))
        self.cli()
        self.assertEqual(self.data("view.json")["made"], {"at": EPOCH, "source": "records"})
        self.env["PATH"] = ""
        self.cli()
        self.assertEqual(self.data("view.json")["made"], {"at": EPOCH, "source": "records"})

    # The watch gets, as `before`, the watch.json that lay in --out before this run.
    WATCH_COUNTS = """
        run = 0 if before is None else before["run"] + 1
        return {"changes": [], "seen": None if before is None else before["run"], "run": run}
    """

    def test_watch_gets_the_earlier_watch_file(self):
        self.part("watch", self.WATCH_COUNTS)
        for run in range(3):
            self.cli()
            self.assertEqual(self.data("watch.json"),
                             {"changes": [], "seen": run - 1 if run else None, "run": run})

    def test_watch_after_a_refusal_gets_the_last_built_watch_file(self):
        self.part("watch", self.WATCH_COUNTS)
        self.cli()
        self.put(self.next / "page/build.py", "raise SystemExit(2)")
        for _ in range(2):
            self.cli(code=1)
            self.assertEqual(self.data("watch.json"), {"changes": [], "seen": None, "run": 0})
            self.assertFalse((self.out / "not-built").exists())
        (self.next / "page/build.py").unlink()
        self.cli()
        self.assertEqual(self.data("watch.json"), {"changes": [], "seen": 0, "run": 1})

    def test_earlier_watch_file_that_cannot_be_read(self):
        self.part("watch", self.WATCH_COUNTS)
        self.cli()
        with patch.object(self.make.json, "load", side_effect=ValueError("no JSON")):
            lines = self.run_local().splitlines()
        self.assertIn("watch.watch: the earlier watch.json cannot be read (no JSON): everything counts as new.", lines)
        self.assertEqual(self.data("watch.json"), {"changes": [], "seen": None, "run": 0})

    # The list reader decides which option names and value types are valid. The
    # command reports the reader’s diagnostic and exits with status 1 without
    # writing any files or applying additional checks.
    JUDGING_READER = """
        from .lists import load
        tables = {key: {row["id"]: row for row in rows} for key, rows in load(folders).items()}
        for item in tables.get("options", {}).values():
            if item["id"] == "inside" and not isinstance(item.get("value"), bool):
                raise ValueError(f"{folders[-1].name}/options.jsonl:1: option 'inside' is true or false, not {item.get('value')!r}")
        return tables
    """

    def test_the_reader_judges_the_options(self):
        for value in ("false", 0, None, []):
            with self.subTest(value=value):
                self.put(self.root / "overlay/options.jsonl", json.dumps(dict(id="inside", value=value)))
                self.part("read_lists", self.JUDGING_READER)
                error, = self.cli("--lists", "overlay", code=1).splitlines()
                self.assertEqual(error, "Required input: read_lists.read: failed its test: overlay/options.jsonl:1: "
                                        f"option 'inside' is true or false, not {value!r}")
                self.assertFalse(self.out.exists())
        self.put(self.root / "overlay/options.jsonl", json.dumps(dict(id="inside", value="false")))
        self.part("read_lists", READ_LISTS)   # a reader that lets it through: this command adds no stop
        self.assertNotIn("inside", self.cli("--lists", "overlay"))
        self.assertEqual(self.data("view.json")["supplied"], {"inside": "false"})

    # Run this test with the installed modules. Since make.py delegates validation, the reader of the
    # lists has to refuse `inside` written as a text: the text "false" would show private machines.
    def test_the_real_reader_refuses_inside_written_as_a_text(self):
        if not (NEXT / "read_lists.py").is_file():
            self.skipTest("the real next/read_lists.py is not beside this file")
        (self.root / "none").mkdir()
        text = dict(id="inside", value="false")
        # Also behind another option: a reader that judged the first line only would let the second through.
        for name, lines in (("alone", [text]), ("second", [dict(id="title", value="A title"), text])):
            with self.subTest(name):
                overlay = self.root / ("overlay-" + name)
                self.put(overlay / "options.jsonl", "\n".join(json.dumps(line) for line in lines))
                done = subprocess.run([sys.executable, "-B", str(NEXT / "make.py"), "--records", str(self.root / "none"),
                                       "--out", str(self.root / "real-out"), "--lists", str(overlay)],
                                      capture_output=True, encoding="utf-8", env=self.env, cwd=NEXT.parent)
                self.assertEqual(done.returncode, 1, "the real reader of the lists let it through:\n" + done.stderr[-800:])
                self.assertIn("read_lists.read:", done.stderr)
                self.assertIn(f"options.jsonl:{len(lines)}:", done.stderr)   # the file and the line that holds it
                self.assertIn("inside", done.stderr)
                self.assertFalse((self.root / "real-out").exists())

    def test_source_base_is_an_option_of_the_lists(self):
        self.records = self.root / "results/raw"
        self.records.mkdir(parents=True)
        # Keep source_base in the options list for the modules that build links.
        # The chooser should receive no extra switches and the build should succeed.
        self.put(self.root / "overlay/options.jsonl", json.dumps(dict(id="source_base", value="https://example.org/raw/")))
        self.save("a.json", record("one"))
        self.part("choose", """
            assert options == {}
            base = lists["options"]["source_base"]["value"]
            numbers = {"1": dict(launches[0], source=base + "a.json")}
            return dict(numbers=numbers, made=made), [], {launches[0]["id"]: [1]}
        """)
        self.part("faults", """
            assert options == {} and lists["options"]["source_base"]["value"] + "a.json" == "https://example.org/raw/a.json"
            return []
        """)
        self.cli("--lists", "overlay")
        self.assertEqual(self.data("view.json")["numbers"]["1"]["source"], "https://example.org/raw/a.json")

    # Call for_page.place once after the table check and before watch and page generation.
    # It returns a new view, leaving the checked view intact.
    # Skip for_page.add if choose.choose already completed the view.
    def test_place_comes_once_after_the_check_and_before_the_watch(self):
        self.save("a.json", record("one"))
        log = self.root.parent / "order.txt"   # beside the repository: a run writes nothing into it but --out
        note = f"with open({str(log)!r}, 'a', encoding='utf-8') as log: log.write"
        self.part("choose", """
            numbers = {"1": dict(launches[0], beside=["word"])}
            return dict(numbers=numbers, made=made, contract=3), [], {launches[0]["id"]: [1]}
        """)
        self.part("faults", f"""
            {note}("check ")
            assert "placed" not in view and view["numbers"]["1"]["beside"] == ["word"]
            return []
        """)
        self.put(self.next / "for_page.py", function("add", f'{note}("add ")') + placing(f"""
            import copy
            {note}("place ")
            assert "tasks" in lists and view["numbers"]["1"]["beside"] == ["word"] and pairs == []
            new = copy.deepcopy(view)
            new["numbers"]["1"].update(beside=[], details=["word"])
            new["placed"] = True
            return new
        """))
        self.part("watch", f"""
            {note}("watch ")
            assert view["placed"] is True and view["numbers"]["1"]["details"] == ["word"]
            return {{"changes": []}}
        """)
        self.put(self.next / "page/build.py", f"""
from pathlib import Path
import sys, json
view = json.loads(Path(sys.argv[2]).read_bytes())
assert view["placed"] is True and view["changes"] == []
assert sys.argv[5] == "--pairs" and json.loads(Path(sys.argv[6]).read_bytes()) == []
folders = sys.argv[7:-1]  # those that make.py read itself, in their order: a line of the later one wins
assert folders[::2] == ["--lists"] * 2 and [Path(x).name for x in folders[1::2]] == ["lists", "overlay"] and all(Path(x).is_absolute() for x in folders[1::2])
{note}("page")
print(json.dumps(dict(ran=True, findings=[])))
(Path(sys.argv[4]) / "index.html").write_text("page", encoding="utf-8")
""")
        self.put(self.root / "overlay/tasks.jsonl", json.dumps(dict(id="a", label="A")))
        self.assertEqual(self.cli("--lists", "overlay").strip(), "0 rows left out.")
        self.assertEqual(log.read_text(encoding="utf-8").split(), ["check", "place", "watch", "page"])
        view = self.data("view.json")
        self.assertEqual((view["placed"], view["numbers"]["1"]["beside"], view["numbers"]["1"]["details"]),
                         (True, [], ["word"]))

    def test_a_for_page_without_place_is_not_asked(self):
        self.part("add", "view['contract'] = 3")
        self.part("watch", 'return {"changes": []}')
        self.assertEqual(self.cli().splitlines(), [NO_PAGE])
        self.assertEqual(self.data("view.json")["contract"], 3)

    def test_the_watch_count_of_builds_without_an_order_goes_into_the_view(self):
        # Copy meta.unordered from watch.json to the view unchanged along with changes.
        count = [dict(runtime="juniper", numbers=1, of=2)]
        self.part("watch", f'return {{"changes": [], "meta": {{"unordered": {count!r}, "kept": 1}}}}')
        self.cli()
        self.assertEqual(self.data("view.json")["unordered"], count)
        self.assertEqual(self.data("watch.json")["meta"], {"unordered": count, "kept": 1})
        self.part("watch", 'return {"changes": [], "meta": {"unordered": []}}')
        self.cli()
        self.assertEqual(self.data("view.json")["unordered"], [])
        self.part("watch", 'return {"changes": []}')   # a watch that does not count them: nothing is made up
        self.cli()
        self.assertNotIn("unordered", self.data("view.json"))
        lines = [{"runtime": "alpha", "measure": "speed", "changed": "file"}]
        self.part("watch", f'return {{"changes": [], "meta": {{"unsettled": {lines!r}}}}}')
        self.cli()
        self.assertEqual(self.data("view.json")["unsettled"], lines)
        self.part("watch", 'return {"changes": [], "meta": {}}')
        self.cli()
        self.assertNotIn("unsettled", self.data("view.json"))

    def test_watch_fields_match_the_answer_even_after_writing(self):
        self.save("a.json", record("one"))
        self.part("watch", 'return dict(changes=["faster"], meta=dict(compared=[1], unordered=[2], unsettled=[3]))')
        write = self.make.write
        for key in ("changes", "compared", "unordered", "unsettled", "watch"):
            def damage(stage, path, data):
                if path.name == ".view":
                    if key == "watch":
                        data["numbers"]["1"]["watch"] = {}
                    else:
                        data[key][0] = "slower"
                write(stage, path, data)

            with self.subTest(key=key), patch.object(self.make, "write", damage):
                self.assertIn("The new page was not published:", self.run_local(code=1))
                self.assertFalse(self.out.exists())

    def test_a_table_without_orders_compares_no_releases(self):
        # The page's file has nothing of the watch then; watch.json keeps it all.
        found = {"changes": [{"way": "slower"}], "meta": {"unordered": [1], "compared": [2], "unsettled": [3]}}
        self.part("watch", f"return {found!r}")
        for orders, kept in ((True, True), (False, False)):
            with self.subTest(orders=orders):
                self.part("read_lists", f'return {{"options": {{"orders": {{"id": "orders", "value": {orders}}}}}}}')
                self.cli()
                view = self.data("view.json")
                self.assertEqual(view["changes"], found["changes"] if kept else [])
                self.assertEqual([key in view for key in ("unordered", "compared", "unsettled")], [kept] * 3)
                self.assertEqual(self.data("watch.json"), found)

    def test_where_reaches_check(self):
        self.save("a.json", record("a"))
        self.part("choose", """
            destinations = {"a": [8, 3]}
            return {"numbers": {"8": {}, "3": {}}, "map": destinations}, [], destinations
        """)
        self.part("faults", """
            assert where is view["map"] and inputs[0]["to"] == where["a"]
            return []
        """)
        self.cli()
        self.assertEqual(self.data("inputs.json")[0]["to"], [8, 3])

    def test_contract_prevents_second_enrichment(self):
        self.part("add", """
            view["contract"] = 3
            view["source"] = "prefix/" + view["source"]
            return view
        """)
        self.part("choose", """
            from .for_page import add
            view = dict(numbers={}, source="file", supplied=options)
            return add(view, [], lists), [], {}
        """)
        self.cli()
        self.assertEqual(self.data("view.json")["source"], "prefix/file")

    # The build must ignore the optional next.oracle package in this test
    # and report no missing module when it is absent.
    def test_an_oracle_in_the_tree_is_not_asked(self):
        self.assertEqual(self.cli().splitlines(), MISSING)
        self.put(self.next / "oracle/__init__.py", "raise AssertionError('loaded')")
        self.assertEqual(self.cli().splitlines(), MISSING)
        self.assertNotIn("next.oracle", sys.modules)
        self.assert_owned(DATA)

    def test_opposite_creation_order(self):
        self.install_page()
        items = [("a.json", record("y", "cedar")), ("b.json", record("x"))]
        for name, item in items:
            self.save(name, item)
        message = self.cli()
        first = self.files()
        self.assertEqual(self.data("view.json")["numbers"]["1"]["id"], "x")
        for name, _ in items:
            (self.records / name).unlink()
        for name, item in reversed(items):
            self.save(name, dict(reversed(list(item.items()))))
        self.assertEqual(self.cli(), message)
        second = self.files()
        for files in (first, second):
            files.pop(self.make.MANIFEST)
        self.assertEqual(first, second)

    def test_overlays_replace_in_place(self):
        self.save("a.json", record("one"))
        for first, last in (("east", "west"), ("west", "east")):
            self.put(self.root / first / "tasks.jsonl",
                     json.dumps(dict(id="fable", label=first)) + '\n{"id":"poem","label":"Verse"}\n')
            self.put(self.root / last / "tasks.jsonl", json.dumps(dict(id="fable", label=last)))
            self.cli("--lists", first, "--lists", last)
            tasks = self.data("view.json")["tasks"]
            self.assertEqual([t["id"] for t in tasks[-2:]], ["fable", "poem"])
            self.assertEqual([t["label"] for t in tasks if t["id"] == "fable"], [last])

    def test_default_lists_and_options(self):
        self.put(self.next / "lists/options.jsonl", '{"id":"inside","value":false}')
        self.env["BENCH_MINE"] = str(self.root / "mine")
        self.put(self.root / "mine/machines.jsonl", '{"id":"Pocket","public":false}')
        self.part("choose", 'assert lists["machines"]["Pocket"]["public"] is False\n' + CHOOSE)
        self.assertEqual(self.cli().splitlines(), MISSING)
        self.assertEqual(self.data("view.json")["supplied"], {"inside": False})
        self.put(self.root / "mine/options.jsonl", '{"id":"inside","value":true}')
        self.cli()
        self.assertEqual(self.data("view.json")["supplied"], {"inside": True})

    def test_command_has_no_chooser_switches(self):
        for flags in [("--inside",), ("--best-across",), ("--best-days", "same"),
                      ("--fastest-by", "measure"), ("--at", "2026-04-01"), ("--kee",), ("--keep",),
                      ("--strict",)]:
            error, = self.cli(*flags, code=2).splitlines()
            self.assertIn("unrecognized arguments: " + " ".join(flags), error)
        self.assertFalse(self.out.exists())

    def test_check_receives_publication_and_warns(self):
        self.save("a.json", record("one"))
        self.put(self.root / "extra/options.jsonl",
                 '{"id":"across","value":[]}\n{"id":"fastest_by","value":"measure"}\n'
                 '{"id":"best_against","value":"shown"}\n{"id":"at","value":"2026-12-20"}\n')
        self.part("faults", """
            assert options == {"across": [], "fastest_by": "measure",
                               "best_against": "shown", "at": "2026-12-20"}
            assert view["made"]["at"] == "1970-01-01T00:00:00Z"
            assert lists["options"] and launches and pairs == []
            assert str(inputs[0]["to"][0]) in view["numbers"]
            return ["Independent disagreement"]
        """)
        message = self.cli("--lists", "extra", code=1)
        self.assertEqual(message.splitlines(), [*MISSING, "The new page was not published: Independent disagreement"])
        self.assertEqual(self.findings()[0]["text"], "Independent disagreement")
        self.assertFalse(self.out.exists())

    def test_check_agrees(self):
        self.save("a.json", record("one"))
        self.install_page()
        self.part("faults", "return []")
        self.assertEqual(self.cli(code=0).splitlines(), [*MISSING[:-1], "0 rows left out."])
        self.assertNotIn("differs", self.data("view.json"))
        self.assertEqual(set(self.files()), STANDARD | {"index.html"})
        self.assertEqual(self.said.splitlines()[-1], f"page: {self.out / 'index.html'}")  # also where no terminal reads it

    def test_a_build_goes_on_when_nobody_reads_its_stages(self):
        self.save("a.json", record("one"))
        self.install_page()
        self.part("faults", "return []")
        for ends in ("pipe", "full", "none"):
            if ends == "full" and not os.path.exists("/dev/full") or ends == "none" and not shutil.which("sh"):
                continue
            with self.subTest(ends=ends):
                page = self.root / ends
                command = [sys.executable, "-B", self.next / "make.py", "--records", self.records, "--out", page, "--made-at", EPOCH]
                if ends == "pipe":
                    gone, out = os.pipe()
                    os.close(gone)
                else:
                    out = os.open("/dev/full" if ends == "full" else os.devnull, os.O_WRONLY)
                closed = ["sh", "-c", 'exec "$0" "$@" >&-'] if ends == "none" else []
                try:
                    result = subprocess.run([*closed, *command], cwd=self.root, stdout=out, stderr=subprocess.PIPE, encoding="utf-8",
                                            timeout=60, env=self.env)
                finally:
                    os.close(out)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr.splitlines(), [*MISSING[:-1], "0 rows left out."])
                self.assertTrue((page / "index.html").is_file())

    def test_one_cell_disagrees(self):
        self.save("a.json", record("one"))
        self.install_page()
        self.part("faults", """
            assert view["numbers"]["1"]["id"] == "one"
            return ["Row r1, juniper, view newest, decode_tps differs."]
        """)
        self.assertIn("The new page was not published:", self.cli(code=1))
        self.assertFalse(self.out.exists())
        self.assertIn("decode_tps differs", self.findings()[0]["text"])

    def test_all_faults_in_order(self):
        self.save("a.json", record("one"))
        self.part("faults", """
            return [f"Row r{i:03}, juniper,\\nview day differs." for i in range(125, 0, -1)]
        """)
        expected = [f"check: Row r{i:03}, juniper, view day differs." for i in range(1, 126)]
        self.assertIn("The new page was not published:", self.cli(code=1))
        self.assertEqual([entry["text"] for entry in self.findings()], [line[len("check: "):] for line in expected])

    def test_check_shared_source(self):
        self.put(self.records / "runs.jsonl",
                 "".join(json.dumps(record(rid)) + "\n" for rid in ("one", "two")))
        self.part("faults", """
            assert [r["source"] for r in inputs] == ["runs.jsonl", "runs.jsonl"]
            assert [r["to"] for r in inputs] == [[1], [2]]
            return ["Cannot read a benchmark field (Record runs.jsonl belongs to more than one launch.)."]
        """)
        self.assertIn("The new page was not published:", self.cli(code=1))
        self.assertIn("more than one launch", self.findings()[0]["text"])
        self.assertFalse(self.out.exists())

    def test_raising_part_stops_build(self):
        self.save("a.json", record("one"))
        for name, part in (("faults", "check"), ("choose", "choose")):
            self.part(name, 'raise RuntimeError("first\\nsecond")')
            message = self.cli(code=1)
            self.assertIn(f"Program error: {part}.{name}: first second", message)
            self.assertFalse(self.out.exists())

    def test_ends_two_for_what_cannot_be_used_and_one_for_a_fault_while_working(self):
        # Exit 2 indicates invalid arguments or folders.
        # Exit 1 indicates a processing failure, including a lock held by another build.
        self.save("a.json", record("one"))
        self.cli()   # an earlier output (the stand-in check names one cell)
        earlier = tree(self.out)

        def ends(code, *args, records=None, env=None):
            command = [sys.executable, "-B", self.next / "make.py", "--records", records or self.records,
                       "--out", self.out, "--made-at", EPOCH, *args]
            result = subprocess.run(command, cwd=self.root, capture_output=True, encoding="utf-8", timeout=120,
                                    env=env or self.env)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertRegex(result.stdout, STAGES)
            self.assertTrue(result.stderr.strip())
            self.assertEqual(tree(self.out), earlier)
            return result.stderr

        ends(2, "--no-such-switch")
        ends(2, "--made-at", "yesterday")
        self.assertIn("is not a directory", ends(2, records=self.root / "no-such-folder"))
        self.put(self.root / "a-file", "")
        self.assertIn("is not a directory", ends(2, records=self.root / "a-file"))
        self.put(self.root / "overlay/options.jsonl", json.dumps(dict(id="inside", value="false")))
        self.part("read_lists", self.JUDGING_READER)   # The reader of the lists refuses it, not this command
        self.assertIn("inside", ends(1, "--lists", "overlay"))
        self.part("read_lists", READ_LISTS)
        (self.root / "overlay/options.jsonl").unlink()
        self.part("choose", 'raise RuntimeError("the choice stopped")')
        self.assertIn("choose.choose: the choice stopped", ends(1))
        self.part("choose", CHOOSE)
        with self.make.locked(self.out):
            self.assertIn("locked", ends(1))

    def test_refused_output_ends_with_two(self):
        # An --out that is refused is among what cannot be used.
        self.put(self.out / "notes.txt", "somebody else's")
        error, = self.cli(code=2).splitlines()
        self.assertIn("unexpected 'notes.txt'", error)
        self.assertEqual({path.name for path in self.out.iterdir()}, {"notes.txt"})

    def test_a_folder_that_somebody_looked_into(self):
        # Finder and Explorer leave a file there. It stops no build, and goes only from a folder that this program made.
        self.save("a.json", record("one"))
        self.put(self.out / ".DS_Store", "view")
        self.assertIn("unexpected '.DS_Store'", self.cli(code=2))
        self.assertEqual({path.name for path in self.out.iterdir()}, {".DS_Store"})
        (self.out / ".DS_Store").unlink()
        self.cli()
        made = {path.name for path in self.out.iterdir()}
        for name in (".DS_Store", "Thumbs.db", "desktop.ini"):
            self.put(self.out / name, "view")
        self.cli()
        self.assertEqual({path.name for path in self.out.iterdir()}, made)
        (self.out / ".DS_Store").mkdir()
        self.assertIn(".DS_Store", self.cli(code=2))
        self.assertTrue((self.out / ".DS_Store").is_dir())

    def test_check_gets_the_list_of_the_reader_as_it_is(self):
        # The checker receives the full record list from the reader,
        # including records that produced no launch.
        self.save("a.json", record("one"))
        self.put(self.records / "b.json", "{")   # the stand-in reader: unreadable, in no launch
        self.part("faults", """
            assert records == [
                dict(source="a.json", record="one", went="number", to=["one"], why=None),
                dict(source="b.json", record=None, went="unreadable", to=[], why="bad input", set="records"),
            ], records
            assert "left_out" not in view   # the set of this row has no launch: no entry is made up
            return []
        """)
        self.cli(code=0)

    def test_a_row_of_no_launch_without_set_stops_the_run(self):
        # If a nonduplicate record without launches lacks set, report the row
        # and the missing field, exit with status 1 and write nothing, even on a first build.
        # Report missing optional modules first.
        stop = [*MISSING, "Required input: the row of 'b.json' (record None) names no launch and has no field 'set'"]
        self.reader(READ_NO_SET, WENT)
        self.save("a.json", record("one"))
        self.cli()   # an earlier build (the stand-in check names one cell)
        before = tree(self.out)
        self.put(self.records / "b.json", "{")
        self.part("choose", "raise AssertionError('the run went on to the choice')")
        self.assertEqual(self.cli(code=1).splitlines(), stop)
        self.assertEqual(tree(self.out), before)
        self.out = self.root / "first"   # and where nothing was built before, nothing is made
        self.assertEqual(self.cli(code=1).splitlines(), stop)
        self.assertFalse(self.out.exists())

    def test_a_copy_and_a_row_of_a_launch_need_no_set(self):
        # Only a row that stands behind no launch must tell its set: a row that names launches and a copy
        # of a file already counted come from every reader without one.
        self.reader("""
            launches = [dict(id="one", runtime="juniper", speed=23)]
            return launches, [
                dict(source="a.json", record="one", went="number", to=["one"], why=None),
                dict(source="copy.json", record="one", went="duplicate", to=[], why="already counted"),
                "a line of another kind",
            ]
        """, "return [r for r in records if isinstance(r, dict)]")
        self.part("faults", "return []")
        self.cli(code=0)
        self.assertNotIn("left_out", self.data("view.json"))

    # Group records without launches into one left_out entry per set
    # and reason, after the entries from choose.choose and before the independent check.
    RECEIPTS = """
        launches = [dict(id="one", set="s1", machine="m1", task="speech"), dict(id="two", set="s2", machine="m2")]

        def row(source, **more):
            return dict(dict(source=source, record=None, went="left-out", to=[], why="Another kind of measurement"), **more)

        records = [
            dict(source="s1/a.json", record="one", went="number", to=["one"], why=None),
            dict(source="s2/b.json", record="two", went="number", to=["two"], why=None),
            row("s1/speech-2.json", set="s1", machine="m1", task="speech", runtime="juniper", model="new/Model"),     # a name that no launch has
            row("s1/speech-1.json", set="s1", machine="m1", task="speech", runtime="fir", model="new/Model"),
            row("s1/broken.json", set="s1", went="unreadable", why="Invalid JSON"),
            row("s2/profile.json", set="s2"),                     # names no machine: its set has launches, all of public machines
            row("s3/alone.json", set="s3"),                       # names no machine, and its set has no launch
            row("s4/private.json", set="s4", machine="hidden"),   # a machine that is not public
            row("s1/copy.json", set="s1", went="duplicate", why="already counted"),
        ]
        return launches, records
    """
    BEHIND = [
        dict(machine="m1", task="speech", what="s1/speech-1.json", source="https://example.org/raw/s1/speech-1.json",
             why="Another kind of measurement", launches=0),
        dict(what="s1/broken.json", source="https://example.org/raw/s1/broken.json", why="Invalid JSON", launches=0),
        dict(what="s2/profile.json", source="https://example.org/raw/s2/profile.json", why="Another kind of measurement",
             launches=0),
    ]
    PRIVATE = dict(machine="hidden", what="s4/private.json", source="https://example.org/raw/s4/private.json",
                   why="Another kind of measurement", launches=0)

    def receipts(self, *options):
        self.records = self.root / "results/raw"
        self.records.mkdir(parents=True)
        self.reader(self.RECEIPTS, WENT)
        self.put(self.root / "overlay/machines.jsonl", "\n".join(json.dumps(line) for line in (
            dict(id="m1"), dict(id="m2"), dict(id="hidden", public=False))))
        self.put(self.root / "overlay/options.jsonl", "\n".join(json.dumps(line) for line in (
            dict(id="source_base", value="https://example.org/raw/"), *options)))
        self.part("choose", """
            numbers = {str(i): x for i, x in enumerate(launches, 1)}
            view = dict(numbers=numbers, made=made, left_out=[dict(what="of the choice", why="broken", launches=3)])
            return view, [], {x["id"]: [i] for i, x in enumerate(launches, 1)}
        """)

    def test_what_stands_behind_no_launch_is_laid_into_left_out_before_the_check(self):
        self.receipts()
        self.part("faults", f"""
            assert view["left_out"] == [dict(what="of the choice", why="broken", launches=3), *{self.BEHIND!r}], view["left_out"]
            assert len(records) == 9 and records[4]["set"] == "s1" and records[2]["to"] == []
            return []
        """)
        self.cli("--lists", "overlay")
        self.assertEqual(self.data("view.json")["left_out"][1:], self.BEHIND)
        self.assertEqual(len(self.data("inputs.json")), 9)   # inputs.json keeps every record, listed or not

    def test_a_machine_that_is_not_public_is_listed_only_inside(self):
        self.receipts(dict(id="inside", value=True))
        self.part("faults", "return []")
        self.cli("--lists", "overlay")
        self.assertEqual(self.data("view.json")["left_out"][1:], [*self.BEHIND, self.PRIVATE])

    def test_check_reads_the_lists_for_itself(self):
        # The checker must see the original lists even if choose.choose edits its copy.
        self.save("a.json", record("one"))
        self.put(self.root / "overlay/tasks.jsonl", json.dumps(dict(id="a", label="A")))
        self.part("choose", 'lists["tasks"]["a"]["label"] = "changed by choose.choose"\n' + CHOOSE.strip())
        self.part("faults", """
            assert lists["tasks"]["a"]["label"] == "A", lists["tasks"]["a"]
            return []
        """)
        self.cli("--lists", "overlay", code=0)

    def test_check_gets_the_root_for_each_source_prefix(self):
        (self.root / "another/results/raw").mkdir(parents=True)
        self.part("faults", """
            from pathlib import Path
            root = Path(__file__).resolve().parents[2]
            assert session_roots == {"": root / "records", "another/": root / "another/results/raw"}
            assert options == view["supplied"] == {}
            return []
        """)
        self.cli("--records", "another")

    def test_check_gets_options_of_its_own(self):
        # The checker reads its own options, so changes that choose.choose makes in
        # place must never reach it.
        self.put(self.root / "overlay/options.jsonl", json.dumps(dict(id="across", value=[])) + "\n" + '{"id":"late"}')
        self.part("choose", 'options["across"].append("changed by choose.choose")\n' + CHOOSE.strip())
        self.part("faults", """
            assert options == {"across": []}, options
            return []
        """)
        message = self.cli("--lists", "overlay")
        self.assertEqual(message.count("option 'late' has no value"), 1, message)   # said once, not once for each reading

    def test_broken_lists(self):
        (self.next / "read_lists.py").unlink()
        self.assertIn("read_lists", self.cli("--lists", "missing", code=1))
        for bad in ("{", '["hello"]', '{"id":"a"}'):
            self.put(self.root / "overlay/tasks.jsonl", '{"id":"a"}\n' + bad)
            message = self.cli("--lists", "overlay", code=1)
            self.assertIn("read_lists", message)
            self.assertRegex(message, r"tasks.jsonl.*2")
        self.assertFalse(self.out.exists())

    def test_output_error(self):
        self.put(self.out, "existing file")
        error, = self.cli(code=2).splitlines()
        self.assertIn("output", error)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "existing file")

    def test_unwritable_final_name(self):
        self.put(self.out / "view.json", "previous")
        (self.out / "inputs.json").mkdir()
        message, = self.cli(code=2).splitlines()
        self.assertIn("output", message)
        self.assertIn("inputs.json", message)
        self.assertEqual((self.out / "view.json").read_text(encoding="utf-8"), "previous")
        self.assertCountEqual([p.name for p in self.out.iterdir()], ["view.json", "inputs.json"])

    def install_page(self):
        self.put(self.next / "page/contract.py", "def faults(view): return not view['numbers']\n")
        self.put(self.next / "page/build.py", """
import json, sys
from pathlib import Path
from contract import faults
assert sys.dont_write_bytecode and not sys.flags.isolated
assert Path.cwd() == Path(__file__).resolve().parents[2]
_, flag, source, dest, folder, *_ = sys.argv
assert (flag, dest) == ("--view", "--out")
view, out = Path(source), Path(folder)
assert view.name == "view.json" and view.parent != out
data = json.loads(view.read_bytes())
assert not faults(data)
(out / "view.json").write_text("{}", encoding="utf-8")
assert "differs" not in data
(out / "index.html").write_text("<header></header>", encoding="utf-8")
print(json.dumps(dict(ran=True, findings=[])))
""")

    def test_page_command(self):
        self.save("a.json", record("one"))
        self.install_page()
        self.cli(cwd=self.records)
        self.assertEqual(set(self.files()), STANDARD | {"index.html"})
        self.assertEqual(self.findings(), [])
        self.assertEqual(self.files()["index.html"], b"<header></header>")
        self.assertTrue(self.data("view.json")["numbers"])

    def test_across_and_awards_pass_through(self):
        self.part("choose", """
            return {"numbers": {}, "supplied": options, "best": ["marker"]}, [{"may": False}, {"may": True}], {}
        """)
        for value in ([], ["draft"], ["bits"], ["bits", "draft"], True, False, "", None):
            with self.subTest(value=value):
                self.put(self.root / "extra/options.jsonl", json.dumps(dict(id="across", value=value)))
                self.cli("--lists", "extra")
                view = self.data("view.json")
                self.assertEqual(view["supplied"], {"across": value})
                self.assertEqual(view["best"], ["marker"])
                self.assertEqual(self.data("pairs.json"), [{"may": False}, {"may": True}])

    def test_unsupported_options(self):
        for key, value in (("best_against", "row"), ("best_against", "group"),
                           ("best_across", True), ("best_days", "same")):
            with self.subTest(key=key, value=value):
                self.put(self.root / "overlay/options.jsonl", json.dumps(dict(id=key, value=value)))
                error, = self.cli("--lists", "overlay", code=1).splitlines()
                for word in (key, "choose", "check"):
                    self.assertIn(word, error)
                self.assertFalse(self.out.exists())

    def test_options_reach_both_consumers(self):
        opts = dict(inside=False, fastest_by="time", across=["bits"], future={"new": 1})
        self.put(self.root / "extra/options.jsonl",
                 "".join(json.dumps(dict(id=k, value=v)) + "\n" for k, v in opts.items()))
        self.part("choose", f"""
            assert options == {opts!r}
            return {{"numbers": {{}}, "supplied": options}}, [], {{}}
        """)
        self.part("faults", f"""
            assert view["supplied"] == options == {opts!r}
            return []
        """)
        self.cli("--lists", "extra")

    def test_check_answer_goes_into_private_report(self):
        # A list of objects, of which only "text" is needed; copied, not sorted.
        self.save("a.json", record("one"))
        answer = [
            {"text": "Row r1, juniper, view newest, decode_tps: the table shows 23 and the launches give 19.",
             "row": "r1", "view": "newest", "measure": "decode_tps", "runtime": "juniper"},
            {"text": "Record b.json is missing from inputs."},
            {"text": "A sentence\nover two lines.", "row": "r1"},
        ]
        self.part("faults", f"return {answer!r}")
        self.assertIn("The new page was not published:", self.cli(code=1))
        findings = self.findings()
        for f in findings:
            self.assertEqual(f.pop("check"), self.make.TABLE)
        self.assertEqual(findings, answer)
        self.assertFalse(self.out.exists())

    def test_check_answer_without_text_refuses_the_build(self):
        self.save("a.json", record("one"))
        for answer in ([{"row": "r1"}], [{"text": ""}], [{"text": 3}], ["a sentence", {"text": "and an object"}], [None]):
            with self.subTest(answer=answer):
                self.part("faults", f"return {answer!r}")
                lines = self.cli(code=1).splitlines()
                self.assertTrue(any(line.startswith("Program error: check.faults: entry ") and line.endswith(" of the answer has no text")
                                    for line in lines), lines)
                self.assertFalse(self.out.exists())

    def test_all_optional_parts_absent(self):
        (self.next / "read_lists.py").unlink()
        self.assertEqual(self.cli().splitlines(), [NO_LISTS, *MISSING])
        self.assertEqual(set(self.files()), STANDARD)
        view = self.data("view.json")
        for field in ("title", "legend", "changes", "differs", "check_faults"):
            self.assertNotIn(field, view)

    def test_keyed_list_reader(self):
        self.part("read_lists", """
            assert [p.name for p in folders] in (["lists"], ["lists", "east", "west"])
            label = "west" if len(folders) > 1 else "defaults"
            return Tables(tasks={"fable": {"id": "fable", "label": label}},
                          options={"inside": {"id": "inside", "value": True}})
        """, preamble="""
class Tables(dict):
    faults = []
    notes = ["overlay note"]

""")
        self.part("faults", """
            assert options == {"inside": True}
            assert lists["options"]["inside"]["value"] is True and lists.notes == ["overlay note"]
            return []
        """)
        for name in ("east", "west"):
            (self.root / name).mkdir()
        for flags, label in (((), "defaults"), (("--lists", "east", "--lists", "west"), "west")):
            self.assertEqual(self.cli(*flags).splitlines(), [
                "read_lists.read: overlay note", *MISSING])
            self.assertEqual(self.data("view.json")["tasks"], [dict(id="fable", label=label)])

    def test_reader_supplied_went(self):
        self.reader('return [], ["launch"]', """
            assert records == ["launch"] and where == {}
            return [{"source": "both", "record": None, "went": "number", "to": [1, 2], "why": None}]
        """)
        self.cli()
        self.assertEqual(self.data("inputs.json")[0]["to"], [1, 2])

    def test_every_destination_of_split_record(self):
        entry = dict(source="two", record="p", went="number", to=["one", "two"], why=None)
        self.assertEqual(list(self.make.destinations([entry], {"one": [1], "two": [2, 3]})),
                         [dict(entry, to=[1, 2, 3])])

    def test_full_build_in_order(self):
        self.records = self.root / "some-other-name"
        self.records.mkdir()
        self.part("read_lists", """
            return Tables(options={"title": dict(id="title", value="Fable")})
        """, preamble="""
class Tables(dict):
    def where(self, name, key):
        return "source"

""")
        self.reader('assert lists.where("options", "title") == "source"\n' + READ, WENT)
        self.part("choose", """
            assert lists.where("options", "title") == "source" and options == {}
            return {"numbers": {"1": {"watch": {"detail": 1}}, "2": {}}}, [{"a": 2}], {}
        """)
        self.part("faults", """
            assert lists.where("options", "title") == "source"
            assert "title" not in view and "changes" not in view
            assert view["numbers"]["1"]["watch"] == {"detail": 1}
            return []
        """)
        self.part("add", """
            assert pairs == [{"a": 2}]
            assert lists.where("options", "title") == "source"
            view["title"] = lists["options"]["title"]["value"]
            view["history"] = [2, 1]
            return view
        """)
        self.part("watch", """
            assert before is None and view["history"] == [2, 1]
            assert view["numbers"]["1"]["watch"]["detail"] == 1
            assert lists["options"]["title"]["value"] == view["title"]
            return {"changes": [{"from": 1, "to": 2, "way": "slower"}], "pairs": [{"why": "slow"}]}
        """)
        self.put(self.next / "page/build.py", """
from pathlib import Path
import sys, json
_, v, source, o, dest, *_ = sys.argv
assert (v, o) == ("--view", "--out")
view = json.loads(Path(source).read_bytes())
assert view["title"] == "Fable" and view["changes"][0]["way"] == "slower"
assert all("watch" not in n for n in view["numbers"].values())
assert "differs" not in view
(Path(dest) / "index.html").write_text("<header></header>", encoding="utf-8")
print(json.dumps(dict(ran=True, findings=[])))
""")
        self.assertEqual(self.cli().strip(), "0 rows left out.")
        self.assertEqual(self.findings(), [])
        self.assertEqual(set(self.files()), STANDARD | {"watch.json", "index.html"})
        self.assertEqual(self.files()["index.html"], b"<header></header>")
        view, watch = self.data("view.json"), self.data("watch.json")
        self.assertEqual(view["numbers"], {"1": {}, "2": {}})
        self.assertEqual(view["changes"], watch["changes"])
        self.assertEqual(watch["pairs"], [{"why": "slow"}])

    def test_watch_without_page_and_rerun_without_watch(self):
        self.part("watch", """
            return {"changes": [{"way": "slower"}]}
        """)
        self.assertEqual(self.cli().splitlines(), [NO_FIELDS, NO_PAGE])
        self.assertEqual(self.data("view.json")["changes"], [{"way": "slower"}])
        self.assertIn("watch.json", self.files())
        (self.next / "watch.py").unlink()
        self.part("choose", """
            return {"numbers": {"1": {"watch": {"raw": True}}}}, [], {}
        """)
        self.part("faults", "return []")
        self.assertEqual(self.cli().splitlines(), MISSING)
        self.assertEqual(set(self.files()), STANDARD)
        self.assertEqual(self.data("view.json")["numbers"], {"1": {}})

    def test_no_stale_page(self):
        self.save("a.json", record("one"))
        self.install_page()
        self.cli()
        self.assertIn("index.html", self.files())
        (self.next / "page/build.py").unlink()
        self.save("b.json", record("two", "pine"))
        self.assertIn(NO_PAGE, self.cli())
        self.assertEqual(set(self.files()), STANDARD)
        self.assertEqual(len(self.data("view.json")["numbers"]), 2)

    def test_list_error_locations(self):
        (self.next / "read_lists.py").unlink()
        path = self.root / "overlay/tasks.jsonl"
        self.put(path, '{"id":"a"}\n{\n[1]\n{"id":"a"}\n')
        message = self.cli("--lists", "overlay", code=1)
        for n in (2, 3, 4):
            self.assertIn(f"tasks.jsonl:{n}:", message)
        self.put(path, '{"id":"a"}\n{"id":"b","label":"one\u2028two"}\n')
        self.assertIn("tasks.jsonl:2:", self.cli("--lists", "overlay", code=1))
        path.write_bytes(b'{"id":"a"}\n\xff\n')
        self.assertIn("tasks.jsonl:2:", self.cli("--lists", "overlay", code=1))

    def test_broken_keyed_lists_keep_each_location(self):
        self.part("read_lists", """
            raise BrokenList("a.jsonl:2: repeated key\\nb.jsonl:9: invalid object")
        """, preamble="""
class BrokenList(ValueError):
    pass

""")
        message = self.cli(code=1)
        for text in ("a.jsonl:2: repeated key", "b.jsonl:9: invalid object"):
            self.assertIn(text, message)
        self.assertFalse(self.out.exists())

    def test_new_output_and_parents(self):
        self.cli(out_arg=self.out / "a/b")
        self.out /= "a/b"
        self.assertEqual(set(self.files()), STANDARD)

    def symlink(self, link, target):
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except (NotImplementedError, PermissionError) as error:
            self.skipTest(f"cannot create symbolic links: {error}")
        except OSError as error:
            if getattr(error, "winerror", None) != 1314:
                raise
            self.skipTest("symbolic link privilege is unavailable")

    def test_link_at_any_output_name_stops_before_publication(self):
        self.save("a.json", record("one"))
        outside = self.root / "outside"
        self.put(outside, "original")
        self.out.mkdir()
        for name in sorted(ALL_OUTPUTS):
            with self.subTest(name=name):
                link = self.out / name
                self.symlink(link, outside)
                before = tree(self.root)
                error, = self.cli(code=2).splitlines()
                self.assertIn(name, error)
                self.assertEqual(tree(self.root), before)
                link.unlink()

    def test_dangling_link_and_hard_link(self):
        outside = self.root / "outside"
        link = self.out / "watch.json"
        self.out.mkdir()
        with self.subTest("dangling"):
            self.symlink(link, outside)
            before = tree(self.root)
            self.cli(code=2)
            self.assertEqual(tree(self.root), before)
            link.unlink()
        self.put(outside, "other name")
        os.link(outside, link)
        before = tree(self.root)
        self.cli(code=2)
        self.assertEqual(tree(self.root), before)

    def test_directory_at_view_name(self):
        self.save("a.json", record("one"))
        self.put(self.out / "view.json/notes", "keep")
        self.put(self.out / "index.html", "previous")
        before = tree(self.out)
        error, = self.cli(code=2).splitlines()
        self.assertIn("view.json", error)
        self.assertEqual(tree(self.out), before)

    def test_output_directory_link(self):
        self.save("a.json", record("one"))
        self.symlink(self.out, self.records)
        before = tree(self.root)
        error, = self.cli(code=2).splitlines()
        self.assertIn("output", error)
        self.assertEqual(tree(self.root), before)

    def test_private_machine_survives_explicit_layers(self):
        # Exercise the fallback loader's paths as well as read_lists.read below.
        (self.next / "read_lists.py").unlink()
        self.part("choose", """
            return {"numbers": {}, "supplied": options, "machines": lists.get("machines", {})}, [], {}
        """)
        self.put(self.root / "first/tasks.jsonl", '{"id":"fable","label":"Task"}')
        self.put(self.root / "last/tasks.jsonl", '{"id":"fable","label":"Last"}')
        flags = ("--lists", "first", "--lists", "last")
        self.cli(*flags)
        self.assertEqual(self.data("view.json")["machines"], {})
        for personal in ("mine/lists", "personal"):
            if personal == "personal":
                self.env["BENCH_MINE"] = personal
            private = dict(id="Pocket", label=personal, public=False)
            self.put(self.root / personal / "machines.jsonl", json.dumps(private))
            for args in (flags[:2], flags):
                self.cli(*args)
                self.assertEqual(self.data("view.json")["machines"], {"Pocket": private})
        self.put(self.root / "last/machines.jsonl", '{"id":"Pocket","public":true}')
        self.cli(*flags)
        self.assertTrue(self.data("view.json")["machines"]["Pocket"]["public"])

    def test_keyed_loader_receives_the_same_layers(self):
        self.part("read_lists", """
            return {"tasks": {"order": {"id": "order", "label": "|".join(map(str, folders))}}}
        """)
        (self.root / "mine/lists").mkdir(parents=True)
        for name in ("personal", "one", "two"):
            (self.root / name).mkdir()
        for layer in (str(self.root / "mine/lists"), "personal"):
            if layer == "personal":
                self.env["BENCH_MINE"] = layer
            self.cli("--lists", "one", "--lists", "two")
            self.assertEqual(self.data("view.json")["tasks"][0]["label"].split("|"),
                             [str(self.next / "lists"), layer, "one", "two"])

    def test_page_only_options(self):
        opts = {"title": "Snow", "legend": "❄", "source_base": "./raw/"}
        self.put(self.root / "extra/options.jsonl",
                 "\n".join(json.dumps(dict(id=k, value=v)) for k, v in opts.items()))
        self.part("choose", """
            assert options == {}
            return {"numbers": {}}, [{"a": 1, "b": 2, "order": "a"}], {}
        """)
        self.part("faults", """
            assert options == {}
            return []
        """)
        self.part("add", """
            view["page"] = {k: v["value"] for k, v in lists["options"].items()}
            return view
        """)
        self.cli("--lists", "extra")
        self.assertEqual(self.data(self.make.VIEW)["page"], opts)
        self.assertEqual(self.data(self.make.PAIRS), [{"a": 1, "b": 2, "order": "a"}])

    def test_exclusion_sentence(self):
        item = dict(source="file", went="left-out", to=["one"])
        entry, = self.make.destinations([item], {"one": "too hot"})
        self.assertEqual(entry, dict(item, to=[], why="too hot"))

    def assert_owned(self, names):
        names = set(names)
        data = self.data(self.make.MANIFEST)
        self.assertEqual(data["command"], "next/make.py")
        self.assertCountEqual(data["outputs"], names)
        self.assertEqual({p.relative_to(self.out).as_posix() for p in self.out.rglob("*")
                          if not p.is_dir()}, names | {self.make.MANIFEST})
        self.make.inspect_output(self.out)

    def refusal(self, reason, **kwargs):
        before = tree(self.root)
        error, = self.cli(code=2, **kwargs).splitlines()
        self.assertIn(reason, error)
        self.assertIn("--out must be a folder of its own", error)
        self.assertEqual(tree(self.root), before)

    def test_overlap_including_aliases_and_ancestors(self):
        self.records = self.root / "data/records"
        self.save("inputs.json", record("one"))
        alias = self.root / "alias"
        for path in (self.records, self.records / "nested/out", self.records.parent,
                     self.records / ".."):
            self.refusal("--records", out_arg=path)
        self.refusal("program", out_arg=self.next)
        with self.subTest("alias"):
            self.symlink(alias, self.records)
            self.refusal("--records", out_arg=alias / "new")
            self.refusal("link", out_arg=alias)
        self.put(self.out, "mine")
        self.refusal("file")

    def test_refuse_dot_with_foreign_data(self):
        self.put(self.out / "view.json", "my file")
        self.refusal("view.json", out_arg=".", cwd=self.out)

    def test_unmanaged_names_in_empty_and_managed(self):
        for n, name in enumerate(("index.html", "watch.json", "launches.jsonl", "View.JSON",
                                  "." + "a" * 32 + ".next-make.tmp", ".hidden", "dir/file")):
            self.out = self.root / str(n)
            if n % 2:
                self.cli()
            self.put(self.out / name, "my file")
            # Where the file system folds case (macOS, Windows), `View.JSON` is the build's own view.json,
            # written over: the command names that file, and refuses as well.
            folded = name == "View.JSON" and (self.out / name).samefile(self.out / name.lower())
            self.refusal(name.lower() if folded else name.split("/")[0])

    def test_refuse_changed_or_missing_entries(self):
        self.cli()
        self.put(self.out / self.make.MANIFEST, '{"command":"next/make.py","outputs":["view.json"]}')
        self.refusal(self.make.MANIFEST)
        for label in ("edited", "replaced", "missing", "link", "hard", "folder", "fifo"):
            with self.subTest(label=label):
                if label == "fifo" and not hasattr(os, "mkfifo"):
                    self.skipTest("os.mkfifo is unavailable")
                self.out = self.root / label
                self.cli()
                view = self.out / self.make.VIEW
                outside = self.root / ("copy-" + label)
                outside.write_bytes(view.read_bytes())
                if label == "edited":
                    view.write_text("mine", encoding="utf-8")
                elif label == "replaced":
                    outside.replace(view)
                else:
                    view.unlink()
                    if label == "link":
                        self.symlink(view, outside)
                    elif label == "hard":
                        os.link(outside, view)
                    elif label == "folder":
                        view.mkdir()
                    elif label == "fifo":
                        os.mkfifo(view)
                self.refusal(self.make.VIEW)

    def test_manifest_validation(self):
        self.cli()
        path = self.out / self.make.MANIFEST
        valid = self.data(self.make.MANIFEST)
        raw = path.read_text(encoding="utf-8")
        names = valid["outputs"]
        for bad in ("{", "[]", raw + " " * 5000, '{"command":"other",' + raw[1:],
                    json.dumps(dict(valid, command="other")), json.dumps(dict(valid, extra=0)),
                    json.dumps(dict(valid, outputs=names + [names[0]])),
                    json.dumps(dict(valid, outputs=names + ["../outside"])),
                    json.dumps(dict(valid, outputs=[None]))):
            path.write_text(bad, encoding="utf-8")
            self.refusal(self.make.MANIFEST)
        path.unlink()
        self.refusal(self.make.MANIFEST)
        outside = self.root / "personal"
        outside.write_text(raw, encoding="utf-8")
        with self.subTest("symlink"):
            self.symlink(path, outside)
            self.refusal(self.make.MANIFEST)
            path.unlink()
        os.link(outside, path)
        self.refusal(self.make.MANIFEST)
        path.unlink()
        path.mkdir()
        self.refusal(self.make.MANIFEST)

    def test_empty_and_owned_replaced_as_directories(self):
        self.out.mkdir()
        self.save("a.json", record("one"))
        self.install_page()
        self.part("watch", "return {'changes': []}")
        old = self.out.stat()
        self.cli()
        self.assert_owned(ALL_OUTPUTS)
        self.assertFalse(os.path.samestat(old, self.out.stat()))
        old = self.out.stat()
        (self.next / "watch.py").unlink()
        (self.next / "page/build.py").unlink()
        self.cli()
        self.assert_owned(DATA)
        self.assertFalse(os.path.samestat(old, self.out.stat()))

    def test_page_refusal_and_recovery(self):
        self.save("a.json", record("one"))
        self.install_page()
        self.part("watch", "return {'changes': []}")
        self.cli()
        before = tree(self.out, [self.make.MANIFEST])
        self.save("b.json", record("two", "pine"))
        self.put(self.next / "page/build.py", """
from pathlib import Path
import sys
assert all((Path(sys.argv[2]).parent / name).is_file()
           for name in ("view.json", "pairs.json", "inputs.json", "watch.json"))
(Path(sys.argv[4]) / "index.html").write_text("unfinished", encoding="utf-8")
sys.exit("page failed\\nsecond reason")
""")
        self.env["TMPDIR"] = str(self.out)
        for _ in range(2):
            lines = self.cli(code=1).splitlines()
            self.assertIn("page/build.py: page failed second reason", lines[-1])
            self.assert_owned(ALL_OUTPUTS)
            self.assertEqual(tree(self.out, [self.make.MANIFEST]), before)
        self.install_page()
        self.cli()
        self.assert_owned(ALL_OUTPUTS)
        self.assertFalse((self.out / "not-built").exists())

    def test_many_faults(self):
        for total in (213, 200):
            self.put(self.next / "page/build.py", f"""
import sys
for i in range({total}):
    print(f"rows[{{i}}]: number missing", file=sys.stderr)
sys.exit(2)
""")
            lines = self.cli(code=1).splitlines()
            self.assertIn("Program error", lines[-1])
            failure = json.loads(self.report.read_bytes())["failure"]
            self.assertEqual(failure.count("number missing"), total)
            self.assertFalse(self.out.exists())

    def test_failed_or_invalid_late_parts(self):
        self.out.mkdir()
        for module, part, code in (
                ("for_page.py", "for_page.add", function("add", "raise RuntimeError('bad')")),
                ("watch.py", "watch.watch", function("watch", "raise SystemExit(0)")),
                ("watch.py", "watch.watch", function("watch", "return {'changes':'bad'}")),
                ("watch.py", "watch.watch", function("watch", "return {'changes':[object()]}")),
                ("for_page.py", "for_page.place", function("add", "pass") + placing("raise RuntimeError('bad')")),
                ("for_page.py", "for_page.place", function("add", "pass") + placing("return view")),
                ("for_page.py", "for_page.place", function("add", "pass") + placing("return None")),
                ("page/build.py", "page/build.py", "pass"),
                ("page/build.py", "page/build.py",
                 "import pathlib,sys\n(pathlib.Path(sys.argv[4])/'index.html').touch()")):
            with self.subTest(module=module, code=code):
                path = self.next / module
                self.put(path, code)
                self.assertIn(part + ":", self.cli(code=1))
                self.assertEqual(tree(self.out), {})
                path.unlink()

    def test_early_failure_with_previous(self):
        self.cli()
        old = tree(self.out)
        self.put(self.next / "read_lists.py", "raise RuntimeError('broken module')")
        self.assertIn("read_lists.read: broken module", self.cli(code=1))
        self.assertEqual(tree(self.out), old)

    def test_missing_lock_modules_refuse_before_writing(self):
        self.run_local()
        with patch.dict(sys.modules, fcntl=None, msvcrt=None):
            importlib.reload(self.make)
            for name in ("out", "absent/out"):
                with self.subTest(name=name):
                    self.out = self.root / name
                    before = tree(self.root)
                    with patch.object(os, "open", side_effect=AssertionError("unexpected open")) as opened:
                        line, = self.run_local(code=2).splitlines()
                    opened.assert_not_called()
                    self.assertIn("cannot lock", line)
                    self.assertEqual(tree(self.root), before)

    def test_lock_call_errors(self):
        self.run_local()
        lock = self.root / ".out.next-make.lock"
        for backend, number, busy in (("fcntl", errno.EACCES, False), ("fcntl", errno.EIO, False),
                                      ("fcntl", errno.EWOULDBLOCK, True), ("msvcrt", errno.EACCES, True)):
            with self.subTest(backend=backend, number=number):
                def fail(*args):
                    raise OSError(number, "lock call failed")

                # A simulated flock cannot unlink an open file under Windows
                # sharing rules. Test that path with an existing lock there.
                if busy or self.make.fcntl is None:
                    lock.touch()
                before = tree(self.root)
                flock = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=fail) if backend == "fcntl" else None
                crt = SimpleNamespace(LK_NBLCK=2, locking=fail)
                with patch.object(self.make, "fcntl", flock), patch.object(self.make, "msvcrt", crt, create=True):
                    line, = self.run_local(code=1 if busy else 2).splitlines()
                self.assertEqual(tree(self.root), before)
                if busy:
                    self.assertEqual(line, "output: " + str(self.make.busy(self.out, lock.stat())))
                    lock.unlink()
                else:
                    self.assertIn("lock call failed", line)
                    self.assertNotIn("is locked since", line)

    def test_nonempty_lock_survives_build_and_refusal(self):
        self.stop_run(0)
        lock = self.root / ".out.next-make.lock"
        lock.write_bytes(b"someone else's file")
        original = lock.stat()
        for refused in (False, True):
            with self.subTest(refused=refused):
                if refused:
                    before = tree(self.out)
                    self.put(self.next / "lists/tasks.jsonl", "{")
                    self.run_local(code=1)
                    self.assertEqual(tree(self.out), before)
                else:
                    self.run_local()
                    self.assert_owned(DATA)
                self.assertTrue(os.path.samestat(lock.stat(), original))
                self.assertEqual(lock.read_bytes(), b"someone else's file")

    def test_abandoned_lock_is_removed_under_flock(self):
        self.stop_run(0)
        lock = self.root / ".out.next-make.lock"
        abandoned = lock.stat()
        self.assertEqual(abandoned.st_size, 0)
        unlink = Path.unlink
        removed = []

        def remove(path, *args, **kwargs):
            if path == lock:
                self.assertTrue(os.path.samestat(path.stat(), abandoned))
                if self.make.fcntl:
                    with self.assertRaises(self.make.Busy), self.make.locked(self.out):
                        self.fail("the abandoned lock was released before unlink")
                removed.append(path)
            unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", remove):
            self.run_local()
        self.assertEqual(removed, [lock])
        self.assertFalse(lock.exists())

    def test_lock_unlink_only_tolerates_sharing_violation(self):
        lock = self.root / ".out.next-make.lock"
        crt = SimpleNamespace(LK_NBLCK=2, locking=lambda *args: None)
        with patch.object(self.make, "fcntl", None), patch.object(self.make, "msvcrt", crt, create=True):
            for number, winerror in ((errno.EACCES, 32), (errno.EACCES, 5), (errno.EPERM, 32)):
                with self.subTest(errno=number, winerror=winerror):
                    error = PermissionError(number, "cannot unlink")
                    error.winerror = winerror
                    with patch.object(Path, "unlink", autospec=True, side_effect=error) as remove:
                        if number == errno.EACCES and winerror == 32:
                            with self.make.locked(self.out):
                                pass
                        else:
                            with self.assertRaises(PermissionError) as raised, self.make.locked(self.out):
                                pass
                            self.assertIs(raised.exception, error)
                        remove.assert_called_once_with(lock)
                    lock.unlink()

    def test_lock_takeover_and_contention(self):
        lock = self.root / ".out.next-make.lock"
        self.cli()
        self.assertFalse(lock.exists())
        original = tree(self.out)
        abandoned = """
import os
from pathlib import Path
from next import make
with make.locked(Path("out")):
    os._exit(37)
"""
        result = subprocess.run([sys.executable, "-B", "-c", abandoned], cwd=self.root,
                                env=self.env, timeout=120)
        self.assertEqual(result.returncode, 37)
        os.utime(lock, (1000000000, 1000000000))
        old = lock.stat()
        began = time.time()
        with self.make.locked(self.out):
            taken = lock.stat()
            self.assertTrue(os.path.samestat(old, taken))
            self.assertLessEqual(int(began), int(taken.st_mtime))
            self.assertLessEqual(int(taken.st_mtime), int(time.time()))
            since = datetime.fromtimestamp(taken.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            time.sleep(1.1)
            line, = self.cli(code=1).splitlines()
            self.assertEqual(line, f"output: --out {self.out} is locked since {since}.")
            self.assertEqual(tree(self.out), original)
            self.assertEqual(lock.stat().st_mtime_ns, taken.st_mtime_ns)
        self.assertFalse(lock.exists())
        self.cli("--lists", "missing", code=1)
        self.assertFalse(lock.exists())
        self.assertEqual(tree(self.out), original)

    def test_lock_handoff(self):
        lock = self.root / ".out.next-make.lock"
        unlink = Path.unlink
        attempts = []

        def race(path):
            self.assertEqual(path, lock)
            attempts.append(path)
            if self.make.fcntl:
                # The old owner must still hold the POSIX lock.
                with self.assertRaises(self.make.Busy), self.make.locked(self.out):
                    self.fail("another writer got in before unlink")
                unlink(path)
            else:
                # A new owner gets in just after close. Its open handle
                # prevents deletion and the finishing command still succeeds.
                fd = os.open(path, os.O_RDWR)
                try:
                    crt = self.make.msvcrt
                    crt.locking(fd, crt.LK_NBLCK, 1)
                    unlink(path)
                finally:
                    os.close(fd)

        with patch.object(Path, "unlink", race), self.make.locked(self.out):
            pass
        self.assertEqual(attempts, [lock])
        self.assertEqual(lock.exists(), not self.make.fcntl)
        self.run_local()
        self.assertFalse(lock.exists())

    def test_page_uses_running_interpreter(self):
        for name in ("python3", "python3.exe"):
            stub = self.root / "bin" / name
            self.put(stub, "invalid executable")
            stub.chmod(0o755)
        self.env["PATH"] = str(stub.parent) + os.pathsep + self.env.get("PATH", "")
        self.install_page()
        self.save("a.json", record("one"))
        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
            self.run_local()
        ours = [call.args[0] for call in start.call_args_list if any(str(word).endswith((os.path.join("page", "build.py"), "check_drawn.py")) for word in call.args[0])]
        self.assertEqual(len(ours), 2)
        for words in ours:
            self.assertEqual(words[:2], [sys.executable, "-B"])
        self.assertIn("index.html", self.files())

    def test_rebuild_after_refused_page(self):
        self.install_page()
        self.save("a.json", record("one"))
        self.cli()
        self.save("b.json", record("two"))
        self.cli()
        previous = tree(self.out, [self.make.MANIFEST])
        self.save("c.json", record("three"))
        self.put(self.next / "page/build.py", "raise SystemExit(2)")
        self.cli(code=1)
        self.assertEqual({k: v for k, v in tree(self.out).items() if k in previous}, previous)
        self.assertFalse((self.out / "not-built").exists())
        self.install_page()
        self.cli()
        self.assert_owned(DATA | {"index.html"})
        self.assertFalse((self.out / "not-built").exists())
        self.assertEqual(len(self.data("view.json")["numbers"]), 3)

    def test_utf8_page_diagnostics(self):
        self.env.update(PYTHONUTF8="0", PYTHONIOENCODING="ascii")
        self.put(self.next / "page/build.py", """
import sys
for i in range(201):
    print("雪", file=sys.stderr)
raise SystemExit(2)
""")
        lines = self.cli(code=1).splitlines()
        self.assertIn("page/build.py: 雪", lines[-1])
        self.assertEqual(json.loads(self.report.read_bytes())["failure"].count("雪"), 201)
        self.assertFalse(self.out.exists())

    def test_retire_rechecks_bytes_after_the_snapshot(self):
        self.run_local()
        before = self.files()
        self.save("a.json", record("new"))
        target = self.out / "inputs.json"
        original = json.loads(before[self.make.MANIFEST])["files"][target.name]
        prior = self.make.siblings(self.out)[1] / target.name
        unlink, fingerprint = Path.unlink, self.make.fingerprint
        changed = []

        def remove(path, *args, **kwargs):
            unlink(path, *args, **kwargs)
            if not changed and path == prior.with_name(self.make.MANIFEST):
                # The list goes first, after all earlier files have been read.
                self.assertEqual(fingerprint(prior), original)
                prior.write_bytes(b"!" + before[target.name][1:])
                self.assertNotEqual(prior.read_bytes(), before[target.name])
                changed.append(prior)

        def read_during_edit(path):
            result = fingerprint(path)
            if changed and path in (prior, target):
                # Model a stable creation time only for the edited file. Keep
                # the handle's actual identity and the digest of the bytes read.
                result[2] = original[2]
                if path == prior:
                    self.assertEqual(result[:3], original[:3])
                    self.assertNotEqual(result[3], original[3])
                    prior.write_bytes(before[target.name])
            return result

        with patch.object(Path, "unlink", remove), patch.object(self.make, "fingerprint", read_during_edit):
            self.assertIn("inputs.json changed during publication", self.run_local(code=1))
            self.assertEqual(changed, [prior])
            self.assertEqual(read_during_edit(target), original)
            self.assert_owned(DATA)
            after = self.files()
            for name in DATA:
                self.assertEqual(after[name], before[name])
        self.assertEqual({p.name for p in self.root.iterdir()}, {"next", "records", "out"})

    def test_failure_removing_each_earlier_file(self):
        self.save("a.json", record("one"))
        self.install_page()
        self.part("watch", "return {'changes': []}")
        self.cli()
        self.put(self.next / "page/build.py", "import sys\nprint('fault\\n' * 201, file=sys.stderr)\nsys.exit(2)")
        self.legacy("faults")
        (self.next / "page/build.py").unlink()
        self.save("b.json", record("two"))
        expected = ALL_OUTPUTS | set(self.make.DIAGNOSTICS)
        self.assert_owned(expected)
        neighbors = snapshot(self.root, self.out)
        unlink = Path.unlink
        for fail in sorted(expected | {self.make.MANIFEST}):
            with self.subTest(fail=fail):
                before = tree(self.out)
                prior = self.out.stat()
                removed = []

                def remove(path, *args, **kwargs):
                    old = self.root / ".next-make-out.new"
                    if old in path.parents and os.path.samestat(old.stat(), prior):
                        name = path.relative_to(old).as_posix()
                        if name == fail:
                            raise PermissionError(13, "cannot retire " + name)
                        removed.append(name)
                    unlink(path, *args, **kwargs)

                with patch.object(Path, "unlink", remove):
                    self.assertIn("cannot retire " + fail, self.run_local(code=1))
                self.assertEqual(snapshot(self.root, self.out), neighbors)
                self.assert_owned(expected)
                after = tree(self.out)
                self.assertEqual(set(after), set(before))
                for path, old in before.items():
                    name = path.as_posix()
                    if name not in removed and name != "not-built":
                        self.assertEqual(after[path], old, name)
                    if name in expected:
                        self.assertEqual(after[path][3], old[3], name)
                        self.assertEqual(after[path][1], old[1], name)
        self.cli()

    @contextmanager
    def signal_setting(self, number, handler=signal.SIG_IGN):
        previous = signal.signal(number, handler)
        try:
            yield
        finally:
            signal.signal(number, previous if previous is not None else signal.SIG_DFL)

    def test_ignored_signals_in_main(self):
        self.save("a.json", record("one"))
        self.install_page()
        for number in self.make.STOP:
            with self.subTest(number=number), self.signal_setting(number), ExitStack() as stack:
                for other in self.make.STOP - {number}:
                    stack.enter_context(self.signal_setting(other, signal.default_int_handler))
                settings = {n: signal.getsignal(n) for n in self.make.STOP}
                seen = []

                class Start(subprocess.Popen):
                    def __init__(child, *args, **kwargs):
                        super().__init__(*args, **kwargs)
                        seen.append(signal.getsignal(number))
                        signal.raise_signal(number)

                with patch.object(subprocess, "Popen", Start):
                    self.run_local()
                self.assertEqual(seen, [signal.SIG_IGN, signal.SIG_IGN])  # builder and checker
                self.assertEqual({n: signal.getsignal(n) for n in self.make.STOP}, settings)
                self.assert_owned(DATA | {"index.html"})

    def test_ignored_signals_in_command_file(self):
        for number in self.make.STOP:
            with self.subTest(number=number), self.signal_setting(number):
                # A new Windows process has its own CRT signal table. Set the
                # same disposition at interpreter startup there.
                if not hasattr(os, "fork"):
                    helpers = self.root / "startup"
                    self.put(helpers / "sitecustomize.py",
                             f"import signal\nsignal.signal({int(number)}, signal.SIG_IGN)\n")
                    self.env["PYTHONPATH"] = str(helpers)
                self.part("faults", f"""
                    import signal
                    assert signal.getsignal({int(number)}) == signal.SIG_IGN
                    signal.raise_signal({int(number)})
                    return []
                """)
                self.cli()
                self.assert_owned(DATA)

    def test_ignored_int_still_defers_other_stops(self):
        with self.signal_setting(signal.SIGINT), self.signal_setting(signal.SIGTERM, signal.default_int_handler), \
                self.make.handling_stops():
            completed = []
            with self.assertRaises(KeyboardInterrupt), self.make.deferring():
                with self.make.deferring():
                    signal.raise_signal(signal.SIGTERM)
                completed.append(True)
            self.assertEqual(completed, [True])
            with self.make.deferring():
                signal.raise_signal(signal.SIGTERM)

    def test_stop_at_each_guarded_step(self):
        # Interrupt just before leaving each guard, including the interval
        # between registering a new stream and handing it to the caller.
        self.save("a.json", record("one"))
        self.install_page()
        self.part("watch", "return {'changes': []}")
        actual = self.make.creating

        @contextmanager
        def guarded():
            with actual() as pending:
                yield pending
                steps.append(True)
                if len(steps) == at:
                    signal.raise_signal(signal.SIGINT)
                    returned.append(True)

        for refusal in (False, True):
            if refusal:
                self.put(self.next / "page/build.py", "import sys\nprint('fault\\n' * 201, file=sys.stderr)\nsys.exit(2)")
            self.out = self.root / ("refused" if refusal else "good")
            self.run_local(code=1 if refusal else 0)
            steps, at = [], None
            with patch.object(self.make, "creating", guarded):
                self.run_local(code=1 if refusal else 0)
            before = tree(self.out)
            neighbors = snapshot(self.root, self.out)
            self.assertGreaterEqual(len(steps), 8)
            for at in range(1, len(steps) + 1):
                with self.subTest(refusal=refusal, at=at):
                    steps, returned = [], []
                    with patch.object(self.make, "creating", guarded), self.assertRaises(KeyboardInterrupt):
                        self.run_local()
                    self.assertEqual(returned, [True])
                    self.assertEqual(len(steps), at)
                    self.assertEqual(tree(self.out), before)
                    self.assertEqual(snapshot(self.root, self.out), neighbors)
        self.out = self.root / "new/parent/out"
        for at in (1, 2):
            steps, returned = [], []
            with patch.object(self.make, "creating", guarded), self.assertRaises(KeyboardInterrupt):
                self.run_local()
            self.assertEqual(returned, [True])
            self.assertFalse((self.root / "new").exists())

    def test_stop_at_page_start_and_again_during_cleanup(self):
        self.cli()
        earlier = tree(self.out)
        self.put(self.next / "page/build.py", "import time\ntime.sleep(30)")
        neighbors = snapshot(self.root, self.out)
        original = self.make.discard
        numbers = {signal.SIGINT, signal.SIGTERM}
        if hasattr(signal, "SIGBREAK"):
            numbers.add(signal.SIGBREAK)
        for number in numbers:
            with self.subTest(number=number):
                started, sent = [], []

                class Start(subprocess.Popen):
                    def __init__(child, *args, **kwargs):
                        super().__init__(*args, **kwargs)
                        started.append(child)
                        signal.raise_signal(number)
                        sent.append(number)

                def discard(*args):
                    if len(sent) == 1:
                        signal.raise_signal(signal.SIGINT)
                        sent.append(signal.SIGINT)
                    original(*args)

                try:
                    with patch.object(subprocess, "Popen", Start), patch.object(self.make, "discard", discard), \
                            self.assertRaises(KeyboardInterrupt):
                        self.run_local()
                    self.assertEqual(sent, [number, signal.SIGINT])
                    child, = started
                    self.assertIsNotNone(child.returncode)
                    self.assertEqual(tree(self.out), earlier)
                    self.assertEqual(snapshot(self.root, self.out), neighbors)
                finally:
                    for child in started:
                        if child.returncode is None:
                            child.kill()
                            child.wait()

    def test_empty_out_beside_a_kept_output_of_diagnostics_only(self):
        self.put(self.next / "page/build.py", "raise SystemExit(2)")
        self.save("a.json", record("old"))
        self.legacy()               # the first build is refused: --out = the list and not-built/
        earlier = tree(self.out)
        self.save("a.json", record("new"))
        self.stop_run(1, "legacy")                     # stopped for good between the two renames
        old, _ = self.make.siblings(self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(tree(old), earlier)
        self.make.inspect_output(old)        # the kept one is whole: its list agrees with its files
        self.out.mkdir()                     # a script's mkdir -p
        self.restart(True)                   # the next run is refused for a broken list
        self.assertEqual(tree(self.out), earlier)

    def test_kept_output_of_diagnostics_only_follows_the_other_cases(self):
        # The same kept output (a refused build: the list and not-built/, whole by its own list) beside
        # a: the new refused build, moved in whole; c: a folder with a file of somebody's; d: the new build, one file edited.
        self.put(self.next / "page/build.py", "raise SystemExit(2)")
        for case in ("a", "c", "d"):
            with self.subTest(case=case):
                self.out = self.root / case
                self.save("a.json", record("old"))
                self.legacy()
                earlier = tree(self.out)
                self.save("a.json", record("new"))
                self.stop_run(1, "legacy")
                old, fresh = self.make.siblings(self.out)
                self.assertFalse(self.out.exists())
                self.assertEqual(tree(old), earlier)
                self.make.inspect_output(old)
                if case == "a":
                    new = tree(fresh)
                    fresh.rename(self.out)
                    self.restart(False)
                    self.assertEqual(tree(self.out), new)
                    continue
                if case == "c":
                    self.put(self.out / "notes.txt", "mine")
                else:
                    fresh.rename(self.out)
                    self.make.inspect_output(self.out)
                    self.put(self.out / "not-built/view.json", "{}")
                before = tree(self.root)
                line, = self.run_local(code=2).splitlines()
                self.assertIn(str(self.out), line)
                self.assertIn(str(old), line)
                self.assertEqual(tree(self.root), before)

    def legacy(self, flags=""):
        with patch.object(self.make, "build", legacy_builder(flags)):
            self.run_local(code=1)

    def stop_run(self, at, mode="swap"):
        args = ["--records", self.records, "--out", self.out, "--made-at", EPOCH, "--report", self.report]
        if mode in ("repair", "interrupt", "refused"):
            args.extend(["--lists", "missing"])
        result = subprocess.run([sys.executable, "-B", "-c", STOPPED, mode, str(at), *args],
                                cwd=self.root, env=self.env, capture_output=True, encoding="utf-8", timeout=120)
        self.assertEqual(result.returncode, 38 if mode == "interrupt" else 37, result.stderr)

    def restart(self, restored=None):
        # A broken list keeps a new build from hiding what recovery did.
        with patch("sys.stderr", new_callable=StringIO) as stderr, patch.dict(os.environ, self.env, clear=True):
            status = self.make.main(["--records", str(self.records), "--out", str(self.out),
                                     "--lists", str(self.root / "missing"), "--report", str(self.report)])
        lines = stderr.getvalue().splitlines()
        self.assertEqual(status, 1, lines)
        self.assertIn("missing", lines[-1])
        if restored is not None:
            self.assertEqual(len(lines), 1 + restored, lines)
            if restored:
                self.assertIn("was put back", lines[0])
                self.assertIn(str(self.out), lines[0])
            else:
                self.assertNotIn("was put back", stderr.getvalue())
        self.make.inspect_output(self.out)
        self.assertFalse(any(p.name.startswith(".next-make-") or p.name.endswith(".next-make.lock")
                             for p in self.root.iterdir()))

    def stopped_between_moves(self):
        self.save("a.json", record("old"))
        self.run_local()
        earlier = tree(self.out)
        self.save("a.json", record("new"))
        self.stop_run(1)
        old, fresh = self.make.siblings(self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(tree(old), earlier)
        self.assertTrue(fresh.is_dir())
        return earlier, old, fresh

    def test_verified_replacement_keeps_the_new_build(self):
        earlier, old, fresh = self.stopped_between_moves()
        new = tree(fresh)
        self.assertNotEqual(new[Path("view.json")][3], earlier[Path("view.json")][3])
        fresh.rename(self.out)  # Complete the second move, without retirement.
        self.restart(False)
        self.assertEqual(tree(self.out), new)
        self.assertEqual({p.name for p in self.root.iterdir()}, {"next", "records", "out"})
        self.cli()
        self.assertEqual(self.data("view.json")["numbers"]["1"]["id"], "new")

    def test_empty_replacement_restores_before_a_refusal(self):
        earlier, old, fresh = self.stopped_between_moves()
        self.out.mkdir()
        self.restart(True)
        self.assertEqual(tree(self.out), earlier)

    def test_killed_after_removing_the_empty_replacement(self):
        earlier, old, fresh = self.stopped_between_moves()
        self.out.mkdir()
        staged = tree(fresh)
        self.stop_run(1, "repair")
        self.assertFalse(self.out.exists())
        self.assertEqual(tree(old), earlier)
        self.assertEqual(tree(fresh), staged)
        self.restart(True)
        self.assertEqual(tree(self.out), earlier)

    def test_sigint_after_removing_the_empty_replacement(self):
        earlier, old, fresh = self.stopped_between_moves()
        self.out.mkdir()
        staged = tree(fresh)
        self.stop_run(1, "interrupt")
        self.assertFalse(self.out.exists())
        self.assertEqual(tree(old), earlier)
        self.assertEqual(tree(fresh), staged)
        self.assertFalse((self.root / ".out.next-make.lock").exists())
        self.restart(True)
        self.assertEqual(tree(self.out), earlier)

    def test_empty_replacement_identity_before_rmdir(self):
        earlier, old, fresh = self.stopped_between_moves()
        self.out.mkdir()
        staged = tree(fresh)
        recover = self.make.recover
        replacement = self.root / "replacement"
        replacement.mkdir()
        identity = self.make.located(replacement)

        def swap(out, moves, whole, empty):
            self.assertEqual(self.make.located(out), empty)
            out.rename(self.root / "original")
            replacement.rename(out)
            return recover(out, moves, whole, empty)

        with patch.object(self.make, "recover", swap):
            line, = self.run_local(code=2).splitlines()
        self.assertIn(f"{self.out} changed during recovery", line)
        self.assertEqual(self.make.located(self.out), identity)
        self.assertEqual(tree(self.out), {})
        self.assertEqual(tree(old), earlier)
        self.assertEqual(tree(fresh), staged)

    def test_sigint_after_restoring_over_an_empty_replacement(self):
        earlier, old, fresh = self.stopped_between_moves()
        self.out.mkdir()
        self.stop_run(2, "interrupt")
        self.assertEqual(tree(self.out), earlier)
        self.assertFalse(old.exists())
        self.assertFalse((self.root / ".out.next-make.lock").exists())
        self.restart(False)
        self.assertEqual(tree(self.out), earlier)

    def test_unverified_replacement_preserves_both_siblings(self):
        for kind in ("foreign", "changed"):
            with self.subTest(kind=kind):
                self.out = self.root / kind
                if kind == "changed":
                    self.save("a.json", record("replacement"))
                    self.run_local()
                    self.out.rename(self.root / "replacement")
                earlier, old, fresh = self.stopped_between_moves()
                if kind == "foreign":
                    self.put(self.out / "notes.txt", "mine")
                else:
                    (self.root / "replacement").rename(self.out)
                    self.make.inspect_output(self.out)
                    self.put(self.out / "view.json", "{}")
                before = tree(self.root)
                line, = self.run_local(code=2).splitlines()
                self.assertIn(str(self.out), line)
                self.assertIn(str(old), line)
                self.assertEqual(tree(self.root), before)

    def assert_recovery_preserves(self, *folders, stopped=False, unreadable=False):
        before = tree(self.root)
        if stopped:
            self.stop_run("unreadable" if unreadable else 0, "refused")
            self.assertEqual(tree(self.root), before)
        line, = self.run_local(code=2).splitlines()
        self.assertEqual(tree(self.root), before)
        if unreadable:
            self.assertIn("temporarily unreadable", line)
        for folder in (self.out, *folders):
            self.assertIn(str(folder), line)

    def test_empty_out_with_a_partial_refusal(self):
        for first, at in ((False, 1), (True, 1), (False, 2)):
            for stopped in (False, True):
                with self.subTest(first=first, at=at, stopped=stopped):
                    self.out = self.root / f"out-{first}-{at}-{stopped}"
                    self.stop_refusal(at, first, use_page=False)
                    old, fresh = self.make.siblings(self.out)
                    # Somebody moved the remaining public files away and ran mkdir again.
                    self.out.rename(self.root / f"aside-{self.out.name}")
                    self.out.mkdir()
                    names = {"not-built"} if not first else set()
                    if first or at == 2:
                        names.add(self.make.MANIFEST)
                    self.assertEqual(set(os.listdir(old)), names)
                    if first:
                        fresh.rename(self.root / f"staged-{self.out.name}")
                        self.assert_recovery_preserves(old, stopped=stopped)
                    else:
                        self.assert_recovery_preserves(old, fresh, stopped=stopped)

    def test_empty_out_with_a_damaged_or_unreadable_kept_record(self):
        self.part("add", "raise ValueError('bad view')")
        for unreadable in (False, True):
            for stopped in (False, True):
                with self.subTest(unreadable=unreadable, stopped=stopped):
                    self.out = self.root / f"out-{unreadable}-{stopped}"
                    self.legacy()
                    self.stop_run(1, "legacy")
                    old, fresh = self.make.siblings(self.out)
                    self.make.inspect_output(old)
                    self.out.mkdir()
                    target = old / "not-built/view.json"
                    if unreadable:
                        with patch.object(self.make, "fingerprint", fail_one_read(self.make.fingerprint, target)):
                            self.assert_recovery_preserves(old, fresh, stopped=stopped, unreadable=True)
                        self.make.inspect_output(old)
                    else:
                        self.put(target, "edited")
                        self.assert_recovery_preserves(old, fresh, stopped=stopped)

    def test_refused_out_preserves_retired_build_in_new(self):
        for kind in ("foreign", "changed"):
            for stopped in (False, True):
                with self.subTest(kind=kind, stopped=stopped):
                    self.out = self.root / f"{kind}-{stopped}"
                    self.save("a.json", record("old"))
                    self.run_local()
                    earlier = tree(self.out)
                    self.save("a.json", record("new"))
                    self.stop_run(3)  # Retirement just moved .before to .new.
                    old, fresh = self.make.siblings(self.out)
                    self.assertFalse(old.exists())
                    self.assertEqual(tree(fresh), earlier)
                    self.make.inspect_output(self.out)
                    self.put(self.out / ("notes.txt" if kind == "foreign" else "view.json"), "mine")
                    self.assert_recovery_preserves(fresh, stopped=stopped)

    def test_stopped_refusal_over_a_kept_record(self):
        # A refusing builder leaves its private directory occupied. Publication
        # must swap the diagnostics and list separately, even with no public files.
        self.put(self.next / "page/build.py", """
import sys
from pathlib import Path
dest = Path(sys.argv[sys.argv.index("--out") + 1])
(dest / "index.html").write_bytes(b"draft")
raise SystemExit(2)
""")
        for at in (2, 3):
            with self.subTest(at=at):
                self.out = self.root / f"out-{at}"
                self.save("a.json", record("old"))
                self.legacy()
                self.save("a.json", record("new"))
                self.stop_run(at, "legacy draft")
                old, fresh = self.make.siblings(self.out)
                self.make.inspect_output(old)
                self.assertEqual(set(os.listdir(old)), {"not-built", self.make.MANIFEST})
                self.assertEqual((fresh / "page/index.html").read_bytes(), b"draft")
                if at == 2:
                    self.assertEqual(tree(self.out), {})
                    earlier = tree(old)
                    self.restart(True)
                    self.assertEqual(tree(self.out), earlier)
                    self.assertEqual(self.data("not-built/view.json")["numbers"]["1"]["id"], "old")
                else:
                    self.assertEqual(os.listdir(self.out), ["not-built"])
                    self.assertEqual(self.data("not-built/view.json")["numbers"]["1"]["id"], "new")
                    self.assert_recovery_preserves(old)

    def test_stopped_first_build(self):
        self.save("a.json", record("first"))
        self.stop_run(0)
        self.restart(False)
        self.assertFalse(self.out.exists())  # No publication yet.
        self.stop_run(1)
        self.restart(False)
        self.assertEqual(self.data("view.json")["numbers"]["1"]["id"], "first")

    def test_stopped_swap(self):
        for at in (0, 1, 2, "retire", "unlink"):
            with self.subTest(at=at):
                self.out = self.root / str(at)
                self.save("a.json", record("old"))
                self.run_local()
                old = tree(self.out)
                self.save("a.json", record("new"))
                self.stop_run(at, "retiring" if at == "unlink" else "swap")
                self.restart(at == 1)
                if at in (0, 1):  # The second rename commits the replacement.
                    self.assertEqual(tree(self.out), old)
                else:
                    self.assertEqual(self.data("view.json")["numbers"]["1"]["id"], "new")

    def public_files(self):
        return {key: value for key, value in tree(self.out).items() if key.as_posix() in ALL_OUTPUTS}

    def stop_refusal(self, at, first=False, use_page=True):
        self.save("a.json", record("published"))
        if use_page:
            self.install_page()
        else:
            # Exercise the same swap without starting a builder for every
            # step of recovery. The page fields refuse the view instead.
            self.part("add", "if view['numbers']['1']['id'] != 'published': raise ValueError('bad view')")
        self.run_local()
        if use_page:
            self.put(self.next / "page/build.py", "raise SystemExit(2)")
        if not first:
            self.save("a.json", record("old"))
            self.legacy()
        public = self.public_files()
        previous = self.files()[self.make.MANIFEST]
        self.save("a.json", record("new"))
        self.stop_run(at, "legacy")
        return public, previous

    def test_stopped_refusal(self):
        self.part("watch", "return {'changes': []}")
        for first, last in ((True, 3), (False, 4)):
            for at in (*range(last + 1), "retire"):
                with self.subTest(first=first, at=at):
                    self.out = self.root / f"out-{first}-{at}"
                    public, previous = self.stop_refusal(at, first)
                    committed = at in (last, "retire")  # New list went in last.
                    self.restart(at != 0 and not committed)
                    self.assertEqual(self.public_files(), public)
                    if not committed:
                        self.assertEqual(self.files()[self.make.MANIFEST], previous)
                    if first and not committed:
                        self.assertFalse((self.out / "not-built").exists())
                    else:
                        value = self.data("not-built/view.json")["numbers"]["1"]
                        self.assertEqual(value["id"], "new" if committed else "old")

    def test_restored_watch_precedes_the_next_build(self):
        self.part("watch", "return {'changes': [], 'last': before and before['now'], "
                           "'now': view['numbers']['1']['id']}")
        self.save("a.json", record("old"))
        self.run_local()
        self.save("a.json", record("new"))
        self.stop_run(1)
        self.assertEqual(self.run_local().count("was put back"), 1)
        self.assertEqual(self.data("watch.json")["last"], "old")
        self.make.inspect_output(self.out)

    def repair_steps(self, mode):
        # The backup and staging area contain just the four data files,
        # their list, and (for refusals) the diagnostic directory.
        for case, renames, removals in (("gap", 1, 6), ("installed", 1, 6),
                                        ("first", 2, 8), ("repeat", 3, 8), ("complete", 0, 8)):
            for step in range(1, renames + removals + 1):
                with self.subTest(case=case, step=step):
                    if case in ("gap", "installed"):
                        self.save("a.json", record("old"))
                        self.run_local()
                        self.save("a.json", record("new"))
                        self.stop_run(1 if case == "gap" else 2)
                    else:
                        done = {"first": 2, "repeat": 3, "complete": 4}[case]
                        public, previous = self.stop_refusal(done, first=case == "first", use_page=False)

                    lock = f".{self.out.name}.next-make.lock"
                    before = tree(self.root, [lock])
                    self.stop_run(step, mode)
                    after = tree(self.root, [lock])
                    # Moves preserve all entries. Each subsequent step removes
                    # just one. Only a hard exit leaves the kernel lock's file.
                    self.assertEqual(len(before) - len(after), max(0, step - renames))
                    self.assertEqual((self.root / lock).exists(), mode == "repair")
                    if case == "gap" or case == "installed" or step >= renames:
                        self.make.inspect_output(self.out)
                    else:
                        with self.assertRaises(self.make.Refusal):
                            self.make.inspect_output(self.out)
                    self.restart()
                    if case in ("gap", "installed"):
                        expected = "old" if case == "gap" else "new"
                        self.assertEqual(self.data("view.json")["numbers"]["1"]["id"], expected)
                    else:
                        self.assertEqual(self.public_files(), public)
                        if case != "complete":
                            self.assertEqual(self.files()[self.make.MANIFEST], previous)
                        if case == "first":
                            self.assertFalse((self.out / "not-built").exists())
                        else:
                            expected = "new" if case == "complete" else "old"
                            self.assertEqual(self.data("not-built/view.json")["numbers"]["1"]["id"], expected)

    def test_second_hard_stop_at_each_repair_step(self):
        self.repair_steps("repair")

    def test_sigint_at_each_repair_step(self):
        self.repair_steps("interrupt")

    def test_foreign_siblings_and_half_output(self):
        outside = self.root.parent / "outside"
        self.put(outside / "view.json", "personal")
        original = tree(outside)
        for ending in ("before", "new"):
            for kind in ("file", "link", "half"):
                if kind == "half" and ending == "new":
                    continue
                with self.subTest(ending=ending, kind=kind):
                    self.out = self.root / f"{ending}-{kind}"
                    self.run_local()
                    sibling = self.root / f".next-make-{self.out.name}.{ending}"
                    if kind == "file":
                        self.put(sibling, "personal")
                    elif kind == "link":
                        self.symlink(sibling, outside)
                    else:
                        self.put(sibling / "view.json", "incomplete")
                    self.recovery_refusal(sibling.name)
                    self.assertEqual(tree(outside), original)

    def recovery_refusal(self, name):
        before = tree(self.root)
        line, = self.run_local(code=2).splitlines()
        self.assertIn(name, line)
        self.assertEqual(tree(self.root), before)

    def test_foreign_entries_in_stopped_trees(self):
        self.stop_refusal(4)
        old = self.root / ".next-make-out.before"
        new = self.root / ".next-make-out.new"
        self.put(new / "not-built/inputs.json", "unfinished")
        self.put(new / "page/index.html", "unfinished")
        outside = self.root / "personal"
        self.put(outside, "unrelated")
        for folder in (old, new, old / "not-built", new / "not-built", new / "page"):
            for kind in ("file", "folder", "link", "hard link", "wrong type"):
                with self.subTest(folder=folder, kind=kind):
                    name = "page.txt" if folder.name == "page" else "private"
                    if kind in ("link", "hard link", "wrong type"):
                        name = "view.json" if folder.name == "page" else "watch.json"
                    path = folder / name
                    if kind == "link":
                        self.symlink(path, outside)
                    elif kind == "hard link":
                        os.link(outside, path)
                    elif kind in ("folder", "wrong type"):
                        path.mkdir()
                    else:
                        self.put(path, "personal")
                    self.recovery_refusal(name)
                    if path.is_dir():
                        path.rmdir()
                    else:
                        path.unlink()
        self.restart(False)

    def test_repair_with_a_broken_replacement_list(self):
        # Both new entries are present, but the new list fails inspection.
        public, previous = self.stop_refusal(4)
        self.put(self.out / self.make.MANIFEST, "{")
        self.stop_run(2, "repair")  # Both replacements are now back in .new.
        self.assertEqual(self.public_files(), public)
        self.assertFalse((self.out / self.make.MANIFEST).exists())
        self.restart(True)
        self.assertEqual(self.public_files(), public)
        self.assertEqual(self.files()[self.make.MANIFEST], previous)
        self.assertEqual(self.data("not-built/view.json")["numbers"]["1"]["id"], "old")

    def test_unprovable_repair_moves_nothing(self):
        self.stop_refusal(3)
        self.put(self.out / "pairs.json", "edited")
        self.recovery_refusal("pairs.json")

    def test_first_refusal_never_discards_foreign_diagnostics(self):
        self.stop_refusal(2, first=True)
        self.put(self.out / "not-built/notes", "mine")
        self.recovery_refusal("notes")

    def test_neighbours_and_unfinished_checkpoints(self):
        self.run_local()
        self.stop_run(1)
        for path in (".next-make-out.before-extra", ".next-make-out.newer/personal",
                     ".next-make-another.new/inputs.json"):
            self.put(self.root / path, "personal")
        folder = self.root / ".next-make-out.new"
        for path in (".view", ".watch", "page/index.html", "page/view.json"):
            self.put(folder / path, "unfinished")
        neighbours = {k: v for k, v in tree(self.root).items() if v[-1] == b"personal"}
        self.assertIn("was put back", self.run_local())
        self.make.inspect_output(self.out)
        self.assertEqual({k: v for k, v in tree(self.root).items() if k in neighbours}, neighbours)
        self.assertFalse(folder.exists())

    def test_competing_writer_before_repair(self):
        self.run_local()
        self.stop_run(1)
        plan = self.make.recovery_plan
        observed = []

        def held(out):
            self.assertTrue((self.root / ".next-make-out.before").exists())
            self.assertTrue((self.root / ".next-make-out.new").exists())
            lock = self.root / ".out.next-make.lock"
            before = tree(self.root, [lock.name])
            taken = lock.stat().st_mtime_ns
            line, = self.cli(code=1).splitlines()
            self.assertIn("is locked", line)
            self.assertEqual(tree(self.root, [lock.name]), before)
            self.assertEqual(lock.stat().st_mtime_ns, taken)
            observed.append(out)
            return plan(out)

        with patch.object(self.make, "recovery_plan", held):
            self.restart(True)
        self.assertEqual(observed, [self.out])

    def test_competing_writer(self):
        self.out.mkdir()
        before = tree(self.out)
        with self.make.locked(self.out):
            error, = self.cli(code=1).splitlines()
            self.assertIn("locked", error)
            self.assertEqual(tree(self.out), before)
        self.cli()

    def run_local(self, code=0):
        with patch("sys.stderr", new_callable=StringIO) as stderr, patch.dict(os.environ, self.env, clear=True):
            status = self.make.main(["--records", str(self.records), "--out", str(self.out), "--made-at", EPOCH, "--report", str(self.report)])
            self.assertEqual(status, code, stderr.getvalue())
            return stderr.getvalue()

    def test_renames_rollback(self):
        self.cli()
        original = tree(self.out)
        neighbors = snapshot(self.root, self.out)
        rename = os.rename
        for stop in (1, 2):
            for error in (KeyboardInterrupt, OSError):
                with self.subTest(stop=stop, error=error):
                    calls = []

                    def interrupt(a, b):
                        rename(a, b)
                        calls.append((a, b))
                        if len(calls) == stop:
                            raise error("interrupted")

                    with patch.object(os, "rename", interrupt):
                        if error is KeyboardInterrupt:
                            with self.assertRaises(KeyboardInterrupt):
                                self.run_local()
                        else:
                            self.assertIn("interrupted", self.run_local(code=1))
                    self.assertEqual(calls[0][0], self.out)
                    self.assertEqual(tree(self.out), original)
                    self.assertEqual(snapshot(self.root, self.out), neighbors)

    def test_interrupted_first_install(self):
        rename = os.rename
        before = tree(self.root)

        def stop(a, b):
            rename(a, b)
            if b == self.out:
                raise KeyboardInterrupt

        with patch.object(os, "rename", stop), self.assertRaises(KeyboardInterrupt):
            self.run_local()
        self.assertEqual(tree(self.root), before)

    def test_interrupt_in_cleanup_recovers_prior_data(self):
        self.save("a.json", record("one"))
        self.install_page()
        self.cli()
        (self.next / "page/build.py").unlink()
        old = self.files()
        prior = self.out.stat()
        self.save("b.json", record("two", "pine"))
        unlink = Path.unlink  # pathlib of Python 3.9 and 3.10 does not look os.unlink up at call time

        def stop(path, *args, **kwargs):
            unlink(path, *args, **kwargs)
            if (path.name == self.make.PAIRS and path.parent.name == ".next-make-out.new"
                    and os.path.samestat(path.parent.stat(), prior)):
                raise KeyboardInterrupt

        with patch.object(Path, "unlink", stop), self.assertRaises(KeyboardInterrupt):
            self.run_local()
        self.assert_owned(DATA | {self.make.INDEX})
        for name in DATA | {self.make.INDEX}:
            self.assertEqual(self.files()[name], old[name])
        self.cli()
        self.assert_owned(DATA)

    def test_fixed_name_collision_never_registers_cleanup(self):
        path = self.root / ".next-make-out.new"
        mkdir = self.make.Stage.mkdir
        before = {}

        def collision(stage, folder):
            self.assertEqual(folder, path)
            self.put(path / "note", "mine")
            before.update(tree(self.root, [".out.next-make.lock"]))
            return mkdir(stage, folder)

        with patch.object(self.make.Stage, "mkdir", collision):
            self.assertIn(path.name, self.run_local(code=1))
        self.assertEqual(tree(self.root), before)

    def test_substitution_during_build(self):
        self.cli()
        self.part("faults", """
            from pathlib import Path
            Path("out/inputs.json").write_text("mine", encoding="utf-8")
            return []
        """)
        self.assertIn("inputs.json", self.cli(code=1))
        self.assertEqual((self.out / "inputs.json").read_text(encoding="utf-8"), "mine")

    def test_missing_value_skipped(self):
        self.put(self.root / "layer/options.jsonl", '{"id":"inside"}')
        self.assertIn("option 'inside' has no value", self.cli("--lists", "layer"))

    def test_early_failure_leaves_no_page(self):
        self.cli("--lists", "missing", code=1, out_arg=self.out / "a/b")
        self.assertFalse(self.out.exists())

    def test_invalid_enrichment(self):
        self.cli()
        self.part("add", "return 99")
        self.assertIn("for_page.add:", self.cli(code=1))
        self.assert_owned(DATA)

    def test_link_in_diagnostics(self):
        self.put(self.next / "page/build.py", "raise SystemExit(2)")
        self.legacy()
        folder = self.out / self.make.REJECTED
        file = folder / self.make.INPUTS
        outside = self.root / "outside"
        file.rename(outside)
        self.symlink(file, outside)
        self.refusal(str(Path("not-built/inputs.json")))
        folder.rename(self.root / "diagnostics")
        self.symlink(folder, self.root / "diagnostics")
        self.refusal("not-built")

    def test_interrupted_diagnostics_retain_last_build_and_refusal(self):
        self.cli()
        self.put(self.next / "page/build.py", "raise SystemExit(2)")
        self.legacy()
        self.save("a.json", record("one"))
        before = self.files()
        diagnostics = tree(self.out / self.make.REJECTED)
        neighbors = snapshot(self.root, self.out)
        rename = os.rename
        for stop in range(1, 5):
            calls = []

            def interrupt(a, b):
                rename(a, b)
                calls.append((a, b))
                if len(calls) == stop:
                    raise KeyboardInterrupt

            with patch.object(os, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
                self.legacy()
            self.assertEqual(self.files(), before)
            self.assertEqual(tree(self.out / self.make.REJECTED), diagnostics)
            self.assertEqual(snapshot(self.root, self.out), neighbors)
            self.make.inspect_output(self.out)

    def interrupt_after_retirement(self):
        """Ctrl-C right after the previous files are gone, before the publication is left."""
        retire = self.make.Publication.retire

        def stop(*args):
            retire(*args)
            raise KeyboardInterrupt

        with patch.object(self.make.Publication, "retire", stop), self.assertRaises(KeyboardInterrupt):
            self.run_local()

    def test_interrupt_after_retirement_keeps_the_new_build(self):
        self.cli()
        first = self.files()
        self.assertFalse(self.data("view.json")["numbers"])
        self.save("a.json", record("one"))
        neighbors = snapshot(self.root, self.out)
        self.interrupt_after_retirement()
        self.assert_owned(DATA)
        self.assertTrue(self.data("view.json")["numbers"])
        self.assertNotEqual(self.files()["view.json"], first["view.json"])
        self.assertEqual(snapshot(self.root, self.out), neighbors)
        self.cli()
        self.assert_owned(DATA)

    def test_interrupt_after_retirement_keeps_the_refusal_and_the_last_build(self):
        self.cli()
        public = tree(self.out, [self.make.MANIFEST])
        self.put(self.next / "page/build.py", "raise SystemExit(2)")
        self.save("a.json", record("one"))
        neighbors = snapshot(self.root, self.out)
        with patch.object(self.make, "build", legacy_builder("")):
            self.interrupt_after_retirement()
        self.assert_owned(DATA | {"not-built/" + name for name in DATA})
        after = tree(self.out)
        self.assertEqual({key: after[key] for key in public}, public)
        self.assertTrue(self.data("not-built/view.json")["numbers"])
        self.assertEqual(snapshot(self.root, self.out), neighbors)
        self.cli(code=1)

    def test_interrupt_as_the_earlier_list_is_retired_leaves_nothing_beside(self):
        # A refusal over a public build: Ctrl-C right after the folder that held the earlier hidden list
        # is removed. The folder is made again to put the list back, and goes when that is done.
        self.cli()
        public = tree(self.out, [self.make.MANIFEST])
        self.put(self.next / "page/build.py", "raise SystemExit(2)")
        self.save("a.json", record("one"))
        neighbors = snapshot(self.root, self.out)
        rmdir, stopped = Path.rmdir, []

        def stop(path):
            rmdir(path)
            if path.name == ".next-make-out.before" and not stopped:
                stopped.append(path)
                raise KeyboardInterrupt

        with patch.object(Path, "rmdir", stop), self.assertRaises(KeyboardInterrupt):
            self.legacy()
        self.assertEqual(len(stopped), 1)
        self.assert_owned(DATA)
        self.assertEqual(tree(self.out, [self.make.MANIFEST]), public)
        self.assertEqual(snapshot(self.root, self.out), neighbors)
        self.cli(code=1)

    def test_refusing_page_builder_leaves_what_it_did_not_write(self):
        self.save("a.json", record("one"))
        self.put(self.next / "page/build.py",
                 'import sys\nsys.stderr.write("rows[0]: number missing\\n")\nraise SystemExit(2)\n')
        with patch.object(self.make.subprocess, "Popen", self.somebody_else_writes()):
            lines = self.run_local(code=1).splitlines()
        left = self.root / ".next-make-out.new/page"
        self.assertEqual((left / "index.html").read_text(encoding="utf-8"), "my saved draft")
        self.assertEqual((left / "view.json").read_text(encoding="utf-8"), "mine too")
        self.assertIn("Program error: page/build.py: rows[0]: number missing", lines)
        kept, = [line for line in lines if str(left) in line]
        self.assertTrue(kept.endswith(" is left as it is: it is not empty."), kept)
        self.assertFalse(self.out.exists())
        self.assertEqual({path.name for path in self.root.iterdir()},
                         {"next", "records", left.parent.name})

    def somebody_else_writes(self, interrupt=False):
        """A stand-in for subprocess.Popen: before the builder starts, somebody else writes at its two names.

        With `interrupt`, a real SIGINT reaches this process at the worst moment: the builder has just been
        reaped, and the note of how it ended is not yet taken (as between two lines inside `subprocess`).
        A caller that does not hold interrupts back there loses the builder's end for good: asked again,
        `subprocess` answers 0 for a child that is already reaped.
        """
        class Start(subprocess.Popen):
            def __init__(child, command, **kwargs):
                if "next/page/build.py" in command:
                    dest = Path(command[command.index("--out") + 1])
                    (dest / "index.html").write_text("my saved draft", encoding="utf-8")
                    (dest / "view.json").write_text("mine too", encoding="utf-8")
                child.told = not interrupt or "next/page/build.py" not in command
                super().__init__(command, **kwargs)

            def poll(child):
                if child.told:
                    return super().poll()
                status = super().poll()
                if status is None:
                    return None
                child.told = True
                # Simulate the gap after reaping but before recording status
                # without relying on POSIX waitpid or WNOHANG.
                child.returncode = 0
                signal.raise_signal(signal.SIGINT)
                child.returncode = status
                return status

        return Start

    def test_interrupt_as_the_builder_refuses_leaves_what_it_did_not_write(self):
        # Previously the code read and saved the builder’s exit status in two steps. An interrupt between
        # them made a refusal look like a builder that was stopped, and the two names were removed.
        self.save("a.json", record("one"))
        self.put(self.next / "page/build.py", "raise SystemExit(2)\n")
        with patch.object(self.make.subprocess, "Popen", self.somebody_else_writes(interrupt=True)), \
                patch("sys.stderr", new_callable=StringIO) as stderr, \
                patch.dict(os.environ, self.env, clear=True), self.assertRaises(KeyboardInterrupt):
            self.make.main(["--records", str(self.records), "--out", str(self.out), "--made-at", EPOCH, "--report", str(self.report)])
        left = self.root / ".next-make-out.new/page"
        self.assertEqual((left / "index.html").read_text(encoding="utf-8"), "my saved draft")
        self.assertEqual((left / "view.json").read_text(encoding="utf-8"), "mine too")
        self.assertIn(f"{left} is left as it is: it is not empty.", stderr.getvalue().splitlines())
        self.assertEqual({path.name for path in self.root.iterdir()}, {"next", "records", left.parent.name})

    def test_interrupt_while_the_builder_runs_removes_what_the_builder_wrote(self):
        # No record: the stand-in check stays silent, so the only lines are the three notes.
        self.put(self.next / "page/build.py", """
import sys, time
from pathlib import Path
out = Path(sys.argv[4])
(out / "view.json").write_text("{}", encoding="utf-8")
(out / "index.html").write_text("<p>half a page", encoding="utf-8")
(out.parent.parent / "builder-is-writing").mkdir()
time.sleep(30)
""")
        marker = self.root / "builder-is-writing"
        Popen = subprocess.Popen

        class Start(Popen):
            def poll(child):
                status = super().poll()
                if status is None and marker.exists():
                    marker.rmdir()
                    signal.raise_signal(signal.SIGINT)
                return status

        began = time.monotonic()
        with patch.object(self.make.subprocess, "Popen", Start), \
                patch("sys.stderr", new_callable=StringIO) as stderr, \
                patch.dict(os.environ, self.env, clear=True), self.assertRaises(KeyboardInterrupt):
            self.make.main(["--records", str(self.records), "--out", str(self.out), "--made-at", EPOCH, "--report", str(self.report)])
        # The builder would sleep for 30 s: the interrupt does not wait for it.
        self.assertLess(time.monotonic() - began, 15)
        self.assertEqual(stderr.getvalue().splitlines(), MISSING[:-1])
        self.assertEqual({path.name for path in self.root.iterdir()}, {"next", "records"})

    def test_builder_starts_with_interrupts_let_in(self):
        # The command holds SIGINT and SIGTERM back while the builder runs. The builder must not
        # inherit that: a Ctrl-C at the terminal, which goes to both, has to reach it.
        self.save("a.json", record("one"))
        self.put(self.next / "page/build.py", """
import signal, sys
held = set()
if hasattr(signal, "pthread_sigmask"):
    held = signal.pthread_sigmask(signal.SIG_BLOCK, []) & {signal.SIGINT, signal.SIGTERM}
sys.stderr.write("held back in the builder: %d\\n" % len(held))
raise SystemExit(2)
""")
        lines = self.run_local(code=1).splitlines()
        self.assertIn("Program error: page/build.py: held back in the builder: 0", lines)

    def test_interrupt_and_request_to_end_together_leave_nothing_beside(self):
        # SIGINT and SIGTERM both arrive while the builder runs (a supervisor that sends one after the
        # other). Two interrupts in a row would cut into the clearing away and leave the builder's folder.
        self.put(self.next / "page/build.py", """
import sys, time
from pathlib import Path
out = Path(sys.argv[4])
(out / "view.json").write_text("{}", encoding="utf-8")
(out / "index.html").write_text("<p>half a page", encoding="utf-8")
(out.parent.parent / "builder-is-writing").mkdir()
time.sleep(30)
""")
        marker = self.root / "builder-is-writing"
        before = signal.signal(signal.SIGTERM, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGTERM, before)

        class Start(subprocess.Popen):
            def poll(child):
                status = super().poll()
                if status is None and marker.exists():
                    marker.rmdir()
                    with self.make.creating():  # Both are there before either is let in.
                        signal.raise_signal(signal.SIGINT)
                        signal.raise_signal(signal.SIGTERM)
                return status

        for _ in range(5):
            with patch.object(self.make.subprocess, "Popen", Start), \
                    patch("sys.stderr", new_callable=StringIO), \
                    patch.dict(os.environ, self.env, clear=True), self.assertRaises(KeyboardInterrupt):
                self.make.main(["--records", str(self.records), "--out", str(self.out), "--made-at", EPOCH, "--report", str(self.report)])
            self.assertEqual({path.name for path in self.root.iterdir()}, {"next", "records"})

    def test_error_then_interrupt_still_stops_the_builder(self):
        # Two things at once: an error while the command waits for the builder, and a real SIGINT on the
        # very next line that runs in page() after it. Code that stops the builder in an error handler
        # which can itself be interrupted leaves the builder running, and what it writes later lies beside
        # --out without a word.
        self.put(self.next / "page/build.py", "import time\ntime.sleep(30)\n")
        started, state = [], {"error": False, "sent": False}

        class Start(subprocess.Popen):
            def __init__(child, command, **kwargs):
                super().__init__(command, **kwargs)
                if "next/page/build.py" in command:
                    started.append(child)

        def stop_what_is_left():
            for child in started:
                if child.returncode is None:
                    child.kill()
                    child.wait()

        def no_clock(seconds):
            raise OSError("the clock is gone")

        def in_page(frame, event, arg):
            if event == "exception" and arg[0] is OSError:
                state["error"] = True
            elif event == "line" and state["error"] and not state["sent"]:
                state["sent"] = True
                signal.raise_signal(signal.SIGINT)
            return in_page

        def trace(frame, event, arg):
            return in_page if frame.f_code.co_name == "page" else None

        self.addCleanup(stop_what_is_left)
        with patch.object(self.make.subprocess, "Popen", Start), \
                patch.object(self.make, "time", SimpleNamespace(sleep=no_clock)), \
                patch("sys.stderr", new_callable=StringIO), patch.dict(os.environ, self.env, clear=True):
            sys.settrace(trace)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    self.make.main(["--records", str(self.records), "--out", str(self.out), "--made-at", EPOCH, "--report", str(self.report)])
            finally:
                sys.settrace(None)
        self.assertTrue(state["sent"])
        child, = started
        self.assertIsNotNone(child.returncode, "the builder was left running")
        self.assertEqual({path.name for path in self.root.iterdir()}, {"next", "records"})


if hasattr(signal, "pthread_sigmask"):
    class AsOnWindows(Make):
        simulate = True

        def test_sharing_violations_in_parent_and_child(self):
            code = """
import os, signal, sys
from pathlib import Path
assert not hasattr(signal, "pthread_sigmask")
assert sys.modules.get("fcntl") is None
folder = Path(root) / "held"
folder.mkdir(exist_ok=True)
file = folder / "file"
other = folder / "other"
other.touch()
with file.open("wb"):
    for operation in (file.unlink, lambda: file.rename(other), lambda: file.replace(other),
                      lambda: other.replace(file), lambda: folder.rename(folder.with_name("moved"))):
        try:
            operation()
        except PermissionError as error:
            assert error.errno == 13
        else:
            raise AssertionError(operation)
file.unlink()
lock = folder / ".out.next-make.lock"
fd = os.open(lock, os.O_CREAT | os.O_RDWR)
try:
    try:
        os.unlink(lock)
    except PermissionError as error:
        assert error.errno == 13
    else:
        raise AssertionError(lock)
finally:
    os.close(fd)
lock.unlink()
"""
            exec(code, {"root": self.root})
            subprocess.run([sys.executable, "-B", "-c", "root = '.'\n" + code], cwd=self.root,
                           timeout=120, env=self.env, check=True)


if __name__ == "__main__":
    sys.path.insert(0, str(NEXT.parent / "scripts"))
    import in_parts
    sys.exit(in_parts.main())
