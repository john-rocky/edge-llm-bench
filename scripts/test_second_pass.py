#!/usr/bin/env python3
"""The readers under the same-state-rule (methodology/fairness-rules.md; 2026-12-23): a text launch on Android that makes two
passes of its task counts the second, its records say so (conditions.countedPass), and no number is read over such records and
records of the form before.

  python3 scripts/test_second_pass.py

Synthetic records only (no device, no summary, no network)."""
import csv
import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_summary  # noqa: E402
import render_dashboard  # noqa: E402
import render_leaderboard  # noqa: E402
import session_check  # noqa: E402
import stored_reply  # noqa: E402
from render_leaderboard import arm_row  # noqa: E402

FULL = {"policy6": {"min": 4742.4, "start": 4742.4, "hw": 4742.4, "cpus": "6-7"}}
LOW = {"policy6": {"min": 2371.2, "start": 4742.4, "hw": 4742.4, "cpus": "6-7"}}
TASK = "short-chat"


def record(minute, n, prefill, decode, ttft, day="2026-12-28", runtime="llama.cpp", counted=2, first_ever=False, capped=False,
           pass_clocks=FULL, task=TASK):
    """Pass n of one launch as run_cell writes it, or with counted=None a record of the form before."""
    two = counted is not None
    return {
        "schemaVersion": 1, "id": f"{day}-{runtime}-{minute}-{n}", "runtime": runtime, "engineVersion": "b13368",
        "model": {"id": "org/model", "quantization": "Q4_0", "file": "model.gguf", "sha256": "a" * 64}, "task": task,
        "timestamp": f"{day}T09:{minute:02d}:00Z",
        "device": {"modelIdentifier": "FIXTURE-PHONE", "systemName": "Android", "systemVersion": "16"},
        "conditions": {"contextTokens": 2048, "cpuMaxFreqMHz": LOW if capped else FULL,
                       "protocolFlags": ["cpu-capped"] if capped else [],
                       "textCheck": {"status": "PASS", "flags": []},
                       **({"countedPass": counted, "iterationIndex": n, "launchFirstEver": first_ever,
                           "cpuMaxFreqPassMHz": pass_clocks} if two else {})},
        "metrics": {"promptTokensPerSecond": prefill, "decodeTokensPerSecond": decode, "firstTokenLatencyMS": ttft,
                    "promptTokenCount": 20, "generatedTokenCount": 128, "coldRun": n == 1, "firstEver": first_ever and n == 1,
                    "memoryMedianResidentMB": 800.0, "initialThermalState": "nominal", "finalThermalState": "nominal",
                    **({"startToFirstWordMS": 3000 + minute} if two and n == 1 else {})}}


def launch(minute, first, second, **kw):
    """Both passes of a launch: first / second = (prefill, decode, ttft)."""
    return [record(minute, 1, *first, **kw), record(minute, 2, *second, **kw)]


def rows(records, sitting):
    """The records as the summary's readers see them."""
    campaign = f"results/raw/{sitting}"
    return [build_summary.as_csv_row(build_summary.device_row(f"{campaign}/app-path-android/{r['id']}.json", r, {},
                                                              campaign=campaign)) for r in records]


NEW = [launch(0, (80, 40, 250), (100, 36, 200)), launch(5, (82, 41, 244), (110, 37, 182)), launch(10, (84, 42, 238), (120, 38, 167))]


class Reply(unittest.TestCase):
    def test_a_record_without_its_text_file_reads_its_own_pass_in_the_log(self):
        """The log holds both replies of the launch; the first one is not the counted run's."""
        litert = "".join(f"I0000 00:00:{n}.0 1 litert_lm_lib.cc:1612] Running single-turn conversation\nreply number {n}\n"
                         f"I0000 00:00:{n}.5 1 litert_lm_lib.cc:1660] BenchmarkInfo:\n" for n in (1, 2))
        llama = "".join(f"===TWO_PASS pass {n} start {n}.0===\n===TWO_PASS pass {n} end {n}.5===\n" for n in (1, 2)) + "".join(
            f"===TWO_PASS answer {n}===\nHTTP/1.1 200 OK\n\n"
            f'data: {{"choices":[{{"index":0,"delta":{{"content":"reply number {n}"}}}}]}}\n\ndata: [DONE]\n\n' for n in (1, 2)) + "===TWO_PASS stopped 0 ok===\n"
        for runtime, log in (("litert-lm", litert), ("llama.cpp", llama)):
            for n in (1, 2, 3):
                rec = {"runtime": runtime, "task": "short-chat", "provenance": {"rawLog": "x.log"},
                       "conditions": {"countedPass": 2, "iterationIndex": n}}
                with self.subTest(runtime, n=n):
                    self.assertEqual(stored_reply.stored("/r/x.json", rec, lambda path: "===ENGINE_OUTPUT===\n" + log),
                                     ("x.log", f"reply number {n}", True) if n < 3 else (None, None, False))


class ArmRow(unittest.TestCase):
    def test_the_named_second_pass_has_a_move_from_the_first(self):
        name = "2026-12-24-android"
        records = [r for m, first, second in ((0, (80, 40, 250), (100, 36, 200)), (5, (82, 41, 244), (110, 37, 182)),
                                              (10, (84, 42, 238), (120, 38, 167)))
                   for r in launch(m, first, second, day="2026-12-24")]
        older = record(15, 1, 200, 80, 100, day="2026-12-24", counted=None)
        moves = {x["number"]: x for x in render_leaderboard.widths.state_moves(rows(records + [older], name))}
        self.assertEqual({x["states"] for x in moves.values()}, {"after a start-up run, after a full pass"})
        self.assertEqual(moves["reply speed"]["launches"], f"41.0 in {name} against 37.0 in {name}")
        self.assertEqual(moves["time to the first word"]["launches"], f"244.0 in {name} against 182.0 in {name}")

    def test_a_first_pass_left_out_of_the_table_gives_no_move(self):
        name = "2026-12-24-android"
        records = launch(0, (80, 40, 250), (100, 36, 200), day="2026-12-24")
        first, later = rows(records, name)
        for flags in ({"first_ever": "True"}, {"run_flags": "engine-exit-1"}, {"text_check": "FAIL"},
                      {"cpu_capped": "true", "cpu_cap_drop_pct": "50", "cpu_cap_start_drop_pct": "50"}):
            with self.subTest(flags=flags):
                self.assertEqual(list(render_leaderboard.widths.state_moves([dict(first, **flags), later])), [])

    def test_the_second_pass_counts_and_the_first_stays_beside_it(self):
        a = arm_row(rows(sum(NEW, []), "2026-12-28-new-android"))
        self.assertEqual(render_leaderboard.headline_regime("android", TASK, a), "warm")
        # prompt, reply and first token of the same passes
        self.assertEqual((a["prefill"], a["warm"], a["ttft"], a["warm_n"], a["prefill_regime"]), (110, 37, 182, 3, "warm"))
        self.assertEqual((a["cold_prefill"], a["cold_median"], a["cold_ttft"], a["cold_n"]), (82, 41, 244, 3))
        self.assertEqual(a["first_word"], 3005)

    def test_records_of_the_form_before_are_never_pooled_with_new_ones(self):
        old = [record(m, 1, 60, 30, 330, counted=None) for m in (20, 25, 30)]
        for both in (sum(NEW, []) + old, old + sum(NEW, [])):  # one sitting holds both, whichever ran last
            a = arm_row(rows(both, "2026-12-28-new-android"))
            self.assertEqual((a["warm"], a["prefill"], a["n"], a["cold_n"]), (37, 110, 6, 3))

    def test_the_form_before_keeps_its_numbers(self):
        # one pass, and LiteRT-LM's two iterations of the 1K text, whose first counted
        a = arm_row(rows([record(m, 1, 60 + m, 30, 330, counted=None) for m in range(3)], "2026-12-20-old-android"))
        self.assertEqual((render_leaderboard.headline_regime("android", TASK, a), a["cold_median"], a["prefill"]),
                         ("cold", 30, 61))
        old = [r for one in NEW for r in one]
        for r in old:
            del r["conditions"]["countedPass"]
        self.addCleanup(lambda: [r["conditions"].update(countedPass=2) for r in old])
        a = arm_row(rows(old, "2026-12-20-old-android"))
        self.assertEqual((render_leaderboard.headline_regime("android", TASK, a), a["prefill"], a["cold_median"]), ("cold", 82, 41))

    def test_the_launch_that_built_the_caches_is_out_with_both_passes(self):
        first = launch(0, (5, 20, 4000), (90, 30, 222), first_ever=True)
        a = arm_row(rows(first + NEW[1] + NEW[2], "2026-12-28-new-android"))
        self.assertEqual((a["warm_n"], a["cold_n"], a["warm"]), (2, 2, 37.5))

    def test_a_cell_without_a_whole_second_pass_has_no_number(self):
        only_first = [record(m, 1, 80, 40, 250) for m in range(3)]
        a = arm_row(rows(only_first, "2026-12-28-new-android"))
        self.assertEqual((render_leaderboard.headline_regime("android", TASK, a), a["warm"], a["prefill"]), ("warm", None, None))


class Anchor(unittest.TestCase):
    def usable(self, records):
        """session_check's number of usable runs of the phone's anchor in a folder that holds these records."""
        check = object.__new__(session_check.Check)
        check.name = "2026-12-28-dashboard-v1-s26-anchor-android"
        for r in records:
            r["model"]["id"] = "unsloth/Qwen3-0.6B-GGUF"
        return check.own_anchor_runs([(f"/r/{r['id']}.json", r) for r in records])

    def test_the_anchor_needs_the_pass_that_counts_too(self):
        def launches(second, counted=2):
            return [r for m in range(3) for r in (record(m, 1, 80, 40, 250, counted=counted), record(m, 2, 100, second(m), 200, counted=counted))]
        self.assertEqual(self.usable(launches(lambda m: 36)), 3)
        self.assertEqual(self.usable(launches(lambda m: 36 if m == 1 else None)), 1)
        self.assertEqual(self.usable([record(m, 1, 80, 40, 250) for m in range(3)]), 0)
        self.assertEqual(self.usable([record(m, 1, 80, 40, 250, counted=None) for m in range(3)]), 3, "one pass, as before")


class Anchors(unittest.TestCase):
    """The first row of every list on a phone is an anchor: Qwen3 0.6B's short chat, a cell of the page as well. The anchor phase
    before a night makes two passes a launch, the anchor row inside a list may make one."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    PHONES = {"s26": "SM-S942Q", "pixel11pro": "Pixel 11 Pro", "pixel8a": "Pixel 8a"}
    RUN = {"llama.cpp": "b13368", "litert-lm-gpu": "v0.21.0"}

    def sitting(self, phone, runtime, day, second=True, file=None, **changed):
        """Three launches of one night: a prompt of 80 and a reply of 40 in the first pass, 100 and 36 in the second."""
        records = [r for m in (0, 5, 10) for r in (launch(m, (80, 40, 250), (100, 36, 200), day=day, runtime=runtime) if second
                                                   else [record(m, 1, 80, 40, 250, day=day, runtime=runtime, counted=None)])]
        for r in records:
            r["device"]["modelIdentifier"] = self.PHONES[phone]
            r["engineVersion"] = changed.get("engine") or self.RUN[runtime]
            if file:
                r["model"].update(file=file, sha256="b" * 64)
        return rows(records, f"{day}-dashboard-v1-{phone}-{'anchor' if second else 'a'}-android")

    def read(self, all_rows):
        a = arm_row(all_rows)
        return a["date"], a["engine"], render_leaderboard.headline_state("android", TASK, a), a["warm"], a["prefill"]

    def test_a_first_reply_never_replaces_a_later_one_of_its_release(self):
        other = {"llama.cpp": "b13368-snapdragon", "litert-lm-gpu": "v0.21.0"}
        for phone in self.PHONES:
            for runtime, release in self.RUN.items():
                night = self.sitting(phone, runtime, "2026-12-28")
                want = ("2026-12-28", release, render_leaderboard.FULL_PASS, 36, 100)
                for name, changed in (("the same version, build and file", {}), ("another build of the version", {"engine": other[runtime]}),
                                      ("another file", {"file": "other.gguf"})):
                    later = self.sitting(phone, runtime, "2026-12-29", second=False, **changed)
                    with self.subTest(phone, runtime=runtime, later=name):
                        self.assertEqual(self.read(night + later), want)
                        self.assertEqual(self.read(later + night), want)

    def test_a_new_release_with_first_replies_alone_is_shown_as_that(self):
        # the newer one is the pinned one; an engine whose version is no release name (ONNX Runtime GenAI's) has the newest sitting
        for runtime, old, new in (("llama.cpp", "b13100", "b13368"), ("litert-lm-gpu", "v0.20.0", "v0.21.0"),
                                  ("onnxruntime-genai-cpu", "onnxruntime-genai 0.17.0 (aar)", "onnxruntime-genai 0.18.0 (aar)")):
            with self.subTest(runtime):
                night = self.sitting("pixel8a", runtime, "2026-12-28", engine=old)
                got = arm_row(night + self.sitting("pixel8a", runtime, "2026-12-29", second=False, engine=new))
                self.assertEqual((got["engine"], got["cold_median"], got["warm"]), (new, 40, None))
                self.assertTrue(render_leaderboard.first_full_pass("android", TASK, got))
                # and its own first night with two passes takes its place
                got = self.read(night + self.sitting("pixel8a", runtime, "2026-12-29", second=False, engine=new)
                                + self.sitting("pixel8a", runtime, "2026-12-30", engine=new))
                self.assertEqual(got, ("2026-12-30", new, render_leaderboard.FULL_PASS, 36, 100))

    def test_a_sitting_after_a_full_pass_of_its_own_is_no_first_reply(self):
        # llama-bench names no counted pass: its runs follow a full pass, and the newest sitting stands
        task = "native-benchmark-1024x256"
        two = [r for m in (0, 5, 10) for r in launch(m, (80, 40, 250), (100, 36, 200), task=task)]
        bench = [record(m, 1, 120, 38, 0, day="2026-12-29", task=task, counted=None) for m in (0, 5, 10)]
        for r in two + bench:
            r["metrics"].update(promptTokenCount=1024, generatedTokenCount=256)
        for r in bench:
            r["metrics"]["coldRun"] = False
        a = arm_row(rows(two, "2026-12-28-two-android") + rows(bench, "2026-12-29-bench-android"))
        self.assertEqual((a["date"], a["warm"], a["prefill"]), ("2026-12-29", 38, 120))

    def test_the_anchor_of_a_list_is_the_anchor_of_the_night(self):
        """The same model, file, processor and build, so that both are runs of one cell; else the row is named here."""
        with open(os.path.join(self.ROOT, "ops", "dashboard-v1", "schedule.json")) as fh:
            schedule = json.load(fh)

        def lists(o):
            if isinstance(o, (dict, list)):
                return [x for v in (o.values() if isinstance(o, dict) else o) for x in lists(v)]
            return [o] if isinstance(o, str) and o.endswith(".cells") and os.path.exists(os.path.join(self.ROOT, o)) else []

        def anchors(path):
            with open(os.path.join(self.ROOT, path)) as fh:
                for n, line in enumerate(fh, 1):
                    words = line.split("#")[0].split()
                    if words[:1] == ["android"] and "anchor=1" in words:
                        yield n, (*words[1:4], *sorted(w for w in words[4:] if w.startswith(("backend=", "engine-build=", "file=", "context-tokens="))))
        night, odd = {row for _, row in anchors(schedule["anchors"])}, []
        for phone in self.PHONES:
            found = lists(schedule["devices"][phone]) + lists((schedule.get("for_now") or {}).get("devices", {}).get(phone, {}))
            self.assertTrue(found, phone)
            odd += [f"{phone} {path}:{n} {' '.join(row)}" for path in sorted(set(found)) for n, row in anchors(path) if row not in night]
        self.assertEqual(odd, [])


class Clocks(unittest.TestCase):
    def test_a_pass_is_judged_by_its_own_ceilings(self):
        # the ceiling fell in pass 1 and was back for pass 2: the record's flag and its fall are the pass's
        first = record(0, 1, 80, 40, 250, capped=True, pass_clocks=LOW)
        second = dict(record(0, 2, 100, 36, 200), conditions={**record(0, 2, 1, 1, 1)["conditions"], "cpuMaxFreqMHz": LOW})
        got = rows([first, second], "2026-12-28-new-android")
        self.assertEqual([(r["cpu_capped"], r["cpu_cap_drop_pct"], r["cpu_cap_start_drop_pct"]) for r in got],
                         [("true", "50.0", "0.0"), ("false", "0.0", "0.0")])

    def test_the_start_is_the_launchs(self):
        # an order on a phone's CPU asks for a free clock when the launch starts (same-state-rule), not when its pass does
        for launch_start, pass_start, want in ((2371.2, 4742.4, "50.0"), (4742.4, 4600.1, "0.0")):
            r = record(0, 2, 100, 36, 200, pass_clocks={"policy6": {**FULL["policy6"], "start": pass_start, "min": pass_start}})
            r["conditions"]["cpuMaxFreqMHz"] = {"policy6": {**FULL["policy6"], "start": launch_start, "min": 2371.2}}
            self.assertEqual(rows([r], "2026-12-28-new-android")[0]["cpu_cap_start_drop_pct"], want)

    def test_a_log_without_times_keeps_the_launchs(self):
        r = record(0, 2, 100, 36, 200, capped=True)
        del r["conditions"]["cpuMaxFreqPassMHz"]
        got = rows([r], "2026-12-28-new-android")[0]
        self.assertEqual((got["cpu_capped"], got["cpu_cap_drop_pct"]), ("true", "50.0"))


class Dashboard(unittest.TestCase):
    CELLS = f"android llama.cpp org/model {TASK} context-tokens=2048\nandroid litert-lm org/model {TASK} backend=cpu context-tokens=2048\n"

    def render(self, all_rows):
        with tempfile.TemporaryDirectory(prefix="second-pass-") as tmp:
            summary = os.path.join(tmp, "device-runs.csv")
            with open(summary, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(all_rows[0]))
                w.writeheader()
                w.writerows(all_rows)
            cells = os.path.join(tmp, "fixture.cells")
            with open(cells, "w") as fh:
                fh.write(self.CELLS)
            with patch.object(render_dashboard, "SUMMARY_CSV", summary), patch.object(render_dashboard, "ROOT", tmp):
                today = datetime.date(2026, 12, 28)
                out, _ = render_dashboard.build(cells, os.path.join(tmp, "no-schedule.json"), 10, today)
                return {c["arm"]: c for c in out}, render_dashboard.render_md(out, cells, 10, today)

    def test_a_new_cell_reads_warm_beside_an_old_cold_one(self):
        old = [record(m, 1, 60, 30, 330, day="2026-12-20", runtime="litert-lm-cpu", counted=None) for m in (0, 5, 10)]
        out, md = self.render(rows(sum(NEW, []), "2026-12-28-new-android") + rows(old, "2026-12-20-old-android"))
        new, before = out["llama.cpp"], out["litert-lm-cpu"]
        self.assertEqual((new["regime"], new["decode_tps"], new["prefill_tps"], new["ttft_ms"], new["n"]), ("warm", 37, 110, 182, 3))
        self.assertEqual((new["cold_tps"], new["cold_prefill_tps"], new["cold_ttft_ms"], new["start_to_first_word_ms"]),
                         (41, 82, 244, 3005))
        self.assertEqual((before["regime"], before["decode_tps"], before["prefill_tps"], before["n"]), ("cold", 30, 60, 3))
        self.assertEqual((before["cold_tps"], before["cold_prefill_tps"], before["cold_ttft_ms"]), (None, None, None))
        self.assertIn("37.0 (warm)", md)

    def test_a_cell_without_a_valid_second_pass_says_so_and_shows_no_first_pass(self):
        def cell(second):
            out, md = self.render(rows([record(m, 1, 80, 40, 250) for m in range(3)] + second, "2026-12-28-new-android"))
            return out["llama.cpp"], md
        c, md = cell([])
        self.assertEqual((c["status"], c["reason"], c["decode_tps"], c["prefill_tps"]),
                         ("no-decode", "no valid later pass: 3 launches have a valid first one", None, None))
        self.assertIn("— (no valid later pass: 3 launches have a valid first one)", md)
        # every second pass ran under a ceiling past the line: the cell shows their middle with that note, and still not the first
        # passes' rate
        c, md = cell([record(m, 2, 100, 36, 200, capped=True, pass_clocks=LOW) for m in range(3)])
        self.assertEqual((c["status"], c["decode_tps"], c["prefill_tps"]), ("measured", 36, 100))
        self.assertIn(render_leaderboard.CEILING_NOTE, md)


class RecordsThatAreDue(unittest.TestCase):
    def test_a_launch_that_counts_its_second_pass_leaves_two(self):
        import dashboard_job
        due = lambda arm, task, platform: dashboard_job.per_launch({"runtime": arm, "task": task, "opts": {}}, platform)  # noqa: E731
        self.assertEqual([due(arm, TASK, "android") for arm in ("litert-lm", "llama.cpp", "onnxruntime-genai", "executorch")], [2, 2, 2, 2])
        self.assertEqual(due("litert-lm", "native-benchmark-1024x256", "android"), 1)
        self.assertEqual([due("llama.cpp", TASK, platform) for platform in ("mac", "iphone")], [1, 1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
