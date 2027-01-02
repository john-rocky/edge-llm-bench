"""Count a list on a free Windows PC, or read its checked records."""
import argparse
from collections import Counter
import contextlib
from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

if os.name == "nt":
    sys.path.insert(0, str(Path(__file__).parent / "lib/windows"))
from bench_common import file_check
from windows_answer_files import answers, History, linux, LOW, RETRY, STALLED, VERSION, WAIT, maths, plain, problem
import windows_pc

sys.path.insert(0, str(maths.ROOT))
from android.bench import parsers

CHILD = Path(__file__).resolve().with_name("windows_answer_child.py")
POLL, VERIFY, STALL, PROBE = 5, 150, 600, 30
LEASE = 15  # seconds without a word from the clock computer: the two clocks can differ, and a busy computer can be late
DOWNLOAD_STALL = 120
WATCH = 10  # Nine seconds of silence and one poll in the Linux watcher.
GIB = 2 ** 30
PROOF = 1  # Only resume replies checked under this rule.


class Stop(Exception):
    pass


def card(wait=2):
    """Bytes used on the one NVIDIA card. The reading before launch is subtracted. A card at rest takes more than two seconds to answer first."""
    try:
        out = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                      timeout=wait, stderr=subprocess.DEVNULL)
        return int(out.strip()) * 2 ** 20
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def llama_on_card(text):
    """CPU buffers can appear alongside the card's. Wait for all three CUDA lines."""
    devices = re.findall(r"\busing device (\S+) \(", text)
    layers = re.findall(r"\boffloaded (\d+)/(\d+) layers to GPU", text)
    buffers = re.findall(r"\b(\w+) model buffer size =\s*(\d+(?:\.\d+)?) MiB", text)
    if any(d != "CUDA0" for d in devices) or any(int(n) == 0 or n != total for n, total in layers):
        return False
    if any(d != "CUDA0" and not d.startswith(("CPU", "CUDA_Host")) for d, _ in buffers):
        return False
    if devices and layers and any(d == "CUDA0" and float(n) > 0 for d, n in buffers):
        return True
    return None


def on_card(runtime, text):
    """True for GPU use, False for contrary evidence, None while the log is incomplete."""
    if runtime == "llama.cpp":
        return llama_on_card(text)
    if runtime == "litert-lm":
        # A GPU launch can still use the CPU for embedding lookups.
        delegates = [m for m in parsers.RE_SIDE_DELEGATE.finditer(text) if "embedder" not in m[0]]
        adapters = re.findall(r"Selected adapter: ([^\r\n]+)", text)
        backends = re.findall(r"(?:executor_settings:|choose) backend: (\w+)", text.lower())
        if (any(m[1] in parsers.CPU_DELEGATES or m[1] == "DispatchDelegate" for m in delegates)
                or any(not name.startswith("NVIDIA ") and not "NVIDIA ".startswith(name) for name in adapters)
                or any(not "gpu".startswith(b) for b in backends)):
            return False
        if any("NVIDIA ".startswith(name) for name in adapters):
            return None
        decoder = any(m[1] in ("LITERT_CL", "LITERT_WEBGPU") and "(decode" in m[0] for m in delegates)
        if adapters or "gpu" in backends or decoder:
            return True
    elif devices := re.findall(r"MLX device: (\w+)", text):
        if any(not "gpu".startswith(d) for d in devices):
            return False
        if "gpu" in devices:
            return True
    return None


def gpu_ready(f, plan, baseline, ready=True):
    log = plan.with_suffix(".log").read_text(encoding="utf-8", errors="replace")
    decision = on_card(f["runtime"], log)
    if not ready:
        return False if decision is False else None
    if decision is not None or f["runtime"] == "llama.cpp":
        return decision
    used = card()
    if used is None:
        raise Stop("cannot read GPU memory")
    return True if used - baseline >= .75 * f["bytes"] else None


def markers(*sources):
    return [(name, Path(os.path.abspath(path))) for name in ("hold", "busy_file", "active_dir")
            for source in sources if (path := source.get(name))]


def occupied(paths):
    for name, path in paths:
        try:
            if name == "active_dir":
                if any(path.iterdir()):
                    return "active folder"
            else:
                path.lstat()
                return name
        except FileNotFoundError:
            # A missing marker is clear. A configured directory must be readable.
            if name == "active_dir":
                return "PC in use"
        except (OSError, ValueError):
            return "PC in use"
    return ""


def command(action, plan, distro, private):
    if action == "memory":
        return ["wsl.exe", "-d", distro, "--exec", "cat", "/proc/meminfo"]
    if distro and action != "fetch":
        script = Path(os.path.relpath(CHILD, plan.parent)).as_posix()
        return ["wsl.exe", "-d", distro, "--cd", str(plan.parent), "--exec",
                "env", *(k + "=" + v for k, v in private.get("wsl_env", {}).items()),
                private.get("wsl_python", "python3"), "-B", "-X", "utf8", script, action, plan.name]
    return [private.get("python", sys.executable), "-B", "-X", "utf8", str(CHILD), action, str(plan)]


class Queue:
    def __init__(self, work, job, options=None):
        self.work, self.job = work, job
        self.markers = markers(job, options or {})
        self.settings = job["settings"]
        self.limit = self.settings["max_gb"] * 1e9
        self.floor = self.settings["free_disk_gib"] * GIB
        self.results = work / "records"
        self.waiting = Counter()
        self.children = {}
        self.transfers = {}
        self.wsl = set()
        self.watch_until = 0
        self.ahead = None
        self.reason = ""
        self.unavailable = {}
        self.done = set()
        self.partners = {}
        self.completed = self.already = 0
        self.lease = None
        self.stopped = ""

    @cached_property
    def history(self):
        return History(self.work)

    @cached_property
    def known(self):
        return maths.known_files(maths.ROOT)

    @cached_property
    def names(self):
        return maths.known_names(maths.ROOT)

    def listen(self, stream):
        """The hold is on the clock computer. Silence gives the PC back too."""
        self.lease = 0
        first = threading.Event()

        def read():
            try:
                for line in stream:
                    self.lease = float(line)
                    first.set()
            finally:
                self.lease = 0
                first.set()
        threading.Thread(target=read, daemon=True).start()
        first.wait(5)

    def check(self):
        if self.stopped:
            raise Stop(self.stopped)
        now = time.time()
        self.tick = time.monotonic()
        if not self.job["start"] <= now < self.job["until"]:
            self.stopped = "outside the window"
        elif self.lease == 0:
            self.stopped = "hold or lost connection"
        elif self.lease is not None and not -5 <= now - self.lease < LEASE:
            self.stopped = "no word from the clock computer"
        else:
            self.stopped = occupied(self.markers)
        if self.stopped:
            raise Stop(self.stopped)
        for child in list(self.children):
            if child.poll() is None:
                if child in self.transfers:
                    self.check_download(child)
                with contextlib.suppress(OSError):
                    child.stdin.write(b".")
                    child.stdin.flush()

    def pause(self, limit=POLL):
        until = self.job["until"]
        if self.lease is not None:
            until = min(until, self.lease + LEASE)
        time.sleep(max(0, min(self.tick + min(limit, POLL) - time.monotonic(), until - time.time())))
        self.check()

    def distro(self, f):
        return self.job.get("wsl_distro") if f["runtime"] == "mlx-swift" else None

    def version(self, f):
        return self.settings["versions"][f["runtime"]]

    def ready(self, f):
        why = f.get("waiting") or answers.nowhere(f)
        if not why and f["owner"] not in ("windows", "wsl"):
            why = "assigned to Linux"
        if not why and f["runtime"] == "mlx-swift" and not self.distro(f):
            why = "no WSL distribution"
        if not why and not 0 < f["bytes"] <= self.limit:
            why = "size limit"
        if not why and (f["sha256"] not in self.known or f["ref"] not in self.names):
            why = "missing public pin"
        if not why and f["runtime"] not in self.settings["versions"]:
            why = "waiting for a tool"
        if not why and self.history.key(f) in self.history.fetched:
            why = "file busy"
        if not why and self.history.blocked(f, self.version(f)):
            why = "three equal failures"
        if why:
            self.waiting[why] += 1
        return not why

    def start(self, action, plan, f):
        self.check()
        with plan.with_suffix(".log").open("wb") as log:
            private = self.job.get("answers", {})
            child = subprocess.Popen(command(action, plan, self.distro(f), private), cwd=self.work,
                                     env={**os.environ, **private.get("env", {})},
                                     stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, bufsize=0)
        self.children[child] = plan
        if self.distro(f) and action in ("ask", "version"):
            self.wsl.add(child)
        return child

    def end(self, *children):
        """Close every pipe before the first wait. The whole group gets one deadline."""
        start = time.monotonic()
        deadline = start + WATCH
        for child in children:
            with contextlib.suppress(OSError):
                child.stdin.close()
        if any(c in self.wsl for c in children):
            self.watch_until = deadline
        for child in children:
            if child.poll() is None:
                try:
                    child.wait(timeout=max(0, start + 2 - time.monotonic()))
                except (OSError, subprocess.TimeoutExpired):
                    with contextlib.suppress(OSError):
                        child.kill()
        for child in children:
            if child.poll() is None:
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    child.wait(timeout=max(0, deadline - time.monotonic()))
            if child.poll() is not None:
                self.wsl.discard(child)
                self.children.pop(child)
        if any(c in self.children for c in children):
            raise Stop("child still running")
        if self.watch_until:
            # Keep the deadline if a hold stops an overlapping download.
            while self.children and time.monotonic() < self.watch_until:
                self.check()
                self.pause(self.watch_until - time.monotonic())
            time.sleep(max(0, self.watch_until - time.monotonic()))
            self.watch_until = 0

    def probe(self, action, f):
        """Check the hold even while Windows starts the distribution."""
        self.check()
        plan = self.work / ("probe-" + uuid.uuid4().hex[:12] + ".job")
        if action == "version":
            maths.write(plan, dict(file=f, version=self.version(f)))
        try:
            child = self.start(action, plan, f)
        except OSError as exc:
            if problem(exc):
                raise
            return None
        until = time.monotonic() + PROBE
        while child.poll() is None and time.monotonic() < until:
            self.pause(.25)
        self.check()
        timed_out = child.poll() is None
        self.end(child)
        self.check()
        if not timed_out and action == "version" and child.returncode in WAIT:
            self.unavailable[f["runtime"]] = f'{f["runtime"]} {WAIT[child.returncode]}'
            return None
        if timed_out or child.returncode:
            if action == "version" and (not self.distro(f) or plan.with_suffix(".started").exists()):
                self.unavailable[f["runtime"]] = f'{f["runtime"]} does not load'
            return None
        if action == "version":
            result = plan.with_suffix(".version")
            return json.loads(result.read_bytes()) if result.exists() else None
        data = plan.with_suffix(".log").read_bytes()
        match = re.search(rb"MemAvailable:\s+(\d+)", data)
        return int(match[1]) * 1024 if match else None

    def memory(self, f):
        free = windows_pc.memory()[1]
        if self.distro(f):
            other = self.probe("memory", f)
            if other is None:
                self.unavailable[f["runtime"]] = "WSL did not answer"
                return None
            free = min(free, other)
        return free

    def mismatch(self, f, version):
        rt = f["runtime"]
        if not version and self.distro(f):
            self.unavailable[rt] = f"WSL did not answer, expected {self.version(f)}"
            return
        if version and not re.fullmatch(r"[a-zA-Z0-9 .,:()_-]{1,160}", version):
            version = "unknown"
        self.unavailable[rt] = f"{rt} needs {self.version(f)}, found {version or 'missing'}"

    def check_programs(self, f):
        """Choose the first partner still available after probing the PC."""
        if why := self.unavailable.get(f["runtime"]):
            return why
        if pair := f.get("pair"):
            others = f.get("alternatives", {})
            for mark in (pair, *others):
                if (mark.removeprefix("sha256:") in self.done or others.get(mark) == "linux-cpu"
                        or mark in self.partners and self.partners[mark] not in self.unavailable):
                    f["pair"] = mark
                    return ""
            return "no comparable MLX file of this model and size"
        return ""

    def too_long(self, f):
        """A download that would take most of the hours left ends in a removed copy and no count."""
        pace = self.settings.get("download_mb_s", 0) * 1e6
        if pace and f["bytes"] / pace > (self.job["until"] - time.time()) / 2:
            return "download longer than half of the hours left"
        return ""

    def preflight(self, todo):
        try:
            maths.questions(1)  # checks the digest of the whole file
        except (ValueError, OSError) as exc:
            if problem(exc):
                raise
            self.waiting["missing or changed questions"] += len(todo)
            return []
        for f in {f["runtime"]: f for f in todo}.values():
            version = self.probe("version", f)
            if f["runtime"] not in self.unavailable and version != self.version(f):
                self.mismatch(f, version)
        # A Linux count can go ahead independently of the programs on the PC.
        self.partners = {f.get("mark", "sha256:" + f["sha256"]): "linux-cpu" for f in self.job["files"]
                         if f.get("owner") == "linux-cpu" and not f.get("waiting")}
        self.partners.update({f.get("mark", "sha256:" + f["sha256"]): f["runtime"] for f in todo})
        ready = []
        for f in todo:
            if why := self.check_programs(f):
                self.waiting[why] += 1
            else:
                ready.append(f)
        return ready

    def room(self, need):
        return shutil.disk_usage(self.work).free >= self.floor + need

    def download(self, f):
        self.check()
        folder = self.history.begin(f)
        plan = folder.with_suffix(".job")
        maths.write(plan, dict(file=dict(f, suffix="__" + f["sha256"][:12]), folder=folder.name,
                               floor=self.floor, limit=self.limit, version=self.version(f),
                               pace=self.settings.get("download_mb_s", 0) * 1e6))
        child = self.start("fetch", plan, f)
        self.transfers[child] = (0, time.monotonic())
        return child

    def check_download(self, child):
        """Watch the active download even while the preceding file is answering."""
        if self.transfers[child] is None:
            return
        size, last = self.transfers[child]
        try:
            length = sum(p.stat().st_size for p in self.children[child].with_suffix("").iterdir())
        except FileNotFoundError:
            return  # A part was just renamed.
        if length > size:
            self.transfers[child] = (length, time.monotonic())
        elif time.monotonic() - last >= DOWNLOAD_STALL:
            child.kill()
            self.transfers[child] = None

    def watch(self, child, f, following, progress, baseline, resume):
        replies = progress.parent
        last = time.monotonic()
        starting = child in self.wsl
        started = self.children[child].with_suffix(".started")
        size = progress.stat().st_size if progress.exists() else 0
        loading = replies / "loading"
        seen = False
        failure = ""
        while child.poll() is None:
            self.check()
            if following and not self.ahead and self.room(following["bytes"]) and not self.too_long(following):
                self.ahead = self.download(following)
            now = time.monotonic()
            if starting:
                if started.exists():
                    starting, last = False, now
                elif now - last >= PROBE:
                    self.unavailable[f["runtime"]] = "WSL did not answer"
                    break
                else:
                    self.pause(.25)
                    continue
            if progress.exists() and (length := progress.stat().st_size) != size:
                size, last = length, now
            if now - last >= STALL:
                failure = "no reply"
                break
            if not seen and loading.exists():
                loaded = gpu_ready(f, self.children[child], baseline, (replies / "ready").exists())
                if loaded is False or (not loaded and time.time() - loading.stat().st_mtime >= VERIFY):
                    failure = "GPU use not confirmed"
                    break
                if loaded:
                    self.check()
                    maths.write(resume, dict(proof=PROOF, replies=replies.name))
                    (replies / "confirmed").touch()
                    seen = True
            self.pause()
        self.check()
        self.end(child)
        self.check()
        if starting and not started.exists() and child.returncode not in WAIT:
            self.unavailable[f["runtime"]] = "WSL did not answer"
        return failure, seen

    def count(self, f, plan, following):
        self.check()
        job = json.loads(plan.read_bytes())
        # Only a launch seen on the card can become the starting point for another one.
        identity = hashlib.sha256((f["sha256"] + self.version(f)).encode()).hexdigest()
        resume = self.work / ("resume-" + identity[:20])
        pointer = json.loads(resume.read_bytes()) if resume.exists() else None
        previous = pointer.get("replies") if isinstance(pointer, dict) and pointer.get("proof") == PROOF else None
        replies = Path(tempfile.mkdtemp(prefix="replies-", dir=self.work))
        progress = maths.progress_path(job["file"], replies)
        saved = maths.progress_path(job["file"], self.work / previous) if previous else None
        if saved and saved.exists():
            shutil.copyfile(saved, progress)
        job["replies"] = replies.name
        plan = replies.with_suffix(".job")
        maths.write(plan, job)
        baseline = card(6) if f["runtime"] != "llama.cpp" else 0
        if baseline is None:
            raise Stop("cannot read GPU memory")
        child = self.start("ask", plan, f)
        failure, seen = self.watch(child, f, following, progress, baseline, resume)
        if why := self.unavailable.get(f["runtime"]):
            self.waiting[why] += 1
            return 0
        if child.returncode == VERSION:
            self.mismatch(f, json.loads(plan.with_suffix(".version").read_bytes()))
            self.waiting[self.unavailable[f["runtime"]]] += 1
            return 0
        if child.returncode in WAIT or child.returncode == RETRY:
            return child.returncode
        if failure or child.returncode:
            log = plan.with_suffix(".log").read_text(encoding="utf-8", errors="replace")
            if problem(log) == LOW:
                return LOW
        if not failure and child.returncode:
            free = self.memory(f)
            if free is None:
                self.waiting[self.unavailable[f["runtime"]]] += 1
                return 0
            if not self.room(0) or free < self.settings["free_memory_gib"] * GIB:
                return LOW
            failure = "engine error"
        if not failure and not seen:
            # A complete verified prefix may only need scoring after a restart.
            if ((replies / "loading").exists() or not saved or not saved.exists()
                    or saved.read_bytes().count(b"\n") != maths.COUNT + 1):
                failure = "GPU use not confirmed"
        if not failure:
            try:
                result, = (replies / "results").glob("*/*.jsonl")
                record = maths.checked(result.read_bytes(), {f["sha256"]})
                if (record["backend"] != "gpu" or record["engine"] != self.version(f)
                        or record["ref"] != f["ref"] or record["runtime"] != f["runtime"]
                        or record["on"] != ("Linux x86_64" if self.distro(f) else "Windows")
                        or len(record["right"]) != maths.COUNT or not maths.named_for(record, result.name)):
                    raise ValueError("record does not match the plan")
            except (TypeError, ValueError):
                failure = "record refused"
        self.check()
        if failure:
            self.history.strike(f, self.version(f), failure, progress if seen else saved)
            self.waiting[failure] += 1
        else:
            target = self.results / record["date"] / result.name
            if target.exists() and target.read_bytes() != result.read_bytes():
                raise Stop("record name in use")
            maths.write(target, record)
            self.done.add(f["sha256"])
            self.completed += 1
            manifest(self.results, self.notes())
            self.history.completed(f)
        return 0

    def process(self, f, following):
        download, self.ahead = self.ahead, None
        attempts = 0
        while attempts < 2:
            self.check()
            if not download:
                if not self.room(f["bytes"]):
                    if following or self.reason == "low disk":
                        self.waiting["low disk"] += 1
                        return
                    self.reason = "low disk"
                    self.pause()
                    continue
                download = self.download(f)
            self.reason = ""
            while download.poll() is None:
                self.pause()
            self.check()
            plan = self.children[download]
            self.end(download)
            status = STALLED if self.transfers.pop(download) is None else download.returncode
            if not status:
                retried = False
                while True:
                    self.check()
                    free = self.memory(f)
                    if free is None:
                        self.waiting[self.unavailable[f["runtime"]]] += 1
                        break
                    if self.room(0) and free >= self.settings["free_memory_gib"] * GIB:
                        self.reason = ""
                        status = self.count(f, plan, following)
                        if status != LOW or retried:
                            break
                        retried = True
                    elif following or self.reason == "low memory or disk":
                        status = LOW
                        break
                    self.reason = "low memory or disk"
                    self.pause()
            self.check()
            self.history.remove(self.history.key(f))
            if not status:
                return
            if status in WAIT:
                self.waiting[WAIT[status]] += 1
                return
            if self.history.key(f) in self.history.fetched:
                self.waiting["file busy"] += 1
                return
            download = None
            self.reason = "download failed"
            attempts += 1
            if attempts < 2:
                self.pause()
        self.waiting["download failed"] += 1

    def run(self):
        todo = self.job["files"]
        token = file_check.set(self.check)
        try:
            self.check()
            manifest(self.results, self.notes())
            self.done = {json.loads(p.read_bytes())["sha256"] for p in self.results.glob("*/*.jsonl")}
            self.check()
            self.history.retry_cleanup(self.check)
            for key in list(self.history.fetched):
                self.check()
                self.history.remove(key)
            todo = []
            queued = set()
            for f in self.job["files"]:
                self.check()
                if f["sha256"] in self.done:
                    self.already += 1
                elif f["sha256"] not in queued and self.ready(f):
                    todo.append(f.copy())
                    queued.add(f["sha256"])
            if todo:
                todo = self.preflight(todo)
            if todo and card(6) is None:
                raise Stop("cannot read GPU memory")
            while todo:
                self.check()
                f = todo[0]
                if why := self.check_programs(f) or not self.ahead and self.too_long(f):
                    self.waiting[why] += 1
                    if self.ahead:
                        self.end(self.ahead)
                        self.ahead = None
                        self.history.remove(self.history.key(f))
                else:
                    following = todo[1] if len(todo) > 1 and not self.check_programs(todo[1]) else None
                    self.process(f, following)
                todo.pop(0)
                self.reason = ""
                if todo and self.lease is not None:
                    # The next file needs a fresh check by the clock, even after a short count.
                    previous = self.lease
                    while self.lease == previous:
                        self.pause(.25)
            self.check()
            notes = self.notes()
            manifest(self.results, notes)
            return notes
        except Stop as exc:
            self.stopped = str(exc)
        except (OSError, MemoryError) as exc:
            if not (status := problem(exc)):
                raise
            self.stopped = WAIT[status]
        finally:
            file_check.reset(token)
            # No more dispatch, even if a check failed during a count with a live download.
            if self.children:
                self.end(*self.children)
        self.waiting[self.reason or self.stopped] += sum(f["sha256"] not in self.done for f in todo)
        return self.notes()

    def notes(self):
        warnings = self.history.notes if "history" in self.__dict__ else []
        return warnings + [f"{n} waiting ({why})" for why, n in self.waiting.items() if n]


def manifest(folder, notes):
    files = {p.relative_to(folder).as_posix(): maths.answer_check.sha256(p) for p in folder.glob("*/*.jsonl")
             if p.resolve() == p and p.is_file()}
    maths.write(folder / linux.MANIFEST, dict(campaign=folder.name, files=files, notes=notes))


def export(work, options=None):
    """A restart can fall between installing a checked count and updating the manifest."""
    options = options or {}
    paths = markers(options)
    folder = work / "records"
    if why := occupied(paths):
        return {"stopped": why}
    if not work.exists():
        return None
    try:
        with maths.count_lock(work / "queue"):
            if not folder.exists():
                return None
            path = folder / linux.MANIFEST
            old = json.loads(path.read_bytes()) if path.exists() else dict(campaign=folder.name, files={}, notes=[])
            behind = any(p.relative_to(folder).as_posix() not in old["files"] for p in folder.glob("*/*.jsonl"))
            if behind and not options.get("no_repair"):
                if why := occupied(paths):
                    return {"stopped": why}
                manifest(folder, old["notes"])
            if why := occupied(paths):
                return {"stopped": why}
            report = linux.export(folder)
            if behind and options.get("no_repair"):
                return dict(report or old, behind=True)
            return report
    except maths.AlreadyCounting:
        return {"stopped": "count already running"}
    except (OSError, MemoryError) as exc:
        if not (status := problem(exc)):
            raise
        return {"stopped": WAIT[status]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("--busy-file")
    parser.add_argument("--active-dir")
    parser.add_argument("--hold")
    parser.add_argument("--no-repair", action="store_true", help="read only the last manifest")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--read", action="store_true")
    mode.add_argument("--clock", action="store_true")
    mode.add_argument("--job", type=Path)
    args = parser.parse_args()
    work = args.work.resolve()
    if args.read:
        print(json.dumps(export(work, vars(args))))
        return
    work.mkdir(parents=True, exist_ok=True)
    plain(work)
    with maths.count_lock(work / "queue"):
        if args.clock:
            # Give the reader its own pipe. Python closes the standard streams on exit.
            clock = os.fdopen(os.dup(0), "rb")
            job = json.loads(clock.readline())
        else:
            job = json.loads(args.job.read_bytes())
        if any("asset" in f for f in job["files"]):
            parser.error("unexpected engine choice")
        queue = Queue(work, job, vars(args))
        if args.clock:
            queue.listen(clock)
        notes = queue.run()
        print(json.dumps(dict(stopped=queue.stopped, notes=notes, completed=queue.completed, already=queue.already)))


if __name__ == "__main__":
    try:
        main()
    except maths.AlreadyCounting:
        print(json.dumps(dict(stopped="count already running", notes=[], completed=0, already=0)))
