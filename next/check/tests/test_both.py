"""The two programs beside each other: small tables drawn by lot, and the cases that such tables brought up."""
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next.check import stand_in, table
from next.tests.test_choose import LISTS, choose, read_lists, run, sample

WORDS = ["heat", "trial", "odd", "calm"]
OPTIONS = dict(fastest_by="reply", orders=False)


def days_ago(n):
    return str(date(2026, 3, 1) - timedelta(days=n))


class BothPrograms(unittest.TestCase):
    def setUp(self):
        self.lists = read_lists.read(LISTS)
        self.lists["tasks"]["verse"].update(tokens=128, prompt_tokens=20)
        self.lists["machines"]["tulip"]["complete"] = {"*": dict(launches=1, passes=2)}
        self.say()

    def say(self, **views):
        self.lists["asides"] = {w: dict(id=w, label=w, views=views.get(w, ["*"])) for w in WORDS}

    def two_programs(self):
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]

    def shown(self, xs, view="fastest", wrong=None):
        """The set that each measure shows, once the check has found nothing."""
        xs = [dict(x, set=x.get("session", x["id"])) for x in xs]
        self.lists["sets"] = {x["set"]: dict(id=x["set"]) for x in sorted(xs, key=lambda x: x["start"], reverse=True)}
        made, pairs, where = choose(deepcopy(xs), self.lists, OPTIONS, dict(at="2026-03-01", source="records"))
        inputs = stand_in.produce(deepcopy(xs), self.lists, OPTIONS)[2]
        def problems(sheet):
            return [f["text"] for f in table.faults(xs, self.lists, sheet, pairs, inputs, OPTIONS, today=False)]
        self.assertEqual(problems(made), [])
        if wrong:
            changed = deepcopy(made)
            changed["rows"][0]["cells"]["reed"]["show"][view]["decode_tps"] = where[wrong][0]
            self.assertIn("shows selection", str(problems(changed)))
        self.made = made
        cells = made["rows"][0]["cells"]
        sets = {i: n["session"] for i, n in made["numbers"].items()}
        return {m: sets[str(i)] for m, i in cells["reed"]["show"].get(view, {}).items()} if "reed" in cells else {}

    def test_another_program_measured_the_same_file_again(self):
        a = run("a", program="read", passes=[sample(80, 1600, 128)] * 2)
        b = run("b", program="other", day="2026-02-02", passes=[sample(40, 3200, 128)] * 2)
        self.assertEqual(set(self.shown([a, b], "newest", wrong="a").values()), {"b"})
        self.assertEqual(set(self.shown([a, b]).values()), {"a"})
        busy = "other programs ran beside it"
        self.lists["asides"][busy] = dict(id=busy, label=busy, views=[])
        self.assertEqual(set(self.shown([a, dict(b, asides=[busy])], "newest").values()), {"b"})
        self.assertIn(busy, self.made["rows"][0]["cells"]["reed"]["beside"]["newest"])
        self.two_programs()
        self.assertEqual(set(self.shown([a, b], "newest", wrong="b").values()), {"a"})

    def test_a_later_number_that_does_not_replace_the_earlier_one(self):
        a = run("a", settings=dict(threads=2), passes=[sample(80, 1600, 128)] * 2)
        b = run("b", program="other", day="2026-02-02", passes=[sample(40, 3200, 128)] * 2)
        extra = dict(a, id="extra", source=["extra.json"], session="a", start="2026-02-01T02:00:00Z")
        half = dict(b, made_again="first", passes=b["passes"][:1])
        again = dict(half, id="again", source=["again.json"], session="b", made_again="again", start="2026-02-02T02:00:00Z")
        for case, xs in (("fewer runs", [a, extra, b]),
                         ("two short halves", [a, half, again]),
                         ("warning", [a, dict(b, asides=["heat"])]),
                         ("unnumbered releases", [dict(x, order=None, release=x["id"], release_day=a["day"]) for x in (a, b)]),
                         ("setting", [a, dict(b, settings=dict(threads=4))]),
                         ("file", [a, dict(b, file=dict(b["file"], mark="stem"))]),
                         ("draft", [a, dict(b, draft=dict(mark="twig", mode="on"))]),
                         ("same day", [a, dict(b, day=a["day"], start="2026-02-01T02:00:00Z")])):
            with self.subTest(case=case):
                self.assertEqual(set(self.shown(xs, "newest", wrong="b").values()), {"a"})

    def test_release_and_sampler_names_in_one_program_of_two(self):
        self.two_programs()
        a = run("a", release="0.21.0", order=[0, 21, 0], settings=dict(sampler="engine-default"),
                passes=[sample(80, 1600, 128, prefill_tps=700)] * 2)
        b = run("b", release="v0.21.0", order=a["order"], day="2026-02-02", passes=[sample(40, 3200, 128)] * 2)
        c = run("c", program="other", passes=[sample(30, 4300, 128, prefill_tps=500)] * 2)
        for sampler, winner in (("as the file or the engine sets it", "b"), ("model file: top-k 20", "b"), ("greedy", "a")):
            with self.subTest(sampler=sampler):
                shown = self.shown([a, dict(b, settings=dict(sampler=sampler)), c], "newest")
                self.assertEqual(shown, dict(decode_tps=winner, total_ms=winner, prefill_tps="a"))

    def test_prompt_clocks_come_from_the_passes_and_picks(self):
        self.lists["machines"]["tulip"]["complete"]["*"]["passes"] = 3
        self.lists["measures"]["ttft_ms"].update(first_text=dict(label="Visible text"),
                                                mixed_clocks=dict(label="Text or token"))
        text = dict(sample(10, 100, ttft_ms=20), first_text=True)
        token = sample(10, 100, prefill_tps=200)
        a = run("a", passes=[text, text, sample(10, 100), dict(token, counts=False)])
        old = run("old", release=0, passes=[token, token], apart="Set aside")
        b = run("b", "ash", passes=[text, token])
        for orders in (True, False):
            for xs, flag in (([a, old], "first_text"), ([a, b], "mixed_clocks")):
                options = dict(OPTIONS, orders=orders)
                view, pairs, where = choose(deepcopy(xs), self.lists, options, dict(at="2026-03-01", source="records"))
                inputs = stand_in.produce(xs, self.lists, options)[2]
                def problems():
                    return [e["text"] for e in table.faults(xs, self.lists, view, pairs, inputs, options, today=False)]
                row, = view["rows"]
                number = view["numbers"][str(where["a"][0])]
                other = view["numbers"][str(where[xs[-1]["id"]][0])]
                measure = next(m for m in view["measures"] if m["id"] == "ttft_ms")
                self.assertIn("Visible text: 2 of 3 passes", number["words"])
                self.assertEqual(problems(), [])
                for target, key in ((row, flag), (number, "first_text"), (measure, flag)):
                    value = target.pop(key)
                    with self.subTest(orders=orders, flag=flag, key=key):
                        self.assertIn("shows " + key, str(problems()))
                    target[key] = value
                with self.subTest(orders=orders, flag=flag, extra=True):
                    other["first_text"] = True
                    self.assertIn("shows first_text", str(problems()))

    def test_tables_drawn_by_lot(self):
        for seed in range(150):
            lot = random.Random(seed)
            self.say(**{w: lot.choice([["*"], [], ["newest"], ["fastest"]]) for w in WORDS})
            self.lists["runtimes"]["reed"].pop("counted_apart", None)
            if lot.random() < .7:
                self.two_programs()
            xs = []
            for i in range(lot.randint(2, 6)):
                speed = lot.choice([40.01, 40.04, 60, 80, 99.91, 99.9499999])
                passes = [sample(None if lot.random() < .1 else speed, lot.choice([1500, 2000, 3000]), 128,
                                 **(dict(ttft_ms=lot.choice([50, 90]), prefill_tps=lot.choice([500, 800])) if lot.random() < .6 else {})) for _ in range(lot.randint(1, 2))]
                xs.append(run(f"x{i}", release=lot.choice([1, 2, 2]), day=lot.choice(["2026-02-01", "2026-02-02", "2026-02-03"]), hour=3 * i + lot.randint(0, 2),
                              mark=lot.choice(["leaf", "stem", "twig", "bark"]), asides=[w for w in WORDS if lot.random() < .3], passes=passes,
                              settings=lot.choice([{}, dict(threads=2), dict(threads=2, switch="off")]), program=lot.choice(["read", "other"])))
            with self.subTest(seed=seed):
                self.shown(xs)

    def test_shared_days_with_and_without_a_machine_warning(self):
        self.lists["asides"]["heat"]["machine"] = "tulip"
        def shared(age, *words):
            return [run(f"{rt}{age}", rt, day=days_ago(age), asides=list(words)) for rt in ("reed", "ash", "birch")]
        alone = [run(rt, rt, day=days_ago(0), alone=True) for rt in ("reed", "ash")]
        warned = shared(20, "heat")
        for xs, want in ((shared(35, "heat"), 35), (shared(36, "heat"), 0),
                         (shared(35) + warned, 35), (shared(36) + warned, 20),
                         (shared(35, "trial") + warned, 35)):
            with self.subTest(day=xs[0]["day"], words=xs[0]["asides"]):
                self.shown(xs + alone, "day")
                self.assertEqual(self.made["rows"][0]["day"], days_ago(want))

    def test_days_drawn_by_lot(self):
        self.lists["asides"]["heat"]["machine"] = "tulip"
        runtimes = self.lists["runtimes"]
        runtimes["elm"] = dict(runtimes["reed"], id="elm", label="Elm")
        for seed in range(1000):
            lot = random.Random(seed)
            names = lot.sample(list(runtimes), lot.randint(2, 4))
            xs = []
            for age in lot.sample(range(1, 61), lot.randint(1, 3)) + [0]:
                group = lot.sample(names, lot.randint(1, len(names))) if xs else names
                for rt in group:
                    xs.append(run(f"x{len(xs)}", rt, day=days_ago(age), alone=lot.choice([True, False]),
                                  asides=lot.choice([[], ["heat"], ["trial"]])))
            with self.subTest(seed=seed):
                self.shown(xs, "day")

    def test_ground_counts_only_passes_with_the_faster_reply_speed(self):
        xs = [run("a", mark="stem", passes=[sample(80, tokens=128), sample(tokens=128, prefill_tps=800)]),
              run("b", release=2, hour=2, passes=[sample(40, tokens=128), sample(tokens=128, prefill_tps=500)])]
        for need in (2, 3):
            with self.subTest(passes=need):
                self.lists["machines"]["tulip"]["complete"]["*"]["passes"] = need
                self.shown(xs)
                beside = self.made["rows"][0]["cells"]["reed"]["beside"]["newest"]
                self.assertEqual(beside[-1]["ground"], f"r1 on Feb 1, 2026; 1 of {need} passes")

    def test_a_set_that_the_other_program_puts_behind_leaves_its_place_to_the_next(self):
        self.two_programs()
        fast, next_one = (dict(ttft_ms=t, prefill_tps=p) for t, p in ((50, 900), (60, 800)))
        xs = [run("a", program="read", asides=["heat", "odd"], passes=[sample(90, 1500, 128, **fast)] * 2, settings=dict(threads=2)),
              run("b", hour=2, program="read", asides=["calm"], passes=[sample(80, 1600, 128, **next_one)] * 2, settings=dict(threads=4)),
              run("c", hour=3, program="other", mark="stem", asides=["heat"], passes=[sample(40, 1700, 128, ttft_ms=90, prefill_tps=500)] * 2)]
        self.assertEqual(set(self.shown(xs).values()), {"b"})

    def test_every_set_of_one_program_stands_beside_those_of_the_other(self):
        self.two_programs()
        xs = [run("a", program="read", asides=["heat"], settings=dict(threads=1), passes=[sample(30, 4400, 128)] * 2),
              run("b", hour=2, program="read", asides=["trial"], settings=dict(threads=2), passes=[sample(60, 2200, 128)] * 2),
              run("c", hour=3, program="other", mark="stem", asides=["heat", "odd"], passes=[sample(90, 1500, 128)] * 2)]
        for view in ("newest", "fastest"):          # a puts c behind, though b is the one that its program gives
            self.assertEqual(set(self.shown(xs, view).values()), {"b"})

    def test_a_short_set_does_not_take_the_place_of_a_complete_one(self):
        xs = [run("a", asides=["heat"], passes=[sample(40, 3000, 128)]), run("b", hour=2, asides=["heat", "trial"], passes=[sample(41, 3000, 128)] * 2),
              run("c", release=2, hour=3, passes=[sample(42, 3000, 128)] * 2)]
        self.assertEqual(self.past(xs), {"b", "c"})

    def test_an_earlier_release_is_told_by_a_set_that_fits_the_newest_one(self):
        xs = [run("a", asides=["heat"], settings=dict(threads=1), passes=[sample(40, 3000, 128)] * 2), run("b", hour=2, asides=["heat", "trial"], passes=[sample(41, 3000, 128)] * 2),
              run("c", release=2, hour=3, settings=dict(threads=2), passes=[sample(42, 3000, 128)] * 2)]
        self.assertEqual(self.past(xs), {"b", "c"})

    def test_history_needs_more_than_a_name_across_releases(self):
        checksum = "sha256:" + "a" * 64
        for mark, past in (("name:leaf", {"b"}), ("rev:leaf", {"a", "b"}), (checksum, {"a", "b"})):
            with self.subTest(mark=mark):
                xs = [run("a", mark=mark), run("b", release=2, hour=2, mark=mark)]
                self.assertEqual(self.past(xs), past)
        self.assertEqual(self.past([run("a", mark=checksum), run("b", release=2, mark="rev:leaf")]), {"b"})

    def test_what_the_newest_view_shows_of_one_program_stays_in_the_fastest(self):
        self.two_programs()
        self.say(calm=["fastest"])
        xs = [run("a", program="read", asides=["calm"], passes=[sample(60, 2400, 128, ttft_ms=20, prefill_tps=900)] * 2),
              run("b", hour=2, program="other", mark="stem", passes=[sample(80, 1700, 128, ttft_ms=70, prefill_tps=200)] * 2)]
        for view in ("newest", "fastest"):
            shown = self.shown(xs, view)
            self.assertEqual([shown[m] for m in ("decode_tps", "prefill_tps", "ttft_ms")], ["b", "a", "a"])

    def stepping(self, i, speed, day=1, prefill=None, **changes):
        """A set of one file that nobody checked, on a day of February."""
        extra = dict(prefill_tps=prefill) if prefill else {}
        changes.setdefault("mark", "twig")
        return run(i, day=f"2026-02-0{day}", passes=[sample(speed, 128000 // speed, 128, **extra)] * 2, **changes)

    def fastest(self, xs, wrong=None):
        shown = self.shown(xs, wrong=wrong)
        return shown.get("decode_tps"), shown.get("prefill_tps")

    def test_fastest_keeps_a_set_that_stepped_aside_in_newest(self):
        a, b = self.stepping("a", 80, program="read"), self.stepping("b", 40, 2, program="other")
        c = self.stepping("c", 30, 3, program="third")
        for by, orders in (("reply", False), ("measure", False), ("other", False), ("reply", True), ("measure", True)):
            with self.subTest(by=by, orders=orders), patch.dict(OPTIONS, fastest_by=by, orders=orders):
                self.say()
                self.assertEqual(set(self.shown([a, b], "newest").values()), {"b"})
                self.assertEqual(self.fastest([a, b], wrong="b")[0], "a")
                self.assertEqual(self.fastest([a, b, c], wrong="c")[0], "a")
                self.assertEqual(self.fastest([dict(x, asides=["heat"]) for x in (a, b)], wrong="b")[0], "a")
                self.assertEqual(self.fastest([dict(a, asides=["heat"]), b], wrong="a")[0], "b")
                self.say(heat=["fastest"])
                self.assertEqual(self.fastest([dict(a, asides=["heat"]), b], wrong="b")[0], "a")
                failed = [dict(x, file=dict(x["file"], mark="bark")) for x in (a, b)]
                self.assertNotEqual(self.fastest(failed)[0], "a")

    def test_a_set_that_stepped_aside_gives_only_its_own_way_of_counting(self):
        self.two_programs()
        a = self.stepping("a", 80, program="read")
        b = self.stepping("b", 40, 2, program="read", release="v1", order=[1])
        for by in ("reply", "measure", "other"):
            for speed, want in ((60, "c"), (30, "a")):
                with self.subTest(by=by, speed=speed), patch.dict(OPTIONS, fastest_by=by):
                    self.assertEqual(self.fastest([a, b, self.stepping("c", speed, program="other")])[0], want)

    def test_by_reply_and_by_measure_after_a_set_stepped_aside(self):
        a = self.stepping("a", 80, program="read", prefill=500)
        b = self.stepping("b", 40, 2, program="other", prefill=800)
        only = self.stepping("b", 40, 2, program="other")
        slow = self.stepping("a", 30, program="read", prefill=700)
        for by, both in (("reply", ("a", "a")), ("measure", ("a", "b")), ("other", ("a", "a"))):
            with self.subTest(by=by), patch.dict(OPTIONS, fastest_by=by):
                self.assertEqual(self.fastest([a, b]), both)
                if by != "measure":     # where one set gives the cell, with the speeds that only it has
                    self.assertEqual(self.fastest([a, only]), ("a", "a"))
                    self.assertEqual(self.fastest([slow, self.stepping("b", 60, 2, program="other")]), ("b", None))

    def past(self, xs):
        self.shown(xs)
        cell = self.made["rows"][0]["cells"]["reed"]
        return {self.made["numbers"][str(i)]["session"] for i in cell["history"]}


if __name__ == "__main__":
    unittest.main()
