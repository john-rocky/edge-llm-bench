"""LiteRT-LM's CPU weight cache for the package runners. Only a launch that loaded it counts."""
import hashlib
import json
from pathlib import Path
import re

NOTE = "LiteRT-LM on the CPU keeps its weight cache. The launch that wrote it does not count."
BUILD = re.compile(r"XNNPack weight cache(?: build for|: written to)", re.I)
LOAD = re.compile(r"""XNNPack weight cache loaded from ['"]([^'"]+)['"]""", re.I)


def root():
    return Path.home() / ".cache/edge-llm-bench/cpu-weights"


def folder(version, artifact, digest):
    """The full model digest and a short path on Windows, even with the engine's long file name."""
    build = hashlib.sha256(f"package/{version}/{artifact}".encode()).hexdigest()
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("missing model SHA-256 for the CPU weight cache")
    return root() / digest / build[:32]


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


class Launch:
    """Take the evidence on both sides of the process, including its exit."""

    def __init__(self, directory):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory = directory
        self.before = snapshot(directory)

    def state(self, output):
        after = snapshot(self.directory)
        # A model's reply can quote a log message. An engine opened for questions behind the runs cannot prove a load either.
        lines = [line for line in output.splitlines() if not line.startswith(("LITERTLM_RUN ", "LITERTLM_ANSWERS "))]
        if BUILD.search("\n".join(lines)) or any(self.before.get(p) != value for p, value in after.items()):
            return "built"
        opened = output.partition("LITERTLM_RUN ")[0]
        if after and self.before == after and any(Path(name) in after for name in LOAD.findall(opened)):
            return "loaded"
        return "absent"

    def finish(self, log, records, preparing=False):
        """Keep the evidence of a rejected start outside the tables, even when it was meant to count."""
        state = self.state(log.read_text(encoding="utf-8", errors="replace"))
        for record in records:
            record["conditions"]["engineCache"] = dict(xnnpackWeightCache=state, gpuCache="absent")
            record["metrics"]["firstEver"] = state == "built"
        if state == ("built" if preparing else "loaded") and snapshot(self.directory):
            return
        reason = {"built": "the engine wrote or changed the CPU weight cache",
                  "loaded": "another launch had already prepared the CPU weight cache",
                  "absent": "the engine did not show that it loaded an unchanged CPU weight cache"}[state]
        with log.with_suffix(".jsonl.rejected").open("x", encoding="utf-8") as stream:
            for record in records:
                print(json.dumps(record, allow_nan=False), file=stream)
        raise ValueError(f"Not counted because {reason}.")


def counted(record):
    """Old comparisons have no engineCache. A first launch has no place in a round, even in a busy comparison."""
    cache = (record.get("conditions") or {}).get("engineCache")
    return not (record.get("metrics") or {}).get("firstEver") and (
        cache is None or isinstance(cache, dict) and cache.get("xnnpackWeightCache") == "loaded")
