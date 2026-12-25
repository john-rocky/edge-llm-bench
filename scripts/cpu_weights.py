"""LiteRT-LM's CPU weight cache for the package runners. Only a launch that loaded it counts."""
import hashlib
import json
from pathlib import Path
import re
import shutil

NOTE = "LiteRT-LM on the CPU keeps its weight cache. The launch that wrote it does not count."
BUILD = re.compile(r"XNNPack weight cache(?: build for|: written to)", re.I)
LOAD = re.compile(r"""XNNPack weight cache loaded from ['"](.+?\.xnnpack_cache)['"]""", re.I)


def root():
    return Path.home() / ".cache/edge-llm-bench/cpu-weights"


def folder(version, artifact, digest, native_prompt=None):
    """The full model digest and a short path on Windows, even with the engine's long file name."""
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("missing model SHA-256 for the CPU weight cache")
    key = f"package/{version}/{artifact}/{digest}"
    if native_prompt == "text":
        key += "/native-prompt=text"
    return root() / hashlib.sha256(key.encode()).hexdigest()


def existing(path):
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def require_space(size, spare, downloads=None):
    """One model file's worth per new weight file, plus any model downloads on this disk."""
    if size:
        place = existing(root())
        free = shutil.disk_usage(place).free
        extra = 0
        if downloads:
            folder, amount = downloads
            if existing(folder).stat().st_dev == place.stat().st_dev:
                extra = amount
        if free < size + spare + extra:
            more = f", {extra / 1e9:.1f} GB for downloads" if extra else ""
            raise ValueError(f"The disk has {free / 1e9:.1f} GB free. Allow {size / 1e9:.1f} GB for the CPU weight cache{more} "
                             f"and leave {spare / 1e9:.1f} GB free. Free some space and try again.")


def remember(directory, model):
    """Track the permanent input, never a comparison's temporary link. Several copies may share the weights."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    source = str(model.absolute())
    note = directory / ("source-" + hashlib.sha256(source.encode()).hexdigest())
    stat = model.stat()
    note.write_text(json.dumps([source, stat.st_size, stat.st_mtime_ns]), encoding="utf-8")


def prune():
    """On the next visit after the last source is removed or replaced, drop only our own XNNPACK files."""
    for directory in root().glob("*"):
        if directory.is_symlink() or not re.fullmatch("[0-9a-f]{64}", directory.name):
            continue
        notes = list(directory.glob("source-*"))
        if not notes:
            continue
        try:
            for note in notes:
                source, size, modified = json.loads(note.read_text(encoding="utf-8"))
                try:
                    stat = Path(source).stat()
                except FileNotFoundError:
                    continue
                if (stat.st_size, stat.st_mtime_ns) == (size, modified):
                    break
            else:
                for path in directory.glob("*.xnnpack_cache"):
                    path.unlink()
                for note in notes:
                    note.unlink()
                directory.rmdir()
        except (OSError, TypeError, ValueError):
            continue   # leave unknown files and busy directories alone


def snapshot(directory):
    """Nonempty XNNPACK files only. Replacing a file with one of the same size is a change too."""
    found = {}
    for path in directory.glob("*.xnnpack_cache"):
        if path.is_file() and not path.is_symlink():
            stat = path.stat()
            if stat.st_size:
                found[path] = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
    return found


def missing(directory, model=None):
    files = snapshot(directory)
    if model is None or not files:
        return not files
    # The package uses the file name, modification time in seconds and size. A fresh copy can have a new time.
    stat = model.stat()
    return directory / f"{model.name}_{int(stat.st_mtime)}_{stat.st_size}.xnnpack_cache" not in files


def evidence(before, after, output, path=Path):
    """Classify a launch on the host or from its saved snapshots, using the host's path rules."""
    # A model's reply can quote a log message. Only the load before the first pass counts.
    lines = [line for line in output.splitlines() if not line.startswith(("LITERTLM_RUN ", "LITERTLM_ANSWERS "))]
    if BUILD.search("\n".join(lines)) or any(before.get(p) != value for p, value in after.items()):
        return "built"
    opened = output.partition("LITERTLM_RUN ")[0]
    if after and before == after and any(path(name) in after for name in LOAD.findall(opened)):
        return "loaded"
    return "absent"


class Launch:
    """Take the evidence on both sides of the process, including its exit."""

    def __init__(self, directory, previous=None):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory = directory
        self.before = snapshot(directory)
        # One comparison can use several models. Each cache has its own previous launch.
        self.previous = previous
        self.changed = previous is not None and previous.get(directory, self.before) != self.before

    def state(self, output):
        after = snapshot(self.directory)
        return evidence(self.before, after, output)

    def finish(self, log, records, preparing=False):
        """Keep the evidence of a rejected start outside the tables, even when it was meant to count."""
        after = snapshot(self.directory)
        state = evidence(self.before, after, log.read_text(encoding="utf-8", errors="replace"))
        if self.previous is not None:
            self.previous[self.directory] = after
        for record in records:
            record["conditions"]["engineCache"] = dict(xnnpackWeightCache=state, gpuCache="absent")
            record["metrics"]["firstEver"] = state == "built"
        if not self.changed and state == ("built" if preparing else "loaded") and after:
            return
        reason = {"built": "the engine wrote or changed the CPU weight cache",
                  "loaded": "another launch had already prepared the CPU weight cache",
                  "absent": "the engine did not show that it loaded an unchanged CPU weight cache"}[state]
        if self.changed:
            reason = "the CPU weight cache changed between launches"
        with log.with_suffix(".jsonl.rejected").open("a", encoding="utf-8") as stream:
            for record in records:
                print(json.dumps(record, allow_nan=False), file=stream)
        raise ValueError(f"Not counted because {reason}.")


LEGACY_STAMP = "weight-cache-kept"


def recorded(record):
    """The CPU package's state, or None for a run with caching off. Only older Windows lists used kept/none."""
    c = record.get("conditions") or {}
    system = (record.get("device") or {}).get("systemName") or record.get("platform") or ""
    if not system.lower().startswith(("windows", "linux")) or record.get("runtime") not in ("litert-lm", "litert-lm-cpu"):
        return None
    cache = c.get("engineCache")
    if isinstance(cache, dict):
        return cache.get("xnnpackWeightCache")
    m = record.get("metrics") or {}
    if system.lower().startswith("windows") and (c.get("weightCache") == "kept" or
            "weightCache" not in c and LEGACY_STAMP in (m.get("harnessStamp") or "").split("+")):
        return "built" if c.get("weightCacheBuilt") or c.get("launchFirstEver") or m.get("firstEver") else "loaded"
    return None


def state_of_row(row):
    """Read the same state from a summary, including summaries that only stamped the cache mode."""
    for setting in (row.get("run_settings") or "").split("; "):
        if setting.startswith("CPU weight cache="):
            return setting.split("=", 1)[1]
    if row.get("platform") == "windows" and LEGACY_STAMP in (row.get("harness_stamp") or "").split("+"):
        return "built" if row.get("first_ever") == "True" else "loaded"
    return None


def windows_package(row):
    """One group per cache mode for the Windows package. Other programs have an empty key."""
    if row.get("platform") != "windows":
        return ""
    stamp = row.get("harness_stamp") or ""
    if "+package" in stamp or stamp.startswith("compare-windows") and row.get("runtime") == "litert-lm-cpu":
        return "on" if state_of_row(row) else "off"
    return ""


def excluded(row):
    state = state_of_row(row)
    return bool(state and (state != "loaded" or row.get("first_ever") == "True"))


def counted(record):
    """Old comparisons have no engineCache. A first launch has no place in a round, even in a busy comparison."""
    if state := recorded(record):
        return state == "loaded" and not (record.get("metrics") or {}).get("firstEver")
    cache = (record.get("conditions") or {}).get("engineCache")
    return not (record.get("metrics") or {}).get("firstEver") and (
        cache is None or isinstance(cache, dict) and cache.get("xnnpackWeightCache") == "loaded")


if __name__ == "__main__":
    # run_job.ps1 saves one snapshot on either side of the process.
    import sys
    print(json.dumps({str(p): values for p, values in snapshot(Path(sys.argv[1])).items()}))
