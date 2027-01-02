"""Limits must leave ordinary reading, including the uncounted passes, alone."""
import json
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from next import cautions, measurements, read_lists, selection
from next.check import table
from next.choose import choose
from next.read import went
from next.tests.support import with_mac_firsts
from next.tests.test_company import number, told
from next.tests.test_not_a_number import launches, read_records
from next.tests.test_read import modern, record

AT = "2027-01-01T00:00:00Z"
SAMPLE = ROOT / "results/raw/2026-12-31-dashboard-v1-winpc-repeat-windows" / (
    "litert-lm-cpu_litert-community_Qwen3-0.6B_native-benchmark-1024x256__warm__package.jsonl")


def outlier():
    with SAMPLE.open(encoding="utf-8") as f:
        d = json.loads(next(f))
    d["conditions"]["launchPasses"][0]["decodeTokensPerSecond"] = 1_000_001
    return d


class Reading(unittest.TestCase):
    @patch("next.check.diagnostics.STOP_ON_RECORD_CHECKS", True)
    def test_limit_on_the_engine_clock(self):
        lists = with_mac_firsts(read_lists.read(ROOT / "next/lists"))
        d = modern(kind="Mac", task="short-chat", reply_wait=.2, start_before="same")
        p = d["passes"][0]
        p.update(outside=dict(first_text_ms=100), reply_tokens=64)
        p["values"]["prefill_tps"] = dict(v=20_000_000, how="timed")
        good, = read_records(d, lists=lists, made_at=AT)[0]
        self.assertIsNone(good["broken"])
        p["values"]["prefill_tps"]["v"] = 10**12
        bad, = read_records(d, lists=lists, made_at=AT)[0]
        self.assertEqual(bad["passes"][0]["values"]["prefill_tps"]["v"], 190)
        with self.subTest("reader"):
            self.assertIn("prompt speed", bad["broken"] or "")
        with self.subTest("check"), patch("next.read.wrong.speed_reason", return_value=None):
            xs, ledger = read_records(d, lists=lists, made_at=AT)
            view, pairs, where = choose(xs, lists, made=dict(at=AT, source="records"))
            self.assertTrue(view["numbers"])
            found = table.faults(xs, lists, view, pairs, went(ledger, where), where=where, records=ledger)
            self.assertIn("prompt speed", str(found))

    @unittest.skipUnless(SAMPLE.exists(), "needs the Windows package capture")
    def test_one_start_left_out_for_two_reasons(self):
        d = outlier()
        for p in d["conditions"]["launchPasses"][1:]:
            p["promptTokensPerSecond"] = 20_000_001
        lists = read_lists.read()
        xs, ledger = read_records(d, lists=lists, made_at=AT)
        view, pairs, where = choose(xs, lists, made=dict(at=AT, source="records"))
        inputs = went(ledger, where)

        def faults():
            return table.faults(xs, lists, view, pairs, inputs, where=where, records=ledger)

        self.assertEqual(faults(), [])
        left = view["left_out"]
        self.assertEqual(sum(item["launches"] for item in left), 1)
        self.assertIn("reply speed", left[0]["why"])
        self.assertIn("prompt speed", left[0]["why"])
        view["left_out"] = [dict(left[0], why=x["broken"]) for x in xs]
        self.assertIn("total launches", str(faults()))

    @unittest.skipUnless(SAMPLE.exists(), "needs the Windows package capture")
    def test_summary_and_reply_check_survive_a_bad_opener(self):
        d = outlier()
        later, first = launches(d, made_at=AT)
        self.assertIsNone(later["broken"])
        self.assertIn("reply speed", first["broken"])
        third = later["passes"][2]["values"]
        self.assertAlmostEqual(third["prefill_tps"]["v"], 225.43715269)
        self.assertEqual(third["ttft_ms"]["v"], 4542.286)
        d["conditions"]["protocolFlags"] = ["reply-broken"]
        failed, = launches(d, made_at=AT)
        self.assertTrue(all(not p["counts"] for p in failed["passes"]))
        self.assertIn("empty", failed["broken"])

    def test_same_noon_and_no_invented_start(self):
        a = modern(id="a", start="2026-12-30T11:59:00")
        b = modern(id="b", start="2026-12-30T12:01:00+09:00")
        early, late = launches(a, b, made_at=AT)
        self.assertIsNone(early["start"])
        self.assertEqual((early["day"], late["day"]), ("2026-12-30", "2026-12-30"))

    def test_no_offset_from_a_neighbor(self):
        a = record(id="a", timestamp="2026-12-31T12:15:00-11:00")
        b = record(id="b", timestamp="2027-01-01T13:30:00")
        b["device"]["modelIdentifier"] = "laptop"
        _, laptop = launches(a, b, made_at=AT)
        self.assertEqual(laptop["start"], b["timestamp"] + "+00:00")
        self.assertIsNone(laptop["broken"])
        for make, field in ((modern, "start"), (record, "timestamp")):
            for fraction in ("", ".000001"):
                with self.subTest(field=field, fraction=fraction):
                    good = make(id="a", **{field:"2026-12-30T18:00:00Z"})
                    other = make(id="b", **{field:"2027-01-02T14:00:00" + fraction})
                    _, x = launches(good, other, made_at=AT)
                    self.assertEqual(bool(x["broken"]), bool(fraction))

    def test_dates_without_times(self):
        for day in ("20261230", "2026-W53", "2026-12-30", "2026-12-30Z"):
            with self.subTest(day=day):
                alone, = launches(modern(start=day), made_at=AT)
                self.assertEqual((alone["start"], alone["day"], alone.get("began")), (None, None, None))
                self.assertIn("day", alone["broken"])
        for start, unzoned in (("2026-12-30Z", False), ("2026-12-30", True), ("2026-12-30T18:00:00", True), ("2026-12-30T18:00:00z", False)):
            with self.subTest(start=start):
                x, = launches(record(timestamp=start), made_at=AT)
                self.assertEqual(any("no UTC offset" in n for n in x["notes"]), unzoned)
        for day in ("20261230", "2026-12-30"):
            with self.subTest(day=day, form="old"):
                alone, = launches(record(timestamp=day), made_at=AT)
                self.assertEqual((alone["day"], alone["began"], alone["broken"]), ("2026-12-29", "2026-12-30", None))
        for day in ("19700101", "1970-W01", "2027-01-05", "20270105", "2027-01-05Z"):
            for make, field in ((modern, "start"), (record, "timestamp")):
                with self.subTest(day=day, form=field):
                    bad, good = launches(make(id="a", **{field:day}),
                                         make(id="b", **{field:"2026-12-30T18:00:00Z"}), made_at=AT)
                    self.assertEqual(bad["known"].get("broken"), "list")
                    self.assertIsNone(good["broken"])

    def test_counted_and_sequence_only_instants(self):
        start = "2026-12-30T18:00:00+09:00"
        last = "2026-12-30T09:03:00.1z"
        self.assertEqual(selection.timestamp(last), selection.timestamp(last[:-1] + "Z"))
        b = number("b", "2026-12-30T09:01:00Z", "2026-12-30T09:02:00Z")
        self.assertEqual(told(number("a", start, last), b), [True, True])
        a = number("a", last)
        extra = dict(a, set="s", start=start)
        measurements.in_company([a, b], [extra])
        self.assertTrue(a["told"]["in_company"])
        # The caution about turns reads the same instants: a, b, b, a. By text it would be b, b, a, a.
        a = number("a", start, last)
        for n in (a, b):
            n["values"], n["told"]["starts"] = {"decode_tps": {"runs": 2}}, n["told"]["turns"]
        a["watch"], b["watch"] = ({"launches": [{"id": i} for i in ids]} for ids in (("1", "4"), ("2", "3")))
        self.assertIsNone(cautions.turns(a, b, "decode_tps", True))
        # Equal instants follow the launch ids, as in the checker.
        a["told"]["starts"] = ["2026-12-30T09:00:00Z", "2026-12-30T09:02:00Z"]
        b["told"]["starts"] = ["2026-12-30T09:01:00Z", "2026-12-30T09:02:00+00:00"]
        self.assertIsNone(cautions.turns(a, b, "decode_tps", True))

    def test_an_omitted_launch_of_another_model_takes_no_turn(self):
        a = number("a", "2026-12-30T18:00:00Z")
        b = number("b", "2026-12-30T18:01:00Z", "2026-12-30T18:02:00Z")
        for model, expected in ((a["model"], True), ("another", False)):
            with self.subTest(model=model):
                measurements.in_company([a, b], [dict(a, set="s", model=model, start="2026-12-30T18:03:00Z")])
                self.assertEqual(a["told"]["in_company"], expected)

    def test_only_reader_can_set_the_origin_of_a_limit(self):
        reason = "The reported reply speed is impossibly high."
        x, = launches(modern(known={"broken":"list", "file":"record"}, broken=reason), made_at=AT)
        self.assertEqual(x["broken"], reason)
        self.assertNotIn("broken", x["known"])
        self.assertEqual(x["known"]["file"], "record")


if __name__ == "__main__":
    unittest.main()
