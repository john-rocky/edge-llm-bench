#!/usr/bin/env python3
"""The rule for "the new version changed this number" (changed.py), its counts (scripts/data/version_moves.json) and the tool that
makes them (count_moves.py). Synthetic rows and a small tree in a temp dir; no device, no network.

  python3 scripts/test_changed.py     # exit 0 = pass
"""
import contextlib
import csv
import datetime
import io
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
        self.assertEqual([round(changed.swing(*x), 1) for x in ((side(100), side(150)), (side(150), side(100)), (side(100), side(100)))], [50, 50, 0])
        for limit in (5, 7, 33, 50, 99.9):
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

    def test_a_device_of_your_own_has_its_counts_in_a_file_of_its_own(self):
        where = "My phone", "CPU", "LiteRT-LM", SHORT, "prefill"
        with moves(entry("Shared phone", sizes=[30.0] * 5)):
            self.assertEqual((changed.known(*where), changed.place_limit(*where)), (False, 30.0))
            changed._places.clear()
            changed.own_moves().write_text(json.dumps(dict(places=[entry("My phone", sizes=[90.0] * 5)])), encoding="utf-8")
            self.assertEqual((changed.known(*where), changed.place_limit(*where)), (True, 90.0))
            self.assertEqual(changed.place_limit("Shared phone", *where[1:]), 30.0)
        self.assertEqual(changed.own_moves(), Path(changed.__file__).resolve().parent / "data/version_moves.local.json")
        with open(Path(changed.__file__).resolve().parent.parent / ".gitignore", encoding="utf-8") as fh:
            self.assertIn("/scripts/data/version_moves.local.json\n", fh.readlines())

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

    def near(self, sizes, nights=5, month=1, free=True):
        """These differences at one place, spread over so many nights."""
        at = lambda i: datetime.datetime(2099, month, 1 + i % nights, 20, tzinfo=datetime.timezone.utc)
        return [(at(i), size, free) for i, size in enumerate(sizes)]

    def test_the_limit_for_pairs_lets_one_in_ten_pass(self):
        found = lambda sizes, **more: tuple(changed.turns_known(self.near(sizes, **more))[k] for k in ("differences", "nights", "limit"))
        self.assertEqual(found([1.0] * 27 + [30.0] * 3), (30, 5, 5.0))                  # three of thirty may pass
        self.assertEqual(found([1.0] * 26 + [12.34] + [30.0] * 3), (30, 5, 12.4))       # the fourth one is the limit
        self.assertEqual(found([1.0] * 25 + [30.0] * 4), (29, 5, None))
        self.assertEqual(found([1.0] * 26 + [30.0] * 4, nights=4), (30, 4, None))
        self.assertEqual(found([]), (0, 0, None))

    def test_launches_known_to_have_begun_free_go_before_the_others(self):
        found = lambda *parts: tuple(changed.turns_known(sum(parts, []))[k] for k in ("differences", "limit", "starts"))
        others = self.near([40.0] * 40, free=False)
        self.assertEqual(found(self.near([8.0] * 30), others), (30, 8.0, "free"))
        self.assertEqual(found(self.near([8.0] * 29), others), (69, 40.0, "not recorded"))
        self.assertEqual(found(self.near([8.0] * 30, nights=4), others), (70, 40.0, "not recorded"))

    def test_the_newest_nights_count_alone_where_they_are_rougher(self):
        """300 calm differences before them. Five of 20 past their limit would call one version in 4 of 100 sessions, four in 2.6."""
        for over, limit in ((5, 25.0), (4, 5.0)):
            newest = self.near([1.0] * (20 - over) + [25.0] * over, month=2)
            self.assertEqual(changed.turns_known(self.near([1.0] * 300) + newest)["limit"], limit, over)
        few = self.near([1.0] * 300, nights=4) + self.near([1.0] * 15 + [25.0] * 5, month=2)      # too few nights before them to be held against
        self.assertEqual(changed.turns_known(few)["limit"], 5.0)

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

    def test_a_thread_number_that_is_written_down_later_parts_no_two_measurements(self):
        records = type("Records", (), {"of": staticmethod(lambda row: {"conditions": row["conditions"]})})

        def alike(**conditions):
            return count_moves.alike([{"conditions": conditions, "model_file": "m.gguf", "quantization": "Q4"}], records)

        self.assertEqual(alike(), alike(threads=4, threadsChosenBy="engine"))
        self.assertEqual(alike(threads="engine default"), alike(threads=16, threadsChosenBy="engine"))
        said = {"engineCommand": "llama-cli -t 4"}
        self.assertEqual(alike(**said), alike(**said, threads=4, threadsChosenBy="bench"))      # the command holds the number
        self.assertNotEqual(alike(), alike(threads=4, threadsChosenBy="bench"))                 # no command holds it
        self.assertNotEqual(alike(threads=2, threadsChosenBy="model"), alike(threads=6, threadsChosenBy="model"))
        overlay = dict(threads="engine default", threadsChosenBy="model")
        self.assertNotEqual(alike(**overlay, intraOpThreads=2), alike(**overlay, intraOpThreads=6))
        self.assertNotEqual(alike(threads=4), alike(threads=6))                 # written down before: compared as before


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

    def test_helper_runs_teach_no_limits(self):
        for day in (1, 2):
            for mode in ("", "-drafter-off", "-drafter-on", "-drafter-adaptive"):
                self.sitting(f"dashboard-{day}{mode}", day, 1, 100, runtime="litert-lm-gpu" + mode)
        self.counted()
        self.assertEqual({r["runtime"] for r in count_moves.rows_of(self.root)}, {"litert-lm-gpu"})

    def test_same_release_with_a_different_fixed_prompt_is_no_move(self):
        for day, speed, suffix in ((1, 100, ""), (2, 50, "+text-prompt"), (3, 60, "+text-prompt")):
            self.sitting(f"2026-12-0{day}-dashboard-a", day, 1, speed, task="native-benchmark-1024x256", harness_stamp="cli" + suffix)
        self.counted()
        found = count_moves.count(count_moves.measurements(self.root))
        self.assertEqual([(a["median"], b["median"]) for a, b in found["Phone", "GPU", "LiteRT-LM", "long", "prefill"]["next night"]],
                         [(500, 600)])

    def test_alike_measurements_are_compared_and_only_their_counted_runs(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        self.sitting("2026-12-01-dashboard-b", 1, 5, 90)
        self.sitting("2026-12-03-dashboard-c", 3, 1, 80)
        self.assertEqual(self.counted(), {"one night": [(100, 90, 3)], "next night": [(100, 80, 3), (90, 80, 3)]})
        self.assertEqual(self.counted(until="2026-12-02"), {"one night": [(100, 90, 3)]})

    def test_launches_of_several_passes(self):
        """On the Mac each pass is a run, and the number is the middle one of the launches' own middles: 81, not the runs' 100.5. A launch
        of two or three passes, such as a session's anchor row, is in none of them beside one of four. A Windows launch of five passes is one
        run: the middle of its passes 2 to 4."""
        def runs(platform, launches):
            return [{**dict.fromkeys(self.COLUMNS, ""), **dict(
                campaign="c", source=f"{at}.jsonl", platform=platform, device="PC", runtime="litert-lm-gpu", engine_version="v1", task=LONG,
                timestamp=f"2026-12-01T{at:02}:{0 if platform == 'windows' else i:02}:00Z", cold_run=str(i == 1), decode_tps=str(speed),
                prefill_tps=str(speed * 10), counted_pass="5" if platform == "windows" else "", launch_pass=str(i) if platform == "windows" else "")}
                    for at, launch in enumerate(launches) for i, speed in enumerate(launch, 1)]
        for platform, launches, want in (("mac", [[20, 100, 101, 102], [20, 60, 61, 200]], dict(median=81, low=60, high=200, n=6)),
                                         ("mac", [[20, 60, 61], [20, 100, 101, 102]], dict(median=101, low=100, high=102, n=3)),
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

    def test_neighbouring_launches_of_one_version(self):
        """Every two launches that followed each other in one session: 99, 100, 101. The one that built the cache has no neighbour."""
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        self.sitting("2026-12-01-dashboard-b", 1, 2, 200, version="v1.1.0")
        self.sitting("2026-12-01-dashboard-lab", 1, 3, 100, device="Phone (DDP x)")
        self.counted()
        place = ("Phone", "GPU", "LiteRT-LM", "short", "decode", "reply 1")
        sizes = lambda: [round(size, 2) for _, size, _ in count_moves.neighbours(self.root)[place]]
        self.assertEqual(sizes(), [1.01, 1.0, 0.5, 0.5])
        self.assertEqual({where[0] for where in count_moves.neighbours(self.root)}, {"Phone"})

        def conditions(run, **more):
            path = os.path.join(self.root, "results", "raw", "2026-12-01-dashboard-a", f"run{run}.json")
            with open(path) as fh:
                record = json.load(fh)
            record["conditions"].update(more)
            with open(path, "w") as fh:
                json.dump(record, fh)
        clock = lambda start: dict(cpuMaxFreqMHz={"policy0": dict(start=start, hw=1000)})
        for run, start in ((1, 1000), (2, 950), (3, 940)):      # free, free, not free
            conditions(run, **clock(start))
        self.assertEqual(sizes(), [1.01, 0.5, 0.5])
        self.assertEqual([known for _, _, known in count_moves.neighbours(self.root)[place]], [True, False, False])
        conditions(2, countedPass=2)          # measured another way than the two beside it
        self.assertEqual(sizes(), [0.5, 0.5])
        conditions(2, countedPass=1)
        self.assertEqual(sizes(), [1.01, 0.5, 0.5])
        conditions(1, engineCache={"gpuCache": "built"})
        self.assertEqual(sizes(), [0.5, 0.5])
        self.assertEqual(count_moves.neighbours(os.path.join(self.root, "none")), {})
        conditions(1, engineCache={})
        self.assertEqual(sizes(), [1.01, 0.5, 0.5])
        path = os.path.join(self.root, "results", "raw", "2026-12-01-dashboard-a", "run1.json")
        os.truncate(path, 20)                 # a record that is cut off, or not there: left out, and the others are counted
        self.assertEqual(sizes(), [0.5, 0.5])
        os.remove(path)
        self.assertEqual(sizes(), [0.5, 0.5])

    def test_each_launch_stands_in_one_pair_of_directions(self):
        """99, 100, 101 after the launch that built the cache: one pair, up. Then with a launch from a clock that was not free, and in another way."""
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        self.sitting("2026-12-02-dashboard-b", 2, 1, 100, runtime="llama.cpp")
        self.counted()

        def found(campaign="2026-12-01-dashboard-a", **by_run):
            for run, more in by_run.items():
                path = os.path.join(self.root, "results", "raw", campaign, f"{run}.json")
                with open(path) as fh:
                    record = json.load(fh)
                record["conditions"].update(more)
                with open(path, "w") as fh:
                    json.dump(record, fh)
            return {k: [way for _, way in v["decode"]] for k, v in count_moves.directions(count_moves.phone_rows(self.root)).items()}
        self.assertEqual(found(), {("Phone", "reply 1"): [1, 1]})
        clock = lambda start: dict(cpuMaxFreqMHz={"policy0": dict(start=start, hw=1000)})      # noqa: E731
        self.assertEqual(found(run1=clock(1000), run2=clock(940), run3=clock(1000)), {("Phone", "reply 1"): [1]})
        self.assertEqual(found(run2=clock(950)), {("Phone", "reply 1"): [1, 1]})
        self.assertEqual(found(run1=dict(engineCache={"gpuCache": "built"})), {("Phone", "reply 1"): [1, 1]})        # 100 and 101 are a pair then
        self.assertEqual(found(run2=dict(engineCache={"gpuCache": "built"})), {("Phone", "reply 1"): [1]})
        second = dict(countedPass=2, restBeforeSecondPassSeconds=120)
        self.assertEqual(found("2026-12-02-dashboard-b", run1=second, run2=second, run3=second), {("Phone", "reply 2, 120 s before it"): [1]})
        self.assertEqual(len(count_moves.phone_rows(self.root, since="2026-12-02")), 1)
        self.assertEqual(count_moves.learnt(self.root)[0], count_moves.neighbours(self.root))
        self.assertEqual(count_moves.phone_rows(os.path.join(self.root, "none")), [])

    def test_one_version_from_two_folders_in_turns(self):
        """Its own folder is 2 % slower; the row beside it carries another file name."""
        own_place, flat_place = "/p/engines/v1.0.0/bin/tool", "cd /p && ./tool"

        def list_of(day, rounds=5, own=0.98, commands=(flat_place, own_place), **more):
            name = f"2026-12-{day:02}-dashboard-both"
            folder = os.path.join("results", "raw", name)
            os.makedirs(os.path.join(self.root, folder))
            for n in range(1, rounds + 1):
                for place, side in enumerate((0, 1) if n % 2 else (1, 0)):
                    source = os.path.join(folder, f"run{n}{'_besidev1.0.0' * side}.json")
                    with open(os.path.join(self.root, source), "w") as fh:
                        json.dump({"conditions": {"roundPlace": {"round": n}, "engineCommand": commands[side], "launchID": f"{n}-{side}",
                                                  "cpuMaxFreqMHz": {"policy0": dict(start=1000, hw=1000)}}}, fh)
                    self.rows.append({**dict.fromkeys(self.COLUMNS, ""), **dict(
                        campaign=folder, source=source, platform="android", device="Phone", runtime="llama.cpp", engine_version="v1.0.0", engine_artifact="b" * 64,
                        model_id="org/Model-1B", model_file="m.gguf", task=SHORT, timestamp=f"2026-12-{day:02}T01:{2 * n + place:02}:00Z", cold_run="True",
                        first_ever="False", decode_tps=str(100 * (own if side else 1)), prefill_tps="1000", harness_stamp="cli"), **more})

        def found():
            self.counted()
            return {k: {speed: [round(ratio, 3) for _, ratio in pairs] for speed, pairs in v.items()} for k, v in
                    count_moves.folders(count_moves.phone_rows(self.root)).items()}
        place = "Phone", "CPU", "llama.cpp", "reply 1"
        list_of(1)
        self.assertEqual(found(), {place: dict(prefill=[1.0] * 5, decode=[0.98] * 5)})
        list_of(2, commands=[own_place] * 2)               # both from its own: nothing to compare
        list_of(3, commands=(None, own_place))             # where one started is not on record
        self.assertEqual(found(), {place: dict(prefill=[1.0] * 5, decode=[0.98] * 5)})
        list_of(4, rounds=3, own=1.01)
        self.assertEqual(found()[place]["decode"], [0.98] * 5 + [1.01] * 3)

    def test_a_reply_that_repeats_itself_is_no_neighbour(self):
        """What the page keeps apart (regression_watch.harness_of) is a row of its own here, too: launches with another reply are no repeats."""
        for n in range(1, 5):
            self.rows.append({**dict.fromkeys(self.COLUMNS, ""), **dict(
                campaign="results/raw/2026-12-09-dashboard-reply", source=f"results/raw/2026-12-09-dashboard-reply/run{n}.json", platform="android", device="Phone", runtime="llama.cpp",
                engine_version="v1.0.0", engine_artifact="b" * 64, model_id="org/Model-1B", model_file="m.gguf", task=SHORT, timestamp=f"2026-12-09T01:{2 * n:02}:00Z", cold_run="True",
                first_ever="False", decode_tps=str(100 + 40 * (n > 2)), prefill_tps="1000", harness_stamp="cli", text_check="MARKED:text-repetition-loop" if n > 2 else "")})
        os.makedirs(os.path.join(self.root, "results/raw/2026-12-09-dashboard-reply"))
        for row in self.rows[-4:]:
            with open(os.path.join(self.root, row["source"]), "w") as fh:
                json.dump({"conditions": {"engineCommand": "./tool", "launchID": row["source"], "cpuMaxFreqMHz": {"policy0": dict(start=1000, hw=1000)}}}, fh)
        self.counted()
        self.assertEqual([[round(x["decode_tps"]) for x in ran] for key, ran in count_moves.phone_rows(self.root) if "reply" in key.campaign], [[100, 100], [140, 140]])

    def night(self, name, day, first, second, mark=True, session=dict(admitted=False, spread_only="x"), build="v1.0.0", threads=4):
        """A night of a list that runs v1.0.0 beside itself: four launches of each line in turns, whose order changes every round. The first
        launch of each line builds its caches. The records are the runner's: the second line starts from the release's own folder."""
        tool = "/data/local/tmp/bench"
        flat = f"./litert_lm_main --backend=cpu --model_path={tool}/models/org_Model-1B_m.litertlm --max_num_tokens=2048"
        side = (f"LD_LIBRARY_PATH={tool}/engines/{build} {tool}/engines/{build}/litert_lm_main --backend=cpu "
                f"--model_path={tool}/engines/{build}/models/org_Model-1B_m.litertlm --max_num_tokens=2048")
        folder = os.path.join(self.root, "results", "raw", name)
        os.makedirs(os.path.join(folder, "app-path-android"))
        for i, (line, speed) in enumerate([("", 900), ("s", 900), ("s", second - 1), ("", first - 1), ("", first), ("s", second), ("s", second + 1), ("", first + 1)]):
            record = {"schemaVersion": 1, "id": f"{name}-{i}", "runtime": "litert-lm-cpu", "engineVersion": build if line else "v1.0.0",
                      "engineArtifact": "b" * 64, "task": SHORT, "timestamp": f"2026-12-{day:02}T01:{i:02}:00Z",
                      "model": {"id": "org/Model-1B", "file": "m.litertlm", "quantization": "int8", "sha256": "a" * 64},
                      "device": {"modelIdentifier": "Phone", "systemName": "Android"},
                      "conditions": {"launchID": f"{name}-{i}", "engineCommand": side if line else flat, "threads": threads, "exitCode": 0,
                                     "roundPlace": {"round": i // 2 + 1}, "cpuMaxFreqMHz": {"big": {"start": 2000, "hw": 2000}},
                                     "ynnpackRequested": "default", "textCheck": {"status": "PASS"},
                                     **(dict(engineBuild=build, enableYnnpack=False) if line else {})},
                      "metrics": {"decodeTokensPerSecond": speed, "promptTokensPerSecond": speed * 10, "promptTokenCount": 19,
                                  "generatedTokenCount": 100, "coldRun": True, "firstEver": speed == 900, "initialThermalState": "nominal"}}
            with open(os.path.join(folder, "app-path-android", f"r{i}{f'__beside{build}' if line else ''}_run1.json"), "w") as fh:
                json.dump(record, fh)
        if mark:
            with open(os.path.join(folder, count_moves.SPREAD), "w") as fh:
                fh.write("one version beside itself\n")
        if session:
            with open(os.path.join(folder, "SESSION.json"), "w") as fh:
                json.dump(session, fh)

    def spread(self):
        """What two measurements and what two launches of the night's row did: {when: [(middle, middle)]}, [size]"""
        self.counted()
        place = ("Phone", "CPU", "LiteRT-LM", "short", "decode")
        found = count_moves.count(count_moves.measurements(self.root)).get(place, {})
        launches = count_moves.neighbours(self.root)
        return {when: [(a["median"], b["median"]) for a, b in pairs] for when, pairs in found.items()}, \
            [round(size, 1) for where, them in launches.items() if where[:5] == place for _, size, _ in them]

    def test_a_version_beside_itself_counts_for_the_spread_alone(self):
        """The two lines of a row are two measurements of one night, and their launches are neighbours. The summary has no row of them."""
        self.night("2026-12-01-dashboard-a", 1, 100, 110)
        first = [round(changed.swing(dict(median=a), dict(median=b)), 1) for a, b in zip((109, 99, 100, 110, 111), (99, 100, 110, 111, 101))]
        self.assertEqual(self.spread(), ({"one night": [(100, 110)]}, first))
        with patch.object(count_moves.build_summary, "ROOT", self.root):      # the checkout whose records are counted is this one
            self.assertEqual(self.spread(), ({"one night": [(100, 110)]}, first))
        self.night("2026-12-03-dashboard-b", 3, 105, 120)
        found, launches = self.spread()
        self.assertEqual(found, {"one night": [(100, 110), (105, 120)], "next night": [(100, 105), (110, 105)]})
        self.assertEqual(len(launches), 10)
        self.assertEqual(self.rows, [])
        self.assertEqual({r["only_spread"] for r in count_moves.rows_of(self.root)}, {True})

    def test_a_version_beside_itself_shows_what_the_folder_does_and_whether_launches_lean(self):
        """Each pair of launches that built no cache: how many times as fast from the folder of its own, and whether the second one was the faster."""
        self.counted()
        self.night("2026-12-01-dashboard-a", 1, 100, 110)
        rows = count_moves.phone_rows(self.root)
        found = count_moves.folders(rows)
        self.assertEqual(list(found), [("Phone", "CPU", "LiteRT-LM", "reply 1")])
        self.assertEqual([round(ratio, 3) for _, ratio in found["Phone", "CPU", "LiteRT-LM", "reply 1"]["decode"]], [round(a / b, 3) for a, b in ((109, 99), (110, 100), (111, 101))])
        self.assertEqual([way for _, way in count_moves.directions(rows)["Phone", "reply 1"]["decode"]], [-1, 1, -1])
        self.assertEqual(count_moves.phone_rows(self.root, since="2026-12-02"), [])

    def test_such_a_night_is_counted_with_the_other_nights_of_its_version(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 80, runtime="litert-lm-cpu")
        for i in range(5):          # the run's record as the runner writes it for the row that the night repeats
            path = os.path.join(self.root, self.rows[i]["source"])
            with open(path, "w") as fh:
                json.dump({"conditions": {"threads": 4, "ynnpackRequested": "default", "engineCommand": "./litert_lm_main --backend=cpu "
                                          "--model_path=/data/local/tmp/bench/models/org_Model-1B_m.litertlm --max_num_tokens=2048"},
                           "model": {"sha256": "a" * 64}}, fh)
            self.rows[i].update(harness_stamp="", context_tokens="")
        self.night("2026-12-03-dashboard-b", 3, 100, 110)
        self.assertEqual(self.spread()[0], {"one night": [(100, 110)], "next night": [(80, 100)]})

    def test_which_nights_of_a_version_beside_itself_count(self):
        """One by hand counts; one that the job refused, or whose session cannot be read, does not, and neither does a list without the mark:
        its second line is a release beside the pinned one, and no summary row stands for it here."""
        for want, how in ((1, dict(session=None)), (0, dict(session=dict(admitted=False, reason="anchor-collapse"))), (0, dict(mark=False))):
            with self.subTest(how), tempfile.TemporaryDirectory() as self.root:
                self.night("2026-12-01-dashboard-a", 1, 100, 110, **how)
                self.assertEqual(len(self.spread()[0].get("one night", [])), want)
        with tempfile.TemporaryDirectory() as self.root:
            self.night("2026-12-01-dashboard-a", 1, 100, 110)
            with open(os.path.join(self.root, "results", "raw", "2026-12-01-dashboard-a", "SESSION.json"), "w") as fh:
                fh.write("{")
            self.assertEqual(self.spread(), ({}, []))

    def test_the_newest_night_counts_although_no_table_has_it(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 80)
        self.night("2026-12-03-dashboard-b", 3, 100, 110)
        self.counted()
        with patch.object(sys, "argv", ["count_moves.py", "--root", self.root]), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(count_moves.main(), 0)
        self.assertIn("Phone, CPU, LiteRT-LM, short, decode (reply 1): 5 from 1 ", said.getvalue())

    def test_the_counts_of_a_device_of_your_own_are_written_to_their_own_file(self):
        for day, speed in ((1, 100), (2, 130)):
            self.sitting(f"2026-12-0{day}-dashboard-a", day, 1, speed)
        self.counted()
        for own, want in (([], ({"Phone"}, None)), (["--own", "Phone"], (set(), {"Phone"}))):
            with moves(), patch.object(changed, "MIN_PAIRS", 1), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(sys, "argv", ["count_moves.py", "--root", self.root, "--write", *own]):
                self.assertEqual(count_moves.main(), 0)
                self.assertEqual(tuple({p["device"] for p in json.loads(f.read_text(encoding="utf-8"))["places"]} if f.exists() else None
                                       for f in (changed.MOVES, changed.own_moves())), want)

    def test_two_versions_in_such_a_night_are_not_one(self):
        self.night("2026-12-01-dashboard-a", 1, 100, 110, build="v1.1.0")
        found, launches = self.spread()
        self.assertEqual((found, len(launches)), ({}, 4))       # each version's own launches follow each other

    def test_launches_hours_apart_are_no_neighbours(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        self.rows = self.rows[:4]       # without the run that failed: a launch between two others makes them no neighbours either
        self.rows[3]["timestamp"] = "2026-12-01T04:03:00Z"
        self.counted()
        found = count_moves.neighbours(self.root)["Phone", "GPU", "LiteRT-LM", "short", "decode", "reply 1"]
        self.assertEqual([round(size, 2) for _, size, _ in found], [1.01])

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

    def own(self, *sessions, limit=15.0):
        """These sessions on a phone of the bench, at a place where the pairs decide with this limit, or with one for each session."""
        limits = {changed.moment(min(x["at"] for x in s)): one for s, one in zip(sessions, limit if isinstance(limit, tuple) else [limit] * len(sessions))}
        with patch.object(changed, "turns_limit", lambda where, way, before: limits[before]):
            return changed.own_turns(list(sessions), "phone", "CPU", "llama.cpp", LONG, "decode")

    def job(self, start_at, ratio, rounds=4, built=1, start=80):
        """The launches of one job, the newer version `ratio` times as fast; every second round begins with the newer one."""
        out = []
        for n in range(1, rounds + 1):
            for place, new in enumerate((True, False) if n % 2 else (False, True)):
                out.append(dict(side=int(new), round=n, at=f"{start_at[:14]}{2 * n + place:02}:00Z", job=start_at, built=n <= built,
                                value=100 * (ratio if new else 1) + n, starts={"big": start}, way="reply 1"))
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
        self.assertTrue(changed.known(*self.restless), "the file has a count of its own for this phone")
        with moves(entry("SM-S942Q", runtime="llama.cpp", sizes=[24.0] * 5), entry("SM-S942Q", sizes=[60.0] * 5), entry("Another phone", sizes=[90.0] * 5)):
            limit = changed.place_limit(*self.restless)
            self.assertEqual(limit, 24)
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


class BySigns(unittest.TestCase):
    """The directions of all pairs of launches of two versions, on a phone of the bench whose launches do not lean."""
    WHERE = "phone", "CPU", "llama.cpp", LONG, "decode"

    def setUp(self):
        self.know(self.nights(1, 2))
        self.addCleanup(changed.learn, {})

    def know(self, by_speed, folders=(), reply="reply 1"):
        changed.learn({}, {("phone", reply): by_speed} if by_speed else {}, folders)

    def nights(self, *days, up=6, down=6, hour=18, **other):
        """What launches of one version did in these nights: so many pairs one way and the other once the roles are swapped from pair to pair.
        other: the same for the speed named there."""
        def pairs(up, down, days=days):
            ways = [1] * up + [-1] * down
            return [(changed.moment(night(day, hour)) + datetime.timedelta(minutes=i), way * (-1) ** i) for day in days for i, way in enumerate(ways)]
        return {speed: pairs(**{"up": up, "down": down, **other.get(speed, {})}) for speed in ("prefill", "decode")}

    def session(self, day, *percents, hour=20, start=100.0, way="reply 1", own=(True, True), built=(), swap=True):
        """One session, a pair for each number: how many percent the newer version was faster or (below 0) slower. The order swaps from pair to
        pair. own: whether the older and the newer version started from a folder of their own."""
        out = []
        for n, percent in enumerate(percents, 1):
            for place, new in enumerate((1, 0) if swap and n % 2 else (0, 1)):
                at = changed.moment(night(day, hour)) + datetime.timedelta(minutes=2 * n + place)
                out.append(dict(side=new, round=n, at=at.isoformat(), job=(day, hour), built=n in built, value=1000 * (1 + percent / 100) if new else 1000,
                                starts={"big": start}, way=way, reply=way.split(" -")[0], own_folder=own[new]))
        return out

    def ask(self, *sessions):
        return changed.by_signs(list(sessions), *self.WHERE)

    def said(self, *sessions):
        found = self.ask(*sessions)
        return found and (found["sign"], changed.turns_words(found))

    def test_eight_pairs_one_way_from_two_sessions(self):
        a, b = self.session(5, -5, -4, -6, -7), self.session(6, -5, -4, -6, -3.5)
        self.assertIsNone(self.ask(a))
        self.assertEqual(self.said(a, b), (-1, "Slower: in 8 of 8 pairs, by 5.0 % in the middle one, in two sessions."))
        self.assertEqual(self.said(b, a), self.said(a, b))
        self.assertEqual(self.said(self.session(5, 5, 4, 6, 7), self.session(6, 5, 4, 6, 3.5)), (1, "Faster: in 8 of 8 pairs, by 5.0 % in the middle one, in two sessions."))
        self.assertIsNone(self.ask(self.session(5, -5, -5, -5), b))                                  # seven
        self.assertEqual(self.ask(self.session(5, -5, -5, -5), self.session(6, *[-5] * 5))["sign"], -1)
        self.assertIsNone(self.ask(a, self.session(6, -5, -4, -6, 1)))                               # one the other way
        self.assertIsNone(self.ask(a, self.session(6, -5, -4, -6, 0)))                               # one that shows neither
        found = self.ask(a, b)
        self.assertEqual({k: found[k] for k in ("way", "word", "nights", "sessions", "shown", "limit", "before", "said")},
                         dict(way=0, word=-1, nights=2, sessions=2, shown=1, limit=3.0, before=False, said=changed.moment(b[0]["at"])))
        self.assertEqual((found["last"].faster, found["last"].counted, found["last"].formed), (0, 8, 8))

    def test_two_sessions_are_twelve_hours_apart(self):
        a = self.session(5, *[-5] * 4, hour=8)
        self.assertIsNone(self.ask(a, self.session(5, *[-5] * 4, hour=19)))
        self.assertEqual(self.ask(a, self.session(5, *[-5] * 4, hour=20))["sign"], -1)
        self.assertIsNone(self.ask(self.session(5, *[-5] * 12)))                                     # many pairs of one night are one night

    def test_the_third_session_is_the_last_look(self):
        a, b, c = self.session(5, -5, -5, -5, 2), self.session(6, *[-5] * 4), self.session(7, *[-5] * 4)
        self.assertIsNone(self.ask(a, b))
        self.assertEqual(self.said(a, b, c), (-1, "Slower: in 11 of 12 pairs, by 5.0 % in the middle one, in three sessions."))
        self.assertEqual(self.said(a, b, self.session(7, -5, -5, -5, 2)), (0, "No order: 10 of 12 pairs of launches point one way in three sessions, and it takes 11."))
        self.assertEqual(self.ask(a, b, self.session(7, -5, -5, -5, 2), *(self.session(day, *[-5] * 9) for day in (8, 9)))["sign"], 0)      # nothing later is asked
        self.assertEqual(self.ask(b, c, self.session(8, 2, 2, -5, -5))["sign"], 0)                   # what two sessions called and the third one does not bear out
        self.assertIsNone(self.ask(a, b, self.session(7, *[-5] * 3)))                                # eleven pairs: one more look
        self.assertEqual(self.ask(a, b, self.session(7, *[-5] * 3), self.session(8, -5))["sign"], -1)
        later = [self.session(day, *[-9] * 9) for day in (8, 9)]
        self.assertEqual(self.ask(*(self.session(day, *[-2] * 4) for day in (5, 6, 7)), *later)["sign"], 0)      # too small then; the larger pairs came too late
        many = self.session(5, *[-5] * 6), self.session(6, *[-5] * 5, 2)
        self.assertIsNone(self.ask(*many))                                                          # twelve from two sessions: all of them, or a third session
        self.assertEqual(self.said(self.session(5, -2, -2, -2, 1), *(self.session(day, *[-2] * 4) for day in (6, 7))),
                         (0, "Too small to tell: 11 of 12 pairs of launches point one way in three sessions, but the middle one is not more than 3 % apart."))

    def test_later_pairs_take_a_call_back(self):
        """After the third session no call is made any more, and one that was made ends with eight later pairs from two nights when no more than half of
        them point its way."""
        called = [self.session(day, *[-10] * 4) for day in (5, 6, 7)]
        later = lambda *some: self.said(*called, *(self.session(day, *percents) for day, percents in enumerate(some, 8)))      # noqa: E731
        stands = (-1, "Slower: in 12 of 12 pairs, by 10.0 % in the middle one, in three sessions.")
        gone = lambda ahead, pairs: (0, f"Slower in 12 of 12 pairs of launches up to 7 January, but in {ahead or 'none'} of the {pairs} since then.")      # noqa: E731
        self.assertEqual(later([30] * 4, [30] * 4), gone(0, 8))
        self.assertEqual(later([30] * 4, [30] * 4, [30] * 4), gone(0, 12))
        self.assertEqual(later([0] * 4, [0] * 4), gone(0, 8))                                       # as fast as the older one
        self.assertEqual(later([-10, -10, 1, 1], [-10, -10, 1, 1]), gone(4, 8))
        for some in ([[30] * 4], [[30] * 8], [[30] * 4, [30] * 3], [[-10, -10, 1, 1], [-10, -10, -10, 1]], [[-10] * 4] * 3):       # one night; seven pairs; five of eight
            self.assertEqual(later(*some), stands, some)
        for some in ((self.session(8, *[30] * 4, way="reply 1 -ub 60"), self.session(9, *[30] * 4)),               # four of them measured in another way
                     (self.session(8, *[30] * 8), self.session(9, *[30] * 4, start=90.0))):                       # the second night has no pair that counts
            self.assertEqual(self.said(*called, *some), stands)
        found = self.ask(*called, *(self.session(day, 30, 30, 20, 20) for day in (8, 9)))            # and what is shown then is what these pairs say
        self.assertEqual((found["word"], found["shown"], found["said"], round(found["last"].ratio, 3)), (0, 4, changed.moment(night(9, 20)) + datetime.timedelta(minutes=2), 1.249))
        two = called[:2]                                                                             # called by two sessions: the third look comes first
        self.assertEqual(self.said(*two, self.session(8, *[30] * 4))[0], 0)

    def test_a_call_stands_while_later_sessions_are_too_short(self):
        two = [self.session(day, *[-10] * 4) for day in (5, 6)]
        short = self.session(7, -10, -10, 4)
        self.assertEqual(self.said(*two, short), (-1, "Slower: in 8 of 8 pairs, by 10.0 % in the middle one, in two sessions."))
        self.assertEqual(self.ask(*two, short)["shown"], 1)
        self.assertEqual(self.said(*two, short, self.session(8, -10)), (-1, "Slower: in 11 of 12 pairs, by 10.0 % in the middle one, in four sessions."))
        self.assertEqual(self.said(*two, short, self.session(8, 4)), (0, "No order: 10 of 12 pairs of launches point one way in four sessions, and it takes 11."))

    def test_the_middle_one_is_more_than_three_percent_off(self):
        for percent, sign in ((-3.0, None), (-3.1, -1), (3.0, None), (3.1, 1)):
            found = self.ask(*(self.session(day, *[percent] * 4) for day in (5, 6)))
            self.assertEqual(found and found["sign"], sign, percent)

    def test_each_version_begins_two_pairs(self):
        """All pairs with the newer one second, and all but one: the second launch may be the slower one whatever it runs."""
        self.assertIsNone(self.ask(*(self.session(day, *[-5] * 4, swap=False) for day in (5, 6))))
        self.assertIsNone(self.ask(self.session(5, *[-5] * 7, swap=False), self.session(6, -5)))
        self.assertEqual(self.ask(self.session(5, *[-5] * 6, swap=False), self.session(6, -5, -5, -5))["sign"], -1)
        self.assertIsNone(self.ask(*(self.session(day, *[-5] * 4, swap=False) for day in (5, 6, 7))))

    def test_only_pairs_that_count(self):
        a = self.session(5, *[-5] * 4)
        self.assertIsNone(self.ask(a, self.session(6, *[-5] * 4, start=90.0)))
        self.assertIsNone(self.ask(a, self.session(6, *[-5] * 4, built=(1,))))
        self.assertEqual(self.ask(a, self.session(6, *[-5] * 4, start=90.0), self.session(7, *[-5] * 4))["nights"], 2)
        found = self.ask(a, self.session(6, *[-5] * 5, built=(1,)))
        self.assertEqual((found["sign"], found["last"].formed, found["last"].left_out), (-1, 9, {1: "a launch built the file cache"}))

    def test_sessions_of_another_way_of_measuring_are_not_added(self):
        a, b = self.session(5, *[-5] * 4), self.session(6, *[-5] * 4, way="reply 1 -ub 60")
        self.assertIsNone(self.ask(a, b))
        self.assertEqual(self.ask(self.session(4, *[5] * 4, way="reply 1 -ub 60"), a, self.session(6, *[-5] * 4))["sign"], -1)
        mixed = a[:3] + [dict(x, way="reply 1 -ub 60") for x in b[3:]]
        self.assertIsNone(self.ask(a, [dict(x, at=y["at"]) for x, y in zip(mixed, b)]))

    def test_a_call_outlives_a_new_way_of_measuring_until_a_session_shows_something_else(self):
        """The new way starts its own count of pairs. `before` says that the call is from the way before it: the page ends it with the first session that
        says another word (news._read)."""
        new = dict(way="reply 1 -ub 60")
        a, b = (self.session(day, *[-9] * 4) for day in (5, 6))
        found = self.ask(a, b, self.session(7, -9, -9, 4, **new))                      # its runs overlap: it says nothing
        self.assertEqual((found["sign"], found["shown"], found["nights"], found["before"]), (-1, 1, 2, True))
        self.assertEqual(self.ask(self.session(7, *[-9] * 4, **new), a, b)["shown"], 2)     # the place of the session shown, in the list as given
        self.assertEqual(self.ask(a, b, self.session(7, *[-30] * 4, **new))["sign"], -1)
        two = self.ask(a, b, *(self.session(day, *[9] * 4, **new) for day in (7, 8)))   # its own pairs decide as soon as they can
        self.assertEqual((two["sign"], two["shown"], two["before"]), (1, 3, False))
        self.assertIsNone(self.ask(a, self.session(7, -9, -9, 4, **new)))              # nothing was called before
        self.know(self.nights(1))                                                      # what only waited for its proof was no call either
        self.assertEqual(self.ask(a, b)["way"], -1)
        self.assertIsNone(self.ask(a, b, self.session(7, -9, -9, 4, **new)))

    def test_a_phone_has_to_show_first_that_its_launches_do_not_lean(self):
        pairs = self.session(5, *[-5] * 4), self.session(6, *[-5] * 4)
        waits = ("Not decided yet: slower in 8 of 8 pairs, by 5.0 % in the middle one. First this phone has to show that its launches do not point one way by "
                 "themselves: that takes 2 nights and 60 comparisons of launches of one version; so far ")
        called = (-1, "Slower: in 8 of 8 pairs, by 5.0 % in the middle one, in two sessions.")
        for known, want in ((self.nights(1), (0, waits + "1 and 66.")), (self.nights(1, 2, up=4, down=4), (0, waits + "2 and 56.")),
                            (self.nights(1, 2, up=6, down=3), called),                                  # 72 comparisons, 50 %
                            (self.nights(1, 2, prefill=dict(days=(1,))), (0, waits + "1 and 66.")),
                            (self.nights(1, 2, up=17, down=8), called),                                 # 54.7 %
                            (self.nights(1, 2, up=18, down=7), None), (self.nights(1, 2, prefill=dict(up=18, down=7)), None),      # 58 %
                            ({}, None)):
            self.know(known)
            self.assertEqual(self.said(*pairs), want)
        self.know(self.nights(1, 2), reply="reply 2, 120 s before it")          # another way of measuring has its own count
        self.assertIsNone(self.ask(*pairs))
        self.assertEqual(self.ask(*(self.session(day, *[-5] * 4, way="reply 2, 120 s before it -ub 60") for day in (5, 6)))["sign"], -1)
        self.know(self.nights(1))
        found = self.ask(*pairs)
        self.assertEqual((found["sign"], found["way"], found["word"]), (0, -1, -1))
        self.assertIsNone(self.ask(*pairs, self.session(7, 5, 5, -5, -5)))      # the last look found no order: there is nothing to wait for

    def test_what_is_known_after_a_call_takes_it_back_only_by_the_pairs(self):
        a, b, c = (self.session(day, *[-5] * 4) for day in (5, 6, 7))
        merge = lambda *some: {speed: sum((x[speed] for x in some), []) for speed in ("prefill", "decode")}      # noqa: E731
        lean = dict(up=60, down=0)
        self.know(merge(self.nights(1, 2), self.nights(7, 8, **lean)))
        self.assertTrue(changed.leans("phone", "reply 1")["leans"])
        self.assertEqual((self.ask(a, b)["sign"], self.ask(a, b, c)["sign"]), (-1, -1))      # called on day 6, before the launches leaned
        self.assertIsNone(self.ask(b, c))                                                    # called on day 7, when they did
        self.know(merge(self.nights(1), self.nights(6)))                                     # the night of the second session is the proof's second one
        self.assertEqual(self.ask(a, b)["sign"], -1)
        d = self.session(9, *[-5] * 3)
        self.know(merge(self.nights(1), self.nights(9)))                                     # and a later one is as good, from then on
        self.assertEqual([(found["sign"], found["way"]) for found in (self.ask(a, b), self.ask(a, b, d))], [(0, -1), (-1, 0)])
        short = self.session(9, -5, -5, 4)                                                   # too few pairs for a look of its own
        self.assertEqual([(found["sign"], found["way"], found["shown"]) for found in (self.ask(a, b), self.ask(a, b, short))], [(0, -1, 1), (-1, 0, 1)])
        self.know(merge(self.nights(1), self.nights(9, **lean)))
        self.assertEqual((self.ask(a, b)["way"], self.ask(a, b, d)), (-1, None))

    def test_how_a_night_weighs(self):
        def share(*nights_):
            self.know({speed: sum((self.nights(day, up=up, down=down)["decode"] for day, (up, down) in enumerate(nights_, 1)), []) for speed in ("prefill", "decode")})
            found = changed.leans("phone", "reply 1")
            return found["nights"], found["comparisons"], round(found["share"].get("decode", 0), 1)
        self.assertEqual(share((4, 4)), (1, 28, 42.9))
        self.assertEqual(share((4, 4), (3, 0)), (1, 28, 42.9))                               # three pairs are no night
        self.assertEqual(share((4, 4), (4, 0)), (2, 34, 60.0))                               # (7 x 12/28 + 3 x 1) / 10; by comparisons it would be 52.9
        self.assertEqual(share(*[(8, 0)] * 2, *[(4, 4)] * 14), (14, 392, 42.9))              # the newest fourteen
        self.assertEqual(share((0, 0)), (0, 0, 0))
        self.know({speed: [(at, 0) for at, _ in pairs] for speed, pairs in self.nights(1, 2).items()})       # neither faster nor slower: no pair
        self.assertEqual(changed.leans("phone", "reply 1")["nights"], 0)

    def test_a_proof_counts_from_the_next_session_on(self):
        """The phone shows two hours after the second session that its launches do not lean, and so does the check of the folders: that session's page did
        not know it, so the next session is the one that calls."""
        sessions = [self.session(day, *[-5] * 4, own=(False, True)) for day in (5, 6, 7)]
        pairs = [(changed.moment(night(day, 10)) + datetime.timedelta(minutes=i), 1 + (0.005 if i % 2 else -0.005)) for day in (1, 2) for i in range(4)]
        fine = {("phone", "CPU", "llama.cpp", "reply 1"): dict(prefill=pairs, decode=pairs)}
        late = {key: {speed: some[:7] + [(changed.moment(night(6, 22)), some[7][1])] for speed, some in by.items()} for key, by in fine.items()}
        one, two = self.nights(1), self.nights(6, hour=22)
        for known, folders in (({speed: one[speed] + two[speed] for speed in one}, fine), (self.nights(1, 2), late)):
            self.know(known, folders)
            self.assertEqual([(found["sign"], found["way"]) for found in (self.ask(*sessions[:2]), self.ask(*sessions))], [(0, -1), (-1, 0)])
        begun = {speed: [(at + datetime.timedelta(minutes=7), way) for at, way in pairs] for speed, pairs in self.nights(7, hour=20).items()}
        self.know({speed: one[speed] + begun[speed] for speed in one})      # two pairs of that night had begun when the last launch of the third session did
        sessions = [self.session(day, *[-5] * 4) for day in (5, 6, 7, 8)]
        self.assertEqual([(found["sign"], found["way"]) for found in (self.ask(*sessions[:3]), self.ask(*sessions))], [(0, -1), (-1, 0)])

    def test_unlike_options_in_one_session_say_nothing(self):
        a, b, c = (self.session(day, *[-10] * 4) for day in (5, 6, 7))
        unlike = [dict(x, way="reply 1 -t 6") if x["side"] else x for x in c]
        found = self.ask(a, b, unlike)
        self.assertEqual((found["sign"], found["shown"], found["before"]), (-1, 1, True))
        self.assertIsNone(self.ask(a, unlike))
        self.assertEqual(self.ask(a, unlike, self.session(8, *[-10] * 4))["sign"], -1)

    def test_the_ratio_is_that_of_all_pairs_only_where_a_change_is_called(self):
        for percents, sign, ratio in (((-10, -10, -30), -1, 0.9), ((-10, 4, -10), 0, 0.9), ((-10, -10, 4), 0, 1.04)):
            found = self.ask(*(self.session(day, *[percent] * 4) for day, percent in zip((5, 6, 7), percents)))
            self.assertEqual((found["sign"], round(found["last"].ratio, 3), found["shown"], round(found["signs"]["middle"], 3)), (sign, ratio, 2, 0.9))
        self.know(self.nights(1))
        self.assertIn("slower in 12 of 12 pairs, by 10.0 % in the middle one.", self.said(*(self.session(day, *[percent] * 4) for day, percent in ((5, -10), (6, -10), (7, -30))))[1])

    def test_versions_from_unlike_folders_wait_for_one_version_from_both(self):
        def pairs_of(*percents, days=(1, 2), prefill=None):
            of = lambda some: [(changed.moment(night(days[i * len(days) // len(some)])) + datetime.timedelta(minutes=i), 1 + p / 100) for i, p in enumerate(some)]    # noqa: E731
            return {("phone", "CPU", "llama.cpp", "reply 1"): dict(decode=of(percents), prefill=of(prefill or percents))}

        def said(folders, own=(False, True)):
            self.know(self.nights(1, 2), folders)
            return self.said(*(self.session(day, *[-5] * 4, own=own) for day in (5, 6)))
        called = (-1, "Slower: in 8 of 8 pairs, by 5.0 % in the middle one, in two sessions.")
        waits = lambda pairs, nights: (0, "Not decided yet: slower in 8 of 8 pairs, by 5.0 % in the middle one. The two versions start from unlike folders here, and first one "      # noqa: E731
                                          f"version has to show that this makes no difference: that takes 8 pairs from 2 nights; so far {pairs} from {nights}.")
        self.assertEqual([said({}, own) for own in ((True, True), (False, False))], [called] * 2)
        self.assertEqual([said({}, own) for own in ((False, True), (True, False), (None, None), (None, True))], [waits(0, 0)] * 4)
        fine = -2, -1.5, -1, -0.9, -0.9, 1, 2, 3
        self.assertEqual(said(pairs_of(*fine)), called)
        self.assertEqual(said(pairs_of(*fine[:7])), waits(7, 2))
        self.assertEqual(said(pairs_of(*fine, days=(1,))), waits(8, 1))
        gone = (0, "One version alone is not as fast from the folder that the newer one starts from.")
        self.assertEqual(said(pairs_of(-2, -1.5, -1.1, -1.1, -1, 1, 2, 3)), gone)            # the middle one 1.05 % off
        self.assertEqual(said(pairs_of(*fine, prefill=(2, 1.5, 1.1, 1.1, 1, -1, -2, -3))), gone)
        self.assertEqual(said(pairs_of(*[-0.5] * 8)), gone)                                  # under the line, and every pair says so
        known, later = (pairs_of(*some, days=days)["phone", "CPU", "llama.cpp", "reply 1"] for some, days in ((fine, (1, 2)), ([-5] * 16, (8, 9))))
        self.know(self.nights(1, 2), {("phone", "CPU", "llama.cpp", "reply 1"): {speed: known[speed] + later[speed] for speed in known}})
        sessions = [self.session(day, *[-5] * 4, own=(False, True)) for day in (5, 6, 9)]    # alike when it was called, and not any more on the 9th
        self.assertEqual([self.said(*sessions[:n]) for n in (2, 3)], [called, gone])
        found = self.ask(*sessions[:2], self.session(9, -5, -5, 4, own=(False, True)))       # a session too short for a look brings the word, too
        self.assertEqual([found[k] for k in ("sign", "way", "word", "said")], [0, 0, 0, changed.moment(night(9, 20)) + datetime.timedelta(minutes=2)])
        self.assertEqual(said({("phone", "CPU", "LiteRT-LM", "reply 1"): pairs_of(*fine)["phone", "CPU", "llama.cpp", "reply 1"]}), waits(0, 0))
        self.know(self.nights(1), pairs_of(*fine[:7]))                                       # both are missing: the first is named
        self.assertIn("this phone has to show", self.said(*(self.session(day, *[-5] * 4, own=(False, True)) for day in (5, 6)))[1])

    def test_what_the_directions_lack(self):
        words = lambda so_far: ("Pairs of launches decide once 8 of 8 from two sessions, or all but one of 12 from three, point one way; so far " + so_far + ".")     # noqa: E731
        lacks = lambda *sessions: changed.turns_missing(list(sessions), *self.WHERE)      # noqa: E731
        a, b = self.session(5, -5, -5, -5, 2), self.session(6, *[-5] * 4)
        self.assertEqual(lacks(a), words("3 of 4 from one session"))
        self.assertEqual(lacks(a, b), words("7 of 8 from two sessions"))
        self.assertEqual(lacks(self.session(5, *[-5] * 4, start=90.0)), words("no pair"))
        with moves():
            self.assertEqual((lacks(b, self.session(7, *[-5] * 4)), lacks(a, b, self.session(7, *[2] * 4))), ("", ""))       # they have said all
            self.know(self.nights(1, 2, up=60, down=0))
            self.assertEqual(lacks(a), "")

    def test_the_lines_of_a_sheet(self):
        self.assertEqual(changed.signs_lines(), ["phone (reply 1): yes, 45 % of the prompts, 45 % of the replies the same way in 2 nights"])
        self.know(self.nights(1))
        self.assertEqual(changed.signs_lines(), ["phone (reply 1): not yet, 1 of 2 nights and 66 of 60 comparisons"])
        self.assertEqual(changed.signs_lines(since=changed.moment(night(1, 0))), [])
        lean = {speed: x + y for (speed, x), y in zip(self.nights(1, 2).items(), self.nights(3, up=60, down=0).values())}
        self.know(lean)
        self.assertEqual(changed.signs_lines(), ["phone (reply 1): no, launches lean: 85 % of the prompts, 85 % of the replies the same way"])
        self.assertEqual(changed.signs_lines(since=changed.moment(night(3, 0))), ["phone: since the night of 01-03 launches of one version point one way together (85 % of the prompts, 85 % of the "
                         "replies the same way, the line is 56 %), so the directions of pairs decide nothing there until that passes; the limits and the whole sessions do"])
        self.assertEqual(changed.signs_lines(since=changed.moment(night(4, 0))), [])                # a day later, without a new night: it was said
        self.know({speed: pairs + self.nights(4)[speed] for speed, pairs in lean.items()})
        self.assertEqual(changed.signs_lines(since=changed.moment(night(4, 0))), [])                # and with one that changes nothing
        at = changed.moment(night(1))
        of = lambda *percents: [(at + datetime.timedelta(hours=13 * i), 1 + p / 100) for i, p in enumerate(percents)]      # noqa: E731
        for percents, word in (((-2, -1, 1, 2, -2, -1, 1, 2), "in 8 pairs, alike"), ((-2,) * 8, "-2.0 % prompt, -2.0 % reply in 8 pairs, a difference"),
                               ((-2, 2), "in 2 pairs, not enough yet")):
            self.know(self.nights(1, 2), {("phone", "CPU", "llama.cpp", "reply 1"): dict(prefill=of(*percents), decode=of(*percents))})
            line, = changed.signs_lines()
            self.assertIn("; llama.cpp from its own folder: ", line)
            self.assertTrue(line.endswith(word), line)
            said = changed.signs_lines(since=at + datetime.timedelta(hours=13 * (len(percents) - 1)))
            self.assertEqual(len(said), int(word.endswith("a difference")))    # the eighth pair makes it a difference
        self.know(self.nights(1, 2), {("phone", "CPU", "llama.cpp", "reply 1"): dict.fromkeys(("prefill", "decode"), [(at + datetime.timedelta(minutes=i), 0.98) for i in range(7)] + [(at + datetime.timedelta(days=2), 0.98)])})
        self.assertEqual(changed.signs_lines(since=at + datetime.timedelta(days=2)), ["phone: llama.cpp is not as fast from a folder of its own as from beside the tools (-2.0 % prompt, -2.0 % reply), "
                         "so the directions of pairs decide nothing there between two versions that start from unlike folders"])
        self.assertEqual(changed.signs_lines(since=at + datetime.timedelta(days=3)), [])           # a day later, without a new night
        changed.FOLDERS["phone", "CPU", "llama.cpp", "reply 1"] = {speed: pairs + [(at + datetime.timedelta(days=4), 0.98)] for speed, pairs in
                                                                   changed.FOLDERS["phone", "CPU", "llama.cpp", "reply 1"].items()}
        self.assertEqual(changed.signs_lines(since=at + datetime.timedelta(days=4)), [])           # the night before had shown it
        changed.learn({}, {("phone", "reply 1"): self.nights(1, 2), ("phone", "reply 2"): self.nights(5)})
        self.assertEqual(changed.signs_lines(), ["phone (reply 2): not yet, 1 of 2 nights and 66 of 60 comparisons"])       # the newest way of measuring


if __name__ == "__main__":
    unittest.main()
