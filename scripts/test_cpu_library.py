#!/usr/bin/env python3
"""Which library did the arithmetic of a LiteRT-LM run on the CPU: from its log, from the source of its version, from another run of the
same file, and in words. No device, no network.

    python3 scripts/test_cpu_library.py [-v]
"""
import csv
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_summary  # noqa: E402
import cpu_library as C  # noqa: E402

# lines as LiteRT-LM v0.21.0 prints them on Android
START = ("enable_ynnpack: auto\nINFO: [cpu_registry.cc:61] YNNPACK CPU accelerator registered.\nINFO: [cpu_registry.cc:75] XNNPACK CPU accelerator registered.\n")


def took(count, total, library, graph, number=2):
    delegate = {"y": "YNNPackDelegate", "x": "TfLiteXNNPackDelegate"}[library]
    return f"VERBOSE: Replacing {count} out of {total} node(s) with delegate ({delegate}) node, yielding 3 partitions for subgraph {number} ({graph}).\n"


def record(engine="v0.21.0", system="Android", runtime="litert-lm-cpu", provenance=None, **conditions):
    return {"runtime": runtime, "engineVersion": engine, "device": {"systemName": system}, "conditions": conditions, "provenance": provenance or {}}


def row(value, platform="android", engine="v0.21.0", runtime="litert-lm-cpu", sha="", file="m.litertlm", model="org/m"):
    return {"runtime": runtime, "platform": platform, "engine_version": engine, "model_id": model, "model_file": file, "model_sha256": sha,
            "cpu_library": value}


class Log(unittest.TestCase):
    def test_both_with_the_counts_of_the_graph_that_writes(self):
        text = START + took(1951, 2121, "y", "prefill_128", 0) + took(113, 342, "x", "prefill_128", 0) + took(1921, 2091, "y", "decode") + took(113, 312, "x", "decode")
        self.assertEqual(C.of_log(text), "both 1921/2091 113/312")

    def test_a_small_graph_on_the_side_makes_no_second_library(self):
        text = START + took(2216, 2251, "y", "prefill_1024", 0) + took(2176, 2188, "y", "decode") + took(1, 4, "x", "main", 0)
        self.assertEqual(C.of_log(text), "ynnpack 2176/2188")
        self.assertEqual(C.of_log(text + took(2, 9, "x", "decode_embedder", 0) + took(1, 3, "x", "odml.cache_update.impl_4", 11)), "ynnpack 2176/2188")

    def test_xnnpack_logs_one_graph_twice_and_the_whole_graph_counts(self):
        text = took(226, 406, "x", "decode") + took(1, 3, "x", "odml.cache_update.impl_4", 11) + took(2108, 2343, "x", "decode")
        self.assertEqual(C.of_log(text), "xnnpack 2108/2343")

    def test_graphs_without_a_name_give_the_library_and_no_count(self):
        line = "VERBOSE: Replacing 900 out of 1000 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 3 partitions for subgraph 0.\n"
        self.assertEqual(C.of_log(line), "xnnpack")

    def test_a_release_build_that_does_not_name_the_graphs(self):
        """A Mac's log: the delegate's own messages show that it was on; the accelerators register either way."""
        refused = "ERROR: third_party/tensorflow/lite/delegates/ynnpack/utils.cc:559 allow_blockwise was not true.\n"
        registered = START.split("\n", 1)[1]
        self.assertEqual(C.of_log(registered + refused), "ynnpack-on")
        self.assertIsNone(C.of_log(registered))
        self.assertIsNone(C.of_log(START))
        self.assertIsNone(C.of_log(""))

    def test_settings_that_leave_one_library(self):
        self.assertEqual(C.of_log(START.replace("auto", "0")), "xnnpack")
        self.assertEqual(C.of_log(START.replace("auto", "false")), "xnnpack")
        self.assertEqual(C.of_log(START.replace("auto", "true")), "ynnpack-on")
        self.assertEqual(C.of_log("enable_ynnpack: auto\nXNNPACK CPU accelerator registered.\n"), "xnnpack")       # Windows: not in the build

    def test_a_prompt_is_no_log(self):
        self.assertIsNone(C.of_log("the prompt: " + took(5, 5, "y", "decode")))
        self.assertIsNone(C.of_log(took(5, 5, "y", "decode") + "===ENGINE_OUTPUT===\n" + START))


class Record(unittest.TestCase):
    def of(self, *args, **more):
        return C.of_record("/none/r.json", record(*args, **more))

    def test_only_litert_lm_on_the_cpu_has_one(self):
        for runtime in ("litert-lm-gpu", "llama.cpp", "executorch-xnnpack", "litert-lm", "litert-lm-cpuset", ""):
            self.assertEqual(self.of(runtime=runtime), "", runtime)
        self.assertEqual(self.of("v0.19.0", runtime="litert-lm-cpu-threads8"), "xnnpack")

    def test_the_default_of_each_version(self):
        for engine, system, value in (("v0.15.0", "Android", "xnnpack"), ("v0.16.0", "macOS", "xnnpack"), ("v0.18.0", "iOS", "xnnpack"), ("v0.19.0", "Windows", "xnnpack"),
                                      ("v0.20.0", "Android", "xnnpack"), ("v0.20.1", "macOS", "xnnpack"), ("v0.20.2", "iOS", "xnnpack"),
                                      ("litertlm-android:0.17.0", "Android", "xnnpack"), ("v0.21.0", "iOS", "xnnpack"), ("v0.21.0", "Windows", "xnnpack"),
                                      ("v0.21.0", "macOS", "not recorded"), ("v0.21.0", "Android", "not recorded"),
                                      ("v0.22.0", "iOS", "not recorded"), ("v0.22.0", "Windows", "not recorded"), ("main-25016d6ef", "Android", "not recorded")):
            self.assertEqual(self.of(engine, system), value, (engine, system))

    def test_no_rule_for_a_run_that_asked(self):
        self.assertEqual(self.of("v0.19.0", runtime="litert-lm-cpu-ynnpack"), "not recorded")
        self.assertEqual(self.of("v0.19.0", ynnpackRequested="on"), "not recorded")
        self.assertEqual(self.of("v0.19.0", ynnpackRequested="default"), "xnnpack")

    def test_what_the_record_kept_of_the_log(self):
        self.assertEqual(self.of(backendRegistered=["enable_ynnpack: auto", took(1921, 2091, "y", "decode").strip()[len("VERBOSE: "):]]), "ynnpack 1921/2091")
        self.assertEqual(self.of("v0.21.0", "macOS", ynnpackLines={"ops": 339, "partitions": 0}), "ynnpack-on")
        self.assertEqual(self.of("v0.21.0", "macOS", ynnpackLines={"ops": 0, "partitions": 0}), "not recorded")
        self.assertEqual(self.of("v0.21.0", "macOS", cpuLibrary="both 1921/2091 113/312"), "both 1921/2091 113/312")

    def test_the_log_beside_the_record_comes_before_every_rule(self):
        with tempfile.TemporaryDirectory() as folder:
            for key in ("rawLog", "stderrLog", "consoleLog"):
                with open(os.path.join(folder, key + ".log"), "w") as fh:
                    fh.write(START + took(2034, 2091, "y", "decode"))
                found = C.of_record(os.path.join(folder, "r.json"), record("v0.19.0", provenance={key: key + ".log"}, backendRegistered=["enable_ynnpack: 0"]))
                self.assertEqual(found, "ynnpack 2034/2091", key)
            self.assertEqual(C.of_record(os.path.join(folder, "r.json"), record("v0.19.0", provenance={"rawLog": "gone.log"})), "xnnpack")

    def test_a_version_set_right_in_the_summary_counts(self):
        self.assertEqual(C.of_record("/none/r.json", record("v0.19.0", "macOS"), "v0.21.0"), "not recorded")

    def test_the_summary_has_it(self):
        self.assertIn("cpu_library", build_summary.DEVICE_FIELDS)
        one = {**record("v0.19.0"), "metrics": {"decodeTokensPerSecond": 9.0}, "model": {"id": "org/m"}, "task": "short-chat"}
        made = build_summary.device_row("/none/r.json", one, {}, campaign="c")
        self.assertEqual(made["cpu_library"], "xnnpack")
        last = ["security_patch", "os_build"]
        self.assertEqual([name for name in made if name not in last] + ["source_record", *last], build_summary.DEVICE_FIELDS)
        with unittest.mock.patch.object(build_summary, "corrected_engine", lambda *where: ("v0.21.0", None)):      # a stamp known to be wrong
            self.assertEqual(build_summary.device_row("/none/r.json", one, {}, campaign="c")["cpu_library"], "not recorded")

    def test_the_summary_asks_the_other_runs_of_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            raw, out = os.path.join(folder, "raw"), os.path.join(folder, "out")
            os.makedirs(os.path.join(raw, "c", "device-jsonl"))
            for name, system, more in (("a", "Android", {"backendRegistered": [took(2034, 2091, "y", "decode").strip()[len("VERBOSE: "):]]}), ("b", "macOS", {})):
                with open(os.path.join(raw, "c", "device-jsonl", name + ".json"), "w") as fh:
                    json.dump({**record("v0.21.0", system, **more), "id": name, "timestamp": f"2026-12-23T09:00:0{len(more)}Z", "task": "short-chat",
                               "model": {"id": "org/m", "file": "m.litertlm"}, "metrics": {"decodeTokensPerSecond": 9.0}}, fh)
            path, count = build_summary.build_device(raw_dirs=[raw], out_dir=out)
            with open(path, newline="") as fh:
                found = {r["platform"]: r["cpu_library"] for r in csv.DictReader(fh)}
        self.assertEqual((count, found), (2, {"android": "ynnpack 2034/2091", "mac": "ynnpack-on"}))


class SameFile(unittest.TestCase):
    def fill(self, *rows):
        C.fill(rows)
        return [r["cpu_library"] for r in rows]

    def test_a_log_of_the_same_file_and_version_answers(self):
        """The share is of the machine that logged it, so only the library itself is taken over."""
        self.assertEqual(self.fill(row("both 1921/2091 113/312", file="org_m_m.litertlm", sha="a"), row("not recorded", "mac", model="org/m/int4")),
                         ["both 1921/2091 113/312", "ynnpack-on"])
        self.assertEqual(self.fill(row("xnnpack 2366/3103"), row("not recorded", "mac"))[1], "xnnpack")
        self.assertEqual(self.fill(row("ynnpack-on", "mac"), row("not recorded", "mac"))[1], "ynnpack-on")

    def test_no_answer_from_another_case(self):
        known = "ynnpack 2034/2091"
        for other, asked in ((row(known, engine="v0.22.0"), row("not recorded", "mac")), (row(known, file="n.litertlm"), row("not recorded", "mac")),
                             (row(known, model="org/n"), row("not recorded", "mac")), (row(known, runtime="litert-lm-cpu-ynnpack"), row("not recorded", "mac")),
                             (row("xnnpack", "windows"), row("not recorded", "mac")), (row("xnnpack", "ios"), row("not recorded", "mac")),
                             (row(known), row("not recorded", "mac", runtime="litert-lm-cpu-ynnpack")),
                             (row(known, engine="v0.22.0"), row("not recorded", "mac", engine="v0.22.0"))):
            self.assertEqual(self.fill(other, asked)[1], "not recorded", (other, asked))

    def test_no_answer_where_two_files_had_one_name_or_the_logs_disagree(self):
        self.assertEqual(self.fill(row("ynnpack 5/6", sha="a"), row("not recorded", "mac", sha="b"))[1], "not recorded")
        self.assertEqual(self.fill(row("ynnpack 5/6"), row("xnnpack 5/6"), row("not recorded", "mac"))[2], "not recorded")

    def test_a_session_that_does_not_count_gives_no_answer_and_takes_none_away(self):
        aside = dict(row("ynnpack 5/6", sha="b"), session_rejected="not checked yet")
        self.assertEqual(self.fill(row("ynnpack 5/6", sha="a"), aside, row("not recorded", "mac", sha="a"))[2], "ynnpack-on")
        self.assertEqual(self.fill(aside, row("not recorded", "mac"))[1], "not recorded")


class Words(unittest.TestCase):
    def test_cells(self):
        for value, words in (("xnnpack 2108/2343", "XNNPACK"), ("xnnpack", "XNNPACK"), ("ynnpack 2034/2091", "YNNPACK"), ("both", "both"),
                             ("both 1921/2091 113/312", "both (1,921 of 2,091 operations on YNNPACK)"),
                             ("ynnpack-on", "YNNPACK on, share not recorded"), ("not recorded", "not recorded"), ("", ""), ("xnnpack / ynnpack 5/6", "XNNPACK / YNNPACK")):
            self.assertEqual(C.words(value), words)

    def test_one_value_for_the_runs_of_a_number(self):
        def of(*values):
            return C.of_rows([{"cpu_library": v} for v in values])
        self.assertEqual(of("ynnpack-on", "both 5/6 1/2", "not recorded"), "both 5/6 1/2")
        self.assertEqual(of("xnnpack", "xnnpack 5/6", "xnnpack 5/6"), "xnnpack 5/6")
        self.assertEqual(of("xnnpack 5/6", "ynnpack 5/6"), "xnnpack 5/6 / ynnpack 5/6")
        self.assertEqual((of("not recorded"), of("", ""), of()), ("not recorded", "", ""))

    def test_a_changed_library_is_told_and_an_unknown_one_is_not(self):
        both = "both 1921/2091 113/312"
        self.assertEqual(C.changed("xnnpack 2108/2343", both),
                         "the library that does the arithmetic on the CPU changed too: XNNPACK before, both (1,921 of 2,091 operations on YNNPACK) now")
        self.assertEqual(C.changed("ynnpack-on", "xnnpack"), "the library that does the arithmetic on the CPU changed too: YNNPACK (share not recorded) before, XNNPACK now")
        for before, now in (("xnnpack 5/6", "xnnpack 4/6"), ("ynnpack 5/6", both), ("not recorded", both), ("not recorded", "xnnpack"),
                            ("xnnpack", "not recorded"), ("xnnpack", ""), ("", ""), ("xnnpack / ynnpack", "ynnpack")):
            self.assertEqual(C.changed(before, now), "", (before, now))


if __name__ == "__main__":
    unittest.main()
