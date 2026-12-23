#!/usr/bin/env python3
"""The rule for "the new version changed this number" (changed.py), its counts (scripts/data/version_moves.json) and the tool that
makes them (count_moves.py). Synthetic rows and a small tree in a temp dir; no device, no network.

  python3 scripts/test_changed.py     # exit 0 = pass
"""
import contextlib
import csv
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import changed  # noqa: E402
import count_moves  # noqa: E402

SHORT, LONG = "short-chat", "long-context-1024-gen256"


def side(median, spread=0.1, n=3):
    return dict(median=median, low=median - spread, high=median + spread, n=n)


def night(n, hour=20):
    return f"2099-01-{n:02}T{hour:02}:00:00Z"


def entry(device, processor="CPU", prompt="short", metric="prefill", pairs=20, sizes=(), seen=20, apart=20, runtime=None):
    """One place of the data file: pairs comparisons of one version, sizes of those whose runs lay apart."""
    return dict(device=device, processor=processor, runtime=runtime, prompt=prompt, metric=metric, counted="one night", pairs=pairs,
                sizes=sorted(sizes, reverse=True), seen={"10": seen, "20": seen}, apart={"10": apart, "20": apart})


@contextlib.contextmanager
def moves(*entries):
    """These counts in place of the real ones."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "version_moves.json"
        path.write_text(json.dumps(dict(schema=1, until="2099-01-01", places=entries)), encoding="utf-8")
        with patch.object(changed, "MOVES", path), patch.object(changed, "_places", {}):
            yield


class Verdict(unittest.TestCase):
    def test_first_answers_take_two_nights(self):
        """However large the change is, and a rise as well as a fall. Two nights are judged as for every other number."""
        old, one, two = side(100), night(1), night(2)
        for what, measured, want, words in (
                ("one night", [(one, old, side(30))], 0, changed.FIRST_WORDS),
                ("a rise on one night", [(one, old, side(180))], 0, changed.FIRST_WORDS),
                ("two sessions of one night", [(one, old, side(70)), (night(1, 23), old, side(70))], 0, changed.FIRST_WORDS),
                ("two nights", [(one, old, side(70)), (two, old, side(72))], -1, ""),
                ("two nights, up", [(one, old, side(130)), (two, old, side(125))], 1, ""),
                ("two nights that do not agree", [(one, old, side(70)), (two, old, side(130))], 0, ""),
                ("the second night shows nothing", [(one, old, side(70)), (two, old, side(100))], 0, ""),
                ("nothing", [(one, old, side(100)), (two, old, side(100))], 0, ""),
                ("too few runs", [(one, old, side(70, n=2))], 0, changed.FEW_WORDS)):
            with self.subTest(what):
                v = changed.verdict(measured, 5, first=True)
                self.assertEqual((v["sign"], v["one_night"], changed.words(v)), (want, False, words))
        self.assertEqual(changed.verdict([(one, old, side(30))], 5)["sign"], -1, "a later answer: one night is enough")

    def test_nights(self):
        old, one, two = side(100), night(1), night(2)
        for what, measured, limit, want in (
                ("one night, large", [(one, old, side(90))], 5, (-1, True, None)),
                ("one night, not over the limit", [(one, old, side(95))], 5, (0, False, 5)),
                ("one night, the place moves more", [(one, old, side(80))], 30, (0, False, 23.1)),
                ("a loss of the place's own swing", [(one, old, side(76.9))], 30, (-1, True, None)),
                ("a rise of the same percent is a smaller swing", [(one, old, side(125))], 30, (0, False, 30)),
                ("a rise over the swing", [(one, old, side(131))], 30, (1, True, None)),
                ("one version alone has doubled", [(one, old, side(20))], 100, (0, False, 50)),
                ("the same on two nights", [(one, old, side(20)), (two, old, side(20))], 100, (-1, False, None)),
                ("one night, runs overlap", [(one, side(100, 20), side(80, 20))], 5, (0, False, None)),
                ("two nights, small on each", [(one, old, side(96)), (two, old, side(96))], 30.7, (-1, False, None)),
                ("two nights, one under 3 %", [(one, old, side(80)), (two, old, side(97.5))], 5, (0, False, None)),
                ("two nights, two ways", [(one, old, side(80)), (two, old, side(120))], 5, (0, False, None)),
                ("two measurements of one night", [(one, old, side(96)), (night(1, 23), old, side(96))], 5, (0, False, 5)),
                ("two runs on a side", [(one, old, side(80, n=2))], 5, (0, False, None)),
                ("a side without runs", [(one, old, None)], 5, (0, False, None)),
                ("a second night with two runs takes nothing back", [(one, old, side(90)), (two, old, side(99, n=2))], 5, (-1, True, None))):
            with self.subTest(what):
                v = changed.verdict(measured, limit)
                self.assertEqual((v["sign"], v["one_night"], v["under"] and round(v["under"], 1)), want)

    def test_too_few_runs_are_not_the_same_as_no_change(self):
        few = changed.verdict([(night(1), side(100), side(70, n=2)), (night(2), side(100), None)], 5)
        self.assertEqual((few["few"], changed.words(few)), (True, "cannot tell: fewer than 3 counted runs"))
        none = changed.verdict([(night(1), side(100), side(100))], 5)
        self.assertEqual((none["few"], changed.words(none)), (False, ""))

    def test_no_hour_of_the_day_cuts_a_night(self):
        """A night begins 12 hours or more after the first run of the night before it."""
        for what, starts, want in (
                ("one session across midnight UTC", ["2099-01-01T23:30:00Z", "2099-01-02T00:40:00Z"], [0, 0]),
                ("a phone at 20:30 and at 02:00 of one night", ["2099-01-01T20:30:00+09:00", "2099-01-02T02:00:00+09:00"], [0, 0]),
                ("14:10 and 08:10 of the next day, one UTC day", ["2099-01-01T14:10:00+09:00", "2099-01-02T08:10:00+09:00"], [0, 1]),
                ("46 minutes across midday", ["2098-12-19T02:26:54Z", "2098-12-19T03:12:36Z"], [0, 0]),
                ("a minute short of 12 hours", ["2099-01-01T00:00:00Z", "2099-01-01T11:59:00Z"], [0, 0]),
                ("12 hours", ["2099-01-01T00:00:00Z", "2099-01-01T12:00:00Z"], [0, 1]),
                ("from the first run of a night, not from its last", [night(1, h) for h in (0, 8, 16)], [0, 0, 1]),
                ("in any order, in any zone", ["2099-01-02T09:00:00+09:00", "2099-01-01T01:00:00"], [1, 0])):
            with self.subTest(what):
                self.assertEqual(changed.nights(starts), want)
        with self.assertRaises(ValueError):
            changed.nights(["2099-01-01", "2099-01-02"])            # a day does not say how far two nights lie apart

    def test_a_loss_and_a_rise_of_one_size_are_one_swing(self):
        self.assertEqual([round(changed.swing(*x), 1) for x in ((side(100), side(158)), (side(158), side(100)), (side(100), side(100)))], [58, 58, 0])
        for limit in (5, 7, 33, 57.9, 99.9):
            for more in (-0.1, 0.1):
                low, high = side(100), side(100 + limit + more)
                called = [changed.verdict([(night(1), *x)], limit)["sign"] for x in ((low, high), (high, low))]
                self.assertEqual(called, [1, -1] if more > 0 and limit > 5.3 else [int(more > 0), 0], (limit, more))      # 5 % itself is 5 % both ways

    def test_a_limit_never_goes_under_five_percent(self):
        self.assertEqual(changed.verdict([(night(1), side(100), side(96))], 0)["sign"], 0)

    def test_limit_of_a_place(self):
        self.assertEqual(changed.move_limit(40, [50, 20, 8, 1]), 8)       # 2 of 40 may pass
        self.assertEqual(changed.move_limit(19, [8, 1]), 8)               # none may
        self.assertEqual(changed.move_limit(40, [50, 20]), 0)

    def test_a_device_without_history_is_not_the_calmest_one(self):
        """It gets the largest limit that a device has for the same processor, prompt and speed, and words of its own."""
        with moves(entry("A", sizes=[40, 30]), entry("B", sizes=[20, 12]), entry("B", runtime="LiteRT-LM", sizes=[35, 33]), entry("C", sizes=[]),
                   entry("A", prompt="long", sizes=[70, 60]), entry("A", processor="GPU", sizes=[90, 80]), entry("A", metric="decode", sizes=[300, 200])):
            for where, limit, known in ((("A", "CPU", "LiteRT-LM", SHORT, "prefill"), 30, True), (("C", "CPU", None, SHORT, "prefill"), 5, True),
                                        (("new", "CPU", "LiteRT-LM", SHORT, "prefill"), 33, False), (("new", "CPU", None, LONG, "prefill"), 60, False),
                                        (("C", "GPU", None, SHORT, "prefill"), 80, False), (("new", "CPU", None, SHORT, "decode"), 200, False),
                                        (("new", "NPU", None, SHORT, "prefill"), 80, False), (("new", "NPU", None, LONG, "prefill"), 60, False)):
                with self.subTest(where):
                    self.assertEqual((changed.place_limit(*where), changed.known(*where)), (limit, known))
            one = changed.verdict([(night(1), side(100), side(80))], 33)
            self.assertEqual(changed.words(one, False), "one night so far; not enough history on this device yet, so a change counts only above 25 %, "
                                                        "what the most restless device we know needs")
            self.assertEqual(changed.words(one), "one night so far, too small to tell")
            wild = changed.verdict([(night(1), side(100), side(20))], 200)
            self.assertEqual(changed.words(wild), "one night cannot judge this: one version alone has doubled or halved here")
            self.assertEqual(changed.words(wild, False), "one night cannot judge this: there is not enough history on this device yet, and on others one version "
                                                         "alone has doubled or halved")
            self.assertFalse(changed.blind("new", "CPU", None, SHORT, "prefill"))        # nobody knows; known() says so

    def test_what_is_seen_after_more_nights(self):
        with moves(entry("A", seen=4, apart=16)):
            where = "A", "CPU", None, SHORT, "prefill"
            self.assertEqual([round(changed.sees(*where, nights=n), 2) for n in (1, 2, 3)], [0.2, 0.64, 0.51])
            self.assertEqual([changed.blind(*where, nights=n) for n in (1, 2, 4)], [True, False, True])

    def test_arms(self):
        for platform, arm, want in (
                ("android", "litert-lm-gpu", ("GPU", "LiteRT-LM")), ("android", "llama.cpp", ("CPU", "llama.cpp")),
                ("android", "litert-lm-npu", ("NPU", "LiteRT-LM")), ("mac", "litert-lm", ("GPU", "LiteRT-LM")),
                ("mac", "executorch-xnnpack", ("CPU", "ExecuTorch")), ("ios", "litert-lm-cpu", ("CPU", "LiteRT-LM")),
                ("windows", "llama.cpp-cuda", ("GPU", "llama.cpp")), ("mac", "something-else", ("GPU", None)),
                ("android", "executorch-qnn", ("NPU", "ExecuTorch")), ("android", "executorch-vulkan", ("GPU", "ExecuTorch"))):
            with self.subTest(arm=arm, platform=platform):
                self.assertEqual((changed.processor(platform, arm), changed.runtime(arm)), want)


class Counts(unittest.TestCase):
    def test_the_file(self):
        doc = json.loads(changed.MOVES.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], 1)
        for p in doc["places"]:
            with self.subTest(p["device"], **{k: p[k] for k in ("processor", "runtime", "prompt", "metric")}):
                self.assertGreaterEqual(p["pairs"], changed.MIN_PAIRS)
                self.assertEqual(p["sizes"], sorted(p["sizes"], reverse=True))
                self.assertLessEqual(max(len(p["sizes"]), *p["seen"].values(), *p["apart"].values()), p["pairs"])
                where = p["device"], p["processor"], p["runtime"], SHORT if p["prompt"] == "short" else LONG, p["metric"]
                limit = changed.place_limit(*where)
                self.assertGreaterEqual(limit, changed.ONE_NIGHT)
                self.assertLessEqual(sum(s > limit for s in p["sizes"]) / p["pairs"], changed.WRONG)
                self.assertEqual(changed.blind(*where), p["seen"]["20"] / p["pairs"] < 0.5)

    def test_a_place_is_counted_from_its_own_measurements(self):
        """15 comparisons of one night, one of them 40 % lower: that is a swing of 66.7 %, the limit, and a loss of 20 % is not seen."""
        pairs = [(side(100), side(100))] * 14 + [(side(100), side(60))]
        found = count_moves.places({("phone", "CPU", None, "short", "decode"): {"one night": pairs, "next night": pairs * 2}})
        self.assertEqual(found, [dict(device="phone", processor="CPU", runtime=None, prompt="short", metric="decode",
                                      counted="one night", pairs=15, sizes=[66.7], seen={"10": 1, "20": 1}, apart={"10": 15, "20": 15})])

    def test_the_folder_of_a_job_is_no_setting(self):
        """The Windows laptop's commands name one for every measurement."""
        one = r"main.exe --backend=gpu --input_prompt_file=C:\Users\USER\bench\jobs\20261109-013427-d3273f\prompts\short-chat.txt"
        self.assertEqual(count_moves.command(one), count_moves.command(one.replace("20261109-013427-d3273f", "20261111-003347-218a05")))
        self.assertNotEqual(count_moves.command(one), count_moves.command(one.replace("gpu", "cpu")))
        self.assertIsNone(count_moves.command(None))

    def test_a_thread_number_that_is_written_down_later_parts_no_two_measurements(self):
        records = type("Records", (), {"of": staticmethod(lambda row: {"conditions": row["conditions"]})})

        def alike(**conditions):
            return count_moves.alike([{"conditions": conditions, "model_file": "m.gguf", "quantization": "Q4"}], records)

        self.assertEqual(alike(), alike(threads=4, threadsChosenBy="engine"))
        self.assertEqual(alike(threads="engine default"), alike(threads=16, threadsChosenBy="engine"))
        said = {"engineCommand": "llama-cli -t 4"}
        self.assertEqual(alike(**said), alike(**said, threads=4, threadsChosenBy="bench"))      # the command holds the number
        self.assertNotEqual(alike(), alike(threads=4, threadsChosenBy="bench"))                 # no command holds it
        self.assertNotEqual(alike(threads=2, threadsChosenBy="model"), alike(threads=6, threadsChosenBy="model"))
        self.assertNotEqual(alike(threads=4), alike(threads=6))                 # written down before: compared as before


class Tree(unittest.TestCase):
    """count_moves on a small tree: which runs count, and which measurements are held against each other."""
    COLUMNS = ("campaign source source_record platform device os_version runtime engine_version engine_artifact model_id model_file quantization "
               "task context_tokens prompt_version harness_stamp timestamp cold_run first_ever text_check cpu_capped cpu_cap_drop_pct "
               "backend_registered decode_tps prefill_tps ttft_ms mem_footprint_median_mb mem_resident_median_mb").split()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.rows = tmp.name, []

    def sitting(self, name, day, hour, decode, version="v1.0.0", sha="a" * 64, threads=4, admitted=True, **more):
        """One measurement: the run that builds the caches, three counted ones, and one that failed the text check."""
        folder = os.path.join("results", "raw", name)
        os.makedirs(os.path.join(self.root, folder))
        with open(os.path.join(self.root, folder, "SESSION.json"), "w") as fh:
            json.dump({"admitted": admitted}, fh)
        for i, (speed, extra) in enumerate([(999, dict(first_ever="True")), (decode - 1, {}), (decode, {}), (decode + 1, {}),
                                            (1, dict(text_check="FAIL:text-empty"))]):
            source = os.path.join(folder, f"run{i}.json")
            with open(os.path.join(self.root, source), "w") as fh:
                json.dump({"conditions": {"threads": threads, "thermal": i}, "model": {"sha256": sha}}, fh)
            self.rows.append({**dict.fromkeys(self.COLUMNS, ""), **dict(
                campaign=folder, source=source, platform="android", device="Phone", runtime="litert-lm-gpu", engine_version=version,
                engine_artifact="b" * 64, model_id="org/Model-1B", model_file="m.litertlm", quantization="int8", task=SHORT,
                timestamp=f"2026-12-{day:02}T{hour:02}:0{i}:00Z", cold_run="True", first_ever="False", decode_tps=str(speed),
                prefill_tps=str(speed * 10)), **extra, **more})

    def counted(self, until=None):
        folder = os.path.join(self.root, "results", "summary")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "device-runs.csv"), "w", newline="") as fh:
            w = csv.DictWriter(fh, self.COLUMNS)
            w.writeheader()
            w.writerows(self.rows)
        found = count_moves.count(self.root, until)
        return {when: [(a["median"], b["median"], a["n"]) for a, b in pairs]
                for when, pairs in found.get(("Phone", "GPU", "LiteRT-LM", "short", "decode"), {}).items()}

    def test_alike_measurements_are_compared_and_only_their_counted_runs(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        self.sitting("2026-12-01-dashboard-b", 1, 5, 90)
        self.sitting("2026-12-03-dashboard-c", 3, 1, 80)
        self.assertEqual(self.counted(), {"one night": [(100, 90, 3)], "next night": [(100, 80, 3), (90, 80, 3)]})
        self.assertEqual(self.counted(until="2026-12-02"), {"one night": [(100, 90, 3)]})

    def test_launches_of_several_passes(self):
        """On the Mac each pass is a run, and the number is the middle one of the launches' own middles: 80.5, not the runs' 100.5. A Windows
        launch of five passes is one run: the middle of its passes 2 to 4."""
        def runs(platform, launches):
            return [{**dict.fromkeys(self.COLUMNS, ""), **dict(
                campaign="c", source=f"{at}.jsonl", platform=platform, device="PC", runtime="litert-lm-gpu", engine_version="v1", task=LONG,
                timestamp=f"2026-12-01T{at:02}:{0 if platform == 'windows' else i:02}:00Z", cold_run=str(i == 1), decode_tps=str(speed),
                prefill_tps=str(speed * 10), counted_pass="5" if platform == "windows" else "", launch_pass=str(i) if platform == "windows" else "")}
                    for at, launch in enumerate(launches) for i, speed in enumerate(launch, 1)]
        for platform, launches, want in (("mac", [[20, 100, 101, 102], [20, 60]], dict(median=80.5, low=60, high=102, n=4)),
                                         ("windows", [[20, 100, 101, 102, 150]] * 2 + [[20, 90, 91, 92, 93]], dict(median=101, low=91, high=101, n=3))):
            with self.subTest(platform):
                self.assertEqual(count_moves.side(runs(platform, launches)),
                                 {"decode": want, "prefill": {k: v if k == "n" else v * 10 for k, v in want.items()}})

    def test_what_is_not_alike_is_not_compared(self):
        self.sitting("2026-12-01-dashboard-a", 1, 1, 100)
        for i, other in enumerate((dict(version="v1.1.0"), dict(sha="c" * 64), dict(threads=6), dict(task=LONG),
                                   dict(prompt_version="p2"), dict(admitted=False), dict(harness_stamp="h2"))):
            self.sitting(f"2026-12-01-dashboard-{i}", 1, 2 + i, 50, **other)
        self.sitting("2026-12-01-ddp-dashboard", 1, 10, 50)
        self.sitting("2026-12-01-other-test", 1, 11, 50)
        self.assertEqual(self.counted(), {})
        self.sitting("2026-12-01-dashboard-z", 1, 12, 98)
        self.assertEqual(self.counted(), {"one night": [(100, 98, 3)]})


if __name__ == "__main__":
    unittest.main()
