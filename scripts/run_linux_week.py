#!/usr/bin/env python3
"""The weekly CPU list on this Linux x86-64 host: fetch its model files, then measure it alone on the host.

  python3 scripts/run_linux_week.py matrices/dashboard-linux-v1.cells --campaign NAME --out DIR --fetch-only
  python3 scripts/run_linux_week.py matrices/dashboard-linux-v1.cells --campaign NAME --out DIR --cpu 'CPU model name'
  python3 scripts/run_linux_week.py matrices/dashboard-linux-v1.cells --campaign NAME --out DIR --steady 10 --over 60

scripts/linux_week.py sends this checkout to the host, starts the first two steps through the host's queue and brings
DIR/NAME home. The fetch runs beside other work, so a download that fails never takes the machine from anybody; the
measurement starts no download.

The launches are linux_launch.py's: each waits for a quiet host, reads everything else's CPU use while its runs last, and is
set aside and repeated when something ran beside it. LiteRT-LM keeps its CPU weight cache. A separate launch
that writes it does not count. Every pinned row has two counted launches: the 1,024/256 rows run once, then the
short chats, then all of them again in the opposite order (A B ... B A), so that no engine always runs after the same other
one. When time runs short, the list leaves out second launches, starting with the short chats. Up to two extra rounds
then try the disturbed pinned rows in list order. A row that gets its first launch late gets a second at the end of the
round. The rows marked anchor=1 normally open and close the list. HOST.json gives the drift between their two launches.
cpu-threads=N sets the engine's thread count. The default is one thread per physical core.

A beside=TAG row runs that release (ops/linux-engines.json) right before or after the pinned row it copies, pinned first
on one row and new first on the next. What goes wrong with the new release is a line of HOST.json, never one of
FAILURES.txt. After two failures it is left out, and so is each of its launches for which the pinned rows still to come
would no longer have their time: the pinned list runs as if the new release were not there.

MANIFEST.json is written last and names every file with its SHA-256: a folder without it is not a result. The same
command again on such a folder does what is missing: a launch whose records are there is not run a second time. A folder
with records of another way of measuring (linux_launch.STAMP) is refused: the two would become one number.

One list or fetch at a time on a machine: another one ends at once and says who is at work. The same one, started a second time,
waits for the first start's end and reports the same, or does what that one left.

--steady N runs the rows of the named models N times instead of the list, the passes spread evenly over --over minutes,
and writes each pass's medians and their spread into STEADY.json: how far a number of this machine can be trusted.

--rehearsal goes the whole way with the smallest model on one CPU beside whatever else runs; its numbers mean nothing.

Exit 0: the list ran to its end (a pinned cell that failed is a line of FAILURES.txt and the others stand); 2: nothing
to measure here (arguments, another CPU, a missing file); 3: the host did not stay free, the list stopped; 4: another list is at work on
this machine, and this call did nothing.
"""
import argparse
from collections import deque
import contextlib
import datetime
import fcntl
import functools
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile

import linux_engines as engines
import linux_launch as cpu
import cpu_weights
import model_bits
import validate_cells
from bench_common import matches_prompt, prompt_key

sys.path.insert(0, str(engines.ROOT / "android" / "bench"))
import run_cell  # noqa: E402

PLATFORM = "linux"
SHORT = "short-chat"
ARMS = {engines.LITERT: "litert-lm-cpu", engines.LLAMA: "llama.cpp"}   # runtime -> the records' arm
OPTIONS = {"native-prompt", "runs", "file", "context-tokens", "backend", "anchor", "revision", "exclude", "beside", "cpu-threads"}
SPEEDS = ("promptTokensPerSecond", "decodeTokensPerSecond")
SMALLEST = "Qwen3-0.6B"
OTHERS_LIMIT = 0.25   # cores of other work, for every launch of the list
MODELS = Path.home() / ".cache/edge-llm-bench/linux-week"
FETCH_TRIES = 4
BLOCK = 1 << 20
MANIFEST = "MANIFEST.json"
NEW_RELEASE_TRIES = 2
EXTRA_ROUNDS = 2
HANGS, HANGS_S = 3, 600       # a new release's launch is over after so many times the longest launch so far, or so many seconds
CUT = ".quarantine-cut-"      # after the name of the log of a launch that an ended runner left behind
TURN = "__turn2"             # in the name of the second launch of a row
CELL_ERRORS = (ValueError, KeyError, IndexError, OSError, subprocess.SubprocessError, http.client.HTTPException)
INSTALL_ERRORS = (*CELL_ERRORS, tarfile.TarError, zipfile.BadZipFile)


def read_cells(path):
    """The rows to run, as (runtime, model id, task, options); a beside=TAG row among them is another release's."""
    rows = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            plat, runtime, model, task, opts = validate_cells.parse_line(line)
        except ValueError as exc:
            raise ValueError(f"{path}:{number}: {exc}") from exc
        if plat != PLATFORM or opts.get("exclude"):
            continue
        wrong = None
        if set(opts) - OPTIONS:
            wrong = f"{', '.join(sorted(set(opts) - OPTIONS))}: not an option of this list"
        elif runtime not in ARMS or opts.get("backend") != ("cpu" if runtime == engines.LITERT else None):
            wrong = "want litert-lm with backend=cpu, or llama.cpp"
        elif task not in (SHORT, cpu.NATIVE):
            wrong = "want short-chat or native-benchmark-1024x256"
        elif (opts.get("runs"), opts.get("context-tokens")) != (str(cpu.RUNS), str(cpu.CONTEXT)):
            wrong = f"want runs={cpu.RUNS} context-tokens={cpu.CONTEXT}"
        elif not opts.get("file") or not re.fullmatch("[0-9a-f]{40}", opts.get("revision", "")):
            wrong = "want file= and revision=<the Hub commit the file is taken from>"
        if wrong:
            raise ValueError(f"{path}:{number}: {wrong}: {line}")
        rows.append((runtime, model, task, opts))
    names = [capture_stem(*row[:3], row[3].get("beside"), row[3].get("native-prompt")) for row in rows]
    if twice := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"{path}: two rows would share the files of one launch: {', '.join(twice)}")
    if all("beside" in row[3] for row in rows):
        raise ValueError(f"{path}: no {PLATFORM} row on the pinned release")
    return rows


def row_key(row):
    return row[:3] + prompt_key(row[3])


def split(rows):
    """(the pinned rows, {(runtime, model id, task): [the release tags beside that row]})."""
    pinned, tags = [row for row in rows if "beside" not in row[3]], {}
    for row in rows:
        if "beside" in row[3]:
            tags.setdefault(row_key(row), []).append(row[3]["beside"])
    return pinned, tags


def engine_files(tags):
    """({runtime: [the pinned release's file, the files of the releases beside it]}, what cannot run beside it)."""
    files, broken = {runtime: [asset] for runtime, asset in engines.releases().items()}, []
    for runtime, tag in dict.fromkeys((key[0], tag) for key, named in tags.items() for tag in named):
        try:
            files[runtime].append(engines.beside(runtime, tag))
        except ValueError as exc:
            broken.append(f"FAIL {ARMS[runtime]} every cell beside={tag}: {exc}")
    return files, broken


def pairs(rows, names):
    """The rows that these names mean (runtime:model:task, and :release for one beside the pinned row), with the pinned row of each beside
    row; the anchor rows stay. None when no row of a new release is among them."""
    found = [row for row in rows if ":".join(filter(None, (*row_key(row), row[3].get("beside")))) in names]
    old = {row_key(row) for row in found if "beside" in row[3]}
    return [row for row in rows if row in found or "beside" not in row[3] and (row[3].get("anchor") or row_key(row) in old)] if old else []


def of_models(rows, words):
    """The rows of the models whose id holds one of the words."""
    return [row for row in rows if any(word in row[1] for word in words.split(","))]


# ---------------------------------------------------------------- the model files
def model_path(model, opts):
    return MODELS / model.replace("/", "--") / opts["revision"] / opts["file"]


def on_hub(model, file):
    """(repository, the file's path in it): org/repo/folder names a repository that holds one folder a model."""
    parts = model.split("/")
    return "/".join(parts[:2]), "/".join([*parts[2:], file])


def note_of(path):
    """Where the fetch notes a file's checked SHA-256."""
    return path.with_name(path.name + ".sha256")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch(model, opts):
    """One file at its Hub commit, checked against the Hub's SHA-256; a cut download goes on where it stopped."""
    path = model_path(model, opts)
    if path.exists() and re.fullmatch("[0-9a-f]{64}", words_of(note_of(path))):
        return
    repo, file = on_hub(model, opts["file"])
    revision, files = model_bits.hub_files(repo, opts["revision"])
    known = files.get(file)
    if revision != opts["revision"] or not known or not known["sha256"]:
        raise ValueError(f"no checksum on the Hub for {opts['file']} at {opts['revision']}")
    if path.exists() and path.stat().st_size == known["size"] and sha256(path) == known["sha256"]:
        note_of(path).write_text(known["sha256"] + "\n")      # a full disk had cut the note
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    url = f"{model_bits.HUB}/{repo}/resolve/{revision}/{urllib.parse.quote(file)}"
    reason = ""
    for attempt in range(1, FETCH_TRIES + 1):
        try:
            have = part.stat().st_size if part.exists() else 0
            if have < known["size"]:
                request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
                with urllib.request.urlopen(request, timeout=120) as source:
                    # A server that ignores the range sends the whole file again.
                    with part.open("ab" if source.status == 206 else "wb") as target:
                        shutil.copyfileobj(source, target, BLOCK)
            if part.stat().st_size >= known["size"]:
                if part.stat().st_size == known["size"] and sha256(part) == known["sha256"]:
                    part.replace(path)
                    note_of(path).write_text(known["sha256"] + "\n")
                    print(f"fetched {model} {opts['file']}", flush=True)
                    return
                part.unlink()
                reason = "another size or checksum than the Hub lists"
            else:
                reason = "the download was cut"
        except (OSError, http.client.HTTPException) as exc:
            reason = f"{type(exc).__name__}: {exc}"
        print(f"{model} {opts['file']}: try {attempt} of {FETCH_TRIES}: {reason}", flush=True)
        if attempt < FETCH_TRIES:
            time.sleep(20 * attempt)
    raise ValueError(f"not fetched in {FETCH_TRIES} tries ({reason})")


def fetch_all(rows):
    """Every file and engine of the list -> (what could not be had, whether the list can run). One file does not keep
    the others back; without a pinned engine, or without any model, there is nothing to measure."""
    cpu_weights.prune()
    pinned, tags = split(rows)
    versions, failed = engine_files(tags)
    able, wanted = True, {model_path(model, opts): (model, opts) for _, model, _, opts in pinned}
    for model, opts in wanted.values():
        try:
            fetch(model, opts)
        except (ValueError, KeyError, OSError, http.client.HTTPException) as exc:
            failed.append(f"{model} {opts['file']}: {exc}")
    for files in versions.values():
        for asset in files:
            try:
                engines.download(asset, engines.cache_folder())
            except (ValueError, OSError, http.client.HTTPException) as exc:
                failed.append(f"{asset['artifact']}: {exc}")
                able = able and asset is not files[0]
    return failed, able and any(path.exists() for path in wanted)


# ---------------------------------------------------------------- the host
def words_of(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def host_facts(device, conditions):
    """What the numbers depend on. The host's name and address are not among it."""
    freq = "/sys/devices/system/cpu/cpu0/cpufreq/"
    boost = words_of("/sys/devices/system/cpu/cpufreq/boost")
    no_turbo = words_of("/sys/devices/system/cpu/intel_pstate/no_turbo")
    flags = set(re.search(r"^flags\s*:\s*(.+)", Path("/proc/cpuinfo").read_text(), re.M)[1].split())
    return dict(cpu=device["modelIdentifier"], sockets=device["sockets"], physicalCores=device["physicalCores"],
                hardwareThreads=device["processorCount"], kernel=device["systemVersion"], systemBuild=device["systemBuild"],
                distribution=device["systemDistribution"], harnessStamp=cpu.STAMP,
                numaNodes=len(list(Path("/sys/devices/system/node").glob("node[0-9]*"))),
                pinnedTo=conditions["cpusAllowedList"], threads=conditions["cpuThreads"],
                vector=sorted(flags & {"avx", "avx2", "fma", "f16c", "avx512f", "avx512_vnni", "avx_vnni", "amx_tile"}),
                governor=words_of(freq + "scaling_governor"), clockDriver=words_of(freq + "scaling_driver"),
                maxMHz=round(int(words_of(freq + "cpuinfo_max_freq") or 0) / 1000),
                boost=boost == "1" if boost else no_turbo == "0",
                memoryGiB=round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30))


@functools.cache
def private_words():
    """The host's names and addresses, the longest first."""
    names = {socket.gethostname(), socket.gethostname().split(".")[0], socket.getfqdn()} - {"localhost", ""}
    try:
        found = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=10).stdout.split()
    except (OSError, subprocess.SubprocessError):
        found = []
    return sorted(names | set(found), key=len, reverse=True)


def scrub(folder):
    """Take the host's names, its addresses, the account's folder and a job's own TMPDIR out of every file."""
    temp = tempfile.gettempdir()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        text = path.read_text(errors="replace")
        clean = text if temp == "/tmp" else text.replace(temp, "$TMPDIR")
        clean = clean.replace(str(Path.home()), "~")
        for word in private_words():
            clean = re.sub(r"(?<![\w.])" + re.escape(word) + r"(?!\w)", "HOST", clean)
        if clean != text:
            path.write_text(clean)


# ---------------------------------------------------------------- the list
def capture_stem(runtime, model, task, beside=None, native_prompt=None):
    prompt = "__prompt-text" if native_prompt == "text" else ""
    return f"{ARMS[runtime]}_{model.replace('/', '_')}_{task}{prompt}" + (f"__beside{beside}" if beside else "")


def order(rows, tags, versions):
    """What to run, [(pinned row, engine file)]: the 1,024/256 rows of all models before the short chats, the releases of a
    row back to back, the one that goes first changing from row to row. Week.measure runs what of it is missing."""
    plan, turn = [], {}
    for row in sorted(rows, key=lambda row: row[2] != cpu.NATIVE):
        pinned, *others = versions[row[0]]
        files = [pinned, *(asset for asset in others if asset["tag"] in tags.get(row_key(row), ()))]
        if len(files) > 1:
            files = files[::-1] if turn.get(row[0]) else files
            turn[row[0]] = not turn.get(row[0])
        plan += [(row, asset) for asset in files]
    return plan


def warm(records):
    """The medians of a launch's warm runs."""
    runs = [r["metrics"] for r in records if not r["metrics"]["coldRun"]]
    return {key: statistics.median(m[key] for m in runs) for key in SPEEDS}


def spread(numbers):
    middle = statistics.median(numbers)
    return dict(median=round(middle, 2), spreadPct=round((max(numbers) - min(numbers)) / middle * 100, 2),
                cvPct=round(statistics.pstdev(numbers) / statistics.mean(numbers) * 100, 2))


def write_json(path, data):
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(data, indent=1) + "\n")
    os.replace(part, path)


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


class Week:
    def __init__(self, args, rows, device, conditions, versions, binaries):
        self.args, self.device, self.conditions = args, device, conditions
        self.rows, self.tags = split(rows)
        self.versions, self.binaries = versions, binaries
        self.folder = args.out / args.campaign
        self.expected, self.done, self.done_new = len(self.rows), 0, 0
        self.failures, self.new_failures, self.digests = [], [], {}
        self.anchors, self.retries = {}, []
        self.pending = {}   # row_key(row) -> (mark of the missing launch, why it is missing)
        self.took, self.broke = {}, []   # row_key(row) -> (its longest launch so far, model file bytes); the tag of each launch that failed
        self.started, self.deadline = utc_now(), time.monotonic() + args.minutes * 60
        for log in self.folder.glob("*.log"):   # of a launch that was cut
            if not log.with_suffix(".jsonl").exists():
                log.rename(log.with_name(f"{log.name}{CUT}{time.time_ns()}"))

    def is_new(self, row, asset):
        return asset is not self.versions[row[0]][0]

    def measure(self, row, asset, mark="", pinned_left=(), retry=False):
        """The records of one launch of a row that ran alone; those an earlier call of this run left are taken."""
        runtime, model, task, opts = row
        stem = capture_stem(runtime, model, task, asset["tag"] if self.is_new(row, asset) else None, opts.get("native-prompt")) + mark
        records = self.folder / f"{stem}.jsonl"
        if records.exists():
            saved = [json.loads(line) for line in records.read_text().splitlines()]
            if any(not matches_prompt(opts, r) for r in saved):
                raise ValueError(f"{records.name} used another native prompt. Take another campaign name.")
            if not any("notAlone" in r["conditions"] for r in saved):
                return saved
            # A stop can interrupt capture_alone before it sets the disturbed files aside.
            suffix = cpu.SET_ASIDE + str(time.time_ns())
            for path in (records, records.with_suffix(".log")):
                if path.exists():
                    path.rename(path.with_name(path.name + suffix))
        if time.monotonic() >= self.deadline:
            raise cpu.HostBusy(f"the list did not end in its {self.args.minutes} minutes")
        path = model_path(model, opts)
        record_model = dict(id=model, file=opts["file"], hfRepoId=on_hub(model, opts["file"])[0], hfRevision=opts["revision"],
                            quantization=run_cell.guess_quant(opts["file"]), sha256=self.digests[path],
                            onDiskSizeBytes=path.stat().st_size)
        thinking = run_cell.thinking(model)
        if runtime == engines.LITERT and not run_cell.litert_thinking_flag(model):
            thinking = None   # its file does so by itself, and nothing is said on the other machines either
        conditions = dict(self.conditions, cpuThreads=int(opts.get("cpu-threads", self.conditions["cpuThreads"])))
        if opts.get("native-prompt") == "text":
            conditions["nativePrompt"] = "text"
        size, begun, new = record_model["onDiskSizeBytes"], time.monotonic(), self.is_new(row, asset)
        wait, end = self.args.max_wait, {}
        if new or retry or runtime == engines.LITERT:
            end = dict(until=self.over_at(row, asset, pinned_left) if new else self.deadline)
            wait = int(max(0, min(wait, end["until"] - begun)))
        done = False
        try:
            args = (runtime, ARMS[runtime], path, record_model, task, conditions, self.device, thinking, asset,
                    self.binaries[asset["tag"]], wait)
            if runtime == engines.LITERT:
                directory = self.cache(row, asset)
                cpu_weights.remember(directory, path)
                if cpu_weights.missing(directory, path):
                    print(cpu_weights.NOTE, flush=True)
                    reserved = self.build_bytes(pinned_left) if new else 0
                    cpu_weights.require_space(size + reserved, 1 << 30)
                    name = stem + "__cache"
                    if (self.folder / f"{name}.jsonl").exists():
                        name += str(time.time_ns())
                    cpu.launch(self.folder, name, *args, preparing=True, **end)
                    begun = time.monotonic()
                    if begun >= end["until"]:
                        raise cpu.HostBusy("no time left after writing the CPU weight cache")
                    args = (*args[:-1], min(wait, int(end["until"] - begun)))
            records = cpu.capture_alone(self.folder, stem, *args, **end)
            done = True
            return records
        finally:
            if done or not new:   # a new release that hung says nothing about how long the others take
                self.took[row_key(row)] = max(self.took.get(row_key(row), (0, size)), (time.monotonic() - begun, size))

    def expected_s(self, row):
        """How long a launch of this row may take: as long as its longest one so far. Before its first: the longest one of the largest
        file so far, of its own task where there is one, more for a larger file. A short chat asks for half the tokens."""
        if not self.took:
            return 0
        if row_key(row) in self.took:
            return self.took[row_key(row)][0]
        longest, (seconds, largest) = max(self.took.items(), key=lambda at: (at[0][2] == row[2], at[1][1], at[1][0]))
        return (seconds * (0.5 if row[2] == SHORT != longest[2] else 1)
                * max(1, model_path(row[1], row[3]).stat().st_size / largest))

    def cache(self, row, asset):
        path = model_path(row[1], row[3])
        return cpu_weights.folder(asset["tag"], asset["artifact_sha256"], self.digests[path], row[3].get("native-prompt"))

    def builds(self, plan):
        """One extra launch per missing file and release, even if two tasks and the closing rows need it."""
        seen = set()
        for row, asset in plan:
            if row[0] == engines.LITERT:
                directory = self.cache(row, asset)
                if directory not in seen and cpu_weights.missing(directory, model_path(row[1], row[3])):
                    seen.add(directory)
                    yield row

    def build_bytes(self, rows):
        builds = self.builds((row, self.versions[row[0]][0]) for row in rows)
        return sum(model_path(r[1], r[3]).stat().st_size for r in builds)

    def launches(self, rows):
        return [*rows, *self.builds((row, self.versions[row[0]][0]) for row in rows)]

    def over_at(self, row, asset, pinned_left):
        """When a new release's launch is over, whatever it does: the pinned rows still to come keep their time."""
        now = time.monotonic()
        pinned = self.launches(pinned_left)
        count = 1 + len(list(self.builds([(row, asset)])))
        if not self.took:   # nothing measured yet that says how long they take: an equal share for each launch
            return now + (self.deadline - now) * count / (len(pinned) + count)
        return min(self.deadline - sum(map(self.expected_s, pinned)), now + count * max(HANGS_S, HANGS * self.expected_s(row)))

    def fits(self, row, pinned_left, asset=None):
        """Leave time for the pinned rows, including their closing launches and any caches still to build."""
        if asset:
            launches = self.launches(pinned_left) + [row, *self.builds([(row, asset)])]
        else:
            launches = self.launches([row, *pinned_left])
        return time.monotonic() + sum(map(self.expected_s, launches)) <= self.deadline

    def check_files(self):
        """Keep the rows whose file is here with the checksum the fetch noted."""
        ready = []
        for row in self.rows:
            path = model_path(row[1], row[3])
            if path not in self.digests:
                digest = sha256(path) if path.exists() else None
                self.digests[path] = digest if digest == words_of(note_of(path)) else None
            if self.digests[path]:
                ready.append(row)
            else:
                self.fail(row, None, "its model file is missing, or not the one that was fetched")
        self.rows = ready
        cpu_weights.prune()
        cpu_weights.require_space(self.build_bytes(ready), 1 << 30)

    def fail(self, row, asset, why):
        runtime, model, task, _ = row
        new = asset is not None and self.is_new(row, asset)
        line = (f"FAIL {ARMS[runtime]} {model} {task}" + (" native-prompt=text" if prompt_key(row[3]) else "") + (f" beside={asset['tag']}" if new else "") + ": "
                + " ".join(str(why).split()))
        (self.new_failures if new else self.failures).append(line)
        print(line, flush=True)

    def given_up(self, asset):
        return self.broke.count(asset["tag"]) >= NEW_RELEASE_TRIES

    def launch_failed(self, row, mark, why):
        if mark == TURN:
            if row_key(row) in self.anchors:
                self.anchors[row_key(row)]["why"] = why
            why = f"second launch: {why}"
        self.fail(row, None, why)

    def pinned(self, row, mark, pinned_left=(), retry=False):
        """Keep a first launch or finish its pair. Only a disturbance can wait for another round."""
        key = row_key(row)
        try:
            records = self.measure(row, self.versions[row[0]][0], mark, pinned_left, retry=retry)
            if row[3].get("anchor"):
                speeds = warm(records)
        except cpu.HostBusy:
            raise
        except CELL_ERRORS as exc:
            why = " ".join(str(exc).split())
            if isinstance(exc, cpu.Disturbed):
                self.pending[key] = (mark, why)
            else:
                self.pending.pop(key, None)
                self.launch_failed(row, mark, why)
            return why

        self.pending.pop(key, None)
        if not mark:
            self.done += 1
            if row[3].get("anchor"):
                self.anchors[key] = dict(runtime=ARMS[row[0]], model=row[1], task=row[2], **({"nativePrompt": "text"} if prompt_key(row[3]) else {}), start=speeds, end=None, ratio=None)
                if retry:
                    self.anchors[key]["note"] = "The first launch came after the list."
        elif key in self.anchors:
            entry = self.anchors[key]
            entry["end"] = speeds
            entry["ratio"] = {k: round(entry["end"][k] / entry["start"][k], 4) for k in SPEEDS}

    def retry_disturbed(self, rows):
        """Try the missing launches in list order. Close newly started pairs at the end of that round."""
        for number in range(1, EXTRA_ROUNDS + 1):
            todo = deque(row for row in rows if row_key(row) in self.pending)
            while todo:
                row = todo.popleft()
                key = row_key(row)
                mark, why = self.pending[key]
                if not self.fits(row, []):
                    del self.pending[key]
                    self.launch_failed(row, mark, f"{why}. No time left for another launch.")
                    continue
                launch = "second" if mark else "first"
                print(f"== extra round {number}, {launch} launch: {' '.join(key)}", flush=True)
                attempt = dict(runtime=ARMS[row[0]], model=row[1], task=row[2], launch=launch, round=number, why=why)
                self.retries.append(attempt)
                try:
                    error = self.pinned(row, mark, retry=True)
                except cpu.HostBusy as exc:
                    attempt["outcome"] = str(exc)
                    self.pending[key] = (mark, f"{why}. {exc}")
                    return
                attempt["outcome"] = "measured" if error is None else error
                if not mark and error is None:
                    self.pending[key] = (TURN, "the first launch came after the list")
                    todo.append(row)

    def run(self):
        """The list, the closing launches in reverse order, then the missing launches of disturbed rows."""
        self.check_files()
        plan = order(self.rows, self.tags, self.versions)
        pinned = [row for row, asset in plan if not self.is_new(row, asset)]
        closing = pinned[::-1]
        for at, (row, asset) in enumerate(plan):
            new = self.is_new(row, asset)
            if new and self.given_up(asset):
                continue
            pinned_left = [r for r, a in plan[at:] if not self.is_new(r, a)] + closing
            if new and not self.fits(row, pinned_left, asset):
                self.fail(row, asset, "left out: the pinned rows need the time that is left")
                continue
            print(f"== {row[0]} {asset['tag']} {row[1]} {row[2]}", flush=True)
            if not new:
                self.pinned(row, "", pinned_left)
                continue
            try:
                self.measure(row, asset, pinned_left=pinned_left)
            except cpu.HostBusy as exc:
                self.fail(row, asset, exc)
            except CELL_ERRORS as exc:
                self.broke.append(asset["tag"])
                self.fail(row, asset, exc)
            else:
                self.done_new += 1
        for at, row in enumerate(closing):
            if not (self.folder / f"{capture_stem(*row[:3], native_prompt=row[3].get('native-prompt'))}.jsonl").exists():
                continue
            if not row[3].get("anchor") and not self.fits(row, closing[at + 1:]):
                self.fail(row, None, "second launch: left out, the closing rows need the time that is left")
                continue
            print(f"== second launch: {row[0]} {row[1]} {row[2]}", flush=True)
            self.pinned(row, TURN, closing[at + 1:])
        self.retry_disturbed(pinned)
        return [self.anchors[row_key(row)] for row in pinned if row_key(row) in self.anchors]

    def steady(self):
        """The same rows pass after pass -> no drift entry; STEADY.json holds the passes."""
        self.check_files()
        seen, begun = {}, time.monotonic()
        for number in range(1, self.args.steady + 1):
            due = begun + self.args.over * 60 * (number - 1) / self.args.steady
            time.sleep(max(0, due - time.monotonic()))
            for row in self.rows:
                try:
                    records = self.measure(row, self.versions[row[0]][0], mark=f"__pass{number:02d}")
                except cpu.HostBusy:
                    raise
                except CELL_ERRORS as exc:
                    self.fail(row, None, f"pass {number}: {exc}")
                    continue
                seen.setdefault((ARMS[row[0]], *row_key(row)[1:]), []).append(dict(
                    warm(records), at=records[0]["timestamp"],
                    othersCores=max(r["conditions"][f"othersCores{phase}"] for r in records for phase in ("Prefill", "Decode")),
                    cpuMHz=records[-1]["conditions"].get("cpuMHzMedian")))
            print(f"pass {number} of {self.args.steady} done", flush=True)
            write_json(self.folder / "STEADY.json", [
                dict(runtime=arm, model=model, task=task, **{key: spread([v[key] for v in values]) for key in SPEEDS},
                     passes=values, **({"nativePrompt": "text"} if prompt else {}))
                for (arm, model, task, *prompt), values in seen.items()])
        self.done = len(seen)
        return []

    def close(self, state, reason="", drift=()):
        """What the folder says about itself, then the scrub, then the manifest."""
        for row in self.rows:
            if row_key(row) in self.pending:
                self.launch_failed(row, *self.pending[row_key(row)])
        failures = self.folder / "FAILURES.txt"
        if self.failures:
            failures.write_text("\n".join(self.failures) + "\n")
        else:
            failures.unlink(missing_ok=True)
        write_json(self.folder / "HOST.json", dict(
            host_facts(self.device, self.conditions), started=self.started, ended=utc_now(), state=state, reason=reason,
            engines={runtime: [dict(tag=a["tag"], sha256=a["artifact_sha256"]) for a in files]
                     for runtime, files in self.versions.items()},
            othersLimitCores=cpu.OTHERS_LIMIT, anchors=list(drift), retriedLaunches=self.retries,
            newReleaseFailures=self.new_failures,
            setAside=sorted(p.name for p in self.folder.iterdir() if cpu.SET_ASIDE in p.name or CUT in p.name)))
        scrub(self.folder)
        files = {str(p.relative_to(self.folder)): sha256(p) for p in sorted(self.folder.rglob("*")) if p.is_file()}
        write_json(self.folder / MANIFEST, dict(
            schema="linux-week.v1", campaign=self.args.campaign, state=state, reason=reason,
            cells_expected=self.expected, cells_with_records=self.done, new_release_cells=self.done_new, files=files))


def install_all(versions, broken, room):
    """({release tag: engine}, {runtime: the releases that start}); a new one that does not is a line of broken."""
    binaries, usable = {}, {}
    for runtime, files in versions.items():
        usable[runtime] = []
        for asset in files:
            folder = room / asset["tag"]
            folder.mkdir()
            try:
                if engines.missing([asset]):
                    raise ValueError("its file was not fetched")
                binaries[asset["tag"]] = engines.install(runtime, asset, folder)
                usable[runtime].append(asset)
            except INSTALL_ERRORS as exc:
                if asset is files[0]:
                    raise ValueError(f"{runtime} {asset['tag']}, the pinned release, does not start: {exc}") from exc
                broken.append(f"FAIL {ARMS[runtime]} every cell beside={asset['tag']}: " + " ".join(str(exc).split()))
                print(broken[-1], flush=True)
    return binaries, usable


class AtWork(ValueError):
    """Another list has the machine. An exit code of its own (4) says so: whoever started this one must not give the machine back."""


@contextlib.contextmanager
def alone(campaign, path=None):
    """The machine's one list: two at once would measure each other and write into one folder -> the minutes it waited for another
    start of itself. The lock ends with its process, however that ends, so no file has to be cleared by hand."""
    path = path or MODELS.with_name(MODELS.name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    waited = 0
    with path.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.seek(0)
            who = lock.read().strip()
            if not who.startswith(f"{campaign} "):
                raise AtWork(f"{who or 'another list'} is at work on this machine: this one did nothing") from None
            # A queue can start a row a second time, and takes the end of whichever start ends first for the row's: this one stays
            # until the other is through.
            print(f"{who} is at work on this list: waiting for its end", flush=True)
            begun = time.monotonic()
            fcntl.flock(lock, fcntl.LOCK_EX)
            waited = (time.monotonic() - begun) / 60
        lock.truncate(0)
        print(f"{campaign} (process {os.getpid()})", file=lock, flush=True)
        yield waited


def same_way(folder):
    """The records of an earlier call are taken as they are, so they have to be measured in the way of this one."""
    for path in sorted(folder.glob("*.jsonl")):
        with path.open() as records:
            record = json.loads(records.readline())
            way = record["metrics"].get("harnessStamp")
        suffix = "+text-prompt" if record.get("conditions", {}).get("nativePrompt") == "text" else ""
        if way != (cpu.LLAMA_STAMP if record.get("runtime") == engines.LLAMA else cpu.STAMP + suffix):
            raise ValueError(f"{folder.name}/{path.name} was measured in another way ({way}, now {cpu.STAMP}): take another campaign name")


def measure_week(args, rows):
    device, conditions = cpu.machine()
    if args.cpu and device["modelIdentifier"] != args.cpu:
        raise ValueError(f"this host's CPU is {device['modelIdentifier']}, the column's is {args.cpu}: "
                         "another machine is another column")
    folder = args.out / args.campaign
    if (folder / MANIFEST).exists():
        raise ValueError(f"{args.campaign} has its {MANIFEST}: that run is closed")
    same_way(folder)
    versions, broken = engine_files(split(rows)[1])
    with tempfile.TemporaryDirectory() as temp:
        binaries, usable = install_all(versions, broken, Path(temp))
        folder.mkdir(parents=True, exist_ok=True)
        week = Week(args, rows, device, conditions, usable, binaries)
        week.new_failures += broken
        try:
            drift = week.steady() if args.steady else week.run()
        except cpu.HostBusy as exc:
            week.close("stopped", str(exc))
            print(f"stopped: {exc}", file=sys.stderr)
            return 3
        week.close("steady" if args.steady else "rehearsal" if args.rehearsal else "complete", drift=drift)
    print(f"ran to its end: {week.done} of {week.expected} cells, {week.done_new} of a new release, "
          f"{len(week.failures)} failed", flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cells", type=Path)
    parser.add_argument("--campaign", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fetch-only", action="store_true")
    parser.add_argument("--cpu", help="the CPU model the column stands for; on another one nothing is measured")
    parser.add_argument("--max-wait", type=int, default=900, help="seconds to wait for a quiet host before a launch")
    parser.add_argument("--minutes", type=int, default=240, help="no launch starts after so many minutes")
    parser.add_argument("--steady", type=int, default=0, metavar="N", help="N passes of the same rows, not the list")
    parser.add_argument("--over", type=int, default=0, metavar="MINUTES", help="with --steady: spread the passes over so long")
    parser.add_argument("--models", help="only the rows of models whose id holds one of these words, comma separated "
                                         f"(default with --steady and --rehearsal: {SMALLEST})")
    parser.add_argument("--again", metavar="NAMES", help="only these rows, with the anchor rows: runtime:model:task, and :release "
                                                         "for one of a new release, comma separated")
    parser.add_argument("--rehearsal", action="store_true")
    args = parser.parse_args(argv)
    cpu.OTHERS_LIMIT = 2.0 * os.cpu_count() if args.rehearsal else OTHERS_LIMIT   # a rehearsal may run beside anything
    if args.rehearsal:
        args.models = args.models or SMALLEST
        os.sched_setaffinity(0, {max(os.sched_getaffinity(0))})
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))   # a stopped list takes its engine with it
    try:
        rows = read_cells(args.cells)
        if args.models or args.steady:
            rows = of_models(rows, args.models or SMALLEST)
        if args.again:
            rows = pairs(rows, args.again.split(","))
        if not rows:
            raise ValueError(f"{args.cells}: no row of {args.again or args.models}")
        with alone(args.campaign) as waited:
            if args.fetch_only:
                failed, able = fetch_all(rows)
                for line in failed:
                    print(f"not fetched: {line}", flush=True)
                return 0 if able else 2
            if waited and (closed := args.out / args.campaign / MANIFEST).exists():
                print(f"{args.campaign} was measured by the other start", flush=True)
                return 3 if json.loads(closed.read_text())["state"] == "stopped" else 0
            args.minutes = max(0, int(args.minutes - waited))   # the machine is not given for longer because of the wait
            return measure_week(args, rows)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        print(f"run_linux_week: {exc}", file=sys.stderr)
        return 4 if isinstance(exc, AtWork) else 2


if __name__ == "__main__":
    sys.exit(main())
