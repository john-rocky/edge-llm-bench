"""Admission and transfer reporting for the host steps of a phone sitting."""

import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from contextlib import contextmanager


WAIT_TOOL = "BENCH_PHONE_WAIT_TOOL"
RELEASE_BY = "BENCH_PHONE_RELEASE_BY"
MIN_TRANSFER = 64 * 1024 * 1024
TRANSFER_CAP_S = 300
# Local measurement bands when no readable priority table is configured.
DEFAULT_BANDS = ((6, 10, 0, 60), (19, 21, 0, 60))


def report(message):
    print(message, file=sys.stderr, flush=True)


def band_at(now, settings=None):
    table = (os.environ if settings is None else settings).get("QUIET_RANKS")
    try:
        lines = Path(table).expanduser().read_text(encoding="utf-8", errors="replace").splitlines() if table else None
    except OSError:
        lines = None
    rules = DEFAULT_BANDS
    if lines is not None:
        rules = []
        for line in lines:
            fields = line.partition("#")[0].split()
            if fields == ["slot", "off"]:
                return None
            if len(fields) == 3 and fields[0] == "slot":
                try:
                    h0, h1 = map(int, fields[1].split("-"))
                    m0, m1 = map(int, fields[2].split("-"))
                except ValueError:
                    continue
                if 0 <= h0 < h1 <= 24 and 0 <= m0 < m1 <= 60:
                    rules.append((h0, h1, m0, m1))
    for h0, h1, m0, m1 in rules:
        if h0 <= now.hour < h1 and m0 <= now.minute < m1:
            if (m0, m1) == (0, 60):
                return f"{h0:02}:00-{h1:02}:00"
            return f"hours {h0:02}-{h1:02} minutes {m0:02}-{m1:02}"
    return None


def legs_declared(tool):
    """True when the open window's sitting marks each of its legs (leg_mark.py beside the wait tool, declared())."""
    folder = str(Path(tool).resolve().parent)
    sys.path.insert(0, folder)
    try:
        import leg_mark
        return bool(leg_mark.declared())
    except Exception:
        return False
    finally:
        sys.path.remove(folder)


def wait_as_bench(tool, deadline, step):
    # quiet_wait resolves the --lane rank from its parent. This process was
    # started with QUIET_CLASS=bench, including when the sitting has its own key.
    # Only a window that is open is waited for, not one that waits to open: with the
    # measurement band all day and the band queue rarely empty, waiting for queued windows
    # held a daytime phone sitting's host step until its run timed out (2026-12-09). A host
    # step is adb, file copies or small Python; the transfer mark below covers any overlap.
    cmd = [sys.executable, tool, "--lane", "bench"]
    if legs_declared(tool):
        # A sitting that marks every leg lets a host step start between its legs: wait for the running leg only.
        cmd = [sys.executable, tool, "--legs"]
    remaining = None
    if deadline:
        remaining = float(deadline) - time.time()
        if remaining <= 0:
            return 0
        cmd += ["--max-wait", str(remaining), "--poll", "1"]
    try:
        rc = subprocess.run(cmd + ["--", "true"], timeout=remaining,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    except subprocess.TimeoutExpired:
        print(f"WARN phone host {step}: release_by ended wait, continuing")
    except OSError as e:
        print(f"WARN phone host {step}: could not run wait ({e.strerror}), continuing")
    else:
        if rc:
            reason = "release_by ended wait" if rc == 75 and deadline else "wait failed"
            print(f"WARN phone host {step}: {reason} (quiet_wait exit {rc}), continuing")
    return 0


def wait_for_step(step, tool, settings, logger):
    deadline = settings.get(RELEASE_BY, "")
    if deadline and float(deadline) <= time.time():
        return
    env = dict(os.environ)
    env.update(settings)
    env["QUIET_CLASS"] = "bench"
    env.pop("QUIET_LANE", None)
    env.pop(RELEASE_BY, None)
    start = time.monotonic()
    try:
        proc = subprocess.run([sys.executable, __file__, "wait", tool, deadline, step], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError as e:
        logger(f"WARN phone host {step}: could not start wait helper ({e.strerror}), continuing")
        return
    elapsed = time.monotonic() - start
    warning = proc.stdout.strip()
    if warning:
        logger(f"{warning} after {elapsed:.3f} s")
    elif proc.returncode:
        logger(f"WARN phone host {step}: wait helper exited {proc.returncode} after {elapsed:.3f} s, continuing")
    else:
        logger(f"phone host {step}: waited {elapsed:.3f} s")


@contextmanager
def host_stage(step, size=None, *, env=None, prepare_size=None, logger=report):
    """Wait before a host step and hold its transfer mark for the work itself.

    A step whose size is known and under MIN_TRANSFER starts at once: a 48-byte prompt push, a file
    the host already holds or an iPhone's records waited for whole measurement windows (2026-12-01..19:
    about 13 h over 650 waits), and that alone ran the 45-minute anchor phase out on five sittings.
    A step of unknown size still waits.

    prepare_size is for sources whose size requires a metadata probe.
    """
    settings = os.environ if env is None else env
    tool = settings.get(WAIT_TOOL)
    if not tool:
        yield
        return
    if prepare_size is not None:
        size = prepare_size()
    small = size is not None and size < MIN_TRANSFER
    if not small and band_at(datetime.datetime.now(), settings):
        wait_for_step(step, tool, settings, logger)
    lock = settings.get("QUIET_LOCK")
    if not lock or size is None or size < MIN_TRANSFER:
        yield
        return

    now = datetime.datetime.now()
    band = band_at(now, settings)
    directory = Path(os.path.expanduser(lock) + ".transfers")
    pid = os.getpid()
    mark = directory / str(pid)
    tmp = directory / f".{pid}.tmp"
    payload = {"pid": pid, "lane": os.environ.get("QUIET_LANE") or str(Path(__file__).resolve().parents[1]),
               "script": Path(sys.argv[0]).name, "stage": step, "kind": "hold", "bytes": size,
               "since": now.astimezone().isoformat(), "t0": now.timestamp()}
    start = time.monotonic()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        tmp.write_text(json.dumps(payload) + "\n")
        tmp.replace(mark)
    finally:
        tmp.unlink(missing_ok=True)
    try:
        yield
    finally:
        mark.unlink(missing_ok=True)
        elapsed = time.monotonic() - start
        logger(f"phone host {step}: marked {size} bytes for {elapsed:.3f} s")
        if band and elapsed > TRANSFER_CAP_S:
            logger(f"WARN phone host {step}: {size} bytes, {elapsed:.3f} s, band {band}, possible measurement overlap")


def iphone_result_bytes(device, app, listing):
    """Size of the on-device results directory before it is copied."""
    common = ["--device", device, "--domain-type", "appDataContainer", "--domain-identifier", app]
    total = 0
    pending = ["Documents/results"]
    seen = set()
    try:
        while pending:
            directory = pending.pop()
            listing.unlink(missing_ok=True)
            proc = subprocess.run(["xcrun", "devicectl", "device", "info", "files", *common,
                                   "--subdirectory", directory, "-j", str(listing)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            if proc.returncode:
                return None
            for entry in json.loads(listing.read_text())["result"]["files"]:
                path = directory + "/" + entry["relativePath"]
                if path in seen:
                    continue
                seen.add(path)
                if entry["resources"]["isDirectory"]:
                    pending.append(path)
                else:
                    total += entry["metadata"]["size"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None
    finally:
        listing.unlink(missing_ok=True)
    return total


def iphone_pull(device, app, destination):
    listing = Path(destination) / ".results-listing.json"

    def source_size():
        size = iphone_result_bytes(device, app, listing)
        if size is None:
            report("phone host iPhone results pull: source size unavailable")
        return size

    with host_stage("iPhone results pull", prepare_size=source_size):
        return subprocess.run(["xcrun", "devicectl", "device", "copy", "from",
                               "--device", device, "--domain-type", "appDataContainer",
                               "--domain-identifier", app, "--source", "Documents/results",
                               "--destination", destination],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    if action == "wait":
        sys.exit(wait_as_bench(*args))
    if action == "iphone-pull":
        sys.exit(iphone_pull(*args))
    if action == "wait-step":
        with host_stage(args[0]):
            sys.exit(0)
    sys.exit(2)
