#!/usr/bin/env python3
"""./bench track: which model a name means, which files are asked, what is written. No network, no engine, no model."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check  # noqa: E402
import dashboard_job  # noqa: E402
import hold_eta  # noqa: E402
import model_files  # noqa: E402
import model_list  # noqa: E402
import track  # noqa: E402

PASS = {"cpu": {"result": "pass", "usable": True, "right": 4}}
FAIL = {"cpu": {"result": "fail", "usable": False, "right": 1}}


def card(repo: str, *bases: str) -> dict:
    return {"id": repo, "tags": [f"base_model:{b}" for b in bases] + [f"base_model:quantized:{b}" for b in bases]}


def hub(models: list[dict]):
    """A stand-in for model_bits.hub_json over these repos."""
    def answer(path: str):
        if path.startswith("models?"):
            words = dict(x.split("=") for x in path[7:].split("&"))
            return [m for m in models if words["search"].lower() in m["id"].lower()
                    and m["id"].startswith(words.get("author", ""))]
        repo = path.removeprefix("models/").replace("%2F", "/")
        found = next((m for m in models if m["id"].lower() == repo.lower()), None)
        if found is None:
            raise urllib.error.HTTPError(path, 401, "Unauthorized", None, None)
        return found
    return mock.patch.object(track.model_bits, "hub_json", side_effect=answer)


FIRST = ("qwen3.5-0.8b", "lfm3-1.7b", "gemma-4-e2b-it", "qwen3-0.6b", "qwen3-1.7b", "minicpm5-2b")


class Case(unittest.TestCase):
    """The checked-in list with these six models in its first places, whoever has a place there today and whoever was stopped."""
    def setUp(self):
        hours = mock.patch.object(track, "hours_by_day", lambda schedule, key: [[6, 7 * 3600, False]] if key == "s26" else [])
        hours.start()       # what this computer has set for itself is no part of a test
        self.addCleanup(hours.stop)
        self.d = model_list.load()
        for m in self.d["models"]:
            model_list.leave_place(self.d, m)
        for n, i in enumerate(FIRST, 1):
            m = next(m for m in self.d["models"] if m["id"] == i)
            m.pop("retired", None)
            m["weekly_round"] = True
            model_list.set_place(m, n)
        self.m = next(m for m in self.d["models"] if m["id"] == "lfm3-1.7b")
        stand_in = mock.patch.object(model_list, "load", lambda: copy.deepcopy(self.d))
        stand_in.start()
        self.addCleanup(stand_in.stop)

    def unanswered(self) -> dict:
        for f in self.m["files"]:
            f["answers"] = {}
        return self.m


class Names(Case):
    def test_a_listed_model_needs_no_network(self):
        with hub([]) as asked:
            for name in ("LFM3-1.7B", "lfm3 1.7b", "LiquidAI/LFM3-1.7B", "https://huggingface.co/LiquidAI/LFM3-1.7B/tree/main"):
                self.assertEqual(track.find(name, self.d), "LiquidAI/LFM3-1.7B", name)
        asked.assert_not_called()

    def test_a_converted_repo_stands_for_the_model_it_was_made_from(self):
        with hub([card("litert-community/New-1B", "maker/New-1B"), card("maker/New-1B")]):
            self.assertEqual(track.find("litert-community/New-1B", self.d), "maker/New-1B")
            self.assertEqual(track.find("New-1B", self.d), "maker/New-1B")
        with hub([card("litert-community/Two", "maker/A", "maker/B")]), self.assertRaisesRegex(track.Stop, "name one of them"):
            track.find("litert-community/Two", self.d)

    def test_a_publisher_the_list_follows_goes_first_and_nothing_is_guessed(self):
        with hub([card("LiquidAI/New-1B"), card("somebody/New-1B"), card("somebody/New-1B-tuned")]):
            self.assertEqual(track.find("New-1B", self.d), "LiquidAI/New-1B")
        with hub([card("one/New-1B"), card("two/New-1B")]), self.assertRaisesRegex(track.Stop, "one/New-1B, two/New-1B"):
            track.find("New-1B", self.d)

    def test_a_missing_model_is_one_sentence(self):
        with hub([]):
            for name in ("New-1B", "maker/New-1B"):
                with self.assertRaisesRegex(track.Stop, "the Hub has no public model"):
                    track.find(name, self.d)


class Answers(Case):
    def test_only_files_a_row_runs_are_asked(self):
        self.assertEqual(track.files_to_ask(self.d, self.m), [])
        left = track.files_to_ask(self.d, self.unanswered())
        self.assertEqual({f["runtime"] for f in left}, set(model_files.RUNTIMES))
        self.assertLess(len(left), len(self.m["files"]))
        self.assertEqual([f["bytes"] for f in left], sorted(f["bytes"] for f in left))
        self.assertFalse(any(f["answers"] for f in self.m["files"]), "the question changes nothing")

    def run_with(self, verdict) -> list[str]:
        self.unanswered()
        asked, given = [], {}

        def ask(f, threads):
            asked.append(model_list.ref_of(f))
            given[f["sha256"]] = verdict(f)
            return "pass" if given[f["sha256"]] is PASS else "fail"
        with mock.patch.multiple(track, ask=ask, record_of=lambda f: {}), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(model_list, "stored_answers", lambda f: given.get(f["sha256"], {})):
            track.ask_all(self.d, self.m, 1)
        return asked

    def test_passing_files_end_the_questions(self):
        asked = self.run_with(lambda f: PASS)
        self.assertEqual(len(asked), len(set(asked)))
        self.assertEqual(track.files_to_ask(self.d, self.m), [])

    def test_a_failing_runtime_is_given_up_after_its_tries(self):
        asked = self.run_with(lambda f: FAIL if f["runtime"] == "llama.cpp" else PASS)
        self.assertEqual(len(asked), len(set(asked)), "no file is asked twice")
        for s in model_files.SETS:
            refs = [f for f in self.m["files"] if model_list.ref_of(f) in asked and (f["runtime"], f["set"]) == ("llama.cpp", s)]
            self.assertLessEqual(len(refs), track.TRIES)

    def test_a_wrong_answer_is_told_with_its_question_and_what_it_means(self):
        """Wrong in both files, in LiteRT-LM's alone, in llama.cpp's alone: the question, what was expected, what came, and what the rule of the
        lists makes of it."""
        day, sums = (answer_check.QUESTIONS[n][0] for n in (2, 1))
        true = ["Paris.", "42", "Tuesday", "H2O"]
        lite, other = "litert-lm", "llama.cpp"
        may = "      this file may run in the lists, and the model list notes its 3 of 4 right"
        for said, lines in (
                ({lite: ["Paris.", "42", "Mon.", "H2O"], other: ["Paris.", "42", "Monday", "H2O"]},
                 [f"      wrong: {day} Expected: Tuesday. Came: Mon.", f"      wrong: {day} Expected: Tuesday. Came: Monday",
                  f'  "{day}" is wrong in LiteRT-LM and llama.cpp: that points to the model, not to one file', may]),
                ({lite: ["Rome", "50", "", "H2O"], other: true},
                 [f"      wrong: {sums} Expected: 42. Came: 50", f"      wrong: {day} Expected: Tuesday. Came: nothing",
                  f'  "{day}" is wrong in LiteRT-LM and right in llama.cpp: that points to the file or the engine of LiteRT-LM, not to the model',
                  "      this file stays out of the lists, with 1 of 4 right: a file needs half of them, and answers that end and do not repeat themselves"]),
                ({lite: true, other: ["Paris.", "50", "Tuesday", "H2O"]},
                 [f"      wrong: {sums} Expected: 42. Came: 50",
                  f'  "{sums}" is wrong in llama.cpp and right in LiteRT-LM: that points to the file or the engine of llama.cpp, not to the model', may])):
            d = {"models": [], "devices": self.d["devices"]}
            files = [{"runtime": r, "repo": "o/r", "file": f"{r}.bin", "bytes": 10 ** 9, "set": "w8", "sha256": r, "answers": {}} for r in said]
            with tempfile.TemporaryDirectory() as t:
                def ask(f, threads):
                    r = {"runtime": f["runtime"], "answers": [{"question": q, "text": text, "tokens": 3, "hit_the_limit": False}
                                                              for (q, _), text in zip(answer_check.QUESTIONS, said[f["runtime"]])]}
                    path = Path(t) / f"{f['runtime']}.json"
                    path.write_text(json.dumps(r))
                    f["answers"] = {"cpu": {"result": answer_check.verdict(r), "right": answer_check.right(r), "usable": answer_check.usable(r), "record": str(path)}}
                    return f["answers"]["cpu"]["result"]
                with mock.patch.multiple(track, ask=ask, refresh=lambda d: None, files_to_ask=lambda d, m: [f for f in files if not f["answers"]]), \
                        mock.patch.object(model_list, "pick", lambda m, s, r: next((f for f in files if f["runtime"] == r and model_list.passed(f)), None)), \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    track.ask_all(d, {"files": files}, 1)
            told = out.getvalue().splitlines()
            for line in lines:
                self.assertIn(line, told, out.getvalue())
            self.assertEqual(sum("is wrong in" in line for line in told), len({q for q, _ in answer_check.QUESTIONS if any(q in line for line in told if "wrong: " in line)}))
        with mock.patch.object(track, "record_of", lambda f: {"error": "OSError: no"}):
            self.assertEqual(track.may_run(files[0]), "this file did not run, so it stays out of the lists")

    def test_a_question_that_another_file_of_the_model_answers(self):
        """Both files of a set are wrong and one at other bits is right: then it is not the model. Alone and with nothing beside it, a file
        proves neither."""
        got = {"litert-lm": "50", "llama.cpp": "50", "mlx-swift": "42"}
        files = [{"runtime": r, "repo": "o/r", "file": r, "answers": {"cpu": {"result": "fail", "right": 3, "usable": True}}} for r in got]
        with mock.patch.object(track, "record_of", lambda f: {"runtime": f["runtime"], "answers": [
                {"question": q, "text": text, "tokens": 3, "hit_the_limit": False}
                for (q, _), text in zip(answer_check.QUESTIONS, ("Paris.", got[f["runtime"]], "Tuesday", "H2O"))]}):
            said = {n: track.what_it_means({"files": files[:n]}, files[:min(n, 2)])[0].partition("only.\"")[2] for n in (1, 2, 3)}
        self.assertEqual(said, {1: " is wrong in LiteRT-LM; no other runtime's file has answered it",
                                2: " is wrong in LiteRT-LM and llama.cpp: that points to the model, not to one file",
                                3: " is wrong in LiteRT-LM and llama.cpp and right in o/r/mlx-swift: that points to the files, not to the model"})

    def test_a_broken_check_is_no_verdict_on_the_file(self):
        f = self.m["files"][0]
        done = mock.Mock(stdout="", stderr="Traceback\nOSError: no engine\n")
        with tempfile.TemporaryDirectory() as t, mock.patch.multiple(track, WORK=Path(t), SPARE_BYTES=-1 << 60), \
                mock.patch.object(track, "download", lambda f, folder: folder / "x"), \
                mock.patch.object(track, "engine", lambda runtime, folder: (["python"], {}, [])), \
                mock.patch.object(track.subprocess, "run", return_value=done), \
                self.assertRaisesRegex(track.Stop, "did not run: OSError: no engine"):
            track.ask(f, 1)


class Command(Case):
    def main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = track.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_a_dry_run_writes_nothing_and_names_every_list(self):
        with mock.patch.object(model_list, "write") as write, hub([]):
            code, out, _ = self.main("LFM3-1.7B", "--dry-run")
        write.assert_not_called()
        self.assertEqual(code, 0)
        for words in ("Galaxy S26: 6 rows", "cloud Android phones: place 2 of", "cloud iPhones: place 2 of", "a Mac's own week: place 2 of"):
            self.assertIn(words, out)

    def test_a_clone_without_the_stored_answers_asks_nothing(self):
        """Without results/answer-check no file has an answer: the command would download them all, and then refuse to write the lists."""
        def git(*words, cwd=None):
            subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.example", *words], check=True, cwd=cwd, capture_output=True)
        with tempfile.TemporaryDirectory() as t:
            full, small = Path(t) / "full", Path(t) / "small"
            for name in ("results/answer-check/2026-01-01/a.json", "results/raw/2026-01-01-a/b.json", "README.md"):
                (full / name).parent.mkdir(parents=True, exist_ok=True)
                (full / name).write_text("{}")
            for words in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "a"]):
                git(*words, cwd=full)
            git("clone", "-q", "--sparse", str(full), str(small))
            git("sparse-checkout", "set", "--no-cone", "/*", "!/results/", cwd=small)
            asks = lambda *_: self.fail("it went on")  # noqa: E731
            with mock.patch.multiple(track, ROOT=small, follow=asks, stop_all=asks):
                for words in (["LFM3-1.7B"], ["LFM3-1.7B", "--dry-run"], ["LFM3-1.7B", "--stop", "why"], []):
                    code, out, err = self.main(*words)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn("the stored answer checks are not in this copy, so every file would be asked anew; ", err)
                    self.assertIn("run `git sparse-checkout add '/results/answer-check/'` first", err)
            git("sparse-checkout", "add", "/results/answer-check/", cwd=small)
            self.assertEqual([p.name for p in small.rglob("*.json")], ["a.json"], "the command it names gets them and no raw record")
            with mock.patch.multiple(track, ROOT=small, stop_all=lambda d, a: 0):
                self.assertEqual(self.main("LFM3-1.7B", "--stop", "why"), (0, "", ""))

    def test_the_name_that_the_lists_show_finds_the_model(self):
        """The weekly lists write "(text only)" behind some names, and a person copies what stands there."""
        d = model_list.load()
        shown = [m for m in d["models"] if model_list.shown(m) != m["name"]]
        self.assertTrue(shown)
        with hub([]) as asked:
            self.assertEqual([track.find(model_list.shown(m), d) for m in shown], [m["base"] for m in shown])
            self.assertEqual([track.find(m["name"], d) for m in shown], [m["base"] for m in shown])
        asked.assert_not_called()

    def test_a_name_nobody_knows_leaves_the_list_alone(self):
        with mock.patch.object(model_list, "write") as write, hub([]):
            code, _, err = self.main("New-1B")
        write.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("New-1B: not taken in. the Hub has no public model named New-1B", err)
        with mock.patch.object(model_list, "write") as write, mock.patch.object(track, "find", side_effect=ConnectionError("HTTP 504")):
            code, out, err = self.main("New-1B")
        write.assert_not_called()
        self.assertEqual((code, out), (1, "nothing was written\n"))
        self.assertIn("New-1B: not taken in. HTTP 504. Run the same command again.", err)
        for error, words in ((track.http.client.IncompleteRead(b""), "IncompleteRead(0 bytes read). Run the same command again."),
                             (TimeoutError("timed out"), "a server gave no answer in time. Run the same command again."),
                             (urllib.error.URLError(TimeoutError("timed out")), "a server gave no answer in time. Run the same command again."),
                             (urllib.error.HTTPError("https://huggingface.co/x", 429, "Too Many Requests", {}, None), "HTTP Error 429: Too Many Requests\n"),
                             (urllib.error.HTTPError("https://huggingface.co/x", 401, "Unauthorized", {}, None), "HTTP Error 401: Unauthorized\n")):
            with mock.patch.object(track, "find", side_effect=error):
                self.assertTrue(self.main("New-1B")[2].endswith(f"New-1B: not taken in. {words}" + "\n" * (not words.endswith("\n"))), words)

    def test_the_answers_before_a_break_are_kept_and_said(self):
        """The first file has answered when the network goes: no list changes, and the command does not say that nothing was written."""
        with tempfile.TemporaryDirectory() as t:
            def follow(*_):
                (Path(t) / "results" / "answer-check" / "2026-01-01").mkdir(parents=True)
                (Path(t) / "results" / "answer-check" / "2026-01-01" / "a.json").write_text("{}")
                raise ConnectionError("HTTP 504")
            with mock.patch.object(track, "ROOT", Path(t)), mock.patch.object(track, "follow", follow), mock.patch.object(model_list, "write") as write:
                code, out, _ = self.main("New-1B")
        write.assert_not_called()
        self.assertEqual((code, out), (1, "no list was changed. The answers of 1 file stay in results/answer-check and are not asked for again\n"))

    def test_a_closed_repository_is_not_called_empty(self):
        """The Hub names the files and does not give them: "found none" would be false."""
        for unread, words in (([], "; the search of the Hub just now found none"),
                              ([{"runtime": "litert-lm", "ref": f"litert-community/New-1B/{n}.litertlm", "error": "HTTPError 401"} for n in "ab"]
                               + [{"runtime": "llama.cpp", "ref": "x/y.gguf", "error": "HTTPError 401"}],
                               "; the Hub has 2 that this command could not read, for example litert-community/New-1B/a.litertlm")):
            m = {**copy.deepcopy(self.m), "base": "example/New-1B", "files": [], "unread": unread}
            args = track.argparse.Namespace(licence_read=None, dry_run=True, no_answers=True, again=False, threads=1)
            with mock.patch.object(model_list, "add", return_value=m), mock.patch.object(track, "find", return_value="example/New-1B"), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                waits = track.follow(self.d, "New-1B", None, {}, args)
            self.assertIn(track.NO_FILE + words, waits)
            self.assertIn("minutes when the Hub is slow", out.getvalue())

    def test_the_place_is_given_and_the_others_move(self):
        kept = []
        with mock.patch.object(model_list, "write", lambda d, known: kept.append(copy.deepcopy(d))), hub([]), \
                mock.patch.object(model_list, "check", return_value=[]), \
                mock.patch.object(track, "too_long", return_value=[]):
            self.assertEqual(self.main("LFM3-1.7B", "--place", "1")[0], 0)
        jobs = [j["model"] for j in model_list.week("android", kept[0])["jobs"]]
        self.assertEqual(jobs[:3], ["lfm3-1.7b", "qwen3.5-0.8b", "gemma-4-e2b-it"])
        # a week that is too long today is no fault of the place, and nobody loses sight of it
        for line in track.too_long(self.d, self.m):
            print(f"NOTE today's schedule waits for {line}", file=sys.stderr)

    def test_a_model_that_a_new_place_moves_out_of_the_cloud_week_is_named(self):
        jobs = model_list.week("android", self.d)["jobs"]
        late, fifth = jobs[7], jobs[4]
        with hub([]):
            _, out, _ = self.main(late["model"], "--place", "3", "--dry-run")
        self.assertRegex(out, f"cloud Android phones: place 3 of .*, and now no longer {fifth['name']}\n")

    def test_a_phone_whose_week_is_full_is_named(self):
        def nights(schedule, key):
            return {"matrices/a.cells": 7, "matrices/late.cells": 8 if key == "s26" else 7}
        with mock.patch.object(model_list, "write"), mock.patch.object(model_list, "check", return_value=[]), hub([]), \
                mock.patch.object(track, "nights", nights):
            code, out, _ = self.main("LFM3-1.7B")
        self.assertEqual((code, out.count("WAITS for a person to shorten the week of")), (1, 1))
        self.assertRegex(out, r"the week of Galaxy S26: .*: late \(")

    def test_the_hours_by_day_count_for_a_week(self):
        schedule = json.loads(model_list.SCHEDULE.read_text())
        self.assertLessEqual(max(track.nights(schedule, "s26").values()), 7)
        with mock.patch.object(track, "hours_by_day", lambda schedule, key: []):
            late = [Path(cells).stem for cells, night in track.nights(schedule, "s26").items() if night > 7]
            (line,) = [x for x in track.too_long(self.d, self.m) if "Galaxy S26" in x]
        self.assertTrue(late)
        self.assertIn(", ".join(late), line)

    def test_a_newer_release_beside_takes_no_night(self):
        schedule, real = json.loads(model_list.SCHEDULE.read_text()), hold_eta.plan_stages

        def beside(*a, **k):
            anchor, *runs = real(*a, **k)
            return [anchor, *(run.with_rows([*run.rows, *(r._replace(label=f"{r.label} beside=b99999", beside="llama.cpp/b99999")
                                                          for r in run.rows if not r.beside)]) for run in runs)]
        plain = track.nights(schedule, "s26")
        with mock.patch.object(hold_eta, "plan_stages", beside):
            self.assertEqual(track.nights(schedule, "s26"), plain)
            with mock.patch.object(dashboard_job, "one_version", return_value=True):      # a list that measures the spread needs both lines
                self.assertGreater(max(track.nights(schedule, "s26").values()), max(plain.values()))

    def test_the_wanted_file(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "wanted.txt"
            with mock.patch.object(track, "WANTED", path), mock.patch.object(track, "ROOT", Path(t)):
                path.write_text("# a remark\n\nLFM3-1.7B place=3  # why\nmaker/New-1B\n")
                self.assertEqual(track.wanted(), [("LFM3-1.7B", 3), ("maker/New-1B", None)])
                path.write_text("LFM3-1.7B\n")
                self.assertEqual(self.main()[:2], (0, "every model of wanted.txt is followed\n"))
                for bad in ("New 1B\n", "New-1B place=0\n", "New-1B place=1 more\n"):
                    path.write_text(bad)
                    with self.assertRaisesRegex(SystemExit, "line 1"):
                        track.wanted()
        track.wanted()   # the checked-in file reads

    def test_a_stopped_model_is_in_no_list_and_the_others_move_up(self):
        kept = []
        jobs = {w: [j["model"] for j in model_list.week(w, self.d)["jobs"]] for w in track.WEEKS}
        with mock.patch.object(model_list, "write", lambda d, known: kept.append(copy.deepcopy(d))), hub([]) as asked, \
                mock.patch.object(model_list, "check", return_value=[]):
            _, out, _ = self.main("LFM3-1.7B", "--stop", "its successor is in the list")
        asked.assert_not_called()
        d = kept[0]
        m = next(m for m in d["models"] if m["id"] == self.m["id"])
        self.assertEqual((m["retired"]["reason"], m["files"]), ("its successor is in the list", self.m["files"]))
        for w, before in jobs.items():
            self.assertEqual([j["model"] for j in model_list.week(w, d)["jobs"]], [x for x in before if x != m["id"]], w)
        self.assertEqual(model_list.validate(d, None), [])
        self.assertEqual({p: track.weekly_lines(d, m, p) for p in model_list.PLATFORMS}, dict.fromkeys(model_list.PLATFORMS, []))
        places = sorted(p["order"] for x in d["models"] if "order" in (p := model_list.week_plan(x)))
        self.assertEqual(places, list(range(1, len(places) + 1)))
        sixth = model_list.week("android", self.d)["jobs"][track.MEASURED]["name"]
        self.assertIn("LFM3-1.7B: LiquidAI/LFM3-1.7B leaves cloud Android phones (place 2), cloud iPhones (place 2), a Mac's own week (place 2), ", out)
        self.assertIn("Galaxy S26 (6 rows)", out)
        self.assertIn("to undo: ./bench track LiquidAI/LFM3-1.7B --again --place 2", out)
        self.assertNotIn("matrices/rungs/", out, "a list that the command writes waits for nobody")
        self.assertIn(f"cloud Android phones: a week now measures {sixth} in its place", out)

    def test_stop_names_the_lists_by_hand_that_still_measure_the_model(self):
        with tempfile.TemporaryDirectory(dir=track.ROOT / "matrices") as t:
            name = (Path(t) / "hand.cells").relative_to(track.ROOT).as_posix()
            text = {f"android litert-lm {self.m['files'][0]['repo']} chat file=x\n": True, "# android litert-lm "
                    f"{self.m['files'][0]['repo']} chat file=x\n": False, "android litert-lm somebody/else chat file=x\n": False}
            for row, named in text.items():
                (track.ROOT / name).write_text(row)
                with mock.patch.object(track.validate_cells, "lists_that_run",
                                       return_value=[name, "matrices/dashboard-tracked-v1-mac.cells"]), mock.patch.object(model_list, "write") as write:
                    code, out, _ = self.main("LFM3-1.7B", "--stop", "why", "--dry-run")
                write.assert_not_called()
                self.assertEqual((code, name in out), (int(named), named), row)
                self.assertNotIn("dashboard-tracked", out, "a list that the command writes waits for nobody")

    def test_a_stopped_model_comes_back_only_by_the_word_again(self):
        self.m["retired"] = {"date": "2026-01-02", "reason": "too slow"}
        with tempfile.TemporaryDirectory() as t, hub([]), \
                mock.patch.object(model_list, "check", return_value=[]), mock.patch.object(model_list, "write") as write, \
                mock.patch.object(track, "WANTED", Path(t) / "wanted.txt"):
            code, _, err = self.main("LFM3-1.7B")
            self.assertEqual(code, 1)
            self.assertIn("left the weekly runs on 2026-01-02: too slow. To follow it again: ./bench track LiquidAI/LFM3-1.7B --again", err)
            code, _, err = self.main("LFM3-1.7B", "--stop", "again")
            self.assertEqual(code, 1)
            self.assertIn("nothing to stop. LiquidAI/LFM3-1.7B left the weekly runs on 2026-01-02", err)
            write.assert_not_called()
            self.main("LFM3-1.7B", "--again", "--place", "1")
            d = write.call_args[0][0]
        m = next(m for m in d["models"] if m["id"] == self.m["id"])
        self.assertNotIn("retired", m)
        self.assertEqual(model_list.week("android", d)["jobs"][0]["model"], m["id"])

    def test_a_stopped_model_comes_back_to_the_runs_it_had(self):
        for weekly in (True, False):
            self.m["weekly_round"] = weekly
            before = copy.deepcopy(self.d)
            kept = []
            with mock.patch.object(model_list, "write", lambda d, known: kept.append(copy.deepcopy(d))), hub([]), \
                    mock.patch.object(model_list, "check", return_value=[]):
                _, out, _ = self.main("LFM3-1.7B", "--stop", "why")
                undo = next(x for x in out.splitlines() if "to undo: ./bench track " in x).split("./bench track ")[1].split()
                stored, self.d = self.d, kept[0]
                self.main(*undo)
                self.d = stored
            self.assertEqual(undo, ["LiquidAI/LFM3-1.7B", "--again", "--place", "2"])
            self.assertEqual(kept[1], before, f"weekly_round {weekly}: the printed line leaves no difference")

    def test_a_change_that_cuts_the_parts_again_says_what_the_week_loses(self):
        words = "The phones' parts were cut again; other rows are now in part "
        with mock.patch.object(model_list, "write"), mock.patch.object(model_list, "check", return_value=[]), hub([]):
            _, out, _ = self.main("LFM3-1.7B", "--stop", "why")
            self.assertIn(words, out)
            self.assertIn("commit after the week's last night", out)
            _, out, _ = self.main("LFM3-1.7B")
            self.assertNotIn(words, out, "a command that moves no row says nothing")
            _, out, _ = self.main("gemma-4-26B-A4B-it", "--stop", "why")
            self.assertNotIn(words, out, "nor does the stop of a model that is too large for the phones")

    def test_the_rows_of_the_list_are_those_the_devices_run(self):
        shown = track.runs_of(self.d)
        for key, dev in self.d["devices"].items():
            name = track.json.loads(model_list.SCHEDULE.read_text())["devices"][key].get("display", key)
            rows = [x for x in model_list.row_lines(model_list.table(self.d, dev["platform"], True)) if " anchor=" not in x
                    and key not in x.partition("exclude-on=")[2].split(":")[0].split(",")]
            self.assertEqual(sum(int(r[name].split()[0]) for r in shown.values() if name in r), len(rows), name)

    def test_a_stopped_model_of_the_wanted_file_stays_out(self):
        self.m["retired"] = {"date": "2026-01-02", "reason": "too slow"}
        with tempfile.TemporaryDirectory() as t, \
                mock.patch.object(track, "WANTED", Path(t) / "wanted.txt"), mock.patch.object(track, "ROOT", Path(t)), hub([]) as asked:
            track.WANTED.write_text("LFM3-1.7B place=1\n")
            code, out, _ = self.main()
        asked.assert_not_called()
        self.assertEqual((code, out), (0, "LFM3-1.7B: stays out. LiquidAI/LFM3-1.7B left the weekly runs on 2026-01-02: too slow\n"
                                          "every other model of wanted.txt is followed\n"))

    def test_the_list_shows_who_is_in_who_left_and_the_versions(self):
        gone = next(m for m in self.d["models"] if m["id"] == "gemma-4-e2b-it")
        gone["retired"] = {"date": "2026-01-02", "reason": "too slow"}
        with mock.patch.object(model_list, "write") as write, hub([]) as asked:
            code, out, _ = self.main("--list")
        write.assert_not_called()
        asked.assert_not_called()
        self.assertEqual(code, 0)
        table = out.split("\n\n")[0].splitlines()
        self.assertRegex(table[2], r"^LiquidAI/LFM3-1.7B +2 +2 +2 +[1-9]\d* rows")
        everywhere = {j["model"] for w in track.WEEKS for j in model_list.week(w, self.d)["jobs"]}
        self.assertGreaterEqual(len(table) - 1, len(everywhere))
        self.assertFalse(any(x.startswith(gone["base"] + " ") for x in table))
        self.assertIn(f"{gone['base']} left the weekly runs on 2026-01-02: too slow", out)
        self.assertRegex(out, r"Versions on the phones: LiteRT-LM v\d\S+, llama.cpp b\d+\.")

    def test_the_change_says_whose_list_a_week_measures(self):
        """A week reads the newest list of the bench's main, so in a clone of somebody else it would leave the model out without a word."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cloud-week.json"
            with mock.patch.object(model_list, "write"), mock.patch.object(model_list, "check", lambda _: []):
                for says, words in (None, "--own-list on"), ({"new_models": True}, "--own-list on"), ({"new_models": False}, "this checkout"):
                    if says is not None:
                        path.write_text(json.dumps(says))
                    for change in (["--place", "2"], ["--stop", "a reason"]):
                        out = self.main(self.m["base"], *change, "--settings", str(path))[1]
                        self.assertIn(words, out.splitlines()[-1], (says, change))

    def test_the_setting_is_written_and_its_undo_gives_the_same_bytes(self):
        text = '{\n  "project": "my-project",\n  "devices": ["m1q-36", "this-mac"],\n  "this-mac": {"hours": 6}\n}\n'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cloud-week.json"
            for before, after in ((text, text), (None, "{}"), ("{}", "{}"), ('{"new_models": true}', "{}"),
                                  (text.replace("{\n", '{\n  "new_models": true,\n', 1), text)):
                path.unlink(missing_ok=True)
                if before is not None:
                    path.write_text(before)
                old = json.loads(before or "{}")
                code, out, _ = self.main("--own-list", "on", "--settings", str(path))
                self.assertEqual((code, json.loads(path.read_text())), (0, {**old, "new_models": False}), before)
                undo = next(x for x in out.splitlines() if "to undo: ./bench track " in x).split("./bench track ")[1].split()
                self.assertEqual(undo, ["--own-list", "off", "--settings", str(path)])
                self.assertIn("nothing to change", self.main("--own-list", "on", "--settings", str(path))[1])
                self.assertEqual(self.main(*undo)[0], 0)
                self.assertEqual("".join(path.read_text().split()), "".join(after.split()), before)
                if before == text:
                    self.assertEqual(path.read_text(), text)
            path.write_text("[1]")
            with self.assertRaises(SystemExit):
                self.main("--own-list", "on", "--settings", str(path))
            self.assertEqual(path.read_text(), "[1]")

    def test_the_setting_is_the_one_a_week_reads(self):
        sys.path.insert(0, str(Path(track.__file__).parent / "cloud_week"))
        import release
        import settings
        self.assertEqual((settings.FILE, settings.DEFAULTS[track.NEWEST]), (track.SETTINGS, True))
        self.assertIn(f"/{track.MAIN}/main/", release.pin_bump.PUBLIC_INDEX)

    def test_words_that_do_not_go_together(self):
        for args in (["--list", "x"], ["--stop", "why"], ["x", "--stop", " "], ["x", "--stop", "why", "--place", "1"], ["--again"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                track.main(args)

    def test_fetch_asks_for_the_files_of_the_phones_rows(self):
        seen = []

        def prefetch(argv):
            seen.append((argv[2], Path(argv[0]).read_text().splitlines()))
            return 0
        with mock.patch.object(track.prefetch_models, "main", prefetch), mock.patch.object(track.sys, "platform", "linux"):
            self.assertEqual(self.main("LFM3-1.7B", "--fetch")[0], 0)
        self.assertEqual([w for w, _ in seen], ["android"])
        self.assertEqual(seen[0][1], track.weekly_lines(self.d, self.m, "android"))


if __name__ == "__main__":
    unittest.main()
