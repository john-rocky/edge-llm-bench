#!/usr/bin/env python3
"""dashboard_plists — one launchd plist per firing of the dashboard job, from schedule.json "slots".

  python3 scripts/dashboard_plists.py                      # list the firings and their labels
  python3 scripts/dashboard_plists.py --out DIR            # write <label>.plist for each into DIR

A firing is the slots that share an "only" (design §12, docs/dashboard-recurring-job-v1.md): the shared
firing (no "only": `./bench dashboard-job auto`, label com.edge-llm-bench.dashboard-v1) and the own firing of
each phone, every night, and of each machine of its own (a Windows PC), on its slots' weekdays
(`./bench dashboard-job auto --only <key>`, label com.edge-llm-bench.dashboard-v1.<key>), each with its slots'
times; the evening steps; and the firings by day of this computer's own hours (§19). A machine whose release_mornings
are on (section 23) has one more, <label>.<key>.release, for the weekdays without a slot of its own. A checkout with
cloud_week_settings in ops/local-paths.json has a daily firing to take finished cloud weeks. The plists come
from ops/dashboard-v1/com.edge-llm-bench.dashboard-v1.plist.template
with this checkout as the job's folder (--repo) and $HOME (--home). Nothing is installed: with --out the
script prints, per label, the lines that install, check and disable it (an owner's step), and writes into
DIR only. Exit 0, or 2 when the schedule's slots do not pass dashboard_job.check_slots.
"""
import argparse
import json
import os
import plistlib
import re
import shlex
import sys
from xml.parsers.expat import ExpatError
from xml.sax.saxutils import escape as xml_escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
SCHEDULE = os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")
TEMPLATE = os.path.join(ROOT, "ops", "dashboard-v1", "com.edge-llm-bench.dashboard-v1.plist.template")
PLACEHOLDER = re.compile(r"__(?:WHAT|LABEL|ARGS|TIMES|LOG|REPO_SH|REPO|HOME)__")


def firings(schedule):
    """[(only or None, [times])] — the shared firing first, then the devices in schedule order of their first slot."""
    import dashboard_job as dj
    keys = [None] + list(dict.fromkeys(s["only"] for s in schedule.get("slots") or [] if s.get("only")))
    found = [(k, dj.slot_times(schedule, k), dj.spare_times(schedule, k)) for k in keys]
    return [(k, sorted(times + spare) if spare else times) for k, times, spare in found if times]


def evening_firings(schedule):
    """[(phone key, [time])]: the evening step of each phone with an own firing (schedule.json evening_send,
    docs/dashboard-recurring-job-v1.md §13, the iPhone's §17: `./bench dashboard-job auto --only <key> --evening-send` at its "from"
    time, label com.edge-llm-bench.dashboard-v1.<key>.evening); none when evening_send is off. A machine of its own has a
    firing and no such step."""
    import dashboard_job as dj
    win = schedule.get("evening_send")
    if not isinstance(win, dict) or not isinstance(win.get("from"), str):
        return []
    devices = schedule.get("devices") or {}
    return [(k, [win["from"]]) for k, _ in firings(schedule)
            if k is not None and (devices.get(k) or {}).get("platform") in dj.FIRING_PLATFORMS]


def files_firings(schedule):
    """[(machine key, [times])]: the look at the files of each machine with files_at (§22), at that time on the day before each
    of its slots, and of its release mornings, whose hours it books; label com.edge-llm-bench.dashboard-v1.<key>.files."""
    import dashboard_job as dj
    devices = schedule.get("devices") or {}
    out = []
    for k, times in firings(schedule):
        at = (devices.get(k) or {}).get("files_at")
        if at:
            days = [dj.split_time(t)[0] for t in [*times, *dj.release_mornings(schedule, k)]]
            out.append((k, [at if d is None else f"{dj.WEEKDAYS[d - 1]} {at}" for d in days]))
    return out


def day_firings(schedule):
    """[(phone key, ["sat 09:00", ...])]: the firing by day of each phone that has hours by day on this computer
    (dashboard_job.day_hours, docs/dashboard-recurring-job-v1.md §19: `./bench dashboard-job auto --only <key> --by-day`,
    label com.edge-llm-bench.dashboard-v1.<key>.day); none without such hours."""
    import dashboard_job as dj
    return [(k, dj.day_clock(schedule, k)) for k, windows in dj.day_hours(schedule).items() if windows]


def all_firings(schedule, repo=ROOT):
    """[(label, only, times, args, what, log)] for every plist in this checkout."""
    import dashboard_job as dj
    devices = schedule.get("devices") or {}
    out = []
    for only, times in firings(schedule):
        dev = devices.get(only) or {}
        out.append((dj.firing_label(only), only, times, f" --only {shlex.quote(only)}" if only else "",
                    f"the own firing of {only} ({dev.get('display', only)})" if only else "the shared firing",
                    "launchd" + (f".{only}" if only else "")))
    for only, times in evening_firings(schedule):
        dev = devices.get(only) or {}
        out.append((dj.firing_label(only) + ".evening", only, times, f" --only {shlex.quote(only)} --evening-send",
                    f"the evening send of {only} ({dev.get('display', only)})", f"launchd.{only}.evening"))
    for only, times in day_firings(schedule):
        dev = devices.get(only) or {}
        out.append((dj.firing_label(only) + ".day", only, times, f" --only {shlex.quote(only)} --by-day",
                    f"the firing by day of {only} ({dev.get('display', only)})", f"launchd.{only}.day"))
    for only, times in files_firings(schedule):
        dev = devices.get(only) or {}
        out.append((dj.firing_label(only) + ".files", only, times, f" --only {shlex.quote(only)} --evening-send",
                    f"the files of {only}'s next lists ({dev.get('display', only)})", f"launchd.{only}.files"))
    for only, dev in devices.items():
        times = dj.release_mornings(schedule, only)
        if times:
            out.append((dj.firing_label(only) + ".release", only, times, f" --only {shlex.quote(only)} --release-morning",
                        f"the release mornings of {only} ({dev.get('display', only)})", f"launchd.{only}.release"))
    local = os.path.join(repo, "ops", "local-paths.json")
    if dj.local_path("cloud_week_settings", local):
        at = dj.local_path("cloud_week_at", local) or "08:10"
        if not dj.RELEASE_BY_RE.fullmatch(at):
            raise ValueError("cloud_week_at: use HH:MM local time")
        out.append((dj.firing_label(dj.CLOUD_WEEK), None, [at], " --take-weeks",
                    "the daily import of finished cloud weeks", "launchd.cloud-week"))
    return out


def render(schedule, template, repo, home):
    """{label: plist text} for every firing of the schedule (check_slots must pass: ValueError)."""
    import dashboard_job as dj
    dj.check_slots(schedule)
    out = {}
    for label, only, times, args, what, logname in all_firings(schedule, repo):
        what += " at " + " and ".join(times)
        # launchd counts Sunday as 0 and Monday as 1, datetime Monday as 0
        entries = "\n".join("\t\t<dict>\n"
                            + (f"\t\t\t<key>Weekday</key><integer>{(day + 1) % 7}</integer>\n" if day is not None else "")
                            + f"\t\t\t<key>Hour</key><integer>{hour}</integer>\n"
                            f"\t\t\t<key>Minute</key><integer>{minute}</integer>\n\t\t</dict>"
                            for day, hour, minute in map(dj.split_time, times))
        # every value XML-escaped, the shell's operands quoted (a checkout path with a space or an &), the comment's
        # text without "--" (XML comments cannot hold it), and one pass, so no value is read as a placeholder
        x = xml_escape
        comment = x(what)
        while "--" in comment:
            comment = comment.replace("--", "- -")
        values = {"__WHAT__": comment.rstrip("-"), "__LABEL__": x(label),
                  "__ARGS__": x(args),
                  "__TIMES__": entries, "__LOG__": x(logname),
                  "__REPO_SH__": x(shlex.quote(repo)), "__REPO__": x(repo), "__HOME__": x(home)}
        text = PLACEHOLDER.sub(lambda m: values[m.group(0)], template)
        try:
            plistlib.loads(text.encode("utf-8"))   # a well-formed plist
        except (ValueError, ExpatError) as e:
            raise ValueError(f"{label}: the rendered plist is not well-formed ({e})")
        out[label] = text
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--schedule", default=SCHEDULE)
    ap.add_argument("--template", default=TEMPLATE)
    ap.add_argument("--repo", default=ROOT, help="the job's checkout (default: this one)")
    ap.add_argument("--home", default=os.path.expanduser("~"))
    ap.add_argument("--out", help="write <label>.plist into this folder (nothing is installed)")
    args = ap.parse_args()
    with open(args.schedule, encoding="utf-8") as fh:
        schedule = json.load(fh)
    with open(args.template, encoding="utf-8") as fh:
        template = fh.read()
    try:
        repo = os.path.abspath(args.repo)
        plists = render(schedule, template, repo, args.home)
        firings = all_firings(schedule, repo)
    except ValueError as e:
        print(f"schedule slots: {e}", file=sys.stderr)
        return 2
    for label, only, times, fargs, _, _ in firings:
        print(f"{label}: ./bench dashboard-job auto{fargs} at {', '.join(times)}")
    if not args.out:
        return 0
    os.makedirs(args.out, exist_ok=True)
    agents = os.path.join(args.home, "Library", "LaunchAgents")
    for label, text in plists.items():
        path = os.path.join(args.out, f"{label}.plist")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"\n{path}\n  install: cp {path} {agents}/ && launchctl bootstrap gui/$(id -u) {agents}/{label}.plist"
              f"\n  check:   launchctl print gui/$(id -u)/{label} | head"
              f"\n  disable: launchctl bootout gui/$(id -u)/{label}, and move the file out of ~/Library/LaunchAgents"
              f"\n  (launchd loads what is in that folder again at the next login)"
              f"\n  (a label already loaded keeps its old times until bootout, then bootstrap)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
