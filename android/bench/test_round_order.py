#!/usr/bin/env python3
"""The order of a phone campaign's launches (run_campaign.round_order: every second round runs backwards) and the rest before
each (run_campaign.rest_before). No device, no adb."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import run_campaign as campaign  # noqa: E402
import hold_eta  # noqa: E402
import run_cell as cell  # noqa: E402
import validate_cells  # noqa: E402

TASK = "native-benchmark-1024x256"
ANCHOR = "android llama.cpp o/anchor short-chat anchor=1 runs=2 file=z.gguf"


def row(name, more=""):
    return f"android llama.cpp o/{name} {TASK} file={name}.gguf {more}".strip()


class OrderTests(unittest.TestCase):
    def campaign(self, *rows, dry=False, fails=()):
        """run_campaign.main on a list of these rows -> ([(model or release, place in the round)] as launched, what it printed).
        self.rests = [(name, seconds slept before the launch, whose cooldown= that was)]; `fails`: rows whose launches fail."""
        launched, printed, slept = [], io.StringIO(), []
        self.rests = []

        def launch(c, _out, _runs, *_a, **_k):
            launched.append((c["opts"].get("beside") or c["model_id"][2:], json.loads(os.environ.get("BENCH_ROUND_PLACE", "null"))))
            if launched[-1][1]:
                self.rests.append((launched[-1][0], sum(slept), json.loads(os.environ.get("BENCH_REST_BEFORE", "{}"))))
            slept.clear()
            return int(c["model_id"][2:] in fails)

        with tempfile.TemporaryDirectory(prefix="round-order-") as tmp:
            cells = Path(tmp, "list.cells")
            cells.write_text("\n".join(rows) + "\n")
            env = {"BENCH_RAW_ROOT": tmp, "BENCH_LOCK_DIR": tmp, "CAMPAIGN": "order"}
            with patch.dict(os.environ, env), patch.object(sys, "argv", ["run_campaign.py", str(cells)] + ["--dry-run"] * dry), \
                 patch.object(campaign, "SERIAL", "NEVER-CONNECT"), patch.object(campaign.time, "sleep", slept.append), \
                 patch.object(campaign, "COOLDOWN", 120), \
                 patch.object(campaign, "wait_nominal", return_value="nominal"), patch.object(campaign, "GATE_RETRY", False), \
                 patch.object(campaign, "run_cell_once", side_effect=launch), \
                 patch.object(campaign, "apply_gate", side_effect=lambda c, *_a, **_k: launch(c, None, None)), \
                 contextlib.redirect_stdout(printed):
                os.environ.pop("ROUNDS", None)
                self.assertEqual(campaign.main(), 0)
        return launched, printed.getvalue()

    def rounds(self, *rows):
        """The names of each round's launches; the anchor and the gate's own launches stand in no round."""
        out = {}
        launched = [(name, where) for name, where in self.campaign(*rows)[0] if where]
        self.assertTrue(launched, "no launch says its round")
        for name, where in launched:
            out.setdefault(where["round"], []).append(name)
            self.assertEqual(where["place"], len(out[where["round"]]))
        self.assertEqual({where["round"]: where["of"] for _, where in launched}, {rnd: len(names) for rnd, names in out.items()})
        return ["".join(names) for _, names in sorted(out.items())]

    def test_launch_labels_in_the_plan_and_gate(self):
        for file in ("a.gguf", "one/a.gguf"):
            opts = {"file": file, "beside": "b9", "engine-build": "b9"}
            c = dict(runtime="llama.cpp", model_id="o/A", task=TASK, opts=opts)
            label = f"llama.cpp o/A {TASK}" + (" file=one/a.gguf" if "/" in file else "")
            name = label + " beside=b9"
            self.assertEqual(campaign.launch_label(c), name)
            planned = hold_eta.launch_row("android", **c)
            self.assertEqual(planned.label, name)
            guard = campaign.beside_guard.Guard([c], print, campaign.arm_of, campaign.launch_label)
            guard.plan(json.dumps([900, {planned.label: 320}]), [c], campaign.launch_label, lambda _: 120)
            self.assertEqual(guard.expected[id(c)], 200)
            sitting = hold_eta.Sitting()
            sitting.feed("[2099-01-01 01:00:00] $ gtimeout --kill-after=60 900 bench matrix a.cells --platform android")
            sitting.feed(f"=== {name} (01:00:01)")
            sitting.feed(f"gate ahead: {label} (LEVEL)")
            sitting.feed(f"gate plan: re-run 1 of 1 payload cells: {label}")
            self.assertEqual(sitting.current.launches[0].label, name)
            self.assertEqual(sitting.current.ahead, [label])
            self.assertEqual(sitting.current.gate, [label])

    def test_old_launches_need_one_matching_row_in_the_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            cells = Path(tmp, "run.cells")
            label = f"llama.cpp o/A {TASK}"
            small, large = (label + f" file={n}/a.gguf" for n in ("one", "two"))
            for files, first, want in ((["one"], label, {small: 320}), (["one", "two"], label, {}),
                                       (["one", "two"], small, {small: 320})):
                cells.write_text("".join(f"android {label} file={n}/a.gguf\n" for n in files))
                Path(tmp, "2099-01-01-phone.log").write_text(
                    f"[2099-01-01 01:00:00] $ gtimeout --kill-after=60 1800 bench matrix {cells} --platform android\n"
                    f"=== {first} (01:00:00)\n=== {large} (01:05:20)\n[2099-01-01 01:20:40] bench matrix exit 0\n")
                h = hold_eta.history(tmp, "phone")
                expected = {k + "|1": [v] for k, v in {**want, large: 920}.items()}
                self.assertEqual(h["launches"], expected)
                self.assertEqual(h["made"][f"matrix|{cells}"], [dict.fromkeys(expected, 1)])
                self.assertEqual(set(h["replies"]), set(expected))
                self.assertEqual(set(h["rests"]), set(expected))

    def test_another_file_does_not_lengthen_the_list(self):
        small, large = (hold_eta.launch_row("android", "llama.cpp", "o/A", TASK, {"file": f"{n}/a.gguf"})
                        for n in ("one", "two"))
        other = hold_eta.Row("llama.cpp o/B short-chat", 3, False)
        stage = hold_eta.Stage("matrix", "one.cells", "one", rows=[small, other])
        history = {"leads": {}, "stages": {}, "launches": {small.label + "|1": [320] * 3, other.label + "|1": [840] * 3}}
        self.assertEqual(hold_eta.Sitting([stage], history).start_length(stage), 3510)
        history["launches"].setdefault(large.label + "|1", [])[:0] = [920] * 3
        self.assertEqual(hold_eta.Sitting([stage], history).start_length(stage), 3510)

    def test_saved_lengths_from_before_the_log_named_each_file(self):
        rows = [hold_eta.launch_row("android", "llama.cpp", "o/A", TASK, {"file": f"{n}/a.gguf"}) for n in ("one", "two")]
        history = {"launches": {f"llama.cpp o/A {TASK}|1": [320]}, "stages": {}, "leads": {}}
        for plan, expected in ((rows[:1], 320), (rows, None)):
            stage = hold_eta.Stage("matrix", "one.cells", "one", rows=plan)
            sitting = hold_eta.Sitting([stage], history)
            self.assertEqual(sitting._known((rows[0].label, 1), {}), expected)

    def test_rounds_of_the_2k_text_ask_for_the_rest_by_name(self):
        """With ROUNDS the runner reads no rest from the rows, so a list of large models must not start with the default one."""
        with tempfile.TemporaryDirectory(prefix="round-order-") as tmp:
            for rest, named, starts in ((300, {}, False), (300, {"COOLDOWN": "300"}, True), (300, {"COOLDOWN": "60"}, True), (120, {}, True)):
                cells = Path(tmp, "list.cells")
                cells.write_text(f"android llama.cpp o/A long-context-2048-gen256 file=a.gguf context-tokens=2304 cooldown={rest}\n")
                printed = io.StringIO()
                with self.subTest(rest=rest, named=named), patch.dict(os.environ, {"ROUNDS": "1", **named}), \
                     patch.object(sys, "argv", ["run_campaign.py", str(cells), "--dry-run"]), patch.object(campaign, "SERIAL", "NEVER-CONNECT"), \
                     patch.object(campaign, "COOLDOWN", int(named.get("COOLDOWN", 120))), contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
                    if not named:
                        os.environ.pop("COOLDOWN", None)
                    if starts:
                        self.assertEqual(campaign.main(), 0, printed.getvalue())
                    else:
                        self.assertRaises(SystemExit, campaign.main)
                        self.assertIn("name COOLDOWN=", printed.getvalue())

    def test_the_caches_of_a_list_are_filled_once_before_round_one(self):
        """CACHES_FIRST: LiteRT-LM's caches are known by file, build and context, llama.cpp's on a GPU by file and build. In no number."""
        lite = "android litert-lm o/L long-context-2048-gen256 backend=gpu engine-build=v0.21.0-pregpu cooldown=300 file=l.litertlm context-tokens={}\n"
        llama = "android llama.cpp o/G long-context-2048-gen256 backend=gpu engine-build=b13642-snapdragon cooldown=300 file=g.gguf context-tokens={}\n"
        cpu = "android llama.cpp o/G long-context-2048-gen256 cooldown=300 file=g.gguf context-tokens=2304\n"
        anchor = "android llama.cpp o/Q short-chat anchor=1 runs=3 file=q.gguf\n"
        launched, slept = [], []
        with tempfile.TemporaryDirectory(prefix="round-order-") as tmp:
            cells = Path(tmp, "list.cells")
            cells.write_text(anchor + lite.format(2304) + llama.format(2304) + lite.format(4096) + llama.format(4096) + cpu)
            env = {"BENCH_RAW_ROOT": tmp, "BENCH_LOCK_DIR": tmp, "CAMPAIGN": "caches", "ROUNDS": "2", "COOLDOWN": "300"}
            with patch.dict(os.environ, env), patch.object(sys, "argv", ["run_campaign.py", str(cells)]), \
                 patch.object(campaign, "SERIAL", "NEVER-CONNECT"), patch.object(campaign.time, "sleep", slept.append), \
                 patch.object(campaign, "COOLDOWN", 300), patch.object(campaign, "CACHES_FIRST", 60), \
                 patch.object(campaign, "wait_nominal", return_value="nominal"), \
                 patch.object(campaign.subprocess, "call", side_effect=lambda cmd, **_: launched.append(cmd) or 0), \
                 contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(campaign.main(), 0)
            lines = [line for line in said.getvalue().splitlines() if line.startswith("=== ")]
            self.assertEqual([bool(hold_eta.LAUNCH.match(line)) for line in lines], [False] * 3 + [True] * 12)  # the job's estimate of the end
            with patch.dict(os.environ, {"CAMPAIGN": "caches"}), patch.object(sys, "argv", ["run_campaign.py", str(cells), "--dry-run"]), \
                 patch.object(campaign, "CACHES_FIRST", 60), contextlib.redirect_stderr(io.StringIO()) as said:
                os.environ.pop("ROUNDS", None)
                self.assertRaises(SystemExit, campaign.main)
        self.assertIn("ROUNDS=N", said.getvalue())

        def word(cmd, name):
            return cmd[cmd.index(name) + 1] if name in cmd else None
        what = [(word(c, "--round-index"), word(c, "--runtime"), word(c, "--context-tokens"), "--first-ever" in c) for c in launched]
        self.assertEqual(what[:3], [("0", "litert-lm", "2304", True), ("0", "llama.cpp", "2304", True), ("0", "litert-lm", "4096", True)])
        self.assertEqual(slept, [60, 60] + [300] * 12)
        self.assertEqual([r for r, *_ in what[3:]], ["1"] * 6 + ["2"] * 6)
        self.assertFalse([w for w in what[3:] if w[3]])
        self.assertEqual([word(c, "--launch-index") for c in launched], [str(n) for n in range(1, 16)])

    def test_every_second_round_runs_backwards(self):
        self.assertEqual(self.rounds(row("A"), row("B"), row("C")), ["ABC", "CBA", "ABC"])
        self.assertEqual(self.rounds(row("A"), row("B")), ["AB", "BA", "AB"])

    def test_no_arm_always_follows_the_same_other_arm(self):
        for arms in ("AB", "ABC", "ABCD", "ABCDE"):
            for runs in (2, 3, 4):
                before = {}
                for names in self.rounds(*(row(a, f"runs={runs}") for a in arms)):
                    for left, right in zip(" " + names, names):
                        before.setdefault(right, set()).add(left)
                self.assertTrue(all(len(seen) > 1 for seen in before.values()), f"{arms} in {runs} rounds: {before}")

    def test_the_anchor_stays_ahead_and_a_row_with_fewer_runs_leaves_the_later_rounds(self):
        launched, _ = self.campaign(row("A"), ANCHOR, row("B", "runs=1"), row("C"))
        self.assertEqual(launched[:2], [("anchor", None)] * 2)  # its block, then its gate
        self.assertEqual([name for name, where in launched if where], list("ABC" + "CA" + "AC"))
        self.assertEqual(launched[-3:], [(name, None) for name in "ABC"])  # the gate after the last round, in the list's order

    def test_a_newer_release_stays_beside_the_row_it_copies(self):
        rows = [row("A"), row("B"), row("B", "engine-build=b2 beside=b2"), row("C"), row("D")]
        launched = [(name, where["round"]) for name, where in self.campaign(*rows)[0] if where]
        pairs = [[name for name, rnd in launched if rnd == r and name in ("B", "b2")] for r in (1, 2, 3)]
        self.assertEqual(pairs, [["B", "b2"], ["b2", "B"], ["B", "b2"]])
        for r in (1, 2, 3):
            names = [name for name, rnd in launched if rnd == r]
            self.assertEqual(abs(names.index("B") - names.index("b2")), 1, names)

    def test_a_row_can_stay_at_the_head_of_every_round(self):
        self.assertEqual(self.rounds(row("A"), row("B", "first=1"), row("C")), ["BAC", "BCA", "BAC"])
        with tempfile.TemporaryDirectory() as tmp:
            for line, wrong in ((row("A", "first=1"), False), (ANCHOR + " first=1", True), (f"mac mlx-lm o/m {TASK} first=1", True)):
                path = Path(tmp, "x.cells")
                path.write_text(line + "\n")
                out = io.StringIO()
                with patch.object(sys, "argv", ["validate_cells.py", str(path)]), contextlib.redirect_stdout(out), \
                     contextlib.redirect_stderr(out), contextlib.suppress(SystemExit):
                    validate_cells.main()
                self.assertEqual("first=1 is an option of android payload rows" in out.getvalue(), wrong, line + out.getvalue())

    def rested(self, *rows, **kw):
        """The rest before each payload launch, "A120" its own and "A300<" that of the row before it."""
        self.campaign(*rows, **kw)
        for name, slept, said in self.rests:
            self.assertEqual(said.get("seconds"), slept, f"{name} slept {slept} s, its record says {said}")
        return " ".join(f"{name}{slept}{'<' if said['from'] == 'neighbour' else ''}" for name, slept, said in self.rests)

    def test_a_small_model_after_a_large_one_rests_as_long(self):
        small, large = row("a"), row("B", "cooldown=300")
        self.assertEqual(self.rested(ANCHOR, small, large), "a120 B300 B300 a300< a120 B300")
        self.assertEqual(self.rested(ANCHOR, large, small), "B300 a300< a120 B300 B300 a300<")
        self.assertEqual(self.rested(row("c", "cooldown=60"), small), "c60 a120 a120 c120< c60 a120")  # no anchor before the first

    def test_a_row_left_out_or_failed_does_not_hide_the_large_one_before_it(self):
        large, last = row("B", "cooldown=300 runs=1"), row("c", "runs=1")
        self.assertEqual(self.rested(large, row("x", "runs=1 exclude=no-time"), last), "B300 c300<")
        self.assertEqual(self.rested(large, row("x", "runs=1"), last, fails=("x",)), "B300 x300< c300<")
        self.assertEqual(self.rested(row("a", "runs=1"), large, last, fails=("B",)), "a120 B300 c300<")  # it may have run and failed

    def test_the_file_of_a_round_keeps_the_screen_line_alone(self):
        power = "POWER MANAGER (dumpsys power)\n\n  mWakefulness=Dozing\n  mWakefulnessChanging=false\n  Wake Locks: size=1\n"
        self.assertEqual(campaign.wakefulness_lines(power), "  mWakefulness=Dozing\n")
        self.assertEqual(campaign.wakefulness_lines("no such line\n"), "")

    def test_a_launch_the_battery_stop_held_back_does_not_hide_the_large_one_before_it(self):
        large, last = row("B", "cooldown=300 runs=1"), row("c", "runs=1")
        with patch.object(campaign, "battery_room", side_effect=lambda c, _out: c["model_id"] != "o/x"), \
             patch.object(campaign, "battery_rise") as rise:
            self.campaign(large, row("x", "runs=1"), last)
        self.assertEqual([(name, said) for name, _, said in self.rests],
                         [("B", {"seconds": 300, "from": "own"}), ("c", {"seconds": 300, "from": "neighbour"})])
        self.assertEqual(rise.call_count, 2)    # after the launches that were made

    def test_the_dry_run_prints_the_rests(self):
        rows = [ANCHOR, row("a"), row("B", "cooldown=300")]
        plan = [json.loads(line) for line in self.campaign(*rows, dry=True)[1].splitlines()]
        self.campaign(*rows)
        self.assertEqual([(p["cooldownSeconds"], p.get("cooldownFrom")) for p in plan],
                         [(0, None)] + [(slept, said["from"]) for _, slept, said in self.rests])

    def test_the_dry_run_prints_the_order(self):
        launched, printed = self.campaign(ANCHOR, row("A"), row("B"), dry=True)
        self.assertEqual(launched, [])
        plan = [json.loads(line) for line in printed.splitlines()]
        self.assertEqual([(p["round"], p["launch"], p["cell"].split()[1][2:]) for p in plan],
                         [(0, 1, "anchor"), (1, 2, "A"), (1, 3, "B"), (2, 4, "B"), (2, 5, "A"), (3, 6, "A"), (3, 7, "B")])

    def test_the_record_says_which_launch_of_which_round_it_was(self):
        said = {"BENCH_ROUND_PLACE": {"round": 2, "place": 1, "of": 3}, "BENCH_REST_BEFORE": {"seconds": 300, "from": "neighbour"}}
        for given in (said, {}):
            with tempfile.TemporaryDirectory(prefix="round-order-") as tmp:
                model = Path(tmp, "m.gguf")
                model.write_bytes(b"offline fixture")
                argv = ["run_cell.py", "--runtime", "llama.cpp", "--task", "short-chat", "--model-id", "o/m", "--runs", "1",
                        "--file", str(model), "--out", tmp, "--serial", "NEVER-CONNECT"]
                console = "===ENGINE_OUTPUT===\n[ Prompt: 77.9 t/s | Generation: 34.0 t/s ]\nEXIT_CODE=0\n"
                with patch.object(sys, "argv", argv), patch.dict(os.environ, {"BENCH_TWO_PASS": "0"}), \
                     patch.object(cell, "TWO_PASS", False, create=True), \
                     patch.object(cell, "ensure_model", return_value=("/m.gguf", str(model))), \
                     patch.object(cell, "push_prompt", return_value=("/p.txt", 128)), \
                     patch.object(cell, "observed_engine", return_value=("b1", "sha")), \
                     patch.object(cell, "load_pins", return_value={}), patch.object(cell, "adb", return_value="present"), \
                     patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": "none"}), \
                     patch.object(cell, "thermal_status", return_value=(0, "nominal")), \
                     patch.object(cell, "screen_conditions", return_value={}), patch.object(cell, "cpu_policies", return_value={}), \
                     patch.object(cell, "battery", return_value={"batteryLevel": 0.9, "batteryState": "charging"}), \
                     patch.object(cell, "run_once", return_value=(console, 0, 371.0)), contextlib.redirect_stdout(io.StringIO()):
                    for name in said:
                        os.environ.pop(name, None)
                    os.environ.update({name: json.dumps(value) for name, value in given.items()})
                    cell.main()
                (record,) = [json.loads(p.read_text()) for p in Path(tmp).glob("*.json")]
                self.assertEqual([record["conditions"].get(key) for key in ("roundPlace", "restBeforeLaunch")],
                                 [given.get(name) for name in said])


if __name__ == "__main__":
    unittest.main()
