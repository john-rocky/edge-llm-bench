#!/usr/bin/env python3
"""Tests for same_way: a runtime is held against its own past only where both numbers were measured in the same way.

One test for each place that makes such a comparison. In each the only thing that differs is what the bench itself chose, and the
number moves far more than any limit; a control beside it makes the same step without that change, which has to be told.

  python3 scripts/test_same_way.py
"""
import contextlib
import csv
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "history_page")]
import build_summary  # noqa: E402
import device_system  # noqa: E402
import history  # noqa: E402
import news  # noqa: E402
import page  # noqa: E402
import regression_rule  # noqa: E402
import regression_watch as watch  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard as judge  # noqa: E402
import same_way  # noqa: E402
import sitting_facts  # noqa: E402
import test_history_page as pages  # noqa: E402

STAMP = "2026-08-android-cli-v1"
APPLE = "2026-07-30-protocol-r4"
IPHONE = {"device.modelIdentifier": "iPhone19,2", "device.systemName": "iOS", "device.systemVersion": "27.2 (24C100)", "device.ddp": None, "conditions.ddp": None}
MAC = {"device.modelIdentifier": "Mac16,9", "device.systemName": "macOS", "device.systemVersion": "Version 27.0 (Build 26A428)", "device.ddp": None, "conditions.ddp": None}
FORCED, CHAT = "native-benchmark-1024x256", "short-chat"

# what the bench changed: (arm, task, the record before, the record after, what a reader is told)
CHANGES = {
    "fixed prompt": ("litert-lm-gpu", FORCED, {}, {"metrics.harnessStamp": STAMP + "+text-prompt", "conditions.nativePrompt": "text"},
                     "LiteRT-LM reads a text instead of filling the prompt with one token."),
    "cores": ("litert-lm-cpu", FORCED, {"conditions.cpuAffinity": "taskset 7c"}, {"conditions.cpuAffinity": "none"},
              "On any core; before, cores 2 to 6 only."),
    "file of the release": ("llama.cpp", FORCED, {"engineVersion": "b13368"}, {"engineVersion": "b13368-snapdragon"},
                            "The release's file for Snapdragon phones; before, the release's plain file."),
    "file of the release, on the next release": ("llama.cpp", FORCED, {"engineVersion": "b13368"}, {"engineVersion": "b13642-snapdragon"},
                                                 "The release's file for Snapdragon phones; before, the release's plain file."),
    "programs that a switch adds": ("llama.cpp-gpu", FORCED, {"engineVersion": "b13642-snapdragon"},
                                    {"engineVersion": "b13642-snapdragon", "conditions.openclFaGmem": ["kernel_flash_attn_gmem", "kernel_flash_attn_gmem_decode"]},
                                    "Attention in the GPU's on-chip memory (GGML_OPENCL_FA_GMEM): on; before, off."),
    "model folder threads": ("onnxruntime-genai", FORCED,
                             {"conditions.threads": "engine default", "conditions.intraOpThreads": 2, "conditions.threadsChosenBy": "model"},
                             {"conditions.threads": "engine default", "conditions.intraOpThreads": 6, "conditions.threadsChosenBy": "model"},
                             "6 threads; before, 2 threads."),
    "threads": ("executorch-xnnpack", FORCED, {"conditions.threads": 9}, {"conditions.threads": 4}, "4 threads; before, 9 threads."),
    "threads, told by the stamp too": ("executorch-xnnpack", FORCED, {"conditions.threads": 9},
                                       {"conditions.threads": 4, "metrics.harnessStamp": STAMP + "+threads-4"}, "4 threads; before, 9 threads."),
    "Mac ExecuTorch threads": ("executorch-xnnpack", CHAT,
                               {**MAC, "conditions.cpuThreads": 16, "metrics.harnessStamp": "executorch-mac-v1-2026-10-08+passes"},
                               {**MAC, "conditions.cpuThreads": 8, "metrics.harnessStamp": "executorch-mac-v1-2026-10-08+passes+threads-8"},
                               "8 threads; before, 16 threads."),
    "an option": ("llama.cpp", FORCED, {"conditions.engineCommand": "./llama-bench -m x.gguf"},
                  {"conditions.engineCommand": "./llama-bench -m x.gguf -ub 60"}, "The prompt goes in steps of 60 tokens; before, 512 tokens."),
    "the rest before the pass that counts": ("litert-lm-cpu", FORCED, {}, {"conditions.restBeforeSecondPassSeconds": 120},
                                             "120 seconds of rest ahead of the pass that counts; before, no rest between the passes."),
    "program": ("litert-lm-cpu", FORCED, {"conditions.engineCommand": "A=b ./litert_lm_main --x"},
                {"conditions.engineCommand": "A=b /data/local/tmp/litert_lm_advanced_main --x"},
                "Run by litert_lm_advanced_main; before, litert_lm_main."),
    "room for tokens": ("litert-lm-cpu", CHAT, {**IPHONE, "conditions.contextTokens": 672}, {**IPHONE, "conditions.contextTokens": 2048},
                        "Room for 2,048 tokens; before, 672 tokens."),
    "one engine for all passes": ("litert-lm", FORCED, {**MAC, "metrics.harnessStamp": APPLE},
                                  {**MAC, "metrics.harnessStamp": APPLE + "+litert-one-engine"},
                                  "What counts is a pass after a full one in the same program; before, a pass on a newly loaded model."),
    "a word in the stamp": ("llama.cpp", CHAT, {**MAC, "metrics.harnessStamp": APPLE + "+llama-swa-window+chat-ctx-2048"},
                            {**MAC, "metrics.harnessStamp": APPLE + "+llama-swa-window+llama-clear-cells+chat-ctx-2048"},
                            "Our program no longer fills llama.cpp's whole cache with zeros before each prompt, which was inside the time to "
                            "the first token."),
}
PIXEL = {"device.modelIdentifier": "Pixel 11 Pro", "device.systemVersion": "17", "device.ddp": None, "conditions.ddp": None}
CALLS = ("aster", "lower", "igher", "ess memory", "ore memory", "nothing changed")
AFTER = " The numbers before and after this day are not compared."


def set_in(record, edits):
    for path, value in edits.items():
        *way, last = path.split(".")
        at = record
        for key in way:
            at = at.setdefault(key, {})
        if value is None:
            at.pop(last, None)
        else:
            at[last] = value


class Case(unittest.TestCase):
    def setUp(self):
        self.start()
        for thing, name, value in ((news.changed, "place_limit", lambda *where: 5.0), (news.changed, "known", lambda *where: True),
                                   (judge, "_first_steps", lambda: judge.prompt_clock.FirstSteps([], judge.pass_state, judge.logical_model))):
            patch = unittest.mock.patch.object(thing, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, arm="litert-lm"):
        """An empty results folder, for the next case of a test."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch, self.results = scratch.name, pages.Results(scratch.name)
        self.subject = "llama.cpp" if arm.startswith("llama") else "ExecuTorch" if arm.startswith("exec") else "litert-lm"
        if arm.startswith("onnxruntime-genai"):
            self.subject = "ONNX Runtime"

    def night(self, day, arm, version, decode, prompt, task, edits, **options):
        name = self.results.session(day, [(arm, version, decode, prompt, {"task": task, **options})], run=day)
        folder = os.path.join(self.results.path, "raw", name, "app-path-android")
        for file in os.listdir(folder):
            with open(os.path.join(folder, file)) as fh:
                record = json.load(fh)
            set_in(record, {"metrics.harnessStamp": STAMP, **edits})
            with open(os.path.join(folder, file), "w") as fh:
                json.dump(record, fh)
        return name

    def history(self, arm, task, before, after, versions=None, times=(0.5, 0.5), nights=2):
        """Five sessions in one way, then `nights` in the other, with speeds `times` as high. -> the names of the folders."""
        first, (old, new) = datetime.date(2026, 12, 7), versions or [x.get("engineVersion", "v0.21.0") for x in (before, after)]
        return ([self.night(str(first + datetime.timedelta(days=3 * n)), arm, old, 100 * (1 + 0.005 * (n % 3 - 1)), 1000, task, before) for n in range(5)]
                + [self.night(str(datetime.date(2026, 12, 24) + datetime.timedelta(days=n)), arm, new, 100 * times[0], 1000 * times[1], task, after)
                   for n in range(nights)])

    def bench(self, command):
        with contextlib.redirect_stdout(io.StringIO()):
            return history.main([command, "--subject", self.subject, "--results", self.results.path])

    def digest(self):
        code = self.bench("digest")
        with open(os.path.join(self.results.path, "page", "digest.txt")) as text, open(os.path.join(self.results.path, "page", "changes.json")) as found:
            return code, text.read(), json.load(found)

    def page(self):
        self.bench("page")
        with open(os.path.join(self.results.path, "page", "index.html")) as fh:
            return fh.read().replace("&#x27;", "'")

    def rows(self):
        path, _ = build_summary.build_device(raw_dirs=[os.path.join(self.results.path, "raw")], out_dir=os.path.join(self.scratch, "summary"))
        with open(path, newline="") as fh:
            return list(csv.DictReader(fh))

    def points(self):
        """One point for each folder, in time order, as the weekly watch has them."""
        found = {}
        for r in self.rows():
            found.setdefault(r["campaign"], []).append(r)
        out = []
        for campaign, rows in sorted(found.items()):
            a = judge.arm_row(rows)
            out.append({**watch.point_of(rows), "campaign": os.path.basename(campaign), "sitting": campaign, "engine": a["engine"], "status": "measured",
                        "units": [], "decode_tps": a["warm"] or a["cold_median"], "prefill_tps": a["prefill"], "mem_peak_mb": a["mem_peak"], "vs_prev": {}})
        return out


class EveryPlace(Case):
    def test_cpu_cache_breaks_a_series_with_or_without_a_release(self):
        for system, version in (("Linux", "v0.20.0"), ("Windows", "v0.21.0")):
            with self.subTest(system=system):
                self.start()
                before = {"device.systemName": system, "device.systemVersion": "6.8.0" if system == "Linux" else "10.0.26200.1",
                          "device.systemBuild": "one", "platform": system.lower(), "conditions.backend": "cpu",
                          "metrics.harnessStamp": "weekly" if system == "Linux" else "compare-windows"}
                after = {**before, "conditions.engineCache": {"xnnpackWeightCache": "loaded", "gpuCache": "absent"}}
                if system == "Linux":
                    after["metrics.harnessStamp"] += "+cpu-weight-cache"
                names = self.history("litert-lm-cpu", "native-benchmark-1024x256", before, after,
                                     versions=("v0.20.0", version), nights=1)
                rows = self.rows()
                old, new = self.points()[-2:]
                doc = same_way.own_past(rows)
                cell = tuple(rows[0][key] for key in same_way.CELL)
                for metric in same_way.METRICS:
                    changes = same_way.changes(old, new, metric)
                    self.assertEqual(same_way.sentence("2026-12-24", changes),
                                     "Measured in a new way since 24 December 2026: LiteRT-LM now loads its CPU weight cache "
                                     "and the launch that wrote it does not count." + AFTER)
                    allowed, why = same_way.may_compare(doc, cell, names[-2], names[-1], metric)
                    self.assertFalse(allowed)
                    self.assertIn("CPU weight cache", why)
                cell_info = dict(zip(same_way.CELL, cell), status="measured", arm=cell[2], regime="warm",
                                 device_display=system, model="m", context_tokens="", file=None)
                history_rows = render_dashboard_html.history_rows([cell_info], os.path.join(self.scratch, "summary", "device-runs.csv"),
                                                                  [os.path.join(self.results.path, "raw")])
                self.assertEqual(history_rows[-1]["new_way"], same_way.sentence("2026-12-24", changes))
                if system == "Windows":
                    self.assertEqual(watch.measured_beside([dict(p, sitting="s") for p in (old, new)], "v0.20.0", version), [])
                loaded = [r for r in rows if "CPU weight cache=loaded" in r["run_settings"]]
                self.assertTrue(loaded)
                if system == "Linux":
                    self.assertIn(judge.cpu_weights.NOTE, judge.beside_words(judge.arm_row(loaded), "warm"))
                built = [dict(r, first_ever="True", run_settings="CPU weight cache=built", decode_tps="9999",
                              prefill_tps="9999", mem_resident_peak_mb="9999", ttft_ms="9999", start_to_first_word_ms="9999") for r in loaded]
                self.assertEqual(same_way.way(loaded, judge.arm_row(loaded)), same_way.way(built + loaded, judge.arm_row(built + loaded)))
                for key in ("warm", "cold_median", "prefill", "ttft", "mem_peak", "first_word"):
                    self.assertIsNone(judge.cell_row(built).get(key))
                    self.assertEqual(judge.cell_row(built + loaded).get(key), judge.cell_row(loaded).get(key))

    def test_the_page_and_the_text_of_the_week_say_what_changed_and_call_nothing(self):
        """The text's exit code 10 is what sends a notice: 0 here."""
        for name, (arm, task, before, after, words) in CHANGES.items():
            for nights in (1, 2):
                with self.subTest(name, nights=nights):
                    self.start(arm)
                    self.history(arm, task, before, after, nights=nights)
                    code, text, changes = self.digest()
                    self.assertEqual((code, changes["cells"], changes["open"], changes["tell"]), (0, [], [], False), text)
                    said = f"Measured in a new way since 24 December 2026: {words}{AFTER}"
                    self.assertIn(said, self.page())
                    self.assertEqual(said in text, nights == 1, text)       # told once
                    self.assertEqual({(c["since"], c["metric"]) for c in changes["new_way"]} >= {("2026-12-24", "decode_tps")}, nights == 1)
                    self.assertEqual([w for w in CALLS if w in text], ["nothing changed"] if nights == 2 else [], text)

    def test_the_same_step_without_a_change_of_ours_is_told(self):
        for name, (arm, task, before, _, _) in CHANGES.items():
            with self.subTest(name):
                self.start(arm)
                self.history(arm, task, before, before)
                _, text, changes = self.digest()
                self.assertTrue(changes["cells"] or changes["open"] or changes["still"], text)
                self.assertEqual(changes["new_way"], [])

    def test_a_new_version_measured_in_a_new_way_is_named_and_not_judged(self):
        arm, task, before, after, _ = CHANGES["cores"]
        self.history(arm, task, before, after, versions=("v0.20.0", "v0.21.0"), times=(3, 3), nights=1)
        code, text, changes = self.digest()
        self.assertEqual((code, changes["cells"], [v["version"] for v in changes["new_versions"]]), (0, [], ["v0.21.0"]), text)
        self.assertIn("Not comparable with v0.20.0: LiteRT-LM v0.21.0", text)
        self.assertIn("measured in a new way: on any core; before, cores 2 to 6 only", text)

    def test_what_a_maker_changed_is_still_told(self):
        arm, task, before, _, _ = CHANGES["cores"]
        self.history(arm, task, before, before, versions=("v0.20.0", "v0.21.0"), times=(1, 3), nights=1)
        code, text, changes = self.digest()
        self.assertEqual((code or bool(changes["open"]), "v0.21.0" in text), (True if changes["open"] else 10, True), text)
        self.assertEqual(changes["not_comparable"], [])

    def test_older_windows_package_records_read_like_comparisons(self):
        def settings(stamp, **conditions):
            return same_way.settings_of(dict(platform="windows", runtime="litert-lm-cpu", metrics=dict(harnessStamp=stamp),
                                             conditions=conditions))
        loaded = settings("compare-windows", engineCache={"xnnpackWeightCache": "loaded"})
        self.assertIn("CPU weight cache=loaded", loaded)
        self.assertEqual(settings("cli+package", weightCache="kept", weightCacheBuilt=False), loaded)
        self.assertEqual(settings("cli+package+weight-cache-kept"), loaded)
        self.assertEqual(settings("cli+package", weightCache="none"), settings("compare-windows"))
        self.assertIn("CPU weight cache=built", settings("cli+package", weightCache="kept", weightCacheBuilt=True))
        self.assertIn("CPU weight cache=absent", settings("cli+package", weightCache="kept", engineCache={"xnnpackWeightCache": "absent"}))

    def test_windows_package_cache_change_is_no_version_change(self):
        for day, cache, version in ((21, "none", "v0.20.0"), (22, "kept", "v0.20.0"), (23, "kept", "v0.21.0")):
            self.night(f"2026-12-{day}", "litert-lm-cpu", version, 100, 1000, FORCED,
                       {"device.systemName": "Windows", "device.modelIdentifier": "fixture", "device.systemVersion": "10.0.26100.1",
                        "metrics.harnessStamp": "cli+package", "conditions.weightCache": cache})
        off, kept, newer = self.points()
        for metric in same_way.METRICS:
            for point in (kept, newer):
                self.assertIn("weight cache", same_way.reason(off, point, metric))
            self.assertFalse(same_way.apart(kept, newer, metric))

    def test_the_memory_of_a_launch_that_builds_the_weight_cache_is_compared_with_its_like_only(self):
        """Until 19 December a launch on the Mac found the cache that the one before it had left, then the runner deleted it each time, and since the
        records say which it was the first launch builds it and is left out."""
        for day, memory, edits in (("2026-12-10", 900.0, {}), ("2026-12-13", 900.0, {}), ("2026-12-20", 1400.0, {}), ("2026-12-21", 1400.0, {}),
                                   ("2026-12-24", 900.0, {"metrics.firstEver": False})):
            self.night(day, "litert-lm", "v0.20.0", 100, 1000, CHAT, {**MAC, **edits}, memory=memory)
        left, _, deleted, again, kept = self.points()
        apart = [bool(same_way.changes(a, b, "mem_peak_mb")) for a, b in ((left, deleted), (deleted, again), (again, kept), (left, kept))]
        self.assertEqual(apart, [True, False, True, False])
        self.assertEqual(same_way.changes(again, kept, "mem_peak_mb"), ["each launch found the model's weights prepared; before, prepared the model's weights anew"])
        self.assertEqual(same_way.changes(again, kept), [])      # no speed depends on it
        self.night("2026-12-25", "litert-lm", "v0.21.0", 100, 1000, CHAT, {**MAC, "metrics.firstEver": False}, memory=600.0)
        _, text, changes = self.digest()        # a version that takes less with the cache in place is held against the one before it
        self.assertEqual((changes["not_comparable"], [c["metric"] for c in changes["cells"] + changes["open"]]), ([], ["mem_peak_mb"]), text)

    def test_the_second_pass_is_not_held_against_the_first_even_under_the_old_stamp(self):
        arm, task, first, second = "litert-lm-cpu", "long-context-1024-gen256", {"metrics.coldRun": True}, {"conditions.countedPass": 2, "conditions.iterationIndex": 2}
        self.history(arm, task, first, second, times=(0.5, 3))
        code, text, changes = self.digest()
        self.assertEqual((code, changes["cells"], changes["open"]), (0, [], []), text)
        state = "what counts is a pass after a full one in the same program; before, the first pass of a new program"
        old = {"way": {"state": "first pass"}, "prompt": "", "harness": STAMP, "regime": "cold"}
        new = {"way": {"state": "after a full pass"}, "prompt": "", "harness": STAMP, "regime": "warm"}
        for metric in ("decode_tps", "prefill_tps", "ttft_ms"):
            self.assertEqual(same_way.changes(old, new, metric), [state])
        self.assertEqual(same_way.changes(old, new, "mem_peak_mb"), [])         # the memory is that of the whole launch
        stamped = {**new, "harness": STAMP + "+two-pass"}
        self.assertEqual(same_way.changes(old, stamped), same_way.changes(old, new))        # the stamp says the same thing once more: told once
        self.assertEqual(same_way.changes(new, stamped), [])        # a launch that did so before the stamp had the word
        rested = {**stamped, "way": {**stamped["way"], "rest": "120"}}
        self.assertEqual(same_way.changes(new, rested), ["120 seconds of rest ahead of the pass that counts; before, no rest between the passes"])
        self.assertTrue(same_way.changes(stamped, {**new, "harness": STAMP + "+four-pass"}))      # the middle of passes 2 to 4 is another number

    def test_the_same_release_with_a_text_has_no_drop(self):
        import drops
        arm, task, before, after, _ = CHANGES["fixed prompt"]
        names = self.history(arm, task, before, after, nights=1)
        row = self.rows()[-1]
        series = dict(device=row["device"], model_id=row["model_id"], arm=arm, task=task)
        ask = drops.reader(self.results.path)
        for metric, value in (("prefill_tps", 500), ("decode_tps", 50)):
            result = ask(series, names[-1], "v0.21.0", metric, value, "v0.21.0")
            self.assertFalse(result["worse"])
            self.assertNotIn("no such number", result["words"])
            self.assertIn(result["word"], (drops.NONE, "not compared"))

    def test_the_weekly_watch_compares_across_no_change(self):
        metrics = {"decode_tps": "higher", "prefill_tps": "higher", "mem_peak_mb": "lower"}
        for name, (arm, task, before, after, words) in CHANGES.items():
            with self.subTest(name):
                self.start(arm)
                names = self.history(arm, task, before, after, nights=1)
                points = self.points()
                watch.link_previous(points, tuple(metrics), metrics)
                if name == "fixed prompt":
                    self.assertIsNone(points[-1]["vs_prev"]["prefill_tps"]["pct"])
                step = points[-1]["vs_prev"]["decode_tps"]
                self.assertEqual((step["pct"], step["prev_campaign"], points[-2]["vs_prev"]["decode_tps"]["prev_campaign"]), (None, None, names[-3]))
                series = [{"device": "d", "model": "m", "task": task, "backend": "b", "points": points}]
                (told,) = {b["said"] for b in watch.way_breaks(series) if "decode_tps" in b["metrics"]}
                self.assertEqual(told, f"Measured in a new way since 24 December 2026: {words}{AFTER}")

    def test_the_weekly_watch_asks_from_the_nearest_point_back(self):
        """Five points that are alike, each of which asks only the one before it. The sixth was measured in another way: it asks them all and finds none."""
        arm, task, before, after, _ = CHANGES["cores"]
        names = self.history(arm, task, before, after, nights=1)
        points = self.points()
        with unittest.mock.patch.object(same_way, "apart", wraps=same_way.apart) as asked:
            watch.link_previous(points, ("decode_tps",), {"decode_tps": "higher"})
        self.assertEqual([None, *names[:4], None], [p["vs_prev"]["decode_tps"]["prev_campaign"] for p in points])
        self.assertEqual(4 + 5, asked.call_count)

    def test_cores_that_the_engine_took_itself_are_no_setting_of_ours(self):
        """LiteRT-LM binds itself to cores on Google's chips, whatever mask the bench starts it with. Other cores under the same mask are the
        choice of its new release and stay in the comparison; a night whose record does not say where it ran cuts nothing."""
        google = {"device.modelIdentifier": "Pixel 11 Pro", "device.soc": "Tensor G6", "conditions.cpuMaxFreqMHz": {"0": {"cpus": "0-8"}}}
        moved = ["on cores 4 to 8 only; before, cores 2 to 6 only"]
        for mask, before, then, after, told in (("7c", "2-6", "none", "2-6", []), ("7c", "4-8", "none", "4-8", []), ("7c", "2-6", "none", "4-8", moved),
                                                ("f0", "4-7", "f0", "4-8", []), ("f0", None, "f0", "4-8", []), ("7c", None, "none", "2-6", [])):
            self.start()
            self.history("litert-lm-cpu", FORCED, {**google, "conditions.cpuAffinity": f"taskset {mask}", "conditions.cpusAllowedList": before},
                         {**google, "conditions.cpuAffinity": then if then == "none" else f"taskset {then}", "conditions.cpusAllowedList": after}, nights=1)
            self.assertEqual(same_way.changes(*self.points()[-2:]), told, (mask, before, then, after))


    def test_a_number_that_moved_is_told_though_nobody_wrote_the_system_down(self):
        """./bench compare and the session check take a number far from its last one for a doubt. No update of the system explains a run on another processor, so it is named beside the numbers."""
        def sitting(day, prompt, system):
            self.night(day, "litert-lm", "v0.21.0", 100, prompt, "long-context-1024-gen256", {**MAC, "device.systemVersion": system})
            return [r for r in self.rows() if day in r["campaign"]]
        for before, after, told in ((None, None, True), ("27.0 (Build 26A428)", None, True), ("27.0 (Build 26A428)", "27.1 (Build 26B12)", True)):
            with self.subTest(before=before, after=after):
                self.start()
                old = sitting("2026-12-20", 1000, before)
                found = sitting_facts.moved_alike("mac", "long-context-1024-gen256", sitting("2026-12-22", 3000, after), old)
                self.assertEqual((bool(found), {update for *_, update in found}), (told, {"the Mac's system was updated in between (macOS 27.0 to macOS 27.1)" if after and "27.1" in after else ""}))

    def test_the_speed_of_a_short_prompt_is_shown_and_never_called(self):
        """40 % lower on two nights with a prompt of 19 tokens: both numbers and one reason. 20 % lower with a text of 1,000 tokens: slower."""
        said = "a prompt of 19 tokens is too short to judge its speed; the 1K text decides"
        for task, times, called in ((CHAT, 0.6, False), (CHAT, 1.7, False), ("long-context-1024-gen256", 0.8, True)):
            with self.subTest(task=task, times=times):
                self.start()
                for day in ("2026-12-01", "2026-12-04"):
                    self.night(day, "litert-lm", "v0.20.0", 100, 1000, task, MAC)
                self.history("litert-lm", task, MAC, MAC, versions=("v0.20.0", "v0.21.0"), times=(1, times))
                code, text, changes = self.digest()
                found = {k: [c for c in changes[k] if c["metric"] == "prefill_tps"] for k in ("cells", "open")}
                self.assertEqual((len(found["cells"]), len(found["open"]), code), (1, 0, 10) if called else (0, 0, 0), text)      # the week's page has no such speed at all
                old, *_, new = points = self.points()
                note = same_way.step_note(old, new, "prefill_tps") or {}
                self.assertEqual((note.get("said"), same_way.changes(old, new, "prefill_tps")), (None if called else said, []))
                self.assertEqual(same_way.step_note(old, new), None)       # the reply speed is judged as before
                self.assertEqual(same_way.reason(old, new, "ttft_ms"), "" if called else
                                 f"{same_way.NOT_CALLED} A prompt of 19 tokens is too short to judge the time to its first token; the 1K text decides.")
                watch.link_previous(points, tuple(METRICS), METRICS)
                regression_rule.apply_verdicts([{"device": "d", "backend": "GPU", "task": task, "model_id": "m", "points": points}], tuple(METRICS))
                step = next(p["vs_prev"]["prefill_tps"] for p in points if (p["vs_prev"].get("prefill_tps") or {}).get("engine_changed"))
                self.assertEqual((step["regression"], step["confirmed"], round(step["pct"])), (called, called, round(100 * times - 100)))
                self.assertEqual((step["note"] or {}).get("said"), None if called else said)

    def test_one_version_in_a_short_chat_is_not_called_against_itself_either(self):
        self.history("litert-lm", CHAT, MAC, MAC, versions=("v0.21.0", "v0.21.0"), times=(1, 0.6))
        code, text, changes = self.digest()
        self.assertEqual((code, [c for k in ("cells", "open") for c in changes[k] if c["metric"] == "prefill_tps"]), (0, []), text)

    def test_a_short_question_whose_prompt_speed_moved_is_named_where_nothing_changed(self):
        """Not calling it is right, for a few tokens are too few. "Nothing changed" alone would not be."""
        said = "not judged: 1 prompt speed of a short question that moved by more than 5 %"
        for prompt, named in ((0.6, True), (1.4, True), (0.97, False)):
            with self.subTest(prompt=prompt):
                self.start()
                self.history("litert-lm", CHAT, MAC, MAC, versions=("v0.21.0", "v0.21.0"), times=(1, prompt), nights=1)
                code, text, changes = self.digest()
                self.assertEqual((code, said in text.replace("\u00a0", " "), changes["tell"]), (0, named, False), text)
                self.assertIn("nothing changed", text)

    def test_a_build_of_ones_own_in_a_short_chat_is_not_called_against_itself(self):
        """Its label stays and it is built anew: what it read the night before is held against it, but not the speed of a prompt of a few words."""
        own = "own-main-0a1b2c3-1234abcd"
        self.history("litert-lm", CHAT, MAC, MAC, versions=(own, own), times=(0.6, 0.6), nights=1)
        _, text, changes = self.digest()
        named = {c["metric"] for found in changes.values() if isinstance(found, list) for c in found if isinstance(c, dict) and "metric" in c}
        self.assertEqual(named & {"decode_tps", "prefill_tps"}, {"decode_tps"}, text)

    def test_a_night_is_not_held_back_for_what_the_bench_changed(self):
        """scripts/session_check.py keeps a Mac's or iPhone's night from the page where a cell moved on the same build, and ./bench compare
        gives such a number no order."""
        stamp, later = "+llama-swa-window+chat-ctx-2048", "+llama-swa-window+llama-clear-cells+chat-ctx-2048"
        for after, held in ((stamp, True), (later, False)):
            self.start("llama.cpp")
            self.history("llama.cpp", "long-context-1024-gen256", {**MAC, "metrics.harnessStamp": APPLE + stamp}, {**MAC, "metrics.harnessStamp": APPLE + after}, nights=1)
            nights = {}
            for r in self.rows():
                nights.setdefault(r["campaign"], []).append(r)
            before, mine = (nights[name] for name in sorted(nights)[-2:])
            found = sitting_facts.moved_alike("mac", "long-context-1024-gen256", mine, before)
            self.assertEqual("reply speed" in [what for what, *_ in found], held)

    def test_two_versions_side_by_side_are_a_pair_only_where_both_ran_alike(self):
        arm, task, before, after, _ = CHANGES["cores"]
        self.history(arm, task, before, after, nights=1)
        old, new = ({**p, "sitting": "s", "sha256": "a" * 64} for p in self.points()[-2:])
        old, new, like = {**old, "engine": "v1"}, {**new, "engine": "v2"}, {**old, "engine": "v2"}
        self.assertEqual((watch.measured_beside([old, new], "v1", "v2"), watch.measured_beside([old, like], "v1", "v2")), ([], [(old, like)]))

    def test_a_retake_in_another_way_decides_nothing(self):
        arm, task, before, after, _ = CHANGES["cores"]
        names = self.history(arm, task, before, after, nights=1)
        entry = {"metrics": [{"metric": "decode_tps", "prev_campaign": names[-2], "spread": 1.0}]}
        verdict, (row,) = watch.judge(entry, {"points": self.points()}, names[-1], {"better": {"decode_tps": "higher"}})
        self.assertEqual((verdict, row["why"]), ("unjudged", "the retake was measured in another way than the previous point: on any core; before, "
                                                             "cores 2 to 6 only"))

    def test_the_file_of_all_sessions_says_where_a_new_way_begins(self):
        arm, task, before, after, words = CHANGES["cores"]
        self.history(arm, task, before, after, nights=2)
        r = self.rows()[0]
        cell = {"status": "measured", "platform": r["platform"], "device": r["device"], "device_display": "d", "arm": arm, "model": "m",
                "model_id": r["model_id"], "task": task, "context_tokens": "", "file": None, "regime": "warm"}
        out = render_dashboard_html.history_rows([cell], os.path.join(self.scratch, "summary", "device-runs.csv"), [os.path.join(self.results.path, "raw")])
        self.assertEqual([e["new_way"] for e in out], [""] * 5 + [f"Measured in a new way since 24 December 2026: {words}{AFTER}", ""])
        # a newer release that runs beside the one of the lists has a file name of its own, and is no session of this cell
        path = os.path.join(self.scratch, "summary", "device-runs.csv")
        with open(path, newline="") as fh:
            rows = list(csv.DictReader(fh))
        newest = max(row["campaign"] for row in rows)
        for n, row in enumerate(rows):
            if row["campaign"] == newest:
                row["source"] = f"{newest}/app-path-android/{arm}_{r['model_id'].replace('/', '_')}_{task}__beside-{n}.json"
        with open(path, "w", newline="") as fh:
            table = csv.DictWriter(fh, list(rows[0]))
            table.writeheader()
            table.writerows(rows)
        out = render_dashboard_html.history_rows([cell], path, [os.path.join(self.results.path, "raw")])
        self.assertEqual((len(out), newest in {e["campaign"] for e in out}), (6, False))


class TheDevicesSystem(Case):
    """A Pixel 11 Pro says "Android 17" before and after an update of its system; only the security patch tells the two apart."""
    BEFORE, AFTER = {**PIXEL, "device.securityPatch": "2026-09-01"}, {**PIXEL, "device.securityPatch": "2026-12-05"}
    SAID = "the phone's system was updated in between (2026-09-01 to 2026-12-05)"

    def steps(self, *nights):
        """nights = (day, version, reply speed, what the record says of the phone) -> each night's step, as the watch and the web page have it"""
        self.start()
        for day, version, speed, phone in nights:
            self.night(day, "litert-lm-cpu", version, speed, 1000, FORCED, phone)
        points = self.points()
        watch.link_previous(points, tuple(METRICS), METRICS)
        regression_rule.apply_verdicts([{"device": "d", "backend": "CPU", "task": "t", "model_id": "m", "points": points}], tuple(METRICS))
        return [p["vs_prev"]["decode_tps"] for p in points]

    def release(self, before, after):
        """Six nights of v0.19.0 on one system, two of v0.21.0 on another, slower by a third -> the first step to the new version."""
        return self.steps(*((f"2026-1{1 + n // 5}-{1 + 5 * (n % 5):02d}", "v0.19.0" if n < 6 else "v0.21.0", (100 + n % 2) * (1 if n < 6 else 0.66), before if n < 6 else after)
                            for n in range(8)))[-2]

    def test_a_step_across_an_update_shows_both_numbers_and_has_no_colour(self):
        step = self.release(self.BEFORE, self.AFTER)
        self.assertEqual((round(step["pct"]), step["verdict"], step["regression"], step["confirmed"], step["note"]), (-35, "unconfirmed", False, False, {"kind": "system", "said": self.SAID}))
        self.assertEqual(regression_rule.change_verdict(step), "open")
        for system in (self.BEFORE, self.AFTER):      # the same nights on one system: a fall of the release
            step = self.release(system, system)
            self.assertEqual((round(step["pct"]), step["verdict"], step["regression"], step["confirmed"], step["note"]), (-35, "regression", True, True, None))

    def test_a_step_that_waits_says_what_for(self):
        step = self.release(self.BEFORE, self.AFTER)
        self.assertEqual(same_way.said_of(step["note"]), "cannot be said yet: " + self.SAID)
        self.assertEqual(page.change_lines({**step, "verdict": "open"}, "2026-12-21"), ["Cannot be said yet: " + self.SAID + "."])
        step = self.steps(("2026-11-01", "v0.19.0", 150, self.BEFORE), ("2026-11-08", "v0.19.0", 151, self.BEFORE), ("2026-12-19", "v0.21.0", 149, self.AFTER))[-1]
        self.assertEqual((regression_rule.change_verdict({**step, "spread": 1.0}), page.change_lines(step, "2026-12-19")), ("small", []))      # it did not move: unchanged

    def test_the_colour_comes_back_when_the_older_version_has_run_on_the_new_system(self):
        step = self.steps(("2026-11-01", "v0.19.0", 150, self.BEFORE), ("2026-11-08", "v0.19.0", 151, self.BEFORE), ("2026-12-19", "v0.19.0", 100, self.AFTER),
                          ("2026-12-20", "v0.19.0", 101, self.AFTER), ("2026-12-21", "v0.21.0", 131, self.AFTER))[-1]
        self.assertEqual((step["prev_campaign"][:10], step["note"], round(step["pct"])), ("2026-12-20", None, 30))       # faster, and not slower than in November

    def test_a_record_that_does_not_name_its_system_is_not_taken_for_the_same(self):
        silent, iphone = {**PIXEL, "device.securityPatch": None}, {**IPHONE, "device.systemVersion": "27.2"}
        for before, after in ((silent, self.AFTER), (silent, silent), (iphone, iphone)):
            step = self.release(before, after)
            self.assertEqual((step["verdict"], step["confirmed"], step["note"]), ("unconfirmed", False, {
                "kind": "system unknown", "said": "it is not on record whether the phone had the same system both times"}))

    def test_the_history_page_and_the_text_of_the_week_call_nothing_across_it(self):
        now, old = MAC, {**MAC, "device.systemVersion": "Version 27.0 (Build 26A5416b)"}
        for name, before, after, told in (("an update", old, now, True), ("none", now, now, False)):
            with self.subTest(name):
                self.start("litert-lm")
                self.history("litert-lm", "long-context-1024-gen256", before, after, nights=1)
                code, text, changes = self.digest()
                said = ("Since 24 December 2026: The Mac's system was updated in between (macOS 27.0, build 26A5416b to 26A428). "
                        "Whether the runtime itself got faster or slower across this day cannot be said yet.")
                # the text of the week gives both numbers and what lies between them, the page says it for every number of the row
                short = "the Mac's system was updated in between (macOS 27.0, build 26A5416b to 26A428), so whether the runtime itself changed cannot be said."
                self.assertEqual((short in text, said in self.page(), bool(changes["cells"] or changes["open"])), (told, told, not told), text)

    def test_an_iphones_build_comes_from_the_file_of_its_session(self):
        """The record says 27.2 on both days; what Apple's tool said of the phone lies beside the records."""
        said = "session start\\ncells: x.cells\\n    \u2022 OS Build Update: {}\\n    \u2022 OS Version: 27.2\\n"
        for before, after, answer, words in (
                (said.format("24B5099f"), said.format("24B5099f") * 2, "yes", ""), (said.format("24B5099f"), "osbuildupdate=24B5099f producttype=iPhone19,2", "yes", ""),
                (said.format("24B5099f"), said.format("24C100"), "no", "the phone's system was updated in between (iOS 27.2, build 24B5099f to 24C100)"),
                (said.format("24B5099f"), None, "not recorded", "it is not on record whether the phone had the same system both times"),
                (said.format("24B5099f"), said.format("24B5099f") + said.format("24C100"), "not recorded", "it is not on record whether the phone had the same system both times")):
            self.start()
            device_system._provenance_build.cache_clear()
            for day, text in (("2026-12-01", before), ("2026-12-08", after)):
                name = self.night(day, "litert-lm", "v0.21.0", 100, 1000, CHAT, {**IPHONE, "device.systemVersion": "27.2"})
                if text:
                    with open(os.path.join(self.results.path, "raw", name, "session_provenance.txt"), "w", encoding="utf-8") as fh:
                        fh.write(text)
            points = self.points()
            self.assertEqual((same_way.same_system(*points), same_way.system_words(*points)), (answer, words))

    def test_the_three_answers(self):
        def row(platform, version, patch="", device="d", campaign="", build=""):
            return {"platform": platform, "os_version": version, "security_patch": patch, "device": device, "campaign": campaign, "os_build": build}
        for old, new, answer, words in (
                (row("android", "17", "2026-09-01"), row("android", "17", "2026-12-05"), "no", self.SAID),
                (row("android", "17", "2026-09-01"), row("android", "17", "2026-09-01"), "yes", ""),
                # an update that keeps the patch: only the build tells, where both sides name it
                (row("android", "17", "2026-09-01", build="A.1"), row("android", "17", "2026-09-01", build="A.2"), "no",
                 "the phone's system was updated in between (Android 17, build A.1 to A.2)"),
                (row("android", "17", "2026-09-01"), row("android", "17", "2026-09-01", build="A.2"), "yes", ""),
                (row("android", "17", "2026-09-01", build="A.1"), row("android", "17", "2026-12-05", build="A.2"), "no", self.SAID),
                (row("android", "16", "2026-09-01"), row("android", "17", ""), "no", "the phone's system was updated in between (Android 16 to Android 17)"),
                (row("android", "17", ""), row("android", "17", "2026-09-01"), "not recorded", "it is not on record whether the phone had the same system both times"),
                (row("android", "15", "2025-02-01", "S (DDP p)"), row("android", "15", "2025-04-01", "S (DDP p)"), "no",
                 "another phone of this kind ran, with another system (2025-04-01; before, 2025-02-01)"),
                (row("ios", "27.0"), row("ios", "27.2"), "no", "the phone's system was updated in between (iOS 27.0 to iOS 27.2)"),
                (row("ios", "27.2"), row("ios", "27.2.1"), "no", "the phone's system was updated in between (iOS 27.2 to iOS 27.2.1)"),
                (row("ios", "27.0 (24A437)"), row("ios", "27.2 (24B5099f)"), "no", "the phone's system was updated in between (iOS 27.0 to iOS 27.2 beta 3)"),       # Apple's number of the beta
                (row("ios", "27.0 (24A5418b)"), row("ios", "27.2 (24C100)"), "no", "the phone's system was updated in between (iOS 27.0 beta to iOS 27.2)"),       # a beta whose number is not in BETAS
                (row("ios", "27.2"), row("ios", "27.2"), "not recorded", "it is not on record whether the phone had the same system both times"),       # a beta has the same name
                (row("ios", "27.0"), row("ios", "27.0 (24A437)"), "not recorded", "it is not on record whether the phone had the same system both times"),
                (row("ios", "18.3.2", device="iPhone17,1 (DDP iphone16pro-18-3)"), row("ios", "18.3.2", device="iPhone17,1 (DDP iphone16pro-18-3)"), "yes", ""),
                (row("ios", "18.3.2", device="iPhone17,1 (DDP iphone16pro-18-3)"), row("ios", "18.4", device="iPhone17,1 (DDP iphone16pro-18-4)"), "no",
                 "another phone of this kind ran, with another system (iOS 18.4; before, iOS 18.3.2)"),
                (row("mac", "Version 27.0 (Build 26A5416b)"), row("mac", "Version 27.0 (Build 26A428)"), "no",
                 "the Mac's system was updated in between (macOS 27.0, build 26A5416b to 26A428)"),
                (row("mac", "Version 27.0 (Build 26A428)"), row("mac", "Version 27.0 (Build 26A428)"), "yes", ""),
                (row("windows", "Microsoft Windows 11 Home 10.0.26200.9711"), row("windows", "Microsoft Windows 11 Home 10.0.26300.10251"), "no",
                 "the PC's system was updated in between (Windows 26200 to Windows 26300)"),
                (row("windows", "Microsoft Windows 11 Home 10.0.26200"), row("windows", "Microsoft Windows 11 Home 10.0.26200.9711"), "not recorded",
                 "it is not on record whether the PC had the same system both times"),
                (row("linux", "6.8.0-155-generic", build="#155 SMP"), row("linux", "6.8.0-155-generic", build="#155 SMP"), "yes", ""),
                (row("linux", "6.8.0-155-generic", build="#155 SMP"), row("linux", "6.8.0-156-generic", build="#156 SMP"), "no",
                 "the computer's system was updated in between (Linux 6.8.0-155-generic to Linux 6.8.0-156-generic)"),
                (row("linux", "6.8.0-155-generic"), row("linux", "6.8.0-155-generic", build="#155 SMP"), "not recorded",
                 "it is not on record whether the computer had the same system both times"),
                (row("ios", "27.2", campaign="s"), row("ios", "27.2", campaign="s"), "yes", ""), ({}, {}, "not recorded", "it is not on record whether the phone had the same system both times")):
            self.assertEqual((same_way.same_system(old, new), same_way.system_words(old, new)), (answer, words))
            self.assertEqual((same_way.same_system([old, old], [new]), same_way.system_words([old], [new])), (answer, words))      # one row, or all of a side
            points = [{"way": {"system": same_way.system_of([r])}, "sitting": r.get("campaign")} for r in (old, new)]
            self.assertEqual((same_way.same_system(*points), same_way.system_words(*points)), (answer, words))      # or the point made of them


S26 = {"gpuAccelerator": "prebuilt-dynamic"}
LINKED = {"gpuAccelerator": "static-source"}
METRICS = {"decode_tps": "higher", "prefill_tps": "higher", "mem_peak_mb": "lower"}


class WhatAStepSays(unittest.TestCase):
    """A step between two versions is slower or faster only where both ran in turn in one session, or two nights of each say so; and never where
    our own build of the version is of another kind, or the phone's GPU found its programs in the cache on one side only."""

    def point(self, day, version, library=None, programs=None, build="", sitting=None, **values):
        way = {"gpu library": library, "gpu programs": programs, "build": build}
        return {"campaign": f"{day} {version}{build}", "sitting": sitting or day, "captured": day, "shown": True, "status": "measured", "engine": version, "engine_artifact": [f"{version}{build}"],
                "regime": "warm", "prompt": "", "harness": "s", "units": [], "sha256": "x", "way": {k: v for k, v in way.items() if v}, "vs_prev": {},
                **{metric: values.get(metric) for metric in METRICS}}

    def steps(self, *points, metric="decode_tps", device="d", model="m", backend="GPU"):
        """The step to each point after the first, as the watch and the pages have it."""
        watch.link_previous(points, tuple(METRICS), METRICS)
        # four quiet weeks of another row of the device, so that its usual spread is known
        quiet = [self.point(f"2026-01-0{n}", "v0", decode_tps=100 + n % 2, prefill_tps=100 + n % 2, mem_peak_mb=100 + n % 2) for n in range(1, 9)]
        watch.link_previous(quiet, tuple(METRICS), METRICS)
        regression_rule.apply_verdicts([{"device": device, "backend": backend, "task": "t", "model_id": model, "points": p} for p in (points, quiet)], tuple(METRICS))
        return [p["vs_prev"][metric] for p in points[1:]]

    def test_two_nights_on_which_our_build_changed_with_the_version_and_back(self):
        """Prompt speeds of one model on a Galaxy S26 on three days of autumn 2026: the middle one ran our build with the GPU library linked in."""
        shipped, linked = "prebuilt-dynamic", "static-source"
        days = [self.point("2026-10-26", "v0.18.0", shipped, "cache", prefill_tps=3122.5), self.point("2026-11-02", "v0.19.0", linked, "cache", prefill_tps=1032.3),
                self.point("2026-11-03", "v0.19.0", shipped, "cache", prefill_tps=3367.0)]
        down, back = self.steps(*days, metric="prefill_tps")
        self.assertEqual((down["verdict"], down["regression"], down["confirmed"], down["note"]["kind"], round(down["pct"], 1)), ("other-build", False, False, "both", -66.9))
        self.assertEqual(down["note"]["said"], "the builds are of two kinds: v0.19.0 has its GPU library compiled in, v0.18.0 loads the separately shipped GPU library. "
                                               "So this step is not the release's alone")
        self.assertEqual((back["prev_campaign"], back["note"], round(back["pct"], 1)), ("2026-10-26 v0.18.0", None, 7.8))      # like with like, over the odd one
        self.assertEqual(regression_rule.change_verdict(down), "open")

    def test_the_same_version_built_anew_is_never_a_fall(self):
        (step,) = self.steps(self.point("2026-11-02", "v0.19.0", "static-source", "cache", decode_tps=95.7), self.point("2026-11-03", "v0.19.0", "prebuilt-dynamic", "cache", decode_tps=85.3))
        self.assertEqual((step["verdict"], step["regression"], step["note"]["kind"], step["note"]["said"]), ("other-build", False, "ours",
                         "our build of v0.19.0 is another one: it loads the separately shipped GPU library; before, it had its GPU library compiled in"))
        (step,) = self.steps(self.point("2026-11-02", "v0.19.0", build="a", decode_tps=95.7), self.point("2026-11-03", "v0.19.0", build="b", decode_tps=85.3))
        self.assertEqual((step["verdict"], step["note"]["said"]), ("other-build", "another build or file of v0.19.0 ran than before"))

    def test_a_build_that_nobody_wrote_down_is_no_fall_of_a_release(self):
        for night in (("2026-11-02",), ("2026-11-02", "2026-11-09")):
            step = self.steps(*(self.point(day, "v0.18.0", "unknown", "cache", decode_tps=100) for day in ("2026-10-19", "2026-10-26")),
                              *(self.point(day, "v0.19.0", "prebuilt-dynamic", "cache", decode_tps=50) for day in night))[1]
            self.assertEqual((step["regression"], step["note"]["said"]), (False, "it is not on record how the GPU library of v0.18.0 came in"))

    def test_programs_from_the_cache_are_not_held_against_compiled_ones(self):
        compiled, cache = (self.point(day, version, "prebuilt-dynamic", state, decode_tps=speed, mem_peak_mb=memory)
                           for day, version, state, speed, memory in (("2026-10-27", "v0.18.0", "compiled", 16.0, 900), ("2026-11-05", "v0.19.0", "cache", 11.9, 1100)))
        (step,) = self.steps(compiled, cache)
        self.assertEqual((step["verdict"], step["regression"], step["note"]["said"]),
                         ("unconfirmed", False, "each launch took its programs for the GPU from the cache; before, each launch compiled its programs for the GPU"))
        (memory,) = self.steps(compiled, cache, metric="mem_peak_mb")
        self.assertEqual((memory["pct"], memory["way_changed"]), (None, [step["note"]["said"]]))

    def test_more_memory_on_a_phones_gpu_is_told_though_nobody_wrote_down_what_the_launches_did(self):
        """Two versions in one session: the runner did the same for both. From one session to another the step is shown, and not called."""
        def runs(first, memory):
            return [{"time": f"2026-11-05T0{first + 2 * n}:00:00Z", "mem_peak_mb": memory + n} for n in range(3)]
        old, new = ({**self.point("2026-11-05", version, "prebuilt-dynamic", "unknown", mem_peak_mb=memory), "sitting": "s", "runs": runs(first, memory)}
                    for version, memory, first in (("v1", 900, 1), ("v2", 1350, 2)))
        self.assertEqual((same_way.changes(old, new, "mem_peak_mb"), regression_rule.confirmed([old, new], old, new, "mem_peak_mb", -50.0, 5)), ([], True))
        later = {**new, "sitting": "another"}
        (why,) = same_way.changes(old, later, "mem_peak_mb")
        self.assertEqual(same_way.only_noted(old, later, "mem_peak_mb"), {"kind": "programs unknown", "said": why})
        self.assertIn("whether the launches of v1 and v2 compiled", why)
        self.assertEqual(same_way.changes(old, later, "decode_tps"), [])
        new["way"]["gpu programs"], old["way"]["gpu programs"] = "cache", "compiled"       # known, and unlike
        self.assertTrue(same_way.changes(old, new, "mem_peak_mb"))
        (step,) = self.steps(*({**p, "way": {**p["way"], "gpu programs": "unknown"}, "sitting": name} for p, name in ((old, "a"), (new, "b"))), metric="mem_peak_mb")
        self.assertEqual((step["prev_value"], step["verdict"], step["regression"]), (900, "unconfirmed", False))

    def test_two_launches_that_both_prepared_the_weights_are_alike(self):
        """Since 20 December a launch on the Mac may prepare the weights each time. A new release that does the same is held against the older one."""
        old, new = ({**self.point(day, version), "way": {"weight cache": "anew"}} for day, version in (("2026-12-21", "v0.21.0"), ("2026-12-28", "v0.22.0")))
        self.assertEqual(same_way.changes(old, new, "mem_peak_mb"), [])

    def test_memory_on_a_phones_gpu_needs_two_known_states(self):
        for before, after, why in ((None, "cache", ""), ("unknown", "cache", "it is not on record whether the launches of v1 compiled their programs for the GPU or took them from the cache"),
                                   ("unknown", "unknown", "it is not on record whether the launches of v1 and v2 compiled their programs for the GPU or took them from the cache"),
                                   ("cache and compiled", "cache and compiled",
                                    "the launches of v1 and v2 were not alike: some compiled their programs for the GPU, some took them from the cache"),
                                   ("partly", "partly", ""), ("compiled", "compiled", "")):
            old, new = (self.point(day, version, "prebuilt-dynamic", state, mem_peak_mb=memory, decode_tps=9) for day, version, state, memory in
                        (("2026-10-27", "v1", before, 900), ("2026-11-05", "v2", after, 1100)))
            if before:
                self.assertEqual(same_way.changes(old, new, "mem_peak_mb"), [why] if why else [], (before, after))
                self.assertEqual(self.steps(old, new, metric="mem_peak_mb")[0]["pct"] is None, "not alike" in why)
        self.assertNotIn("new way", same_way.sentence("2026-11-05", [why for why in ["it is not on record whether"]]))

    def test_one_low_sitting_is_no_fall_and_two_on_each_side_are(self):
        def said(old, new):
            days = [self.point(f"2026-10-{n + 1:02d}", "v0.18.0", decode_tps=v) for n, v in enumerate(old)] + [self.point(f"2026-11-{n + 1:02d}", "v0.19.0", decode_tps=v) for n, v in enumerate(new)]
            first = self.steps(*days)[len(old) - 1]
            return first["verdict"], first["confirmed"]
        no = ("unconfirmed", False)
        self.assertEqual(said([158.2], [147.6]), no)                                  # the Mac: the same program was 6 % faster a week later
        self.assertEqual(said([158.2], [147.6, 157.1, 156.0]), no)
        self.assertEqual(said([20.2], [12.8, 12.3, 12.6]), no)                        # one sitting of the older version, and that one may be the odd one
        self.assertEqual(said([20.2, 13.1], [12.8, 12.3, 12.6]), (None, False))       # and it was: the last one of it reads like the new version
        self.assertEqual(said([13.1, 20.2], [12.8, 12.3, 12.6]), no)
        self.assertEqual(said([16.0, 11.7], [11.9, 15.8])[1], False)                  # both versions show both speeds
        self.assertEqual(said([100, 101], [80, 81]), ("regression", True))
        self.assertEqual(said([100, 101], [80]), no)
        self.assertEqual(said([60, 100, 101, 102], [80, 81]), ("regression", True))   # the newest three of a version decide

    def test_only_comparable_nights_count(self):
        for metric, mark, wanted in (("decode_tps", {}, 2), ("decode_tps", {"cache_words": "built the cache"}, 1),
                                     ("decode_tps", {"mem_apart": "new engine"}, 2), ("mem_peak_mb", {}, 2),
                                     ("mem_peak_mb", {"cache_words": "built the cache"}, 1), ("mem_peak_mb", {"mem_apart": "new engine"}, 1)):
            points = [self.point(day, "v2", **{metric: v}) for day, v in (("2026-11-01", 80), ("2026-11-08", 81))]
            points[0].update(mark)
            self.assertEqual(len(regression_rule.numbers_by_night(points, points[1], metric)), wanted, (metric, mark))

    def test_alternating_versions_can_compare_speed_without_comparing_memory(self):
        points = [dict(self.point("2026-11-02", version, sitting="one", mem_peak_mb=v, decode_tps=v),
                       runs=[dict(time=h, mem_peak_mb=v, decode_tps=v) for h in hours])
                  for version, v, hours in (("v1", 700, (1, 3, 5)), ("v2", 900, (2, 4, 6)))]

        def confirmed(metric):
            return regression_rule.confirmed(points, *points, metric, 20, 5)

        self.assertTrue(confirmed("mem_peak_mb"))
        for side in points:
            side["mem_apart"] = "new engine"
            self.assertFalse(confirmed("mem_peak_mb"))
            self.assertTrue(confirmed("decode_tps"))
            side["mem_apart"] = ""

    def test_both_versions_in_turn_in_one_sitting_say_it_at_once(self):
        """In turn: three starts or more of each, and they alternate. Anything else is two measurements, one after the other."""
        def said(old, new, speeds=((100, 100, 100, 100), (80, 80, 80, 80))):
            points = [self.point("2026-11-02", version, sitting="one", decode_tps=values[0]) for version, values in zip(("v0.18.0", "v0.19.0"), speeds)]
            for p, times, values in zip(points, (old, new), speeds):
                p["runs"] = [{"time": f"2026-11-02T{hour:02d}:00:00Z", "decode_tps": v} for hour, v in zip(times, values)]
            (step,) = self.steps(*points)
            return step["verdict"], step["confirmed"], regression_rule.change_verdict(step)
        yes, no = ("regression", True, "slower"), ("unconfirmed", False, "open")
        self.assertEqual(said((1, 3, 5), (2, 4, 6)), yes)
        self.assertEqual(said((1, 4, 5), (2, 3, 6)), yes)
        self.assertEqual(said((1, 2, 3), (4, 5, 6)), no)             # one after the other: the machine may have changed meanwhile
        self.assertEqual(said((1,), (2,)), no)
        self.assertEqual(said((1, 3), (2, 4)), no)
        self.assertEqual(said((), ()), no)                           # nobody knows in what order they ran
        self.assertEqual(said((1, 3, 5), (2, 4, 6), ((100, 100, 79), (80, 80, 80))), no)       # one run of the older version lies as low

    def test_two_sittings_of_one_night_are_one_look(self):
        def said(*starts):
            points = [{**self.point(at[:10], version, sitting=f"{at} {version}", decode_tps=v), "campaign": f"{at} {version}", "began": at} for at, version, v in starts]
            return self.steps(*points)[1]["verdict"]
        before = [("2026-10-01T20:00:00Z", "v1", 100), ("2026-10-08T20:00:00Z", "v1", 101)]
        self.assertEqual(said(*before, ("2026-11-01T20:00:00Z", "v2", 80), ("2026-11-02T03:00:00Z", "v2", 81)), "unconfirmed")      # seven hours later, another date
        self.assertEqual(said(*before, ("2026-11-01T06:00:00Z", "v2", 80), ("2026-11-01T20:00:00Z", "v2", 81)), "regression")        # fourteen hours later, the same date

    def test_a_gain_is_held_to_the_same(self):
        for new, wanted in (((130,), "open"), ((130, 131), "faster"), ((130, 101), "open")):
            step = self.steps(*(self.point(f"2026-10-0{n + 1}", "v0.18.0", decode_tps=v) for n, v in enumerate((100, 101))),
                              *(self.point(f"2026-11-0{n + 1}", "v0.19.0", decode_tps=v) for n, v in enumerate(new)))[1]
            self.assertEqual(regression_rule.change_verdict(step), wanted, new)

    def test_memory_on_a_phones_gpu_is_shown_and_not_called_yet(self):
        days = [("2026-10-01", "v1", 700), ("2026-10-08", "v1", 700), ("2026-11-01", "v2", 900), ("2026-11-08", "v2", 900)]
        for programs, wanted in (("cache", ("unconfirmed", False)), (None, ("regression", True))):       # None: the CPU, or another runtime
            step = self.steps(*(self.point(day, version, None, programs, mem_peak_mb=v) for day, version, v in days), metric="mem_peak_mb")[1]
            self.assertEqual((step["verdict"], step["confirmed"], round(step["pct"], 1)), (*wanted, -22.2))

    def test_what_a_record_says_of_our_build(self):
        android = {"runtime": "litert-lm-gpu-opencl", "device": {"systemName": "Android"}, "conditions": S26}
        for record, wanted in ((android, "gpu library=prebuilt-dynamic"), ({**android, "conditions": LINKED}, "gpu library=static-source"),
                               ({**android, "conditions": {}}, "gpu library=unknown"), ({**android, "runtime": "litert-lm-cpu"}, ""),
                               ({"runtime": "llama.cpp", "conditions": {"engineQos": {"state": "high"}}}, "qos=on"), ({"runtime": "llama.cpp", "conditions": {"engineQos": {"state": "none"}}}, "qos=off"),
                               ({"runtime": "mlx-swift", "device": {"buildConfiguration": "Debug"}}, "app=Debug"), ({"runtime": "mlx-swift", "device": {"buildConfiguration": "Release"}}, "")):
            self.assertEqual(same_way.settings_of(record), wanted)
        with open(os.path.join(os.path.dirname(HERE), "android", "engine-pins.json")) as fh:
            pins = json.load(fh)["litert-lm"]
        build, name, sha = next((build, name, sha) for build, pin in pins.items() if isinstance(pin, dict) for name, sha in pin.items() if name.endswith("advanced_main_sha256"))
        self.assertEqual(same_way.pinned(sha), (build, name.removesuffix("_sha256")))
        self.assertIn(f"program={name.removesuffix('_sha256')}", same_way.settings_of({"runtime": "litert-lm-cpu", "engineArtifact": sha}))     # though it kept no command

    def test_one_file_under_two_names_is_one_file(self):
        named = [{"files": files, "sha256": sha} for files, sha in ((["a.gguf"], "1"), (["b.gguf"], "1"), (["a.gguf"], "2"), (["a.gguf"], ""))]
        self.assertEqual([same_way.same_file(named[0], other) for other in named], [True, True, False, True])


class PairsAsAFile(Case):
    """results/summary/own-past.json: the answer for every two runs of a cell, for whoever does not run this code."""

    def test_a_windows_list_uses_the_program_the_row_shows(self):
        root = os.path.dirname(HERE)
        mixed = "2026-12-24-windows-package-q06"
        raw = os.path.join(root, "results", "raw")
        if not os.path.isdir(raw) or not any("-windows-package-" in name for name in os.listdir(raw)):
            self.skipTest("No records of Google's Windows package are in this repository.")
        with open(os.path.join(root, "results", "summary", "device-runs.csv"), newline="", encoding="utf-8") as fh:
            rows = [r for r in csv.DictReader(fh) if r["campaign"].endswith(mixed) and r["task"] == FORCED and r["runtime"] == "litert-lm-cpu"]
        self.assertTrue(judge.of_package(judge.latest_session(rows)[0][0]))
        ours = [r for r in rows if not judge.of_package(r)]
        package = [r for r in rows if judge.of_package(r)]
        self.assertEqual(watch.point_of(rows), watch.point_of(package))
        short = sorted({r["timestamp"] for r in package})[:2]
        self.assertEqual(watch.point_of(ours + [r for r in package if r["timestamp"] in short]), watch.point_of(ours))
        self.assertTrue(sitting_facts.moved("windows", FORCED, judge.arm_row(rows), judge.arm_row(ours)))
        self.assertEqual(sitting_facts.moved_alike("windows", FORCED, rows, ours), [])

        def earlier(name, day, runs):
            return [dict(r, campaign=f"results/raw/{name}", timestamp=day + r["timestamp"][10:]) for r in runs]

        ours_name, package_name = "2026-12-22-our-build", "2026-12-23-package"
        before = earlier(ours_name, "2026-12-22", ours) + earlier(package_name, "2026-12-23", package)
        doc = same_way.own_past(before + rows)
        cell = tuple(rows[0][k] for k in same_way.CELL)
        self.assertEqual(doc["cells"][0]["runs"], [ours_name, package_name, mixed])
        for metric in same_way.METRICS:
            self.assertEqual(same_way.may_compare(doc, cell, package_name, mixed, metric), (True, ""))
            may, why = same_way.may_compare(doc, cell, ours_name, mixed, metric)
            self.assertFalse(may)
            self.assertIn("Google's package for Windows", why)
            self.assertIn("our own build", why)

        arm, model, device = rows[0]["runtime"], rows[0]["model_id"], rows[0]["device"]
        definition = {"platform": "windows", "only": [], "model_id": model, "task": FORCED, "arm": arm,
                      "ctx_on": {}, "ctx": "", "file": "", "source": "cells", "line": 1}
        cfg = {"models": [watch.model_row(model)], "tasks": [FORCED], "backend": {f"windows {arm}": "CPU"},
               "metric_keys": ["decode_tps"], "better": {"decode_tps": "higher"}}
        series, excluded = watch.build_series([definition], [{"platform": "windows", "device": device, "keys": []}], before + rows, cfg)
        self.assertFalse(excluded)
        old, middle, new = series[0]["points"]
        self.assertIsNone(middle["vs_prev"]["decode_tps"]["prev_campaign"])
        self.assertEqual(new["vs_prev"]["decode_tps"]["prev_campaign"], package_name)
        self.assertEqual(new["decode_tps"], middle["decode_tps"])
        self.assertEqual(new["engine_artifact"], sorted({r["engine_artifact"] for r in package}))
        self.assertEqual(new["sources"], sorted({r["source"] for r in package}))
        self.assertNotEqual(old["decode_tps"], new["decode_tps"])

        summary = os.path.join(self.scratch, "device-runs.csv")
        with open(summary, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(before + rows)
        page_cell = {"platform": "windows", "device": device, "device_display": device, "arm": arm, "model_id": model,
                     "model": watch.model_row(model), "task": FORCED, "status": "measured", "regime": "warm"}
        entries = render_dashboard_html.history_rows([page_cell], summary, [self.scratch])
        self.assertEqual([os.path.basename(p["campaign"]) for p in entries], [ours_name, package_name, mixed])
        self.assertIn("Google's package for Windows", entries[1]["new_way"])
        self.assertEqual(entries[2]["new_way"], "")

    def test_a_step_of_real_rows_that_another_program_and_a_shorter_reply_made(self):
        with open(os.path.join(HERE, "testdata", "own-past-rows.json"), encoding="utf-8") as fh:
            rows = [{**dict.fromkeys(build_summary.DEVICE_FIELDS, ""), **r} for r in json.load(fh)]
        doc, runs = same_way.own_past(rows), {}
        for r in rows:
            runs.setdefault(tuple(r[k] for k in same_way.CELL), {})[os.path.basename(r["campaign"])] = r["engine_version"]
        self.assertEqual({c[1] for c in runs}, {"SM-S942Q"})
        for cell, found in runs.items():
            (old, first), (new, second) = sorted(found.items())
            may, why = same_way.may_compare(doc, cell, old, new, "decode_tps")
            self.assertEqual((first, second, may), ("v0.19.0", "v0.21.0", False))
            self.assertRegex(why, r"^Not compared, measured in different ways\. .*A reply of 128 tokens; before, \d+ tokens\.")

    def test_the_file_answers_like_the_rule_for_every_pair(self):
        arm, task, before, after, _ = CHANGES["cores"]
        names = self.history(arm, task, before, after)
        self.night("2026-12-28", arm, "v0.21.0", 100, 1000, task, before)       # back in the old way
        rows = self.rows()
        path, count = same_way.write_own_past(rows, self.scratch)
        with open(path) as fh:
            doc = json.load(fh)
        points, cell = {p["campaign"]: p for p in self.points()}, tuple(rows[0][k] for k in same_way.CELL)
        self.assertEqual((count, len(points)), (1, 8))
        for one, old in points.items():
            for other, new in points.items():
                for metric in same_way.METRICS if one < other else ():
                    may, why = same_way.may_compare(doc, cell, one, other, metric)
                    self.assertEqual((may, bool(why)), (not same_way.apart(old, new, metric), not may), (one, other, metric))
        self.assertEqual(same_way.may_compare(doc, cell, names[0], names[-1], "decode_tps")[1],
                         "Not compared, measured in different ways. On any core; before, cores 2 to 6 only.")
        self.assertFalse(same_way.may_compare(doc, cell, names[0], "2026-12-29-somewhere", "decode_tps")[0])      # nobody knows how that one was made


    def test_a_newer_release_beside_the_pinned_one_is_no_other_build_of_it(self):
        names = self.history("litert-lm-gpu", FORCED, {}, {}, nights=1)
        rows = self.rows()

        def newer(mark):
            return [dict(r, engine_version="v0.21.1", engine_artifact="another program", timestamp=r["timestamp"][:10] + "T23:00:00Z",
                         source=f"{r['campaign']}/app-path-android/{r['runtime']}_{r['model_id'].replace('/', '_')}_{r['task']}{mark}_run1.json")
                    for r in rows if os.path.basename(r["campaign"]) == names[-1]]
        self.assertEqual(same_way.own_past(rows + newer("__besidev0.21.1")), same_way.own_past(rows))
        self.assertNotEqual(same_way.own_past(rows + newer("")), same_way.own_past(rows))

    def test_two_runs_whose_launches_nobody_can_tell_apart_are_not_compared_in_the_file_either(self):
        """Both ran alike as far as anybody knows; whether they built their programs for the GPU stands in neither record."""
        names = self.history("litert-lm-gpu", FORCED, *[{"conditions.gpuPrograms": None}] * 2, nights=1)
        doc, r = same_way.own_past(self.rows()), self.rows()[0]
        cell, (old, new) = tuple(r[k] for k in same_way.CELL), self.points()[-2:]
        self.assertEqual((old["way"]["gpu programs"], new["way"]["gpu programs"]), ("unknown", "unknown"))
        for metric in same_way.METRICS:
            self.assertEqual(same_way.may_compare(doc, cell, *names[-2:], metric)[0], not same_way.apart(old, new, metric), metric)
        self.assertFalse(same_way.may_compare(doc, cell, *names[-2:], "mem_peak_mb")[0])


class TheWay(unittest.TestCase):
    def test_what_one_side_did_not_record_is_no_difference(self):
        p = {"way": {"cores": "none", "ubatch": "512"}, "prompt": "", "harness": "s", "regime": "warm"}
        self.assertEqual([same_way.ran_on(x) for x in ("none", "7c", "none, ran on 0-3", "a4")], ["none", "2-6", "0-3", "2,5,7"])
        self.assertEqual(same_way.changes({**p, "way": {}}, p), [])
        self.assertEqual(same_way.changes({**p, "way": {"cores": "none"}}, {**p, "way": {"cores": "none", "ubatch": "60"}}),
                         ["the prompt goes in steps of 60 tokens; before, 512 tokens"])       # an option nobody named ran at its default

    def test_a_session_that_did_not_write_its_program_down_ran_the_next_ones(self):
        def p(day, **way):
            return {"way": way, "prompt": "", "harness": "s", "regime": "warm", "status": "measured", "engine": "v1", "campaign": day,
                    "captured": day, "decode_tps": 100.0, "vs_prev": {}}
        first, then = {"program": "litert_lm_main"}, {"program": "litert_lm_advanced_main"}
        points = [p("2026-11-01"), p("2026-12-13", **first), p("2026-12-19", **then), p("2026-12-20", **then)]
        watch.link_previous(points, ("decode_tps",), {"decode_tps": "higher"})
        self.assertEqual([x["vs_prev"]["decode_tps"]["prev_campaign"] for x in points], [None, "2026-11-01", None, "2026-12-19"])

    def test_a_model_that_is_asked_to_think_first_gives_another_kind_of_answer(self):
        def p(thinking, prompt):
            return {"way": {"prompt": prompt, **({"thinking": thinking} if thinking else {})}, "prompt": "", "harness": "s", "regime": "warm"}
        self.assertEqual(same_way.changes(p(None, 1623), p("on", 1621)), ["the model is asked to think before it answers; before, what it was asked is not on record"])
        self.assertEqual(same_way.changes(p("off", 1623), p("on", 1621)), ["the model is asked to think before it answers; before, to answer at once"])
        self.assertEqual(same_way.changes(p("default", 1355), p("off", 1359)), ["the model is asked to answer at once; before, as its file has it"])
        self.assertEqual(same_way.changes(p("default", 1355), p("off", 1355)), [])        # a model that does not think: the same question
        for old, new in ((p(None, 1621), p("on", 1621)), (p(None, 1359), p("off", 1357)), (p(None, 21), p(None, 20))):     # one question, or a line break less
            self.assertEqual(same_way.changes(old, new), [])
        self.assertEqual(same_way.changes(p(None, 21), p(None, 63)), ["a prompt of 63 tokens; before, 21 tokens"])
        self.assertEqual(same_way.settings_of({"conditions": {"thinking": True}}), "thinking=on")
        self.assertEqual(same_way.settings_of({"conditions": {"thinking": "template-default"}}), "thinking=default")

    def test_only_a_much_longer_reply_is_another_one(self):
        def p(tokens, past=False):
            return {"way": {"reply": (tokens, past)}, "prompt": "", "harness": "s", "regime": "warm"}
        for one, other, apart in ((p(128), p(267, True), True), (p(267, True), p(365, True), False), (p(256), p(85), True), (p(128), p(86), False)):
            self.assertEqual([same_way.apart(one, other, m) for m in same_way.METRICS], [apart, False, False, False])

    def test_an_engine_told_to_do_what_it_did_anyway_is_no_change(self):
        """Neither engine guesses ahead with a second model by itself; now the command says so too."""
        def p(command):
            settings = same_way.settings_of({"conditions": {"engineCommand": command}}).split("; ")
            return {"way": dict(x.split("=", 1) for x in settings), "prompt": "", "harness": "s", "regime": "warm"}
        for tool, flag, on in (("./litert_lm_advanced_main", " --speculative_decoding=off", " --speculative_decoding=on"),
                               ("./llama-cli", " --spec-type none", " --spec-type draft-mtp")):
            self.assertEqual(same_way.changes(p(tool), p(tool + flag)), [])
            self.assertEqual(len(same_way.changes(p(tool + flag), p(tool + on))), 1)

    def test_two_ways_in_one_session_are_like_no_single_one(self):
        p = {"way": {"cores": "7c and none"}, "prompt": "", "harness": "s", "regime": "warm"}
        self.assertTrue(same_way.apart({**p, "way": {"cores": "none"}}, p) and same_way.apart({**p, "way": {"cores": "7c"}}, p))
        self.assertFalse(same_way.apart(p, p))

    def test_a_stamp_that_only_says_what_was_always_so_cuts_nothing(self):
        p = {"way": {}, "prompt": "", "harness": APPLE, "regime": "warm"}
        self.assertEqual(same_way.changes(p, {**p, "harness": APPLE + "+mlx-step-1024"}), [])
        self.assertEqual(same_way.changes(p, {**p, "harness": APPLE + "+something-new"}), ["the task is run in another way"])
        early = {**p, "harness": APPLE + "+prompt-clock-early"}         # an error of the app's clock for the prompt: the reply's is right
        self.assertEqual([same_way.changes(early, p, m) for m in ("decode_tps", "prefill_tps")], [[], ["no longer: the app stopped llama.cpp's prompt clock too early"]])

    def test_the_phones_second_pass_breaks_each_history_once(self):
        first, again = {"state": "first pass"}, {"state": "after a full pass"}
        second = "what counts is a pass after a full one in the same program; before, the first pass of a new program"
        rest = "120 seconds of rest ahead of the pass that counts; before, no rest between the passes"
        for before, after, stamp, words, wanted in (
                (first, {**again, "rest": "120"}, STAMP, "+two-pass", [second, rest]),
                (first, {**again, "rest": "120"}, STAMP + "+ddp-route-c", "+two-pass", [second, rest]),
                (first, again, STAMP, "+two-pass", [second]),
                ({**first, "threads": "9"}, {**again, "rest": "120", "threads": "4"}, STAMP + "+executorch-runner-stats", "+threads-4+two-pass",
                 [second, rest, "4 threads; before, 9 threads"]),
                (first, first, STAMP + "+executorch-runner-stats", "+threads-4", ["the number of threads is another one"]),     # nobody wrote how many it had
                (again, {**again, "rest": "0"}, STAMP, "+two-pass", []), (again, {**again, "rest": "120"}, STAMP, "+two-pass", [rest])):
            with self.subTest(stamp + words, before=before):
                old, new = ({"way": way, "prompt": "", "harness": said, "regime": "warm" if way["state"] == again["state"] else "cold"}
                            for way, said in ((before, stamp), (after, stamp + words)))
                self.assertEqual((same_way.changes(old, new), same_way.changes(new, new)), (wanted, []))
                self.assertFalse({second, rest} & set(same_way.changes(old, new, "mem_peak_mb")))        # the memory is that of the whole launch

    def test_a_reply_that_repeats_itself_is_no_change_of_ours_and_still_no_comparison(self):
        p = {"way": {}, "prompt": "", "harness": APPLE, "regime": "warm"}
        other = {**p, "harness": APPLE + " (the reply repeats itself)"}
        self.assertEqual((same_way.changes(p, other), same_way.apart(p, other), same_way.reply_changes(p, other)), ([], True, ("", "the reply repeats itself")))

    def test_the_program_of_a_command(self):
        self.assertEqual(same_way.program("cd /x/y && ./llama-cli -m a"), "llama-cli")
        for command, name in (("LD_LIBRARY_PATH=/a/b taskset f0 /a/b/litert_lm_main --backend=cpu", "litert_lm_main"),
                              ("llama-cli.exe -m C:\\x.gguf", "llama-cli"), ("sh /a/llama_two_pass.sh /a/request 120 1800 /a -m x", "llama-server"),
                              ("sh -c 'exec ./executorch-v1.5.1/llama_main --x'", "llama_main"), ("", "")):
            self.assertEqual(same_way.program(command), name)

    def test_the_file_of_a_release(self):
        self.assertEqual([same_way.release_file(v) for v in ("v0.21.0", "b13368", "1.27.0", "b13368-snapdragon", "b11721-win-cpu-x64", "main-25016d6ef", "", None)],
                         ["", "", "", "snapdragon", "win-cpu-x64", None, None, None])


if __name__ == "__main__":
    unittest.main()
