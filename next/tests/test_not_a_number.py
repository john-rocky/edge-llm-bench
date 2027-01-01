"""Check that an invalid field produces one diagnostic while the reader retains the rest of the record."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import make, read_lists
from next.check import table
from next.choose import choose
from next.read import read, went
from next.tests.test_read import OUT, modern, record

LATER = dict(role="later", counts=True, prompt_tokens=19, reply_tokens=30)


def read_records(*records, made_at=None, lists=None, folder="example"):
    with tempfile.TemporaryDirectory(dir=OUT.parent) as tmp:
        folder = Path(tmp, "results/raw", folder)
        folder.mkdir(parents=True)
        for i, d in enumerate(records):
            at = folder / ("." if "passes" in d else "app-path-new") / f"{i}.json"      # where the older tools write
            at.parent.mkdir(exist_ok=True)
            at.write_text(json.dumps(d), encoding="utf-8")
        return read(Path(tmp), lists if lists is not None else {}, made_at=made_at)


def launches(*records, made_at=None):
    return read_records(*records, made_at=made_at)[0]


def told(x):
    return [n for n in x["notes"] if n.startswith("The record's ")]


class Impossible(unittest.TestCase):
    at = "2026-03-03T00:00:00Z"

    def test_start(self):
        for start, why in (("2031-01-01T10:00:00Z", "more than a day"),
                           ("1970-01-01T10:00:00Z", "before 2020")):
            for d in (record(timestamp=start), modern(start=start)):
                with self.subTest(start=start, form=d.get("form")):
                    self.assertIn(why, launches(d, made_at=self.at)[0]["broken"] or "")

    def test_the_limit_compares_instants_and_includes_exactly_one_day(self):
        for make, field in ((record, "timestamp"), (modern, "start")):
            with self.subTest(field):
                x = make(**{field: "2026-03-04T09:00:00+09:00"})
                self.assertIsNone(launches(x, made_at=self.at)[0]["broken"])
                self.assertIn("more than a day", launches(x, made_at="2026-03-02T23:59:59Z")[0]["broken"])

    def test_speed(self):
        for old, new, value, why in (
                ("decodeTokensPerSecond", "decode_tps", 1e308, "reply speed"),
                ("promptTokensPerSecond", "prefill_tps", 1e308, "prompt speed"),
                ("firstTokenLatencyMS", "ttft_ms", 1e-300, "first token")):
            a, b = record(), modern()
            a["metrics"][old] = value
            b["passes"][0]["values"][new] = dict(v=value, how="timed")
            for d in (a, b):
                with self.subTest(measure=new, form=d.get("form")):
                    self.assertIn(why, launches(d, made_at=self.at)[0]["broken"] or "")

    def test_short_reply_speed_is_checked_before_it_is_hidden(self):
        a, b = record(), modern()
        a["metrics"].update(generatedTokenCount=3, decodeTokensPerSecond=1e308)
        b["passes"][0]["values"].update(ttft_ms=dict(v=100, how="timed"), decode_tps=dict(v=1e308, how="timed"))
        for d in (a, b):
            with self.subTest(form=d.get("form")):
                self.assertIn("reply speed", launches(d)[0]["broken"] or "")

    def test_an_impossible_start_does_not_date_the_set(self):
        for make, field in ((record, "timestamp"), (modern, "start")):
            with self.subTest(field):
                starts = ["1970-01-01T10:00:00Z"] + [f"2026-03-03T1{i}:00:00Z" for i in range(3, 6)]
                bad, *good = launches(*(make(id=str(i), **{field: t}) for i, t in enumerate(starts)))
                self.assertIn("before 2020", bad["broken"] or "")
                self.assertEqual([(x["broken"], x["day"], x["began"]) for x in good],
                                 [(None, "2026-03-03", "2026-03-03")] * 3)

    def test_missing_start_and_another_time_zone(self):
        for make, field in ((record, "timestamp"), (modern, "start")):
            with self.subTest(field):
                missing = make(id="b")
                del missing[field]
                missing.pop("day", None)
                xs = launches(make(id="a", **{field: "2026-03-03T20:00:00Z"}), missing, made_at=self.at)
                self.assertEqual([x["broken"] for x in xs], [None, None])


class Limits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lists = read_lists.read()

    def checked(self, form, *starts, at="2027-01-01T00:00:00Z", folder="example", edit=None):
        records = []
        for i, t in enumerate(starts):
            d = record(timestamp=t) if form is record else modern(start=t, set=folder)
            d["id"] = str(i)
            if edit:
                edit(i, d)
            records.append(d)
        xs, ledger = read_records(*records, lists=self.lists, made_at=at, folder=folder)
        view, pairs, where = choose(xs, self.lists, made=dict(at=at, source="records"))
        inputs = went(ledger, where)
        self.assertEqual(table.faults(xs, self.lists, view, pairs, inputs, where=where, records=ledger), [])
        return xs

    def test_an_impossible_start_shares_neither_date_nor_offset(self):
        day = ("2026-12-30", "2026-12-30")
        for form in (record, modern):
            for odd in ("1970-01-01T09:00:00+09:00", "2027-01-15T18:00:00+09:00"):
                with self.subTest(form=form, odd=odd):
                    bad, good = self.checked(form, odd, "2026-12-30T18:00:00Z")
                    self.assertTrue(bad["broken"])
                    self.assertEqual((good["day"], good["began"], good["broken"]), (*day, None))
                    # Alone with a record of no time, it dates nothing. The name of the set can.
                    for folder, want in (("example", None), ("2026-12-28-example", "2026-12-28")):
                        bad, good = self.checked(form, odd, "", folder=folder)
                        self.assertEqual((good["day"], good.get("began")), (want, None))
                        self.assertEqual(bool(good["broken"]), want is None)
                    if form is record:
                        bad, good = self.checked(form, odd, "2026-12-30T18:00:00")
                        self.assertEqual((good["start"], good["day"]), ("2026-12-30T18:00:00+00:00", day[0]))

    def test_an_impossible_start_in_the_other_form(self):
        for bad, good in ((record, modern), (modern, record)):
            with self.subTest(bad=bad):
                a = bad(id="a", **{"timestamp" if bad is record else "start": "1970-01-01T10:00:00Z"})
                b = good(id="b", **{"timestamp" if good is record else "start": "2026-12-30T18:00:00Z"})
                name = a["device"]["modelIdentifier"] if bad is record else b["device"]["modelIdentifier"]
                (a if bad is modern else b).update(machine=name, set="example")
                xs = launches(a, b, made_at="2027-01-01T00:00:00Z")
                self.assertEqual({(x["day"], x["began"]) for x in xs}, {("2026-12-30", "2026-12-30")})

    def test_a_launch_of_two_records_takes_its_first_start(self):
        # Two replies of one launch. The clock was set between them, and another launch follows.
        def edit(i, d):
            if i < 2:
                d["conditions"].update(launchID="one", countedPass=i + 1)
        xs = self.checked(record, "1970-01-01T10:00:00Z", "2026-12-30T11:00:00Z", "2026-12-30T18:00:00Z", edit=edit)
        self.assertEqual(xs[-1]["began"], "2026-12-30")
        self.assertEqual(xs[-1]["day"], "2026-12-30")
        self.assertEqual(sum(x["broken"] is None for x in xs), 1)

    def test_the_kind_comes_from_a_possible_start(self):
        xs = launches(modern(id="a", start="2026-12-30T18:00:00Z", kind="Linux", system=None),
                      modern(id="b", start="2031-12-30T18:00:00Z", kind="Windows", system=None), made_at="2027-01-01T00:00:00Z")
        self.assertEqual([x["kind"] for x in xs], ["Linux", "Linux"])

    def test_the_second_record_of_an_impossible_launch_moves_nothing(self):
        """Its offset once reached the records without one, and through them the day of the set."""
        def edit(i, d):
            if i < 2:
                d["conditions"].update(launchID="one", countedPass=i + 1)
        rest = ("2026-12-29T21:00:00", "2026-12-29T21:01:00", "2026-12-30T12:15:00+09:00")
        alone = self.checked(record, *rest)
        beside = self.checked(record, "1970-01-01T10:00:00Z", "2026-12-29T11:00:00-08:00", *rest, edit=edit)[-3:]
        fields = ("start", "day", "began")
        self.assertEqual([[x[k] for k in fields] for x in beside], [[x[k] for k in fields] for x in alone])
        self.assertEqual({x["began"] for x in alone}, {"2026-12-29"})

    def test_spaces_around_a_name(self):
        """One machine and one set, as in the older form."""
        a = modern(id="a", machine="new-machine ", set=" example", start="2026-12-29T11:00:00Z")
        b = record(id="b", timestamp="2026-12-29T13:00:00Z")
        xs, ledger = read_records(a, b, lists=self.lists, made_at="2027-01-01T00:00:00Z")
        view, pairs, where = choose(xs, self.lists, made=dict(at="2027-01-01T00:00:00Z", source="records"))
        self.assertEqual({(x["machine"], x["set"], x["day"], x["broken"]) for x in xs}, {("new-machine", "example", "2026-12-28", None)})
        self.assertEqual(table.faults(xs, self.lists, view, pairs, went(ledger, where), where=where, records=ledger), [])

    def test_spaces_around_the_name_of_a_folder(self):
        with tempfile.TemporaryDirectory(dir=OUT.parent) as tmp:
            for i, (folder, when) in enumerate((("example", "2026-12-29T11:00:00Z"), ("example ", "2026-12-29T13:00:00Z"))):
                at = Path(tmp, "results/raw", folder, "app-path-new/x.json")
                at.parent.mkdir(parents=True)
                at.write_text(json.dumps(record(id=str(i), timestamp=when)), encoding="utf-8")
            xs, ledger = read(Path(tmp), self.lists, made_at="2027-01-01T00:00:00Z")
        view, pairs, where = choose(xs, self.lists, made=dict(at="2027-01-01T00:00:00Z", source="records"))
        self.assertEqual({(x["set"], x["day"], x["broken"]) for x in xs}, {("example", "2026-12-28", None)})
        self.assertEqual({x["source"][0] for x in xs}, {"example/app-path-new/x.json", "example /app-path-new/x.json"})
        self.assertEqual(table.faults(xs, self.lists, view, pairs, went(ledger, where), where=where, records=ledger), [])

    def test_one_instant_with_two_dates(self):
        a = record(id="a", timestamp="2026-12-29T23:00:00Z")
        b = modern(id="z", machine="new-machine", set="example", start="2026-12-30T08:00:00+09:00")
        for records in ((a, b), (b, a)):
            xs, ledger = read_records(*records, lists=self.lists, made_at="2027-01-01T00:00:00Z")
            view, pairs, where = choose(xs, self.lists, made=dict(at="2027-01-01T00:00:00Z", source="records"))
            self.assertEqual({x["day"] for x in xs}, {"2026-12-29"})
            self.assertEqual(table.faults(xs, self.lists, view, pairs, went(ledger, where), where=where, records=ledger), [])

    def test_bad_clock_has_no_turn(self):
        for form in (record, modern):
            with self.subTest(form=form):
                bad, = self.checked(form, "2031-12-30T18:00:00Z", edit=lambda i, d: d.update(schemaVersion=1))
                self.assertIn("more than a day", bad["broken"])
                self.assertFalse(bad.get("in_sequence"))

    def test_week_calendar_and_name(self):
        for form in (record, modern):
            with self.subTest(form=form):
                old, good, control = self.checked(form, "2020-W01-1T15:00:00Z", "2026-W53-3T13:00:00Z",
                                                  "2026-12-30T18:00:00Z")
                self.assertIn("before 2020", old["broken"])
                for x in (good, control):
                    self.assertEqual((x["day"], x["began"], x["broken"]), ("2026-12-30", "2026-12-30", None))
                bad, = self.checked(form, "0001-01-01", folder="2026-W53-3-example")
                fallback = None if form is modern and sys.version_info < (3, 11) else "2026-12-30"
                self.assertEqual(bad["day"], fallback)
                self.assertIn("before 2020", bad["broken"])

    def test_reason_written_by_the_runner(self):
        reason = "The reported reply speed is impossibly high."
        for form in (record, modern):
            with self.subTest(form=form):
                good, bad = self.checked(form, "2026-12-30T18:00:00Z", "2026-12-30T18:01:00Z",
                                         edit=lambda i, d: d.update(broken=reason) if i else None)
                self.assertEqual((good["broken"], bad["broken"]), (None, reason))

    def test_extremes_and_unzoned_clocks(self):
        for form in (record, modern):
            for start, why in (("0001-01-01T00:00:00+14:00", "before 2020"),
                               ("9999-12-31T23:59:59-08:00", "more than a day"),
                               ("1970-01-01", "before 2020"),
                               ("1970-01-01T22:00:00Z", "before 2020"),
                               ("2027-01-03T02:00:00", "more than a day")):
                with self.subTest(form=form, start=start):
                    bad, good = self.checked(form, start, "2026-12-30T18:01:00")
                    self.assertIn(why, bad["broken"] or "")
                    if form is modern:
                        self.assertIsNone(good["start"])
                    # A current record without an offset has no start. An impossible one beside it gives it no day.
                    expected = None if form is modern else "2026-12-30"
                    self.assertEqual(good["day"], expected)
                    self.assertEqual(good["broken"], None if expected else "The record does not say its day")

    def test_limits_apply_to_counted_passes_after_splitting(self):
        def split(i, d):
            if "form" in d:
                d["passes"] = [dict(n=n, role=role, counts=n == 2, reply_tokens=41,
                                    why=None if n == 2 else "Only the later replies count",
                                    values=dict(decode_tps=dict(v=speed, how="timed")))
                               for n, role, speed in passes]
            else:
                d["conditions"]["launchPasses"] = [dict(n=n, role=role, counted=n == 2,
                    generatedTokenCount=41, decodeTokensPerSecond=speed) for n, role, speed in passes]
        passes = [(1, "first", 1000001), (2, "later", 20)]
        for form in (record, modern):
            with self.subTest(form=form):
                later, first = self.checked(form, "2026-12-30T18:00:00Z", edit=split)
                self.assertIsNone(later["broken"])
                self.assertIn("reply speed", first["broken"])

    def test_fast_machines_and_boundaries(self):
        for form in (record, modern):
            for prompt, reply, first, why in ((2_500_000, 125_000, 0.05, None), (20_000_000, 1_000_000, 0.01, None),
                                               (20_000_001, 20, 1, "prompt speed"), (80, 1_000_001, 1, "reply speed"),
                                               (80, 20, 0.009, "first token")):
                def speed(i, d):
                    if "form" in d:
                        d["passes"][0].update(reply_tokens=41, values={
                            k: dict(v=v, how="timed") for k, v in zip(
                                ("prefill_tps", "decode_tps", "ttft_ms"), (prompt, reply, first))})
                    else:
                        d["metrics"].update(promptTokensPerSecond=prompt, decodeTokensPerSecond=reply, firstTokenLatencyMS=first)
                with self.subTest(form=form, rates=(prompt,reply,first)):
                    x, = self.checked(form, "2026-12-30T18:00:00Z", edit=speed)
                    if why:
                        self.assertIn(why, x["broken"] or "")
                    else:
                        self.assertIsNone(x["broken"])

    def test_made_at_warning(self):
        from contextlib import redirect_stdout
        from io import StringIO
        with redirect_stdout(StringIO()) as help_text, self.assertRaises(SystemExit):
            make.arguments(["--help"])
        self.assertIn("more than 24 hours", " ".join(help_text.getvalue().split()))
        guide = Path(make.__file__).with_name("README.md").read_text(encoding="utf-8")
        self.assertRegex(guide, r"--made-at.*more than 24 hours")

    def test_one_microsecond_beyond_the_limit(self):
        for form in (record, modern):
            with self.subTest(form=form):
                good, bad = self.checked(form, "9999-01-02T00:00:00Z", "9999-01-02T00:00:00.000001Z",
                                         at="9999-01-01T00:00:00Z")
                self.assertIsNone(good["broken"])
                self.assertIn("more than a day", bad["broken"])

    def test_first_token_conversion_overflows(self):
        def seconds(i, d):
            if i:
                del d["metrics"]["firstTokenLatencyMS"]
                d["metrics"]["ttft_s"] = 1e308
        good, bad = self.checked(record, "2026-12-30T18:00:00Z", "2026-12-30T18:01:00Z", edit=seconds)
        self.assertIsNone(good["broken"])
        self.assertIn("first token", bad["broken"])
        json.dumps(bad, allow_nan=False)


class Older(unittest.TestCase):
    """A record of the tools before this one."""

    def one(self, **metrics):
        d = record()
        d["metrics"].update(metrics)
        return launches(d)[0]

    def test_a_word_in_the_place_of_a_speed(self):
        """The speed is missing and counted as unusable. The other measures of the pass stay."""
        x = self.one(decodeTokensPerSecond="fast")
        self.assertIsNone(x["broken"])
        self.assertEqual(told(x), ["The record's metrics.decodeTokensPerSecond is not a number: fast"])
        values = x["passes"][0]["values"]
        self.assertEqual((values["decode_tps"]["v"], values["prefill_tps"]["v"], values["ttft_ms"]["v"]), (None, 100, 800))

    def test_a_number_in_a_text_is_that_number(self):
        x = self.one(decodeTokensPerSecond="20.5")
        self.assertEqual((x["passes"][0]["values"]["decode_tps"]["v"], told(x)), (20.5, []))

    def test_a_value_with_its_limits(self):
        """A measurement can wrap a numeric value and bounds in an object. A token count must be numeric, and a text value like "fast" is invalid."""
        x = self.one(firstTokenLatencyMS=dict(v=44, how="estimate", low=40, high=50), promptTokenCount=dict(v=80), decodeTokensPerSecond=dict(v="fast"))
        self.assertEqual((x["passes"][0]["values"]["ttft_ms"]["v"], x["passes"][0]["prompt_tokens"]), (44, None))
        self.assertEqual(told(x), ['The record\'s metrics.decodeTokensPerSecond is not a number: {"v": "fast"}', 'The record\'s metrics.promptTokenCount is not a number: {"v": 80}'])

    def test_a_truth_value_is_no_number(self):
        self.assertEqual(told(self.one(decodeTokensPerSecond=True)), ["The record's metrics.decodeTokensPerSecond is not a number: true"])

    def test_nothing_is_said_of_a_missing_one_and_of_zero(self):
        for v in (None, "", 0, -3):
            with self.subTest(v):
                x = self.one(decodeTokensPerSecond=v)
                self.assertEqual((told(x), x["broken"]), ([], None))
                self.assertIsNone((x["passes"][0]["values"].get("decode_tps") or {}).get("v"))

    def test_a_value_of_zero_and_one_below_it_are_counted_alike(self):
        """Both stood in the record and are no speed. One that never stood there is not counted."""
        for v, there in ((0, True), (-5, True), ("-5", True), (None, False), ("", False)):
            with self.subTest(v):
                self.assertEqual("decode_tps" in self.one(decodeTokensPerSecond=v)["passes"][0]["values"], there)

    def test_the_passes_inside_one_record(self):
        """The form of a PC: a launch lists its passes. Each counts for itself."""
        for v in (0, -5, "fast"):
            with self.subTest(v):
                inner = [dict(launchPass=n, decodeTokensPerSecond=20, promptTokensPerSecond=100, firstTokenLatencyMS=800, promptTokenCount=80, generatedTokenCount=41) for n in (1, 2, 3, 4)]
                inner[2]["decodeTokensPerSecond"] = v
                d = record()
                d["conditions"]["launchPasses"] = inner
                found = [["decode_tps" in p["values"] and p["values"]["decode_tps"]["v"] for p in x["passes"]] for x in launches(d)]
                self.assertIn(None, found[0])

    def test_one_sentence_for_each_field_in_the_order_of_their_names(self):
        x = self.one(promptTokensPerSecond="x" * 60, decodeTokensPerSecond=[4])
        self.assertEqual(told(x), ["The record's metrics.decodeTokensPerSecond is not a number: [4]", "The record's metrics.promptTokensPerSecond is not a number: " + "x" * 40])

    def test_a_launch_that_lost_every_measure(self):
        x = self.one(promptTokensPerSecond="a", decodeTokensPerSecond="b", firstTokenLatencyMS="c")
        self.assertIn("The record's metrics.decodeTokensPerSecond is not a number: b", x["broken"] or x["passes"][0].get("why") or "")

    def test_metrics_that_are_no_object(self):
        d = record(metrics=[1, 2])
        self.assertEqual(launches(d)[0]["broken"], "The record's metrics is not an object: [1, 2]")


class Newer(unittest.TestCase):
    """A record of this tool."""

    def later(self, *values, **change):
        return launches(modern(passes=[dict(LATER, n=i, values=v) for i, v in enumerate(values, 1)], **change))[0]

    def test_one_pass_loses_one_measure(self):
        x = self.later(dict(decode_tps=dict(v="fast", how="timed"), ttft_ms=dict(v=50, how="timed")), dict(decode_tps=dict(v=20, how="timed")))
        self.assertEqual([p["values"]["decode_tps"]["v"] for p in x["passes"]], [None, 20])
        self.assertEqual((x["passes"][0]["values"]["ttft_ms"]["v"], x["broken"]), (50, None))
        self.assertEqual(told(x), ["The record's passes.values.decode_tps.v is not a number: fast"])

    def test_a_pass_that_lost_all_does_not_count(self):
        x = self.later(dict(decode_tps=dict(v="fast", how="timed")), dict(decode_tps=dict(v=20, how="timed")))
        self.assertEqual([(p["counts"], p.get("why")) for p in x["passes"]], [(False, "The record's passes.values.decode_tps.v is not a number: fast"), (True, None)])

    def test_a_word_in_a_setting_is_a_told_value(self):
        x = self.later(dict(decode_tps=dict(v=20, how="timed")), settings=dict(threads="default"))
        self.assertEqual((told(x), x["settings"]), ([], {"threads": "default"}))

    def test_what_a_pass_leaves_out(self):
        """Ignore values without a timing method and exclude passes without an explicit counts flag."""
        silent, vague = [dict(LATER, n=n, values=dict(decode_tps=dict(v=20, how="timed"), prefill_tps=dict(v=100, how="timed"))) for n in (1, 2)]
        del silent["values"]["decode_tps"]["how"], vague["counts"]
        x, = launches(modern(passes=[silent, vague]))
        self.assertEqual([sorted(k for k, v in p["values"].items() if v["v"] is not None) for p in x["passes"]], [["prefill_tps"], ["decode_tps", "prefill_tps"]])
        self.assertEqual([(p["counts"], p.get("why")) for p in x["passes"]], [(True, None), (False, "The record does not say whether it counts")])

    def test_a_file_without_a_mark(self):
        self.assertEqual(launches(modern(file=dict(name="weights.bin")))[0]["broken"], "The record does not say which file it ran")

    def test_a_pass_that_is_no_object(self):
        d = modern()
        d["passes"].append("lost")
        x = launches(d)[0]
        self.assertEqual([p["counts"] for p in x["passes"]], [True, False])
        self.assertEqual(told(x), ["The record's passes is not an object: lost"])

    def test_passes_that_are_no_list(self):
        self.assertEqual(launches(modern(passes={"n": 1}))[0]["broken"], 'The record\'s passes is not a list: {"n": 1}')

    def test_a_record_that_says_in_another_form_that_it_is_broken(self):
        self.assertTrue(launches(modern(broken={"why": "it stopped"}))[0]["broken"])


class Sets(unittest.TestCase):
    def test_records_without_a_set_are_of_their_machine_and_day(self):
        """Without a set name, group records by machine and date, as for older records."""
        a, b = launches(*(dict(modern(set=None, id=i, launch=i), start=f"{day}T10:00:00Z") for i, day in (("one", "2026-12-31"), ("two", "2027-01-03"))))
        self.assertEqual({a["set"], b["set"]}, {"new 2026-12-31", "new 2027-01-03"})


if __name__ == "__main__":
    unittest.main()
