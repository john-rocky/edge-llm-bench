"""Which compiled Core AI copy has this Mac program loaded? Used by bench_matrix_mac.sh."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

CACHE = Path(os.environ.get("BENCH_COREAI_CACHE_DIR") or Path.home() / "Library/Caches/coreai-cache")
NOTES = Path(os.environ.get("BENCH_COREAI_LOADS") or Path.home() / ".cache/edge-llm-bench/coreai-loads.tsv")


def newest(copy):
    def failed(error):
        raise error

    stamp = copy.stat().st_mtime_ns
    for root, dirs, files in os.walk(copy, onerror=failed):
        for name in dirs + files:
            stamp = max(stamp, (Path(root) / name).lstat().st_mtime_ns)
    return stamp


def notes():
    try:
        lines = NOTES.read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return {}
    rows = {}
    for line in lines:
        fields = line.split("\t")
        if len(fields) == 4:
            rows[fields[0]] = fields[1:]
    return rows


def update(copy, sha):
    rows = notes()
    if sha and copy.is_dir():
        rows[str(copy)] = [sha, str(newest(copy)), str(time.time_ns())]
    elif rows.pop(str(copy), None) is None:
        return
    NOTES.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=NOTES.parent, delete=False) as f:
        for folder, fields in rows.items():
            print(folder, *fields, sep="\t", file=f)
    os.replace(f.name, NOTES)


def date(ns):
    return datetime.fromtimestamp(ns / 1e9).strftime("%Y-%m-%d %H:%M")


def check(program, bundle, build):
    main = json.loads((bundle / "metadata.json").read_text()).get("assets", {}).get("main", "")
    path = bundle / main / "main.hash"
    key = path.read_bytes() if path.is_file() else b""
    if len(key) != 32:
        print("skip\t-\t-\tno main.hash for this export")
        return
    if not build or build in (".", "..") or "/" in build:
        sys.exit("cannot identify the macOS build")
    copy = CACHE.absolute() / build / program.name / key.hex()
    if any(c in str(copy) for c in "\t\n\r"):
        sys.exit("cannot record the compiled copy's path")
    sha = hashlib.sha256()
    with program.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(block)
    digest = sha.hexdigest()
    if not copy.is_dir():
        print("missing", copy, digest, "there is no compiled copy yet", sep="\t")
        return
    stamp, built = newest(copy), program.stat().st_mtime_ns
    last = notes().get(str(copy))
    if last and last[0] != digest:
        why = "another build of the program last loaded the compiled copy"
    elif last:
        # An older copy can work. Once loaded, its date must still match, even if it went backwards.
        if last[1] == str(stamp) and last[2].isdecimal() and stamp <= min(int(last[2]), NOTES.stat().st_mtime_ns):
            print("trusted", copy, digest, "this program already loaded the compiled copy", sep="\t")
            return
        why = "the compiled copy changed since this program loaded it"
    elif stamp < built:
        why = f"the compiled copy is older than the program (copy {date(stamp)}, program {date(built)})"
    else:
        why = "there is no note that this program loaded the compiled copy"
    print("present", copy, digest, why, sep="\t")


def set_aside(copy):
    # Never move a different program's copy through a link under the cache root.
    if any(p.is_symlink() for p in (copy, copy.parent, copy.parent.parent)) or not copy.is_dir():
        sys.exit("cannot safely set aside the compiled copy")
    when = datetime.now()
    while True:
        target = copy.with_name(f"{copy.name}.set-aside-{when:%Y%m%d-%H%M%S}")
        if not os.path.lexists(target):
            copy.rename(target)
            print(target.name)
            return
        when += timedelta(seconds=1)


if __name__ == "__main__":
    action, path, *args = sys.argv[1:]
    if action == "check":
        check(Path(path), Path(args[0]), args[1])
    elif action == "aside":
        set_aside(Path(path))
    elif action == "note":
        update(Path(path), args[0])
    elif action == "forget":
        update(Path(path), None)
    elif action == "error":
        lines = Path(path).read_text(errors="replace").splitlines()
        errors = [s for s in lines if "error" in s.lower()]
        line = next((s.strip() for s in reversed(errors or lines) if s.strip()), "Core AI could not load the model")
        for home in (os.environ.get("BENCH_MODEL_HOME"), os.environ["HOME"]):
            if home:
                line = line.replace(home, "~")
        print(line[:200])
