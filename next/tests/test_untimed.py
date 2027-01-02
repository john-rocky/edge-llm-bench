"""What the table says beside a reply speed about faster runs and files not timed here."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import for_page, make, read_lists
from next.check import column
from next.check.placement import placed
from next.page import contract
from next.test_read_lists import Folder
from next.tests.test_choose import D2, LISTS, NEXT, PROMPT, REPLY, TOTAL, choose, estimate, run, sample, serialized
from next.tests.test_plain import Plain

PREFIX = "another public file may decode faster and was not timed in this task: "
FASTER = "decoded faster in another set of runs: "
FORM = dict(id="other", machine="*", processor="*", runtime="reed", model="finch", task="*",
            file="leaf", release="*", measure=REPLY, times=None, other="stem",
            name="a smaller file", says="it was faster on Daisy")
WORD = dict(text=PREFIX + FORM["name"], measure=REPLY, ground=FORM["says"])


def words(cell, mode, prefix=PREFIX):
    return [w for w in cell.get("beside", {}).get(mode, []) if prefix in str(w)]


class Faster(Plain):
    def setUp(self):
        super().setUp()
        self.shown = run("shown", day=D2, passes=[sample(40, 2600, 128)])
        self.fast = run("fast", mark="stem", passes=[sample(60, 3000, 128)])
        self.other = run("other", "ash", day=D2)

    def expect(self, what, mode="newest", speed="60.00 tokens/s", ground="r1 on Feb 1, 2026", orders=False):
        view, _, where = choose([self.shown, self.fast, self.other], self.lists, dict(orders=orders, fastest_by="reply"))
        cell = view["rows"][0]["cells"]["reed"]
        if "fastest" in self.lists["views"]:
            fast = where["fast"][0] if REPLY in self.fast["passes"][0]["values"] else None
            self.assertEqual(cell["show"]["fastest"].get(REPLY), fast)
        self.assertEqual(words(cell, "fastest", FASTER), [])
        wanted = [dict(text=FASTER + speed + " with " + what, measure=REPLY, ground=ground, number=where["fast"][0])] if what else []
        with self.subTest(mode=mode, what=what):
            self.assertEqual(words(cell, mode, FASTER), wanted)
        return view

    def test_both_speeds_in_this_cell(self):
        self.expect("stem")
        self.expect(None, orders=True)
        self.shown["passes"] = [sample(None, 2600, 128)]
        self.expect(None)
        self.shown["passes"] = [sample(40, 2600, 128)]
        del self.lists["views"]["fastest"]
        self.expect(None)

    def test_five_percent_before_rounding(self):
        self.shown["passes"] = [sample(40.8, 2600, 128)]
        self.fast["passes"] = [sample(42.84, 3000, 128)]
        self.expect(None)
        self.fast["passes"] = [sample(42.8400001, 3000, 128)]
        self.expect("stem", speed="42.84 tokens/s")

    def test_digits_and_unit_as_on_the_page(self):
        self.lists["measures"][REPLY].update(digits=[[99.95, 0], [0, 1]], unit="per second")
        self.fast["passes"] = [sample(99.9499999, 3000, 128)]
        self.expect("stem", speed="100 per second")

    def test_another_release_needs_another_file_or_program(self):
        self.shown.update(release="r2", order=[2])
        self.lists["releases"]["reed", "r1"] = dict(label="first")
        self.fast.update(began="2026-01-31")
        self.expect("Reed first and stem", ground="first on Jan 31, 2026")
        self.fast["file"]["mark"] = "leaf"
        self.expect(None)
        self.lists["files"]["frond"].update(mark="leaf", also=["name:old"])
        self.fast["file"]["mark"] = "name:old"
        self.lists["answers"]["name:old"] = dict(ok=True)
        self.expect(None)

    def test_two_programs_in_same_day(self):
        self.fast.update(program="other")
        self.fast["file"]["mark"] = "leaf"
        self.expect(None, "day")
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        self.expect("Reed r1", "day")
        self.fast["file"].update(mark="stem", link="https://huggingface.co/grove/red%20finch/tree/main")
        self.expect("Reed r1 and grove/red finch", "day")

    def test_the_public_name(self):
        link = "https://huggingface.co/grove/finch/blob/{}/small/a%20file.bin"
        self.fast["file"].update(link=link.format("first"))
        self.expect("a file.bin")
        self.shown["file"].update(link=link.format("second"))
        self.expect("another file named a file.bin")
        self.fast["file"] = dict(mark="stem", name="recorded")
        self.expect("recorded")
        del self.fast["file"]["name"]
        self.expect("another file")

    def test_empty_part_of_a_link(self):
        for path in ("grove/finch/blob//other", "grove/finch/blob/main//other", "grove//tree/main",
                     "/grove/finch/tree/main", "grove/finch/blob/main/other/"):
            with self.subTest(path=path):
                self.fast["file"].update(link="https://huggingface.co/" + path)
                self.expect("stem")

    def test_passes_of_the_faster_number(self):
        self.lists["machines"]["tulip"]["complete"] = {"*": dict(launches=1, passes=3)}
        passes = self.fast["passes"]
        self.expect("stem", ground="r1 on Feb 1, 2026; 1 of 3 passes")
        self.fast["passes"] = passes * 2
        self.expect("stem", ground="r1 on Feb 1, 2026; 2 of 3 passes")
        # A pass that timed another measure alone says nothing for this speed.
        self.fast["passes"] = passes + [sample(None, 3000, 128)]
        self.expect("stem", ground="r1 on Feb 1, 2026; 1 of 3 passes")
        self.fast["passes"] = passes + [sample(None, 3000, 128)] * 2
        self.expect("stem", "day", ground="r1 on Feb 1, 2026; 1 of 3 passes")
        self.fast["passes"] = passes * 3
        self.expect("stem", "day")

    def test_too_few_runs_and_no_answer_check(self):
        self.fast.update(release="r2", order=[2])
        self.fast["file"].update(mark="twig")
        self.expect("Reed r2 and stem", "day", ground="r2 on Feb 1, 2026; answers not checked")
        self.lists["machines"]["tulip"]["complete"] = {"*": dict(launches=1, passes=3)}
        self.expect("Reed r2 and stem", "day", ground="r2 on Feb 1, 2026; 1 of 3 passes; answers not checked")
        self.lists["machines"]["tulip"]["complete"] = {"*": dict(launches=2, passes=1)}
        self.expect("Reed r2 and stem", "day", ground="r2 on Feb 1, 2026; 1 of 2 runs; answers not checked")

    def test_answers_counted_and_not_compared(self):
        self.lists["answers"]["stem"] = dict(self.lists["answers"]["stem"], uncompared=True)
        self.expect("stem", ground="r1 on Feb 1, 2026; answers counted, not compared yet")

    def test_one_name_and_no_sure_mark(self):
        link = "https://huggingface.co/grove/finch/blob/first/one.bin"
        self.shown["file"].update(link=link)
        self.fast["file"].update(link=link)
        self.expect("another file named one.bin")
        for file in (self.shown["file"], self.fast["file"]):
            for weak in ("name:one.bin:12", "rev:first"):
                sure, file["mark"] = file["mark"], weak
                self.lists["answers"][weak] = dict(ok=True)
                self.expect(None)
                file["mark"] = sure
        self.fast["file"].update(mark="name:one.bin:12", link=link.replace("one", "two"))
        self.expect("two.bin")

    def test_without_an_order(self):
        self.shown["order"] = self.fast["order"] = None
        self.expect("stem", ground="r1 on Feb 1, 2026; not a release")

    def test_release_without_a_label(self):
        self.fast.update(release="build-ABCDEF0123456789abcd-1234567890abcdefabcdef")
        self.shown.update(release="r2", order=[2])
        self.expect("Reed build-ABCDEF012-123456789 and stem", ground="build-ABCDEF012-123456789 on Feb 1, 2026")

    def test_release_as_the_page_names_it(self):
        self.shown.update(release="r2", order=[2])
        self.lists["short_names"] = {"reed": dict(runtime="reed", program="read", release="r*", label="build *")}
        self.expect("Reed build 1 and stem", ground="build 1 on Feb 1, 2026")
        # A name shared by two releases is dropped on the page.
        self.lists["short_names"]["reed"]["label"] = "same"
        self.expect("Reed r1 and stem")

    def test_only_a_timed_speed_and_unspoiled_answers(self):
        self.lists["asides"] = {"bad": dict(id="bad", label="bad", spoiled=True, views=[])}
        self.expect("stem")
        self.fast.update(asides=["bad"])
        self.expect(None)
        self.fast.update(asides=[])
        for value in (estimate(60, 59, 61), dict(v=60, how="outside")):
            self.fast["passes"] = [sample(value, 3000, 128)]
            self.expect(None)

    def test_failed_answers_even_if_shown(self):
        # Give Fastest the shared day so that it can show a file that failed.
        self.lists["views"]["fastest"].update(one_day=True, pick="newest")
        self.other = run("other", "ash")
        self.expect("stem")
        self.fast["file"]["mark"] = "bark"
        self.expect(None)
        self.fast["file"]["mark"] = "stem"
        self.fast["passes"] = [sample(None, 3000, 128)]
        self.expect(None)

    def test_place_before_an_untimed_file(self):
        self.lists["words"] = read_lists.read(NEXT / "lists")["words"]
        self.lists["forms"] = {"other": dict(FORM, other="twig")}
        self.shown.update(context=None)
        view = self.expect("stem")
        cell = for_page.place(view, self.lists, [])["rows"][0]["cells"]["reed"]
        self.assertEqual(len(cell["beside"]["newest"]), 3)
        faster, untimed, last = cell["beside"]["newest"]
        self.assertEqual(view["numbers"][str(faster.pop("number"))]["file"]["mark"], "stem")
        self.assertEqual(faster, dict(text=FASTER + "60.00 tokens/s with stem",
                                      measure=REPLY, ground="r1 on Feb 1, 2026", head=True, letter=True))
        self.assertEqual(untimed, dict(WORD, head=True, letter=True))
        self.assertEqual(last["text"], "context not recorded")


class Untimed(Plain):
    def setUp(self):
        super().setUp()
        self.form = FORM.copy()
        self.lists["forms"] = {"other": self.form}
        self.shown_run = run("shown", release=2, day="2026-02-02", passes=[sample(50, 2600, 128)] * 2)

    def expect(self, wanted, *xs):
        view, _, where = self.table([self.shown_run, *xs])
        self.assertEqual(len(view["numbers"]), len(xs) + 1)
        cell, = [r["cells"]["reed"] for r in view["rows"] if where["shown"][0] in r["cells"].get("reed", {}).get("all", [])]
        self.assertTrue({"newest", "fastest"} <= cell["show"].keys())
        for mode in cell["show"]:
            self.assertEqual(cell["show"][mode][REPLY], where["shown"][0])
            self.assertEqual(words(cell, mode), wanted, mode)
        return view

    def test_a_any_number_here_counts(self):
        self.lists["machines"]["tulip"]["complete"] = {"*": dict(launches=1, passes=2)}
        self.form["other"] = ["twig", "stem"]
        for case in ({}, dict(bits="8"), dict(passes=[sample(60, 2000, 128)]),
                     dict(release=1, day="2026-02-01"), dict(apart="kept for Details")):
            with self.subTest(case=case):
                settings = dict(release=2, day="2026-02-02", passes=[sample(40, 3000, 128)] * 2) | case
                self.expect([], run("other", mark="stem", **settings))
        self.expect([WORD])

    def test_b_a_number_elsewhere_does_not_count(self):
        for elsewhere in (dict(machine="daisy"), dict(task="song"), dict(runtime="ash"),
                          dict(processor="root"), dict(model="hawk")):
            with self.subTest(elsewhere=elsewhere):
                self.expect([WORD], run("other", mark="stem", day="2026-02-02", **elsewhere))

    def test_c_the_file_itself(self):
        self.form.update(file="*", other=["stem", "twig"])
        self.expect([WORD])
        self.shown_run["file"]["mark"] = "stem"
        self.expect([])

    def test_another_mark_of_the_same_file(self):
        file = self.lists["files"]["frond"]
        file["also"] = [*file["also"], "name:org/repo/old"]
        for mark in (file["mark"], file["also"][0]):
            self.form["other"] = mark
            self.expect([WORD])
            for timed in (file["mark"], *file["also"]):
                with self.subTest(mark=mark, timed=timed):
                    self.expect([], run("other", mark=timed))
            for failed in (file["mark"], file["also"][0]):
                with self.subTest(mark=mark, failed=failed):
                    self.lists["answers"][failed] = dict(ok=False)
                    self.expect([])
                    self.form["other"] = [mark, "twig"]
                    self.expect([WORD])
                    self.form["other"] = mark
                    del self.lists["answers"][failed]

    def test_a_launch_without_a_number_does_not_count(self):
        broken = run("other", mark="stem", passes=[])
        view, _, where = self.table([self.shown_run, broken])
        self.assertIsInstance(where["other"], str)
        self.assertEqual(words(view["rows"][0]["cells"]["reed"], "newest"), [WORD])

    def test_newest_count_overrules_old_names(self):
        file = self.lists["files"]["frond"]
        primary, alias = file["mark"], file["also"][0]
        self.form["other"] = alias
        old = "results/school-maths/2026-12-26/first.jsonl"
        new = "results/school-maths/2026-12-31/second.jsonl"
        for mark, other in ((primary, alias), (alias, primary)):
            self.lists["answers"][mark] = dict(ok=True, count=new)
            for older in (dict(ok=False), dict(ok=False, count=old)):
                self.lists["answers"][other] = older
                self.expect([WORD])
            self.lists["answers"][mark].update(ok=False)
            self.lists["answers"][other].update(ok=True)
            self.expect([])

    def test_timing_by_name_or_revision_on_a_second_line(self):
        file = self.lists["files"]["frond"]
        marks = ["name:org/repo/file", "rev:org/repo@ref/file"]
        self.lists["files"]["with-draft"] = dict(file, id="with-draft", also=marks, **{"with": {"draft": "helper"}})
        self.form["other"] = file["also"][0]
        self.expect([WORD])
        for mark in marks:
            self.expect([], run("other", mark=mark))

    def test_wildcard_covers_only_compatible_runtimes(self):
        self.form.update(runtime="*", other=self.lists["files"]["frond"]["mark"])
        self.expect([WORD])
        self.lists["runtimes"]["reed"]["kinds"] = ["branch"]
        self.expect([])

    def test_d_one_name_for_two_models(self):
        self.lists["forms"]["hawk"] = dict(FORM, id="hawk", model="hawk", other=["twig"], says="faster on Tulip")
        view = self.expect([WORD], run("hawk", model="hawk"))
        row, = [r for r in view["rows"] if r["model"] == "hawk"]
        for mode in ("newest", "fastest"):
            self.assertEqual(words(row["cells"]["reed"], mode), [dict(WORD, ground="faster on Tulip")])

    def test_e_failed_answers(self):
        self.form["other"] = "bark"
        self.expect([])
        for other in ("stem", "twig"):
            self.form["other"] = ["bark", other]
            self.expect([WORD])

    def test_f_orders_pass_over_the_line(self):
        xs = [run("one", speed=10), run("two", "ash", speed=30)]
        old = {k: v for k, v in FORM.items() if k not in ("other", "name")}
        for forms in ({}, {"old": dict(old, id="old", file="*", says="was quicker elsewhere")}):
            self.lists["forms"] = forms
            before = serialized(self.table(xs, orders=True))
            self.lists["forms"] = {"other": self.form, **forms}
            self.assertEqual(serialized(self.table(xs, orders=True)), before)

    def test_only_the_measure_shown_by_that_number(self):
        self.form.update(machine="kind:Bud", processor="iris", task="verse")
        self.lists["forms"].update(later=dict(self.form, says="a later ground"),
                                   total=dict(self.form, measure=TOTAL, says="a shorter time"),
                                   never=dict(self.form, measure=PROMPT))
        xs = [self.shown_run, run("old", speed=80, mark="twig")]
        self.lists["answers"]["twig"] = dict(ok=True)
        cell = self.table(xs)[0]["rows"][0]["cells"]["reed"]
        self.assertEqual(words(cell, "newest"), [WORD])
        self.assertEqual(words(cell, "fastest"), [])

    def test_two_programs_supply_different_measures(self):
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        self.form.update(measure="*", other="twig")
        self.lists["forms"]["second"] = dict(self.form, id="second", file="stem", measure=REPLY, says="on Iris")
        a = run("prompt", passes=[sample(50, 2600, 128, prefill_tps=100)])
        b = run("reply", program="other", mark="stem", passes=[sample(60, 3000, 128, prefill_tps=90)])
        view, _, where = self.table([a, b])
        cell = view["rows"][0]["cells"]["reed"]
        self.assertEqual(cell["show"]["fastest"], {PROMPT: where["prompt"][0], REPLY: where["reply"][0], TOTAL: where["reply"][0]})
        self.assertEqual(words(cell, "fastest"), [dict(WORD, ground="on Iris")])
        self.assertEqual(words(self.table([a])[0]["rows"][0]["cells"]["reed"], "fastest"), [dict(WORD)])

    def test_no_reply_speed_no_sentence(self):
        for measure in ("*", REPLY, TOTAL):
            self.form["measure"] = measure
            view, _, where = self.table([run("a", speed=None)])
            cell = view["rows"][0]["cells"]["reed"]
            self.assertNotIn(REPLY, cell["show"]["newest"])
            self.assertEqual(words(cell, "newest"), [])

    def test_every_field_has_to_fit(self):
        for field, value in dict(runtime="ash", processor="root", machine="kind:Petal", model="hawk",
                                 task="song", file="twig", measure=PROMPT).items():
            with self.subTest(field=field):
                self.lists["forms"] = {"other": dict(FORM, **{field: value})}
                self.expect([])
        self.lists["forms"] = {"other": dict(FORM, runtime="*", model="*", file="*", measure="*")}
        self.expect([WORD])

    def test_ground_and_place(self):
        self.lists["words"] = read_lists.read(NEXT / "lists")["words"]
        self.shown_run.update(context=None)
        view = self.expect([WORD])
        cell = view["rows"][0]["cells"]["reed"]
        self.assertEqual(cell["beside"]["newest"], [WORD, "context not recorded"])
        written = for_page.place(view, self.lists, [])
        self.assertEqual(placed(view, written, self.lists), [])
        written["made"]["at"] = "2026-03-01T00:00:00Z"
        note, = words(written["rows"][0]["cells"]["reed"], "newest")
        self.assertEqual(note, dict(WORD, head=True, letter=True))
        self.assertEqual(contract.faults(written), [])
        for wrong in ("", 42):
            note["ground"] = wrong
            self.assertTrue(any("ground" in s for s in contract.faults(written)))


class Forms(Folder):
    def test_bad_forms_leave_a_working_page(self):
        seed = json.loads((LISTS / "two_macs/mac.json").read_bytes())[0]
        records, page = self.root / "records", self.root / "page"
        (records / "one").mkdir(parents=True)
        self.put("a", seed, folder=records / "one")
        args = ["--records", str(records), "--out", str(page), "--lists", str(self.mine)]
        form = next(iter(read_lists.read(NEXT / "lists")["forms"].values()))
        path = self.put("forms", "{", dict(form, id="bad", file="unknown"), dict(form, id="repeated", also=["repeated"]),
                        dict(form, id="valid"), folder=self.mine)
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            status = make.main(args)
        self.assertEqual(status, 0, err.getvalue())
        self.assertTrue((page / "index.html").is_file())
        for n in (1, 2, 3):
            self.assertIn(f"{path}:{n}:", err.getvalue())
        checked = column.read(NEXT / "lists", self.mine)
        self.assertNotIn("bad", checked["forms"])
        self.assertNotIn("repeated", checked["forms"])
        self.assertIn("valid", checked["forms"])
        self.put("tasks", "{", folder=self.mine)
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            self.assertNotEqual(make.main(args), 0)
        self.assertIn("tasks.jsonl:1:", err.getvalue())
        with self.assertRaisesRegex(ValueError, "tasks.jsonl"):
            column.read(NEXT / "lists", self.mine)

    def test_h_the_bad_line_is_named_and_left_out(self):
        mark = "sha256:" + "1" * 64
        valid = dict(FORM, file="*", other=mark)
        for key, value in (("file", "unknown"), ("other", "unknown"), ("other", [mark, "unknown"]), ("other", []),
                           ("other", None), ("other", [None]), ("name", None), ("name", ""),
                           ("name", "  "), ("name", 4), ("name", "4 bit"), ("times", 1.2),
                           ("times", None), ("says", None), ("says", ""), ("says", "  "), ("measure", "*"), ("measure", TOTAL),
                           ("release", "r1"), ("build", "gpu"), ("model", "*"), ("model", "hawk")):
            with self.subTest(key=key, value=value):
                bad = dict(valid, id="bad")
                if value is None:
                    del bad[key]
                else:
                    bad[key] = value
                path = self.put("forms", valid, bad)
                lists = read_lists.read(LISTS, self.root)
                self.assertEqual(list(lists["forms"]), ["other"])
                fault, = lists.faults
                self.assertIn(f"{path}:2:", fault)
                self.assertIn(key, fault)
                if "unknown" in str(value):
                    self.assertIn("unknown", fault)

    def test_marks_kinds_and_a_list_of_marks(self):
        mark, alias = ("sha256:" + c * 64 for c in "12")
        self.put("forms", dict(FORM, file=mark, machine="kind:Windows", other=[alias]),
                 dict(FORM, id="second", file="*", machine="kind:Bud", other=mark))
        lists = read_lists.read(LISTS, self.root)
        self.assertEqual(lists.faults, [])
        self.assertFalse(any("forms.jsonl" in s for s in lists.notes))
        self.assertEqual(list(lists["forms"]), ["other", "second"])

    def test_a_private_file_is_not_offered(self):
        mark = "sha256:" + "1" * 64
        file, = [line for line in read_lists.read(LISTS)["files"].values() if line["mark"] == mark]
        self.put("files", dict(file, public=False))
        self.put("forms", dict(FORM, file="*", other=mark))
        lists = read_lists.read(LISTS, self.root)
        self.assertEqual(list(lists["forms"]), [])
        self.assertIn("not public", lists.faults[-1])

    def test_other_must_load_in_the_named_runtime(self):
        from types import SimpleNamespace
        shared = read_lists.read(NEXT / "lists")
        form = next(f for f in shared["forms"].values() if "other" in f and f["runtime"] == "llama.cpp")
        wrong = next(f for f in shared.files_for("litert-lm", form["model"]) if f.get("public") is not False)
        path = self.put("forms", dict(form, id="valid"), dict(form, id="bad", other=wrong["mark"]),
                        dict(form, id="mixed", other=[form["other"][0], wrong["also"][0]]))
        built = make.lists_for(SimpleNamespace(lists=[self.root]))
        for lists in (built, column.read(NEXT / "lists", self.root)):
            self.assertIn("valid", lists["forms"])
            self.assertNotIn("bad", lists["forms"])
            self.assertNotIn("mixed", lists["forms"])
        for n in (2, 3):
            self.assertTrue(any(f"{path}:{n}:" in s and "other" in s and "llama.cpp" in s and wrong["kind"] in s
                                for s in built.notes))


if __name__ == "__main__":
    unittest.main()
