#!/usr/bin/env python3
"""A row that its runner made twice in one night: all launches count, the first ones and the repeated ones, but for one that began on a hot
device; and what somebody set aside by hand stays out (build_summary.made_again).

  python3 scripts/test_made_again.py
"""
import csv
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "android" / "bench")]
import build_summary  # noqa: E402
import render_leaderboard as board  # noqa: E402
import run_campaign  # noqa: E402
import run_cell  # noqa: E402

TASK = "native-benchmark-1024x256"
MINE, THEIRS = ("litert-lm-cpu", "litert-community/Qwen3-1.7B"), ("llama.cpp", "unsloth/Qwen3-1.7B-GGUF")


def note(*row, words="SPREAD 9.7"):
    return f"gate retry {' '.join(row)} verdict={words} (block re-run, not interleaved)\n"


class MadeAgain(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "raw" / "night" / "app-path-android"
        self.folder.mkdir(parents=True)

    def launch(self, who, minute, reply, ending=".json", warm="", run=1, **conditions):
        """One launch's record: `reply` tokens a second, None = the launch failed."""
        arm, model = who
        name = f"{arm}_{model.replace('/', '_')}_{TASK}{warm}_2026-12-20T01-{minute:02d}-00.000000_run{run}{ending}"
        metrics = {"decodeTokensPerSecond": reply, "promptTokensPerSecond": reply and 10 * reply, "coldRun": not warm}
        (self.folder / name).write_text(json.dumps({
            "schemaVersion": 1, "id": name, "runtime": arm, "engineVersion": "v0.21.0" if arm.startswith("litert") else "b13368",
            "timestamp": f"2026-12-20T01:{minute:02d}:00Z", "task": TASK, "model": {"id": model, "quantization": "int4"},
            "device": {"systemName": "Android", "modelIdentifier": "Phone X"}, "conditions": conditions, "metrics": metrics}), encoding="utf-8")

    def rows(self):
        for held in (build_summary._repeated_rows, build_summary._records_of, build_summary._twice_on_iphone, build_summary._twice_on_mac):
            held.cache_clear()
        with patch.object(build_summary, "ROOT", str(self.root)):
            path, _ = build_summary.build_device([str(self.root / "raw")], str(self.root / "out"))
        with open(path, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def test_the_note_names_the_records_of_its_row(self):
        for line, (runtime, backend) in (
                (f"litert-lm org/A-1B {TASK} backend=cpu regime=warm", ("litert-lm", "cpu")), (f"llama.cpp org/A-1B {TASK}", ("llama.cpp", None)),
                ("llama.cpp org/A-1B/Q8_0 short-chat", ("llama.cpp", None)), ("litert-lm org/A-1B short-chat backend=gpu beside=v0.21.0", ("litert-lm", "gpu")),
                ("llama.cpp org/A-1B long-context-1024-gen256 context-tokens=2048 file=A-Q4_K_M.gguf", ("llama.cpp", None))):
            words = line.split()
            o = dict(w.split("=", 1) for w in words[3:])
            cell = {"runtime": runtime, "model_id": words[1], "task": words[2], "opts": o}
            stem = run_cell.capture_stem(runtime, backend, words[1], words[2], o.get("file"), o.get("context-tokens"), regime=o.get("regime", "cold"),
                                         beside=o.get("beside"))
            for words in ("SPREAD 9.7", "HOT nominal,light,nominal", "COLLAPSE 43"):
                (self.folder / "session_provenance.txt").write_text(note(run_campaign.cell_id(cell), words=words), encoding="utf-8")
                build_summary._repeated_rows.cache_clear()
                self.assertEqual(build_summary._repeated_rows(str(self.folder)), (stem,), line)

    def test_only_what_the_runner_made_again_comes_back(self):
        (self.folder / "session_provenance.txt").write_text(
            note(*MINE, TASK, "regime=warm") + f"gate deferred llama.cpp maker/Late-GGUF {TASK} verdict=SPREAD 11 (quarantined, no block re-run)\n", encoding="utf-8")
        for minute, reply in ((1, 30), (11, 40), (21, 41)):
            self.launch(MINE, minute, reply, ".json.attempt1", "__warm")
        for run, minute in enumerate((31, 33, 35), 1):
            self.launch(MINE, minute, 20 + run, warm="__warm", run=run)
        self.launch(MINE, 5, 50)                                        # the same model without a warm-up is another row
        self.launch(MINE, 6, 51, ".json.attempt1")                      # ... and nobody noted that it was made again
        self.launch(THEIRS, 7, 60, ".json.attempt1")                    # set aside by hand
        self.launch(("llama.cpp", "maker/Late-GGUF"), 8, 70, ".json.attempt1")      # set aside, but never made again
        self.launch(MINE, 9, 80, ".json.quarantine-slow-state", "__warm")
        got = {(r["timestamp"][14:16], r["decode_tps"]): r["made_again"] for r in self.rows()}
        self.assertEqual(got, {("01", "30"): "first", ("11", "40"): "first", ("21", "41"): "first", ("31", "21"): "again", ("33", "22"): "again",
                               ("35", "23"): "again", ("05", "50"): ""})

    def test_without_the_note_nothing_comes_back(self):
        self.launch(MINE, 1, 30, ".json.attempt1")
        self.launch(MINE, 2, 31)
        self.assertEqual([(r["decode_tps"], r["made_again"]) for r in self.rows()], [("31", "")])

    def test_a_second_time_without_a_record_is_none(self):
        """The runner notes the repeat before it begins it. Here the phone was gone, or the folder holds only what stood before."""
        (self.folder / "session_provenance.txt").write_text(note(*MINE, TASK, "regime=warm"), encoding="utf-8")
        for minute, reply in ((11, 1.1), (12, 2.7), (13, 0.4)):
            self.launch(MINE, minute, reply, ".json.attempt1", "__warm")
        self.assertEqual(self.rows(), [])
        self.launch(MINE, 5, 50, warm="__warm")
        self.assertEqual([(r["decode_tps"], r["made_again"]) for r in self.rows()], [("50", "")])
        self.launch(MINE, 31, None, warm="__warm")                      # it ran once more and failed: that is a second time
        self.assertEqual([r["made_again"] for r in self.rows()], ["", "first", "first", "first", "again"])

    def night(self, theirs=(3, 12, 25)):
        """Two rows of three launches in turns, A B, B A, A B; the first row was made once more behind them all."""
        for record in self.folder.iterdir():
            record.unlink()
        (self.folder / "session_provenance.txt").write_text(note(*MINE, TASK, "regime=warm"), encoding="utf-8")
        for minute, reply in ((1, 30), (15, 40), (22, 41)):
            self.launch(MINE, minute, reply, ".json.attempt1", "__warm")
        for minute, reply in ((31, 20), (33, 21), (35, 35)):
            self.launch(MINE, minute, reply, warm="__warm")
        for minute in theirs:
            self.launch(THEIRS, minute, 25)
        rows = self.rows()
        return [(arm, board.arm_row([r for r in rows if r["runtime"] == arm])) for arm, _ in (MINE, THEIRS)]

    def test_the_number_is_the_middle_of_all_launches(self):
        mine, theirs = self.night()
        self.assertEqual((mine[1]["warm"], len(mine[1]["launches"]), len(mine[1]["launches_again"])), (32.5, 6, 3))
        said = "6 launches, 3 of them repeated the same night."
        self.assertIn(said, board.row_notes("android", TASK, mine, [theirs]))
        self.assertFalse([n for n in board.row_notes("android", TASK, theirs, [mine]) if "repeated" in n])

    def test_a_launch_that_began_under_a_lowered_clock_does_not_count(self):
        def clock(start):
            return {"cpuAffinity": "none", "cpusAllowedList": "0-7", "cpuMaxFreqMHz": {"policy0": {"min": 500, "start": start, "hw": 1000, "cpus": "0-7"}}}
        for low, want in (("first", {"01": "began-hot"}), ("again", {"31": "began-hot"}), ("all", {})):
            for record in self.folder.iterdir():
                record.unlink()
            (self.folder / "session_provenance.txt").write_text(note(*MINE, TASK, "regime=warm"), encoding="utf-8")
            for minute, ending in ((1, ".json.attempt1"), (15, ".json.attempt1"), (31, ".json"), (33, ".json")):
                hot = low == "all" or low == ("first" if minute == 1 else "again" if minute == 31 else "")
                self.launch(MINE, minute, minute, ending, "__warm", **clock(600 if hot else 1000))
            rows = self.rows()
            self.assertEqual({r["timestamp"][14:16]: r["run_flags"] for r in rows if r["run_flags"]}, want, low)
            self.assertEqual(len(board.arm_row(rows)["launches"]), 4 - len(want), low)

    def test_no_campaign_reader_descends_into_quarantine(self):
        import compare
        import run_mac_matrix
        campaign = self.folder.parent
        self.launch(MINE, 1, 25)
        record = next(self.folder.glob("*.json"))
        for folder in ("quarantine", "other"):
            nested = campaign / folder
            (nested / "app-path-android").mkdir(parents=True)
            for path in (nested / "cell.jsonl", nested / "app-path-android" / "cell.json"):
                path.write_bytes(record.read_bytes())
        record.unlink()
        self.assertEqual(self.rows(), [])
        self.assertEqual(list(run_mac_matrix.campaign_records(campaign)), [])
        self.assertEqual(compare.stored_rows(campaign), [])
        import longctx_ab_report
        self.assertEqual(longctx_ab_report.load(campaign, None), [])
        self.assertEqual(run_mac_matrix.build_records_summary(campaign, self.root / "private", None, [str(campaign.parent)])[1], 0)

    def test_matrix_summary_reads_both_attempts_but_progress_reads_the_repeat(self):
        import run_mac_matrix
        (self.folder / "session_provenance.txt").write_text(note(*MINE, TASK), encoding="utf-8")
        self.launch(MINE, 1, 25, ".json.attempt1")
        self.launch(MINE, 31, 40)
        path, count = run_mac_matrix.build_records_summary(self.folder.parent, self.root / "out", None, [str(self.root / "raw")])
        with path.open(newline="", encoding="utf-8") as fh:
            self.assertEqual([r["made_again"] for r in csv.DictReader(fh)], ["first", "again"])
        self.assertEqual(count, 2)
        self.assertEqual(len(list(run_mac_matrix.campaign_records(self.folder.parent))), 1)
        import longctx_ab_report
        self.assertEqual(len(longctx_ab_report.load(self.folder.parent, None)), 1)

    def test_bench_compare_reads_the_passes_inside_a_launch_as_the_summary_does(self):
        import compare
        self.launch(MINE, 1, 27, launchPasses=[{"pass": n, "promptTokensPerSecond": 300.0 - n, "decodeTokensPerSecond": 30.0 - n, "firstTokenLatencyMS": 100.0 + n}
                                               for n in (1, 2, 3, 4)])
        columns = ("launch_pass", "counted_pass", "cold_run", "prefill_tps", "decode_tps", "ttft_ms")
        read = [[str(build_summary.as_csv_row(row)[c]) for c in columns] for row, _ in compare.stored_rows(self.folder.parent)]
        self.assertEqual([row[0] for row in read], ["1", "2", "3", "4"])
        self.assertEqual(read, [[row[c] for c in columns] for row in self.rows()])

    def test_the_turns_are_those_of_the_first_launches(self):
        mine, theirs = (x for _, x in self.night())
        self.assertTrue(board._in_turns(mine, theirs))
        mine, theirs = (x for _, x in self.night(theirs=(3, 17, 25)))       # always behind the other one
        self.assertFalse(board._in_turns(mine, theirs))

    def test_a_set_of_runs_is_asked_the_same_way(self):
        for theirs, want in (((3, 12, 25), True), ((3, 17, 25), False)):
            self.night(theirs)
            rows = self.rows()
            board._launches_of_sets.cache_clear()
            self.addCleanup(board._launches_of_sets.cache_clear)
            with patch.object(board, "load", lambda name: rows):
                for arm, _ in (MINE, THEIRS):
                    self.assertEqual(board._ran_in_turns([r for r in rows if r["runtime"] == arm]), want, (arm, theirs))

    def apple(self, folder, minute, speeds, heat="nominal", system="iOS", file="", **device):
        """One set of launches as an iPhone's runner stores it, a file for each pass, or as a Mac's does, a line for each in `file`."""
        records = [{"schemaVersion": 1, "id": f"{folder}-{minute}-{n}-{file}", "runtime": "llama.cpp", "engineVersion": "b13368", "task": "short-chat",
                    "timestamp": f"2026-12-20T01:{minute:02d}:{10 + n}.000Z", "model": {"id": "maker/A-GGUF", "quantization": "int4"},
                    "device": {"systemName": system, "modelIdentifier": "Device X", **device}, "conditions": {},
                    "metrics": {"decodeTokensPerSecond": v, "promptTokensPerSecond": 100, "coldRun": n == 0, "initialThermalState": heat}}
                   for n, v in enumerate(speeds)]
        place = self.root / "raw" / "night" / folder
        place.mkdir(exist_ok=True)
        if file:
            (place / file).write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        else:
            for r in records:
                (place / f"llama.cpp_maker_A-GGUF_short-chat_{r['timestamp'].replace(':', '-')}.json").write_text(json.dumps(r), encoding="utf-8")

    def test_an_iphone(self):
        aside, apart, alike = "device-jsonl-flagged", (30, 30, 35, 40), (30, 31, 31.2, 31.4)
        for name, first, again, marks in (
                ("the runner's", dict(speeds=apart), dict(speeds=alike), ["again", "first"]),
                ("never made again", dict(speeds=apart), None, []),
                ("the gate had nothing against it: a hand", dict(speeds=alike, buildConfiguration="Debug"), dict(speeds=alike), [""]),
                ("the first one began hot", dict(speeds=alike, heat="serious"), dict(speeds=alike), ["again", "first began-hot"]),
                ("the second one began hot", dict(speeds=apart), dict(speeds=alike, heat="serious"), ["again began-hot", "first"]),
                ("both began hot", dict(speeds=alike, heat="serious"), dict(speeds=alike, heat="critical"), ["again", "first"])):
            for old in (self.root / "raw" / "night").glob("device-jsonl*/*"):
                old.unlink()
            self.apple(aside, 1, **first)
            if again:
                self.apple("device-jsonl", 10, **again)
            rows = self.rows()
            self.assertEqual(sorted({" ".join(filter(None, (r["made_again"], "began-hot" * ("began-hot" in r["run_flags"])))) for r in rows}), marks, name)
            self.assertEqual({r["campaign"] for r in rows}, {"night"} if rows else set())
        self.apple("device-jsonl", 10, alike, heat="fair")
        a = board.arm_row(self.rows())
        self.assertEqual((a["run_ended_flags"], a["launches_again"] == a["launches"]), ("began-hot", True))
        self.assertEqual(a["start_heat"], ["fair"])         # not that of the launch that is left out
        said = board.row_notes("ios", "short-chat", ("llama.cpp", a))
        self.assertIn("Its launch was made when the row was repeated the same night, and none of the first ones counts.", said)
        self.assertEqual([s for s in said if "warm already" in s], ["A run started when the phone was warm already (heat state fair)."])

    def test_a_mac_retry_must_run_the_same_build(self):
        for key in ("engineVersion", "engineArtifact"):
            name = key + ".jsonl"
            self.apple("", 1, (30, 30, 35, 40), system="macOS", file=name + ".attempt1")
            self.apple("", 10, (30, 31, 31, 31), system="macOS", file=name)
            path = self.folder.parent / name
            path.write_text("".join(json.dumps({**json.loads(line), key: "another"}) + "\n" for line in path.read_text().splitlines()))
            with self.subTest(key=key):
                self.assertFalse(build_summary._twice_on_mac(str(path)))

    def test_a_failed_helper_keeps_the_whole_first_try_out(self):
        name = "helper.jsonl"
        self.apple("", 1, (30, 30, 30, 30), system="macOS", file=name + ".attempt1")
        self.apple("", 10, (30, 30, 30, 30), system="macOS", file=name)
        path = self.folder.parent / (name + ".attempt1")
        records = [json.loads(line) for line in path.read_text().splitlines()]
        records[1]["metrics"]["decodeTokensPerSecond"] = 0
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        self.assertEqual({r["made_again"] for r in self.rows()}, {"first", "again"})
        for r in records:
            r.update(runtime="litert-lm-drafter-on", conditions={"speculativeDecoding": True, "drafter": {"guessedTokens": 1}})
        del records[1]["conditions"]["drafter"]
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        self.assertEqual([r["made_again"] for r in self.rows()], [""] * 4)

    def test_a_mac(self):
        apart, alike, row = (30, 30, 35, 40), (30, 31, 31.2, 31.4), "llama_cpp_A.jsonl"
        for name, first, flagged, marks in (("the runner's", apart, "", ["again", "first"]), ("a hand", alike, "", [""]),
                                            ("another program ran beside it", apart, f"HOST_BUSY quarantined to {row}.attempt1, cell retaken once: run 2\n", [""])):
            self.apple("", 1, first, system="macOS", file=row + ".attempt1")
            self.apple("", 10, alike, system="macOS", file=row)
            (self.root / "raw" / "night" / "FLAGGED.txt").write_text(flagged, encoding="utf-8")
            rows = self.rows()
            self.assertEqual(sorted({r["made_again"] for r in rows}), marks, name)
            self.assertEqual(len(rows), 4 * len(marks), name)
        self.apple("", 20, apart, system="macOS", file=row + ".attempt1")
        (self.root / "raw" / "night" / "FLAGGED.txt").unlink()
        self.apple("", 30, alike, system="macOS", file=row)
        twice = self.rows()
        self.assertEqual({r["made_again"] for r in twice}, {"first", "again"})
        planned = [dict(r, made_again="") for r in twice]
        self.assertEqual((board._grade(planned), board._grade(twice)), (2, 1))      # made again is not planned twice: a newer night keeps its place
        for r in planned + twice:
            r.update(platform="ios", runtime="onnxruntime-genai-cpu")
        self.assertEqual([board._is_full(s, lambda r: True) for s in (planned, twice)], [True, False])      # a phone's processor takes two launches
        self.apple("", 10, alike, system="Windows", file=row)
        self.apple("", 1, apart, system="Windows", file=row + ".attempt1")
        self.assertEqual({r["made_again"] for r in self.rows()}, {""})


if __name__ == "__main__":
    unittest.main()
