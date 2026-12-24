#!/usr/bin/env python3
"""heartbeat: one small file, readable from outside, that shows this computer's nights and their morning check are alive.

  python3 scripts/heartbeat.py --show     what the local report says, and how the last sends ended; sends nothing
  python3 scripts/heartbeat.py --send     send it (scripts/night_report.py starts this when it ends)

The file is heartbeat.json, on a branch of its own (docs/morning-check-v1.md, "Seen from outside"): when the morning check
last ran to its end, how its call to a person stands (Y, N, W or -), when a firing of the night last began. Times only move
forward: after a check that broke, the old time goes out again.

It stands in nobody's way. It is a process of its own that nothing waits for; it makes its commit without the checkout's files,
index or branch, never touches main and takes no lock. While a timing run uses this computer it looks for a free moment, for
three hours; after that it sends all the same, which takes some seconds, and says so with the time. It has always ended soon
after. Refused, away or broken, it leaves a line in logs/dashboard-job/heartbeat.log. It loads nothing of the weekly job, so it
still speaks when that does not load.

A weekly finding stays in the local outbox until a push carries it. An untold call goes first. A later weekly finding covers
an older one, and the send says which it covered.

After it, in a commit and a push of their own, go the new lines of the two files beside it (scripts/run_lines.py: one line per
night and kind of machine). Whatever happens to them, the heartbeat is out already.

Off without the key heartbeat_branch (the branch's name) in ops/local-paths.json, and while the checkout pushes nothing
(switch push_bench). The key stands in the one checkout whose timer makes the morning check. It never makes the branch and
never writes to one that holds anything else.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import switches  # noqa: E402

LOGS = "logs/dashboard-job"
LAST, BROKEN = "morning/last.json", "morning/broken.json"      # the last whole report; a later check that broke
NIGHT_FILE = "night-began"      # dashboard_job.night_began
FILE = "heartbeat.json"
FORM = 1
CHECK, CALL, NIGHT = "check_ended", "call_sent", "night_started"
NEVER = "-"                     # a time that never was; for the call: nothing to send
CALLS = ("Y", "N", "W", NEVER)
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d")
SUBJECT, SUBJECT_LINES = "Heartbeat", "Runs"
LINES = ("runs-nights.tsv", "runs-cloud-week.tsv")      # run_lines.FILES
CLOCK = datetime.timedelta(minutes=5)       # a time further ahead than this comes from a wrong clock
TIMING_S = 3 * 3600             # the longest look for a moment without a timing run
POLL_S = 1.0                    # between two looks at the timing run's file
AWAY_TRIES, AWAY_S = 3, 300     # the remote does not answer: this often, this far apart
LIMIT_S = TIMING_S + 25 * 60    # the process ends by then, whatever it is doing
LINES_S = 600                   # the lines of the nights are made in this time, or the next morning


class Away(Exception):
    """The remote did not answer."""


class Over(Exception):
    """The process has had its time."""


def text_of(values):
    """The file. A time or a letter always stands alone on its line, so the lines with words in them never change."""
    return (f'{{\n"form":\n{FORM},\n"{CHECK}":\n"{values[CHECK]}",\n"{CALL}":\n"{values[CALL]}",\n'
            f'"{NIGHT}":\n"{values[NIGHT]}"\n}}\n')


def moment(text):
    """The time a field holds, or None."""
    try:
        return datetime.datetime.fromisoformat(text) if TIME.fullmatch(text) else None
    except (TypeError, ValueError):
        return None


def values_of(text):
    """The fields of a file of exactly this form, else {}."""
    try:
        got = json.loads(text)
    except (TypeError, ValueError):
        return {}
    good = (isinstance(got, dict) and set(got) == {"form", CHECK, CALL, NIGHT} and got["form"] == FORM
            and got[CALL] in CALLS and all(got[k] == NEVER or moment(got[k]) for k in (CHECK, NIGHT)))
    return got if good else {}


def read(*path):
    try:
        with open(os.path.join(ROOT, *path), encoding="utf-8") as fh:
            return fh.read().strip()
    except (OSError, ValueError):
        return ""


def read_json(*path):
    try:
        got = json.loads(read(*path))
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def one_line(text, n=300):
    """The beginning, where a hook that refuses a push says why."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def letter(last, broken):
    """N: a call that was needed did not go out, or nobody knows that it did. W: told, and the same finding has stood too long.
    Y: told. "-": nothing new to tell."""
    sent = last.get("sent", False if last.get("called") else None)
    if sent is False or broken.get("sent", True) is False:
        return "N"
    return "W" if last.get("standing") else "Y" if sent else NEVER


def on_disk():
    """What this computer's own records say."""
    last = read_json(LOGS, LAST)
    try:
        ended = datetime.datetime.fromisoformat(last["at"]) + datetime.timedelta(seconds=last.get("seconds") or 0)
        ended = ended.astimezone().isoformat(timespec="seconds")
    except (KeyError, TypeError, ValueError):
        ended = NEVER
    return {CHECK: ended, CALL: letter(last, read_json(LOGS, BROKEN)), NIGHT: read(LOGS, NIGHT_FILE) or NEVER}


def newest(mine, there, now):
    """Each time as the later of the two; one that lies ahead of the clock counts for nothing. The call goes with its check."""
    def later(key):
        a, b = (t if t and t <= now + CLOCK else None for t in (moment(v.get(key)) for v in (mine, there)))
        source = there if b and (not a or b > a) else mine
        return source, source[key] if a or b else NEVER
    source, check = later(CHECK)
    return {CHECK: check, CALL: source.get(CALL, NEVER), NIGHT: later(NIGHT)[1]}


def git(*args, stdin=None, timeout=120):
    """(rc, output) of a git command in the checkout, never asking for a password, never tidying up on the way."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")}
    try:
        p = subprocess.run(["git", "-C", ROOT, "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args], input=stdin, text=True,
                           capture_output=True, timeout=timeout, env=dict(env, GIT_TERMINAL_PROMPT="0"), errors="replace")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, type(e).__name__
    return p.returncode, p.stdout if p.returncode == 0 else p.stdout + p.stderr


def tip_of(ref):
    """The commit a branch of origin is at, None when there is no such branch."""
    rc, out = git("ls-remote", "origin", ref)
    if rc:
        raise Away(one_line(out))
    return next((ln.split("\t")[0] for ln in out.splitlines() if ln.endswith("\t" + ref)), None)


def commit_on(tip, files, subject):
    """A commit on `tip` with these files ({name: text}) in place of its own of that name -> (sha, None) or (None, why). No index,
    no file of the checkout."""
    rc, out = git("ls-tree", tip)
    tree = {ln.split("\t")[1]: ln for ln in out.splitlines()} if rc == 0 else {}
    for name, text in files.items():
        if rc == 0:
            rc, out = git("hash-object", "-w", "--stdin", stdin=text)
            tree[name] = f"100644 blob {out.strip()}\t{name}"
    if rc == 0:
        rc, out = git("mktree", stdin="".join(f"{ln}\n" for ln in tree.values()))
    if rc == 0:
        rc, out = git("commit-tree", out.strip(), "-p", tip, "-m", subject)
    return (out.strip(), None) if rc == 0 else (None, one_line(out))


def bring(branch, change, subject, before_push=lambda _: None):
    """Put on the branch what change(read, tip) makes of its files -> what came of it, in words. Away when origin is silent.
    read(name) gives the text there or "". before_push(commit) runs before the branch can move."""
    ref = f"refs/heads/{branch}"
    said = ""
    for _ in range(4):          # again only when another send was faster: what it brought is read, and this one goes on top
        tip = tip_of(ref)
        if not tip:
            return f"not sent: origin has no branch {branch}; it is begun by hand"
        if git("cat-file", "-e", f"{tip}^{{commit}}")[0]:
            rc, out = git("fetch", "-q", "--no-tags", "--no-write-fetch-head", "origin", f"+{ref}:refs/remotes/origin/{branch}")
            if rc:
                raise Away(one_line(out))
        rc, names = git("ls-tree", "-r", "--name-only", tip)
        names = names.split("\n")[:-1]
        if rc or FILE not in names or set(names) - {FILE, *LINES}:
            return f"not sent: the branch {branch} holds more than {FILE}, or something else"

        def there(name):
            rc, text = git("show", f"{tip}:{name}") if name in names else (0, "")
            if rc:
                raise ValueError(f"{name} of the branch cannot be read")
            return text
        files, words = change(there, tip)
        if not files:
            return "nothing new"
        new, why = commit_on(tip, files, subject)
        if not new:
            return f"not sent: no commit ({why})"
        before_push(new)
        rc, out = git("push", "-q", "origin", f"{new}:{ref}", timeout=300)
        if rc == 0:
            return f"sent: {words}"
        said = one_line(out)
        if tip_of(ref) == tip:
            break
    return f"not sent: the push was refused: {said}"


def keep_week(outbox, mine, now):
    """A directory names the check that raised the W. Empty files name its attempted commits and, once accepted, its receipt."""
    ended = moment(mine[CHECK])
    if mine[CALL] == "W" and ended and ended <= now + CLOCK:
        (outbox / mine[CHECK]).mkdir(parents=True, exist_ok=True)


def queue_week(start, seconds):
    """Keep the weekly letter before the report advances its reminder date."""
    if why_off()[0]:
        ended = (start.replace(microsecond=0) + datetime.timedelta(seconds=seconds)).astimezone()
        keep_week(Path(ROOT, LOGS, "heartbeat-week"), {CHECK: ended.isoformat(timespec="seconds"), CALL: "W"},
                  datetime.datetime.now().astimezone())


def pending_weeks(outbox, old, tip, now):
    """A push can reach the branch just before its sender stops. Its commit on the branch is also a receipt."""
    weeks = []
    for week in outbox.glob("*"):
        ended, sent = moment(week.name), week / "sent"
        if not ended or ended > now + CLOCK or not week.is_dir() or sent.exists():
            continue
        if (old.get(CALL) == "W" and old.get(CHECK) == week.name) or any(
                re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", p.name) and git("merge-base", "--is-ancestor", p.name, tip)[0] == 0
                for p in week.iterdir()):
            sent.touch()
        else:
            weeks.append(week)
    return sorted(weeks, key=lambda week: moment(week.name))


def send(branch):
    """Bring the branch's file up to what this computer knows -> what came of it, in words. Away when origin is silent."""
    outbox = Path(ROOT, LOGS, "heartbeat-week")
    keep_week(outbox, on_disk(), datetime.datetime.now().astimezone())       # even when origin does not answer
    sending = []

    def change(there, tip):
        sending.clear()
        mine = on_disk()
        now = datetime.datetime.now().astimezone()
        keep_week(outbox, mine, now)
        old = values_of(there(FILE))
        weeks = pending_weeks(outbox, old, tip, now)
        if mine[CALL] == "W":               # only a W still in the outbox needs a send
            mine[CALL] = NEVER
        values = newest(mine, old, now)
        notes = []
        if weeks and mine[CALL] != "N":
            week = weeks[-1].name
            checked = moment(values[CHECK])
            if not checked or checked < moment(week):
                values.update({CHECK: week, CALL: NEVER})       # the newer report may be unreadable now
            if values[CALL] != "N":
                sending.extend(weeks)
                if values[CALL] == "Y":
                    notes.append("W takes precedence over Y")
                values[CALL] = "W"
                covered = ", ".join(p.name for p in weeks[:-1])
                notes.append(f"weekly finding {week}" + (f" covers {covered}" if covered else ""))
        if old.get(CALL) == "W" and values[CHECK] == old.get(CHECK) and values[CALL] != "N":
            values[CALL] = "W"             # another send of the same morning leaves its W visible
        same = values == {k: old.get(k) for k in values}
        words = " ".join(f"{k} {v}" for k, v in values.items())
        return {} if same else {FILE: text_of(values)}, "; ".join([words, *notes])

    def before_push(commit):
        for week in sending:
            (week / commit).touch()        # the name survives empty or damaged contents

    words = bring(branch, change, SUBJECT, before_push)
    if words.startswith("sent: "):
        for week in sending:
            (week / "sent").touch()
    return words


def send_lines(branch):
    """Make the lines of the nights that are over and bring them out, with those of the week on rented phones -> what came of it, in
    words. A line on the branch is never changed, and one of another form is left here."""
    import run_lines        # here: whatever is wrong with it, the heartbeat is out
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "run_lines.py"), "--write"], cwd=ROOT, text=True,
                       capture_output=True, timeout=LINES_S, errors="replace")
    odd = [one_line(p.stderr) or f"run_lines.py exit {p.returncode}"] if p.returncode else []

    def change(there, _):
        files, words = {}, []
        for name in LINES:
            text, new, strange = run_lines.added(there(name), read(LOGS, name), name == run_lines.CLOUD_WEEK)
            if new:
                files[name] = text
                words.append(f"{new} in {name}")
            if strange and f"{name}: {strange} of another form" not in odd:
                odd.append(f"{name}: {strange} of another form")
        return files, ", ".join(words)
    return "; ".join([f"lines: {bring(branch, change, SUBJECT_LINES)}", *odd])


def why_off():
    """(the branch, "") or ("", why nothing is sent from here)."""
    branch = str(read_json("ops", "local-paths.json").get("heartbeat_branch") or "")
    if not re.fullmatch(r"[\w-]+", branch) or branch == "main":
        return "", "no branch of its own named (heartbeat_branch in ops/local-paths.json)"
    off = switches.why_off(os.path.join(ROOT, switches.SWITCH_REL), "push_bench")
    return ("", off) if off else (branch, "")


def timing_run():
    """Whether a timing run uses this computer: the file named by mac_timing_lock holds a line, and the process the line names
    ("pid N"), if it names one, lives. The page job and the evening sends read the same key."""
    path = read_json("ops", "local-paths.json").get("mac_timing_lock")
    line = read(os.path.expanduser(path)) if isinstance(path, str) and path else ""
    pid = re.search(r"\bpid[ =](\d+)\b", line)
    if pid:
        try:
            os.kill(int(pid[1]), 0)
        except (ProcessLookupError, OverflowError):
            return False
        except OSError:
            pass                # it lives, another user's
    return bool(line)


def run_after(end):
    """The lines, when the heartbeat is out: they never go beside a timing run and can wait for the next morning -> what came of it,
    in words ("" for nothing new, and without a first day in ops/local-paths.json)."""
    if not read_json("ops", "local-paths.json").get("run_lines_from"):
        return ""
    while timing_run():
        if time.monotonic() >= end:
            return "lines: not sent: no free moment, the next morning brings them"
        time.sleep(POLL_S)
    try:
        words = send_lines(why_off()[0])
    except Exception as e:  # noqa: BLE001 - whatever it was, the heartbeat is out
        words = f"lines: not sent: {type(e).__name__}: {one_line(e)}"
    return "" if words == "lines: nothing new" else words


def run():
    """Find a free moment, then send -> what came of it, in words ("" where it is switched off)."""
    branch, off = why_off()
    if off:
        return ""               # the ordinary state of a checkout: no line
    end = time.monotonic() + TIMING_S
    while timing_run() and time.monotonic() < end:
        time.sleep(POLL_S)
    if timing_run():            # whoever times something here can see when it was
        keep(f"no free moment in {TIMING_S // 3600} hours: sending now, beside a timing run")
    for left in reversed(range(AWAY_TRIES)):
        try:
            return send(branch)
        except Away as e:
            said = f"not sent: origin does not answer: {e}"
        if left:
            time.sleep(AWAY_S)
    return said


def keep(words):
    line = f"{time.strftime('%F %T')}\t{words}"
    print(f"heartbeat: {line}", flush=True)
    os.makedirs(os.path.join(ROOT, LOGS), exist_ok=True)
    with open(os.path.join(ROOT, LOGS, "heartbeat.log"), "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--show", action="store_true", help="print what the local report says and the last sends")
    what.add_argument("--send", action="store_true", help="send the file")
    args = ap.parse_args(argv)
    if args.show:
        branch, off = why_off()
        print(text_of(newest(on_disk(), {}, datetime.datetime.now().astimezone())), end="")
        print(f"branch {branch}" if branch else f"off: {off}")
        print("\n".join(read(LOGS, "heartbeat.log").splitlines()[-3:]) or "nothing was sent yet")
        return 0

    def over(*_):
        raise Over(f"after {LIMIT_S // 60} minutes")
    signal.signal(signal.SIGALRM, over)
    signal.alarm(LIMIT_S)
    end = time.monotonic() + TIMING_S
    try:
        words = run()
    except Exception as e:  # noqa: BLE001 - whatever it was, it is a line here and nothing anywhere else
        words = f"not sent: {type(e).__name__}: {one_line(e)}"
    if words:
        keep(words)
    if words.startswith(("sent", "nothing new")):
        lines = run_after(end)
        if lines:
            keep(lines)
    signal.alarm(0)
    return 1 if words.startswith("not sent") else 0


if __name__ == "__main__":
    sys.exit(main())
