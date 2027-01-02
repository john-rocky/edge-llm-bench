"""Private copies for the PC count. Only the download process writes the list of parts."""
from contextlib import suppress
import errno
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import tempfile
import time
from urllib.parse import quote

from bench_common import file_busy, retry_file
import linux_answers as linux
from linux_answers import answers, maths

LOW, VERSION, RETRY = 75, 76, 77
BUSY, GUARD, MACHINE, LOAD, STALLED = 78, 79, 80, 81, 82
WAIT = {LOW: "low memory or disk", BUSY: "file busy", GUARD: "process guard failed",
        MACHINE: "unrecognized processor name", LOAD: "engine does not load", STALLED: "download stalled"}


def problem(exc):
    if file_busy(exc):
        return BUSY
    if (isinstance(exc, MemoryError)
            or getattr(exc, "errno", None) in (errno.ENOSPC, errno.ENOMEM, errno.EIO, getattr(errno, "EDQUOT", -1))
            or getattr(exc, "winerror", None) in (8, 14, 23, 39, 112, 1117, 1450, 1455)):
        return LOW
    text = str(exc).lower().replace("_", " ")
    if any(s in text for s in ("out of memory", "cannot allocate", "failed to alloc", "alloc failed",
                               "memory allocation failure", "resource exhausted", "cudaerrormemoryallocation", "memoryerror",
                               "unable to allocate", "allocation error", "insufficient memory", "malloc failed",
                               "out of device memory", "out of host memory", "cudamalloc failed",
                               "bad alloc", "no space left", "disk full", "paging file is too small",
                               "of this computer's memory", "not enough memory", "allocation failed")):
        return LOW


def plain(path):
    """Refuse links, including Windows junctions, at any level."""
    for p in (*reversed(path.parents), path):
        st = p.lstat()
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("link in the download path")
    return st


def leaf(name):
    if (not name or name in (".", "..") or name != PureWindowsPath(name).name
            or PureWindowsPath(name).is_reserved() or ":" in name or name.endswith((" ", "."))):
        raise ValueError("not a file name")
    return name


def remove_copy(path, inode, empty=False):
    if path.is_symlink() or not path.exists():
        return
    info = plain(path)
    if (info.st_ino == inode and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and (not empty or info.st_size == 0)):
        retry_file(path.unlink)


def fetch(f, folder, journal, floor, limit, pace=None):
    """A new, flat folder for each attempt, even for a file in a subfolder on the Hub. pace: bytes a second at most."""
    repo, rev = f["repo"], f["revision"]
    found, weights, available = answers.model_files.weight_files(repo, f["file"], rev)
    if found != rev or sum(x["size"] for x in weights.values()) > limit:
        raise ValueError("revision or size changed")
    names = list(weights)
    if not f["file"]:
        names += [n for n in answers.model_bits.MLX_SIDE_FILES if n in available]
    if shutil.disk_usage(folder).free < floor + sum(available[n]["size"] for n in names):
        return LOW
    files = {}
    due = 0
    for name in names:
        path = folder / leaf(name.split("/")[-1])
        part = path.with_name(path.name + ".part")
        plain(folder)
        url = f"{answers.model_bits.HUB}/{repo}/resolve/{rev}/{quote(name)}"
        with part.open("xb", buffering=0) as out:
            files[path.name] = plain(part).st_ino
            try:
                maths.write(journal, files)
            except BaseException:
                out.close()
                with suppress(OSError, ValueError):
                    remove_copy(part, files[path.name], empty=True)
                raise
            with answers.model_bits.open_hub(url) as source:
                while block := source.read1(1 << 20):
                    out.write(block)
                    if pace:    # A slow stretch is not made up for afterwards.
                        now = time.monotonic()
                        due = max(due, now - .25) + len(block) / pace
                        time.sleep(max(0, due - now))
            if out.tell() != available[name]["size"]:
                raise ValueError("short download")
        if plain(part).st_ino != files[path.name]:
            raise ValueError("partial download changed")
        # Windows rename also refuses a file that appears after the check.
        if os.path.lexists(path):
            raise FileExistsError("model name in use")
        retry_file(part.rename, path)
    return 0


class History(linux.History):
    write = staticmethod(maths.write)

    def __init__(self, work):
        super().__init__(work)
        self.cleanup_path = work / "cleanup.json"
        self.cleanup = json.loads(self.cleanup_path.read_bytes()) if self.cleanup_path.exists() else []

    def strike(self, f, version, code, progress):
        causes = self.attempts(f, version)
        saved = self.failures[self.key(f)]
        replies = progress.read_bytes().count(b"\n") - 1 if progress and progress.exists() else 0
        if replies > saved.get("replies", 0):
            causes.clear()
            saved["replies"] = replies
        causes[code] = causes.get(code, 0) + 1
        maths.write(self.path, self.failures)

    def begin(self, f):
        if self.key(f) in self.fetched:
            raise FileExistsError("old download still marked")
        work = self.path.parent
        plain(work)
        folder = Path(tempfile.mkdtemp(prefix="model-", dir=work))
        self.fetched[self.key(f)] = dict(folder=folder.name, inode=plain(folder).st_ino)
        maths.write(self.fetched_path, self.fetched)
        return folder

    def folder(self, mark):
        folder = self.path.parent / leaf(mark["folder"])
        if not folder.name.startswith("model-") or plain(folder).st_ino != mark["inode"]:
            raise ValueError("download folder changed")
        return folder

    @staticmethod
    def files(folder):
        journal = folder.with_suffix(".json")
        if not journal.exists():
            return {}
        plain(journal)
        return json.loads(journal.read_bytes())

    def remove(self, key):
        mark = self.fetched.get(key)
        if not mark:
            return
        if not self.cleaned(mark) and mark not in self.cleanup:
            # Save the old folder's identity before freeing this key for a new attempt.
            self.cleanup.append(mark)
            maths.write(self.cleanup_path, self.cleanup)
        del self.fetched[key]
        maths.write(self.fetched_path, self.fetched)

    def retry_cleanup(self, check):
        for mark in self.cleanup.copy():
            check()
            if self.cleaned(mark):
                self.cleanup.remove(mark)
                maths.write(self.cleanup_path, self.cleanup)

    def cleaned(self, mark):
        try:
            folder = self.folder(mark)
            with suppress(FileNotFoundError):
                for name, inode in self.files(folder).items():
                    remove_copy(folder / leaf(name), inode)
                    remove_copy(folder / (name + ".part"), inode)
            remaining = list(folder.iterdir())
            if any(p.name.lower().endswith(".part") for p in remaining):
                raise ValueError("unfinished download")
            if not remaining:
                retry_file(folder.rmdir)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.notes.append("A download could not be removed (file busy)." if file_busy(exc)
                              else "A download could not be removed.")
            return False
        return True
