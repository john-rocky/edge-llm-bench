"""Build two pages in turn and check what the next run and its reader get."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import csv
from datetime import datetime, timedelta, timezone
from functools import partial
from http.client import HTTPConnection, IncompleteRead
from http.server import SimpleHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import re
import shutil
from socketserver import TCPServer
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import morning

make = morning.make
ROOT = Path(__file__).resolve().parents[2]
FILES = ("view.json", "pairs.json", "inputs.json", "watch.json")
PRIVATE = '/home/reader/measurement 812.375'
REASON = dict(why='not\t"read"\nagain', what='first\rsecond', source=PRIVATE)
CHANGE = dict(facts={"model": "one"}, runtime="engine", measure="speed", way="faster")


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@contextmanager
def serve(folder):
    handler = partial(Quiet, directory=str(folder))
    try:
        server = TCPServer(("127.0.0.1", 0), handler)
    except PermissionError:
        # Where even loopback is disabled, pass the HTTP request and reply in memory.
        def connect(client):
            wire = client.sock = Mock()

            def request(data):
                reply = io.BytesIO()
                wire.makefile.return_value = io.BytesIO(data)
                wire.sendall.side_effect = reply.write
                handler(wire, ("127.0.0.1", 0), None)
                reply.seek(0)
                wire.makefile.return_value = reply

            wire.sendall.side_effect = request

        with patch.dict(os.environ, no_proxy="127.0.0.1"), patch.object(HTTPConnection, "connect", connect):
            yield "http://127.0.0.1/project/"
        return
    with server, patch.dict(os.environ, no_proxy="127.0.0.1"):
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/project/"
        finally:
            server.shutdown()
            thread.join()


def view(number, release, **values):
    cell = dict(show={"newest": dict.fromkeys(values, number)})
    row = dict(id="line", machine=PRIVATE, cells={"engine": cell})
    item = dict(release=release, day="Monday", values={k: {"v": v} for k, v in values.items()})
    return dict(contract=3, rows=[row], numbers={str(number): item}, left_out=[REASON])


def table(site, name):
    with (site.with_name("lists") / name).open(newline="", encoding="utf-8") as stream:
        return list(csv.reader(stream, delimiter="\t"))


def put(site, speed=100, at="2000-01-01T12:00:00Z", *, omissions=(REASON,), changes=(CHANGE,)):
    site.mkdir(exist_ok=True)
    page = dict(view(1, "old", speed=speed), made=dict(at=at), left_out=omissions)
    for name, data in zip(FILES, (page, [], [], dict(contract=3, changes=changes))):
        (site / name).write_text(json.dumps(data), encoding="utf-8")
    (site / "index.html").write_bytes(b"page")
    mark(site)


def mark(site):
    files = {name: (site / name).read_bytes() for name in FILES}
    (site / "files.json").write_text(json.dumps(morning.marks(files)), encoding="utf-8")


@contextmanager
def at(when):
    with patch.object(morning, "datetime", wraps=datetime, create=True) as clock:
        clock.now.return_value = when
        yield


def run_page(site, url="", skip=False):
    output = io.StringIO()
    with redirect_stdout(output), redirect_stderr(output):
        code = morning.main([str(site)] + (["--before", url] if url else []) + (["--skip-recent"] if skip else []))
    return code, output.getvalue()


class Morning(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.old = self.root / "project"
        self.site = self.root / "build" / "site"
        self.log = self.site.with_name("log.txt")
        self.before = []
        self.now = datetime(2026, 6, 6, 0, 10).astimezone()

    def build(self, argv):
        """Stand in for make.py and record exactly what it was given."""
        print(PRIVATE)
        print(PRIVATE, file=sys.stderr)
        self.argv = argv
        site = Path(argv[argv.index("--out") + 1])
        self.before.append(make.earlier_watch(site, make.inspect_output(site)))
        self.previous = (site / make.VIEW).read_bytes() if site.exists() else None
        put(site, 121, self.now.isoformat())
        return 0

    def run_page(self, url="", site=None, failed=False, skip=False):
        with at(self.now):
            code, public = run_page(site or self.site, url, skip)
        self.assertEqual(code != 0, failed, public)
        public, *parts = public.splitlines()
        for line in parts:
            self.assertRegex(line, r"^ *\d+ s [a-z ]+$")          # whatever the seconds: the computer can be busy
        names = [line.split(" s ", 1)[1] for line in parts]
        self.assertEqual(names[0], "reading the page that is out")
        self.assertNotRegex("\n".join([public, *names]), r"reader|measurement|812|Traceback|/|again|Monday|121|100")
        if failed:
            self.assertRegex(public, r"lists.*log.txt|log.txt.*lists")
        return public

    def test_build_and_gate(self):
        for code, reasons in ((1, []), (RuntimeError(PRIVATE), []), (0, [PRIVATE]), (0, RuntimeError(PRIVATE))):
            with self.subTest(code=code), patch.object(make, "main", side_effect=[code]), \
                    patch.object(make, "not_to_publish", side_effect=[reasons]) as gate:
                self.run_page(failed=True)
                self.assertEqual(gate.call_count, int(not code))
                if reasons or isinstance(code, Exception):
                    self.assertIn(PRIVATE, self.log.read_text(encoding="utf-8"))

    def test_first_changed_and_broken_pages(self):
        def change(name, edit):
            def play():
                data = json.loads((self.old / name).read_bytes())
                edit(data)
                (self.old / name).write_text(json.dumps(data), encoding="utf-8")
            return play

        def form(name):
            return change(name, lambda data: data.update(contract=4))

        def remove(*names):
            return lambda: [(self.old / name).unlink() for name in names]

        row = lambda view: view["rows"][0]
        first, asked, other, stays = "as the first page", "as asked", "has another form", "It stays"
        cases = (
            ("nothing asked for", None, asked), ("no page yet", lambda: shutil.rmtree(self.old), first),
            ("a page without our data", remove(*FILES, "files.json"), stays), ("no index", remove(*FILES, "files.json", "index.html"), stays),
            ("no marks", remove("files.json"), stays), ("no view", remove("view.json"), stays), ("no watch list", remove("watch.json"), stays),
            ("half a file", lambda: (self.old / "view.json").write_bytes(b'{"rows":'), stays),
            ("two builds", change("pairs.json", lambda pairs: pairs.append({})), stays),
            ("server error", HTTPError("url", 500, PRIVATE, {}, None), stays), ("offline", OSError(PRIVATE), stays),
            ("short", IncompleteRead(b"part"), stays),
            # A new form of the page is no reason to stop: these are whole and of one build.
            ("no rows", change("view.json", lambda view: view.pop("rows")), other),
            ("no cells", change("view.json", lambda view: row(view).pop("cells")), other),
            ("a word for a value", change("view.json", lambda view: view["numbers"]["1"]["values"]["speed"].update(v="fast")), other),
            ("omissions without a reason", change("view.json", lambda view: view["left_out"][0].pop("why")), other),
            ("omissions by another name", change("view.json", lambda view: view.update(omitted=view.pop("left_out"))), other),
            ("a number past any float", change("view.json", lambda view: view["numbers"]["1"]["values"]["speed"].update(v=10 ** 400)), other),
            ("the next form of the page", form("view.json"), other), ("the next form of the watch list", form("watch.json"), other),
            ("no changes", change("watch.json", lambda watch: watch.pop("changes")), other),
            ("changes of another kind", change("watch.json", lambda watch: watch.update(changes={})), other),
            ("a change without its measure", change("watch.json", lambda watch: watch["changes"][0].pop("measure")), other),
        )
        with patch.object(make, "main", self.build), patch.object(make, "not_to_publish", return_value=[]), serve(self.root) as url:
            for i, (name, play, says) in enumerate(cases):
                with self.subTest(name):
                    put(self.old)
                    broken = isinstance(play, Exception)
                    if play and not broken:
                        play()
                        if says == other:
                            mark(self.old)
                    runs = len(self.before)
                    with patch("urllib.request.urlopen", wraps=urlopen, side_effect=play if broken else None):
                        public = self.run_page(url if play else "", self.site.with_name(str(i)), failed=says == stays)
                    self.assertIn(says, public)
                    self.assertEqual(self.before[runs:], [] if says == stays else [None])

    def hold(self, url, name, waits, *more):
        """One build that may hold sets back, with an answer in the place of door.py's questions: (public words, names of the records it was made from)"""
        raw = self.root / f"raw {name}"
        for folder in "AB":
            (raw / folder).mkdir(parents=True)
            (raw / folder / "plan.json").write_text("{}", encoding="utf-8")
        seen, output = [], io.StringIO()

        def build(argv):
            seen.extend(sorted(p.name for p in Path(argv[argv.index("--records") + 1]).iterdir()))
            return self.build(argv)

        class Door:
            said = []

            def __init__(door, records, page, was, held, today, first):
                self.given = dict(page=page, was=was, today=today, first=first)

            def run(door):
                return dict(waits=waits, went=[])

        site = self.root / name / "site"
        argv = [str(site), "--records", str(raw), *(["--hold", str(self.root / name / "waiting"), "--page", url] if url else []), *more]
        with at(self.now), patch.object(make, "main", build), patch.object(make, "not_to_publish", return_value=[]), \
                patch.object(morning.door, "Door", Door), redirect_stdout(output), redirect_stderr(output):
            code = morning.main(argv)
        return code, output.getvalue(), seen, site

    def test_sets_that_wait(self):
        entry = dict(set="A", sitting="", kind="far", why=PRIVATE, since="2026-06-05", needs="person")
        put(self.old, at=(self.now - timedelta(days=1)).isoformat())
        listed = dict(waits=[entry], went=[])
        with serve(self.root) as url, patch.dict(os.environ, READ_FIRST="on"):
            code, public, seen, site = self.hold(url, "one", [entry], "--before", url)
            self.assertEqual((code, seen), (0, ["B"]))
            self.assertTrue((site.parent / "waiting/A/plan.json").is_file())
            self.assertIn("1 set waits for a person", public)
            self.assertNotIn("812", public)
            self.assertEqual(json.loads((site / "waits.json").read_bytes()), dict(made=json.loads((site / "view.json").read_bytes())["made"]["at"], **listed))
            self.assertEqual(set(json.loads((site / "files.json").read_bytes())), set(FILES))      # the next build reads a page with or without it
            self.assertFalse((site / "before/waits.json").exists())
            self.assertEqual(self.given, dict(page=(json.loads((self.old / "view.json").read_bytes()), []), was=dict(waits=[], went=[]), today=self.now.date(), first=True))
            # The next build takes the list from the page that is out, also when it is not compared with one.
            shutil.copy(site / "waits.json", self.old)
            for name, more in (("two", ["--before", url]), ("first", [])):
                self.assertEqual(self.hold(url, name, [], *more)[2], ["A", "B"])
                self.assertEqual(self.given["was"]["waits"], [entry])
                self.assertTrue(self.given["page"])
            (self.old / "waits.json").write_bytes(b'{"waits": [')
            self.assertEqual(self.hold(url, "damaged", [], "--before", url)[0], 0)
            self.assertEqual(self.given["was"], dict(waits=[], went=[]))
            self.assertIn("asked anew", (self.root / "damaged/log.txt").read_text(encoding="utf-8"))

    def test_sets_that_wait_and_a_broken_page(self):
        put(self.old, at=(self.now - timedelta(days=1)).isoformat())
        (self.old / "view.json").write_bytes(b'{"rows":')
        with serve(self.root) as url:
            code, public, seen, site = self.hold(url, "one", [], "--before", url)
            self.assertEqual((code, seen, (self.root / "one/waiting").exists()), (1, [], False))
            self.assertIn("It stays", public)
            self.assertEqual(self.hold(url, "first", [])[0], 0)      # the way out: no comparison, and no page to ask about
            self.assertIsNone(self.given["page"])
            shutil.rmtree(self.old)
            self.assertEqual(self.hold(url, "new", [], "--before", url)[0], 0)
            self.assertIsNone(self.given["page"])
            self.assertEqual(json.loads((self.root / "new/site/waits.json").read_bytes())["waits"], [])

    def test_without_the_flag_no_folder_moves(self):
        code, _, seen, site = self.hold("", "by hand", [dict(set="A")])
        self.assertEqual((code, seen, (site / "waits.json").exists()), (0, ["A", "B"], False))
        self.assertTrue((self.root / "raw by hand/A").is_dir())

    def test_history(self):
        put(self.old)
        with patch.object(make, "main", self.build), patch.object(make, "not_to_publish", return_value=[]), serve(self.root) as url:
            with patch.dict(os.environ, GITHUB_REPOSITORY="someone/fork"):
                public = self.run_page(url.rstrip("/"))
        self.assertEqual(self.argv[-2:], ["--made-source", "someone/fork"])
        self.assertEqual(self.before[0]["changes"], [CHANGE])
        self.assertNotIn("Built", public)
        self.assertIn("0 new omissions", public)
        self.assertEqual(table(self.site, "moved.tsv")[1][4:6], ["100", "121"])

    def check_carried(self, page):
        carried = self.site / "before"
        self.assertEqual(self.previous, (page / make.VIEW).read_bytes())
        self.assertEqual(set(p.name for p in carried.iterdir()), {*FILES, "files.json"})
        for name in (*FILES, "files.json"):
            self.assertEqual((carried / name).read_bytes(), (page / name).read_bytes(), name)

    def test_second_build_of_a_day(self):
        # Five minutes ago, written with an offset where it was still yesterday.
        earlier = (self.now - timedelta(minutes=5)).astimezone(timezone(-timedelta(hours=12)))
        put(self.old, 121, earlier.isoformat())
        carried = self.old / "before"
        put(carried, omissions=[], changes=[])
        (carried / "index.html").unlink()
        with patch.object(make, "main", self.build), patch.object(make, "not_to_publish", return_value=[]), serve(self.root) as url:
            public = self.run_page(url)
        self.assertEqual(self.before[0]["changes"], [])
        self.assertIn("1 new omissions, 1 cells changed", public)
        self.assertEqual(table(self.site, "left-out.tsv")[1][1], "1")
        self.assertEqual(table(self.site, "moved.tsv")[1][4:6], ["100", "121"])
        self.check_carried(carried)

    def test_next_day_takes_the_page_that_is_out(self):
        with patch.object(make, "main", self.build), patch.object(make, "not_to_publish", return_value=[]), serve(self.root) as url:
            for gap in (1, 4):
                with self.subTest(days=gap):
                    self.site = self.root / str(gap) / "site"
                    previous = self.now.replace(hour=23) - timedelta(days=gap)
                    put(self.old, at=previous.isoformat())
                    put(self.old / "before", 121, changes=[])
                    public = self.run_page(url)
                    self.assertIn("1 cells changed", public)
                    self.assertEqual(self.before[-1]["changes"], [CHANGE])
                    self.check_carried(self.old)
            self.site = self.root / "failed" / "site"
            with patch.object(make, "not_to_publish", return_value=[PRIVATE]):
                self.run_page(url, failed=True)
            self.assertFalse((self.site / "before").exists())

    def test_nothing_to_do_after_a_recent_page(self):
        recent = (self.now - timedelta(hours=11, minutes=59, seconds=59)).astimezone(timezone.utc)
        put(self.old, at=recent.isoformat().replace("+00:00", "Z"))
        with patch.object(make, "main", self.build), patch.object(make, "not_to_publish", return_value=[]), serve(self.root) as url:
            self.assertIn("12 hours", self.run_page(url, skip=True))
            self.assertFalse(self.site.exists())
            self.assertFalse(self.site.with_name("lists").exists())
            self.assertEqual(self.before, [])
            (self.old / "inputs.json").unlink()
            self.run_page(url, skip=True, failed=True)
            for i, stamp in enumerate(((self.now - timedelta(hours=12)).isoformat(),
                                       (self.now + timedelta(seconds=1)).isoformat(), "bad", None)):
                with self.subTest(stamp=stamp):
                    put(self.old, at=stamp)
                    site = self.site.with_name(str(i))
                    self.run_page(url, site, skip=True)
                    self.assertTrue((site / "index.html").exists())

    def test_carried_files_broken(self):
        put(self.old, 121, self.now.isoformat())
        carried = self.old / "before"
        with patch.object(make, "main", self.build), patch.object(make, "not_to_publish", return_value=[]), serve(self.root) as url:
            for case, reason in (("missing", "no carried page"), ("partial", "watch.json"), ("mixed", "one build"),
                                 ("watch", "another form"), ("withheld", "another form"), ("today", "earlier day")):
                with self.subTest(case):
                    if case != "missing":
                        put(carried)
                    if case == "partial":
                        (carried / "watch.json").unlink()
                    if case == "mixed":
                        (carried / "pairs.json").write_bytes(b"[] ")
                    if case == "watch":
                        (carried / "watch.json").write_bytes(b'{"contract":4,"changes":[]}')
                        mark(carried)
                    if case == "withheld":
                        path = carried / "view.json"
                        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), withheld=[{}])), encoding="utf-8")
                        mark(carried)
                    if case == "today":
                        put(carried, at=self.now.isoformat())
                    site = self.site.with_name(case)
                    public = self.run_page(url, site)
                    self.assertIn("without a comparison", public)
                    self.assertIn(reason, self.log.read_text(encoding="utf-8"))
                    self.assertIsNone(self.before[-1])
                    self.assertTrue((site / "index.html").exists())
                    self.assertFalse((site / "before").exists())

    def test_tables(self):
        before = view(1, "old", up=100, down=100, near=100, gone=100, same=100, edge=0.57, tiny=1e-310)
        now = view(2, 'new\t"two"\nlines', up=121, down=79, near=119, same=100, edge=0.684, tiny=100)
        now["left_out"].append(REASON)
        morning.lists(before, now, self.root / "lists")
        self.assertEqual(table(self.root / "site", "left-out.tsv")[1:], [
            ["2", "1", REASON["why"], "", ""], ["", "1", *REASON.values()]])
        moved = {row[3]: row for row in table(self.root / "site", "moved.tsv")[1:]}
        self.assertEqual(set(moved), {"up", "down", "gone", "tiny"})
        self.assertEqual(moved["up"][4:8], ["100", "121", "old", 'new\t"two"\nlines'])
        self.assertEqual(float(moved["down"][0]), -21)
        self.assertEqual(moved["gone"][4:6], ["100", ""])

    def test_workflow(self):
        text = (ROOT / ".github/workflows/page.yml").read_text(encoding="utf-8")
        build, publish = text.split("\n  publish:")
        self.assertEqual(build.split("  build:\n")[1].split("\n")[0], "    if: vars.PUBLISH_PAGE == 'on'")
        self.assertIn("  push:\n    branches: [main]\n    paths:\n      - 'results/raw/**'\n      - 'next/lists/**'\n      - 'results/school-maths/**'", build)
        self.assertEqual(re.findall(r'cron: "([^"]+)"', build), ["43 18 * * *", "43 0 * * *"])
        self.assertIn("TZ: Asia/Tokyo", build)
        self.assertIn("ref: ${{ inputs.commit || (github.event_name == 'workflow_dispatch' && github.ref) || 'refs/heads/main' }}", build)
        self.assertIn("BEFORE: ${{ !inputs.first && steps.pages.outputs.url || '' }}", build)
        self.assertIn("github.event_name == 'schedule' && '--skip-recent'", build)
        self.assertNotIn("github.sha", build)
        # The sets that wait are read from the page that is out also when it is not compared with, and a person's line about one builds the page.
        for part in ("PAGE: ${{ steps.pages.outputs.url }}", 'if [[ -f next/tools/door.py ]]; then hold=(--page "$PAGE" --hold page/waiting); else hold=(); fi', '"${hold[@]}"', "READ_FIRST: ${{ vars.READ_FIRST }}", "- 'next/tools/held.jsonl'"):
            self.assertIn(part, build)
        for part in ("schedule:", "workflow_dispatch:",
                     "concurrency:\n  group: page\n  cancel-in-progress: false",
                     "contents: read", "pages: read", "GitHub Actions", "GITHUB_REPOSITORY", "html_url",
                     "morning.py", "--before", "always()", "name: lists", "log.txt", "page/lists", "upload-pages-artifact"):
            self.assertIn(part, build)
        self.assertNotIn(": write", build)
        self.assertIn("steps.pages.outputs.url", build)
        self.assertIn("Settings > Pages > Source", build)
        self.assertIn("path: page/site", build)
        self.assertIn('if [[ -d page/site ]]; then echo "built=true" >> "$GITHUB_OUTPUT"', build)
        self.assertIn("built: ${{ steps.page.outputs.built }}", build)
        self.assertIn("if: steps.page.outputs.built == 'true'", build.split("page/lists")[-1])
        self.assertIn("if: needs.build.outputs.built == 'true'", publish)
        self.assertNotIn("continue-on-error", build)
        self.assertLess(build.index("morning.py"), build.index("upload-pages-artifact"))
        self.assertIn("needs: build", publish)
        self.assertNotIn("always()", publish)
        self.assertIn("pages: write", publish)
        self.assertIn("id-token: write", publish)
        self.assertIn("actions/deploy-pages@", publish)
        for action in re.findall(r"uses: (\S+)", text):
            self.assertRegex(action, r"^actions/[\w-]+@[0-9a-f]{40}$")


class Published(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cls.old, cls.site = cls.root / "project", cls.root / "build/site"
        # Keep the same three sets in a checkout with years of records.
        raw = cls.root / "raw"
        for name in ("2026-12-31-dashboard-v1-m4max-held-orders-7-mac", "2026-12-31-dashboard-v1-m4max-s-w8-mac",
                     "forms-qwen3.5-2b-w8-1ce95fcccffc-mac"):
            shutil.copytree(make.RAW / name, raw / name)
        cls.first = cls.real(cls.old)

    @classmethod
    def real(cls, site, url=""):
        # Run the real drawing check here so that only Node needs a second process.
        from next.page import check_drawn
        page = make.page

        def check(command, *args, drawn=False):
            if not drawn:
                return page(command, *args)
            with patch.object(sys, "argv", command), redirect_stdout(io.StringIO()) as said:
                if check_drawn.main():
                    raise RuntimeError("The drawing check failed")
            return make.differences(json.loads(said.getvalue().splitlines()[-1])["findings"])

        with patch.object(make, "page", check), patch.object(make, "RAW", cls.root / "raw"):
            return run_page(site, url)

    def test_real_first(self):
        code, public = self.first
        self.assertEqual(code, 0)
        self.assertIn("as asked", public)
        self.assertEqual([line.split(" s ")[1] for line in public.splitlines()[1:]], [
            "reading the page that is out", "reading the records", "choosing the numbers", "checking the table", "placing the numbers",
            "building the page", "checking the drawn page", "checking the written files", "listing what changed"])
        with serve(self.root) as url:
            with urlopen(url) as answer:
                html = answer.read().decode()
            self.assertIsNone(re.search(r"""(?i)(?:(?:href|src)\s*=|url\(|fetch\()\s*['"]?/""", html))
            for name in FILES:
                with urlopen(url + name) as answer:
                    self.assertTrue(answer.read() == (self.old / name).read_bytes(), name)
        view, watch = (json.loads((self.old / name).read_bytes()) for name in (make.VIEW, make.WATCH))
        self.assertTrue(view["numbers"])
        self.assertEqual((view["contract"], watch["contract"]), (morning.FORM, morning.FORM), "Say the new form in morning.py")
        self.assertEqual(watch["new"], list(range(len(watch["changes"]))))

    def test_real_second(self):
        from next import watch
        with at(datetime.now().astimezone() + timedelta(days=1)), serve(self.root) as url, \
                patch.object(watch, "watch", wraps=watch.watch) as compare:
            code, public = self.real(self.site, url)
        self.assertEqual(code, 0)
        self.assertNotIn("Built", public)
        self.assertTrue(compare.call_args.kwargs["before"] == json.loads((self.old / make.WATCH).read_bytes()))
        self.assertEqual(json.loads((self.site / make.WATCH).read_bytes())["new"], [])
        self.assertEqual(len(table(self.site, "moved.tsv")), 1)
        self.assertTrue(all(row[1] == "0" for row in table(self.site, "left-out.tsv")[1:]))


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "scripts"))
    import in_parts
    sys.exit(in_parts.main())
