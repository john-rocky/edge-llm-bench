"""The words beside a number, and all public records."""
import csv
import json
import re
import sys
import unittest
from collections import Counter, defaultdict
from itertools import chain
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests.support import OF_THE_DAY, OUT, PUBLIC, LISTS, read as reader, rows_of_the_day
from next.read import asides
RAW = PUBLIC / "results/raw"
import render_leaderboard as board

REFUSED = "set refused by its own check"
HELD = "phone held back from the start"
LIST = LISTS / "asides.jsonl"
NAMES = [json.loads(line)["id"] for line in LIST.read_text().splitlines()]
LABELS = NAMES + [REFUSED, "cooled", "prompt"]


def row(**fields):
    return dict(dict(source="set/a.json", campaign="set", timestamp="2026-01-01T00:00:00Z",
                     platform="android", device="fixture", model_id="org/example", model_file="weights",
                     task="short-chat", runtime="llama.cpp", engine_version="b1", pass_state=board.FIRST_PASS,
                     cold_run="True", decode_tps="100", harness_stamp="app"), **fields)


def tags(entry):
    return set(entry.get("asides", ())) | set(entry.get("conditions", ()))


def annotate(*rows):
    return asides.of_records(RAW, rows)


class Examples(unittest.TestCase):
    def pair(self, name, positive, **change):
        self.assertIn(name, tags(annotate(positive).get("set/a", {})))
        self.assertNotIn(name, tags(annotate(dict(positive, **change)).get("set/a", {})))

    def test_clock_ceiling(self):
        r = row(cpu_capped="true", cpu_cap_start_drop_pct="0", cpu_cap_drop_pct="15.1")
        self.pair("clock ceiling fell", r, cpu_cap_drop_pct="15")
        self.assertFalse(annotate(dict(r, first_ever="True")))
        self.assertFalse(annotate(dict(r, runtime="llama.cpp-gpu")))

    def test_start_cap(self):
        r = row(cpu_capped="true", cpu_cap_start_drop_pct="16", cpu_cap_drop_pct="16")
        self.pair(HELD, r, cpu_cap_drop_pct="15")
        self.assertEqual(annotate(r)["set/a"]["asides"], [HELD])
        self.assertFalse(annotate(dict(r, backend_registered="false")))
        self.assertFalse(annotate(dict(r, text_check="FAIL")))
        self.assertEqual(tags(annotate(dict(r, cpu_cap_drop_pct="32"))["set/a"]),
                         {HELD, "clock ceiling fell"})

    def test_older(self):
        name = "older way of measuring"
        r = row(platform="mac", runtime="litert-lm", pass_state="", cold_run="False")
        self.pair(name, r, pass_state=board.FULL_PASS)
        self.pair(name, dict(r, task="native-benchmark-20x128"),
                  harness_stamp="app" + board.prompt_clock.ONE_ENGINE)
        mlx = dict(r, runtime="mlx-swift", task="native-benchmark-20x128")
        self.pair(name, mlx, harness_stamp="app" + board.MLX_STEP)
        model, option = next(iter(board.MLX_VARIABLE.items()))
        self.pair(name + " the reply", dict(r, runtime="mlx-lm", model_id=model), harness_stamp="app" + option)

    def test_comparison(self):
        self.pair("comparison set", row(campaign="day-dashboard-v1-test-repeat-android"),
                  campaign="day-dashboard-v1-test-android")
        self.assertFalse(annotate(row(campaign="day-dashboard-v1-test-repeat-android", form=1)))

    def test_trial(self):
        self.pair("trial setting", row(runtime="litert-lm", harness_stamp="app+litert-top1"),
                  harness_stamp="app+litert-file-sampler")
        self.pair("trial setting", row(runtime="mlx-swift", platform="mac", cold_run="False",
                                      harness_stamp="app+mlx-step-64"), harness_stamp="app" + board.MLX_STEP)

    def test_a_library_for_the_cpu_that_somebody_chose(self):
        """By default LiteRT-LM takes the one that fits the model file."""
        for switch in ("on", "off"):
            self.pair("trial setting", row(runtime="litert-lm-cpu", run_settings=f"threads=4; ynnpack={switch}"), run_settings="threads=4")
        for text in ("ynnpack=off", "ynnpack=on;threads=4", "threads=4;  YNNPACK = Off ;", "sampler=engine-default; ynnpack=on"):
            with self.subTest(text=text):
                self.pair("trial setting", row(runtime="litert-lm-cpu-ynnpack", run_settings=text), run_settings="ynnpack=default")
                self.assertFalse(annotate(row(runtime="llama.cpp", run_settings=text)))
        for text in ("ynnpack=default", "ynnpack=auto", "ynnpack=offline", "not ynnpack=on", ""):
            self.assertFalse(annotate(row(runtime="litert-lm-cpu", run_settings=text)))

    def test_build(self):
        r = row(platform="windows", runtime="litert-lm-cpu")
        self.pair("not the published package", r, harness_stamp="app+package")
        self.assertFalse(annotate(dict(r, runtime="llama.cpp")))

    def test_cache(self):
        r = row(platform="windows", runtime="litert-lm-cpu", harness_stamp="app+package")
        self.pair("cache switched off", r, run_settings="CPU weight cache=loaded")

    def test_prompt(self):
        fill = row(runtime="litert-lm", task="native-benchmark-20x128", model_id="org/example-moe")
        text = dict(fill, campaign="other", source="other/b.json", harness_stamp="app+text-prompt")
        self.assertEqual(annotate(fill)["set/a"], {"asides": ["one repeated token"], "conditions": {}})
        self.assertFalse(annotate(text))
        self.assertEqual(annotate(fill, text), {"set/a": {"asides": ["filled prompt", "one repeated token"], "conditions": {}}})
        self.assertEqual(annotate(dict(text, device="another"), fill), annotate(fill))
        self.assertFalse(annotate(dict(fill, task="short-chat")))
        self.assertFalse(annotate(dict(fill, model_id="org/example")))
        # Any other model keeps the usual rules: only of one set with both prompts the text stands.
        plain, read = dict(fill, model_id="org/example"), dict(text, model_id="org/example")
        self.assertFalse(annotate(plain, read))
        self.assertEqual(annotate(plain, dict(read, campaign=plain["campaign"])), {"set/a": {"asides": ["filled prompt"], "conditions": {}}})

    def test_cooled(self):
        r = row(run_flags=board.run_flags.COOLED)
        self.assertEqual(annotate(r)["set/a"]["conditions"], {"cooled": True})
        self.assertFalse(annotate(dict(r, run_flags="")))

    def test_reply(self):
        self.pair("reply speed fell", row(run_flags="reply-fell-8"), run_flags="")
        self.assertFalse(annotate(row(run_flags="reply-fell-8", first_ever="True")))

    def test_declining_passes_are_a_different_rule(self):
        runs = [row(platform="windows", launch_pass=str(n), counted_pass="4",
                    cold_run=str(n == 1), decode_tps=str(150 - 20 * n))
                for n in range(1, 5)]
        self.assertGreater(board.arm_row([{**asides._EMPTY, **r} for r in runs])["fall"]["decode_tps"], 1)
        self.assertFalse(annotate(*runs))

    def test_clocks(self):
        r = row(decode_tps="111", decode_tps_wall="100")
        self.pair("two clocks disagree", r, decode_tps="110")
        # One outlier, same sitting. Moving it to another set changes the verdict.
        rest = [dict(r, source=f"set/{i}.json", decode_tps="100") for i in range(2)]
        self.assertFalse(annotate(r, *rest))
        self.assertIn("set/a", annotate(dict(r, campaign="other"), *rest))

    def test_load(self):
        r = row(platform="mac", runtime="mlx-swift", cold_run="False",
                beside_gpu_pct=str(board.BESIDE_GPU_PCT))
        self.pair(f"another program used the GPU for {board.BESIDE_GPU_PCT:.0f}% of the time", r, beside_gpu_pct=str(board.BESIDE_GPU_PCT - .01))
        cpu = dict(r, runtime="llama.cpp-cpu", timestamp="2026-12-25T00:00:00Z")
        self.pair("other programs ran beside it", cpu, beside_read=board.LOAD_READ, beside_cores="0")

    def test_refused(self):
        self.pair(REFUSED, row(session_rejected="check failed"), session_rejected="")

    def test_memory_rows_and_local_caps(self):
        cap = row(cpu_capped="true", cpu_cap_start_drop_pct=0, cpu_cap_drop_pct=16,
                  first_ever=False, cold_run=True, decode_tps=100)
        self.assertEqual(annotate(cap, row(source="set/b.json")), {
            "set/a": {"asides": ["clock ceiling fell"], "conditions": {}}})
        self.assertFalse(annotate(dict(cap, first_ever=True)))

    def test_addresses(self):
        source = "set/part.jsonl.attempt1"
        first = row(source="results/raw/" + source, source_record="line:7", session_rejected="reason")
        second = dict(first, source=str(RAW / source), run_flags=board.run_flags.COOLED)
        self.assertEqual(annotate(first, second), {
            "set/part.attempt1#line:7": {"asides": [REFUSED], "conditions": {"cooled": True}}})
        self.assertFalse(annotate())


def summary():
    with (RAW.parent / "summary/device-runs.csv").open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def addresses(rows):
    return {(r["source"].removeprefix("results/raw/"), r["source_record"]):
            asides.record_id(RAW, r["source"], r["source_record"]) for r in rows}


def pass_keys(runs):
    return tuple((r["source"], r["source_record"], r["launch_pass"]) for r in runs)


def reference(rows, observed):
    """Independent projection in the renderer's terms, before the raw join.

    Use a coarser grouping than the adapter. Check the exact ordered pass
    addresses against the calls made to the renderer. Where they match, reuse
    its real answers to avoid timing the whole repository twice.
    """
    from bench_common import text_prompt
    from validate_cells import sampler_of

    sittings = defaultdict(list)
    text_cells = set()
    for r in rows:
        key = tuple(r[k] for k in ("campaign", "device", "runtime", "engine_version",
                                   "model_id", "model_file", "task", "context_tokens"))
        sittings[key, board.program(r), text_prompt(r), sampler_of(r)].append(r)
        if text_prompt(r):
            text_cells.add((r["campaign"], asides.cell(r)))
            if board.expert_text_prompt(r):
                text_cells.add(asides.cell(r))

    expected = defaultdict(set)
    for runs in sittings.values():
        first = runs[0]
        a = observed.pop(pass_keys(runs))
        arm, plat = first["runtime"], first["platform"]
        shared = set()
        if a["reply_fell_n"]:
            shared.add("reply speed fell")
        if board.reply_clocks_apart(a):
            shared.add("two clocks disagree")
        if board._disturbed(plat, arm, a):
            shared.add("other programs ran beside it")
        if board.gpu_shared(plat, arm, a):
            shared.add(f"another program used the GPU for {a['beside_gpu']:.0f}% of the time")
        if board._of_two_versions(runs):
            shared.add("comparison set")
        if a["package"] == "off":
            shared.add("cache switched off")
        if plat == "windows" and arm.startswith("litert-lm") and not a["package"]:
            # This checkout identifies the local executables even on the NPU,
            # where _our_build has no *order* rule.
            if not all(".exe" in r["engine_artifact"] for r in runs):
                raise AssertionError("Unrecognised Windows build")
            shared.add("not the published package")
        if not text_prompt(first) and {asides.cell(first), (first["campaign"], asides.cell(first))} & text_cells:
            shared.add("filled prompt")
        if board.one_token_prompt(first["task"], arm, first, "ttft_ms"):
            shared.add("one repeated token")
        for r in runs:
            key = asides.record_id(RAW, r["source"], r["source_record"])
            found = expected[key]
            found.update(shared)
            if r["session_rejected"]:
                found.add(REFUSED)
            if board._cooled_alone([r]):
                found.add("cooled")
            if board._ceiling_fell([r]):
                found.add("clock ceiling fell")
            if board._counts(r, include_cpu_capped=True) != board._counts(r):
                found.add(HELD)
            way = board._mlx_way(r)[0]
            if board.pass_state(r) == board.NEW_ENGINE or board._older_way(r) or way in (1, 2):
                found.add("older way of measuring")
            if way == 3 or "+litert-top1" in r["harness_stamp"] or re.search(r"(^|; )ynnpack=o(n|ff)(;|$)", r.get("run_settings") or ""):
                found.add("trial setting")
    if observed:
        raise AssertionError("Unexpected extra calls to arm_row")
    return {k: v for k, v in expected.items() if v}


class Public(unittest.TestCase):
    @unittest.skipUnless(rows_of_the_day(), OF_THE_DAY)
    def test_repository(self):
        rows = summary()
        observed = {}
        original = board.arm_row

        def observe(group, include_cpu_capped=False):
            self.assertTrue(include_cpu_capped)
            answer = original(group, include_cpu_capped=include_cpu_capped)
            key = pass_keys(group)
            self.assertNotIn(key, observed)
            observed[key] = {k: answer[k] for k in ("package", "campaign", "reply_fell_n",
                                                     "reply_clocks", "load_unread", "beside_gpu")}
            return answer

        with patch.object(board, "arm_row", observe):
            result = asides.of_records(RAW, rows)
        keys = addresses(rows)
        self.assertLessEqual(set(result), set(keys.values()))
        self.assertIn(REFUSED, NAMES)
        for entry in result.values():
            self.assertTrue(tags(entry))
            self.assertEqual(set(entry), {"asides", "conditions"})
            self.assertEqual(len(set(entry["asides"])), len(entry["asides"]))
            named = {word for word in entry["asides"] if not re.fullmatch(r"another program used the GPU for [0-9]+% of the time", word)}
            self.assertLessEqual(named, set(NAMES + [REFUSED]))
        flags = board.run_flags         # what is said of a reply comes from the flags of its row and is no part of the reference
        of_a_reply = {*flags.SAID.values(), *flags.NOTES.values(), *(f"the reply is in {name}, to an English question" for name in flags.LANGUAGE.values())}
        flagged = {asides.record_id(RAW, r["source"], r["source_record"]) for r in rows if flags.row_flags(r) or "MARKED:" in (r.get("text_check") or "") }
        self.assertLessEqual({k for k, v in result.items() if tags(v) & of_a_reply}, flagged)
        actual = {k: said for k, v in result.items() if (said := tags(v) - of_a_reply)}
        expected = reference(rows, observed)
        different = [k for k in expected.keys() | actual.keys() if expected.get(k) != actual.get(k)]
        self.assertEqual(different[:5], [])
        counts = Counter(name for names in actual.values() for name in names)
        self.assertEqual(len(actual), 10293)


if __name__ == "__main__":
    unittest.main()
