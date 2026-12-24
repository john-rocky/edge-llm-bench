#!/usr/bin/env python3
"""Which lists of a week run with the lines of a newer release beside the pinned ones (scripts/beside_turns.py), and what the
dashboard job asks it (scripts/dashboard_job.py beside_rotation; docs/dashboard-recurring-job-v1.md §17, "Turns"). No phone.
Whole weeks of every phone, with the lines and without them: scripts/dashboard_job_selftest.py whole_weeks.

  python3 scripts/test_beside_turns.py
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts")]
import beside_guard  # noqa: E402
import beside_turns as bt  # noqa: E402

NEW, H = "v9.9.9", 3600.0


def asked(lists, tonight=5.2, night=5.2, after=1, had=None, needs=2.0, lines=1.0, usual=None, **k):
    """beside_turns.week for lists of `needs` hours that take `lines` hours more with the newer release -> (their order, {list:
    why it goes without})."""
    had, needs = had or {}, needs if isinstance(needs, dict) else dict.fromkeys(lists, needs)

    def pairs(names):
        return [(f, {NEW: had.get(f, 0)}) for f in names]
    order, out = bt.week(pairs(lists), pairs(usual or lists), lambda f, out: H * (needs[f] + (0 if NEW in out else lines)),
                         bt.Nights(H * tonight, H * night, after, **k))
    return "".join(order), {f: why[NEW] for f, why in out.items()}


class Time(unittest.TestCase):
    def test_the_evenings_reserves_and_the_nights_start_test(self):
        # The evening counts three reserves and two waits. At night only the next wait has to fit when none was spent.
        nights = bt.Nights(3900, 3900, 0, reserve=120, wait=300, apart=True)
        self.assertEqual(bt.held("abc", lambda f: 1000, nights, True), ["a", "b"])
        self.assertEqual(bt.held("abc", lambda f: 1150, nights, False), ["a", "b", "c"])
        self.assertEqual(bt.held("abc", lambda f: 1250, nights, False), ["a", "b"])

    def test_the_latest_end_keeps_only_the_lists_the_nights_need(self):
        for order, tonight, after, keep in (("a", 4500, 0, 0), ("abc", 4500, 0, 2840), ("abc", 3600, 0, 2300),
                                            ("abcd", 3600, 0, 2300), ("abc", 4500, 1, 1420), ("ab", 4500, 1, 0)):
            nights = bt.Nights(tonight, 1500, after, reserve=120, wait=300)
            self.assertEqual(bt.keep(order, lambda f: 1000, nights), keep, (order, nights))

    def test_only_the_files_here_and_the_shorter_list_that_fits(self):
        need = dict(a=100, b=500, c=60, d=90)
        nights = bt.Nights(200, 800, 1, apart=True, here=set("abd"))
        self.assertEqual(bt.keep("abcd", need.get, nights), 90)
        self.assertEqual(bt.keep("abcd", need.get, nights._replace(apart=False)), 0)
        self.assertEqual(bt.keep("abcd", need.get, nights._replace(here=None)), 60)

    def test_a_short_list_can_use_the_time_behind_one_that_cannot_fit(self):
        """Today's first run leaves time for the shorter list behind the one that has to wait."""
        nights = bt.Nights(3, 5, 0)
        self.assertEqual(bt.keep("abc", dict(a=2, b=4, c=1).get, nights), 1)

    def test_a_turn_cannot_trade_one_pinned_list_for_another(self):
        """Bringing a release's list forward preserves every list that would fit in the usual order."""
        needs = dict(a=2, b=2, c=1)
        first = [(f, {"v9.1.0": 0}) for f in "cab"]
        nights = bt.Nights(4, 4, 0)
        order, _ = bt.week(first, sorted(first), lambda f, out: needs[f], nights)
        self.assertEqual(bt.held(order, needs.get, nights, False), ["a", "b"])

    def test_a_wait_before_this_run_and_the_wait_after_it(self):
        nights = bt.Nights(2650, 3000, 0, reserve=100, wait=300)
        self.assertEqual(bt.keep("ab", lambda f: 1000, nights), 1400)
        self.assertEqual(bt.keep("ab", lambda f: 1000, nights._replace(ran=True)), 1300)

    def test_extra_time_for_a_slow_list_cannot_cost_it_its_place(self):
        # The next list fits in 1,200 seconds. Allowing 1,500 for it must keep the newer rows out.
        night = bt.Nights(2200, 2200, 0)
        self.assertEqual(bt.keep("ab", lambda f: 1000, night, lambda f: 1500), 1500)

    def test_two_builds_of_one_release_share_a_turn(self):
        lists = [("a", {"cpu": 0}), ("b", {"gpu": 1})]
        nights = bt.Nights(5 * H, 5 * H, 0, releases={"cpu": NEW, "gpu": NEW})
        self.assertEqual(bt.week(lists, lists, lambda f, out: H, nights)[1], {"b": {"gpu": bt.TURN}})

    def test_a_list_with_room_has_its_lines(self):
        self.assertEqual(asked("ab", after=1), ("ab", {}))

    def test_the_lines_give_way_never_a_list(self):
        # two lists of two hours fill a night of 5.2 h: one of them has an hour to spare for its lines, both have not
        self.assertEqual(asked("abcd")[1], {"b": bt.TIME, "d": bt.TIME})

    def test_a_spare_night_goes_to_lines_that_never_ran_not_to_a_second_time(self):
        self.assertEqual(asked("abcd", after=3)[1], {})
        self.assertEqual(asked("abcd", after=2, had=dict.fromkeys("abcd", 0))[1], {"d": bt.TIME})
        # with one of the three nights lost the four lists need both others: no line that ran before may take that room
        self.assertEqual(asked("abcd", after=2, had=dict.fromkeys("abcd", 1))[1], {"b": bt.TIME, "d": bt.TIME})

    def test_a_late_night_runs_the_pinned_rows_alone(self):
        self.assertEqual(asked("ab", tonight=2.5, after=6)[1], {"a": bt.TIME})
        # too late for the list itself: it comes on another night, with its lines
        self.assertEqual(asked("ab", tonight=1.5, after=6)[1], {})

    def test_the_wait_for_a_cool_phone_counts(self):
        self.assertEqual(asked("ab", tonight=5.05, after=0)[1], {"b": bt.TIME})
        self.assertEqual(asked("ab", tonight=5.05, after=0, wait=300.0)[1], {"a": bt.TIME, "b": bt.TIME})

    def test_a_list_that_cannot_come_tonight_takes_none_of_the_night(self):
        self.assertEqual(asked("abc", tonight=4.0, after=0)[1], {"a": bt.TIME, "b": bt.TIME})
        self.assertEqual(asked("abc", tonight=4.0, after=0, here={"a"})[1], {})
        self.assertEqual(asked("abc", tonight=4.0, after=0, here={"a", "c"})[1], {"a": bt.TIME, "c": bt.TIME})

    def test_a_phone_without_room_for_the_whole_week_counts_each_night_by_itself(self):
        # nobody can tell which lists a later night has the files of: the two of tonight must fit tonight
        self.assertEqual(asked("abcd", after=3, apart=True)[1], {"b": bt.TIME})
        # and nothing goes before the week's usual order for them
        self.assertEqual(asked("cab", after=3, usual="abc", needs={"a": 2.0, "b": 2.0, "c": 2.0}, lines=0.0, apart=True)[0], "abc")
        self.assertEqual(asked("cab", after=3, usual="abc", needs={"a": 2.0, "b": 2.0, "c": 2.0}, lines=0.0)[0], "cab")

    def test_there_a_night_holds_the_very_lists_it_holds_without_lines(self):
        # b does not fit tonight, so c takes the time behind a: the lines of a would send it away
        self.assertEqual(asked("abc", tonight=3.2, after=3, needs={"a": 2.0, "b": 4.0, "c": 1.0}, apart=True)[1], {"a": bt.TIME, "c": bt.TIME})
        # as many lists are not enough: with the lines of a, c would run in the place of b
        self.assertEqual(asked("abc", tonight=3.2, after=3, needs={"a": 1.2, "b": 2.0, "c": 1.0}, apart=True)[1], {"a": bt.TIME, "b": bt.TIME})

    def test_a_run_of_the_night_is_over(self):
        self.assertEqual(asked("a", tonight=3.05, after=0)[1], {})
        self.assertEqual(asked("a", tonight=3.05, after=0, wait=300.0, ran=True)[1], {"a": bt.TIME})

    def test_the_lists_that_owe_a_release_go_first_only_when_no_list_is_lost(self):
        needs = {"a": 3.0, "b": 2.0, "c": 2.0, "d": 3.0}
        self.assertEqual(asked("bdca", usual="abcd", needs=needs, lines=0.0)[0], "bdca")
        self.assertEqual(asked("bcad", usual="abcd", needs=needs, lines=0.0)[0], "abcd")


class Turns(unittest.TestCase):
    def test_no_second_turn_while_a_list_waits_for_its_first(self):
        self.assertEqual(asked("abc", after=6, had={"a": 1})[1], {"a": bt.TURN})
        self.assertEqual(asked("abc", after=6, had={"a": 2, "b": 1, "c": 1})[1], {"a": bt.TURN})
        self.assertEqual(asked("abc", after=6, had=dict.fromkeys("abc", 1))[1], {})

    def test_the_fewest_turns_have_the_time_first(self):
        self.assertEqual(asked("ab", after=0, had={"a": 1})[1], {"a": bt.TURN})
        self.assertEqual(asked("ab", after=0)[1], {"b": bt.TIME})

    def test_a_list_whose_lines_no_night_holds_keeps_nobody_waiting(self):
        self.assertEqual(asked("ab", had={"b": 1}, needs={"a": 4.5, "b": 1.0})[1], {"a": bt.TIME})

    def test_the_waiting_build_gets_its_turn_and_every_list_runs_each_week(self):
        """A build that waited goes first and the same weekly lists run with tight or ample time."""
        release, cpu, gpu = "v9.1.0", "v9.1.0-cpu", "v9.1.0-pregpu"
        counts = [("a", {cpu: 1, gpu: 0}), ("b", {})]
        nights = bt.Nights(5, 5, 0, releases={cpu: release, gpu: release})
        _, out = bt.week(counts, counts, lambda f, off: 2 + (2 - len(off) if f == "a" else 0), nights)
        self.assertEqual(out, {"a": {cpu: bt.TURN}})

        pinned = dict(a=2, b=2, c=1)
        for room, expected in ((6, dict(a=4, b=3, c=3)), (8, dict(a=10, b=10, c=10))):
            with self.subTest(room=room):
                nights = bt.Nights(room, room, 0)
                ran_beside = dict.fromkeys(pinned, 0)
                for _ in range(10):
                    usual = [(f, {release: n}) for f, n in ran_beside.items()]
                    first = sorted(usual, key=lambda pair: pair[1][release])
                    lengths = lambda f, off: pinned[f] + (release not in off)  # noqa: E731
                    order, out = bt.week(first, usual, lengths, nights)
                    ran = bt.held(order, lambda f: lengths(f, out.get(f, {})), nights, False)
                    self.assertCountEqual(ran, pinned.keys())
                    for f in ran:
                        if f not in out:
                            ran_beside[f] += 1
                self.assertEqual(ran_beside, expected)

    def test_the_newer_of_two_releases_has_the_time_first(self):
        for older, newer in (("b99990", "b99999"), ("b9999", "b99990"), ("v9.9.0", "v9.10.0")):
            builds = {f"some-runtime/{tag}-cpu": tag for tag in (older, newer)}
            for had, waits in (((0, 0), older), ((0, 1), newer), ((1, 0), older)):
                with self.subTest(older=older, newer=newer, had=had):
                    lists = [("a", dict(zip(builds, had)))]
                    _, out = bt.week(lists, lists, lambda f, off: H * (3 - len(off)), bt.Nights(2 * H, 2 * H, 0, releases=builds))
                    self.assertEqual(out, {"a": {f"some-runtime/{waits}-cpu": bt.TIME}})

    def test_each_release_has_its_own_turns(self):
        lists = [("a", {"v1": 1, "b2": 0}), ("b", {"v1": 0, "b2": 1})]
        _, out = bt.week(lists, lists, lambda f, out: H * (1 + 0.5 * (2 - len(out))), bt.Nights(9 * H, 9 * H, 0))
        self.assertEqual(out, {"a": {"v1": bt.TURN}, "b": {"b2": bt.TURN}})


class Causes(unittest.TestCase):
    def test_a_list_that_waited_still_owes_the_release_its_numbers(self):
        for cause in (beside_guard.NO_TURN, beside_guard.NO_WEEK):
            line = beside_guard.line_of("litert-lm-cpu", {"runtime": "litert-lm", "model_id": "o/m", "task": "short-chat", "opts": {
                "engine-build": NEW, "beside": NEW}}, cause, launches=0)
            said = beside_guard.read_line(line)
            self.assertEqual((said["cause"], said["beside"]), (cause, NEW))
            self.assertIn(cause, beside_guard.NO_TRY)
            self.assertNotIn(cause, beside_guard.LASTING)
            self.assertIn("left out of this run", beside_guard.said_of([NEW], [line], []))


if __name__ == "__main__":
    unittest.main()
