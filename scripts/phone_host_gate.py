"""Admission and transfer reporting for the host steps of a phone sitting."""

import contextlib
import datetime
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time
from contextlib import contextmanager


WAIT_TOOL = "BENCH_PHONE_WAIT_TOOL"
RELEASE_BY = "BENCH_PHONE_RELEASE_BY"
HELPER = __file__   # the program that waits; a copy in a process whose checkout may move (dashboard_job.leftover)
MIN_TRANSFER = 64 * 1024 * 1024
# A step that runs beside a measurement on this host uses less than this (one process, no file over MIN_TRANSFER). On the bench
# host, 2026-12-23: an iPhone session's report 0.04 CPU seconds, its native records matched with the console 0.07, the admission
# scan 0.76. The summary rebuild (3.4 to 4.3, a walk over results/raw) and the dashboard render (2.0 to 2.5) are over it: they
# wait for the window, and only once the phone is given back.
LIGHT_CPU_S = 1.0
TRANSFER_CAP_S = 300
RESULTS = "Documents/results"       # where the app writes its records on an iPhone
KINDS = (".json", ".ndjson")        # those of its files that bench_matrix_iphone.sh takes into a run's folder
ONE_BY_ONE = 24         # up to so many new records are fetched by their names (iphone_pull)
ONE_COPY_S = 30
UNKNOWN_COPY_S = 90     # a copy of the folder whose size could not be read
LISTING_CPU_S = 3.0     # the names of some thousands of records take one second, and there are more each week
WHOLE_COPY_S = 900      # one that is not over by then does not end: the phone is not held for it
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


def cpu_seconds():
    """The CPU time of this process and of the children it has waited for."""
    mine, theirs = (resource.getrusage(who) for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    return mine.ru_utime + mine.ru_stime + theirs.ru_utime + theirs.ru_stime


@contextmanager
def light_step(step, *, env=None, logger=report, limit=LIGHT_CPU_S):
    """A step of a phone sitting that never waits for the host's measurement window: the phone is held while it runs, so
    it has to be small enough to run beside a measurement (LIGHT_CPU_S). Its CPU time goes into the log, where that can
    be checked, and one that has grown past the limit says so. limit None: the number alone (a whole run's steps)."""
    start = cpu_seconds()
    try:
        yield
    finally:
        used = cpu_seconds() - start
        if (os.environ if env is None else env).get(WAIT_TOOL):
            logger(f"phone host {step}: {used:.2f} CPU s")
            if limit is not None and used > limit:
                logger(f"WARN phone host {step}: over the {limit:g} CPU s of a step that may run beside a measurement")


def window_open(env=None):
    """Whether a heavy host step would have to wait now (host_stage), asked without waiting for it."""
    settings = os.environ if env is None else env
    tool = settings.get(WAIT_TOOL)
    if not tool or not band_at(datetime.datetime.now(), settings):
        return False
    environment = dict(os.environ, **settings, QUIET_CLASS="bench")
    environment.pop("QUIET_LANE", None)
    mode = ["--legs"] if legs_declared(tool) else ["--lane", "bench"]
    try:
        return subprocess.run([sys.executable, tool, *mode, "--max-wait", "1", "--poll", "1", "--", "true"], env=environment,
                              timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 75
    except (OSError, subprocess.TimeoutExpired):
        return False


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
        proc = subprocess.run([sys.executable, HELPER, "wait", tool, deadline, step], env=env,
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
def host_stage(step, size=None, *, env=None, logger=report):
    """Wait before a host step and hold its transfer mark for the work itself.

    A step whose size is known and under MIN_TRANSFER starts at once: a 48-byte prompt push, a file
    the host already holds or an iPhone's records waited for whole measurement windows (2026-12-01..19:
    about 13 h over 650 waits), and that alone ran the 45-minute anchor phase out on five sittings.
    A step of unknown size still waits; one with no file, small enough to run beside a measurement, is a light_step.
    """
    settings = os.environ if env is None else env
    tool = settings.get(WAIT_TOOL)
    if not tool:
        yield
        return
    if size is not None and size < MIN_TRANSFER:
        with light_step(step, env=settings, logger=logger):
            yield
        return
    if band_at(datetime.datetime.now(), settings):
        wait_for_step(step, tool, settings, logger)
    lock = settings.get("QUIET_LOCK")
    if not lock or size is None:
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


def iphone_records(device, app, listing):
    """The files of the on-device results directory, {path in it: (bytes, seconds since 1970 or None)}. None: the phone did not tell them."""
    common = ["--device", device, "--domain-type", "appDataContainer", "--domain-identifier", app]
    found = {}
    pending = [RESULTS]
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
                    found[path[len(RESULTS) + 1:]] = entry["metadata"]["size"], epoch(entry["metadata"].get("lastModDate"))
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None
    finally:
        listing.unlink(missing_ok=True)
    return found


def epoch(text):
    """The time that a listing gives a file, in seconds since 1970. None: it gives none that can be read."""
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def iphone_copy(device, app, destination, *options, source=RESULTS):
    return subprocess.run(["xcrun", "devicectl", "device", "copy", "from", *options,
                           "--device", device, "--domain-type", "appDataContainer",
                           "--domain-identifier", app, "--source", source,
                           "--destination", str(destination)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


def names_of(campaign):
    """The names of the records that a run's folder has, in its tables or set aside (bench_matrix_iphone.sh quarantine_cell)."""
    return {p.name for kept in ("device-jsonl", "device-jsonl-flagged") for p in Path(campaign, kept).glob("*")} if campaign else set()


def bring(device, app, destination, names):
    """Fetch these records by their names. Each keeps the time that it has on the phone. False: one did not come, and none is left there."""
    files = [Path(destination) / name for name in names]
    for name, file in zip(names, files):
        file.parent.mkdir(parents=True, exist_ok=True)
        if iphone_copy(device, app, file, "--timeout", str(ONE_COPY_S), source=f"{RESULTS}/{name}") or not file.is_file():
            report(f"phone host iPhone results pull: {name} did not come, the whole folder is copied")
            for one in files:
                one.unlink(missing_ok=True)
            return False
    return True


def drop_cut(destination):
    """Take away the records that a copy which broke off left unfinished: they would count as ones that ended."""
    for file in Path(destination).rglob("*"):
        if file.name.endswith(KINDS):
            try:
                text = file.read_text(encoding="utf-8")
                for part in text.splitlines() if file.suffix == ".ndjson" else [text]:
                    json.loads(part)
            except (OSError, ValueError):
                file.unlink(missing_ok=True)


def iphone_pull(device, app, destination, stamp=None, campaign=None):
    """Copy the app's records from the phone, which is held and idle meanwhile. The app keeps every record that it ever wrote, and with some
    thousands of them a copy of the folder takes minutes, after every cell. So those that are newer than the file `stamp` and that the folder
    `campaign` has not are fetched by name, where they are few and the phone tells the time of each. Else the whole folder is copied, and
    its size decides whether that may start beside a measurement (host_stage). A size the phone does not tell in two tries is not waited
    for: the copy gets UNKNOWN_COPY_S, and only one that is not over by then is a large one, which waits for the window."""
    found, dated, since = None, {}, None
    with contextlib.suppress(OSError, TypeError):
        since = Path(stamp).stat().st_mtime
    if os.environ.get(WAIT_TOOL):
        listing = Path(destination) / ".results-listing.json"
        with light_step("iPhone results listing", limit=LISTING_CPU_S):
            found = iphone_records(device, app, listing)
            if found is None:
                found = iphone_records(device, app, listing)
    if found is not None:
        dated = {name: when for name, (_, when) in found.items() if name.endswith(KINDS)}
    if found is not None and since is not None and None not in dated.values():
        had = names_of(campaign)
        new = sorted(name for name, when in dated.items() if when > since and Path(name).name not in had)
        if len(new) <= ONE_BY_ONE:
            with light_step("iPhone results pull"):
                if bring(device, app, destination, new):
                    return 0
    if found is None and os.environ.get(WAIT_TOOL):
        report(f"phone host iPhone results pull: source size unavailable, the copy gets {UNKNOWN_COPY_S} s")
        with light_step("iPhone results pull"):
            rc = iphone_copy(device, app, destination, "--timeout", str(UNKNOWN_COPY_S))
        if rc == 0:
            return 0
        report(f"phone host iPhone results pull: not over in {UNKNOWN_COPY_S} s (exit {rc}), again as a large copy")
    with host_stage("iPhone results pull", None if found is None else sum(size for size, _ in found.values())):
        rc = iphone_copy(device, app, destination, "--timeout", str(WHOLE_COPY_S))
    if rc:
        report(f"phone host iPhone results pull: the copy ended with {rc}, only its whole records are kept")
        drop_cut(destination)
    return rc


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    if action == "wait":
        sys.exit(wait_as_bench(*args))
    if action == "light":
        with light_step(args[0]):
            code = subprocess.run(args[1:]).returncode
        sys.exit(code)
    if action == "iphone-pull":
        sys.exit(iphone_pull(*args))
    sys.exit(2)
