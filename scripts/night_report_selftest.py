#!/usr/bin/env python3
"""night_report_selftest — scripts/night_report.py over made-up weeks: a schedule, logs, records and sessions in a temporary
folder, the live machine's answers injected (Probes). No phone, no launchd, no network.

  python3 scripts/night_report_selftest.py [week_cases ...]      # all, or the named groups
"""
import ast
import collections
import contextlib
import copy
import csv
import datetime
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
FAILED = []
MON = datetime.datetime(2026, 3, 2)     # a Monday
H = datetime.timedelta(hours=1)
D = datetime.timedelta(days=1)
LABEL = "com.edge-llm-bench.dashboard-v1"
COMMAND = re.compile(r"(cd|test|bash|launchctl|git -C|adb|xcrun|ps|df) \S")


LAST = []       # the kinds `starts` last saw, printed with a failure


def ok(cond, msg):
    print(("ok    " if cond else "FAIL  ") + msg + ("" if cond else f"   {LAST[-1:]}"))
    if not cond:
        FAILED.append(msg)


def at(day, clock="08:30"):
    """The time `clock` on the week's day (Monday 0)."""
    return MON + day * D + datetime.timedelta(hours=int(clock[:2]), minutes=int(clock[3:5]))


def stamp(t):
    return f"{t:%F %H:%M:%S}"


class Week:
    """A checkout with one Android phone p1 whose week is `files` parts of about 3.5 h (one a night fits before 08:00), an
    iPhone p2 with one part inside 05:00-08:00 when `iphone`, and what the nights of the week left behind."""

    def __init__(self, nr, files=3, iphone=False, own=False, slots=("02:00",), **p1):
        self.nr, self.root = nr, nr.ROOT
        assert not os.path.exists(os.path.join(self.root, ".git")), f"{self.root} is a checkout: a case empties its folder"
        for name in set(os.listdir(self.root)) - {"scripts", "android", "models"}:      # nothing of the case before
            path = os.path.join(self.root, name)
            shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.remove(path)
        for d in ("logs/dashboard-job", "results/raw", "results/summary", "ops/dashboard-v1", "ops/autopilot", "matrices"):
            os.makedirs(os.path.join(self.root, d))
        self.tags = [f"r{i}" for i in range(1, files + 1)]
        parts = []
        for t in self.tags:
            self.write(f"matrices/dashboard-text-v1-android-{t}.cells", f"android litert-lm m/{t} short-chat backend=cpu file={t}.litertlm runs=36\n")     # 36 launches: about 3.5 h with the anchor
            parts.append({"tag": t, "cells": f"matrices/dashboard-text-v1-android-{t}.cells", "expected_hours": 3.5})
        self.write("matrices/anchors.cells", "android litert-lm m/anchor short-chat backend=cpu file=anchor.litertlm\n"
                                             "ios litert-lm m/anchor short-chat backend=cpu file=anchor.litertlm\n")
        self.write("matrices/whole.cells", "".join(f"android litert-lm m/{t} short-chat backend=cpu file={t}.litertlm\n" for t in self.tags))
        self.write("matrices/ios-a.cells", "ios litert-lm m/a short-chat backend=cpu file=a.litertlm\n")
        devices = {"p1": dict({"platform": "android", "display": "Phone 1", "identifier": "P1", "serial": "S1", "release_by": "08:00",
                               "hold": os.path.join(self.root, "hold.p1"), "parts": parts, "expected_hours": 3.5, "timeout_hours": 6}, **p1)}
        if iphone:
            devices["p2"] = {"platform": "iphone", "display": "Phone 2", "identifier": "P2", "udid": "U2", "release_by": "08:00",
                             "auto_window": "05:00-08:00", "hold": os.path.join(self.root, "hold.p2"), "expected_hours": 1.5,
                             "parts": [{"tag": "a", "cells": "matrices/ios-a.cells", "expected_hours": 1.5}]}
        self.schedule = {"cells": "matrices/whole.cells", "anchors": "matrices/anchors.cells", "devices": devices,
                         "slots": [{"at": s, "device": "auto"} for s in slots]
                         + ([{"at": s, "device": "auto", "only": "p1"} for s in slots] if own else [])}
        self.write("ops/autopilot/switch.json", '{"push_bench": true}')
        self.ledger, self.posts, self.rows, self.main, self.launchd = [], [], [], {}, {LABEL: True, LABEL + ".p1": own}
        self.given = {}

    def write(self, rel, text, mode="w"):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode) as fh:
            fh.write(text)
        return path

    def log(self, name, t, *lines):
        self.write(f"logs/dashboard-job/{t:%F}-{name}.log", "".join(f"[{stamp(t)}] {ln}\n" for ln in lines), "a")

    def choice(self, t, chosen="p1", only=None, **states):
        """The lines a firing writes when it chooses a device."""
        states = {"p1": ("candidate", "last admitted 2026-02-28 05:00; r1 pending this week"), **states}
        self.log("auto", t, f"auto{f' --only {only}' if only else ''} @ {t:%F %H:%M} (week of Mon {MON:%F}):",
                 *[f"  {k:<12} {s:<10} {d}" for k, (s, d) in states.items()], f"  -> {chosen or 'no device to measure now'}")

    def session(self, key, tag, start, end, admitted=True, main=True, cells=None, **more):
        """One payload campaign dir with its records."""
        name = f"{start:%F}-dashboard-v1-{key}-{tag}-android"
        dev = self.schedule["devices"].get(key, {})
        cells = cells or ("matrices/ios-a.cells" if dev.get("platform") == "iphone" else f"matrices/dashboard-text-v1-android-{tag}.cells")
        self.write(f"results/raw/{name}/SESSION.json", json.dumps(dict(
            {"phase": "payload", "cells": cells, "device_key": key, "started": stamp(start), "ended": stamp(end), "admitted": admitted,
             "verdict": "COMPLETED"}, **more)))
        self.rows.append({"campaign": f"results/raw/{name}", "platform": "ios" if dev.get("platform") == "iphone" else "android",
                          "device": dev.get("identifier", key), "engine_version": "v1.0.0",
                          "timestamp": f"{end.astimezone(datetime.timezone.utc):%Y-%m-%dT%H:%M:%SZ}"})
        if main:
            self.main[name] = 1
        return name

    def row(self, key, start, end, verdict="OK", words="ok", campaign="x"):
        self.ledger.append("\t".join([stamp(start), stamp(end), key, campaign, verdict, words, "0" if verdict == "OK" else "5", "60", "1"]))

    def post(self, t, dirs, check="s=PASS", push="pushed abc", note="", **more):
        self.posts.append(dict({"started": stamp(t), "ended": stamp(t), "dirs": " ".join(dirs), "check": check, "push_bench": push, "note": note}, **more))

    def night(self, day, tag="r1", verdict="OK", words="ok", key="p1", main=True, posted=True, clock="02:00", hours=3.5, only=None):
        """A whole night: the choice, the sitting, its ledger line and its post -> the campaign dir's name (OK only)."""
        t, name = at(day, clock) + datetime.timedelta(seconds=5), None
        end = t + hours * H
        self.choice(t, key, only=only)
        self.log(key, t, "=== begin")
        self.log(key, end, f"=== done: {verdict} ({words}) exit 0")
        self.row(key, t, end, verdict, words)
        if verdict == "OK":
            name = self.session(key, tag, t + 0.2 * H, end - 0.1 * H, main=main)
            if posted:
                self.post(end + datetime.timedelta(minutes=1), [name])
        return name

    def save(self):
        self.write("logs/dashboard-job/ledger.tsv", "\n".join(["started\tended\tdevice\tcampaign\tverdict\treason\texit\tminutes\tattempt", *self.ledger]) + "\n")
        cols = ["started", "ended", "dirs", "check", "bench_commit", "summary_lines", "page", "page_commit", "push_bench", "push_page", "publish", "note"]
        self.write("logs/dashboard-job/autopilot-ledger.tsv", "\n".join(["\t".join(cols), *("\t".join(p.get(c, "") for c in cols) for p in self.posts)]) + "\n")
        with open(os.path.join(self.root, "results/summary/device-runs.csv"), "w", newline="") as fh:
            w = csv.DictWriter(fh, ["campaign", "platform", "device", "engine_version", "timestamp"])
            w.writeheader()
            w.writerows(self.rows)
        self.write("ops/dashboard-v1/schedule.json", json.dumps(self.schedule))
        return dict({"launchd": self.launchd, "phones": {}, "on_main": self.main, "mac_free_gb": 100}, **self.given)

    def facts(self, now):
        """The facts as build has them; whatever the case is about, each finding for a person has its command."""
        f = self.build(now)
        for x in f["findings"]:
            if x.person and not (x.step.startswith("no command: look at /") or COMMAND.match(x.step) and not re.search(r"<\w+>|\.\.\.", x.step)):
                ok(False, f"the step of {x.id} is a command to type, or says that there is none: {x.step}")
        return f

    def build(self, now):
        return self.nr.build(self.schedule, now, self.nr.Probes(self.save()))

    def calls(self, now):
        """{id: Finding} of the findings a person is needed for."""
        return {f.id: f for f in self.facts(now)["findings"] if f.person}

    def verdict(self, now, key="p1"):
        return {k: (v, w) for k, v, w in self.facts(now)["verdicts"]}[key]

    def main_run(self, now, *flags):
        """The program itself as of `now` -> (exit code, what it printed)."""
        probes = self.write("probes.json", json.dumps(self.save()))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = self.nr.main(["--at", f"{now:%F %H:%M}", "--probes", probes, *flags])
        return rc, out.getvalue()

    def saved(self, name):
        return os.path.join(self.root, "logs", "dashboard-job", "morning", name)


def starts(calls, *heads):
    """Whether the findings to call are exactly one of each of these kinds."""
    LAST.append({i: c.what for i, c in calls.items()})
    return sorted(i.split(":")[0] for i in calls) == sorted(heads)


def week_cases(nr):
    w = Week(nr, files=3)
    w.choice(at(-1, "02:00"), None, p1=("done", "admitted"))
    ok(w.verdict(at(0, "01:00"))[0] == "to come" and not w.calls(at(0, "01:00")), "Monday before the first firing: to come, nobody is called")
    ok("Mon 03-02 r1; Tue 03-03 r2; Wed 03-04 r3" in w.verdict(at(0, "01:00"))[1], "each run left stands with the night the job's plan expects it")
    w.night(0, "r1")
    ok(w.verdict(at(0))[0] == "to come" and not w.calls(at(0)), "one night done of three: to come")
    w.night(1, verdict="ABORTED", words="anchor collapse 0.41 of 104")
    f = w.facts(at(1))
    ok(not [x for x in f["findings"] if x.person] and any("anchor collapse" in x for x in f["stopped"]),
       "a night that failed while the week still has room: said in the sheet, nobody is called")
    w.night(2, "r2")
    w.night(3, "r3")
    ok(w.verdict(at(3))[0] == "done", "every run admitted since Monday: done")
    ok(w.verdict(at(7, "01:00"))[0] == "to come", "the next Monday the week begins again")

    w = Week(nr, files=7)
    w.night(0, "r1")
    ok(not w.calls(at(0)), "a week with no night to spare and none lost: nobody is called")
    w.night(1, verdict="ABORTED", words="anchor collapse 0.41 of 104")
    c = w.calls(at(1))
    ok(starts(c, "behind") and "p1 r7" in c[f"behind:the phones:{MON:%F}"].what and "anchor collapse" in c[f"behind:the phones:{MON:%F}"].what,
       "a lost night the week has no room for: behind, on the Tuesday, with the run that will be missing and the cause")
    ok(w.verdict(at(1))[0] == "behind", "its device's verdict is behind")

    w = Week(nr, files=9)
    w.night(0, "r1")
    f = w.facts(at(0))
    plan = next(x for x in f["findings"] if x.id == "plan")
    ok(not [x for x in f["findings"] if x.person] and "the week has no room for: p1 r8, r9 (also when no night is lost)" in plan.what,
       "a week that never had room: a line of the sheet, nobody is called, and it is not told as a night that failed")
    # the week before had room for r9: with the same lists and hours that is news, after a change of them it is not
    probes, before = nr.Probes(w.save()), dict(f["left_out"], week="2026-02-23", lists=["p1 r8"], most={})
    ask = lambda **other: next(x for x in nr.build(w.schedule, at(0), probes, None, dict(before, **other))["findings"] if x.id == "plan")      # noqa: E731
    ok(f["left_out"]["lists"] == ["p1 r8", "p1 r9"] and f["left_out"]["week"] == f"{MON:%F}", "what is left out is kept with its week")
    grown = ask()
    ok(grown.person and "the week before had room for p1 r9, with the same lists and the same hours" in grown.what, "one more list left out than the week before, and nobody changed anything: a person")
    ok(not ask(lists=["p1 r8", "p1 r9"]).person and not ask(lists=["p1 r7", "p1 r8", "p1 r9"]).person, "the same ones, or fewer: a line")
    ok(not ask(lists=["p1 r6", "p1 r7"]).person and not ask(lists=["p1 r5", "p1 r6", "p1 r7"]).person, "others in their place, as many or fewer: the order of the week changed, a line")
    ok(ask(lists=["p1 r7", "p2 r1", "p2 r2"]).person, "one phone leaves out more, another one fewer: a person")
    ok(not ask(most={"p1": 2}).person, "more than the week before, and no more than in an earlier week with the same lists and hours: a line")
    ok(ask() and f["left_out"]["most"] == {"p1": 2}, "the most a week left out is kept beside the lists")
    ok(not ask(mark="another").person, "the lists or the schedule were changed since: a line")
    w.write("matrices/dashboard-text-v1-android-r1.cells", "# one more line\n", "a")
    ok(not ask().person, "a list got another line: a line of the sheet too")
    c = {"plan": grown}
    ok(w.verdict(at(0))[0] == "to come", "the plan's shortage does not make a device behind")
    ok(nr.to_call([c["plan"]], nr.to_call([c["plan"]], {}, at(0))[1], at(1))[0] == [], "the plan's shortage is told once")
    ok(nr.to_call([c["plan"]], nr.to_call([c["plan"]], {}, at(0))[1], at(27))[0] == [], "and not again every week: it stands in the sheet")
    for i in range(2, 10):
        w.session("p1", f"r{i}", at(1, "09:00") + i * H, at(1, "09:30") + i * H)
    ok("plan" not in {x.id for x in w.facts(at(2))["findings"]}, "every run made all the same, in the daytime: no shortage any more")

    w = Week(nr, files=2)
    end = at(0, "02:30")
    name = w.session("p1", "r1", at(0, "02:01"), end)
    os.remove(os.path.join(w.root, "results", "raw", name, "SESSION.json"))
    f = w.facts(at(0, "02:35"))
    ok(dict((k, v) for k, v, _ in f["verdicts"])["p1"] == "to come" and any("no SESSION.json" in x for x in f["stopped"]),
       "records of a sitting that still runs are not a done week")


def forecast_now_cases(nr):
    """What the checks beside the forecast ask it about a device: with no time named it is the week of now."""
    w = Week(nr, files=3)
    probes = nr.Probes(w.save())
    week = nr.Forecast(w.schedule, nr.known_now(), probes, at(0))
    ok(week.today["p1"] == nr.job.schedule_at(w.schedule, at(0))["devices"]["p1"], "the device as a sitting that begins now runs it")
    ok(week.week_cells("p1") and week.week_cells("p1") == week.week_cells("p1", at(0)), "its lists, no time named: those of now")
    ok(week.left("p1", at(0)) == week.left("p1", at(0), at(0)), "what is left of them, no time named: as of now")


def for_now_case(nr):
    """A change of the week for some days (schedule.json for_now) counts by the time a night begins."""
    w = Week(nr, files=3)
    dev = w.schedule["devices"]["p1"]
    parts = dev.pop("parts")
    # hours of one reply a launch: with the second one and the rest before it a list is about as long as those of the other weeks
    dev.update(split=[dict(cells=p["cells"], min_free_gb=0, expected_hours=0.5) for p in parts], extra_cells=[], cells="matrices/whole.cells")
    w.write("matrices/dashboard-text-v1-android-n1.cells", "android litert-lm m/n1 short-chat backend=cpu file=n1.litertlm runs=36\n")
    w.schedule["for_now"] = {"until": f"{at(3, '12:00'):%Y-%m-%dT%H:%M}", "devices": {"p1": {
        "set": ["r1"], "first": [{"cells": "matrices/dashboard-text-v1-android-n1.cells", "tag": "n1", "expected_hours": 0.5, "instead_of": ["r3"]}]}}}
    w.night(1, "r1")
    said = w.verdict(at(1))[1]
    ok("Wed 03-04 n1" in said and "Thu 03-05 r2" in said and "Fri 03-06 r3" in said,
       "the list of a change stands in the nights before its end, the list that rested after it")
    w.night(2, "n1")
    head = w.facts(at(2))["head"]
    ok(head == "the night made 1 of the 1 runs planned for it",
       "the night's line counts the change's list as planned")
    ok(w.verdict(at(3, "13:00"))[0] in ("to come", "behind"), "after its end the check still knows the tags of its lists")


def firing_cases(nr):
    w = Week(nr, files=2)
    w.night(0, "r1")
    c = w.calls(at(1))
    ok(starts(c, "firing") and "03-03 02:00" in c["firing:shared"].what, "a night on which no firing came: a person, on that morning")
    w = Week(nr, files=2, slots=("02:00", "05:30"))
    w.night(0, "r1", hours=1.5)
    f = w.facts(at(0))
    ok(any("05:30" in x.what and not x.person for x in f["findings"]), "one of two firings missing: in the sheet, nobody is called")
    w = Week(nr, files=2, slots=("02:00", "05:30"))
    w.night(0, "r1", hours=4)
    f = w.facts(at(0))
    ok(any("05:30: absorbed, the firing of 02:00" in x for x in f["should"]) and not [x for x in f["findings"] if x.id.startswith("firing")],
       "a firing time that went by while the firing before was at work is not a missing one")
    w.choice(at(0, "05:11"), "p1")
    ok(any("05:30: absorbed" in x for x in w.facts(at(0))["should"]), "a choice made by hand in between does not hide the firing at work")
    w = Week(nr, files=2, slots=("02:00", "05:30"))
    w.night(0, verdict="TIMEOUT", words="x", hours=1.5)
    w.night(0, "r1", clock="05:30", hours=2)
    ok(any("05:30: came" in x for x in w.facts(at(0))["should"]), "the 05:30 firing on the same phone goes on in the same log: it came")
    w = Week(nr, files=2, slots=("02:00", "05:30"))
    w.night(0, "r1", hours=3.3)
    w.post(at(0, "05:25"), ["2026-03-02-dashboard-v1-mac-t-mac"], ended=stamp(at(0, "05:35")))
    w.night(0, "r2", clock="05:30", hours=2)
    ok(any("05:30: came" in x for x in w.facts(at(0))["should"]), "it came while another device's post ran")
    w = Week(nr, files=2, slots=("02:00", "05:30"))
    n = w.night(0, "r1", hours=3.4, posted=False)
    w.post(at(0, "05:25"), [n], ended=stamp(at(0, "05:50")))
    ok(any("05:30: absorbed" in x for x in w.facts(at(0))["should"]), "the sitting is over and its post still ran at 05:30: gone by too")
    w.posts[-1].update(ended=stamp(at(0, "05:26")))
    for m in range(27, 40, 5):
        w.post(at(0, f"05:{m}"), ["page job"], check="", push="", page_commit="abc")
    f = w.facts(at(0))
    ok(not any("absorbed" in x for x in f["should"]) and any(x.startswith("1 posts:") and "3 pages built" in x for x in f["pages"]), "the page's own job in the same ledger is no work of the firing and no post")
    w = Week(nr, files=2)
    w.choice(at(0, "02:00"))
    w.log("p1", at(0, "03:10"), "round 1")
    f = w.facts(at(0))
    ok(any("left no result line; its log ends 03:10" in x for x in f["stopped"]) and not [x for x in f["findings"] if x.person],
       "a firing that ended without a line: said, with when it was last heard of")
    err = w.write("logs/dashboard-job/launchd.err", "Traceback (most recent call last):\n  File x\nUnicodeDecodeError: 'utf-8' codec\n")
    os.utime(err, (at(0, "03:10").timestamp(),) * 2)
    ok(starts(w.calls(at(0)), "crash"), "the same with an exception in the firing's error log: a person at once")
    w.write("logs/dashboard-job/launchd.err", "KeyboardInterrupt\n")
    os.utime(err, (at(0, "03:10").timestamp(),) * 2)
    ok(not w.calls(at(0)), "stopped by hand is no crash")
    w.write("logs/dashboard-job/launchd.err", "UnicodeDecodeError: old\n")
    os.utime(err, (at(-3).timestamp(),) * 2)
    ok(not w.calls(at(0)), "an exception of an earlier night is not this one's")
    w.given = {"running": ["p1"]}
    ok(not any("left no result line" in x for x in w.facts(at(0, "02:40"))["stopped"]), "a sitting that runs now has no line yet and is not dead")
    w = Week(nr, files=2)
    w.launchd[LABEL] = False
    ok("agent:" + LABEL in w.calls(at(0, "01:00")), "launchd does not hold the shared firing: a person")
    w = Week(nr, files=2, own=True)
    w.launchd[LABEL + ".p1"] = False
    f = w.facts(at(0, "01:00"))
    ok(any(x.id == f"agent:{LABEL}.p1" and not x.person for x in f["findings"]), "a phone's own firing not installed: said, the shared one takes it")
    w = Week(nr, files=2, own=True)
    w.choice(at(0, "02:00"), None)
    c = w.calls(at(0))
    ok(starts(c, "firing") and "firing:p1" in c, "the own firing of a phone that never came")

    w = Week(nr, files=5, iphone=True, slots=("02:00", "05:30"))
    for d in range(2):
        w.night(d, f"r{d + 1}", hours=5)
    ok(not [i for i in w.calls(at(1)) if i.startswith("crowded")], "two mornings without a turn: not yet")
    for d in range(3):
        w.log("auto", at(d, "02:00"), "  p2           waiting    outside its window 05:00-08:00; a pending this week")
    w.night(2, "r3", hours=5)
    c = w.calls(at(2))
    ok("crowded:p2" in c and "3 of the last 7" in c["crowded:p2"].what,
       "a phone whose only firing time went by three times while another phone's sitting ran: a person")
    w.schedule["slots"].append({"at": "05:30", "device": "auto", "only": "p2"})
    w.launchd[LABEL + ".p2"], w.given = True, {"installed": {LABEL + ".p2": at(2, "08:00").timestamp()}}
    c = w.calls(at(2))
    ok(not [i for i in c if i.startswith("crowded")], "... and none once the phone has a timer of its own")
    ok("firing:p2" not in c, "a timer put in place at 08:00 was not due at 05:30")
    w = Week(nr, files=5, iphone=True, slots=("02:00", "05:30"))
    for d in range(3):
        w.night(d, f"r{d + 1}", hours=5)
        w.log("auto", at(d, "02:00"), "  p2           done       admitted")
    ok(not [i for i in w.calls(at(2)) if i.startswith("crowded")], "a phone with nothing left for the week misses no turn")

    w = Week(nr, files=2)
    w.schedule["devices"]["mac"] = {"platform": "mac", "display": "Mac", "identifier": "M", "queue": {"lane": "x", "mem_gb": 1}, "expected_hours": 1,
                                    "parts": [{"tag": t, "cells": f"matrices/mac-{t}.cells", "expected_hours": 1} for t in "ab"]}
    for t in "ab":
        w.write(f"matrices/mac-{t}.cells", "mac litert-lm m/a short-chat\n")
    w.night(5, "r1")
    ok(not [i for i in w.calls(at(4, "09:00")) if i.startswith("behind:mac")], "the computer's parts still have a firing each")
    ok([i for i in w.calls(at(5)) if i.startswith("behind:mac")], "more parts of the computer left than firings to queue them: behind")
    with mock.patch.object(nr, "retakes_waiting", lambda k: f"; {k}'s retakes wait"):
        told = {v[0]: v[2] for v in w.facts(at(4, "09:00"))["verdicts"]}
        ok(told["mac"].endswith("into the timing queue; mac's retakes wait") and not any("wait" in v for k, v in told.items() if k != "mac"),
           f"the computer's line says that its retakes wait ({told['mac']})")
    w.row("auto", at(5, "05:30"), at(5, "07:15"), "BUSY", "busy: mac")
    ok(any("the firing of 05:30 measured nothing: BUSY busy: mac" in x for x in w.facts(at(5))["stopped"]), "a firing that waited for a busy device and measured nothing stands in the sheet")

    w = Week(nr, files=2)
    w.schedule["slots"].append({"at": "03:00", "device": "auto", "only": "box", "weekday": "sat"})
    for d in range(6):
        w.choice(at(d, "02:00"), None, p1=("done", "admitted"))
    f = w.facts(at(4))
    ok(("box", "to come", "Sat 03-07 03:00") in f["verdicts"], "a computer with a day of its own: to come until that day")
    c = w.calls(at(5))
    ok(f"behind:box:{MON:%F}" in c and "no line at all" in c[f"behind:box:{MON:%F}"].what, "its day is over without a line: a person the same morning")
    w.row("box", at(5, "03:00"), at(5, "04:00"))
    ok(dict((k, v) for k, v, _ in w.facts(at(5))["verdicts"])["box"] == "done", "its ledger line says ok: done")


def gone_list_cases(nr):
    w = Week(nr, files=3)
    w.night(0, "r1")
    gone = "matrices/dashboard-text-v1-android-r3.cells"
    os.remove(os.path.join(w.root, gone))
    w.row("p1", at(1, "02:00"), at(1, "02:00"), "NO LIST", nr.job.gone_words([gone]), campaign="")
    w.night(1, "r2")
    f = w.facts(at(1))
    c = {x.id: x for x in f["findings"] if x.person}
    ok(starts(c, "list") and gone in c[f"list:{gone}"].what and "p1" in c[f"list:{gone}"].what and c[f"list:{gone}"].step.endswith(gone),
       "a list the schedule names is not in the checkout: a person the same morning, with the file")
    ok(any(gone in x for x in f["stopped"]) and dict(f["counts"])["nights without a hand, this week"].startswith("Phone 1 2 of 2")
       and any("firing shared 02:00: came" in x for x in f["should"]), "... its line in the ledger is no sitting and no lost night")
    w.write(gone, "android litert-lm m/r3 short-chat backend=cpu file=r3.litertlm runs=36\n")
    f = w.facts(at(1))
    ok(not [x for x in f["findings"] if x.person] and any(gone in x for x in f["stopped"]), "the file is back: nobody is called, the night's line stands in the sheet")
    os.remove(os.path.join(w.root, "matrices", "anchors.cells"))
    w.save()
    saved, sys.argv = sys.argv, ["dashboard_job.py", "auto", "--only", "p1", "--schedule", os.path.join(w.root, "ops/dashboard-v1/schedule.json")]
    w.schedule["slots"].append({"at": "02:00", "device": "auto", "only": "p1"})
    w.save()
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            rc = nr.job.main()
    finally:
        sys.argv = saved
    with open(os.path.join(w.root, "logs/dashboard-job/ledger.tsv")) as fh:
        last = fh.read().splitlines()[-1].split("\t")
    ok(rc == nr.job.EXIT_CONFIG and last[2] == "p1" and nr.NO_START in last[5] and "matrices/anchors.cells" in last[5],
       "the job itself with no anchors file: a line in the words that call a person")


def machine_cases(nr):
    """A machine of its own with two lists and two times a week: whether it is done says what the records hold, never the last line."""
    label = f"{LABEL}.pc"

    def world():
        w = Week(nr, files=1)
        for t in ("chat", "task"):
            w.write(f"matrices/pc-{t}.cells", "".join(f"windows litert-lm m/{t}{n} short-chat backend=cpu file=x.litertlm\n" for n in (1, 2)))
        w.schedule["devices"]["pc"] = {"platform": "windows", "display": "PC", "identifier": "PC", "expected_hours": 1, "files_at": "19:30", "release_by": "12:30",
                                       "parts": [{"tag": t, "cells": f"matrices/pc-{t}.cells", "expected_hours": 1} for t in ("chat", "task")]}
        w.schedule["slots"] += [{"at": "08:30", "device": "auto", "only": "pc", "weekday": d} for d in ("tue", "fri")]
        w.launchd[label] = True
        w.given["installed"] = {label: (MON - 9 * D).timestamp()}
        return w

    def measured(w, d, tag, left=(), **more):
        start, cells = at(d), f"matrices/pc-{tag}.cells"
        w.session("pc", tag, start, start + H, cells=cells, gate_deferred=[{"row": r, "verdict": "in use"} for r in left], **more)
        w.rows[-1].update(platform="windows", device="PC")
        w.row("pc", start, start + H, words=f"{2 - len(left)} of 2 rows")

    def says(w, now):
        f = w.facts(now)
        return next((v, words) for k, v, words in f["verdicts"] if k == "pc"), {x.id: x for x in f["findings"] if x.person and "pc" in x.id}

    w = world()
    w.row("pc", at(0, "19:30"), at(0, "19:33"), words="evening step: the files for Tue 03-03 08:30: 2 model files and 1 engine on the PC as registered")
    (v, words), calls = says(w, at(2, "08:45"))
    ok((v, words) == ("to come", "Fri 03-06 08:30: the lists chat, task"), f"only the look at the files the evening before: not measured ({v}: {words})")
    ok(list(says(w, at(1, "08:45"))[1]) == ["firing:pc"], "and the morning of the firing that never came a person is called")
    w.launchd[label] = False
    ok(f"agent:{label}" in says(w, at(0, "12:00"))[1], "a timer that is not loaded is told before the first time has passed")

    w = world()
    w.row("pc", at(1, "10:40"), at(1, "10:40"), words="too late to start at 10:40, the PC goes back at 12:30: nothing ran")
    (v, words), calls = says(w, at(2, "08:45"))
    ok(v == "to come" and words.startswith("Fri 03-06 08:30: the lists chat, task (last: OK: too late") and not calls, f"a firing that ended OK and measured nothing: to come ({words})")
    (v, words), calls = says(w, at(5, "08:45"))
    ok(v == "behind" and f"behind:pc:{MON:%F}" in calls and calls[f"behind:pc:{MON:%F}"].step.endswith("./bench dashboard-job pc"),
       f"both times over: behind, with the command that starts it at any hour ({words})")

    w = world()
    measured(w, 1, "task", left=["windows litert-lm m/task2 short-chat backend=cpu file=x.litertlm"])
    (v, words), _ = says(w, at(2, "08:45"))
    ok(v == "to come" and words.startswith("Fri 03-06 08:30: the list chat and 1 row that was left out"), f"what a list left out and the list that did not start are named ({words})")
    measured(w, 1, "chat")
    ok(says(w, at(2, "08:45"))[0][0] == "to come", "a row that was left out keeps the week open")

    w = world()     # a runner that counts its rows and names none: 20 of 23 is not done, neither before the next time nor after the last
    measured(w, 1, "task", cells_expected=2, cells_with_records=2)
    measured(w, 1, "chat", cells_expected=23, cells_with_records=20)
    (v, words), calls = says(w, at(2, "08:45"))
    ok(v == "to come" and words.startswith("Fri 03-06 08:30: 3 rows without a number") and not calls, f"rows without a number keep the week open ({words})")
    measured(w, 4, "chat", cells_expected=23, cells_with_records=20)
    ok(says(w, at(5, "08:45"))[0][0] == "behind", "and still after the week's last time")
    w = world()
    measured(w, 1, "task", cells_expected=2, cells_with_records=2)
    measured(w, 1, "chat", cells_expected=23, cells_with_records=20)
    measured(w, 4, "chat", cells_expected=23, cells_with_records=23)
    ok(says(w, at(5, "08:45"))[0][0] == "done", "a later run with every row closes it")

    w = world()
    w.given["running"] = ["pc"]
    said = says(w, at(1, "08:45"))
    ok(said == (("to come", "at work now; the week lacks the lists chat, task"), {}), f"while it is measured, nobody is called ({said})")
    w = world()
    for tag in ("chat", "task"):
        measured(w, 1, tag)
    ok(says(w, at(2, "08:45")) == (("done", "measured Tue 03-03"), {}), "both lists whole: done")
    w.row("pc", at(1, "09:50"), at(1, "09:55"), words="ok: 2 of 2 rows; the machine was not cleared for this list (held already exit 3)")
    ok(says(w, at(2, "08:45")) == (("done", "measured Tue 03-03; the machine was not cleared for this list (held already exit 3)"), {}),
       "a list beside other work is done, and the sheet says that the machine was not cleared")
    w = world()
    w.given["installed"] = {label: at(3).timestamp()}
    ok(not says(w, at(4, "08:00"))[1], "a time before the timer was put in place was not due")


def cause_cases(nr):
    w = Week(nr, files=4)
    w.night(0, "r1")
    w.night(1, verdict="TIMEOUT", words="ran past its time", hours=7)
    ok(not any("ran past" in x for x in w.facts(at(1))["stopped"]) and any("ran past" in x for x in w.facts(at(2))["stopped"]),
       "a sitting that ended after the morning's report stands in the next one")
    ok(any("ran past" in x for x in nr.build(w.schedule, at(3), nr.Probes(w.save()), at(1))["stopped"])
       and not any("ran past" in x for x in w.facts(at(3))["stopped"]), "two mornings without a report: the next one covers them")

    w = Week(nr, files=2)
    w.night(0, verdict="TIMEOUT", words="anchor phase timed out after 65 min")
    w.night(1, verdict="TIMEOUT", words="anchor phase timed out after 71 min")
    ok(not w.calls(at(1)), "the same cause twice: the job retries by itself")
    w.night(2, verdict="TIMEOUT", words="anchor phase timed out after 90 min")
    ok(starts(w.calls(at(2)), "repeat"), "the third time, other numbers in its words: a person")
    w = Week(nr, files=2)
    for d, words in enumerate(("anchor phase timed out", "phone hot", "storage")):
        w.night(d, verdict="ABORTED", words=words)
    ok(not [i for i in w.calls(at(2)) if i.startswith("repeat")], "three nights with three causes: no repeat")

    w = Week(nr, files=1)
    for d in range(3):
        w.choice(at(d, "02:00"), None, p1=("busy", "device held by pid 5 (other)"))
    ok("held:p1" not in w.calls(at(1)) and "held:p1" in w.calls(at(2)), "held by other work at three nights' firings in a row: a person, not before")
    w = Week(nr, files=2)
    for d in range(4):
        if d == 1:
            w.night(1, "r1")
        else:
            w.choice(at(d, "02:00"), None, p1=("busy", "device held by pid 5 (other)"))
    ok("held:p1" not in w.calls(at(3)), "a night that ran in between: not in a row")

    w = Week(nr, files=2)
    w.night(0, "r1", words="ok; skipped, side build not on the phone: dashboard-text-v1-android-r2.cells")
    c, (v, words) = w.calls(at(0)), w.verdict(at(0))
    ok(starts(c, "build") and v == "stopped" and "without a person never: r2" in words, "a run skipped for a side build the phone lacks: stopped, the first morning")
    w.night(1, "r2")
    ok(not w.calls(at(1)), "the build is back and the next sitting says nothing: the finding leaves by itself")

    own = "the phone's own build is not the pinned one (LiteRT-LM: v1 on the phone, v2 is the pin)"
    w = Week(nr, files=2)
    w.night(0, "r1", words=f"ok; skipped, {own}: dashboard-text-v1-android-r2.cells")
    w.row("p1", at(-1, "20:29"), at(-1, "20:40"), "DEVICE", "evening step: no room on the phone for r7: 16.4 GB free, needs 18.0 GB, evening 1", campaign="")
    f, (v, words) = {x.id: x for x in w.facts(at(0))["findings"]}, w.verdict(at(0))
    ok(f["build:p1"].what == f"p1: {own}, so dashboard-text-v1-android-r2.cells was left out; the next evening step tries again" and not f["build:p1"].person
       and v != "stopped" and "never" not in words, f"the phone's own build is another one and no evening step has tried to change it: said, no person ({f}; {v}, {words})")
    count = dict(w.facts(at(0))["counts"])["nights without a hand, this week"]
    ok(count.startswith("Phone 1 0 of 1"), f"a night that left a list out for it is no whole night ({count})")
    said = ("evening step: the phone's own builds are not the pinned ones, the next evening step tries again (LiteRT-LM: v1 on the phone, v2 is the pin; not "
            "changed: the files there are another person's): left out until they are: r2; by a person: ./bench setup android --replace")
    w.row("p1", at(-1, "20:30"), at(-1, "20:41"), "DEVICE", said, campaign="")
    c, (v, words) = w.calls(at(0)), w.verdict(at(0))
    ok(c["build:p1"].step == f"cd {w.root} && ./bench setup android --replace" and "2026-03-01-p1-evening.log" in c["build:p1"].then and v == "stopped"
       and "without a person never: r2" in words, f"the evening step could not change it: a person, with the command and where the reason is ({c}; {words})")
    w.night(1, "r2")
    ok("build:p1" not in {x.id for x in w.facts(at(1))["findings"]}, "the pinned build is there and the next sitting says nothing: the finding leaves by itself")
    from dashboard_job import flat_words
    unknown = ("unknown (on-device b13368 llama-cli with lib libggml-cpu.so; on-device b13642 llama-cli with lib libllama.so; unmatched in "
               "android/engine-pins.json)")
    own_2 = f"the phone's own build is not the pinned one ({flat_words('llama.cpp', unknown, 'b13642')})"
    w = Week(nr, files=2)
    w.night(0, "r1", words=f"ok; skipped, {own_2}: dashboard-text-v1-android-r2.cells")
    w.row("p1", at(-1, "20:30"), at(-1, "20:41"), "DEVICE", said.replace("LiteRT-LM: v1 on the phone, v2 is the pin", flat_words("llama.cpp", unknown, "b13642")), campaign="")
    c, (v, words), count = w.calls(at(0)), w.verdict(at(0)), dict(w.facts(at(0))["counts"])["nights without a hand, this week"]
    ok("(llama.cpp: unknown on the phone, b13642 is the pin), so dashboard-text-v1-android-r2.cells was left out" in c["build:p1"].what
       and words.rstrip(".").endswith("without a person never: r2") and count.startswith("Phone 1 0 of 1"),
       f"a build that no release has: the list is named all the same, and no other one ({c['build:p1'].what}; {words}; {count})")
    part = said.replace("v1 on the phone", "v2 without its litert_lm_main on the phone").replace("until they are: r2", "until they are: no list")
    found = {}
    for evenings in ((-1,), (-2, -1), (-3, -2)):
        w = Week(nr, files=2)
        w.night(-1, "r1")
        w.night(0, "r2")
        for day in evenings:
            w.row("p1", at(day, "20:30"), at(day, "20:41"), "DEVICE", part, campaign="")
        found[evenings] = {f.id: f for f in w.facts(at(0))["findings"]}.get("build:p1")
    f = found[-2, -1]
    ok(found[-1,] is None and found[-3, -2] is None and f.person and f.step == f"cd {w.root} && ./bench setup android --replace" and "v2 without its litert_lm_main on "
       "the phone, v2 is the pin; not changed: the files there are another person's" in f.what and "left out" not in f.what,
       f"the pinned build lacks a file and no list is left out: a person after the second evening that could not make it whole, not before and not after a good one ({found})")
    w = Week(nr, files=2)
    w.night(0, "r1", verdict="DEVICE", words=f"no part left to run now: r1: {own}; r2: {own}: nothing started")
    f = {x.id: x for x in w.facts(at(0))["findings"]}
    ok("so every list was left out" in f["build:p1"].what, f"a night in which no list could start for it says so ({f['build:p1'].what})")

    w = Week(nr, files=2)
    w.night(0, "r1", words="ok; a setting was not restored; next: by a person: ./bench phone-settings p1 --restore")
    c = w.calls(at(0))
    ok(starts(c, "person") and c["person:p1"].step == f"cd {w.root} && ./bench phone-settings p1 --restore", "a ledger line that asks for a person: its own words are the step")
    # a gap run's line (scripts/gap_fill.py) comes after the week's: the report says the same of the phone's week as without it
    end, cell = at(0, "02:00") + 3.5 * H, "gap: 1 cell (p1 llama.cpp m/x short-chat x.gguf -): "
    asks = "ok; a setting was not restored; next: by a person: ./bench phone-settings p1 --restore"
    wrong = []
    for words in ("ok", "ok; skipped, side build not on the phone: dashboard-text-v1-android-r2.cells", asks):
        got = {}
        for line in (None, ("OK", "gap: nothing run: no cell left for a gap run; every cell of the phone has a number or a reason"), ("OK", cell + "ok"),
                     ("TIMEOUT", cell + "stopped at 08:00"),
                     ("OK", f"gap: nothing run: the checkout {nr.STAYED}, where the week may have more lists: no network; the next firing asks again"),
                     ("CONFIG", "gap: stopped: RuntimeError: x; next: python3 scripts/gap_fill.py plan --device p1")):
            for minutes in (1, 50):
                w = Week(nr, files=2)
                w.night(0, "r1", words=words)
                if line:
                    w.row("p1", end + minutes * H / 60, end + (minutes + 9) * H / 60, *line)
                f = w.facts(at(0))
                said = [x for x in f["findings"] if x.id == "gap:p1"]
                broken = bool(line) and line[0] == "CONFIG"
                if len(said) != broken or broken and said[0].step != f"cd {w.root} && python3 scripts/gap_fill.py plan --device p1":
                    wrong.append((line, minutes, said))
                got[line, minutes] = (sorted((x.id, x.what) for x in f["findings"] if x not in said), f["verdicts"], f["stopped"],
                                      dict(f["counts"])["nights without a hand, this week"])
        other = {k: v for k, v in got.items() if v != got[None, 1]}
        ok(not other and bool(got[None, 1][0]) is (words != "ok"), f"a gap run's line after '{words[:60]}' changes nothing of it ({other})")
    ok(not wrong, f"a fault of the gap runs themselves is a call with its next command, and no other line of theirs is one ({wrong})")
    w = Week(nr, files=2)
    w.night(0, "r1")
    w.row("p1", at(0, "20:45") - 24 * H, at(0, "20:46") - 24 * H, "CONFIG", "gap: no file sent this evening: OSError: x; next: python3 scripts/gap_fill.py plan "
          "--device p1; the checkout stayed behind origin/main: no network")
    w.row("p1", end + H / 60, end + H / 6, "OK", "gap: nothing run: no cell has its files on the phone")
    c = w.calls(at(0))
    ok(list(c) == ["gap:p1"] and c["gap:p1"].step.endswith("plan --device p1"), f"the evening's fault is a call too, though the night's line is OK ({c})")
    w = Week(nr, files=2)
    w.night(0, "r1")
    w.row("p1", end + H / 60, end + H / 6, "OK", cell + asks)
    w.row("p1", end + H / 5, end + H / 4, "OK", "gap: nothing run: no cell left for a gap run")
    ok(starts(w.calls(at(0)), "person"), "a setting that a gap run did not put back: a person, also when a later line of the gap runs says nothing of it")
    w.night(1, "r2")
    ok(not w.calls(at(1)), "and the next line of the week, which says nothing of it, ends that")

    w = Week(nr, files=2)
    row, name = {}, w.night(0, "r1", posted=False)
    import dashboard_post
    with tempfile.TemporaryDirectory() as top, contextlib.redirect_stdout(io.StringIO()):
        os.makedirs(os.path.join(top, "ops"))
        with open(os.path.join(top, "ops", "local-paths.json"), "w") as fh:
            json.dump({"page_host": "h", "page_clone": "~/x/clone"}, fh)
        dashboard_post.leave_page(top, row)
    w.post(at(0, "05:45"), [name], **row)
    c = w.calls(at(0))
    ok(list(c) == ["page"] and "page_host_dir in ops/local-paths.json is missing" in c["page"].what and c["page"].step.endswith("ops/local-paths.json"),
       f"half of the page host's keys: a call with the key that is missing ({c})")

    w = Week(nr, files=2)
    w.night(0, verdict="CONFIG", words="no such cells file")
    ok(starts(w.calls(at(0)), "config"), "a sitting that could not run as set does not heal by itself: a person at once")
    w = Week(nr, files=2)
    w.night(0, verdict="CONFIG", words="results/raw/x holds a sitting already: a second one today takes --suffix")
    ok(not w.calls(at(0)), "a sitting that found the folder of one of the same day: tomorrow it runs")

    w = Week(nr, files=2)
    w.night(0, "r1")
    w.log("p1", at(0, "03:00"), "storage: not probeable; a full container fails a cell with 'No space left on device'")
    ok(not w.calls(at(0)), "the job's own note about a full phone is no sign of one")
    w.log("p1", at(0, "03:00"), "RUN_FAIL load: No space left on device")
    ok(starts(w.calls(at(0)), "sign"), "no space on the phone inside a sitting the ledger calls ok: a person")

    w = Week(nr, files=2)
    w.schedule["devices"]["lab"] = {"platform": "ddp", "display": "Lab", "identifier": "LAB", "cells": "matrices/lab.cells", "interval_days": 6}
    w.night(0, "r1")
    w.session("lab", "x", at(0, "05:40"), at(0, "06:00"), admitted=False, ddp={"sessions": ["s"]})
    c = w.calls(at(0))
    ok(starts(c, "ddp") and dict((k, v) for k, v, _ in w.facts(at(0))["verdicts"])["lab"] == "stopped", "a lab sitting that ran and was not admitted waits for a person")


def main_cases(nr):
    w = Week(nr, files=3)
    a = w.night(0, "r1", main=False, posted=False)
    w.post(at(0, "05:32"), [a], check="s=HOLD", push="", note="post check (rules: prefill-drop): x")
    c = w.calls(at(0))
    ok(starts(c, "unposted") and "held by the session check: prefill-drop" in list(c)[0] and list(c.values())[0].step == f"no command: look at {w.root}/results/raw/{a}/REVIEW.md"
       and list(c.values())[0].then.endswith(f"cd {w.root} && python3 scripts/dashboard_post.py results/raw/{a}"),
       "a sitting the ledger calls ok and the session check holds: a person, with the rule, the file to read and the command after it")
    held = w.posts.pop()
    ok(not w.calls(at(0, "06:00")) and starts(w.calls(at(0)), "unposted"), "without a post line: not before the post must be over, then named")
    w.posts.append(held)
    first, state = nr.to_call(list(c.values()), {}, at(0))
    b = w.night(1, "r2", main=False, posted=False)
    w.post(at(1, "05:32"), [b], check="s=HOLD", push="", note="post check (rules: prefill-drop): x")
    ok(len(nr.to_call(list(w.calls(at(1)).values()), state, at(1))[0]) == 1, "one more sitting held by the same rule is told again")
    w.night(2, "r1")
    ok(a not in " ".join(x.what for x in w.calls(at(2)).values()), "measured again and on main: the held one is no loss any more")
    args = lambda: (w.schedule, at(2), nr.load_sessions(MON), nr.ledger_rows(MON, at(2)), nr.post_rows(MON, at(2)))     # noqa: E731
    held = nr.held_now(*args(), nr.Probes(w.save()), nr.choices(MON, at(2)))[0]
    ok([(x["device"], x["what"], x["person"]) for x in held] == [("p1", b, True)], "held_now lists what is held back, for whoever asks")

    told = []

    def kept(entries, listed):
        """The post's own list (held_rows.py) in the place of this checkout's."""
        return mock.patch.object(nr, "held_rows", mock.Mock(load=lambda top: entries, listing=lambda top, now: listed, release_findings=lambda top, now, cut: told.append(cut) or []))
    row = {"id": "x-row", "device": "p1", "what": "litert-lm-cpu m/r2 short-chat of r1", "why": "prompt speed far below its last run", "since": stamp(at(1)),
           "next": "measured again at the device's next sitting", "person": False, "step": ""}
    with kept([{"id": "x-row", "kind": "row", "status": "again"}], [row]):
        held = nr.held_now(*args(), nr.Probes(w.save()), nr.choices(MON, at(2)))[0]
        ok([x["what"] for x in held] == [row["what"], b], "the post's own list of held rows is read, and a held sitting it does not name is still said")
        f = w.facts(at(2))
        ok(not [x for x in f["findings"] if x.person and row["what"] in x.what] and any("measured again at the device's next sitting" in x for x in f["stopped"]),
           "a row that is measured again by itself: in the sheet, nobody is called")
        ok(told[-1] is not None and told[-1] <= at(1, "08:30"), f"what runs found about a release is asked for since the last sheet ({told})")
    whole = dict(row, id="x", what=b, why="the anchor failed", person=True, step="python3 scripts/dashboard_post.py " + b)
    with kept([{"id": "x", "kind": "sitting", "status": "person", "dirs": [b]}], [whole]):
        c = w.calls(at(2))
        ok(starts(c, "unposted") and "the anchor failed" in list(c)[0], "a sitting the list names stands there once, with the list's words and step")
    with kept([{"id": "x", "kind": "sitting", "status": "back", "dirs": [b]}], []):
        ok(not w.calls(at(2)), "a person kept it back for good: no more said")
    with mock.patch.object(nr, "held_rows", mock.Mock(load=mock.Mock(side_effect=ValueError("broken")), STATE_REL="logs/dashboard-job/held-rows.json")):
        try:
            c = w.calls(at(2))
        except ValueError:
            c = {}
        ok(starts(c, "input", "unposted") and "input:logs/dashboard-job/held-rows.json" in c, "the list cannot be read: it is named, and the HOLD lines are read")

    w = Week(nr, files=2)
    t = at(0, "02:00")
    w.choice(t)
    w.row("p1", t, at(0, "07:00"), "TIMEOUT", "timeout")
    w.session("p1", "anchor", t, at(0, "02:10"), phase="anchor", main=False)
    w.session("p1", "r1", at(0, "02:15"), at(0, "05:00"), main=False)
    c = [x for i, x in w.calls(at(0)).items() if i.startswith("unposted")]
    ok(len(c) == 1 and "never handed to the post: its sitting ended TIMEOUT" in c[0].what and "p1-anchor-android results/raw/2026-03-02-dashboard-v1-p1-r1" in c[0].step,
       "captured in a sitting that ended otherwise: never handed to the post; the command names the anchor too")

    w = Week(nr, files=5)
    state = {}
    for d in range(2):
        n = w.night(d, f"r{d + 1}", main=False, posted=False)
        w.post(at(d, "05:32"), [n], push=f"push refused: origin/main 0{d} is not an ancestor (rebase first — a person)")
        new, state = nr.to_call(list(w.calls(at(d)).values()), state, at(d))
        ok(len(new) == 1 - d, ("a push that was refused: a person" if d == 0 else "every later push stands behind it: told once"))
    w = Week(nr, files=5)
    state = {}
    for d, note in enumerate(("held: not committed: the pre-push check stops it: check x: 6 line(s) (2 KB) failed",
                              "held: 1a2b3c4d is off main again: the pre-push check stops it: check x: 9 line(s) (3 KB) failed")):
        n = w.night(d, f"r{d + 1}", main=False, posted=False)
        w.post(at(d, "05:32"), [n], push="", note=note)
        c = [x for i, x in w.calls(at(d)).items() if i.startswith("unposted")]
        ok(len(c) == 1 and "not pushed: the pre-push check stops it: check x: line failed" in c[0].what and n in c[0].what
           and c[0].step.endswith("/REVIEW.md") and "dashboard_post.py results/raw/" in c[0].then, "stopped by the check before the push: a person, with the file that holds its words")
        new, state = nr.to_call(list(w.calls(at(d)).values()), state, at(d))
        ok(len(new) == 1 - d, "called" if d == 0 else "the next sitting stopped for the same cause: named, no second call")
    w = Week(nr, files=3)
    held = w.night(0, "r1", main=False, posted=False)
    w.post(at(0, "05:32"), [held], push="pushed abc")
    w.write(f"results/raw/{held}/REVIEW.md", "the phone was charging\n")
    said = [x for x in w.facts(at(0))["stopped"] if held in x]
    calls = w.calls(at(0))
    ok(len(said) == 1 and f"held since its commit: REVIEW.md in {held}" in said[0] and starts(calls, "unposted")
       and any(f"results/raw/{held}/REVIEW.md" in c.step and "take it away" in c.then and "push the commit" not in c.then for c in calls.values()),
       f"a sitting that a person holds since its commit is that person's, and nobody is told to push it ({said}; {[(c.step, c.then) for c in calls.values()]})")
    w = Week(nr, files=3)
    held, waits = w.night(0, "r1", main=False, posted=False), w.night(1, "r2", main=False, posted=False)
    w.post(at(1, "05:32"), [waits], push=f"not pushed: held since their commit (REVIEW.md in {held}): {held}, {waits}")
    w.write(f"results/raw/{held}/REVIEW.md", "the phone was charging\n")
    said = [x for x in w.facts(at(1))["stopped"] if waits in x.split(";")[0]]
    calls = [c for c in w.calls(at(1)).values() if waits in c.then]
    ok(len(said) == 1 and f"held since its commit: REVIEW.md in {held}" in said[0] and len(calls) == 1 and f"results/raw/{held}/REVIEW.md" in calls[0].step
       and "push the commit" not in calls[0].then, f"and so is a list that stays with it ({said}; {[(c.step, c.then) for c in calls]})")
    w = Week(nr, files=2)
    w.night(0, "r1")
    w.session("p1", "trial", at(0, "10:00"), at(0, "11:00"), main=False, cells="matrices/other.cells")
    f = w.facts(at(0, "18:00"))
    ok(not [x for x in f["findings"] if x.person] and any("a sitting by hand" in x for x in f["stopped"]), "a sitting by hand of another list: said, nobody is called")
    n = w.session("p1", "trial2", at(0, "12:00"), at(0, "13:00"), main=False, cells="matrices/other.cells")
    w.post(at(0, "13:05"), [n], push="push refused: main and origin/main stand apart (a person)")
    ok(starts(w.calls(at(0, "18:00")), "unposted"), "the same handed to the post and not pushed: a person")
    w.posts[-1].update(check="s=HOLD", push_bench="", note="post check (rules: protocol-off): x")
    f = w.facts(at(0, "18:00"))
    ok(not [x for x in f["findings"] if x.person] and any("trial2-android, held by the session check: protocol-off; next: whoever ran it by hand" in x for x in f["stopped"]),
       "the same held by the session check: whoever ran it was there, so the sheet shows it and nobody is called")
    said = "no llama.cpp launch on {} named its CPU part: the look into the running program does not work there"
    w.post(at(0, "14:00"), ["one-android"], note=f"scrub 2 files; {said.format('Pixel 9x')}; pushed")
    w.post(at(0, "15:00"), ["two-android", "three-android"], note=said.format("Pixel 9x"))
    f = w.calls(at(0, "18:00"))
    ok([(k, x.what, x.print) for k, x in f.items() if k.startswith("cpu-part:")] == [("cpu-part:Pixel 9x", said.format("Pixel 9x"), "Pixel 9x")]
       and f["cpu-part:Pixel 9x"].step.endswith("results/raw/two-android/app-path-android"),
       "no launch of a phone named its CPU part, in two posts: one call, with the session check's sentence and the newest folder")
    w.posts = w.posts[:-2]
    ok(starts(w.calls(at(0, "18:00"))), "and none without that sentence")
    w.given = {"on_main": None}
    f = w.facts(at(0))
    ok(any(x.id == "unread:main" for x in f["findings"]) and not [x for x in f["findings"] if x.person], "origin/main unreadable: said as not known")

    w = Week(nr, files=2)
    w.night(0, "r1")
    epoch = at(0, "05:30").timestamp()
    w.post(at(0, "05:40"), ["x"], page="build 0 1s; render_check 1 80s — FAIL render_check")
    w.given = {"page_at": epoch - 3600, "main_at": epoch}
    c = w.calls(at(0))
    ok(starts(c, "page") and "render_check" in c["page"].what and "--page-again" in c["page"].step, "a page check that failed: the page stays old until a person looks")
    w.post(at(0, "05:50"), ["x"], page="build 0 1s; render_check 0 80s", page_commit="abc")
    ok(not w.calls(at(0)), "the next post built it: gone")
    w.given = {"page_at": epoch - 30 * 3600, "main_at": epoch}
    ok(starts(w.calls(at(0)), "page"), "a page more than a day older than the records on main, for whatever reason")
    own = os.path.join(w.root, "ops/autopilot/switch.local.json")
    before = open(own, encoding="utf-8").read() if os.path.exists(own) else None
    for sw, said in (({"push_page": False, "publish": False}, "(push_page and publish in"), ({"push_page": True, "publish": False}, "(publish in")):
        w.write("ops/autopilot/switch.local.json", json.dumps({"push_bench": True, **sw}))
        ok(any("the page is switched off here " + said in x for x in w.facts(at(0))["pages"]) and not w.calls(at(0)), f"the same with the page switched off {said[:-3]}): one plain line, nobody is called")
    kept, w.posts[:] = list(w.posts), []
    for more in ({"page": "FAIL 3 cells without a number"}, {"page": "build 0 3s; regression 1 2s", "publish": "not published (regression comparison did not establish a match)"}, {"note": "page held: timed out waiting for the page checkout lock (pid 1)"}):
        w.posts[:] = []
        w.post(at(0, "05:31"), [], check="", push="", **more)
        ok(starts(w.calls(at(0)), "page"), f"... but a page that a post could not build or check is a person's all the same ({list(more.values())[-1][:30]})")
    w.posts[:] = kept
    w.write("ops/autopilot/switch.local.json", before) if before else os.remove(own)
    w.given = {}
    ok(any("page's own job: not installed yet" in x for x in w.facts(at(0))["pages"]) and not w.calls(at(0)), "no state of the page's own job: not installed yet, no alarm")

    def page_state(ran, trouble=None):
        w.write("logs/dashboard-job/page-job.json", json.dumps({"at": int(ran.timestamp()), "trouble": trouble}))
        return w.calls(at(0))
    ok(not page_state(at(0, "08:20")), "it ran ten minutes ago")
    c = page_state(at(0, "04:00"))
    ok(starts(c, "page") and "does not run: its last run was 03-02 04:00" in c["page"].what, "its last run is more than four hours old: it does not run")
    ok(not page_state(at(0, "08:20"), {"why": "render_check failed", "since": int(at(0, "06:00").timestamp())}), "held for two hours: it tries again by itself")
    c = page_state(at(0, "08:20"), {"why": "render_check failed", "since": int(at(0, "03:00").timestamp())})
    ok(starts(c, "page") and "stuck since 03-02 03:00: render_check failed" in c["page"].what and "--again" in c["page"].step, "held for more than four hours: stuck, with its reason and the step")


def switch_cases(nr):
    """What was measured and does not leave this computer looks like a good night: said first."""
    own, off = "ops/autopilot/switch.local.json", "would push bench 0a1b2c3d..4e5f6a7b (1 commit)"
    w = Week(nr, files=5)
    w.night(0, "r1")
    ok(not w.calls(at(0)), "the push on in the committed file, as today: no file of its own is asked for")
    w.write("ops/autopilot/switch.json", '{"push_bench": false}')
    w.ledger, kept = [], w.ledger
    ok(not [i for i in w.calls(at(0)) if i.startswith("switch")], "a clone that measured nothing: nothing to send out")
    w.ledger = kept
    n = w.night(1, "r2", main=False, posted=False)
    w.post(at(1, "05:33"), [n], push=off)
    f, c = w.facts(at(1)), w.calls(at(1))
    name = os.path.basename(w.root)
    x = c.get(f"switch:{name}")
    ok(starts(c, "switch") and f"measured, not sent out: the checkout {name} has no switch.local.json" in x.what and n in x.what,
       "no switch.local.json: one finding with the checkout's name and what waits")
    ok(x.step.endswith(f"> {w.root}/{own}") and f"dashboard_post.py results/raw/{n}" in x.then, "with the command that puts the file in place, then the post of what waits")
    w.launchd[LABEL] = False
    g = w.facts(at(1))["findings"]
    w.launchd[LABEL] = True
    ok(len(g) > 1 and g[0].id == x.id and "measured and not on main: 1 session" in f["head"], "it stands before every other finding, and in the night's own line")
    ok("Phone 1 1 of 2" in f["first"], "and the night is no good night")
    step = x.step
    ok(subprocess.run(["/bin/sh", "-c", step]).returncode == 0 and nr.switch_state(w.root) == ({"push_bench": True, "push_page": True, "publish": True}, None, False),
       "that command, run as printed, puts the switches on")
    w.write(own, '{"push_bench": false}')
    ok(subprocess.run(["/bin/sh", "-c", step]).returncode == 0 and nr.switch_state(w.root)[0]["push_bench"] is False, "a file that is there already stays as it is")
    f = w.facts(at(1))
    ok(not [x for x in f["findings"] if x.person] and "measured and not on main: 1 session" in f["head"] and any("its owner left the push off" in x for x in f["stopped"])
       and "Phone 1 1 of 2" in f["first"], "its owner left the push off in the file: said in the night's own line, nobody is called")
    w.write(own, '{\n  "push_bench": false,\n  "push_page": false\n}\n')
    late = at(1, "14:00")
    x = w.calls(late)[f"switch:{name}:off"]
    ok("the push of the checkout" in x.what and "is switched off, and 1 captured session waits there since" in x.what and n in x.what and f"dashboard_post.py results/raw/{n}" in x.then,
       "what was measured waits for more than six hours: a person")
    said = lambda: [s for s in w.facts(late)["parts"] if s.startswith("p1 r2: ")]       # noqa: E731
    ok(len(said()) == 1 and said()[0].endswith("not on main yet; next: a person: the push of this checkout first"), "and its own line does not say that a post is at work")
    ok(not nr.to_call([x], nr.to_call([x], {}, late)[1], at(2))[0], "told once")
    w.write("ops/local-paths.json", json.dumps({"switch_place": "bash place.sh", "switch_back": "bash back.sh"}))
    y = w.calls(late)[f"switch:{name}:off"]
    ok(y.step == "bash back.sh" and y.then.startswith(f"if the push is still off after it: {x.step}; then ") and f"dashboard_post.py results/raw/{n}" in y.then,
       "a computer with a way back of its own: that one first, the bare switch after it")
    w.write("ops/local-paths.json", "{}")
    ok(subprocess.run(["/bin/sh", "-c", x.step]).returncode == 0 and json.load(open(os.path.join(w.root, own))) == {"push_bench": True, "push_page": False}
       and f"switch:{name}:off" not in w.calls(late), "that command, run as printed, switches the push on and nothing else")
    ok(sorted(os.listdir(os.path.join(w.root, "ops", "autopilot"))) == ["switch.json", "switch.local.json"], "and leaves no other file")
    w.write(own, '{"push_page": true}')
    ok(w.calls(late)[f"switch:{name}:off"].step == f"no command: look at {w.root}/{own}", "off by the committed file alone: the file to look at")
    w.write("ops/local-paths.json", json.dumps({"switch_place": "bash place.sh"}))
    os.remove(os.path.join(w.root, own))
    ok(any(s.startswith("p1 r2: ") and s.endswith("next: a person: the push of this checkout first") for s in w.facts(at(1))["parts"]), "nor when the file is missing")
    ok(w.calls(at(1))[f"switch:{name}"].step == "bash place.sh", "a computer with a command of its own for it: that one is named")
    w.write("ops/local-paths.json", "{}")
    w.write(own, '{"push_bench": true, "pusch": true}')
    with mock.patch.object(nr, "switches", mock.Mock(not_sent=lambda path: "not sent out: switch.local.json is not valid (unknown key pusch): everything is off")):
        ok("is not valid" in getattr(w.calls(at(1)).get(f"switch:{name}"), "what", ""), "what scripts/switches.py calls not valid is not valid here too")
    w.write(own, "{push_bench: true}")
    ok("is not valid" in getattr(w.calls(at(1)).get(f"switch:{name}"), "what", ""), "a file that cannot be read turns everything off: said")
    w.write(own, '{"push_bench": true}')
    w.posts[-1].update(push_bench="", note="not sent out: this checkout has no switch.local.json")
    ok(list(w.calls(at(1)))[0].startswith("unposted:not sent out"), "the job's own words for it, from the night before the file was put there")

    w = Week(nr, files=5)
    n = w.night(0, "r1", main=False, posted=False)
    w.post(at(0, "05:33"), [n], push="pushed bench 0a1b2c3d..4e5f6a7b (1 commit)")
    c = w.calls(at(0))
    ok(starts(c, "unposted") and "main does not have it" in list(c)[0], "its post says pushed and main does not have it: a person")
    w.posts[-1].update(push_bench="", note="")
    ok(starts(w.calls(at(0)), "unposted"), "a post that says nothing at all: a person")
    w = Week(nr, files=5)
    n = w.night(0, "r1")
    w.posts[-1].update(note=f"marked, not held: {n}: too-few-passes: a cell: 1 passes after a launch's first one, a number needs 3; pushed bench")
    f = w.facts(at(0))
    ok(f"marked by the session check, not held for it: {n}: too-few-passes: a cell: 1 passes after a launch's first one, a number needs 3" in f["pages"]
       and not [x for x in f["findings"] if x.person], f"what the session check only marks is said, and nobody is called ({f['pages']})")
    w = Week(nr, files=5)
    w.night(0, "r1")
    t = at(1, "02:00")
    w.choice(t)
    w.row("p1", t, t + 3 * H)
    old = w.session("p1", "old", t + 0.1 * H, t + 2.9 * H, main=False, cells="matrices/list-of-last-week.cells")
    c = w.calls(at(1))
    ok(starts(c, "unposted") and old in list(c.values())[0].what, "a firing measured a list the schedule no longer names, and nothing posted it: a person")

    w = Week(nr, files=5)
    w.night(0, "r1")
    other = os.path.join(w.root, "elsewhere", "bench-two")
    w.write("ops/local-paths.json", json.dumps({"checkouts": [other]}))
    ok(not w.calls(at(0)), "another checkout that measured nothing yet")
    head = open(os.path.join(w.root, "logs/dashboard-job/ledger.tsv")).readline()
    w.write("elsewhere/bench-two/logs/dashboard-job/ledger.tsv", head + "\t".join(
        [stamp(at(0, "03:00")), stamp(at(0, "04:00")), "mac", "x", "OK", "ok", "0", "60", "1"]) + "\n")
    w.write("elsewhere/bench-two/ops/autopilot/switch.json", '{"push_bench": false}')
    w.write("elsewhere/bench-two/results/raw/2026-03-02-dashboard-v1-mac-x-mac/SESSION.json", json.dumps(
        {"phase": "payload", "cells": "matrices/x.cells", "device_key": "mac", "started": stamp(at(0, "03:05")), "ended": stamp(at(0, "03:55")), "admitted": True}))
    c = w.calls(at(0))
    x = c.get("switch:bench-two", nr.Finding("", False, "", "", ""))
    ok("the checkout bench-two has no switch.local.json" in x.what and other in x.step, "another checkout that measures and has no file: named")
    ok(any(i.startswith("unposted:") and "bench-two" in i and "2026-03-02-dashboard-v1-mac-x-mac" in x.what for i, x in c.items()), "and what it measured and never posted is named with it")
    w.write("elsewhere/bench-two/results/raw/2026-03-02-dashboard-v1-p1-trial-android/SESSION.json", json.dumps(
        {"phase": "payload", "cells": "matrices/x.cells", "device_key": "p1", "started": stamp(at(0, "03:05")), "ended": stamp(at(0, "03:55")), "admitted": True}))
    f = w.facts(at(0))
    ok(not [x for x in f["findings"] if "p1-trial" in x.what] and any("p1-trial-android: a sitting by hand in bench-two" in x for x in f["stopped"]),
       "a phone measured from there was started by hand: in the sheet, nobody is called")
    w.main["2026-03-02-dashboard-v1-mac-x-mac"] = 1
    w.write("elsewhere/bench-two/" + own, '{"push_bench": true}')
    ok(not w.calls(at(0)), "on main and the file there: nothing")


def release_cases(nr):
    w = Week(nr, files=2)
    w.night(0, "r1")
    repo = nr.RELEASES[0]
    w.given = {"releases": {repo: {"tag": "v0.2.1", "at": at(0, "08:00").timestamp()}}}
    ok(not w.calls(at(0)), "a release half an hour old: not yet")
    w.given = {"releases": {repo: {"tag": "v0.2.1", "at": at(-2).timestamp()}}}
    ok(starts(w.calls(at(0)), "release"), "a release nobody's step picked up in a day: a person")
    w.write("ops/beside-pins.json", '{"x": "v0.2.10"}')
    ok(starts(w.calls(at(0)), "release"), "a pin of another version that begins the same does not count")
    w.write("ops/beside-pins.json", '{"x": "v0.2.1"}')
    ok(not w.calls(at(0)), "picked up by a pin")
    os.remove(os.path.join(w.root, "ops/beside-pins.json"))
    w.given["pins"] = "x v0.2.1"
    ok(not w.calls(at(0)), "picked up by a pin on origin/main that this checkout does not have yet")
    del w.given["pins"]
    os.makedirs(os.path.join(w.root, "logs", "releases", "litert-lm-v0.2.1"))
    ok(not w.calls(at(0)), "picked up by the release's own folder")
    shutil.rmtree(os.path.join(w.root, "logs", "releases"))
    w.rows[0]["engine_version"] = "v0.2.1"
    ok(not w.calls(at(0)), "already measured")
    w.given = {}
    req = os.path.join(w.root, "requests", "x-v9")
    w.write("ops/local-paths.json", json.dumps({"version_requests": os.path.dirname(req)}))
    w.write("requests/x-v9/REQUEST.json", "{}")
    ok(starts(w.calls(at(0)), "request"), "a request that waits for a person's word")
    w.write("requests/x-v9/WORD.json", "{}")
    ok(not w.calls(at(0)), "the word is there")
    shutil.rmtree(os.path.dirname(req))


def for_ever_cases(nr):
    """What goes on night after night and looks each morning as if it were about to come."""
    # a computer's last part stands in its timing queue from Friday on and never runs
    w = Week(nr, files=2)
    w.schedule["devices"]["mac"] = {"platform": "mac", "display": "Mac", "identifier": "M", "queue": {"lane": "x", "mem_gb": 1}, "expected_hours": 1,
                                    "parts": [{"tag": t, "cells": f"matrices/mac-{t}.cells", "expected_hours": 1} for t in "ab"]}
    for t in "ab":
        w.write(f"matrices/mac-{t}.cells", "mac litert-lm m/a short-chat\n")
    w.night(0, "r1")
    w.night(1, "r2")
    for d in range(2, 8):
        w.choice(at(d, "02:00"), None, p1=("done", "admitted"))
    w.session("mac", "a", at(2, "10:00"), at(2, "11:00"), cells="matrices/mac-a.cells")
    w.rows[-1].update(platform="mac", device="M")
    for d in range(4, 7):
        w.log("auto", at(d, "02:00") + datetime.timedelta(seconds=9), "queue: mac: " + ("entered the timing queue: x-1" if d == 4 else "x-1 is in the timing queue already"))
    ok(w.verdict(at(4), "mac")[0] == "to come" and not [i for i in w.calls(at(4)) if "mac" in i], "Friday, it entered the queue in the night: to come")
    ok(not [i for i in w.calls(at(5)) if "mac" in i], "Saturday, one firing of the week is left: not yet")
    c = w.calls(at(6))
    ok(w.verdict(at(6), "mac")[0] == "behind" and f"behind:mac:{MON:%F}" in c and "one waits in the timing queue since Fri 03-06 02:00" in c[f"behind:mac:{MON:%F}"].what
       and c[f"behind:mac:{MON:%F}"].step.endswith("./bench dashboard-job mac --part b"), "Sunday, after the last firing: behind, a person, since when it waits and the command")
    ok(any(x.startswith("last week ended without: mac b") for x in w.facts(at(7))["stopped"]), "Monday: the week before ended without it")
    w.given = {"running": ["mac"]}
    ok(w.verdict(at(6), "mac")[0] == "to come", "it runs at last: to come")

    # a unit of the Developer Device Platform whose sittings end badly night after night
    for verdict, words in (("DEVICE", "m1q-36: no unit was given within 60 min"), ("TIMEOUT", "timeout")):
        w = Week(nr, files=9)
        w.schedule["devices"]["lab"] = {"platform": "ddp", "display": "Lab", "identifier": "LAB", "ddp_id": "m1q-36", "cells": "matrices/lab.cells", "interval_days": 6}
        for d in range(3):
            w.night(d, f"r{d + 1}")
            w.row("lab", at(d, "05:40"), at(d, "06:40"), verdict, words)
        ok(not [i for i in w.calls(at(1)) if i.startswith("repeat")], f"a lab sitting that ended {verdict} twice: not yet")
        ok([x.what for i, x in w.calls(at(2)).items() if i.startswith("repeat") and "ended 3 sittings in 7 days (lab 03-02, lab 03-03, lab 03-04)" in x.what], "three times: a person")

    # a sitting that hangs: its program lives and holds the phone, for days
    w = Week(nr, files=5)
    w.night(0, "r1")
    w.choice(at(1, "02:00"))
    w.log("p1", at(1, "02:40"), "round 1")
    w.given = {"running": ["p1"], "phones": {"p1": {"state": "device", "free_gb": 100, "hold": {"script": "edge-llm-bench/scripts/dashboard_job.py", "pid": 7, "started": stamp(at(1, "02:00"))}}}}
    for d in (2, 3):
        c = w.calls(at(d))
        ok("hold:p1" in c and "since 2026-03-03 02:00" in c["hold:p1"].what, f"a sitting that hangs since the night before last ({at(d):%a}): a person, each morning it is asked")


def own_turn_cases(nr):
    """A computer with days of its own: its firing may wait for hours for its turn, and the week's last one is on Sunday."""
    with mock.patch.dict(nr.job.PLATFORM_TOKEN, {"linux": "linux"}), mock.patch.dict(nr.job.CSV_PLATFORM, {"linux": "linux"}):      # also in a job that has none yet
        own_turns(nr)


def own_turns(nr):
    def week(*lines):
        """Friday's and Sunday's firing at 05:30; `lines`: (day, end, verdict, words) of the ledger."""
        w = Week(nr, files=2)
        w.schedule["devices"]["c1"] = {"platform": "linux", "display": "Computer 1", "identifier": "C1", "wait_minutes": 240, "measure": {"minutes": 120},
                                       "parts": [{"tag": "cpu", "cells": "matrices/c1.cells", "expected_hours": 2}]}
        w.write("matrices/c1.cells", "linux litert-lm m/x short-chat backend=cpu file=x.litertlm\n")
        w.schedule["slots"] += [{"at": "05:30", "device": "auto", "only": "c1", "weekday": x} for x in ("fri", "sun")]
        w.night(0, "r1")
        w.night(1, "r2")
        for d, end, verdict, words in lines:
            w.row("c1", at(d, "05:30"), at(d, end), verdict, words)
            if verdict == "OK":
                w.session("c1", "cpu", at(d, "05:30"), at(d, end), cells="matrices/c1.cells")
                w.rows[-1].update(platform="linux", device="C1")
        return w
    mine = lambda w, now: [x.what for i, x in w.calls(now).items() if i.startswith("behind:c1")]       # noqa: E731
    fri = (4, "09:31", "BUSY", "the queue did not give the machine within 240 minutes")
    w = week(fri)
    ok(w.verdict(at(4), "c1")[0] == "to come" and "has time until 13:30" in w.verdict(at(4), "c1")[1] and not mine(w, at(4)), "Friday 08:30, the firing of 05:30 still waits for its turn: to come")
    ok(w.verdict(at(5), "c1")[0] == "to come" and "Sun 03-08 05:30" in w.verdict(at(5), "c1")[1], "Saturday, after a failed Friday: Sunday is to come")
    ok(w.verdict(at(6), "c1")[0] == "to come" and not mine(w, at(6)), "Sunday 08:30, the week's last firing still waits: nobody is called")
    ok(len(mine(w, at(6, "14:00"))) == 1, "Sunday 14:00, its time is over and it left no line: a person")
    w = week(fri, (6, "09:20", "OK", "ok"))
    ok(not mine(w, at(6)) and w.verdict(at(6, "12:00"), "c1")[0] == "done" and not mine(w, at(7)), "Sunday's firing measures from 07:20 on: no call on Sunday, none on Monday")
    w = week(fri, (6, "09:31", "BUSY", "the queue did not give the machine within 240 minutes"))
    c = {x.id: x for x in w.calls(at(7)).values()}.get(f"behind:c1:{MON:%F}")
    ok(c and "last week ended and it was not measured (BUSY: the queue did not give" in c.what and c.step.endswith("./bench dashboard-job c1"), "Sunday's firing failed after the sheet: a person on Monday")
    first, state = nr.to_call([c], {}, at(7))
    again = [x for i, x in w.calls(at(8)).items() if i.startswith("behind:c1")]
    ok(first and again and not nr.to_call(again, state, at(8))[0], "told once: on Tuesday it still stands and makes no second call")
    ok(not mine(w, at(11, "05:31")), "not any more when the new week's first firing is due")
    ok(not mine(week(), at(7)), "no trace of a firing in the week before (the schedule had none yet): nothing")
    w = week()
    w.given = {"installed": {LABEL + ".c1": at(-3).timestamp()}}
    ok(len(mine(w, at(7))) == 1 and "(no line at all)" in mine(w, at(7))[0], "its timer was in place and it left no line in the whole week: a person")
    w.given = {"installed": {LABEL + ".c1": at(6, "12:00").timestamp()}}
    ok(not mine(w, at(7)), "its timer was put in place after the week's last turn: nothing")
    w = week((4, "07:00", "OK", "ok"), (6, "05:31", "ABORTED", "x"))
    ok(w.verdict(at(6, "12:00"), "c1")[0] == "done" and not mine(w, at(7)), "measured on Friday, whatever came on Sunday: done")


def too_long_cases(nr):
    """A list that takes longer than any firing of its phone has."""
    long = lambda w, now: {i: x for i, x in w.calls(now).items() if i.startswith("long")}       # noqa: E731
    w = Week(nr, files=3)
    ok(not long(w, at(0)), "every list fits a night: nothing")
    ok(not long(Week(nr, files=9), at(0)), "more lists than nights, and each of them fits one: a line of the sheet, no call")
    w = Week(nr, files=3)
    w.write("matrices/dashboard-text-v1-android-r2.cells", "android litert-lm m/r2 short-chat backend=cpu file=r2.litertlm runs=72\n")       # twice as long: over the six hours
    c = long(w, at(0))
    ok(list(c) == ["long:p1"] and c["long:p1"].what.startswith("p1: r2 can never start: ") and c["long:p1"].print == "r2", "one that takes longer than 02:00 to 08:00: a person, on the first morning")
    first, state = nr.to_call(list(c.values()), {}, at(0))
    ok(first and not nr.to_call(list(long(w, at(1)).values()), state, at(1))[0], "told once")
    w.session("p1", "r2", at(1, "10:00"), at(1, "17:00"))
    ok(not long(w, at(2)), "measured by hand this week: nothing")
    w = Week(nr, files=3, slots=("00:30",))
    w.write("matrices/dashboard-text-v1-android-r2.cells", "android litert-lm m/r2 short-chat backend=cpu file=r2.litertlm runs=72\n")
    ok(not long(w, at(0)), "a firing that begins earlier has the time: nothing")


def standing_cases(nr):
    """Something a person was called for, and nobody takes it up: last.json says so, by its first day."""
    def finding(what, i="sign:p1:x", names=(), person=True):
        return nr.Finding(i, person, what, "cd x", "print", "", names)

    def days(*mornings, told=()):
        """The mornings (0, 1, ...) on which something counts as taken up by nobody; `mornings`: the findings of each."""
        notes, out = {}, []
        for d, found in enumerate(mornings):
            said, notes = nr.standing(found, notes, at(d), d not in told)
            out += [d] if said else []
        return out
    same = [finding("x")]
    ok(days(*[same] * 12) == [3, 10], "three days after its first morning, and every seven days after that")
    held = lambda *n, why="held by the session check: x": finding(f"{len(n)} captured sessions not on main, {why}: " + ", ".join(f"2026-03-0{x}-dashboard-v1-p1-r{x}-android" for x in n), f"unposted:{why}")       # noqa: E731
    ok(days([held(1, 2)], [held(1, 2)], [held(1, 2, 3)], [held(1, 2, 3)]) == [3], "two sessions, then three: the old ones keep their day")
    ok(days([held(1)], [held(1)], [held(2)], [held(2)], [held(2)]) == [], "the old one gone and a new one there: a new day")
    ok(days([held(1)], [held(1)], [held(1, why="not pushed: push failed")], [held(1, why="not pushed: push failed")]) == [3], "the same session under another cause: its day stays")
    ok(days(same, [], same, same) == [3] and days(same, [], [], [], same, same) == [], "away for one morning: the same; for three: a new one")
    ok(all(days(*[[finding("x", i)]] * 12) == [] for i in ("release:a/b", "pin:a", "plan", "date:x", "held:p1", "word:a-1", "hand:a-1", "request:a-1")),
       "a release, a pin, a week without room, a phone other work holds: never")
    ok(days(*[[finding("x", person=False)]] * 12) == [], "a line of the sheet: never")
    turn = lambda monday: [finding("x", f"behind:c1:{monday}")]       # noqa: E731
    ok(days(turn("2026-03-02"), turn("2026-03-02"), *[[]] * 5, turn("2026-03-09")) == [7], "a computer not measured in two weeks running: from its first day, across the week")
    ok(days(*[same] * 6, told=(3, 4)) == [5], "a call that reached nobody: said on the first day one does")
    notes = {}
    for d in (0, 1, 2, 3, 3):
        said, notes = nr.standing(same, notes, at(d))
    ok(said and not nr.standing(same, notes, at(4))[0], "a second report of the same day says the same, the next day not")

    # a phone that is away: with a hold of somebody, with the job's own one, with none, and lent out by a line
    def away(hold=None, lent=None, till=9, own=False):
        w, notes, out = Week(nr, files=9, own=own), {}, []
        w.write("ops/local-paths.json", json.dumps(dict({"morning_call": "cat > /dev/null"}, **({"phones_lent": lent} if lent else {}))))
        for d in range(6):
            w.choice(at(d, "02:00"), None, p1=("not-ready", "not visible to adb"))
            w.given = {"phones": {"p1": {"state": None, "hold": dict(hold, started=stamp(at(d, "02:00"))) if hold and d < till else None}}}      # begun anew each night
            f = w.facts(at(d))
            said, notes = nr.standing(f["findings"], notes, at(d), True, f["silent"])
            out += [d] if said else []
            if not any(x.id == "phone:p1" and x.person for x in f["findings"]):
                out.append("no call")
        return out
    other = {"script": "other/measure.py", "pid": 7, "started": stamp(at(0, "01:00"))}
    ok(away() == [3], "a phone that does not answer and that nobody holds: called, and on the fourth morning taken up by nobody")
    ok(away(other) == [], "the same phone with a hold of somebody: never, though the same failure on three nights is a finding too")
    ok(away(dict(other, script="edge-llm-bench/scripts/dashboard_job.py")) == [3], "with the hold of the job itself, which nobody asked for: as without one")
    ok(away(lent="p2 p1") == [], "lent out by a line in phones_lent: never")
    ok(away(other, till=2) == [5], "held for two days, then away without a hold: the days of the hold do not count")
    w = Week(nr, files=7, own=True, slots=("02:00",))
    w.given = {"installed": {LABEL + ".p1": at(-3).timestamp()}}
    for d in range(3):
        w.night(d, verdict="ABORTED", words="anchor collapse 0.41 of 104", only="p1")
    f = w.facts(at(2))
    lost = [x.id for x in f["findings"] if x.id.startswith("behind:")]
    ok(lost == [f"behind:p1:{MON:%F}"] and lost[0] not in f["silent"], "the nights a phone lost for a cause of its own: they count")

    def sick(nights):
        """The mornings on which a phone whose first `nights` nights end without a run counts as taken up by nobody."""
        w, notes, out = Week(nr, files=7, own=True, slots=("02:00",)), {}, []
        w.given = {"installed": {LABEL + ".p1": at(-3).timestamp()}}
        for d in range(6):
            if d < nights:
                w.night(d, verdict="ABORTED", words=("anchor collapse 0.41 of 104", "battery low", "the screen lock is on")[d % 3], only="p1")
            else:
                w.night(d, f"r{d + 1}", only="p1")
            f = w.facts(at(d))
            said, notes = nr.standing([x for x in f["findings"] if x.id.startswith("behind:")], notes, at(d), True, f["silent"])
            out += [d] if said else []
        return out
    ok(sick(6) == [3], f"a phone that measures nothing for its own reasons, another one each night: taken up by nobody on the fourth morning ({sick(6)})")
    ok(sick(2) == [], "two such nights, then it measures again: never, though the week still ends without some lists")

    # a name that is forgotten in phones_lent
    w = Week(nr, files=2)
    w.night(0, "r1")
    keys = lambda **more: w.write("ops/local-paths.json", json.dumps(dict({"morning_call": "cat > /dev/null"}, **more)))       # noqa: E731
    line = lambda d: [x for x in open(w.saved(f"{at(d):%F}.md")).read().splitlines() if "lent since" in x]       # noqa: E731
    keys(phones_lent="p1")
    for d in (0, 7, 14):
        w.main_run(at(d))
    ok(not line(0) and not line(14), "a phone lent for two weeks: no word of it")
    w.main_run(at(15))
    ok(line(15) == ["- p1: lent since 2026-03-02 (phones_lent in ops/local-paths.json); when it is back, its name goes out of that key"], "for longer: a line with its first morning")
    ok(not [i for i in w.calls(at(15)) if "lent" in i], "and no call")
    keys()
    w.main_run(at(16))
    keys(phones_lent="p1")
    w.main_run(at(17))
    ok(not line(16) and not line(17), "back, and lent again: it begins anew")

    # through the program itself
    w = Week(nr, files=7)
    call = lambda command: w.write("ops/local-paths.json", json.dumps({"morning_call": command}))       # noqa: E731
    call("cat > /dev/null")
    last = lambda: json.load(open(w.saved("last.json")))       # noqa: E731
    got = []
    for d in range(5):
        n = w.night(d, f"r{d + 1}", main=d > 0, posted=False)
        if d == 0:
            w.post(at(d, "05:32"), [n], check="s=HOLD", push="", note="post check (rules: x): x")
        w.main_run(at(d))
        got.append((last()["sent"], last()["standing"]))
    ok(got == [(True, False), (None, False), (None, False), (None, True), (None, False)], "a held session nobody looks at: called on Monday, taken up by nobody on Thursday")
    w.write("logs/dashboard-job/morning/since.json", '{"a": null, "b": {"since": "x", "seen": 3}}')
    ok(w.main_run(at(5))[0] == 0 and last()["standing"] is False, "damaged notes: the days are counted anew")
    broken = w.saved("broken.json")
    ok(not os.path.exists(broken), "a whole report leaves no broken.json")
    for command, sent in (("exit 3", False), ("cat > /dev/null", True), ("exit 3", True)):
        call(command)
        with mock.patch.object(nr, "build", side_effect=RuntimeError("x")):
            w.main_run(at(6))
        ok(json.load(open(broken)) == {"at": at(6).isoformat(timespec="seconds"), "sent": sent}, f"the check broke, {'the call reached nobody' if not sent else 'a person was called' if command[0] == 'c' else 'told already'}: broken.json")
    call("cat > /dev/null")
    w.main_run(at(6, "09:00"))
    ok(not os.path.exists(broken) and last()["at"].startswith("2026-03-08T09:00"), "the next whole report takes it away")


def no_room_cases(nr):
    """No byte is left on the disk, or the check's own note of its calls is damaged: the call goes out all the same."""
    w = Week(nr, files=2)
    got = os.path.join(w.root, "called.txt")
    w.write("ops/local-paths.json", json.dumps({"morning_call": f"cat >> {got}"}))
    said = lambda: open(got).read().count("a person is needed (1)") if os.path.exists(got) else 0        # noqa: E731
    os.makedirs(w.saved("FAILED"))            # a folder in its place: it cannot be written, as on a full disk
    with mock.patch.object(nr, "build", side_effect=OSError(28, "No space left on device")), mock.patch.object(nr, "write_whole", side_effect=OSError(28, "No space left on device")):
        rc, out = w.main_run(at(0))
    ok(rc == 1 and said() == 1 and "No space left on device" in open(got).read(), "nothing can be written: the person is called")
    ok("morning/FAILED was not written" in out and "morning/state.json was not written" in out, "and the log says what was not written")
    for bad in ("null", "[]", '{"phone:p1": {}}', '{"self": null}', "{broken"):
        w = Week(nr, files=2)
        w.write("ops/local-paths.json", json.dumps({"morning_call": f"cat >> {got}"}))
        w.choice(at(0, "02:00"), None, p1=("not-ready", "not visible to adb"))
        w.given = {"phones": {"p1": {"state": None}}}
        w.write("logs/dashboard-job/morning/state.json", bad)
        rc, _ = w.main_run(at(0))
        ok(rc == 0 and said() == 1 and "p1 does not answer" in open(got).read(), f"a damaged note of the calls ({bad}): the sheet is made and the person called")


def unread_cases(nr):
    """One input that cannot be read costs one line and one call that names it. The sheet is made all the same."""
    keys = lambda w, **more: w.write("ops/local-paths.json", json.dumps(dict({"morning_call": f"cat >> {w.root}/called.txt"}, **more)))       # noqa: E731
    told = lambda w: open(os.path.join(w.root, "called.txt")).read() if os.path.exists(os.path.join(w.root, "called.txt")) else ""       # noqa: E731

    def week(**more):
        """A healthy week on its Tuesday morning -> (the week, Monday's session)."""
        w = Week(nr, files=3)
        keys(w, **more)
        n = w.night(0, "r1")
        w.night(1, "r2")
        return w, n

    # a SESSION.json
    for text, why in (("null", "it holds null"), ('{"admitted": tr', "Expecting value"), ("", "it is empty"), ("[1]", "it holds [1]")):
        w, n = week()
        w.write(f"results/raw/{n}/SESSION.json", text)
        rc, out = w.main_run(at(1))
        sheet = open(w.saved(f"{at(1):%F}.md")).read() if os.path.exists(w.saved(f"{at(1):%F}.md")) else ""
        ok(rc == 0 and "p1" in sheet and told(w).count("a person is needed (1)") == 1 and f"results/raw/{n}/SESSION.json cannot be read: {why}" in told(w)
           and f"python3 -m json.tool results/raw/{n}/SESSION.json" in told(w), f"a SESSION.json that holds {text or 'nothing'}: the sheet, and one call that names the file ({rc}, {out[-200:]})")
        w.main_run(at(2))
        ok(told(w).count("cannot be read") == 1, "the next morning: no second call")
    w, n = week()
    old = w.session("p1", "r1", at(-40, "02:00"), at(-40, "05:00"))
    w.write(f"results/raw/{old}/SESSION.json", "null")
    ok(w.main_run(at(1))[0] == 0 and f"results/raw/{old}/SESSION.json" in told(w), "one of six weeks ago, which the job's own readers open too: the same")

    # one byte that is no letter
    w, n = week()
    whole = w.facts(at(1))
    plain, given = w.save, {}

    def spoilt():
        given.update(plain())
        for rel in ("logs/dashboard-job/ledger.tsv", "logs/dashboard-job/autopilot-ledger.tsv", f"logs/dashboard-job/{at(1):%F}-auto.log",
                    f"logs/dashboard-job/{at(1):%F}-p1.log", "results/summary/device-runs.csv"):
            with open(os.path.join(w.root, rel), "ab") as fh:
                fh.write(b"\xff\xfe odd\n")
        return dict(given)
    w.save = spoilt
    try:
        f = w.facts(at(1))
        ok(f["findings"] == whole["findings"] and f["verdicts"] == whole["verdicts"] and f["head"] == whole["head"], "an odd byte in each ledger, each log and the records: the same sheet, nobody is called")
    except UnicodeDecodeError as e:
        ok(False, f"an odd byte in each ledger, each log and the records: the same sheet ({e})")

    # what a person typed into the keys
    w, n = week(morning_logs=[{"log": "/nowhere"}, "x", {"name": "good", "log": os.path.join(nr.ROOT, "good.log"), "silent_hours": 30}],
                morning_marks=[{"files": "/nowhere/*"}, {"name": "m", "files": os.path.join(nr.ROOT, "x.STOP"), "hours": "24 h"}])
    w.write("x.STOP", "stop\n")
    c = w.calls(at(1))
    ok(set(c) == {'input:entry 1 of "morning_logs" in ops/local-paths.json', 'input:entry 2 of "morning_logs" in ops/local-paths.json', "silent:good",
                  'input:entry 1 of "morning_marks" in ops/local-paths.json', 'input:entry 2 of "morning_marks" in ops/local-paths.json'},
       f"entries without a name, or with hours that are no number: each is named by its place, and the good one counts ({sorted(c)})")
    ok("no 'name' in it" in next(iter(c.values())).what and c['input:entry 1 of "morning_logs" in ops/local-paths.json'].step == f"cd {w.root} && python3 -m json.tool ops/local-paths.json",
       "with what is missing, and the command that shows the file")
    keys(w, morning_logs={"name": "good"}, phones_lent=["p1"])
    ok(starts(w.calls(at(1)), "input") and nr.lent_out() == {"p1"}, "one entry where a list belongs: named; the lent phones as a list: read")

    # the keys themselves: the way a person is called, and what is off on purpose, stand in them
    for text, why in (("null", "it holds null"), ("[]", "it holds []"), ('{"morning_call": "cat', "Unterminated string"), ("", "it is empty"), (None, "it is gone")):
        w, n = week(phones_lent="p1")
        ok(w.main_run(at(1))[0] == 0 and not told(w), "a healthy morning: nobody is called, and the keys are kept")
        w.write("ops/local-paths.json", text) if text is not None else os.remove(os.path.join(w.root, "ops/local-paths.json"))
        rc, out = w.main_run(at(1, "09:00"))
        ok(rc == 0 and told(w).count("a person is needed (1)") == 1 and f"ops/local-paths.json cannot be read: {why}" in told(w) and "cp " in told(w)
           and nr.lent_out() == {"p1"}, f"ops/local-paths.json holds {text}: the person is called as before, and the other keys count as before ({rc}, {out[-200:]})")
        keys(w)
        w.main_run(at(1, "10:00"))
        ok(nr.lent_out() == set() and not [x for x in w.facts(at(1, "10:00"))["findings"] if x.id.startswith("input")], "repaired: the file itself counts again")
    w, n = week()
    w.write("ops/local-paths.json", "null")
    rc, out = w.main_run(at(1))
    ok(rc == 1 and "a person is needed (1)" in out and "nobody was told of 1 finding" in open(w.saved("FAILED")).read(), "no copy yet: printed, and the check says that nobody was told")

    # a source that breaks in a way nobody thought of
    w, n = week()
    with mock.patch.object(nr, "release_findings", side_effect=PermissionError(13, "Permission denied", "/x/requests")):
        c = w.calls(at(1))
    ok(list(c) == ["input:the requests for new versions"] and "/x/requests" in c["input:the requests for new versions"].what, "a folder nobody may read: named, the rest is told")
    with mock.patch.object(nr, "release_findings", side_effect=nr.Overrun("not over")):
        try:
            w.calls(at(1))
            ok(False, "the end of the time is no broken source")
        except nr.Overrun:
            ok(True, "the end of the time is no broken source")
    w = Week(nr, files=7)
    keys(w)
    for d in range(5):
        w.night(d, f"r{d + 1}")
    with mock.patch.object(nr.job, "load_rows", side_effect=PermissionError(13, "Permission denied", "device-runs.csv")):
        f = w.facts(at(4))
    c = [x.id for x in f["findings"] if x.person]
    ok(c == ["input:results/summary/device-runs.csv"] and any(x.id.startswith("behind:") for x in f["findings"]), f"the records cannot be read: named, and nobody is called for runs that seem to be missing ({c})")
    w, n = week()
    many = [w.session("p1", "r1", at(-d, "02:00"), at(-d, "05:00")) for d in range(20, 30)]
    for m in many:
        w.write(f"results/raw/{m}/SESSION.json", "null")
    c = w.calls(at(1))
    ok(len(c) == nr.UNREAD_MOST + 1 and all(m in " ".join(x.what for x in c.values()) for m in many) and "5 more cannot be read" in c["input:more"].what, "ten at once: six findings, and every file is named")
    w, n = week()
    probes = w.write("probes.json", json.dumps(w.save()))
    w.write("ops/dashboard-v1/schedule.json", "{")
    with contextlib.redirect_stderr(io.StringIO()):
        rc = nr.main(["--at", f"{at(1):%F %H:%M}", "--probes", probes, "--schedule", os.path.join(w.root, "ops/dashboard-v1/schedule.json")])
    ok(rc == 1 and "ops/dashboard-v1/schedule.json cannot be read" in told(w), "the schedule itself: there is no sheet without it, and the call names it")

    # origin/main, or the releases, for days
    def unread_on(*days):
        """The mornings on which a person is called while origin/main cannot be read on the mornings `days`."""
        w, out = Week(nr, files=2), []
        keys(w)
        w.night(0, "r1")
        w.night(1, "r2")
        for d in range(12):
            w.given = {"on_main": None} if d in days else {}
            before = told(w).count("origin/main could not be read")
            w.main_run(at(d, "01:00"))
            out += [d] if told(w).count("origin/main could not be read") > before else []
        return out
    ok(unread_on(*range(1, 12)) == [3, 10], f"origin/main cannot be read from Tuesday on: a person on the third morning, and again after seven days ({unread_on(*range(1, 12))})")
    ok(unread_on(1, 2, 4, 5, 7) == [], "two mornings, and it is back: a line each")
    f = [nr.Finding("unread:releases", False, "the newest release of a/b could not be read: x", "gh api repos/a/b/releases/latest", "")]
    days = nr.first_days({}, nr.unread_findings(f, {}, at(0))[1], at(0))
    ok([nr.unread_findings(f, days, at(d))[0][-1].person for d in range(4)] == [False, False, True, True], "the releases: the same")


def closing_cases(nr):
    """A phone's own firing asks once more after its last run, and ends with a line that is no OK."""
    room = "line: no room left: release_by 08:00 less the anchor phase ~12m and r{} ~3h30m: the latest start 04:17 has passed; the line not joined"
    none = "no part left to run now: r{}: no-send window until 07:00: model copies not on the phone: a.litertlm: the line not joined"

    def close(w, d, clock, words):
        w.choice(at(d, clock), "p1", only="p1")
        w.row("p1", at(d, clock), at(d, clock), "BUSY", words, campaign="")

    def week(nights, words=room, short=(), **more):
        w = Week(nr, own=True, **{"files": 7, **more})
        for t in short:
            w.write(f"matrices/dashboard-text-v1-android-{t}.cells", f"android litert-lm m/{t} short-chat backend=cpu file={t}.litertlm runs=10\n")
        for d, tag in enumerate(nights):
            for clock in more.get("slots", ("02:00",)):
                w.choice(at(d, clock), None, p1=("done", "its own firing takes it"))
            if tag:
                w.night(d, tag, only="p1")
            close(w, d, "05:31" if tag else "02:00", words.format(d + 2))
        return w

    def count(w, d):
        return w.facts(at(d))["first"].split("Nights without a hand, this week: ")[1].split(", all phones")[0]
    for words in (room, none):
        w = week(["r1", "r2", "r3", "r4"], words)
        ok(not w.calls(at(3)) and count(w, 3) == "Phone 1 4 of 4", f"four whole nights, each with the line {words[:22]!r} at its end: nobody, and four of four")
        ok(not any("night of" in x for x in w.facts(at(3))["stopped"]), "... and nothing stopped")
    w = week(["r1", "r2"], slots=("02:00", "05:30"))
    close(w, 1, "05:45", none.format(3))
    ok(not w.calls(at(1)) and count(w, 1) == "Phone 1 2 of 2", "the night's second firing finds nothing to start either: a whole night")
    w = week(["r2", "r1", "r3"])
    ok(not w.calls(at(2)) and count(w, 2) == "Phone 1 3 of 3", "another run than the planned one came: as many as planned, a whole night")
    w = week(["r1", "r2"])
    w.choice(at(2), None, p1=("done", "its own firing takes it"))
    w.choice(at(2, "02:00"), "p1", only="p1")
    w.row("p1", at(2, "02:00"), at(2, "02:00"), "BUSY", "retake: " + room.format(1), campaign="")
    w.night(2, "r3", only="p1")
    ok(not w.calls(at(2)) and count(w, 2) == "Phone 1 3 of 3", "a second run finds no room and waits, the night makes its own: a whole night")
    ok(not any("not measured" in x for x in w.facts(at(2))["stopped"]), "... and nothing of it is named as not measured")
    w = week(["r1", "r2"])
    w.choice(at(2, "02:00"), None, p1=("done", "its own firing takes it"))
    w.choice(at(2, "02:00"), "p1", only="p1")
    ok(count(w, 2) == "Phone 1 2 of 3 (1 not known)", "a firing that chose the phone and left no line: not known, and no whole night")
    # fewer than planned
    w = week(["r1", "r3", "r5"], short=("r1", "r2", "r3", "r4", "r5", "r6"))
    f = w.facts(at(2))
    ok(count(w, 2) == "Phone 1 0 of 3" and any("planned and not measured: r2" in x for x in f["stopped"]) and not w.calls(at(2)), "more were planned than came, three nights running: lost, named, and the week still has room: nobody")
    # nothing came at all
    w = week([None, None, None], none, files=3)
    ok(count(w, 2) == "Phone 1 0 of 3" and starts(w.calls(at(2)), "repeat"), "nothing was measured on three nights, and the line is all there is: a person")
    w = week(["r1", "r2", None], files=2)
    ok(not w.calls(at(2)) and count(w, 2) == "Phone 1 2 of 2", "the week is done, and a firing finds nothing to start: no night of it")
    # a list that came later was in no plan of that night
    w, f = week(["r1", "r2"]), "matrices/dashboard-text-v1-android-x.cells"
    w.write(f, "android litert-lm m/x short-chat backend=cpu file=x.litertlm runs=10\n")
    w.schedule["devices"]["p1"]["parts"].insert(0, {"tag": "x", "cells": f, "expected_hours": 1.0})
    ok(count(w, 1) == "Phone 1 0 of 2", "a list of an hour in front of the others, there all week: each night was short of it")
    w.given["new_lists"] = {f: f"{at(1, '08:10'):%F %T}"}
    ok(count(w, 1) == "Phone 1 2 of 2", "... it came on Tuesday morning: the two nights before are whole, as they were")
    w.choice(at(2), None, p1=("done", "its own firing takes it"))
    w.night(2, "r3", only="p1")
    close(w, 2, "05:31", room.format("4"))
    ok(count(w, 2) == "Phone 1 2 of 3", "... and Wednesday's night was short of it")
    # the commit with a list is older than the day the checkout moves to it: the schedule this checkout had counts
    w, f = week(["r1", "r2"]), "matrices/dashboard-text-v1-android-x.cells"
    old = json.loads(json.dumps(w.schedule))
    w.write(f, "android litert-lm m/x short-chat backend=cpu file=x.litertlm runs=10\n")
    w.schedule["devices"]["p1"]["parts"].insert(0, {"tag": "x", "cells": f, "expected_hours": 1.0})
    w.given["new_lists"] = {f: f"{at(-1, '22:00'):%F %T}"}
    ok(count(w, 1) == "Phone 1 0 of 2", "a list committed on Sunday, by the commit's day alone: each night was short of it")
    w.given["schedules"] = [[f"{at(-9):%F %T}", old], [f"{at(1, '07:50'):%F %T}", w.schedule]]
    ok(count(w, 1) == "Phone 1 2 of 2", "... the checkout moved to it on Tuesday at 07:50: the two nights before are whole")
    w.choice(at(2), None, p1=("done", "its own firing takes it"))
    w.night(2, "r3", only="p1")
    close(w, 2, "05:31", room.format("4"))
    ok(count(w, 2) == "Phone 1 2 of 3", "... and Wednesday's night was short of it")
    gone = json.loads(json.dumps(old))
    gone["devices"]["p1"] = {}
    w.given["schedules"], w.given["new_lists"] = [[f"{at(-9):%F %T}", gone]], {f: f"{at(1, '08:10'):%F %T}"}
    ok(count(w, 1) == "Phone 1 2 of 2", "a schedule of that night nobody can plan with any more: today's, without what came later")
    w.given["schedules"] = [[f"{at(-9):%F %T}", dict(old, for_now={"until": f"{at(6):%Y-%m-%dT%H:%M}", "devices": {"p1": {"again": ["r1"]}}})]]
    ok(count(w, 1) == "Phone 1 2 of 2", "... nor one with a block in a form of its time")
    # a sitting by hand has the phone when the firing comes
    for verdict in ("OK", "TIMEOUT"):
        w = week([])
        w.choice(at(0, "02:00"), None, p1=("done", "its own firing takes it"))
        w.choice(at(0, "02:00"), "p1", only="p1")
        w.row("p1", at(0, "01:30"), at(0, "05:05"), verdict, "ok")
        w.post(at(0, "05:06"), [w.session("p1", "r1", at(0, "01:30"), at(0, "05:00"))])
        w.row("p1", at(0, "02:00"), at(0, "05:10"), "BUSY", room.format(2), campaign="")
        ok(count(w, 0) == "Phone 1 0 of 1" and any("night of" in x and "hand, a sitting begun before the firing, at 01:30" in x for x in w.facts(at(0))["ran"]), f"a sitting by hand has the phone all night, {verdict}, and measures the list: no night without a hand")
    w = week(["r1"])
    w.row("p1", at(0, "00:40"), at(0, "02:25"), "OK", "ok")
    ok(count(w, 0) == "Phone 1 1 of 1", "... it had ended before the firing's own run began, which measured the list: a whole night")
    w = week([])
    w.choice(at(0, "02:00") - 3 * H, "p1")
    w.row("p1", at(0, "02:00") - 3 * H, at(0, "05:05"), "TIMEOUT", "timeout")
    w.choice(at(0, "02:00"), None, p1=("done", "its own firing takes it"))
    w.choice(at(0, "02:00"), "p1", only="p1")
    w.row("p1", at(0, "02:00"), at(0, "05:10"), "BUSY", room.format(2), campaign="")
    ok("a sitting begun before" not in "".join(w.facts(at(0))["ran"]) and count(w, 0).startswith("Phone 1 0 of"), "a firing of the evening before had the phone: lost, and nobody's hand")
    # the line comes after the post of the night's last run
    w = week(["r1"])
    w.choice(at(1), None, p1=("done", "its own firing takes it"))
    w.night(1, "r2", only="p1", hours=2, words="ok")
    w.session("p1", "r1", at(1, "02:10"), at(1, "03:00"), admitted=False)
    w.write("matrices/dashboard-text-v1-android-r3.cells", "android litert-lm m/r3 short-chat backend=cpu file=r3.litertlm runs=10\n")
    close(w, 1, "05:50", room.format(3))
    ok(count(w, 1) == "Phone 1 1 of 2" and any("planned and not measured: r3" in x for x in w.facts(at(1))["stopped"]), "the closing line comes long after the post: the count and the list of what stopped say the same")


def own_lists_cases(nr):
    """Nights for which the schedule holds lists of their own (for_now), until Wednesday noon."""
    w = Week(nr, files=3)
    dev, own = w.schedule["devices"]["p1"], lambda t: f"matrices/dashboard-text-v1-android-{t}.cells"
    # hours of one reply a launch, as in for_now_case
    dev.update(split=[dict(cells=p["cells"], min_free_gb=0, expected_hours=0.5) for p in dev.pop("parts")], extra_cells=[], cells="matrices/whole.cells")
    for t in ("x1", "x2"):
        w.write(own(t), f"android litert-lm m/{t} short-chat backend=cpu file={t}.litertlm runs=36\n")
    w.schedule["for_now"] = {"until": f"{at(2, '12:00'):%Y-%m-%dT%H:%M}", "devices": {"p1": {
        "set": ["r3"], "first": [{"cells": own(f"x{n}"), "tag": f"x{n}", "expected_hours": 0.5, "instead_of": [f"r{n}"]} for n in (1, 2)]}}}
    for d, t in enumerate(("r3", "x1", "x2")):
        w.night(d, t)
        f = w.facts(at(d))
        ok("made 1 of the 1 run" in f["head"] and "besides" not in f["head"] and not [x for x in f["findings"] if x.person], f"night {d + 1} made the list it had of its own: as planned, and nobody")
    ok(any("r1" in x and "Thu" in x for x in w.verdict(at(2))), "from the next night on the standing lists are expected")
    w.night(3, "r1")
    w.night(4, "r2")
    ok("made 1 of the 1 run" in w.facts(at(4))["head"] and not w.calls(at(4)), "after them the week goes on as ever")


def left_out_cases(nr):
    """The program itself keeps what a week had no room for, and compares a week with the one before."""
    w = Week(nr, files=9)
    w.write("ops/local-paths.json", json.dumps({"morning_call": "cat > /dev/null"}))
    last = lambda: json.load(open(w.saved("last.json")))       # noqa: E731
    w.night(0, "r1")
    w.main_run(at(0))
    ok(last()["left_out"]["lists"] == ["p1 r8", "p1 r9"] and not last()["left_out_before"], "the first week: nothing to compare with")
    w.night(1, "r2")
    w.main_run(at(1))
    ok(last()["left_out"]["week"] == f"{MON:%F}" and not last()["left_out_before"], "the next morning of the same week")
    w.main_run(at(7, "08:30"))
    first = last()["left_out_before"]
    ok(last()["left_out"]["week"] == f"{MON + datetime.timedelta(days=7):%F}" and first and first["week"] == f"{MON:%F}", "the next week: compared with this one")
    w.main_run(at(8))
    ok(last()["left_out_before"] == first, "and so on each of its mornings")


def left_row_cases(nr):
    """A held sitting that ran to its end and left rows out for a reason on its record was not cut; one that lacks a row nobody can explain was."""
    row = lambda n, why, **more: dict(nr.job.not_run.entry(f"android litert-lm m/r1-{n} short-chat backend=cpu file=r1.litertlm", f"m/r1-{n} short-chat", why, "x"), **more)      # noqa: E731
    why = nr.job.not_run
    for name, have, lacking, cut in (("two rows with a reason", 11, [row("a", why.DEFERRED), row("b", why.NO_FILE)], False),
                                     ("the phone's battery", 12, [row("a", why.TOO_WARM)], False),
                                     ("a row without a number and without a reason", 12, [row("a", why.NO_NUMBER)], True),
                                     ("a row with a reason that has a record, and one that nobody explains", 12, [row("a", why.DEFERRED, recorded=True)], True)):
        w = Week(nr, files=3)
        n = w.session("p1", "r1", at(0, "02:00"), at(0, "05:30"), main=False, cells_expected=13, cells_with_records=have, not_run=lacking, runner_exit=0)
        w.row("p1", at(0, "02:00"), at(0, "05:35"), campaign=f"results/raw/{n}")
        w.post(at(0, "05:40"), [n], check=f"{n}=HOLD", push=f"not pushed: {n}: held (REVIEW.md)", note="post check (rules: flagged)")
        got = [x for i, x in w.calls(at(0)).items() if i.startswith("unposted")]
        ok(len(got) == 1 and (": cut" in got[0].what) == cut and ("--suffix again" in got[0].step) == cut and ("REVIEW.md" in got[0].step) != cut,
           f"{have} of 13 rows have a record, {name}: {'cut, measured again' if cut else 'the one finding of its check is read'} ({[(x.what, x.step) for x in got]})")


def failed_run_cases(nr):
    """A held sitting that has every row, and one run that failed: it is measured again, as the sheet has always said."""
    w = Week(nr, files=3)
    n = w.session("p1", "r1", at(0, "02:00"), at(0, "05:30"), main=False, cells_expected=13, cells_with_records=13, runner_exit=0, failures=["android litert-lm m/r1 short-chat rc=1"])
    w.row("p1", at(0, "02:00"), at(0, "05:35"), campaign=f"results/raw/{n}")
    w.post(at(0, "05:40"), [n], check=f"{n}=HOLD", push=f"not pushed: {n}: held (REVIEW.md)", note="post check (rules: failures)")
    got = [x for i, x in w.calls(at(0)).items() if i.startswith("unposted")]
    ok(len(got) == 1 and "the session check holds it; 13 of 13" in got[0].what and "--suffix again" in got[0].step, f"13 of 13 rows, one run failed ({[(x.what, x.step) for x in got]})")


def young_cut_cases(nr):
    """A sitting that ended shortly before the sheet: one part whole, one cut. What becomes of the cut one."""
    def morning(post, again=False, clock="07:31"):
        w = Week(nr, files=3)
        one = w.session("p1", "r1", at(0, "02:00"), at(0, "04:30"), cells_expected=18, cells_with_records=18, runner_exit=0)
        two = w.session("p1", "r2", at(0, "04:31"), at(0, "07:05"), main=False, cells_expected=18, cells_with_records=17, runner_exit=124, verdict="TIMEOUT")
        w.row("p1", at(0, "02:00"), at(0, "07:05"), "TIMEOUT", "timeout", campaign=f"results/raw/{one}")
        if post:
            w.post(at(0, "07:10"), [one], check=f"{one}=PASS")
        if again:
            w.session("p1", "r2", at(0, "07:06"), at(0, "07:20"), cells_expected=18, cells_with_records=18, runner_exit=0, cells="matrices/dashboard-text-v1-android-r2.cells")
        f = w.facts(at(0, clock))
        return [x for x in f["findings"] if x.person and two in f"{x.id} {x.step} {x.what} {x.names}"], next(x for x in f["parts"] if x.startswith("p1 r2: cut"))
    calls, line = morning(True)
    ok(len(calls) == 1 and "17 of 18" in calls[0].what and "next: a person" in line, f"its sitting's post went without it: a person, 26 minutes after its end ({line})")
    calls, line = morning(False)
    ok(not calls and line.endswith("next: nothing yet, its post waits or runs; when none comes, the next sheet names it"), f"no post of its sitting yet: not known as measured ({line})")


class Record(dict):
    """A session's record that notes each name the sheet asks it for."""
    ASKED = {}

    def _note(self, name):
        f = sys._getframe(2)
        if os.path.basename(f.f_code.co_filename) == "night_report.py":
            Record.ASKED.setdefault(name, f"{f.f_code.co_name}, line {f.f_lineno}")

    def get(self, name, other=None):
        self._note(name)
        return dict.get(self, name, other)

    def __getitem__(self, name):
        self._note(name)
        return dict.__getitem__(self, name)


def names_written(path):
    """The names scripts/dashboard_job.py puts into a SESSION.json: those of each dict it gives to write_session, and of the functions that make a part of it."""
    text = open(path, encoding="utf-8").read()
    tree = ast.parse(text)
    made, out = {f.name: f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}, set()

    def take(node):
        for x in ast.walk(node):
            if isinstance(x, ast.Dict):
                out.update(k.value for k in x.keys if isinstance(k, ast.Constant))
            elif isinstance(x, ast.Subscript) and isinstance(x.ctx, ast.Store) and isinstance(x.slice, ast.Constant):
                out.add(x.slice.value)
            elif isinstance(x, ast.Subscript) and isinstance(x.ctx, ast.Store) and isinstance(node, ast.FunctionDef):      # a name made of a file's: FAILURES.txt, "failures"
                out.update(n.lower() for n in re.findall(r"\b([A-Z][A-Z_]+)\.txt\b", ast.get_source_segment(text, node)))
            elif isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id == "dict":
                out.update(k.arg for k in x.keywords if k.arg)
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "write_session":
            take(call.args[1])
            for x in ast.walk(call.args[1]):
                if isinstance(x, ast.Dict):
                    for part in (v for k, v in zip(x.keys, x.values) if k is None and isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in made):
                        take(made[part.func.id])
    return out


def record_name_cases(nr):
    """The names the sheet read from the sessions' records in the cases before this one, against those the job writes: a name the job has given up reads as nothing."""
    written = names_written(os.path.join(REPO, "scripts", "dashboard_job.py"))
    ok({"admitted", "cells_expected", "device_key", "not_run", "verdict", "failures", "flagged"} <= written, f"the names the job writes are found ({len(written)})")
    asked = {n: where for n, where in Record.ASKED.items() if n != "at"}        # the sheet's own: when it ended
    ok(asked or sys.argv[1:], f"the cases asked the records for {len(asked)} names")
    gone = {n: where for n, where in asked.items() if n not in written}
    ok(not gone, f"every name the sheet reads from a session's record is one the job writes: {gone or 'all of ' + ', '.join(sorted(asked))}")


def new_lists_cases(nr):
    """Lists that come into the week when half of it is over."""
    lists = lambda *n: [f"matrices/dashboard-text-v1-android-r{i}.cells" for i in n]        # noqa: E731

    def friday(files, new, broke=False):
        """Four nights made their runs, the week got `new` on Thursday, and Friday morning has two nights left."""
        w = Week(nr, files=files)
        for d in range(4):
            w.night(d, f"r{d + 1}")
        if broke:
            w.night(4, verdict="ABORTED", words="anchor collapse 0.41 of 104")
        else:
            w.choice(at(4, "02:00"), None, p1=("done", "admitted"))
        w.given = {"new_lists": new}
        return w
    w = friday(7, [])
    c = w.calls(at(4))
    ok(any(i.startswith("behind") for i in c) and "p1 r7" in next(x.what for i, x in c.items() if i.startswith("behind")), "seven runs, two nights left for three: the week is behind")
    w = friday(7, lists(5, 6, 7))
    f = w.facts(at(4))
    ok(not [x.id for x in f["findings"] if x.person] and "no room this week: r7" in w.verdict(at(4))[1], "the same with lists that are new this week: no night lost them, nobody is called, the table names them")
    w = friday(7, lists(5, 6))
    f = w.facts(at(4))
    ok(not [x.id for x in f["findings"] if x.person] and "p1: this week will end without r7: its week got new lists" in f["stopped"], "an old run that the new ones left no room for: a line, nobody is called")
    w = friday(7, lists(5, 6), broke=True)
    ok(any(i.startswith("behind") for i in w.calls(at(4))), "the same after a night that was lost: a person")


def missing_setup_cases(nr):
    """What makes a night other than it was meant, and that no record of the night shows: an old checkout, an agent launchd
    does not hold, a key that is not set."""
    # the checkout was not brought to the newest scripts and lists of main
    w = Week(nr, files=5)
    w.night(0, "r1")
    w.night(1, "r2")
    commit = [at(-1, "19:02").timestamp(), "abc1234", "New lists"]
    w.given = {"checkout": {"missing": [commit], "own": [], "moved": None}}
    f = {x.id: x for x in w.facts(at(0))["findings"]}
    ok("checkout" in f and not f["checkout"].person and "this checkout lacks 1 commit of main" in f["checkout"].what and "03-01 19:02 (abc1234 New lists)" in f["checkout"].what,
       "a night on yesterday's scripts and lists: a line on the first morning")
    c = w.calls(at(1))
    ok("checkout" in c and c["checkout"].step == f"cd {w.root} && git pull --ff-only", "a person from the second morning on, with the command")
    w.given["checkout"]["missing"] = [[at(0, "21:15").timestamp(), "abc1234", "New lists"]]
    ok("checkout" not in {x.id for x in w.facts(at(1))["findings"]}, "on main only since the evening step began: nothing")
    w.given["checkout"] = {"missing": [commit], "own": [[at(-3).timestamp(), "def5678", "Try"]], "moved": at(-1, "19:30").timestamp()}
    f = {x.id: x for x in w.facts(at(0))["findings"]}
    ok("checkout" in f and not f["checkout"].person and "since 03-01 19:30 this checkout has 1 commit that main does not have" in f["checkout"].what, "a commit that main does not have: a line, since it was put there")
    c = w.calls(at(1))
    ok("checkout" in c and "git log --oneline origin/main..HEAD -- scripts matrices ops" in c["checkout"].step, "and a person from the second morning on")
    w.given["checkout"] = {"missing": [], "own": [], "moved": at(-9).timestamp()}
    ok("checkout" not in {x.id for x in w.facts(at(1))["findings"]}, "the newest scripts and lists: nothing")
    w.given["checkout"] = None
    ok("checkout" not in {x.id for x in w.facts(at(1))["findings"]}, "git could not say it: nothing is made up")

    # every agent the checkout's own generator makes
    w = Week(nr, files=2, own=True, iphone=True)
    w.schedule["evening_send"] = {"from": "20:30", "until": "01:50"}
    w.launchd[LABEL + ".p1.evening"] = False
    f = {x.id: x for x in w.facts(at(0, "01:00"))["findings"]}
    ok(f"agent:{LABEL}.p1.evening" in f and not f[f"agent:{LABEL}.p1.evening"].person, "the evening step's agent is not loaded and the night sends its files itself: said")
    w.schedule["no_send_window"] = {"from": "02:00", "to": "07:00"}
    c = w.calls(at(0, "01:00"))
    ok(f"agent:{LABEL}.p1.evening" in c and "no model file is sent ahead to p1 in the evening, and the night sends none itself" in c[f"agent:{LABEL}.p1.evening"].what
       and "dashboard_plists.py --out" in c[f"agent:{LABEL}.p1.evening"].step, "the night sends none itself: a person, with the command that makes the agent")
    w.night(0, "r1", only="p1")
    c = w.calls(at(0))
    ok(f"agent:{LABEL}.p1.evening" in c and "evening:p1" not in c, "one cause is one finding: not loaded, and so the step never came")

    class Maker:
        """A generator that also makes an evening step for the iPhone and a firing for a computer."""
        @staticmethod
        def all_firings(schedule):
            return [(LABEL, None, ["02:00"]), (f"{LABEL}.p2.evening", "p2", ["20:30"]), (f"{LABEL}.c1", "c1", ["05:30"])]
    w = Week(nr, files=2, iphone=True)
    w.schedule["no_send_window"] = {"from": "02:00", "to": "07:00"}
    w.schedule["devices"]["c1"] = {"platform": "linux", "display": "Computer 1"}
    w.launchd.update({f"{LABEL}.p2.evening": False, f"{LABEL}.c1": False})
    look = lambda: {x.id: x for x in nr.timer_findings(w.schedule, nr.Probes(w.save()))}       # noqa: E731
    with mock.patch.object(nr, "plist_maker", Maker):
        f = look()
        ok(f"agent:{LABEL}.p2.evening" in f and f[f"agent:{LABEL}.p2.evening"].person, "an iPhone's evening step that is not loaded: a person")
        ok(f"agent:{LABEL}.c1" in f and f[f"agent:{LABEL}.c1"].person and "nothing measures c1" in f[f"agent:{LABEL}.c1"].what, "a computer's own firing that is not loaded: a person, no other firing takes it")
        w.write("ops/local-paths.json", json.dumps({"timers_off": "c1 p2.evening"}))
        ok(not look(), "what is off on purpose stands in timers_off: nothing")
        w.launchd[LABEL] = False
        ok(list(look()) == [f"agent:{LABEL}"], "the others are still looked at")
    # the other timers of a device: each says what is missing without it, and none of them is an evening step
    ends = ("", ".day", ".files", ".release", ".other")
    with mock.patch.object(nr, "plist_maker", type("Maker", (), {"all_firings": staticmethod(lambda schedule: [(LABEL, None, ["02:00"]), *((f"{LABEL}.p1{e}", "p1", ["11:00"]) for e in ends)])})):
        v = Week(nr, files=2, own=True)
        v.schedule["no_send_window"] = {"from": "02:00", "to": "07:00"}
        v.night(0, "r1", only="p1")
        v.launchd.update({f"{LABEL}.p1{e}": False for e in ends[1:]})
        f = {x.id: x for x in v.facts(at(0))["findings"]}
        x = f.get(f"agent:{LABEL}.p1.day")
        ok(x and not x.person and x.what.endswith("nothing measures p1 by day; its nights go on"), "the firing by day is not loaded: a line")
        for end, words in (("files", "nobody looks at the files of p1's next lists the day before; its firing fetches what is missing itself"),
                           ("release", "no release morning of p1 begins; a new release waits for its weekday")):
            x = f.get(f"agent:{LABEL}.p1.{end}")
            ok(x and not x.person and x.what.endswith(words), f"a timer of a machine of its own is not loaded (.{end}): a line that says what is missing")
        ok(f[f"agent:{LABEL}.p1.other"].person and "makes it for p1" in f[f"agent:{LABEL}.p1.other"].what, "a timer this check knows nothing of: a person, and no word of what it does")
        ok(not [i for i in f if i.startswith("evening:")] and not any("sent ahead" in x.what for x in f.values()), "... and nobody waits for an evening step of that phone")
    with mock.patch.object(nr, "plist_maker", None):
        ok(list(look()) == [f"agent:{LABEL}"], "a checkout without the generator: the firings of the slots")

    # keys whose absence switches something off
    w = Week(nr, files=2)
    w.night(0, "r1")
    line = lambda: [x for x in w.facts(at(0))["stopped"] if x.startswith("off because the key is missing")]       # noqa: E731
    with mock.patch.dict(os.environ, {"BENCH_MAC_TIMING_LOCK": ""}):
        got = line()
        ok(len(got) == 1 and "morning_call (a call reaches nobody)" in got[0] and "mac_timing_lock (nothing waits for a timing run" in got[0], "missing keys: one line that says what is off")
        known = "coreai_bundles" in open(nr.job.__file__, encoding="utf-8").read()
        ok(known == ("coreai_bundles" in got[0]), "a key that the job of this checkout does not know is not asked for")
        w.write("ops/local-paths.json", json.dumps({"morning_call": "cat", "mac_timing_lock": "/tmp/x", "coreai_bundles": "/tmp/y"}))
        ok(not line(), "all set: no line")

    # the same, asked of git itself
    top = tempfile.mkdtemp()
    there, here = os.path.join(top, "there"), os.path.join(top, "here")
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, **{f"GIT_{a}_{b}": "x@example.com" for a in ("AUTHOR", "COMMITTER") for b in ("NAME", "EMAIL")})
    git = lambda where, *a: subprocess.run(["git", "-C", where, *a], env=env, check=True, capture_output=True, text=True).stdout.strip()       # noqa: E731

    def commit_in(where, path, words):
        os.makedirs(os.path.dirname(os.path.join(where, path)), exist_ok=True)
        with open(os.path.join(where, path), "a") as fh:
            fh.write(words + "\n")
        git(where, "add", path)
        git(where, "commit", "-q", "-m", words)
    os.makedirs(there)
    git(there, "init", "-q", "-b", "main")
    commit_in(there, "scripts/a.py", "first")
    subprocess.run(["git", "clone", "-q", there, here], env=env, check=True, capture_output=True)
    ask = lambda: nr.Probes().checkout()      # noqa: E731
    with mock.patch.object(nr.Probes.run, "__defaults__", (here, None)):
        got = ask()
        ok(got and not got["missing"] and not got["own"], "git: the checkout is main's newest commit")
        before = git(here, "rev-parse", "origin/main")
        commit_in(there, "results/raw/x/SESSION.json", "results")
        ok(not ask()["missing"], "git: newer results only: no script and no list is missing")
        commit_in(there, "matrices/a.cells", "new\tlists")
        got = ask()
        ok([x[2] for x in got["missing"]] == ["new\tlists"] and not got["own"] and git(here, "rev-parse", "origin/main") == before,
           "git: a newer list on the server is seen although nobody fetched it, and no branch of the checkout moves")
        commit_in(here, "results/raw/y/SESSION.json", "own results")
        ok(not ask()["own"], "git: results that wait for their push are no foreign commit")
        ok(nr.Probes().new_lists(datetime.datetime.now() - datetime.timedelta(days=1)) == set(), "git: no list came into this checkout yet")
        git(here, "pull", "-q", "--rebase")
        ok(nr.Probes().new_lists(datetime.datetime.now() - datetime.timedelta(days=1)) == {"matrices/a.cells"}
           and not nr.Probes().new_lists(datetime.datetime.now() + datetime.timedelta(days=1)), "git: the lists that came since a day")
        # which schedule the checkout had, by the day it moved and not by the day of the commit
        def stand(words, day):      # a commit of a year ago that the checkout moves to on `day`
            env.update(GIT_COMMITTER_DATE=f"{at(-300):%F %T}", GIT_AUTHOR_DATE=f"{at(-300):%F %T}")
            os.makedirs(os.path.join(there, "ops/dashboard-v1"), exist_ok=True)
            with open(os.path.join(there, "ops/dashboard-v1/schedule.json"), "w") as fh:
                fh.write(words)
            git(there, "add", "ops")
            git(there, "commit", "-q", "-m", "a schedule")
            env.update(GIT_COMMITTER_DATE=f"{day:%F %T}")
            git(here, "pull", "-q", "--ff-only")
            del env["GIT_COMMITTER_DATE"], env["GIT_AUTHOR_DATE"]
        git(here, "reset", "-q", "--hard", "origin/main")
        soon = datetime.datetime.now().replace(microsecond=0) + D
        for n, words in enumerate(('{"devices": {"a": {}}}', '{"devices": {"b": {}}}', "{", '{"devices": {"c": {}}}')):
            stand(words, soon + n * D)
        p = nr.Probes()
        ok([p.schedule_on(soon + x * D + datetime.timedelta(hours=1)) for x in (0, 1, 2, 3)] == [{"devices": {x: {}}} if x else None for x in ("a", "b", "", "c")]
           and p.schedule_on(soon - 400 * D) is None and p.schedule_on(soon - datetime.timedelta(hours=1)) is None,
           "git: the schedule this checkout had on a day; damaged, or before its first note: not known")
        git(here, "checkout", "-q", "-b", "try")
        commit_in(here, "scripts/b.py", "own script")
        commit_in(here, "results/raw/z/SESSION.json", "own results")
        got = ask()
        ok([x[2] for x in got["own"]] == ["own script"] and got["moved"] and abs(got["moved"] - datetime.datetime.now().timestamp()) < 600, "git: a script main does not have, and when the checkout was put there")
        git(here, "remote", "set-url", "origin", os.path.join(top, "gone"))
        ok([x[2] for x in ask()["own"]] == ["own script"], "git: no answer from the server: judged by what was fetched last")
    shutil.rmtree(top)


def release_watch_cases(nr):
    """What the check does not see is said, and a word that nothing came of."""
    w = Week(nr, files=2)
    w.night(0, "r1")
    # the sign-in of gh has ended: the check would read no release and say nothing
    p = nr.Probes()
    refused = lambda words, code=1: mock.patch.object(nr.subprocess, "run", return_value=mock.Mock(returncode=code, stdout="", stderr=words))     # noqa: E731
    for words in ("gh: Bad credentials (HTTP 401)\nTry authenticating with:  gh auth login\n", "To get started with GitHub CLI, please run:  gh auth login\n"):
        p = nr.Probes()
        with refused(words):
            ok(p.release("a/b") is None and p.signed_out and not p.unread, "gh answers that nobody is signed in: known as that")
    p = nr.Probes()
    with refused("error connecting to api.github.com\n"):
        ok(p.release("a/b") is None and not p.signed_out and p.unread == {"a/b": "error connecting to api.github.com"}, "no net is no lapsed sign-in")
    w.given = {"signed_out": "gh: Bad credentials (HTTP 401)"}
    c = w.calls(at(0))
    ok(list(c) == ["signin:gh"] and c["signin:gh"].step == f"cd {w.root} && gh auth login -h github.com" and "no release of any engine is looked at" in c["signin:gh"].what,
       "a person signs in again, with the command")
    p = nr.Probes(w.save())
    p.signed_out, p.unread = None, {"a/b": "error connecting to api.github.com"}
    f = nr.build(w.schedule, at(0), p)
    ok(not [x for x in f["findings"] if x.person] and any(x.id == "unread:releases" and "a/b could not be read: error connecting" in x.what for x in f["findings"]),
       "releases that could not be read for want of a net: a line of the sheet, nobody is called")

    # a request that got its word, and nothing came of it
    folder = os.path.join(w.root, "requests", "x-v9.1")
    w.write("ops/local-paths.json", json.dumps({"version_requests": os.path.dirname(folder)}))
    w.write("requests/x-v9.1/REQUEST.json", json.dumps({"version": "v9.1"}))
    w.write("requests/x-v9.1/WORD.json", json.dumps({"at": at(0).isoformat()}))
    w.given = {}
    ok("word:x-v9.1" not in w.calls(at(2)), "a word two days old: its build may still come")
    c = w.calls(at(4))
    ok("word:x-v9.1" in c and "got its word on 03-02 and no pin and no record names 9.1 yet" in c["word:x-v9.1"].what and c["word:x-v9.1"].step.endswith("x-v9.1/SUMMARY.md"),
       "after three days: a person")
    w.given = {"pins": '{"x": "v9.10"}'}
    ok("word:x-v9.1" in w.calls(at(4)), "the pin of another version that begins the same is not its build")
    w.given = {"pins": '{"x": "v9.1"}'}
    ok("word:x-v9.1" not in w.calls(at(4)), "a pin names it: done")
    shutil.rmtree(os.path.dirname(folder))
    w.write("ops/local-paths.json", "{}")

    # the command for a new release: version-trigger needs the file of the newest versions, and a folder outside the checkout
    away = tempfile.mkdtemp()
    for given, works in ((None, False), (os.path.join(w.root, "logs", "releases"), False), (away, True)):
        w.write("ops/local-paths.json", json.dumps({"version_requests": given} if given else {}))
        w.given = {"releases": {nr.RELEASES[0]: {"tag": "v99.1.0", "at": at(0).timestamp()}}}
        f = w.calls(at(4))[f"release:{nr.RELEASES[0]}"]
        ok((f.step == f"cd {w.root} && ./bench release-watch --json /tmp/upstream.json; ./bench version-trigger run --upstream /tmp/upstream.json --out {away}") if works
           else (f.step == nr.look("ops/local-paths.json") and "outside this checkout" in f.then),
           "a new release: the printed step works, or says which folder has to be named first")
    w.write("ops/local-paths.json", "{}")
    os.rmdir(away)

    # a release that a step has in hand is an empty folder with its name
    folder = os.path.join(w.root, "logs", "releases", "x-v3")
    os.makedirs(folder)
    os.utime(folder, (at(0).timestamp(),) * 2)
    ok("hand:x-v3" not in w.calls(at(4)), "taken up four days ago: it may take that long")
    c = w.calls(at(6)), nr.build(w.schedule, at(11), nr.Probes(w.save()))
    ok("hand:x-v3" not in c[0] and any(x.id == "hand:x-v3" and x.person and "was taken up on 03-02 and no request came" in x.what and x.step == f"cd {w.root} && rmdir {folder}" for x in c[1]["findings"]), "after ten days without a request: a person")
    shutil.rmtree(os.path.join(w.root, "logs", "releases"))

    # an engine that is out every day: how old our pin is counts, not that there is a newer one
    engine, repo = next(iter(nr.DAILY.items()))
    lock = lambda **pins: json.dumps({"arms": {engine: {k: {"tag": v, "since": f"{d:%F}"} for k, (v, d) in pins.items()}}})      # noqa: E731
    w.given = {"releases": {repo: {"tag": "b9", "at": at(3).timestamp()}}, "lock": lock(android=("b1", at(-10)), mac=("b1", at(-10)))}
    ok(f"pin:{engine}" not in w.calls(at(4)), "a pin two weeks old and a newer release: nothing")
    w.given["lock"] = lock(android=("b1", at(-18)), mac=("b1", at(-18)))
    c = w.calls(at(4))
    ok(f"pin:{engine}" in c and "b1 (pinned 02-12), 22 days old; b9 is out since Thu 03-05" in c[f"pin:{engine}"].what, "a pin more than three weeks old: a person, with both versions")
    w.given["releases"][repo]["at"] = at(-20).timestamp()
    ok(f"pin:{engine}" not in w.calls(at(4)), "nothing newer is out than what is pinned: nothing")
    w.given = {"lock": lock(android=("b2", at(-5)), mac=("b1", at(-18)), ios=("b2", at(-5)))}
    c = {x.id: x for x in w.facts(at(4))["findings"]}
    ok(f"apart:{engine}" in c and not c[f"apart:{engine}"].person and "stands at b2 on android, ios since 02-25 and still at b1 on mac" in c[f"apart:{engine}"].what, "moved on some platforms only, for more than a week: a line")
    w.given = {"lock": lock(android=("b2", at(1)), mac=("b1", at(-18)))}
    ok(f"apart:{engine}" not in {x.id for x in w.facts(at(4))["findings"]}, "moved on one platform three days ago: the others may follow")
    w.given = {"lock": "{broken"}
    ok(not [i for i in [x.id for x in w.facts(at(4))["findings"]] if i.startswith(("pin", "apart"))], "a lock file that cannot be read: nothing is made up")


def untold_cases(nr):
    """A call that reaches nobody."""
    w = Week(nr, files=2)
    w.night(0, "r1", words="ok; skipped, side build not on the phone: dashboard-text-v1-android-r2.cells")
    sheet, last = (lambda: open(w.saved("2026-03-02.md")).read()), (lambda: json.load(open(w.saved("last.json"))))
    for paths, why in (({}, "no morning_call in ops/local-paths.json"), ({"morning_call": "echo no route >&2; exit 3"}, "called (exit 3): no route")):
        w.write("ops/local-paths.json", json.dumps(paths))
        rc, _ = w.main_run(at(0))
        ok(rc == 1 and sheet().startswith("# Mon 03-02 08:30: nobody was told\n") and why in sheet().split("\n")[2], f"nobody was told ({why}): the first line of the sheet, exit 1")
        ok("nobody was told of 1 finding: " in open(w.saved("FAILED")).read().splitlines()[-1] and last()["called"] == 0 and last()["sent"] is False and last()["untold"] == 1,
           "a line in FAILED, and last.json counts no call")
    ok("(1 new)" in sheet() and "side build" in sheet(), "what the person should have heard stands below it")
    got = os.path.join(w.root, "called.txt")
    w.write("ops/local-paths.json", json.dumps({"morning_call": f"cat >> {got}"}))
    rc, _ = w.main_run(at(1))
    ok(rc == 0 and "side build" in open(got).read() and last()["sent"] is True, "the next report calls again")
    w = Week(nr, files=2)
    w.night(0, "r1")
    w.write("ops/local-paths.json", "{}")
    rc, _ = w.main_run(at(0))
    ok(rc == 0 and last()["sent"] is None and "morning_call (a call reaches nobody)" in open(w.saved("2026-03-02.md")).read(), "nobody to call, and no command that could: said before it is needed")


def program_cases(nr):
    w = Week(nr, files=2)
    w.night(0, "r1")
    text = "x-v2: 14 lines beside the pin are on main, 9 of 9 checks passed; out again: python3 scripts/release_road.py drop x-v2"
    w.row("release-road", at(0, "05:35"), at(0, "05:40"), words=text)
    f = w.facts(at(0))
    ok(any(text in x for x in f["ran"]) and not [x for x in f["findings"] if x.person], "a push of the release road stands in the sheet whole, also when all went well")
    w.row("release-road", at(0, "06:00"), at(0, "06:05"), "HELD", "x-v2: the patch does not apply; waits for a person")
    ok(starts(w.calls(at(0)), "person"), "its line that waits for a person: a person")

    w = Week(nr, files=2)
    w.night(0, "r1")
    log, last = w.write("program.log", ""), os.path.join(w.root, "program.last")

    def program(lines, done):
        w.write("program.log", "".join(f"{stamp(t)} {ln}\n" for t, ln in lines))
        if done:
            w.write("program.last", f"{stamp(done)} rc=0\n")
        elif os.path.exists(last):
            os.remove(last)
    w.write("ops/local-paths.json", json.dumps({"morning_logs": [
        {"name": "program A", "log": log, "last": last, "silent_hours": 3, "person": {"refused": 2, "NOT ready": 1, "failed": 1}},
        {"name": "road", "ledger": "release-road", "silent_hours": 26}]}))
    w.row("release-road", at(0, "05:35"), at(0, "05:40"), words="no release newer than its pin")
    program([(at(0, "04:00"), "07 entered x-1 Model 1B 4-bit")], at(0, "08:10"))
    f = w.facts(at(0))
    ok(any("program A: 04:00 07 entered x-1" in x for x in f["ran"]) and any("last complete run 03-02 08:10 rc=0" in x for x in f["ran"])
       and not [x for x in f["findings"] if x.person], "a named program's steps and its last complete run stand in the sheet")
    program([(at(0, "04:00"), "07 refused rc=1 no room")], at(0, "08:10"))
    ok(not w.calls(at(0)), "a word that counts from its second day: not on the first")
    program([(at(0, "04:00"), "07 refused rc=1 no room"), (at(1, "04:00"), "07 refused rc=1 no room")], at(1, "08:10"))
    w.night(1, "r2")
    w.row("release-road", at(1, "05:35"), at(1, "05:40"))
    ok(starts(w.calls(at(1)), "log"), "on the second day: a person")
    program([(at(1, "04:00"), "07 ready x-1 failed before, runs now")], at(1, "08:10"))
    ok(not w.calls(at(1)), "a word inside the text of another step is none")
    program([(at(1, "04:00"), "07 entered x-1 x")], at(1, "05:00"))
    ok(starts(w.calls(at(1)), "silent") and "03-03 05:00" in w.calls(at(1))["silent:program A"].what, "its last complete run is too old: it does not run, though no error says so")
    program([(at(0, "04:00"), "-- stopped the page could not be read"), (at(1, "07:00"), "-- stopped the hub does not answer")], at(1, "05:00"))
    ok("it says: stopped the hub does not answer" in w.calls(at(1))["silent:program A"].what, "with the newest reason it gave")
    program([], None)
    ok("no complete run on record" in w.calls(at(1))["silent:program A"].what, "it never ran to its end")
    program([], at(2, "08:10"))
    w.night(2, "r1")
    ok(list(w.calls(at(2))) == ["silent:road"], "a program that writes ledger lines: judged by its last one")


def phone_cases(nr):
    w = Week(nr, files=2, free_floor_gib=10)
    w.night(0, "r1")
    w.given = {"phones": {"p1": {"state": None}}}
    ok(starts(w.calls(at(0)), "phone"), "a phone that does not answer while runs are left: a person")
    w.given = {"phones": {"p1": {"state": "device", "free_gb": 5}}}
    ok(starts(w.calls(at(0)), "space"), "a phone under its floor of free space")
    hold = {"pid": 7, "script": nr.job.LINE_SCRIPT, "started": stamp(at(0, "02:00"))}
    w.given = {"phones": {"p1": {"state": "device", "free_gb": 50, "hold": hold}}}
    ok(not w.calls(at(0)), "still held half an hour past its time: not yet")
    ok(starts(w.calls(at(0, "10:30")), "hold") and w.calls(at(0, "10:30"))["hold:p1"].step == "ps -o pid,etime,args -p 7", "held by the job hours past its time: a person")
    w.given = {"phones": {"p1": {"state": "device", "hold": dict(hold, script="other work")}}}
    ok(not w.calls(at(0, "10:30")) and any("held now by other work" in x for x in w.facts(at(0, "10:30"))["stopped"]), "held by other work in the daytime is said, no more")
    w.given = {"mac_free_gb": 3}
    ok(starts(w.calls(at(0)), "space"), "this computer's disk under what a night needs")
    w.night(1, "r2")
    w.given = {"phones": {"p1": {"state": None}}}
    ok(not w.calls(at(1)), "a phone that does not answer with its week done calls nobody")

    # the live answers: nothing is started on a phone somebody holds
    ran = []

    class Live(nr.Probes):
        def run(self, cmd, cwd=None, limit=None):
            ran.append(cmd)
            return "List\nS1\tdevice\n" if cmd[-1] == "devices" else "/dev 1 1 9000000 1% /data"
    dev = w.schedule["devices"]["p1"]
    ok(Live().phone("p1", dev)["free_gb"] == 9.0, "a free phone is asked for its space")
    ran.clear()
    w.write("hold.p1", json.dumps({"pid": os.getpid(), "script": "x"}))
    got = Live().phone("p1", dev)
    ok(got["hold"]["script"] == "x" and got["state"] == "device" and all("shell" not in c for c in ran), "a held one is looked for in the list and left alone")
    os.remove(dev["hold"])
    with mock.patch.object(nr, "PROBE_S", 0.2):
        t = time.monotonic()
        ok(nr.Probes().run(["sleep", "5"]) is None and time.monotonic() - t < 2, "a question without an answer ends by itself")


def call_cases(nr):
    def f(what="x", said="a", person=True):
        return nr.Finding("id", person, what, "step", said)
    new, state = nr.to_call([f()], {}, at(0))
    ok(len(new) == 1, "a new finding is told")
    new, state = nr.to_call([f("other numbers")], state, at(1))
    ok(new == [], "the same one the next morning is not")
    ok(len(nr.to_call([f(said="a; b")], state, at(2))[0]) == 1, "it says something more: told again")
    ok(nr.to_call([f(said="a")], nr.to_call([f(said="a; b")], state, at(2))[1], at(3))[0] == [], "it says less: not told")
    ok(len(nr.to_call([f()], nr.to_call([f()], state, at(6))[1], at(7))[0]) == 1, "it still stands after seven days: told again")
    gone = nr.to_call([], state, at(2))[1]
    ok(nr.to_call([f()], gone, at(2, "20:00"))[0] == [] and len(nr.to_call([f()], nr.to_call([], gone, at(4))[1], at(4))[0]) == 1,
       "gone for a morning and back is the same one; gone for days and back is new")
    ok(nr.to_call([f(person=False)], {}, at(0))[0] == [], "what heals by itself is not told")
    out = nr.Finding("release:x", True, "x", "step", "v2")
    ok(nr.to_call([out], nr.to_call([out], nr.to_call([out], {}, at(0))[1], at(6))[1], at(13))[0] == [] and len(nr.to_call([out], nr.to_call([out], nr.to_call([out], {}, at(0))[1], at(13))[1], at(14))[0]) == 1,
       "a release that nobody took up stands and gets no worse: again after 14 days, not after seven")

    w = Week(nr, files=2)
    w.night(0, "r1")
    ok(w.main_run(at(0)) == (0, ""), "all is well: no word to anyone")
    text = open(w.saved("2026-03-02.md")).read()
    heads = ["## 1. Should have run", "## 2. Ran", "## 3. Pages published", "## 4. What stopped", "## 5. Who moves next"]
    ok(all(h in text for h in heads) and [text.index(h) for h in heads] == sorted(text.index(h) for h in heads), "the sheet of the day is written, in its order")
    ok(text.startswith("# Mon 03-02 08:30: nobody is needed\n\nThe night made 1 of the 1 runs planned for it.\n") and "p1: r1: OK, 02:00-05:30" in text and "by itself: Tue 03-03 02:00" in text,
       "it says what was planned, what ran and what comes next")
    ok("Nights without a hand, this week: Phone 1 1 of 1, all phones 1 of 1" in text and "whole rehearsals passed: none on record" in text, "its counts")
    got = os.path.join(w.root, "called.txt")
    w.write("ops/local-paths.json", json.dumps({"morning_call": f"cat >> {got}; exit 3"}))
    w.ledger[0] = w.ledger[0].replace("\tok\t", "\tok; skipped, side build not on the phone: dashboard-text-v1-android-r2.cells\t")
    w.main_run(at(0))
    w.main_run(at(0))
    ok(open(got).read().count("a person is needed") == 2, "a call-out whose command failed is made again")
    w.write("ops/local-paths.json", json.dumps({"morning_call": f"cat >> {got}"}))
    w.main_run(at(0))
    w.main_run(at(0))
    ok(open(got).read().count("a person is needed") == 3 and f"   no command: look at {w.root}/android/README.md\n   Then: its part 'Side builds'" in open(got).read(), "one that arrived is not; it carries the step")
    before = sorted((n, open(w.saved(n)).read()) for n in os.listdir(w.saved("")))
    rc, out = w.main_run(at(1), "--print-only")
    ok(rc == 0 and "## 4. What stopped" in out and before == sorted((n, open(w.saved(n)).read()) for n in os.listdir(w.saved(""))), "--print-only writes nothing")
    ok(w.main_run(at(1, "01:00"), "--if-missed") == (0, "") and not os.path.exists(w.saved("2026-03-03.md")), "--if-missed: the last report is young, nothing")
    rc, _ = w.main_run(at(2), "--if-missed")
    ok(rc == 0 and os.path.exists(w.saved("2026-03-04.md")) and "made no report between 03-02 08:30 and now" in open(w.saved("2026-03-04.md")).read(),
       "--if-missed: no report for more than a day, so it makes one, which says so")
    # the live way, without --at: every question to git, the phones and upstream goes unanswered, and the last report is months old
    w.write("logs/dashboard-job/morning/last.json", json.dumps({"at": "2026-03-04T08:30:00"}))
    w.save()
    with mock.patch.object(nr.Probes, "run", lambda self, cmd, cwd=None, limit=None: None), mock.patch.object(nr.job, "launchd_loaded", lambda label: True), \
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        rc = nr.main(["--if-missed"])
    today = w.saved(f"{datetime.datetime.now():%F}.md")
    ok(rc == 0 and os.path.exists(today) and "origin/main could not be read" in open(today).read(), "live, with nothing answering and the last report long ago: a whole sheet all the same")
    w.write("logs/dashboard-job/morning/last.json", json.dumps({"at": f"{at(2).isoformat()}"}))

    last = open(w.saved("last.json")).read()
    with mock.patch.object(nr, "build", side_effect=ValueError("bad")):
        rc, out = w.main_run(at(3))
    ok(rc == 1 and "ValueError: bad" in open(w.saved("FAILED")).read() and open(w.saved("last.json")).read() == last,
       "it breaks: exit 1, a line in FAILED, and last.json stays old for --if-missed")
    ok(open(got).read().count("the morning check itself broke, its last whole report is of 03-04 08:30: ValueError: bad") == 1, "... and a person hears of it the same morning")

    def stuck(*_):
        while True:
            with contextlib.suppress(Exception):    # what a broad except in the job's functions does to one alarm
                time.sleep(90)      # long, so that a full machine's delay is not taken for it
                return None
            time.sleep(90)
    with mock.patch.object(nr, "BUDGET_S", 0.3), mock.patch.object(nr, "build", stuck):
        t = time.monotonic()
        rc, _ = w.main_run(at(3))
    ok(rc == 1 and time.monotonic() - t < 80, "it does not end by itself: cut at its budget, though something on the way swallows the first alarm")
    ok("Overrun" in open(w.saved("FAILED")).read(), "and it says so")

    def late(*a, **k):
        t = time.monotonic()
        while time.monotonic() - t < 1:
            time.sleep(0.01)
        return real(*a, **k)
    real = nr.build
    with mock.patch.object(nr, "SLOW_S", 0.2), mock.patch.object(nr, "build", late):
        w.main_run(at(3))
    sheet = open(w.saved("2026-03-05.md")).read()
    ok("this check itself was slow: " in sheet and "after 0.2 s it was at " in sheet, "slow, and not over its budget: a whole sheet, which says so and where it was")
    import night_report_guard
    ok(night_report_guard.LIMIT_S > nr.BUDGET_S + 60, "the program around it waits longer than the check itself")
    n = open(got).read().count("the morning check itself")
    with mock.patch.object(nr, "build", side_effect=ValueError("bad")):
        w.main_run(at(4))
        w.main_run(at(5))
    ok(n == 1 and open(got).read().count("the morning check itself") == 1, "broken on the next mornings too: the call about itself is made once")


def job_cases(nr):
    """The shared firing's last step (dashboard_job.morning_check_missed)."""
    job = nr.job
    w = Week(nr, files=1, auto=False)
    w.save()
    other = w.write("other-schedule.json", json.dumps(w.schedule))

    def fire(*argv):
        ran = []
        with mock.patch.object(sys, "argv", ["dashboard_job.py", *argv]), mock.patch.object(job, "morning_check_missed", lambda: ran.append(1)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = job.main()
            except SystemExit as e:
                code = e.code
        return code, len(ran)
    ok(fire("auto") == (0, 1), "the shared firing ends with the check that was missed")
    ok(fire("auto", "--dry-run") == (0, 0), "a dry run does not")
    ok(fire("auto", "--schedule", other) == (0, 0), "nor one with another schedule (a test, a trial)")
    asked = []

    def popen(cmd, **kw):       # no wait, no pipe of this process: while it lives every post takes it for a sitting
        asked.append(cmd[1:] if kw.get("start_new_session") and kw["stdout"] is not subprocess.PIPE else kw)
        raise OSError("no such file")
    with mock.patch.object(job.subprocess, "Popen", popen), contextlib.redirect_stdout(io.StringIO()):
        try:
            job.morning_check_missed()
        except OSError:
            asked.append("the firing broke with it")
    ok(asked == [[os.path.join(job.ROOT, "scripts", "night_report.py"), "--if-missed"]], "it asks for the missed report only, waits for nothing, and a check that does not start does not break the firing")


def second_firing_cases(nr):
    """The phone's own 02:00 firing breaks, and its 05:30 firing leaves a line."""
    for verdict, words in (("OK", "ok"), ("BUSY", "no part left to run now: r2")):
        w = Week(nr, files=5, own=True, slots=("02:00", "05:30"))
        w.given = {"installed": {LABEL + ".p1": at(-9).timestamp()}}
        w.night(0, "r1", only="p1")
        w.choice(at(1, "02:00"), "p1", only="p1")
        w.log("p1", at(1, "02:20"), "round 1")
        err = w.write("logs/dashboard-job/launchd.p1.err", "Traceback (most recent call last):\n  File x\nOSError: [Errno 5] Input/output error\n")
        os.utime(err, (at(1, "02:21").timestamp(),) * 2)
        w.night(1, "r2", verdict, words, only="p1", clock="05:30", hours=2)
        f = w.facts(at(1))
        ok(any(x.id == "crash:p1" and x.person for x in f["findings"]) and any("it chose p1 and left no result line" in x for x in f["stopped"]),
           f"a firing that broke is named and a person called, whatever line the next one left ({verdict})")


def one_state_cases(nr):
    """One run of the check reads a file once, and sees it in one state."""
    names, asked = ("load_rows", "load_cells"), collections.Counter()
    real = {n: getattr(nr.job, n) for n in names}

    def counted(name):
        def f(*a, **k):
            asked[name, str(a[0]) if a else ""] += 1
            return real[name](*a, **k)
        return f
    w = Week(nr, files=3)
    dev = w.schedule["devices"]["p1"]
    dev.update(split=[dict(cells=p["cells"], min_free_gb=0, expected_hours=0.5) for p in dev.pop("parts")], extra_cells=[], cells="matrices/whole.cells")
    w.night(0, "r1")
    with mock.patch.multiple(nr.job, **{n: counted(n) for n in names}):
        whole = w.facts(at(0))
    ok(len(asked) > 3 and max(asked.values()) == 1, f"the summary and each list are read once in a run, however many nights are looked at ({asked.most_common(3)})")
    ok(all(getattr(nr.job, n) is real[n] for n in names) and not getattr(nr, "ANSWERS", None), "after it the job's functions read for themselves again")

    # the one row of a list is taken out while the check runs
    path = os.path.join(w.root, "matrices", "dashboard-text-v1-android-r3.cells")
    text = open(path).read()
    other = w.write("matrices/other.cells", text.rstrip() + " exclude=gone\n")

    def once_then_gone(p, *a, **k):
        got = real["load_cells"](p, *a, **k)
        if str(p) == path and os.path.exists(other):
            os.replace(other, path)     # as a checkout does it: not by this program
        return got
    said = lambda f: (f["head"], f["verdicts"], f["should"], f["stopped"], f["counts"], [x._replace(names=()) for x in f["findings"]])     # noqa: E731
    with mock.patch.object(nr.job, "load_cells", once_then_gone):
        ok(said(w.facts(at(0))) == said(whole), "a list that changes while the check runs: the sheet holds its first state alone")
    ok(open(path).read() != text and said(w.facts(at(0))) != said(whole), "... and the next run sees the new one")
    w.write("matrices/dashboard-text-v1-android-r3.cells", text)

    seen, keep = {}, getattr(nr, "kept", None)

    def watched(key, question, answer):
        new, got = key not in nr.ANSWERS, keep(key, question, answer)
        if new:
            seen[key] = got, copy.deepcopy(got)
        return got
    with mock.patch.object(nr, "kept", watched, create=True):
        w.facts(at(0))
    ok(len(seen) > 10 and all(a == b for a, b in seen.values()), f"nobody changes an answer that the next one gets too ({len(seen)} kept)")
    with mock.patch.object(nr, "known_now", side_effect=nr.Overrun("over")), contextlib.suppress(nr.Overrun):
        nr.build(w.schedule, at(0), nr.Probes(w.save()))
    ok(all(getattr(nr.job, n) is real[n] for n in names) and not getattr(nr, "ANSWERS", None), "a run that is cut leaves nothing of it behind")


def join_cases(nr):
    """What the other parts of the job leave: their own lines, lists and classes."""
    w = Week(nr, files=7, own=True)
    w.schedule["evening_send"] = {"from": "20:30", "until": "01:50"}
    w.given = {"installed": {LABEL + ".p1": at(-2).timestamp()}}
    w.night(0, "r1", only="p1")
    said = lambda t, part="ran": [x for x in w.facts(t)[part] if "evening step" in x]      # noqa: E731
    ok(said(at(0), "stopped") == ["p1: the evening step of Sun 03-01 20:30 never came (is " + LABEL + ".p1.evening loaded?); the night sends its files itself"]
       and not [x for x in w.calls(at(0)).values() if "evening" in x.what], "no log of the evening step: said, and nobody is called for it")
    w.log("p1-evening", at(0, "20:30"), "evening send p1 (Phone 1)")
    w.log("p1-evening", at(0, "21:10"), "=== evening send done: 2 files sent ahead for 2026-03-03; stopped: the phone is busy")
    ok(len(said(at(1))) == 1 and "2 files sent ahead for 2026-03-03; stopped: the phone is busy (21:10)" in said(at(1))[0], "its last word stands in the sheet")
    w.schedule["no_send_window"] = {"from": "02:00", "to": "08:00"}
    e = w.calls(at(1))
    ok("evening:p1" not in e, "a step that ran is no finding, whatever the window")
    log = os.path.join(w.root, "logs/dashboard-job/2026-03-02-p1-evening.log")
    os.rename(log, log + ".x")
    e = w.calls(at(1))
    ok("evening:p1" in e and "the night sends no model file itself" in e["evening:p1"].what and e["evening:p1"].step == f"launchctl print gui/$(id -u)/{LABEL}.p1.evening",
       "it never came, and the night may send nothing itself: a person")
    os.rename(log + ".x", log)
    w.schedule.pop("no_send_window")
    # a phone that has no room for a list: the evening step's own ledger line, with the GB it lacks
    w.night(1, "r2", only="p1")
    room = ("evening step: no room on the phone for r3: 16.4 GB free, needs 18.0 GB, evening {} (the copies of the other weekly runs taken as gone); "
            "expected tonight: r4; asked again every evening; by a person: free the difference on the phone")
    w.row("p1", at(1, "20:30"), at(1, "20:41"), "DEVICE", room.format(1), campaign="")
    f = w.facts(at(2))
    ok(any("no room on the phone for r3" in x for x in f["ran"]) and not [x for x in f["findings"] if x.id == "room:p1"] and not any("by hand" in x for x in f["ran"])
       and "Phone 1 2 of 3" in f["first"].split("; last")[0], "one evening without room: in the sheet, no sitting, no hand on the night")
    w.row("p1", at(2, "20:30"), at(2, "20:41"), "DEVICE", room.format(2).replace(" (the copies", "; r2: 16.4 GB free, needs 47.4 GB, evening 1 (the copies"), campaign="")
    c = w.calls(at(3))
    ok("room:p1" in c and "p1 has no room for r3 (16.4 GB free, 18.0 GB needed, 2 evenings in a row)" == c["room:p1"].what
       and c["room:p1"].then.startswith("free 1.6 GB for r3 on p1") and c["room:p1"].step == f"no command: look at {w.root}/logs/dashboard-job/2026-03-04-p1-evening.log" and not starts(c, "person"), "two evenings in a row: a person, for that list alone")
    w.row("p1", at(2, "15:00"), at(2, "15:09"), "DEVICE", room.format(1), campaign="")
    ok(not [x for x in w.facts(at(3))["ran"] if "by hand" in x], "an evening step at another hour is known by its words")
    w.schedule.pop("evening_send")
    ok(not said(at(1)) and not said(at(1), "stopped"), "no evening step in the schedule: nothing about it")

    # the agent's file was written again after a night that the phone's own firing missed
    w = Week(nr, files=4, own=True)
    w.given = {"installed": {LABEL + ".p1": at(1, "07:30").timestamp()}}
    w.choice(at(1, "02:00"), None, p1=("candidate", "[own firing 02:00: next 2026-03-04 02:00] last admitted x; r1 pending this week"))
    ok("firing:p1" in w.calls(at(1)), "launchd held the phone's own firing that night, the shared one says so: it never came, whatever the file's time is")
    with mock.patch.object(nr.os, "stat", lambda path: mock.Mock(st_mtime=200, st_birthtime=100)):
        ok(nr.Probes().installed("x").timestamp() == 100, "a file that was copied over keeps the time it was put in place")
    # the phone's own firing broke, and the shared one left a line of its own that night
    w = Week(nr, files=4, own=True)
    w.choice(at(0, "02:00"), only="p1")
    w.choice(at(0, "02:00"), None)
    w.row("auto", at(0, "02:00"), at(0, "04:10"), "BUSY", "no device to measure now", campaign="")
    ok(any("it chose p1 and left no result line" in x for x in w.facts(at(0))["stopped"]), "the shared firing's line does not stand for a phone's own firing that left none")

    # timers of its own from one day on: the nights before belong to the shared firing
    w = Week(nr, files=4, own=True)
    w.given = {"installed": {LABEL + ".p1": at(2, "15:00").timestamp()}}
    w.night(0, "r1")
    w.choice(at(1, "02:00"), None, p1=("busy", "device held by pid 5 (other)"))
    w.night(2, "r2")
    w.choice(at(3, "02:00"), None)
    f = w.facts(at(3))
    c = {x.id: x for x in f["findings"] if x.person}
    ok("firing:p1" in c and "the firing of p1 due 03-05 02:00 never came" in c["firing:p1"].what, "the first night with a timer of its own and no line of it: named, a person")
    ok("Phone 1 2 of 4" in f["first"].split("; last")[0] and any("night of Tue 03-03: held" in x for x in f["stopped"]) is False,
       "the nights before the timers are judged by the shared firing that took them")
    w.night(3, "r3", only="p1")
    ok(not w.calls(at(3)) and "Phone 1 3 of 4" in w.facts(at(3))["first"], "it came: nothing to call")
    t = at(4, "02:00")
    w.choice(t, None, p1=("busy", "device held by pid 5 (other)"))
    w.choice(t, None, only="p1", p1=("busy", "device held by pid 5 (other)"))
    w.row("p1", t, t + 2 * H, "BUSY", "device held by pid 5 (other)", campaign="")
    f = w.facts(at(4))
    ok(any(x.startswith("p1: no run: BUSY") and "by hand" not in x for x in f["ran"]) and "Phone 1 3 of 5" in f["first"]
       and any(x.startswith("p1, night of Fri 03-06: lost, held") for x in f["ran"]), "its own timer found the phone taken: a lost night, nobody's hand")

    w = Week(nr, files=5, own=True)
    w.given = {"installed": {LABEL + ".p1": at(1, "15:00").timestamp()}}
    w.night(1, "r1")
    w.night(2, "r2", only="p1")
    w.choice(at(2, "02:00"), None)
    ok("Phone 1 2 of 3" in w.facts(at(2))["first"].split("; last")[0], "a night the shared firing never came, before the timers: lost for the phone")

    w = Week(nr, files=3, own=True)
    w.night(0, "r1", only="p1")
    w.choice(at(0, "02:00"), None)
    w.choice(at(1, "02:00"), None)
    w.row("p1", at(1, "02:00"), at(1, "02:01"), "NOTHING", "nothing to measure; the checkout stayed behind origin/main: local changes in bench", campaign="")
    f = w.facts(at(1))
    ok(not [x for x in f["findings"] if x.person] and any("measured nothing: nothing to measure" in x for x in f["stopped"])
       and any("firing p1 02:00: came, 02:00, NOTHING" in x for x in f["should"]), "a firing with nothing to measure came, and says why its checkout stayed behind")
    w.ledger[-1] = w.ledger[-1].replace("nothing to measure; the checkout stayed behind origin/main: local changes in bench", "the checkout is on 0a1b2c3d, the job does not start with it")
    c = w.calls(at(1))
    w.ledger.append(w.ledger[-1].replace("NOTHING", "DIED").replace("the checkout is on 0a1b2c3d, the job does not start with it",
                                                                    "`dashboard-job auto --only p1` ended without a word of its own (exit 1): KeyError: 'x'; the checkout is on 0a1b2c3d"))
    ok("KeyError: 'x'" in getattr(w.calls(at(1)).get("crash:p1"), "what", ""), "a job that ended without a word of its own: a person the same morning")
    w.ledger[-1] = w.ledger[-1].replace("exit 1", "signal 15")
    ok("crash:p1" not in w.calls(at(1)), "... not when a signal ended it: the next firing starts again")
    w.ledger.pop()
    ok(starts(c, "start") and "0a1b2c3d" in c["start"].what and "Phone 1 1 of 2" in w.facts(at(1))["first"], "a checkout the job does not start with: a person the same morning, and the night is lost")
    w.ledger.pop()
    w.posts[-1].update(note="x; the checkout is on 9f8e7d6c, the weekly job does not start with it (exit 1; repair before tonight)")
    ok("the checkout is on 9f8e7d6c" in getattr(w.calls(at(0)).get("start"), "what", ""), "the post brought in a commit the job does not start with: a person")
    ok("start" in w.calls(at(1, "05:00")), "... the next morning too")
    w.night(1, "r2", only="p1", hours=2.5)
    ok("start" not in w.calls(at(1, "05:00")), "... and nobody once a sitting has run since")

    w = Week(nr, files=7)
    w.night(0, "r1")
    t = at(0, "20:00")
    w.row("p1", t, t + 0.2 * H, "EVENING", "evening send exit 0; the checkout stayed behind origin/main: local changes in bench")
    f = w.facts(at(1, "01:00"))
    ok(any("the evening step" in x for x in f["ran"]) and dict(f["counts"])["nights without a hand, this week"].startswith("Phone 1 1 of 1"),
       "the evening step's line is no sitting and no hand on the night")
    ok(any("could not" not in x and "stayed behind origin/main" in x and "local changes in bench" in x for x in f["stopped"]) and not w.calls(at(1, "01:00")),
       "a checkout that stayed behind main once: said, the next firing tries again")
    for d in (1, 2):
        w.night(d, f"r{d + 1}", words="ok; the checkout stayed behind origin/main: local changes in bench")
    c = w.calls(at(2))
    ok(starts(c, "stayed") and "git -C" in c["stayed"].step, "three days in a row: it measures old lists and looks well, a person")

    w = Week(nr, files=7)
    w.night(0, "r1")
    for h in range(4):
        w.row("release-road", at(0, f"0{h}:10"), at(0, f"0{h}:11"), "OK", "no release newer than its pin")
    w.row("release-road", at(0, "04:10"), at(0, "04:11"), "HELD", "engine-v2: its checks failed")
    lines = [x for x in w.facts(at(0))["ran"] if x.startswith("release-road")]
    ok(len(lines) == 2 and "00:10-03:11, 4 times: no release newer" in lines[0], "a program that ticks all day is one line as long as it says the same")
    news = [{"device": "release-road", "what": "engine-v1", "why": "", "since": "2026-03-02 01:00:00", "next": "", "person": False, "step": ""},
            {"device": "release-road", "what": "engine-v2", "why": "its checks failed twice", "since": "2026-03-02 04:10:00", "next": "", "person": True, "step": "read what its check says"}]
    ok(not w.calls(at(0)), "held, and it tries again: nobody")
    with mock.patch.object(nr, "release_road", mock.Mock(NAME="release-road", news=lambda top, since: news)):
        c = w.calls(at(0))
        ok(list(c) == ["person:release-road:engine-v2"] and c["person:release-road:engine-v2"].step == f"cd {w.root} && python3 scripts/release_road.py retry engine-v2"
           and "read what its check says" in c["person:release-road:engine-v2"].then, "what the road of new releases says waits for a person is called with its own step")

    # a program that stands still says so once in a file, and no more
    w = Week(nr, files=7)
    w.night(0, "r1")
    w.write("ops/local-paths.json", json.dumps({"morning_marks": [{"name": "release", "files": os.path.join(w.root, "watch", "*.STOP"), "hours": 24},
                                                                  {"name": "second set", "files": os.path.join(w.root, "watch", "again"), "hours": 48, "step": "bash ~/mend.sh {file}"}]}))
    ok(not w.calls(at(0)), "nothing stands still: nothing is said")
    for name, words, hours in (("v2.STOP", "\nthe build failed twice\nmore\n", 25), ("v3.STOP", "just now\n", 23), ("again", "v2-b\n", 47)):
        path = w.write(f"watch/{name}", words)
        os.utime(path, (at(0).timestamp() - hours * 3600,) * 2)
    c = w.calls(at(0))
    ok(list(c) == ["mark:release:v2.STOP"] and "v2.STOP stands since 03-01 07:30: the build failed twice" in c["mark:release:v2.STOP"].what
       and c["mark:release:v2.STOP"].step == f"no command: look at {w.root}/watch/v2.STOP"
       and c["mark:release:v2.STOP"].then == f"when it is repaired: rm {w.root}/watch/v2.STOP", "one that stands for more than its hours: since when, its first line, what to do")
    os.utime(path, (at(0).timestamp() - 49 * 3600,) * 2)
    ok(w.calls(at(0))["mark:second set:again"].step == f"bash ~/mend.sh {w.root}/watch/again", "each kind of file has its own hours and its own step")

    # nobody reads the calls for hours: the nights read as their own records say
    def week_of(call):
        w = Week(nr, files=7)
        w.write("ops/local-paths.json", json.dumps({"morning_call": call}))
        got = []
        for d in range(4):
            if d == 1:
                w.night(d, verdict="TIMEOUT", words="ran out of time")
            else:
                w.night(d, f"r{d + 1}")
            rc, _ = w.main_run(at(d))
            sheet = open(w.saved(f"{at(d):%F}.md")).read()
            got.append([ln for ln in sheet.splitlines() if ln.startswith(("Nights without", "| p1", "- p1")) or "sitting" in ln])
        return got, dict(w.facts(at(3))["counts"])["nights without a hand, this week"]
    there, absent = week_of("cat > /dev/null"), week_of("exit 7")
    ok(there == absent and absent[1] == "Phone 1 3 of 4, all phones 3 of 4", "nobody answered any call: every night still reads good or lost by its own records")


def typed_cases(nr):
    w, held = Week(nr, files=3), []
    for d, tag in enumerate(("r1", "r2")):
        held.append(w.night(d, tag, main=False, posted=False))
        w.post(at(d, "05:32"), held[-1:], check="s=HOLD", push="", note="post check (rules: prefill-drop): x")
    x = next(x for x in w.calls(at(1)).values() if x.id.startswith("unposted:"))
    ok("2 captured sessions" in x.what and x.step.endswith(f"/{held[0]}/REVIEW.md") and held[1] not in x.step + x.then and "night-report --print-only" in x.then,
       "two sessions held by one rule: one command, the oldest first, and how to get the next")
    ok(nr.typed("./bench x --y", "a.log") == (f"cd {nr.ROOT} && ./bench x --y", "") and nr.typed("bash ~/t.sh", "a.log") == ("bash ~/t.sh", ""),
       "a command of another part gets its folder, one with whole paths stays as it is")
    ok(nr.typed("python3 a.py 1   or   python3 b.py", "a.log", "/two") == ("cd /two && python3 a.py 1", "or cd /two && python3 b.py"), "of two ways the first is the command")
    ok(nr.typed("tail -n 9 ~/a.log", "b.log") == (f"cd {nr.ROOT} && tail -n 9 ~/a.log", ""), "a command that only reads is one")
    ok(nr.typed("free the difference on the phone", "logs/a.log") == (f"no command: look at {nr.ROOT}/logs/a.log", "free the difference on the phone")
       and nr.typed(None, "/x/a.log") == ("no command: look at /x/a.log", ""), "plain words are no command: said, with the file to look at")


def cloud_cases(nr):
    w = Week(nr, files=7)
    w.night(0, "r1")
    ok(not [x for x in w.facts(at(0))["ran"] if "cloud week" in x], "no timer for rented phones here: nothing about them")
    settings = w.write("cloud/cloud-week.json", json.dumps({"dollars_per_week": 10, "results": "res"}))
    log = os.path.join(w.root, "cloud", "week.log")
    w.given = {"installed": {nr.CLOUD: at(-3, "12:00").timestamp()}, "agents": {nr.CLOUD: {
        "ProgramArguments": ["/x/bench", "cloud-week", "--settings", settings], "WorkingDirectory": "/x y", "StandardOutPath": log, "StartCalendarInterval": {"Hour": 1, "Minute": 0}}}}

    def says(text, t):
        w.write("cloud/week.log", text)
        os.utime(log, (t.timestamp(),) * 2)

    def session(run, device, ended, state="complete", billed=4.5):
        w.write(f"cloud/res/raw/{ended:%F}-{device}/SESSION.json", json.dumps({"run": run, "device": device, "state": state,
                                                                                "ended": ended.astimezone().isoformat(), "money": {"billed": billed}}))
    line = lambda t: next(x for x in w.facts(t)["ran"] if x.startswith("the cloud week: "))      # noqa: E731
    c = w.calls(at(0))
    ok(list(c) == ["cloud:start"] and "at 03-02 01:00: it never was" in c["cloud:start"].what
       and c["cloud:start"].step == f"cd '/x y' && ./bench cloud-week --install-schedule --settings {settings}", "its timer did not start it: a person, with the whole command")
    good = "01:00:03 run 0001: a, b\ncloud-week: run 0001: complete; 9.0 minutes, 9.00 of 10 dollars\n"
    says(good, at(0, "03:00"))
    session("0001", "a", at(0, "02:00"))
    session("0001", "b", at(0, "02:50"))
    ok(not w.calls(at(0)) and "run 0001 of 03-02: a complete, b complete; 9.00 dollars in 7 days of 10; its last start, 03-02 03:00: run 0001: complete" in line(at(0)),
       "started, ended, and what it cost")
    says(good + "01:00:02 run 0002: a\n01:00:09 a-1: sent, about 6 minutes\n", at(1, "01:04"))
    w.night(1, "r2")
    ok(not w.calls(at(1, "03:30")), "a run that said something within three hours is at work")
    c = w.calls(at(1))
    ok(list(c) == ["cloud:end"] and "last heard of 03-03 01:04" in c["cloud:end"].what and c["cloud:end"].step == f"cd '/x y' && ./bench cloud-week --settings {settings}",
       "no last line and silent for hours: it did not end")
    path = w.write("cloud/res/log/0002.txt", "x")
    os.utime(path, (at(1, "07:00").timestamp(),) * 2)
    ok(not w.calls(at(1)), "its own log file still grows: at work")
    os.remove(path)
    says(good + "cloud-week: nothing was billed: no sign-in\n", at(1, "01:01"))
    ok(not w.calls(at(1)) and "no sign-in" in line(at(1)), "one start without a sign-in: the next night tries again")
    says(good + "cloud-week: nothing was billed: no sign-in\n" * 2, at(1, "01:01"))
    ok(list(w.calls(at(1))) == ["cloud:settings"], "two in a row: a person")
    says(good + "cloud-week: nothing due: the next run may begin x\n" * 9, at(1, "01:01"))
    ok(not w.calls(at(1)), "nothing due is well")
    says(good + "cloud-week: run 0002 stopped: x; the next call takes it up\n" * 9, at(9, "01:01"))
    ok("cloud:old" not in w.calls(at(8)) and "cloud:old" in w.calls(at(9, "09:00")), "no result for nine days, whatever it says every night: a person")


def passed_cases(nr):
    floor = "ok; skipped tonight, the free space during the part would fall below the phone's floor (60 GiB): r2"
    w = Week(nr, files=8)       # room for seven of the eight, so the week ends no shorter than planned
    w.night(0, "r1")
    w.night(1, "r3", words=floor)
    f = w.facts(at(1))
    ok(not [x for x in f["findings"] if x.id.startswith("passed")] and any("p1 left out r2 (1 night): the phone would go below" in x for x in f["stopped"]),
       "a run left out for the phone's floor on one night: in the sheet")
    ok("Phone 1 1 of 2" in f["first"].split("; last")[0], "... and that night is no whole one")
    w.night(2, "r4", words=floor)
    c = w.calls(at(2))
    x = next((x for i, x in c.items() if i.startswith("passed:p1")), None)
    ok(x and "r2 (2 nights): the phone would go below its free-space floor" in x.what and x.step == f"no command: look at {w.root}/logs/dashboard-job/2026-03-04-p1.log",
       "on two nights: a person, though every line says ok and the week is no shorter than its plan")
    w.night(3, "r2")
    ok(not [i for i in w.calls(at(3)) if i.startswith("passed")], "measured since: no more said")
    # rows a list ran without: the words are the job's own (rows_without_tool, attempt)
    tool = f"{nr.job.ANDROID_DEV_DIR}/engines/b1-snapdragon/bin/llama-server"
    lacking = [dict(runtime="llama.cpp", model_id="m/x-GGUF", task=t, opts={"backend": b} if b else {}) for t, b in (("short-chat", "gpu"), ("long-context-1024-gen256", None))]
    with mock.patch.object(nr.job, "phone_tools", lambda *_: [(c, tool) for c in lacking]):
        short = f"ok; {nr.job.ROWS_LEFT_OUT}: r1 ({nr.job.rows_without_tool('r1', None, {tool: ''})}), x (litert-lm cpu m/y short-chat needs engines/v9/litert_lm_advanced_main)"
    w = Week(nr, files=7)
    w.night(0, "r1", words=short + "; release_by 08:00: not started, left for a later firing this week: r7")
    f = w.facts(at(0))
    said = [x for x in f["stopped"] if "was not measured" in x]
    ok(len(said) == 3 and said[0].startswith("p1 r1: llama.cpp gpu m/x-GGUF short-chat was not measured (1 night): engines/b1-snapdragon/bin/llama-server is not on the phone")
       and said[1].startswith("p1 r1: llama.cpp m/x-GGUF long-context-1024-gen256 was not measured") and said[2].startswith("p1 x: litert-lm cpu m/y short-chat ")
       and not [x for x in f["findings"] if x.id.startswith("row:")], f"rows a list ran without: a line each, with the row's name and the reason: {said}")
    w.night(1, "r2", words=short)
    c = [x for i, x in w.calls(at(1)).items() if i.startswith("row:p1")]
    ok(len(c) == 3 and "short-chat was not measured (2 nights): engines/" in c[0].what and "Side builds" in c[0].then, "on two nights: a person")
    w.night(2, "r3")
    ok(not [x for x in w.facts(at(2))["stopped"] if "was not measured" in x] and not [i for i in w.calls(at(2)) if i.startswith("row:")],
       "measured since: no more said")
    copies = "ok; not started, model copies not on the phone in the no-send window: r2 (2 copies, 7.1 GB)"
    for words, step in (("ok; skipped, too little free space on the phone (needs a human look): r2", "no command: look at "), (copies, "./bench dashboard-job p1")):
        w = Week(nr, files=8)
        first = None
        for d, tag in enumerate(("r1", "r3", "r4")):
            w.night(d, tag, words=words)
            x = next((x for i, x in w.calls(at(d)).items() if i.startswith("passed")), None)
            first = d if x and first is None else first
        ok(first == (0 if "human" in words else 2) and x and "r2 (3 nights)" in x.what and step in x.step,
           f"{words[4:40]}: a person on night {1 if 'human' in words else 3}, the second it was planned for, with what to do")
    # copies come for one night at a time: a run that waits for its turn is not on the phone, night after night
    w = Week(nr, files=7)
    for d in range(4):
        w.night(d, f"r{d + 1}", words=copies.replace("r2 (", "r6, r7 ("))
        ok(not w.calls(at(d)), f"night {d + 1}, two runs further back are not on the phone: nobody")
    f = w.facts(at(3))
    ok("Phone 1 4 of 4" in f["first"].split("; last")[0] and any("p1 left out r6 (4 nights), r7 (4 nights)" in x for x in f["stopped"]), "... each night is a whole one, and the sheet says what waits")
    # left out once and planned for that night: a call when no night of the week is left for it, and none beside `behind`, which names it
    w = Week(nr, files=7)
    for n, tag in enumerate(("r1", "r3", "r4", "r5", "r6", "r7")):
        w.night(n, tag, words=floor if n == 1 else "ok")
    w.night(6, verdict="OK", words="retake 2026-03-07-x: ok", tag=None)
    c = w.calls(at(6))
    ok("behind" in " ".join(c) and not [i for i in c if i.startswith("passed")], "the week ends without it: one call, not a second one for the same run")
    with mock.patch.object(nr.Forecast, "cost", lambda self, plan: [plan[k].update(lost=[]) for k in plan] and []):
        c = w.calls(at(6))
        ok([i for i in c if i.startswith("passed")] and "r2 (1 night)" in next(x.what for i, x in c.items() if i.startswith("passed")), "... where that one is silent, a run left out once and with no night left is called for by itself")
    w = Week(nr, files=5)
    w.night(0, "r1", words="ok; left out, model file not here: m/gone gone.litertlm (1 row of b.cells)")
    c = w.calls(at(0))
    w.night(1, "r3")
    ok("hf download m/gone gone.litertlm" in c["file:m/gone gone.litertlm"].step and not [i for i in w.calls(at(1)) if i.startswith("file:")],
       "a model file that is not here: a person, with the command that fetches it, in that night alone")
    w = Week(nr, files=7)
    w.night(0, "r1", words=floor)
    for n, tag in enumerate(("r3", "r4", "r5", "r6", "r7"), 1):
        w.night(n, tag)
    w.night(6, verdict="OK", words="retake 2026-03-07-x: ok", tag=None)
    c = w.calls(at(6))
    x = next((x for i, x in c.items() if i.startswith("behind")), None)
    ok(x and "p1 r2. Nights lost to: left out: the phone would go below" in x.what, "the week ends without it and no night failed: a person all the same, with the reason")

    w = Week(nr, files=7)
    for n in range(7):
        w.night(n, "r1")
    x = next((x for i, x in w.calls(at(6)).items() if i.startswith("behind")), None)
    ok(x and "nothing on record" in x.what, "a week that ends short with every line ok: a person")
    w = Week(nr, files=5)
    w.night(0, "r1", words="ok; the runner ended with an error in r1")
    ok(any(x.endswith("; the runner ended with an error in r1") for x in w.facts(at(0))["ran"]), "what the job says behind its ok stands in the sheet")
    w = Week(nr, files=5, slots=("02:00", "05:30"))
    w.night(0, "r1", hours=2)
    w.choice(at(0, "05:30"))
    w.log("p1", at(0, "05:30"), "TOO LATE: release_by 08:00: r2 (~3h30m) would end 09:10; nothing started")
    f = w.facts(at(0))
    ok(not [x for x in f["stopped"] if "left no result line" in x] and any("too late for every run left" in x for x in f["should"]), "a firing that came too late for every run did not break")
    asked = []
    p = nr.Probes()
    with mock.patch.object(nr.job, "read_hold", lambda path: None), mock.patch.object(nr.subprocess, "run", lambda cmd, **k: asked.append((cmd, k["timeout"])) or mock.Mock(returncode=1)):
        for serial in ("A", "B", "C"):
            p.phone("p1", {"platform": "android", "serial": serial})
        ok(len(asked) == 2, "an adb server is asked once, not once for each phone")
    clock = [0.0]

    def hang(cmd, timeout, **k):
        asked.append((cmd, timeout))
        clock[0] += timeout
        raise nr.subprocess.TimeoutExpired(cmd, timeout)
    w = Week(nr, files=5)
    w.night(0, "r1")
    asked, p = [], nr.Probes(w.save())
    p.phone = lambda key, dev: live.phone(key, dict(dev, serial="A"))
    live = nr.Probes()
    p.silent = live.silent
    with mock.patch.object(nr.job, "read_hold", lambda path: None), mock.patch.object(nr.subprocess, "run", hang), mock.patch.object(nr.time, "monotonic", lambda: clock[0]):
        f = nr.build(w.schedule, at(0), p)
        ok([x[1] for x in asked] == [5, 5] and not [x for x in f["findings"] if x.id == "phone:p1"] and [x for x in f["stopped"] if x.startswith("did not answer in time: adb devices; ")],
           "adb hangs: five seconds for each server, one line in the sheet, and no phone is called gone for it")
        for _ in range(9):
            live.run(["x"])
        ok(clock[0] == 25 and len(live.silent) == 11, "all questions together get 25 seconds, then none is asked")

    # a loss that grows is told again, not every morning
    w, state, told = Week(nr, files=7), {}, []
    w.night(0, "r1")
    for n in range(1, 7):
        w.night(n, verdict="TIMEOUT", words=f"cause {n}")
        calls, state = nr.to_call([x for x in w.facts(at(n))["findings"] if x.id.startswith("behind")], state, at(n))
        told += [n] * len(calls)
    ok(told == [1, 2, 4, 6], f"a week lost night by night is told at 1, 2, 4 and 6 lost runs: {told}")


def cut_list_cases(nr):
    """A list that was ended in the middle: named when its second try was ended too, and when its limit ended it twice running."""
    f1, once = "matrices/dashboard-text-v1-android-r1.cells", "logs/dashboard-job/rerun-2026-03-03-p1-once.cells"
    rows = [f"android litert-lm m/r1-{n} short-chat backend=cpu file=r1.litertlm" for n in "ab"]
    left = {"not_run": [nr.job.not_run.entry(r, r, "no-number", "no number") for r in rows]}
    for name, verdict, want in (("the time limit", "TIMEOUT", 1), ("the phone", "DEVICE", 1), ("nothing", "COMPLETED", 0)):
        w = Week(nr)
        w.night(0, "r2")
        w.session("p1", "r1", at(1, "02:10"), at(1, "05:00"), verdict="TIMEOUT", **left)
        w.session("p1", "rerun-once", at(2, "05:40"), at(2, "07:40"), cells=once, verdict=verdict, carries=rows)
        said = [x for x in w.facts(at(2))["stopped"] if "second try" in x]
        later = [x for x in w.facts(at(3))["stopped"] if "second try" in x]
        ok(len(said) == want and all("p1: the second try of 2 rows of r1 was ended on" in x and name in x for x in said) and not later,
           f"a list that was ended in the middle, its rows once more, ended by {name}: {'in the sheet, once' if want else 'nothing said'} ({said}; {later})")

    def limits(*codes):
        """The findings after a week each of these exit codes of r1's run; a run takes 3 h, a stopped one 6."""
        w = Week(nr)
        for back, code in zip(range(len(codes) - 1, -1, -1), codes):
            t = at(-7 * back, "02:00")
            w.log("p1", t, f"$ gtimeout --kill-after=60 21600 ./bench matrix {f1} --campaign c")
            w.log("p1", t + (6 if code == 124 else 3) * H, f"bench matrix exit {code}")
        w.night(1, "r2")
        return {i: x for i, x in w.calls(at(1)).items() if i.startswith("limit:")}
    got = {name: limits(*codes) for name, codes in {"once": (0, 124), "twice": (0, 124, 124), "whole since": (124, 124, 0), "never whole": (124, 124)}.items()}
    ok({n: list(x) for n, x in got.items()} == {"once": [], "twice": ["limit:p1:r1"], "whole since": [], "never whole": ["limit:p1:r1"]}
       and "ended list r1 2 times running: its last whole run took 3h00m, its limit is 6h00m" in got["twice"]["limit:p1:r1"].what
       and "no whole run of it is on record" in got["never whole"]["limit:p1:r1"].what and "schedule.json" in got["twice"]["limit:p1:r1"].step,
       f"its own limit ended it twice running: a person, with its last length and the limit; not after one, and not after a whole run ({got})")


def cut_night_cases(nr):
    """A night that was cut in the middle of a part. The log lines have the form of the job's own."""
    def night(lines, r2, words="ok", verdict="OK", check=("PASS", "HOLD"), post=True, end="03:58", free=100, state="device", files=5):
        w = Week(nr, files=files)
        t = at(0, "02:00") + datetime.timedelta(seconds=2)
        w.choice(t)
        w.given = {"phones": {"p1": {"state": state, "free_gb": free}}}
        w.log("p1", t, "=== slot p1")
        one = w.session("p1", "r1", t, at(0, "03:36"), main=False, cells_expected=13, cells_with_records=13, runner_exit=0)
        w.log("p1", at(0, "03:36"), f"wrote results/raw/{one}/SESSION.json (admitted=True, verdict=COMPLETED)")
        w.write(f"logs/dashboard-job/{t:%F}-p1.log", lines, "a")
        two = w.session("p1", "r2", t, at(0, end), main=False, **{
            "cells_expected": 18, "cells_with_records": 7, "runner_exit": 1, "failures": ["m/r2 short-chat rc=1"], **r2})
        w.log("p1", at(0, end), f"wrote results/raw/{two}/SESSION.json", f"=== sitting done: {verdict} ({words})")
        w.row("p1", t, at(0, end) + datetime.timedelta(seconds=11), verdict, words)
        if post:
            w.post(at(0, end) + datetime.timedelta(minutes=1), [one, two], check=f"{one}={check[0]} {two}={check[1]}", push="",
                   note=f"held: {two} HOLD (rules: failures, partial, runner-exit); a sitting is committed whole or not at all")
        return w, one, two

    def sheet(w, now=at(0)):
        f = w.facts(now)
        return f["parts"], {x.id: x for x in f["findings"] if x.person}, f
    gone = ("\n=== litert-lm/gpu m/r2 short-chat (03:54:08)\nrun 1/1 OK decode=61.0 thermal=nominal->nominal\n"
            "\n=== litert-lm/cpu m/r2 long-context-1024-gen256 (03:56:15)\nadb: device 'S1' not found\n"
            "adb retry after device loss: adb -s S1 shell dumpsys thermalservice (exit 1)\n"
            "subprocess.CalledProcessError: Command '['adb', '-s', 'S1', 'shell', 'dumpsys', 'thermalservice']' returned non-zero exit status 1.\n")
    copies = "ok; not started, model copies not on the phone in the no-send window: r3, r4; the runner ended with an error in r2 (exit 1)"
    w, one, two = night(gone, {}, copies, state="not in the list of this host")
    parts, calls, f = sheet(w)
    ok(parts[0] == f"p1 r1: kept, all 13 rows, not on main yet; next: a person, `cd {w.root} && python3 scripts/dashboard_post.py results/raw/{one} --allow-subset`",
       "the phone went away in the second part: the first stands as kept, with the command that posts it without the cut one")
    again = f"cd {w.root} && ./bench dashboard-job p1 --cells matrices/dashboard-text-v1-android-r2.cells --suffix again"
    ok(parts[1] == f"p1 r2: cut at 03:56, the phone went away; 7 of 18 rows have a record; next: a person, `{again}`",
       "the cut one: when, why, how much of it, and the command, as the job counts it as measured")
    ok(parts[2:] == ["p1 r3, r4: not begun, the phone went away; next: nothing, once the phone is back, the firings take them up by themselves: "
                     "Tue 03-03 02:00 r3; Wed 03-04 02:00 r4"], "the parts not begun: the phone was gone, not their copies; when they come")
    ok(f["head"].startswith("the night made 0 of the 1 runs") or f["head"].startswith("the night made 1 of the 1 runs"), "the night's line counts what was measured to its end")
    ok(calls[f"unposted:{two}"].step == again and "once the phone is back" in calls[f"unposted:{two}"].then and "phone:p1" in calls,
       "a person is called for it, and for the phone")
    ok(not any("left out r3" in x for x in f["stopped"]) and not any(i.startswith("passed") for i in calls), "nothing is said of copies that nobody could read")
    ok([sum(n in x.what for x in calls.values()) + sum(n in x.id and n not in x.what for x in calls.values()) for n in (one, two)] == [1, 1],
       "each of the two sessions stands in one finding")
    counted = nr.job.part_sessions
    with mock.patch.object(nr.job, "part_sessions", lambda parts, sessions, *a: counted(parts, [s for s in sessions if two not in s[1]], *a)):
        parts, calls, _ = sheet(w)
        ok(parts[1].endswith("next: nothing, once the phone is back, the firing of Tue 03-03 02:00 takes it up by itself") and f"unposted:{two}" not in calls,
           "when the job's own plan has the cut part open, its next firing takes it up and nobody is called for it")
    w.given = {}
    x = sheet(w, at(1, "01:00"))[1].get(f"unposted:{two}")
    ok(x and "cut at 03:56, the phone went away" in x.what, "it stands until it is measured, with its cause")
    w.session("p1", "again", at(1, "10:00"), at(1, "12:00"), cells="matrices/dashboard-text-v1-android-r2.cells")
    ok(f"unposted:{two}" not in sheet(w, at(1, "13:00"))[1], "measured again by hand and on main: done")

    many = [f"r{n}" for n in range(3, 10)]
    w, one, two = night(gone, {}, f"ok; not started, model copies not on the phone in the no-send window: {', '.join(many)}", files=9)
    ok(sheet(w)[0][2] == "p1, 7 other parts: not begun, the phone went away; next: nothing, the firings take them up by themselves: "
       + "; ".join(f"{d} 02:00 r{n}" for n, d in enumerate(("Tue 03-03", "Wed 03-04", "Thu 03-05", "Fri 03-06", "Sat 03-07", "Sun 03-08"), 3))
       + "; the week's plan has no room for r9", "many parts not begun: counted, then each with its night, and the one the plan never had room for")

    # the phone is full: every launch fails, the runner itself ends well, and only the runs' own logs say why
    room = "ok; skipped tonight, the free space during the part would fall below the phone's floor (60 GiB): r3, r4"
    push = ("gate: DEAD 3 — quarantine + cooldown 180s, re-run once\nadb: error: failed to copy 'm' to '/data/m': remote No space left on device\n"
            "subprocess.CalledProcessError: Command '['adb', '-s', 'S1', 'push', 'm', '/data/m']' returned non-zero exit status 1.\n")
    w, one, two = night(push, {"runner_exit": 0, "cells_with_records": 15}, room, end="07:09")
    w.schedule["devices"]["p1"]["free_floor_gib"] = 60
    w.given = {"phones": {"p1": {"state": "device", "free_gb": 0.2, "copies_gb": 10}}}
    clock = at(0, "02:53").astimezone(datetime.timezone.utc)
    w.write(f"results/raw/{two}/app-path-android/llama.cpp_m_r2_short-chat_{clock:%Y-%m-%dT%H-%M-%S}.110033_run1.log", "/data/local/tmp/x: No space left on device\n")
    parts, calls, _ = sheet(w)
    ok(parts[1].startswith("p1 r2: cut at 02:53, no space left on the phone; 15 of 18 rows have a record; next: a person"), "a full phone is read from the runs' own logs")
    ok("not begun, the phone would go below its free-space floor; next: nothing, once there is room on the phone, the firings take them up" in parts[2]
       and "space:p1" in calls and not any(i.startswith("sign:") for i in calls), "the next step waits for the room, and a full phone is one thing to do")

    # the clock stays down until the time is over: the sitting is cut from outside, no post, the part not admitted
    warm = "cpu cap gate: policy0 1190.4/3628.8 MHz, policy6 1843.2/4742.4 MHz — waiting…\n"
    late = "timeout; release_by 08:00: not started, left for a later firing this week: r3, r4"
    w, one, two = night("\n=== litert-lm/cpu m/r2 short-chat (02:55:01)\n" + warm * 40, {
        "admitted": False, "verdict": "TIMEOUT", "runner_exit": 124, "cells_with_records": 0, "reason": "anchor-short"}, late, "TIMEOUT", post=False, end="07:38")
    for n in range(3):
        w.write(f"results/raw/{two}/app-path-android/litert-lm-cpu_m_r2_short-chat_2026-03-01T17-5{n}-00.1_run{n + 1}.json", "{}")
    parts, calls, f = sheet(w, at(0, "13:00"))
    ok(parts[1] == "p1 r2: cut at 02:55, the phone held its clock down (too warm) and the job waited for it; 1 of 18 rows have a record; next: nothing, "
                   "the firing of Tue 03-03 02:00 takes it up by itself", "a clock held down until the time was over: said so, and by itself again")
    ok("not begun, the time was over: the phone held its clock down" in parts[2] and any("TIMEOUT: timeout; release_by" in x for x in f["stopped"]),
       "what was not begun for want of time; the job's words from their beginning")
    x = next(x for x in calls.values() if x.id.startswith("unposted:"))
    ok(f"results/raw/{one}" in x.step and two not in x.step, "the command that posts the whole part leaves out the one that was not admitted")
    # the same, and the part ended by its own time limit: the job writes it down as admitted, and the session check holds it
    w, one, two = night(warm * 40, {"cells_with_records": 3, "runner_exit": 124, "verdict": "TIMEOUT", "failures": []}, "timeout", "TIMEOUT", post=False)
    parts, calls, f = sheet(w)
    posting = [x for i, x in calls.items() if i.startswith("unposted:never handed")]
    ok(len(posting) == 1 and f"results/raw/{one}" in posting[0].step and two not in posting[0].step + posting[0].what and "1 captured session " in posting[0].what,
       "a part cut by its own time limit: the command that posts the whole part leaves it out")
    ok(f"unposted:{two}" in calls and calls[f"unposted:{two}"].step == again and "3 of 18 rows have a record" in parts[1] and parts[1].endswith(f"next: a person, `{again}`"),
       "and the cut one is measured again, by a person: the job counts it as measured")
    w, one, two = night(warm * 3, {}, copies)
    ok("why is not on record, its log is logs/dashboard-job/2026-03-02-p1.log" in sheet(w)[0][1], "a few waits for the clock are no cause; a cause that nobody wrote down is not made up")
    w, one, two = night("OSError: [Errno 28] No space left on device\n", {}, copies)
    ok("no space left on this computer" in sheet(w)[0][1], "this computer's own disk is not taken for the phone's")
    w, one, two = night("", {"cells_with_records": 18, "runner_exit": 0, "failures": []}, copies, check=("PASS", "PASS"))
    w.main.update({one: 1, two: 1})
    ok(sheet(w)[0][:2] == ["p1 r1: kept, all 13 rows, on main", "p1 r2: kept, all 18 rows, on main"], "a whole night: every part kept and on main")
    # the anchor phase itself is held: no part is posted without it
    w, one, two = night("", {"cells_with_records": 18, "runner_exit": 0, "failures": []}, post=False)
    w.post(at(0, "04:00"), ["2026-03-02-dashboard-v1-p1-anchor-android", one, two], check=f"2026-03-02-dashboard-v1-p1-anchor-android=HOLD {one}=PASS {two}=PASS",
           push="", note="held: x HOLD (rules: failures); a sitting is committed whole or not at all")
    calls = sheet(w)[1]
    ok([i for i in calls if i.startswith("unposted")] == ["unposted:held by the session check: failures"] and "--allow-subset" not in calls["unposted:held by the session check: failures"].step + calls["unposted:held by the session check: failures"].then,
       "an anchor phase that is held: no command that posts the parts without it")
    # a cut part of a list that the week has no more
    w, one, two = night(gone, {"cells": "matrices/old.cells"})
    x = sheet(w)[1].get(f"unposted:{two}")
    ok(x and "cut at 03:56, the phone went away" in x.what and x.step.endswith(f"{two}/REVIEW.md"), "a list that left the week: the same finding, and what its REVIEW.md says")

    # the firing ended before its post did: the job keeps a note and posts it at the next firing, three times at most
    w = Week(nr, files=5)
    n = w.night(0, "r1", main=False, posted=False)
    note = lambda tries: w.write("logs/dashboard-job/p1-post.json", json.dumps([{"dirs": [f"results/raw/{n}"], "extra": [], "tries": tries}]))     # noqa: E731
    note(1)
    parts, calls, _ = sheet(w, at(0, "20:00"))
    ok(not calls and parts == ["p1 r1: kept, whole, not on main yet; next: nothing, the next firing posts it by itself"], "a post that did not end is the next firing's: nobody is called")
    note(3)
    w.row("p1", at(0, "19:00"), at(0, "19:10"), "NOTHING", f"NOT PUBLIC after 3 posts, a person runs: python3 scripts/dashboard_post.py results/raw/{n}")
    _, calls, f = sheet(w, at(0, "20:00"))
    ok(starts(calls, "unposted") and "p1: the firing of 03-02 19:00: NOT PUBLIC after 3 posts" in " ".join(f["stopped"]), "after the job's last try: a person")
    w = Week(nr, files=2)
    w.choice(at(0, "02:00"), None, p1=("busy", "held by a build; r1, r2 pending this week"))
    ok(sheet(w)[0] == ["p1 r1: not made, held: held by a build; next: nothing, the firing of Tue 03-03 02:00 takes it up by itself"],
       "a night that never began: its part, why, and when it comes")
    # the post finds the dirs as the sheet writes them
    n, here = w.night(1, "r1", main=False, posted=False), os.getcwd()
    subprocess.run(["git", "init", "-q", w.root], check=True)
    os.chdir(w.root)
    try:
        ok(nr.dashboard_post.resolve(nr.raw(n).split())[1] == [f"results/raw/{n}"], "scripts/dashboard_post.py finds the dirs of the printed command")
    finally:
        os.chdir(here)
        shutil.rmtree(os.path.join(w.root, ".git"), ignore_errors=True)


def unanswered_cases(nr):
    """A question without an answer, and a phone that is not there."""
    listing = "Name  Identifier  State  Model\nmine  U2  {}  iPhone 9 (iPhone9,9)  physical\n"
    dev = {"platform": "iphone", "udid": "U2"}

    def asked(answer=None, code=0, spent=0):
        p = nr.Probes()
        p.spent = spent
        said = mock.Mock(side_effect=subprocess.TimeoutExpired("x", 8)) if answer is None else mock.Mock(return_value=mock.Mock(returncode=code, stdout=answer))
        with mock.patch.object(nr.subprocess, "run", said):
            return p.phone("p2", dev), p
    for word, state in (("connected", "device"), ("available (paired)", "device"), ("unavailable", "unavailable"), ("disconnected", "disconnected")):
        ok(asked(listing.format(word))[0]["state"] == state, f"devicectl says {word}: {state}")
    ok(asked("Name\n")[0]["state"] is None, "a phone that is not in the list is not there")
    for how, (got, p) in (("it took too long", asked()), ("no time was left for it", asked("", spent=nr.PROBES_S)), ("it ended with an error", asked("", code=1))):
        ok(got is None and p.unknown == {"p2"} and any("devicectl" in x for x in p.silent), f"devicectl gave no answer, {how}: not known, and never called gone")

    w = Week(nr, files=2, iphone=True, slots=("02:00", "05:30"))
    w.night(0, "r1", hours=3)
    w.choice(at(0, "05:30"), None, p2=("waiting", "last record 1.0 h ago, needs 4 h idle; a pending this week"))

    def facts(answer):
        p = nr.Probes(w.save())
        p.phone = lambda key, dev: (p.unknown.add(key), p.silent.append("xcrun devicectl list devices"))[2:] or answer if key == "p2" else {"state": "device"}
        return nr.build(w.schedule, at(0), p)
    f = facts(None)
    ok(not [x for x in f["findings"] if x.person] and any("so it is not known whether p2 can be reached now" in x for x in f["stopped"]), "one line in the sheet, and nobody is called")
    w.choice(at(0, "05:45"), None, p2=("not-ready", "not available to devicectl; a pending this week"))
    c = {x.id: x for x in facts(None)["findings"] if x.person}
    ok("phone:p2" in c and "the night did not find it either" in c["phone:p2"].what, "no answer, and the night's own firing did not find it: a person")
    c = {x.id: x for x in facts({"state": "unavailable"})["findings"] if x.person}
    ok("p2 does not answer (unavailable): without it the firing of Tue 03-03 02:00 measures nothing" in c["phone:p2"].what, "a phone that is away: what is lost next, and when")
    order = []
    p = nr.Probes(w.save())
    p.phone, p.release = (lambda key, dev: order.append(key)), (lambda repo: order.append(repo))
    nr.build(w.schedule, at(0), p)
    ok(order[:2] == ["p1", "p2"], "the phones are asked before the net")

    # a phone under its floor: the job takes its own copies off where a run needs the room
    w = Week(nr, files=2, free_floor_gib=10)
    w.night(0, "r1")
    w.given = {"phones": {"p1": {"state": "device", "free_gb": 5, "copies_gb": 8}}}
    f = w.facts(at(0))
    ok(not [x for x in f["findings"] if x.person] and any("the job takes its own model copies off first (8.0 GB)" in x.what for x in f["findings"]), "under its floor with copies the job can take off: in the sheet, nobody is called")
    w.given["phones"]["p1"]["copies_gb"] = 4
    ok(starts(w.calls(at(0)), "space") and "also without the 4.0 GB" in w.calls(at(0))["space:p1"].what, "under its floor without them too: a person")
    p = nr.Probes()
    with mock.patch.object(nr.job, "read_hold", lambda path: None), mock.patch.object(p, "run", lambda cmd, **k: "List\nS1\tdevice\n" if cmd[-1] == "devices" else "/dev 1 1 9000000 1% /data\n3000000\t/data/x/models\n"):
        got = p.phone("p1", w.schedule["devices"]["p1"])
    ok((got["free_gb"], got["copies_gb"]) == (9.0, 3.0), "the phone is asked for both at once")
    w = Week(nr, files=2)
    t = at(0, "02:00")
    w.choice(t)
    w.log("p1", t, "DEVICE: phone is locked — a headless launch is refused until it is unlocked")
    w.row("p1", t, t, "DEVICE", "p1: phone is locked", campaign="")
    ok("sign:p1:the phone is locked" in w.calls(at(0)), "a locked phone loses every night until somebody unlocks it: a person on the first morning")


def under_way_cases(nr):
    """A sitting that runs while the sheet is made."""
    w = Week(nr, files=7, own=True)
    for d in range(6):
        w.night(d, f"r{d + 1}", only="p1")
        w.choice(at(d, "02:00"), None, p1=("busy", "a dashboard sitting is running on it (pid 4242); r7 pending this week"))
    now = at(6, "04:00")
    w.choice(at(6, "02:00"), only="p1")
    w.choice(at(6, "02:00"), None, p1=("busy", "a dashboard sitting is running on it (pid 4242); r7 pending this week"))
    w.log("p1", at(6, "03:55"), "round 2")
    ok([i for i in w.calls(now) if i.startswith("behind")], "the last run of the week did not come and nothing runs: a person")
    w.given = {"running": ["p1"]}
    f = w.facts(now)
    ok(not [x for x in f["findings"] if x.person] and dict((k, (v, x)) for k, v, x in f["verdicts"])["p1"] == ("to come", "Sun 03-08 r7"), "it runs now: nothing is lost, nobody is called")
    ok(f["head"].endswith("so far; measured now: p1 r7") and "not p1" not in f["head"], "the night's line says what is measured now")
    ok(not any("night of Sun" in x for x in f["stopped"]) and "Phone 1 6 of 6" in f["first"].split("; last")[0], "the shared firing finds the phone taken by that sitting: no lost night, and the night is not counted before it is over")
    w.given = {}
    ok("no result line" in w.facts(now)["first"] or any("left no result line" in x for x in w.facts(now)["stopped"]) and not any("held: a dashboard sitting" in x for x in w.facts(now)["stopped"]),
       "the same without a sitting at work: it broke, and is not put down to other work")
    w.given = {"running": ["p1"]}
    name = w.session("p1", "r7", at(6, "02:10"), at(6, "03:50"), main=False)
    os.remove(os.path.join(w.root, "results", "raw", name, "SESSION.json"))
    w.log("auto", at(6, "02:00"), "auto --only p1 @ 2026-03-08 02:00 (week of Mon 2026-03-02):", "  p1           candidate  x; r7 pending this week", "  -> p1")
    ok(not [i for i in w.calls(now) if i.startswith("behind")], "its records are there and no session yet: the run is known by them")
    w.rows.pop()
    shutil.rmtree(os.path.join(w.root, "results", "raw", name))
    # Monday: it did not come after all
    w.given = {}
    w.row("p1", at(6, "02:00"), at(6, "09:00"), "TIMEOUT", "ran past its time")
    w.night(7, "r1", only="p1")
    f = w.facts(at(7))
    ok(any("last week ended without: p1 r7; this week's nights measure them again" in x for x in f["stopped"]) and not [x for x in f["findings"] if x.id.startswith("behind")],
       "it was cut after Sunday's sheet: Monday's says that the week ended without it")
    ok(not any("last week ended without" in x for x in w.facts(at(8))["stopped"]), "once")
    w.session("p1", "r7", at(6, "12:00"), at(6, "14:00"))
    ok(not any("last week ended without" in x for x in w.facts(at(7))["stopped"]), "made all the same on Sunday: a whole week")

    # begun by hand: which list it measures is not known here
    w = Week(nr, files=7)
    w.night(0, "r1")
    w.night(1, verdict="TIMEOUT", words="x")
    w.given = {"running": ["p1"]}
    ok([i for i in w.calls(at(1)) if i.startswith("behind")], "a sitting by hand does not stand for the run that is lost")

    # the sitting is over and its post waits for another one
    w = Week(nr, files=5)
    w.night(0, "r1", posted=False, main=False, hours=3)
    ok(starts(w.calls(at(0)), "unposted"), "no post hours after the sitting: a person")
    w.given = {"running": ["p1"]}
    f = w.facts(at(0))
    ok(not [x for x in f["findings"] if x.person] and "Phone 1 0 of 0" in f["first"].split("; last")[0], "the firing that measured it is still at work: its post waits, nobody is called and the night is not over")
    ok(starts(w.calls(at(0, "18:00")), "unposted"), "... for six hours")

    # a computer's part that waits in its timing queue
    w = Week(nr, files=2)
    w.schedule["devices"]["mac"] = {"platform": "mac", "display": "Mac", "identifier": "M", "queue": {"lane": "x", "mem_gb": 1}, "expected_hours": 1,
                                    "parts": [{"tag": "a", "cells": "matrices/mac-a.cells", "expected_hours": 1}]}
    for d in range(7):
        w.choice(at(d, "02:00"), None, p1=("done", "admitted"))
    behind = lambda: [i for i in w.calls(at(6)) if i.startswith("behind:mac")]     # noqa: E731
    ok(behind(), "a part of the computer left and no firing to queue it: behind")
    w.log("auto", at(6, "02:01"), "queue: mac: would enter the timing queue: dashboard-mac-week, 1 h expected")
    ok(behind(), "a dry run put nothing there")
    w.log("auto", at(6, "02:02"), "queue: mac: entered the timing queue: dashboard-mac-20260308-1")
    ok(not behind(), "it waits in the timing queue: not lost")
    w.row("mac", at(6, "03:00"), at(6, "04:00"), "ABORTED", "x")
    ok(behind(), "its turn came and failed: behind")


def other_runs_cases(nr):
    w, state = Week(nr, files=7), {}

    def told(now):
        nonlocal state
        calls, state = nr.to_call([x for x in w.facts(now)["findings"] if x.id.startswith("behind")], state, now)
        return len(calls)
    w.night(0, "r1")
    w.night(1, verdict="TIMEOUT", words="x")
    ok(told(at(1)) == 1 and state[f"behind:the phones:{MON:%F}"]["names"] == ["p1 r7"], "one run lost: a person")
    w.session("p1", "r7", at(1, "12:00"), at(1, "15:00"))
    w.night(2, "r2")
    ok(told(at(2)) == 0, "it was made by hand: no loss")
    w.night(3, verdict="TIMEOUT", words="y")
    ok(told(at(3)) == 1, "another run is lost now, at the same number: a person again")
    w.night(4, "r3")
    ok(told(at(4)) == 0, "the same one the next morning: not again")
    f = nr.Finding("behind:x", True, "x", "step", "p1 1; p1 2", "", ("p1 a", "p1 b"))
    old = nr.to_call([f], {}, at(0))[1]
    ok(nr.to_call([f._replace(names=("p1 a", "p1 b", "p1 c"))], old, at(1))[0] == [], "one more that is no step of its own (LOSS_STEPS): not yet")
    ok(len(nr.to_call([f._replace(names=("p1 a", "p1 c"))], old, at(1))[0]) == 1, "one of two is another one: told")
    ok(nr.to_call([f._replace(names=("p1 a",))], old, at(1))[0] == [], "one less: not told")
    old["behind:x"].pop("names")
    calls, new = nr.to_call([f._replace(names=("p1 c", "p1 d"))], old, at(1))
    ok(calls == [] and new["behind:x"]["names"] == ["p1 c", "p1 d"], "a state written before the names were kept: no call for that alone")

    # the week in which a phone gets a timer of its own: its first days had the shared firing for all phones
    w = Week(nr, files=6)
    w.schedule["devices"]["p3"] = dict(w.schedule["devices"]["p1"], display="Phone 3", identifier="P3", serial="S3", hold=os.path.join(w.root, "hold.p3"))
    for d, k in enumerate(("p1", "p3", "p1")):
        w.night(d, f"r{d // 2 + 1}", key=k)
    w.schedule["slots"] += [{"at": "02:00", "device": "auto", "only": k} for k in ("p1", "p3")]
    w.launchd.update({LABEL + ".p1": True, LABEL + ".p3": True})
    w.given = {"installed": {f"{LABEL}.{k}": at(2, "15:00").timestamp() for k in ("p1", "p3")}}
    c = w.calls(at(2, "18:00"))
    ok(not [i for i in c if i.startswith("behind")] and "p3 r6" in next(x.what for x in w.facts(at(2, "18:00"))["findings"] if x.id == "plan"), "no night was lost: what does not fit any more never had room, and is not told as a loss")


def guard_cases(nr):
    """scripts/night_report_guard.py: a check that does not start. The scripts are this checkout's own, one of them broken at a time."""
    top = os.path.join(nr.ROOT, "guarded")

    def morning(break_=None, *argv, call="cat >> called.txt", fresh=True, text=None):
        """One start of the check with the script `break_` broken -> (exit code, what it said, the calls so far)."""
        if fresh:
            shutil.rmtree(top, ignore_errors=True)
            os.makedirs(os.path.join(top, "ops"))
            for name in ("android", "models"):
                os.symlink(os.path.join(REPO, name), os.path.join(top, name))
        shutil.rmtree(os.path.join(top, "scripts"), ignore_errors=True)
        os.makedirs(os.path.join(top, "scripts"))
        for name in os.listdir(os.path.join(REPO, "scripts")):
            if name.endswith(".py") and name != break_:
                shutil.copy(os.path.join(REPO, "scripts", name), os.path.join(top, "scripts", name))
        if break_ and text != "":
            whole = open(os.path.join(REPO, "scripts", break_), encoding="utf-8").read() if text is None else ""
            with open(os.path.join(top, "scripts", break_), "w", encoding="utf-8") as fh:
                fh.write(text or whole.replace("\nimport ", "\n<<<<<<< Updated upstream\nimport ", 1))
        with open(os.path.join(top, "ops", "local-paths.json"), "w") as fh:
            json.dump({"morning_call": f"cd {top} && {call}"} if call else {}, fh)
        p = subprocess.run([sys.executable, os.path.join(top, "scripts", "night_report_guard.py"), *argv], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))      # what it leaves running writes nothing into the folder that the next one deletes
        path = os.path.join(top, "called.txt")
        return p.returncode, p.stdout + p.stderr, open(path).read() if os.path.exists(path) else ""
    failed = os.path.join(top, "logs", "dashboard-job", "morning", "FAILED")
    rc, said, called = morning("night_report.py")
    line = open(os.path.join(top, "scripts", "night_report.py")).read().split("<<<<<<<")[0].count("\n") + 1
    ok(rc == 1 and "SyntaxError" in said and called.count("a person is needed (1)") == 1 and "nobody looked at this night" in called and f"(scripts/night_report.py, line {line})" in called,
       "a merge's conflict mark in the check itself: a person the same morning, with the file and the line")
    ok("did not start: SyntaxError" in open(failed).read(), "and a line in FAILED")
    broken = os.path.join(os.path.dirname(failed), "broken.json")
    ok(json.load(open(broken))["sent"] is True and set(json.load(open(broken))) == {"at", "sent"}, "and broken.json: when, and that a person was called")
    ok(morning("night_report.py", fresh=False)[2].count("a person is needed") == 1 and open(failed).read().count("\n") == 2, "the next morning too: a line, and no second call")
    rc, _, called = morning("dashboard_job.py")
    ok(rc == 1 and "(scripts/dashboard_job.py, line " in called and "tonight's firings do not start either" in called, "one in the nightly job, which the check imports: named, with what it costs")
    rc, _, called = morning("night_report.py", text="")
    ok(rc == 2 and "No such file" in called, "the check is not there at all: a person")
    deep = f"/{'d' * 170}"
    said = nr.importlib.import_module("night_report_guard").reason(f"{deep}/bin/python3: can't open file '{deep}/scripts/night_report.py': [Errno 2] No such file or directory\n")
    ok(len(said) == 300 and said.startswith("/ddd") and said.endswith("/scripts/night_report.py': [Errno 2] No such file or directory"),
       "... and what is wrong is said in a folder with a long name too")
    ok(morning("night_report.py", call="exit 3")[0] == 1 and morning("night_report.py", fresh=False)[2].count("a person is needed") == 1, "a call that failed is made again")
    morning("night_report.py", call="exit 3")
    ok(json.load(open(broken))["sent"] is False, "broken.json says that the call reached nobody")
    ok("a person is needed (1)" in morning("night_report.py", call=None)[1], "no command for the call: printed")
    kept = os.path.join(os.path.dirname(failed), "local-paths.json")
    morning("night_report.py", call=None)
    os.remove(os.path.join(os.path.dirname(failed), "state.json")) if os.path.exists(os.path.join(os.path.dirname(failed), "state.json")) else None
    with open(kept, "w") as fh:
        json.dump({"morning_call": f"cd {top} && cat >> called.txt"}, fh)
    ok("a person is needed (1)" in morning("night_report.py", call=None, fresh=False)[2], "the keys cannot be read: the call goes the way the last whole report knew")
    ok(morning("night_report.py", "--print-only")[2] == "" and not os.path.exists(failed), "--print-only writes nothing and calls nobody")
    ok(morning(None, "--no-such-option")[2] == "", "a mistyped option is no broken check")
    own = f"import os, sys\nos.makedirs({os.path.dirname(failed)!r}, exist_ok=True)\nprint('x', file=open({failed!r}, 'a'))\nsys.exit(1)\n"
    ok(morning("night_report.py", text=own)[2] == "", "what the check said itself is not said twice")
    ok(morning("night_report.py", text="import sys\nprint('night_report failed: x', file=sys.stderr)\nsys.exit(1)\n")[2] == "", "also when FAILED could not be written")
    shutil.rmtree(top)
    for d in (failed, os.path.join(top, "ops")):
        os.makedirs(d)
    rc, said, called = morning("night_report.py", fresh=False)
    ok(rc == 1 and called.count("a person is needed (1)") == 1 and "SyntaxError" in called and "and morning/FAILED was not written" in called, "FAILED cannot be written and the check does not load: a person all the same")
    guard = nr.importlib.import_module("night_report_guard")
    morning("night_report.py", text="import time\ntime.sleep(60)\n")
    got = []
    with mock.patch.multiple(guard, ROOT=top, CHECK=os.path.join(top, "scripts", "night_report.py"), MORNING=os.path.dirname(failed), LIMIT_S=0.5, call=lambda why, now: got.append(why)):
        ok(guard.main([]) == 1 and got == ["not over after 0.5 s"], "a start that hangs is cut, and a person hears of it")
    for path in ("bench", "ops/dashboard-v1/com.edge-llm-bench.morning-check.plist.template"):
        ok("night_report_guard.py" in open(os.path.join(REPO, path)).read(), f"{path} starts the check through it")
    # a part of the check that does not load costs its own words, not the sheet
    w = Week(nr, files=2)
    w.night(0, "r1")
    with mock.patch.dict(nr.BROKEN, {}), mock.patch.object(nr.importlib, "import_module", side_effect=SyntaxError("invalid syntax")):
        ok(nr.optional("held_rows") is None and starts(w.calls(at(0)), "part") and "scripts/held_rows.py does not load" in w.calls(at(0))["part:held_rows"].what,
           "a part that does not load: the sheet is made without it, and a person is told")
    ok(nr.optional("no_such_part") is None and "no_such_part" not in nr.BROKEN, "a part this checkout does not have yet is none that is broken")


def besides_cases(nr):
    w = Week(nr, files=7)
    w.night(0, "r5")
    head = w.facts(at(0))["head"]
    ok(head.startswith("the night made 0 of the 1 runs planned for it: not p1 r1") and "; made besides: p1 r5" in head, "a run of the week made in place of the one planned is told")


def count_cases(nr):
    def said(w, now, which="this week"):
        return dict(w.facts(now)["counts"])[f"nights without a hand, {which}"]
    w = Week(nr, files=7)
    w.night(0, "r1")
    w.night(1, "r2")
    ok(said(w, at(1)) == "Phone 1 2 of 2, all phones 2 of 2", "two nights that ran and were posted by themselves")
    ok(w.facts(at(1))["first"].startswith("Nights without a hand, this week: Phone 1 2 of 2, all phones 2 of 2; last week: "), "the count stands on the first line")
    n = w.night(2, "r3", posted=False)
    ok(said(w, at(2)) == "Phone 1 2 of 3, all phones 2 of 3", "a night whose session is on main without its own post: a hand did it")
    w.post(at(2, "05:33"), [n])
    ok(said(w, at(2)) == "Phone 1 3 of 3, all phones 3 of 3", "with its own post: counted")
    fixes = w.write("logs/dashboard-job/manual-fixes.tsv", "2026-03-04 04:00\tx\tcopied a file\n")
    ok(said(w, at(2)).startswith("Phone 1 2 of 3"), "a hand noted in manual-fixes.tsv during the night")
    os.remove(fixes)
    w.write("ops/session-check/allow-list.tsv", f"prefill-drop\t{n}\t*\tabc\twhy\n")
    ok(said(w, at(2)).startswith("Phone 1 2 of 3"), "an allow-list line that names the night's session")
    w.write("ops/session-check/allow-list.tsv", f"# prefill-drop\t{n}\t*\tabc\twhy\n")
    ok(said(w, at(2)).startswith("Phone 1 3 of 3"), "a comment there is none")
    w.posts[-1].update(push_bench="push refused: main and origin/main stand apart (a person)")
    ok(said(w, at(2)).startswith("Phone 1 2 of 3"), "its push was refused and it is on main: a hand pushed it")
    w.posts[-1].update(check="s=HOLD", push_bench="", note="post check (rules: prefill-drop): x")
    ok(said(w, at(2)).startswith("Phone 1 2 of 3"), "held, and on main: a hand posted it")
    del w.main[n]
    ok(said(w, at(2)).startswith("Phone 1 2 of 3"), "held, and nothing measures it again: not a good night")
    w.night(3, "r3")
    ok(said(w, at(3)) == "Phone 1 4 of 4, all phones 4 of 4", "held by a named rule and measured again by a later firing: good")
    t = at(2, "12:00")
    w.row("p1", t, t + H)
    ok(said(w, at(3)) == "Phone 1 3 of 4, all phones 3 of 4", "a sitting started by hand before the next firing took it up: a hand")
    w.ledger.pop()
    t = at(2, "06:30")
    w.row("p1", t, t + H, "BUSY", "device held by pid 5 (other)", campaign="")
    w.log("auto", t, "auto --only p1 @ 2026-03-04 06:30 (week of Mon 2026-03-02):", "  p1           busy       device held by pid 5 (other)", "  -> no device to measure now")
    ok(said(w, at(3)) == "Phone 1 4 of 4, all phones 4 of 4", "the phone's own later timer that found it taken is no hand")
    w.ledger.pop()
    w.posts[-2].update(note="")
    ok(said(w, at(3)).startswith("Phone 1 3 of 4"), "held without a named rule: not")
    w.night(4, verdict="TIMEOUT", words="x")
    ok(said(w, at(4)).startswith("Phone 1 3 of 5"), "a sitting that did not end ok: not a good night")
    w.choice(at(5, "02:00"))
    w.log("p1", at(5, "03:00"), "round 1")
    ok(said(w, at(5)).startswith("Phone 1 3 of 6 (1 not known)"), "a sitting without a result line: not known, never good")
    w.choice(at(6, "02:00"), None, p1=("busy", "device held by pid 5 (other)"))
    ok(said(w, at(6)).startswith("Phone 1 3 of 7 (1 not known)"), "a night the phone was held by other work: planned, and lost")
    ok(said(w, at(7, "01:00"), "last week") == "Phone 1 3 of 7 (1 not known), all phones 3 of 7" and said(w, at(7, "01:00")).startswith("Phone 1 0 of 0"), "on Monday it is last week's")
    w.given = {"on_main": None}
    ok("Phone 1 0 of" in said(w, at(3)), "origin/main unreadable: no night is called good")

    w = Week(nr, files=7)
    n = w.night(0, "r1", posted=False)
    w.post(at(0, "05:33"), [n], check="s=HOLD", push="", note="post check (rules: x): x")
    del w.main[n]
    t = at(0, "10:00")
    w.session("p1", "r1b", t, t + H, cells="matrices/dashboard-text-v1-android-r1.cells")
    w.row("p1", t, t + H)
    ok(said(w, at(0, "18:00")).startswith("Phone 1 0 of 1"), "held, and measured again by hand: a hand")
    w = Week(nr, files=7)
    w.choice(at(0, "02:00"))
    w.log("p1", at(0, "02:00"), "TOO LATE: release_by 08:00: r1 (~6h30m) would end 08:30; nothing started")
    f = w.facts(at(0))
    ok(any("too late: release_by" in x for x in f["stopped"]) and said(w, at(0)).startswith("Phone 1 0 of 1,"), "chosen, and no run fits before 08:00: the night is lost and the sheet says why")

    w = Week(nr, files=7)
    w.night(0, "r1")
    page = os.path.join(w.root, "page")
    w.schedule["devices"]["old"] = {"platform": "android", "display": "Phone 0", "identifier": "P0", "auto": False, "hold": "x", "cells": "matrices/whole.cells"}
    w.write("page/dist/cells.csv", "device_display,status\nPhone 1,not measured\nPhone 1,measured\nPhone 0,not measured\nPhone 1,excluded:x\n")
    w.write("ops/autopilot/switch.json", json.dumps({"push_bench": True, "page_repo": page}))
    w.write("logs/rehearsal/passes.tsv", "2026-03-01 04:00:00\tok\n")
    f = w.facts(at(0))
    c = dict(f["counts"])
    ok("Empty cells of the page: 2, of them 1 on devices with nights" in f["first"] and c["whole rehearsals passed"] == "1, last 2026-03-01 04:00:00", "the page's empty cells and the rehearsals")
    ok(c["days since the last admitted session"] == "p1 0", "days since the last admitted session")
    with mock.patch.object(nr, "left_out_here", lambda *a, **k: "this clone leaves out x: run `y` first"):
        c = dict(w.facts(at(0))["counts"])
    ok(c["days since the last admitted session"] == "not known: this clone leaves out x: run `y` first", "a clone without the summary does not say that no session ever was")
    book = mock.Mock(return_value=mock.Mock(classes=lambda: [mock.Mock(word=x) for x in ("weekly", "gap", "gap", "cannot", "needs")]))
    with mock.patch.object(nr, "gap_fill", mock.Mock(Book=book, WEEKLY="weekly", GAP="gap")):
        ok("Empty cells of the page: 5 on the phones, of them 3 can be measured" in w.facts(at(0))["first"], "with the night's filler in the checkout: its classes say how many can be measured")
        ok(book.call_args.kwargs == {"phone": False}, "and no phone is asked for it")
        book.side_effect = RuntimeError("no page")
        ok("Empty cells of the page: 2, of them 1 on devices with nights" in w.facts(at(0))["first"], "its page cannot be read: the plain count")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        for name in ("scripts", "android", "models"):
            os.symlink(os.path.join(REPO, name), os.path.join(tmp, name))
        sys.path.insert(0, os.path.join(tmp, "scripts"))
        sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != HERE]
        import night_report as nr
        assert nr.ROOT == tmp == nr.job.ROOT, (nr.ROOT, nr.job.ROOT)
        nr.load_sessions = (lambda real: lambda *a, **k: {n: Record(d) for n, d in real(*a, **k).items()})(nr.load_sessions)
        cases = (week_cases, machine_cases, forecast_now_cases, for_now_case, firing_cases, gone_list_cases, cause_cases, main_cases, switch_cases, for_ever_cases, own_turn_cases, too_long_cases, standing_cases, no_room_cases, unread_cases, closing_cases, own_lists_cases, left_out_cases, new_lists_cases, missing_setup_cases, release_cases, release_watch_cases, untold_cases, program_cases, phone_cases, call_cases, job_cases, second_firing_cases, cut_night_cases, guard_cases, unanswered_cases, under_way_cases, other_runs_cases, one_state_cases, join_cases, count_cases, besides_cases, typed_cases, cloud_cases, passed_cases, cut_list_cases, left_row_cases, failed_run_cases, young_cut_cases, record_name_cases)
        for case in [c for c in cases if c.__name__ in sys.argv[1:] or not sys.argv[1:]]:
            print(f"-- {case.__name__}")
            case(nr)
        p = subprocess.run([sys.executable, os.path.join(tmp, "scripts", "night_report.py"), "--at", "2026-03-02 08:30"], capture_output=True, text=True)
        ok(p.returncode == 2 and "go together" in p.stderr, "--at without the answers of that time is refused")
    print(f"{len(FAILED)} failed" if FAILED else "all passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
