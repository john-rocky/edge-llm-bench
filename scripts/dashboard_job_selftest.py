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

  python3 scripts/dashboard_job_selftest.py     # exit 0 = pass
"""
import argparse
import contextlib
import datetime
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

FAKE_ADB = '''#!/usr/bin/env python3
import json, os, shlex, sys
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
            sys.stdout.write("".join(p + "\\0" for p in files))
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
        elif cmd.startswith("ls ") and "/engines/" in cmd:
            # the side-build tools on the fake phone: the paths listed in engines.txt
            listed = os.path.join(STATE, "engines.txt")
            have = set(open(listed).read().split()) if os.path.exists(listed) else set()
            paths = [p for p in cmd[3:].split() if p.startswith("/")]
            for p in paths:
                if p in have:
                    print(p)
            return 0 if all(p in have for p in paths) else 1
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
    sys.exit(int(os.environ.get("FAKE_BENCH_RC", "0")))
'''

_fails = []


def ok(cond, msg):
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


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
    fetch = mock.Mock(return_value=str(blob))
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

    with mock.patch.dict(os.environ), mock.patch.dict(sys.modules, {"huggingface_hub": mock.Mock(hf_hub_download=fetch)}), \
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
        ok(mock.call(pair["hfRepoId"], pair["primaryFile"], revision=None, local_files_only=True) in fetch.call_args_list
           and mock.call("base-id", "base.litertlm", revision=None, local_files_only=True) in fetch.call_args_list
           and not any(call.args[0] == "org/base" for call in fetch.call_args_list),
           "entry catalog: dry-run storage resolves only the catalog entry; ordinary IDs remain literal")
        extra_stages = [stage for stage in counted if stage.cells == str(extra)]
        expected_rows = [(dj.hold_eta.launch_label("litert-lm", "cpu", pair["id"], task), runs, False)
                         for task, runs in (("short-chat", 3), ("native-benchmark-1024x256", 2))]
        ok(len(extra_stages) == 1 and extra_stages[0].rows == expected_rows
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
        fetch.reset_mock()
        code, _, output = dry_run()
        matrix = [line for line in output.splitlines() if "bench matrix " in line]
        ok(code == dj.EXIT_OK and len(matrix) == 4
           and all(f"BENCH_EXTRA_CATALOG={str(caller_catalog)!r}" in line for line in matrix)
           and mock.call("org/caller", pair["primaryFile"], revision=None, local_files_only=True) in fetch.call_args_list
           and mock.call("base-id", "base.litertlm", revision=None, local_files_only=True) in fetch.call_args_list
           and not any(call.args[0] == "org/caller-base" for call in fetch.call_args_list),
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
        now = datetime.datetime.now()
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
    onnx_dir = "onnx-community_Qwen3-0.6B-ONNX_onnxruntime"
    onnx_variant = "cpu_and_mobile/cpu-int4-kld-block-128"
    with open(extra, "a") as fh:
        fh.write("android onnxruntime-genai onnx-community/Qwen3-0.6B-ONNX short-chat "
                 f"backend=cpu file=onnxruntime/{onnx_variant}\n")
    schedule = {"anchors": anchor, "cells": whole}
    hold_path = root / "phone.hold"
    hold = ("fake-hold-cli", str(hold_path))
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
                 f"{dev_dir}/engines/v1/models/libsidebuild.so",   # not a cache: an engine's own file stays
                 f"{dev_dir}/markers/other.txt", "/data/local/tmp/other/models/old.gguf"]
    plan = {p for name in ("anchor", "whole", "half", "extra") for p in copies(name)}
    onnx_files = {f"{dev_dir}/models/{onnx_dir}/{onnx_variant}/model.onnx",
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
        ok(f"{onnx_dir}/{onnx_variant}" in dj.android_models_of(extra, dev)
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

            def acquire(*args):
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
                                    "cells_with_records": lambda *a: (1, 1), "write_session": lambda *a: None,
                                    "phone_host_step": lambda step, gate, func, *a, **kw: (
                                        (0, "") if step == "dashboard render" else func(*a, **kw))}.items():
                    stack.enter_context(mock.patch.object(dj, attr, value))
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


def main():
    tmp = tempfile.mkdtemp(prefix="dashboard-job-selftest-")
    state = os.path.join(tmp, "state")
    bin_dir = os.path.join(tmp, "bin")
    os.makedirs(state)
    os.makedirs(bin_dir)
    adb = os.path.join(bin_dir, "adb")
    with open(adb, "w") as fh:
        fh.write(FAKE_ADB.replace("__STATE__", repr(state)))
    os.chmod(adb, 0o755)
    os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")

    import dashboard_job as dj
    REAL_PGREP = dj.pgrep   # the module's own; later cases replace dj.pgrep with fakes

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

    # the busy check reads a process, not text that names one: a shell given its program with -c, or an agent
    # wrapper, whose argv names the capture script is not a capture (2026-12-21 06:53: five Mac sittings BUSY)
    fake_l = ("101 /bin/zsh -c source x; bash pc_run.sh dir -- 'read scripts/bench_matrix_mac.sh'\n"
              "102 /bin/bash /x/pc_run.sh dir -- prompt naming bench_matrix_mac.sh\n"
              "103 /bin/bash /x/scripts/bench_matrix_mac.sh run m.cells\n"
              "104 /usr/local/bin/codex exec prompt naming bench_matrix_mac.sh\n")
    real_sh = dj.sh
    dj.sh = lambda cmd, **kw: (0, fake_l if "-fl" in cmd else "101\n102\n103\n104\n")
    try:
        seen = [ln.split()[0] for ln in REAL_PGREP("bench_matrix_mac.sh")]
    finally:
        dj.sh = real_sh
    ok(seen == ["103"], f"busy check: only the running capture script counts, not a -c shell, a pc_run wrapper or "
                        f"an agent whose text names it ({seen})")

    # the per-device job locks live under LOG_DIR; keep the selftest's probes and
    # its held lock inside the temp dir, never under logs/dashboard-job
    dj.LOG_DIR = os.path.join(tmp, "logs")
    dj.ANDROID_LOCK_DIR = tmp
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
    lw = child("import time; time.sleep(60)")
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
                 "if a[0] == 'list': print(json.dumps([e for e in es if not e.get('running')]))\n"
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
    ok("already" in q_again and "already" in q_running and len(after) == 1 and q_other == {},
       f"queue: a waiting or a running entry is not doubled, other devices ask nothing ({q_again}; {q_running})")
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
    tracked_fixture_dirs = {"lane-b10903-android", "pin-b8999-android", "prev1-android", "lane-near-android"}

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

    # the 2026-09-13 Pixel 8a numbers: the sitting on the pin b8999 (median 28.2),
    # another job's session two days earlier on b10903 (55.0), the last b8999
    # session before it (29.7)
    mine = anchor_rows(own, (29.1, 28.2, 25.9), "b8999", minutes=0)
    lane = anchor_rows("results/raw/lane-b10903-android", (55.0, 55.0, 55.0), "b10903", days=2)
    pin = anchor_rows("results/raw/pin-b8999-android", (32.0, 29.7, 25.9), "b8999", days=2, hours=6)

    verdict, reason, p, details = judge(mine + pin)
    ok(verdict and p["reference"]["campaign"] == "results/raw/pin-b8999-android"
       and abs(p["ratio"] - 28.2 / 29.7) < 1e-9 and reason == "anchor nominal, ratio 0.949 vs reference (b8999)",
       f"same build only: reference is the pin session, {reason}")
    ok(p["engine_version"] == "b8999" and p["reference"]["engine_version"] == "b8999"
       and p["reference_any_version"]["campaign"] == "results/raw/pin-b8999-android",
       "the session's build, the reference's build and the build-blind reference are in the details")
    ok(len(details["anchors"]) == 2 and details["anchors"][1]["cell"].startswith("litert-lm-gpu")
       and details["anchors"][1]["median"] is None,
       "the secondary (litert) anchor is recorded alongside, absent here, and does not gate")
    verdict, reason, p, _ = judge(anchor_rows(own, (10.0, 9.0, 11.0), "b8999", minutes=0) + pin)
    ok(verdict is False and reason == "anchor-collapse", f"same build, median 10 vs 29.7: {reason}")
    verdict, reason, p, _ = judge(mine)
    ok(verdict and reason == "anchor nominal, first session on this device"
       and p["reference"] is None and p["reference_any_version"] is None,
       f"no earlier session at all: {reason}")

    verdict, reason, p, _ = judge(mine + lane)
    ok(verdict and p["reference"] is None and p["ratio"] is None
       and p["reference_any_version"]["campaign"] == "results/raw/lane-b10903-android"
       and p["reference_any_version"]["engine_version"] == "b10903"
       and reason == ("anchor nominal, first session with engine version b8999 on this device "
                      "(newest admitted session ran b10903)"),
       f"only a newer-build session exists (the build-blind rule read 0.513): {reason}")
    verdict, reason, p, _ = judge(mine + lane + pin)
    ok(verdict and p["reference"]["campaign"] == "results/raw/pin-b8999-android"
       and abs(p["ratio"] - 28.2 / 29.7) < 1e-9
       and p["reference_any_version"]["campaign"] == "results/raw/lane-b10903-android",
       f"newer b10903 session skipped, older b8999 session taken: {reason}; "
       f"excluded {p['reference_any_version']['campaign']} kept as reference_any_version")
    verdict, reason, p, _ = judge(mine + lane + pin, admitted={"results/raw/pin-b8999-android": False})
    ok(verdict and p["reference"] is None and "first session with engine version b8999" in reason,
       "a refused session on the same build is no reference either")

    prev1 = anchor_rows("results/raw/prev1-android", (30.0, 29.0, 31.0), "", days=2)
    verdict, reason, p, _ = judge(mine + prev1)
    ok(verdict and p["reference"] is None and p["reference_any_version"]["campaign"] == "results/raw/prev1-android"
       and p["reference_any_version"]["engine_version"] is None and "unstamped rows" in reason,
       f"rows without an engine stamp (pre-v1) never match: {reason}")
    unstamped = anchor_rows(own, (29.1, 28.2, 25.9), "", minutes=0)
    verdict, reason, p, _ = judge(unstamped + lane + pin)
    ok(verdict and p["engine_version"] is None and p["reference"]["campaign"] == "results/raw/lane-b10903-android"
       and reason == "anchor nominal, ratio 0.513 vs reference (anchor rows unstamped: reference of any build)",
       f"a session whose own rows carry no stamp is judged build-blind and says so: {reason}")

    hot = anchor_rows(own, (29.5, 29.0, 30.0), "b8999", thermal="fair", minutes=0)  # 29.5: 0.7% off 29.7
    verdict, reason, p, _ = judge(hot + lane + pin)
    ok(verdict and reason.startswith("non-nominal start (fair) admitted") and p["reference_nominal"]["campaign"]
       == "results/raw/pin-b8999-android", f"hot start within 5% of the same-build all-nominal session: {reason}")
    near = anchor_rows("results/raw/lane-near-android", (28.5, 28.0, 29.0), "b10903", days=2)
    verdict, reason, p, _ = judge(hot + near)
    ok(verdict is False and reason == "anchor-thermal" and p["reference_nominal"] is None
       and p["reference_any_version"]["campaign"] == "results/raw/lane-near-android",
       f"hot start with an all-nominal session on another build only (28.5, within 5%): {reason}")

    held_campaign = "results/raw/held-b8999-android"
    held = anchor_rows(held_campaign, (29.0, 29.5, 30.0), "b8999", hours=2)
    verdict, reason, p, _ = judge(mine + pin + held)
    ok(verdict and (p["reference"] or {}).get("campaign") == "results/raw/pin-b8999-android",
       f"an untracked campaign outside the sitting leaves the pin as the reference: {reason}")
    verdict, reason, p, _ = judge(mine + pin + held, sitting=(held_campaign, own))
    ok(verdict and (p["reference"] or {}).get("campaign") == held_campaign,
       f"the untracked campaign is the reference when listed in the sitting: {reason}")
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
    tool = "/data/local/tmp/llmbench/engines/b11469-snapdragon/bin/llama-cli"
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

    print("--- free space: a run file with no measured floor (a --cells file) needs room for the copies it "
          "still pushes plus PUSH_HEADROOM_GB; short of it, the copies no file of the device uses go, and a "
          "file still short does not start (dry-run plan: said, not done; fake adb)")
    df_kb = os.path.join(state, "df_kb.txt")
    with open(df_kb, "w") as fh:
        fh.write("500000")   # 0.5 GB free
    code, reason, text = plan(cells=half)
    ok("[dry-run] adb shell rm -rf /data/local/tmp/llmbench/models/fake.gguf " in text,
       "0.5 GB free: the copy no file of this device or anchor uses (fake.gguf) would go")
    ok(f"for {half} — not started (needs a human look at the device storage) [dry-run]" in text
       and code == dj.EXIT_OK and matrix_line(text, half, cells_base),
       "0.5 GB free, under the 1 GB headroom: the --cells file would not start (a dry run says so, its plan "
       "line stays, exit 0)")
    with open(df_kb, "w") as fh:
        fh.write("30000000")   # 30 GB free
    code, reason, text = plan(cells=half)
    ok("not started" not in text and "adb shell rm -rf" not in text and matrix_line(text, half, cells_base),
       "30 GB free: nothing dropped, the --cells file runs")
    os.remove(df_kb)
    need, unknown = dj.android_push_need_gb("FAKE-S", half)
    ok(need >= 0 and unknown in ([], ["unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf"]),
       f"the push need counts the copy the phone lacks from the host cache, or names it when not cached "
       f"({need:.2f} GB, {unknown})")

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
       "the tool each side-build row launches: llama-bench for a native benchmark, llama-cli for a "
       "prompt, advanced_main for LiteRT-LM CPU, GPU and NPU; none for an excluded row or a file without side builds")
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
        "/data/local/tmp/llmbench/executorch-v1.5.1-vulkan/llama_main",
        "/data/local/tmp/llmbench/executorch-v1.5.1/et_native_bench",
        "/data/local/tmp/llmbench/executorch-v1.5.1/gemma4_e2e_runner",
        "/data/local/tmp/llmbench/executorch-v1.5.1/llama_main"],
       "an ExecuTorch row's runner counts as its file's tool: the family's runner under executorch-<tag>[-<backend>]/, "
       "et_native_bench for a native-benchmark row; none for the anchor row or an excluded row (its qnn folder is absent)")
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
    # pgrep(): one record per matched pid; a Claude session's multi-line prompt argument whose later
    # line starts with a number is not a process (2026-10-19 05:49: "3 asset ..." read as pid 3)
    real_sh = dj.sh
    fake_fl = ("82049 /Users/USER/.local/bin/claude --session-id x --dangerously-skip-permissions run text\n"
               "## stop\n3 asset lines, bench matrix smoke / run_campaign.py named here\n"
               "91288 python3 android/bench/run_campaign.py matrices/x.cells\n")
    dj.sh = lambda cmd, **kw: ((0, fake_fl) if cmd[:2] == ["pgrep", "-fl"] else (0, "82049\n91288\n")
                               if cmd[:2] == ["pgrep", "-f"] else real_sh(cmd, **kw))
    try:
        got = REAL_PGREP("run_campaign.py")
        ok(got == ["91288 python3 android/bench/run_campaign.py matrices/x.cells"],
           f"pgrep: the agent CLI's prompt lines are not drivers, even one that starts with a number ({got})")
    finally:
        dj.sh = real_sh
    real_driver_serial = dj.driver_serial
    drv = "91288 python3 android/bench/run_campaign.py matrices/x.cells"
    for line, env_serial, busy, what in [
            (drv, "OTHER-PHONE", False, "the job's own campaign driver on another phone"),
            (drv, "FAKE-S", True, "a campaign driver on this phone"),
            (drv, None, True, "a campaign driver that names no phone"),
            ("91288 python3 android/bench/run_cell.py --serial OTHER-PHONE x", "FAKE-S", False,
             "run_cell.py on another phone (argv wins)"),
            ("91288 python3 android/bench/run_cell.py --serial FAKE-S x", None, True, "run_cell.py on this phone")]:
        dj.pgrep = lambda pattern, _l=(line,): list(_l)
        dj.driver_serial = lambda pid, _s=env_serial: _s if pid == 91288 else None
        try:
            dj.preflight_android(s26, True, [half])
            ok(not busy, f"host driver, {what}: the phone is not busy")
        except dj.Busy as e:
            ok(busy, f"host driver, {what}: busy ({e})")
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
    today = datetime.date.today().isoformat()
    ucamp = f"{today}-dashboard-v1-unit-fake-1"

    def job_ddp(*argv):
        buf = io.StringIO()
        saved = sys.argv
        sys.argv = ["dashboard_job.py", *argv, "--schedule", sched_ddp]
        try:
            with contextlib.redirect_stdout(buf):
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
    ok(code == dj.EXIT_OK and at(lines, f"bench matrix {unit_cells} --ddp fake-1 --campaign {ucamp}") is not None
       and at(lines, "SESSION.json would read admitted true") is not None,
       f"the lab unit by hand (dashboard_job.py unit): its sitting, exit {code}")
    # the unit's env (schedule.json; s26-ddp sets BENCH_DDP_ALL_RUNTIMES=1) goes to its plan and its run alike
    with open(sched_ddp, "w") as fh:
        json.dump(dict(sched, devices={"s26": s26, "unit": dict(unit, env={"BENCH_DDP_ALL_RUNTIMES": "1"})}), fh)
    n_plans = len(plans)
    code, lines = job_ddp("unit", "--dry-run")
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
    with open(os.path.join(froot, "bench"), "w") as fh:
        fh.write(FAKE_BENCH)
    os.chmod(os.path.join(froot, "bench"), 0o755)
    with open(os.path.join(bin_dir, "gtimeout"), "w") as fh:   # GNU coreutils' name on macOS; CI has none
        fh.write("#!/bin/sh\nshift 2\nexec \"$@\"\n")
    os.chmod(os.path.join(bin_dir, "gtimeout"), 0o755)
    fake_post = os.path.join(tmp, "fake_post.py")
    with open(fake_post, "w") as fh:
        fh.write(f"import sys\nopen({os.path.join(state, 'post-argv.txt')!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n")
    real_root, real_post, real_rows = dj.ROOT, dj.POST, dj.load_rows
    dj.ROOT, dj.POST = froot, fake_post
    urel = f"results/raw/{ucamp}-android"
    dj.load_rows = lambda path=None: [{"campaign": urel, "device": "FakeU (DDP fake-1)", "runtime": "litert-lm-gpu",
                                       "model_id": "m/A", "task": "short-chat"}]
    pdir = os.path.join(tmp, "pages")
    code, lines = job_ddp("unit", "--once", "--post-page-out", pdir, "--no-page-commit")
    dj._unlock(".job.lock.unit")    # main() keeps its device lock to the process's end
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
    code, lines = job_ddp("unit", "--once")
    dj._unlock(".job.lock.unit")
    ok(code == dj.EXIT_CONFIG and at(lines, "holds a sitting already") is not None,
       f"a second sitting the same day without --suffix: refused before the doctor (exit {code})")
    dj.load_rows = lambda path=None: []
    os.environ["FAKE_BENCH_RC"] = "1"
    code, lines = job_ddp("unit", "--once", "--suffix", "r2")
    dj._unlock(".job.lock.unit")
    os.environ.pop("FAKE_BENCH_RC")
    s2 = json.load(open(os.path.join(froot, f"results/raw/{ucamp}-r2-android", "SESSION.json")))
    ok(code == dj.EXIT_DEVICE and s2.get("admitted") is False and s2["reason"].startswith("no record (bench matrix --ddp exit 1")
       and s2.get("runner_exit") == 1, f"no record written: admitted false, exit {code} (DEVICE), no post")
    ok(open(os.path.join(state, "post-argv.txt")).read().count("\n") == 1, "no post after the sitting that wrote nothing")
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
    # with a CELL_SKIP line and no record); other devices still expect it (Pixel 8a 2026-10-19: every sitting
    # of a file with 4B-class rows had read as partial)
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

    beside_count_cases(tmp, dj)

    parts_cases(tmp, dj)
    comparison_sitting_cases(tmp, dj)
    comparison_twice_case(tmp, dj)
    hold_estimate_cases(tmp, dj)
    release_by_cases(tmp, dj)
    gate_deadline_cases(tmp, dj)
    ios_gate_cases(tmp, dj)
    missing_id_cases(tmp, dj)

    if _fails:
        print(f"\n{len(_fails)} failure(s); temp dir kept: {tmp}")
        return 1
    shutil.rmtree(tmp)
    print("\nselftest OK")
    return 0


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
            fh.write("/data/local/tmp/llmbench/engines/b11469-snapdragon/bin/llama-cli\n")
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
        stack.enter_context(mock.patch.dict(dj.PREFLIGHT, {"iphone": lambda *a: {}}))
        for name, value in {"ROOT": str(root), "HOLD_KEEPER": None, "hold_acquire": lambda *a: None,
                            "hold_release": lambda *a: None, "phone_gate_env": lambda *a, **kw: {},
                            "release_estimate": lambda *a: None, "load_admission": lambda *a: {},
                            "tracked_campaign_dirs": lambda *a: None, "sh": lambda *a, **kw: (0, ""),
                            "load_rows": load_rows, "run_matrix": run_matrix}.items():
            stack.enter_context(mock.patch.object(dj, name, value))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        yield


def comparison_twice_case(tmp, dj):
    """The printed queue command run twice on one day: the first sitting timed out (its llama.cpp cell at 51 tok/s),
    the phone is slower at the second (31 tok/s). The second is refused, so no table holds both."""
    print("--- a comparison's command run twice: the second sitting is refused")
    import compare
    root = Path(tmp) / "comparison-twice"
    (root / "matrices").mkdir(parents=True)
    anchor, task = "ios mlx-swift m/anchor short-chat anchor=1 runs=3", "native-benchmark-1024x256"
    (root / "matrices/anchors.cells").write_text(anchor + "\n")
    home = root / "home"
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
    ok(session["cells"] == "~/plan/compare.cells",
       f"comparison: SESSION.json names the plan's cells file without the home directory ({session['cells']})")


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


def parts_cases(tmp, dj):
    """A device whose weekly set is in parts (schedule.json "parts": the Mac since 2026-10-28, design §3
    "The Mac set in two parts"): the week is done when every part has an admitted session this week, and
    a session of another cells file (the whole set, a hand run) covers every part; a sitting runs the
    first part pending in the week's order, under the campaign base <date>-dashboard-v1-<key>-<tag>;
    schedule.json's parts hold the set's rows, the session anchor row first in each."""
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
        expected = {"android": ["t", "a", "b1", "b2"], "mac": ["t", "u", "b", "a"],
                    "ios": ["t", "b1", "b2", "a"]}[platform]
        ok(tags == expected and entries[0]["cells"] == f"matrices/dashboard-text-v1-{platform}-t.cells",
           f"{key} starts with the {platform} additions and keeps the remaining order ({tags})")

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
    ok([s[1]["state"] for s in seen[2:5]] == ["done", "done", "done"],
       "every part admitted this week, or the whole set, or a hand run (no SESSION.json): done "
       f"({[s[1]['detail'] for s in seen[2:5]]})")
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

    # another cells file's session (a model-updates retake, 2026-12-20 05:42) covers no part once the
    # whole set is named; the whole set's own session and a hand run (no SESSION.json) still cover every part
    up = row("now-dashboard-v1-m-updates-mac", minutes=45)
    unames = dict(names, **{up["campaign"]: "/elsewhere/updates-retake.cells"})
    s_up = [(now - datetime.timedelta(minutes=45), up["campaign"])]
    s_whole = [(now - datetime.timedelta(minutes=30), whole_now["campaign"])]
    s_hand = [(now - datetime.timedelta(minutes=30), hand_now["campaign"])]
    parts0 = dj.device_parts(dev)
    got = [dj.part_sessions(parts0, s, unames, whole) for s in (s_up, s_whole, s_hand)]
    ok(got[0] == {"b": [], "a": []} and got[1] == {"b": s_whole, "a": s_whole} and got[2] == {"b": s_hand, "a": s_hand},
       f"another file's session covers no part; the whole set and a hand run cover every part ({got})")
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
    text, base = buf.getvalue(), f"{datetime.date.today().isoformat()}-dashboard-v1-m-a"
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
       and all(real["devices"][k].get("hold") and real["devices"][k]["platform"] in ("android", "iphone") for k in held),
       f"check_release_by: HH:MM only; schedule.json's release_by parse, each on a device with a hold ({held})")
    # under release_by the halves are the week's set (the S26 and the Pixel 11 Pro run them every week, the Pixel 8a
    # for its storage): a row in no half never runs, so they are held to the parts' rule (parts_problem)
    halves = {k: dj.parts_problem(real, dict(d, parts=[{"tag": dj.run_tag(h["cells"], {}), "cells": h["cells"]}
                                                       for h in d["split"]]))
              for k, d in real["devices"].items() if d.get("split")}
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
        code, reason, dirs, text = dry("sx", sx, at_hhmm(hours=5))
        base = f"{datetime.date.today().isoformat()}-dashboard-v1-sx"
        cut_line = next((ln for ln in text.splitlines() if "x (~3h05m) would end" in ln), "")
        ok(code == dj.EXIT_OK and matrix(text, h1) and matrix(text, h2) and not matrix(text, xf)
           and "not started; the sitting closes with the runs it finished and gives the hold back; left for a later "
               "firing this week: x [dry-run]" in cut_line
           and dirs == [f"results/raw/{base}-{t}-android" for t in ("anchor", "h1", "h2")]
           and reason.endswith("release_by " + at_hhmm(hours=5) + ": not started, left for a later firing this week: x"),
           f"a dry run with release_by 5 h ahead: h1 and h2 run, x is not started (the cut line, the dirs, the reason: "
           f"{cut_line.strip()[:150]}; {reason})")
        eta_line = next((ln for ln in text.splitlines() if "the hold would read expected_release" in ln), "")
        ok("x not started, left for a later firing" in eta_line and " x ~" not in eta_line,
           f"the hold's estimate ends with the runs before the cut and names x: {eta_line.strip()[-120:]}")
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
           f"the next sitting of the week runs what is left (h2, x), not h1, not the whole set (exit {code})")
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
    real = (dj.ROOT, dj.load_rows, dj.load_admission, dj.admit)
    dj.ROOT, dj.load_rows, dj.load_admission = froot, rows_now, (lambda: {})
    dj.admit = lambda schedule, dev, rel, platform, sitting=(): (True, "anchor nominal (selftest)", {"anchors": []})
    try:
        code1, lines1 = job(sched_real, "sx", "--once", "--no-post", "--no-retake", "--release-by", at_hhmm(hours=2))
        dj._unlock(".job.lock.sx")      # main() keeps its device lock to the process's end
        calls1 = open(os.path.join(froot, "calls.txt")).read().split("\n")
        hold_gone = not os.path.exists(sx["hold"])
        hold_calls = open(sx["hold"] + ".calls").read().split()
        led = open(os.path.join(dj.LOG_DIR, "ledger.tsv")).read().splitlines()[-1].split("\t")
        base = f"{datetime.date.today().isoformat()}-dashboard-v1-sx"
        s1 = json.load(open(os.path.join(froot, "results", "raw", f"{base}-h1-android", "SESSION.json")))
        post = next((ln for ln in lines1 if "post: $ " in ln), "")
        made = [c.split()[0] for c in calls1 if c]
        ok(code1 == dj.EXIT_OK and made == ["matrices/anchors.cells", h1] and hold_gone and hold_calls == ["acquire", "release"]
           and led[2:5] == ["sx", f"results/raw/{base}-h1-android", "OK"]
           and led[5].endswith("not started, left for a later firing this week: h2, x")
           and s1.get("release_by") and s1.get("cells") == h1
           and post.endswith(f" {dj.POST} results/raw/{base}-anchor-android results/raw/{base}-h1-android   "
                             "[--no-post: printed, not run; a person runs it after review]"),
           f"a real sitting: the anchor phase and h1 run, h2 (~4 h) is not started, the hold is given back, the ledger "
           f"reason names h2 and x, SESSION.json carries release_by, the post is over anchor + h1 (exit {code1}; {made}; "
           f"{led[5][-80:]})")
        # the next sitting the same day: the runs left, under the next free campaign name (-r2)
        code2, lines2 = job(sched_real, "sx", "--once", "--no-post", "--no-retake", "--release-by", "none")
        dj._unlock(".job.lock.sx")
        calls2 = [c.split() for c in open(os.path.join(froot, "calls.txt")).read().split("\n") if c][len(made):]
        ok(code2 == dj.EXIT_OK and [c[0] for c in calls2] == ["matrices/anchors.cells", h2, xf]
           and [c[1] for c in calls2] == [f"{base}-r2-anchor", f"{base}-r2-h2", f"{base}-r2-x"]
           and any("is on disk from an earlier sitting today" in ln for ln in lines2),
           f"the next sitting runs h2 and x only, under {base}-r2 (the day's first campaign is on disk): {calls2}")
        k, _, rep = dj.resolve_device(dict(sched, devices={"sx": sx}), "auto", rows=rows_now(), admitted={},
                                      retakes={}, skip=set())
        ok(rep[0]["state"] == "done", f"after both sittings the week is done: {rep[0]['state']} ({rep[0]['detail']})")
    finally:
        dj.ROOT, dj.load_rows, dj.load_admission, dj.admit = real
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
    planned = [label for label, _, _ in hold_eta.stage_rows(cpu_cells, "android", None)]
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
    sit = hold_eta.Sitting(stages, h, deadline=dl)
    sa, sb = sit.start_length(stages[1]), sit.start_length(stages[2])
    cb = sit.stage_split(stages[2], D.now(), {})[0]
    ok(abs(sa - max(sit.stage_split(stages[1], D.now(), {})[0], 11561.0)) < 61
       and abs(sb - (max(cb, 7841.0) + hold_eta.CAP_WAIT_S)) < 61 and sb < whole[b1f] + hold_eta.CAP_WAIT_S,
       f"start test: a (after the anchor phase) its rounds ~{sa / 60:.0f} min; b1 (after a) its rounds and "
       f"{hold_eta.CAP_WAIT_S // 60} min for the CPU cap ~{sb / 60:.0f} min, not its whole length with the re-runs")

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
    ok(got["deferred"] == {"set": [h2], "extras": [xf], "rerun": [rowA]}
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
    real = (dj.ROOT, dj.load_rows, dj.load_admission, dj.admit, dj.pgrep)
    dj.ROOT, dj.load_rows, dj.load_admission = froot, rows_now, (lambda: {})
    dj.admit = lambda schedule, dev, rel, platform, sitting=(): (True, "anchor nominal (selftest)", {"anchors": []})
    dj.pgrep = lambda pattern: []
    os.environ["FAKE_DEFER_ROW"] = rowA
    try:
        hhmm = (D.now() + datetime.timedelta(hours=2)).strftime("%H:%M")
        code1, lines1 = job("sz", "--once", "--no-post", "--no-retake", "--release-by", hhmm)
        os.environ.pop("FAKE_DEFER_ROW", None)
        calls1 = [c.split() for c in open(os.path.join(froot, "calls.txt")).read().split("\n") if c]
        base = f"{datetime.date.today().isoformat()}-dashboard-v1-sz"
        s1 = json.load(open(os.path.join(froot, "results", "raw", f"{base}-h1-android", "SESSION.json")))
        dl_line = next((ln for ln in lines1 if "the gate starts a block re-run only when it ends by" in ln), "")
        ok(code1 == dj.EXIT_OK and [c[0] for c in calls1] == ["matrices/anchors.cells", h1]
           and all(len(c) == 3 and c[2].startswith("deadline=") for c in calls1)
           and [d["row"] for d in s1.get("gate_deferred", [])] == [rowA]
           and any("gate: 1 re-run deferred at release_by" in ln for ln in lines1) and dl_line,
           f"sitting 1 (release_by 2 h ahead): anchor + h1 run with BENCH_GATE_DEADLINE, the runner defers m/A, "
           f"h1's SESSION.json names it (gate_deferred) and the log says so (exit {code1}; {calls1}; "
           f"{dl_line.split('] ', 1)[-1][:90]})")
        k3, _, rep3 = dj.resolve_device(sched, "auto", rows=rows_now(), admitted={}, retakes={}, skip=set())
        code2, lines2 = job("sz", "--once", "--no-post", "--no-retake", "--release-by", "none")
        calls2 = [c.split() for c in open(os.path.join(froot, "calls.txt")).read().split("\n") if c][len(calls1):]
        gen = os.path.join(dj.LOG_DIR, f"rerun-{datetime.date.today().isoformat()}-sz.cells")
        body = [ln for ln in open(gen).read().splitlines() if ln and not ln.startswith("#")] if os.path.exists(gen) else []
        s2 = json.load(open(os.path.join(froot, "results", "raw", f"{base}-r2-rerun-android", "SESSION.json"))) \
            if os.path.exists(os.path.join(froot, "results", "raw", f"{base}-r2-rerun-android", "SESSION.json")) else {}
        ok(rep3[0]["state"] == "candidate" and "rerun, h2, x pending this week" in rep3[0]["detail"]
           and code2 == dj.EXIT_OK and [c[0] for c in calls2] == ["matrices/anchors.cells", gen, h2, xf]
           and [c[1] for c in calls2] == [f"{base}-r2-anchor", f"{base}-r2-rerun", f"{base}-r2-h2", f"{base}-r2-x"]
           and all(len(c) == 2 for c in calls2) and body == [anchor, rowA] and s2.get("carries") == [rowA]
           and s2.get("cells") == gen,
           f"sitting 2: the rerun run first (its file: the set's anchor row, then m/A), then h2 and x; its "
           f"SESSION.json carries m/A ({rep3[0]['detail']}; {[c[:2] for c in calls2]})")
        k4, _, rep4 = dj.resolve_device(sched, "auto", rows=rows_now(), admitted={}, retakes={}, skip=set())
        ok(rep4[0]["state"] == "done", f"after both sittings the week is done: {rep4[0]['state']} ({rep4[0]['detail']})")
        # a dry run says what its hold would read and plans the rerun run first
        with open(os.path.join(froot, "results", "raw", f"{base}-r2-rerun-android", "SESSION.json"), "w") as fh:
            json.dump(dict(s2, carries=[]), fh)
        code5, lines5 = job("sz", "--once", "--no-post", "--no-retake", "--dry-run", "--release-by", hhmm)
        eta = next((ln for ln in lines5 if "the hold would read expected_release" in ln), "")
        rerun_at = next((i for i, ln in enumerate(lines5) if f"--campaign {base}-r3-rerun " in ln), None)
        h2_at = next((i for i, ln in enumerate(lines5) if f"bench matrix {h2} " in ln), None)
        ok(code5 == dj.EXIT_OK and rerun_at is not None and (h2_at is None or rerun_at < h2_at)
           and "BENCH_GATE_DEADLINE=" in lines5[rerun_at] and "rerun ~" in eta,
           f"a dry run with m/A left again: the rerun run planned first under BENCH_GATE_DEADLINE, the hold's "
           f"estimate counts it ({eta.split('expected_release', 1)[-1][:110]})")
    finally:
        os.environ.pop("FAKE_DEFER_ROW", None)
        dj.ROOT, dj.load_rows, dj.load_admission, dj.admit, dj.pgrep = real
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
    rc0, out0, end0, f0 = runner()
    ok(rc0 == 0 and end0 == "08:06:20" and out0.count("re-run once ===") == 8
       and all(f"({t}) ===" in out0 for t in reruns_log) and "re-run deferred" not in out0
       and not f0["GATE_DEFERRED.txt"] and f0["FLAGGED.txt"].count("GATE_FAIL") == 7,
       f"no deadline: the night as it ran, eight re-runs (the last from 08:04:35), the cells to 08:06:20, seven "
       f"retries kept (exit {rc0}, end {end0}, {out0.count('re-run once ===')} re-runs)")

    rc1, out1, end1, f1 = runner(deadline=T(7, 58))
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

    rc2, out2, end2, f2 = runner(deadline=T(12, 0))
    ok(rc2 == 0 and end2 == "08:06:20" and out2.count("re-run once ===") == 8 and not f2["GATE_DEFERRED.txt"],
       f"deadline 12:00: every re-run fits, the run as without one (end {end2})")
    rc3, out3, end3, f3 = runner(deadline=T(7, 58), frac=".7")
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
    ok(after_b[0] == "a" and after_b[2] == {"set": None, "extras": [], "rerun": [row_b]}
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


if __name__ == "__main__":
    sys.exit(main())
