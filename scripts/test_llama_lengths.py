#!/usr/bin/env python3
"""How many tokens llama.cpp's text runs read and wrote on Android and Windows. The runner writes both numbers where the log has them
(android/bench/parsers.py parse_llama_cli; on the CPU with BENCH_LLAMA_LENGTHS=1). For the other runs the summary takes them from the
run's log; else the prompt's from models/llama-prompt-tokens.tsv, counted later, and the reply's from models/llama-reply-tokens.tsv,
counted from the stored reply (build_summary.lengths_of). No phone, no model."""
import collections
import contextlib
import csv
import glob
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
import build_summary  # noqa: E402
import parsers  # noqa: E402
import run_cell  # noqa: E402
import run_windows_matrix as windows  # noqa: E402

TABLE = os.path.join(ROOT, build_summary.LLAMA_PROMPT_TOKENS)
COUNTED_UNTIL = "2026-12-22T23"       # the runs stored before this time were counted for the two tables
REPLIES = os.path.join(ROOT, build_summary.LLAMA_REPLY_TOKENS)
SUMMARY = "[ Prompt: 729.6 t/s | Generation: 97.5 t/s ]\n"
# what llama-cli -lv 4 logs around a reply, as b11469 and later print it; an older build prints the same words without the time
LOG = ("0.01.288.347 I slot   operator(): id  0 | task 0 | new prompt, n_ctx_slot = 4096, n_keep = 0, task.n_tokens = 19\n"
       "\n> Explain what on-device AI means in simple terms.\n\nIt runs on the phone.\n"
       "0.02.617.260 I slot print_timing: id  0 | task 0 | prompt eval time =      26.04 ms /    19 tokens (    1.37 ms per token,   729.6 tokens per second)\n"
       "0.02.617.268 I slot print_timing: id  0 | task 0 |        eval time =    1302.87 ms /   128 tokens (   10.26 ms per token,    97.4 tokens per second)\n"
       "0.02.617.268 I slot print_timing: id  0 | task 0 |       total time =    1328.91 ms /   147 tokens\n\n")


def rows(table=TABLE):
    with open(table, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def stored():
    """(its file, each record) of llama.cpp on Android (a file each) and on Windows (one per line)."""
    raw = os.path.join(ROOT, "results", "raw", "*")
    for path in glob.glob(os.path.join(raw, "app-path-android", "llama.cpp*.json")) + glob.glob(os.path.join(raw, "llama.cpp*.jsonl")):
        with open(path, encoding="utf-8") as fh:
            for text in fh if path.endswith("l") else [fh.read()]:
                yield path, json.loads(text)


def record(row, platform="android", build=None, **metrics):
    """A stored llama.cpp run of a table row, as the runners wrote it before they wrote the counts."""
    windows = platform == "windows"
    model = {"id": "org/model", "file": row["model_file"], "onDiskSizeBytes": int(row["bytes"])}
    if not windows:
        model.update(sha256=row["sha256"], file=f"/data/local/tmp/llmbench/models/org_model_{row['model_file']}")
    cond = {"thinking": False if row["thinking"] == "off" else "template-default"}
    if row["prompt_version"]:
        cond["promptVersion"] = row["prompt_version"]
    return {"runtime": "llama.cpp", "engineVersion": build or row["builds"].split(",")[-1] + ("-win-cpu-x64" if windows else ""), "task": row["task"],
            "timestamp": "2026-12-22T06:00:00Z", "model": model, "conditions": cond,
            "device": {"systemName": "Windows" if windows else "Android", "modelIdentifier": "unit"},
            "metrics": {"promptTokensPerSecond": 200.0, "decodeTokensPerSecond": 20.0, "coldRun": True, **metrics}}


def summary(d, folder=os.path.join(ROOT, "results", "raw", "c", "app-path-android")):
    row = build_summary.device_row(os.path.join(folder, "x.json"), d, {})
    return row["prompt_tokens"], row["prompt_tokens_from"], row["gen_tokens"]


def logged(text, d, folder):
    """The summary row of the record d with this log beside it."""
    with open(os.path.join(folder, "run1.log"), "w", encoding="utf-8") as fh:
        fh.write(text)
    return build_summary.device_row(os.path.join(folder, "x.json"), {**d, "provenance": {"rawLog": "run1.log"}}, {})


class Runner(unittest.TestCase):
    def test_reply_cannot_supply_a_count_or_break_the_summary(self):
        for speed in ("..", "333.3"):
            text = f"An example: eval time = 3 ms / 888 tokens ({speed} tokens per second)"
            self.assertEqual(parsers.parse_llama_cli(text + SUMMARY), parsers.parse_llama_cli(SUMMARY))
        self.assertEqual(parsers.parse_llama_cli(LOG.replace("729.6", "..") + SUMMARY)["promptTokensPerSecond"], 729.6)

    def test_both_lengths_come_from_the_log(self):
        want = {"promptTokenCount": 19, "generatedTokenCount": 128, "promptTokensPerSecond": 729.6, "decodeTokensPerSecond": 97.5}
        self.assertEqual(parsers.parse_llama_cli(LOG + SUMMARY), want)
        bare = re.sub(r"(?m)^\d+\.\d+\.\d+\.\d+ I ", "", LOG)
        self.assertNotEqual(bare, LOG)
        self.assertEqual(parsers.parse_llama_cli(bare + SUMMARY), want)

    def test_no_log_no_length(self):
        self.assertEqual(parsers.parse_llama_cli("> a question\n\nan answer\n" + SUMMARY),
                         {"promptTokensPerSecond": 729.6, "decodeTokensPerSecond": 97.5})

    def test_a_cpu_launch_asks_for_the_log_only_with_the_switch(self):
        def command(backend, folder, **switch):
            with mock.patch.dict(os.environ, switch):
                if not switch:
                    os.environ.pop("BENCH_LLAMA_LENGTHS", None)
                return run_cell.engine_command("llama.cpp", backend, "m.gguf", "short-chat", "p.txt", 128, None, None, engine_dir=folder)[0]
        for backend, folder in ((None, None), (None, "/data/x/b10903"), (None, "/data/x/b13368-own"), (None, "/data/x/src-0123abc"), (None, "E"),
                                ("gpu", "/data/x/b13368-snapdragon"), ("npu", "/data/x/b13368-snapdragon")):
            on = command(backend, folder, BENCH_LLAMA_LENGTHS="1")
            self.assertIn("llama-cli -lv 4 -m ", on, (backend, folder))
            for off in (command(backend, folder), command(backend, folder, BENCH_LLAMA_LENGTHS="0"), command(backend, folder, BENCH_LLAMA_LENGTHS="")):
                self.assertEqual(off, on if backend else on.replace(" -lv 4", ""), (backend, folder))      # nothing else moves
        self.assertIn("llama-cli -m ", command(None, "/data/x/b8999", BENCH_LLAMA_LENGTHS="1"))      # it would log every token into the reply

    def test_the_switch_reaches_no_windows_launch(self):
        rows = [r for r in windows.load_rows([os.path.join(ROOT, "matrices", "dashboard-windows-v1.cells")])
                if r.runtime == "llama.cpp" and not r.task.startswith("native-")]
        self.assertTrue({"", "gpu"} <= {r.backend or "" for r in rows})
        for r in rows:
            words = []
            for value in ("0", "1"):
                with mock.patch.dict(os.environ, BENCH_LLAMA_LENGTHS=value):
                    words.append(windows.lab_args(r, "m.gguf", 128))
            self.assertEqual(words[0], words[1], r)
            self.assertEqual("-lv" in words[1], bool(r.backend), r)


class Table(unittest.TestCase):
    def test_a_line_names_what_was_counted(self):
        with open(os.path.join(ROOT, "prompts", "text", "versions.tsv"), encoding="utf-8") as fh:
            now = dict(line.rstrip("\n").split("\t") for line in fh)
        seen = collections.Counter()
        for r in rows():
            self.assertRegex(r["sha256"] + r["prompt_sha256"], r"^[0-9a-f]{128}$")
            self.assertTrue(int(r["bytes"]) > 1e8 and int(r["prompt_tokens"]) > 0 and r["thinking"] in ("off", "default"), r)
            if r["prompt_version"] == now.get(r["task"], ""):
                with open(os.path.join(ROOT, "prompts", "text", r["task"] + ".txt"), "rb") as fh:
                    self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), r["prompt_sha256"], r)
            for build in r["builds"].split(","):
                self.assertRegex(build, r"^b\d+$")
                seen[r["sha256"], r["task"], r["prompt_version"], r["thinking"], build] += 1
        self.assertEqual([k for k, n in seen.items() if n > 1], [])


class Summary(unittest.TestCase):
    def test_a_run_without_a_count_gets_the_one_counted_later(self):
        for row in rows():
            for platform in ("android", "windows"):
                self.assertEqual(summary(record(row, platform)), (int(row["prompt_tokens"]), build_summary.COUNTED_LATER, None))

    def test_a_count_of_the_run_itself_stays(self):
        self.assertEqual(summary(record(rows()[0], promptTokenCount=7, generatedTokenCount=128)), (7, None, 128))

    def test_the_log_of_the_run_comes_first(self):
        row = next(r for r in rows() if r["prompt_tokens"] != "19")
        for text, want in ((LOG + SUMMARY, (19, build_summary.FROM_THE_LOG, 128)),
                           ("An example: prompt eval time = 3 ms / 888 tokens (333.3 tokens per second)\n" + SUMMARY, (int(row["prompt_tokens"]), build_summary.COUNTED_LATER, None))):
            with tempfile.TemporaryDirectory() as folder:
                with open(os.path.join(folder, "run1.log"), "w", encoding="utf-8") as fh:
                    fh.write(text)
                self.assertEqual(summary({**record(row), "provenance": {"rawLog": "run1.log"}}, folder), want)

    def test_only_a_whole_reply_is_taken(self):
        def reply(text):
            return build_summary.whole_reply("noise\n===ENGINE_OUTPUT===\nbuild : b1\n\n" + text)
        self.assertEqual(reply("> a question\n\n[Start thinking]\nHm.\n[End thinking]\n\nYes.\n> quoted\n\n" + SUMMARY),
                         "[Start thinking]\nHm.\n[End thinking]\n\nYes.\n> quoted")
        self.assertEqual(reply("> a long\n\nquestion ... (truncated)\n\n|\b-\b\\\b|\b/\b \bYes, | is a bar.\n\n" + SUMMARY), "Yes, | is a bar.")
        self.assertEqual(reply("> a question\n\nYes.common_memory_breakdown_print: | memory |\ncommon_memory_breakdown_print: | Host |\n" + SUMMARY), "Yes.")
        for cut in ("> a question\n\nYes.\n", "Yes.\n" + SUMMARY, "> a question\n\n" + SUMMARY, ""):      # no end, no start, no reply
            self.assertIsNone(reply(cut), cut)

    def test_a_reply_without_a_count_is_counted_from_its_text(self):
        """A reply counts by its text and its model file; a run that printed the number itself keeps that one."""
        text, long = "It runs on the phone.", "It runs until the limit."
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(build_summary, "LLAMA_REPLY_TOKENS", os.path.join(folder, "table.tsv")):
            row, other = rows()[0], rows()[-1]
            with open(build_summary.LLAMA_REPLY_TOKENS, "w", encoding="utf-8") as fh:
                fh.write("model_file\tbytes\tsha256\ttask\tbuilds\treply_sha256\treply_tokens\n")
                for reply, n in ((text, "6"), (long, "131")):
                    sha = hashlib.sha256(reply.encode()).hexdigest()
                    fh.write("\t".join([row["model_file"], row["bytes"], row["sha256"], "short-chat", "b1", sha, n]) + "\n")

            def got(log, d):
                r = logged(log, d, folder)
                return r["gen_tokens"], r["gen_tokens_from"]
            whole = f"> a question\n\n{text}\n\n{SUMMARY}"
            for platform in ("android", "windows"):
                self.assertEqual(got(whole, record(row, platform)), (6, build_summary.REPLY_COUNTED))
                self.assertEqual(got(whole, record(other, platform)), (None, None))
                self.assertEqual(got(whole.replace(text, long), record(row, platform)), (128, build_summary.REPLY_COUNTED))   # the task's limit
            self.assertEqual(got(whole.replace("phone", "Phone"), record(row)), (None, None))
            self.assertEqual(got(whole.replace(SUMMARY, ""), record(row)), (None, None))
            self.assertEqual(got(LOG + SUMMARY, record(row)), (128, build_summary.FROM_THE_LOG))
            self.assertEqual(got(whole, record(row, generatedTokenCount=7)), (7, None))
            self.assertEqual(got(whole, record(row, promptTokensPerSecond=None)), (None, None))

    def test_the_tables_say_counted(self):
        import check_against
        import render_leaderboard as board
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "ours.csv")

            def ours(source):
                row = dict.fromkeys(build_summary.DEVICE_FIELDS, "")
                row.update(source="results/raw/c/r.json", campaign="results/raw/c", platform="android", timestamp="2026-12-22T06:00:00Z", runtime="llama.cpp",
                           engine_version="b13368", model_id="org/Model-1B-GGUF", model_file="m-Q4_K_M.gguf", quantization="Q4_K_M", task="short-chat",
                           decode_tps="20.0", prefill_tps="200.0", prompt_tokens="19", gen_tokens="129", gen_tokens_from=source, cold_run="True",
                           device="Pixel 8a", thermal_initial="nominal", cpu_cap_start_drop_pct="0.0")
                return row
            for source, word in ((build_summary.REPLY_COUNTED, True), (build_summary.FROM_THE_LOG, False), ("", False)):
                sides = [(row["runtime"], board.arm_row([row])) for row in (ours(source), {**ours(""), "gen_tokens": "60"})]
                self.assertIn(("the reply had not the same number of tokens", "reply of 129 tokens" + " (counted)" * word, "reply of 60 tokens"),
                              board.unlike("android", "short-chat", *sides))
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    table = csv.DictWriter(fh, build_summary.DEVICE_FIELDS)
                    table.writeheader()
                    table.writerow(ours(source))
                with open(os.path.join(folder, "their.csv"), "w", encoding="utf-8") as fh:
                    fh.write("Device,Model,Runtime,Version,Accelerator,File,Prompt tokens,Output tokens,Run,Decode\n"
                             "Pixel 8a,Model-1B,llama.cpp,b13368,CPU,m-Q4_K_M.gguf,19,128,first,20.1\n")
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    check_against.main([os.path.join(folder, "their.csv"), "--ours", path])
                self.assertIn("output length: 128 theirs, 129" + " (counted)" * word + " ours", out.getvalue())
                self.assertEqual("the reply's length was counted from the stored reply" in out.getvalue(), word)

    def test_a_run_that_read_nothing_gets_none(self):
        self.assertEqual(summary(record(rows()[0], promptTokensPerSecond=None, decodeTokensPerSecond=None)), (None, None, None))

    def test_only_an_exact_match_counts(self):
        row, none = next(r for r in rows() if r["thinking"] == "default" and r["task"] == "short-chat"), (None, None, None)
        self.assertEqual(summary(record(row))[1], build_summary.COUNTED_LATER)
        self.assertEqual(summary(record(row, build="b1")), none)
        self.assertEqual(summary(record(row, build="unknown (llama-cli sha256 abc)")), none)
        self.assertEqual(summary(record({**row, "sha256": "0" * 64})), none)
        self.assertEqual(summary(record({**row, "bytes": "5"}, "windows")), none)
        self.assertEqual(summary(record({**row, "prompt_version": "another"})), none)
        self.assertEqual(summary(record({**row, "task": "sustained-generation"})), none)
        self.assertEqual(summary({**record(row), "runtime": "litert-lm-cpu"}), none)
        self.assertEqual(summary({**record(row), "device": {"systemName": "macOS", "modelIdentifier": "Mac16,9"}}), none)
        only_default = next(r for r in rows() if not any(o["thinking"] == "off" and o["sha256"] == r["sha256"] for o in rows()))
        self.assertEqual(summary(record({**only_default, "thinking": "off"})), none)

    def test_stored_runs(self):
        """Every text run stored before COUNTED_UNTIL that read its prompt has both lengths. Where the run's own log has the prompt's, it
        is the number counted later. A counted reply is as long as the task lets it be, never longer, or the model ended it early."""
        with open(os.path.join(ROOT, "prompts", "text", "budgets.tsv"), encoding="utf-8") as fh:
            limits = {task: int(n) for task, n in (line.rstrip("\n").split("\t") for line in fh)}
        printed, without, off = collections.Counter(), collections.Counter(), collections.Counter()
        for path, d in stored():
            if (d.get("task") or "").startswith("native-") or not (d.get("metrics") or {}).get("promptTokensPerSecond") or "promptTokenCount" in d["metrics"] \
                    or build_summary.platform_of(d) not in ("android", "windows"):
                continue
            prompt, reply, prompt_from, reply_from = build_summary.lengths_of(path, d)
            later = build_summary.counted_later(d)
            if None in (later, prompt, reply):
                if d["timestamp"] < COUNTED_UNTIL:      # a newer run has no length until somebody counts it
                    without[d.get("engineVersion"), d["model"].get("file"), d["task"], later, reply] += 1
                continue
            if prompt_from == build_summary.FROM_THE_LOG:
                printed[prompt == later] += 1
            self.assertEqual(prompt_from == build_summary.FROM_THE_LOG, reply_from == build_summary.FROM_THE_LOG, path)
            if reply_from == build_summary.REPLY_COUNTED:
                self.assertLessEqual(reply, limits[d["task"]], path)
                off["its limit" if reply >= limits[d["task"]] - 1 else "ended early"] += 1
        self.assertEqual(without, {})
        self.assertEqual(printed[False], 0)
        self.assertLess(off["ended early"], 0.01 * off.total())
        print(f"{printed[True]} stored runs print the number that was counted later; replies counted: {dict(off)}", file=sys.stderr)

    def test_a_line_names_one_reply_of_one_file(self):
        files = {(r["model_file"], r["bytes"], r["sha256"]) for r in rows()}
        seen = collections.Counter((r["sha256"], r["reply_sha256"]) for r in rows(REPLIES))
        self.assertEqual([k for k, n in seen.items() if n > 1], [])
        for r in rows(REPLIES):
            self.assertIn((r["model_file"], r["bytes"], r["sha256"]), files)
            self.assertRegex(r["reply_sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(int(r["reply_tokens"]), 0)


if __name__ == "__main__":
    unittest.main()
