"""A table that shows numbers and their conditions, and says of no two which is ahead."""
from copy import deepcopy
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.check import stand_in, table as audit
from next.fields import CIRCLES, GARBLED, UNCOMPARED
from next.tests.test_choose import FIRST, LISTS, NEXT, PROMPT, REPLY, TOTAL, choose, estimate, read_lists, run, sample

COMPARED = {"best", "best_in", "beside_in", "gap", "open", "undecided", "unordered", "refused"}


def keys(x):
    if isinstance(x, dict):
        yield from x
        for v in x.values():
            yield from keys(v)
    elif isinstance(x, list):
        for v in x:
            yield from keys(v)


class Plain(unittest.TestCase):
    def setUp(self):
        self.lists = read_lists.read(LISTS)
        self.lists["tasks"]["verse"].update(tokens=128, prompt_tokens=20)
        self.lists["sets"] = {day: dict(id=day) for day in ("2026-02-03", "2026-02-02", "2026-02-01")}         # the newest first, as the reader lists them

    def table(self, launches, **options):
        options = dict(fastest_by="reply", orders=False) | options
        made = choose(deepcopy(launches), self.lists, options, dict(at="2026-03-01", source="records"))
        # The check has a program of its own for the choice and the words, and finds the same.
        inputs = stand_in.produce(deepcopy(launches), self.lists, options)[2]
        self.assertEqual([f["text"] for f in audit.faults(launches, self.lists, *made[:2], inputs, options, today=False)], [])
        return made

    def shown(self, launches, mode="fastest", **options):
        """{measure: the launch whose number stands there}, the same for every order of the launches"""
        answers = []
        for seed in range(4):
            xs = list(launches)
            random.Random(seed).shuffle(xs)
            view, _, where = self.table(xs, **options)
            names = {where[x["id"]][0]: x["id"] for x in xs if isinstance(where[x["id"]], list)}
            cell = view["rows"][0]["cells"][launches[0]["runtime"]]
            answers.append({m: names[i] for m, i in cell["show"][mode].items()})
        self.assertTrue(all(a == answers[0] for a in answers))
        return answers[0]


class Columns(Plain):
    def test_numbers_for_details_alone_give_other_rows_no_cell(self):
        xs = [run("shown"), run("kept", "ash", model="hawk", apart="kept for Details")]
        cells = {r["model"]: r["cells"] for r in self.table(xs)[0]["rows"]}
        self.assertEqual({model: list(c) for model, c in cells.items()}, {"finch": ["reed"], "hawk": ["reed", "ash"]})
        self.assertNotIn("show", cells["hawk"]["ash"])
        self.assertEqual(len(cells["hawk"]["ash"]["all"]), 1)


class Fastest(Plain):
    def two(self):
        """One is quicker at the whole reply, the other writes faster and waits longer for its first token."""
        return (run("whole", release=2, passes=[sample(50, 2600, 128, ttft_ms=60, prefill_tps=900)]),
                run("speed", release=1, passes=[sample(60, 3200, 128, ttft_ms=900, prefill_tps=100)]))

    def test_the_reply_speed_decides(self):
        self.assertEqual(set(self.shown(self.two()).values()), {"speed"})
        self.assertEqual(set(self.shown(self.two(), fastest_by="time").values()), {"whole"})

    def test_the_newest_is_the_same_either_way(self):
        for by in ("reply", "time"):
            self.assertEqual(set(self.shown(self.two(), "newest", fastest_by=by).values()), {"whole"})

    def test_a_faster_one_without_checked_answers(self):
        """bark failed its check, and nobody checked twig: it may stand only where it is the newest."""
        whole, speed = self.two()
        for mark in ("bark", "twig"):
            with self.subTest(mark=mark):
                speed["file"]["mark"] = mark
                speed.update(set="2026-02-02", day="2026-02-02", start="2026-02-02T01:00:00Z")          # a day on which nothing else ran
                self.assertEqual(set(self.shown((whole, speed)).values()), {"whole"})
        speed.update(release="r3", order=[3])
        self.assertEqual(set(self.shown((whole, speed)).values()), {"speed"})

    def test_equal_speeds(self):
        old, new = (run(f"r{k}", release=k, day=f"2026-02-0{k}", passes=[sample(50, 3000 + k, 128)]) for k in (1, 2))
        self.assertEqual(set(self.shown((old, new)).values()), {"r2"})
        late = run("late", release=1, day="2026-02-03", mark="stem", passes=[sample(50, 3009, 128)])
        self.assertEqual(set(self.shown((old, new, late)).values()), {"late"})

    def test_of_two_that_print_the_same_speed(self):
        """The older one says nothing of itself. The newer one is faster by less than a reader sees, and what it says beside its speed puts it behind."""
        self.lists["measures"][REPLY]["digits"] = 1
        self.lists["asides"] = {"odd": dict(id="odd", label="odd", views=[]), "calm": dict(id="calm", label="calm", views=[]),
                                "late": dict(id="late", label="late", views=[], measures=[PROMPT])}
        self.lists["words"] = {"calm": dict(text="calm", place="details"), "odd": dict(text="odd", place="head")}
        for speed, old, new, shown in ((40.04, [], ["odd"], "old"), (40.06, [], ["odd"], "new"), (40.04, [], ["calm"], "new"), (40.04, [], ["late"], "new"),
                                       (40.04, ["odd"], ["odd"], "new"), (40.04, ["odd"], ["odd", "calm"], "new"), (40.04, ["calm"], ["odd"], "old")):
            with self.subTest(speed=speed, old=old, new=new):
                xs = [run("old", speed=40.01, asides=old), run("new", speed=speed, asides=new, release=2, day="2026-02-02")]
                self.assertEqual(self.shown(xs)[REPLY], shown)
                self.assertEqual(self.shown(xs, "newest")[REPLY], "new")
        self.assertEqual(self.shown([run("old", speed=40.01), run("new", speed=40.04, context=None, release=2, day="2026-02-02")])[REPLY], "old")

    def test_the_printed_speed_is_that_of_the_page(self):
        """The page gets seven digits, and from 99.95 on it prints none behind the point: 99.949999 stands there as 99.95 and prints 100."""
        self.lists["measures"][REPLY]["digits"] = [[99.95, 0], [0, 1]]
        self.lists["asides"] = {"odd": dict(id="odd", label="odd", views=[])}
        for speed, shown in ((99.9499999, "odd"), (99.9449, "clean")):
            with self.subTest(speed=speed):
                self.assertEqual(self.shown([run("clean", speed=99.91), run("odd", speed=speed, asides=["odd"], mark="stem")])[REPLY], shown)

    def test_without_a_list_of_measures(self):
        del self.lists["measures"]
        view, _, where = choose([run("slow", speed=40.01), run("fast", speed=40.04, mark="stem")], self.lists, dict(fastest_by="reply", orders=False), dict(at="2026-03-01", source="records"))
        self.assertEqual(view["rows"][0]["cells"]["reed"]["show"]["fastest"][REPLY], where["fast"][0])

    def test_every_set_of_every_program_takes_part(self):
        """The best of the first program has a note more than the set of the second. Its next one has another note, so the speed decides between those two."""
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        self.lists["measures"][REPLY]["digits"] = 1
        self.lists["asides"] = {k: dict(id=k, label=k, views=[]) for k in ("odd", "fell", "own")}
        xs = [run("a", speed=40.04, asides=["odd", "fell"], release=2, day="2026-02-02"), run("b", speed=40.03, asides=["own"]),
              run("c", program="other", speed=40.01, asides=["odd"])]
        for orders in (False, True):
            self.assertEqual(self.shown(xs, orders=orders)[REPLY], "b")

    def test_a_package_is_no_remark(self):
        """Of two that print the same speed the newer one is shown, whatever packages ran it."""
        self.lists["runtimes"]["reed"]["programs"] = {"linux-x64": dict(python=["reed", "read", "helper"])}
        self.assertEqual(self.shown([run("old", speed=40, packages={"reed": "1"}), run("new", speed=40, packages={"reed": "2", "read": "3", "helper": "5"}, release=2, day="2026-02-02")])[REPLY], "new")

    def test_two_programs_that_print_the_same_speed(self):
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        self.lists["measures"][REPLY]["digits"] = 1
        self.lists["asides"] = {"odd": dict(id="odd", label="odd", views=[])}
        for speed, shown in ((40.04, "a"), (40.06, "b")):
            with self.subTest(speed=speed):
                self.assertEqual(self.shown([run("a", speed=40.01), run("b", program="other", speed=speed, asides=["odd"])])[REPLY], shown)

    def test_two_programs(self):
        """Each program names its fastest writer. Either can give a speed or the first token. The whole time stays with the number of the cell."""
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        a = run("a", passes=[sample(50, 2600, 128, prefill_tps=100, ttft_ms=100)])
        late = run("late", mark="stem", passes=[sample(45, 2000, 128, prefill_tps=900, ttft_ms=10)])
        b = run("b", program="other", passes=[sample(60, 3000, 128, prefill_tps=90, ttft_ms=200)])
        self.assertEqual(self.shown((a, late, b)), {REPLY: "b", PROMPT: "a", FIRST: "a", TOTAL: "b"})
        self.assertEqual(self.shown((a, late)), dict.fromkeys((REPLY, PROMPT, FIRST, TOTAL), "a"))

    def test_no_reply_speed_at_all(self):
        a, b = (run(name, release=k, passes=[sample(None, total, 128)]) for name, k, total in (("a", 1, 2000), ("b", 2, 3000)))
        for by in ("reply", "time"):
            self.assertEqual(self.shown((a, b), fastest_by=by), {TOTAL: "a"})

    def test_some_without_a_reply_speed(self):
        a = run("a", release=1, passes=[sample(None, 1000, 128)])
        b = run("b", release=2, passes=[sample(40, 3000, 128)])
        self.assertEqual(set(self.shown((a, b)).values()), {"b"})

    def test_too_few_runs_stand_behind(self):
        self.lists["machines"]["tulip"]["complete"] = {"*": dict(launches=1, passes=2)}
        full = run("full", release=2, passes=[sample(40, 3000, 128)] * 2)
        short = run("short", release=1, passes=[sample(60, 2000, 128), sample(None, 2000, 128)])
        self.assertEqual(self.shown((full, short))[REPLY], "full")

    def test_a_wrong_speed_stands_behind(self):
        self.lists["asides"] = {"odd": dict(id="odd", label="odd", wrong=True, measures=[REPLY])}
        good, odd = run("good", passes=[sample(40, 3000, 128)]), run("odd", passes=[sample(60, 2000, 128)], asides=["odd"], mark="stem")
        self.assertEqual(self.shown((good, odd))[REPLY], "good")

    def test_exact_reply(self):
        slow = run("new", day="2026-02-02", release=2, speed=40.000001)
        fast = run("old", speed=40.000002)
        self.assertEqual(self.shown((fast, slow))[REPLY], "old")

    def test_memory_with_the_writer(self):
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        a = run("a", passes=[sample(40, 2000, 128, memory_mb=100)])
        b = run("b", program="other", passes=[sample(60, 3000, 128, memory_mb=200)])
        self.assertEqual(self.shown((a, b)), {REPLY: "b", TOTAL: "b", "memory_mb": "b"})

    def test_speed_launch_count(self):
        self.lists["machines"]["tulip"]["complete"] = {"*": dict(launches=2)}
        xs = [run("a"), run("b", hour=2), run("c", release=2, day="2026-02-02", speed=60),
              run("d", release=2, day="2026-02-02", speed=None)]
        view, _, where = self.table(xs)
        short, = where["c"]
        self.assertEqual(view["numbers"][str(short)]["uncoloured"], ["passes"])
        self.assertEqual(view["rows"][0]["cells"]["reed"]["show"]["fastest"][REPLY], where["a"][0])


class NoOrders(Plain):
    def several(self):
        return [run(f"{r}{k}", r, release=k, day=f"2026-02-0{k}", passes=[sample(40 + 7 * k + n, 3000 - 100 * n, 128, ttft_ms=50 + n, prefill_tps=500 + n)])
                for n, r in enumerate(("reed", "ash", "birch")) for k in (1, 2)]

    def test_nothing_is_compared(self):
        view, pairs, _ = self.table(self.several())
        self.assertEqual((pairs, view["widths"]), ([], []))
        self.assertNotIn("orders", view)
        found = {k for row in view["rows"] for k in keys(row)}
        for cell in view["rows"][0]["cells"].values():
            self.assertFalse(cell.get("best"))
        self.assertFalse(found & (COMPARED - {"best"}))

    def test_with_the_option(self):
        view, pairs, _ = self.table(self.several(), orders=True)
        self.assertIs(view["orders"], True)
        self.assertTrue(pairs)
        self.assertTrue(any(c["best"] for c in view["rows"][0]["cells"].values()))

    def test_the_same_numbers_stand_either_way(self):
        plain, full = (self.table(self.several(), orders=o)[0] for o in (False, True))
        self.assertEqual([[c["show"] for c in r["cells"].values()] for r in plain["rows"]],
                         [[c["show"] for c in r["cells"].values()] for r in full["rows"]])
        self.assertEqual(plain["numbers"].keys(), full["numbers"].keys())

    def test_what_a_number_says_of_itself_stays(self):
        xs = [run("new", release=2, passes=[sample(40, 3000, 128)]), run("old", release=1, passes=[sample(60, 2500, 128)])]
        view = self.table(xs)[0]
        self.assertIn("older release", view["rows"][0]["cells"]["reed"]["beside"]["fastest"])

    def test_a_number_that_was_passed_over(self):
        """That a faster number was left out is said only where orders are. That a newer one was left out is said in both."""
        self.lists["asides"] = {"odd": dict(id="odd", label="odd", views=["*"])}
        def said(orders, mode, **held):
            xs = [run("shown", release=2, passes=[sample(40, 3000, 128)]), run("held", passes=[sample(60, 2000, 128)], **held)]
            words = self.table(xs, orders=orders)[0]["rows"][0]["cells"]["reed"].get("beside", {}).get(mode, ())
            return [w for w in map(str, words) if "one is not shown" in w]
        for orders in (False, True):
            with self.subTest(orders=orders):
                self.assertEqual(bool(said(orders, "fastest", asides=["odd"])), orders)
                self.assertTrue(said(orders, "newest", release=2, day="2026-02-02", mark="twig"))

    def test_a_set_with_one_word_more_stands_behind(self):
        """Every set has a word that holds it back. One set has another word too, so it stands behind the first although it is faster. With a word each, the time decides."""
        lines = [dict(id="heat", label="heat", views=["*"]), dict(id="trial", label="trial", views=["newest"]), dict(id="odd", label="odd", views=["*"])]
        self.lists["asides"] = {line["id"]: line for line in lines}
        slow, fast = [sample(40, 3000, 128)], [sample(60, 2000, 128)]
        for one, two, newest, fastest in ((["heat"], ["heat", "trial"], "one", "two"), (["heat"], ["odd"], "two", "two"),
                                          (["heat", "odd"], ["odd", "trial"], "two", "two"), (["heat"], ["heat", "odd"], "one", "one")):
            with self.subTest(one=one, two=two):
                view, _, where = self.table([run("one", asides=one, passes=slow, settings=dict(threads=2)), run("two", asides=two, passes=fast, settings=dict(threads=4))])
                shown = view["rows"][0]["cells"]["reed"]["show"]
                self.assertEqual((shown["newest"][REPLY], shown["fastest"][REPLY]), (where[newest][0], where[fastest][0]))

    def test_a_word_more_between_two_programs(self):
        """The faster program has the word of the other one and a second one. Neither its speed nor its whole time stands before the other's."""
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        self.lists["asides"] = {k: dict(id=k, label=k, views=["*"]) for k in ("heat", "trial")}
        for one, two, shown in ((["heat"], ["heat", "trial"], "one"), ([], ["trial"], "one"), (["heat"], ["trial"], "two"), (["heat"], ["heat"], "two")):
            with self.subTest(one=one, two=two):
                view, _, where = self.table([run("one", asides=one, passes=[sample(40, 3000, 128)]), run("two", program="other", asides=two, passes=[sample(80, 1500, 128)])])
                self.assertEqual(view["rows"][0]["cells"]["reed"]["show"], {v: {m: where[shown][0] for m in (REPLY, TOTAL)} for v in ("newest", "fastest")})

    def test_a_later_set_with_a_word_more_is_no_repeat(self):
        """The later one says of one more setting how it was, so it could stand for the first. It has all of its words and another one, so it does not."""
        self.lists["asides"] = {k: dict(id=k, label=k, views=["*"]) for k in ("heat", "trial", "odd")}
        for asides, shown in ((["heat", "trial"], "first"), (["heat"], "later"), (["odd"], "later")):
            with self.subTest(asides=asides):
                later = run("later", asides=asides, hour=5, session="s2", passes=[sample(80, 1500, 128)], settings=dict(threads=2, switch="off"))
                xs = [run("first", asides=["heat"], passes=[sample(40, 3000, 128)], settings=dict(threads=2)), later]
                for v in ("newest", "fastest"):
                    self.assertEqual(set(self.shown(xs, v).values()), {shown})
                words = self.table(xs)[0]["rows"][0]["cells"]["reed"]["beside"]["newest"]
                self.assertEqual([w for w in words if "newer" in w], ["a newer one is not shown: trial"] if shown == "first" else [])

    def test_a_setting_that_somebody_chose_for_a_trial(self):
        """The usual setting stands before it in every view, although the trial is faster, also where both sets have the same other word."""
        lists = read_lists.read(NEXT / "lists")["asides"]
        self.lists["asides"] = {k: lists[k] for k in ("trial setting", "clock ceiling fell")}
        for other in ([], ["clock ceiling fell"]):
            usual = run("usual", asides=other, passes=[sample(12, 9000, 128)], settings=dict(library="both"))
            trial = run("trial", asides=[*other, "trial setting"], passes=[sample(24, 6000, 128)], settings=dict(library="one", switch="off"))
            with self.subTest(other=other):
                view, _, where = self.table([usual, trial])
                cell = view["rows"][0]["cells"]["reed"]
                self.assertEqual({v: cell["show"][v][REPLY] for v in ("newest", "fastest")}, dict.fromkeys(("newest", "fastest"), where["usual"][0]))
                self.assertIn(where["trial"][0], cell["all"])
                self.assertIn("trial setting", view["numbers"][str(where["trial"][0])]["words"])
                view, _, where = self.table([trial])
                self.assertEqual(view["rows"][0]["cells"]["reed"]["show"]["newest"][REPLY], where["trial"][0])
                self.assertIn("trial setting", view["rows"][0]["cells"]["reed"]["beside"]["newest"])

    def test_a_word_in_a_word_is_a_reason(self):
        """The sign of the line stands for a text here, and the two texts say different things."""
        self.lists["asides"] = {"started hot (*)": dict(id="started hot (*)", label="hot", views=[]), "odd": dict(id="odd", label="odd", views=["*"])}
        view = self.table([run("shown", asides=["started hot (fair)"]), run("held", day="2026-02-02", start="2026-02-02T01:00:00Z", asides=["odd", "started hot (critical)"])])[0]
        self.assertIn("a newer one is not shown: started hot (critical), odd", view["rows"][0]["cells"]["reed"]["beside"]["newest"])

    def test_a_number_in_a_word_is_no_reason_of_its_own(self):
        """Other programs ran beside both sets, and only how much differs: that is not why the newer one is left out."""
        self.lists["asides"] = {"used * cores": dict(id="used * cores", label="cores", views=[]), "odd": dict(id="odd", label="odd", views=["*"])}
        for word, wanted in (("used 1.4 cores", "a newer one is not shown: odd"), ("used 1.2 cores", "a newer one is not shown: odd")):
            view = self.table([run("shown", asides=["used 1.4 cores"]), run("held", day="2026-02-02", start="2026-02-02T01:00:00Z", asides=["odd", word])])[0]
            said = view["rows"][0]["cells"]["reed"]["beside"]["newest"]
            self.assertEqual([w for w in said if "one is not shown" in str(w)], [wanted])

    def marks(self, x, **options):
        view, _, where = self.table([x], **options)
        return view["numbers"][str(where[x["id"]][0])].get("uncoloured")

    def test_speeds_without_a_colour(self):
        self.lists["asides"] = {"it repeats": dict(id="it repeats", label="it repeats", spoiled=True), **{w: dict(id=w, label=w, spoiled=True) for w in (CIRCLES, GARBLED)}, "own build": dict(id="own build", label="own build")}
        self.lists["machines"]["tulip"]["complete"] = {"*": dict(launches=1, passes=2)}
        two = [sample(40, 3000, 128)] * 2
        cases = [(run("fine", passes=two), None), (run("unchecked", mark="twig", passes=two), ["unchecked"]), (run("own", asides=["own build"], passes=two), None),
                 (run("failed", mark="bark", passes=two), ["answers"]), (run("repeats", asides=["it repeats"], passes=two), ["answers"]),
                 (run("repeats, unchecked", mark="twig", asides=["it repeats"], passes=two), ["answers", "unchecked"]),
                 (run("short", passes=two[:1]), ["passes"]), (run("speed on one pass", passes=[two[0], sample(None, 3000, 128)]), ["passes"]),
                 (run("time on one pass", passes=[two[0], sample(40, None, 128)]), None),
                 (run("guess", passes=[sample(estimate(40, 39, 41), 3000, 128)] * 2), ["estimate"]),
                 (run("both", asides=["it repeats"], passes=two[:1]), ["answers", "passes"]),
                 (run("in circles", order_facts=dict(circles=True), passes=two), ["answers"]), (run("garbled", order_facts=dict(garbled=True), passes=two), ["answers"]),
                 (run("no speed", asides=["it repeats"], passes=[sample(None, 3000, 128)] * 2), None)]
        for x, wanted in cases:
            with self.subTest(x["id"]):
                self.assertEqual(self.marks(x), wanted)
                self.assertIsNone(self.marks(x, orders=True))

    def test_a_count_that_nothing_was_compared_with(self):
        """Its text stays, and it passes wherever a number is chosen. Only the colour waits, as for answers that nobody counted."""
        mark = run("a")["file"]["mark"]
        line = self.lists["answers"][mark]
        for more, wanted in ({}, None), (dict(uncompared=True), ["unchecked"]), (dict(uncompared=True, ok=False), ["answers"]):
            with self.subTest(more=more):
                self.lists["answers"][mark] = dict(line, ok=True, text="268 of 300 right") | more
                view, _, where = self.table([run("a")])
                n = view["numbers"][str(where["a"][0])]
                self.assertEqual((n.get("uncoloured"), n["answers"], n["checked"]), (wanted, "268 of 300 right", more.get("ok", True)))
                self.assertEqual(UNCOMPARED in n.get("words", []), wanted == ["unchecked"])
                self.assertNotIn("uncompared", n)
        self.lists["answers"][mark] = dict(line, ok=True, uncompared=True)
        view, _, where = self.table([run("a", asides=["it repeats"])], orders=True)
        self.assertNotIn("uncoloured", view["numbers"][str(where["a"][0])])

    def test_a_whole_time_says_the_length_of_another_reply(self):
        """128 tokens are asked for: a tenth more or less is not another length."""
        cases = [(1039, "for a reply of 1,039 tokens (128 asked)"), (140, None), (141, "for a reply of 141 tokens (128 asked)"), (128, None),
                 (116, None), (115, "for a reply of 115 tokens (128 asked)"), (100, "for a reply of 100 tokens (128 asked)"), (None, None)]
        for tokens, wanted in cases:
            for orders in (False, True):
                with self.subTest(tokens=tokens, orders=orders):
                    view, _, where = self.table([run("a", passes=[sample(40, 3000, tokens, ttft_ms=60)])], orders=orders)
                    words = view["numbers"][str(where["a"][0])].get("words", [])
                    self.assertEqual([w for w in words if "for a reply of" in w], ["Total time: " + wanted] if wanted else [])
                    for beside in view["rows"][0]["cells"]["reed"].get("beside", {"newest": []}).values():
                        self.assertEqual([w for w in beside if "for a reply of" in str(w)], [dict(measure=TOTAL, text=wanted)] if wanted else [])
        view, _, where = self.table([run("a", passes=[sample(40, 3000, 1039), sample(40, 3000, 1040)])])
        self.assertIn("Total time: for a reply of 1,040 tokens (128 asked)", view["numbers"][str(where["a"][0])]["words"])
        self.lists["tasks"]["verse"].update(tokens=100)
        for tokens, said in ((90, False), (110, False), (89, True), (111, True)):
            view, _, where = self.table([run("a", passes=[sample(40, 3000, tokens)])])
            self.assertEqual("for a reply of" in str(view), said, tokens)
        view, _, where = self.table([run("a", passes=[sample(40, 3000, 110), sample(40, 3000, 111)])])
        self.assertIn("for a reply of 111 tokens (100 asked)", str(view))         # 110.5 is over the tenth, before it is rounded for the text
        view, _, where = self.table([run("a", passes=[sample(40, None, 1039)])])
        self.assertNotIn("for a reply of", str(view))         # no whole time, so nothing to say of it

    def test_a_word_that_stands_beside_another_measure_too(self):
        """The prompt speed is wrong, and the reply speed only says so: it stays what it is in the choice and for the colour."""
        self.lists["asides"] = {"early": dict(id="early", label="early", compare=False, wrong=True, measures=[PROMPT], also_at=[REPLY])}
        early, late = run("early", set="2026-02-02", day="2026-02-02", start="2026-02-02T01:00:00Z", release=1, asides=["early"], passes=[sample(60, 3000, 128, prefill_tps=900)]), run("late", release=2)
        view, _, where = self.table([early, late])
        cell, i = view["rows"][0]["cells"]["reed"], where["early"][0]
        self.assertEqual(cell["show"]["fastest"][REPLY], i)
        self.assertEqual([w["measure"] for w in cell["beside"]["fastest"] if isinstance(w, dict) and w["text"] == "early"], [PROMPT, REPLY])
        self.assertNotIn("uncoloured", view["numbers"][str(i)])

    def test_a_reply_that_went_wrong_is_told_of_the_number(self):
        shipped = read_lists.read(NEXT / "lists")["asides"]
        for fact, word, orders in ((f, w, o) for f, w in (("circles", CIRCLES), ("garbled", GARBLED)) for o in (False, True)):
            with self.subTest(word, orders=orders):
                x = run("a", order_facts={fact: True})
                self.lists["asides"] = {word: dict(shipped[word], id=word)}
                view, _, where = self.table([x], orders=orders)
                self.assertEqual(word in view["numbers"][str(where["a"][0])].get("words", ()), not orders)
                self.assertEqual(any(word in str(w) for w in view["rows"][0]["cells"]["reed"].get("beside", {}).values()), not orders)

    def test_a_garbled_reply_gives_no_order_beside_a_clean_one(self):
        """The numbers stay. Two that are both garbled are compared, as two that both go round in circles are."""
        shipped = read_lists.read(NEXT / "lists")
        self.lists["asides"] = {GARBLED: dict(shipped["asides"][GARBLED], id=GARBLED)}
        self.lists["cautions"] = {k: v for k, v in shipped["cautions"].items() if v["fact"] == "own"}
        bad = dict(order_facts=dict(garbled=True), for_order=[dict(says=GARBLED, against=dict(garbled=False), measures=[REPLY, PROMPT, FIRST])])
        for mine, its, kept in ((bad, {}, True), ({}, bad, True), (bad, bad, False), ({}, {}, False)):
            with self.subTest(mine=bool(mine), its=bool(its)):
                view, pairs, _ = self.table([run("a", speed=50, **mine), run("b", "ash", speed=10, **its)], orders=True)
                self.assertEqual([view["numbers"][str(i)]["values"][REPLY]["v"] for i in (1, 2)], [50, 10])
                pair = next(p for p in pairs if (p["measure"], p["view"]) == (REPLY, "newest"))
                self.assertEqual((pair["order"], GARBLED in pair["why"]), ("open", True) if kept else ("a", False))
        # A garbled file and a mended one in one cell, measured in one set: the word stays with its own number, whichever came last.
        for newer, older in ((bad, {}), ({}, bad)):
            view, _, where = self.table([run("a", mark="leaf", hour=2, **newer), run("b", mark="twig", hour=1, **older)])
            numbers = [view["numbers"][str(where[x][0])] for x in "ab"]
            self.assertEqual([(GARBLED in n.get("words", ()), "answers" in n.get("uncoloured", ())) for n in numbers], [(bool(x), bool(x)) for x in (newer, older)])


if __name__ == "__main__":
    unittest.main()
