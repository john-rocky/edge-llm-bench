"""An Android phone connected through adb."""
import argparse
from contextlib import contextmanager, nullcontext, suppress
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

from places import Done, clock_limit, cores_of, file_hash, own_name, running, system_text

ROOT = "/data/local/tmp/edge-llm-bench"
GB = 1 << 30
LOST = "phone.py:1: adb lost the phone. Reconnect it and run adb devices."


class CableError(RuntimeError):
    """Only transfers can be retried after a lost connection."""


@contextmanager
def cut_off(note):
    """What a program had written when its launch was interrupted is noted like the rest."""
    try:
        yield
    except BaseException:
        with suppress(Exception):
            note()
        raise


# Only the winner of rmdir on the old owner's name can replace a stale lock: one that nobody touched for a day by the phone's own
# clock (every start touches it), or $3, whose process is gone.
LOCK = """
[ ! -L "$1" ] && mkdir -p "$1" && cd "$1" && [ ! -L lock ] || exit 1
fresh() { [ "$(($(date +%s) - $(stat -c %Y "$1")))" -le 86400 ]; }
if ! mkdir lock 2>/dev/null; then
    owner=$(ls lock)
    [ "$owner" = "$2" ] && exit 0
    if [ -z "$owner" ]; then
        if fresh lock; then echo pending; exit 0; fi
    elif [ "$owner" != "$3" ] && fresh "lock/$owner"; then
        echo "$owner"; exit 0
    else
        rmdir "lock/$owner" || exit 1
    fi
    rmdir lock && mkdir lock || exit 1
fi
mkdir "lock/$2"
"""

# Older stamps are prefixes. They can locate a copy for verification, never authorize deletion.
STAMP = r"""
stamp() { set -- $(stat -c '%s %Y %i %y %Z %z' "./$1"); echo "$1 $2 $3.${5#*.} $7.${9#*.}"; }
linked() {
    [ -L "$1" ] || { [ "$1" != "${1%/*}" ] && linked "${1%/*}"; }
}
as_noted() {
    case "$1" in */*) ;; *) [ ! -L "$1" ] || { [ "link $(readlink "./$1")" = "$2" ]; return; };; esac
    ! linked "$1" && [ -f "$1" ] && { [ "$2" = part ] || [ "$2" = "$(stamp "$1")" ]; }
}
"""

CACHED = STAMP + """
cd "$1" && [ ! -L "$2" ] && cd "$2" 2>/dev/null || exit 0
[ -z "$3" ] || [ -f "$3" ] || exit 0
shift 3
while [ $# -gt 1 ]; do
    ! linked "$1" && [ -f "$1" ] || exit 0
    case "$(stamp "$1")" in "$2") ;; "$2 "*) old=old;; *) exit 0;; esac
    shift 2
done
touch . && echo "${old:-cached}"
"""

# Every file and link of a folder, each as its name and its stamp.
WRITTEN = STAMP + r"""
cd "$1" && [ ! -L "$2" ] && cd "$2" || exit 1
for name in .* *; do
    if [ -L "$name" ]; then printf '%s\0link %s\0' "$name" "$(readlink "./$name")"
    elif [ -f "$name" ]; then printf '%s\0%s\0' "$name" "$(stamp "$name")"
    fi
done
"""

# A folder with a link to a file that stays where it is. Says what lies in it, or nothing where somebody put another thing there.
APART = """
cd "$1" || exit 1
[ -L "$2" ] && exit 0
[ -d "$2" ] || mkdir "$2" || exit 0
[ -e "$2/$3" ] || [ -L "$2/$3" ] || ln -s "$4" "$2/$3" || exit 1
[ "$(readlink "$2/$3")" = "$4" ] && touch "$2" || exit 0
""" + WRITTEN

FORGET = STAMP + r"""
cd "$1" && [ ! -L "$2" ] && [ -d "$2" ] || { echo gone; exit 0; }
folder=$2
cd "$folder" && shift 2 || exit 1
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

JOURNAL = """
cd "$1" || exit 1
[ ! -L .kept ] && { [ ! -e .kept ] || { [ -f .kept ] && [ "$(stat -c %h .kept)" = 1 ]; }; } || { echo link; exit 0; }
"""

# The cable's stdin stays open for the life of the launch. EOF also stops
# the whole group if the computer disappears before it can send a signal.
RUN = r"""
cd "$1" || exit 125
samples=$2
shift 2
touch "${samples%/*}/lock/"* 2>/dev/null
exec 3<&0
zero=0
read -r zero _ </proc/uptime 2>/dev/null
setsid "$@" </dev/null 3<&- &
pid=$!
stop() { kill -9 -"$pid" 2>/dev/null || kill -9 "$pid" 2>/dev/null; }
trap stop HUP INT TERM
(read -r line <&3; stop) >/dev/null 2>&1 &
watch=$!
(
    clocks=
    for group in /sys/devices/system/cpu/cpufreq/policy*; do
        read -r most <"$group/cpuinfo_max_freq" && [ "$most" -ge 1000 ] || continue
        clocks="$clocks $group $most" cores=
        read -r cores <"$group/related_cpus"
        echo "cores $cores"
    done
    sleep .15
    while read -r at _ </proc/uptime; do
        set -- $(grep -E '^(VmHWM|VmRSS|Cpus_allowed_list):' /proc/$pid/status)
        [ "$#" = 8 ] || break
        line="$at $2 $5 $8"
        set -- $clocks
        while [ $# -gt 1 ]; do      # in percent, because the numbers of this shell have 32 bits
            read -r now <"$1/scaling_max_freq" && now=$((100 * now / $2)) || now=-      # a group that is switched off gives nothing
            line="$line $now"
            shift 2
        done
        echo "$line"
        sleep .5
    done
) >"$samples" 2>/dev/null &
reader=$!
wait "$pid" 2>/dev/null
code=$?
kill "$watch" "$reader" 2>/dev/null
stop
printf '\n%s %s %s\n' "${samples##*/}" "$code" "$zero" >&2
cat "$samples" >&2
rm -f "$samples"
"""


def digest(path):
    return file_hash(path).hexdigest()


class Phone:
    platform = "android-arm64"

    def __init__(self, serial=None, adb="adb"):
        self._adb = [str(adb)]
        devices = [line.split()[:2] for line in self._call("devices").splitlines()[1:] if line.strip()]
        found = [row for row in devices if serial is None or row[0] == serial]
        if len(found) != 1:
            why = "several phones. Name one with --on" if found else "no matching phone. Connect it and run adb devices"
            raise RuntimeError(f"phone.py:1: adb devices shows {why}.")
        serial, status = found[0]
        if status != "device":
            raise RuntimeError(f"phone.py:1: adb devices shows {status}. Reconnect, unlock the phone "
                               "and allow this computer, then run adb devices.")
        self._adb += ["-s", serial]
        # adb on Windows writes what the phone says as text: every \n comes with a \r before it.
        self._text = self._call("shell", "sh -c echo", raw=True).endswith(b"\r\n")
        computer = own_name()
        self._owner = f"{int(time.time())}-{os.getpid()}-{time.time_ns()}-{computer}"
        self._cable, self._checked, self._kept, self._there, self._apart, self._spoilt = None, set(), None, set(), {}, set()
        owner = self._script(LOCK, ROOT, self._owner, "")
        if owner.endswith("-" + computer) and not running(int(owner.split("-")[1])):        # killed, so it could not give the phone back
            owner = self._script(LOCK, ROOT, self._owner, owner)
        if owner:
            if owner == "pending":
                raise RuntimeError("phone.py:1: another process is taking the phone. Retry in a moment.")
            since, pid, *_ = owner.split("-")
            raise RuntimeError(f"phone.py:1: computer process {pid} holds the phone since "
                               f"{time.ctime(int(since))}. Wait for it to finish and retry.")

    def _call(self, *args, optional=False, timeout=30, raw=False):
        try:
            result = sp.run(self._adb + list(args), capture_output=True, timeout=timeout)
        except OSError:
            raise RuntimeError("phone.py:1: cannot start adb. Install platform-tools and run adb devices.") from None
        except sp.TimeoutExpired:
            raise CableError(LOST) from None
        if result.returncode:
            if b"No space left" in result.stderr:
                raise RuntimeError("phone.py:1: phone storage full. Run python3 next/phone.py clean")
            if args[0] == "push" or re.search(rb"device.*(found|offline|unauthorized)|closed|disconnect|"
                                               rb"protocol fault|broken pipe|reset by peer", result.stderr, re.I):
                raise CableError(LOST)
            if optional:
                return ""
            raise RuntimeError(f"phone.py:1: adb {args[0]} failed. Check USB access with adb devices.")
        return result.stdout if raw else result.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()

    def _shell(self, *args, **options):
        return self._call("shell", shlex.join(args), **options)

    def _script(self, script, *args, **options):
        return self._shell("sh", "-c", script, "phone", *args, **options)

    def _partials(self):
        for folder in list(self._kept or {}):
            if folder.startswith(".partial-" + self._owner):
                self._forget(folder)

    def release(self):
        def keep_first():
            return suppress(RuntimeError, OSError) if sys.exc_info()[0] else nullcontext()
        try:
            with keep_first():
                self._partials()
        finally:
            with keep_first():
                self._script('cd "$1" && [ ! -L lock ] && rmdir "lock/$2" 2>/dev/null && rmdir lock || :', ROOT, self._owner)

    def _journal(self, script, *args):
        text = self._script(JOURNAL + script, ROOT, *args)
        if text == "link":
            raise RuntimeError(f"phone.py:1: {ROOT}/.kept is a link. Take it away and retry.")
        return text

    def _read(self):
        text = self._journal('ls -A && echo / && { cat .kept 2>/dev/null || :; }')
        names, _, lines = text.partition("\n/")
        self._there, self._kept = set(names.split("\n")), {}
        for line in lines.split("\n"):
            try:
                row = json.loads(line)
                folder, files = row["folder"], row["files"]
                if folder in ("", ".", "..", "lock") or "/" in folder or folder.startswith("-"):
                    continue
                if all(not ({"", ".", ".."} & set(n.split("/"))) and "\0" not in n and
                       (s is None or isinstance(s, list) and len(s) == 2 and type(s[1]) in (str, int) and "\0" not in str(s[1])
                        and (type(s[0]) is int or s[0] == "link"))
                       for n, s in files.items()):
                    self._kept[folder] = files
            except (ValueError, TypeError, KeyError, AttributeError):
                pass            # an empty line, or one that the cable cut off
        if lines.strip() and not self._kept:
            self._kept = None
            raise RuntimeError(f"phone.py:1: {ROOT}/.kept is unrecognized. Move it away and retry.")
        self._kept = {folder: files for folder, files in self._kept.items() if files and folder in self._there}

    def _note(self, folder, files, stage=""):
        # The note goes first. A note of a folder that did not come is dropped by the next start, a folder without a note stays for ever.
        free, move = ('[ ! -e "$4" ] && [ ! -L "$4" ] && ', ' && mv "$3" "$4"') if stage else ("", "")
        self._journal(free + 'printf "\\n%s\\n" "$2" >>.kept' + move, json.dumps(dict(folder=folder, files=files)), stage, folder)
        if files:
            self._kept[folder] = files
        else:
            self._kept.pop(folder, None)
            self._checked.discard(folder)

    def _rows(self, folder):
        """Name and stamp of each file. In a folder for parts the name is enough for the one on its way: this program made the folder,
        and a push gives a file a new number."""
        part = "part" if folder.startswith(".partial-") else ""
        return [x for name, stamp in self._kept[folder].items() for x in (name, "{} {}".format(*stamp) if stamp else part)]

    def _forget(self, folder):
        """Take away what is its own in a folder, and give the bytes."""
        stamps = self._rows(folder)[1::2]
        left, *taken = self._script(FORGET, ROOT, folder, *self._rows(folder), timeout=600).split()
        freed = sum(int(size) for size, _, _ in (stamps[int(at)].partition(" ") for at in taken) if size.isdigit())
        if left == "gone":
            self._there.discard(folder)
        elif left == "0":
            print(f"{ROOT}/{folder} holds nothing but empty folders. Delete them by hand.")
        else:
            print(f"{ROOT}/{folder} keeps files that this program did not put there. "
                  f"Check {left} entries with missing, old or changed stamps and delete unwanted copies by hand.")
            if not folder.startswith(".partial-"):
                return freed    # old stamps can still locate a copy
        self._note(folder, {})
        return freed

    def _name(self, base, file=None):
        """Some programs know the format by its extension, so keep a copy for each name."""
        names = itertools.chain([base], (f"{base}-{n}" for n in itertools.count(2)))
        return next(name for name in names if name not in self._spoilt and
                    (name not in self._there or name in self._kept and file in ("", *self._kept[name])))

    def _memory(self, field):
        match = re.search(field + r":\s+(\d+)", self._shell("cat", "/proc/meminfo"))
        return int(match[1]) // 1024 if match else None

    def facts(self):
        props = dict(re.findall(r"\[(.*?)\]: \[(.*?)\]", self._shell("getprop")))
        # brand/product/device:version/id/incremental:type/keys
        build = re.fullmatch(r"[^:]+:[^/:]+/([^/:]+/[^/:]+):[^:]+", props.get("ro.build.fingerprint", ""))
        if self._cable is None:
            noop = self.start(["true"], {}, ROOT, 10)
            self._cable = (noop.ended - noop.started) * 1000
        return dict(machine=props["ro.product.model"], chip=props.get("ro.soc.model", "").strip() or None,
                    system=system_text("Android", props["ro.build.version.release"], build[1] if build else props["ro.build.id"]),
                    unit=hashlib.sha256(self._adb[-1].encode()).hexdigest()[:10],
                    cores=int(self._shell("nproc")), memory_mb=self._memory("MemTotal"), cable_ms=self._cable)

    def state(self):
        data = dict(warm=None, others=False, free_mb=self._memory("MemAvailable"))
        found = self._shell("sh", "-c", "cd /sys/devices/system/cpu/cpufreq && grep -H . policy*/scaling_max_freq policy*/cpuinfo_max_freq", optional=True)
        data["clock_limit"] = clock_limit(dict(line.split(":", 1) for line in found.split() if ":" in line))
        battery = dict(re.findall(r"^\s*([\w ]+): (\S+)", self._shell("dumpsys", "battery"), re.M))
        if "level" in battery:
            data["battery"] = round(100 * int(battery["level"]) / int(battery.get("scale", 100)))
        power = [v for k, v in battery.items() if k.endswith(" powered")]
        if power:
            data["on_power"] = "true" in power
        if "temperature" in battery:
            data["battery_c"] = int(battery["temperature"]) / 10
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

    def put(self, path, sha=None):
        # The Hugging Face cache keeps a file under its digest, and a link has its name. LiteRT-LM reads the kind of a file from the name.
        named = Path(path).name
        path = Path(path).resolve()
        folder = path.is_dir()
        files = sorted(path.rglob("*")) if folder else [path]
        sums = {(p.relative_to(path).as_posix() if folder else named):
                None if p.is_dir() else digest(p) for p in files}
        mark = hashlib.sha256(repr(sums).encode()).hexdigest() if folder else sums[named]
        if sha and not folder and sha.removeprefix("sha256:").lower() not in (mark, mark[:16]):
            raise RuntimeError("phone.py:1: wrong sha256. Check the file with sha256sum.")
        name = "" if folder else named
        for attempt in range(3):
            try:
                if self._kept is None or attempt:
                    self._read()
                dest = self._name(mark[:16], name)
                while dest in self._kept and not self._cached(dest, name, sums):
                    self._spoilt.add(dest)      # its note stays, for what is still this program's in it
                    dest = self._name(mark[:16], name)
                if dest not in self._kept:
                    self._upload(dest, files, sums)
                self._checked.add(dest)
                return f"{ROOT}/{dest}" if folder else f"{ROOT}/{dest}/{named}"
            except CableError:
                if attempt == 2:
                    raise
                time.sleep(1)

    def apart(self, path, program):
        """The same file in a folder of its own for this program. Some engines write what they prepared beside the file, under a name
        that does not say which release wrote it, and the next release would read it."""
        base, _, name = str(path).removeprefix(ROOT + "/").partition("/")
        if not name:
            return path         # a folder of files
        dest = self._name(str(program).removeprefix(ROOT + "/").partition("/")[0] + "." + base, name)
        link = ["link", f"../{base}/{name}"]
        if dest not in self._kept:
            self._note(dest, {name: link})
        files = self._files(self._script(APART, ROOT, dest, name, link[1], raw=True))
        noted = self._kept[dest]
        # What lay here before this launch, or was changed since the last one, is somebody else's. Nothing is written through a link.
        others = {n: stamp for n, stamp in files.items() if stamp != noted.get(n)}
        if not files or any(stamp[0] == "link" for stamp in others.values()):
            raise ValueError(f"phone.py:1: {ROOT}/{dest} is not what this program put there. Move it away and retry.")       # the other engines go on
        self._there.add(dest)
        self._apart[dest] = others
        return f"{ROOT}/{dest}/{name}"

    def _files(self, listing):
        """{file: its stamp} of what the phone lists of a folder."""
        words = (listing.replace(b"\r\n", b"\n") if self._text else listing).decode("utf-8", "replace").split("\0")
        return {name: [int(a) if a.isdigit() else a, b] for name, (a, _, b) in zip(words[::2], (stamp.partition(" ") for stamp in words[1::2]))}

    def _written(self, folder):
        """Note what a program wrote beside its file, so that it can be taken away too. What lay there before is somebody else's, also
        when it was changed meanwhile, and so is a name that does not begin as the engines name what they prepare."""
        noted = self._kept[folder]
        model = next(name for name, stamp in noted.items() if stamp and stamp[0] == "link")
        files = {name: stamp for name, stamp in self._files(self._script(WRITTEN, ROOT, folder, raw=True)).items()
                 if name not in self._apart[folder] and (stamp == noted[name] if name == model else stamp[0] != "link" and name.startswith(model))}
        if files != noted:
            self._note(folder, files)

    def _cached(self, dest, name, sums):
        status = self._script(CACHED, ROOT, dest, name, *self._rows(dest))
        return status and (status == "cached" and dest in self._checked or self._holds(f"{ROOT}/{dest}", sums))

    def _holds(self, dest, sums):
        """Whether a folder that is there already has these contents. Asked once in a session, it takes the phone seconds."""
        wanted = [(name, sha) for name, sha in sums.items() if sha]
        listing = self._script('cd "$1" && shift && sha256sum "$@"', dest, *("./" + name for name, _ in wanted), optional=True, timeout=1800)
        return [line.lstrip("\\").split()[0] for line in listing.splitlines()] == [sha for _, sha in wanted]

    def _upload(self, dest, files, sums):
        self._partials()
        folder = self._name(".partial-" + self._owner)
        stage, names = ROOT + "/" + folder, [n for n, sha in sums.items() if sha]
        self._shell("mkdir", stage)
        self._note(folder, dict.fromkeys(names))        # the folder is its own from the first moment, so a broken piece can go too
        self._there.add(folder)
        for path, (name, sha) in zip(files, sums.items()):
            target = stage + "/" + name
            if sha is None:
                self._shell("mkdir", "-p", target)
                continue
            space = self._shell("df", "-k", ROOT).split("\n")[-1].split()
            if len(space) < 6 or not space[-3].isdigit():
                raise RuntimeError("phone.py:1: cannot read free space. Check adb shell df -k /data.")
            free = int(space[-3]) * 1024
            need = path.stat().st_size + 2 * GB
            if free < need:
                raise RuntimeError(f"phone.py:1: {free} bytes free, need {need} including 2 GiB. "
                                   "Run python3 next/phone.py clean")
            self._call("push", str(path), target, timeout=3600)
            check = self._shell("sha256sum", target, timeout=1800).lstrip("\\")
            if check.split()[:1] != [sha]:
                self._forget(folder)
                raise RuntimeError("phone.py:1: phone sha256 mismatch. Check with sha256sum and retry.")
            size, _, rest = self._script(STAMP + 'cd "$1" && chmod +x "./$2" && stamp "$2"', stage, name).partition(" ")
            self._note(folder, {**self._kept[folder], name: [int(size), rest]})     # whole, so its stamp says from now on whose it is
        # Moving the directory leaves its members' stamps unchanged. Commit in the same shell in case the reply is lost.
        self._note(dest, self._kept.get(folder, {}), folder)
        self._there = self._there - {folder} | {dest}
        self._note(folder, {})

    def clean(self, keep_gb):
        if not keep_gb >= 0:
            raise RuntimeError("phone.py:1: invalid size. Run python3 next/phone.py clean --keep-gb 20")
        self._read()
        for folder in [f for f in self._kept if f.startswith(".partial-") and not f.startswith(".partial-" + self._owner)]:
            self._forget(folder)        # the program that was copying into it is dead: the lock is ours
        times = self._script("""
cd "$1" && shift || exit 1
for d in "$@"; do [ -d "$d" ] && [ ! -L "$d" ] && echo "$(stat -c %y "$d")/$d"; done
exit 0
""", ROOT, *self._kept).splitlines()
        rows = []
        for when, _, folder in sorted(line.rpartition("/") for line in times):
            rows.append((folder, sum(stamp[0] for stamp in self._kept[folder].values() if stamp and type(stamp[0]) is int)))
        excess = sum(size for _, size in rows) - keep_gb * GB
        for folder, size in rows:
            if excess <= 0 and keep_gb:
                break
            print(f"{ROOT}/{folder}", size, "bytes", flush=True)
            excess -= self._forget(folder)
        if excess > 0:
            print(f"{round(excess)} bytes more than asked are still there.")
        for name in sorted(self._there - self._kept.keys() - {"", ".kept", "lock"}):
            print(f"{ROOT}/{name} has no note, so it stays. Delete it by hand if nobody needs it.")

    def start(self, argv, environment, folder, limit):
        samples = ROOT + "/.peak-" + str(time.time_ns())
        command = ["sh", "-c", RUN, "phone", str(folder), samples, "env"]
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

        def note():
            for beside in sorted(self._apart):
                if any(f"{ROOT}/{beside}/" in str(word) for word in argv):
                    self._written(beside)

        killed = False
        with tempfile.TemporaryFile() as errors, cut_off(note):
            started = time.monotonic()
            with sp.Popen(self._adb + ["shell", shlex.join(command)], stdin=sp.PIPE, stdout=sp.PIPE,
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
                        proc.wait(timeout=3)
                    except sp.TimeoutExpired:
                        proc.kill()
                    reader.join()
            errors.seek(0)
            told = errors.read()
            err, _, footer = (told.replace(b"\r\n", b"\n") if self._text else told).rpartition(b"\n" + samples.rsplit("/", 1)[1].encode() + b" ")
        if proc.returncode == 125:
            raise RuntimeError(f"phone.py:1: cannot enter the program folder. Check adb shell ls {ROOT}.")
        if proc.returncode or not re.fullmatch(rb"\d+ [\d.]+\n(?:cores[ \d]*\n)*(?:[\d.]+ \d+ \d+ [\d,-]+(?: (?:\d+|-))*\n)*", footer):
            raise CableError(LOST)
        note()
        (code, zero), *readings = map(bytes.split, footer.splitlines())
        groups = [set(map(int, words)) for name, *words in readings if name == b"cores"]
        readings = readings[len(groups):]
        peak = max((int(high) / 1024 for _, high, *_ in readings), default=None)
        samples = [(started + (float(at) - float(zero)), int(rss) / 1024) for at, _, rss, *_ in readings]
        # A group of cores that the program could never use slowed nothing down.
        used = set().union(*(cores_of(allowed.decode()) for _, _, _, allowed, *_ in readings))
        limits = [min(shares) for _, _, _, _, *row in readings
                  if (shares := [int(share) / 100 for cores, share in zip(groups, row) if share != b"-" and (not cores or cores & used)])]
        return Done(int(code), bytes(out), err, started, pieces, ended, killed, peak, samples=samples, windows=[], clock_limit=(limits[0], min(limits)) if limits else None)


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
