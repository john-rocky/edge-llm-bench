#!/usr/bin/env python3
"""./bench track: which model a name means, which files are asked, what is written. No network, no engine, no model."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check  # noqa: E402
import dashboard_job  # noqa: E402
import hold_eta  # noqa: E402
import model_files  # noqa: E402
import model_list
import newer_files  # noqa: E402
import run_linux_cpu  # noqa: E402
import track  # noqa: E402

PASS = {"cpu": {"result": "pass", "usable": True, "right": 4}}
FAIL = {"cpu": {"result": "fail", "usable": False, "right": 1}}
KNOWN = json.loads(model_files.BITS_FILE.read_text())


def card(repo: str, *bases: str) -> dict:
    return {"id": repo, "tags": [f"base_model:{b}" for b in bases] + [f"base_model:quantized:{b}" for b in bases]}


@contextlib.contextmanager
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
    def pages(path):
        return [m for m in models if f"author={m['id'].split('/')[0]}&" in path and
                any(f"filter={tag}&" in path for tag in m["tags"])]

    with mock.patch.object(track.model_bits, "hub_pages", pages), mock.patch.object(track.model_bits, "hub_json", side_effect=answer) as asked:
        yield asked


FIRST = ("qwen3.5-0.8b", "lfm3-1.7b", "gemma-4-e2b-it", "qwen3-0.6b", "qwen3-1.7b", "minicpm5-2b")


class Case(unittest.TestCase):
    """The checked-in list with these six models in its first places, whoever has a place there today and whoever was stopped."""
    NEWS = staticmethod(lambda m: [])       # the Hub has nothing new, and nobody asks it

    def setUp(self):
        hours = mock.patch.object(track, "hours_by_day", lambda schedule, key: [[6, 7 * 3600, False]] if key == "s26" else [])
        hours.start()       # what this computer has set for itself is no part of a test
        self.addCleanup(hours.stop)
        pins = mock.patch.object(track, "on_record", return_value=0)     # it writes into the checkout: test_model_files_ahead.py
        self.on_record = pins.start()
        self.addCleanup(pins.stop)
        quiet = mock.patch.object(track, "new_on_hub", self.NEWS)
        quiet.start()
        self.addCleanup(quiet.stop)
        self.d = model_list.load()      # with one file a model and platform: a newer one beside it has rows of its own
        self.d["models"] = [{k: v for k, v in newer_files.before(m).items() if k != "first_run"} for m in self.d["models"]]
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

    def test_a_model_with_its_own_conversion_keeps_its_name(self):
        base = "made-up/Nano-360M"      # a real one can be followed one day
        typed, repo = base + "-Instruct", "litert-community/Nano-360M-Instruct"
        with hub([card(typed, base), card(repo, typed)]), mock.patch.object(model_files, "listing", return_value={"model.litertlm": {}}) as files:
            self.assertEqual(track.find(typed, self.d), typed)
            files.assert_called_once_with(repo)
            files.return_value = {"README.md": {}}
            self.assertEqual(track.find(typed, self.d), base)
        with hub([card(typed, base), card(repo, base)]):
            self.assertEqual(track.find(typed, self.d), base)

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
        with tempfile.TemporaryDirectory() as t, mock.patch.multiple(track, WORK=Path(t), SPARE_BYTES=-1 << 60), \
                mock.patch.object(track, "download", lambda f, folder: folder / "x"), \
                mock.patch.object(track, "engine", lambda runtime, folder: ([sys.executable, "-c", "raise OSError('no engine')"], dict(os.environ), [])), \
                self.assertRaisesRegex(track.Stop, "did not run: OSError: no engine"):
            track.ask(f, 1)


class Processors(Case):
    """A repository with X_int8 and X_int8_gpu: which one runs where, and what is said when none does."""
    CARD = "| `New_int8.litertlm` | int8 weights |\n| `New_int8_gpu.litertlm` | the same int8 weights, made for GPUs |\n"

    def setUp(self):
        super().setUp()
        one = {r: next(f for f in self.m["files"] if (f["runtime"], f["set"]) == (r, "w8")) for r in model_files.RUNTIMES}
        self.plain = {**one["litert-lm"], "file": "New_int8.litertlm", "answers": PASS}
        self.made = {**self.plain, "file": "New_int8_gpu.litertlm", "sha256": "1" * 64}
        self.llama, self.mlx = {**one["llama.cpp"], "answers": PASS}, {**one["mlx-swift"], "answers": PASS}
        self.m["files"] = [self.plain, self.made, self.llama, self.mlx]
        for key in ("follow", "choose", "beside", "rows_in", "cloud_sets"):
            self.m.pop(key, None)
        self.m.update(skip={}, week=1, params_b=0.3)        # small enough for a CPU row on an iPhone
        for change in (mock.patch.object(model_list, "broken_contents", lambda m: set()),
                       mock.patch.object(track.model_bits, "open_hub", lambda url: io.BytesIO(self.CARD.encode()))):
            change.start()
            self.addCleanup(change.stop)

    def week(self, where: str) -> dict:
        return model_list.week(where, {**self.d, "models": [self.m]})

    def table(self, where: str) -> list[str]:
        return model_list.platform_rows({**self.d, "models": [self.m]}, where)[0]

    def files(self, where: str) -> dict[str, set[str]]:
        """{processor: the LiteRT-LM files of the model's rows} of the table and the week of one kind of device."""
        rows = model_list.row_lines("\n".join(self.table(where))) + [x for j in self.week(where)["jobs"] for x in j["rows"]]
        out: dict[str, set[str]] = {}
        for x in rows:
            track.validate_cells.parse_line(x)
            if " litert-lm " in x and " exclude=" not in x:
                out.setdefault("cpu" if "backend=cpu" in x else "gpu", set()).add("gpu" if "New_int8_gpu" in x else "plain")
        return out

    EVERYWHERE = {"android": {"cpu": {"plain"}, "gpu": {"gpu"}}, "ios": {"cpu": {"plain"}, "gpu": {"gpu"}}, "mac": {"gpu": {"gpu"}}}

    def test_each_processor_runs_its_own_file(self):
        self.assertEqual({p: self.files(p) for p in self.EVERYWHERE}, {p: dict.fromkeys(x, {"plain"}) for p, x in self.EVERYWHERE.items()},
                         "without a word of the trial nothing changes")
        self.m["by_processor"] = track.gpu_files(self.m, KNOWN)
        self.assertEqual({p: self.files(p) for p in self.EVERYWHERE}, self.EVERYWHERE)
        self.assertNotIn("bits", self.m["by_processor"][0])
        self.m["by_processor"].append({"set": "w8", "runtime": "litert-lm", "on": "cpu", "ref": model_list.ref_of(self.made), "why": "the faster one"})
        self.assertEqual(self.files("android"), {"cpu": {"gpu"}, "gpu": {"gpu"}})
        self.assertEqual(model_list.by_processor_errors(self.m), [])

    def test_a_file_for_gpus_with_padding_runs_with_the_bits_of_its_card(self):
        self.made["set"] = None
        self.m["by_processor"] = track.gpu_files(self.m, KNOWN)
        self.assertEqual(self.m["by_processor"][0]["bits"], "8 bits (bits read from the card; counted in the file: not read)")
        self.assertEqual({p: self.files(p) for p in self.EVERYWHERE}, self.EVERYWHERE)
        self.assertEqual(model_list.by_processor_errors(self.m), [])
        words = f"LiteRT-LM on the GPU runs {model_list.ref_of(self.made)}: made for GPUs by its name, beside New_int8.litertlm; 8 bits (bits read from the card; "
        for where in self.EVERYWHERE:
            self.assertIn(words, "\n".join(self.table(where)))
            self.assertIn(words, self.week(where)["jobs"][0]["note"])
        for text, bits in (("no such line", ("8", "bits read from the file's name")), ("| `New_int8_gpu.litertlm` | wi4 beside `New_int8.litertlm` |", ("4", "bits read from the card"))):
            self.CARD = text
            self.assertEqual(track.told_bits(self.made), bits)

    def test_a_file_for_gpus_with_other_bits_meets_the_rivals_files_of_those_bits(self):
        known = json.loads(model_files.BITS_FILE.read_text())
        mine = model_files.describe(known[self.plain["sha256"]])
        self.made.update(set="w4", sha256=next(k for k, v in known.items() if v["format"] == "litertlm" and not {"mixed", mine} & {model_files.describe(v)}
                                               and "mixed" not in model_files.describe(v)))
        four = {**self.llama, "file": "New-Q4_0.gguf", "set": "w4", "sha256": "2" * 64}
        self.m["files"].append(four)
        self.m["week"] = {"order": 1, "set": dict.fromkeys(model_list.WEEK, "w8")}
        self.m["by_processor"] = track.gpu_files(self.m, KNOWN)
        self.assertEqual(self.m["by_processor"][0]["bits"], f"other bits: {model_files.describe(known[self.made['sha256']])} against {mine}")
        self.assertEqual({p: self.files(p) for p in self.EVERYWHERE}, self.EVERYWHERE)
        llama = [x for x in self.week("android")["jobs"][0]["rows"] if " llama.cpp " in x]
        self.assertEqual([("backend=gpu" in x, "file=New-Q4_0.gguf" in x) for x in llama], [(False, False), (True, True)], "the CPU keeps the set's own bits")
        self.assertTrue(any("New-Q4_0" in x for x in self.week("ios")["jobs"][0]["rows"]))
        self.assertIn(model_list.ref_of(four), {model_list.ref_of(f) for f in self.week("ios")["jobs"][0]["files"]})
        self.m["files"].append({**self.mlx, "repo": self.mlx["repo"] + "-4", "set": "w4", "sha256": "3" * 64})
        self.assertIn(" w8: no rows, LiteRT-LM on the GPU: New_int8_gpu.litertlm, the file for GPUs, runs among the rows of w4", "\n".join(self.table("mac")))
        rows = model_list.row_lines("\n".join(self.table("mac")))
        self.assertEqual(len(rows), len(set(rows)), "no row stands there twice")

    def test_a_file_for_gpus_that_fails_does_not_bring_the_plain_one_back(self):
        self.m["by_processor"] = track.gpu_files(self.m, KNOWN)
        self.made["answers"] = FAIL
        self.assertEqual(self.files("android"), {"cpu": {"plain"}})
        self.assertEqual(self.files("ios"), {"cpu": {"plain"}})
        why = "New_int8_gpu.litertlm, the file for GPUs, did not pass the answer check"
        self.assertEqual(model_list.no_gpu_row(self.m, "w8"), why)
        self.assertTrue(any(x.startswith("android litert-lm ") and " backend=gpu exclude=New-int8-gpu-litertlm-the-file-for-GPUs-did-not-pass-" in x
                            for x in self.week("android")["jobs"][0]["rows"]))
        self.assertEqual([x["reason"] for x in self.week("mac")["not_yet"]], [f"LiteRT-LM on the GPU: {why}"], "a Mac runs the GPU alone")
        self.assertIn(f" w8: no rows, LiteRT-LM on the GPU: {why}", "\n".join(self.table("mac")))

    def test_a_file_for_the_web_is_not_for_a_phones_gpu(self):
        self.CARD = "  * Web on LiteRT-LM uses a [specially optimized model](https://huggingface.co/o/r/blob/main/New_int8_gpu.litertlm) for Web\n"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(track.gpu_files(self.m, KNOWN), [])
        self.assertEqual(out.getvalue(), "  New_int8_gpu.litertlm: a file for the web by its card, so the GPU rows keep the plain one\n")
        self.CARD = "| `New_int8_gpu.litertlm` | for the GPU of a phone or a Mac (WebGPU) | see https://example.org/web/New |\n"
        self.assertEqual(len(track.gpu_files(self.m, KNOWN)), 1)

    def test_a_card_that_does_not_come_ends_the_command(self):
        """A repository without a card says nothing about its files. A card that the network kept back must not pass for one that says nothing."""
        def answer(error):
            return mock.patch.object(track.model_bits, "open_hub", side_effect=error)
        with answer(urllib.error.HTTPError("u", 404, "Not Found", None, None)):
            self.assertEqual(track.on_card(self.made), [])
        for error in (urllib.error.HTTPError("u", 503, "Busy", None, None), urllib.error.URLError("no network"), TimeoutError()):
            with answer(error), self.assertRaises(OSError):
                track.gpu_files(self.m, KNOWN)

    def test_a_mac_keeps_the_form_made_for_its_engine(self):
        """GPU_FORM: X_int8_v0200 was seen to load on a Mac, and the card names it for the GPU there. A phone runs X_int8_gpu."""
        self.m["files"].append({**self.plain, "file": "New_int8_v0200.litertlm", "sha256": "5" * 64})
        self.m["by_processor"] = track.gpu_files(self.m, KNOWN)
        runs = lambda where: model_list.week_files(self.d, self.m, where)[1].get(("litert-lm", "gpu"), {}).get("file")  # noqa: E731
        self.assertEqual([runs(x) for x in ("mac", "android", "ios")], ["New_int8_v0200.litertlm", "New_int8_gpu.litertlm", "New_int8_gpu.litertlm"])
        self.assertIn("New_int8_v0200", "\n".join(model_list.row_lines("\n".join(self.table("mac")))))
        self.made["answers"] = FAIL
        self.assertEqual([runs(x) for x in ("mac", "android", "ios")], ["New_int8_v0200.litertlm", None, None])
        self.assertIn("New_int8_v0200", "\n".join(model_list.row_lines("\n".join(self.table("mac")))))

    def test_the_name_says_which_file_is_for_gpus(self):
        for name, plain, fits in (("a_int8_gpu", "a_int8", True), ("a-gpu", "a", True), ("a_GPU", "a_cpu", True), ("a_int4_gpu", "a_int8", True),
                                  ("a_int8_gpu_ekv2048", "a_int8_ekv2048", True), ("a_int8_gpu_opt", "a_int8", True),
                                  ("a_int8_gpu_composite_v0200", "a_int8", False), ("a", "a_int8", False)):
            self.made["file"], self.plain["file"] = f"{name}.litertlm", f"{plain}.litertlm"
            self.assertEqual(model_list.file_for_gpus(self.m, self.plain) is self.made, fits, name)
            if fits:
                self.assertIsNone(model_list.file_for_gpus(self.m, self.made), "it is itself the one")

    def test_a_file_for_gpus_without_a_twin_stands_for_the_plain_one(self):
        """X_int8 and X_int4_gpu: a GPU runs the second. When its answers cannot be used the plain one stays, for nobody said that GPUs do not
        take it. Where X_int4 is there too, X_int4_gpu is that one's."""
        self.made.update(file="New_int4_gpu.litertlm", set=None)
        self.m["by_processor"] = track.gpu_files(self.m, KNOWN)
        self.assertEqual([(x["ref"], x["bits"]) for x in self.m["by_processor"]],
                         [(model_list.ref_of(self.made), "4 bits against " + model_files.describe(json.loads(model_files.BITS_FILE.read_text())[self.plain["sha256"]])
                           + " (bits read from the file's name; counted in the file: not read)")])
        runs = lambda: {f["file"] for (r, b), f in model_list.week_files(self.d, self.m, "android")[1].items() if (r, b) == ("litert-lm", "gpu")}  # noqa: E731
        self.assertEqual(runs(), {"New_int4_gpu.litertlm"})
        self.made["answers"] = FAIL
        self.assertEqual((runs(), model_list.no_gpu_row(self.m, "w8")), ({"New_int8.litertlm"}, ""))
        self.m["files"].append({**self.plain, "file": "New_int4.litertlm", "set": "w4", "sha256": "4" * 64})
        self.assertIsNone(model_list.file_for_gpus(self.m, self.plain))

    def timed(self, plain, made, wrong: str = "", busy: tuple = (), beside: tuple = (), only=None, breaks: str = "", quiet: float = 1200, slips: bool = False) -> tuple[list[dict], list[str]]:
        """faster_files() where the plain file was asked and the other one was not yet; plain, made: tokens a second in the two rounds, or one number for
        both. busy: the starts, from 1, before which the machine does not become quiet; beside: those that another program runs beside."""
        rates = {"New_int8.litertlm": plain, "New_int8_gpu.litertlm": made}
        self.asked, self.gates, kept = [], [], set()

        with tempfile.TemporaryDirectory() as t:
            def record(f, rate, out=Path(t), wrong=wrong) -> None:
                texts = ["Paris.", "50" if f["file"] == wrong else "42", "Tuesday", "H2O"]
                r = {"ref": model_list.ref_of(f), "runtime": "litert-lm", "answers": [{"question": q, "text": x, "tokens": 6, "seconds": 6 / rate if rate else 0, "hit_the_limit": False}
                                                         for (q, _), x in zip(answer_check.QUESTIONS, texts)]}
                path = out / f"{len(kept)}.json"
                path.write_text(json.dumps(r))
                kept.add(path)
                f["answers"] = {"cpu": {"result": answer_check.verdict(r), "right": answer_check.right(r), "usable": answer_check.usable(r), "record": str(path)}}

            def ask(f, threads, longest):        # the answer check itself, whose times choose nothing
                self.assertEqual(longest, track.LONGEST)
                if breaks == "all":
                    raise track.Stop("no room")
                record(f, 1000 if f is self.made else 1)
                return "pass"

            def answer(f, path, start, threads, out, longest):
                self.assertEqual(longest, track.LONGEST)
                if f["file"] == breaks:
                    raise track.Stop("the answer check did not run in /home/somebody")
                its, before = rates[f["file"]], sum(x == f["file"] for x in self.asked)
                if its is None:
                    return "pass"      # and left no record
                self.asked.append(f["file"])
                kept_before = f["answers"]
                record(f, its if isinstance(its, (int, float)) else its[before], out, "New_int8.litertlm" if before and slips else wrong)
                f["answers"] = kept_before
                return "pass"

            def gate(max_wait, cores, first):
                self.gates.append((max_wait, cores, first))
                if len(self.gates) in busy:
                    raise ValueError("the machine stayed busy")
            record(self.plain, 1)
            self.made["answers"] = {}
            with mock.patch.dict(track.QUIET, left=quiet), mock.patch.multiple(track, ask=ask, answer=answer, refresh=lambda d: None, WORK=Path(t), usage=lambda: (0, 0, 0),
                                     others_share=lambda n, _: self.assertEqual(n, 4) or 2 if len(self.gates) in beside else 0, download=lambda f, folder: folder, engine=lambda *_: ([], {}, [])), \
                    mock.patch.object(track.program_names, "log_beside"), \
                    mock.patch.object(run_linux_cpu, "gate", gate), contextlib.redirect_stdout(io.StringIO()) as said:
                out = track.faster_files(self.m, 8, KNOWN, only)
            self.said = said.getvalue()
        return out

    def test_of_two_files_at_the_same_bits_the_faster_one_runs_on_the_cpu(self):
        plain, made = (model_list.ref_of(f) for f in (self.plain, self.made))
        none = "no other file is faster by a difference that counts"
        for rates, takes, why in (((10, 90), made, "the faster one in the answer check"), ((90, 10), plain, none), ((10, 11), plain, none), ((11.5, 13.8), made, "the faster one in the answer check")):
            (one,), waits = self.timed(*rates)
            self.assertEqual((one["ref"], one["on"], one["why"], one["speeds"], waits),
                             (takes, "cpu", why, {plain: [rates[0]] * 2, made: [rates[1]] * 2}, []))
            self.assertEqual(self.asked, ["New_int8.litertlm", "New_int8_gpu.litertlm", "New_int8_gpu.litertlm", "New_int8.litertlm"],
                             "both anew, the other way round; llama.cpp has one file, so nothing of it is asked")
        self.assertEqual([(cores, first) for _, cores, first in self.gates], [(4, True), (4, False), (4, False), (4, False)], "LiteRT-LM runs its own four threads, whatever the command names")
        self.assertEqual(track.in_rounds({plain: [10, 11], made: [90, 91]}), "tokens a second here, each file asked anew, in this order: "
                         f"round 1: {plain} 10, {made} 90; round 2: {made} 91, {plain} 11")
        self.made["set"] = None         # padding keeps it out of the set, and its card says the same bits
        (one,), _ = self.timed(10, 90)
        self.assertEqual((one["ref"], one["bits"][:7]), (made, "8 bits "))
        self.m["by_processor"] = [one]
        self.assertEqual(model_list.by_processor_errors(self.m), [])
        self.made["answers"] = self.plain["answers"] = PASS
        self.assertEqual(self.files("android")["cpu"], {"gpu"})
        out, (words,) = self.timed(10, 90, "New_int8_gpu.litertlm")
        self.assertEqual(out, [])
        self.assertIn("a person to say which file runs on a CPU", words)
        for rate in (10, 90):
            (one,), waits = self.timed(10, rate, "New_int8.litertlm")
            self.assertEqual((one["ref"], waits), (made, []), "the one with every answer right goes first, and nobody has to say so")

    def test_without_two_quiet_rounds_that_agree_the_first_file_stays(self):
        plain, made = (model_list.ref_of(f) for f in (self.plain, self.made))
        for rates, more, why, speeds in (
                ((10, 90), {"busy": (1,)}, track.BUSY, {plain: [], made: []}),
                ((10, 90), {"busy": (4,)}, track.BUSY, {plain: [10], made: [90, 90]}),
                (((10, 95), (90, 90)), {}, f"the two rounds of {plain} are too far apart", {plain: [10, 95], made: [90, 90]}),
                (((10, 11), (12.5, 12)), {}, "only one of the two rounds shows a difference that counts", {plain: [10, 11], made: [12.5, 12]}),
                ((0, 0), {}, f"{plain} gave no speed in round 1", {plain: [], made: []}),
                ((10, 90), {"breaks": "New_int8_gpu.litertlm"}, "it broke off", {plain: [10], made: []}),
                ((10, None), {}, "it broke off", {plain: [10], made: []}),
                ((10, 90), {"slips": True}, f"{plain} had every answer right before, and not in round 2", {plain: [10], made: [90, 90]})):
            with self.subTest(why=why):
                (one,), waits = self.timed(*rates, **more)
                self.assertEqual((one["ref"], one["why"], one["speeds"], waits), (plain, "not compared: " + why, speeds, []))
                self.m["by_processor"] = [one]
                self.assertEqual((track.not_compared(self.m), model_list.by_processor_errors(self.m)), ({("w8", "litert-lm")}, []))
                del self.m["by_processor"]
        (one,), _ = self.timed((12, 14.4), 90)
        self.assertEqual(one["ref"], made, "two rounds of one file may differ by as much as the line, not more")
        (one,), _ = self.timed(10, (500, 90, 90), beside=(2,))
        self.assertEqual((one["ref"], one["speeds"], len(self.asked)), (made, {plain: [10, 10], made: [90, 90]}, 5), "a start beside another program is made again")
        self.assertEqual(self.said.count("not counted, other programs used the processor beside it"), 1)
        (one,), _ = self.timed(10, 90, beside=(1, 2, 3), quiet=0)
        self.assertEqual((one["why"], len(self.asked)), ("not compared: the machine was busy", 1), "it does not go on for ever")
        (one,), _ = self.timed(10, 90, quiet=-5)
        self.assertEqual((one["ref"], self.gates[0][0]), (made, 0), "a quiet machine needs no wait")
        with mock.patch.object(track, "SPARE_BYTES", 1e18):
            (one,), _ = self.timed(10, 90)
        self.assertEqual((one["why"], self.asked), ("not compared: the disk has no room for the files side by side", []))
        self.assertEqual(self.timed(10, 90, only={("w4", "litert-lm")}), ([], []))
        (one,), _ = self.timed(10, 90, breaks="all")
        self.assertEqual((one["ref"], one["why"], self.asked), (plain, "not compared: it broke off", []), "one file more does not keep the model out")
        self.m["by_processor"] = [one]
        self.assertEqual(model_list.by_processor_errors(self.m), [])
        del self.m["by_processor"]
        twin = {**self.plain, "file": "New2_int8.litertlm", "sha256": "2" * 64}
        self.assertEqual([track.model_list.ref_of(track.judged([self.plain, self.made, twin], {plain: [10, 10], made: [11, 11], model_list.ref_of(twin): x})[0]) for x in ([13, 14], [13, 11])],
                         [model_list.ref_of(twin), plain])
        self.assertIsNone(answer_check.speed({"answers": [{"text": "Paris."}] * 4}), "a record from before the times")

    def test_what_other_programs_use(self):
        """4 threads: a quiet machine gives others 0.4 cores. In 10 s the machine was busy for 42 s, the engine for 40, then for 30."""
        for own, share in ((40, 0.5), (30, 3.0)):
            with mock.patch.object(track, "usage", lambda: (110, 542, 200 + own)):
                self.assertAlmostEqual(track.others_share(4, (100, 500, 200)), share)
        with mock.patch.object(run_linux_cpu, "busy_ticks", lambda: 7 * os.sysconf("SC_CLK_TCK")):
            before = track.usage()
            subprocess.run([sys.executable, "-c", "import time\nwhile time.process_time() < 0.5: pass"], check=True)
            after = track.usage()
        self.assertEqual(before[1], 7)
        self.assertGreater(after[2] - before[2], 0.45, "the time of a program that this one started counts as its own")

    def test_a_check_that_takes_too_long_ends_with_its_engine(self):
        with tempfile.TemporaryDirectory() as t:
            mark, code = Path(t) / "alive", "import subprocess, sys, time; subprocess.Popen(['sh', '-c', 'sleep 2; echo > ' + sys.argv[0]]); time.sleep(60)"
            code = code.replace("sys.argv[0]", repr(str(mark)))
            with self.assertRaises(subprocess.TimeoutExpired):
                track.answer(self.plain, Path(t), ([sys.executable, "-c", code], dict(os.environ), []), 1, Path(t), 1)
            time.sleep(2)
            self.assertFalse(mark.exists())

    def test_a_later_run_compares_what_was_not_compared(self):
        ref = model_list.ref_of(self.plain)
        entry = lambda on, runtime, why: {"set": "w8", "runtime": runtime, "on": on, "ref": ref, "why": why, "speeds": {}, "machine": "x"}  # noqa: E731
        kept = [entry("gpu", "litert-lm", "made for GPUs"), entry("cpu", "llama.cpp", "the faster one in the answer check")]
        for f in self.m["files"]:
            f["answers"] = PASS
        for other in self.d["models"]:      # one whose comparison broke off is looked at too
            other["by_processor"] = [x for x in other.get("by_processor") or [] if not x["why"].startswith(track.NOT_COMPARED)]
        now = entry("cpu", "litert-lm", "the faster one in the answer check")
        for system, words, looks in (("Linux", [], True), ("Linux", ["LFM3-1.7B"], True), ("Linux", ["--no-answers", "LFM3-1.7B"], False),
                                     ("Darwin", ["LFM3-1.7B"], False), ("Darwin", [], False)):
            self.m["by_processor"] = [*kept, entry("cpu", "litert-lm", "not compared: the machine was busy")]
            before, look, written = copy.deepcopy(self.m["by_processor"]), mock.Mock(return_value=([now], [])), []
            with self.subTest(system=system, words=words), mock.patch.object(track.platform, "system", return_value=system), hub([]), \
                    mock.patch.object(track.platform, "machine", return_value="x86_64"), mock.patch.multiple(track, wanted=lambda: [], new_on_hub=lambda m: [],
                        faster_files=look, refresh=lambda d: None, files_to_ask=lambda d, m: [], about=lambda d, name: ([], ""), standing=lambda *_: ([], "")), \
                    mock.patch.object(model_list, "load", lambda: self.d), mock.patch.object(model_list, "write", lambda d, known: written.append(1)), \
                    mock.patch.object(model_list, "validate", return_value=[]), mock.patch.object(model_list, "check", return_value=[]), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                track.main(words)
                self.assertEqual([x.args[3] for x in look.call_args_list], [{("w8", "litert-lm")}] * looks)
                self.assertEqual(self.m["by_processor"], [*kept, now] if looks else before)
                self.assertEqual(bool(written), bool(looks or words), "a Mac does not write the lists for a comparison it cannot make")

    def test_a_new_model_gets_both_and_a_listed_one_keeps_its_rows(self):
        args = track.argparse.Namespace(licence_read=None, dry_run=False, no_answers=False, again=False, threads=1)
        timed = {"set": "w8", "runtime": "litert-lm", "on": "cpu", "ref": model_list.ref_of(self.made), "why": "the faster one", "speeds": {}, "machine": "x"}
        # a start that was cut off: its answers are on the disk, and the list does not have them
        read = lambda d: [f.update(answers=PASS) for f in self.m["files"]]  # noqa: E731
        for asked_before, refresh, new, on in ((False, lambda d: None, False, ["gpu", "cpu"]), (True, lambda d: None, False, None),
                                               (False, read, False, ["gpu", "cpu"]), (True, read, True, ["gpu", "cpu"])):
            self.m.pop("by_processor", None)
            for f in self.m["files"]:
                f["answers"] = PASS if asked_before else {}
            d = {**self.d, "models": [m for m in self.d["models"] if not new or m is not self.m]}
            with mock.patch.object(model_list, "add", lambda *_, **__: self.m), mock.patch.object(model_list, "litert_cards", lambda _: {}), \
                    mock.patch.object(track, "find", return_value=self.m["base"]), mock.patch.multiple(track, refresh=refresh, ask_all=lambda d, m, threads: [f.update(answers=PASS) for f in m["files"]],
                                     faster_files=lambda m, threads, known, only: ([dict(timed)], [])), hub([]), \
                    mock.patch.object(track.platform, "system", lambda: "Linux"), mock.patch.object(track.platform, "machine", lambda: "x86_64"), \
                    contextlib.redirect_stdout(io.StringIO()):
                track.follow(d, "LFM3-1.7B", None, {}, args)
            self.assertEqual([x["on"] for x in self.m["by_processor"]] if "by_processor" in self.m else None, on)


class NewerFiles(Case):
    """A listed model whose repository has something that the list does not."""
    NEWS = staticmethod(track.new_on_hub)

    def look(self, change, add=lambda *a, **k: None) -> tuple[list[str], str, int]:
        lm = [f for f in self.m["files"] if f["runtime"] == "litert-lm"]
        there: dict = {}
        for f in lm:
            there.setdefault(f["repo"], {})[f["file"]] = {"size": f["bytes"], "sha256": f["sha256"]}
        change(there[lm[0]["repo"]], lm[0]["file"])
        with mock.patch.object(model_files, "listing", lambda repo: there.get(repo, {})), mock.patch.object(model_list, "add", side_effect=add) as read, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            news = track.new_on_hub(self.m)
            track.look_again(self.d, self.m, {})
        return news, out.getvalue(), read.call_count

    def test_only_a_new_file_makes_it_read_the_model_again(self):
        ref = model_list.ref_of(next(f for f in self.m["files"] if f["runtime"] == "litert-lm"))
        repo = ref.rsplit("/", 1)[0]
        for change, news in ((lambda t, name: None, []),
                             (lambda t, name: t.update({"README.md": {"size": 1, "sha256": None}, "copy.litertlm": t[name]}), []),
                             (lambda t, name: t.update({"New.litertlm": {"size": 1, "sha256": "9" * 64}}), [f"{repo}/New.litertlm is new"]),
                             (lambda t, name: t.update({name: {"size": 1, "sha256": "9" * 64}}), [f"{ref} has other content now"])):
            got, said, reads = self.look(change)
            self.assertEqual((got, reads), (news, len(news)))
            self.assertEqual(said, f"  since the list last read the Hub: {news[0]}. Reading its files anew, minutes when the Hub is slow\n" if news else "")

    def test_a_new_file_for_gpus_waits_for_a_word(self):
        self.m["files"] = [f for f in self.m["files"] if not model_list.says_gpu(f)]
        plain = next(f for f in self.m["files"] if f["runtime"] == "litert-lm" and f["set"])
        made = {**plain, "file": plain["file"].replace(".litertlm", "_gpu.litertlm"), "sha256": "9" * 64, "answers": {}}
        before = track.weekly_lines(self.d, self.m, "android")
        _, said, _ = self.look(lambda t, name: t.update({made["file"]: {"size": 1, "sha256": "9" * 64}}), lambda *a, **k: self.m["files"].append(made))
        self.assertIn(f"  {model_list.ref_of(made)} is made for GPUs by its name. The GPU rows keep the file they have until a person names this one", said)
        self.assertEqual(track.weekly_lines(self.d, self.m, "android"), before)

    def test_a_computer_that_asks_no_file_changes_no_row(self):
        """New content under an old name has no answers, and a row waits for them: read anew on a Mac, the model lost rows by a mere question."""
        lm = [f for f in self.m["files"] if f["runtime"] == "litert-lm"]
        there: dict = {}
        for f in lm:
            there.setdefault(f["repo"], {})[f["file"]] = {"size": 1, "sha256": "9" * 64}
        for system, *words in (("Darwin",), ("Linux", "--dry-run"), ("Linux", "--no-answers"), ("Linux",)):
            read = mock.Mock(side_effect=track.Stop("read anew"))
            with self.subTest(system=system, words=words), mock.patch.object(track.platform, "system", return_value=system), hub([]), \
                    mock.patch.object(track.platform, "machine", return_value="x86_64"), mock.patch.object(model_list, "add", read), \
                    mock.patch.object(model_files, "listing", lambda repo: there.get(repo, {})), mock.patch.object(model_list, "write"), \
                    mock.patch.object(model_list, "check", return_value=[]), contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                track.main(["LFM3-1.7B", *words])
            asks = system == "Linux" and not words
            self.assertEqual((read.call_count, "The rows keep their files; ./bench track LiquidAI/LFM3-1.7B on a Linux x86-64 computer" in out.getvalue()),
                             (int(asks), not asks))

    def test_a_hub_that_gives_no_answer_stops_nothing(self):
        with mock.patch.object(model_files, "listing", side_effect=urllib.error.URLError("no network")), contextlib.redirect_stdout(io.StringIO()) as out:
            track.look_again(self.d, self.m, {})
        self.assertEqual(out.getvalue(), "  the Hub gave no answer, so nobody looked for newer files of it\n")


class Measured(Case):
    """A person asks first: is this model, or this very file, measured?"""
    def about(self, name: str, *cards: dict) -> tuple[list[str], str]:
        with hub([*cards, *(card(f["repo"], m["base"]) for m in self.d["models"] for f in m["files"])]):
            return track.about(self.d, name)

    def test_every_generated_row_runs_a_file_of_its_model(self):
        ids = track.ids_of(self.d)
        for m in self.d["models"]:
            files = {track.key_of(f) for f in track.files_of(m)}
            for where in model_list.PLATFORMS:
                for line in model_list.row_lines("\n".join(model_list.platform_rows({**self.d, "models": [m]}, where)[0])):
                    x = line.split()
                    self.assertIn(track.file_run(ids, x[2], next((w[5:] for w in x if w.startswith("file=")), "")), files, line)

    def test_a_file_is_answered_first_by_every_way_to_name_it_also_where_a_person_wrote_its_rows(self):
        """unsloth's Q4_K_M: its rows stand in lists written by hand, on Android by the file's name, elsewhere by the app's id. The model list can have
        the file or not. Where it does, the answer also says which content it knows."""
        repo, file = "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf"
        text = "\n".join((track.ROOT / x).read_text() for x in track.validate_cells.lists_that_run(model_list.SCHEDULE, track.ROOT)) + "\n"
        rows = [x for x in text.splitlines() if not x.startswith("#") and (f" {repo} " in x and f"file={file}" in x or f" {repo}/Q4_K_M " in x)]
        self.assertTrue(rows)
        model = next(m for m in self.d["models"] if m["base"] == "Qwen/Qwen3-0.6B")
        others = [f for f in model["files"] if (f["repo"], f["file"]) != (repo, file)]
        listed = dict(runtime="llama.cpp", repo=repo, file=file, revision="", sha256="ac2d97712095" + "0" * 52, shards=1, bytes=396705472, set=None)
        names = f"{repo}/{file}", f"https://huggingface.co/{repo}/blob/main/{file}?download=true", f"huggingface.co/{repo}/resolve/main/{file}"
        for files, content, name in [(files, content, name) for files, content in ((others, ""), ([*others, listed], " (sha256 ac2d97712095)")) for name in names]:
            model["files"] = files
            said, without = self.about(name, card(repo, "Qwen/Qwen3-0.6B"))
            self.assertEqual((said[0], without), (f"{repo}/{file}{content}", ""))
            self.assertRegex(said[1], r"^  stored: [\d,]+ runs, newest 20\d\d-\d\d-\d\d, on .*Galaxy S26")
            self.assertTrue(said[2].startswith(f"  planned: {len(rows)} rows (Android phones "), said[2])
            self.assertEqual(said[3], "Qwen3-0.6B, every file")
            self.assertTrue(all(x.startswith("    ") and " row" in x for x in said[6:]) and any(repo in x for x in said[6:]), said)
        # an MLX folder of a base that the list does not have, and a folder of ONNX files whose publisher is nobody the list reads
        optiq, onnx = "mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit", "onnx-community/Qwen3-0.6B-ONNX"
        for name, base in ((optiq, "google/gemma-4-E2B-it-qat-q4_0-unquantized"), (onnx, "Qwen/Qwen3-0.6B"),
                           (onnx + "/onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128/model.onnx", "Qwen/Qwen3-0.6B")):
            said, without = self.about(name, card("/".join(name.split("/")[:2]), base))
            self.assertRegex("\n".join(said[:3]), rf"^{track.re.escape(name)}\n  stored: \d+ runs, .*\n  planned: \d+ rows ", "it has runs and rows")
            self.assertRegex(said[4], r"^  stored: [\d,]+ runs", "and they are its model's")
            self.assertEqual(without, "")

    def test_a_model_gets_three_lines_and_no_file(self):
        for name in ("LFM3-1.7B", self.m["base"], f"https://huggingface.co/{self.m['base']}"):
            said, without = self.about(name)
            self.assertEqual((said[0], len(said), without), (self.m["name"], 3, ""))
            self.assertRegex(said[1], r"^  stored: [\d,]+ runs, newest 20")
            self.assertRegex(said[2], r"^  planned: \d+ rows \(Android phones \d+, iPhones \d+, Macs \d+\) in the lists that run$")
        said, without = self.about("maker/New-1B", {"id": "maker/New-1B", "tags": []})
        self.assertEqual((said, without), (["maker/New-1B", "  stored: no run", "  planned: in no list that runs; ./bench track maker/New-1B puts it into the "
                                            "weekly lists, when it finds its files on the Hub"], "model"))

    def test_rows_behind_the_models_that_a_cloud_week_measures_are_said_to_wait(self):
        jobs = [{"model": f"m{n}"} for n in range(19)] + [{"model": self.m["id"]}]
        model_list.leave_place(self.d, self.m)      # the made-up jobs have none either, so they stay in this order
        rows = [("android", "a/b", "", f"matrices/{model_list.WEEK['android'][0]}.cells")] * 3 + [("android", "a/b", "", "matrices/x.cells")]
        with mock.patch.object(model_list, "week", lambda where, d: {"jobs": jobs}):
            self.assertEqual(track.far_down(self.d, self.m, rows), "; 3 of them wait: the week on cloud Android phones measures the first 6 models of its list, "
                                                                   "and this is number 20")
            self.assertEqual(track.far_down(self.d, self.m, rows[3:]), "")
            jobs[4] = jobs.pop()
            self.assertEqual(track.far_down(self.d, self.m, rows), "")

    def test_a_file_of_the_list_is_answered_without_the_hub(self):
        f = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and f["repo"].split("/")[0] != self.m["base"].split("/")[0])
        with mock.patch.object(track.model_bits, "hub_json", side_effect=urllib.error.URLError("no network")):
            lines, _ = track.about(self.d, model_list.ref_of(f))
            self.assertTrue(lines[0].startswith(model_list.ref_of(f)))
            self.assertIn(model_list.shown(self.m) + ", every file", lines)
            with self.assertRaises(OSError):
                track.about(self.d, "maker/nobody-has-this")

    def test_what_nobody_wrote_down_is_said(self):
        runs = [("i", "f", sha, "2026-12-01", "iPhone18,1") for sha in ("a" * 64, "b" * 64, "", "")]
        self.assertTrue(track.stored(runs, "a" * 64).endswith("; 1 of them with another version of the file under the same name; 2 without a record of the version"))
        with mock.patch.object(track, "STORED", track.ROOT / "results/summary/no-such.csv"), self.assertRaisesRegex(track.Stop, "no-such.csv is not in this copy"):
            track.stored_runs()

    def test_the_stored_runs_in_one_line(self):
        runs = [("a/b", "x.gguf", "1" * 64, "2026-12-01", "SM-S942Q"), ("a/b", "x.gguf", "", "2026-12-20", "SM-S942Q"), ("a/b", "x.gguf", "2" * 64, "2026-11-01", "Pixel 8a")]
        self.assertEqual(track.stored(runs, "1" * 64), "stored: 3 runs, newest 2026-12-20, on Galaxy S26, Pixel 8a; 1 of them with another version of the file under the same name; "
                                                       "1 without a record of the version")
        self.assertEqual(track.stored(runs[:1]), "stored: 1 run, newest 2026-12-01, on Galaxy S26")
        self.assertEqual(track.stored([]), "stored: no run")

    def test_a_file_without_a_row_says_why(self):
        f = next(f for f in self.m["files"] if f["runtime"] == "litert-lm" and f["set"] == "w8" and f["answers"])
        better = {**f, "file": "better.litertlm", "answers": {}}
        why = lambda now=False, **change: track.why_no_row(self.d, self.m, {**f, **change}, lambda _: now)  # noqa: E731
        away = f"{self.m['name']} is not in the weekly lists: ./bench track {self.m['base']} puts it there"
        rows = lambda *files, lines=(): mock.patch.multiple(model_list, pick=lambda *_: None, platform_rows=lambda *_: (lines, files))  # noqa: E731
        with rows():
            self.assertIn("its bits (", why(set=None))
            self.assertEqual(why(answers={}), "its answer check has not run yet")
            with mock.patch.object(model_list, "set_state", lambda *_: "no file: mlx-swift"):
                self.assertEqual(why(), "at these bits (w8) there is no file: mlx-swift")
            self.assertEqual(why(), "the lists do not say why")
        with rows(lines=[f"# --- {self.m['name']} w8: no rows, the licence is not read yet", f"# --- {self.m['name']} w4: no rows, another reason"]):
            self.assertEqual(why(), "no rows, the licence is not read yet", "the lists' own words")
        with rows(better):
            self.assertEqual(why(True), f"at these bits (w8) the lists run {better['repo']}/better.litertlm")
            self.assertEqual(why(), f"at these bits (w8) the lists would take {better['repo']}/better.litertlm")
            self.m["weekly_round"] = False
            self.assertEqual(why(), f"at these bits (w8) the lists would take {better['repo']}/better.litertlm, and {away}")
        with rows(f, better):
            self.assertEqual(why(), f"the model list has it, but {away}")
        with mock.patch.object(model_list, "passed", lambda _: False), mock.patch.object(track, "may_run", lambda _: "this file stays out of the lists, with 3 of 4 right"):
            self.assertEqual(why(), "this file stays out of the lists, with 3 of 4 right", "the sentence of the answer check, with its count")
        repo, base = f["repo"], self.m["base"]
        for name, words in ((f"{repo}/x-web.litertlm", 'its name holds "web": files made for one chip, '), ("someone/x-GGUF/x-Q4_0.gguf", "for llama.cpp the search reads the accounts "),
                            ("unsloth/x-GGUF/LFM3-1.7B-Q5_K_M.gguf", "of the GGUF files the list takes those with Q4_0, Q8_0 or Q4_K "),
                            (f"{repo}/new.litertlm", f"scripts/model_list.py add {base} reads the Hub again"), (f"{repo}/a.bin", "it is no .litertlm or .gguf file")):
            said, without = self.about(name, card("someone/x-GGUF", base), card("unsloth/x-GGUF", base))
            self.assertEqual((said[0], without), (name, "file"))
            self.assertTrue(said[2].startswith("  planned: no row; the model list does not have it; ") and words in said[2], said[2])
        said, without = self.about("litert-community/New-1B/a.litertlm", card("litert-community/New-1B", "maker/New-1B-Instruct"))
        self.assertEqual((said[2], without), ("  planned: no row; its model, maker/New-1B-Instruct, is not in the model list", "file"))

    def test_a_repo_that_spells_the_name_in_its_own_way_is_found_by_its_card(self):
        """litert-community/Small-1B-Instruct holds made-up/Small-0425-1B-Instruct. A model trained from this one, or made from two, is another."""
        cards = [card("litert-community/Small-1B-Instruct", "made-up/Small-0425-1B-Instruct"), card("litert-community/Mix", "made-up/Small-0425-1B-Instruct", "x/y"),
                 {"id": "litert-community/Tuned", "tags": ["base_model:made-up/Small-0425-1B-Instruct", "base_model:finetune:made-up/Small-0425-1B-Instruct"]}]
        cards.append(card("litert-community/Small-CoreAI", "made-up/Small-0425-1B-Instruct"))      # files of another program
        files = lambda repo: {"config.json": {}} if repo.endswith("CoreAI") else {"a.litertlm": {}}  # noqa: E731
        with mock.patch.object(track.model_bits, "hub_pages", lambda path: cards if "author=litert-community&" in path else []), \
                mock.patch.object(model_files, "listing", files):
            self.assertEqual(track.named_by_card("made-up/Small-0425-1B-Instruct"), (["litert-community/Small-1B-Instruct"], ["litert-community/Tuned"]))
            asked = {}
            with mock.patch.object(model_list, "add", lambda *_, **more: asked.update(more) or {**copy.deepcopy(self.m), "files": []}), \
                    mock.patch.object(track, "find", return_value="made-up/Small-0425-1B-Instruct"), contextlib.redirect_stdout(io.StringIO()):
                track.follow(self.d, "OLMo", None, {}, track.argparse.Namespace(licence_read=None, dry_run=True, no_answers=True, again=False, threads=1))
        self.assertEqual(asked["litert_repos"], ["litert-community/Small-1B-Instruct"])


class Command(Case):
    def main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = track.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def nothing_to_compare(self):
        """A model of the day whose comparison broke off is taken up by the command without a name: none is for this test."""
        return mock.patch.object(track, "not_compared", return_value=set())

    def test_a_dry_run_writes_nothing_and_names_every_list(self):
        with mock.patch.object(model_list, "write") as write, hub([]):
            code, out, _ = self.main("LFM3-1.7B", "--dry-run")
        write.assert_not_called()
        self.assertEqual(code, 0)
        for words in ("Galaxy S26: 6 rows", "cloud Android phones: place 2 of", "cloud iPhones: place 2 of", "a Mac's own week: place 2 of"):
            self.assertIn(words, out)

    def test_a_file_without_a_row_ends_with_the_way_to_ask_for_it(self):
        base = next(m["base"] for m in model_list.load()["models"] if m["name"] == "LFM3-1.7B")
        for file, asks in (("LFM3-1.7B-Q5_K_M.gguf", True), (None, False)):
            with mock.patch.object(model_list, "write") as write, hub([card("unsloth/LFM3-1.7B-GGUF", base)]):
                code, out, _ = self.main(f"unsloth/LFM3-1.7B-GGUF/{file}" if file else "LFM3-1.7B", "--dry-run")
            write.assert_not_called()
            self.assertEqual(code, 0)
            self.assertEqual("To ask for this file to be measured: open an issue with its Hugging Face link, https://github.com/" in out, asks, out)
            self.assertEqual(out.startswith("unsloth/LFM3-1.7B-GGUF/LFM3-1.7B-Q5_K_M.gguf\n  stored: no run\n  planned: no row; "), asks, out)
            self.assertEqual(out.startswith("LFM3-1.7B\n  stored: "), not asks, out)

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
            with mock.patch.multiple(track, ROOT=Path(t), follow=follow, about=lambda *_: ([], "")), mock.patch.object(model_list, "write") as write:
                code, out, _ = self.main("New-1B")
        write.assert_not_called()
        self.assertEqual((code, out), (1, "no list was changed. The answers of 1 file stay in results/answer-check and are not asked for again\n"))

    def test_no_list_took_the_model(self):
        self.m.pop("follow", None)
        self.m.pop("by_processor", None)
        self.m["week"] = {"order": 2}
        for f in self.m["files"]:
            f["answers"] = FAIL
        with mock.patch.multiple(model_list, validate=lambda *_: [], check=lambda _: [], write=mock.DEFAULT, note_one_job=mock.DEFAULT) as calls, \
                mock.patch.object(track, "refresh"), hub([]):
            calls["note_one_job"].return_value = "has the tag"
            code, out, err = self.main(self.m["base"], "--no-answers")
            self.assertIn("  has the tag\n", out)
            calls["note_one_job"].reset_mock()
            self.main(self.m["base"], "--no-answers", "--dry-run")
            calls["note_one_job"].assert_not_called()
        self.assertEqual(code, 3, out + err)
        self.assertIn(self.m["base"], out.splitlines()[-1])
        self.assertIn("no LiteRT-LM file that passed the answer check", out.splitlines()[-1])

    def test_missing_venv_stops_before_the_first_download(self):
        self.unanswered()
        with mock.patch.multiple(track, refresh=mock.DEFAULT, gpu_files=lambda *_: [], mlx_ready=lambda: False, ask_all=mock.DEFAULT) as calls, \
                mock.patch.multiple(track.platform, system=lambda: "Linux", machine=lambda: "x86_64"), \
                mock.patch.object(track.importlib.util, "find_spec", side_effect=lambda name: name != "ensurepip"), hub([]):
            code, _, err = self.main(self.m["base"])
        calls["ask_all"].assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("sudo apt install python3-venv", err)

    def test_a_closed_repository_is_not_called_empty(self):
        """The Hub names the files and does not give them: "found none" would be false."""
        for unread, words in (([], "; the search of the Hub just now found none"),
                              ([{"runtime": "litert-lm", "ref": f"litert-community/New-1B/{n}.litertlm", "error": "HTTPError 401"} for n in "ab"]
                               + [{"runtime": "llama.cpp", "ref": "x/y.gguf", "error": "HTTPError 401"}],
                               "; the Hub has 2 that this command could not read, for example litert-community/New-1B/a.litertlm")):
            m = {**copy.deepcopy(self.m), "base": "example/New-1B", "files": [], "unread": unread}
            args = track.argparse.Namespace(licence_read=None, dry_run=True, no_answers=True, again=False, threads=1)
            with mock.patch.multiple(model_list, add=lambda *_, **__: m, litert_cards=lambda _: {}), mock.patch.object(track, "find", return_value="example/New-1B"), \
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

    def test_a_listed_file_with_no_line_in_the_record_is_an_error(self):
        with mock.patch.object(model_list, "write"), hub([]), mock.patch.object(model_list, "check", return_value=[]), \
                mock.patch.object(track, "too_long", return_value=[]):
            self.assertEqual(self.main("LFM3-1.7B", "--place", "1")[0], 0)
            self.on_record.return_value = 1
            self.assertEqual(self.main("LFM3-1.7B", "--place", "1")[0], 1)
            self.on_record.reset_mock()
            self.main("LFM3-1.7B", "--place", "1", "--dry-run")
        self.on_record.assert_not_called()

    def test_a_new_place_names_each_full_phone_list_and_the_model_it_drops(self):
        android, ios = (track.jobs_of(self.d, where) for where in track.CLOUD)
        expected = (f"Full lists in the default week: Galaxy S26 drops {android[5]['name']}, "
                    f"Pixel 9 drops {android[3]['name']}, iPhone 16 Pro drops {ios[3]['name']}.")
        # Not every model has a file for both kinds of phone: one that waits behind the measured places of both.
        waits = {job["model"] for job in ios[track.MEASURED["ios"]:]}
        model = next(job["model"] for job in android[track.MEASURED["android"]:] if job["model"] in waits)
        with hub([]), mock.patch.object(model_list, "write"), mock.patch.object(model_list, "check", return_value=[]), \
                mock.patch.object(track, "too_long", return_value=[]):
            for args in (("--dry-run",), ()):
                code, out, _ = self.main(model, "--place", "1", *args)
                self.assertEqual(code, 0, out)
                self.assertEqual([line.strip() for line in out.splitlines() if " drops " in line], [expected])
            self.assertNotIn(" drops ", self.main("LFM3-1.7B", "--place", "1", "--dry-run")[1])

    def test_android_phones_take_gemma_early_and_the_galaxy_takes_two_more_models(self):
        """Gemma 4 E4B stands behind the others in the list and is taken second, on Android phones alone. The place that the command names
        has to bring a model into the week there too."""
        e4b = next(m for m in self.d["models"] if m["id"] == "gemma-4-e4b-it")
        e4b.pop("retired", None)
        e4b["week"] = {**model_list.week_plan(e4b), "order": 7, "first": 2, "only": ["android"]}
        five = list(FIRST[:5])
        self.assertEqual([list(track.measured_first(self.d, w)) for w in track.CLOUD], [[five[0], "gemma-4-e4b-it", *five[1:]], five[:4]])
        with hub([]):
            waits, moved = (self.main("minicpm5-2b", *more, "--dry-run")[1] for more in ((), ("--place", "5")))
        self.assertRegex(waits, r"cloud Android phones: place 7 of \d+; a week measures the first 6, so give it a place: --place 5\n")
        self.assertRegex(waits, r"cloud iPhones: place 6 of \d+; a week measures the first 4, so give it a place: --place 4\n")
        out = next(m["name"] for m in self.d["models"] if m["id"] == five[4])
        self.assertIn(f"Full lists in the default week: Galaxy S26 drops {out}.\n", moved)
        self.assertRegex(moved, r"cloud Android phones: place 6 of \d+; the Pixel 9 measures the first 4, so not this one\n")
        self.assertRegex(moved, r"cloud iPhones: place 5 of \d+; a week measures the first 4, so give it a place: --place 4\n")

    def test_a_phone_whose_week_is_full_is_named(self):
        def nights(schedule, key):
            return {"matrices/a.cells": 7, "matrices/late.cells": 8 if key == "s26" else 7}
        with mock.patch.object(model_list, "write"), mock.patch.object(model_list, "check", return_value=[]), hub([]), \
                mock.patch.object(track, "nights", nights):
            code, out, _ = self.main("LFM3-1.7B")
        self.assertEqual((code, out.count("WAITS for a person to shorten the week of")), (1, 1))
        self.assertRegex(out, r"the week of Galaxy S26: .*: late \(")

    def test_the_hours_by_day_count_for_a_week(self):
        schedule, rooms = json.loads(model_list.SCHEDULE.read_text()), hold_eta.PhoneWeek.rooms

        def short(week, kept_back):     # nights of two hours hold no phone's week, whatever its lists are today
            return [(night, min(seconds, 2 * 3600) if seconds == week.room else seconds) for night, seconds in rooms(week, kept_back)]

        def late(hours):
            with mock.patch.object(track, "hours_by_day", lambda schedule, key: hours), \
                    mock.patch.object(hold_eta.PhoneWeek, "rooms", short):
                nights = track.nights(schedule, "s26")
                return (nights, [Path(cells).stem for cells, night in nights.items() if night > 7],
                        [x for x in track.too_long(self.d, self.m) if "Galaxy S26" in x])
        none, lists, (line,) = late([])
        self.assertTrue(lists)
        self.assertIn(", ".join(lists), line)
        sunday = late([[6, 7 * 3600, False]])[0]        # seven hours of one day bring lists forward too
        self.assertLess(sum(sunday.values()), sum(none.values()))
        self.assertEqual(late([[day, 24 * 3600, False] for day in range(7)])[1:], ([], []))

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
            with mock.patch.object(track, "WANTED", path), mock.patch.object(track, "ROOT", Path(t)), self.nothing_to_compare():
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
        after = track.jobs_of(self.d, "android")[track.MEASURED["android"]]["name"]
        self.assertIn("LFM3-1.7B: LiquidAI/LFM3-1.7B leaves cloud Android phones (place 2), cloud iPhones (place 2), a Mac's own week (place 2), ", out)
        self.assertIn("Galaxy S26 (6 rows)", out)
        self.assertIn("to undo: ./bench track LiquidAI/LFM3-1.7B --again --place 2", out)
        self.assertNotIn("matrices/rungs/m4max-k-", out, "a list that the command writes waits for nobody")
        self.assertIn(f"cloud Android phones: a week now measures {after} in its place", out)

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
                mock.patch.object(track, "WANTED", Path(t) / "wanted.txt"), mock.patch.object(track, "ROOT", Path(t)), hub([]) as asked, \
                self.nothing_to_compare():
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
        """A week that reads the newest list of the bench's main would leave the model of somebody else's clone out without a word."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cloud-week.json"
            with mock.patch.object(model_list, "write"), mock.patch.object(model_list, "check", lambda _: []):
                for says, words in (None, "of this checkout."), ({"new_models": True}, "--own-list on"), ({"new_models": False}, "of this checkout."):
                    if says is not None:
                        path.write_text(json.dumps(says))
                    for change in (["--place", "2"], ["--stop", "a reason"]):
                        out = self.main(self.m["base"], *change, "--settings", str(path))[1]
                        self.assertIn(words, out.splitlines()[-1], (says, change))

    def test_the_setting_is_written_and_its_undo_gives_the_same_bytes(self):
        text = '{\n  "project": "my-project",\n  "devices": ["m1q-36", "this-mac"],\n  "this-mac": {"hours": 6}\n}\n'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cloud-week.json"
            for before, after in ((text, text), (None, "{}"), ("{}", "{}"), ('{"new_models": false}', "{}"),
                                  (text.replace("{\n", '{\n  "new_models": false,\n', 1), text)):
                path.unlink(missing_ok=True)
                if before is not None:
                    path.write_text(before)
                old = json.loads(before or "{}")
                self.assertIn("nothing to change", self.main("--own-list", "on", "--settings", str(path))[1])
                code, out, _ = self.main("--own-list", "off", "--settings", str(path))
                self.assertEqual((code, json.loads(path.read_text())), (0, {**old, "new_models": True}), before)
                undo = next(x for x in out.splitlines() if "to undo: ./bench track " in x).split("./bench track ")[1].split()
                self.assertEqual(undo, ["--own-list", "on", "--settings", str(path)])
                self.assertIn("nothing to change", self.main("--own-list", "off", "--settings", str(path))[1])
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
        self.assertEqual((settings.FILE, settings.DEFAULTS[track.NEWEST]), (track.SETTINGS, False))
        self.assertEqual({"android": track.MEASURED["android"], "iphone": track.MEASURED["ios"], "tokay-35": track.FEWER["Pixel 9"]}, settings.DEFAULTS["models"])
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
