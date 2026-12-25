"""The engine builds in a phone's own benchmark folder, and their change after a version pin has moved.

A row without engine-build= runs the LiteRT-LM or llama.cpp files that lie directly in /data/local/tmp/llmbench, one version of each
(android/engine-pins.json, android_pins). The evening step of scripts/dashboard_job.py puts the pinned one there when the phone has
exactly the one that was pinned before it (docs/dashboard-recurring-job-v1.md section 13). Any other files are a person's.

Both builds first lie whole below flat/ on the phone, a folder for each: the new one as run_cell.push_side_build sends it, the old one
copied there. The new files are copied once more, read back, and one command renames them into place: the programs go first and come
last. A cut before that command leaves the old build as it was. A cut inside it leaves no program, so no row runs on a mixture, and the
next look (`place`: "cut") does it again or puts the old build back. The old build's folder stays until a night has passed with the new
one."""
import contextlib
import json
import os
import re
import shlex
import subprocess
import time

ENGINES = {"litert-lm": ("LiteRT-LM", "litert_lm_advanced_main"), "llama.cpp": ("llama.cpp", "llama-cli")}   # its name, the program that is read
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
SINCE = "changed-at"    # in the old build's folder: when the new one took its place (this computer's time, in seconds)


class Refused(Exception):
    """The phone's own build stays as it is; the words say why."""


def failed(e):
    """E, when it is the failure of a step. A signal that ends this whole process is none (dashboard_job.Stopped, a SystemExit with an exit
    code; run_cell's own have words): it goes on up."""
    if isinstance(e, SystemExit) and isinstance(e.code, int):
        raise e
    return e


def home(rc):
    return f"{rc.DEV_DIR}/flat"


def build(rc, engine, label):
    """The run_cell.SideBuild of LABEL in its folder below flat/."""
    return rc.SideBuild(engine, label, f"{home(rc)}/{engine}-{label}",
                        os.path.join(rc.ANDROID_BIN_DIR, ("llama-" if engine == "llama.cpp" else "") + label))


def pinned(rc, engine, label, pins):
    """{file name: sha256} of the pin's entry, all in one folder."""
    return {name.rpartition("/")[2]: sha for name, sha in rc.side_build_pins(build(rc, engine, label), pins).items()}


def spare(rc, engine, pins):
    """The sums of ENGINE's programs in every release of the registry, without the one that tells the builds apart (ENGINES)."""
    return {sha for label in pins[engine] for name, sha in pinned(rc, engine, label, pins).items()
            if not name.endswith(".so") and name != ENGINES[engine][1]}


def lacking(phone, engine, label, pins):
    """The files of LABEL that the phone's own folder does not have, although the build there is read as LABEL; a program that another
    release left there counts as none (llama.cpp's are launchers: the library beside them is the engine)."""
    files, others = pinned(phone.rc, engine, label, pins), spare(phone.rc, engine, pins)
    there = set(phone.shell(f"cd {phone.top} && ls {' '.join(sorted(files))} 2>/dev/null; true").split())
    if ENGINES[engine][1] not in there:     # it was read a moment ago: this is no answer
        return []
    got = phone.sums(phone.top, [n for n in files if not n.endswith(".so")])
    return sorted(n for n, sha in files.items() if n not in there or got.get(n, sha) != sha and got[n] in others)


def pinned_before(git, engine, label, file="android/engine-pins.json"):
    """(the label that was pinned before LABEL, the commit that pinned LABEL) in this checkout's own line of history; `git`: arguments ->
    (exit code, output). Refused when the files here are not that history's, or LABEL is not on the public main."""
    if git("diff", "--quiet", "HEAD", "--", file)[0] != 0:
        raise Refused(f"{file} has changes that are not committed")
    code, out = git("log", "--first-parent", "--format=%H", "--", file)
    newest = None
    for sha in out.split() if code == 0 else ():
        code, text = git("show", f"{sha}:{file}")
        was = json.loads(text)["android_pins"].get(engine) if code == 0 else None
        if was != label:
            break
        newest = sha
    else:
        was = None
    if not newest or not was:
        raise Refused(f"what was pinned before {label} is not in the history of {file}")
    if git("merge-base", "--is-ancestor", newest, "refs/remotes/origin/main")[0] != 0:
        raise Refused(f"the pin {label} is not on origin/main")
    return was, newest


class Phone:
    """The files of one phone's own folder and of flat/ below it, over run_cell.adb; the caller has the phone."""

    def __init__(self, rc, serial):
        self.rc, self.serial, self.top = rc, serial, rc.DEV_DIR

    def shell(self, command, timeout=300):
        return self.rc.adb(["shell", command], self.serial, timeout=timeout, retries=1)

    def back(self):
        """After an error: a phone whose cable was out for a moment is there again, or two minutes have passed."""
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            self.rc.adb(["wait-for-device"], self.serial, timeout=120, retries=1)

    def names(self, folder, pattern=""):
        out = self.shell(f"ls {folder}/{pattern} 2>/dev/null; true").split()
        return sorted(n for n in (line.rpartition("/")[2] for line in out) if NAME.fullmatch(n) and n != SINCE)

    def sums(self, folder, names):
        """{name: sha256} of the files of NAMES that are there."""
        if not names:
            return {}
        out = self.shell(f"cd {folder} 2>/dev/null && sha256sum {' '.join(map(shlex.quote, sorted(names)))} 2>/dev/null; true", 900)
        pairs = [line.split() for line in out.splitlines()]
        return {p[1]: p[0] for p in pairs if len(p) == 2 and re.fullmatch("[0-9a-f]{64}", p[0])}

    def flat(self, folder):
        """{name: its path below FOLDER} of a build's files, whatever its layout (llama.cpp: bin/ and lib/)."""
        out = self.shell(f"cd {folder} 2>/dev/null && find . -type f; true").split()
        return {p.rpartition("/")[2]: p.removeprefix("./") for p in out if p.rpartition("/")[2] != SINCE}

    def whole(self, folder, files):
        """FOLDER has every file of FILES ({name: sha256})."""
        paths = self.flat(folder)
        if not files.keys() <= paths.keys():
            return False
        got = self.sums(folder, [paths[n] for n in files])
        return all(got.get(paths[n]) == sha for n, sha in files.items())


def place(phone, old, new, kept, others=()):
    """What lies in the phone's own folder: "new" or "old" (every file of that pin), "cut" (each file is one of theirs or is missing, and
    the old build is whole in its folder KEPT), "part" (files of the new one alone, some missing or a program of another release: OTHERS,
    from `spare`), else "other"."""
    got = phone.sums(phone.top, {*old, *new})
    for word, files in (("new", new), ("old", old)):
        if all(got.get(n) == sha for n, sha in files.items()):
            return word
    if all(sha in (old.get(n), new.get(n)) for n, sha in got.items()) and phone.whole(kept, old):
        return "cut"
    mine = [n for n, sha in got.items() if new.get(n) == sha]
    return "part" if mine and all(n in mine or sha in others for n, sha in got.items()) else "other"


def keep_old(phone, engine, old, new_names, kept):
    """The old build into its folder KEPT, copied on the phone and read back. For llama.cpp that is every libggml-*.so too: its programs
    load them by that pattern, so none of an older release may stay beside the new ones."""
    names = {*phone.sums(phone.top, {*old, *new_names})}
    if engine == "llama.cpp":
        names |= {*phone.names(phone.top, "libggml-*.so")}
    part = kept + ".part"
    phone.shell(f"rm -rf {part} {kept} && mkdir -p {part} && cd {phone.top} && cp -p {' '.join(sorted(names))} {part}/")
    here, there = phone.sums(phone.top, names), phone.sums(part, names)
    if here != there or here.keys() != names or any(there.get(n) != sha for n, sha in old.items()):
        raise RuntimeError("the copy of the old build is not whole")
    phone.shell(f"mv {part} {kept}")


def put_in(phone, source, gone, tools):
    """The build in folder SOURCE into the phone's own folder, in one command; the files of GONE that it does not have leave it."""
    paths, ready = phone.flat(source), f"{home(phone.rc)}/ready"
    names = sorted(paths)
    if not set(tools) & set(names):
        raise RuntimeError(f"{source} has no program")
    phone.shell(f"rm -rf {ready} && mkdir -p {ready} && cd {source} && cp {' '.join(sorted(paths.values()))} {ready}/ && cd {ready} && "
                f"chmod 755 {' '.join(n for n in names if not n.endswith('.so'))}")
    from_, to = phone.sums(source, paths.values()), phone.sums(ready, names)
    if {n: from_.get(p) for n, p in paths.items()} != to:
        raise RuntimeError("the copy of the new files is not whole")
    libs, programs = [n for n in names if n.endswith(".so")], [n for n in names if not n.endswith(".so")]
    old_programs = [n for n in sorted(gone) if not n.endswith(".so")]
    left = [n for n in sorted(gone) if n.endswith(".so") and n not in names]
    steps = [f"cd {ready}", f"rm -f {' '.join(f'{phone.top}/{n}' for n in sorted({*old_programs, *programs}))}"]
    steps += [f"rm -f {' '.join(f'{phone.top}/{n}' for n in left)}"] if left else []
    steps += [f"mv -f {' '.join(libs)} {phone.top}/"] if libs else []
    phone.shell(" && ".join([*steps, f"mv -f {' '.join(programs)} {phone.top}/"]))
    phone.shell(f"rm -rf {ready}")


def change(phone, engine, old_label, label, pins, send, reset, room, say=print):
    """The phone's own build of ENGINE from OLD_LABEL to LABEL, or LABEL made whole where files of it are missing (`lacking`), tried
    twice; the caller has the phone. `send`(build): it lies whole in its folder below flat/ then, or raises. `reset`(label): the engine
    caches and their markers go. `room`(): raises Refused without space.
    Refused when the files there are neither the one nor the other; RuntimeError when both tries failed, with the old build back in
    place when that worked. A signal to this process ends it at once (`failed`): the next evening finds what it left."""
    rc = phone.rc
    old, new = pinned(rc, engine, old_label, pins), pinned(rc, engine, label, pins)
    if not old or not new:
        raise Refused(f"android/engine-pins.json has no entry for {label if old else old_label}")
    tools = [n for n in new if not n.endswith(".so")]
    others, part = spare(rc, engine, pins), False
    kept, fresh, why, state, begun = build(rc, engine, old_label).path, build(rc, engine, label), "", "other", False
    for _ in (1, 2):
        try:
            state = place(phone, old, new, kept, others)
            if not begun:
                part = state == "part"
            elif state in ("part", "other"):    # what lies there now is this change's own work
                state = "cut"
            if state == "other":
                raise Refused(f"the files there are not those of {old_label}, which was pinned before")
            if state != "new":
                if not phone.whole(fresh.path, new):
                    room()
                    phone.shell(f"rm -rf {fresh.path}")
                    send(fresh)
                if state == "old":
                    room()
                    keep_old(phone, engine, old, [*phone.flat(fresh.path)], kept)
                    reset(old_label)        # before the change: a cut leaves the old build without caches, never the new one with old ones
                begun = True
                put_in(phone, fresh.path, phone.flat(kept), tools)
                state = place(phone, old, new, kept)
            if state != "new":
                raise RuntimeError("the files in place are not the pin's after the change")
            phone.shell(f"rm -rf {fresh.path}; [ ! -d {kept} ] || echo {time.time():.0f} > {kept}/{SINCE}")
            return
        except Refused as e:
            if state != "cut":
                raise
            why = str(e)
            break
        except (RuntimeError, OSError, subprocess.SubprocessError, SystemExit) as e:
            why = " ".join(f"{type(failed(e)).__name__}: {e}".split())[:300]
            say(f"{ENGINES[engine][0]} {label} did not get into its place: {why}")
            phone.back()
    if part:        # there is no other build that could come back
        raise RuntimeError(f"{why}; {label} is still not whole")
    try:
        if place(phone, old, new, kept) != "old":
            put_in(phone, kept, {*new, *phone.flat(fresh.path)}, tools)
        back = f"{old_label} is in place again" if place(phone, old, new, kept) == "old" else "no whole build is in place"
    except (RuntimeError, OSError, subprocess.SubprocessError, SystemExit) as e:
        back = f"what is in place now is not known ({type(failed(e)).__name__})"
    raise RuntimeError(f"{why}; {back}")


def tidy(phone, engine, label, passed):
    """The folders of ENGINE below flat/ that nothing needs while LABEL is in place go -> their names: what a cut left, and an older build
    when `passed`(the time LABEL took its place) says that a night with it has passed. One without that time (a person put LABEL there)
    gets it now."""
    out = []
    for name in phone.names(home(phone.rc)):
        if not name.startswith(engine + "-"):
            continue
        at = f"{home(phone.rc)}/{name}"
        needless = name == f"{engine}-{label}" or name.endswith(".part")
        since = "" if needless else phone.shell(f"cat {at}/{SINCE} 2>/dev/null; true").strip()
        if needless or since.isdigit() and passed(int(since)):
            phone.shell(f"rm -rf {at}")
            out.append(name)
        elif not since.isdigit():
            phone.shell(f"echo {time.time():.0f} > {at}/{SINCE}")
    return out
