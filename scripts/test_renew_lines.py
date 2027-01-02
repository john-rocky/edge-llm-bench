"""A new night can take away a lead without changing either displayed number."""
import contextlib
import csv
import datetime
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import renew_lines as lines


def night(root, day, speed, runtime="litert-lm", device="FIXTURE-MAC", model=None):
    date = f"2026-12-{day:02d}"
    folder = root / "results" / "raw" / (date + "-night") / "app-path"
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(4):
        record = dict(runtime=runtime, device=dict(systemName="macOS", modelIdentifier=device, systemVersion="16"),
                      timestamp=f"{date}T01:0{i}:00Z", engineVersion="v1", task="long-context-1024-gen256",
                      model=model or dict(id="litert-community/Qwen3-1.7B", file="Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"),
                      conditions=dict(contextTokens=2048), outputSample="On-device AI runs on a phone and works offline.",
                      metrics=dict(coldRun=i == 0, promptTokenCount=1355, generatedTokenCount=256, decodeTokensPerSecond=speed,
                                   promptTokensPerSecond=100, harnessStamp="cli+litert-cap-engine"))
        (folder / f"{runtime}-{i}.json").write_text(json.dumps(record))


class Renew(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ("scripts", "methodology", "devices", "next"):
            shutil.copytree(lines.ROOT / folder, self.root / folder, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("android", "models", "matrices", "ops", "prompts", "environment.lock.json", "schema", "bench"):
            (self.root / name).symlink_to(lines.ROOT / name)
        for day in range(2, 6):
            night(self.root, day, day + 98)
        night(self.root, 6, 160, "mlx-swift")

    def command(self, *args, code=0):
        result = subprocess.run([sys.executable, "scripts/renew_lines.py", *args], cwd=self.root, text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stdout + result.stderr

    def tables(self):
        return [(self.root / name).read_bytes() for name in lines.TABLES]

    def test_windows_packages_are_recognized_on_both_sides_of_renewal(self):
        import render_leaderboard as board
        work = self.root / "work"
        with mock.patch.object(lines, "run"):
            lines.prepare(work, None)
        pins = "windows/engine-pins.json"
        packages = board._windows_packages(lines.ROOT / pins)
        self.assertTrue(packages)
        self.assertEqual(board._windows_packages(work / pins), packages)

    def test_counts_of_right_answers_and_replies_found_wrong_are_there_on_both_sides_of_renewal(self):
        work = self.root / "work"
        with mock.patch.object(lines, "run"):
            lines.prepare(work, None)
        counts = sorted(p.relative_to(lines.ROOT) for p in (lines.ROOT / "results/school-maths").glob("*/*.jsonl"))
        self.assertTrue(counts)
        self.assertEqual(sorted(p.relative_to(work) for p in (work / "results/school-maths").glob("*/*.jsonl")), counts)
        name = "results/failures-found-by-reading.tsv"
        self.assertEqual((work / name).read_bytes(), (lines.ROOT / name).read_bytes())

    def test_night(self):
        self.command()
        before = self.tables()
        self.assertEqual(self.command("--check").strip(), lines.UNCHANGED)
        night(self.root, 1, 40)
        report = self.command("--check", code=1)
        self.assertEqual(before, self.tables())
        self.assertIn("2026-12-01-night", report)
        self.assertIn("40", report)
        self.assertIn("Lost lead for MLX", report)
        self.assertIn("LiteRT-LM", report)
        self.assertIn("decode_tps", report)
        self.assertIn("wider", report)
        self.assertEqual(self.command(), report)
        self.assertNotEqual(before, self.tables())
        self.assertEqual(self.command("--check").strip(), lines.UNCHANGED)

    def test_a_new_device_gets_its_lines(self):
        """Nobody writes the system of a new computer down first. A day more on a known system changes no table."""
        report = self.command("--check", code=1)
        self.assertIn("device-systems.tsv  1 new", report)
        self.command()
        systems = self.root / "methodology/device-systems.tsv"
        self.assertIn("mac\tFIXTURE-MAC\t2026-12-02\t2026-12-06\t16\t", systems.read_text())
        self.assertIn("FIXTURE-MAC", (self.root / "devices/conditions-differ.tsv").read_text())
        was = systems.read_bytes()
        night(self.root, 7, 101)
        self.command()
        self.assertEqual(systems.read_bytes(), was)

    def test_own(self):
        mine = self.root / "mine"
        results = mine / "results"
        for day in range(2, 6):
            night(mine, day, 100 + day)
            night(mine, day, 10 * day, device="Mac16,9", runtime="mlx-swift")
        night(mine, 6, 160, "mlx-swift")
        before = self.tables()

        def summary():
            subprocess.run([sys.executable, "scripts/build_summary.py", "--raw-dir", results / "raw",
                            "--out-dir", results / "summary"], check=True, cwd=self.root, capture_output=True)

        summary()
        self.command("--results", results, "--check", code=1)
        self.assertFalse((results / "widths.tsv").exists())
        self.command("--results", results)
        for name in lines.LINES:
            self.assertNotIn("Mac16,9", (results / Path(name).name).read_text())
        self.assertIn("FIXTURE-MAC", (results / "conditions-differ.tsv").read_text())
        # The page reads raw records. It must choose the same table as pair_orders --summary.
        sys.path.insert(0, str(lines.ROOT / "scripts/history_page"))
        self.addCleanup(sys.path.pop, 0)
        import records
        import render_leaderboard as board
        self.addCleanup(board.use_results, str(lines.ROOT / "results"))
        records.read(str(results))
        self.assertEqual(board.sets_apart("FIXTURE-MAC", "GPU", "long-context-1024-gen256", False, "decode_tps"), (2.9, 6))
        self.assertEqual(board.changed.table_for("Mac16,9", board.CONDITIONS_TSV), board.CONDITIONS_TSV)
        board.use_results(str(lines.ROOT / "results"))
        self.assertIsNone(board.sets_apart("FIXTURE-MAC", "GPU", "long-context-1024-gen256", False, "decode_tps"))
        self.assertEqual(self.command("--results", results, "--check").strip(), lines.UNCHANGED)
        night(mine, 1, 40)
        summary()
        self.assertIn("Lost lead for MLX", self.command("--results", results))
        self.assertEqual(before, self.tables())

    def test_a_new_file_gets_its_address_only_from_an_open_repository(self):
        """Nobody writes the address of a new file down by hand. A repository that is private, asks for a login or has another content stays unnamed."""
        repos = {"org/open": {"private": False, "gated": False}, "org/click": {"private": False, "gated": "auto"},
                 "org/asks": {"private": False, "gated": "manual"}, "org/hidden": {"private": True, "gated": False},
                 "org/other": {"private": False, "gated": False}, "org/no-day": {"private": False, "gated": False}, "zoo/slow": {"private": False, "gated": False}}
        sums = {repo: f"{n:064x}" for n, repo in enumerate([*repos, "org/gone", "org/my own", "own-export/mine"], 1)}
        asked, wait = [], threading.Event()

        class Hub(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, self.headers.get("Authorization")))
                repo, _, rest = self.path.removeprefix("/api/models/").partition("/tree/")
                sha = "f" * 64 if repo == "org/other" else sums.get(repo)
                last = {} if repo == "org/no-day" else dict(lastCommit=dict(id="a" * 40, date="2026-12-01T00:00:00Z"))
                body = [dict(path="model.litertlm", lfs=dict(oid=sha), **last)] if rest else repos.get(repo)
                if repo == "zoo/slow":
                    wait.wait(60)
                self.send_response(200 if repo in repos and "/commits/" not in self.path else 404)
                with contextlib.suppress(BrokenPipeError):      # who asked has gone
                    self.end_headers()
                    self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        hub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hub)
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        self.addCleanup(hub.server_close)
        self.addCleanup(hub.shutdown)
        self.addCleanup(wait.set)
        script = self.root / "scripts/public_files.py"
        script.write_text(script.read_text().replace('"https://huggingface.co/api/models/"', f'"http://127.0.0.1:{hub.server_port}/api/models/"'))
        renewal = self.root / "scripts/renew_lines.py"      # the last repository answers too late: what stood before it counts
        renewal.write_text(renewal.read_text().replace("ASK_S = 300", "ASK_S = 8"))
        for n, (repo, sha) in enumerate(sums.items()):
            night(self.root, 10 + n, 100, model=dict(id=repo, file="model.litertlm", sha256=sha))
        (self.root / "models").unlink()
        shutil.copytree(lines.ROOT / "models", self.root / "models")
        table = self.root / lines.ADDRESSES
        table.write_text(table.read_text().removesuffix("\n"))      # somebody's editor left the last line without its end
        was = table.read_text().splitlines()
        self.command("--check", code=1)
        self.assertEqual((asked, table.read_text().splitlines()), ([], was))
        report = self.command()
        now = table.read_text().splitlines()
        self.assertEqual([x for x in now if x in was], was)
        new = [x.split("\t") for x in now if x not in was]
        self.assertEqual(new, [[sums["org/open"], "model.litertlm", "org/open", "a" * 40, "2026-12-01", "1", "-", "sha256", *["-"] * 7]])
        self.assertIn("public-files.tsv  1 new", report)
        self.assertIn("Some addresses of new model files wait for the next renewal.", report)
        wait.set()          # the next morning it answers in time
        self.assertIn("8 files of new numbers without an open address", self.command())
        now = table.read_text().splitlines()
        self.assertEqual([x for x in now if x in was], was)
        self.assertEqual([x.split("\t")[2] for x in now if x not in was], ["org/open", "zoo/slow"])
        self.assertFalse([name for name in sums if name not in ("org/open", "zoo/slow") and name in report + table.read_text()])
        self.assertEqual({login for _, login in asked}, {None})
        self.assertFalse([path for path, _ in asked if "own-export" in path or "my own" in path or "my%20own" in path or "/commits/" in path])
        sys.path.insert(0, str(self.root / "scripts"))
        self.addCleanup(sys.path.pop, 0)
        import public_files
        public_files.write(self.root / "sorted.tsv", [x for some in public_files.load(str(table))[1].values() for x in some])
        self.assertEqual((self.root / "sorted.tsv").read_text().splitlines(), now)      # each line stands where the hand's --refresh puts it

        hub.shutdown()      # without the Hub, the other tables are renewed all the same
        script.write_text(script.read_text().replace("for wait in (2, 5, 20, 60, 60, 0)", "for wait in (0, 0)").replace(f":{hub.server_port}/", ":9/"))
        night(self.root, 20, 40)
        report = self.command()
        self.assertIn("Some addresses of new model files wait for the next renewal.", report)
        self.assertIn("wider", report)
        self.assertNotIn("org/", report)
        self.assertEqual(table.read_text().splitlines(), now)

    def test_swings_follow_the_new_count(self):
        path = self.root / "next/lists/swings.jsonl"
        hand = '{"id":"mine","machine":"*","percent":9}\n'
        path.write_text(hand)
        moves = dict(places=[], thin=[dict(machine="Mac", processor="GPU", metric="decode", limit=17)])
        counter = self.root / "scripts/count_moves.py"
        counter.write_text(counter.read_text().replace("sys.exit(main())", f"changed.MOVES.write_text({json.dumps(moves)!r})"))
        before = self.tables()
        self.assertIn("swings.jsonl", self.command("--check", code=1))
        self.assertEqual(self.tables(), before)
        self.command("--morning")
        self.assertTrue(path.read_text().startswith(hand))
        self.assertEqual({r["id"]: r["percent"] for r in map(json.loads, path.read_text().splitlines())},
                         {"mine": 9, "* gpu decode_tps": 17, "kind:Mac gpu decode_tps": 17})

    def test_the_counts_of_right_answers_stand_where_the_orders_are_read(self):
        # A count that is not taken there also takes its order away, and a lead is named that nothing moved.
        for name in ("results/school-maths", "evaldata"):
            (self.root / name).symlink_to(lines.ROOT / name)
        code = "from pathlib import Path; import right_answers; " \
               "print(sorted(c['record']['path'] for found in right_answers.counted(Path.cwd(), refresh=True).values() for c in found))"

        def counts(root):
            return subprocess.run([sys.executable, "-c", code], cwd=root, env=dict(os.environ, PYTHONPATH=str(Path(root) / "scripts")),
                                  text=True, capture_output=True, check=True).stdout
        with tempfile.TemporaryDirectory() as work:
            subprocess.run([sys.executable, "-c", "import sys, renew_lines; renew_lines.prepare(renew_lines.Path(sys.argv[1]), None)", work],
                           cwd=self.root / "scripts", check=True)
            there = counts(work)
            lists = {path.name for path in Path(work, "next/lists").iterdir()}
        self.assertNotEqual(there, "[]\n")
        self.assertEqual(there, counts(self.root))
        # A file that has left the model list is still named by a count, so every list but the swings has to be there.
        self.assertEqual(lists, {path.name for path in (self.root / "next/lists").iterdir()} - {"swings.jsonl"})

    def test_swings_failure_leaves_all_tables_alone(self):
        before = self.tables()
        (self.root / "next/tools/first_swings.py").write_text('raise SystemExit("bad list")')
        self.assertIn("first_swings.py", self.command("--morning", code=2))
        self.assertEqual(self.tables(), before)

    def test_failure(self):
        before = self.tables()
        (self.root / "scripts/count_moves.py").write_text('raise SystemExit("broken count")')
        self.assertIn("broken count", self.command(code=2))
        self.assertEqual(before, self.tables())


class Sending(unittest.TestCase):
    def setUp(self):
        import dashboard_post as post
        from dashboard_post_selftest import checkout_tools, commit_paths, sh
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.post, self.sw = post, dict(push_bench=True, page_repo=None)
        _, _, _, _, repo, self.advance, *_ = checkout_tools(tmp.name)
        self.top, self.remote, self.other, _ = repo("bench")
        self.git = lambda *args: sh(self.top, "git", *args)
        self.table = Path(self.top, lines.LINES[0])
        for path in lines.TABLES:
            file = Path(self.top, path)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("old")
        Path(self.top, "scripts/renew_lines.py").write_text(
            f"from pathlib import Path\nPath('{lines.LINES[0]}').write_text('fresh')\nprint('renewed')")
        commit_paths(self.top, "tables", *lines.TABLES, "scripts")
        sh(self.other, "git", "pull", "-q", "--ff-only")
        self.base = self.git("rev-parse", "HEAD")

    def renew(self):
        with tempfile.TemporaryDirectory() as work:
            return self.post.post_lines(self.top, self.sw, work)

    def commit_night(self):
        record = Path(self.top, "results/raw/night/run.jsonl")
        record.parent.mkdir(parents=True)
        record.write_text("{}\n")
        self.git("add", "results/raw")
        self.git("commit", "-qm", "results night; text check OK; cpu-capped counted 0; FAILURES: none; "
                 "results/summary rebuilt from the git index (1 -> 2 lines)")
        return self.git("rev-parse", "HEAD")

    def push_night(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = {}
            self.post.push_bench(self.top, "main", self.git("rev-parse", "HEAD"), None, self.sw, row, [], tmp)
            self.assertTrue(row["push_bench"].startswith("pushed"), row)

    def send_night(self, expected="old", left=True):
        self.commit_night()
        if left:
            self.assertTrue(self.post.push_left(self.top, self.sw, {}))
        else:
            self.push_night()
        self.post.settle(self.top, True)
        self.assertEqual(self.git("show", "origin/main:results/raw/night/run.jsonl"), "{}")
        self.assertNotIn(self.post.LINES_SUBJECT, self.git("log", "--format=%s", self.base + "..origin/main"))
        self.assertEqual(self.table.read_text(), expected)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/main"))

    def test_interrupted(self):
        self.table.write_text("LiteRT-LM beats llama.cpp")
        self.git("commit", "-qam", self.post.LINES_SUBJECT)
        self.send_night(left=False)

    def test_interrupted_at_tip(self):
        self.table.write_text("stale")
        self.git("commit", "-qam", self.post.LINES_SUBJECT)
        self.post.push_left(self.top, self.sw, {})
        self.post.settle(self.top, True)
        self.assertEqual(self.git("rev-parse", "origin/main"), self.base)
        self.assertEqual(self.table.read_text(), "old")

    def test_changed_on_main(self):
        self.table.write_text("stale")
        self.git("commit", "-qam", self.post.LINES_SUBJECT)
        self.advance(self.other, "new table", {lines.LINES[0]: "main"})
        self.send_night("main")

    def test_refused(self):
        hook = Path(self.remote, "hooks/pre-receive")
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        with self.assertRaises(RuntimeError):
            self.renew()
        hook.unlink()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.send_night()

    def test_offline(self):
        with mock.patch.object(self.post, "fetch_main", return_value=(1, "offline")), self.assertRaisesRegex(RuntimeError, "offline"):
            self.renew()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.send_night()
        self.assertEqual(self.renew(), "renewed")
        self.assertEqual(self.git("show", "origin/main:" + lines.LINES[0]), "fresh")

    def test_a_refused_address_holds_no_other_table_back(self):
        table = lines.ADDRESSES
        Path(self.top, "scripts/renew_lines.py").write_text(
            f"from pathlib import Path\nfor name in ('{lines.LINES[0]}', '{table}'):\n    Path(name).write_text('fresh')\nprint('renewed')")
        self.git("commit", "-qam", "both tables")
        self.git("push", "-q", "origin", "main")
        hook = Path(self.remote, "hooks/pre-receive")
        hook.write_text(f"#!/bin/sh\nread old new ref\n! git diff --name-only $old $new | grep -qx '{table}'\n")
        hook.chmod(0o755)
        text = self.renew()
        self.assertTrue(text.startswith("renewed. The addresses of new model files were not sent. push"), text)
        on_main = lambda name: self.git("show", "origin/main:" + name)    # noqa: E731
        self.assertEqual((on_main(lines.LINES[0]), on_main(table)), ("fresh", "old"))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/main"))
        self.assertEqual((self.git("status", "--porcelain"), Path(self.top, table).read_text()), ("", "old"))
        hook.unlink()
        own = Path(self.top, ".git/hooks/pre-push")     # this computer's own hook is asked before there is a commit
        own.write_text(f"#!/bin/sh\nread name new ref old\n! git diff --name-only $old $new | grep -x '{table}'\n")
        own.chmod(0o755)
        sh = self.git("rev-parse", "HEAD")
        self.assertIn("not sent. the pre-push check stops it", self.renew())     # an address alone, and no renewal failed
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (sh, ""))
        own.unlink()
        with mock.patch.object(self.post, "push_bench", side_effect=OSError("disk full")):
            self.assertIn("not sent. disk full", self.renew())
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (sh, ""))
        self.table.write_text("old")
        self.git("commit", "-qam", "the table as before")
        self.git("push", "-q", "origin", "main")
        subprocess.run(["git", "pull", "-q", "--ff-only"], cwd=self.other, check=True)
        self.advance(self.other, "meanwhile", {"beside": "main"})
        self.assertEqual(self.renew(), "renewed")
        self.assertEqual((on_main(lines.LINES[0]), on_main(table), on_main("beside")), ("fresh", "fresh", "main"))
        subjects = self.git("log", "--format=%s", f"{sh}..origin/main").splitlines()
        self.assertEqual(subjects.count(self.post.LINES_SUBJECT), 2)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def counted(self, *without):
        """The tables of main as another computer leaves them after a count: one of them has a new line."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for path in {*lines.TABLES} - {*without}:
            file = Path(folder.name, path)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("counted" if path == lines.LINES[0] else "old")
        return folder.name

    def send(self, commit, *without):
        with tempfile.TemporaryDirectory() as work:
            return self.post.post_lines(self.top, self.sw, work, (commit, self.counted(*without)))

    def test_tables_counted_on_another_computer(self):
        on_main = lambda name: self.git("show", "origin/main:" + name)    # noqa: E731
        said = self.send(self.base)
        self.assertEqual(said, f"On main: {self.git('rev-parse', 'origin/main')[:9]}.")
        self.assertEqual((on_main(lines.LINES[0]), self.table.read_text()), ("counted", "old"))     # nothing was counted here, and nothing moves here
        self.assertEqual((self.git("log", "--format=%s", self.base + "..origin/main"), self.git("status", "--porcelain")), (self.post.LINES_SUBJECT, ""))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_counted_tables_wait_for_a_main_that_can_be_read(self):
        self.commit_night()     # it would go along if the checkout stood in for main
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.git("remote", "set-url", "origin", str(Path(self.top, "nowhere")))
        for sends in (True, False):
            with self.subTest(sends=sends), mock.patch.dict(self.sw, push_bench=sends), mock.patch.object(self.post.time, "sleep"), \
                    self.assertRaisesRegex(RuntimeError, "main could not be read"):
                self.send(self.base)

    def test_a_record_arrives_at_push(self):
        git, pushes = self.post.git, []
        record = "results/raw/other/run.jsonl"

        def late(top, *args, **kw):
            if args[0] == "push":
                if not pushes:
                    self.advance(self.other, "another run", {record: "{}"})
                pushes.append(1)
            return git(top, *args, **kw)
        with mock.patch.object(self.post, "git", late):
            self.send(self.base)
        self.assertEqual([self.git("show", "origin/main:" + name) for name in (record, lines.LINES[0])], ["{}", "counted"])
        self.assertEqual((len(pushes), self.git("rev-parse", "HEAD")), (2, self.base))

    def test_a_refused_push_with_main_unchanged(self):
        git, pushes = self.post.git, []

        def refused(top, *args, **kw):
            if args[0] == "push":
                pushes.append(1)
                return 1, "offline"
            return git(top, *args, **kw)
        with mock.patch.object(self.post, "git", refused), self.assertRaisesRegex(RuntimeError, "offline"):
            self.send(self.base)
        self.assertEqual(len(pushes), 1)

    def test_a_table_that_somebody_writes_during_the_push_stays(self):
        push, calls = self.post.push, []

        def late(*args, **kw):
            if not calls:
                self.advance(self.other, "by hand", {lines.LINES[1]: "by hand"})
            calls.append(1)
            return push(*args, **kw)
        with mock.patch.object(self.post, "push", late), self.assertRaises(RuntimeError):
            self.send(self.base)
        self.assertEqual((len(calls), self.git("log", "--format=%s", self.base + "..origin/main")), (1, "by hand"))
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (self.base, ""))

    def test_a_link_is_no_table(self):
        folder = self.counted()
        link = Path(folder, lines.LINES[0])
        link.rename(Path(folder, "elsewhere"))
        link.symlink_to(Path(folder, "elsewhere"))
        with tempfile.TemporaryDirectory() as work, self.assertRaisesRegex(RuntimeError, f"no {lines.LINES[0]} among the counted tables"):
            self.post.post_lines(self.top, self.sw, work, (self.base, folder))

    def test_counted_tables_go_out_above_newer_records_and_without_what_waits_here(self):
        waits = self.commit_night()     # a night of this checkout that is not on main yet
        self.advance(self.other, "another night", {"results/raw/other/run.jsonl": "{}"})
        self.send(self.base)
        on_main = lambda name: self.git("show", "origin/main:" + name)    # noqa: E731
        self.assertEqual((on_main(lines.LINES[0]), on_main("results/raw/other/run.jsonl")), ("counted", "{}"))
        self.assertEqual(self.git("log", "--format=%s", self.base + "..origin/main").splitlines(), [self.post.LINES_SUBJECT, "another night"])
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain"), self.table.read_text()), (waits, "", "old"))

    def test_counted_tables_that_main_has_overtaken(self):
        self.advance(self.other, "new table", {lines.LINES[1]: "main"})
        with self.assertRaisesRegex(RuntimeError, "main got other tables since this count"):
            self.send(self.base)
        self.assertEqual(self.git("log", "--format=%s", self.base + "..origin/main"), "new table")
        with self.assertRaisesRegex(RuntimeError, f"no {lines.SYSTEMS} among the counted tables"):     # half of an answer takes no table away
            self.send(self.git("rev-parse", "origin/main"), lines.SYSTEMS)
        self.assertEqual(self.git("log", "--format=%s", self.base + "..origin/main"), "new table")
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (self.base, ""))

    def test_the_command_that_sends_them(self):
        import send_tables
        switch = Path(self.top, self.post.SWITCH_REL)
        switch.parent.mkdir(parents=True, exist_ok=True)
        folder, said = self.counted(), {}
        with mock.patch.object(send_tables, "ROOT", self.top):
            for name, values, more in (("off", {"push_bench": True}, []), ("dry", {"push_bench": True, "renew_lines": True}, ["--dry-run"]),
                                       ("on", {"push_bench": True, "renew_lines": True}, []), ("again", {"push_bench": True, "renew_lines": True}, [])):
                switch.write_text(json.dumps(values))
                commit = self.git("rev-parse", "origin/main") if name == "again" else self.base
                with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                    code = send_tables.main([folder, commit, *more])
                said[name] = code, out.getvalue().strip(), err.getvalue().strip(), self.git("show", "origin/main:" + lines.LINES[0])
        counted = "Comparison tables counted. Nothing sent (push_bench off)."
        self.assertEqual((said["off"], said["dry"]), ((0, counted, "", "old"),) * 2)
        self.assertEqual(said["on"], (0, f"On main: {self.git('rev-parse', 'origin/main')[:9]}.", "", "counted"))
        self.assertEqual(said["again"], (0, "Main has these tables.", "", "counted"))

    def test_the_command_reads_the_switch_when_its_turn_comes_and_says_what_stayed_here(self):
        import send_tables
        switch = Path(self.top, self.post.SWITCH_REL)
        switch.parent.mkdir(parents=True, exist_ok=True)
        folder, take, push = self.counted(), self.post.take_lock, self.post.push
        Path(folder, lines.ADDRESSES).write_text("counted")

        def off_meanwhile(*args):
            switch.write_text(json.dumps({"push_bench": True}))
            return take(*args)

        def no_addresses(top, sha, *args, **kw):
            return "refused: not now" if lines.ADDRESSES in self.git("show", "--name-only", "--format=", sha) else push(top, sha, *args, **kw)
        with mock.patch.object(send_tables, "ROOT", self.top):
            for lock, pushes, code, words, table in ((off_meanwhile, push, 0, r"^$", "old"),
                                                     (take, no_addresses, 1, r"^send_tables: On main: \w{9}\. The addresses of new model files were not sent\. refused: not now$", "counted")):
                switch.write_text(json.dumps({"push_bench": True, "renew_lines": True}))
                with self.subTest(words), mock.patch.object(self.post, "take_lock", lock), mock.patch.object(self.post, "push", pushes), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(send_tables.main([folder, self.base]), code)
                    self.assertRegex(err.getvalue().strip(), words)
                    self.assertEqual(self.git("show", "origin/main:" + lines.LINES[0]), table)
        self.assertEqual(self.git("show", "origin/main:" + lines.ADDRESSES), "old")

    def test_a_checkout_that_could_not_follow_main(self):
        """As while a sitting runs from it: its night is on main as another commit, above newer tables and another count."""
        self.advance(self.other, "another count", {lines.LINES[0]: "main", "scripts/renew_lines.py":
                     f"from pathlib import Path\nrecord = Path('results/raw/night/run.jsonl').read_text().strip()\n"
                     f"Path('{lines.LINES[0]}').write_text('counted on main ' + record)\nprint('renewed there')"})
        head = self.commit_night()
        self.push_night()
        self.assertEqual(self.renew(), "renewed there")
        self.assertEqual(self.git("show", "origin/main:" + lines.LINES[0]), "counted on main {}")
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain"), self.table.read_text()), (head, "", "old"))
        self.assertEqual(self.renew(), "")
        self.post.settle(self.top, True)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.table.read_text()), (self.git("rev-parse", "origin/main"), "counted on main {}"))

    def test_main_moves_during_the_count(self):
        self.advance(self.other, "before", {"beside": "main"})
        made = self.post.make_index_commit
        for path, tries in ((lines.LINES[1], 1), ("another", 2)):
            calls = []

            def slow(*args):
                if not calls:
                    self.advance(self.other, "meanwhile", {path: "main"})
                calls.append(path)
                return made(*args)
            with self.subTest(path), mock.patch.object(self.post, "make_index_commit", slow):
                if path in lines.TABLES:
                    with self.assertRaisesRegex(RuntimeError, "not an ancestor"):
                        self.renew()
                else:
                    self.assertEqual(self.renew(), "renewed")
                self.assertEqual(len(calls), tries)
            self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (self.base, ""))
        self.assertEqual([self.git("show", "origin/main:" + name) for name in (lines.LINES[0], lines.LINES[1], "beside", "another")],
                         ["fresh", "main", "main", "main"])

    def test_a_commit_made_during_the_count_is_not_written_over(self):
        for name in (lines.LINES[0], lines.ADDRESSES):
            Path(self.top, "scripts/renew_lines.py").write_text(
                f"import subprocess\nfrom pathlib import Path\nPath('{name}').write_text('fresh')\nPath(r'{self.top}', '{name}').write_text('by hand')\n"
                f"subprocess.run(['git', '-C', r'{self.top}', 'commit', '-qam', 'a person'], check=True)")
            self.git("commit", "-qam", "a slow count")
            with self.subTest(name):
                if name == lines.ADDRESSES:
                    self.assertIn("not sent. moved", self.renew())
                else:
                    with self.assertRaisesRegex(RuntimeError, "moved"):
                        self.renew()
                self.assertEqual(self.git("log", "-1", "--format=%s"), "a person")
                self.assertEqual((Path(self.top, name).read_text(), self.git("status", "--porcelain")), ("by hand", ""))

    def test_edit(self):
        def refused(*args):
            self.table.write_text("mine")
            raise RuntimeError("stopped")

        with mock.patch.object(self.post, "push_bench", refused), self.assertRaisesRegex(RuntimeError, "stopped"):
            self.renew()
        self.assertEqual(self.table.read_text(), "mine")
        self.assertEqual(self.git("show", ":" + lines.LINES[0]), "old")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)


class Morning(unittest.TestCase):
    def test_after_a_cloud_week(self):
        import dashboard_job as job
        week = "cloud-week import: 2026-12-24-week-android"
        weeks = ((0, "OK", "cloud-week import: nothing new", 0),
                 (0, "OK", f"{week}: taken", 1),
                 (0, "OK", f"{week}: not taken: unpublished device, no other repository set", 0),
                 (1, "REFUSED", f"{week}: not taken: a cut archive", 0),
                 (1, "REFUSED", f"{week}: taken\n" + "x" * 500 + f"\n{week}-2: not taken: a cut archive", 1))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(job, ROOT=tmp, LOG_DIR=tmp, local_path=lambda name: "settings.json", ledger=mock.DEFAULT, log=mock.DEFAULT):
            for code, verdict, words, times in weeks:
                with self.subTest(words=words[:80]), mock.patch.object(job, "cloud_week_result", return_value=(code, verdict, words)), \
                        mock.patch.object(job, "morning_lines", return_value="counted") as counted:
                    self.assertEqual(job.take_weeks(), code)
                    self.assertEqual(counted.call_count, times)

    def test_the_mornings_own_note_stays(self):
        import dashboard_job as job
        day = datetime.date(2026, 12, 26)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(job, LOG_DIR=tmp, window_open=lambda gate: True, host_gate_env=dict), \
                mock.patch.object(job.switches, "read", return_value=mock.Mock(values={"renew_lines": True})), \
                mock.patch.object(job, "host_stage", return_value=contextlib.nullcontext()), mock.patch("dashboard_post.running_drivers", return_value=[]):
            Path(tmp, f"lines-{day}.txt").write_text("Two orders moved.")
            self.assertEqual(job.morning_lines(day), "Two orders moved.")
            self.assertIn("Line renewal failed.", job.morning_lines(day, True, "lines-cloud-week"))
            self.assertEqual(Path(tmp, f"lines-{day}.txt").read_text(), "Two orders moved.")
            self.assertTrue(Path(tmp, f"lines-cloud-week-{day}.txt").exists())

    def test_table_guard(self):
        import dashboard_post as post
        row = "litert-lm" + "\t" * 14 + "dashboard-coreai"
        battery = "a run started with less than 20 % of the battery"
        self.assertFalse(post.puts_in_order(row + "\t\t" + battery, lines.LINES[0]))
        self.assertFalse(post.puts_in_order('"_doc": "device, place, task, state"', lines.LINES[2]))
        for path in lines.TABLES:
            self.assertTrue(post.puts_in_order("LiteRT-LM beats llama.cpp", path))

    def test_the_post(self):
        import dashboard_job as job
        import dashboard_post as post

        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            top = Path(tmp)
            switch = top / "ops/autopilot/switch.json"
            logs = top / "logs/dashboard-job"
            stack.enter_context(mock.patch.multiple(job, ROOT=tmp, LOG_DIR=str(logs), SWITCH=str(switch)))
            stack.enter_context(mock.patch.object(job, "host_gate_env", return_value={"gated": True}))
            # nobody asks whether a session runs from this checkout: the renewal does not wait for its end
            stack.enter_context(mock.patch.object(post, "running_drivers", side_effect=AssertionError("asked for running sessions")))
            waiting = []

            @contextlib.contextmanager
            def stage(step, size, env, logger):
                self.assertTrue(env["gated"])
                waiting.append(step)
                yield
                waiting.pop()

            gate = stack.enter_context(mock.patch.object(job, "host_stage", side_effect=stage))
            day = datetime.date(2026, 12, 25)
            self.assertEqual(job.morning_lines(day), "")
            gate.assert_not_called()
            self.assertFalse(logs.exists())

            def git(*args):
                rc, out = post.git(tmp, *args)
                self.assertEqual(rc, 0, out)
                return out.strip()

            def put(name, text):
                path = top / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)

            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.org")
            put(switch, "{}")
            for name in lines.TABLES:
                put(name, "old")
            put("scripts/renew_lines.py", """from pathlib import Path
Path('devices/conditions-differ.tsv').write_text('fresh')
Path('next/lists/swings.jsonl').write_text('fresh')
Path('next/lists/other.jsonl').write_text('leave behind')
print('A wider line from night-a and night-b. Lost lead for A.')
""")
            git("add", ".")
            git("commit", "-qm", "base")
            put("results/raw/night/records", "posted")
            git("add", "results/raw")
            git("commit", "-qm", "night")
            posted = git("rev-parse", "HEAD")
            put("other", "keep staged")
            git("add", "other")
            put(switch.with_name("switch.local.json"), '{"renew_lines": true, "push_bench": true}')

            def push(*args):
                self.assertTrue(waiting)
                args[5]["push_bench"] = "pushed"

            with mock.patch.object(post, "push_bench", side_effect=push) as sent:
                text = job.morning_lines(day)
                self.assertIn("night-a", text)
                self.assertEqual(job.morning_lines(day), text)
                gate.assert_called_once()
                sent.assert_called_once()
            self.assertEqual(git("rev-parse", "HEAD^"), posted)
            self.assertEqual(git("diff", "--name-only", "HEAD^", "HEAD").splitlines(), [lines.LINES[0], "next/lists/swings.jsonl"])
            self.assertEqual(git("diff", "--cached", "--name-only"), "other")
            self.assertTrue(post.results_commit(tmp, "HEAD"))
            self.assertIsNone(post.ranks_runtimes(tmp, ["HEAD"]))
            git("commit", "-qm", post.LINES_SUBJECT)
            self.assertIsNone(post.results_commit(tmp, "HEAD"))
            self.assertTrue(post.ranks_runtimes(tmp, ["HEAD"]))
            put("scripts/renew_lines.py", 'raise SystemExit("bad table")')
            put("results/raw/next/records", "posted too")
            git("add", "scripts", "results")
            git("commit", "-qm", "next night")
            last = git("rev-parse", "HEAD")
            failure = job.morning_lines(day + datetime.timedelta(days=1))
            self.assertIn("bad table", failure)
            self.assertEqual(git("rev-parse", "HEAD"), last)
            self.assertEqual(git("show", "HEAD:results/raw/next/records"), "posted too")
            with mock.patch.object(job, "window_open", return_value=True), mock.patch.object(post, "post_lines") as count:
                self.assertIn("measurement", job.morning_lines(day + datetime.timedelta(days=2)))
                count.assert_not_called()


class Shipped(unittest.TestCase):
    """The tables of this checkout, beside its own records."""

    def test_every_measured_device_has_the_line_of_its_system(self):
        """Without it nobody counts how far two sets of runs of a device lie apart, and no order between two of its sets is ever stated."""
        import count_sittings_differ as sets
        with (lines.ROOT / "results/summary/device-runs.csv").open(encoding="utf-8", newline="") as f:
            measured = {r["device"] for r in sets.in_cells(csv.DictReader(f)) if r["timestamp"] >= sets.SINCE and "(DDP" not in r["device"]}
        with (lines.ROOT / lines.SYSTEMS).open(encoding="utf-8", newline="") as f:
            known = {r["device"] for r in csv.DictReader(f, delimiter="\t")}
        self.assertEqual(sorted(measured - known), [], "a device without its line: run ./bench lines")


if __name__ == "__main__":
    unittest.main()
