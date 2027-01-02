"""The files that a run takes at each place, and the tool that writes them into the lines of the files."""

import io
import itertools
import json
import random
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import first_on as tool

EVERY = sorted(itertools.product(tool.PLATFORMS, tool.PROCESSORS))


def line(key, bits="4", kind="gguf", **more):
    return {"id": key, "model": "m", "kind": kind, "from": "hf:org/repo/" + key, "mark": "name:org/repo/" + key, "facts": {"bits": bits}, **more}


class FirstOn(unittest.TestCase):
    def test_places_in_few_words(self):
        gpu, cpu = {p for p in EVERY if p[1] == "gpu"}, {p for p in EVERY if p[1] == "cpu"}
        for at, words in ((set(EVERY), [{"machine": "*"}]), (gpu, [{"processor": "gpu"}]), ({("Mac", "gpu")}, [{"machine": "kind:Mac", "processor": "gpu"}]),
                          ({("Mac", "cpu"), ("Mac", "gpu")}, [{"machine": "kind:Mac"}]), (cpu | {("Mac", "gpu")}, [{"processor": "cpu"}, {"machine": "kind:Mac", "processor": "gpu"}])):
            self.assertEqual(words, tool.named(at, set(EVERY)))
            self.assertEqual(at, {p for p in EVERY if any(tool.read_lists.is_here(w, "some machine", *p) for w in words)})

    def test_what_stands_beside_is_no_difference(self):
        rows, here = [line("old"), line("new", beside_on=[{"machine": "*"}])], {("Mac", "gpu", "one"): {"old"}}
        self.assertEqual([], list(tool.disagreements(rows, {("m", "gguf", "4"): here})))
        self.assertEqual(rows[1], tool.arranged(rows, "4", here)[1])

    def test_any_choice_can_be_written(self):
        """Each platform and processor can select one or two of four files of the same bit width, regardless of earlier selections. Files of other widths and manual selections for
        a single machine, stay as they are, and a second time changes nothing."""
        dice = random.Random(1)
        rows = [line(key) for key in "abcd"]
        for n in range(300):
            with self.subTest(n):
                wanted = {place: set(dice.sample("abcd", dice.choice((1, 1, 1, 2)))) for place in dice.sample(EVERY, dice.randint(1, 6))}
                before = [dict(r, first_on=[{"machine": "kind:Mac"}]) if dice.random() < .3 else dict(r) for r in dice.sample(rows, 4)]
                before.insert(dice.randint(0, 4), wide := line("wide", "8"))
                before[0] = dict(before[0], first_on=[{"machine": "my phone"}]) if before[0] is not wide else before[0]
                hand = before[0].get("first_on")
                after = tool.arranged(before, "4", wanted)
                self.assertEqual([], list(tool.disagreements(after, {("m", "gguf", "4"): wanted})))
                self.assertEqual((sorted(r["id"] for r in before), wide), (sorted(r["id"] for r in after), next(r for r in after if r["id"] == "wide")))
                if hand == [{"machine": "my phone"}]:
                    self.assertIn(hand[0], next(r for r in after if r["id"] == before[0]["id"])["first_on"])
                self.assertEqual(after, tool.arranged(after, "4", wanted))

    def test_one_kind_of_machine_turns_and_the_others_stay(self):
        """The list turns to another file on a Mac alone. It says nothing of Linux and Windows then: they keep their file, and an NPU its words."""
        gpu = [{"processor": "gpu"}]
        rows = [dict(line("a"), first_on=[{"machine": "*"}]), dict(line("b"), made_for=gpu), dict(line("c"), made_for=gpu), dict(line("n"), first_on=[{"processor": "npu"}])]
        wanted = {place: {"c"} if place == ("Mac", "gpu", EVERY[0][2] if len(EVERY[0]) > 2 else None)[:len(place)] else {"a"} for place in EVERY}
        after = tool.arranged(rows, "4", wanted)
        for kind, cpu in itertools.product(tool.OTHERS, tool.PROCESSORS):
            self.assertEqual({"a"}, tool.run.first_of_each(after, "", kind, cpu), (kind, cpu))
        self.assertEqual({"c"}, tool.run.first_of_each(after, "", "Mac", "gpu"))
        self.assertIn({"processor": "npu"}, next(r for r in after if r["id"] == "n")["first_on"])
        self.assertEqual(after, tool.arranged(after, "4", wanted))

    def test_the_others_follow_when_all_take_one_file_again(self):
        """One kind of machine turns first, the rest later. Linux and Windows wait for the rest and then follow, a new file beside them takes nothing."""
        rows = [line("a"), line("b"), line("new", made_for=[{"processor": "gpu"}], beside_on=[{"processor": "gpu"}])]
        for one in EVERY:
            with self.subTest(one):
                after = tool.arranged(rows, "4", {place: {"b"} if place == one else {"a"} for place in EVERY})
                for kind, cpu in itertools.product(tool.OTHERS, tool.PROCESSORS):
                    self.assertEqual({"a"}, tool.run.first_of_each(after, "", kind, cpu) - {"new"}, (kind, cpu))
                self.assertNotIn("first_on", next(r for r in after if r["id"] == "new"))
                for all_take in "ab":
                    wanted = {place: {all_take} if place[1] == one[1] else {"a"} for place in EVERY}
                    last = tool.arranged(after, "4", wanted)
                    for kind in tool.OTHERS:
                        self.assertEqual({all_take}, tool.run.first_of_each(last, "", kind, one[1]) - {"new"}, (kind, all_take))
                    self.assertEqual(last, tool.arranged(last, "4", wanted))

    def test_words_by_hand_stay_until_the_others_come_together(self):
        """A word for Linux stays while phones and Macs agree. Once they differed on one processor and agree again it goes there, not on the other one, and the change is named."""
        rows = [line("a"), line("b", first_on=[{"machine": "kind:Linux"}])]
        same = {place: {"a"} for place in EVERY}
        after = tool.arranged(rows, "4", same)
        for cpu in tool.PROCESSORS:
            self.assertEqual({"b"}, tool.run.first_of_each(after, "", "Linux", cpu))
            self.assertEqual([], list(tool.turned(rows, after, "4")))
        apart = tool.arranged(after, "4", {**same, ("Mac", "gpu"): {"b"}})
        last = tool.arranged(apart, "4", same)
        self.assertEqual([{"b"}, {"a"}], [tool.run.first_of_each(last, "", "Linux", cpu) for cpu in ("cpu", "gpu")])
        self.assertEqual(["Linux gpu takes another file now: a instead of b"], list(tool.turned(apart, last, "4")))

    def test_machines_that_nobody_tracks(self):
        """Include files shared by all tracked machines on that processor and retain manual Linux and Windows selections."""
        for wants, other in (({"b"}, "a"), ({"b", "c"}, "a"), ({"a"}, "b")):
            with self.subTest(wants):
                wanted = {(kind, cpu): wants if cpu == "cpu" else {other} if kind == "Mac" else {"c"} for kind, cpu in EVERY}
                after = tool.arranged([line(key) for key in "abc"], "4", wanted)
                for kind in tool.OTHERS:
                    self.assertEqual(wants, tool.run.first_of_each(after, "", kind, "cpu"))
                self.assertEqual([], list(tool.disagreements(after, {("m", "gguf", "4"): wanted})))
                plain = [line(key) for key in "abc"]
                self.assertEqual(wants != {"a"}, any("on Linux cpu" in text for text in tool.disagreements(plain, {("m", "gguf", "4"): wanted})))
                by_hand = [dict(line("d"), first_on=[{"machine": "kind:Linux"}, {"machine": "kind:Windows"}]), *after]
                self.assertEqual([], list(tool.disagreements(by_hand, {("m", "gguf", "4"): wanted})))
                self.assertIn("d", tool.run.first_of_each(by_hand, "", "Linux", "cpu"))

    def test_a_file_that_its_page_names_for_another_processor(self):
        """The list of tracked models runs it on a CPU all the same: no line is written for that place, and it is named. On a Mac's GPU that list takes
        another one that is made for it as well."""
        rows = [line("a", made_for=[{"processor": "gpu"}]), line("b"), line("c", made_for=[{"processor": "gpu"}])]
        fit, out = tool.fitting(rows, {("m", "gguf", "4"): {place: {"c"} if place == ("Mac", "gpu") else {"a"} for place in EVERY}})
        self.assertEqual({("m", "gguf", "4"): {place: {"c"} if place == ("Mac", "gpu") else {"a"} for place in EVERY if place[1] == "gpu"}}, fit)
        self.assertEqual([f"m gguf 4 on {kind} cpu: a is left out, its page names it for the gpu." for kind, cpu in EVERY if cpu == "cpu"], out)
        after = tool.arranged(rows, "4", fit["m", "gguf", "4"])
        self.assertEqual([], list(tool.disagreements(after, fit)))
        self.assertNotIn("a", tool.run.first_of_each(after, "", "Mac", "cpu"))

    def test_a_file_that_its_page_names_for_this_processor_alone(self):
        """A run takes it there without a word in its line. It stays, and the list of tracked models has its say on the other processor."""
        key = "m", "gguf", "4"
        rows = [line("a", made_for=[{"processor": "gpu"}], also=["old name"]), line("b"), line("c")]
        wanted = {key: {(*place, "one"): {"c"} for place in EVERY}}
        takes = lambda files, *here: tool.run.first_of_each(files, *here)
        for text, answers in (("Nobody has checked its answers.", {}),
                              ("Its answers: 9 of 10 right.", {"old name": {"ok": True, "text": "9 of 10 right; 1 reply hits the limit"}})):
            with self.subTest(text):
                fit, out = tool.fitting(rows, wanted, answers)
                self.assertEqual(["a stays on Android, Mac, iPhone gpu, it is made for the gpu alone. " + text], out)
                after = tool.arranged(rows, "4", fit[key])
                self.assertEqual([], list(tool.disagreements(after, fit)))
                self.assertEqual([{"a"}, {"c"}], [takes(after, "", "Mac", cpu, "one") for cpu in ("gpu", "cpu")])
                self.assertIs(after, tool.arranged(after, "4", fit[key]))
        # Its answers are bad: the tracked choice is written.
        fit, out = tool.fitting(rows, wanted, {"old name": {"ok": False, "text": "1 of 10 right"}})
        self.assertEqual((wanted, []), (fit, out))
        self.assertEqual({"c"}, takes(tool.arranged(rows, "4", fit[key]), "", "Mac", "gpu", "one"))
        # Somebody named another file for a machine, or for the place.
        mine = [rows[0], dict(rows[1], first_on=[{"machine": "my phone"}]), rows[2]]
        fit, out = tool.fitting(mine, wanted)
        after = tool.arranged(mine, "4", fit[key])
        self.assertEqual([{"b"}, {"a"}], [takes(after, name, "Android", "gpu", "one") for name in ("my phone", "")])
        mine = [rows[0], rows[1], dict(rows[2], first_on=[{"processor": "gpu"}])]
        self.assertEqual((wanted, []), tool.fitting(mine, wanted))
        # It only stands beside the first one for a while.
        self.assertEqual((wanted, []), tool.fitting([dict(rows[0], beside_on=[{"processor": "gpu"}]), *rows[1:]], wanted))

    def test_a_file_beside_the_others(self):
        """While it only stands beside them no line changes for it. Once the list of tracked models takes it, it is measured alone."""
        gpu = [{"processor": "gpu"}]
        key = "m", "gguf", "4"
        for cpu, made in (("gpu", {}), ("gpu", {"made_for": gpu}), ("cpu", {})):
            for order in (1, -1):
                with self.subTest(cpu=cpu, made=made, order=order):
                    rows = [line("a"), line("new", beside_on=[{"processor": cpu}], **made)][::order]
                    wanted = {place: {"a"} for place in EVERY}
                    fit, out = tool.fitting(rows, {key: wanted})
                    self.assertEqual(({key: wanted}, []), (fit, out))
                    if made or order == 1:
                        self.assertIs(rows, tool.arranged(rows, "4", wanted))
                    wanted = {place: {"new"} if place[1] == cpu else {"a"} for place in EVERY}
                    after = tool.arranged(rows, "4", tool.fitting(rows, {key: wanted})[0][key])
                    for place in EVERY:
                        self.assertEqual(wanted[place], tool.run.first_of_each(after, "", *place), place)
                    self.assertEqual([], list(tool.disagreements(after, {key: wanted})))
                    self.assertEqual(after, tool.arranged(after, "4", wanted))

        # Both are for the GPU alone: the first one stays, and the new one still stands beside it.
        rows = [line("a", made_for=gpu), line("new", made_for=gpu, beside_on=gpu), line("c")]
        fit, out = tool.fitting(rows, {key: {place: {"c"} for place in EVERY}})
        self.assertEqual({place: {"a"} if place[1] == "gpu" else {"c"} for place in EVERY}, fit[key])

    def test_both_are_named(self):
        """Somebody names the general file where the list had named the one for the GPU, and the list of tracked models takes it too."""
        gpu = [{"processor": "gpu"}]
        rows = [line("a", made_for=gpu, first_on=gpu), line("b"), line("c", first_on=gpu)]
        key, wanted = ("m", "gguf", "4"), {place: {"c"} for place in EVERY}
        fit, out = tool.fitting(rows, {key: wanted})
        self.assertEqual(({key: wanted}, []), (fit, out))
        self.assertEqual({"c"}, tool.run.first_of_each(tool.arranged(rows, "4", wanted), "", "Mac", "gpu"))

    def test_manual_programs(self):
        hand = [dict(runtime=["one", "two"], processor="gpu"), dict(runtime="one", machine="kind:Mac")]
        rows = [line("a", made_for=[dict(runtime="other")], first_on=hand), line("b")]
        places = {("Mac", "gpu", "one"): {"a"}, ("Mac", "cpu", "other"): {"b"}}
        wanted = {("m", "gguf", "4"): places}
        self.assertEqual((wanted, []), tool.fitting(rows, wanted))
        after = tool.arranged(rows, "4", places)
        self.assertEqual(hand, next(r for r in after if r["id"] == "a")["first_on"][:2])
        self.assertEqual([], list(tool.disagreements(after, wanted)))
        self.assertEqual(after, tool.arranged(after, "4", places))
        # A Windows choice for another program cannot hide a disagreement for this one.
        rows = [line("a", first_on=[dict(runtime="two", machine="kind:Windows")]), line("b")]
        self.assertTrue(any("on Windows gpu" in text for text in tool.disagreements(rows, wanted)))

    def test_a_file_that_its_page_names_for_phones(self):
        """Linux and Windows take what all tracked machines take, but not a file that its page does not name for them."""
        rows = [line("a", made_for=[{"machine": f"kind:{kind}", "processor": "gpu"} for kind in ("Mac", "iPhone", "Android")] + [{"machine": "kind:Linux", "processor": "cpu"}]), line("b")]
        wanted = {("m", "gguf", "4"): {place: {"a"} for place in EVERY if place[1] == "gpu"}}
        after = tool.arranged(rows, "4", wanted["m", "gguf", "4"])
        self.assertEqual([], [text for text in tool.disagreements(after, wanted) if "Linux" in text])

    def test_what_the_tracked_models_run(self):
        """A file is found by its content, whose line may name another repository, else by its place. The one without a line is named."""
        rows = [line("a", mark="sha256:1"), line("b", mark="sha256:2"), line("with a draft", mark="sha256:3", **{"with": {"draft": "hf:org/repo/d"}})]
        answers = {("mac", "gpu"): ("other/repo/a", "1"), ("mac", "cpu"): ("org/repo/b", None), ("ios", "gpu"): ("org/repo/with a draft", "3")}
        def pick(model, group, runtime, cpu, platform):
            name, sha = answers.get((platform, cpu), (None, None))
            return name and {"name": name, "sha256": sha}
        models = SimpleNamespace(load=lambda: {"models": [{}]}, pick=pick, ref_of=lambda f: f["name"])
        with patch.dict(sys.modules, model_list=models, model_files=SimpleNamespace(SETS=("w4",), RUNTIMES=("one",), EXTRA_RUNTIMES=())):
            wanted, missing = tool.tracked(rows)
        self.assertEqual({("m", "gguf", "4"): {("Mac", "gpu", "one"): {"a"}, ("Mac", "cpu", "one"): {"b"}}}, wanted)
        self.assertEqual(["hf:org/repo/with a draft"], missing)

    def test_the_command(self):
        """It writes the lines, ends with 0 when every place agrees, and names a file that has no line."""
        with TemporaryDirectory() as folder:
            root = Path(folder)
            lists = root / "next/lists"
            lists.mkdir(parents=True)
            rows = [line("a"), line("b"), line("wide", "8")]
            tables = {"models": [{"id": "m", "label": "M", "base": "org/m"}], "facts": [{"id": "bits", "label": "Bits", "words": "{value} bit", "apart": True}],
                      "processors": [{"id": "cpu", "label": "CPU"}, {"id": "gpu", "label": "GPU"}], "files": rows}
            for name, some in tables.items():
                (lists / (name + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in some), encoding="utf-8")
            wanted = {("m", "gguf", "4"): {place: {"b"} if place == ("Mac", "gpu") else {"a"} for place in EVERY}}
            def call(missing, *more):
                with patch.object(tool, "ROOT", root), patch.object(tool, "tracked", lambda files: (wanted, missing)), \
                        patch.object(sys, "argv", ["first_on.py", *more]), redirect_stdout(io.StringIO()) as out:
                    return tool.main(), out.getvalue()
            text = (lists / "files.jsonl").read_text(encoding="utf-8")
            code, out = call([], "--dry-run")
            self.assertEqual((0, text), (code, (lists / "files.jsonl").read_text(encoding="utf-8")), out)
            code, out = call([])
            self.assertEqual((0, True), (code, "first_on: b" in out), out)
            files = tool.read_lists.read(lists)["files"]
            self.assertEqual(([{"machine": "kind:Mac", "processor": "gpu"}], None, None), tuple(files[key].get("first_on") for key in ("b", "a", "wide")))
            text = (lists / "files.jsonl").read_text(encoding="utf-8")
            (lists / "files.jsonl").write_text(text.replace('"id": "a",', '"id": "a", "made_for": [{"processor": "gpu"}],').replace('"id":"a",', '"id":"a","made_for":[{"processor":"gpu"}],'),
                                               encoding="utf-8")
            code, out = call([], "--dry-run")
            self.assertEqual((0, True), (code, "m gguf 4 on Mac cpu: a is left out, its page names it for the gpu." in out), out)
            (lists / "files.jsonl").write_text(text, encoding="utf-8")
            code, out = call(["hf:org/repo/new.gguf"])
            self.assertEqual(1, code)
            self.assertIn("python3 next/add.py file hf:org/repo/new.gguf --shared", out)
            self.assertIn("0 lines changed", out)
            # What the list says of the answers is heard.
            lines = [line("b"), line("a", made_for=[{"processor": "gpu"}])]
            wanted["m", "gguf", "4"].update({(kind, "gpu"): {"b"} for kind in tool.PLATFORMS})
            wanted["m", "gguf", "4"].update({(kind, "cpu"): {"b"} for kind in tool.PLATFORMS})
            (lists / "files.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
            for ok in (True, False):
                (lists / "answers.jsonl").write_text(json.dumps({"mark": lines[1]["mark"], "ok": ok, "text": "5 of 10 right"}) + "\n", encoding="utf-8")
                code, out = call([], "--dry-run")
                self.assertEqual((0, ok, not ok), (code, "a stays on Android, Mac, iPhone gpu" in out, "first_on: b" in out), out)


class OfASample(unittest.TestCase):
    def test_real_lines_come_out_as_they_stand(self):
        """Four models as they stood on 30 December 2026, with the choice that scripts/model_list.py makes of them: the public list of tracked models
        moves on every day, and so do the answers that its files gave (`records`; the sample has them in its lines). Whether today's lists agree with it says the tool itself: python3 next/tools/first_on.py --dry-run"""
        import model_list
        sample = Path(tool.__file__).with_name("sample")
        tracked = json.loads((sample / "models/tracked-models.json").read_text(encoding="utf-8"))
        real = (sample / "lists/files.jsonl").read_bytes()
        bare = b"".join(json.dumps({k: v for k, v in json.loads(line).items() if k != "first_on"}).encode() + b"\n" for line in real.splitlines())
        self.assertNotEqual(real.count(b'"first_on"'), 0)
        for name, lines in (("as they stand", real), ("without their places", bare)):
            with self.subTest(name), TemporaryDirectory() as folder:
                root, said = Path(folder).resolve(), io.StringIO()
                (root / "next/lists").mkdir(parents=True)
                for one in ("facts.jsonl", "processors.jsonl"):
                    copyfile(tool.ROOT / "next/lists" / one, root / "next/lists" / one)
                copyfile(sample / "lists/models.jsonl", root / "next/lists/models.jsonl")
                files = root / "next/lists/files.jsonl"
                files.write_bytes(lines)
                with patch.object(tool, "ROOT", root), patch.multiple(model_list, load=lambda: tracked, records=lambda: {}), \
                        patch.object(sys, "argv", ["first_on.py"]), redirect_stdout(said):
                    ended = tool.main()
                self.assertEqual(0, ended, said.getvalue()[-2000:])
                after = files.read_bytes()
                if lines is real:
                    self.assertEqual(real, after)
                else:
                    self.assertGreater(after.count(b'"first_on"'), 0)


if __name__ == "__main__":
    unittest.main()
