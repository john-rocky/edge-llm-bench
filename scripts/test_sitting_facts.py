#!/usr/bin/env python3
"""Device-free checks of scripts/sitting_facts.py: records that do not belong to their Mac or iPhone sitting, each planted into
a sitting that is sound otherwise.

  python3 scripts/test_sitting_facts.py
"""
import copy
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import dashboard_post  # noqa: E402
import sitting_facts  # noqa: E402

LONG = "long-context-1024-gen256"
MAC = {"platform": "mac", "device_identifier": "Mac16,9", "device_display": "Mac Studio (M4 Max)",
       "started": "2026-12-21 03:20:14", "ended": "2026-12-21 03:39:13"}
PHONE = {**MAC, "platform": "iphone", "device_identifier": "iPhone19,2", "device_display": "iPhone 18 Pro"}


def launch(runtime, minute, device="Mac16,9", context=2048, **chip):
    """Four passes, six seconds apart; the sitting's 03:20 local time is 18:20 UTC of the day before."""
    return [{"id": f"{runtime}{minute}-{i}", "runtime": runtime, "task": LONG, "engineVersion": "v1", "model": {"id": f"org/{runtime}"},
             "timestamp": f"2026-12-20T18:{minute:02d}:{i * 6:02d}Z", "device": {"modelIdentifier": device, **chip},
             "metrics": {"coldRun": i == 0, "decodeTokensPerSecond": 142.05816554809843, "contextTokensConfigured": context,
                         "loadTimeSeconds": 0.076}} for i in range(4)]


def cells(*asked):
    return [{"base_arm": runtime, "arm": runtime, "model_id": f"org/{runtime}", "task": LONG, "context_tokens": context}
            for runtime, context in asked]


class SittingFacts(unittest.TestCase):
    def setUp(self):
        self.records = launch("litert-lm", 21) + launch("llama.cpp", 25)

    def rules(self, records=None, session=MAC, asked=(("litert-lm", "2048"), ("llama.cpp", "2048"))):
        return [rule for rule, _ in sitting_facts.facts(session, self.records if records is None else records, cells(*asked))]

    def test_a_sound_sitting(self):
        # the four passes have one rate, as ExecuTorch's whole milliseconds give it: no finding
        self.assertEqual(self.rules(), [])
        self.assertEqual(self.rules([]), [])
        self.assertEqual(sitting_facts.facts(None, self.records), [])
        # MLX's context grows with the text, and its cell asks for none
        self.assertEqual(self.rules(self.records + launch("mlx-swift", 30, context=2554)), [])

    def test_another_device(self):
        records = launch("litert-lm", 21, "iPhone18,1") + launch("llama.cpp", 25, "iPhone19,2")
        self.assertEqual(sitting_facts.facts(PHONE, records), [("another-device", "4 records say iPhone18,1, the sitting ran on iPhone19,2")])
        self.assertEqual(self.rules(launch("litert-lm", 21, chip="Apple M4 Max")), [])
        self.assertEqual(self.rules(launch("litert-lm", 21, chip="Apple M3 Max")), ["another-device"])

    def test_the_time(self):
        for old, new in (("2026-12-20T", "2027-12-20T"), ("2026-12-20T", "1970-01-01T")):
            records = copy.deepcopy(self.records)
            for r in records:
                r["timestamp"] = r["timestamp"].replace(old, new)
            self.assertEqual(self.rules(records), ["sitting-time"], new)
        # one cell of the day before: 24 hours off, and in a zone 14 hours away a record may still lie at the sitting's edge
        records = copy.deepcopy(self.records)
        for r in records[4:]:
            r["timestamp"] = r["timestamp"].replace("12-20T", "12-19T")
        self.assertEqual(self.rules(records), ["sitting-time"])
        for r in records[4:]:
            r["timestamp"] = r["timestamp"].replace("12-19T18", "12-20T14")
        self.assertEqual(self.rules(records), ["sitting-time"])     # within the zones, and longer than the sitting took

    def test_one_pass_three_times(self):
        self.assertEqual(self.rules(self.records + [dict(copy.deepcopy(self.records[1]), id=f"copy-{i}") for i in range(2)]), ["same-pass-twice"])

    def test_no_pass_marked_as_the_first(self):
        records = copy.deepcopy(self.records)
        records[0]["metrics"]["coldRun"] = False
        self.assertEqual(self.rules(records), ["no-first-pass"])

    def test_two_engines_at_once(self):
        both = launch("litert-lm", 21) + [dict(r, timestamp=r["timestamp"].replace(":25:", ":21:")) for r in launch("llama.cpp", 25)]
        self.assertEqual(self.rules(both), ["launches-overlap"])

    def test_another_context(self):
        records = launch("litert-lm", 21) + launch("llama.cpp", 25, context=1536)
        self.assertEqual(sitting_facts.facts(MAC, records, cells(("litert-lm", "2048"), ("llama.cpp", "2048"))),
                         [("context-off", f"llama.cpp org/llama.cpp {LONG}: asked for 2048 tokens of context, ran with 1536 x4")])
        # a cell that asks for two contexts has a row for each; one that asks for none takes any
        self.assertEqual(self.rules(records, asked=(("llama.cpp", "2048"), ("llama.cpp", "1536"))), [])
        self.assertEqual(self.rules(records, asked=(("llama.cpp", ""),)), [])

    def test_a_person_is_told_what_to_do(self):
        source = (ROOT / "scripts" / "sitting_facts.py").read_text(encoding="utf-8")
        for rule in ("another-device", "sitting-time", "same-pass-twice", "no-first-pass", "launches-overlap", "context-off"):
            self.assertIn(f'"{rule}"', source)
            self.assertIn(rule, dashboard_post.ACTION)


if __name__ == "__main__":
    unittest.main()
