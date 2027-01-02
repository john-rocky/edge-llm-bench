"""Published school maths counts, their list and the verdicts a page sees."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from next import answers_list, read_lists
import school_maths as maths

LISTS = ROOT / "next/lists"
COUNTS = ROOT / "results/school-maths"


def without_paths(row):
    return {k: v for k, v in row.items() if k not in ("count", "against")}


def scored(record, right):
    """This count with numbers that give this score."""
    answers = [number for _, number in maths.questions(len(right))]
    said = [number if digit == "1" else str(10 ** 6 + i) for i, (digit, number) in enumerate(zip(right, answers))]
    return dict(record, right=right, said=said, cut=0, cut_replies=[], no_number=0)


class Published(unittest.TestCase):
    def test_every_published_count_is_read(self):
        self.assertEqual(answers_list.right_answers.counted(ROOT, refresh=True).bad, set())

    def test_only_a_gap_that_depends_on_cut_replies_is_undecided(self):
        file = next(f for f in answers_list.right_answers.cpu_files(ROOT) if f["runtime"] == "executorch")
        mlx = json.loads(next(COUNTS.glob("*/mlx-swift*Qwen3-0.6B-MLX-4bit__gpu.jsonl")).read_bytes())
        mlx.update(path="mlx", right="1" * 132 + "0" * 168)
        for n, shared, reference, cuts, ok, unsure in (
                (127, 2048, None, range(127, 133), True, False),
                (126, 2048, None, range(126, 132), True, True),
                (120, 2048, None, range(120, 126), False, False),
                (102, 2048, None, range(132, 149), False, False),
                (126, 2048, 3072, range(126, 132), True, True),
                (126, 2048, 2048, range(126, 132), False, False),
                (126, 2048, 1024, range(126, 132), False, False),
                (126, None, None, range(126, 132), False, False)):
            with self.subTest(n=n, shared=shared, reference=reference):
                mine = dict(mlx, runtime=file["runtime"], engine="executorch 1.5.1", sha256=file["sha256"], path="pte",
                            right=("1" * n).ljust(300, "0"), cut=len(cuts), cut_replies=list(cuts))
                if shared:
                    mine["room"] = maths.shared_room(shared)
                other = dict(mlx, room=maths.shared_room(reference)) if reference else mlx
                stored = {r["runtime"]: [dict(sha256=r["sha256"], record=r)] for r in (mine, other)}
                line, = [line for line in answers_list.verdicts(stored) if line["count"] == "pte"]
                expected = dict(mark="sha256:" + file["sha256"], ok=ok, text=answers_list.score(mine), count="pte", against="mlx")
                if unsure:
                    expected["uncompared"] = True
                self.assertEqual(line, expected)

    def test_a_count_that_cannot_judge_a_lighter_file_is_no_comparison(self):
        """Below 60 right answers of the MLX file, or with another token limit, its count says nothing of a lighter file."""
        file = next(f for f in answers_list.right_answers.cpu_files(ROOT) if f["runtime"] == "executorch")
        mlx = json.loads(next(COUNTS.glob("*/mlx-swift*Qwen3-0.6B-MLX-4bit__gpu.jsonl")).read_bytes())
        for theirs, mine, limit, ok, unsure in ((59, 12, 2048, True, True), (59, 59, 2048, True, True), (60, 12, 2048, False, False), (60, 60, 2048, True, False), (132, 131, 1024, True, True)):
            with self.subTest(theirs=theirs, mine=mine, limit=limit):
                other = dict(mlx, path="mlx", right=("1" * theirs).ljust(300, "0"))
                own = dict(mlx, runtime=file["runtime"], engine="executorch 1.5.1", sha256=file["sha256"], path="pte", right=("1" * mine).ljust(300, "0"), token_limit=limit)
                line, = [line for line in answers_list.verdicts({r["runtime"]: [dict(sha256=r["sha256"], record=r)] for r in (own, other)}) if line["count"] == "pte"]
                self.assertEqual((line["ok"], line.get("uncompared", False)), (ok, unsure))

    def test_onnx_counts_keep_the_folder_mark_and_use_the_graph_width(self):
        files = [f for f in answers_list.right_answers.cpu_files(ROOT) if "graph" in f]
        stored = answers_list.right_answers.counted(ROOT)
        sample = stored["mlx-swift"][0]["record"]
        rows = [dict(sha256=f["sha256"], record=dict(sample, runtime=f["runtime"], path=f["repo"], sha256=f["sha256"],
                                                    engine="onnxruntime-genai 0.20.0")) for f in files]
        counts = {"mlx-swift": stored["mlx-swift"], "onnxruntime-genai": rows}
        bits = answers_list.board._known_bits()[0]
        widths = {mark: entry for mark, _, _, entry in answers_list.counts(counts)}
        lines = {line["mark"]: line for line in answers_list.verdicts(counts)}
        for file in files:
            mark = "sha256:" + file["sha256"]
            with self.subTest(mark=mark):
                self.assertEqual(widths[mark], bits[file["graph"]])
                self.assertNotIn("sha256:" + file["graph"], lines)
                self.assertIn("against", lines[mark])
                self.assertNotIn("uncompared", lines[mark])

    def test_only_the_two_paths_change(self):
        original = (LISTS / "answers.jsonl").read_bytes()
        rows = [without_paths(json.loads(raw)) for raw in original.splitlines()]
        before = b"".join((json.dumps(row) + "\n").encode() for row in rows)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "answers.jsonl"
            path.write_bytes(before)
            self.assertEqual(answers_list.main([], path), 0)
            renewed = path.read_bytes()
        self.assertEqual([without_paths(json.loads(raw)) for raw in renewed.splitlines()], rows)
        live = read_lists.answers(read_lists.read(LISTS))
        self.assertEqual(live, {r["mark"]: r for r in map(json.loads, renewed.splitlines())})
        for mark, record, model, _ in answers_list.counts():
            line = live[mark]
            self.assertEqual(line.get("count"), record["path"], mark)
            if not line["ok"] or model == "granite-4.2-3b" and record["runtime"] == "litert-lm":
                self.assertIn("against", line)
            if "against" in line:
                mlx = json.loads((ROOT / line["against"]).read_bytes())
                self.assertEqual(mlx["runtime"], "mlx-swift")
                self.assertNotEqual(line["against"], line["count"])

    def test_a_score_says_how_many_replies_hit_the_length_limit(self):
        right = "1" * 200 + "0" * 1119
        for cut, end in (([], ""), ([299], "; 1 reply hits the length limit and counts as wrong"),
                         ([250, 299, 300], "; 2 replies hit the length limit and count as wrong")):
            self.assertEqual(answers_list.score(dict(right=right, cut_replies=cut)), "200 of 300 right" + end)
        for mark, line in read_lists.answers(read_lists.read(LISTS)).items():
            if line.get("count"):
                record = json.loads((ROOT / line["count"]).read_bytes())
                self.assertEqual(line["text"], answers_list.score(record), mark)
                self.assertEqual("length limit" in line["text"], any(i < 300 for i in record.get("cut_replies") or ()), mark)

    def test_optional_paths_are_text(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "answers.jsonl"
            for key in ("count", "against"):
                path.write_bytes(json.dumps(dict(mark="file", ok=True, **{key: []})).encode())
                self.assertIn(key, read_lists.read(folder).faults[0])


class Samples(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("models", "scripts", "android"):
            (self.root / name).symlink_to(ROOT / name, target_is_directory=True)
        self.published = self.root / "results/school-maths"
        self.published.mkdir(parents=True)
        self.mlx, = COUNTS.glob("*/mlx-swift*granite-4.2-3b*")
        self.record = json.loads(self.mlx.read_bytes())
        self.own = self.root / self.mlx.relative_to(ROOT)
        self.own.parent.mkdir()
        self.own.write_bytes(self.mlx.read_bytes())
        root, err = patch.object(answers_list.board, "ROOT", str(self.root)), redirect_stderr(io.StringIO())
        root.start(); self.addCleanup(root.stop)
        self.err = err.__enter__(); self.addCleanup(err.__exit__, None, None, None)

    def test_bad_counts_are_named_once_and_skipped(self):
        one = self.record
        bad = {"encoding": b"\xff", "json": b"{", "array": b"[]", "two": b"{}\n{}", "nan": dict(one, cut=float("nan")),
               "short": dict(one, right="01"), "digits": dict(one, right="2" * 300),
               "list": dict(one, right=list(one["right"])), "unknown": dict(one, sha256="0" * 64),
               "engine": dict(one, engine=42), "runtime": dict(one, runtime=[]),
               "questions": dict(one, questions={}), "limit": dict(one, token_limit=1), "score": dict(one, right="1" * 300),
               "cuts": dict(one, cut=-1), "nothing-said": dict(one, said=[]),
               "wrong-cpu": dict(one, runtime="executorch")}
        for key in ("runtime", "ref", "sha256", "right", "date", "questions", "token_limit", "engine", "how"):
            bad["no-" + key] = {k: v for k, v in one.items() if k != key}
        for name, value in bad.items():
            path = self.own.with_name(name + ".jsonl")
            path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
        self.own.with_name("unreadable.jsonl").mkdir()
        lines = dict(answers_list.counted_lines())
        self.assertIn("sha256:" + one["sha256"], lines)
        self.assertEqual({json.loads(raw)["count"] for raw in lines.values()}, {self.own.relative_to(self.root).as_posix()})
        messages = self.err.getvalue().splitlines()
        self.assertEqual(len(messages), len(bad) + 1)
        for name in [*bad, "unreadable"]:
            path = self.own.with_name(name + ".jsonl").relative_to(self.root).as_posix()
            message, = [s for s in messages if path in s]
            self.assertTrue(message.partition(path)[2].strip(": "))

    def test_file_that_left_the_model_list_keeps_its_count(self):
        with patch("school_maths.known_files", return_value=set()):
            self.assertEqual(dict(answers_list.counted_lines()), {})
            own = self.root / "next/lists/files.jsonl"
            own.parent.mkdir(parents=True)
            own.write_text(json.dumps(dict(mark="sha256:" + self.record["sha256"])) + "\n", encoding="utf-8")
            self.assertIn("sha256:" + self.record["sha256"], dict(answers_list.counted_lines()))

    def granite(self):
        for path in COUNTS.glob("*/*granite-4.2-3b*"):
            if path != self.mlx:
                target = self.root / path.relative_to(ROOT)
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(path.read_bytes())
        lists = read_lists.read(LISTS)
        # Keep the original scores even when testing the reader before the path migration.
        for path in COUNTS.glob("*/*granite-4.2-3b*"):
            record = json.loads(path.read_bytes())
            line = lists["answers"]["sha256:" + record["sha256"]]
            line["count"] = path.relative_to(ROOT).as_posix()
            if record["runtime"] == "litert-lm":
                line["against"] = self.mlx.relative_to(ROOT).as_posix()
        self.m = "sha256:" + self.record["sha256"]
        self.failed = next(k for k, v in lists["answers"].items() if v.get("against") and not v["ok"] and "granite-4.2" in v["count"])
        self.passed = next(k for k, v in lists["answers"].items() if "granite-4.2" in v.get("count", "") and "light_" in v["count"])
        self.legacy = next(k for k in lists["answers"] if k.startswith("name:"))
        lists["answers"] = {k: lists["answers"][k] for k in (self.m, self.passed, self.failed, self.legacy)}
        return lists

    def test_lost_comparison_cannot_promote_a_failure(self):
        lists = self.granite()
        self.own.write_bytes(json.dumps(dict(self.record, sha256="0" * 64)).encode())
        live = read_lists.answers(lists)
        self.assertEqual(live[self.failed], lists["answers"][self.failed])
        self.assertNotIn(self.m, live)
        self.assertTrue(live[self.passed]["ok"] and live[self.passed]["uncompared"])
        self.assertEqual(live[self.legacy], lists["answers"][self.legacy])
        self.assertEqual(self.err.getvalue().count(self.own.name), 1)

    def test_missing_own_counts(self):
        lists = self.granite()
        for mark in (self.passed, self.failed):
            (self.root / lists["answers"][mark]["count"]).unlink()
        live = read_lists.answers(lists)
        self.assertNotIn(self.passed, live)
        self.assertEqual(live[self.failed], lists["answers"][self.failed])
        self.assertIn(self.m, live)
        for mark in (self.passed, self.failed):
            self.assertEqual(self.err.getvalue().count(lists["answers"][mark]["count"]), 1)

    def test_deleted_mlx_cannot_change_the_fastest_file(self):
        from next.tests.test_choose import choose, run
        lists = self.granite()
        self.own.unlink()
        launches = [run("fast", "litert-lm", speed=50, mark=self.failed, model="granite-4.2-3b"),
                    run("passed", "litert-lm", speed=35, mark=self.passed, model="granite-4.2-3b")]
        view, _, where = choose(launches, lists, dict(orders=False))
        fastest = view["rows"][0]["cells"]["litert-lm"]["show"]["fastest"]["decode_tps"]
        self.assertEqual([fastest], where["passed"])
        self.assertIn("unchecked", view["numbers"][str(fastest)]["uncoloured"])
        self.assertNotIn("results/school-maths", json.dumps(view))

    def test_absent_folder_keeps_only_failures(self):
        lists = self.granite()
        self.published.rename(self.root / "away")
        with patch.object(read_lists, "_HERE", self.root / "next"):
            lists._folders = [self.root / "next/lists"]
            for mark in lists["answers"]:
                lists._locations["answers", mark] = f"{self.root}/next/lists/answers.jsonl:1"
            self.assertEqual(read_lists.answers(lists), {self.failed: lists["answers"][self.failed]})
        self.assertIn("results/school-maths", self.err.getvalue())

    def replace(self, path, day, right=None):
        old = json.loads(path.read_bytes())
        path.unlink()
        target = self.published / day / path.name
        target.parent.mkdir(exist_ok=True)
        new = dict(old, date=day)
        target.write_bytes(json.dumps(scored(new, right) if right else new).encode())
        return target.relative_to(self.root).as_posix()

    def test_a_path_with_the_count_of_another_file_is_lost(self):
        lists = self.granite()
        passed = self.root / lists["answers"][self.passed]["count"]
        self.own.write_bytes(passed.read_bytes())
        live = read_lists.answers(lists)
        self.assertEqual(live[self.failed], lists["answers"][self.failed])
        self.assertNotIn(self.m, live)
        passed.write_bytes((self.root / lists["answers"][self.failed]["count"]).read_bytes())
        del lists.published_counts
        self.assertNotIn(self.passed, read_lists.answers(lists))

    def test_a_lower_release_of_the_same_day_does_not_replace_a_lost_failure(self):
        lists = self.granite()
        failed = self.root / lists["answers"][self.failed]["count"]
        older = dict(json.loads(failed.read_bytes()), engine="litert-lm 0.20.0")
        failed.with_name(failed.stem + "__100000.000000.jsonl").write_bytes(json.dumps(scored(older, "1" * 300)).encode())
        self.assertFalse(read_lists.answers(lists)[self.failed]["ok"])
        failed.unlink()
        del lists.published_counts
        self.assertEqual(read_lists.answers(lists)[self.failed], lists["answers"][self.failed])

    def test_a_count_speaks_before_a_line_without_one(self):
        lists = self.granite()
        failed = lists["answers"][self.failed]
        lists["answers"][self.failed] = dict(mark=self.failed, ok=True, text="300 of 300 right")
        self.assertEqual(read_lists.answers(lists)[self.failed], failed)

    def test_an_older_count_does_not_replace_a_lost_one(self):
        lists = self.granite()
        self.replace(self.own, "2026-12-01", right="1".ljust(300, "0"))
        self.replace(self.root / lists["answers"][self.passed]["count"], "2026-12-01")
        live = read_lists.answers(lists)
        self.assertEqual(live[self.failed], lists["answers"][self.failed])
        self.assertNotIn(self.m, live)
        self.assertNotIn(self.passed, live)
        self.assertEqual(self.err.getvalue().count(self.own.name), 1)

    def test_new_score_without_its_comparison(self):
        lists = self.granite()
        self.own.unlink()
        newer = self.replace(self.root / lists["answers"][self.passed]["count"], "2027-01-03", right="1" * 300)
        line = read_lists.answers(lists)[self.passed]
        self.assertEqual((line["count"], line["text"]), (newer, "300 of 300 right"))
        self.assertTrue(line["ok"] and line["uncompared"])

    def test_an_older_mlx_cannot_reverse_a_pass(self):
        lists = self.granite()
        committed = lists["answers"][self.failed]
        committed["ok"] = True
        self.replace(self.own, "2026-12-01")
        self.assertEqual(read_lists.answers(lists)[self.failed], dict(committed, uncompared=True))

    def test_a_replacement_covers_both_marks_of_an_mlx_file(self):
        lists = read_lists.read(LISTS)
        path, = COUNTS.glob("*/mlx-swift*Qwen3.5-0.8B-MLX-4bit__gpu.jsonl")
        previous = path.relative_to(ROOT).as_posix()
        mark = "sha256:" + json.loads(path.read_bytes())["sha256"]
        marks = [mark, *lists.file_of(mark)["also"]]
        lists["answers"] = {m: dict(lists["answers"][m], count=previous) for m in marks if m.startswith("sha256:")}
        self.assertEqual(len(lists["answers"]), 2)
        target = self.root / previous
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(path.read_bytes())
        newer = self.replace(target, "2027-01-03", right="1" * 300)
        live = read_lists.answers(lists)
        for mark in lists["answers"]:
            self.assertEqual(live[mark], dict(mark=mark, ok=True, text="300 of 300 right", count=newer))

    def test_newer_counts_replace_the_missing_evidence(self):
        lists = self.granite()
        mlx = self.replace(self.own, "2027-01-03", right=("1" * 60).ljust(300, "0"))
        own = self.replace(self.root / lists["answers"][self.passed]["count"], "2027-01-03", right="1" * 300)
        live = read_lists.answers(lists)
        self.assertTrue(live[self.failed]["ok"])
        self.assertEqual(live[self.failed]["against"], mlx)
        self.assertEqual(live[self.passed]["count"], own)
        self.assertEqual(live[self.passed]["text"], "300 of 300 right")
        self.assertNotIn("uncompared", live[self.passed])

    def test_renewal_cannot_erase_a_failure_after_deletion(self):
        lists = self.granite()
        self.own.unlink()
        target = self.root / "answers.jsonl"
        target.write_bytes(b"".join((json.dumps(row) + "\n").encode() for row in lists["answers"].values()))
        self.assertEqual(answers_list.main([], target), 0)
        renewed = {r["mark"]: r for r in map(json.loads, target.read_bytes().splitlines())}
        self.assertEqual(renewed[self.failed], lists["answers"][self.failed])

    def test_renewal_keeps_both_marks_of_a_lost_mlx_count(self):
        lists = read_lists.read(LISTS)
        path, = COUNTS.glob("*/mlx-swift*Qwen3.5-0.8B-MLX-4bit__gpu.jsonl")
        rows = {m: r for m, r in lists["answers"].items() if r.get("count") == path.relative_to(ROOT).as_posix()}
        self.assertEqual(len(rows), 2)
        older = self.published / "2026-12-01" / path.name
        older.parent.mkdir(exist_ok=True)
        older.write_bytes(json.dumps(scored(dict(json.loads(path.read_bytes()), date="2026-12-01"), "1" * 300)).encode())
        target = self.root / "answers.jsonl"
        target.write_bytes(b"".join((json.dumps(row) + "\n").encode() for row in rows.values()))
        self.assertEqual(answers_list.main([], target), 0)
        renewed = {r["mark"]: r for r in map(json.loads, target.read_bytes().splitlines())}
        self.assertEqual({m: renewed[m] for m in rows}, rows)

    def test_bad_count_blocks_both_writer_modes(self):
        lists = self.root / "next/lists"
        lists.mkdir(parents=True)
        shutil.copyfile(LISTS.parent / "answers_list.py", lists.parent / "answers_list.py")
        shutil.copyfile(LISTS / "files.jsonl", lists / "files.jsonl")
        target = lists / "answers.jsonl"
        before = (LISTS / "answers.jsonl").read_bytes()
        bad = self.own.with_name("damaged.jsonl")
        for reason, damage in (("bad JSON", b"{"), ("short", json.dumps(dict(self.record, right="01")).encode())):
            bad.write_bytes(damage)
            for args in ([], ["--check"]):
                with self.subTest(reason=reason, args=args):
                    target.write_bytes(before)
                    done = subprocess.run([sys.executable, "-B", "next/answers_list.py", *args],
                                          cwd=self.root, capture_output=True, encoding="utf-8")
                    self.assertEqual(done.returncode, 1, done.stderr)
                    self.assertEqual(done.stderr.count(bad.name), 1, done.stderr)
                    self.assertNotIn("Traceback", done.stderr)
                    self.assertEqual(done.stdout, "")
                    self.assertEqual(target.read_bytes(), before)

    def test_one_read_per_build(self):
        import builtins
        from next import make
        from types import SimpleNamespace
        args = SimpleNamespace(lists=[])
        mark = "sha256:" + self.record["sha256"]
        opened = []
        original = builtins.open

        def track(path, *args, **kwargs):
            if isinstance(path, (str, Path)) and Path(path) == self.own:
                opened.append(path)
            return original(path, *args, **kwargs)

        with patch.object(builtins, "open", track):
            for i, score in enumerate((256, 91), 1):
                self.own.write_bytes(json.dumps(scored(self.record, ("1" * score).ljust(300, "0"))).encode())
                lists = make.lists_for(args)
                first = read_lists.answers(lists)
                self.assertEqual(first[mark]["text"], f"{score} of 300 right")
                self.assertEqual(read_lists.answers(lists), first)
                self.assertEqual(len(opened), i)
            first[mark]["ok"] = False
            self.assertTrue(read_lists.answers(make.lists_for(args, lists))[mark]["ok"])
            self.assertEqual(len(opened), 2)

    def test_count_reader_sees_changes_in_one_process(self):
        counted = answers_list.right_answers.counted
        self.assertIn("mlx-swift", counted(self.root))
        self.own.unlink()
        self.assertNotIn("mlx-swift", counted(self.root))

    def test_counts_alone_still_use_the_checkout_catalog(self):
        (self.root / "models").unlink()
        bad = self.own.with_name("unknown.jsonl")
        bad.write_bytes(json.dumps(dict(self.record, sha256="0" * 64)).encode())
        counted = answers_list.right_answers.counted(self.root, refresh=True)
        self.assertEqual([entry["sha256"] for entry in counted["mlx-swift"]], [self.record["sha256"]])
        self.assertIn(bad.name, self.err.getvalue())


if __name__ == "__main__":
    unittest.main()
