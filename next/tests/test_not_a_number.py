"""Check that an invalid field produces one diagnostic while the reader retains the rest of the record."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.read import read
from next.tests.test_read import OUT, modern, record

LATER = dict(role="later", counts=True, prompt_tokens=19, reply_tokens=30)


def launches(*records):
    with tempfile.TemporaryDirectory(dir=OUT.parent) as tmp:
        folder = Path(tmp, "results/raw/example")
        folder.mkdir(parents=True)
        for i, d in enumerate(records):
            at = folder / ("." if "passes" in d else "app-path-new") / f"{i}.json"      # where the older tools write
            at.parent.mkdir(exist_ok=True)
            at.write_text(json.dumps(d), encoding="utf-8")
        return read(Path(tmp), {})[0]


def told(x):
    return [n for n in x["notes"] if n.startswith("The record's ")]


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
