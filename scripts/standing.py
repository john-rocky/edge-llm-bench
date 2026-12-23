#!/usr/bin/env python3
"""standing: what nobody sees until it is missing: the other programs of this computer that feed the bench, and the things that end on a day.

  python3 scripts/standing.py        # the lines of now, and what needs a person

Both lists are this computer's own and stand in ops/local-paths.json (git never carries it); without them there is no line:

  "morning_programs": [{"label": the launchd agent, "name": what it does, "log": a file every run of it writes to,
                        "hours": so long the log may stay as it is, "longest": the hours one run may take}]
  "morning_dates":    [{"name", "date": "YYYY-MM-DD", "do": what to do before that day, "step": a command to type, optional}]

A program needs a person when launchd does not know it, when its last run ended with an error on two mornings in a row, when
its log is older than its hours, or when one run of it takes longer than it may: launchd starts none beside it. launchd says nothing about one that has not run yet: loaded is all that is known then.
A date needs a person 21 days before, 7 days before, and once it is there. All is well = one line each.
The morning check (scripts/night_report.py) calls look(). Text: docs/morning-check-v1.md.
"""
import datetime
import glob
import json
import os
import re
import shlex
import subprocess
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_PATHS = os.path.join(ROOT, "ops", "local-paths.json")
MORNING = os.path.join(ROOT, "logs", "dashboard-job", "morning")
SOON, NEAR = 21, 7      # days before the day
FEED = "the programs that feed the bench: "
SETTINGS = f"no command: look at {LOCAL_PATHS}"


def settings():
    try:
        with open(LOCAL_PATHS, encoding="utf-8") as fh:
            s = json.load(fh)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def agents():
    """{label: (its pid now or None, how its last run ended)} of the launchd agents loaded here, or None when launchctl does not say."""
    try:
        said = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    rows = [ln.split("\t") for ln in said.stdout.splitlines()[1:]]
    return {r[2]: (int(r[0]) if r[0].isdigit() else None, int(r[1]) if re.fullmatch(r"-?\d+", r[1]) else 0) for r in rows if len(r) == 3} or None


def running(pid):
    """For how many hours a process has been running, or None."""
    try:
        said = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)", said)        # [[days-]hours:]minutes:seconds
    return sum(int(x or 0) * s for x, s in zip(m.groups(), (86400, 3600, 60, 1))) / 3600 if m else None


def line_before(sheets, now, head):
    """The line that begins so in the newest sheet of a day before today, or ""."""
    today = f"{now:%F}"
    for path in sorted(glob.glob(os.path.join(sheets, "????-??-??.md")), reverse=True):
        if os.path.basename(path)[:10] < today:
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    return next((ln for ln in fh if ln.startswith(f"- {head}")), "")
            except OSError:
                return ""
    return ""


def programs(listed, now, loaded, before, running=running):
    """(line, [finding]) for the list of the settings. `loaded`: what agents() gives; `before`: the line of the sheet before."""
    if loaded is None:
        return f"{FEED}not read, launchctl gave no answer", []
    lost, bad, found, good = [], [], [], 0
    for p in listed:
        label, name = p["label"], p.get("name") or p["label"]
        domain, plist = f"gui/$(id -u)/{label}", f"~/Library/LaunchAgents/{label}.plist"
        if label not in loaded:
            lost.append((label, name))
            bad.append(f"{name} is not loaded")
            continue
        (pid, code), log = loaded[label], os.path.expanduser(p.get("log") or "")
        start = f"launchctl kickstart {'-k ' if pid else ''}{domain}"
        try:
            age = (now.timestamp() - os.path.getmtime(log)) / 3600 if log else 0
        except OSError:
            age = None
        if age is None or age > float(p.get("hours") or 24):
            heard = "never wrote its log" if age is None else f"wrote its log last {now - datetime.timedelta(hours=age):%m-%d %H:%M}"
            bad.append(f"{name} {heard}")
            found.append((f"feeds:{label}", True, f"{name} feeds the bench and stands still: loaded, but it {heard}, and it may be silent for {p.get('hours') or 24:g} hours",
                          start, "log", f"it starts now; its log is {p['log']}"))
        elif pid and p.get("longest") and (took := running(pid) or 0) > float(p["longest"]):
            bad.append(f"{name} hangs")
            found.append((f"feeds:{label}", True, f"{name} feeds the bench and hangs: one run of it takes {took:.0f} hours by now, {p['longest']:g} at most are right, "
                          "and launchd starts none beside it", start, "hangs", f"it ends that run and starts a new one; its files are named in {plist}"))
        elif not pid and code:
            bad.append(f"{name} ended with {code}")
            if f"{name} ended with " in before:
                found.append((f"feeds:{label}", True, f"{name} feeds the bench and ended with an error on two mornings in a row, the last time with {code}",
                              start, "end", f"it starts now; its files are named in {plist}" + (f", its log is {p['log']}" if log else "")))
        else:
            good += 1
    if lost:
        labels = " ".join(label for label, _ in lost)
        found.insert(0, ("feeds:loaded", True, f"launchd does not know {len(lost)} program{'s' * (len(lost) > 1)} that feed{'s' * (len(lost) == 1)} the bench, so "
                         f"{'they never run' if len(lost) > 1 else 'it never runs'}: {', '.join(name for _, name in lost)}",
                         f"for l in {labels}; do launchctl enable gui/$(id -u)/$l; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$l.plist; done",
                         "; ".join(label for label, _ in lost), f"one that was put out on purpose goes out of \"morning_programs\" in {LOCAL_PATHS} too"))
    return f"{FEED}{good} of {len(listed)} are well" + (f"; {', '.join(bad)}" if bad else ""), found


def dates(listed, now):
    """(line, [finding]) for the things that end."""
    rows, found = [], []
    for d in listed:
        day = datetime.date.fromisoformat(d["date"])
        left = (day - now.date()).days
        rows.append((day, left, d))
        if left > SOON:
            continue
        when = f"ends on {day}, in {left} day{'s' * (left != 1)}" if left > 0 else f"ends today, {day}" if left == 0 else f"ended on {day}"
        found.append((f"date:{re.sub(r'[^a-z0-9]+', '-', d['name'].lower()).strip('-')}", True, f"{d['name']} {when}", d.get("step") or SETTINGS,
                      "over" if left <= 0 else f"{NEAR} days" if left <= NEAR else f"{SOON} days",
                      f"{d['do']}; then the new day goes into \"morning_dates\" in {LOCAL_PATHS}"))
    over = [d["name"] for _, left, d in rows if left <= 0]
    ahead = min((r for r in rows if r[1] > 0), key=lambda r: r[0], default=None)
    return (f"{len(rows)} thing{'s' * (len(rows) != 1)} with an end date: " + (f"{', '.join(over)} ended; " if over else "")
            + (f"the next one is {ahead[2]['name']}, {ahead[0]}, in {ahead[1]} days" if ahead else "none is ahead")), found


def look(now, given=None, sheets=MORNING):
    """For scripts/night_report.py -> (lines, findings), each finding (id, person, what, step, print, then). It never raises. `given`:
    a rehearsal's own answers in place of launchctl's and ps's ({"agents_list": {label: [pid, code]}, "running_hours": {pid: hours}}), or None."""
    s, lines, found = settings(), [], []
    loaded = agents if given is None else lambda: given.get("agents_list")
    took = running if given is None else lambda pid: (given.get("running_hours") or {}).get(pid)
    for key, one in (("morning_programs", lambda listed: programs(listed, now, loaded(), line_before(sheets, now, FEED), took)),
                     ("morning_dates", lambda listed: dates(listed, now))):
        if not s.get(key):
            continue
        try:
            line, more = one(s[key])
            lines.append(line)
            found += more
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            lines.append(f"{key} in ops/local-paths.json is not in its form ({type(e).__name__}: {e}), so nobody looks at what stands there")
            found.append((f"feeds:{key}", True, lines[-1], SETTINGS, "form", "scripts/standing.py names the form"))
    return lines, found


if __name__ == "__main__":
    said, needs = look(datetime.datetime.now())
    print("\n".join(said + [f"a person is needed: {what}\n  {step}\n  Then: {then}" for _, _, what, step, _, then in needs]) or "no list in ops/local-paths.json")
