"""The files that travel with a cloud phone's records."""
import gzip
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import zlib

LEFT_OUT = re.compile(r"^ddp-raw(?:/|$)|(^|/)(execution-[^/]+/logcat\.txt|system\.log|[^/]*\.ips(?:\.\w+)?|\.DS_Store|\._[^/]*)$")


def member(info):
    """Keep the per-run logs and session outputs that the import reads."""
    if (info.isdir() or info.isfile()) and not LEFT_OUT.search(info.name.partition("/")[2]):
        return info


MAX_FILES = 20000
MAX_BYTES = 128 * 1024 * 1024


class Invalid(ValueError):
    pass


class Limits:
    def __init__(self):
        self.count = self.size = 0

    def add(self, size):
        self.count += 1
        self.size += size
        if self.count > MAX_FILES or size < 0 or self.size > MAX_BYTES:
            raise Invalid("too many files or too many bytes in one archive")


def unpack(source, name, scratch, limits):
    """Write only ordinary files below name in a fresh directory. Bound the gzip stream including tar headers."""
    folder = Path(scratch, name)
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise Invalid("invalid archive name")
    seen = set()
    try:
        with tempfile.TemporaryFile(dir=scratch) as plain:
            with gzip.GzipFile(fileobj=source, mode="rb") as packed:
                while data := packed.read(1024 * 1024):
                    if plain.tell() + len(data) > MAX_BYTES + MAX_FILES * 2048:
                        raise Invalid("too many bytes in the compressed stream")
                    plain.write(data)
            plain.seek(0)
            with tarfile.open(fileobj=plain, mode="r:") as tar:
                for item in tar:
                    limits.add(item.size)
                    parts = item.name.split("/")
                    if parts[0] != name or any(p in ("", ".", "..") or "\\" in p or "\0" in p for p in parts):
                        raise Invalid("a path outside the archive's own folder")
                    if item.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE) or item.issparse():
                        raise Invalid("a link or special file in the archive")
                    if item.name in seen:
                        raise Invalid("a repeated path in the archive")
                    seen.add(item.name)
                    path = Path(scratch, *parts)
                    if item.isdir():
                        if item.size:
                            raise Invalid("a directory with data in the archive")
                        path.mkdir(parents=True, exist_ok=True)
                    else:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with tar.extractfile(item) as src, path.open("xb") as dest:
                            shutil.copyfileobj(src, dest)
    except (OSError, EOFError, tarfile.TarError, zlib.error, OverflowError) as exc:
        raise Invalid("cannot unpack the archive") from exc
    if not folder.is_dir():
        raise Invalid("no folder of the archive's name")
    return os.fspath(folder)
