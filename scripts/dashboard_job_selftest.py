#!/usr/bin/env python3
"""Device-free selftest of the dashboard job's `auto` device choice (CI).

`./bench dashboard-job auto` measures, among the devices with no admitted
dashboard session since Monday 00:00 local, the attached unheld one whose last
admitted session is oldest (docs/dashboard-recurring-job-v1.md §3). This pins
that choice against a fake `adb` (attachment) and temp hold files, with the
accumulation-layer rows and SESSION.json verdicts handed in directly — no
phone, no results/raw, no log file under logs/dashboard-job. The same rows
pin session admission (§4): the reference is the newest admitted session
whose anchor ran the same engine build, none = first session on that build.
Last, a dry-run sitting on a fake phone pins the side-build check: a cells
file whose engine-build=<tag> build is not on the phone is skipped by itself
and the rest of the sitting runs; and the post step's place: a dry-run
sitting that exits 0 prints the scripts/dashboard_post.py command over the
campaign dirs it would create, after its done line, and any other exit
prints none. A pending retake (stage 3a) makes a device done this week a
candidate again, ahead of the others, and a retake sitting is not the week's
session (the retake sitting itself: scripts/regression_watch_selftest.py).
A device's release_by (design §11): a run expected to end past it is not
started and the sitting closes with the runs it finished and gives the hold
back (a fake bench and hold tool in a temp ROOT), the whole set gives way to
the storage halves, a sitting whose first runs cannot fit is passed over
before its hold; the runs left over run at the next sitting under a fresh
campaign name, and the week counts as done only when every run of the plan
was admitted.

  python3 scripts/dashboard_job_selftest.py                  # every group of cases, four at a time; exit 0 = pass
  python3 scripts/dashboard_job_selftest.py --jobs 1         # one after the other
  python3 scripts/dashboard_job_selftest.py --group weeks-2  # one group (GROUPS, at the end of this file)
  python3 scripts/dashboard_job_selftest.py --list           # the groups' names, when together they are all of this file's cases

Each group is a process with a temp dir, a fake phone and a dashboard_job of its own: a case needs nothing an earlier
group has left.
"""
import argparse
import ast
import collections
import concurrent.futures
import contextlib
import datetime
import fnmatch
import functools
import glob
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

FAKE_ADB = '''#!/usr/bin/env python3
import fnmatch, json, os, re, shlex, sys
STATE = __STATE__


def main(argv):
    if argv[:1] == ["devices"]:
        print("List of devices attached")
        for ln in open(os.path.join(STATE, "devices.txt")):
            if ln.strip():
                print(ln.strip() + "\\tdevice")
        return 0
    if argv[:1] == ["-s"]:
        argv = argv[2:]
    if argv[:1] == ["reboot"]:
        with open(os.path.join(STATE, "rebooted.txt"), "a") as fh:
            fh.write("reboot\\n")
        with open(os.path.join(STATE, "uptime_s.txt"), "w") as fh:
            fh.write("30")
        return 0
    if argv[:1] == ["shell"]:
        cmd = " ".join(argv[1:])
        manifest = os.path.join(STATE, "phone-files.json")
        files = json.load(open(manifest)) if os.path.exists(manifest) else None
        if files is not None and cmd.startswith("for d in ") and "-print0" in cmd:
            # The fake phone inventory includes binaries and records so the
            # pruning code must restrict its own deletion paths.
            print("".join(p + "\\0" for p in files), end="")
        elif files is not None and cmd.startswith("stat -c %s "):
            path = shlex.split(cmd)[-1]
            if path not in files:
                return 1
            print(files[path])
        elif files is not None and cmd.startswith("rm -f "):
            path = shlex.split(cmd)[-1]
            files.pop(path, None)
            with open(manifest, "w") as fh:
                json.dump(files, fh)
        elif cmd.startswith("echo '@ ") and cmd.endswith("echo '@ end'"):
            # the runner's read of its model files (run_cell.phone_states): size and mtime, and the sha256 marker where
            # phone-sha.json names one
            shas = os.path.join(STATE, "phone-sha.json")
            shas = json.load(open(shas)) if os.path.exists(shas) else {}
            for path in re.findall("echo '@ (/[^']*)'", cmd):
                print("@ " + path)
                if path in (files or {}):
                    print(files[path], 1)
                    if path in shas:
                        print(files[path], 1, shas[path])
            print("@ end")
        elif "/models" in cmd and "du -sk ./*" in cmd:
            # what models/ holds, by entry (dashboard_job.android_sizes): KiB
            root, sizes = "/data/local/tmp/llmbench/models/", {}
            for path, size in (files if files is not None else {root + "fake.gguf": 300000 * 1024}).items():
                if path.startswith(root):
                    name = path[len(root):].split("/")[0]
                    sizes[name] = sizes.get(name, 0) + size
            print("".join(f"{size // 1024}\\t./{name}\\n" for name, size in sorted(sizes.items())) + "DONE")
        elif files is not None and cmd.startswith("rm -rf "):
            for word in shlex.split(cmd)[2:]:
                for path in [p for p in files if fnmatch.fnmatch(p, word) or p.startswith(word + "/")]:
                    files.pop(path)
            with open(manifest, "w") as fh:
                json.dump(files, fh)
        elif cmd == "ps -A":
            ps = os.path.join(STATE, "ps.txt")
            if os.path.exists(ps):
                print(open(ps).read())
        elif "dumpsys thermalservice" in cmd:
            print("Thermal Status: 0")
        elif cmd.startswith("cat /proc/uptime"):
            up = os.path.join(STATE, "uptime_s.txt")
            s = open(up).read().strip() if os.path.exists(up) else "600"
            print(s + " " + s)
        elif cmd.startswith("cat /proc/meminfo"):
            print("MemTotal:        7754700 kB")
            print("MemAvailable:    3700000 kB")
            print("SwapTotal:       3877344 kB")
            print("SwapFree:        2500000 kB")
        elif cmd.startswith("getprop sys.boot_completed"):
            print("1")
        elif cmd.startswith("getprop ro.product.model"):
            model = os.path.join(STATE, "model.txt")   # a case's own phone; none = a number that is not read
            print(open(model).read() if os.path.exists(model) else "")
        elif cmd.startswith("am kill-all"):
            pass
        elif cmd.startswith("ls ") and "/models" in cmd:
            print("fake.gguf")
        elif cmd.startswith("ls ") and ("/engines/" in cmd or "/ortgenai" in cmd):
            # the tools on the fake phone: the paths listed in engines.txt, and its files
            listed = os.path.join(STATE, "engines.txt")
            have = (set(open(listed).read().split()) if os.path.exists(listed) else set()) | set(files or ())
            paths = [p for p in cmd[3:].split() if p.startswith("/")]
            for p in paths:
                if p in have:
                    print(p)
            return 0 if all(p in have for p in paths) else 1
        elif cmd.startswith("[ -x "):
            gone = os.path.join(STATE, "not-there.txt")
            if os.path.exists(gone) and cmd.split()[2] in open(gone).read().split():
                print("LACKS")
            other = os.path.join(STATE, "server-sha256.txt")
            if "sha256sum" in cmd and os.path.exists(other):
                print(open(other).read().strip() + "  " + cmd.split()[2])
        elif cmd.startswith("dumpsys power"):
            print("  mWakefulness=Awake")
        elif "scaling_max_freq" in cmd:
            print("2000000 2000000")
        elif cmd.startswith("df -k"):
            # the free KB from df_kb.txt when a case sets it, else 60 GB
            kb = os.path.join(STATE, "df_kb.txt")
            avail = open(kb).read().strip() if os.path.exists(kb) else "60000000"
            if files is not None:
                avail = int(avail) - sum(files.values()) // 1024
            print(f"/dev/block 100000000 40000000 {avail} 40% /data")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

# the lab unit's `bench` in a temp ROOT (the job's doctor and plan probes are faked in the selftest):
# `matrix <cells> --ddp <id> --campaign <c>` leaves the campaign dir a DDP run leaves (ddp/session-1.json
# with two jobs' execution times, SKIPPED.txt) and exits FAKE_BENCH_RC
FAKE_BENCH = '''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
if a[:1] == ["matrix"] and "--ddp" in a and "--dry-run" not in a:
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", "raw",
                     a[a.index("--campaign") + 1] + "-android")
    os.makedirs(os.path.join(d, "ddp"))
    os.makedirs(os.path.join(d, "app-path-android"))
    job = lambda name, start, end: {"displayName": name, "result": {"resultType": "PASSED"},
                                    "executionReports": [{"startTime": start, "endTime": end}]}
    with open(os.path.join(d, "ddp", "session-1.json"), "w") as fh:
        json.dump({"name": "projects/p/locations/global/sessions/session-fake0001",
                   "sessionReport": {"jobReports": [
                       job("j01", "2099-01-01T00:00:00.5Z", "2099-01-01T00:09:30.5Z"),
                       job("j02", "2099-01-01T00:00:00Z", "2099-01-01T00:05:00.123456789Z")]}}, fh)
    with open(os.path.join(d, "app-path-android", "SKIPPED.txt"), "w") as fh:
        fh.write("CELL_SKIP litert-lm-cpu m/B short-chat exclude-on=s26 reason=x\\n")
    print("Billed to Cloud project", os.environ.get("BENCH_CLOUD_PROJECT"), "Files go through", os.environ.get("BENCH_CLOUD_BUCKET"))
    print("gcloud storage cp: exit 1: someone@example.com does not have access to", os.environ.get("BENCH_CLOUD_BUCKET"))
    sys.exit(int(os.environ.get("FAKE_BENCH_RC", "0")))
'''

_fails = []


def ok(cond, msg):
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


def answer_here(adb):
    """From here on the fake `adb` (the file `adb`) answers in this process what the job asks it with subprocess.run or
    check_output: the same code, without a Python started for each of its thousand calls. An `adb` that a case puts before
    it in PATH, a Popen and a shell's `adb` still start a program."""
    with open(adb) as fh:
        code = compile(fh.read(), adb, "exec")
    real = subprocess.run

    def run(cmd, *a, **k):
        path = (k.get("env") or os.environ).get("PATH")
        if (a or not isinstance(cmd, list) or cmd[:1] != ["adb"] or not k.get("text") or shutil.which("adb", path=path) != adb
                or not (k.get("capture_output") or k.get("stdout") == subprocess.PIPE)):
            return real(cmd, *a, **k)
        out = io.StringIO()
        names = {"__name__": "fake_adb", "print": lambda *a, **k: print(*a, file=out, **k)}
        exec(code, names)
        p = subprocess.CompletedProcess(cmd, names["main"](cmd[1:]), out.getvalue(), "" if k.get("capture_output") else None)
        if k.get("check"):
            p.check_returncode()
        return p
    here = [run(["adb", *words], capture_output=True, text=True)
            for words in (["devices"], ["-s", "X", "shell", "df -k /data"], ["-s", "X", "shell", "ls /x/engines/none"])]
    program = [real(["adb", *words], capture_output=True, text=True)
               for words in (["devices"], ["-s", "X", "shell", "df -k /data"], ["-s", "X", "shell", "ls /x/engines/none"])]
    ok([(p.returncode, p.stdout) for p in here] == [(p.returncode, p.stdout) for p in program] and
       [p.returncode for p in program] == [0, 0, 1], "the fake adb says in this process what it says as a program")
    subprocess.run = run


def read_rows_once(dj):
    """The rows of results/summary/device-runs.csv (some thirteen thousand), read once for the cases that take the
    repository's own: every caller gets rows of its own."""
    real, read = dj.load_rows, {}

    home = dj.SUMMARY_CSV, dj.ROOT

    def load_rows(path=None):
        if path is None and (dj.SUMMARY_CSV, dj.ROOT) != home:
            return real()       # a case with a repository of its own
        path = path or dj.SUMMARY_CSV
        try:
            state = (path, os.stat(path).st_mtime_ns, os.stat(path).st_size)
        except OSError:
            return real(path)
        if state not in read:
            read[state] = real(path)
        return [dict(r) for r in read[state]]
    dj.load_rows = load_rows


def entry_catalog_test(dj, tmp):
    """Exercise the per-file environment, including the actual dry-run launch and storage plan."""
    root = Path(tmp) / "entry-catalog"
    root.mkdir()
    base_catalog = root / "base.json"
    base_catalog.write_text(json.dumps({"litert-lm": [{"id": "base-id", "hfRepoId": "org/base",
                                                        "primaryFile": "base.litertlm",
                                                        "hfFilePatterns": ["base.litertlm"]}]}))
    extra_catalog = "models/updates-pairs-catalog.json"
    pair = json.loads((Path(ROOT) / extra_catalog).read_text())["litert-lm"][0]
    caller_catalog = root / "caller.json"
    caller_catalog.write_text(json.dumps({"litert-lm": [dict(pair, hfRepoId="org/caller"),
                                                        {"id": "base-id", "hfRepoId": "org/caller-base"}]}))
    anchor, ordinary, extra, following = (root / name for name in ("anchor.cells", "set.cells", "extra.cells", "following.cells"))
    base_row = "android litert-lm base-id short-chat backend=cpu file=base.litertlm\n"
    anchor_row = base_row.strip() + " anchor=1\n"
    anchor.write_text(anchor_row)
    ordinary.write_text(anchor_row)
    extra_row = f"android litert-lm {pair['id']} short-chat backend=cpu file={pair['primaryFile']}"
    extra.write_text(extra_row + "\n" + extra_row.replace("short-chat", "native-benchmark-1024x256") + " runs=2\n")
    following.write_text(base_row)
    entry = {"cells": str(extra), "tag": "pairs", "extra_catalog": extra_catalog}
    dev = {"platform": "android", "display": "Catalog test", "identifier": "TEST", "serial": "TEST",
           "env": {"BENCH_EXTRA_CATALOG": str(base_catalog), "OTHER": "keep"},
           "extra_cells": [entry, {"cells": str(following), "tag": "following"}], "expected_hours": 2}
    schedule = {"cells": str(ordinary), "anchors": str(anchor), "devices": {"test": dev}}
    args = argparse.Namespace(suffix=None, dry_run=True, cells=None, part=None)
    before = dict(dev["env"])
    blob = root / "cached-file"
    blob.write_bytes(b"model")
    found = dj.measured_files.Found(dj.measured_files.HERE, str(blob), None, None, "", str(blob))
    find = mock.Mock(return_value=found)
    counted = []
    plan_stages = dj.hold_eta.plan_stages

    def capture_plan(*args, **kwargs):
        stages = plan_stages(*args, **kwargs)
        counted.extend(stages)
        return stages

    def dry_run():
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code, _, _, dirs = dj.attempt(schedule, "test", dev, 1, args)
        return code, dirs, buf.getvalue()

    with mock.patch.dict(os.environ), mock.patch.object(dj.measured_files, "find", find), \
            mock.patch.dict(dj.PREFLIGHT, {"android": lambda d, dry, files: {"free_gb": 100}}), \
            mock.patch.object(dj, "sitting_left", return_value=None), \
            mock.patch.object(dj, "sh", return_value=(0, "")), \
            mock.patch.object(dj, "LOG_DIR", str(root)), \
            mock.patch.object(dj.hold_eta, "plan_stages", side_effect=capture_plan), \
            mock.patch.object(dj.hold_eta, "history", return_value={"stages": {}, "launches": {}, "rounds": {}, "leads": {}}):
        os.environ.pop("BENCH_EXTRA_CATALOG", None)
        expected = dj.device_env(dev)
        ok(dj.device_env(dev, entry) == dict(expected, BENCH_EXTRA_CATALOG=extra_catalog)
           and dj.device_env(dev, dev["extra_cells"][1]) == expected and dev["env"] == before,
           "entry catalog: overrides its own environment only")
        without_default = dict(dev, env={})
        ok(dj.device_env(without_default, entry).get("BENCH_EXTRA_CATALOG") == extra_catalog
           and "BENCH_EXTRA_CATALOG" not in dj.device_env(without_default, dev["extra_cells"][1]),
           "entry catalog: a device with no default gets a catalog only for the named entry")
        code, dirs, output = dry_run()
        matrix = [line for line in output.splitlines() if "bench matrix " in line]
        ok(code == dj.EXIT_OK and len(dirs) == 4 and len(matrix) == 4
           and all(f"BENCH_EXTRA_CATALOG={str(base_catalog)!r}" in matrix[i] for i in (0, 1, 3))
           and f"BENCH_EXTRA_CATALOG={extra_catalog!r}" in matrix[2],
           "entry catalog: dry-run anchor, set, extra and following entry have their respective environments")
        ok(mock.call(pair["hfRepoId"], pair["primaryFile"], None) in find.call_args_list
           and mock.call("base-id", "base.litertlm", None) in find.call_args_list
           and not any(call.args[0] == "org/base" for call in find.call_args_list),
           "entry catalog: dry-run storage resolves only the catalog entry; ordinary IDs remain literal")
        extra_stages = [stage for stage in counted if stage.cells == str(extra)]
        expected_rows = [(dj.hold_eta.launch_label("litert-lm", "cpu", pair["id"], task), runs, False)
                         for task, runs in (("short-chat", 3), ("native-benchmark-1024x256", 2))]
        ok(len(extra_stages) == 1 and [row[:3] for row in extra_stages[0].rows] == expected_rows
           and "the hold would read expected_release" in output and "WARN hold release estimate" not in output,
           "entry catalog: hold estimate counts both extra rows and their five launches")
        ok(dj.cells_repos([str(extra), str(ordinary)], dev) == {pair["hfRepoId"]},
           "entry catalog: storage repo lookup remaps only explicitly annotated files")
        with mock.patch.dict(os.environ, {"BENCH_EXTRA_CATALOG": str(root / "missing.json")}):
            ok(dj.cells_repos([str(ordinary)], dev) == set()
               and dj.android_push_need_gb("TEST", str(ordinary), dev)[1] == [],
               "entry catalog: ordinary storage lookup does not open even a missing caller catalog")
        # A part (and its rungs) or a storage half uses the same lookup.
        for field in ("parts", "split"):
            other = dict(dev, extra_cells=[], **{field: [dict(entry, rungs=[str(following)])]})
            ok(dj.plan_entry(other, str(extra))["extra_catalog"] == extra_catalog
               and dj.plan_entry(other, str(following))["extra_catalog"] == extra_catalog,
               f"entry catalog: {field} lookup includes its payload files")
        os.environ["BENCH_EXTRA_CATALOG"] = str(caller_catalog)
        find.reset_mock()
        code, _, output = dry_run()
        matrix = [line for line in output.splitlines() if "bench matrix " in line]
        ok(code == dj.EXIT_OK and len(matrix) == 4
           and all(f"BENCH_EXTRA_CATALOG={str(caller_catalog)!r}" in line for line in matrix)
           and mock.call("org/caller", pair["primaryFile"], None) in find.call_args_list
           and mock.call("base-id", "base.litertlm", None) in find.call_args_list
           and not any(call.args[0] == "org/caller-base" for call in find.call_args_list),
           "entry catalog: caller wins for execution and annotated storage; ordinary storage stays literal")
        os.environ.pop("BENCH_EXTRA_CATALOG")

        # Sufficient storage used to select the full set, discarding the half override.
        split_dev = dict(dev, extra_cells=[], split=[{"cells": str(ordinary)}, entry], storage_gb_full=10)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code, _, _, dirs = dj.attempt(schedule, "test", split_dev, 1, args)
        matrix = [line for line in buf.getvalue().splitlines() if "bench matrix " in line]
        ok(code == dj.EXIT_OK and len(dirs) == 3 and len(matrix) == 3
           and f"BENCH_EXTRA_CATALOG={str(base_catalog)!r}" in matrix[1]
           and f"BENCH_EXTRA_CATALOG={extra_catalog!r}" in matrix[2],
           "entry catalog: high free space still selects the split files with their own environments")

        # Deferred rows carry their source catalog even when the same sitting has ordinary rows.
        now = datetime.datetime.now().astimezone()
        sessions = [(now, "ordinary"), (now, "extra")]
        sources = {"ordinary": str(ordinary), "extra": str(extra)}
        gates = {"ordinary": {"deferred": [base_row.strip()]}, "extra": {"deferred": [extra_row]}}
        left = dj.plan_left(schedule, dev, sessions, sources, now - datetime.timedelta(days=1), gates)
        ok(left.get("rerun_catalogs") == {None: [base_row.strip()], extra_catalog: [extra_row]},
           "entry catalog: week planning retains the originating catalog for each deferred row")
        with mock.patch.object(dj, "sitting_left", return_value=left):
            code, _, output = dry_run()
        matrix = [line for line in output.splitlines() if "bench matrix " in line and "/rerun-" in line]
        generated = list(root.glob("rerun-*.cells"))
        legacy = next((f for f in generated if dj.entry_catalog(dev, str(f)) is None), None)
        special = next((f for f in generated if dj.entry_catalog(dev, str(f)) == extra_catalog), None)
        ok(code == dj.EXIT_OK and len(matrix) == 2 and len(generated) == 2
           and legacy is not None and legacy.read_text() == dj.rerun_rows_text(schedule, dev, [base_row.strip()])
           and special is not None and extra_row in special.read_text()
           and any(f"BENCH_EXTRA_CATALOG={str(base_catalog)!r}" in line for line in matrix)
           and any(f"BENCH_EXTRA_CATALOG={extra_catalog!r}" in line for line in matrix),
           "entry catalog: rerun files are grouped by catalog with the ordinary file byte-for-byte unchanged")

        # Retakes likewise use their source file's override, with ordinary retakes kept separate.
        retakes = [dict(id=name, slug=name, cells_file=str(source), row=row, model=name, backend="cpu",
                        task="short-chat", identifier="TEST", red_campaign="missing", line=1, metrics=[])
                   for name, source, row in (("ordinary", ordinary, base_row.strip()), ("extra", extra, extra_row))]
        with mock.patch.object(dj.regression_watch, "pending_retakes", return_value=retakes), \
                mock.patch.object(dj, "post_sitting"), contextlib.redirect_stdout(io.StringIO()) as buf:
            code = dj.retake_sitting(schedule, "test", dev, args)
        generated = list(root.glob("retake-*.cells"))
        legacy = next((f for f in generated if dj.entry_catalog(dev, str(f)) is None), None)
        special = next((f for f in generated if dj.entry_catalog(dev, str(f)) == extra_catalog), None)
        legacy_text, _ = dj.regression_watch.retake_cells_text(dj.ROOT, str(anchor), "android", retakes[:1])
        ok(code == dj.EXIT_OK and len(generated) == 2 and legacy is not None and legacy.read_text() == legacy_text
           and special is not None and extra_row in special.read_text()
           and any("bench matrix " in line and str(special.name) in line and f"BENCH_EXTRA_CATALOG={extra_catalog!r}" in line
                   for line in buf.getvalue().splitlines()),
           "entry catalog: retake files retain the source catalog and ordinary retake bytes")
        # a pair of versions whose older build is not here: no session of the night, but the evening step has it, and so fetches the build
        pair = dict(retakes[0], id="pair", pair={"older": "v0.0.1", "row": base_row.strip() + " engine-build=v0.0.1 beside=v0.0.1"})
        with mock.patch.object(dj.regression_watch, "pending_retakes", return_value=[pair]), mock.patch.dict(os.environ, {"BENCH_ANDROID_BIN_DIR": str(root)}), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            waits, evening = dj.retake_groups("test", dev), dj.retake_groups("test", dev, builds=False)
            (root / "v0.0.1").mkdir()
            there = dj.retake_groups("test", dev)
        ok(waits == {} and [g for g in evening.values()] == [[pair]] and there == evening and "retake pair waits: the build v0.0.1 of its pair is not on this computer" in buf.getvalue(),
           f"a pair waits for its older build, and the evening step takes it along ({waits}, {len(evening)}, {len(there)})")
        ok(dev["env"] == before, "entry catalog: device defaults remain untouched")
    dj.check_extra_catalogs(schedule)
    for invalid in ([], "", None):
        try:
            dj.check_extra_catalogs({"devices": {"test": dict(dev, extra_cells=[dict(entry, extra_catalog=invalid)])}})
            rejected = False
        except ValueError:
            rejected = True
        ok(rejected, f"entry catalog: schedule lint rejects {invalid!r}")


def android_prune_cases(tmp, dj):
    print("--- Android sitting close: prune outside the device's weekly plan")
    root = Path(tmp) / "prune"
    root.mkdir()
    manifest = Path(tmp) / "state" / "phone-files.json"
    ps = manifest.with_name("ps.txt")
    dev_dir = dj.ANDROID_DEV_DIR

    def cells(name):
        path = root / (name + ".cells")
        path.write_text(f"android litert-lm org/{name} short-chat backend=cpu file={name}.litertlm\n")
        return str(path)

    anchor, whole, half, extra, part, rung, hand = map(cells, ("anchor", "whole", "half", "extra", "part", "rung", "hand"))
    # on the phone the folder has its last name only (run_cell.ortgenai_dev_dir), whatever it hangs under in the repo
    onnx_dir = "onnx-community_Qwen3-0.6B-ONNX_cpu-int4-kld-block-128"
    onnx_variant = "cpu_and_mobile/cpu-int4-kld-block-128"
    with open(extra, "a") as fh:
        fh.write("android onnxruntime-genai onnx-community/Qwen3-0.6B-ONNX short-chat "
                 f"backend=cpu file=onnxruntime/{onnx_variant}\n")
    schedule = {"anchors": anchor, "cells": whole}
    hold_path = root / "phone.hold"
    hold = dj.PhoneHold("fake-hold-cli", str(hold_path))
    dev = {"platform": "android", "serial": "FAKE-PRUNE", "display": "Fake prune", "identifier": "Fake prune",
           "hold": str(hold_path), "split": [{"cells": half}], "extra_cells": [{"cells": extra, "tag": "extra"}]}

    def copies(name):
        base = f"org_{name}_{name}.litertlm"
        return [f"{dev_dir}/models/{base}", f"{dev_dir}/models/{base}.sha256",
                f"{dev_dir}/models/{base}_1_2.xnnpack_cache",
                f"{dev_dir}/models/{base}_1_2_mldrift_program_cache.bin",
                f"{dev_dir}/markers/{base}.gpu.cachebuilt",
                f"{dev_dir}/engines/v1/models/{base}_1_2_mldrift_program_cache.bin",
                f"{dev_dir}/engines/v2/models/{base}.cache"]

    protected = [f"{dev_dir}/engines/v1/bin/llama-cli", f"{dev_dir}/records/hand.json",
                 f"{dev_dir}/ortgenai-0.17.0-p2-ort1.32.0/ortgenai_run",   # the tool of the extra file's ONNX Runtime GenAI row
                 f"{dev_dir}/engines/v1/models/libsidebuild.so",   # not a cache: an engine's own file stays
                 f"{dev_dir}/markers/other.txt", "/data/local/tmp/other/models/old.gguf"]
    plan = {p for name in ("anchor", "whole", "half", "extra") for p in copies(name)}
    onnx_files = {f"{dev_dir}/models/{onnx_dir}/model.onnx",
                  f"{dev_dir}/models/{onnx_dir}/config.json",
                  f"{dev_dir}/models/{onnx_dir}.sha256"}
    plan.update(onnx_files)
    stale = set(copies("hand") + copies("old") + [f"{dev_dir}/models/old file's.gguf"])
    stale.add(f"{dev_dir}/models/{onnx_dir}2/config.json")
    whole_bundle = f"{dev_dir}/models/org_whole_whole.litertlm_bundle/weights.bin"
    plan.add(whole_bundle)
    stale.add(f"{dev_dir}/models/old-bundle/weights.bin")
    # The stale marker alone must go even if its model was already removed.
    stale.add(f"{dev_dir}/markers/orphan.gguf.cpu.cachebuilt")
    expected = plan | set(protected)
    initial = {p: 32 * 1024 * 1024 for p in expected | stale}

    def read_files():
        return set(json.loads(manifest.read_text()))

    def prune(device=dev, dry=False, inventory=initial):
        manifest.write_text(json.dumps(inventory))
        hold_path.write_text(json.dumps({"pid": os.getpid()}))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            dj.android_prune(dev["serial"], device, dry, schedule=schedule, hold=None if dry else hold)
        return buf.getvalue()

    try:
        output = prune()
        deleted = [line for line in output.splitlines() if "android prune: deleted " in line]
        ok(read_files() == expected and len(deleted) == len(stale)
           and all(any(f"deleted {p} (33554432 bytes)" in line for line in deleted) for p in stale),
           "prune: keeps weekly anchor, whole, half and extra models and caches; deletes stale copies, caches, "
           "orphan marker and side-build caches, logs each size; keeps binaries and records")
        ok(onnx_dir in dj.android_models_of(extra, dev)
           and onnx_files <= read_files() and f"{dev_dir}/models/{onnx_dir}2/config.json" not in read_files(),
           "prune: a planned ONNX variant keeps its entire top-level directory")
        ok(all(p in read_files() for p in plan if p.endswith(".sha256"))
           and all(p not in read_files() for p in stale if p.endswith(".sha256")),
           "prune: kept model bases retain their .sha256 side files and stale bases lose theirs")
        free = [line.split(": ")[-1] for line in output.splitlines() if "android prune: free " in line]
        ok(len(free) == 2 and float(free[0].split()[0]) < float(free[1].split()[0]),
           f"prune: free space logged before and after ({free})")
        part_dev = dict(dev, parts=[{"tag": "p", "cells": part, "rungs": [rung]}])
        part_inventory = dict(initial, **{p: 123 for name in ("part", "rung") for p in copies(name)})
        prune(part_dev, inventory=part_inventory)
        ok(read_files() == (expected - set(copies("whole") + [whole_bundle])) | set(copies("part") + copies("rung")),
           "prune: device in parts keeps its parts and rungs, plus split, extras and anchors")
        output = prune(dict(dev, prune=False))
        ok(read_files() == set(initial) and not output, "prune: prune=false leaves every file untouched")
        output = prune(dry=True)
        ok(read_files() == set(initial) and output.count("[dry-run] android prune: delete ") == len(stale)
           and "[dry-run] android prune: free before:" in output and "[dry-run] android prune: free after:" in output,
           "prune: dry run logs the deletions and free space without changing files")
        lock_path = Path(dj.ANDROID_LOCK_DIR) / f"edge-llm-bench-android-{dev['serial']}.lock"
        base, was = "org_extra_extra.litertlm", Path(extra).read_text()
        Path(extra).write_text(was + "android litert-lm org/extra short-chat backend=cpu engine-build=v9.0.0 beside=v9.0.0 "
                                     "file=extra.litertlm\n")
        new = [f"{dev_dir}/engines/v9.0.0/models/{base}_1_2.xnnpack_cache", f"{dev_dir}/markers/{base}.cpu.v9.0.0.sidecache.cachebuilt"]
        output = prune(inventory=dict(initial, **{p: 1024 for p in new}))
        Path(extra).write_text(was)
        ok(read_files() == expected and "the caches of v9.0.0 go" in output,
           f"prune: what a stopped run left of a release beside the pinned one goes ({sorted(read_files() ^ expected)})")

        # Exercise the actual sitting finalizer with fake adb. The models must
        # still exist during every launch, and the hold release observes pruning.
        for case, override, run_rc, admitted, want, linger, after_poll in (
                ("scheduled", None, 0, True, dj.EXIT_OK, None, None),
                ("--cells", hand, 0, True, dj.EXIT_OK, None, None),
                ("anchor rejected", hand, 0, False, dj.EXIT_ABORTED, None, None),
                ("exception", hand, 0, True, "exception", None, None),
                ("hold None", hand, 0, True, dj.EXIT_OK, None, None),
                ("hold replaced", hand, 0, True, dj.EXIT_OK, None, None),
                ("anchor timeout: lock clears", hand, 124, True, dj.EXIT_TIMEOUT, "lock", "clear"),
                ("anchor timeout: lock stays", hand, 124, True, dj.EXIT_TIMEOUT, "lock", "stay"),
                ("payload timeout: engine clears", hand, 124, True, dj.EXIT_TIMEOUT, "engine", "clear"),
                ("payload timeout: engine stays", hand, 124, True, dj.EXIT_TIMEOUT, "engine", "stay"),
                ("payload timeout: hold lost while waiting", hand, 124, True, dj.EXIT_TIMEOUT, "engine", "lose hold")):
            manifest.write_text(json.dumps(initial))
            hold_path.unlink(missing_ok=True)
            ps.unlink(missing_ok=True)
            launches, released = [], []
            elapsed = 0

            def acquire(*args, **kwargs):
                if case == "hold None":
                    return None
                hold_path.write_text(json.dumps({"pid": os.getpid()}))
                return hold

            def run(file, *args, **kwargs):
                launches.append(file)
                if read_files() != set(initial):
                    raise AssertionError("model pruned before the last run returned")
                if case == "exception":
                    raise RuntimeError("fake capture failed")
                if case == "hold replaced" and file != anchor:
                    hold_path.write_text(json.dumps({"pid": os.getpid() + 1}))
                rc = run_rc if (case.startswith("anchor timeout") or file != anchor) else 0
                if rc == 124 and linger == "lock":
                    dj.fcntl.flock(lock, dj.fcntl.LOCK_EX | dj.fcntl.LOCK_NB)
                elif rc == 124 and linger == "engine":
                    engine = "et_native_bench" if after_poll == "stay" else "litert_lm"
                    ps.write_text(f"shell 123 1 0 0 0 0 S {engine}\n")
                return rc

            real_sleep = dj.time.sleep

            def poll(seconds):
                nonlocal elapsed
                if seconds != dj.ANDROID_PRUNE_POLL_S:
                    # subprocess polls a child it waits for with time.sleep too (0.5 ms and up, on a busy machine)
                    return real_sleep(seconds)
                if read_files() != set(initial) or dj.read_hold(str(hold_path))["pid"] != os.getpid():
                    raise AssertionError("models or hold lost before the wait finished")
                elapsed += seconds
                if after_poll == "clear":
                    dj.fcntl.flock(lock, dj.fcntl.LOCK_UN)
                    ps.unlink(missing_ok=True)
                elif after_poll == "lose hold":
                    hold_path.unlink()

            def release(hold):
                released.append((hold, read_files()))

            args = argparse.Namespace(suffix="prune-selftest", cells=override, dry_run=False)
            with contextlib.ExitStack() as stack:
                lock = stack.enter_context(lock_path.open("a"))
                stack.enter_context(mock.patch.dict(dj.PREFLIGHT, {"android": lambda *a: {"free_gb": 60}}))
                for attr, value in {"HOLD_KEEPER": None, "sitting_left": lambda *a: None,
                                    "hold_acquire": acquire, "hold_release": release,
                                    "run_matrix": run, "release_estimate": lambda *a: None,
                                    "admit": lambda *a, **kw: (admitted, "fake admission", {}),
                                    "cells_with_records": lambda *a: (1, 1), "write_session": lambda *a: None}.items():
                    stack.enter_context(mock.patch.object(dj, attr, value))
                # the fake phone's files have no contents to read: its tool counts as the pinned one
                stack.enter_context(mock.patch.object(dj.phone_runner(), "side_build_witness", lambda *a: None))
                stack.enter_context(mock.patch.object(dj.time, "monotonic", side_effect=lambda: elapsed))
                stack.enter_context(mock.patch.object(dj.time, "sleep", side_effect=poll))
                buf = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                try:
                    code = dj.attempt(schedule, "prune", dev, 1, args)[0]
                except RuntimeError as e:
                    code = "exception" if str(e) == "fake capture failed" else str(e)
            wanted_launches = ([anchor] if case.startswith("anchor timeout") or case in ("anchor rejected", "exception") else
                               [anchor, hand] if override else [anchor, whole, extra])
            skipped = case in ("hold None", "hold replaced") or after_poll in ("stay", "lose hold")
            wanted_files = set(initial) if skipped else expected
            wanted_hold = None if case == "hold None" else hold
            output = buf.getvalue()
            waited = (dj.ANDROID_PRUNE_WAIT_S if after_poll == "stay" else
                      dj.ANDROID_PRUNE_POLL_S if after_poll in ("clear", "lose hold") else 0)
            reason = ("did not acquire the phone hold" if case == "hold None" else
                      "no longer owns the phone hold" if case == "hold replaced" or after_poll == "lose hold" else
                      "prune skipped after 120s" if after_poll == "stay" else "android prune: deleted")
            blocker = "campaign lock held" if linger == "lock" else "engine processes running"
            ok(code == want and launches == wanted_launches and released == [(wanted_hold, wanted_files)]
               and elapsed == waited and reason in output and (not linger or blocker in output)
               and (not skipped or "android prune: deleted" not in output),
               f"prune: {case} sitting {'skips' if skipped else 'prunes'} before hold release "
               f"(exit {code}, waited {elapsed}s)")
    finally:
        manifest.unlink(missing_ok=True)
        ps.unlink(missing_ok=True)
        hold_path.unlink(missing_ok=True)


def set_up():
    """What every group of cases starts from -> (its temp dir, dashboard_job, the fake phone's folder)."""
    tmp = tempfile.mkdtemp(prefix="dashboard-job-selftest-")
    state = os.path.join(tmp, "state")
    bin_dir = os.path.join(tmp, "bin")
    os.makedirs(state)
    os.makedirs(bin_dir)
    open(os.path.join(state, "devices.txt"), "w").close()
    for name, text in (("adb", FAKE_ADB.replace("__STATE__", repr(state))),
                       ("gtimeout", "#!/bin/sh\nshift 2\nexec \"$@\"\n")):  # GNU coreutils' name on macOS; CI has none
        with open(os.path.join(bin_dir, name), "w") as fh:
            fh.write(text)
        os.chmod(os.path.join(bin_dir, name), 0o755)
    os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
    answer_here(os.path.join(bin_dir, "adb"))

    import dashboard_job as dj
    read_rows_once(dj)
    dj.phone_runner()       # loaded once a process, before a case sets an environment of its own
    # the per-device job locks live under LOG_DIR; keep the selftest's probes and
    # its held lock inside the temp dir, never under logs/dashboard-job
    dj.LOG_DIR = os.path.join(tmp, "logs")
    dj.ANDROID_LOCK_DIR = tmp
    # no phone of the cases has a llama.cpp file of its own, but for the case that gives it one
    dj.phone_runner().phone_settings.LLAMA_CPU.clear()
    return tmp, dj, state


def choice_cases(tmp, dj, state):
    """The device choice, admission, the side builds, the lab unit's sitting and the guards of the hosts."""
    bin_dir = os.path.join(tmp, "bin")
    REAL_PGREP = dj.pgrep   # the module's own; later cases replace dj.pgrep with fakes
    dj.LOCAL_PATHS = os.path.join(tmp, "no-local-paths.json")   # what this computer has set for itself is no part of a case

    # the schedule's BENCH_EXTRA_CATALOG is a default a caller's own catalog overrides (2026-12-20)
    mac = {"platform": "mac", "env": {"BENCH_EXTRA_CATALOG": "models/extra-catalog.json", "OTHER": "1"}}
    saved = os.environ.pop("BENCH_EXTRA_CATALOG", None)
    try:
        ok(dj.device_env(mac) == {"BENCH_EXTRA_CATALOG": "models/extra-catalog.json", "OTHER": "1"},
           "device env: with no caller catalog the schedule's extra catalog goes to the runner")
        os.environ["BENCH_EXTRA_CATALOG"] = "/x/updates-pairs-catalog.json"
        ok(dj.device_env(mac) == {"BENCH_EXTRA_CATALOG": "/x/updates-pairs-catalog.json", "OTHER": "1"},
           "device env: a caller's own BENCH_EXTRA_CATALOG is kept, the rest stays")
    finally:
        os.environ.pop("BENCH_EXTRA_CATALOG", None)
        if saved is not None:
            os.environ["BENCH_EXTRA_CATALOG"] = saved

    entry_catalog_test(dj, tmp)

    # the busy check reads the script a process runs, not text that names one: a shell given its program with -c, a
    # wrapper, an ssh client, an editor
    ps_text = """  101 /bin/zsh -c source x; bash wrapper.sh dir -- 'read scripts/bench_matrix_mac.sh'
  102 /bin/bash /x/wrapper.sh dir -- text naming bench_matrix_mac.sh
  103 /bin/bash /x/scripts/bench_matrix_mac.sh run m.cells
  104 /usr/local/bin/tool new text naming bench_matrix_mac.sh, yardstick run and scripts/ortgenai_mac.py
  105 bash -eo pipefail /x/scripts/bench_matrix_mac.sh run m.cells
  106 ssh build-host cd /x && python3 edit_run_cell.py tree/android/bench/run_cell.py
  107 ssh build-host cat > /x/android/bench/run_cell.py
  108 python3 edit_run_cell.py tree/android/bench/run_cell.py
  109 vim android/bench/run_cell.py
  110 grep -n serial android/bench/run_cell.py android/bench/run_campaign.py
  111 scp android/bench/run_cell.py build-host:/x/
  112 /x/Python.app/Contents/MacOS/Python /x/android/bench/run_cell.py --serial A --model m
  113 python3 -X dev android/bench/run_cell.py --serial A
  114 python3 -uW ignore -Xutf8 -B android/bench/run_campaign.py m.cells
  115 python3 -m pytest android/bench/run_cell.py
  116 python3 -c import time; time.sleep(9) android/bench/run_cell.py
  117 python3 - android/bench/run_cell.py
  118 env -u HOME BENCH_ANDROID_SERIAL=A python3 android/bench/run_campaign.py m.cells
  119 gtimeout 600 /x/Release/yardstick run --runtime mlx-swift
  120 /x/Release/yardstick run --runtime mlx-swift
  121 /x/Release/yardstick version
  122 /x/venv/bin/python /x/scripts/ortgenai_mac.py --output o.jsonl
  123 python3 scripts/test_ortgenai_mac.py
  124 bash scripts/bench_matrix_iphone.sh run m.cells
  125 /x/venv/bin/python -X dev -m ortgenai_mac scripts/ortgenai_mac.py
  126 ssh -o BatchMode=yes build-host python3 android/bench/run_cell.py --serial A
  127 rsync -a android/bench/run_campaign.py build-host:t/
  128 git -C /x log --oneline -- android/bench/run_cell.py
  129 bash /x/wrapper.sh -- python3 android/bench/run_campaign.py m.cells
  130 python3 android/bench/run_cell.py.bak
  131 tail -f logs/bench_matrix_mac.sh.log
"""
    real_sh = dj.sh
    dj.sh = lambda cmd, **kw: (0, ps_text) if cmd[0] == "ps" else (1, "")
    try:
        for name, want in (("bench_matrix_mac.sh", ["103", "105"]), ("run_campaign.py|run_cell.py", ["112", "113", "114", "118"]),
                           ("yardstick run", ["120"]), ("scripts/ortgenai_mac.py", ["122"]), ("bench_matrix_iphone.sh", ["124"])):
            seen = REAL_PGREP(name)
            ok([ln.split()[0] for ln in seen] == want and all("\n  " + ln + "\n" in "\n" + ps_text for ln in seen),
               f"busy check: {name}: only the processes that run it count ({[ln.split()[0] for ln in seen]})")
        dj.sh = lambda cmd, **kw: (1, "")
        try:
            got = REAL_PGREP("run_cell.py")
        except dj.Busy as e:
            got = f"busy: {e}"
        ok(str(got).startswith("busy: the process list could not be read"), f"busy check: no process list: busy ({got})")
    finally:
        dj.sh = real_sh
    # and on this computer's own list: a driver started as the bench starts it, under a path with blanks too, whole or from its
    # folder, and with an interpreter there; and the processes that only name one
    probe, edits = os.path.join(tmp, "probe", "run_cell.py"), os.path.join(tmp, "probe", "edit.py")
    folder = os.path.join(tmp, "a phone's  bench")
    blank = os.path.join(folder, "my run", "run_cell.py")
    for path in (probe, blank, edits):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("import time\ntime.sleep(60)\n")
    python = os.path.join(folder, "python3")
    os.symlink(sys.executable, python)
    procs = [subprocess.Popen(cmd, cwd=cwd) for cmd, cwd in (
        ([sys.executable, probe, "--serial", "A"], None), ([sys.executable, "-X", "dev", probe], None), ([sys.executable, blank, "x"], None),
        ([sys.executable, "my run/run_cell.py", "x"], folder), ([python, "-u", blank], None), ([python, probe], None),
        ([sys.executable, "-c", "import time; time.sleep(60)", probe], None), ([sys.executable, "edit.py", "tree/run_cell.py"], os.path.dirname(probe)),
        ([sys.executable, edits, blank], None), (["tail", "-f", blank], None))]
    try:
        end = time.monotonic() + 20
        while True:         # a child is this test's own copy until its program starts
            seen = {ln.split()[0] for ln in REAL_PGREP("run_campaign.py|run_cell.py")}
            if {str(p.pid) for p in procs[:6]} <= seen or time.monotonic() > end:
                break
            time.sleep(0.1)
        ok([str(p.pid) in seen for p in procs] == [True] * 6 + [False] * 4,
           "busy check, on the real process list: run_cell.py counts, with a flag that takes a value and under a path with blanks too; a "
           f"process that names it does not ({[str(p.pid) in seen for p in procs]})")
    finally:
        for p in procs:
            p.kill()
            p.wait()

    android_prune_cases(tmp, dj)

    # the Mac guard's heavy-pipeline rule is anchored at the program the process runs
    # (2026-10-08: two agent CLI sessions' prompt text named the coreai venv's python and
    # the unanchored rule read an idle Mac as busy)
    heavy = dj.mac_heavy_command
    ok(not heavy("/Users/u/.local/bin/claude --model m 'まず coreai-models/.venv/bin/python export_x.py を読んで'"),
       "mac guard: an agent CLI whose prompt names the coreai venv python is not heavy")
    ok(heavy("/Users/u/code/coreai-models/.venv/bin/python export_simple_template.py --L 128"),
       "mac guard: the coreai venv python is heavy")
    ok(heavy("python3 -m coreai.llm.export --platform iOS"), "mac guard: python -m coreai.llm.export is heavy")
    ok(heavy("/Users/u/.venv-et151/bin/python3.12 -m executorch.extension.llm.export.export_llm --config q.yaml"),
       "mac guard: an ExecuTorch export is heavy")
    ok(heavy("/opt/x/release/llm-benchmark --model a.aimodel"), "mac guard: llm-benchmark is heavy")
    ok(not heavy("python3 scripts/build_summary.py"), "mac guard: a summary build is not heavy")
    ok(heavy("/Users/u/code/hf-to-litertlm/.venv/bin/python scripts/convert.py Qwen/Qwen3-1.7B --out x"),
       "mac guard: the hf-to-litertlm one-command export (scripts/convert.py) is heavy")
    ok(not heavy("/Users/u/.local/bin/claude --model m 'read scripts/convert.py first'"),
       "mac guard: an agent CLI whose prompt names convert.py is not heavy")
    # 2026-12-21: a python wrapper (its own script first) whose later operands name an export is not the export
    ok(not heavy("/x/MacOS/Python -I /x/tools/quiet/quiet_yield.py --disk-need 0.01 -- /x/bin/codex exec -m m "
                 "'read scripts/convert.py and export_gemma4.py'"),
       "mac guard: a python wrapper around an agent whose prompt names convert.py is not heavy")
    ok(heavy("/x/MacOS/Python -I -B scripts/convert.py Qwen/Qwen3-1.7B"),
       "mac guard: python with its own flags running scripts/convert.py is heavy")
    ok(heavy("python3 -X importtime -u -m executorch.extension.llm.export.export_llm --config q.yaml"),
       "mac guard: python -X opt -u -m executorch export is heavy")
    # the Mac's HDD gate (2026-11-10): model files that resolve to the USB HDD hold a Mac
    # sitting while hdd_streams.sh counts HDD_STREAMS_BUSY or more; none there, or fewer streams, it
    # passes; the volume gone, it is not ready
    hdir = os.path.join(tmp, "hddgate")
    mnt, ssd, hub = (os.path.join(hdir, x) for x in ("mnt", "ssd", "hub"))
    for d in (mnt, ssd):
        os.makedirs(d)

    def hub_repo(name, target):
        base = os.path.join(hub, "models--" + name.replace("/", "--"))
        os.makedirs(os.path.join(base, "refs"))
        os.makedirs(os.path.join(base, "snapshots", "r1"))
        with open(os.path.join(base, "refs", "main"), "w") as fh:
            fh.write("r1")
        blob = os.path.join(target, name.replace("/", "_"))
        with open(blob, "wb") as fh:
            fh.write(b"x" * 1024)
        os.symlink(blob, os.path.join(base, "snapshots", "r1", "w.bin"))
    hub_repo("org/onhdd", mnt)
    hub_repo("org/onssd", ssd)
    cells_hdd, cells_ssd = os.path.join(hdir, "hdd.cells"), os.path.join(hdir, "ssd.cells")
    with open(cells_hdd, "w") as fh:
        fh.write("# x\nmac mlx-swift org/onssd short-chat anchor=1\nmac llama.cpp org/onhdd/Q4_K_M short-chat\n")
    with open(cells_ssd, "w") as fh:
        fh.write("mac mlx-swift org/onssd short-chat anchor=1\n")
    streams = os.path.join(hdir, "streams.sh")
    saved_hdd = (dj.HDD_MOUNT, dj.HUB_CACHE, dj.HDD_STREAMS)
    dj.HDD_MOUNT, dj.HUB_CACHE, dj.HDD_STREAMS = mnt, hub, streams

    def hdd_gate_says(cells, n):
        with open(streams, "w") as fh:
            fh.write(f"echo {n}\n")
        try:
            dj.hdd_gate([cells])
            return "pass"
        except dj.Busy as e:
            return f"busy: {e}"
        except dj.NotReady as e:
            return f"notready: {e}"
    try:
        hdd_busy, hdd_calm, hdd_none = (hdd_gate_says(cells_hdd, 5), hdd_gate_says(cells_hdd, 2),
                                        hdd_gate_says(cells_ssd, 9))
        os.rename(mnt, mnt + ".gone")
        hdd_gone = hdd_gate_says(cells_hdd, 0)
        os.rename(mnt + ".gone", mnt)
        dj.HDD_STREAMS = ""   # no counter on this machine: neither BENCH_HDD_STREAMS nor ops/local-paths.json
        hdd_unset = hdd_gate_says(cells_hdd, 9)
        saved_local = dj.LOCAL_PATHS
        dj.LOCAL_PATHS = os.path.join(hdir, "local-paths.json")
        with open(dj.LOCAL_PATHS, "w") as fh:
            json.dump({"hdd_streams": streams}, fh)
        hdd_local = dj.local_path("hdd_streams")
        dj.LOCAL_PATHS = saved_local
    finally:
        dj.HDD_MOUNT, dj.HUB_CACHE, dj.HDD_STREAMS = saved_hdd
    ok(dj.cells_repos([cells_hdd]) == {"org/onssd", "org/onhdd"},
       f"hdd gate: the repos the model column names ({sorted(dj.cells_repos([cells_hdd]))})")
    ok(hdd_busy.startswith("busy: the USB HDD that holds 1 of this sitting's model repos")
       and "has 5 data files open" in hdd_busy, f"hdd gate: 5 streams hold a sitting with a file there ({hdd_busy})")
    ok(hdd_calm == "pass" and hdd_none == "pass",
       f"hdd gate: 2 streams, or no file there at 9, pass ({hdd_calm}; {hdd_none})")
    ok(hdd_gone.startswith("notready: 1 model file(s) of this sitting resolve to"),
       f"hdd gate: the volume gone = not ready ({hdd_gone})")
    ok(hdd_unset == "pass" and hdd_local == streams,
       f"hdd gate: no stream counter passes, and ops/local-paths.json names one ({hdd_unset}; {hdd_local})")
    # the Mac measurement window: the sitting flocks the lock schedule.json names and writes the
    # timing label; a lock another process holds is Busy; the release empties it
    import fcntl as _fcntl
    qpath = os.path.join(tmp, "_GPU_LOCK")
    ql = dj.quiet_lock_take({"quiet_lock": qpath}, "m4max 2099-01-01-dashboard-v1-m4max")
    line = open(qpath).read()
    fd2 = os.open(qpath, os.O_RDWR)
    try:
        _fcntl.flock(fd2, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        held = False
    except OSError:
        held = True
    dj.quiet_lock_release(ql)
    try:
        _fcntl.flock(fd2, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        free_after = True
    except OSError:
        free_after = False
    try:
        dj.quiet_lock_take({"quiet_lock": qpath}, "m4max again")
        busy = False
    except dj.Busy:
        busy = True
    _fcntl.flock(fd2, _fcntl.LOCK_UN)
    os.close(fd2)
    ok(line.startswith("dashboard-job m4max 2099-01-01-dashboard-v1-m4max timing pid ") and held and free_after
       and open(qpath).read() == "" and busy and dj.quiet_lock_take({}, "x") is None,
       f"quiet lock: label written and flock held during the sitting, empty and free after, Busy while another "
       f"process holds it, none without schedule quiet_lock ({held}, {free_after}, {busy})")
    # bench work goes last: a free window other jobs want is Busy too, counted as quiet_rank.py counts the
    # jobs a window waits for (a live, not stopped waiter registered in <lock>.waiters/ or
    # <lock>.yield_waiters/, the job a held <lock>.yield_slots/<i> names), and the lock is let go
    # untouched (line and mtime)
    import signal as _signal
    wdir, ydir, sdir = qpath + ".waiters", qpath + ".yield_waiters", qpath + ".yield_slots"
    for d in (wdir, ydir, sdir):
        os.makedirs(d)

    def lock_free():
        fd = os.open(qpath, os.O_RDONLY)
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    def take(label):
        """-> (Busy's reason or None, the lock's line while taken, its flock held while taken)"""
        try:
            q = dj.quiet_lock_take({"quiet_lock": qpath}, label)
        except dj.Busy as e:
            return str(e), None, None
        try:
            return None, open(qpath).read(), not lock_free()
        finally:
            dj.quiet_lock_release(q)

    def untouched():
        return lock_free() and open(qpath).read() == "" and os.stat(qpath).st_mtime_ns == 10 ** 18

    def register(directory, pid, text, mtime=None):
        path = os.path.join(directory, str(pid))
        with open(path, "w") as fh:
            fh.write(text)
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    kids = []

    def child(code, *args):
        p = subprocess.Popen([sys.executable, "-c", code, *args], stdout=subprocess.PIPE, text=True)
        kids.append(p)
        return p

    def hold_slot(name, line):
        """a child that holds slot `name`, its line `line` ({pid} = the child's pid) -> (child, held)"""
        p = child("import fcntl, os, sys, time\n"
                  "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o644)\n"
                  "fcntl.flock(fd, fcntl.LOCK_EX)\n"
                  "os.write(fd, sys.argv[2].replace('{pid}', str(os.getpid())).encode())\n"
                  "print('held', flush=True)\n"
                  "time.sleep(60)\n", os.path.join(sdir, name), line)
        return p, p.stdout.readline().strip() == "held"

    live, stopped = child("import time; time.sleep(60)"), child("import time; time.sleep(60)")
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    try:
        os.utime(qpath, ns=(10 ** 18, 10 ** 18))
        # waiter case: a live window waiter (quiet_hold), whatever its class word, then a live job
        # waiting for a build slot (quiet_yield)
        w = register(wdir, live.pid, "lane x timing")
        waiter_why = take("m4max waiter")[0]
        register(wdir, live.pid, "bench edge-llm-bench x timing")
        bench_why = take("m4max bench waiter")[0]
        waiter_left = untouched()
        os.unlink(w)
        y = register(ydir, live.pid, "bash build.sh")
        yield_why = take("m4max yield waiter")[0]
        yield_left = untouched()
        os.unlink(y)
        # slot case: a held slot whose line starts with its job's pid, then a scheduler's line that
        # names a live root
        h0, h0_held = hold_slot("0", "{pid} bazel --batch build //x")
        slot_why = take("m4max slot")[0]
        h0.kill()
        h0.wait()
        h6, h6_held = hold_slot("6", f"{{pid}} adopted {live.pid}")
        sched_why = take("m4max adopted")[0]
        slot_left = untouched()
        h6.kill()
        h6.wait()
        # free case: no job that can take its turn: dead pids' files, a file older than its pid's process
        # (a reused pid), a stopped waiter, the lock line's holder, held slots whose line names a dead
        # job, slot 0 released with its holder
        os.kill(stopped.pid, _signal.SIGSTOP)
        os.waitpid(stopped.pid, os.WUNTRACED)
        register(wdir, gone.pid, "lane y timing")
        register(ydir, gone.pid, "bash y.sh")
        register(ydir, live.pid, "bash old.sh", mtime=10 ** 9)
        register(wdir, stopped.pid, "lane s timing")
        register(ydir, stopped.pid, "bash s.sh")
        register(wdir, live.pid, "lane h timing")
        with open(qpath, "w") as fh:
            fh.write(f"lane h timing pid {live.pid} since 2099-01-01T00:00:00+0900")
        h1, h1_held = hold_slot("1", f"{gone.pid} bazel --batch build //y")
        h7, h7_held = hold_slot("7", f"{{pid}} thaw {gone.pid} z")
        free_why, free_line, free_held = take("m4max free")
    finally:
        for p in kids:
            if p.poll() is None:
                p.kill()
                p.wait()
    ok(waiter_why is not None and f"1 job(s) waiting for the window (pid {live.pid}: lane x timing)" in waiter_why
       and bench_why is not None and f"(pid {live.pid}: bench edge-llm-bench x timing)" in bench_why
       and "build slot" not in waiter_why and waiter_left,
       f"quiet lock, bench goes last: a live window waiter registered next to the lock = Busy, a bench one "
       f"too, the lock let go untouched ({waiter_why}; {bench_why}; untouched {waiter_left})")
    ok(yield_why is not None and f"1 job(s) waiting for a build slot (pid {live.pid}: bash build.sh)" in yield_why
       and "waiting for the window" not in yield_why and yield_left,
       f"quiet lock, bench goes last: a live job registered waiting for a build slot = Busy, the lock let go "
       f"untouched ({yield_why}; untouched {yield_left})")
    ok(h0_held and h6_held and slot_why is not None
       and f"1 job(s) holding a build slot (pid {h0.pid}: slot 0: {h0.pid} bazel" in slot_why
       and sched_why is not None and f"(pid {live.pid}: slot 6: {h6.pid} adopted {live.pid})" in sched_why
       and "waiting for" not in slot_why + sched_why and slot_left,
       f"quiet lock, bench goes last: a held build slot = Busy for the job its line names (a scheduler's "
       f"line: its root), the lock let go untouched ({slot_why}; {sched_why}; untouched {slot_left})")
    ok(h1_held and h7_held and free_why is None and (free_line or "").startswith("dashboard-job m4max free timing pid ")
       and free_held and open(qpath).read() == "",
       f"quiet lock, bench goes last: dead and reused-pid files, a stopped waiter, the lock line's holder, "
       f"slots held for dead jobs and a released slot leave it free: taken and released ({free_why})")
    # the Mac priority under a QUIET_LANE key (priority_rank): a sitting by hand whose QUIET_LANE names a key of
    # the table gives way only to the jobs ranked as good as the key or better; no QUIET_LANE, a key the
    # table does not hold, or no quiet_rank.py = every job counts, as the nightly sitting always did. A stub
    # quiet_rank.py ranks the live waiter from ranks.json.
    qtools = os.path.join(tmp, "qtools")
    os.makedirs(qtools)
    with open(os.path.join(qtools, "quiet_rank.py"), "w") as fh:
        fh.write("import json, os\n"
                 "HERE = os.path.dirname(os.path.abspath(__file__))\n"
                 "def _t():\n"
                 "    with open(os.path.join(HERE, 'ranks.json')) as fh:\n"
                 "        return json.load(fh)\n"
                 "def match(env, label, text, cwd):\n"
                 "    wanted = env.get('QUIET_LANE', '')\n"
                 "    hits = sorted((r, k) for k, r in _t()['keys'].items() if k in wanted)\n"
                 "    return (hits[0][0], hits[0][1], 'QUIET_LANE') if hits else None\n"
                 "class _P:\n"
                 "    def __init__(self, pid):\n"
                 "        self.pid = pid\n"
                 "def proc(pid):\n"
                 "    return _P(pid)\n"
                 "class Job:\n"
                 "    def __init__(self, p, kind):\n"
                 "        self.rank = _t()['pids'].get(str(p.pid), 4)\n")

    def ranks(keys, pids):
        with open(os.path.join(qtools, "ranks.json"), "w") as fh:
            json.dump({"keys": keys, "pids": {str(k): v for k, v in pids.items()}}, fh)
    saved_env = {k: os.environ.get(k) for k in ("QUIET_LANE", "BENCH_QUIET_TOOLS")}
    lw = child("import time; time.sleep(900)")  # it must outlive the five cases, on a busy machine too
    try:
        with open(qpath, "w"):
            pass
        os.environ["BENCH_QUIET_TOOLS"] = qtools
        ranks({"bench-mac-1114": 1}, {lw.pid: 2})
        lw_file = register(wdir, lw.pid, "other z timing")
        os.environ.pop("QUIET_LANE", None)
        prio_none = take("m4max no key")[0]
        os.environ["QUIET_LANE"] = "bench-mac-1114"
        prio_key = dj.priority_rank()
        prio_free, prio_line, _ = take("m4max keyed")
        ranks({"bench-mac-1114": 1}, {lw.pid: 1})
        prio_tie = take("m4max keyed, a rank-1 waiter")[0]
        ranks({}, {lw.pid: 2})
        prio_norow = take("m4max keyed, the row gone")[0]
        ranks({"bench-mac-1114": 1}, {lw.pid: 2})
        os.environ["BENCH_QUIET_TOOLS"] = os.path.join(tmp, "no-qtools")
        prio_notool = take("m4max keyed, no quiet_rank.py")[0]
        os.unlink(lw_file)
    finally:
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if lw.poll() is None:
            lw.kill()
            lw.wait()
    ok(prio_none is not None and f"(pid {lw.pid}: other z timing)" in prio_none and "ranked" not in prio_none,
       f"quiet lock, Mac priority: no QUIET_LANE = every waiter counts, as before ({prio_none})")
    ok(prio_key is not None and prio_key[1:] == (1, "bench-mac-1114") and prio_free is None
       and (prio_line or "").startswith("dashboard-job m4max keyed timing pid "),
       f"quiet lock, Mac priority: QUIET_LANE bench-mac-1114 at rank 1 takes the window past a rank-2 waiter "
       f"({prio_key and prio_key[1:]}; {prio_free})")
    ok(prio_tie is not None and "ranked 1 or better (QUIET_LANE bench-mac-1114)" in prio_tie
       and f"(pid {lw.pid}: other z timing)" in prio_tie,
       f"quiet lock, Mac priority: a rank-1 waiter still goes first under the rank-1 key ({prio_tie})")
    ok(prio_norow is not None and "ranked" not in prio_norow and prio_notool is not None
       and "ranked" not in prio_notool,
       f"quiet lock, Mac priority: the table without the key, or no quiet_rank.py = every waiter counts "
       f"({prio_norow}; {prio_notool})")
    ok(not heavy("node /x/claude --prompt 'release/llm-benchmark --model'"), "mac guard: llm-benchmark named inside another argv is not heavy")

    def attached(*serials):
        with open(os.path.join(state, "devices.txt"), "w") as fh:
            fh.write("".join(s + "\n" for s in serials))

    hold_b = os.path.join(tmp, "hold_beta")
    schedule = {
        "devices": {
            "alpha": {"platform": "android", "display": "Fake A", "identifier": "FakeA",
                      "serial": "FAKE-A", "hold": os.path.join(tmp, "hold_alpha")},
            "beta": {"platform": "android", "display": "Fake B", "identifier": "FakeB",
                     "serial": "FAKE-B", "hold": hold_b},
            "fone": {"platform": "iphone", "display": "Fake phone", "identifier": "FakeP",
                     "udid": "FAKE-UDID", "app": "x.y", "auto_window": "05:00-08:00",
                     "auto_idle_hours": 4},
        },
    }
    # a fixed local "now" at 02:00: 30 min ago is always this week (Monday 00:00
    # local at the earliest), 8+ days ago always an earlier week
    now = datetime.datetime.now().astimezone().replace(hour=2, minute=0, second=0, microsecond=0)

    def ts(**delta):
        t = (now - datetime.timedelta(**delta)).astimezone(datetime.timezone.utc)
        return t.strftime("%Y-%m-%dT%H:%M:%SZ")

    def row(camp, dev, **delta):
        return {"campaign": f"results/raw/{camp}", "platform": "android",
                "timestamp": ts(**delta), "device": dev}

    def choose(rows, admitted=None):
        key, dev, report = dj.resolve_device(schedule, "auto", now=now, rows=rows,
                                             admitted=admitted or {})
        return key, {e["key"]: e for e in report}

    attached("FAKE-A", "FAKE-B")
    older_a = [row("d21-dashboard-v1-alpha-android", "FakeA", days=21),
               row("d14-dashboard-v1-beta-android", "FakeB", days=14)]
    older_b = [row("d14-dashboard-v1-alpha-android", "FakeA", days=14),
               row("d21-dashboard-v1-beta-android", "FakeB", days=21)]

    print("--- two free devices, neither measured this week: the older last-admitted goes first")
    key, rep = choose(older_a)
    ok(key == "alpha", f"alpha (21 d) before beta (14 d): chose {key}")
    key, rep = choose(older_b)
    ok(key == "beta", f"beta (21 d) before alpha (14 d): chose {key} — age, not schedule order")
    ok(rep["fone"]["state"] == "waiting" and "window" in rep["fone"]["detail"],
       f"iPhone at 02:00 is outside its window, never probed: {rep['fone']['detail']}")
    key, rep = choose([row("d14-dashboard-v1-beta-android", "FakeB", days=14)])
    ok(key == "alpha", f"a device never measured counts as oldest: chose {key}")

    print("--- an entry with auto: false is never chosen by auto, however old; the explicit key still resolves")
    schedule["devices"]["hand"] = {"platform": "android", "display": "Fake H", "identifier": "FakeH",
                                   "serial": "FAKE-H", "hold": os.path.join(tmp, "hold_hand"), "auto": False}
    attached("FAKE-A", "FAKE-B", "FAKE-H")
    key, rep = choose(older_a)
    ok(key == "alpha" and rep["hand"]["state"] == "by-hand",
       f"hand (never measured, attached, unheld) is passed over: chose {key} ({rep['hand']['detail']})")
    key, rep = choose(older_a + [row("now-dashboard-v1-alpha-android", "FakeA", minutes=20),
                                 row("now-dashboard-v1-beta-android", "FakeB", minutes=30)])
    ok(key is None and rep["hand"]["state"] == "by-hand",
       f"alpha and beta done this week, hand pending -> nothing to measure (chose {key})")
    k2, d2, rep2 = dj.resolve_device(schedule, "hand")
    ok(k2 == "hand" and d2["serial"] == "FAKE-H" and rep2 == [],
       "the explicit key resolves the by-hand device")
    del schedule["devices"]["hand"]
    attached("FAKE-A", "FAKE-B")

    print("--- a device with \"queue\" goes through the machine's timing queue: never the firing's device, one entry")
    qt = os.path.join(tmp, "queue_tools")
    os.makedirs(qt)
    with open(os.path.join(qt, "band_queue.py"), "w") as fh:
        fh.write("import json, os, sys\n"
                 "d = os.path.dirname(os.path.abspath(__file__))\n"
                 "p = os.path.join(d, 'entries.json')\n"
                 "es = json.load(open(p)) if os.path.exists(p) else []\n"
                 "a = sys.argv[1:]\n"
                 "if a == ['list']: print('x\\tbench\\tlabel\\tnone\\n' + open(os.path.join(d, 'hours')).read() if os.path.exists(os.path.join(d, 'hours')) else sys.exit('no list'))\n"
                 "elif a[0] == 'list': print(json.dumps([e for e in es if not e.get('running')]))\n"
                 "elif a[0] == 'status': print('runner pid: 1 (live)\\nrunning: ' + next((e['id'] for e in es if e.get('running')), 'none'))\n"
                 "elif a[0] == 'add':\n"
                 "    if os.path.exists(os.path.join(d, 'refuse')): sys.exit('refused: no')\n"
                 "    es.append({'id': a[a.index('--lane') + 1] + '-20990101-000000-1', 'label': a[a.index('--label') + 1], 'hold': a[a.index('--hold-max') + 1],\n"
                 "               'cmd': a[a.index('--') + 1:]})\n"
                 "    json.dump(es, open(p, 'w')); print('added')\n")
    entries = os.path.join(qt, "entries.json")
    schedule["devices"]["desk"] = {
        "platform": "mac", "display": "Fake desk", "identifier": "FakeD", "expected_hours": 3,
        "parts": [{"tag": "t", "cells": "t.cells", "expected_hours": 1}, {"tag": "b", "cells": "b.cells", "expected_hours": 3}],
        "queue": {"lane": "fake-lane", "mem_gb": 40}}
    key, rep = choose(older_a)
    ok(key == "alpha" and rep["desk"]["state"] == "queue" and rep["desk"]["todo"] == ["t", "b"],
       f"desk (never measured) is in state queue with its pending parts, the firing takes the phone ({key}, {rep['desk']})")
    saved_tools = os.environ.get("BENCH_QUIET_TOOLS")
    try:
        os.environ["BENCH_QUIET_TOOLS"] = os.path.join(tmp, "no-such-tools")
        q_none = dj.queue_sittings(schedule, rep.values())["desk"]
        os.environ["BENCH_QUIET_TOOLS"] = qt
        q_dry = dj.queue_sittings(schedule, rep.values(), dry=True)["desk"]
        dry_wrote = os.path.exists(entries)
        open(os.path.join(qt, "refuse"), "w").close()
        q_refused = dj.queue_sittings(schedule, rep.values())["desk"]
        os.unlink(os.path.join(qt, "refuse"))
        q_added = dj.queue_sittings(schedule, rep.values())["desk"]
        q_again = dj.queue_sittings(schedule, rep.values())["desk"]
        es = json.load(open(entries))
        json.dump([dict(es[0], running=True)], open(entries, "w"))
        q_running = dj.queue_sittings(schedule, rep.values())["desk"]
        after = json.load(open(entries))
        os.unlink(entries)
        only = dict(next(e for e in rep.values() if e["key"] == "desk"), todo=[], weekly_done=True, retakes=2)
        dj.queue_sittings(schedule, [only], flags=["--no-post"])
        es_only = json.load(open(entries))
        q_other = dj.queue_sittings(schedule, [e for e in rep.values() if e["key"] != "desk"])

        # beside the entries of scripts/weekly_mac/stack.sh
        desk = schedule["devices"]["desk"]
        desk["parts"][1]["rungs"] = ["rungs/desk-b-r1.cells", "rungs/desk-b-r2.cells"]
        desk["quiet_lock"] = os.path.join(tmp, "_STACKER_LOCK")

        def beside(*labels, window="", todo=("t", "b"), running=None):
            """What the firing enters while the other program has these labels in the queue -> (part or None, what it says)."""
            with open(desk["quiet_lock"], "w") as fh:
                fh.write(window)
            with open(entries, "w") as fh:
                json.dump([{"id": f"other-20990101-000000-{n}", "label": x, "hold": 1, "cmd": [], "running": n == running}
                           for n, x in enumerate(labels)], fh)
            said = dj.queue_sittings(schedule, [dict(next(e for e in rep.values() if e["key"] == "desk"), todo=list(todo))])["desk"]
            new = json.load(open(entries))[len(labels):]
            return (new[0]["cmd"][new[0]["cmd"].index("--part") + 1] if new else None), said
        here, gone = os.getpid(), 99999999
        since = "since 2099-01-01T00:00:00+0900"
        mixed = {
            "the first part waits there": (beside("weekly-mac-part-t")[0], "b"),
            "the second, as one of its rungs": (beside("weekly-mac-rung-b-r2")[0], "t"),
            "a rung there runs": (beside("weekly-mac-part-t", "weekly-mac-rung-b-r1", running=1,
                                         window=f"weekly-mac-rung-b-r1 timing pid {here} {since}")[0], None),
            "something else runs": (beside("weekly-mac-part-t", "other set", running=1,
                                           window=f"other set timing pid {here} {since}")[0], "b"),
            "one runs and does not have the window yet": (beside("weekly-mac-part-t", running=0)[0], None),
            "the line of one that has ended": (beside("weekly-mac-part-t", window=f"weekly-mac-rung-b-r1 timing pid {gone} {since}")[0], "b"),
            "another set of runs has the window": (beside(window=f"weekly-mac-rung-b-r1x timing pid {here} {since}")[0], "t"),
            "a label that only begins like it": (beside("weekly-mac-part-tt", "weekly-mac-part")[0], "t"),
            "t is public, b waits there": (beside("weekly-mac-part-b", todo=["b"])[0], None),
            "t is public and waits there still": (beside("weekly-mac-part-t", todo=["b"])[0], "b"),
            "held by the check, so open and in no queue": (beside(todo=["t"])[0], "t")}
        q_all = beside("weekly-mac-part-t", "weekly-mac-rung-b-r1")
        q_unnamed = beside("weekly-mac-part-t", running=0)[1]
        # retakes and new releases beside the pinned ones: 1 h -> 5040 + 900 s, the pairs 3060 s, the retakes 2700 s = 11700 s
        two = [dict(e, retakes=2) for e in rep.values() if e["key"] == "desk"]
        paired = schedule["devices"]["desk"]["parts"][0]
        stamp = lambda s: time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(1.9e9 + s))
        stay = lambda why=None: [e.get("waits", {}).get("why") for e in dj.regression_watch.load_state(dj.LOG_DIR, "retakes.json") if e["device"] == "desk"]
        saved_state = dj.regression_watch.load_state(dj.LOG_DIR, "retakes.json")
        dj.regression_watch.save_state(dj.LOG_DIR, "retakes.json", [{"id": "r1", "device": "desk", "status": "pending"},
                                       {"id": "r2", "device": "other", "status": "pending"}, {"id": "r3", "device": "desk", "status": "done"}])

        def with_hours(text, minutes=51, dry=False):
            os.path.exists(entries) and os.unlink(entries)
            with open(os.path.join(qt, "hours"), "w") as fh:
                fh.write(text)
            paired.update(beside_minutes=minutes)
            said = dj.queue_sittings(schedule, two, dry=dry)["desk"]
            es = json.load(open(entries)) if os.path.exists(entries) else []
            went.append(bool(es) and "--no-beside" in es[0]["cmd"])
            if went[-1]:
                through[:] = es[0]["cmd"]
            return said, es and int(es[0]["hold"]), es and "--no-retake" in es[0]["cmd"]

        def lines():
            path = os.path.join(dj.LOG_DIR, "ledger.tsv")
            return [ln for ln in open(path, encoding="utf-8") if "beside-desk" in ln] if os.path.exists(path) else []
        went, through = [], []
        fits = with_hours(f"next band hours: {stamp(0)} to {stamp(11700)}\n")
        endless = with_hours(f"next band hours: {stamp(0)} to no set end\n")
        none = with_hours("")
        no_pairs = with_hours(f"next band hours: {stamp(0)} to {stamp(8640)}\n", minutes=0)
        open_now = with_hours(f"band hours: open until {time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(time.time() + 12000))}\n"
                              f"next band hours: {stamp(0)} to {stamp(600)}\n")
        q_before = stay()
        would = with_hours(f"next band hours: {stamp(0)} to {stamp(11699)}\n", dry=True)
        q_dry_stay = stay()
        short = with_hours(f"next band hours: {stamp(0)} to {stamp(11699)}\n")
        q_stay = stay()
        no_pairs_short = with_hours(f"next band hours: {stamp(0)} to {stamp(8639)}\n", minutes=0)
        no_pairs_never = with_hours(f"next band hours: {stamp(0)} to {stamp(5939)}\n", minutes=0)
        others = [e for e in dj.regression_watch.load_state(dj.LOG_DIR, "retakes.json") if e["device"] != "desk" and "waits" in e]
        q_paired, q_none_said = list(went), lines()
        # too long without the retakes too (9000 s): the pinned rows go alone, 5940 s, and with the retakes where 8640 s fit
        alone_dry = with_hours(f"next band hours: {stamp(0)} to {stamp(8999)}\n", dry=True)
        q_dry_said = lines()
        alone = [with_hours(f"next band hours: {stamp(0)} to {stamp(s)}\n") for s in (9000, 8999, 8640, 8639, 5940, 5939)]
        q_alone, q_said = went[-6:], lines()
        two, both = [dict(e, retakes=0) for e in two], two
        bare = with_hours(f"next band hours: {stamp(0)} to {stamp(8999)}\n")
        two, q_bare = both, went[-1]
        # the entry's own command, as its check runs it: bench hands the word on to the job, which has no device of this name
        ran = subprocess.run([*through, "--dry-run"], capture_output=True, text=True, timeout=300)
        q_through = [ln for ln in (ran.stdout + ran.stderr).splitlines() if "dashboard_job.py desk" in ln and "--no-beside" in ln], ran.stderr[-300:]
        sheet = importlib.import_module("night_report").retakes_waiting("desk")
        dj.regression_watch.save_state(dj.LOG_DIR, "retakes.json", saved_state)
        del paired["beside_minutes"]
    finally:
        if saved_tools is None:
            os.environ.pop("BENCH_QUIET_TOOLS", None)
        else:
            os.environ["BENCH_QUIET_TOOLS"] = saved_tools
    ok("no timing queue" in q_none and q_dry.startswith("would enter") and not dry_wrote
       and "refused it (exit 1): refused: no" in q_refused,
       f"queue: no tool, a dry run and a refusal are log lines ({q_none}; {q_dry}; {q_refused})")
    ok(q_added.startswith("entered") and len(es) == 1 and es[0]["label"] == "dashboard-desk-week"
       and es[0]["hold"] == str(int(1 * 1.4 * 3600) + 900) and es[0]["cmd"][-6:] == ["dashboard-job", "desk", "--once", "--part", "t", "--no-retake"],
       f"queue: one entry that runs the sitting by key, its limit from the next pending part ({es})")
    ok(len(es_only) == 1 and es_only[0]["cmd"][-5:] == ["dashboard-job", "desk", "--once", "--retake-only", "--no-post"],
       f"queue: a done week with retakes enters as --retake-only, the firing's own flags pass on ({es_only})")
    ok([x[1:] for x in (fits, endless, none, open_now)] == [(11700, False)] * 4 and no_pairs[1:] == (8640, False)
       and not any("wait for the next" in x[0] for x in (fits, endless, none, open_now, no_pairs)) and q_before == [None, None],
       f"queue: retakes go with the sitting when the hours are long enough, have no end or are not named, also without new "
       f"releases beside the pinned ones ({fits}; {endless}; {none}; {open_now}; {no_pairs}; {q_before})")
    ok(q_through[0] and "unrecognized" not in q_through[1], f"queue: the entry's command goes through bench to the job ({q_through})")
    ok(no_pairs_never[1:] == (8640, False) and "wait for the next" not in no_pairs_never[0] and no_pairs_short[1:] == (5940, True) and "the sitting with them may take 2.4 h" in no_pairs_short[0] and "new releases" not in no_pairs_short[0],
       f"queue: a sitting without new releases that is too long with its retakes goes without them too ({no_pairs_short})")
    ok(short[1:] == (9000, True) and "its 2 pending retakes wait for the next sitting" in short[0] and "3.2 h" in short[0]
       and len(q_stay) == 2 and "3.2 h" in q_stay[0] and q_stay[1] is None and not others and "retakes that wait since 20" in sheet and ": 1 (the sitting" in sheet
       and would[0].startswith("would enter") and "wait for the next" in would[0] and q_dry_stay == [None, None],
       f"queue: too long with both, it enters without the retakes, and they and the morning report say so ({short}; {would}; {q_stay}; {sheet})")
    ok([x[1:] for x in alone] == [(9000, True), (8640, False), (8640, False), (5940, True), (5940, True), (11700, False)]
       and q_alone == [False, True, True, True, True, False] and "without" not in alone[5][0]
       and bare[1:] == (5940, True) and q_bare and not any(q_paired) and q_none_said == q_dry_said == [] and len(q_said) == 4
       and "part t goes without the new releases beside the pinned ones: the sitting with them may take 2.5 h, the queue's hours are 2.5 h long" in q_said[0]
       and "goes without the new releases" in alone_dry[0] and "retakes wait" not in alone[1][0] and "retakes wait" in alone[3][0],
       f"queue: too long without its retakes too, the pinned rows go without the new releases beside them, and the ledger says so once "
       f"for each ({alone}; {q_alone}; {bare}; {q_said}; {alone_dry})")
    ok("already" in q_again and "already" in q_running and len(after) == 1 and q_other == {},
       f"queue: a waiting or a running entry is not doubled, other devices ask nothing ({q_again}; {q_running})")
    ok(all(got == want for got, want in mixed.values()),
       f"queue: the firing enters the first open part that the weekly stacker has not queued ({mixed})")
    ok(q_all == (None, "every open part is in the timing queue already (weekly-mac-part-t, weekly-mac-rung-b-r1)"),
       f"queue: nothing is entered while the weekly stacker has every open part there ({q_all})")
    ok(q_unnamed.startswith("other-20990101-000000-0 runs and does not have the window yet"),
       f"queue: nor while an entry runs whose part cannot be known yet ({q_unnamed})")
    del schedule["devices"]["desk"]

    print("--- a window an ancestor of this process holds is this sitting's own")
    aq = os.path.join(tmp, "_ANCESTOR_LOCK")
    afd = os.open(aq, os.O_RDWR | os.O_CREAT, 0o644)
    _fcntl.flock(afd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)

    def in_window(pid):
        os.ftruncate(afd, 0)
        os.pwrite(afd, f"some pid {os.getppid()} since noon timing pid {pid} since 2099-01-01T00:00:00+0900".encode(), 0)
        try:
            return dj.quiet_lock_take({"quiet_lock": aq}, "desk")
        except dj.Busy:
            return "busy"
    a_own, a_self, a_dead = in_window(os.getppid()), in_window(os.getpid()), in_window(99999999)
    a_line = open(aq).read()
    os.close(afd)
    ok(a_own is None and a_self == "busy" and a_dead == "busy" and "99999999" in a_line,
       f"quiet lock: the parent's window is entered and its line left alone, any other holder is Busy ({a_own}, {a_self}, {a_dead})")

    print("--- a device whose sitting is running (its .job.lock.<key> held) is busy; others still go")
    import fcntl
    os.makedirs(dj.LOG_DIR, exist_ok=True)
    held = open(os.path.join(dj.LOG_DIR, ".job.lock.alpha"), "a+")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    held.seek(0); held.truncate(); held.write("4242"); held.flush()
    key, rep = choose(older_a)
    ok(key == "beta" and rep["alpha"]["state"] == "busy" and "sitting" in rep["alpha"]["detail"],
       f"alpha's sitting running -> beta: chose {key} ({rep['alpha']['detail']})")
    fcntl.flock(held, fcntl.LOCK_UN); held.close()
    key, rep = choose(older_a)
    ok(key == "alpha", f"lock released -> alpha again: chose {key}")

    print("--- a device with an admitted session this week is not chosen again")
    this_week = older_b + [row("now-dashboard-v1-beta-android", "FakeB", minutes=30)]
    key, rep = choose(this_week)
    ok(key == "alpha", f"beta done this week -> alpha, though beta's earlier session is older: chose {key}")
    ok(rep["beta"]["state"] == "done", f"beta reported done: {rep['beta']['detail']}")
    both = this_week + [row("now-dashboard-v1-alpha-android", "FakeA", minutes=20)]
    key, rep = choose(both)
    ok(key is None, f"both done this week -> nothing to measure (chose {key})")
    refused = older_b + [row("now-dashboard-v1-beta-android", "FakeB", minutes=30)]
    key, rep = choose(refused, admitted={"results/raw/now-dashboard-v1-beta-android": False})
    ok(key == "beta", f"a refused sitting (SESSION.json admitted:false) is not done: chose {key}")
    probe = older_b + [row("now-dashboard-v1-beta-anchor-android", "FakeB", minutes=30)]
    key, rep = choose(probe)
    ok(key == "beta", f"the anchor probe alone is not a session: chose {key}")

    print("--- a pending retake: the device is a candidate though its weekly set is done, and goes first")
    week = older_b + [row("now-dashboard-v1-beta-android", "FakeB", minutes=30)]
    key, _, rep = dj.resolve_device(schedule, "auto", now=now, rows=week, admitted={}, retakes={"beta": 2}, skip=set())
    rep = {e["key"]: e for e in rep}
    ok(key == "beta" and rep["beta"].get("weekly_done") is True and "2 retakes pending" in rep["beta"]["detail"],
       f"beta done this week, 2 retakes pending: chosen before alpha's weekly set ({rep['beta']['detail']})")
    retake = "now-dashboard-v1-beta-retake-x-android"
    key, _, rep = dj.resolve_device(schedule, "auto", now=now, rows=older_b + [row(retake, "FakeB", minutes=30)],
                                    admitted={}, retakes={}, skip={f"results/raw/{retake}"})
    rep = {e["key"]: e for e in rep}
    ok(key == "beta" and rep["beta"]["state"] == "candidate"
       and rep["beta"]["detail"].startswith("last admitted ") and "retake" not in rep["beta"]["detail"],
       f"beta's retake sitting this week is not its weekly session: a candidate on its 21-day-old session, "
       f"chosen as the oldest ({key}: {rep['beta']['detail']})")

    print("--- held or detached devices are passed over")
    with open(hold_b, "w") as fh:
        fh.write('{"pid": %d, "script": "selftest-parent", "device": "beta", "started": "now"}'
                 % os.getppid())
    key, rep = choose(older_b)
    ok(key == "alpha" and rep["beta"]["state"] == "busy",
       f"beta held by a live pid -> alpha: chose {key} ({rep['beta']['state']})")
    os.remove(hold_b)
    attached("FAKE-A")
    key, rep = choose(older_b)
    ok(key == "alpha" and rep["beta"]["state"] == "not-ready",
       f"beta not visible to adb -> alpha: chose {key} ({rep['beta']['detail']})")
    key, rep = choose(older_b + [row("now-dashboard-v1-alpha-android", "FakeA", minutes=5)])
    ok(key is None and rep["beta"]["state"] == "not-ready",
       "alpha done, beta detached -> no device, beta reported not-ready for the ledger")

    print("--- reboot_before: a phone past its uptime limit is rebooted (under the hold); a fresh one, a dry run, an unconfigured device are not")
    rb = {"serial": "alpha", "reboot_before": {"uptime_hours": 2, "settle_seconds": 0,
                                                "reboot_grace_seconds": 0, "boot_timeout_seconds": 10}}
    marker = os.path.join(state, "rebooted.txt")
    with open(os.path.join(state, "uptime_s.txt"), "w") as fh:
        fh.write(str(13 * 3600))
    ok(dj.android_reboot_if_stale(rb, dry=True) is False and not os.path.exists(marker),
       "dry run at 13 h uptime: reports, never reboots")
    ok(dj.android_reboot_if_stale(rb, dry=False) is True and os.path.exists(marker),
       "13 h uptime > 2 h: rebooted, boot_completed seen, settled, background dropped")
    os.remove(marker)
    ok(dj.android_reboot_if_stale(rb, dry=False) is False and not os.path.exists(marker),
       "30 s after the reboot: within the limit, no second reboot")
    ok(dj.android_reboot_if_stale({"serial": "alpha"}, dry=False) is False and not os.path.exists(marker),
       "no reboot_before in the device entry: never rebooted")

    print("--- admission: the reference is the newest admitted session whose anchor ran the SAME engine build")
    adm_schedule = {"anchors": "matrices/anchors.cells",
                    "admission": {"min_anchor_runs": 2, "collapse_ratio": 0.5,
                                  "thermal_tolerance_pct": 5.0}}
    pixel = {"identifier": "FakeA", "platform": "android"}
    own = "results/raw/now-anchor-android"

    def anchor_rows(camp, tpss, engine, thermal="nominal", **delta):
        """Three cold llama.cpp anchor runs of one session, two minutes apart,
        the newest `delta` ago — the android primary anchor of matrices/anchors.cells."""
        base = datetime.timedelta(**delta)
        out = []
        for i, tps in enumerate(tpss):
            t = (now - base - datetime.timedelta(minutes=2 * (len(tpss) - 1 - i)))
            out.append({"campaign": camp, "platform": "android", "device": "FakeA",
                        "timestamp": t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "runtime": "llama.cpp", "model_id": "unsloth/Qwen3-0.6B-GGUF",
                        "task": "short-chat", "engine_version": engine, "decode_tps": str(tps),
                        "cold_run": "True", "first_ever": "", "thermal_initial": thermal})
        return out

    real_load_rows, real_load_admission = dj.load_rows, dj.load_admission
    tracked_fixture_dirs = {"newer-b10903-android", "pin-b8999-android", "prev1-android", "newer-near-android"}

    def judge(rows, admitted=None, sitting=()):
        dj.load_rows = lambda path=None: rows
        dj.load_admission = lambda: admitted or {}
        real_tracked_campaign_dirs = dj.tracked_campaign_dirs
        dj.tracked_campaign_dirs = lambda: tracked_fixture_dirs
        try:
            verdict, reason, details = dj.admit(adm_schedule, pixel, own, "android", sitting=sitting)
        finally:
            dj.tracked_campaign_dirs = real_tracked_campaign_dirs
        return verdict, reason, details["anchors"][0], details

    # Synthetic anchors for the pinned build and for a newer build.
    mine = anchor_rows(own, (29.2, 28.5, 26.0), "b8999", minutes=0)
    newer = anchor_rows("results/raw/newer-b10903-android", (57.0, 57.0, 57.0), "b10903", days=2)
    pin = anchor_rows("results/raw/pin-b8999-android", (32.0, 30.0, 26.0), "b8999", days=2, hours=6)

    verdict, reason, p, details = judge(mine + pin)
    ok(verdict and p["reference"]["campaign"] == "results/raw/pin-b8999-android"
       and abs(p["ratio"] - 28.5 / 30.0) < 1e-9 and reason == "anchor nominal, ratio 0.950 vs reference (b8999)",
       f"same build only: reference is the pin session, {reason}")
    ok(p["engine_version"] == "b8999" and p["reference"]["engine_version"] == "b8999"
       and p["reference_any_version"]["campaign"] == "results/raw/pin-b8999-android",
       "the session's build, the reference's build and the build-blind reference are in the details")
    ok(len(details["anchors"]) == 2 and details["anchors"][1]["cell"].startswith("litert-lm-gpu")
       and details["anchors"][1]["median"] is None,
       "the secondary (litert) anchor is recorded alongside, absent here, and does not gate")
    verdict, reason, p, _ = judge(anchor_rows(own, (10.0, 9.0, 11.0), "b8999", minutes=0) + pin)
    ok(verdict is False and reason == "anchor-collapse", f"same build, median 10 vs 30.0: {reason}")
    verdict, reason, p, _ = judge(mine)
    ok(verdict and reason == "anchor nominal, first session on this device"
       and p["reference"] is None and p["reference_any_version"] is None,
       f"no earlier session at all: {reason}")

    verdict, reason, p, _ = judge(mine + newer)
    ok(verdict and p["reference"] is None and p["ratio"] is None
       and p["reference_any_version"]["campaign"] == "results/raw/newer-b10903-android"
       and p["reference_any_version"]["engine_version"] == "b10903"
       and reason == ("anchor nominal, first session with engine version b8999 on this device "
                      "(newest admitted session ran b10903)"),
       f"only a newer-build session exists (the build-blind rule read 0.500): {reason}")
    verdict, reason, p, _ = judge(mine + newer + pin)
    ok(verdict and p["reference"]["campaign"] == "results/raw/pin-b8999-android"
       and abs(p["ratio"] - 28.5 / 30.0) < 1e-9
       and p["reference_any_version"]["campaign"] == "results/raw/newer-b10903-android",
       f"newer b10903 session skipped, older b8999 session taken: {reason}; "
       f"excluded {p['reference_any_version']['campaign']} kept as reference_any_version")
    verdict, reason, p, _ = judge(mine + newer + pin, admitted={"results/raw/pin-b8999-android": False})
    ok(verdict and p["reference"] is None and "first session with engine version b8999" in reason,
       "a refused session on the same build is no reference either")

    prev1 = anchor_rows("results/raw/prev1-android", (30.0, 29.0, 31.0), "", days=2)
    verdict, reason, p, _ = judge(mine + prev1)
    ok(verdict and p["reference"] is None and p["reference_any_version"]["campaign"] == "results/raw/prev1-android"
       and p["reference_any_version"]["engine_version"] is None and "unstamped rows" in reason,
       f"rows without an engine stamp (pre-v1) never match: {reason}")
    unstamped = anchor_rows(own, (29.2, 28.5, 26.0), "", minutes=0)
    verdict, reason, p, _ = judge(unstamped + newer + pin)
    ok(verdict and p["engine_version"] is None and p["reference"]["campaign"] == "results/raw/newer-b10903-android"
       and reason == "anchor nominal, ratio 0.500 vs reference (anchor rows unstamped: reference of any build)",
       f"a session whose own rows carry no stamp is judged build-blind and says so: {reason}")

    hot = anchor_rows(own, (29.5, 29.0, 30.0), "b8999", thermal="fair", minutes=0)  # 29.5: 1.7% off 30.0
    verdict, reason, p, _ = judge(hot + newer + pin)
    ok(verdict and reason.startswith("non-nominal start (fair) admitted") and p["reference_nominal"]["campaign"]
       == "results/raw/pin-b8999-android", f"hot start within 5% of the same-build all-nominal session: {reason}")
    near = anchor_rows("results/raw/newer-near-android", (28.5, 28.0, 29.0), "b10903", days=2)
    verdict, reason, p, _ = judge(hot + near)
    ok(verdict is False and reason == "anchor-thermal" and p["reference_nominal"] is None
       and p["reference_any_version"]["campaign"] == "results/raw/newer-near-android",
       f"hot start with an all-nominal session on another build only (28.5, within 5%): {reason}")

    # launches that do their task twice: the second pass is the one that counts
    def twice(camp, firsts, seconds, thermal="nominal", **delta):
        rows = [dict(r, counted_pass="2", launch_pass="1") for r in anchor_rows(camp, firsts, "b8999", thermal, **delta)]
        return rows + [dict(r, counted_pass="2", launch_pass="2", cold_run="False") for r in anchor_rows(camp, seconds, "b8999", thermal, **delta)]

    before = twice("results/raw/pin-b8999-android", (30.0, 30.0, 29.0), (24.0, 25.0, 23.0), days=2)
    good = (29.2, 28.5, 26.0)
    verdict, reason, p, _ = judge(twice(own, good, (23.0, 24.5, 24.0), minutes=0) + before)
    ok(verdict and abs(p["counted"]["ratio"] - 1.0) < 1e-9 and abs(p["ratio"] - 28.5 / 30.0) < 1e-9
       and reason == "anchor nominal, ratio 0.950 vs reference (b8999)", f"both passes as before: {reason}")
    verdict, reason, p, _ = judge(twice(own, good, (9.0, 9.5, 8.0), minutes=0) + before)
    ok(verdict is False and reason.partition(":")[0] == "anchor-collapse" and "9.0 against 24.0 tok/s" in reason,
       f"only the second pass fell: {reason}")
    verdict, reason, p, _ = judge(twice(own, good, (9.0, 9.5, 8.0), minutes=0) + pin)
    ok(verdict and p["counted"]["reference"] is None, f"an earlier session of one pass has no second one to compare with: {reason}")
    verdict, reason, p, _ = judge(mine + before)
    ok(verdict and "counted" not in p, f"a session of one pass is judged by the first, as before: {reason}")
    verdict, reason, p, _ = judge(twice(own, good, (0, 24.0, 0), minutes=0) + before)
    ok(verdict is False and reason == "anchor-short: the second pass, which counts, came in 1 launches",
       f"one second pass of three came: {reason}")
    nearer = anchor_rows("results/raw/prev1-android", (30.0, 29.0, 31.0), "b8999", days=1)
    verdict, reason, p, _ = judge(twice(own, good, (9.0, 9.5, 8.0), minutes=0) + nearer + before)
    ok(verdict is False and p["reference"]["campaign"] == "results/raw/prev1-android"
       and p["counted"]["reference"]["campaign"] == "results/raw/pin-b8999-android",
       f"the newest session has one pass: the second is held against the newest that has two: {reason}")
    for seconds, want in ((23.5, True), (20.0, False)):
        verdict, reason, p, _ = judge(twice(own, (29.5, 29.0, 30.0), (seconds,) * 3, thermal="fair", minutes=0) + before)
        ok(verdict is want and reason.partition(":")[0] == ("non-nominal start (fair) admitted" if want else "anchor-thermal"),
           f"hot start, second pass {seconds} against 24.0: {reason}")

    held_campaign = "results/raw/held-b8999-android"
    held = anchor_rows(held_campaign, (29.0, 29.5, 30.0), "b8999", hours=2)
    verdict, reason, p, _ = judge(mine + pin + held)
    ok(verdict and (p["reference"] or {}).get("campaign") == "results/raw/pin-b8999-android",
       f"an untracked campaign outside the sitting leaves the pin as the reference: {reason}")
    verdict, reason, p, _ = judge(mine + pin + held, sitting=(held_campaign, own))
    ok(verdict and (p["reference"] or {}).get("campaign") == held_campaign,
       f"the untracked campaign is the reference when listed in the sitting: {reason}")

    # which sessions are public: those of origin/main. A sitting that is committed here and not sent is no reference
    home = os.path.join(tmp, "public-reference")
    run_git = lambda *args: subprocess.run(["git", "-C", home, *args], check=True, capture_output=True)      # noqa: E731

    def store(name, *files):
        for file in ("rec.jsonl", *files):
            os.makedirs(os.path.join(home, "results/raw", name), exist_ok=True)
            with open(os.path.join(home, "results/raw", name, file), "w") as f:
                f.write("{}\n")
        run_git("add", f"results/raw/{name}/rec.jsonl")
        run_git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", name)

    def judged(rows):
        with mock.patch.object(dj, "ROOT", home), mock.patch.object(dj, "load_rows", lambda path=None: rows), \
                mock.patch.object(dj, "load_admission", lambda: {}):
            verdict, reason, details = dj.admit(dict(adm_schedule, anchors=os.path.join(ROOT, "matrices/anchors.cells")), pixel, own, "android")
        return verdict, reason, os.path.basename((details["anchors"][0]["reference"] or {}).get("campaign") or "")
    def pushes(on):
        with open(os.path.join(home, "ops/autopilot/switch.json"), "w") as f:
            json.dump({"push_bench": on}, f)
    os.makedirs(os.path.join(home, "ops/autopilot"))
    pushes(True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", home + ".git"], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", home], check=True)
    run_git("remote", "add", "origin", home + ".git")
    store("notes")
    run_git("push", "-q", "origin", "main")
    store("held-1-android", "REVIEW.md")
    one = anchor_rows("results/raw/held-1-android", (55.0, 55.0, 55.0), "b8999", hours=9)
    ok(judged(mine + one) == (True, "anchor nominal, first session on this device", ""), f"no session is public: the first one on this device ({judged(mine + one)})")
    run_git("reset", "-q", "--hard", "origin/main")
    store("pin-b8999-android")
    run_git("push", "-q", "origin", "main")
    store("held-1-android", "REVIEW.md")
    ok(judged(mine + pin + one) == (True, "anchor nominal, ratio 0.950 vs reference (b8999)", "pin-b8999-android"),
       f"a person holds the newest one since its commit: the public one before it is the reference ({judged(mine + pin + one)})")
    store("held-2-android", "REVIEW.md")
    two = one + anchor_rows("results/raw/held-2-android", (57.0, 57.0, 57.0), "b8999", hours=2)
    ok(judged(mine + pin + two)[2] == "pin-b8999-android", f"two held in a row: the public one before both ({judged(mine + pin + two)})")
    run_git("push", "-q", "origin", "main")
    ok(judged(mine + pin + two)[2] == "held-2-android", f"once they are public the newest one is it ({judged(mine + pin + two)})")
    store("own-android")
    os.unlink(os.path.join(home, "results/raw/held-1-android/REVIEW.md"))
    three = two + anchor_rows("results/raw/own-android", (29.0, 29.0, 29.0), "b8999", hours=1)
    pushes(False)
    ok((judged(mine + pin + three)[2], judged(mine + pin + two)[2]) == ("own-android", "held-1-android"),
       f"a checkout that does not push goes by what is committed and nobody holds ({judged(mine + pin + three)}, {judged(mine + pin + two)})")
    pushes(True)
    run_git("update-ref", "-d", "refs/remotes/origin/main")
    ok(judged(mine + pin + three)[2] == "own-android", "so does one that knows no origin/main")
    dj.load_rows, dj.load_admission = real_load_rows, real_load_admission

    print("--- side builds: a cells file whose engine-build=<tag> build is not on the phone is skipped by "
          "itself, the rest of the sitting runs (dry-run plan, fake adb)")
    cells_dir = os.path.join(tmp, "cells")
    os.makedirs(cells_dir)

    def cells_file(name, *rows):
        path = os.path.join(cells_dir, name)
        with open(path, "w") as fh:
            fh.write("\n".join(rows) + "\n")
        return path

    anchor = "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf"
    half = cells_file("set-android-h1.cells", anchor)
    side = cells_file("side-android-s26-short.cells", anchor,
                      "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat backend=npu "
                      "engine-build=b11469-snapdragon file=Qwen3-0.6B-Q4_K_M.gguf",
                      "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat backend=gpu "
                      "engine-build=b11469-snapdragon file=Qwen3-0.6B-Q4_K_M.gguf")
    snap = "/data/local/tmp/llmbench/engines/b11469-snapdragon"
    tool = f"{snap}/bin/llama-server"       # a text row's two passes run in it
    sched = {"anchors": "matrices/anchors.cells", "cells": half}
    s26 = {"platform": "android", "display": "Fake S", "identifier": "FakeS", "serial": "FAKE-S",
           "cpu_mask": "", "hold": os.path.join(tmp, "hold_s"), "storage_gb_full": 100,
           "timeout_hours": 3, "split": [{"cells": half, "min_free_gb": 1}],
           "extra_cells": [{"cells": side, "tag": "npu", "min_free_gb": 1, "timeout_hours": 4}]}
    attached("FAKE-S")
    engines = os.path.join(state, "engines.txt")
    real_pgrep = dj.pgrep
    dj.pgrep = lambda pattern: []   # host drivers of other jobs are not this test's business
    # Recreate a day with an earlier sitting, independently of today's real campaign dirs.
    # A weekly sitting picks -r2; an explicit --cells run uses the requested attempt (1).
    class PlanDate(datetime.date):
        @classmethod
        def today(cls):
            return cls(2099, 1, 1)

    cells_base = f"{PlanDate.today().isoformat()}-dashboard-v1-s26"
    weekly_base = f"{cells_base}-r2"
    plan_root = os.path.join(tmp, "plan-root")
    os.makedirs(os.path.join(plan_root, dj.campaign_rel(f"{cells_base}-anchor", "android")))
    os.makedirs(os.path.join(plan_root, "matrices"))
    shutil.copyfile(os.path.join(ROOT, sched["anchors"]), os.path.join(plan_root, sched["anchors"]))

    def plan(cells=None):
        args = argparse.Namespace(suffix=None, dry_run=True, cells=cells)
        buf = io.StringIO()
        with (mock.patch.object(dj, "ROOT", plan_root),
              mock.patch.object(dj.datetime, "date", PlanDate),
              contextlib.redirect_stdout(buf)):
            code, reason, _, _ = dj.attempt(sched, "s26", s26, 1, args)
        return code, reason, buf.getvalue()

    def matrix_line(text, cells, camp):
        return any(f"bench matrix {cells} --platform android --campaign {camp} " in ln
                   for ln in text.splitlines())

    if os.path.exists(engines):
        os.remove(engines)
    code, reason, text = plan()
    ok(code == dj.EXIT_OK and matrix_line(text, half, f"{weekly_base}-h1"),
       f"build absent: the storage half still runs (exit {code})")
    ok(not matrix_line(text, side, f"{weekly_base}-npu") and f"skipping {side}: side build not on the phone ({tool};" in text,
       "build absent: the side-build file has no bench matrix line, the skip names its missing tool")
    ok(reason == "ok; skipped, side build not on the phone: side-android-s26-short.cells",
       f"build absent: the sitting's reason names the skipped file for the ledger: {reason!r}")
    with open(engines, "w") as fh:
        fh.write(tool + "\n")
    code, reason, text = plan()
    ok(code == dj.EXIT_OK and reason == "ok" and matrix_line(text, half, f"{weekly_base}-h1")
       and matrix_line(text, side, f"{weekly_base}-npu") and "side build not on the phone" not in text,
       f"build present: both run, the extra file as its own session under its tag (-npu): {reason!r}")
    ok(any("gtimeout --kill-after=60 14400 " in ln and f"bench matrix {side} " in ln for ln in text.splitlines()),
       "build present: the extra file's session runs under its own timeout_hours (4 h)")
    os.remove(engines)
    try:
        plan(cells=side)
        ok(False, "a --cells retake of a side-build file whose build is absent: device not ready")
    except dj.NotReady as e:
        ok("side build not on the phone" in str(e),
           f"a --cells retake of a side-build file whose build is absent: device not ready ({e})")

    # the folder of a build laid before its text rows ran in llama-server: it has the other tools, not that one
    with open(engines, "w") as fh:
        fh.write(f"{snap}\n{snap}/bin/llama-cli\n{snap}/bin/llama-bench\n")
    text_row = ("android llama.cpp unsloth/Qwen3-0.6B-GGUF long-context-1024-gen256 backend=npu "
                "engine-build=b11469-snapdragon file=Qwen3-0.6B-Q4_K_M.gguf context-tokens=2048")
    mixed = cells_file("mixed-android-s26.cells", anchor, text_row,
                       "android llama.cpp unsloth/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=npu "
                       "engine-build=b11469-snapdragon file=Qwen3-0.6B-Q4_K_M.gguf",
                       "android llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat file=Qwen3-1.7B-Q4_K_M.gguf")
    s26["extra_cells"][0]["cells"], needs = mixed, "engines/b11469-snapdragon/bin/llama-server"
    code, reason, text = plan()
    s26["extra_cells"][0]["cells"] = side
    lacks = f"llama.cpp npu unsloth/Qwen3-0.6B-GGUF long-context-1024-gen256 needs {needs}"
    ok(code == dj.EXIT_OK and matrix_line(text, half, f"{weekly_base}-h1") and any(
        f"bench matrix {mixed} --platform android --campaign {weekly_base}-npu " in ln
        and f"BENCH_TOOLS_NOT_THERE='{tool}'" in ln for ln in text.splitlines())
       and f"side build not on the phone for {mixed}: {tool} ({dj.NO_TOOL_THERE}) — these rows are left out, the others run: {lacks}\n"
       in text and reason == f"ok; rows left out, side build not on the phone: npu ({lacks})",
       f"a folder without llama-server: its text row alone is left out, by name and with the tool it lacks; the list runs "
       f"({reason!r})")
    code, reason, text = plan()
    ok(f"skipping {side}: side build not on the phone ({tool} ({dj.NO_TOOL_THERE});" in text and not matrix_line(
        text, side, f"{weekly_base}-npu"), f"a list of nothing but such rows does not start ({reason!r})")
    os.remove(engines)
    # the flat build, which the anchor runs in too
    gone = os.path.join(state, "not-there.txt")
    with open(gone, "w") as fh:
        fh.write("/data/local/tmp/llmbench/llama-server\n")
    try:
        reason = f"it ran: {plan()[1]}"
    except dj.NotReady as e:
        reason = str(e)
    finally:
        os.remove(gone)
    ok(reason.startswith("/data/local/tmp/llmbench/llama-server is not on the phone"),
       f"a phone without the flat build's llama-server is not ready, before anything runs ({reason!r})")
    # nor is one with the file of another release there, as a phone keeps it when only some files are pushed again
    pins, bytes_of = dj.phone_runner().load_pins(), os.path.join(state, "server-sha256.txt")
    pinned = pins["android_pins"]["llama.cpp"]
    for is_, ready in (("d" * 64, False), (pins["llama.cpp"][pinned]["llama_server_sha256"], True)):
        with open(bytes_of, "w") as fh:
            fh.write(is_)
        try:
            reason = f"it ran: {plan()[1]}"
        except dj.NotReady as e:
            reason = str(e)
        finally:
            os.remove(bytes_of)
        ok(reason.startswith(f"/data/local/tmp/llmbench/llama-server is not the one of {pinned} (its sha256 begins with dddddddddddd, ")
           is not ready, f"the llama-server of another release: not ready, the pinned one: ready ({reason[:200]!r})")
    # what the runner does with it, and what the job reads there for a later set of runs of the week
    raw = os.path.join(tmp, "left-out", "results", "raw")
    ran = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"),
                          cells_file("left-out-android.cells", text_row)], capture_output=True, text=True,
                         env=dict(os.environ, BENCH_TOOLS_NOT_THERE=tool, BENCH_RAW_ROOT=raw, CAMPAIGN="left-out",
                                  BENCH_ANDROID_SERIAL="FAKE-S", BENCH_LOCK_DIR=tmp))
    left_out = dj.not_run.gate_lines(dj.read_lines(os.path.join(raw, "left-out", "app-path-android", "GATE_DEFERRED.txt")))
    ok(ran.returncode == 0 and [(d["why"], d["row"]) for d in left_out] == [(dj.not_run.NO_TOOL, text_row)],
       f"the runner starts no such row and leaves it to a later set of runs of the week, as written ({left_out}; {ran.stderr[-300:]!r})")

    print("--- free space: a run file with no measured floor (a --cells file) needs room for the copies it "
          "still pushes plus PUSH_HEADROOM_GB; short of it, the copies no file of the device uses go when that makes "
          "the room, and a file still short does not start (dry-run plan: said, not done; fake adb)")
    df_kb = os.path.join(state, "df_kb.txt")
    need, unknown = dj.android_push_need_gb("FAKE-S", half)
    ok(need >= 0 and unknown in ([], ["unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf"]),
       f"the push need counts the copy the phone lacks from the host cache, or names it when not cached "
       f"({need:.2f} GB, {unknown})")

    def free_kb(gb):
        with open(df_kb, "w") as fh:
            fh.write(str(int(gb * 1e6)))
    free_kb(need + 0.9)     # 0.1 GB short of the 1 GB headroom; fake.gguf is 0.3 GB
    code, reason, text = plan(cells=half)
    ok("[dry-run] adb shell rm -rf /data/local/tmp/llmbench/models/fake.gguf " in text and "would not start" not in text
       and matrix_line(text, half, cells_base),
       "0.1 GB short: the copy no file of this device or anchor uses (fake.gguf, 0.3 GB) would go, the file runs")
    free_kb(need + 0.5)
    code, reason, text = plan(cells=half)
    ok("would not start now: free " in text and "needs a human look at the device storage [dry-run]" in text
       and "rm -rf" not in text and code == dj.EXIT_OK and matrix_line(text, half, cells_base),
       "0.5 GB short: the old copy would not make the room, so it stays; the --cells file would not start (a dry run "
       "says so, its plan line stays, exit 0)")
    free_kb(30)
    code, reason, text = plan(cells=half)
    ok("would not start" not in text and "adb shell rm -rf" not in text and matrix_line(text, half, cells_base),
       "30 GB free: nothing dropped, the --cells file runs")
    os.remove(df_kb)

    print("--- post: a sitting that exits 0 hands the campaign dirs it wrote SESSION.json in to "
          "scripts/dashboard_post.py after its ledger line (a dry run prints the command); any other exit hands none")
    sched_path = os.path.join(tmp, "schedule-post.json")
    with open(sched_path, "w") as fh:
        json.dump(dict(sched, devices={"s26": s26}), fh)

    def job(*argv):
        buf = io.StringIO()
        saved = sys.argv
        sys.argv = ["dashboard_job.py", *argv, "--schedule", sched_path]
        try:
            with (mock.patch.object(dj, "ROOT", plan_root),
                  mock.patch.object(dj.datetime, "date", PlanDate),
                  contextlib.redirect_stdout(buf)):
                code = dj.main()
        finally:
            sys.argv = saved
        return code, buf.getvalue().splitlines()

    want = [f"results/raw/{weekly_base}-anchor-android", f"results/raw/{weekly_base}-h1-android"]
    code, lines = job("s26", "--dry-run")
    posts = [i for i, ln in enumerate(lines) if "post: $ " in ln]
    done = [i for i, ln in enumerate(lines) if "=== done: OK" in ln]
    ok(code == dj.EXIT_OK and len(posts) == 1 and done and posts[0] > done[0]
       and lines[posts[0]].endswith(f" {dj.POST} {want[0]} {want[1]}   [dry-run: printed, not run]"),
       "a dry-run sitting that exits 0: one post command after its done line, over the anchor phase and the "
       "half it would create (the skipped side-build file has no dir)")
    attached()
    code, lines = job("s26", "--dry-run")
    ok(code == dj.EXIT_DEVICE and not any("post: $ " in ln for ln in lines),
       f"the phone not attached (exit {code}): no post command")
    attached("FAKE-S")
    with contextlib.redirect_stdout(io.StringIO()):
        none = [dj.post_sitting(c, want, True) for c in (dj.EXIT_ABORTED, dj.EXIT_TIMEOUT, dj.EXIT_DEVICE,
                                                          dj.EXIT_BUSY, dj.EXIT_CONFIG)]
        empty = dj.post_sitting(dj.EXIT_OK, [], True)
        cmd = dj.post_sitting(dj.EXIT_OK, want, True)
    ok(none == [None] * 5 and empty is None and cmd == [dj.PY, dj.POST] + want,
       "post_sitting builds the command for exit 0 with dirs only (aborted, timeout, device, busy, config: none)")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cmd = dj.post_sitting(dj.EXIT_OK, ["results/raw/no-such-campaign-android"], False)
    ok(cmd is not None and "post exit 2 (usage;" in buf.getvalue() and "the sitting's exit 0 stands" in buf.getvalue(),
       "a run (not dry) whose post fails: one line with its exit, the sitting's exit unchanged")
    buf, four = io.StringIO(), os.path.join(tmp, "exit-four.py")
    Path(four).write_text("raise SystemExit(4)\n")
    with contextlib.redirect_stdout(buf), mock.patch.object(dj, "POST", four):
        dj.post_sitting(dj.EXIT_OK, want, False)
    ok("post exit 4 (committed; no drop in speed was looked for in these results;" in buf.getvalue(), f"exit 4 by its name ({buf.getvalue()[-200:].strip()})")
    buf = io.StringIO()
    dj.NO_POST = True
    try:
        with contextlib.redirect_stdout(buf):
            cmd = dj.post_sitting(dj.EXIT_OK, ["results/raw/no-such-campaign-android"], False)
    finally:
        dj.NO_POST = False
    ok(cmd == [dj.PY, dj.POST, "results/raw/no-such-campaign-android"]
       and "[--no-post: printed, not run" in buf.getvalue() and "post exit" not in buf.getvalue(),
       "--no-post: a run (not dry) that exits 0 prints the post command and runs nothing")
    proto = cells_file("proto-android-x.cells",
                       "android llama.cpp unsloth/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=npu "
                       "engine-build=b11469-snapdragon file=Qwen3-0.6B-Q4_K_M.gguf",
                       "android litert-lm Qwen/Qwen3-0.6B short-chat backend=npu "
                       "engine-build=main-20260821-selfbuilt file=/fake/model_qualcomm_SM8850.litertlm",
                       "android litert-lm Qwen/Qwen3-1.7B short-chat backend=npu "
                       "engine-build=gone-build exclude=no-bundle",
                       "android litert-lm Qwen/Qwen3-0.6B short-chat backend=gpu engine-build=chat-gpu file=m.litertlm",
                       "android litert-lm Qwen/Qwen3-0.6B short-chat backend=cpu engine-build=chat-cpu file=m.litertlm")
    ok(dj.side_build_tools(proto) == [
        "/data/local/tmp/llmbench/engines/b11469-snapdragon/bin/llama-bench",
        "/data/local/tmp/llmbench/engines/chat-cpu/litert_lm_advanced_main",
        "/data/local/tmp/llmbench/engines/chat-gpu/litert_lm_advanced_main",
        "/data/local/tmp/llmbench/engines/main-20260821-selfbuilt/litert_lm_advanced_main"]
       and dj.side_build_tools(half) == [] and dj.side_build_tools(side) == [tool],
       "the tool each side-build row launches: llama-bench for a native benchmark, llama-server for the two passes of a "
       "text, advanced_main for LiteRT-LM CPU, GPU and NPU; none for an excluded row or a file without side builds")
    started, asked = {}, {}
    import run_campaign
    for cells in sorted(glob.glob(os.path.join(ROOT, "matrices", "dashboard-*android*.cells"))):
        for c, path in dj.phone_tools(cells):
            if path and c["runtime"] in ("llama.cpp", "litert-lm", "executorch") and c["opts"].get("file"):
                try:
                    binary = run_campaign.planned_command(c)[1]
                except SystemExit:      # a row the runner refuses before any launch
                    continue
                key = c["runtime"], os.path.basename(binary)
                started[key] = started.get(key, 0) + 1
                asked[key] = asked.get(key, 0) + (os.path.basename(path) == os.path.basename(binary))
    ok(started == asked and ("llama.cpp", "llama-server") in started,
       f"every row of the dashboard's phone lists: the tool the job looks for is the one the runner's command starts ({asked})")
    settings = dj.phone_runner().phone_settings
    own = cells_file("own-android-x.cells",
                     "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf",
                     "android llama.cpp unsloth/Qwen3-1.7B-GGUF native-benchmark-1024x256 file=Qwen3-1.7B-Q4_K_M.gguf",
                     "android llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat file=Qwen3-1.7B-Q4_K_M.gguf engine-build=b2 beside=b2",
                     "android litert-lm litert-community/Qwen3-1.7B short-chat backend=cpu file=Qwen3-1.7B.litertlm")
    with mock.patch.dict(settings.LLAMA_CPU, {"one": {"file": "snapdragon", "ubatch": None}, "two": {"file": "", "ubatch": 60}}, clear=True):
        here = {name: [t and t.removeprefix("/data/local/tmp/llmbench/engines/") for _, t in dj.phone_tools(own, dev)]
                for name, dev in (("own", {"identifier": "one"}), ("plain", {"identifier": "two"}), ("none", None))}
    pinned = settings.llama_release() + "-snapdragon/bin/"
    ok(here == {"own": [pinned + "llama-server", pinned + "llama-bench", "b2-snapdragon/bin/llama-server", None],
                "plain": [None, None, "b2/bin/llama-server", None], "none": [None, None, "b2/bin/llama-server", None]},
       f"a phone whose CPU rows run a llama.cpp file of their own: the job looks for that file, the anchor row's too ({here})")
    et = cells_file("et-android-x.cells",
                    "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf",
                    "android executorch own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048 short-chat "
                    "backend=xnnpack local=1 file=Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte",
                    "android executorch own-export/gemma-4-E2B-it-ET1.5.1-xnnpack-8da4w-emb8-ctx2048 short-chat "
                    "backend=xnnpack local=1 file=gemma-4-E2B-it-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte",
                    "android executorch own-export/Qwen3-1.7B-ET1.5.1-vulkan-8da4w-emb8-ctx2048 short-chat "
                    "backend=vulkan local=1 file=Qwen3-1.7B-ET1.5.1-vulkan-8da4w-emb8-ctx2048.pte",
                    "android executorch own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048 native-benchmark-1024x256 "
                    "backend=xnnpack local=1 file=Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte",
                    "android executorch own-export/Qwen3-4B-ET1.5.1-qnn-8da4w-emb8-ctx2048 short-chat "
                    "backend=qnn local=1 file=Qwen3-4B-ET1.5.1-qnn-8da4w-emb8-ctx2048.pte exclude=gone")
    ok(dj.side_build_tools(et) == [
        "/data/local/tmp/llmbench/executorch-v1.6.0-vulkan/et_llama_passes",
        "/data/local/tmp/llmbench/executorch-v1.6.0/et_gemma4_passes",
        "/data/local/tmp/llmbench/executorch-v1.6.0/et_llama_passes",
        "/data/local/tmp/llmbench/executorch-v1.6.0/et_native_bench"],
       "an ExecuTorch row's program counts as its file's tool: the family's program of two passes under executorch-<tag>[-<backend>]/, "
       "et_native_bench for a native-benchmark row; none for the anchor row or an excluded row (its qnn folder is absent)")
    ort = cells_file("ort-android-x.cells",
                     "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf",
                     "android onnxruntime-genai onnx-community/Qwen3-0.6B-ONNX short-chat backend=cpu file=x",
                     "android onnxruntime-genai onnx-community/Qwen3-0.6B-ONNX native-benchmark-1024x256 backend=cpu file=x",
                     "android onnxruntime-genai onnx-community/Qwen3-4B-ONNX short-chat backend=cpu file=x exclude=gone")
    ok(dj.side_build_tools(ort) == ["/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0/model_benchmark",
                                    "/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0/ortgenai_run"],
       "an ONNX Runtime GenAI row's hand-pushed tool counts too: ortgenai_run, model_benchmark for a "
       "native-benchmark row; none for the anchor row or an excluded row")
    # host drivers: run_cell.py names its phone in argv (--serial); a campaign driver names it
    # only in its environment (BENCH_ANDROID_SERIAL, read by driver_serial), and one that names
    # no phone either way counts as busy
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], env={**os.environ, "BENCH_ANDROID_SERIAL": "FAKE-XYZ"})
    plain = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], env={k: v for k, v in os.environ.items()
                                                  if k != "BENCH_ANDROID_SERIAL"})
    try:
        ok(dj.driver_serial(child.pid) == "FAKE-XYZ" and dj.driver_serial(plain.pid) is None,
           "driver_serial reads BENCH_ANDROID_SERIAL out of a live process's environment, None without it")
    finally:
        child.kill(); plain.kill(); child.wait(); plain.wait()
    ok(dj.driver_serial(child.pid) is None, "driver_serial of a process that is gone: None")
    real_driver_serial = dj.driver_serial
    drv = "91288 python3 android/bench/run_campaign.py matrices/x.cells"
    ssh_line = "91288 ssh build-host cd /x && python3 edit_run_cell.py tree/android/bench/run_cell.py"
    fake_pgrep, real_sh = dj.pgrep, dj.sh
    for line, env_serial, busy, what in [
            (drv, "OTHER-PHONE", False, "the job's own campaign driver on another phone"),
            (drv, "FAKE-S", True, "a campaign driver on this phone"),
            (drv, None, True, "a campaign driver that names no phone"),
            ("91288 python3 android/bench/run_cell.py --serial OTHER-PHONE x", "FAKE-S", False,
             "run_cell.py on another phone (argv wins)"),
            ("91288 python3 android/bench/run_cell.py --serial FAKE-S x", None, True, "run_cell.py on this phone"),
            ("91288 python3 -X dev android/bench/run_cell.py --serial FAKE-S x", None, True, "run_cell.py on this phone, python3 -X dev"),
            (ssh_line, None, False, "an ssh client whose remote command names run_cell.py (2026-12-23)"),
            (ssh_line + " --serial FAKE-S", "FAKE-S", False, "the same with this phone's serial in its text")]:
        dj.pgrep = REAL_PGREP
        dj.sh = lambda cmd, _l=line, **kw: (0, _l + "\n") if cmd == ["ps", "-Awwo", "pid=,args="] else real_sh(cmd, **kw)
        dj.driver_serial = lambda pid, _s=env_serial: _s if pid == 91288 else None
        try:
            dj.preflight_android(s26, True, [half])
            ok(not busy, f"host driver, {what}: the phone is not busy")
        except dj.Busy as e:
            ok(busy and "host driver running: 91288 " in str(e), f"host driver, {what}: busy ({e})")
    dj.pgrep, dj.sh = fake_pgrep, real_sh
    dj.driver_serial = real_driver_serial

    print("--- a phone of another model than its entry: stopped before anything runs on it")
    dj.pgrep = lambda pattern: []
    dj.register_devices({"devices": {"s26": s26, "fone": {"platform": "iphone", "identifier": "iPhone0,1"},
                                     "desk": {"platform": "mac", "identifier": "FakeD"}}})
    model_file = os.path.join(state, "model.txt")
    try:
        for read, stops in (("OtherS", True), ("FakeS", False), ("", False)):
            with open(model_file, "w") as fh:
                fh.write(read)
            try:
                dj.preflight_android(s26, True, [half])
                got = ""
            except dj.NotReady as e:
                got = str(e)
            ok(bool(got) == stops, f"model number {read!r}: {got or 'the preflight goes on'}")
            if stops:
                ok(got == "this phone's model number is OtherS, s26 is FakeS (known: s26 = FakeS, fone = iPhone0,1)",
                   "the line names the number read and the phones' known ones, not the Mac's")
        fone = {"platform": "iphone", "identifier": "iPhone0,1", "udid": "FAKE-UDID", "app": "x.y"}
        listing = "Name     Hostname     Identifier     State     Model\nPhone    p.local    FAKE-UDID    connected    Phone (%s)"
        with mock.patch.object(dj, "devicectl", lambda *a, **k: (0, listing % "iPhone9,9")):
            try:
                dj.preflight_iphone(fone, True)
                got = ""
            except dj.NotReady as e:
                got = str(e)
        ok(got.startswith("this phone's model number is iPhone9,9, fone is iPhone0,1 "), f"iPhone: {got}")
    finally:
        os.remove(model_file)
        dj.register_devices(sched)

    print("--- a DDP lab unit (stage 4): never the firing's device; its weekly sitting after the attached "
          "device's, on the switch, once a week (doctor and plan faked, a gcloud that must never run on PATH)")
    # the DDP route's own selftest (android/ddp/selftest.py) runs the plan and a faked billed path on the
    # pinned engine files; here CI has neither them nor an HF cache: the job's two probes are faked, and a
    # gcloud first on PATH records any call (its 1b trap): the job itself never calls gcloud
    dj.pgrep = lambda pattern: []   # the host-driver cases above left a busy driver in place
    gcalls = os.path.join(state, "gcloud-calls.txt")
    with open(os.path.join(bin_dir, "gcloud"), "w") as fh:
        fh.write(f"#!/bin/sh\necho \"$@\" >> {gcalls}\nexit 1\n")
    os.chmod(os.path.join(bin_dir, "gcloud"), 0o755)
    switch = os.path.join(tmp, "switch.json")
    real_switch, real_doctor, real_plan = dj.SWITCH, dj.ddp_doctor, dj.ddp_plan
    dj.SWITCH = switch

    def set_switch(on=True, cap=16):
        with open(switch, "w") as fh:
            json.dump({"push_bench": False, "ddp_weekly": on, "ddp_max_sessions": cap}, fh)

    doctor = {"rc": 0}
    plans = []

    def fake_plan(cells, ddp_id, campaign, env=None):
        plans.append((cells, ddp_id, campaign, env))
        return {"cells": [("litert-lm-cpu", "m/A", "short-chat"), ("litert-lm-gpu", "m/A", "short-chat")],
                "skips": ["litert-lm-cpu m/B short-chat: x (exclude-on s26)"], "jobs": 2,
                "sessions": doctor.get("sessions", 1), "skipped": 1, "device_minutes": 30.0,
                "engine": "v0.18.0", "upload_objects": 12, "upload_bytes": 3e9, "uncached": []}
    dj.ddp_doctor = lambda: (doctor["rc"], "  ok  gcloud\n" if not doctor["rc"] else "FAIL gcloud sign-in  gcloud auth login\n")
    dj.ddp_plan = fake_plan
    unit_cells = cells_file("unit-android.cells",
                            "android litert-lm m/A short-chat backend=cpu file=a.litertlm",
                            "android litert-lm m/A short-chat backend=gpu file=a.litertlm")
    unit = {"platform": "ddp", "display": "Fake lab unit", "identifier": "FakeU (DDP fake-1)",
            "ddp_id": "fake-1", "cells": unit_cells, "timeout_hours": 2}
    sched_ddp = os.path.join(tmp, "schedule-ddp.json")
    with open(sched_ddp, "w") as fh:
        json.dump(dict(sched, devices={"s26": s26, "unit": unit}), fh)

    def unit_campaign():
        return f"{plans[-1][2][:10]}-dashboard-v1-unit-fake-1"

    def job_ddp(*argv, day=None):
        buf = io.StringIO()
        saved = sys.argv
        sys.argv = ["dashboard_job.py", *argv, "--schedule", sched_ddp]
        class SittingDay(datetime.date):
            @classmethod
            def today(cls):
                return day

        try:
            with contextlib.redirect_stdout(buf), contextlib.ExitStack() as stack:
                if day is not None:
                    stack.enter_context(mock.patch.object(dj.datetime, "date", SittingDay))
                code = dj.main()
        finally:
            sys.argv = saved
        return code, buf.getvalue().splitlines()

    def at(lines, text):
        return next((i for i, ln in enumerate(lines) if text in ln), None)

    attached("FAKE-A", "FAKE-B")
    sched_units = dict(schedule, devices=dict(schedule["devices"], unit=unit))
    k3, _, rep3 = dj.resolve_device(sched_units, "auto", now=now, rows=older_a, admitted={}, retakes={}, skip=set())
    rep3 = {e["key"]: e for e in rep3}
    ok(k3 == "alpha" and rep3["unit"]["state"] == "ddp" and "after the attached device's sitting" in rep3["unit"]["detail"],
       f"auto: the lab unit (never measured) is no candidate, alpha is chosen ({k3}; unit: {rep3['unit']['detail']})")

    set_switch(True)
    attached("FAKE-S")
    code, lines = job_ddp("auto", "--dry-run")
    ucamp = unit_campaign()
    i_done, i_ddp = at(lines, "=== done: OK"), at(lines, "ddp: unit (Fake lab unit): due: never measured")
    i_slot = at(lines, f"=== slot unit (Fake lab unit, DDP fake-1) campaign {ucamp}")
    i_mat = at(lines, f"bench matrix {unit_cells} --ddp fake-1 --campaign {ucamp}")
    posts = [i for i, ln in enumerate(lines) if "post: $ " in ln]
    ok(code == dj.EXIT_OK and None not in (i_done, i_ddp, i_slot, i_mat) and i_done < i_ddp < i_slot < i_mat
       and len(posts) == 2 and posts[1] > i_mat and lines[posts[1]].endswith(
           f" {dj.POST} results/raw/{ucamp}-android   [dry-run: printed, not run]"),
       f"auto --dry-run: s26's sitting, its done line and post, then `ddp: unit … due`, the unit's bench matrix "
       f"--ddp line and its post over results/raw/{ucamp}-android (exit {code})")
    ok(any("gtimeout --kill-after=60 7200 " in ln and "--ddp fake-1" in ln for ln in lines),
       "the lab unit's sitting runs under its timeout_hours (2 h)")
    ok(any("ddp plan: 2 jobs in 1 Device Run sessions on fake-1" in ln for ln in lines)
       and any("ddp skip: litert-lm-cpu m/B short-chat" in ln for ln in lines),
       "the plan's jobs, sessions and skipped rows are logged before anything runs")
    attached()
    code, lines = job_ddp("auto", "--dry-run")
    ok(code == dj.EXIT_DEVICE and at(lines, "-> no device to measure now") is not None
       and at(lines, f"bench matrix {unit_cells} --ddp fake-1") is not None,
       f"no attached device (s26 not visible, exit {code}): the lab unit's sitting still runs after the choice")
    attached("FAKE-S")
    code, lines = job_ddp("auto", "--dry-run", "--no-ddp")
    ok(code == dj.EXIT_OK and not any("ddp:" in ln or "--ddp" in ln for ln in lines),
       "--no-ddp: no ddp: line, no lab-unit sitting")
    set_switch(False)
    code, lines = job_ddp("auto", "--dry-run")
    ok(at(lines, "ddp: unit (Fake lab unit): off: ops/autopilot/switch.json ddp_weekly is not true") is not None
       and at(lines, "--ddp fake-1") is None,
       "ddp_weekly false: one `ddp: … off` line, no lab-unit sitting")
    code, lines = job_ddp("unit", "--dry-run")
    ok(code == dj.EXIT_CONFIG and at(lines, "ddp_weekly is not true") is not None and at(lines, "--ddp fake-1") is None,
       f"ddp_weekly false: the lab unit by hand refuses too (exit {code}, CONFIG)")
    set_switch(True)
    code, lines = job_ddp("unit", "--dry-run")
    ucamp = unit_campaign()
    ok(code == dj.EXIT_OK and at(lines, f"bench matrix {unit_cells} --ddp fake-1 --campaign {ucamp}") is not None
       and at(lines, "SESSION.json would read admitted true") is not None,
       f"the lab unit by hand (dashboard_job.py unit): its sitting, exit {code}")
    # the unit's env (schedule.json; s26-ddp sets BENCH_DDP_ALL_RUNTIMES=1) goes to its plan and its run alike
    with open(sched_ddp, "w") as fh:
        json.dump(dict(sched, devices={"s26": s26, "unit": dict(unit, env={"BENCH_DDP_ALL_RUNTIMES": "1"})}), fh)
    n_plans = len(plans)
    code, lines = job_ddp("unit", "--dry-run")
    ucamp = unit_campaign()
    got_env = plans[-1][3] if len(plans) > n_plans else None
    ok(code == dj.EXIT_OK and got_env == {"BENCH_DDP_ALL_RUNTIMES": "1"}
       and at(lines, f"bench matrix {unit_cells} --ddp fake-1 --campaign {ucamp}   env: "
                     "BENCH_DDP_ALL_RUNTIMES='1'") is not None,
       f"the unit's env (schedule.json) reaches its plan and its bench matrix line alike (exit {code}; plan env {got_env})")
    with open(sched_ddp, "w") as fh:
        json.dump(dict(sched, devices={"s26": s26, "unit": unit}), fh)
    set_switch(True, cap=1)
    doctor["sessions"] = 2
    code, lines = job_ddp("unit", "--dry-run")
    ok(code == dj.EXIT_CONFIG and at(lines, "the plan needs 2 Device Run sessions") is not None
       and at(lines, "--ddp fake-1 --campaign") is None,
       f"a plan over ddp_max_sessions (2 > 1): nothing started, exit {code}")
    doctor.update(sessions=1, rc=1)
    set_switch(True)
    n_plans = len(plans)
    code, lines = job_ddp("unit", "--dry-run")
    ok(code == dj.EXIT_DEVICE and at(lines, "doctor (check_ddp) FAILED: FAIL gcloud sign-in") is not None
       and len(plans) == n_plans, f"the doctor FAILs (gcloud signed out): exit {code}, no plan, no sitting")
    doctor["rc"] = 0

    print("--- the lab unit's window (interval_days, 6): due, done (an admitted session in the last 6 days), "
          "tried (a billed sitting in them not admitted), off, by hand")
    urow = lambda camp, **d: dict(row(camp, "FakeU (DDP fake-1)", **d), platform="android")
    sess_of = lambda rows: dj.device_sessions({"devices": {"unit": unit}}, rows, {}, set()).get("unit") or []
    due, why = dj.ddp_due("unit", unit, now, sess_of([urow("d9-dashboard-v1-unit-fake-1-android", days=9)]), True, None)
    ok(due and why.startswith("due: last admitted"), f"last admitted 9 days ago: {why}")
    due, why = dj.ddp_due("unit", unit, now, sess_of([urow("now-dashboard-v1-unit-fake-1-android", minutes=40)]), True, None)
    ok(not due and why.startswith("done: admitted") and why.endswith("within 6 days"),
       f"an admitted session 40 min ago: {why}")
    due, why = dj.ddp_due("unit", unit, now, sess_of([urow("now-dashboard-v1-unit-fake-1-android", minutes=40)]), True, None)
    rows_refused = [urow("now-dashboard-v1-unit-fake-1-android", minutes=40)]
    due, why = dj.ddp_due("unit", unit, now, dj.device_sessions({"devices": {"unit": unit}}, rows_refused,
                          {"results/raw/now-dashboard-v1-unit-fake-1-android": False}, set()).get("unit") or [],
                          True, ("now-dashboard-v1-unit-fake-1-android", "DEVICE", "no record"))
    ok(not due and "was not admitted" in why and "a person looks" in why, f"a billed sitting in the window, not admitted: {why}")
    due, why = dj.ddp_due("unit", unit, now, [], False, None)
    ok(not due and why.startswith("off:"), f"the switch off: {why}")
    due, why = dj.ddp_due("unit", dict(unit, auto=False), now, [], True, None)
    ok(not due and "by hand" in why, f"auto: false: {why}")
    traw = os.path.join(tmp, "troot", "results", "raw")
    for name, started, adm, sessions in (("a-dashboard-v1-unit-fake-1-android", now - datetime.timedelta(hours=1), False, ["s-1"]),
                                         ("b-dashboard-v1-unit-fake-1-r-android", now - datetime.timedelta(days=9), False, ["s-2"]),
                                         ("c-dashboard-v1-unit-fake-1-x-android", now - datetime.timedelta(hours=2), False, []),
                                         ("d-dashboard-v1-unit-fake-1-y-android", now - datetime.timedelta(hours=3), True, ["s-3"])):
        os.makedirs(os.path.join(traw, name))
        with open(os.path.join(traw, name, "SESSION.json"), "w") as fh:
            json.dump({"started": started.strftime("%Y-%m-%d %H:%M:%S"), "admitted": adm, "verdict": "DEVICE",
                       "reason": "no record", "ddp": {"sessions": sessions}}, fh)
    tried = dj.ddp_tried("unit", dj.ddp_window(unit, now)[1], root=os.path.join(tmp, "troot"))
    ok(tried and tried[0] == "a-dashboard-v1-unit-fake-1-android",
       f"ddp_tried: the window's sitting that ran sessions and was not admitted (not one 9 days old, not one that "
       f"posted none, not an admitted one): {tried}")
    # a session is billed from its POST: a sitting that was killed (no SESSION.json) or timed out (no session
    # listed) counts, and one whose POST was refused does not
    found = {}
    for case, files in (("killed", ["ddp/operation-create-1.json"]),
                        ("timed-out", ["SESSION.json", "ddp/operation-create-1.json"]),
                        ("refused", ["ddp/error-1.json"]),
                        ("unanswered", ["ddp/creates.json"]),     # asked for, no answer: it may exist
                        ("none-asked", ["ddp/creates.json"])):    # {} = no session was asked for, or each was refused
        cut = os.path.join(tmp, "cut-" + case)
        folder = os.path.join(cut, "results", "raw", f"{case}-dashboard-v1-unit-fake-1-android")
        os.makedirs(os.path.join(folder, "ddp"))
        for name in files:
            with open(os.path.join(folder, name), "w") as fh:
                json.dump({"started": now.strftime("%Y-%m-%d %H:%M:%S"), "admitted": False, "verdict": "TIMEOUT",
                           "reason": "cut", "ddp": {"sessions": []}} if name == "SESSION.json" else
                          ({"1": None} if case == "unanswered" else {}) if name == "ddp/creates.json" else {"name": "op"}, fh)
        t = dj.ddp_tried("unit", dj.ddp_window(unit, datetime.datetime.now().astimezone())[1], root=cut)
        found[case] = t and t[0]
    ok(found == {"killed": "killed-dashboard-v1-unit-fake-1-android",
                 "timed-out": "timed-out-dashboard-v1-unit-fake-1-android", "refused": None,
                 "unanswered": "unanswered-dashboard-v1-unit-fake-1-android", "none-asked": None},
       f"ddp_tried: a sitting that started a session and was cut off or timed out is billed, so it counts; one whose "
       f"POST was refused does not: {found}")

    # the rolling window, not the attached devices' Monday week: a Sunday-night sitting is not repeated
    # by the Monday 02:00 firing (the 2026-10-18 real sitting ran on a Sunday night)
    mon = datetime.datetime(2026, 10, 19, 2, 0).astimezone()

    def urow_at(t):
        return {"campaign": "results/raw/x-dashboard-v1-unit-fake-1-android", "platform": "android",
                "device": "FakeU (DDP fake-1)",
                "timestamp": t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    due, why = dj.ddp_due("unit", unit, mon, sess_of([urow_at(mon - datetime.timedelta(hours=2, minutes=30))]), True, None)
    ok(not due and why.endswith("within 6 days"),
       f"a sitting that ended Sunday 23:30: the Monday 02:00 firing does not repeat it ({why})")
    due, why = dj.ddp_due("unit", unit, mon, sess_of([urow_at(mon - datetime.timedelta(days=6, hours=1))]), True, None)
    ok(due and why.endswith("none in the last 6 days"), f"6 days and an hour before the firing: due ({why})")
    due, why = dj.ddp_due("unit", dict(unit, interval_days=3), mon,
                          sess_of([urow_at(mon - datetime.timedelta(days=4))]), True, None)
    ok(due and why.endswith("none in the last 3 days"), f"interval_days 3 in the entry: 4 days ago is due ({why})")

    print("--- the lab unit's sitting, run against a fake bench in a temp ROOT: SESSION.json, ledger line, post")
    froot = os.path.join(tmp, "froot")
    os.makedirs(os.path.join(froot, "results", "raw"))
    os.makedirs(os.path.join(froot, "matrices"))
    open(os.path.join(froot, "matrices", "anchors.cells"), "w").close()     # main() starts no sitting without the file
    with open(os.path.join(froot, "bench"), "w") as fh:
        fh.write(FAKE_BENCH)
    os.chmod(os.path.join(froot, "bench"), 0o755)
    fake_post = os.path.join(tmp, "fake_post.py")
    with open(fake_post, "w") as fh:
        fh.write(f"import sys\nopen({os.path.join(state, 'post-argv.txt')!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n")
    real_root, real_post, real_rows = dj.ROOT, dj.POST, dj.load_rows
    dj.ROOT, dj.POST = froot, fake_post
    dj.load_rows = lambda path=None: [{"campaign": f"results/raw/{unit_campaign()}-android", "device": "FakeU (DDP fake-1)", "runtime": "litert-lm-gpu",
                                       "model_id": "m/A", "task": "short-chat"}]
    pdir = os.path.join(tmp, "pages")
    # who pays comes first. Nobody named, or half a pair: the ledger has the whole sentence, and neither the doctor nor a plan ran
    for name in ("BENCH_CLOUD_PROJECT", "BENCH_CLOUD_BUCKET", "BENCH_DDP_PROJECT", "BENCH_DDP_BUCKET"):
        os.environ.pop(name, None)
    os.environ["BENCH_LOCAL_PATHS"] = payer = os.path.join(tmp, "payer.json")
    for keys, shell, words in (({}, {}, "BENCH_CLOUD_PROJECT is not set, and there is no --project."),
                               ({"cloud_project": "of-the-file"}, {}, '"cloud_bucket" in ops/local-paths.json is missing, and the two belong together.'),
                               ({}, {"BENCH_CLOUD_PROJECT": "of-the-file "}, "BENCH_CLOUD_PROJECT '$PROJECT ' is not a Cloud project id")):
        with open(payer, "w") as fh:
            json.dump(keys, fh)
        os.environ.update(shell)
        code, lines = job_ddp("unit", "--once")
        for name in shell:
            del os.environ[name]
        dj._unlock(".job.lock.unit")
        last = open(os.path.join(dj.LOG_DIR, "ledger.tsv")).read().splitlines()[-1].split("\t")
        ok(code == dj.EXIT_CONFIG and last[4] == "CONFIG" and last[5].startswith(words) and at(lines, "doctor (check_ddp)") is None
           and "of-the-file" not in "".join(lines + last), f"it is not known who pays: exit {code}, {last[4:6]}")
    with open(payer, "w") as fh:        # from here on as on a computer whose timer starts the job
        json.dump({"cloud_project": "of-the-file", "cloud_bucket": "of-the-file-too"}, fh)
    code, lines = job_ddp("unit", "--once", "--post-page-out", pdir, "--no-page-commit")
    ok(at(lines, "ddp: billed to Cloud project $PROJECT (cloud_project in ops/local-paths.json). Files go through gs://$BUCKET (cloud_bucket in "
                 "ops/local-paths.json).") is not None and "of-the-file" not in "".join(lines), "the job's lines say where the two are named and not the names")
    dj._unlock(".job.lock.unit")    # main() keeps its device lock to the process's end
    ucamp = unit_campaign()
    urel = f"results/raw/{ucamp}-android"
    sjson = os.path.join(froot, urel, "SESSION.json")
    sdoc = json.load(open(sjson)) if os.path.exists(sjson) else {}
    ok(code == dj.EXIT_OK and sdoc.get("admitted") is True and sdoc.get("reason") == dj.DDP_REASON
       and sdoc.get("anchor", "x") is None and sdoc.get("platform") == "ddp" and sdoc.get("job") == "dashboard-v1",
       f"exit {code}; SESSION.json admitted true, the lab unit's reason, anchor null, platform ddp")
    d = sdoc.get("ddp") or {}
    ok(d.get("id") == "fake-1" and d.get("sessions") == ["session-fake0001"] and d.get("jobs") == 2
       and d.get("device_minutes") == 14.5 and d.get("plan", {}).get("sessions") == 1,
       f"ddp: the unit id, the session the dir pulled, 2 jobs, 9.5 + 5.0 device-min (nanosecond times read): {d}")
    ok(sdoc.get("cells_expected") == 2 and sdoc.get("cells_with_records") == 1 and sdoc.get("skipped"),
       f"cells: the plan's 2 jobs, 1 with records (the summary's rows of the campaign and the unit); SKIPPED kept "
       f"({sdoc.get('cells_with_records')}/{sdoc.get('cells_expected')})")
    led = open(os.path.join(dj.LOG_DIR, "ledger.tsv")).read().splitlines()
    ok(led and led[-1].split("\t")[2:5] == ["unit", urel, "OK"], f"one ledger line: {led[-1].split(chr(9))[2:5]}")
    argv_post = open(os.path.join(state, "post-argv.txt")).read().split() if os.path.exists(
        os.path.join(state, "post-argv.txt")) else []
    ok(argv_post == ["--page-out", os.path.join(pdir, f"{ucamp}-android"), "--no-page-commit", urel],
       f"the post over the dir, with --page-out <dir>/<campaign> and --no-page-commit passed through: {argv_post}")
    day = datetime.date.fromisoformat(ucamp[:10])
    code, lines = job_ddp("unit", "--once", day=day)
    dj._unlock(".job.lock.unit")
    ok(code == dj.EXIT_CONFIG and at(lines, "holds a sitting already") is not None,
       f"a second sitting the same day without --suffix: refused before the doctor (exit {code})")
    # a sitting that was killed, or lost a POST's answer, left no SESSION.json: its dir takes no second one
    for sfx, name, doc in (("cut", "operation-create-1.json", {"name": "op"}), ("lost", "creates.json", {"1": None})):
        ddir = os.path.join(froot, f"results/raw/{ucamp}-{sfx}-android", "ddp")
        os.makedirs(ddir)
        with open(os.path.join(ddir, name), "w") as fh:
            json.dump(doc, fh)
        code, lines = job_ddp("unit", "--once", "--suffix", sfx, day=day)
        dj._unlock(".job.lock.unit")
        ok(code == dj.EXIT_CONFIG and at(lines, "asked for a Device Run session already") is not None
           and not os.path.exists(os.path.join(os.path.dirname(ddir), "SESSION.json")),
           f"a second sitting into a dir that asked for a session ({name}): refused, nothing started (exit {code})")
    dj.load_rows = lambda path=None: []
    paying = dict(BENCH_CLOUD_PROJECT="a-named-project", BENCH_CLOUD_BUCKET="gs://a-named-bucket/x")
    kept = {name: os.environ.get(name) for name in paying}
    os.environ.update(paying, FAKE_BENCH_RC="1")
    code, lines = job_ddp("unit", "--once", "--suffix", "r2")
    dj._unlock(".job.lock.unit")
    for name in ("FAKE_BENCH_RC", *paying):
        os.environ.pop(name)
    os.environ.update({name: value for name, value in kept.items() if value is not None})
    s2 = json.load(open(os.path.join(froot, f"results/raw/{unit_campaign()}-r2-android", "SESSION.json")))
    ok(code == dj.EXIT_DEVICE and s2.get("admitted") is False and s2["reason"].startswith("no record (bench matrix --ddp exit 1")
       and s2.get("runner_exit") == 1, f"no record written: admitted false, exit {code} (DEVICE), no post")
    ok("Billed to Cloud project $PROJECT Files go through gs://$BUCKET/x | gcloud storage cp: exit 1: $ACCOUNT does not have" in s2["reason"]
       and "a-named" not in json.dumps(s2) and "someone" not in json.dumps(s2),
       f"SESSION.json is published: its reason names no Cloud project, bucket or account ({s2['reason']})")
    ok(open(os.path.join(state, "post-argv.txt")).read().count("\n") == 1, "no post after the sitting that wrote nothing")
    # two flags scripts/run_flags.py does not know: SESSION.json and the ledger line name both, each with its record
    def flagged_record():
        rel = f"results/raw/{unit_campaign()}-r3-android"
        return rel, f"{rel}/app-path-android/litert-lm-gpu_litert-community_gemma-4-E2B-it-litert-lm_native-benchmark-1024x256_run"

    def flagged_rows(path=None):
        rel, record = flagged_record()
        return [{"campaign": rel, "source": f"{record}{n}.json", "device": "FakeU (DDP fake-1)",
                 "runtime": "litert-lm-gpu", "model_id": "m/A", "task": "short-chat", "run_flags": f"cpu-capped{flag}"}
                for n, flag in ((1, ",engine-melted"), (2, ",engine-fried"), (3, ""))]

    dj.load_rows = flagged_rows
    code, lines = job_ddp("unit", "--once", "--suffix", "r3")
    dj._unlock(".job.lock.unit")
    frel, record = flagged_record()
    s3 = json.load(open(os.path.join(froot, frel, "SESSION.json")))
    led = open(os.path.join(dj.LOG_DIR, "ledger.tsv")).read().splitlines()[-1].split("\t")
    named = [f"run flag 'engine-{flag}' is not in TABLE" for flag in ("melted", "fried")]
    ok(code == dj.EXIT_OK and s3["admitted"] is True and s3["reason"] == dj.DDP_REASON and len(s3["unknown_flags"]) == 2
       and all(a.startswith(b) and a.endswith(f"({record}{n}.json)")
               for n, (a, b) in enumerate(zip(s3["unknown_flags"], named), 1)) and "unknown_flags" not in sdoc,
       f"a lab unit's runs with unknown flags: SESSION.json names each flag and its record ({s3.get('unknown_flags')})")
    ok(led[5].startswith("ok; " + "; ".join(s3["unknown_flags"])) and len(led[5]) > 400,
       f"the ledger line names both too, uncut ({len(led[5])} characters: {led[5][:120]}…)")
    dj.ROOT, dj.POST, dj.load_rows = real_root, real_post, real_rows
    dj.SWITCH, dj.ddp_doctor, dj.ddp_plan = real_switch, real_doctor, real_plan
    ok(not os.path.exists(gcalls), "no gcloud call in any of it (the trap first on PATH)")
    os.remove(os.path.join(bin_dir, "gcloud"))

    dj.pgrep = real_pgrep
    lock = os.path.join(dj.ANDROID_LOCK_DIR, "edge-llm-bench-android-FAKE-S.lock")
    if os.path.exists(lock):
        os.remove(lock)

    # check_holds: a sibling hold that names another phone is skipped; the same phone, or no device, is busy
    hdir = os.path.join(tmp, "holds"); os.makedirs(hdir, exist_ok=True)
    other = os.path.join(hdir, ".iphone_hold")
    live = os.getppid()
    hdev = {"display": "iPhone 18 Pro", "identifier": "iPhone19,2", "hold": os.path.join(hdir, ".device_hold"),
            "hold_also_check": [other]}
    dj.register_devices({"devices": {"p18": {"display": "iPhone 18 Pro", "identifier": "iPhone19,2"},
                                     "p17": {"display": "iPhone 17 Pro", "identifier": "iPhone18,1"}}})
    verdicts = []
    for hold in ({"pid": live, "script": "x-17pro", "device": "iPhone 17 Pro", "started": "2026-10-19 12:23:30"},
                 {"pid": live, "script": "x-18pro", "device": "iPhone 18 Pro", "started": "2026-10-19 12:23:30"},
                 {"pid": live, "script": "x-nodev", "started": "2026-10-19 12:23:30"}):
        with open(other, "w") as fh:
            json.dump(hold, fh)
        try:
            dj.check_holds(hdev, True)
            verdicts.append("free")
        except dj.Busy:
            verdicts.append("busy")
    ok(verdicts == ["free", "busy", "busy"],
       f"check_holds: another phone's hold is skipped, the same phone's and an unnamed one are busy ({verdicts})")
    if os.path.exists(other):
        os.remove(other)
    with open(hdev["hold"], "w") as fh:     # the phone's own hold file, labelled with another device
        json.dump({"pid": live, "script": "dashboard_job.py", "device": "iPhone 17 Pro", "started": "now"}, fh)
    try:
        dj.check_holds(hdev, True)
        own = "free"
    except dj.Busy:
        own = "busy"
    os.remove(hdev["hold"])
    ok(own == "busy", f"check_holds: the device's own hold file is busy whatever device it names ({own})")

    # iphone_runner_busy: a runner that drives another phone (BENCH_UDID) shares only the host
    real_pgrep_i, real_env_i = dj.pgrep, dj.driver_env
    dj.pgrep = lambda pattern: ["4242 bash scripts/bench_matrix_iphone.sh run matrices/x.cells"]
    dj.register_devices({"devices": {"p18": {"display": "iPhone 18 Pro", "udid": "00008160-MINE", "coredevice": "C7A7-MINE"},
                                     "p17": {"display": "iPhone 17 Pro", "udid": "00008150-OTHER"}}})
    rdev = {"display": "iPhone 18 Pro", "udid": "00008160-MINE", "hold_also_check": [other]}
    outcomes = []
    for env_udid, hold in (("00008150-OTHER", None), ("00008160-MINE", None), ("C7A7-MINE", None), ("UNKNOWN-ID", None),
                           (None, {"pid": live, "script": "x-17pro", "device": "iPhone 17 Pro"}),
                           (None, {"pid": live, "script": "x-18pro", "device": "iPhone 18 Pro"}), (None, None)):
        dj.driver_env = lambda pid, var, _u=env_udid: _u if var == "BENCH_UDID" else None
        if hold is None:
            if os.path.exists(other):
                os.remove(other)
        else:
            with open(other, "w") as fh:
                json.dump(hold, fh)
        outcomes.append("busy" if dj.iphone_runner_busy("00008160-MINE", rdev) else "free")
    # two runners whose phone cannot be read and one other phone holding a sibling lock: one runner may be ours
    dj.pgrep = lambda pattern: ["4242 bash scripts/bench_matrix_iphone.sh run a.cells",
                                "4343 bash scripts/bench_matrix_iphone.sh run b.cells"]
    dj.driver_env = lambda pid, var: None
    with open(other, "w") as fh:
        json.dump({"pid": live, "script": "x-17pro", "device": "iPhone 17 Pro"}, fh)
    outcomes.append("busy" if dj.iphone_runner_busy("00008160-MINE", rdev) else "free")
    os.remove(other)
    dj.pgrep, dj.driver_env = real_pgrep_i, real_env_i
    ok(outcomes == ["free", "busy", "busy", "busy", "free", "busy", "busy", "busy"],
       f"iphone_runner_busy: the runner's phone from its environment (another phone free; this phone by udid or coredevice, "
       f"an unknown id: busy), else from the live sibling hold (another phone free; this phone or no hold: busy), two "
       f"unreadable runners for one other-phone hold: busy ({outcomes})")

    # cells_with_records: a row exclude-on= names for the device is not expected of it (the runner skips it
    # with a CELL_SKIP line and no record). Other devices still expect it.
    xcells = os.path.join(tmp, "exclude-on.cells")
    with open(xcells, "w") as fh:
        fh.write("android llama.cpp m/A short-chat\n"
                 "android llama.cpp m/B short-chat exclude=never\n"
                 "android llama.cpp m/C short-chat exclude-on=pixel8a:too-big\n"
                 "mac llama.cpp m/A short-chat\n")
    real_rows_x = dj.load_rows
    dj.load_rows = lambda path=None: [{"campaign": "results/raw/x-android", "device": "Pixel 8a",
                                       "runtime": "llama.cpp", "model_id": "m/A", "task": "short-chat"}]
    try:
        counts = [dj.cells_with_records("results/raw/x-android", xcells, "android", "Pixel 8a", k)
                  for k in ("pixel8a", "s26", None)]
    finally:
        dj.load_rows = real_rows_x
    ok(counts == [(1, 1), (2, 1), (2, 1)],
       f"cells_with_records: the exclude-on=pixel8a row is not expected on pixel8a, expected elsewhere: {counts}")

    with open(xcells, "w") as fh:
        fh.write("mac llama.cpp m/A short-chat exclude-on=m4max:reason\n"
                 "mac llama.cpp m/B short-chat beside=b13368\n")
    with mock.patch.object(dj, "load_rows", return_value=[]):
        counts = dj.cells_with_records("results/raw/x-mac", xcells, "mac", "Mac16,9", "m4max")
    ok(counts == (1, 0), f"cells_with_records: Mac expects exclude-on, skips unsupported beside ({counts})")

def not_as_listed(groups, text=""):
    """The functions of cases that stand only in `groups` or only in MUST_RUN, or twice, or with a share missing, and the functions in `text`, this
    file, that nothing uses: a comment, a string or a name to compare with is no use."""
    parts = [(p.func.__name__, p.keywords) if isinstance(p, functools.partial) else (p.__name__, None) for cases in groups.values() for p in cases]
    whole = [n for n, share in parts if not share]
    for n in {n for n, share in parts if share}:
        shares = [share for m, share in parts if m == n]
        if sorted(s["share"] for s in shares) == list(range(len(shares))) and {s["shares"] for s in shares} == {len(shares)}:
            whole.append(n)
    body = ast.parse(text).body
    compared = {id(n) for part in body for c in ast.walk(part) if isinstance(c, ast.Compare)
                for side in (c.left, *c.comparators) for n in (side, *getattr(side, "elts", ()))}
    used = {n.id for part in body for n in ast.walk(part) if isinstance(n, ast.Name) and id(n) not in compared}
    return sorted(set(whole) ^ set(MUST_RUN) | {n for n in whole + MUST_RUN if max(whole.count(n), MUST_RUN.count(n)) > 1}
                  | {n.name for n in body if isinstance(n, ast.FunctionDef)} - used)


def lists_hold(text):
    """What not_as_listed says when one name is lost from GROUPS, or from GROUPS and MUST_RUN."""
    def without(n):
        return {g: tuple(p for p in cases if getattr(p, "func", p).__name__ != n) for g, cases in GROUPS.items()}
    lost = [n for n in MUST_RUN if not_as_listed(without(n)) != [n]]
    ok(not lost and not_as_listed({**GROUPS, "more": (ok,)}) == ["ok"] and not_as_listed({**GROUPS, "more": GROUPS["parts"][:1]}) == [GROUPS["parts"][0].__name__],
       f"each of the {len(MUST_RUN)} functions of cases is missed by its name when GROUPS has lost it ({lost or 'none is overlooked'})")
    share = {g: cases for g, cases in GROUPS.items() if g != "weeks-2"}
    ok(not_as_listed(share) == ["whole_weeks"], f"so are the weeks when one of their {WEEK_SHARES} shares is lost ({not_as_listed(share)})")
    a = text.index("\nGROUPS = {\n")
    left = sorted(set(MUST_RUN) - set(not_as_listed(GROUPS, text[:a] + text[text.index("\n}\n", a) + 3:])))
    ok(not left, f"one that both have lost is missed as a function that nothing uses ({left or 'all of them'})")


def run_group(name):
    """One group of cases in this process -> the exit code."""
    tmp, dj, state = set_up()
    dj.gone_runs.nowhere = lambda top, campaigns: set()     # runs made up without a folder are runs by hand here (the real one: scripts/test_gone_runs.py)
    for cases in GROUPS[name]:
        cases(tmp, dj, *([state] if cases in (choice_cases, own_firing_cases) else []))
    if _fails:
        print(f"\n{len(_fails)} failure(s); temp dir kept: {tmp}")
        return 1
    shutil.rmtree(tmp)
    print("\nselftest OK")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Device-free selftest of scripts/dashboard_job.py")
    ap.add_argument("--group", choices=GROUPS, help="run this group of cases alone, in this process")
    ap.add_argument("--list", action="store_true", help="print the names of the groups and run none; exit 1 or 2 when they lack a case")
    ap.add_argument("--jobs", type=int, default=4, help="groups at a time (default: 4)")
    args = ap.parse_args()
    with open(__file__, encoding="utf-8") as fh:
        text = fh.read()
    lost = not_as_listed(GROUPS, "" if args.group else text)
    if lost:
        print(f"NOT AS LISTED: {', '.join(lost)}: in GROUPS or in MUST_RUN alone, or a function that nothing uses; nothing was run")
        return 2
    if args.group:
        return run_group(args.group)
    with contextlib.redirect_stdout(sys.stderr if args.list else sys.stdout):
        lists_hold(text)
    if args.list:
        print("" if _fails else "\n".join(GROUPS))
        return int(bool(_fails))

    def group(name):
        return subprocess.run([sys.executable, os.path.abspath(__file__), "--group", name], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    with concurrent.futures.ThreadPoolExecutor(max(1, args.jobs)) as pool:
        for name, p in zip(GROUPS, pool.map(group, GROUPS)):
            print(f"\n=== {name}\n{p.stdout.rstrip()}", flush=True)
            if p.returncode or not p.stdout.endswith("\nselftest OK\n"):      # an exit with 0 in the middle is no pass
                _fails.append(name)
    print(f"\n{len(_fails)} group(s) with a failure: {', '.join(_fails)}" if _fails else f"\nselftest OK, every group ({len(GROUPS)})")
    return 1 if _fails else 0


HOLD_ETA_DATA = os.path.join(ROOT, "scripts", "testdata", "hold-eta")


def beside_count_cases(tmp, dj):
    # The Mac ExecuTorch twins have separate captures, with beside before the artifact hash.
    bcells = os.path.join(tmp, "beside.cells")
    with open(bcells, "w") as fh:
        row = "mac executorch m/A short-chat backend=mlx file=a.pte recipe=r context-tokens=2048"
        fh.write(row + "\n" + row + " beside=v1.6.0\n")
    artifact = hashlib.sha256(b"a.pte|r").hexdigest()[:12]
    stem = "executorch_m_A_short-chat_mlx_ctx2048"
    pinned = dict(campaign="results/raw/x-mac", device="Mac16,9", runtime="executorch-mlx",
                  model_id="m/A", task="short-chat", source=f"{stem}_{artifact}.jsonl")
    beside = dict(pinned, source=f"{stem}_besidev1_6_0_{artifact}.jsonl")
    from render_dashboard import is_beside_capture
    retry = beside["source"] + ".attempt1"
    cells = dj.load_cells(bcells)
    ok(dj.beside_cell_of(cells, "mac", beside["runtime"], "m/A", "short-chat", retry) is not None
       and is_beside_capture("mac", beside["runtime"], "m/A", "short-chat", retry),
       "a first attempt has the same beside row as the final attempt")
    with mock.patch.object(dj, "load_rows", return_value=[dict(beside, made_again="first")]):
        _, have = dj.recorded_cells("results/raw/x-mac", bcells, "mac", "Mac16,9")
        ok(not have, "a first attempt in the summary cannot stand in for a planned row")
    real_rows = dj.load_rows
    try:
        counts = []
        wrong_artifact = dict(beside, source=beside["source"].replace(artifact, "0" * 12))
        for rows in ([pinned], [beside], [pinned, beside], [pinned, wrong_artifact],
                     [wrong_artifact], [beside, wrong_artifact]):
            dj.load_rows = lambda path=None: rows
            counts.append(dj.cells_with_records("results/raw/x-mac", bcells, "mac", "Mac16,9"))
    finally:
        dj.load_rows = real_rows
    ok(counts == [(2, 1), (2, 1), (2, 2), (2, 1), (2, 0), (2, 1)],
       f"cells_with_records: pinned and beside captures count separately, with their own artifact: {counts}")

    # The Android runner uses a double underscore and keeps the tag verbatim.
    with open(bcells, "w") as fh:
        row = "android llama.cpp m/A short-chat"
        fh.write(row + "\n" + row + " engine-build=b13368 beside=b13368\n")
    pinned = dict(campaign="results/raw/x-android", device="Pixel 8a", runtime="llama.cpp",
                  model_id="m/A", task="short-chat", source="llama.cpp_m_A_short-chat_2099-01-01T00-00-00.000000_run1.json")
    beside = dict(pinned, source=pinned["source"].replace("_2099", "__besideb13368_2099"))
    try:
        dj.load_rows = lambda path=None: [pinned, beside]
        counts = dj.cells_with_records("results/raw/x-android", bcells, "android", "Pixel 8a")
    finally:
        dj.load_rows = real_rows
    ok(counts == (2, 2), f"cells_with_records: Android beside capture: {counts}")

    # A repeat list can ask for two files of one repository.
    args = pinned["campaign"], bcells, "android", pinned["device"]
    for files in (("one/a.gguf", "two/b.gguf"), ("two/b.gguf", "one/a.gguf"), ("one/a.gguf",)):
        with open(bcells, "w") as fh:
            for file in files:
                fh.write(f"{row} file={file} context-tokens=2048\n")
        for record, expected in (("a.gguf", ["one/a.gguf"]), ("m_A_a.gguf", ["one/a.gguf"]),
                                 ("two/b.gguf", ["two/b.gguf"] if len(files) == 2 else []),
                                 ("other.gguf", []), ("", ["one/a.gguf"] if len(files) == 1 else [])):
            with mock.patch.object(dj, "load_rows", return_value=[dict(pinned, model_file=record, decode_tps="12")]):
                want, have = dj.cells_measured(*args, numbers=True)
                ok(len(want) == len(files) and [want[k]["opts"]["file"] for k in have] == expected
                   and dj.recorded_cells(*args) == (set(want), set(have)), f"only the file in the record counts ({record}, {files})")

    with open(bcells, "w") as fh:
        for file in ("one/a.gguf", "two/b.gguf"):
            fh.write(f"{row} file={file} engine-build=b13368 beside=b13368\n")
    with mock.patch.object(dj, "load_rows", return_value=[dict(beside, model_file="b.gguf")]):
        want, have = dj.cells_measured(*args)
        ok([want[k]["opts"]["file"] for k in have] == ["two/b.gguf"], "a newer release also needs its own file")

    # A warm capture must never satisfy a cold row, in either file order.
    cold_row = row + " engine-build=b13368 beside=b13368"
    warm_row = cold_row + " regime=warm"
    warm = dict(beside, source=beside["source"].replace("_2099", "__warm_2099"))
    wrong_tag = dict(beside, source=beside["source"].replace("b13368", "b99999"))
    counts, regimes = [], []
    try:
        for pair in ((cold_row, warm_row), (warm_row, cold_row)):
            with open(bcells, "w") as fh:
                fh.write("\n".join((row, *pair)) + "\n")
            for rows in ([beside], [warm], [beside, warm], [wrong_tag]):
                dj.load_rows = lambda path=None: rows
                counts.append(dj.cells_with_records("results/raw/x-android", bcells, "android", "Pixel 8a"))
            cells = dj.load_cells(bcells)
            for capture in (beside, warm):
                matched = dj.beside_cell_of(cells, "android", capture["runtime"], capture["model_id"],
                                            capture["task"], capture["source"])
                regimes.append(matched["opts"].get("regime", "cold") if matched else None)
    finally:
        dj.load_rows = real_rows
    ok(counts == [(3, 1), (3, 1), (3, 2), (3, 0)] * 2 and regimes == ["cold", "warm"] * 2,
       f"cells_with_records: Android beside cold and warm capture slots in either row order: {counts}, {regimes}")


def beside_night_cases(tmp, dj):
    """What a newer release beside the pinned rows (beside=<tag>) changes in the nights: the time and the space of the runs
    that have such rows, the side builds a phone needs for them; and that the anchor is judged without them."""
    import hold_eta
    print("--- a newer release beside the pinned rows: its launches, its time, its space, and never the anchor's")
    top = os.path.join(tmp, "beside-night")
    os.makedirs(os.path.join(top, "logs"))
    plain, both, alone = (os.path.join(top, f"{n}.cells") for n in ("plain", "both", "alone"))
    gpu = "android litert-lm m/A short-chat backend=gpu engine-build=v1.0.0-pregpu cooldown=10 file=a.litertlm"
    cpu = "android litert-lm m/A short-chat backend=cpu cooldown=10 file=a.litertlm"
    gpu2, cpu2 = gpu.replace("v1.0.0-", "v2.0.0-") + " beside=v2.0.0", cpu + " engine-build=v2.0.0 beside=v2.0.0"
    for path, rows in ((plain, [gpu, cpu]), (both, [gpu, gpu2, cpu, cpu2 + " exclude-on=small:no-time"]),
                       (alone, [gpu])):
        with open(path, "w") as fh:
            fh.write("\n".join(rows) + "\n")

    # a run with the release beside it: each launch line names it, and keeps its own length
    at, lines = datetime.datetime(2099, 1, 5, 2), []
    say = lambda text: lines.append(text.replace("@", f"{at:%Y-%m-%d %H:%M:%S}").replace("#", f"{at:%H:%M:%S}"))
    say("[@] hold taken: x")
    say(f"[@] $ gtimeout --kill-after=60 2700 /x/bench matrix {both} --platform android --campaign c   env: ")
    for n in (1, 2, 3):
        for arm, s in (("gpu", 100), ("gpu beside", 100), ("cpu", 200), ("cpu beside", 200)):
            backend, _, tag = arm.partition(" ")
            say(f"=== litert-lm/{backend} m/A short-chat{' beside=v2.0.0' if tag else ''} (#)")
            say("run 1/1 OK passes=2")
            at += datetime.timedelta(seconds=s)
        say(f"--- round {n}/3 complete #")
    say("[@] bench matrix exit 0")
    say("[@] hold released")
    with open(os.path.join(top, "logs", "2099-01-05-big.log"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    hist = hold_eta.history(os.path.join(top, "logs"), "big")
    a, b, a2, b2 = (f"litert-lm/{x} m/A short-chat{tag}|1" for tag in ("", " beside=v2.0.0") for x in ("gpu", "cpu"))
    ok(set(hist["launches"]) == {a, b, a2, b2} and hist["made"] == {f"matrix|{both}": [{a: 3, b: 3, a2: 3, b2: 3}]}
       and hist["rounds"] == {f"matrix|{both}": [1800.0]},
       f"lengths: a launch beside= names has a length of its own, and a run's length comes with the launches it had "
       f"({hist['launches'].keys()}; {hist['made']}; {hist['rounds']})")

    def start(cells, key="big", **lengths):
        dev = {"platform": "android"}
        stages = hold_eta.plan_stages([("matrix", cells, "x")], dev, key, {**hist, **lengths})
        return hold_eta.Sitting(stages, {**hist, **lengths}).start_length(stages[0])
    grown = {"rounds": {f"matrix|{both}": [1200.0]}, "made": {f"matrix|{both}": [{a: 3, b: 3}]}}
    shrunk = {"rounds": {f"matrix|{plain}": [2400.0]}, "made": {f"matrix|{plain}": [{a: 3, b: 3, a2: 3, b2: 3}]}}
    ok([start(both), start(both, **grown), start(both, key="small", **grown), start(plain, **shrunk)] == [2100, 2400, 1600, 1500],
       f"lengths: rows a list did not have in its newest run are added to that run's length, with the launch that builds a new "
       f"line's cache, rows it lost are taken off, "
       f"rows left out on the phone count for neither ({start(both)}, {start(both, **grown)}, "
       f"{start(both, key='small', **grown)}, {start(plain, **shrunk)})")
    reserve = hold_eta.GATE_RESERVE_S
    ok([hold_eta.night_holds(needs, 10000) for needs in ([5000 - reserve] * 3, [20000, 1], [])] == [2, 0, 0]
       and hold_eta.night_holds([1e9], None) == 1,
       "night_holds: the runs of a night in their order, up to the first that would not end in it")
    runs = [(5, 4, False), (9, 8, False), (3, 2, False), (4, 3, True), (3, 2, False)]
    ok([hold_eta.fill(runs, rooms) for rooms in ((7, 9, 7), (None,), (2, 8), ())] ==
       [([[0, 2], [1], [3, 4]], []), ([[0, 1, 2, 3, 4]], []), ([[], [0, 2]], [1, 3, 4]), ([], [0, 1, 2, 3, 4])]
       and hold_eta.fill(runs[2:], [9])[0] == [[0, 1]],
       "the turns of a phone's runs: a room takes those that end in it, a shorter one goes ahead of one that would not, which is asked "
       "first in the next room; behind another run of its sitting a run needs no anchor phase, a sitting of its own does")
    week = hold_eta.PhoneWeek.__new__(hold_eta.PhoneWeek)
    week.lengths, week.anchor, week.room = {"launches": {}, "stages": {}, "rounds": {}, "leads": {}}, hold_eta.Stage("matrix", "x", "anchor", rows=[]), 10000
    phase = hold_eta.Sitting([week.anchor], week.lengths).start_length(week.anchor)
    week.by_day, three, whole = (), (9999 - phase - 2 * hold_eta.CAP_WAIT_S - 3 * reserve) / 3, 9000.0

    def nights(*runs, groups=None):
        week.groups = groups or [2] * len(runs)
        return week.nights([phase + s for s in runs])
    ok([nights(*runs) for runs in ([three] * 3, [three] * 4, [three, three, three + 2], [three, whole, three], [20000, 1], [])] == [1, 2, 2, 2, 8, 0],
       "the nights of a week: the runs of a night follow under one anchor phase, each while it ends in time, a shorter one ahead of one "
       "that does not; a run too long for every night has no turn in the week")
    # the last one has no night in the first week: in the next it goes first and shares its night with the shortest one
    ok([nights(2500.0, 3000.0, *[whole] * 5, 5500.0, 5500.0, groups=[g] * 9) for g in (2, 0, 1)] == [7, 7, 8],
       "the nights of a week: what one week had no night for begins the next, the every_week lists in their own order")
    needs, turns = [phase + s for s in [whole] * 9], []
    for by_day in ((), [[6, 10000, False]], [[5, 10000, True], [6, 10000, False]], [[5, 10000, True]], [[2, 9000, False], [5, 10000, True], [6, 10000, False]]):
        week.by_day = by_day
        turns.append([list(week.turns(needs[:n]).values()) for n in (7, 8, 9)])
    week.by_day, seven = (), [1, 2, 3, 4, 5, 6, 7]
    ok(turns == [[seven, [*seven, 8], [*seven, 8, 9]], [seven, [*seven, 7], [*seven, 7, 8]], [seven, [*seven, 7], [1, 2, 3, 4, 5, 6, 6, 7, 7]],
                 [seven, [1, 2, 3, 4, 5, 6, 6, 7], [1, 2, 3, 4, 5, 6, 6, 7, 8]], [seven, [*seven, 7], [1, 2, 3, 4, 5, 6, 6, 7, 7]]],
       f"the turns of a week: the hours by day come behind the night of their date, those kept back only in a week that is short without "
       f"them, and hours that hold no run change nothing ({turns})")

    # the builds and the space of the rows a phone runs
    big, small = ({"platform": "android", "serial": "X", "identifier": k} for k in ("big", "small"))
    dj.register_devices({"devices": {"big": big, "small": small}})
    # named by a sha256, as in the Hub's cache: the fake phone then does not read its 3 GB to have one
    rc, blob = dj.phone_runner(), os.path.join(top, hashlib.sha256(b"blob").hexdigest())
    with open(blob, "wb") as fh:
        fh.truncate(3 * 10 ** 9)
    copy = lambda model, runtime, file, *a, **k: [rc.Copy(f"{rc.DEV_DIR}/models/m_A_{file}", "m_A_" + file, blob, "0")]
    with mock.patch.object(rc, "cell_copies", copy):
        tools = [sorted(t.split("/engines/")[1].split("/")[0] for t in dj.side_build_tools(both, d)) for d in (big, small)]
        space = [(dj.files_footprint(both, d), dj.beside_caches_gb(both, d)) for d in (big, small)]
    ok(tools == [["v1.0.0-pregpu", "v2.0.0", "v2.0.0-pregpu"], ["v1.0.0-pregpu", "v2.0.0-pregpu"]]
       and space == [(6.0, 3.0), (6.0, 0.0)],
       f"a phone needs the builds of the rows it runs, and once more the weight cache of a file the release beside it runs "
       f"on the CPU ({tools}; {space})")
    phone = FakePhone()
    name, cache = "m_A_a.litertlm", "m_A_a.litertlm_1_2.xnnpack_cache"
    phone.put(name, blob)
    phone.files[FakePhone.MODELS + cache] = (10 ** 9, 1, "0")
    for build in ("v2.0.0", "v0.9.0"):
        phone.files[f"{rc.ENGINES_DIR}/{build}/models/{cache}"] = (2 * 10 ** 9, 1, "0")
    with mock.patch.object(dj, "sh", phone.sh):
        sizes = dj.android_sizes("X")
        needs = [dj.android_models_of(f, big) for f in (plain, both)]
        has = [round(dj.android_present_gb("X", f, big, sizes), 1) for f in (plain, both, alone)]
        has.append(round(dj.android_present_gb("X", both, small, sizes), 1))
        drops = [dj.copies_for_room(sizes, 99, [needs[1]], keep) for keep in ([], needs[0], needs[1],
                                                                                dj.android_models_of(alone, big))]
        dj.android_drop("X", {n: sizes[n] for n in drops[1]}, False)
    ok(needs == [{name, name + "@"}, {name, name + "@", name + "@v2.0.0"}] and has == [3.9, 5.9, 2.9, 3.9]
       and drops == [[name, cache, cache + "@v2.0.0"], [cache + "@v2.0.0"], [], [cache, cache + "@v2.0.0"]] and phone.removed == [cache + "@v2.0.0"],
       f"room: the cache of the release beside a file goes with it, or alone while a run left of the week needs only the "
       f"file; another build's is not counted, nor one another run left for a file this run has on the GPU only, or that the "
       f"phone leaves out ({needs}; {has}; {drops}; {phone.removed})")

    # a list has ended: what the release beside it cached goes with its markers, and nothing else does
    side = lambda build, what: f"{rc.ENGINES_DIR}/{build}/models/{name}_1_2{what}"
    mark = lambda what: f"{rc.DEV_DIR}/markers/{name}.{what}.cachebuilt"
    program = "_mldrift_program_cache.bin"
    new = [side("v2.0.0", ".xnnpack_cache"), side("v2.0.0-pregpu", program), mark("cpu.v2.0.0.sidecache"),
           mark("cpu.v2.0.0.sidecache.v2.0.0.ctx2048"), mark("gpu.v2.0.0-pregpu.sidecache")]
    old = [FakePhone.MODELS + name, FakePhone.MODELS + cache, side("v1.0.0-pregpu", program), side("v0.9.0", ".xnnpack_cache"),
           f"{rc.ENGINES_DIR}/v2.0.0/litert_lm_advanced_main", mark("cpu"), mark("gpu.v1.0.0-pregpu.sidecache")]
    own = os.path.join(top, "own.cells")
    with open(own, "w") as fh:
        fh.write(cpu + " engine-build=v2.0.0\n")
    hold, left = dj.PhoneHold("hold_cli.py", os.path.join(top, "hold")), {}
    for case, files, week, pid in (("ended", [both], [both], os.getpid()), ("another list", [plain], [both], os.getpid()),
                                   ("its own row", [both], [both, own], os.getpid()), ("not ours", [both], [both], 1)):
        phone.files = {p: (10 ** 9, 1, "0") for p in new + old}
        with open(hold.path, "w") as fh:
            json.dump({"pid": pid}, fh)
        with mock.patch.object(dj, "sh", phone.sh), contextlib.redirect_stdout(io.StringIO()):
            dj.drop_beside_caches({"anchors": plain, "cells": plain}, dict(big, extra_cells=[{"cells": f, "tag": "x"} for f in week]), files,
                                  hold=hold)
        left[case] = [p for p in new + old if p in phone.files]
    ok(left == {"ended": old, "another list": new + old, "its own row": [p for p in new if "v2.0.0-pregpu" not in p] + old,
                "not ours": new + old},
       f"room: when a list has ended the caches of the release beside it go, GPU and CPU, with their markers; the pinned "
       f"ones, those of a weekly row that runs on that build itself, and all of a phone that is no longer ours stay ({left})")

    # the anchor's cell measured on another build in the same session, or in an earlier one, is no anchor run
    stem = "llama.cpp_unsloth_Qwen3-0.6B-GGUF_short-chat"
    now = datetime.datetime.now(datetime.timezone.utc)

    def rows(camp, tps, beside, days):
        return [{"campaign": camp, "platform": "android", "device": "big", "runtime": "llama.cpp", "task": "short-chat",
                 "timestamp": (now - datetime.timedelta(days=days, minutes=n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "model_id": "unsloth/Qwen3-0.6B-GGUF", "engine_version": "b2" if beside else "b1", "decode_tps": str(tps),
                 "cold_run": "True", "first_ever": "", "thermal_initial": "nominal",
                 "source": f"{stem}{'__besideb2' if beside else ''}_t{n}.json"} for n in range(3)]
    schedule = {"anchors": "matrices/anchors.cells", "admission": {}}
    data = rows("r/now", 30, False, 0) + rows("r/now", 90, True, 0) + rows("r/old", 29, False, 3) + rows("r/new", 80, True, 1)
    with mock.patch.object(dj, "load_rows", lambda path=None: data), mock.patch.object(dj, "load_admission", lambda: {}), \
            mock.patch.object(dj, "tracked_campaign_dirs", lambda: None):
        verdict, reason, details = dj.admit(schedule, big, "r/now", "android")
    got = details["anchors"][0]
    ok(verdict and (got["median"], got["engine_version"], got["reference_any_version"]["campaign"]) == (30, "b1", "r/old"),
       f"admission: records of a newer release beside the anchor's cell enter neither its median nor its reference "
       f"({got['median']}, {got['engine_version']}, {got['reference_any_version']}; {reason})")


def hold_estimate_cases(tmp, dj):
    """The hold's release estimate (scripts/hold_eta.py, docs/dashboard-recurring-job-v1.md §10): the
    keys go into an owned hold only, in one step, beside its own keys; the 2026-10-26 Galaxy S26
    sitting's log read line by line (scripts/testdata/hold-eta: the runner's lines it reads, with the
    gate lines today's runner adds, and the lengths of the logs before that day) gives a time within
    30 min of the real release once round 3/3 of the main matrix is over, and names the sessions after
    it; a running command lets the estimate read the log; a dry run says what the hold would read."""
    import hold_eta
    print("--- hold release estimate: written into an owned hold only, beside its keys; the 2026-10-26 "
          "S26 log read line by line; the job's poll while a command runs; the dry-run line")
    hdir = os.path.join(tmp, "eta-holds")
    os.makedirs(hdir)
    hold = os.path.join(hdir, ".device_hold")
    own = {"pid": os.getpid(), "script": "edge-llm-bench/scripts/dashboard_job.py", "device": "S26",
           "started": "2026-10-26 02:00:06"}
    with open(hold, "w") as fh:
        json.dump(own, fh)   # as device_hold.acquire writes it
    fields = {"expected_release": "2026-10-26 12:48", "release_basis": "npu: round 2/3 done, ~40m left",
              "release_updated": "2026-10-26 12:07:03"}
    wrote = hold_eta.note_hold(hold, os.getpid(), fields)
    text = open(hold).read()
    again = hold_eta.note_hold(hold, os.getpid(), dict(fields, expected_release="2026-10-26 12:50"))
    back = json.loads(open(hold).read())
    ok(wrote and again and "\n" not in text.strip() and list(json.loads(text)) == list(own) + list(fields)
       and back["expected_release"] == "2026-10-26 12:50" and len(back) == len(own) + len(fields)
       and sorted(os.listdir(hdir)) == [".device_hold"],
       f"note_hold: one line, the hold's own keys first and unchanged, the three keys replaced on a rewrite, "
       f"no temp file left ({text.strip()[:80]}...)")
    ok(dj.read_hold(hold) == back, "read_hold reads a hold with the estimate as the JSON it is")
    foreign = dict(own, pid=os.getppid())   # a live pid that is not this process
    with open(hold, "w") as fh:
        json.dump(foreign, fh)
    before = open(hold).read()
    dj.HOLD_KEEPER = None   # an earlier case's --hold-held-by stays in the module
    try:
        dj.check_holds({"hold": hold}, True)
        busy = False
    except dj.Busy:
        busy = True
    with open(hold, "w") as fh:
        json.dump(dict(foreign, **fields), fh)
    try:
        dj.check_holds({"hold": hold}, True)
        busy_eta = False
    except dj.Busy:
        busy_eta = True
    with open(hold, "w") as fh:
        fh.write(before)
    refused = hold_eta.note_hold(hold, os.getpid(), fields)
    gone = os.path.join(hdir, ".device_hold.gone")
    legacy = os.path.join(hdir, ".device_hold.legacy")
    open(legacy, "w").close()
    ok(busy and busy_eta and not refused and open(hold).read() == before
       and not hold_eta.note_hold(gone, os.getpid(), fields) and not os.path.exists(gone)
       and not hold_eta.note_hold(legacy, os.getpid(), fields) and open(legacy).read() == "",
       "note_hold: another pid's hold, a missing hold and a legacy empty hold are left as they are; "
       "check_holds reads another pid's hold as busy with the estimate keys or without")

    # the 2026-10-26 Galaxy S26 sitting, read line by line with the lengths of the logs before that day
    with open(os.path.join(HOLD_ETA_DATA, "history-s26-before-2026-10-26.json")) as fh:
        lengths = json.load(fh)
    schedule = {"anchors": "matrices/anchors.cells", "cells": "matrices/dashboard-text-v1.cells",
                "devices": {"s26": {"platform": "android", "expected_hours": 10.3, "extra_cells": [
                    {"cells": "matrices/dashboard-ortgenai-v1-android-ort.cells"},
                    {"cells": "matrices/dashboard-npu-v1-android-s26-short.cells", "tag": "npu"}]}}}
    rows, released = hold_eta.replay(os.path.join(HOLD_ETA_DATA, "2026-10-26-s26-job-log.txt"), "s26", schedule,
                                     lengths, cells_root=HOLD_ETA_DATA)

    def off_min(row):
        return (row[2] - released).total_seconds() / 60

    main_end = datetime.datetime(2026, 10, 26, 10, 22, 25)
    round3 = [r for r in rows if r[1].startswith("--- round 3/3") and r[0] < main_end][:1]
    plan_rows = [r for r in rows if r[1].startswith("gate plan: re-run 4 ")]
    ok(released == datetime.datetime(2026, 10, 26, 12, 47, 58) and len(round3) == 1 and len(plan_rows) == 1
       and abs(off_min(round3[0])) <= 30 and abs(off_min(plan_rows[0])) <= 30,
       f"10-26 S26: at the main matrix's round 3/3 (and its gate plan line) the time is within 30 min of the "
       f"release 12:47:58: {round3[0][2]:%H:%M} ({off_min(round3[0]):+.0f} min), {plan_rows[0][2]:%H:%M} "
       f"({off_min(plan_rows[0]):+.0f} min)" if round3 and plan_rows else "10-26 S26: no round 3/3 or gate plan row")
    aheads = [r for r in rows if r[1].startswith("gate ahead: ")]
    ok(len(aheads) == 4 and all(f"{i} gate re-run" in r[3] for i, r in enumerate(aheads, 1))
       and off_min(aheads[-1]) - off_min(aheads[0]) >= 30,
       "10-26 S26: each gate ahead line during round 3 adds its re-run to the time: "
       + ", ".join(f"{r[0]:%H:%M} {off_min(r):+.0f}" for r in aheads))
    pending = [r for r in rows if r[0] < datetime.datetime(2026, 10, 26, 10, 22, 25)]
    ok(pending and all(" ort ~" in r[3] and " npu ~" in r[3] for r in pending),
       "10-26 S26: until the main matrix exits, every basis names the ONNX Runtime and NPU sessions after it")
    tail = [r for r in rows if r[0] >= datetime.datetime(2026, 10, 26, 10, 22, 25)]
    ok(tail and all(abs(off_min(r)) <= 10 for r in tail),
       "10-26 S26: from the main matrix's exit on, the time is within 10 min of the release: "
       + ", ".join(f"{r[0]:%H:%M} {off_min(r):+.0f}" for r in tail[:6]))
    marks = [r for r in rows if r[1].startswith(("--- round", "gate plan", "[2026-10-26"))]
    ok(len(marks) >= 15 and len({r[2] for r in marks}) >= 10,
       f"10-26 S26: a time at each mark (runs, rounds, the gate), and it moves: {len(marks)} marks, "
       f"{len({r[2] for r in marks})} distinct times")

    # the job's poll: the estimate reads the log while a command runs and rewrites the hold (the log says
    # the times of now, as a live sitting's does: the poll reads the clock)
    log_path = os.path.join(tmp, "eta-job.log")
    t0 = datetime.datetime.now().replace(microsecond=0)
    with open(log_path, "w") as fh:
        fh.write(f"[{t0:%Y-%m-%d %H:%M:%S}] hold taken: x\n")
    with open(hold, "w") as fh:
        json.dump(own, fh)
    stages = hold_eta.plan_stages([("matrix", "matrices/anchors.cells", "anchor"),
                                   ("matrix", "matrices/dashboard-ortgenai-v1-android-ort.cells", "ort")],
                                  schedule["devices"]["s26"], "s26", lengths, root=HOLD_ETA_DATA)
    said = []
    note = hold_eta.HoldNote(hold, os.getpid(), hold_eta.Sitting(stages, lengths), log_path,
                             os.path.getsize(log_path), warn=said.append)
    first = note.update(now=t0, force=True)
    with open(log_path, "a") as fh:
        # the runner's line is written in two parts: the poll reads only whole lines
        fh.write(f"[{t0:%Y-%m-%d %H:%M:%S}] $ gtimeout --kill-after=60 2700 /x/bench matrix matrices/anchors.cells "
                 f"--platform android --campaign c-anchor   env: \n=== litert-lm/gpu litert-community/Qwen3-0.6B "
                 f"short-chat ({t0:%H:%M:%S})\nrun 1/3\nrun 2")
    calls = []
    real_update = note.update

    # the command ends when it was polled three times, not after a time: a busy host polls late
    polled = hold + ".polled-3-times"

    def counted(now=None, force=False):
        calls.append(1)
        out = real_update(now=now, force=force)
        if len(calls) == 3:
            open(polled, "w").close()
        return out
    note.update = counted
    real_poll = dj.WATCH_POLL_S
    dj.WATCH_POLL_S = 0.2
    try:
        rc = dj.run_logged([sys.executable, "-c",
                            "import os, sys, time\n"
                            "end = time.monotonic() + 120\n"
                            "while not os.path.exists(sys.argv[1]) and time.monotonic() < end:\n"
                            "    time.sleep(0.05)\n"
                            "sys.exit(3)", polled],
                           dict(os.environ), watch=note)
        if os.path.exists(polled):
            os.remove(polled)
    finally:
        dj.WATCH_POLL_S = real_poll
        note.update = real_update
    during = json.loads(open(hold).read())
    note.stop()
    os.remove(hold)
    after = note.update(now=t0 + datetime.timedelta(hours=1), force=True)
    at = datetime.datetime.strptime(during.get("expected_release", "2000-01-01 00:00"), hold_eta.RELEASE_FMT)
    ok(first is not None and rc == 3 and len(calls) >= 3
       and during.get("release_basis", "").startswith("anchor: 1 launch in, ~") and " ort ~" in during["release_basis"]
       and t0 + datetime.timedelta(minutes=15) <= at <= t0 + datetime.timedelta(minutes=60)
       and during["pid"] == os.getpid() and note.partial == b"run 2" and after is None
       and not os.path.exists(hold) and any(s.startswith("hold release estimate: ") for s in said),
       f"the job's poll: the command's exit code stands ({rc}), the estimate read the log {len(calls)} times while "
       f"it ran (a half-written line waits) and the hold says the anchor run is under way, ~{(at - t0).seconds // 60} "
       f"min to the release ({during.get('release_basis', '')[:60]}...); after stop() nothing is written, the "
       f"released hold is not made again")

    # the dry run says what the hold would read (the side-build case above: the extra file runs)
    real_pgrep = dj.pgrep
    dj.pgrep = lambda pattern: []
    try:
        state = os.path.join(tmp, "state")
        with open(os.path.join(state, "engines.txt"), "w") as fh:
            fh.write("/data/local/tmp/llmbench/engines/b11469-snapdragon/bin/llama-server\n")
        cells_dir = os.path.join(tmp, "cells")
        sched = {"anchors": "matrices/anchors.cells", "cells": os.path.join(cells_dir, "set-android-h1.cells")}
        dev = {"platform": "android", "display": "Fake S", "identifier": "FakeS", "serial": "FAKE-S",
               "cpu_mask": "", "hold": os.path.join(tmp, "hold_s"), "storage_gb_full": 1, "timeout_hours": 3,
               "expected_hours": 2,
               "extra_cells": [{"cells": os.path.join(cells_dir, "side-android-s26-short.cells"), "tag": "npu"}]}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code, _, _, _ = dj.attempt(sched, "s26", dev, 1, argparse.Namespace(suffix=None, dry_run=True, cells=None))
        line = next((ln for ln in buf.getvalue().splitlines() if "the hold would read expected_release " in ln), "")
    finally:
        dj.pgrep = real_pgrep
    ok(code == dj.EXIT_OK and line.endswith("[dry-run]") and "anchor ~" in line and "set ~" in line and "npu ~" in line,
       f"a dry-run sitting logs what its hold would read, every run counted: {line.strip()[:160]}")


def rung_coverage_cases(tmp, dj, now):
    """Content-based rung coverage, including sessions from before the snapshot field."""
    root = Path(tmp) / "rung-coverage"
    root.mkdir()
    r1, r2 = "matrices/rungs/m-b-1.cells", "matrices/rungs/m-b-2.cells"
    renamed = "matrices/rungs/m-b-renamed.cells"
    x = "mac llama.cpp m/A short-chat cooldown=30 runs=4"
    y = "mac llama.cpp m/B short-chat"
    anchor = "mac mlx-swift m/anchor short-chat anchor=1"
    skipped = ["mac llama.cpp m/skip short-chat exclude=why",
               "mac llama.cpp m/manual short-chat manual=1",
               "mac llama.cpp m/side short-chat beside=b13368"]
    parts = [{"tag": "b", "cells": "matrices/b.cells", "rungs": [r1, r2]},
             {"tag": "a", "cells": "matrices/a.cells"}]
    whole = "matrices/whole.cells"
    c1, c2 = "results/raw/old-dashboard-v1-m-b-1-mac", "results/raw/old-dashboard-v1-m-b-2-mac"
    sessions = [(now - datetime.timedelta(minutes=40), c2), (now - datetime.timedelta(minutes=50), c1)]

    def matrix(path, *rows):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("\n".join(rows) + "\n")

    with mock.patch.object(dj, "ROOT", str(root)):
        matrix(r1, anchor, x, *skipped)
        matrix(r2, anchor, y)
        for camp, path in ((c1, r1), (c2, r2)):
            (root / camp).mkdir(parents=True)
            dj.write_session(camp, {"cells": path, "admitted": True, "runner_exit": 0,
                                    "cells_expected": 2, "cells_with_records": 2})
        names = dj.load_session_cells()
        one = dj.part_sessions(parts, sessions[1:], names, whole)
        both = dj.part_sessions(parts, sessions, names, whole)
        ok(one == {"b": [], "a": []} and both == {"b": [sessions[1]], "a": []},
           "rungs: legacy sessions cover by filename without Git history, at the oldest covering session's time")
        matrix(r1, anchor, x, y)
        ok(dj.part_sessions(parts, sessions, names, whole) == both,
           "rungs: legacy filename coverage is independent of the current payload")

        # The row set is unchanged under a rename, option reordering, and skipped-row edits.
        matrix(renamed, "# moved", anchor, "mac llama.cpp m/A short-chat runs=4 cooldown=30")
        (root / r1).unlink()
        parts[0]["rungs"] = [renamed, r2]
        ok(dj.part_sessions(parts, sessions, names, whole) == {"b": [], "a": []},
           "rungs: legacy sessions do not cover a new filename, even if the rows match")

        # New sessions record their rows even when they are not yet committed.
        c3 = "results/raw/new-dashboard-v1-m-b-mac"
        (root / c3).mkdir()
        dj.write_session(c3, {"cells": renamed, "admitted": True, "runner_exit": 0,
                                "cells_expected": 2, "cells_with_records": 2,
                                "rung_rows": sorted(dj.read_rung_rows(renamed))})
        newest = [(now - datetime.timedelta(minutes=20), c3), sessions[0]]
        names = dj.load_session_cells()
        matrix(renamed, anchor, x, y)
        ok(dj.part_sessions(parts, newest, names, whole) == {"b": [], "a": []},
           "rungs: a new snapshot also rejects a regroup with additional rows")
        matrix(renamed, anchor, x)
        ok(dj.part_sessions(parts, newest, names, whole) == {"b": [sessions[0]], "a": []},
           "rungs: a new uncommitted snapshot supplies coverage with the legacy second rung")
        final_name = "matrices/rungs/m-b-final.cells"
        (root / renamed).rename(root / final_name)
        parts[0]["rungs"] = [final_name, r2]
        ok(dj.part_sessions(parts, newest, names, whole) == {"b": [sessions[0]], "a": []},
           "rungs: a new snapshot follows a rename")
        matrix(final_name, anchor, x.replace("cooldown=30", "cooldown=60"))
        ok(dj.part_sessions(parts, newest, names, whole) == {"b": [], "a": []},
           "rungs: a changed row option requires a new measurement")

        # A single earlier session can cover a smaller regrouped rung, but
        # a partial session cannot certify coverage just by listing its planned rows.
        matrix(final_name, anchor, x)
        snapshot = dj.read_session_json(c3)
        snapshot["rung_rows"].append(y)
        snapshot["cells_expected"] = snapshot["cells_with_records"] = 3
        dj.write_session(c3, snapshot)
        ok(dj.part_sessions(parts, newest, names, whole) == {"b": [newest[0]], "a": []},
           "rungs: one earlier session can cover both smaller rungs")
        snapshot["cells_with_records"] = 2
        dj.write_session(c3, snapshot)
        ok(dj.part_sessions(parts, newest, names, whole) == {"b": [], "a": []},
           "rungs: a partial session does not certify the planned rows")


def old_program_cases(tmp, dj, now):
    """A row that the Mac's program does not know: its part is done with the other rows' numbers, night after night, until a program
    is here that knows the option."""
    root = Path(tmp) / "old-program"
    rung, whole = "matrices/rungs/m-k-1.cells", "matrices/n.cells"
    anchor, x = "mac mlx-swift m/anchor short-chat anchor=1", "mac llama.cpp m/A native-benchmark-1024x256 runs=4"
    text = "mac litert-lm m/B native-benchmark-1024x256 runs=4 native-prompt=text"
    parts = [{"tag": "k", "cells": "matrices/k.cells", "rungs": [rung]}, {"tag": "n", "cells": whole}]
    schedule = {"anchors": "matrices/anchors.cells", "cells": "matrices/whole.cells"}
    dev = {"platform": "mac", "display": "Fake Mac", "identifier": "FakeM", "parts": parts}
    program = root / ".build/dd-mac/Build/Products/Release/yardstick"
    program.parent.mkdir(parents=True)
    (root / rung).parent.mkdir(parents=True)
    for path in (rung, whole):
        (root / path).write_text("\n".join((anchor, x, text)) + "\n")
    records, sessions = [], []

    def night(n, cells):
        """The runs of one list -> their SESSION.json; the program here decides whether the text row runs."""
        def run_matrix(cells_file, platform, camp, *args, **kwargs):
            rel = dj.campaign_rel(camp, platform)
            (root / rel).mkdir(parents=True)
            ran = [("mlx-swift", "m/anchor", "short-chat", ""), ("llama.cpp", "m/A", "native-benchmark-1024x256", "")]
            if cells_file == cells and b"--native-prompt" in program.read_bytes():
                ran.append(("litert-lm", "m/B", "native-benchmark-1024x256", "r4+text-prompt"))
            elif cells_file == cells:
                (root / rel / "SKIPPED.txt").write_text("SKIPPED litert-lm m/B native-benchmark-1024x256 native-prompt=text "
                                                        "reason=program-without-native-prompt (update yardstick)\n")
            records.extend(dict(campaign=rel, device="FakeM", runtime=r, model_id=m, task=t, harness_stamp=stamp, decode_tps="9",
                                source=re.sub(r"[/.]", "_", f"{r}_{m}_{t}") + "_prompt-text" * bool(stamp) + ".jsonl") for r, m, t, stamp in ran)
            return 0
        with mock.patch.object(dj, "run_matrix", side_effect=run_matrix), contextlib.redirect_stdout(io.StringIO()):
            _, _, last, _ = dj.attempt(schedule, "m", dev, 1, argparse.Namespace(suffix=f"{n}-{Path(cells).stem}", dry_run=False, cells=cells))
        sessions.insert(0, (now + datetime.timedelta(days=n), last))
        return dj.read_session_json(last)

    def pending():
        return dj.parts_pending(parts, dj.part_sessions(parts, sessions, dj.load_session_cells(), schedule["cells"]), now)

    with mock.patch.object(dj, "ROOT", str(root)), mock.patch.object(dj, "HOLD_KEEPER", None), \
            mock.patch.dict(os.environ), mock.patch.dict(dj.PREFLIGHT, {"mac": lambda *a: {}}), \
            mock.patch.object(dj, "hold_acquire", return_value=None), \
            mock.patch.object(dj, "hold_release"), mock.patch.object(dj, "quiet_lock_take", return_value=None), \
            mock.patch.object(dj, "quiet_lock_release"), mock.patch.object(dj, "release_estimate", return_value=None), \
            mock.patch.object(dj, "admit", return_value=(True, "ok", {})), \
            mock.patch.object(dj, "sh", return_value=(0, "")), \
            mock.patch.object(dj, "load_rows", side_effect=lambda: records):
        os.environ.pop("YS_BIN", None)
        os.environ.pop("DD_MAC", None)
        program.write_bytes(b"an old program")
        ok(pending() == ["k", "n"], "old program: both parts are due before the first night")
        docs = [night(0, rung), night(0, whole)]
        ok(all([(d["row"], d["why"]) for d in doc.get("not_run") or []] == [(text, "program-too-old")]
               and (doc["cells_expected"], doc["cells_with_records"]) == (3, 2) for doc in docs),
           "old program: SESSION.json names the row and why it did not run")
        ok(pending() == [], "old program: the other rows were measured, so neither part comes again the next night")
        program.write_bytes(b"another old program")
        ok(pending() == [], "old program: nor with another program that does not know the option")
        program.write_bytes(b"a new program\0--native-prompt\0")
        ok(pending() == ["n"], "old program: once the program knows the option the part without rungs is due again; a rung is left to once_more.py")
        docs = [night(1, rung), night(1, whole)]
        ok(not any(doc.get("not_run") for doc in docs) and pending() == [], "old program: the new program measures the row, and the parts are done")
        ok(night_lacks(dj, docs[0], anchor), "old program: a set of runs that lost another row still covers no rung")


def newer_program_firing_case(tmp, dj):
    """The week of the committed schedule's Mac, all of it measured, the rows that ask for a text left out by an old program in every rung;
    then a newer program: what the Mac's own firing puts into the timing queue."""
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        schedule = json.load(fh)
    dev = {k: v for k, v in schedule["devices"]["m4max"].items() if k != "release_sitting"}
    schedule = {**schedule, "devices": {"m4max": dev}}
    now = datetime.datetime(2099, 1, 7, 2, 0).astimezone()      # a Wednesday
    docs, records, too_old = {}, [], []
    for part in dj.device_parts(dev):
        for f in part.get("rungs") or [part["cells"]]:
            camp = f"results/raw/2099-01-06-dashboard-v1-m4max-{Path(f).stem.removeprefix('m4max-')}-mac"
            rows = sorted(dj.measured_mac_rows(os.path.join(ROOT, f)))
            old = [r for r in rows if part.get("rungs") and "native-prompt=text" in r]
            too_old += [(part["tag"], camp)] * bool(old)
            docs[camp] = {"platform": "mac", "cells": f, "admitted": True, "verdict": "PASS", "runner_exit": 0, "cells_expected": len(rows),
                          "cells_with_records": len(rows) - len(old), "not_run": [dj.not_run.entry(r, "c", dj.not_run.TOO_OLD, "x") for r in old],
                          **({"rung_rows": [r for r in rows if r not in old]} if part.get("rungs") else {})}
            records.append({"campaign": camp, "platform": "mac", "device": dev["identifier"], "timestamp": "2099-01-06T09:00:00+00:00"})
    folder = Path(tmp) / "newer-program-queue"
    folder.mkdir()
    (folder / "band_queue.py").write_text("")
    program = folder / "yardstick"

    def firing():
        """(the open parts, what the firing says of the timing queue)"""
        def tool(cmd, **_):
            return argparse.Namespace(returncode=0, stdout="[]" if "--json" in cmd else "running: none\n", stderr="")
        with mock.patch.object(dj, "read_session_json", lambda camp: docs.get(camp, {})), mock.patch.object(dj, "quiet_tools_dir", lambda: str(folder)), \
                mock.patch.dict(os.environ, {"YS_BIN": str(program)}), mock.patch.object(dj.gone_runs, "nowhere", lambda *_: set()):
            _, _, report = dj.resolve_device(schedule, "auto", now=now, rows=records, admitted={camp: True for camp in docs}, retakes={}, skip=(),
                                             session_cells={camp: d["cells"] for camp, d in docs.items()}, session_gate={}, only="m4max")
            with mock.patch.object(dj.subprocess, "run", tool):
                return report[0].get("todo", []), dj.queue_sittings(schedule, report, True)
    for name, text in (("an old program", b"\0--task\0"), ("a newer program", b"\0--task\0--native-prompt\0")):
        program.write_bytes(text)
        got = firing()
        ok(too_old and got == ([], {}), f"newer program: with {name} the firing enters no part for a rung that lacks its text rows alone ({got})")
    tag, camp = too_old[0]
    again = camp.replace("2099-01-06", "2099-01-07")
    docs[again] = {**docs[camp], "not_run": []}
    records.append({**records[0], "campaign": again, "timestamp": "2099-01-07T00:30:00+00:00"})
    got = firing()
    ok(got == ([], {}), f"newer program: nor after the one more try gave no number ({got})")
    del docs[again], records[-1]
    docs[camp]["cells_with_records"] -= 1
    got = firing()
    ok(got[0] == [tag] and "would enter the timing queue" in got[1].get("m4max", ""), f"newer program: a rung that lacks another row too opens its part as before ({got})")


def night_lacks(dj, doc, anchor):
    """Whether the runs of a rung with one row skipped for the program and one without a word count for nothing."""
    entry = dj.not_run.entry("mac litert-lm m/B native-benchmark-1024x256 native-prompt=text", "c", dj.not_run.TOO_OLD, "x")
    return dj.rung_session_rows({**doc, "cells_expected": 3, "cells_with_records": 1, "not_run": [entry]}) == set()


def rung_sitting_cases(tmp, dj, now):
    """The actual sitting writes measured canonical rows, even if the rung is incomplete or removed."""
    root = Path(tmp) / "rung-sitting"
    rung = "matrices/rungs/m-k-1.cells"
    path = root / rung
    path.parent.mkdir(parents=True)
    anchor = "mac mlx-swift m/anchor short-chat anchor=1"
    x = "mac llama.cpp m/A long-context-1024-gen256 context-tokens=2048 runs=4"
    y = x.replace("2048", "4096")
    # In the same arm/model/task, only the context allocation differs.
    parts = [{"tag": "k", "cells": "matrices/k.cells", "rungs": [rung]}]
    schedule = {"anchors": "matrices/anchors.cells", "cells": "matrices/whole.cells"}
    dev = {"platform": "mac", "display": "Fake Mac", "identifier": "FakeM", "parts": parts}
    records = []

    def sit(suffix, full=False, remove=False):
        # Reorder options in the input to verify the saved identity is canonical.
        path.write_text("\n".join((anchor, x.replace("context-tokens=2048 runs=4", "runs=4 context-tokens=2048"), y)) + "\n")
        records.clear()

        def run_matrix(cells, platform, camp, *args, **kwargs):
            rel = dj.campaign_rel(camp, platform)
            (root / rel).mkdir(parents=True)
            if cells == rung:
                records.extend([
                    dict(campaign=rel, device="FakeM", runtime="mlx-swift", model_id="m/anchor",
                         task="short-chat", source="mlx-swift_m_anchor_short-chat.jsonl"),
                    dict(campaign=rel, device="FakeM", runtime="llama.cpp", model_id="m/A",
                         task="long-context-1024-gen256", source="llama_cpp_m_A_long-context-1024-gen256_ctx2048.jsonl"),
                ])
                if full:
                    records.append(dict(records[-1], source=records[-1]["source"].replace("2048", "4096")))
                if remove:
                    path.unlink()
            return 0

        args = argparse.Namespace(suffix=suffix, dry_run=False, cells=rung)
        buf = io.StringIO()
        with mock.patch.object(dj, "run_matrix", side_effect=run_matrix), contextlib.redirect_stdout(buf):
            code, _, last, dirs = dj.attempt(schedule, "m", dev, 1, args)
        doc = dj.read_session_json(last)
        covered = dj.part_sessions(parts, [(now, last)], dj.load_session_cells(), schedule["cells"])
        return code, last in dirs, doc, covered, buf.getvalue()

    with mock.patch.object(dj, "ROOT", str(root)), mock.patch.object(dj, "HOLD_KEEPER", None), \
            mock.patch.dict(dj.PREFLIGHT, {"mac": lambda *a: {}}), \
            mock.patch.object(dj, "hold_acquire", return_value=None), \
            mock.patch.object(dj, "hold_release"), mock.patch.object(dj, "quiet_lock_take", return_value=None), \
            mock.patch.object(dj, "quiet_lock_release"), mock.patch.object(dj, "release_estimate", return_value=None), \
            mock.patch.object(dj, "admit", return_value=(True, "ok", {})), \
            mock.patch.object(dj, "sh", return_value=(0, "")), \
            mock.patch.object(dj, "load_rows", side_effect=lambda: records):
        code, written, doc, covered, _ = sit("partial")
        ok(code == dj.EXIT_OK and written and doc.get("cells_expected") == 3
           and doc.get("cells_with_records") == 2 and doc.get("rung_rows") == [x] and covered == {"k": []},
           "rungs: one of two context allocations measured, only that payload row saved, rung stays pending")
        code, written, doc, covered, _ = sit("full", full=True)
        ok(code == dj.EXIT_OK and written and doc.get("cells_expected") == 3
           and doc.get("cells_with_records") == 3 and doc.get("rung_rows") == [x, y] and covered["k"],
           "rungs: both context allocations measured, both canonical rows saved, rung covered")
        code, written, doc, covered, log = sit("removed", full=True, remove=True)
        ok(code == dj.EXIT_OK and written and doc.get("rung_rows") == [] and covered == {"k": []}
           and "no rung_rows recorded" in log and rung in log,
           "rungs: removed during measurement, SESSION.json still written with empty snapshot and log")

        stock = "mac core-ai core-ai/qwen3-0.6b-stock-ctx2048 native-benchmark-1024x256 backend=ane context-tokens=2048"
        own = "mac core-ai core-ai/qwen3-0.6b-gpu native-benchmark-1024x256"
        path.write_text("\n".join((stock, own)) + "\n")
        cells = dj.mac_rung_cells(rung)
        records[:] = [dict(campaign="native", device="FakeM", task="native-benchmark-1024x256",
                           runtime="core-ai-ane", model_id="core-ai/qwen3-0.6b-stock-ctx2048",
                           source="app-path-native/native_core-ai_core-ai_qwen3-0_6b-stock-ctx2048_native-benchmark-1024x256_ane_ctx2048_1.json"),
                      dict(campaign="native", device="FakeM", task="native-benchmark-1024x256",
                           runtime="core-ai", model_id="core-ai/qwen3-0.6b-gpu",
                           source="app-path-import/core-ai_core-ai_qwen3-0.6b-gpu_native-benchmark-1024x256_trial1.json")]
        ok(dj.mac_rung_records("native", cells, "FakeM") == {stock, own},
           "rungs: stock and external Core AI native imports match their canonical capture rows")

        path.write_text("\n".join((x, x.replace("runs=4", "runs=3"))) + "\n")
        records[:] = [dict(campaign="ambiguous", device="FakeM", runtime="llama.cpp", model_id="m/A",
                           task="long-context-1024-gen256", source="llama_cpp_m_A_long-context-1024-gen256_ctx2048.jsonl")]
        ok(not dj.mac_rung_records("ambiguous", dj.mac_rung_cells(rung), "FakeM"),
           "rungs: a shared capture cannot certify distinct runs= options")


@contextlib.contextmanager
def comparison_host(dj, root, run_matrix, load_rows):
    """dashboard_job in a stand-in repository with a stand-in phone: `run_matrix` is its runner."""
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.dict(dj.PREFLIGHT, {"iphone": lambda *a: {}, "android": lambda *a: {}}))
        for name, value in {"ROOT": str(root), "HOLD_KEEPER": None, "hold_acquire": lambda *a, **kw: None,
                            "hold_release": lambda *a: None, "phone_gate_env": lambda *a, **kw: {},
                            "release_estimate": lambda *a: None, "load_admission": lambda *a: {},
                            "android_free_gb": lambda *a: 99.0, "android_push_need_gb": lambda *a: (0.0, []),
                            "tracked_campaign_dirs": lambda *a: None, "sh": lambda *a, **kw: (0, ""),
                            "load_rows": load_rows, "run_matrix": run_matrix}.items():
            stack.enter_context(mock.patch.object(dj, name, value))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        yield


def unknown_flag_cases(tmp, dj):
    """Records with a flag scripts/run_flags.py does not know, through the real summary builder: each costs its own
    run, the sitting is admitted on its good runs and goes on to the post, and the ledger's reason names it."""
    print("--- a run flag no reader knows: its own runs are lost, the sitting is not")
    root = Path(tmp) / "unknown-flag"
    summary = root / "results/summary"
    (root / "matrices").mkdir(parents=True)
    anchor = "android llama.cpp m/anchor short-chat anchor=1 runs=3 file=a.gguf"
    (root / "matrices/anchors.cells").write_text(anchor + "\n")
    cells = root / "matrices/set.cells"
    cells.write_text(f"{anchor}\nandroid llama.cpp m/A short-chat runs=3 file=a.gguf\n")
    schedule = {"anchors": "matrices/anchors.cells", "cells": "matrices/set.cells"}
    dev = {"platform": "android", "display": "Galaxy S26", "identifier": "SM-S942Q", "serial": "FAKE", "prune": False}
    real_rows, started = dj.load_rows, []

    def attempt(suffix, melted):
        """A sitting whose runs melted(is the anchor phase, model, run) carry the flag."""
        def run_matrix(cells_file, platform, camp, *args, **kwargs):
            out = root / dj.campaign_rel(camp, platform) / "app-path-android"
            out.mkdir(parents=True)
            started.append(camp)
            for line in (root / cells_file).read_text().splitlines():
                model = line.split()[2]
                for run in range(3):
                    flags = ["engine-melted"] if melted(camp.endswith("-anchor"), model, run) else []
                    (out / f"{model[2:]}-{run}.json").write_text(json.dumps(
                        {"id": f"{camp}-{model}-{run}", "runtime": "llama.cpp", "engineVersion": "b1", "task": "short-chat",
                         "timestamp": f"2026-12-23T06:{len(started):02d}:0{run}Z", "model": {"id": model},
                         "device": {"systemName": "Android", "modelIdentifier": "SM-S942Q"},
                         "conditions": {"protocolFlags": flags},
                         "metrics": {"decodeTokensPerSecond": 50 + run, "coldRun": True,
                                     "initialThermalState": "nominal"}}))
            with mock.patch.object(dj.build_summary, "ROOT", str(root)):
                dj.build_summary.build_device(out_dir=str(summary))
            return 0

        with comparison_host(dj, root, run_matrix, lambda: real_rows(str(summary / "device-runs.csv"))):
            code, reason, _, dirs = dj.attempt(schedule, "s26", dev, 1, argparse.Namespace(
                suffix=suffix, dry_run=False, cells="matrices/set.cells"))
            return code, reason, dirs, [dj.read_session_json(d) for d in dirs]

    named = "; run flag 'engine-melted' is not in TABLE of scripts/run_flags.py, so no number counts its run: say there "
    code, reason, dirs, docs = attempt("one", lambda anchor_phase, model, run: not anchor_phase and run == 1)
    ok(code == dj.EXIT_OK and len(dirs) == 2 and [d["admitted"] for d in docs] == [True, True]
       and docs[1]["anchor"]["anchors"][0]["n"] == 2 and docs[1]["cells_with_records"] == 2,
       f"one run of each payload cell with the flag: both dirs admitted, the anchor on its other 2 runs ({code}, {reason})")
    ok(reason.startswith("ok" + named) and reason.endswith("/app-path-android/A-1.json and 1 more)")
       and reason[3:].strip() == docs[1]["anchor"]["unknown_flags"][0] and "unknown_flags" not in docs[0]["anchor"],
       f"the ledger's reason and SESSION.json name the flag and the record ({reason})")
    code, reason, dirs, docs = attempt("next", lambda *run: False)
    ref = docs[0]["anchor"]["anchors"][0]["reference"]
    ok(code == dj.EXIT_OK and reason == "ok" and (ref["campaign"].endswith("-s26-one-android"), ref["n"]) == (True, 2),
       f"the next sitting goes on, its reference is the good runs of the one before ({code}, {reason})")
    code, reason, dirs, docs = attempt("all", lambda anchor_phase, model, run: run > 0)
    ok(code == dj.EXIT_ABORTED and len(dirs) == 1 and reason.startswith("anchor-short" + named)
       and dirs[0] in reason and docs[0]["reason"] == reason,
       f"an anchor the flag leaves short: not admitted, and the reason is the flag, not only anchor-short ({reason})")


def comparison_twice_case(tmp, dj):
    """The printed queue command run twice on one day: the first sitting timed out (its llama.cpp cell at 51 tok/s),
    the phone is slower at the second (31 tok/s). The second is refused, so no table holds both."""
    print("--- a comparison's command run twice: the second sitting is refused")
    import compare
    root = Path(tmp) / "comparison-twice"
    (root / "matrices").mkdir(parents=True)
    anchor, task = "ios mlx-swift m/anchor short-chat anchor=1 runs=3", "native-benchmark-1024x256"
    (root / "matrices/anchors.cells").write_text(anchor + "\n")
    home = Path(tmp) / "comparison-twice-home"
    plan = home / "plan"
    plan.mkdir(parents=True)
    cells, manifest = plan / "compare.cells", plan / "compare.json"
    cells.write_text(f"{anchor}\nios llama.cpp m/A {task} runs=3\nios litert-lm m/A {task} runs=3\n")
    manifest.write_text(json.dumps({"base": "m/A", "set": "w8", "device": "phone", "platform": "ios", "files": [],
                                    "requested_cells": [["llama.cpp", "m/A", task], ["litert-lm", "m/A", task]]}))
    schedule = {"anchors": "matrices/anchors.cells", "cells": "matrices/none.cells"}
    dev = {"platform": "iphone", "display": "Fake iPhone", "identifier": "iPhone0,0", "udid": "FAKE", "app": "x.y"}
    launches = []

    def run_matrix(cells_file, platform, camp, *args, **kwargs):
        launches.append(camp)
        out = root / dj.campaign_rel(camp, platform) / "device-jsonl"
        out.mkdir(parents=True, exist_ok=True)
        for line in (root / cells_file).read_text().splitlines():
            _, runtime, model, line_task, *_ = line.split()
            if sitting == 1 and runtime == "litert-lm":
                return 124
            speed = 30 if sitting == 2 and runtime == "llama.cpp" else 50
            for run in range(3):
                (out / f"{sitting}-{runtime}-{run}.json").write_text(json.dumps(
                    {"id": f"{sitting}-{camp}-{runtime}-{run}", "runtime": runtime, "engineVersion": "v1",
                     "task": line_task, "timestamp": f"2026-12-23T0{sitting}:00:0{run}Z", "model": {"id": model},
                     "outputSample": "On-device AI keeps the phone's data private and works offline.",
                     "device": {"systemName": "iOS", "modelIdentifier": "iPhone0,0"},
                     "metrics": {"decodeTokensPerSecond": speed + (run > 0), "promptTokensPerSecond": 500,
                                 "promptTokenCount": 1024, "generatedTokenCount": 256,
                                 "coldRun": run == 0, "initialThermalState": "nominal"}}))
        return 0

    args = argparse.Namespace(suffix="compare-a", dry_run=False, cells=str(cells), comparison=str(manifest))
    refused, codes, dirs = [], [], []
    with mock.patch.dict(os.environ, {"HOME": str(home)}):
        for sitting in (1, 2):
            with comparison_host(dj, root, run_matrix, lambda: []):
                try:
                    code, _, _, dirs = dj.attempt(schedule, "phone", dev, 1, args)
                    codes.append(code)
                except dj.ConfigError as e:
                    refused.append(str(e))
    session = json.loads((root / dirs[-1] / "SESSION.json").read_text())
    table = io.StringIO()
    with contextlib.redirect_stdout(table):
        try:
            result = compare.report_campaign(root / dirs[-1])
        except ValueError as e:
            result = str(e)
    row = next((line for line in table.getvalue().splitlines() if line.startswith("| llama.cpp")), "")
    ok(codes == [dj.EXIT_TIMEOUT] and len(launches) == 2 and len(refused) == 1
       and refused[0].endswith("-anchor-ios: cannot resume a comparison with existing records; start a new campaign"),
       f"comparison twice: the second sitting is refused before a launch ({codes}, {len(launches)} runs, {refused})")
    ok("| 51.00 | 2 |" in row and "incomplete comparison cells: litert-lm m/A" in str(result)
       and "Sitting verdict: TIMEOUT" in table.getvalue(),
       f"comparison twice: the report reads the first sitting alone and is incomplete ({row}; {result})")
    ok(session["cells"] == f"{dirs[-1]}/list.cells"
       and dj.list_copy.rows_of(root / session["cells"]) == dj.list_copy.rows_of(cells),
       f"comparison: SESSION.json names the plan's list by the copy beside the records ({session['cells']})")


def comparison_sitting_cases(tmp, dj):
    """A sitting with --comparison (scripts/compare.py on a phone): compare.json is in each campaign dir before
    its first record, so the real summary builder leaves both dirs out, and the sitting is still admitted and
    counted from its own records."""
    print("--- a comparison's sitting: left out of the public summary, admitted on its own records")
    root = Path(tmp) / "comparison-sitting"
    raw, summary = root / "results/raw", root / "results/summary"
    (root / "matrices").mkdir(parents=True)
    anchor = "ios mlx-swift m/anchor short-chat anchor=1 runs=3"
    (root / "matrices/anchors.cells").write_text(anchor + "\n")
    cells = root / "plan/compare.cells"
    cells.parent.mkdir()
    cells.write_text(f"{anchor}\nios llama.cpp m/A long-context-1024-gen256 runs=3\n")
    manifest = root / "plan/compare.json"
    manifest.write_text(json.dumps({"base": "m/A", "platform": "ios"}))
    schedule = {"anchors": "matrices/anchors.cells", "cells": "matrices/none.cells"}
    dev = {"platform": "iphone", "display": "Fake iPhone", "identifier": "iPhone0,0", "udid": "FAKE", "app": "x.y"}
    marked, real_rows = [], dj.load_rows

    def run_matrix(cells_file, platform, camp, *args, **kwargs):
        out = root / dj.campaign_rel(camp, platform)
        marked.append((out / "compare.json").is_file())
        (out / "device-jsonl").mkdir(parents=True)
        for line in (root / cells_file).read_text().splitlines():
            _, runtime, model, task, *_ = line.split()
            for run in range(3):
                (out / "device-jsonl" / f"{runtime}-{run}.json").write_text(json.dumps(
                    {"id": f"{camp}-{runtime}-{run}", "runtime": runtime, "engineVersion": "v1", "task": task,
                     "model": {"id": model}, "device": {"systemName": "iOS", "modelIdentifier": "iPhone0,0"},
                     "metrics": {"decodeTokensPerSecond": 50 + run, "promptTokensPerSecond": 500,
                                 "coldRun": run == 0, "initialThermalState": "nominal"}}))
        dj.build_summary.build_device(raw_dirs=[str(raw)], out_dir=str(summary))
        return 0

    with comparison_host(dj, root, run_matrix, lambda: real_rows(str(summary / "device-runs.csv"))):
        args = argparse.Namespace(suffix="compare-a", dry_run=False, cells=str(cells), comparison=str(manifest))
        code, _, _, dirs = dj.attempt(schedule, "phone", dev, 1, args)
        docs = [dj.read_session_json(d) for d in dirs]
    public = real_rows(str(summary / "device-runs.csv"))
    ok(marked == [True, True] and len(dirs) == 2 and public == []
       and all((root / d / "compare.json").read_text() == manifest.read_text() for d in dirs),
       f"comparison: compare.json in both dirs before their first record, no row in the public summary "
       f"({marked}, {len(public)} rows)")
    ok(code == dj.EXIT_OK and [d.get("admitted") for d in docs] == [True, True]
       and (docs[1].get("cells_expected"), docs[1].get("cells_with_records")) == (2, 2)
       and docs[1]["anchor"]["anchors"][0]["reference"]["campaign"] == dirs[0],
       f"comparison: both dirs admitted on their own records, 2 of 2 cells counted "
       f"({code}, {[d.get('reason') for d in docs]})")
    for d in dirs:
        (root / d / "compare.json").unlink()
    _, count = dj.build_summary.build_device(raw_dirs=[str(raw)], out_dir=str(summary))
    ok(count == 9, f"comparison: the same dirs without compare.json would enter the public summary ({count} rows)")


def own_records_cases(tmp, dj):
    """A phone's sitting is judged, and its week read, from the records themselves (§14): the summary is rebuilt only once
    the phone is given back, and a firing that ends before that leaves a summary without the sitting."""
    print("--- a sitting the summary does not hold yet: judged and counted by its own records")
    root = Path(tmp) / "own-records"
    raw, summary = root / "results/raw", root / "results/summary"
    (root / "matrices").mkdir(parents=True)
    summary.mkdir(parents=True)
    anchor = "ios mlx-swift m/anchor short-chat anchor=1 runs=3"
    (root / "matrices/anchors.cells").write_text(anchor + "\n")
    (root / "matrices/set.cells").write_text(f"{anchor}\nios llama.cpp m/A long-context-1024-gen256 runs=3\n")
    schedule = {"anchors": "matrices/anchors.cells", "cells": "matrices/set.cells"}
    dev = {"platform": "iphone", "display": "Fake iPhone", "identifier": "iPhone0,0", "udid": "FAKE", "app": "x.y"}
    seen, real_rows = [], dj.load_rows

    def records(out, camp, cells, runs):
        (out / "device-jsonl").mkdir(parents=True, exist_ok=True)
        for line in (root / cells).read_text().splitlines():
            _, runtime, model, task, *_ = line.split()
            for run in runs:
                (out / "device-jsonl" / f"{runtime}-{run}.json").write_text(json.dumps(
                    {"id": f"{camp}-{runtime}-{run}", "runtime": runtime, "engineVersion": "v1", "task": task,
                     "timestamp": f"{datetime.date.today():%Y-%m-%d}T00:00:0{run}Z", "model": {"id": model},
                     "device": {"systemName": "iOS", "modelIdentifier": "iPhone0,0"},
                     "metrics": {"decodeTokensPerSecond": 50 + run, "promptTokensPerSecond": 500,
                                 "coldRun": run == 0, "initialThermalState": "nominal"}}))

    def run_matrix(cells_file, platform, camp, env, *args, **kwargs):
        seen.append(env.get(dj.SUMMARY_LATER))
        out = root / dj.campaign_rel(camp, platform)
        records(out, camp, cells_file, range(2))
        if cells_file != schedule["anchors"]:
            # another phone's sitting rebuilds the summary while this one is half through
            dj.build_summary.build_device(out_dir=str(summary))
        records(out, camp, cells_file, range(3))
        return 0

    def summary_rows():
        with open(csv_path, encoding="utf-8") as fh:
            return list(dj.csv.DictReader(fh))

    csv_path = summary / "device-runs.csv"
    csv_path.write_text(",".join(dj.build_summary.DEVICE_FIELDS) + "\n")
    with (comparison_host(dj, root, run_matrix, real_rows), mock.patch.object(dj, "SUMMARY_CSV", str(csv_path)),
          mock.patch.object(dj.build_summary, "ROOT", str(root))):
        args = argparse.Namespace(suffix=None, dry_run=False, cells=None)
        code, _, _, dirs = dj.attempt(schedule, "phone", dev, 1, args)
        docs = [dj.read_session_json(d) for d in dirs]
        os.utime(csv_path, (time.time() - 60, time.time() - 60))    # a second or more before the session's end
        rows = dj.load_rows()
        summarized = summary_rows()
        old = raw / f"{datetime.date.today() - datetime.timedelta(days=30):%Y-%m-%d}-dashboard-v1-phone-ios"
        shutil.copytree(root / dirs[1], old)
        beside = raw / f"{datetime.date.today():%Y-%m-%d}-dashboard-v1-phone-compare-ios"
        shutil.copytree(root / dirs[1], beside)
        (beside / "compare.json").write_text("{}")
        again = dj.load_rows()
        for d in (old, beside):
            shutil.rmtree(d)
        _, count = dj.build_summary.build_device(out_dir=str(summary))
        built = summary_rows()
    ok(seen == ["1", "1"], f"own records: `bench matrix` on a phone is told to leave the summary to the job ({seen})")
    ok(code == dj.EXIT_OK and [d.get("admitted") for d in docs] == [True, True]
       and docs[0]["anchor"]["anchors"][0]["n"] == 2
       and (docs[1].get("cells_expected"), docs[1].get("cells_with_records")) == (2, 2),
       f"own records: both runs admitted and counted with a summary that does not hold them "
       f"({code}, {[d.get('reason') for d in docs]})")
    ok(len(summarized) == 7 and len(rows) == len(again) == 9 and {r["campaign"] for r in rows} == set(dirs),
       f"own records: the week reads the sitting whole though the summary holds a part of it, and neither an old sitting "
       f"nor a comparison ({len(summarized)} rows in the summary, {len(rows)}, {len(again)})")
    ok(count == 9 and sorted(map(str, rows)) == sorted(map(str, built)),
       f"own records: the same rows as the summary's own rebuild ({count})")


def host_wait_cases(tmp, dj):
    """A length on record is the time the phone worked (hold_eta.HOST_WAIT): what it spent waiting for this host's
    measurement window is in no run's, launch's or lead's length, nor in the estimate of the run under way."""
    print("--- lengths without the phone's waits for this host")
    eta, day = dj.hold_eta, "2099-01-05"
    logs = os.path.join(tmp, "host-waits")
    os.makedirs(logs)

    def ios(cell, at, cool=100):
        return f"=== cooldown {cool}s ===\n=== CELL llama.cpp / m/{cell} / short-chat runs=3 cool ({at}) ===\n"
    run = f"[{day} 05:00:00] $ gtimeout --kill-after=60 9000 /x/bench matrix m/p.cells --platform iphone --campaign c   env: \n"
    phone = (run
             + ios("A", "05:02:00") + "phone host iPhone results pull: waited 600.500 s\npulled=3 verdict=OK\n"
             + ios("B", "05:20:00") + "phone host iPhone results pull: waited 0.100 s\npulled=3 verdict=GATE_FAIL HOT\n"
             + "=== gate: GATE_FAIL HOT \u2014 quarantine flagged capture, cooldown 240s, re-run once ===\n"
             + ios("B", "05:30:00", 240) + "WARN phone host iPhone results pull: release_by ended wait, continuing after 299.400 s\n"
             + "pulled=3 verdict=OK\n" + ios("C", "05:40:00") + "phone host iPhone results pull: marked 70000000 bytes for 9.000 s\n"
             + "pulled=3 verdict=OK\n")
    end = f"phone host summary rebuild: waited 1200.000 s\n[{day} 06:20:00] bench matrix exit 0\n"
    droid = (f"[{day} 02:00:00] $ gtimeout --kill-after=60 9000 /x/bench matrix m/q.cells --platform android --campaign c   env: \n"
             "phone host push a.litertlm: waited 100.000 s\n"
             "=== llama.cpp m/A short-chat (02:05:00)\nrun 1/1\n"
             "phone host push b.litertlm: waited 60.000 s\n"
             "=== llama.cpp m/B short-chat (02:10:00)\nrun 1/1\n--- round 1/1 complete\n"
             "gate plan: re-run 1 of 2 payload cells: llama.cpp m/B short-chat\n"
             "gate: llama.cpp m/B short-chat HOT, cooldown, re-run once\n"
             "=== llama.cpp m/B short-chat (02:20:00)\nrun 1/1\nphone host push c.litertlm: waited 30.000 s\n"
             f"[{day} 02:30:00] phone host admission scan: waited 5.000 s\n[{day} 02:30:00] bench matrix exit 0\n")
    for key, text in (("ph", phone + end), ("dr", droid)):
        with open(os.path.join(logs, f"{day}-{key}.log"), "w", encoding="utf-8") as fh:
            fh.write(text)
    h = eta.history(logs, "ph")
    whole, rounds = h["stages"]["matrix|m/p.cells"], h["rounds"]["matrix|m/p.cells"]
    # 80 min in all less 600.5 + 0.1 + 299.4 + 1200 s waited; the re-run: 240 s and 05:30:00-05:38:20 less its 299.4 s
    rerun = 240 + 500 - 299.4
    ok(whole == [4800 - 2100] and abs(rounds[0] - (2700 - rerun)) < 0.01,
       f"host waits: an iPhone run's length and its cells' without the {2100 / 60:.0f} min the phone waited, a wait in a "
       f"re-run taken off once ({whole}, {rounds})")
    d = eta.history(logs, "dr")
    ok(d["stages"]["matrix|m/q.cells"] == [1800 - 195] and d["rounds"]["matrix|m/q.cells"] == [1200 - 180 - 160]
       and d["leads"]["matrix|m/q.cells"] == [200] and d["launches"]["llama.cpp m/A short-chat|1"] == [240],
       f"host waits: an Android run's length, its rounds, lead and launches the same ({ {k: v for k, v in d.items()} })")
    st = eta.Stage("matrix", "m/p.cells", "p", expected=3600.0)
    st.ios = True
    s = eta.Sitting([st], h)
    for ln in phone.splitlines():
        s.feed(ln)
    now = datetime.datetime(2099, 1, 5, 5, 45)
    # 45 min in, of them 15 waited and the re-run
    left = s.stage_split(st, now, {})[0]
    ok(abs(left - (rounds[0] - (2700 - 900 - rerun))) < 0.01,
       f"host waits: the time left of a run under way does not count its waits as progress ({left:.0f} s)")


def host_step_cases(tmp, dj):
    """What a phone's firing does on this host (§14): while the phone is held no step waits for the host's measurement
    window and nothing heavy runs; the summary, the pages and the posts follow once the phone is given back. Between two
    sittings a measurement on the host keeps them, never the phone."""
    print("--- this host's own steps: none while the phone is held, none the phone waits for")
    matrix, bench = dj.run_matrix, os.path.join(ROOT, "bench")
    nb = NightBench(tmp, dj, "host-steps")
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    night = datetime.datetime(2099, 1, 1, 3)
    heavy = ["build_summary.py", "render_leaderboard.py", "render_dashboard.py"]
    steps = []

    def note(what):
        steps.append((what, os.path.exists(nb.dev["hold"])))

    def sh(cmd, **kw):
        script = os.path.basename(cmd[1]) if len(cmd) > 1 and cmd[0] == dj.PY else ""
        if script in heavy:
            note(script)
            return 0, ""
        return nb.phone.sh(cmd, **kw)

    @contextlib.contextmanager
    def waits(step, size=None, *, env=None, logger=None):
        note(f"wait: {step}")
        yield

    def on_phone(hold, cmd, env=None, watch=None, **kw):
        note("run")
        return nb.run(cmd[cmd.index("matrix") + 1], "android", cmd[cmd.index("--campaign") + 1], env, 0, False)

    def fire(windows, waiting):
        steps.clear()
        asked = iter(windows)
        code, made, _ = nb.fire(night, run_matrix=matrix, run_on_phone=on_phone, sh=sh, host_stage=waits,
                                window_open=lambda gate: next(asked, False), line_waiting=lambda d: waiting,
                                post_sitting=lambda *a, **k: note("post"))
        return code, made, [s for s, held in steps if s != "run" and not s.startswith("wait")]

    everything = heavy + ["post"]
    code, made, work = fire((), "")
    held = [s for s, h in steps if h and s != "run"]
    ok(code == dj.EXIT_OK and made == ["anchors", "a", "b", "x"] and not held and work == everything
       and [s for s, _ in steps if s.startswith("wait")] == [
           "wait: summary rebuild", "wait: leaderboard render", "wait: dashboard render", "wait: post-sitting"],
       f"host steps: one summary, the pages and the post, each waiting for this host, all after the phone went back "
       f"({made}; while it was held: {held or 'none'}; {work})")
    code, made, work = fire((), "another run")
    ok(code == dj.EXIT_OK and [m for m in made if m != "anchors"] == ["a", "b", "x"] and work == everything * 3
       and not [s for s, h in steps if h and s != "run"],
       f"host steps: with this host free they run between two sittings ({made}; {len(work)} steps)")
    code, made, work = fire([True], "another run")
    ok(code == dj.EXIT_OK and [m for m in made if m != "anchors"] == ["a", "b", "x"]
       and work == heavy + ["post", "post"] + heavy + ["post"] and [s for s, _ in steps][:4] == ["run"] * 4,
       f"host steps: a measurement on this host is not waited for between two sittings: the next one starts, the work "
       f"follows at the next gap ({made}; {[s for s, _ in steps][:4]}; {work})")
    code, made, work = fire([False, True], "another run")
    ok(work == heavy[:1] + heavy + ["post", "post"] + heavy + ["post"],
       f"host steps: a measurement that begins between two of them keeps the rest: the pages are built again after the next "
       f"sitting's summary, before the posts ({work})")
    code, made, work = fire([True] * 9, "another run")
    ok(work == heavy + ["post"] * 3 and [s for s, _ in steps][:6] == ["run"] * 6 and not dj._AFTER,
       f"host steps: or at the firing's end, one summary for all of it ({work})")
    with mock.patch.dict(os.environ, {dj.SUMMARY_LATER: "1"}), contextlib.redirect_stdout(io.StringIO()) as said:
        loader = importlib.machinery.SourceFileLoader("bench_entry", bench)
        entry = importlib.util.module_from_spec(importlib.util.spec_from_loader("bench_entry", loader))
        loader.exec_module(entry)
        ran = []
        entry.run = lambda cmd, env=None: ran.append(os.path.basename(cmd[1])) or 0
        later = entry.postprocess()
        os.environ.pop(dj.SUMMARY_LATER)
        now = entry.postprocess()
    ok(later == now == 0 and ran == heavy[:2] and "left to the job" in said.getvalue(),
       f"host steps: `bench matrix` leaves the summary to the job when it says so, and builds it by hand ({ran})")


def release_sitting_cases(tmp, dj):
    """The Mac can measure a pair after its part has run, and the week keeps its turn."""
    import release_sitting as rs
    root = Path(tmp) / "release-mac"
    logs = root / "logs/dashboard-job"
    logs.mkdir(parents=True)
    anchor = "mac mlx-swift org/a short-chat anchor=1"
    chat = "mac llama.cpp org/x short-chat"
    native = "mac llama.cpp org/x native-benchmark-1024x256"
    tag = "b99999"
    def beside(line):
        return f"{line} beside={tag}"
    path = root / "a.cells"
    path.write_text("\n".join([anchor, chat, beside(chat), native, beside(native)]) + "\n")
    (root / "b.cells").write_text(anchor + "\n")
    dev = dict(platform="mac", identifier="Desk", display="Desk", queue=dict(lane="desk", mem_gb=1),
               parts=[dict(tag=t, cells=t + ".cells", expected_hours=0.2) for t in "ab"])
    schedule = dict(cells="whole.cells", devices={"desk": dev}, slots=[dict(at="02:00", device="auto")])
    day = datetime.timedelta(days=1)
    wed = datetime.datetime(2026, 3, 4, 18).astimezone()
    rows, docs = [], {}
    args = argparse.Namespace(cells=None, part=None)
    switch = dict(hours=1.5, a_week=3, numbers=[1, 2])
    with open(dj.SUMMARY_CSV) as f:
        columns = f.readline().strip().split(",")

    def measured(start, cells, line=chat, speed=90, counted=True, admitted=True, reason=None):
        camp = f"results/raw/{start:%F}-dashboard-v1-desk-{'release' if 'release-' in cells else cells[0]}-mac"
        docs[camp] = dict(started=start.isoformat(), device_key="desk", cells=cells, admitted=admitted)
        folder = root / camp
        folder.mkdir(parents=True, exist_ok=True)
        task = (line or chat).split()[3]
        slug = f"llama_cpp_org_x_{task}"
        pairs = [] if not line else [dict(slug=slug, tag=tag, counts=counted, reason=reason)]
        (folder / "beside_pairs.json").write_text(json.dumps(dict(pairs=pairs)))
        for version, value in [("b1", 100), (tag, speed)] if counted else [("b1", 100)]:
            for n in range(4):
                name = slug + (f"_beside{tag}" if version == tag else "")
                rows.append(dict(dict.fromkeys(columns, ""), campaign=camp, device="Desk", platform="mac",
                                 timestamp=(start + datetime.timedelta(minutes=n)).isoformat(), runtime="llama.cpp",
                                 task=task, model_id="org/x", source=f"{camp}/{name}.jsonl", cold_run="False",
                                 first_ever="False", engine_version=version, decode_tps=str(value), prefill_tps=str(value)))

    def known():
        return dict(rows=rows, admitted={k: s["admitted"] for k, s in docs.items()}, skip=set(),
                    session_cells={k: s["cells"] for k, s in docs.items()}, session_gate={})

    def choose(at=wed):
        return dj.sitting_part(schedule, "desk", dev, args, now=at, **known())

    def report(at=wed):
        return dj.resolve_device(schedule, "auto", now=at, retakes={}, **known())[2][0]

    def generated(part):
        return (root / part["cells"]).read_text().splitlines() if part and part["tag"] == "release" else []

    catalog = {("mlx-swift", "org/a"): dict(hfRepoId="org/a"), ("llama.cpp", "org/x"): dict(hfRepoId="org/x", hfFilePatterns=["x.gguf"], primaryFile="x.gguf")}
    with mock.patch.multiple(dj, ROOT=str(root), LOG_DIR=str(logs), session_docs=lambda: docs, mac_catalog=lambda *a: catalog), \
            mock.patch.object(rs.mac_beside, "second_program") as program, \
            mock.patch.object(rs.prefetch_models, "staged_location", return_value=True) as staged, \
            mock.patch.object(rs.repeat_moved.changed, "place_limit", return_value=5.0):
        measured(wed - day, "a.cells", admitted=False)
        dev["release_sitting"] = switch
        ok(choose()[0]["tag"] == "a" and report()["todo"] == ["a", "b"], "the next part brings its pairs")
        ok(rs.coming(dj, schedule, ["b", "c", "a"], wed) == {"b", "c"}, "a part more than a day away cannot bring the first pair in time")
        measured(wed - 2 * day, "a.cells", None, counted=False)
        dev.pop("release_sitting")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            off, queue = choose(), report()
        ok(off == (dev["parts"][1], "the first part pending this week (pending: b; a admitted 2026-03-02 18:03)")
           and queue["todo"] == ["b"] and not buf.getvalue() and not list(logs.iterdir()) and not program.called,
           "without the switch the plan is the same byte for byte and no file is made")
        dev["release_sitting"] = switch
        part, why = choose()
        ok(part["cells"] == "logs/dashboard-job/release-2026-03-04-desk.cells" and "pending: release, b" in why
           and report()["todo"] == ["release", "b"] and generated(part) == [anchor, native, beside(native), chat, beside(chat)],
           "Wednesday after its part ran, a release goes first with the anchor and whole pairs in page order")
        schedule["anchors"] = "anchors.cells"
        (root / "anchors.cells").write_text(anchor + "\n")
        (root / "whole.cells").write_text(path.read_text())
        named = argparse.Namespace(cells=None, dry_run=True, part="release", suffix=None)
        actual = dj.sitting_part
        with mock.patch.object(dj, "sitting_part", lambda *a: actual(*a, now=wed, **known())), \
                mock.patch.dict(dj.PREFLIGHT, {"mac": lambda *a: {}}), mock.patch.object(dj, "load_rows", return_value=rows), \
                mock.patch.object(dj, "load_admission", return_value=known()["admitted"]), \
                mock.patch.object(dj, "sitting_left", return_value=None), contextlib.redirect_stdout(io.StringIO()) as buf:
            code, _, _, _ = dj.attempt(schedule, "desk", dev, 1, named)
        runs = [line for line in buf.getvalue().splitlines() if "bench matrix " in line]
        ok(code == 0 and len(runs) == 2 and "anchors.cells" in runs[0] and "-desk-release" in runs[1]
           and "BENCH_BESIDE_MINUTES='51'" in runs[1] and "-desk.cells" in runs[1],
           f"the job runs the anchors and then the generated list with its pair budget ({runs})")
        # With 75 seconds estimated for the three extra turns, a 105-second allowance
        # must reach the runner as 105, rather than the 60 seconds from its minute field.
        switch["hours"] = 430 / 3600
        dev["parts"][0]["expected_hours"] = 50 / 3600
        precise, _ = choose()
        ok(precise.get("beside_seconds") == 105, f"the release keeps the fractional minute for its pair ({precise})")
        with mock.patch.object(dj, "sitting_part", lambda *a: (precise, "")), \
                mock.patch.dict(dj.PREFLIGHT, {"mac": lambda *a: {}}), mock.patch.object(dj, "load_rows", return_value=rows), \
                mock.patch.object(dj, "load_admission", return_value=known()["admitted"]), \
                mock.patch.object(dj, "sitting_left", return_value=None), contextlib.redirect_stdout(io.StringIO()) as buf:
            dj.attempt(schedule, "desk", dev, 1, named)
        ok("BENCH_BESIDE_SECONDS='105'" in buf.getvalue(), "the job passes the release's pair budget in seconds")
        dev["parts"][0]["expected_hours"] = 0.2
        switch["hours"] = 0.5
        ok(generated(choose()[0]) == [anchor, native, beside(native)], "only the first whole pair fits the half hour")
        switch["hours"] = 1.5
        dev["parts"][0]["beside_minutes"] = 20
        ok(generated(choose()[0]) == [anchor, native, beside(native)], "the extra turns must also fit in the part's minutes for pairs")
        del dev["parts"][0]["beside_minutes"]
        for absent in ("program", "model"):
            program.side_effect = rs.mac_beside.Refused("gone", "program missing") if absent == "program" else None
            staged.return_value = False
            with mock.patch.object(rs.prefetch_models, "without_hub", return_value=(None, {})), contextlib.redirect_stdout(io.StringIO()) as buf:
                pending = choose()[0]
            ok(pending["tag"] == "b" and buf.getvalue().count("waits:") == 1 and absent in buf.getvalue(),
               f"one line for the missing {absent} and the week goes ahead")
        staged.return_value = True
        program.side_effect = rs.mac_beside.Refused("not-here", "run ./bench setup mac --beside b99999")
        ok(generated(choose()[0]) == [anchor, native, beside(native), chat, beside(chat)],
           "a published program that is not here yet comes with the sitting: nothing waits for a person")
        switch["hours"] = 55 / 60
        ok(generated(choose()[0]) == [anchor, native, beside(native)], "the download costs five minutes in the plan")
        switch["hours"] = 1
        ok(generated(choose()[0]) == [anchor, native, beside(native), chat, beside(chat)],
           "two pairs can share a single download in the plan")
        distinct = f"{chat} beside=b99998"
        path.write_text("\n".join([anchor, chat, distinct, native, beside(native)]) + "\n")
        ok(generated(choose()[0]) == [anchor, native, beside(native)], "two archives cost two downloads in the plan")
        path.write_text("\n".join([anchor, chat, beside(chat), native, beside(native)]) + "\n")
        program.side_effect = None
        switch["hours"] = 55 / 60
        ok(generated(choose()[0]) == [anchor, native, beside(native), chat, beside(chat)], "an installed program costs no download time")
        program.side_effect = rs.mac_beside.Refused("not-here", "run ./bench setup mac --beside b99999")
        switch["hours"] = 1.5
        with mock.patch.object(rs.mac_beside, "fetch_wait", return_value="run ./bench setup mac --beside b99999"), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            pending = choose()[0]
        ok(pending["tag"] == "b" and "setup mac --beside" in buf.getvalue(), "after two failed downloads it waits and says the command")
        program.side_effect = None
        path.write_text("\n".join([anchor, chat, beside(chat)]) + "\n")
        dev["parts"][0]["expected_hours"] = 0.1
        measured(wed, part["cells"])
        path.write_text("\n".join([anchor, chat, beside(chat), native, beside(native)]) + "\n")
        ok(generated(choose(wed + day)[0]) == [anchor, native, beside(native), chat, beside(chat)],
           "a first pair comes before a second session in the same set of runs")
        path.write_text("\n".join([anchor, chat, beside(chat)]) + "\n")
        ok(report(wed + datetime.timedelta(hours=11))["todo"] == ["b"] and report(wed + day)["todo"] == ["b", "release"],
           "a second session waits twelve hours and goes behind the week's parts")
        ok(report(wed + day)["release"]["number"] == 2 and part["number"] == 1, "each kind of entry has its own number in the queue")
        measured(wed + 2 * day, "a.cells", speed=100)
        with mock.patch.object(rs.repeat_moved, "due", return_value=[argparse.Namespace(new=beside(chat), old=chat)]):
            plan = rs.due(dj, schedule, "desk", dev, wed + 3 * day, (), rows, known()["admitted"])
        ok(not plan.first + plan.second and [(p.new, since, why) for p, since, why in plan.left] == [
            (beside(chat), (wed + 2.5 * day).replace(tzinfo=None), "still open after two sessions")], f"no third sitting for a pair ({plan.left})")
        del docs[f"results/raw/{wed + 2 * day:%F}-dashboard-v1-desk-a-mac"]
        rows[:] = [r for r in rows if f"{wed + 2 * day:%F}" not in r["campaign"]]
        (root / "monthly.cells").write_text(anchor + "\n")
        dev["monthly"] = [dict(tag="m", cells="monthly.cells", expected_hours=1)]
        ok(report(wed + day)["todo"] == ["b", "release", "m"], "only the week's open parts go before the second session")
        del dev["monthly"]
        args.part = "release"
        ok(choose(wed + datetime.timedelta(hours=12))[0]["tag"] == "release" and choose()[0] is None
           and not dj.device_sessions(schedule, rows, known()["admitted"])["desk"][0][1].endswith("-release-mac"),
           "a queued release is checked again and never counts for the week")
        args.part = None
        measured(wed + day, "b.cells", None, counted=False)
        ok(report(wed + day)["state"] == "queue" and report(wed + day)["todo"] == ["release"],
           "the shared firing still asks for the second session after the week is done")
        switch["a_week"] = 1
        ok(report(wed + day)["state"] == "done", "the Mac takes no more release sittings than its week allows")
        switch["a_week"] = 3
        measured(wed + day, "logs/dashboard-job/release-2026-03-05-desk.cells")
        ok(report(wed + 2 * day)["state"] == "done", "two sessions that agree settle the row")
        rows.clear()
        docs.clear()
        measured(wed, "a.cells", speed=99)
        ok(report(wed + day)["todo"] == ["b"], "a change small enough to judge in one session takes no sitting")
        path.write_text("\n".join([anchor, chat, beside(chat), native, beside(native)]) + "\n")
        stopped = "results/raw/2026-03-05-dashboard-v1-desk-release-anchor-mac"
        docs[stopped] = dict(started=(wed + day).isoformat(), device_key="desk", admitted=False, cells="anchors.cells")
        ok(report(wed + day)["todo"] == ["b"], "a sitting that stopped at the anchor took the day's turn")
        del docs[stopped]
        measured(wed + day, part["cells"], counted=False)
        ok(report(wed + day)["todo"] == ["b"], "one sitting a day even with a first pair still waiting")
        measured(wed + 2 * day, "a.cells", native, counted=False, admitted=False)
        measured(wed + 3 * day, "a.cells", native, counted=False)
        ok(report(wed + 4 * day)["todo"] == ["b"], "a pair without a number twice is left to its part")

        paused = (wed + day, wed + 2 * day)
        path.write_text("\n".join([anchor, native, beside(native)]) + "\n")
        rows.clear()
        docs.clear()
        measured(wed - 2 * day, "a.cells", None, counted=False)
        for at in paused:
            measured(at, part["cells"], native, counted=False, reason="not-here")
        ok(generated(choose(wed + 3 * day)[0]) == [anchor, native, beside(native)],
           "a pair that could not download its program still gets its first sitting with the program")

        path.write_text("\n".join([anchor, chat, beside(chat)]) + "\n")
        # A free queue with one weekly part, first on Monday at 02:00.
        dev["parts"] = dev["parts"][:1]
        for on in (False, True):
            if not on:
                dev.pop("release_sitting")
            else:
                dev["release_sitting"] = switch
            waits = []
            for n in range(7):
                rows.clear()
                docs.clear()
                mon = wed - 2 * day
                landed = mon + n * day
                measured(mon.replace(hour=2), "a.cells", None, counted=False)
                times = []
                for i in range(1, 15):
                    at = (landed + i * day).replace(hour=2)
                    entry = report(at)
                    if entry["state"] == "done":
                        continue
                    p = choose(at)[0]
                    times.append((at - landed).total_seconds() / 3600)
                    measured(at, p["cells"])
                    if len(times) == 2:
                        break
                waits.append(times)
            ok(waits == ([[8, 32]] * 7 if on else [[152 - n * 24, 320 - n * 24] for n in range(7)]),
               f"Mac hours from 18:00 to the two sessions Monday through Sunday, switch {on}: {waits}")


def parts_cases(tmp, dj):
    """A device whose weekly set is in parts (schedule.json "parts": the Mac since 2026-10-28, design §3
    "The Mac set in two parts"): the week is done when every part has an admitted session this week, and
    the whole set's session covers every part, a hand run (no SESSION.json) none; a sitting runs the
    first part pending in the week's order, under the campaign base <date>-dashboard-v1-<key>-<tag>;
    schedule.json's parts hold the set's rows, the session anchor row first in each."""
    release_sitting_cases(tmp, dj)
    print("--- a weekly set in parts: one part per sitting, the week done when every part is")
    with open(dj.SCHEDULE) as fh:
        real = json.load(fh)
    try:
        dj.check_parts(real)
        bad = None
    except ValueError as e:
        bad = str(e)
    problems = {k: dj.parts_problem(real, d) for k, d in real["devices"].items() if dj.device_parts(d)}
    ok(bad is None and all(v is None for v in problems.values()),
       f"schedule.json: the parts can run, and each device's parts hold its rows of {real['cells']}, each "
       f"once, the session anchor row first in every part ({bad or problems})")
    for key in ("m4max", "iphone18pro", "s26", "pixel8a", "pixel11pro"):
        device = real["devices"][key]
        platform = dj.PLATFORM_TOKEN[device["platform"]]
        # a part of another table (own_set) is not the set's order
        entries = [p for p in dj.device_parts(device) if not p.get("own_set")] or device["split"]
        tags =[p.get("tag") or dj.run_tag(p["cells"], {}) for p in entries]
        expected = {"android": ["t", "qwen06", "qwen17", "e2b", "qwen4b-short", "qwen4b-long", "b2"], "mac": ["t", "u", "b", "a"],
                    "ios": ["t", "b1", "b2", "a"]}[platform]
        # the Pixel 8a runs no row of Gemma 4 E2B, Qwen3 4B and Gemma 4 E4B (e2b, qwen4b-*, b2), the Pixel 11 Pro none of b2
        expected = {"pixel8a": ["t", "qwen06", "qwen17"], "pixel11pro": ["t", "qwen06", "qwen17", "e2b", "qwen4b-short", "qwen4b-long"]}.get(key, expected)
        ok(tags == expected and entries[0]["cells"] == f"matrices/dashboard-text-v1-{platform}-t.cells",
           f"{key} starts with the {platform} additions and keeps the remaining order ({tags})")

    def payload_rows(path):
        with open(os.path.join(dj.ROOT, path), encoding="utf-8") as fh:
            return [ln.split() for ln in (ln.split("#", 1)[0].strip() for ln in fh) if ln and "anchor=1" not in ln.split()]

    def file_of(words):
        return next((w for w in words if w.startswith("file=")), None)

    # the 1,024 / 256 protocol task: each phone's extra files begin with its lists, and together they carry every row of
    # the Android protocol list (less what the phone's exclude-on= drops); the tracked parts
    # take the task for the models of list a, Gemma 4 E2B apart, at the same bits on every runtime
    protocol = payload_rows("matrices/dashboard-protocol1024-v1-android.cells")
    # a list that has no row for a phone but the anchor would measure that alone
    nights = real["for_now"]["devices"]
    empty = [f"{key} {e['cells']}" for key in ("s26", "pixel8a", "pixel11pro")
             for e in (*real["devices"][key]["split"], *real["devices"][key]["extra_cells"],
                       *(e for e in nights[key]["first"] if isinstance(e, dict)))
             if not any(c["platform"] == "android" and not c["exclude"] and "anchor" not in c["opts"] and key not in c["exclude_on"]
                        for c in dj.load_cells(os.path.join(dj.ROOT, e["cells"])))]
    ok(not empty, f"every list of a phone's week, and of its change for some days, has a row that the phone runs ({empty})")
    for key, tags in (("s26", ["e2b", "t", "b1", "b2"]), ("pixel8a", ["e2b", "t"]), ("pixel11pro", ["e2b", "t", "b1"])):
        extra = [e["cells"] for e in real["devices"][key]["extra_cells"]]
        lists, parts = extra[:len(tags)], [f for f in extra if "-tracked-v1-android-" in f]
        rows = [r for f in lists for r in payload_rows(f)]
        have = {(r[1], r[2], r[4] if r[4].startswith("backend=") else "", file_of(r)) for r in rows}
        want = {(r[1], r[2], r[4] if r[4].startswith("backend=") else "", file_of(r)) for r in protocol
                if not any(key in group.partition(":")[0].split(",") for w in r if w.startswith("exclude-on=")
                           for group in w[len("exclude-on="):].split(";"))}
        model = lambda ref, f: next(m for m in ("Qwen3-0.6B", "Qwen3-1.7B", "Qwen3.5-0.8B", "LFM3-1.7B", "Qwen3-4B",  # noqa: E731
                                                "gemma-4-E2B", "gemma-4-E4B") if m in ref + (f or ""))
        took = collections.Counter((r[1], model(r[2], file_of(r)), r[4] if r[4].startswith("backend=") else "")
                                   for f in parts for r in payload_rows(f)
                                   if r[3] == "native-benchmark-1024x256" and "MiniCPM" not in r[2] + (file_of(r) or ""))
        want = {w for w in want if not took[(w[0], model(w[1], w[3]), w[2])]}
        ok(lists == [f"matrices/dashboard-native-v1-android-{t}.cells" for t in tags]
           and all(r[3] == "native-benchmark-1024x256" for r in rows) and want <= have,
           f"{key}: the extra files begin with the 1,024 / 256 protocol lists {tags}, which carry every protocol row the "
           f"phone can run (missing: {sorted(want - have)})")

    pdir = os.path.join(tmp, "cells-parts")
    os.makedirs(pdir)

    def cells(name, *rows):
        path = os.path.join(pdir, name)
        with open(path, "w") as fh:
            fh.write("\n".join(rows) + "\n")
        return path
    anchor = "mac x m/A short-chat anchor=1 runs=3"
    whole = cells("set.cells", "# a comment", anchor, "mac x m/B short-chat", "ios x m/B short-chat",
                  "mac x m/C short-chat cooldown=300", "mac x m/D short-chat cooldown=300 exclude=why")
    pb = cells("set-mac-b.cells", anchor, "# 4B", "mac x m/C short-chat cooldown=300",
               "mac x m/D short-chat cooldown=300 exclude=why")
    pa = cells("set-mac-a.cells", anchor, "mac x m/B short-chat")
    sched = {"anchors": "matrices/anchors.cells", "cells": whole}
    dev = {"platform": "mac", "display": "Fake M", "identifier": "FakeM", "timeout_hours": 5,
           "expected_hours": 2.9, "parts": [{"tag": "b", "cells": pb, "expected_hours": 2.9},
                                            {"tag": "a", "cells": pa, "expected_hours": 2.6}]}
    ok(dj.parts_problem(sched, dev) is None, "two parts that hold the set's mac rows, the anchor row first in each")
    changed = dict(sched, cells=cells("set-changed.cells", anchor, "mac x m/B short-chat context-tokens=2048 context-was=672",
                                      "mac x m/C short-chat cooldown=300", "mac x m/D short-chat cooldown=300 exclude=why"))
    said = [dj.parts_problem(changed, dict(dev, parts=[dev["parts"][0], {"tag": "a", "cells": cells(f"pc{i}.cells", anchor, row)}]))
            for i, row in enumerate(("mac x m/B short-chat context-tokens=2048", "mac x m/B short-chat"))]
    ok(said[0] is None and "that is not in" in (said[1] or ""),
       f"a set whose row names the context it had before: the part's row names the new one alone, and has to ({said})")
    own = [cells(f"pc-{n}.cells", *rows) for n, rows in enumerate((["windows y m/A short-chat"], ["windows y m/B short-chat"],
                                                                   ["windows y m/A short-chat"], ["# none"]))]
    pc = lambda *lists: dj.parts_problem(sched, {"platform": "windows", "parts": [{"tag": str(i), "cells": x} for i, x in enumerate(lists)]})
    ok(pc(own[0], own[1]) is None and pc(own[0], own[2]) == "1 rows in two lists" and "no windows row" in pc(own[0], own[3]),
       "a machine of its own has its own lists: each with rows, no row in two")
    off = {
        "a row in no part": dict(dev, parts=[dev["parts"][0], {"tag": "a", "cells": cells("p1.cells", anchor)}]),
        "no anchor row first": dict(dev, parts=[dev["parts"][0], {"tag": "a", "cells": cells(
            "p2.cells", "mac x m/B short-chat", anchor)}]),
        "out of the set's order": dict(dev, parts=[{"tag": "b", "cells": cells(
            "p3.cells", anchor, "mac x m/D short-chat cooldown=300 exclude=why", "mac x m/C short-chat cooldown=300")},
            dev["parts"][1]]),
        "a row in two parts": dict(dev, parts=[dev["parts"][0], {"tag": "a", "cells": cells(
            "p4.cells", anchor, "mac x m/B short-chat", "mac x m/C short-chat cooldown=300")}]),
    }
    said = {what: dj.parts_problem(sched, d) for what, d in off.items()}
    ok("in no part: 'mac x m/B short-chat'" in (said["a row in no part"] or "")
       and "not the set's session anchor row" in (said["no anchor row first"] or "")
       and "out of its order" in (said["out of the set's order"] or "")
       and "1 in two parts" in (said["a row in two parts"] or ""),
       f"parts that do not hold the set: each named ({said})")
    refused = []
    for what, d in {"tag anchor": dict(dev, parts=[{"tag": "anchor", "cells": pa}]),
                    "a tag twice": dict(dev, parts=[{"tag": "a", "cells": pa}, {"tag": "a", "cells": pb}]),
                    "no cells file": dict(dev, parts=[{"tag": "a"}]),
                    "with split": dict(dev, split=[{"cells": pa}])}.items():
        try:
            dj.check_parts({"devices": {"m": d}})
        except ValueError:
            refused.append(what)
    ok(refused == ["tag anchor", "a tag twice", "no cells file", "with split"],
       f"check_parts refuses a reserved tag, a tag twice, a part without a file, parts with split ({refused})")

    now = datetime.datetime.now().astimezone().replace(hour=2, minute=0, second=0, microsecond=0)

    def row(camp, **ago):
        t = (now - datetime.timedelta(**ago)).astimezone(datetime.timezone.utc)
        return {"campaign": f"results/raw/{camp}", "platform": dj.CSV_PLATFORM["mac"],
                "timestamp": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "device": "FakeM"}
    old = row("d10-dashboard-v1-m-mac", days=10)
    b_now, a_now = row("now-dashboard-v1-m-b-mac", minutes=30), row("now-dashboard-v1-m-a-mac", minutes=20)
    whole_now, hand_now = row("now-dashboard-v1-m-mac", minutes=30), row("now-dashboard-v1-m-byhand-mac", minutes=30)
    names = {b_now["campaign"]: pb, a_now["campaign"]: pa, whole_now["campaign"]: whole,
             old["campaign"]: whole}
    real_guard = dj.mac_guard
    dj.mac_guard = lambda: None   # the host's processes are not this test's business
    try:
        def state(rows, admitted=None):
            key, _, rep = dj.resolve_device({"devices": {"m": dev}}, "auto", now=now, rows=rows,
                                            admitted=admitted or {}, retakes={}, skip=set(), session_cells=names)
            return key, rep[0]
        seen = [state([old]), state([old, b_now]), state([old, b_now, a_now]), state([old, whole_now]),
                state([old, hand_now]), state([old, b_now], admitted={b_now["campaign"]: False})]
    finally:
        dj.mac_guard = real_guard
    ok(seen[0][0] == "m" and seen[0][1]["detail"].endswith("; parts b, a pending this week"),
       f"no part this week: a candidate, both parts pending ({seen[0][1]['detail']})")
    ok(seen[1][0] == "m" and seen[1][1]["detail"].endswith("; part a pending this week"),
       f"part b admitted this week: still a candidate for part a ({seen[1][1]['detail']})")
    ok([s[1]["state"] for s in seen[2:4]] == ["done", "done"],
       f"every part admitted this week, or the whole set: done ({[s[1]['detail'] for s in seen[2:4]]})")
    ok(seen[4][0] == "m" and seen[4][1]["detail"].endswith("; parts b, a pending this week"),
       f"a hand run (no SESSION.json) finishes no part: nobody knows what it ran ({seen[4][1]['detail']})")
    ok(seen[5][0] == "m" and seen[5][1]["detail"].endswith("; parts b, a pending this week"),
       f"part b's sitting refused (admitted false): both parts still pending ({seen[5][1]['detail']})")

    def pick(rows, **kw):
        args = argparse.Namespace(**dict({"cells": None, "part": None}, **kw))
        part, why = dj.sitting_part(sched, "m", dev, args, now=now, rows=rows, admitted={}, skip=set(),
                                    session_cells=names)
        return (part or {}).get("tag"), why
    picks = [pick([old]), pick([old, b_now]), pick([old, b_now, a_now]), pick([old], part="a"),
             pick([old], cells="x.cells")]
    try:
        pick([old], part="zz")
        unknown = None
    except dj.ConfigError as e:
        unknown = str(e)
    ok([p[0] for p in picks] == ["b", "a", "b", "a", None] and "b admitted " in picks[1][1]
       and unknown and "the parts of m are b, a" in unknown,
       f"the sitting's part: the first pending in the week's order (b, then a), every part done: the one "
       f"whose newest session is oldest (b), --part names one, --cells none, an unknown --part refused "
       f"({picks}; {unknown})")

    rung_coverage_cases(tmp, dj, now)
    rung_sitting_cases(tmp, dj, now)
    old_program_cases(tmp, dj, now)
    newer_program_firing_case(tmp, dj)

    # another cells file's session (a model-updates retake, 2026-12-20 05:42) covers no part once the
    # whole set is named, and neither does a hand run (no SESSION.json); the whole set's own session covers every part
    up = row("now-dashboard-v1-m-updates-mac", minutes=45)
    unames = dict(names, **{up["campaign"]: "/elsewhere/updates-retake.cells"})
    s_up = [(now - datetime.timedelta(minutes=45), up["campaign"])]
    s_whole = [(now - datetime.timedelta(minutes=30), whole_now["campaign"])]
    s_hand = [(now - datetime.timedelta(minutes=30), hand_now["campaign"])]
    parts0 = dj.device_parts(dev)
    got = [dj.part_sessions(parts0, s, unames, whole) for s in (s_up, s_whole, s_hand)]
    ok(got == [{"b": [], "a": []}, {"b": s_whole, "a": s_whole}, {"b": [], "a": []}],
       f"another file's session and a hand run cover no part; the whole set covers every part ({got})")
    got = dj.part_sessions(parts0, s_hand, unames)
    ok(got == {"b": [], "a": []}, f"nor does a hand run where the schedule names no whole set ({got})")
    # the whole set recorded as ./<path> or as an absolute path (the user part scrubbed) is still the whole set
    wrel = "matrices/dashboard-text-v1.cells"
    forms = [wrel, "./" + wrel, os.path.join(dj.ROOT, wrel), "/Users/USER/code/elsewhere-checkout/" + wrel]
    got = [dj.part_sessions(parts0, s_whole, dict(unames, **{whole_now["campaign"]: w}), wrel) for w in forms]
    ok(all(g == {"b": s_whole, "a": s_whole} for g in got),
       f"the whole set's session in another path form still covers every part ({got})")
    others = ["/tmp/retake/matrices/dashboard-text-v1.cells",
              "/Users/USER/code/notes/drafts/updates/lfm3-retake-mac.cells"]
    got = [dj.part_sessions(parts0, s_whole, dict(unames, **{whole_now["campaign"]: w}), wrel) for w in others]
    ok(all(g == {"b": [], "a": []} for g in got),
       f"a file of the same name outside a checkout's matrices/ is not the whole set ({got})")

    # a dry-run sitting of part a: its own campaign base, the part's file under the device's timeout
    dj.HOLD_KEEPER = None   # an earlier case's --hold-held-by stays in the module
    real = (dj.load_rows, dj.load_admission, dj.load_session_cells, dj.PREFLIGHT["mac"])
    got = []
    dj.load_rows, dj.load_admission = (lambda path=None: [old, b_now]), (lambda: {})
    dj.load_session_cells = lambda: names
    dj.PREFLIGHT["mac"] = lambda d, dry, files: got.append(files) or {}
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code, _, last, dirs = dj.attempt(sched, "m", dev, 1, argparse.Namespace(suffix=None, dry_run=True,
                                                                                     cells=None, part=None))
    finally:
        dj.load_rows, dj.load_admission, dj.load_session_cells, dj.PREFLIGHT["mac"] = real
    text = buf.getvalue()
    day = os.path.basename(dirs[0])[:10] if dirs else ""
    base = f"{day}-dashboard-v1-m-a"
    ok(code == dj.EXIT_OK and got == [[pa]] and dirs == [f"results/raw/{base}-anchor-mac", f"results/raw/{base}-mac"]
       and f"gtimeout --kill-after=60 18000 {dj.ROOT}/bench matrix {pa} --platform mac --campaign {base} " in text
       and f"part a of the week's parts b/a: {pa}, expected 2.6 h" in text and "WARN" not in text,
       f"a dry-run sitting with part b done this week: part a, campaign base {base}, its file alone under the "
       f"5 h timeout (exit {code}, {dirs})")


# a fake `bench` in a temp ROOT for the release_by sittings: `matrix <cells> ... --campaign <c>` leaves the
# campaign dir and a line in calls.txt, exit 0, at once
FAKE_MATRIX_BENCH = '''#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
root = os.path.dirname(os.path.abspath(__file__))
if a[:1] == ["matrix"]:
    camp = a[a.index("--campaign") + 1]
    d = os.path.join(root, "results", "raw", camp + "-android")
    os.makedirs(d, exist_ok=True)
    dl, row = os.environ.get("BENCH_GATE_DEADLINE"), os.environ.get("FAKE_DEFER_ROW")
    if dl and row:
        # as android/bench/run_campaign.py under BENCH_GATE_DEADLINE: a re-run of `row` would end past it
        try:
            rows = [ln.split("#", 1)[0].strip() for ln in open(a[1])]
        except OSError:
            rows = []
        if row in rows:
            os.makedirs(os.path.join(d, "app-path-android"), exist_ok=True)
            with open(os.path.join(d, "app-path-android", "GATE_DEFERRED.txt"), "a") as fh:
                fh.write("GATE_DEFERRED llama.cpp m/A short-chat context-tokens=default file=auto verdict=COLLAPSE 30 "
                         "~9 min would end 08:01:00, past the deadline 07:58:00; 3 records quarantined, not re-run: "
                         "row=" + row + "\\n")
    with open(os.path.join(root, "calls.txt"), "a") as fh:
        fh.write(a[1] + " " + camp + (" deadline=" + dl if dl else "") + "\\n")
sys.exit(0)
'''

# the shared hold tool as the job calls it (hold_cli.py acquire <path> <script> <pid> | release <path> <pid>)
FAKE_HOLD_CLI = '''#!/usr/bin/env python3
import json, os, sys
cmd, path = sys.argv[1], sys.argv[2]
if cmd == "acquire":
    if os.path.exists(path):
        print("held")
        sys.exit(1)
    with open(path, "w") as fh:
        json.dump({"pid": int(sys.argv[4]), "script": sys.argv[3], "device": "S26", "started": "now"}, fh)
elif cmd == "release" and os.path.exists(path):
    os.remove(path)
with open(path + ".calls", "a") as fh:
    fh.write(cmd + "\\n")
'''


def long_list_cases(tmp, dj):
    """A list no night holds by its newest length: started once more when it is the one slow run, else it waits."""
    eta, key, hour = dj.hold_eta, "matrix|a.cells", 3600.0

    def said(rounds, night=5 * hour, stopped=0, **hist):
        st = eta.Stage("matrix", "a.cells", "a")
        lengths = {"launches": {}, "leads": {}, "stages": {}, "rounds": {key: [h * hour for h in rounds]}, **hist}
        if stopped:
            lengths.update(stopped={key: stopped}, stopped_alone={key: stopped})
        return dj.long_list(eta.Sitting([eta.Stage("matrix", "anchors.cells", "anchor"), st], lengths), st, night)
    got = [said([4, 6, 6]), said([6, 4, 4]), said([6, 6, 4, 4]), said([6, 4, 4], stopped=1), said([6]),
           said([6, 5.5]), said([9, 4]), said([9], night=None)]
    ok(got == [None, "again", "waits", "waits", "waits", "waits", "waits", None],
       f"a long list: one slow run starts again, two running or one with no shorter one before it wait ({got})")
    got = [said([4, 4], stopped=n) for n in (0, 1, 2)] + [said([4, 6, 6], stopped=1), said([4], stopped=1, night=None)]
    ok(got == [None, "again", "waits", "waits", None],
       f"a long list: one that the clock stopped is too long also when its last whole run was short: once more, then it waits ({got})")
    dev = {"release_by": "08:00", "platform": "android"}
    sched = {"slots": [{"at": "02:00", "device": "auto"}, {"at": "23:30", "device": "auto", "only": "n1"},
                       {"at": "05:30", "device": "auto", "only": "n1"}]}
    s = eta.Sitting([eta.Stage("matrix", "anchors.cells", "anchor")],
                    {"launches": {}, "leads": {}, "stages": {}, "rounds": {"matrix|anchors.cells": [600.0]}})
    nights = [dj.whole_night(sched, "n1", dev, s), dj.whole_night(sched, "n2", dev, s),
              dj.whole_night(sched, "n2", {"platform": "android"}, s), dj.whole_night({}, "n2", dev, s)]
    ok(nights == [8.5 * hour - 600 - eta.GATE_RESERVE_S, 6 * hour - 600 - eta.GATE_RESERVE_S, None, None],
       f"a whole night: from the firing to release_by, less the anchor phase ({nights})")
    logs = os.path.join(tmp, "long-list-logs")
    os.makedirs(logs)
    run = "[2099-01-{d:02d} 02:00:00] $ gtimeout --kill-after=60 21600 ./bench matrix a.cells --campaign c\n" \
          "[2099-01-{d:02d} {end}] bench matrix exit {rc}\n"
    for d, end, rc in ((1, "06:00:00", 0), (2, "06:30:00", 124), (3, "08:30:00", 0), (4, "03:00:00", 1), (5, "07:58:00", 124)):
        Path(logs, f"2099-01-{d:02d}-n1.log").write_text(run.format(d=d, end=end, rc=rc))
    h = eta.history(logs, "n1")
    ok(h["rounds"] == {key: [6.5 * hour, 4 * hour]} and h["stopped"] == h["stopped_alone"] == {key: 1} and h["limit"] == {key: 21600}
       and h["ended"] == {key: "2099-01-05"},
       f"the history: the runs the clock stopped since the newest whole one are counted, an error is not one ({h['rounds']}; "
       f"{h.get('stopped')})")
    lines = run.format(d=6, end="07:58:00", rc=124).split("\n", 1)
    Path(logs, "2099-01-06-n1.log").write_text(f"{lines[0]}\n=== llama.cpp/cpu m/x short-chat (02:01:00)\n"
                                               f"=== llama.cpp/cpu m/x short-chat beside=b9 (02:05:00)\n{lines[1]}")
    h = eta.history(logs, "n1")
    ok(h["stopped"] == {key: 2} and h["stopped_alone"] == {key: 1},
       f"the history: a run that was stopped with a line of a newer release in it is told from those of the pinned rows alone "
       f"({h['stopped']}; {h['stopped_alone']})")


def long_night_cases(tmp, dj):
    """A list no night holds holds up no other; after one slow run it starts once more, first in its night, and is stopped
    in time for release_by."""
    print("--- a list too long for a night: the others run; after one slow run it starts once more, first")
    D, H = datetime.datetime, 3600.0
    night = D(2099, 1, 1, 2, 0)
    nb = NightBench(tmp, dj, "long")
    nb.dev["timeout_hours"] = 16
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    limits = {}

    def rounds(a, b=(1.0,), x=(0.5,), **more):
        nb.lengths.update({"rounds": {f"matrix|{f}": [h * H for h in v] for f, v in ((nb.a, a), (nb.b, b), (nb.x, x))},
                           "stopped": {}, "stopped_alone": more.get("stopped", {}), **more})

    def timed(cells, platform, camp, env, timeout_s, dry, **k):
        limits[os.path.basename(cells)] = timeout_s
        return NightBench.run(nb, cells, platform, camp, env, timeout_s, dry, **k)
    rounds((7, 7, 3))
    code, made, reasons = nb.fire(night)
    said = "; ".join(reasons)
    ok(code == dj.EXIT_OK and made == ["anchors", "b", "x"] and said.count("a: too long for a night") == 1
       and "split the list" in said,
       f"too long: twice running, a does not start, the line names the split, b and x run ({code}; {made}; {said})")
    rounds((1,), b=(7, 3, 3))
    code, made, reasons = nb.fire(night, run_matrix=timed)
    ok(code == dj.EXIT_OK and made == ["anchors", "b", "a", "x"] and 5 * H < limits["night-android-b.cells"] <= 6 * H - 120
       and limits["night-android-a.cells"] == 8 * H,
       f"too long: one slow run of b, its median fits: it starts once more, before a, with a limit that ends by 08:00 "
       f"({code}; {made}; {limits})")
    nb.runs = {"b": lambda: setattr(nb.clock, "at", D(2099, 1, 1, 7, 58)) or 124}
    code, made, reasons = nb.fire(night)
    ok(code == dj.EXIT_TIMEOUT and made == ["anchors", "b"] and "b was too long twice running" in reasons[-1],
       f"too long: stopped the second time, its line says that it waits ({code}; {made}; {reasons})")
    nb.runs = {}
    rounds((3,), b=(7, 3, 3), stopped={f"matrix|{nb.b}": 1})
    code, made, reasons = nb.fire(night)
    ok(code == dj.EXIT_OK and made == ["anchors", "a", "x"], f"too long: and the night after it waits ({code}; {made})")
    rounds((7, 3, 3), b=(7, 3, 3))
    _, made, reasons = nb.fire(night)
    ok(made == ["anchors", "a", "x"] and "b: too long last time" in "; ".join(reasons),
       f"too long: two such lists take a night each ({made}; {reasons})")
    rounds((7, 7), b=(7,), x=(9,))
    code, made, reasons = nb.fire(night)
    ok(code == dj.EXIT_BUSY and not made and len(reasons) == 1 and reasons[0].count("split the list") == 3,
       f"too long: with nothing else left the phone is not taken and the line says why ({code}; {made}; {reasons})")
    rounds((7, 7, 3))
    out, made = nb.sit(D(2099, 1, 1, 10, 0))
    ok(made == ["anchors", "a", "b", "x"], f"too long: a sitting in the day that has the time runs it ({out}; {made})")
    slots = nb.schedule.pop("slots")
    out, made = nb.sit(D(2099, 1, 1, 6, 0))
    short = made
    none, nothing = nb.sit(D(2099, 1, 1, 7, 45))
    nb.schedule["slots"] = slots
    ok(short == ["anchors", "b", "x"] and out[0] == dj.EXIT_OK and "release_by 08:00: not started" in out[1] and out[1].endswith(": a")
       and nothing == [] and isinstance(none, dj.TooLate) and "and a (~" in str(none) and "would end" in str(none),
       f"too long: without a firing's time no list is called too long for a night, only too late for this one: the shorter ones "
       f"run; when none fits, nothing starts ({out}; {short}; {none})")
    # a list that does not fit any more holds up no shorter one after it, before the start, in the line and in the firing
    rounds((3,), b=(1,), x=(0.5,))
    code, made, reasons = nb.fire(D(2099, 1, 1, 5, 30))
    ok(code == dj.EXIT_BUSY and made == ["anchors", "b", "x"] and "not started" in reasons[0] and reasons[0].endswith(": a")
       and len(reasons) == 2 and "and a (~3h" in reasons[1] and reasons[1].endswith("nothing started"),
       f"too late: at 05:30 a (3 h) is passed over, b and x run, and the firing ends ({code}; {made}; {reasons})")

    def turn(schedule, dev, until, minutes, what):
        """The phone was somebody else's until 06:15."""
        if not made_before:
            made_before.append((until, what))
            nb.clock.at = D(2099, 1, 1, 6, 15)
        return nb.join(schedule, dev, until, minutes, what)
    made_before = []
    code, made, reasons = nb.fire(D(2099, 1, 1, 3, 0), line_join=turn)
    until, what = made_before[0]
    ok(made == ["anchors", "b", "x"] and D(2099, 1, 1, 7, 0) < until < D(2099, 1, 1, 7, 30) and "a ~3h" in what and "or x ~" in what,
       f"too late: the firing waits in the line until its shortest list no longer fits, and runs what fits at its turn "
       f"({made}; {until:%H:%M}; {what})")
    rounds((7, 7, 3))
    nb.phone = FakePhone()
    _, sent, _ = nb.evening(D(2099, 1, 1, 21, 0))
    names = sorted(os.path.basename(n) for n, _ in sent)
    ok(any("b1" in n for n in names) and any("x1" in n for n in names) and not any("a1" in n or "a2" in n for n in names),
       f"too long: the evening sends the files of the lists behind it, not its own ({names})")
    import night_report
    args = argparse.Namespace(suffix=None, dry_run=False, cells=None, part=None)
    known = {"rows": [], "admitted": {}, "skip": set(), "session_cells": {}, "session_gate": {}}
    rounds((1,), b=(7, 3, 3))
    with nb.on(night), mock.patch.object(night_report, "job", dj), mock.patch.object(night_report, "ARGS", args):
        first = [p.tag for p, _ in night_report.night_runs(nb.schedule, "nb", nb.dev, night, known, set())]
        rounds((7, 7), b=(3,))
        second = [p.tag for p, _ in night_report.night_runs(nb.schedule, "nb", nb.dev, night, known, {nb.x})]
        # hours before a list's first row and for its rows, in a night of six: one that would end too late is passed over, the next
        # one has its hours, and the anchor phase is reckoned before the first list alone
        tried = []
        rounds((1,), b=(1,), x=(1,))
        for hours in ({nb.a: (0.5, 2.5), nb.b: (0.5, 4), nb.x: (0.5, 2)}, {nb.a: (0.5, 2), nb.b: (0.5, 1.5), nb.x: (0.5, 1.2)}):
            with mock.patch.object(dj, "first_need", lambda s, cells: tuple(h * 3600 for h in hours[cells])):
                tried.append([p.tag for p, _ in night_report.night_runs(nb.schedule, "nb", nb.dev, night, known, set())])
    ok(first == ["b", "a", "x"] and second == ["b"], f"too long: the week run forward says the same ({first}; {second})")
    ok(tried == [["a", "x"], ["a", "b", "x"]], f"the week run forward passes over a list that ends too late, with one anchor phase a night ({tried})")
    parts = [{"tag": t, "cells": f} for t, f in (("a", nb.a), ("b", nb.b), ("x", nb.x))]
    dev = {k: v for k, v in nb.dev.items() if k not in ("split", "extra_cells")} | {"parts": parts}
    got = []
    for a, b, tried in (((7, 7, 3), (1,), ()), ((3,), (7, 3, 3), ()), ((3,), (7, 3, 3), (nb.b,)), ((7, 3, 3), (1,), (nb.x,))):
        rounds(a, b=b)
        with nb.on(night):
            got.append(dj.sitting_part(nb.schedule, "nb", dev, argparse.Namespace(**dict(vars(args), skip_tonight=set(tried))),
                                       now=night.astimezone(), **known)[0]["tag"])
    ok(got == ["b", "b", "a", "b"], f"too long: a phone whose set is in parts takes the next part the same way ({got})")


def release_by_cases(tmp, dj):
    """A device's release_by (schedule.json "HH:MM", design §11): the deadline is the first such time after the
    invocation began; the week is done only when every run of the plan (the set or each of its halves, each extra
    file) has an admitted session since Monday; before the hold the anchor phase and the first payload run must
    fit (else TooLate: auto passes the device over), the whole set gives way to the halves when only they fit, and
    a run expected to end past release_by is not started; schedule.json's storage halves hold the set's rows, each
    once. A real sitting against a fake bench and hold tool in a temp ROOT: the runs before the cut run, the hold is
    given back, the ledger reason names the runs left; the next sitting runs those under a fresh campaign name and
    the week is then done."""
    print("--- release_by: the deadline, the week's plan, the cut before a run, the pass-over, the carry-over")
    D = datetime.datetime
    at2 = D(2026, 11, 2, 2, 0)
    dl = [dj.release_deadline({"release_by": "08:00"}, t) for t in (at2, D(2026, 11, 2, 5, 30), D(2026, 11, 2, 13, 0),
                                                                    D(2026, 11, 2, 8, 0))]
    over = [dj.release_deadline({"release_by": "08:00"}, at2, "none"), dj.release_deadline({}, at2, "06:30"),
            dj.release_deadline({}, at2)]
    ok(dl == [D(2026, 11, 2, 8, 0), D(2026, 11, 2, 8, 0), D(2026, 11, 3, 8, 0), D(2026, 11, 3, 8, 0)]
       and over == [None, D(2026, 11, 2, 6, 30), None],
       f"release_deadline: the first release_by after the start (02:00, 05:30 -> that morning; 13:00, 08:00 -> the "
       f"next); --release-by none lifts it, HH:MM sets it; no release_by, none ({dl}; {over})")
    refused = []
    for v in ("8:00", "24:00", "08:60", "0800"):
        try:
            dj.check_release_by({"devices": {"x": {"release_by": v}}})
        except ValueError:
            refused.append(v)
    with open(dj.SCHEDULE) as fh:
        real = json.load(fh)
    try:
        dj.check_release_by(real)
        real_bad = None
    except ValueError as e:
        real_bad = str(e)
    held = {k: d.get("release_by") for k, d in real["devices"].items() if d.get("release_by")}
    ok(refused == ["8:00", "24:00", "08:60", "0800"] and real_bad is None and held
       and all((real["devices"][k].get("hold") and real["devices"][k]["platform"] in ("android", "iphone"))
               or real["devices"][k]["platform"] in dj.HOST_RUNNERS for k in held),
       f"check_release_by: HH:MM only; schedule.json's release_by parse, each on a device with a hold or a machine of its own ({held})")
    # under release_by the halves are the week's set (the S26 and the Pixel 11 Pro run them every week, the Pixel 8a
    # for its storage): a row in no half never runs, so they are held to the parts' rule (parts_problem)
    halves = {k: dj.parts_problem(real, dict(d, parts=[{"tag": dj.run_tag(h["cells"], {}), "cells": h["cells"]}
                                                       for h in d["split"]]))
              for k, d in real["devices"].items() if d.get("split")}
    # a row the phone skips needs no half, one it runs does: without the parts of the larger models the Pixel 8a lacks none, the S26 some (how many
    # changes with the lines of a newer release)
    two = {k: dj.parts_problem(real, dict(real["devices"][k], parts=[{"tag": t, "cells": f"matrices/dashboard-text-v1-android-{t}.cells"} for t in ("t", "qwen06", "qwen17")]))
           for k in ("pixel8a", "s26")}
    ok(two["pixel8a"] is None and "in no part: " in (two["s26"] or ""), f"parts_problem: rows by exclude-on= ({two})")
    ok(halves and all(v is None for v in halves.values()),
       f"schedule.json: each device's storage halves hold its rows of {real['cells']}, each once, the session anchor "
       f"row first in every half ({halves})")

    rdir = os.path.join(tmp, "release-by")
    os.makedirs(rdir)

    def cells(name, *rows):
        path = os.path.join(rdir, name)
        with open(path, "w") as fh:
            fh.write("\n".join(rows) + "\n")
        return path
    anchor = "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf"
    setf = cells("rb-set.cells", anchor, "android llama.cpp m/A short-chat", "android llama.cpp m/B short-chat")
    h1 = cells("rb-set-android-h1.cells", anchor, "android llama.cpp m/A short-chat")
    h2 = cells("rb-set-android-h2.cells", anchor, "android llama.cpp m/B short-chat")
    xf = cells("rb-x-android-x.cells", anchor, "android llama.cpp m/C short-chat")
    sx = {"platform": "android", "display": "Fake X", "identifier": "FakeX", "serial": "FAKE-X", "cpu_mask": "",
          "hold": os.path.join(rdir, "hold_x"), "storage_gb_full": 100, "timeout_hours": 6,
          "split": [{"cells": h1, "min_free_gb": 1}, {"cells": h2, "min_free_gb": 1}],
          "extra_cells": [{"cells": xf, "tag": "x", "min_free_gb": 1, "timeout_hours": 1}]}
    sched = {"anchors": "matrices/anchors.cells", "cells": setf, "devices": {"sx": sx}}

    # the week's plan (plan_left): what a session covers is the file its SESSION.json names
    now = datetime.datetime.now().astimezone().replace(hour=2, minute=0, second=0, microsecond=0)
    monday = dj.week_start(now)
    def camp(tag):
        return f"results/raw/w-dashboard-v1-sx-{tag}-android"
    names = {camp("set"): setf, camp("h1"): h1, camp("h2"): h2, camp("x"): xf,
             camp("slot"): os.path.join(rdir, "slot.cells")}

    def left(*tags, old=()):
        camps, old = [camp(t) for t in tags], [camp(t) for t in old]
        sess = [(now - datetime.timedelta(minutes=10), c) for c in camps]
        sess += [(now - datetime.timedelta(days=8), c) for c in old]
        return dj.plan_left(sched, sx, sess, names, monday)
    got = {"none": left(), "set": left("set"), "h1": left("h1"), "all": left("h1", "h2", "x"),
           "hand": left("byhand"), "slot": left("slot"), "last week": left(old=("set", "x"))}
    ok(got["none"] == {"set": "whole", "extras": [xf]} and got["set"] == {"set": None, "extras": [xf]}
       and got["h1"] == {"set": [h2], "extras": [xf]} and got["all"] == {"set": None, "extras": []}
       and got["hand"] == {"set": None, "extras": []} and got["slot"] == got["none"] and got["last week"] == got["none"],
       f"plan_left: nothing this week = the set and the extra; the set's file covers the set; a half itself; all "
       f"halves and the extra = done; a hand run (no SESSION.json) the whole plan; a --cells slot file nothing; last "
       f"week's sessions nothing ({got})")
    ok(dj.left_tags(sx, got["none"]) == ["set", "x"] and dj.left_tags(sx, got["h1"]) == ["h2", "x"],
       "left_tags names the runs left by their campaign tags")

    # a list that a week leaves out is the first of its kind in the next: the longest without a session first, one never run before all
    row = [{"cells": c, "tag": c} for c in ("w", "x", "y", "z")]
    row[3]["every_week"] = True
    ago = lambda days, c: (now - datetime.timedelta(days=days), "s-" + c)  # noqa: E731
    order = dj.plan_left(sched, {"split": sx["split"], "extra_cells": row}, [ago(8, "w"), ago(8, "z"), ago(15, "y")],
                         {"s-" + c: c for c in "wyz"}, monday)["extras"]
    ok(order == ["z", "x", "y", "w"], f"plan_left: the lists of every week, then those that waited longest ({order})")

    # the week count in auto: a device with runs left is a candidate and its report names them
    with open(os.path.join(tmp, "state", "devices.txt"), "w") as fh:
        fh.write("FAKE-X\nFAKE-Y\n")
    real_pgrep = dj.pgrep
    dj.pgrep = lambda pattern: []

    def row(tag, **ago):
        t = (now - datetime.timedelta(**ago)).astimezone(datetime.timezone.utc)
        return {"campaign": camp(tag), "platform": "android", "timestamp": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "device": "FakeX"}
    states = []
    for rows in ([row("h1", minutes=30)], [row("h1", minutes=30), row("h2", minutes=20), row("x", minutes=10)],
                 [row("slot", minutes=30)], [row("byhand", minutes=30)]):
        k, _, rep = dj.resolve_device(sched, "auto", now=now, rows=rows, admitted={}, retakes={}, skip=set(),
                                      session_cells=names)
        states.append((k, rep[0]["state"], rep[0]["detail"]))
    ok(states[0][:2] == ("sx", "candidate") and states[0][2].endswith("; h2, x pending this week")
       and states[1][1] == "done" and states[2][:2] == ("sx", "candidate") and states[3][1] == "done",
       f"resolve_device: half h1 admitted this week = still a candidate, h2 and x named; every run = done; a --cells "
       f"slot session = still a candidate; a hand run = done ({states})")

    # the job logs the estimate reads lengths from: the anchors 10 min, the whole set 8 h, h1 1 min, h2 4 h, x 3 h
    def history_log(key):
        t, lines = D(2026, 10, 1, 2, 0), []
        for f, minutes in (("matrices/anchors.cells", 10), (setf, 480), (h1, 1), (h2, 240), (xf, 180)):
            lines.append(f"[{t:%Y-%m-%d %H:%M:%S}] $ gtimeout --kill-after=60 9000 /x/bench matrix {f} --platform "
                         f"android --campaign c   env: ")
            t += datetime.timedelta(minutes=minutes)
            lines.append(f"[{t:%Y-%m-%d %H:%M:%S}] bench matrix exit 0")
        with open(os.path.join(dj.LOG_DIR, f"2026-10-01-{key}.log"), "w") as fh:
            fh.write("\n".join(lines) + "\n")
    for k in ("sx", "sw", "sy"):
        history_log(k)

    def at_hhmm(**ahead):
        return (datetime.datetime.now() + datetime.timedelta(**ahead)).strftime("%H:%M")

    def dry(dev_key, dev, release_by, **kw):
        args = argparse.Namespace(suffix=None, dry_run=True, cells=None, part=None, release_by=release_by,
                                  started_at=datetime.datetime.now(), **kw)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                code, reason, _, dirs = dj.attempt(dict(sched, devices={dev_key: dev}), dev_key, dev, 1, args)
        except dj.TooLate as e:
            return "late", str(e), [], buf.getvalue()
        return code, reason, dirs, buf.getvalue()

    def matrix(text, f):
        return any(f"bench matrix {f} --platform android" in ln for ln in text.splitlines())
    real_rows, real_adm, real_cells = dj.load_rows, dj.load_admission, dj.load_session_cells
    dj.load_rows, dj.load_admission, dj.load_session_cells = (lambda path=None: []), (lambda: {}), (lambda: {})
    dj.HOLD_KEEPER = None
    try:
        # a dry run: anchor ~20 min, h1 ~10 min, h2 4 h fit in 5 h; x (3 h) does not (h2 and x follow a payload
        # run: their start test adds hold_eta.CAP_WAIT_S, 5 min)
        by = at_hhmm(hours=5)      # once: the minute can turn while the job plans
        code, reason, dirs, text = dry("sx", sx, by)
        day = os.path.basename(dirs[0])[:10] if dirs else ""
        base = f"{day}-dashboard-v1-sx"
        cut_line = next((ln for ln in text.splitlines() if "x (~3h05m) would end" in ln), "")
        ok(code == dj.EXIT_OK and matrix(text, h1) and matrix(text, h2) and not matrix(text, xf)
           and f"skipping {xf}: release_by " in cut_line
           and f"not started, {dj.later_words(sched, 'sx')}; a shorter run after it goes on [dry-run]" in cut_line
           and dirs == [f"results/raw/{base}-{t}-android" for t in ("anchor", "h1", "h2")]
           and reason.endswith("release_by " + by + f": not started, {dj.later_words(sched, 'sx')}: x"),
           f"a dry run with release_by 5 h ahead: h1 and h2 run, x is not started (the cut line, the dirs, the reason: "
           f"{cut_line.strip()[:150]}; {reason})")
        eta_line = next((ln for ln in text.splitlines() if "the hold would read expected_release" in ln), "")
        ok("x not started, left for a later firing" in eta_line and " x ~" not in eta_line,
           f"the hold's estimate ends with the runs before the cut and names x: {eta_line.strip()[-120:]}")
        # a run that does not fit is passed over, a shorter one after it runs: 4 h 25 min hold h1 and x, not h2 behind h1
        by = at_hhmm(hours=4, minutes=25)
        code, reason, dirs, text = dry("sx", sx, by)
        eta_line = next((ln for ln in text.splitlines() if "the hold would read expected_release" in ln), "")
        ok(code == dj.EXIT_OK and matrix(text, h1) and matrix(text, xf) and not matrix(text, h2)
           and reason.endswith(f"release_by {by}: not started, {dj.later_words(sched, 'sx')}: h2")
           and "h2 not started, left for a later firing" in eta_line and "x ~3h05m" in eta_line,
           f"release_by 4 h 25 min ahead: h2 (4 h) is passed over and x (3 h) runs; the reason and the hold's estimate say so "
           f"({reason}; {eta_line.strip()[-160:]})")
        # the whole set gives way to its halves: free 60 GB above storage_gb_full 28 runs the set whole, 8 h
        sw = dict(sx, storage_gb_full=28, hold=os.path.join(rdir, "hold_w"))
        code, reason, dirs, text = dry("sw", sw, at_hhmm(hours=5))
        ok(code == dj.EXIT_OK and "running its storage halves instead" in text and matrix(text, h1)
           and not matrix(text, setf) and "running 2 halves with model rotation: the whole set would end past" in text,
           f"the whole set (~8 h) would end past release_by: the halves run instead (exit {code}, {reason})")
        code, reason, dirs, text = dry("sw", sw, "none")
        ok(code == dj.EXIT_OK and matrix(text, setf) and not matrix(text, h1) and "release_by" not in text,
           "--release-by none: the whole set, no release_by line")
        # nothing fits: TooLate before the hold
        code, why, dirs, text = dry("sx", sx, at_hhmm(minutes=10))
        ok(code == "late" and "nothing started" in why and "bench matrix" not in text,
           f"release_by 10 min ahead: the anchor phase and h1 do not fit — TooLate before the hold, no run ({why})")
        # carry-over: h1 admitted this week -> h2 and x run, nothing else
        dj.load_rows = lambda path=None: [row("h1", minutes=30)]
        dj.load_session_cells = lambda: {camp("h1"): h1}
        code, reason, dirs, text = dry("sx", sx, "none")
        ok(code == dj.EXIT_OK and "the week's plan: h2, x left by this week's earlier sittings" in text
           and matrix(text, h2) and matrix(text, xf) and not matrix(text, h1) and not matrix(text, setf)
           and "running the halves this week's earlier sittings left (h2), with model rotation" in text,
           f"the week's next sitting runs what is left (h2, x), not h1, not the whole set (exit {code})")
    finally:
        dj.load_rows, dj.load_admission, dj.load_session_cells = real_rows, real_adm, real_cells

    # auto passes a device whose release_by leaves no room over for the next candidate, and polls it no more
    sy = dict(sx, identifier="FakeY", serial="FAKE-Y", hold=os.path.join(rdir, "hold_y"))
    sched_auto = os.path.join(rdir, "schedule-auto.json")
    with open(sched_auto, "w") as fh:
        json.dump(dict(sched, devices={"sx": dict(sx, release_by=at_hhmm(minutes=10)), "sy": sy}), fh)
    real_rows, real_adm, real_cells = dj.load_rows, dj.load_admission, dj.load_session_cells
    dj.load_rows, dj.load_admission, dj.load_session_cells = (lambda path=None: []), (lambda: {}), (lambda: {})

    def job(sched_path, *argv):
        buf = io.StringIO()
        saved = sys.argv
        sys.argv = ["dashboard_job.py", *argv, "--schedule", sched_path]
        try:
            with contextlib.redirect_stdout(buf):
                code = dj.main()
        finally:
            sys.argv = saved
        return code, buf.getvalue().splitlines()
    try:
        code, lines = job(sched_auto, "auto", "--dry-run", "--no-ddp", "--no-retake")
    finally:
        dj.load_rows, dj.load_admission, dj.load_session_cells = real_rows, real_adm, real_cells
    i_late = next((i for i, ln in enumerate(lines) if "TOO LATE: release_by" in ln), None)
    i_sy = next((i for i, ln in enumerate(lines) if "auto chose sy" in ln), None)
    rep = [ln for ln in lines if ln.split("] ", 1)[-1].strip().startswith("sx ")]
    ok(code == dj.EXIT_OK and i_late is not None and i_sy is not None and i_late < i_sy
       and any("waiting" in ln and "release_by" in ln for ln in rep),
       f"auto: sx's release_by 10 min ahead leaves no room — passed over (waiting), sy chosen (exit {code})")

    # a real sitting in a temp ROOT (fake bench, hold tool, adb): h1 runs, h2 would end past release_by 2 h ahead
    froot = os.path.join(tmp, "rb-root")
    os.makedirs(os.path.join(froot, "results", "raw"))
    os.makedirs(os.path.join(froot, "matrices"))
    open(os.path.join(froot, "matrices", "anchors.cells"), "w").close()     # main() starts no sitting without the file
    with open(os.path.join(froot, "bench"), "w") as fh:
        fh.write(FAKE_MATRIX_BENCH)
    os.chmod(os.path.join(froot, "bench"), 0o755)
    cli = os.path.join(rdir, "hold_cli.py")
    with open(cli, "w") as fh:
        fh.write(FAKE_HOLD_CLI)
    gt = os.path.join(tmp, "bin", "gtimeout")   # GNU coreutils' name on macOS; CI has none
    with open(gt, "w") as fh:
        fh.write("#!/bin/sh\nshift 2\nexec \"$@\"\n")
    os.chmod(gt, 0o755)
    sched_real = os.path.join(rdir, "schedule-real.json")
    with open(sched_real, "w") as fh:
        json.dump(dict(sched, hold_cli=cli, devices={"sx": sx}), fh)
    made = []

    def rows_now(path=None):
        """the summary's rows of the payload dirs the fake bench made (a record each, now)"""
        out = []
        for d in sorted(os.listdir(os.path.join(froot, "results", "raw"))):
            if "-anchor-" not in d and os.path.exists(os.path.join(froot, "results", "raw", d, "SESSION.json")):
                t = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                out.append({"campaign": f"results/raw/{d}", "platform": "android", "timestamp": t, "device": "FakeX",
                            "runtime": "llama.cpp", "model_id": "m/A", "task": "short-chat"})
        return out
    real = (dj.ROOT, dj.load_rows, dj.load_admission, dj.admit, dj.rows_not_run)
    dj.ROOT, dj.load_rows, dj.load_admission = froot, rows_now, (lambda: {})
    dj.admit = lambda schedule, dev, rel, platform, sitting=(): (True, "anchor nominal (selftest)", {"anchors": []})
    dj.rows_not_run = lambda *a: []     # the fake bench writes no records
    try:
        free, after_phone = [], dj.after_phone
        dj.after_phone = lambda more=False: (free.append(dj.device_lock_holder("sx") is None), after_phone(more=more))[1]
        try:
            code1, lines1 = job(sched_real, "sx", "--once", "--no-post", "--no-retake", "--release-by", at_hhmm(hours=2))
        finally:
            dj.after_phone = after_phone
        ok(free == [True], "the phone's lock is free before the steps that wait for this host's measurement window: another list can begin")
        calls1 = open(os.path.join(froot, "calls.txt")).read().split("\n")
        hold_gone = not os.path.exists(sx["hold"])
        hold_calls = open(sx["hold"] + ".calls").read().split()
        led = open(os.path.join(dj.LOG_DIR, "ledger.tsv")).read().splitlines()[-1].split("\t")
        day = os.path.basename(led[3])[:10]
        base = f"{day}-dashboard-v1-sx"
        s1 = json.load(open(os.path.join(froot, "results", "raw", f"{base}-h1-android", "SESSION.json")))
        post = next((ln for ln in lines1 if "post: $ " in ln), "")
        made = [c.split()[0] for c in calls1 if c]
        ok(code1 == dj.EXIT_OK and made == ["matrices/anchors.cells", h1] and hold_gone and hold_calls == ["acquire", "release"]
           and led[2:5] == ["sx", f"results/raw/{base}-h1-android", "OK"]
           and led[5].endswith(f"not started, {dj.later_words(sched, 'sx')}: h2, x")
           and s1.get("release_by") and s1.get("cells") == f"results/raw/{base}-h1-android/list.cells"
           and dj.load_session_cells().get(f"results/raw/{base}-h1-android") == h1
           and post.endswith(f" {dj.POST} results/raw/{base}-anchor-android results/raw/{base}-h1-android   "
                             "[--no-post: printed, not run; a person runs it after review]"),
           f"a real sitting: the anchor phase and h1 run, h2 (~4 h) is not started, the hold is given back, the ledger "
           f"reason names h2 and x, SESSION.json carries release_by, the post is over anchor + h1 (exit {code1}; {made}; "
           f"{led[5][-80:]})")
        # the next sitting runs what is left; on the same day it takes the next free campaign name (-r2)
        code2, lines2 = job(sched_real, "sx", "--once", "--no-post", "--no-retake", "--release-by", "none")
        dj._unlock(".job.lock.sx")
        calls2 = [c.split() for c in open(os.path.join(froot, "calls.txt")).read().split("\n") if c][len(made):]
        day2 = calls2[0][1][:10] if calls2 else ""
        base2 = f"{day2}-dashboard-v1-sx" + ("-r2" if day2 == day else "")
        ok(code2 == dj.EXIT_OK and [c[0] for c in calls2] == ["matrices/anchors.cells", h2, xf]
           and [c[1] for c in calls2] == [f"{base2}-anchor", f"{base2}-h2", f"{base2}-x"]
           and any("is on disk from an earlier" in ln for ln in lines2) == (day2 == day),
           f"the next sitting runs h2 and x only, under {base2}: {calls2}")
        k, _, rep = dj.resolve_device(dict(sched, devices={"sx": sx}), "auto", rows=rows_now(), admitted={},
                                      retakes={}, skip=set())
        ok(rep[0]["state"] == "done", f"after both sittings the week is done: {rep[0]['state']} ({rep[0]['detail']})")
    finally:
        dj.ROOT, dj.load_rows, dj.load_admission, dj.admit, dj.rows_not_run = real
        dj.pgrep, dj.NO_POST = real_pgrep, False
        for s in ("FAKE-X", "FAKE-Y"):
            lock = os.path.join(dj.ANDROID_LOCK_DIR, f"edge-llm-bench-android-{s}.lock")
            if os.path.exists(lock):
                os.remove(lock)



def gate_deadline_cases(tmp, dj):
    """The gate's re-runs under release_by (design §11, since 2026-11-02, when the Galaxy S26 gave its hold back at
    08:07:52 after two re-runs that followed b1's last round): the Android runner starts a block re-run only when it
    ends by release_by less hold_eta.GATE_RESERVE_S (BENCH_GATE_DEADLINE) and defers the others, their capture
    quarantined, the row in GATE_DEFERRED.txt; the hold's estimate counts the gate's re-runs up to that time; the start
    test counts a run's rounds (and CAP_WAIT_S after a payload run); the week counts a deferred cell as not done and
    the device's next sitting takes it first, in its rerun run."""
    import types
    import time as real_time
    import hold_eta
    print("--- the gate under release_by: the 2026-11-02 S26 b1 timeline through the runner, the estimate, the start "
          "test, the week's rerun run")
    D = datetime.datetime
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import run_campaign as rc

    cpu_cells = os.path.join(tmp, "cpu.cells")
    with open(cpu_cells, "w") as fh:
        for opt in ("", "ynnpack=0", "ynnpack=1"):
            fh.write(f"android litert-lm org/m short-chat backend=cpu engine-build=a {opt} runs=1\n")
    labels = [rc.launch_label(c) for c in rc.parse_cells(cpu_cells)[1]]
    planned = [row.label for row in hold_eta.stage_rows(cpu_cells, "android", None)]
    sitting = hold_eta.Sitting()
    sitting.feed("[2026-11-02 07:00:00] $ gtimeout --kill-after=60 600 bench matrix cpu.cells --platform android")
    for label, seconds in zip(labels, (0, 10, 30)):
        sitting.feed(f"=== {label} (07:00:{seconds:02d})")
    sitting.feed("[2026-11-02 07:01:00] bench matrix exit 0")
    ok(labels == planned and len(set(labels)) == 3 and labels[0] == "litert-lm/cpu org/m short-chat"
       and sitting.own_lengths() == {(label, 1): [elapsed] for label, elapsed in zip(labels, (10, 20, 30))},
       "hold ETA plans and times the three Android LiteRT-LM CPU arms separately")

    # 1. the runner fed the 2026-11-02 Galaxy S26 b1 timeline: round 3/3 over at 07:45:16 (the first re-run's launch
    # at 07:48:16 less the 180 s cooldown), two cells flagged; the launches it timed for them that morning (the
    # launch line to its record's time, results/raw/2026-11-02-dashboard-v1-s26-b1-android: short-chat 28 / 60 / 38 s,
    # long-context 163 / 245 / 160 s, its third launch 07:42:33 -> 07:45:13)
    anchors, payload, _ = rc.parse_cells(os.path.join(HOLD_ETA_DATA, "matrices", "dashboard-text-v1-android-b1.cells"))
    short = next(c for c in payload if c["runtime"] == "llama.cpp" and c["task"] == "short-chat")
    long_ = next(c for c in payload if c["runtime"] == "llama.cpp" and c["task"].startswith("long-context"))
    for c in (short, long_):     # that morning a re-run rested 180 s before it and 120 s between its runs, whatever the row asked
        ok(c["opts"].pop("cooldown") == "300", f"{rc.cell_id(c)}: the row asks for 300 s")
    clock = [D(2026, 11, 2, 7, 45, 16).timestamp()]
    ran = []
    saved = (rc.time, rc.gate_verdict, rc.cell_records, rc.run_cell_once, rc.wait_nominal, dict(rc.LAUNCH_WALL))
    rc.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                                    strftime=real_time.strftime, localtime=real_time.localtime)
    rc.LAUNCH_WALL.clear()
    rc.LAUNCH_WALL.update({rc.cell_id(short, True): [28.0, 60.0, 38.0], rc.cell_id(long_, True): [163.0, 245.0, 160.0]})
    first = {rc.cell_id(short): "COLLAPSE 23", rc.cell_id(long_): "COLLAPSE 34"}
    rc.gate_verdict = lambda cell, out_dir, runs, previous=(): ("OK" if any(r[0] == rc.cell_id(cell) for r in ran)
                                                                else first[rc.cell_id(cell)])
    rc.cell_records = lambda cell, out_dir: []
    rc.wait_nominal = lambda out_dir: "nominal"

    def fake_run(cell, out_dir, runs, *a, **k):
        ran.append((rc.cell_id(cell), runs, D.fromtimestamp(clock[0])))
        clock[0] += 288   # the short-chat block that morning: 07:48:16 -> 07:53:04
        return 0
    rc.run_cell_once = fake_run
    gout = os.path.join(tmp, "gate-deadline-out")
    os.makedirs(gout)
    deadline = D(2026, 11, 2, 8, 0).timestamp() - hold_eta.GATE_RESERVE_S
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc.apply_gate(short, gout, 3, deadline=deadline)
            rc.apply_gate(long_, gout, 3, deadline=deadline)
    finally:
        rc.time, rc.gate_verdict, rc.cell_records, rc.run_cell_once, rc.wait_nominal = saved[:5]
        rc.LAUNCH_WALL.clear()
        rc.LAUNCH_WALL.update(saved[5])
    said = buf.getvalue()
    deferred_txt = open(os.path.join(gout, "GATE_DEFERRED.txt")).read() if os.path.exists(
        os.path.join(gout, "GATE_DEFERRED.txt")) else ""
    end = D.fromtimestamp(clock[0])
    ok(ran == [(rc.cell_id(short), 3, D(2026, 11, 2, 7, 48, 16))] and end == D(2026, 11, 2, 7, 53, 4)
       and "gate: COLLAPSE 23 — quarantine + cooldown 180s, re-run once" in said
       and "gate: COLLAPSE 34 — quarantined, re-run deferred: ~19 min would end 08:12:19, past the deadline 07:58:00"
       in said and deferred_txt.count("\n") == 1
       and deferred_txt.startswith(f"GATE_DEFERRED {rc.cell_id(long_, True)} verdict=COLLAPSE 34 ")
       and deferred_txt.rstrip("\n").endswith("row=" + long_["row"]),
       f"2026-11-02 S26 b1 through the runner, deadline 07:58: the short-chat re-run (~10 min counted) runs 07:48:16 "
       f"-> 07:53:04, the long-context one (~19 min counted) would end 08:12:19 and is deferred, its row in "
       f"GATE_DEFERRED.txt; "
       f"the runner's last line {end:%H:%M:%S} where the hold went back at 08:07:52 ({ran})")
    # without a deadline the gate re-runs as it always has
    ran.clear()
    clock[0] = D(2026, 11, 2, 7, 45, 16).timestamp()
    rc.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                                    strftime=real_time.strftime, localtime=real_time.localtime)
    rc.LAUNCH_WALL.update({rc.cell_id(short, True): [60.0], rc.cell_id(long_, True): [245.0]})
    rc.gate_verdict = lambda cell, out_dir, runs, previous=(): ("OK" if any(r[0] == rc.cell_id(cell) for r in ran)
                                                                else first[rc.cell_id(cell)])
    rc.cell_records, rc.wait_nominal, rc.run_cell_once = (lambda cell, out_dir: []), (lambda out_dir: "nominal"), fake_run
    gout2 = os.path.join(tmp, "gate-deadline-out2")
    os.makedirs(gout2)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rc.apply_gate(short, gout2, 3, deadline=rc.GATE_DEADLINE)
            rc.apply_gate(long_, gout2, 3, deadline=None)
    finally:
        rc.time, rc.gate_verdict, rc.cell_records, rc.run_cell_once, rc.wait_nominal = saved[:5]
        rc.LAUNCH_WALL.clear()
        rc.LAUNCH_WALL.update(saved[5])
    ok(rc.GATE_DEADLINE == float("inf") and [r[0] for r in ran] == [rc.cell_id(short), rc.cell_id(long_)]
       and not os.path.exists(os.path.join(gout2, "GATE_DEFERRED.txt")),
       "no BENCH_GATE_DEADLINE (and an anchor row's gate, deadline None): both cells re-run, nothing deferred")

    # 2. the hold's estimate over that sitting's log, its b1 tail as the runner prints it now (testdata README)
    with open(os.path.join(HOLD_ETA_DATA, "history-s26-before-2026-11-02.json")) as fh:
        lengths = json.load(fh)
    halves = [{"cells": f"matrices/dashboard-text-v1-android-{h}.cells"} for h in ("a", "b1", "b2")]
    sched26 = {"anchors": "matrices/anchors.cells", "cells": "matrices/dashboard-text-v1.cells",
               "devices": {"s26": {"platform": "android", "expected_hours": 10.3, "split": halves, "extra_cells": [
                   {"cells": "matrices/dashboard-ortgenai-v1-android-ort.cells"},
                   {"cells": "matrices/dashboard-npu-v1-android-s26-short.cells", "tag": "npu"}]}}}
    log1102 = os.path.join(HOLD_ETA_DATA, "2026-11-02-s26-job-log.txt")
    dl = D(2026, 11, 2, 8, 0)
    rows, released = hold_eta.replay(log1102, "s26", sched26, lengths, halves=True, cells_root=HOLD_ETA_DATA,
                                     deadline=dl)
    b1_start = D(2026, 11, 2, 5, 34, 35)
    late = [r for r in rows if r[2] > dl - datetime.timedelta(seconds=hold_eta.GATE_RESERVE_S)]
    aheads = [r for r in rows if r[1].startswith("gate ahead: llama.cpp unsloth/Qwen3-4B-GGUF")]
    defer_row = next((r for r in rows if "re-run deferred" in r[1]), None)
    ok(released == D(2026, 11, 2, 7, 53, 16) and rows and not late and len(aheads) == 2
       and all("only one that ends by 07:58" in r[3] or "only when the re-run ends by 07:58" in r[3]
               for r in rows if b1_start <= r[0] < D(2026, 11, 2, 7, 45))
       and defer_row is not None and "1 deferred (release_by)" in defer_row[3]
       and abs((defer_row[2] - defer_row[0]).total_seconds()) < 60
       and all("b2, ort, npu not started" in r[3] for r in rows if r[0] >= b1_start),
       f"2026-11-02 S26, b1's tail as the runner prints it now: no estimate past 07:58 at any mark "
       f"(the old one read 08:05 at 07:24:50 and 08:19 at 07:45:23), the deferral read as resolved, b2 / ort / npu "
       f"named as left; the hold back at {released:%H:%M:%S}" if released else "2026-11-02 replay: no release")
    # 3. the lengths it leaves: a run's rounds apart from its gate re-runs; the start test counts the rounds
    hdir = os.path.join(tmp, "gate-deadline-logs")
    os.makedirs(hdir)
    shutil.copy(log1102, os.path.join(hdir, "2026-11-02-s26.log"))
    h = hold_eta.history(hdir, "s26")
    rnd = {k.split("|", 1)[1]: v[0] for k, v in h["rounds"].items()}
    whole = {k.split("|", 1)[1]: v[0] for k, v in h["stages"].items()}
    b1f, af = halves[1]["cells"], halves[0]["cells"]
    # b1 05:34:35 -> round 3/3 07:45:16 -> exit 07:53:14; a 02:11:11 -> 05:23:52 (its re-run's launch 05:26:52) -> 05:34:34
    ok((rnd.get(b1f), whole.get(b1f), rnd.get(af), whole.get(af)) == (7841.0, 8319.0, 11561.0, 12203.0),
       f"history: b1's rounds 2h10m41s of its 2h18m39s (one re-run, one deferred), a's 3h12m41s of 3h23m23s "
       f"(seconds: rounds {[rnd.get(b1f), rnd.get(af)]}, whole {[whole.get(b1f), whole.get(af)]})")
    stages = hold_eta.plan_stages([("matrix", "matrices/anchors.cells", "anchor"), ("matrix", af, "a"),
                                   ("matrix", b1f, "b1")], sched26["devices"]["s26"], "s26", h, root=HOLD_ETA_DATA)
    # the lengths as they are: what the second reply of a launch adds to them is scripts/test_launch_replies.py's
    for st in stages:
        st.replies = {}
    sit = hold_eta.Sitting(stages, {k: v for k, v in h.items() if k not in ("replies", "passes")}, deadline=dl)
    sa, sb = sit.start_length(stages[1]), sit.start_length(stages[2])
    cb = sit.stage_split(stages[2], D.now(), {})[0]
    ok(abs(sa - max(sit.stage_split(stages[1], D.now(), {})[0], 11561.0)) < 61
       and abs(sb - (max(cb, 7841.0) + hold_eta.CAP_WAIT_S)) < 61 and sb < whole[b1f] + hold_eta.CAP_WAIT_S,
       f"start test: a (after the anchor phase) its rounds ~{sa / 60:.0f} min; b1 (after a) its rounds and "
       f"{hold_eta.CAP_WAIT_S // 60} min for the CPU cap ~{sb / 60:.0f} min, not its whole length with the re-runs")

    # a re-run rests as long as its row asks (cooldown=), at least the gate's 180 s; while it rests, what is over comes off
    rest_cells = os.path.join(tmp, "rests.cells")
    with open(rest_cells, "w") as fh:
        fh.write("android llama.cpp m/A short-chat cooldown=300\nandroid llama.cpp m/B short-chat\n")
    st = hold_eta.plan_stages([("matrix", rest_cells, "x")], {"expected_hours": 1}, "s26", h)[0]
    sit, now, gates = hold_eta.Sitting([st], h), D(2026, 12, 23, 5, 0), []
    st.start, st.in_gate = now - datetime.timedelta(hours=1), True
    for label, line, ago in (("llama.cpp m/B short-chat", None, 0), ("llama.cpp m/A short-chat", None, 0),
                             ("llama.cpp m/A short-chat", "gate: HOT light — quarantine + cooldown 300s, re-run once", 100),
                             ("llama.cpp m/A short-chat", "gate: HOT light — quarantine + cooldown 300s, re-run once", 900),
                             ("llama.cpp m/B short-chat", "gate: HOT light — quarantine + cooldown 180s, re-run once", 900)):
        st.gate, st.announced, st.cooled = [label], 0, []
        if line:
            sit.current, sit.clock = st, now - datetime.timedelta(seconds=ago)
            sit.feed(line)
        gates.append(sit.stage_split(st, now, {})[1])
    ok([g - gates[0] for g in gates[1:]] == [480.0, 380.0, 180.0, -180.0],
       f"a re-run of a row with cooldown=300 counts 300 s of rest, any other 180, and 120 s more for each of its three launches ({[g - gates[0] for g in gates[1:]]})")

    # 4. the week: a deferred row is not done until a later admitted session carries it without deferring it again
    gdir = os.path.join(tmp, "gate-week")
    os.makedirs(gdir)

    def cells(name, *lines):
        path = os.path.join(gdir, name)
        with open(path, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        return path
    anchor = "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf"
    rowA, rowB = "android llama.cpp m/A short-chat", "android llama.cpp m/B short-chat"
    setf = cells("g-set.cells", anchor, rowA, rowB, "android llama.cpp m/C short-chat")
    h1 = cells("g-set-android-h1.cells", anchor, rowA, rowB)
    h2 = cells("g-set-android-h2.cells", anchor, "android llama.cpp m/C short-chat")
    xf = cells("g-x-android-x.cells", anchor, "android llama.cpp m/D short-chat")
    sz = {"platform": "android", "display": "Fake Z", "identifier": "FakeZ", "serial": "FAKE-Z", "cpu_mask": "",
          "hold": os.path.join(gdir, "hold_z"), "storage_gb_full": 100, "timeout_hours": 6,
          "split": [{"cells": h1, "min_free_gb": 1}, {"cells": h2, "min_free_gb": 2}],
          "extra_cells": [{"cells": xf, "tag": "x", "min_free_gb": 3, "timeout_hours": 1}]}
    sched = {"anchors": "matrices/anchors.cells", "cells": setf, "devices": {"sz": sz}}
    now = D.now().astimezone()
    monday = dj.week_start(now)
    t1 = max(now - datetime.timedelta(hours=3), monday + datetime.timedelta(minutes=1))
    t2 = max(now - datetime.timedelta(hours=1), t1 + datetime.timedelta(minutes=1))
    c1, c2 = "results/raw/2026-01-05-dashboard-v1-sz-h1-android", "results/raw/2026-01-05-dashboard-v1-sz-r2-rerun-android"
    names = {c1: h1, c2: "logs/x/rerun.cells"}

    def left(sessions, gate):
        return dj.plan_left(sched, sz, sorted(sessions, reverse=True), names, monday, gate)
    got = {"deferred": left([(t1, c1)], {c1: {"deferred": [rowA]}}),
           "carried": left([(t1, c1), (t2, c2)], {c1: {"deferred": [rowA]}, c2: {"carries": [rowA]}}),
           "again": left([(t1, c1), (t2, c2)], {c1: {"deferred": [rowA]}, c2: {"carries": [rowA], "deferred": [rowA]}}),
           "last week": left([(monday - datetime.timedelta(hours=5), c1)], {c1: {"deferred": [rowA]}}),
           "hand": left([(t1, c1), (t2, "results/raw/2026-01-05-dashboard-v1-sz-byhand-android")],
                        {c1: {"deferred": [rowA]}})}
    home = {n: got[n].pop("rerun_home", {}).get(rowA, ("",))[0] for n in ("deferred", "again")}     # the list the row was left open in
    ok(got["deferred"] == {"set": [h2], "extras": [xf], "rerun": [rowA]} and home == {"deferred": h1, "again": h1}
       and got["carried"] == {"set": [h2], "extras": [xf]} and got["again"] == got["deferred"]
       and "rerun" not in got["last week"] and got["hand"] == {"set": None, "extras": []}
       and dj.left_tags(sz, got["deferred"]) == ["rerun", "h2", "x"],
       f"plan_left: a row the gate deferred this week is left (rerun) until a later session carries it; deferred "
       f"again, it stays; last week's, or a week with a hand run, leaves none ({got})")
    rows_t = [{"campaign": c1, "platform": "android", "device": "FakeZ",
               "timestamp": t1.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
              {"campaign": "results/raw/2026-01-05-dashboard-v1-sz-h2-android", "platform": "android", "device": "FakeZ",
               "timestamp": t1.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
              {"campaign": "results/raw/2026-01-05-dashboard-v1-sz-x-android", "platform": "android", "device": "FakeZ",
               "timestamp": t1.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}]
    names3 = {c1: h1, "results/raw/2026-01-05-dashboard-v1-sz-h2-android": h2,
              "results/raw/2026-01-05-dashboard-v1-sz-x-android": xf}
    with open(os.path.join(tmp, "state", "devices.txt"), "w") as fh:
        fh.write("FAKE-Z\n")
    real_pgrep = dj.pgrep
    dj.pgrep = lambda pattern: []
    try:
        k, _, rep = dj.resolve_device(sched, "auto", now=now, rows=rows_t, admitted={}, retakes={}, skip=set(),
                                      session_cells=names3, session_gate={c1: {"deferred": [rowA]}})
        k2, _, rep2 = dj.resolve_device(sched, "auto", now=now, rows=rows_t, admitted={}, retakes={}, skip=set(),
                                        session_cells=names3, session_gate={})
    finally:
        dj.pgrep = real_pgrep
    ok(k == "sz" and rep[0]["state"] == "candidate" and rep[0]["detail"].endswith("; rerun pending this week")
       and rep2[0]["state"] == "done",
       f"resolve_device: every run of the plan admitted and a deferred cell left = a candidate, the rerun named; none "
       f"deferred = done ({rep[0]['detail']}; {rep2[0]['state']})")

    # 5. a real sitting in a temp ROOT (fake bench, hold tool, adb): the runner defers m/A in h1; the next sitting
    # runs it first in its rerun run (anchor row + m/A), then the rest of the week
    froot = os.path.join(tmp, "gate-root")
    os.makedirs(os.path.join(froot, "results", "raw"))
    os.makedirs(os.path.join(froot, "matrices"))
    open(os.path.join(froot, "matrices", "anchors.cells"), "w").close()     # main() starts no sitting without the file
    with open(os.path.join(froot, "bench"), "w") as fh:
        fh.write(FAKE_MATRIX_BENCH)
    os.chmod(os.path.join(froot, "bench"), 0o755)
    cli = os.path.join(gdir, "hold_cli.py")
    with open(cli, "w") as fh:
        fh.write(FAKE_HOLD_CLI)
    sched_path = os.path.join(gdir, "schedule.json")
    with open(sched_path, "w") as fh:
        json.dump(dict(sched, hold_cli=cli), fh)
    t, lines = D(2026, 10, 1, 2, 0), []
    for f, minutes in (("matrices/anchors.cells", 10), (setf, 480), (h1, 60), (h2, 240), (xf, 180)):
        lines.append(f"[{t:%Y-%m-%d %H:%M:%S}] $ gtimeout --kill-after=60 9000 /x/bench matrix {f} --platform "
                     f"android --campaign c   env: ")
        t += datetime.timedelta(minutes=minutes)
        lines.append(f"[{t:%Y-%m-%d %H:%M:%S}] bench matrix exit 0")
    with open(os.path.join(dj.LOG_DIR, "2026-10-01-sz.log"), "w") as fh:
        fh.write("\n".join(lines) + "\n")

    def rows_now(path=None):
        out = []
        for d in sorted(os.listdir(os.path.join(froot, "results", "raw"))):
            if "-anchor-" not in d and os.path.exists(os.path.join(froot, "results", "raw", d, "SESSION.json")):
                stamp = D.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                out.append({"campaign": f"results/raw/{d}", "platform": "android", "timestamp": stamp,
                            "device": "FakeZ", "runtime": "llama.cpp", "model_id": "m/B", "task": "short-chat"})
        return out

    def job(*argv):
        buf = io.StringIO()
        saved_argv = sys.argv
        sys.argv = ["dashboard_job.py", *argv, "--schedule", sched_path]
        try:
            with contextlib.redirect_stdout(buf):
                code = dj.main()
        finally:
            sys.argv = saved_argv
        dj._unlock(".job.lock.sz")
        return code, buf.getvalue().splitlines()
    real = (dj.ROOT, dj.load_rows, dj.load_admission, dj.admit, dj.pgrep, dj.rows_not_run)
    dj.ROOT, dj.load_rows, dj.load_admission = froot, rows_now, (lambda: {})
    dj.admit = lambda schedule, dev, rel, platform, sitting=(): (True, "anchor nominal (selftest)", {"anchors": []})
    # the fake bench writes no records: only the rows with a reason are listed
    dj.rows_not_run = lambda *a, _made=real[-1]: _made(*a[:6])
    dj.pgrep = lambda pattern: []
    os.environ["FAKE_DEFER_ROW"] = rowA
    try:
        hhmm = (D.now() + datetime.timedelta(hours=2)).strftime("%H:%M")
        code1, lines1 = job("sz", "--once", "--no-post", "--no-retake", "--release-by", hhmm)
        os.environ.pop("FAKE_DEFER_ROW", None)
        calls1 = [c.split() for c in open(os.path.join(froot, "calls.txt")).read().split("\n") if c]
        day = calls1[0][1][:10]
        base = f"{day}-dashboard-v1-sz"
        s1 = json.load(open(os.path.join(froot, "results", "raw", f"{base}-h1-android", "SESSION.json")))
        dl_line = next((ln for ln in lines1 if "the gate starts a block re-run only when it ends by" in ln), "")
        ok(code1 == dj.EXIT_OK and [c[0] for c in calls1] == ["matrices/anchors.cells", h1]
           and all(len(c) == 3 and c[2].startswith("deadline=") for c in calls1)
           and [(d["row"], d["why"]) for d in s1.get("not_run", [])] == [(rowA, "gate-deferred")]
           and any("gate: 1 re-run deferred at release_by" in ln for ln in lines1) and dl_line,
           f"sitting 1 (release_by 2 h ahead): anchor + h1 run with BENCH_GATE_DEADLINE, the runner defers m/A, "
           f"h1's SESSION.json names it (not_run) and the log says so (exit {code1}; {calls1}; "
           f"{dl_line.split('] ', 1)[-1][:90]})")
        k3, _, rep3 = dj.resolve_device(sched, "auto", rows=rows_now(), admitted={}, retakes={}, skip=set())
        code2, lines2 = job("sz", "--once", "--no-post", "--no-retake", "--release-by", "none")
        calls2 = [c.split() for c in open(os.path.join(froot, "calls.txt")).read().split("\n") if c][len(calls1):]
        day2 = calls2[0][1][:10] if calls2 else ""
        base2 = f"{day2}-dashboard-v1-sz" + ("-r2" if day2 == day else "")
        gen = os.path.join(dj.LOG_DIR, f"rerun-{day2}-sz.cells")
        body = [ln for ln in open(gen).read().splitlines() if ln and not ln.startswith("#")] if os.path.exists(gen) else []
        rerun = f"results/raw/{base2}-rerun-android"
        rerun_session = Path(froot) / rerun / "SESSION.json"
        s2 = json.loads(rerun_session.read_text()) if rerun_session.exists() else {}
        ok(rep3[0]["state"] == "candidate" and "rerun, h2, x pending this week" in rep3[0]["detail"]
           and code2 == dj.EXIT_OK and [c[0] for c in calls2] == ["matrices/anchors.cells", gen, h2, xf]
           and [c[1] for c in calls2] == [f"{base2}-anchor", f"{base2}-rerun", f"{base2}-h2", f"{base2}-x"]
           and all(len(c) == 2 for c in calls2) and body == [anchor, rowA] and s2.get("carries") == [rowA]
           and s2.get("cells") == f"{rerun}/list.cells"
           and dj.load_session_cells().get(rerun) == gen,
           f"sitting 2: the rerun run first (its file: the set's anchor row, then m/A), then h2 and x; its "
           f"SESSION.json carries m/A ({rep3[0]['detail']}; {[c[:2] for c in calls2]})")
        k4, _, rep4 = dj.resolve_device(sched, "auto", rows=rows_now(), admitted={}, retakes={}, skip=set())
        ok(rep4[0]["state"] == "done", f"after both sittings the week is done: {rep4[0]['state']} ({rep4[0]['detail']})")
        # a dry run says what its hold would read and plans the rerun run first
        rerun_session.write_text(json.dumps(dict(s2, carries=[])))
        code5, lines5 = job("sz", "--once", "--no-post", "--no-retake", "--dry-run", "--release-by", hhmm)
        eta = next((ln for ln in lines5 if "the hold would read expected_release" in ln), "")
        slot = re.search(r"campaign base (\d{4}-\d\d-\d\d)-dashboard-v1-sz\b", "\n".join(lines5))
        day3 = slot[1] if slot else ""
        earlier = sum(day3 == prior for prior in (day, day2))
        base3 = f"{day3}-dashboard-v1-sz" + (f"-r{earlier + 1}" if earlier else "")
        rerun_at = next((i for i, ln in enumerate(lines5) if f"--campaign {base3}-rerun " in ln), None)
        h2_at = next((i for i, ln in enumerate(lines5) if f"bench matrix {h2} " in ln), None)
        ok(code5 == dj.EXIT_OK and rerun_at is not None and (h2_at is None or rerun_at < h2_at)
           and "BENCH_GATE_DEADLINE=" in lines5[rerun_at] and "rerun ~" in eta,
           f"a dry run with m/A left again: the rerun run planned first under BENCH_GATE_DEADLINE, the hold's "
           f"estimate counts it ({eta.split('expected_release', 1)[-1][:110]})")
    finally:
        os.environ.pop("FAKE_DEFER_ROW", None)
        dj.ROOT, dj.load_rows, dj.load_admission, dj.admit, dj.pgrep, dj.rows_not_run = real
        lock = os.path.join(dj.ANDROID_LOCK_DIR, "edge-llm-bench-android-FAKE-Z.lock")
        if os.path.exists(lock):
            os.remove(lock)

IOS_PLAN = os.path.join(HOLD_ETA_DATA, "2026-11-07-iphone18pro-a-plan.tsv")
IOS_PART_A = "matrices/dashboard-text-v1-ios-a.cells"
# Replay the matrix recorded with IOS_PLAN, even when the weekly part changes.
IOS_REPLAY_CELLS = os.path.join(HOLD_ETA_DATA, IOS_PART_A)


def ios_gate_cases(tmp, dj):
    """The iPhone runner's gate under BENCH_GATE_DEADLINE (since 2026-11-07, design §11): 2026-11-07's part a on
    the iPhone 18 Pro replayed through scripts/bench_matrix_iphone.sh (DRY_RUN with that night's plan: each
    cell's first capture and its re-run as long as they took, their verdicts) ran its eight re-runs to 08:06:20
    as it did; with the deadline 07:58 the runner defers the re-runs that would push the cells after them past
    it and the run ends 07:54:52; hold_eta reads that run's cells apart from its re-runs (the start test's
    length) and bounds its re-runs by the deadline; the job hands the iPhone runner the deadline, and a
    device in parts takes the deferred rows at its next sitting (the rerun run before its part)."""
    import zoneinfo
    import hold_eta
    print("--- the iPhone gate's deadline: 2026-11-07 part a replayed through the runner")
    tz = zoneinfo.ZoneInfo("Asia/Tokyo")
    T = lambda hh, mm, ss=0: datetime.datetime(2026, 11, 7, hh, mm, ss, tzinfo=tz)  # noqa: E731

    def runner(deadline=None, plan=IOS_PLAN, cells=IOS_REPLAY_CELLS, start=T(5, 33, 1), frac=""):
        env = dict(os.environ, DRY_RUN="1", DRY_RUN_PLAN=plan, DRY_RUN_START=str(int(start.timestamp())),
                   TZ="Asia/Tokyo", CAMPAIGN="selftest-ios-gate", DEV="SELFTEST-IPHONE")  # a stand-in id: the
        env.pop("BENCH_UDID", None)                                  # script has no default id (scripts/device_ids.py)
        env.pop("BENCH_GATE_DEADLINE", None)
        if deadline is not None:
            env["BENCH_GATE_DEADLINE"] = str(int(deadline.timestamp())) + frac
        r = subprocess.run(["bash", os.path.join(ROOT, "scripts", "bench_matrix_iphone.sh"), "run", cells],
                           cwd=ROOT, env=env, capture_output=True, text=True)
        out = r.stdout + r.stderr
        camp = next((ln.split(": ", 1)[1] for ln in out.splitlines() if ln.startswith("DRY-RUN campaign dir")), "")
        end = next((ln.rsplit(" ", 1)[1] for ln in out.splitlines() if ln.startswith("DRY-RUN clock at the end")), "")

        def read(name):
            try:
                with open(os.path.join(camp, name)) as fh:
                    return fh.read()
            except OSError:
                return ""
        files = {n: read(n) for n in ("GATE_DEFERRED.txt", "session_provenance.txt", "FLAGGED.txt")}
        if camp:
            shutil.rmtree(os.path.dirname(camp), ignore_errors=True)
        return r.returncode, out, end, files

    def cell_times(out, label):
        rt, mid, task = label.split(" ")
        return [ln.rsplit("(", 1)[1][:8] for ln in out.splitlines()
                if ln.startswith(f"=== CELL {rt} / {mid} / {task} runs=")]
    reruns_log = ["05:51:18", "06:06:04", "06:46:17", "07:21:16", "07:40:03", "07:49:38", "07:56:43", "08:04:35"]
    # four nights that do not touch each other, at the same time
    pool = concurrent.futures.ThreadPoolExecutor(4)
    nights = [pool.submit(runner, **k) for k in ({}, {"deadline": T(7, 58)}, {"deadline": T(12, 0)},
                                                 {"deadline": T(7, 58), "frac": ".7"})]
    rc0, out0, end0, f0 = nights[0].result()
    ok(rc0 == 0 and end0 == "08:06:20" and out0.count("re-run once ===") == 8
       and all(f"({t}) ===" in out0 for t in reruns_log) and "re-run deferred" not in out0
       and not f0["GATE_DEFERRED.txt"] and f0["FLAGGED.txt"].count("GATE_FAIL") == 7,
       f"no deadline: the night as it ran, eight re-runs (the last from 08:04:35), the cells to 08:06:20, seven "
       f"retries kept (exit {rc0}, end {end0}, {out0.count('re-run once ===')} re-runs)")

    rc1, out1, end1, f1 = nights[1].result()
    d_lines = [ln for ln in f1["GATE_DEFERRED.txt"].splitlines() if ln.strip()]
    with open(IOS_REPLAY_CELLS) as fh:
        part_rows = [ln.split("#", 1)[0].strip() for ln in fh]
    rows_def = [ln.split(": row=", 1)[1] for ln in d_lines]
    ok(rc1 == 0 and end1 and end1 <= "07:58:00" and end1 == "07:54:52" and out1.count("re-run once ===") == 6
       and out1.count("re-run deferred:") == 2 and len(d_lines) == 2 and all(r in part_rows for r in rows_def)
       and "litert-lm litert-community/gemma-4-E4B-it-litert-lm long-context-1024-gen256" in rows_def[0]
       and "onnx-community/Qwen3-1.7B-ONNX short-chat" in rows_def[1]
       and "gate deadline 07:58:00 (BENCH_GATE_DEADLINE)" in f1["session_provenance.txt"]
       and f1["session_provenance.txt"].count("gate deferred ") == 2,
       f"deadline 07:58: six re-runs, two deferred (the re-run and the cells after it would end 08:08:53 and "
       f"08:04:55), each row in GATE_DEFERRED.txt as part a has it; the cells end {end1}, so the hold is back "
       f"before 08:00 (exit {rc1})")
    m_e4b = cell_times(out1, "litert-lm litert-community/gemma-4-E4B-it-litert-lm long-context-1024-gen256")
    ok(m_e4b == ["07:14:19"] and "~52 min would end 08:08:53, past the deadline 07:58:00" in out1,
       f"the E4B long-context cell is launched once, its re-run deferred at 07:17:16 ({m_e4b})")

    rc2, out2, end2, f2 = nights[2].result()
    ok(rc2 == 0 and end2 == "08:06:20" and out2.count("re-run once ===") == 8 and not f2["GATE_DEFERRED.txt"],
       f"deadline 12:00: every re-run fits, the run as without one (end {end2})")
    rc3, out3, end3, f3 = nights[3].result()
    pool.shutdown()
    ok(rc3 == 0 and end3 == "07:54:52" and out3.count("re-run deferred:") == 2 and "integer expression" not in out3
       and "gate deadline 07:58:00 (BENCH_GATE_DEADLINE)" in f3["session_provenance.txt"],
       f"deadline 07:58 handed with a fraction (as android/bench/run_campaign.py takes it): read in whole seconds, "
       f"the same two deferred, the cells end {end3} (a test on the float ran no deferral: eight re-runs to 08:06:20)")

    # an anchor row's re-run is never deferred; a payload row past the deadline is
    pdir = os.path.join(tmp, "ios-gate")
    os.makedirs(pdir, exist_ok=True)
    tiny = os.path.join(pdir, "tiny-ios.cells")
    with open(tiny, "w") as fh:
        fh.write("ios mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3\n"
                 "ios llama.cpp unsloth/Qwen3-0.6B-GGUF/Q4_K_M short-chat\n")
    tplan = os.path.join(pdir, "tiny.plan.tsv")
    with open(tplan, "w") as fh:
        fh.write("mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat\t20\tHOT fair,fair,fair\t20\tOK\n"
                 "llama.cpp unsloth/Qwen3-0.6B-GGUF/Q4_K_M short-chat\t30\tSPREAD 9.0\t30\tOK\n")
    rc3, out3, end3, f3 = runner(deadline=T(5, 33, 30), plan=tplan, cells=tiny)
    ok(rc3 == 0 and out3.count("re-run once ===") == 1 and out3.count("re-run deferred:") == 1
       and "mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat" not in f3["GATE_DEFERRED.txt"]
       and "row=ios llama.cpp unsloth/Qwen3-0.6B-GGUF/Q4_K_M short-chat" in f3["GATE_DEFERRED.txt"],
       f"past the deadline: the anchor row's re-run runs, the payload row's is deferred (exit {rc3})")

    # hold_eta reads an iPhone run's cells apart from its re-runs (history "rounds"), from the runner's lines
    hdir = os.path.join(tmp, "ios-logs")
    os.makedirs(hdir, exist_ok=True)

    def job_log(out, start, end):
        body = [ln for ln in out.splitlines() if not ln.startswith("DRY-RUN ")]
        return "\n".join([f"[{start:%Y-%m-%d %H:%M:%S}] $ gtimeout --kill-after=60 12600 /x/bench matrix "
                          f"{IOS_PART_A} --platform iphone --campaign c   env: "] + body
                         + [f"[{end:%Y-%m-%d %H:%M:%S}] bench matrix exit 0"]) + "\n"
    with open(os.path.join(hdir, "2026-11-07-iphone18pro.log"), "w") as fh:
        fh.write(job_log(out0, T(5, 33, 0).replace(tzinfo=None), T(8, 6, 20).replace(tzinfo=None)))
    hist = hold_eta.history(hdir, "iphone18pro")
    key = f"matrix|{IOS_PART_A}"
    whole, rounds = hist["stages"].get(key, [0])[0], hist["rounds"].get(key, [0])[0]
    ok(round(whole) == 9200 and 5500 <= rounds <= 5700,
       f"history: part a's run {whole / 60:.0f} min, its cells apart from its eight re-runs {rounds / 60:.0f} min "
       f"(the start test's length; 2026-11-07: 2h33m and 1h33m)")

    # a part with more rows than its last run had takes longer by their share, up to its expected_hours, and never less than it took
    def by_rows(had, hours):
        lengths = dict(hist, cells={key: [had]})
        st = hold_eta.plan_stages([("matrix", IOS_PART_A, "a")], {"parts": [{"cells": IOS_PART_A, "expected_hours": hours}]},
                                  "iphone18pro", lengths, platform_token="ios")[0]
        s = hold_eta.Sitting([st], lengths)
        return round(s.start_length(st)), round(sum(s.stage_split(st, datetime.datetime.now(), {})[:2]))
    n, took = hold_eta._rows(os.path.join(dj.ROOT, IOS_PART_A), "ios", "iphone18pro"), (round(rounds), round(whole))
    ok(n > 10 and hist["cells"][key] == [26] and by_rows(n, 9.0) == took and by_rows(n + 3, 9.0) == took
       and by_rows(n / 2, 9.0) == (round(2 * rounds), round(2 * whole)) and by_rows(n / 2, 2.0) == (7200, round(whole))
       and by_rows(n / 2, 1.0) == took and by_rows(0, 9.0) == took,
       f"part a took {took} s; with half of its {n} rows on record it counts twice, up to its hours ({by_rows(n / 2, 9.0)}, {by_rows(n / 2, 2.0)})")

    # the hold's estimate of a running part a: the cells, then its re-runs bounded by the gate deadline, said so
    stages = hold_eta.plan_stages([("matrix", "matrices/anchors.cells", "anchor"), ("matrix", IOS_PART_A, "a")],
                                  {}, "iphone18pro", hist, platform_token="ios", budget_s=7200)
    sit = hold_eta.Sitting(stages, hist, deadline=T(8, 0).replace(tzinfo=None))
    log_lines = job_log(out1, T(5, 33, 0).replace(tzinfo=None), T(7, 54, 53).replace(tzinfo=None)).splitlines()
    sit.feed(f"[2026-11-07 05:30:11] $ gtimeout --kill-after=60 2700 /x/bench matrix matrices/anchors.cells "
             f"--platform iphone --campaign c-anchor   env: ")
    sit.feed("[2026-11-07 05:33:00] bench matrix exit 0")
    late, said, counted = [], "", ""
    for ln in log_lines:
        if sit.feed(ln) or ln.startswith("=== CELL"):
            eta, basis = sit.estimate(sit.clock)
            said = said or (basis if "re-run the gate adds" in basis else "")
            counted = counted or (basis if "of it as on record" in basis else "")
            if eta > T(7, 58).replace(tzinfo=None) and not ln.startswith("[2026-11-07 07:54"):
                late.append(f"{sit.clock:%H:%M:%S} {eta:%H:%M}")
    st_a = sit.stages[1]
    ok(not late and "only one that ends with the cells after it by 07:58" in said and st_a.ios_reruns == 6
       and st_a.deferred == 2 and "left, re-runs ~" in counted,
       f"the estimate counts part a's re-runs only to 07:58, names what it counts of them and says the gate may "
       f"add them ({late or counted[:120]}); 6 re-runs, 2 deferred read from the log")

    # the job: the iPhone runner gets the deadline; window_plan's start test reads part a's cells (1h33m), not
    # the night with its re-runs (2h33m), which would leave part a TooLate at every 05:30 firing
    real_log, real_pre = dj.LOG_DIR, dj.PREFLIGHT["iphone"]
    with open(dj.SCHEDULE) as fh:
        real_s = json.load(fh)
    dev = dict(real_s["devices"]["iphone18pro"])
    dj.LOG_DIR = hdir
    dj.PREFLIGHT["iphone"] = lambda d, dry, files: {}
    real_rows, real_adm, real_cells = dj.load_rows, dj.load_admission, dj.load_session_cells
    dj.load_rows, dj.load_admission, dj.load_session_cells = (lambda path=None: []), (lambda: {}), (lambda: {})
    dj.HOLD_KEEPER = None
    start = datetime.datetime.now()
    by = (start + datetime.timedelta(minutes=150)).strftime("%H:%M")   # 05:30 to 08:00

    def dry():
        args = argparse.Namespace(suffix=None, dry_run=True, cells=None, part="a", release_by=by, started_at=start)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                code = dj.attempt(dict(real_s), "iphone18pro", dev, 1, args)[0]
        except dj.TooLate as e:
            return "late", buf.getvalue() + str(e)
        return code, buf.getvalue()
    try:
        code_new, text_new = dry()
        old_hist = dict(hist, rounds={k: list(v) for k, v in hist["stages"].items()})
        real_hist = hold_eta.history
        hold_eta.history = lambda *a, **k: old_hist
        try:
            code_old, text_old = dry()
        finally:
            hold_eta.history = real_hist
    finally:
        dj.LOG_DIR, dj.PREFLIGHT["iphone"] = real_log, real_pre
        dj.load_rows, dj.load_admission, dj.load_session_cells = real_rows, real_adm, real_cells
    gd = (dj.release_deadline(dev, start, by) - datetime.timedelta(seconds=hold_eta.GATE_RESERVE_S))
    ok(code_new == dj.EXIT_OK and "the gate starts a re-run only when it and the cells after it end by" in text_new
       and f"BENCH_GATE_DEADLINE='{int(gd.timestamp())}'" in text_new
       and f"bench matrix {IOS_PART_A} --platform iphone" in text_new and code_old == "late",
       f"a dry run of part a 150 min before release_by: it fits on its cells (1h33m) and hands the runner "
       f"BENCH_GATE_DEADLINE {gd:%H:%M}; read as the night with its re-runs (2h33m) it would be TooLate "
       f"({code_new}, {code_old})")

    # a device in parts: the rows a gate deferred this week keep the week open and run first at its next sitting
    now = datetime.datetime.now().astimezone()
    monday = dj.week_start(now)
    t1 = max(now - datetime.timedelta(hours=3), monday + datetime.timedelta(minutes=1))
    t2 = max(now - datetime.timedelta(hours=1), t1 + datetime.timedelta(minutes=1))
    # the cases below are written for three parts (t, b1 and a); the others (b2, k) are left out of them
    dev = dict(dev, parts=[p for p in dev["parts"] if p["tag"] in ("t", "b1", "a")])
    pt, pb, pa = (p["cells"] for p in dev["parts"])
    ct = "results/raw/2026-01-05-dashboard-v1-iphone18pro-t-ios"
    cb, ca = "results/raw/2026-01-05-dashboard-v1-iphone18pro-b-ios", "results/raw/2026-01-06-dashboard-v1-iphone18pro-a-ios"
    cr = "results/raw/2026-01-07-dashboard-v1-iphone18pro-rerun-ios"
    row_b = next(r for r in (ln.split("#", 1)[0].strip() for ln in open(os.path.join(ROOT, pb)))
                 if r.startswith("ios ") and "anchor=1" not in r)

    def rec(camp, t):
        return {"campaign": camp, "platform": dj.CSV_PLATFORM["ios"], "device": dev["identifier"],
                "timestamp": t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    names = {ct: pt, cb: pb, ca: pa, cr: "logs/dashboard-job/rerun-x.cells"}
    gate = {cb: {"deferred": [row_b]}}
    real_att = dj.iphone_attached
    dj.iphone_attached = lambda udid: True
    # a stand-in UDID: the schedule leaves the ids null (scripts/device_ids.py), and a phone without one is not-ready
    dev_auto = dict({k: v for k, v in dev.items() if k not in ("auto_window", "auto_idle_hours")},
                    udid=dev.get("udid") or "FAKE-UDID-18")
    holds = (dj.check_holds, dj.device_lock_holder)
    dj.check_holds, dj.device_lock_holder = (lambda d, dry=False: None), (lambda k: None)
    try:
        def state(recs, g):
            k, _, rep = dj.resolve_device({"devices": {"iphone18pro": dev_auto}}, "auto", now=now, rows=recs,
                                          admitted={}, retakes={}, skip=set(), session_cells=names, session_gate=g)
            return rep[0]["state"], rep[0]["detail"]
        through_b = [rec(ct, t1), rec(cb, t1)]
        through_a = through_b + [rec(ca, t2)]
        s_b = state(through_b, gate)
        s_ba = state(through_a, gate)
        s_done = state(through_a + [rec(cr, t2)], dict(gate, **{cr: {"carries": [row_b]}}))
    finally:
        dj.iphone_attached = real_att
        dj.check_holds, dj.device_lock_holder = holds
    ok(s_b[1].endswith("; rerun, part a pending this week") and s_ba[0] == "candidate"
       and s_ba[1].endswith("; rerun pending this week") and s_done[0] == "done",
       f"resolve_device, a device in parts: a row part b1's gate deferred keeps the week open after all three parts "
       f"until a session carries it ({s_b[1][-40:]}; {s_ba[0]} {s_ba[1][-30:]}; {s_done[0]})")

    def part_left(recs, g, **kw):
        a = argparse.Namespace(**dict({"cells": None, "part": None}, **kw))
        part, why = dj.sitting_part(real_s, "iphone18pro", dev, a, now=now, rows=recs, admitted={}, skip=set(),
                                    session_cells=names, session_gate=g)
        left = dj.sitting_left(real_s, "iphone18pro", dev, a, now=now, rows=recs, admitted={}, skip=set(),
                               session_cells=names, session_gate=g)
        a.part_entry, a.week_left = part, left
        return (part or {}).get("tag"), why, left, dj.phase_b_plan(real_s, dev, a, None)[0]
    ok(part_left([], {})[0] == "t" and part_left([rec(ct, t1)], {})[0] == "b1",
       "iPhone starts with t and advances to b1 after t is admitted")
    after_b = part_left(through_b, gate)
    after_ba = part_left(through_a, gate)
    ok(after_b[0] == "a" and after_b[2] == {"set": None, "extras": [], "rerun": [row_b], "rerun_home": {row_b: (pb, f"{t1.astimezone():%F}")}}
       and after_b[3] == [(pa, 0.0)] and after_ba[0] is None and "the rerun run alone" in after_ba[1]
       and after_ba[3] == [],
       f"the next sitting: the rerun run, then part a; after all three parts the rerun run alone ({after_b[0]}, "
       f"{after_b[3]}; {after_ba[0]}, {after_ba[1]})")

    rerun_text = dj.rerun_rows_text(real_s, dev, [row_b])
    with open(os.path.join(pdir, "rerun-x.cells"), "w") as fh:
        fh.write(rerun_text)
    stage = hold_eta.plan_stages([("matrix", os.path.join(pdir, "rerun-x.cells"), "rerun")], dev, "iphone18pro",
                                 {"launches": {}, "stages": {}, "leads": {}}, platform_token="ios", budget_s=7920)
    ok(rerun_text.splitlines()[2].startswith("ios mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1")
       and rerun_text.splitlines()[3] == row_b and stage[0].expected == 2 * hold_eta.RERUN_ROW_S,
       f"the rerun run's cells file: the session anchor row, then the deferred row; counted at "
       f"{hold_eta.RERUN_ROW_S / 60:.0f} min a row ({stage[0].expected / 60:.0f} min), not the part's budget")


def missing_id_cases(tmp, dj):
    """A phone the host's device ids file (scripts/device_ids.py) gave no id: the job names the file and stops
    before any adb or devicectl call, by hand (NotReady) and in auto (not-ready, the next device is tried)."""
    print("--- a phone without an id in the host's device ids file")
    ok(dj.sh(["printf", "a\\360(b"]) == (0, "a\ufffd(b"), "sh: output that is not valid UTF-8 is read, not raised")
    stub = os.path.join(tmp, "ps-stub")
    os.makedirs(stub)
    with open(os.path.join(stub, "ps"), "w") as fh:
        fh.write("#!/bin/sh\nprintf 'Tue Dec 22 23:00:00 2026 python3 cut \\360(off'\n")
    os.chmod(os.path.join(stub, "ps"), 0o755)
    path = os.environ["PATH"]
    os.environ["PATH"] = stub + os.pathsep + path
    try:
        facts = dj.phone_line.pid_facts(4242)
    finally:
        os.environ["PATH"] = path
    ok(facts[0] is not None and facts[1] == "python3 cut \ufffd(off",
       f"phone_line: so is the command line of a process that holds a phone or waits for one ({facts})")
    ids_file = dj.device_ids.path()
    s = {"devices": {"noserial": {"platform": "android", "display": "Fake no-serial", "hold": os.path.join(tmp, "hold_noid")},
                     "noudid": {"platform": "iphone", "display": "Fake no-udid", "app": "x.y"},
                     "withid": {"platform": "android", "display": "Fake with-id", "serial": "FAKE-WITHID",
                                "hold": os.path.join(tmp, "hold_withid")}}}
    dj.register_devices(s)
    a, i = s["devices"]["noserial"], s["devices"]["noudid"]
    for dev, want in ((a, "no adb serial for noserial: add"), (i, "no UDID for noudid: add")):
        why = dj.missing_id(dev) or ""
        ok(why.startswith(want) and ids_file in why, f"missing_id: {why or 'None'}")
    ok(dj.missing_id({"platform": "android", "serial": "FAKE-A"}) is None
       and dj.missing_id({"platform": "iphone", "udid": "FAKE-UDID"}) is None
       and dj.missing_id({"platform": "mac"}) is None, "missing_id: None for a phone with its id and for the Mac")
    calls = []
    real = dj.android_state, dj.iphone_attached
    dj.android_state = lambda serial: calls.append(("adb", serial)) or "device"
    dj.iphone_attached = lambda udid: calls.append(("devicectl", udid)) or True
    try:
        for pre, dev, want in ((dj.preflight_android, a, "no adb serial"), (dj.preflight_iphone, i, "no UDID")):
            try:
                pre(dev, dry=True)
                got = "no stop"
            except dj.NotReady as e:
                got = str(e)
            ok(got.startswith(want), f"{pre.__name__} stops with the sentence: {got[:70]}")
        now = datetime.datetime.now().astimezone().replace(hour=6, minute=0, second=0, microsecond=0)
        key, _, report = dj.resolve_device(s, "auto", now=now, rows=[], admitted={})
        rep = {e["key"]: e for e in report}
        ok(key == "withid" and all(rep[k]["state"] == "not-ready" and rep[k]["detail"].startswith(w)
                                   for k, w in (("noserial", "no adb serial"), ("noudid", "no UDID"))),
           f"auto: the two without an id not-ready with the sentence, the phone with its id chosen ({key}; "
           f"{rep['noserial']['detail'][:40]}; {rep['noudid']['detail'][:40]})")
    finally:
        dj.android_state, dj.iphone_attached = real
    ok(calls == [("adb", "FAKE-WITHID")], f"adb or devicectl is called only for the phone with its id ({calls})")


def leftover_cases(tmp, dj):
    """The shared firing and the machines of their own: a module that lacks the function, does not import, throws, ends its
    process or never ends costs one ledger line each; the firing has the rest of its night."""
    base = os.path.join(tmp, "leftover")
    os.makedirs(base)
    schedule = os.path.join(base, "schedule.json")
    machine = {"platform": "windows", "display": "Fake PC", "identifier": "FakePC"}
    with open(schedule, "w") as fh:
        json.dump({"devices": {"pc": machine}}, fh)

    def shared(name, body, wait, end=None):
        """What the shared firing's step leaves with this module: (its ledger lines, its seconds, the module's own words)."""
        logs = os.path.join(base, name)
        os.makedirs(logs)
        with open(os.path.join(logs, f"{time.strftime('%F')}-leftover-windows.log"), "w") as fh:
            fh.write(dj.LEFTOVER_LOADED + "\nthe words of an earlier firing\n")
        with open(os.path.join(base, f"{name}_week.py"), "w") as fh:
            fh.write(f"import json, os, time\nLOGS = {logs!r}\n{body}\n")
        child = ("import os, sys; sys.path[:0] = " + repr([base, os.path.join(ROOT, "scripts")]) + "; import dashboard_job as dj; "
                 f"dj.HOST_RUNNERS = {{'windows': '{name}_week'}}; dj.check_parts = dj.check_extra_catalogs = lambda s: None; "
                 f"dj.LEFTOVER_END_S = {end} or dj.LEFTOVER_END_S; dj.ROOT = {base!r}; "
                 "sys.exit(dj.main())")
        t0, old = time.monotonic(), dj.LOG_DIR
        dj.LOG_DIR = logs
        try:
            dj.leftovers(json.load(open(schedule)), ["auto", "--schedule", schedule, "--no-post"], wait=wait,
                         command=(sys.executable, "-B", "-c", child))
        finally:
            dj.LOG_DIR = old
        took = time.monotonic() - t0
        ledger = os.path.join(logs, "ledger.tsv")
        rows = [ln.split("\t") for ln in open(ledger).read().splitlines()[1:]] if os.path.exists(ledger) else []
        return rows, took, logs
    good, _, logs = shared("good", "def leftover(schedule, args):\n    json.dump([list(schedule['devices']), args.no_post, args.device], "
                           "open(LOGS + '/ran', 'w'))", 300)
    ran = os.path.join(logs, "ran")
    ok(good == [] and os.path.exists(ran) and json.load(open(ran)) == [["pc"], True, "auto"],
       "the shared firing: a machine's module closes what is left in a process of its own, with the firing's own options, and "
       "no ledger line of the firing's")
    with open(os.path.join(base, "late_part.py"), "w") as fh:
        fh.write("def word():\n    import late_end\n    return late_end.WORD\n")
    with open(os.path.join(base, "late_end.py"), "w") as fh:
        fh.write("WORD = 'read in time'\n")
    with mock.patch.dict(os.environ, BENCH_JOB_ENDED=os.path.join(base, "ended")):
        moved, _, logs = shared("moved", "import dashboard_job as dj\ndef leftover(schedule, args):\n    for name in ('late_part.py', 'late_end.py'):\n"
                                f"        os.remove(os.path.join({base!r}, name))\n    import late_part\n    helper = dj.phone_host_gate.HELPER\n"
                                "    json.dump([late_part.word(), helper.startswith(os.path.dirname(dj.__file__)), os.path.isfile(helper), "
                                "'BENCH_JOB_ENDED' in os.environ], open(LOGS + '/ran', 'w'))", 300)
    ran = os.path.join(logs, "ran")
    got = json.load(open(ran)) if os.path.exists(ran) else None
    ok(moved == [] and got == ["read in time", False, True, False],
       "the checkout moves under a module at work: what it imports late is read before it begins, the program that waits for this host "
       f"is a copy, and the file in which the firing tells ./bench how it ended is not the module's ({got}; {moved})")
    lacks, _, _ = shared("lacks", "def firing(*a):\n    return 0", 300)
    ok(len(lacks) == 1 and lacks[0][2] == "pc" and lacks[0][4] == "CONFIG" and "has no attribute 'leftover'" in lacks[0][5],
       f"a module without the function: one ledger line that says so ({lacks})")
    throws, _, _ = shared("throws", "def leftover(schedule, args):\n    raise SystemExit('the PC said no')", 300)
    ok(len(throws) == 1 and throws[0][4] == "CONFIG" and "the PC said no" in throws[0][5],
       f"a module that throws, SystemExit too: one ledger line with its words ({throws})")
    imports, _, _ = shared("imports", "raise ImportError('no such part')", 300)
    ok(len(imports) == 1 and imports[0][4] == "CONFIG" and "no such part" in imports[0][5],
       f"a module that does not import: one ledger line with its words ({imports})")
    hangs, took, logs = shared("hangs", "def leftover(schedule, args):\n    open(LOGS + '/pid', 'w').write(str(os.getpid()))\n"
                               "    time.sleep(600)", 45)     # its code has to be read by then
    pid = int(re.search(r"\(pid (\d+)\)", hangs[0][5]).group(1)) if hangs else 0
    alive = bool(pid) and dj.pid_alive(pid)
    own = alive and os.getpgid(pid) == pid
    if alive:
        os.killpg(pid, 9)
    ok(len(hangs) == 1 and hangs[0][4] == "TIMEOUT" and took < 90 and alive and own,
       f"a module that never ends: one ledger line after the wait, {took:.1f} s in all; it is not ended (it may be in a commit) and "
       "has a process group of its own, so the end of the firing does not end it")
    slow, took, logs = shared("slow", "open(LOGS + '/pid', 'w').write(str(os.getpid()))\ntime.sleep(600)", 20)
    pid = os.path.join(logs, "pid")
    ok(len(slow) == 1 and slow[0][4] == "TIMEOUT" and "had begun nothing" in slow[0][5] and took < 90
       and not (os.path.exists(pid) and dj.pid_alive(int(open(pid).read()))),
       f"a module whose code is not read in time is ended: it has begun nothing ({slow})")
    ends, took, _ = shared("ends", "def leftover(schedule, args):\n    time.sleep(600)", 300, end=2)
    ok(len(ends) == 1 and ends[0][4] == "CONFIG" and f"exit {-signal.SIGALRM}" in ends[0][5] and took < 200,
       f"and it does not stay for ever: over by itself after LEFTOVER_END_S ({ends})")
    logs, old = os.path.join(base, "gone"), dj.LOG_DIR
    dj.LOG_DIR = logs
    try:
        dj.leftovers({"devices": {"pc": machine}}, [], command=(os.path.join(base, "no-such-program"),))
        dj.leftovers({"devices": {"phone": {"platform": "android"}}}, [], command=(os.path.join(base, "no-such-program"),))
    finally:
        dj.LOG_DIR = old
    gone = open(os.path.join(logs, "ledger.tsv")).read().splitlines()[1:]
    ok(len(gone) == 1 and "did not start" in gone[0], "a process that does not start: one ledger line; a schedule without such a machine: none")

    class Choosing(Exception):
        pass
    asked, saved = [], sys.argv
    sys.argv = ["dashboard_job.py", "auto", "--schedule", schedule, "--no-post"]
    try:
        with mock.patch.object(dj, "leftovers", lambda *a: asked.append(a[1])), mock.patch.object(dj, "check_parts"), \
                mock.patch.object(dj, "check_extra_catalogs"), mock.patch.object(dj, "host_runner", side_effect=AssertionError), \
                mock.patch.object(dj, "open_log"), mock.patch.object(dj, "choose_lock", side_effect=Choosing):
            dj.main()
        went = "ended"
    except Choosing:
        went = "chose"
    except Exception as e:  # noqa: BLE001
        went = f"{type(e).__name__}: {e}"
    finally:
        sys.argv = saved
    ok(went == "chose" and asked == [["auto", "--schedule", schedule, "--no-post"]],
       f"the shared firing asks for what is left once, never inside itself, and then goes on to choose its phone ({went}; {asked})")


def own_firing_cases(tmp, dj, state):
    """Each phone's own firing (design §12): schedule.json slots with "only" are launchd firings of their own,
    `auto --only <key>` chooses among that one phone, the shared firing leaves a phone to its own firing only while
    launchd holds it, and one sitting per phone stays (the device lock, the hold, the phone's line)."""
    print("--- own firings: the slots' form, the next firing, the choice per phone, one sitting per phone")
    import dashboard_plists
    base = os.path.join(tmp, "own")
    os.makedirs(os.path.join(base, "matrices"))
    os.makedirs(os.path.join(base, "logs"))
    shutil.copyfile(os.path.join(ROOT, "matrices", "anchors.cells"), os.path.join(base, "matrices", "anchors.cells"))
    half = os.path.join(base, "set-android-h1.cells")
    with open(half, "w") as fh:
        fh.write("android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf\n")

    def phone(name, serial):
        return {"platform": "android", "display": f"Fake {name}", "identifier": f"Fake{name}", "serial": serial,
                "cpu_mask": "", "hold": os.path.join(base, f"hold_{name}"), "storage_gb_full": 100,
                "timeout_hours": 3, "split": [{"cells": half, "min_free_gb": 1}]}
    pa, pb = phone("PA", "FAKE-PA"), phone("PB", "FAKE-PB")
    ip = {"platform": "iphone", "display": "Fake IP", "identifier": "FakeIP", "udid": "FAKE-IP", "app": "x.y",
          "auto_window": "05:00-08:00", "auto_idle_hours": 4}
    desk = {"platform": "mac", "display": "Fake desk", "identifier": "FakeDesk", "expected_hours": 1,
            "parts": [{"tag": "t", "cells": "t.cells", "expected_hours": 1}], "queue": {"lane": "fake-lane", "mem_gb": 8}}
    unit = {"platform": "ddp", "display": "Fake unit", "identifier": "FakeU", "ddp_id": "u-1", "cells": half}
    hand = dict(phone("PH", "FAKE-PH"), auto=False)
    slots = [{"at": "02:00", "device": "auto"}, {"at": "05:30", "device": "auto"},
             {"at": "02:00", "device": "auto", "only": "pa"}, {"at": "05:30", "device": "auto", "only": "pa"},
             {"at": "05:30", "device": "auto", "only": "ip"}]
    sched = {"anchors": "matrices/anchors.cells", "cells": half, "slots": slots,
             "devices": {"desk": desk, "pa": pa, "pb": pb, "ip": ip}}

    # the slots' form
    bad = []
    for what, s in (("device not auto", [{"at": "02:00", "device": "pa"}]),
                    ("time not HH:MM", [{"at": "2:00", "device": "auto"}]),
                    ("unknown key", [{"at": "02:00", "device": "auto", "only": "nope"}]),
                    ("the Mac", [{"at": "02:00", "device": "auto", "only": "desk"}]),
                    ("a lab unit", [{"at": "02:00", "device": "auto", "only": "unit"}]),
                    ("by hand only", [{"at": "02:00", "device": "auto", "only": "hand"}]),
                    ("twice", [{"at": "02:00", "device": "auto", "only": "pa"}, {"at": "02:00", "device": "auto",
                                                                                 "only": "pa"}]),
                    ("no shared slot", [{"at": "02:00", "device": "auto", "only": "pa"}]),
                    ("slots not a list", 1),
                    ("slots an object", {"at": "02:00", "device": "auto"})):
        try:
            dj.check_slots(dict(sched, slots=s, devices=dict(sched["devices"], unit=unit, hand=hand)))
            bad.append(f"{what}: passed")
        except ValueError as e:
            if not str(e).startswith("slots"):
                bad.append(f"{what}: {e}")
        except Exception as e:   # noqa: BLE001 — any other error is a crash of the check
            bad.append(f"{what}: {type(e).__name__} {e}")
    try:
        dj.check_slots(sched)
        good = True
    except ValueError as e:
        good = str(e)
    ok(good is True and not bad, f"check_slots: the shared and own slots pass; a device not auto, a bad time, an "
                                 f"unknown key, the Mac, a lab unit, a by-hand phone, a slot twice, own firings with "
                                 f"no shared slot and slots that are no list do not, a ValueError each ({good}; {bad})")
    real = json.load(open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")))
    dj.check_slots(real)
    own_real = dj.own_firings(real, loaded=lambda label: False)
    ok(sorted(own_real) == ["iphone18pro", "linux-cpu", "pixel11pro", "pixel8a", "s26", "winpc"]
       and own_real["winpc"]["times"] == ["tue 08:30", "fri 08:30"]
       and own_real["s26"]["times"] == ["02:00", "05:30"] and own_real["iphone18pro"]["times"] == ["05:30"]
       and own_real["linux-cpu"]["times"] == ["fri 05:30", "sun 05:30"]
       and own_real["s26"]["label"] == "com.edge-llm-bench.dashboard-v1.s26" and dj.slot_times(real) == ["02:00", "05:30"]
       and not any(v["loaded"] for v in own_real.values()),
       f"schedule.json: an own firing for each phone (the S26 and the Pixels at 02:00 and 05:30, the iPhone 18 Pro "
       f"at 05:30), one for the Windows PC, Tuesday and Friday 08:30, and one for the Linux machine, Friday and Sunday "
       f"05:30, none for the Mac; the shared firing keeps 02:00 and 05:30 ({sorted(own_real)})")
    ok(all(callable(getattr(dj.host_runner(p), word)) for p in dj.HOST_RUNNERS for word in ("firing", "leftover")),
       "each machine's module has what the job calls: firing at its own slots, leftover at the shared firing")

    leftover_cases(tmp, dj)

    # the next firing
    day = datetime.datetime.now().astimezone().replace(hour=1, minute=0, second=0, microsecond=0)
    nf = dj.next_firing
    ok(nf(["02:00", "05:30"], day) == day.replace(hour=2)
       and nf(["02:00", "05:30"], day.replace(hour=2)) == day.replace(hour=5, minute=30)
       and nf(["02:00", "05:30"], day.replace(hour=6)) == day.replace(hour=2) + datetime.timedelta(days=1)
       and nf(["05:30"], day.replace(hour=6)) == day.replace(hour=5, minute=30) + datetime.timedelta(days=1)
       and nf([], day) is None,
       "next_firing: 01:00 -> 02:00; at 02:00 the next is 05:30; 06:00 -> tomorrow 02:00 (an iPhone's 05:30 only: "
       "tomorrow 05:30); no times -> None")

    # a machine of its own (platform windows): a weekday for its slots, and only for its
    pc = {"platform": "windows", "display": "Fake PC", "identifier": "FakePC",
          "parts": [{"tag": "chat", "cells": "chat.cells"}, {"tag": "task", "cells": "task.cells"}]}
    weekly = dict(sched, devices=dict(sched["devices"], pc=pc), slots=slots + [
        {"at": "08:30", "device": "auto", "only": "pc", "weekday": "fri"},
        {"at": "08:30", "device": "auto", "only": "pc", "weekday": "tue"}])
    dj.check_slots(weekly)
    refused = []
    for slot in ({"at": "08:30", "device": "auto", "only": "pc"},
                 {"at": "08:30", "device": "auto", "only": "pc", "weekday": "Tue"},
                 {"at": "08:30", "device": "auto", "only": "pc", "weekday": 2},
                 {"at": "02:00", "device": "auto", "only": "pb", "weekday": "tue"},
                 {"at": "03:00", "device": "auto", "weekday": "tue"},
                 {"at": "08:30", "device": "auto", "only": "pc", "weekday": "tue"}):
        try:
            dj.check_slots(dict(weekly, slots=weekly["slots"] + [slot]))
        except ValueError as e:
            refused.append(str(e))
    times = dj.slot_times(weekly, "pc")
    monday = dj.week_start(day)
    ok(len(refused) == 6 and all(r.startswith("slots[") for r in refused) and "twice" in refused[-1],
       f"check_slots: a machine of its own needs a weekday of the list, no other firing takes one, no weekday and time "
       f"twice ({len(refused)} of 6 refused)")
    ok(times == ["tue 08:30", "fri 08:30"] and dj.split_time(times[0]) == (1, 8, 30) and dj.split_time("05:30") == (None, 5, 30)
       and nf(times, monday) == monday.replace(hour=8, minute=30) + datetime.timedelta(days=1)
       and nf(times, monday.replace(hour=8, minute=30) + datetime.timedelta(days=1))
       == monday.replace(hour=8, minute=30) + datetime.timedelta(days=4)
       and nf(times, monday + datetime.timedelta(days=5)) == monday.replace(hour=8, minute=30) + datetime.timedelta(days=8),
       f"slot_times and next_firing: the weekday slots in the week's order; Monday -> Tuesday 08:30, Tuesday 08:30 -> "
       f"Friday, Saturday -> next Tuesday ({times})")
    aside = {k: ("waiting", "not this test's") for k in ("pa", "pb", "ip", "desk")}
    off = dj.own_firings(weekly, loaded=lambda label: not label.endswith(".pc"))
    chosen, _, seen = dj.resolve_device(weekly, "auto", now=day, rows=[], admitted={}, retakes={}, skip=(),
                                        session_cells={}, session_gate={}, exclude=aside, own=off)
    line = next(e for e in seen if e["key"] == "pc")
    ok(chosen is None and line["state"] == "host" and "its week is not done (parts chat, task pending)" in line["detail"]
       and "own firing tue 08:30, fri 08:30: next" in line["firing"]
       and "is not loaded in launchd, so nothing takes it" in line["firing"],
       f"the shared firing never takes a machine of its own; its line says what of its week is pending and when its "
       f"firing comes ({line['firing']}{line['detail']})")
    with open(dashboard_plists.TEMPLATE, encoding="utf-8") as fh:
        drawn = plistlib.loads(dashboard_plists.render(weekly, fh.read(), "/r", "/h")[
            "com.edge-llm-bench.dashboard-v1.pc"].encode())
    ok(drawn["StartCalendarInterval"] == [{"Weekday": 2, "Hour": 8, "Minute": 30}, {"Weekday": 5, "Hour": 8, "Minute": 30}]
       and drawn["ProgramArguments"][2].endswith("./bench dashboard-job auto --only pc"),
       f"dashboard_plists: a weekday slot renders with launchd's Weekday, Monday 1 ({drawn['StartCalendarInterval']})")

    # the choice
    with open(os.path.join(state, "devices.txt"), "w") as fh:
        fh.write("FAKE-PA\nFAKE-PB\n")
    now = day.replace(hour=2)

    def ts(days):
        return (now - datetime.timedelta(days=days)).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [{"campaign": "results/raw/d21-dashboard-v1-pa-android", "platform": "android", "timestamp": ts(21),
             "device": "FakePA"},
            {"campaign": "results/raw/d14-dashboard-v1-pb-android", "platform": "android", "timestamp": ts(14),
             "device": "FakePB"}]
    saved = (dj.HOLD_KEEPER, dj.pgrep, dj.iphone_attached)
    dj.HOLD_KEEPER, dj.pgrep, dj.iphone_attached = None, (lambda pattern: []), (lambda udid: True)

    def choose(only=None, loaded=False, at=now):
        own = dj.own_firings(sched, loaded=lambda label: loaded)
        k, _, rep = dj.resolve_device(sched, "auto", now=at, rows=rows, admitted={}, retakes={}, skip=set(),
                                      session_cells={}, session_gate={}, only=only, own=own)
        return k, {e["key"]: e for e in rep}

    kids = []

    def sleeper():
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        kids.append(p)
        return p
    try:
        k0, r0 = choose(loaded=False)
        ok(k0 == "pa" and not r0["pa"]["own"] and "its own firing com.edge-llm-bench.dashboard-v1.pa is not loaded"
           in r0["pa"]["firing"] and r0["pa"]["firing"].startswith("[shared firing 02:00, 05:30: next "),
           f"own firings not loaded: the shared firing takes the oldest phone as before, its line says why ({k0}; "
           f"{r0['pa']['firing']})")
        k1, r1 = choose(loaded=True)
        ok(k1 == "pb" and r1["pa"]["own"] and r1["pa"]["state"] == "candidate"
           and r1["pa"]["firing"] == f"[own firing 02:00, 05:30: next {now:%F} 05:30] "
           and r1["pb"]["firing"] == f"[shared firing 02:00, 05:30: next {now:%F} 05:30] "
           and r1["ip"]["own"] and r1["ip"]["state"] == "waiting" and r1["desk"]["state"] == "queue",
           f"own firings loaded: the shared firing reports pa (candidate, its own next firing) and takes pb; the "
           f"iPhone waits for its 05:30; the Mac stays in the queue ({k1}; {r1['pa']['firing']}{r1['pa']['state']})")
        k2, r2 = choose(only="pa")
        k3, r3 = choose(only="pb")
        k4, r4 = choose(only="ip")
        ok(k2 == "pa" and list(r2) == ["pa"] and k3 == "pb" and list(r3) == ["pb"]
           and r3["pb"]["firing"] == "[no slot of its own: this invocation only] "
           and k4 is None and r4["ip"]["state"] == "waiting",
           f"--only: the choice among that one phone, the report its line alone; a phone with no slot of its own runs "
           f"by this call; the iPhone at 02:00 waits for its window ({k2}, {k3}, {k4})")

        # one sitting per phone: a sitting running on pa (its device lock held by another process)
        os.makedirs(dj.LOG_DIR, exist_ok=True)
        holder = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time\n"
                                   "fh = open(sys.argv[1], 'a+'); fcntl.flock(fh, fcntl.LOCK_EX)\n"
                                   "print('held', flush=True); time.sleep(60)",
                                   os.path.join(dj.LOG_DIR, ".job.lock.pa")], stdout=subprocess.PIPE, text=True)
        kids.append(holder)
        held = holder.stdout.readline().strip() == "held"
        k5, r5 = choose(only="pa")
        k6, r6 = choose(loaded=False)
        holder.kill()
        holder.wait()
        ok(held and k5 is None and r5["pa"]["state"] == "busy" and "a dashboard sitting is running on it" in r5["pa"]["detail"]
           and k6 == "pb" and r6["pa"]["state"] == "busy",
           f"a sitting running on pa (its .job.lock): pa's own firing takes nothing, the shared firing takes pb, never "
           f"pa ({k5}, {k6}; {r5['pa']['detail'][:60]})")
        k7, _ = choose(only="pa")
        ok(k7 == "pa", f"the lock let go: pa's own firing takes it again ({k7})")

        # the phone's line (queue_cli.py beside the hold): a live keeper waiting goes first
        line = pa["hold"] + ".queue"

        def waiting_proc(hold, script, owner):
            """a process whose command line reads as `queue_cli.py wait <hold> <script> <owner pid>`"""
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "queue_cli.py", "wait",
                                  hold, script, str(owner)])
            kids.append(p)
            return p
        keeper, other = sleeper(), sleeper()
        waiter = waiting_proc(pa["hold"], "lane-x", keeper.pid)
        waiter_else = waiting_proc(pa["hold"] + ".other", "lane-x", keeper.pid)   # waits for another hold
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()

        def put(entries, mtime=None):
            with open(line, "w") as fh:
                json.dump(entries, fh)
            if mtime:
                os.utime(line, (mtime, mtime))

        def hold_by(pid, script):
            with open(pa["hold"], "w") as fh:
                json.dump({"pid": pid, "script": script, "device": "S26", "started": "x"}, fh)
        e_live = {"script": "lane-x", "supervisor": "s", "minutes": 5, "enqueued": "2099-01-01 00:00:00",
                  "waiter": waiter.pid, "ranked": waiter.pid, "owner": keeper.pid}
        put([e_live])
        k8, r8 = choose(only="pa")
        k8b, r8b = choose(loaded=False)
        put([dict(e_live, waiter=gone.pid)])
        k9, _ = choose(only="pa")
        put([dict(e_live, waiter=None)])
        k10, _ = choose(only="pa")
        put([{k: v for k, v in e_live.items() if k not in ("waiter", "ranked", "owner")}])
        k11, _ = choose(only="pa")
        put([dict(e_live, owner=gone.pid)])
        k12, _ = choose(only="pa")
        put([e_live], mtime=10 ** 9)   # the line last written long before the waiter started: a reused pid
        k13, _ = choose(only="pa")
        put([dict(e_live, waiter=other.pid)])   # a live pid that is no queue_cli.py wait: a reused pid too
        k13b, _ = choose(only="pa")
        put([dict(e_live, waiter=waiter_else.pid)])   # a queue_cli.py wait, but for another hold
        k13c, _ = choose(only="pa")
        put([dict(e_live, owner=other.pid)])   # this hold's wait, but given another owner pid: not this entry's
        k13d, _ = choose(only="pa")
        put([e_live])
        hold_by(keeper.pid, "lane-x")    # a live holder's own entry is the one running
        k14 = dj.line_waiting(pa)
        hold_by(gone.pid, "lane-x")      # a dead holder's hold is free for the line: its keeper waiting counts
        k14b = dj.line_waiting(pa)
        hold_by(keeper.pid, "k")         # a keeper's sitting (--hold-held-by): the keeper holds the phone
        dj.HOLD_KEEPER = keeper.pid
        try:
            dj.check_holds(pa, True)
            k15 = "no stop"
        except dj.Busy as e:
            k15 = str(e)
        finally:
            dj.HOLD_KEEPER = None
            os.unlink(pa["hold"])
        ok(k8 is None and "a keeper waits in the phone's line (lane-x, pid" in r8["pa"]["detail"]
           and k8b == "pb" and r8b["pa"]["state"] == "busy",
           f"a keeper waiting in pa's line (a live queue_cli.py wait, its owner alive): pa is busy for its own firing "
           f"and the shared one ({r8['pa']['detail'][:70]})")
        ok((k9, k10, k11, k12, k13, k13b, k13c, k13d) == ("pa",) * 8 and k14 is None
           and (k14b or "").startswith("a keeper waits") and k15 == "no stop",
           f"not counted: a dead waiter, no waiter, an entry of an older keeper without the field, a dead owner, a "
           f"reused pid (started after the line's last write; no queue_cli.py wait; a wait for another hold or "
           f"another owner), a live holder's own entry; a dead holder's is; a keeper's sitting does not read the "
           f"line ({k9}, {k10}, {k11}, {k12}, {k13}, {k13b}, {k13c}, {k13d}, {k14}, {(k14b or '')[:30]}, {k15})")

        # hold_acquire reads the line again under its lock with the hold taken, and gives its hold back when a
        # sibling lane took another name of the phone meanwhile (a fake hold_cli.py that creates the file exclusively)
        cli = os.path.join(base, "hold_cli.py")
        with open(cli, "w") as fh:
            fh.write("import json, os, sys\n"
                     "a = sys.argv[1:]\n"
                     "if a[0] == 'acquire':\n"
                     "    try:\n"
                     "        fd = os.open(a[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)\n"
                     "    except FileExistsError:\n"
                     "        sys.exit('device held')\n"
                     "    os.write(fd, json.dumps({'pid': int(a[3]), 'script': a[2], 'device': 'S26',\n"
                     "                             'started': 'x'}).encode())\n"
                     "    os.close(fd)\n"
                     "elif a[0] == 'release':\n"
                     "    try:\n"
                     "        if json.load(open(a[1])).get('pid') == int(a[2]):\n"
                     "            os.unlink(a[1])\n"
                     "    except (OSError, ValueError):\n"
                     "        pass\n")
        sib = os.path.join(base, "hold_PA.sibling")          # another name of pa alone
        shared = os.path.join(base, "hold_shared")            # a name pb reads too
        pa2 = dict(pa, hold_also_check=[sib, shared, os.path.join(base, "hold.{serial}"),
                                        os.path.join(base, "no-such-dir", "hold")])
        hsched = {"hold_cli": cli, "devices": {"pa": pa2, "pb": {"hold": os.path.join(base, "hold_PB"),
                                                                   "hold_also_check": [shared]}}}
        aliases = dj.alias_holds(hsched, pa2)
        put([e_live])
        try:
            dj.hold_acquire(hsched, pa2)
            a1 = "taken"
        except dj.Busy as e:
            a1 = str(e)
        a1_hold = os.path.exists(pa["hold"])
        os.unlink(line)
        real_hold_release, real_check = dj.hold_release, dj.check_holds
        calls = []

        def counted_release(h):
            calls.append(h)
            return real_hold_release(h)

        def sibling_taken_meanwhile(dev, dry, line=True):
            with open(sib, "w") as fh:   # another lane took the sibling name between the preflight and now
                json.dump({"pid": other.pid, "script": "lane-y", "device": "S26", "started": "x"}, fh)
            return real_check(dev, dry, line=line)
        dj.hold_release, dj.check_holds = counted_release, sibling_taken_meanwhile
        try:
            dj.hold_acquire(hsched, pa2)
            a2 = "taken"
        except dj.Busy as e:
            a2 = str(e)
        finally:
            dj.hold_release, dj.check_holds = real_hold_release, real_check
        a2_hold = os.path.exists(pa["hold"])
        os.unlink(sib)
        with open(sib, "w") as fh:   # a lane holds the phone by its other name: the sitting takes nothing
            json.dump({"pid": other.pid, "script": "lane-y", "device": "S26", "started": "x"}, fh)
        try:
            dj.hold_acquire(hsched, pa2)
            a2b = "taken"
        except dj.Busy as e:
            a2b = str(e)
        a2b_holds = (os.path.exists(pa["hold"]), json.load(open(sib)).get("pid") == other.pid)
        os.unlink(sib)
        h3 = dj.hold_acquire(hsched, pa2)
        a3 = all(json.load(open(p)).get("pid") == os.getpid() for p in (pa["hold"], sib))
        a3_names = list(h3.names)
        dj.hold_release(h3)
        a3_gone = not os.path.exists(pa["hold"]) and not os.path.exists(sib)
        locker = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time\n"
                                   "fh = open(sys.argv[1], 'a+'); fcntl.flock(fh, fcntl.LOCK_EX)\n"
                                   "print('held', flush=True); time.sleep(60)", pa["hold"] + ".queue.lock"],
                                  stdout=subprocess.PIPE, text=True)
        kids.append(locker)
        lheld = locker.stdout.readline().strip() == "held"
        try:
            with dj.line_lock(pa["hold"], wait_s=1):
                a4 = "entered"
        except dj.Busy as e:
            a4 = str(e)
        locker.kill()
        locker.wait()
        with dj.line_lock(pa["hold"], wait_s=1):
            a5 = "entered"
        os.chmod(pa["hold"] + ".queue.lock", 0o444)   # a lock file another user made: flocked read-only
        try:
            with dj.line_lock(pa["hold"], wait_s=1):
                a6 = "entered"
        except dj.Busy as e:
            a6 = str(e)
        try:
            with dj.line_lock(os.path.join(base, "no-such-dir", "hold"), wait_s=1):
                a7 = "entered"
        except dj.Busy as e:
            a7 = str(e)
        ok(aliases == [sib],
           f"alias_holds: the phone's other names that are its alone (not a name another device reads, not one "
           f"with {{serial}} left in, not one in a missing folder) ({aliases})")
        ok(a1.startswith("a keeper waits in the phone's line") and not a1_hold,
           f"hold_acquire: a keeper that queued after the preflight goes first, no hold taken ({a1[:60]})")
        ok(a2.startswith("device held by pid") and "given back" in a2 and not a2_hold and len(calls) == 1,
           f"hold_acquire: a sibling name taken meanwhile = its own holds given back, busy ({a2[:70]})")
        ok(a2b.startswith("hold refused (another name of this phone;") and a2b_holds == (False, True),
           f"hold_acquire: the phone held by a lane under its other name = nothing taken, that hold untouched "
           f"({a2b[:70]})")
        ok(a3 and a3_gone and (h3.cli, h3.path, a3_names) == (cli, pa["hold"], [pa["hold"], sib]),
           f"hold_acquire: a free phone with a quiet line: its hold and its other name are this process's, both "
           f"released after ({a3_names})")
        h4 = dj.hold_acquire(hsched, pa2)
        try:
            a8 = dj.android_prune_has_hold(h4)   # the sitting's close reads the hold hold_acquire returned
        finally:
            dj.hold_release(h4)
        ok(a8 is True, f"android_prune_has_hold reads the handle hold_acquire returns: the prune at the close runs "
                       f"({a8})")
        ok(lheld and a4.startswith("the phone's line stayed locked for 1 s") and a5 == "entered" and a6 == "entered"
           and a7.startswith("the phone's line lock could not be opened"),
           f"line_lock: the line's flock held elsewhere = busy after the wait; free = entered, a read-only lock file "
           f"too; a lock that cannot be opened = busy, never unlocked ({a4[:40]}; {a5}; {a6}; {a7[:45]})")
    finally:
        for p in kids:
            if p.poll() is None:
                p.kill()
                p.wait()
        dj.HOLD_KEEPER, dj.pgrep, dj.iphone_attached = saved

    # the command line, end to end in dry runs (a temp ROOT, the fake adb, no launchd)
    sched_path = os.path.join(base, "schedule.json")
    with open(sched_path, "w") as fh:   # no iPhone here: no devicectl in a dry run on this host
        json.dump(dict(sched, devices={"desk": desk, "pa": pa, "pb": pb},
                       slots=[s for s in slots if s.get("only") != "ip"]), fh)
    queued, units = [], []

    def job(*argv, loaded=False):
        buf, saved_argv = io.StringIO(), sys.argv
        sys.argv = ["dashboard_job.py", *argv, "--schedule", sched_path]
        try:
            with (mock.patch.object(dj, "ROOT", base), mock.patch.object(dj, "pgrep", lambda pattern: []),
                  mock.patch.object(dj, "launchd_loaded", lambda label: loaded),
                  mock.patch.object(dj, "queue_sittings", lambda *a, **k: queued.append(a) or {}),
                  mock.patch.object(dj, "ddp_after", lambda *a, **k: units.append(a)),
                  contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO())):
                try:
                    code = dj.main()
                except SystemExit as e:
                    code = f"usage {e.code}"
        finally:
            sys.argv = saved_argv
        return code, buf.getvalue()

    def line_of(text, key):
        return next((ln for ln in text.splitlines() if ln.split("] ", 1)[-1].startswith(f"  {key} ")), "")
    queued.clear()
    units.clear()
    code, out = job("auto", "--only", "pa", "--dry-run")
    ok(code == dj.EXIT_OK and "auto --only pa @ " in out and "  -> pa" in out and "=== slot pa (Fake PA" in out
       and not line_of(out, "pb") and not queued and not units and "post: $ " in out,
       f"auto --only pa --dry-run: pa's plan alone, no timing queue, no lab unit, its post line (exit {code})")
    queued.clear()
    units.clear()
    code, out = job("auto", "--dry-run", "--as-installed")
    ok(code == dj.EXIT_OK and "  -> pb" in out and "[own firing 02:00, 05:30: next " in line_of(out, "pa")
       and "[shared firing 02:00, 05:30: next " in line_of(out, "pb") and len(queued) == 1 and len(units) == 1,
       f"auto --dry-run --as-installed: pa's line names its own next firing, the shared firing takes pb, asks the "
       f"timing queue once and runs the lab units (exit {code}; {line_of(out, 'pa')[-90:]})")
    code, out = job("auto", "--dry-run", loaded=True)
    code0, out0 = job("auto", "--dry-run", loaded=False)
    ok("  -> pb" in out and "  -> pa" in out0 and "is not loaded in launchd" in line_of(out0, "pa"),
       "auto --dry-run reads launchd: pa's own firing loaded = the shared firing takes pb; not loaded = it takes pa")
    usage = [job(*a)[0] for a in (("pa", "--only", "pa", "--dry-run"), ("auto", "--only", "desk", "--dry-run"),
                                  ("auto", "--only", "", "--dry-run"), ("auto", "--as-installed"),
                                  ("auto", "--only", "pa", "--dry-run", "--as-installed"))]
    ok(usage == ["usage 2"] * 5, f"--only only with auto and a phone (an empty key refused, never the shared "
                                 f"firing); --as-installed only with auto --dry-run ({usage})")
    wrapped = subprocess.run([sys.executable, os.path.join(ROOT, "bench"), "dashboard-job", "auto", "--only", "",
                              "--dry-run"], capture_output=True, text=True, timeout=300,
                             env=dict(os.environ, EDGE_LLM_BENCH_DEVICE_IDS=os.path.join(base, "no-ids.json")))
    ok(wrapped.returncode == 2 and "--only : no device key" in wrapped.stderr,
       f"bench dashboard-job auto --only '': the wrapper hands the empty key on and dashboard_job.py refuses it "
       f"(exit {wrapped.returncode}; {wrapped.stderr.strip()[-80:]})")
    with open(sched_path, "w") as fh:
        json.dump(dict(sched, devices={"pa": pa}), fh)   # a slot names ip, not in this schedule
    code, _ = job("auto", "--dry-run")
    ok(code == dj.EXIT_CONFIG, f"a slot that names no device of the schedule: exit {code} (config)")

    # the plists: one per firing, rendered from the template
    template = open(dashboard_plists.TEMPLATE, encoding="utf-8").read()
    plists = dashboard_plists.render(real, template, "/r", "/h")
    parsed = {label: plistlib.loads(text.encode()) for label, text in plists.items()}
    shared, s26, iph = (parsed.get(f"com.edge-llm-bench.dashboard-v1{x}") or {} for x in ("", ".s26", ".iphone18pro"))
    ends = lambda word: sorted(k.split(".")[-2] for k in parsed if k.endswith(f".{word}"))      # noqa: E731
    mornings = sorted(k for k, d in real["devices"].items() if (d.get("release_mornings") or {}).get("on"))
    ok((ends("evening"), ends("files"), ends("release"), len(parsed)) == (["iphone18pro", "pixel11pro", "pixel8a", "s26"], ["winpc"], mornings, 12 + len(mornings)),
       f"dashboard_plists: an evening step for each phone and for no machine of its own, a look at the files for a machine with files_at, "
       f"one for the release mornings of a machine that has them on, and seven more ({ends('evening')}; {ends('files')}; {ends('release')}; {len(parsed)})")
    ok(sorted(k for k in parsed if not k.endswith((".evening", ".files", ".release"))) == [
                          "com.edge-llm-bench.dashboard-v1", "com.edge-llm-bench.dashboard-v1.iphone18pro",
                          "com.edge-llm-bench.dashboard-v1.linux-cpu", "com.edge-llm-bench.dashboard-v1.pixel11pro",
                          "com.edge-llm-bench.dashboard-v1.pixel8a", "com.edge-llm-bench.dashboard-v1.s26",
                          "com.edge-llm-bench.dashboard-v1.winpc"]
       and shared["ProgramArguments"][2].endswith("cd /r && ./bench dashboard-job auto")
       and "/h/google-cloud-sdk/bin" in shared["ProgramArguments"][2]
       and s26["ProgramArguments"][2].endswith("cd /r && ./bench dashboard-job auto --only s26")
       and s26["StartCalendarInterval"] == [{"Hour": 2, "Minute": 0}, {"Hour": 5, "Minute": 30}]
       and iph["StartCalendarInterval"] == [{"Hour": 5, "Minute": 30}]
       and shared["StandardOutPath"] == "/r/logs/dashboard-job/launchd.out"
       and s26["StandardErrorPath"] == "/r/logs/dashboard-job/launchd.s26.err" and s26["RunAtLoad"] is False,
       f"dashboard_plists: seven well-formed firing plists (the evening steps and the files apart), the shared firing's command and times as before, each phone's "
       f"`auto --only <key>` at its slots' times with its own log ({sorted(parsed)})")
    odd = {label: plistlib.loads(text.encode())
           for label, text in dashboard_plists.render(real, template, "/r/My Repo & co", "/h/A&B").items()}
    odd_s26 = odd["com.edge-llm-bench.dashboard-v1.s26"]
    ok(odd_s26["ProgramArguments"][2].endswith("cd '/r/My Repo & co' && ./bench dashboard-job auto --only s26")
       and "/h/A&B/google-cloud-sdk/bin" in odd_s26["ProgramArguments"][2]
       and odd_s26["StandardOutPath"] == "/r/My Repo & co/logs/dashboard-job/launchd.s26.out",
       f"dashboard_plists: a checkout path with a space and an & stays one shell word and well-formed XML "
       f"({odd_s26['ProgramArguments'][2][-70:]})")
    dashed = json.loads(json.dumps(real))
    dashed["devices"]["s26"]["display"] = "Galaxy S26 -- bench-"
    tricky = {label: plistlib.loads(text.encode())
              for label, text in dashboard_plists.render(dashed, template, "/r/__HOME__/checkout", "/h").items()}
    t_s26 = tricky["com.edge-llm-bench.dashboard-v1.s26"]
    ok(t_s26["ProgramArguments"][2].endswith("cd /r/__HOME__/checkout && ./bench dashboard-job auto --only s26")
       and t_s26["StandardErrorPath"] == "/r/__HOME__/checkout/logs/dashboard-job/launchd.s26.err",
       f"dashboard_plists: one pass (a checkout path holding a placeholder's name stays as it is) and a display "
       f"name with -- in the comment renders ({t_s26['ProgramArguments'][2][-60:]})")


# a stand-in for the rank tool queue_cli.py reads (QUEUE_RANK_TOOL): it reads a process's argv and start environment
# (/proc on Linux, sysctl KERN_PROCARGS2 on macOS) and ranks QUIET_CLASS=bench at 2 (the bench rank),
# QUIET_LANE=testfast at 1, anything else at 5 (the default)
FAKE_RANK_TOOL = r'''
import ctypes, struct, sys
from types import SimpleNamespace
TABLE = __file__


def table():
    return [(1, "testfast")], 5, 2


def words_of(pid):
    """(argv, environment) as the process was started, a list of byte strings each."""
    if sys.platform != "darwin":
        return (open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")[:-1],
                open(f"/proc/{pid}/environ", "rb").read().split(b"\0")[:-1])
    libc = ctypes.CDLL(None, use_errno=True)
    mib, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(1 << 20)
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0):
        raise OSError("sysctl KERN_PROCARGS2")
    raw = buf.raw[:size.value]
    n = struct.unpack("i", raw[:4])[0]
    words = raw[4:].split(b"\0", 1)[1].lstrip(b"\0").split(b"\0")
    return words[:n], words[n:]


def proc(pid, refresh=False):
    try:
        argv, raw = words_of(int(pid))
    except (OSError, ValueError, IndexError, struct.error):
        return None
    env = dict(x.decode(errors="replace").split("=", 1) for x in raw if b"=" in x)
    return SimpleNamespace(pid=int(pid), argv=[a.decode(errors="replace") for a in argv], env=env, cwd="", start=0,
                           stopped=False)


def script(argv):
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 1
    return i if i < len(argv) and argv[i].endswith(".py") else None


def match(env, label, text, cwd):
    return (1, "testfast", "QUIET_LANE") if env.get("QUIET_LANE") == "testfast" else None


class Job:
    def __init__(self, p, kind):
        if p.env.get("QUIET_CLASS", "").strip().lower() == "bench":
            self.rank, self.why = 2, "QUIET_CLASS=bench"
        elif p.env.get("QUIET_LANE") == "testfast":
            self.rank, self.why = 1, "testfast in QUIET_LANE"
        else:
            self.rank, self.why = 5, "no key"
'''

# another process's keeper: queue_cli.py enqueue + wait as its own owner, then it holds the phone `hold_s` seconds,
# writes "<script> <acquired> <released>" to its marker file and gives the phone back
OTHER_KEEPER = r'''
import importlib.util, os, sys, time
qcli, hold, script, hold_s, marker = sys.argv[1:6]
spec = importlib.util.spec_from_file_location("queue_cli", qcli)
qc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qc)
qc.enqueue(hold, script, "lane", 5)
sys.stdout = open(os.devnull, "w")
rc = qc.wait(hold, script, str(os.getpid()), 600, 0.5)
got = time.time()
time.sleep(float(hold_s))
qc.device_hold.HOLD = os.path.abspath(hold)
qc.device_hold.release(pid=os.getpid())
with open(marker, "a") as fh:
    fh.write(f"{script} {got} {time.time()} {rc}\n")
'''

# a run on the phone as `gtimeout ... bench matrix` makes one: a leader, and under it a process that opened a process
# group of its own (a nested timeout does), whose pid it writes to argv[1]; both stay 60 s
NESTED_RUN = r'''
import os, subprocess, sys, time
if len(sys.argv) > 2:
    os.setpgid(0, 0)
    with open(sys.argv[1] + ".tmp", "w") as fh:
        fh.write(str(os.getpid()))
    os.replace(sys.argv[1] + ".tmp", sys.argv[1])
else:
    subprocess.Popen([sys.executable, __file__, sys.argv[1], "child"])
time.sleep(60)
'''

# a dashboard job of its own: it takes the phone in its turn in the line, then (argv[5]: the run's script) starts a run
JOB_IN_LINE = r'''
import datetime, sys
sys.path.insert(0, sys.argv[1])
import dashboard_job as dj
dj.WATCH_POLL_S = 0.2
h = dj.line_join({"hold_cli": sys.argv[2]}, {"platform": "android", "hold": sys.argv[3]},
                 datetime.datetime.now() + datetime.timedelta(seconds=300), 10, "x")
dj.run_on_phone(h, [sys.executable, sys.argv[5], sys.argv[4]])
'''


def line_tools():
    """The folder with the sibling lanes' queue_cli.py, device_hold.py and hold_cli.py (they are not in this
    repository): EDGE_LLM_BENCH_LINE_TOOLS, or where schedule.json's hold_cli is on the host that runs the job; None
    where neither has them."""
    folder = os.environ.get("EDGE_LLM_BENCH_LINE_TOOLS")
    if not folder:
        with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")) as fh:
            folder = os.path.dirname(os.path.expanduser(json.load(fh).get("hold_cli") or ""))
    return folder if folder and all(os.path.exists(os.path.join(folder, f))
                                    for f in ("queue_cli.py", "device_hold.py", "hold_cli.py")) else None


def line_cases(tmp, dj):
    """A phone's own firing in the phone's line (§13): scripts/line_keeper.py with the real queue_cli.py and
    device_hold.py (line_tools: they are not in this repository) and a stand-in rank tool, on Linux and macOS: a keeper
    ahead goes first; the own firing's keeper (the bench rank) goes before keepers of a worse rank, one that came
    earlier and one that comes later; at its turn the hold names the job and the keeper is gone; no room left: it leaves
    the line and says what it waited behind, and no turn is taken past the latest start; a keeper or a job killed at any
    of these points leaves neither an entry that blocks the line nor a hold no one gives back; a job killed hard under a
    run keeps the phone until the run is over; the shared firing's check sees the keeper waiting."""
    print("--- the phone's line: the own firing's keeper (§13)")
    import line_keeper
    import phone_line
    tools = line_tools()
    if tools is None:
        print("  skip the line cases: EDGE_LLM_BENCH_LINE_TOOLS "
              f"({os.environ.get('EDGE_LLM_BENCH_LINE_TOOLS') or 'unset'}), or the folder of schedule.json's hold_cli, "
              "must have the sibling lanes' queue_cli.py, device_hold.py and hold_cli.py")
        return
    qcli = os.path.join(tools, "queue_cli.py")
    base = os.path.join(tmp, "line")
    os.makedirs(base)

    def script_file(name, text):
        path = os.path.join(base, name)
        with open(path, "w") as fh:
            fh.write(text)
        return path
    rank_tool = script_file("fake_quiet_rank.py", FAKE_RANK_TOOL)
    other = script_file("other_keeper.py", OTHER_KEEPER)
    nested = script_file("nested_run.py", NESTED_RUN)
    job_py = script_file("job_in_line.py", JOB_IN_LINE)
    saved_env = {k: os.environ.get(k) for k in ("QUEUE_RANK_TOOL", "QUEUE_RANK_STABLE_S", "QUIET_LANE", "QUIET_CLASS")}
    os.environ.update(QUEUE_RANK_TOOL=rank_tool, QUEUE_RANK_STABLE_S="0")
    os.environ.pop("QUIET_LANE", None)
    os.environ.pop("QUIET_CLASS", None)
    schedule = {"hold_cli": os.path.join(tools, "hold_cli.py")}
    kids = []
    me = os.getpid()

    def spawn(cmd, **kw):
        p = subprocess.Popen(cmd, **kw)
        kids.append(p)
        return p

    def phone(name):
        return {"platform": "android", "hold": os.path.join(base, f".device_hold.{name}"), "display": name,
                "identifier": name}

    def hold_by(dev, pid, script):
        with open(dev["hold"], "w") as fh:
            json.dump({"pid": pid, "script": script, "device": "x", "started": "x"}, fh)

    def held_phone(name):
        """a phone another lane holds"""
        dev = phone(name)
        hold_by(dev, spawn(["sleep", "300"]).pid, "lane-holder")
        return dev

    def line_of(dev):
        try:
            return json.load(open(dev["hold"] + ".queue"))
        except (OSError, ValueError):
            return []

    def until(cond, s=30):
        end = time.time() + s
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.2)
        return False

    def waiting(dev, script):
        return any(e.get("script") == script and e.get("waiter") for e in line_of(dev))

    def keeper(dev, script, hold_s, marker, lane=None):
        env = dict(os.environ)
        if lane:
            env["QUIET_LANE"] = lane
        return spawn([sys.executable, other, qcli, dev["hold"], script, str(hold_s), marker], env=env)

    def join(dev, s, what="x", tool=None):
        """line_join with a latest start `s` seconds ahead -> its PhoneHold, or the exception as it is"""
        try:
            return dj.line_join(tool or schedule, dev, datetime.datetime.now() + datetime.timedelta(seconds=s), 10, what)
        except Exception as e:  # noqa: BLE001
            return e

    def join_bg(dev, s=120, tool=None):
        box = {}

        def run():
            box["h"] = join(dev, s, "the test's room", tool)
            box["at"] = time.time()
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t, box

    def markers(path):
        try:
            return [ln.split() for ln in open(path)]
        except OSError:
            return []

    def own_keeper(dev):
        """the pid of the own firing's keeper that waits in the line"""
        return next((e["waiter"] for e in line_of(dev) if e.get("script") == dj.LINE_SCRIPT and e.get("waiter")), None)

    def taken(h):
        return isinstance(h, dj.PhoneHold)
    try:
        # (a) a keeper ahead of it (rank 1) takes the phone first; then the own firing, whose hold names the job, with
        # the record a dead job's hold is judged by, and no keeper left; it gives the phone back once
        pa, mark_a = held_phone("pa"), os.path.join(base, "a.marks")
        keeper(pa, "lane-first", 2, mark_a, lane="testfast")
        a_wait = until(lambda: waiting(pa, "lane-first"))
        t, box = join_bg(pa)
        a_join = until(lambda: waiting(pa, dj.LINE_SCRIPT))
        a_shared = dj.line_waiting(pa) or ""
        a_keeper = own_keeper(pa)
        os.unlink(pa["hold"])
        t.join(60)
        got, a_marks = box.get("h"), markers(mark_a)
        a_hold, a_line, a_own = {}, line_of(pa), "?"
        if taken(got):
            a_hold = json.load(open(pa["hold"]))
            try:
                dj.check_holds(pa, False)
                a_own = "own"
            except dj.Busy as e:
                a_own = str(e)
            dj.hold_release(got)
            dj.hold_release(got)
        ok(a_wait and a_join and taken(got) and a_marks and float(a_marks[0][2]) <= box["at"] and a_own == "own"
           and a_hold.get("pid") == me and [me] == [p for p, _ in a_hold["job"]["ancestors"]]
           and os.getpgid(0) in a_hold["job"]["groups"] and a_line == [] and not phone_line.pid_alive(a_keeper)
           and not os.path.exists(pa["hold"]),
           f"line: a keeper ahead (rank 1) has the phone first; then the hold names the job itself, no keeper and no "
           f"entry left, and the phone goes back ({got if not taken(got) else a_hold}; {a_marks}; {a_own})")
        ok("a keeper waits in the phone's line" in a_shared,
           f"line: the shared firing's check sees the own firing's keeper waiting ({a_shared[:90]})")

        # (b) the bench rank, whatever QUIET_LANE the launch environment had: before rank 5, one that joined earlier and
        # one that joins later; after a better rank, one that joins later too
        pb, mark_b = held_phone("pb"), os.path.join(base, "b.marks")
        keeper(pb, "lane-early5", 1, mark_b)
        b_w1 = until(lambda: waiting(pb, "lane-early5"))
        with mock.patch.dict(os.environ, {"QUIET_LANE": "testfast"}):
            t, box = join_bg(pb)
            b_w2 = until(lambda: waiting(pb, dj.LINE_SCRIPT))
        keeper(pb, "lane-late5", 1, mark_b)
        keeper(pb, "lane-late1", 1, mark_b, lane="testfast")
        b_w3 = until(lambda: waiting(pb, "lane-late5") and waiting(pb, "lane-late1"))
        os.unlink(pb["hold"])
        t.join(60)
        got, b_before = box.get("h"), [m[0] for m in markers(mark_b)]
        if taken(got):
            dj.hold_release(got)
        b_after = until(lambda: len(markers(mark_b)) == 3, 30)
        order = [m[0] for m in sorted(markers(mark_b), key=lambda m: float(m[1]))]
        ok(b_w1 and b_w2 and b_w3 and taken(got) and b_before == ["lane-late1"] and b_after
           and order == ["lane-late1", "lane-early5", "lane-late5"],
           f"line: the own firing's keeper (bench rank 2) goes before a rank-5 keeper that joined earlier and one "
           f"that joined later, which then go in their arrival order, and after a better rank that joined later, with a "
           f"QUIET_LANE of that rank in its own environment ({got if not taken(got) else 'held'}; {b_before}; "
           f"{order})")

        # (c) no room: the holder stays; at its latest start the keeper leaves the line and says what it waited behind:
        # the holder and a better rank, not the rank-5 keeper that goes after it
        pc, mark_c = held_phone("pc"), os.path.join(base, "c.marks")
        c_holder = json.load(open(pc["hold"]))["pid"]
        keeper(pc, "lane-behind", 0, mark_c)
        keeper(pc, "lane-ahead", 0, mark_c, lane="testfast")
        c_w = until(lambda: waiting(pc, "lane-behind") and waiting(pc, "lane-ahead"))
        t0 = time.time()
        c = join(pc, start_s(4), "release_by 08:00 less the anchor phase ~30m and a ~1h")
        c_s = time.time() - t0
        ok(c_w and isinstance(c, dj.NoRoom) and str(c).startswith("line: no room left: release_by 08:00")
           and f"behind the holder lane-holder (pid {c_holder}" in str(c) and "lane-ahead" in str(c)
           and "lane-behind" not in str(c) and "left the line" in str(c) and not waiting(pc, dj.LINE_SCRIPT)
           and not any(e.get("script") == dj.LINE_SCRIPT for e in line_of(pc)) and c_s < 30,
           f"line: no room left: the keeper leaves the line at its latest start; the reason names the holder and who is "
           f"served before it, no one behind it ({c_s:.0f} s; {c})")
        c2 = join(phone("pc2"), -1, "past")
        ok(isinstance(c2, dj.NoRoom) and "has passed; the line not joined" in str(c2),
           f"line: a latest start already past: the line is not joined ({c2})")
        # the phone comes free just after the latest start, before the wait reads its clock again: not taken
        pc3 = held_phone("pc3")
        end = datetime.datetime.now() + datetime.timedelta(seconds=3)
        t, box = join_bg(pc3, 3)
        while datetime.datetime.now() < end + datetime.timedelta(seconds=0.1):
            time.sleep(0.02)
        os.unlink(pc3["hold"])
        t.join(60)
        ok(isinstance(box.get("h"), dj.NoRoom) and not os.path.exists(pc3["hold"]) and line_of(pc3) == [],
           f"line: a phone that comes free after the latest start is not taken ({box.get('h')})")
        # a keeper that gives no word (stopped, or blocked on the line's lock): the job does not wait for it for good
        mute = script_file("mute_keeper.py", "import sys\nsys.stdin.read()\n")
        with mock.patch.object(dj, "LINE_KEEPER", mute), mock.patch.object(dj, "LINE_GRACE_S", 1):
            t0 = time.time()
            t, box = join_bg(phone("pc4"), 2)
            t.join(40)
        ok(isinstance(box.get("h"), dj.NoRoom) and "gave no word" in str(box["h"]) and time.time() - t0 < 30,
           f"line: a keeper that gives no word by the latest start is stopped, the job goes on ({box.get('h')})")

        # (d) the job killed while it waits: its keeper takes the entry out of the line and stops
        pd = held_phone("pd")
        job = spawn([sys.executable, job_py, os.path.join(ROOT, "scripts"), schedule["hold_cli"], pd["hold"],
                     os.path.join(base, "d.pid"), nested], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        d_wait = until(lambda: waiting(pd, dj.LINE_SCRIPT))
        d_keeper = own_keeper(pd)
        job.kill()
        job.wait()
        d_gone = until(lambda: not line_of(pd) and not phone_line.pid_alive(d_keeper), 20)
        ok(d_wait and d_gone, f"line: the job killed while it waits: its keeper takes the entry out of the line "
                              f"({d_wait}, {d_gone}: {line_of(pd)})")

        # (e) the stale-entry rule: an entry of an earlier own firing whose keeper was killed hard goes before this
        # one joins (an entry another lane keeps stays)
        pe = phone("pe")
        with open(pe["hold"] + ".queue", "w") as fh:
            json.dump([{"script": dj.LINE_SCRIPT, "supervisor": "x", "minutes": 5, "enqueued": "2026-12-22 23:00:00",
                        "waiter": None, "ranked": None},
                       {"script": "lane-kept", "supervisor": "x", "minutes": 5, "enqueued": "2026-12-22 23:01:00",
                        "waiter": None}], fh)
        h = join(pe, 60)
        e_line = [e.get("script") for e in line_of(pe)]
        if taken(h):
            dj.hold_release(h)
        ok(taken(h) and e_line == ["lane-kept"],
           f"line: the stale-entry rule: an earlier keeper's entry of its own goes, another lane's stays ({h}; {e_line})")

        # (f) the keeper killed hard while it waits: the job sees it end and takes nothing; the entry it leaves blocks
        # no one (the next lane's keeper goes)
        pf, mark_f = held_phone("pf"), os.path.join(base, "f.marks")
        t, box = join_bg(pf)
        f_wait = until(lambda: own_keeper(pf) is not None)
        os.kill(own_keeper(pf), signal.SIGKILL)
        t.join(60)
        keeper(pf, "lane-next", 0, mark_f)
        until(lambda: waiting(pf, "lane-next"))
        os.unlink(pf["hold"])
        f_next = until(lambda: len(markers(mark_f)) == 1, 30)
        ok(f_wait and type(box.get("h")) is dj.Busy and "ended without the hold" in str(box["h"]) and f_next,
           f"line: a keeper killed hard while it waits: the job takes nothing, the entry it leaves blocks no one "
           f"({box.get('h')}; {f_next})")

        # (g) the job killed hard under a run: what it started on the phone runs on, so its hold keeps the phone from the
        # next keeper until the last of it, a process group the run opened itself included, is over
        pg, mark_g, pid_g = phone("pg"), os.path.join(base, "g.marks"), os.path.join(base, "g.pid")
        job = spawn([sys.executable, job_py, os.path.join(ROOT, "scripts"), schedule["hold_cli"], pg["hold"], pid_g, nested],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        g_run = until(lambda: os.path.exists(pid_g))
        inner = int(open(pid_g).read()) if g_run else 0
        g_named = until(lambda: inner in (phone_line.read_hold(pg["hold"]) or {}).get("job", {}).get("groups", []), 20)
        g_hold = phone_line.read_hold(pg["hold"]) or {}
        leader = os.getsid(inner) if inner else 0
        job.kill()
        job.wait()
        keeper(pg, "lane-after", 0, mark_g, lane="testfast")
        time.sleep(3)
        g_kept = [not markers(mark_g) and phone_line.names_pid(pg["hold"], job.pid)]
        if leader:
            os.kill(leader, signal.SIGKILL)     # the run's leader dies, what it opened in its own group runs on
        time.sleep(3)
        g_kept.append(not markers(mark_g) and phone_line.names_pid(pg["hold"], job.pid))
        if inner:
            os.kill(inner, signal.SIGKILL)
        g_after = until(lambda: len(markers(mark_g)) == 1, 30)
        ok(g_run and g_named and g_hold.get("pid") == job.pid and g_kept == [True, True] and g_after,
           f"line: a job killed hard under a run: no lane gets the phone while anything of the run is left, its own "
           f"process group or one it opened; then the next keeper does ({g_hold}; {g_kept}; {g_after})")

        # (h) a second keeper of the same sitting is refused and leaves the live keeper's entry as it is; a keeper takes
        # out only its own entry
        ph = held_phone("ph")
        t, box = join_bg(ph, 60)
        h_wait = until(lambda: waiting(ph, dj.LINE_SCRIPT))
        before = line_of(ph)
        h2 = join(ph, 30)
        after = line_of(ph)
        os.unlink(ph["hold"])
        t.join(60)
        if taken(box.get("h")):
            dj.hold_release(box["h"])
        ok(h_wait and "another keeper of this phone's dashboard sitting" in str(h2) and before == after
           and taken(box.get("h")),
           f"line: a second keeper of the same sitting is refused and the first keeps its place, its time and its entry "
           f"({h2}; {before} {'==' if before == after else '!='} {after})")
        qc = line_keeper.load_queue_cli(qcli)
        ln = line_keeper.Line(qc, phone("ph2")["hold"], dj.LINE_SCRIPT)
        locks, real_locked = [], qc.locked

        def locked(lock):
            locks.append(lock)
            return real_locked(lock)
        with mock.patch.object(qc, "locked", locked):
            h_in = ln.join(5)
            h_locks = len(locks)
        successor = dict(line_of(phone("ph2"))[0], waiter=me + 1, ranked=me + 1, owner=me + 1)
        with open(ln.hold + ".queue", "w") as fh:
            json.dump([successor], fh)
        ln.leave()
        ok(h_in and h_locks == 1 and line_of(phone("ph2")) == [successor],
           f"line: a keeper joins in one change of the line, and takes out no entry of a later keeper ({h_locks}; "
           f"{line_of(phone('ph2'))})")

        # (i) a signal while the hold is being created: the hold tool is stopped neither before its record is in the
        # file nor after; what it made goes back
        slow = os.path.join(base, "slow-tools")
        os.makedirs(slow)
        for f in ("queue_cli.py", "hold_cli.py", "device_hold.py"):
            shutil.copyfile(os.path.join(tools, f), os.path.join(slow, f))
        with open(os.path.join(slow, "device_hold.py"), "a") as fh:
            fh.write("\n\n_fdopen = os.fdopen\n\n\ndef _slow_fdopen(fd, *a, **k):\n"
                     "    if os.path.exists(HOLD) and os.path.getsize(HOLD) == 0:\n"
                     "        open(HOLD + '.empty', 'w').close()\n        end = time.time() + 60\n"
                     "        while time.time() < end and not os.path.exists(HOLD + '.told'):\n            time.sleep(0.05)\n"
                     "    return _fdopen(fd, *a, **k)\n\n\nos.fdopen = _slow_fdopen\n")
        pi = phone("pi")
        t, box = join_bg(pi, 60, {"hold_cli": os.path.join(slow, "hold_cli.py")})
        i_empty = until(lambda: os.path.exists(pi["hold"] + ".empty"))
        i_keeper = own_keeper(pi)
        os.kill(i_keeper, signal.SIGTERM)
        open(pi["hold"] + ".told", "w").close()
        t.join(60)
        ok(i_empty and type(box.get("h")) is dj.Busy and not os.path.exists(pi["hold"]) and line_of(pi) == [],
           f"line: a keeper stopped by a signal between the hold file's creation and its record: no hold and no entry "
           f"left ({box.get('h')}; {os.path.exists(pi['hold'])})")
    finally:
        for p in kids:
            if p.poll() is None:
                p.kill()
                p.wait()
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def start_s(least):
    """The seconds a child process gets that must have begun by then: `least`, more on a busy host (what ten Pythons take
    there to start one after the other)."""
    t0 = time.time()
    subprocess.run([sys.executable, "-c", "import json, subprocess"])
    return max(least, 10 * (time.time() - t0))


class FakePhone:
    """An Android phone's models/ as the job and the runner see it: `adb` stands in for the runner's (device_probe.adb),
    `sh` for the job's. A file has a size, a time, the sha256 of its bytes (the name of the blob it was pushed from) and
    the runner's marker; `gb` is the free space with nothing on it, in the job's GB."""
    MODELS = "/data/local/tmp/llmbench/models/"

    def __init__(self, gb=100.0):
        self.gb, self.files, self.marks, self.pushed, self.removed, self.clock = gb, {}, {}, [], [], 1000
        self.readable = True

    def put(self, name, local, marked=True, size=None):
        self.clock += 1
        size = os.path.getsize(local) if size is None else size
        sha = os.path.basename(os.path.realpath(local))
        if not re.fullmatch("[0-9a-f]{64}", sha):
            with open(local, "rb") as fh:
                sha = hashlib.sha256(fh.read()).hexdigest()
        self.files[self.MODELS + name] = (size, self.clock, sha)
        self.marks.pop(self.MODELS + name, None)
        if marked:
            self.marks[self.MODELS + name] = self.files[self.MODELS + name]

    def names(self):
        return sorted(p[len(self.MODELS):] for p in self.files)

    def name(self, path):
        """What the job calls `path`: its name under models/, or <name>@<build> for a side build's cache."""
        m = re.search("/engines/([^/]+)/models/(.+)", path)
        return f"{m[2]}@{m[1]}" if m else path[len(self.MODELS):]

    def shell(self, cmd):
        if not self.readable:
            raise subprocess.CalledProcessError(1, "adb")
        out = []

        def state(path):
            if path in self.files:
                out.append("%d %d" % self.files[path][:2])
            if path in self.marks:
                out.append("%d %d %s" % self.marks[path])
        if cmd.startswith("echo '@ "):
            for path in re.findall("echo '@ (/[^']*)'", cmd):
                out.append("@ " + path)
                state(path)
            out.append("@ end")
        elif "du -sk ./*" in cmd:
            sizes = {}
            for path, f in self.files.items():
                if "/markers/" in path or "/engines/" in path and "xnnpack_cache" not in path:
                    continue
                name = "./" + path[len(self.MODELS):].split("/")[0] if path.startswith(self.MODELS) else (
                    path[path.index("engines/"):])
                sizes[name] = sizes.get(name, 0) + f[0]
            out += [f"{n // 1024}\t{name}" for name, n in sizes.items()] + ["DONE"]
        elif cmd.startswith("ls ") and "/markers" in cmd:
            out += [os.path.basename(p) for p in self.files if "/markers/" in p] + ["DONE"]
        elif cmd.startswith("df -k"):
            out.append(f"/dev 1 1 {int(self.gb * 1e6) - sum(f[0] for f in self.files.values()) // 1024} 1% /data")
        elif cmd.startswith("rm "):
            for word in shlex.split(cmd)[2:]:
                for path in [p for p in list(self.files) if fnmatch.fnmatch(p, word) or p.startswith(word + "/")]:
                    self.removed.append(self.name(path))
                    del self.files[path]
                self.marks = {p: m for p, m in self.marks.items() if not (fnmatch.fnmatch(p, word) or p + ".sha256" == word)}
        elif cmd.startswith("sha256sum "):
            out += [self.files[p][2] + "  x" for p in shlex.split(cmd)[1:2] if p in self.files]
        elif cmd.startswith("stat -c "):
            state(shlex.split(cmd)[3])
        elif cmd.startswith("echo '"):
            line, path = cmd[len("echo '"):].split("' > ")
            size, when, sha = line.split()
            self.marks[path[:-len(".sha256")]] = (int(size), int(when), sha)
        return "\n".join(out) + "\n"

    def adb(self, args, serial=None, timeout=30, retries=3, until=None):
        if args[0] == "push":
            self.pushed.append((args[2][len(self.MODELS):], args[1]))
            self.put(args[2][len(self.MODELS):], args[1], marked=False)
            return ""
        return self.shell(" ".join(args[1:]))

    def sh(self, cmd, timeout=60, env=None, cwd=None):
        try:
            return 0, self.shell(" ".join(cmd[4:])) if cmd[:1] == ["adb"] else ""
        except subprocess.CalledProcessError:
            return 1, ""


class NightBench:
    """One phone with two storage halves (a, b) and an extra file (x), a host cache that has their models, and dj with
    everything outside the job faked: the clock, the phone, the runs. What it takes of a sitting or an evening is the
    job's own code."""

    def __init__(self, tmp, dj, name):
        self.dj, self.rc, self.key = dj, dj.phone_runner(), "nb"
        self.base = os.path.join(tmp, "night-bench-" + name)
        os.makedirs(os.path.join(self.base, "blobs"))
        os.makedirs(os.path.join(self.base, "results", "raw"))
        self.hub, self.phone, self.made, self.runs, self.ledger = {}, FakePhone(), [], {}, []
        self.lengths = {"stages": {}, "launches": {}, "rounds": {}, "leads": {}}
        self.records, self.missing, self.turns, self.builds = {}, {}, [], {}
        self.anchors = self.cells("anchors", ("m/anchor", 0.4))
        self.a = self.cells("a", ("m/a1", 4.0), ("m/a2", 3.0))
        self.b = self.cells("b", ("m/b1", 2.0))
        self.x = self.cells("x", ("m/x1", 1.0))
        self.whole = self.cells("whole", ("m/a1", 4.0), ("m/a2", 3.0), ("m/b1", 2.0))
        self.dev = {"platform": "android", "display": "Night", "identifier": "NB", "serial": "NB", "release_by": "08:00",
                    "hold": os.path.join(self.base, ".device_hold"), "storage_gb_full": 20, "timeout_hours": 6,
                    "split": [{"cells": self.a, "min_free_gb": 8}, {"cells": self.b, "min_free_gb": 3}],
                    "extra_cells": [{"cells": self.x, "tag": "x", "min_free_gb": 2}]}
        self.schedule = {"anchors": self.anchors, "cells": self.whole, "devices": {"nb": self.dev},
                         "hold_cli": os.path.join(self.base, "hold_cli.py"), "retry": {"busy_poll_minutes": 60},
                         "slots": [{"at": "02:00", "device": "auto"}, {"at": "02:00", "device": "auto", "only": "nb"}],
                         "evening_send": {"from": "20:30", "until": "01:50"}}
        with open(self.schedule["hold_cli"], "w") as fh:
            fh.write(FAKE_HOLD_CLI)

    def blob(self, name, gb):
        """A file of the host's cache: named by a sha256, as big as said and holding nothing."""
        path = os.path.join(self.base, "blobs", hashlib.sha256(name.encode()).hexdigest())
        with open(path, "wb") as fh:
            fh.truncate(int(gb * 1e9))
        return path

    def cells(self, name, *models):
        rows = []
        for model, gb in models:
            file = model.split("/")[1] + ".litertlm"
            self.hub[(model, file)] = self.blob(file, gb)
            rows.append(f"android litert-lm {model} short-chat backend=cpu file={file}" + " anchor=1" * (name == "anchors"))
        path = os.path.join(self.base, f"night-android-{name}.cells")
        with open(path, "w") as fh:
            fh.write("\n".join(rows) + "\n")
        return path

    def cached(self, repo, f, revision=None):
        return self.hub.get((repo, f))

    def stage(self, *cells):
        """Every model file of these cells files on the phone, as the runner leaves them."""
        with mock.patch.object(self.rc, "host_copy", self.cached):
            for c in [c for f in cells for c in self.dj.part_copies(f, self.dev)]:
                self.phone.put(c.path[len(FakePhone.MODELS):], c.local)

    def on(self, now, **patches):
        """The context everything runs in: `now` is the job's and the runner's clock."""
        real = datetime.datetime

        class Clock(real):
            at = None

            @classmethod
            def now(cls, tz=None):
                return cls.at if tz is None else cls.at.astimezone(tz)
        Clock.at, self.clock = now, Clock
        dj, stack = self.dj, contextlib.ExitStack()
        everything = {"sh": self.phone.sh, "LOG_DIR": self.base, "ROOT": self.base, "NO_SEND": ("02:00", "07:00"),
                      "SEND_LIMIT": None, "HOLD_KEEPER": None, "android_state": lambda s: "device",
                      "use_adb_server": lambda *a, **k: None, "open_log": lambda name: None, "device_lock": lambda k: None,
                      "_unlock": lambda k: None, "choose_lock": lambda: None, "choose_unlock": lambda: None,
                      "phone_gate_env": lambda *a, **k: {}, "quiet_lock_take": lambda *a: None,
                      "android_prune": lambda *a, **k: None, "release_estimate": lambda *a, **k: None,
                      "android_side_builds_missing": lambda serial, files, mine=False, dev=None: self.builds,
                      "android_reboot_if_stale": lambda *a: False, "load_rows": lambda path=None: [],
                      "load_admission": lambda: {}, "load_session_cells": lambda: {}, "load_session_gate": lambda: {},
                      "admit": lambda *a, **k: (True, "nominal", {"anchors": []}), "run_matrix": self.run,
                      "cells_with_records": lambda rel, f, *a: self.records.get(f, (1, 1)),
                      # the made-up runs write no records: a row whose model is not there is listed as in a real one
                      "rows_not_run": lambda rel, f, *a, _made=dj.rows_not_run: _made(rel, f, *a[:4]) + [
                                                          dj.not_run.entry(r, r, "no-number", "no number")
                                                          for r in self.missing.get(f, [])],
                      "post_sitting": lambda *a, **k: None, "ledger": self.ledger.append,
                      "line_join": self.join, "check_holds": lambda *a, **k: None, "line_waiting": lambda d: "",
                      "pgrep": lambda p: [], "flat_builds": lambda *a: [], **patches}
        for name, value in everything.items():
            stack.enter_context(mock.patch.object(dj, name, value))
        stack.enter_context(mock.patch.object(dj.hold_eta, "history", lambda *a, **k: self.lengths))
        stack.enter_context(mock.patch.object(dj.regression_watch, "retake_sitting_dirs", lambda root: set()))
        stack.enter_context(mock.patch.object(self.rc, "adb", self.phone.adb))
        stack.enter_context(mock.patch.object(self.rc, "host_copy", self.cached))
        stack.enter_context(mock.patch.object(dj.datetime, "datetime", Clock))
        stack.enter_context(mock.patch.dict(dj.PREFLIGHT, {"android": lambda dev, dry, files: {
            "free_gb": dj.android_free_gb("NB"), "side_build_missing": self.builds}}))
        self.said = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        return stack

    def join(self, schedule, dev, until, minutes, what):
        """line_join at its turn: the hold is the job's."""
        self.turns.append((until, what))
        with open(dev["hold"], "x") as fh:
            json.dump({"pid": os.getpid(), "script": "x"}, fh)
        return self.dj.PhoneHold(schedule["hold_cli"], dev["hold"], [dev["hold"]])

    def run(self, cells, platform, camp, env, timeout_s, dry, ddp=None, watch=None, hold=None):
        name = re.sub(r"^night-android-|-\d{4}-\d\d-\d\d-nb|\.cells$", "", os.path.basename(cells))
        self.made.append(name)
        if len(self.made) > 30:
            raise RuntimeError("the firing does not end")
        os.makedirs(os.path.join(self.base, self.dj.campaign_rel(camp, platform)))
        act = self.runs.get(name, 0)
        return act() if callable(act) else act

    def sit(self, now, own=True, args=None, **patches):
        """One attempt() -> (its result, or the exception it ended with; the runs made). `own`: as own_firing calls it."""
        args = args or argparse.Namespace(suffix=None, dry_run=False, cells=None, part=None, one_part=own, line=own,
                                          skip_tonight=set() if own else None, started_at=now)
        self.made.clear()
        self.turns = []
        with self.on(now, **patches):
            try:
                out = self.dj.attempt(self.schedule, "nb", self.dev, 1, args)
            except Exception as e:  # noqa: BLE001 — the case reads it
                out = e
        for d in os.listdir(os.path.join(self.base, "results", "raw")):
            shutil.rmtree(os.path.join(self.base, "results", "raw", d))
        return out, list(self.made)

    def fire(self, now, no_retake=True, **patches):
        """The phone's own firing to its end -> (its exit code, the runs made, its ledger lines)."""
        args = argparse.Namespace(only="nb", cells=None, no_retake=no_retake, dry_run=False, post_page_out=None, part=None,
                                  no_page_commit=False, suffix=None, started_at=now)
        self.made.clear()
        self.ledger.clear()
        self.turns = []
        report = [{"key": "nb", "state": "candidate", "detail": "x"}]
        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.sleep = lambda s: None    # the job's own waits only (android_prune_cases says why)
        with self.on(now, **{"resolve_device": lambda *a, **k: ("nb", self.dev, report), "log_report": lambda *a: None,
                             "time": clock, **patches}):
            code = self.dj.own_firing(self.schedule, args)
        for d in os.listdir(os.path.join(self.base, "results", "raw")):
            shutil.rmtree(os.path.join(self.base, "results", "raw", d))
        return code, list(self.made), [r["reason"] for r in self.ledger]

    def retake(self, now, *rows):
        """Pending retakes of these cells rows, queued at `now` (logs/dashboard-job/retakes.json)."""
        with open(os.path.join(self.base, "retakes.json"), "w") as fh:
            json.dump({"retakes": [
                {"id": f"r{i}", "slug": f"r{i}", "device": self.key, "identifier": "NB", "platform": "android", "model": "M",
                 "backend": "CPU", "task": "short-chat", "arm": "litert-lm-cpu", "model_id": row.split()[2], "series": [],
                 "cells_file": "gone.cells", "line": 1, "row": row, "red_campaign": "", "captured": f"{now:%F}",
                 "metrics": [{"metric": "decode_tps", "pct": -20.0, "prev_campaign": "p"}], "created": f"{now:%F %T}",
                 "status": "pending", "attempts": []} for i, row in enumerate(rows)]}, fh)

    def retakes(self):
        with open(os.path.join(self.base, "retakes.json")) as fh:
            return [e["status"] for e in json.load(fh)["retakes"]]

    def evening(self, now, plan=None, dry=False, **patches):
        """The evening step -> (its exit code, [(name on the phone, the host's file)] sent, the night list)."""
        dj, rc = self.dj, self.rc
        self.turns, self.phone.pushed = [], []

        def child(hold, cmd, env=None, watch=None, timeout=None, out=None):
            # what the child does, on the fake phone: SEND_ONE's arguments
            self.child = (cmd, env, timeout)
            with mock.patch.dict(os.environ, env), contextlib.redirect_stderr(io.StringIO()):
                try:
                    if cmd[2] == dj.SEND_BUILD:
                        rc.push_side_build(rc.SideBuild(*cmd[5:9]), cmd[9])
                    else:
                        rc.push_verified(cmd[5], cmd[6], cmd[7], cmd[8] or None)
                except SystemExit as e:
                    out.write(str(e))
                    return 1
            out.write("SENT\n")
            return 0
        more = {} if plan is None else {"night_runs": lambda *a, **k: [(p, 0.0) for p in plan]}
        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.sleep = lambda s: setattr(self.clock, "at", self.clock.at + datetime.timedelta(seconds=s))
        with self.on(now, run_on_phone=child, **{"time": clock, **more, **patches}):
            code = dj.evening_send(self.schedule, argparse.Namespace(only="nb", dry_run=dry, cells=None))
            night = dj.sent_ahead("nb", now=now + datetime.timedelta(hours=6))
        return code, list(self.phone.pushed), night


def gone_list_cases(tmp, dj):
    """A list the schedule names and the checkout does not hold costs its own runs and no others: the program itself, from its
    arguments to the ledger, on a phone with two storage halves (a, b) and an extra file (x)."""
    print("--- a list the schedule names is not in the checkout: the others run, the ledger names it")
    night, evening = datetime.datetime(2026, 12, 24, 2, 0), datetime.datetime(2026, 12, 23, 20, 31)

    def program(gone, *argv, now=night, loaded=True):
        """(exit code or the exception, the runs made, [(device, verdict, reason)] of the ledger, what it printed)."""
        nb = NightBench(tmp, dj, f"gone-{len(benches)}")
        benches.append(nb)
        nb.stage(nb.anchors, nb.a, nb.b, nb.x)
        path = os.path.join(nb.base, "schedule.json")
        with open(path, "w") as fh:
            json.dump(nb.schedule, fh)
        for name in gone:
            os.remove(getattr(nb, name))
        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.sleep = lambda s: None
        saved, err = sys.argv, io.StringIO()
        sys.argv = ["dashboard_job.py", *argv, "--schedule", path]
        try:
            with nb.on(now, time=clock, launchd_loaded=lambda label: loaded, device_lock_holder=lambda k: None,
                       hold_acquire=lambda schedule, dev, line=None: line), contextlib.redirect_stderr(err):
                code = dj.main()
        except Exception as e:  # noqa: BLE001: the case reads it
            code = e
        finally:
            sys.argv = saved
        return code, list(nb.made), [(r["device"], r["verdict"], r["reason"]) for r in nb.ledger], nb.said.getvalue() + err.getvalue()
    benches = []
    own = ("auto", "--only", "nb", "--no-retake")

    def line(got, *names):
        """Whether the first ledger line names exactly these lists as not measured."""
        words = " ".join(got[2][0]) if got[2] else ""
        return words.startswith("nb NO LIST ") and [n for n in "abx" if f"night-android-{n}.cells" in words] == list(names)
    all_there = program("", *own)
    ok(all_there[:3] == (0, ["anchors", "a", "b", "x"], [("nb", "OK", "ok")]), f"every list there: the night as ever, one line ({all_there[:3]})")
    x, b = program("x", *own), program("b", *own)
    ok(x[:2] == (0, ["anchors", "a", "b"]) and len(x[2]) == 2 and line(x, "x") and x[2][1][1] == "OK",
       f"the extra file gone: both halves run, a red line names the file ({x[:3]})")
    ok(b[:2] == (0, ["anchors", "a", "x"]) and len(b[2]) == 2 and line(b, "b") and b[2][1][1] == "OK",
       f"one half gone: the other half and the extra file run ({b[:3]})")
    both = program("ab", *own)
    ok(both[0] == dj.EXIT_DEVICE and not both[1] and line(both, "a", "b") and both[2][1][1:] and "none of its weekly lists" in both[2][1][2],
       f"both halves gone: nothing runs, and not the whole set in their place ({both[:3]})")
    by_hand = ("nb", "--no-retake", "--once")
    hand = program("ab", *by_hand)
    ok(hand[0] == dj.EXIT_CONFIG and not hand[1] and line(hand, "a", "b"), f"... nor by hand ({hand[:3]})")
    anchors = program(["anchors"], *own)
    ok(anchors[0] == dj.EXIT_CONFIG and not anchors[1] and [r[:2] for r in anchors[2]] == [("nb", "CONFIG")]
       and "the job does not start with it" in anchors[2][0][2] and "night-android-anchors.cells" in anchors[2][0][2],
       f"the anchors gone: no sitting can start, and the ledger says why ({anchors[:3]})")
    hand, dry = program("x", *by_hand), program("x", *by_hand, "--dry-run")
    ok(hand[:2] == (0, ["anchors", "whole"]) and line(hand, "x") and dry[0] == 0 and not dry[2] and "night-android-x.cells" in dry[3],
       f"by hand the same; a dry run says it and writes no line ({hand[:3]}, {dry[:3]})")
    eve = program("x", "auto", "--only", "nb", "--evening-send", now=evening)
    ok(eve[0] == 0 and not eve[2] and "night-android-x.cells" in eve[3], f"the evening step gets the phone ready for the other lists ({eve[0]!r})")
    shared = [program("x", "auto", "--no-retake", "--once", loaded=there) for there in (True, False)]
    ok(not shared[0][1] and not shared[0][2] and shared[1][1] == ["anchors", "whole"] and line(shared[1], "x"),
       f"the shared firing says it for a phone it takes, and leaves it to the phone's own firing ({[s[:3] for s in shared]})")


def flat_build_cases(tmp, dj):
    """The phone's own builds (no engine-build=) against the pin, and what the evening step says of another one."""
    print("--- the evening step: the phone's own builds are the pinned ones, or it says so")
    nb, rc = NightBench(tmp, dj, "flat"), dj.phone_runner()
    pins = {"android_pins": {"litert-lm": "v2", "llama.cpp": "b2"}}
    real, asked = dj.flat_builds, []

    def on_phone(tag):
        def observed(tool, given, serial, engine_dir=None):
            asked.append((tool, serial, engine_dir))
            if tag is None:
                raise SystemExit("adb: device offline")
            return tag, "0" * 64
        with nb.on(datetime.datetime(2099, 1, 1, 21), flat_builds=real), mock.patch.object(rc, "load_pins", lambda *a: pins), \
                mock.patch.object(rc, "observed_engine", observed):
            return dj.flat_builds("NB", nb.schedule, nb.dev)
    unknown = on_phone("unknown (on-device a litert_lm_main; unmatched in android/engine-pins.json)")[0]
    ok(dj.flat_words(*unknown) == "LiteRT-LM: unknown on the phone, v2 is the pin" and "LiteRT-LM on the phone: unknown (on-device a litert_lm_main; unmatched in"
       in nb.said.getvalue(), f"a build that no release has: one word in the ledger, the files in the log ({dj.flat_words(*unknown)}; {nb.said.getvalue()[-200:]})")
    asked.clear()
    got = [on_phone(tag) for tag in ("v1", "v2", None)]
    ok(got == [[("litert-lm", "v1", "v2")], [], [("litert-lm", None, "v2")]]
       and set(asked) == {("litert_lm_advanced_main", "NB", None)}, f"the build of the engines its lists run is read, and no other ({got}; {set(asked)})")
    rows = {}
    for f in dj.weekly_files(nb.schedule, nb.dev):
        path = Path(nb.base, f)
        rows[path] = path.read_text()
        path.write_text(rows[path].replace(" backend=cpu", " backend=cpu engine-build=v1"))
    side = on_phone("v1")
    for path, text in rows.items():
        path.write_text(text)
    ok(side == [], f"a phone whose lists run side builds alone has none of its own to compare ({side})")
    for dry in (False, True):
        nb.ledger.clear()
        nb.stage(nb.anchors)
        nb.evening(datetime.datetime(2099, 1, 1, 21), dry=dry, flat_builds=lambda *a: [("litert-lm", "v1", "v2")],
                   flat_change=lambda *a: "why not")
        nothing = [x["reason"] for x in nb.ledger if dj.NOTHING_TONIGHT in x["reason"]]
        ok(len(nothing) == (not dry) and all("tonight: the phone's own build is not the pinned one (LiteRT-LM: v1 on the phone, v2 is the pin) (" in x
                                             for x in nothing),
           f"and when all lists of the night run in it, the night measures nothing, which is a line of its own{'; not in a dry run' if dry else ''} ({nothing})")
        said = [x["reason"] for x in nb.ledger if "LiteRT-LM: v1 on the phone, v2 is the pin" in x["reason"] and x["reason"] not in nothing]
        ok(len(said) == (not dry) and all("not changed: why not" in x and "by a person: ./bench setup android --replace" in x for x in said)
           and "WARN the phone's own builds are not the pinned ones" in nb.said.getvalue(),
           f"another build than the pin's: the log says it{'' if dry else ', and one ledger line with the command'} ({said})")

    looks, read = [], []

    def held(dev, dry):
        looks.append(dry)
        if len(looks) <= busy:
            raise dj.Busy("the phone is taken")
    for busy in (1, 9):
        looks.clear()
        nb.evening(datetime.datetime(2099, 1, 1, 21), plan=[], check_holds=held, flat_builds=lambda *a: read.append(busy) or [])
    ok(read == [1] and "not compared with the pins: the phone was taken" in nb.said.getvalue(),
       f"a phone that is taken is not read: once more at the end, then the log says so ({read})")

    print("--- a post between two sittings of a firing says that the firing goes on")
    said = []
    for more in (True, False):
        dj._AFTER[:] = [("post-sitting", {}, lambda: said.append(dj.post_sitting(dj.EXIT_OK, ["results/raw/x"], True)[2:]))]
        with contextlib.redirect_stdout(io.StringIO()):
            dj.after_phone(more=more)
    dj._AFTER[:] = [("post-sitting", {}, lambda: 1 / 0)]
    with contextlib.suppress(ZeroDivisionError):
        dj.after_phone(more=True)
    ok(said == [["--goes-on", "results/raw/x"], ["results/raw/x"]] and dj.GOES_ON == [False], f"--goes-on while it goes on, none at its end ({said})")


def part_cases(tmp, dj):
    """Which run can start now, asked of one function (part_state) at every step of a sitting: a run whose model files are
    not on the phone in the no-send window, whose space is short or that was made already neither starts nor holds the
    others up; what the phone lacks is what the runner would send; a sitting that made no run is no progress; the phone
    goes back once, whatever ended the sitting."""
    print("--- the runs of a night: what the phone lacks, what can start, what a sitting made")
    D = datetime.datetime
    rc = dj.phone_runner()
    nb = NightBench(tmp, dj, "parts")
    day = D(2099, 1, 1)
    night = day.replace(hour=3)

    # --- what a run needs on the phone is what the runner names, finds and checks (#12)
    et_dir, ort_dir = os.path.join(nb.base, "et"), os.path.join(nb.base, "ort", "cpu-int4")
    os.makedirs(et_dir)
    os.makedirs(ort_dir)
    own = os.path.join(nb.base, "own-build.litertlm")
    for path, n in ((own, 7), (os.path.join(et_dir, "Q.pte"), 9), (os.path.join(ort_dir, "genai_config.json"), 3),
                    (os.path.join(ort_dir, "model.onnx"), 5)):
        with open(path, "wb") as fh:
            fh.truncate(n)
    pte_sha = "e" * 64
    with open(os.path.join(et_dir, "Q.recipe.json"), "w") as fh:
        json.dump({"pte_sha256": pte_sha, "tokenizer": {"file": "tok.json", "sha256": "a" * 64}}, fh)
    mixed = os.path.join(nb.base, "night-android-mixed.cells")
    with open(mixed, "w") as fh:
        fh.write(f"android litert-lm m/own short-chat backend=cpu file={own}\n"
                 "android executorch m/et short-chat backend=xnnpack file=Q.pte local=1\n"
                 f"android onnxruntime-genai m/ort short-chat backend=cpu file={ort_dir}\n"
                 "android litert-lm m/b1 short-chat backend=cpu file=b1.litertlm\n"
                 "android litert-lm m/a1 short-chat backend=cpu file=a1.litertlm exclude-on=nb:no-memory\n")
    want = ["m_b1_b1.litertlm", "m_et_Q.pte", "m_ort_cpu-int4/genai_config.json", "m_ort_cpu-int4/model.onnx",
            "m_own_own-build.litertlm"]
    with nb.on(night), mock.patch.object(rc, "EXECUTORCH_MODEL_DIR", et_dir):
        dj.register_devices(nb.schedule)
        none = dj.android_lacks("NB", mixed, nb.dev)
        for name in want:
            local = next(c.local for c, _ in none if dj.copy_name(c) == name)
            nb.phone.put(name, local)
        nb.phone.marks[FakePhone.MODELS + "m_et_Q.pte"] = nb.phone.files[FakePhone.MODELS + "m_et_Q.pte"][:2] + (pte_sha,)
        for name, path in (("m_own_own-build.litertlm", own), ("m_ort_cpu-int4/genai_config.json", None),
                           ("m_ort_cpu-int4/model.onnx", None)):
            nb.phone.marks.pop(FakePhone.MODELS + name)     # there, and never hashed: the runner looks at the bytes
        full = dj.android_lacks("NB", mixed, nb.dev)
        nb.phone.put("m_b1_b1.litertlm", nb.hub[("m/b1", "b1.litertlm")], size=1234)     # the part of a stopped send
        nb.phone.marks[FakePhone.MODELS + "m_et_Q.pte"] = nb.phone.files[FakePhone.MODELS + "m_et_Q.pte"][:2] + ("0" * 64,)
        del nb.phone.files[FakePhone.MODELS + "m_ort_cpu-int4/model.onnx"]
        some = dj.android_lacks("NB", mixed, nb.dev)
        nb.phone.readable = False
        unread = dj.android_lacks("NB", mixed, nb.dev)
        nb.phone.readable = True
        pushed = rc.ensure_model("m/own", own, "litert-lm-cpu", "NB")[0]
    ok(sorted(dj.copy_name(c) for c, _ in none) == want and {s for _, s in none} == {rc.ABSENT} and full == []
       and FakePhone.MODELS + "m_own_own-build.litertlm" == pushed,
       f"lacks: with no models folder every file of a run is missing: a file= on this host by its base name (where the "
       f"runner puts it), an ExecuTorch export, each file of an ONNX folder; none once they are there; a row excluded "
       f"on this phone needs none ({[dj.copy_name(c) for c, _ in none]}; {full})")
    ok({dj.copy_name(c): s for c, s in some} == {"m_b1_b1.litertlm": rc.OTHER, "m_et_Q.pte": rc.OTHER,
                                                 "m_ort_cpu-int4/model.onnx": rc.ABSENT} and unread is None,
       f"lacks: a truncated copy, other bytes by the runner's marker and one file of a folder are missing; a phone that "
       f"cannot be read is unknown, not complete ({some}; {unread})")
    read = rc.read_files_command([FakePhone.MODELS + n for n in want])
    tools = {part.split()[0] for part in re.split(r"[;|&\n]", read)}
    ok(tools == {"echo", "stat", "cat"} and "$" not in read and "`" not in read,
       f"lacks: the read of the phone's model files is file tools alone, each part of it: an adb that guards a shared "
       f"phone takes any other part that names a model file for an engine start and refuses it ({sorted(tools)})")
    nb.phone = FakePhone()

    # --- a run that cannot start does not hold up the one that can (#10): a is 5 h long and not on the phone
    nb.lengths["rounds"] = {f"matrix|{nb.a}": [5 * 3600.0], f"matrix|{nb.b}": [3600.0], f"matrix|{nb.x}": [1800.0]}
    nb.stage(nb.anchors, nb.b)
    out, made = nb.sit(night)
    ok(isinstance(out, tuple) and out[0] == dj.EXIT_OK and made == ["anchors", "b"]
       and " b ~1h" in nb.turns[0][1] and D(2099, 1, 1, 6, 0) < nb.turns[0][0] < D(2099, 1, 1, 7, 0)
       and "not started, model copies not on the phone in the no-send window: a, x" in out[1],
       f"what can start: with a (5 h) and x not on the phone in the no-send window, the turn is waited for and taken for "
       f"b alone, and b runs ({out}; {made}; {nb.turns})")
    read = []

    def estimate(schedule, key, dev, args, info, hold, dry, deadline=None):
        s = dj.planned_sitting(schedule, key, dev, args, info, deadline)
        read.append(([st.tag for st in s.stages], *s.estimate(night)))
    nb.sit(night, release_estimate=estimate)
    plan = argparse.Namespace(suffix=None, dry_run=True, cells=None, part=None, one_part=True, line=True,
                              skip_tonight=set(), started_at=night)
    nb.sit(night, args=plan, release_estimate=estimate)
    ok(len(read) == 2 and all(tags == ["anchor", "b"] and D(2099, 1, 1, 4, 0) < end < D(2099, 1, 1, 5, 0)
                              and "not started" not in basis for tags, end, basis in read) and nb.made == ["anchors", "b"],
       f"what can start: the hold's release estimate counts b alone from the start, and a dry run plans b, not a sitting "
       f"that a (5 h) closes ({read}; {nb.made})")
    late, made = night.replace(hour=6, minute=41), []       # b ends 07:56:30 as the first run, past 08:00 as a second
    for dry in (False, True):
        nb.sit(late, args=argparse.Namespace(**dict(vars(plan), dry_run=dry, skip_tonight=set(), started_at=late)))
        made.append(list(nb.made))
    ok(made == [["anchors", "b"]] * 2,
       f"what can start: b that just fits after the anchor phase runs: a, passed over, is no run before it, in the start "
       f"test and in the check before the run alike ({made})")
    nb.dev["free_floor_gib"], nb.phone.gb = 15, 22.0      # 16.1 GB of floor: a adds up to 8, b up to 3
    nb.stage(nb.a, nb.x)
    nb.lengths["rounds"][f"matrix|{nb.a}"] = [3600.0]
    first = dj.Part(nb.a, 8.0, "a", dj.HALF)
    with nb.on(night):
        args = argparse.Namespace(cells=None, skip_tonight=set(), week_left=None, part_entry=None)
        full_a = dj.part_state(nb.schedule, "nb", nb.dev, args, {}, first, (), dj.PhoneNow(nb.dev))
        nb.phone.gb = 60.0
        roomy = dj.part_state(nb.schedule, "nb", nb.dev, args, {}, first, (), dj.PhoneNow(nb.dev))
        nb.phone.readable = False
        blind = dj.part_state(nb.schedule, "nb", nb.dev, args, {}, first, (), dj.PhoneNow(nb.dev, mine=True))
        nb.phone.readable = True
    ok(full_a.word == dj.UNDER_FLOOR and "15 GiB = 16.1 GB" in full_a.why and roomy.word == dj.RUNS
       and blind.word == dj.HELD_BACK,
       f"what can start: a run that would take the phone below its floor does not, with its copies there and not "
       f"counted twice; a phone of ours that cannot be read starts nothing in the window ({full_a}; {roomy.word}; "
       f"{blind.word})")
    nb.phone = FakePhone(23.0)
    nb.stage(nb.anchors, nb.b)
    out, made = nb.sit(night.replace(hour=12))
    ok(isinstance(out, tuple) and made[:2] == ["anchors", "b"] and "would fall below the phone's floor (15 GiB): a" in out[1],
       f"what can start: outside the window a part the floor keeps out is passed over before the anchor phase counts it, "
       f"and the next one runs ({out}; {made})")
    nb.phone = FakePhone(17.0)
    nb.stage(nb.anchors, nb.b, nb.a, nb.x)
    out, made = nb.sit(night)
    ok(isinstance(out, dj.FloorShort) and made == [] and not os.path.exists(nb.dev["hold"]),
       f"what can start: no part keeps the floor: nothing runs, not the anchor phase either, the phone given back "
       f"({str(out)[:90]}; {made})")
    del nb.dev["free_floor_gib"]
    nb.phone = FakePhone()
    nb.stage(nb.anchors)
    out, made = nb.sit(night)
    ok(isinstance(out, dj.NoSend) and "the line not joined" in str(out) and nb.turns == [] and made == [],
       f"what can start: only runs that wait for a send are left: the line is not joined ({str(out)[:80]})")

    # --- the room is made only for a run that starts, and never from what tonight still needs (#18)
    book = os.path.join(nb.base, "sent-ahead-nb.json")
    gone = []
    for sent in ([], [{"cells": nb.b, "bases": ["m_b1_b1.litertlm"]}]):
        nb.phone = FakePhone(12.0)
        nb.stage(nb.anchors, nb.b, nb.x)
        nb.phone.put("m_old_old.gguf", nb.blob("old", 3.0))
        with open(book, "w") as fh:
            json.dump({"night": "2099-01-01", "key": "nb", "sent": sent}, fh)
        nb.runs = {"a": lambda: gone.append(list(nb.phone.removed)) or 0}
        _, made = nb.sit(day.replace(hour=22))    # a needs 8 GB of the 5.6 free
    nb.runs = {}
    os.unlink(book)
    ok(gone == [["m_b1_b1.litertlm", "m_old_old.gguf"], ["m_old_old.gguf"]] and made[:2] == ["anchors", "a"],
       f"room: for a storage half the other half's copies go first, then those no file of the week uses; a copy the "
       f"evening sent ahead for a later run of tonight stays ({made}; {gone})")
    nb.phone = FakePhone(12.0)
    nb.stage(nb.anchors, nb.b, nb.x)
    nb.lengths["rounds"][f"matrix|{nb.a}"] = [5 * 3600.0]
    out, made = nb.sit(day.replace(hour=7, minute=1))
    ok(made == ["anchors", "x"] and str(out[1]).endswith(": a, b") and nb.phone.removed == [],
       f"room: a run that does not start (it would end past release_by) costs no copy, the one that fits runs ({made}; "
       f"{str(out)[:110]}; {nb.phone.removed})")
    nb.lengths["rounds"][f"matrix|{nb.a}"] = [3600.0]

    # --- a sitting that made no run is no progress, and a run made is not made again (#11)
    nb.phone = FakePhone()
    nb.stage(nb.anchors, nb.b)
    nb.runs = {"anchors": lambda: nb.phone.files.pop(FakePhone.MODELS + "m_b1_b1.litertlm") and 0}
    code, made, reasons = nb.fire(night)
    ok(code == dj.EXIT_BUSY and made == ["anchors"] and len(reasons) == 1 and "no payload run after the anchor phase" in reasons[0],
       f"progress: the anchor phase alone (the copy of the only run went away meanwhile) is no measured sitting and "
       f"ends the firing ({code}; {made}; {reasons})")
    nb.stage(nb.b, nb.a, nb.x)
    nb.runs = {"a": 1}
    code, made, reasons = nb.fire(night)
    ok(code == dj.EXIT_OK and made == ["anchors", "a", "b", "x"] and "ended with an error in a (exit 1)" in reasons[0],
       f"progress: a run that failed is not made again by the same firing, though the week still lacks it; the next ones "
       f"follow ({code}; {made}; {reasons})")
    nb.runs = {}
    results = [dj.retake_result(*x) for x in (
        (0, "ok", [{"phase": "anchor"}]), (5, "x", []), (4, "x", [{"phase": "anchor"}]),
        (0, "ok", [{"phase": "payload", "cells_expected": 3, "cells_with_records": 2, "campaign": "c"}]),
        (0, "ok", [{"phase": "anchor"}, {"phase": "payload", "cells_expected": 3, "cells_with_records": 3}]),
        (0, "ok", [{"phase": "payload", "cells_expected": 3, "cells_with_records": 2, "campaign": "c",
                    "not_run": [dj.not_run.entry("android x m/y short-chat", "x m/y short-chat", "no-file", "y.gguf")]}]))]
    ok([r[0] for r in results] == [dj.EXIT_BUSY, dj.EXIT_BUSY, dj.EXIT_ABORTED, dj.EXIT_ABORTED, dj.EXIT_OK, dj.EXIT_BUSY]
       and "2 of 3 rows" in results[3][1],
       f"retakes: done only when their run was made with a record for every row; nothing made is no attempt ({results})")

    # --- a retake with no room tonight stays pending and does not end the night: the week's runs go on (#9)
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    for what, error, want in (("floor", dj.FloorShort("no part left to run now: the floor"), "DEVICE"),
                              ("line", dj.NoRoom("line: no room left"), "BUSY")):
        tries = mock.Mock(side_effect=error)
        code, made, reasons = nb.fire(night, retake_sitting=tries, no_retake=False)
        verdicts = [r["verdict"] for r in nb.ledger]
        ok(code == dj.EXIT_OK and tries.call_count == 1 and made == ["anchors", "a", "b", "x"]
           and verdicts == [want, "OK"] and reasons[0].startswith("retake: "),
           f"retakes: one with no room ({what}) is tried once, says so in the ledger, and the week's runs go on "
           f"({code}; {made}; {verdicts}; {reasons[0][:60]})")

    # --- the phone goes back once, whatever ends the sitting (#4)
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    gives = []
    real_give = dj.PhoneHold._give

    def give(self, path):
        gives.append(path)
        return real_give(self, path)

    def told_to_end():
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)
        return 0
    ends = {}
    with mock.patch.object(dj.PhoneHold, "_give", give):
        with mock.patch.object(dj, "window_plan", side_effect=ValueError("an error nobody foresaw")):
            out, _ = nb.sit(night)
        ends["error before the hold"] = (type(out).__name__, len(gives), os.path.exists(nb.dev["hold"]))
        gives.clear()
        nb.runs = {"a": lambda: 1 / 0}
        out, _ = nb.sit(night)
        ends["error in a run"] = (type(out).__name__, len(gives), os.path.exists(nb.dev["hold"]))
        gives.clear()
        nb.runs = {"a": told_to_end}
        before = signal.getsignal(signal.SIGTERM)
        try:
            out, _ = nb.sit(night)
        except SystemExit as e:
            out = e
        ends["TERM"] = (type(out).__name__, len(gives), os.path.exists(nb.dev["hold"]))
        after = signal.getsignal(signal.SIGTERM)
    nb.runs = {}
    ok(ends == {"error before the hold": ("ValueError", 1, False), "error in a run": ("ZeroDivisionError", 1, False),
                "TERM": ("Stopped", 1, False)} and before == after,
       f"hold: an error after the turn, an error in a run and a TERM to the job each give the phone back, once ({ends})")


def week_cases(tmp, dj):
    """The evening step (§13): the runs of the night it sends for, and each send decided with the phone held."""
    print("--- the evening: whose files, which file, with what it reads once the phone is its own")
    D = datetime.datetime
    nb = NightBench(tmp, dj, "evening")
    sunday = next(D(2099, 1, d) for d in range(1, 8) if D(2099, 1, d).weekday() == 6)
    evening = sunday.replace(hour=21)

    # --- the week of the firing, not of the evening (#17)
    def sessions(*done, at):
        """load_rows / load_session_cells of a week whose `done` cells files were admitted at `at`."""
        camps = {f"results/raw/w-dashboard-v1-nb-{i}-android": f for i, f in enumerate(done)}
        when = at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = [{"campaign": c, "platform": "android", "timestamp": when, "device": "NB"} for c in camps]
        return {"load_rows": lambda path=None: rows, "load_session_cells": lambda: camps}
    args = argparse.Namespace(only="nb", cells=None, dry_run=False, part=None)

    def planned(now, start, **patches):
        with nb.on(now, **patches):
            return [p.tag for p in dj.night_plan(dj.night_runs(nb.schedule, "nb", nb.dev, args, start,
                                                               dj.NightBuilds(False, None)), nb.dev, start)]
    saturday = sunday - datetime.timedelta(days=1)
    p_new = planned(evening, sunday + datetime.timedelta(days=1, hours=2), **sessions(nb.a, at=saturday))
    p_old = planned(evening - datetime.timedelta(days=2), saturday.replace(hour=2),
                    **sessions(nb.a, at=saturday - datetime.timedelta(days=2)))
    p_done = planned(evening - datetime.timedelta(days=1), sunday.replace(hour=2),
                     **sessions(nb.a, nb.b, nb.x, at=saturday - datetime.timedelta(days=1)))
    asked, begins = [], sunday + datetime.timedelta(days=1, hours=2)
    planned(evening, begins, retake_groups=lambda key, dev, **how: asked.append(how) or {})
    ok([h.get("due") for h in asked] == [begins], f"evening plan: it asks for the retakes that are due when the night begins, not at the evening ({asked})")
    # of the halves b comes first, which was never measured (week_order)
    ok(p_new == ["b", "a", "x"] and p_old == ["b", "x"] and p_done == [],
       f"evening plan: a Sunday evening sends for Monday's week, all of it; in the week what is left; a week that is done "
       f"gets nothing ({p_new}; {p_old}; {p_done})")
    nb.lengths["rounds"] = {f"matrix|{f}": [h * 3600.0] for f, h in ((nb.a, 2.5), (nb.b, 2.5), (nb.x, 1))}
    p_fit = planned(evening, sunday + datetime.timedelta(days=1, hours=2))
    with nb.on(evening):
        with_part = argparse.Namespace(**vars(args), one_part=True, week_left=None, part_entry=None, skip_tonight=set())
        s = dj.planned_sitting(nb.schedule, "nb", nb.dev, with_part, {"window_halves": True}, send=False)
        # one anchor phase for both, and the wait between two runs of a phone
        (anchors, need), wait = dj.first_need(s, nb.a), dj.hold_eta.CAP_WAIT_S if nb.dev["platform"] == "android" else 0
        spare = 6 * 3600 - anchors - 2 * need - wait - dj.hold_eta.GATE_RESERVE_S
    nb.lengths["rounds"][f"matrix|{nb.b}"] = [2.5 * 3600.0 + spare - 60]   # ends a minute before release_by: no reserve left
    p_tight = planned(evening, sunday + datetime.timedelta(days=1, hours=2))
    ok(p_fit == ["a", "b"] and p_tight == ["a", "x"],
       f"evening plan: the runs that end by release_by as the firing counts them, its reserve with them; the hours of one that would "
       f"end too late go to a shorter one behind it ({p_fit}; {p_tight})")
    nb.lengths["rounds"] = {}

    # --- in a week with a newer release its runs go first, on the phones that run its lines
    nb.dev["key"] = "nb"
    dj.register_devices(nb.schedule)
    monday, kept = sunday + datetime.timedelta(days=1, hours=2), {f: open(f).read() for f in (nb.b, nb.x)}
    line, orders, spares = "android litert-lm m/x1 short-chat backend=cpu file=x1.litertlm engine-build=v2.0.0 beside=v2.0.0", {}, {}
    for what, added in (("none", {}), ("x", {nb.x: line}), ("both", {nb.b: line, nb.x: line}),
                        ("not here", {nb.x: line + " exclude-on=nb:no-time-in-the-week"}),
                        ("kept out", {nb.x: line + " exclude=broken"})):
        for f, text in kept.items():
            with open(f, "w") as fh:
                fh.write(text + (added[f] + "\n" if f in added else ""))
        with nb.on(evening, week_reruns=lambda *a: {nb.a: ["a row"]} if what == "both" else {}):
            orders[what] = [(p.tag, p.kind) for p in dj.night_plan(
                dj.night_runs(nb.schedule, "nb", nb.dev, args, monday, dj.NightBuilds(False, None)), nb.dev, monday)]
            spares[what] = dj.evening_spare(nb.dev, dj.week_files(nb.schedule, "nb", nb.dev, monday), [])
    for f, text in kept.items():
        with open(f, "w") as fh:
            fh.write(text)
    a, b, x = ("a", dj.HALF), ("b", dj.HALF), ("x", dj.EXTRA)
    ok(orders == {"none": [a, b, x], "x": [x, a, b], "both": [("rerun", dj.RERUN), b, x, a], "not here": [a, b, x], "kept out": [a, b, x]},
       f"evening plan: the runs with a newer release's line go first, both kinds in the week's order, after the rows a gate "
       f"put off; a line the phone leaves out moves nothing ({orders})")
    first = {what: [sorted({n.split("_")[1] for n in m}) for m in spare if m] for what, spare in spares.items()}
    ok(first["none"] == [["x1"], ["b1"], ["a1", "a2"]] and first["x"] == [["b1"], ["a1", "a2"], ["x1"]],
       f"evening: the copies that may go are the last ones of that order first ({first['none']}; {first['x']})")

    # --- the very file this host checked, every runtime, one a turn, nothing downloaded (#16)
    et_dir = os.path.join(nb.base, "et")
    os.makedirs(et_dir)
    with open(os.path.join(et_dir, "Q.pte"), "wb") as fh:
        fh.truncate(5)
    pte_sha = hashlib.sha256(b"\0" * 5).hexdigest()
    with open(os.path.join(et_dir, "Q.recipe.json"), "w") as fh:
        json.dump({"pte_sha256": pte_sha}, fh)
    with open(nb.x, "a") as fh:
        fh.write("android executorch m/et short-chat backend=xnnpack file=Q.pte local=1\n")
    nb.stage(nb.anchors)
    downloads = mock.Mock(side_effect=AssertionError("the network"))
    blobs = {k: v for k, v in nb.hub.items()}
    with mock.patch.object(nb.rc, "EXECUTORCH_MODEL_DIR", et_dir), mock.patch.object(nb.rc, "download_model_file", downloads):
        code, sent, night = nb.evening(evening)
        again, resent, _ = nb.evening(evening.replace(hour=22))
    want = [("m_a1_a1.litertlm", blobs[("m/a1", "a1.litertlm")]), ("m_a2_a2.litertlm", blobs[("m/a2", "a2.litertlm")]),
            ("m_b1_b1.litertlm", blobs[("m/b1", "b1.litertlm")]), ("m_x1_x1.litertlm", blobs[("m/x1", "x1.litertlm")]),
            ("m_et_Q.pte", os.path.join(et_dir, "Q.pte"))]
    ok(code == dj.EXIT_OK and sent == want and again == dj.EXIT_OK and resent == [] and not downloads.called
       and night.get(nb.x) == {"m_x1_x1.litertlm", "m_x1_x1.litertlm@", "m_et_Q"} and not os.path.exists(nb.dev["hold"]),
       f"evening: the very files of this host's cache go to the runner's own paths, an ExecuTorch export too, a file a "
       f"turn; none a second time ({[n for n, _ in sent]}; {resent}; {night.get(nb.x)})")
    del nb.hub[("m/a2", "a2.litertlm")]
    nb.phone = FakePhone()
    nb.stage(nb.anchors)
    with mock.patch.object(nb.rc, "EXECUTORCH_MODEL_DIR", os.path.join(nb.base, "none")):
        code, sent, _ = nb.evening(evening)
        said = nb.said.getvalue()
        nb.phone.pushed = []
        out, made = nb.sit(sunday + datetime.timedelta(days=1, hours=3))
        at_night = nb.said.getvalue()
        gone = nb.hub.pop(("m/a1", "a1.litertlm"))
        nb.phone = FakePhone()
        nb.stage(nb.anchors, nb.b)
        _, less, _ = nb.evening(evening)
        _, made_less = nb.sit(sunday + datetime.timedelta(days=1, hours=3))
    nb.hub.update(blobs)
    line = "a: not on this host, and nothing is downloaded now: m_a2_a2.litertlm: its rows stay out, the rest of the run goes on"
    ok(code == dj.EXIT_OK and [n for n, _ in sent] == ["m_a1_a1.litertlm", "m_b1_b1.litertlm", "m_x1_x1.litertlm"]
       and said.count(line) == 1 and made == ["anchors", "a", "b", "x"] and at_night.count(line) == 1
       and [n for n, _ in less] == ["m_x1_x1.litertlm"] and made_less == ["anchors", "b", "x"] and gone,
       f"evening: a file this host has no copy of is named in one line, in the evening and at night, and the rest of its "
       f"run is sent and runs; a run of which nothing is left gets no file and does not run ({[n for n, _ in sent]}; {made}; "
       f"{said.count(line)}, {at_night.count(line)}; {[n for n, _ in less]}; {made_less}; {str(out)[:80]})")

    # --- what it decides with the phone held is read with the phone held (#15)
    nb.dev["free_floor_gib"] = 15       # 16.1 GB
    nb.phone = FakePhone(26.0)          # a adds up to 8
    nb.stage(nb.anchors)

    def another_lane(schedule, dev, until, minutes, what):
        nb.phone.gb -= 8.0              # it filled the phone while this step waited in the line
        return nb.join(schedule, dev, until, minutes, what)
    code, sent, _ = nb.evening(evening, line_join=another_lane)
    left = nb.phone.gb
    ok(code == dj.EXIT_OK and sent == [] and left <= 18.0,
       f"evening: space another lane took while the step waited counts: nothing is sent that would take the phone below "
       f"its floor ({sent}; {nb.said.getvalue()[-200:]!r})")
    nb.phone = FakePhone(26.9)          # 19.7 free: b's 3 GB fit above the floor, not with the caches of a (1.2 GB) too
    nb.stage(nb.anchors, nb.a)
    code, sent, _ = nb.evening(evening)
    ok(code == dj.EXIT_OK and [n for n, _ in sent if "b1" in n] == [],
       f"evening: the room a run before it still needs for its caches is kept, though its copies are there already "
       f"({sent})")
    del nb.dev["free_floor_gib"]
    nb.phone = FakePhone()
    nb.stage(nb.anchors)

    def broken(schedule, dev, line=None):
        raise ValueError("an error nobody foresaw")
    try:
        nb.evening(evening, hold_acquire=broken)
        end = "?"
    except ValueError:
        end = "raised"
    ok(end == "raised" and not os.path.exists(nb.dev["hold"]), "evening: an error after the turn gives the phone back")
    late = evening.replace(hour=1, minute=49, second=50) + datetime.timedelta(days=1)
    code, sent, _ = nb.evening(late)
    ok(code == dj.EXIT_OK and sent == [], f"evening: at 01:49 no file that would end past 01:50 is started ({sent})")
    code, sent, _ = nb.evening(evening.replace(hour=20, minute=0))
    ok(code == dj.EXIT_OK and sent == [], "evening: outside its window it sends nothing")
    code, sent, _ = nb.evening(evening, dry=True)
    ok(code == dj.EXIT_OK and sent == [] and nb.said.getvalue().count("would send m_") == 4,
       f"evening: a dry run names every file it would send ({nb.said.getvalue().count('would send m_')})")

    # --- a sitting by hand has the device when the step, or the night's firing, begins
    busy = iter([77, 77])
    code, sent, _ = nb.evening(evening, device_lock=lambda k: next(busy, None))
    after = nb.clock.at
    all_evening = nb.evening(evening, device_lock=lambda k: 77)[:2]
    busy = iter([77, 77])
    nb.phone.pushed = []
    fired = nb.fire(sunday + datetime.timedelta(days=1, hours=2), device_lock=lambda k: next(busy, None))
    nb.schedule["retry"]["busy_window_minutes"] = 120
    whole_night = nb.fire(sunday + datetime.timedelta(days=1, hours=2), device_lock=lambda k: 77)
    ok(code == dj.EXIT_OK and len(sent) == 4 and after >= evening + datetime.timedelta(hours=2)
       and all_evening == (dj.EXIT_BUSY, []) and fired[:2] == (dj.EXIT_OK, ["anchors", "a", "b", "x"])
       and whole_night[:2] == (dj.EXIT_BUSY, []) and len(whole_night[2]) == 1,
       f"a sitting by hand on the phone: the evening step and the night's firing go on when it is over; the step ends with "
       f"the evening, the firing with its busy window, one ledger line ({len(sent)}, {after:%H:%M}; {all_evening}; {fired}; "
       f"{whole_night})")

    # --- a run by hand that may still be going at 02:00 has its files first
    def by_hand(now, **patches):
        nb.phone = FakePhone()
        nb.stage(nb.anchors)
        order = []

        def child(hold, cmd, env=None, watch=None, timeout=None, out=None):
            order.append((os.path.basename(cmd[6]), env["BENCH_SEND_BY"], env.get("BENCH_NO_SEND_WINDOW")))
            with mock.patch.dict(os.environ, env), contextlib.redirect_stderr(io.StringIO()):
                nb.rc.push_verified(cmd[5], cmd[6], cmd[7], cmd[8] or None)
            out.write("SENT\n")
            return 0
        for name in ("anchors", "a"):
            nb.runs[name] = lambda name=name: order.append(name) or 0
        args = argparse.Namespace(suffix="x", dry_run=False, cells=nb.a, part=None, one_part=False, line=False,
                                  skip_tonight=None, started_at=now, release_by="none")
        out, _ = nb.sit(now, args=args, run_on_phone=child, hold_acquire=lambda s, d, line=None: nb.join(s, d, now, 0, "x"),
                        **patches)
        nb.runs.clear()
        return out if isinstance(out, Exception) else out[0], order
    crossing, by_day = by_hand(evening), by_hand(evening.replace(hour=9))
    close = by_hand(evening.replace(hour=1, minute=59) + datetime.timedelta(days=1))
    two = f"{(evening.replace(hour=2) + datetime.timedelta(days=1)).timestamp():.0f}"
    ok(crossing == (dj.EXIT_OK, ["anchors", ("m_a1_a1.litertlm", two, "02:00-07:00"), ("m_a2_a2.litertlm", two, "02:00-07:00"),
                                 "a"]) and by_day == (dj.EXIT_OK, ["anchors", "a"]) and isinstance(close[0], dj.NoSend)
       and close[1] == [],
       f"no-send: a run by hand that may still be going when the window opens has all its files before it starts, each send "
       f"over by then; by day the runner sends them as its rows come; one whose files would not be over does not start "
       f"({crossing}; {by_day}; {close})")


def send_start_cases(tmp, dj):
    """The latest start bounds the sends of a run after the anchor phase."""
    print("--- sends before a run under release_by")
    D, delta = datetime.datetime, datetime.timedelta
    at = D(2099, 1, 1, 6)
    latest = at.replace(hour=7)
    why = "its model files did not get onto the phone in time"

    def firing(name, *, late=False, shorter=False, window=None, release=True, by_hand=False):
        nb = NightBench(tmp, dj, name)
        del nb.dev["split"]
        if not shorter:
            del nb.dev["extra_cells"]
        if not release:
            del nb.dev["release_by"]
        nb.lengths["rounds"] = {f"matrix|{nb.whole}": [3600.0], f"matrix|{nb.x}": [900.0]}
        nb.stage(nb.anchors, nb.a, nb.x)
        sends, prunes, waits = [], [], []

        def child(hold, cmd, env=None, watch=None, timeout=None, out=None):
            end = D.fromtimestamp(float(env["BENCH_SEND_BY"]))
            sends.append((end, float(env.get(dj.RELEASE_BY, "nan")) == end.timestamp(), os.path.exists(hold.path)))
            if late:
                nb.clock.at = end + delta(seconds=1)
                return 124
            nb.clock.at += delta(minutes=1)
            nb.phone.put(cmd[6][len(FakePhone.MODELS):], cmd[5])
            out.write("SENT\n")
            return 0

        def run(cells, *args, **kwargs):
            if cells == nb.anchors:
                nb.clock.at += delta(minutes=15)
            elif cells == nb.whole:
                if not release:
                    nb.stage(nb.whole)      # the runner sends its own files
                nb.runs["whole"] = 1 if dj.android_lacks("NB", cells, nb.dev, True) else 0
            return nb.run(cells, *args, **kwargs)

        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.sleep = waits.append
        patches = dict(NO_SEND=window, run_on_phone=child, run_matrix=run, time=clock,
                       android_prune=lambda *a, **k: prunes.append(nb.clock.at))
        if by_hand:
            schedule = Path(nb.base, "schedule.json")
            schedule.write_text(json.dumps(nb.schedule))
            with nb.on(at, **patches, hold_acquire=lambda s, d, line=None: line or nb.join(s, d, at, 0, "")), \
                    mock.patch.object(sys, "argv", ["dashboard_job.py", "nb", "--no-retake", "--schedule", str(schedule)]):
                code = dj.main()
        else:
            code, _, _ = nb.fire(at, **patches)
        return SimpleNamespace(code=code, made=list(nb.made), reasons=[r["reason"] for r in nb.ledger],
                               sends=sends, prunes=prunes, waits=waits,
                               verdicts=[r["verdict"] for r in nb.ledger], held=os.path.exists(nb.dev["hold"]))

    missed = firing("send-missed", late=True, window=("08:00", "09:00"))
    hand = firing("send-missed-by-hand", late=True, by_hand=True)
    ok(all(r.code == dj.EXIT_BUSY and r.made == ["anchors"] and r.sends == [(latest, True, True)]
           and r.verdicts == ["BUSY"] and why in r.reasons[0] and "no payload run fits after the anchor phase" in r.reasons[0]
           and not (r.held or r.prunes or r.waits) for r in (missed, hand)),
       f"a send still waiting at the latest start costs the run; the phone goes back and the ledger says why ({missed}; {hand})")
    shorter = firing("send-shorter", late=True, shorter=True)
    ok(shorter.made == ["anchors", "x"] and shorter.sends == [(latest, True, True)] and shorter.verdicts[:1] == ["OK"]
       and why in shorter.reasons[0] and not shorter.held,
       f"with no no-send window a late send costs its own run and the shorter run goes on ({shorter})")
    early = firing("send-early")
    before_window = firing("send-before-window", window=("06:45", "07:30"))
    ok(all(r.code == dj.EXIT_OK and r.made == ["anchors", "whole"] and r.reasons == ["ok"] and not r.held
           for r in (early, before_window)) and early.sends == [(latest, True, True)]
       and before_window.sends == [(at.replace(minute=45), True, True)],
       f"a send through in time lets the run start; the earlier window can bound it too ({early}; {before_window})")
    no_release = firing("send-without-release", release=False)
    ok(no_release.code == dj.EXIT_OK and no_release.made == ["anchors", "whole"] and no_release.reasons == ["ok"]
       and no_release.sends == [] and not no_release.held,
       f"with no release_by or no-send window the job leaves the send to the runner ({no_release})")


def retake_cases(tmp, dj):
    """A pending retake in the evening (§13): the next firing measures it first, so the evening plans it first, sends the
    file it lacks and never deletes the one it needs; the night's cleanup leaves it too."""
    print("--- the evening before a retake: its files are there when it runs")
    D = datetime.datetime
    nb = NightBench(tmp, dj, "retake")
    nb.dev["free_floor_gib"] = 15       # 16.1 GB
    monday = next(D(2099, 1, d) for d in range(5, 12) if D(2099, 1, d).weekday() == 0)
    evening, night = monday + datetime.timedelta(days=1, hours=21), monday + datetime.timedelta(days=2, hours=2)
    when = monday.replace(hour=12).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    done = {"load_rows": lambda path=None: [{"campaign": "results/raw/w-dashboard-v1-nb-a-android", "platform": "android",
                                             "timestamp": when, "device": "NB"}],
            "load_session_cells": lambda: {"results/raw/w-dashboard-v1-nb-a-android": nb.a}}
    a1 = "android litert-lm m/a1 short-chat backend=cpu file=a1.litertlm"

    def through(free, *on_it, retake=None, **patches):
        """An evening and its first firing -> (sent, deleted in the evening, runs of the night, the retakes after it)."""
        nb.phone = FakePhone()
        nb.stage(nb.anchors, *on_it)
        nb.phone.gb = free + sum(f[0] for f in nb.phone.files.values()) / 1024 / 1e6
        nb.retake(monday.replace(hour=13), *(retake.split("\n") if retake else []))
        code, sent, ahead = nb.evening(evening, **done, **patches)
        said, gone = nb.said.getvalue(), list(nb.phone.removed)
        said += f"ahead {[(os.path.basename(f), sorted(names)) for f, names in sorted(ahead.items())]}"
        _, made, _ = nb.fire(night, no_retake=False, **done)
        return [n[2:4] for n, _ in sent], [n[2:4] for n in gone], made, nb.retakes(), said

    # the week has done a: its copies (6.8 GB) go for b's file, 2.8 GB short
    plain = through(16.4, nb.a)
    pending = through(16.4, nb.a, retake=a1)
    missing = through(40.0, nb.b, nb.x, retake=a1)
    ok(plain[:3] == (["b1", "x1"], ["a1", "a2"], ["anchors", "b", "x"])
       and pending[:4] == (["b1"], ["a2"], ["anchors", "retake", "anchors", "b"], ["done"])
       and missing[:4] == (["a1"], [], ["anchors", "retake", "anchors", "b", "x"], ["done"])
       and "expected tonight from 02:00: retake, b, x" in missing[4],
       f"retake: with one pending the copy it needs stays and another goes, and a file it lacks is sent, first of the "
       f"night's; it runs that night, the week's runs after it ({plain[:3]}; {pending[:4]}; {missing[:4]})")
    # one whose side build cannot be had is not expected tonight, and keeps its copy for the night that has the build
    lacking = {"/data/local/tmp/llmbench/engines/v0.0.1/litert_lm_advanced_main": ""}
    stuck = through(16.4, nb.a, retake=a1 + " engine-build=v0.0.1", android_side_builds_missing=lambda serial, files, *a, **k:
                    {f: lacking for f in files if os.path.basename(f).startswith("retake")})
    ok(stuck[:2] == (["b1"], ["a2"]) and "retake: not run tonight, nothing sent for it: side build not on the phone" in stuck[4]
       and "expected tonight from 02:00: b, x;" in stuck[4],
       f"retake: one whose side build is not to be had tonight leaves the evening to the week's runs, and no cleanup takes "
       f"its copy ({stuck[:2]})")
    # one that finds no room tonight keeps its copy, and its hours go to the week's runs; an unusable state stops nothing
    with open(os.path.join(nb.base, "night-android-big.cells"), "w") as fh:
        fh.write("android litert-lm m/big short-chat backend=cpu file=big.litertlm\n")
    nb.hub[("m/big", "big.litertlm")] = nb.blob("big.litertlm", 90)
    big = "android litert-lm m/big short-chat backend=cpu file=big.litertlm"
    both = through(24.0, nb.a, retake=big)
    half = through(16.4, nb.a, retake=a1 + "\n" + big)
    b, x = dj.Part(nb.b, 3.0, "b", dj.HALF), dj.Part(nb.x, 2.0, "x", dj.EXTRA)
    # hours alone and behind another run of the sitting, in a night of six: the one that does not fit is passed over, the next one
    # has its hours; one anchor phase counts for the whole sitting, and a retake is a sitting of its own
    y, fits = x._replace(tag="y"), []
    for runs in ([(b, 3, 2.7), (y, 4, 3.7), (x, 2, 1.7)], [(b, 3, 2.7), (y, 3.2, 2.9)], [(b, 3), (y, 3.2)],
                 [(b._replace(tag="retake", kind=dj.RETAKE), 3, 2.7), (b, 3.2, 2.9)]):
        passed = []
        plan = dj.night_plan([(p, *(h * 3600 for h in hours)) for p, *hours in runs], nb.dev, night, passed=passed)
        fits.append(([p.tag for p in plan], [p.tag for p in passed]))
    late = [[p.tag for p in dj.night_plan([(first, 7 * 3600), (x, 3600)], nb.dev, night)]
            for first in (b._replace(tag="retake", kind=dj.RETAKE), b)]
    nb.retake(monday)
    with open(os.path.join(nb.base, "retakes.json"), "w") as fh:
        fh.write("{")
    nb.phone.pushed = []
    code, sent, _ = nb.evening(evening, **done)
    ok(both[0] == ["b1", "x1"] and both[2] == ["anchors", "b", "x"] and both[3] == ["pending"]
       and "retake: not sent ahead: free" in both[4] and half[:4] == (["b1"], ["a2"], ["anchors", "b"], ["pending"] * 2)
       and re.search(r"ahead .*'retake-2099-\d\d-\d\d-nb.cells', \['m_a1_a1.litertlm'", half[4]) and late == [["x"], ["x"]] and fits == [
           (["b", "x"], ["y"]), (["b", "y"], []), (["b"], ["y"]), (["retake"], ["b"])]
       and code == dj.EXIT_OK and "retake state unusable" in nb.said.getvalue(),
       f"retake: one that has no room tonight stays pending, with the copies it has, and the week's runs get the evening "
       f"({both[:4]}; {half[:4]}), as they do from one that would end too late ({late}); a run that does not fit is passed over, not the end of the plan ({fits}); a retake state nobody can read "
       f"stops no evening")
    # the night's cleanup: a retake's file need not be one of the phone's weekly files
    nb.retake(monday.replace(hour=13), "android litert-lm m/own short-chat backend=cpu file=own.litertlm")
    nb.hub[("m/own", "own.litertlm")] = nb.blob("own.litertlm", 0.5)
    nb.phone = FakePhone()
    nb.stage(nb.anchors, nb.b, nb.x)
    prune, kept = dj.android_prune, []
    code, sent, _ = nb.evening(evening, **done)
    with nb.on(night, android_prune=prune, _android_prune_files=lambda serial, keep, dry, hold=None: kept.append(keep)):
        dj.register_devices(nb.schedule)
        dj.android_prune("NB", nb.dev, True, schedule=nb.schedule)
    ok([n for n, _ in sent] == ["m_own_own.litertlm"] and kept and "m_own_own.litertlm" in kept[0],
       f"retake: a file only it needs is sent, and the cleanup at a sitting's end leaves it ({[n for n, _ in sent]})")


# `adb` on a phone whose /data/local/tmp/llmbench is the folder @DIR@: the phone's file tools are this host's. Each push is
# counted in @DIR@.pushes; @DIR@.fault holds "<n> <what>" for the n-th: gone (the cable: nothing answers from then on),
# wait (it does not end), byte (a byte more arrives)
FOLDER_ADB = '''#!/bin/sh
[ "$1" = -s ] && shift 2
D=/data/local/tmp/llmbench R=@DIR@ n=0 fault=
[ -f "$R.gone" ] && { echo "device not found" >&2; exit 1; }
case "$1" in
push)
    echo x >> "$R.pushes"
    n=$(($(wc -l < "$R.pushes")))
    [ -f "$R.fault" ] && read at fault < "$R.fault" && [ "$at" = "$n" ] || fault=
    to="$R${3#$D}"
    case "$fault" in
    gone) head -c 1 "$2" > "$to"; touch "$R.gone"; exit 1;;
    wait) head -c 1 "$2" > "$to"; exec sleep 60;;
    byte) cp "$2" "$to" && echo >> "$to"; exit;;
    *) cp "$2" "$to"; exit;;
    esac;;
shell)
    shift
    command -v sha256sum > /dev/null || sum='sha256sum() { shasum -a 256 "$@"; }; '
    said=$(sh -c "$sum$(echo "$*" | sed "s|$D|$R|g")")
    code=$?
    echo "$said" | sed "s|$R|$D|g"
    exit $code;;
esac
'''


class BuildPhone(FakePhone):
    """FakePhone with side builds on it: what is said about them goes to FOLDER_ADB's folder."""

    def __init__(self, base, gb=100.0):
        super().__init__(gb)
        self.dir = os.path.join(base, f"phone-{len(os.listdir(base))}")
        self.script = os.path.join(self.dir + ".bin", "adb")
        for d in (os.path.join(self.dir, "engines"), os.path.join(self.dir, "markers"), self.dir + ".bin"):
            os.makedirs(d)
        with open(self.script, "w") as fh:
            fh.write(FOLDER_ADB.replace("@DIR@", self.dir))
        os.chmod(self.script, 0o755)

    def fault(self, text=""):
        for end in (".fault", ".gone", ".pushes"):
            if os.path.exists(self.dir + end):
                os.unlink(self.dir + end)
        if text:
            with open(self.dir + ".fault", "w") as fh:
                fh.write(text + "\n")

    def folder(self, args, check=True):
        done = subprocess.run([self.script, *args], check=check, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        return done.returncode, done.stdout

    def of_builds(self, cmd):
        return "/models" not in cmd and ("/engines" in cmd or "/executorch-" in cmd or "/ortgenai" in cmd or "sidecache" in cmd)

    def adb(self, args, serial=None, timeout=30, retries=3, until=None):
        if args[0] == "push" and self.of_builds(args[2]):
            self.pushed.append((args[2].split("/llmbench/")[1], args[1]))
        return (self.folder(args)[1] if self.of_builds(" ".join(args))
                else super().adb(args, serial, timeout, retries, until))

    def sh(self, cmd, timeout=60, env=None, cwd=None):
        return (self.folder(cmd[3:], check=False) if cmd[:1] == ["adb"] and self.of_builds(" ".join(cmd))
                else super().sh(cmd, timeout, env, cwd))

    def has(self, label=""):
        """{path under engines/<label>/: its bytes}"""
        top = os.path.join(self.dir, "engines", label)
        return {os.path.relpath(os.path.join(d, f), top): open(os.path.join(d, f), "rb").read()
                for d, _, names in os.walk(top) for f in names}


class FlatPhone(BuildPhone):
    """BuildPhone with the engine builds of its own folder. `cuts`: the cable is out after so many steps of the next command that renames
    a build into place, until the job waits for the phone; `dead` "for good": it does not come back. `told`: {how many cuts
    are left then, or "wait": the exception that comes there}. `spoils`: [(a command's word, the file that is damaged after it)]."""

    def __init__(self, base, *builds):
        super().__init__(base)
        self.cuts, self.dead, self.gone, self.told, self.asked, self.spoils = [], False, False, {}, [], []
        for files in builds:
            for name, data in files.items():
                Path(self.dir, name.rpartition("/")[2]).write_bytes(data)

    def of_builds(self, cmd):
        return super().of_builds(cmd) or "/models" not in cmd and any(x in cmd for x in ("/flat", "litert_lm_", "llama-", "libggml"))

    def adb(self, args, serial=None, timeout=30, retries=3, until=None):
        if args == ["wait-for-device"] and self.dead != "for good":
            if "wait" in self.told:
                raise self.told["wait"]
            self.gone = False
        if self.gone:
            raise subprocess.CalledProcessError(1, "adb")
        if args[0] == "shell" and "mv -f" in args[1] and self.cuts:
            super().adb(["shell", " && ".join(args[1].split(" && ")[:self.cuts.pop(0)])], serial, timeout, retries, until)
            if len(self.cuts) in self.told:
                raise self.told[len(self.cuts)]
            self.gone = True
            raise subprocess.CalledProcessError(1, "adb")
        out = super().adb(args, serial, timeout, retries, until)
        if args[0] == "shell" and self.spoils and self.spoils[0][0] in args[1]:
            with open(os.path.join(self.dir, self.spoils.pop(0)[1]), "ab") as fh:
                fh.write(b"!")
        return out

    def sh(self, cmd, timeout=60, env=None, cwd=None):
        if cmd[0] == "bash":
            self.asked.append(([os.path.basename(cmd[1]), *cmd[2:]], self.own()))
        return super().sh(cmd, timeout, env, cwd)

    def own(self):
        return {f.name: f.read_bytes() for f in Path(self.dir).iterdir() if f.is_file()}

    def kept(self):
        """{folder below flat/: {file: bytes}} without the time of the change"""
        top = Path(self.dir, "flat")
        return {d.name: {f.name: f.read_bytes() for f in d.rglob("*") if f.is_file() and f.name != "changed-at"}
                for d in (top.iterdir() if top.is_dir() else [])}


def flat_change_cases(tmp, dj):
    """The evening step puts the pinned build into the phone's own folder, when the one pinned before it lies there and nothing else."""
    print("--- the evening step: the pinned build into the place of the one before it")
    import flat_build
    nb, rc = NightBench(tmp, dj, "flat-change"), dj.phone_runner()
    bins, phones = Path(nb.base, "bin"), os.path.join(nb.base, "phones")
    os.makedirs(phones)
    sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
    lite = lambda v, *libs: {n: f"{v} {n}".encode() for n in ("litert_lm_main", "litert_lm_advanced_main", "libdawn.so", *libs)}  # noqa: E731
    # llama.cpp's programs are launchers with the same bytes in many releases: the libraries tell its builds apart
    llama = lambda v, *libs: {n: f"{'any' if n.startswith('bin/') else v} {n}".encode() for n in ("bin/llama-cli", "bin/llama-bench", "lib/libllama.so", *libs)}  # noqa: E731
    plain = lambda files: {n.rpartition("/")[2]: b for n, b in files.items()}  # noqa: E731
    V0, V1, V2 = lite("v0"), lite("v1", "libGone.so"), lite("v2", "libNew.so")
    B1, B2 = llama("b1", "lib/libggml-old.so"), llama("b2", "lib/libggml-new.so")
    B2_ALL = {**B2, "lib/libmtmd.so": b"b2, in no pin"}
    entry = lambda files: {**{f"{n.replace('-', '_')}_sha256": sha(b) for n, b in plain(files).items() if not n.endswith(".so")},  # noqa: E731
                           "so_files": {n: sha(b) for n, b in plain(files).items() if n.endswith(".so")}}
    pins = {"android_pins": {"litert-lm": "v2", "llama.cpp": "b2"}, "executorch": {}, "litert-lm": {"v0": entry(V0), "v1": entry(V1), "v2": entry(V2)},
            "llama.cpp": {"b0": entry({"bin/llama-bench": b"an older launcher"}), "b1": entry(B1), "b2": entry(B2)}}
    for folder, files in (("v2", V2), ("llama-b1", B1), ("llama-b2", B2_ALL)):
        for name, data in files.items():
            (bins / folder / name).parent.mkdir(parents=True, exist_ok=True)
            (bins / folder / name).write_bytes(data)
    Path(nb.anchors).write_text("android llama.cpp m/anchor short-chat file=anchor.litertlm\n")
    Path(nb.x).write_text("android llama.cpp m/x1 short-chat file=x1.litertlm\n")
    evening = datetime.datetime(2099, 1, 1, 21)
    before = {"litert-lm": ("v1", "c" * 40), "llama.cpp": ("b1", "c" * 40)}

    def step(phone, now=evening, dry=False, **more):
        nb.phone = phone
        nb.stage(nb.anchors)
        nb.ledger.clear()
        real = {"flat_builds": dj_flat_builds, "flat_server_missing": lambda *a: None, **more}      # these phones have no llama-server
        with mock.patch.object(rc, "load_pins", lambda serial=None: pins), mock.patch.object(rc, "ANDROID_BIN_DIR", str(bins)), \
                mock.patch.object(flat_build, "pinned_before", lambda git, engine, label: raised(before[engine])):
            nb.evening(now, dry=dry, **real)
        return list(dict.fromkeys("/".join(n.split("/")[:2]) for n, _ in nb.phone.pushed)), nb.said.getvalue(), [x["reason"] for x in nb.ledger]

    def raised(x):
        if isinstance(x, Exception):
            raise x
        return x
    dj_flat_builds = dj.flat_builds
    models = ["m_a1_a1.litertlm", "m_a2_a2.litertlm", "m_b1_b1.litertlm", "m_x1_x1.litertlm"]

    phone = FlatPhone(phones, V1, B2_ALL)
    sent, said, _ = step(phone, dry=True)
    ok(sent == [] and phone.own() == {**V1, **plain(B2_ALL)} and not phone.kept() and "would put LiteRT-LM v2 into the place of v1" in said,
       f"own build: a dry run says it and changes nothing ({said[-300:]!r})")
    sent, said, lines = step(phone)
    reset = ["deploy_litert_lm_android.sh", "v1", "NB", "--check", "--reset-caches"]
    ok(phone.own() == {**V2, **plain(B2_ALL)} and phone.kept() == {"litert-lm-v1": V1} and lines == [] and phone.asked == [(reset, {**V1, **plain(B2_ALL)})],
       f"own build: v2 is in the place of v1, whole, with nothing of v1 beside it; v1 lies whole in flat/; the engine caches went before the "
       f"change ({sorted(phone.own())}; {sorted(phone.kept())}; {lines}; {phone.asked and phone.asked[0][0]})")
    ok(sent == ["flat/litert-lm-v2.part", *models] and len(nb.turns) == 5 and all(os.access(Path(phone.dir, t), os.X_OK) for t in V2 if t.startswith("litert")),
       f"own build: in one turn of its own, before the model files of the night's lists ({sent}; {len(nb.turns)} turns)")
    rows = [dict(campaign="results/raw/2099-dashboard-v1-nb", platform="android", device="NB", timestamp="2099-01-02T03:00:00Z")]
    later = dict(load_rows=lambda path=None: rows, load_session_cells=lambda: {rows[0]["campaign"]: nb.a}, cut_sitting=lambda *a: False)
    night = evening + datetime.timedelta(days=1)
    kept = []
    for more in ({}, dict(later, load_session_cells=lambda: {rows[0]["campaign"]: nb.x}), dict(later, load_admission=lambda: {rows[0]["campaign"]: False}),
                 dict(later, load_rows=lambda path=None: [dict(rows[0], timestamp="2026-12-01T03:00:00Z")]), later):
        sent, said, lines = step(phone, night, **more)
        kept.append((sorted(phone.kept()), sent, lines))
    ok(kept == [(["litert-lm-v1"], [], [])] * 4 + [([], [], [])] and "a night has passed with it" in said and phone.own() == {**V2, **plain(B2_ALL)},
       f"own build: v1 stays in flat/ until a sitting with rows of the new one was admitted ({kept})")

    phone = FlatPhone(phones, V2, B1, {"libggml-older.so": b"of an older release"})
    sent, said, lines = step(phone)
    ok(phone.own() == {**V2, **plain(B2_ALL)} and phone.kept() == {"llama.cpp-b1": {**plain(B1), "libggml-older.so": b"of an older release"}} and lines == []
       and phone.asked == [], f"own build: llama.cpp gets every library of its release, no libggml-*.so of an older one stays, no engine cache "
       f"goes ({sorted(phone.own())}; {sorted(phone.kept())}; {lines})")

    print("--- the evening step: a build that lacks a file is made whole")
    bench, whole, got = "llama-bench", {**V2, **plain(B2_ALL)}, {}
    without = lambda files, *names: {n: b for n, b in plain(files).items() if n not in names}  # noqa: E731
    for name, files, more in (("a program is missing", without(B2_ALL, bench), {}), ("a library is missing", without(B2_ALL, "libllama.so"), {}),
                              ("a program of another release", without(B2_ALL, bench), {bench: b"an older launcher"})):
        phone = FlatPhone(phones, V2, files, more)
        with mock.patch.object(rc, "load_pins", lambda serial=None: pins), nb.on(evening, flat_builds=dj_flat_builds, sh=phone.sh):
            with mock.patch.object(rc, "adb", phone.adb):
                seen = dj.flat_builds("NB", nb.schedule, nb.dev)
        sent, said, lines = step(phone)
        got[name] = len(seen), sent[:1], phone.own() == whole and os.access(Path(phone.dir, bench), os.X_OK), phone.kept(), phone.asked, lines, said.count("the phone's own llama.cpp: ")
    ok(got == dict.fromkeys(got, (1, ["flat/llama.cpp-b2.part"], True, {}, [], [], 1)), f"own build: the pinned build gets what it lacks, nothing is kept beside it "
       f"and no cache goes ({got})")
    phone = FlatPhone(phones, V2, without(B1, bench))
    sent, said, lines = step(phone)
    ok(phone.own() == whole and phone.kept() == {"llama.cpp-b1": plain(B1)} and sent[:2] == ["flat/llama.cpp-b1.part", "flat/llama.cpp-b2.part"] and lines == [],
       f"own build: the one before the pin lacks a file: it gets it first, then the pinned one goes into its place ({sent}; {sorted(phone.kept())}; {lines})")
    phone = FlatPhone(phones, V2, without(B2_ALL, bench), {bench: b"nobody knows it"})
    sent, said, lines = step(phone)
    ok(phone.own()[bench] == b"nobody knows it" and sent == models and lines == [], f"own build: a program that no pin names is a person's ({sent}; {lines})")
    phone = FlatPhone(phones, V0, {"libdawn.so": V2["libdawn.so"]}, without(B2_ALL, bench))
    with mock.patch.object(rc, "adb", phone.adb):
        at = flat_build.Phone(rc, "NB")
        old, new = (flat_build.pinned(rc, "litert-lm", v, pins) for v in ("v1", "v2"))
        older = flat_build.place(at, old, new, "flat/none", flat_build.spare(rc, "litert-lm", pins))
        with mock.patch.object(flat_build.Phone, "shell", lambda self, command, timeout=300: ""):
            silent = flat_build.lacking(at, "llama.cpp", "b2", pins)
        with mock.patch.object(flat_build.Phone, "sums", lambda self, folder, names: {}):
            empty = flat_build.place(at, old, new, "flat/none", flat_build.spare(rc, "litert-lm", pins))
        lacks = flat_build.lacking(at, "llama.cpp", "b2", pins)
    ok((older, empty, silent, lacks) == ("other", "other", [], [bench]), f"own build: an older build is not a part of the pinned one for a library they share; "
       f"an empty answer is none, and names no missing file ({older}, {empty}, {silent}, {lacks})")
    phone, half = FlatPhone(phones, V2, without(B2_ALL, bench)), without(whole, bench)
    sent, said, lines = step(phone, plan=[], send_one=lambda *a, **k: (False, "exit 1: gone", 0.0))
    ok(phone.own() == half and len(lines) == 1 and "llama.cpp: b2 without its llama-bench on the phone, b2 is the pin; not changed: RuntimeError: it was not sent "
       "(exit 1: gone); b2 is still not whole): left out until they are: no list;" in lines[0], f"own build: when that fails, one line says so and no list is left "
       f"out for it ({lines})")

    ends = {}
    for cuts in ([3], [3, 3]):
        phone = FlatPhone(phones, V2, without(B2_ALL, bench))
        phone.cuts = list(cuts)
        sent, said, lines = step(phone)
        ends[len(cuts)] = phone.own() == whole, len(lines)
        ok(sent[-len(models):] == models and "not run tonight" not in said, f"own build: its lists run without the missing file's rows, so they get their "
           f"model files, whether it could be made whole or not ({len(cuts)}; {sent})")
        sent, said, lines = step(phone, night)
        ends[len(cuts), "next"] = phone.own() == whole, len(lines)
    ok(ends == {1: (True, 0), (1, "next"): (True, 0), 2: (False, 1), (2, "next"): (True, 0)}, f"own build: cut while it is made whole: the second try, else the "
       f"next evening, puts it in ({ends})")

    # the second try finds files of the new build alone, and no room: the old build comes back, though such a phone could also be one that lacks files
    puts, rooms = [], iter([None, None, flat_build.Refused("no room")])

    def room():
        full = next(rooms)
        if full:
            raise full
    with mock.patch.multiple(flat_build, place=mock.Mock(side_effect=["old", "other", "part", "other", "old"]), keep_old=lambda *a: None,
                             put_in=lambda phone, source, *a: puts.append(source)), \
            mock.patch.multiple(flat_build.Phone, whole=lambda *a: False, shell=lambda *a, **k: "", flat=lambda *a: {}, back=lambda *a: None):
        try:
            flat_build.change(flat_build.Phone(rc, "NB"), "llama.cpp", "b1", "b2", pins, lambda build: None, lambda label: None, room, lambda text: None)
            end = "changed"
        except (RuntimeError, flat_build.Refused) as e:
            end = f"{type(e).__name__}: {e}"
    ok(end == "RuntimeError: no room; b1 is in place again" and [os.path.basename(p) for p in puts] == ["llama.cpp-b2", "llama.cpp-b1"],
       f"own build: what a change that was cut left there is never taken for a build that lacks files ({end}; {puts})")

    print("--- the evening step: any other build in the phone's own folder is a person's")
    damaged = {**V1, "libdawn.so": b"another library"}
    for name, files, why in (("a build that no pin named last", V0, "v1 was pinned before v2, and only that one is replaced"),
                             ("one other library", damaged, "the files there are not those of v1, which was pinned before")):
        phone = FlatPhone(phones, files, B2_ALL)
        sent, said, lines = step(phone)
        ok(phone.own() == {**files, **plain(B2_ALL)} and not phone.kept() and phone.asked == [] and sent == [models[3]] and len(lines) == 1 and why in lines[0]
           and lines[0].startswith("evening step: the phone's own builds are not the pinned ones, the next evening step tries again (LiteRT-LM: v")
           and "left out until they are: night-android-a.cells, night-android-b.cells, night-android-whole.cells; by a person" in lines[0]
           and "a: not run tonight, nothing sent for it: LiteRT-LM: v" in said,
           f"own build: {name}: nothing is changed or sent for it, one line says why and which lists are left out, the other list gets its files "
           f"({sent}; {lines})")
    phone = FlatPhone(phones, V1, B2_ALL)
    before["litert-lm"] = flat_build.Refused("the pin v2 is not on origin/main")
    sent, said, lines = step(phone)
    before["litert-lm"] = ("v1", "c" * 40)
    ok(phone.own() == {**V1, **plain(B2_ALL)} and nb.turns[1:] == [] and "the pin v2 is not on origin/main" in lines[0],
       f"own build: a pin that is not public changes no phone ({lines})")
    nb.dev["free_floor_gib"] = 99
    phone = FlatPhone(phones, V1, B2_ALL)
    sent, said, lines = step(phone, plan=[])
    del nb.dev["free_floor_gib"]
    ok(phone.own() == {**V1, **plain(B2_ALL)} and not phone.kept() and sent == [] and "above the phone's floor of" in lines[0],
       f"own build: without the room for it nothing is sent ({lines})")

    phone, tidied = FlatPhone(phones, V1, B2_ALL), mock.Mock(return_value=[])
    with mock.patch.object(flat_build, "tidy", tidied):
        sent, said, lines = step(phone, flat_builds=lambda *a: [("litert-lm", None, "v2"), ("llama.cpp", None, "b2")])
    ok(sent == models and lines == [] and phone.own() == {**V1, **plain(B2_ALL)} and not tidied.called and "did not say which build of its own" in said,
       f"own build: with no answer about a build nothing is changed or cleaned, and every list gets its files ({sent}; {lines})")

    print("--- the evening step: a cut while the pinned build goes to its place")
    OLD, NEW, ends = {**V1, **plain(B2_ALL)}, {**V2, **plain(B2_ALL)}, {}
    for steps in (1, 2, 3, 4):
        phone = FlatPhone(phones, V1, B2_ALL)
        phone.cuts = [steps]
        sent, said, lines = step(phone)
        ends[f"once {steps}"] = phone.own() == NEW and lines == [] and phone.kept() == {"litert-lm-v1": V1}
        phone = FlatPhone(phones, V1, B2_ALL)
        phone.cuts = [steps, steps]
        sent, said, lines = step(phone)
        ends[f"twice {steps}"] = phone.own() == OLD and len(lines) == 1 and "v1 is in place again" in lines[0] and models[0] not in sent and models[3] in sent
        phone = FlatPhone(phones, V1, B2_ALL)
        phone.cuts, phone.dead = [steps], "for good"
        with contextlib.suppress(subprocess.CalledProcessError):
            step(phone, plan=[])
        half, phone.gone, phone.dead = phone.own(), False, False
        runs = steps > 1 and not any(t in half for t in ("litert_lm_main", "litert_lm_advanced_main")) or steps == 1 and half == OLD
        sent, said, lines = step(phone, night)
        ends[f"dead {steps}"] = runs and phone.own() == NEW and lines == [] and phone.kept() == {"litert-lm-v1": V1}
    ok(all(ends.values()), f"own build: cut anywhere in the renames, no program is left to run on a mixture; the second try, or the next evening, puts "
       f"the new build in; after two cuts the old one is in place again, whole, and only the lists that run it are left out ({ends})")
    ends = {}
    for cuts, at in (([1], 0), ([2], 0), ([3], 0), ([4], 0), ([2, 2, 3], 0), ([3], "wait")):
        phone, name = FlatPhone(phones, V1, B2_ALL), f"{cuts} {at}"
        phone.cuts, phone.told = list(cuts), {at: dj.Stopped(143)}
        with contextlib.suppress(dj.Stopped):
            step(phone)
            ends[name] = "it went on"
        free, phone.gone, phone.told = not os.path.exists(nb.dev["hold"]), False, {}
        _, said, lines = step(phone, night)
        ends[name] = ends.get(name) or (free, phone.own() == NEW and lines == [] and phone.kept() == {"litert-lm-v1": V1})
    with mock.patch.object(rc, "observed_engine", mock.Mock(side_effect=dj.Stopped(143))), contextlib.suppress(dj.Stopped):
        ends["asked"] = dj_flat_builds("NB", nb.schedule, nb.dev)
    ok(len(ends) == 6 and set(ends.values()) == {(True, True)}, f"own build: a TERM to the job ends the change at once, whatever it was doing, and the "
       f"phone is given back; the next evening puts the new build in ({ends})")
    ends = {}
    for name, spoil, words in (("the copy of the old build", ("cp -p ", "flat/litert-lm-v1.part/libdawn.so"), "the copy of the old build is not whole"),
                               ("the copy of the new files", ("flat/ready && cd", "flat/ready/libdawn.so"), "the copy of the new files is not whole"),
                               ("a file in place", ("mv -f", "libdawn.so"), "the files in place are not the pin's after the change")):
        phone = FlatPhone(phones, V1, B2_ALL)
        phone.spoils = [spoil]
        _, said, lines = step(phone, plan=[])
        once = words in said and phone.own() == NEW and lines == [] and phone.kept() == {"litert-lm-v1": V1}
        phone = FlatPhone(phones, V1, B2_ALL)
        phone.spoils = [spoil, spoil]
        _, said, lines = step(phone, plan=[])
        ends[name] = once, phone.own() == OLD and len(lines) == 1 and words + "; v1 is in place again" in lines[0]
    ok(ends == {n: (True, True) for n in ends}, f"own build: a file that differs after a copy or in its place is seen: the second try, else the old build ({ends})")
    phone, broken = FlatPhone(phones, V1, B2_ALL), []

    def not_sent(hold, dev, send, end, env=None):
        broken.append(send.copy.path)
        return False, "exit 1: gone", 0.0
    sent, said, lines = step(phone, plan=[], send_one=not_sent)
    ok(phone.own() == OLD and len(broken) == 2 and len(lines) == 1 and "it was not sent (exit 1: gone); v1 is in place again" in lines[0],
       f"own build: a send that fails is tried twice, the old build has not moved ({broken}; {lines})")

    print("--- a sitting: the lists of a build that is not the pinned one are left out, the others run")
    nb.phone = FlatPhone(phones, V1, B2_ALL)
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    at = datetime.datetime(2099, 1, 2, 2)
    got = {name: nb.sit(at, flat_builds=lambda *a, w=wrong: w)[1] for name, wrong in (
        ("right", []), ("part", [("llama.cpp", "b2 without its llama-bench", "b2")]), ("lite", [("litert-lm", "v1", "v2")]), ("silent", [("litert-lm", None, "v2")]), ("anchor", [("llama.cpp", "b1", "b2")]))}
    ok(got == {"right": ["anchors", "a", "b", "x"], "part": ["anchors", "a", "b", "x"], "lite": ["anchors", "x"], "silent": ["anchors", "a", "b", "x"], "anchor": []},
       f"own build: with another LiteRT-LM its lists are left out; a phone that did not answer keeps them, and one whose build lacks a file; with "
       f"another build for the anchors nothing starts ({got})")
    nb.builds = {nb.b: {"engines/v9/tool": "not there"}}
    (_, reason, *_), _ = nb.sit(at, flat_builds=lambda *a: [("litert-lm", "v1", "v2")])
    nb.builds = {}
    ok(reason == "ok; skipped, the phone's own build is not the pinned one (LiteRT-LM: v1 on the phone, v2 is the pin): night-android-a.cells, "
       "night-android-b.cells", f"own build: the sitting's reason says which build it was, and names the lists ({reason!r})")
    with mock.patch.object(rc, "load_pins", lambda serial=None: pins), nb.on(at, flat_builds=dj_flat_builds):
        whole = dj.flat_builds("NB", nb.schedule, nb.dev)
        Path(nb.phone.dir, "litert_lm_advanced_main").unlink()
        gone = dj.flat_builds("NB", nb.schedule, nb.dev)
    ok(whole == [("litert-lm", "v1", "v2")] and gone == [("litert-lm", "no build", "v2")],
       f"own build: a folder without its program has no build, which is no missing answer ({whole}; {gone})")

    print("--- which build was pinned before, and is the pin public")
    repo = Path(nb.base, "history")
    git = lambda *a: (lambda p: (p.returncode, p.stdout))(subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True))  # noqa: E731
    (repo / "android").mkdir(parents=True)
    git("init", "-qb", "main")
    git("config", "user.name", "t")
    git("config", "user.email", "t@example.com")

    def pinned(lite, note=""):
        (repo / "android/engine-pins.json").write_text(json.dumps({"android_pins": {"litert-lm": lite}, "note": note}))
        git("add", "android/engine-pins.json")
        git("commit", "-qm", lite + note)
        return git("rev-parse", "HEAD")[1].strip()

    def asked(label="v2"):
        try:
            return flat_build.pinned_before(git, "litert-lm", label)
        except flat_build.Refused as e:
            return str(e)
    pinned("v1")
    got = [asked("v1")]
    moved = pinned("v2")
    pinned("v2", " another entry")
    git("update-ref", "refs/remotes/origin/main", "HEAD~2")
    got.append(asked())
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    got.append(asked())
    (repo / "android/engine-pins.json").write_text("{}")
    got.append(asked())
    ok(got == ["what was pinned before v1 is not in the history of android/engine-pins.json", "the pin v2 is not on origin/main", ("v1", moved),
               "android/engine-pins.json has changes that are not committed"], f"own build: the pin before comes from the file's history ({got})")


def cache_marker_cases(tmp, dj):
    """A CPU weight cache that is deleted while its model file stays takes the markers that say it is built with it
    (android_drop, the cleanup at a sitting's end): the run that builds it again is firstEver in its records."""
    print("--- a weight cache goes alone: so do its firstEver markers, and no others")
    rc, base = dj.phone_runner(), os.path.join(tmp, "cache-markers")
    file, cache = "m_A_a.litertlm", "m_A_a.litertlm_1_2.xnnpack_cache"

    def mark(arm, build=None, paired="", of=file):
        """The marker's name as the runner makes it, `paired` for a row with a context length."""
        return os.path.basename(rc.litert_marker(of, "litert-lm-" + arm, build)).replace(".cachebuilt", paired + ".cachebuilt")
    flat = {mark("cpu"), mark("cpu-xnnpack"), mark("cpu", paired=".v1.0.0.ctx2048")}
    side = {mark("cpu", "v2.0.0"), mark("cpu-ynnpack", "v2.0.0"), mark("cpu", "v2.0.0", ".v2.0.0.ctx2048")}
    others = {mark("gpu"), mark("gpu", "v2.0.0"), mark("cpu", "v2.0.0-pregpu"), mark("cpu", of="m_A_a.litertlm2"),
              mark("cpu", "v2.0.0", of="m_A_b.litertlm")}
    files = {f"models/{file}", f"models/{cache}", f"engines/v2.0.0/models/{cache}", "models/m_A_a.litertlm2",
             "models/m_A_b.litertlm"} | {"markers/" + m for m in flat | side | others}
    unread = []

    def shell(cmd, timeout=60, **k):
        """The phone's shell over the folder `base`."""
        if cmd[-1].startswith("stat -c %s "):       # not every host's stat knows -c
            return 0, str(os.path.getsize(shlex.split(cmd[-1])[-1]))
        if unread and cmd[-1].startswith("ls "):
            return 1, "error: closed"
        done = subprocess.run(["sh", "-c", cmd[-1]], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        return done.returncode, done.stdout

    def gone(act):
        """What `act` deletes of a phone with all of it -> (the names, its log)."""
        shutil.rmtree(base, ignore_errors=True)
        for f in files:
            os.makedirs(os.path.dirname(os.path.join(base, f)), exist_ok=True)
            open(os.path.join(base, f), "w").close()
        with mock.patch.object(dj, "ANDROID_DEV_DIR", base), mock.patch.object(dj, "sh", shell), \
                mock.patch.object(dj, "android_prune_has_hold", lambda hold: True), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            act()
        left = {os.path.relpath(os.path.join(at, n), base) for at, _, names in os.walk(base) for n in names}
        return files - left, said.getvalue()
    keep = {file, file + "@", "m_A_a.litertlm2", "m_A_b.litertlm"}
    got = [gone(act) for act in (lambda: dj.android_drop("X", {cache: 1.0}, False),
                                 lambda: dj.android_drop("X", {cache + "@v2.0.0": 1.0}, False),
                                 lambda: dj._android_prune_files("X", keep, False),
                                 lambda: dj.android_drop("X", {cache: 1.0, cache + "@v2.0.0": 1.0}, True),
                                 lambda: dj._android_prune_files("X", keep, True))]
    unread.append(True)
    got.append(gone(lambda: dj.android_drop("X", {cache: 1.0, "m_A_b.litertlm": 1.0}, False)))
    of = [{f"models/{cache}"} | {"markers/" + m for m in flat}, {f"engines/v2.0.0/models/{cache}"} | {"markers/" + m for m in side}]
    ok([g for g, _ in got] == [of[0], of[1], of[1], set(), set(), {"models/m_A_b.litertlm", "markers/" + mark("cpu", "v2.0.0",
                                                                                                    of="m_A_b.litertlm")}]
       and all(all(m in said for m in ms) for (_, said), ms in zip(got[1:5], (side, side, flat | side, side)))
       and "not deleted" in got[5][1],
       f"markers: a weight cache of the pinned build, or of a side build, goes with the markers of its file's CPU rows on "
       f"that build, for room and at a sitting's end; the GPU's, another build's and another file's stay; a dry run names "
       f"them; with the markers unread the cache stays ({[sorted(g) for g, _ in got]})")


def side_build_cases(tmp, dj):
    """§13, the evening step's side builds: a build a list of the night names and the phone lacks goes over whole, in one
    turn, before the list's model files; from android/bin, else from its public archive or its fetch script, always the
    files of android/engine-pins.json; a build that is there is never written over; what cannot be sent is named."""
    print("--- the evening: the side builds of the night's lists")
    import pin_bump
    import side_build_fetch
    import tarfile
    D = datetime.datetime
    evening = next(D(2099, 1, d, 21) for d in range(1, 8) if D(2099, 1, d).weekday() == 6)
    nb = NightBench(tmp, dj, "side-builds")
    rc, real_missing = dj.phone_runner(), dj.android_side_builds_missing
    bins, phones = os.path.join(nb.base, "bin"), os.path.join(nb.base, "phones")
    os.makedirs(phones)
    GPU, CPU, SNAP = "v9.9.9-pregpu", "v9.9.9", "b9999-snapdragon"
    pins = {"litert-lm": {}, "llama.cpp": {}, "executorch": {}, "android_pins": {"litert-lm": CPU, "llama.cpp": "b9999"}}
    sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731

    def files_of(label):
        return {n: f"{label} {n}".encode() for n in ("litert_lm_main", "litert_lm_advanced_main", "libGpu.so", "libdawn.so")}

    def host(folder, files):
        for name, data in files.items():
            path = os.path.join(bins, folder, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(data)

    def pin(label, files):
        pins["litert-lm"][label] = {"litert_lm_main_sha256": sha(files["litert_lm_main"]),
                                    "litert_lm_advanced_main_sha256": sha(files["litert_lm_advanced_main"]),
                                    "so_files": {n: sha(b) for n, b in files.items() if n.endswith(".so")}}
    gpu, cpu = files_of(GPU), files_of(CPU)
    pin(GPU, gpu)
    pin(CPU, cpu)
    snap = {f"{d}/{n}": f"{SNAP} {n}".encode() for d, n in (("bin", "llama-cli"), ("bin", "llama-bench"), ("bin", "llama-server"),
                                                            ("lib", "libllama.so"), ("lib", "libmtmd.so"))}
    pins["llama.cpp"][SNAP] = {"llama_cli_sha256": sha(snap["bin/llama-cli"]), "so_files": {
        "libllama.so": sha(snap["lib/libllama.so"])}, "llama_bench_sha256": sha(snap["bin/llama-bench"]),
        "llama_server_sha256": sha(snap["bin/llama-server"])}

    def names(cells, *rows):
        """The cells file with a side-build row of each (engine, backend, label) beside its own rows."""
        model = os.path.basename(cells)[len("night-android-"):-len(".cells")] + "1"
        with open(cells) as fh:
            own = [ln for ln in fh if "engine-build=" not in ln]
        with open(cells, "w") as fh:
            fh.writelines(own + [f"android {e} m/{model} short-chat backend={b} engine-build={label} file={model}.litertlm\n"
                                 for e, b, label in rows])

    def step(phone, now=evening, **more):
        """An evening on `phone` -> (exit code, what was pushed in turn, what the log says)"""
        nb.phone = phone
        with mock.patch.object(rc, "load_pins", lambda serial=None: pins), mock.patch.object(rc, "ANDROID_BIN_DIR", bins):
            code, sent, _ = nb.evening(now, android_side_builds_missing=real_missing, **more)
        order = []
        for name, _ in sent:
            name = "/".join(name.split("/")[:2]) if name.startswith("engines/") else name
            order += [name] if order[-1:] != [name] else []
        return code, order, nb.said.getvalue()

    def fresh(gb=100.0):
        phone = nb.phone = BuildPhone(phones, gb)
        nb.stage(nb.anchors)
        return phone
    A, B, X = ["m_a1_a1.litertlm", "m_a2_a2.litertlm"], ["m_b1_b1.litertlm"], ["m_x1_x1.litertlm"]
    part = f"engines/{GPU}.part"

    # --- a build that is not there, and two lists that name it
    host(GPU, gpu)
    names(nb.a, ("litert-lm", "gpu", GPU))
    names(nb.b, ("litert-lm", "gpu", GPU))
    dry = fresh()
    code, sent, said = step(dry, dry=True)
    size = sum(map(len, gpu.values()))
    ok(code == dj.EXIT_OK and sent == [] and dry.has() == {} and said.count(f"would send engines/{GPU} ") == 1
       and f"a: would send engines/{GPU} ({size / 1e9:.2f} GB, " in said and "; side build, from " in said
       and said.count("would send m_") == 4,
       f"side build: a dry run names it once, with its size and where it comes from, and sends nothing ({said[-300:]!r})")
    phone = fresh()
    for name in (f"m.gpu.{GPU}.sidecache.cachebuilt", f"m.cpu.{CPU}.sidecache.cachebuilt"):
        open(os.path.join(phone.dir, "markers", name), "w").close()
    os.makedirs(os.path.join(phone.dir, "engines", "old-build"))
    code, sent, said = step(phone)
    ok(code == dj.EXIT_OK and sent == [part, *A, *B, *X] and phone.has(GPU) == gpu and len(nb.turns) == 5
       and os.listdir(os.path.join(phone.dir, "engines")).count(GPU) == 1
       and all(os.access(os.path.join(phone.dir, "engines", GPU, t), os.X_OK) for t in gpu if not t.endswith(".so"))
       and "4 files and 1 side build sent ahead" in said,
       f"side build: one two lists name goes over once, whole, in a turn of its own before the first list's model files "
       f"({sent}; {len(nb.turns)} turns; {sorted(phone.has(GPU))})")
    ok(os.listdir(os.path.join(phone.dir, "markers")) == [f"m.cpu.{CPU}.sidecache.cachebuilt"],
       "side build: the firstEver markers an earlier copy of it left go, so the first run on this one is labelled; another "
       "build's stay")
    ok("names (only named here, nothing is deleted): /data/local/tmp/llmbench/engines/old-build\n" in said
       and os.path.isdir(os.path.join(phone.dir, "engines", "old-build")),
       "side build: one on the phone that no pin and no weekly list names is named in the log and stays")
    code, sent, said = step(phone, evening.replace(hour=22))
    ok(code == dj.EXIT_OK and sent == [] and nb.turns == [] and "a: every copy on the phone" in said,
       f"side build: the next evening sends nothing and takes no turn ({sent}; {len(nb.turns)})")

    # --- a send that fails, a connection that breaks, a phone on which the night would measure nothing
    calls, keys = os.path.join(nb.base, "calls"), os.path.join(nb.base, "keys.json")
    with open(keys, "w") as fh:
        json.dump({"morning_call": f"cat >> {calls}"}, fh)
    only = [dj.Part(nb.a, 8.0, "a", dj.HALF)]

    def fails(times, gone=0, of=None, **more):
        """An evening whose first `times` sends of the build (`of`: its label) fail, adb not listing the phone for `gone` minutes after each
        -> (exit code, what was pushed, the log, the tries, when it ended, the lines on a night of nothing, who was called)"""
        real, tries, cut, back = {n: getattr(rc, n) for n in ("push_side_build", "push_verified")}, [], [], [evening]

        def push(name):
            def send(*args):
                if name == more.get("what", "push_side_build") and len(cut) < times and of in (None, getattr(args[0], "label", None)):
                    tries.append(name)
                    cut.append(name)
                    back[0] = nb.clock.at + datetime.timedelta(minutes=gone)
                    raise SystemExit("the connection broke")
                tries.append(name)
                return real[name](*args)
            return send
        nb.ledger.clear()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(calls)
        with mock.patch.object(rc, "push_side_build", push("push_side_build")), mock.patch.object(rc, "push_verified", push("push_verified")):
            code, sent, said = step(fresh(), **{"LOCAL_PATHS": keys, "android_state": lambda s: None if nb.clock.at < back[0] else "device",
                                                **{k: v for k, v in more.items() if k != "what"}})
        lines = [r["reason"] for r in nb.ledger if dj.NOTHING_TONIGHT in r["reason"]]
        return (code, sent, said, tries.count(more.get("what", "push_side_build")), nb.clock.at, lines,
                open(calls).read() if os.path.exists(calls) else "")
    once, twice, broke = fails(1), fails(2), fails(1, gone=30)
    ok(once[:2] == (dj.EXIT_OK, [part, *A, *B, *X]) and once[3] == 2 and once[4] < evening + datetime.timedelta(minutes=5),
       f"side build: a send that fails is made again at once, before anything else goes ({once[1]}; {once[3]} tries)")
    ok(twice[:2] == (dj.EXIT_OK, [*A, *B, *X, part]) and twice[3] == 3 and twice[4] >= evening + datetime.timedelta(hours=1)
       and f"one more try in 60 min: engines/{GPU}" in twice[2] and "1 side build sent ahead" in twice[2],
       f"side build: one that fails twice is tried once more when the rest of the evening is over ({twice[1]}; {twice[3]} tries)")
    window = nb.schedule["evening_send"]
    with mock.patch.dict(window, {"until": "21:10"}):
        close = fails(2)
    ok(close[3] == 2 and close[1] == [*A, *B, *X] and close[4] < evening.replace(hour=21, minute=10) and "one more try" not in close[2],
       f"side build: no last try when the step ends before it ({close[1]}; {close[3]} tries; {close[4]:%H:%M})")
    ok(broke[:2] == (dj.EXIT_OK, [part, *A, *B, *X]) and "adb lists NB again" in broke[2],
       f"evening: a connection that breaks while a build goes over: the step waits for it and goes on ({broke[1]})")
    file = fails(1, gone=30, what="push_verified")
    ok(file[:2] == (dj.EXIT_OK, [part, *A, *B, *X]) and not file[5], f"evening: the same with a model file ({file[1]}; {file[5]})")
    lost = fails(1, what="push_verified")
    ok(lost[1] == [part, *B, *X] and lost[3] == 3, f"evening: a model file that fails while the phone is there is not sent again ({lost[1]})")
    host(CPU, cpu)
    with open(nb.b) as fh:
        rows_of_b = fh.read()
    with open(nb.b, "a") as fh:
        fh.write(f"android litert-lm m/b1 short-chat backend=cpu file=b1.litertlm engine-build={CPU} beside={CPU}\n")
    newer = fails(3, of=CPU)
    late = fails(2, of=CPU)
    with open(nb.b, "w") as fh:
        fh.write(rows_of_b)
    shutil.rmtree(os.path.join(bins, CPU))
    ok(late[1] == [part, *B, *A, *X, f"engines/{CPU}.part"] and "left out tonight, their lists run without them" not in late[2]
       and newer[1] == [part, *B, *A, *X] and "left out tonight, their lists run without them" in newer[2],
       f"evening: the build of a newer release has its last try too, and is left out only after it ({late[1]}; {newer[1]})")
    ok(not any(r[5] or r[6] for r in (once, twice, broke, file, lost, late, newer)), "evening: a night that measures something calls nobody")
    ended = fails(1, gone=24 * 60)
    ok(ended[:2] == (dj.EXIT_BUSY, []) and "stopped: adb does not list the phone any more" in ended[2] and len(ended[5]) == 1
       and "adb does not list it as ready" in ended[5][0] and ended[6].count(dj.NOTHING_TONIGHT) == 1,
       f"evening: a phone that is gone for the rest of the evening: one line and one call, not two ({ended[0]}; {ended[1]}; {ended[5]})")

    # every list that is left needs the build: it is never there, it comes with the last try, another list runs without it
    with open(nb.a) as fh:
        both = fh.read()
    with open(nb.a, "w") as fh:
        fh.writelines(ln + "\n" for ln in both.splitlines() if "engine-build=" in ln)
    never, last, other = fails(9, plan=only), fails(2, plan=only), fails(9, plan=[*only, dj.Part(nb.x, 2.0, "x", dj.EXTRA)])
    why = f"{dj.NOTHING_TONIGHT}: side build not on the phone as android/engine-pins.json has it: litert-lm/{GPU} (a)"
    ok(never[3] == 3 and len(never[5]) == 1 and never[5][0].startswith("evening step: " + why + "; by hand: ./bench ")
       and nb.dev["display"] in never[6] and why.split(": ", 1)[1] in never[6] and "--only nb --evening-send" in never[6]
       and never[6].count(dj.NOTHING_TONIGHT) == 1 and "a person was called (exit 0)" in never[2],
       f"evening: a night in which no list could start is one line in the ledger and one call, with the cause and the command "
       f"({never[3]} tries; {never[5]}; {never[6]!r})")
    ok(last[1] == [part, A[0]] and not last[5] + [last[6]][:bool(last[6])], f"evening: not when the last try brings it ({last[1]}; {last[5]})")
    ok(not other[5] and not other[6], f"evening: not while one list of the night can start ({other[5]})")
    beyond = fails(9, night_runs=lambda *a, **k: [(only[0], 0.0), (dj.Part(nb.x, 2.0, "x", dj.EXTRA), 24 * 3600.0)])
    ok(len(beyond[5]) == 1 and beyond[5][0].startswith("evening step: " + why + "; by hand: "),
       f"evening: a list too long for the night is none that could start, and none that lacks something ({beyond[5]})")
    with open(nb.a, "w") as fh:
        fh.write(both)

    # every list of the night needs the build, and its one fetch fails: the night's own runs are asked, not a plan made up here
    away = os.path.join(nb.base, "away")
    os.rename(os.path.join(bins, GPU), away)
    names(nb.x, ("litert-lm", "gpu", GPU))
    for f in (nb.a, nb.b, nb.x):
        with open(f) as fh:
            rows = [ln for ln in fh if "engine-build=" in ln]
        shutil.copy(f, f + ".whole")
        with open(f, "w") as fh:
            fh.writelines(rows)
    found = SimpleNamespace(name="its archive", bytes=1)
    no_net = mock.patch.object(side_build_fetch, "fetch", side_effect=OSError("the network is away"))
    with mock.patch.object(side_build_fetch, "source", lambda build: found), no_net as fetch:
        unfetched = fails(0)
        fetches = fetch.call_count
    os.rename(away, os.path.join(bins, GPU))
    ok(unfetched[:2] == (dj.EXIT_OK, []) and fetches == 1 and len(unfetched[5]) == 1 and "the network is away" in unfetched[2]
       and unfetched[5][0].startswith("evening step: " + why.replace("(a)", "(a, b, x)") + "; by hand: ") and unfetched[6].count(dj.NOTHING_TONIGHT) == 1,
       f"evening: a build that could not be fetched, and no list starts without it: one line and one call ({unfetched[:2]}; {fetches}; {unfetched[5]})")

    # a retake waits for a build that is not to be had: with another list the night measures, alone it does not
    nb.retake(evening, f"android litert-lm m/x1 short-chat backend=gpu engine-build={CPU} file=x1.litertlm")
    beside, alone = fails(0), fails(0, week_state=lambda *a, **k: (True, "done"))
    nb.retake(evening)
    ok(not beside[5] and not beside[6] and len(alone[5]) == 1 and f"side build not on the phone as android/engine-pins.json has it: litert-lm/{CPU} (retake)"
       in alone[5][0] and alone[6].count(dj.NOTHING_TONIGHT) == 1,
       f"evening: a retake without its build is the night's only run: said and called; beside a list that starts it is not ({beside[5]}; {alone[5]})")
    for f in (nb.a, nb.b, nb.x):
        os.replace(f + ".whole", f)
    names(nb.x)

    # the only list's model file has no copy on this computer: at night the run is held back, so nothing starts
    lost = nb.hub.pop(("m/x1", "x1.litertlm"))
    x_only = [dj.Part(nb.x, 2.0, "x", dj.EXTRA)]
    uncopied, others = fails(0, plan=x_only), fails(0)
    nb.hub[("m/x1", "x1.litertlm")] = lost
    ok(uncopied[1] == [] and len(uncopied[5]) == 1 and "model files this computer has no copy of: m_x1_x1.litertlm (x); by hand: " in uncopied[5][0]
       and uncopied[6].count(dj.NOTHING_TONIGHT) == 1 and not others[5] and not others[6],
       f"evening: a list whose model file is not on this computer cannot start: said and called when it is the night's only one ({uncopied[5]}; {others[5]})")

    # adb does not list the phone as the step begins: for a moment, for a while, all evening
    def unseen(minutes):
        return fails(0, android_state=lambda s: None if nb.clock.at < evening + datetime.timedelta(minutes=minutes) else "device")
    short, long, whole = unseen(30), unseen(90), unseen(24 * 60)
    looks = []

    def blinks(serial):
        # gone right behind the second look, before its files are read, back half an hour later
        looks.append(serial)
        nb.phone.readable = len(looks) != 2 and (nb.phone.readable or nb.clock.at >= evening + datetime.timedelta(minutes=30))
        return "device" if nb.phone.readable or len(looks) == 2 else None
    blink = fails(0, android_state=blinks)
    said_state = fails(0, android_state=lambda s: None if nb.clock.at < evening + datetime.timedelta(hours=2) else "offline")
    ok(len(said_state[5]) == 1 and said_state[6].count("Until 01:50") == 1, f"evening: adb's two words for a phone it does not have are one cause ({said_state[5]})")
    turns = []

    def flaps(serial):
        """There at one look, away at the next."""
        turns.append(serial)
        return "device" if len(turns) % 2 == 0 or len(turns) == 1 else None
    flap = fails(0, android_state=flaps, plan=[])
    ok(flap[4] <= evening.replace(hour=2) + datetime.timedelta(days=1) and len(turns) < 1000, f"evening: a phone that comes and goes at every look ends with the step ({flap[4]:%H:%M}, {len(turns)} looks)")
    ok(blink[:2] == (dj.EXIT_OK, [part, *A, *B, *X]) and not blink[5],
       f"evening: a phone that goes before its files are read has not all it needs: the step waits and asks again ({blink[0]}; {blink[1]}; {blink[5]})")
    ok(short[:2] == (dj.EXIT_OK, [part, *A, *B, *X]) and not short[5] and not short[6] and long[:2] == short[:2]
       and len(long[5]) == 1 and "adb does not list it as ready" in long[5][0] and long[6].count("Until 01:50") == 1,
       f"evening: a phone that adb does not list is waited for, a person is called at the second look ({short[1]}; {long[1]}; {long[5]})")
    ok(whole[:2] == (dj.EXIT_DEVICE, []) and len(whole[5]) == 1 and whole[4] >= evening.replace(hour=1, minute=50) + datetime.timedelta(days=1),
       f"evening: one that never comes ends the step with its window, one line and one call ({whole[0]}; {whole[5]}; {whole[4]:%H:%M})")
    code, sent, said = step(fresh(), dry=True, android_state=lambda s: None)
    ok(code == dj.EXIT_DEVICE and "nothing sent" in said and "looking again" not in said, "evening: a dry run waits for no phone")

    # --- a pending retake that launches one: the firing runs it first, so its build goes first of all
    nb.retake(evening, f"android litert-lm m/x1 short-chat backend=gpu engine-build={CPU} file=x1.litertlm")
    code, sent, said = step(fresh())
    r_none = (sent, "retake: not run tonight, nothing sent for it: side build not on the phone and not to be had here" in said,
              "expected tonight from 02:00: a, b, x;" in said)
    host(CPU, cpu)
    code, sent, said = step(fresh())
    nb.retake(evening)
    shutil.rmtree(os.path.join(bins, CPU))
    ok(r_none == ([part, *A, *B, *X], True, True) and sent == [f"engines/{CPU}.part", *X, part, *A, *B]
       and "expected tonight from 02:00: retake, a, b, x;" in said,
       f"side build: a pending retake gets the build it launches, first of the night's; one whose build cannot be had is "
       f"named and leaves the evening to the week's runs ({r_none}; {sent})")

    # --- one that is there with another library: never written over. A list with other rows gets their files and runs them
    lib = os.path.join(phone.dir, "engines", GPU, "libGpu.so")
    with open(lib, "wb") as fh:
        fh.write(b"another library")
    names(nb.b)
    for f in [f for f in phone.files if "_a1" in f]:
        del phone.files[f]
    code, sent, said = step(phone)
    row = f"litert-lm gpu m/a1 short-chat needs engines/{GPU}/litert_lm_advanced_main"
    ok(code == dj.EXIT_OK and sent == A[:1] and open(lib, "rb").read() == b"another library"
       and f"a: every copy on the phone; rows left out, side build not to be had tonight: {row}" in said,
       f"side build: one with a wrong library costs its own row, named with its tool, not the list ({sent}; {said[-500:]!r})")
    nb.stage(nb.a, nb.b, nb.x)
    night = evening.replace(hour=2) + datetime.timedelta(days=1)
    with mock.patch.object(rc, "load_pins", lambda serial=None: pins), mock.patch.object(rc, "ANDROID_BIN_DIR", bins):
        out, made = nb.sit(night, android_side_builds_missing=real_missing)
    ok(made == ["anchors", "a", "b", "x"] and f"rows left out, side build not on the phone: a ({row})" in str(out),
       f"side build: at night the list runs without that row, and the ledger's reason names it ({made}; {str(out)[:400]})")

    # a list of nothing but such rows is skipped, in the evening and at night
    with open(nb.a) as fh:
        both = fh.read()
    with open(nb.a, "w") as fh:
        fh.writelines(ln + "\n" for ln in both.splitlines() if "engine-build=" in ln)
    for f in [f for f in phone.files if "_b1" in f or "_a1" in f]:
        del phone.files[f]
    code, sent, said = step(phone)
    ok(code == dj.EXIT_OK and sent == B and open(lib, "rb").read() == b"another library"
       and "a: nothing sent for it: its side build on the phone" in said and "with lib libGpu.so unmatched" in said,
       f"side build: one with a wrong library is not written over, the log names the library, nothing goes for its list; "
       f"the other lists get theirs ({sent}; {said[-600:]!r})")
    ok("expected tonight from 02:00: a, b, x;" in said and "expected tonight from 02:00 now: b, x\n" in said,
       f"side build: a run that will be skipped for its build gives its hours to the next ones ({said[-600:]!r})")
    nb.stage(nb.a, nb.b, nb.x)
    with mock.patch.object(rc, "load_pins", lambda serial=None: pins), mock.patch.object(rc, "ANDROID_BIN_DIR", bins):
        out, made = nb.sit(night, android_side_builds_missing=real_missing)
        wrong = nb.said.getvalue()
        with open(lib, "wb") as fh:
            fh.write(gpu["libGpu.so"])
        _, made2 = nb.sit(night, android_side_builds_missing=real_missing)
    ok(made == ["anchors", "b", "x"] and "side build not on the phone (" in wrong and "libGpu.so unmatched" in wrong
       and made2 == ["anchors", "a", "b", "x"],
       f"side build: the start check reads the files too once the phone is held: the list whose build has a wrong library is "
       f"skipped, the others run; with the right library all run ({made}; {made2}; {str(out)[:200]})")

    # --- a folder laid before its rows began to start another tool: it gets the files it lacks, those that are there stay
    lacking = os.path.join(phone.dir, "engines", GPU, "litert_lm_advanced_main")
    marker = os.path.join(phone.dir, "markers", f"m.gpu.{GPU}.sidecache.cachebuilt")
    open(marker, "w").close()
    os.unlink(lacking)
    with open(lib, "wb") as fh:
        fh.write(b"another library")
    code, sent, said = step(phone)
    r_other = sent, os.path.exists(lacking), "did not go through" in said
    with open(lib, "wb") as fh:
        fh.write(gpu["libGpu.so"])
    os.utime(lib, (1e9, 1e9))
    code, sent, said = step(phone)
    ok(code == dj.EXIT_OK and sent == [part] and [n for n, _ in phone.pushed[-2:]][-1] == f"{part}/litert_lm_advanced_main"
       and phone.has(GPU) == gpu and os.access(lacking, os.X_OK) and os.path.getmtime(lib) == 1e9 and os.path.exists(marker)
       and os.listdir(os.path.join(phone.dir, "engines")).count(f"{GPU}.part") == 0 and "a: every copy on the phone" in said,
       f"side build: a folder without the tool gets that one file, by its pin; nothing in it is written over, its caches stay "
       f"known ({sent}; {said[-300:]!r})")
    ok(r_other == ([], False, True), f"side build: not when a pinned file in the folder has other bytes ({r_other})")
    with open(nb.a, "w") as fh:
        fh.write(both)

    # --- the free-space floor and the end of the sends count it
    nb.dev["free_floor_gib"] = 15       # 16.1 GB; a adds up to 8, so 24.5 GB free are enough without a build
    ends = {}
    for gb in (0.1, 2.0):
        with mock.patch.object(dj, "send_bytes", lambda c, gb=gb: int(gb * 1e9) if isinstance(c, dj.BuildCopy)
                               else os.path.getsize(c.local)):
            phone = fresh(25.0)
            _, sent, said = step(phone)
            ends[gb] = (sent[:1], "GB of side builds) would fall below the phone's floor" in said)
    phone = fresh(28.0)
    phone.put("m_old_old.litertlm", nb.blob("old", 3.0))
    with mock.patch.object(dj, "send_bytes", lambda c: int(2e9) if isinstance(c, dj.BuildCopy) else os.path.getsize(c.local)), \
            mock.patch.object(dj, "evening_spare", lambda *a: [{"m_old"}]):
        _, sent, said = step(phone)
    del nb.dev["free_floor_gib"]
    ok(ends == {0.1: ([part], False), 2.0: (B, True)},
       f"side build: the phone's floor counts it like a model file: on a phone too full for it its list gets nothing ({ends})")
    ok(sent[:3] == [part, *A] and phone.removed == ["m_old_old.litertlm"] and "a: room for it: 1 entries" in said,
       f"side build: copies of runs that are done make room for one, as for a model file ({sent}; {phone.removed}; "
       f"{said[-500:]!r})")

    late = evening.replace(hour=1, minute=40) + datetime.timedelta(days=1)
    with mock.patch.object(dj, "send_bytes", lambda c: int(1e6) if not isinstance(c, dj.BuildCopy) else int(600e9)):
        code, sent, said = step(fresh(1000.0), late)
    ok(code == dj.EXIT_OK and sent == [*B, *X] and "a: not sent ahead: its 3 files (~" in said,
       f"side build: one that would not be over by the end of the sends is not started, and nothing goes for its list ({sent})")

    # --- the cable, the end of the time, a byte that did not arrive: whole or not at all (the real child, a real adb command)
    build = rc.SideBuild("litert-lm", GPU, f"/data/local/tmp/llmbench/engines/{GPU}", os.path.join(bins, GPU))
    send = dj.Send(dj.Part("a.cells", 1.0, "a", dj.HALF), dj.BuildCopy(build.path, build.local, size, "", build), 0.1, 1.0,
                   None)
    registry = os.path.join(nb.base, "extra-pins.json")
    with open(registry, "w") as fh:
        json.dump({"litert-lm": {GPU: pins["litert-lm"][GPU]}}, fh)
    ends, reached = {}, 0
    for fault, seconds in (("3 gone", 60), ("3 wait", 3), ("3 byte", 60), ("", 60)):
        if fault == "3 wait":      # the time has to end while the third file is sent, and a busy computer needs longer to get there
            seconds = min(max(seconds, 2 * reached), 30)
        phone = BuildPhone(phones)
        phone.fault(fault)
        env = {"PATH": os.path.dirname(phone.script) + os.pathsep + os.environ["PATH"], "BENCH_ANDROID_BIN_DIR": bins,
               "BENCH_EXTRA_PINS": registry}
        with mock.patch.dict(os.environ, env), mock.patch.object(dj, "NO_SEND", None), \
                mock.patch.object(dj, "PhoneHold", lambda *a: mock.Mock()):
            t0 = time.time()
            done, text, _ = dj.send_one(None, {"serial": "S"}, send, D.now() + datetime.timedelta(seconds=seconds))
            took, left = time.time() - t0, os.listdir(os.path.join(phone.dir, "engines"))
            reached = took if fault == "3 gone" else reached
            phone.fault()
            again = dj.send_one(None, {"serial": "S"}, send, D.now() + datetime.timedelta(seconds=60))
        ends[fault] = (done, left, again[0], phone.has(GPU) == gpu, os.listdir(os.path.join(phone.dir, "engines")))
        ok(took < 45 and {"3 gone": "exit 1" in text, "3 wait": "was stopped" in text,
                          "3 byte": "push verification failed" in text, "": "SENT" in text}[fault],
           f"side build: a send with the fault {fault!r} says so ({took:.0f} s; {text[-160:]!r})")
    ok(ends == {"3 gone": (False, [f"{GPU}.part"], True, True, [GPU]), "3 wait": (False, [], True, True, [GPU]),
                "3 byte": (False, [], True, True, [GPU]), "": (True, [GPU], False, True, [GPU])},
       f"side build: the cable gone in the middle, the end of the time in the middle, a file that differs: no folder of its "
       f"name on the phone, and the next send puts it there whole; one that is there is never written over ({ends})")

    # --- where the bytes come from: the public archive, once for all phones; one whose files are not the pin's; the timing run
    host(GPU, {"libGpu.so": b"another build"})
    code, sent, said = step(fresh())
    ok(sent == [*A, *B, *X] and f"engines/{GPU}: " in said and "libGpu.so differs from android/engine-pins.json" in said
       and "a: rows left out tonight, the others run (" in said,
       f"side build: a copy on this host whose files are not the pin's is not sent, the log names the file ({sent})")
    shutil.rmtree(os.path.join(bins, GPU))
    tar, index = os.path.join(nb.base, "x.tar.gz"), os.path.join(nb.base, "index.json")
    top = f"litert-lm-{GPU}-android-arm64"

    def archive(files):
        listed = {**files, "SHA256SUMS": "".join(f"{sha(b)}  {n}\n" for n, b in files.items()).encode()}
        with tarfile.open(tar, "w:gz") as t:
            for name, data in listed.items():
                info = tarfile.TarInfo(f"{top}/{name}")
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        with open(tar, "rb") as fh:
            data = fh.read()
        with open(index, "w") as fh:
            json.dump({"schema": 1, "latest": {"android-arm64": {CPU: {"pregpu": {"tag": "t", "archives": [f"{top}.tar.gz"]}}}},
                       "releases": [{"tag": "t", "archives": [{"name": f"{top}.tar.gz", "bytes": len(data),
                                                               "sha256": sha(data)}]}]}, fh)
        return len(data)
    asked, timing = [], os.path.join(nb.base, "timing")

    def urlopen(url, timeout=None):
        asked.append((url, os.path.exists(timing) and open(timing).read()))
        return open(tar, "rb")
    public = [mock.patch.object(pin_bump, "urlopen", urlopen), mock.patch.object(side_build_fetch, "INDEX", Path(index)),
              mock.patch.object(dj.adb_throttle.TimingRun, "POLL_S", 0.0)]
    clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
    clock.sleep = lambda s: open(timing, "w").close()       # the timing run ends while the fetch waits
    with contextlib.ExitStack() as stack:
        for p in public:
            stack.enter_context(p)
        packed = archive(gpu)
        code, sent, said = step(fresh(), dry=True)
        d_public = (sent, len(asked), f"would send engines/{GPU} ({packed / 1e9:.2f} GB, " in said,
                    f"to be fetched: {top}.tar.gz, its packed size" in said, os.path.exists(os.path.join(bins, GPU)))
        archive({**gpu, "libGpu.so": b"another release"})
        code, sent, said = step(fresh())
        bad = (sent, "libGpu.so differs from android/engine-pins.json" in said, os.listdir(bins))
        asked.clear()
        archive(gpu)
        with open(timing, "w") as fh:
            fh.write("a timing run\n")
        phone = fresh()
        code, sent, said = step(phone, time=clock, timing_run_file=lambda: timing)
        got = (sent, phone.has(GPU) == gpu, [u.rsplit("/", 1)[1] for u, _ in asked], [t for _, t in asked])
        phone = fresh()
        code, sent, said = step(phone)
        second = (sent[:1], phone.has(GPU) == gpu, len(asked))
        # a timing run that begins during the download: nothing is unpacked or hashed until it is over
        shutil.rmtree(os.path.join(bins, GPU))
        during = []

        def begins(url, timeout=None):
            with open(timing, "w") as fh:
                fh.write("a timing run\n")
            return open(tar, "rb")

        def ends(s):
            during.append(sorted(os.path.basename(p) for p in glob.glob(os.path.join(bins, ".fetch-*", "*"))))
            open(timing, "w").close()
        clock.sleep = ends
        with mock.patch.object(pin_bump, "urlopen", begins):
            code, sent, said = step(fresh(), time=clock, timing_run_file=lambda: timing)
        late = (sent, during, f"the fetch of {top}.tar.gz waits, a timing run uses this computer" in said)
    ok(d_public == ([], 0, True, True, False),
       f"side build: a dry run of one that is only in a public archive names the archive and its size, and fetches nothing "
       f"({d_public})")
    ok(bad == ([*A, *B, *X], True, [".fetch.lock"]),
       f"side build: an archive whose files are not the pin's is neither kept nor sent; the other rows get their files ({bad})")
    ok(got == ([part, *A, *B, *X], True, [f"{top}.tar.gz"], [""]) and second == ([part], True, 1),
       f"side build: one that is not on this host comes from its public archive, once for every phone, after a timing run on "
       f"this computer ({got}; {second})")
    ok(late == ([part, *A, *B, *X], [[f"{top}.tar.gz"]], True),
       f"side build: a timing run that begins during the download: the archive waits as it is, then the build is unpacked, "
       f"checked and sent ({late})")

    # --- a build with its own fetch script, one with no public archive, one without a pin; the layout is the runner's
    script = os.path.join(nb.base, "fetch.sh")
    with open(script, "w") as fh:
        fh.write("[ \"$LLAMA_TAG $LLAMA_FLAVOR\" = 'b9999 snapdragon' ] || exit 3\nd=$BENCH_BIN_ROOT/llama-b9999-snapdragon\n"
                 "mkdir -p $d/bin $d/lib; echo pin > $LLAMA_PINS_FILE; echo x > $d/LICENSE\n"
                 + "".join(f"printf '%s' '{b.decode()}' > $d/{n}\n" for n, b in snap.items()))
    names(nb.a, ("litert-lm", "gpu", "main-0123abc"))
    names(nb.b, ("litert-lm", "gpu", "v9.9.8"))
    names(nb.x, ("llama.cpp", "gpu", SNAP))
    pin("main-0123abc", files_of("main-0123abc"))
    phone = fresh()
    with mock.patch.object(side_build_fetch, "INDEX", Path(index)), mock.patch.object(side_build_fetch, "LLAMA_FETCH",
                                                                                     Path(script)):
        code, sent, said = step(phone)
    ok(code == dj.EXIT_OK and sent == [*A, *B, f"engines/{SNAP}.part", *X] and phone.has(SNAP) == snap
       and "a: rows left out tonight, the others run (litert-lm gpu m/a1 short-chat needs engines/main-0123abc/"
       "litert_lm_advanced_main): side build not on the phone and not to be had here: engines/main-0123abc: "
       in said and "it has no public archive (by hand: android/README.md, 'Side builds')" in said
       and "engines/v9.9.8: android/engine-pins.json has no entry for it" in said,
       f"side build: a llama.cpp release comes by its fetch script into bin/ and lib/, a library the pin does not list too; "
       f"one with no public archive and one with no pin are named with the step by hand and the rows they cost "
       f"({sent}; {sorted(phone.has(SNAP))}; {said[-700:]!r})")
    no_server = {k: v for k, v in pins["llama.cpp"][SNAP].items() if k != "llama_server_sha256"}
    with mock.patch.dict(pins["llama.cpp"], {SNAP: no_server}):
        code, sent, said = step(fresh())
    ok(sent == [*A, *B, *X] and f"engines/{SNAP}: android/engine-pins.json names no llama-server of it" in said,
       f"side build: one whose pin does not name the tool a row starts is not sent, the row is named ({sent}; {said[-300:]!r})")
    flat = rc.SideBuild("llama.cpp", SNAP, "/p", os.path.join(nb.base, "flat"))
    for name, data in snap.items():
        os.makedirs(flat.local, exist_ok=True)
        with open(os.path.join(flat.local, os.path.basename(name)), "wb") as fh:
            fh.write(data)
    et = rc.side_build("/data/local/tmp/llmbench/executorch-v1.5.1-vulkan/llama_main")
    real_pins = rc.load_pins()
    ok(sorted(c.path for c in rc.side_build_files(flat, pins)) == sorted("/p/" + n for n in snap)
       and rc.side_build_problem(flat, pins) is None
       and rc.side_build_pins(et, real_pins) == {"llama_main": real_pins["executorch"]["v1.5.1"]["llama_main_vulkan_sha256"]}
       and "dsp/libQnnHtpV81Skel.so" in rc.side_build_pins(rc.side_build(
           "/data/local/tmp/llmbench/engines/main-20260821-selfbuilt/litert_lm_advanced_main"), real_pins),
       "side build: a llama.cpp release in one flat folder gets the runner's bin/ and lib/; an ExecuTorch build has its "
       "backend's runners; a library's own folder in the pin is kept")
    ort = rc.ORTGENAI_DIR
    tool, build = f"{ort}/ortgenai_run", rc.side_build(f"{ort}/ortgenai_run")
    pin = real_pins["android_pins"]["onnxruntime-genai"]
    want = rc.side_build_pins(build, real_pins)
    said_of = {}
    for name, changed in (("the pinned files", {}), ("another library", {"libonnxruntime.so": "0" * 64}),
                          ("another tool", {"ortgenai_run": "0" * 64})):
        there = {f"{ort}/{n}": s for n, s in {**want, **changed}.items()}
        with mock.patch.object(rc, "adb", lambda a, serial=None: "".join(
                f"{there[p]}  {p}\n" for p in a[-1].split() if p in there)):
            said_of[name] = rc.side_build_witness(tool, "NB")
    ok(build[:3] == ("onnxruntime-genai", pin, ort) and rc.side_build(f"{ort}/model_benchmark") == build
       and {"ortgenai_run", "model_benchmark", "libonnxruntime-genai.so"} <= set(want) and said_of["the pinned files"] is None
       and all(said_of[n] and said_of[n].startswith("unknown") for n in ("another library", "another tool")),
       f"side build: ONNX Runtime GenAI's folder is the pinned release's, its tools and libraries read by sha256 ({build[:3]}; {said_of})")
    programs_that_changed(nb, dj, bins, phones)


def filled(nb, dj, bins, phones, pins, row, there):
    """The evening for a phone that holds the files `there` ({path under the phone's folder: bytes}) and a list with this row,
    whose folder this host has as pinned -> (what the job says of the row's tool before, the BuildCopies, what it says after they
    were sent, {path: bytes} on the phone after)."""
    rc, phone = dj.phone_runner(), BuildPhone(phones)
    nb.phone = phone
    for name, data in there.items():
        os.makedirs(os.path.dirname(os.path.join(phone.dir, name)), exist_ok=True)
        with open(os.path.join(phone.dir, name), "wb") as fh:
            fh.write(data)
    cells = os.path.join(nb.base, "programs.cells")
    with open(cells, "w") as fh:
        fh.write(row + "\n")
    with mock.patch.object(rc, "load_pins", lambda serial=None: pins), mock.patch.object(rc, "ANDROID_BIN_DIR", bins), \
            mock.patch.object(rc, "adb", phone.adb), mock.patch.object(dj, "sh", phone.sh), contextlib.redirect_stdout(io.StringIO()):
        def said(mine):
            return dj.android_side_builds_missing("NB", [cells], mine=mine).get(cells, {})
        before = said(True)
        builds = dj.NightBuilds(False, datetime.datetime(2099, 1, 2))
        device = SimpleNamespace(builds=lambda f: said(False), mine=False, dev=None)
        wrong, _ = builds.lost(device, cells)
        copies, _ = builds.lacks(device, cells)
        for copy in copies:
            if copy.local:
                rc.push_side_build(copy.build, "NB")
        after = said(True)
    on = {os.path.relpath(os.path.join(d, f), phone.dir): open(os.path.join(d, f), "rb").read()
          for d, _, names in os.walk(phone.dir) for f in names}
    return before, [c[:2] + (c.said,) for c in copies], {**wrong, **after}, on


def programs_that_changed(nb, dj, bins, phones):
    """A phone that holds the folder from before its rows began to start another program: the evening gives it what it lacks and
    the row runs; the files that are there stay for the records that name them."""
    rc, sha = dj.phone_runner(), lambda b: hashlib.sha256(b).hexdigest()
    real = rc.load_pins()

    def host(folder, files):
        for name, data in files.items():
            os.makedirs(os.path.join(bins, folder), exist_ok=True)
            with open(os.path.join(bins, folder, name), "wb") as fh:
                fh.write(data)
    # ONNX Runtime GenAI: the program changed, so its folder has a new name
    label = real["android_pins"]["onnxruntime-genai"]
    libs = {n: f"ort {n}".encode() for n in rc.ORTGENAI_LIBS}
    new = {**libs, "ortgenai_run": b"knows --passes", "model_benchmark": b"the maker's"}
    old = {f"ortgenai/{n}": b for n, b in {**new, "ortgenai_run": b"one pass"}.items()}
    pins = {"android_pins": real["android_pins"], "onnxruntime-genai": {label: {
        "so_files": {n: sha(b) for n, b in libs.items()}, **{f"{n}_sha256": sha(new[n]) for n in ("ortgenai_run", "model_benchmark")}}}}
    host(rc.ORTGENAI_FOLDER, new)
    row = "android onnxruntime-genai onnx-community/Qwen3-0.6B-ONNX {} backend=cpu file=x"
    for task in ("short-chat", "native-benchmark-1024x256"):
        before, copies, after, on = filled(nb, dj, bins, phones, pins, row.format(task), old)
        ok(list(before.values()) == [""] and [c[0] for c in copies] == [rc.ORTGENAI_DIR] and after == {}
           and on == {**old, **{f"{rc.ORTGENAI_FOLDER}/{n}": b for n, b in new.items()}},
           f"programs: a phone with ONNX Runtime GenAI's folder of before gets the new one whole and its {task} row runs; the old "
           f"folder stays as it is ({before}; {copies}; {after}; {sorted(on)})")
    # ExecuTorch: its rows start two programs more, which the folder of before lacks
    tag = rc.EXECUTORCH_TAG
    makers = {n: f"et {n}".encode() for n in ("llama_main", "gemma4_e2e_runner", "et_native_bench")}
    ours = {n: f"et {n}".encode() for n in rc.parsers.EXECUTORCH_PASS_PROGRAMS.values()}
    warm = "native-benchmark-1024x256 regime=warm"
    folder = f"executorch-{tag}"
    pins = {"android_pins": real["android_pins"], "executorch": {tag: {f"{n}_sha256": sha(b) for n, b in {**makers, **ours}.items()}}}
    host(folder, {**makers, **ours})
    for model, task in (("Qwen3-0.6B", "short-chat"), ("gemma-4-E2B-it", "short-chat"), ("Qwen3-0.6B", warm)):
        there = {f"{folder}/{n}": b for n, b in makers.items()}
        before, copies, after, on = filled(nb, dj, bins, phones, pins, f"android executorch own-export/{model}-ET1.5.1-x {task} "
                                           f"backend=xnnpack local=1 file={model}-ET1.5.1-x.pte recipe=x", there)
        ok(list(before.values()) == [dj.NO_TOOL_THERE] and [c[0] for c in copies] == [f"/data/local/tmp/llmbench/{folder}"]
           and after == {} and on == {**there, **{f"{folder}/{n}": b for n, b in ours.items()}},
           f"programs: a phone whose ExecuTorch folder lacks the programs that make two passes gets them, the others stay, and the "
           f"{task} row of {model} runs ({before}; {copies}; {after}; {sorted(on)})")
    # The host got this release before the warm program was added to the pin.
    import side_build_fetch
    rows = "\n".join(f"android executorch own-export/Qwen3-0.6B-ET1.5.1-x {task} backend=xnnpack local=1 "
                     "file=Qwen3-0.6B-ET1.5.1-x.pte recipe=x" for task in ("short-chat", warm))
    missing = "et_native_warm"
    tool = f"{rc.DEV_DIR}/{folder}/{missing}"
    local = Path(bins, folder)
    (local / missing).unlink()
    kept = (local / "et_llama_passes").stat().st_ino

    def archive(path, pause):
        if not contents:
            raise OSError("offline")
        for name, data in contents.items():
            (path / name).write_bytes(data)
        return path

    source = side_build_fetch.Source("test", 1, archive)
    with mock.patch.object(side_build_fetch, "source", return_value=source):
        for contents in ({}, {missing: b"other bytes"}, {**makers, **ours}):
            _, copies, lost, sent = filled(nb, dj, bins, phones, pins, rows, {})
            good = contents.get(missing) == ours[missing]
            ok(set(lost) == (set() if good else {tool}) and f"{folder}/et_llama_passes" in sent
               and sent.get(f"{folder}/{missing}") == (ours[missing] if good else None)
               and (local / missing).exists() == good and (local / "et_llama_passes").stat().st_ino == kept,
               f"programs: only the warm row waits for its program until its bytes match ({copies}, {lost})")
        host(folder, {missing: b"changed"})
        _, copies, lost, sent = filled(nb, dj, bins, phones, pins, rows, {})
        ok(not sent and len(lost) == 2 and (local / missing).read_bytes() == b"changed",
           "programs: a changed program still stops the build and stays in place")
    cells = Path(nb.base, "two-tools.cells")
    plain = "android llama.cpp m/a {} backend=cpu file=a.gguf"
    cells.write_text("".join(plain.format(task) + more + "\n" for task in ("short-chat", "native-benchmark-1024x256")
                             for more in ("", " engine-build=b9999 beside=b9999")))
    missing = {str(cells): {f"{rc.ENGINES_DIR}/b9999/bin/llama-bench": dj.NO_TOOL_THERE}}
    ok(dj.builds_apart(missing, {}) == (missing, {}),
       "programs: a missing llama-bench leaves the same release's chat row in the run")
    path, = missing
    tool, = missing[path]
    build = rc.side_build(tool)
    now = datetime.datetime.now()
    model = SimpleNamespace(path="a.gguf", local=path)
    part = dj.Part(path, 1.0, "a", dj.HALF)
    phone = SimpleNamespace(dev={}, mine=True, free=1, builds=missing.get, lacks=lambda f: [(model, "")])
    def next_send(seconds, room):
        end = now + datetime.timedelta(seconds=seconds)
        phone.free, phone.sizes = room, {}
        builds = dj.NightBuilds(False, end)
        copy = dj.BuildCopy(build.path, build.local, 90_000_000, "available", build)
        builds.pins = {"llama.cpp": {"b9999": {"llama_bench_sha256": "abc", "llama_server_sha256": "xyz"}}}
        builds.copies[build.path] = copy
        with mock.patch.multiple(dj, send_pace=lambda key: 1e6, send_bytes=lambda c: 20_000_000 if c is model else c.bytes,
                                 part_takes=lambda *a: (0, 0.02, ""), builds_that_go=lambda *a: set(), models_of=lambda *a: set()):
            send = dj.evening_next({"anchors": path, "cells": path}, "NB", {}, [(part, 1)], None, builds, phone, now, end, now=now)[0]
        ok(send and send.copy is model, f"programs: the pinned model goes first with {seconds} seconds and {room} GB left")
        return builds, copy

    next_send(100, 1)
    next_send(200, 0.05)
    for _ in range(2):
        builds, copy = next_send(200, 1)
        builds.copies[build.path] = copy._replace(missing={tool}, said="no benchmark program")
        ok(not builds.lacks(phone, path)[0] and not builds.lacks(phone, path)[0]
           and builds.said([part]).count("no benchmark program") == 1,
           "programs: a second look still sends nothing for a program that neither side has")
    chat = str(Path(nb.base, "only-chat.cells"))
    Path(chat).write_text("".join(plain.format("short-chat") + more + "\n" for more in ("", " engine-build=b9999 beside=b9999")))
    missing[chat] = {tool.replace("llama-bench", "llama-server"): ""}
    ok(len(builds.lacks(phone, chat)[0]) == 1, "programs: another list needs the program this host does have")
    builds, copy = next_send(200, 1)
    ort = rc.ORTGENAI_DIR + "/ortgenai_run"
    with mock.patch.dict(missing[path], {ort: ""}):
        candidates = builds.beside_copies(phone, path, {dj.tool_build(tool): dj.NO_TOOL_THERE}, ())
        ok([c.path for c in candidates] == [build.path], "programs: a missing ONNX tool belongs to a different folder")
    del builds.pins["llama.cpp"]["b9999"]["llama_bench_sha256"]
    ok(not builds.lacks(phone, path)[0], "programs: an unlisted tool cannot be sent")
    # what a run cut short may leave on the phone: every program the rows start, by its name or the 15 characters the kernel keeps
    names = {*map(os.path.basename, rc.KEY_BY_BIN), *makers, *ours}
    unseen = sorted(n for n in names if not (dj.ENGINES_RE.search(n) and dj.ENGINES_RE.search(n[:15])))
    ok(not unseen and not dj.ENGINES_RE.search("sh"),
       f"programs: the job and the guard of the new releases know every engine on the phone by its name (not known: {unseen})")


def hold_cases(tmp, dj):
    """Who has the phone while something runs on it (§13): one owner, the job; a write into a hold never touches one another
    lane has taken; what runs on the phone is in the hold before it starts and is over, whatever process groups it opened,
    before the phone goes back; a send ends when the no-send window opens, here and in the proxy."""
    print("--- the phone's hold under a run, and the end of a send")
    import phone_line
    base = os.path.join(tmp, "hold-cases")
    os.makedirs(base)
    me = os.getpid()
    path = os.path.join(base, ".device_hold")
    cli = os.path.join(base, "hold_cli.py")
    with open(cli, "w") as fh:
        fh.write(FAKE_HOLD_CLI)

    def hold_file(pid, script="x"):
        with open(path, "w") as fh:
            json.dump({"pid": pid, "script": script, "device": "x", "started": "x"}, fh)

    # --- the estimate's write meets a hold taken by another lane between its read and its write (#2)
    hold_file(me)
    real_loads = json.loads

    def taken_meanwhile(text, *a, **k):
        data = real_loads(text, *a, **k)
        os.unlink(path)
        hold_file(1, "another lane")
        return data
    with mock.patch.object(json, "loads", side_effect=taken_meanwhile):
        wrote = dj.hold_eta.note_hold(path, me, {"expected_release": "2099-01-01 08:00"})
    now_there = json.load(open(path))
    ok(wrote is False and now_there["pid"] == 1 and "expected_release" not in now_there,
       f"hold: the release estimate never writes over a hold another lane took meanwhile ({wrote}; {now_there})")

    # --- the groups of a run in the hold, a nested one too (gtimeout opens one), and all of them over at its end (#1, #14)
    nested = os.path.join(base, "nested.pid")
    # what `gtimeout ... bench` is: a leader, and under it a process that opened a group of its own
    run_cmd = ["sh", "-c", f"{sys.executable} -c 'import os, time; os.setpgid(0, 0); "
               f"open(\"{nested}\", \"w\").write(str(os.getpid())); time.sleep(60)' & wait"]
    hold_file(me)
    seen, dropped = [], []

    class Watch:
        def update(self):
            seen.append(json.load(open(path)).get("job") or {})

    class Pipe:
        def drop_connections(self):
            dropped.append(os.path.exists(path))
            return 0
    h = dj.PhoneHold(cli, path, [path])
    t0 = time.time()
    with mock.patch.object(dj, "WATCH_POLL_S", 0.2), mock.patch.object(dj, "_PC_PROXY", {"x": Pipe()}):
        code = dj.run_on_phone(h, run_cmd, watch=Watch(), timeout=start_s(3))
    took = time.time() - t0
    group = int(open(nested).read())
    ok(code == 124 and took < 50 and seen and group in seen[-1].get("groups", []) and len(seen[-1]["groups"]) >= 3
       and seen[-1]["ancestors"][0][0] == me and not phone_line.pid_alive(group) and dropped == [True]
       and os.path.exists(path),
       f"hold: a run's process groups are in the hold while it runs, one it opens itself too; at its time up all of it "
       f"is over, its adb connections with it, and only then can the phone go back ({code}, {took:.1f} s; {seen[-1:]}; "
       f"{group})")
    flag = os.path.join(base, "started")
    run = phone_line.Run(["touch", flag])
    run.close_gate()
    rc = run.p.wait(timeout=10)
    ok(rc == 125 and not os.path.exists(flag), "hold: a run whose job died before the hold named it never starts")

    # --- a hold that is no longer this sitting's: what runs is stopped, the other lane's hold stays (#4, #2)
    class Taken:
        def update(self):
            os.unlink(path)
            hold_file(1, "another lane")
    with mock.patch.object(dj, "WATCH_POLL_S", 0.2), contextlib.redirect_stdout(io.StringIO()):
        try:
            dj.run_on_phone(h, run_cmd, watch=Taken(), timeout=30)
            end = "ran on"
        except dj.HoldLost as e:
            end = str(e)
        h.release()
        h.release()
    ok("no longer names this sitting" in end and not phone_line.pid_alive(int(open(nested).read()))
       and json.load(open(path))["pid"] == 1,
       f"hold: a hold taken away under a run stops the run, and the release leaves the other lane's hold ({end[:90]})")

    # --- a write into a hold that names another lane from the start
    before = open(path).read()
    wrote = [phone_line.update_hold(path, pid, {"job": {"pid": pid}}) for pid in (me, str(me))]
    ok(wrote == [False, False] and open(path).read() == before,
       f"hold: nothing is written into a hold that names another process ({wrote}; {open(path).read()!r})")

    # --- a run cut short leaves its engine on the phone: ended before the phone goes back, never on another lane's phone
    class Engine:
        """`adb` of a phone on which an engine runs until the signal `ends` ("" by itself, None never)."""
        def __init__(self, ends):
            self.ends, self.told, self.asked, self.gone = ends, [], 0, False

        def sh(self, cmd, timeout=60, **k):
            if cmd[-1] == "ps -A":
                self.asked += 1
                self.gone = self.gone or (self.ends == "" and self.asked > 1)
                return 0, "USER PID PPID VSZ RSS WCHAN ADDR S NAME\nshell 77 1 0 0 0 0 S sh\n" + (
                    "" if self.gone else "shell 4242 1 0 0 0 0 R litert_lm_main\n")
            if cmd[-1].startswith("kill "):
                self.told.append((cmd[-1], os.path.exists(path)))
                self.gone = cmd[-1].split()[1] == "-" + str(self.ends)
            return 0, ""
    env, ends = dict(os.environ, BENCH_ANDROID_SERIAL="S"), {}
    for what, stop, cmd in (("ok", "TERM", ["true"]), ("by itself", "", ["false"]), ("TERM", "TERM", ["false"]),
                            ("KILL", "KILL", run_cmd), ("lost", "TERM", run_cmd)):
        hold_file(me)
        h, phone = dj.PhoneHold(cli, path, [path]), Engine(stop)
        with mock.patch.object(dj, "WATCH_POLL_S", 0.2), mock.patch.object(dj, "sh", phone.sh), \
                mock.patch.object(dj, "ENGINE_END_S", 30 if stop == "" else 0.6), contextlib.redirect_stdout(io.StringIO()):
            try:
                dj.run_on_phone(h, cmd, env, watch=Taken() if what == "lost" else None, timeout=1.5)
            except dj.HoldLost:
                pass
        ends[what] = (phone.asked > 0, [c.split()[1] for c, _ in phone.told], all(held for _, held in phone.told), phone.gone)
        os.unlink(path)
    ok(ends == {"ok": (False, [], True, False), "by itself": (True, [], True, True), "TERM": (True, ["-TERM"], True, True),
                "KILL": (True, ["-TERM", "-KILL"], True, True), "lost": (False, [], True, False)},
       f"hold: after a run that was cut short its engine on the phone is waited for, then ended, before the phone goes back; "
       f"not after a run that ended well, and not on a phone another lane has taken ({ends})")

    # --- the keeper dies between the hold it took and its word: the job gives the phone back
    dead = os.path.join(base, "dead_keeper.py")
    with open(dead, "w") as fh:
        fh.write("import json, sys\nme = int(sys.argv[sys.argv.index('--job') + 1])\n"
                 "json.dump({'pid': me, 'script': 'x'}, open(sys.argv[2], 'w'))\nsys.exit(9)\n")
    open(os.path.join(base, "queue_cli.py"), "w").close()
    with mock.patch.object(dj, "LINE_KEEPER", dead), \
            contextlib.redirect_stdout(io.StringIO()) as said:
        try:
            dj.line_join({"hold_cli": cli}, {"platform": "android", "serial": "S", "hold": path},
                         datetime.datetime.now() + datetime.timedelta(minutes=5), 10, "a test")
            end = "taken"
        except dj.Busy as e:
            end = str(e)
    ok("the keeper ended without the hold (exit 9)" in end and not os.path.exists(path),
       f"hold: a keeper that died with the phone taken in the job's name costs nobody the phone ({end}; "
       f"{os.path.exists(path)}; {said.getvalue()[-200:]!r})")

    # --- an error or a signal while the names of the phone are taken or given back: every name taken goes back (#4)
    sib = path + ".sibling"
    dev = {"platform": "android", "serial": "S", "hold": path, "hold_also_check": [sib]}
    sched = {"hold_cli": cli, "devices": {"x": dev}}
    real_sh, real_record = dj.sh, dj.PhoneHold.record

    def sh_then(raise_at, error):
        """the hold tool, with `error` right after the call whose words `raise_at` names is done"""
        def run(cmd, *a, **k):
            out = real_sh(cmd, *a, **k)
            if cmd[2:4] == raise_at:
                raise error
            return out
        return run

    def record_then(hold):
        real_record(hold)
        if len(hold.names) == 2:
            raise OSError("the disk is full")
    ends = {}
    for p in (path, sib):
        if os.path.exists(p):
            os.unlink(p)
    for what, patch in (("a stop between the tool's write and the job", {"sh": sh_then(["acquire", sib], KeyboardInterrupt())}),
                        ("an error after the second name", {"PhoneHold.record": record_then}),
                        ("an error giving the second name back", {"sh": sh_then(["release", sib], OSError("no process")),
                                                                  "give": True})):
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()):
            stack.enter_context(mock.patch.object(dj, "line_waiting", lambda d: ""))
            stack.enter_context(mock.patch.object(dj, "check_holds", lambda *a, **k: None))
            if "sh" in patch:
                stack.enter_context(mock.patch.object(dj, "sh", patch["sh"]))
            if "PhoneHold.record" in patch:
                stack.enter_context(mock.patch.object(dj.PhoneHold, "record", record_then))
            try:
                both = dj.hold_acquire(sched, dev)
                held = [os.path.exists(p) for p in (path, sib)]
                dj.hold_release(both)
                end = "?"
            except (KeyboardInterrupt, OSError) as e:
                end = type(e).__name__
        ends[what] = (end, held == [True, True] if patch.get("give") else None, os.path.exists(path), os.path.exists(sib))
    ok(list(ends.values()) == [("KeyboardInterrupt", None, False, False), ("OSError", None, False, False),
                               ("OSError", True, False, False)],
       f"hold: every name of the phone that was taken goes back, whatever stops the taking or the giving ({ends})")

    # --- a send is over when the no-send window opens (#13)
    rc = dj.phone_runner()
    D = datetime.datetime
    with mock.patch.dict(os.environ, {"BENCH_NO_SEND_WINDOW": "02:00-07:00"}):
        os.environ.pop("BENCH_SEND_BY", None)
        by = [rc.send_until(D(2099, 1, 1, 22, 0))[0], rc.send_until(D(2099, 1, 2, 1, 59))[0]]
        os.environ["BENCH_SEND_BY"] = str(D(2099, 1, 2, 1, 50).timestamp())
        by.append(rc.send_until(D(2099, 1, 1, 22, 0))[0])
    ok(by == [D(2099, 1, 2, 2, 0).timestamp()] * 2 + [D(2099, 1, 2, 1, 50).timestamp()],
       "no-send: a push has to be over by the window's next start, or by the end of the evening step when that is earlier")
    bin_dir, log_ = os.path.join(base, "bin"), os.path.join(base, "adb.log")
    os.makedirs(bin_dir)
    local = os.path.join(base, "m.litertlm")
    with open(local, "wb") as fh:
        fh.write(b"model")
    sha = hashlib.sha256(b"model").hexdigest()

    def fake_adb(push, late=0):
        with open(os.path.join(bin_dir, "adb"), "w") as fh:
            fh.write(f"#!/bin/sh\necho \"$*\" >> {log_}\ncase \"$*\" in\n*' push '*) {push};;\n"
                     f"*sha256sum*) echo '{sha}  x';;\n*'stat -c'*) sleep {late}; [ -f {base}/there ] && echo '5 1';;\nesac\nexit 0\n")
        os.chmod(os.path.join(bin_dir, "adb"), 0o755)
        open(log_, "w").close()
    fake_adb("exec sleep 60")
    where = {"PATH": bin_dir + os.pathsep + os.environ["PATH"], "BENCH_SEND_BY": str(time.time() + start_s(1.5))}
    t0 = time.time()
    with mock.patch.dict(os.environ, where):
        try:
            rc.push_by(local, "/data/local/tmp/llmbench/models/m.litertlm", "S", 1800)
            end = "pushed"
        except SystemExit as e:
            end = str(e)
    took = time.time() - t0
    said = open(log_).read().splitlines()
    ok("was stopped" in end and took < 50 and sum(" push " in ln for ln in said) == 1
       and any(ln.endswith("shell rm -f /data/local/tmp/llmbench/models/m.litertlm") for ln in said),
       f"no-send: a push still running then is stopped, not tried again, and its part of the file leaves the phone "
       f"({took:.1f} s; {end[:80]})")
    phone = FakePhone()
    windows = iter([None])      # open when the stage before the push (this host's measurement window) is over
    with mock.patch.object(rc, "adb", phone.adb), mock.patch.object(rc, "no_send_window",
                                                                    lambda now=None: next(windows, "02:00-07:00")), \
            contextlib.redirect_stderr(io.StringIO()):
        try:
            rc.push_verified(local, FakePhone.MODELS + "m.litertlm", "S")
            end = "pushed"
        except SystemExit as e:
            end = str(e)
    ok(end.startswith("no-send window 02:00-07:00: m.litertlm is not on the phone") and phone.pushed == [],
       f"no-send: the window that opens while a push waits for its turn on this host stops it before it starts "
       f"({end[:80]})")

    # --- the evening's child: the file it is given, to the path it is given, over by its end (#16, #14)
    hold_file(me)
    h = dj.PhoneHold(cli, path, [path])
    copy = rc.Copy(FakePhone.MODELS + "m.litertlm", "m.litertlm", local, sha)
    send = dj.Send(dj.Part("a.cells", 1.0, "a", dj.HALF), copy, 0.1, 1.0, None)

    def evening(push, seconds, late=0):
        """(sent, the words, the seconds it took, the pushes begun) of a send that is to be over in `seconds`."""
        fake_adb(push, late)
        if os.path.exists(f"{base}/there"):
            os.unlink(f"{base}/there")
        with mock.patch.dict(os.environ, where), mock.patch.object(dj, "NO_SEND", None):
            t0 = time.time()
            return (*dj.send_one(h, {"serial": "S"}, send, D.now() + datetime.timedelta(seconds=seconds))[:2],
                    time.time() - t0, sum(ln.endswith(f"push {local} {copy.path}") for ln in open(log_).read().splitlines()))
    ends = [evening(f"touch {base}/there", 120)]
    # the time can be up before the push begins (a busy host, a phone that answers late): nothing went then, and the words say
    # so. The push that is to be stopped gets twice the time until it has begun
    late = evening("exec sleep 300", 2, late=4)
    for seconds in (2, 4, 8, 16, 32, 64, 128):
        ends[1:] = [evening("exec sleep 300", seconds)]
        if ends[1][3]:
            break
    h.release()
    ok(late[0] is False and late[3] == 0 and late[1].endswith("; not sent") and "was stopped" not in late[1],
       f"evening: a send whose time is up before its push begins says that nothing was sent ({late})")
    ok(ends[0][0] is True and ends[0][3] == 1 and ends[1][0] is False and "was stopped" in ends[1][1] and ends[1][2] < 250
       and not os.path.exists(path),
       f"evening: a send of the very file, by the runner's own check; one that is not over at the end is stopped and says "
       f"so ({ends})")

    # --- the proxy: an error or a cancel ends both ways, a normal end of input only its own (#14; night_cases: the rest)
    import socket
    import struct
    import adb_throttle
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    got, kept, over = [], [], []

    def target():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            kept.append(c)      # it never closes its side by itself

            def take(c=c):
                try:
                    while True:
                        b = c.recv(65536)
                        if not b:
                            return
                        got.append(len(b))
                except OSError:
                    pass
                finally:
                    over.append(c)
            threading.Thread(target=take, daemon=True).start()
    accepting = threading.Thread(target=target, daemon=True)
    accepting.start()

    def connect(proxy, n):
        c = socket.create_connection(adb_throttle.parse_socket(proxy.socket))
        c.sendall(b"x" * n)
        return c

    def until(cond, s=30):
        end = time.time() + s
        while time.time() < end and not cond():
            time.sleep(0.02)
        return bool(cond())
    where = f"tcp:127.0.0.1:{srv.getsockname()[1]}"
    free = adb_throttle.Proxy(where, None)
    c = connect(free, 10)
    p_there = until(lambda: sum(got) == 10)
    c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    c.close()       # a reset: the client was killed with data on its way
    p_error = p_there and until(lambda: not free.open and len(over) == 1)
    slow = adb_throttle.Proxy(where, adb_throttle.Bucket(os.path.join(base, "bucket"), 3e4, burst=adb_throttle.CHUNK))
    got.clear()
    c = connect(slow, 4 * adb_throttle.CHUNK)
    # something came, and the next chunk waits: its turn in the bucket comes 2 s later
    p_waits = until(lambda: got and any(k.up > slow.sent for k in list(slow.open)))
    n = slow.drop_connections()
    c.close()
    p_over = until(lambda: len(over) == 2)      # the far side has read all that ever comes
    ok(p_error and p_waits and n == 1 and p_over and 0 < sum(got) <= adb_throttle.CHUNK and not slow.open,
       f"proxy: a client that is gone by an error ends the connection both ways; one ended here sends nothing more, not "
       f"the chunk that waited for the bucket ({p_error}; {p_waits}; {n}; {p_over}; {sum(got)} bytes)")
    before = set(threading.enumerate())
    shut = adb_throttle.Proxy(where, None)
    its = set(threading.enumerate()) - before
    shut.close()
    ok(its and not any(t.is_alive() for t in its),
       f"proxy: a closed one waits for no connection any more ({len(its)} thread): one left in accept() can take a "
       f"connection of a later listener, whose server then lacks it")
    adb_throttle.end_listener(srv, accepting)
    for c in kept:
        c.close()


# an adb whose every connection goes through ADB_SERVER_SOCKET to the server of pause_cases: a push sends the file (what
# arrives is on the phone, a folder here, byte by byte), a command waits for the server's word and is done there
PAUSE_ADB = '''#!/usr/bin/env python3
import hashlib, os, re, socket, sys
a, phone = sys.argv[1:], __PHONE__
if a[:1] == ["-s"]:
    a = a[2:]
host, port = os.environ["ADB_SERVER_SOCKET"][4:].rsplit(":", 1)
c = socket.create_connection((host, int(port)))


def there(path):
    return os.path.join(phone, os.path.basename(path))


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


if a[0] == "push":
    c.sendall(b"push " + os.path.basename(a[2]).encode() + b"\\n" + read(a[1]))
    c.shutdown(socket.SHUT_WR)
    sys.exit(0 if c.recv(1) == b"K" else 1)
c.sendall(b"command\\n")
if c.recv(1) != b"K":
    sys.exit(1)
cmd = " ".join(a[1:])
if cmd.startswith("stat -c"):
    p = there(cmd.split()[4])
    if os.path.exists(p):
        print(os.path.getsize(p), 1)
    if os.path.exists(p + ".sha256"):
        print(read(p + ".sha256").decode())
elif cmd.startswith("sha256sum"):
    print(hashlib.sha256(read(there(cmd.split()[1]))).hexdigest() + "  x")
elif cmd.startswith("echo '"):
    with open(there(cmd.split("> ")[1]), "w") as fh:
        fh.write(cmd.split("'")[1])
elif cmd.startswith("rm -f"):
    for p in cmd.split()[2:]:
        if "*" not in p and os.path.exists(there(p)):
            os.unlink(there(p))
'''


def room_cases(tmp, dj):
    """The space on the phone over a week (§13): what goes, when, and what never does; and a copy whose bytes nothing
    vouches for."""
    print("--- the room on the phone: which copies go for the next run, and which stay")
    D = datetime.datetime
    nb = NightBench(tmp, dj, "room")
    monday = next(D(2099, 1, d) for d in range(5, 12) if D(2099, 1, d).weekday() == 0)
    night, evening = monday + datetime.timedelta(days=2, hours=3), monday + datetime.timedelta(days=1, hours=21)
    blobs = dict(nb.hub)

    def sessions(*done):
        """load_rows / load_session_cells of a week whose `done` cells files were admitted on its Monday."""
        camps = {f"results/raw/w-dashboard-v1-nb-{i}-android": f for i, f in enumerate(done)}
        when = monday.replace(hour=12).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = [{"campaign": c, "platform": "android", "timestamp": when, "device": "NB"} for c in camps]
        return {"load_rows": lambda path=None: rows, "load_session_cells": lambda: camps}

    def holding(free, *cells, other=3.0):
        """A phone with these runs' copies and another lane's file on it, and `free` GB left."""
        nb.phone = FakePhone()
        nb.stage(nb.anchors, *cells)
        nb.phone.put("another_lane.gguf", nb.blob("other", other))
        nb.phone.gb = free + sum(f[0] for f in nb.phone.files.values()) / 1024 / 1e6

    # --- a phone that holds a run the week has done: its copies go for the next one, for the phone's floor too
    nb.dev["free_floor_gib"] = 15       # 16.1 GB
    a, b, x = dj.Part(nb.a, 8.0, "a", dj.HALF), dj.Part(nb.b, 3.0, "b", dj.HALF), dj.Part(nb.x, 2.0, "x", dj.EXTRA)

    def state(part, left, later=(), now=night):
        args = argparse.Namespace(cells=None, skip_tonight=set(), part_entry=None,
                                  week_left={"set": [f for f in left if f != nb.x], "extras": [f for f in left if f == nb.x]})
        with nb.on(now):
            return dj.part_state(nb.schedule, "nb", nb.dev, args, {}, part, later, dj.PhoneNow(nb.dev))
    holding(16.5, nb.a, nb.b, nb.x)     # b and x add up to 1 GB each: 0.6 GB short of the floor, never of their own need
    half, extra = state(b, [nb.b, nb.x], [x]), state(x, [nb.b, nb.x])
    none = state(x, [nb.a, nb.b, nb.x], now=night.replace(hour=12))
    holding(5.0, nb.a, nb.b)
    short = state(b, [nb.b])
    ok([half.word, extra.word] == [dj.RUNS] * 2 and half.drops == extra.drops == ["m_a1_a1.litertlm"]
       and (none.word, none.drops) == (dj.RUNS, ["another_lane.gguf"]) and (short.word, short.drops) == (dj.UNDER_FLOOR, []),
       f"room: a run that only the phone's floor keeps out takes the copies of a run the week has done, a storage half and "
       f"an extra file alike, as many models as it needs; none of them while that run is still to come; and nothing goes "
       f"for a run it would not save ({half}; {extra}; {none.drops}; {short.word})")

    # --- a weight cache is of the run that writes it: a run that has the file on the GPU only neither counts nor keeps it
    gpu = os.path.join(nb.base, "night-android-gpu.cells")
    with open(gpu, "w") as fh:
        fh.write("android litert-lm m/a1 short-chat backend=gpu file=a1.litertlm\n"
                 "android litert-lm m/a2 short-chat backend=cpu file=a2.litertlm exclude-on=nb:no-memory\n")
    holding(20.0, nb.a)
    name, cache = "m_a1_a1.litertlm", "m_a1_a1.litertlm_1_2.xnnpack_cache"
    nb.phone.files[FakePhone.MODELS + cache] = (10 ** 9, 1, "0")
    with nb.on(night):
        dj.register_devices(nb.schedule)
        sizes = dj.android_sizes("NB")
        has = [round(dj.android_present_gb("NB", f, nb.dev, sizes), 1) for f in (nb.a, gpu)]
        needs = [dj.android_models_of(f, nb.dev) for f in (nb.a, gpu)]
        goes = [dj.copies_for_room(sizes, 99, [needs[n]], keep) for n, keep in ((0, ()), (0, needs[1]), (0, needs[0]), (1, ()))]
        spare = dj.evening_spare(nb.dev, ([nb.a], [gpu]), [])
    ok(has == [7.8, 3.9] and goes == [[name, cache, "m_a2_a2.litertlm"], [cache], [], [name, cache, "m_a2_a2.litertlm"]]
       and spare == [{name + "@"}, {name, "m_a2_a2.litertlm", "m_a2_a2.litertlm@"}],
       f"room: the CPU's weight cache of a file goes with it, or alone while a run left of the week needs only the file; it "
       f"is no part of what a run on the GPU finds of itself, nor is a file the phone leaves out ({has}; {goes}; {spare})")

    # --- in the window the copies of tonight's later runs stay: nothing could send them back
    del nb.dev["free_floor_gib"]
    holding(0.5, nb.a, nb.b, other=0.1)
    in_window = state(a, [nb.a, nb.b], [b])
    by_day = state(a, [nb.a, nb.b], [b], now=night.replace(hour=12))
    ok((in_window.word, in_window.drops) == (dj.NO_SPACE, []) and by_day.word == dj.RUNS
       and "m_b1_b1.litertlm" in by_day.drops,
       f"room: while the no-send window is open no copy of a later run of the sitting goes, outside it the other half's "
       f"does ({in_window.word}; {by_day.word} {by_day.drops})")

    # --- the evening makes the room, with the phone held
    nb.dev["free_floor_gib"] = 15
    held, real_drop = [], dj.android_drop

    def drop(serial, names, dry):
        held.append(os.path.exists(nb.dev["hold"]))
        return real_drop(serial, names, dry)
    ends = {}
    for what, free, on_it, done, plan in (
            ("done", 16.5, (nb.a,), (nb.a,), [b, x]), ("too little", 9.0, (nb.a,), (nb.a,), [b]),
            ("later", 16.5, (nb.a, nb.x), (), [b]), ("later, all there", 16.5, (nb.b, nb.x, nb.a), (), [b])):
        holding(free, *on_it)
        held.clear()
        code, sent, _ = nb.evening(evening, plan=plan, android_drop=drop, **sessions(*done))
        ends[what] = (code, [n for n, _ in sent], list(nb.phone.removed), all(held), nb.said.getvalue())
    said = ends["done"][4]
    ok(ends["done"][:4] == (0, ["m_b1_b1.litertlm", "m_x1_x1.litertlm"], ["m_a1_a1.litertlm", "m_a2_a2.litertlm"], True)
       and "room for it: 1 entries of models/ go" in said and re.search(r"rm -rf \S*/m_a1_a1.litertlm .*\(3\.91 GB\)", said)
       and ends["too little"][1:3] == ([], []) and "of other weekly runs' copies" in ends["too little"][4],
       f"evening: the copies of a run the week has done go for the next run's files, with the phone held, each with its size "
       f"in the log; none when they would not be enough; another lane's file never "
       f"({ {k: v[:4] for k, v in ends.items()} })")
    ok(ends["later"][:4] == (0, ["m_b1_b1.litertlm"], ["m_x1_x1.litertlm", "m_a1_a1.litertlm"], True)
       and ends["later, all there"][:4] == (0, [], ["m_x1_x1.litertlm"], True),
       f"evening: with nothing of the week done, the copies of the runs not expected tonight go, the last of the week's order "
       f"first; also for a run whose copies are all there and that lacks room for its caches "
       f"({ends['later'][:4]}; {ends['later, all there'][:4]})")
    # a run that no evening has room for is said to a person, one that waits for its turn is not
    said, nothing = {}, {}
    for what, free, on_it, done, plan in (("stuck", 9.0, (nb.a,), (nb.a,), [x, b]), ("its turn", 20.0, (), (), [x, b]),
                                          ("fits", 16.5, (nb.a,), (nb.a,), [b]),
                                          ("its own files", 9.0, (nb.a, nb.b), (nb.a,), [b])):
        holding(free, *on_it)
        nb.ledger.clear()
        nb.evening(evening, plan=plan, **sessions(*done))
        lines = [(r["device"], r["verdict"], r["reason"]) for r in nb.ledger]
        nothing[what], lines = [r for r in lines if dj.NOTHING_TONIGHT in r[2]], [r for r in lines if dj.NOTHING_TONIGHT not in r[2]]
        with nb.on(night, **sessions(*done)):
            short = dj.evening_short(dj.night_list("nb"))
            state = dj.part_state(nb.schedule, "nb", nb.dev, argparse.Namespace(cells=None), {}, plan[-1],
                                  phone=dj.PhoneNow(nb.dev))
            gone = dj.night_list("nb", now=night + datetime.timedelta(days=1))
        said[what] = (lines, short, state, gone)
        if what == "stuck":     # the same evening asked twice, then the two after it, the last with the room there
            nb.ledger.clear()
            nb.evening(evening, plan=plan, dry=True, **sessions(*done))
            rows, dry_rows = [], list(nb.ledger)
            for days, more in ((0, 0), (1, 0), (2, 20)):
                nb.phone.gb += more
                nb.ledger.clear()
                nb.evening(evening + datetime.timedelta(days=days), plan=plan, **sessions(*done))
                rows.append([r["reason"] for r in nb.ledger])
    lines, short, state, gone = said["stuck"]
    form = r"b: ([\d.]+) GB free, needs ([\d.]+) GB, evening (\d+)"
    num = re.search(form, lines[0][2] if lines else "")
    counts = [re.search(form, r[0])[3] if r else None for r in rows]
    ok(len(lines) == 1 and lines[0][:2] == ("nb", "DEVICE") and num and num[1] == "9.0" and num[2] == "12.3"
       and "by a person" in lines[0][2] and set(short) == {nb.b, nb.x} and gone == {}
       and state.word == dj.HELD_BACK and "no-send window" in state.why and num[0][3:] in state.why
       and [said[w][:2] for w in ("its turn", "fits")] == [([], {})] * 2 and "no room" not in said["its turn"][2].why,
       f"evening: a run that has no room even with every other weekly copy gone gets a ledger line with the space there is "
       f"and the space it needs, and the night says it beside the copies that are missing; a run that waits for its turn, or "
       f"fits, gets none ({said})")
    ok(counts == ["1", "2", None] and dry_rows == [],
       f"evening: the line counts the evenings in a row without room, one evening once, a dry run none ({counts}; {dry_rows})")
    ok([len(nothing[w]) for w in said] == [1, 0, 0, 0] and "no room on the phone (x, b); by hand" in nothing["stuck"][0][2],
       f"evening: when the night's lists all lack the room, the night measures nothing, which is a line of its own; not when their files "
       f"are there and the firing makes the room with copies that no list names ({nothing})")
    own = re.search(form, said["its own files"][0][0][2] if said["its own files"][0] else "")
    ok(own and own[2] == "10.4", f"evening: the copies of the run itself are not taken as gone ({said['its own files'][0]})")
    holding(16.5, nb.a)
    code, sent, _ = nb.evening(evening, plan=[b], android_drop=lambda *a: None, **sessions(nb.a))
    ok(code == dj.EXIT_OK and sent == [] and "would fall below the phone's floor" in nb.said.getvalue(),
       f"evening: copies that had to go and are still there: the space is read again and nothing is sent ({sent}; "
       f"{nb.said.getvalue()[-300:]!r})")
    extras, shared = nb.dev["extra_cells"], nb.cells("shared", ("m/a2", 3.0), ("m/x1", 1.0))
    nb.dev["extra_cells"] = [{"cells": shared, "tag": "x"}]
    holding(16.5, nb.a)
    code, sent, _ = nb.evening(evening, plan=[dj.Part(shared, 4.0, "x", dj.EXTRA)], **sessions())
    one = ([n for n, _ in sent], list(nb.phone.removed))
    holding(13.5, nb.a)                 # 4.6 GB short: a1 alone is 3.9
    code, sent, _ = nb.evening(evening, plan=[dj.Part(shared, 4.0, "x", dj.EXTRA)], **sessions())
    ok(one == (["m_x1_x1.litertlm"], ["m_a1_a1.litertlm"]) and sent == [] and nb.phone.removed == [],
       f"evening: a file that a run of tonight shares with one that comes later stays, whatever the room ({one}; {sent}; "
       f"{nb.phone.removed})")
    nb.dev["extra_cells"] = extras
    holding(16.5, nb.a)
    code, sent, _ = nb.evening(evening, plan=[b, x], dry=True, **sessions(nb.a))
    ok(nb.phone.removed == [] and nb.said.getvalue().count("[dry-run] adb") == 2 and "would send m_b1" in nb.said.getvalue()
       and "would send m_x1" in nb.said.getvalue() and "would make" not in nb.said.getvalue(),
       f"evening: a dry run says what would go and deletes nothing ({nb.phone.removed}; {nb.said.getvalue()[-900:]})")
    del nb.dev["free_floor_gib"]

    # --- a copy of the right size with other bytes that nothing vouches for (a marker is missing)
    nb.phone = FakePhone()
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    path = FakePhone.MODELS + "m_b1_b1.litertlm"
    good = nb.phone.files[path]
    nb.phone.files[path] = (*good[:2], "0" * 64)
    nb.phone.marks.pop(path)
    before = nb.evening(evening)[1]
    _, made = nb.sit(night)
    mark = nb.phone.marks.get(path)
    after = [n for n, _ in nb.evening(evening + datetime.timedelta(days=1))[1]]
    _, then = nb.sit(night + datetime.timedelta(days=1))
    ok(before == [] and "a" in made and "b" not in made and mark == (*good[:2], "0" * 64)
       and after == ["m_b1_b1.litertlm"] and nb.phone.files[path][2] == good[2] and "b" in then,
       f"evening: a copy with other bytes and no marker is hashed at night with the phone held and does not run; the hash "
       f"that was found stays as its marker, and the next evening sends the file again ({made}; {mark}; {after}; {then})")

    # --- the size of a run's files stands for a measured footprint
    cells = os.path.join(nb.base, "night-android-foot.cells")
    with open(cells, "w") as fh:
        fh.write("android litert-lm m/a1 short-chat backend=cpu file=a1.litertlm\n"
                 "android litert-lm m/a1 long-context-1024-gen256 backend=gpu file=a1.litertlm\n"
                 "android litert-lm m/b1 short-chat backend=gpu file=b1.litertlm\n"
                 "android litert-lm m/a2 short-chat backend=cpu file=a2.litertlm exclude-on=nb:no-memory\n")
    dj.register_devices(nb.schedule)
    nb.phone = FakePhone(40.0)
    with nb.on(night):
        foot = dj.files_footprint(cells, nb.dev)
        room = dj.part_takes(nb.schedule, nb.dev, dj.Part(cells, 0.0, "foot", dj.EXTRA), dj.PhoneNow(nb.dev))[0]
        floors = [dj.rerun_floor(dict(nb.dev, extra_cells=[dict(nb.dev["extra_cells"][0], **e)]),
                                 [ln.strip() for f in (nb.a, nb.x) for ln in open(f)]) for e in ({}, {"min_free_gb": 0})]
    ok(abs(foot - 10.0) < 0.01 and abs(room - 10.0) < 0.01 and floors == [8.0, 0.0],
       f"room: a run with no measured footprint needs its files once, and once more a file LiteRT-LM runs on the CPU, for "
       f"its weight cache; a row left out on this phone needs nothing ({foot:.2f}; {room:.2f}; {floors})")
    # a measured footprint that is larger than the files: the files count; a smaller one stands, and so does any when this
    # host lacks a file
    with nb.on(night):
        takes = [dj.part_takes(nb.schedule, nb.dev, dj.Part(cells, gb, "foot", dj.EXTRA), dj.PhoneNow(nb.dev))[0]
                 for gb in (18.0, 9.5)]
        kept = nb.hub.pop(("m/b1", "b1.litertlm"))
        takes.append(dj.part_takes(nb.schedule, nb.dev, dj.Part(cells, 18.0, "foot", dj.EXTRA), dj.PhoneNow(nb.dev))[0])
        nb.hub[("m/b1", "b1.litertlm")] = kept
    ok([round(t, 1) for t in takes] == [10.0, 9.5, 18.0],
       f"room: a run is held against its measured footprint or the size of its files, whichever is smaller; with a file this "
       f"host lacks against the measured one ({takes})")
    nb.hub.update(blobs)

    # --- a firing that starts when its night is over (the host slept): the next night's end is not its limit
    nb.phone = FakePhone()
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    day, real = monday + datetime.timedelta(days=2), dj.resolve_device
    late = {}
    for at, by in ((dict(hour=1, minute=30), None), (dict(hour=2), None), (dict(hour=7, minute=59), None),
                   (dict(hour=8, minute=1), None), (dict(hour=20), None), (dict(hour=8, minute=1), "13:00")):
        with nb.on(day.replace(**at), device_lock_holder=lambda k: None):
            _, _, report = real(nb.schedule, "auto", now=day.replace(**at).astimezone(), only="nb", rows=[], admitted={},
                                retakes={}, skip=set(), session_cells={}, session_gate={}, late=by is None)
        late[f"{day.replace(**at):%H:%M}{' by hand' if by else ''}"] = (report[0]["state"], "too late" in report[0]["detail"])
    ok(late == {"01:30": ("candidate", False), "02:00": ("candidate", False), "07:59": ("candidate", False),
                "08:01": ("waiting", True), "20:00": ("waiting", True), "08:01 by hand": ("candidate", False)},
       f"release_by: a firing that starts after the end of its night takes no phone; one with an end of its own does ({late})")


class WeekBench(NightBench):
    """A phone's own evenings (20:30) and nights (02:00, 05:30) by the job's own code, with the real schedule and cells
    files, the real file sizes and fixture lengths, synthetic for both Pixels (scripts/testdata/phone-week.json). The phone is
    free all night, every session is admitted, and a run leaves its files' CPU weight caches on the phone.
    `tree`: where the cells files are. `until`: the end of schedule.json for_now in the bench's own calendar; without it
    the weeks are the standing ones."""

    def __init__(self, tmp, dj, key, name, free, there, tree=ROOT, until=None):
        super().__init__(tmp, dj, name)
        with open(os.path.join(ROOT, "scripts", "testdata", "phone-week.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        # a file that came into the list by itself has its size there
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import model_list
        listed = {ref.replace("/", "_"): v for ref, v in model_list.row_sizes(model_list.load()).items()}
        self.sizes, self.key, self.red = {FakePhone.MODELS + n: v for n, v in {**listed, **data["sizes"]}.items()}, key, None
        with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
            schedule = json.load(fh)
        block = schedule.pop("for_now", None)
        if until is not None:
            # its moments in the bench's own calendar too, whose Monday 2099-01-05 is Monday 2026-12-21
            ahead = datetime.datetime(2099, 1, 5) - datetime.datetime(2026, 12, 21)
            schedule["for_now"] = dict(block, until=until, devices={k: dict(v, again={
                t: f"{dj.for_now_moment(m) + ahead:%Y-%m-%dT%H:%M}" for t, m in (v.get("again") or {}).items()})
                for k, v in block["devices"].items() if k == key})
        dev = schedule["devices"][key]
        dev.update(serial="NB", hold=self.dev["hold"], hold_also_check=[])
        self.schedule, self.dev = dict(schedule, devices={key: dev}, hold_cli=self.schedule["hold_cli"]), dev
        for d in ("matrices", "models", "android", "runtimes", "devices", "scripts", "ops"):
            os.symlink(os.path.join(tree if d == "matrices" else ROOT, d), os.path.join(self.base, d))
        dj.register_devices(self.schedule)
        self.lengths = data["lengths"][key]
        # the phone's lists: those of the standing week, and those of for_now while it holds
        # (one that rests meanwhile and is no list of the new week is known too)
        plans = [dj.schedule_at(self.schedule, at)["devices"][key] for at in (datetime.datetime.max, datetime.datetime.min)]
        plans += [dj.week_before(dev, c) for c in (self.schedule.get("for_now") or {"devices": {}})["devices"].values()]
        self.tags = {e["cells"]: tag for plan in plans for tag, e in dj.tagged_lists(plan).items()}
        self.envs = {}          # tag -> the environment of its last run
        self.done, self.took, self.low, self.last = {}, {}, float("inf"), {}
        self.time_for, self.rule_of_turns = set(), dj.beside_turns.week
        self.beside, self.stayed = 0, []    # the runs a release beside the pinned one cached in, the nights after which it was there
        self.cut, self.tries = None, {}     # (a list's tag, from when on each run of it loses the hold half way); {campaign: when}
        self.left_out = {}      # tag: {build: cause} of the rows the job had left out of a run (beside_guard.ENV)
        self.unlabelled = []    # (cells file, marker): a run built this cache though a marker said it was there
        self.known = {}         # what the cells files say of this phone's rows (told_once)
        self.limits = []        # (tag, begin, seconds it needs, the time limit the job gave it) of every weekly run
        self.gates, self.named = {}, {}     # what the sessions' SESSION.json files say; {campaign: its name in self.done}
        self.read_gates = dj.load_session_gate
        self.real_copies = self.rc.cell_copies
        args = argparse.Namespace(cells=None, part_entry=None, week_left=None, rerun_files={}, skip_tonight=set(),
                                  profile=False, one_part=True)
        with self.week_on(datetime.datetime(2099, 1, 5, 2)):
            self.share = self.cache_shares()
            for f in [self.schedule["anchors"], *(f for f, tag in self.tags.items() if tag in there)]:
                self.held(f, released=False)
            self.phone.gb = free + self.used()
            self.need, self.sittings = {}, {}
            for plan in plans[1:] + plans[:1]:
                s = dj.planned_sitting(self.schedule, key, plan, args, {"window_halves": True}, send=False)
                self.need[self.schedule["anchors"]] = s.start_length(s.stages[0])
                for e in dj.tagged_lists(plan).values():
                    self.sittings[e["cells"]], self.need[e["cells"]] = s, dj.first_need(s, e["cells"])[1]
            # A release can have several builds, and two lists can measure the same line.
            self.lines = {(tag, release): rows for f, tag in self.tags.items() for release, rows in dj.beside_lines(f, dev).items()}
        self.with_lines = []    # (tag, release) that ran, and which others had time and room then

    def takes(self, cells, out):
        """The seconds of a run without the rows of the builds `out`; of a retake's file: a quarter of an hour."""
        name = (cells, *sorted(out))
        if out and cells in self.tags and name not in self.need:
            s = self.sittings[cells]
            st = next(st for st in s.stages if st.cells == cells)
            # The other lists still supply rest times for launches in the history.
            kept = st.with_rows([r for r in st.rows or () if r.beside not in out] or st.rows)
            one = self.dj.hold_eta.Sitting([kept if x is st else x for x in s.stages], s.hist)
            self.need[name] = self.dj.first_need(one, cells)[1]
        return self.need.get(name if out else cells, 900)

    def told_once(self, name, real, copy):
        """`real` (part_rows, android_names) of a cells file of the week: read the first time it is asked. The files do not
        change in a week, and a phone's three weeks ask some fifty thousand times. A file the job writes is read anew."""
        def ask(cells_file, dev=None, every=False):
            if dev is not self.dev or cells_file not in self.tags and cells_file != self.schedule["anchors"]:
                return real(cells_file, dev, every)
            key = (name, cells_file, every)
            if key not in self.known:
                self.known[key] = [*real(cells_file, dev, every)]
            return copy(self.known[key])
        return ask

    def copies(self, *a, **k):
        key = ("copies", a, *sorted(k.items()))
        if key not in self.known:
            self.known[key] = self.made_copies(*a, **k)
        return [*self.known[key]]

    def made_copies(self, *a, **k):
        out = []
        for c in self.real_copies(*a, **k):
            if c.path not in self.sizes:
                raise RuntimeError(f"{c.path}: no size in scripts/testdata/phone-week.json: add it")
            local = os.path.join(self.base, "blobs", hashlib.sha256(c.path.encode()).hexdigest())
            if not os.path.exists(local):
                with open(local, "wb") as fh:
                    fh.truncate(self.sizes[c.path])
            out.append(self.rc.Copy(c.path, c.prefix, local, os.path.basename(local)))
        return out

    def held(self, cells, released=True, out=()):
        """A run of `cells` has been on the phone: its files and the weight caches of its CPU rows, as big as the files or,
        where a footprint was measured (cache_shares), as big as that leaves; and, unless it ran before the release
        came out (`released`), those of the rows beside them, as big as the files. A row of a build in `out` was not
        launched."""
        files, cached, beside = set(), set(), {}
        for c, repo in self.dj.part_rows(cells, self.dev):
            for f in self.copies(c["model_id"], c["runtime"], c["opts"].get("file"), c["opts"].get("revision"), repo):
                files.add(f.path)
                if f.path not in self.phone.files:
                    self.phone.put(f.path[len(FakePhone.MODELS):], f.local)
                if c["runtime"] == "litert-lm" and c["opts"].get("backend") == "cpu":
                    cached.add(f.path)
                    if released and "beside" in c["opts"] and self.dj.beside_guard.build_of(c) not in out:
                        beside[f.path] = f"{self.rc.ENGINES_DIR}/{c['opts']['engine-build']}"
        for p in cached:
            self.cache(cells, p + "_1_2.xnnpack_cache", int(self.sizes[p] * self.share.get(p, 1.0)), self.rc.litert_marker(p, "litert-lm-cpu", None))
            if p in beside:     # the release beside it writes its own (run_cell.side_model_path)
                self.cache(cells, self.rc.side_model_path(beside[p], p) + "_1_2.xnnpack_cache", self.sizes[p],
                           self.rc.litert_marker(p, "litert-lm-cpu", os.path.basename(beside[p])))

    def cache(self, cells, path, size, marker):
        """A CPU run has its weight cache at `path`, and the marker the runner leaves for it (the file's own time)."""
        if path not in self.phone.files and marker in self.phone.files:
            self.unlabelled.append((os.path.basename(cells), os.path.basename(marker)))
        self.phone.files[path], self.phone.files[marker] = (size, 1, "0"), (0, 1, "0")

    def cache_shares(self):
        """{a CPU row's file: its weight cache's size as a share of the file's}: the least that the measured footprints
        (min_free_gb) of the runs with the file leave. One size, whichever run wrote it."""
        out = {}
        for e in self.dev["split"] + (self.dev.get("extra_cells") or []):
            if not e.get("min_free_gb"):
                continue
            files, cached = set(), set()
            for c, repo in self.dj.part_rows(e["cells"], self.dev):
                got = {f.path for f in self.copies(c["model_id"], c["runtime"], c["opts"].get("file"),
                                                   c["opts"].get("revision"), repo)}
                files |= got
                if c["runtime"] == "litert-lm" and c["opts"].get("backend") == "cpu":
                    cached |= got
            room = float(e["min_free_gb"]) * 1e9 - sum(self.sizes[p] for p in files)
            share = min(1.0, max(0.0, room / max(1, sum(self.sizes[p] for p in cached))))
            out.update({p: min(share, out.get(p, 1.0)) for p in cached})
        return out

    def used(self):
        return sum(f[0] for f in self.phone.files.values()) / 1024 / 1e6

    EVENING, NIGHT = "not sent", "free |no-send|side build|line: no room"

    def why(self, tag):
        """The last thing an evening and a night said of a run that never came."""
        if (tag, self.EVENING) not in self.last and not any(tag in ln for ln in self.expected):
            return "never expected in a night: the runs before it take the nights"
        return "; ".join(f"{when}: {self.last[tag, w]}" for when, w in (("evening", self.EVENING), ("night", self.NIGHT))
                         if (tag, w) in self.last) or "no reason given"

    def week_on(self, now, **patches):
        """NightBench.on with the real files' sizes and the sessions made so far."""
        rows = [{"campaign": c, "platform": "android", "device": self.dev["identifier"],
                 "timestamp": at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
                for c, (_, at) in self.done.items()]
        stack = self.on(now, **{"load_rows": lambda path=None: [dict(r) for r in rows],
                                "load_session_cells": lambda: {c: f for c, (f, _) in self.done.items()},
                                "load_admission": lambda: dict.fromkeys(self.done, True),       # their folders go with each night (a_night)
                                "load_session_gate": lambda: dict(self.gates), "measured_releases": self.releases,
                                "SEND_LIMIT": self.dj.check_send_limit(self.schedule.get("pc_send_limit")), **patches})
        stack.enter_context(mock.patch.object(self.rc, "cell_copies", self.copies))
        # a row's words are its own copy, so that nobody changes what the next one is told
        rows_of = lambda rows: iter([({**c, "opts": {**c["opts"]}}, repo) for c, repo in rows])
        for name, copy in (("part_rows", rows_of), ("android_names", lambda sets: tuple(map(set, sets)))):
            stack.enter_context(mock.patch.object(self.dj, name, self.told_once(name, getattr(self.dj, name), copy)))
        stack.enter_context(mock.patch.object(self.dj.beside_turns, "week", self.settle))
        plan = self.dj.hold_eta.plan_stages     # the lengths of the cells files this phone runs
        stack.enter_context(mock.patch.object(self.dj.hold_eta, "plan_stages",
                                              lambda *a, **k: plan(*a, **{"root": self.base, **k})))
        return stack

    def settle(self, first, *a):
        """beside_turns.week, and which lists it found no time for, or was told that they have no room."""
        order, out = self.rule_of_turns(first, *a)
        self.time_for = {(self.tags[f], v) for f, releases in first for v in releases if out.get(f, {}).get(v) != self.dj.beside_turns.TIME}
        return order, out

    def releases(self, rel, cells, ident):
        """A run has records of every line it had."""
        gone = self.left_out.get(self.tags.get(cells, cells), {})
        return self.ran_releases(cells, gone)

    def ran_releases(self, cells, out):
        return sorted({c["opts"]["beside"] for c, _ in self.dj.part_rows(os.path.join(self.base, cells), self.dev)
                       if c["opts"].get("beside") and self.dj.beside_guard.build_of(c) not in out})

    def pass_time(self, seconds):
        self.clock.at += datetime.timedelta(seconds=seconds)

    def join(self, schedule, dev, until, minutes, what):
        if until <= self.clock.now():
            raise self.dj.NoRoom(f"line: no room left: {what}: the latest start {until:%H:%M} has passed")
        return super().join(schedule, dev, until, minutes, what)

    def rounds(self, cells, out, env, need):
        """Spend the pinned and extra time of takes() in the runner's order, in proportion to each launch's estimate."""
        import run_campaign as rc
        bg = self.dj.beside_guard
        rows = [c for c, _ in self.dj.part_rows(cells, self.dev) if not c["anchor"] and bg.build_of(c) not in out]
        builds = {bg.build_of(r) for r in rows if bg.build_of(r)}
        if not builds:
            return need
        guard = bg.Guard(rows, lambda line: None, rc.arm_of, rc.launch_label)
        guard.plan(env[bg.END_ENV], rows, rc.launch_label, rc.own_rest)
        schedule = list(rc.payload_schedule(rows))
        pinned = self.takes(cells, builds | set(out))
        elapsed, before, took = 0.0, 0, {}
        seconds = {}
        for side, total in ((False, pinned), (True, need - pinned)):
            launches = [r for *_, r in schedule if bool(bg.build_of(r)) == side]
            work = total - sum(map(rc.own_rest, launches))
            # A launch estimate can be all rest. Give it a share of the work even when every estimate is that short.
            weights = {id(r): max(guard.expected[id(r)], 1) for r in launches}
            pace = work / sum(weights[id(r)] for r in launches)
            seconds.update({k: weight * pace for k, weight in weights.items()})
        for i, (_, place, _, row) in enumerate(schedule):
            if place == 1 or bg.build_of(row) and not guard.out(row):
                guard.check(self.clock.now().timestamp() + elapsed, schedule[i:], before, rc.own_rest, took, place == 1)
            if not guard.out(row):
                before = rc.own_rest(row)
                took[id(row)] = seconds[id(row)]
                elapsed += before + took[id(row)]
        out.update({b: {"cause": why} for b, why in guard.outs.items()})
        return elapsed

    def run(self, cells, platform, camp, env, timeout_s, dry, ddp=None, watch=None, hold=None):
        begin, rel = self.clock.now(), self.dj.campaign_rel(camp, platform)
        if self.cut and self.tags.get(cells) == self.cut[0] and begin >= self.cut[1]:
            os.makedirs(os.path.join(self.base, rel), exist_ok=True)
            left = re.sub(r"\d{4}-\d\d-\d\d", f"{begin:%F}", rel, count=1)
            self.tries[left] = begin
            self.pass_time(self.need[cells] / 2)
            self.left_behind(left)      # the next run of the same night is chosen by it too
            raise self.dj.HoldLost("the phone's hold is another job's")
        missing = [c for c in self.dj.part_copies(cells, self.dev) if c.path not in self.phone.files]
        out = json.loads(env.get(self.dj.beside_guard.ENV) or "{}")
        need = self.takes(cells, out)
        if self.dj.beside_guard.END_ENV in env:
            need = self.rounds(cells, out, env, need)
        self.pass_time(min(need, timeout_s))
        if cells in self.tags:
            self.with_lines.extend(((self.tags[cells], v), self.time_for) for v in self.ran_releases(cells, out))
        self.held(cells, out=out)
        if out:
            self.left_out[self.tags.get(cells, cells)] = {build: said["cause"] for build, said in out.items()}
        else:
            self.left_out.pop(self.tags.get(cells, cells), None)
        if cells in self.tags:
            self.limits.append((self.tags[cells], begin, need, timeout_s))
        if cells not in self.tags and cells != self.schedule["anchors"]:
            self.took.setdefault("retake", []).append((begin, self.clock.now(), len(missing)))
        self.low = min(self.low, self.phone.gb - self.used())
        self.beside += any("/engines/" in p for p in self.phone.files)
        os.makedirs(os.path.join(self.base, rel), exist_ok=True)
        if cells in self.tags:
            self.envs[self.tags[cells]] = dict(env)
            # the job names a campaign by the real day (datetime.date); the week needs the day of its own clock
            self.named[rel] = re.sub(r"\d{4}-\d\d-\d\d", f"{begin:%F}", rel, count=1)
            self.done[self.named[rel]] = (cells, self.clock.now())
            self.took.setdefault(self.tags[cells], []).append((begin, self.clock.now(), len(missing)))
            if self.red and self.tags[cells] == self.red[0]:
                self.retake(self.clock.now(), self.red[1])      # its red point is queued when the run is judged
                self.red = None
        return 124 if need > timeout_s else 0       # a run its limit ends is done for the week all the same, as in the job

    def tight(self):
        """The runs whose time limit was less than their length and the usual share more."""
        return [f"{tag} {at:%a %H:%M} {limit / 3600:.1f} h for {need / 3600:.2f}" for tag, at, need, limit in self.limits
                if limit < self.dj.LIMIT_SHARE * need]

    def note(self, words):
        """The last reason given for each run that did not start or was not sent for."""
        for ln in self.said.getvalue().splitlines():
            for tag in self.tags.values():
                m = re.search(rf"(?:^|[ ;]){re.escape(tag)}: ((?:{words})[^;]*)", ln)
                if m:
                    self.last[tag, words] = m[1] if len(m[1]) < 260 else m[1][:250] + " ..."

    def week(self, sunday, nights=7, lost=()):
        """From the evening of `sunday` on -> the tags that ran, in order. `lost`: nights the phone was not free."""
        first = len(self.done)
        self.last, self.expected = {}, []
        for n in range(nights):
            day = sunday + datetime.timedelta(days=n)
            self.an_evening(day.replace(hour=20, minute=30))
            for at in () if n in lost else ((2, 0), (5, 30)):
                now = day + datetime.timedelta(days=1, hours=at[0], minutes=at[1])
                if n == 0 and at == (2, 0) or self.clock.at < now:
                    self.a_night(now)
        return [self.tags[f] for f, _ in list(self.done.values())[first:]]

    def an_evening(self, at):
        def child(hold, cmd, env=None, watch=None, timeout=None, out=None):
            self.pass_time(os.path.getsize(cmd[5]) / self.dj.send_pace(self.key))
            with mock.patch.dict(os.environ, env):
                self.rc.push_verified(cmd[5], cmd[6], cmd[7], cmd[8] or None)
            out.write("SENT\n")
            return 0
        with self.week_on(at, run_on_phone=child):
            self.dj.evening_send(self.schedule, argparse.Namespace(only=self.key, dry_run=False, cells=None, part=None))
        self.low = min(self.low, self.phone.gb - self.used())
        self.expected += [re.split(r"[:,;] ?", ln.split("expected tonight", 1)[1]) for ln in self.said.getvalue().splitlines()
                          if "expected tonight" in ln]
        self.note(self.EVENING)

    def a_night(self, at):
        args = argparse.Namespace(only=self.key, cells=None, no_retake=False, dry_run=False, post_page_out=None, part=None,
                                  no_page_commit=False, suffix=None, started_at=at, release_by=None)
        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.sleep = self.pass_time
        with self.week_on(at, time=clock, device_lock_holder=lambda k: None, launchd_loaded=lambda label: True):
            self.dj.own_firing(self.schedule, args)
            self.gates.update({self.named[rel]: g for rel, g in self.read_gates().items() if rel in self.named})
        self.note(self.NIGHT)
        self.stayed += [at] if any("/engines/" in p for p in self.phone.files) else []
        shutil.rmtree(os.path.join(self.base, "results", "raw"))
        os.makedirs(os.path.join(self.base, "results", "raw"))
        for rel in self.tries:
            self.left_behind(rel)

    def left_behind(self, rel):
        """What a cut run leaves behind, under the day of the week's own clock."""
        os.makedirs(os.path.join(self.base, rel), exist_ok=True)
        Path(self.base, rel, "SESSION.json").write_text(json.dumps({"admitted": False, "verdict": "LOST"}))


def day_cases(tmp, dj):
    """The hours by day (§19): when a phone is taken, what makes the sitting give it back, what it leaves alone, and that
    the nights lose nothing to it. The phone, the clock and the other program are made up; the sitting is the job's own."""
    print("--- the hours by day: a phone is measured only while nobody else wants it")
    import dashboard_plists
    D, delta = datetime.datetime, datetime.timedelta
    nb, real_sh = NightBench(tmp, dj, "by-day"), dj.sh
    saturday = next(D(2099, 1, d) for d in range(5, 12) if D(2099, 1, d).weekday() == 5)
    nine, a_program = saturday.replace(hour=9), "a keeper waits in the phone's line (program A, pid 1, queued now)"
    paths, file = os.path.join(nb.base, "local-paths.json"), os.path.join(nb.base, "hours.json")
    weekend = {"days": ["sat", "sun"], "at": ["09:00", "12:00"], "until": "20:00", "wait_minutes": 10}
    with open(paths, "w") as fh:
        json.dump({"phone_day_hours": file}, fh)

    def hours(value):
        with open(file, "w") as fh:
            json.dump(value, fh)
    # the anchor phase takes 9 minutes, a and b an hour each, x a quarter of one
    label = "litert-lm/cpu m/{} short-chat|1".format
    nb.lengths["launches"] = {label("a1"): [600], label("a2"): [600], label("b1"): [1200], label("x1"): [300]}
    with open(nb.anchors, encoding="utf-8") as fh:     # one launch (anchor=1) or three
        nb.lengths["launches"][label("anchor")] = [540 if "anchor=1" in fh.read() else 180]

    def by_day(at=nine, comes=None, goes=None, back=None, where=None, gone=(), slow=1.0, hang=1, during=None, dry=False, on_it=None, window=weekend, **patches):
        """One firing by day at `at` -> its result. `comes` .. `goes`: another program waits in the phone's line, from
        `back` on again (`where`: in the line of that name of the phone); `gone`: the times at which adb does not list the phone; `slow`: a launch takes that many times its usual length, the
        last of a list `hang` times that; `during`: called at every look."""
        nb.phone = FakePhone()
        nb.stage(nb.anchors, *(on_it if on_it is not None else (nb.a, nb.b, nb.x)))
        if window is not None:
            hours({"nb": window if isinstance(window, list) else [window]})
        nb.made.clear()
        nb.ledger.clear()
        nb.turns, steps, windows, book = [], [], [], os.path.join(nb.base, "a-day.log")
        owed = os.path.join(nb.base, "nb-post.json")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(owed)
        open(book, "w").close()

        def say(line):
            with open(book, "a") as fh:
                fh.write(line + "\n")

        def waits(dev):
            now = nb.clock.at if dev["hold"] == (where or nb.dev["hold"]) else D.min
            return a_program if comes and comes <= now < (goes or D.max) or back and back <= now else None

        def holds(dev, dry, line=True):
            if line and waits(dev):
                raise dj.Busy(waits(dev))

        def note(schedule, key, dev, args, info, hold, dry, deadline=None):
            return None if dry else dj.hold_eta.HoldNote(
                hold.path, os.getpid(), dj.planned_sitting(schedule, key, dev, args, info, deadline), book, 0, warn=lambda s: None)

        def run(cells, platform, camp, env, timeout_s, dry, ddp=None, watch=None, hold=None):
            nb.run(cells, platform, camp, env, timeout_s, dry, ddp, watch, hold)
            if dry:
                return 0
            windows.append(env.get("BENCH_NO_SEND_WINDOW"))
            say(f"[{nb.clock.at:%F %T}] $ gtimeout --kill-after=60 1 bench matrix {cells} --platform android")
            stage = next(s for s in dj.hold_eta.plan_stages([("matrix", cells, "t")], nb.dev, "nb", nb.lengths))
            for key, n in stage.owed().items():
                for i in range(n):
                    say(f"=== {key[0]} ({nb.clock.at:%T})")
                    last = hang if i == n - 1 and key[0] == stage.rows[-1][0] and len(windows) > 1 else 1
                    for _ in range(int(nb.lengths["launches"][key[0] + "|1"][0] * slow * last / dj.WATCH_POLL_S)):
                        nb.clock.at += delta(seconds=dj.WATCH_POLL_S)
                        if during:
                            during(nb.clock.at)
                        hold.refresh(SimpleNamespace(groups=set))      # as run_on_phone does while the run is on the phone
            say(f"[{nb.clock.at:%F %T}] bench matrix exit 0")
            return 0
        def tool(cmd, **k):
            return (real_sh if nb.schedule["hold_cli"] in cmd else nb.phone.sh)(cmd, **k)
        args = argparse.Namespace(only="nb", cells=None, no_retake=False, dry_run=dry, post_page_out=None, part=None,
                                  no_page_commit=False, suffix=None, started_at=at, release_by=None)
        with nb.on(at, **{"LOCAL_PATHS": paths, "sh": tool, "line_waiting": waits, "check_holds": holds, "release_estimate": note, "run_matrix": run,
                          "device_lock_holder": lambda k: None, "android_state": lambda s: None if nb.clock.at in gone else "device",
                          "android_prune": lambda *a, **k: steps.append("prune"),
                          "android_reboot_if_stale": lambda *a: steps.append("restart"), "post_sitting": lambda *a, **k: steps.append("post"),
                          "after_phone": lambda more=False: steps.append("work after the phone"), **patches}):
            code = dj.day_firing(nb.schedule, args)
        for d in os.listdir(os.path.join(nb.base, "results", "raw")):
            shutil.rmtree(os.path.join(nb.base, "results", "raw", d))
        rows = [(r["verdict"], r["reason"]) for r in nb.ledger]
        steps += [f"owes {len(o['dirs'])}" for o in (json.load(open(owed)) if os.path.exists(owed) else [])]
        return SimpleNamespace(code=code, made=list(nb.made), rows=rows, end=f"{nb.clock.at:%H:%M}", steps=steps, windows=windows,
                               held=os.path.exists(nb.dev["hold"]), said=nb.said.getvalue())

    def only(r, verdict, *words):
        """One ledger line of this verdict that says all of these words."""
        return len(r.rows) == 1 and r.rows[0][0] == verdict and all(w in r.rows[0][1] for w in words) and not r.held

    # --- nobody comes: the week's lists in the nights' order, the hold taken directly, nothing sent, nothing cleaned up
    free = by_day()
    ok(free.code == 0 and free.made == ["anchors", "a", "b", "x"] and only(free, "OK", "by day: ok") and "waited" not in free.rows[0][1] and free.end == "11:24"
       and nb.turns == [] and set(free.windows) == {"09:00-20:00"} and nb.phone.pushed == [] and free.steps == ["owes 4"],
       f"by day: a free phone takes the week's lists in their order under one hold, taken without standing in the line; no "
       f"model file goes over, nothing is cleaned up, the phone is not restarted, and the post is noted for the next night ({free.made}; {free.rows}; {free.end}; "
       f"{nb.turns}; {free.windows}; {free.steps})")
    part = by_day(on_it=(nb.b,))
    ok(part.made == ["anchors", "b"] and only(part, "OK", "model copies not on the phone in the no-send window: a, x")
       and nb.phone.pushed == [], f"by day: a list whose files are not on the phone waits for a night, the next one runs ({part.made}; {part.rows})")

    # --- somebody has the phone or waits for it as the firing begins, or it is not there: nothing, and no failure
    taken = {"waits": by_day(comes=saturday), "comes between": by_day(
        comes=nine, check_holds=lambda *a, **k: None), "off": by_day(android_state=lambda s: None),
        "sitting": by_day(device_lock=lambda k: 77)}
    ok(all(r.made == [] and r.code == 0 and only(r, "NOTHING", "by day: ") and nb.turns == [] for r in taken.values())
       and "by day: busy: " in taken["waits"].rows[0][1]
       and all(dj.DAY_WAITS in taken[k].rows[0][1] and "program A" not in taken[k].rows[0][1] for k in ("waits", "comes between")) and "not visible to adb" in taken["off"].rows[0][1]
       and "pid 77" in taken["sitting"].rows[0][1],
       f"by day: a phone that somebody holds, waits for or has taken off its cable is left alone; the line of the firing says "
       f"why, and it is no failure ({ {k: r.rows for k, r in taken.items()} })")

    # --- somebody comes in the middle
    mid = {k: by_day(comes=nine + delta(minutes=m)) for k, m in (("anchors", 5), ("early", 30), ("late", 60), ("second", 75))}
    ok(mid["early"].made == ["anchors", "a"] and mid["early"].end == "09:30" and only(mid["early"], "NOTHING", dj.DAY_WAITS, "~39m more", "; another program waited 1 min for the phone")
       and mid["anchors"].made == ["anchors"] and mid["anchors"].end == "09:05" and only(mid["anchors"], "NOTHING", "an unknown time"),
       f"by day: somebody comes while a list has more left than the hours allow: it stops at once; in the anchor phase always "
       f"({ {k: (r.made, r.end, r.rows) for k, r in mid.items()} })")
    ok(all("program A" not in r.rows[0][1] + r.said for r in mid.values()), "by day: which program waited is written nowhere")
    ok(mid["late"].made == ["anchors", "a"] and mid["late"].end == "10:09"
       and only(mid["late"], "OK", "b, x left for a later firing", "; another program waited 10 min for the phone"),
       f"by day: a list that is through within the wait is finished, and none follows it ({mid['late'].made}; {mid['late'].end}; {mid['late'].rows})")
    ok(mid["second"].made == ["anchors", "a", "b"] and mid["second"].end == "10:15"
       and only(mid["second"], "OK", "given back early: b stopped, left for a later sitting"),
       f"by day: what was measured before the stop stands ({mid['second'].made}; {mid['second'].end}; {mid['second'].rows})")
    hangs = by_day(comes=nine + delta(minutes=60), hang=6)      # nine minutes of the first list are left, and it goes on for an hour
    ok(hangs.end == "10:10" and only(hangs, "NOTHING", dj.DAY_WAITS, "~0m more"),
       f"by day: nobody waits longer than the hours allow, whatever the estimate said ({hangs.end}; {hangs.rows})")
    left = by_day(comes=nine + delta(minutes=60), goes=nine + delta(minutes=61), back=nine + delta(minutes=120))
    ok(left.made == ["anchors", "a", "b"] and left.end == "11:09" and only(left, "OK", "x left for a later firing", "waited 2, 10 min for"),
       f"by day: somebody who leaves the line again costs the sitting nothing, and the wait of the next one is counted anew "
       f"({left.made}; {left.end}; {left.rows})")
    blink = by_day(comes=nine + delta(minutes=60), goes=nine + delta(minutes=65), back=nine + delta(minutes=65, seconds=30), hang=6)
    ok(blink.end == "10:10" and only(blink, "NOTHING", dj.DAY_WAITS, "waited 11 min for"),
       f"by day: one look that finds nobody does not start the wait anew ({blink.end}; {blink.rows})")
    alias = os.path.join(nb.base, ".device_hold.other-name")
    nb.dev["hold_also_check"] = [alias]
    other = by_day(comes=nine + delta(minutes=30), where=alias)
    nb.dev["hold_also_check"] = []
    ok(other.end == "09:30" and only(other, "NOTHING", dj.DAY_WAITS) and not os.path.exists(alias),
       f"by day: somebody who waits for the phone under its other name counts too ({other.end}; {other.rows})")
    asked, line = [], []
    with nb.on(nine, line_waiting=lambda dev: line and a_program, sh=lambda cmd, **k: asked.append(cmd[2]) or real_sh(cmd, **k)):
        hold = dj.PhoneHold(nb.schedule["hold_cli"], nb.dev["hold"])
        hold.take(nb.dev, nb.dev["hold"])
        hold.day = dj.DayTurn(nb.schedule, "nb")
        nb.clock.at += delta(seconds=20)
        line.append(1)
        hold.release()
    ok(hold.day.waits == [20.0] and asked == ["acquire", "release"],
       f"by day: somebody who came after the last look is counted as the phone goes back ({hold.day.waits}; {asked})")
    kept = {}
    for stop in (dj.Stopped, KeyboardInterrupt, OSError):
        with nb.on(nine, sh=real_sh):
            hold = dj.PhoneHold(nb.schedule["hold_cli"], nb.dev["hold"])
            hold.take(nb.dev, nb.dev["hold"])
            hold.take(nb.dev, alias)
            hold.day = dj.DayTurn(nb.schedule, "nb")
            with mock.patch.object(dj, "line_waiting", side_effect=stop("now")), contextlib.suppress(dj.Stopped, KeyboardInterrupt):
                hold.release()
        kept[stop.__name__] = [os.path.basename(p) for p in (nb.dev["hold"], alias) if os.path.exists(p)]
    ok(not any(kept.values()), f"by day: a stop or an error while the wait is counted leaves no hold behind, under none of the phone's names ({kept})")

    def blind(serial):
        if nb.clock.at >= nine + delta(minutes=30):
            raise RuntimeError("made up")
        return "device"
    unseen = by_day(android_state=blind)
    ok(unseen.end == "09:30" and unseen.code == 0 and only(unseen, "NOTHING", "it cannot be seen whether another program waits (RuntimeError)"),
       f"by day: when the look itself fails, the phone goes back and the firing says so ({unseen.end}; {unseen.rows})")
    asks = []
    for flag in ("--day-waits", "--only pixel8a --by-day", "--only pixel8a"):
        with mock.patch.multiple(dj, FROM_COMMAND_LINE=True, begin_on_main=lambda *a: asks.append(flag) or sys.exit(0), day_waits=lambda: "",
                                 day_firing=lambda schedule, args: asks.append(f"runs {args.only}") or 0, use_adb_server=lambda *a, **k: None), \
                mock.patch.object(sys, "argv", ["x", "auto", *flag.split()]), contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit):
            dj.main()
    ok(asks == ["runs pixel8a", "--only pixel8a"], f"by day: neither the question about the waits nor a firing by day moves the checkout, a night's does ({asks})")
    with tempfile.TemporaryDirectory(dir=nb.base) as logs, nb.on(nine, LOG_DIR=logs):
        none = dj.day_waits()
        with open(os.path.join(logs, "ledger.tsv"), "w") as fh:
            fh.write("started\tended\tdevice\tcampaign\tverdict\treason\texit\tminutes\tattempt\n" + "".join(
                f"2099-01-{day} 09:00:00\t2099-01-{day} 10:00:00\t{key}\t{camp}\tOK\t{why}\t0\t60\t1\n" for day, key, camp, why in (
                    ("08", "nb", "c0", "ok; another program waited 9 min for the phone"),
                    ("10", "nb", "c1", "by day: ok; another program waited 2, 10 min for the phone; more"), ("11", "nb", "c2", "by day: ok"),
                    ("11", "nb", "", "by day: busy: held"), ("11", "other", "c3", "by day: ok"),
                    ("11", "other", "", "by day: busy: the phone was given back early; another program waited 1 min for the phone"))))
        some = dj.day_waits()
    ok(none == "by day: no sitting yet" and some == "by day since 2099-01-10: nb 2 sittings, another program waited 2 times (2, 10 min); "
       "other 2 sittings, another program waited 1 time (1 min); longest wait 10 min, all together 13 min",
       f"by day: one line says how long others waited, those too for whom the first list was stopped ({none}; {some})")
    zero = by_day(comes=nine + delta(minutes=68), window=dict(weekend, wait_minutes=0))
    ok(zero.end == "10:08" and only(zero, "NOTHING"), f"by day: with a wait of 0 minutes every list stops at once ({zero.end}; {zero.rows})")

    # --- the phone is pulled off its cable: two looks without it
    looks = [nine + delta(minutes=30, seconds=30 * i) for i in range(3)]
    pulled = {n: by_day(gone=looks[:n]) for n in (1, 2)}
    apart = by_day(gone=looks[::2])
    ok(pulled[1].made == apart.made == free.made and pulled[2].made == ["anchors", "a"] and pulled[2].end == "09:30"
       and only(pulled[2], "NOTHING", "adb no longer lists nb"),
       f"by day: a phone that adb misses twice in a row ends the sitting, one short gap of a wireless link does not "
       f"({ {n: (r.made, r.end, r.rows) for n, r in pulled.items()} }; {apart.made})")

    # --- the end of the hours, well before the evening step
    short = by_day(window=dict(weekend, at=["09:00"], until="11:00"))
    over = by_day(window=dict(weekend, at=["09:00"], until="10:30"), slow=1.5)
    ok(short.made == ["anchors", "a", "x"] and short.end == "10:24" and only(short, "OK", "release_by 11:00: not started", "this week: b"),
       f"by day: a list that would end after the hours is not started, a short one behind it still is ({short.made}; {short.end}; {short.rows})")
    ok(over.end == "10:30" and over.made == ["anchors", "a"] and only(over, "NOTHING", "no hours by day for nb at 10:30"),
       f"by day: a list that takes longer than it used to is stopped at the end of the hours ({over.made}; {over.end}; {over.rows})")
    outside = {"weekday": by_day(at=nine - delta(days=1)), "before": by_day(at=nine - delta(minutes=1)),
               "after": by_day(at=saturday.replace(hour=20))}
    ok(all(r.made == [] and only(r, "NOTHING", "no hours by day") for r in outside.values()),
       f"by day: outside the hours nothing starts ({ {k: r.rows for k, r in outside.items()} })")

    # --- the switch: without the hours nothing is taken, and what runs stops at the next look
    def remove(at):
        if at == nine + delta(minutes=30):
            os.unlink(file)

    def spoil(at):
        if at == nine + delta(minutes=30):
            with open(file, "w") as fh:
                fh.write("{")
    off = {"gone": by_day(during=remove), "still gone": by_day(window=None), "unreadable": by_day(during=spoil)}
    broken = by_day(window=None)
    ok(off["gone"].end == "09:30" and off["unreadable"].end == "09:30" and off["still gone"].made == []
       and all(only(r, "NOTHING") and r.steps == [] for r in off.values()) and broken.code == dj.EXIT_CONFIG and only(broken, "CONFIG", file),
       f"by day: without the file of the hours nothing is taken, and what runs stops at once; a file that cannot be read is said "
       f"({ {k: (r.end, r.rows) for k, r in off.items()} }; {broken.rows})")
    hot = by_day(admit=lambda *a, **k: (False, "anchor-thermal", {"anchors": []}))
    ok(hot.made == ["anchors"] and hot.code == 0 and only(hot, "NOTHING", "ABORTED: anchor-thermal"),
       f"by day: a phone too warm to measure is left to the night, and it is no failure ({hot.made}; {hot.code}; {hot.rows})")
    bare = by_day(hold_acquire=lambda *a, **k: None)
    ok(bare.made == [] and only(bare, "NOTHING", "nothing runs without one"), f"by day: without a hold nothing runs ({bare.made}; {bare.rows})")
    dry = by_day(dry=True)
    ok(dry.code == 0 and dry.rows == [] and not dry.held and "auto --only nb" in dry.said and "release_by 2099" in dry.said,
       f"by day: a dry run shows the sitting, takes nothing and writes no line ({dry.rows}; {dry.said[-300:]!r})")

    # --- the file of the hours
    wrong = {"days": dict(weekend, days=["saturday"]), "no days": dict(weekend, days=[]), "at": dict(weekend, at=["9:00"]),
             "in the night": dict(weekend, at=["07:30"]), "after until": dict(weekend, at=["20:00"]),
             "evening": dict(weekend, until="20:01"), "wait": dict(weekend, wait_minutes=11), "no wait": dict(weekend, wait_minutes=True),
             "word": dict(weekend, only="never"), "empty word": dict(weekend, only=None)}
    said = {}
    with nb.on(nine, LOCAL_PATHS=paths):
        for k, v in [(k, {"nb": [v]}) for k, v in wrong.items()] + [("phone", {"other": [weekend]}), ("list", {"nb": weekend}), ("top", [])]:
            hours(v)
            try:
                said[k] = dj.day_hours(nb.schedule) and "taken"
            except ValueError as e:
                said[k] = str(e).replace(file, "")
        hours({"nb": [weekend]})
        good = dj.day_hours(nb.schedule)
        hours({"nb": [dict(weekend, days=["sun", "sat"], only="behind"), dict(weekend, at=["12:00", "10:30"], days=["wed"])]})
        counted = [dj.week_hours(nb.schedule, "nb"), dj.week_hours(nb.schedule, "nb", os.path.join(nb.base, "not-there.json")), dj.week_hours(nb.schedule, "other")]
        three = [dict(weekend, days=["sat"]), dict(weekend, days=["sat"], until="19:00", only="behind"), dict(weekend, days=["sat"], until="18:00", only="release")]
        hours({"nb": three})
        kinds = [dj.day_hours(nb.schedule) == {"nb": three}, [len(w) for w in dj.week_hours(nb.schedule, "nb")]]
        kinds += [[(f"{w[1]:%H}", w[3]) for w in dj.day_windows(nb.schedule, "nb", nine, only)] for only in (None, "release")]
    ok(kinds == [True, [3, 3], [("19", True), ("20", False)], [("18", False)]],
       f"by day: one file has all three kinds of hours, and those that wait for a release are none of the week's ({kinds})")
    ok(counted == [[[2, 34200, False], [5, 39600, True], [6, 39600, True]], [], []], f"by day: the hours of a week, as its count takes them ({counted})")
    ok(good == {"nb": [weekend]} and all(v and v != "taken" for v in said.values()) and "evening step" in said["evening"],
       f"by day: hours that reach into a night, end less than half an hour before the evening step or cannot be read are refused ({said})")

    # --- the evening before: the night's files first, the day's after them, and never in the night's room
    nb.lengths["launches"].update({label("a1"): [3000], label("a2"): [3000], label("x1"): [700]})      # a takes 5 h: b and x have no room at night
    friday = saturday.replace(hour=20, minute=30) - delta(days=1)

    def evening(at, free=40.0, window=weekend, there=(), **patches):
        nb.phone = FakePhone(free)
        nb.stage(*there)
        hours({"nb": window if isinstance(window, list) else [window]})
        code, sent, night = nb.evening(at, LOCAL_PATHS=paths, **patches)
        return [n.split("_")[1] for n, _ in sent], sorted(os.path.basename(f) for f in night), nb.said.getvalue()
    before, thursday = evening(friday), evening(friday - delta(days=1))
    nb.dev["free_floor_gib"] = 15
    tight, bad = evening(friday, free=26.0), evening(friday, window=dict(weekend, days=["x"]))
    one = evening(friday, free=27.5, there=[nb.x])      # room for b only where x's copy lies, and x is expected by day as well
    stays = any("x1" in f for f in nb.phone.files)
    del nb.dev["free_floor_gib"]
    ok(before[0] == ["anchor", "a1", "a2", "b1", "x1"] and thursday[0] == ["anchor", "a1", "a2"]
       and before[1] == thursday[1] == ["night-android-a.cells"] and f"expected by day on {saturday:%F}, after the night's: b, x" in before[2],
       f"evening: before a day with such hours their lists' files go too, after the night's; the night's own list of what stays "
       f"names none of them ({before[:2]}; {thursday[:2]})")
    ok(tight[0][:3] == ["anchor", "a1", "a2"] and "b1" not in tight[0] and bad[0] == ["anchor", "a1", "a2"] and "WARN the hours by day" in bad[2],
       f"evening: the day's files get only the room the night leaves; hours that cannot be read cost the night nothing ({tight[0]}; {bad[0]})")
    runs = [(dj.Part(f, 0, f, kind), 60) for f, kind in (("r", dj.RETAKE), ("n", dj.EXTRA), ("d", dj.EXTRA))]
    days = [p.cells for p in dj.day_plan(runs, [runs[1][0]], [(nine, nine.replace(hour=20), 600)])]
    ok(days == ["d"], f"evening: what the night makes and the retakes are not sent for the day ({days})")
    three = [(dj.Part(f, 0, f, dj.EXTRA), alone * 3600, behind * 3600) for f, alone, behind in (("d1", 2, 1), ("long", 9, 8), ("d2", 2, 1))]
    together, apart = ([p.cells for p in dj.day_plan(three, [], [(nine + delta(hours=a), nine + delta(hours=b), 600) for a, b in w])]
                for w in ([(0, 3)], [(0, 2.5), (3, 4.5)]))
    ok(together == ["d1", "d2"] and apart == ["d1"],
       f"evening: a list behind another one of the same hours needs no anchor phase, the first one of the next hours does; one that is too long is passed over ({together}; {apart})")
    ok(one[0] == ["anchor", "a1", "a2"] and stays, f"evening: no list of the day loses its copies to another one of the same day ({one[0]}; {stays})")

    # --- hours that are kept back: a, b and x take five hours each, so a night or a day holds one of them, eleven hours two
    was = dict(nb.lengths["launches"])
    nb.lengths["launches"].update({label("a1"): [3000], label("a2"): [3000], label("b1"): [6000], label("x1"): [6000]})
    kept, sunday = dict(weekend, days=["sat"], only="behind"), dict(weekend, days=["sun"], at=["09:00"], until="15:00")

    def ran(*cells):
        """The week has admitted sessions of these lists."""
        rows = [{"campaign": dj.campaign_rel(f"2099-01-0{6 + n}-dashboard-v1-nb-{n}", "android"), "platform": "android", "device": "NB",
                 "timestamp": f"2099-01-0{6 + n}T03:00:00Z"} for n in range(len(cells))]
        return {"load_rows": lambda path=None: [dict(r) for r in rows], "load_session_cells": lambda: {r["campaign"]: f for r, f in zip(rows, cells)}}
    eves = {"no loss": evening(friday, window=kept, **ran(nb.a)), "a loss": evening(friday, window=kept),
            "a loss, Sunday": evening(friday, window=[kept, sunday]), "two losses": evening(friday - delta(days=1), window=kept)}
    ok({k: v[0] for k, v in eves.items()} == {"no loss": ["anchor", "b1"], "a loss": ["anchor", "a1", "a2", "b1", "x1"],
                                              "a loss, Sunday": ["anchor", "a1", "a2"], "two losses": ["anchor", "a1", "a2"]}
       and f"expected by day on {saturday:%F}, after the night's: nothing" in eves["no loss"][2]
       and f"expected by day on {saturday:%F}, after the night's: b, x" in eves["a loss"][2],
       f"evening: files go for hours that are kept back only when the nights left and the other hours do not hold every list still open "
       f"({ {k: v[0] for k, v in eves.items()} })")
    days = {"no loss": by_day(window=kept, **ran(nb.a, nb.b)), "the night before lost": by_day(window=kept, **ran(nb.a)),
            "lost, Sunday": by_day(window=[kept, sunday], **ran(nb.a)), "not kept back": by_day(window=dict(weekend, days=["sat"]), **ran(nb.a, nb.b))}
    ok({k: r.made for k, r in days.items()} == {"no loss": [], "the night before lost": ["anchors", "b", "x"], "lost, Sunday": [], "not kept back": ["anchors", "x"]}
       and all(only(days[k], "NOTHING", "these hours are kept back, and the week has time") for k in ("no loss", "lost, Sunday")),
       f"by day: hours that are kept back are left alone while the week has time without them, and taken when a night was lost "
       f"({ {k: (r.made, r.rows) for k, r in days.items()} })")
    nb.lengths["launches"][label("x1")] = [16000]       # x takes more than any night or day has
    with open(os.path.join(nb.base, "sent-ahead-nb.json"), "w") as fh:
        json.dump({"night": "x", "key": "nb", "short": [{"cells": nb.b, "free": 1.0, "needs": 2.0, "evenings": 1}]}, fh)
    never = by_day(window=kept, **ran(nb.a))
    ok(never.made == [] and only(never, "NOTHING", "kept back"),
       f"by day: a list that is too long for every hour, and one without room on the phone, take no hours that are kept back ({never.made}; {never.rows})")
    nb.lengths["launches"] = was

    # --- a stop with a real process: over on this computer and on the phone, the hold still the job's until it goes back
    nb.phone = FakePhone()
    told = []

    def adb(cmd, timeout=60, **k):
        if cmd[-1].startswith("kill "):
            told.append((cmd[-1], phone_line_names(nb.dev["hold"])))
        return 0, ("" if told else "shell 4242 1 0 0 0 0 R litert_lm_main\n") if cmd[-1] == "ps -A" else ""

    def phone_line_names(path):
        return dj.phone_line.names_pid(path, os.getpid())
    with open(nb.dev["hold"], "w") as fh:
        json.dump({"pid": os.getpid(), "script": "x"}, fh)
    h = dj.PhoneHold(nb.schedule["hold_cli"], nb.dev["hold"], [nb.dev["hold"]])
    pid = os.path.join(nb.base, "run.pid")
    hours({"nb": [weekend]})
    with nb.on(nine, LOCAL_PATHS=paths, line_waiting=lambda d: a_program, sh=adb, WATCH_POLL_S=0.2, ENGINE_END_S=0.3):
        h.day = dj.DayTurn(nb.schedule, "nb")
        t0 = time.time()
        try:
            dj.run_on_phone(h, ["sh", "-c", f"echo $$ > {pid}; sleep 60"], dict(os.environ, BENCH_ANDROID_SERIAL="NB"), timeout=start_s(30))
            end = "ran on"
        except dj.DayOver as e:
            end = str(e)
    ok(dj.DAY_WAITS in end and time.time() - t0 < start_s(30) and not dj.phone_line.pid_alive(int(open(pid).read()))
       and told == [("kill -TERM 4242", True)] and phone_line_names(nb.dev["hold"]),
       f"by day: a stopped run is over on this computer and its engine on the phone, before the phone goes back ({end}; {told})")
    os.unlink(nb.dev["hold"])

    # --- the plists: one per phone with hours by day on this computer, on its days only
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        real = json.load(fh)
    template = open(dashboard_plists.TEMPLATE, encoding="utf-8").read()
    hours({"pixel8a": [dict(weekend, at=["12:00", "09:00"])], "s26": []})
    with mock.patch.object(dj, "LOCAL_PATHS", paths):
        with_hours = dashboard_plists.render(real, template, "/r", "/h")
    without = dashboard_plists.render(real, template, "/r", "/h")
    more = {k: plistlib.loads(v.encode()) for k, v in with_hours.items() if k not in without}
    times = [{"Weekday": d, "Hour": t, "Minute": 0} for d in (6, 0) for t in (9, 12)]
    ok(list(more) == ["com.edge-llm-bench.dashboard-v1.pixel8a.day"] and {k: with_hours[k] for k in without} == without
       and [(p["StartCalendarInterval"], p["ProgramArguments"][2].endswith("auto --only pixel8a --by-day")) for p in more.values()] == [(times, True)],
       f"plists: a firing by day for a phone with such hours, on those weekdays only (launchd counts Sunday as 0); the others stay as they are ({more})")


def window_cases(tmp, dj):
    """Every part of a phone's week ends by its release_by from its firing's first slot, or no night ever runs it: the
    iPhone's by the hours the schedule expects (whole_weeks uses the Android planning fixtures)."""
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        schedule = json.load(fh)
    dev = schedule["devices"]["iphone18pro"]
    start = min(datetime.datetime.strptime(t, "%H:%M") for t in dj.slot_times(schedule, "iphone18pro"))
    room = (datetime.datetime.strptime(dev["release_by"], "%H:%M") - start).total_seconds() / 3600
    hours = {p["tag"]: p.get("expected_hours", dev["expected_hours"]) for p in dj.device_parts(dev)}
    ok(hours and max(hours.values()) <= room,
       f"week: every part of the iPhone 18 Pro ends by {dev['release_by']} from {start:%H:%M} ({room:g} h; {hours})")


def pinned_tree(tmp, name):
    """The cells files with the pinned releases alone -> the tree they are in. The real ones, but for the phones' lines
    of a newer LiteRT-LM or llama.cpp while one runs beside it."""
    import pin_bump
    tree = Path(tmp) / name
    shutil.copytree(os.path.join(ROOT, "matrices"), tree / "matrices")
    for path in (tree / "matrices").glob("*.cells"):
        source = path.read_bytes().decode("utf-8")
        text, _ = pin_bump.without_beside(source, "v999.0.0")
        text = "".join(ln for ln in text.splitlines(keepends=True) if ln.split()[:2] != ["android", "llama.cpp"]
                       or not re.search(r"\sbeside=", ln.partition("#")[0]))
        if text != source:
            path.write_bytes(text.encode("utf-8"))
    return tree


def released_tree(tmp, name):
    """The cells files with a newer LiteRT-LM release beside the pinned one, as scripts/version_trigger.py queues it with
    fixture lengths (synthetic for the two Pixels, recorded for the other phones) -> (the tree they are in, {phone: what the request says of it})."""
    import version_trigger
    tree, tag = pinned_tree(tmp, name), "v99.0.0"
    for path, change in (("android/engine-pins.json", None), ("environment.lock.json", None),
                         ("ops/dashboard-v1/schedule.json", None)):
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
            data = change or json.load(fh)
        if path.startswith("android/"):
            builds, pin = data["litert-lm"], data["android_pins"]["litert-lm"]
            for kind in ("", "-pregpu"):
                entry = json.loads(re.sub(r"[0-9a-f]{64}", lambda m: hashlib.sha256((tag + m[0]).encode()).hexdigest(),
                                          json.dumps(builds[pin + kind])))
                builds[tag + kind] = dict(entry, engine_version=tag)
        (tree / path).write_text(json.dumps(data), encoding="utf-8")
    with open(os.path.join(ROOT, "scripts", "testdata", "phone-week.json"), encoding="utf-8") as fh:
        lengths = json.load(fh)["lengths"]
    return str(tree), version_trigger.queue_twins(tree, "litert-lm", tag, pin, "2099-01-04", tree, lengths)[-1]


def for_now_cases(tmp, dj):
    """schedule.json `for_now`: a change of a phone's week that ends by itself (docs section 15)."""
    print("--- a change of the week for some days: what it may say, what it changes, and when it is over")
    D = datetime.datetime
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        real = json.load(fh)
    plain = {k: v for k, v in real.items() if k != "for_now"}
    new = {"cells": "matrices/dashboard-llama-thinkoff-android.cells", "tag": "new", "expected_hours": 1.0}
    week = dict(plain, for_now={"until": "2099-01-11T12:00", "devices": {"s26": {
        "set": ["t"], "first": [dict(new, instead_of=["native-b1"], env={"X": "1"}), "npu", "b2"], "rests": {"stress": "not now"}}}})
    s26 = plain["devices"]["s26"]
    dj.check_for_now(week)
    dj.check_for_now(real)
    during, after = dj.schedule_at(week, D(2099, 1, 11, 11, 59)), dj.schedule_at(week, D(2099, 1, 11, 12))
    dev, tags = during["devices"]["s26"], list(dj.tagged_lists(s26))
    cut = ["qwen06", "qwen17", "e2b", "qwen4b-short", "qwen4b-long"]
    others = [t for t in tags if t not in ("t", *cut, "b2", "npu", "native-b1", "stress")]
    ok(list(dj.tagged_lists(dev)) == ["t", "new", "npu", "b2", *cut, *others]
       and [e["tag"] for e in dev["extra_cells"] if e.get("every_week")][:8] == ["new", "npu", "b2", *cut]
       and "for_now" not in during and during["devices"]["pixel8a"] == plain["devices"]["pixel8a"]
       and after == plain and dj.schedule_at(plain, D.now()) is plain and dj.schedule_at(during, D.max) == during
       and week["devices"] == plain["devices"],
       f"for_now: a firing that begins before `until` has the lists of `first`, then the halves that left the set, then the "
       f"others; one that begins at that minute has the standing week, word for word ({list(dj.tagged_lists(dev))})")
    ok(dj.resting_words(dev) == "native-b1 rests until 01-11 12:00: its rows are in new; stress rests until 01-11 12:00: not now"
       and dj.resting_words(s26) == "", f"the lists that rest are named with the reason ({dj.resting_words(dev)})")
    # a standing week written ahead: the lists it takes away stay in the change's `week`, and until its end nothing is new
    ahead = {k: v for k, v in s26.items() if k != "in_parts"}
    gone = [e for e in ahead["extra_cells"] if not e.get("every_week")][:2]
    ahead["extra_cells"] = [e for e in ahead["extra_cells"] if e not in gone]
    change = {"set": ["t"], "first": ["npu1k-qwen06"], "rests": {"stress": "not now"}}
    now, then = (dict(plain, devices=dict(plain["devices"], s26=one), for_now={"until": "2099-01-11T12:00", "devices": {"s26": c}})
                 for one, c in (({k: v for k, v in s26.items() if k != "in_parts"}, change),
                                (dict(ahead, split=ahead["split"][1:], in_parts=s26["in_parts"]),
                                 dict(change, week={"split": ahead["split"], "extra_cells": gone}))))
    dj.check_for_now(then)
    ok(dj.schedule_at(now, D(2099, 1, 11, 11, 59)) == dj.schedule_at(then, D(2099, 1, 11, 11, 59))
       and dj.schedule_at(then, D(2099, 1, 11, 12))["devices"]["s26"] == dict(ahead, split=ahead["split"][1:], in_parts=s26["in_parts"]),
       "for_now: with `week` a new standing week begins when the change ends, and until then each list is the one it was")
    # a list that has no row for the phone but the anchor is out of its week, its half too, and named; the other phones keep it
    bare = {t: os.path.join(tmp, f"no-row-android-{t}.cells") for t in "hz"}
    for path in bare.values():
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("android llama.cpp m/x-GGUF short-chat anchor=1 runs=3 file=x.gguf\n"
                     "android llama.cpp m/y-GGUF short-chat file=y.gguf exclude-on=s26:too-large\n")
    lists = dict(plain, devices={k: dict(d, split=[*d.get("split", []), {"cells": bare["h"]}], extra_cells=[*d["extra_cells"], {"cells": bare["z"]}])
                                 if k in ("s26", "pixel8a") else d for k, d in plain["devices"].items()})
    left = {k: dj.schedule_at(lists, D(2099, 1, 8))["devices"][k] for k in ("s26", "pixel8a")}
    ok([{"h", "z"} <= set(dj.tagged_lists(left[k])) for k in ("s26", "pixel8a")] == [False, True]
       and not {"h", "z"} & set(dj.tagged_lists(left["s26"])) and dj.tagged_lists(left["s26"]) == dj.tagged_lists(plain["devices"]["s26"])
       and dj.resting_words(left["s26"]) == "h left out: it has no row for this phone; z left out: it has no row for this phone"
       and dj.resting_words(left["pixel8a"]) == "",
       f"a list without a row for a phone is out of its week and the ledger says so ({dj.resting_words(left['s26'])})")
    # an entry that waits for a build is not in the week while no row of its file names that build, and the list it stands for is
    gpu = dict(new, tag="gpu", cells="matrices/dashboard-llama-thinkoff-android.cells", instead_of=["native-b1"])
    copy = os.path.join(tmp, "waits.cells")
    seen = {}
    for name, build in (("before", "b8"), ("after", "b9")):
        with open(copy, "w", encoding="utf-8") as fh:
            fh.write(f"android llama.cpp m/x-GGUF short-chat file=x.gguf engine-build={build}\n")
        entry = dict(gpu, cells=copy, waits_for="b9")
        waits = dict(plain, for_now={"until": "2099-01-11T12:00", "devices": {"s26": {"set": ["t"], "first": [entry, "npu"]}}})
        dj.check_for_now(waits)
        there = dj.schedule_at(waits, D(2099, 1, 8))["devices"]["s26"]
        seen[name] = ["gpu" in dj.tagged_lists(there), "native-b1" in dj.tagged_lists(there), dj.resting_words(there)]
    ok(seen == {"before": [False, True, "gpu waits: no row of it names b9"], "after": [True, False, "native-b1 rests until 01-11 12:00: its rows are in gpu"]},
       f"waits_for: the list is in the week from the moment a row of its file names the build, until then the one it stands for runs ({seen})")
    sessions = [(D(2099, 1, 6, 5).astimezone(), "c1")]
    left = dj.plan_left(during, dev, sessions, {"c1": s26["split"][0]["cells"]}, D(2099, 1, 5).astimezone())
    ok(left["set"] is None and left["extras"][:3] == [new["cells"], *(dj.tagged_lists(s26)[t]["cells"] for t in ("npu", "b2"))],
       "the plan of a night takes them in this order")

    bad = []
    phone = lambda **change: {"devices": {"s26": change}}
    for what, change in (
            ("until with a day alone", {"until": "2099-01-11"}), ("no until", {"until": None}),
            ("until with a zone", {"until": "2099-01-11T12:00Z"}), ("a key nobody knows", {"untill": "x"}), ("no device", {"devices": {}}),
            ("an unknown phone", {"devices": {"s27": {}}}), ("a phone in parts", {"devices": {"iphone18pro": {}}}),
            ("a phone's key nobody knows", phone(extra=[])), ("a list the week does not have", phone(first=["zz"])),
            ("a half that stays in the set", phone(first=["qwen06"])), ("a set of nothing", phone(set=[])), ("a set of an extra file", phone(set=["npu"])),
            ("a cells file that is not there", phone(first=[dict(new, cells="matrices/none.cells")])),
            ("a new list with no tag", phone(first=[{k: v for k, v in new.items() if k != "tag"}])),
            ("a new list with no hours", phone(first=[{k: v for k, v in new.items() if k != "expected_hours"}])),
            ("a tag the week has", phone(first=[dict(new, tag="npu")])), ("a file the week has", phone(first=[dict(new, cells=s26["split"][0]["cells"])])),
            ("a list twice", phone(first=["npu", "npu"])), ("env with a number", phone(first=[dict(new, env={"GATE_RETRY": 0})])),
            ("again a list that rests", phone(again=["npu"], rests={"npu": "x"})), ("again no list of the phone", phone(again=["zz"])),
            ("instead of nothing", phone(first=[dict(new, instead_of=["zz"])])), ("waiting for no build", phone(first=[dict(new, waits_for=1)])),
            ("instead of a list that runs, while it waits", phone(first=["native-b1", dict(new, instead_of=["native-b1"], waits_for="b9")])), ("a list that rests and runs", phone(first=["npu"], rests={"npu": "x"})),
            ("a rest with no word", phone(rests={"npu": ""})), ("a week with no half", phone(week={"extra_cells": [new]})),
            ("a week with no hours", phone(week={"split": s26["split"], "timeout_hours": 0})), ("a week of a file that is not there", phone(week={"split": [{"cells": "matrices/none.cells"}]})),
            ("a list the week before did not have", phone(week={"split": s26["split"][:1]}, first=["qwen06"]))):
        try:
            dj.check_for_now(dict(plain, for_now={"until": "2099-01-11T12:00", "devices": {"s26": {}}, **change}))
            bad.append(f"{what}: passed")
        except ValueError as e:
            if not str(e).startswith("for_now: "):
                bad.append(f"{what}: {e}")
        except Exception as e:   # noqa: BLE001 — any other error is a crash of the check
            bad.append(f"{what}: {type(e).__name__} {e}")
    broken = os.path.join(tmp, "schedule-bad-for-now.json")
    with open(broken, "w", encoding="utf-8") as fh:
        json.dump(dict(plain, for_now={"until": "soon", "devices": {"s26": {}}}), fh)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "dashboard_job.py"), "auto", "--only", "s26", "--dry-run",
                        "--schedule", broken], capture_output=True, text=True, timeout=120)
    ok(not bad and r.returncode == dj.EXIT_CONFIG and "for_now: until" in r.stderr,
       f"for_now: whatever is wrong in it is refused with a word, by the job too (exit {r.returncode}); {bad}")

    # again: a list that has run this week is left once more when lines of a newer release came into it, and only then
    base, camp = os.path.join(tmp, "again"), "results/raw/c1"
    os.makedirs(os.path.join(base, camp, "app-path-android"))
    row = "android llama.cpp m/x-GGUF short-chat file=x.gguf"
    path = os.path.join(base, "x.cells")
    phone8 = dict(plain["devices"]["pixel8a"], split=[{"cells": path}], extra_cells=[])
    dev8 = dj.schedule_at(dict(plain, devices=dict(plain["devices"], pixel8a=phone8), for_now={
        "until": "2099-01-11T12:00", "devices": {"pixel8a": {"again": {dj.run_tag(path, {}): "2099-01-08T12:00"}}}}),
        D(2099, 1, 9))["devices"]["pixel8a"]
    sessions8, monday8 = [(D(2099, 1, 7).astimezone(), camp)], D(2099, 1, 5).astimezone()
    before = (D(2099, 1, 6).astimezone(), "results/raw/c0")
    twice, late, since = [*sessions8, before], [(D(2099, 1, 9).astimezone(), camp)], [(D(2099, 1, 9).astimezone(), camp), before]
    got, before8, line = [], [], f"{row}\n{row} engine-build=b9 beside=b9"
    for text, made, capture in ((row, sessions8, None), (f"{line} exclude-on=s26:x", sessions8, None), (line, twice, None),
                                (line, late, None), (line, since, None), (f"{line} exclude-on=pixel8a:x", sessions8, None),
                                (line, sessions8, "llama.cpp_m_x-GGUF_short-chat__besideb9_2099_run1.json")):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        if capture:
            open(os.path.join(base, camp, "app-path-android", capture), "w").close()
        with mock.patch.object(dj, "ROOT", base):
            left8 = [dj.plan_left(plain, d, made, {c: path for _, c in made}, monday8) for d in (dev8, phone8)]
            got.append([bool(x["set"]) for x in left8])
            before8.append([bool(x.get("first")) for x in left8])
    ok(got == [[False, False], [True, False], [True, False], [True, False], [False, False], [False, False], [False, False]],
       f"again: a list that has run is left once more when it has a line of a newer release for this phone that no session has a "
       f"capture of: after one session or two before the moment, or after the week's only one, not after a later second one "
       f"({got}: with again, without)")
    ok(not any(change for change, _ in before8), f"for_now names the order: no list goes before the others for a newer release ({before8})")
    got = {}
    for cause in (dj.beside_guard.NO_TURN, dj.beside_guard.NO_WEEK, dj.beside_guard.NO_ROOM):
        os.makedirs(os.path.join(base, "results/raw", cause))
        with open(os.path.join(base, "results/raw", cause, "SESSION.json"), "w", encoding="utf-8") as fh:
            json.dump({"skipped": [f"CELL_LEFT_OUT llama.cpp m/x-GGUF short-chat beside=b9 cause={cause} launches=0 build=b9"]}, fh)
        with mock.patch.object(dj, "ROOT", base):
            made = [(sessions8[0][0], f"results/raw/{cause}")]
            got[cause] = bool(dj.plan_left(plain, dev8, made, {c: path for _, c in made}, monday8)["set"])
    ok(list(got.values()) == [False, False, True], f"again: not once more when the week's turns left the lines out, so that every list has its night ({got})")

    # the job itself, as far as its choice of the phone
    got = {}
    for name, until in (("held", "2099-01-11T12:00"), ("over", "2020-01-01T00:00")):
        path = os.path.join(tmp, f"schedule-for-now-{name}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(dict(week, for_now=dict(week["for_now"], until=until)), fh)
        chose = mock.Mock(return_value=(None, None, []))
        with mock.patch.object(dj, "resolve_device", chose), contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
                sys, "argv", ["dashboard_job.py", "auto", "--only", "s26", "--dry-run", "--no-post", "--schedule", path]):
            dj.main()
        got[name] = list(dj.tagged_lists(chose.call_args_list[0].args[0]["devices"]["s26"]))
    ok(got["held"] == list(dj.tagged_lists(dev)) and got["over"] == tags,
       f"the job chooses with the change while it holds and with the standing week after it ({got['held'][:4]}, {got['over'][:4]})")

    # where a run goes that a sitting did not start: the last firing of the week leaves nothing for "later this week"
    words = [dj.later_words(real, "s26", D(2026, 12, d, h, 40)) for d, h in ((27, 3), (27, 5), (26, 5))]
    ok(words == ["left for a later firing this week", "not this week", "left for a later firing this week"],
       f"the last night of the week says that a list does not run this week, any other that a later firing takes it ({words})")


def protocol_rows(dj, cells, key):
    """{(arm, model file, engine build, task)} of a cells file's payload rows on the phone `key`, the session anchor and the
    lines of a newer release (beside=) left out."""
    import run_campaign as rc
    return {(rc.arm_of(c), c["opts"].get("file", c["model_id"]), c["opts"].get("engine-build", ""), c["task"])
            for c in rc.parse_cells(os.path.join(ROOT, cells))[1] if key not in rc.exclude_on(c) and "beside" not in c["opts"]}


# rows that stand in two lists of the three nights, each with its reason: two engines are compared on a phone's CPU only within one set of runs
IN_TWO_LISTS = {"pixel8a": {"litert-lm-gpu Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm": "tracked3 shares it with a in every week, and gpu-text stands in for a"}}


def npu_partners(rows):
    """The GPU rows of a list (protocol_rows) that stand beside an NPU row of the same file and task: its partners, measured
    in its session. The builds may differ. Some Galaxy S26 GPU rows use a newer build than the pinned NPU release."""
    npu = {(arm.removesuffix("-npu"), name, task) for arm, name, _, task in rows if arm.endswith("-npu")}
    return {row for row in rows if row[0].endswith("-gpu") and (row[0].removesuffix("-gpu"), row[1], row[3]) in npu}


def both_engines(cells, key):
    """Whether a list compares something on the phone `key`: it has LiteRT-LM and llama.cpp for one task at one place of compute,
    or two builds of one engine (beside=)."""
    import run_campaign as rc
    has = collections.defaultdict(set)
    for c in rc.parse_cells(os.path.join(ROOT, cells))[1]:
        if key not in rc.exclude_on(c):
            has[c["opts"].get("backend", "cpu"), c["task"]].add(c["runtime"])
            if c["opts"].get("beside"):
                return True
    return any({"litert-lm", "llama.cpp"} <= engines for engines in has.values())


def turns_case(tmp, dj):
    """A row that is run again after the last round has no other engine beside it, so a list in which two engines or two builds are
    compared runs no row again (GATE_RETRY 0): on every phone, in the standing week and in a change of it. The job reads it from the
    rows (turns_env), so a program that writes a newer release's line into a list changes nothing else. The halves of the weekly set
    and the monthly lists too; and each run gets the rest of its list's env, whatever kind of list it is."""
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        schedule = json.load(fh)

    def runs(schedule, tag=None, word=None):
        """{(phone, tag, time): (compared, the entry's word, whether the run goes without re-runs)} of all lists or of `tag` alone; `word`:
        in the place of the entry's own."""
        out = {}
        for key, dev in schedule["devices"].items():
            if dev.get("platform") != "android":
                continue
            for at in (datetime.datetime.min, datetime.datetime.max):
                now = dj.schedule_at(schedule, at)["devices"][key]
                for t, e in [*dj.tagged_lists(now).items(), *((m["tag"], m) for m in now.get("monthly") or [])]:
                    if tag not in (None, t):
                        continue
                    env = dict(dj.list_env(now, e["cells"]), A="1", **({"GATE_RETRY": word} if word else {}))
                    got = dj.turns_env(key, now, e["cells"], env, {"A": "1"})
                    out[key, t, f"{at:%Y}"] = (both_engines(e["cells"], key), env.get("GATE_RETRY"), got.get("GATE_RETRY") == "0")
                    if got.pop("GATE_RETRY", "0") != "0" or got != {k: v for k, v in env.items() if k != "GATE_RETRY"}:
                        out[key, t, f"{at:%Y}"] = ("the rest of the environment is not the same", env, got)
        return out
    with contextlib.redirect_stdout(io.StringIO()) as said:
        now, blank = runs(schedule), runs(schedule, word="1")
    # a word is not needed. One that says 1 where two are compared is a mistake; a 0 that stays when a newer release's lines
    # have gone does no harm (the job runs a flagged row again), and it must not stop the program that took them out
    wrong = sorted(" ".join(k) for k, (two, word, off) in now.items() if off != two or two and word not in (None, "0"))
    wrong += sorted(" ".join(k) + " without its word" for k, (two, _, off) in blank.items() if off != two)
    off = collections.defaultdict(set)
    for (key, tag, _), (two, *_) in now.items():
        if two:
            off[key].add(tag)
    ok(len(off) >= 3 and all(any(t.startswith("tracked") for t in tags) for tags in off.values()) and not wrong,
       f"the lists that compare two engines or two builds, and no others, run no row again after the last round, whatever their entry says "
       f"({'; '.join(f'{k}: {len(t)} lists' for k, t in off.items())}; wrong {wrong})")

    # a list of one engine that gets the line of a newer release, as the program that follows the releases writes it
    entry = dj.tagged_lists(dj.schedule_at(schedule, datetime.datetime.max)["devices"]["s26"])["native-b2"]
    with open(os.path.join(ROOT, entry["cells"]), encoding="utf-8") as fh:
        text = [ln for ln in fh.read().splitlines() if " beside=" not in ln]
    row = next(ln for ln in text if ln.startswith("android litert-lm ") and "backend=cpu" in ln)
    got = {}
    for name, lines in (("as it is", text), ("with the line", [*text, f"{row} engine-build=v99.0.0 beside=v99.0.0"])):
        path = os.path.join(tmp, f"turns-{len(got)}.cells")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        there = json.loads(json.dumps(schedule).replace(json.dumps(entry["cells"]), json.dumps(path)))
        with contextlib.redirect_stdout(io.StringIO()) as said:
            got[name] = [set(runs(there, "native-b2", word).values()) for word in (None, "0", "1")], said.getvalue().count("its entry says GATE_RETRY=")
        gone = dj.turns_env("s26", there["devices"]["s26"], path, {dj.beside_guard.ENV: json.dumps({"litert-lm/v99.0.0": {"cause": "crashed"}})}, {})
        got[name] += (gone.get("GATE_RETRY"),)
    own = (entry.get("env") or {}).get("GATE_RETRY")
    want = {name: ([{(two, own, two)}, {(two, "0", two)}, {(two, "1", two)}], times) for name, two, times in (
        ("as it is", False, 2 * (1 + (own == "0"))), ("with the line", True, 2 * (1 + (own == "1"))))}
    ok({n: g[:2] for n, g in got.items()} == want and {g[2] for g in got.values()} == {None},
       f"native-b2 with the line of a newer release runs no row again, whatever its entry says, and without the line it does; so does the one "
       f"whose release is left out of the run. An entry that says something else is named ({got}; {want})")
    # one engine with a newer release that the run leaves out. The phone's runner gives a llama.cpp build a name of its own
    lla = "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file=Qwen3-0.6B-Q4_K_M.gguf"
    path = os.path.join(tmp, "turns-llama.cells")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"{lla}\n{lla} engine-build=b99999 beside=b99999\n")
    got = {}
    for key, dev in schedule["devices"].items():
        if dev.get("platform") == "android":
            named = {dj.beside_guard.build_of(c) for c in dj.on_phone(dj.load_cells(path), dev)} - {None}
            env = {dj.beside_guard.ENV: json.dumps({b: {"cause": "crashed"} for b in named})}
            got[key] = [dj.turns_env(key, dev, path, e, {}).get("GATE_RETRY") for e in ({}, env)]
    ok(len(got) >= 3 and set(map(str, got.values())) == {"['0', None]"},
       f"a list of llama.cpp and its newer release runs no row again, and again as ever when the run leaves the release out ({got})")
    # The rotation reads the list again. It has to leave out the phone's build by the same name as the runner.
    phone = {"identifier": "one", "platform": "android", "extra_cells": [{"cells": path, "expected_hours": 1}]}
    args = argparse.Namespace(cells=None, beside_turns={})
    info = {"beside_space": (True, {}, {}), "beside_here": {path}}
    with mock.patch.dict(dj.phone_runner().phone_settings.LLAMA_CPU, {"one": {"file": "snapdragon"}}):
        stages = dj.hold_eta.plan_stages([("matrix", path, "one")], phone, "one", {"stages": {}})
        sitting = dj.hold_eta.Sitting([dj.hold_eta.Stage("matrix", "anchor", "anchor", rows=[]), *stages])
        room = dj.pinned_need(sitting, path)[1] + dj.hold_eta.GATE_RESERVE_S
        dj.beside_rotation({}, "one", phone, args, info, [sitting], room, room, datetime.datetime(2099, 1, 11), ran=set())
    ok(info.get("beside_rest") == {path: {"llama.cpp/b99999-snapdragon": dj.beside_guard.NO_WEEK}}
       and len(stages[0].rows) == 1, f"the turn that has no time leaves out this phone's file of the release ({info})")
    # Three pinned lists fit. The first list with its new lines takes the time of two.
    end = datetime.datetime(2000, 1, 2, 8)
    info = {"beside_space": (True, {}, {}), "beside_here": {path, "b", "c", "d"}}
    sitting.stages.extend(dj.hold_eta.Stage("matrix", f, f, expected=3600) for f in "bcd")

    def need(s, f):
        return 0, 7200 if f == path and any(r.beside for r in s.stages[1].rows) else 3600
    with mock.patch.object(dj, "first_need", need), mock.patch.object(dj.hold_eta, "ran_so", return_value=True):
        dj.rotation_of({}, "one", phone, args, info, [sitting], 12000, 12000, end, ran=set(), current=path)
    kept = end.timestamp() - info["beside_end"][0]
    ok(kept == 3600 + dj.hold_eta.GATE_RESERVE_S + dj.hold_eta.CAP_WAIT_S,
       f"the runner leaves time for one more list after the first numbers ({kept} s)")
    # Two lists behind them fit, a long and a short one. The plan gives the long one up; the runner must not keep its time all the same.
    lengths = {path: 7200, "b": 7200, "c": 7200, "d": 3600}
    info = {"beside_space": (True, {}, {}), "beside_here": {path, "b", "c", "d"}}
    with mock.patch.object(dj, "first_need", lambda s, f: (0, 14400 if f == path and any(r.beside for r in s.stages[1].rows) else lengths[f])), \
            mock.patch.object(dj.hold_eta, "ran_so", return_value=True):
        dj.rotation_of({}, "one", phone, args, info, [sitting], 19200, 19200, end, ran=set(), current=path)
    kept = end.timestamp() - info["beside_end"][0]
    ok(info["beside_rest"] == {} and round(kept) == 19200 - 15840,
       f"first numbers have the time in the run that the plan gave them, and a tenth more ({kept} s, {info['beside_rest']})")
    with mock.patch.object(dj.side_by_side, "in_turns", side_effect=ImportError("no names")), contextlib.redirect_stdout(io.StringIO()) as said:
        s26 = schedule["devices"]["s26"]
        rough = [dj.turns_env("s26", s26, f, {**e, "A": "1"}, {"A": "1"}) for f, e in (
            (os.path.join(tmp, "turns-0.cells"), {}), (os.path.join(tmp, "turns-1.cells"), {}), (dj.tagged_lists(s26)["tracked1"]["cells"], {}), (path, {}), (path, env))]
    ok([r.get("GATE_RETRY") for r in rough] == [None, "0", "0", "0", None] and "its models have no names (ImportError: no names)" in said.getvalue(),
       f"a list whose models have no names is told by its engines and the newer release's lines ({rough}; {said.getvalue().splitlines()[:1]})")


def turns_run_cases(tmp, dj):
    """The same in a sitting: what the runner gets, and what a list that its limit ended leaves for later."""
    print("--- a list that compares two builds runs no row again")
    nb = NightBench(tmp, dj, "turns")
    night, seen = datetime.datetime(2099, 1, 5, 2), {}
    one = next(ln for ln in Path(nb.x).read_text().splitlines() if ln and not ln.startswith("#") and "anchor=1" not in ln)
    two = [one, f"{one} engine-build=b9 beside=b9"]

    def sit(entry_word, code=0, **files):
        """{list: (GATE_RETRY of its run, whether its rows are asked for a re-run that is still owed)}"""
        for name, lines in files.items():
            Path(getattr(nb, name)).write_text("\n".join(lines) + "\n")
        nb.stage(nb.anchors, nb.a, nb.b, nb.x)
        extra = next(e for e in nb.dev["extra_cells"] if e["cells"] == nb.x)
        extra.pop("env", None)
        if entry_word:
            extra["env"] = {"GATE_RETRY": entry_word, "OTHER": "1"}
        nb.runs = {"x": code, "a": code}
        got, asked = {}, {}

        def run(cells, platform, camp, env, *args, **kwargs):
            got[cells] = env.get("GATE_RETRY"), env.get("OTHER")
            return nb.run(cells, platform, camp, env, *args, **kwargs)
        nb.fire(night, run_matrix=run, rows_not_run=lambda rel, f, *args: asked.update({f: not args[-1]}) or [])
        return {n: (*got.get(f, ("did not run",)), asked.get(f)) for n, f in (("a", nb.a), ("x", nb.x))}
    seen["one build"] = sit(None, x=[one])
    seen["two builds"] = sit(None, x=two)
    seen["two, the entry says 1"] = sit("1")
    seen["two, ended by the limit"] = sit(None, code=124)
    seen["one, the entry says 0"] = sit("0", x=[one], a=two)
    ok(seen == {"one build": {"a": (None, None, False), "x": (None, None, False)},
                "two builds": {"a": (None, None, False), "x": ("0", None, False)},
                "two, the entry says 1": {"a": (None, None, False), "x": ("0", "1", False)},
                "two, ended by the limit": {"a": (None, None, True), "x": ("0", None, False)},
                "one, the entry says 0": {"a": ("0", None, False), "x": (None, "1", False)}},
       f"the runner gets GATE_RETRY=0 for a list with two builds of a row, a half or an extra file, by its rows alone; a list without re-runs "
       f"owes none when its limit ends it, one of a single build does ({seen})")


def native_hours_case(tmp, dj):
    """Check expected_hours for the S26 native lists against scripts/testdata/native-row-seconds.json,
    including the runner's rounds, order and rests. A weekly list can allow extra time for block re-runs.
    The hours are those of the pinned rows: lines of a newer release (beside=) come and go without them. What the job takes
    for a list that has such lines and no length on record has to hold them all the same."""
    import run_campaign as rc
    with open(os.path.join(ROOT, "scripts", "testdata", "native-row-seconds.json"), encoding="utf-8") as fh:
        seconds = json.load(fh)["phones"]
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        schedule = json.load(fh)
    said, wrong, beside = [], [], []
    for key, known in seconds.items():
        plans = [dj.schedule_at(schedule, at)["devices"][key] for at in (datetime.datetime.min, datetime.datetime.max)]
        for tag, e in {t: e for plan in plans for t, e in dj.tagged_lists(plan).items() if t.startswith("native-")}.items():
            anchors, payload, _ = rc.parse_cells(os.path.join(ROOT, e["cells"]))
            payload = [c for c in payload if key not in rc.exclude_on(c)]
            lack = {f"{rc.arm_of(c)} {c['opts']['file']}" for c in payload} - set(known)
            if lack:
                wrong.append(f"{key} {tag}: {', '.join(sorted(lack))} has no seconds")
                continue

            def took(rows):
                total, before = 0.0, rc.own_rest(anchors[-1])
                for _, _, _, c in rc.payload_schedule(rows):
                    total += rc.rest_before(c, before)[0] + (rc.launch_cooldown(c) if c["runtime"] == "llama.cpp" else 0)
                    total += known[f"{rc.arm_of(c)} {c['opts']['file']}"]["seconds"]
                    before = rc.own_rest(c)
                return total
            pinned = [c for c in payload if "beside" not in c["opts"]]
            if len(pinned) < len(payload):
                sitting = dj.hold_eta.Sitting()
                sitting.stages = dj.hold_eta.plan_stages([("matrix", e["cells"], tag)], schedule["devices"][key], key, dict.fromkeys(
                    ("launches", "stages", "leads", "rounds", "made", "stopped"), {}), root=ROOT)
                takes, needs = sitting.start_length(sitting.stages[0]) / 3600, took(payload) / 3600
                beside.append(f"{key} {tag} {takes:.2f} h of {needs:.2f}")
                if takes < 0.98 * needs:
                    wrong.append(f"{key} {tag}: with the lines of a newer release the job takes {takes:.2f} h, {needs:.2f} h reckoned")
            total = took(pinned)
            if total:
                ratio, most = e["expected_hours"] * 3600 / total, 1.25 if (e.get("env") or {}).get("GATE_RETRY") == "0" else 2.2
                said.append(f"{key} {tag} {e['expected_hours']} h of {total / 3600:.2f}")
                if not 0.98 <= ratio <= most:
                    wrong.append(f"{key} {tag}: {e['expected_hours']} h written, {total / 3600:.2f} h reckoned")
    ok(len(said) >= 4 and all(row.startswith("s26 ") for row in said) and not wrong, f"the hours of the 1,024 / 256 lists hold what their rows took on record ({'; '.join(wrong or said)}"
       f"{'; with lines of a newer release: ' + '; '.join(beside) if beside else ''})")


def week_time_case(tmp, dj):
    """The weekly lists of each phone, by fixture lengths and scheduled hours: whether the week has time for all of them. A list
    more, or a longer one, can make this red: then the week it names needs a list less, or more hours by day."""
    with open(os.path.join(ROOT, "scripts", "testdata", "phone-week.json"), encoding="utf-8") as fh:
        lengths = json.load(fh)["lengths"]
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        schedule = json.load(fh)
    # The week must hold every pinned row. Lines beside them take turns in the time left (whole_weeks).
    root = pinned_tree(tmp, "week-time")
    sunday = [[6, 7 * 3600, False]]

    def late(key, by_day):
        week = dj.hold_eta.PhoneWeek(schedule, key, {**lengths[key], "by_day": by_day}, root=root)
        needs = [week.need(run) for run in week.runs]
        return [week.runs[n].tag for n, night in sorted(week.turns(needs).items()) if night > 7], week.nights(needs)
    without, given, kept = (late("s26", by_day) for by_day in ([], sunday, [[5, 7 * 3600, True]]))
    others = {key: late(key, []) for key in lengths if key != "s26"}
    ok(given == ([], 7) == kept and without[0] and without[1] > 7 and not any(tags for tags, _ in others.values()),
       f"the week of each phone has time for all its lists, the S26's with seven hours by day; without them it leaves out some, by name "
       f"(the S26 without: {without}, with: {given}, kept back: {kept}; the others: {others})")


def list_limit_cases(tmp, dj):
    """Check each list's limit against its fixture length or expected_hours plus the usual margin.
    Check the evening warning for short limits in both the standing week and for_now."""
    print("--- the time limit of each run: long enough for it, else named the evening before")
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        real = json.load(fh)
    with open(os.path.join(ROOT, "scripts", "testdata", "phone-week.json"), encoding="utf-8") as fh:
        logged = json.load(fh)["lengths"]
    plain = {k: v for k, v in real.items() if k != "for_now"}
    # the halves that leave the set, those of `first` and those named nowhere, are extra files for that time
    moved = dict(plain, for_now={"until": "2099-01-11T12:00", "devices": {
        key: {"set": ["t"], "first": ["qwen06"]} for key in ("s26", "pixel11pro", "pixel8a")}})
    short, seen = [], collections.Counter()
    for name, schedule in (("the week", plain), ("halves moved", moved), ("for_now", real)):
        for key in moved["for_now"]["devices"]:
            dev = dj.schedule_at(schedule, datetime.datetime.min)["devices"][key]
            for tag, e in dj.tagged_lists(dev).items():
                p = dj.Part(e["cells"], 0.0, tag, dj.HALF if e in dev["split"] else dj.EXTRA)
                took = logged[key]["stages"].get("matrix|" + p.cells, [3600 * e.get("expected_hours", 0)])[0]
                limit = dj.list_limit(dev, p, [p])
                seen[name] += 1
                if limit < dj.LIMIT_SHARE * took:
                    short.append(f"{name}: {key} {p.tag} {limit / 3600:.1f} h for {took / 3600:.2f}")
    ok(not short and min(seen.values()) > 20, f"time limits: each list's holds its length and {dj.LIMIT_SHARE - 1:.0%} more ({dict(seen)} lists; {short})")
    said = []
    for hours in (4, 1):
        w = WeekBench(tmp, dj, "pixel11pro", f"limit-{hours}", 230.0, ("t",))
        w.expected = []
        dj.tagged_lists(w.dev)["native-b1"]["timeout_hours"] = hours
        w.an_evening(datetime.datetime(2099, 1, 5, 20, 30))
        said.append([ln for ln in w.said.getvalue().splitlines() if "its time limit of" in ln])
    ok(not said[0] and len(said[1]) == 1 and "native-b1: its time limit of 1h00m" in said[1][0] and "timeout_hours" in said[1][0],
       f"a list its time limit would cut is named in the evening, no other one is ({said})")


def native_nights(tmp, dj):
    """The nights of 2026-12-25 to 12-27 with schedule.json for_now, by the job's own code, from each state the phones can be
    in on the evening of 12-24; and the week after them, with nothing taken back by hand."""
    print("--- the nights of 2026-12-25 to 12-27: the 1,024 / 256 lists of schedule.json for_now")
    monday = datetime.datetime(2099, 1, 5)      # 2026-12-21
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        schedule = json.load(fh)
    if not schedule.get("for_now") or dj.for_now_until(schedule["for_now"]) <= datetime.datetime.now():
        print("  the change is over: nothing to play")
        return
    ok(schedule["for_now"]["until"] == "2026-12-27T20:00", "the change ends on Sunday 2026-12-27 at 20:00, before the evening step of the next night")
    pinned = str(pinned_tree(tmp, "native-nights"))
    # the same lists after a newer llama.cpp has come beside the pinned one in the text list t
    beside, text = str(pinned_tree(tmp, "native-nights-beside")), "matrices/dashboard-text-v1-android-t.cells"
    with open(os.path.join(beside, text), encoding="utf-8") as fh:
        lines = [ln.partition("#")[0].rstrip() for ln in fh]
    with open(os.path.join(beside, text), "a", encoding="utf-8") as fh:
        fh.writelines(f"{ln} engine-build=b99999 beside=b99999\n" for ln in lines
                      if ln.split()[1:2] == ["llama.cpp"] and "anchor=1" not in ln)
    for key, change in schedule["for_now"]["devices"].items():
        dev, ours = dj.week_before(schedule["devices"][key], change), {e["tag"]: e for e in change["first"] if isinstance(e, dict)}
        standing, resting = dj.tagged_lists(dev), dj.for_now_rests(change)
        rows = {t: protocol_rows(dj, e["cells"], key) for t, e in {**standing, **ours}.items()}
        # the job judges a run by the anchor row of its own list and admits none without it
        bare = [t for t, e in {**standing, **ours}.items() if not dj.load_cells(os.path.join(ROOT, e["cells"]))[0]["opts"].get("anchor")]
        ok(not bare, f"native nights: {key}: each list begins with an anchor row ({bare})")
        lost = {t: rows[t] - set().union(*(rows[o] for o, e in ours.items() if t in e.get("instead_of", ())))
                for t in resting if t not in (change.get("rests") or {})}
        ok(not any(lost.values()), f"native nights: {key}: every row of the lists that rest is in the lists that run instead ({lost})")
        pairs = {t: (sum(a.endswith("-npu") for a, *_ in rows[t]), len(npu_partners(rows[t]))) for t in rows}
        ok(all(npu == gpu for t, (npu, gpu) in pairs.items() if t.startswith("npu1k-")) and not any(pairs[t][1] for t in ours),
           f"native nights: {key}: the GPU row of an npu1k- list is the partner of its NPU row, no row of these nights' own lists is one "
           f"({ {t: n for t, n in pairs.items() if any(n)} })")
        # two engines can be compared on a phone's CPU only when one sitting has both; on the Pixels' GPU LiteRT-LM runs alone
        alone = []
        for tag, e in ours.items():
            has = collections.defaultdict(set)
            for arm, name, *_ in rows[tag]:
                model = re.match(r"gemma-4-e\db|qwen3(?:\.5)?-[\d.]+b|lfm[23](?:\.5)?-[\d.]+[mb]|minicpm5-\d+b|hy-mt3-[\d.]+b", name.split("/")[-1].lower().replace("_", "-"))
                has[model.group() if model else name, arm.endswith("-gpu")].add(arm.split("-")[0])
            if {task for arm, name, _, task in rows[tag] if name.startswith("Qwen3-0.6B") and not arm.endswith("-gpu")} == {"short-chat"}:
                has["qwen3-0.6b", False].add("llama.cpp")       # its row is the session anchor, the first of every list
            builds = {m[1] for c in dj.load_cells(os.path.join(ROOT, e["cells"])) if c["opts"].get("beside") and key not in c["exclude_on"]
                      if (m := re.match(r"(?:.*/)?((?:gemma-4-e\db|qwen3-[\d.]+b))", c["model_id"].lower()))}
            alone += [f"{tag} {model}{' GPU' if gpu else ''}: {' '.join(have)}" for (model, gpu), have in has.items()
                      if len(have) < 2 and not (model in builds and not gpu) and not (gpu and "litert" in have)]
        ok(not alone, f"native nights: {key}: each list has both engines of every model on the CPU, and LiteRT-LM beside llama.cpp on the "
           f"GPU ({alone})")
    # the S26's lists for the GPU, all but the first, wait until their rows name the build they are for: until then the lists with CPU
    # rows have their nights; from then on the GPU lists go first, and Gemma 4 E2B's and Qwen3 0.6B's other CPU rows follow in the week after
    first = [e for e in schedule["for_now"]["devices"]["s26"]["first"] if isinstance(e, dict)]
    s26 = ({"native-cpu": 1, "qwen06-1k": 2, "native-cpu-e2b": 2, "native-cpu-w8": 2} if any(map(dj.for_now_waits, first))
           else {"native-gpu-1": 1, "gpu-text": 1, "native-gpu-2": 2, "native-cpu": 2, "native-cpu-w8": 2})
    s26 = {"native-gpu-first": 0, "beside-qwen06": 0, "beside-e2b": 1, "beside-qwen17": 1, **s26}
    tight = {t: n for t, n in s26.items() if t != "native-cpu-w8" or "native-gpu-1" not in s26}      # with less room its files wait for the day
    # the lengths of the Pixels' lists are invented (testdata/phone-week.json): their nights here follow from those
    pixel11 = {"gpu-text": 0, "beside-qwen17": 0, "beside-qwen06": 0, "native-gemma2b": 0, "gemma2b-text": 1, "native-qwen4b": 1, "lfm3-gpu": 1,
               "native-qwen06": 2, "cpu-hymt3": 2, "qwen4b-1k": 2, "qwen4b-chat": 2}
    pixel8 = {"beside-qwen17": 0, "beside-qwen06": 0, "gpu-text": 0, "native-qwen06": 0, "lfm3-gpu": 0, "lfm25-cpu": 0, "selfpairs1": 1, "selfpairs2": 1}
    # (phone, GB free, lists that ran this week and whose files are there, the lists' tree) -> {list of for_now, a or t: its night}
    for key, free, done, want, tree in (
            ("s26", 79.6, ("t", "a", "stress"), s26, pinned), ("s26", 74.0, ("t", "a", "stress"), tight, pinned),
            ("s26", 74.9, ("t", "a", "b1", "b2", "stress"), s26, pinned),
            ("pixel11pro", 250.0, ("t",), pixel11, pinned),
            ("pixel11pro", 250.0, ("t", "a1", "a2"), pixel11, pinned),
            # t goes first when it has not run this week, and lines of a newer release do not bring it back
            ("pixel8a", 25.0, (), {"t": 0, "beside-qwen17": 0, "beside-qwen06": 0, "gpu-text": 1, "native-qwen06": 1, "lfm3-gpu": 1, "lfm25-cpu": 2}, pinned),
            ("pixel8a", 21.9, (), {"t": 0, "beside-qwen17": 0, "beside-qwen06": 0, "gpu-text": 1, "native-qwen06": 1, "lfm3-gpu": 1, "lfm25-cpu": 1, "selfpairs1": 2}, pinned),
            ("pixel8a", 25.0, ("t",), pixel8, pinned), ("pixel8a", 25.0, ("t",), pixel8, beside),
            # t's new lines do not bring it back on the Pixel 11 Pro, and on the S26 it stands behind every list of these nights. There t
            # holds two llama.cpp files of LFM3 1.7B, one for the CPU, so the last list's files wait for the day, as with less room
            ("pixel11pro", 250.0, ("t",), pixel11, beside),
            ("s26", 79.6, ("t", "a", "stress"), tight, beside),
            # the same after two sessions of the week, the S26's state on the evening of 12-23
            ("s26", 79.6, ("t", "t", "a", "stress"), tight, beside)):
        # the Pixel 11 Pro has room for the files of every list, so those of b1 and b2 are there from an earlier week
        there = (*(done or ("t",)), *(("b1", "b2") if key == "pixel11pro" else ()))
        w = WeekBench(tmp, dj, key, f"native-{key}-{free:g}-{len(done)}-{os.path.basename(tree)}", free, there, tree, until="2099-01-11T12:00")
        files = {t: f for f, t in w.tags.items()}
        for n, t in enumerate(done):
            w.done[dj.campaign_rel(f"2099-01-05-dashboard-v1-{key}-{t}-{n}", "android")] = (files[t], monday + datetime.timedelta(hours=9 + n))
        change, floor, nights = schedule["for_now"]["devices"][key], dj.free_floor_gb(w.dev), []
        ours = {e["tag"] for e in change["first"] if isinstance(e, dict)}
        resting = dj.for_now_rests(change)
        for n in range(3):          # the evenings of 12-24, 12-25 and 12-26, and the nights after them
            before, evening = len(w.done), monday + datetime.timedelta(days=3 + n, hours=20, minutes=30)
            w.expected = []
            w.an_evening(evening)
            for h, m in ((2, 0), (5, 30)):
                at = evening.replace(hour=0, minute=0) + datetime.timedelta(days=1, hours=h, minutes=m)
                if h == 2 or w.clock.at < at:
                    w.a_night(at)
            nights.append([w.tags[f] for f, _ in list(w.done.values())[before:]])
        ran = [t for night in nights for t in night]
        # some lists repeat rows of others on purpose: beside-* has two builds and LiteRT-LM in one set of runs, selfpairs* one build twice
        rows = [protocol_rows(dj, files[t], key) for t in ran if not t.startswith(("beside-", "selfpairs"))]
        rows = collections.Counter(r for one in rows for r in one - npu_partners(one))
        # asked of the rows of these nights' own lists: two lists of the standing week may share one
        own = set().union(*(protocol_rows(dj, files[t], key) for t in ran if t in ours and not t.startswith(("beside-", "selfpairs"))))
        twice = sorted(" ".join(r) for r, n in rows.items()
                       if r in own and n > (2 if " ".join(r[:2]) in IN_TWO_LISTS.get(key, {}) else 1))
        # a (a1, a2) and t run in these nights when they have not run this week, t also when it has got lines since: not on the S26
        named = ours | {"a", "a1", "a2", "t"}
        late = [f"{t} {b:%d %H:%M}" for t, runs in w.took.items() for _, b, _ in runs if f"{b:%H:%M}" > w.dev["release_by"]]
        lacked = [t for t, runs in w.took.items() for a, _, n in runs if n and f"{a:%H:%M}" < w.schedule["no_send_window"]["to"]]
        ok({t: n for n, night in enumerate(nights) for t in night if t in named} == want and len(set(ran)) == len(ran)
           and not set(ran) & set(resting) and not twice and not late and not lacked and w.low >= floor and not w.tight()
           and {t for t in ran if w.envs[t].get("GATE_RETRY") == "0"} == {t for t in ran if both_engines(os.path.join(tree, files[t]), key)}
           and (not resting or any(dj.resting_words(dj.schedule_at(w.schedule, monday)["devices"][key]) in r["reason"] for r in w.ledger)),
           f"native nights: {key}, {free:g} GB free, {', '.join(done) or 'nothing'} done"
           f"{', then lines of a newer release in t' if tree == beside else ''}: {want}, each list and row once but for an NPU row's GPU partner and {len(IN_TWO_LISTS.get(key, {}))} row with a reason, over by "
           f"{w.dev['release_by']} with its files there, the phone never under its floor, block re-runs off for lists with both engines "
           f"({nights}; twice {twice}; late {late}; lacked {lacked}; {w.low:.1f} GB of {floor:.1f}), each with a time limit "
           f"that holds it ({w.tight()})")
        # the change is over: the next evening and night are the standing week's
        first, w.envs, w.expected = len(w.done), {}, []
        w.an_evening(monday + datetime.timedelta(days=6, hours=20, minutes=30))
        w.a_night(monday + datetime.timedelta(days=7, hours=2))
        after = [w.tags[f] for f, _ in list(w.done.values())[first:]]
        ok(not w.tight() and after and set(after) <= set(dj.tagged_lists(schedule["devices"][key]))
           and not ours & {t for ln in w.expected for t in ln},
           f"native nights: {key}, the evening of 12-27 and the night after it: lists of the standing week alone ({after})")


def one_version_nights(tmp, dj):
    """The lists of one version beside itself, as they are, on the Pixel 8a in a week without time for any line of a newer release: their
    second line is what they are for, so they keep it or do not run. (The lists of native_nights have no line beside any more: pinned_tree.)"""
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        phones = (json.load(fh).get("for_now") or {}).get("devices") or {}
    pairs = [e["tag"] for e in (phones.get("pixel8a") or {}).get("first") or () if isinstance(e, dict) and dj.one_version(e["cells"])]
    if not pairs:
        print("  no list of one version beside itself in the week: nothing to play")
        return
    w, monday = WeekBench(tmp, dj, "pixel8a", "one-version", 41.9, ("t",), until="2099-01-11T12:00"), datetime.datetime(2099, 1, 5)
    w.rule_of_turns = lambda first, usual, *_: ([f for f, _ in usual], {f: dict.fromkeys(had, dj.beside_turns.TIME) for f, had in usual if had})
    for n in range(3):          # as in native_nights: the evenings of 12-24, 12-25 and 12-26, and the nights after them
        evening = monday + datetime.timedelta(days=3 + n, hours=20, minutes=30)
        w.expected = []
        w.an_evening(evening)
        for h, m in ((2, 0), (5, 30)):
            at = evening.replace(hour=0, minute=0) + datetime.timedelta(days=1, hours=h, minutes=m)
            if h == 2 or w.clock.at < at:
                w.a_night(at)
    ok(pairs[0] in w.took and any(out for t, out in w.left_out.items() if t not in pairs) and not any(w.left_out.get(t) for t in pairs),
       f"one version beside itself: its lists keep both lines or do not run, those of a newer release give theirs up ({w.left_out})")


def schedule_hours_case(tmp, dj):
    """A run with no length on record is taken to need its entry's expected_hours (schedule.json); what a text row's second
    reply adds to them is scripts/test_launch_replies.py's."""
    cells = os.path.join(tmp, "hours-new-list.cells")
    with open(cells, "w") as fh:
        fh.write("android llama.cpp unsloth/Qwen3-0.6B-GGUF native-benchmark-1024x256 runs=3 file=x.gguf\n")
    lengths = {"launches": {}, "stages": {}, "rounds": {}, "leads": {}}
    need = {}
    for name, dev in (("with", {"extra_cells": [{"cells": cells, "expected_hours": 2.5}]}), ("without", {"extra_cells": [{"cells": cells}]}),
                      ("half", {"split": [{"cells": cells, "expected_hours": 2.5}]})):
        stages = dj.hold_eta.plan_stages([("matrix", cells, "new")], dev, "pixel8a", lengths)
        need[name] = dj.hold_eta.Sitting(stages, lengths).start_length(stages[0])
    lengths["rounds"] = {f"matrix|{cells}": [600.0]}
    stages = dj.hold_eta.plan_stages([("matrix", cells, "new")], {"extra_cells": [{"cells": cells,
                                     "expected_hours": 2.5}]}, "pixel8a", lengths)
    logged = dj.hold_eta.Sitting(stages, lengths).start_length(stages[0])
    ok(need["with"] == need["half"] == 9000.0 and need["without"] < 9000.0 and logged < 9000.0,
       f"a run with no length on record needs its entry's expected_hours; a length in a log takes its place "
       f"({need}, logged {logged})")


def beside_hours_case(tmp, dj):
    """What the lines of a newer release add to a list's time; what a text launch's second reply adds is
    scripts/test_launch_replies.py's."""
    with mock.patch.object(dj.hold_eta, "phone_replies", return_value=({}, {})):
        beside_hours(tmp, dj)


def beside_hours(tmp, dj):
    """A list takes longer with the lines of a newer release in it, by their launches and rests, wherever its time comes from:
    the hours the schedule gives its pinned rows, the last run on record, or its launches counted."""
    eta, bench = dj.hold_eta, "native-benchmark-1024x256"
    rows = {"anchor": "android llama.cpp o/a short-chat anchor=1 runs=3 file=a.gguf",
            "lm": f"android litert-lm o/m {bench} backend=cpu cooldown=300 file=m.litertlm",
            "cpp": f"android llama.cpp o/g {bench} cooldown=300 file=g.gguf"}
    rows |= {"new " + n: f"{rows[n]} engine-build={tag} beside={tag}" for n, tag in (("lm", "v9.9.9"), ("cpp", "b99999"))}
    pinned, both = ("anchor", "lm", "cpp"), tuple(rows)
    rest = {"anchor": 360, "lm": 900, "cpp": 1800, "new lm": 900, "new cpp": 1800}    # three runs each, a llama-bench run two launches
    label = {"lm": f"litert-lm/cpu o/m {bench}|1", "cpp": f"llama.cpp o/g {bench}|1"}
    label |= {"new lm": f"litert-lm/cpu o/m {bench} beside=v9.9.9|1", "new cpp": f"llama.cpp o/g {bench} beside=b99999|1"}
    of = lambda names: {"llama.cpp o/a short-chat|3": 1, **{label[n]: 3 for n in names if n in label}}  # noqa: E731

    def takes(names, hours=1.0, last=None, made=pinned, launches=None, out=(), tag="new"):
        """Minutes the list of these rows is taken to need. `last`: its newest run on record took this long, with `made`.
        `out`: the builds the run leaves out."""
        cells = os.path.join(tmp, "beside-hours.cells")
        with open(cells, "w") as fh:
            fh.write("".join(rows[n] + "\n" for n in names))
        key, lengths = f"matrix|{cells}", {"launches": {"other|1": [130.0], **(launches or {})}, "stages": {}, "rounds": {}, "leads": {}}
        if last:
            lengths |= {"rounds": {key: [last]}, "made": {key: [of(made)]}}
        dev = {"extra_cells": [{"cells": cells, "expected_hours": hours}]}
        s = eta.Sitting(eta.plan_stages([("matrix", cells, tag)], dev, "s26", lengths, out=lambda f: out), lengths)
        week = eta.PhoneWeek.__new__(eta.PhoneWeek)     # the week a release is planned into asks the same way
        week.anchor, week.lengths = eta.Stage("matrix", "none", "anchor", rows=[]), lengths
        old = eta.plan_stages([("matrix", cells, tag)], dev, "s26", lengths)[0]
        old.rows = [r for r in old.rows if not r.beside]
        planned = (week.need(old, [r for r in s.stages[0].rows if r.beside])
                   - eta.Sitting([week.anchor], lengths).start_length(week.anchor))
        ok(abs(planned - s.start_length(s.stages[0])) < 1,
           f"a list with {', '.join(names)}: a release is planned with the time the night counts ({planned:.0f} s)")
        return round(s.start_length(s.stages[0]) / 60, 1)

    share = lambda names, of: round(60 * sum(rest[n] for n in names) / sum(rest[n] for n in of), 1)  # noqa: E731
    got = {n: takes((*pinned, *more)) for n, more in (("none", ()), ("lm", ("new lm",)), ("cpp", ("new cpp",)), ("both", ("new lm", "new cpp")))}
    ok(got == {"none": 60.0, "lm": share((*pinned, "new lm"), pinned), "cpp": share((*pinned, "new cpp"), pinned), "both": share(both, pinned)}
       and got["both"] > got["cpp"] > got["lm"] > 60, f"the schedule's hours are the pinned rows': a newer release's lines come on top, "
       f"at the pace of the others, a llama-bench line with its two rests ({got})")
    ok(takes(both, last=3600.0) == got["both"] and takes(both, last=7200.0, made=both) == 120.0
       and takes(pinned, last=3600.0 * 5760 / 3060, made=both) == 60.0,
       "a run on record counts as it is only for the lines it had: new ones are added, those that went are taken off")
    ok(takes((*pinned, "new lm"), hours=3.0, launches={label["lm"]: [700.0]}) == 180 + 3 * 700 / 60,
       "a line whose launches were measured is added with their length")
    native = [takes((*pinned, "new cpp"), tag="native-test", last=last) for last in (None, 3600.0)]
    ok(native == [share(("lm", "cpp", "new cpp"), ("lm", "cpp")), got["cpp"]],
       f"a native list takes the pace of its payload from its written hours, of the whole run from its log ({native})")
    # what the release did changes nothing about the pinned rows, and is bounded
    known, slow, new = {label[n]: [600.0] for n in ("lm", "cpp")}, {label["new lm"]: [3000.0]}, (*pinned, "new lm")
    build, budget = "litert-lm/v9.9.9", dj.beside_guard.SLOW_BUDGET_S
    well = (3600 + 3 * 600) / 60
    got = [takes(new, hours=2.0, launches=known), takes(new, hours=2.0, launches={**known, label["new lm"]: [5.0]}),
        takes(new, hours=2.0, launches={**known, **slow}), takes(new, hours=2.0, last=7200 + 3 * 3000.0, made=new, launches={**known, **slow})]
    ok(got == [60 + well, 60 + well] + [round(60 + well + budget / 60, 1)] * 2,
       f"a release that ends at once is planned as long as its pinned rows, a slow one no longer than the run lets it be ({got})")
    ok(takes(both, hours=2.0, launches={**known, **slow, label["new cpp"]: [3000.0]}) == 120 + 2 * 3 * 600 / 60 + budget / 60,
       "two slow releases in a list have one budget together")
    ok([takes(pinned, hours=2.0, launches={**known, **slow}), takes(pinned, hours=0.1, last=7200 + 3 * 3000.0, made=new, launches={**known, **slow}),
        takes(pinned, hours=0.1, last=7200 + 3 * 5.0, made=new, launches={**known, label["new lm"]: [5.0]}),
        takes(new, hours=2.0, launches={**known, **slow}, out=(build,)),
        takes(new, hours=0.1, last=7200 + 3 * 3000.0, made=new, launches={**known, **slow}, out=(build,))] == [120.0] * 5,
       "the pinned rows' time stays the same after a slow release or one that ended at once, and a build that is left out takes none")
    one = {"llama.cpp o/a short-chat|1": [300.0]}
    ok(takes(pinned, hours=0.1, launches=one) == takes(pinned, hours=0.1, launches={**one, **slow}) > 6,
       "a pinned launch that nobody has measured is taken at the median of the pinned ones, whatever a release took")
    short = {k: [50.0] for k in label.values()}
    ok(takes(both, hours=0.1, last=600.0, made=both, launches=short) == round(sum(rest.values()) / 60, 1),
       "no list is taken to be shorter than its launches rest, whatever its records say")


def rest_seconds(dj, cells, key):
    """Seconds of cooldown the rows of a cells file make on a phone: before every launch, a llama-bench run being two."""
    return sum(int(c["opts"].get("runs", "3")) * int(c["opts"].get("cooldown", "120"))
               * (2 if c["runtime"] == "llama.cpp" and c["task"].startswith("native-benchmark") else 1)
               for c in dj.hold_eta.load_cells(cells)
               if c["platform"] == "android" and not c["exclude"] and key not in c["exclude_on"])


WEEK_SHARES = 6     # the phones' weeks are independent of each other: that many groups share them


def llama_lines(dj, key):
    """How many lines of a newer llama.cpp (beside=) the weekly lists of the phone `key` have."""
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        lists = dj.tagged_lists(json.load(fh)["devices"][key]).values()
    return sum(c["runtime"] == "llama.cpp" and "beside" in c["opts"] and not c["exclude"] and key not in c["exclude_on"]
               for e in lists for c in dj.hold_eta.load_cells(os.path.join(ROOT, e["cells"])))


def releases_at_once(dj, key):
    """How many newer releases the weekly lists of the phone `key` have lines of, whatever the engine."""
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        lists = dj.tagged_lists(json.load(fh)["devices"][key]).values()
    return len(set().union(*(dj.hold_eta.releases_beside(os.path.join(ROOT, e["cells"]), key) for e in lists)))


def turns_before(lines, runs):
    """How often each list had all its lines of each release, counting a line in whichever list ran it."""
    had = collections.Counter(row for pair, _ in runs for row in lines[pair])
    return {pair: min(had[row] for row in rows) for pair, rows in lines.items()}


def early_turns(had, week):
    """Lists that ran ahead of one with fewer turns of the same release when its lines had time and room."""
    return [f"{v}: {t} before {x}" for i, ((t, v), time_for) in enumerate(week) for (x, other), _ in week[i + 1:]
            if v == other and had[x, other] < had[t, v] and (x, other) in time_for]


def whole_weeks(tmp, dj, share=0, shares=1):
    """What a phone gets through in its weeks (§13): seven evenings and nights each, by the job's own code. A run that
    never comes is a hole in the week's table that no single night shows. Then weeks with a lost night. `share` of
    `shares`: every so many of the rows below."""
    print("--- whole weeks: which runs each phone gets through, with different amounts of free space")
    sunday = datetime.datetime(2099, 1, 4)
    # a run that starts after the no-send window may send its files itself
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        opens = json.load(fh)["no_send_window"]["to"]
    may_send = lambda at: opens <= f"{at:%H:%M}" < "12:00"  # noqa: E731
    # a red point of the part qwen17, queued when that part has run
    red = ("qwen17", "android litert-lm litert-community/Qwen3-1.7B long-context-1024-gen256 backend=cpu "
                     "file=Qwen3_1.7B.litertlm context-tokens=2048")
    pinned = [
            ("pixel8a", 25.0, (), None, None), ("pixel8a", 42.0, (), None, None), ("s26", 86.2, (), None, None),
            ("pixel11pro", 230.0, (), None, None),
            # less room than its measured footprints ask for, enough for its files (min_free_gb of the part e2b: 14)
            ("s26", 75.0, (), None, None),
            # Two synthetic storage budgets just below the gate.
            ("pixel8a", 21.6, (), None, None), ("pixel8a", 21.9, (), None, None),
            ("pixel8a", 25.0, (), red, None), ("s26", 86.2, (), red, None),
            ("pixel8a", 25.0, (), None, 2), ("s26", 86.2, (), None, 2), ("pixel11pro", 230.0, (), None, 2)]
    # a week with a newer release is held against the same one without it, so both are of one share
    alone, beside = str(pinned_tree(tmp, "week-pinned")), (*released_tree(tmp, "week-released"), "-released")
    # a newer llama.cpp stands in the repository's own lists while it runs beside the pinned one: a row of each phone with them
    # as they are. The S26's tightest room is among them: a line there may keep a run out for good
    real = (ROOT, {key: {"lines": llama_lines(dj, key), "releases": releases_at_once(dj, key)} for key in ("pixel8a", "s26", "pixel11pro")}, "-newer-llama.cpp")
    with open(os.path.join(ROOT, "models", "tracked-models.json"), encoding="utf-8") as fh:
        newer_file = any(m.get("beside") for m in json.load(fh)["models"])
    rows = [[(row, None)] + ([(row, beside)] if row[3] is None and row[4] is None else []) + ([(row, real)] if n in range(1, 5) and real[1][row[0]]["lines"] else [])
            for n, row in enumerate(pinned)]
    plain = {}      # how many lists each week leaves out with the pinned lines alone
    for (key, free, never, retake, lost), released in [x for row in rows[share::shares] for x in row]:
        name = f"{key}-{free:g}{'-retake' if retake else ''}{'' if lost is None else '-lost'}{released[2] if released else ''}"
        w = WeekBench(tmp, dj, key, "week-" + name, free, ("t",), released[0] if released else alone)
        # of the lists this week runs: the repository's own have the lines of a newer release while one runs beside the pin
        rest = {f: rest_seconds(dj, os.path.join(w.base, f), key) for f in w.tags}
        short = {tag: (round(w.need[f]), rest[f]) for f, tag in w.tags.items() if w.need[f] < rest[f]}
        ok(not short, f"week: {name}: no run is taken to be shorter than its cooldowns alone ({short})")
        w.red = retake
        got, floor, second = [], dj.free_floor_gb(w.dev), []
        # the lines of two releases at once take a night of each week: on a phone with little room the largest list comes a week later
        for n in range(4 if released and released[1][key].get("releases", 1) > 1 else 3):
            had, ran_with = turns_before(w.lines, w.with_lines), len(w.with_lines)
            gone = () if lost is None else ((lost + 2 * n) % 7,)
            # Here the lengths are exact. The log sample predates passes= and some of the lists, so tell
            # the job they ran in this form without changing the lengths on record. short_estimates_case uses the log as is.
            with mock.patch.object(dj.hold_eta, "ran_so", return_value=True):
                ran = w.week(sunday + datetime.timedelta(days=7 * n), lost=gone)
            left = [t for t in w.tags.values() if t not in ran]
            said = [f"{t} {a:%a %H:%M}-{b:%H:%M}" for t, runs in w.took.items() for a, b, _ in runs[-1:] if t in ran]
            got.append((ran, left))
            second += [f"week {n + 1}: {word}" for word in early_turns(had, w.with_lines[ran_with:])]
            print(f"  {key}, {free:g} GB free, "
                  + (f"{released[1][key]['lines']} lines of a newer release beside, " if released else "") + f"week {n + 1}"
                  + "".join(f", the night of {sunday + datetime.timedelta(days=7 * n + g + 1):%a} lost" for g in gone) + ": ran "
                  f"{', '.join(sorted(said, key=lambda s: ran.index(s.split()[0]))) or 'nothing'}; never: "
                  + ("; ".join(f"{t} ({w.why(t)})" for t in left) or "none")
                  + f"; least free {w.low:.1f} GB (floor {floor:.1f})")
        lefts = [set(left) - set(never) for _, left in got]
        # the every_week lists come each week that loses no night, every other run at least once in them all. Without a
        # newer release or a newer model file beside the older one, the Pixels' weeks hold every run from the second on (in the
        # first, few of the files are on the phone yet)
        weekly = {e["tag"] for e in w.dev["extra_cells"] if e.get("every_week")} | {dj.run_tag(h["cells"], {}) for h in w.dev["split"]}
        full = key != "s26" and lost is None and not never and not released and not newer_file
        # Exercise both sides of the storage gate with hypothetical free space.
        waits = int(key == "pixel8a" and free < 22)
        # 75 GB is less room than the S26 had on 2026-12-24 (80.2), and a newer release beside makes its week longer: with both a
        # weekly list may give way in one week of the three. With one of the two alone none does.
        squeezed = key == "s26" and free == 75.0 and released is beside
        ok(all(len(set(ran)) == len(ran) for ran, _ in got) and w.low >= floor
           and not any(lacked and not may_send(a) for runs in w.took.values() for a, _, lacked in runs)
           and not set.intersection(*lefts) and all(set(never) <= set(left) for _, left in got)
           and not (full and any(len(left) > waits for left in lefts[1:])) and (lost is not None or sum(bool(weekly & left) for left in lefts) <= squeezed)
           and (not released or released[1][key]["lines"] > 0 and (w.beside > 0 or released is real)) and not w.unlabelled and not w.stayed
           # where only the caches of the lines beside have no room, a run comes without those lines (§17)
           and (released or not w.left_out)
           and all(set(out.values()) <= {dj.beside_guard.NO_ROOM, dj.beside_guard.NO_TURN, dj.beside_guard.NO_WEEK} for out in w.left_out.values())
           and w.limits and not w.tight(),
           f"week: {name}: {len(got)} in a row{'' if lost is None else ', each with a night lost'}, every run"
           f"{' but ' + ', '.join(never) if never else ''} at least once{'' if lost is not None else ' and the weekly lists in two of them' if squeezed else ' and the weekly lists in each'}"
           f"{(', all but one' if waits else ', all') + ' from the second on' if full else ''}, each with its files there before {opens}, the phone never under its floor, "
           f"every weight cache built again labelled so "
           f"({[left for _, left in got]}; {w.low:.1f} GB; not labelled: {sorted(set(w.unlabelled))}), each with a time limit "
           f"that holds it ({w.tight()}); without the lines beside: {w.left_out or 'none'}")
        if released is None:
            plain[name] = [len(left) for left in lefts]
        else:
            before, turns = plain[name.removesuffix(released[2])], turns_before(w.lines, w.with_lines)
            counts = [len(x) for x in lefts[:len(before)]]
            # a week of the S26 never holds all its lists, and those it leaves out come first in the next: which ones a week has
            # left changes with every list, so its three weeks count together; so do those with nights lost, which nobody foresees
            whole = key == "s26" or lost is not None
            # the first numbers of a release may cost it one list (beside_turns.FIRST_NUMBERS): in the three weeks one more for each release
            later = released[1][key].get("releases", 1) if key == "s26" else 0
            ok(sum(counts) <= sum(before) + later and (whole or all(n <= least for n, least in zip(counts, before))),
               f"week: {name}: with the lines beside {'three weeks leave' if whole else 'no week leaves'} out no more lists than without them"
               f"{', except at most one more per release' if later else ''} ({counts}; {before})")
            # where the S26's nights end with a list that just fits, no list has the time for its lines: the release has its first
            # numbers in a night of its pairs then (repeat_moved.py)
            none = {c for out in w.left_out.values() for c in out.values()} == {dj.beside_guard.NO_WEEK} and key == "s26"
            ok(not second and (any(turns.values()) or none),
               f"week: {name}: no list has its lines once more before one that had them less often and has the time for them ({second}; {turns})")
        if retake:
            again = w.took.get("retake") or [(None, None, None)]
            ok(len(again) == 1 and again[0][2] == 0 and w.retakes() == ["done"]
               and w.took[retake[0]][0][1] < again[0][0] < w.took[retake[0]][0][1] + datetime.timedelta(days=1, hours=6),
               f"week: {name}: the retake of a point of the part {retake[0]} runs the same night or the next one, once, with its file there "
               f"({w.took[retake[0]][0][1]:%a %H:%M}, {again[0][0]:%a %H:%M})")


def last_night_case(tmp, dj):
    """The last night still holds all three weekly lists when the first estimate is 40 percent short."""
    monday = datetime.datetime(2099, 1, 5)
    due = ("native-e2b", "native-t", "native-a-cpu")
    ran = {}
    for name, tree in (("pinned", str(pinned_tree(tmp, "last-pinned"))), ("released", released_tree(tmp, "last-released")[0])):
        w = WeekBench(tmp, dj, "pixel8a", "last-" + name + "-week", 41.9, due, tree)
        for n, (cells, tag) in enumerate((f, t) for f, t in w.tags.items() if t not in due):
            at = monday + datetime.timedelta(days=n // 2, hours=2 + 3 * (n % 2))
            w.done[dj.campaign_rel(f"{at:%F}-dashboard-v1-pixel8a-{tag}", "android")] = (cells, at)
        # Only the clock sees the overrun. Both releases slow down by the same factor.
        takes = w.takes
        with mock.patch.object(w, "takes", lambda f, out: takes(f, out) / 0.6 if w.tags.get(f) == due[0] else takes(f, out)):
            ran[name] = w.week(monday + datetime.timedelta(days=5), nights=1)
    ok(all(sorted(tags) == sorted(due) for tags in ran.values()),
       f"last night: the same weekly lists with and without lines beside ({ran}, ran beside {[p for p, _ in w.with_lines]})")


def short_estimates_case(tmp, dj):
    """The same weekly lists with and without lines beside when the first two runs take longer than reckoned."""
    # Omitting a build that is not there must leave every pinned run exactly as long as before.
    w = WeekBench(tmp, dj, "s26", "same-pins", 75, ("t",), str(pinned_tree(tmp, "same-pins-tree")))
    changed = [tag for f, tag in w.tags.items() if w.takes(f, {}) != w.takes(f, {"litert-lm/v99.0.0"})]
    ok(not changed, f"leaving out an absent build changes no pinned length ({changed})")
    monday = datetime.datetime(2099, 1, 5)
    due = ("native-e2b", "native-t", "native-a-cpu")
    trees = (str(pinned_tree(tmp, "short-pinned")), released_tree(tmp, "short-released")[0])
    for key, free in (("s26", 86.2), ("pixel8a", 41.9), ("pixel11pro", 232.6)):
        for nights in (1, 2):
            for slow in (due[:1], due[1:2], due[:2]):
                for short in (10, 25, 40, 60):
                    name = f"{key}-{nights}-{'-'.join(slow)}-{short}"
                    ran = []
                    for i, tree in enumerate(trees):
                        w = WeekBench(tmp, dj, key, f"short-{name}-{i}", free, due, tree)
                        for n, (cells, tag) in enumerate((f, t) for f, t in w.tags.items() if t not in due):
                            at = monday + datetime.timedelta(days=n // 4, hours=2 + n % 4)
                            w.done[dj.campaign_rel(f"{at:%F}-dashboard-v1-{key}-{tag}", "android")] = (cells, at)
                        takes = w.takes
                        with mock.patch.object(w, "takes", lambda f, out: takes(f, out) / (1 - short / 100) if w.tags.get(f) in slow else takes(f, out)):
                            ran.append(sorted(w.week(monday + datetime.timedelta(days=6 - nights), nights=nights)))
                    ok(ran[0] and ran[0] == ran[1], f"short estimate {name}: pinned and with lines {ran}")


def lost_nights_cases(tmp, dj):
    """The one order of a phone's week (§16, week_order): the longest without a session first, inside each group. By
    plan_left on made-up sessions, then in weeks by the job's own code: two nights a week are enough for every storage half
    in two weeks, and a run that no night holds or the phone has no room for keeps none of the others
    from coming."""
    print("--- the order of a week: what a lost night left out comes first in the next")
    D = lambda d, h=3: datetime.datetime(2099, 1, d, h, tzinfo=datetime.timezone.utc)  # noqa: E731
    dev = {"platform": "android", "split": [{"cells": f} for f in ("h1", "h2", "h3")],
           "extra_cells": [{"cells": "w1", "every_week": True}, {"cells": "w2", "every_week": True}, {"cells": "x"}, {"cells": "y"}]}
    schedule, monday = {"cells": "whole"}, D(12, 0)

    def left(*made):
        """plan_left after these sessions: (cells file or None for a hand run, day)."""
        files = {f"c{i}": f for i, (f, _) in enumerate(made)}
        got = dj.plan_left(schedule, dev, sorted(((D(d), f"c{i}") for i, (_, d) in enumerate(made)), reverse=True), files, monday)
        return got.get("halves") or got["set"], got["extras"]
    full = [("h1", 5), ("h2", 5), ("h3", 6), ("w1", 6), ("w2", 7), ("x", 8), ("y", 9)]
    cases = {"nothing yet": ((), "whole", "w1 w2 x y"), "after a full week": (full, "whole", "w1 w2 x y"),
             "a half and a list were lost": ([r for r in full if r[0] not in ("h3", "y")], "h3 h1 h2", "w1 w2 y x"),
             "the week has begun": ([r for r in full if r[0] != "h3"] + [("h3", 12), ("x", 13)], "h1 h2", "w1 w2 y"),
             "the whole set covers its halves": ([("h2", 2), ("whole", 5), ("h2", 6), ("x", 7)], "h1 h3 h2", "w1 w2 y x"),
             "a hand run too, for them": ([(None, 5), ("h1", 6)], "h2 h3 h1", "w1 w2 x y")}
    got = {name: left(*made) for name, (made, _, _) in cases.items()}
    ok(all(got[n] == (h if h == "whole" else h.split(), x.split()) for n, (_, h, x) in cases.items()),
       f"the halves and the lists of a week, each the longest without a session first ({got})")

    sunday = datetime.datetime(2099, 1, 4)
    # the pinned rows alone: with a newer release's lines the lists that owe it numbers go first (release_first), each once
    w = WeekBench(tmp, dj, "pixel8a", "order-two-nights", 25.3, ("t",), str(pinned_tree(tmp, "order-pinned")))
    a_week = lambda n: w.week(sunday + datetime.timedelta(days=7 * n), lost=(0, 1, 2, 4, 5, 6))  # noqa: E731
    weeks = [a_week(n) for n in range(3)]
    if w.tags[w.dev["split"][0]["cells"]] not in weeks[-1]:     # the table's first half would be the next one: its order is not to be told from the table's
        weeks.append(a_week(3))
    halves = {dj.run_tag(h["cells"], {}) for h in w.dev["split"]}
    ok(all(halves <= {*x, *y} for x, y in zip(weeks, weeks[1:])),
       f"one night a week: every storage half comes in two weeks ({weeks})")
    at = sunday + datetime.timedelta(days=7 * len(weeks), hours=20, minutes=30)
    with w.week_on(at):
        args = argparse.Namespace(cells=None, one_part=True, skip_tonight=set(), part_entry=None, rerun_files={}, profile=False)
        args.week_left = dj.sitting_left(w.schedule, w.key, w.dev, args, now=(at + datetime.timedelta(hours=6)).astimezone())
        runs = [r.cells for r in dj.payload_plan(w.schedule, w.dev, args, {"window_halves": True})]
        order = dj.week_files(w.schedule, w.key, w.dev, at + datetime.timedelta(hours=6))[1]
    ok(order == runs and runs != [e["cells"] for e in w.dev["split"] + w.dev["extra_cells"]],
       f"the evening step has the week's runs in the order the nights make them ({[w.tags[f] for f in order]})")

    for name in ("long", "room"):
        w = WeekBench(tmp, dj, "pixel8a", "order-" + name, 41.9, ("t",))
        entry = next(e for e in w.dev["extra_cells"] if not e.get("every_week"))
        if name == "long":
            for kind in ("stages", "rounds"):
                w.lengths[kind][f"matrix|{entry['cells']}"] = [9 * 3600.0]
        else:
            with w.week_on(sunday):
                others = {c.path for f in [w.schedule["anchors"], *w.tags] if f != entry["cells"] for c in dj.part_copies(f, w.dev)}
                big = next(c for c in dj.part_copies(entry["cells"], w.dev) if c.path not in others)
            w.sizes[big.path] = 10**12
            os.truncate(big.local, 10**12)
        weeks = [w.week(sunday + datetime.timedelta(days=7 * n)) for n in range(2)]
        tag, late = dj.run_tag(entry["cells"], {entry["cells"]: entry}), set(w.tags.values()) - set(weeks[1])
        ok(late == {tag} and tag not in weeks[0], f"a list that {'no night is long enough for' if name == 'long' else 'has no room'}, "
           f"never measured: all the others come ({tag}; {weeks[1]}; missing: {sorted(late)}: {w.why(tag)})")


def release_order_cases(tmp, dj):
    """A list goes before all others for a newer release only while it owes that release numbers (§16, release_first)."""
    print("--- a newer release in the order of a week: first numbers first, then the week's order again")
    # A line shared with another list counts there too, but only for its release. The least measured line sets the turn.
    a, b, c, other = ("a", "b99999"), ("b", "b99999"), ("c", "b99999"), ("a", "v9.0.0")
    lines = {a: {"one", "two"}, b: {"one"}, c: {"one", "three"}, other: {"four"}}
    had = turns_before(lines, [(a, set()), (b, set())])
    early = early_turns(had, [(a, {b, other}), (b, {a, c, other}), (c, set()), (other, set())])
    ok(had == {a: 1, b: 2, c: 0, other: 0} and early == ["b99999: b before c"],
       f"each release has its own turns, including a line measured in two lists ({had}, {early})")
    base = os.path.join(tmp, "release-order")
    os.makedirs(base)
    line = "android litert-lm m/{} short-chat backend=gpu file=m.litertlm"
    new = " engine-build=v9.0.0 beside=v9.0.0"
    for f, more in (("h1", ""), ("h2", new), ("w", ""), ("x", ""), ("y", new), ("z", new + " exclude-on=nb:no-time")):
        rows = [line.format(f)] + ([line.format(f) + more] if more else [])
        Path(base, f + ".cells").write_text("\n".join(rows) + "\n")
    path = {f: os.path.join(base, f + ".cells") for f in ("h1", "h2", "w", "x", "y", "z", "whole")}
    dev = {"platform": "android", "identifier": "NB", "split": [{"cells": path["h1"]}, {"cells": path["h2"]}],
           "extra_cells": [{"cells": path["w"], "every_week": True}, {"cells": path["x"]}, {"cells": path["y"]}, {"cells": path["z"]}]}
    schedule = {"cells": path["whole"], "devices": {"nb": dev}}
    zone = datetime.datetime.now().astimezone().tzinfo
    at = lambda d, h=3: datetime.datetime(2099, 1, d, h, tzinfo=zone)  # noqa: E731  (Monday: the 12th)

    def first(day, *made, hour=2):
        """What goes first at `hour` of `day`, after these sessions: (file, day, has records of the release)."""
        camps = {f"c{i}": path[f] for i, (f, *_) in enumerate(made)}
        gate = {f"c{i}": {"releases": ["v9.0.0"]} for i, (_, _, got) in enumerate(made) if got}
        with mock.patch.object(dj, "device_key_of", lambda d: "nb"):
            left = dj.plan_left(schedule, dev, [(at(d), f"c{i}") for i, (_, d, _) in enumerate(made)][::-1], camps, at(12 if day < 19 else 19, 0),
                                gate, now=at(day, hour))
            args = argparse.Namespace(cells=None, week_left=left, part_entry=None, rerun_files={})
            runs = [dj.payload_plan(schedule, dev, args, {"window_halves": halves}) for halves in (True, False)]
        name = lambda f: os.path.basename(f)[:-6]  # noqa: E731
        return " ".join(map(name, left.get("first") or [])), *(" ".join(name(p.cells) for p in r) for r in runs)
    old = [(f, d, False) for f, d in (("h1", 5), ("h2", 5), ("w", 6), ("x", 6), ("y", 7), ("z", 7))]
    got = {"never measured": first(12, *old), "one has its numbers": first(13, *old, ("h2", 12, True)),
           "all have": first(12, *old[:1], ("h2", 5, True), *old[2:4], ("y", 7, True), old[5]),
           "tried, no record": first(13, *old, ("h2", 12, False)),
           "of the whole set": first(12, ("whole", 5, True), *old[2:])}
    want = {"never measured": ("h2 y", "h2 y h1 w x z", "whole y w x z"), "one has its numbers": ("y", "y h1 w x z", "y h1 w x z"),
            "all have": ("", "h1 h2 w x y z", "whole w x y z"), "tried, no record": ("y", "y h1 w x z", "y h1 w x z"),
            "of the whole set": ("y", "y h1 h2 w x z", "y whole w x z")}
    ok(got == want, f"a list goes first until a counted session has records of the release, then in the week's order ({got})")
    three = [("h2", 12, False), ("w", 13, False), ("h2", 13, False), ("h2", 14, False)]
    waiting = [r for r in old if r[0] != "x"]
    got = {"three nights, one waits": first(15, *waiting, *three)[0], "none waits": first(15, *old, *three)[0],
           "the third night itself": first(14, *waiting, *three, hour=5)[0], "two nights": first(14, *waiting, *three[:3])[0],
           "the next week": first(19, *waiting, *three)[0]}
    ok(got == {"three nights, one waits": "", "none waits": "y", "the third night itself": "y", "two nights": "y", "the next week": "h2 y"},
       f"at most three nights of a week go to such lists while another one waits longer than two weeks ({got})")
    # h1, h2 and w come every week, y does not; they had three nights in the week before, or two
    apart, together = [("h1", 5, False), ("h2", 6, True), ("w", 7, False)], [("h1", 5, False), ("h2", 5, True), ("w", 7, False)]
    others = [("x", 6, False), ("y", 8, False), ("z", 8, False)]
    got = {name: first(day, *week, *others, *more)[0] for name, day, week, more in (
        ("four nights left for three", 15, apart, ()), ("three for three", 16, apart, ()), ("three for two", 16, together, ()),
        ("three for two, one has run", 16, apart, (("w", 13, False),)), ("a list of every week goes first all the same", 18, [("h2", 6, False), apart[2]], ()))}
    ok(got == {"four nights left for three": "y", "three for three": "", "three for two": "y", "three for two, one has run": "y",
               "a list of every week goes first all the same": "h2"},
       f"no list goes first for a release while the lists of every week need all nights that are left of it, but one of theirs ({got})")

    # calendars: a night has time for one list, each had its last session in the week before the release came (Sunday the 11th)
    many = ["h1", "h2", "w", "p1", "p2", "p3", "r1", "r2", "r3"]        # h2 and the r have lines of the release; h1, h2 and w come every week
    where = {f: os.path.join(base, f"cal-{f}.cells") for f in many}
    note = "# beside twins (2099-01-11): each line with beside=v9.0.0 runs the v9.0.0 release in the same set of runs as the pinned line\n"
    phone = dict(dev, split=[{"cells": where["h1"]}, {"cells": where["h2"]}],
                 extra_cells=[{"cells": where["w"], "every_week": True}, *({"cells": where[f]} for f in many[3:])])

    def calendar(nights, tried=lambda f: True, known=True, came=(0,), can=lambda f: True):
        """The list of each of `nights` (0: the first one after Sunday the 11th). `tried`: whether the lines of a list had a try in it;
        `known`: whether the day on which the release came is; `came`: the first night after each release, one in the place of the one
        before; `can`: whether a list could run. `moved` gets what the job says of a night that goes to a list that waited."""
        made, camps, gate, out = [], {}, {}, []
        for i, f in enumerate(("h2", "p2", "h1", "r1", "w", "p1", "r2", "p3", "r3")):
            made.append((at(2) + datetime.timedelta(days=i), f"old{i}"))
            camps[f"old{i}"] = where[f]
        with mock.patch.object(dj, "device_key_of", lambda d: "nb"), mock.patch.object(
                dj.hold_eta, "release_days", dj.hold_eta.release_days if known else lambda path: {}):
            for n in nights:
                k = sum(n >= first for first in came)
                tag, day = f"v9.{k - 1}.0", datetime.date(2099, 1, 11) + datetime.timedelta(days=came[k - 1])
                above = note.replace("v9.0.0", tag).replace("2099-01-11", f"{day}")
                for f in many:
                    its = above + line.format(f) + f" engine-build={tag} beside={tag}\n" if k and (f == "h2" or f[0] == "r") else ""
                    Path(where[f]).write_text(line.format(f) + "\n" + its)
                now = at(12, 2) + datetime.timedelta(days=n)
                left = dj.plan_left(schedule, phone, sorted(made, reverse=True), camps, dj.week_start(now), gate, now=now,
                                    can=lambda path: can(os.path.basename(path)[4:-6]))
                if left.get("moved"):
                    moved[n] = dj.moved_words(phone, left)
                args = argparse.Namespace(cells=None, week_left=left, part_entry=None, rerun_files={})
                f = next(f for p in dj.payload_plan(schedule, phone, args, {"window_halves": True}) for f in many if where[f] == p.cells and can(f))
                made.append((now + datetime.timedelta(hours=1), f"n{n}"))
                camps[f"n{n}"] = where[f]
                gate[f"n{n}"] = {"releases": [tag]} if k and (f == "h2" or f[0] == "r") and tried(f) else {}
                out.append(f)
        return out
    moved = {}
    once, second, never = range(0, 70, 7), range(0, 112, 2), lambda f: False  # noqa: E731
    got = {name: " ".join(said) for name, said in {
        "one night a week": calendar(once), "one in two weeks": calendar(range(0, 140, 14)), "without the day": calendar(once, known=False),
        "no room for any line": calendar(once, never), "no room in the first": calendar(once, lambda f: f != "h2")}.items()}
    ok(got == {**dict.fromkeys(("one night a week", "one in two weeks"), "h2 r1 h1 h2 h1 h2 h1 h2 h1 h2"), "without the day": "h2 r1 r2 r3 h1 h2 h1 h2 h1 h2",
               **dict.fromkeys(("no room for any line", "no room in the first"), "h2 r1 r2 h1 h2 h1 h2 h1 h2 h1")},
       f"a newer release holds no list back for longer than two weeks: then the week's order holds, as without one, but the release's "
       f"first two nights stay its own ({got})")
    got = " ".join(calendar((0, 1, 6, 7, 8, 9), came=(4,)))
    ok(got == "h2 h1 w h2 r1 r2", f"a release that comes on a Thursday before two lost nights takes no turn from the lists of every week ({got})")
    twice = os.path.join(base, "twice.cells")
    Path(twice).write_text(note + note.replace("-01-11", "-01-08") + note.replace("v9.0.0", "b7") + note.replace("2099-01-11", "2098-02-30") + "# beside twins, by hand\n")
    days = {name: f"{day:%m-%d}" for name, day in dj.hold_eta.release_days(twice).items()}
    ok(days == {"v9.0.0": "01-08", "b7": "01-11"} and dj.hold_eta.release_days(twice + ".gone") == {},
       f"the day a release came is the first one of its notes ({days})")
    same = {name: (calendar(nights, tried), calendar(nights, tried, known=False)) for name, nights, tried in (
        ("seven nights", range(28), lambda f: True), ("no room, until a list has waited 14 days", range(17), never), ("every second night", second[:14], lambda f: True))}
    ok(all(new == old for new, old in same.values()), f"with seven nights a week, and with every second one, the plan is the one it was ({same})")
    full, half = calendar(range(84), never), calendar(second, never)
    weeks = [full[i:i + 7] for i in range(0, 84, 7)]
    ok(all({"h1", "h2", "w"} <= set(week) for week in weeks) and set(full) == set(half) == set(many),
       f"a release whose lines never have room takes no turn from a list of every week, and keeps no other out "
       f"({' | '.join(map(' '.join, weeks))}; every second night: {' '.join(half)})")

    # releases that follow each other: turns with the lists that wait
    ok(moved == {}, f"a release that follows no other gives no night of its own away ({moved})")
    got = " ".join(calendar(once, came=once))
    ok(got == "h2 h2 h1 h2 w h2 h1 h2 w h2" and moved.get(14) == "the new release's first night is tomorrow: cal-h1 had waited 22 days" and set(moved) == {14, 28, 42, 56},
       f"with one night a week and a release every week the two take turns, and the night says so ({got}; {moved})")
    moved.clear()
    off = (0, 1, *range(15, 22))
    got = " ".join(calendar(off, came=(0, 15)))
    ok(got == "h2 r1 h1 h2 r1 w p2 p1 h1" and set(moved) == {15},
       f"after nights that were lost a list that waited has this night, the release the very next one, whatever waits then ({got}; {moved})")
    moved.clear()
    lists = ("h2", "r1", "r2", "r3")
    got = {"one after the other": " ".join(calendar(off[:6], came=(0, 15), can=lists.__contains__)),
           "no room for its lines": " ".join(calendar(second[:12], never, can=lists.__contains__)),
           "the same, and no list held back": " ".join(calendar(second[:12], never, known=False, can=lists.__contains__))}
    ok(list(got.values()) == ["h2 r1 h2 r1 r2 r3", *["h2 r1 r2 r3 h2 r1 r2 h2 r1 r2 r3 h2"] * 2] and moved == {},
       f"lists that could not run take no night from a release ({got}; {moved})")

    # each firing of a night gives the same answer; what the evening step found, a night reads
    def turn(*tonight, now=at(27, 2), also=(), **more):
        """(first, due, moved) in the night of `now`: h1 waits, a release came on the 26th and another one two weeks before it. `also`: more
        sessions, (day, list)."""
        made = [(at(2) + datetime.timedelta(days=i), f) for i, f in enumerate(("h1", "w", "p1", "p2", "p3", "r2", "r3"))]
        made += [(at(12), "h2"), (at(13), "r1"), *((at(27), f) for f in tonight), *((at(d), f) for d, f in also)]
        made.sort(key=lambda m: m[0])
        gate = {f"c{i}": {"releases": ["v9.0.0"]} for i, (t, f) in enumerate(made) if t >= at(12) and f in ("h2", "r1", "r2")}
        turns = []
        with mock.patch.object(dj, "device_key_of", lambda d: "nb"):
            left = dj.plan_left(schedule, phone, [(t, f"c{i}") for i, (t, _) in enumerate(made)][::-1], {f"c{i}": where.get(f, path["whole"]) for i, (_, f) in enumerate(made)},
                                at(26, 0), gate, now=now, turns=turns, **more)
        short = lambda files: " ".join(os.path.basename(f)[4:-6] for f in files)  # noqa: E731
        return short(left.get("first") or []), list(turns[0].due), turns[0].moved and (short(turns[0].moved[:1]), turns[0].moved[1]), "moved" in left
    calendar((15,), came=(0, 15))       # writes the lists as they are then
    own = ("h2 r1 r2 r3", ["v9.1.0"], None, False)
    with mock.patch.object(dj, "LOG_DIR", base):
        got = {"first firing": turn(), "second, the list has run": turn("h1", now=at(27, 5)), "second, it has not": turn("w", now=at(27, 5))}
        ok(got == {"first firing": ("h1", [], ("h1", 25), True), "second, the list has run": ("", [], ("h1", 25), False),
                   "second, it has not": ("h1", [], ("h1", 25), True)}, f"each firing of a night gives the same answer ({got})")
        # h1 was to have the 27th and did not run; w did, and had not waited
        often = [(11, "w"), (21, "r2"), (22, "w")]
        got = {"before": turn(also=often), "after": turn(also=[*often, (27, "w")], now=at(28, 2))}
        ok(got == {"before": ("h1", [], ("h1", 25), True), "after": own}, f"a night given away is given away once, whatever ran in it ({got})")
        one = turn(also=[*often, (27, "both halves")], now=at(28, 2))      # h2 had its night there, without a try for its lines
        ok(one == ("p1", [], ("p1", 24), True), f"a session of the whole set is one for a release when one of its halves is ({one})")
        one = turn(also=[(20, "h1"), *often], now=at(31, 2))     # h1, h2 and w are still to run, and one night comes after this one
        ok(one == ("h2", [], None, False), f"no list that waits takes a night that the lists of every week need ({one})")
        # h2 has had the release's first night, without a try, and p1 the one after it: this one is the release's, but h1 and w are still to run
        one = turn(also=[(20, "h1"), *often, (28, "h2"), (30, "p1")], now=at(31, 2))
        ok(one == ("", [], None, False), f"nor does a release that follows another ({one})")
        said = {}
        for name, night in (("this evening", "2099-01-26"), ("the evening before", "2099-01-25")):
            dj.save_sent_ahead("nb", {"night": night, "key": "nb", "cannot": [where[f] for f in ("h1", "w", "p1", "p2", "p3")]})
            said[name] = turn()
        ok(said == {"this evening": own, "the evening before": got["before"]}, f"a night takes what its own evening found, and no other's ({said})")
        os.unlink(dj.sent_ahead_path("nb"))
        left, now = {"moved": (where["p1"], 15)}, datetime.datetime(2099, 1, 27, 2)
        said = [dj.moved_untold("nb", phone, left, now)]
        for night in ("2099-01-20", "2099-01-27"):
            Path(base, "ledger.tsv").write_text(f"{night} 02:00:00\tx\tnb\tok{said[0]}\n")
            said.append(dj.moved_untold("nb", phone, left, now))
        os.unlink(os.path.join(base, "ledger.tsv"))
        ok(said == ["; the new release's first night is tomorrow: cal-p1 had waited 15 days"] * 2 + [""] and dj.moved_untold("nb", phone, {}, now) == "",
           f"the ledger has it once a night ({said})")

    with mock.patch.object(dj, "device_key_of", lambda d: "nb"):
        left = dj.sitting_left(schedule, "nb", dev, argparse.Namespace(cells=None), now=at(12, 2), rows=[], admitted={}, skip=set(),
                               session_cells={}, session_gate={})
    ok(left and left.get("first") == [path["h2"], path["y"]], f"a sitting of a week with nothing in it has them first too ({left})")

    rel, cells = "results/raw/2099-01-12-dashboard-v1-nb-y-android", "y.cells"
    os.makedirs(os.path.join(base, rel))
    name = "litert-lm-gpu_m_y_short-chat{}_1.json"
    rows = [dict(campaign=rel, device="NB", runtime="litert-lm-gpu", model_id="m/y", task="short-chat", source=name.format(s))
            for s in ("", "__besidev9.0.0")]
    said = []
    with mock.patch.object(dj, "ROOT", base):
        for n in (1, 2):
            with mock.patch.object(dj, "sitting_rows", lambda dirs, n=n, **_: rows[:n]):
                dj.write_session(rel, {"cells": cells, "releases": dj.measured_releases(rel, cells, "NB")})
                said.append(dj.load_session_gate().get(rel, {}).get("releases"))
    ok(said == [None, ["v9.0.0"]], f"SESSION.json names the releases a run has records of, the pinned line's are none ({said})")

    # a release whose lines come into the lists between two weeks
    w = WeekBench(tmp, dj, "pixel8a", "release-arrives", 41.9, ("t",), str(pinned_tree(tmp, "arrives-pinned")))
    sunday, link = datetime.datetime(2099, 1, 4), os.path.join(w.base, "matrices")
    before = w.week(sunday)
    os.unlink(link)
    os.symlink(os.path.join(released_tree(tmp, "arrives-released")[0], "matrices"), link)
    with_lines = [tag for f, tag in w.tags.items() if dj.hold_eta.releases_beside(os.path.join(w.base, f), w.key)]
    evening = sunday + datetime.timedelta(days=7, hours=20, minutes=30)
    with w.week_on(evening):
        args = argparse.Namespace(cells=None, one_part=True, skip_tonight=set(), part_entry=None, rerun_files={}, profile=False)
        args.week_left = dj.sitting_left(w.schedule, w.key, w.dev, args, now=(evening + datetime.timedelta(hours=6)).astimezone())
        runs = [w.tags[r.cells] for r in dj.payload_plan(w.schedule, w.dev, args, {"window_halves": True})]
        order = [w.tags[f] for f in dj.week_files(w.schedule, w.key, w.dev, evening + datetime.timedelta(hours=6))[1]]
    ok(runs[:len(with_lines)] == with_lines and order == runs, f"the evening step has them in the night's order ({order}; {runs})")
    w.week(sunday + datetime.timedelta(days=7))
    said = {w.tags[w.done[c][0]] for c, g in w.gates.items() if g.get("releases")}
    late = {tag for tag, out in w.left_out.items() if set(out.values()) <= {dj.beside_guard.NO_TURN, dj.beside_guard.NO_WEEK}}
    ok(said and not said & late and said | late == set(with_lines),
       f"the SESSION.json of each of these runs names the release, but of those that ran without its lines, and of no other ({sorted(said)}; {sorted(late)})")
    nights = {tag: [a.date() for a, _, _ in runs if a > sunday + datetime.timedelta(days=7)] for tag, runs in w.took.items()}
    monday = (sunday + datetime.timedelta(days=8)).date()
    ran = [tag for tag, days in nights.items() if days and days[0] == monday]
    ok(before and len(with_lines) > 1 and with_lines[0] in ran and said.intersection(ran) and all(
        nights.get(tag) and nights[tag][0] <= monday + datetime.timedelta(days=n) for n, tag in enumerate(with_lines)),
       f"a release whose lines are new in {with_lines}: its first numbers come the first night, these lists one a night at least ({ran}; {nights})")

    ok(w.ran_releases(path["h2"], {}) == ["v9.0.0"] and not w.ran_releases(path["h2"], {"litert-lm/v9.0.0"}),
       "only a build that ran gives the list a turn of its release")

    # Two lists of one hour each and one hour left for a release. A list that waits its turn still has time.
    f, g = list(w.tags)[:2]
    first = [(f, {"b99999": 0, "v9.0.0": 0}), (g, {"b99999": 1})]
    w.settle(first, first, lambda cells, out: 3600 * (1 + len(dict(first)[cells]) - len(out)), dj.beside_turns.Nights(10800, 10800, 0))
    ok(w.time_for == {(w.tags[f], "b99999"), (w.tags[g], "b99999")},
       f"only the release that had no time gives up its turn ({w.time_for})")


def cut_list_cases(tmp, dj):
    """A list whose sittings are cut again and again goes behind the others (§16, cut_lists): by the folders that such
    sittings leave, then in weeks by the job's own code."""
    print("--- the order of a week: a list that is cut every night keeps none of the others from coming")
    zone = datetime.datetime.now().astimezone().tzinfo
    at = lambda d, h=2: datetime.datetime(2099, 1, d, h, tzinfo=zone)  # noqa: E731  (Monday: the 12th)
    phone = {"platform": "android", "identifier": "NB", "display": "p", "split": [{"cells": f"m-android-{h}.cells"} for h in ("a", "b1")],
             "extra_cells": [{"cells": "w.cells", "tag": "w", "every_week": True}, {"cells": "x.cells", "tag": "native-b1"}]}
    iphone = {"platform": "iphone", "identifier": "IP", "display": "i", "parts": [{"tag": t, "cells": f"{t}.cells"} for t in ("t", "k", "b1")]}
    schedule = {"cells": "whole.cells", "devices": {"nb": phone, "ip": iphone}}
    tags = {"nb": {"a": "m-android-a.cells", "b1": "m-android-b1.cells", "w": "w.cells", "native-b1": "x.cells", "": "whole.cells"},
            "ip": {t: f"{t}.cells" for t in ("t", "k", "b1")}}
    counted = {"nb": (("m-android-b1.cells", 5), ("w.cells", 6), ("x.cells", 7)), "ip": (("t.cells", 5), ("b1.cells", 6))}

    def order(name, key, day, *tries, made=()):
        """The runs of the night of `day` after these tries: (tag, day, "lost", "killed" or "hand"[, the name's end])."""
        base = os.path.join(tmp, "cut-" + re.sub(r"\W", "-", name))
        raw, platform = os.path.join(base, "results", "raw"), {"nb": "android", "ip": "ios"}[key]
        os.makedirs(raw)
        for tag, d, how, *end in tries:
            stem = f"2099-01-{d:02d}-dashboard-v1-{key}"
            stem, last = (stem + "".join(end), f"-{tag}" if tag else "") if key == "nb" else (f"{stem}-{tag}" + "".join(end), "")
            for camp in (f"{stem}{last}", *(() if how == "hand" else (f"{stem}-anchor",))):
                os.makedirs(os.path.join(raw, f"{camp}-{platform}"), exist_ok=True)
            if how == "day":
                Path(raw, f"{stem}{last}-{platform}", "SESSION.json").write_text(json.dumps({"admitted": False, "verdict": "LOST", "by_day": True}))
            if how == "lost":
                Path(raw, f"{stem}{last}-{platform}", "SESSION.json").write_text(json.dumps({"admitted": False, "verdict": "LOST"}))
        rows, camps = [], {}
        for i, (f, d) in enumerate((*counted[key], *made)):
            camps[f"results/raw/2099-01-{d:02d}-dashboard-v1-{key}-c{i}-{platform}"] = f
            rows.append({"campaign": list(camps)[-1], "platform": platform, "device": schedule["devices"][key]["identifier"],
                         "timestamp": at(d).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        dev, said = schedule["devices"][key], []
        with mock.patch.multiple(dj, ROOT=base, LOG_DIR=base, load_rows=lambda path=None: rows, load_admission=dict, load_session_cells=lambda: camps,
                                 load_session_gate=dict, device_key_of=lambda d: key), \
                mock.patch.object(dj.regression_watch, "retake_sitting_dirs", lambda root: set()):
            args = argparse.Namespace(cells=None, part_entry=None, rerun_files={}, release_by=None)
            if key == "ip":
                runs = [p["cells"] for p in dj.week_parts(schedule, key, dev, at(day))[0]]
            else:
                args.week_left = dj.sitting_left(schedule, key, dev, args, now=at(day))
                runs = [p.cells for p in dj.payload_plan(schedule, dev, args, {"window_halves": ("whole.cells" not in [tags[key][t[0]] for t in tries])})]
                evening = dj.week_files(schedule, key, dev, at(day))[1]
                ok(evening == runs or "whole.cells" in runs, f"cut lists: {name}: the evening step has the night's order ({evening}; {runs})")
            for _ in range(2):
                said.append(dj.behind_untold(schedule, key, dev, at(day)))
                Path(base, "ledger.tsv").write_text(f"2099-01-{day}\t{key}\tx{said[-1]}\n")
        name_of = {f: t or "set" for t, f in tags[key].items()}
        return " ".join(name_of[f] for f in runs), said
    lost = [("a", 12, "lost"), ("a", 13, "lost")]
    got = {
        "one try": order("one try", "nb", 13, lost[0]), "two": order("two", "nb", 14, *lost),
        "both the same night": order("both the same night", "nb", 13, lost[0], ("a", 12, "lost", "-r2")),
        "killed": order("killed", "nb", 14, ("a", 12, "killed"), ("a", 13, "killed")),
        "by hand": order("by hand", "nb", 14, ("a", 12, "hand"), ("a", 13, "hand")),
        "given back by day": order("given back by day", "nb", 14, ("a", 12, "day"), ("a", 13, "day")),
        "one counted since": order("one counted since", "nb", 13, ("a", 5, "lost"), ("a", 6, "lost"), lost[0], made=(("m-android-a.cells", 8),)),
        "the end of the week": order("the end of the week", "nb", 18, *lost), "a new week": order("a new week", "nb", 19, *lost),
        "and cut again": order("and cut again", "nb", 20, *lost, ("a", 19, "lost")),
        "tries of two weeks": order("tries of two weeks", "nb", 20, lost[0], ("a", 19, "lost")),
        "an extra list": order("an extra list", "nb", 14, ("w", 12, "lost"), ("w", 13, "killed")),
        "a name that ends like another": order("a name that ends like another", "nb", 14, ("native-b1", 12, "lost"), ("native-b1", 13, "lost")),
        "two lists": order("two lists", "nb", 16, *lost, ("w", 14, "lost"), ("w", 15, "lost")),
        "the whole set": order("the whole set", "nb", 14, ("", 12, "lost"), ("", 13, "lost")),
        "a part, one try": order("a part, one try", "ip", 13, ("k", 12, "lost")),
        "a part": order("a part", "ip", 14, ("k", 12, "lost"), ("k", 13, "killed", "-r2"))}
    want = {"one try": "a b1 w native-b1", "two": "b1 w native-b1 a", "both the same night": "b1 w native-b1 a", "killed": "b1 w native-b1 a",
            "by hand": "a b1 w native-b1", "given back by day": "a b1 w native-b1", "one counted since": "b1 a w native-b1", "the end of the week": "b1 w native-b1 a", "a new week": "a b1 w native-b1",
            "and cut again": "b1 w native-b1 a", "tries of two weeks": "b1 w native-b1 a", "an extra list": "a b1 native-b1 w",
            "a name that ends like another": "a b1 w native-b1", "two lists": "b1 native-b1 a w", "the whole set": "w native-b1 set",
            "a part, one try": "k t b1", "a part": "t b1 k"}
    ok({n: g[0] for n, g in got.items()} == want, f"cut lists: two tries since the last counted session, then behind the others, one try a week "
       f"({ {n: g[0] for n, g in got.items() if g[0] != want[n]} or 'all as wanted'})")
    late = {n for n, w in want.items() if w.split()[-1] != "native-b1" and n != "a part, one try"} | {"a name that ends like another"}
    ok(all(bool(g[1][0]) == (n in late) and g[1][1] == "" for n, g in got.items()) and got["a part"][1][0] == (
        "; list k was cut on 2099-01-12 and again on 2099-01-13: it goes behind the others, with one try a week, until a sitting of it counts"),
       f"cut lists: the ledger says it once ({ {n: g[1] for n, g in got.items() if bool(g[1][0]) != (n in late) or g[1][1]} or got['a part'][1][0]})")

    sunday = datetime.datetime(2099, 1, 4)
    w = WeekBench(tmp, dj, "pixel8a", "cut-every-night", 25.3, ("t",), str(pinned_tree(tmp, "cut-pinned")))
    weeks = [w.week(sunday)]
    w.cut = "qwen17", sunday + datetime.timedelta(days=7)
    for n in (1, 2, 3):
        weeks.append(w.week(sunday + datetime.timedelta(days=7 * n)))
    others = set(w.tags.values()) - {w.cut[0]}
    # one night at its own place; in another one of the week it is tried only when no other list is left for that week
    early, nights = [], []
    for n in range(3):
        monday = w.cut[1] + datetime.timedelta(days=1 + 7 * n)
        in_week = lambda at: monday <= at < monday + datetime.timedelta(days=7)  # noqa: B023, E731
        tries = sorted(t for t in w.tries.values() if in_week(t))
        made = {tag: min(begins) for tag, runs in w.took.items() if (begins := [b for b, _, _ in runs if in_week(b)])}
        begins = [b for o in others for b, _, _ in w.took.get(o, ())]
        for t in tries[1 if n else 2:]:
            tonight = [b for b in begins if b.date() == t.date()]
            if any(made.get(o, t) >= t for o in others) and not (tonight and max(tonight) < t):
                early.append(f"{t:%a %d %H:%M}")
        nights.append(len({t.date() for t in tries}))
    ok(w.cut[0] in weeks[0] and all(others <= set(x) for x in weeks[2:]) and len(others - set(weeks[1])) <= 1 and all(nights) and not early,
       f"cut lists: a storage half that is cut every night: every other list comes in each week ({[len(x) for x in weeks]} of {len(w.tags)}, "
       f"missing {[sorted(others - set(x)) for x in weeks]}), and after its tries it comes only behind the lists of a night "
       f"(nights with a try, by week: {nights}; before another list: {early})")


class FakeIPhone:
    """The bench app's container behind the two device tools (iphone_store.call): its files in bytes, the phone's free
    space, what was deleted, copied and downloaded."""
    HUB, TMP, BUNDLES = "Library/Caches/huggingface/hub/", "tmp/", "Documents/CoreAIModels/"

    def __init__(self, free):
        self.files, self.room, self.removed, self.brought, self.calls = {"Documents/results/r.json": 20000}, free, [], [], []
        self.listing_fails = self.locked = 0
        self.ran, self.rate = [], 0.0       # the short chats of Core AI bundles, and what the next one gives
        self.wireless = False   # reached over Wi-Fi alone: its free space cannot be read
        self.under = {}         # {kind of tool: whether each one of it ran under the phone's hold}
        self.speed = None       # bytes a second of the app's downloads during a run; None: they take no time
        self.breaks = {}        # {bundle: the bytes of its largest file that arrive before its next copy breaks off}
        with open(os.path.join(ROOT, "models", "extra-catalog.json"), encoding="utf-8") as fh:
            self.beyond = self.names(json.load(fh))     # the models the app's build does not name
        self.listed, self.lists, self.refuses = set(), 0, 0     # those of the list it has; lists sent; copies of one it refuses
        self.screen = "20:31\nPhotos\nSettings\n"     # the text on it; None: no picture of it comes
        self.items = {}         # (runtime, model): Item

    @staticmethod
    def names(catalog):
        return {f"{runtime} {m['id']}" for runtime, models in catalog.items() if runtime[0] != "_" for m in models}

    @property
    def unknown(self):
        return self.beyond - self.listed

    @property
    def free(self):
        return self.room - sum(self.files.values()) + 20000

    def model(self, item):
        """The app has downloaded a model: a blob, and a link of its name that the listing shows with a few bytes."""
        blob = f"{item.folder}blobs/{hashlib.sha256(item.name.encode()).hexdigest()}"
        self.files[blob] = item.size or int(3e8)
        self.files[f"{item.folder}snapshots/abc/{item.file or 'model.safetensors'}"] = 76

    def cache(self, item):
        if item.cached:
            self.files[f"{self.TMP}{item.cached}_123_mldrift_weight_cache.bin"] = int((item.size or 3e8) * 1.27)

    def call(self, cmd, timeout=0):
        import iphone_store

        def arg(name):
            return cmd[cmd.index(name) + 1]
        if "processes" in cmd:
            self.calls.append("processes")
            return 0, "1   /sbin/launchd"
        what = next((w for w in ("lockdown", "rm", "files", "screenshot", "swiftc", "to", "launch") if w in cmd), "read")
        self.calls.append(what)
        self.under[what] = self.under.get(what, True) and iphone_store.RUN is not None
        if what == "swiftc":
            open(arg("-o"), "w").close()
            return 0, ""
        if what == "screenshot":
            if self.screen is None:
                return 1, "ERROR: no picture over this connection"
            with open(arg("--destination"), "w") as fh:
                fh.write(self.screen)
            return 0, ""
        if what == "read":
            with open(cmd[1]) as fh:
                return 0, fh.read()
        if what == "lockdown" and self.wireless:
            return 1, "Device is not connected"
        if what == "lockdown":
            return 0, f'{{\n    "AmountDataAvailable": {int(self.free)},\n    "TotalDataAvailable": 99999999999\n}}\n'
        if what == "files":
            if self.listing_fails:
                self.listing_fails -= 1
                return 1, "ERROR: The operation could not be completed. (com.apple.dt.CoreDeviceError error 3.)"
            with open(arg("-j"), "w") as fh:
                json.dump({"result": {"files": [{"relativePath": p, "resources": {"isDirectory": False},
                                                 "metadata": {"size": n}} for p, n in self.files.items()]
                                      + [{"relativePath": "Documents", "resources": {"isDirectory": True}, "metadata": {}}]}}, fh)
            return 0, ""
        if what == "rm":
            path = cmd[cmd.index("rm") + 2]
            gone = [p for p in self.files if p == path or p.startswith(path + "/")]
            for p in gone:
                del self.files[p]
            self.removed.append(path)
            return (0, "") if gone else (1, "not found")
        if what == "to" and arg("--destination") == "Documents/models/extra-catalog.json":
            self.lists += 1
            if self.refuses:
                self.refuses -= 1
                return 1, "ERROR: The copy to Somebody's iPhone failed. (com.apple.dt.CoreDeviceError error 7000.)"
            with open(arg("--source"), encoding="utf-8") as fh:
                self.listed = self.names(json.load(fh))
            return 0, ""
        if what == "to":
            source = arg("--source")
            left = self.breaks.pop(os.path.basename(source), None)
            for d, _, names in os.walk(source):
                for n in names:
                    p = os.path.join(d, n)
                    size = os.path.getsize(p)
                    self.files[arg("--destination") + "/" + os.path.relpath(p, source)] = (
                        size if left is None or n != "main.mlirb" else min(left, size))
            if left is not None:
                return 124, f"no answer in {timeout:.0f} s"
            self.brought.append(arg("--destination"))
            return 0, ""
        if self.locked:
            return 1, "ERROR: Unable to launch because the device was not, or could not be, unlocked."
        if f"{arg('--runtime')} {arg('--model-id')}" in self.unknown:
            return 0, f"YARDSTICK_FATAL model={arg('--model-id')} not_in_catalog runtime={arg('--runtime')}\n"
        item = self.items[arg("--runtime"), arg("--model-id")]
        if item.bundle:
            self.ran.append(item.name)
            return 0, (f"YARDSTICK_BEGIN runtime=core-ai\nYARDSTICK_RUN_OK run=1 cold=1 decode_tok_s=1.00 x=1\n"
                       f"YARDSTICK_RUN_OK run=2 cold=0 decode_tok_s={self.rate:.2f} decode_tok_s_wall=9.99\n" if self.rate else
                       "YARDSTICK_BEGIN runtime=core-ai\nYARDSTICK_RUN_FAIL run=1 error=failedToSpecialize\n")
        if self.free < (item.size or 0):
            return 0, "YARDSTICK_RUN_FAIL run=1 error=Model download failed: No space left on device\n"
        self.model(item)
        self.brought.append(item.model)
        return 0, "YARDSTICK_RUN_OK run=1\n"


class IPhoneWeek(WeekBench):
    """The iPhone's own evenings (20:30) and mornings (05:30) by the job's own code, with the real schedule and cells files,
    its rows' lengths on record and the models' real sizes. The phone is free, every session is admitted; a run downloads
    what it still lacks, and its LiteRT-LM rows leave their caches."""
    NATIVE = "matrices/dashboard-native-v1-ios.cells"

    def __init__(self, tmp, dj, name, free=31.9, there=("t", "b1", "b2", "a"), bundles=True, with_4b=False):
        NightBench.__init__(self, tmp, dj, name)
        self.key, self.red, self.done, self.took, self.low, self.last = "iphone18pro", None, {}, {}, float("inf"), {}
        with open(os.path.join(ROOT, "scripts", "testdata", "phone-week.json"), encoding="utf-8") as fh:
            self.lengths = json.load(fh)["lengths"][self.key]
        with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
            schedule = json.load(fh)
        dev = schedule["devices"][self.key]
        dev.update(udid="FAKE", hold=self.dev["hold"], hold_also_check=[])
        os.makedirs(os.path.join(self.base, "matrices"))
        for f in glob.glob(os.path.join(ROOT, "matrices", "*")):
            target = Path(self.base, "matrices", os.path.basename(f))
            if with_4b and target.name == "dashboard-text-v1-ios-b2.cells":
                # Exercise a missing or interrupted copy on a phone that asks for this bundle.
                target.write_text(Path(f).read_text().replace(" exclude=core-ai-bundle-not-on-the-iphone", ""))
            else:
                target.symlink_to(f)
        if not any(p["cells"] == self.NATIVE for p in dev["parts"]):
            # the 1,024 / 256 list of the engines' own benchmarks: a part of its own between a and k
            at = [p["tag"] for p in dev["parts"]].index("k")
            dev["parts"].insert(at, {"tag": "native", "cells": self.NATIVE, "own_set": self.NATIVE, "expected_hours": 1.1})
            with open(os.path.join(self.base, self.NATIVE), "w") as fh:
                fh.write("ios mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3\n" + "".join(
                    f"ios {row} native-benchmark-1024x256 runs=4 cooldown=300\n" for row in (
                        "litert-lm litert-community/gemma-4-E2B-it-litert-lm", "mlx-swift mlx-community/gemma-4-e2b-it-4bit",
                        "llama.cpp unsloth/gemma-4-E2B-it-GGUF/Q4_K_M", "litert-lm litert-community/gemma-4-E4B-it-litert-lm",
                        "mlx-swift mlx-community/gemma-4-e4b-it-4bit", "llama.cpp unsloth/gemma-4-E4B-it-GGUF/Q4_K_M",
                        "litert-lm litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32", "mlx-swift mlx-community/Qwen3-0.6B-4bit",
                        "llama.cpp unsloth/Qwen3-0.6B-GGUF/Q4_K_M", "llama.cpp bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M")))
        for d in ("models", "android", "runtimes", "devices", "scripts", "ops", "ios"):
            os.symlink(os.path.join(ROOT, d), os.path.join(self.base, d))
        self.schedule, self.dev = dict(schedule, devices={self.key: dev}, hold_cli=self.schedule["hold_cli"]), dev
        self.tags = {p["cells"]: p["tag"] for p in dev["parts"]}
        self.iphone, self.bundles = FakeIPhone(float("inf")), os.path.join(self.base, "bundles")
        with self.week_on(datetime.datetime(2099, 1, 5, 2)):
            self.items = {f: dj.iphone_items(dev, f) for f in [self.schedule["anchors"], *self.tags]}
        for f, items in self.items.items():
            for i in items:
                self.iphone.items[i.runtime, i.model] = i
                if i.bundle and bundles:
                    os.makedirs(os.path.join(self.bundles, i.bundle, "tokenizer"), exist_ok=True)
                    for n, size in (("metadata.json", 634), ("tokenizer/tokenizer.json", 11), ("main.mlirb", i.size or 10**8)):
                        with open(os.path.join(self.bundles, i.bundle, n), "wb") as fh:
                            fh.truncate(size)
            if f == self.schedule["anchors"] or self.tags[f] in there:
                self.ran(f)
        self.iphone.room = free * 1e9 + sum(self.iphone.files.values())
        self.pages = []         # {run: what it had to download, what it lacked}

    def ran(self, cells, out=""):
        """A run of `cells` has been on the phone: its models and its LiteRT-LM caches; a bundle only a copy brings. `out`:
        the rows that did not start, as the runner reads them."""
        for i in self.items[cells]:
            if any(line.startswith(i.name + " ") for line in out.splitlines()):
                continue
            if i.repo and not self.has(i):
                self.iphone.model(i)
            self.iphone.cache(i)

    def has(self, item):
        return self.dj.iphone_store.Store(self.iphone.files).has(item)

    def on(self, now, **patches):
        dj, st = self.dj, self.dj.iphone_store
        stack = super().on(now, **{"iphone_attached": lambda u: True, "iphone_runner_busy": lambda u, d: "",
                                   "local_path": lambda k: self.bundles if k == "coreai_bundles" else "",
                                   "recorded_cells": lambda *a: (set(), set()), "launchd_loaded": lambda label: True,
                                   "device_lock_holder": lambda k: None, **patches})
        stack.enter_context(mock.patch.object(st, "call", self.iphone.call))
        stack.enter_context(mock.patch.object(st, "ROOT", pathlib.Path(self.base)))
        # the stand-in bundles have their real sizes: gigabytes of nothing to read
        stack.enter_context(mock.patch.object(st, "sha256_of", lambda p: hashlib.sha256(str(p).encode()).hexdigest()))
        stack.enter_context(mock.patch.dict(dj.PREFLIGHT, {"iphone": lambda dev, dry, files: {}}))
        return stack

    def week_on(self, now, **patches):
        plat = self.dj.CSV_PLATFORM[self.dj.PLATFORM_TOKEN["iphone"]]
        rows = [{"campaign": c, "platform": plat, "device": self.dev["identifier"],
                 "timestamp": at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
                for c, (_, at) in self.done.items()]
        return self.on(now, **{"load_rows": lambda path=None: [dict(r) for r in rows] + self.made_now(plat),
                               "load_session_cells": lambda: {c: f for c, (f, _) in self.done.items()}, **patches})

    def made_now(self, plat):
        """The rows of the sittings made since this firing began."""
        return [{"campaign": c, "platform": plat, "device": self.dev["identifier"],
                 "timestamp": at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
                for c, (_, at) in list(self.done.items())[self.known:]]
    known = 0

    def run(self, cells, platform, camp, env, timeout_s, dry, ddp=None, watch=None, hold=None):
        begin, rel = self.clock.now(), self.dj.campaign_rel(camp, platform)
        lacks = [i.name for i in self.items[cells] if not self.has(i)]
        out = "\n".join([env.get("BENCH_ROWS_OUT", ""), *(f"{name} not_in_catalog" for name in self.iphone.unknown)])
        seconds = self.lengths["stages"][f"matrix|{cells}"][0]
        if self.iphone.speed:
            gone = {i.name for i in self.items[cells] if any(line.startswith(i.name + " ") for line in out.splitlines())}
            names = [f"{c['runtime']} {c['model_id']}" for c in self.dj.load_cells(os.path.join(ROOT, cells)) if c["platform"] == "ios"]
            seconds = (seconds * sum(n not in gone for n in names) / len(names)
                       + sum(i.size or 0 for i in self.items[cells] if i.name in lacks and i.name not in gone) / self.iphone.speed)
        self.pass_time(seconds)
        self.ran(cells, out)
        self.missed = getattr(self, "missed", {})
        self.missed.setdefault(self.tags.get(cells), []).append(env.get("BENCH_ROWS_OUT", "").splitlines())
        self.low = min(self.low, self.iphone.free / 1e9)
        os.makedirs(os.path.join(self.base, rel), exist_ok=True)
        if cells in self.tags:
            self.done[re.sub(r"\d{4}-\d\d-\d\d", f"{begin:%F}", rel, count=1)] = (cells, self.clock.now())
            self.took.setdefault(self.tags[cells], []).append((begin, self.clock.now(), lacks))
        return 0

    def week(self, sunday, nights=7, lost=()):
        first = len(self.done)
        self.last, self.expected = {}, []
        for n in range(nights):
            day = sunday + datetime.timedelta(days=n)
            self.an_evening(day.replace(hour=20, minute=30))
            if n not in lost:
                self.a_night(day + datetime.timedelta(days=1, hours=5, minutes=30))
        return [self.tags[f] for f, _ in list(self.done.values())[first:]]

    def an_evening(self, at, **patches):
        """One evening check -> (exit code, its ledger lines)."""
        self.known = len(self.done)
        self.ledger.clear()
        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.sleep = self.pass_time
        with self.week_on(at, time=clock, **patches):
            code = self.dj.evening_send(self.schedule, argparse.Namespace(only=self.key, dry_run=False, cells=None, part=None))
        self.low = min(self.low, self.iphone.free / 1e9)
        return code, [r["reason"] for r in self.ledger]

    def a_night(self, at, **patches):
        self.known = len(self.done)
        self.ledger.clear()
        self.slept = []
        args = argparse.Namespace(only=self.key, cells=None, no_retake=False, dry_run=False, post_page_out=None, part=None,
                                  no_page_commit=False, suffix=None, started_at=at, release_by=None)
        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})

        def sleep(s):
            self.slept.append(s)
            self.pass_time(s)
        clock.sleep = sleep
        with self.week_on(at, time=clock, **patches):
            code = self.dj.own_firing(self.schedule, args)
        self.sessions = {}
        for d in glob.glob(os.path.join(self.base, "results", "raw", "*", "SESSION.json")):
            with open(d) as fh:
                self.sessions[os.path.basename(os.path.dirname(d))] = json.load(fh)
        shutil.rmtree(os.path.join(self.base, "results", "raw"))
        os.makedirs(os.path.join(self.base, "results", "raw"))
        return code, [r["reason"] for r in self.ledger]


def iphone_weeks_cases(tmp, dj):
    """Four weeks of the iPhone in a row (§17), its six runs with their lengths on record, from the 31.9 GB it had free on
    2026-12-05: every run every week, each with its models there before it starts; also with a lost morning a week. With
    two, five mornings are left for six runs: none is missed two weeks in a row."""
    print("--- four weeks of the iPhone: every run, every week")
    campaign = "results/raw/2026-01-05-dashboard-v1-p-beside-llama.cpp-b99999-ios"
    schedule = dict(devices=dict(p=dict(platform="iphone", identifier="test")))
    row = dict(platform="ios", device="test", timestamp="2026-01-05T05:30:00Z", campaign=campaign)
    ok(dj.device_sessions(schedule, [row], {campaign: True})["p"] == [], "an admitted pair is no part of the iPhone week")
    sunday = datetime.datetime(2099, 1, 4)
    for lost in ((), (0,), (3,), (6,), (0, 1)):
        w = IPhoneWeek(tmp, dj, "iphone-" + ("-".join(map(str, lost)) or "none"))
        weeks = [w.week(sunday + datetime.timedelta(days=7 * n), lost=lost) for n in range(4)]
        left = [[t for t in w.tags.values() if t not in ran] for ran in weeks]
        twice = sorted({t for x, y in zip(left, left[1:]) for t in x if t in y})
        over = [f"{t} {b:%a %H:%M}" for t, runs in w.took.items() for _, b, _ in runs if (b.hour, b.minute) > (8, 0)]
        lacked = {t: x for t, runs in w.took.items() for _, _, x in runs if x}
        done = list(w.done.values())
        at = iter(done)
        said, ends = [], []
        for n, ran in enumerate(weeks):
            mine = [next(at) for _ in ran]
            ends.append((mine[-1][1] - (sunday + datetime.timedelta(days=7 * n + 1))).total_seconds() / 86400)
            said.append(f"week {n + 1}: " + ", ".join(f"{w.tags[f]} {e:%a %H:%M}" for f, e in mine))
        print(f"  mornings lost each week {lost or 'none'} (each run's end): " + "; ".join(said) + f"; least free {w.low:.1f} GB")
        ok((left == [[]] * 4 or len(lost) == 2) and not twice and all(len(set(r)) == len(r) for r in weeks) and len(w.tags) == 6
           and not over and not lacked and w.low > 0 and max(ends) < 8,
           f"iPhone weeks: {len(lost)} lost mornings a week: {'no run is missed twice in a row' if len(lost) == 2 else 'each of the six runs once a week'}, "
           f"done {max(ends):.1f} days after its Monday at the latest, none past 08:00, none short of a model at its start, the "
           f"phone never full (missed {left}; late {over}; lacked {lacked}; {w.low:.1f} GB)")


def iphone_evening_cases(tmp, dj):
    """The evening check (§17): what is missing is brought, what is in the way and the bench's own goes in the keep-list's
    order, and what only a person can mend is in the ledger that evening; the morning passes over what has no room and
    leaves out a row whose bundle is missing."""
    print("--- the evening before: room, models, bundles; the morning after")
    D = datetime.datetime
    evening, morning = D(2099, 1, 4, 20, 30), D(2099, 1, 5, 5, 30)
    st = dj.iphone_store

    # bundles that no app downloads are copied, for every part of the week; the models of tomorrow's part come too
    w = IPhoneWeek(tmp, dj, "ipe-send", free=60, there=("b1", "b2", "a"))
    code, said = w.an_evening(evening)
    brought = sorted(p for p in w.iphone.brought if p.startswith("Documents/"))
    ok(code == dj.EXIT_OK and brought == [f"Documents/CoreAIModels/{b}" for b in ("qwen3_0_6b_4bit_gpu", "qwen3_1_7b_gpu")]
       and all(w.has(i) for i in w.items["matrices/dashboard-text-v1-ios-t.cells"]) and not w.iphone.removed
       and len(said) == 1 and said[0].startswith("evening check: ") and said[0].endswith("tomorrow: t")
       and w.an_evening(evening) == (dj.EXIT_OK, []),
       f"evening: both Core AI bundles and the next part’s models are brought, nothing deleted, one ledger "
       f"line; a second evening finds nothing to do ({brought}, {said})")

    # no room: caches and models of runs that are done or come later go first, a side-loaded file and a stranger's never
    w = IPhoneWeek(tmp, dj, "ipe-room", free=4, there=("t", "b1", "b2", "a"))
    keep = {"Documents/models/litert-lm/own__x/x.litertlm": int(9e9), st.HUB + "models--someone--else/blobs/1": int(8e9)}
    w.iphone.files.update(keep)
    w.iphone.room += sum(keep.values())
    monday = D(2099, 1, 5)
    for i, f in enumerate(list(w.tags)[:3]):          # t, b1, b2 are made this week: a is next
        w.done[f"results/raw/2099-01-0{5 + i}-dashboard-v1-iphone18pro-{w.tags[f]}-ios"] = (f, monday + datetime.timedelta(days=i, hours=7))
    for i in w.items["matrices/dashboard-text-v1-ios-a.cells"]:
        for p in [p for p in w.iphone.files if i.cached and p.startswith(st.TMP + i.cached)]:
            del w.iphone.files[p]
    w.iphone.room = sum(w.iphone.files.values()) + 4e9
    code, said = w.an_evening(D(2099, 1, 7, 20, 30))
    a_there = all(w.has(i) for i in w.items["matrices/dashboard-text-v1-ios-a.cells"])
    ok(code == dj.EXIT_OK and a_there and w.iphone.removed and all(p in w.iphone.files for p in keep)
       and not any(p.startswith("Documents/") for p in w.iphone.removed) and said[0].endswith("tomorrow: a")
       and "entries deleted" in said[0],
       f"evening: with 4 GB free the models this week's runs are done with go, never a file under Documents/ or a model the "
       f"bench does not know; part a has all of its own ({w.iphone.removed[:4]}; {said})")

    # the same with a retake pending of a model that only a run of this week that is done has: it stays
    q4b = "mlx-swift Qwen/Qwen3-4B-MLX-4bit"
    gone = {}
    for name, rows in (("none", []), ("retake", [f"ios {q4b} short-chat runs=4"])):
        w2 = IPhoneWeek(tmp, dj, "ipe-retake-" + name, free=4)
        w2.done.update(w.done)
        of_a = tuple(i.folder for i in w2.items["matrices/dashboard-text-v1-ios-a.cells"] if i.repo)     # a has to come whole
        w2.iphone.files = {p: n for p, n in w2.iphone.files.items() if not p.startswith(of_a)}
        w2.iphone.room = sum(w2.iphone.files.values()) + 4e9
        if rows:
            w2.retake(D(2099, 1, 7, 9), *rows)
        w2.an_evening(D(2099, 1, 7, 20, 30))
        gone[name] = [p for p in w2.iphone.removed if p.endswith(q4b.split()[1].replace("/", "--"))]
    ok(len(gone["none"]) == 1 and gone["retake"] == [], f"evening: a model a pending retake needs does not go ({gone})")

    # a box of iOS on the screen: said that evening, what needs no app goes on, no app is started behind it
    box = "20:31\nPhotos\niOS 27.3 Release\nCandidate Not Installed\nThe update will try again later.\nOK\n"
    got = {}
    for name, screen in (("home", w.iphone.screen), ("box", box), ("none", None), ("wifi", None)):
        w2 = IPhoneWeek(tmp, dj, "ipe-screen-" + name, there=("b1", "b2", "a"))
        w2.iphone.screen, w2.iphone.wireless = screen, name == "wifi"
        t_only = [i for i in w2.items["matrices/dashboard-text-v1-ios-t.cells"]
                  if i.repo and not any(i in w2.items[f"matrices/dashboard-text-v1-ios-{p}.cells"] for p in ("b1", "b2", "a"))]
        w2.iphone.files = {p: n for p, n in w2.iphone.files.items() if not p.startswith(tuple(i.folder for i in t_only))}
        code, said = w2.an_evening(D(2099, 1, 4, 20, 30))
        calls = w2.iphone.calls
        got[name] = (code, said, calls.count("screenshot"), calls.count("swiftc"), "launch" in calls, calls.count("to") - w2.iphone.lists)
    ok(got["home"][0] == dj.EXIT_OK and got["home"][2:5] == (1, 1, True) and "box" not in got["home"][1][0],
       f"evening: a screen without a box: one picture, its reader compiled once, the downloads go on ({got['home']})")
    ok(got["box"][0] == dj.EXIT_DEVICE and got["box"][1][0].startswith(
        'evening check: a box is on the phone\'s screen ("iOS 27.3 Release Candidate Not Installed The update will try again later."): '
        "a person has to tap it away (OK or Later, never Install); ") and got["box"][2:5] == (1, 1, False)
       and got["box"][5] == got["home"][5] > 0,
       f"evening: a box is named with what a person has to do, the bundles still go, no app starts ({got['box']})")
    ok(got["none"][0] == dj.EXIT_OK and got["none"][4], f"evening: a phone that gives no picture is checked as before ({got['none']})")
    ok(got["wifi"][0] == dj.EXIT_DEVICE and "a person has to look at its cable" in got["wifi"][1][0] and got["wifi"][4],
       f"evening: a phone whose free space is not told gets its models, and the ledger names the cable ({got['wifi']})")

    # not enough: the ledger says it that evening, and which part has room; the morning runs that one
    w = IPhoneWeek(tmp, dj, "ipe-short", free=3.0, there=("a",))
    for p in [p for p in w.iphone.files if p.startswith(st.HUB)]:
        w.iphone.files["Documents/other/" + p.replace("/", "_")] = w.iphone.files.pop(p)        # not the bench's to delete
    code, said = w.an_evening(evening)
    ok(code == dj.EXIT_DEVICE and len(said) == 1 and said[0].startswith("evening check: the phone's storage is short, 3.0 GB free: "
                                                                        "t needs ") and "; k needs " in said[0]
       and "Documents/other " in said[0] and said[0].endswith("a person has to make room; no part has room tomorrow")
       and not w.iphone.brought,
       f"evening: a part with no room, even after what the bench may delete, is named with its numbers and the largest other "
       f"folders ({code}; {said})")

    # this host has no copy of a bundle: said in the evening; its row stays out in the morning and the part goes on
    w = IPhoneWeek(tmp, dj, "ipe-bundle", free=60, bundles=False, with_4b=True)
    w.done.update({f"results/raw/2099-01-05-dashboard-v1-iphone18pro-{t}-ios": (f, D(2099, 1, 5, 7)) for f, t in w.tags.items()
                   if t in ("t", "b1", "native")})
    code, said = w.an_evening(D(2099, 1, 5, 20, 30))
    envs = []

    def run(cells, platform, camp, env, *a, **k):
        envs.append((w.tags.get(cells), env.get("BENCH_ROWS_OUT")))
        return w.run(cells, platform, camp, env, *a, **k)
    b2 = ("core-ai", "core-ai/qwen3-4b-gpu", "short-chat", None)
    mcode, msaid = w.a_night(D(2099, 1, 6, 5, 30), run_matrix=run, recorded_cells=lambda rel, f, *a: (
        ({b2, ("mlx-swift", "x", "y", None)}, {("mlx-swift", "x", "y", None)}) if "b2" in rel else (set(), set())))
    out = next((s for c, s in w.sessions.items() if "-b2-ios" in c), {})
    ok(code == dj.EXIT_DEVICE and "b2: the model bundle qwen3_4b_gpu is not whole on the phone and this host has no copy of "
       "it: its row stays out" in said[0] and mcode in (dj.EXIT_OK, dj.EXIT_BUSY) and ("b2", "core-ai core-ai/qwen3-4b-gpu the model bundle "
                                                                       "qwen3_4b_gpu is not on the phone") in envs
       and out.get("admitted") is True and [(r["cell"], r["again"]) for r in dj.not_run.of(out, "no-model")] == [("core-ai core-ai/qwen3-4b-gpu short-chat", "no")]
       and msaid[0] == "ok; not started: core-ai core-ai/qwen3-4b-gpu: the model bundle qwen3_4b_gpu is not on the phone",
       f"a bundle nobody has: named in the evening, its row does not start, the part is made and admitted ({said}; {msaid})")

    # a copy that breaks off at its time limit leaves a bundle that looks whole by its names: its row stays out until a later
    # evening has brought all of it
    w = IPhoneWeek(tmp, dj, "ipe-cut", free=60, with_4b=True)
    w.done.update({f"results/raw/2099-01-05-dashboard-v1-iphone18pro-{t}-ios": (f, D(2099, 1, 5, 7)) for f, t in w.tags.items()
                   if t in ("t", "b1", "native")})
    w.iphone.breaks = {"qwen3_4b_gpu": int(0.7e9)}
    steps, envs = [], []

    def run(cells, platform, camp, env, *a, **k):
        envs.append((w.tags.get(cells), "qwen3-4b-gpu" in env.get("BENCH_ROWS_OUT", "")))
        return w.run(cells, platform, camp, env, *a, **k)
    main4b = st.BUNDLES + "qwen3_4b_gpu/main.mlirb"
    for day in (5, 6, 7):
        code, said = w.an_evening(D(2099, 1, day, 20, 30))
        size = w.iphone.files.get(main4b)
        w.a_night(D(2099, 1, day + 1, 5, 30), run_matrix=run)
        w.done = {c: v for c, v in w.done.items() if "-b2-" not in c}      # every morning makes this part again
        steps.append((code, said, size, dict(envs).get("b2")))
        envs.clear()
    whole = os.path.getsize(os.path.join(w.bundles, "qwen3_4b_gpu", "main.mlirb"))
    ok(steps[0][0] == dj.EXIT_DEVICE and "qwen3_4b_gpu is not whole on the phone and sending it failed" in steps[0][1][0]
       and steps[0][2] == int(0.7e9) < whole and steps[0][3] is True,
       f"a bundle copy that broke off: said that evening, its row stays out the next morning ({steps[0]})")
    ok(steps[1][0] == dj.EXIT_OK and "qwen3-4b-gpu brought" in steps[1][1][0].replace("qwen3_4b_gpu", "qwen3-4b-gpu")
       and steps[1][2] == whole and steps[1][3] is False and steps[2][:2] == (dj.EXIT_OK, []) and steps[2][3] is False,
       f"the next evening sends it again, the row runs, and the evening after finds nothing to do ({steps[1:]}; {whole})")

    # the phone does not tell: nothing is decided, nothing kept out
    w = IPhoneWeek(tmp, dj, "ipe-unread", free=60)
    w.iphone.listing_fails = 2
    code, said = w.an_evening(evening)
    w.iphone.listing_fails = 2
    mcode, msaid = w.a_night(morning)
    ok(code == dj.EXIT_BUSY and said == ["evening check: stopped: the phone did not tell its files"] and not w.iphone.removed
       and mcode in (dj.EXIT_OK, dj.EXIT_BUSY) and "t" in w.took,
       f"a phone that does not tell its files: said, nothing deleted; the morning's part runs ({said}; {msaid})")

    # the cable is pulled after the first turn, the job is told to stop, the disk of this host is full: one line each time,
    # and the phone is given back
    class Pulled(FakeIPhone):
        """What happens at the first download."""
        def happens(self):
            self.gone = True

        def call(self, cmd, timeout=0):
            if "launch" in cmd and not getattr(self, "gone", False):
                self.happens()
                return 1, "ERROR: the connection was interrupted"
            if getattr(self, "gone", False):
                return 1, "ERROR: The specified device was not found."
            return super().call(cmd, timeout)

    class Told(Pulled):
        def happens(self):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(30)

    class Full(Pulled):
        def happens(self):
            raise OSError(28, "No space left on device")
    for name, kind, want, says in (("cable", Pulled, dj.EXIT_BUSY, "stopped: the phone did not tell its files"),
                                   ("told", Told, dj.EXIT_BUSY, "stopped: it was told to stop"),
                                   ("disk", Full, dj.EXIT_DEVICE, "stopped: OSError: [Errno 28] No space left on device: a person")):
        w = IPhoneWeek(tmp, dj, "ipe-" + name, free=60, there=("b1", "b2", "a"))
        w.iphone.__class__ = kind
        freed, ended = [], ""
        real = dj.hold_release
        try:
            code, said = w.an_evening(evening, hold_release=lambda hold: freed.append(hold) or real(hold))
        except (SystemExit, OSError) as e:
            code, said, ended = None, [r["reason"] for r in w.ledger], type(e).__name__
        ok(len(said) == 1 and said[0].startswith("evening check: ") and says in said[0] and w.ledger[0]["exit"] == want
           and "qwen3_0_6b_4bit_gpu brought" in said[0] and freed and (code == want if name == "cable" else ended in ("Stopped", "OSError")),
           f"evening, {name}: it ends with one line that says so and what was done ({code or ended}; {said})")

    # another program keeps the phone: nothing was read, and the line says why
    w = IPhoneWeek(tmp, dj, "ipe-line", free=60)

    def kept(*a, **k):
        raise dj.NoRoom("line: no turn before 01:50")
    code, said = w.an_evening(evening, line_join=kept)
    ok((code, said) == (dj.EXIT_BUSY, ["evening check: stopped: line: no turn before 01:50"]) and not w.iphone.calls.count("files"),
       f"evening: no turn in the phone's line ({code}; {said})")

    # what devicectl says of the phone: one that is away stays in its list
    listing = "Name     Hostname     Identifier     State     Model\n{}    p.local    {}    {}    Phone (iPhone0,1)"
    states = {"available": True, "available (paired)": True, "connected": True, "connected (no DDI)": True,
              "unavailable": False, "disconnected": False, "": False}
    reads = lambda state, udid="FAKE-UDID", name="Phone": lambda *a, **k: (0, listing.format(name, udid, state))  # noqa: E731
    got = {}
    for state in states:
        with mock.patch.object(dj, "devicectl", reads(state, name="available connected")):
            got[state] = dj.iphone_attached("FAKE-UDID")
    with mock.patch.object(dj, "devicectl", reads("connected", "OTHER-UDID")):
        got["not listed"] = dj.iphone_attached("FAKE-UDID")
    ok(got == {**states, "not listed": False}, f"iPhone: there by the whole word of its state alone ({got})")
    w = IPhoneWeek(tmp, dj, "ipm-away", free=60, there=("t", "b1", "b2", "a", "native"))
    real, days = dj.iphone_attached, []
    for day, state in enumerate(("unavailable", "disconnected", "available (paired)")):
        code, said = w.a_night(morning + datetime.timedelta(days=day), iphone_attached=real, devicectl=reads(state, w.dev["udid"]))
        days.append((code, len(w.took), said[:1]))
    ok(all(code == dj.EXIT_DEVICE and ran == 0 and "not available to devicectl" in said[0] for code, ran, said in days[:2])
       and days[2][0] == dj.EXIT_OK and days[2][1] == 1,
       f"morning: a phone that is away starts nothing and the ledger says so; the part runs the next morning it is there ({days})")

    # unplugged in the evening: said that evening
    w = IPhoneWeek(tmp, dj, "ipe-away", free=60)
    code, said = w.an_evening(evening, iphone_attached=lambda u: False)
    ok(code == dj.EXIT_DEVICE and len(said) == 1 and "not available to devicectl" in said[0], f"evening: unplugged ({said})")

    # the morning of a part whose models do not all fit: the rows that do run, the others are named
    t_cells = "matrices/dashboard-text-v1-ios-t.cells"
    w = IPhoneWeek(tmp, dj, "ipm-room", free=3.0, there=())
    all_t = {(i.runtime, i.model, "short-chat", None) for i in w.items[t_cells]}
    code, said = w.a_night(morning, recorded_cells=lambda rel, f, *a: (all_t, set()) if "-t-" in rel else (set(), set()))
    out = [line.split(" its model does not fit")[0] for line in w.missed["t"][0]]
    s = next((s for c, s in w.sessions.items() if "-t-ios" in c), {})
    ok(code in (dj.EXIT_OK, dj.EXIT_BUSY) and list(w.took) == ["t"] and 0 < len(out) < len(w.items[t_cells]) and w.low > 0
       and s.get("admitted") is True and sorted(r["cell"] for r in dj.not_run.of(s, "no-model")) == sorted(
           f"{c['runtime']} {c['model_id']} {c['task']}" for c in dj.load_cells(os.path.join(ROOT, t_cells))
           if c["platform"] == "ios" and not c["exclude"] and f"{c['runtime']} {c['model_id']}" in out)
       and all(n in said[0] for n in out) and said[0].count("a person has to make room") == 1,
       f"morning: of a part whose models do not all fit the rows that do run ({len(w.items[t_cells]) - len(out)} of "
       f"{len(w.items[t_cells])}, least free {w.low:.1f} GB), the others are in the ledger and SESSION.json ({said})")

    # ... passed over when only its anchors would run, or when the evening made the morning ready for another run
    for name, free, ready in (("none", 0.6, None), ("evening", 3.0, "matrices/dashboard-text-v1-ios-b1.cells"), ("old", 3.0, "old")):
        w = IPhoneWeek(tmp, dj, "ipm-" + name, free=free, there=())
        with w.week_on(morning):
            if ready:
                dj.iphone_notes(w.key, morning={"day": "2099-01-05" if ready != "old" else "2099-01-04",
                                                "cells": ready if ready != "old" else "matrices/dashboard-text-v1-ios-b1.cells"})
        code, said = w.a_night(morning)
        ok(said[0].startswith(f"t: the phone's storage is short: {free} GB free") and "t" not in w.took if name != "old" else "t" in w.took,
           f"morning, {name}: {'the note of an earlier day counts for nothing' if name == 'old' else 'the next part gets it'} "
           f"({said}; {sorted(w.took)})")
    w = IPhoneWeek(tmp, dj, "ipm-noted", free=60, there=("b1", "b2", "a"))
    w.an_evening(evening)
    with w.week_on(morning):
        ok(dj.iphone_notes(w.key).get("morning") == {"day": "2099-01-05", "cells": t_cells},
           f"evening: it leaves a note of the run it made ready ({dj.iphone_notes(w.key)})")
        gone = tuple(i.folder for i in w.items[t_cells] if i.repo and "LFM3" in i.model)
        w.iphone.files = {p: n for p, n in w.iphone.files.items() if not p.startswith(gone)}
        w.iphone.room = sum(w.iphone.files.values()) + 3e9      # room for one of the three
        try:
            got = dj.iphone_start(w.key, w.dev, [t_cells], w.schedule["anchors"], {}, retake=True)
        except dj.FloorShort as e:
            got = str(e)
        some = dj.iphone_start(w.key, w.dev, [t_cells], w.schedule["anchors"], {})
        ok("a person has to make room" in got and 0 < len(some) < 3, f"a retake whose models do not all fit is not done in "
           f"parts, a run of the week is ({got}; {list(some)})")

    # three weeks with the evening check off: no run of the week is passed over whole, and the phone never fills up
    k_cells = next(f for f in w.tags if w.tags[f] == "k")
    for free in (22, 15):
        w = IPhoneWeek(tmp, dj, f"ipm-off-{free}", free=free)
        ran = []
        for week in range(3):
            first = len(w.done)
            for n in range(7):
                w.a_night(D(2099, 1, 5, 5, 30) + datetime.timedelta(days=7 * week + n))
            ran.append(sorted(w.tags[f] for f, _ in list(w.done.values())[first:]))
        rows = [len(w.items[k_cells]) - len(o) for o in w.missed.get("k", [])]
        others = {t: [len(o) for o in x] for t, x in w.missed.items() if t not in (None, "k") and any(x)}
        ok(ran == [sorted(w.tags.values())] * 3 and len(rows) == 3 and min(rows) >= 13 and w.low > 0,
           f"three weeks without the evening check, {free} GB free at first: every run every week ({ran}), part k with {rows} of its "
           f"{len(w.items[k_cells])} models, rows out of the others {others}, least free {w.low:.1f} GB")
    w = IPhoneWeek(tmp, dj, "ipm-full", free=0.2, there=("t",))
    code, said = w.a_night(morning)
    ok(code == dj.EXIT_DEVICE and said == ["the phone's storage is full: 0.2 GB free: a person has to make room; "
                                          "the app's largest other folders: Documents/results 0.0 GB"] and not w.took,
       f"morning: a full phone runs nothing, one line ({said})")


def iphone_leftover_cases(tmp, dj):
    """One part ready for tomorrow, one model that can go if the downloads leave too little room."""
    st, gb, at = dj.iphone_store, 10**9, datetime.datetime(2099, 1, 4, 20, 31)
    old = st.Item("mlx-swift", "test/old", 3 * gb, repo="test/old")
    paths = [f"tmp/CFNetworkDownload_a{n}.tmp" for n in range(191)]
    read = ["files", "lockdown"]
    first = ["swiftc", "screenshot", "read", *read]
    brought = "mlx-community/Qwen3.5-0.8B-MLX-4bit brought (0.6 GB); "

    def evening(name, sizes, free=60, fetch=False, slow=0, failures=()):
        w = IPhoneWeek(tmp, dj, "left-" + name, there=("t",))
        w.dev["parts"] = w.dev["parts"][:1]
        phone, lines, limits = w.iphone, [], []
        phone.model(old)
        if fetch:
            item = next(i for i in w.items[next(iter(w.tags))] if i.runtime == "mlx-swift" and "Qwen3.5" in i.model)
            phone.files = {p: n for p, n in phone.files.items() if not p.startswith(item.folder)}
        phone.files.update(zip(paths, sizes))
        phone.room += free * gb - phone.free
        call = phone.call

        def tool(cmd, timeout=0):
            if "rm" in cmd and cmd[cmd.index("rm") + 2].startswith("tmp/CFNetworkDownload_"):
                limits.append(timeout)
                w.pass_time(slow if "launch" not in phone.calls else 1)
                if len(limits) in failures:
                    return 1, "refused"
            result = call(cmd, timeout)
            if "launch" in cmd:
                w.pass_time(700)  # the fetch spends none of the time for cleanup
                phone.files["tmp/CFNetworkDownload_new.tmp"] = item.size
            return result
        phone.call = tool
        code, said = w.an_evening(at, log=lines.append, iphone_known=lambda: [old])
        logs = [line for line in lines if line.startswith("download leftovers:")]
        print(f"  {name}: {logs} {said} ({len(phone.calls)} calls, {len(limits)} attempts)")
        return phone, limits, logs, (code, said)

    def summary(words, other=""):
        line = "download leftovers: " + words
        return [line], (dj.EXIT_OK, [f"evening check: {other}{line}; tomorrow: t"])

    for answer in ((0, "123 /Applications/BenchmarkApp.app/BenchmarkApp"), (1, "disconnected"), (0, "")):
        store = st.Store({paths[0]: gb})
        with mock.patch.object(st, "call", return_value=answer), mock.patch.object(st, "remove") as remove:
            dj.IPhoneLeftovers().clear({"udid": "FAKE"}, store, None)
            ok(not remove.called, f"leftovers: a running or unconfirmed app keeps its download ({answer})")

    clean, _, logs, result = evening("none", [])
    full, _, log, got = evening("plenty", [gb, 2 * gb])
    done = summary("2 deleted (3.0 GB), 0 failed")
    ok((log, got) == done and full.removed == paths[:2] and full.under["rm"] and st.RUN is None,
       "leftovers: plenty of room, both files go under the hold")
    ok((logs, result) == ([], (dj.EXIT_OK, [])) and clean.calls == first and full.calls == first + ["processes", "rm", "rm"] + read,
       "leftovers: five calls without any, ten with two and one fresh reading")
    phone, _, logs, result = evening("enough", [gb, 2 * gb], free=0)
    ok((logs, result) == done and phone.removed == paths[:2] and phone.calls == full.calls,
       "leftovers: the new reading saves the model")
    phone, _, logs, result = evening("short", [gb], free=0)
    ok((logs, result) == summary("1 deleted (1.0 GB), 0 failed", "1 entries deleted (3.0 GB); ")
       and phone.removed == [paths[0], old.folder[:-1]] and phone.calls == first + ["processes"] + (["rm"] + read) * 2,
       "leftovers: still short, the model goes after the fresh reading")
    phone, limits, logs, result = evening("fetch", [gb, gb], fetch=True, slow=230)
    ok((logs, result) == summary("3 deleted (2.6 GB), 0 failed", brought) and limits == [300, 300, 140]
       and phone.calls == first + ["processes", "rm", "rm", *read, "launch", *read, "processes", "rm", *read] and phone.under["rm"],
       "leftovers: the new file after a fetch shares the evening's ten minutes")
    phone, limits, logs, result = evening("191", [gb // 10] * 191, fetch=True, slow=4)
    ok((logs, result) == summary("150 deleted (15.0 GB), 0 failed, time limit reached", brought)
       and len(limits) == 150 and limits[-1] == 4 and phone.removed == paths[:150] and phone.calls[-3:] == ["launch", *read],
       "leftovers: time runs out after 150 of 191, the fetch still runs")
    phone, limits, logs, result = evening("failed", [gb] * 4, fetch=True, failures=(1, 2, 3))
    ok((logs, result) == summary("0 deleted (0.0 GB), 3 failed, stopped after 3 in a row", brought)
       and len(limits) == 3 and not phone.removed and phone.calls[-3:] == ["launch", *read],
       "leftovers: three failures stop deletions, the fetch still runs")
    phone, limits, logs, result = evening("refused", [gb] * 8, fetch=True, failures=(1, 2, 4, 5, 6))
    ok((logs, result) == summary("1 deleted (1.0 GB), 5 failed, stopped after 3 in a row", brought)
       and len(limits) == 6 and phone.removed == [paths[2]] and phone.calls[-3:] == ["launch", *read],
       "leftovers: a success breaks the streak, three refusals end cleanup alone")


def iphone_restore_cases(tmp, dj):
    """A different app is on the phone when the job takes its hold."""
    import iphone_app
    import iphone_beside
    st, gb, at = dj.iphone_store, 10**9, datetime.datetime(2099, 1, 5, 5, 30)
    here, waiting, old = ("20990104.1", "20990104.2", "20990104.3")
    path, cache = "tmp/CFNetworkDownload_A.tmp", "tmp/litert-test-" + old
    why = ("the week's app is not on the phone, or the phone does not say so (exit 1, see the log): with the cable in and "
           "the phone unlocked, by a person: python3 scripts/iphone_app.py back --phone iphone18pro")
    app = Path(tmp) / "Week.app"
    (app / "Resources").mkdir(parents=True)
    for file in ("BenchmarkApp", "Resources/data"):
        with (app / file).open("wb") as f:
            f.truncate(gb // 10)
    need = int(st.START_MARGIN) + gb // 5

    @mock.patch.dict(os.environ, BENCH_IOS_APPS="")
    def run(name, free=0, more=None, start=at):
        w = IPhoneWeek(tmp, dj, "restore-" + name, there=("t",))
        w.dev["parts"] = w.dev["parts"][:1]
        shelf, phone = iphone_app.Shelf(w.key, w.base), w.iphone
        shelf.write(shelf.path, {"number": here})
        for p in list(phone.files):
            if p.startswith(st.TMP):
                phone.files[f"tmp/litert-test-{here}/" + p[len(st.TMP):]] = phone.files.pop(p)
        phone.files.update({f"tmp/litert-test-{n}/m.xnnpack_cache": gb for n in (here, waiting)})
        phone.files.update({"tmp/litert-unclear/x": gb, "tmp/unrelated": gb, st.HUB + "models--x/blobs/x": gb})
        phone.files.update(more or {})
        phone.room += free - phone.free
        phone.wireless = name == "unknown"
        lines, calls, fake, real = [], [], phone.call, st.call
        phone.call = lambda cmd, timeout=st.CALL_S: (real if st.RUN else fake)(cmd, timeout)
        there = {"number": waiting, "place": "other"}

        def install(*args):
            if phone.free >= need and name not in ("refused", "enough"):
                there.update(number=here, place="here")
            return there.copy(), ""

        def tool(hold, cmd, timeout, out=None):
            assert hold.names == [w.dev["hold"]] and Path(hold.path).exists()
            if "settle" in cmd:
                calls.append(("settle", timeout))
                w.pass_time(1)
                return int(bool(iphone_app.settle(shelf, w.dev["udid"], sleep=lambda s: None)))
            if name == "late" and "rm" in cmd:
                calls.append(("rm", timeout))
                w.pass_time(timeout)
                return 124
            result, text = fake(cmd, timeout)
            if "rm" in cmd:
                w.pass_time(1)
                if cache in cmd:
                    phone.room -= gb // 10   # the phone gives back less than the files' sizes
            calls.append((phone.calls[-1], timeout))
            out.write(text)
            return result

        with mock.patch.object(iphone_app.Shelf, "folder", return_value=app), mock.patch.object(iphone_app, "install", install), \
                mock.patch.object(iphone_app, "installed", lambda *a: there.copy()), mock.patch.object(iphone_app, "launch"), \
                mock.patch.object(iphone_beside, "due", return_value=[(waiting, "litert-lm", [])]), \
                mock.patch.object(iphone_app, "log", lines.append):
            fire = w.an_evening if name == "evening" else w.a_night
            try:
                code, said = fire(start, run_on_phone=tool, log=lines.append, device_key_of=lambda dev: w.key, newer_app=lambda *a: None)
            except dj.NotReady:
                code, said = dj.EXIT_DEVICE, [r["reason"] for r in w.ledger]
        assert st.RUN is None and not Path(w.dev["hold"]).exists() and (shelf.open() is None) == (code == dj.EXIT_OK)
        logs = [line for line in lines if line.startswith(("week's app:", "download leftovers:", "storage: keeping", "drop:"))]
        print(f"  {name}: {calls} {logs} {said}")
        return calls, phone.removed, said

    first = [("settle", dj.SETTLE_S)]
    ask = [("lockdown", st.CALL_S)]
    read = ask + [("files", st.CALL_S)]
    remove = [("rm", st.REMOVE_S)] + ask
    both = {path: gb // 5, cache + "/m.xnnpack_cache": gb * 3}
    for name, words in (("back", "ok"), ("refused", why + "; 3.1 GB free; freed 3.1 GB")):
        ok(run(name, more=both) == (first + read + [("processes", st.CALL_S)] + remove * 2 + first, [path, cache], [words]),
           f"week's app: {name} after the download and only the old cache")
    ready = run("there", need, both)
    ok(run("enough", need, both) == (first + ask, [], [why]) and ready == (first, [], ["ok"]),
       "week's app: at the margin, one try and the same reason, no reading on success")
    ok(run("unknown", more=both) == (first + ask, [], [why]), "week's app: no free reading, no deletion")
    ok(run("nothing") == (first + read + first, [], [why + "; 0.0 GB free; freed 0.0 GB"]), "week's app: nothing may go")
    calls, gone, said = run("late", more=both, start=at.replace(hour=7, minute=19, second=58))
    ok(calls == [("settle", 2), ("lockdown", 1), ("files", 1), ("processes", 1), ("rm", 1)] and not gone
       and said == [why + "; 0.0 GB free before cleanup; amount freed unknown"], "week's app: the morning has two seconds left")
    calls, gone, said = run("evening", need - 1, {**both, path: 3 * gb}, at.replace(hour=1, minute=49, second=55))
    ok(calls[:7] == [("settle", 5), ("lockdown", 4), ("files", 4), ("processes", 4), ("rm", 4), ("lockdown", 3), ("settle", 3)]
       and gone == [path] and not said, "week's app: a byte short, the download is enough before the evening ends")


def iphone_room_cases(tmp, dj):
    """What the morning finds after another list has used the phone."""
    import iphone_app
    import iphone_beside
    st, gb, at = dj.iphone_store, 10**9, datetime.datetime(2099, 1, 5, 5, 30)
    old, here, next_app = "20990104.1", "20990105.1", "20990105.2"
    def folder(n):
        return f"tmp/litert-test-build-{n}"

    x, y = [st.Item("mlx-swift", m, repo="test/" + m) for m in ("x", "y")]
    a, b = (i.folder[:-1] for i in (x, y))

    def week(name):
        return IPhoneWeek(tmp, dj, "room-" + name, there=("t",))

    def run(w, free, more, start=at, **patches):
        phone, lines = w.iphone, []
        phone.files.update(more)
        phone.room += free - phone.free
        known = [x, y] + [i for items in w.items.values() for i in items]
        code, said = w.a_night(start, log=lines.append, iphone_known=lambda: known, **patches)
        drops = [line for line in lines if line.startswith(("drop:", "storage: keeping", "download leftovers:"))]
        print(f"  {code} {said} {drops} {phone.calls}")
        return said, drops

    path = "tmp/CFNetworkDownload_X7.tmp"
    w, ready = week("leftovers"), week("ready")
    more = {path: 3 * gb, a + "/x": 4 * gb}
    said, drops = run(w, 0, more)
    kept, quiet = run(ready, gb, more)
    ok(w.iphone.removed == [path] and w.iphone.under["rm"] and said == ["ok; freed 3.0 GB"]
       and drops == ["download leftovers: 1 deleted (3.0 GB), 0 failed"] and kept == ["ok"] and not quiet
       and path in ready.iphone.files and ready.iphone.calls == ["files", "lockdown", "to", "files"],
       "morning room: leftovers first on a full phone, untouched with room")

    w = week("download")
    item = next(i for i in w.items[next(iter(w.tags))] if i.cached)
    w.iphone.files = {p: n for p, n in w.iphone.files.items() if not p.startswith((item.folder, st.TMP + item.cached))}
    said, drops = run(w, gb, {a + "/x": gb, b + "/y": 2 * gb})
    ok(said == ["ok; freed 3.0 GB"] and w.iphone.removed == [a, b] and not w.missed["t"][0]
       and w.iphone.calls[:6] == ["files", "lockdown", "rm", "rm", "files", "lockdown"] and w.iphone.under["rm"] and st.RUN is None,
       "morning room: the download and its cache fit with the evening margin")

    w = IPhoneWeek(tmp, dj, "room-prepared", free=3, there=("b1",))
    prepared = next(f for f, tag in w.tags.items() if tag == "b1")
    with w.week_on(at):
        dj.iphone_notes(w.key, morning={"day": "2099-01-05", "cells": prepared})
    code, said = w.a_night(at)
    ok(not w.iphone.removed and list(w.took) == ["b1"] and not w.took["b1"][0][2],
       f"morning room: the list that the evening prepared for today keeps its models and caches ({said})")

    w = week("short")
    said, drops = run(w, 0, {a + "/x": gb // 5, "Documents/other/x": 9 * gb})
    ok(not w.took and w.iphone.removed == [a] and said == ["the phone's storage is full: 0.2 GB free: a person has to make room; "
       "the app's largest other folders: Documents/other 9.0 GB, Documents/results 0.0 GB; freed 0.2 GB"],
       "morning room: still full after the last deletion")

    w = week("cache-space")
    w.iphone.files = {p: n for p, n in w.iphone.files.items() if not p.startswith(st.TMP)}
    said, drops = run(w, 0, {path: 600_000_000})
    ok("t" not in w.took and w.low >= 0 and "caches" in said[0],
       f"morning room: the models are present but their LiteRT caches still need room ({said})")

    w = week("caches")
    cache = next(p for p in w.iphone.files if p.startswith(st.TMP))
    w.iphone.files.pop(cache)
    for p in list(w.iphone.files):
        if p.startswith(st.TMP):
            w.iphone.files[folder(here) + "/" + p[len(st.TMP):]] = w.iphone.files.pop(p)
    with mock.patch.object(iphone_app.Shelf, "weekly", return_value={"number": here}), mock.patch.object(iphone_beside, "due", return_value=[]):
        said, drops = run(w, gb, {folder(old) + "/" + cache[len(st.TMP):]: 2 * gb, folder(old) + "/m.xnnpack_cache": gb,
                                  "tmp/litert-unclear/m.xnnpack_cache": gb, folder(here) + "/m.xnnpack_cache": gb})
    ok(w.iphone.removed == [folder(old)] and said == ["ok; freed 3.0 GB"] and
       "storage: keeping tmp/litert-unclear: app number unknown" in drops, "morning room: only old caches can go")

    for name in ("failed", "hung"):
        w = week(name)
        call, limits = w.iphone.call, []

        def tool(cmd, timeout=0):
            if "rm" in cmd:
                limits.append(timeout)
                if len(limits) == 1:
                    if name == "hung":
                        w.pass_time(timeout)
                        return 124, f"no answer in {timeout:.0f} s"
                    return 1, "refused"
            return call(cmd, timeout)
        w.iphone.call = tool
        said, drops = run(w, 0, {a + "/x": 3 * gb, b + "/y": 3 * gb})
        why = "refused" if name == "failed" else "no answer in 300 s"
        ok(said == ["ok; freed 3.0 GB"] and limits == [300, 300] and w.iphone.removed == [b]
           and drops == [f"drop: {a} (3.0 GB): {why}", f"drop: {b} (3.0 GB): deleted"]
           and w.took["t"][0][1] <= at.replace(hour=8, minute=0), f"morning room: a removal that {name}")

    w = week("recheck")
    limits = []
    def read(hold, cmd, timeout, out):
        limits.append(timeout)
        w.pass_time(timeout)
        return 124
    real_call = st.call
    with w.week_on(at, run_on_phone=read), mock.patch.object(st, "call", real_call):
        desk = SimpleNamespace(hold=True)
        dj.iphone_room(w.key, w.dev, {}, desk, st.Store({}, 0), [], gb, at + datetime.timedelta(seconds=2))
    ok(limits == [2], f"morning room: the last storage reading shares the two seconds left ({limits})")

    w = week("last-second")
    call = w.iphone.call

    def slow(cmd, timeout=0):
        if "rm" in cmd and a in cmd:
            result = st.RUN([sys.executable, "-c", "import time; time.sleep(5)"], timeout)
            w.pass_time(timeout)
            return result
        return call(cmd, timeout)
    w.iphone.call = slow
    said, drops = run(w, 0, {a + "/x": gb, b + "/y": 2 * gb}, start=at.replace(hour=7, minute=19, second=59))
    ok(drops == [f"drop: {a} (1.0 GB): no answer in 1 s"] and not w.took and not w.iphone.removed
       and w.iphone.calls == ["files", "lockdown"] * 2 and st.RUN is None,
       "morning room: the tool ends at the last second left for cleanup")

    w = week("waiting")
    # The installed build has already built its caches in its own folder.
    for p in list(w.iphone.files):
        if p.startswith(st.TMP):
            w.iphone.files[folder(here) + "/" + p[len(st.TMP):]] = w.iphone.files.pop(p)
    pair = next(i for items in w.items.values() for i in items if i.model == "litert-community/Qwen3-4B")
    w.iphone.model(pair)
    w.retake(at, f"ios {x.name} short-chat")
    row = iphone_beside.Row(f"ios {pair.name} short-chat")
    with mock.patch.object(iphone_app.Shelf, "weekly", return_value={"number": here}), \
            mock.patch.object(iphone_beside, "due", return_value=[(next_app, row.runtime, [row])]):
        said, drops = run(w, 0, {a + "/x": gb, b + "/y": gb, folder(next_app) + "/" + pair.cached + "_cache.bin": gb,
                                  folder(old) + "/m.xnnpack_cache": gb // 2}, retake_sitting=lambda *a, **k: None, newer_app=lambda *a: None)
    ok(w.iphone.removed == [folder(old), b] and w.has(pair) and said == ["ok; freed 1.5 GB"],
       "morning room: the second app and a pending retake keep their files")

    w = week("unknown")
    gone = folder(old) + "/m.xnnpack_cache"
    said, drops = run(w, 0, {gone: 4 * gb, a + "/x": 2 * gb, st.HUB + "models--unknown--model/blobs/x": 6 * gb})
    ok(w.iphone.removed == [a] and gone in w.iphone.files and said == ["ok; freed 2.0 GB"]
       and f"storage: keeping {folder(old)}: app number unknown" in drops, "morning room: no installed number to compare")

    w, less = week("enough"), week("one-less")
    said, drops = run(w, st.START_MARGIN, {a + "/x": 3 * gb})
    run(less, st.START_MARGIN - 1, {a + "/x": 3 * gb})
    ok(said == ["ok"] and not drops and w.iphone.calls == ["files", "lockdown", "to", "files"] and less.iphone.removed == [a],
       "morning room: four calls at the margin, cleanup one byte below")


def iphone_missing_case(tmp, dj):
    """Of an iPhone's list only the rows without a number and without a word of the runner are due again: its SKIPPED.txt
    names the platform before the row."""
    rows = [f"ios {name} short-chat runs=4" for name in ("litert-lm m/A", "mlx-swift m/B", "llama.cpp m/C")]
    base = os.path.join(tmp, "iphone-missing")
    rel = "results/raw/2099-01-05-x-ios"
    os.makedirs(os.path.join(base, rel))
    with open(os.path.join(base, "list.cells"), "w") as fh:
        fh.write("ios mlx-swift m/X short-chat anchor=1 runs=3\n" + "\n".join(rows) + "\n")
    with open(os.path.join(base, rel, "SKIPPED.txt"), "w") as fh:
        fh.write("CELL_SKIP ios litert-lm m/A short-chat reason=its model is not on the phone\n")
    made = [{"campaign": rel, "device": "I", "runtime": "llama.cpp", "model_id": "m/C", "task": "short-chat", "decode_tps": "9"}] * 4
    with mock.patch.object(dj, "ROOT", base), mock.patch.object(dj, "sitting_rows", lambda dirs, **_: made):
        got = dj.rows_not_run(rel, "list.cells", "iphone", "I", open_rows=True)
    ok([(d["row"], d["why"]) for d in got] == [(rows[1], "no-number")]
       and dj.not_run.due({"not_run": got}, dj.not_run.ONCE) == [rows[1]] and not dj.not_run.due({"not_run": got}), f"an iPhone's row that did not start for a known reason is not due again, one that gave no number is ({got})")


def iphone_length_cases(tmp, dj):
    """The schedule's hours of each iPhone part against the sum of its rows' lengths: the start test of a part that has not
    run yet reads them, and one planned too short is begun too late to end by release_by."""
    print("--- the planned hours of the iPhone's parts")
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        parts = {p["tag"]: p for p in json.load(fh)["devices"]["iphone18pro"]["parts"]}
    with open(os.path.join(ROOT, "scripts", "testdata", "phone-week.json"), encoding="utf-8") as fh:
        stages = json.load(fh)["lengths"]["iphone18pro"]["stages"]
    rows = {t: stages[f"matrix|{p['cells']}"][0] / 3600 for t, p in parts.items()}
    short = {t: (p["expected_hours"], round(rows[t], 2)) for t, p in parts.items() if p["expected_hours"] < rows[t] - 0.05}
    ok(len(parts) >= 5 and not short, f"no part is planned shorter than its rows ({short or {t: round(h, 2) for t, h in rows.items()}})")


def iphone_time_cases(tmp, dj):
    """A morning that finds none of part k's models on the phone (no evening check before it): the phone goes back by
    release_by whatever the turn, as long as the downloads have DOWNLOAD_BPS. While another part is left this week it gets
    the morning, and k is made whole after the next evening check; with none left the rows that come in time run."""
    print("--- the iPhone's downloads count in the morning's time")
    D = datetime.datetime

    def week(name, speed, left):
        """Friday, 2099-01-09, with the parts `left` still to make this week."""
        w = IPhoneWeek(tmp, dj, "ipt-" + re.sub(r"\W", "", name), free=60)
        w.done.update({f"results/raw/2098-12-30-dashboard-v1-iphone18pro-{t}-ios": (f, D(2098, 12, 30, 7)) for f, t in w.tags.items()
                       if t != "k"})       # k is the one measured longest ago
        w.done.update({f"results/raw/2099-01-0{5 + n % 3}-dashboard-v1-iphone18pro-{t}-ios": (f, D(2099, 1, 5 + n % 3, 7, n))
                       for n, (f, t) in enumerate(w.tags.items()) if t not in left})
        w.iphone.speed = speed
        return w, next(f for f, t in w.tags.items() if t == "k")
    day, got = D(2099, 1, 9), {}
    for name, there, speed, at in (("there", True, 8e6, (5, 30)), ("05:30", False, 8e6, (5, 30)), ("05:30 fast", False, 25e6, (5, 30)),
                                   ("05:50", False, 8e6, (5, 50)), ("06:40", False, 8e6, (6, 40))):
        w, k = week(name, speed, ("k",))
        if there:
            w.ran(k)
        code, said = w.a_night(day.replace(hour=at[0], minute=at[1]))
        out = getattr(w, "missed", {}).get("k", [[]])[0]
        got[name] = (sorted(w.took), max((e for t in w.took.values() for _, e, _ in t), default=day), len(w.items[k]) - len(out), said)
    total = len(w.items[k])
    told = "; ".join(f"{n}: {', '.join(t) or 'nothing'} until {e:%H:%M}, {r} of {total} models ({s[:1]})" for n, (t, e, r, s) in got.items())
    ok(got["there"][0] == ["k"] and got["there"][2] == total and got["there"][1] <= day.replace(hour=7, minute=40)
       and all(e <= day.replace(hour=8) for _, e, _, _ in got.values()), f"the phone is back by 08:00 whatever is missing ({told})")
    ok(got["05:30"][0] == ["k"] and total / 2 < got["05:30"][2] < total
       and got["05:30"][3][0].count("does not come before the phone goes back: the evening check brings it") == 1,
       "the last part of the week: the rows whose models come in time run, the others are named once")
    ok(not got["06:40"][0], f"a turn that comes too late for part k does not begin it ({got['06:40'][3]})")

    w, k = week("others", 8e6, ("k", "b1"))
    code, said = w.a_night(day.replace(hour=5, minute=30))
    ok(list(w.took) == ["b1"] and said[0].startswith("k: ") and "do not all come before the phone goes back" in said[0]
       and w.took["b1"][0][1] <= day.replace(hour=8), f"another part is left: it gets the morning ({code}; {sorted(w.took)}; {said})")
    w.an_evening(day.replace(hour=20, minute=30))
    code, said = w.a_night(day.replace(day=10, hour=5, minute=30))
    ok(list(w.took) == ["b1", "k"] and w.took["k"][0][2] == [] and not w.missed["k"][0],
       f"after the evening check part k is made whole ({code}; {said})")


def iphone_list_cases(tmp, dj):
    """Models that only models/extra-catalog.json names (§17): the app gets that list before their download in the evening and
    before the anchor phase in the morning; when it does not take it, the part waits and another one gets the morning."""
    print("--- the iPhone's models that the app's build does not name")
    D, st = datetime.datetime, dj.iphone_store

    def needing(w):
        return {t for f, t in w.tags.items() if any(i.name in w.iphone.beyond for i in w.items[f])}

    def week(name, first="k", free=60):
        """A week in which `first` comes before the other parts (it alone was missed the week before). None = a part with no such model:
        the app's build names all models of part a here, whatever the lists run today."""
        w = IPhoneWeek(tmp, dj, "ipl-" + name, free=free)
        built = {i.name for f, t in w.tags.items() if t == "a" for i in w.items[f]}
        with open(os.path.join(ROOT, "models", "extra-catalog.json"), encoding="utf-8") as fh:
            rest = {r: m if r[0] == "_" else [x for x in m if f"{r} {x['id']}" not in built] for r, m in json.load(fh).items()}
        models = os.path.join(w.base, "models")
        os.remove(models)
        os.mkdir(models)
        for entry in set(os.listdir(os.path.join(ROOT, "models"))) - {"extra-catalog.json"}:
            os.symlink(os.path.join(ROOT, "models", entry), os.path.join(models, entry))
        with open(os.path.join(models, "extra-catalog.json"), "w", encoding="utf-8") as fh:
            json.dump(rest, fh)
        w.iphone.beyond = w.iphone.names(rest)
        first = first or next(t for f, t in w.tags.items() if t not in needing(w))
        w.done.update({f"results/raw/2098-12-{29 + n % 3}-dashboard-v1-iphone18pro-{t}-ios": (f, D(2098, 12, 29 + n % 3, 7, n))
                       for n, (f, t) in enumerate(w.tags.items()) if t != first})
        return w, next(f for f, t in w.tags.items() if t == "k")
    evening, morning = D(2099, 1, 4, 20, 30), D(2099, 1, 5, 5, 30)

    w, k = week("sent")
    others = {i.name for f, t in w.tags.items() if t != "k" for i in w.items[f]}     # these came with the parts that have run
    new = [i for i in w.items[k] if i.name in w.iphone.beyond - others]
    code, said = w.an_evening(evening)
    ok(len(new) >= 10 and code == dj.EXIT_OK and all(w.has(i) for i in w.items[k]) and w.iphone.lists == 1
       and said[0].endswith("tomorrow: k"),
       f"evening before part k: the list goes once, then the {len(new)} models only it names come ({code}; {w.iphone.lists} lists; {said})")
    code, said = w.a_night(morning)
    ok(list(w.took) == ["k"] and w.took["k"][0][2] == [] and w.iphone.lists == 2 and not w.missed["k"][0],
       f"its morning: the list goes again, every model is there, no row stays out ({code}; {w.iphone.lists}; {said})")

    w, k = week("again")
    w.iphone.refuses = 1
    code, said = w.an_evening(evening)
    ok(code == dj.EXIT_OK and w.iphone.lists == 2 and all(w.has(i) for i in w.items[k]), f"a copy that fails once is tried again ({code}; {said})")

    w, k = week("refused")
    w.iphone.refuses = 99
    code, said = w.an_evening(evening)
    ok(code == dj.EXIT_BUSY and len(said) == 1 and f"stopped: {st.UNTOLD}" in said[0] and "error 7000" in said[0]
       and not any(w.has(i) for i in new) and w.iphone.lists == 2,
       f"evening: the app does not take the list: said once, no download is begun that would end as unknown ({code}; {said})")
    w.ran(k)    # its models are on the phone, the list is not
    code, said = w.a_night(morning)
    waited = [s.split(":")[0] for s in said if st.UNTOLD in s]
    ok(len(w.took) == 1 and not set(w.took) & needing(w) and said[0].startswith(f"k: {st.UNTOLD} (") and "--evening-send --part k" in said[0]
       and set(waited) <= needing(w) and len(said) == len(waited) + 1 and not set(waited) & set(w.missed),
       f"morning: the part waits, the ledger has the command, the next part that needs no list gets the morning ({code}; {sorted(w.took)}; {said})")
    w.iphone.refuses = 0
    w.an_evening(evening + datetime.timedelta(days=1))
    w.a_night(morning + datetime.timedelta(days=1))
    ok("k" in w.took and not w.missed["k"][0], f"the morning after: the part is made whole ({sorted(w.took)})")

    w, k = week("none", first=None)
    w.an_evening(evening)
    w.a_night(morning)
    ok(len(w.took) == 1 and not set(w.took) & needing(w) and w.iphone.lists == 0,
       f"a part that needs no such model sends no list ({w.took.keys()}; {w.iphone.lists})")

    # the runner could not send it (the phone took it minutes before): the rows that need it stay out, the others stand
    w, k = week("runner")
    w.ran(k)
    cells = {(c["arm"], c["model_id"], c["task"], None): f"{c['runtime']} {c['model_id']}" for c in dj.load_cells(os.path.join(ROOT, k))
             if c["platform"] == "ios"}
    lost = {c for c, name in cells.items() if name in w.iphone.beyond}

    def run(cells_file, platform, camp, env, *a, **kw):
        rc = w.run(cells_file, platform, camp, env, *a, **kw)
        if cells_file == k:
            with open(os.path.join(w.base, dj.campaign_rel(camp, platform), "SKIPPED.txt"), "w") as fh:
                fh.writelines(f"CELL_SKIP ios {cells[c]} {c[2]} reason={st.UNTOLD}\n" for c in lost)
        return rc
    code, said = w.a_night(morning, run_matrix=run,
                           recorded_cells=lambda rel, f, *a: (set(cells), set(cells) - lost) if f == k else (set(), set()))
    s = next((s for c, s in w.sessions.items() if "-k-ios" in c), {})
    ok(len(lost) > 20 and s.get("admitted") is True and len(dj.not_run.of(s, "no-model")) == len(lost) and not s.get("cells_failed")
       and {r["said"] for r in dj.not_run.of(s, "no-model")} == {st.UNTOLD} and said[0].startswith("ok; not started: ") and said[0].count(st.UNTOLD) == 1,
       f"rows the runner left out for want of the list: named once in the ledger and in SESSION.json, the others stand ({said[:1]})")

    # by hand, one part, in the middle of a day on which another part is next
    def by_hand(w, at, part="k", dry=False):
        w.ledger.clear()
        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.sleep = w.pass_time
        with w.week_on(at, time=clock):
            return dj.evening_send(w.schedule, argparse.Namespace(only=w.key, dry_run=dry, cells=None, part=part)), [
                r["reason"] for r in w.ledger]
    w, k = week("hand", first="t")
    noon, before = D(2099, 1, 4, 12), dict(w.iphone.files)
    dry = by_hand(w, noon, dry=True)
    ok(dry == (dj.EXIT_OK, []) and w.iphone.files == before, f"--part k --dry-run changes nothing ({dry})")
    w.iphone.under.clear()      # a dry run holds nothing
    code, said = by_hand(w, noon)
    with w.week_on(noon):
        note = dj.iphone_notes(w.key).get("morning")
    ok(code == dj.EXIT_OK and all(w.has(i) for i in w.items[k]) and not w.iphone.removed and note is None
       and said[0].endswith("part k alone, by hand"),
       f"--part k at noon: its models come, tomorrow's part is not given away by a note ({code}; {note}; {said})")
    ok(by_hand(w, noon) == (dj.EXIT_OK, []), "a second time there is nothing to do")
    ok(all(w.iphone.under[t] for t in ("files", "lockdown", "screenshot", "to", "launch")) and st.RUN is None,
       f"every tool of the evening that reaches the phone runs under its hold, and none after it ({w.iphone.under})")
    got = {}
    for free in (9, 26):     # too little beside the other parts' models; enough
        w, k = week(f"hand-{free}", first="t", free=free)
        others = [i for f, t in w.tags.items() if t in ("t", "b1", "b2", "a") for i in w.items[f] if i.repo]
        code, said = by_hand(w, noon)
        got[free] = (code, all(w.has(i) for i in others), said)
    ok(got[9][:2] == (dj.EXIT_DEVICE, True) and "k needs " in got[9][2][0] and "a person has to make room" in got[9][2][0]
       and got[26][1], f"--part k: no model of a part still to make goes for it, the ledger says how much room it needs ({got})")
    for argv, words in ((["--only", "iphone18pro", "--part", "nope"], "with --part TAG (t, b1, b2, a, "), (["--only", "s26", "--part", "a"], "alone")):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "dashboard_job.py"), "auto", *argv, "--evening-send", "--dry-run"],
                           cwd=ROOT, capture_output=True, text=True)
        ok(r.returncode == 2 and words in r.stderr, f"--evening-send {' '.join(argv)}: refused ({r.returncode}; {r.stderr.strip()[-160:]})")


def iphone_reason_cases(tmp, dj):
    """The ledger's reason of an iPhone run without a number is the app's own error in plain words (§17), and a cause that
    half an hour does not change is not tried again."""
    print("--- why an iPhone cell has no number")
    st = dj.iphone_store
    full = "YARDSTICK_RUN_FAIL run=1 error=Model load failed: The operation couldn’t be completed. No space left on device\n"
    bundle = ("YARDSTICK_RUN_FAIL run=4 error=Model load failed: Core AI bundle 'qwen3_4b_gpu' not found. Side-load the exported "
              "folder into Documents/CoreAIModels/qwen3_4b_gpu/ (it must contain metadata.json, the .aimodel, and tokenizer/).\n")
    words = [st.error_words(t) for t in (full, bundle, "YARDSTICK_FATAL no such model\n", "YARDSTICK_RUN_OK run=1\n",
                                         "ERROR: the device was not, or could not be, unlocked.\n",
                                         "YARDSTICK_RUN_FAIL run=1 error=first\nYARDSTICK_RUN_FAIL run=1 error=second\n")]
    ok(words == [st.FULL, "the model bundle qwen3_4b_gpu is not on the phone", "no such model", "",
                 "the phone refused the launch: ERROR: the device was not, or could not be, unlocked.", "second"],
       f"error words: a full storage and a missing bundle in plain words, any other as the app wrote it ({words})")
    w = IPhoneWeek(tmp, dj, "ipr", free=60)
    mlx = ("mlx-swift", "mlx-community/Qwen3-0.6B-4bit", "short-chat", None)
    mlx35 = ("mlx-swift", "mlx-community/Qwen3.5-0.8B-MLX-4bit", "short-chat", None)
    lrt = ("litert-lm", "litert-community/Qwen3-0.6B/dynamic_int8", "short-chat", None)

    def failing(text):
        def run(cells, platform, camp, env, *a, **k):
            d = os.path.join(w.base, dj.campaign_rel(camp, platform))
            os.makedirs(d, exist_ok=True)
            for rt, mid, task, _ in (mlx, lrt, mlx35):
                with open(os.path.join(d, "console_" + f"{rt}_{mid}_{task}".replace("/", "_").replace(".", "_") + ".txt"), "w") as fh:
                    fh.write("YARDSTICK_BEGIN\n" + text)
            w.runs_made.append(camp)
            return 0
        return run
    got = {}
    for name, text in (("full", full), ("other", "YARDSTICK_RUN_FAIL run=1 error=the engine ended\n")):
        w.runs_made = []
        code, said = w.a_night(datetime.datetime(2099, 1, 5, 5, 30), run_matrix=failing(text), admit=lambda *a, **k: (
            False, "anchor-short", {}), recorded_cells=lambda *a: ({mlx, lrt}, set()))
        got[name] = (code, said, len(w.runs_made), [s for s in w.slept if s > 60], [s.get("reason") for s in w.sessions.values()],
                     [s.get("cells_failed") for s in w.sessions.values()])
    ok(got["full"][:5] == (dj.EXIT_ABORTED, [f"anchor-short: {st.FULL}: litert-lm {lrt[1]} short-chat, mlx-swift {mlx[1]} short-chat"],
                           1, [], ["anchor-short"]) and len(got["full"][5][0]) == 2,
       f"a full phone: the ledger says so, SESSION.json keeps the rule's name beside the cells' reasons, no second try ({got['full']})")
    ok(got["other"][0] == dj.EXIT_ABORTED and got["other"][2] == 2 and got["other"][3] == [1800.0]
       and got["other"][1][0].startswith("anchor-short: the engine ended: "),
       f"another failure: named too, tried once more after the abort wait ({got['other'][:4]})")

    # the first launch began nothing: the picture names the box; without one, what was seen; no second try half an hour later
    silent = "YARDSTICK_METAL_DEVICE name=GPU\nYARDSTICK_SILENT the app started nothing in 120 s: the launch was ended\n"
    for name, screen, says in (
            ("box", "20:31\niOS 27.3 Release\nCandidate Not Installed\nOK\n",
             'a box is on the phone\'s screen ("iOS 27.3 Release Candidate Not Installed"): a person has to tap it away (OK or Later, never Install)'),
            ("no box", "20:31\nPhotos\n", f"{st.SILENT} in 120 s: a person has to look at the phone's screen")):
        w.runs_made, w.iphone.screen = [], screen
        os.makedirs(os.path.join(w.base, "logs", "bin"), exist_ok=True)
        with w.week_on(datetime.datetime(2099, 1, 5, 2)):
            os.makedirs(os.path.dirname(dj.screen_reader()), exist_ok=True)
            open(dj.screen_reader(), "w").close()
        code, said = w.a_night(datetime.datetime(2099, 1, 5, 5, 30), run_matrix=failing(silent), admit=lambda *a, **k: (
            False, "anchor-short", {}), recorded_cells=lambda *a: ({mlx, lrt}, set()))
        ok(code == dj.EXIT_ABORTED and len(w.runs_made) == 1 and said == [
            f"anchor-short: {says}: litert-lm {lrt[1]} short-chat, mlx-swift {mlx[1]} short-chat"]
           and not [s for s in w.slept if s > 60], f"a silent first launch, {name}: said, not tried again ({code} {said})")
    # what the box says can be the owner's: it is in the ledger and the log, never in a file of the run, which is committed
    private = ("some.person@example.com", "481516", "Enter the password", "Verification code")

    def last_silent(cells, platform, camp, env, *a, **k):
        failing(silent)(cells, platform, camp, env)
        w.run(cells, platform, camp, env, 0, False)
        return 0
    for name, screen in (("password", 'Apple Account Verification\nEnter the password for "some.person@example.com" in\nSettings.\nOK\n'),
                         ("code", "20:31\nVerification code: 481516 is for some.person@example.com\n")):
        for phase in ("anchor", "payload"):
            w.runs_made, w.iphone.screen, w.done, seen = [], screen, {}, {}
            rows = {mlx, lrt} if phase == "anchor" else {mlx, mlx35}

            def cleaned(path, *a, **k):
                """The run's files as they stand when the firing has ended (the next line of a_night deletes them)."""
                for d, _, names in os.walk(path):
                    for n in names:
                        with open(os.path.join(d, n), encoding="utf-8", errors="replace") as fh:
                            seen[os.path.join(d, n)] = fh.read()
                return rmtree(path, *a, **k)
            rmtree = shutil.rmtree
            with mock.patch.object(shutil, "rmtree", cleaned):
                code, said = w.a_night(datetime.datetime(2099, 1, 5, 5, 30), run_matrix=last_silent,
                                       **({"admit": lambda *a, **k: (False, "anchor-short", {})} if phase == "anchor" else {}),
                                       recorded_cells=lambda rel, f, *a: (rows if phase == "anchor" or "-t-" in rel else set(), set()))
            told = [c for s in w.sessions.values() for c in s.get("cells_failed") or []]
            leaked = sorted({f"{os.path.basename(p)}: {x}" for p, text in seen.items() for x in private if x in text})
            ok(told and {why for _, why in told} == {"a box is on the phone's screen: a person has to tap it away (OK or Later, never Install)"}
               and any(p.endswith("SESSION.json") for p in seen) and not leaked and "some.person@example.com" in said[0],
               f"a box with the owner's words ({name}, {phase} phase): the ledger has them, no file of the run does "
               f"({len(seen)} files read; {leaked}; {told}; {said[:1]})")
    w.done = {}
    more = [st.error_words(t) for t in (
        "YARDSTICK_BEGIN runtime=core-ai model=q\nYARDSTICK_RUN_FAIL run=1 error=The operation couldn’t be completed. No such file or directory\n",
        "YARDSTICK_BEGIN runtime=mlx-swift model=q\nYARDSTICK_RUN_FAIL run=1 error=No such file or directory\n",
        "YARDSTICK_BEGIN runtime=litert-lm\nApp terminated due to signal 9.\n")]
    ok(more[0].startswith(st.HALF) and more[1] == "No such file or directory" and more[2].startswith("iOS ended the app (signal 9)"),
       f"error words: half an entry in the Core AI cache, an app that iOS ended ({more})")

    def payload(cells, platform, camp, env, *a, **k):
        rc = failing(bundle)(cells, platform, camp, env)
        w.run(cells, platform, camp, env, 0, False)
        return rc
    code, said = w.a_night(datetime.datetime(2099, 1, 5, 5, 30), run_matrix=payload,
                           recorded_cells=lambda rel, f, *a: ({mlx, mlx35} if "-t-" in rel else set(), set()))
    ok(said and said[0].startswith("ok; no number for 2 cells: the model bundle qwen3_4b_gpu is not on the phone: "),
       f"a payload run's cells without a number are in the ledger line, each reason once ({said[:1]})")

    # the runner leaves such a row out, without its cooldown
    cells = os.path.join(w.base, "out-ios.cells")
    with open(cells, "w") as fh:
        fh.write("ios mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3\nios core-ai core-ai/qwen3-4b-gpu short-chat cooldown=300\n"
                 "ios llama.cpp unsloth/Qwen3-0.6B-GGUF/Q4_K_M short-chat cooldown=50\n")
    env = dict(os.environ, DRY_RUN="1", DEV="SELFTEST-IPHONE", CAMPAIGN="selftest-rows-out", DRY_RUN_START="1800000000",
               BENCH_ROWS_OUT="core-ai core-ai/qwen3-4b-gpu the model bundle qwen3_4b_gpu is not on the phone\nlitert-lm x y")
    env.pop("BENCH_UDID", None)
    r = subprocess.run(["bash", os.path.join(ROOT, "scripts", "bench_matrix_iphone.sh"), "run", cells], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    ok(r.returncode == 0 and "CELL_SKIP ios core-ai core-ai/qwen3-4b-gpu short-chat reason=the model bundle qwen3_4b_gpu is not on the phone"
       in r.stdout and "CELL core-ai" not in r.stdout and r.stdout.count("=== CELL ") == 2 and "cooldown 300s" not in r.stdout
       and "cooldown 50s" in r.stdout, f"runner: BENCH_ROWS_OUT keeps a row from starting, its cooldown too (exit {r.returncode})")


def iphone_model_file_cases(tmp, dj):
    """MODEL_FILES.json of an iPhone's payload run names the file each model was (§17)."""
    print("--- which model files an iPhone run measured")
    D = datetime.datetime
    w = IPhoneWeek(tmp, dj, "ipf", free=60)
    w.an_evening(D(2099, 1, 4, 20, 30))
    with w.week_on(D(2099, 1, 4, 20, 30)):
        hashed = dj.iphone_store.bundle_hashes(os.path.join(w.bundles, "qwen3_0_6b_4bit_gpu"), dj.bundle_hash_file(), read=False)
        rel = "results/raw/2099-01-05-dashboard-v1-iphone18pro-a-ios"
        os.makedirs(os.path.join(dj.ROOT, rel), exist_ok=True)
        dj.iphone_model_files(w.dev, rel, "matrices/dashboard-text-v1-ios-a.cells", {})
        with open(os.path.join(dj.ROOT, rel, dj.MODEL_FILES)) as fh:
            files = json.load(fh)
        items = {i.name: i for i in w.items["matrices/dashboard-text-v1-ios-a.cells"]}
        w.iphone.listing_fails = 2
        os.unlink(os.path.join(dj.ROOT, rel, dj.MODEL_FILES))
        dj.iphone_model_files(w.dev, rel, "matrices/dashboard-text-v1-ios-a.cells", {})
        silent = not os.path.exists(os.path.join(dj.ROOT, rel, dj.MODEL_FILES))
    name = "mlx-swift Qwen/Qwen3-1.7B-MLX-4bit"
    core = files["core-ai core-ai/qwen3-0.6b-4bit-gpu"]["files"]
    ok(files[name] == {"revision": "abc", "files": [{"file": None, "bytes": items[name].size,
                                                      "sha256": hashlib.sha256(name.encode()).hexdigest()}]}
       and hashed and {f["file"]: f["sha256"] for f in core} == {f: h for f, (_, h) in hashed.items()},
       f"a downloaded model by its blob's name, a bundle by the hashes the evening took ({files[name]}, {len(core)} files)")
    ok(silent, "a phone that does not tell its files: no file is written, the run stands")


def iphone_neural_cases(tmp, dj):
    """After a night with a full storage no Neural Engine row starts until a known bundle has given its number again (§17)."""
    print("--- the iPhone's Neural Engine rows after a full storage")
    D, st = datetime.datetime, dj.iphone_store
    row, t = "core-ai core-ai/qwen3-0.6b-ane", "matrices/dashboard-text-v1-ios-t.cells"

    def week(name, rate, reason, on_record=True):
        """A phone whose part t has a Neural Engine row (this repo's weekly runs have none), after a firing with `reason`."""
        w = IPhoneWeek(tmp, dj, "ipn-" + name, free=60)
        path = os.path.join(w.base, t)
        with open(path) as fh:
            text = fh.read()
        os.unlink(path)
        with open(path, "w") as fh:
            fh.write(text + f"ios {row} short-chat cooldown=300\n")
        item = next(i for i in st.items_of(path) if i.name == row)
        w.iphone.items[item.runtime, item.model] = item
        for n, size in (("metadata.json", 634), ("main.mlirb", 10**8)):
            w.iphone.files[f"{st.BUNDLES}{item.bundle}/{n}"] = size
        w.iphone.rate = rate
        rows = [{"campaign": c, "platform": dj.CSV_PLATFORM["ios"], "device": w.dev["identifier"], "runtime": "core-ai",
                 "model_id": item.model, "task": "short-chat", "cold_run": cold, "decode_tps": v, "timestamp": "2098-12-20T00:00:00Z"}
                for c, cold, v in (("2098-12-13-dashboard-v1-x-ios", "False", "90"), ("2098-12-20-dashboard-v1-x-ios", "True", "9"),
                                   ("2098-12-20-dashboard-v1-x-ios", "False", "50"), ("2098-12-20-dashboard-v1-x-ios", "False", "52"))]
        rows = rows if on_record else []
        def book(*lines):
            """The ledger's file, which the stand-in of the job's ledger() does not write."""
            with w.week_on(D(2099, 1, 4, 20)):
                os.makedirs(dj.LOG_DIR, exist_ok=True)
                path = os.path.join(dj.LOG_DIR, "ledger.tsv")
                with open(path, "a") as fh:
                    if not fh.tell():
                        fh.write("started\tended\tdevice\tcampaign\tverdict\treason\texit\tminutes\tattempt\n")
                    fh.writelines(f"{at}\t\t{key}\t\t\t{why}\t\t\t\n" for at, key, why in lines)
        book(("2099-01-03 05:30:00", w.key, reason), ("2099-01-03 06:30:00", "s26", st.FULL))
        evening = w.an_evening(D(2099, 1, 4, 20, 30), load_rows=lambda path=None: [dict(r) for r in rows])
        book(*(("2099-01-04 20:30:00", w.key, why) for why in evening[1]))
        env = {}
        with w.week_on(D(2099, 1, 5, 5, 30)):
            if name == "cleaned":
                w.iphone.files["tmp/CFNetworkDownload_A.tmp"] = 4 * 10**9
                w.iphone.room -= w.iphone.free
                dj.iphone_start(w.key, w.dev, [t], w.schedule["anchors"], env,
                                week=([], []), desk=SimpleNamespace(hold=True))
                assert w.iphone.free > st.START_MARGIN and row in env.get("BENCH_ROWS_OUT", "")
            out = dj.iphone_start(w.key, w.dev, [t], w.schedule["anchors"], env)
        return evening[0], evening[1], w.iphone.ran, out, env.get("BENCH_ROWS_OUT", "")
    _, _, _, out, _ = week("cleaned", 30.0, "ok")
    ok(row in out, "making room leaves the Neural Engine check due at the next sitting too")
    w = IPhoneWeek(tmp, dj, "neural-untold")
    with w.week_on(D(2099, 1, 5, 5, 30)), mock.patch.object(dj, "iphone_storage", lambda *a, **k: None), \
            mock.patch.object(dj, "iphone_items", lambda dev, cells: [SimpleNamespace(name=row, neural=True)]):
        env, first = {}, dj.iphone_start(w.key, w.dev, [t], w.schedule["anchors"], {})
        dj.iphone_notes(w.key, full="2099-01-04")
        out = dj.iphone_start(w.key, w.dev, [t], w.schedule["anchors"], env)
    ok(first == {} and row in out and row in env["BENCH_ROWS_OUT"],
       "a phone that does not tell its files keeps the row out that waits for the check, and nothing else")
    code, said, ran, out, env = week("well", 49.0, "ok")
    ok((code, ran, out, env) == (dj.EXIT_OK, [], {}, ""), f"no full storage: no control run, the row starts ({code} {said} {out})")
    code, said, ran, out, env = week("good", 47.0, f"anchor-short: {st.FULL}: x")
    ok(code == dj.EXIT_OK and ran == [row] and out == {} and
       f"{dj.NEURAL_OK} the full storage of 2099-01-03 ({row} 47.0 tokens/s, 51.0 before)" in said[0],
       f"a full storage: the evening runs a known bundle, it gives its number, the row starts again ({code} {said} {out})")
    for name, rate, says in (("slow", 30.0, "30.0 tokens/s, 51.0 before"), ("refused", 0.0, "failedToSpecialize")):
        code, said, ran, out, env = week(name, rate, f"ok; no number for 1 cell: {st.FULL}: x")
        ok(code == dj.EXIT_DEVICE and ran == [row] and says in said[0] and "a person has to install the app again" in said[0]
           and list(out) == [row] and "2099-01-03" in out[row] and env.startswith(row + " the phone's storage was full"),
           f"{name}: the ledger says it, the row stays out ({code} {said} {out})")
    code, said, ran, out, env = week("unknown", 50.0, "the phone's storage is full: 0.3 GB free: a person has to make room", False)
    ok(code == dj.EXIT_DEVICE and ran == [] and "a person has to run a known bundle" in said[0] and list(out) == [row],
       f"no number on record: nothing to compare, the row stays out ({code} {said} {out})")


def pause_cases(tmp, dj):
    """A timing run uses this computer while the evening step sends (§13): the send waits inside the proxy with its
    connection open and goes on after it; the wait is no dead phone and is said in the log; the end of the step stops a
    send that waits; with no file named nothing waits."""
    print("--- a timing run on this computer while the evening step sends")
    import socket
    import adb_throttle
    base = os.path.join(tmp, "pause")
    phone, bin_dir = os.path.join(base, "phone"), os.path.join(base, "bin")
    os.makedirs(phone)
    os.makedirs(bin_dir)
    with open(os.path.join(bin_dir, "adb"), "w") as fh:
        fh.write(PAUSE_ADB.replace("__PHONE__", repr(phone)))
    os.chmod(os.path.join(bin_dir, "adb"), 0o755)
    timing, name, whole = os.path.join(base, "timing"), "m.litertlm", 6_000_000
    local, there = os.path.join(base, name), os.path.join(phone, name)
    with open(local, "wb") as fh:
        fh.write(os.urandom(whole))
    with open(local, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    begins = [f"some-bench timing pid {os.getpid()} since now"]     # what the timing run writes, once 1.5 MB are there
    seen, came = {}, []     # `came`: the bytes of every read

    def serve(c):
        try:
            head = b""
            while not head.endswith(b"\n"):
                b = c.recv(1)
                if not b:
                    return
                head += b
                came.append(1)
            if head.startswith(b"push "):
                n = 0
                with open(os.path.join(phone, head[5:-1].decode()), "wb", buffering=0) as fh:
                    while True:
                        b = c.recv(65536)
                        if not b:
                            break
                        n += len(b)
                        fh.write(b)
                        came.append(len(b))
                        if n > 1_500_000 and begins:
                            with open(timing, "w") as line:
                                line.write(begins.pop())
            c.sendall(b"K")
        except OSError:
            seen["cut"] = seen.get("cut", 0) + 1
        finally:
            c.close()

    def accept():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(c,), daemon=True).start()
    accepting = threading.Thread(target=accept, daemon=True)
    accepting.start()
    target = f"tcp:127.0.0.1:{srv.getsockname()[1]}"
    rc = dj.phone_runner()
    send = dj.Send(dj.Part("a.cells", 1.0, "a", dj.HALF), rc.Copy("/data/local/tmp/llmbench/models/" + name, name, local, sha),
                   0.006, 1.0, None)

    def size():
        return os.path.getsize(there) if os.path.exists(there) else -1

    def stands(wait_s=60):
        """The size of the file on the phone once the proxy holds the send back and all it let through has come."""
        end = time.time() + wait_s
        while time.time() < end:
            ps = list(dj._PC_PROXY.values())
            if any(p.held for p in ps) and sum(p.sent for p in ps) == sum(came):
                return size()
            time.sleep(0.02)
        return None

    def during():
        """While the send waits: the size stands, a command goes through at once; then the timing run ends."""
        seen["first"] = stands()
        t0 = time.time()
        try:
            code = subprocess.run(["adb", "-s", "S", "shell", "true"], timeout=20).returncode
        except subprocess.TimeoutExpired:
            code = "waited"
        seen["command"] = code, time.time() - t0
        while seen["first"] is not None and dj.sends_paused() < 1.5:
            time.sleep(0.05)
        seen["second"] = stands()
        open(timing, "w").close()
    with mock.patch.dict(os.environ, {"PATH": bin_dir + os.pathsep + os.environ["PATH"], "BENCH_MAC_TIMING_LOCK": timing}), \
            mock.patch.object(dj, "SEND_LIMIT", {"mb_per_s": 2, "phones": ["pixel8a"]}), \
            mock.patch.object(dj, "PC_ADB_SOCKET", target), mock.patch.object(dj, "_LOCAL_ADB_SOCKET", None), \
            mock.patch.object(dj, "android_server", lambda s: (target, "device")), \
            mock.patch.object(dj, "_PC_PROXY", {}), mock.patch.object(dj, "LOG_DIR", base), mock.patch.object(dj, "NO_SEND", None), \
            mock.patch.object(dj, "WATCH_POLL_S", 0.2), mock.patch.object(adb_throttle.TimingRun, "POLL_S", 0.05), \
            contextlib.redirect_stdout(io.StringIO()):
        # --- the pause comes in the middle of the send, and ends
        dj.use_adb_server("S", "pixel8a", evening=True)
        t = threading.Thread(target=during, daemon=True)
        t0 = time.time()
        t.start()
        done = dj.send_one(None, {"serial": "S"}, send, datetime.datetime.now() + datetime.timedelta(minutes=5))
        own_s = time.time() - t0 - done[2]
        t.join(60)
        with open(there, "rb") as fh:
            same = hashlib.sha256(fh.read()).hexdigest() == sha
        first = dict(seen)
        # --- it runs into the end of the step (the no-send window comes after it): stopped there
        os.unlink(there)
        os.unlink(there + ".sha256")
        seen.clear()
        begins.append("some-bench timing pid %d since now" % os.getpid())
        got = []
        watch = threading.Thread(target=lambda: got.append(stands()), daemon=True)
        watch.start()
        t0, limit = time.time(), 2 * own_s + 5      # the whole send took `own_s` without its pause
        late = dj.send_one(None, {"serial": "S"}, send, datetime.datetime.now() + datetime.timedelta(seconds=limit))
        took = time.time() - t0
        watch.join(60)
        left, conns = sorted(os.listdir(phone)), [len(p.open) for p in dj._PC_PROXY.values()]
        # --- a send that does not get on although nothing holds it back is stuck; one that is held back is not
        open(timing, "w").close()
        with open(os.path.join(bin_dir, "adb"), "w") as fh:
            fh.write("#!/bin/sh\nexec sleep 60\n")
        with mock.patch.object(dj, "SEND_TIME_S", 1):
            t0 = time.time()
            stuck = dj.send_one(None, {"serial": "S"}, send, datetime.datetime.now() + datetime.timedelta(minutes=5))
            stuck_s = time.time() - t0
    adb_throttle.end_listener(srv, accepting)
    ok(done[0] and same and first["first"] is not None and 1_000_000 < first["first"] < whole
       and first["second"] == first["first"] and done[2] >= 1.5,
       f"timing run: a send that is under way when one begins stops where it is, its connection open, and goes on to the end "
       f"when it is over ({done}; {first}; whole {same})")
    ok(first["command"][0] == 0 and first["command"][1] < 20,
       f"timing run: a command to the phone goes through meanwhile, the pause holds back model files only ({first['command']})")
    ok(late[0] is False and "was stopped" in late[1] and got and got[0] is not None and 0 < got[0] < whole
       and name not in left and conns and not any(conns) and took < limit + 30 and late[2] >= 1,
       f"timing run: a send that still waits at the end of the evening step is stopped, its part of the file is off the "
       f"phone and its connection closed ({late}; {took:.1f} s; {got}; {left}; {conns})")
    ok(stuck[0] is False and "of its own time" in stuck[1] and stuck_s < 40,
       f"timing run: a send that gets nowhere with no timing run on is stopped after its own time ({stuck}; {stuck_s:.1f} s)")

    # --- the phone goes away during a pause: the sender hears it then, not at the end of the timing run
    with open(timing, "w") as fh:
        fh.write("x timing")
    gone_srv = socket.socket()
    gone_srv.bind(("127.0.0.1", 0))
    gone_srv.listen(1)
    with mock.patch.object(adb_throttle.TimingRun, "POLL_S", 0.05):
        p = adb_throttle.Proxy(f"tcp:127.0.0.1:{gone_srv.getsockname()[1]}", None, adb_throttle.TimingRun(timing))
        c = socket.create_connection(("127.0.0.1", p.port))
        c.settimeout(20)
        far, _ = gone_srv.accept()
        far.settimeout(0.5)
        n, end = 0, time.time() + 30
        c.sendall(b"x" * (adb_throttle.SMALL + 2 * adb_throttle.CHUNK))     # the socket buffers take what waits
        while time.time() < end:
            try:
                n += len(far.recv(65536))
            except socket.timeout:
                if p.held:
                    break       # nothing more comes: what is under SMALL went, by whole reads of the proxy
        waits = p.held
        far.close()
        try:
            heard = c.recv(1) == b""
            t0 = time.time()
            while p.open and time.time() < t0 + 20:
                time.sleep(0.05)
        except OSError as e:
            heard = isinstance(e, ConnectionError)
        left_open = len(p.open)
        p.close()
    c.close()
    gone_srv.close()
    ok(waits == 1 and adb_throttle.SMALL - adb_throttle.CHUNK < n <= adb_throttle.SMALL and heard and left_open == 0,
       f"timing run: a phone that goes away during a pause is noticed then, though the timing run goes on (held {waits}, "
       f"{n} B went, heard {heard}, open {left_open})")

    # --- 40 minutes of pause: neither the runner's push nor the job's own limit takes it for a dead phone
    asked = []
    for env in ({"BENCH_SEND_BY": str(time.time() + 5 * 3600)}, {"BENCH_NO_SEND_WINDOW":
                                                                 f"{datetime.datetime.now() + datetime.timedelta(hours=5):%H:%M}-"
                                                                 f"{datetime.datetime.now() + datetime.timedelta(hours=6):%H:%M}"}):
        with mock.patch.dict(os.environ, env), mock.patch.object(rc, "adb", lambda *a, **k: asked.append(k["timeout"])):
            rc.push_by(local, "/data/local/tmp/llmbench/models/" + name, "S", 1800)
    clock = SimpleNamespace(monotonic=lambda: clock.now, now=0.0)
    held, ends = [0.0], []
    with mock.patch.object(dj, "time", clock), mock.patch.object(dj, "sends_paused", lambda: held[0]):
        for at, paused in ((2400 + 600, 2400), (4 * 2400 + 2600, 4 * 2400), (2800, 0)):
            clock.now, held[0] = 0.0, 100.0
            spent = dj.SendTime()
            clock.now, held[0] = float(at), 100.0 + paused
            try:
                spent.update()
                ends.append("goes on")
            except dj.SendStuck:
                ends.append("stuck")
    ok(asked[0] > 4 * 3600 and asked[1] == 1800 and ends == ["goes on", "goes on", "stuck"],
       f"timing run: a pause of 40 minutes, or four of them, is no dead phone: the push under the job's end has no limit of "
       f"its own (a sitting's push keeps its 30 min), and the job counts the send's own time only ({asked}; {ends})")

    # --- the log says how long, and the rate is that of the time the send went on (none here: a second at least counts); the
    # anchors file of 0.4 GB goes first
    nb = NightBench(tmp, dj, "pause")
    paused = iter([0.0, 2460.0, 2460.0])
    with contextlib.redirect_stderr(io.StringIO()):
        nb.evening(datetime.datetime(2099, 1, 1, 21, 0), sends_paused=lambda: next(paused, 2460.0))
    said = [ln for ln in nb.said.getvalue().splitlines() if ": sent m_" in ln]
    ok(len(said) > 1 and ", 400.0 MB/s; paused for 41m of it in all, a timing run used this computer)" in said[0]
       and "paused" not in said[1], f"timing run: the log says how long a send was paused in all, its MB/s without that, and "
       f"nothing of one that was not ({said[:2]})")

    # --- what the file says; no file named: as before
    lines = {"": False, "\n": False, "x timing": True, f"x timing pid {os.getpid()} since y": True}
    gone = subprocess.Popen(["true"])
    gone.wait()
    lines[f"x timing pid {gone.pid} since y"] = False
    read = {}
    for text in lines:
        with open(timing, "w") as fh:
            fh.write(text)
        read[text] = adb_throttle.TimingRun(timing).on()
    os.unlink(timing)
    ok(read == lines and adb_throttle.TimingRun(timing).on() is False,
       f"timing run: one is on while the file holds a line; a line of a process that is gone, an empty file and no file say "
       f"none is ({read})")
    line = f"x timing pid {os.getpid()} since y"
    for end in (".accuracy", ".gpu-alone"):
        beside = {}
        for what, text in (("no second file", None), ("the same line", line + "\n"), ("another line", "old " + line), ("empty", "")):
            with open(timing, "w") as fh:
                fh.write(line)
            if text is not None:
                with open(timing + end, "w") as fh:
                    fh.write(text)
            beside[what] = adb_throttle.TimingRun(timing).on()
        os.unlink(timing)
        beside["the second file alone"] = adb_throttle.TimingRun(timing).on()
        os.unlink(timing + end)
        ok(beside == {"no second file": True, "the same line": False, "another line": True, "empty": True,
                      "the second file alone": False},
           f"timing run: a run whose line stands in the file's {end} too only checks answers and holds no send up; another "
           f"line there, or none, says nothing ({beside})")
    ways = {}
    paths = os.path.join(base, "local-paths.json")
    for what, text in (("no local paths", None), ("no key", "{}"), ("the key", json.dumps({"mac_timing_lock": timing}))):
        if text is not None:
            with open(paths, "w") as fh:
                fh.write(text)
        for key, server in (("s26", None), ("pixel8a", target)):
            for evening in (True, False):
                with mock.patch.dict(os.environ, {"ADB_SERVER_SOCKET": "x"}), mock.patch.object(dj, "_PC_PROXY", {}), \
                        mock.patch.object(dj, "LOCAL_PATHS", paths), mock.patch.object(dj, "PC_ADB_SOCKET", target), \
                        mock.patch.object(dj, "android_server", lambda s, at=server: (at, "device")), \
                        mock.patch.object(dj, "SEND_LIMIT", {"mb_per_s": 2, "phones": ["pixel8a"]}), \
                        mock.patch.object(dj, "LOG_DIR", base), contextlib.redirect_stdout(io.StringIO()):
                    os.environ.pop("BENCH_MAC_TIMING_LOCK", None)
                    dj.use_adb_server("S", key, evening=evening)
                    made = list(dj._PC_PROXY.values())
                    ways[(what, key, evening)] = (os.environ.get("ADB_SERVER_SOCKET") == (made[0].socket if made else None),
                                                  [(p.bucket is not None, p.timing is not None) for p in made])
                    for p in made:
                        p.close()
    limit = (True, [(True, False)])
    ok(all(ways[(w, "s26", e)] == (True, []) and ways[(w, "pixel8a", e)] == limit
           for w in ("no local paths", "no key") for e in (True, False))
       and ways[("the key", "s26", False)] == (True, []) and ways[("the key", "pixel8a", False)] == limit
       and ways[("the key", "s26", True)] == (True, [(False, True)]) and ways[("the key", "pixel8a", True)] == (True, [(True, True)]),
       f"timing run: without the key every phone is reached as before; with it the evening step alone waits, for the phone "
       f"on this host's own cable too, and a sitting never does ({ways})")


def told_cases(tmp, dj):
    """A firing that ends early (§13): the night goes on where it can, and where it cannot a line says so."""
    print("--- a firing that ends early: it goes on where it can, and says so where it cannot")
    D = datetime.datetime
    nb = NightBench(tmp, dj, "told")
    monday = next(D(2099, 1, d) for d in range(5, 12) if D(2099, 1, d).weekday() == 0)
    night = monday + datetime.timedelta(days=2, hours=2)

    # --- a disk that takes nothing costs the log its lines, never the sitting
    def full(*_):
        raise OSError(28, "No space left on device")
    disk, ended = SimpleNamespace(write=full, flush=full, close=full, name="full"), []
    for call in (lambda: dj.log("a line"), lambda: dj.open_log("told")):
        with mock.patch.object(dj, "_LOG", disk), mock.patch.object(dj, "LOG_DIR", nb.base), contextlib.redirect_stdout(disk):
            try:
                call()
            except OSError as e:
                ended.append(str(e))
            if dj._LOG is not disk:
                dj._LOG.close()
    ok(not ended, f"log: a disk that is full costs the log its lines, the sitting goes on ({ended})")

    # --- a phone that is busy when its retake asks for it is asked again after the poll, as it is without one
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    a1 = "android litert-lm m/a1 short-chat backend=cpu file=a1.litertlm"
    out = {}
    for busy in (1, 99):
        asked = []

        def join(*a):
            asked.append(a)
            if len(asked) <= busy:
                raise dj.Busy("the CPU clock is held down")
            return nb.join(*a)
        nb.retake(monday, a1)
        code, made, reasons = nb.fire(night, no_retake=False, line_join=join)
        out[busy] = code, made, len(asked), nb.retakes()
    ok(out[1] == (dj.EXIT_OK, ["anchors", "retake", "anchors", "a", "b", "x"], 3, ["done"])
       and out[99] == (dj.EXIT_BUSY, [], 3, ["pending"]),
       f"retakes: a phone that is busy for a moment is asked again after the poll, and the week's runs follow the retake; one that "
       f"stays busy ends the firing with its busy window ({out})")

    # --- one firing takes a retake once, also when the phone was busy after it
    nb.retake(monday, a1)
    nb.runs = {"anchors": lambda: nb.phone.files.pop(FakePhone.MODELS + "m_a1_a1.litertlm", None) and 0 or 0}
    chosen = "nb", nb.dev, [{"key": "nb", "state": "candidate", "detail": "x"}]
    code, made, reasons = nb.fire(night, no_retake=False, resolve_device=lambda *a, **k: nb.stage(nb.a) or chosen)
    ok(made[:4] == ["anchors", "anchors", "b", "x"] and nb.retakes() == ["pending"],
       f"retakes: one whose anchor phase ran and whose own run could not start is not asked again by the firing; the week's runs "
       f"follow ({code}; {made}; {nb.retakes()})")
    nb.runs = {}
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    catalog, groups, asked = os.path.join(nb.base, "catalog.json"), dj.retake_groups, []
    Path(catalog).write_text("{}")

    def two(key, dev, write=True):
        return {None if e["id"] == "r0" else catalog: [e] for g in groups(key, dev, write).values() for e in g}

    def busy_second(*a):
        asked.append(a)
        if len(asked) == 2:
            raise dj.Busy("the CPU clock is held down")
        return nb.join(*a)
    nb.retake(monday, a1, a1.replace("a1", "a2"))
    refused = []

    def admit(schedule, dev, rel, platform, sitting=()):
        """The first retake's anchor phase is refused, each time."""
        refused.extend([rel] if "-retake-r0" in rel else [])
        return "-retake-r0" not in rel, "thermal", {"anchors": []}
    code, made, reasons = nb.fire(night, no_retake=False, retake_groups=two, line_join=busy_second, admit=admit)
    ok(len(refused) == 1 and nb.retakes() == ["pending", "done"] and made[-3:] == ["a", "b", "x"],
       f"retakes: with two of them and the phone busy at the second, the refused first one has one try in the night ({code}; "
       f"{made}; {nb.retakes()})")

    # --- a retake that was measured and refused, tried again the same day: each try has campaigns of its own
    camps, admitted = [], iter([True, False, True, True])      # the first try is refused on the anchor rows of its own run

    def run(cells, platform, camp, *a, **k):
        camps.append(camp)
        os.makedirs(os.path.join(nb.base, dj.campaign_rel(camp, platform)), exist_ok=True)
        return 0
    nb.retake(monday, a1)
    with nb.on(night, run_matrix=run, admit=lambda *a, **k: (next(admitted), "x", {"anchors": []})):
        tries = [dj.retake_sitting(nb.schedule, "nb", nb.dev, argparse.Namespace(
            suffix=None, dry_run=False, cells=None, part=None, one_part=True, line=True, skip_tonight=set(), started_at=night))
            for _ in range(2)]
    shutil.rmtree(os.path.join(nb.base, "results", "raw"))
    os.makedirs(os.path.join(nb.base, "results", "raw"))
    ok(tries == [dj.EXIT_ABORTED, dj.EXIT_OK] and len(camps) == 4 == len(set(camps)) and nb.retakes() == ["done"],
       f"retakes: one that is tried again on its day never runs in the refused try's campaign ({tries}; {camps})")

    # --- runs that lack their side build are left, not done: the firing says so
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    lacking = {"/data/local/tmp/llmbench/engines/v0.0.1/litert_lm_advanced_main": ""}
    real_tools = dj.phone_tools

    def that_build(cells_file, dev=None):
        """Every row launches the tool of that build."""
        return [(c, next(iter(lacking))) for c, _ in real_tools(cells_file, dev)]
    out = {}
    for name, files in (("all", (nb.a, nb.b, nb.x)), ("two", (nb.b, nb.x))):
        nb.builds = {f: lacking for f in files}
        code, made, reasons = nb.fire(night, phone_tools=that_build)
        out[name] = code, made, [r["verdict"] for r in nb.ledger], sum("side build not on the phone" in r for r in reasons)
    nb.builds = {}
    nb.retake(monday, a1)
    code, made, reasons = nb.fire(night, no_retake=False, phone_tools=that_build, android_side_builds_missing=lambda serial, files, *a, **k: {
        f: lacking for f in files if os.path.basename(f).startswith("retake")})
    out["retake"] = code, made, [r["verdict"] for r in nb.ledger], sum("side build not on the phone" in r for r in reasons)
    ok(out["all"] == (dj.EXIT_DEVICE, [], ["DEVICE"], 1) and out["two"] == (dj.EXIT_OK, ["anchors", "a"], ["OK"], 1)
       and out["retake"] == (dj.EXIT_OK, ["anchors", "a", "b", "x"], ["DEVICE", "OK"], 1) and nb.retakes() == ["pending"],
       f"side build: a firing whose runs all lack theirs ends as DEVICE with a line, a retake that lacks one gives the night to the "
       f"week's runs, and neither reads as done ({out})")

    # --- the anchors' model file changed on the Hub: the evening sends it, or no run of the night could start
    nb.retake(monday)       # none pending: a retake's list has the anchors' rows in it
    nb.phone = FakePhone()
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    was = nb.hub[("m/anchor", "anchor.litertlm")]
    nb.hub[("m/anchor", "anchor.litertlm")] = nb.blob("anchor.litertlm, a newer one", 0.5)
    _, sent, _ = nb.evening(night - datetime.timedelta(hours=5))
    code, made, reasons = nb.fire(night)
    nb.hub[("m/anchor", "anchor.litertlm")] = was
    ok([n for n, _ in sent] == ["m_anchor_anchor.litertlm"] and (code, made) == (dj.EXIT_OK, ["anchors", "a", "b", "x"]),
       f"evening: the anchors' own file is sent ahead when this host has another one than the phone ({[n for n, _ in sent]}; {code}; "
       f"{made}; {reasons})")

    # --- a phone with work left that its firing turns down (the iPhone's idle hours) has a line; after a run it is the normal end
    nb.phone = FakePhone()
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    idle, out = "last record 2.5 h ago, needs 4 h idle; last admitted 2099-01-02 05:40", {}
    chosen = ("nb", nb.dev, [{"key": "nb", "state": "candidate", "detail": "x"}])
    for name, choices in (("turned down", [("waiting", idle)]), ("after a run", [None, ("waiting", idle)]), ("done", [("done", "admitted")])):
        answers = iter([chosen if c is None else (None, None, [{"key": "nb", "state": c[0], "detail": c[1]}]) for c in choices])
        code, made, reasons = nb.fire(night, resolve_device=lambda *a, **k: next(answers))
        out[name] = code, len(made), [r["verdict"] for r in nb.ledger], [r for r in reasons if idle in r]
    ok(out["turned down"][:3] == (dj.EXIT_OK, 0, ["NOTHING"]) and len(out["turned down"][3]) == 1
       and out["after a run"] == (dj.EXIT_OK, 4, ["OK"], []) and out["done"] == (dj.EXIT_OK, 0, [], []),
       f"own firing: a phone with work left that it turns down gets a line with the reason; the end after a run and a finished "
       f"week get none ({out})")


def owed_cases(tmp, dj):
    """A firing that ends between its ledger line and its post (a kill, a restart): the next one of the phone posts the sitting."""
    print("--- a sitting whose post did not end is posted by the next firing")
    night = datetime.datetime(2099, 1, 1, 3)
    done = {"resolve_device": lambda *a, **k: (None, None, [{"key": "nb", "state": "done", "detail": "admitted"}])}

    def bench(name):
        """A phone with a night's work, in a repository of its own."""
        nb = NightBench(tmp, dj, "owed-" + name)
        nb.stage(nb.anchors, nb.a, nb.b, nb.x)
        for words in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "t"]):
            subprocess.run(["git", "-C", nb.base, *words], check=True)
        dj._AFTER.clear()
        return nb

    def killed(*a, **k):
        raise KeyboardInterrupt

    def fire(nb, post, **patches):
        """(what the firing posted, its ledger's verdicts and words); one that is killed leaves its campaign dirs."""
        posts = []

        def sent(code, dirs, dry, extra=(), *, on_start=None):
            if on_start:
                on_start()
            posts.append([re.sub(r".*-nb-?|-?android$", "", d) for d in dirs])
            post(nb, dirs)
        with mock.patch.object(shutil, "rmtree", lambda *a, **k: None):     # the bench clears the dirs of a night: here they stay
            try:
                nb.fire(night, post_sitting=sent, **patches)
            except KeyboardInterrupt:
                dj._AFTER.clear()       # that process is gone
        return posts, [(r["verdict"], r["reason"]) for r in nb.ledger]

    import dashboard_post

    def commits(nb, dirs):
        subprocess.run(["git", "-C", nb.base, "add", "-f", "--", *dirs], check=True)
        subprocess.run(["git", "-C", nb.base, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "post"], check=True)
    whole, out = ["anchor", "a", "b", "x"], {}
    for name, first in (("in its post", dict(post=killed)), ("at its ledger line", dict(post=commits, ledger=killed))):
        nb = bench(name.replace(" ", "-"))
        fire(nb, **first)
        out[name] = fire(nb, commits, **done)[0], fire(nb, commits, **done)[0]
    ok(all(got == ([whole], []) for got in out.values()),
       f"owed post: a firing that was killed leaves its night to the next one, which has nothing to measure and posts it, once ({out})")
    nb = bench("stuck")
    tries = [fire(nb, lambda nb, dirs: None, **(done if n else {})) for n in range(5)]
    said = [r for _, rows in tries for v, r in rows if v == "NOTHING"]
    nb = bench("no-check")

    def out_unseen(nb, dirs):
        """The post sends everything out, and its check for drops in speed ends with an error."""
        commits(nb, dirs)
        path = Path(nb.base, "logs", "dashboard-job", "autopilot-ledger.tsv")
        path.parent.mkdir(parents=True, exist_ok=True)
        names = " ".join(os.path.basename(d) for d in dirs)
        path.write_text(f"started\tdirs\tbench_commit\tnote\n{time.strftime('%F %T')}\t{names}\tabc\tred: error (regression_watch.py ran past 600 s); page: x\n")
    unseen = [fire(nb, out_unseen, **(done if n else {})) for n in range(2)]
    told = [r for _, rows in unseen for v, r in rows if v == "NOTHING"]
    ok([len(posts) for posts, _ in unseen] == [1, 0] and len(told) == 1
       and re.match(r"no drop in speed was looked for in these results \(\S+-anchor-android .*\): regression_watch\.py ran past 600 s; the next post", told[0]),
       f"owed post: the results are out and nobody looked for a drop: said once, and not posted again ({[len(p) for p, _ in unseen]}; {told})")
    def lines_of(nb):
        path = Path(nb.base, "logs", "dashboard-job", "autopilot-ledger.tsv")
        return [dict(zip(path.read_text().split("\n")[0].split("\t"), ln.split("\t"))) for ln in path.read_text().splitlines()[1:]] if path.exists() else []

    def gone_behind(nb, dirs):
        commits(nb, dirs)
        killed()
    for name, first in (("down", gone_behind), ("timed-out", commits)):     # with the job, and the post alone
        nb = bench(name)
        posts = [fire(nb, first)[0]]
        early = len(lines_of(nb))
        posts += [fire(nb, commits, **done)[0] for _ in range(2)]
        lines = lines_of(nb)
        ok([len(p) for p in posts] == [1, 0, 0] and early == (name == "timed-out") and len(lines) == 1 and len(lines[0]["bench_commit"]) == 40
           and lines[0]["dirs"].split()[0].endswith("-anchor-android") and dashboard_post.not_looked(lines[0]).startswith("error: this post was ended behind its commit"),
           f"owed post: killed behind its commit ({name}): the post's ledger gets the line once, so that the next post looks into it ({lines})")
    args, note = argparse.Namespace(dry_run=False), lambda nb: json.loads(Path(nb.base, "nb-post.json").read_text())
    nb = bench("measures-first")
    fire(nb, gone_behind)
    new = "results/raw/2099-01-02-dashboard-v1-nb-android"
    os.makedirs(os.path.join(nb.base, new))
    with nb.on(night, sitting_posts=lambda args, code, dirs: [(list(dirs), [])]):
        dj.owe_post("nb", args, dj.EXIT_OK, [new])
        dj.take_owed("nb", nb.dev, args, [new])
    lines = lines_of(nb)
    ok(len(lines) == 1 and lines[0]["dirs"].split()[0].endswith("-anchor-android") and dashboard_post.not_looked(lines[0]) and [o["dirs"] for o in note(nb)] == [[new]],
       f"owed post: the same when the next firing notes a sitting of its own first ({lines}; {note(nb)})")
    nb = bench("not-sent")
    fire(nb, gone_behind)
    with nb.on(night), mock.patch.object(dj, "owed_posts", lambda key: note(nb)):        # origin's main does not have the commit
        dj.own_up("nb")
    ok(not lines_of(nb), f"owed post: a commit that is not on main yet is owed still, and the next try looks for its drops itself ({lines_of(nb)})")
    nb = bench("no-room")
    fire(nb, gone_behind)
    with nb.on(night), mock.patch.object(dashboard_post, "write_ledger", side_effect=OSError(28, "No space left on device")):
        dj.take_owed("nb", nb.dev, args)
        warned = nb.said.getvalue()
    ok(not lines_of(nb) and "its line was not written ([Errno 28]" in warned, f"owed post: a ledger that cannot be written costs a log line, not the firing ({warned[-200:]})")

    def out_answered(nb, dirs):
        """Its own check ends with an error; an older sitting goes out behind it in the same post, and the check of that one works."""
        out_unseen(nb, dirs)
        with open(os.path.join(nb.base, "logs", "dashboard-job", "autopilot-ledger.tsv"), "a") as fh:
            fh.write(f"{time.strftime('%F %T')}\tolder-android\tabd\tred: no drop; earlier posts, red: no drop\n")
    answered = fire(bench("answered"), out_answered)
    ok(len(answered[0]) == 1 and not [r for v, r in answered[1] if v == "NOTHING"], f"owed post: looked into by a later check of the same post: nothing is said ({answered[1]})")
    ok([len(posts) for posts, _ in tries] == [1, 1, 1, 0, 0] and len(said) == 1 and tries[2][1]
       and re.match(r"NOT PUBLIC after 3 posts, a person runs: python3 scripts/dashboard_post.py results/raw/\S+-anchor-android results/", said[0]),
       f"owed post: after three posts without a commit it is a person's, said once with the command ({[len(p) for p, _ in tries]}; {said})")
    nb = bench("held")

    def held(nb, dirs):
        for d in dirs:
            Path(nb.base, d, "REVIEW.md").write_text("what a person does")
    with_review = fire(nb, held)[0], fire(nb, commits, **done)[0]
    nb = bench("by-hand")
    with mock.patch.object(dj, "NO_POST", True):
        by_hand = [len(fire(nb, lambda nb, dirs: None)[0])]
    by_hand += [len(fire(nb, commits, **done)[0])]
    ok(with_review == ([whole], []) and by_hand == [1, 0],
       f"owed post: a held sitting and one measured with --no-post are a person's already ({with_review}; {by_hand})")
    nb = bench("no-note")
    real = os.replace

    def full(src, dst, **k):
        if str(dst).endswith("-post.json"):
            raise OSError(28, "No space left on device")
        return real(src, dst, **k)
    with mock.patch.object(os, "replace", full):
        posts, said = fire(nb, commits)
    ok(posts == [whole] and said and {v for v, _ in said} == {"OK"},
       f"owed post: a note that cannot be written (a full disk) costs neither the sitting nor its post ({posts}; {said})")
    nb = bench("at-work")
    fire(nb, killed)
    lock = os.path.join(nb.base, ".post.lock.nb")
    dj._unlock(".post.lock.nb") if ".post.lock.nb" in dj._LOCKS else None
    other = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time\nf = open(sys.argv[1], 'a+')\nfcntl.flock(f, fcntl.LOCK_EX)\n"
                              "print('held', flush=True)\ntime.sleep(300)", lock], stdout=subprocess.PIPE, text=True)
    other.stdout.readline()
    beside = fire(nb, commits, **done)[0]
    other.kill()
    other.wait()
    after = fire(nb, commits, **done)[0]
    dj._unlock(".post.lock.nb")
    # --- a Mac's sitting and a lab unit's owe their post as a phone's does
    nb = bench("others")
    here = argparse.Namespace(dry_run=False, post_page_out=None, no_page_commit=False, started_at=night)
    units, kept = {"mac": {"platform": "mac"}, "lab": {"platform": "ddp", "display": "Lab", "ddp_id": "u-1"}}, {}
    waits = []
    for key, dev in units.items():
        rel, posts = f"results/raw/2099-01-01-dashboard-v1-{key}-x", []
        os.makedirs(os.path.join(nb.base, rel))
        Path(nb.base, rel, "SESSION.json").write_text("{}")

        def sent(code, dirs, dry, extra=(), gives_up=lambda: not posts, *, on_start):
            """A post that gives up behind another one leaves no commit. The next goes through."""
            on_start()
            if not gives_up():
                commits(nb, dirs)
            posts.append(list(dirs))
        made = (dj.EXIT_OK, "ok", rel, [rel])
        gates = []
        with nb.on(night, post_sitting=sent, sitting_of=lambda *a: made, ddp_sitting=lambda *a: made,
                   phone_gate_env=lambda dev, *a, _real=dj.phone_gate_env, **k: gates.append(_real(dev, *a, **k)) or {},
                   quiet_tools_dir=lambda: nb.base):
            Path(nb.base, "quiet_wait.py").touch()
            if key == "lab":
                dj.ddp_slot({"devices": units}, key, dev, here)
            else:
                code, _, _, dirs = dj.attempt({"devices": units}, key, dev, 1, here)
                noted = [o["dirs"] for o in dj.owed_posts(key)]
                dj.leave_post(key, dev, here, code, dirs)
            for _ in range(2):
                dj.take_owed(key, dev, here)
                dj.after_phone()
            dj._unlock(f".post.lock.{key}")
        kept[key], waits = (len(posts), dj.owed_posts(key)), waits + [bool(g.get(dj.WAIT_TOOL)) for g in gates]
    ok(len(waits) >= 2 and all(waits), f"owed post: a Mac's and a lab unit's too wait for this host's timing ({waits})")
    ok(noted == [["results/raw/2099-01-01-dashboard-v1-mac-x"]] and kept == {"mac": (2, []), "lab": (2, [])},
       f"owed post: a Mac's sitting and a lab unit's whose post gave up behind another one are posted by the next firing, once "
       f"({noted}; {kept})")
    # --- a sitting of a Mac ends only behind its own post
    nb = bench("post-lock")
    nb.schedule["devices"]["desk"] = units["mac"]
    path = Path(nb.base, "schedule.json")
    path.write_text(json.dumps(nb.schedule))
    rel = "results/raw/desk-mac"
    os.makedirs(os.path.join(nb.base, rel))
    Path(nb.base, rel, "SESSION.json").write_text("{}")
    waits, posts = [], []

    def wait(top, seconds, take=dashboard_post.take_lock):
        waits.append(seconds)
        return take(top, seconds / 60000)

    def blocked(code, dirs, dry, extra=(), *, on_start):
        on_start()
        return dashboard_post.main([*extra, *(os.path.join(nb.base, d) for d in dirs)])

    def retry(code, dirs, dry, extra=(), *, on_start):
        on_start()
        posts.append(list(dirs))
        commits(nb, dirs)

    argv = ["dashboard_job.py", "desk", "--once", "--no-retake", "--schedule", str(path)]
    lock, _ = dashboard_post.take_lock(nb.base, 0)
    with lock, mock.patch.object(dashboard_post, "take_lock", wait), mock.patch.object(sys, "argv", argv), \
            nb.on(night, post_sitting=blocked, sitting_of=lambda *a: (dj.EXIT_OK, "ok", rel, [rel])):
        code = dj.main()
        owed = dj.owed_posts("desk")
        busy = lines_of(nb)
        dj.leave_post("nb", nb.dev, here, dj.EXIT_OK, [rel])
        dj.after_phone()
    dj._unlock(".post.lock.desk")
    ok(waits[:1] == [120] and code == dj.EXIT_OK and owed == [{"dirs": [rel], "extra": [], "tries": 1}]
       and len(busy) == 1 and busy[0]["note"].startswith("busy: another post holds logs/dashboard-job/.post.lock"),
       f"owed post: the Mac stops waiting after 120 seconds and keeps its exit code and its note ({waits[:1]}; {code}; {owed}; {busy})")
    ok(waits[1:] == [1800], f"owed post: a phone still waits up to 1800 seconds ({waits[1:]})")
    with mock.patch.object(sys, "argv", argv), nb.on(night, post_sitting=retry, sitting_of=lambda *a: (dj.EXIT_OK, "done", None, [])):
        dj.main()
        first = list(posts)
        dj.main()
    dj._unlock(".post.lock.desk")
    ok(first == posts == [[rel]], f"owed post: the next Mac firing posts the sitting once ({posts})")

    # --- a sitting of one command is posted once: what is owed is taken up beside it, not it again
    nb = bench("main")
    path, posts = os.path.join(nb.base, "schedule.json"), []
    Path(path).write_text(json.dumps(nb.schedule))
    with nb.on(night, post_sitting=lambda code, dirs, dry, extra=(), **kw: posts.append(len(dirs)) or (len(posts) == 1 and commits(nb, dirs)),
               morning_check_missed=lambda: None, hold_acquire=lambda schedule, dev, line=None: nb.join(schedule, dev, None, 0, "")), \
            mock.patch.object(sys, "argv", ["dashboard_job.py", "nb", "--once", "--no-retake", "--schedule", path]):
        code = dj.main()
        held = ".post.lock.nb" in dj._LOCKS
    for name in (".post.lock.nb", ".job.lock.nb"):
        dj._unlock(name)
    ok(code == dj.EXIT_OK and posts == [3] and held,
       f"owed post: a sitting by hand is posted once, and no other firing takes its note while it runs ({code}; {posts}; {held})")

    # --- the shared firing goes on after a sitting that was cut (to the next phone, or once more): its whole part is posted
    cut, now = {}, {"DEVICE": (dj.EXIT_DEVICE, "device"), "ABORTED": (dj.EXIT_ABORTED, "aborted")}
    for name, how in now.items():
        nb = bench("shared-" + name.lower())
        path, posts = os.path.join(nb.base, "schedule.json"), []
        Path(path).write_text(json.dumps(nb.schedule))

        def sitting(tag, **tail):
            dirs = [f"results/raw/{tag}-nb-{p}-android" for p in ("anchor", "a", "b")]
            for d, s in zip(dirs, ({}, {}, tail)):
                os.makedirs(os.path.join(nb.base, d))
                Path(nb.base, d, "SESSION.json").write_text(json.dumps({"admitted": True, "verdict": "COMPLETED", "runner_exit": 0, **s}))
            return dirs
        first, again = sitting("first", verdict="DEVICE", device_lost=["x"], runner_exit=1), sitting("again")
        made = [(*how, first[-1], first), (dj.EXIT_OK, "ok", again[-1], again)]
        there, gone = [("nb", nb.dev, [{"key": "nb", "state": "candidate", "detail": "x"}])], (
            None, None, [{"key": "nb", "state": "not-ready", "detail": "gone"}])
        with nb.on(night, post_sitting=lambda code, dirs, dry, extra=(), **kw: posts.append(
                [re.sub(r"results/raw/|-nb|-android$", "", d) for d in dirs]) or commits(nb, dirs),
                   sitting_of=mock.Mock(side_effect=made), resolve_device=mock.Mock(side_effect=[*there, gone]),
                   own_firings=lambda *a, **k: {}, queue_sittings=lambda *a, **k: None, _try_lock=lambda n: None,
                   morning_check_missed=lambda: None, log_report=lambda *a: None), \
                mock.patch.object(time, "sleep", lambda s: None), \
                mock.patch.object(sys, "argv", ["dashboard_job.py", "auto" if name == "DEVICE" else "nb", "--no-ddp", "--no-retake",
                                                "--schedule", path]):
            try:
                code = dj.main()
            except Exception as e:  # noqa: BLE001 — the case reads it
                code = repr(e)
        dj._AFTER.clear()
        cut[name] = code, sorted(posts)
    ok(cut == {"DEVICE": (dj.EXIT_DEVICE, [["first-anchor", "first-a"]]),
               "ABORTED": (dj.EXIT_OK, [["again-anchor", "again-a", "again-b"], ["first-anchor", "first-a"]])},
       f"owed post: the shared firing passes over a phone, or makes an aborted sitting once more: the whole part goes, once ({cut})")

    # --- a host that goes off between a post's commit and its push
    ways = {}
    for name, on in (("push on", True), ("push off", False)):
        nb = bench("push-" + name[5:])
        switch = os.path.join(nb.base, "switch.json")
        with open(switch, "w") as fh:
            json.dump({"push_bench": on}, fh)

        def pushes(nb, dirs):
            subprocess.run(["git", "-C", nb.base, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)

        def off(nb, dirs):
            commits(nb, dirs)
            raise KeyboardInterrupt
        ways[name] = [fire(nb, post, SWITCH=switch, **patches)[0] for post, patches in ((off, {}), (pushes, done), (pushes, done))]
    ok(ways == {"push on": [[whole], [whole], []], "push off": [[whole], [], []]},
       f"owed post: one that ended between its commit and its push is made again until origin/main has the sitting; where nothing is pushed the "
       f"commit is enough ({ways})")
    ways = {}
    for name, first in (("cut before its push", off), ("cut before its commit", killed)):
        nb = bench("note-" + name[11:])
        switch = os.path.join(nb.base, "switch.json")
        with open(switch, "w") as fh:
            json.dump({"push_bench": True}, fh)
        one = fire(nb, first, SWITCH=switch)[0]
        note = next(p for p in glob.glob(os.path.join(nb.base, "results", "raw", "*-a-android")) if os.path.isdir(p)) + "/REVIEW.md"
        with open(note, "w") as fh:
            fh.write("these numbers wait for me\n")
        two = fire(nb, pushes, SWITCH=switch, **done)[0]
        os.unlink(note)
        ways[name] = [one, two, fire(nb, pushes, SWITCH=switch, **done)[0]]
    ok(ways == {n: [[whole], [], [whole]] for n in ways} and len(ways) == 2,
       f"owed post: a note of a person in one of its folders keeps the whole post back, also one whose commit is made, until the note is gone ({ways})")

    # --- a part that came home whole is posted, whatever became of the part after it
    faults = {"killed": None, "gone": {"not_run": [dj.not_run.entry("r", "r", "no-number", "")], "runner_exit": 1}, "limit": {"verdict": "TIMEOUT", "runner_exit": 124},
              "refused": {"admitted": False}, "launch": {"lost": "llama.cpp m/b1 short-chat rc=1"}}
    seen = {}
    for name, fault in faults.items():
        nb = bench("part-" + name)

        def second():
            if fault is None:
                raise KeyboardInterrupt     # the process ends in the second part
            if "lost" in fault:             # one launch of it failed, and the runner went on to its end
                told = glob.glob(os.path.join(nb.base, "results", "raw", "*-b-android"))[0]
                os.makedirs(os.path.join(told, "app-path-android"))
                with open(os.path.join(told, "app-path-android", "FAILURES.txt"), "w") as fh:
                    fh.write(fault["lost"] + "\n")
            return fault.get("runner_exit", 0)
        nb.runs, nb.missing = {"b": second}, {nb.b: ["r"]} if name == "gone" else {}
        patches = {"admit": lambda schedule, dev, rel, platform, sitting=(): (
            name != "refused" or "-b-" not in rel, "thermal", {"anchors": []})}
        posts = fire(nb, commits, **patches)[0]
        nb.runs = {}
        seen[name] = posts, fire(nb, commits, **done)[0], fire(nb, commits, **done)[0]
        with nb.on(night):
            dirs = [f"results/raw/{d}" for d in sorted(os.listdir(os.path.join(nb.base, "results", "raw")))]
            seen[name] += ([(len(lot), extra) for lot, extra in dj.sitting_posts(here, dj.EXIT_OK, dirs)],)
    ok(seen["killed"][:3] == ([], [["anchor", "a"]], []),
       f"owed post: a sitting killed in its second part: the next firing posts the first one, once ({seen['killed'][:3]})")
    ok(seen["gone"] == ([["anchor", "a", "x"], ["b"]], [], [], [(3, ["--allow-subset"]), (1, [])]),
       f"owed post: a part that came home short is posted by itself, behind the whole ones ({seen['gone']})")
    ok(seen["launch"] == seen["gone"],
       f"owed post: so is a part that lost a launch, though its runner came to its end ({seen['launch']})")
    ok(all(seen[n][0] and seen[n][0][0][:2] == ["anchor", "a"] and not any("b" in names for posts in seen[n][:3] for names in posts)
           for n in ("limit", "refused")),
       f"owed post: beside a part that ran into its limit or was refused, the whole one is posted and that one is not "
       f"({seen['limit'][:3]}; {seen['refused'][:3]})")
    nb = bench("rerun-short")
    again = os.path.join(os.path.dirname(nb.a), "rerun-2099-01-05-nb.cells")
    shutil.copy(nb.a, again)
    nb.records[again] = (2, 1)      # of two rows one came home; a rerun run has no list of those that did not
    got = fire(nb, commits, week_reruns=lambda *a: {again: ["r"]})[0]
    ok(got == [["anchor", "a", "b", "x"], ["rerun"]], f"owed post: a rerun run that came home short again does not hold the lists beside it ({got})")
    counts = {}
    for name, more in {"every row": {"cells_with_records": 3}, "one without a word": {}, "one with a reason": {"not_run": [dj.not_run.entry("r", "r", "no-tool", "x")]},
                       "one, and a reason for another": {"not_run": [dict(dj.not_run.entry("r", "r", "gate-deferred", "x"), recorded=True)]},
                       "no count": {"cells_expected": None}}.items():
        with mock.patch.object(dj, "read_session_json", lambda rel, s={"admitted": True, "cells_expected": 3, "cells_with_records": 2, **more}: s):
            counts[name] = dj.came_whole("results/raw/none")
    ok(counts == {"every row": True, "one without a word": False, "one with a reason": True, "one, and a reason for another": False, "no count": True},
       f"whole: a part is whole when the check would count its rows so ({counts})")
    three = {"devices": {"p1": {}, "p2": {}, "mac": {}}}
    asked = [dj.owing_phones(three, *x) for x in (("p1", None), (None, {"p1": {"loaded": True}, "p2": {"loaded": False}}), (None, None))]
    ok(asked == [["p1"], ["p2", "mac"], []],
       f"owed post: the shared firing takes up what a phone without a loaded firing of its own owes, whichever it chose ({asked})")
    ok((beside, after) == ([], [whole]), f"owed post: while the firing that owes it is still at it no other one posts it ({beside}; {after})")


def short_list_cases(tmp, dj):
    """A list that came home short (the phone went away, or was full) is not over: its missing rows are due again at a later
    firing of the week, once."""
    print("--- a list that came home short: its missing rows are due again, once")
    D, readers = datetime.datetime, {n: getattr(dj, n) for n in ("load_session_cells", "load_session_gate")}
    nb = NightBench(tmp, dj, "short")
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    rows = [ln.strip() for ln in open(nb.a)]
    with open(nb.whole, "w") as fh:
        fh.write(f"{rows[0]} anchor=1\n{rows[1]}\n" + open(nb.b).read())
    raw = os.path.join(nb.base, "results", "raw")

    def week():
        """The summary's rows of what lies in results/raw: one a payload folder, at the end of its session."""
        out = []
        for f in glob.glob(os.path.join(raw, "*", "SESSION.json")):
            with open(f) as fh:
                s = json.load(fh)
            if s["phase"] == "payload":
                ended = time.mktime(time.strptime(ended_at[os.path.basename(os.path.dirname(f))], "%Y-%m-%d %H:%M"))
                out.append({"campaign": os.path.relpath(os.path.dirname(f), nb.base), "platform": "android", "device": "NB",
                            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ended))})
        return out
    ended_at, taken = {}, []

    def run(cells, platform, camp, *a, **k):
        """nb.run, which also notes the rows of a rerun run and when the folder's session ended."""
        if "rerun-" in cells:
            with open(os.path.join(nb.base, cells)) as fh:
                taken.append([ln.strip() for ln in fh if ln.startswith("android")])
        ended_at[os.path.basename(dj.campaign_rel(camp, platform))] = f"{nb.clock.at:%Y-%m-%d %H:%M}"
        return nb.run(cells, platform, camp, *a, **k)

    def choose(*a, **k):
        """resolve_device over what the week still lacks."""
        sessions = dj.device_sessions({"devices": {"nb": nb.dev}}, week(), {})["nb"]
        done = dj.week_state(nb.schedule, nb.dev, sessions, readers["load_session_cells"](),
                             dj.week_start(nb.clock.at.astimezone()), readers["load_session_gate"]())[0]
        return (None, None, [{"key": "nb", "state": "done", "detail": "x"}]) if done else (
            "nb", nb.dev, [{"key": "nb", "state": "candidate", "detail": "x"}])

    def fire(now):
        """One firing over what the ones before it left on the disk -> (the runs made, its ledger's words)."""
        with mock.patch.object(shutil, "rmtree", lambda *a, **k: None):
            code, made, said = nb.fire(now, run_matrix=run, load_rows=lambda path=None: week(), resolve_device=choose,
                                       **readers)
        return [m for m in made if m != "anchors"], said
    # --- a list that its limit ended: its rows come after the lists that had no sitting this week
    nb.missing, nb.runs = {nb.a: rows[1:]}, {"a": lambda: setattr(nb.clock, "at", D(2098, 12, 29, 7, 40)) or 124}
    cut_night, _ = fire(D(2098, 12, 29, 2))
    nb.missing, nb.runs = {}, {}
    night_after, _ = fire(D(2098, 12, 30, 2))
    ok(cut_night == ["a"] and night_after == ["b", "x", "rerun-once"] and taken == [[f"{rows[0]} anchor=1", rows[1]]],
       f"short list: the rows of a list that was ended in the middle run after the lists that had no sitting this week ({cut_night}; "
       f"{night_after}; {taken})")
    taken.clear()
    for d in os.listdir(raw):
        os.rename(os.path.join(raw, d), os.path.join(nb.base, f"order-{d}"))
    monday = D(2099, 1, 5)
    nb.missing = {nb.a: rows[1:]}
    first, said = fire(monday.replace(hour=2))
    second, _ = fire(monday.replace(hour=5, minute=30))
    third, _ = fire(monday.replace(day=6, hour=2))
    ok(first == ["a", "b", "x"] and second == ["rerun-once"] and third == [] and taken == [[f"{rows[0]} anchor=1", rows[1]]]
       and any("rows without all their runs, due again this week: a (1 of 1)" in w for w in said),
       f"short list: the next firing takes its missing rows alone, not the firing that lost them, and no third one "
       f"({first}; {second} {taken}; {third}; {said})")
    nb.missing = {}
    # --- a phone that goes away in the night and comes back
    asked, waits = [], []

    def there(*gone):
        """resolve_device of a phone that is away at these questions (counted from 0)."""
        def ask(*a, **k):
            asked.append(len(asked))
            if asked[-1] in over:
                return None, None, [{"key": "nb", "state": "waiting", "detail": "too late: the night is over"}]
            return (None, None, [{"key": "nb", "state": "not-ready", "detail": "not visible to adb"}]) if asked[-1] in gone else choose(*a, **k)
        return ask
    clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
    clock.sleep = waits.append
    away = {}
    for day, (name, gone) in enumerate({"comes back": (1, 2), "stays away": range(1, 99), "away until the end": (1,), "never there": range(99)}.items(), 13):
        asked.clear(), waits.clear()
        over = range(2, 99) if name == "away until the end" else ()     # its answers once the night is over: whether the phone is there is not asked
        nb.missing = {}
        for d in os.listdir(raw):
            os.rename(os.path.join(raw, d), os.path.join(nb.base, f"{day}-{d}"))
        with mock.patch.object(shutil, "rmtree", lambda *a, **k: None):
            code, made, _ = nb.fire(monday.replace(day=day, hour=2), run_matrix=run, load_rows=lambda path=None: week(),
                                    resolve_device=there(*gone), time=clock, **readers)
        away[name] = code, [m for m in made if m != "anchors"], [r["verdict"] for r in nb.ledger], waits[:]
    hour = nb.schedule["retry"]["busy_poll_minutes"] * 60
    ok(away == {"comes back": (0, ["a", "b", "x"], ["OK"], [hour] * 2), "stays away": (5, ["a", "b", "x"], ["OK", "DEVICE"], [hour] * 2),
                "away until the end": (5, ["a", "b", "x"], ["OK", "DEVICE"], [hour]),
                "never there": (5, [], ["DEVICE"], [])},
       f"short list: a phone that went away after a sitting is asked for again after the busy poll, within the busy window; one that was never "
       f"there ends the firing; one that is away until the night is over has its line too ({away})")
    again, _ = fire(monday.replace(day=12, hour=2))
    ok(again == ["a", "b", "x"], f"short list: the next week begins with the whole plan ({again})")

    # --- the one function that says what is due again
    t = [monday.astimezone() + datetime.timedelta(hours=h) for h in (3, 6, 27)]
    dev, names = {"split": []}, {"c1": "a.cells", "c2": "a.cells", "c3": "rerun-x.cells"}
    due = lambda sessions, gate: dj.week_rerun(sessions, names, monday.astimezone(), gate, dev=dev)  # noqa: E731
    lost = {"c1": {"missing": ["r1", "r2"], "deferred": ["r3"]}}
    got = {"after it": due([(t[0], "c1")], lost), "whole list again": due([(t[1], "c2"), (t[0], "c1")], lost),
           "again short": due([(t[1], "c2"), (t[0], "c1")], {**lost, "c2": {"missing": ["r1"]}}),
           "taken": due([(t[2], "c3"), (t[0], "c1")], {**lost, "c3": {"carries": ["r3", "r1", "r2"]}}),
           "last week": due([(t[0] - datetime.timedelta(days=1), "c1")], lost)}
    ok(got == {"after it": ["r3", "r1", "r2"], "whole list again": ["r3"], "again short": ["r3"], "taken": [], "last week": []},
       f"short list: a row without a number is tried twice in a week, by the rerun run or by its whole list; one the gate "
       f"deferred stays until it is taken ({got})")
    once = {}
    for name, gate in {"both": lost, "again once": {"c1": {"missing": ["r1"]}}, "until": {"c1": {"deferred": ["r3"]}},
                       "then deferred": {**lost, "c3": {"carries": ["r1", "r2"], "deferred": ["r1"]}}}.items():
        once[name] = []
        dj.week_rerun([(t[2], "c3"), (t[0], "c1")], names, monday.astimezone(), gate, dev=dev, once=once[name])
    with nb.on(monday):
        files = dj.week_reruns(nb.schedule, "nb", nb.dev, {"rerun": ["r3", "r1", "r2"], "rerun_once": once["both"]}, "2099-01-05")
        plan = dj.payload_plan(nb.schedule, nb.dev, argparse.Namespace(cells=None, part_entry=None, week_left=None, rerun_files=files), {})
    order = [(p.tag, files.get(p.cells)) for p in plan]
    ok(once == {"both": ["r1", "r2"], "again once": ["r1"], "until": [], "then deferred": []}
       and order == [("rerun", ["r3"]), ("set", None), ("x", None), ("rerun-once", ["r1", "r2"])],
       f"short list: the rows the gate deferred go before the week's lists, those that are due once more behind them ({once}; {order})")

    # --- which rows came home without a number, and which have a reason known beforehand
    path = os.path.join(nb.base, "short.cells")
    row = {m: f"android litert-lm m/{m} short-chat backend=cpu file={m}.litertlm" for m in
           ("anchor", "number", "nothing", "empty", "skipped", "deferred", "tool", "pair", "whole", "few", "once", "long", "built")}
    row["anchor"] += " anchor=1"
    row["once"] += " runs=1"
    row["long"] += " runs=2 context-tokens=4096"     # each launch of it writes two records
    new = " beside=v9.9.9 engine-build=v9.9.9-cpu"
    row.update({"pair, newer": row["pair"] + new, "whole, newer": row["whole"] + new, "number, newer": row["number"] + new})
    row["elsewhere"] = "android litert-lm m/elsewhere short-chat backend=cpu file=e.litertlm exclude-on=nb:no-memory"
    row["out"] = "android litert-lm m/out short-chat backend=cpu file=o.litertlm exclude=too-big"
    with open(path, "w") as fh:
        fh.write("# a list\n" + "\n".join(f"{r}   # a remark" for r in row.values()) + "\n")
    rel = "results/raw/2099-01-05-dashboard-v1-nb-s-android"
    os.makedirs(os.path.join(nb.base, rel, "app-path-android"))
    with open(os.path.join(nb.base, rel, "app-path-android", "SKIPPED.txt"), "w") as fh:
        fh.write("CELL_SKIP litert-lm m/skipped short-chat reason=no-such-entry\n"
                 "CELL_SKIP litert-lm m/deferred short-chat reason=named-twice\n"
                 "CELL_LEFT_OUT litert-lm-cpu m/pair short-chat beside=v9.9.9 cause=hung limit=600 launches=0 build=v9.9.9-cpu\n"
                 "CELL_LEFT_OUT litert-lm-cpu m/whole short-chat beside=v9.9.9 cause=crashed exit=139 launches=1 build=v9.9.9-cpu\n")
    with open(os.path.join(nb.base, rel, "app-path-android", "GATE_DEFERRED.txt"), "w") as fh:
        fh.write(f"GATE_DEFERRED litert-lm-cpu m/deferred short-chat verdict=COLLAPSE 30 ~9 min would end 08:01:00, past the "
                 f"deadline 07:58:00; 3 records quarantined, not re-run: row={row['deferred']}\n"
                 f"GATE_DEFERRED litert-lm-cpu m/tool short-chat verdict=NO_TOOL engines/x/bin is not on the phone, not run: "
                 f"row={row['tool']}\n")
    beside = "litert-lm-cpu_m_whole_short-chat__beside" + "v9.9.9_1.json"
    have = [{"campaign": rel, "device": "NB", "runtime": "litert-lm-cpu", "model_id": f"m/{m}", "task": "short-chat",
             "decode_tps": tps, "prefill_tps": "", "source": src}
            for m, tps, src in (("anchor", "9", ""), *[("number", "12.5", "")] * 6, ("empty", "", ""), *[("whole", "9.5", "")] * 6,
                                ("whole", "", beside), *[("few", "7.5", "")] * 5, ("few", "", ""), *[("once", "3", "")] * 2, *[("long", "6", "")] * 3)]
    # a launch that built the engine's cache is made once more, so its two records replace no lost launch
    have += [dict(have[0], model_id="m/built", counted_pass="2", first_ever=str(i < 2)) for i in range(6)]
    with mock.patch.object(dj, "ROOT", nb.base), mock.patch.object(dj, "sitting_rows", lambda dirs, **_: have):
        lacks = dj.rows_not_run(rel, path, "android", "NB", "nb", open_rows=True)
        plain = dj.rows_not_run(rel, path, "android", "NB", "nb")
        counted = dj.cells_with_records(rel, path, "android", "NB", "nb")
    said = {"not_run": lacks}
    name = {text: m for m, text in row.items()}
    ok([(name[d["row"]], d["why"], bool(d.get("recorded"))) for d in lacks] == [
           ("nothing", "no-number", False), ("empty", "no-number", True),
           ("deferred", "gate-deferred", False), ("tool", "no-tool", False), ("pair", "no-number", False),
           ("few", "few-runs", True), ("long", "few-runs", True), ("built", "few-runs", True),
           ("pair, newer", "release-left-out", False), ("whole, newer", "release-left-out", True), ("number, newer", "no-number", False)]
       and [d["why"] for d in plain] == ["gate-deferred", "no-tool", "release-left-out", "release-left-out"] and counted == (16, 9)
       and [d["said"] for d in lacks if d["why"] == "few-runs"] == ["5 of 6 runs with a number", "3 of 4 runs with a number", "4 of 6 runs with a number"],
       f"rows that did not run: one list, each row once with its reason, also one that two files name; a pinned row whose newer release was left out is not "
       f"taken for that one; a row that lost a run has too few of them, the anchor row never ({[(name[d['row']], d['why']) for d in lacks]}; {counted})")
    ok([name[r] for r in dj.not_run.due(said, dj.not_run.ONCE)] == ["nothing", "empty", "pair", "few", "long", "built"]
       and [name[r] for r in dj.not_run.due(said)] == ["deferred", "tool"]
       and [name[d["row"]] for d in dj.not_run.excused(said)] == ["deferred", "tool", "pair, newer"],
       "rows that did not run: which are due again until a session has them, which once more, and which the check excuses; a "
       "newer release's row is never due alone, and one with a record is not counted twice")
    r = {"row": "R", "cell": "C", "names": ("a", "a-cpu"), "model": "m", "task": "t", "beside": None, "regime": None, "anchor": False,
         "number": False, "recorded": False, "runs": (0, 3)}
    gate = dj.not_run.gate_lines([f"GATE_DEFERRED C verdict={v} text: row=R" for v in ("SPREAD", "NO_TOOL", "SPREAD")])
    two = dj.not_run.made([r], gate, {}, {}, True), dj.not_run.made([r], gate[:1], {}, {"a m": "not there"}, True)
    ok([[(d["why"], d["again"]) for d in got] for got in two] == [[("no-tool", "week")], [("no-model", "week")]],
       f"rows that did not run: a row with two reasons is one row, with the first of the table, and due when one says so ({two})")
    # --- a row whose model file is not on this host: named by the runner with the row itself, on a phone and on the Mac
    lists = {"android": ("android", "nf-android", True), "mac": ("mac", "nf-mac", False)}
    got = {}
    for platform, (word, folder, open_rows) in lists.items():
        lines = [f"{word}  llama.cpp m/{m} short-chat backend={b} file={m}.gguf{more}" for m, b, more in (
            ("here", "gpu", ""), ("gone", "cpu", ""), ("gone", "gpu", ""), ("here", "gpu", " beside=v9.9.9"), ("open", "gpu", ""))]
        if platform == "mac":
            lines.pop(3)        # the Mac's runner measures no such line of this engine
        rel = f"results/raw/{folder}"
        os.makedirs(os.path.join(nb.base, rel))
        with open(os.path.join(nb.base, "nf.cells"), "w") as fh:
            fh.write("\n".join(lines) + "\n")
        with open(os.path.join(nb.base, rel, "SKIPPED.txt"), "w") as fh:
            fh.write("CELL_SKIP llama.cpp m/else short-chat reason=x\n" + "".join(
                f"CELL_NO_FILE {ln if platform == 'android' else ' '.join(ln.split())} | {ln.split()[2]} {ln.split('file=')[1].split()[0]} (cut short: 1 of 5 GB)\n"
                for ln in lines[1:-1]))
        have = [{"campaign": rel, "device": "NB", "runtime": "llama.cpp-gpu", "model_id": "m/here", "task": "short-chat", "decode_tps": "9.5",
                 "source": ""}] * 6
        with mock.patch.object(dj, "ROOT", nb.base), mock.patch.object(dj, "sitting_rows", lambda dirs, **_: have):
            rows = dj.rows_not_run(rel, "nf.cells", platform, "NB", "nb", open_rows=open_rows)
            os.unlink(os.path.join(nb.base, rel, "SKIPPED.txt"))
            none = dj.rows_not_run(rel, "nf.cells", platform, "NB", "nb")
        got[platform] = ([(lines.index(d["row"]), d["why"], d["again"]) for d in rows], len(dj.not_run.excused({"not_run": rows})), none)
        said = rows[0]["said"]
    ok(got == {"android": ([(1, "no-file", "week"), (2, "no-file", "week"), (3, "no-file", "no"), (4, "no-number", "once")], 3, []),
               "mac": ([(1, "no-file", "no"), (2, "no-file", "no")], 2, [])} and said == "m/gone gone.gguf (cut short: 1 of 5 GB)",
       f"rows that did not run: one whose model file is not on this host has a reason of its own, on a phone it is due until a session has it, "
       f"on the Mac with the next week's list ({got}; {said})")
    # --- a list that was cut before the gate had asked for its re-runs: the runner judges a row after the last round of all
    rows = {m: f"android llama.cpp m/{m} short-chat file={m}.gguf" for m in ("even", "torn", "again", "two")}
    rel, stem = "results/raw/2099-01-05-dashboard-v1-nb-c-android", "llama.cpp_m_{}_short-chat_2099-01-05T0{}-00-00.000000_run1.json"
    folder = os.path.join(nb.base, rel, "app-path-android")
    os.makedirs(folder)
    with open(os.path.join(nb.base, "cut.cells"), "w") as fh:
        fh.write("\n".join(rows.values()) + "\n")
    have = []
    for m, speeds in {"even": (18.0, 18.2, 18.1), "torn": (18.0, 5.0, 18.1), "again": (18.0, 5.0, 18.1), "two": (18.0, 5.0)}.items():
        for i, (tps, n) in enumerate((tps, n) for tps in speeds for n in (1, 2)):    # two passes a launch, the second one counts
            with open(os.path.join(folder, stem.format(m, i + 1)), "w") as fh:
                json.dump({"metrics": {"decodeTokensPerSecond": tps if n == 2 else 18.0, "coldRun": n == 1, "firstEver": False,
                                       "initialThermalState": "nominal"},
                           "runtime": "llama.cpp", "conditions": {"countedPass": 2, "iterationIndex": n}}, fh)
            have.append({"campaign": rel, "device": "NB", "runtime": "llama.cpp", "model_id": f"m/{m}", "task": "short-chat", "decode_tps": str(tps),
                         "source": ""})
    with open(os.path.join(folder, "session_provenance.txt"), "w") as fh:
        fh.write(f"gate retry {dj.phone_campaign().cell_id(dj.load_cells(os.path.join(nb.base, 'cut.cells'))[2])} verdict=COLLAPSE 28 (block re-run, not interleaved)\n")
    with mock.patch.object(dj, "ROOT", nb.base), mock.patch.object(dj, "sitting_rows", lambda dirs, **_: have):
        got = {ended: dj.rows_not_run(rel, "cut.cells", "android", "NB", "nb", None, True, ended=ended) for ended in (False, True)}
        with open(os.path.join(folder, "session_provenance.txt"), "a") as fh:
            fh.write("session start BENCH_TWO_PASS=0\n")
        ok(not dj.rows_not_run(rel, "cut.cells", "android", "NB", "nb", None, True),
           "a stored single-pass session needs three records even when the runner now makes six")
    names = {text: m for m, text in rows.items()}
    ok({e: [(names[d["row"]], d["why"], d["again"]) for d in g] for e, g in got.items()}
       == {False: [("torn", "gate-deferred", "week"), ("two", "few-runs", "once")], True: [("two", "few-runs", "once")]}
       and got[False][0]["recorded"] and got[False][0]["said"].endswith("the list ended before its re-run") and not dj.not_run.excused({"not_run": got[False]}),
       f"rows that did not run: in a list that was cut, a row with all its runs whose gate re-run was still to come is due as a deferred one; one that had\n"
       f"its re-run is not, nor any row of a list that came to its end ({got})")
    twins = [f"android litert-lm m/x short-chat backend={b} file=x.litertlm" for b in ("cpu", "gpu")]
    got = {why: [dj.not_run.entry(t, "litert-lm m/x short-chat", why, "said") for t in twins] for why in dj.not_run.REASONS}
    before = {"rows_out": [{"cell": "litert-lm m/x short-chat", "why": "not there"}] * 2}
    ok(all(dj.not_run.of({"not_run": 2 * two}) == two for two in got.values()) and dj.not_run.due({"not_run": got["gate-deferred"]}) == twins
       and len(dj.not_run.excused({"not_run": got["no-tool"]})) == len(dj.not_run.excused(before)) == 2,
       "rows that did not run: a model's CPU and GPU row have one name and are two rows, in a session from before the list too")
    old = {"gate_deferred": [{"cell": "c", "verdict": "SPREAD", "row": row["deferred"]}], "rows_missing": [row["nothing"]],
           "rows_out": [{"cell": "x", "why": "not there"}]}
    ok(dj.not_run.due({"rows_out": [{"row": twins[0], "cell": "x", "why": "its file is not here", "file": "x.litertlm"}]}) == twins[:1]
       and [d["why"] for d in dj.not_run.of(old)] == ["gate-deferred", "no-model", "no-number"]
       and dj.not_run.due(old) == [row["deferred"]] and dj.not_run.due(old, dj.not_run.ONCE) == [row["nothing"]]
       and dj.not_run.of({}) == [], "rows that did not run: a session from before the list is read as before")


def cut_cases(tmp, dj):
    """A sitting that ended before its SESSION.json (a crash, a restart) counts for nothing; a run by hand, which has none
    either, counts for the whole plan as before."""
    print("--- a sitting that was cut counts for nothing")
    base = os.path.join(tmp, "cut-cases")
    raw = os.path.join(base, "results", "raw")
    now = datetime.datetime(2099, 1, 7, 2).astimezone()
    phone = {"platform": "android", "identifier": "P", "split": [], "extra_cells": [{"cells": "a.cells"}, {"cells": "b.cells"}]}
    unit = {"platform": "ddp", "identifier": "U", "ddp_id": "u-1", "interval_days": 7}
    schedule = {"cells": "whole.cells", "devices": {"p": phone, "p-lab": unit}}

    def folder(name, session=None, **files):
        os.makedirs(os.path.join(raw, name))
        for f, text in {**files, **({"SESSION.json": session} if session is not None else {})}.items():
            os.makedirs(os.path.dirname(os.path.join(raw, name, f)), exist_ok=True)
            Path(raw, name, f).write_text(text if isinstance(text, str) else json.dumps(text))
        ident = "U" if "p-lab" in name else "P"
        return {"campaign": f"results/raw/{name}", "platform": "android", "device": ident, "timestamp": f"{name[:10]}T03:00:00Z"}

    def week(*rows):
        """What is left of the phone's week, and whether the lab unit is due."""
        sessions = dj.device_sessions(schedule, rows, {})
        left = dj.plan_left(schedule, phone, sessions["p"], dj.load_session_cells(), dj.week_start(now))
        return left["extras"], dj.ddp_due("p-lab", unit, now, sessions["p-lab"], True, dj.ddp_tried("p-lab", dj.ddp_window(unit, now)[1]))
    with mock.patch.object(dj, "ROOT", base), mock.patch.object(dj, "LOG_DIR", base):
        os.makedirs(raw)
        folder("2099-01-06-dashboard-v1-p-anchor-android", {"phase": "anchor"})
        made = folder("2099-01-06-dashboard-v1-p-a-android", {"phase": "payload", "cells": "a.cells"})
        cut = folder("2099-01-06-dashboard-v1-p-b-android")
        after_cut = week(made, cut)[0]
        Path(raw, "2099-01-06-dashboard-v1-p-b-android", "SESSION.json").write_text('{"phase": "payl')
        half_written = week(made, cut)[0]
        words = dj.cuts_untold("p", phone, dj.week_start(now))
        Path(base, "ledger.tsv").write_text(f"x\tx\tp\tc\tOK\tok{words}\t0\t1\t1\n")
        told = dj.cuts_untold("p", phone, dj.week_start(now))
        by_hand = week(made, folder("2099-01-05-dashboard-v1-p-first-pass-android"))[0]
        ok(after_cut == half_written == ["b.cells"] and by_hand == [],
           f"cut sitting: its list is still due, also with a SESSION.json that breaks off; a run by hand covers the plan "
           f"({after_cut}; {half_written}; {by_hand})")
        ok(words == "; the sitting of 2099-01-06 was cut: its lists run again" and told == "",
           f"cut sitting: the next ledger line of the phone says it, once ({words!r}, then {told!r})")
        lab = folder("2099-01-06-dashboard-v1-p-lab-u-1-android")
        unpaid = week(lab)[1]
        Path(raw, "2099-01-06-dashboard-v1-p-lab-u-1-android", "ddp").mkdir()
        for f in ("operation-create-1.json", "session-1.json"):
            request = Path(raw, "2099-01-06-dashboard-v1-p-lab-u-1-android", "ddp", f)
            request.write_text(json.dumps({"name": "x/s-1", "sessionReport": {}}))
            os.utime(request, (datetime.datetime(2099, 1, 6, 5).timestamp(),) * 2)     # the made-up day: the job reads when it was asked for
        paid = week(lab)[1]
        ok(unpaid[0] is True and paid[0] is False and "a person looks before" in paid[1],
           f"cut sitting: a lab unit's is not done with it; one that ran cloud sessions waits for a person ({unpaid}; {paid})")
        # a lab run whose results the post held back: the summary has no row of it, its folder has, and it was paid
        held, unit = "2099-01-06-dashboard-v1-p-lab-u-1-android", dict(unit, identifier="U (DDP u-1)")
        shutil.rmtree(os.path.join(raw, held))
        folder(held, {"started": "2099-01-06 05:00:00", "admitted": True, "verdict": "COMPLETED", "ddp": {"sessions": ["s-1"]}},
               **{"app-path-android/r1.json": {
                   "id": "r1", "runtime": "litert-lm-gpu", "engineVersion": "v1", "task": "short-chat", "timestamp": "2099-01-06T05:30:00Z",
                   "model": {"id": "m/A"}, "device": {"systemName": "Android", "modelIdentifier": "U", "ddp": {"deviceId": "u-1"}},
                   "metrics": {"decodeTokensPerSecond": 50, "promptTokensPerSecond": 500}}})
        summary = Path(base, "device-runs.csv")
        summary.write_text(",".join(dj.build_summary.DEVICE_FIELDS) + "\n")
        with mock.patch.object(dj, "SUMMARY_CSV", str(summary)):
            sessions = dj.device_sessions({"devices": {"p-lab": unit}}, dj.load_rows(), {})["p-lab"]
        nights = [dj.ddp_due("p-lab", unit, datetime.datetime(2099, 1, day, 2).astimezone(), sessions, True, None) for day in (7, 8, 13, 14)]
        ok([due for due, _ in nights] == [False, False, False, True] and nights[0][1].startswith("done: admitted"),
           f"a lab run whose results the post held back was paid: it is this week's, and no night of its days starts another ({nights})")


def night_cases(tmp, dj):
    """§13 beyond the line: measured lengths from older logs, the free-space floor during a part, the no-send window
    (the job's checks and the runner's guard), the rotation keeping what tonight needs, the night list, the send limit
    (the proxy and its shared budget), one part per sitting, the own firing's loop, the evening step and its plists."""
    print("--- the night (§13): lengths, floor, no-send window, send limit, parts, evening step")
    D = datetime.datetime
    base = os.path.join(tmp, "night")
    os.makedirs(base)
    quiet = contextlib.redirect_stdout(io.StringIO())

    # --- measured lengths beyond the newest 16 logs (hold_eta.history want)
    hdir = os.path.join(base, "logs")
    os.makedirs(hdir)
    shutil.copy(os.path.join(HOLD_ETA_DATA, "2026-11-02-s26-job-log.txt"), os.path.join(hdir, "2026-11-02-s26.log"))
    keys = sorted(dj.hold_eta.history(hdir, "s26")["rounds"])
    for d in range(16):
        open(os.path.join(hdir, f"2026-12-{d + 1:02d}-s26.log"), "w").close()
    near = dj.hold_eta.history(hdir, "s26")
    deep = dj.hold_eta.history(hdir, "s26", want=set(keys) | {"matrix|no/such.cells"})
    ok(keys and not near["rounds"] and sorted(deep["rounds"]) == keys and not deep["launches"],
       f"lengths: a part last measured past the newest 16 logs keeps its measured length when the plan wants it "
       f"(its rounds and length only; {len(keys)} runs)")
    st1, st0 = (dj.hold_eta.Stage("matrix", keys[0].split("|", 1)[1], "a", expected=60.0) for _ in range(2))
    s = dj.hold_eta.Sitting([st1], deep, send={keys[0]: 600.0})
    s0 = dj.hold_eta.Sitting([st0], deep)
    ok(abs(s.start_length(s.stages[0]) - s0.start_length(s0.stages[0]) - 600.0) < 1e-6
       and s0.start_length(s0.stages[0]) >= deep["rounds"][keys[0]][0],
       "lengths: a slow send counts toward the start length; the measured rounds are its floor")

    # --- the no-send window
    def at(h, m):
        return D(2026, 12, 23, h, m)
    with mock.patch.object(dj, "NO_SEND", ("02:00", "07:00")):
        w = [dj.no_send_until(at(1, 59)), dj.no_send_until(at(2, 0)), dj.no_send_until(at(6, 59)),
             dj.no_send_until(at(7, 0))]
    with mock.patch.object(dj, "NO_SEND", ("22:00", "03:00")):
        w2 = [dj.no_send_until(at(23, 0)), dj.no_send_until(at(2, 0)), dj.no_send_until(at(12, 0))]
    ok(w == [None, at(7, 0), at(7, 0), None] and w2 == [at(3, 0) + datetime.timedelta(days=1), at(3, 0), None]
       and dj.check_no_send(None) is None and dj.check_no_send({"from": "02:00", "to": "07:00"}) == ("02:00", "07:00"),
       "no-send: the window 02:00-07:00 (and one past midnight) as the job reads it")
    try:
        dj.check_no_send({"from": "2:00", "to": "07:00"})
        bad = "accepted"
    except ValueError:
        bad = "refused"
    ok(bad == "refused", "no-send: a malformed window is a schedule error")
    with mock.patch.object(dj, "NO_SEND", ("02:00", "07:00")):
        ns = [dj.no_send_start(D(2026, 12, 22, 21, 0)), dj.no_send_start(at(3, 0))]
    with mock.patch.object(dj, "NO_SEND", None):
        ns.append(dj.no_send_start(at(3, 0)))
    ok(ns == [at(2, 0), at(2, 0) + datetime.timedelta(days=1), None], f"no-send: the window's next start ({ns})")
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import run_cell as rc
    now = D.now()
    inside = f"{(now - datetime.timedelta(hours=1)):%H:%M}-{(now + datetime.timedelta(hours=1)):%H:%M}"
    outside = f"{(now + datetime.timedelta(hours=1)):%H:%M}-{(now + datetime.timedelta(hours=2)):%H:%M}"
    blob = os.path.join(base, "m.litertlm")
    with open(blob, "wb") as fh:
        fh.write(b"model")
    pushed = []

    def fake_adb(argv, serial, timeout=None, retries=3, until=None):
        pushed.append(argv[0])
        return "x"

    def push(window):
        pushed.clear()
        with mock.patch.dict(os.environ, {"BENCH_NO_SEND_WINDOW": window}), \
                mock.patch.object(rc, "STRICT_SMOKE", False), mock.patch.object(rc, "adb", side_effect=fake_adb), \
                mock.patch.object(rc, "device_file_state", side_effect=[(None, None), (("5", "1"), None)]), \
                mock.patch.object(rc, "device_sha256", return_value="sha"), \
                mock.patch.object(rc, "host_stage", return_value=contextlib.nullcontext()):
            try:
                rc.push_verified(blob, "/data/local/tmp/llmbench/models/m.litertlm", "S", want_sha="sha")
                return "pushed" if "push" in pushed else "?"
            except SystemExit as e:
                return str(e)
    p_in = push(inside)
    in_pushed = "push" in pushed
    p_out = push(outside)
    ok(p_in.startswith(f"no-send window {inside}: m.litertlm") and not in_pushed and p_out == "pushed",
       f"no-send: the runner sends no model copy while the window is open, and does outside it ({p_in[:60]})")

    # --- the night list
    with mock.patch.object(dj, "LOG_DIR", base):
        dj.save_sent_ahead("p8", {"night": "2026-12-22", "key": "p8", "sent": [{"cells": "b.cells", "bases": ["B"]}]})
        n1 = dj.sent_ahead("p8", now=at(2, 0))
        n2 = dj.sent_ahead("p8", now=at(5, 30))
        n3 = dj.sent_ahead("p8", now=at(21, 0))
        os.unlink(dj.sent_ahead_path("p8"))
    ok(n1 == {"b.cells": {"B"}} and n2 == n1 and n3 == {} and dj.night_of(D(2026, 12, 22, 20, 30)) == "2026-12-22"
       and dj.night_of(at(5, 30)) == "2026-12-22",
       "night list: what the evening sent is read by both firings of that night, not by the next evening")
    ew = {"from": "20:30", "until": "01:50"}
    ok(dj.evening_window(ew, D(2026, 12, 22, 20, 29)) is None
       and dj.evening_window(ew, D(2026, 12, 22, 20, 30)) == at(1, 50)
       and dj.evening_window(ew, at(1, 49)) == at(1, 50) and dj.evening_window(ew, at(1, 50)) is None,
       "evening: the window 20:30-01:50")

    # --- the send limit: a proxy in front of the PC's adb server, one budget shared through a file
    import socket
    import threading
    import adb_throttle
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    got = {}

    def sink():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return

            def take(c=c):
                data = b""
                while True:
                    b = c.recv(65536)
                    if not b:
                        break
                    data += b
                got[len(got)] = data
                c.sendall(hashlib.sha256(data).hexdigest().encode() + b"x" * 2_000_000)
                c.close()
            threading.Thread(target=take, daemon=True).start()
    accepting = threading.Thread(target=sink, daemon=True)
    accepting.start()
    target = f"tcp:127.0.0.1:{srv.getsockname()[1]}"
    bucket = os.path.join(base, "bucket")
    p1 = adb_throttle.Proxy(target, adb_throttle.Bucket(bucket, 1e6))
    p2 = adb_throttle.Proxy(target, adb_throttle.Bucket(bucket, 1e6))

    def send(proxy, n, out):
        host, port = adb_throttle.parse_socket(proxy.socket)
        c = socket.create_connection((host, port))
        payload = os.urandom(n)
        t0 = time.time()
        c.sendall(payload)
        c.shutdown(socket.SHUT_WR)
        back = b""
        while True:
            b = c.recv(65536)
            if not b:
                break
            back += b
        out.append((time.time() - t0, back[:64] == hashlib.sha256(payload).hexdigest().encode(), len(back)))
    one = []
    send(p1, 3_000_000, one)
    both = []
    ts = [threading.Thread(target=send, args=(p, 2_000_000, both)) for p in (p1, p2)]
    t0 = time.time()
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    both_s = time.time() - t0
    adb_throttle.end_listener(srv, accepting)
    ok(one and 1.8 <= one[0][0] < 30 and one[0][1] and one[0][2] == 64 + 2_000_000,
       f"send limit: 3 MB at 1 MB/s through the proxy takes about 2 s (1 s of burst), arrives whole, and the way back "
       f"is not held ({one[0][0] if one else None:.1f} s)")
    ok(len(both) == 2 and all(b[1] for b in both) and 2.8 <= both_s < 40,
       f"send limit: two phones' proxies share one budget: 4 MB together at 1 MB/s take about 3 s ({both_s:.1f} s)")
    with mock.patch.object(dj, "SEND_LIMIT", {"mb_per_s": 8, "phones": ["pixel8a", "pixel11pro"]}), \
            mock.patch.object(dj, "android_push_need_gb", return_value=(8.0, [])):
        secs = dj.send_seconds("pixel8a", {"platform": "android", "serial": "S"}, [("matrix", "a.cells", "a"),
                                                                                    ("profile", "a.cells", "p")])
        none = dj.send_seconds("s26", {"platform": "android", "serial": "S"}, [("matrix", "a.cells", "a")])
    ok(secs == {"matrix|a.cells": 2000.0} and none == {},
       "send limit: a phone's send counts at its share (8 MB/s over two phones: 8 GB = 2000 s); a phone outside "
       "the limit counts none")
    with mock.patch.object(dj, "SEND_LIMIT", {"mb_per_s": 8, "phones": ["pixel8a", "pixel11pro"]}), \
            mock.patch.object(dj, "PC_ADB_SOCKET", target), mock.patch.object(dj, "_LOCAL_ADB_SOCKET", target), \
            mock.patch.object(dj, "_adb_devices", lambda s: {"S": "device"}), mock.patch.object(dj, "_PC_PROXY", {}), \
            mock.patch.object(dj, "LOG_DIR", base), mock.patch.dict(os.environ, {"ADB_SERVER_SOCKET": target}), quiet:
        socks = []
        for key in ("pixel8a", "s26"):
            dj.use_adb_server("S", key)
            socks.append(os.environ["ADB_SERVER_SOCKET"])
        proxies = [p.socket for p in dj._PC_PROXY.values()]
    ok(proxies == socks[:1] and socks[0] != target and socks[1] == target,
       f"send limit: a phone it names goes through the proxy also when this process was started with the PC's socket; "
       f"another phone does not ({socks}; {target})")
    bad = []
    for lim in ({"mb_per_s": "8", "phones": []}, {"mb_per_s": 8, "phones": "pixel8a"}, [8]):
        try:
            dj.check_send_limit(lim)
        except ValueError:
            bad.append(1)
    ok(len(bad) == 3 and dj.check_send_limit({"mb_per_s": 0, "phones": ["x"]}) is None
       and dj.check_send_limit(None) is None, "send limit: malformed is a schedule error; 0 or null is off")
    real = json.load(open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")))
    ok(dj.check_send_limit(real.get("pc_send_limit")) == {"mb_per_s": 8, "phones": ["pixel8a", "pixel11pro"]}
       and dj.check_no_send(real.get("no_send_window")) == ("02:00", "07:00")
       and {k: real["devices"][k].get("free_floor_gib") for k in ("s26", "pixel11pro", "pixel8a")}
       == {"s26": 60, "pixel11pro": 30, "pixel8a": 15},
       "schedule: 8 MB/s for both throttled devices, no sends 02:00-07:00, floors 60 / 30 / 15 GiB")

    # --- one part per sitting (a dry run: the phone goes back after one part when the schedule says always)
    root = os.path.join(base, "parts")
    os.makedirs(root)
    rows = {"anchor.cells": "android litert-lm base-id short-chat backend=cpu file=base.litertlm anchor=1\n",
            "a.cells": "android litert-lm base-id short-chat backend=cpu file=base.litertlm anchor=1\n",
            "b.cells": "android litert-lm base-id short-chat backend=gpu file=base.litertlm anchor=1\n"}
    for n, text in rows.items():
        with open(os.path.join(root, n), "w") as fh:
            fh.write(text)
    pdev = {"platform": "android", "display": "Parts", "identifier": "PT", "serial": "PT", "expected_hours": 2,
            "split": [{"cells": os.path.join(root, "a.cells"), "min_free_gb": 1},
                      {"cells": os.path.join(root, "b.cells"), "min_free_gb": 1}], "storage_gb_full": 10}
    psched = {"cells": os.path.join(root, "a.cells"), "anchors": os.path.join(root, "anchor.cells"),
              "devices": {"pt": pdev}}

    def parts_run(yield_):
        args = argparse.Namespace(suffix=None, dry_run=True, cells=None, part=None, one_part=True,
                                  skip_tonight=set())
        buf = io.StringIO()
        with mock.patch.dict(dj.PREFLIGHT, {"android": lambda d, dry, files: {"free_gb": 100}}), \
                mock.patch.object(dj, "sitting_left", return_value=None), \
                mock.patch.object(dj, "sh", return_value=(0, "")), \
                mock.patch.object(dj, "android_free_gb", return_value=100.0), \
                mock.patch.object(dj, "NO_SEND", None), mock.patch.object(dj, "SEND_LIMIT", None), \
                contextlib.redirect_stdout(buf):
            code, reason, _, _ = dj.attempt(dict(psched, own_firing_part_yield=yield_), "pt", pdev, 1, args)
        out = buf.getvalue()
        return code, reason, len([ln for ln in out.splitlines() if "bench matrix " in ln]), out
    c1, r1_, m1, o1 = parts_run("always")
    c2, r2_, m2, o2 = parts_run("waiting")
    ok(c1 == dj.EXIT_OK and m1 == 2 and "the phone goes back to its line" in o1 and "b at the firing's next turn" in r1_
       and c2 == dj.EXIT_OK and m2 == 3 and "no keeper waits in the phone's line; b follows at once" in o2,
       f"parts: after a part the phone goes back to its line (always), or the next part follows under the same "
       f"anchor phase while no keeper waits ({m1}, {m2} runs)")

    # --- the own firing's loop: a sitting per part, each in the line; no room left ends it with a ledger line
    calls, ledger_rows = [], []
    seq = [(dj.EXIT_OK, "ok; one part per sitting: b at the firing's next turn in the phone's line", "c1", ["d1"]),
           dj.NoRoom("line: no room left: release_by 08:00 less the anchor phase ~20m and b ~2h: waited 1h (02:00-03:00)"
                     " behind the holder lane-x (pid 7, since 01:50); left the line")]

    def fake_attempt(schedule, key, dev, n, args):
        calls.append((args.line, args.one_part))
        r = seq[len(calls) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    fargs = argparse.Namespace(only="pt", cells=None, no_retake=True, dry_run=False, post_page_out=None,
                               no_page_commit=False)
    with mock.patch.object(dj, "resolve_device", return_value=("pt", pdev, [{"state": "pending", "detail": "x"}])), \
            mock.patch.object(dj, "choose_lock"), mock.patch.object(dj, "choose_unlock"), \
            mock.patch.object(dj, "device_lock", return_value=None), mock.patch.object(dj, "_unlock"), \
            mock.patch.object(dj, "log_report"), mock.patch.object(dj, "open_log"), \
            mock.patch.object(dj, "attempt", side_effect=fake_attempt), \
            mock.patch.object(dj, "ledger", side_effect=ledger_rows.append), \
            mock.patch.object(dj, "post_sitting"), mock.patch.object(dj, "phone_gate_env", return_value={}), quiet:
        code = dj.own_firing(dict(psched, retry={"busy_poll_minutes": 0}), fargs)
    ok(code == dj.EXIT_BUSY and calls == [(True, True), (True, True)] and len(ledger_rows) == 2
       and ledger_rows[1]["verdict"] == "BUSY" and "behind the holder lane-x" in ledger_rows[1]["reason"],
       f"own firing: one sitting per part, each joining the line; no room left ends the firing with a ledger line "
       f"naming what it waited behind ({code}, {calls})")

    # --- a dry run of an own firing reads a live holder as what it would wait behind, not as busy
    sleeper = subprocess.Popen(["sleep", "30"])
    try:
        hp = os.path.join(base, ".device_hold.preview")
        with open(hp, "w") as fh:
            json.dump({"pid": sleeper.pid, "script": "lane-x", "device": "x", "started": "x"}, fh)
        pv = {"platform": "android", "hold": hp}
        outs = {}
        for preview in (False, True):
            buf = io.StringIO()
            with mock.patch.object(dj, "LINE_PREVIEW", preview), mock.patch.object(dj, "line_waiting", return_value=""), \
                    contextlib.redirect_stdout(buf):
                try:
                    dj.check_holds(pv, True)
                    outs[preview] = "passed: " + buf.getvalue()
                except dj.Busy as e:
                    outs[preview] = f"busy: {e}"
    finally:
        sleeper.kill()
        sleeper.wait()
    ok(outs[False].startswith("busy: device held by pid") and outs[True].startswith("passed: ")
       and "the own firing would wait for it in the phone's line [dry-run]" in outs[True],
       "dry run: an own firing's preview reads a live holder as what it would wait behind; any other dry run: busy")

    # --- the evening step's plists
    import dashboard_plists as dp
    tmpl = open(dp.TEMPLATE, encoding="utf-8").read()
    rendered = dp.render(real, tmpl, "/x/edge llm", "/Users/u")
    ev = {k: plistlib.loads(v.encode()) for k, v in rendered.items() if k.endswith(".evening")}
    ok(sorted(ev) == [f"com.edge-llm-bench.dashboard-v1.{k}.evening" for k in ("iphone18pro", "pixel11pro", "pixel8a", "s26")]
       and all("--evening-send" in p["ProgramArguments"][2] and p["StartCalendarInterval"] == [{"Hour": 20,
                                                                                                "Minute": 30}]
               for p in ev.values()),
       f"plists: an evening step per phone with an own firing at 20:30 ({sorted(ev)})")


def take_weeks_cases(tmp, dj):
    """A firing from bench, with a stand-in importer that never reads a bucket."""
    repo = Path(tmp, "bench checkout")
    scripts, logs = repo / "scripts", repo / "logs" / "dashboard-job"
    scripts.mkdir(parents=True)
    (repo / "bench").symlink_to(Path(ROOT, "bench"))
    (repo / "android").symlink_to(Path(ROOT, "android"))
    (scripts / "dashboard_job.py").symlink_to(Path(ROOT, "scripts", "dashboard_job.py"))
    (scripts / "cloud_week_import.py").write_text(r"""
import json
import sys
import time
from pathlib import Path

assert sys.argv[1] == "--new" and len(sys.argv) == 3
settings = json.loads(Path(sys.argv[2]).read_text())
with open("imports", "a") as out:
    out.write("started\n")
print(settings["words"], file=sys.stderr, flush=True)
while settings.get("wait") and not Path("finish").exists():
    time.sleep(0.01)
sys.exit(settings["code"])
""")
    (repo / "ops").mkdir()
    paths = repo / "ops" / "local-paths.json"
    settings = repo / "weekly settings.json"
    timing, imports, finish = (repo / name for name in ("timing", "imports", "finish"))
    cmd = [sys.executable, "./bench", "dashboard-job", "auto", "--take-weeks"]
    env = dict(os.environ, HOME=str(repo), PYTHONPATH=os.path.join(ROOT, "scripts"))
    env.pop("BENCH_MAC_TIMING_LOCK", None)

    def rows():
        return [line.split("\t") for line in (logs / "ledger.tsv").read_text().splitlines()[1:]]

    def run(*extra):
        return subprocess.run(cmd + list(extra), cwd=repo, env=env, capture_output=True, text=True, timeout=30)

    def row(code, verdict, words):
        return rows()[-1][2:7] == ["cloud-week", "", verdict, words, str(code)]

    paths.write_text("{}")
    result = run()
    ok(result.returncode == 0 and not (logs / "ledger.tsv").exists() and not imports.exists(),
       f"without cloud week settings the firing makes no import or ledger line ({result.returncode}; {result.stderr.strip()})")
    result = run("--only", "p1")
    ok(result.returncode == 2 and "--take-weeks: with auto alone" in result.stderr and not imports.exists(),
       "the import is a firing of its own")
    paths.write_text(json.dumps({"cloud_week_settings": "~/weekly settings.json", "mac_timing_lock": str(timing)}))
    for code, verdict, words in [
            (0, "OK", "cloud-week import: nothing new"),
            (0, "OK", "cloud-week import: 2026-03-01-cloud-week-p1-android: taken"),
            (4, "OK", "cloud-week import: taken, the check for drops failed"),
            (3, "HOLD", "cloud-week import: not taken: post held"),
            (1, "REFUSED", "cloud-week import: not taken: archive incomplete"),
            (2, "CONFIG", "cloud-week import: cannot list the archives")]:
        settings.write_text(json.dumps({"code": code, "words": words}))
        before = len(rows()) if (logs / "ledger.tsv").exists() else 0
        result = run()
        ok(result.returncode == code and len(rows()) == before + 1 and row(code, verdict, words),
           f"import exit {code} leaves one ledger line ({verdict}\t{words})")
    settings.write_text(json.dumps({"code": 0, "words": "x" * 410 + "\n words\tfrom the import"}))
    result = run()
    ok(result.returncode == 0 and row(0, "OK", "…" + "x" * 377 + " words from the import"),
       "the import's words fit in one ledger field of at most 400 characters")
    settings.unlink()
    expected = f"cannot read the settings file {settings}"
    before = len(imports.read_text().splitlines())
    ok(run().returncode == 2 and row(2, "CONFIG", expected) and len(imports.read_text().splitlines()) == before,
       f"a missing settings file leaves CONFIG without starting the importer ({expected})")
    settings.mkdir()
    ok(run().returncode == 2 and row(2, "CONFIG", expected) and len(imports.read_text().splitlines()) == before,
       "a directory cannot be read as the settings file")
    settings.rmdir()

    settings.write_text(json.dumps({"code": 0, "words": "cloud-week import: checking archives", "wait": True}))
    with mock.patch("builtins.open", side_effect=PermissionError), mock.patch.object(dj, "import_cloud_weeks") as importer:
        code, verdict, words = dj.cloud_week_result(str(settings))
        ok((code, verdict, words) == (2, "CONFIG", expected) and not importer.called,
           "a settings file that cannot be opened leaves CONFIG before the import")
    with mock.patch.multiple(dj, ROOT=str(repo), LOCAL_PATHS=str(paths), LOG_DIR=str(logs), CLOUD_WEEK_TIMEOUT_S=3):
        with mock.patch.dict(os.environ, {"HOME": str(repo), "BENCH_MAC_TIMING_LOCK": ""}):
            code = dj.take_weeks()
    words = "cloud-week import: checking archives"
    ok(code == 6 and row(6, "TIMEOUT", words), f"a cut import keeps the words it printed (TIMEOUT\t{words})")
    signal_group = os.killpg

    def already_ended(group, number):
        signal_group(group, number)
        raise PermissionError(1, "Operation not permitted")
    with mock.patch.multiple(dj, ROOT=str(repo), LOCAL_PATHS=str(paths), LOG_DIR=str(logs), CLOUD_WEEK_TIMEOUT_S=3):
        with mock.patch.dict(os.environ, {"HOME": str(repo), "BENCH_MAC_TIMING_LOCK": ""}), mock.patch.object(os, "killpg", already_ended):
            code = dj.take_weeks()
    ok(code == 6 and row(6, "TIMEOUT", words), "so does one whose processes had all ended when it was cut (macOS answers EPERM)")

    imports.unlink()
    timing.write_text("a timing run is on\n")
    lock = logs / ".job.lock.cloud-week"
    lock.unlink()
    with subprocess.Popen(cmd, cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as first:
        try:
            end = time.monotonic() + 10
            while time.monotonic() < end and not lock.exists() and first.poll() is None:
                time.sleep(0.01)
            before = len(rows())
            second = run()
            ok(second.returncode == 3 and len(rows()) == before + 1 and rows()[-1][4] == "BUSY",
               "a second start leaves one BUSY line while the first has the lock")
            ok(first.poll() is None and not imports.exists(), "the first start waits for the timing run before calling the importer")
            timing.unlink()
            finish.touch()
            ok(first.wait(timeout=10) == 0 and len(rows()) == before + 2 and row(0, "OK", words)
               and imports.read_text() == "started\n",
               "after the timing run, exactly one import starts and leaves its line")
        finally:
            if first.poll() is None:
                first.terminate()


def cloud_week_plist_cases(tmp, dj):
    """The daily import is listed with the other firings when its settings are named."""
    import dashboard_plists as dp
    schedule = json.loads(Path(dj.SCHEDULE).read_text())
    template = Path(dp.TEMPLATE).read_text()
    repo = Path(tmp, "bench")
    paths = repo / "ops" / "local-paths.json"
    paths.parent.mkdir(parents=True)
    label = "com.edge-llm-bench.dashboard-v1.cloud-week"
    baseline = dp.render(schedule, template, str(repo), tmp)
    paths.write_text('{"cloud_week_at": "12:05"}')
    ok(label not in baseline and dp.render(schedule, template, str(repo), tmp) == baseline,
       "without the settings key each plist is the same byte for byte")
    paths.write_text('{"cloud_week_settings": "~/weekly.json"}')
    plists = dp.render(schedule, template, str(repo), tmp)
    plist = plistlib.loads(plists[label].encode()) if label in plists else {}
    ok(plist.get("StartCalendarInterval") == [{"Hour": 8, "Minute": 10}] and
       plist["ProgramArguments"][2].endswith("./bench dashboard-job auto --take-weeks") and
       {key: value for key, value in plists.items() if key != label} == baseline,
       "the new plist calls the import every day at 08:10 and keeps the other plists")
    paths.write_text('{"cloud_week_settings": "~/weekly.json", "cloud_week_at": "09:25"}')
    result = subprocess.run([sys.executable, dp.__file__, "--repo", str(repo), "--out", str(repo / "plists")],
                            capture_output=True, text=True)
    path = repo / "plists" / f"{label}.plist"
    ok(result.returncode == 0 and f"{label}: ./bench dashboard-job auto --take-weeks at 09:25" in result.stdout
       and plistlib.loads(path.read_bytes())["StartCalendarInterval"] == [{"Hour": 9, "Minute": 25}],
       "the listing and the written plist use the chosen daily time")


def public_files_case(tmp, dj):
    """Behind an evening step, once a day: which files behind the numbers can be fetched where. On a copy of the table, and without holding anything up."""
    print("--- the evening step asks once a day where the model files can be fetched")
    base = os.path.join(tmp, "public-files")
    table, copy, lock = (os.path.join(base, *x) for x in (("models", "public-files.tsv"), ("logs", "public-files.tsv"), ("timing",)))
    for d in ("scripts", "models", "logs"):
        os.makedirs(os.path.join(base, d))
    script, said = os.path.join(base, "scripts", "public_files.py"), []

    def write(path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def asked(limit=60):
        said.clear()
        with mock.patch.multiple(dj, ROOT=base, LOG_DIR=os.path.join(base, "logs"), log=said.append, timing_run_file=lambda: lock):
            dj.ask_public_files(limit)
        return " | ".join(said)
    one, two = "a\tf\tr\t1\tday\t1\t-\n", "b\tg\tr\t2\tday\t3\town/x\n"       # as in the table: sha256, file, repository, ..., the names of a record in the seventh

    def finds(then="return 0", line=two):
        """The script: writes a line for what the table has none for, and then ..."""
        write(script, f"import time\nTABLE = 'none'\ndef main(argv):\n    assert argv == ['--refresh']\n    text = open(TABLE).read()\n    asked = 'own/x' not in text and '\\nb\\t' not in text\n    assert text.count('own/x') < 2, 'own/x stands in two lines'\n"
                      f"    if asked:\n        with open(TABLE, 'a') as fh:\n            fh.write({line!r})\n    print('in', TABLE.split('/')[-1] + ';', 'asked about', int(asked))\n    {then}\n")

    def logs():
        return sorted(os.listdir(os.path.join(base, "logs")))
    ok(asked() == "" and not logs(), "a checkout without the script: nothing")
    finds()
    ok(asked().startswith("WARN") and not logs(), "no table: a line in the log")
    write(table, one)
    write(lock, f"a sitting pid {os.getpid()}\n")
    ok("timing run" in asked() and not logs(), "a timing run uses this computer: the next step asks")
    write(lock, "")
    finds("raise OSError('the network is away')", line="")
    got = asked()
    ok(got == "WARN where the model files can be fetched was not asked to the end (OSError: the network is away); the next evening step asks again" and asked() == got, f"it fails: a line in the log, and the next step asks again ({got})")
    finds("time.sleep(300)", line="b\tg")
    t0 = time.monotonic()
    got = asked(2)
    ok("no answer in 2 s" in got and "wait" not in got and time.monotonic() - t0 < 60 and open(copy).read() == one, f"it hangs in the middle of a line: cut, the copy stays as it was, and the evening goes on ({got})")
    finds("time.sleep(300)")
    got = asked(2)
    ok("no answer in 2 s" in got and "1 new line waits" in got and open(copy).read() == one + two, f"it hangs behind a whole line: that one stays ({got})")
    finds()
    got = asked()
    ok("fetched: in public-files.tsv; asked about 0; 1 new line waits in logs/dashboard-job/public-files.tsv" in got and open(copy).read() == one + two and open(table).read() == one and logs() == ["public-files.tsv"],
       f"the next step asks only for the rest; what is new stands beside the table, and the table in git is as it was ({got})")
    ok(asked() == "", "the other phones' steps of the same evening ask nobody")
    os.utime(copy, (time.time() - 90000,) * 2)
    write(table, one + two.replace("2", "3"))
    got = asked()
    ok(got and "wait" not in got, f"the next day git has a line for that file, whatever else it says of it: nothing waits ({got})")
    for now, there in ((one + "c\th\tq\t9\tday\t1\town/x\n", "a line for the same record, of another file"), (one + "b\tg2\tq\t9\tday\t1\t-\n", "the same file, in another repository")):
        write(table, one)
        os.remove(copy)
        waits = "1 new line waits" in asked() and open(copy).read() == one + two
        write(table, now)
        os.utime(copy, (0, 0))
        got = asked()
        ok(waits and not got.startswith("WARN") and "wait" not in got.replace("waits for", ""), f"git got {there} meanwhile: the waiting line goes, and the step goes on asking ({got})")
    finds(line="-\tw\t-\t-\tday\t3\town/x\n")
    write(table, one + "-\tw\t-\t-\tday\t3\town/y\n")
    os.remove(copy)
    got = asked()
    ok("1 new line waits" in got, f"two files without a sha256 and without a repository are two, though both have the same name ({got})")


# Every function of cases that has to run, by the alphabet and one a line, so that two changes seldom meet in one line. One that a merge has
# lost from GROUPS is still here, and the test then ends with 2.
MUST_RUN = """
cloud_week_plist_cases
take_weeks_cases
beside_count_cases
beside_hours_case
beside_night_cases
cache_marker_cases
choice_cases
comparison_sitting_cases
comparison_twice_case
cut_cases
cut_list_cases
day_cases
flat_build_cases
flat_change_cases
for_now_cases
gate_deadline_cases
gone_list_cases
hold_cases
hold_estimate_cases
host_step_cases
host_wait_cases
ios_gate_cases
iphone_evening_cases
iphone_leftover_cases
iphone_length_cases
iphone_list_cases
iphone_missing_case
iphone_model_file_cases
iphone_neural_cases
iphone_reason_cases
iphone_restore_cases
iphone_room_cases
iphone_time_cases
iphone_weeks_cases
line_cases
list_limit_cases
long_list_cases
long_night_cases
last_night_case
lost_nights_cases
missing_id_cases
native_hours_case
native_nights one_version_nights
night_cases
owed_cases
own_firing_cases
own_records_cases
part_cases
parts_cases
pause_cases
public_files_case
release_by_cases
release_order_cases
retake_cases
room_cases
schedule_hours_case
send_start_cases
short_estimates_case
short_list_cases
side_build_cases
told_cases
turns_case
turns_run_cases
unknown_flag_cases
week_cases
week_time_case
whole_weeks
window_cases
""".split()

# {name: its functions of cases}, the longest first; each group is a process of its own, and any of them can run alone
GROUPS = {
    "take-weeks": (take_weeks_cases, cloud_week_plist_cases),
    "line": (own_firing_cases, line_cases, hold_cases),
    "side-builds": (side_build_cases, flat_build_cases, flat_change_cases),
    "ios": (ios_gate_cases, missing_id_cases),
    "pause": (pause_cases, told_cases, host_step_cases, owed_cases),
    "choice": (choice_cases, hold_estimate_cases),      # the second reads the first one's cells files
    **{f"weeks-{n + 1}": (functools.partial(whole_weeks, share=n, shares=WEEK_SHARES),) for n in range(WEEK_SHARES)},
    "nights": (part_cases, gone_list_cases, week_cases, room_cases, retake_cases, window_cases, schedule_hours_case, beside_hours_case,
               night_cases, for_now_cases, native_hours_case, week_time_case, list_limit_cases, native_nights,
               turns_case, turns_run_cases),
    "parts": (beside_count_cases, parts_cases, comparison_sitting_cases, comparison_twice_case, beside_night_cases,
              cache_marker_cases, unknown_flag_cases, own_records_cases, host_wait_cases),
    "release": (release_by_cases, gate_deadline_cases),
    "send-start": (send_start_cases,),
    "long": (long_list_cases, long_night_cases, cut_list_cases),
    "short": (short_list_cases, cut_cases, lost_nights_cases),
    "iphone": (iphone_weeks_cases, iphone_evening_cases, iphone_leftover_cases, iphone_restore_cases, iphone_room_cases, iphone_reason_cases,
               iphone_missing_case, iphone_neural_cases, iphone_model_file_cases, iphone_list_cases, iphone_length_cases, iphone_time_cases),
    "order": (last_night_case, short_estimates_case, release_order_cases),
    "by-day": (day_cases, one_version_nights, public_files_case),
}

if __name__ == "__main__":
    sys.exit(main())
