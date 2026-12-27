#!/usr/bin/env python3
"""Device-free checks of what a record says about the machine its run had: Low Power Mode, an iPhone that did not start cool,
other programs beside a launch, a provider that is not the arm's (scripts/run_flags.py state_flags; methodology/
fairness-rules.md same-state-rule). Each case is a record as the Mac and iPhone programs write it, with the one field changed.

  python3 scripts/test_machine_state.py
"""
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_summary  # noqa: E402
import render_dashboard  # noqa: E402
import render_leaderboard as board  # noqa: E402
import run_flags  # noqa: E402

LONG = "long-context-1024-gen256"
MODEL = {"id": "litert-community/Qwen3-1.7B", "primaryFile": "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm", "quantization": "INT4"}
MARK = "⚠ other programs ran beside a launch ({} cores, seen just before it); never called the slower one"
LEADS = "⚠ other programs ran beside a launch ({} cores, seen just before it); called the slower one only where the other leads by more than {} %"     # a Mac's GPU or NPU, up to 4 cores


def launch(plat, runtime, rate, minute=0, device=None, conditions=None, **metrics):
    """One launch as a Mac or an iPhone records it: a cold pass and three counted ones."""
    ios = plat == "ios"
    return [{"id": f"{runtime}-{minute}-{i}", "runtime": runtime, "task": LONG, "timestamp": f"2026-12-23T01:{minute:02d}:{i * 9:02d}Z",
             "engineVersion": "v1", "model": MODEL, "conditions": {"promptVersion": "noref-2026-10-19", **(conditions or {})},
             "device": {"modelIdentifier": "iPhone19,2" if ios else "Mac16,9", "systemName": "iOS" if ios else "macOS",
                        "systemVersion": "27.2", "isLowPowerModeEnabled": False, **(device or {})},
             "metrics": {"coldRun": i == 0, "decodeTokensPerSecond": rate + i / 10, "promptTokensPerSecond": rate * 20,
                         "firstTokenLatencyMS": 40000 / rate, "promptTokenCount": 1355, "generatedTokenCount": 256,
                         "contextTokensConfigured": 2048, "initialThermalState": "nominal", "harnessStamp": "app", **metrics}}
            for i in range(4)]


def number(plat, *launches):
    """(arm, arm_row result) of the launches of one runtime, read through the summary's own row."""
    rows = [build_summary.as_csv_row(build_summary.device_row("results/raw/2026-12-23-fixture/x.jsonl", r, {}, campaign="fixture"))
            for one in launches for r in one]
    assert {r["platform"] for r in rows} == {plat}
    return rows[0]["runtime"], board.arm_row(rows)


class LowPowerMode(unittest.TestCase):
    def test_no_number_counts_the_run(self):
        for plat, arm in (("ios", "llama.cpp"), ("ios", "litert-lm-cpu"), ("mac", "llama.cpp")):
            with self.subTest(plat=plat, arm=arm):
                _, a = number(plat, launch(plat, arm, 47.6, device={"isLowPowerModeEnabled": True}))
                self.assertEqual((a["warm"], a["prefill"], a["ttft"], a["n"], a["run_ended_n"]), (None, None, None, 0, 4))
                self.assertEqual(board.run_ended_reason(a), "low-power-mode (4 of 4 runs)")

    def test_the_onnx_runtime_runner_writes_it_elsewhere(self):
        for low, flags in ((True, ["low-power-mode"]), (False, []), (None, []), ("unknown", [])):
            record = {**launch("mac", "onnxruntime-genai-webgpu", 80)[0], "provenance": {"hostBefore": {"snapshot": {"lowPowerMode": low}}}}
            self.assertEqual(run_flags.flags_of(record), flags, low)
        for odd in (None, {"hostBefore": None}, {"hostBefore": {"snapshot": "none"}}):
            self.assertEqual(run_flags.flags_of({**launch("mac", "llama.cpp", 80)[0], "provenance": odd}), [], odd)

    def test_off_or_not_written_says_nothing(self):
        for device in ({"isLowPowerModeEnabled": False}, {"isLowPowerModeEnabled": None}):
            self.assertEqual(run_flags.flags_of(launch("ios", "llama.cpp", 80, device=device)[0]), [])


class HeatAtTheStart(unittest.TestCase):
    """phone_hot_start: the number stays and the order goes, on the GPU (render_leaderboard._blocked) as on the CPU (_phone_cpu_unlike)."""

    @patch.object(board, "_conditions", lambda path: {})      # a lead past any such difference: test_same_state.py
    def test_an_iphone_that_did_not_start_nominal_has_no_order(self):
        cool, other = number("ios", launch("ios", "mlx-swift", 160)), number("ios", launch("ios", "llama.cpp", 100))
        self.assertEqual(board.order("ios", LONG, cool, other), (0, board.SAME_BITS))
        for heat in ("fair", "serious", "critical"):
            warm = number("ios", launch("ios", "mlx-swift", 160, initialThermalState=heat))
            self.assertIsNotNone(warm[1]["warm"])
            for metric in board.SPEEDS:
                self.assertIsNone(board.order("ios", LONG, warm, other, metric), (heat, metric))
                self.assertIsNone(board.order("ios", LONG, other, warm, metric), (heat, metric))
            self.assertIn(f"a launch did not start at the heat state nominal ({heat})", board.not_ranked("ios", LONG, warm, other))
            on_cpu = [number("ios", launch("ios", arm, rate, initialThermalState=state)) for arm, rate, state in (("litert-lm-cpu", 50, heat), ("llama.cpp-cpu", 30, "nominal"))]
            self.assertIsNone(board.order("ios", LONG, *on_cpu))
            self.assertIn(f"heat at the start: {heat}", board.unlike_marks("ios", LONG, dict(enumerate(on_cpu)))[0])

    def test_one_hot_launch_of_two_is_enough(self):
        two = number("ios", launch("ios", "mlx-swift", 160), launch("ios", "mlx-swift", 160, 20, initialThermalState="serious"))
        self.assertIsNone(board.order("ios", LONG, two, number("ios", launch("ios", "llama.cpp", 100, 10))))

    def test_heat_that_comes_during_the_launch_is_the_engines_own_work(self):
        other = number("ios", launch("ios", "llama.cpp", 100))
        for heat, notes in (("fair", []), ("serious", ["MLX: heat at the end: serious"]), ("critical", ["MLX: heat at the end: critical"])):
            during = number("ios", launch("ios", "mlx-swift", 160, peakThermalState=heat, finalThermalState=heat))
            self.assertEqual(board.order("ios", LONG, during, other), (0, board.SAME_BITS))
            self.assertEqual([n for n in board.order_notes("ios", LONG, during, other, "decode_tps") if "heat" in n], notes)

    def test_a_counted_run_that_begins_hot_has_no_order(self):
        """The launch began cool. Its second pass alone began hot."""
        passes = launch("ios", "mlx-swift", 160)
        passes[1]["metrics"]["initialThermalState"] = "serious"
        for one, other in ((number("ios", passes), number("ios", launch("ios", "llama.cpp", 100))),):
            self.assertIsNone(board.order("ios", LONG, one, other))
            self.assertIn("the phone was already hot when a counted run began (serious)", board.not_ranked("ios", LONG, one, other))

    def test_only_an_iphone(self):
        warm = number("mac", launch("mac", "mlx-swift", 160, initialThermalState="fair"))
        self.assertEqual(board.order("mac", LONG, warm, number("mac", launch("mac", "llama.cpp", 100))), (0, board.SAME_BITS))


class BatteryAtTheStart(unittest.TestCase):
    """An iPhone's run that started low on battery: the number stays and says it, the order goes, on every place."""

    def on(self, arm, rate, level, fell=0.0, **device):
        return number("ios", launch("ios", arm, rate, device={"batteryLevel": level, "batteryState": "unplugged", **device}, batteryDeltaPercent=fell))

    @patch.object(board, "_conditions", lambda path: {})      # a lead past any such difference: test_same_state.py
    def test_a_run_that_started_low_has_no_order(self):
        for arm, other in (("litert-lm", "llama.cpp"), ("litert-lm-cpu", "llama.cpp-cpu")):
            low, full = self.on(arm, 130, 0.06), self.on(other, 60, 1.0)
            self.assertEqual((low[1]["warm"], low[1]["n"]), (130.2, 4))
            for metric in board.SPEEDS:
                self.assertIsNone(board.order("ios", LONG, low, full, metric))
                self.assertIsNone(board.order("ios", LONG, full, low, metric))
            self.assertIn("battery at the start: 6 %", board.unlike_marks("ios", LONG, {0: low, 1: full})[0])
        self.assertEqual(board.order("ios", LONG, self.on("litert-lm", 130, 0.2), self.on("llama.cpp", 60, 1.0)), (0, board.SAME_BITS))

    def test_the_start_is_the_end_and_what_it_lost(self):
        for level, fell, flags in ((0.15, 5.0000005, []), (0.15, 0.0, ["battery-low-at-start-15"]), (0.1, 5.0, ["battery-low-at-start-15"]),
                                   (0.2, 0.0, []), (0.01, None, ["battery-low-at-start-1"]), (-1, 0.0, []), (None, None, [])):
            with self.subTest(level=level, fell=fell):
                record = launch("ios", "mlx-swift", 80, device={"batteryLevel": level}, batteryDeltaPercent=fell)[0]
                self.assertEqual(run_flags.flags_of(record), flags)

    def test_only_an_iphone(self):
        self.assertEqual(run_flags.flags_of(launch("mac", "mlx-swift", 80, device={"batteryLevel": 0.05})[0]), [])


class TokensDrawnAtRandom(unittest.TestCase):
    """Tokens drawn at random: the number stays and says it, the order goes."""

    def on(self, plat, arm, rate, temperature):
        records = launch(plat, arm, rate)
        for record in records:
            record["parameters"] = {"maxTokens": 256, "topP": 1} | ({} if temperature is None else {"temperature": temperature})
        return number(plat, records)

    def test_a_sampled_run_has_no_order(self):
        for plat in ("mac", "ios"):
            drawn, other = self.on(plat, "mlx-swift", 130, 0.8), self.on(plat, "llama.cpp", 60, 0)
            self.assertEqual((round(drawn[1]["warm"], 1), drawn[1]["n"], drawn[1]["sampled"]), (129.7, 4, ["0.8"]))
            for metric in board.SPEEDS:
                self.assertIsNone(board.order(plat, LONG, drawn, other, metric))
                self.assertIsNone(board.order(plat, LONG, other, drawn, metric))
            marks = board.unlike_marks(plat, LONG, {0: drawn, 1: other})
            self.assertIn("tokens drawn at temperature 0.8", marks[0])
            self.assertNotIn("temperature", marks.get(1, ""))
            self.assertIsNone(board.order(plat, LONG, drawn, self.on(plat, "llama.cpp", 60, 0.8)))

    def test_the_endurance_chat_draws_its_tokens_in_every_run(self):
        record = {**launch("mac", "litert-lm", 80)[0], "parameters": {"temperature": 0.7}}
        self.assertEqual(run_flags.flags_of(record), ["sampled-at-temperature-0.7"])
        self.assertEqual(run_flags.flags_of({**record, "task": "endurance-chat-30m"}), [])

    def test_zero_and_a_runner_that_says_nothing_are_alike(self):
        for temperature in (0, 0.0, None):
            self.assertEqual(run_flags.flags_of({**launch("mac", "mlx-swift", 80)[0], "parameters": {"temperature": temperature}}), [])
            self.assertEqual(board.order("mac", LONG, self.on("mac", "mlx-swift", 130, temperature), self.on("mac", "llama.cpp", 60, 0)), (0, board.SAME_BITS))


class OtherPrograms(unittest.TestCase):
    """mac_busy_recorded: from half a core on beside a CPU row, from one core on beside a GPU or NPU row. The rule for the order is
    held_back's (test_same_state.py); here is what a Mac record says and what stands at the number."""

    def setUp(self):
        """What a Mac's processor row is worth without the load of the whole machine is asked in test_same_state.py; here that rule is off."""
        off = patch.object(board, "LOAD_SINCE", "9999")
        off.start()
        self.addCleanup(off.stop)

    @patch.object(board, "_beside_costs", lambda path: [])      # what they are known to cost: test_same_state.py
    def test_from_half_a_core_on_a_cpu_row_and_one_core_on_the_others(self):
        for arm, busy, mark in (("litert-lm-cpu", ["a:49%"], ""), ("litert-lm-cpu", ["a:50%"], MARK.format("0.5")), ("executorch-xnnpack", ["a:25%", "b:25%"], MARK.format("0.5")),
                                ("llama.cpp-cpu", ["a:130%"], MARK.format("1.3")), ("llama.cpp-cpu", ["a:130%", "b:90%"], MARK.format("2.2")),
                                ("litert-lm", ["a:99%"], ""), ("litert-lm", ["a:60%", "b:40%"], LEADS.format("1.0", 10)), ("core-ai-ane", ["a:99%"], ""),
                                ("mlx-swift", ["a:200%"], LEADS.format("2.0", 16)), ("core-ai-ane", ["Final Cut Pro:920%"], MARK.format("9.2")), ("mlx-swift", [], "")):
            with self.subTest(arm=arm, busy=busy):
                one = number("mac", launch("mac", arm, 100, conditions={"busyOthers": busy}))
                self.assertEqual(board.beside_mark("mac", *one), mark)
                self.assertEqual((round(one[1]["warm"], 1), one[1]["n"]), (99.8 if arm == "mlx-swift" else 100.2, 4))     # the number stays; MLX: one token less over the same time (prompt_clock.one_clock)

    def test_the_mark_says_what_the_order_does(self):
        """Beside more than four cores the busy side is never the slower one, whichever speed is asked, and may be the faster one."""
        def two(quiet, busy):
            return (number("mac", launch("mac", "llama.cpp", quiet)), number("mac", launch("mac", "mlx-swift", busy, conditions={"busyOthers": ["Final Cut Pro:920%"]})))
        for metric in board.SPEEDS:
            self.assertIsNone(board.order("mac", LONG, *two(160, 100), metric))
        for metric in ("decode_tps", "prefill_tps"):      # the first token has two clocks here, so no order either way
            self.assertEqual(board.order("mac", LONG, *two(100, 160), metric), (1, board.SAME_BITS))
        self.assertIn("other programs ran beside mlx-swift; it was faster all the same", board.order_words("mac", LONG, *two(100, 160)))
        # the words stand at the busy number (beside_mark), not a second time in the mark that compares
        self.assertEqual(board.unlike_marks("mac", LONG, dict(enumerate(two(160, 100)))), {0: "", 1: ""})
        self.assertIn("⚠ other programs ran beside a launch", board.MARK_LEGEND)
        self.assertIn(f"a lead of more than {board.BESIDE_APART} %", board.MARK_LEGEND)

    def test_an_iphone_that_names_them_is_read_the_same_way(self):
        """The app does not write the field yet."""
        self.assertEqual(board.beside_mark("ios", *number("ios", launch("ios", "llama.cpp", 80, conditions={"busyOthers": ["a:140%"]}))), MARK.format("1.4"))

    def test_not_recorded_is_not_read_as_busy_or_quiet(self):
        for busy in (None, "Final Cut Pro:920%", [None], ["no number"]):
            one = number("mac", launch("mac", "llama.cpp", 100, conditions={"busyOthers": busy}))
            self.assertEqual((board.beside_mark("mac", *one), board.held_back("mac", LONG, one, "decode_tps")), ("", []))

    def test_another_program_on_the_gpu_of_a_mac_takes_every_order(self):
        """Its share of the launch decides, not the lead. A record that does not say it, and a number of the processor, keep their order."""
        def pair(share, arm="llama.cpp", part="launch", ours=100, speed=200):
            host = {} if share is None else {"hostGpu": {"launch": {"othersGpuPercent": 0.1}, part: {"othersGpuSeconds": share / 5, "othersGpuPercent": share}}}
            return number("mac", launch("mac", arm, speed, conditions={"busyOthers": [], **host})), number("mac", launch("mac", "litert-lm-cpu" if arm.endswith("cpu") else "mlx-swift", ours))
        line, words = board.BESIDE_GPU_PCT, "no order: " + board.GPU_SHARED
        for share, arm, part, says in ((line, "llama.cpp", "launch", True), (60, "llama.cpp", "launch", True), (12, "llama.cpp", "pass", True), (line - .01, "llama.cpp", "launch", False),
                                       (0.19, "llama.cpp", "launch", False), (0, "llama.cpp", "launch", False), (None, "llama.cpp", "launch", False), (60, "llama.cpp-cpu", "launch", False)):
            for speed in (200, 50):         # the disturbed side ahead, and behind
                one, other = pair(share, arm, part, speed=speed)
                with self.subTest(share=share, arm=arm, part=part, speed=speed):
                    self.assertEqual([board.order_words("mac", LONG, *x).startswith(words) for x in ((one, other), (other, one))], [says] * 2)
                    self.assertEqual((words[10:] in board.beside_mark("mac", *one), bool([n for n in board.row_notes("mac", LONG, one) if words[10:].lower() in n.lower()])), (says, says))
                    self.assertEqual(board.beside_mark("mac", *other), "")
        self.assertEqual(board.gpu_shared("mac", *pair(14.6)[0]), "another program used the GPU beside a launch (15 % of the time)")

    def test_the_dashboard_says_it_where_the_number_stands_alone(self):
        cell = {"status": "measured", "decode_tps": 50.0, "regime": "warm", "platform": "mac", "state_mark": MARK.format("9.2"), "spread_pct": 0,
                "bw_util_pct": None, "stale": False, "arm": "llama.cpp", "engine": "b13368", "run_ended": ""}
        self.assertEqual(render_dashboard.grid_text(cell), f"50.0 {MARK.format('9.2')}")


class Provider(unittest.TestCase):
    """ort_webgpu_on_cpu: ONNX Runtime GenAI names the provider that ran the model."""

    def test_the_webgpu_row_on_the_processor_has_no_number(self):
        _, a = number("mac", launch("mac", "onnxruntime-genai-webgpu", 69, conditions={"executionProvider": "CPUExecutionProvider"}))
        self.assertEqual((a["warm"], a["backend_off_n"]), (None, 4))
        for arm, provider in (("onnxruntime-genai-webgpu", "WebGpuExecutionProvider"), ("onnxruntime-genai-cpu", "CPUExecutionProvider"),
                              ("onnxruntime-genai-webgpu", None)):
            self.assertEqual(run_flags.flags_of(launch("mac", arm, 69, conditions={"executionProvider": provider})[0]), [])


if __name__ == "__main__":
    unittest.main()
