#!/usr/bin/env python3
"""scripts/windows_week.py end to end against a stand-in PC (windows/standin): a scratch copy of the harness measures a week
of eight rows there, with the PC in use, disturbed, gone in the middle and this host gone in the middle. Exit 1 when
anything differs. Needs PowerShell 7 (pwsh on PATH, or BENCH_PWSH) and Linux; without them it says so and exits 0, and 1 where CI is
set.

  python3 scripts/windows_week_selftest.py [test ...]
  python3 scripts/windows_week_selftest.py --jobs N     every test in a process of its own, N at a time: most of each one is waiting
"""
import concurrent.futures
import contextlib
import csv
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "windows" / "standin"))
import run_windows_matrix_selftest as native  # noqa: E402
import standin  # noqa: E402
import windows_week  # noqa: E402

PWSH = os.environ.get("BENCH_PWSH") or shutil.which("pwsh")
KEY = "fakepc"
TASK_LIST = native.SIX.replace("runs=3", "runs=2")
CHAT_LIST = f"""
windows litert-lm litert-community/gemma-4-E2B-it-litert-lm {native.TASK} backend=cpu regime=warm runs=2 file=gemma-4-E2B-it.litertlm context-tokens=2048
windows llama.cpp unsloth/gemma-4-E2B-it-GGUF {native.TASK} runs=2 file=gemma-4-E2B-it-Q4_K_M.gguf
"""
# how much slower than usual this host is: BENCH_TEST_SLOW=5 gives every wait of the tests five times as long.
# A GitHub runner has four cores for eight tests at once: twice as long there
SLOW = float(os.environ.get("BENCH_TEST_SLOW") or (2 if os.environ.get("GITHUB_ACTIONS") else 1))
# the waits of the scratch copy: what takes minutes on a real host takes seconds here
FASTER = {
    "scripts/windows_week.py": [("ASK_AGAIN = 60 ", "ASK_AGAIN = 0.3 "), ("GRACE = 45 ", f"GRACE = {0.2 * SLOW} "), ("LAST_WORD = 5 ", f"LAST_WORD = {SLOW} "), ("LEAST = 20 ", "LEAST = 0.05 "),
                                ("TAIL = 10 ", "TAIL = 0 "), ("FETCH = 3 ", "FETCH = 0 "), ("\"-WindowsWaitMinutes\", \"45\"", f"\"-WindowsWaitMinutes\", \"{0.1 * SLOW}\"")],
    "scripts/windows_ssh_executor.py": [("WAIT_RECONNECT_SECONDS = 30", "WAIT_RECONNECT_SECONDS = 0.5"),
                                        ("UNREACHABLE_LIMIT_SECONDS = 600", f"UNREACHABLE_LIMIT_SECONDS = {20 * SLOW}")],
    # The nightly helper reads all its imports before it can even ask the PC for an answer.
    "scripts/dashboard_job.py": [("LEFTOVER_WAIT_S = 60 ", f"LEFTOVER_WAIT_S = {180 * SLOW} ")],
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Week(unittest.TestCase):
    """A scratch harness and a stand-in PC, new for each test."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="winweek-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(self.end_processes)
        self.addCleanup(self.end_jobs)
        self.repo, self.pc = self.tmp / "repo", self.tmp / "pc"
        # the name in the marks and of the mutex, which every stand-in on this host shares
        self.jobs = []
        self.label = "bench-" + self.tmp.name.rsplit("-", 1)[1]
        self.own_mark = f"{self.label} 2026-12-01T08:30:00 timing: an earlier week"
        self.pc.mkdir()
        self.pc_env = standin.build(self.pc, PWSH)
        self.scene, self.share = self.pc / "scene", self.pc / "share"
        self.mark, self.note = self.share / "busy.txt", self.share / "active" / f"{self.label}.txt"
        self.linux_mark = self.pc / "no-cache-cap"
        self.hold = self.tmp / "pc-hold"
        self.harness()
        self.engines()

    def top_files(self, root):
        for path in root.iterdir():
            if path.is_file() and path.name != ".git":      # in a git worktree that file names the real repository
                shutil.copy2(path, self.repo / path.name)

    def own_repository(self):
        subprocess.run("git init -q . && git add -A && git -c user.name=t -c user.email=t@example.com commit -qm t",
                       shell=True, cwd=self.repo, check=True)

    def harness(self):
        for name in ("scripts", "windows", "matrices", "ops", "models", "schema", "android", "prompts", "methodology"):
            if (ROOT / name).exists():
                shutil.copytree(ROOT / name, self.repo / name, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "local-paths.json"))
        self.top_files(ROOT)
        for name, pairs in FASTER.items():
            text = (self.repo / name).read_text(encoding="utf-8")
            for old, new in pairs:
                self.assertEqual(text.count(old), 1, (name, old))
                text = text.replace(old, new)
            (self.repo / name).write_text(text, encoding="utf-8")
        (self.repo / "matrices" / "a.cells").write_text(CHAT_LIST, encoding="utf-8")
        (self.repo / "matrices" / "b.cells").write_text(TASK_LIST, encoding="utf-8")
        (self.repo / "results" / "raw").mkdir(parents=True)
        self.own_repository()
        self.slot_time = datetime.datetime.now()
        self.schedule = {
            "schema": "x", "cells": "matrices/dashboard-v1.cells", "anchors": "matrices/anchors.cells",
            "slots": [{"at": "02:00", "device": "auto"}] + [{"at": f"{self.slot_time:%H:%M}", "device": "auto", "only": KEY, "weekday": d}
                                                            for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")],
            "devices": {KEY: {"platform": "windows", "display": "Windows laptop (stand-in)", "identifier": "Test laptop",
                              "start_within_minutes": 3 * SLOW,
                              "parts": [{"tag": "chat", "cells": "matrices/a.cells"}, {"tag": "task", "cells": "matrices/b.cells"}]}}}
        self.facts = {"ssh": "pc", "root": str(self.pc / "bench"), "models": str(self.pc / "models"), "label": self.label,
                      "busy_file": str(self.mark), "active_dir": str(self.share / "active"), "wsl_distro": "linux",
                      "wsl_mark": str(self.linux_mark), "vk_devices": "0", "hold": str(self.hold),
                      "week": {"minFreeDiskGiB": 0, "pollSeconds": 5, "settleSeconds": 5}}
        self.write()

    def write(self):
        (self.tmp / "schedule.json").write_text(json.dumps(self.schedule), encoding="utf-8")
        (self.tmp / "host.json").write_text(json.dumps({KEY: self.facts}), encoding="utf-8")
        (self.repo / "ops" / "local-paths.json").write_text(json.dumps({"windows_host": str(self.tmp / "host.json")}), encoding="utf-8")

    def engines(self):
        """The stand-in's engines and small model files, with the scratch registries naming their sizes and sha256s."""
        folder, pins_path = self.pc / "bench" / "engines", self.repo / "windows" / "engine-pins.json"
        pins = json.loads(pins_path.read_text(encoding="utf-8"))
        label = pins["windows_pins"]["litert-lm"]
        standin.engine(folder / f"litert-{label}", native.rwm.LITERT_EXE, ["webgpu_dawn.dll"])
        pins["litert-lm"][label].update(litert_lm_advanced_main_windows_sha256=sha(folder / f"litert-{label}" / native.rwm.LITERT_EXE),
                                        dll_files={"webgpu_dawn.dll": sha(folder / f"litert-{label}" / "webgpu_dawn.dll")})
        for pin in pins["llama.cpp"].values():
            tool = native.rwm.LLAMA_TOOL[{v: k for k, v in native.rwm.LLAMA_FLAVOR.items()}[pin["flavor"]]]
            if pin["tag"] != pins["windows_pins"]["llama.cpp"]:
                continue
            for exe in ("llama-cli.exe", "llama-bench.exe", "llama-server.exe"):
                standin.engine(folder / tool, exe, ["llama.dll"])
            pin.update(llama_cli_sha256=sha(folder / tool / "llama-cli.exe"), dll_files={"llama.dll": sha(folder / tool / "llama.dll")},
                       llama_bench_files={"llama-bench.exe": sha(folder / tool / "llama-bench.exe")},
                       llama_server_files={"llama-server.exe": sha(folder / tool / "llama-server.exe")})
            pin.pop("cudart", None)
        self.pins, self.pins_path, self.litert = pins, pins_path, label
        pins_path.write_text(json.dumps(pins), encoding="utf-8")
        for launch in native.Case.plan(self.fixture()).job["launches"]:
            phase = launch["id"].rsplit("-", 1)[-1] if launch["tool"] != "litert" else \
                "igpu" if launch.get("adapter") else "cpu" if "--backend=cpu" in launch["args"] else "gpu"
            tool = f"litert-{label}" if launch["tool"] == "litert" else launch["tool"]
            (self.pc / "consoles" / f"{tool}-{phase}.txt").write_text(native.console_of(launch), encoding="utf-8")
        (self.pc / "consoles" / "llama-cuda-server.txt").write_text(native.TextRows.CUDA_LOG, encoding="utf-8")
        (self.pc / "consoles" / "answer.txt").write_text(native.TextRows.answer(3000, 200), encoding="utf-8")
        files_path = self.repo / "windows" / "model-files.json"
        files = json.loads(files_path.read_text(encoding="utf-8"))
        for f in files["files"]:
            path = self.pc / "models" / f["file"]
            path.write_text(f["file"], encoding="utf-8")
            f.update(bytes=path.stat().st_size, sha256=sha(path))
        self.files, self.files_path = files, files_path
        files_path.write_text(json.dumps(files), encoding="utf-8")

    def fixture(self):
        case = native.Planning("test_the_list")
        case.tmp, case.pins = self.tmp, native.rwm.load_pins()
        return case

    # ------------------------------------------------------------ doing

    def env(self):
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("BENCH_", "CAMPAIGN"))}
        return {**clean, **self.pc_env, "PATH": f"{self.pc / 'bin-near'}:{clean['PATH']}", "PYTHONDONTWRITEBYTECODE": "1",
                "BENCH_JOB_BEGUN_ON": ""}   # no fetch from an origin this checkout does not have

    def start(self, *words):
        out = open(self.tmp / "job.out", "ab")
        self.addCleanup(out.close)
        job = subprocess.Popen([sys.executable, "-u", str(self.repo / "scripts" / "dashboard_job.py"), *words, "--schedule",
                                str(self.tmp / "schedule.json"), "--no-post"],
                               cwd=self.repo, env=self.env(), stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        self.jobs.append(job)
        return job

    def fire(self, *words, rc=0):
        """One firing, the weekly one by default, to its end."""
        got = self.start(*(words or ("auto", "--only", KEY))).wait(timeout=240 * SLOW)
        self.assertEqual(got, rc, self.said())

    def said(self):
        logs = [self.tmp / "job.out", self.pc / "detached.out", *sorted(self.pc.glob("bench/week-*/job.log")),
                *sorted(self.pc.glob("bench/week-*/logs/*/job.log"))]
        return "\n".join(f"--- {p}\n{p.read_text(encoding='utf-8', errors='replace')[-6000:]}" for p in logs if p.exists())

    def until(self, what, seconds=240):
        # The first line can require the same chain of process starts as a whole firing.
        end = time.monotonic() + seconds * SLOW
        while time.monotonic() < end:
            got = what()
            if got:
                return got
            time.sleep(0.05)
        self.fail(f"waited {seconds * SLOW} s\n{self.said()}")

    def pc_processes(self):
        out = subprocess.run(["ps", "-ww", "-eo", "pid=,args="], capture_output=True, text=True, check=True).stdout
        return [int(ln.split()[0]) for ln in out.splitlines() if str(self.pc) in ln and "bin-near" not in ln and "standin.py" not in ln]

    def end_jobs(self):
        for job in self.jobs:
            if job.poll() is None:
                os.killpg(job.pid, signal.SIGKILL)
                job.wait()

    def end_processes(self):
        for pid in self.pc_processes():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def running(self, text="_run"):
        """Whether the PC's current list log has a line with this text, or one that this pattern finds."""
        there = text.search if isinstance(text, re.Pattern) else lambda log: text in log
        return lambda: any(there(p.read_text(encoding="utf-8", errors="replace")) for p in self.pc.glob("bench/week-*/logs/*/job.log"))

    def one_by_one(self):
        """From now on an engine ends only when the test says so (ends)."""
        (self.scene / "one-by-one").mkdir()

    def runs_in_order(self, job):
        """With one_by_one set, let each run finish only after the caller has seen its start."""
        seen = 0

        def next_start():
            starts = re.findall(r"\] (\S+_run\d+) start:", self.job_words())
            return starts[seen:] or job.poll() is not None

        while job.poll() is None:
            starts = self.until(next_start)
            if job.poll() is not None:
                break
            run, = starts
            yield run
            seen += 1
            (self.scene / "one-by-one" / "go").touch()

    def pause_at(self, name):
        """The start line precedes creation of the engine. Its first output proves it is there."""
        self.one_by_one()
        job = self.start("auto", "--only", KEY)
        for run in self.runs_in_order(job):
            if run == name:
                self.until(lambda: any(p.stat().st_size for p in self.pc.glob(f"bench/week-*/logs/*/{name}.log")))
                return job
        self.fail(f"{name} never ran\n{self.said()}")

    def ends(self, run, times=1):
        """Lets the engine of `run` end, once it is there; `times` = how often the run was started by then."""
        self.until(lambda: self.job_words().count(f"{run} start") >= times)
        (self.scene / "one-by-one" / "go").touch()
        self.until(lambda: self.job_words().count(f"{run} exit=") >= times)

    def job_words(self):
        return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted(self.pc.glob("bench/week-*/logs/*/job.log")))

    def as_they_come(self):
        shutil.rmtree(self.scene / "one-by-one")

    # ------------------------------------------------------------ reading

    def ledger(self):
        path = self.repo / "logs" / "dashboard-job" / "ledger.tsv"
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return list(csv.DictReader(text.splitlines(), delimiter="\t"))

    def own_lines(self):
        """The ledger's lines on this PC (the shared firing may leave one of its own)."""
        return [r for r in self.ledger() if r["device"] == KEY]

    def records(self):
        out = {}
        for path in sorted((self.repo / "results" / "raw").glob("*/*.jsonl")):
            out[(path.parent.name, path.name)] = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]
        return out

    def assert_launch_logs(self, launches, names, campaign=None):
        campaign = campaign or self.ledger()[-1]["campaign"]
        raw = self.repo / "results" / "raw" / campaign
        self.assertEqual([path.split("/", 2)[2] for path, _ in launches], names)
        starts = []
        for path, timestamp in launches:
            log = raw / path
            self.assertGreater(log.stat().st_size, 0)
            meta = native.rwm.read_json(log.with_suffix(".json"))
            self.assertEqual(timestamp, native.rwm.utc_timestamp(meta["start"]))
            self.assertEqual((meta["exitCode"], meta["timedOut"]), (0, False))
            starts.append(native.rwm.epoch_seconds(meta["start"]))
        self.assertTrue(all(a < b for a, b in zip(starts, starts[1:])), names)

    def assert_litert_launches(self, records, names, first_ever, campaign=None):
        self.assert_launch_logs([(r["provenance"]["rawLog"], r["timestamp"]) for r in records], names, campaign)
        self.assertEqual(len({r["id"] for r in records}), len(records))
        self.assertEqual(len({r["conditions"]["launchID"] for r in records}), len(records))
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in records], first_ever)
        self.assertEqual([r["metrics"]["firstEver"] for r in records], first_ever)
        for r in records:
            self.assertFalse(r["conditions"].get("protocolFlags"))
            self.assertGreater(r["metrics"]["promptTokensPerSecond"], 0)
            self.assertGreater(r["metrics"]["decodeTokensPerSecond"], 0)
        return [r["conditions"] for r in records]

    def assert_repeated(self, last, *attempts):
        self.assertNotIn("madeAgainFor", last)
        self.assertEqual([(x["log"], x["why"], x["exitCode"]) for x in last["repeated"]],
                         [(name, why, 0) for name, why in attempts])

    def sessions(self):
        return {p.parent.name: json.loads(p.read_text(encoding="utf-8")) for p in sorted((self.repo / "results" / "raw").glob("*/SESSION.json"))}

    def a_day_older(self):
        """Every session so far began a day earlier, and there is a summary, as in every checkout."""
        earlier = lambda text: (datetime.datetime.fromisoformat(text.replace("Z", "+00:00")) - datetime.timedelta(days=1)).isoformat(sep=text[10])
        for path in (self.repo / "results" / "raw").glob("*/*.jsonl"):
            records = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]
            path.write_text("".join(json.dumps(dict(r, timestamp=earlier(r["timestamp"]))) + "\n" for r in records), encoding="utf-8")
        for path in (self.repo / "results" / "raw").glob("*/SESSION.json"):
            s = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps(dict(s, started=earlier(s["started"]), ended=earlier(s["ended"]))), encoding="utf-8")
        summary = self.repo / "results" / "summary" / "device-runs.csv"
        if not summary.exists():
            summary.parent.mkdir(parents=True, exist_ok=True)
            summary.write_text("campaign,device\n", encoding="utf-8")

    def no_trace(self):
        """Nothing of ours is left: no mark on the PC, no hold here, no process there, no graphics preference."""
        self.until(lambda: not self.pc_processes(), 60)
        for path in (self.mark, self.note, self.linux_mark, self.hold):
            self.assertFalse(path.exists(), f"{path.name} is left\n{self.said()}")
        self.assertEqual(list((self.pc / "registry").iterdir()), [])
        self.assertFalse((self.repo / "logs" / "dashboard-job" / f"{KEY}-week.json").exists(), f"the note of a week that is still there\n{self.said()}")

    # ------------------------------------------------------------ the week

    def test_a_whole_week(self):
        (self.scene / "wsl-running").touch()
        self.mark.write_text(self.own_mark, encoding="utf-8")     # a dead week's marks block nothing
        self.note.write_text(self.own_mark, encoding="utf-8")
        self.fire()
        self.no_trace()
        rows = self.ledger()
        self.assertEqual([(r["device"], r["verdict"], r["reason"]) for r in rows],
                         [(KEY, "OK", "2 of 2 rows"), (KEY, "OK", "6 of 6 rows")], self.said())
        chat = rows[0]["campaign"]
        self.assertRegex(chat, rf"^\d{{4}}-\d\d-\d\d-dashboard-v1-{KEY}-chat-windows$")
        self.assertIn(chat, self.sessions())
        records = self.records()
        self.assertEqual({k[1].split("_")[0]: len(v) for k, v in records.items() if "-task-" in k[0]},
                         dict.fromkeys(native.MEASURED, 2))
        for (campaign, _), recs in records.items():
            for n, rec in enumerate(recs):
                self.assertEqual((rec["metrics"]["promptTokensPerSecond"], rec["metrics"]["decodeTokensPerSecond"]), native.MEASURED[rec["runtime"]])
                self.assertNotIn("unknown", rec["engineVersion"])
                self.assertNotIn("protocolFlags", rec["conditions"], campaign)
                self.assertNotIn("repeated", rec["conditions"])
                # what was measured: the file's bytes, the engine by name (above), the way of measuring, the system's build
                file = rec["model"]["file"]
                self.assertEqual((rec["model"]["sha256"], rec["provenance"]["modelShaSource"]), (sha(self.pc / "models" / file), "device"))
                self.assertTrue(rec["metrics"]["harnessStamp"].startswith(native.rwm.WEEK_STAMP))
                self.assertRegex(rec["device"]["systemVersion"], r"10\.0\.\d+")
        for s in self.sessions().values():
            self.assertEqual((s["admitted"], s["verdict"], s["anchor"], s["gate_deferred"], s["platform"]), (True, "COMPLETED", None, [], "windows"))
        self.assertIn("build_summary exit 0", self.said())
        kinds = {path.suffix for path in (self.repo / "results" / "raw").rglob("*") if path.is_file()}
        self.assertLessEqual(kinds, {".json", ".jsonl", ".log", ".done"}, "a campaign holds measurements and logs, no list of rows")
        took = json.loads((self.repo / "logs" / "dashboard-job" / f"{KEY}-seconds.json").read_text(encoding="utf-8"))
        spent = [json.loads(p.read_text(encoding="utf-8-sig")).get("engineCpuSeconds") for p in self.pc.glob("bench/week-*/logs/*/r*_run*.json")]
        # an engine here may be gone before the first read; a real one is read again after its end
        self.assertTrue([s for s in spent if s is not None] and all(s is None or s >= 0 for s in spent), spent)
        self.assertEqual(sorted(v["launches"] for v in took.values()), [2, 2, 2, 2, 4, 4, 4, 4], "what each row took is kept")
        # sent once, started and waited for in one session, fetched once
        self.assertEqual(len((self.pc / "ssh.log").read_text().splitlines()), 3)
        self.fire()
        self.assertEqual([r["reason"] for r in self.ledger()[2:]], ["nothing pending this week: every row has its records"])
        self.assertEqual(len((self.pc / "ssh.log").read_text().splitlines()), 3)

    def test_a_short_chat_of_five_passes(self):
        (self.scene / "localhost").touch()     # the address as a newer llama-server prints it; the other cases have the older one
        row = f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat backend=cuda file={native.GGUF} context-tokens=2048 runs=2"
        (self.repo / "matrices" / "a.cells").write_text(row + "\n", encoding="utf-8")
        self.schedule["devices"][KEY]["parts"].pop()
        self.write()
        self.fire()
        self.no_trace()
        self.assertEqual([(r["verdict"], r["reason"]) for r in self.ledger()], [("OK", "1 of 1 row")], self.said())
        (recs,) = self.records().values()
        self.assertEqual([(r["conditions"]["iterationIndex"], r["conditions"]["countedPass"], r["conditions"].get("protocolFlags")) for r in recs],
                         [(n, 5, []) for n in range(1, 6)] * 2)
        for rec in recs:
            self.assertEqual(rec["metrics"]["harnessStamp"], native.rwm.WEEK_STAMP + "+five-pass", "undisturbed and of five passes, both")
            self.assertNotIn("unknown", rec["engineVersion"])
            self.assertEqual(rec["model"]["sha256"], sha(self.pc / "models" / native.GGUF))
        self.assertFalse(self.pc_processes(), "no server is left")
        (sent,) = (self.repo / "logs" / "dashboard-job" / f"{KEY}-weeks").glob("*/week.json")
        (engine,) = json.loads(sent.read_text(encoding="utf-8-sig"))["engines"]
        self.assertIn("llama-server.exe", engine["files"], "the program that runs is the one whose hash is compared")
        took = json.loads((self.repo / "logs" / "dashboard-job" / f"{KEY}-seconds.json").read_text(encoding="utf-8"))
        self.assertEqual([k.endswith("short-chat+five-pass") for k in took], [True], "one pass took another time")

    def test_a_week_is_read_with_the_passes_it_was_sent_with(self):
        week = windows_week.Week(self.schedule, KEY, self.schedule["devices"][KEY], None)
        state = {"id": "w", "llama_tag": self.pins["windows_pins"]["llama.cpp"]}
        cells = ROOT / "matrices" / "dashboard-windows-v1.cells"
        self.assertEqual([week.plan_of(cells, {**state, **sent}).passes for sent in ({}, {"text_passes": 3})], [2, 3])

    def test_a_release_without_llama_server_costs_its_own_row_only(self):
        pin = next(p for p in self.pins["llama.cpp"].values() if p["flavor"] == "cuda" and p["tag"] == self.pins["windows_pins"]["llama.cpp"])
        self.pins["llama.cpp"]["b99999-win-cuda-x64"] = {k: v for k, v in dict(pin, tag="b99999").items() if k != "llama_server_files"}
        self.pins_path.write_text(json.dumps(self.pins), encoding="utf-8")
        row = f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat backend=cuda file={native.GGUF} context-tokens=2048 runs=1"
        (self.repo / "matrices" / "a.cells").write_text(f"{row}\n{row} beside=b99999\n", encoding="utf-8")
        self.schedule["devices"][KEY]["parts"].pop()
        self.write()
        self.fire()
        self.assertRegex(self.ledger()[-1]["reason"], r"^1 of 2 rows; 1 left out \(windows/engine-pins.json names no llama-server of b99999")

    def fetched_list(self, rows, change=None):
        week, state, plan = self.timing_list(rows)
        state["started"] = week.started
        run, = state["runs"]
        run.update(campaign=str(self.tmp / "campaign"), refused={}, carries=[])
        sent = week.folder(state) / "jobs/one"
        sent.mkdir(parents=True)
        shutil.copy2(run["cells"], sent / "rows.cells")
        (self.tmp / "job.log").touch()
        logs = self.tmp / "logs/one"
        self.fixture().host_run(plan, logs, change)
        return week, state, run, plan, logs

    def test_only_whole_rows_leave_records(self):
        import session_check
        rows = TASK_LIST.strip().splitlines()
        week, state, run, plan, logs = self.fetched_list(rows)
        (logs / "job.done").write_text("OK")
        for name, change in (("r03-2-decode_run1", {"exitCode": 3}), ("r01_run1", {"timedOut": True})):
            path = logs / (name + ".json")
            windows_week.write_json(path, {**windows_week.read_json(path), **change})
        (logs / "r02_run2.log").write_text("")
        session = week.record(state, run, self.tmp)
        self.assertEqual((session["cells_with_records"], session["cells_expected"]), (3, 6))
        self.assertEqual([d["row"] for d in session["gate_deferred"]], rows[1:4])
        reasons = [d["verdict"] for d in session["gate_deferred"]]
        self.assertEqual(reasons[0], "run 1 timed out")
        self.assertIn("run 2", reasons[1])
        self.assertEqual(reasons[2], "run 2 ended with exit 3")
        campaign = pathlib.Path(run["campaign"])
        self.assertTrue((campaign / "host-logs/one/r03-2-decode_run1.json").exists())
        self.assertEqual({f.stem for f in campaign.glob("*.jsonl")}, {plan.rows[n].stem for n in (0, 4, 5)})
        self.assertEqual(set(windows_week.read_json(week.seconds_path)), {f.stem for f in campaign.glob("*.jsonl")})
        check = session_check.Check(str(campaign), {"repos": {}, "not_here": {}})
        check.kind = session_check.JOB_HOST
        check.check_session(session, [])
        self.assertEqual(check.findings, [])
        self.assertIn("run 2 ended with exit 3", " ".join(check.notes))
        self.assertEqual(session_check.not_run.due(session), rows[1:4])

    def test_a_failed_release_gets_one_more_turn(self):
        import not_run
        pin = native.SIX.strip().splitlines()[3]
        pair = [pin, pin + " beside=b13683"]
        def fail(launch, k, console, meta):
            if launch["id"] == "r01-1-decode":
                meta["exitCode"] = 1
            return console, meta
        week, state, run, _, _ = self.fetched_list(pair, fail)
        run["refused"] = {pin + " beside=b99999": "no program"}
        first = week.record(state, run, self.tmp)
        self.assertTrue(first["admitted"])
        self.assertEqual(not_run.due(first), pair[1:])
        run["carries"] = windows_week.with_pairs(not_run.due(first), pair)
        self.assertEqual(run["carries"], pair)
        second = week.record(state, run, self.tmp)
        self.assertEqual(not_run.due(second), [])
        now = datetime.datetime.now().astimezone()
        gates = {i: dict(deferred=not_run.due(s), carries=s["carries"]) for i, s in enumerate((first, second))}
        self.assertEqual(windows_week.dj.week_rerun([(now, 0), (now, 1)], {0: "list", 1: "rerun"}, now, gates), [])
        self.assertEqual(not_run.due(dict(first, platform="mac")), [])
        old = [dict(row=pair[1], cell="c", verdict="failed")]
        self.assertEqual(not_run.due(dict(first, gate_deferred=old)), [])

    def test_a_negative_speed_leaves_no_records(self):
        def change(launch, k, console, meta):
            return console.replace("11.9, 11.5, 11.7", "-1.0, -1.1, -1.2"), meta
        week, state, run, _, _ = self.fetched_list([native.SIX.strip().splitlines()[3]], change)
        session = week.record(state, run, self.tmp)
        self.assertFalse(session["admitted"])
        self.assertEqual(list(pathlib.Path(run["campaign"]).glob("*.jsonl")), [])

    def test_kept_run_overrides_an_earlier_refusal(self):
        week, state, run, _, logs = self.fetched_list([TASK_LIST.strip().splitlines()[0]])
        windows_week.write_json(logs / "left-out.json", {"runs": [{"name": "r00_run1", "why": "no space"}],
                                                       "weights": {"refused": {"r00": "no space"}, "wanted": 5, "available": 0}})
        session = week.record(state, run, self.tmp)
        self.assertEqual(session["cells_with_records"], 1)
        self.assertNotIn("cpu_weights", session)

    def test_a_finished_list_without_a_week_log(self):
        week, state, run, _, logs = self.fetched_list([TASK_LIST.strip().splitlines()[0]])
        (self.tmp / "job.log").unlink()
        (logs / "job.done").write_text("OK")
        session = week.record(state, run, self.tmp)
        self.assertEqual(session["cells_with_records"], 1)

    def test_a_list_cut_at_release_keeps_its_whole_row(self):
        rows = TASK_LIST.strip().splitlines()[:2]
        week, state, run, _, logs = self.fetched_list(rows)
        (logs / "r01_run2.json").unlink()
        (logs / "job.done").unlink(missing_ok=True)
        (self.tmp / "job.done").write_text("STOPPED the PC is due back")
        session = week.record(state, run, self.tmp)
        self.assertEqual(session["cells_with_records"], 1)
        self.assertEqual([d["verdict"] for d in session["gate_deferred"]], ["the time was up"])

    def test_timeouts_leave_no_measured_row(self):
        row = native.SIX.strip().splitlines()[3]
        week, state, run, _, _ = self.fetched_list([row], lambda launch, k, console, meta: ("", dict(meta, timedOut=True)))
        session = week.record(state, run, self.tmp)
        self.assertEqual((session["admitted"], session["verdict"], session["cells_with_records"]), (False, "DEVICE", 0))
        self.assertEqual(session["gate_deferred"][0]["verdict"], "run 1 timed out")
        campaign = pathlib.Path(run["campaign"])
        self.assertEqual(list(campaign.glob("*.jsonl")), [])
        self.assertEqual(len(list(campaign.glob("host-logs/one/r*.json"))), 6)

    def marked_row(self, row, change, count):
        import not_run
        week, state, run, plan, _ = self.fetched_list([row], change)
        campaign = self.tmp / "raw/marked"
        run["campaign"] = str(campaign)
        with mock.patch.object(windows_week.dj, "log") as log:
            session = week.record(state, run, self.tmp)
        self.assertEqual(session["gate_deferred"], [])
        self.assertEqual((session["admitted"], session["cells_with_records"], not_run.due(session)), (True, 1, []))
        self.assertIn(f"0 of {count} runs clean", log.call_args.args[0])
        return [json.loads(line) for line in (campaign / f"{plan.rows[0].stem}.jsonl").read_text().splitlines()]

    def marked_chat(self, answer, flag):
        chat = native.TextRows()
        chat.tmp = self.tmp
        row = f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file={native.GGUF} context-tokens=2048 runs=2"
        def change(launch, k, console, meta):
            return chat.console([answer] * launch["passes"]), dict(meta, exitCode=1)
        records = self.marked_row(row, change, 2)
        self.assertEqual(len(records), 4)
        for record in records:
            self.assertIn(flag, record["conditions"]["protocolFlags"])
            self.assertEqual(record["metrics"]["decodeTokensPerSecond"], 50)
            self.assertTrue((self.tmp / "raw/marked" / record["provenance"]["decodedText"]).is_file())
        return chat.read_cell()

    def test_a_failed_reply_stays_on_record(self):
        cell = self.marked_chat(native.TextRows.answer(400, 50, text="phone"), "text-empty-or-degenerate")
        self.assertEqual((cell["status"], cell["n"], cell["text_fail"]), ("text-fail", 0, "4/4"))

    def test_an_over_budget_reply_stays_on_record(self):
        answer = native.TextRows.answer(400, 50).replace('"predicted_n": 128', '"predicted_n": 129')
        cell = self.marked_chat(answer, "iteration-1-output-budget-exceeded")
        self.assertEqual((cell["status"], cell["n"]), ("run-ended", 0))
        self.assertIn("output-budget-exceeded", cell["run_ended"])

    def test_an_unregistered_backend_stays_on_record(self):
        def change(launch, k, console, meta):
            return console.replace(native.NVIDIA, "Intel(R) Graphics"), meta
        records = self.marked_row(TASK_LIST.strip().splitlines()[1], change, 2)
        self.assertEqual(len(records), 2)
        for record in records:
            self.assertEqual(record["conditions"]["protocolFlags"], ["backend-not-registered"])
            self.assertEqual(len(record["conditions"]["launchPasses"]), 5)
            self.assertNotIn("decodeTokensPerSecond", record["metrics"])

    def test_an_empty_chat_has_no_records_or_decoded_text(self):
        row = f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file={native.GGUF} context-tokens=2048 runs=2"
        week, state, run, _, _ = self.fetched_list([row])
        session = week.record(state, run, self.tmp)
        self.assertFalse(session["admitted"])
        self.assertIn("run 1", session["gate_deferred"][0]["verdict"])
        campaign = pathlib.Path(run["campaign"])
        self.assertEqual(list(campaign.glob("*.jsonl")), [])
        self.assertEqual(list(campaign.glob("decoded/*")), [])
        self.assertTrue((campaign / "host-logs/one/r00_run1.log").exists())

    def test_a_bad_console_is_measured_again(self):
        self.schedule["devices"][KEY]["parts"].pop()
        self.write()
        path = self.pc / "consoles/llama-cpu-decode.txt"
        saved = path.read_bytes()
        path.write_text("")
        self.fire()
        self.assertEqual(len(self.records()), 1, self.said())
        session, = self.sessions().values()
        self.assertEqual([d["row"] for d in session["gate_deferred"]], [CHAT_LIST.strip().splitlines()[1]])
        path.write_bytes(saved)
        self.fire()
        self.assertEqual(self.ledger()[-1]["reason"], "1 of 1 row")
        self.assertEqual(len(self.records()), 2)

    def test_a_stopped_list_says_what_it_left(self):
        self.schedule["devices"][KEY]["parts"].pop(0)
        self.write()
        job = self.pause_at("r00_run1")
        next(self.pc.glob("bench/week-*/logs/*/job.log")).with_name("job.stop").touch()
        self.as_they_come()
        self.assertEqual(job.wait(timeout=240 * SLOW), 5, "no row was whole yet")
        self.no_trace()
        self.assertRegex(self.ledger()[-1]["reason"], "^no row gave a record: job.stop is in the log folder;")

    def test_a_run_whose_time_passes_while_it_waits_is_left_out(self):
        job = (self.repo / "windows" / "run_job.ps1").read_text(encoding="utf-8")
        rule = "".join(re.search(rf"^function {name}\b.*?}}\n(?=\n)", job, re.S | re.M)[0] for name in ("Get-LeftReason", "Invoke-Undisturbed"))
        script = self.tmp / "wait.ps1"
        script.write_text(rule + """
function Say($x) { }
function Test-NeedsEngines($x) { $false }
function Wait-GpuRest($x, $name) { }
function Wait-Alone([switch]$Engines, $Minutes) { "" }
function Get-StopReason { if ($script:n++) { "the time of -StopAt (12:30) has passed" } else { "" } }
function Invoke-Run { throw $script:words }
$LogDir, $Repeats, $WindowsWaited = "/nowhere", 2, (New-Object Diagnostics.Stopwatch)
$n = 0; $words = "stopped before r00_run1: the time has passed"
"a:$(Invoke-Undisturbed @{ id = 'r00' } 0 1 60)"
$n = 0; $words = "an engine that is not there"
try { "b:$(Invoke-Undisturbed @{ id = 'r00' } 0 1 60)" } catch { "b threw:$_" }
""", encoding="utf-8")
        got = subprocess.run([PWSH, "-NoProfile", "-File", str(script)], capture_output=True, text=True, timeout=60 * SLOW)
        self.assertEqual(got.stdout.split("\n")[:2], ["a:the time was up", "b threw:an engine that is not there"], got.stderr)

    def threads_of(self, suffix, rows, text, clean=None):
        """The two CPU rows with these numbers and this file, as one list by hand -> ({arm: its records' thread fields}, the log)."""
        path = self.repo / "logs" / "dashboard-job" / f"{KEY}-cpu-threads.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is not None:
            path.write_text(text, encoding="utf-8")
        litert, llama = (ln for ln in TASK_LIST.splitlines() if "backend=cpu" in ln or "llama.cpp" in ln and "backend" not in ln)
        (self.repo / "matrices" / f"{suffix}.cells").write_text(f"{litert} {rows[0]}\n{llama} {rows[1]}\n", encoding="utf-8")
        self.fire(KEY, "--cells", f"matrices/{suffix}.cells", "--suffix", suffix)
        got = {}
        for (campaign, _), recs in self.records().items():
            if suffix in campaign:
                for r in recs:
                    c = r["conditions"]
                    got.setdefault(r["runtime"], set()).add((c["threads"], c.get("threadsPrompt"), tuple(c["threadsAsked"].values()),
                                                             ",".join(c.get("protocolFlags") or []), "promptTokensPerSecond" in r["metrics"]))
        return got, path

    def test_a_file_says_other_threads_for_one_run(self):
        # the stand-in's logs state 4 threads for LiteRT-LM, 12 for llama-bench's prompt and 4 for its reply
        said = {"litert-lm-cpu": {(4, None, (4, 4), "", True)}, "llama.cpp": {(4, 12, (12, 4), "", True)}}
        form = '{"schema":"windows-cpu-threads.v1","litert-lm":4,"llama.cpp":{"prompt":12,"reply":4}}'
        got, path = self.threads_of("won", ("threads=2", "threads=2 threads-prompt=2"), form)
        self.assertEqual(got, said, self.said())
        self.assertIn(f"CPU threads: LiteRT-LM 4, llama.cpp 12 for the prompt and 4 for the reply, for this run ({path.name})", self.said())
        self.assertFalse(path.exists(), "it was for one run")
        self.assertEqual([p.read_text(encoding="utf-8") for p in path.parent.glob(f"{KEY}-weeks/*/cpu-threads.json")], [form])

    def test_a_broken_threads_file_changes_nothing(self):
        said = {"litert-lm-cpu": {(4, None, (4, 4), "", True)}, "llama.cpp": {(4, 12, (12, 4), "", True)}}
        got, path = self.threads_of("broken", ("threads=4", "threads=4 threads-prompt=12"), '{"schema":"windows-cpu-threads.v1","litert-lm":64}')
        self.assertEqual(got, said, self.said())
        self.assertIn(f"CPU threads: the rows' own numbers: {path.name} is not used, litert-lm is 64, not a whole number from 1 to 16", self.said())
        self.assertTrue(path.exists(), "nobody used it")

    def test_a_row_left_out_under_a_threads_file_is_taken_again(self):
        form = '{"schema":"windows-cpu-threads.v1","litert-lm":4,"llama.cpp":{"prompt":12,"reply":4}}'
        took = self.repo / "logs" / "dashboard-job" / f"{KEY}-seconds.json"
        took.parent.mkdir(parents=True, exist_ok=True)
        rows = native.rwm.load_rows([self.repo / "matrices" / "b.cells"])
        known = {row.stem: {"launches": 4 if row.two_launch else 2, "seconds": 4, "longest": 2} for row in rows}
        long = next(row.stem for row in rows if (row.runtime, row.backend) == ("llama.cpp", ""))    # this one cannot end by then
        took.write_text(json.dumps({**known, long: {"launches": 2, "seconds": 40000, "longest": 20000}}), encoding="utf-8")
        numbers = ("threads=2", "threads=2 threads-prompt=2")
        got, _ = self.threads_of("open", numbers, form)
        self.assertEqual((set(got), self.ledger()[-1]["reason"][:24]), ({"litert-lm-cpu"}, "1 of 2 rows; 1 left out "), self.said())
        took.write_text(json.dumps(known), encoding="utf-8")
        got, _ = self.threads_of("open", numbers, form)
        self.assertEqual(self.ledger()[-1]["reason"], "1 of 1 row", "the row's numbers were the file's, it is a row of this list all the same")
        self.assertEqual(got["llama.cpp"], {(4, 12, (12, 4), "", True)})
        self.threads_of("open", numbers, None)
        self.assertRegex(self.ledger()[-1]["reason"], "^nothing pending: ")

    # ------------------------------------------------------------ the PC is in use

    def look(self):
        """run_week.ps1 -Do look, over a week's folder of its own."""
        week = self.pc / "bench" / "look"
        week.mkdir(exist_ok=True)
        for name in ("run_week.ps1", "run_job.ps1"):
            shutil.copy2(self.repo / "windows" / name, week / name)
        standin.replace_functions(week / "run_job.ps1")
        facts = {"markMaxAgeMinutes": 120, "minFreeMemoryGiB": 12, "minFreeCommitGiB": 16, "wslBusyPercent": 5, "quietCpuPercent": 25,
                 "quietGpuMiB": 800, "wslDropCache": True, "settleSeconds": 1,
                 "label": self.label, "busyFile": str(self.mark), "activeDir": str(self.share / "active"), "wslDistro": "linux",
                 "wslMark": str(self.linux_mark)}
        (week / "week.json").write_text(json.dumps(facts), encoding="utf-8")
        got = subprocess.run([str(self.pc / "bin" / "powershell.exe"), "-NoProfile", "-File", str(week / "run_week.ps1"), "-WeekDir",
                              str(week), "-Do", "look"], env=self.env(), capture_output=True, text=True, timeout=60 * SLOW)
        self.assertEqual(got.returncode, 0, got.stderr)
        return got.stdout.strip().splitlines()[-1]

    def test_its_repository_is_its_own_in_a_git_worktree(self):
        """A copy of a worktree's .git file would take the scratch commit to the branch that is checked out there."""
        def git(where, *words):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *words], cwd=where, capture_output=True,
                                  text=True, check=True).stdout
        main, tree, self.repo = self.tmp / "main", self.tmp / "tree", self.tmp / "scratch"
        for folder in (main, self.repo):
            folder.mkdir()
        (main / "a.txt").write_text("a", encoding="utf-8")
        git(main, "init", "-q")
        git(main, "add", "-A")
        git(main, "commit", "-qm", "first")
        git(main, "worktree", "add", "-q", str(tree))
        self.top_files(tree)
        self.own_repository()
        self.assertEqual((git(tree, "log", "--format=%s"), git(self.repo, "log", "--format=%s")), ("first\n", "t\n"))

    def test_what_free_means(self):
        self.assertEqual(self.look(), "FREE")
        old = time.time() - 3 * 3600
        note = self.share / "active" / "other.txt"
        for path in (self.mark, note):
            path.write_text("other-user 10:00\n a build", encoding="utf-8")
            self.assertEqual(self.look(), f"NOTFREE taken: {path.name}: other-user 10:00 a build")
            os.utime(path, (old, old))
            self.assertEqual(self.look(), "FREE", "a mark three hours old is nobody's")
        self.note.write_text(self.own_mark, encoding="utf-8")
        self.assertEqual(self.look(), "FREE", "our own mark is not another's")
        for name, value, word in (("free-gib", "8", "memory: 8 GiB free, 12 needed"),
                                  ("free-commit-gib", "10.2", "commit memory: 10.2 GiB free, 16 needed"), ("cpu", "60", "processors at 60 %"),
                                  ("gpu-mib", "3000", "3000 MiB of the NVIDIA memory")):
            (self.scene / name).write_text(value, encoding="utf-8")
            self.assertRegex(self.look(), f"^NOTFREE .*{re.escape(word)}")
            (self.scene / name).unlink()
        (self.scene / "wsl-percent").write_text("40", encoding="utf-8")
        self.assertEqual(self.look(), "FREE", "a Linux that is not running computes nothing")
        (self.scene / "wsl-running").touch()
        self.assertRegex(self.look(), "^NOTFREE .*the Linux on it is busy: 40 %")
        (self.scene / "free-gib").write_text("8", encoding="utf-8")
        self.look()
        self.assertFalse((self.pc / "drops.log").exists(), "a look changes nothing")
        (self.scene / "free-gib").unlink()
        (self.scene / "wsl-running").unlink()
        (self.scene / "wsl-machine").touch()
        self.assertRegex(self.look(), "^NOTFREE .*the Linux on it is busy: 100 %", "its machine is there and the list does not name it")

    def test_the_linux_gives_its_memory_back(self):
        """An engine does not load without commit memory, and the files that a Linux read hold it: they go before the lists, and
        only when nobody computes there and nobody else's mark is set."""
        self.facts["wsl_drop_cache"] = True
        (self.scene / "wsl-running").touch()
        (self.scene / "free-commit-gib").write_text("10.2", encoding="utf-8")
        drops = self.pc / "drops.log"
        (self.scene / "wsl-percent").write_text("40", encoding="utf-8")
        self.not_free("the Linux on it is busy: 40 %")
        self.assertFalse(drops.exists())
        (self.scene / "wsl-percent").unlink()
        self.mark.write_text("other-user 10:00 a build", encoding="utf-8")
        self.not_free("taken: busy.txt: other-user")
        self.assertFalse(drops.exists())
        self.mark.unlink()
        self.schedule["devices"][KEY]["start_within_minutes"] = 3 * SLOW
        self.write()
        self.fire(KEY, "--cells", "matrices/b.cells", "--suffix", "memory", "--trial")
        self.assertEqual(self.ledger()[-1]["reason"], "6 of 6 rows")
        self.assertEqual([s.get("trial") for name, s in self.sessions().items() if "memory" in name], [True])
        self.assertEqual(len(drops.read_text(encoding="utf-8").splitlines()), 2, "to have enough, and once the marks are set")
        log = max(self.pc.glob("bench/week-*/job.log")).read_text(encoding="utf-8")
        self.assertIn("gave back its file cache: memory 24 -> 24 GiB free, commit 10.2 -> 30", log)

    def not_free(self, words, minutes=0.3):
        self.schedule["devices"][KEY]["start_within_minutes"] = minutes * SLOW
        self.write()
        self.fire(rc=3)
        row = self.ledger()[-1]
        self.assertEqual((row["verdict"], row["campaign"]), ("BUSY", ""))
        self.assertIn(words, row["reason"])
        self.assertIn("the next try by itself", row["reason"])
        self.assertEqual((self.records(), self.sessions()), ({}, {}))
        self.assertFalse(self.note.exists() or self.linux_mark.exists() or (self.repo / "logs" / "dashboard-job" / f"{KEY}-week.json").exists())

    def test_the_pc_is_held(self):
        self.mark.write_text("other-user 10:00 a build", encoding="utf-8")
        self.not_free("the PC was not free (taken: busy.txt: other-user 10:00 a build): nothing ran, no mark is left")
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "other-user 10:00 a build")
        self.assertFalse(self.hold.exists())

    def test_this_host_uses_the_pc(self):
        self.hold.write_text("another tool\n", encoding="utf-8")
        for n in range(1, 4):
            self.not_free("held: another tool", 0.05)
            self.assertEqual("a person gives the PC a free window" in self.ledger()[-1]["reason"], n > 2)
        self.assertEqual(self.hold.read_text(encoding="utf-8"), "another tool\n")
        self.hold.unlink()
        self.facts["in_use"] = ["sh", "-c", "echo a row of the queue; exit 1"]
        self.not_free("in use: a row of the queue", 0.05)
        self.assertFalse(self.hold.exists() or (self.pc / "ssh.log").exists())

    def test_the_hold_is_only_ours_to_give_back(self):
        until = datetime.datetime(2026, 12, 29, 12, 30)
        text = windows_week.take_hold(self.hold, until)
        self.assertRegex(text, r"^edge-llm-bench weekly Windows run \(pid \d+\) until=2026-12-29T12:30\n$")
        self.assertIsNone(windows_week.take_hold(self.hold, until), "never over a hold that is there")
        self.hold.write_text("another tool\n", encoding="utf-8")
        self.assertFalse(windows_week.give_hold(self.hold, text))
        self.assertEqual(self.hold.read_text(encoding="utf-8"), "another tool\n")
        self.hold.write_text(text, encoding="utf-8")
        self.assertTrue(windows_week.give_hold(self.hold, text))
        self.assertFalse(self.hold.exists())

    def test_a_full_disk_leaves_the_pc_free(self):
        real, before = os.fdopen, sorted(self.hold.parent.iterdir())

        def full(fd, *words, **kinds):
            real(fd, "w").close()
            raise OSError(28, "No space left on device")
        with mock.patch.object(windows_week.os, "fdopen", full), self.assertRaises(OSError):
            windows_week.take_hold(self.hold, datetime.datetime.now())
        self.assertEqual(sorted(self.hold.parent.iterdir()), before)
        self.assertTrue(windows_week.take_hold(self.hold, datetime.datetime.now()))

    def test_a_week_that_never_got_there_is_forgotten(self):
        logs = self.repo / "logs" / "dashboard-job"
        logs.mkdir(parents=True, exist_ok=True)
        text = "edge-llm-bench weekly Windows run (pid 1) until=2026-12-01T12:30\n"
        self.hold.write_text(text, encoding="utf-8")
        (logs / f"{KEY}-week.json").write_text(json.dumps({"id": "20261201-083000", "started": "2026-12-01 08:30:00",
                                                          "release": "2026-12-01T12:30", "runs": [], "hold": text}), encoding="utf-8")
        self.facts["in_use"] = ["sh", "-c", "exit 1"]
        self.not_free("in use", 0.05)       # its hold went first, then this firing's own question was asked
        self.assertFalse(self.hold.exists() or (self.pc / "ssh.log").exists())

    def test_a_third_firing_with_one_cause_waits_for_a_person(self):
        logs = self.repo / "logs" / "dashboard-job"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / f"{KEY}-tries.json").write_text(json.dumps({"cause": "failed", "count": 3, "since": "2026-12-01"}), encoding="utf-8")
        self.write()
        self.fire(rc=5)
        self.assertIn("waits for a person since 2026-12-01", self.ledger()[-1]["reason"])
        self.assertFalse((self.pc / "ssh.log").exists())

    def test_a_firing_the_host_slept_through_is_late(self):
        at = lambda text: datetime.datetime.fromisoformat(text)      # 2026-12-29 is a Tuesday
        for now, late in (("2026-12-29T08:30", False), ("2026-12-29T09:20", False), ("2026-12-29T10:00", True), ("2026-12-30T08:30", True)):
            self.assertEqual(windows_week.Week.late(at(now), ["tue 08:30"]), late, now)

    def test_the_task_goes_first_in_a_week_with_a_release(self):
        import argparse
        real = json.loads((ROOT / "ops" / "dashboard-v1" / "schedule.json").read_text(encoding="utf-8"))["devices"]["winpc"]
        self.assertEqual([p["tag"] for p in real["parts"] if p.get("first_with_release")], ["task"])
        chat, task = self.repo / "matrices" / "a.cells", self.repo / "matrices" / "b.cells"
        parts = [{"tag": "chat", "cells": str(chat)}, {"tag": "task", "cells": str(task), "first_with_release": True}]
        dev = {**self.schedule["devices"][KEY], "identifier": "A laptop with no session", "parts": parts}
        week = windows_week.Week({**self.schedule, "devices": {KEY: dev}}, KEY, dev, argparse.Namespace(device="auto", cells=None, part=None))
        order = lambda: [run["tag"] for run in week.runs_pending("2026-12-29")]
        self.assertEqual(order(), ["chat", "task"])
        line = chat.read_text(encoding="utf-8").strip().splitlines()[-1]
        chat.write_text(f"{line}\n{line} beside=b99999\n", encoding="utf-8")
        self.assertEqual(order(), ["task", "chat"])

    def test_the_lists_take_turns(self):
        """Another list goes first every week, over the turn of the year too, and both slots of a week keep to one order."""
        import argparse
        parts = [{"tag": "chat", "cells": str(self.repo / "matrices" / "a.cells")},
                 {"tag": "task", "cells": str(self.repo / "matrices" / "b.cells"), "first_with_release": True}]
        def first(monday, **more):
            dev = {**self.schedule["devices"][KEY], "identifier": "A laptop with no session", "parts": parts, **more}
            week = windows_week.Week({**self.schedule, "devices": {KEY: dev}}, KEY, dev, argparse.Namespace(device="auto", cells=None, part=None))
            with mock.patch.object(windows_week.dj, "week_start", return_value=monday.astimezone()):
                return week.runs_pending("x")[0]["tag"]
        mondays = [datetime.datetime(2026, 12, 21) + datetime.timedelta(weeks=n) for n in range(5)]
        self.assertEqual([first(m, parts_take_turns=True) for m in mondays], ["task", "chat", "task", "chat", "task"])
        self.assertEqual([first(m) for m in mondays], ["chat"] * 5, "only where schedule.json says so")
        # a release beside the pinned one: its part goes first in every week
        chat = self.repo / "matrices" / "a.cells"
        line = chat.read_text(encoding="utf-8").strip().splitlines()[-1]
        chat.write_text(f"{line}\n{line} beside=b99999\n", encoding="utf-8")
        self.assertEqual([first(m, parts_take_turns=True) for m in mondays], ["task"] * 5)

    def test_an_npu_row_takes_its_own_runtime(self):
        """A release's dispatch library loads the OpenVINO it was built for: that folder, or the row is left out with the reason."""
        import argparse
        cells = self.tmp / "npu.cells"
        npu = next(ln for ln in windows_week.windows_rows(ROOT / "matrices" / "dashboard-windows-v1.cells") if "backend=npu" in ln)
        cells.write_text(f"{npu}\n{npu} beside=v9.9.9\n", encoding="utf-8")
        dev = self.schedule["devices"][KEY]
        pins = native.rwm.load_litert_pins()
        label = json.loads((ROOT / "windows" / "engine-pins.json").read_text(encoding="utf-8"))["windows_pins"]["litert-lm"]
        now = datetime.datetime.now()
        for n, (named, paths, refused) in enumerate((("", ["openvino"], [f"{npu} beside=v9.9.9"]), ("openvino-v9.9.9", ["openvino", "openvino-v9.9.9"], []))):
            week = windows_week.Week(self.schedule, KEY, dev, argparse.Namespace(device=KEY, cells=str(cells), part=None, suffix=f"npu{n}"))
            week.log_dir, week.seconds_path = self.tmp, self.tmp / "seconds.json"
            state = week.new_state(week.runs_pending("2026-12-29"), "2026-12-29", now)
            state["id"] = f"npu-{n}"
            new = {**pins[label], "openvino_dir": named}
            with mock.patch.object(native.rwm, "load_litert_pins", lambda: {**pins, "v9.9.9": new}), \
                    mock.patch.dict(os.environ, {"BENCH_WINDOWS_ROOT": "C:\\b"}):
                folder = week.compose(state, {**self.facts, "root": "C:\\b"}, now, now)
            job = json.loads(next(folder.glob("jobs/*/job.json")).read_text(encoding="utf-8"))
            self.assertEqual({launch["env"]["Path"] for launch in job["launches"]}, {f"C:\\b\\engines\\{p};%PATH%" for p in paths})
            self.assertEqual(list(state["runs"][0]["refused"]), refused)
            for why in state["runs"][0]["refused"].values():
                self.assertIn("the NPU row of LiteRT-LM v9.9.9 needs the OpenVINO runtime its dispatch library was built for", why)

    PAIR = [f"windows llama.cpp ggml-org/gemma-4-E2B-it-GGUF short-chat backend=cuda file=gemma-4-E2B-it-Q4_0.gguf context-tokens=2048 runs=3 "
            f"drafter={half} drafter-file=mtp-gemma-4-E2B-it-Q4_0.gguf" for half in ("off", "on")]

    PAIR_FILES = [{"repo": "ggml-org/gemma-4-E2B-it-GGUF", "file": name, "bytes": len(name), "sha256": hashlib.sha256(name.encode()).hexdigest(),
                   "revision": digit * 40} for name, digit in (("gemma-4-E2B-it-Q4_0.gguf", "a"), ("mtp-gemma-4-E2B-it-Q4_0.gguf", "b"))]

    def test_a_pair_needs_the_helper_models_file_too(self):
        """Both halves name the helper model's file: the PC gets it like the model's own, and without an entry neither half goes."""
        plain = self.PAIR[0].split(" drafter=")[0]
        own, helper = self.PAIR_FILES
        cells = self.tmp / "pair.cells"
        cells.write_text("\n".join([plain, *self.PAIR]) + "\n", encoding="utf-8")
        pins = windows_week.read_json(native.rwm.PINS_PATH)["windows_pins"]
        now = datetime.datetime.now()
        for name, files, refused in (("all", [own, helper], []), ("no-helper", [own], self.PAIR), ("no-model", [helper], [plain, *self.PAIR])):
            with self.subTest(files=name), mock.patch.object(windows_week, "model_files", lambda files=files: files), \
                    mock.patch.dict(os.environ, {"BENCH_WINDOWS_ROOT": "C:\\b"}):
                week = windows_week.Week({}, KEY, self.schedule["devices"][KEY], None)
                week.log_dir, week.seconds_path = self.tmp, self.tmp / "seconds.json"
                run = {"cells": str(cells), "tag": "test", "invocation": "one"}
                state = dict(id=f"pair-{name}", runs=[run], llama_tag=pins["llama.cpp"], litert_label=pins["litert-lm"])
                if name == "no-model":
                    with self.assertRaisesRegex(windows_week.End, "no entry for any row"):
                        week.compose(state, self.facts, now, now)
                else:
                    folder = week.compose(state, self.facts, now, now)
                    doc = windows_week.read_json(folder / "week.json")
                    self.assertEqual([(m["name"], m["bytes"], m["url"].split("/resolve/")[1]) for m in doc["models"]],
                                     [(f["file"], f["bytes"], f"{f['revision']}/{f['file']}") for f in files])
                    launches = windows_week.read_json(folder / "jobs/one/job.json")["launches"]
                    self.assertEqual({x.get("drafterFile") for x in launches}, {None, helper["file"]} if name == "all" else {None})
                self.assertEqual(list(run["refused"]), refused)
                for row, why in run["refused"].items():
                    lost = [f["file"] for f in (own, helper) if f not in files and (f is own or "drafter-file=" in row)]
                    self.assertEqual(why, f"windows/model-files.json has no entry for {' and '.join(lost)}")

    def test_a_pair_is_left_out_while_its_helper_model_cannot_be_had(self):
        own, helper = self.PAIR_FILES
        for f in self.PAIR_FILES:
            (self.pc / "models" / f["file"]).write_text(f["file"], encoding="utf-8")
        self.files["files"] += self.PAIR_FILES
        self.files_path.write_text(json.dumps(self.files), encoding="utf-8")
        other = windows_week.windows_rows(self.repo / "matrices" / "a.cells")[0]
        (self.repo / "matrices" / "c.cells").write_text("\n".join([other, *self.PAIR]) + "\n", encoding="utf-8")
        self.schedule["devices"][KEY].update(files_at="19:30", parts=[{"tag": "pair", "cells": "matrices/c.cells"}])
        self.write()
        self.fire("auto", "--only", KEY, "--evening-send")
        self.assertRegex(self.ledger()[-1]["reason"], ": 3 model files and 2 engines on the PC as registered$")
        (self.pc / "models" / helper["file"]).unlink()
        self.fire("auto", "--only", KEY, "--evening-send", rc=windows_week.dj.EXIT_DEVICE)
        self.assertRegex(self.ledger()[-1]["reason"], rf": 1 cannot be had, 2 of 3 rows would be left out: {re.escape(helper['file'])} \(\S+ gave nothing, ")
        self.fire()
        self.no_trace()
        session, = self.sessions().values()
        self.assertEqual([d["row"] for d in session["gate_deferred"]], self.PAIR, self.said())
        for d in session["gate_deferred"]:
            self.assertIn(f"{helper['file']} gave nothing", d["verdict"])
        self.assertEqual({name.split("_")[0] for _, name in self.records()}, {"litert-lm-cpu"})

    def test_another_takes_it_at_the_same_moment(self):
        # Setting the marks asks whether Linux is running. Have the other user arrive on that call.
        note = self.share / "active" / "other.txt"
        wsl = self.pc / "bin/wsl.exe"
        standin.script(wsl, f"""#!/bin/bash
if [[ -f "{self.mark}" && ! -e "$STANDIN/scene/taken" ]]; then
    echo "other-user 10:00" > "{note}"
    touch "$STANDIN/scene/taken"
fi
""" + wsl.read_text())
        job = self.start("auto", "--only", KEY)
        self.until(lambda: "waiting for the host: taken: other.txt: other-user 10:00" in self.said())
        self.assertFalse(self.mark.exists() or self.note.exists())
        self.assertFalse(self.running()(), "nothing runs while the other holds it")
        note.unlink()
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.no_trace()

    # ------------------------------------------------------------ disturbed runs, Windows' own work

    def test_a_disturbed_run_is_made_again(self):
        self.one_by_one()
        job = self.start("auto", "--only", KEY)
        self.ends("r00_run1")
        self.until(self.running("r00_run2 start"))
        with open(self.pc / "ssh.log", "a", encoding="utf-8") as fh:
            fh.write(datetime.datetime.now().isoformat() + "\n")
        self.ends("r00_run2")
        self.until(self.running("r00_run2 disturbed: 1 SSH connection inside it"))
        self.ends("r00_run2", times=2)
        self.until(self.running("r01-1-prefill_run1 start"))
        (self.scene / "indexer").touch()
        self.ends("r01-1-prefill_run1")
        self.until(self.running("r01-1-prefill_run1 disturbed: Windows' search indexer beside it"))
        self.until(self.running("r01-1-prefill_run1 put off: Windows' search indexer at work"))
        self.until(self.running("r01-2-decode_run1 put off"))
        (self.scene / "indexer").unlink()
        self.as_they_come()
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.no_trace()
        self.assertEqual([r["reason"] for r in self.ledger()], ["2 of 2 rows, 2 disturbed runs made again", "6 of 6 rows"], self.said())
        campaign = self.ledger()[0]["campaign"]
        chat = {k[1].split("_")[0]: v for k, v in self.records().items() if k[0] == campaign}
        aside = "disturbed/r00_run2-1.log"
        login = "1 SSH connection inside it"
        runs = self.assert_litert_launches(chat["litert-lm-cpu"], ["r00_run1.log", aside, "r00_run2.log"],
                                          [True, False, False], campaign)
        self.assertEqual([x.get("madeAgainFor") for x in runs], [None, login, None])
        self.assertEqual([x["sshConnections"]["accepted"] for x in runs], [0, 1, 0])
        self.assertEqual(["repeated" in x for x in runs], [False, False, True])
        self.assert_repeated(runs[-1], (aside, login))

        llama = chat["llama.cpp"]
        self.assertEqual(len({r["id"] for r in llama}), 3)
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in llama], [False] * 3)
        launches = [r["conditions"]["launches"] for r in llama]
        self.assertEqual([[x["phase"] for x in pair] for pair in launches], [["prefill", "decode"]] * 2 + [["prefill"]])
        prompt = [pair[0] for pair in launches]
        reply = [pair[1] for pair in launches[:2]]
        aside = "disturbed/r01-1-prefill_run1-1.log"
        indexer = "Windows' search indexer beside it"
        self.assert_launch_logs([(x["rawLog"], x["startedAt"]) for x in prompt],
                                [aside, "r01-1-prefill_run1.log", "r01-2-prefill_run1.log"], campaign)
        self.assert_launch_logs([(x["rawLog"], x["startedAt"]) for x in reply],
                                ["r01-1-decode_run1.log", "r01-2-decode_run1.log"], campaign)
        self.assertEqual([x.get("madeAgainFor") for x in prompt + reply], [indexer, None, None, None, None])
        self.assertEqual(["repeated" in x for x in prompt + reply], [False, True, False, False, False])
        self.assert_repeated(prompt[1], (aside, indexer))
        self.assertIsNone(llama[-1]["metrics"].get("decodeTokensPerSecond"))

    def test_a_file_on_its_way_to_a_phone_disturbs(self):
        """It passes through adb.exe and the network with no connection to the PC: the run is made again once it is through."""
        self.one_by_one()
        job = self.start(KEY, "--cells", "matrices/b.cells", "--suffix", "moved")
        for run, scene, inside, beside in (
                ("r00_run1", "adb", r"adb\.exe at work \(\d+ s of a processor\) inside it", r"adb\.exe at work"),
                ("r00_run2", "network", r"the network busy \(\d+ MB\) inside it", "the network busy")):
            self.until(self.running(f"{run} start"))
            (self.scene / scene).touch()
            self.ends(run)
            self.until(self.running(re.compile(f"{run} disturbed: {inside}")))
            self.until(self.running(re.compile(f"waiting: {beside}")))
            (self.scene / scene).unlink()
            self.ends(run, times=2)
        self.as_they_come()
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.assertEqual(self.ledger()[-1]["reason"], "6 of 6 rows, 2 disturbed runs made again")
        cpu = next(v for (_, name), v in self.records().items() if name.startswith("litert-lm-cpu_"))
        adb, network = "disturbed/r00_run1-1.log", "disturbed/r00_run2-1.log"
        runs = self.assert_litert_launches(cpu, [adb, "r00_run1.log", network, "r00_run2.log"],
                                          [True, False, False, False])
        self.assertEqual(["repeated" in x for x in runs], [False, True, False, True])
        self.assertEqual([x["sshConnections"]["accepted"] for x in runs], [0] * 4)
        for earlier, last, log, field in ((runs[0], runs[1], adb, "adbCpuSeconds"), (runs[2], runs[3], network, "networkMB")):
            work = earlier["otherWork"][field]
            self.assertGreater(work, 0)
            reason = (f"adb.exe at work ({work:g} s of a processor) inside it" if field == "adbCpuSeconds"
                      else f"the network busy ({work:g} MB) inside it")
            self.assertEqual(earlier["madeAgainFor"], reason)
            self.assert_repeated(last, (log, reason))
            self.assertEqual(last["otherWork"], {"adbCpuSeconds": 0, "networkMB": 0})

    def test_a_record_names_the_engines_and_windows_own_programs_only(self):
        words = f"""$ast = [Management.Automation.Language.Parser]::ParseFile('{ROOT / "windows" / "run_job.ps1"}', [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({{ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] }}, $false)) {{
    if ($f.Name -in 'Get-TopProcesses', 'Get-PublicName', 'Get-GpuEngineUsers') {{ . ([scriptblock]::Create($f.Extent.Text)) }}
}}
$script:n = 0
function Start-Sleep {{ }}
function Get-Process($Id, $ErrorAction) {{
    $script:n++
    @(@(1, 'System', 0.1), @(2, 'program-a', 0.5), @(3, 'llama-bench', 2), @(4, 'llama-benchmark-notes', 0.3)) | Where-Object {{ -not $Id -or $_[0] -eq $Id }} |
        ForEach-Object {{ [pscustomobject]@{{ Id = $_[0]; ProcessName = $_[1]; CPU = $_[2] * $script:n }} }}
}}
function Get-CimInstance {{
    foreach ($e in @(2, 60), @(1, 5)) {{ [pscustomobject]@{{ Name = "pid_$($e[0])_luid_0x0_eng_0"; UtilizationPercentage = $e[1] }} }}
}}
(Get-TopProcesses) -join '; '
Get-GpuEngineUsers"""
        got = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", words], capture_output=True, text=True, timeout=60 * SLOW)
        self.assertEqual(got.stdout.split("\n")[:2], ["llama-bench 2; other 0.5; other 0.3; System 0.1", "other 60 %, System 5 %"], got.stderr)

    def test_a_run_beside_a_program_at_work_is_made_again(self):
        """No connection, no transfer, no memory gone, and quiet right before the run and after it: only the program's own time tells."""
        self.one_by_one()
        job = self.start(KEY, "--cells", "matrices/b.cells", "--suffix", "working")
        self.until(self.running("r00_run1 start"))
        (self.scene / "working").write_text("6", encoding="utf-8")
        self.ends("r00_run1")
        self.until(self.running(re.compile(r"r00_run1 disturbed: other programs used [\d.]+ cores inside it")))
        (self.scene / "working").unlink()
        self.as_they_come()
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        reason = self.ledger()[-1]["reason"]
        self.assertRegex(reason, "^6 of 6 rows, [12] disturbed runs? made again$")
        count = int(reason.split()[4])
        records = self.records()
        cpu = next(v for (_, name), v in records.items() if name.startswith("litert-lm-cpu_"))
        aside = [f"disturbed/r00_run1-{n}.log" for n in range(1, count + 1)]
        runs = self.assert_litert_launches(cpu, aside + ["r00_run1.log", "r00_run2.log"], [True] + [False] * (count + 1))
        attempts = []
        for log, x in zip(aside, runs[:count]):
            self.assertNotIn("repeated", x)
            cores = x["othersInside"]["cores"]
            self.assertGreaterEqual(cores, 4)
            why = f"other programs used {str(cores).removesuffix('.0')} cores inside it"
            self.assertEqual(x["madeAgainFor"], why)
            attempts.append((log, why))
        self.assert_repeated(runs[-2], *attempts)
        self.assertFalse({"madeAgainFor", "repeated"} & runs[-1].keys())
        kept = [c["othersInside"]["cores"] for v in records.values() for r in v if (c := r["conditions"]).get("othersInside")
                and "madeAgainFor" not in c]
        self.assertTrue(len(kept) >= 6 and max(kept) < 4, kept)
        self.assertIn("program-a", (self.pc / "bench" / "others-at-work.log").read_text(encoding="utf-8"))
        public = [p for p in (self.repo / "results" / "raw").rglob("*") if p.is_file() and b"program-a" in p.read_bytes()]
        self.assertEqual(public, [], "whose program it was stays on the PC")

    def test_a_run_that_lost_its_memory_is_made_again(self):
        """Another program takes memory during a run. The record says so and the retry waits for memory."""
        read = lambda: (self.pc / "free-gib.read").read_text(encoding="utf-8")
        self.one_by_one()
        job = self.start(KEY, "--cells", "matrices/b.cells", "--suffix", "memory")
        self.until(self.running("r00_run1 start"))
        (self.scene / "free-gib").write_text("0.6", encoding="utf-8")
        self.until(lambda: read() == "0.6")
        self.ends("r00_run1")
        self.until(self.running("r00_run1 disturbed: free memory down to 0.6 GiB inside it"))
        self.until(self.running("waiting: memory at 0.6 GiB free, 12 needed"))
        (self.scene / "free-gib").write_text("13", encoding="utf-8")
        self.ends("r00_run1", times=2)
        self.until(self.running("r00_run2 start"))
        (self.scene / "free-gib").write_text("5", encoding="utf-8")       # the engine's own share: above the floor
        self.until(lambda: read() == "5")
        self.ends("r00_run2")
        (self.scene / "free-gib").unlink()
        self.as_they_come()
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.assertEqual(self.ledger()[-1]["reason"], "6 of 6 rows, 1 disturbed run made again")
        cpu = next(v for (_, name), v in self.records().items() if name.startswith("litert-lm-cpu_"))
        aside = "disturbed/r00_run1-1.log"
        runs = self.assert_litert_launches(cpu, [aside, "r00_run1.log", "r00_run2.log"], [True, False, False])
        why = "free memory down to 0.6 GiB inside it"
        self.assertEqual([x.get("madeAgainFor") for x in runs], [why, None, None])
        self.assertEqual(["repeated" in x for x in runs], [False, True, False])
        self.assert_repeated(runs[1], (aside, why))
        memory = [x["freeMemoryGiB"] for x in runs]
        self.assertEqual([(m["start"], m["lowest"]) for m in memory], [(24, 0.6), (13, 13), (13, 5)])
        self.assertGreater(min(m["reads"] for m in memory), 0)

    def test_the_slot_begins_after_the_phones(self):
        """This PC also sends the phones their files and carries their sittings: its slot is half an hour after the last one's end."""
        schedule = json.loads((ROOT / "ops" / "dashboard-v1" / "schedule.json").read_text(encoding="utf-8"))
        clock = lambda text: int(text[:2]) * 60 + int(text[3:])
        phones = [clock(d["release_by"]) for d in schedule["devices"].values() if d["platform"] == "android" and d.get("release_by")]
        slots = [clock(s["at"]) for s in schedule["slots"] if s.get("only") == "winpc"]
        self.assertTrue(phones and slots)
        self.assertGreaterEqual(min(slots), max(phones) + 30)

    def test_a_row_disturbed_to_the_end_waits_for_the_next_slot(self):
        self.one_by_one()
        job = self.start("auto", "--only", KEY)
        for run in self.runs_in_order(job):
            if run.startswith("r01-"):     # a connection inside every run of the second row
                with open(self.pc / "ssh.log", "a", encoding="utf-8") as fh:
                    fh.write(datetime.datetime.now().isoformat() + "\n")
        self.as_they_come()
        self.assertEqual(job.returncode, 0, self.said())
        self.no_trace()
        first = self.ledger()[0]["reason"]
        self.assertRegex(first, r"^1 of 2 rows; 1 left out \(\d+ SSH connections? inside it\): the next try by itself \w+ \d\d-\d\d \d\d:\d\d$")
        session = next(s for n, s in self.sessions().items() if "-chat-" in n)
        self.assertEqual([d["row"] for d in session["gate_deferred"]], [CHAT_LIST.strip().splitlines()[1]])
        self.fire()
        self.assertEqual([r["reason"] for r in self.ledger()[2:]], ["1 of 1 row"])
        self.assertIn("-rerun-windows", self.ledger()[-1]["campaign"])
        self.fire()
        self.assertEqual(self.ledger()[-1]["reason"], "nothing pending this week: every row has its records")

    def test_the_npu_is_busy(self):
        (self.scene / "npu").write_text("31", encoding="utf-8")
        self.fire()
        self.no_trace()
        reasons = [r["reason"] for r in self.ledger()]
        self.assertEqual(reasons[0], "2 of 2 rows")
        self.assertRegex(reasons[1], r"^5 of 6 rows; 1 left out \(GPU and NPU engines at 31 % \(\w+ 31 %\)\): the next try")
        self.assertNotIn("litert-lm-gpu-igpu", {k[1].split("_")[0] for k in self.records()})
        (self.scene / "npu").unlink()
        self.fire()
        self.assertEqual(self.ledger()[-1]["reason"], "1 of 1 row")
        self.assertEqual({k[1].split("_")[0] for k in self.records() if "-rerun-" in k[0]}, {"litert-lm-gpu-igpu"})

    def test_a_row_of_the_npu_waits_for_it_to_the_end(self):
        (self.scene / "npu").write_text("31", encoding="utf-8")
        job = self.pause_at("r05-2-decode_run1")
        self.assertTrue(self.running("r02_run2 put off: GPU and NPU engines at 31 %")(), self.said())
        (self.scene / "npu").unlink()
        self.as_they_come()
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.assertEqual([r["reason"] for r in self.ledger()], ["2 of 2 rows", "6 of 6 rows"])

    # ------------------------------------------------------------ one side goes away

    def test_this_host_goes_away(self):
        job = self.pause_at("r00_run2")
        os.killpg(job.pid, signal.SIGKILL)
        job.wait()
        self.assertTrue(self.hold.exists() and self.mark.exists())
        # another host's firing meanwhile: one week at a time, and the running one keeps its marks
        mine, state = self.hold.read_text(encoding="utf-8"), self.repo / "logs" / "dashboard-job" / f"{KEY}-week.json"
        week = state.read_text(encoding="utf-8")
        self.hold.unlink()
        state.unlink()
        self.fire(rc=3)
        self.assertIn("another week is running on this host", self.ledger()[-1]["reason"])
        self.assertTrue(self.mark.exists() and self.note.exists(), self.said())
        (self.repo / "logs" / "dashboard-job" / "ledger.tsv").unlink()
        state.write_text(week, encoding="utf-8")
        self.hold.write_text(mine, encoding="utf-8")
        self.as_they_come()
        done = self.pc / "bench" / ("week-" + json.loads(week)["id"]) / "job.done"
        self.assertEqual(self.until(lambda: done.exists() and done.read_text(encoding="utf-8"), 200), "OK", self.said())
        self.until(lambda: not self.pc_processes(), 20)
        self.assertFalse(self.mark.exists() or self.note.exists(), "the PC takes its marks away by itself")
        self.assertEqual(self.ledger(), [])
        # the shared firing that night; as soon as it has read its code a post moves the checkout under it
        job, said = self.start("auto"), self.repo / "logs" / "dashboard-job"
        def loaded():
            return any(windows_week.dj.LEFTOVER_LOADED in p.read_text(encoding="utf-8") for p in said.glob("*-leftover-windows.log"))
        self.until(lambda: loaded() or job.poll() is not None)
        self.assertTrue(loaded(), self.said())
        for path in [*self.repo.glob("scripts/*.py"), *self.repo.glob("android/bench/*.py")]:
            path.write_text("raise SystemExit('this code came with a move of the checkout')\n", encoding="utf-8")
        job.wait(timeout=240 * SLOW)
        self.until(lambda: len(self.own_lines()) > 1 and not (said / f"{KEY}-week.json").exists())
        self.assertNotIn("build_summary", "".join(p.read_text(encoding="utf-8") for p in said.glob("*.log")))   # the post's work
        # the other firing's connections may have fallen into a run, which was then made again
        self.assertEqual([re.sub(r", \d+ disturbed runs? made again$", "", r["reason"]) for r in self.own_lines()
                          if "goes on by itself" not in r["reason"]],
                         ["2 of 2 rows", "6 of 6 rows"], self.said())
        self.no_trace()

    def test_the_pc_restarts(self):
        job = self.pause_at("r02_run1")
        (self.scene / "down").touch()
        self.end_processes()
        self.until(lambda: not self.pc_processes())
        self.as_they_come()
        self.until(lambda: "SSH session 2 ended:" in self.said())
        self.assertTrue(self.mark.exists(), "a restart leaves the marks")
        (self.scene / "down").unlink()
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.no_trace()
        reasons = [r["reason"] for r in self.ledger()]
        self.assertTrue(reasons[0].startswith("2 of 2 rows; the PC: FAILED the host restarted"), reasons)
        self.assertRegex(reasons[1], r"^2 of 6 rows; 4 left out \((run \d did not run \(no job.done\)(; )?)+\)")
        self.fire()
        self.assertEqual(self.ledger()[-1]["reason"], "4 of 4 rows")

    def test_the_pc_gives_no_answer_when_the_slot_starts(self):
        # The first attempt is scp. Each retry starts with ssh to remove a partial copy.
        ssh = self.pc / "bin-near/ssh"
        standin.script(ssh, '#!/bin/bash\necho retry >> "$STANDIN/retries"\n' + ssh.read_text())
        (self.scene / "down").touch()
        job = self.start("auto", "--only", KEY)
        self.until(lambda: "does not take the week's folder (scp: exit 255: ssh: connect to host pc port 22: Operation timed out)" in self.said())
        retries = self.pc / "retries"
        self.until(lambda: retries.exists() and len(retries.read_text().splitlines()) >= 2)
        self.assertIsNone(job.poll(), "it asks again")
        (self.scene / "down").unlink()
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.no_trace()
        self.assertEqual([r["reason"] for r in self.ledger()], ["2 of 2 rows", "6 of 6 rows"])
        self.assertEqual(self.said().count("does not take the week's folder"), 1, "said once, not at every try")

    def finished_week(self):
        week, state, run, _, _ = self.fetched_list([TASK_LIST.strip().splitlines()[0]])
        week.state_path = self.tmp / f"{KEY}-week.json"
        week.tries_path = self.tmp / "tries.json"
        state.update(sent=True, hold=windows_week.take_hold(self.hold, datetime.datetime.now()))
        week.save(state)
        return week, state, run

    def test_the_hold_stays_until_the_pc_answers(self):
        week, state, _ = self.finished_week()
        until = datetime.datetime.now() + datetime.timedelta(hours=1)
        state["release"] = until.isoformat()
        week.save(state)
        with mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "fetch") as fetch, \
                mock.patch.object(windows_week, "give_hold") as give:
            for answer, error in ((OSError, OSError), (KeyboardInterrupt, KeyboardInterrupt), (None, windows_week.End)):
                with mock.patch.object(week, "attend", side_effect=answer, return_value=None), self.assertRaises(error):
                    week.close(state, until)
            with mock.patch.object(week, "attend", return_value="OK"), \
                    mock.patch.object(windows_week.tempfile, "TemporaryDirectory", side_effect=KeyboardInterrupt), \
                    self.assertRaises(KeyboardInterrupt):
                week.close(state, until)
            fetch.assert_not_called()
            give.assert_not_called()
            self.assertEqual(windows_week.read_json(week.state_path), state)

    def test_a_failed_post_note_keeps_the_week(self):
        week, state, run = self.finished_week()
        week.rebuild = False
        dj, replace = windows_week.dj, os.replace
        def fail(src, dst):
            if pathlib.Path(dst).name == f"{KEY}-post.json":
                raise OSError("full")
            replace(src, dst)
        with mock.patch.multiple(dj, ROOT=str(self.repo), LOG_DIR=str(self.tmp), NO_POST=False, _LOCKS={}), \
                mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "attend", return_value="OK"), \
                mock.patch.object(week, "fetch", return_value=self.tmp), mock.patch.object(week, "line"), \
                mock.patch.object(dj, "post_sitting") as post:
            with mock.patch.object(os, "replace", fail), self.assertRaises(windows_week.End):
                week.close(state, None)
            self.assertEqual(windows_week.read_json(week.state_path), state)
            self.assertFalse(self.hold.exists())
            post.assert_not_called()
            self.assertEqual(week.close_left(windows_week.read_json(week.state_path), None), 0)
            self.assertEqual(post.call_args.args[1], [run["campaign"]])
            self.assertFalse(week.state_path.exists())
            dj._unlock(f".post.lock.{KEY}")

    def test_a_failed_fetch_gives_the_hold_back(self):
        week, state, run = self.finished_week()
        week.rebuild = False
        with mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "attend", return_value="OK"), \
                mock.patch.object(week, "fetch", side_effect=[subprocess.CalledProcessError(1, "scp"), self.tmp]), \
                mock.patch.object(windows_week.dj, "NO_POST", True), mock.patch.object(week, "line"):
            with self.assertRaises(windows_week.End) as error:
                week.close(state, None)
            self.assertEqual(error.exception.code, windows_week.dj.EXIT_DEVICE)
            self.assertFalse(self.hold.exists())
            self.assertEqual(windows_week.read_json(week.state_path), state)
            self.hold.write_text("another job")
            self.assertEqual(week.close_left(windows_week.read_json(week.state_path), None), 0)
            self.assertEqual(self.hold.read_text(), "another job")
            self.assertFalse(week.state_path.exists())
            self.assertTrue((pathlib.Path(run["campaign"]) / "host-logs/one/r00_run1.json").exists())

    def test_a_summary_wait_leaves_only_the_post(self):
        import argparse
        week, state, run = self.finished_week()
        windows_week.write_json(week.tries_path, dict(cause="no answer", count=3, since=week.day))
        run["campaign"] = "results/raw/done-windows"
        dj = windows_week.dj
        args = argparse.Namespace(device="auto", dry_run=False, no_post=False)
        with mock.patch.object(windows_week, "ROOT", self.repo), \
                mock.patch.multiple(dj, ROOT=str(self.repo), LOG_DIR=str(self.tmp), NO_POST=False, _LOCKS={}), \
                mock.patch.object(windows_week, "host_facts", return_value=self.facts) as laptop, \
                mock.patch.object(week, "environment"), mock.patch.object(week, "attend", return_value="OK"), \
                mock.patch.object(week, "fetch", return_value=self.tmp), mock.patch.object(week, "line"), \
                mock.patch.object(dj, "open_log"), mock.patch.object(dj, "phone_gate_env", return_value={}), \
                mock.patch.object(dj, "post_sitting") as post:
            week.save(state)
            with mock.patch.object(dj, "host_stage", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                week.close(state, None)
            post.assert_not_called()
            self.assertFalse(week.state_path.exists())
            self.assertFalse(week.tries_path.exists())
            session = windows_week.read_json(self.repo / run["campaign"] / "SESSION.json")
            self.assertTrue(session["admitted"])
            self.assertEqual(dj.owed_posts(KEY), [dict(dirs=[run["campaign"]], extra=[], tries=0)])
            dj._unlock(f".post.lock.{KEY}")
            laptop.reset_mock()
            windows_week.leftover(self.schedule, args)
            laptop.assert_not_called()
            self.assertEqual(post.call_args.args[1], [run["campaign"]])

    def test_the_night_leaves_a_busy_disabled_or_exhausted_post_alone(self):
        import argparse
        import fcntl
        dj = windows_week.dj
        args = argparse.Namespace(device="auto", dry_run=False, no_post=False)
        campaign = "results/raw/done-windows"
        (self.repo / campaign).mkdir()
        owed = dict(dirs=[campaign], extra=[], tries=0)
        lock = self.tmp / f".post.lock.{KEY}"
        with mock.patch.multiple(dj, ROOT=str(self.repo), LOG_DIR=str(self.tmp), NO_POST=False, _LOCKS={}), \
                mock.patch.object(dj, "open_log"), mock.patch.object(dj, "post_sitting") as post, \
                mock.patch.object(dj, "phone_gate_env", return_value={}) as gate:
            dj._write_owed(KEY, [owed])
            with lock.open("a+") as other:
                fcntl.flock(other, fcntl.LOCK_EX)
                windows_week.leftover(self.schedule, args)
                post.assert_not_called()
            with mock.patch.object(dj, "NO_POST", True):
                windows_week.leftover(self.schedule, args)
                post.assert_not_called()
            self.assertEqual(dj.owed_posts(KEY), [owed])
            used = dict(owed, tries=dj.POST_TRIES)
            dj._write_owed(KEY, [used])
            windows_week.leftover(self.schedule, args)
            post.assert_not_called()
            gate.assert_not_called()
            self.assertEqual(dj.owed_posts(KEY), [used])
            self.assertFalse(dj._LOCKS)

    def test_what_a_broken_copy_left_on_the_pc_goes_first(self):
        (self.scene / "cut").touch()
        self.fire()
        self.assertIn("does not take the week's folder (scp: exit 255: scp: Connection closed)", self.said())
        self.assertEqual([r["reason"] for r in self.ledger()], ["2 of 2 rows", "6 of 6 rows"])
        self.no_trace()

    def test_the_pc_gives_no_answer_until_the_start_is_too_late(self):
        self.schedule["devices"][KEY]["start_within_minutes"] = 0.1 * SLOW
        self.write()
        (self.scene / "down").touch()
        self.fire(rc=5)
        self.assertRegex(self.ledger()[-1]["reason"], r"^the PC did not take the week's folder \((scp|ssh pc): exit 255: ssh: connect to host pc port 22: Operation timed out\): nothing ran there")
        self.assertFalse(self.hold.exists())

    def test_the_pc_stays_away(self):
        end = datetime.datetime.now() + datetime.timedelta(seconds=75 * SLOW)
        self.schedule["devices"][KEY]["release_by"] = f"{end + datetime.timedelta(seconds=59):%H:%M}"
        self.write()
        job = self.pause_at("r00_run2")
        (self.scene / "down").touch()
        self.end_processes()
        self.until(lambda: not self.pc_processes())
        self.as_they_come()
        self.assertEqual(job.wait(timeout=240 * SLOW), 5, self.said())
        row = self.ledger()[-1]
        self.assertRegex(row["reason"], "^the PC gave no answer until .* its records are fetched at the next firing")
        self.assertFalse(self.hold.exists(), "its time is over: the hold goes back")
        self.assertTrue(self.mark.exists())
        self.fire("auto")       # still away that night: said, and tried again at the next firing
        self.assertEqual([r["verdict"] for r in self.own_lines()], ["DEVICE", "DEVICE"], self.said())
        self.assertRegex(self.own_lines()[-1]["reason"], "^the PC gave no answer until ")
        # it is back, and another works on it with the same engines
        theirs = self.share / "active" / "other.txt"
        theirs.write_text("other-user 10:00 its runs", encoding="utf-8")
        engine = self.pc / "bench" / "engines" / "litert-v0.21.0" / "litert_lm_advanced_main_windows.exe"
        preference = self.pc / "registry" / str(engine).replace("/", "_")
        preference.write_text("GpuPreference=1;", encoding="utf-8")
        run = subprocess.Popen([str(engine)], executable="/bin/cat", stdin=subprocess.PIPE)
        self.addCleanup(run.wait)
        self.addCleanup(run.stdin.close)
        (self.scene / "down").unlink()
        self.fire("auto")
        self.assertTrue(run.poll() is None and preference.exists() and theirs.exists(), "another's work goes on")
        run.kill()
        run.wait()
        preference.unlink()
        self.no_trace()
        self.assertRegex(self.own_lines()[-1]["reason"], "^no row gave a record|^\\d of 2 rows", self.said())

    def test_only_the_driver_is_ended(self):
        job = self.pause_at("r01_run2")
        log = next(self.pc.glob("bench/week-*/job.log")).read_text(encoding="utf-8")
        os.kill(int(re.search(r"pid (\d+)", log)[1]), signal.SIGKILL)
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.no_trace()
        self.assertIn("the PC: FAILED its process was ended", self.ledger()[-1]["reason"])

    def test_the_driver_and_its_list_are_ended(self):
        job = self.pause_at("r00_run1")
        lines = subprocess.run(["ps", "-ww", "-eo", "pid=,args="], capture_output=True, text=True, check=True).stdout.splitlines()
        ours = [int(ln.split()[0]) for ln in lines if str(self.pc / "bench" / "week-") in ln and "-Do guard" not in ln and "powershell" not in ln
                and ("run_job.ps1" in ln or "-Do run" in ln)]
        self.assertEqual(len(ours), 2, lines)
        for pid in ours:
            os.kill(pid, signal.SIGKILL)
        self.assertEqual(job.wait(timeout=240 * SLOW), 5, self.said())
        self.no_trace()      # the engine that was left alone too
        self.assertIn("the PC: FAILED its process was ended", self.ledger()[-1]["reason"])

    def test_a_late_heartbeat_leaves_time_for_the_last_session(self):
        week = windows_week.Week(self.schedule, KEY, self.schedule["devices"][KEY], None)
        # The host woke up more than a whole session late. The PC answers at once.
        until = datetime.datetime.now() - datetime.timedelta(minutes=windows_week.LAST_WORD + 1)
        done = "FAILED the week's processes were ended"
        with mock.patch.object(week, "remote", return_value="week"), \
                mock.patch.object(windows_week.ex, "ssh_stream", side_effect=[["ALIVE"], ["CLOSED " + done, "JOBDONE " + done]]):
            self.assertEqual(week.attend({}, until), done)

    def test_the_week_and_its_guard_are_ended(self):
        end = datetime.datetime.now() + datetime.timedelta(seconds=75 * SLOW)
        self.schedule["devices"][KEY]["release_by"] = f"{end + datetime.timedelta(seconds=59):%H:%M}"
        self.write()
        job = self.pause_at("r00_run2")
        lines = subprocess.run(["ps", "-ww", "-eo", "pid=,args="], capture_output=True, text=True, check=True).stdout.splitlines()
        for ln in lines:        # all but the open session
            if str(self.pc) in ln and " -File " in ln and " -Text " not in ln:
                with contextlib.suppress(ProcessLookupError):       # one of them may end by itself after ps listed it
                    os.kill(int(ln.split()[0]), signal.SIGKILL)
        self.assertTrue(self.mark.exists())
        job.wait(timeout=240 * SLOW)
        self.assertIn("asked once more", self.said())
        self.no_trace()

    def test_a_list_goes_on_from_where_it_was_cut(self):
        took = self.repo / "logs" / "dashboard-job" / f"{KEY}-seconds.json"
        took.parent.mkdir(parents=True, exist_ok=True)
        rows = native.rwm.load_rows([self.repo / "matrices" / "b.cells"])
        known = {row.stem: {"launches": 4 if row.two_launch else 2, "seconds": 4, "longest": 2} for row in rows}
        long = rows[1].stem      # a row that cannot end by then does not start; a shorter one after it does
        took.write_text(json.dumps({**known, long: {"launches": 2, "seconds": 40000, "longest": 20000, "passes": windows_week.passes_of(rows[1])}}), encoding="utf-8")
        words = (KEY, "--cells", "matrices/b.cells", "--suffix", "again")
        self.fire(*words)
        self.no_trace()
        self.assertRegex(self.ledger()[-1]["reason"], r"^5 of 6 rows; 1 left out \(not enough time left: it takes 66\d min, 2\d\d were left\): "
                         "the same command again takes what is left")
        self.assertNotIn("r01_run1 start", next(self.pc.glob("bench/week-*/logs/*/job.log")).read_text(encoding="utf-8"))
        took.write_text(json.dumps(known), encoding="utf-8")
        self.fire(*words)
        self.assertEqual(self.ledger()[-1]["reason"], "1 of 1 row")
        self.assertNotIn("build_summary exit", self.said(), "a heavy step for whoever commits the folders, not for this run")
        both = self.records()
        self.assertEqual(sorted(name for _, name in both), sorted(f"{row.stem}.jsonl" for row in rows), "each row once, over the two sessions")
        self.fire(*words)
        self.assertRegex(self.ledger()[-1]["reason"], "^nothing pending: every row of matrices/b.cells has its records under --suffix again")
        self.assertEqual(len(self.records()), len(both))

    def test_a_list_from_outside_the_checkout_is_named_without_its_folder(self):
        import argparse
        week = object.__new__(windows_week.Week)
        names = {}
        for cells in ("matrices/b.cells", str(ROOT / "matrices" / "b.cells"), "../elsewhere/night.cells", "matrices/../../elsewhere/night.cells",
                      "/elsewhere/night.cells", "..night.cells"):
            week.args = argparse.Namespace(cells=cells)
            names[cells] = week.list_by_hand()
        self.assertEqual(list(names.values()), ["matrices/b.cells"] * 2 + ["night.cells"] * 3 + ["..night.cells"])

    def test_an_open_row_takes_its_other_release_along(self):
        cuda, cpu, alone = (f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF {native.TASK}{more} runs=2 file={native.GGUF}" for more in (" backend=cuda", "", " backend=gpu"))
        rows = [cuda, f"{cuda} beside=b99999", cpu, f"{cpu} beside=b99999", alone]
        gone = alone.replace("0.6B", "4B")      # a row that no list has any more
        pins = mock.patch.object(windows_week.rwm, "load_pins", lambda: self.pins["llama.cpp"])
        pins.start()
        self.addCleanup(pins.stop)
        self.assertEqual(windows_week.with_pairs([rows[1]], rows), [rows[1]], "no program of that release is registered: left out again")
        for flavor in ("cpu", "cuda"):
            pin = next(p for p in self.pins["llama.cpp"].values() if p["flavor"] == flavor and p["tag"] == self.pins["windows_pins"]["llama.cpp"])
            self.pins["llama.cpp"][f"b99999-win-{flavor}-x64"] = dict(pin, tag="b99999")
        for left, taken in (([f"{cuda} beside=b99999"], rows[:2]), ([cpu], rows[2:4]), ([alone], [alone]), ([alone, cuda], [*rows[:2], alone]),
                            ([gone], [gone]), ([], [])):
            with self.subTest(left=left):
                self.assertEqual(windows_week.with_pairs(left, rows), taken)

    def timing_list(self, rows):
        week = windows_week.Week({}, KEY, self.schedule["devices"][KEY], None)
        week.log_dir, week.seconds_path = self.tmp, self.tmp / "seconds.json"
        cells = self.tmp / "rows.cells"
        cells.write_text("\n".join(rows) + "\n", encoding="utf-8")
        run = {"cells": str(cells), "pause": 10, "tag": "test", "invocation": "one"}
        pins = windows_week.read_json(native.rwm.PINS_PATH)["windows_pins"]
        state = dict(id="test", runs=[run], llama_tag=pins["llama.cpp"], litert_label=pins["litert-lm"])
        return week, state, week.plan_of(cells, state)

    def launches(self, week, state):
        now = datetime.datetime.now()
        with mock.patch.dict(os.environ, {"BENCH_WINDOWS_ROOT": self.facts["root"]}):
            folder = week.compose(state, self.facts, now, now)
        return windows_week.read_json(folder / "jobs/one/job.json")["launches"]

    def test_both_releases_allow_time_for_the_slower_one(self):
        rows = windows_week.windows_rows(ROOT / "matrices/dashboard-windows-native-v1.cells")
        week, state, plan = self.timing_list(rows[3:5])
        for row, seconds in zip(plan.rows, (60, 10)):
            for k in range(1, row.runs + 1):
                for _, name in row.run_logs(k):
                    windows_week.write_json(self.tmp / f"{name}.json", {"elapsedSeconds": seconds})
        for order in (plan.rows, plan.rows[::-1]):
            week.learn(plan, order, self.tmp)
            self.assertEqual([week.takes(row, 10)[0] for row in plan.rows], [85, 35])
            self.assertEqual(week.minutes(state["runs"]), [8.5, 8.5])
        launches = self.launches(week, state)
        self.assertEqual(len({x["group"] for x in launches}), 1)
        self.assertEqual({(x["seconds"], x["longest"]) for x in launches}, {(85, 85)})

    def test_time_from_another_file(self):
        rows = windows_week.windows_rows(ROOT / "matrices/dashboard-windows-v1.cells")
        week, state, plan = self.timing_list(rows[3:7])
        pin, beside, gpu, _ = plan.rows
        def took(seconds):
            return dict(seconds=seconds, launches=1, longest=seconds, passes=5)
        name = pin.stem.replace("ggml-org", "old")
        windows_week.write_json(week.seconds_path, {pin.stem: dict(launches=1, seconds=5, longest=5)})
        for row in (pin, beside):
            self.assertIsNone(week.takes(row, 30))
        history = {name + "+five-pass": took(50), name.replace("old", "other") + "+four-pass": took(60),
                   name.replace("0.6B", "1.7B"): took(500), name.replace("short-chat", "another"): took(500)}
        windows_week.write_json(week.seconds_path, history)
        self.assertEqual(week.takes(pin, 10), (85, 85))
        self.assertIsNone(week.takes(gpu, 10))
        launches = self.launches(week, state)
        self.assertEqual(len({x["group"] for x in launches}), 2)
        self.assertEqual([x.get("seconds") for x in launches], [85] * 6 + [None] * 8)
        cells = self.tmp / "pair.cells"
        cells.write_text("\n".join(rows[3:5]) + "\n", encoding="utf-8")
        with mock.patch.object(windows_week.dj, "log") as log:
            self.assertEqual(week.minutes([dict(cells=str(cells), pause=10)], report=True), [4.25, 4.25])
        self.assertIn("8.5 min estimated from another file", log.call_args.args[0])
        history[beside.stem + "+four-pass"] = took(10)
        windows_week.write_json(week.seconds_path, history)
        self.assertEqual(week.takes(pin, 10), (35, 35))
        history[pin.stem + "+four-pass"] = took(20)
        windows_week.write_json(week.seconds_path, history)
        self.assertEqual(week.takes(beside, 10), (35, 35))

    def test_a_launch_of_more_passes_takes_longer(self):
        """The time a row took is of launches with the passes of that day: with more of them now it is not enough."""
        import argparse
        rows = native.rwm.load_rows([ROOT / "matrices" / "dashboard-windows-native-v1.cells"])
        litert, llama = (next(r for r in rows if r.runtime == rt and not r.passes) for rt in ("litert-lm", "llama.cpp"))
        chat = next(r for r in native.rwm.load_rows([ROOT / "matrices" / "dashboard-windows-v1.cells"]) if r.runtime == "litert-lm" and not r.passes)
        dev = self.schedule["devices"][KEY]
        week = windows_week.Week(self.schedule, KEY, dev, argparse.Namespace(device=KEY, cells=None, part=None))
        week.seconds_path = self.tmp / "seconds.json"
        old = {"launches": 3, "seconds": 300, "longest": 120}
        more = 10 + windows_week.BESIDE_ENGINE
        def takes(row, now, **kept):
            week.seconds_path.write_text(json.dumps({r.stem: {**old, **kept} for r in (litert, llama, chat)}), encoding="utf-8")
            words = windows_week.rwm.lab_args
            with mock.patch.object(windows_week.rwm, "lab_args", side_effect=lambda *a, **k: [
                    f"--num_iterations={now}" if w.startswith("--num_iterations=") else w for w in words(*a, **k)]):
                return [s - more for s in week.takes(row, 10)]
        self.assertEqual(takes(litert, 2), [100, 120])
        self.assertEqual(takes(litert, 5), [250, 300])
        self.assertEqual(takes(litert, 5, passes=5), [100, 120])
        self.assertEqual(takes(litert, 2, passes=5), [100, 120], "never shorter: the load stays")
        self.assertEqual(takes(llama, 5), [100, 120])
        self.assertEqual(takes(chat, 2), [250, 300], "a short chat makes five passes now")
        self.assertEqual(takes(chat, 2, passes=5), [100, 120])

    def test_a_row_that_began_goes_on(self):
        """run_job.ps1's rule on the time, asked directly: the whole row before it starts, its next launch after that."""
        text = (self.repo / "windows" / "run_job.ps1").read_text(encoding="utf-8")
        rule = text[text.index("function Get-TimeLack"):]
        rule = rule[:rule.index("\n}\n") + 3]
        ask = """
function Get-GpuRest($Launch) { return 0 }
$launch = [pscustomobject]@{ group = "g"; seconds = 100; longest = 150 }
$other = [pscustomobject]@{ group = "h"; seconds = 9000; longest = 9000 }
$runs = @([pscustomobject]@{ launch = $launch; ran = $false }, [pscustomobject]@{ launch = $launch; ran = $false }, [pscustomobject]@{ launch = $launch; ran = $false },
          [pscustomobject]@{ launch = $other; ran = $false })
$stopTime = [DateTime]::UtcNow.AddSeconds(200)
"a:$(Get-TimeLack $runs[0] $runs)"
$runs[0].ran = $true
"b:$(Get-TimeLack $runs[1] $runs)"
$stopTime = [DateTime]::UtcNow.AddSeconds(100)
"c:$(Get-TimeLack $runs[2] $runs)"
$stopTime = [DateTime]::UtcNow.AddSeconds(400)
$runs[0].ran = $false
"d:$(Get-TimeLack $runs[0] $runs)"
$launch = [pscustomobject]@{ group = $null; seconds = $null }
"e:$(Get-TimeLack ([pscustomobject]@{ launch = $launch; ran = $false }) $runs)"
$unknown = [pscustomobject]@{ launch = [pscustomobject]@{ group = "g" }; ran = $false }
$runs += $unknown
"f:$(Get-TimeLack $runs[0] $runs)"
$stopTime = [DateTime]::UtcNow.AddSeconds(1)
"g:$(Get-TimeLack $unknown $runs)"
"h:$(Get-TimeLack $unknown @($unknown, $unknown))"
"""
        script = self.tmp / "rule.ps1"
        script.write_text(rule + ask, encoding="utf-8")
        got = subprocess.run([PWSH, "-NoProfile", "-File", str(script)], capture_output=True, text=True, timeout=60 * SLOW)
        self.assertEqual(got.stdout.splitlines(), ["a:not enough time left: it takes 5 min, 3 were left", "b:", "c:not enough time left: it takes 3 min, 1 were left",
                                                      "d:", "e:", "f:", "g:", "h:"], got.stderr)

    def test_the_time_is_up(self):
        (self.scene / "engine-seconds").write_text(str(10 * SLOW), encoding="utf-8")      # both lists together take over three minutes
        end = datetime.datetime.now() + datetime.timedelta(seconds=90 * SLOW)
        self.schedule["devices"][KEY]["release_by"] = f"{end + datetime.timedelta(seconds=59):%H:%M}"
        self.write()
        self.fire()
        self.no_trace()
        self.assertRegex(" | ".join(r["reason"] for r in self.ledger()), r"left out \(the time was up\)|did not start, the time was up")

    # ------------------------------------------------------------ what the PC lacks

    def test_the_lock_uses_the_remaining_wait(self):
        import argparse
        args = argparse.Namespace(device="auto", dry_run=False, no_post=True)
        dev = self.schedule["devices"][KEY]
        week = windows_week.Week(self.schedule, KEY, dev, args)
        week.state_path = self.tmp / "week.json"
        week.save(dict(id="check", files="list", sent=True))
        elapsed = 0

        def pause(seconds):
            nonlocal elapsed
            elapsed += seconds

        def stop(state):
            pause(1)
            week.files_wait -= 1
            return "OK"

        with mock.patch.object(windows_week, "Week", return_value=week), \
                mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.multiple(week, stop_files=stop, run=lambda: 0, environment=mock.Mock(), line=mock.Mock(), unbook=mock.Mock()), \
                mock.patch.multiple(windows_week.dj, device_lock=lambda key: 1 if elapsed < 32 else None, open_log=mock.Mock(), NO_POST=True), \
                mock.patch.multiple(time, sleep=pause, monotonic=lambda: elapsed):
            self.assertEqual(windows_week.firing(self.schedule, KEY, dev, args), 0)
        self.assertEqual((elapsed, week.files_wait), (32, 118))

    def test_an_upload_alone_never_starts_a_list(self):
        week, state, _ = self.finished_week()
        folder = self.pc / "bench/week-one"
        folder.mkdir()
        (folder / "run_week.ps1").write_text('New-Item "$PSScriptRoot/started" -ItemType File | Out-Null\n"JOBDONE NOTFREE started"')
        with mock.patch.object(windows_week, "host_facts", return_value=self.facts), mock.patch.object(week, "environment"), \
                mock.patch.object(week, "remote", return_value=str(folder)), mock.patch.dict(os.environ, self.env()):
            with contextlib.suppress(windows_week.End):
                week.close_left(state, datetime.datetime.now() + datetime.timedelta(minutes=1))
        self.assertFalse(week.state_path.exists() or self.hold.exists())
        self.assertEqual(len((self.pc / "ssh.log").read_text().splitlines()), 1)
        self.assertFalse((folder / "started").exists())
        # A driver the original sender already created must stop when it reaches Invoke-Week.
        self.assertTrue((folder / "stop.txt").is_file())

    def test_the_wait_does_not_move_the_latest_start(self):
        import argparse
        args = argparse.Namespace(device=KEY, release_by="none")
        week = windows_week.Week(self.schedule, KEY, dict(start_within_minutes=60), args)
        week.started_at -= datetime.timedelta(seconds=32)
        week.state_path = self.tmp / "week.json"
        with mock.patch.multiple(week, morning=lambda now: None, runs_pending=lambda date: ["list"],
                                 minutes=lambda *args, **kw: [], measure=mock.DEFAULT) as calls:
            week.run()
        _, _, release, latest, _ = calls["measure"].call_args.args
        self.assertEqual(latest, week.started_at + datetime.timedelta(hours=1))
        self.assertEqual(release, week.started_at + datetime.timedelta(hours=4))

    def test_a_quiet_pc_after_the_latest_start(self):
        self.assertEqual(self.file_step("""
$week | Add-Member NoteProperty startBy ([DateTime]::UtcNow.AddSeconds(-1))
function Get-NotFree { "" }
function Set-Marks { throw "too late" }
Wait-Free
""", evening=False), ["the time was up"])

    def test_an_oversized_archive_starts_again(self):
        self.file_curl('''
    [ -s "$to" ] && exit 18
    printf abc > "$to"
''')
        self.assertEqual(self.file_step("""
$archive = Join-Path $week.engineDir "tool.zip.part"
[IO.File]::WriteAllText($archive, "abcd")
Get-Download $file $to $archive
[IO.File]::ReadAllText($to)
[IO.File]::WriteAllText($archive, "ab")
function Test-FreeSpace($To, $Bytes) { if ($Bytes -ne 1) { throw "disk reserve" } }
function Invoke-FileCurl { [IO.File]::AppendAllText($archive, "c") }
Get-Download $file $to $archive
[IO.File]::ReadAllText($to)
""", evening=False), ["abc", "abc"])

    def test_an_older_list_stops_during_a_silent_session(self):
        import threading
        week, state, _ = self.finished_week()
        state["release"] = (datetime.datetime.now() + datetime.timedelta(seconds=SLOW)).isoformat()
        stopped = threading.Event()

        def wait(*args):
            self.assertTrue(stopped.wait(30 * SLOW))
            self.assertFalse(self.hold.exists())
            return "STOPPED"

        with mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "attend", wait), \
                mock.patch.object(week, "stop_files", lambda s: stopped.set()), \
                mock.patch.object(week, "fetch", side_effect=OSError), self.assertRaises(windows_week.End):
            week.close_left(state, datetime.datetime.now() + datetime.timedelta(minutes=1))
        self.assertTrue(week.state_path.exists())

    def test_a_timer_at_the_end_cannot_take_the_next_hold(self):
        import threading
        week, state, _ = self.finished_week()
        state["release"] = (datetime.datetime.now() + datetime.timedelta(seconds=SLOW)).isoformat()
        read, resume, stopped = threading.Event(), threading.Event(), threading.Event()
        resumed = []
        main, original = threading.current_thread(), windows_week.hold_text

        def hold(path):
            text = original(path)
            if threading.current_thread() is not main:
                read.set()
                resumed.append(resume.wait(30 * SLOW))
            return text

        # The callback has read the old hold. Let it finish when close waits for it.
        # Without the join, fetch installs the new hold before the callback resumes.
        join = threading.Timer.join
        def finish(timer):
            resume.set()
            join(timer)

        def answer(*args):
            self.assertTrue(read.wait(30 * SLOW))
            return "OK"

        def fetch(*args):
            self.hold.write_text("another owner")
            resume.set()
            self.assertTrue(stopped.wait(30 * SLOW))
            raise OSError

        with mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "attend", answer), \
                mock.patch.object(threading.Timer, "join", finish), \
                mock.patch.object(windows_week, "hold_text", hold), mock.patch.object(week, "fetch", fetch), \
                mock.patch.object(week, "stop_files", lambda s: stopped.set()), self.assertRaises(windows_week.End):
            week.close(state, datetime.datetime.now() + datetime.timedelta(minutes=1))
        self.assertEqual(resumed, [True])
        self.assertEqual(original(self.hold), "another owner")

    def test_the_hold_ends_before_the_last_ssh_session(self):
        week, state, _ = self.finished_week()
        now = datetime.datetime.now()
        state["release"] = (now - datetime.timedelta(minutes=1)).isoformat()
        def heartbeat(*args):
            yield "RUNNING"
            self.assertFalse(self.hold.exists())
            yield "JOBDONE OK"
        with mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "remote", return_value="week"), \
                mock.patch.object(windows_week.ex, "ssh_stream", heartbeat), mock.patch.object(week, "fetch", side_effect=OSError), \
                self.assertRaises(windows_week.End):
            week.close(state, now + datetime.timedelta(minutes=5))

    def test_an_empty_end_file_is_not_a_finished_week(self):
        self.assertEqual(self.file_step("""
Write-Utf8 $LogPath 'started'
Write-Utf8 $DonePath ''
function Enter-Only { $true }
function Stop-Lists {}
""", start=True), ["CLOSED FAILED the host restarted, or the week's processes were ended"])

    def test_a_late_guard_keeps_the_new_weeks_marks(self):
        self.assertEqual(self.file_step("""
$Do = "guard"
$DriverPid = 2147483647
Write-Utf8 $DonePath ''
$week | Add-Member NoteProperty label 'bench'
$week | Add-Member NoteProperty busyFile $to
Write-Utf8 $to 'bench next week'
function Enter-Only { $false }
function Clear-Marks { 'cleared another week' }
""", start=True), [])

    def test_a_full_log_disk_does_not_keep_the_other_mark(self):
        self.assertEqual(self.file_step("""
$week | Add-Member NoteProperty label "bench"
$week | Add-Member NoteProperty busyFile $to
$week | Add-Member NoteProperty activeDir $WeekDir
$note = Join-Path $WeekDir "bench.txt"
foreach ($name in $to, $note) { Write-Utf8 $name "bench this week" }
$WarningPreference = "SilentlyContinue"
$LogPath = $WeekDir   # no log line can be written
try { Clear-Marks } catch {}
Test-Path -LiteralPath $to
Test-Path -LiteralPath $note
"""), ["False", "False"])

    def test_an_expired_week_cannot_take_the_host(self):
        self.assertEqual(self.file_step("""
$week.stopAt = [DateTime]::UtcNow.AddMinutes(-1)
function Start-Script {}
function Wait-Free { 'took the host' }
Invoke-Week
""", evening=False), ["NOTFREE the time was up"])

    def file_curl(self, body):
        standin.script(self.pc / "bin/curl.exe", """#!/bin/bash
while [ $# -gt 1 ]; do
  if [ "$1" = -o ]; then
    to=$2
""" + body + """
    exit 0
  fi
  shift
done
exit 22
""")

    def test_a_server_that_cannot_resume(self):
        self.file_curl('''
    [ -s "$to" ] && exit 33
    printf abc > "$to"
''')
        self.assertEqual(self.file_step("""
[IO.File]::WriteAllText($part, 'a')
Get-Download $file $to
[IO.File]::ReadAllText($to)
Test-Path -LiteralPath $part
"""), ["abc", "False"])

    def test_a_bad_prefix_does_not_cost_the_next_slot(self):
        self.file_curl('''
    if [ -s "$to" ]; then printf bc >> "$to"; else printf abc > "$to"; fi
''')
        self.assertEqual(self.file_step("""
[IO.File]::WriteAllText($part, 'x')
Get-Download $file $to
[IO.File]::ReadAllText($to)
""", evening=False), ["abc"])

    def test_a_slow_fetch_does_not_hold_the_pc(self):
        week, state, _ = self.finished_week()
        def fetch(*args):
            self.assertFalse(self.hold.exists())
            raise OSError("copy failed")
        with mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "attend", return_value="OK"), \
                mock.patch.object(week, "fetch", fetch), self.assertRaises(windows_week.End):
            week.close(state, datetime.datetime.now())
        self.assertEqual(windows_week.read_json(week.state_path), state)

    def test_the_last_launch_can_use_the_tail(self):
        week, state, _ = self.timing_list([TASK_LIST.strip().splitlines()[0]])
        release = datetime.datetime(2027, 1, 5, 12, 30)
        state["release"] = release.isoformat()
        with mock.patch.dict(os.environ, {"BENCH_WINDOWS_ROOT": self.facts["root"]}):
            folder = week.compose(state, self.facts, release - datetime.timedelta(hours=3), release - datetime.timedelta(minutes=3))
        spec = windows_week.read_json(folder / "week.json")
        self.assertEqual(spec["releaseAt"], windows_week.utc(release))
        self.assertGreater(spec["releaseAt"], spec["stopAt"])

    def test_a_displaced_evening_stops_retrying_the_transfer_and_start(self):
        week, state, _ = self.finished_week()
        state["files"] = "list"
        until = datetime.datetime.now() + datetime.timedelta(minutes=10)
        def take_over(seconds):
            week.save({"id": "morning"})

        week.save(state)
        with mock.patch.object(week, "remote", return_value="folder"), mock.patch.object(time, "sleep", take_over), \
                mock.patch.multiple(windows_week.ex, scp_up=mock.Mock(side_effect=[OSError("away"), None]),
                                    ssh=mock.DEFAULT) as calls:
            with self.assertRaises(windows_week.End):
                week.send(self.tmp, state, until)
            calls["ssh"].assert_not_called()

        week.save(state)
        wait = windows_week.ex.wait_job
        def ask(*args, **kwargs):
            return wait(*args, **kwargs, sleep=take_over)
        with mock.patch.object(week, "remote", return_value="folder"), mock.patch.object(windows_week.ex, "wait_job", ask), \
                mock.patch.object(windows_week.ex, "ssh_stream", side_effect=[["STARTED"], ["JOBDONE OK"]]) as ssh:
            with self.assertRaises(windows_week.End):
                week.attend(state, until)
            self.assertEqual(ssh.call_count, 1)

    def test_a_late_evening_cannot_drop_the_mornings_state(self):
        week, state, _ = self.finished_week()
        state.update(files="list", sent=True, release=week.started)
        week.save(state)
        dj = windows_week.dj
        morning = dict(id="morning", sent=True, hold="morning")
        def waiting(*args):
            # The sender is still alive but its SSH session has stopped answering.
            import fcntl
            with (self.tmp / f".job.lock.{KEY}").open("a+") as second:
                fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.hold.write_text(morning["hold"])
                week.save(morning)
            return "OK"
        with mock.patch.multiple(dj, LOG_DIR=str(self.tmp), _LOCKS={}), \
                mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "attend", waiting), \
                mock.patch.object(week, "fetch") as fetch:
            self.assertIsNone(dj.device_lock(KEY))
            try:
                with self.assertRaises(windows_week.End):
                    week.close(state, datetime.datetime.now())
            finally:
                dj._unlock(f".job.lock.{KEY}")
            fetch.assert_not_called()
            self.assertEqual(windows_week.read_json(week.state_path), morning)
            self.assertEqual(self.hold.read_text(), morning["hold"])

    def test_the_night_does_not_start_a_sent_evening(self):
        week, state, _ = self.finished_week()
        state["files"] = "list"
        week.save(state)
        with mock.patch.object(windows_week, "host_facts", return_value=self.facts), \
                mock.patch.object(week, "environment"), mock.patch.object(week, "stop_files", return_value="") as stop, \
                mock.patch.object(week, "attend", return_value="NOTFREE taken") as start:
            with contextlib.suppress(windows_week.End):
                week.close_left(state, datetime.datetime.now())
            start.assert_not_called()
            stop.assert_called_once_with(state)
            self.assertFalse(self.hold.exists() or week.state_path.exists())

    def test_morning_cancels_before_the_first_log_line(self):
        week, state, _ = self.finished_week()
        state["files"] = "list"
        folder = self.pc / "bench/week-one"
        folder.mkdir()
        with mock.patch.object(week, "remote", return_value=str(folder)), mock.patch.dict(os.environ, self.env()):
            self.assertEqual(week.stop_files(state), "")
        self.assertTrue((folder / "stop.txt").is_file())
        self.assertFalse((folder / "job.log").exists())

    def test_silence_after_a_late_heartbeat(self):
        week, state, _ = self.finished_week()
        now = datetime.datetime.now()
        until = now + datetime.timedelta(hours=2)
        elapsed = 0
        def answer(*args):
            nonlocal elapsed
            if elapsed == 0:
                yield "STARTED"
                elapsed = 7190
                yield "ALIVE"
            raise RuntimeError("away")
        class Clock(datetime.datetime):
            @classmethod
            def now(cls):
                return now + datetime.timedelta(seconds=elapsed)
        def pause(seconds):
            nonlocal elapsed
            elapsed += seconds
        wait = windows_week.ex.wait_job
        def ask(*args, **kwargs):
            return wait(*args, **kwargs, sleep=pause, clock=lambda: elapsed)
        with mock.patch.object(week, "remote", return_value="week"), mock.patch.object(windows_week.datetime, "datetime", Clock), \
                mock.patch.multiple(windows_week.ex, ssh_stream=answer, wait_job=ask), \
                mock.patch.object(windows_week.dj, "log"), contextlib.redirect_stdout(None):
            self.assertIsNone(week.attend(state, until))
        self.assertLessEqual(elapsed, 7200 + windows_week.LAST_WORD * 60 + windows_week.ex.WAIT_RECONNECT_SECONDS)

    def file_step(self, body, evening=True, start=False):
        """Run the PC's functions alone, with the stand-in's folders and no SSH session."""
        folder = self.pc / "week with spaces"
        folder.mkdir()
        windows_week.write_json(folder / "week.json", dict(filesOnly=evening, modelDir=str(self.pc / "models"),
                                                          engineDir=str(self.pc / "bench/engines"), parts=[]))
        shutil.copy2(self.repo / "windows/run_job.ps1", folder)
        script = folder / "step.ps1"
        code, switch, cases = (self.repo / "windows/run_week.ps1").read_text().partition("switch ($Do)")
        script.write_text(code + """
$fileEnd = [DateTime]::UtcNow.AddMinutes(5)
$week | Add-Member NoteProperty stopAt $fileEnd
$to = Join-Path $WeekDir "one model"
$part = "$to.part"
$file = @{ name = 'one model'; bytes = 3; url = 'stand-in'; sha256 = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad' }
function Start-Sleep {}
""" + body + (switch + cases if start else ""))
        got = subprocess.run([PWSH, "-NoProfile", "-File", str(script), "-WeekDir", str(folder), "-Do", "start" if start else "look"],
                             env={**self.env(), "PATH": str(self.pc / "bin") + ":" + os.environ["PATH"]},
                             text=True, capture_output=True, timeout=90 * SLOW)
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        return got.stdout.splitlines()

    def test_morning_keeps_a_short_resume(self):
        self.file_curl('''
    printf ab > "$to"
    echo "short read" >&2
    exit 18
''')
        self.assertEqual(self.file_step("""
[IO.File]::WriteAllText($part, "a")
try { Get-Download $file $to } catch { "not ready" }
Test-Path -LiteralPath $to
if (Test-Path -LiteralPath $part) { [IO.File]::ReadAllText($part) }
""", evening=False), ["not ready", "False", "ab"])

    def test_evening_without_a_job_folder(self):
        self.assertEqual(self.file_step("""
function Get-DiskFree { 53GB }
$week | Add-Member NoteProperty minFreeDiskGiB 45
$week.parts = @(@{weightBytes = 10GB; invocation = "missing"; tag = "cpu"})
$result = Get-NotReady
$result.disk.short / 1GB
$result.disk.rows
Test-Path (Join-Path $WeekDir jobs)
"""), ["2", "cpu (job details unavailable)", "False"])

    def test_required_download_before_optional_weights(self):
        self.assertEqual(self.file_step("""
function Get-DiskFree { 53GB }
$week | Add-Member NoteProperty minFreeDiskGiB 45
$week.parts = @(@{weightBytes = 10GB})
Test-FreeSpace $to 1GB
try { Test-FreeSpace $to 9GB } catch { "too large" }
""", evening=False), ["too large"])

    def test_resume_needs_space_only_for_the_missing_bytes(self):
        self.file_curl('''
    printf c >> "$to"
''')
        self.assertEqual(self.file_step("""
function Test-FreeSpace($To, $Bytes) { if ($Bytes -gt 1) { throw "disk reserve" } }
[IO.File]::WriteAllText($part, "ab")
Get-Download $file $to
[IO.File]::ReadAllText($to)
Test-Path -LiteralPath $part
"""), ["abc", "False"])

    def test_finished_part_needs_no_second_copy(self):
        self.assertEqual(self.file_step("""
$week.modelDir = $WeekDir
function Test-FreeSpace { throw "no room for a copy" }
[IO.File]::WriteAllText((Join-Path $WeekDir "another"), "abc")
[IO.File]::WriteAllText($part, "abc")
Install-Model $file
[IO.File]::ReadAllText($to)
Test-Path -LiteralPath $part
""")[-2:], ["abc", "False"])

    def test_morning_cannot_replace_a_locked_model(self):
        self.file_curl('''
    printf abc > "$to"
''')
        self.assertEqual(self.file_step("""
function Move-Item { Write-Error 'file in use' }
$week.modelDir = $WeekDir
[IO.File]::WriteAllText($to, "old")
try { Install-Model $file } catch { "not ready" }
[IO.File]::ReadAllText($to)
""", evening=False), ["not ready", "old"])

    def test_morning_leaves_a_running_engine_alone(self):
        self.assertEqual(self.file_step("""
$dir = Join-Path $week.engineDir 'llama-cpu'
function Get-Process { [pscustomobject]@{ Path = (Join-Path $dir 'llama-bench.exe') } }
try { Assert-EngineFree $dir; 'free' } catch { "$_" }
""", evening=False), [r"a process is running from engines\llama-cpu"])

    def test_morning_stops_a_stalled_download(self):
        self.file_curl(f'''
    echo $$ > "$to.pid"
    printf a > "$to"
    read -rt {30 * SLOW} <> <(:)
    printf abc > "$to"
''')
        self.assertEqual(self.file_step("""
# Expire the deadline only after curl has written its prefix. Keep the real time check.
$check = ${function:Assert-FileTime}
function Get-CurlProcess {
    Get-Process -Id ([int][IO.File]::ReadAllText("$part.pid")) -ErrorAction SilentlyContinue
}
function Assert-FileTime([long]$Bytes = 0) {
    if ([IO.File]::Exists($part) -and [IO.File]::ReadAllText($part) -eq 'a' -and (Get-CurlProcess)) {
        $script:fileEnd = $week.stopAt = [DateTime]::UtcNow
    }
    & $check $Bytes
}
try { Get-Download $file $to } catch { "$_" }
[IO.File]::ReadAllText($part)
if (Get-CurlProcess) { "curl still running" }
""", evening=False), ["the time was up", "a"])

    def test_evening_hash_checks_for_stop_between_reads(self):
        self.assertEqual(self.file_step("""
$stream = [IO.File]::Create($to)
$stream.SetLength(32MB)
$stream.Dispose()
(Get-FileSha $to) -eq (Get-FileHash -Algorithm SHA256 -LiteralPath $to).Hash
$script:checks = 0
function Assert-FileTime {
    $script:checks++
    if ($script:checks -eq 3) { throw 'stop.txt was there' }
}
try { Get-FileSha $to } catch { "$_" }
[IO.File]::Delete($to)
"""), ["True", "stop.txt was there"])

    def test_a_stop_during_morning_preparation_starts_no_list(self):
        self.assertEqual(self.file_step("""
$week | Add-Member NoteProperty models @($file)
$week.parts = @([pscustomobject]@{ tag = 'one'; invocation = 'one' })
$null = [IO.Directory]::CreateDirectory((Join-Path $WeekDir 'jobs/one'))
function Start-Script {}
function Wait-Free { '' }
function Install-Model { Write-Utf8 $StopPath ''; Assert-FileTime }
function Invoke-List { throw 'started after stop.txt' }
Invoke-Week
""", evening=False), ["STOPPED stop.txt was there"])

    def test_morning_ends_a_list_at_release(self):
        self.assertEqual(self.file_step("""
$week | Add-Member NoteProperty releaseAt ([DateTime]::UtcNow.AddSeconds(-1))
$week | Add-Member NoteProperty renewMinutes 10
function Start-Script {
    $child = [pscustomobject]@{ checks = 0 }
    $child | Add-Member ScriptMethod WaitForExit { ++$this.checks -gt 1 }
    $child
}
function Stop-Lists { 'ended the list' }
Invoke-List @{invocation='one'}
""", evening=False), ["ended the list", "STOPPED the PC is due back"])

    def evening(self, seconds=None):
        self.schedule["devices"][KEY]["files_at"] = "19:30"
        self.write()
        if seconds:
            path = self.repo / "scripts/windows_week.py"
            path.write_text(path.read_text().replace("EVENING_HOURS = 2 ", f"EVENING_HOURS = {seconds / 3600} "))
        return self.start("auto", "--only", KEY, "--evening-send")

    def slow_download(self):
        model = self.pc / "models" / native.GGUF
        model.rename(self.pc / "net" / model.name)
        standin.script(self.pc / "bin/curl.exe", """#!/bin/bash
echo "$*" >> "$STANDIN/curl.log"
while [ $# -gt 1 ]; do
  case "$1" in --max-time) limit=$2;; -o) to=$2;; esac
  shift
done
if [ -e "$STANDIN/scene/resume" ]; then
  [ "$(cat "$to")" = Q ] || exit 22
  tail -c +2 "$STANDIN/net/$(basename "$1")" >> "$to"
  exit 0
fi
echo -n Q > "$to"
read -rt "${limit:-300}" <> <(:)
exit 28
""")
        return model, model.with_name(model.name + ".part")

    def test_evening_download_ends_on_time(self):
        model, part = self.slow_download()
        seconds = 75 * SLOW
        job = self.evening(seconds)
        self.until(lambda: part.exists() and part.read_bytes() == b"Q")
        args = (self.pc / "curl.log").read_text().split()
        self.assertIn("--max-time", args)
        self.assertEqual(args[args.index("-C") + 1], "-")
        self.assertTrue(0 < int(args[args.index("--max-time") + 1]) <= seconds)
        self.assertEqual(job.wait(timeout=seconds + 30 * SLOW), windows_week.dj.EXIT_DEVICE, self.said())
        self.no_trace()
        self.assertIn(model.name, self.ledger()[-1]["reason"])
        self.assertEqual(part.read_bytes(), b"Q")
        (self.scene / "resume").touch()
        self.assertEqual(self.evening().wait(timeout=120 * SLOW), 0, self.said())
        self.assertEqual(model.read_text(), model.name)
        self.assertFalse(part.exists())

    def on_hash(self, command):
        path = self.repo / "windows/run_week.ps1"
        hook = ("function Get-FileHash($Algorithm, $LiteralPath) {\n" + command +
                "\nMicrosoft.PowerShell.Utility\\Get-FileHash -Algorithm $Algorithm -LiteralPath $LiteralPath\n}\n")
        path.write_text(path.read_text().replace("switch ($Do)", hook + "switch ($Do)"))

    def test_evening_short_for_a_hash(self):
        model = self.pc / "models" / native.GGUF
        # Leave time for PowerShell to start but keep the sparse file too large to read.
        with model.open("wb") as fh:
            fh.truncate(int(30 * SLOW * 2**30))
        next(f for f in self.files["files"] if f["file"] == model.name)["bytes"] = model.stat().st_size
        self.files_path.write_text(json.dumps(self.files))
        self.on_hash(f'if ($LiteralPath -eq "{model}") {{ throw "hash began" }}')
        self.assertEqual(self.evening(90 * SLOW).wait(timeout=120 * SLOW), windows_week.dj.EXIT_DEVICE, self.said())
        self.assertIn(f"{model.name} (too little time", self.ledger()[-1]["reason"])

    def test_evening_stop_during_hash(self):
        self.on_hash("""if ((Split-Path $LiteralPath) -eq $week.modelDir) {
    Add-Content "$WeekDir/reads" $LiteralPath
    New-Item -ItemType File -Force $StopPath | Out-Null
}""")
        self.assertEqual(self.evening().wait(timeout=120 * SLOW), windows_week.dj.EXIT_DEVICE, self.said())
        self.no_trace()
        week, = self.pc.glob("bench/week-*")
        names = [m["name"] for m in windows_week.read_json(week / "week.json")["models"]]
        self.assertEqual((week / "reads").read_text().splitlines(), [str(self.pc / "models" / names[0])])
        self.assertEqual(list(windows_week.read_json(week / "model-sha256.json")), names[:1])
        self.assertEqual(list(windows_week.read_json(week / "not-ready.json")["models"]), names[1:])
        self.assertIn("stop.txt", self.ledger()[-1]["reason"])

    def test_evening_engine_in_use(self):
        cpu = self.pc / "bench/engines/llama-cpu"
        old = self.newer_llama("b99999")
        old.update(self.pins["llama.cpp"]["b99999-win-cpu-x64"], tag=old["tag"])
        self.pins_path.write_text(json.dumps(self.pins))
        (cpu / "llama.dll").write_bytes(b"old")
        with subprocess.Popen([str(cpu / "engine-shell"), "-c", "read"], stdin=subprocess.PIPE) as run:
            self.assertEqual(self.evening().wait(timeout=120 * SLOW), windows_week.dj.EXIT_DEVICE, self.said())
            self.assertIsNone(run.poll())
            self.assertEqual((cpu / "llama.dll").read_bytes(), b"old")
            self.assertFalse((self.pc / "curl.log").exists())
            self.assertRegex(self.ledger()[-1]["reason"], r"1 cannot be had, .*llama-cpu \(.*process")
        self.no_trace()

    def morning_ran(self, job):
        self.assertEqual(job.wait(timeout=240 * SLOW), 0, self.said())
        self.no_trace()
        self.assertEqual([r["reason"] for r in self.ledger()[-2:]], ["2 of 2 rows", "6 of 6 rows"])
        self.assertEqual(len(self.sessions()), 2)

    def test_morning_after_working_evening(self):
        self.interrupt_evening(sender=False)

    def test_morning_while_evening_sender_is_there(self):
        self.interrupt_evening(sender=True)

    def test_morning_after_sleeping_pc(self):
        self.interrupt_evening(sender=False, asleep=True)

    def interrupt_evening(self, sender, asleep=False):
        model, part = self.slow_download()
        self.evening()
        self.until(lambda: part.exists() and part.read_bytes() == b"Q")
        if not sender:
            self.end_jobs()
        week, = self.pc.glob("bench/week-*")
        (self.scene / "resume").touch()
        if asleep:
            (self.scene / "down").touch()
        job = self.start("auto", "--only", KEY)
        if asleep:
            self.until(lambda: job.poll() is not None or "does not take the week's folder" in self.said())
            (self.scene / "down").unlink()
            self.assertIsNone(job.poll(), self.said())
        self.until((week / "stop.txt").exists, 60)
        self.morning_ran(job)
        self.assertIn("--max-time", (self.pc / "curl.log").read_text().splitlines()[-1])
        self.assertEqual(model.read_text(), model.name)
        self.assertFalse(part.exists())

    def test_morning_after_unfetched_evening(self):
        scp = self.pc / "bin-near/scp"
        standin.script(scp, '#!/bin/bash\nfrom=${@: -2:1}\n[[ $from == pc:* && -f ${from#pc:}/not-ready.json ]] && exit 1\n' + scp.read_text())
        self.assertEqual(self.evening().wait(timeout=120 * SLOW), windows_week.dj.EXIT_DEVICE, self.said())
        self.assertIn("was not fetched", self.ledger()[-1]["reason"])
        self.assertFalse(self.hold.exists())

        self.morning_ran(self.start("auto", "--only", KEY))

    def test_morning_after_unsent_evening(self):
        logs = self.repo / "logs/dashboard-job"
        held = windows_week.take_hold(self.hold, datetime.datetime.now())
        windows_week.write_json(logs / f"{KEY}-week.json", {"id": "evening", "files": "tomorrow", "hold": held})
        self.morning_ran(self.start("auto", "--only", KEY))
        self.assertEqual(len((self.pc / "ssh.log").read_text().splitlines()), 3)

    def weight_list(self):
        for name in ("package_cache.ps1", "run_week.ps1"):
            native.fake_disk(self.repo / "windows" / name)
        self.schedule["devices"][KEY].update(files_at="19:30", parts=[dict(tag="mixed", cells="matrices/a.cells")])
        self.facts["week"]["minFreeDiskGiB"] = 2
        self.write()
        pin = self.pins["litert-lm-package"][self.pins["windows_pins"]["litert-lm-package"]]
        folder = self.pc / "bench/engines" / pin["folder"]
        (folder / "py").mkdir(parents=True)
        for file in native.rwm.windows_package.files(pin):
            path = folder / file.replace("\\", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        pin.update(size=7, sha256=sha(path), library_sha256=sha(path))
        standin.script(folder / "py/python.exe", r"""#!/bin/bash
if [[ $1 == -B ]]; then
    echo '{"C:/cache/model.xnnpack_cache":[10,2,2,3]}'
else
    echo "XNNPack weight cache loaded from 'C:/cache/model.xnnpack_cache'."
    cat "$STANDIN/consoles/${3##*/}-${4#*=}"
fi
""")
        rows = []
        for model, size in (("elm", 7), ("oak", 11), ("ash", 3), ("fir", 5)):
            file = model + ".litertlm"
            path = self.pc / "models" / file
            path.write_bytes(b"x" * size)
            self.files["files"].append(dict(repo="trees/" + model, file=file, bytes=size, revision="test", sha256=sha(path)))
            pin["ynnpack_by_file"][file] = True
            rows.append(f"windows litert-lm trees/{model} {native.TASK} backend=cpu regime=warm runs=2 file={file} context-tokens=2048 engine=package")
            for backend in ("cpu", "gpu"):
                args = ["--model", file, "--passes", "5", "--backend=" + backend]
                (self.pc / "consoles" / f"{file}-{backend}").write_text(native.package_console(
                    dict(args=args, tool=pin["folder"]), head={"wheel": [{"name": pin["artifact"], "sha256": pin["sha256"]}],
                                                             "library": {"name": pin["library"], "sha256": pin["library_sha256"]}}))
        self.files_path.write_text(json.dumps(self.files))
        self.pins_path.write_text(json.dumps(self.pins))
        gpu = rows[0].replace("backend=cpu", "backend=gpu")
        other = f"windows llama.cpp trees/fir {native.TASK} runs=1 file=fir.litertlm"
        (self.repo / "matrices/a.cells").write_text("\n".join(rows[:3] + [gpu, other]) + "\n")
        return rows[:3]

    def test_week_retries_only_rows_without_room(self):
        rows = self.weight_list()
        self.pc_env["TEST_FREE_BYTES"] = str(2 * 2**30 + 1)
        self.fire()
        session, = self.sessions().values()
        self.assertTrue(session["admitted"])
        self.assertEqual((session["cells_with_records"], session["cells_expected"]), (2, 5))
        self.assertEqual([x["row"] for x in session["gate_deferred"]], rows)
        for x in session["gate_deferred"]:
            self.assertTrue(x["retry"])
            self.assertIn(x["row"].split("file=")[1].split()[0], x["verdict"])
            self.assertIn(f"left out: {x['cell']}: {x['verdict']}", self.said())
        self.assertIn("3 rows without room for their CPU weights: 0.0 GiB wanted, 0.0 there", self.ledger()[-1]["reason"])
        self.pc_env["TEST_FREE_BYTES"] = str(2 * 2**30 + 21)
        self.fire()
        retry, = [s for s in self.sessions().values() if s["carries"]]
        self.assertEqual(retry["carries"], rows)
        self.assertEqual((retry["cells_expected"], retry["cells_with_records"], retry["gate_deferred"]), (3, 3, []), self.said())

    def test_missing_model_takes_no_room_for_weights(self):
        self.weight_list()
        (self.pc / "models/elm.litertlm").unlink()
        (self.pc / "net/elm.litertlm").write_bytes(b"invalid")
        self.pc_env["TEST_FREE_BYTES"] = str(2 * 2**30 + 14)
        self.fire()
        session, = self.sessions().values()
        self.assertEqual(session["cells_with_records"], 3, self.said())
        self.assertTrue(all("elm" in d["row"] for d in session["gate_deferred"]))

    def test_evening_room(self):
        self.weight_list()
        self.schedule["devices"][KEY]["parts"].append(dict(tag="small", cells="matrices/b.cells"))
        (self.repo / "matrices/b.cells").write_text((self.repo / "matrices/a.cells").read_text().splitlines()[0] + "\n")
        self.write()
        for room, missing in ((21, False), (10, False), (21, True)):
            with self.subTest(room=room, missing=missing):
                if missing:
                    (self.pc / "models/fir.litertlm").unlink()
                    self.files["files"][-1]["bytes"] = 2**30 + 2
                    self.files_path.write_text(json.dumps(self.files))
                    (self.pc / "models/fir.litertlm.part").write_bytes(b"xx")
                self.pc_env["TEST_FREE_BYTES"] = str(2 * 2**30 + room)
                short = room < 21 or missing
                self.fire("auto", "--only", KEY, "--evening-send", rc=windows_week.dj.EXIT_DEVICE if short else 0)
                words = self.ledger()[-1]["reason"]
                latest = max(self.pc.glob("bench/week-*/not-ready.json"))
                disk = windows_week.read_json(latest).get("disk", {})
                self.assertEqual(disk.get("fetch"), 2**30 if missing else 0)
                self.assertEqual(disk.get("free"), 2 * 2**30 + room)
                if short:
                    self.assertIn("on /", words)
                    self.assertIn("1.0 GiB short" if missing else "<0.1 GiB short", words)
                    self.assertIn("CPU weights", words)
                    self.assertIn("oak", words)
                    if not missing:
                        self.assertNotIn("ash", words)
                        self.assertNotIn("elm", words)
                    self.assertIn(words, self.said())
                else:
                    self.assertNotIn("short", words)
                    self.assertIn("as registered", words)
        self.assertEqual(len((self.pc / "ssh.log").read_text().splitlines()), 9)

    def test_evening_counts_the_caches_that_the_list_clears(self):
        self.weight_list()
        cache = self.repo / "windows/package_cache.ps1"      # the made-up list has no row of the local build: its package rows stand in
        code = cache.read_text()
        self.assertEqual(code.count("$_.tool -eq 'litert'"), 1)
        cache.write_text(code.replace("$_.tool -eq 'litert'", "$_.tool"))
        old = self.pc / "models/elm.litertlm_1_2.xnnpack_cache"
        self.pc_env["TEST_FREE_BYTES"] = str(2 * 2**30 + 10)
        for size, short in ((10, True), (11, False)):
            with self.subTest(size=size):
                old.write_bytes(b"x" * size)
                self.fire("auto", "--only", KEY, "--evening-send", rc=windows_week.dj.EXIT_DEVICE if short else 0)
                words = self.ledger()[-1]["reason"]
                self.assertEqual("GiB short" in words, short, words)
                disk = windows_week.read_json(max(self.pc.glob("bench/week-*/not-ready.json")))["disk"]
                self.assertEqual(disk["oldCaches"], size)
                self.assertTrue(old.exists())

    def test_evening_installs_a_wheel_and_reuses_the_download(self):
        self.schedule["devices"][KEY]["files_at"] = "19:30"
        self.write()
        home = self.pc / "python"
        home.mkdir()
        (home / "python.exe").touch()
        self.pc_env["BENCH_WINDOWS_PYTHON_HOME"] = str(home)
        pins = self.pins["litert-lm-package"]
        pin = pins[self.pins["windows_pins"]["litert-lm-package"]]
        archive = self.pc / "net" / pin["artifact"]
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("litert_lm/litert-lm.dll", b"fixture")
        pin.update(size=archive.stat().st_size, sha256=sha(archive), library_sha256=hashlib.sha256(b"fixture").hexdigest())
        self.pins_path.write_text(json.dumps(self.pins))
        real = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_text())["devices"]["winpc"]
        self.schedule["devices"][KEY]["parts"] = real["parts"]
        for part in real["parts"]:      # without the rows of a release beside the pinned one: its archives are not in this net
            cells = self.repo / part["cells"]
            cells.write_text("".join(row for row in cells.read_text(encoding="utf-8").splitlines(True) if " beside=" not in row), encoding="utf-8")
        self.write()
        nested = next(f for f in self.files["files"] if f["file"] == "Qwen3-1.7B-Q4_0-pure.gguf")
        name = nested["file"]
        shutil.move(self.pc / "models" / name, self.pc / "net" / name)
        other = self.pc / "models/Qwen3-0.6B-Q4_0.gguf"
        other.rename(other.with_suffix(".saved"))
        words = ("auto", "--only", KEY, "--evening-send")
        self.fire(*words)
        folder = self.pc / "bench/engines" / pin["folder"]
        self.assertEqual(sha(folder / pin["artifact"]), sha(archive))
        self.assertTrue((folder / "py/python.exe").is_file())
        for script in native.rwm.windows_package.WORKER_FILES:
            self.assertEqual(sha(folder / script.name), sha(script))
        dll = folder / "package/litert_lm/litert-lm.dll"
        dll.write_bytes(b"damage")
        archive.unlink()
        self.fire(*words)
        self.assertEqual(dll.read_bytes(), b"fixture")
        downloads = [s for s in (self.pc / "curl.log").read_text().splitlines() if s.startswith("https://")]
        repo, subdir = nested["repo"].rsplit("/", 1)
        self.assertCountEqual(downloads, [pin["url"], f"https://huggingface.co/{repo}/resolve/{nested['revision']}/{subdir}/{name}"])
        self.assertEqual(sha(other), sha(other.with_suffix(".saved")))
        self.assertEqual(sha(self.pc / "models" / name), nested["sha256"])

    def test_evening_download_limit(self):
        self.schedule["devices"][KEY]["files_at"] = "19:30"
        model, log = self.pc / "models" / native.GGUF, self.pc / "curl.log"
        shutil.copy2(model, self.pc / "net" / model.name)
        for rate, limit, speed in ((0, None, "300000"), (1.25, "1250000", "300000"), (0.25, "250000", "125000")):
            with self.subTest(rate=rate):
                if rate:
                    self.facts["week"]["maxDownloadMBps"] = rate
                self.write()
                model.unlink()
                log.unlink(missing_ok=True)
                self.fire("auto", "--only", KEY, "--evening-send")
                args = log.read_text().splitlines()
                self.assertEqual(args[args.index("--speed-limit") + 1], speed)
                self.assertEqual(args[args.index("--limit-rate") + 1] if "--limit-rate" in args else None, limit)
        self.assertEqual(windows_week.WEEK.get("maxDownloadMBps"), 0)

    def test_invalid_download_limit_stops_before_curl(self):
        self.schedule["devices"][KEY]["files_at"] = "19:30"
        model = self.pc / "models" / native.GGUF
        shutil.copy2(model, self.pc / "net" / model.name)
        for rate in (-1, "fast", None, True):
            with self.subTest(rate=rate):
                self.facts["week"]["maxDownloadMBps"] = rate
                self.write()
                model.unlink(missing_ok=True)
                self.fire("auto", "--only", KEY, "--evening-send", rc=windows_week.dj.EXIT_DEVICE)
                self.assertIn("maxDownloadMBps", self.ledger()[-1]["reason"])
                self.assertFalse((self.pc / "curl.log").exists())

    def test_a_release_and_a_model_file_are_fetched(self):
        cpu = self.pc / "bench" / "engines" / "llama-cpu"
        made = {p.name: p.read_bytes() for p in cpu.iterdir()}
        archive = self.pc / "net" / "new-cpu.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for name, data in made.items():
                z.writestr(name, data)
        pin = next(p for p in self.pins["llama.cpp"].values() if p["flavor"] == "cpu" and p["tag"] == self.pins["windows_pins"]["llama.cpp"])
        pin.update(url="https://example.com/new-cpu.zip", size=archive.stat().st_size, sha256=sha(archive))
        cuda = next(p for p in self.pins["llama.cpp"].values() if p["flavor"] == "cuda" and p["tag"] == pin["tag"])
        cuda.update(url="https://example.com/new-cuda.zip", size=5, sha256="0" * 64)
        self.pins_path.write_text(json.dumps(self.pins), encoding="utf-8")
        (cpu / "llama.dll").write_text("an older release", encoding="utf-8")
        old = self.pc / "bench" / "engines" / "llama-cuda" / "llama.dll"
        old.write_text("an older release", encoding="utf-8")
        (self.pc / "net" / "new-cuda.zip").write_text("wrong", encoding="utf-8")
        model = self.pc / "models" / native.GGUF
        shutil.move(model, self.pc / "net" / native.GGUF)
        (self.pc / "models" / "gemma-4-E2B-it.litertlm").unlink()
        # another file of the registered size under the registered name
        other = self.pc / "models" / native.LITERT_FILE
        shutil.copy2(other, self.pc / "net" / other.name)
        other.write_bytes(b"x" * other.stat().st_size)
        self.fire()
        self.no_trace()
        reasons = [r["reason"] for r in self.ledger()]
        self.assertRegex(reasons[0], r"^1 of 2 rows; 1 left out \(https://huggingface.co/\S+/gemma-4-E2B-it.litertlm gave nothing, registered is ")
        self.assertRegex(reasons[1], r"^5 of 6 rows; 1 left out \(https://example.com/new-cuda.zip gave \w+, registered is 0+\)")
        self.assertTrue(model.is_file())
        self.assertEqual(other.read_text(encoding="utf-8"), other.name, "fetched again")
        self.assertEqual(old.read_text(encoding="utf-8"), "an older release", "what is there stays when the new one cannot be had")
        self.assertEqual({p.name for p in cpu.parent.iterdir()}, {f"litert-{self.litert}", "llama-cpu", "llama-cpu.old", "llama-cuda", "llama-gpu"})
        for (campaign, name), recs in self.records().items():
            for rec in recs:
                self.assertNotIn("unknown", rec["engineVersion"], name)

    def test_the_files_are_looked_at_the_evening_before(self):
        self.schedule["devices"][KEY]["files_at"] = "19:30"
        self.write()
        words = ("auto", "--only", KEY, "--evening-send")
        rows = len(native.rwm.load_rows([self.repo / "matrices" / name for name in ("a.cells", "b.cells")]))
        # the numbers for the slot's one run stay for it
        threads = self.repo / "logs" / "dashboard-job" / f"{KEY}-cpu-threads.json"
        threads.parent.mkdir(parents=True, exist_ok=True)
        threads.write_text('{"schema":"windows-cpu-threads.v1","litert-lm":4,"llama.cpp":{"prompt":12,"reply":4}}', encoding="utf-8")
        cells = self.repo / "matrices" / "b.cells"
        cells.write_text("".join(ln + (" threads=2" if "backend=cpu" in ln else "") + "\n" for ln in cells.read_text(encoding="utf-8").splitlines()), encoding="utf-8")
        # what others compute on the PC is no reason to wait, for nothing is timed; somebody's mark is one
        self.facts["wsl_drop_cache"] = True
        self.schedule["devices"][KEY]["start_within_minutes"] = 0.3 * SLOW
        self.write()
        busy = {"wsl-running": "", "wsl-percent": "40", "free-gib": "8", "free-commit-gib": "10.2", "cpu": "60", "gpu-mib": "3000"}
        for name, value in busy.items():
            (self.scene / name).write_text(value, encoding="utf-8")
        self.mark.write_text("other-user 10:00 a build", encoding="utf-8")
        self.fire(*words, rc=3)
        self.assertIn("taken: busy.txt: other-user", self.ledger()[-1]["reason"])
        self.mark.unlink()
        self.schedule["devices"][KEY]["start_within_minutes"] = 3 * SLOW
        self.write()
        self.fire(*words)
        self.no_trace()
        self.assertFalse((self.pc / "drops.log").exists(), "the file cache of the Linux stays")
        for name in busy:
            (self.scene / name).unlink()
        self.assertTrue(threads.exists(), "the look at the files is no run")
        self.assertRegex(self.ledger()[-1]["reason"], r"^evening step: the files for \w{3} \d\d-\d\d \d\d:\d\d: \d+ model files and 4 engines on the PC as registered$")
        # one that is gone comes back, one that cannot be had is named with what it costs
        gguf, gone = self.pc / "models" / native.GGUF, self.pc / "models" / "gemma-4-E2B-it.litertlm"
        shutil.move(gguf, self.pc / "net" / native.GGUF)
        gone.unlink()
        with (self.repo / "matrices" / "b.cells").open("a", encoding="utf-8") as fh:
            fh.write(f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF {native.TASK} runs=2 file={native.GGUF} beside=b1\n")
        self.fire(*words, rc=windows_week.dj.EXIT_DEVICE)
        self.no_trace()
        self.assertRegex(self.ledger()[-1]["reason"], rf"^evening step: the files for .*: 2 cannot be had, 2 of {rows + 1} rows would be left out: gemma-4-E2B-it.litertlm "
                                                      rf"\(\S+ gave nothing, registered is \w+\); "
                                                      rf"windows/engine-pins.json has no llama.cpp b1; fetched: {re.escape(native.GGUF)}$")
        self.assertTrue(gguf.is_file())
        self.assertEqual((self.records(), self.sessions()), ({}, {}), "nothing is measured")
        self.assertFalse(list(self.pc.glob("bench/week-*/logs")))
        self.assertFalse((self.repo / "logs" / "dashboard-job" / f"{KEY}-tries.json").exists(), "no try of the week's")
        # another machine's evening step never starts its week
        del self.schedule["devices"][KEY]["files_at"]
        self.write()
        self.fire(*words, rc=2)
        self.assertIn("names no files_at", self.said())

    def test_the_evening_before_each_slot(self):
        import dashboard_plists
        real = json.loads((ROOT / "ops" / "dashboard-v1" / "schedule.json").read_text(encoding="utf-8"))
        real["devices"]["winpc"].update(files_at="19:30", release_mornings={"on": False})
        real["slots"] = [{"at": "08:30", "device": "auto", "only": "winpc", "weekday": d} for d in ("mon", "fri")]
        self.assertEqual(dashboard_plists.files_firings(real), [("winpc", ["sun 19:30", "thu 19:30"])])
        real["devices"]["winpc"]["release_mornings"]["on"] = True       # and before each of the other mornings
        self.assertEqual(sorted(dashboard_plists.files_firings(real)[0][1]), [f"{d} 19:30" for d in ("fri", "mon", "sat", "sun", "thu", "tue", "wed")])

    def newer_llama(self, tag):
        """Registers a llama.cpp release for the CPU that comes from its address -> the pinned release's entry."""
        old = next(p for p in self.pins["llama.cpp"].values() if p["flavor"] == "cpu" and p["tag"] == self.pins["windows_pins"]["llama.cpp"])
        archive, consoles = self.pc / "net" / "beside.zip", self.pc / "consoles"
        with zipfile.ZipFile(archive, "w") as z:
            for path in (self.pc / "bench" / "engines" / "llama-cpu").iterdir():
                z.write(path, path.name)
        self.pins["llama.cpp"][f"{tag}-win-cpu-x64"] = dict(old, tag=tag, url="https://example.com/beside.zip",
                                                           size=archive.stat().st_size, sha256=sha(archive))
        self.pins_path.write_text(json.dumps(self.pins), encoding="utf-8")
        for path in list(consoles.glob("llama-cpu-*")):
            shutil.copy2(path, consoles / path.name.replace("llama-cpu-", f"llama-cpu@{tag}-"))
        return old

    def test_a_release_morning(self):
        """The agent of the other weekdays (section 23): nothing due, then booked hours, then the release once, old and new in turn, for
        the model of release_mornings.models; the weekday measures it for the other one."""
        slots, morning = self.schedule["slots"], ("auto", "--only", KEY, "--release-morning")
        self.schedule["slots"] = slots[:1] + [slots[1 + self.slot_time.weekday()]]
        self.schedule["devices"][KEY]["release_mornings"] = {"on": True, "models": ["Qwen3-0.6B"]}
        self.schedule["devices"][KEY]["parts"].pop(0)
        self.facts["booked"] = ["true"]
        self.write()
        row = next(r for r in TASK_LIST.splitlines() if "llama.cpp" in r and "backend=" not in r)
        other = row.replace("Qwen3-0.6B", "Qwen3-1.7B")
        (self.repo / "matrices" / "b.cells").write_text(f"{row}\n{other}\n", encoding="utf-8")
        self.fire()
        self.fire(*morning)
        self.assertEqual((self.ledger()[-1]["verdict"], self.ledger()[-1]["reason"]), ("NOTHING", "no release waits for a morning"))
        self.newer_llama("b99999")
        (self.repo / "matrices" / "b.cells").write_text(f"{row}\n{row} beside=b99999\n{other}\n{other} beside=b99999\n", encoding="utf-8")
        weeks = lambda: len(list(self.pc.glob("bench/week-*")))
        before = weeks()
        self.facts["booked"] = ["sh", "-c", "echo another job; exit 1"]
        self.write()
        self.fire(*morning)
        self.assertRegex(self.ledger()[-1]["reason"], r"^llama.cpp b99999, morning 1 of 3: the PC was not free .* \(booked: another job\): nothing was sent; ")
        self.assertEqual((self.ledger()[-1]["verdict"], weeks()), ("NOTHING", before))
        self.facts["booked"] = ["true"]
        self.write()
        self.fire(*morning)
        self.no_trace()
        self.assertEqual((self.ledger()[-1]["verdict"], weeks()), ("OK", before + 1), self.said())
        first, second = sorted(self.sessions().values(), key=lambda s: s["started"])
        pinned = self.pins["windows_pins"]["llama.cpp"]
        self.assertEqual((first["releases"], first.get("release_morning")), ({"llama.cpp": [pinned]}, None))
        self.assertEqual((second["releases"], second["release_morning"]), ({"llama.cpp": [pinned, "b99999"]}, {"llama.cpp": ["b99999"]}))
        self.assertEqual([d["row"] for d in second["gate_deferred"]], [other, f"{other} beside=b99999"])
        new = lambda: {name for (campaign, name) in self.records() if "beside" in name}
        both = {name.replace(".jsonl", "__besideb99999.jsonl") for (campaign, name) in self.records() if "beside" not in name}
        self.assertEqual((len(both), new()), (2, {name for name in both if "Qwen3-0.6B" in name}))
        self.fire(*morning)
        self.assertEqual(self.ledger()[-1]["verdict"], "NOTHING")
        self.fire()         # the weekday
        self.assertEqual((self.ledger()[-1]["verdict"], new()), ("OK", both), self.said())
        # a day later: no session of this place alone judges a change, so the release has a second morning, for its pairs alone
        self.a_day_older()
        before = set(self.sessions())
        self.fire(*morning)
        self.no_trace()
        self.assertEqual(self.ledger()[-1]["verdict"], "OK", self.said())
        (name, again), = [(name, s) for name, s in self.sessions().items() if name not in before]
        self.assertRegex(name, f"-dashboard-v1-{KEY}-repeat-windows$")
        self.assertEqual((again["release_again"], again.get("release_morning"), again["cells_with_records"], again["cells_expected"]),
                         ({"llama.cpp": ["b99999"]}, None, 4, 4))
        self.assertEqual({n for (campaign, n) in self.records() if campaign == name}, both | {n.replace("__besideb99999", "") for n in both})
        self.fire(*morning)
        self.assertEqual(self.ledger()[-1]["reason"], "no release waits for a morning")

    def test_two_releases_run_in_turn(self):
        engines, consoles = self.pc / "bench" / "engines", self.pc / "consoles"
        new_litert, new_llama = "v9.0.0", "b99999"
        folder = engines / f"litert-{new_litert}"
        standin.engine(folder, native.rwm.LITERT_EXE, ["webgpu_dawn.dll"])
        (folder / "webgpu_dawn.dll").write_text("the newer release", encoding="utf-8")
        self.pins["litert-lm"][new_litert] = {"engine_version": new_litert, "dll_files": {"webgpu_dawn.dll": sha(folder / "webgpu_dawn.dll")},
                                              "litert_lm_advanced_main_windows_sha256": sha(folder / native.rwm.LITERT_EXE)}
        for path in list(consoles.glob(f"litert-{self.litert}-*")):
            shutil.copy2(path, consoles / path.name.replace(f"litert-{self.litert}-", f"litert-{new_litert}-"))
        old = self.newer_llama(new_llama)
        rows = [r for r in TASK_LIST.splitlines() if r]
        gpu, cpu = next(r for r in rows if "backend=gpu regime" in r), next(r for r in rows if "llama.cpp" in r and "backend=" not in r)
        (self.repo / "matrices" / "b.cells").write_text("\n".join(
            [gpu, f"{gpu} beside={new_litert}", cpu, f"{cpu} beside={new_llama}", f"{cpu} beside=b88888"]) + "\n", encoding="utf-8")
        self.schedule["devices"][KEY]["parts"].pop(0)
        self.write()
        self.fire()
        self.no_trace()
        self.assertEqual(list((self.pc / "models").glob("@*")), [])
        self.assertRegex(self.ledger()[-1]["reason"], r"^4 of 5 rows; 1 left out \(windows/engine-pins.json has no llama.cpp b88888\)")
        log = next(self.pc.glob("bench/week-*/logs/*/job.log")).read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"\] (\S+_run\d) start", log), [
            "r00_run1", "r01_run1", "r01_run2", "r00_run2",     # each release runs first in every other pair
            *(f"{r}-{k}-{phase}_run1" for k, pair in ((1, ("r02", "r03")), (2, ("r03", "r02"))) for r in pair for phase in ("prefill", "decode"))])
        self.assertIn(f"litert-{new_litert}/{native.rwm.LITERT_EXE}", log)
        self.assertRegex(log, rf"r01_run1 start: .*/models/@{new_litert}/")
        got = {name: ({r["engineVersion"] for r in recs}, [r["conditions"].get("firstEver") for r in recs]) for (_, name), recs in self.records().items()}
        self.assertEqual({name.split("1024x256")[1]: v[0] for name, v in got.items() if name.startswith("litert")},
                         {"__warm.jsonl": {self.litert}, f"__beside{new_litert}__warm.jsonl": {new_litert}})
        self.assertEqual({name.split("1024x256")[1]: v[0] for name, v in got.items() if name.startswith("llama")},
                         {".jsonl": {f"{old['tag']}-win-cpu-x64"}, f"__beside{new_llama}.jsonl": {f"{new_llama}-win-cpu-x64"}})


def side_by_side(file, case, jobs):
    """Every test of the class through this file, each in a process of its own, `jobs` at a time -> 1 when one is red."""
    names = [f"{case.__name__}.{name}" for name in unittest.TestLoader().getTestCaseNames(case)]
    red = 0
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        runs = [pool.submit(subprocess.run, [sys.executable, "-B", file, name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for name in names]
        for name, run in zip(names, runs):
            done = run.result()
            red += done.returncode != 0
            print(f"{name}: {'ok' if done.returncode == 0 else 'RED'}", flush=True)
            if done.returncode:
                print(done.stdout.decode("utf-8", "replace"), flush=True)
    print(f"{len(names) - red} of {len(names)} tests ok")
    return int(bool(red) or not names)


if __name__ == "__main__":
    if not PWSH or not sys.platform.startswith("linux"):
        print("windows_week_selftest: skipped, it needs Linux and PowerShell 7 (pwsh, or BENCH_PWSH)")
        sys.exit(1 if os.environ.get("CI") else 0)      # a check that tested nothing is not a green one
    if sys.argv[1:2] == ["--jobs"]:
        sys.exit(side_by_side(__file__, Week, int(sys.argv[2])))
    unittest.main(verbosity=2)
