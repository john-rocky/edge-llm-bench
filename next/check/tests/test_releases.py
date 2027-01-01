"""Small public tables, including numbers that no view picks as newest."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

PLACE = dict(machine="desk", processor="gpu", runtime="engine")
OLD, NEW = "2026-12-01", "2026-12-27"
ENTRY = dict(PLACE, release="r2", since=NEW)


class Lists(dict):
    pass


class Releases(unittest.TestCase):
    def setUp(self):
        self.view = dict(made=dict(at="2027-01-02T00:01:00+09:00"), rows=[], numbers={},
                         machines=[dict(id=m, kind="Mac") for m in ("desk", "other")])
        self.lists = Lists(runtimes={"mlx": dict(counted_apart=["mlx-swift", "mlx-lm"])})

    def add(self, release, day, order, mode="newest", **where):
        at = dict(PLACE, **where)
        i = len(self.view["numbers"]) + 1
        number = dict(runtime=at["runtime"], release=release, day=day, order=order)
        if "program" in at:
            number["program"] = at["program"]
        self.view["numbers"][str(i)] = number
        cell = dict(all=[i], show={mode: {"decode_tps": i}} if mode else {})
        self.view["rows"].append(dict(id=str(i), machine=at["machine"], processor=at["processor"],
                                     cells={at["runtime"]: cell}))

    def check(self, *entries):
        from next.check import releases
        self.assertCountEqual(releases.expected(self.view, self.lists).values(), entries)
        log = []
        found = releases.faults(dict(self.view, new_releases=list(entries)), self.lists, log.append)
        self.assertEqual(list(found), [])
        self.assertEqual(log, [])

    def test_six_days_including_december_on_january_second(self):
        self.add("r1", OLD, [1], None)
        self.add("r2", NEW, [2])
        self.check(ENTRY)

    def test_seven_days_and_later_repeat(self):
        self.add("r1", OLD, [1])
        self.add("r2", "2027-01-01", [2])
        self.add("r2", "2026-12-26", [2], None)
        self.check()

    def test_two_names_of_one_release(self):
        self.add("r1", OLD, [1])
        self.add("v2", "2026-12-10", [2])
        self.add("2", NEW, [2])
        self.check()
        self.view["numbers"]["2"]["day"] = "2026-12-28"
        self.check(dict(ENTRY, release="v2"))

    def test_day_on_which_the_first_launch_began(self):
        self.add("r1", OLD, [1], None)
        self.add("r2", NEW, [2])
        self.view["numbers"]["2"]["began"] = "2026-12-28"
        self.check(dict(ENTRY, since="2026-12-28"))
        self.view["numbers"]["2"]["began"] = "2027-01-03"
        self.check()
        self.view["numbers"]["2"]["began"] = None
        self.check(ENTRY)

    def test_future_day(self):
        self.add("r1", OLD, [1])
        self.add("r3", "2027-01-03", [3])
        self.check()
        self.add("r2", NEW, [2])
        self.check(ENTRY)

    def test_apart_before_and_after_display(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        self.add("r2", OLD, [2], None)
        n = self.view["numbers"]["3"]
        n["apart"] = "kept beside its set"
        self.check(ENTRY)
        self.view["kept_beside"] = [dict(why=n["apart"])]
        n["words"] = [n.pop("apart"), "answers not checked"]
        self.check(ENTRY)
        n["apart"] = None
        self.check()

    def test_withheld_in_every_view(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        self.view.update(views=[dict(id="newest")], withheld=[dict(row="1", view="newest")])
        self.check()

    def test_one_release_on_a_new_machine(self):
        self.add("r1", OLD, [1], machine="other")
        self.add("r2", NEW, [2])
        self.check()

    def test_another_release_must_be_earlier(self):
        self.add("r1", NEW, [1])
        self.add("r2", NEW, [2])
        self.check()

    def test_build_without_order(self):
        self.add("build", OLD, None)
        self.add("r2", NEW, [2])
        self.add("latest build", "2027-01-01", None)
        self.check(ENTRY)

    def test_two_programs(self):
        for program, order in (("mlx-swift", 10), ("mlx-lm", 2)):
            self.add("r1", OLD, [1], runtime="mlx", program=program)
            self.add("r2", NEW, [order], runtime="mlx", program=program)
        self.check(*(dict(ENTRY, runtime="mlx", program=p) for p in ("mlx-swift", "mlx-lm")))

    def test_only_fastest_decode_shows_it(self):
        self.add("r9", OLD, [9])
        self.add("r2", NEW, [10], "fastest")
        self.check(ENTRY)

    def test_highest_order_among_all_numbers(self):
        self.add("r9", OLD, [9], None)
        self.add("r2", NEW, [2])
        self.check()

    def test_move_after_weeks(self):
        self.add("r2", OLD, [2])
        self.lists["standards"] = [dict(PLACE, release="r1"), dict(ENTRY, since="2026-12-31")]
        self.check(dict(ENTRY, since=OLD, regular_since="2026-12-31"))

    def test_step_back_and_future_move(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        self.lists["standards"] = [dict(PLACE, release="r2"),
                                  dict(PLACE, release="r1", since="2027-01-02"),
                                  dict(ENTRY, since="2027-01-03")]
        self.check(dict(PLACE, release="r1", since=OLD, regular_since="2027-01-02", before="r2"))

    def test_before_needs_a_number_of_this_runtime(self):
        self.add("r2", NEW, [2])
        self.add("r1", OLD, [1], runtime="another")
        self.lists["standards"] = [dict(PLACE, release="r1"), ENTRY]
        moved = dict(ENTRY, regular_since=NEW)
        self.check(moved)
        self.add("r1", OLD, [1], machine="other", mode=None)
        self.check(dict(moved, before="r1"))

    def test_program_as_runtime(self):
        for program in ("mlx-swift", "mlx-lm"):
            for processor in ("gpu", "cpu"):
                self.add("r2", OLD, [2], runtime="mlx", program=program, processor=processor)
        self.lists["standards"] = [dict(PLACE, machine="kind:Mac", runtime="mlx-swift", release="r1"),
                                  dict(ENTRY, machine="kind:Mac", runtime="mlx-swift")]
        self.check(dict(ENTRY, runtime="mlx", program="mlx-swift", since=OLD, regular_since=NEW))

    def test_line_without_a_program_is_not_for_an_optional_one(self):
        self.lists["runtimes"] = {"engine": dict(counted_apart=["engine-gpu"]), "engine-gpu": dict(runtime="engine", optional=True)}
        for processor, program in (("cpu", "engine-cli"), ("gpu", "engine-gpu"), ("gpu", None)):
            at = dict(processor=processor, **(dict(program=program) if program else {}))
            self.add("r1", OLD, [1], **at)
            self.add("r2", NEW, [2], **at)
        line = dict(runtime="engine", machine="kind:Mac")
        self.lists["standards"] = [dict(line, release="r1"), dict(line, release="r2", since=NEW)]
        shared = dict(ENTRY, regular_since=NEW, before="r1")
        self.check(dict(shared, processor="cpu"), shared, dict(ENTRY, program="engine-gpu"))

    def test_before_measured_by_another_program(self):
        self.add("r1", OLD, [1], runtime="mlx", program="mlx-swift")
        self.add("r2", NEW, [2], runtime="mlx", program="other")
        self.lists["standards"] = [dict(PLACE, runtime="mlx", release="r1"), dict(ENTRY, runtime="mlx")]
        self.check(dict(ENTRY, runtime="mlx", regular_since=NEW))

    def test_programs_not_counted_apart_share_one_release(self):
        self.add("r1", OLD, [1], runtime="mlx", program="a")
        self.add("r2", NEW, [2], runtime="mlx", program="b")
        self.check(dict(ENTRY, runtime="mlx"))

    def test_later_move_for_a_kind(self):
        for m in ("desk", "other"):
            self.add("r2", OLD, [2], machine=m)
        self.add("r1", OLD, [1])
        self.add("r0", OLD, [0], machine="other")
        wide = dict(machine="kind:Mac", runtime="engine")
        self.lists["standards"] = [dict(wide, release="r0"), dict(PLACE, release="r1"),
                                  dict(wide, release="r2", since=NEW)]
        moved = dict(ENTRY, since=OLD, regular_since=NEW)
        self.check(dict(moved, machine="other", before="r0"))

    def test_same_day_machine_move_wins(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        self.lists["standards"] = [dict(PLACE, machine="kind:Mac", release="r0"), dict(PLACE, release="r0"),
                                  dict(ENTRY, machine="kind:Mac"), dict(ENTRY, release="r1")]
        self.check(dict(PLACE, release="r1", since=OLD, regular_since=NEW))

    def test_same_day_clash_only_affects_the_matching_place(self):
        for m in ("desk", "other"):
            self.add("r1", OLD, [1], machine=m)
            self.add("r2", NEW, [2], machine=m)
        self.lists["standards"] = [dict(PLACE, machine="kind:Mac", release="r0"), dict(PLACE, release="r0"),
                                  dict(ENTRY, machine="kind:Mac"), ENTRY, dict(ENTRY, release="r1")]
        self.check(ENTRY, dict(ENTRY, machine="other", regular_since=NEW))

    def test_equal_claims_by_processor_and_program(self):
        self.add("r1", OLD, [1], runtime="mlx", program="mlx-swift")
        self.add("r2", NEW, [2], runtime="mlx", program="mlx-swift")
        gpu = dict(ENTRY, runtime="mlx")
        swift = dict(machine="desk", runtime="mlx-swift", release="r1", since=NEW)
        first = [dict(PLACE, runtime="mlx", release="r0"), dict(machine="desk", runtime="mlx-swift", release="r0")]
        for lines in ((gpu, swift), (swift, gpu)):
            self.lists["standards"] = [*first, *lines]
            self.check(dict(ENTRY, runtime="mlx", program="mlx-swift"))

    def test_bad_history_hides_a_wider_move(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        self.lists["standards"] = {0: dict(PLACE, machine="kind:Mac", release="r0"),
                                  1: dict(ENTRY, machine="kind:Mac", since="2026-12-28")}
        self.lists.bad_standards = [(0, PLACE, "missing release")]
        with self.subTest(broken=True):
            self.check(ENTRY)
        self.lists.bad_standards = []
        self.lists["standards"].update({2: dict(PLACE, release="r0"), 3: ENTRY})
        for day, release in ((NEW, "r1"), ("2026-12-32", "r1"), ("2027-01-01", "r2")):
            with self.subTest(day=day):
                self.lists["standards"][4] = dict(ENTRY, release=release, since=day)
                self.check(ENTRY)

    def test_good_machine_move_over_a_broken_kind(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        self.lists["standards"] = [dict(PLACE, machine="*", release="r1"), dict(PLACE, release="r0"), ENTRY]
        self.lists.bad_standards = [(0, dict(PLACE, machine="kind:Mac"), "missing release")]
        self.check(dict(ENTRY, regular_since=NEW))

    def test_a_place_with_a_line_of_its_own_ignores_wider_moves(self):
        for i in (1, 2, 3):
            self.add(f"r{i}", OLD, [i])
        wide = dict(runtime="engine", machine="*")
        self.lists["standards"] = {
            1: dict(wide, release="r1"), 2: dict(wide, release="r3", since="2027-01-01"), 3: dict(PLACE, release="r2")}
        self.check()
        del self.lists["standards"][3]
        self.check(dict(PLACE, release="r3", since=OLD, regular_since="2027-01-01", before="r1"))

    def test_first_line_with_a_date_is_in_doubt(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        self.lists["standards"] = [ENTRY]
        self.check(ENTRY)

    def test_own_folder_goes_before_the_shared_one(self):
        self.add("r1", OLD, [1])
        self.add("r2", OLD, [2])
        kind = dict(runtime="engine", machine="kind:Mac")
        self.lists["standards"] = {"a": dict(kind, release="r1"), "b": dict(kind, release="r2", since=NEW),
                                  "c": dict(PLACE, release="r1"), "d": dict(ENTRY)}
        self.lists._folders = Path("shared"), Path("mine")
        self.lists.where = lambda name, key: "shared/standards.jsonl:1"
        self.check(dict(ENTRY, since=OLD, regular_since=NEW, before="r1"))
        self.lists["standards"]["e"] = dict(kind, release="r1")
        self.lists.where = lambda name, key: ("mine" if key == "e" else "shared") + "/standards.jsonl:1"
        self.check()

    def test_same_release_twice(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        again = dict(ENTRY, machine="kind:Mac", since="2027-01-02")
        self.lists["standards"] = [again, dict(PLACE, release="r1"), ENTRY]
        self.check(dict(ENTRY, regular_since=NEW, before="r1"))
        self.lists["standards"] = [dict(PLACE, release="r2"), again]
        self.check(ENTRY)

    def test_only_the_named_processor_and_program(self):
        for program in ("mlx-swift", "mlx-lm"):
            for processor in ("cpu", "gpu"):
                self.add("r2", OLD, [2], runtime="mlx", program=program, processor=processor)
        narrow = dict(ENTRY, runtime="mlx", program="mlx-lm")
        self.lists["standards"] = [dict(PLACE, runtime="mlx", program="mlx-lm", release="r1"), narrow]
        self.check(dict(narrow, since=OLD, regular_since=NEW))

    def test_no_date_for_the_first_standard(self):
        self.add("r2", OLD, [2])
        self.lists["standards"] = [dict(PLACE, release="r2")]
        self.check()

    def test_missing_and_empty_list(self):
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        self.check(ENTRY)
        self.lists["standards"] = []
        self.check(ENTRY)

    def test_missing_entry_is_only_logged(self):
        from next.check import releases
        self.add("r1", OLD, [1])
        self.add("r2", NEW, [2])
        log = []
        self.assertEqual(list(releases.faults(self.view, self.lists, log.append)), [])
        self.assertEqual(len(log), 1)
        for word in ("desk", "gpu", "engine", "r2", NEW):
            self.assertIn(word, log[0])


if __name__ == "__main__":
    unittest.main()
