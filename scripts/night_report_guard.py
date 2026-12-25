#!/usr/bin/env python3
"""night_report_guard: runs scripts/night_report.py and calls a person when it did not start.

  python3 scripts/night_report_guard.py [the options of night_report.py]

What goes wrong inside the morning check it says itself: a line in logs/dashboard-job/morning/FAILED and a call. It cannot
say that it did not load: a file that is not there, a syntax error or a merge's conflict marks in it or in a script it
imports, a start that hangs. Such a morning looked like one on which nobody is needed. This program imports nothing of the
repository; it runs the check, passes its output and its exit code on, and when the check ended with an error and left no
line in FAILED it writes that line and makes the call (ops/local-paths.json "morning_call", the text on its standard
input; while that file cannot be read, as the last whole report found it: morning/local-paths.json). The call is made once in QUIET_DAYS, as the check's own about itself is; the two keep one note of it, "self" in
morning/state.json. morning/broken.json then holds when it was and whether the call stands; the next whole report removes it. With --print-only or --at nobody is called.
When the check is over it starts the plan of the coming nights (scripts/gap_fill.py daily), and waits for nothing of it. Last it renews the comparison tables, where the switch asks for that.
"""
import contextlib
import datetime
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK = os.path.join(ROOT, "scripts", "night_report.py")
LOGS = os.path.join(ROOT, "logs", "dashboard-job")
MORNING = os.path.join(LOGS, "morning")
LIMIT_S = 420           # the check can spend its 300 s and still make its own call before the guard takes over
RENEW_S = 7200
RENEW = """import datetime, sys
sys.path.insert(0, "scripts")
import dashboard_job
dashboard_job.morning_lines(datetime.date.fromisoformat(sys.argv[1]), claimed=True)
"""
CALL_S = 60
OWN_WORDS = re.compile(r"^night_report failed: ", re.MULTILINE)      # the check broke, and called by itself: on a full disk FAILED does not grow
QUIET_DAYS = 7


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def reason(said):
    """The error of a program that did not load, in one line: its last line, and the place in a file it names last. A line that is too
    long, with the names of two deep folders, keeps its end: what is wrong stands there."""
    lines = [ln.strip() for ln in said.splitlines() if ln.strip()]
    place = next((m for m in map(re.compile(r'File "([^"]+)", line (\d+)').match, reversed(lines)) if m), None)
    where = f" ({os.path.relpath(place.group(1), ROOT) if place.group(1).startswith(ROOT + os.sep) else place.group(1)}, line {place.group(2)})" if place else ""
    last = lines[-1] if lines else "it said nothing"
    return (last if len(last) <= 300 else f"{last[:80]} ... {last[-215:]}") + where


def call(why, now):
    """Tells a person, and leaves morning/broken.json: when this was and whether the call stands. -> as tell()."""
    sent = tell(why, now)
    try:
        with open(os.path.join(MORNING, "broken.json"), "w", encoding="utf-8") as fh:
            json.dump({"at": now.isoformat(timespec="seconds"), "sent": bool(sent)}, fh)
    except OSError as e:
        print(f"morning/broken.json was not written: {e}", file=sys.stderr)
    return sent


def tell(why, now):
    """Whether the call was made, or was made in the last QUIET_DAYS."""
    path = os.path.join(MORNING, "state.json")
    state = read_json(path)
    old, stamp = state.get("self"), now.isoformat(timespec="minutes")
    try:
        told = now - datetime.datetime.fromisoformat(old["at"]) < datetime.timedelta(days=QUIET_DAYS)
    except (KeyError, TypeError, ValueError):
        told = False
    if not told:
        last = str(read_json(os.path.join(MORNING, "last.json")).get("at") or "none yet").replace("T", " ")
        text = (f"Bench, {now:%F %H:%M}: a person is needed (1).\n"
                f"1. the morning check did not start, so nobody looked at this night (its last whole report: {last}): {why}\n"
                f"   Type: cd '{ROOT}' && python3 scripts/night_report.py --print-only\n"
                "   Then: it shows the error whole. When a script of the nightly job is broken, tonight's firings do not start either\n")
        # while that file cannot be read: the copy the last whole report kept of it
        keys, kept = (read_json(f) for f in (os.path.join(ROOT, "ops", "local-paths.json"), os.path.join(MORNING, "local-paths.json")))
        command = (keys if isinstance(keys.get("morning_call"), str) else kept).get("morning_call")
        if not isinstance(command, str) or not command:
            print(text, end="")
            return sys.stdout.isatty()
        try:
            p = subprocess.run(["/bin/sh", "-c", os.path.expanduser(command)], input=text, text=True, capture_output=True, timeout=CALL_S)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"the call-out command did not end: {type(e).__name__}", file=sys.stderr)
            return False
        if p.returncode:
            print(f"the call was not made (exit {p.returncode}): {p.stderr.strip()[:200]}", file=sys.stderr)
            return False
        old = {"print": ["broken"], "at": stamp}
    state["self"] = dict(old, seen=stamp)
    try:
        with open(f"{path}.{os.getpid()}.tmp", "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1)
        os.replace(fh.name, path)
    except OSError as e:        # told all the same; the next morning tells it again
        print(f"the note of the call was not written: {e}", file=sys.stderr)
    return True


def send_heartbeat():
    """The check that did not start could not start this either (scripts/heartbeat.py, which loads nothing of the check)."""
    try:
        with open(os.path.join(LOGS, "morning-check.out"), "a", encoding="utf-8") as out:
            subprocess.Popen([sys.executable, os.path.join(ROOT, "scripts", "heartbeat.py"), "--send"], cwd=ROOT,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"the heartbeat was not started ({type(e).__name__})", file=sys.stderr)


def plan_the_nights():
    """The plan of the coming nights is made new once a day (scripts/gap_fill.py daily): after the check, in a process of its own
    that nothing waits for. It does nothing on a machine that makes no gap runs."""
    script = os.path.join(ROOT, "scripts", "gap_fill.py")
    if not os.path.exists(script):
        return
    try:
        with open(os.path.join(LOGS, "morning-check.out"), "a", encoding="utf-8") as out:
            subprocess.Popen([sys.executable, script, "daily"], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"the plan of the coming nights was not started ({type(e).__name__})", file=sys.stderr)


def renew_lines():
    """The comparison tables once a day, where the switch asks for it: after a whole sheet of today, with a limit of their own. One line about it closes the sheet."""
    day = datetime.datetime.now().date()
    note = Path(LOGS, f"lines-{day}.txt")
    if read_json(os.path.join(ROOT, "ops/autopilot/switch.local.json")).get("renew_lines") is not True \
            or not str(read_json(os.path.join(MORNING, "last.json")).get("at")).startswith(str(day)) or note.exists():
        return
    try:
        note.touch()        # this day is taken, even if this process dies
        try:
            with subprocess.Popen([sys.executable, "-c", RENEW, str(day)], cwd=ROOT, start_new_session=True) as child:
                try:
                    status = child.wait(timeout=RENEW_S)
                finally:        # it, or what it started, may still run
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGKILL)
            if status or not size(note):
                note.write_text(f"Line renewal failed. Exit {status} without a complete note.")
        except subprocess.TimeoutExpired:
            note.write_text(f"Line renewal failed. It timed out after {RENEW_S:g} s.")
        with open(os.path.join(MORNING, f"{day}.md"), "a", encoding="utf-8") as out:
            out.write("\n" + note.read_text() + "\n")
    except OSError as e:
        print(f"the renewal of the comparison tables: {e}", file=sys.stderr)


def main(argv):
    failed = os.path.join(MORNING, "FAILED")
    before = size(failed)
    try:
        p = subprocess.run([sys.executable, CHECK, *argv], stderr=subprocess.PIPE, text=True, errors="replace", timeout=LIMIT_S)
        code, said = p.returncode, p.stderr
        sys.stderr.write(said)
    except subprocess.TimeoutExpired as e:
        code, said = 1, f"not over after {e.timeout:g} s"
    if not code or size(failed) != before or OWN_WORDS.search(said) or "--print-only" in argv or "--at" in argv or said.startswith("usage:"):
        return code
    now, why = datetime.datetime.now(), reason(said)
    try:
        os.makedirs(MORNING, exist_ok=True)
        with open(failed, "a", encoding="utf-8") as fh:
            fh.write(f"{now:%F %H:%M}\tdid not start: {why}\n")
    except OSError as e:
        why += f" (and morning/FAILED was not written: {e})"
    try:
        call(why, now)
    finally:
        send_heartbeat()
    return code


if __name__ == "__main__":
    ended = main(sys.argv[1:])
    if not sys.argv[1:]:        # the morning's own start; with options it is somebody's look
        plan_the_nights()
        renew_lines()
    sys.exit(ended)
