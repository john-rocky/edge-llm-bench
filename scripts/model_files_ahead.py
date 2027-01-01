#!/usr/bin/env python3
"""The model files of the coming lists: fetched ahead, always the measured ones, and named for whoever cleans the disk.

One firing a day (ops/dashboard-v1/com.edge-llm-bench.model-files.plist.template; nothing in this repo installs it):

  1. The keep list. Every model file the lists of the schedule need in the coming two weeks goes to
     logs/dashboard-job/model-files-keep.tsv, one line per file with its paths. Consult it before removing cached files.
  2. The news. A file whose content on the Hub is no longer the measured one (models/measured-files.json) is reported once:
     old and new hash, since when, which rows. The pin stays unchanged. Apple apps can follow main. Proposed
     entries go to logs/dashboard-job/model-files-proposed.json for review.
  3. The fetch. A file the runs of the coming seven days take from this computer (the phones' and the lab units' lists, the
     Mac's own; an iPhone fetches its files itself) and that is not here is downloaded at the commit the record names, one
     at a time, the smallest first, and checked by size and hash. The step covers
     the standing and active lists of automatically scheduled devices.

The daily command waits for a minute of quiet on the timing file and polls during work. The queue must reserve
a separate window for strict exclusion. Downloads use private staging on the blob volume. Only verified files are
linked into the cache. An interrupted transfer starts over. The space check allows two copies plus the larger of
BENCH_PREFETCH_MIN_FREE (50 GB by default) and volume_floors_gb in ops/local-paths.json. After three failures,
--again or a change of content or revision enables another attempt.

Every firing leaves one line in logs/dashboard-job/ledger.tsv (device "model-files"), also when it did nothing.

    python3 scripts/model_files_ahead.py [--until HH:MM] [--dry-run] [--again]
    python3 scripts/model_files_ahead.py check      every file of the lists has its content on record (no network)
    python3 scripts/model_files_ahead.py record     writes the lines the record lacks, from the files models/tracked-models.json follows
"""
import argparse
import collections
import contextlib
import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse

import adb_throttle
import dashboard_job as dj
import measured_files
import model_bits
import model_files
import prefetch_models

KEY = "model-files"                   # the ledger's device column
KEEP_DAYS, TRIES = 14, 3
FREE_FOR_S, POLL_S = 60, 2            # the timing file is empty this long before a download starts; how often it is read
RETRY_S = 600                         # between two tries of one file
SMALL = 32 << 20                      # a changed file up to this size is read for the proposed line's sha256
OK, BUSY, PERSON = 0, 3, 5
VERDICT = {OK: "OK", BUSY: "BUSY", PERSON: "PERSON"}

# what the rows of the lists need from one repo. users: ((device, list, runtime, model id), ...)
Need = collections.namedtuple("Need", "repo patterns primary revision users")
# one file of a need. want: its content (an entry of measured_files), found: measured_files.find's answer
File = collections.namedtuple("File", "repo name revision want found users")

# the download, in a process of its own so that it can be ended at once; its last line is the sha256 of what it got
CHILD = """import hashlib, os, shutil, sys, threading, time
repo, name, revision, cache, force = sys.argv[1:]

# If the parent is killed it cannot stop us at the next timing run or cutoff.
def watch_parent():
    parent = int(os.environ["BENCH_DOWNLOAD_PARENT"])
    while os.getppid() == parent:
        time.sleep(0.1)
    try:
        shutil.rmtree(cache, ignore_errors=True)
    finally:
        os._exit(1)

threading.Thread(target=watch_parent, daemon=True).start()
from huggingface_hub import hf_hub_download
path = hf_hub_download(repo, name, revision=revision, cache_dir=cache, force_download=force == "1")
digest = hashlib.sha256()
with open(path, "rb") as fh:
    for block in iter(lambda: fh.read(1 << 22), b""):
        digest.update(block)
print(digest.hexdigest())
"""


class Stopped(BaseException):
    """The service is terminating. Unwind the active transfer before releasing the lock."""


def stop(signum, frame):
    raise Stopped


class Paused(BaseException):
    """A measurement began, or the time is over: not the file's fault, so not one of its tries."""


class NoPlace(Exception):
    """The disk would fall under the room it keeps, or is not mounted: not one of the file's tries either."""


def out_path(name):
    return os.path.join(dj.LOG_DIR, name)


def write_whole(path, text, over=None):
    """A file is there whole or not at all. With `over`, a look right before the new file takes its place: when the old one
    holds another text by then, it stays, and the answer is False."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + os.path.basename(path))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, 0o644)
    if over is not None:
        with open(path, encoding="utf-8") as fh:
            if fh.read() != over:
                os.unlink(tmp)
                return False
    os.replace(tmp, path)
    return True


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh)
    except FileNotFoundError:
        return default
    if not isinstance(value, type(default)):
        raise ValueError(f"invalid data in {path}")
    return value


# ---------------------------------------------------------------- what the lists need

def scheduled_lists(schedule, key, dev):
    """Include temporary lists while active and retain the standing week."""
    if dev["platform"] == "ddp":
        return {dev["cells"]}
    lists = dj.weekly_files(schedule, dev)
    if dev["platform"] == "android":
        active = dj.standing_or_changed(schedule, datetime.datetime.now())
        current = active["devices"][key]
        if current is not dev:
            lists |= dj.weekly_files(active, current)
    return lists


def needs(schedule, devices=None):
    """[Need] of every list the schedule names for these devices (None: all)."""
    found = collections.defaultdict(set)
    for key, dev in schedule["devices"].items():
        if devices is not None and key not in devices:
            continue
        platform = dj.PLATFORM_TOKEN[dev["platform"]]
        for cells in sorted(scheduled_lists(schedule, key, dev)):
            if platform in ("android", "windows", "linux"):
                rows = dj.part_rows(cells, dev) if platform == "android" else (
                    (c, c["model_id"]) for c in dj.load_cells(Path(dj.ROOT) / cells)
                    if c["platform"] == platform and not c["exclude"] and key not in c["exclude_on"])
                for c, repo in rows:
                    name = c["opts"].get("file")
                    if c["runtime"] == "executorch" or not name or name.startswith(("/", "~")):
                        continue   # a file built here, not one of the Hub
                    revision = c["opts"].get("revision")
                    if platform in ("linux", "windows"):     # the model id may name a folder of its repo
                        parts = repo.split("/")
                        repo, name = "/".join(parts[:2]), "/".join([*parts[2:], name])
                    name = measured_files.hub_name(name, revision)
                    if c["opts"].get("drafter") == "on" and c["opts"].get("drafter-file"):
                        helper = c["opts"]["drafter-file"]
                        found[repo, (helper,), helper, None].add((key, cells, c["runtime"], c["model_id"]))
                    folder = c["runtime"] == "onnxruntime-genai"
                    found[repo, (f"{name}/*",) if folder else (name,), f"{name}/genai_config.json" if folder else name,
                          c["opts"].get("revision")].add((key, cells, c["runtime"], c["model_id"]))
                continue
            extra = dj.device_env(dev, dj.plan_entry(dev, cells)).get("BENCH_EXTRA_CATALOG")   # named from the checkout
            catalog = prefetch_models.catalogs(os.path.join(dj.ROOT, os.path.expanduser(extra)) if extra else None)
            for row in prefetch_models.resolve_rows(Path(dj.ROOT) / cells, platform, catalog):
                if row.target:
                    t = row.target
                    found[t.repo, tuple(t.patterns), t.primary, None if t.revision == "main" else t.revision].add(
                        (key, cells, row.runtime, row.model))
    return [Need(*key, tuple(sorted(users))) for key, users in sorted(found.items(), key=lambda item: str(item[0]))]


def served(schedule):
    """The devices whose runs take their files from this computer, by themselves."""
    return {key for key, dev in schedule["devices"].items()
            if dev["platform"] in ("mac", "android", "ddp") and dev.get("auto") is not False}


def files_of(all_needs):
    """([File], [Need whose content is on no record]) of the needs, each file once with all its users."""
    wanted, unknown = {}, []
    for need in all_needs:
        if need.revision:
            known = {name: entry for name, entry in measured_files.names_at(need.repo, need.revision).items()
                     if prefetch_models.matches(name, need.patterns)}
        else:
            known = {name: entry for (repo, name), entry in measured_files.load_record().items()
                     if repo == need.repo and prefetch_models.matches(name, need.patterns)}
        # a folder of MLX weights without weights on record is not on record
        whole = need.primary in known if need.primary else bool(known)
        try:
            if need.patterns == prefetch_models.MLX_PATTERNS:
                model_bits.mlx_shards(known)
            elif need.primary.endswith("/genai_config.json"):
                whole = whole and need.primary.rsplit("/", 1)[0] + "/model.onnx" in known
            for name in known:
                if name.endswith(".gguf"):
                    model_bits.shard_names(name, known)
        except ValueError:
            whole = False
        if not whole:
            unknown.append(need)
            continue
        for name, entry in known.items():
            key = need.repo, name, entry["sha256"]
            before = wanted.get(key)
            users = set(before[2]) if before else set()
            if before and before[1] is None:   # a main user still needs change notices
                entry, revision = before[:2]
            else:
                revision = need.revision
            wanted[key] = (entry, revision, users.union(need.users))
    return [File(repo, name, revision, entry, measured_files.find(repo, name, sha256=sha, size=entry.get("bytes"),
                                                                   read_bytes=False),
                 tuple(sorted(users))) for (repo, name, sha), (entry, revision, users) in sorted(wanted.items())], unknown


def devices_of(users):
    return ",".join(sorted({user[0] for user in users}))


def named(file):
    return f"{file.repo} {file.name}"


def content_key(file):
    """One content of one file: two repos can hold the same bytes, and a new entry in the record is another content."""
    return f"{named(file)} {file.want['sha256']} {file.revision or file.want['revision']}"


# ---------------------------------------------------------------- the keep list

def local_files(schedule):
    """{path: users} of the model files the phones' rows take from this computer that are not the Hub's: the exports built
    here, and a file= with a path."""
    out = collections.defaultdict(set)
    for key, dev in schedule["devices"].items():
        if dj.PLATFORM_TOKEN[dev["platform"]] != "android":
            continue
        for cells in sorted(scheduled_lists(schedule, key, dev)):
            for c, repo in dj.part_rows(cells, dev):
                name = c["opts"].get("file") or ""
                if c["runtime"] == "executorch" or name.startswith(("/", "~")):
                    for copy in dj.row_copies(c, repo):
                        if copy.local:
                            out[copy.local].add((key, cells, c["runtime"], c["model_id"]))
    return out


def keep_text(files, today, local=()):
    """The keep list: tab-separated, one file a line, after two comment lines and the names of the columns."""
    local = dict(local)
    until = today + datetime.timedelta(days=KEEP_DAYS)
    lines = [f"# model files the lists of the coming two weeks need; written {today} and good until {until}",
             "# leave alone: the cache's entry (`path`), the file with its bytes (`bytes_path`) and every link between them",
             "path\tbytes_path\tbytes\tsha256\trepo\tfile\tdevices\tuntil"]
    for f in files:
        # another version, or a link to nothing, is not what the lists need
        link = f.found.link if f.found.state not in (measured_files.OTHER, measured_files.ABSENT) else "-"
        real = os.path.realpath(link) if link != "-" else "-"
        lines.append("\t".join([link, real, str(f.want.get("bytes") or ""), f.want["sha256"], f.repo, f.name,
                                devices_of(f.users), str(until)]))
    for path, users in sorted(local.items()):
        there = os.path.exists(path)
        lines.append("\t".join([path, os.path.realpath(path), str(os.path.getsize(path)) if os.path.isfile(path) else "", "",
                                "-", os.path.basename(path) if there else "not here", devices_of(users), str(until)]))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the news

def blob_id(data):
    """The git id the Hub names a small file by."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def git_blob_id(path):
    with open(path, "rb") as fh:
        return blob_id(fh.read())


def differs(file, tag):
    """Whether the Hub's content (`tag`: a sha256, or a small file's git id) is another one than the measured; None when
    neither the record nor this computer can tell."""
    if measured_files.is_sha256(tag):
        return tag != file.want["sha256"]
    if file.want.get("git_id"):
        return tag != file.want["git_id"]
    return git_blob_id(file.found.path) != tag if file.found.path and file.want["bytes"] <= SMALL else None


def read_small(api, repo, name, revision, size):
    """The sha256 of a small file on the Hub, None when it cannot be read; it goes to a temp folder, not the cache."""
    with tempfile.TemporaryDirectory() as folder:
        try:
            check_room(folder, 2 * size)
            path = api.hf_hub_download(repo, name, revision=revision, local_dir=folder, cache_dir=folder)
            return measured_files.sha256_of(path) if os.stat(path).st_size == size else None
        except Exception:  # noqa: BLE001 — the line then carries the git id alone
            return None


def hub_changes(files, all_needs, unknown, api, today, until=None):
    """([proposed line], [what could not be asked], whether the Hub answered at all) from the Hub's main of every repo."""
    stamp = timing_stamp()
    proposed, unasked = [], []
    by_repo = collections.defaultdict(list)
    for f in files:
        if not f.revision:           # a row that names its commit measures that commit
            by_repo[f.repo].append(f)
    for need in unknown:
        by_repo.setdefault(need.repo, [])
    for repo, own in sorted(by_repo.items()):
        guard(until, stamp)
        try:
            info = api.model_info(repo, files_metadata=True)
        except Exception as e:  # noqa: BLE001 — gone, gated or no network: the measured files stay as they are
            unasked.append(f"{repo} ({type(e).__name__})")
            continue
        now = {s.rfilename: s for s in info.siblings}

        def tag(s):
            return getattr(getattr(s, "lfs", None), "sha256", None) or getattr(s, "blob_id", None)

        changed = {f.name: f for f in own if f.name not in now or differs(f, tag(now[f.name])) is not False}
        # a list's file with no line, or a file that came to an MLX folder: the app loads every file of its patterns
        new = {name: need for need in all_needs if need.repo == repo and not need.revision
               and (need in unknown or need.patterns == prefetch_models.MLX_PATTERNS) for name in now
               if prefetch_models.matches(name, need.patterns) and not measured_files.recorded(repo, name)}
        for name in sorted({*changed, *new}):
            f, s = changed.get(name), now.get(name)
            when = None
            if s is not None:
                guard(until, stamp)
                try:
                    commit = api.get_paths_info(repo, [name], expand=True)[0].last_commit
                    when = str(commit.date)[:10]
                except Exception:  # noqa: BLE001 — the date is a help, not a condition
                    pass
            users = f.users if f else new[name].users
            sha = getattr(getattr(s, "lfs", None), "sha256", None)
            git_id = None if sha or s is None else tag(s)
            if git_id and s.size and 0 < s.size <= SMALL:
                guard(until, stamp)
                sha = read_small(api, repo, name, info.sha, s.size)
            if f and sha == f.want["sha256"]:
                continue
            proposed.append({"repo": repo, "file": name, "sha256": sha, **({"git_id": git_id} if git_id else {}),
                             "bytes": s and s.size, "since": str(today), "revision": info.sha,
                             "replaces": f.want["sha256"] if f else None, "changed_on_hub": when,
                             "rows": sorted({" ".join((u[0], u[2], u[3])) for u in users})})
    return proposed, unasked, not by_repo or len(unasked) < len(by_repo)


def change_words(p):
    if p["replaces"] is None:
        return f"{p['repo']} {p['file']}: on a list and not in models/measured-files.json"
    new = p["sha256"] or p.get("git_id")
    return (f"{p['repo']} {p['file']}: " + (f"{p['replaces'][:8]} is {new[:8]} on the Hub now" if new else
                                            f"{p['replaces'][:8]} is gone from the Hub")
            + (f", since {p['changed_on_hub']}" if p["changed_on_hub"] else "")
            + f"; {len(p['rows'])} rows, {','.join(sorted({r.split()[0] for r in p['rows']}))}; "
            + "the old one stays measured by pinned readers only. Apple apps can follow main")


# ---------------------------------------------------------------- the fetch

def measuring():
    """Whether a measurement runs on this computer: its timing file holds a line whose process, if it names one, lives."""
    path = dj.timing_run_file()
    return bool(path) and adb_throttle.TimingRun(path).on()


def timing_stamp():
    """Catch a short run that both starts and ends between two polls."""
    path = dj.timing_run_file()
    if not path:
        return None
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        with open(path, "rb") as fh:
            fh.read(1)
        return info.st_ino, info.st_mtime_ns, info.st_ctime_ns
    except OSError as exc:
        raise RuntimeError(f"cannot read mac_timing_lock {path}: {exc}") from exc


def guard(until, stamp):
    if (until is not None and time.time() >= until) or measuring() or timing_stamp() != stamp:
        raise Paused


def wait_quiet(until, timing_file=None):
    """Observe a full quiet interval. An intervening write starts the clock over."""
    quiet_since, stamp = None, None
    while True:
        now = time.monotonic()
        if until is not None and time.time() >= until:
            raise Paused
        current = timing_stamp()
        if timing_file is not None and dj.timing_run_file() != timing_file:
            raise ValueError("mac_timing_lock changed during the run")
        if measuring():
            quiet_since = None
        elif quiet_since is None or current != stamp:
            quiet_since, stamp = now, current
        if quiet_since is not None and now - quiet_since >= FREE_FOR_S:
            guard(until, stamp)
            return stamp
        time.sleep(POLL_S if until is None else min(POLL_S, max(0, until - time.time())))


@contextlib.contextmanager
def watch_news(until, stamp):
    """Interrupt even a blocked Hub call on the main thread of the daily command."""
    end = time.monotonic() + 1800

    def poll(*_):
        if time.monotonic() >= end:
            raise Paused
        guard(until, stamp)

    previous = signal.signal(signal.SIGALRM, poll)
    try:
        first = POLL_S if until is None else max(0.001, min(POLL_S, until - time.time()))
        signal.setitimer(signal.ITIMER_REAL, first, POLL_S)
        poll()
        yield
        poll()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def bytes_dir(repo):
    """Resolve the repository too, even before its first blob exists."""
    return os.path.realpath(os.path.join(measured_files.repo_dir(repo), "blobs"))


def floor_bytes(path):
    """The room the volume of `path` keeps."""
    floors = read_json(dj.LOCAL_PATHS, {}).get("volume_floors_gb") or {}
    real = os.path.realpath(path)
    mounts = [m for m in floors if real == m.rstrip("/") or real.startswith(m.rstrip("/") + "/")]
    own = float(floors[max(mounts, key=len)]) * 1e9 if mounts else 0
    return max(prefetch_models.MIN_FREE, own)


def check_room(path, more):
    free, keep = shutil.disk_usage(prefetch_models.existing_ancestor(Path(path))).free, floor_bytes(path)
    if free - more < keep:
        raise NoPlace(f"{more / 1e9:.1f} GB more would leave less than the {keep / 1e9:g} GB its disk keeps "
                      f"({free / 1e9:.1f} GB free)")


def file_stamp(path):
    info = os.stat(path)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def verified(path, entry, until, stamp):
    """Read the actual bytes and reject a link or file changed during the read."""
    if os.path.realpath(path).endswith(".incomplete"):
        return False
    before = os.stat(path)
    if not stat.S_ISREG(before.st_mode) or before.st_size != entry["bytes"]:
        return False
    digest = hashlib.sha256()
    git = hashlib.sha1(b"blob %d\0" % before.st_size) if entry.get("git_id") else None
    with open(path, "rb") as fh:
        last = 0
        while True:
            if time.monotonic() >= last:
                guard(until, stamp)
                last = time.monotonic() + POLL_S
            block = fh.read(4 << 20)
            if not block:
                break
            digest.update(block)
            if git:
                git.update(block)
    after = os.stat(path)
    guard(until, stamp)
    return (os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns
            and before.st_mtime_ns == after.st_mtime_ns and digest.hexdigest() == entry["sha256"]
            and (not git or git.hexdigest() == entry["git_id"]))


def download(file, until, log, stamp):
    """Only private files may be written by the Hub. Publish whole files with exclusive links."""
    if file.found.state == measured_files.AWAY:
        raise NoPlace(file.found.why)
    size = file.want["bytes"]
    revision = file.revision or file.want["revision"]
    folder = Path(bytes_dir(file.repo))
    snapshots = Path(measured_files.repo_dir(file.repo)) / "snapshots"
    dest = snapshots / revision / file.name
    for directory in (folder, dest.parent):
        volume = measured_files.missing_volume(str(directory))
        if volume:
            raise NoPlace(f"its repo's files are on {volume}, a disk that is not mounted")
        check_room(str(directory), 0)
    check_room(str(folder), size * 2)
    folder.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")}
    with tempfile.TemporaryDirectory(dir=folder, prefix=".ahead-") as stage:
        env.update(HF_HUB_DISABLE_XET="1", HF_HUB_DISABLE_PROGRESS_BARS="1", HF_HUB_CACHE=stage,
                   HUGGINGFACE_HUB_CACHE=stage, HF_XET_CACHE=os.path.join(stage, "xet"), TMPDIR=stage)
        args = [sys.executable, "-c", CHILD, file.repo, file.name, revision, stage,
                "1" if file.found.state == measured_files.CUT else "0"]
        end = time.monotonic() + prefetch_models.GRACE + size / prefetch_models.SLOWEST
        guard(until, stamp)
        env["BENCH_DOWNLOAD_PARENT"] = str(os.getpid())
        # Keep the firing exclusive until the worker stops, even after SIGKILL.
        lock = dj._LOCKS.get(".job.lock.model-files")
        child = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, text=True,
                                 pass_fds=(lock.fileno(),) if lock else ())
        try:
            while True:
                guard(until, stamp)
                if time.monotonic() >= end:
                    raise RuntimeError("download timed out")
                try:
                    remaining = min(POLL_S, end - time.monotonic())
                    if until is not None:
                        remaining = min(remaining, until - time.time())
                    out, _ = child.communicate(timeout=max(0.001, remaining))
                    break
                except subprocess.TimeoutExpired:
                    guard(until, stamp)
                    staged = 0
                    for part in Path(stage).rglob("*"):
                        try:
                            info = part.lstat()
                        except FileNotFoundError:   # a partial file just became a whole one
                            continue
                        if stat.S_ISREG(info.st_mode):
                            staged += info.st_size
                    check_room(str(folder), max(0, 2 * size - staged))
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            child.stdout.close()
        guard(until, stamp)
        if child.returncode:
            raise RuntimeError(f"the download ended with {child.returncode}: {last_line(log)}")
        source = (Path(measured_files.repo_dir(file.repo, stage)) / "snapshots" / revision / file.name).resolve()
        if Path(stage).resolve() not in source.parents or not source.is_file():
            raise RuntimeError("no file in the private cache")
        got = out.split()[-1] if out.split() else ""
        if got != file.want["sha256"] or not verified(source, file.want, until, stamp):
            check_room(str(folder), 0)
            try:
                os.link(source, folder / (file.want["sha256"] + ".other-bytes"))
            except FileExistsError:
                pass
            raise RuntimeError(f"what came has sha256 {got[:8]}… or wrong size, expected {file.want['sha256'][:8]}…")
        blob = folder / (file.want.get("git_id") or file.want["sha256"])
        check_room(str(folder), 0)
        guard(until, stamp)
        try:
            os.link(source, blob)
        except FileExistsError:
            if not verified(blob, file.want, until, stamp):
                raise NoPlace(f"existing blob differs, left untouched: {blob}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        guard(until, stamp)
        try:
            dest.symlink_to(os.path.relpath(blob, dest.parent))
        except FileExistsError:
            if not verified(dest, file.want, until, stamp):
                raise NoPlace(f"existing snapshot differs, left untouched: {dest}")
        if not dest.is_file() or dest.stat().st_size != size:
            raise RuntimeError("snapshot disappeared or changed during publication")


def last_line(log):
    try:
        with open(log.name, encoding="utf-8", errors="replace") as fh:
            lines = [line.strip() for line in fh if line.strip()]
        return lines[-1][:300] if lines else "no word"
    except OSError:
        return "no word"


def pins():
    return tuple(file_stamp(path) if os.path.exists(path) else None for path in
                 (measured_files.RECORD, measured_files.TRACKED, measured_files.RECIPES))


def fetch(missing, state, until, log, checked, record, timing_file):
    """Fetch the missing files -> ([fetched], [(file, why)] still missing, whether a measurement or the time stopped it).
    TRIES passes at most: a file's tries are counted in `state` over all firings."""
    fetched, why = [], {}
    order = sorted(missing, key=lambda f: (f.want.get("bytes") or 0, f.repo, f.name))
    for f in order:
        given_up = state["tries"].get(content_key(f), {})
        if given_up.get("count", 0) >= TRIES:
            why[content_key(f)] = f"{TRIES} tries: {given_up['why']}"
    again = [f for f in order if content_key(f) not in why]
    while again:
        now, again = again, []
        for f in now:
            key = content_key(f)
            try:
                while True:
                    stamp = wait_quiet(until, timing_file)
                    if record != pins():
                        raise ValueError("the measured files changed during the run")
                    try:
                        download(f, until, log, stamp)
                        break
                    except Paused:
                        if until is not None and time.time() >= until:
                            raise
                path = Path(measured_files.repo_dir(f.repo)) / "snapshots" / (f.revision or f.want["revision"]) / f.name
                checked[key] = (path, file_stamp(path))
                fetched.append(f)
                state["tries"].pop(key, None)
            except Paused:
                return fetched, [(g, why.get(content_key(g), "")) for g in order if g not in fetched], True
            except NoPlace as e:
                why[key] = str(e)
            except (OSError, RuntimeError) as e:
                count = state["tries"].get(key, {}).get("count", 0) + 1
                state["tries"][key] = {"count": count, "why": str(e), "file": named(f), "last": time.strftime("%F %T")}
                if count < TRIES:
                    again.append(f)
                else:
                    why[key] = f"{TRIES} tries: {e}"
            save_state(state)
        if again:
            time.sleep(RETRY_S if until is None else min(RETRY_S, max(0, until - time.time())))
    return fetched, [(f, why[content_key(f)]) for f in order if f not in fetched], False


# ---------------------------------------------------------------- one firing

def load_state():
    state = read_json(out_path("model-files-state.json"), {})
    return {"tries": dict(state.get("tries") or {}), "said": dict(state.get("said") or {})}


def save_state(state):
    write_whole(out_path("model-files-state.json"), json.dumps(state, indent=1, sort_keys=True) + "\n")


def once(state, kind, words, today):
    """Of {key: words}, those not said before under `kind`, and how many were; what is over is forgotten."""
    said = state["said"].get(kind) or {}
    fresh = [text for key, text in sorted(words.items()) if key not in said]
    state["said"][kind] = {key: said.get(key, str(today)) for key in words}
    return fresh, len(words) - len(fresh)


def report(title, fresh, before):
    out = [f"{title}: {'; '.join(fresh)}"] if fresh else []
    return out + ([f"{title}, told before: {before}"] if before else [])


def deadline(text, now):
    """The first HH:MM after `now`, as a time.time."""
    end = datetime.datetime.combine(now.date(), datetime.time.fromisoformat(text))
    return (end if end > now else end + datetime.timedelta(days=1)).timestamp()


def run(args, api=None):
    """One firing -> (exit code, the words of its ledger line)."""
    today = datetime.date.today()
    with open(args.schedule, encoding="utf-8") as fh:
        schedule = json.load(fh)
    dj.register_devices(schedule)
    now = datetime.datetime.now()
    until = deadline(args.until, now) if args.until else time.time() + 4 * 3600
    if args.until and datetime.datetime.fromtimestamp(until).date() != now.date():
        until = now.timestamp()
    record = pins()
    faults = record_faults(measured_files.RECORD) if os.path.isfile(measured_files.RECORD) else []
    if faults:
        return PERSON, faults[0]
    all_needs = needs(schedule)
    files, unknown = files_of(all_needs)
    keys = served(schedule)
    here = [f for f in files if any(u[0] in keys for u in f.users)]
    missing = [f for f in here if f.found.path is None]
    size = sum(f.want.get("bytes") or 0 for f in missing) / 1e9
    if args.dry_run:
        missing.extend(f for f in here if f.found.state == measured_files.UNREAD)
        size = sum(f.want["bytes"] for f in missing) / 1e9
        for f in missing:
            print(f"{named(f)}\t{(f.want.get('bytes') or 0) / 1e9:.2f} GB\t{f.found.state}\t{devices_of(f.users)}")
        for need in unknown:
            print(f"{need.repo} {' '.join(need.patterns)}\tnot on record\t{devices_of(need.users)}")
        return PERSON if unknown else OK, f"dry run: {len(missing)} of {len(here)} files missing or unverified, {size:.1f} GB"
    local = local_files(schedule)
    write_whole(out_path("model-files-keep.tsv"), keep_text(files, today, local))
    state = load_state()
    if args.again:
        state["tries"] = {}
    words = []
    timing_file = dj.timing_run_file()
    if not timing_file and not args.no_timing_here:
        return PERSON, (f"{len(missing)} of {len(here)} files not here ({size:.1f} GB) and none fetched: no mac_timing_lock in "
                        "ops/local-paths.json, so a measurement on this computer could not be seen")
    code = PERSON if unknown else OK
    if unknown:
        words.append("missing record for " + ", ".join(n.repo + " " + n.primary for n in unknown))
    try:
        stamp = wait_quiet(until, timing_file)
        if api is None:
            from huggingface_hub import HfApi
            api = HfApi()
        checked = {}
        for f in here:
            if f.found.path:
                before = file_stamp(f.found.path)
                if verified(f.found.path, f.want, until, stamp):
                    checked[content_key(f)] = (f.found.path, before)
                else:
                    missing.append(f)
        with watch_news(until, stamp):
            proposed, unasked, answered = hub_changes(files, all_needs, unknown, api, today, until)
        if not answered:   # no network is no file's fault: nothing is tried, and what was proposed before stays
            return BUSY, (f"{len(here) - len(missing)} of {len(here)} files here; the Hub did not answer, so nothing was "
                          f"compared or fetched ({unasked[0]})")
        write_whole(out_path("model-files-proposed.json"), json.dumps({
            "_about": "Lines models/measured-files.json could take: what the Hub has now where it is not what is measured, and "
                      "files on a list with no line yet. `since` is the day it would be measured from; replaces, "
                      "changed_on_hub and rows are for the reader and stay out of the record. A line with git_id and no "
                      "sha256 needs the file read once. Written new at every firing.",
            "files": proposed}, indent=1) + "\n")
        fresh, before = once(state, "changed", {f"{p['repo']} {p['file']} {p['sha256'] or p.get('git_id')}": change_words(p)
                                                for p in proposed}, today)
        words += report("changed on the Hub", fresh, before)
        if unasked:
            code = PERSON
            words.append(f"not asked: {', '.join(unasked)}")
        if fresh:
            code = PERSON
    except Paused:
        words.append("the Hub was not asked for changes: a measurement ran, or the time was over")
        words.append(f"{len(missing)} still to fetch")
        return BUSY, "; ".join(words)
    os.makedirs(dj.LOG_DIR, exist_ok=True)
    with open(out_path("model-files-download.log"), "w", encoding="utf-8") as log:
        fetched, left, stopped = fetch(missing, state, until, log, checked, record, timing_file)
    if fetched:
        words.append(f"fetched {len(fetched)} ({sum(f.want['bytes'] for f in fetched) / 1e9:.1f} GB)"
                     + (": " + ", ".join(named(f) for f in fetched) if len(fetched) <= 5 else ""))
        files, _ = files_of(needs(schedule))
        write_whole(out_path("model-files-keep.tsv"), keep_text(files, today, local))
    for f in here:
        path, before = checked.get(content_key(f), (None, None))
        if before and before != file_stamp(path):
            left.append((f, "cache changed after verification"))
    if record != pins():
        code = PERSON
        words.append("the measured files changed during the run")
    if stopped:
        words.append(f"{len(left)} still to fetch: a measurement ran, or the time was over")
        code = code or BUSY
    fresh, before = once(state, "missing", {content_key(f): f"{named(f)} for {devices_of(f.users)}: {why}"
                                            for f, why in left if why}, today)
    words += report("not here, and a person is needed", fresh, before)
    if fresh or before:
        code = PERSON
    save_state(state)
    return code, "; ".join([f"{len(here) - len(left)} of {len(here)} files here"] + words)


def record_faults(path):
    """What is wrong with the lines of the record: a value that is missing or no hash, a file with two lines of one date."""
    with open(path, encoding="utf-8") as fh:
        entries = json.load(fh)["files"]
    faults, seen = [], set()
    for e in entries:
        what = f"{e.get('repo')} {e.get('file')} since {e.get('since')}"
        faults += [f"{what}: no {key}" for key in ("repo", "file", "sha256", "bytes", "since", "revision") if not e.get(key)]
        if type(e.get("bytes")) is not int or e["bytes"] <= 0:
            faults.append(f"{what}: invalid size")
        if not re.fullmatch("[0-9a-f]{40}", str(e.get("revision") or "")):
            faults.append(f"{what}: invalid revision")
        if e.get("git_id") and not re.fullmatch("[0-9a-f]{40}", e["git_id"]):
            faults.append(f"{what}: invalid git id")
        if any(part in ("", ".", "..") for part in str(e.get("file")).split("/")):
            faults.append(f"{what}: invalid path")
        if e.get("sha256") and not measured_files.is_sha256(e["sha256"]):
            faults.append(f"{what}: {e['sha256']} is no sha256")
        try:
            datetime.date.fromisoformat(str(e.get("since")))
        except ValueError:
            faults.append(f"{what}: not a date")
        key = e.get("repo"), e.get("file"), e.get("since")
        if key in seen:
            faults.append(f"{what}: two lines of one date, so nothing says which is measured")
        seen.add(key)
    return faults


def followed(need):
    """The file or folder of a need as models/tracked-models.json follows it; None when no model there has it."""
    name = "" if need.patterns == prefetch_models.MLX_PATTERNS else need.primary
    with open(measured_files.TRACKED, encoding="utf-8") as fh:
        models = json.load(fh)["models"]
    return next((f for m in models for f in m["files"]
                 if (f["repo"], f["file"]) == (need.repo, name) and need.revision in (None, f["revision"])), None)


def lines_for(need, today):
    """The record's lines for a need: the content that models/tracked-models.json follows, at its commit. The Hub is asked for the
    files of a folder and the parts of a split file only. ValueError: why there are none."""
    f = followed(need)
    if f is None:
        raise ValueError("models/tracked-models.json follows no such file")
    repo, commit = f["repo"], f["revision"]
    if f["file"] and f["shards"] == 1:
        files = {f["file"]: {"size": f["bytes"], "sha256": f["sha256"]}}
    else:
        _, weights, listing = model_files.weight_files(repo, f["file"], commit)
        files = {name: about for name, about in listing.items() if name in weights or prefetch_models.matches(name, need.patterns)}
        for name, about in files.items():
            if not about["size"]:       # a line of the record has a size
                raise ValueError(f"{name} is empty")
            if not about["sha256"]:     # a small file: the Hub names it by its git id
                with model_bits.open_hub(f"{model_bits.HUB}/{repo}/resolve/{commit}/{urllib.parse.quote(name)}") as answer:
                    data = answer.read()
                if len(data) != about["size"]:
                    raise ValueError(f"{name} came with {len(data)} bytes of its {about['size']}")
                about.update(sha256=hashlib.sha256(data).hexdigest(), git_id=blob_id(data))
        if model_files.identity(repo, commit, weights, listing)["sha256"] != f["sha256"]:
            raise ValueError(f"the files at {commit} are not the ones models/tracked-models.json follows")
        gone = [name for other, name in measured_files.load_record() if other == repo and name not in files
                and prefetch_models.matches(name, need.patterns)]
        if gone and not need.revision:
            raise ValueError(f"{', '.join(gone)}: on record, and not among the files at {commit}")
    return [{"repo": repo, "file": name, "sha256": about["sha256"], "bytes": about["size"], "since": str(today), "revision": commit,
             **({"git_id": about["git_id"]} if "git_id" in about else {}), "from": "content pin only"}
            for name, about in sorted(files.items())]


def record(schedule_path, dry_run=False):
    """Append to models/measured-files.json the lines that the lists need and it lacks. A line that is there stays as it is: a file
    or folder with another content or commit under one of its names gets no line at all, a person chooses. When the
    record has changed by the time these lines are to be written, they are chosen again. 1 when one is still missing."""
    with open(schedule_path, encoding="utf-8") as fh:
        schedule = json.load(fh)
    dj.register_devices(schedule)
    with open(measured_files.RECORD, encoding="utf-8") as fh:       # before every other look at it
        before = fh.read()
    if record_faults(measured_files.RECORD):
        return check(schedule_path)
    unknown = files_of(needs(schedule))[1]
    have, today, new = measured_files.load_record(), datetime.datetime.now(datetime.timezone.utc).date(), {}
    for need in sorted(unknown, key=lambda need: bool(need.revision)):     # the newest line counts for a row that names no commit
        lines = {}
        try:
            for e in lines_for(need, today):
                key = e["repo"], e["file"]
                old = new.get(key) or have.get(key)
                if old and old["sha256"] != e["sha256"]:
                    raise ValueError(f"{e['file']} is on record with another content since {old['since']}")
                if old and need.revision and old["revision"] != e["revision"] and old["since"] >= e["since"]:
                    raise ValueError(f"{e['file']} is on record at another commit since {old['since']}")
                if not old or need.revision and old["revision"] != e["revision"]:
                    lines[key] = e
        except (OSError, http.client.HTTPException, KeyError, ValueError) as e:
            print(f"models/measured-files.json: no line written for {need.repo} {need.primary}: {e or type(e).__name__}")
            continue
        new.update(lines)
    if new:
        print(f"models/measured-files.json: {len(new)} lines{' to write' * dry_run} for {', '.join(sorted({repo for repo, _ in new}))}")
    if new and not dry_run:
        book = json.loads(before)
        book["files"] += new.values()
        about = "".join(f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)},\n" for k, v in book.items() if k != "files")
        if not write_whole(measured_files.RECORD, "{\n" + about + ' "files": [\n' + ",\n".join(
                "  " + json.dumps(e, ensure_ascii=False) for e in book["files"]) + "\n ]\n}\n", over=before):
            print("models/measured-files.json: changed meanwhile, nothing written. Choosing the lines again")
            return record(schedule_path)
    return check(schedule_path, quiet=True) if unknown else 0


def check(schedule_path, quiet=False):
    """The lines of the lists whose content no record names, and the faults of the record; 1 when there are any."""
    with open(schedule_path, encoding="utf-8") as fh:
        schedule = json.load(fh)
    dj.register_devices(schedule)
    faults = record_faults(measured_files.RECORD)
    if faults:
        for fault in faults:
            print(f"models/measured-files.json: {fault}")
        return 1
    all_needs = needs(schedule)
    files, unknown = files_of(all_needs)
    for need in unknown:
        print(f"no content on record: {need.repo} {' '.join(need.patterns)}"
              + (f" at {need.revision}" if need.revision else "")
              + f" ({need.users[0][1]}, {devices_of(need.users)}): add its line to models/measured-files.json")
    if not quiet:
        print(f"{len(all_needs) - len(unknown)} of {len(all_needs)} model files and folders of the lists are on record "
              f"({len(files)} files)")
    return 1 if unknown else 0


def main(argv=None, api=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", nargs="?", choices=["daily", "check", "record"], default="daily")
    parser.add_argument("--schedule", default=dj.SCHEDULE)
    parser.add_argument("--until", metavar="HH:MM", help="start nothing after this local time, and end a download that runs")
    parser.add_argument("--dry-run", action="store_true", help="print what is missing; write and fetch nothing")
    parser.add_argument("--again", action="store_true", help="try the files again that were given up")
    parser.add_argument("--no-timing-here", action="store_true", help="this computer measures nothing: wait for no timing file")
    args = parser.parse_args(argv)
    if args.what != "daily":
        return check(args.schedule) if args.what == "check" else record(args.schedule, args.dry_run)
    if args.dry_run:
        code, words = run(args, api)
        print(words)
        return code
    started = datetime.datetime.now()
    holder = dj._try_lock(".job.lock.model-files")
    if holder:
        code, words = BUSY, f"another firing of this step runs (pid {holder})"
    else:
        previous = signal.signal(signal.SIGTERM, stop)
        try:
            code, words = run(args, api)
        except (Stopped, KeyboardInterrupt):
            code, words = BUSY, "interrupted"
        except Exception as e:  # noqa: BLE001 — the line in the ledger is owed whatever happened
            code, words = PERSON, f"the step itself failed: {type(e).__name__}: {e}"
        finally:
            signal.signal(signal.SIGTERM, previous)
            dj._unlock(".job.lock.model-files")
    ended = datetime.datetime.now()
    words = dj.one_line(words, 4000)
    dj.ledger({"started": started.strftime("%F %T"), "ended": ended.strftime("%F %T"), "device": KEY, "campaign": "",
               "verdict": VERDICT[code], "reason": words, "exit": code,
               "minutes": round((ended - started).total_seconds() / 60, 1), "attempt": 1})
    print(f"{VERDICT[code]}: {words}")
    return code


if __name__ == "__main__":
    sys.exit(main())
