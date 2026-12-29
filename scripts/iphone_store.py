#!/usr/bin/env python3
"""The bench app's storage on the iPhone: what a run needs there, what is missing, what may go.

scripts/dashboard_job.py asks here (docs/dashboard-recurring-job-v1.md §17): the evening before a sitting, to bring what
is missing and make room, and at the sitting, to leave out a row whose files cannot come. Read over USB with the phone
held: the free space with pymobiledevice3 (devicectl has no such reading), the files of the app's container with devicectl.

Where the app keeps things (ios/BenchmarkApp/Sources/Runtimes):
- models it downloads itself: Library/Caches/huggingface/hub/models--<org>--<repo> (HFDownloader, MLXBridges);
- models staged by hand: Documents/models/<runtime>/<org>__<repo>/;
- the list of the models its build does not name: Documents/models/extra-catalog.json (ModelCatalog.swift loadExtraCatalog);
- Core AI bundles, which only a copy from a host brings: Documents/CoreAIModels/<folder> (CoreAIRuntime.bundleSpec);
- the weight and program caches LiteRT-LM writes beside a model: tmp/<model file>_*.
Nothing under Documents/ is ever deleted here: it has no copy on the Hub.

  scripts/iphone_store.py catalog --device <id> --app <bundle id> < rows    # bench_matrix_iphone.sh, before its first row
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import prefetch_models  # noqa: E402

HUB, STAGED, BUNDLES, TMP = "Library/Caches/huggingface/hub/", "Documents/models/", "Documents/CoreAIModels/", "tmp/"
CATALOG = STAGED + "extra-catalog.json"
UNTOLD = "the app did not get the list that names its model"
# What a LiteRT-LM GPU run writes beside its model, by the model's size (iPhone 18 Pro, 2026-12-05: 1.8 GB beside Gemma 4
# E2B's 2.6 GB, 4.7 GB beside E4B's 3.7 GB).
CACHE_RATIO = 1.3
# A Core AI bundle is copied once more when it is loaded, into Library/Caches/coreai-cache; a load that runs out of room there
# leaves half an entry, and the next launch fails.
BUNDLE_CACHE_RATIO = 1.0
MARGIN = 2.0e9          # records, logs, the other engines' caches
START_MARGIN = 0.5e9    # what a run's downloads must leave at its start
CALL_S = 120
REMOVE_S = 300
# What the app downloads at least: 8.7 MB/s was the slowest of the iPhone 18 Pro's first launches since 2026-10 (1.44 GB in
# 165 s, 2026-12-19); the others had 12 MB/s and more.
DOWNLOAD_BPS = 8.0e6


class Unread(Exception):
    """The phone did not tell its files or its free space: nothing is decided from it."""


@dataclasses.dataclass(frozen=True)
class Item:
    """What one row needs on the phone."""
    runtime: str
    model: str
    size: int | None = None     # bytes of its files, where known
    repo: str = ""              # Hub repo the app downloads from ("": a bundle, or a side-loaded model)
    file: str = ""              # its file in the repo ("": the repo's weights)
    staged: str = ""            # the folder a copy staged by hand would be in
    bundle: str = ""            # its Core AI folder
    cached: str = ""            # the model file LiteRT-LM names its caches after

    @property
    def name(self):
        return f"{self.runtime} {self.model}"

    @property
    def neural(self):
        """Whether the row runs on the Neural Engine: the app's ids say so (core-ai/qwen3-0.6b-ane)."""
        return self.runtime.startswith("core-ai") and bool(re.search(r"-ane\b", self.name))

    @property
    def folder(self):
        return HUB + "models--" + self.repo.replace("/", "--") + "/" if self.repo else ""


@dataclasses.dataclass(frozen=True)
class Drop:
    """One entry that may go: its path from the container's root, its bytes."""
    path: str
    size: int


@dataclasses.dataclass
class Store:
    """The app's container as read: {path from its root: bytes}, the phone's free bytes (None: not read), and the bundles
    whose copy to the phone began and is not whole: they do not count as there."""
    files: dict
    free: int | None = None
    cut: frozenset = frozenset()

    def under(self, folder):
        return {p: n for p, n in self.files.items() if p.startswith(folder)}

    def size(self, folder):
        return sum(self.under(folder).values())

    def whole(self, bundle, files):
        """Whether a bundle holds `files` ({path in it: bytes}), each in its size."""
        return all(self.files.get(f"{BUNDLES}{bundle}/{p}") == n for p, n in files.items())

    def caches(self, item):
        """What its engine wrote beside the model: in tmp/, or, by an app that keeps its versions apart, in a folder of its own there."""
        its = re.compile(re.escape(TMP) + r"(?:litert-[^/]+/)?" + re.escape(item.cached) + "_")
        return {p: n for p, n in self.files.items() if its.match(p)} if item.cached else {}

    def has(self, item):
        """Whether the row's model is there: a file of its name (or, in a listing that names no links, one of its size)."""
        if item.bundle:
            return item.bundle not in self.cut and BUNDLES + item.bundle + "/metadata.json" in self.files
        if item.staged and any(p.endswith("/" + item.file) if item.file else p.endswith(".safetensors")
                               for p in self.under(item.staged)):
            return True
        if not item.repo:
            return False
        there = self.under(item.folder)
        if any(p.endswith("/" + item.file) if item.file else p.endswith(".safetensors") for p in there):
            return True
        return bool(item.size) and any(abs(n - item.size) <= item.size * 0.005 for n in there.values())


# ---------------------------------------------------------------- what the rows need

@functools.lru_cache(maxsize=None)
def catalogs(extra_catalog=None):
    return prefetch_models.catalogs(extra_catalog)


@functools.lru_cache(maxsize=None)
def bundle_folders():
    """{Core AI model id: its folder}, as the app maps them."""
    text = (ROOT / "ios/BenchmarkApp/Sources/Runtimes/CoreAIRuntime.swift").read_text(encoding="utf-8")
    return dict(re.findall(r'case "([^"]+)":\s*return \("([^"]+)",', text))


@functools.lru_cache(maxsize=None)
def known_sizes():
    """{(runtime, model id): bytes of the measured files} (models/artifact-bytes.json; an arm's backend left out)."""
    with open(ROOT / "models" / "artifact-bytes.json", encoding="utf-8") as fh:
        entries = json.load(fh)["artifacts"]
    return {(re.sub(r"-(cpu|gpu|npu)$", "", a["arm"]), a["model_id"]): a["bytes"] for a in entries}


def items_of(cells_file, extra_catalog=None):
    """[Item] of the iPhone rows of a cells file, each model once, in the file's order. ValueError for a file whose rows
    the catalogs do not name."""
    catalog, sizes, folders = catalogs(extra_catalog), known_sizes(), bundle_folders()
    out = {}
    for row in prefetch_models.resolve_rows(ROOT / cells_file, "ios", catalog):
        if (row.runtime, row.model) in out:
            continue
        size = max(sizes.get((row.runtime, row.model)) or 0, row.estimate or 0) or None
        target = row.target or row.local_target
        if not size and row.runtime == "litert-lm" and target:
            # A weekly file in the extra catalog can be on the model list before its first measurement.
            size = prefetch_models.offline_sizes()[0].get((target.repo, target.primary))
        if row.runtime.startswith("core-ai"):
            item = Item(row.runtime, row.model, size, bundle=folders.get(row.model, ""))
        else:
            file = target.primary if target and row.runtime != "mlx-swift" else ""
            repo = row.staged_repo or (target.repo if target else "")
            item = Item(row.runtime, row.model, size, row.target.repo if row.target else "", file,
                        STAGED + row.runtime + "/" + repo.replace("/", "__") + "/" if repo else "",
                        cached=file if row.runtime == "litert-lm" else "")
        out[row.runtime, row.model] = item
    return list(out.values())


def catalog_file(named=None):
    """The extra catalog a run goes by: `named`, else BENCH_EXTRA_CATALOG, else the repo's own (relative to the repo)."""
    return ROOT / Path(named or os.environ.get("BENCH_EXTRA_CATALOG") or "models/extra-catalog.json").expanduser()


def catalog_names(path):
    """{"<runtime> <model id>"} of the models an extra catalog names."""
    return {f"{runtime} {m['id']}" for runtime, models in json.loads(Path(path).read_text(encoding="utf-8")).items()
            if not runtime.startswith("_") for m in models}


def lacks(store, items):
    """The items whose model is not on the phone."""
    return [i for i in items if (i.repo or i.bundle or i.staged) and not store.has(i)]


def to_come(store, items):
    """(bytes of the models that are missing, bytes of the caches the engines will write: LiteRT-LM beside the models it has
    none for, Core AI for every bundle, since the names of its entries do not tell whose they are)."""
    files = sum(i.size or 0 for i in {i.repo + i.file + i.bundle: i for i in lacks(store, items)}.values())
    caches = sum(int((i.size or 0) * CACHE_RATIO) for i in {i.cached: i for i in items if i.cached}.values()
                 if not store.caches(i))
    caches += sum(int((i.size or 0) * BUNDLE_CACHE_RATIO) for i in {i.bundle: i for i in items if i.bundle}.values())
    return files, caches


def no_room(store, items, first, spare):
    """The models of `items` that a run would download and that do not fit while `spare` bytes stay free. Those of `first`
    (names: the anchors) come first, then the smallest, each with the cache its engine writes beside it and next to the
    caches of what is there already: a run must not fill the phone, which costs more than the row."""
    missing = lacks(store, items)
    left, caches = store.free - spare, to_come(store, [i for i in items if i not in missing])[1]
    fits, out = {}, []
    for i in sorted((i for i in missing if i.repo), key=lambda i: (i.name not in first, i.size or 0)):
        if caches and i.name not in first:
            left, caches = left - caches, 0
        file = (i.repo, i.file)     # two rows can run one file
        if file not in fits:
            need = sum(to_come(store, [i]))
            fits[file] = need <= left
            left -= need if fits[file] else 0
        if not fits[file]:
            out.append(i)
    return out


def no_time(store, items, first, spare, rows):
    """The models of `items` that a run would download and that do not come in time, in no_room's order: the anchors'
    (`first`), then the smallest. `spare`: the seconds the run may take beyond its rows; `rows`: {item name: seconds of its
    rows}, which a model left out gives back."""
    missing = [i for i in lacks(store, items) if i.repo]
    left, come, out = spare + sum(rows.get(i.name, 0) for i in missing), set(), []
    for i in sorted(missing, key=lambda i: (i.name not in first, i.size or 0)):
        need = rows.get(i.name, 0) + (0 if (i.repo, i.file) in come else (i.size or 0) / DOWNLOAD_BPS)
        if need <= left:
            left -= need
            come.add((i.repo, i.file))
        else:
            out.append(i)
    return out


# ---------------------------------------------------------------- which file was measured

def model_files(store, items, hashes=None):
    """{row name: {"revision": .., "files": [{"file", "bytes", "sha256"}]}} of the models on the phone, as its listing tells
    them: the Hub cache names the blob of a weight file by its sha256 and the snapshot folder by the revision, so a file
    that changed under the same name shows. A Core AI bundle has neither: `hashes` ({folder: {file: (bytes, sha256)}}) are
    those of this host's copy, taken only when every file on the phone has the copy's size. A hash that is not known is
    None, never guessed."""
    out = {}
    for i in items:
        if i.bundle:
            there = {p[len(BUNDLES + i.bundle) + 1:]: n for p, n in store.under(BUNDLES + i.bundle + "/").items()}
            mine = (hashes or {}).get(i.bundle) or {}
            same = bool(there) and there == {p: n for p, (n, _) in mine.items()}
            files = [{"file": p, "bytes": n, "sha256": mine[p][1] if same else None} for p, n in sorted(there.items())]
            revision = None
        else:
            staged = {p: n for p, n in store.under(i.staged).items() if not i.file or p.endswith("/" + i.file)} if i.staged else {}
            if staged:      # the app takes a copy staged by hand first; its hash is not in its name
                files, revision = [{"file": p[len(i.staged):], "bytes": n, "sha256": None} for p, n in sorted(staged.items())], None
            else:
                hub = store.under(i.folder) if i.folder else {}
                blobs = {p.rsplit("/", 1)[1]: n for p, n in hub.items()
                         if re.fullmatch(r"blobs/[0-9a-f]{64}", p[len(i.folder):])}
                if i.file and i.size:       # a repo of several files: the blob of this one's size
                    blobs = {b: n for b, n in blobs.items() if abs(n - i.size) <= i.size * 0.005}
                    blobs = blobs if len(blobs) == 1 else {}
                revisions = {p[len(i.folder):].split("/")[1] for p in hub if p[len(i.folder):].startswith("snapshots/")
                             and (not i.file or p.endswith("/" + i.file))}
                revision = revisions.pop() if len(revisions) == 1 else None
                files = [{"file": i.file or None, "bytes": n, "sha256": b} for b, n in sorted(blobs.items())]
                if not files and hub:
                    files = [{"file": i.file or None, "bytes": None, "sha256": None}]
        if files:
            out[i.name] = {"revision": revision, "files": files}
    return out


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(1 << 22):
            digest.update(block)
    return digest.hexdigest()


def bundle_hashes(folder, cache, read=True):
    """{file: (bytes, sha256)} of this host's copy of a bundle, from `cache` (a json file) while a file's size and time stay
    as they were. `read`: hash what is not in it, a heavy step; else {} when a file is not."""
    try:
        with open(cache, encoding="utf-8") as fh:
            known = json.load(fh)
    except (OSError, ValueError):
        known = {}
    out, new = {}, False
    for name, size in sorted(bundle_files(folder).items()):
        path = Path(folder) / name
        key = f"{path}:{size}:{path.stat().st_mtime_ns}"
        if key not in known:
            if not read:
                return {}
            known[key], new = sha256_of(path), True
        out[name] = (size, known[key])
    if new:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache + ".new", "w", encoding="utf-8") as fh:
            json.dump(known, fh, indent=0)
        os.replace(cache + ".new", cache)
    return out


# ---------------------------------------------------------------- what may go

APP_NUMBER = r"[0-9]{8}\.[1-9][0-9]*"


def leftovers(store):
    """Temporary files left by completed downloads. The listing excludes directories."""
    return [Drop(p, n) for p, n in store.files.items() if re.fullmatch(r"tmp/CFNetworkDownload_[A-Za-z0-9]+\.tmp", p)]


def for_app(store, weekly):
    """The files the week's app sees and the other LiteRT folders by build (None when uncertain)."""
    current, folder = weekly.get("number"), weekly.get("litert_caches")
    certain = re.fullmatch(APP_NUMBER, str(current)) and (not folder or folder.endswith("-" + current))
    files, sizes = {}, {}
    for path, size in store.files.items():
        if not path.startswith(TMP) or (path.count("/") == 1 and not current):
            files[path] = size
        elif path.startswith(TMP + "litert-") and path.count("/") > 1:
            parent = TMP + path.split("/")[1]
            sizes[parent] = sizes.get(parent, 0) + size
    others = []
    for parent, size in sorted(sizes.items()):
        # EnginePins.liteRTCaches ends in the build number. The engine itself can contain dashes.
        match = re.fullmatch(rf"tmp/litert-[\w.-]+-({APP_NUMBER})", parent)
        number = match[1] if match and certain else None
        if number and number == current:
            if not folder or parent == TMP + folder:
                files.update(store.under(parent + "/"))
        else:
            others.append((number, Drop(parent, size)))
    return Store(files, store.free, store.cut), others


def removable(store, keep, others, done):
    """[Drop] in the order they may go: first the models the bench has run and no weekly run names (`others`), then those
    of the runs this week has made (`done`: a list per run, the one needed again last first), each with its caches; never
    one that `keep` (the runs still to come, the anchors) needs, nor anything the bench does not know."""
    folders, names = {i.folder for i in keep if i.repo}, {i.cached for i in keep if i.cached}
    weekly = {i.folder for run in done for i in run if i.repo} | folders
    weekly_names = {i.cached for run in done for i in run if i.cached} | names
    out = {}

    def take(items, folders, names):
        for i in items:
            if i.repo and i.folder not in folders and store.size(i.folder):
                out.setdefault(i.folder.rstrip("/"), Drop(i.folder.rstrip("/"), store.size(i.folder)))
            if i.cached and i.cached not in names:
                for path, size in store.caches(i).items():
                    out.setdefault(path, Drop(path, size))
    take(others, weekly, weekly_names)
    for run in done:
        take(run, folders, names)
    return list(out.values())


def room_for(store, need, drops):
    """The first of `drops` that make `need` bytes free, or None when all of them do not."""
    out, free = [], store.free
    for d in drops:
        if free >= need:
            break
        out.append(d)
        free += d.size
    return out if free >= need else None


def largest_others(store, known, n=3):
    """The largest folders of the app that the bench does not know: [(folder, bytes)]."""
    folders, caches = {}, {p for i in known for p in store.caches(i)}
    for path, size in store.files.items():
        parts = path.split("/")
        depth = 5 if path.startswith(HUB) else 3 if path.startswith((STAGED, BUNDLES)) else 2
        if path in caches:
            continue
        folder = "/".join(parts[:min(depth, max(1, len(parts) - 1))])
        folders[folder] = folders.get(folder, 0) + size
    mine = {i.folder.rstrip("/") for i in known if i.repo} | {BUNDLES + i.bundle for i in known if i.bundle}
    return sorted(((f, s) for f, s in folders.items() if f not in mine), key=lambda e: -e[1])[:n]


# ---------------------------------------------------------------- the phone

END_S = 10              # what a tool has to end by itself after a TERM; devicectl hands the signal on to the app it started


# How `call` runs a tool, run(cmd, timeout), where its caller has a way of its own: the evening check runs them under the
# phone's hold (dashboard_job.py phone_tool).
RUN = None


def call(cmd, timeout=CALL_S):
    """(exit code, output) of one device tool; 127 without the tool, 124 after `timeout`. However it ends, also when this
    process is told to stop, nothing the tool started lives on: the phone goes to the next program after it."""
    if RUN is not None:
        return RUN(cmd, timeout)
    p = None
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             errors="replace", start_new_session=True)
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out
    except subprocess.TimeoutExpired:
        return 124, f"no answer in {timeout:.0f} s"
    except OSError as e:
        return 127, f"{cmd[0]}: {e.strerror}"
    finally:
        if p is not None:
            end_group(p)
            p.stdout.close()


def end_group(p):
    """End everything a tool started (its process group, `p` its first process): a TERM, after END_S a KILL."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        end = time.monotonic() + END_S
        try:
            os.killpg(p.pid, sig)
            while time.monotonic() < end:
                p.poll()        # an ended first process that nobody has read still counts as one of the group
                os.killpg(p.pid, 0)
                time.sleep(0.05)
        except (ProcessLookupError, PermissionError):       # nobody left (macOS says EPERM of a group of ended ones)
            return


def usb_tool():
    return shutil.which("pymobiledevice3") or "/opt/homebrew/bin/pymobiledevice3"


def container(dev):
    return ["--device", dev["udid"], "--domain-type", "appDataContainer", "--domain-identifier", dev["app"]]


def read_free(dev):
    """The phone's real free bytes (AmountDataAvailable: without what iOS could purge), or None."""
    rc, out = call([usb_tool(), "lockdown", "get", "--domain", "com.apple.disk_usage", "--udid", dev["udid"]])
    m = re.search(r'"AmountDataAvailable":\s*(\d+)', out)
    return int(m[1]) if rc == 0 and m else None


def read_files(dev, deadline=None):
    """{path from the container's root: bytes} of every file of the app; Unread when the listing fails twice, does not
    look like the container, or `deadline` (epoch seconds) has come."""
    why = ""
    for _ in range(2):      # the first listing of a session can fail and the next one pass
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "files.json")
            left = CALL_S if deadline is None else min(CALL_S, deadline - time.time())
            if left <= 0:
                raise Unread("the time of the phone is over")
            rc, said = call(["xcrun", "devicectl", "device", "info", "files", *container(dev), "-j", out], timeout=left)
            if rc:
                why = f"devicectl exit {rc}: {' '.join(said.split())[-160:]}"
                continue
            try:
                with open(out, encoding="utf-8") as fh:
                    files = {e["relativePath"].lstrip("/"): int(e["metadata"]["size"])
                             for e in json.load(fh)["result"]["files"] if not e["resources"]["isDirectory"]}
            except (OSError, ValueError, KeyError, TypeError) as e:
                why = f"its listing has another shape ({type(e).__name__}: {e})"
                continue
        if any(p.startswith("Documents/") for p in files):
            return files
        why = f"its listing of {len(files)} files names no Documents folder"
    raise Unread(why)


def remove(dev, drop, timeout=REMOVE_S):
    """Delete one entry of the container -> '' or what went wrong. Only what `removable` can name."""
    if ".." in drop.path or not (drop.path.startswith(HUB + "models--") or drop.path.startswith(TMP)) or drop.path == TMP:
        return f"{drop.path} is not the bench's to delete"
    rc, out = call([usb_tool(), "apps", "rm", dev["app"], drop.path, "--udid", dev["udid"]], timeout=timeout)
    return "" if rc == 0 else " ".join(out.split())[-160:] or f"exit {rc}"


def bundle_files(folder):
    """{path in the folder: bytes} of a bundle on this host."""
    root = Path(folder)
    return {str(p.relative_to(root)): p.stat().st_size for p in root.rglob("*") if p.is_file()}


def bundle_lacks(store, item, source, sent=False):
    """The files of this host's copy that the phone does not have; `sent` (this evening): nor in the same size. A bundle of
    other sizes that was there before may be another export of the model: it is not this check's to replace."""
    there = store.under(BUNDLES + item.bundle + "/")
    return [p for p, n in bundle_files(source).items()
            if (there.get(BUNDLES + item.bundle + "/" + p) != n if sent else BUNDLES + item.bundle + "/" + p not in there)]


def send_bundle(dev, item, source, timeout):
    """Copy a bundle of this host into the app -> '' or what went wrong. A link is copied as the link itself, with exit
    code 0, and leads nowhere on the phone: a bundle that holds one is not sent."""
    links = sorted(p.relative_to(source).as_posix() for p in Path(source).rglob("*") if p.is_symlink())
    if links:
        return f"{len(links)} of its entries on this host are links, not files, the first {links[0]}"
    rc, out = call(["xcrun", "devicectl", "device", "copy", "to", *container(dev), "--source", str(source),
                    "--destination", BUNDLES + item.bundle], timeout=timeout)
    return "" if rc == 0 else " ".join(out.split())[-160:] or f"exit {rc}"


def send_catalog(dev, path):
    """Put an extra catalog where the app looks for it -> '' or what went wrong. Without it a model that only this file
    names ends as not_in_catalog, its download too. Twice: the first call of a session can fail and the next one pass."""
    for _ in range(2):
        rc, out = call(["xcrun", "devicectl", "device", "copy", "to", *container(dev), "--source", str(path),
                        "--destination", CATALOG])
        if rc == 0:
            return ""
    return " ".join(out.split())[-160:] or f"exit {rc}"


def app_run(dev, item, timeout, *options):
    """One short chat of a model in the app -> its console."""
    return call([sys.executable, str(ROOT / "scripts" / "iphone_screen.py"), "launch", "--",
                 "xcrun", "devicectl", "device", "process", "launch", "--console", "--terminate-existing",
                 "--device", dev["udid"], dev["app"], "--", "--yardstick-autorun", "--runtime", item.runtime,
                 "--model-id", item.model, "--task", "short-chat", *options], timeout=timeout)


def short_chat_rate(dev, item, timeout=900):
    """(decode tokens per second of the second of two short chats, or None; what went wrong)."""
    rc, out = app_run(dev, item, timeout, "--runs", "2")
    rates = re.findall(r"YARDSTICK_RUN_OK run=2 .*?\bdecode_tok_s=([\d.]+)", out)
    return (float(rates[-1]), "") if rates else (None, error_words(out) or f"no second run (exit {rc})")


def fetch_model(dev, item, timeout):
    """Have the app download a model, as it does at a run's first launch: one short chat of 16 tokens -> '' or the app's
    own words. Its record stays on the phone: a sitting takes only records that are newer than its own start."""
    rc, out = app_run(dev, item, timeout, "--runs", "1", "--max-tokens", "16")
    if "YARDSTICK_RUN_OK" in out:
        return ""
    said = [line for line in out.splitlines() if line.strip() and not line.startswith("LAUNCH_TIMING")]
    return error_words(out) or (said or [f"exit {rc}"])[-1][-160:]


# ---------------------------------------------------------------- why a cell has no number

FULL_START = "the phone's storage is full"
FULL = FULL_START + " (No space left on device)"
SILENT = "the app was launched and began nothing"
HALF = "a half-written entry in the phone's Core AI cache"


def error_words(text):
    """The reason of a failed launch in plain words, from the last error line the app printed; '' when it printed none."""
    lines = re.findall(r"YARDSTICK_(?:RUN_FAIL|FATAL)\b([^\n]*)", text)
    silent = re.search(r"YARDSTICK_SILENT .* in (\d+) s", text)
    if not lines and silent:
        return f"{SILENT} in {silent[1]} s"
    if not lines and re.search(r"signal 9\b|SIGKILL", text):
        return "iOS ended the app (signal 9), as it does for memory: a JetsamEvent on the phone names the process"
    if not lines:
        refused = re.findall(r"[^\n]*(?:CoreDeviceError error \d+|could not be, unlocked|specified device was not found|"
                             r"Device is not connected)[^\n]*", text)
        return "the phone refused the launch: " + " ".join(refused[-1].split())[:160] if refused else ""
    said = re.sub(r"^\s*(?:run=\d+\s*)?(?:error=)?", "", lines[-1]).strip()
    if "No space left on device" in said:
        return FULL
    if "not_in_catalog" in said:
        return "the app does not know this model: neither its build nor the list it was sent names it"
    if "runtime=core-ai" in text and re.search(r"No such file or directory|NSPOSIXErrorDomain Code=2\b", said):
        return f"{HALF} (No such file or directory): the app's cache has to be cleared"
    bundle = re.search(r"Core AI bundle '([^']+)' not found", said)
    if bundle:
        return f"the model bundle {bundle[1]} is not on the phone"
    return " ".join(said.split())[:200]


# ---------------------------------------------------------------- the runner's step

def main(argv=None):
    """`catalog`: send the extra catalog to the app when a row (stdin: "<runtime> <model id> <task> ...") needs it. Prints
    the models to leave out, as BENCH_ROWS_OUT has them, when it did not get there; the phone's own words go to stderr: what
    the runner writes into its campaign folder is committed."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["catalog"])
    ap.add_argument("--device", required=True)
    ap.add_argument("--app", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    path = catalog_file()
    if not path.is_file() and not os.environ.get("BENCH_EXTRA_CATALOG"):
        return 0
    names = catalog_names(path)
    rows = [name for name in dict.fromkeys(" ".join(line.split()[:2]) for line in sys.stdin) if name in names]
    if not rows:
        return 0
    said = "" if args.dry_run else send_catalog({"udid": args.device, "app": args.app}, path)
    state = f"did not reach the app: {said}" if said else "would go to the app" if args.dry_run else "is with the app"
    print(f"model list: {path.name} {state} ({len(rows)} models of this run are only in it)", file=sys.stderr)
    if said:
        print("\n".join(f"{name} {UNTOLD}" for name in rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
