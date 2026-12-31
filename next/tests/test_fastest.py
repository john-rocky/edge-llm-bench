"""Check that the chooser and the independent checker select the expected fastest result from the same launches."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.check.evidence import Evidence
from next.check.rank import Pool
from next.tests.test_choose import LISTS, REPLY, TOTAL, choose, read_lists, run, sample


class Fastest(unittest.TestCase):
    def setUp(self):
        self.lists = read_lists.read(LISTS)
        # Match the public table's fallback order (reply before prompt).
        measures = self.lists["measures"]
        self.lists["measures"] = {REPLY: measures[REPLY], **measures}
        self.task = self.lists["tasks"]["verse"]
        self.task.update(tokens=128, prompt_tokens=20)

    def expect(self, wanted, *launches, mode="fastest", measure=REPLY, **options):
        runtime = launches[0]["runtime"]
        with self.subTest(program="choice", runtime=runtime, view=mode, measure=measure):
            view, _, where = choose(launches, self.lists, options)
            cell = view["rows"][0]["cells"][runtime]
            self.assertEqual(cell["show"][mode][measure], where[wanted][0])
        with self.subTest(program="check", runtime=runtime, view=mode, measure=measure):
            book = Evidence(launches, self.lists, options)
            pool = Pool(book, book.numbers, mode)
            self.assertIs(pool.choose(book.views[mode])[measure], book.support[wanted])

    def long_reply(self, runtime="reed", mark="leaf"):
        # 12,650 ms brought to 128 tokens is about 2,930 ms.
        return (run("long", runtime, release=2, passes=[sample(46.5, 12650, 580)]),
                run("short", runtime, release=3, passes=[sample(44, 3016, 128)], mark=mark))

    def test_printed_total(self):
        for runtime in ("reed", "ash", "birch"):
            self.expect("short", *self.long_reply(runtime), measure=TOTAL)

    def test_failed_file(self):
        self.expect("long", *self.long_reply(mark="bark"))

    def test_remove_before_ranking(self):
        oldest = run("oldest", release=1, passes=[sample(45, 2960, 128)])
        self.expect("oldest", oldest, *self.long_reply())

    def test_equal_printed_totals(self):
        a = run("a", passes=[sample(50, 3016.0001, 140)])
        b = run("b", release=2, passes=[sample(44, 3016, 128)])
        self.expect("a", a, b)

    def speeds(self, runtime="reed"):
        return (run("reader", runtime, passes=[sample(62.3, tokens=256, prefill_tps=608)]),
                run("writer", runtime, release=2, passes=[sample(72.6, tokens=256, prefill_tps=251)]))

    def test_both_speeds(self):
        self.task.update(prompt_tokens=1024, tokens=256)
        for runtime in ("reed", "ash", "birch"):
            self.expect("reader", *self.speeds(runtime))
        self.expect("writer", *self.speeds(), mode="newest")
        self.task["prompt_tokens"] = 20
        self.expect("writer", *self.speeds())

    def test_no_fixed_lengths(self):
        for lengths in ({}, dict(tokens=256), dict(prompt_tokens=1024)):
            with self.subTest(lengths=lengths):
                self.task.pop("tokens", None)
                self.task.pop("prompt_tokens", None)
                self.task.update(lengths)
                self.expect("writer", *self.speeds())

    def test_timed_first(self):
        self.task.update(prompt_tokens=1024, tokens=256)
        reader, writer = self.speeds()
        timed = run("timed", passes=[sample(10, 30000, 256)])
        self.expect("timed", timed, writer)
        self.expect("timed", reader, run("timed", release=3, passes=[sample(10, 30000, 256)]))

    def test_only_first_token(self):
        # No observed reply length with which to make a printed total.
        first = sample(100, tokens=None, ttft_ms=10)
        newer = run("newer", release=2, passes=[sample(44, 3016, 128)])
        self.expect("first", run("first", passes=[first]), newer)
        self.task.update(prompt_tokens=1024, tokens=256)
        self.expect("first", run("first", passes=[sample(5, tokens=None, ttft_ms=500)]),
                    self.speeds()[1])

    def test_same_release_uses_old_fallback_in_newest(self):
        self.task.update(prompt_tokens=1024, tokens=256)
        reader, writer = self.speeds()
        reader["file"]["mark"] = "stem"
        writer.update(release="r1", order=[1])
        self.expect("writer", reader, writer, mode="newest")
        self.expect("reader", reader, writer)

    def test_missing_speed_last(self):
        self.task.update(prompt_tokens=1024, tokens=256)
        self.expect("reader", self.speeds()[0], run("partial", release=2, speed=200, total=None))

    def test_by_measure(self):
        self.expect("long", *self.long_reply(), fastest_by="measure")
        self.task.update(prompt_tokens=1024, tokens=256)
        self.expect("writer", *self.speeds(), fastest_by="measure")

    def test_program_speed_does_not_supply_the_total(self):
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        other = run("other", program="other", passes=[sample(100, 4000, 128)])
        self.expect("short", *self.long_reply(), other, measure=TOTAL)
        self.expect("other", *self.long_reply(), other)

    def test_two_programs_as_fast_as_each_other(self):
        """The newer one stands, whatever their names are."""
        self.lists["runtimes"]["reed"]["counted_apart"] = ["read", "other"]
        for days in ((1, 2), (2, 1)):
            old, new = (run(name, program=program, day=f"2026-03-0{d}", start=f"2026-03-0{d}T10:00:00Z", passes=[sample(100, 4000, 128)]) for name, program, d in (("read", "read", days[0]), ("other", "other", days[1])))
            for mode in ("newest", "fastest"):
                self.expect("other" if days[1] > days[0] else "read", old, new, mode=mode)


if __name__ == "__main__":
    unittest.main()
