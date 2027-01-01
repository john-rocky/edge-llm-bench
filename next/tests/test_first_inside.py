"""The first reply inside a record of two replies, through the public reader."""
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from next.read import read
from next.tests.clock_inputs import setUpModule


def record(**changes):
    first = dict(promptTokenCount=256, generatedTokenCount=128, promptTokensPerSecond=512,
                 decodeTokensPerSecond=64, firstTokenLatencyMS=516)
    return dict(schemaVersion=1, runtime="litert-lm-cpu", engineVersion="v0.21.0",
                timestamp="2026-10-10T09:00:00Z", task="native-benchmark-256x128",
                device=dict(systemName="Android", modelIdentifier="test-phone"),
                model=dict(id="example/model", file="model.bin"),
                conditions=dict(warmupIteration=dict(first, **changes),
                                nativeBenchmark=dict(measuredIteration=2)),
                metrics=dict(coldRun=False, promptTokenCount=256, generatedTokenCount=128,
                             promptTokensPerSecond=1024, decodeTokensPerSecond=128,
                             firstTokenLatencyMS=258, firstStepMS=50))


def line(seconds, words):
    return f"I0000 00:00:{1791000000 + seconds:.6f}   12345 litert_lm_lib.cc:1234] {words}\n"


def turn(opened, start, end, token, prompt, reply):
    return (line(opened, "Creating conversation") + line(start, "Running single-turn conversation")
            + "A reply\n" + line(end, "BenchmarkInfo:")
            + "  Init Phases (1):\n    - Init Total: 1800.00 ms\n"
            + f"  Time to first token: {(prompt + reply / 128) / 1000:.2f} s\n"
            + f"  Init to first token: {token:.2f} s\n"
            + "  Prefill Turns (Total 1 turns):\n"
            + f"    Prefill Turn 1: Processed 256 tokens in {prompt}ms duration.\n"
            + f"      Prefill Speed: {256000 / prompt:.2f} tokens/sec.\n"
            + "  Decode Turns (Total 1 turns):\n"
            + f"    Decode Turn 1: Processed 128 tokens in {reply}ms duration.\n"
            + f"      Decode Speed: {128000 / reply:.2f} tokens/sec.\n")


# Pass one takes 125 ms to open, then 500 ms to read and 250 ms to step.
# The reply clock starts at 4.625 - 2 seconds, so only 125 ms of the step belongs to it.
ONE = line(0, "Creating engine") + turn(1.875, 2, 4.625, 2.75, 500, 2000)
TWO = ONE + turn(5, 5.0625, 6.4375, 5.50, 250, 1000)


def windows(tokens):
    d = record()
    d["device"]["systemName"] = "Windows"
    d["task"] = f"native-benchmark-{tokens}x128"
    d["metrics"].update(promptTokenCount=tokens)
    del d["metrics"]["firstStepMS"]
    first = dict(d["conditions"]["warmupIteration"], promptTokenCount=tokens)
    second = {k: d["metrics"][k] for k in first}
    d["conditions"] = {"warmupIteration": first, "launchPasses": [
        {"pass": 1, **first, "firstStepAtMostMS": 250},
        {"pass": 2, **second, "firstStepAtMostMS": 50}]}
    return d


def launches(d, log=None, other=None):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "sample", "app-path-device")
        path.mkdir(parents=True)
        if log is not None:
            (path / "launch.log").write_text(log, encoding="utf-8")
            d = dict(d, provenance=dict(rawLog="launch.log"))
        (path / "a.json").write_text(json.dumps(d), encoding="utf-8")
        if other:
            (path / "b.json").write_text(json.dumps(other), encoding="utf-8")
        rows, _ = read(folder, {})
        return [r for r in rows if r["source"][0].endswith("/a.json")]


def values(row, n=1):
    return row["passes"][n - 1]["values"]


class FirstInside(unittest.TestCase):
    def assert_hidden(self, v, total=2500):
        for name in ("prefill_tps", "ttft_ms"):
            self.assertIsNone(v.get(name, {}).get("v"), v)
        self.assertEqual(v["decode_tps"], {"v": 64, "how": "timed"})
        self.assertEqual(v.get("total_ms"), None if total is None else {"v": total, "how": "timed", "made": True})

    def test_log_wins_over_the_record(self):
        """Using the last pass, the stored step or the whole step for speed gives three wrong answers."""
        later, first = launches(record(firstStepMS=10), TWO)
        self.assertEqual([p["counts"] for p in first["passes"]], [True, False])
        self.assertEqual([p["counts"] for p in later["passes"]], [False, True])
        for row in (first, later):
            v = values(row)
            self.assertAlmostEqual(v["prefill_tps"]["v"], 256 / .625)
            self.assertEqual(v["prefill_tps"]["engine"], 512)
            self.assertEqual(v["ttft_ms"], {"v": 875, "how": "timed"})
            # The other 125 ms of the first step lie between the two clocks.
            self.assertEqual(v["total_ms"], {"v": 875 + 2000 - 125, "how": "timed", "made": True})
            self.assertEqual(values(row, 2)["total_ms"], {"v": 500 + 1000 - 62.5, "how": "timed", "made": True})
            for name, ms in (("first_step_ms", 250), ("first_step_in_reply_ms", 125),
                             ("ttft_before_ms", 125), ("ttft_engine_ms", 516)):
                self.assertEqual(float(row["details"]["passes.1." + name]), ms)

    def test_replaced_first_block(self):
        # A second block that agrees with its record can still supply its clocks.
        wrong = TWO.replace("Decode Speed: 64.00", "Decode Speed: 95.00")
        _, first = launches(record(firstStepMS=200), wrong)
        t = values(first)["total_ms"]
        self.assertEqual(t, {"v": 2600, "how": "estimate", "low": 2500, "high": 2700, "made": True})
        self.assertEqual(values(first, 2)["total_ms"]["v"], 500 + 1000 - 62.5)

    def test_zero_overlap(self):
        # The 100 ms of decoding start at the first token, after a 250 ms gap.
        d = record(decodeTokensPerSecond=1280, firstTokenLatencyMS=501)
        log = line(0, "Creating engine") + turn(1.875, 2, 2.85, 2.75, 500, 100)
        _, first = launches(d, log)
        self.assertEqual(values(first)["total_ms"], {"v": 875 + 100, "how": "timed", "made": True})

    def test_short_warmup_time_does_not_add_a_launch(self):
        later, = launches(record(generatedTokenCount=4))
        warm = later["passes"][0]
        self.assertEqual(warm["values"].get("total_ms"), {"v": 562.5, "how": "timed", "made": True})
        self.assertFalse(warm["counts"])
        self.assertEqual(warm["why"], "The first pass warmed up the engine.")

    def test_replaced_log_for_one_token(self):
        d = record()
        d["metrics"] = dict(d["conditions"].pop("warmupIteration"), generatedTokenCount=1, coldRun=True)
        d["conditions"] = {"iterationIndex": 1}
        without, = launches(d)
        logged, = launches(d, ONE)
        self.assertEqual(values(logged)["total_ms"], values(without)["total_ms"])
        self.assertEqual(values(logged)["ttft_ms"], {"v": 875, "how": "timed"})

    def test_record_alone(self):
        """Ignoring the stored first step loses a measurement when the console is gone."""
        for system in ("Android", "Windows"):
            with self.subTest(system=system):
                d = record(firstStepMS=200)
                d["device"]["systemName"] = system
                if system == "Windows":
                    d["provenance"] = {"rawLog": "missing.log"}
                _, first = launches(d)
                v = values(first)
                self.assertAlmostEqual(v["prefill_tps"]["v"], 256 / .7)
                self.assertEqual(v["prefill_tps"]["how"], "timed")
                self.assertEqual(v["ttft_ms"], {"v": 700, "how": "timed"})

    def test_partial_step_is_an_estimate(self):
        """Counting a tiny clock overlap as an exact step overstates the speed."""
        log = line(0, "Creating engine") + turn(1.875, 2, 4.75, 2.75, 500, 2000)
        _, first = launches(record(), log)
        rate = values(first)["prefill_tps"]
        self.assertEqual(rate["how"], "estimate")
        self.assertAlmostEqual(rate["v"], 256 / (.5 + 1 / 64))
        self.assertAlmostEqual(rate["low"], 256 / .75)
        self.assertEqual(rate["high"], 512)
        self.assertEqual(values(first)["ttft_ms"], {"v": 875, "how": "timed"})

    def test_no_step(self):
        """Keeping the engine's clocks without a step makes the first reply look too fast."""
        d = record()
        del d["metrics"]["firstStepMS"]
        later, first = launches(d)
        for row in (later, first):
            self.assert_hidden(values(row))

    def test_only_the_second_pass_has_a_step(self):
        """Borrowing the next timed block gives the first pass its neighbour's step."""
        log = TWO.replace("  Init to first token: 2.75 s\n", "")
        later, first = launches(record(), log)
        self.assert_hidden(values(first), 2625)
        self.assertEqual(values(later, 2)["ttft_ms"]["v"], 500)

    def test_opencl_without_a_step(self):
        """Matching just the known processor suffixes misses a LiteRT-LM arm with a longer name."""
        d = record()
        d["runtime"] = "litert-lm-gpu-opencl"
        _, first = launches(d)
        self.assert_hidden(values(first))

    def test_one_logged_pass(self):
        """Requiring two blocks loses the first one, and reusing it for the second changes its clock."""
        d = record()
        d["conditions"]["iterationIndex"] = 1
        later, first = launches(d, ONE)
        self.assertAlmostEqual(values(first)["prefill_tps"]["v"], 256 / .625)
        self.assertEqual(values(first)["ttft_ms"]["v"], 875)
        self.assertEqual(values(later, 2)["ttft_ms"]["v"], 300)
        self.assertAlmostEqual(values(later, 2)["prefill_tps"]["v"], 256 / .3)

    def test_second_matches_its_own_record(self):
        """Changing the original pass index or sharing the first pass's metrics corrupts the second reply."""
        d = record(firstStepMS=10)
        alone = deepcopy(d)
        del alone["conditions"]["warmupIteration"]
        single, = launches(alone, TWO)
        expected = values(single)
        self.assertEqual(expected["ttft_ms"]["v"], 500)
        self.assertAlmostEqual(expected["prefill_tps"]["v"], 256 / .3125)
        for row in launches(d, TWO):
            self.assertEqual(values(row, 2), expected)
            self.assertEqual(float(row["details"]["passes.2.first_step_ms"]), 187.5)

    def test_first_matches_its_own_record(self):
        """Overriding only the process index still lets measuredIteration select the second pass."""
        d = record()
        d["conditions"]["iterationIndex"] = 2
        _, first = launches(d, TWO)
        d["metrics"] = dict(d["conditions"].pop("warmupIteration"), coldRun=True)
        d["conditions"] = dict(iterationIndex=1)
        single, = launches(d, TWO)
        self.assertEqual(values(first), values(single))

    def test_llama_keeps_both_clocks(self):
        """Removing or adding a step for every engine breaks llama.cpp's complete clock."""
        d = record(firstStepMS=200)
        d["runtime"] = "llama.cpp-cpu"
        later, first = launches(d)
        self.assertEqual(values(first)["prefill_tps"], {"v": 512, "how": "timed"})
        self.assertEqual(values(first)["ttft_ms"], {"v": 516, "how": "timed"})
        self.assertEqual(values(later, 2)["ttft_ms"]["v"], 258)

    def test_no_summary(self):
        """Hiding the two numbers only when making a summary exposes the uncorrected ones here."""
        d = record()
        del d["schemaVersion"]
        later, first = launches(d)
        self.assert_hidden(values(first))
        self.assertEqual(values(later, 2)["ttft_ms"]["v"], 258)

    def test_windows_bound(self):
        """An average decode step is shorter than this pass's stated limit."""
        later, first = launches(windows(256))
        rate = values(first)["prefill_tps"]
        self.assertAlmostEqual(rate["v"], 256 / .75)
        self.assertEqual((rate["low"], rate["high"], rate["how"]), (rate["v"], 512, "estimate"))
        self.assertAlmostEqual(values(later, 2)["prefill_tps"]["v"], 256 / .3)

    def test_windows_short_prompt(self):
        """Applying the bound to a short prompt would reduce its engine rate."""
        _, first = launches(windows(64))
        self.assertEqual(values(first)["prefill_tps"]["v"], 512)

    def test_windows_bound_beside_a_warm_pass(self):
        """Pretending the first pass is warm borrows a shorter measured step from another launch."""
        other = record()
        other["device"]["systemName"] = "Windows"
        other["timestamp"] = "2026-10-10T09:05:00Z"
        del other["conditions"]["warmupIteration"]
        _, first = launches(windows(256), other=other)
        self.assertAlmostEqual(values(first)["prefill_tps"]["v"], 256 / .75)

    def test_windows_standalone(self):
        """Applying the launchPasses exception to an ordinary record changes its previous estimate."""
        d = record()
        d["device"]["systemName"] = "Windows"
        d["metrics"] = dict(d["conditions"]["warmupIteration"], coldRun=True, firstStepAtMostMS=250)
        d["conditions"] = {}
        single, = launches(d)
        self.assertAlmostEqual(values(single)["prefill_tps"]["v"], 256 / (.5 + 1 / 64))

    def test_explicit_passes_take_precedence(self):
        """Looking for a spare warmupIteration after reading explicit passes overwrites pass one."""
        d = record(firstStepMS=200)
        d["passes"] = [dict(promptTokenCount=256, generatedTokenCount=128, decodeTokensPerSecond=40,
                            promptTokensPerSecond=400, firstTokenLatencyMS=640), {}]
        _, first = launches(d)
        self.assertEqual(values(first)["prefill_tps"]["v"], 400)
        self.assertEqual(values(first)["ttft_ms"]["v"], 640)

    def test_bad_first_step(self):
        """Treating any nonzero number as a step admits a negative time."""
        for step in ("slow", 0, -5, None):
            with self.subTest(step=step):
                later, first = launches(record(firstStepMS=step))
                self.assert_hidden(values(first))
                self.assertEqual(values(later, 2)["ttft_ms"]["v"], 300)

    def test_bad_prompt_time(self):
        """Falling back to the engine's sum when the prompt duration is unknown hides the step."""
        for field in ("promptTokenCount", "promptTokensPerSecond"):
            for bad in ("many", 0, -1, None):
                with self.subTest(field=field, bad=bad):
                    later, first = launches(record(firstStepMS=200, **{field: bad}))
                    self.assert_hidden(values(first), None)
                    self.assertEqual(values(later, 2)["total_ms"],
                                     {"v": 1275, "how": "estimate", "low": 1250, "high": 1300, "made": True})
                    self.assertEqual(values(later, 2)["ttft_ms"]["v"], 300)

    def test_other_bad_readings(self):
        """Dropping the whole pass for one bad field discards independent measurements."""
        for field in ("decodeTokensPerSecond", "firstTokenLatencyMS"):
            for bad in ("slow", 0, -1, None):
                with self.subTest(field=field, bad=bad):
                    rows = launches(record(firstStepMS=200, **{field: bad}))
                    self.assertEqual(len(rows), 2)
                    later, first = rows
                    v = values(first)
                    self.assertAlmostEqual(v["prefill_tps"]["v"], 256 / .7)
                    self.assertEqual(v.get("ttft_ms", {}).get("v"), 700 if field == "decodeTokensPerSecond" else None)
                    self.assertEqual(v.get("decode_tps", {}).get("v"), 64 if field == "firstTokenLatencyMS" else None)
                    self.assertEqual(values(later, 2)["ttft_ms"]["v"], 300)


if __name__ == "__main__":
    unittest.main()
