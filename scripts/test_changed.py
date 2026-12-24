#!/usr/bin/env python3
"""The rule for "the new version changed this number" (changed.py), its counts (scripts/data/version_moves.json) and the tool that
makes them (count_moves.py). Synthetic rows and a small tree in a temp dir; no device, no network.

  python3 scripts/test_changed.py     # exit 0 = pass
"""
import contextlib
import csv
import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import re
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import changed  # noqa: E402
import count_moves  # noqa: E402
import lab_pairs  # noqa: E402

SHORT, LONG = "short-chat", "long-context-1024-gen256"


def side(median, spread=0.1, n=3):
    return dict(median=median, low=median - spread, high=median + spread, n=n)


def night(n, hour=20):
    return f"2099-01-{n:02}T{hour:02}:00:00Z"


def runs(*values):
    return count_moves.as_side(values)


def entry(device, processor="CPU", prompt="short", metric="prefill", pairs=20, sizes=(), seen=20, apart=20, runtime=None):
    """One place of the data file: pairs comparisons of one version, sizes of those whose runs lay apart."""
    return dict(device=device, processor=processor, runtime=runtime, prompt=prompt, metric=metric, counted="one night", pairs=pairs,
                sizes=sorted(sizes, reverse=True), seen={"10": seen, "20": seen}, apart={"10": apart, "20": apart})


@contextlib.contextmanager
def moves(*entries, thin=()):
    """These counts in place of the real ones."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "version_moves.json"
        path.write_text(json.dumps(dict(schema=1, until="2099-01-01", places=entries, thin=thin)), encoding="utf-8")
        with patch.object(changed, "MOVES", path), patch.object(changed, "_places", {}), patch.object(changed, "_thin", {}):
            yield


class Verdict(unittest.TestCase):
    def test_first_answers_take_two_nights(self):
        """However large the change is, and a rise as well as a fall. Two nights are judged as for every other number."""
        old, one, two = side(100), night(1), night(2)
        for what, measured, want, words in (
                ("one night", [(one, old, side(30))], 0, changed.FIRST_WORDS),
                ("a rise on one night", [(one, old, side(180))], 0, changed.FIRST_WORDS),
                ("two sessions of one night", [(one, old, side(70)), (night(1, 23), old, side(70))], 0, changed.FIRST_WORDS),
                ("two nights", [(one, old, side(70)), (two, old, side(72))], -1, ""),
                ("two nights, up", [(one, old, side(130)), (two, old, side(125))], 1, ""),
                ("two nights that do not agree: the newer one is alone", [(one, old, side(70)), (two, old, side(130))], 0, changed.FIRST_WORDS),
                ("the second night shows nothing", [(one, old, side(70)), (two, old, side(100))], 0, ""),
                ("nothing", [(one, old, side(100)), (two, old, side(100))], 0, ""),
                ("too few runs", [(one, old, side(70, n=2))], 0, changed.FEW_WORDS)):
            with self.subTest(what):
                v = changed.judged(measured, 5, first=True)
                self.assertEqual((v["sign"], v["one_night"], changed.words(v)), (want, False, words))
        self.assertEqual(changed.judged([(one, old, side(30))], 5)["sign"], -1, "a later answer: one night is enough")
        for first, want in ((False, -1), (True, 0)):       # nor do two runs a side, however far apart
            self.assertEqual(changed.judged([(one, side(100, n=2), side(30, n=2))], 5, 20, first=first)["sign"], want)

    def test_nights(self):
        old, one, two = side(100), night(1), night(2)
        for what, measured, limit, want in (
                ("one night, large", [(one, old, side(90))], 5, (-1, True, None)),
                ("one night, not over the limit", [(one, old, side(95))], 5, (0, False, 5)),
                ("one night, runs apart and 4 % between them", [(one, old, side(96))], 5, (0, False, 5)),
                ("one night, the place moves more", [(one, old, side(80))], 30, (0, False, 23.1)),
                ("a loss of the place's own swing", [(one, old, side(76.9))], 30, (0, False, 23.1)),
                ("a loss over it", [(one, old, side(76.8))], 30, (-1, True, None)),
                ("a rise of the same percent is a smaller swing", [(one, old, side(125))], 30, (0, False, 30)),
                ("a rise over the swing", [(one, old, side(131))], 30, (1, True, None)),
                ("one version alone has doubled", [(one, old, side(20))], 100, (0, False, 50)),
                ("the same on two nights", [(one, old, side(20)), (two, old, side(20))], 100, (-1, False, None)),
                ("one night, runs overlap", [(one, side(100, 20), side(80, 20))], 5, (0, False, None)),
                ("two nights, 7 % on each, less than the place moves", [(one, old, side(93)), (two, old, side(93))], 30.7, (-1, False, None)),
                ("two nights, small on each", [(one, old, side(96)), (two, old, side(96))], 30.7, (-1, False, None)),
                ("two nights, too small on each", [(one, old, side(97)), (two, old, side(97))], 30.7, (0, False, None)),
                ("two nights, two ways: what the newest shows", [(one, old, side(80)), (two, old, side(120))], 5, (1, True, None)),
                ("two measurements of one night", [(one, old, side(96)), (night(1, 23), old, side(96))], 5, (0, False, 5)),
                ("two runs on a side", [(one, old, side(80, n=2))], 5, (0, False, None)),
                ("a side without runs", [(one, old, None)], 5, (0, False, None)),
                ("a second night with two runs takes nothing back", [(one, old, side(90)), (two, old, side(99, n=2))], 5, (-1, True, None))):
            with self.subTest(what):
                v = changed.judged(measured, limit)
                self.assertEqual((v["sign"], v["one_night"], v["under"] and round(v["under"], 1)), want)

    def nights_of(self, *said, limit=5, hours=24, each=changed.MORE_NIGHTS):
        """One session after the other, the oldest first, `hours` between them: slower, faster, the same, noisy (nothing), few (nothing)."""
        new = dict(slower=side(90), faster=side(112), same=side(99), noisy=side(90, 15), few=side(80, n=2), half=side(50))
        start = datetime.datetime(2099, 1, 1, 20)
        measured = [(start + datetime.timedelta(hours=hours * i), side(100), new[what]) for i, what in enumerate(said)]
        found = changed.judged(measured, limit, each=each)
        turned = changed.judged(measured[::-1], limit, each=each)      # the order they are handed over in does not matter
        self.assertEqual({**turned, "alike": [len(measured) - 1 - i for i in turned["alike"]]}, found)
        return found["sign"], found["one_night"], changed.words(found)

    def test_the_two_newest_sessions_that_say_anything_decide(self):
        one, no, plain = "one session so far", (0, False, ""), (-1, False, "")
        for said, want in (
                (["slower"], (-1, True, one)),
                (["slower", "slower"], plain),
                (["faster", "faster"], (1, False, "")),
                (["slower", "same"], no),
                (["slower", "slower", "same"], no),                     # a newer one that says the same takes it back
                (["slower", "noisy", "slower"], plain),
                (["slower", "few", "slower"], plain),
                (["slower", "slower", "noisy"], plain),
                (["slower", "slower", "few"], plain),
                (["same", "slower"], (-1, True, one)),                  # not decided yet
                (["slower", "slower", "same", "slower"], (-1, True, one)),
                (["same", "slower", "slower"], plain),                  # an old answer holds nothing up for ever
                (["slower", "slower", "faster"], (1, True, one)),
                (["same", "same"], no), (["noisy", "noisy"], no)):
            self.assertEqual(self.nights_of(*said), want, said)
        self.assertEqual(self.nights_of("slower", "slower", hours=11), (-1, True, one))         # one night
        self.assertEqual(self.nights_of("slower", "slower", hours=12), plain)
        self.assertEqual(self.nights_of("same", "slower", limit=20), (0, False, "one session so far, too small to tell"))
        self.assertEqual(self.nights_of("slower", "slower", limit=20), plain)                   # two nights need no limit of the place

    def test_two_nights_need_three_percent_each_and_one_night_five(self):
        """The runs of the two versions lie apart by 4 or by 2.5 percent."""
        def nights_of(*medians, each=changed.MORE_NIGHTS):
            found = changed.judged([(night(n), side(100, 0.5), side(m, 0.5)) for n, m in enumerate(medians, 1)], 5, each=each)
            return found["word"], found["sign"], found["one_night"]
        self.assertEqual((changed.ONE_NIGHT, changed.MORE_NIGHTS), (5.0, 3.0))
        for medians, want in (((96,), (-1, 0, False)), ((96, 96), (-1, -1, False)), ((104, 104), (1, 1, False)), ((97.5, 97.5), (0, 0, False)), ((96, 97.5), (0, 0, False)),
                              ((96, 104), (1, 0, False)), ((97, 97), (0, 0, False))):
            self.assertEqual(nights_of(*medians), want, medians)
        self.assertEqual(nights_of(96, 96, each=9), (0, 0, False))      # at a restless place its own limit
        self.assertEqual((changed.night_least(3.0, -1), changed.night_least(24, 1), changed.night_least(24, -1)), (3.0, 24.0, 19.4))

    def test_at_a_restless_place_each_of_two_nights_passes_its_limit(self):
        """slower is -10 %, half -50 %; the place moves by a swing of 24 % itself, a loss of 19.4 %."""
        none, plain = (0, False, "too small to tell: one version alone moves as far here"), (-1, False, "")
        for said, want in (
                (["slower"], (0, False, "one session so far, too small to tell")), (["slower", "slower"], none), (["slower"] * 4, none),
                (["half"], (-1, True, "one session so far")), (["half", "half"], plain),
                (["half", "slower"], (-1, True, "one session so far")),   # the second says nothing: it takes nothing back and adds nothing
                (["half", "slower", "half"], plain),
                (["half", "half", "same"], (0, False, "")), (["slower", "faster"], (0, False, ""))):
            self.assertEqual(self.nights_of(*said, limit=24, each=24), want, said)
        self.assertEqual(self.nights_of("half", "half", limit=150, each=150), none)     # -50 % is a swing of 100 %
        wild = changed.judged([(night(n), side(100), side(50)) for n in (1, 2)], 150, each=150)
        self.assertEqual((wild["restless"], wild["open"], wild["under"]), (True, False, 60))    # a third night would say no more
        self.assertEqual(self.nights_of("noisy", "noisy", limit=24, each=24), (0, False, ""))
        self.assertEqual(self.nights_of("slower", "slower", limit=24), plain)       # a place that is not restless
        for new, word in ((side(80.7, 0), None), (side(80.5, 0), -1), (side(123.9, 0), None), (side(124.2, 0), 1), (side(99), 0)):
            self.assertEqual(changed.says(side(100, 0), new, 24), word)              # as far as the limit is not past it, either way

    def test_which_place_is_restless(self):
        with moves(entry("calm", sizes=[9, 8]), entry("restless", sizes=[9, 8.1]), entry("still"), entry("wild", sizes=[200, 150])):
            for device, limit in (("calm", 3), ("restless", 8.1), ("still", 3), ("wild", 150), ("new", 3)):      # "new" has no history
                self.assertEqual(changed.night_limit(device, "CPU", None, SHORT, "prefill"), limit, device)

    def test_the_word_of_a_session(self):
        for what, old, new, want in (
                ("slower", side(100, 0.5), side(96.9, 0.5), -1), ("faster", side(100, 0.5), side(103.1, 0.5), 1),
                ("3 % is the same", side(100, 0.5), side(97, 0.5), 0), ("and with runs that overlap a little", side(100, 2), side(99, 2), 0),
                ("5 % where the runs overlap is the same", side(100, 2.5), side(95, 2.6), 0),
                ("further apart, and the runs overlap", side(100, 9), side(90, 9), None),
                ("within 5 %, and the runs lie further apart in both directions", side(100, 6), side(99, 6), None),
                ("in one direction only", side(100, 0.1), side(103, 4), 0),
                ("two runs", side(100), side(80, n=2), None), ("no runs", None, side(80), None)):
            with self.subTest(what):
                self.assertEqual(changed.says(old, new), want)

    def test_too_few_runs_are_not_the_same_as_no_change(self):
        few = changed.judged([(night(1), side(100), side(70, n=2)), (night(2), side(100), None)], 5)
        self.assertEqual((few["few"], changed.words(few)), (True, "cannot tell: fewer than 3 counted runs"))
        none = changed.judged([(night(1), side(100), side(100))], 5)
        self.assertEqual((none["few"], changed.words(none)), (False, ""))

    def test_few_runs_show_only_what_two_runs_of_one_version_hardly_ever_do(self):
        """thin: two runs or more on each side, none overlapping, and past the limit; a loss is held against the loss of the swing."""
        for what, old, new, limit, want in (
                ("a loss past the limit: 60 % is the loss of a swing of 150 %", runs(100, 104, 102), runs(40, 39), 120, -1),
                ("a rise past it", runs(39, 40), runs(100, 104), 120, 1),
                ("a loss under the limit", runs(100, 104, 102), runs(50, 51), 120, 0),
                ("the loss of the limit itself, 54.5 %", runs(110, 110), runs(50, 50), 120, 0),
                ("runs that overlap", runs(100, 30), runs(35, 36, 20), 20, 0),
                ("one run on a side", runs(100, 104, 102), runs(10), 120, 0),
                ("no run on a side", runs(100, 104), None, 120, 0),
                ("three runs on both sides are the other rule's", runs(100, 104, 102), runs(10, 11, 12), 120, 0),
                ("a processor without a limit", runs(100, 104), runs(10, 11), None, 0),
                ("never under twice the ordinary limit", runs(100, 100), runs(90.1, 90.1), 0, 0),
                ("just past that", runs(100, 100), runs(89.9, 89.9), 0, -1)):
            with self.subTest(what):
                self.assertEqual(changed.thin(old, new, limit), want)
        few = (night(1), runs(100, 102), runs(40, 41))
        for what, measured, limit, want in (
                ("a change past the limit is called, after one night", [few], 120, (-1, True, True)),
                ("without a limit it is not", [few], None, (0, False, True)),
                ("two that disagree are not", [few, (night(2), runs(40, 41), runs(100, 102))], 120, (0, False, True)),
                ("one with enough runs decides alone", [few, (night(2), side(100), side(100))], 120, (0, False, False))):
            with self.subTest(what):
                v = changed.judged(measured, 5, limit)
                self.assertEqual((v["sign"], v["one_night"], v["few"]), want)
        self.assertEqual(changed.words(changed.judged([few], 5, 120)),
                         "fewer than 3 counted runs on a side, but a larger change than one version shows by itself")

    def test_no_hour_of_the_day_cuts_a_night(self):
        """A night begins 12 hours or more after the first run of the night before it."""
        for what, starts, want in (
                ("one session across midnight UTC", ["2099-01-01T23:30:00Z", "2099-01-02T00:40:00Z"], [0, 0]),
                ("a phone at 20:30 and at 02:00 of one night", ["2099-01-01T20:30:00+09:00", "2099-01-02T02:00:00+09:00"], [0, 0]),
                ("14:10 and 08:10 of the next day, one UTC day", ["2099-01-01T14:10:00+09:00", "2099-01-02T08:10:00+09:00"], [0, 1]),
                ("46 minutes across midday", ["2098-12-19T02:26:54Z", "2098-12-19T03:12:36Z"], [0, 0]),
                ("02:00 and 15:00 of one day", ["2099-01-02T02:00:00+09:00", "2099-01-02T15:00:00+09:00"], [0, 1]),
                ("15:00 and 02:00 of the next one", ["2099-01-01T15:00:00+09:00", "2099-01-02T02:00:00+09:00"], [0, 0]),
                ("a minute short of 12 hours", ["2099-01-01T00:00:00Z", "2099-01-01T11:59:00Z"], [0, 0]),
                ("12 hours", ["2099-01-01T00:00:00Z", "2099-01-01T12:00:00Z"], [0, 1]),
                ("from the first run of a night, not from its last", [night(1, h) for h in (0, 8, 16)], [0, 0, 1]),
                ("in any order, in any zone", ["2099-01-02T09:00:00+09:00", "2099-01-01T01:00:00"], [1, 0])):
            with self.subTest(what):
                self.assertEqual(changed.nights(starts), want)
        with self.assertRaises(ValueError):
            changed.nights(["2099-01-01", "2099-01-02"])            # a day does not say how far two nights lie apart

    def test_a_loss_and_a_rise_of_one_size_are_one_swing(self):
        self.assertEqual([round(changed.swing(*x), 1) for x in ((side(100), side(158)), (side(158), side(100)), (side(100), side(100)))], [58, 58, 0])
        for limit in (5, 7, 33, 57.9, 99.9):
            for more in (-0.5, 0.1 if limit == 5 else 0.5):
                low, high = side(100), side(100 + limit + more)
                called = [changed.judged([(night(1), *x)], limit)["sign"] for x in ((low, high), (high, low))]
                self.assertEqual(called, [1, -1] if more > 0 and limit > 5.3 else [int(more > 0), 0], (limit, more))      # 5 % itself is 5 % both ways

    def test_the_change_judged_is_the_one_shown(self):
        """+5.71 % where one night has to pass 5.7 % is a "+5.7 %" and not called, nor is the loss of that swing, a "-5.4 %"."""
        for new, sign in ((105.71, 0), (105.76, 1), (94.607, 0), (94.56, 0), (94.54, -1)):
            self.assertEqual(changed.judged([(night(1), side(100, 0), side(new, 0))], 5.7)["sign"], sign, new)
        for new, sign in ((103.04, 0), (103.06, 1), (96.96, 0), (96.94, -1)):
            self.assertEqual(changed.judged([(night(n), side(100, 0), side(new, 0)) for n in (1, 2)], 5.7)["sign"], sign, new)
        self.assertEqual([changed.percent(side(400), side(new)) for new in (423, 377, 421)], [5.8, -5.8, 5.2])       # 5.75, -5.75, 5.25: half way, to the even digit

    def test_a_limit_never_goes_under_five_percent(self):
        self.assertEqual(changed.judged([(night(1), side(100), side(96))], 0)["sign"], 0)

    def test_limit_of_a_place(self):
        self.assertEqual(changed.move_limit(40, [50, 20, 8, 1]), 8)       # 2 of 40 may pass
        self.assertEqual(changed.move_limit(19, [8, 1]), 8)               # none may
        self.assertEqual(changed.move_limit(40, [50, 20]), 0)

    def test_a_device_without_history_is_not_the_calmest_one(self):
        """It gets the largest limit that a device has for the same processor, prompt and speed, and words of its own."""
        with moves(entry("A", sizes=[40, 30]), entry("B", sizes=[20, 12]), entry("B", runtime="LiteRT-LM", sizes=[35, 33]), entry("C", sizes=[]),
                   entry("A", prompt="long", sizes=[70, 60]), entry("A", processor="GPU", sizes=[90, 80]), entry("A", metric="decode", sizes=[300, 200])):
            for where, limit, known in ((("A", "CPU", "LiteRT-LM", SHORT, "prefill"), 30, True), (("C", "CPU", None, SHORT, "prefill"), 5, True),
                                        (("new", "CPU", "LiteRT-LM", SHORT, "prefill"), 33, False), (("new", "CPU", None, LONG, "prefill"), 60, False),
                                        (("C", "GPU", None, SHORT, "prefill"), 80, False), (("new", "CPU", None, SHORT, "decode"), 200, False),
                                        (("new", "NPU", None, SHORT, "prefill"), 80, False), (("new", "NPU", None, LONG, "prefill"), 60, False)):
                with self.subTest(where):
                    self.assertEqual((changed.place_limit(*where), changed.known(*where)), (limit, known))
            one = changed.judged([(night(1), side(100), side(80))], 33)
            self.assertEqual(changed.words(dict(one, known=False)), "one session so far; not enough history on this device yet, so a change counts only above 25 %, "
                                                        "what the most restless device we know needs")
            self.assertEqual(changed.words(one), "one session so far, too small to tell")
            wild = changed.judged([(night(1), side(100), side(20))], 200)
            self.assertEqual(changed.words(wild), "one session cannot judge this: one version alone has doubled or halved here")
            self.assertEqual(changed.words(dict(wild, known=False)), "one session cannot judge this: there is not enough history on this device yet, and on others one version "
                                                         "alone has doubled or halved")
            self.assertFalse(changed.blind("new", "CPU", None, SHORT, "prefill"))        # nobody knows; known() says so

    def test_what_is_seen_after_more_nights(self):
        with moves(entry("A", seen=4, apart=16)):
            where = "A", "CPU", None, SHORT, "prefill"
            self.assertEqual([round(changed.sees(*where, nights=n), 2) for n in (1, 2, 3)], [0.2, 0.64, 0.64])      # the two newest decide
            self.assertEqual([changed.blind(*where, nights=n) for n in (1, 2, 4)], [True, False, False])

    def test_arms(self):
        for platform, arm, want in (
                ("android", "litert-lm-gpu", ("GPU", "LiteRT-LM")), ("android", "llama.cpp", ("CPU", "llama.cpp")),
                ("android", "litert-lm-npu", ("NPU", "LiteRT-LM")), ("mac", "litert-lm", ("GPU", "LiteRT-LM")),
                ("mac", "executorch-xnnpack", ("CPU", "ExecuTorch")), ("ios", "litert-lm-cpu", ("CPU", "LiteRT-LM")),
                ("windows", "llama.cpp-cuda", ("GPU", "llama.cpp")), ("mac", "something-else", ("GPU", None)),
                ("android", "executorch-qnn", ("NPU", "ExecuTorch")), ("android", "executorch-vulkan", ("GPU", "ExecuTorch"))):
            with self.subTest(arm=arm, platform=platform):
                self.assertEqual((changed.processor(platform, arm), changed.runtime(arm)), want)


class Counts(unittest.TestCase):
    def test_the_file(self):
        doc = json.loads(changed.MOVES.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], 1)
        for p in doc["places"]:
            with self.subTest(p["device"], **{k: p[k] for k in ("processor", "runtime", "prompt", "metric")}):
                self.assertGreaterEqual(p["pairs"], changed.MIN_PAIRS)
                self.assertEqual(p["sizes"], sorted(p["sizes"], reverse=True))
                self.assertLessEqual(max(len(p["sizes"]), *p["seen"].values(), *p["apart"].values()), p["pairs"])
                where = p["device"], p["processor"], p["runtime"], SHORT if p["prompt"] == "short" else LONG, p["metric"]
                limit = changed.place_limit(*where)
                self.assertGreaterEqual(limit, changed.ONE_NIGHT)
                self.assertLessEqual(sum(s > limit for s in p["sizes"]) / p["pairs"], changed.WRONG)
                self.assertEqual(changed.blind(*where), p["seen"]["20"] / p["pairs"] < 0.5)

    def test_the_limits_for_few_runs(self):
        """A Mac's scatter is no phone's limit; a kind of machine without a count gets the largest one of the others."""
        with moves(thin=[dict(machine=on, processor="GPU", metric="decode", pairs=400, limit=limit) for on, limit in (("phone", 20), ("Mac", 40))]):
            for platform, limit in (("android", 20), ("ios", 20), ("mac", 40), ("windows", 40), ("linux", 40)):
                self.assertEqual([changed.thin_limit(platform, *x) for x in (("GPU", "decode"), ("GPU", "prefill"), ("NPU", "decode"))],
                                 [limit, None, None], platform)
        doc = json.loads(changed.MOVES.read_text(encoding="utf-8"))
        self.assertEqual({(p["processor"], p["metric"]) for p in doc["thin"]}, {(on, m) for on in ("CPU", "GPU") for m in ("prefill", "decode", "memory")})
        self.assertLessEqual({p["machine"] for p in doc["thin"]}, set(changed.MACHINES.values()))
        for p in doc["thin"]:
            self.assertGreaterEqual(p["pairs"] * changed.THIN_WRONG, 1)
            self.assertGreaterEqual(p["limit"], 2 * changed.ONE_NIGHT)
            self.assertEqual(p["limit"], int(p["limit"]))

    def test_a_limit_for_few_runs_is_counted_from_every_choice_of_two(self):
        """One pair in 200 may pass. A pair counts with the share of its choices that lie apart so far, not once for each."""
        calm = [([100, 100, 100], [100, 100, 100])]
        far, half = ([100, 100, 100], [300, 300, 300]), ([100, 100], [250, 250, 100])       # 200 %: all choices; 150 %: one of three, the others overlap
        found = lambda *pairs: [(p["pairs"], p["limit"]) for p in count_moves.thin_limits({("phone", "CPU", "decode"): list(pairs)})]
        self.assertEqual(found(*calm * 199, far), [(200, 10)])                    # one wrong pair is allowed, and the floor stays
        self.assertEqual(found(*calm * 198, far, far), [(200, 200)])              # two are not
        self.assertEqual(found(*calm * 198, far, half), [(200, 150)])             # nor is one and a third
        self.assertEqual(found(*calm * 197, half, half, half), [(200, 10)])       # three thirds are one
        self.assertEqual(found(*calm * 198, far, ([100, 100], [111.5, 111.5])), [(200, 12)])      # up to a whole percent
        self.assertEqual(found(*calm * 199), [])                                  # too few pairs to say

    def test_a_place_is_counted_from_its_own_measurements(self):
        """15 comparisons of one night, one of them 40 % lower: that is a swing of 66.7 %, the limit, and a loss of 20 % is not seen."""
        pairs = [(side(100), side(100))] * 14 + [(side(100), side(60))]
        found = count_moves.places({("phone", "CPU", None, "short", "decode"): {"one night": pairs, "next night": pairs * 2}})
        self.assertEqual(found, [dict(device="phone", processor="CPU", runtime=None, prompt="short", metric="decode",
                                      counted="one night", pairs=15, sizes=[66.7], seen={"10": 1, "20": 1}, apart={"10": 1, "20": 1})])
        calm = [(side(100), side(100))] * 14 + [(side(100), side(93))]              # a swing of 7.6 %: not restless
        self.assertEqual([p["apart"] for p in count_moves.places({("phone", "CPU", None, "short", "decode"): {"one night": calm}})], [{"10": 15, "20": 15}])

    def test_the_folder_of_a_job_is_no_setting(self):
        """The Windows laptop's commands name one for every measurement."""
        one = r"main.exe --backend=gpu --input_prompt_file=C:\Users\USER\bench\jobs\20261109-013427-d3273f\prompts\short-chat.txt"
        self.assertEqual(count_moves.command(one), count_moves.command(one.replace("20261109-013427-d3273f", "20261111-003347-218a05")))
        self.assertNotEqual(count_moves.command(one), count_moves.command(one.replace("gpu", "cpu")))
        self.assertIsNone(count_moves.command(None))


class Tree(unittest.TestCase):
    """count_moves on a small tree: which runs count, and which measurements are held against each other."""
    COLUMNS = ("campaign source source_record platform device os_version runtime engine_version engine_artifact model_id model_file quantization "
               "task context_tokens prompt_version harness_stamp timestamp cold_run first_ever text_check cpu_capped cpu_cap_drop_pct "
               "backend_registered decode_tps prefill_tps ttft_ms mem_footprint_median_mb mem_resident_median_mb").split()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.rows = tmp.name, []

    def sitting(self, name, day, hour, decode, version="v1.0.0", sha="a" * 64, threads=4, admitted=True, **more):
        """One measurement: the run that builds the caches, three counted ones, and one that failed the text check."""
        folder = os.path.join("results", "raw", name)
        os.makedirs(os.path.join(self.root, folder))
        with open(os.path.join(self.root, folder, "SESSION.json"), "w") as fh:
            json.dump({"admitted": admitted}, fh)
        for i, (speed, extra) in enumerate([(999, dict(first_ever="True")), (decode - 1, {}), (decode, {}), (decode + 1, {}),
                                            (1, dict(text_check="FAIL:text-empty"))]):
            source = os.path.join(folder, f"run{i}.json")
            with open(os.path.join(self.root, source), "w") as fh:
                json.dump({"conditions": {"threads": threads, "thermal": i}, "model": {"sha256": sha}}, fh)
            self.rows.append({**dict.fromkeys(self.COLUMNS, ""), **dict(
                campaign=folder, source=source, platform="android", device="Phone", runtime="litert-lm-gpu", engine_version=version,
                engine_artifact="b" * 64, model_id="org/Model-1B", model_file="m.litertlm", quantization="int8", task=SHORT,
                timestamp=f"2026-12-{day:02}T{hour:02}:0{i}:00Z", cold_run="True", first_ever="False", decode_tps=str(speed),
                prefill_tps=str(speed * 10)), **extra, **more})

    def counted(self, until=None):
        folder = os.path.join(self.root, "results", "summary")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "device-runs.csv"), "w", newline="") as fh:
            w = csv.DictWriter(fh, self.COLUMNS)
            w.writeheader()
            w.writerows(self.rows)
        found = count_moves.count(count_moves.measurements(self.root, until))
        return {when: [(a["median"], b["median"], a["n"]) for a, b in pairs]
                for when, pairs in found.get(("Phone", "GPU", "LiteRT-LM", "short", "decode"), {}).items()}

    def test_alike_measurements_are_compared_and_only_their_counted_runs(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        self.sitting("2026-12-01-dashboard-b", 1, 5, 90)
        self.sitting("2026-12-03-dashboard-c", 3, 1, 80)
        self.assertEqual(self.counted(), {"one night": [(100, 90, 3)], "next night": [(100, 80, 3), (90, 80, 3)]})
        self.assertEqual(self.counted(until="2026-12-02"), {"one night": [(100, 90, 3)]})

    def test_launches_of_several_passes(self):
        """On the Mac each pass is a run, and the number is the middle one of the launches' own middles: 80.5, not the runs' 100.5. A Windows
        launch of five passes is one run: the middle of its passes 2 to 4."""
        def runs(platform, launches):
            return [{**dict.fromkeys(self.COLUMNS, ""), **dict(
                campaign="c", source=f"{at}.jsonl", platform=platform, device="PC", runtime="litert-lm-gpu", engine_version="v1", task=LONG,
                timestamp=f"2026-12-01T{at:02}:{0 if platform == 'windows' else i:02}:00Z", cold_run=str(i == 1), decode_tps=str(speed),
                prefill_tps=str(speed * 10), counted_pass="5" if platform == "windows" else "", launch_pass=str(i) if platform == "windows" else "")}
                    for at, launch in enumerate(launches) for i, speed in enumerate(launch, 1)]
        for platform, launches, want in (("mac", [[20, 100, 101, 102], [20, 60]], dict(median=80.5, low=60, high=102, n=4)),
                                         ("windows", [[20, 100, 101, 102, 150]] * 2 + [[20, 90, 91, 92, 93]], dict(median=101, low=91, high=101, n=3))):
            with self.subTest(platform):
                found = count_moves.side(runs(platform, launches))
                self.assertEqual((found["decode"], found["prefill"]), (want, {k: v if k == "n" else v * 10 for k, v in want.items()}))

    def test_few_runs_are_compared_with_the_next_night_only(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        self.sitting("2026-12-01-dashboard-b", 1, 5, 90)
        self.sitting("2026-12-03-dashboard-c", 3, 1, 80)
        self.sitting("2026-12-04-dashboard-d", 4, 1, 70, sha="c" * 64)
        for day, decode in ((1, 60), (3, 50)):
            self.sitting(f"2026-12-0{day}-dashboard-mac", day, 1, decode, platform="mac", device="Computer", cold_run="False")
        self.counted()
        found = count_moves.thin_pairs(count_moves.measurements(self.root))
        self.assertEqual(found["Mac", "GPU", "decode"], [([59, 60, 61], [49, 50, 51])])         # each kind of machine by itself
        self.assertEqual(found["phone", "GPU", "decode"], [([99, 100, 101], [79, 80, 81]), ([89, 90, 91], [79, 80, 81])])
        self.assertNotIn(("phone", "GPU", "memory"), found)

    def test_what_is_not_alike_is_not_compared(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        for i, other in enumerate((dict(version="v1.1.0"), dict(sha="c" * 64), dict(threads=6), dict(task=LONG),
                                   dict(prompt_version="p2"), dict(admitted=False), dict(harness_stamp="h2"))):
            self.sitting(f"2026-12-01-dashboard-{i}", 1, 2 + i, 50, **other)
        self.sitting("2026-12-01-ddp-dashboard", 1, 10, 50)
        self.sitting("2026-12-01-other-test", 1, 11, 50)
        self.assertEqual(self.counted(), {})
        self.sitting("2026-12-01-dashboard-z", 1, 12, 98)
        self.assertEqual(self.counted(), {"one night": [(100, 98, 3)]})


class InTurns(unittest.TestCase):
    """Two versions in turns on a lab phone: lab_pairs.py reads a session, changed.in_turns adds up the nights."""

    def job(self, start, ratio, rounds=4, built=1):
        """The launches of one job, the newer version `ratio` times as fast; every second round begins with the newer one."""
        out = []
        for n in range(1, rounds + 1):
            for place, new in enumerate((True, False) if n % 2 else (False, True)):
                out.append(dict(side=int(new), round=n, at=f"{start[:14]}{2 * n + place:02}:00Z", job=start, built=n <= built,
                                value=100 * (ratio if new else 1) + n, starts={"big": 80}))
        return out

    def test_one_night_shows_a_way_and_two_call_it(self):
        self.assertEqual({k: changed.in_turns([self.job(night(1), 0.7)])[k] for k in ("sign", "way", "nights", "why")}, dict(sign=0, way=-1, nights=1, why=""))
        for ratio, sign in ((0.7, -1), (1.3, 1)):
            both = changed.in_turns([self.job(night(2), ratio), self.job(night(1), ratio)])
            self.assertEqual((both["sign"], both["nights"], both["shown"]), (sign, 2, 0))

    def test_two_sessions_of_one_night_are_one_night(self):
        found = changed.in_turns([self.job(night(1, 5), 0.7), self.job(night(1, 12), 0.7)])
        self.assertEqual((found["sign"], found["way"], found["nights"], found["sessions"]), (0, -1, 1, 2))

    def test_an_afternoon_and_the_next_morning_are_two_sessions(self):
        """14:07 and 09:05 on a clock in Tokyo, 19 hours: pair by pair, and by the runs of any other machine."""
        starts = "2026-12-23T05:07:21Z", "2026-12-24T00:05:00Z"
        found = changed.in_turns([self.job(at, 0.7) for at in starts])
        self.assertEqual((found["sign"], found["nights"]), (-1, 2))
        sides = [dict(median=m, low=m - 1, high=m + 1, n=3) for m in (100, 70)]
        found = changed.judged([(at, *sides) for at in starts], 50)
        self.assertEqual((found["sign"], found["nights"], found["one_night"]), (-1, 2, False))

    def test_pairs_of_two_sessions_are_never_added_up(self):
        found = changed.in_turns([self.job(night(n), 0.7, rounds=3) for n in (1, 2, 3)])      # two pairs each
        self.assertEqual((found["sign"], found["way"], found["word"], found["nights"]), (0, 0, None, 0))
        self.assertEqual(found["why"], "too few pairs: 2 of 3 pairs of launches count, 1 was taken out, and it takes 3")

    def nights_of(self, *said):
        """One session a night, the oldest first: a ratio, "few" = two pairs, "far" = pairs far apart in both directions."""
        jobs = []
        for n, what in enumerate(said, 1):
            jobs.append(self.job(night(n), 0.7 if isinstance(what, str) else what, rounds=3 if what == "few" else 4))
            if what == "far":
                for x in jobs[-1]:
                    x["value"] = 100 * {2: 0.7, 3: 1.0, 4: 1.4}.get(x["round"], 1) if x["side"] else 100
        return changed.in_turns(jobs)

    def test_the_two_newest_sessions_that_say_anything_decide(self):
        for said, sign, way in (((0.7, 0.7), -1, 0), ((1.3, 1.3), 1, 0),
                                ((0.7, 0.7, 1.0), 0, 0),                    # a newer one that says the same takes it back
                                ((0.7, "few", 0.7), -1, 0), ((0.7, "far", 0.7), -1, 0),
                                ((0.7, 0.7, "few"), -1, 0), ((0.7, 0.7, "far"), -1, 0),
                                ((1.0, 0.7), 0, -1), ((0.7, 0.7, 1.0, 0.7), 0, -1),      # not decided yet
                                ((1.0, 0.7, 0.7), -1, 0), ((1.3, 0.7, 0.7), -1, 0),      # an old answer holds nothing up for ever
                                ((0.7, 0.7, 1.3), 0, 1), ((0.7, "few"), 0, -1), ((0.7, 1.0, "few"), 0, 0), ((0.7, 1.0, 0.7), 0, -1)):
            found = self.nights_of(*said)
            self.assertEqual((found["sign"], found["way"]), (sign, way), said)

    def test_the_word_of_a_session(self):
        same = "the middle pair of launches is not more than 5 % apart"
        for said, word, why in ((1.0, 0, same), (0.97, 0, same), (0.7, -1, ""), (1.3, 1, ""), ("far", None, "the pairs of launches do not all point the same way"),
                                ("few", None, "too few pairs: 2 of 3 pairs of launches count, 1 was taken out, and it takes 3")):
            found = self.nights_of(said)
            self.assertEqual((found["word"], found["why"]), (word, why), said)
        for rounds in (3, 1):       # two pairs that lie close together, and none at all, do not say "the same"
            self.assertEqual(changed.in_turns([self.job(night(1), 1.0, rounds=rounds)])["word"], None)
        first = [x for x in self.job(night(1), 1.3, rounds=9) if x["round"] in (1, 3, 5, 7)]      # the faster one ran first in every pair
        self.assertEqual(changed.in_turns([first])["word"], None)

    def test_a_phone_of_the_bench_asks_for_its_own_limit(self):
        """At a place where neighbouring launches of one version lie up to 15 % apart."""
        found = lambda *ratios: self.own(*([self.job(night(n), ratio, start=100) for n, ratio in enumerate(ratios, 1)]))
        self.assertEqual([found(ratio)["way"] for ratio in (0.8, 0.9, 1.1, 1.2)], [-1, 0, 0, 1])
        self.assertEqual((found(0.8)["sign"], found(0.8, 0.8)["sign"], found(1.2, 1.2)["sign"]), (0, -1, 1))      # one session decides nothing
        self.assertEqual((found(0.9, 0.9)["word"], found(0.9)["why"]), (None, changed.RESTLESS_WORDS))      # and is not "the same"
        self.assertEqual((found(0.8, 0.8, 0.9)["sign"], found(0.8, 0.8, 1.0)["sign"]), (-1, 0))
        self.assertEqual(found(1.0)["why"], "the middle pair of launches is not more than 5 % apart")

    def test_a_session_is_judged_by_the_limit_known_before_it(self):
        """A limit that rises takes back nothing that two sessions have called."""
        slower = [self.job(night(n), 0.8, start=100) for n in (1, 2, 3)]
        get = lambda days, limits, *keys: [self.own(*days, limit=limits)[k] for k in keys]
        self.assertEqual(get(slower, (15.0, 15.0, 30.0), "sign", "shown", "limit", "sessions"), [-1, 1, 15.0, 2])
        self.assertEqual(get(slower[::-1], (30.0, 15.0, 15.0), "sign", "shown", "limit"), [-1, 1, 15.0])          # of the sessions as given
        self.assertEqual(get(slower[:2], (30.0, 15.0), "sign", "way", "sessions"), [0, -1, 1])
        self.assertEqual(get(slower[:2], (15.0, 30.0), "sign", "way", "shown"), [0, -1, 0])                 # the second one says nothing, and hides nothing
        other = self.own(*slower[:2], self.job(night(3), 1.0, start=100), limit=(15.0, 15.0, 30.0))
        self.assertEqual((other["sign"], other["word"]), (0, 0))                            # a session that shows the same does take it back

    def test_only_pairs_from_a_free_clock_count_on_a_phone_of_the_bench(self):
        self.assertEqual(self.own(self.job(night(1), 0.7, start=100))["way"], -1)
        low = self.own(self.job(night(1), 0.7, start=80))
        self.assertEqual((low["way"], low["word"], low["last"].counted), (0, None, 0))

    def test_what_the_pairs_say_in_a_sentence(self):
        exact = lambda ratio, n=1, hour=20, rounds=4, first=None: [dict(x, value=1000 * (ratio if x["side"] else 1)) for x in
                                                                   self.job(night(n, hour), 1, rounds, start=100) if first is None or x["round"] % 2 == first]
        said = lambda *sessions: changed.turns_words(self.own(*sessions))
        slower = exact(0.858)
        self.assertEqual(said(slower), "Not decided yet: slower in 3 of 3 pairs, by 14.2 % in the middle one. One session so far; it takes two.")
        self.assertEqual(said(exact(0.858, hour=5), exact(0.858, hour=12)), "Not decided yet: slower in 3 of 3 pairs, by 14.2 % in the middle one. "
                         "2 sessions less than 12 hours apart so far; it takes two further apart.")
        self.assertEqual(said(slower, exact(0.858, 2)), "Slower: by 14.2 % in the middle pair, in two sessions.")
        self.assertEqual(said(exact(1.2), exact(1.2, 2), exact(1.2, 3)), "Faster: by 20.0 % in the middle pair, in three sessions.")
        self.assertEqual(said(exact(0.9)), "Too small to tell: the same version alone moves this much between launches here.")
        self.assertEqual(said(exact(0.98)), "The same: the middle pair is not more than 5 % apart.")
        mixed = exact(0.8)
        mixed[-1]["value"] = 2000
        self.assertEqual(said(mixed), "No answer: the pairs of launches do not all point the same way.")
        for rounds, words in ((3, "only 2 pairs count, and it takes 3."), (2, "only 1 pair counts, and it takes 3."), (1, "no pair counts, and it takes 3.")):
            self.assertEqual(said(exact(0.7, rounds=rounds)), "Not decided: " + words)
        warm = "No answer: the same version ran first in every pair of launches."
        self.assertEqual(said(exact(0.7, rounds=9, first=0)), warm)        # the new one second every time: warming up alone looks like this

    def learned(self, *places):
        """What is known of places: (device, prompt, size of all 40 differences, the days of January they are from)."""
        return patch.object(changed, "LAUNCHES", {(device, "CPU", "llama.cpp", prompt, "decode", way): [
            (changed.moment(night(days[i % len(days)])), size, True) for i in range(40)] for device, prompt, size, days, way in places})

    def test_which_way_decides_is_fixed_before_the_session(self):
        """The pairs decide only where their limit is the smaller one, and only where there is one."""
        ask = lambda device, task=LONG, way="reply 1", **more: changed.turns_limit((device, "CPU", "llama.cpp", task, "decode"), way, **more)
        restless = [entry(d, prompt=p, metric="decode", runtime="llama.cpp", sizes=[60.0, 30.0]) for d, p in (("a", "long"), ("b", "long"), ("a", "short"))]
        days = range(1, 9)
        with moves(*restless, entry("calm", prompt="long", metric="decode", runtime="llama.cpp")), self.learned(
                ("a", "long", 12.5, days, "reply 1"), ("a", "short", 14.0, days, "reply 1"), ("b", "long", 30.0, days, "reply 1"),
                ("calm", "long", 6.0, days, "reply 1")):
            self.assertEqual([ask(d) for d in ("a", "b", "calm", "none")], [12.5, None, None, None])
            self.assertEqual((ask("a", SHORT), ask("a", way="reply 2")), (14.0, None))
            self.assertEqual([ask("a", before=changed.moment(night(day))) for day in (7, 6)], [12.5, None])       # 30 differences, then 25

    def test_a_new_way_of_measuring_waits_for_its_own_count(self):
        new = lambda n, way="reply 2", both=True: [dict(x, way=way if both or x["side"] else "reply 1") for x in self.job(night(n), 0.7, start=100)]
        where = "a", "CPU", "llama.cpp", LONG, "decode"
        with moves(entry("a", prompt="long", metric="decode", runtime="llama.cpp", sizes=[60.0, 30.0])), self.learned(
                ("a", "long", 12.5, range(1, 9), "reply 1"), ("a", "long", 12.5, (11, 13), "reply 2"), ("a", "long", 12.5, range(1, 9), "reply 3")):
            self.assertEqual(changed.own_turns([new(20, "reply 1")], *where)["limit"], 12.5)
            self.assertEqual(changed.turns_missing([new(20, "reply 1")], *where), "")
            self.assertEqual([changed.pairs_limit(new(day, way), *where) for day, way in ((20, "reply 1"), (5, "reply 1"), (20, "reply 2"))], [12.5, None, None])      # what came later does not count
            self.assertEqual(changed.turns_missing([new(20)], *where), "Compared session with session. Pairs of launches inside one session decide only "
                             "after 5 sessions and 30 pairs of one version measured this way; so far 2 and 40.")
            self.assertIn("so far 1 and 20", changed.turns_missing([new(12)], *where))          # the nights before it
            self.assertIsNone(changed.pairs_limit(new(20, "reply 3", both=False), *where))       # the two versions were not measured alike
            self.assertEqual(changed.turns_missing([new(20, "reply 3", both=False)], *where),
                             "Pairs of launches are not compared: the two versions were not measured alike (reply 1 and reply 3).")
        with moves(entry("a", prompt="long", metric="decode", runtime="llama.cpp")):
            self.assertEqual(changed.turns_missing([new(20)], *where), "")                       # nothing to gain at a calm place

    def test_why_two_versions_are_not_read_in_pairs(self):
        """A record without the command says nothing of the options: only two commands that differ do."""
        where = "a", "CPU", "llama.cpp", LONG, "decode"

        def said(*ways, command=(True, True)):
            launches = [dict(x, way=ways[x["side"]], engine=("b13368", "b13642")[x["side"]], command=command[x["side"]]) for x in self.job(night(20), 0.7, start=100)]
            return changed.turns_missing([launches], *where)
        with moves(entry("a", prompt="long", metric="decode", runtime="llama.cpp", sizes=[60.0, 30.0])):
            lost = "Pairs of launches are not compared: the records of {} do not hold the command that started the engine."
            self.assertEqual(said("cli-v3, -t 6", "cli-v3", command=(True, False)), lost.format("b13642"))
            self.assertEqual(said("cli-v3", "cli-v3, -t 6", command=(False, True)), lost.format("b13368"))
            self.assertEqual(said("cli-v3, -t 6", "cli-v3, -t 4"), "Pairs of launches are not compared: the two versions ran with other options (-t 6 and -t 4).")
            self.assertEqual(said("cli-v3, -t 6", "cli-v3"), "Pairs of launches are not compared: the two versions ran with other options (-t 6 and none).")
            self.assertNotIn("options", said("cli-v3", "cli-v4", command=(False, False)))

    def test_no_difference_seen_takes_a_whole_pair(self):
        """Five sessions and 30 pairs of runs, as many as a place takes for a limit of its own."""
        some = lambda days, n: [(night(day), side(100, 0.5, n=n), side(101, 0.5, n=n)) for day in range(1, days + 1)]
        self.assertEqual([changed.complete(some(*x)) for x in ((5, 6), (5, 5), (4, 10), (1, 30))], [True, False, False, False])
        self.assertFalse(changed.complete([(at, dict(old, n=2), new) for at, old, new in some(5, 30)]), "a session with too few runs says nothing")

    def test_what_is_not_called_and_not_equal(self):
        """One sentence for the page and for the sheet of a release."""
        place = "SM-S942Q", "GPU", "LiteRT-LM", "short-chat", "decode"
        lapped = lambda day: (night(day), dict(median=100, low=80, high=101, n=3), dict(median=88, low=79, high=99, n=3))
        said = lambda *some: changed.undecided_words(changed.verdict(list(some), "android", place), list(some))
        self.assertEqual(said(lapped(1)), changed.OVERLAP_WORDS)
        self.assertEqual(said(lapped(1), lapped(2)), changed.OVERLAP_WORDS + " in 2 of 2 sessions")

    def test_three_pairs_of_one_version(self):
        self.assertAlmostEqual(changed.by_chance(1), 0.25)
        self.assertAlmostEqual(changed.by_chance(0.1), 0.007)

    def test_which_session_is_shown(self):
        self.assertEqual([self.nights_of(*said)["shown"] for said in ((0.7, 0.7, "few"), (0.7, "few"), (0.7, 0.7, 1.0), ("few",))], [1, 0, 2, 0])
        self.assertEqual({k: self.nights_of(1.0, 0.7, "few", 0.7)[k] for k in ("nights", "sessions")}, dict(nights=2, sessions=2))

    def test_what_a_session_says_is_lab_pairs_answer(self):
        with patch.object(lab_pairs, "verdict", return_value=lab_pairs.Verdict(0, True, 0.5, 9, 9, {}, "")) as called:
            self.assertEqual(changed.in_turns([self.job(night(1), 1.3), self.job(night(2), 1.3)])["sign"], -1)
        self.assertEqual(called.call_count, 2)


class OneWord(unittest.TestCase):
    """One number has one word, whoever asks: the rule looks its limits up, and nobody hands it one."""
    restless = "SM-S942Q", "CPU", "llama.cpp", "short-chat", "prefill"

    def test_the_limits_are_the_ones_of_the_place(self):
        limit = changed.place_limit(*self.restless)
        self.assertGreater(limit, changed.RESTLESS)
        nights = [(night(n), side(100, 0.5), side(100 - changed.least(limit, -1) + 2, 0.5)) for n in (1, 2)]
        found = changed.verdict(nights, "android", self.restless)
        self.assertEqual((found["sign"], found["limit"], found["each"], found["known"]), (0, limit, limit, True))
        self.assertEqual(changed.judged(nights, limit)["sign"], -1)       # what a reader would say that left the place's own limit out
        self.assertEqual(changed.verdict([(at, old, side(100 - changed.least(limit, -1) - 2, 0.5)) for at, old, _ in nights], "android", self.restless)["sign"], -1)

    def test_a_place_without_a_history_says_so_itself(self):
        found = changed.verdict([(night(1), side(100, 0.5), side(92, 0.5))], "android", ("A new phone", "CPU", "LiteRT-LM", "short-chat", "prefill"))
        self.assertFalse(found["known"])
        self.assertIn("not enough history on this device yet", changed.words(found))

    def test_few_runs_have_their_own_limit(self):
        few = changed.thin_limit("android", "GPU", "decode")
        for size, want in ((few + 5, 1), (few - 5, 0)):
            found = changed.verdict([(night(1), side(100, 0.5, n=2), side(100 + size, 0.5, n=2))], "android", ("SM-S942Q", "GPU", "LiteRT-LM", "short-chat", "decode"))
            self.assertEqual((found["sign"], found["few"]), (want, True))
        self.assertEqual(changed.verdict([(night(1), side(100, 0.5, n=2), side(100 + few + 5, 0.5, n=2))], "android",
                                         ("SM-S942Q", "GPU", "LiteRT-LM", "short-chat", "decode"))["limit"], few)

    def test_the_memory_has_one_limit_everywhere(self):
        found = changed.verdict([(night(1), side(600, 1), side(660, 1))], "android", ("SM-S942Q", "GPU", "LiteRT-LM", "short-chat", "memory"))
        self.assertEqual((found["sign"], found["limit"], found["each"], found["known"]), (1, changed.ONE_NIGHT, changed.MORE_NIGHTS, True))

    def test_nobody_hands_the_rule_a_limit(self):
        """judged() takes limits as numbers: count_moves.py makes them, and the tests try them. Every other program asks verdict()."""
        top = Path(changed.__file__).resolve().parent
        asks = {str(p.relative_to(top)) for p in top.rglob("*.py") if re.search(r"\bchanged\.judged\(|from changed import[^\n]*\bjudged\b", p.read_text(encoding="utf-8"))}
        self.assertEqual({name for name in asks if not Path(name).name.startswith("test_")}, {"count_moves.py"})


if __name__ == "__main__":
    unittest.main()
