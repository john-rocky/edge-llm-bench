"""Verify which checks make.py runs. The record tests also need the benchmark scripts."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import gzip
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from next.tests import test_make as base

NODE = os.environ.get("NODE") or shutil.which("node")
needs_node = unittest.skipUnless(NODE, "Node is needed to check the drawn page.")
NO_NODE = "The drawn page was not checked: this machine has no Node."
DRAWN = "page/check_drawn.py"
AT = "2026-12-30T00:00:00+09:00"

PLACE = """
import copy
lists["tasks"]["see"]["label"] = "changed"
new = copy.deepcopy(view)
new["numbers"]["1"]["beside"][0]["details"] = True
return new
"""
AUDIT = """
def placed(seen, written, lists):
    assert lists["tasks"]["see"]["label"] == "untouched"
    assert seen["numbers"]["1"]["beside"] == [{"text": "steady"}]
    expected = [{"text": "steady", "details": True}]
    if written["numbers"]["1"]["beside"] != expected:
        return [{"text": "steady disappeared"}]
    return []
"""
BUILD = """
import json, sys
from pathlib import Path
view = json.loads(Path(sys.argv[2]).read_bytes())
number = view["numbers"]["1"]["speed"]
assert "--pairs" in sys.argv and "--lists" in sys.argv
(Path(sys.argv[4]) / "index.html").write_text(str(number), encoding="utf-8")
"""
CHECK = """
import json, sys
from pathlib import Path
_, dist, folder, jobs, n = sys.argv
assert (dist, jobs, n) == ("--dist", "--jobs", "1")
path = Path(folder)
speed = json.loads((path / "view.json").read_bytes())["numbers"]["1"]["speed"]
shown = (path / "index.html").read_text(encoding="utf-8")
print("1 states drawn, 1 of 1 selections before sort, folds, search and details")
if shown != str(speed):
    print(f"speed {shown} differs from {speed}")
    print("1 faults")
    print("1 places compared")
    raise SystemExit(1)
print("0 faults")
print("1 places compared")
"""


def blocked(test, *words):
    before = base.tree(test.out)
    reasons = test.make.not_to_publish(test.out)
    test.assertEqual(base.tree(test.out), before)
    test.assertTrue(any(all(word in line for word in words) for line in reasons), reasons)
    return reasons


def run_checked(test, code=0):
    # Keep the CLI checks for stray writes and stdout when running make in
    # process so the checker can start Node without an extra Python process.
    before = base.snapshot(test.root, test.out)
    with redirect_stdout(StringIO()) as stdout:
        message = test.run_local(code=code)
    test.assertEqual(stdout.getvalue(), "")
    test.assertEqual(base.snapshot(test.root, test.out), before)
    return message


class Checks(base.Make):
    def setUp(self):
        super().setUp()
        self.records = self.root / "results/raw"
        self.records.mkdir(parents=True)
        self.env["NODE"] = sys.executable  # the checker double needs no real Node
        self.save("one.json", dict(base.record("one", speed=47), beside=[{"text": "steady"}]))
        self.put(self.next / "lists/tasks.jsonl", '{"id":"see","label":"untouched"}')
        self.part("faults", 'lists["tasks"]["see"]["label"] = "checked"\nreturn []')
        self.part("watch", "return {'changes': []}")
        self.place(PLACE)
        self.put(self.next / "check/placement.py", AUDIT)
        self.put(self.next / "page/build.py", BUILD)
        self.put(self.next / DRAWN, CHECK)

    def place(self, body):
        self.put(self.next / "for_page.py", base.function("add", "pass") + base.placing(body))

    def drop_word(self):
        # Even a placer that accidentally shares a nested list must be caught.
        self.place(PLACE.replace("copy.deepcopy(view)", "view.copy()").replace(
            'new["numbers"]["1"]["beside"][0]["details"] = True',
            'new["numbers"]["1"]["beside"].pop()'))

    def test_missing_word(self):
        self.cli()
        self.drop_word()
        self.save("one.json", dict(base.record("one", speed=49), beside=[{"text": "steady"}]))
        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
            message = run_checked(self, code=4)
        self.assertEqual([call.args[0][2] for call in start.call_args_list],
                         ["next/page/build.py", "next/" + DRAWN])
        self.assertIn("placement.placed: steady disappeared", message)
        view = self.data("view.json")
        self.assertEqual(view["numbers"]["1"]["beside"], [])
        self.assertEqual(view["differs"], [{"text": "placement.placed: steady disappeared"}])
        self.assertEqual(self.data("watch.json")["changes"], [])
        self.assertEqual((self.out / "index.html").read_bytes(), b"49")
        self.assertEqual(list(self.data(self.make.MANIFEST)["checks"].values()), ["ran"] * 5)
        blocked(self, "view.json", "differs", "1")

    def test_both_findings_without_watch(self):
        self.drop_word()
        self.part("faults", 'return [{"text": "wrong row", "row": "r1"}]')
        (self.next / "watch.py").unlink()
        self.put(self.next / "page/build.py", BUILD.replace("str(number)", 'json.dumps(view)'))
        self.put(self.next / DRAWN, CHECK.split("if shown")[0] +
                 'assert json.loads(shown) == json.loads((path / "view.json").read_bytes())')
        message = self.cli(code=4)
        self.assertLess(message.index("wrong row"), message.index("steady disappeared"))
        view = self.data("view.json")
        self.assertEqual(view["differs"], [
            {"text": "check.faults: wrong row", "row": "r1"},
            {"text": "placement.placed: steady disappeared"}])
        self.assertEqual(self.data("index.html"), view)
        blocked(self, "differs", "2")

    def test_changed_digit(self):
        self.cli()
        self.put(self.next / "page/build.py", BUILD.replace("str(number)", "str(number + 1)"))
        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
            message = run_checked(self, code=4)
        self.assertEqual([call.args[0][2] for call in start.call_args_list],
                         ["next/page/build.py", "next/" + DRAWN])
        self.assertIn(DRAWN + ": speed 48 differs from 47", message)
        self.assertEqual((self.out / "index.html").read_bytes(), b"48")
        self.assertEqual(self.data("view.json")["numbers"]["1"]["speed"], 47)
        self.assertNotIn("differs", self.data("view.json"))
        self.assertTrue((self.out / "watch.json").exists())
        self.assertEqual(self.data(self.make.MANIFEST)["checks"][DRAWN], "found 1 line")
        blocked(self, DRAWN, "found", "1")

    def test_builder_findings(self):
        # The builder ends with 4: a page is there, and its own view says what differs.
        found = BUILD.replace("str(number)", "json.dumps(view)").replace("(Path(sys.argv[4])", """
view["differs"] = [*view.get("differs", ()), {"text": "no words for steady"}]
print("no words for steady", file=sys.stderr)
print("Unlisted word 'steady'.")
(Path(sys.argv[4]) / "view.json").write_text(json.dumps(view), encoding="utf-8")
(Path(sys.argv[4])""") + "raise SystemExit(4)\n"
        same = CHECK.split("if shown")[0] + 'assert json.loads(shown) == json.loads((path / "view.json").read_bytes())'
        self.put(self.next / DRAWN, same)
        self.put(self.next / "page/build.py", found)
        message = self.cli(code=4)
        self.assertIn("page/build.py: no words for steady", message)
        self.assertIn("page/build.py: Unlisted word 'steady'.", message)      # said, and no fault
        self.assertEqual(self.data("view.json")["differs"], [{"text": "no words for steady"}])
        self.assertEqual(self.data("index.html"), self.data("view.json"))
        self.assertEqual(list(self.data(self.make.MANIFEST)["checks"].values()), ["ran"] * 5)
        self.assertEqual(len(blocked(self, "view.json", "differs", "1")), 1)
        # Behind the findings of the two checks before it.
        self.drop_word()
        self.part("faults", 'return [{"text": "wrong row", "row": "r1"}]')
        self.cli(code=4)
        self.assertEqual([entry["text"] for entry in self.data("view.json")["differs"]],
                         ["check.faults: wrong row", "placement.placed: steady disappeared", "no words for steady"])
        self.assertEqual(self.data("index.html"), self.data("view.json"))
        # A 4 without a finding, without its view, or with another view is a broken builder.
        before = {name: (self.out / name).read_bytes() for name in ("view.json", "index.html", "pairs.json")}
        for body in (
            found.replace('print("no words for steady", file=sys.stderr)', ""),
            found.replace('{"text": "no words for steady"}', ""),
            found.replace('view["differs"] = [', 'view["numbers"]["1"]["speed"] += 1; view["differs"] = ['),
            found.replace('[*view.get("differs", ()), ', "["),
            found.replace('(Path(sys.argv[4]) / "view.json").write_text(json.dumps(view), encoding="utf-8")', ""),
        ):
            with self.subTest(body=body):
                self.assertNotEqual(body, found)
                self.put(self.next / "page/build.py", body)
                self.assertIn("page/build.py: ", self.cli(code=1))
                self.assertEqual({name: (self.out / name).read_bytes() for name in before}, before)

    def test_watch_cannot_take_a_finding_away(self):
        self.cli()
        before = {name: (self.out / name).read_bytes() for name in ("view.json", "index.html", "pairs.json")}
        self.part("faults", 'return [{"text": "wrong row", "row": "r1"}]')
        for body in ('view.pop("differs")', 'view["differs"].clear()', 'view["differs"][0]["text"] = "fine"',
                     'view["differs"].append({"text": "one more"})'):
            with self.subTest(body=body):
                self.part("watch", body + "\nreturn {'changes': []}")
                self.assertIn("watch.watch: changed `differs`", self.cli(code=1))
                self.assertEqual({name: (self.out / name).read_bytes() for name in before}, before)
        self.part("watch", "return {'changes': []}")
        self.cli(code=4)
        blocked(self, "differs", "1")

    def test_report_counts_lines(self):
        self.drop_word()
        self.put(self.next / DRAWN, """
print("1 states drawn, 1 of 1 selections before sort, folds, search and details")
for n in range(40):
    print(f"difference {n}")
print("75 faults")
print("100 places compared")
raise SystemExit(1)
""")
        message = self.cli("--every-check", code=4).splitlines()
        for n in range(40):
            self.assertIn(f"{DRAWN}: difference {n}", message)
        self.assertIn(f"{DRAWN}: 75 faults", message)
        self.assertEqual(self.data(self.make.MANIFEST)["checks"][DRAWN], "found 75 lines")
        self.assertEqual(len(blocked(self, DRAWN, "found 75 lines")), 2)
        blocked(self, "differs", "1")

    def test_progress_does_not_hide_what_was_found(self):
        # Words on standard error that are no failure (which portion is drawn, a second try) leave the report as it is.
        self.put(self.next / DRAWN, """
import sys
print("Node portion 1, draws 1-48 of 460", file=sys.stderr)
print("Node portion 2, draws 49-96 of 460 (retrying)", file=sys.stderr)
print("difference A")
print("1 faults")
print("9 places compared")
raise SystemExit(1)
""")
        message = self.cli("--every-check", code=4).splitlines()
        self.assertIn(f"{DRAWN}: difference A", message)
        self.assertEqual(self.data(self.make.MANIFEST)["checks"][DRAWN], "found 1 line")
        blocked(self, DRAWN, "found 1 line")

    def test_a_word_without_a_line_is_told(self):
        # The builder ends with 0 and says it on standard output, which a make keeps empty.
        self.put(self.next / "page/build.py", BUILD + """
print("Unlisted word 'a new timer was used'.")
print("Unlisted reason 'no sunshine'.")
""")
        message = run_checked(self).splitlines()
        self.assertEqual([line for line in message if "Unlisted" in line],
                         ["page/build.py: Unlisted word 'a new timer was used'.", "page/build.py: Unlisted reason 'no sunshine'."])
        self.assertEqual(self.data(self.make.MANIFEST)["checks"][DRAWN], "ran")
        self.assertNotIn("differs", self.data("view.json"))
        self.assertEqual(self.make.not_to_publish(self.out), [])

    def test_broken_checks(self):
        self.cli()
        before = base.tree(self.out)
        for part, body, clue in (
            ("check/placement.py", "def placed(*args): raise RuntimeError('audit broke')", "audit broke"),
            (DRAWN, "raise RuntimeError('checker broke')", "checker broke"),
            (DRAWN, "print('wrong\\n1 faults\\n2 places compared')\nraise RuntimeError('late')", "late"),
            (DRAWN, "raise SystemExit(1)", "exit 1"),
            (DRAWN, "print('wrong')\nraise SystemExit(7)", "wrong"),
            (DRAWN, "import os, signal; os.kill(os.getpid(), signal.SIGTERM)", DRAWN),
        ):
            with self.subTest(body=body):
                self.put(self.next / "check/placement.py", AUDIT)
                self.put(self.next / part, body)
                self.assertIn(clue, self.cli(code=1))
                self.assertEqual(base.tree(self.out), before)
                self.assertEqual(self.make.not_to_publish(self.out), [])

    def test_no_page(self):
        (self.next / "for_page.py").unlink()
        (self.next / "page/build.py").unlink()
        self.cli()
        blocked(self, "index.html")
        blocked(self, "placement.placed", "for_page.place is absent")
        for name in (self.make.CONTRACT, self.make.BUILD, DRAWN):
            blocked(self, name, "page/build.py is absent")

    def test_no_node(self):
        self.env.update(NODE="", PATH=str(self.records))
        self.put(self.next / DRAWN, "raise SystemExit('must not start')")
        self.assertEqual(self.cli().splitlines(), [NO_NODE])
        self.assertEqual((self.out / "index.html").read_bytes(), b"47")
        checks = self.data(self.make.MANIFEST)["checks"]
        self.assertIn("no Node", checks[DRAWN])
        self.assertEqual(list(checks.values()).count("ran"), 4)
        self.assertEqual(len(blocked(self, DRAWN, "no Node")), 1)
        before = base.tree(self.out)
        self.assertEqual(self.cli("--every-check", code=2).splitlines(), [NO_NODE])
        self.assertEqual(base.tree(self.out), before)
        # A refused rebuild must not confer its own check history on the old page.
        self.env["NODE"] = sys.executable
        self.cli(code=1)
        self.assertEqual(base.tree(self.out), before)
        self.assertEqual(len(blocked(self, DRAWN, "no Node")), 1)

    def test_complete_and_legacy(self):
        self.cli()
        self.assertEqual(self.make.not_to_publish(self.out), [])
        obj = self.data(self.make.MANIFEST)
        checks = obj.pop("checks")
        self.assertEqual(sorted(checks.values()), ["ran"] * 5)
        for bad in (None, {}, dict(checks, extra="ran"), {**checks, DRAWN: False}):
            self.put(self.out / self.make.MANIFEST, json.dumps(dict(obj, checks=bad)))
            with self.assertRaises(self.make.Refusal):
                self.make.not_to_publish(self.out)
        self.put(self.out / self.make.MANIFEST, json.dumps(obj))
        self.make.inspect_output(self.out)
        blocked(self, "checks")
        old, _ = self.make.siblings(self.out)
        self.out.rename(old)
        self.assertIn("was put back", self.run_local())
        self.assertEqual(self.make.not_to_publish(self.out), [])

    def test_checker_failure_is_not_missing_node(self):
        self.env["PATH"] = str(self.records)  # NODE alone is enough
        self.cli()
        before = base.tree(self.out)
        self.put(self.next / DRAWN, f"print({NO_NODE!r})\nraise SystemExit(2)")
        self.assertIn(DRAWN + ": " + NO_NODE, self.cli(code=1))
        self.assertEqual(base.tree(self.out), before)
        self.assertEqual(self.make.not_to_publish(self.out), [])
        (self.next / DRAWN).unlink()
        self.assertIn(DRAWN + ":", self.cli(code=1))
        self.assertEqual(base.tree(self.out), before)
        self.assertEqual(self.make.not_to_publish(self.out), [])

    def test_refusal_limit(self):
        self.put(self.next / DRAWN, "for i in range(207): print(i)\nraise SystemExit(1)")
        lines = self.cli(code=1).splitlines()
        self.assertEqual(lines[:-1], [f"{DRAWN}: {i}" for i in range(200)])
        self.assertIn("7 more", lines[-1])
        self.assertEqual(len((self.out / "not-built/faults.txt").read_bytes().splitlines()), 207)
        self.assertFalse((self.out / "index.html").exists())

    def test_placement_limit(self):
        self.put(self.next / "check/placement.py", """
def placed(seen, written, lists):
    return [{"text": str(i)} for i in range(203)]
""")
        lines = self.cli(code=4).splitlines()
        self.assertEqual(lines, [f"placement.placed: {i}" for i in range(203)])
        self.assertEqual(self.data("view.json")["differs"], [{"text": line} for line in lines])
        blocked(self, "differs", "203")

    def test_checker_cannot_claim_a_replacement(self):
        self.cli()
        before = base.tree(self.out)
        self.put(self.next / DRAWN, """
from pathlib import Path
import sys
folder = Path(sys.argv[2])
draft = folder / "draft"
draft.write_bytes(b"unrelated")
draft.replace(folder / "index.html")
raise SystemExit(2)
""")
        self.assertIn(DRAWN + ":", self.run_local(code=1))
        _, staged = self.make.siblings(self.out)
        self.assertEqual((staged / "index.html").read_bytes(), b"unrelated")
        self.assertEqual(base.tree(self.out), before)

    def test_cannot_start_checker(self):
        self.cli()
        before = base.tree(self.out)
        start = subprocess.Popen

        def launch(command, **kwargs):
            if "next/" + DRAWN in command:
                raise OSError("cannot start the checker")
            return start(command, **kwargs)

        with patch.object(subprocess, "Popen", launch):
            self.assertIn(DRAWN + ": cannot start the checker", self.run_local(code=1))
        self.assertEqual(base.tree(self.out), before)

    def test_interrupt_checker(self):
        self.cli()
        before = base.tree(self.out)
        ready = self.root.parent / "checking"
        self.put(self.next / DRAWN, f"""
from pathlib import Path
import os, time
if hasattr(os, "killpg"):
    assert os.getpgrp() == os.getpid()
Path({str(ready)!r}).touch()
time.sleep(15)
""")
        around = base.snapshot(self.root, self.out)
        children, waited = [], []

        class Start(subprocess.Popen):
            def __init__(child, command, **kwargs):
                super().__init__(command, **kwargs)
                if "next/" + DRAWN in command:
                    children.append(child)

            def poll(child):
                status = super().poll()
                if status is None and ready.exists():
                    signal.raise_signal(signal.SIGINT)
                return status

            def wait(child, *args, **kwargs):
                result = super().wait(*args, **kwargs)
                waited.append(child)
                return result

        try:
            with patch.object(subprocess, "Popen", Start), self.assertRaises(KeyboardInterrupt):
                self.run_local()
            checker, = children
            self.assertIn(checker, waited)
            self.assertIsNotNone(checker.returncode)
            self.assertNotEqual(checker.returncode, 0)
            self.assertEqual(base.tree(self.out), before)
            self.assertEqual(base.snapshot(self.root, self.out), around)
        finally:
            for child in children:
                if child.returncode is None:
                    child.kill()
                    child.wait()


# The command and its children record calls in the same log. Imports by
# themselves do not count (table.py already imports placement).
PROFILE = """
from inspect import CO_OPTIMIZED
import os, sys
from pathlib import Path
root = Path(os.environ["CHECK_ROOT"])
seen = set()
def record(frame, event, arg):
    if event != "call":
        return
    code = frame.f_code
    if code in seen:
        return
    seen.add(code)
    path = Path(code.co_filename)
    if path.parent not in (root / "page", root / "check"):
        return
    if code.co_flags & CO_OPTIMIZED or (code.co_name == "<module>" and frame.f_globals.get("__name__") == "__main__"):
        with open(os.environ["CHECK_LOG"], "a", encoding="utf-8") as log:
            print(path.relative_to(root).as_posix(), code.co_name, file=log)
sys.setprofile(record)
"""


def assert_called(folder, calls):
    programs = {p.relative_to(folder).as_posix() for part in ("check", "page")
                for p in (folder / part).glob("check*.py") if p.is_file()}
    programs.add("check/placement.py")
    missing = programs - {line.split(" ", 1)[0] for line in calls}
    if missing:
        raise AssertionError("Never called: " + ", ".join(sorted(missing)))


def traced(test, code=0):
    log = test.root.parent / "calls"
    test.put(log, "")
    test.put(test.root / "sitecustomize.py", PROFILE)
    test.env.update(PYTHONPATH=str(test.root), CHECK_ROOT=str(test.next), CHECK_LOG=str(log))
    previous = sys.getprofile()
    try:
        with patch.dict(os.environ, test.env):
            runpy.run_path(str(test.root / "sitecustomize.py"))
            message = run_checked(test, code)
    finally:
        sys.setprofile(previous)
    return message, log.read_text(encoding="utf-8").splitlines()


def assert_order(test, calls):
    assert_called(test.next, calls)
    order = ["check/table.py faults", "check/placement.py placed", "page/contract.py faults",
             "page/check_words.py faults", "page/build.py inline", DRAWN + " main"]
    positions = [calls.index(name) for name in order]
    test.assertEqual(positions, sorted(positions))


class SampleFaults:
    """Apply the same changes to optional sample records and a small page fixture."""
    def test_sample_word(self):
        from next import for_page
        place = for_page.place

        def drop(*args):
            view = place(*args)
            for row in view["rows"]:
                for cell in row["cells"].values():
                    for group in (cell.get("beside", {}), *cell.get("beside_in", {}).values()):
                        for words in group.values():
                            if words:
                                words.pop()
                                return view
            raise AssertionError("sample has no word")

        with patch.object(for_page, "place", drop), patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
            message = self.found()
        self.assertEqual(start.call_count, 2 if NODE else 1)
        self.assertRegex(message, r"placement\.placed: rows\..*\.beside.* shows missing, expected")

        view = json.loads((self.out / "view.json").read_bytes())
        self.assertIn("placement.placed:", view["differs"][0]["text"])
        html = (self.out / "index.html").read_text(encoding="utf-8")
        embedded = re.search(r'<script [^>]*id="view">(.+?)</script>', html)
        self.assertEqual(json.loads(embedded[1]), view)
        blocked(self, "differs")

    @needs_node
    def test_sample_digit(self):
        move = self.make.Stage.move
        inputs = []

        def change(stage, source, target):
            move(stage, source, target)
            if target.name == "index.html":
                inputs.append((target.parent / "view.json").read_bytes())
                html = target.read_text(encoding="utf-8")
                match = re.search(r'"v":-?([0-9])', html)
                digit = str(int(match[1]) % 9 + 1)
                target.write_text(html[:match.start(1)] + digit + html[match.end(1):], encoding="utf-8")

        with patch.object(self.make.Stage, "move", change):
            message = self.found()
        self.assertIn(DRAWN + ":", message)
        self.assertIn("index.html data.", message)
        self.assertEqual(inputs, [(self.out / "view.json").read_bytes()])
        blocked(self, DRAWN, "found")


class Assembly(SampleFaults, base.Make):
    def setUp(self):
        super().setUp()
        # Use the real placement, builder and page checks. Supply an independent
        # table so this also runs without the old benchmark's record reader.
        shutil.copytree(base.NEXT, self.next, dirs_exist_ok=True)
        self.reader(base.READ, base.WENT)
        self.part("choose", """
            import json
            from pathlib import Path
            path = Path(__file__).parent / "page/samples/02-releases.json"
            return json.loads(path.read_bytes()), [], {}
        """)
        self.part("faults", "return []")
        self.part("watch", "return {'changes': []}")
        self.part("read_lists", 'return {"words": {"older release": {"text": "older release", "place": "head"}}}')
        self.env["NODE"] = os.environ.get("NODE", "")
        run_checked(self)
        self.before = (self.out / "index.html").read_bytes()

    def found(self):
        message = run_checked(self, code=4)
        self.assertNotEqual((self.out / "index.html").read_bytes(), self.before)
        return message

    @needs_node
    def test_every_check_is_called(self):
        _, calls = traced(self)
        assert_order(self, calls)
        for part in ("page", "check"):
            with self.subTest(part=part):
                extra = self.next / part / "check_something.py"
                extra.touch()
                with (self.next / "make.py").open("a", encoding="utf-8") as command:
                    command.write(f"\n# next/{part}/check_something.py\n")
                _, calls = traced(self)
                with self.assertRaisesRegex(AssertionError, part + r"/check_something\.py"):
                    assert_called(self.next, calls)
                extra.unlink()


class Pair(base.Make):
    @needs_node
    def test_pair_word_missing_from_table(self):
        # Feed the chooser four already-read launches. Use the real lists, checks and page.
        shutil.copytree(base.NEXT, self.next, dirs_exist_ok=True)
        from next import choose
        from next.check.records import index

        with gzip.open(self.next / "check/tests/scenes.jsonl.gz", "rt", encoding="utf-8") as stream:
            launches = next(s["launches"] for s in map(json.loads, stream) if s["name"] == "single")
        records = [dict(source=p, record=r, went="number", why=None, to=[x["id"] for x in group])
                   for (p, r), group in index(launches).items()]
        self.reader("return launches, ledger", base.WENT)
        from next import read
        read.launches, read.ledger = launches, records
        self.env["NODE"] = NODE
        lists = self.next.parent / "mine/lists"         # lists of one's own that ask for the comparisons
        lists.mkdir(parents=True)
        (lists / "options.jsonl").write_text(json.dumps({"id": "orders", "value": True}), encoding="utf-8")
        self.env["BENCH_MINE"] = str(lists)
        choose_table = choose.choose
        word = "the first tokens are 10 ms or less apart"

        def omit(*args):
            view, pairs, where = choose_table(*args)
            self.assertTrue(any(p["why"] == word and p["view"] == "newest" for p in pairs))
            beside = view["rows"][0]["cells"]["mlx"]["beside"]["newest"]
            beside.remove({"text": word, "measure": "ttft_ms"})
            return view, pairs, where

        with patch.object(choose, "choose", omit):
            message, calls = traced(self, code=4)
        assert_order(self, calls)
        self.assertIn(word, message)
        finding, = self.data("view.json")["differs"]
        self.assertIn("shows beside", finding["text"])
        self.assertIn(word, finding["text"])
        first, *others = self.data(self.make.MANIFEST)["checks"].values()
        self.assertTrue(first.startswith("ran, skipped the legacy leaderboard comparison: "), first)     # the records of this test are not the tree's own
        self.assertEqual(others, ["ran"] * 4)
        blocked(self, "differs", "1")


class Records(SampleFaults, unittest.TestCase):
    def setUp(self):
        from next import make
        self.make = make
        # Look for optional records under the sample directory supplied by the caller.
        candidates = []  # Set BENCH_SAMPLES to a folder containing make/in/records.
        if os.environ.get("BENCH_SAMPLES"):
            candidates.insert(0, Path(os.environ["BENCH_SAMPLES"]) / "make/in/records")
        self.records = next((p for p in candidates if p.is_dir()), None)
        if self.records is None:
            self.skipTest("Set BENCH_SAMPLES to a folder containing make/in/records to run this test.")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "built"
        self.args = ["--records", str(self.records), "--out", str(self.out), "--made-at", AT]
        # A clean build must pass first. No placement difference is waived.
        with redirect_stderr(StringIO()) as err:
            status = make.main(self.args)
        if err.getvalue().strip() == "read.read: No module named 'bench_common'":
            self.skipTest("The sample reader needs the benchmark scripts including bench_common.")
        self.assertEqual(status, 0, err.getvalue())
        self.before = (self.out / "index.html").read_bytes()

    def found(self):
        with redirect_stderr(StringIO()) as err:
            self.assertEqual(self.make.main(self.args), 4, err.getvalue())
        self.assertNotEqual((self.out / "index.html").read_bytes(), self.before)
        return err.getvalue()


def load_tests(loader, tests, pattern):
    # Do not repeat the inherited Make suite.
    return unittest.TestSuite(cls(name) for cls in (Checks, Assembly, Pair, Records)
                              for name in loader.getTestCaseNames(cls) if name not in vars(base.Make))


if __name__ == "__main__":
    unittest.main()
