#!/usr/bin/env python3
"""Tests of count_conditions.py, with made-up rows.

  python3 scripts/test_count_conditions.py"""
import contextlib
import csv
import io
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import build_summary  # noqa: E402
import count_conditions as count  # noqa: E402
import render_leaderboard as board  # noqa: E402
from test_same_state import FOUR, LONG, SHORT, row  # noqa: E402

CHAT, TEXT = "every chat task", "every long task"


def sets(*speeds, arm="litert-lm", task=LONG, plat="mac", first=0, **extra):
    """One set of runs a speed, on days that follow each other: a first pass and three later ones; on a phone two launches with their first pass."""
    phone = plat == "android"
    return [row(plat, arm, task, phone or i == 0, speed, campaign=f"results/raw/2026-12-{first + n + 1:02d}-fixture-{plat}", timestamp=f"2026-12-{first + n + 1:02d}T01:0{i}:00Z",
                **{**FOUR, "harness_stamp": "cli+litert-cap-engine", **extra}) for n, speed in enumerate(speeds) for i in range(2 if phone else 4)]


def of(rows, out=frozenset()):
    return count.table(count.pairs(count.numbers(rows, out)))


class Conditions(unittest.TestCase):
    def times(self, rows, task=LONG, metric="decode_tps", place="GPU", device="FIXTURE-MAC", **more):
        line = of(rows, **more).get((device, place, task, metric))
        return line and (float(line["times"]), line["pairs"], line["rows"])

    def test_the_largest_change_of_one_row(self):
        self.assertEqual(self.times(sets(20, 21, 22, 30)), (1.5, 6, 1))
        self.assertIsNone(self.times(sets(20, 21, 30)), "three pairs are too few")
        self.assertEqual(self.times(sets(20, 21, 30) + sets(40, 42, 44, arm="mlx-swift")), (1.5, 6, 2))
        self.assertIsNone(self.times(sets(20, 21) + sets(30, 31, engine_version="v2") + sets(40, 41, arm="mlx-swift")), "another release is another row")

    def test_a_task_with_few_pairs_has_the_line_of_its_kind(self):
        rows = sets(20, 21, 22, 30) + sets(50, 100, task="long-context-2048-gen256") + sets(10, 40, task=SHORT)
        self.assertEqual((self.times(rows), self.times(rows, TEXT), self.times(rows, "long-context-2048-gen256"), self.times(rows, CHAT)), ((1.5, 6, 1), (2.0, 7, 2), None, None))

    def test_no_pair(self):
        for one, other in (({"context_tokens": "2048"}, {"context_tokens": "4096"}), ({"model_sha256": "a" * 64}, {"model_sha256": "b" * 64})):
            self.assertIsNone(self.times(sets(20, 21, **one) + sets(40, 41, first=2, **other)))
        self.assertEqual(self.times(sets(20, 21, context_tokens="") + sets(40, 41, first=2))[:2], (2.05, 6), "a length that is not on record may be the same")

    def test_only_our_own_phone_is_counted(self):
        """A lab's phone replied half as fast as our own of the same name. That is no change of a row on one phone."""
        phone, on = {"plat": "android", "arm": "litert-lm-cpu"}, {"place": "CPU", "device": "FIXTURE-ANDROID"}
        ours, lab = sets(20, 21, 22, 23, **phone), {**phone, "device": "FIXTURE-ANDROID (DDP a-1)"}
        self.assertEqual(self.times(ours + sets(10, 11, first=4, **lab), **on), (1.15, 6, 1), "the six pairs of our own phone")
        self.assertEqual(self.times(sets(20, 21, 22, 23, 10, 11, **phone), **on), (2.3, 15, 1), "the same six sets, all on our own phone")
        self.assertEqual(of(sets(20, 21, 22, 23, 40, **lab)), {}, "ten pairs of a lab's phone alone")
        self.assertEqual(self.times(ours + sets(10, first=24, **lab), **on), (1.15, 6, 1), "a session that the lab adds later")

    def test_two_phones_of_one_name_are_no_pair(self):
        phone = {"plat": "android", "arm": "litert-lm-gpu"}
        both = sets(20, 21, 22, 23, **phone, device="TWIN-1") + sets(10, 11, first=4, **phone, device="TWIN-2")
        with mock.patch.object(board, "shown_device", lambda device: "TWIN"):
            self.assertEqual(self.times(both, device="TWIN"), (1.15, 7, 1), "six pairs of the one and one of the other")

    def test_a_session_in_the_lab_is_known_by_where_it_ran(self):
        """The device column of the lab's first runs does not name the unit. Anybody's own phone of that model is counted."""
        phone, on = {"plat": "android", "arm": "litert-lm-gpu", "device": "SM-S942U1"}, {"place": "GPU", "device": "Galaxy S26"}
        lab = [dict(r, campaign="results/raw/2026-09-10-ddp-m1q-36") for r in sets(10, first=4, **phone)]
        self.assertEqual([(board.from_a_lab(r), board.on_lab_phone(r)) for r in lab], [(True, False)] * len(lab))
        self.assertEqual(self.times(sets(20, 21, 22, 23, **phone) + lab, **on), (1.15, 6, 1), "six pairs of the phone of somebody's own")
        self.assertEqual(self.times(sets(20, 21, 22, 23, 10, **phone), **on), (2.3, 10, 1), "the same five sets without the lab")
        there = lambda speeds, folder, **kw: [dict(r, campaign=folder) for r in sets(*speeds, plat="android", arm="llama.cpp", device="SM-S942U1", **kw)]
        ours, first = sets(20, 21, 22, 23, plat="android", arm="llama.cpp", device="SM-S942U1"), "results/raw/2026-09-10-ddp-m1q-36"
        self.assertEqual(count.collapsed(ours + there([200], first, first=4)), {}, "a fast reply in the lab makes none of ours a collapsed one")
        self.assertEqual([k[0] for k in count.collapsed(ours + there([200, 20], first, first=4))], ["2026-09-10-ddp-m1q-36"], "the lab's own collapsed reply is still told")

    def test_fixed_prompts_are_named_and_never_paired_across_kinds(self):
        task = "native-benchmark-1024x256"
        fill = sets(20, 21, 22, 23, task=task)
        text = sets(200, 201, 202, 203, task=task, harness_stamp="cli+litert-cap-engine+text-prompt")
        for rows, label in ((fill, "one token, repeated"), (text, "a text"), (sets(20, 21, 22, 23, task=task, arm="mlx-swift"), "random tokens")):
            self.assertEqual(of(rows)["FIXTURE-MAC", "GPU", task, "decode_tps"]["prompt"], label)
        self.assertEqual(self.times(fill + text, task=task), (1.15, 12, 2))

    def test_two_known_states_of_the_engine_are_no_pair(self):
        """What a state is worth has a line of its own (render_leaderboard.state_line). With a phone's second passes beside its older first ones here too, this line would grow every week."""
        phone, on = {"plat": "android", "arm": "litert-lm-gpu", "task": SHORT}, {"place": "GPU", "device": "FIXTURE-ANDROID", "task": SHORT}
        first, later = ({"pass_state": state} for state in ("first pass", "after a full pass"))
        self.assertEqual(self.times(sets(20, 21, 22, 23, **phone, **first) + sets(60, first=4, **phone, **later), **on), (1.15, 6, 1))
        self.assertEqual(self.times(sets(20, 21, 22, 23, **phone, **first) + sets(60, first=4, **phone, **first), **on), (3.0, 10, 1))
        self.assertEqual(self.times(sets(20, 21, 22, 23, **phone, **first) + sets(60, first=4, **phone, pass_state=""), **on), (3.0, 10, 1), "a state that is not on record may be the same")

    def test_the_makers_package_and_our_build_are_no_pair(self):
        """2026-12-24: one release on the laptop can be two programs. What one is ahead of the other is no change of a row."""
        laptop = {"plat": "windows", "arm": "litert-lm-cpu"}
        ours, package = sets(20, 21, 22, 23, **laptop), sets(40, first=4, **laptop, harness_stamp="cli+package")
        self.assertEqual(self.times(ours + package, place="CPU", device="FIXTURE-WINDOWS"), (1.15, 6, 1))
        beside = [dict(r, campaign=ours[-1]["campaign"]) for r in package]      # in one folder with our build they are no set of both
        self.assertEqual(self.times(ours + beside, place="CPU", device="FIXTURE-WINDOWS"), (1.15, 6, 1))

    def test_windows_package_cache_modes_are_no_pair(self):
        laptop = {"plat": "windows", "arm": "litert-lm-cpu"}
        off = sets(20, 21, 22, 23, **laptop, harness_stamp="cli+package")
        kept = sets(60, first=4, **laptop, harness_stamp="cli+package+weight-cache-kept")
        self.assertEqual(self.times(off + kept, place="CPU", device="FIXTURE-WINDOWS"), (1.15, 6, 1))

    def test_llama_cpp_with_attention_on_the_chip_is_another_program(self):
        phone = {"plat": "android", "arm": "llama.cpp-gpu", "device": "SM-S942Q"}
        plain, chip = sets(20, 21, 22, 23, **phone), dict(phone, first=4, harness_stamp="cli+onchip-attention")
        on = {"device": "Galaxy S26"}
        self.assertEqual(self.times(plain + sets(23, first=4, **phone), **on), (1.15, 10, 1))
        self.assertEqual(self.times(plain + sets(40, **chip), **on), (1.15, 6, 1), "what the setting gives is no change of a row")
        self.assertEqual(self.times(plain + sets(40, 50, **chip), **on), (1.25, 7, 1), "its own sets count among themselves")

    def test_sets_that_take_no_part(self):
        rows = sets(20, 21, 22, 23, 80)
        self.assertEqual(self.times(rows)[0], 4.0)
        for out in ({("2026-12-05-fixture-mac", "litert-lm", "all")}, {("2026-12-05-fixture-mac", "*", "all")}):
            self.assertEqual(self.times(rows, out=out), (1.15, 6, 1))
        self.assertEqual(self.times(rows, out={("2026-12-05-fixture-mac", "mlx-swift", "all")})[0], 4.0)
        with mock.patch.object(board, "_disturbed_runs", lambda path: {("2026-12-05-fixture-mac", "GPU"): "why"}):
            self.assertEqual(self.times(rows)[0], 1.15)
        for moved, want in (("yes", 1.15), ("", 4.0)):      # from before a repair, which moved the number or not
            with mock.patch.object(board, "_repairs", lambda path: [{"name": "cap", "moved": moved}]), mock.patch.object(board, "before_repair", lambda r: "cap" if "12-05" in r["campaign"] else ""):
                self.assertEqual(self.times(rows)[0], want)
        self.assertEqual(self.times(sets(20, 21, 22, 23) + sets(80, first=4, text_check="FAIL:loop"))[0], 1.15)

    def test_a_collapsed_reply_on_an_android_cpu(self):
        on_phone = {"place": "CPU", "device": "FIXTURE-ANDROID", "task": SHORT}
        self.assertEqual(self.times(sets(20, 21, 22, 23, 3, arm="llama.cpp", plat="android", task=SHORT), **on_phone)[:2], (1.15, 6))
        self.assertEqual(self.times(sets(20, 21, 22, 23, 9, arm="llama.cpp", plat="android", task=SHORT), **on_phone)[:2], (2.5556, 10), "slower by half is a change of the phone")
        self.assertEqual(self.times(sets(20, 21, 22, 23, 3, arm="litert-lm-cpu", plat="android", task=SHORT), **on_phone)[:2], (7.6667, 10), "only llama.cpp's collapse is known")

    def test_what_was_not_alike_stands_with_its_rows(self):
        rows = [r for arm in ("litert-lm", "mlx-swift") for r in sets(20, 21, 22, arm=arm) + sets(24, first=3, arm=arm, prompt_version="2")] + sets(20, 21, arm="core-ai", gen_tokens="256")
        line = of(rows)["FIXTURE-MAC", "GPU", LONG, "decode_tps"]
        self.assertIn("not the same wording of the text (6 pairs, 2 rows)", line["conditions"])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.tsv")
            with open(path, "w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, count.FIELDS, delimiter="\t", lineterminator="\n")
                writer.writeheader()
                writer.writerow(dict(line, conditions=line["conditions"] + " | seen in one row (9 pairs, 1 rows)"))
            self.assertEqual(board._conditions(path)["FIXTURE-MAC", "GPU", LONG, "decode_tps"], (1.2, frozenset({"not the same wording of the text"})))

    def test_mac_executorch_thread_counts_are_a_condition_of_one_row(self):
        opts = {"arm": "executorch-xnnpack", "task": SHORT}
        stamp = "executorch-mac-v1-2026-10-08+passes"
        rows = sets(20, 21, harness_stamp=stamp, **opts) + sets(23, 24, first=2, harness_stamp=stamp + "+threads-8", **opts)
        line = of(rows)["FIXTURE-MAC", "CPU", SHORT, "decode_tps"]
        self.assertEqual((line["pairs"], line["rows"]), (6, 1))
        self.assertIn("the number of threads is another one (4 pairs, 1 rows)", line["conditions"])

    def test_a_collapsed_reply_is_written_for_the_order_function(self):
        rows = sets(20, 2, arm="llama.cpp", plat="android", task=SHORT) + sets(1, arm="llama.cpp", plat="android", first=4) + sets(20, 3, arm="litert-lm-cpu", plat="android", task=SHORT) + sets(20, 3)
        with tempfile.TemporaryDirectory() as tmp:
            summary, table = (os.path.join(tmp, name) for name in ("device-runs.csv", "t.tsv"))
            with open(summary, "w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, build_summary.DEVICE_FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual([count.main(["--summary", summary, "--table", table, *how]) for how in (["--check"], ["--write"], ["--check"])], [1, 3, 0])
            fell = board._lines_of(os.path.join(tmp, "collapsed-replies.tsv"), "campaign", "runtime", "task", "lowest", "best")
            self.assertEqual(fell, {("2026-12-02-fixture-android", "llama.cpp", SHORT, "2", "20"), ("2026-12-05-fixture-android", "llama.cpp", LONG, "1", "20")})     # beside the best of any task

    def test_an_estimated_first_token_counts_as_the_engine_reports_it(self):
        """The estimate holds one usual first step for every run: with it, sets would look closer together than they were."""
        rows = [r for n, engine in enumerate((70, 80, 90, 110)) for r in sets(20, first=n, task=SHORT, ttft_ms=str(engine + 239), ttft_engine_ms=str(engine), ttft_how="estimate",
                                                                             ttft_least_ms=str(engine), ttft_most_ms=str(engine + 250))]
        with tempfile.TemporaryDirectory() as tmp:
            summary, table = (os.path.join(tmp, name) for name in ("device-runs.csv", "t.tsv"))
            with open(summary, "w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, build_summary.DEVICE_FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            with contextlib.redirect_stdout(io.StringIO()):
                count.main(["--summary", summary, "--table", table, "--write"])
            line = count.stored(table)["FIXTURE-MAC", "GPU", SHORT, "ttft_ms"]
        self.assertEqual((line["times"], line["pairs"]), ("1.5714", "6"))

    def test_the_gate(self):
        """A new record that widens a line by more than a tenth: --check fails and names it, --write writes it and says to look."""
        with tempfile.TemporaryDirectory() as tmp:
            summary, table = (os.path.join(tmp, name) for name in ("device-runs.csv", "t.tsv"))

            def run(*how, last):
                with open(summary, "w", encoding="utf-8", newline="") as file:
                    writer = csv.DictWriter(file, build_summary.DEVICE_FIELDS)
                    writer.writeheader()
                    writer.writerows(sets(20, 21, 22, last))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = count.main(["--summary", summary, "--table", table, *how])
                return code, "LOOK" in out.getvalue(), float(count.stored(table).get(("FIXTURE-MAC", "GPU", LONG, "decode_tps"), {"times": 0})["times"])
            self.assertEqual(run("--check", last=24), (1, True, 0))         # no line yet
            self.assertEqual(run("--write", last=24), (3, True, 1.2))
            self.assertEqual(run("--check", last=26), (0, False, 1.2))      # by less than a tenth
            self.assertEqual(run("--check", last=27), (1, True, 1.2))
            self.assertEqual(run(last=27), (0, True, 1.2))                  # shown only
            self.assertEqual(run("--write", last=26), (0, False, 1.3))
            self.assertEqual(run("--write", last=40), (3, True, 2.0))
            self.assertEqual(run("--write", last=23), (0, False, 1.15))     # narrower again


if __name__ == "__main__":
    unittest.main()
