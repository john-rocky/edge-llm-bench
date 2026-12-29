#!/usr/bin/env python3
"""Launches of the Mac runner with made-up loads, including a stop and a local dashboard post."""
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import build_summary
import held_rows_selftest as post
import mac_host_busy as busy
import session_check_selftest as check
import test_executorch_mac as et
import test_mac_beside as pair

REV = "a" * 40
ROW = f"mac mlx-lm mlx-community/test-model-4bit short-chat runs=3 revision={REV}"
FILE = "mlx-lm_mlx-community_test-model-4bit_short-chat_" + hashlib.sha256(("|" + REV).encode()).hexdigest()[:12] + ".jsonl"
FULL = [7] * 4
IDLE = [1] * 4
DRIVER = r'''
import json, os, sys
from pathlib import Path
if "--print-python" in sys.argv:
    print(sys.executable)
    sys.exit()
if "--dry-run" in sys.argv:
    sys.exit()
log = Path(os.environ["STANDIN_LOG"])
n = len(log.read_text().splitlines()) + 1 if log.exists() else 1
output = Path(sys.argv[sys.argv.index("--output") + 1])
with log.open("a") as stream:
    print(json.dumps("release" if "--beside" in sys.argv else "pin"), file=stream)
data = json.loads(os.environ["STANDIN"])[str(n)].encode()
log.with_name(str(n)).write_bytes(data)
with output.open("ab") as stream:
    stream.write(data)
print("start", n)
'''


def records(n, values, hot=False, gpu=None):
    data = b""
    for i, value in enumerate(values):
        window = {"busyCores": value + 1, "engineCores": 1, "othersCores": value} if isinstance(value, int) else value
        r = {"id": f"{n}-{i}", "task": "short-chat", "runtime": "mlx-lm", "model": {"id": "mlx-community/test-model-4bit"},
             "device": {"modelIdentifier": "Mac16,9"}, "timestamp": f"2026-01-01T01:{n:02}:{i:02}Z",
             "metrics": {"decodeTokensPerSecond": 2 if n == 1 else 30, "coldRun": not i,
                         "initialThermalState": "serious" if hot else "nominal"},
             "conditions": {"hostLoad": {"pass" if len(values) > 1 else "launch": window}}, "outputSample": "a b c 日"}
        if gpu is not None:
            r["conditions"]["hostGpu"] = {"pass" if len(values) > 1 else "launch": {"othersGpuPercent": gpu}}
        data += (json.dumps(r, ensure_ascii=False) + "  \r\n").encode()
    return data


class Launch(pair.Checkout):
    def setUp(self):
        with patch.object(pair, "PROGRAM", pair.PROGRAM.replace('    if counts:', '''
    record["metrics"]["generatedTokenCount"] = 24
    x = do.get("cores", 1)
    record["conditions"]["hostLoad"] = {"pass": {"othersCores": x, "busyCores": x + 1, "engineCores": 1}}
    if counts:''')):
            super().setUp()
        (self.repo / "ops/beside-pins.json").write_text(json.dumps({"mlx-lm": {"0.33.0": {}}}))
        (self.repo / "scripts/mlxlm_mac.py").write_text(DRIVER)
        for command in ("sw_vers", "date"):
            path = self.work / "bin" / command
            path.write_text("#!/bin/sh\necho fixed\n")
            path.chmod(0o755)
        # a computer that tells no number of its own: nothing to add, so the records stay as the program wrote them, byte for byte
        unit = self.repo / "scripts/which_unit.py"
        unit.write_text(unit.read_text().replace('if __name__ == "__main__":', "if False:"))
        helper = self.repo / "scripts/mac_host_busy.py"
        helper.write_text(helper.read_text().replace('if __name__ == "__main__":', '''
if __name__ == "__main__":
    import signal
    fault = os.getenv("FAULT")
    original, cut = Path.open, os.truncate
    def opened(path, mode="r", *args, **kw):
        if mode.startswith("r") and fault == path.name and len(Path(os.environ["STANDIN_LOG"]).read_text().splitlines()) == 1:
            raise PermissionError("cannot read " + path.name)
        if mode.startswith(("a", "w")) and ((fault == "full" and path.name == "session_provenance.txt")
                                             or (fault == "aside" and path.suffix == ".busy")):
            raise OSError(28, "no space left")
        return original(path, mode, *args, **kw)
    Path.open = opened
    def truncate(path, size):
        if fault == "copy":
            os.kill(os.getppid(), signal.SIGTERM)
            sys.exit(1)
        cut(path, size)
        if fault == "cut":
            os.kill(os.getppid(), signal.SIGTERM)
    os.truncate = truncate
    real_wait = wait_quiet
    def wait_quiet(most):
        if fault == "gpu":
            clock = [0]
            time.monotonic = lambda: clock[0]
            time.sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
            globals()["host_ticks"] = lambda: (clock[0] * 100, 0, 0, 0)
            globals()["gpu_moment"] = lambda **kw: (clock[0], {"client": clock[0] / 5})
            waited = real_wait(most)
            print("GPU wait", clock[0])
            return waited
        needs = float(os.getenv("QUIET_IN", "0"))
        if fault == "exception":
            raise RuntimeError("clock failed")
        print("waited", needs, "of", most, flush=True)
        return needs if needs <= most else None
'''))

    def measure(self, *loads, rows=(ROW,), hot=(), **env):
        plan = {n: records(n, v, n in hot).decode() for n, v in enumerate(loads, 1)}
        return self.run_cells(*rows, launches=plan, **env)

    def test_quiet_and_threshold(self):
        self.assertEqual(self.measure(IDLE), ["pin"])
        self.assertEqual({p.name: p.read_bytes() for p in self.camp.iterdir()},
                         {FILE: records(1, IDLE), "SKIPPED.txt": b"", "list.cells": (ROW + "\n").encode(),
                          "session_provenance.txt": b"fixed\nfixed\ncells: results/raw/camp/list.cells\n"})
        self.assertEqual(self.measure([6] * 4, IDLE, FORCE="1"), ["pin"] * 2)

    def test_repeat_and_summary(self):
        self.assertEqual(self.measure(FULL, IDLE), ["pin"] * 2)
        self.assertFalse(self.told("FLAGGED.txt"))
        self.assertEqual((self.camp / FILE).read_bytes(), records(2, IDLE))
        aside = self.camp / (FILE + ".busy")
        self.assertEqual(aside.read_bytes(), records(1, FULL))
        self.assertEqual(self.output.count("BUSY_RETRY "), 1)
        self.assertEqual(sum(s.startswith("BUSY_RETRY ") for s in self.told("session_provenance.txt")), 1)

        def summary(name):
            out = self.work / name
            build_summary.main(["--raw-dir", str(self.camp), "--out-dir", str(out)])
            self.assertEqual(len((out / "device-runs.csv").read_text().splitlines()), 5)
            return {p.name: p.read_bytes() for p in out.iterdir()}

        before = summary("with")
        aside.unlink()
        self.assertEqual(summary("without"), before)

    def test_gpu_repeat(self):
        slow, clean = records(1, IDLE, gpu=10), records(2, IDLE)
        self.assertEqual(self.run_cells(ROW, launches={1: slow.decode(), 2: clean.decode()}), ["pin", "pin"])
        self.assertEqual((self.camp / (FILE + ".busy")).read_bytes(), slow)
        self.assertEqual((self.camp / FILE).read_bytes(), clean)
        self.assertFalse(self.marks())
        build_summary.build_device([str(self.camp)], str(self.work))
        with (self.work / "device-runs.csv").open() as stream:
            self.assertEqual([float(r["decode_tps"]) for r in csv.DictReader(stream)], [30] * 4)

    def test_gpu_stays_busy(self):
        data = records(1, [1], gpu=20)
        self.assertEqual(self.run_cells(ROW.replace("runs=3", "runs=1"), launches={1: data.decode()}, FAULT="gpu"), ["pin"])
        self.assertIn("GPU wait 180", self.output)
        self.assertEqual((self.camp / FILE).read_bytes(), data)
        self.assertFalse((self.camp / (FILE + ".busy")).exists())
        self.assertIn("10% of GPU time", self.told("FLAGGED.txt")[0])
        self.assertEqual(self.marks(), [f"{FILE}: other programs used at least six cores or 10% of GPU time during 1 launch"])

    def test_gpu_below(self):
        self.assertEqual(self.run_cells(ROW, launches={1: records(1, IDLE, gpu=9.99).decode()}), ["pin"])
        self.assertFalse(self.told("FLAGGED.txt"))
        self.assertFalse(self.marks())
        self.assertTrue(busy.disturbed([{"conditions": {"hostGpu": {"launch": {"othersGpuPercent": 10}}}}]))

    def test_gpu_missing(self):
        self.assertEqual(self.measure(IDLE, FULL, IDLE, ROUNDS="2"), ["pin"] * 3)
        self.assertEqual((self.camp / FILE).read_bytes(), records(1, IDLE) + records(3, IDLE))
        self.assertEqual((self.camp / (FILE + ".busy")).read_bytes(), records(2, FULL))
        mixed = [json.loads(line) for line in records(1, IDLE).splitlines()]
        mixed[0]["conditions"]["hostGpu"] = {"pass": {"othersGpuPercent": 12}}
        self.assertTrue(busy.disturbed(mixed))

    def test_both(self):
        self.assertEqual(self.measure(FULL, FULL), ["pin"] * 2)
        self.assertEqual((self.camp / FILE).read_bytes(), records(2, FULL))
        self.assertEqual(self.told("FLAGGED.txt"),
                         [f"BUSY {FILE} 2026-01-01T01:02:00Z other programs used at least six cores or 10% of GPU time"])

    def test_rounds(self):
        order = self.measure(IDLE, IDLE, FULL, IDLE, IDLE, rows=(ROW, ROW + " beside=0.33.0"), ROUNDS="2")
        self.assertEqual(order, ["pin", "release", "release", "release", "pin"])
        other = next(self.camp.glob("*beside*.jsonl"))
        self.assertEqual(other.read_bytes(), records(2, IDLE) + records(4, IDLE))
        self.assertEqual(Path(str(other) + ".busy").read_bytes(), records(3, FULL))
        self.assertEqual((self.camp / FILE).read_bytes(), records(1, IDLE) + records(5, IDLE))

    def test_five_minutes(self):
        """Every repeat costs 90 s of waiting and the row's rest of 1 s: the fourth would end after five minutes."""
        self.assertEqual(len(self.measure(*([FULL, IDLE] * 3 + [FULL]), rows=(ROW + " cooldown=1",), ROUNDS="4", QUIET_IN="90")), 7)
        self.assertEqual((self.camp / (FILE + ".busy")).read_bytes(), b"".join(records(i, FULL) for i in (1, 3, 5)))
        self.assertEqual(self.told("FLAGGED.txt"), [f"BUSY {FILE} 2026-01-01T01:07:00Z other programs used at least six cores or 10% of GPU time"])
        # another run of the same folder has its own five minutes
        self.assertEqual(len(self.run_cells(ROW, launches={n: records(n, v).decode() for n, v in ((1, FULL), (2, IDLE))}, ROUNDS="5", QUIET_IN="90")), 2)

    def test_never_quiet(self):
        """Waits in vain belong to the five minutes too: three minutes for the first launch, the rest for the second, none for the third."""
        self.assertEqual(self.measure(FULL, FULL, FULL, IDLE, rows=(ROW + " cooldown=1",), ROUNDS="4", QUIET_IN="181"), ["pin"] * 4)
        self.assertEqual((self.camp / FILE).read_bytes(), b"".join(records(n, FULL) for n in (1, 2, 3)) + records(4, IDLE))
        self.assertFalse((self.camp / (FILE + ".busy")).exists())
        self.assertEqual(len(self.told("FLAGGED.txt")), 3)
        waits = [int(line.split()[-2]) for line in self.told("session_provenance.txt") if line.startswith("BUSY_WAIT ")]
        # what a launch takes is measured: a third one that took a little less than the second is given the second or two that are left
        self.assertEqual((waits[0], len(waits) in (2, 3), sum(waits) in range(240, 301)), (180, True, True), waits)

    def test_unreadable_passes(self):
        bad = [{"busyCores": x, "engineCores": 2, "othersCores": 8} for x in (0, 1)]
        self.assertEqual(len(self.measure(bad * 2, bad + [1, 6], IDLE, ROUNDS="2")), 3)
        self.assertEqual((self.camp / FILE).read_bytes(), records(1, bad * 2) + records(3, IDLE))

    def test_half(self):
        self.assertEqual(len(self.measure([7, 5, 5, 5], [6, 5, 5, 6], IDLE, ROUNDS="2")), 3)
        self.assertEqual((self.camp / (FILE + ".busy")).read_bytes(), records(2, [6, 5, 5, 6]))

    def stopped(self, when):
        done = subprocess.run(**self.runner(ROW, launches={1: records(1, FULL).decode()}, FAULT=when))
        self.assertEqual(done.returncode, 143, done.stdout)
        self.camp = self.repo / "results/raw/camp"
        self.assertEqual((self.camp / (FILE + ".busy")).read_bytes(), records(1, FULL))

    def test_stop(self):
        self.stopped("cut")
        self.assertEqual((self.camp / FILE).read_bytes(), b"")
        self.assertEqual(self.measure(FULL, IDLE), ["pin", "pin"])
        self.assertEqual((self.camp / FILE).read_bytes(), records(2, IDLE))

    def test_stop_after_copy(self):
        self.stopped("copy")
        self.assertEqual(self.measure(IDLE), [])
        self.assertEqual((self.camp / FILE).read_bytes(), records(1, FULL))
        self.assertEqual(build_summary.build_device([str(self.camp)], str(self.work))[1], 4)
        self.assertEqual(self.run_cells(ROW, launches={1: records(2, IDLE).decode()}, ROUNDS="2"), ["pin"])
        self.assertEqual((self.camp / FILE).read_bytes(), records(1, FULL) + records(2, IDLE))
        self.assertEqual(build_summary.build_device([str(self.camp)], str(self.work))[1], 8)

    def test_look_fails(self):
        for fault, why in ((FILE, "cannot read"), ("session_provenance.txt", "cannot read"),
                           ("full", "no space left"), ("aside", "no space left"),
                           ("folder", "directory"), ("exception", "clock failed")):
            with self.subTest(fault=fault):
                folder = self.repo / "results/raw" / fault
                folder.mkdir(parents=True)
                if fault == "folder":
                    (folder / (FILE + ".busy")).mkdir()
                ran = self.measure(FULL, IDLE, FAULT=fault, CAMPAIGN=fault, ROUNDS="2")
                self.assertEqual(ran, ["pin", "pin"])
                self.assertEqual((folder / FILE).read_bytes(), records(1, FULL) + records(2, IDLE))
                self.assertEqual(self.output.count(why), 1, self.output)
                self.assertNotIn("Traceback", self.output)
                self.assertFalse((folder / "FAILURES.txt").exists())

    def test_engine_status(self):
        driver = self.repo / "scripts/mlxlm_mac.py"
        with driver.open("a") as stream:
            print("if n == 1: sys.exit(75)", file=stream)
        self.assertEqual(self.measure(FULL, IDLE, FAULT="exception", ROUNDS="2"), ["pin", "pin"])
        self.assertEqual((self.camp / FILE).read_bytes(), records(1, FULL) + records(2, IDLE))
        self.assertEqual(self.output.count("clock failed"), 1)
        self.assertIn("reason=inputs-not-staged", " ".join(self.told("SKIPPED.txt")))
        self.assertFalse(self.told("FAILURES.txt"))

    def test_cool(self):
        sleep = self.work / "bin/sleep"
        sleep.write_text('#!/bin/sh\necho rest "$1"\n')
        sleep.chmod(0o755)
        self.measure(FULL, IDLE, rows=(ROW + " cooldown=17",))
        self.assertRegex(self.output, r"(?s)start 1.*waited.*rest 17.*start 2")

    def marks(self):
        allow = self.repo / "ops/session-check/allow-list.tsv"
        allow.parent.mkdir(exist_ok=True)
        allow.touch()
        result = post.check(self.repo, [str(self.camp)])
        return [m["detail"] for m in result["marks"] if m["rule"] == "busy-launch"]

    def test_before_flags(self):
        self.camp.mkdir(parents=True)
        (self.camp / FILE).write_bytes(records(1, FULL) + records(2, IDLE) + records(3, [1, 6]))
        self.assertEqual(self.marks(), [f"{FILE}: other programs used at least six cores or 10% of GPU time during 2 launches"])

    def test_no_cold_pass(self):
        self.camp.mkdir(parents=True)
        (self.camp / FILE).write_bytes(records(1, FULL).replace(b'"coldRun": true', b'"coldRun": false'))
        self.assertEqual(self.marks(), [f"{FILE}: other programs used at least six cores or 10% of GPU time during 1 launch"])

    def test_phone(self):
        self.camp.mkdir(parents=True)
        phone = check.cell("mlx-swift", "org/model", "1.2", device=check.IOS_DEVICE)
        check.write_jsonl(str(self.camp), FILE, phone)
        self.assertEqual(self.marks(), [])
        # Even a stray Mac reading cannot mark the phone.
        for r in phone:
            r["conditions"] = {"hostLoad": {"pass": {"busyCores": 9, "engineCores": 1, "othersCores": 8}}}
        check.write_jsonl(str(self.camp), FILE, phone)
        self.assertEqual(self.marks(), [])

    def test_pair_mark(self):
        self.run_cells(*pair.lines("llama.cpp"), launches={2: {"cores": 7}, 4: {"cores": 8}}, BUSY_RETRY="0")
        (self.camp / "FLAGGED.txt").unlink()
        name = self.pairs()[0]["capture"]
        self.assertEqual(self.marks(), [f"{name}: other programs used at least six cores or 10% of GPU time during 2 launches"])

    def test_disabled(self):
        self.assertEqual(self.measure([8], rows=(ROW.replace("runs=3", "runs=1"),), BUSY_RETRY="0"), ["pin"])
        self.assertEqual(len(self.told("FLAGGED.txt")), 1)
        self.assertFalse(list(self.camp.glob("*.busy")))

    def test_gate(self):
        self.assertEqual(len(self.measure(FULL, IDLE, FULL, IDLE, hot=(2,))), 4)
        self.assertEqual((self.camp / (FILE + ".attempt1")).read_bytes(), records(2, IDLE, True))
        self.assertEqual((self.camp / FILE).read_bytes(), records(4, IDLE))

    def test_pair(self):
        launches = self.run_cells(*pair.lines("llama.cpp"), launches={2: {"cores": 7}})
        self.assertEqual([x["program"] for x in launches], ["pinned", "second", "second", "second", "pinned"])
        self.assertTrue(self.pairs()[0]["counts"])
        self.assertEqual(len(list(self.camp.glob("beside/*.busy"))), 1)

    def test_post(self):
        bench = post.Bench(self.work, "local")
        raw = Path(bench.top, "results/raw")
        day = check.now()[:10]
        anchor = day + "-dashboard-v1-m4max-anchor-mac"
        name = day + "-dashboard-v1-m4max-mac"
        rows = [f"mac llama.cpp org/{m}-GGUF/Q4 short-chat runs=4" for m in ("a", "b", "c")]
        registry = "devices/other-programs.tsv"
        shutil.copy(pair.REPO / registry, Path(bench.top, registry))
        Path(bench.top, post.CELLS).write_text("\n".join(rows) + "\n")
        post.commit_paths(bench.top, "Mac rows and processor limits", registry, post.CELLS)
        self.run_cells(*rows, launches={2: {"cores": 7}, 3: {"cores": 8}})
        raw.mkdir(exist_ok=True)
        self.camp.rename(raw / name)
        (raw / anchor).mkdir()
        check.session(str(raw / anchor), "anchor")
        check.session(str(raw / name), "payload", anchor, cells_expected=3, cells_with_records=3, cells=post.CELLS)
        files = sorted((raw / name).glob("*.jsonl"))
        (raw / anchor / files[0].name).write_bytes(files[0].read_bytes())
        dirs = ["results/raw/" + x for x in (anchor, name)]
        result = post.check(bench.top, dirs)
        self.assertEqual(result["findings"], [])
        self.assertIn("1 launch set aside", " ".join(result["notes"]))
        code, out = bench.post(dirs)
        self.assertEqual(code, 0, out)
        self.assertEqual([dirs[-1] + "/" + f.name in bench.tree() for f in files], [True, True, True])
        self.assertEqual(bench.held(), [])
        self.assertIn(f"busy-launch: {files[1].name}: other programs used at least six cores or 10% of GPU time during 1 launch", bench.ledger()[-1]["note"])
        self.assertNotIn("spread-check retries", bench.message())


class Processes(unittest.TestCase):
    def test_executorch(self):
        fixture = et.Passes()
        self.addCleanup(fixture.doCleanups)
        launch, cores = et.mac.launch, iter([1, 7, 2, 1])

        def engine(cmd, stdout, *args):
            Path(stdout.parent.parent, "session_provenance.txt").touch()
            code, rss, wall, timeout, host = launch(cmd, stdout, *args)
            x = next(cores)
            host.setdefault("hostLoad", {})["launch"] = {"busyCores": x + 1, "engineCores": 1, "othersCores": x}
            host.pop("hostGpu", None)       # on a Mac: that of the Mac the test runs on
            return code, rss, wall, timeout, host

        with patch.object(et.mac, "launch", engine), patch.object(busy, "wait_quiet", lambda most: 0):
            code, rows, calls = fixture.cell(3, fixture.one_pass(), pinned=False, env={"BENCH_BUSY_FROM": "0", "BENCH_BUSY_COOL": "19"})
        self.assertEqual([s for s in fixture.rests if s != busy.LOOK], [30, 19, 30])     # a Mac looks for a second before each launch
        self.assertEqual((code, len(calls)), (0, 4))
        self.assertEqual([(r["conditions"]["runIndex"], r["conditions"]["hostLoad"]["launch"]["othersCores"])
                          for r in rows], [(1, 1), (2, 2), (3, 1)])


class Clock(unittest.TestCase):
    def test_gpu_wait(self):
        for delay, most, expected in ((0, 6, 6), (0.25, 4, 4), (0.25, 3.5, None), (0.5, 1, None)):
            with self.subTest(delay=delay):
                t = 0
                def sleep(step):
                    nonlocal t
                    self.assertEqual(step, 1)
                    t += step
                def read(**kw):
                    nonlocal t
                    t += delay
                    return t, {"client": 0.1 if t >= 3 and not delay else 0}
                with patch.object(busy.time, "monotonic", lambda: t), patch.object(busy.time, "sleep", sleep), \
                     patch.object(busy, "host_ticks", lambda: (0,) * 4), patch.object(busy, "gpu_moment", read):
                    self.assertEqual(busy.wait_quiet(most), expected)
                self.assertLessEqual(t, most)

    def test_probe_deadline(self):
        with patch.object(busy.time, "monotonic", side_effect=[2, 4, 5]), patch.object(subprocess, "run") as run:
            for command in ("ps", "ioreg", "ps"):
                busy.quiet_mac.Mac.say(command, deadline=5)
            self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [3, 1])

    def test_wait(self):
        for levels, most, seconds, gives in (([1, 1, 4, 2, 3, 2], 180, 6, 6), ([4] * 180, 180, 180, None), ([1, 1, 4, 2, 3, 2], 5, 5, None), ([1], 0.5, 0, None), ([1], -40, 0, None)):
            t = 0
            def sleep(step):
                nonlocal t
                self.assertEqual(step, 1)
                t += 1
            with patch.object(busy.time, "monotonic", lambda: t), patch.object(busy.time, "sleep", sleep), \
                 patch.object(busy, "host_ticks", lambda: (100 * sum(levels[:t]), 0, 0, 0)), patch.object(busy, "gpu_moment", lambda **kw: (t, {})):
                self.assertEqual(busy.wait_quiet(most), gives)
            self.assertEqual(t, seconds)


if __name__ == "__main__":
    unittest.main()
