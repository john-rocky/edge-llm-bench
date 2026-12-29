#!/usr/bin/env python3
"""The widths inside which two numbers count as about the same (scripts/widths.py, methodology/widths.tsv)."""
import contextlib
import csv
import datetime
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import new_records
import published_devices
import widths
from bench_common import in_cells

# The short chat's widths of one day, for the reply speed, the prompt speed and the time to the first word. The file's own are counted anew with each day's
# records (widths.counted), so a test that names a number of them reads this table.
CHAT_WIDTHS = {("Mac", "CPU"): (5, 10, 10), ("Mac", "GPU"): (5, 25, 20), ("iPhone", "CPU"): (5, 15, 5), ("iPhone", "GPU"): (5, 25, 20),
               ("Windows PC", "CPU"): (5, 10, 10), ("Windows PC", "GPU"): (5, 15, 15), ("Windows PC", "NPU"): (5, 15, 15), ("Linux PC", "CPU"): (5, 5, 5),
               ("Linux PC", "GPU"): (5, 25, 20), ("Android", "CPU"): (5, 80, 40), ("Android", "GPU"): (15, 20, 15), ("Android", "NPU"): (30, 25, 40)}


@contextlib.contextmanager
def chat_widths():
    """The file with CHAT_WIDTHS in it, read by the function that reads the real one. The widths of the texts are set by hand, so they stay the file's; the lines of your
    own devices are another file."""
    with open(widths.WIDTHS_TSV, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    for r in rows:
        if r["task"] == widths.CHAT and not r["how_counted"].startswith(widths.SPECIAL):
            r["width_percent"] = str(CHAT_WIDTHS[r["device_kind"], r["processor"]][list(widths.NUMBER.values()).index(r["number"])])
    with tempfile.TemporaryDirectory() as tmp:
        with open(Path(tmp, "widths.tsv"), "w", newline="", encoding="utf-8") as fh:
            out = csv.DictWriter(fh, rows[0], delimiter="\t", lineterminator="\n")
            out.writeheader()
            out.writerows(rows)
        readers = widths.lines, widths.state_lines, widths.sampler_lines, widths.prompt_lines
        with patch.object(widths, "WIDTHS_TSV", fh.name):
            for reader in readers:
                reader.cache_clear()
            try:
                yield
            finally:
                for reader in readers:
                    reader.cache_clear()


class TheFile(unittest.TestCase):
    def test_every_place_has_a_line_with_its_count(self):
        want = {(kind, place, number, task) for kind in widths.KIND.values() for place in ("CPU", "GPU", "NPU")[:3 if kind in ("Android", "Windows PC") else 2] for number in widths.NUMBER.values() for task in (widths.TEXT, widths.CHAT)}
        self.assertEqual(want - set(widths.lines()), set())
        for key, line in widths.lines().items():
            with self.subTest(key):
                self.assertGreaterEqual(float(line["width_percent"]), widths.ELSEWHERE)
                self.assertLessEqual(int(line["sets_past_the_width"]), int(line["sets"]))
                self.assertEqual(bool(int(line["sets"])), bool(line["measured_on"]))

    def test_the_width_is_what_its_count_or_its_neighbours_give(self):
        far = {}
        for key, line in widths.lines().items():
            with self.subTest(key):
                if not int(line["sets"]):
                    self.assertEqual((line["how_counted"], float(line["width_percent"])), (widths.NOT_COUNTED, widths.beside(key, widths.lines())))
                    continue
                self.assertGreaterEqual(int(line["sets"]), widths.FEWEST)
                counted = line["one_in_twenty_lies_past_percent"]
                if key[3] == widths.CHAT:
                    self.assertEqual(line["width_percent"], counted)
                elif int(counted) > 2 * float(line["width_percent"]) and not line["note"]:       # the widths of the texts are set by hand, with the count beside them
                    far[key] = 2 * float(line["width_percent"])
        self.assertEqual(new_records.overdue(self.without_a_note(far)), [])

    def without_a_note(self, far):
        """{line: twice its width} -> [(the day of the newest set that lies past it, what is missing)]"""
        if not far:
            return []
        with (Path(widths.ROOT) / "results/summary/device-runs.csv").open(newline="", encoding="utf-8") as fh:
            found = list(widths.sets(in_cells(list(csv.DictReader(fh))), widths.left_out()))
        how = {k: line["how_counted"] for k, line in widths.lines().items()}        # the count takes one kind of sets
        days = {k: max((x["day"] for x in found if (x["device_kind"], x["processor"], x["number"], x["task"], x["how"]) == (*k, how[k]) and x["move"] > limit), default="2026-01-01")
                for k, limit in far.items()}
        return [(days[k], f"methodology/widths.tsv: the {k[2]} of a text on {k[0]}, {k[1]}: more than one set in twenty lies past twice the width, and no note says why") for k in far]

    def test_a_count_past_twice_the_width_of_a_text_waits_for_its_note(self):
        """A session can bring such a set at any hour. The test names it at once and fails some days later."""
        key = "Windows PC", "CPU", "reply speed", widths.TEXT
        stored, today = widths.lines(), datetime.date.today()
        for days, late in ((0, 0), (new_records.DAYS + 1, 1)):
            day = str(today - datetime.timedelta(days))
            one = dict(zip(("device_kind", "processor", "number", "task"), key), day=day, move=15.1, how=stored[key]["how_counted"])
            others = dict(one, day="2026-10-01", move=9.0), dict(one, day=str(today), how="another kind")
            with self.subTest(days=days), patch.object(widths, "sets", lambda rows, without: [one, *others]), \
                    contextlib.redirect_stdout(io.StringIO()) as said:
                gaps = self.without_a_note({key: 10.0})
                self.assertEqual([d for d, _ in gaps], [day])
                self.assertEqual(len(new_records.overdue(gaps)), late)
                self.assertEqual("needs a person" in said.getvalue(), not late)
        self.assertEqual(self.without_a_note({}), [])
        self.assertIn(key, stored)

    def test_the_readers_ask_by_runtime_or_by_processor(self):
        for platform, at, metric, percent in (("android", "litert-lm-gpu", "decode_tps", 20), ("android", "GPU", "prefill_tps", 30), ("android", "llama.cpp", "ttft_ms", 10),
                                              ("mac", "litert-lm", "decode_tps", 5), ("windows", "integrated GPU", "decode_tps", 5), ("android", "NPU", "decode_tps", 20),
                                              ("a new system", "GPU", "decode_tps", 5)):
            with self.subTest(platform=platform, at=at):
                self.assertEqual(widths.width(platform, at, metric), percent)
                self.assertEqual(widths.width(platform, at, metric, "native-benchmark-1024x256"), percent)

    def test_the_short_chat_has_a_width_of_its_own(self):
        # Once enough sets have four launches, the count switches to comparisons inside one set of runs.
        # Either way, both processors must read the short chat's own line.
        prompt = widths.NUMBER["prefill_tps"]
        for how in (widths.NEXT, widths.WITHIN):
            table = {("Android", "GPU", prompt, widths.CHAT): dict(task=widths.CHAT, processor="GPU", how_counted=how, width_percent="20"),
                     ("Android", "GPU", prompt, widths.TEXT): dict(task=widths.TEXT, processor="GPU", how_counted=widths.WITHIN, width_percent="30"),
                     ("Android", "CPU", prompt, widths.CHAT): dict(width_percent="80"),
                     ("Android", "CPU", prompt, widths.TEXT): dict(width_percent="10")}
            with self.subTest(how=how), patch.object(widths, "lines", return_value=table):
                line = widths.line("android", "litert-lm-gpu", "prefill_tps", "short-chat")
                self.assertEqual((line["task"], line["processor"], line["how_counted"]), (widths.CHAT, "GPU", how))
                self.assertEqual(widths.width("android", "llama.cpp", "prefill_tps", "short-chat"), 80)
                self.assertEqual(widths.width("android", "llama.cpp", "prefill_tps"), 10)
                self.assertNotEqual(widths.width("android", "llama.cpp", "prefill_tps", "short-chat"), widths.width("android", "llama.cpp", "prefill_tps"))

    def test_the_short_chat_uses_the_count_of_the_phone_group(self):
        """The CPU and NPU have different counts for the short chat."""
        with chat_widths():
            for metric, percent in (("prefill_tps", 80), ("ttft_ms", 40)):
                self.assertEqual(widths.width("android", "litert-lm-cpu", metric, "short-chat"), percent)
                self.assertEqual(widths.said("android", "CPU", metric, "short-chat"), f"{percent} %")
                self.assertEqual(widths.width("android", "CPU", metric, "long-context-1024-gen256"), 10)
                self.assertEqual(widths.width("android", "NPU", metric, "short-chat"), 25 if metric == "prefill_tps" else 40)
            self.assertEqual(widths.width("android", "CPU", "decode_tps", "short-chat"), 5)

    def test_each_short_chat_is_read_from_its_own_line_of_the_file(self):
        """The same look-up on the file as it is today, whatever its numbers are: the file is read here without that function."""
        with open(widths.WIDTHS_TSV, encoding="utf-8") as fh:
            head, *rows = (ln.rstrip("\n").split("\t") for ln in fh)
        rows = [dict(zip(head, r)) for r in rows]
        for platform, kind in widths.KIND.items():
            for line in rows:
                place, number = line["processor"], line["number"]
                if (line["device_kind"], line["task"]) == (kind, widths.CHAT) and not line["how_counted"].startswith(widths.SPECIAL):
                    metric = next(m for m, name in widths.NUMBER.items() if name == number)
                    with self.subTest(platform=platform, place=place, metric=metric):
                        self.assertEqual(widths.width(platform, place, metric, "short-chat"), float(line["width_percent"]))
                        self.assertEqual(widths.said(platform, place, metric, "short-chat"), f"{float(line['width_percent']):g} %" + ("" if int(line["sets"]) else ", not measured yet"))

    def test_the_listed_phones_do_not_change_widths_tsv(self):
        listed = published_devices.pattern()
        with (Path(widths.ROOT) / "results/summary/device-runs.csv").open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        public = [r for r in rows if r["platform"] != "android" or not listed.search(r["device"])]
        with tempfile.TemporaryDirectory() as folder:
            def count(name, records):
                directory = Path(folder) / name / "methodology"
                directory.mkdir(parents=True)
                first, local = directory / "widths.tsv", directory / "widths-local.tsv"
                first.write_bytes(Path(widths.WIDTHS_TSV).read_bytes())
                widths.rebuild(records, first, local, widths.left_out())
                return first, local

            first, local = count("public", public)
            self.assertFalse(local.exists())
            self.assertIsNone(listed.search(first.read_text(encoding="utf-8")))
            self.assertIsNone(listed.search(Path(widths.WIDTHS_TSV).read_text(encoding="utf-8")))     # the table in use can be older than the newest records
            both, local = count("both", rows)
            self.assertEqual(both.read_bytes(), first.read_bytes())
            self.assertEqual(local.exists(), len(rows) > len(public))
            if local.exists():
                self.assertEqual(local.read_bytes().splitlines()[0], first.read_bytes().splitlines()[0])
                self.assertEqual(set(widths.lines(local)), {k for k in widths.lines(first) if k[0] == "Android"})
                for r in widths._read(local):
                    for name in filter(None, r["measured_on"].split(", ")):
                        self.assertRegex(name, listed)
                self.assertTrue(widths.state_lines(local))

    def test_the_words_say_where_nobody_measured(self):
        reply, prompt = widths.NUMBER["decode_tps"], widths.NUMBER["prefill_tps"]
        table = {("Linux PC", "CPU", reply, widths.TEXT): dict(width_percent="5", sets="0"),
                 ("Android", "NPU", reply, widths.TEXT): dict(width_percent="20", sets="0"),
                 ("Android", "GPU", reply, widths.TEXT): dict(width_percent="20", sets="5"),
                 ("Linux PC", "GPU", prompt, widths.CHAT): dict(width_percent="25", sets="0")}
        with patch.object(widths, "lines", return_value=table):
            self.assertEqual(widths.said("linux", "CPU", "decode_tps"), "5 %, not measured yet")
            self.assertEqual(widths.said("android", "NPU", "decode_tps"), "20 %, not measured yet")
            self.assertEqual(widths.said("android", "GPU", "decode_tps"), "20 %")
            self.assertTrue(widths.said("linux", "GPU", "prefill_tps", "short-chat").endswith(" %, not measured yet"))
            table["Linux PC", "CPU", reply, widths.TEXT]["sets"] = "5"
            self.assertEqual(widths.said("linux", "CPU", "decode_tps"), "5 %")


def row(platform, at, cold, runtime="litert-lm", n="", source="one file"):
    return {"platform": platform, "runtime": runtime, "source": source, "timestamp": f"2026-12-01T00:00:{at:02d}Z", "cold_run": str(cold), "launch_pass": n}


class TheCount(unittest.TestCase):
    def test_attention_programs_have_separate_widths(self):
        from test_same_state import row, Q4_0, NATIVE, FIRST, FULL
        plain = [row("android", "llama.cpp-gpu", NATIVE, True, 20, 2 * i, pass_state=FIRST, **Q4_0) for i in range(4)]
        chip = [dict(r, harness_stamp=r["harness_stamp"] + "+onchip-attention", decode_tps="40",
                     timestamp=r["timestamp"].replace(":00Z", ":30Z")) for r in plain]
        with self.subTest("within"):
            self.assertEqual([x["move"] for x in widths.sets(plain + chip) if x["number"] == "reply speed"], [0, 0])
        later = [dict(r, campaign="later", pass_state=FULL, cold_run="False") for r in chip]
        with self.subTest("between"):
            self.assertFalse(list(widths.state_moves(plain + later)))

    def test_two_prompts_count_only_alternating_runs_of_one_file(self):
        from test_same_state import row, FOUR, NATIVE, FULL, FIRST
        from bench_common import in_cells, text_prompt

        def runs(name, speed, late=1):       # late: how many ms after its prompt the first token of the text comes
            return [row("mac", "litert-lm", NATIVE, cold, 100, i * 2 + int(not cold), model_id=FOUR["model_id"],
                        model_file=name, beside="two-prompts", pass_state=FIRST if cold else FULL,
                        harness_stamp="cli+litert-one-engine" + ("+text-prompt" if text else ""),
                        prefill_tps=str(100 if text else speed), ttft_ms=str(1024000 / (100 if text else speed) + (late if text else 1)), first_step_ms="1")
                    for i, text in enumerate((True, False, False, True)) for cold in (True, False)]

        rows = runs("a.litertlm", 106) + runs("b.litertlm", 110)
        self.assertFalse(in_cells(rows))
        for key in ("campaign", "engine_version", "engine_artifact", "context_tokens", "run_settings", "model_file", "pass_state"):
            unlike = [dict(r, **{key: FIRST if key == "pass_state" else "another"}) if text_prompt(r) else r for r in rows]
            self.assertFalse(list(widths.prompt_moves(unlike)), key)
        blocked = sorted(rows, key=text_prompt)
        self.assertFalse(list(widths.prompt_moves([dict(r, timestamp=str(100 + i)) for i, r in enumerate(blocked)])))
        self.assertFalse(list(widths.prompt_moves(rows, {("2026-12-23-fixture-mac", "GPU")})))
        self.assertFalse(list(widths.prompt_moves([dict(r, model_id="org/MoE") for r in rows])))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "widths.tsv"
            widths.write_group(path, rows, widths.lines(), frozenset())
            lines = {r["number"]: r for r in widths._read(path) if r["how_counted"] == "two prompts"}
            self.assertEqual(set(lines), set(widths.NUMBER.values()))
            self.assertEqual({(r["sets"], r["model_files"]) for r in lines.values()}, {("2", "2")})
            for metric in ("prefill_tps", "ttft_ms"):
                line = lines[widths.NUMBER[metric]]
                self.assertEqual((line["largest_file"], line["largest_percent"], line["width_percent"]), ("b.litertlm", "10.0", "15.0"))
            self.assertEqual(lines["reply speed"]["width_percent"], "0.0")
            self.assertEqual(set(widths.lines(path)), set(widths.lines()))
            self.assertFalse(widths.state_lines(path))
            self.assertFalse(widths.sampler_lines(path))
            self.assertEqual(len(widths.prompt_lines(path)), 3)
            aside = Path(folder) / "aside.tsv"      # a session that does not count gives no line
            widths.write_group(aside, [dict(r, session_rejected="not checked yet") for r in rows], widths.lines(), frozenset())
            self.assertFalse(widths.prompt_lines(aside))

        faster = runs("a", 95)
        self.assertEqual([x["move"] for x in widths.prompt_moves(faster)], [0, 0, 0])
        self.assertFalse(list(widths.sets(faster)))
        self.assertFalse(list(widths.state_moves([r for r in faster if text_prompt(r) == (r["cold_run"] == "True")])))
        inside = runs("a", 101)
        for r, speed in zip((r for r in inside if text_prompt(r) and r["cold_run"] == "False"), (95, 105)):
            r["prefill_tps"] = str(speed)
        moves = {x["number"]: x["move"] for x in widths.prompt_moves(inside)}
        self.assertAlmostEqual(moves["time to the first word"], 10)
        self.assertAlmostEqual(moves["prompt speed"], 10)
        tokens = runs("a", 100, 300)        # the prompt took as long: only the message took longer to be made into tokens
        self.assertEqual([x["move"] for x in widths.prompt_moves(tokens)], [0, 0, 0])

    def test_a_gain_counts_only_where_it_was_measured(self):
        task = "native-benchmark-1024x256"
        measured = {(device, place, "LiteRT-LM", "prompt speed", task): value
                    for device, place, value in (("A", "GPU", 0), ("B", "GPU", 4), ("C", "GPU", 9), ("A", "CPU", 12))}
        with patch.object(widths, "prompt_lines", return_value=measured):
            for device, arm, expected in (("A", "litert-lm", 0), ("B", "litert-lm", 4), ("D", "litert-lm", 0), ("A", "litert-lm-cpu", 12),
                                          ("D", "litert-lm-gpu-igpu", 0), ("B", "litert-lm-cpu", 0), ("D", "litert-lm-npu", 0)):
                self.assertEqual(widths.prompt_line("mac", device, arm, "prefill_tps", task), expected)
            self.assertEqual(widths.prompt_line("mac", "A", "litert-lm", "ttft_ms", task), 0)
            self.assertEqual(widths.prompt_line("mac", "A", "litert-lm", "prefill_tps", "native-benchmark-20x128"), 0)

    def test_two_states_of_each_windows_program_have_their_own_line(self):
        raw = os.path.join(widths.ROOT, "results", "raw")
        if not os.path.isdir(raw) or not any("-windows-package-" in name for name in os.listdir(raw)):
            self.skipTest("No records of Google's Windows package are in this repository.")
        import render_leaderboard as board

        with open(os.path.join(widths.ROOT, "results", "summary", "device-runs.csv"), newline="", encoding="utf-8") as fh:
            rows = [r for r in csv.DictReader(fh) if r["campaign"].endswith("2026-12-24-windows-package-q06")
                    and r["task"] == "native-benchmark-1024x256" and r["runtime"] == "litert-lm-cpu"]
        moves = [r for r in widths.state_moves(rows) if r["number"] == "reply speed"]
        lines = list(widths.states_counted(moves))
        self.assertEqual({r["runtimes"] for r in lines}, {"LiteRT-LM", "Google's package for Windows"})
        self.assertEqual([r["sets"] for r in lines], [1, 1])
        self.assertEqual(len(lines), 2)
        own, package = [board.arm_row([r for r in rows if bool(board.of_package(r)) == official]) for official in (False, True)]
        task = rows[0]["task"]
        later = "llama.cpp", {"state": widths.STATES[-1]}
        with patch.object(widths, "state_lines", return_value={
            (r["measured_on"], r["processor"], r["runtimes"], r["number"], r["task"], *r["how_counted"][len(widths.IN_TWO_STATES):].split(", ")): r
            for r in lines if r["runtimes"] == "LiteRT-LM"
        }), patch.object(board, "headline_state", side_effect=lambda plat, task, a: a["state"]):
            for a, available in ((own, True), (package, False)):
                earlier = "litert-lm-cpu", dict(a, state=widths.STATES[0])
                self.assertEqual(board.state_line("windows", task, later, earlier, "decode_tps") is not None, available)

    def test_the_launches_are_dealt_in_turn(self):
        self.assertAlmostEqual(widths.move([1969, 1741, 1898, 1489, 1985, 1457]), 32.23, places=1)
        self.assertEqual(widths.move([100, 100, 100, 100]), 0)
        self.assertAlmostEqual(widths.move([100, 80, 100, 80]), widths.move([80, 100, 80, 100]))

    def test_two_cache_modes_do_not_make_one_set_of_four(self):
        rows = [{**dict.fromkeys(widths.SET, ""), **row("windows", i, True, "litert-lm-cpu"),
                 "campaign": "one", "task": "native-benchmark-1024x256", "engine_version": "v0.21.0",
                 "harness_stamp": "cli+package" + ("+weight-cache-kept" if i % 2 else "")} for i in range(4)]
        self.assertEqual(list(widths.sets(rows)), [])

    def test_a_windows_weight_cache_build_is_not_a_fourth_launch(self):
        from build_summary import DEVICE_FIELDS
        rows = [{**dict.fromkeys(DEVICE_FIELDS, ""), **row("windows", i, True, "litert-lm-cpu"),
                 "campaign": "one", "task": "native-benchmark-1024x256", "engine_version": "v0.21.0",
                 "harness_stamp": "cli+package", "first_ever": str(i == 0), "decode_tps": "10",
                 "run_settings": "CPU weight cache=" + ("loaded" if i else "built")} for i in range(5)]
        self.assertEqual(list(widths.sets(rows[:4])), [])
        self.assertEqual(len(list(widths.sets(rows))), 1)

    def test_one_in_twenty_may_lie_past(self):
        self.assertEqual(widths.one_in_twenty([]), "")
        self.assertEqual(widths.one_in_twenty([1.0] * 19 + [90.0]), 5)
        self.assertEqual(widths.one_in_twenty([1.0] * 18 + [90.0]), 90)
        self.assertEqual(widths.one_in_twenty([5.0, 15.1]), 20)

    def test_the_passes_of_a_launch_are_one_launch(self):
        for platform in ("mac", "ios", "linux"):
            self.assertEqual([len(x) for x in widths.launches([row(platform, 1, True), row(platform, 2, False), row(platform, 3, False), row(platform, 9, True), row(platform, 10, False)])], [3, 2])
        self.assertEqual([len(x) for x in widths.launches([row("windows", 1, False, n="2"), row("windows", 1, True, n="1"), row("windows", 9, True, n="1"), row("windows", 12, True)])], [2, 1, 1])
        self.assertEqual(len(widths.launches([row("mac", 1, True, "executorch"), row("mac", 2, False, "executorch")])), 2)
        for arm, stamp in (("executorch-mlx", "+passes"), ("executorch-xnnpack", "+passes+threads-8")):    # its program that makes several
            rows = [dict(row("mac", at, at in (1, 5), arm), harness_stamp="executorch-mac-v1-2026-10-08" + stamp) for at in range(1, 9)]
            self.assertEqual([len(x) for x in widths.launches(rows)], [4, 4])
        passes = [row("android", at, at in (1, 11), source=f"folder/{name}_iter{n}.json") for name, begin in (("r1", 0), ("r2", 10)) for n, at in ((1, begin + 1), (2, begin + 2), (3, begin + 3))]
        self.assertEqual([len(x) for x in widths.launches(passes)], [3, 3])

    def test_only_the_last_attempt_counts_toward_a_set(self):
        first = [dict(row("android", at, True), made_again="first", decode_tps=5) for at in (1, 2, 3)]
        again = [dict(row("android", at, True), made_again="again", decode_tps=10) for at in (4, 5, 6, 7)]
        for launch in first + again:
            launch.update({key: launch.get(key, "") for key in widths.SET})
            launch.update(engine_version="v1", task="long-context-1024-gen256", campaign="night")
        # Without the column, older summaries count every launch.
        old = [{key: value for key, value in launch.items() if key != "made_again"} for launch in first + again[:3]]
        with patch.object(widths, "numbers", side_effect=lambda at, runs: ("", {"decode_tps": runs[0]["decode_tps"]})):
            self.assertEqual(len(list(widths.sets(old))), 1)
            self.assertEqual(list(widths.sets(first + again[:3])), [])
            counted, = widths.sets(first + again)
        self.assertEqual((counted["how"], counted["move"], counted["launches"]), (widths.WITHIN, 0.0, "10, 10 against 10, 10"))

    def test_a_step_needs_two_sessions_measured_alike_and_neither_left_out(self):
        said, real = [], widths.numbers
        widths.numbers = lambda at, some: ("", {"decode_tps": float(some[0]["decode_tps"]), "prefill_tps": None, "ttft_ms": None})
        try:
            for change, without in (({}, ()), ({"cpu_mask": "f0"}, ()), ({"cpu_threads": "2"}, ()), ({"run_settings": "ynnpack=on"}, ()), ({"prompt_version": "2"}, ()), ({}, (("b", "*"),)),
                                    ({}, (("b", "litert-lm-cpu"),)), ({}, (("b", "CPU"),)), ({}, (("b", "GPU"),))):
                rows = [{**dict.fromkeys((*widths.SET, *widths.WAY), ""), "platform": "android", "runtime": "litert-lm-cpu", "task": "short-chat", "engine_version": "v1", "campaign": f"results/raw/{name}",
                         "source": name, "timestamp": f"2026-12-0{day}T00:00:00Z", "cold_run": "True", "decode_tps": speed, **more} for name, day, speed, more in (("a", 1, "10", {}), ("b", 2, "11", change))]
                said.append([x["move"] for x in widths.sets(rows, frozenset(without))])
        finally:
            widths.numbers = real
        self.assertEqual(said, [[10.0], [], [], [], [], [], [], [], [10.0]])

    def test_the_count_is_made_anew_and_the_width_stays(self):
        key = ("Mac", "GPU", "reply speed", widths.TEXT)
        old = {key: {"device_kind": "Mac", "processor": "GPU", "number": "reply speed", "task": widths.TEXT, "width_percent": "5", "sets": "0"}}
        one = {"device_kind": "Mac", "processor": "GPU", "number": "reply speed", "task": widths.TEXT, "how": widths.WITHIN, "runtime": "LiteRT-LM", "file": "a", "device": "a Mac", "day": "2026-12-01", "launches": "1, 1 against 1, 1"}
        found = [{**one, "move": 3.0}] * 4 + [{**one, "move": 7.0, "day": "2026-12-02"}, {**one, "move": 40.0, "task": widths.CHAT}, {**one, "move": 90.0, "processor": "CPU"}]
        line, = widths.counted(found, old)
        self.assertEqual((line["width_percent"], line["sets"], line["sets_past_the_width"], line["largest_percent"], line["largest_day"], line["days"]), ("5", 5, 1, 7.0, "2026-12-02", 2))
        line, = widths.counted(found[1:], old)
        self.assertEqual((line["width_percent"], line["sets"], line["how_counted"]), ("5", 0, widths.NOT_COUNTED))

    def test_a_short_chat_is_counted_from_session_to_session_where_a_session_has_too_few(self):
        key = ("Mac", "GPU", "reply speed", widths.CHAT)
        old = {key: {"device_kind": "Mac", "processor": "GPU", "number": "reply speed", "task": widths.CHAT, "width_percent": "10"}}
        one = {"device_kind": "Mac", "processor": "GPU", "number": "reply speed", "task": widths.CHAT, "runtime": "LiteRT-LM", "file": "a", "device": "a Mac", "day": "2026-12-01", "launches": ""}
        few, steps = [{**one, "how": widths.WITHIN, "move": 1.0}] * 4, [{**one, "how": widths.NEXT, "move": 12.0}] * 5
        self.assertEqual([(l["how_counted"], l["sets"], l["one_in_twenty_lies_past_percent"]) for l in widths.counted(few + steps, old)], [(widths.NEXT, 5, 15)])
        self.assertEqual([(l["how_counted"], l["sets"]) for l in widths.counted(few + few[:1] + steps, old)], [(widths.WITHIN, 5)])
        self.assertEqual([(l["how_counted"], l["sets"]) for l in widths.counted(few + steps[:4], old)], [(widths.NOT_COUNTED, 0)])


if __name__ == "__main__":
    unittest.main()
