"""Join the readers, chooser, independent check, watch and page."""
import argparse
from contextlib import contextmanager, ExitStack
from copy import deepcopy
from datetime import datetime
import errno
import hashlib
import importlib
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
from time import monotonic, time_ns
from urllib.parse import quote

try:
    import fcntl
except ImportError:
    fcntl = None
    try:
        import msvcrt
    except ImportError:
        msvcrt = None

OPEN_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
MASK = all(hasattr(signal, name) for name in ("pthread_sigmask", "sigpending", "sigwait"))
STOP = {signal.SIGINT, signal.SIGTERM}
if hasattr(signal, "SIGBREAK"):
    STOP.add(signal.SIGBREAK)

DATA = VIEW, PAIRS, INPUTS, FOLDERS = ("view.json", "pairs.json", "inputs.json", "folders.json")
WATCH, INDEX = "watch.json", "index.html"
OUTPUTS = (*DATA, WATCH, INDEX)
MANIFEST = ".next-make.outputs"
REJECTED = "not-built"
FAULTS = "faults.txt"
PAGE = "page"
LOOKED_INTO = (".ds_store", "desktop.ini", "thumbs.db")
DIAGNOSTICS = tuple(f"{REJECTED}/{name}" for name in (*DATA, WATCH, FAULTS))
COMMAND = "next/make.py"
REFUSED = 2  # The page builder's exit code for a view it refuses.
CHECKS = TABLE, PLACEMENT, CONTRACT, BUILD, DRAWN = (
    "check.faults", "placement.placed", "contract.faults + check_words", "page/build.py", "page/check_drawn.py")
NO_NODE = "The drawn page was not checked: this machine has no Node."

HERE = Path(__file__).resolve().parent
RAW = HERE.parent / "results/raw"
if not __package__:
    sys.path.insert(0, str(HERE.parent))


# Use these adapters for older module interfaces. Omit an entry to call the function directly. Never retry a failed import.
# read_lists.read -> lists.load only when absent (keys and diagnostics).
TODAY = {
    "read_lists.read": None if (HERE / "read_lists.py").exists() else lambda *p, broken="stop": legacy_lists(*p),
    "read.went": lambda records, where: getattr(module("read"), "went", destinations)(records, where),
    "check.faults": lambda *args, **kwargs: checker()(*args, **kwargs),
}

# Discover components independently. Publication needs all of CHECKS to finish.
# A finding has text, and where applicable row, views, number, runtimes or of.
# The build ignores next.oracle. The checker can compare rankings with the legacy leaderboard
# when the build reads this checkout's complete results/raw folder.
OPTIONAL = {
    "read_lists.read": "read_lists.py",
    "for_page.add": "for_page.py",
    "watch.watch": "watch.py",
    BUILD: BUILD,
}


def module(name):
    return importlib.import_module("next." + name)


def function(name):
    package, _, attr = name.rpartition(".")
    return getattr(module(package), attr)


def call(name, *args, **kwargs):
    return (TODAY.get(name) or function(name))(*args, **kwargs)


def timestamp(text):
    """A date, a time and an offset (or Z): the form the page asks of `made.at`."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
                        text, re.ASCII):
        raise ValueError(text)
    datetime.fromisoformat(text[:19])
    return text


def made(args, began):
    """Return the build time and record source for choose.choose.

    By default, at records the command's start time with its UTC offset.
    The source defaults to the name of the first records folder in processing order.
    The caller can override either value and supply a link. No external command is needed.
    """
    folder = Path(nameless(str(in_order(args.records)[0].path.resolve())))
    result = {"at": args.made_at or began.isoformat(timespec="seconds"),
              "source": args.made_source or folder.name or str(folder)}
    if args.made_link:
        result["link"] = args.made_link
    return result


def earlier_watch(out, before):
    """Read the previous watch.json from --out so watch can identify new results."""
    if not before or WATCH not in before[1]:
        return None
    try:
        with open_regular(out / WATCH) as stream:
            return json.load(stream)
    except (OSError, ValueError) as error:
        report(f"watch.watch: the earlier {WATCH} cannot be read ({error}): everything counts as new.")
        return None


def list_paths(explicit):
    paths = [HERE / "lists"]
    mine = Path(os.environ.get("BENCH_MINE", HERE.parent / "mine/lists"))
    if "BENCH_MINE" in os.environ or mine.exists():
        paths.append(mine)
    return [*paths, *explicit]


# Adapt lists.load from older installations that return arrays and lack a BrokenList exception.
def legacy_lists(*paths):
    loader = module("lists")
    try:
        arrays = loader.load(paths)
    except (ValueError, AttributeError, TypeError):
        errors = list(list_errors(paths, loader.KEYS))
        if errors:
            raise ValueError("\n".join(errors)) from None
        raise

    tables = {}
    for name, entries in arrays.items():
        table = tables[name] = {}
        for i, entry in enumerate(entries, 1):
            key = legacy_key(entry, loader.KEYS.get(name, ()), i)
            if key in table:
                raise ValueError(f"{name}: cannot preserve key {key!r}")
            table[key] = entry
    return tables


def legacy_key(item, fields, position):
    if item.get("id") is not None:
        return item["id"]
    values = tuple(item.get(k) for k in fields)
    return values[0] if len(values) == 1 else values or position


def list_errors(paths, keys):
    """On loader failure only, locate bad entries using its own line boundaries."""
    for root in paths:
        if (root / "lists").is_dir():
            root /= "lists"
        for path in sorted(root.glob("*.jsonl")):
            seen = set()
            lines = path.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
            for n, line in enumerate(lines, 1):
                if not line.strip():
                    continue
                try:
                    line.encode("utf-8", "surrogateescape").decode("utf-8")
                    item = json.loads(line)
                    if not isinstance(item, dict):
                        raise ValueError("expected a JSON object")
                    key = legacy_key(item, keys.get(path.stem, ()), n)
                    if key in seen:
                        raise ValueError(f"repeated key {key!r}")
                    seen.add(key)
                except (ValueError, TypeError) as exc:
                    yield f"{path}:{n}: {exc}"


def checker():
    return getattr(module("check"), "faults", None) or function("check.table.faults")


def no_launch(records):
    """The rows of the reader's list that stand behind no launch (a copy of a counted file apart)."""
    return [row for row in records
            if isinstance(row, dict) and not row.get("to") and row.get("went") != "duplicate"]


def receipts(launches, records, tables, opts):
    """Group records that produced no launch into left_out entries.

    A file of another kind, a file or a line that cannot be read: the reader's list has a row
    for each (its `to` is empty) and says there what only the reader can know, the `set` and
    the ids that the file gives. One entry for each set and sentence: `launches` 0, `what` and
    `source` the first source of the group in the order of the text, an id only where every
    file of the group has the same one. A row is listed where its machine is public, or where
    it names none and its set has launches, all of public machines. Nothing here works a set
    or an id out of a path. Every row that comes here tells its set: build() has stopped the
    run for one that does not.
    """
    told = no_launch(records)
    test_system = module("read").TEST_SYSTEM
    known = tables.get("machines", {})

    def hidden(machine):
        return known.get(machine, {}).get("public") is False and not opts.get("inside")

    machines, groups = {}, {}
    for launch in launches:
        machines.setdefault(launch.get("set"), set()).add(launch.get("machine"))
    for row in told:
        mine = [row["machine"]] if row.get("machine") else machines.get(row["set"], ())
        if mine and not any(map(hidden, mine)):
            groups.setdefault((row.get("machine") if row.get("why") == test_system else row["set"], row.get("why")), []).append(row)
    links = tables.get("options", {}).get("source_base", {}).get("links", {})
    # The page's choices are the names of the lists and of the launches. Another name stands in the linked record alone.
    names = {key: {*tables.get(key + "s", ()), *(launch.get(key) for launch in launches)} for key in ("machine", "processor", "model", "task", "runtime")}
    entries = []
    for (_, why), files in groups.items():
        first = min(row["source"] for row in files)
        same = {key: files[0][key] for key in names if files[0].get(key) and files[0][key] in names[key] and all(row.get(key) == files[0][key] for row in files)}
        device = dict(machine=m, what=known[m].get("label", m)) if (m := same.get("machine")) in known else dict(what=m or "Unknown machine")
        device["what"] += f", {len(files):,} record{'s' * (len(files) != 1)}"
        entries.append(dict(source=links.get(first, first), why=why) |
                       (device if why == test_system else dict(same, what=first)) | dict(launches=0))
    return entries


def differences(answer):
    # Keep structured findings in the order supplied by the checker.
    # For older checkers, flatten each message to one line, sort the messages and wrap each in a text field.
    answer = list(answer)
    if answer and all(isinstance(entry, str) for entry in answer):
        return [{"text": text} for text in sorted(" ".join(entry.splitlines()) for entry in answer)]
    for place, entry in enumerate(answer):
        if not isinstance(entry, dict) or not isinstance(entry.get("text"), str) or not entry["text"].strip():
            raise ValueError(f"entry {place} of the answer has no text")
    return answer


def options(tables, quiet=False):
    # Page fields travel in the original keyed tables to for_page.add.
    result = {}
    for item in tables.get("options", {}).values():
        key = item["id"]
        if key in ("title", "legend", "source_base"):
            continue
        if "value" not in item:
            if not quiet:
                report(f"read_lists.read: option {key!r} has no value")
            continue
        result[key] = item["value"]
    return result


def check_compatibility(opts):
    # Both consumers use the view's against and one_day fields, not these switches.
    for key, value in opts.items():
        if key in ("best_across", "best_days") or (key == "best_against" and value != "shown"):
            raise ValueError(f"choose.choose and check.faults cannot use option {key!r} = {value!r}")
    # The list reader validates option names and value types. It names the file and
    # line for each error. For example, it rejects a string for the Boolean option
    # inside, so this command need not check the value again.


# If read.went is missing, resolve launch IDs to result numbers or exclusion reasons here.
def destinations(records, where):
    for item in records:
        if item["went"] in ("unreadable", "duplicate"):
            yield dict(item, to=[])
            continue
        numbers, reasons = [], []
        for launch in item["to"]:
            target = where[launch]
            if isinstance(target, list):
                numbers.extend(target)
            else:
                reasons.append(target)
        if numbers:
            yield dict(item, went="number", to=numbers, why=None)
        elif reasons:
            yield dict(item, went="left-out", to=[], why="; ".join(reasons))
        else:
            raise ValueError(f"No destination for {item['source']}")


def identity(info):
    return info.st_dev, info.st_ino


def located(path):
    try:
        return identity(path.lstat())
    except FileNotFoundError:
        return None


class Refusal(Exception):
    pass


class Busy(Exception):
    """Another run holds --out. Nothing is wrong with what was asked for: the end is 1, not 2."""


# Exit 0 means the build succeeded, including a checked page with omissions.
# UNUSABLE: nothing is written, because the command line, what the command was
# given cannot be used (a mistyped argument, --records that is no folder, an --out that is
# refused, an option of another kind). FAILED: nothing is written, because of
# a fault while working on something that was right to ask for.
UNUSABLE, FAILED = 2, 1


def refuse(reason):
    raise Refusal(f"{reason}. --out must be a folder of its own")


def overlaps(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def nameless(text):
    """Mask the user name in a folder path. If the formatter is absent, leave the path for the table checker to inspect."""
    return getattr(module("for_page"), "folder", str)(text) if (HERE / "for_page.py").is_file() else text


class RecordsFolder:
    """Keep the spelling, display prefix and actual reading location separate.

    The table can be handed on, so neither the prefix nor folders.json names a person's own folder."""
    def __init__(self, argument):
        self.typed, self.argument = argument, nameless(argument)
        self.name = nameless(argument.replace(os.sep, "/").removeprefix("./").rstrip("/"))
        self.path = Path(argument)
        root = self.path.resolve()
        raw = root / "results/raw"
        self.root = raw.resolve() if raw.is_dir() else root


def destination(path, records):
    # Resolve ancestor links but never dereference a final link as a destination.
    if path.is_symlink():
        refuse(f"{path} is a link")
    if path.exists() and not path.is_dir():
        refuse(f"{path} is a file")
    out = path.resolve()
    roots = []
    names = {}
    for item in records:
        folder = item.path
        if item.name in names:
            raise Refusal(f"--records {names[item.name]} and --records {item.typed} have the same name in the table: {item.name}.")
        names[item.name] = item.typed
        if not folder.is_dir():
            light = "" if folder.resolve() != HERE.parent / "results" / "raw" else " This clone was made without it: `git sparse-checkout disable` downloads it (about 1 GB)."
            raise Refusal(f"--records {folder} is not a directory.{light}")
        places = {folder.resolve(), item.root}
        if any(overlaps(out, root) for root in places):
            raise Refusal(f"{path} overlaps --records {folder} and --out must be a folder of its own.")
        for other, previous in roots:
            if any(overlaps(a, b) for a in places for b in previous):
                raise Refusal(f"--records {folder} overlaps --records {other}.")
        roots.append((folder, places))
    if HERE.is_relative_to(out):
        refuse(f"{path} contains the program")
    return out


class Stops:
    """One interruption per run, including while its cleanup is unwinding."""

    def __init__(self):
        self.depth = 0
        self.pending = False
        self.delivered = False

    def __call__(self, number, frame):
        self.pending = True
        self.check()

    def check(self):
        if self.pending and not self.depth and not self.delivered:
            self.delivered = True
            raise KeyboardInterrupt


@contextmanager
def handling_stops():
    # SIGINT may be ignored. Reuse the same guard through any active signal.
    for number in STOP:
        handler = signal.getsignal(number)
        if isinstance(handler, Stops):
            yield handler
            return
    handler = Stops()
    with ExitStack() as stack:
        for number in STOP:
            if signal.getsignal(number) == signal.SIG_IGN:
                continue
            try:
                previous = signal.signal(number, handler)
            except (OSError, ValueError):
                if number == signal.SIGTERM:
                    continue
                raise
            stack.callback(signal.signal, number, previous if previous is not None else signal.SIG_DFL)
        yield handler


@contextmanager
def deferring():
    # Keep the handler installed across steps. A second stop must not interrupt
    # rollback or the removal of staging files after the first was delivered.
    with handling_stops() as stops:
        stops.depth += 1
        try:
            yield stops
        finally:
            stops.depth -= 1
            stops.check()


@contextmanager
def creating():
    # Register cleanup before a pending interrupt can unwind the caller.
    if not MASK:
        with deferring() as stops:
            yield stops
        return
    # A blocked, ignored signal can still appear in sigpending().
    active = {number for number in STOP if signal.getsignal(number) != signal.SIG_IGN}
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, active)
    try:
        yield active
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, blocked)


@contextmanager
def parents(folder):
    created = []
    try:
        for path in reversed((folder, *folder.parents)):
            if not path.exists():
                with creating():
                    try:
                        path.mkdir()
                    except FileExistsError:
                        continue
                    created.append((path, located(path)))
        yield
    finally:
        with deferring():
            for path, original in reversed(created):
                if located(path) != original or os.listdir(path):
                    break
                path.rmdir()


def busy(out, info):
    since = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    return Busy(f"--out {out} is locked since {since}.")


@contextmanager
def locked(out):
    """Reuse an abandoned lock. Never read the byte that msvcrt locks."""
    lock = out.with_name(f".{out.name}.next-make.lock")
    flags = (os.O_RDONLY if fcntl else os.O_RDWR) | OPEN_FLAGS
    fd = owned = None
    created = False
    try:
        with deferring():
            try:
                if not hasattr(os, "O_NOFOLLOW"):
                    regular(lock)
                fd = os.open(lock, flags)
            except FileNotFoundError:
                try:
                    fd = os.open(lock, flags | os.O_CREAT | os.O_EXCL, 0o600)
                    created = True
                except FileExistsError:
                    raise busy(out, lock.lstat()) from None
            info = os.fstat(fd)
            if not single_file(info):
                refuse(f"unsafe lock {lock}")
            if fcntl:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as error:
                    if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                        raise busy(out, os.fstat(fd)) from None
                    if created:
                        owned = identity(info)
                    raise
            else:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                except (BlockingIOError, PermissionError):
                    raise busy(out, os.fstat(fd)) from None
            if located(lock) != identity(info):
                raise Busy(f"--out {out} lock changed")
            taken = time_ns()
            if created:
                owned = identity(info)
        # Even the timestamp of an abandoned lock survives a refused repair.
        try:
            sweep(out)
            moves, whole, empty = recovery_plan(out)
        except (Refusal, OSError) as error:
            reason = str(error).removesuffix(". --out must be a folder of its own")
            raise Refusal(f"cannot recover {out} because {reason}.") from None
        with deferring():
            if info.st_size == 0:
                owned = identity(info)
            os.utime(lock, ns=(taken, taken))
        recover(out, moves, whole, empty)
        yield inspect_output(out)
    finally:
        with deferring():
            if fd is not None:
                if fcntl is None and msvcrt:
                    os.close(fd)
                    if owned and located(lock) == owned:
                        try:
                            lock.unlink()
                        except FileNotFoundError:
                            pass
                        except PermissionError as error:
                            # A new owner can open between close and unlink.
                            if error.errno != errno.EACCES or getattr(error, "winerror", 32) != 32:
                                raise
                else:
                    try:
                        if owned and located(lock) == owned:
                            lock.unlink()
                    finally:
                        os.close(fd)


def single_file(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate manifest field")
    return obj


def regular(path):
    info = path.lstat()
    if not single_file(info):
        refuse(f"{path} must be a regular file without links")
    return info


@contextmanager
def open_regular(path):
    info = regular(path)
    flags = os.O_RDONLY | OPEN_FLAGS | getattr(os, "O_BINARY", 0)
    with ExitStack() as stack:
        with deferring():
            fd = os.open(path, flags)
            stack.callback(os.close, fd)
            stream = stack.enter_context(os.fdopen(fd, "rb", closefd=False))
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            refuse(f"{path} changed")
        yield stream


def fingerprint(path):
    with open_regular(path) as stream:
        info = os.fstat(stream.fileno())
        digest = hashlib.sha256()  # Read in blocks to support Python 3.9. hashlib.file_digest requires Python 3.11.
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return [*identity(info), info.st_ctime_ns, digest.hexdigest()]


def manifest(path, files, checks):
    obj = {"command": COMMAND, "outputs": sorted(files), "files": files,
           "list_id": list(located(path))}
    if checks is not None:  # Recovery can recreate an older manifest that had no checks field.
        obj["checks"] = checks
    return obj


def write_manifest(stage, path, files, checks):
    with stage.open(path) as stream:
        json.dump(manifest(path, files, checks), stream, sort_keys=True, separators=(",", ":"))
        stream.write("\n")


def read_manifest(path):
    try:
        with open_regular(path) as stream:
            data = stream.read(4097)
        if len(data) > 4096:
            raise ValueError("too large")
        obj = json.loads(data, object_pairs_hook=unique_object)
    except (ValueError, RecursionError, OSError) as exc:
        refuse(f"invalid {MANIFEST} ({exc})")
    if not isinstance(obj, dict) or not isinstance(obj.get("outputs"), list):
        refuse(f"invalid {MANIFEST}")
    if "checks" in obj:
        checks = obj["checks"]
        if (not isinstance(checks, dict) or set(checks) != set(CHECKS)
                or not all(isinstance(reason, str) and reason.strip() for reason in checks.values())):
            refuse(f"invalid checks in {MANIFEST}")
    return obj


def tree_only(out, files):
    if FOLDERS not in files:  # A build made before this file was introduced.
        return False
    with open_regular(out / FOLDERS) as stream:
        try:
            data = json.load(stream, object_pairs_hook=unique_object)
        except ValueError:
            return False
    if not isinstance(data, dict) or type(data.get("form")) is not int or data["form"] != 1:
        return False
    folders = data.get("folders")
    return isinstance(folders, list) and bool(folders) and all(
        isinstance(row, dict) and isinstance(row.get("argument"), str) and row.get("tree") is True
        for row in folders)


def not_to_publish(out):
    """Return reasons to withhold this output, using only its verified files."""
    out = Path(out)
    checks = {}
    output = inventory(out, checks=checks)
    files = output[1] if output else {}
    reasons = []
    if not tree_only(out, files):
        reasons.append(f"{FOLDERS} does not confirm that all records came from this tree's results/raw.")
    if not checks:
        reasons.append(f"{MANIFEST} has no checks entry.")
    for name, result in checks.items():
        if result == "ran":
            continue
        if result.startswith("ran, ") or name == DRAWN and result.startswith("found "):
            reasons.append(f"{name} {result}.")
        else:
            reasons.append(f"{name} did not run ({result.rstrip('.')}).")
    if INDEX not in files:
        reasons.append(f"The output has no page ({INDEX}).")
    if VIEW in files:
        with open_regular(out / VIEW) as stream:
            differs = json.load(stream).get("differs", [])
        if differs:
            count = len(differs)
            reasons.append(f"{VIEW} has {count} {'entry' if count == 1 else 'entries'} in differs.")
    return reasons


def inspect_output(out):
    try:
        return inventory(out)
    except OSError as error:
        refuse(error)


def inventory(out, replacements=None, *, checks=None):
    """Return directory identity and verified inventory. No path comes from JSON."""
    if located(out) is None:
        return None
    if not stat.S_ISDIR(out.lstat().st_mode):
        refuse(f"{out} is a link or file")
    entries = set(os.listdir(out))
    # Verify a proposed repair against the very same list and fingerprints
    # before moving anything. Only the list and diagnostics can come from elsewhere.
    replacements = replacements or {}
    for name, source in replacements.items():
        if source is None:
            entries.discard(name)
        else:
            entries.add(name)
    if not os.access(out, os.W_OK | os.X_OK):
        refuse(f"{out} is not writable")
    if not entries:
        return located(out), {}
    paths = {name: out / name for name in entries - {MANIFEST, REJECTED}}
    for name in sorted(paths):
        regular(paths[name])
        if name not in OUTPUTS:
            refuse(f"unexpected {name!r}")
    if REJECTED in entries:
        folder = replacements.get(REJECTED, out / REJECTED)
        if not stat.S_ISDIR(folder.lstat().st_mode) or not os.access(folder, os.W_OK | os.X_OK):
            refuse(f"{folder} must be a writable directory without links")
        children = os.listdir(folder)
        if not children:
            refuse(f"empty {folder}")
        for child in sorted(children):
            name = f"{REJECTED}/{child}"
            if name not in DIAGNOSTICS:
                refuse(f"unexpected {name!r}")
            paths[name] = folder / child
            regular(paths[name])
    names = set(paths)
    if MANIFEST not in entries:
        refuse(f"{min(names)!r} has no {MANIFEST}")
    path = replacements.get(MANIFEST, out / MANIFEST)
    obj = read_manifest(path)
    listed = obj["outputs"]
    if not all(isinstance(n, str) for n in listed) or len(set(listed)) != len(listed):
        refuse(f"invalid or repeated name in {MANIFEST}")
    if names != set(listed):
        refuse(f"{min(names ^ set(listed))!r} disagrees with {MANIFEST}")
    for group in (OUTPUTS, DIAGNOSTICS):
        if names.intersection(group) and not names.issuperset(group[:3]):
            refuse(f"incomplete {group[0]} group in {MANIFEST}")
    if not names:
        refuse(f"empty {MANIFEST}")
    files = {name: fingerprint(paths[name]) for name in sorted(names)}
    if obj != manifest(path, files, obj.get("checks")):
        if isinstance(obj.get("files"), dict):
            for name in files:
                if obj["files"].get(name) != files[name]:
                    refuse(f"{name} changed since {MANIFEST} was written")
        refuse(f"invalid {MANIFEST}")
    files[MANIFEST] = fingerprint(path)
    if checks is not None:
        checks.update(obj.get("checks", {}))
    return located(out), files


def sweep(out):
    """The system writes a file of its own into a folder that somebody looked into. In a folder of ours it goes, in any other it stays."""
    try:
        if not stat.S_ISDIR(out.lstat().st_mode) or not single_file((out / MANIFEST).lstat()):
            return
        for folder in (out, out / REJECTED):
            if stat.S_ISDIR(folder.lstat().st_mode):
                for name in os.listdir(folder):
                    if name.lower() in LOOKED_INTO and single_file((folder / name).lstat()):
                        (folder / name).unlink()
    except OSError:
        pass    # What still lies there is refused by its name.


def siblings(out):
    base = f".next-make-{out.name}"
    return out.with_name(base + ".before"), out.with_name(base + ".new")


def leftovers(folder, fresh=False):
    """Check all names, including children we might displace. Never follow a link."""
    if located(folder) is None:
        return {}
    allowed = {*OUTPUTS, MANIFEST}
    children = {REJECTED: {*DATA, WATCH, FAULTS}}
    if fresh:
        allowed.update((".view", ".watch"))
        children[PAGE] = {INDEX, VIEW}  # The builder writes a private copy too.

    def entries(path):
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            refuse(f"{path} must be a directory without links")
        return set(os.listdir(path))

    checked = {}
    for name in sorted(entries(folder)):
        path = folder / name
        if name in children:
            checked[name] = sorted(entries(path))
            for child in checked[name]:
                if child not in children[name]:
                    refuse(f"unexpected {path / child}")
                regular(path / child)
        elif name in allowed:
            regular(path)
            checked[name] = None
        else:
            refuse(f"unexpected {path}")
    return checked


def recovery_plan(out):
    """Under the lock, prove both siblings and any proposed repair without writes."""
    old, fresh = siblings(out)
    staged = leftovers(fresh, fresh=True)
    kept = set(leftovers(old)) if located(old) is not None else None
    has_fresh = located(fresh) is not None
    try:
        if kept is not None:
            return plan_with_backup(out, kept, staged)
        if has_fresh:
            # Retirement may have moved the last good build here before a stop.
            inspect_output(out)
        return [], False, None
    except (Refusal, OSError) as error:
        if not has_fresh or located(out) is None:
            raise
        raise Refusal(f"{fresh} cannot be cleared: {error}") from None


def plan_with_backup(out, kept, staged):
    old, fresh = siblings(out)
    incomplete = None
    try:
        complete = bool(kept) and bool(inspect_output(old)[1])
    except Refusal as error:
        incomplete = str(error)
        complete = False
    if located(out) is None or kept.intersection(OUTPUTS) or complete:
        try:
            inspect_output(old)
        except Refusal as error:
            raise Refusal(f"{old} is incomplete because {error}") from None
        try:
            current = inspect_output(out)
        except Refusal as error:
            raise Refusal(f"the replacement for {old} cannot be verified: {error}") from None
        if current is None:
            return [(old, out)], False, None
        directory, files = current
        if not files:
            # A caller may have recreated the empty destination after the first move.
            return [(old, out)], False, directory
        return [], True, None

    # Only the list and not-built can be in the middle of a partial swap.
    try:
        _, files = inspect_output(out)
    except Refusal:
        pass
    else:
        if not files and kept:
            # With nothing in out, the proposed repair is exactly the inventory
            # that failed above. Keep that failure even for a transient read error.
            raise Refusal(f"{old} is incomplete because {incomplete}")
        return [], False, None
    current = leftovers(out)
    sources = {name: old / name for name in kept}
    try:
        inventory(out, sources)
    except Refusal:
        if kept != {MANIFEST} or REJECTED not in current:
            raise
        # The first refusal displaced just the list. Prove the old output
        # without the newly installed diagnostics before moving them aside.
        sources[REJECTED] = None
        inventory(out, sources)

    moves = []
    for name in (REJECTED, MANIFEST):
        if name in sources and name in current:
            if name in staged:
                refuse(f"{fresh / name} is already occupied")
            moves.append((out / name, fresh / name))
    moves.extend((old / name, out / name) for name in (REJECTED, MANIFEST) if name in kept)
    return moves, False, None


def rename_absent(source, target):
    if located(target) is not None:
        refuse(f"{target} appeared during publication")
    os.rename(source, target)


def clear(folder, fresh=False):
    if located(folder) is None:
        return
    for name, children in leftovers(folder, fresh).items():
        path = folder / name
        if children is not None:
            for child in children:
                regular(path / child)
                (path / child).unlink()
            path.rmdir()
        else:
            regular(path)
            path.unlink()
    folder.rmdir()


def recover(out, moves, whole, empty):
    old, fresh = siblings(out)
    if empty is not None:
        if located(out) != empty:
            refuse(f"{out} changed during recovery")
        out.rmdir()
    for source, target in moves:
        if target.parent == fresh and located(fresh) is None:
            fresh.mkdir(mode=0o700)
        rename_absent(source, target)
    if moves:
        inspect_output(out)
        report(f"--out {out} was put back.")
    clear(fresh, fresh=True)
    if whole:
        # A second stop after any unlink must still leave a recognizable state.
        rename_absent(old, fresh)
        clear(fresh, fresh=True)
    else:
        clear(old)


def discard(path, original, directory=False):
    if located(path) == original:
        if directory:
            try:
                path.rmdir()
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
                # It is not known whose the entries in it are: it stays, and is named.
                report(f"{path} is left as it is: it is not empty.")
        else:
            path.unlink()


class Stage(ExitStack):
    """Only register entries after exclusive creation. Never sweep a directory."""

    def __init__(self):
        super().__init__()
        self.files = {}

    def __exit__(self, *exc):
        with deferring():
            return super().__exit__(*exc)

    def mkdir(self, path):
        with creating():
            path.mkdir(mode=0o700)
            self.callback(discard, path, located(path), True)
        return path

    def track(self, path, original):
        self.files[path] = original
        self.callback(discard, path, original)

    @contextmanager
    def open(self, path):
        # A stop can be delivered at creating()'s exit, before the caller
        # gets a stream to close. Register the close inside the guard.
        with ExitStack() as stack:
            with creating():
                stream = stack.enter_context(path.open("x", encoding="utf-8", newline="\n"))
                self.track(path, identity(os.fstat(stream.fileno())))
            yield stream

    def move(self, source, target):
        if located(target) != self.files.get(target) or located(source) != self.files[source]:
            refuse(f"{target.name} changed in staging")
        self.track(target, self.files[source])
        source.replace(target)

    def inventory(self, folder, names):
        result = {}
        for name in names:
            path = folder / name
            if located(path) != self.files.get(path):
                refuse(f"{name} changed in staging")
            if path in self.files:
                result[name] = fingerprint(path)
        return result


encode = json.JSONEncoder(sort_keys=True, allow_nan=False, separators=(",", ":")).encode


def write(stage, path, data):
    with stage.open(path) as stream:
        if isinstance(data, list):
            stream.write("[\n")
            stream.write(",\n".join(map(encode, data)))
            stream.write("\n]\n")
        else:
            stream.write(encode(data) + "\n")


def cores():
    """How many processes may draw and inspect the page at the same time: the program takes four at the most."""
    free = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    return min(4, free)


def build_page(stage, scratch, folder, lists):
    """Take only the HTML from scratch. Findings travel on a separate channel."""
    dest = scratch.mkdir(folder / PAGE)

    def ended(status):
        # Called with interrupts held back, at the moment the builder's end is known, so that
        # no interrupt can part the two. A builder that refuses the view ends with 2 before it
        # writes anything. In that case leave both paths intact because another process
        # may own them. An interrupted build does not count as a refusal.
        if status != REFUSED:
            for path in (dest / VIEW, dest / INDEX):
                if located(path) is not None:
                    scratch.callback(discard, path, located(path), path.is_dir() and not path.is_symlink())

    # The page builder checks wording against the pairs and all list layers used for this build.
    found = page([f"next/{BUILD}", "--view", str(folder / VIEW), "--out", str(dest),
                  "--pairs", str(folder / PAIRS),
                  *(x for path in lists for x in ("--lists", str(path))), "--findings"], ended)
    index = dest / INDEX
    if not single_file(index.lstat()) or not index.stat().st_size:
        raise ValueError("expected a nonempty regular index.html")
    stage.track(index, located(index))
    stage.move(index, folder / INDEX)
    return found


def page(command, ended=None, *, drawn=False):
    """Run either page program. Only the builder can acquire files for cleanup."""
    child = status = None
    start = {"env": dict(os.environ, PYTHONIOENCODING="utf-8")}
    # On POSIX, stop Node with the checker.
    group = drawn and hasattr(os, "killpg")
    if group:
        start["start_new_session"] = True
    if MASK:
        start["preexec_fn"] = lambda: signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP)
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        # Hold interrupts until the child's exit and the corresponding cleanup
        # decision are recorded together. A stop during polling kills and reaps
        # the child before the pending interrupt is delivered.
        with creating() as stops:
            try:
                child = subprocess.Popen([sys.executable, "-B", *command],
                                         cwd=HERE.parent, stdout=out, stderr=err, **start)
                while True:
                    status = child.poll()
                    if status is not None or (signal.sigpending() & stops if MASK else stops.pending):
                        break
                    time.sleep(0.02)
            finally:
                if child is not None:
                    if status is None:
                        if group:
                            try:
                                os.killpg(child.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass  # The checker exited between poll and kill.
                        else:
                            child.kill()
                        status = child.wait()
                    if ended is not None:
                        ended(status)
                # An interrupt and a request to end may both have come meanwhile. Let one of
                # them in, not two in a row: the second would cut into the clearing away.
                if MASK:
                    for extra in sorted(signal.sigpending() & stops)[1:]:
                        signal.sigwait({extra})
        said = []
        for stream in (err, out):
            stream.seek(0)
            said.append(stream.read().decode("utf-8", errors="replace"))
    stderr, stdout = said
    if status:
        raise RuntimeError("\n".join(filter(str.strip, (stderr, stdout))) or f"exit {status}")
    lines = stdout.splitlines()
    result = json.loads(lines[-1]) if lines else {}
    if result.get("ran") is not True or not isinstance(result.get("findings"), list):
        raise RuntimeError("no completed check report")
    if not drawn:
        for line in filter(str.strip, lines[:-1]):
            if not module("check.plain").PRIVATE.search(line):
                report(f"{BUILD}: {line}")
    return differences(result["findings"])


class Publication:
    """Journal reversible renames until the previous files are all retired."""

    def __init__(self):
        self.moves = {}

    def __enter__(self):
        return self

    def move(self, source, target):
        # Record intent first. SIGINT may arrive just after the system call.
        self.moves[target] = source, located(source)
        rename_absent(source, target)

    def __exit__(self, kind, error, trace):
        if kind is not None:
            with deferring():
                for target, (source, original) in reversed(self.moves.items()):
                    if located(target) == original and located(source) is None:
                        os.rename(target, source)

    def restore(self, folder, saved, previous, stage):
        """Recover even after a partial unlink. Refresh identities of recreated files."""
        if located(folder) is None:
            stage.mkdir(folder)
        files = dict(previous)
        files.pop(MANIFEST, None)
        for name, (info, data) in saved.items():
            path = folder / name
            if name != MANIFEST and located(path) is None:
                path.parent.mkdir(mode=0o700, exist_ok=True)
                with path.open("xb") as target:
                    target.write(data)
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
                files[name] = fingerprint(path)
        path = folder / MANIFEST
        if files and located(path) is None:
            with Stage() as recovery:
                checks = json.loads(saved[MANIFEST][1]).get("checks")
                write_manifest(recovery, path, files, checks)
                info = saved[MANIFEST][0]
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
                recovery.pop_all()
        for target in self.moves:
            if target == folder or target.parent == folder:
                source, _ = self.moves[target]
                self.moves[target] = source, located(target)
                if target == folder and source in self.moves:  # Whole backup moved on for retirement.
                    self.moves[source] = self.moves[source][0], located(target)

    def retire(self, folder, previous, diagnostics_only, stage):
        if not diagnostics_only and VIEW in previous:
            # From the first unlink onward the old build would fail inspection
            # in .before. Retire it under the now vacant, disposable name.
            fresh = folder.with_suffix(".new")
            self.move(folder, fresh)
            folder = fresh
        # Retire the list first. If removing it fails, no data has gone.
        # Otherwise recovery can write a fresh list without retrying a failed unlink.
        saved = {}
        for name in sorted(previous, key=lambda n: n != MANIFEST):
            if diagnostics_only and name in OUTPUTS:
                continue
            with open_regular(folder / name) as stream:
                info = os.fstat(stream.fileno())
                data = stream.read()
            signature = previous[name]
            found = [*identity(info), info.st_ctime_ns, hashlib.sha256(data).hexdigest()]
            if name == MANIFEST:  # Moving the list itself updates its change time.
                found[2] = signature[2]
            if found != signature:
                refuse(f"{name} changed during publication")
            saved[name] = info, data
        try:
            for name, (info, data) in saved.items():
                path = folder / name
                # Creation time alone cannot catch an edit since the snapshot.
                if fingerprint(path) != [*identity(info), info.st_ctime_ns, previous[name][3]]:
                    refuse(f"{name} changed during publication")
                path.unlink()
            if any(name in DIAGNOSTICS for name in saved):
                (folder / REJECTED).rmdir()
            folder.rmdir()
            # No rename may be undone after this point.
            self.moves.clear()
        except BaseException:
            if self.moves:
                with deferring():
                    self.restore(folder, saved, previous, stage)
            raise


def publish(out, stage, before, rejected):
    """Commit a build in one or two renames. A refusal updates diagnostics only."""
    previous = before[1] if before else {}
    if inspect_output(out) != before:
        refuse(f"{out} changed during the build")
    with Stage() as backup, Publication() as commit:
        # A refusing builder can leave someone else's files in its private
        # directory. Leave them in staging even on the first refusal.
        stranded = located(stage / PAGE) is not None
        if before is None and not stranded:
            commit.move(stage, out)
            inspect_output(out)
            return
        old, _ = siblings(out)
        diagnostics_only = rejected and (VIEW in previous or stranded)
        if diagnostics_only:
            # The earlier public files must retain even their inode and ctime.
            if before is None:
                backup.mkdir(out)
            backup.mkdir(old)
            if DIAGNOSTICS[0] in previous:
                commit.move(out / REJECTED, old / REJECTED)
            if MANIFEST in previous:
                commit.move(out / MANIFEST, old / MANIFEST)
            commit.move(stage / REJECTED, out / REJECTED)
            commit.move(stage / MANIFEST, out / MANIFEST)
        else:
            commit.move(out, old)
            commit.move(stage, out)
        inspect_output(out)
        commit.retire(old, previous, diagnostics_only, backup)
        backup.pop_all()


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def arguments(argv):
    p = Parser(description=__doc__, allow_abbrev=False)
    p.add_argument("--records", type=RecordsFolder, action="append", required=True,
                   help="repeat for separate folders, in any order. The sources of this checkout's results/raw keep their "
                        "paths, the others start with their folder as typed, without leading ./ or trailing slash")
    p.add_argument("--out", type=Path, required=True,
                   help="dedicated directory, replaced in full (no links or overlap with records)")
    p.add_argument("--lists", type=Path, action="append", default=[])
    p.add_argument("--every-check", action="store_true", help="retained for compatibility, the drawn check needs Node")
    p.add_argument("--before", type=Path, help="read the previous page's dates from this view.json")
    p.add_argument("--report", type=Path, help="write the private report here, outside --out")
    p.add_argument("--made-at", type=timestamp, metavar="TIME",
                   help="written as the time the table was made, instead of the time this run began "
                        "(with its offset: 2026-12-30T09:00:00+09:00); with the same records, lists and "
                        "earlier output, the same value gives the same bytes. Records starting more than 24 hours "
                        "after this time are left out. A start without an offset must exceed that limit even at UTC+14.")
    p.add_argument("--made-source", metavar="NAME",
                   help="written as the name of the records, instead of the name of their folder")
    p.add_argument("--made-link", metavar="LINK", help="a link written beside that name")
    return p.parse_args(argv)


def report(message):
    print(" ".join(str(message).splitlines()), file=sys.stderr)


def progress(message):
    """A line for whoever watches the build. A reader that has gone or a full disk behind it never stops the build."""
    try:
        print(message, flush=True)
    except OSError:  # what is still in the buffer must not fail at the end either
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except ValueError:  # closed, or it has no such letter
        pass


class Times(dict):
    """The seconds of each part of a build, in their order. A part that runs again adds to its own."""
    part = since = None

    def begin(self, part=None):
        now = monotonic()
        if self.part:
            self[self.part] = self.get(self.part, 0) + now - self.since
        self.part, self.since = part, now


times = Times()


def installed_parts():
    available = set()
    for name, path in OPTIONAL.items():
        if (HERE / path).exists():
            available.add(name)
        elif name == BUILD:
            report("No page was built (next/page/build.py is absent).")
        else:
            report(f"next/{path} is absent.")
    return available


def checkpoint(stage, target, data):
    tmp = target.with_name("." + target.stem)
    try:
        write(stage, tmp, data)
        stage.move(tmp, target)
    finally:
        if tmp in stage.files:
            discard(tmp, stage.files[tmp])


def written_files(folder, checked, orders):
    """Rebuild the public view from the checked table and release comparisons."""
    expected = json.loads(checked[VIEW])
    for number in expected["numbers"].values():
        number.pop("watch", None)
    if WATCH in checked:
        answer = json.loads(checked[WATCH])
        expected["changes"] = answer["changes"] if orders else []
        meta = answer.get("meta") if orders else None
        if isinstance(meta, dict):
            expected.update({k: meta[k] for k in ("unordered", "compared", "unsettled") if k in meta})
    checked[VIEW] = encode(expected)
    if "rows" in expected:
        checked[INDEX] = checked[VIEW]
    for name, want in checked.items():
        try:
            data = (folder / name).read_text(encoding="utf-8")
            if name == INDEX:
                data, = re.findall(r'<script type="application/json" id="view">(.*?)</script>', data, re.S)
            data = json.loads(data, object_pairs_hook=unique_object)
            if encode(unfolded(data) if name == INDEX else data) == want:
                continue
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            pass
        yield dict(text=f"{name} differs from the checked data")


def unfolded(view):
    """The view that the data of a page stands for: page/build.py writes each value there once."""
    if "ids" not in view.get("numbers", {}):
        return view
    numbers = {key: {} for key in view["numbers"]["ids"]}
    for field, (values, places) in view["numbers"]["fields"].items():
        for number, place in zip(numbers.values(), places):
            if place >= 0:
                number[field] = values[place]
    view = dict(view, numbers=numbers)
    notes = view.pop("beside")
    for row in view["rows"]:
        for cell in row["cells"].values():
            if cell.get("beside"):
                cell["beside"] = {name: notes[place] for name, place in cell["beside"].items()}
    return view


def write_view(stage, folder, view):
    # Checkpoint the last complete view before giving a part mutable objects.
    numbers = {key: {k: v for k, v in number.items() if k != "watch"}
               for key, number in view["numbers"].items()}
    checkpoint(stage, folder / VIEW, dict(view, numbers=numbers))


class BadInput(Exception):
    """A required file or list could not be used."""


def lists_for(args, source=None):
    paths = list_paths(args.lists)
    for path in paths:
        if not path.is_dir():
            raise BadInput(f"read_lists.read: {path} cannot be read (missing folder)")
    try:
        tables = call("read_lists.read", *paths, broken="keep")
    except (OSError, ValueError) as error:
        reason = "cannot be read" if isinstance(error, OSError) else "failed its test"
        raise BadInput(f"read_lists.read: {reason}: {error}") from error
    if hasattr(tables, "broken"):
        for name in module("fields").DEPENDENCIES:
            if name not in tables:
                raise BadInput(f"read_lists.read: required list {name} cannot be read (missing)")
    if bad := getattr(tables, "bad_forms", ()): tables.notes.extend(bad)
    skipped = {error for _, _, error in getattr(tables, "bad_standards", ())} | set(bad)
    faults = [f for f in getattr(tables, "faults", ()) if f not in skipped]
    if faults:
        reason = "cannot be read" if any("permissions" in x for x in faults) else "failed its test"
        raise BadInput(f"read_lists.read: {reason}: " + "\n".join(faults))
    if hasattr(source, "published_counts"): tables.published_counts = source.published_counts
    return tables


def previous_view(args, out, before):
    if not args.before and not (before and VIEW in before[1]):
        return {}
    path = args.before or out / VIEW
    try:
        with open_regular(path) as stream:
            view = json.loads(stream.read())
        if not isinstance(view, dict) or not isinstance(view.get("withheld", []), list):
            raise ValueError("expected a view with an optional withheld list")
        for entry in view.get("withheld", []):
            if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str)
                                                       for k in ("view", "row", "since")):
                raise ValueError("invalid withheld entry")
            datetime.strptime(entry["since"], "%Y-%m-%d")
        return view
    except (OSError, ValueError) as error:
        raise BadInput(f"{path} cannot be read: {error}") from error


def write_report(path, data):
    """A failed write leaves the previous report intact. No public staging file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream, sort_keys=True, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def report_path(args, out):
    path = args.report or out.with_name(out.name + ".left-out.json")
    path = path.parent.resolve() / path.name
    reserved = [out, *siblings(out), out.with_name(f".{out.name}.next-make.lock")]
    if args.before and path == args.before.resolve():
        raise Refusal("--report must be separate from --before")
    if (path.is_symlink() or any(overlaps(path,p) for p in reserved) or
            any(overlaps(path,f.root) for f in args.records)):
        raise Refusal("--report must be a separate file outside --out and --records")
    return path


def run_check(findings, part, answer):
    for fault in differences(answer):
        if fault.get("private") or module("check.plain").PRIVATE.search(str(fault)):
            fault = dict(text="Private home folder or serial number in diagnostic (withheld)")
        if fault.get("of") == "new_releases":
            where = module("check.releases").name(fault["at"])
            report(f"New release left out at {where}: {fault['text']}")
        findings.append(dict(fault, check=part))


class SourceLinks(dict):
    """Adapt the lookup to the independent check's source_base + path API."""
    def __add__(self, path):
        return self.get(path, path)


def set_links(tables, public, *, checking=False):
    option = tables.get("options", {}).get("source_base")
    if option and option.get("value"):
        base = option["value"].rstrip("/") + "/"
        links = {source: base + quote(path) for source, path in public.items()}
        if checking:
            option["value"] = SourceLinks(links)
        else:
            option["links"] = links


def in_order(folders):
    """Sort folders within this checkout's results/raw first, then external folders. Sort each group by display name."""
    raw = RAW.resolve()
    return sorted(folders, key=lambda f: (not f.root.is_relative_to(raw), f.name))


def session_roots(folders):
    """Give the check the folders so it can locate each source before reading its notes."""
    return {folder.name + "/" if i else "": folder.root for i, folder in enumerate(in_order(folders))}


def read_folders(folders, tables, made_at):
    raw = RAW.resolve()
    # Process this checkout's results/raw first, then sort the other folders by name.
    # This keeps duplicate detection, grouping, IDs and paths independent of argument order.
    # Preserve argument order in the record ledger and folder list.
    public = {f for f in folders if f.root.is_relative_to(raw)}
    ordered = in_order(folders)
    # Keep the first folder's launch IDs, set names and paths without a prefix.
    base = ordered[0]
    met = {}
    launches, originals, sources, paths = [], {}, {}, {}
    ledgers = {}
    for folder in ordered:
        prefix = "" if folder is base else folder.name + "/"
        extra = {}
        if len(folders) > 1:
            scope = "" if folder is base else folder.name + "/"
            extra = dict(originals=originals, prefix=prefix, scope=scope)
        if folder in public:        # Only launches under this checkout's results/raw can match launch IDs in the lists.
            inside = folder.root.relative_to(raw).as_posix()
            extra["tree"] = "" if inside == "." else inside + "/"
        starts, rows = call("read.read", folder.path, tables, made_at=made_at, **extra)
        ledgers[folder] = rows = list(rows)
        if len(folders) > 1:
            starts = list(starts)
            names = {("set", x["set"]) for x in (*starts, *rows) if isinstance(x, dict) and x.get("set")}
            for what, name in sorted(names | {("launch", x["id"]) for x in starts}):
                other = met.setdefault((what, name), folder)
                if other is not folder:
                    raise Refusal(f"--records {other.typed} and --records {folder.typed} both have a {what} "
                                  f"that is {name!r} in the table. Give one of the folders another name.")
        launches.extend(starts)
        # One file may have any number of rows. Only another folder can
        # introduce a second file at the same final address.
        files = {r["source"] for r in rows if isinstance(r, dict)}
        clashes = files & sources.keys()
        if clashes:
            first = min(clashes)
            raise Refusal(f"--records {sources[first].typed} and --records {folder.typed} both have a file that is {first!r} "
                          "in the table. Give one of the folders another name.")
        sources.update(dict.fromkeys(files, folder))
        if folder in public:
            for source in files:
                path = (folder.root / source.removeprefix(prefix)).resolve()
                if path.is_relative_to(raw):
                    paths[source] = path.relative_to(raw).as_posix()
                else:  # A file link led out of this checkout.
                    public.discard(folder)
    records = [row for folder in folders for row in ledgers[folder]]
    info = {"form": 1, "folders": [{"argument": f.argument, "tree": f in public} for f in folders],
            "read": [row for folder in ordered for row in ledgers[folder]]}      # for the entries of `left_out`, which no typed order may move
    return launches, records, paths, info


def without_today(given, folders):
    """Return the reason to skip the legacy leaderboard comparison, or None for a complete local results/raw input."""
    raw = RAW.resolve()
    ours = [(folder.root == raw, row["tree"]) for folder, row in zip(given, folders["folders"]) if folder.root.is_relative_to(raw)]
    if not ours:
        return "no --records folder is this checkout's results/raw"
    if not any(whole for whole, _ in ours):
        return "only a part of this checkout's results/raw was read"
    if (True, True) not in ours:
        return "a file of results/raw is a link that leads out of it"
    return None


def build(args, out, before, began):
    path = report_path(args, out)
    journal = module("leave_out").Journal()
    advisories = []

    def save(**extra):
        if advisories:
            extra["advisories"] = advisories
        write_report(path, dict(journal.report(), **extra))

    part = "read_lists.read"
    try:
        tables = lists_for(args)
        reported = set()
        if hasattr(tables, "bad_standards") and (tables.bad_standards or tables.get("standards")):
            # Use these same lines for every place on the page.
            tables.standard_lines = tuple(module("standard").history(tables))
            for _, _, error in tables.standard_lines:
                if error:
                    report(f"{part}: {error}")
                    reported.add(error.partition(": ")[0])
        for message in getattr(tables, "notes", ()):
            # The reader can also have a note about an unknown field on that line.
            if message.partition(": ")[0] not in reported:
                report(f"{part}: {message}")
        part = "options"
        opts = options(tables)
        try:
            check_compatibility(opts)
        except ValueError as error:
            raise BadInput(f"{part}: failed its test: {error}") from error
        available = installed_parts()
        previous = previous_view(args, out, before)
        earlier = earlier_watch(out, before)
        stamp = made(args, began)
        part = "read.read"
        progress("reading records …")
        times.begin("reading the records")
        try:
            launches, records, public, folders = read_folders(args.records, tables, stamp["at"])
        except Refusal as error:
            report(error)
            return UNUSABLE
        set_links(tables, public)
        # Older readers may omit the set field for a record with no launches. In that
        # case report the row and missing field and stop. The build
        # cannot group these records in left_out without a set.
        for row in no_launch(records):
            if "set" not in row:
                raise BadInput(f"the row of {row.get('source')!r} (record {row.get('record')!r}) "
                                 "names no launch and has no field 'set'")
        launches = sorted(launches, key=lambda x: x["id"])
        part = "choose.choose"
        progress(f"choosing numbers from {len(records)} record{'s' if len(records) != 1 else ''} …")
        times.begin("choosing the numbers")
        journal.day = stamp["at"][:10]
        view, pairs, where = call(part, launches, tables, opts, stamp.copy())
        part = "read.went"
        inputs = list(call(part, records, where))
        # Append exclusions for records with no launches after those from choose.choose.
        # The independent checker reconstructs these entries separately.
        part = "left_out"
        behind = receipts(launches, folders.pop("read"), tables, opts)
        if behind:
            view["left_out"] = [*view.get("left_out", ()), *behind]
        # These objects are never passed to a mutable downstream step.
        source = view, pairs, inputs
        alone = without_today(args.records, folders)
        roots = session_roots(args.records)
        while True:
            findings = []
            journal.passes.append(findings)
            first = len(journal.passes) == 1
            if not first:
                view, pairs, inputs = journal.filter(*source)
                if any("behind" in m for m in view.get("machines", ())):
                    module("for_page")._machines(view, tables)
            part = TABLE
            progress("checking the table …")
            times.begin("checking the table")
            apart = lists_for(args, tables)
            set_links(apart, public, checking=True)
            checked = {PAIRS: encode(pairs), INPUTS: encode(inputs), FOLDERS: encode(folders)}
            check_options = options(apart, quiet=True)
            check_options["session_roots"] = roots
            result = call(part, launches, apart, view, pairs, inputs, check_options,
                          where=where, records=records, omitted=journal.snapshot(),
                          **({"today": False} if alone else {}))
            run_check(findings, part, result)
            run_check(advisories, "check.readings", getattr(result, "advisories", ()))
            if first:
                journal.begin(view, getattr(result, "inventory", {}), previous)
                review = result
                # Resolve missing or conflicting rows before checking the rendered inventory.
                if any(f.get("identity") for f in findings):
                    reason = journal.collect(findings)
                    if reason:
                        break
                    continue
                view, pairs = deepcopy((view, pairs))
                journal.public(view)
            checks = dict.fromkeys(CHECKS, "not reached")
            checks[TABLE] = "ran"
            times.begin("placing the numbers")
            with Stage() as stage:
                folder = stage.mkdir(siblings(out)[1])
                part = "for_page.add"
                if part in available and "contract" not in view:
                    added = call(part, view, pairs, tables)
                    if added is not None and added is not view:
                        raise ValueError("expected in-place page enrichment")
                if part in available and hasattr(module("for_page"), "place"):
                    part = "for_page.place"
                    seen = deepcopy(view)
                    placed = call(part, view, tables, pairs)
                    if not isinstance(placed, dict) or placed is view:
                        raise ValueError("expected a new view (the one that the check saw stays as it was)")
                    view = placed
                    if journal.references:
                        journal.scrub(view)
                    part = PLACEMENT
                    # The release list can first appear here. Check it separately below.
                    written = view.copy()
                    seen.pop("new_releases", None)
                    written.pop("new_releases", None)
                    run_check(findings, part, call("check.placement.placed", seen, written, lists_for(args, tables)))
                    checks[part] = "ran"
                    del seen, written
                else:
                    checks[PLACEMENT] = "for_page.place is absent"
                if not first and not journal.references:
                    journal.scrub(view)
                missing_releases = []
                if view.get("rows") or "new_releases" in view:
                    part = "check.releases.faults"
                    run_check(findings, part, call(part, view, apart, missing_releases.append, journal.releases))
                    # A broken entry must never reach the renderer.
                    if any(f.get("of") == "new_releases" for f in findings):
                        reason = journal.collect(findings)
                        if reason:
                            break
                        continue
                part = "watch.watch"
                checked[VIEW] = encode(view)
                if part in available:
                    watch = call(part, view, tables, before=earlier)
                    if not isinstance(watch, dict) or not isinstance(watch.get("changes"), list):
                        raise ValueError("expected a list of changes")
                    if not findings and hasattr(result, "check_watch"):
                        strict = module("check.diagnostics").STOP_ON_RECORD_CHECKS
                        try:
                            for fault in result.check_watch(watch, view["numbers"]):
                                run_check(findings if strict else advisories, "check.changes", [fault])
                        except (Exception, SystemExit) as exc:
                            if strict: raise
                            run_check(advisories, "check.changes", [f"check.changes: {type(exc).__name__}: {exc}"])
                        if findings:
                            reason = journal.collect(findings)
                            break
                    checked[WATCH] = encode(watch)
                    # A table that compares nothing says of no two releases which is faster. watch.json has it for next/week.py.
                    told = options(tables, quiet=True).get("orders", True)
                    view["changes"] = watch["changes"] if told else []
                    meta = watch.get("meta") if told else None
                    for key in ("unordered", "compared", "unsettled"):
                        if isinstance(meta, dict) and key in meta:
                            view[key] = meta[key]
                if "differs" in view:
                    raise ValueError("a page component wrote private findings into the view")
                if hasattr(review, "omissions"):
                    run_check(findings, TABLE, review.omissions(view, journal.snapshot(), previous, stamp))
                write(stage, folder / PAIRS, pairs)
                write(stage, folder / INPUTS, inputs)
                write(stage, folder / FOLDERS, folders)
                if WATCH in checked:
                    checkpoint(stage, folder / WATCH, watch)
                write_view(stage, folder, view)
                part = BUILD
                if part in available:
                    times.begin("building the page")
                    with Stage() as scratch:
                        words = build_page(stage, scratch, folder,
                                           [p.resolve() for p in list_paths(args.lists)])
                    run_check(findings, CONTRACT, words)
                    checks[CONTRACT] = checks[BUILD] = "ran"
                    part = DRAWN
                    if not (HERE / DRAWN).is_file():
                        raise BadInput(f"{DRAWN}: the checker is missing")
                    times.begin("checking the drawn page")
                    if os.environ.get("NODE") or shutil.which("node"):
                        drawn = page([f"next/{DRAWN}", "--dist", str(folder), "--jobs", str(cores()), "--findings"], drawn=True)
                        run_check(findings, DRAWN, drawn)
                        checks[DRAWN] = "ran"
                    else:
                        if first:
                            report(NO_NODE)
                        checks[DRAWN] = NO_NODE
                else:
                    checks[CONTRACT] = checks[BUILD] = checks[DRAWN] = "page/build.py is absent"
                missing = [k for k,v in checks.items() if v != "ran" and (k,v) != (DRAWN, NO_NODE)]
                if "rows" in view and missing:
                    raise BadInput("a required check did not run: " + ", ".join(missing))
                times.begin("checking the written files")
                part = "the written files"
                run_check(findings, part, written_files(folder, checked, opts.get("orders", True)))
                if not findings:
                    for name in OUTPUTS:
                        if folder / name in stage.files and module("check.plain").PRIVATE.search((folder / name).read_text(encoding="utf-8")):
                            findings.append(dict(check=part, text=f"Private home folder or serial number in {name}"))
                if findings:
                    reason = journal.collect(findings)
                    if reason:
                        break
                    continue
                part = "publication"
                files = stage.inventory(folder, OUTPUTS)
                write_manifest(stage, folder / MANIFEST, files, checks)
                save()
                publish(out, folder, before, False)
                if advisories:
                    report("The page was still published. These findings need a look.")
                    for fault in advisories:
                        report(fault["text"])
                for message in missing_releases:
                    report(message)
                if INDEX in files:
                    progress("{:,} values compared with {:,} of {:,} records.".format(*getattr(result, "compared", (0, 0)), len(records)))
                    report(f"{len(journal.rows)} rows left out.")
                    hidden = sum(not journal.homes[i] for i in journal.numbers)
                    if hidden:
                        report(f"{hidden} hidden number{'s' if hidden != 1 else ''} removed.")
                    progress(f"page: {args.out / INDEX}")
                return 0
    except BadInput as error:
        reason = f"Required input: {error}"
    except (Exception, SystemExit) as error:
        reason = f"Program error: {part}: {str(error).strip() or type(error).__name__}"
    save(failure=reason)
    report(reason)
    return FAILED


def main(argv=None):
    began = datetime.now().astimezone()
    part, end = "arguments", UNUSABLE
    try:
        args = arguments(argv)
        part = "output"
        out = destination(args.out, args.records)
        if fcntl is None and msvcrt is None:
            raise Refusal("cannot lock --out without fcntl or msvcrt.")
        with handling_stops(), parents(out.parent), locked(out) as before:
            end = FAILED  # --out is this run's from here on: what stops it now is a fault while working.
            return build(args, out, before, began)
    except (Exception, SystemExit) as error:
        if part == "arguments" and isinstance(error, SystemExit) and error.code == 0:
            return 0
        report(f"{part}: {str(error).strip() or type(error).__name__}")
        return FAILED if isinstance(error, Busy) else end


if __name__ == "__main__":
    for stream in filter(None, (sys.stdout, sys.stderr)):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    if signal.getsignal(signal.SIGTERM) != signal.SIG_IGN:
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(main())
