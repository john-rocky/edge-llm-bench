"""The colour claims over measured ranges and separate measured alternatives."""
import itertools
from fractions import Fraction
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import colour_evidence as evidence
import row_colours


KEYS = "ABC"
SPEED = "decode_tps"
TIME = "ttft_ms"


def displayed(numbers, metric=SPEED, width=5):
    values = dict(zip(KEYS, map(Fraction, numbers)))
    got = row_colours._sure_colours(list(values), values, {}, metric, Fraction(width))
    return {k: v for k, v in got.items() if v}


def effect(low, high=None, *, target=()):
    return evidence.Effect("test measurement", Fraction(low), Fraction(low if high is None else high),
                           "it moves", "a new run", "trial", high is None, target)


def keep(numbers, changes, metric=SPEED, width=5):
    values = dict(zip(KEYS, map(Fraction, numbers)))
    return evidence.surviving(displayed(numbers, metric, width), values, changes, metric, width)


class ColourEvidence(unittest.TestCase):
    def test_a_session_that_does_not_count_gives_no_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "device-runs.csv")
            path.write_text("platform,device,task,source,source_record,session_rejected\n"
                            "mac,Mac16,short-chat,results/raw/a/1.json,1,\nmac,Mac16,short-chat,results/raw/b/1.json,2,not checked yet\n", encoding="utf-8")
            for groups in (evidence._trial_rows(path), evidence._pair_index(path)[1]):
                self.assertEqual([r["source_record"] for rows in groups.values() for r in rows], ["1"])

    def test_a_difference_needs_a_green_in_that_pair(self):
        # Only B and C differ in the records we ask about. B drew at random, as did A.
        line = {k: (k, {"sampler": k != "C"}) for k in KEYS}
        def between(one, other):
            return {one[0], other[0]} == {"B", "C"}
        def unlike(plat, task, one, other, metric):
            return [(w, "one", "other") for w in reasons] if between(one, other) else []
        reasons = ["not the same context length", "not timed in the same state", "not the same wording",
                   "the prompt had not the same number of tokens", "the first token was not timed by the same clock"]
        def doubts(green, effects=None):
            return list(evidence.pair_doubts(row_colours.board, "mac", "short-chat", line, SPEED, effects or {}, green))
        with patch.multiple(row_colours.board, unlike=unlike, _warmer_by=lambda p, a, b: between(a, b),
                            _heat_effect=lambda p, a, b: None if between(a, b) else 1,
                            _hidden_tag_ms=lambda p, t, a, b, m: between(a, b),
                            prompt_allowance=lambda p, t, a, b, m: between(a, b)):
            draw = "Tokens were drawn at random and the cost for this number is unknown"
            self.assertEqual(doubts(set()), [])
            self.assertEqual(doubts({"A"}), [("A", draw)])
            expected = reasons + ["The runs started warmer here and the cost for this number is unknown",
                                  "The runs did not take turns and the cost of heat for this number is unknown",
                                  "The first text may follow an unrecorded token", "A repeated token stood in for text"]
            for green in ({"B"}, {"C"}, {"A", "B"}):
                notes = doubts(green)
                self.assertCountEqual([w for k, w in notes if k == "B"], [*expected, draw])
                self.assertCountEqual([w for k, w in notes if k == "C"], expected)
            self.assertNotIn(("B", draw), doubts({"C"}, {"B": [effect(105)._replace(kind="draw")]}))

    def test_examples(self):
        for label, numbers, changes, kept in (
            ("A", (110, 100), {"B": [effect(105)]}, {"A": "best"}),
            ("B", (110, 100), {"B": [effect(100, 112)]}, {"A": "best"}),
            ("C", (120, 100, 90), {"C": [effect(90, 106)]}, {"A": "best"}),
            ("D down", (100, 100, 100), {"C": [effect(90, 100)]}, {"A": "best", "B": "best"}),
            ("D up", (100, 100, 100), {"C": [effect(100, 110)]}, {"C": "best"}),
            ("D both", (100, 100, 100), {"C": [effect(90, 110)]}, {}),
            ("E", (110, 100), {"A": [effect(107, 110)], "B": [effect(100, 103)]}, {"A": "best"}),
            ("F", (110, 100, 100), {"B": [effect(100, 110)]}, {"A": "best"}),
            ("G", (115, 110, 100), {"B": [effect(99, 110)]}, {"A": "best"}),
        ):
            with self.subTest(example=label):
                self.assertEqual(keep(numbers, changes), kept)
        self.assertEqual(keep((110, 100, 100), {"B": [effect(110)]}), {"A": "best"})
        self.assertEqual(keep((400, 400, 398), {"A": [effect(400, 440)]}, TIME), {"B": "best", "C": "best"})

    def test_only_a_moving_green_changes_the_marks(self):
        for case, numbers, changes, expected in (
            ("ordinary numbers move", (130, 100, 90), {"C": [effect(90, 103)]}, {"A": "best"}),
            ("green moves", (130, 100, 90), {"C": [effect(90, 140)]}, {}),
            ("all within the width", (104, 102, 100), {"C": [effect(100, 105)]}, dict.fromkeys(KEYS, "best")),
        ):
            with self.subTest(case=case):
                self.assertEqual(keep(numbers, changes), expected)

    def test_two_values_in_the_same_state_move_together(self):
        warm = "state", "after a full pass"
        self.assertEqual(keep((110, 100), {"A": [effect(99, target=warm)], "B": [effect(90, target=warm)]}),
                         {"A": "best"})
        self.assertEqual(keep((110, 100), {"A": [effect(107, target=warm)], "B": [effect(103, target=warm)]}),
                         {"A": "best"})

    def test_one_sided_fault_and_independent_corrections(self):
        self.assertEqual(keep((100, 100), {"A": [effect(100, 110)]}), {"A": "best"})
        self.assertEqual(keep((100, 100), {"A": [effect(90, 100)]}), {"B": "best"})
        self.assertEqual(keep((100, 100), {"A": [effect(90, 100)]}, TIME), {"A": "best"})
        self.assertEqual(keep((100, 100), {"A": [effect(100, 110)]}, TIME), {"B": "best"})
        self.assertEqual(keep((111, 100), {"B": [effect(100, 103), effect(100, 104)]}), {"A": "best"})

    def test_exact_rule_matches_present_colours_at_every_attainable_value(self):
        points = list(map(Fraction, (80, 90, 100, 105, 110, 120)))
        domains = list(itertools.combinations_with_replacement(points, 2)) + [(points[0], points[3], points[5]), (points[1], points[4], points[5])]
        for metric, width in itertools.product((SPEED, TIME), (5, 10, 20)):
            point_marks = {point: displayed(point, metric, width) for point in itertools.product(points, repeat=3)}
            for row in itertools.product(domains, repeat=3):
                base = point_marks[tuple(piece[0] for piece in row)]
                expected = dict(base)
                for point in itertools.product(*row):
                    expected = {k: v for k, v in expected.items() if point_marks[point].get(k) == v}
                support = {k: tuple((v, v) for v in piece) for k, piece in zip(KEYS, row)}
                got = evidence.possible_colours(base, support, metric, width)
                if got != expected:
                    self.fail((row, metric, width, expected, got))

    def test_one_whole_task_selects_the_build(self):
        board = row_colours.board
        main = {"prompt_tokens": 1024, "gen_tokens": 256, "prefill": 500, "cold_median": 100, "ttft": 2000, "engine": "b13368"}
        other = dict(main, prefill=1000, cold_median=45, ttft=1000)
        line = {"llama.cpp": ("llama.cpp", main), "llama.cpp (general build)": ("llama.cpp", other)}
        with patch.object(board, "_reads_warm", return_value=False), patch.object(board, "_not_public", return_value=""), patch.object(board, "_older", return_value=""):
            self.assertEqual(set(row_colours.colour_forms("android", "short-chat", line)), {"llama.cpp (general build)"})
            other["cold_median"] = 100
            self.assertEqual(set(row_colours.colour_forms("android", "short-chat", line)), {"llama.cpp"})
            self.assertEqual(set(row_colours.colour_forms("android", "short-chat", line, {"llama.cpp (general build)"})), {"llama.cpp (general build)"})
            main.update(prefill=None, cold_median=None, ttft=None)
            self.assertEqual(set(row_colours.colour_forms("android", "short-chat", line)), {"llama.cpp (general build)"})

    def test_clock_ends_already_measure_the_printed_quantity(self):
        board = row_colours.board
        point = {"prompt_ends": ((90, None), (110, None), (120, None)),
                 "ttft_ends": ((110, None), (90, None))}
        for metric in ("prefill_tps", TIME):
            with self.subTest(metric=metric):
                ends = evidence._clock_range(board, point, metric, Fraction(100), Fraction(120))
                self.assertEqual(ends, (90, 120))

    def test_open_clock_can_take_green_away_or_leave_it(self):
        board = row_colours.board
        open_time = evidence._clock_range(board, {"ttft_open": (90, None)}, TIME, Fraction(100), Fraction(100))
        self.assertEqual(open_time, (90, float("inf")))
        timing = evidence.Effect("clock ends", *open_time, "", "a run that times the first word", "")
        self.assertEqual(keep((100, 120), {"A": [timing]}, TIME), {})
        self.assertEqual(keep((100, 80), {"A": [timing]}, TIME), {"B": "best"})
        source, witness_effect, witness = evidence.loss_witness(
            "A", dict(A=Fraction(100), B=Fraction(120)), {"A": [timing]}, TIME, 5)
        self.assertEqual((source, witness_effect), ("A", timing))
        self.assertGreater(witness["A"], 126)
        self.assertIn("Time the first word.",
                      evidence.loss_note("A", source, TIME, 0, witness["A"], timing)[0])
        rate = evidence._project_first_token(timing, 9)
        self.assertEqual((rate.low, rate.high), (0, 100))
        self.assertEqual(keep((100, 80), {"A": [rate]}, "prefill_tps"), {})

    def test_swift_release_trial_has_no_summary_witness(self):
        board = row_colours.board
        candidate = next(x for x in board.fastest_forms.table() if x["id"] == "ios-gpu-mlx-3.31")
        shown = dict(place=("ios", "GPU", "mlx-swift"), task="long-context-1024-gen256", runtime="mlx-swift")
        point = dict(device="iPhone19,2", engine="ca661dc6885f8603e911746838b60d312439a368",
                     model_id="mlx-community/Qwen3-1.7B-4bit", model_file="", warm_state=board.FULL_PASS)
        self.assertIsNone(evidence._form_gain(board, candidate, shown, point, SPEED, 1.089, False))

    def test_a_form_measured_with_another_file_is_kept_apart_from_what_these_files_showed(self):
        form = evidence.Effect(evidence.ANOTHER_FILE, Fraction(200), Fraction(200), "form", "", "", True, (), True)
        self.assertEqual(evidence._project_first_token(form, 100).kind, evidence.ANOTHER_FILE)
        self.assertNotIn(evidence.ANOTHER_FILE, evidence.BUILD_KINDS)

    def test_form_trial_requires_content_machine_and_baseline_release(self):
        candidate = {"id": "android-gpu-llama.cpp-on-chip"}
        point = dict(evidence._GMEM_FILES[0], device="SM-S942Q")
        shown = {"engine_version": "b13642-snapdragon", "model": "Gemma 4 E2B",
                 "task": "native-benchmark-1024x256"}
        board = row_colours.board
        gain = Fraction(11, 10)
        runs = [dict(model=shown["model"], task=shown["task"], setting=k, reply_tok_s=v)
                for k, v in (("P", "100"), ("G", "110"))]
        with patch.object(evidence, "_launches", return_value=runs):
            self.assertEqual(evidence._form_gain(board, candidate, shown, point, SPEED, gain, False)[0], gain)
            for wrong in (dict(point, model_sha256="different"), dict(point, device="another phone")):
                self.assertIsNone(evidence._form_gain(board, candidate, shown, wrong, SPEED, gain, False))
            for wrong in (dict(shown, engine_version="b11469-snapdragon"), dict(shown, task="short-chat")):
                self.assertIsNone(evidence._form_gain(board, candidate, wrong, point, SPEED, gain, False))
        self.assertTrue(evidence._same_content(point, dict(point, model_sha256="")))
        self.assertFalse(evidence._same_content(point, dict(point, model_sha256="", model_file="other.gguf")))

    def test_state_pair_excludes_caps_on_either_pass_and_other_files_or_releases(self):
        board = row_colours.board
        cold = {"model_id": "owner/model", "model_file": "file", "model_sha256": "aa",
                "engine_version": "b13642", "pass_state": board.FIRST_PASS}
        warm = dict(cold, pass_state=board.FULL_PASS)

        def eligible(candidate, base):
            return evidence._same_except(board, candidate, base, evidence._conditions(board, candidate), "state")

        with patch.object(board, "_counts", return_value=True):
            self.assertTrue(eligible(warm, cold))
            self.assertFalse(eligible(dict(warm, cpu_capped="true"), cold))
            self.assertFalse(eligible(warm, dict(cold, run_flags="cpu-capped-at-start")))
            self.assertFalse(eligible(dict(warm, model_sha256="bb"), cold))
            self.assertFalse(eligible(dict(warm, engine_version="b11469"), cold))

    def test_over_budget_reply_cannot_supply_a_clock_range(self):
        board = row_colours.board
        point = {"reply_bounds": (47, 254), "gen_tokens_most": 492}
        self.assertIsNone(evidence._reply_clock_range(board, "short-chat", point, Fraction(46)))
        self.assertEqual(evidence._reply_clock_range(board, "short-chat", dict(point, gen_tokens_most=128), Fraction(46)),
                         (46, 254))
        self.assertTrue(evidence._within_reply_budget(board, "native-benchmark-1024x256", 256))
        self.assertFalse(evidence._within_reply_budget(board, "native-benchmark-1024x256", 257))

    def test_note_uses_the_value_that_turns_the_comparison(self):
        values = dict(A=Fraction(106), B=Fraction(98), C=Fraction(90))
        moving = effect(90, 112)
        source, witness_effect, witness = evidence.loss_witness("A", values, {"C": [moving]}, SPEED, 5)
        self.assertEqual((source, witness_effect, witness), ("C", moving, dict(values, C=Fraction(112))))
        self.assertEqual(displayed(witness.values()), {"C": "best"})

    def test_first_token_and_prompt_speed_are_the_same_reading(self):
        same_context = ("context", "672")
        first = effect(20, 40, target=same_context)
        prompt = evidence._project_first_token(first, 20)
        self.assertEqual((prompt.low, prompt.high, prompt.condition, prompt.records),
                         (500, 1000, same_context, first.records))
        self.assertEqual(keep((600, 500), {"B": [prompt]}, "prefill_tps", 25), {"B": "best"})

    def test_two_setup_clocks_use_warm_medians_of_the_same_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "console.txt"
            lines = []
            for launch in (((10, 40), (36, 90), (27, 70), (33, 75)),
                           ((20, 30), (39, 200), (30, 80), (27, 60))):
                for i, (engine, wall) in enumerate(launch, 1):
                    lines.extend((f"YARDSTICK_NOTE ortgenai_run generator_ms=9 engine_ttft_ms={engine}",
                                  f"YARDSTICK_RUN_OK run={i} cold={int(i == 1)} ttft_ms={wall}"))
            log.write_text("\n".join(lines))
            # The warm engine medians are 33 and 30; the wall medians are 75 and 80.
            self.assertEqual(evidence._setup_limits(log, "warm"), (Fraction("31.5"), Fraction("77.5")))
            self.assertEqual(evidence._setup_limits(log, "cold"), (15, 35))

    def test_cache_clock_uses_each_pass_engine_and_wall_times(self):
        measurements = ((400, 55), (500, 48), (450, 52))
        records = [(f"raw/pass{i}.json", "") for i in range(len(measurements))]
        rows = [dict(source=source, source_record=key, runtime="llama.cpp", platform="ios",
                     ttft_clock="call to first text", ttft_ms=wall, prompt_tokens=20, prefill_tps=speed)
                for (source, key), (speed, wall) in zip(records, measurements)]
        family = ("same-during-the-launch",)
        index = {key: family for key in records}, {family: rows}
        with patch.object(evidence, "_pair_index", return_value=index):
            bounds, _ = evidence._cache_clock_limits(row_colours.board, {"launch_records": {TIME: [records]}})
        self.assertEqual(bounds, [Fraction(400, 9), 52])

    def test_combination_only_note_names_the_largest_change(self):
        shown = dict(A=Fraction(110), B=Fraction(100))
        changes = {"A": [effect(103)], "B": [effect(109)]}
        source, _, witness = evidence.loss_witness("A", shown, changes, SPEED, 5)
        self.assertEqual((source, witness), ("B", {"A": 103, "B": 109}))
        self.assertEqual(displayed((103, 100)).get("A"), "best")
        self.assertEqual(displayed((110, 109)).get("A"), "best")
        self.assertNotEqual(displayed(witness.values()).get("A"), "best")

    def test_between_runs_reads_the_estimate_as_reported(self):
        board = row_colours.board
        trial = {"ttft_ms": "50", "ttft_how": "estimate", "ttft_engine_ms": "90",
                 "ttft_most_ms": "75", "first_step_max_ms": "25"}
        self.assertEqual(evidence._read_pass(board, trial, TIME), 75)
        self.assertEqual(evidence._read_pass(board, dict(trial, ttft_how="timed"), TIME), 50)

    def test_rounded_end_and_printed_value_use_the_same_width(self):
        # 105.49 would beat 100. The page shows 105, exactly on the 5% boundary.
        changes = {"B": [effect(100, Fraction("105.49"))]}
        self.assertEqual(keep((100, 100), changes), {"B": "best"})
        self.assertEqual(keep((100, 100), evidence.rounded_effects(changes, 0)),
                         {"A": "best", "B": "best"})

    def test_bound_expires_with_a_new_set_of_runs(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(row_colours.board, "_form_model", return_value="Qwen 3 0.6B"):
            bounds = Path(folder) / "bounds.tsv"
            model = row_colours.board.fastest_forms.one_model("Qwen 3 0.6B")
            bounds.write_text(
                "machine\tprocessor\tmodel\ttask\tnumber\tcolumn\trelease\tset of runs\tlow ratio\thigh ratio\tkind\teffect\twhy\tsettle with\trecords\n"
                f"phone\tCPU\t{model}\tshort-chat\tdecode_tps\tllama.cpp\tb1\told session\t1\t1.2\tinterval\ttrial\ta reason\ta new run\ta folder\n",
                encoding="utf-8")
            point = {"device": "phone", "engine": "b1", "campaign": "old session"}
            with patch.object(evidence, "BOUNDS_TSV", bounds):
                args = row_colours.board, "android", "short-chat", "CPU", "llama.cpp"
                self.assertEqual([e.high for e in evidence._stored_bounds(*args, point, SPEED, Fraction(100))], [120])
                self.assertEqual(list(evidence._stored_bounds(*args, dict(point, campaign="new session"), SPEED, Fraction(100))), [])


if __name__ == "__main__":
    unittest.main()
