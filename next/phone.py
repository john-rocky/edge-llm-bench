"""An Android phone connected through adb."""
import argparse
from contextlib import contextmanager, nullcontext, suppress
from datetime import datetime
from decimal import Decimal
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess as sp
import sys
import tempfile
import threading
import time

from places import Done, clock_limit, cores_of, file_hash, list_of, own_name, running, system_text

ROOT = "/data/local/tmp/edge-llm-bench"
GB = 1 << 30
LARGE = 64 << 20
ADB_LIMIT = 12_000
ANSWERED = "The phone reported its state on the second try after the launch."
SILENT = "The phone did not report its state after the launch despite two tries."
LOST = "phone.py:1: adb lost the phone. Reconnect it and run adb devices."
DISCONNECTED = re.compile(r"device.*(not found|offline|unauthorized)|closed|disconnect|protocol fault|"
                          r"broken pipe|reset by peer|failed to read|no response|cannot connect to daemon|no devices", re.I)


class NoRoom(ValueError):
    """Only this row needs more space than the phone can give it."""


class RowError(RuntimeError, ValueError):
    """One row cannot run. The phone and the cable are fine, so the others can."""


def nightly():
    return os.environ.get("BENCH_NIGHT") == "1"


class Refused(RuntimeError):
    """The phone still answers. Repeating this row would fail again."""

    def __init__(self, reason, advice=""):
        super().__init__(advice or reason)
        self.reason = reason


class CableError(RuntimeError):
    """Only transfers can be retried after a lost connection."""


class NoState(RuntimeError):
    """A required reading failed twice."""


@contextmanager
def cut_off(note):
    """Keep the last stamps we can get without hiding the launch error."""
    try:
        yield
    except BaseException:
        with suppress(Exception):
            note(None)
        raise


ECHO = """
echo
"""

CLOCKS = """
cd /sys/devices/system/cpu/cpufreq && grep -H . policy*/scaling_max_freq policy*/cpuinfo_max_freq
"""

# Only the winner of rmdir on the old owner's name can replace a stale lock: one that nobody touched for a day by the phone's own
# clock (every start touches it), or $3, whose process is gone.
LOCK = """
[ ! -L "$1" ] && mkdir -p "$1" && cd "$1" && [ ! -L lock ] || exit 124
fresh() { [ "$(($(date +%s) - $(stat -c %Y "$1")))" -le 86400 ]; }
if ! mkdir lock 2>/dev/null; then
    owner=$(ls -A lock) || exit 124
    if [ -n "$owner" ]; then
        case "$owner" in *[!0-9a-f-]*) exit 124;; esac
        echo "$owner" | grep -Eq '^[0-9]+-[0-9]+-[0-9]+(-[a-f0-9]{8,16})?$' || exit 124
        [ -d "lock/$owner" ] && [ ! -L "lock/$owner" ] || exit 124
    fi
    [ "$owner" = "$2" ] && exit 0
    if [ -z "$owner" ]; then
        if fresh lock; then echo pending; exit 0; fi
    elif [ "$owner" != "$3" ] && fresh "lock/$owner"; then
        echo "$owner"; exit 0
    else
        rmdir "lock/$owner" || exit 124
    fi
    rmdir lock && mkdir lock || exit 124
fi
mkdir "lock/$2"
"""

UNLOCK = """
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && rmdir "lock/$2" 2>/dev/null && rmdir lock || :
"""

# An old client can return after another computer took the lock. Check the owner where the work happens.
JOURNAL = r"""
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && [ ! -L "lock/$2" ] &&
    [ -d "lock/$2" ] && touch "lock/$2" || exit 124
[ ! -L .kept ] && { [ ! -e .kept ] || { [ -f .kept ] && [ "$(stat -c %h .kept)" = 1 ]; }; } || { echo link; exit 0; }
if [ "$#" = 2 ]; then
    ls -A && echo / && { cat .kept 2>/dev/null || :; }
    exit
fi
if [ "$#" = 4 ]; then
    path=$4
    [ ! -e "$path" ] || { echo occupied; exit 0; }
    while :; do
        [ ! -L "$path" ] || { echo occupied; exit 0; }
        [ "$path" != "${path%/*}" ] || break
        path=${path%/*}
    done
fi
printf '\n%s\n' "$3" >>.kept
"""

# The note and move must stay together if the cable breaks.
MOVE = r"""
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && [ ! -L "lock/$2" ] &&
    [ -d "lock/$2" ] && touch "lock/$2" || exit 124
[ ! -L .kept ] && { [ ! -e .kept ] || { [ -f .kept ] && [ "$(stat -c %h .kept)" = 1 ]; }; } || { echo link; exit 0; }
[ ! -L "$4" ] && [ -d "$4" ] && [ ! -e "$5" ] && [ ! -L "$5" ] &&
    printf '\n%s\n' "$3" >>.kept && mv "$4" "$5"
"""

MAKE = """
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && [ ! -L "lock/$2" ] &&
    [ -d "lock/$2" ] && touch "lock/$2" || exit 124
path=$3
while [ "$path" != "${path%/*}" ]; do
    path=${path%/*}
    [ ! -L "$path" ] || exit 1
done
mkdir "$3"
"""

HASHES = """
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && [ ! -L "lock/$2" ] &&
    [ -d "lock/$2" ] && touch "lock/$2" || exit 124
[ ! -L "$3" ] && cd "$3" && shift 3 || exit 1
for name; do sha256sum "./$name" || exit 1; done
"""

# A split model needs all its links together. Keep relative targets for copies made by earlier versions.
APART = """
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && [ ! -L "lock/$2" ] &&
    [ -d "lock/$2" ] && touch "lock/$2" || exit 124
folder=$3 base=$4
[ ! -L "$folder" ] && { [ -d "$folder" ] || mkdir "$folder"; } || exit 0
shift 4
for name; do
    file=$folder/$name
    target=../$base/$name
    [ -e "$file" ] || [ -L "$file" ] || ln -s "$target" "$file" || exit 1
    [ "$(readlink "$file")" = "$target" ] || exit 0
done
touch "$folder"
"""

# A file name can contain a newline. Without names, look for preparations beside the links.
STAMPS = r"""
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && [ ! -L "lock/$2" ] &&
    [ -d "lock/$2" ] && touch "lock/$2" || exit 124
stamp() {
    fields=$(stat -c '%s %Y %i %Z %y|%z' "./$1") || exit 1
    set -- $fields
    m=${fields%|*} c=${fields#*|}
    m=${m##*.} c=${c##*.}
    m=${m%% *} c=${c%% *}
    case "$m$c" in *[!0-9]*|"") echo "$1 $2"; return;; esac
    if [ "${#m}" = 9 ] && [ "${#c}" = 9 ]; then echo "$1 $2 $3.$m $4.$c"; else echo "$1 $2"; fi
}
linked() {
    [ -L "$1" ] || { [ "$1" != "${1%/*}" ] && linked "${1%/*}"; }
}
folder=$3
[ ! -L "$folder" ] && cd "$folder" 2>/dev/null || exit 0
shift 3
if [ "$#" = 0 ]; then
    set -- .* *
else
    touch . || exit 1
fi
for name; do
    if [ -L "$name" ]; then
        printf '%s\0link %s\0' "$name" "$(readlink "./$name")"
    elif ! linked "$name" && [ -f "$name" ]; then
        case "$folder" in .partial-*) chmod +x "./$name" || exit 1;; esac
        value=$(stamp "$name") || exit 1
        printf '%s\0%s\0' "$name" "$value"
    fi
done
"""

# Older stamps are prefixes. They can locate a copy for verification, never authorize deletion.
FORGET = r"""
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && [ ! -L "lock/$2" ] &&
    [ -d "lock/$2" ] && touch "lock/$2" || exit 124
stamp() {
    fields=$(stat -c '%s %Y %i %Z %y|%z' "./$1") || exit 1
    set -- $fields
    m=${fields%|*} c=${fields#*|}
    m=${m##*.} c=${c##*.}
    m=${m%% *} c=${c%% *}
    case "$m$c" in *[!0-9]*|"") echo "$1 $2"; return;; esac
    if [ "${#m}" = 9 ] && [ "${#c}" = 9 ]; then echo "$1 $2 $3.$m $4.$c"; else echo "$1 $2"; fi
}
linked() {
    [ -L "$1" ] || { [ "$1" != "${1%/*}" ] && linked "${1%/*}"; }
}
as_noted() {
    case "$1" in */*) ;; *) [ ! -L "$1" ] || { [ "link $(readlink "./$1")" = "$2" ]; return; };; esac
    ! linked "$1" && [ -f "$1" ] || return 1
    case "$2" in part) return 0;; *" "*" "*" "*) [ "$2" = "$(stamp "$1")" ];; *) return 1;; esac
}
[ ! -L "$3" ] && [ -d "$3" ] || { echo gone; exit 0; }
folder=$3
cd "$folder" && shift 3 || exit 1
at=0 taken=
while [ $# -gt 1 ]; do
    if as_noted "$1" "$2" && rm "./$1" </dev/null; then
        taken="$taken $at"
        way=$1
        while [ "$way" != "${way%/*}" ]; do
            way=${way%/*}
            rmdir "./$way" 2>/dev/null || break
        done
    fi
    at=$((at + 1))
    shift 2
done
left=$(find . ! -type d -exec echo x \; 2>/dev/null | wc -l)
[ -z "$(find . 2>&1 >/dev/null)" ] || left=all          # a folder in it cannot be read
cd .. && rmdir "$folder" 2>/dev/null && left=gone
echo $left $taken
"""

TIMES = """
[ ! -L "$1" ] && cd "$1" && [ ! -L lock ] && [ ! -L "lock/$2" ] &&
    [ -d "lock/$2" ] && touch "lock/$2" || exit 124
shift 2
for d; do [ -d "$d" ] && [ ! -L "$d" ] && echo "$(stat -c %y "$d")/$d"; done
exit 0
"""

# The cable's stdin stays open for the life of the launch. EOF also stops
# the whole group if the computer disappears before it can send a signal.
RUN = r"""
command -v setsid >/dev/null || exit 126
samples=$2
root=${samples%/*}
lock=$root/lock/$3
[ ! -L "$root" ] && [ ! -L "$root/lock" ] && [ ! -L "$lock" ] && [ -d "$lock" ] && touch "$lock" || exit 124
cd "$1" || exit 125
shift 3
exec 3<&0
setsid "$@" </dev/null 3<&- &
pid=$!
stop() { kill -9 -"$pid" 2>/dev/null || kill -9 "$pid" 2>/dev/null; }
trap stop HUP INT TERM
(read -r line <&3; stop) >/dev/null 2>&1 &
watch=$!
: >"$samples"       # the program can end before the reader has opened it
# The shell of a phone waits by itself. `sleep` is a program, and starting one costs a phone far more than a look. Nothing is ever written to fd 3, so that the
# time runs out there. A shell that cannot do this starts `sleep`.
pause() { read -t "$1" -r _ <&3; [ $? -gt 128 ] || sleep "$2" || sleep 1; }
(
    clocks=
    for group in /sys/devices/system/cpu/cpufreq/policy*; do
        read -r most <"$group/cpuinfo_max_freq" && [ "$most" -ge 1000 ] || continue
        clocks="$clocks $group $most" cores=
        read -r cores <"$group/related_cpus"
        echo "cores $cores"
    done
    pause 0.15 0.15 || exit
    while read -r at _ </proc/uptime; do
        most= size= allowed=        # read here and not by grep: starting a program takes a phone longer than the rest of a look
        while read -r name value _; do
            case $name in
                VmHWM:) most=$value ;;
                VmRSS:) size=$value ;;
                Cpus_allowed_list:) allowed=$value; break ;;
            esac
        done < /proc/$pid/status
        [ "$most" ] && [ "$size" ] && [ "$allowed" ] || break
        line="$at $most $size $allowed"
        set -- $clocks
        while [ $# -gt 1 ]; do      # in percent, because the numbers of this shell have 32 bits
            read -r now <"$1/scaling_max_freq" && now=$((100 * now / $2)) || now=-      # a group that is switched off gives nothing
            line="$line $now"
            shift 2
        done
        echo "$line"
        pause 0.2 0.25 || break     # three looks have to fall into a reply of one second
    done
) >>"$samples" 2>/dev/null &
reader=$!
wait "$pid" 2>/dev/null
code=$?
# mksh gives 256 plus the signal, other shells give 128 plus the signal.
[ "$code" -le 256 ] || code=$((code - 128))
kill -9 "$watch" "$reader" 2>/dev/null       # with a softer signal the shell of a phone can end its whole group
wait "$watch" "$reader" 2>/dev/null
stop
printf '\n%s %s\n' "${samples##*/}" "$code" >&2
cat "$samples" >&2 2>/dev/null      # from here to the last word nothing else may speak: one strange word, and the launch counts as lost
rm -f "$samples" 2>/dev/null
over=
{ read -r over _ </proc/uptime; } 2>/dev/null     # not every phone lets the shell read it
echo "over ${over:-0}" >&2     # the last word, so that the computer can set its own clock beside that of the looks
"""


def digest(path):
    return file_hash(path).hexdigest()


def program_files(path, only=None):
    """`only` = the files that count, where others lie beside them. Their folders go along."""
    files = sorted(path.rglob("*") if only is None else {p for f in only for p in (f, *f.parents) if path in p.parents})
    sums = {p.relative_to(path).as_posix(): None if p.is_dir() else digest(p) for p in files}
    return files, sums, hashlib.sha256(repr(sums).encode()).hexdigest()


def groups(items, fits):
    """Split only when the quoted command would be too long."""
    if fits(items):
        yield items
    elif len(items) < 2:
        raise RowError("phone.py:1: the adb command is too large. Use fewer files or shorter names.")
    else:
        middle = len(items) // 2
        yield from groups(items[:middle], fits)
        yield from groups(items[middle:], fits)


def exact(stamp):
    return stamp and type(stamp[0]) is int and re.fullmatch(r"([0-9]+ [0-9]+)\.[0-9]{9} ([0-9]+\.[0-9]{9})", str(stamp[1]))


def stable(stamp):
    # f2fs can lose the mtime fraction on writeback. Keep the old shape, including all of ctime.
    if fields := exact(stamp):
        return [stamp[0], f"{fields[1]}.000000000 {fields[2]}"]
    return stamp


def preparation(folder):
    return "." in folder and not folder.startswith(".partial-")


def prepared(name, models):
    # The stand-in uses short suffixes. LiteRT-LM includes the time and size.
    for model in models:
        if name.startswith(model):
            ending = name[len(model):]
            if ending in (".prepared", ".cache", "_cache", ".good", ".half", ".second") or re.fullmatch(
                    r"_\d+_\d+(?:\.xnnpack_cache|_mldrift_(?:program|weight)_cache\.bin)", ending):
                return True
    return False


def notice(message, *, stdout=True):
    if stdout:
        print(message, flush=True)
    print("phone.py: " + " ".join(message.splitlines()), file=sys.stderr, flush=True)


class Phone:
    platform = "android-arm64"
    later = frozenset()

    def __init__(self, serial=None, adb="adb"):
        self._adb = [str(adb)]
        lines = self._call("devices").splitlines()
        devices = [line.split()[:2] for line in lines[1:] if len(line.split()) >= 2 and not line.startswith(("*", "List of devices"))]
        found = [row for row in devices if serial is None or row[0] == serial]
        if len(found) != 1:
            why = "several phones. Name one with --on" if found else "no matching phone. Connect it and run adb devices"
            raise RuntimeError(f"phone.py:1: adb devices shows {why}.")
        serial, status = found[0]
        if status != "device":
            raise RuntimeError(f"phone.py:1: adb devices shows {status}. Reconnect, unlock the phone "
                               "and allow this computer, then run adb devices.")
        self._adb += ["-s", serial]
        # Plans, logs and pages repeat these words, so they never name the phone.
        self._on = " --on SERIAL" if len(devices) > 1 else ""
        self._command = "adb -s SERIAL shell" if self._on else "adb shell"
        self._lock_lost = f"phone.py:1: cannot use the phone lock. Check {self._command} ls {ROOT}/lock and retry."
        # adb on Windows writes what the phone says as text: every \n comes with a \r before it.
        self._text = self._shell("sh", "-c", ECHO, raw=True).endswith(b"\r\n")
        computer = own_name()
        self._owner = f"{int(time.time())}-{os.getpid()}-{time.time_ns()}-{computer}"
        self._cable, self._checked, self._kept, self._there, self._apart, self._spoilt = None, set(), None, set(), {}, set()
        self._held, self.dropped = set(), {}
        owner = self._script(LOCK)
        if owner.endswith("-" + computer) and not running(int(owner.split("-")[1])):        # killed, so it could not give the phone back
            owner = self._script(LOCK, owner)
        if owner:
            lock = ROOT + "/lock"
            if owner == "pending":
                why = "The phone lock is empty. A run may be starting."
            else:
                since, pid, *_ = owner.split("-")
                why = f"The lock says computer process {pid} holds the phone since {time.ctime(int(since))}."
                lock = f"{lock}/{owner} {lock}"
            raise RuntimeError(f"phone.py:1: {why} Retry after the run ends. An abandoned lock can last 24 hours. "
                               f"Only if sure no run is active, use {self._command} rmdir {lock}")
        try:
            self._read()
            self._partials(acquiring=True)
            if not self._kept:
                self._kept = None
        except BaseException:
            self.release()
            raise

    def _refusal(self, code, error, *paths):
        # A missing launch report alone says nothing about whether the engine ran.
        if code != 1 or not error or DISCONNECTED.search(error):
            return
        try:
            if not self._shell("getprop", "ro.product.model", timeout=5):
                return
        except RuntimeError:
            return
        # Plans and morning reports can be shared. Keep just the diagnostic.
        error = error.splitlines()[-1]
        for private in (*paths, self._adb[-1]):
            error = error.replace(private, "...")
        error = re.sub(r"(?i)(?:[a-z]:)?[/\\](?:users|home)[/\\]+[^/\\\s]+", "~", error)
        reason = "".join(c for c in error if c.isprintable()).strip()
        if not reason:
            return
        advice = ""
        if "No space left" in reason:
            advice = f"phone.py:1: phone storage full. Run python3 next/phone.py clean{self._on}"
        elif paths and "Permission denied" in reason:
            advice = f"phone.py:1: adb push denied. Check {self._command} ls -ld {ROOT}."
        raise Refused(reason, advice)

    def _call(self, *args, optional=False, timeout=30, raw=False):
        try:
            result = sp.run(self._adb + list(args), stdin=sp.DEVNULL, capture_output=True, timeout=timeout)
        except OSError:
            raise RuntimeError("phone.py:1: cannot start adb. Install platform-tools and run adb devices.") from None
        except sp.TimeoutExpired:
            raise CableError(LOST) from None
        if result.returncode == 124:
            raise RuntimeError(self._lock_lost)
        if result.returncode:
            error = result.stderr.decode("utf-8", "replace").strip()
            if args[0] == "push":
                self._refusal(result.returncode, error, *args[1:])
                raise CableError(LOST)
            if b"No space left" in result.stderr:
                raise RuntimeError(f"phone.py:1: phone storage full. Run python3 next/phone.py clean{self._on}")
            last = error.splitlines()[-1] if error else f"exit {result.returncode}"
            device = args[0] == "shell" and not last.startswith(("adb:", "adb.exe:", "error:"))
            if not device and DISCONNECTED.search(last):
                raise CableError(LOST)
            if optional:
                return ""
            if device:
                raise RuntimeError(f"phone.py:1: phone command failed. Check {self._command} ls -lA {ROOT}. {last}")
            raise RuntimeError(f"phone.py:1: adb {args[0]} failed. Check USB access with adb devices.")
        return result.stdout if raw else result.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()

    def _fits(self, *args):
        # Even a Linux shell can be driving adb.exe. Allow for quoting on both ends.
        return len(os.fsencode(sp.list2cmdline([*self._adb, *args]))) + 1 <= ADB_LIMIT

    def _shell(self, *args, **options):
        words = shlex.join(args)
        if not self._fits("shell", words):
            raise RowError("phone.py:1: the adb command is too large. Use fewer files or shorter names.")
        return self._call("shell", words, **options)

    def _arguments(self, script, *args):
        return "sh", "-c", script, "phone", ROOT, self._owner, *args

    def _script(self, script, *args, **options):
        return self._shell(*self._arguments(script, *args), **options)

    def _groups(self, script, rows, *fixed):
        def words(part):
            return list(itertools.chain.from_iterable(part)) if script == FORGET else part

        def fits(part):
            args = self._arguments(script, *fixed, *words(part))
            return self._fits("shell", shlex.join(args))
        for part in groups(rows, fits):
            yield words(part)

    def _partials(self, prefix=".partial-", *, acquiring=False):
        for folder, files in list((self._kept or {}).items()):
            if not folder.startswith(prefix):
                continue
            pending = next((n for n, stamp in files.items() if stamp is None), None)
            if pending and pending in self._files("./" + folder, pending):
                # The rename finished. A later .new belongs to somebody else.
                files.pop(pending + ".new", None)
                if acquiring:
                    continue     # leave the unverified copy until first use or clean
            self._forget(folder, stdout=False)

    def _parts(self, folder, files, ended=False):
        # A push can stop between any two names. Only one .new can be in flight.
        dirs = [n for n, s in files.items() if not s]
        names = [n for n, s in files.items() if s]
        present = self._files("./" + folder, *files, *(n + ".new" for n in names))
        hashes = self._hashes(folder, [n for n in names if n in present and present[n][0] != "link"])
        ours = {}
        for n in names:
            sha, _, stamp = files[n].partition(" ")
            pending = stamp.isdigit()
            if n in present and present[n][0] != "link" and (ended or hashes.get(n) == sha) and (
                    pending or stamp.partition(".")[0] == self._identity(present[n])):
                ours[n] = present[n]
            elif n not in present and pending:
                temp = n + ".new"
                part = present.get(temp)
                if part and type(part[0]) is int:
                    # A full temporary file must already have the right content.
                    if part[0] < int(stamp) or part[0] == int(stamp) and self._hashes(folder, [temp]).get(temp) == sha:
                        ours[temp] = part
                if not ended:
                    break
        # FORGET prunes parents of files it removes. Empty branches need their own rmdir.
        if dirs and folder not in self._files(".", folder):
            links = present.keys() & set(dirs)
            for name in reversed(dirs):
                if not any(n.startswith(name + "/") for n in ours) and not any(name.startswith(d + "/") for d in links):
                    self._script(FORGET, ROOT + "/" + folder + "/" + name, optional=True)
        return ours

    @staticmethod
    def _identity(stamp):
        # chmod changes ctime when STAMPS gives the whole release its execute bits.
        return fields[1] if (fields := exact(stamp)) else "-"

    def _finished(self, folder, stamps):
        # Only the last push needs its sizes replaced by identities. Keep the parent names in every row.
        planned = {}
        for n, value in self._kept[folder].items():
            if not value:
                planned[n] = ""
                continue
            sha, _, size = value.partition(" ")
            if not size.isdigit():
                continue
            stamp = stamps.get(n)
            if not stamp or stamp[0] == "link":
                raise RowError(f"phone.py:1: cannot stamp {n}. Check {self._command} ls {ROOT}/{folder}.")
            identity = self._identity(stamp)
            # Older readers need the suffix to retire the reservation for .new.
            planned[n] = sha + " " + (identity + ".000000000" if identity != "-" else "-")
        return planned

    def release(self):
        def keep_first():
            return suppress(RuntimeError, OSError) if sys.exc_info()[0] else nullcontext()
        try:
            with keep_first():
                self._partials(".partial-" + self._owner)
        finally:
            self._kept = None
            with keep_first():
                self._script(UNLOCK)

    def _journal(self, script, *args):
        text = self._script(script, *args)
        if text == "link":
            raise RuntimeError(f"phone.py:1: {ROOT}/.kept is a link. Take it away and retry.")
        return text

    def _remember(self, folder, files):
        if folder.startswith(".partial-"):
            pending = [name for name, stamp in files.items() if stamp is None]
            if len(pending) > 1:
                # Older writers listed every name before the first push.
                files = {n: s for n, s in files.items() if s is not None}
            elif pending:
                # Two successive reservations cover both sides of adb's rename.
                temp = pending[0] + ".new"
                if self._kept.get(folder, {}).get(temp, False) is None:
                    files[temp] = None
            elif files and self._batch(folder) and all(isinstance(s, str) for s in files.values()):
                # Carry finished pushes forward, never an old reservation for a name.
                files = {n: s for n, s in self._kept[folder].items() if s and not s.partition(" ")[2].isdigit()} | files
        self._kept[folder] = {n: stable(s) for n, s in files.items()}

    def _read(self):
        text = self._journal(JOURNAL)
        names, _, lines = text.partition("\n/")
        self._there, self._kept = set(names.split("\n")), {}
        unused, self._unreported = {}, {}
        # JOURNAL puts a newline on each side of its argument. Only a continued list starts with a tab.
        for line in lines.replace(",\n\n\t", ",").split("\n"):
            try:
                row = json.loads(line)
                folder, files = row["folder"], row.get("started", row["files"])
                if folder in ("", ".", "..", "lock") or "/" in folder or folder.startswith("-"):
                    continue
                if "started" in row and (row["files"] != {} or not preparation(folder)):
                    continue
                batch = folder.startswith(".partial-") and all(
                    isinstance(s, str) and re.fullmatch(r"(?:[a-f0-9]{64} (?:-|[0-9]{1,20}(?: [0-9]+\.[0-9]{9})?))?", s)
                    and ("/" not in n or files.get(n.rpartition("/")[0]) == "") for n, s in files.items())
                if all(not ({"", ".", ".."} & set(n.split("/"))) and "\0" not in n and
                       (batch or s is None or isinstance(s, list) and len(s) == 2 and type(s[1]) in (str, int) and "\0" not in str(s[1])
                        and (type(s[0]) is int or s[0] == "link"))
                       for n, s in files.items()):
                    self._remember(folder, files)
                    self._unreported.pop(folder, None)
                    if "started" in row:
                        others, until = row.get("others"), row.get("until")
                        if not isinstance(others, list) or not all(isinstance(n, str) for n in others):
                            others, until = [], None
                        if type(until) not in (int, float) or not 0 < until < float("inf"):
                            until = None
                        self._unreported[folder] = set(others), until
                        unused[folder] = "an unfinished launch"
                    elif preparation(folder) and row.get("ready") is not True:
                        unused[folder] = "a preparation with no known result"
                    else:
                        unused.pop(folder, None)
            except (ValueError, TypeError, KeyError, AttributeError):
                pass            # an empty line, or one that the cable cut off
        if lines.strip() and not self._kept:
            self._kept = None
            raise RuntimeError(f"phone.py:1: {ROOT}/.kept is unrecognized. Move it away and retry.")
        self._kept = {folder: files for folder, files in self._kept.items() if files and folder in self._there}
        for folder in sorted(unused.keys() & self._kept.keys()):
            # Older versions recorded the model links even when there was no preparation.
            files = self._kept[folder]
            if (folder not in self._unreported and all(s and s[0] == "link" for s in files.values())
                    and self._files(folder) == files):
                continue
            self._spoilt.add(folder)
            self._unused(folder, unused[folder])

    def _unused(self, folder, why):
        files = self._kept[folder]
        size = sum(s[0] for s in files.values() if s and type(s[0]) is int)
        names = ", ".join(files)
        notice(f"Leaving {ROOT}/{folder} out of use after {why}. Noted {size} bytes in {names}. "
               f"Check {self._command} ls -lA {shlex.quote(ROOT + '/' + folder)}", stdout=False)

    def _file_list(self, row, script, args):
        def fits(items):
            piece = "\t" + ",".join(items) + ","
            return self._fits("shell", shlex.join(self._arguments(script, piece, *args))) and (
                script != MOVE or self._fits("shell", shlex.join(self._arguments(JOURNAL, piece))))

        # _read joins the pieces before parsing JSON, even for a comma in a name.
        # Only the last command can finish the list and check the path or move the folder.
        parts = groups(row.split(","), fits)
        row = ",".join(next(parts))
        for part in parts:
            self._journal(JOURNAL, row + ",")
            row = "\t" + ",".join(part)
        return row

    def _note(self, folder, files, stage="", *, ready=False, others=None, until=None, check=None):
        # The note goes first. A note of a folder that did not come is dropped by the next start, a folder without a note stays for ever.
        # Readers that know only "files" must also leave a launch without a result alone.
        entry = dict(folder=folder, files=files)
        if files and preparation(folder):
            if ready or folder not in self._spoilt:
                entry["ready"] = True
            else:
                entry.update(files={}, started=files)
                if others is not None:
                    entry["others"] = sorted(others)
                    if until is not None:
                        entry["until"] = until
        row = json.dumps(entry)
        if stage:
            # Retire the reservations even if the reply is lost. A later .new is not ours.
            verified = self._finished(stage, files) if self._batch(stage) else files
            row = json.dumps(dict(folder=stage, files=verified)) + "\n" + row
            script, args = MOVE, [stage, folder]
        else:
            script = JOURNAL
            args = [check] if check else [f"{folder}/{name}" for name, stamp in files.items() if stamp is None]
            if check and folder not in self._kept:
                # Older readers ignore hash strings. Give them a valid empty note even on a new phone.
                row = json.dumps(dict(folder=folder, files={})) + "\n" + row
        if stage or check or folder in self._kept or preparation(folder):
            row = self._file_list(row, script, args)
        if self._journal(script, row, *args) == "occupied":
            raise RuntimeError(f"phone.py:1: {args[0]} is already there. Check {self._command} ls {ROOT}/{folder}.")
        if others is None:
            self._unreported.pop(folder, None)
        else:
            self._unreported[folder] = set(others), until
        if files:
            self._remember(folder, files)
        else:
            self._kept.pop(folder, None)
            self._checked.discard(folder)

    def _remove(self, folder, files):
        # Both names of a pending push were checked before the first byte.
        part = "part" if folder.startswith(".partial-") else "0"
        stamps = [part if not s else "{} {}".format(*s) if s[0] == "link" or exact(s) else "0" for s in files.values()]
        taken = []
        for rows in self._groups(FORGET, list(zip(files, stamps)), folder):
            # FORGET compares the phone's text. Read it again without chmod, even for a finished part.
            check = {name: 2 * i + 1 for i, name in enumerate(rows[::2]) if exact(files[name])}
            for _ in range(2):     # the fraction can go between the two
                if check:
                    now = self._files("./" + folder, *check, raw=True)
                    for name, i in check.items():
                        stamp = now.get(name)
                        rows[i] = "{} {}".format(*stamp) if stable(stamp) == files[name] else "0"
                left, *indices = self._script(FORGET, folder, *rows, timeout=600, optional=True).split() or ["all"]
                for at in map(int, indices):
                    taken.append(rows[2 * at])
                    rows[2 * at + 1] = "0"     # whatever comes under this name later is not ours
                if left in ("gone", "all") or all(rows[i] == "0" for i in check.values()):
                    break
            if left in ("gone", "all"):
                break
        if taken:
            count = "1 entry" if len(taken) == 1 else f"{len(taken)} entries"
            notice(f"Removed {count} from {ROOT}/{folder}.", stdout=False)
        return left, taken

    def _batch(self, folder):
        files = self._kept.get(folder)
        return files and all(isinstance(s, str) for s in files.values())

    def _forget(self, folder, *, stdout=True, ended=False):
        """Take away what is its own in a folder, and give the bytes."""
        files = self._kept[folder]
        self.dropped[folder] = self.dropped.get(folder, 0) + 1
        if self._batch(folder):
            files = self._parts(folder, files, ended)
        left, taken = self._remove(folder, files)
        freed = sum(files[n][0] for n in taken if files[n] and type(files[n][0]) is int)
        remaining = {}
        if left == "gone":
            self._there.discard(folder)
        elif left == "0":
            notice(f"{ROOT}/{folder} holds nothing but empty folders. Delete them by hand.", stdout=stdout)
        else:
            count = "1 entry" if left == "1" else f"{left} entries"
            notice(f"{ROOT}/{folder} keeps files. Check {count} by hand for missing or changed stamps "
                   f"or access problems. Run {self._command} ls -lA {shlex.quote(ROOT + '/' + folder)}", stdout=stdout)
            if left == "all":
                remaining = {n: s for n, s in files.items() if n not in taken}
            elif not folder.startswith(".partial-"):
                # Keep the original stamp. A file under the same name may belong to somebody else.
                present = self._present(folder)
                remaining = {n: s for n, s in files.items() if n not in taken and n in present}
        if remaining != self._kept[folder]:
            self._note(folder, remaining)
        return freed

    def _name(self, base, file=None):
        """Some programs know the format by its extension, so keep a copy for each name."""
        names = itertools.chain([base], (f"{base}-{n}" for n in itertools.count(2)))
        return next(name for name in names if name not in self._spoilt and
                    (name not in self._there or name in self._kept and file in ("", *self._kept[name])))

    def _memory(self, field, read=None):
        match = re.search(field + r":\s+(\d+)", (read or self._shell)("cat", "/proc/meminfo"))
        return int(match[1]) // 1024 if match else None

    def facts(self):
        props = dict(re.findall(r"\[(.*?)\]: \[(.*?)\]", self._shell("getprop")))
        # brand/product/device:version/id/incremental:type/keys
        build = re.fullmatch(r"[^:]+:[^/:]+/([^/:]+/[^/:]+):[^:]+", props.get("ro.build.fingerprint", ""))
        if self._cable is None:
            self._partials()
            noop = self.start(["true"], {}, ROOT, 10)
            self._cable = (noop.ended - noop.started) * 1000
        fallback = "/".join(filter(None, (props.get("ro.build.id"), props.get("ro.build.version.incremental"))))
        return dict(machine=props["ro.product.model"], chip=props.get("ro.soc.model", "").strip() or None,
                    system=system_text("Android", props["ro.build.version.release"], build[1] if build else fallback),
                    unit=hashlib.sha256(self._adb[-1].encode()).hexdigest()[:10],
                    cores=int(self._shell("nproc")), memory_mb=self._memory("MemTotal"), cable_ms=self._cable)

    def after_launch(self):
        # Retry just the missing reading. Some phones never report clocks, heat or load.
        retried = False

        def read(*args, **options):
            nonlocal retried
            for attempt in range(2):
                if attempt:
                    time.sleep(1)
                    retried = True
                try:
                    text = self._shell(*args, timeout=5, **options)
                except CableError:
                    if attempt:     # the first may just have been slow
                        raise
                except RuntimeError as error:
                    if str(error) == self._lock_lost:
                        raise
                else:
                    if text.strip():
                        return text
            raise NoState

        try:
            data = self.state(read)
        except NoState:
            return {}, SILENT
        return data, ANSWERED if retried else None

    def state(self, read=None):
        data = dict(warm=None, others=False, free_mb=self._memory("MemAvailable", read))
        found = self._shell("sh", "-c", CLOCKS, optional=True)
        data["clock_limit"] = clock_limit(dict(line.split(":", 1) for line in found.split() if ":" in line))
        # An answer that was cut short can end in the middle of a number. Only a line with its end counts.
        whole = (read or self._shell)("dumpsys", "battery", raw=True).decode("utf-8", "replace").rpartition("\n")[0]
        battery = dict(re.findall(r"^\s*([\w ]+): (\S+)", whole, re.M))
        numbers = {k: int(v) for k, v in battery.items() if re.fullmatch(r"-?[0-9]+", v)}
        if "level" in numbers:
            data["battery"] = round(100 * numbers["level"] / (numbers.get("scale") or 100))
        power = [v for k, v in battery.items() if k.endswith(" powered")]
        if power:
            data["on_power"] = "true" in power
        if "temperature" in numbers:
            data["battery_c"] = numbers["temperature"] / 10
            if data["battery_c"] > 36:
                data["warm"] = f"Battery is at {data['battery_c']} C."
        thermal = self._shell("dumpsys", "thermalservice", optional=True)
        if match := re.search(r"Thermal Status:\s*(\d+)", thermal):
            data["thermal"] = int(match[1])
            if data["thermal"]:
                data["warm"] = f"Android thermal status is {match[1]}."
        top = self._shell("top", "-b", "-n", "1", "-o", "PID,%CPU,ARGS", optional=True)
        for pid, cpu, args in re.findall(r"^\s*(\d+)\s+([\d.]+)%?\s+(.+)", top, re.M):
            if ROOT in args or "/data/local/tmp/llmbench/" in args:
                data.update(others=True, busy_with="Another benchmark is running.")
                break
            if float(cpu) > 50:
                data.update(others=True, busy_with=f"Another process uses {cpu}% of a core.")
                break
        return {k: v for k, v in data.items() if v is not None or k == "warm"}

    def put(self, path, sha=None, only=None):
        # The Hugging Face cache keeps a file under its digest, and a link has its name. LiteRT-LM reads the kind of a file from the name.
        path = Path(path)
        named = path.name
        folder = path.is_dir()
        if folder:
            files, sums, mark = program_files(path, only)
        elif named.endswith(".gguf"):
            from fetch import model_bits
            files = [path.with_name(n) for n in model_bits.shard_names(named, os.listdir(path.parent))]
            sums = {p.name: digest(p) for p in files}
            mark = model_bits.content_key(sums)
        else:
            files, mark = [path], digest(path)
            sums = {named: mark}
        if sha and not folder and sha.removeprefix("sha256:").lower() not in (mark, mark[:16]):
            raise RuntimeError("phone.py:1: wrong sha256. Check the file with sha256sum.")
        name = "" if folder else named
        for attempt in range(3):
            try:
                if self._kept is None or attempt:
                    self._read()
                dest = self._name(mark[:16], name)
                while dest in self._kept and not self._cached(dest, sums):
                    self._spoilt.add(dest)      # its note stays, for what is still this program's in it
                    dest = self._name(mark[:16], name)
                if dest not in self._kept:
                    self._upload(dest, files, sums)
                else:
                    self._partials()
                self._checked.add(dest)
                self._held.add(dest)
                return f"{ROOT}/{dest}" if folder else f"{ROOT}/{dest}/{named}"
            except CableError:
                if attempt == 2:
                    raise
                time.sleep((1, 59)[attempt])

    def apart(self, path, program, prepares=True):
        """The same file in a folder of its own for this program. Some engines write what they prepared beside the file, under a name
        that does not say which release wrote it, and the next release would read it."""
        base, _, name = str(path).removeprefix(ROOT + "/").partition("/")
        if not name:
            return path         # a folder of files
        dest = self._name(str(program).removeprefix(ROOT + "/").partition("/")[0] + "." + base, name)
        self._held.update((base, dest))
        # A split GGUF opens the other shards by name beside the first one.
        links = {n: ["link", f"../{base}/{n}"] for n in self._kept[base]}
        if prepares and not any(map(exact, self._kept.get(dest, {}).values())):
            self._room(sum(stamp[0] for stamp in self._kept[base].values()) + 2 * GB)
        if dest not in self._kept:
            self._note(dest, links)
        for part in self._groups(APART, list(links), dest, base):
            self._script(APART, dest, base, *part)
        self._check_links(dest, links)
        self._there.add(dest)
        return f"{ROOT}/{dest}/{name}"

    def _check_links(self, dest, links):
        files = self._files(dest)
        noted = self._kept[dest]
        # What lay here before this launch, or was changed since the last one, is somebody else's. Nothing is written through a link.
        others = {n: stamp for n, stamp in files.items() if stamp != noted.get(n)}
        if not links.items() <= files.items() or any(stamp[0] == "link" for stamp in others.values()):
            raise ValueError(f"phone.py:1: {ROOT}/{dest} is not what this program put there. Move it away and retry.")       # the other engines go on
        self._apart[dest] = others

    def _files(self, folder, *names, raw=False):
        """{file: its stamp} of what the phone lists of a folder."""
        listing = b"".join(self._script(STAMPS, folder, *part, raw=True) for part in self._groups(STAMPS, names, folder))
        words = (listing.replace(b"\r\n", b"\n") if self._text else listing).decode("utf-8", "replace").split("\0")
        files = {name: [int(a) if a.isdigit() else a, b] for name, (a, _, b) in zip(words[::2], (stamp.partition(" ") for stamp in words[1::2]))}
        return files if raw else {n: stable(s) for n, s in files.items()}

    def _written(self, folder, broken):
        """Only known preparation names that were free before launch can belong to the program."""
        noted = self._kept[folder]
        models = tuple(name for name, stamp in noted.items() if stamp and stamp[0] == "link")
        files = {name: stamp for name, stamp in self._files(folder).items()
                 if name not in self._apart[folder] and (stamp == noted[name] if name in models else stamp[0] != "link" and prepared(name, models))}
        unfinished = {n: stamp for n, stamp in files.items() if stamp != noted.get(n)}
        if broken and unfinished:
            notice(f"Removing unfinished files of the failed launch in {ROOT}/{folder}.")
            _, taken = self._remove(folder, unfinished)
            for name in taken:
                del files[name]
            if len(taken) != len(unfinished):
                notice(f"Unfinished files remain. Check {self._command} ls {ROOT}/{folder}.")
                broken = None
        if noted.keys() - files.keys():
            self.dropped[folder] = self.dropped.get(folder, 0) + 1     # what was prepared went with the failed launch
        self._note(folder, files, ready=broken is not None)
        if broken is not None:
            self._spoilt.discard(folder)

    def _cached(self, dest, sums):
        wanted = {n: sha for n, sha in sums.items() if sha}
        noted = self._kept[dest]
        if wanted.keys() != noted.keys():
            return False
        files = self._files(dest, *wanted)
        check = dest not in self._checked
        for n, stamp in noted.items():
            if not stamp or n not in files or files[n][0] != stamp[0]:
                return False
            if not exact(stamp):
                check = True
            elif files[n] != stamp:
                return False
        if not check:
            return True
        return self._hashes(dest, wanted) == wanted

    def _hashes(self, folder, names):
        found = {}
        if not names:
            return found
        for part in self._groups(HASHES, list(names), folder):
            listing = self._script(HASHES, folder, *part, optional=True, timeout=1800)
            # GNU sha256sum escapes newlines. Android can print them literally.
            hashes = re.findall(r"(?m)^\\?([0-9a-f]{64}) ", listing)
            if len(hashes) == len(part):
                found.update(zip(part, hashes))
        return found

    def _free(self):
        space = self._shell("df", "-k", ROOT).split("\n")[-1].split()
        if len(space) < 5 or not all(n.isdigit() for n in space[-5:-2]) or not re.fullmatch(r"[0-9]+%", space[-2]):
            raise RuntimeError(f"phone.py:1: cannot read free space. Check {self._command} df -k /data.")
        return int(space[-3]) * 1024

    def _present(self, folder):
        # A plain listing leaves the folder's age alone. The ./ prefix keeps STAMPS from changing a finished part's mode.
        names = self._kept[folder]
        path = "./" + folder if folder.startswith(".partial-") else folder
        present = self._files(path, *names) if any("/" in n for n in names) else self._files(path)
        if folder in self._unreported:
            others, until = self._unreported[folder]
            models = tuple(n for n, s in names.items() if s and s[0] == "link" and present.get(n) == s)
            if models:
                # Save the stamps once so a later neighbour cannot become a launch file.
                new = {}
                for n, s in present.items():
                    if n in names or n in others or not n.startswith(models):
                        continue
                    if prepared(n, models) and until is not None and exact(s) and Decimal(s[1].split()[2]) <= Decimal(str(until)):
                        new[n] = s
                    else:
                        notice(f"Leaving {n!r} in {ROOT}/{folder}. The launch note does not show who wrote it. "
                               f"Check {self._command} ls -lA {shlex.quote(ROOT + '/' + folder)}")
                if until is not None:
                    self._note(folder, {**names, **new})
        return present

    def copy_of(self, path):
        """The path and how often its folder was taken away. A folder that comes back has the same name and nothing prepared in it."""
        return path, self.dropped.get(str(path).removeprefix(ROOT + "/").partition("/")[0], 0)

    def left_out(self):
        # A model may fit by itself but leave no room for its preparation or the next row.
        self._checked.clear()
        self._held.clear()
        self._apart.clear()

    def _room(self, need):
        # The runner asks for several paths before each launch. Any of them may still be needed.
        free = self._free()
        if free >= need:
            return
        # A saved weekly order can also be run by hand.
        if not nightly():
            raise NoRoom(f"needs {need - free} more bytes on the phone, so run python3 next/phone.py clean --keep-gb 0{self._on}")
        held = self._held - self._spoilt
        candidates = []
        for folder in self._oldest():
            if folder in held:
                continue
            present = self._present(folder)
            partial = folder.startswith(".partial-")
            size = sum(s[0] for n, stamp in self._kept[folder].items()
                       if exact(s := present.get(n)) and (s == stamp or partial and stamp is None))
            abandoned = partial or (preparation(folder) and folder in self._spoilt)
            if size or abandoned:
                rank = 0 if abandoned else 1 if preparation(folder) else 3 if folder[:16] in self.later else 2
                candidates.append((rank, folder, size))
        available = sum(size for _, _, size in candidates)
        for _, folder, size in sorted(candidates, key=lambda row: row[0]):
            if free + available < need:
                break
            notice(f"{ROOT}/{folder} {size} bytes, making room on the phone.")
            self._forget(folder)
            available -= size
            free = self._free()
            if free >= need:
                return
        used = sum(s[0] for d in held for s in self._kept.get(d, {}).values() if s and type(s[0]) is int)
        raise NoRoom(f"phone.py:1: {free} bytes free, need {need} including 2 GiB. "
                     f"This run holds {used} bytes. Only {available} more bytes can be reclaimed. "
                     "Choose fewer or smaller models with --model or --file, or free space on the phone. "
                     f"Check with {self._command} df -k /data")

    def _pushes(self, stage, sources):
        folders = {}
        for name, (path, size) in sources.items():
            parent, _, base = name.rpartition("/")
            # A cache link can have a different name from the file it points to.
            key = parent, name if len(sources) == 1 or size >= LARGE or path.name != base else None
            folders.setdefault(key, []).append(name)
        for (parent, single), names in folders.items():
            def command(part):
                target = single or (parent + "/" if parent else "")
                return ["push", *(str(sources[n][0]) for n in part), stage + "/" + target]
            for part in groups(names, lambda part: self._fits(*command(part))):
                yield part, command(part)

    def _reserve(self, folder, pending, dirs, names, previous, target):
        if len(pending) == 1 and not dirs:
            name, = names
            self._note(folder, {name + ".new": None})
            self._note(folder, {name: None})
            return

        # Looking from the root detects links to other folders and avoids chmod on a neighbour.
        targets = [path for n in names for path in (n, n + ".new")]
        paths = [folder, *(folder + "/" + n for n in (*dirs, *targets))]
        seen = self._files(".", *paths, *(folder + "/" + n for n in previous))
        occupied = next((p for p in paths if p in seen), None)
        # A directory under the explicit file name would redirect adb inside it. Later groups check it in JOURNAL.
        if not previous and not target.endswith("/") and self._script(TIMES, folder + "/" + names[0]):
            occupied = target
        if occupied or set(targets).intersection(dirs):
            if not previous:
                self._note(folder, dict.fromkeys(dirs, ""))
            raise RuntimeError(f"phone.py:1: {occupied or folder} is already there. Check {self._command} ls {ROOT}/{folder}.")

        if previous:
            planned = self._finished(folder, {n: seen.get(folder + "/" + n) for n in previous})
            planned.update((n, pending[n]) for n in names)
            self._note(folder, planned, check=folder + "/" + names[0])

    def _upload(self, dest, files, sums):
        sources = {n: (p.resolve(), p.stat().st_size) for p, (n, sha) in zip(files, sums.items()) if sha}
        self._room(sum(size for _, size in sources.values()) + 2 * GB)
        self._partials()
        folder = self._name(".partial-" + self._owner)
        stage = ROOT + "/" + folder
        pushes = list(self._pushes(stage, sources))
        dirs = [n for n, sha in sums.items() if not sha]
        pending = {n: f"{sums[n]} {size}" for n, (_, size) in sources.items()}
        if len(sums) > 1:
            # Reserve the absent folder first. Even a stop during mkdir must leave a note.
            planned = dict.fromkeys(dirs, "")
            if pushes:
                planned.update((n, pending[n]) for n in pushes[0][0])
            self._note(folder, planned, check=folder)
        self._script(MAKE, folder)
        self._there.add(folder)
        # Siblings in the new folder have no intervening path that could be a link.
        siblings = [stage + "/" + n for n in dirs if "/" not in n]
        if siblings:
            for part in groups(siblings, lambda paths: self._fits("shell", shlex.join(["mkdir", *paths]))):
                self._shell("mkdir", *part)
        for name in dirs:
            if "/" in name:
                self._script(MAKE, folder + "/" + name)

        previous = []
        for names, command in pushes:
            self._reserve(folder, pending, dirs, names, previous, command[-1])
            try:
                self._call(*command, timeout=max(3600, sum(sources[n][1] for n in names) / 500_000))
            except Refused:
                # adb may have gone on after the file that it could not copy. The note stays if this fails.
                with suppress(RuntimeError):
                    if self._batch(folder):
                        self._forget(folder, stdout=False, ended=True)
                raise
            previous = names

        wanted = {n: sums[n] for n in sources}
        if self._hashes(folder, wanted) != wanted:
            if self._batch(folder):
                self._forget(folder, stdout=False, ended=True)
            else:
                self._partials(folder)
            raise RowError("phone.py:1: phone sha256 mismatch. Check with sha256sum and retry.")
        stamps = self._files(folder, *wanted) if wanted else {}
        for name in wanted:
            if name not in stamps or stamps[name][0] == "link":
                raise RuntimeError(f"phone.py:1: cannot stamp {name}. Check {self._command} ls {stage}.")
        # Moving the directory leaves its members' stamps unchanged. Commit in the same shell in case the reply is lost.
        self._note(dest, stamps, folder)
        self._there.add(dest)
        self._kept.pop(folder, None)     # never reuse the name of a reservation

    def _oldest(self):
        times = [line for part in self._groups(TIMES, list(self._kept)) for line in self._script(TIMES, *part).splitlines()]
        folders = [folder for _, _, folder in sorted(line.rpartition("/") for line in times)]
        for folder in sorted(self._kept.keys() - set(folders)):
            notice(f"{ROOT}/{folder} was not listed as a folder. Leaving it alone. Check {self._command} ls -lA {ROOT}")
        return folders

    def clean(self, keep_gb):
        if not keep_gb >= 0:
            raise RuntimeError(f"phone.py:1: invalid size. Run python3 next/phone.py clean --keep-gb 20{self._on}")
        self._read()
        unknown = self._there - self._kept.keys() - {"", ".kept", "lock"}
        self._partials()
        rows = []
        for folder in self._oldest():
            present = self._present(folder)
            if preparation(folder) and folder in self._spoilt:
                self._forget(folder)
                continue
            files = self._kept[folder]
            remaining = {n: s for n, s in files.items() if n in present}
            if not remaining:
                self._forget(folder)
                continue
            if remaining != files:
                self._note(folder, remaining)
            size = sum(present[n][0] for n in remaining if type(present[n][0]) is int)
            rows.append((folder, size))
        excess = sum(size for _, size in rows) - keep_gb * GB
        for folder, size in rows:
            if excess <= 0 and keep_gb:
                break
            notice(f"{ROOT}/{folder} {size} bytes")
            excess -= self._forget(folder)
        if excess > 0:
            left = ", ".join(f"{folder}/{name}" for folder, size in rows if size for name in self._kept.get(folder, {}))
            notice(f"{round(excess)} bytes more than asked are still there in {left}. Check {self._command} ls -lA {ROOT}")
        for name in sorted(unknown):
            notice(f"{ROOT}/{name} has no note, so it stays. Delete it by hand if nobody needs it.")

    def start(self, argv, environment, folder, limit):
        samples = ROOT + "/.peak-" + str(time.time_ns())
        command = ["sh", "-c", RUN, "phone", str(folder), samples, self._owner, "env"]
        command.extend(f"{k}={v}" for k, v in environment.items())
        command.extend(map(str, argv))
        out, pieces, ended = bytearray(), [], None

        def read():
            nonlocal ended
            kept = b""
            while chunk := proc.stdout.read1(65536):
                when = time.monotonic()
                if self._text:
                    chunk = kept + chunk
                    kept = chunk[-1:] if chunk.endswith(b"\r") else b""     # its \n is still on the way
                    chunk = chunk[:len(chunk) - len(kept)].replace(b"\r\n", b"\n")
                pieces.append((len(chunk), when))
                out.extend(chunk)
            out.extend(kept)
            # wait(timeout) can notice completion up to 50 ms after EOF.
            ended = time.monotonic()

        # A launch cannot be split. adb takes the whole quoted command as one argument.
        words = shlex.join(command)
        if len(words.encode()) >= 131072 or (os.name == "nt" and
                len(sp.list2cmdline([*self._adb, "shell", words]).encode("utf-16-le")) >= 65534):
            raise ValueError("phone.py:1: an argument exceeds the phone limit. Use {prompt_file} and retry next/run.py.")
        # Another file may have appeared since the last launch, even in the same set.
        used = [d for d in sorted(self._apart) if any(f"{ROOT}/{d}/" in word + "/" for word in command)]
        for d in used:
            if d in self._spoilt:
                raise ValueError(f"phone.py:1: unfinished launch in {ROOT}/{d}. Start again with a fresh folder.")
            self._check_links(d, {n: s for n, s in self._kept[d].items() if s and s[0] == "link"})
        until = None
        if used:
            # TIMES touches the lock first, so its stamp gives the phone's clock.
            stamp = self._script(TIMES, "lock/" + self._owner).partition("/")[0]
            with suppress(ValueError):
                clock = datetime.strptime(re.sub(r"\.\d+", "", stamp), "%Y-%m-%d %H:%M:%S %z")
                until = int(clock.timestamp()) + limit + 60
        for d in used:
            self._spoilt.add(d)
            self._note(d, self._kept[d], others=self._apart[d], until=until)

        def note(broken):
            for d in used:
                if broken is None:
                    self._unused(d, "a launch with no result")
                self._written(d, broken)

        killed = False
        with tempfile.TemporaryFile() as errors, cut_off(note):
            started = time.monotonic()
            with sp.Popen(self._adb + ["shell", words], stdin=sp.PIPE, stdout=sp.PIPE,
                          stderr=errors, start_new_session=True,
                          creationflags=getattr(sp, "CREATE_NEW_PROCESS_GROUP", 0)) as proc:
                reader = threading.Thread(target=read)
                reader.start()
                try:
                    proc.wait(timeout=limit)
                except sp.TimeoutExpired:
                    killed = True
                finally:
                    proc.stdin.close()
                    try:
                        proc.wait(timeout=30)
                    except sp.TimeoutExpired:
                        proc.kill()
                    reader.join()
            errors.seek(0)
            told = errors.read()
            err, marker, footer = (told.replace(b"\r\n", b"\n") if self._text else told).rpartition(b"\n" + samples.rsplit("/", 1)[1].encode() + b" ")
            if proc.returncode == 124:
                raise RuntimeError(self._lock_lost)
            if proc.returncode == 126:
                raise RuntimeError(f"phone.py:1: the phone needs setsid to stop a launch. Check {self._command} which setsid.")
            if proc.returncode == 125:
                raise RuntimeError(f"phone.py:1: cannot enter the program folder. Check {self._command} ls {ROOT}.")
            if proc.returncode or not re.fullmatch(rb"\d+\n(?:cores[ \d]*\n)*(?:[\d.]+ \d+ \d+ [\d,-]+(?: (?:\d+|-))*\n)*over [\d.]+\n", footer):
                if killed:
                    raise CableError(f"phone.py:1: no reply after the time limit. Check {self._command} ps")
                if not marker and not out:
                    self._refusal(proc.returncode, told.decode("utf-8", "replace").strip())
                raise CableError(LOST)
        (code,), *readings, (_, over) = map(bytes.split, footer.splitlines())
        self._held.clear()     # Keep the hashes and link checks for repeated starts, but allow eviction.
        try:
            note(killed or int(code) != 0)
        except RuntimeError as error:
            notice(f"Could not note the launch in {ROOT}. {error}", stdout=False)
        groups = [set(map(int, words)) for name, *words in readings if name == b"cores"]
        readings = readings[len(groups):]
        peak = max((int(high) / 1024 for _, high, *_ in readings), default=None)
        # The reply is timed as it arrives here. The end of a launch arrives as soon as that, and its start can take the phone most of a second.
        samples = [(ended - (float(over) - float(at)), int(rss) / 1024) for at, _, rss, *_ in readings]
        # A group of cores that the program could never use slowed nothing down.
        allowed = [cores_of(reading[3].decode()) for reading in readings]
        used, every = set().union(*allowed), set().union(*groups)
        ran_on = (list_of(set.intersection(*allowed)), list_of(every)) if allowed and every and all(groups) else None
        limits = [min(shares) for _, _, _, _, *row in readings
                  if (shares := [int(share) / 100 for cores, share in zip(groups, row) if share != b"-" and (not cores or cores & used)])]
        return Done(int(code), bytes(out), err, started, pieces, ended, killed, peak, samples=samples, windows=[],
                    clock_limit=(limits[0], min(limits)) if limits else None, ran_on=ran_on)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["clean"])
    parser.add_argument("--keep-gb", type=float, default=20)
    parser.add_argument("--on", metavar="SERIAL", help="phone serial (default: the only phone)")
    options = parser.parse_args()
    try:
        phone = Phone(options.on)
        try:
            phone.clean(options.keep_gb)
        finally:
            phone.release()
    except RuntimeError as error:
        parser.exit(1, str(error) + "\n")
