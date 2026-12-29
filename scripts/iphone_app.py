#!/usr/bin/env python3
"""Which of the bench's apps is on the iPhone, put another one there, and bring the week's app back.

The bench has one app identifier on the phone, so an app with another engine version takes the place of the week's app: an
install over it keeps the models and the records. This script is the one place that does so, and it never leaves the other
app there unseen: before the first install it writes a note (<apps>/<phone>.open), and the note goes only after the phone has
said that the week's app is back. Whoever takes the phone and finds the note brings the week's app back first (`settle`), or
does not start.

  iphone_app.py state   --device UDID                    # what is on the phone, what the week's app is, an open note
  iphone_app.py weekly  --device UDID --number N         # the week's app is this one of scripts/build_ios_apps.py
  iphone_app.py weekly  --device UDID --app PATH.app     # it is an app without a number, and it is on the phone now
                        [--tell FILE]                    # what every later install of it printed goes into FILE (below)
  iphone_app.py put NUMBER                               # install this app over the one that is there
  iphone_app.py tidy                                     # delete the LiteRT-LM caches of other apps than the week's
  iphone_app.py back                                     # the week's app again; every command knows the UDID of --phone itself

An app with a number is told by it: the phone reports CFBundleVersion. All apps without one say 1; one of them is told by
its place on the phone, which changes with every install, and so only until somebody else installs an app. Another program may
know the week's app by that place too: --tell names the file in which it looks for the output of the last install. The file is
written by the way back alone, after the phone has said that the week's app is there, and never for another app.

Exit 0: the phone says so; 1: it does not; 75: the phone cannot be asked now.
"""
import argparse
import contextlib
from contextvars import ContextVar
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from bench_common import atomic_write
import build_ios_apps
import device_ids
import mac_build
import iphone_store
from phone_host_gate import RELEASE_BY, host_stage

ROOT = Path(__file__).resolve().parents[1]
APP = "com.example.CoreMLLLMChat"
WAITS = 75
INSTALL_S = 300       # one install; 4 and 5 s on 2026-12-23 (168 MB over USB)
ASK_S = 60
SWAP_WAIT_S = 300     # a swap waits at most so long for a gap in a measurement of this computer; the way back never does
AGAIN_S = 3
TRIES = 3             # of the way back, with PAUSE_S between them
PAUSE_S = 20
FIRST = ("--yardstick-autorun", "--runtime", "mlx-swift", "--model-id", "mlx-community/Qwen3-0.6B-4bit", "--task", "short-chat",
         "--runs", "1")   # iOS can end the first launch after an install: one that counts for nothing goes before the others
FIRST_S = 120


class Phone(Exception):
    """The phone did not answer, or not with what was asked for."""


# The time at which the phone goes back. A sitting sets it once for every call to the phone, those of the way back too.
deadline = ContextVar("iphone_deadline", default=None)


@contextlib.contextmanager
def by(end):
    outer = deadline.get()
    token = deadline.set(end if outer is None else min(outer, end))
    try:
        yield
    finally:
        deadline.reset(token)


def seconds(limit=float("inf")):
    """What is left of LIMIT seconds before the phone goes back; Phone when nothing is."""
    end = deadline.get()
    if end is None:
        return limit
    left = end - time.time()
    if left <= 0:
        raise Phone("the time of the phone is over")
    return min(limit, left)


def log(text):
    print(f"iphone_app: {text}", file=sys.stderr, flush=True)


def devicectl(*args, timeout=ASK_S):
    """(exit code, what it said) of one call; 124 when it did not end in time."""
    try:
        ran = subprocess.run(["xcrun", "devicectl", "device", *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, text=True, errors="replace", timeout=timeout)
        return ran.returncode, ran.stdout
    except subprocess.TimeoutExpired:
        return 124, f"no answer in {timeout} s"
    except OSError as exc:
        return 127, str(exc)


def last_words(text):
    return " ".join(text.split())[-200:] or "it said nothing"


def installed(device, app=APP):
    """{"number", "place"} of the bench app on the phone. Phone when it cannot be asked or has none."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "apps.json"
        for again in (True, False):         # the first call after a while can fail and the next one pass
            code, said = devicectl("info", "apps", "--device", device, "--bundle-id", app, "--json-output", out, timeout=seconds(ASK_S))
            if not code or not again:
                break
            time.sleep(seconds(AGAIN_S))
        if code:
            raise Phone(f"the phone does not say which app it has: {last_words(said)}")
        try:
            its = [a for a in json.loads(out.read_text(encoding="utf-8"))["result"]["apps"] if a["bundleIdentifier"] == app]
            place = re.search(r"/Application/([0-9A-Fa-f-]{36})/", its[0]["url"])[1] if its else None
            return {"number": str(its[0]["bundleVersion"]), "place": place} if its else {"number": None, "place": None}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Phone(f"the phone's list of apps has another form ({type(exc).__name__})") from exc


# ---------------------------------------------------------------- the week's app and the open note

class Shelf:
    """What this computer knows about the app of one phone: <apps>/<phone>.json (the week's app) and <apps>/<phone>.open."""

    def __init__(self, name="iphone18pro", root=ROOT):
        folder = build_ios_apps.apps_folder(root)
        self.root, self.path, self.note = root, folder / f"{name}.json", folder / f"{name}.open"

    @staticmethod
    def read(path):
        try:
            said = json.loads(path.read_text(encoding="utf-8"))
            return said if isinstance(said, dict) else {}
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return {}    # it is there and says nothing: never the same as no file

    @staticmethod
    def write(path, said):
        path.parent.mkdir(parents=True, exist_ok=True)
        with atomic_write(path, "w") as stream:
            json.dump(said, stream, indent=1)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())

    def weekly(self):
        return self.read(self.path)

    def open(self):
        return self.read(self.note)

    def folder(self, its):
        """The .app of the week's app or of a numbered one, whole as it was built. Phone when it is not."""
        try:
            if its.get("app"):
                path = Path(its["app"])
                if mac_build.sha256(path / "BenchmarkApp") != its["program_sha256"]:
                    raise Phone(f"{path} is not the week's app any more: its program changed")
                return path
            folder, _ = build_ios_apps.app_of(its["number"], self.root)
        except (OSError, KeyError, ValueError, TypeError, build_ios_apps.Stop) as exc:
            raise Phone(f"the app to install is not here: {exc}") from exc
        broken = build_ios_apps.damaged(folder)
        if broken:
            raise Phone(f"the app {its['number']} is not as it was built: {broken}")
        return folder / build_ios_apps.PRODUCT


def is_it(its, there):
    """Whether what the phone says (`there`) is the week's app `its`. An app without a number is told by its place."""
    if its.get("app"):
        return there["number"] == "1" and bool(its.get("place")) and there["place"] == its["place"]
    return there["number"] == its.get("number")


def name_weekly(shelf, device, number=None, app=None, app_id=APP, tell=None):
    """The week's app from now on: one with a number has to be on the phone, or it is put there by `back`; one without a
    number has to be on the phone now, by the word of whoever calls this."""
    if number:
        _, said = build_ios_apps.app_of(number, shelf.root)
        its = {"number": number, "engines": said["engines"], "litert_caches": said["litert_caches"]}
    else:
        path = Path(app).expanduser().resolve()
        there = installed(device, app_id)
        if there["number"] != "1":
            raise Phone(f"the app on the phone has the number {there['number']}: it is not one without a number")
        its = {"app": str(path), "program_sha256": mac_build.sha256(path / "BenchmarkApp"), "place": there["place"], "litert_caches": ""}
    its["since"] = datetime.datetime.now().isoformat(timespec="seconds")
    if tell:
        its["tell"] = str(Path(tell).expanduser().absolute())
    shelf.write(shelf.path, its)
    if shelf.open() is not None and is_it(its, installed(device, app_id)):
        shelf.note.unlink(missing_ok=True)                     # it is on the phone: nothing is left to bring back
    return its


# ---------------------------------------------------------------- installs

def app_size(path):
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def install(device, path, app_id=APP, wait_s=0):
    """One install, marked like every large copy to a phone (host_stage). It waits at most `wait_s` for a measurement of this
    computer to end, and then goes on. (what the phone has afterwards, what the install printed)."""
    with host_stage("app install", app_size(path), env={**os.environ, RELEASE_BY: str(time.time() + seconds(wait_s))}):
        code, said = devicectl("install", "app", "--device", device, path, timeout=seconds(INSTALL_S))
    there = installed(device, app_id)
    if code:
        log(f"the install ended with {code}: {last_words(said)}")
    return there, said


def tell(weekly, there):
    """The output of the last install of the week's app into the file that `weekly --tell` named. '' or why it is not there."""
    path, said = weekly.get("tell"), weekly.get("said")
    if not path or not said:
        return ""               # nobody asked, or this computer has not installed it since it was named: the file of then holds
    if not there["place"] or there["place"] not in said:
        return f"{path} is not written: the last install did not print the place the phone reports, {there['place']}"
    path = Path(path)
    try:
        if not path.is_file() or path.read_bytes() != said.encode():
            path.parent.mkdir(parents=True, exist_ok=True)
            with atomic_write(path, "w") as stream:
                stream.write(said)
    except OSError as exc:
        return f"{path} is not written: {exc.strerror}"
    return ""


def launch(device, app_id=APP, args=FIRST, timeout=FIRST_S):
    """One launch that counts for nothing: iOS can end the first one after an install, and an engine builds its caches in the
    first one with a model. Whether it ran."""
    code, said = devicectl("process", "launch", "--console", "--terminate-existing", "--device", device, app_id, "--", *args, timeout=seconds(timeout))
    ran = "YARDSTICK_RUN_OK" in said
    log(f"a launch that counts for nothing ({args[2]} {args[4]}): {'ran' if ran else f'did not run (exit {code})'}")
    return ran


def put(shelf, device, number, app_id=APP, why=""):
    """The app `number` over the one that is there. The note is written first; what is on the phone when this returns is
    `number`, or it raises Phone and the note stays."""
    weekly = shelf.weekly()
    if not weekly:
        raise Phone("nobody has named the week's app (iphone_app.py weekly): there would be no way back")
    path = shelf.folder({"number": number})
    shelf.folder(weekly)                                       # the way back is there before the way out is taken
    there = installed(device, app_id)
    note = shelf.open()
    if there["number"] == number:
        return there
    if note is None:
        if not is_it(weekly, there):
            raise Phone(f"the phone has the app {there['number']} at {there['place']}, which is not the week's app: "
                        "somebody else installed it, nothing is changed")
        shelf.write(shelf.note, {"began": datetime.datetime.now().isoformat(timespec="seconds"), "pid": os.getpid(),
                                 "device": device, "number": number, "why": why})
    there, _ = install(device, path, app_id, SWAP_WAIT_S)
    if there["number"] != number:
        raise Phone(f"after the install the phone has the app {there['number']}, not {number}")
    launch(device, app_id)
    return there


def back(shelf, device, app_id=APP, tries=TRIES, sleep=time.sleep):
    """The week's app again, the one that is the week's app now, whatever it was at the way out. The note goes when the phone has
    said that it is there; else Phone, and the note stays. "untold" in what comes back: the file of --tell is not written, why."""
    weekly, why = shelf.weekly(), "nobody has named the week's app"
    for n in range(tries if weekly else 0):
        if n:
            sleep(seconds(PAUSE_S))
        seconds()
        try:
            path = shelf.folder(weekly)
            before = installed(device, app_id)
            if is_it(weekly, before):
                there = before
            else:
                there, said = install(device, path, app_id)
                if weekly.get("app") and there["number"] == "1" and there["place"] not in (None, before["place"]):
                    weekly = {**weekly, "place": there["place"]}      # a new place: this install, no other
                if is_it(weekly, there):
                    weekly = {**weekly, "said": said}
                    shelf.write(shelf.path, weekly)                   # with it a later call can still write the file of --tell
            if is_it(weekly, there):
                untold = tell(weekly, there)
                if untold:
                    log(untold)
                    there = {**there, "untold": untold}
                if there["place"] != before["place"]:
                    launch(device, app_id)
                shelf.note.unlink(missing_ok=True)
                return there
            why = f"after the install the phone has the app {there['number']}"
        except Phone as exc:
            why = str(exc)
        log(f"the week's app is not back (try {n + 1} of {tries}): {why}")
    raise Phone(f"the week's app is not back: {why}")


def settle(shelf, device, app_id=APP, **more):
    """Before any run on the phone: '' when it has the week's app, or what a person reads. An open note is worked off
    first. Without a week's app on the shelf nothing is asked and nothing is said: then nobody here changes apps."""
    note, weekly = shelf.open(), shelf.weekly()
    if note is None and weekly is None:
        return ""
    try:
        if note is not None:
            log(f"an app was put on the phone at {note.get('began', '?')} and the way back is not noted: the week's app goes back first")
            back(shelf, device, app_id, **more)
            return ""
        there = installed(device, app_id)
        if is_it(weekly, there):
            return ""
        if weekly.get("app") and there["number"] == "1":
            # without a number nobody can say whose app this is: only that it was not installed from here
            log(f"the app on the phone was installed by somebody else since {weekly.get('since', '?')}: no other version runs beside the "
                "week's until iphone_app.py weekly names it again")
            return ""
        log(f"the phone has the app {there['number']}, the week's app is {weekly.get('number') or 'the one without a number'}: it goes back first")
        shelf.write(shelf.note, {"began": datetime.datetime.now().isoformat(timespec="seconds"), "pid": os.getpid(), "device": device,
                                 "number": there["number"], "why": "found on the phone"})
        back(shelf, device, app_id, **more)
        return ""
    except Phone as exc:
        return str(exc)


CACHES = re.compile(r"tmp/(?:(litert-[^/]+)/.+|[^/]+(?:_mldrift_(?:program|weight)_cache\.bin|\.xnnpack_cache))")


def old_caches(files, weekly):
    """[Drop]: what LiteRT-LM of another app than the week's cached on the phone. An app with a number keeps its caches in a
    folder of its own (litert_caches), one without a number has them in tmp/ itself. No engine deletes those of another."""
    keep, out = weekly.get("litert_caches", ""), {}
    for path, size in files.items():
        found = CACHES.fullmatch(path)
        if found and (found[1] or "") != keep:
            entry = f"tmp/{found[1]}" if found[1] else path
            out[entry] = out.get(entry, 0) + size
    return [iphone_store.Drop(path, size) for path, size in sorted(out.items())]


def drop_old_caches(shelf, device, app_id=APP):
    """Delete them, when the week's app is on the phone. A cache costs time at the next launch and never a number."""
    weekly, dev = shelf.weekly(), {"udid": device, "app": app_id}
    if not weekly or shelf.open() is not None:
        return
    try:
        drops = old_caches(iphone_store.read_files(dev, deadline.get()), weekly)
    except iphone_store.Unread as exc:
        log(f"the caches of other LiteRT-LM versions were not looked for: {exc}")
        return
    for drop in drops:
        try:
            left = seconds(iphone_store.REMOVE_S)
        except Phone:
            break
        wrong = iphone_store.remove(dev, drop, timeout=left)
        log(f"{drop.path} ({drop.size / 1e9:.2f} GB, another app's cache): {wrong or 'deleted'}")


@contextlib.contextmanager
def away(shelf, device, app_id=APP, before=lambda: None, **more):
    """Everything between the way out and the way back: whatever ends it, the week's app goes back. `before` is called first.
    What it yields holds afterwards what back() said."""
    said = {}
    try:
        yield said
    finally:
        before()
        if shelf.open() is not None:
            said.update(back(shelf, device, app_id, **more))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("state", "weekly", "put", "back", "settle", "tidy"))
    parser.add_argument("wanted", nargs="?", metavar="NUMBER")
    parser.add_argument("--device", help="its UDID; without it the one this computer has for --phone (scripts/device_ids.py)")
    parser.add_argument("--phone", default="iphone18pro", help="the phone's key in ops/dashboard-v1/schedule.json")
    parser.add_argument("--app-id", default=APP)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--tell", metavar="FILE")
    parser.add_argument("--deadline", type=float, default=float("inf"), help="settle: when the phone goes back (epoch seconds)")
    parser.add_argument("--number")
    parser.add_argument("--app")
    args = parser.parse_args(argv)
    args.device = args.device or (device_ids.load().get(args.phone) or {}).get("udid")
    if not args.device:
        parser.error(f"no --device, and no udid of {args.phone} in {device_ids.path()}")
    shelf = Shelf(args.phone, args.root.resolve())
    try:
        if args.command == "weekly":
            if bool(args.number) == bool(args.app):
                parser.error("weekly takes --number or --app")
            print(json.dumps(name_weekly(shelf, args.device, args.number, args.app, args.app_id, args.tell)))
        elif args.command == "put":
            if not args.wanted:
                parser.error("put takes the app's number")
            print(json.dumps(put(shelf, args.device, args.wanted, args.app_id, "by hand")))
        elif args.command == "back":
            there = back(shelf, args.device, args.app_id)
            print(json.dumps(there))
            return 1 if there.get("untold") else 0
        elif args.command == "tidy":
            drop_old_caches(shelf, args.device, args.app_id)
        elif args.command == "settle":
            with by(args.deadline):
                why = settle(shelf, args.device, args.app_id)
            if why:
                raise Phone(why)
        else:
            there, weekly = installed(args.device, args.app_id), shelf.weekly()
            print(json.dumps({"phone": there, "weekly": weekly, "open": shelf.open(), "is_weekly": bool(weekly) and is_it(weekly, there)}))
    except (Phone, build_ios_apps.Stop) as exc:
        log(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
