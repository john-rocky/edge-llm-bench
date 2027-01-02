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
import threading
import time
import types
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
        for name in set(os.listdir(self.root)) - {"scripts", "android", "models", "methodology"}:      # nothing of the case before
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
            w = csv.DictWriter(fh, ["campaign", "platform", "device", "runtime", "engine_version", "timestamp"], restval="")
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
    shutil.move(os.path.join(w.root, "results", "raw", name), os.path.join(w.root, "elsewhere"))
    for now in (at(0, "02:35"), at(1, "08:00")):        # the same morning and the next one
        f = w.facts(now)
        said = [x for x in f["stopped"] + [g.what for g in f["findings"] if not g.person] if "has no records here" in x]
        ok(len(said) == 1 and name in said[0] and not any(g.person and name in g.what for g in f["findings"]),
           f"its folder is gone from here and from the commit: one line names it, and nobody is called ({said})")
        ok("r1" in str(week_left(nr, w, now)), f"... and its list is not taken for done ({week_left(nr, w, now)})")


def week_left(nr, w, now, key="p1"):
    """The lists of the phone's week that the look ahead still sees to come."""
    week = nr.Forecast(w.schedule, nr.known_now(), nr.Probes(w.save()), now)
    return week.left(key, nr.job.week_start(now.astimezone()))


def forecast_now_cases(nr):
    """What the checks beside the forecast ask it about a device: with no time named it is the week of now."""
    w = Week(nr, files=3)
    probes = nr.Probes(w.save())
    week = nr.Forecast(w.schedule, nr.known_now(), probes, at(0))
    ok(week.today["p1"] == nr.job.schedule_at(w.schedule, at(0))["devices"]["p1"], "the device as a sitting that begins now runs it")
    ok(week.week_cells("p1") and week.week_cells("p1") == week.week_cells("p1", at(0)), "its lists, no time named: those of now")
    ok(week.left("p1", at(0)) == week.left("p1", at(0), at(0)), "what is left of them, no time named: as of now")
    w.schedule["for_now"] = {"until": f"{at(3, '12:00'):%Y-%m-%dT%H:%M}", "devices": {"p1": {"first": ["r3"]}}}
    w.schedule["devices"]["p1"] = dict({k: v for k, v in w.schedule["devices"]["p1"].items() if k != "parts"}, cells="matrices/whole.cells", split=[], extra_cells=[
        {"cells": f"matrices/dashboard-text-v1-android-{t}.cells", "tag": t, "expected_hours": 3.5} for t in w.tags])
    week = nr.Forecast(w.schedule, nr.known_now(), nr.Probes(w.save()), at(0))
    ok(week.today["p1"] == nr.job.schedule_at(w.schedule, at(0))["devices"]["p1"] != w.schedule["devices"]["p1"], "... and with a change for some days it is the change")
    for has in (["v9.9.9"], []):
        w = Week(nr, files=2)
        dev = w.schedule["devices"]["p1"]
        dev.update(split=[dict(cells=p["cells"], min_free_gb=0, expected_hours=0.5) for p in dev.pop("parts")], extra_cells=[], cells="matrices/whole.cells")
        w.write("matrices/dashboard-text-v1-android-r1.cells", "android litert-lm m/r1 short-chat backend=cpu file=r1.litertlm beside=v9.9.9\n", "a")
        w.session("p1", "r1", at(-3), at(-3) + 3 * H, releases=has)
        w.session("p1", "r2", at(-4), at(-4) + 3 * H)
        probes = nr.Probes(w.save())
        week = nr.Forecast(w.schedule, nr.known_now(), probes, at(0))
        nights = {os.path.basename(f)[26:28]: t for f, t in week.forward(at(0), week.known, {})["p1"].items() if "android-r" in f}
        ok(len(nights) == 2 and (nights["r2"] < nights["r1"]) == bool(has), ("a list that has a newer release's numbers waits its turn in the look ahead" if has else
           "one that owes them comes first") + f" ({nights})")


def computer_release_cases(nr):
    """The sheet names the next try on each computer, and a pair left to the week only once."""
    import linux_week
    import release_morning
    import release_sitting
    import windows_week
    w = Week(nr, files=1)
    for key, platform, hour in (("desk", "mac", "02:00"), ("pc", "windows", "08:30"), ("box", "linux", "05:30")):
        path = f"matrices/{key}.cells"
        line = f"{platform} llama.cpp org/x short-chat"
        w.write(path, f"{line}\n{line} beside=b99999\n")
        dev = dict(platform=platform, display=key, identifier=key, expected_hours=1,
                   parts=[dict(tag="a", cells=path, expected_hours=1)])
        w.schedule["devices"][key] = dev
        if key == "desk":
            dev.update(queue={"lane": "desk", "mem_gb": 1})
        else:
            dev.update(release_mornings=dict(on=True))
            w.schedule["slots"].append(dict(at=hour, only=key, device="auto", weekday="fri"))
            w.session(key, "a", at(-2), at(-2, "09:30"), cells=path, releases={"llama.cpp": ["b1"]})
    def lines():
        return [s for s in w.facts(at(2))["versions"] if " releases: " in s]
    new = {"llama.cpp": ["b1", "b99999"]}
    moved = types.SimpleNamespace(new="linux llama.cpp org/y short-chat beside=b99998", release="b99998")
    with mock.patch.object(linux_week, "named_releases", return_value=new), \
            mock.patch.object(windows_week, "windows_rows", return_value=[]), \
            mock.patch.object(windows_week, "releases_of", return_value=new), \
            mock.patch.object(release_morning, "moved", return_value=[moved]), \
            mock.patch.object(release_sitting, "missing", return_value=""):
        machines = ["pc releases: llama.cpp b99999 first Thu 03-05 08:30, llama.cpp b99998 second Thu 03-05 08:30",
                    "box releases: llama.cpp b99999 first Thu 03-05 05:30, llama.cpp b99998 second Thu 03-05 05:30"]
        got = lines()
        ok(got == machines, f"one line per machine with both mornings, none for a Mac without the switch ({got})")
        dev = w.schedule["devices"]["desk"]
        dev["release_sitting"] = {"hours": 1, "a_week": 3}
        got = lines()
        ok(got == ["desk releases: llama.cpp b99999 first with part a Thu 03-05 02:00", *machines],
           f"a Mac's next part brings its pairs ({got})")
        for day in (0, 1):
            folder = w.session("desk", "release", at(day), at(day, "10:00"), cells=f"logs/dashboard-job/release-{at(day):%F}-desk.cells")
            w.rows.pop()     # neither attempt gave a summary row
            pair = dict(slug="llama_cpp_org_x_short-chat", tag="b99999", counts=False)
            w.write(f"results/raw/{folder}/beside_pairs.json", json.dumps(dict(pairs=[pair])))
        got = lines()
        ok(got == ["desk releases: org/x llama.cpp short-chat b99999 twice without a number, left to part a", *machines]
           and "twice" not in nr.mac_releases(w.schedule, "desk", dev, at(3), at(2), nr.known_now()),
           f"two refusals go back to the part, named only on the morning after the second ({got})")
        w.write(f"results/raw/{folder}/beside_pairs.json", json.dumps(dict(pairs=[dict(pair, counts=True)])))
        repeat = types.SimpleNamespace(new="mac llama.cpp org/x short-chat beside=b99999", old="mac llama.cpp org/x short-chat")
        with mock.patch.object(release_sitting.repeat_moved, "due", return_value=[repeat]):
            got = lines()
            ok(got == ["desk releases: llama.cpp b99999 second in the queue Fri 03-06 02:00", *machines],
               f"the next open part goes before a second session ({got})")
            dev["release_sitting"]["a_week"] = 2
            got = lines()
            ok(got == ["desk releases: llama.cpp b99999 second in the queue Mon 03-09 02:00", *machines],
               f"after the last sitting of the week the next one waits for Monday ({got})")
            other = w.session("desk", "a", at(1, "11:00"), at(1, "12:00"), cells="matrices/desk.cells")
            w.rows.pop()
            w.write(f"results/raw/{other}/beside_pairs.json", json.dumps(dict(pairs=[dict(pair, counts=True)])))
            got = lines()
            ok(got == ["desk releases: org/x llama.cpp short-chat b99999 still open after two sessions, left to part a", *machines]
               and "two sessions" not in nr.mac_releases(w.schedule, "desk", dev, at(3), at(2), nr.known_now()),
               f"what two sessions leave open goes back to the part, named once ({got})")


def machine_repeat_cases(nr):
    """What moved with a release is measured once more on one morning of a machine of its own (scripts/release_morning.py). Nothing measures it
    after that, so a list of it that is not on main is a person's; and it is no list of the week."""
    def world(platform, cells):
        w = Week(nr, files=1)
        for f in cells:
            w.write(f, f"{platform} litert-lm m/x short-chat backend=cpu file=x.litertlm\n")
        w.schedule["devices"]["pc"] = {"platform": platform, "display": "PC", "identifier": "PC", "expected_hours": 1, "release_by": "12:30",
                                       "parts": [{"tag": "all", "cells": "matrices/pc.cells", "expected_hours": 1}]}
        w.schedule["slots"] += [{"at": "08:30", "device": "auto", "only": "pc", "weekday": "fri"}]
        w.launchd[f"{LABEL}.pc"] = True
        w.given["installed"] = {f"{LABEL}.pc": (MON - 9 * D).timestamp()}
        return w

    def measured(w, d, tag, cells, **more):
        name = w.session("pc", tag, at(d, "08:30"), at(d, "09:30"), cells=cells, **more)
        w.rows[-1].update(platform=w.schedule["devices"]["pc"]["platform"], device="PC")
        w.row("pc", at(d, "08:30"), at(d, "09:30"), words="1 of 1 rows")
        return name

    calls = lambda f: [x.id for x in f["findings"] if x.person and x.id.startswith("unposted")]
    again, said = "logs/dashboard-job/repeat-2026-03-03-pc.cells", {}
    for post in ("none", "held", "main"):
        w = world("windows", ["matrices/pc.cells", again])
        name = measured(w, 1, "repeat", again, main=post == "main", release_again={"llama.cpp": ["b2"]})
        if post == "held":
            w.post(at(1, "09:31"), [name], check="s=HOLD", push="", note="post check (rules: prefill-drop): x")
        f = w.facts(at(1, "14:00"))
        said[post] = (len(calls(f)), any(nr.AGAIN in x or "by hand" in x and name in x for part in ("stopped", "next") for x in f[part]))
    ok(said == {"none": (1, False), "held": (1, False), "main": (0, False)},
       f"a machine's list of what moved that was never posted or is held calls a person, one on main nobody ({said})")

    # on Linux it bears the week's cells file
    lost = []
    for more in ({"release_again": {"llama.cpp": ["b2"]}}, {}):
        w = world("linux", ["matrices/pc.cells"])
        measured(w, 1, "0830", "matrices/pc.cells", main=False)
        measured(w, 2, "0530", "matrices/pc.cells", **more)
        lost.append(len(calls(w.facts(at(2, "14:00")))))
    ok(lost == [1, 0], f"a whole list that is not on main is lost although what moved was measured after it; a whole list after it makes it good ({lost})")
    root, states = nr.ROOT, []
    for more in ({"release_again": {"llama.cpp": ["b2"]}}, {}):
        w = world("linux", ["matrices/pc.cells"])
        name = measured(w, 1, "0530", "matrices/pc.cells", **more)
        os.rename(os.path.join(root, "results/raw", name), os.path.join(root, "results/raw", name.replace("-android", "-linux")))
        w.rows[-1]["campaign"] = w.rows[-1]["campaign"].replace("-android", "-linux")
        w.main = {name.replace("-android", "-linux"): 1}
        states.append(w.verdict(at(2, "14:00"), "pc")[0])
    ok(states == ["to come", "done"], f"a morning for what moved leaves the week's list to come ({states})")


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


def beside_cases(nr):
    """The lists that ran this week without their lines of a newer release beside the pinned ones, in one line a phone."""
    line = "android litert-lm m/{0} short-chat backend=cpu file={0}.litertlm engine-build=v9.9.9 beside=v9.9.9\n"
    left = "CELL_LEFT_OUT litert-lm-cpu m/{} short-chat beside=v9.9.9 cause={} launches=0 build=v9.9.9"

    def sheet(*sessions, more=""):
        w = Week(nr, files=3)
        for t in w.tags:
            w.write(f"matrices/dashboard-text-v1-android-{t}.cells", line.format(t), "a")
        w.write("matrices/day.cells", line.format("r1"))
        for i, (tag, cause, cells) in enumerate(sessions):
            w.session("p1", tag, at(0, "02:10") + i * H, at(0, "02:10") + (i + 0.9) * H, skipped=[left.format(tag, cause)] if cause else [],
                      **({"cells": cells} if cells else {}))
        return [x for x in w.facts(at(0))["ran"] if "no lines beside" in x]
    got = sheet(("r1", "no-room", None), ("r2", "no-time-this-week", None), ("r3", None, None))
    ok(got == ["p1: no lines beside this week for r1: no room; r2: no time"], f"lists without their lines beside are named with the reason, one with them is not ({got})")
    got = sheet(("r1", "no-room", None), ("day", None, "matrices/day.cells"))
    ok(got == [], f"the same line measured in another list of the week: nothing is missing ({got})")
    got = sheet(("r1", "crashed", None))
    ok(got == [], f"what the release did itself stands in the sitting's own line ({got})")


def held_repeat_cases(nr):
    """A repeat (scripts/repeat_moved.py) that is not on main is measured again by itself: the sheet says so, and nobody is called. Only a push
    that was refused is a person's."""
    calls, said = {}, {}
    for kind in ("retake", "repeat", "hand"):
        for post in ("held", "none", "refused"):
            w = Week(nr, files=2)
            w.night(0, "r1")
            cells = w.write(f"logs/dashboard-job/{kind}-2026-03-02-p1.cells", "android litert-lm m/r1 short-chat backend=cpu file=r1.litertlm\n")
            name = w.session("p1", kind, at(0, "05:40"), at(0, "06:20"), main=False, cells=os.path.relpath(cells, w.root))
            if post == "held":
                w.post(at(0, "06:21"), [name], check="s=HOLD", push="", note="post check (rules: prefill-drop): x")
            if post == "refused":
                w.post(at(0, "06:21"), [name], push="push failed: rejected")
            f = w.facts(at(0, "14:00"))
            calls[kind, post] = bool([x for x in f["findings"] if x.person and x.id.startswith("unposted")])
            said[kind, post] = [x for part in ("stopped", "next") for x in f[part] if name in x or nr.ANOTHER_NIGHT in x]
    ok([calls["repeat", x] for x in ("held", "none", "refused")] == [False, False, True] and all(calls["retake", x] for x in ("held", "none", "refused")),
       f"a repeat that is held or was never posted calls nobody, a refused push does; a retake calls each time ({calls})")
    ok(all(any(nr.ANOTHER_NIGHT in x for x in said["repeat", p]) and not any("by hand" in x for x in said["repeat", p]) for p in ("held", "none")),
       f"the sheet says that another night measures it again, and not that it was started by hand ({said['repeat', 'held']}; {said['repeat', 'none']})")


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
    for hours, second, words in ((4, None, "no start, the firing of 02:00 was still at work"), (1, "04:00", "came, 04:00"), (1, None, "no start, and no earlier firing was at work")):
        w = Week(nr, files=2, own=True, slots=("02:00", "05:30"), spare_at="04:00")
        w.night(0, "r1", hours=hours, only="p1")
        if second:
            w.night(0, "r2", clock=second, hours=1, only="p1")
        f = w.facts(at(0))
        ok(f"firing p1 04:00 (spare): {words}" in f["should"] and not [x for x in f["findings"] if x.person and "04:00" in x.what],
           f"the spare start of the night has its own line and calls nobody: {words}")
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
    w.night(0, "r1", hours=3)
    w.row("repeat-p1", at(0, "05:02"), at(0, "06:10"), words="measured again, 1 row: x (night 2): ok")
    f = w.facts(at(0))
    ok(any("05:30: absorbed" in x for x in f["should"]) and any("measured again" in x for x in f["ran"] + f["pages"] + f["stopped"] + f["should"]),
       "the week's sitting is over and what moved was measured again at 05:30: gone by too, and the sheet shows the repeat's line")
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
    c = list(w.calls(at(1)).values())
    ok(nr.to_call(c, state, at(1))[0] and a in c[0].what and b in c[0].what, "one more sitting held by the same rule, and no paper says for which row: a call that names both")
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


def page_off_cases(nr):
    """The page's own job switched off for a day or two: a line. For three days: somebody forgot it."""
    agent, w = "com.edge-llm-bench.page-job", Week(nr, files=2)
    w.post(at(0, "12:39"), ["x"], page="build 0 1s; render_check 0 80s", page_commit="abc")
    w.given = {"page_at": at(0, "12:43").timestamp(), "main_at": at(4, "06:00").timestamp()}

    def morning(d):
        f = w.facts(at(d))
        return f.get("page_off", ""), [x for x in f["findings"] if x.id.split(":")[0] == "page"], f
    ok([x.id for x in morning(2)[1]] == ["page"], "launchd was not asked: an old page is an old page")
    w.launchd[agent] = True
    ok([x.id for x in morning(2)[1]] == ["page"] and not morning(2)[0], "launchd holds its job: the same")
    w.launchd[agent] = False
    (one, f1, _), (two, f2, facts) = morning(1), morning(2)
    ok(not f1 and not f2 and "is off, and nothing here has renewed the page since 03-02 12:39 (1 day)" in one and "since 03-02 12:39 (2 days)" in two, f"off since yesterday, and since the day before: a line, no call ({one!r}, {two!r})")
    ok(two and two in nr.render(facts, [], {}, at(2)).split("<details>")[0] and "own job" not in " ".join(facts["pages"]), "... and it stands where it is seen, once")
    ok("page_host, page_host_dir, page_clone" in two and "page-job.plist.template > ~/Library/LaunchAgents/com.edge-llm-bench.page-job.plist && launchctl enable" in two and f"cd {w.root} && sed" in two,
       "it has the command that puts it in place, and names the keys it builds nothing without")
    three, f3, _ = morning(3)
    ok(not three and [x.id for x in f3] == ["page:off"] and f3[0].person and "since 03-02 12:39 (3 days)" in f3[0].what, f"the third day: one call, and no line beside it ({three!r}, {f3})")
    state, told = {}, []
    for d in range(1, 12):
        calls, state = nr.to_call(morning(d)[1], state, at(d))
        told += [d] * len(calls)
    ok(told == [3, 10], f"called on the third day, and then after seven more ({told})")
    w.given["page_at"] = at(2, "15:00").timestamp()
    ok("since 03-02 12:39 (3 days)" in morning(3)[1][0].what, "a page put out by hand meanwhile does not switch the job on")
    w.given["installed"] = {agent: at(0).timestamp()}
    ok(morning(3)[1][0].step == "launchctl enable gui/$(id -u)/com.edge-llm-bench.page-job; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.edge-llm-bench.page-job.plist", "its file is there: launchd is told to hold it")
    w.write("ops/autopilot/switch.local.json", '{"push_bench": true, "push_page": false, "publish": false}')
    f = morning(3)[1]
    ok([x.id for x in f] == ["page:off"] and "push_page and publish in ops/autopilot/switch.local.json are off too" in f[0].what, f"its switches are off as well: said with it ({f})")
    os.remove(os.path.join(w.root, "ops/autopilot/switch.local.json"))
    w.write("ops/local-paths.json", json.dumps({"switch_page": "bash page.sh on", "page_host": "h", "page_host_dir": "/d", "page_clone": "/c"}))
    f = morning(3)[1][0]
    ok(f.step == f"cd {w.root} && bash page.sh on" and "page_host" not in f.what, f"this computer's own command, with every key there ({f.step}; {f.what})")
    w.write("logs/dashboard-job/page-job.json", json.dumps({"at": int(at(2, "20:00").timestamp()), "trouble": None}))
    line, f, _ = morning(3)
    ok(not f and "since 03-04 20:00 (1 day)" in line, f"its own last run counts, and a job that is off is not told as one that does not run ({line!r}, {f})")
    w.write("ops/local-paths.json", '{"timers_off": "p9 page-job"}')
    line, f, _ = morning(3)
    ok(not line and "page:off" not in [x.id for x in f], f"off for good, as this computer's own file says: no such line and no such call ({line!r}, {f})")
    w.write("ops/local-paths.json", "{}")
    w.post(at(3, "05:50"), ["y"], page="build 0 1s; render_check 0 80s", page_commit="abd")
    w.given.update(page_at=at(3, "05:52").timestamp(), main_at=at(3, "05:40").timestamp())
    line, f, facts = morning(3)
    ok(not line and not f and "the page's own job is off" in facts["pages"], f"the posts build the page here: a word below, nothing above ({line!r}, {f})")
    w.post(at(3, "06:50"), ["y"], page="build 0 1s; render_check 1 80s — FAIL render_check")
    ok([x.id for x in morning(3)[1]] == ["page"], "... and a post whose page check failed is told as ever")
    w = Week(nr, files=2)
    w.launchd[agent] = False
    ok(morning(3)[:2] == ("", []), "a checkout that never had a page: nothing to say")
    w.given = {"page_at": at(-9).timestamp()}
    ok(morning(3)[:2] == ("", []), "... nor one with a copy of the page that somebody else builds")


def record_findings_cases(nr):
    """What GitHub found in the records and lists stands in the sheet. A morning on which GitHub gives no answer says so: it is never "nothing found"."""
    def says(*answers):
        probes, asked = nr.Probes(), []
        def run(cmd, **_):
            asked.append(cmd)
            reply = answers[len(asked) - 1]
            if reply is None:
                probes.refused = "gh: no network"
                return None
            return json.dumps(reply)
        probes.run = run
        return probes.record_findings(), asked

    run = dict(id=8, run_attempt=2, status="in_progress", created_at="2026-03-01T22:00:00Z",
               html_url="https://github.com/org/repo/actions/runs/8")
    runs = dict(workflow_runs=[run, dict(run, id=7, html_url=run["html_url"][:-1] + "7")])
    step = dict(name="Check current records and lists", status="completed", conclusion="success")
    def jobs(**changes):
        return [dict(total_count=101, jobs=[dict(id=i, steps=[]) for i in range(100)]),
                dict(total_count=101, jobs=[dict(id=101, name="renamed", steps=[dict(step, **changes)])])]
    def note(message, level="notice"):
        return dict(title="Records and lists", annotation_level=level, message=message)
    zero = note("0 findings, 0 more on the run page")
    warning = note("2 × Missing width for x", "warning")
    done = note("2 findings, 0 more on the run page")
    got, asked = says(runs, jobs(), [[dict(title="other")] * 100, [warning, done]])
    text = " ".join(got)
    ok("Missing width for x" in text and "2 ×" in text and run["html_url"] in text and "attempt 2" in text and run["created_at"] in text,
       f"the step finished while the rest of the run was busy ({got})")
    ok("status=completed" not in asked[0][2] and "branch=main" in asked[0][2] and "/runs/8/" in asked[1][2]
       and "/101/" in asked[2][2] and all("--paginate" in cmd for cmd in asked[1:]), "every job and annotation page")
    attempts = [dict(total_count=2, jobs=[dict(id=i, run_attempt=i, steps=[step]) for i in (1, 2)])]
    got, asked = says(runs, attempts, [[zero]])
    ok("/2/annotations" in asked[2][2] and "attempt 2" in " ".join(got), "read the latest successful attempt")
    attempts[0]["jobs"][-1]["steps"] = [dict(step, status="in_progress", conclusion=None)]
    got, asked = says(runs, attempts, [[zero]])
    ok("filter=all" in asked[1][2] and "/1/annotations" in asked[2][2] and "attempt 1" in " ".join(got),
       "an unfinished retry does not erase the earlier records step")
    for changes in (dict(conclusion="skipped"), dict(conclusion="cancelled"), dict(status="in_progress"), dict(name="renamed")):
        got, asked = says(runs, jobs(**changes), jobs(), [[zero]])
        ok("runs/7" in " ".join(got) and "0 findings" in " ".join(got), f"newest successful step, after {changes}")
    for notes in ([], [warning], [warning, warning, note("4 findings, 0 more on the run page")], [dict(zero, title="Records and lists v2")], [zero, warning], [zero, zero], [done],
                  [note("1 findings, 1 more on the run page")]):
        got, _ = says(runs, jobs(), [notes])
        ok("not looked at" in " ".join(got) and run["html_url"] in " ".join(got), "missing or inconsistent count")
    many = [note(f"1 × text {i}", "warning") for i in range(9)]
    got, _ = says(runs, jobs(), [many + [note("11 findings, 2 more on the run page")]])
    ok("2 more" in " ".join(got) and run["html_url"] in " ".join(got) and "not looked at" not in " ".join(got), "link to all eleven")
    away = "not looked at: gh: no network"
    for replies in ((None,), (runs, None), (runs, jobs(), None)):
        ok(away in " ".join(says(*replies)[0]), "say which error prevented the check")
    ok("not looked at" in " ".join(says(runs, jobs(name="changed"), jobs(name="changed"))[0]), "no successful step")
    w = Week(nr, files=2)
    w.night(0, "r1")
    f = w.facts(at(0))
    ok("Records and lists to look at" not in nr.render(f, [], {}, at(0)), "no finding: no part of its own")
    ok(away in nr.render(dict(f, records=[away]), [], {}, at(0)).split("Records and lists to look at")[1], "the sheet has it")


def retry_cases(nr):
    lines = ["Failures on main.", "scripts/test_widths.py — 3 runs, 3 passed on second try — failed in at least three runs in seven days: mend it"]
    with mock.patch.object(nr, "beside", return_value=lambda: (lines, 0, "")) as start:
        answer = nr.ask_retries(nr.Probes())
        cmd, limit = start.call_args.args
        ok(cmd[1].endswith("scripts/ask_again.py") and cmd[2:] == ["--week"] and 0 < limit == nr.RETRIES_S <= nr.BUDGET_S - 120, "ask for the week with a time limit")
        ok(answer() == lines, "keep one line per test")
        ok(nr.ask_retries(nr.Probes({"retries": lines}))() == lines and start.call_count == 1, "saved answers need no network")
    for reply, why in ((["gh failed"], "gh failed"), ([], "GitHub gave no answer")):
        with mock.patch.object(nr, "beside", return_value=lambda: (reply, 1, "")):
            ok(nr.ask_retries(nr.Probes())() == ["not looked at: " + why], "say why the week could not be read")
    with mock.patch.object(nr, "beside", return_value=lambda: (lines, -9, "no answer in 20 s")):
        ok(nr.ask_retries(nr.Probes())() == ["not looked at: no answer in 20 s"], "do not show a partial count")
    with mock.patch.object(nr.subprocess, "Popen") as start, mock.patch.object(nr.os, "killpg", side_effect=ProcessLookupError):
        start.return_value.wait.side_effect = subprocess.TimeoutExpired("gh", 1)
        ok("not looked at" in nr.ask_retries(nr.Probes())()[0], "the child exited just as it was killed")
    with mock.patch.object(nr, "beside", return_value=mock.Mock(side_effect=RuntimeError("reading"))):
        ok("not looked at" in nr.ask_retries(nr.Probes())()[0], "a failed collection does not stop publication")
    both = threading.Barrier(2, timeout=1)
    def slow():
        both.wait()
        time.sleep(.5)
        return lines, 0, ""
    def quick(probes):
        both.wait()
        return ["finished"]
    with mock.patch.object(nr, "beside", return_value=slow), mock.patch.object(nr.Probes, "record_findings", quick), \
            mock.patch.object(nr, "RETRIES_S", .15):
        start = time.monotonic()
        got = nr.ask_github(nr.Probes())()
        ok(got["records"] == ["finished"] and "not looked at" in got["retries"][0] and time.monotonic() - start < .4,
           "start together, one deadline, keep the prompt answer")
    with mock.patch.object(nr.Probes, "record_findings", side_effect=RuntimeError("broken")), \
            mock.patch.object(nr, "beside", return_value=lambda: (lines, 0, "")):
        got = nr.ask_github(nr.Probes())()
        ok("not looked at" in got["records"][0] and got["retries"] == lines, "a broken records lookup leaves the week intact")
    w = Week(nr, files=2)
    w.night(0, "r1")
    def waiting():
        nr.signal.raise_signal(nr.signal.SIGALRM)  # SLOW_S expires after the sheet is built
        return dict(retries=lines)
    with mock.patch.object(nr, "ask_github", return_value=waiting):
        rc, text = w.main_run(at(0), "--print-only")
    ok(rc == 0 and "waiting for GitHub" in text and "this check itself was slow" not in text,
       "name a long wait for GitHub separately from a slow build")
    sheet = nr.render(dict(w.facts(at(0)), retries=lines), [], {}, at(0))
    ok(lines[1] in sheet.split("<details>")[0] and "last seven days" in sheet, "the count is visible on the morning sheet")


def public_files_cases(nr):
    """One line says for how many files behind the numbers it is written down where they can be fetched, and nothing waits for it."""
    live, script = types.SimpleNamespace(given=None), os.path.join(nr.ROOT, "public_files.py")

    def says(text, limit=20):
        if text is not None:
            with open(script, "w", encoding="utf-8") as fh:
                fh.write(text)
        t0 = time.monotonic()
        with mock.patch.multiple(nr, PUBLIC_FILES=script, PUBLIC_FILES_S=limit):
            return nr.ask_public_files(live)(), time.monotonic() - t0
    line = "418 of 420 files that a number ran have a line in models/public-files.tsv"
    w = Week(nr, files=2)
    w.night(0, "r1")
    ok(says(None)[0] == "", "a checkout without the script: nothing")
    whole = f"import sys\nprint('no line: a/b x.gguf 0a1b2c3d4e5f (first run 2026-03-01)')\nprint({line!r})\nsys.exit(int(sys.argv[1:] == ['--check']))\n"
    ok(says(whole)[0] == f"{line}.", "its last line, also when it ends with 1 because a file has none")
    with mock.patch.object(nr.job, "public_files_waiting", lambda: ["0a1c\ty.gguf\ta/b"]):
        ok(says(whole)[0] == f"{line}; 1 more in logs/dashboard-job/public-files.tsv, not committed yet.", "what an evening step found and no commit has: said with it")
    ok(says(whole.replace("sys.exit(int(", "sys.exit(2 * int("))[0].startswith("Where the model files can be fetched: not read (exit 2: 418 of 420"), "any other end: not read")
    ok(says("import no_such_module\n")[0] == "Where the model files can be fetched: not read (exit 1: ModuleNotFoundError: No module named 'no_such_module').", "it breaks: not read, and why")
    said, took = says("import time\ntime.sleep(300)\n", 1)
    ok(said == "Where the model files can be fetched: not read (no answer in 1 s)." and took < 60, f"it hangs: not read, and the sheet goes on ({said!r}, {took:.0f} s)")
    ok(nr.PUBLIC_FILES_S == 20 and nr.PUBLIC_FILES == os.path.join(nr.ROOT, "scripts", "public_files.py"), "twenty seconds at most")
    os.remove(script)
    w.given = {"public_files": f"{line}."}
    f = w.facts(at(0))
    ok(nr.render(f, [], {}, at(0)).split("<details>")[0].count(f"\n{line}.\n") == 1 and not w.calls(at(0)), "a line where it is seen, and no call")
    w.write("logs/dashboard-job/public-files.tsv", "made-up\ty.gguf\ta/b\t1\n")
    notes = {}
    for d in range(16):
        f = w.facts(at(d))
        notes = nr.first_days(notes, f["since"], at(d))
    ok("line public files" in f["since"] and notes["line public files"]["since"] == f"{at(0):%F}", "the first morning on which new lines wait is kept")
    for d, late in ((14, False), (15, True)):
        with mock.patch.object(nr, "day_notes", lambda: notes):
            f = w.facts(at(d))
        ok(("have waited there since 03-02" in f["files"]) == late and "public" not in " ".join(x.id for x in f["findings"]), f"day {d}: {'the line says since when' if late else 'only the count'}, and nobody is called ({f['files']})")
    w.given = {}
    ok("can be fetched" not in nr.render(w.facts(at(0)), [], {}, at(0)), "no answer of that time: nothing")


def asked_programs_cases(nr):
    """A program of this computer that is asked each morning: it ends with 1 and a line when a person has something to do, else it is silent."""
    w, live = Week(nr, files=2), types.SimpleNamespace(given=None)

    def says(*entries, limit=20):
        w.write("ops/local-paths.json", json.dumps({"morning_asks": list(entries)}))
        with mock.patch.object(nr, "ASK_S", limit):
            return nr.ask_programs(live)()
    due = {"name": "faster file", "command": "echo looking; echo 'Qwen3 4B: b.gguf replies 12 % faster, the weekly list has a.gguf'; exit 1", "step": "bash lines.sh"}
    (f,), = [says(due)]
    ok((f.id, f.person, f.what, f.step) == ("asks:faster file", True, "faster file: Qwen3 4B: b.gguf replies 12 % faster, the weekly list has a.gguf", f"cd {w.root} && bash lines.sh"), f"it ends with 1: its last line as it is, and the command ({f})")
    again = says(dict(due, command=due["command"].replace("12 %", "13 %")))
    state = nr.to_call([f], {}, at(0))[1]
    ok(not nr.to_call(again, state, at(1))[0] and nr.to_call(says(dict(due, command=due["command"].replace("Qwen3 4B", "Gemma 4"))), state, at(1))[0], "another number is the same thing, another model is a new one")
    ok(says(dict(due, step=""))[0].step.startswith("no command: look at /"), "without a step it says that there is none")
    ok(not says({"name": "x", "command": "echo fine"}, {"name": "y", "command": "echo not yet; exit 2"}), "0 and 2: nothing")
    ok([(x.person, x.what) for x in says({"name": "x", "command": "echo two things; echo; exit 1"})] == [(True, "x: two things")], "an empty line behind it is not what it said")
    got = says({"name": "x", "command": "exit 1"}, {"name": "y", "command": f"{sys.executable} -c 'import no_such_module'"})
    ok([(x.person, x.what) for x in got] == [(False, "x: not asked (exit 1: it said nothing)"), (False, "y: not asked (exit 1: ModuleNotFoundError: No module named 'no_such_module')")],
       f"it ends with 1 and says nothing, or it is a program that breaks: a line, no call ({got})")
    got = says({"name": "broken", "command": "echo no such file >&2; exit 127"}, {"name": "slow", "command": "sleep 300"}, limit=1)
    ok([(x.person, x.what) for x in got] == [(False, "broken: not asked (exit 127: no such file)"), (False, "slow: not asked (no answer in 1 s)")], f"it breaks or hangs: a line, no call ({got})")
    w.write("ops/local-paths.json", json.dumps({"morning_asks": [{"name": "x"}, "y", due]}))
    n = len(nr.UNREAD)
    ok([x.id for x in nr.ask_programs(live)()] == ["asks:faster file"] and len(nr.UNREAD) == n + 2, "an entry without its command is named, and the others count")
    nr.UNREAD.clear()
    w.given = {"asks": [list(f)]}
    ok("asks:faster file" in w.calls(at(0)), "it stands in the sheet like any other")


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


def mornings(nr, w, days, only=""):
    """{day: [the calls]} and {day: the facts} over `days`, with what each morning keeps for the next one; the days on which something counts as taken
    up by nobody. `only`: findings whose id begins so."""
    state, notes, got, facts, stood = {}, {}, {}, {}, []
    for d in days:
        facts[d] = w.facts(at(d))
        mine = [x for x in facts[d]["findings"] if x.id.startswith(only)]
        got[d], state = nr.to_call(mine, state, at(d))
        said, notes = nr.standing([x for x in mine if not (x.after and state.get(x.id, {}).get("by"))], notes, at(d), True, facts[d]["silent"])
        stood += [d] if said else []
    LAST.append({d: [x.id for x in c] for d, c in got.items()})
    return got, facts, stood


def shared_firing_cases(nr):
    """Two phones on one firing: what one of them lost has the reason of its own nights, and follows from nothing that was told about the other."""
    whole = nr.lost_nights

    def morning(own, day=4, other=nr.CROWDED):
        """The finding and the lines on the runs p1 loses: p1's nights went to `own`, p3's to a firing before that was still at work."""
        w = Week(nr, files=7)
        w.schedule["devices"]["p3"] = dict(w.schedule["devices"]["p1"], display="Phone 3", identifier="P3", serial="S3", parts=[])
        nights = {"p1": [(at(d, "02:00"), own, f"lost, {own}") for d in range(5)] if own else [], "p3": [(at(d, "02:00"), other, "no turn") for d in range(5)]}
        with mock.patch.object(nr, "lost_nights", lambda schedule, key, *a, **k: nights[key] if key in nights else whole(schedule, key, *a, **k)):
            f = w.facts(at(day))
        return [x for x in f["findings"] if x.id.startswith("behind")], [x for x in f["stopped"] if x.startswith("p1: this week will end without")]
    calls, lines = morning(nr.HELD)
    ok(not calls and lines and nr.HELD in lines[0] and nr.CROWDED not in lines[0], f"others had p1, and p3 found no turn: a line on p1 with p1's reason ({lines})")
    calls, lines = morning("anchor collapse")
    ok(calls and not lines and not any(i.startswith("crowded:p3") for x in calls[0].after for i in x) and nr.CROWDED not in calls[0].what,
       f"a failure of p1's own: a person, whatever was told about p3 ({[(x.what, x.after) for x in calls]})")
    for other in ("not there", "timeout"):
        calls, lines = morning(None, other=other)
        ok(not calls and lines and "for no reason on record" in lines[0] and other not in lines[0], f"nothing on record for p1, and p3 lost its nights ({other}): a line while a night is left, without p3's reason ({lines})")
        calls, lines = morning(None, day=6, other=other)
        ok(calls and not lines and calls[0].after == () and "r6 (nothing on record" in calls[0].what and f"p3 set ({other})" in calls[0].what, f"... and no night is left: a person, and it follows from nothing told about p3 ({[(x.what, x.after) for x in calls]})")


def held_row_cases(nr):
    """What a hold, a wait and a missing build are taken for: as narrow as the records say it."""
    def review(w, name, *rows):
        w.write(f"results/raw/{name}/REVIEW.md", "| severity | rule | detail | what a person does |\n" + "".join(f"| HOLD | `{r}` | {detail} | {advice} |\n" for r, detail, advice in rows))
    w = Week(nr, files=3)
    look_at = "measure it again, or a line in ops/session-check/allow-list.tsv; litert-community/other-model as in scripts/run_flags.py"
    for rule, a, b, same, words in (
            ("prefill-drop", "litert-lm-gpu litert-community/Qwen3-4B/a short-chat on P1: 61 of 104", "litert-lm-gpu litert-community/Qwen3-8B/a short-chat on P1: 61 of 104", False, "two models whose names have three parts"),
            ("prefill-drop", "litert-lm-gpu m/x short-chat on P1: 61 of 104", "litert-lm-cpu m/x short-chat on P1: 61 of 104", False, "one model on two engines"),
            ("prefill-drop", "litert-lm-gpu m/x short-chat on P1: 61 of 104", "litert-lm-gpu m/x short-chat on P1: 58 of 104", True, "the same row on two nights"),
            ("engine-stamp", "android litert-lm: stamps v1 x3; registry v2 (pin at android/engine-pins.json)", "android llama.cpp: stamps b1 x3; registry b2 (pin at android/engine-pins.json)", False, "the stamps of two engines"),
            ("big-file-size", "ddp/session/a.bin (5.1 MB, tracked): larger than any file committed under results/raw so far (4.96 MB)", "x/b.bin (5.1 MB, tracked): larger than any file committed under results/raw so far (4.96 MB)", False, "no row is named: the run")):
        got = []
        for tag, detail in (("r1", a), ("r2", b)):
            review(w, f"n-{tag}", (rule, detail, look_at))
            got.append(nr.held_for(w.root, f"n-{tag}", "p1", rule, tag))
        ok((got[0] == got[1]) == same and "other-model" not in str(got) and ".json" not in str(got) and "results/raw" not in str(got), f"{words}: {'one cause' if same else 'two causes'} {got}")

    # a night whose line only adds that the checkout stayed behind was nobody else's
    w = Week(nr, files=7)
    for d in range(7):
        w.night(d, verdict="BUSY", words="no part left to run now: no launch began; the checkout stayed behind origin/main: two commits of its own", tag=None)
    f = w.facts(at(6))
    ok(not any(nr.HELD in x for x in f["stopped"]) and any(x.id.startswith("behind") and x.person and nr.HELD not in x.what for x in f["findings"]),
       f"seven nights that measured nothing, on a checkout behind main: not held by other work ({[x.what for x in f['findings'] if x.id.startswith('behind')]})")

    # one release: off the lists of p1 on Monday, then a whole sitting of p2 is held for it
    w, state, out = Week(nr, files=7), {}, []
    w.schedule["devices"]["p2"] = dict(w.schedule["devices"]["p1"], display="Phone 2", identifier="P2", serial="S2")
    w.night(0, "r1", words="ok; beside v9.9.9: 1 of 6 lines, exit 139 twice, left out from now on")
    calls, state = nr.to_call([x for x in w.facts(at(0))["findings"] if x.id.startswith(("newer", "unposted"))], state, at(0))
    out.append([x.id.split(":")[0] for x in calls])
    n = w.session("p2", "r2", at(1, "02:00"), at(1, "05:30"), main=False)
    review(w, n, ("failures", "android litert-lm m/x short-chat beside=v9.9.9 exit=139", "look"))
    w.row("p2", at(1, "02:00"), at(1, "05:35"), campaign=f"results/raw/{n}")
    w.post(at(1, "05:40"), [n], check=f"{n}=HOLD", push=f"not pushed: {n}: held (REVIEW.md)", note="post check (rules: failures)")
    for d in (1, 2):
        calls, state = nr.to_call([x for x in w.facts(at(d))["findings"] if x.id.startswith(("newer", "unposted"))], state, at(d))
        out.append([x.id.split(":")[0] for x in calls])
    ok(out == [[], ["unposted"], []], f"a release is off one phone's lists: no call; the next night a whole sitting of another phone is held for it: a call, once {out}")

    # one release whose build is missing for two reasons
    w, state, out = Week(nr, files=7), {}, []
    w.schedule["devices"]["p2"] = dict(w.schedule["devices"]["p1"], display="Phone 2", identifier="P2", serial="S2")
    short = "llama.cpp gpu m/x-GGUF short-chat needs engines/b9-snapdragon/bin/llama-server"
    for d in range(4):
        for key, why in (("p1", "engines/b9-snapdragon: android/engine-pins.json has no entry for it"), ("p2", "engines/b9-snapdragon: the archive did not come")):
            w.log(key, at(d, "07:00"), f"r1: rows left out tonight, the others run ({short}): side build not on the phone and not to be had here: {why}")
        found = [x for x in w.facts(at(d))["findings"] if x.id.startswith("unbuilt")]
        calls, state = nr.to_call(found, state, at(d))
        out.append((len(found), len(calls)))
    ok(out == [(1, 1), (1, 0), (1, 0), (1, 0)] and "not registered" in found[0].what and "did not come" in found[0].what, f"one release, two phones, two reasons: one finding with both, called once ({out}; {[x.what for x in found]})")

    # one rule over two phones: a drop in speed is one thing; crashes are one where they name one engine
    for rule, engines, joined in (("prefill-drop", ("litert-lm", "llama.cpp", "mlx"), True), ("failures", ("litert-lm", "llama.cpp", "executorch"), False), ("failures", ("litert-lm",) * 3, True)):
        w = Week(nr, files=7)
        w.schedule["devices"]["p2"] = dict(w.schedule["devices"]["p1"], display="Phone 2", identifier="P2", serial="S2")
        for d, (key, engine) in enumerate(zip(("p1", "p2", "p1"), engines)):
            n = w.session(key, f"r{d + 1}", at(d, "02:00"), at(d, "05:30"), main=False)
            review(w, n, (rule, f"android {engine} m/x{d} short-chat exit=139", "look"))
            w.row(key, at(d, "02:00"), at(d, "05:35"), campaign=f"results/raw/{n}")
            w.post(at(d, "05:40"), [n], check=f"{n}=HOLD", push=f"not pushed: {n}: held (REVIEW.md)", note=f"post check (rules: {rule})")
        said = " ".join(x.what for x in w.facts(at(2))["findings"] if x.id.startswith("unposted"))
        ok(("no phone is the reason" in said) == joined, f"{rule} of {len(set(engines))} engine(s) on two phones: {'one thing' if joined else 'each its own'} ({said})")


def later_post_cases(nr):
    """A post that a later firing makes: the night is its own all the same, and what is on main is said."""
    count = lambda w, now: dict(w.facts(now)["counts"])["nights without a hand, this week"]       # noqa: E731
    line = "post exit 0 (committed, or nothing new; logs/dashboard-job/autopilot-ledger.tsv) - the sitting's exit 0 stands"

    def refused(t, log="p1", **more):
        """Main refuses the night's push at 05:32; at `t` a second post makes it, and `log` has the job's line of its end."""
        w = Week(nr, files=7, **more)
        n = w.night(0, "r1", posted=False)
        w.post(at(0, "05:32"), [n], push="push failed: remote: no push now", ended=stamp(at(0, "05:34")))
        w.post(t, [n], ended=stamp(t + datetime.timedelta(minutes=2)))
        if log:
            w.log(log, t + datetime.timedelta(minutes=2), line)
        return w
    said = lambda w, now: next(iter(x for x in w.facts(now)["ran"] if "night of Mon" in x), "")       # noqa: E731
    for log in ("auto", "p1"):
        w = refused(at(1, "02:00") + datetime.timedelta(seconds=20), log)
        w.night(1, "r2")
        ok(count(w, at(1)).startswith("Phone 1 2 of 2") and not said(w, at(1)), f"the next night's firing pushes what main refused, the log of {log} has it: both nights are their own ({count(w, at(1))}; {said(w, at(1))})")
    w = refused(at(0, "07:20"), None)
    ok(count(w, at(0)).startswith("Phone 1 0 of 1") and "by hand" in said(w, at(0)), "a later post that no log of the job has: a hand")
    w = refused(at(0, "07:00"))
    w.choice(at(0, "06:40"), "p1", only="p1")
    ok(count(w, at(0)).startswith("Phone 1 0 of 1") and "by a job begun by hand" in said(w, at(0)), f"the job itself posts it, and somebody typed that job: a hand ({said(w, at(0))})")
    w = refused(at(0, "07:00"))
    w.row("p1", at(0, "06:40"), at(0, "06:59"))
    ok(count(w, at(0)).startswith("Phone 1 0 of 1") and "begun by hand at 06:40" in said(w, at(0)), f"a job typed for one phone writes no choice, its sitting's line says when it began ({said(w, at(0))})")
    w = refused(at(0, "07:21"), "auto", slots=("02:00", "05:30"))
    w.choice(at(0, "07:20"), None, p1=("done", "admitted"))
    ok("(1 not known)" in count(w, at(0)) and "not known" in said(w, at(0)) and "07:20" in said(w, at(0)), f"the firing of 05:30 came at 07:20, or somebody typed it: not known, never without a hand ({said(w, at(0))})")

    # whichever log the job had open then, and however long the post waited
    def owed(log, t, now, what, day=1, **more):
        w = Week(nr, files=7, **more)
        n = w.night(0, "r1", posted=False)
        w.post(at(0, "05:32"), [n], push="push failed: remote: no push now", ended=stamp(at(0, "05:34")))
        w.schedule["devices"]["p2"] = dict(w.schedule["devices"]["p1"], display="Phone 2", identifier="P2", serial="S2")
        what(w)
        w.post(t, [n], ended=stamp(t + datetime.timedelta(minutes=2)))
        w.log(log, t + datetime.timedelta(minutes=2), line)
        got = count(w, now)
        return got[got.index("Phone 1 "):].split(",")[0], said(w, now)
    other = lambda w: w.night(1, "r2", key="p2")       # noqa: E731
    nobody = lambda w: w.choice(at(1, "02:00"), None, p1=("waiting", "nothing for it now"))       # noqa: E731
    for name, log, clock, what in (("chose another phone, measured it and then made this post", "p2", "05:40", other), ("the same, its auto log was open again", "auto", "05:40", other),
                                   ("chose nobody and posts at once", "auto", "02:00", nobody), ("chose nobody, and the post waits for this computer's timing", "auto", "02:50", nobody),
                                   ("measured the phone itself, and the post waits an hour", "p1", "06:35", lambda w: w.night(1, "r2"))):
        got = owed(log, at(1, clock) + datetime.timedelta(seconds=30), at(1), what)
        ok(got[0] in ("Phone 1 1 of 1", "Phone 1 2 of 2") and not got[1], f"Tuesday's firing {name}: Monday is its own ({got})")
    got = owed("p1", at(0, "05:52"), at(0), lambda w: w.log("p1", at(0, "05:50"), "=== slot p1 (Phone 1, android) attempt 1"))
    ok(got[0] == "Phone 1 0 of 1" and "begun by hand at 05:50" in got[1], f"a job typed for the phone right after the firing, its post before its ledger line: a hand ({got})")

    # the computer went down between the sitting and its post, a later firing posts it
    w = Week(nr, files=7)
    t = at(0) - datetime.timedelta(hours=6, minutes=29)
    w.choice(t)
    w.log("p1", t, "=== begin")
    n = w.session("p1", "r1", at(0, "02:10"), at(0, "05:20"))
    w.log("p1", at(0, "05:21"), f"wrote results/raw/{n}/SESSION.json (admitted=True, verdict=COMPLETED)")
    w.post(at(0, "07:20"), [n], ended=stamp(at(0, "07:22")))
    f = w.facts(at(0))
    ok(any(x.startswith("p1 r1: kept") and x.endswith("on main; its sitting left no line in the ledger") for x in f["parts"]), f"a sitting without a result line whose list is on main: the list is said ({f['parts']})")
    ok("made 1 of the 1 run" in f["head"], f"... and counted ({f['head']})")
    ok(any("no result line" in x and x.endswith("; r1 on main") for x in f["ran"]) and "(1 not known)" in count(w, at(0)), f"... the night itself stays not known, and says what is out ({[x for x in f['ran'] if 'night of' in x]})")
    w.main.clear()
    f = w.facts(at(0))
    ok(not any("left no line" in x for x in f["parts"]), "one that is not on main: no such line")


def versions_block_cases(nr):
    """Everything about a newer version stands in one place of the sheet: what ran, what is missing, whose turn it is."""
    def two(**beside):
        """Two phones with the same lists; `beside`: the releases that r1 and r2 have lines of."""
        w = Week(nr, files=7)
        w.schedule["devices"]["p2"] = dict(w.schedule["devices"]["p1"], display="Phone 2", identifier="P2", serial="S2")
        w.write("ops/local-paths.json", json.dumps({"morning_call": "cat > /dev/null"}))
        for tag, releases in beside.items():
            w.write(f"matrices/dashboard-text-v1-android-{tag}.cells", "".join(f"android litert-lm m/{tag} short-chat backend=cpu file={tag}.litertlm beside={x}\n" for x in releases), "a")
        return w

    def measured(w, day, key, tag, *releases):
        """A night of one phone: the job leaves no word in the ledger of a release whose lines all ran, its name stands in SESSION.json."""
        name = w.night(day, tag, key=key)
        path = os.path.join(w.root, "results", "raw", name, "SESSION.json")
        w.write(os.path.relpath(path, w.root), json.dumps(dict(json.load(open(path, encoding="utf-8")), releases=list(releases))))

    def about(f, tag):
        return [x for x in f["versions"] if x.startswith(tag)]
    ok(not nr.job.beside_guard.said_of(["v9.9.9"] * 6, [], []), "a run that measured all lines of a release says nothing of it in the ledger")
    w = two(r1=["v9.9.9"], r2=["v9.9.9"])
    ok(nr.job.beside_tags("matrices/dashboard-text-v1-android-r1.cells", "p1") == {"v9.9.9"}, "the lists of the case have lines of a release")
    measured(w, 0, "p1", "r1", "v9.9.9")
    f = w.facts(at(0))
    ok(f["versions"] == ["v9.9.9 is on the lists of the Phone 1 (measured in r1), the Phone 2 (in no run of the night)", "v9.9.9: next: nobody's step, the coming nights measure on"],
       f"a release that ran whole on the one phone: said, and in which run ({f['versions']})")

    # one version beside itself, only for the spread by chance: not a newer version
    w = two(r1=["v9.9.9"])
    w.write("matrices/dashboard-text-v1-android-r1.cells", "# only for the spread: one version beside itself\n", "a")
    f = w.facts(at(0))
    ok(not about(f, "v9.9.9"), f"a list of one version beside itself is not in the block on newer versions ({f['versions']})")

    # off one phone for good, whole on the other one
    w = two(r1=["v9.9.9"], r2=["v9.9.9"])
    w.night(0, "r1", words="ok; beside v9.9.9: 0 of 2 lines, exit 139 twice, left out from now on")
    measured(w, 0, "p2", "r2", "v9.9.9")
    for d in (0, 1):
        got = about(w.facts(at(d)), "v9.9.9")
        ok(got[-1] == "v9.9.9: next: nobody's step, the other phones measure on" and "the Phone 1 (off its lists)" in got[0] and ("the Phone 2 (measured in r2)" in got[0]) == (d == 0),
           f"day {d}: off one phone, the other one has it: never said to be off each phone ({got})")
    w.night(1, "r1", key="p2", words="ok; beside v9.9.9: 0 of 2 lines, exit 139 twice, left out from now on")
    ok(about(w.facts(at(1)), "v9.9.9")[-1] == "v9.9.9: next: nobody's step, it is off the lists of each phone that had it", "off both: said")

    ok(not [i for i in w.calls(at(1)) if i.startswith(("newer", "several", "sick"))], "... and nobody is called for it")
    measured(w, 2, "p1", "r1", "v9.9.9")        # somebody gave it another try there
    f = w.facts(at(2))
    got = about(f, "v9.9.9")
    ok("the Phone 1 (measured in r1)" in got[0] and "the Phone 2 (off its lists)" in got[0] and got[-1] == "v9.9.9: next: nobody's step, the other phones measure on"
       and [x.what.split(": ")[0] for x in f["findings"] if x.id.startswith("newer:")] == ["v9.9.9 is off the lists of Phone 2 (since 03-03)"], f"another try on the one phone that ran whole: it is on its lists again ({got})")
    w.night(3, "r1", words="ok; beside v9.9.9: 0 of 2 lines, exit 139 twice, left out from now on")
    ok("the Phone 1 (off its lists)" in about(w.facts(at(3)), "v9.9.9")[0], "... and off again when a later night leaves it out")
    ok("file" not in nr.CALL_AGAIN, "a model file that is not there is another matter, and is called again after a week")

    # the first night of a version, the calls, and where the block stands
    w = two(r1=["b9", "v9.9.9"])
    w.night(0, "r1", words="ok; beside v9.9.9: 0 of 2 lines, exit 139 twice, left out from now on")
    w.row("repeat-p1", at(0, "05:36"), at(0, "06:30"), words="b9: first night, 5 of 22 pairs measured; the other 17 on the next nights or with their lists: m/x short-chat: ok")
    w.row("repeat-p2", at(0, "05:36"), at(0, "06:31"), verdict="DEVICE", words="b9: first night, 0 of 22 pairs measured; the other 22 on the next nights or with their lists; no sitting: the phone went away")
    f = w.facts(at(0))
    said = about(f, "b9")
    ok("b9 on the Phone 1: first night, 5 of 22 pairs measured; the others on the next nights or with their lists" in said and any(
        "b9 on the Phone 2: first night, 0 of 22 pairs measured, no sitting: the phone went away; the others" in x for x in said), f"the first night of a version, phone by phone ({said})")
    ok(said[-1] == "b9: next: nobody's step, the coming nights measure on", f"whose turn it is ({said[-1]})")
    ok(not [x.id for x in f["findings"] if x.person and "b9" in f"{x.id}{x.what}"] and not [x for x in f["stopped"] if "b9" in x], "... and none of it is a call, or stands twice")
    w.main_run(at(0))
    top = open(w.saved(f"{at(0):%F}.md"), encoding="utf-8").read().split("<details>")[0]
    ok("## New versions" in top and top.index("nobody is needed") < top.index("## New versions") < top.index("The night made") and "- b9 on the Phone 1" in top
       and open(w.saved(f"{at(0):%F}.md"), encoding="utf-8").read().count("the job took it off by itself") == 1, "the block stands before the night, and what became of a version stands there once")
    w.main_run(at(1, "08:30"))
    text = open(w.saved(f"{at(1):%F}.md"), encoding="utf-8").read()
    ok("v9.9.9 is off the lists of Phone 1 (since 03-02)" in text.split("## New versions")[1].split("The night made")[0] and "v9.9.9" not in text.split("## New versions")[0],
       "the next morning: a release off the lists stands in the block, not among what a person still owes")

    # the road of new releases: what it brought, and what it waits for
    w = two(r1=["v9.9.9"])
    w.night(0, "r1")
    w.row("release-road" if not nr.release_road else nr.release_road.NAME, at(0, "06:00"), at(0, "06:01"), words="v9.9.9 is on main")
    brought = [{"what": "litert-lm-v9.9.9: its lines are on main", "since": "2026-03-02 06:00:00", "person": False, "why": "", "step": ""},
               {"what": "llama.cpp-b9", "since": "2026-03-01", "person": True, "why": "two checks failed", "step": "look at it"}]
    with mock.patch.object(nr.release_road, "news", lambda top, since: brought):
        f = w.facts(at(0))
    ok(about(f, "v9.9.9")[1] == "v9.9.9, 03-02 06:00: its lines are on main" and about(f, "llama.cpp-b9") + about(f, "b9: ") == ["llama.cpp-b9 waits for a person since 2026-03-01", "b9: next: a person's step (its call)"],
       f"what the road brought, and what waits for a person ({f['versions']})")

    # a file the release does not have, by the function of the road; what is missing for a computer's mornings; the falls that are still open
    def waits(*got):
        return mock.patch.object(nr.release_road, "waiting_files", lambda top: [dict({"tag": "b9", "phones": ["p1"], "since": "2026-03-01", "file": "b9-snapdragon"}, **x) for x in got]
                                 if top == nr.ROOT else [], create=True)
    w = two()
    for d in range(5):
        w.night(d, f"r{d + 1}")
    with waits({}):
        f = w.facts(at(0))
    ok(f["versions"] == ["b9: the Phone 1 waits for its file b9-snapdragon since 03-01; the other phones measure it",
                         "b9: next: nobody's step, no list of the week has it any more, and the job looks for the file at every start"] and not [x for x in f["findings"] if x.id.startswith("nofile:")],
       f"a file that is not there yet: a line ({f['versions']})")
    state, out = {}, []
    for d, x in ((0, {}), (4, {"waits_since": "2026-02-25"}), (5, {"waits_since": "2026-02-25", "tag": "b10", "since": "2026-03-07"}), (13, {"waits_since": "2026-02-25"}), (14, {"waits_since": "2026-03-08"})):
        with waits(x):
            calls, state = nr.to_call([x for x in w.facts(at(d))["findings"] if x.id.startswith("nofile:")], state, at(d))
        out.append(len(calls))
    ok(out == [0, 1, 0, 0, 1] and "this phone stays on the pinned version until somebody looks" in calls[0].what and calls[0].step.endswith("--jq '.assets[].name'"),
       f"seven days without a file: one call, also when a newer version came out in between; a wait that begins later has one of its own ({out})")
    with mock.patch.object(nr.release_road, "waiting_files", lambda top: [{"tag": "b9"}], create=True):
        f = w.facts(at(0))
    ok(any("the files a newer release does not have" in x.what for x in f["findings"]) and f["head"], "an entry without its phones: named, and the sheet is made")
    w = two()
    w.night(0, "r1")
    with mock.patch.object(nr.job, "release_mornings_off", lambda schedule: {"pc": "no key booked in windows_host.json"}, create=True):
        f = w.facts(at(0))
    c = [x for x in f["findings"] if x.id == "mornings:pc"]
    ok(len(c) == 1 and c[0].person and "no key booked in windows_host.json" in c[0].what, "a computer whose release mornings are on and cannot begin: a person")
    w.write("logs/dashboard-job/open-falls.json", json.dumps({"at": "2026-03-02 07:00", "falls": [
        {"metric": m, "row": {"model": "M 1B", "label": "4-bit", "device": "D", "processor": "GPU", "task": "short-chat"}, "older": "v1", "newer": "v2", "told": "2026-03-01", "pairs": 0, "said": s}
        for m, s in (("mem_peak_mb", None), ("decode_tps", None), ("mem_peak_mb", "measured again in one session tonight"))]}))
    f = w.facts(at(0))
    ok(f["falls"] == ["M 1B 4-bit, D GPU, short-chat, memory, v1 against v2: not stated (memory peaks of two versions are not compared here)",
                      "M 1B 4-bit, D GPU, short-chat, decode, v1 against v2: first seen 03-01, not measured in one session yet",
                      "M 1B 4-bit, D GPU, short-chat, memory, v1 against v2: measured again in one session tonight"] and not [x for x in f["findings"] if x.person], f"the falls that are still open: a line each, a fall in memory is not stated ({f['falls']})")
    for text in ("[]", "{", '{"falls": [1, {}]}', '{"falls": 5}', '{"falls": [{"row": {"model": "M"}, "older": "v1", "newer": "v2"}]}'):
        w.write("logs/dashboard-job/open-falls.json", text)
        ok(w.facts(at(0))["falls"] == [], f"that file holds {text}: nothing is said, and the sheet is made")


def upstream_cases(nr):
    """The newest version of each engine, and the table of fastest forms: asked beside the sheet, which never waits for the network."""
    def found(name, pins, newest, day="2026-03-01", behind=True, places=None, why=None):
        return {"name": name, "runtime": name, "pins": pins, "newest": newest, "day": day, "behind": behind, "why": why, "action": "", "news": [], "places": places or [f"github:x/{name}"]}
    w = Week(nr, files=7)
    for d in range(7):
        w.night(d, f"r{d + 1}")
    asked = []
    whole = nr.Probes.release
    swift = found("mlx-swift", ["1.6.0"], "1.7.0", places=["github:ml-explore/mlx-swift"])
    w.given = {"upstream": {"releases": [swift, found("uzu", ["0.4"], "0.5"), found("core-ai", ["2.0"], "2.0", behind=False), found("core-ai main", ["abc"], "def", places=["github:x/core-ai@main"]),
                                         found("litert-lm", ["v0.2.0"], "v0.3.0", places=["github:google-ai-edge/LiteRT-LM"])],
                            "defaults": ["llama.cpp b3: prompt reuse"],
                            "again": ["lines older than 90 days: 2 of 40", *(f"not looked at: place {i}" for i in range(5))]}}
    with mock.patch.object(nr.Probes, "release", lambda self, repo: asked.append(repo) or whole(self, repo)):
        f = w.facts(at(2))
    c = [x for x in f["findings"] if x.id.startswith("release:")]
    ok(len(c) == 1 and c[0].person and all(x in c[0].what for x in ("3 new releases are out", "mlx-swift 1.7.0 is out since 03-01, we measure 1.6.0", "uzu 0.5", "litert-lm v0.3.0")) and "core-ai" not in c[0].what,
       f"three releases nobody took up: one call with all of them ({[x.what for x in c]})")
    ok("google-ai-edge/LiteRT-LM" not in asked and "pytorch/executorch" in asked, "a repository that was read is not asked again, one that was not is")
    ok("mlx-swift 1.7.0: next: a person's step, its request" in f["versions"], "... and each stands in the block on newer versions")
    ok([v for k, v in f["counts"] if k == "the table of fastest forms"] == ["lines older than 90 days: 2 of 40", *(f"not looked at: place {i}" for i in range(3)), "2 more like it"], "the table of fastest forms: a few lines")
    ok(f["counts"][-2:] == [("the table of fastest forms", "2 more like it"), ("the makers' defaults", "llama.cpp b3: prompt reuse")],
       "the makers' defaults follow all the counts of fastest forms")
    w.given["upstream"]["defaults"] = []
    ok("the makers' defaults" not in dict(w.facts(at(2))["counts"]), "all the same: no line")
    if hasattr(nr.release_road, "PHONE_RUNTIMES"):
        w.row(nr.release_road.NAME, at(2, "06:00"), at(2, "06:01"), words="nothing to do")
        f = w.facts(at(2))
        ok("litert-lm" not in next(x.what for x in f["findings"] if x.id == "release:new") and "v0.3.0: next: nobody's step, it comes onto the lists by itself" in f["versions"],
           "a release whose lines the road brings by itself: a line, no call")
        w.ledger.pop()
    w.given["upstream"]["releases"] = [swift]
    out, state = [], {}
    for d in range(7):
        if d == 4:
            w.given["upstream"]["releases"] = [swift, found("uzu", ["0.4"], "0.5", day="2026-03-04")]
        calls, state = nr.to_call([x for x in w.facts(at(d))["findings"] if x.id.startswith("release:")], state, at(d))
        out.append(len(calls))
    ok(out == [0, 1, 0, 0, 1, 0, 0], f"a release: called once, when a day is over since it came out, and again when another one comes ({out})")
    w.given["upstream"]["releases"] = [swift, found("mlx", ["1.7.0"], "1.7.0", behind=False), found("mlx-swift-lm", ["3.0"], "3.0", behind=False)]
    w.rows.append(dict(w.rows[0], runtime="mlx-lm", engine_version="1.7.0"))
    for lock in ({"arms": {"mlx-lm": {"mac": {"packages": {"mlx": "1.7.0"}}}}}, {"arms": {"mlx-swift-lm": {"mac": {"tag": "1.7.0"}}}}):
        w.write("environment.lock.json", json.dumps(lock))
        ok([x for x in w.facts(at(2))["findings"] if x.id == "release:new"], f"another engine has the same number: that is no pin of this one ({list(lock['arms'])[0]})")
    w.write("environment.lock.json", '{"arms": {"mlx-swift-lm": {"mac": {"mlx_swift": "1.7.0"}}}}')
    ok(not [x for x in w.facts(at(2))["findings"] if x.id == "release:new"] and "mlx-swift 1.7.0: next: nobody's step, a pin or a request names it" in w.facts(at(2))["versions"], "one that a pin names: a line")

    # the process that asks
    top = os.path.join(nr.ROOT, "asks")
    os.makedirs(os.path.join(top, "scripts"))

    def answer(watch, again, limit=5, defaults="def report(root, found): return [found[0].newest, root[-4:]]"):
        for name, text in (("release_watch", watch), ("check_again", again), ("engine_defaults", defaults)):
            with open(os.path.join(top, "scripts", f"{name}.py"), "w", encoding="utf-8") as fh:
                fh.write(text)
        live = nr.Probes()
        with mock.patch.multiple(nr, ROOT=top, UPSTREAM_S=limit, release_watch=mock.Mock(spec=["look"]), check_again=mock.Mock(spec=["report"])):
            t0 = time.monotonic()
            return nr.ask_upstream(live)(), time.monotonic() - t0
    watch = """import collections, time
Found = collections.namedtuple("Found", "name newest")
W = collections.namedtuple("W", "name places")
WATCHED = (W("uzu", ("pypi:uzu",)),)
def look():
    print("a warning of a library")
    return [Found("uzu", "0.5"), Found("hub:a/b", "2026-03-01")]
"""
    again = "import release_watch as watch\ndef report(root, whole):\n    return [f'{len(watch.look())} places, {whole}', root[-4:]]\n"
    got, _ = answer(watch, again)
    first = {"releases": [{"name": "uzu", "newest": "0.5", "places": ["pypi:uzu"]}], "again": ["2 places, False", "asks"]}
    ok(got == dict(first, defaults=["0.5", "asks"]), f"all three are asked, the network once ({got})")
    got, _ = answer(watch, again, defaults="def report(root, found): return []")
    ok(got == dict(first, defaults=[]), "a complete answer with no changes")
    got, _ = answer(watch, again, defaults="raise ValueError('no settings')")
    ok(got == dict(first, defaults=["not looked at: ValueError: no settings"]), f"the first two answers stand ({got})")
    got, _ = answer(watch, again, defaults="raise SystemExit(3)")
    ok(got["again"] == first["again"] and "exit 3" in got["defaults"][0], "a silent exit before the last answer")
    got, took = answer(watch, again.replace("def report(root, whole):", "import time\ndef report(root, whole):\n    time.sleep(60)"), 2)
    ok(took < 8 and got["releases"] and got["again"] == got["defaults"] == ["not looked at: no answer in 2 s"], f"one that does not answer: what was said stands, and the sheet goes on ({took:.1f} s)")
    got, _ = answer("raise ValueError('no table')", again)
    ok(got["again"] == got["defaults"] == ["not looked at: ValueError: no table"], f"one that breaks: its error ({got})")
    with mock.patch.multiple(nr, release_watch=mock.Mock(spec=[]), check_again=None):
        got = nr.ask_upstream(nr.Probes())()
        ok(got["again"] == got["defaults"] == ["not looked at: this checkout has no scripts/check_again.py yet"], "a checkout without them")


def follow_cases(nr):
    """What follows from another call: when it is called itself, and that nobody is said to have left it lying."""
    F, day = nr.Finding, datetime.timedelta(days=1)
    first, x = at(0), F("x", True, "the cause", "step", "x")
    follows = lambda print_, *after: F("follow", True, "what follows", "step", print_, after=tuple((a,) for a in after))        # noqa: E731
    calls, state = nr.to_call([x, follows("a", "x")], {}, first)
    ok([c.id for c in calls] == ["x"] and state["follow"].get("by"), "what follows goes with its cause")
    for print_, after, want in (("a", ("x", "y"), []), ("a; b", ("x",), []), ("a; b", ("x", "y"), ["follow"])):
        ok([c.id for c in nr.to_call([x, follows(print_, *after)], state, first + day)[0]] == want,
           f"the next day {'it grew' if ';' in print_ else 'it is the same'}, for {'a reason nobody was told of' if 'y' in after else 'the reason told'}: {'a call' if want else 'none'}")

    # several releases off the lists, morning after morning
    state, out = {}, []
    for d in range(40):
        calls, state = nr.to_call([F("several:versions", True, "2 versions, day {d}", "step", "several")], state, first + d * day)
        out.append(len(calls))
    ok(out == ([1] + [0] * 6) * 5 + [1] + [0] * 4, "several versions off the lists: one call in seven days, as long as there are several")

    # a row the post kept back, of a release that is off that phone's lists
    w = Week(nr, files=7)
    w.night(0, "r1", words="ok; beside v9.9.9: 1 of 6 lines, exit 139 twice, left out from now on")
    def row(tag, device="p1"):
        return {"device": device, "what": f"litert-lm m/x short-chat at {tag} of r1", "kind": "row", "why": "crashed", "since": at(0, "05:40"), "next": "", "person": True, "step": "look", "then": ""}
    with mock.patch.object(nr, "held_now", lambda *a, **k: ([row("v9.9.9"), row("v8.8.8"), row("v9.9.9", "p2")], [])):
        got = [x.what for x in w.build(at(0))["findings"] if x.person and "short-chat at" in x.what]
    ok(sum(x.count("at v9.9.9 of r1") for x in got) == 1 and any("v8.8.8" in x for x in got), f"a kept-back row of a release that is off that phone: nobody's step ({got})")

    # what only follows is not taken up by nobody: it waits with its cause
    w = Week(nr, files=7)
    w.write("ops/local-paths.json", json.dumps({"morning_call": "cat > /dev/null"}))
    seen = []
    w.night(0, "r1")
    for d in range(2):      # the second night has no firing: a call, and the list that has no night left goes with it
        with mock.patch.object(nr, "standing", side_effect=nr.standing) as said:
            w.main_run(at(d))
        kept = json.load(open(w.saved("state.json"), encoding="utf-8"))
        seen.append(({f.id for f in said.call_args.args[0] if f.person}, {i for i, x in kept.items() if x.get("by")}))
    ok(any(by for _, by in seen) and all(not ids & by for ids, by in seen), f"what goes with another call is not counted as taken up by nobody ({seen})")


def newer_cases(nr):
    """A newer release measured beside the pinned one: what became of it is a line, also that it is left out for good."""
    crash = "ok; beside v9.9.9: 0 of 8 lines, crashed at three launches in a row (exit 139), left out for the rest of the sitting"
    w = Week(nr, files=7)
    w.night(0, "r1", words=crash)
    w.night(1, "r2", words=crash.replace("for the rest of the sitting", "from now on"))
    w.night(2, "r3", words="ok; beside v9.9.9: 0 of 8 lines, crashed (exit 139), left out since 2026-03-03; release_by 08:00: not started, left for a later firing this week: r4")
    for d in range(3, 7):
        w.night(d, f"r{d + 1}", words="ok; beside v9.9.9: 0 of 8 lines, crashed (exit 139), left out since 2026-03-03")
    got, facts, stood = mornings(nr, w, range(7))
    ok([len(c) for c in got.values()] == [0] * 7 and not stood, "a release that crashes on every night and is left out for good: no call")
    off = "v9.9.9 is off the lists of Phone 1 (since 03-03): crashed at three launches in a row (exit 139); the job took it off by itself, the pinned release stands"
    ok(all(off in facts[d]["versions"] for d in range(1, 7)) and off not in facts[0]["versions"], f"... what happened and what the job did stand in the block, every morning ({facts[1]['versions']})")
    text = nr.render(facts[1], got[1], {}, at(1))
    ok(text.count(off) == 1 and off in text.split("<details>")[0], "... above the fold, and once")
    ok(any(x == "v9.9.9 on the Phone 1: 0 of 8 lines; crashed at three launches in a row (exit 139), the pinned rows ran on; the next night measures it again" for x in facts[0]["versions"]), "the first night is a line")
    ok("made 1 of the 1 run" in facts[1]["head"], "... and the night is whole")
    w.schedule["devices"]["p2"] = dict(w.schedule["devices"]["p1"], display="Phone 2", identifier="P2", serial="S2")
    w.night(5, "r1", key="p2", words="ok; beside v9.9.9: 0 of 2 lines, crashed (exit 139), left out from now on")
    got, facts, _ = mornings(nr, w, range(7), "newer")
    ok(not sum(map(len, got.values())) and any("Phone 1 (since 03-03), Phone 2 (since 03-07)" in x.what for x in facts[5]["findings"]), "on another phone too: the same line names both")

    # its rows and how much slower it was, from the sittings' own lines
    w = Week(nr, files=7)
    slow = "too slow (launches at least 2 times as long as the pinned ones, 31 minutes more in one night)"
    w.night(0, "r1", words=f"ok; beside b9: 2 of 4 lines, {slow}, left out from now on")
    n = f"results/raw/{at(0):%F}-dashboard-v1-p1-r1-android/SESSION.json"
    whole = json.load(open(os.path.join(w.root, n), encoding="utf-8"))
    w.write(n, json.dumps(dict(whole, skipped=[f"CELL_LEFT_OUT llama.cpp-{b} m/Q-GGUF short-chat beside=b9 cause=slow over=1900 launches=1 build=b9" for b in ("gpu", "cpu")] + ["CELL_LEFT_OUT litert-lm-cpu m/x short-chat beside=v7 cause=hung limit=9 launches=1 build=v7"],
                              beside=["BESIDE_TIME build=llama.cpp/b9 beside=b9 run=1 over=100 slower=9.00", "BESIDE_TIME build=llama.cpp/b9 beside=b9 run=1 over=1900 slower=4.00,4.20,1.10f,4.60", "BESIDE_TIME build=litert-lm/v7 beside=v7 run=1 over=10 slower=1.00"])))
    got = [x for x in w.facts(at(0))["versions"] if x.startswith("b9 is off")]
    ok(got == [f"b9 is off the lists of Phone 1 (since 03-02): {slow}, the middle launch 4.2 times as long; left out: llama.cpp-gpu m/Q-GGUF short-chat and 1 more; the job took it off by itself, the pinned release stands"],
       f"the line names the rows and how much slower it was ({got})")

    # two versions within seven days, a third one, and two that lie further apart
    def taken_off(*on):
        """The calls of ten mornings when each of the versions was taken off on its day."""
        w = Week(nr, files=7)
        for d in range(10):
            w.night(d, f"r{d % 7 + 1}", words="; ".join(["ok"] + [f"beside v{i}: 0 of 4 lines, crashed (exit 139), left out {'from now on' if d == x else f'since {at(x):%F}'}" for i, x in enumerate(on) if d >= x]))
        got, facts, _ = mornings(nr, w, range(10))
        return {d: [c.id for c in cs if c.id.startswith(("newer", "several", "sick"))] for d, cs in got.items()}, [c.what for cs in got.values() for c in cs if c.id.startswith("several")]
    got, said = taken_off(1, 3, 6)
    ok({d: c for d, c in got.items() if c} == {3: ["several:versions"]} and said[0].startswith("2 newer versions were taken off lists within seven days: v0 (Phone 1, since 03-03), v1 (Phone 1, since 03-05)"), f"two within seven days: one call, and none for the third ({got}, {said})")
    ok(not any(taken_off(0, 8)[0].values()), "eight days apart: none")

    # the job takes it off night after night and never for good
    w = Week(nr, files=7)
    for d, why in enumerate(("crashed at three launches in a row (exit 139)", "hung (limit 1200 s)", "crashed at three launches in a row (exit 134)", "hung (limit 1200 s)")):
        w.night(d, f"r{d + 1}", words=f"ok; beside v9.9.9: 1 of 8 lines, {why}, left out for the rest of the sitting")
    got, facts, _ = mornings(nr, w, range(4))
    c = got[2][0] if got[2] else None
    ok([[x.id for x in c] for c in got.values()] == [[], [], ["sick:v9.9.9"], []] and "broke off on the Phone 1 on 3 of the last 7 nights and is still on its lists" in c.what, f"it broke off on three nights, for a cause of its own each, and is still on the lists: a call ({got})")
    ok(facts[3]["versions"][-1] == "v9.9.9: next: a person's step (its call)", f"... and the block says whose step it is ({facts[3]['versions']})")
    n = f"results/raw/{w.night(4, 'r5')}/SESSION.json"
    w.write(n, json.dumps(dict(json.load(open(os.path.join(w.root, n), encoding="utf-8")), releases=["v9.9.9"])))
    ok(not [x.id for x in w.facts(at(4))["findings"] if x.id.startswith("sick")], "the next night it ran whole: nothing to call for")
    # the time of the night for newer releases was used up
    for words, said in (("the 30 minutes a night has for newer releases were used up (32 by this one)", "newer releases had used up their 30 minutes of the night (32 by this one)"),
                        ("v9.9.9-pregpu the 30 minutes a night has for newer releases were used up", "another newer release had used up the 30 minutes of the night")):
        w = Week(nr, files=7)
        w.night(0, "r1", words=f"ok; beside b13642: 0 of 4 lines, {words}, left out for the rest of the night")
        f = w.facts(at(0))
        ok(f"b13642 on the Phone 1: 0 of 4 lines; {said}; the next night measures it again" in f["versions"] and not [x for x in f["findings"] if x.person], f"no time left for it: a line ({said[:24]})")

    # a sitting held for rows of the release alone
    def held(d, tag, row):
        name = w.night(d, tag, main=False, posted=False, words=crash if d < 2 else crash.replace("for the rest of the sitting", "from now on"))
        w.write(f"results/raw/{name}/REVIEW.md", f"| severity | rule | detail | what a person does |\n| HOLD | `failures` | {row} exit=139 | look |\n")
        w.post(at(d, "05:31"), [name], check=f"{name}=HOLD", push="not pushed: held", note="held (rules: failures)")
    w = Week(nr, files=7)
    for d in range(3):
        held(d, f"r{d + 1}", f"litert-lm_android_cpu m/x{d} short-chat beside=v9.9.9")
    got, facts, _ = mornings(nr, w, range(3))
    ok([[x.id.split(":")[0] for x in c] for c in got.values()] == [["unposted"], [], []], "three nights held for rows of that release alone, then left out for good: one call for all of it")
    text = nr.render(facts[2], [], nr.to_call(facts[2]["findings"], {"cause newer v9.9.9": {"print": [], "at": f"{at(0):%FT%H:%M}", "seen": f"{at(0):%FT%H:%M}"}}, at(2))[1], at(2))
    ok("- v9.9.9 is off the lists" in text.split("## New versions")[1].split("##")[0] and "told 03-02: v9.9.9" not in text, "... and that it is off the lists stands in the block on newer versions, not among what was told before")
    calls, _ = nr.to_call(facts[2]["findings"], {}, at(2))
    ok(len(calls) == 1 and "3 captured sessions" in calls[0].what and "off the lists" not in calls[0].what, "both on one morning: the call is for the sessions that are held")
    held(3, "r4", "litert-lm_android_cpu m/other short-chat")
    got, _, _ = mornings(nr, w, range(4))
    ok(len(got[3]) == 1, "a row of the pinned release is held besides: a call of its own")

    # its build is not registered
    w = Week(nr, files=7)
    w.night(0, "r1")
    short = "llama.cpp x/Q-GGUF short-chat needs engines/b13656-snapdragon/bin/llama-server"
    for t in ("t", "b1"):
        w.log("p1", at(0, "20:30"), f"{t}: rows left out tonight, the others run ({short}; {short}): side build not on the phone and not to be had here: engines/b13656-snapdragon: android/engine-pins.json has no entry for it (by hand: android/README.md, 'Side builds')")
    w.night(1, "r2")
    w.night(2, "r3")
    got, _, _ = mornings(nr, w, range(3), "unbuilt")
    ok([len(c) for c in got.values()] == [0, 1, 0] and got[1][0].what == "b13656 has not run on the Phone 1: its build is not registered (engines/b13656-snapdragon for t, b1)", "a release whose build is not registered: one call for it, not one a row")


def one_event_cases(nr):
    """What asks nobody for anything is a line, and what follows from something told is no second call."""
    away = ("not-ready", "not visible to adb")
    w = Week(nr, files=7)
    w.given = {"phones": {"p1": {"state": None}}}
    for d in range(3):
        w.choice(at(d, "02:00"), None, p1=away)
    got, facts, _ = mornings(nr, w, range(3))
    ok([[x.id for x in c] for c in got.values()] == [["phone:p1"], [], []] and any(x.id.startswith("behind:") and x.person for x in facts[1]["findings"]),
       "a phone that is away: called for once; what its nights cost follows from it and is no second call")
    w.given = {}
    w.night(3, "r1")
    got, _, _ = mornings(nr, w, range(4))
    ok(not got[3], "... also on the morning it is back")
    w.night(4, verdict="ABORTED", words="anchor collapse 0.41 of 104")
    got, _, _ = mornings(nr, w, range(5))
    ok([x.id for x in got[4]] == [f"behind:the phones:{MON:%F}"], "a night lost to something else, which nobody was told of: a call")

    # a firing that came too late for every run left: one in a week, and two
    late = "TOO LATE: release_by 08:00: r2 (~3h30m) would end 08:20; nothing started"
    w = Week(nr, files=7, own=True)
    for d in range(7):
        w.choice(at(d, "02:00"), None, p1=("done", "its own firing takes it"))
        if d in (1, 2):
            w.choice(at(d, "02:00"), "p1", only="p1")
            w.log("p1", at(d, "02:00"), late)
        else:
            w.night(d, f"r{d + 1 if d < 1 else d - 1}", only="p1")
    got, facts, _ = mornings(nr, w, range(7))
    told = [x for c in got.values() for x in c]
    ok(told and {x.id for x in told} == {f"behind:p1:{MON:%F}"} and "Nights lost to: no run left fits" in told[0].what,
       f"two such nights in one week: a call, once a run is lost to them ({[x.what for x in told]})")

    # a night that was over before its last run, one that began too late for it, and one on which the phone was in use
    for words, said in ((late, nr.TOO_LATE),
                        ("line: no room left: release_by 08:00 less r2 ~3h30m: waited 4h10m (02:00-06:10) behind other work; left the line", "held"),
                        ("line: no room left: release_by 08:00 less the anchor phase ~12m and r2 ~3h30m: the latest start 04:17 has passed; the line not joined", "the night ended before all that was planned")):
        w = Week(nr, files=7, own=True)
        for d in range(7):
            w.choice(at(d, "02:00"), None, p1=("done", "its own firing takes it"))
            if d == 1:
                w.choice(at(d, "02:00"), "p1", only="p1")
                if said == nr.TOO_LATE:
                    w.log("p1", at(d, "02:00"), words)
                    continue
                if said != "held":
                    w.row("p1", at(d, "02:00"), at(d, "03:00"), "OK", "ok")
                w.row("p1", at(d, "02:00"), at(d, "06:10"), "BUSY", words, campaign="")
            else:
                w.night(d, f"r{d + 1 if d < 1 else d}", only="p1")
        got, facts, _ = mornings(nr, w, range(7))
        ok(not any(got.values()) and any("this week will end without r7" in x and said in x and "the next week's nights measure them again" in x for x in facts[6]["stopped"]),
           f"a week that ends without a run ({said}): a line")
        first = w
    # the week after it, without the same run again
    for d in range(7, 13):
        first.night(d, f"r{d - 6}", only="p1")
    w = first
    ok(not any(x.id.startswith("twice") for x in w.facts(at(7))["findings"]), "one week without it: no call on Monday")
    got, facts, _ = mornings(nr, w, (13, 14, 15), "twice")
    ok([len(c) for c in got.values()] == [0, 1, 0] and got[14][0].what == "two weeks running ended without: p1 r7" and got[14][0].step.endswith("./bench dashboard-job p1 --cells matrices/dashboard-text-v1-android-r7.cells"),
       "two weeks running without it: one call, on Monday, with the command for the run")
    lacks = "matrices/dashboard-text-v1-android-r7.cells"       # a computer's list is counted whether it is new or not, so what is new is taken out behind it
    for came, want in ((set(), 1), ({lacks}, 0)):
        with mock.patch.object(nr, "ended_short", lambda week, monday, known: {"p1": {lacks: "r7"}}), mock.patch.object(nr.Probes, "new_lists", lambda self, since: came if since <= at(0, "00:00") else set()):
            ok(len([x for x in w.facts(at(14))["findings"] if x.id.startswith("twice")]) == want, f"... {'and not for a list that came in the first of them' if came else 'whatever kind of device it is'}")

    # no network when the post pushed
    w = Week(nr, files=7)
    name = w.night(0, "r1", main=False, posted=False)
    w.post(at(0, "05:31"), [name], push="push failed: ssh: Could not resolve hostname github.com: nodename nor servname provided")
    w.night(1, "r2")
    f = w.facts(at(0))
    ok(not [x for x in f["findings"] if x.person] and any("no network; next: nothing: the next post pushes it too" in x for x in f["stopped"]), "a push that found no network: the next post takes it along, nobody")
    ok(starts(w.calls(at(1)), "unposted"), "... it is not on main on the second morning either: a person")
    w.main[name] = 1
    ok(not w.calls(at(1)), "... it is: nobody")

    # a state from before the causes were kept
    f = nr.Finding("unposted:held by the session check: x", True, "x", "cd /x", "a; b", causes=("p1: x: m/a",))
    old = {f.id: {"print": ["a", "b"], "at": f"{at(0):%FT%H:%M}", "seen": f"{at(0):%FT%H:%M}"}}
    ok(nr.to_call([f], old, at(1))[0] == [] and nr.to_call([f._replace(print="a; c")], old, at(1))[0], "what was told before its cause was kept is not told again; what is new in it is")

    # one rule on several phones
    def held(w, d, key, tag, **more):
        name = w.night(d, tag, key=key, main=False, posted=False, **more)
        w.write(f"results/raw/{name}/REVIEW.md", f"| HOLD | `prefill-drop` | android litert-lm m/{tag}{d} short-chat on P1: 61 of 104 | look |\n")
        w.post(at(d, "07:59"), [name], check=f"{name}=HOLD", push="not pushed: held", note="held (rules: prefill-drop)")
    for phones, want in ((("p1", "p2"), [1, 1, 0, 0]), (("p1",), [1, 1, 1, 1])):
        w, got, state = Week(nr, files=7), [], {}
        w.schedule["devices"]["p2"] = dict(w.schedule["devices"]["p1"], display="Phone 2", identifier="P2", serial="S2")
        for d in range(4):
            for key in phones:
                held(w, d, key, f"r{d + 1}")
            calls, state = nr.to_call([x for x in w.facts(at(d))["findings"] if x.id.startswith("unposted")], state, at(d))
            got.append(len(calls))
            LAST.append([x.what for x in calls])
            for n in [n for n in os.listdir(os.path.join(w.root, "results/raw")) if n not in w.main]:       # whoever read it lets it out the same day
                w.main[n] = 1
        ok(got == want, f"the same rule night after night on {len(phones)} phone{'s' * (len(phones) > 1)}, let out each day: {'one thing, and one call more' if len(phones) > 1 else 'a call for each row'} {got}")


def mail_mornings(nr, mornings, *, start=None, silent=(), fail=(), runs=None):
    """Run the morning check and read its letter for each of the supplied days."""
    import heartbeat

    w = Week(nr)
    if start:
        for name, value in start.items():
            w.write(f"logs/dashboard-job/morning/{name}.json", json.dumps(value))
    got = {}
    for d, things in mornings.items():
        w.given = {"watch_runs": runs[d]} if runs is not None and d in runs else {}
        findings = [nr.Finding(i, True, i, "look", version) for i, version in things]
        facts = collections.defaultdict(list, first="", head=["the night"], findings=findings, silent=silent, left_out={})
        w.write("ops/local-paths.json", json.dumps({"morning_call": "exit 1" if d in fail else "cat > /dev/null"}))
        with mock.patch.object(nr, "build", return_value=facts), mock.patch.object(heartbeat, "ROOT", w.root):
            rc, words = w.main_run(at(d))
            if rc != int(d in fail):
                ok(False, f"the sheet of day {d} ({words.strip()})")
            got[d] = heartbeat.on_disk()[heartbeat.CALL]
    return got


def weekly_mail_cases(nr):
    days = range(1, 32)

    def month(name, findings, want):
        mornings = {d: [(i, i) for i in findings(d)] for d in days}
        got = [d for d, letter in mail_mornings(nr, mornings).items() if letter == "W"]
        ok(got == want, f"{name} gives W on {', '.join(map(str, got)) or 'no days'}")

    month("nothing broken", lambda d: [], [])
    for start in range(5, 10):
        month(f"one thing since day {start}", lambda d: ["phone:x"] if d >= start else [], list(range(start + 3, 32, 7)))
    for start in (5, 6):
        month(f"five things, one more each day from day {start}", lambda d: [f"phone:{x}" for x in range(start, min(start + 5, d + 1))],
              list(range(start + 3, 32, 7)))
    month("another thing every day", lambda d: [f"phone:{d}"] if 5 <= d <= 30 else [], [8, 15, 22, 29])
    month("one thing every second day", lambda d: ["phone:x"] if d >= 5 and d % 2 else [], [9, 17, 25])
    month("another thing every second day", lambda d: [f"phone:{d}"] if d >= 5 and d % 2 else [], [11, 19, 27])
    month("one thing, then another", lambda d: ["phone:x" if d < 10 else "phone:y"] if d >= 5 else [], [8, 15, 22, 29])
    month("one thing that stays and one that comes twice", lambda d: (["phone:x"] if d >= 5 else []) + (["phone:y"] if d in (12, 20) else []), [8, 15, 22, 29])
    month("three things at once", lambda d: [i for i, there in (("phone:p", d >= 5), ("phone:q", d >= 6), ("phone:r", 14 <= d <= 16)) if there],
          [8, 15, 22, 29])
    month("another thing on two days of three", lambda d: [f"phone:{d}"] if 5 <= d <= 30 and d % 3 != 1 else [], [9, 17, 24])
    month("another thing on five days, then none", lambda d: [f"phone:{d}"] if d in (5, 6, 7, 9, 10) else [], [9])
    month("another thing on every second day or so", lambda d: [f"phone:{d}"] if d in (3, 4, 6, 9, 10, 13, 15, 16, 18, 21, 22, 24, 27, 28, 30, 31) else [],
          [9, 16, 24, 31])
    month("a road step that waits for a person", lambda d: ["person:versions:build"] if d >= 5 else [], [8, 15, 22, 29])
    month("a plan that has no room", lambda d: ["plan:phone"] if d >= 5 else [], [])
    for kind in ("request", "release"):
        month(f"{kind} by itself", lambda d: [f"{kind}:x"] if d >= 5 else [], [8])


def weekly_mail_state_cases(nr):
    def weeks(mornings, **more):
        return [d for d, letter in mail_mornings(nr, mornings, **more).items() if letter == "W"]

    rolling = {d: [(f"phone:{d}", "stopped")] for d in (1, 2, 3, 9, 10, 11, 12)}
    ok(weeks(rolling) == [12], "a day without a sheet gives no call")
    ok(weeks({d: [(f"phone:{d}", "stopped"), (f"part:{d}", "stopped")] for d in (1, 2, 3, 4)},
             silent=("phone:1", "part:1")) == [], "two findings on one day count once, and a silent day counts for nothing")
    letters = mail_mornings(nr, {d: [(f"phone:{d}", "stopped")] for d in range(1, 6)}, fail=(4,))
    ok(letters == {1: "Y", 2: "Y", 3: "Y", 4: "N", 5: "W"}, "a call that reached nobody takes precedence over a week of calls")

    mornings = {d: ([("phone:x", "stopped")] if d <= 4 else []) + ([("request:x", "waits")] if 3 <= d <= 12 or d >= 19 else [])
                for d in range(1, 24)}
    ok(weeks(mornings) == [4, 11], "a request waits its turn, and the same request can come back without another mail")
    releases = {d: [("release:new", "a 1" if d < 8 else "a 1; b 1" if d < 16 else "b 1; a 2")] for d in range(1, 26)}
    ok(weeks(releases) == [4, 11, 19], "new versions have their own days even when they share a line")

    old = {"last": {"at": at(5).isoformat(), "sent": None, "standing": False},
           "since": {"phone:x": {"since": f"{at(2):%F}", "seen": f"{at(5):%F}", "said": f"{at(5):%F}", "causes": ["stopped"]}}}
    still = {d: [("phone:x", "stopped")] for d in range(6, 14)}
    ok(weeks(still, start=old) == [12], "the day in old notes still puts off the next mail")
    del old["since"]["phone:x"]["said"]
    old["last"]["standing"] = True
    ok(weeks(still, start=old) == [12], "the last whole sheet can keep the day of the mail by itself")
    old["last"]["standing"] = False
    old["since"]["phone:x"]["since"] = f"{at(3):%F}"
    ok(weeks(still, start=old) == [6, 13], "the first day in the old notes still counts")


def unread_weekly_mail_cases(nr):
    def run(t, **more):
        return {"run_started_at": t.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z"), **more}

    mornings = {d: [("phone:x", "stopped")] if d not in (5, 6) else [] for d in range(1, 14)}

    def weeks(runs, **more):
        return [d for d, letter in mail_mornings(nr, mornings, runs=runs, **more).items() if letter == "W"]

    ok(weeks({5: []}) == [4, 5, 11], "an unread W repeats even with no finding that morning")
    ok(weeks({5: [], 6: []}) == [4, 5, 6, 11], "a second unread W repeats without moving the week")
    late = run(at(4, "23:45"), created_at=run(at(4, "06:30"))["run_started_at"])
    ok(weeks({5: [late]}) == [4, 11], "a reading that began late counts by its start")
    ok(weeks({5: [run(at(4, "08:29")), run(at(5, "08:30")), run(at(4, "22:00"), status="queued")]}) == [4, 5, 11],
       "a run outside the interval or still queued has not read the letter")
    ok(weeks({5: None, 6: None, 7: None, 8: None, 9: []}) == [4, 5, 6, 9, 11],
       "an unreadable list allows two repeats and a readable list can show that a letter still waits")
    ok(weeks({5: None, 6: [], 7: None, 8: None, 9: None}) == [4, 5, 6, 7, 8, 11],
       "a readable list starts the count of unreadable lists over")

    mornings[5] = [("part:y", "stopped")]
    letters = mail_mornings(nr, mornings, runs={5: [], 6: []}, fail=(5,))
    ok(letters[5] == "N" and letters[6] == "W", "an unsent call comes first and the unread letter can still repeat")
    ok(weeks({5: None, 6: None, 7: None, 8: None}, fail=(5,)) == [4, 6, 7, 11],
       "a morning whose call reached nobody uses neither repeat for an unreadable list")

    after, before = (at(d).astimezone() for d in (4, 5))
    with mock.patch.object(nr.Probes, "run", return_value=json.dumps({"workflow_runs": [late]})) as read:
        ok(nr.Probes().watched(after, before) is True and read.call_args == mock.call(["gh", "api", nr.WATCH_RUNS])
           and nr.WATCH_RUNS.startswith("repos/{owner}/{repo}/actions/workflows/still-measuring.yml/runs?"), "gh is asked for the runs of this checkout's repository")
    for said, words in ((None, "no answer"), ("<html>", "an answer that is no list"), ('{"workflow_runs": 3}', "a number for the list"),
                        ('{"workflow_runs": [{}]}', "a list without a start time")):
        with mock.patch.object(nr.Probes, "run", return_value=said):
            ok(nr.Probes().watched(after, before) is None, f"{words} leaves the reading unknown")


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
        rows = nr.known_now()["rows"]
        ok(rows and not [r for r in rows if r["campaign"].endswith(n)], "and its runs do not stand for the week's")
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

    w, n = week()
    w.main_run(at(1))
    w.write("ops/local-paths.json", json.dumps({"mornin_call": "x", "phones_lent": "p1"}))
    rc, out = w.main_run(at(1, "09:00"))
    ok(rc == 0 and told(w).count("a person is needed (1)") == 1 and 'it lost "morning_call"' in told(w), f"the key of the call was typed wrong: the person is called the old way ({rc}, {out[-200:]})")
    w.main_run(at(2, "09:00"))
    ok(json.load(open(w.saved("local-paths.json"))).get("morning_call"), "and the copy still has it the day after")
    keys(w, morning_call="")
    before = told(w)
    w.main_run(at(3))
    ok(told(w) == before and not [x for x in w.facts(at(3))["findings"] if x.id.startswith("input")], "an empty one is meant: nobody is called")
    for bad in (3, "/nowhere"):
        w, n = week(checkouts=bad)
        c = w.calls(at(1))
        ok(list(c) == ['input:"checkouts" in ops/local-paths.json'], f"checkouts holds {bad!r}: named, and the sheet is made ({list(c)})")

    # the records gone, or empty
    for text in (None, ""):
        w = Week(nr, files=7)
        keys(w)
        for d in range(5):
            w.night(d, f"r{d + 1}")
        plain = w.save

        def bare():
            given, f = plain(), os.path.join(w.root, nr.RECORDS)
            os.remove(f) if text is None else open(f, "w").close()
            return given
        w.save = bare
        c = w.calls(at(4))
        ok(list(c) == [f"input:{nr.RECORDS}"], f"the records are {'gone' if text is None else 'empty'}: named, and no phone is behind for it ({list(c)})")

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
    ok(c == ["input:results/summary/device-runs.csv"] and any("this week will end without" in x for x in f["stopped"]), f"the records cannot be read: named, and nobody is called for runs that seem to be missing ({c})")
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


def pair_cases(nr):
    # two versions side by side: what waits is a line, what a person can type is a finding with the command
    pair = {"id": "x1", "device": "p1", "display": "Phone A", "platform": "android", "model": "Model A", "backend": "CPU", "task": "short-chat", "engine": "v0.21.0",
            "created": "2026-03-02 01:00:00", "status": "pending", "cells_file": "matrices/a.cells", "line": 3, "row": "android litert-lm m/a short-chat backend=cpu file=a.litertlm",
            "pair": {"older": "v0.19.0", "row": "android litert-lm m/a short-chat backend=cpu file=a.litertlm engine-build=v0.19.0 beside=v0.19.0"},
            "metrics": [{"metric": "prefill_tps", "value": 500.0, "prev_value": 700.0}, {"metric": "mem_peak_mb", "value": 614.0, "prev_value": 570.0}]}

    def beside(here=True, **more):
        w = Week(nr, files=7)
        w.night(0)
        w.write("logs/dashboard-job/retakes.json", json.dumps({"retakes": [dict(pair, **more)]}))
        with mock.patch.object(nr.job.regression_watch, "missing_build", lambda root, e: "" if here else "v0.19.0"):
            facts = w.facts(at(0))
        return [x for x in facts["findings"] if x.id.startswith("pair:")], [x for x in facts["next"] if "Model A" in x]
    f, line = beside()
    ok(not f and line == ["Model A on the Phone A, CPU (short chat 20/128): LiteRT-LM v0.19.0 and v0.21.0 run side by side on one model file in its next session; "
                          "prompt speed fell by 29 % and memory rose by 8 % between them, and the model file was another one"], f"a pair that waits: a line, nobody has to do anything ({line})")
    f, line = beside(False)
    ok(not f and line[0].endswith("The build v0.19.0 is not on this computer; the evening step fetches it"), "its older build is missing since tonight: a line, the evening step gets it")
    f, line = beside(False, created="2026-02-28 01:00:00")
    ok(not line and f[0].person and f[0].what.endswith("the evening step fetches it, and did not") and "mkdir -p " in f[0].step and "litert-lm-v0.19.0-android-arm64.tar.gz" in f[0].step,
       f"it is missing after an evening: a person, with the command that gets it ({[x.step for x in f]})")
    worse = {"status": "done", "judged_at": "2026-03-02 03:00:00", "judged": [{"metric": "prefill_tps", "said": {"word": "slower", "words": "slower than with v0.19.0", "worse": True, "beside": True}}]}
    f, line = beside(**worse)
    ok(not line and f[0].person and f[0].what.endswith("LiteRT-LM v0.21.0 beside v0.19.0 on one model file: prompt speed slower than with v0.19.0")
       and f[0].step.endswith("./bench bisect matrices/a.cells:3 --good v0.19.0 --bad v0.21.0 --metric prefill --route adb:p1") and "--dry-run" in f[0].then,
       f"side by side it is slower: a person, with the command that looks for the change ({[x.step for x in f]})")
    same = [{"metric": "prefill_tps", "said": {"word": "no change", "words": "no change", "worse": False, "beside": True}}]
    f, line = beside(**dict(worse, judged=same))
    ok(not f and line == ["Model A on the Phone A, CPU (short chat 20/128): LiteRT-LM v0.21.0 beside v0.19.0 on one model file: prompt speed no change; "
                          "the 29 % fall in prompt speed between the two model files does not come from the version"], f"no change: whoever heard of the fall hears its end ({line})")
    ok(beside(**dict(worse, judged=same, judged_at="2026-02-27 03:00:00")) == beside(**dict(worse, judged_at="2026-02-20 03:00:00")) == ([], []), "no change told for two days, or worse told for a week: nothing")
    more = [{"metric": "mem_peak_mb", "said": {"word": "more memory", "words": "more memory than with v0.19.0", "worse": True, "beside": True}}]
    f, line = beside(**dict(worse, judged=worse["judged"] + more))
    ok(f[0].what.endswith("prompt speed slower than with v0.19.0, needs more memory than with v0.19.0"), f"memory in words that can be read ({f[0].what[-90:]})")


def silent_cases(nr):
    """What goes on with less than was asked for, ends well and says so in a note or a log alone."""
    error = "red: error (regression_watch.py exit 2: regression_watch: no backend entry for mac litert-lm-npu (x))"

    def week(*notes, **more):
        """A week whose nights were posted with these notes, one each."""
        w = Week(nr, files=7)
        for d, note in enumerate(notes):
            w.night(d, f"r{d + 1}", posted=False)
            w.post(at(d, "05:31"), [f"2026-03-0{d + 2}-dashboard-v1-p1-r{d + 1}-android"], note=note, **more)
        return w
    # the check for drops ends with an error: the results go out, the post's note alone says it
    c = week(error).calls(at(0))
    ok(starts(c, "drops") and "has not worked since the post of 03-02 05:31 (1 post): regression_watch.py exit 2: regression_watch: no backend entry for mac litert-lm-npu (x). The results" in c["drops"].what
       and c["drops"].step.endswith("python3 scripts/regression_watch.py --respond 2026-03-02-dashboard-v1-p1-r1-android --dry-run"), "the check for drops ends with an error: a person, with its words and the command that shows it")
    w = week(error, "anchor; " + error + "; page: x", error)
    c = w.calls(at(2))
    ok(starts(c, "drops") and "since the post of 03-02 05:31 (3 posts)" in c["drops"].what and nr.to_call(list(c.values()), nr.to_call(list(week(error).calls(at(0)).values()), {}, at(0))[1], at(2))[0] == [],
       "for three nights: the same finding, since the first, and no second call")
    ok(not week(error, "red: no drop eligible for a retake in these runs; earlier posts, red: x").calls(at(1)), "it works again: gone")
    ok(starts(week(error, "red: no drop; earlier posts, " + error).calls(at(1)), "drops"), "it worked for its own night and not for those before: a person")
    ok(not week("red: skipped (no scripts/regression_watch.py in the commit's tree)", "red: page and bench agree (0 red points)").calls(at(1)), "nothing to check with, or all is well: nobody")
    c = week("scrub 1 files; error: OSError: disk full", bench_commit="abc1234").calls(at(0))
    ok(starts(c, "drops") and "(1 post): error: OSError: disk full. The results are out" in c["drops"].what, f"a post that broke off between its commit and the check: the same ({c['drops'].what if 'drops' in c else c})")
    ok("drops" not in week("scrub 1 files; error: OSError: disk full").calls(at(0)), "one that sent nothing out: not this finding")
    w = week(error)
    w.row("p1", at(0, "05:40"), at(0, "05:41"), "NOTHING", "no drop in speed was looked for in these results (x): y; the next post whose check works looks into them too")
    said = " ".join(w.facts(at(0))["stopped"]) if hasattr(w, "facts") else " ".join(w.build(at(0))["stopped"])
    ok(starts(w.calls(at(0)), "drops") and "no drop in speed was looked for" not in said, f"the job's own line about it is not a second one ({said[:300]})")
    held = week(error, page="build 0 1s; x 0 1s", publish="not published (regression comparison did not establish a match)")
    held.given = {"page_at": at(-3).timestamp()}
    ok(starts(held.calls(at(0)), "drops"), "the page is held for the same cause: one finding")
    # its own state cannot be read
    w = week("red: error (regression_watch.py exit 2: regression_watch: state file unreadable: /x/retakes.json: Expecting value)")
    w.write("logs/dashboard-job/retakes.json", '{"retakes": [')
    c = w.calls(at(0))
    ok(starts(c, "drops") and "logs/dashboard-job/retakes.json cannot be read" in c["drops"].what and c["drops"].step.endswith("python3 -m json.tool logs/dashboard-job/retakes.json")
       and f"mv logs/dashboard-job/retakes.json logs/dashboard-job/retakes.json.broken" in c["drops"].then, "its own list is damaged: one finding, which names the file and the way out")
    w = week("red: no drop")
    w.write("logs/dashboard-job/retakes.json", "null")
    ok(list(w.calls(at(0))) == ["input:logs/dashboard-job/retakes.json"], "damaged since the last post: named as any other file")
    # second runs that never brought a number
    entry = {"id": "x1", "device": "p1", "model": "Model A", "backend": "CPU", "task": "short-chat", "created": "2026-02-25 05:00", "retake_cells": "logs/dashboard-job/retake-p1.cells"}

    def second(now=at(0), **more):
        w = week("red: no drop")
        w.write("logs/dashboard-job/retakes.json", json.dumps({"retakes": [dict(entry, **more), dict(entry, id="x2", status="done", ended="2026-03-01 05:00")]}))
        w.write("logs/dashboard-job/retake-p1.cells", "x\n")
        return w.facts(now)
    given_up = {"status": "abandoned", "ended": "2026-03-02 04:00", "attempts": [{"reason": "x"}, {"reason": "anchor collapse 0.41 of 104"}]}
    f = [x for x in second(**given_up)["findings"] if x.id.startswith("second")]
    ok(len(f) == 1 and f[0].person and "p1: the second run for a drop in speed was given up after 2 sittings (Model A CPU short-chat): anchor collapse" in f[0].what
       and f[0].step.endswith("./bench dashboard-job p1 --cells logs/dashboard-job/retake-p1.cells --suffix again"), "given up after two sittings: a person, with the command that measures it")
    f = [x for x in second(status="expired", ended="2026-03-02 04:00")["findings"] if x.id.startswith("second")]
    ok(len(f) == 1 and not f[0].person and "no turn in seven days" in f[0].what, "no turn in seven days: a line, the week measures it again")
    ok(not [x for x in second(status="pending")["findings"] + second(status="superseded", ended="2026-03-02 04:00")["findings"] if x.id.startswith("second")], "one that waits, or whose row was changed: nothing")
    w = week("red: no drop")
    w.log("p1", at(0, "02:01"), "WARN retake state unusable, no retake this sitting: 'cells_file'")
    c = w.calls(at(0))
    ok(starts(c, "second") and "could not be prepared: 'cells_file'" in c["second:p1"].what and c["second:p1"].step == nr.look("logs/dashboard-job/2026-03-02-p1.log"), "a second run that cannot be prepared: a person, with the log")
    # rows no part holds
    w = week("red: no drop")
    w.log("p1", at(0, "02:01"), "WARN the parts and matrices/whole.cells differ, the weekly job misses what no part holds: 2 rows of the set are in no part: a; b")
    c = w.calls(at(0))
    ok(starts(c, "parts") and "p1: rows of matrices/whole.cells stand in none of its parts, so no night measures them: 2 rows" in c["parts:p1"].what, "rows that stand in no part: a person")
    ok(not w.calls(at(1, "05:00")) or not [i for i in w.calls(at(2)) if i.startswith("parts")], "and not when the next nights say no more of it")
    # a flag nobody has explained
    words = "ok; run flag 'engine-melted' is not in TABLE of scripts/run_flags.py, so no number counts its run: say there whether it ends the run (x.json)"
    w = Week(nr, files=3)
    w.night(0, "r1", words=words)
    c = w.calls(at(0))
    ok(starts(c, "flag") and "a run with the flag engine-melted (p1)" in c["flag:engine-melted"].what and c["flag:engine-melted"].step == nr.look("scripts/run_flags.py"), "a run flag nobody has explained: a person, once")
    with mock.patch.object(nr.job.run_flags, "lookup", lambda flag: ("tells", "x")):
        ok(not w.calls(at(0)), "it stands in the table by now: gone")
    w = Week(nr, files=3)
    n = w.night(0, "r1", words=words, posted=False, main=False)
    w.post(at(0, "05:31"), [n], check="s=HOLD", push="", note="post check (rules: unknown-flag): x")
    ok(starts(w.calls(at(0)), "unposted"), "the session is held for it: named with the session, not twice")
    # a check of the page that is left out by its own list
    w = week("red: no drop", page="page host: build 0 1s; render_check 0 80s; skipped check_docs (needs a file of its own)", page_commit="abc")
    f = w.facts(at(0))
    ok("the page went out without a check: check_docs (needs a file of its own)" in f["pages"] and not [x for x in f["findings"] if x.person], "a page that went out without one of its checks: a line")
    ok(not [x for x in week("red: no drop", page="skipped: no page repo (switch page_repo)").facts(at(0))["pages"] if "without a check" in x], "no page was built: no such line")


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


def one_cause_cases(nr):
    """The same cause night after night: one call, then the sheet alone, for seven days."""
    def held(w, d, tag, rules, key="p1", row="android litert-lm m/x short-chat"):
        name = w.night(d, tag, key=key, main=False, posted=False)
        w.write(f"results/raw/{name}/REVIEW.md", "| severity | rule | detail | what a person does |\n" + "".join(f"| HOLD | `{r}` | {row} on P1: 3 of 4 | look |\n" for r in rules.split(", ")))
        w.post(at(d, "05:31"), [name], check=f"{name}=HOLD", push="not pushed: held", note=f"held (rules: {rules})" if rules else "held")

    def cut(w, d, tag):
        w.night(d, tag, verdict="TIMEOUT", words="timeout")
        w.session("p1", tag, at(d, "02:12"), at(d, "05:29"), main=False, runner_exit=124, cells_with_records=1, cells_expected=2)

    def through(what, nights, **more):
        """What is called for on each morning, and the mornings on which something counts as taken up by nobody."""
        w, state, notes, out, stood = Week(nr, files=9, **more), {}, {}, [], []
        for d, night in enumerate(nights):
            if night:
                what(w, d, *night)
            f = w.facts(at(d))
            mine = [x for x in f["findings"] if x.person and x.id.startswith(("unposted", "repeat"))]
            calls, state = nr.to_call(mine, state, at(d))
            said, notes = nr.standing(mine, notes, at(d))
            out.append(len(calls))
            stood += [d] if said else []
            LAST.append(out)
        return out, stood, w.facts(at(len(nights) - 1))
    out, stood, f = through(held, [("r1", "failures"), ("r2", "failures"), ("r3", "failures"), ("r4", "failures")])
    ok(out == [1, 0, 0, 0], "the same row held for the same rule on four nights: one call")
    out, _, _ = through(lambda w, d, tag, rules: held(w, d, tag, rules, row=f"android litert-lm m/{tag} short-chat"), [("r1", "failures"), ("r2", "failures"), ("r3", "failures")])
    ok(out == [1, 1, 1], "the same rule for another row each night: nothing says that they belong together, a call each")
    ok(any("4 captured sessions" in x.what and "p1-r4-" in x.what for x in f["findings"]), "... and the sheet names all four")
    ok(stood == [3], "... and the first of them, not taken up for three days, is said once")
    out, stood, f = through(held, [(f"r{n}", "failures") for n in range(1, 9)])
    ok(out == [1, 0, 0, 0, 0, 0, 0, 1] and stood == [3], f"eight nights: a second call after seven days, and not one for each that waits: {out} {stood}")
    ok(through(held, [("r1", "failures"), ("r2", "failures, prefill-drop"), ("r3", "prefill-drop"), ("r4", "engine-stamp")])[0] == [1, 1, 0, 1], "another rule: a call of its own, each once")
    ok(through(held, [("r1", ""), ("r2", ""), ("r3", "")])[0] == [1, 1, 1], "held, and no rule is named: nobody knows whether it is the same: a call each time")
    ok(through(held, [("r1", "failures"), None, None, ("r2", "failures")])[0] == [1, 0, 0, 0], "gone and back within the week: the sheet says it")
    out, _, f = through(cut, [("r1",), ("r2",)])
    ok(out == [1, 0] and sum(x.id.startswith("unposted") for x in f["findings"]) == 2, "two runs of a phone cut in the same way: one call, and each has its command in the sheet")
    out, _, f = through(cut, [("r1",), ("r2",), ("r3",), ("r4",), ("r5",)])
    ok(out == [1, 0, 1, 0, 0] and any(x.id == "repeat:timeout" for x in f["findings"]), "the third time the same end of a sitting is the call, and the runs it cuts from then on are lines")
    # a cut run whose list ran again since
    for again, words in ((cut, "cut again"), (held, "held by a rule")):
        w = Week(nr, files=9)
        cut(w, 0, "r1")
        again(w, 7, "r1", *(["failures"] if again is held else []))
        c = [x.what for i, x in w.calls(at(7)).items() if i.startswith("unposted")]
        LAST.append(c)
        ok(len(c) == 1 and "2026-03-02" not in c[0] and any("p1-r1-android" in x and "the same list ran again on 03-09" in x for x in w.facts(at(7))["stopped"]),
           f"a week later the same list is {words}: a call for the new run alone, and a line for the old one")
    w = Week(nr, files=9)
    cut(w, 0, "r1")
    ok(not [i for i in w.calls(at(7)) if i.startswith("unposted")], "a week later and not measured yet: the new week takes it up")
    # through the program itself: what it stores is what it reads the next day
    w, got = Week(nr, files=9), []
    w.write("ops/local-paths.json", json.dumps({"morning_call": "cat > /dev/null"}))
    for d in range(4):
        held(w, d, f"r{d + 1}", "failures")
        w.main_run(at(d))
        last = json.load(open(w.saved("last.json")))
        got.append((last["called"], last["standing"]))
    LAST.append(got)
    ok(got == [(1, False), (0, False), (0, False), (0, True)], "the same four nights through the program: one call, and on the fourth morning taken up by nobody")
    w.main_run(at(4))
    ok(not json.load(open(w.saved("last.json")))["standing"], "... and on the fifth not said again for the second session")
    # another phone
    x = lambda *keys: nr.Finding("unposted:held by the session check: failures", True, "x", "no command: look at /x", "; ".join(keys), causes=tuple(f"{k}: failures" for k in keys))       # noqa: E731
    _, state = nr.to_call([x("p1")], {}, at(0))
    ok(nr.to_call([x("p1", "p2")], state, at(1))[0], "the same rule on another phone: a call")
    # the same failure three times, a few good nights, and once more
    fail = nr.Finding("repeat:timeout", True, "x", "no command: look at /x", "timeout", causes=("timeout",))
    _, state = nr.to_call([fail], {}, at(0))
    for d in range(1, 5):
        _, state = nr.to_call([], state, at(d))
    ok(not nr.to_call([fail], state, at(5))[0] and nr.to_call([fail], state, at(7))[0], "a failure that repeats, gone for four days and back: no second call within seven days")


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


def names_written(path, writer=None):
    """The fields of SESSION.json in the calls to write_session or the function that builds the record."""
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
    if writer:
        take(made[writer])
        return out
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "write_session":
            take(call.args[1])
            for x in ast.walk(call.args[1]):
                if isinstance(x, ast.Dict):
                    for part in (v for k, v in zip(x.keys, x.values) if k is None and isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in made):
                        take(made[part.func.id])
    return out


def record_names(nr, some):
    """The names the sheet read from the sessions' records in the cases of this run, against those the job and its post write: a name they have given up reads as nothing."""
    written = names_written(os.path.join(REPO, "scripts", "dashboard_job.py")) | {n for n in [getattr(nr.held_rows, "NOT_HERE", None)] if n}       # the post adds one
    written |= names_written(os.path.join(REPO, "scripts", "windows_week.py"), "record")
    ok({"admitted", "cells_expected", "device_key", "not_run", "verdict", "failures", "flagged"} <= written, f"the names the job writes are found ({len(written)})")
    asked = {n: where for n, where in Record.ASKED.items() if n != "at"}        # the sheet's own: when it ended
    ok(asked or some, f"the cases asked the records for {len(asked)} names")
    gone = {n: where for n, where in asked.items() if n not in written}
    ok(not gone, f"every name the sheet reads from a session's record is one the job or its post writes: {gone or 'all of ' + ', '.join(sorted(asked))}")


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
    f = w.facts(at(4))
    ok(not [x.id for x in f["findings"] if x.person and x.id.startswith("behind")] and any("p1: this week will end without r7" in x for x in f["stopped"]), "seven runs, two nights left for three, and no reason on record: a line while nights are left")
    w.night(5, "r5")
    w.night(6, "r6")
    c = w.calls(at(6))
    ok(any(i.startswith("behind") for i in c) and "p1 r7" in next(x.what for i, x in c.items() if i.startswith("behind")), "... and no night is left: the week is behind, a person")
    w = friday(7, lists(5, 6, 7))
    f = w.facts(at(4))
    ok(not [x.id for x in f["findings"] if x.person] and "no room this week: r7" in w.verdict(at(4))[1], "the same with lists that are new this week: no night lost them, nobody is called, the table names them")
    w = friday(7, lists(5, 6))
    f = w.facts(at(4))
    ok(not [x.id for x in f["findings"] if x.person] and "p1: this week will end without r7: its week got new lists; the next week's nights measure them again" in f["stopped"], "an old run that the new ones left no room for: a line, nobody is called")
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
    ok("no complete run on record; it says nothing" in w.calls(at(1))["silent:program A"].what, "it never ran to its end")
    errors = w.write("program.err", "Traceback (most recent call last):\n  File x\nNameError: name 'a' is not defined\n\n")
    listed = json.load(open(os.path.join(w.root, "ops/local-paths.json")))
    listed["morning_logs"][0]["errors"] = errors
    w.write("ops/local-paths.json", json.dumps(listed))
    ok("it says: NameError: name 'a' is not defined" in w.calls(at(1))["silent:program A"].what, "it crashes: the last line of its errors")
    program([(at(1, "04:00"), "07 entered x-1 x")], at(1, "05:00"))
    for hour, said in (("04:00", "it says nothing"), ("06:00", "it says: NameError")):
        os.utime(errors, (at(1, hour).timestamp(),) * 2)
        ok(said in w.calls(at(1))["silent:program A"].what, f"errors of {hour}, its last complete run at 05:00: {said}")
    program([(at(1, "07:00"), "-- stopped the hub does not answer")], at(1, "05:00"))
    ok("it says: stopped the hub does not answer" in w.calls(at(1))["silent:program A"].what, "the reason in its log goes before its errors")
    program([], at(2, "08:10"))
    w.night(2, "r1")
    ok(list(w.calls(at(2))) == ["silent:road"], "a program that writes ledger lines: judged by its last one")
    held = w.write("held.log", f"{stamp(at(2, '05:00'))} v9.9.9 waits: publishing needs a person: new components: second\n")
    before = os.environ["BENCH_NOTICES_LOG"]
    os.environ["BENCH_NOTICES_LOG"] = held
    try:
        f = w.facts(at(2))
        ok(any("release notices: 05:00 v9.9.9 waits: publishing needs a person: new components: second" in x for x in f["ran"])
           and not any("release notices: last complete run" in x for x in f["ran"]), "a held publication is one line of the sheet")
        ok("log:release notices:v9.9.9:waits" in w.calls(at(2)), "and it waits for a person")
    finally:
        os.environ["BENCH_NOTICES_LOG"] = before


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
        ok(nr.Probes().run(["sleep", "100"]) is None and time.monotonic() - t < 50, "a question without an answer ends by itself")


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
    asked, ways = [], [[1, 1, -1, -1] * 3] * 2
    nights = lambda rows: {("P1", "reply 1"): dict.fromkeys(("prefill", "decode"), [(at(day, "03:00").astimezone() + datetime.timedelta(minutes=i), way)      # noqa: E731
                                                                                     for day, some in enumerate(ways, -1) for i, way in enumerate(some)])}
    with mock.patch.multiple(nr.count_moves, phone_rows=lambda root, since: asked.append((root, since)) or [], directions=nights, folders=lambda rows: {}):
        line = "the directions of pairs of launches decide"
        ok(dict(w.facts(at(0))["counts"])[line] == "P1 (reply 1): yes, 45 % of the prompts, 45 % of the replies the same way in 2 nights" and asked == [(w.root, "2026-01-31")],
           "whether the directions of pairs decide on a phone is counted from the records of the last thirty days")
        ways[1] = [1, -1] * 20
        told = [sum(f"since the night of {at(0):%m-%d} launches of one version point one way together" in str(x) for x in w.facts(at(day))["stopped"]) for day in (0, 1)]
        ok(told == [1, 0], f"a phone that loses it is named on that morning, and not on the next: {told}")
    with mock.patch.object(nr.count_moves, "phone_rows", side_effect=KeyError("runtime")):
        ok(dict(w.facts(at(0))["counts"])[line] == "not read (KeyError)", "records that cannot be read stop no sheet")
    with mock.patch.object(nr.count_moves, "phone_rows", side_effect=TypeError("runtime")):
        ok(dict(w.facts(at(0))["counts"])[line] == "not read (TypeError)", "nor does a line that is cut off")
    nr.changed.learn({})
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
    day = json.load(open(w.saved("last.json")))["at"][:10]
    today = w.saved(f"{day}.md")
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


def call_deadline_cases(nr):
    """A slow call is counted by its exit status before the deadline."""
    import night_report_guard as guard

    for seconds in (45, 59, 61):
        w = Week(nr)
        w.write("ops/local-paths.json", '{"morning_call": "cat"}')
        w.night(0, "r1")
        facts = w.build(at(0))
        finding = nr.Finding("letter", True, "a made-up finding", "", "letter")
        facts["findings"] = [finding]
        clock, limits = [0], []
        real = nr.subprocess.run

        def run(cmd, **kwargs):
            if cmd != ["/bin/sh", "-c", "cat"]:
                return real(cmd, **kwargs)
            timeout = kwargs["timeout"]
            limits.append(timeout)
            clock[0] += min(seconds, timeout)
            if seconds > timeout:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        def build(*_):
            clock[0] += 240        # the probes and the rest of the sheet have used this much
            return facts

        with mock.patch.object(nr.subprocess, "run", run), mock.patch.object(nr, "build", build), mock.patch.object(nr.time, "monotonic", lambda: clock[0]):
            rc, _ = w.main_run(at(0))
        sent = seconds <= 60
        last, state = (json.load(open(w.saved(name))) for name in ("last.json", "state.json"))
        ok((rc, last["sent"], finding.id in state) == (int(not sent), sent, sent), f"a {seconds}-second report call {'counts as told' if sent else 'leaves the finding untold'}")
        if seconds == 59:
            ok(last["seconds"] == 299 < nr.BUDGET_S, "240 seconds for the sheet and 59 for a call fit the report's budget")

        with mock.patch.multiple(guard, ROOT=w.root, MORNING=w.saved("")), mock.patch.object(guard.subprocess, "run", run), contextlib.redirect_stderr(io.StringIO()):
            guard.call("a made-up error", at(0))
        broken, state = (json.load(open(w.saved(name))) for name in ("broken.json", "state.json"))
        ok((broken["sent"], "self" in state) == (sent, sent), f"a {seconds}-second guard call {'counts as told' if sent else 'leaves the finding untold'}")
        ok(limits == [60, 60], "both commands get a 60-second deadline")


def sheet_cases(nr):
    """How the sheet reads: what a person has to do, then what the night measured, then the rest, folded."""
    call = lambda i, what="it broke", **more: nr.Finding(i, True, what, *more.get("step", ("cd /x && ./bench y", i, "then z")))       # noqa: E731
    parts = ["p1 r1: kept, all 13 rows, on main", "p2 a: kept, all 5 rows, on main", "p1 r2: kept, all 18 rows, on main",
             "p1 r3: kept, all 7 rows, not on main yet; next: a person, look at /x/results/raw/n/REVIEW.md",
             "p1 r4: cut at 03:56, the phone went away; 7 of 18 rows have a record; next: nothing, the firing of Fri 03-06 02:00 takes it up by itself",
             "p1 r5, r6: not begun, the time was over; next: nothing, the firings take them up by themselves: Fri 03-06 r5",
             "p1 r7: not admitted: x; 1 of 1 rows have a record; next: nothing, it was measured since",
             "p2 b: not made, held; next: no firing of this week has room for it any more: a person, in the daytime, `cd /x && ./bench dashboard-job p2`"]
    facts = {"findings": [call("b", "the second"), call("a", "the first, " + "long " * 60), nr.Finding("c", False, "only a line", "", "")], "head": "the night made 3 of the 8 runs planned for it",
             "parts": parts, "versions": [], "falls": [], "first": "Nights without a hand.", "should": ["firing x"], "ran": ["p1: r1: OK"], "pages": [], "stopped": ["p2: held"], "next": ["Fri: the firing"],
             "verdicts": [("p1", "to come", "Fri r4"), ("p2", "behind", "b | c"), ("p3", "by hand", "")], "counts": [("k", "v")]}
    told = {"a": {"at": "2026-03-01T08:30"}}
    text = nr.render(facts, [facts["findings"][0]], told, at(0))
    top, _, rest = text.partition("<details>")
    ok(top.startswith("# Mon 03-02 08:30: a person is needed (1 new, 1 told before still stands)\n\n1. the second.\n   **Type:** `cd /x && ./bench y`\n   Then: then z\n"), "first what a person has to do, with its command")
    ok("- told 03-01: the first, long" in top and max(map(len, top.split("long ")[-1:])) < 1500 and "…\n" in top and "`cd /x && ./bench y`" in rest and "the first, " + "long " * 60 in rest,
       "one told before: a short line with its day, and the whole of it below")
    order = [top.index(x) for x in ("1. the second", "- told 03-01", "## What the night measured", "The night made 3 of the 8", "The week: behind p2; to come p1.", "Nights without a hand.")]
    ok(order == sorted(order), "then what the night measured, and how the week stands")
    ok("- whole, on main: p1 r1, r2; p2 a (3 parts, 36 rows)\n" in top and "- whole, not on main yet; next: a person, see above: p1 r3\n" in top, "the whole parts of one state: one line")
    ok("- not whole, and taken up again by itself: p1 r4 (cut at 03:56, the phone went away; 7 of 18 rows have a record); p1 r5, r6 (not begun, the time was over)\n" in top
       and "- not whole, and measured since: p1 r7\n" in top, "those that go on by themselves: one line")
    ok("- p2 b: not made, held; next: no firing of this week has room for it any more: a person, in the daytime, see above\n" in top, "one that waits for a person: a line of its own")
    ok(all(f"- {x}\n" in rest for x in parts), "each part stands below as it was")
    heads = ["1. Should have run", "2. Ran", "3. Pages published", "4. What stopped", "5. Who moves next", "Counts"]
    ok([ln[3:] for ln in rest.splitlines() if ln.startswith("## ")] == heads and rest.endswith("</details>\n") and text.count("<details>") == 1 and "only a line" in rest and "only a line" not in top,
       "the rest is folded, in its order, and holds every line")
    ok("- **a person**: the one at the top\n" in rest and rest.count("the second") == 0, "what stands at the top is not said twice")
    text = nr.render(dict(facts, findings=[]), [], {}, at(0))
    ok(text.startswith("# Mon 03-02 08:30: nobody is needed\n\nThe night made 3 of the 8 runs planned for it.\n") and "REVIEW.md" in text.split("<details>")[0], "nobody is needed: the night at once")
    text = nr.render(facts, [], {**told, "b": told["a"]}, at(0))
    ok(text.startswith("# Mon 03-02 08:30: nothing new for a person, 2 told before still stand\n\nTold before, and still so (their commands stand below, under 5):\n\n- told 03-01: the second\n"), "nothing new: the ones told before")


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
    # rows no phone ever ran, of another engine and another task: a question that differs in anything the answer depends on is another one
    sitting = nr.hold_eta.Sitting.__new__(nr.hold_eta.Sitting)
    sitting.hist = {"launches": {f"{engine} org/M{n} {task}|1": [seconds] * 3 for engine, task, seconds in (("llama.cpp", "short-chat", 60.0), ("llama.cpp", "long", 400.0),
                                                                                                         ("litert-lm-gpu", "short-chat", 20.0)) for n in range(6)}}
    sitting._on_record = lambda k, *a: sitting.hist["launches"][k]
    asks = [(f"{engine} org/New {task}", 1) for engine, task in (("llama.cpp", "short-chat"), ("llama.cpp", "long"), ("litert-lm-gpu", "short-chat"))]
    said_of = lambda: [sitting._typical({}, k) for k in asks]     # noqa: E731
    ok(nr.one_state(said_of)() == said_of(), f"the length of a row that no phone ran is asked for each row on its own ({nr.one_state(said_of)()}, {said_of()})")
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
    # a phone on which nothing could start: the evening step's own line; a sitting after it takes it back
    none = f"evening step: {nr.job.NOTHING_TONIGHT}: side build not on the phone as android/engine-pins.json has it: llama.cpp/b1 (r3, r4); by hand: x"
    w.row("p1", at(3, "20:30"), at(3, "20:41"), "DEVICE", none, campaign="")
    c = w.calls(at(4))
    ok("nothing:p1" in c and "p1 measured nothing after the evening of" in c["nothing:p1"].what and "llama.cpp/b1 (r3, r4)" in c["nothing:p1"].what
       and c["nothing:p1"].step.endswith("./bench dashboard-job auto --only p1 --evening-send --dry-run"), "nothing could start: a person, with the cause and the command")
    ok(list(c).index("nothing:p1") < min([list(c).index(i) for i in c if i.split(":")[0] not in nr.URGENT[0] + nr.URGENT[1]] or [99]) and "nothing" in nr.URGENT[1],
       f"and it stands among the first ({list(c)})")
    w.row("p1", at(4, "02:00"), at(4, "02:00"), "DEVICE", "side build not on the phone for r3")
    ok("nothing:p1" in w.calls(at(4)), "a firing that could not start takes nothing back")
    w.row("p1", at(4, "05:30"), at(4, "07:30"), "ABORTED", "cut after 9 runs")
    ok("nothing:p1" not in w.calls(at(4)), "a sitting that began to measure and was cut is not a night of nothing")
    w.ledger.pop()
    w.night(4, "r3", only="p1")
    ok("nothing:p1" not in w.calls(at(4)), "a sitting ran after all: no finding")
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
    n = "2026-03-02-dashboard-v1-linux-cpu-free-053000000001-answers"
    lost = [f"{n} failed", f"could not read {n} (the machine did not answer)", "Qwen/Q4.gguf failed (BrokenFile)", f"{n} gone without a manifest",
            "2026-03-02/x__cpu.jsonl stayed on the host (wrong date or private name)", "could not start the count (no route)"]
    for verdict, words, told in (("NOTHING", "no release waits for a morning; brought home 3 counts; counting for up to 8 hours", []),
                                 ("NOTHING", f"no release waits for a morning; {n} gave way to a measurement; counting for up to 8 hours", []),
                                 ("OK", "ok: 31 of 31 rows; brought home one count", []),
                                 *(("NOTHING", f"no release waits for a morning; {x}; counting for up to 8 hours", [x]) for x in lost),
                                 ("OK", f"ok: 31 of 31 rows; {lost[1]}; brought home one count; {lost[4]}", [lost[1], lost[4]])):
        w.row("p1", at(1, "05:30"), at(1, "05:31"), verdict, words, campaign="")
        said = [x for x in w.facts(at(1))["stopped"] if "05:30" in x]
        ok(said == ([f"p1: the firing of 03-03 05:30, the counts of right answers: {'; '.join(told)}"] if told else []),
           f"the morning report names what went wrong with a count, and nothing else of such a line ({verdict}, {told}: {said})")
        w.ledger.pop()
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
    with mock.patch.object(nr, "release_road", mock.Mock(spec=["NAME", "news"], NAME="release-road", news=lambda top, since: news)):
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
    words = f"{nr.CLOUD_LOOK} at litert-lm v0.22.0 on a for litert-lm org/Tiny (x): the pinned version gave no speed there."
    for name, text in (("f0a1b2c-news-a.txt", f"another line\n{words}\n"), ("0001-news-a.txt", "a number is lower\n")):
        os.utime(w.write(f"cloud/res/log/{name}", text), (at(0, "02:00").timestamp(),) * 2)
    f = w.facts(at(0))
    ok([x.what for x in f["findings"] if x.id == "cloud:look:f0a1b2c"] == [f"the cloud week, run f0a1b2c: {words}"] and not w.calls(at(0))
       and words in nr.render(f, [], {}, at(0)), "a first look without its pinned half: one entry in the sheet, and no call")
    ok(not [x for x in w.facts(at(2))["findings"] if x.id.startswith("cloud:look")], "... on one morning")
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


def cloud_import_cases(nr):
    """The morning sheet reads the import's ledger and the weekly folders on main."""
    w = Week(nr, files=1)
    now = at(12)
    newest = "2026-03-12-cloud-lab-p1-android"
    w.main.update({newest: True, "2026-03-11-cloud-lab-p2-ios": True,
                   "2026-03-13-cloud-other-p1-android": True, "2026-03-13-cloud-release-p1-android": True,
                   "2026-03-15-cloud-lab-p1-android": True})
    w.write("results/raw/2026-03-13-cloud-lab-p1-android/SESSION.json", "{}")
    settings = w.write("weekly settings.json", '{"name":"lab"}')
    paths = "ops/local-paths.json"
    baseline = w.main_run(now, "--print-only")
    w.row("cloud-week", at(11), at(11), "HOLD", "cloud-week import: not taken: post held", campaign="")
    w.row("cloud-week", at(11, "10:00"), at(11, "10:00"), "DIED", "job ended without a word (exit 1): the import broke", campaign="")
    w.write(paths, '{"cloud_week_at":"09:20"}')
    ok(baseline[0] == 0 and w.main_run(now, "--print-only") == baseline,
       "without the settings key, even old import rows leave the sheet byte for byte the same")

    w.write(paths, json.dumps({"cloud_week_settings": settings}))
    last = at(12, "08:12")
    label = LABEL + ".cloud-week"

    def report():
        code, text = w.main_run(now, "--print-only")
        return text if code == 0 else f"report exit {code}\n{text}"

    def row(verdict, words, ended=last):
        w.ledger.clear()
        w.row("cloud-week", ended - datetime.timedelta(minutes=2), ended, verdict, words, campaign="")

    row("OK", "cloud-week import: nothing new")
    text = report()
    line = f"- cloud week import: last look {last:%F %H:%M} (OK); newest on main: {newest}"
    ok(text.count(line) == 1 and "the cloud week import ended" not in text, f"one quiet line after an OK look ({line})")
    for verdict, words in (("HOLD", "not taken: post held"), ("REFUSED", "not taken: archive incomplete"),
                           ("CONFIG", "cannot list the archives"), ("TIMEOUT", "checking archives")):
        row(verdict, f"cloud-week import: {words}")
        w.row("cloud-week", at(12, "08:19"), at(12, "08:19"), "BUSY", "another import is running", campaign="")
        text = report()
        call = f"the cloud week import ended {verdict}: cloud-week import: {words}"
        ok(call in text and f"({verdict})" in text
           and "./bench dashboard-job auto --take-weeks" in text and "another import is running" not in text,
           f"{verdict} calls a person even after a busy start ({call})")

    row("TIMEOUT", "checking archives")
    f = w.facts(now)
    calls, state = nr.to_call(f["findings"], {}, now)
    row("TIMEOUT", "checking another archive")
    later = now + H
    same, _ = nr.to_call(w.facts(later)["findings"], state, later)
    tomorrow = at(13, "07:00")
    again, _ = nr.to_call(w.facts(tomorrow)["findings"], state, tomorrow)
    ok([x.print for x in calls if x.id.startswith("cloud-import:")] == ["TIMEOUT"]
       and not [x for x in same if x.id.startswith("cloud-import:")]
       and [x.print for x in again if x.id.startswith("cloud-import:")] == ["TIMEOUT"],
       "one call for the same cause on the same day, and another the next morning")

    stale = "the cloud week import has not looked lately"
    row("OK", "nothing new", now - 30 * H)
    ok(stale not in report(), "a look exactly 30 hours ago is still recent")
    row("OK", "nothing new", now - 30 * H - datetime.timedelta(minutes=1))
    text = report()
    line = f"{stale} (last look 2026-03-13 02:29, more than 30 hours ago)"
    ok(line in text and "./bench dashboard-job auto --take-weeks" in text, f"a missed look calls a person ({line})")
    row("OK", "nothing new", now - 20 * D)
    ok("last look 2026-02-22 08:30 (OK)" in report(), "the last look is shown even outside the nights' lookback")
    w.ledger.clear()
    w.given["installed"] = {label: (now - H).timestamp()}
    ok("last look never" in report() and stale not in report(), "a newly installed timer has time for its first look")
    w.given["installed"][label] = (now - 31 * H).timestamp()
    ok(f"{stale} (no look is recorded)" in report(), "a timer older than 30 hours with no look calls a person")

    row("OK", "nothing new")
    w.main.clear()
    old = "2026-03-04-cloud-lab-p1-android"
    w.main[old] = True
    ok("no cloud week has reached main" not in report(), "with the default, ten days since the newest week is still in time")
    w.main.clear()
    old = "2026-03-03-cloud-lab-p1-android"
    w.main[old] = True
    line = f"no cloud week has reached main for more than 10 days (the newest is {old})"
    text = report()
    ok(line in text and "the weekly run's Actions page on GitHub" in text
       and f"python3 scripts/cloud_week_import.py --new '{settings}' --check" in text,
       f"an overdue week calls a person with its GitHub page and the import check ({line})")
    w.write("weekly settings.json", '{"name":"lab","days_between_runs":12}')
    ok("no cloud week has reached main" not in report(), "the settings can give a week longer to arrive")
    w.main.clear()
    w.given["installed"][label] = (now - 16 * D).timestamp()
    text = report()
    ok("newest on main: none" in text and "no cloud week has reached main for more than 15 days" in text,
       "an installation without a first week calls a person when that week is overdue")


def stands_once_cases(nr):
    """One thing that stands is one call: a computer whose timer never comes, a list left out for two reasons."""
    w = Week(nr, files=1)
    w.write("matrices/pc.cells", "windows litert-lm m/x short-chat backend=cpu file=x.litertlm\n")
    w.schedule["devices"]["pc"] = {"platform": "windows", "display": "PC", "identifier": "PC", "expected_hours": 1, "release_by": "12:30",
                                   "parts": [{"tag": "all", "cells": "matrices/pc.cells", "expected_hours": 1}]}
    w.schedule["slots"] += [{"at": "08:30", "device": "auto", "only": "pc", "weekday": d} for d in ("tue", "fri")]
    w.launchd[f"{LABEL}.pc"] = True
    w.given["installed"] = {f"{LABEL}.pc": (MON - 9 * D).timestamp()}
    state, told = {}, []
    for d in range(15):
        now = at(d, "14:00")
        calls, state = nr.to_call([x for x in w.facts(now)["findings"] if x.id == "firing:pc" or x.id.startswith("behind:pc")], state, now)
        told += [(d, c.id.split(":")[0]) for c in calls]
    ok(told == [(0, "firing"), (7, "firing"), (14, "firing")], f"a timer that comes on two days of the week and never fires: called for once in seven days, its lost week with it ({told})")
    x = next(x for x in w.facts(at(2, "14:00"))["findings"] if x.id == "firing:pc")
    ok("due 03-03 08:30 never came" in x.what and "./bench dashboard-job pc" in x.then, f"... and it says how to measure it meanwhile ({x.what}; {x.then})")
    w.row("pc", at(2, "19:30"), at(2, "19:33"), words="evening step: the files for Fri 03-06 08:30: 2 model files on the PC as registered")
    ok([x for x in w.facts(at(3, "14:00"))["findings"] if x.id == "firing:pc"], "a look at the files the evening before is no sitting: it still stands")
    w.row("pc", at(2, "20:00"), at(2, "21:00"))
    ok(not [x for x in w.facts(at(3, "14:00"))["findings"] if x.id == "firing:pc"], "somebody started it by hand since: nothing stands")
    w.log("auto", at(4, "08:30"), f"auto --only pc @ {at(4, '08:30'):%F %H:%M} (week of Mon {MON:%F}):", "  pc           candidate  due this week", "  -> pc")
    w.row("pc", at(4, "08:30"), at(4, "09:30"))
    ok(not [x for x in w.facts(at(5, "14:00"))["findings"] if x.id == "firing:pc"], "the next one came: nothing stands")

    w = Week(nr, files=8)
    copies = "ok; not started, model copies not on the phone in the no-send window: r2"
    w.night(0, "r1")
    w.night(1, "r3", words=copies)
    w.night(2, "r4", words=copies)
    w.night(3, "r5", words="ok; skipped tonight, the free space during the part would fall below the phone's floor (60 GiB): r2")
    w.night(4, "r6", words="ok; skipped tonight, the free space during the part would fall below the phone's floor (60 GiB): r2")
    x = [x for i, x in w.calls(at(4)).items() if i.startswith("passed")]
    ok(len(x) == 1 and "r2 (2 nights): the phone would go below its free-space floor" in x[0].what and "r2 (2 nights): its model copies are not on the phone" in x[0].what
       and x[0].step.startswith("no command: look at ") and "free space on p1" in x[0].then and "./bench dashboard-job p1" in x[0].then,
       f"a list left out for its copies and for the room: one call, the room first ({[(y.what, y.step, y.then) for y in x]})")

    # r2 is called for; r3 was left out once, for its copies, which nobody was told, or for the reason that the call names for both
    room = "ok; skipped, too little free space on the phone (needs a human look): r2"
    for more, want in (("; not started, model copies not on the phone in the no-send window: r3", True), (", r3", False)):
        w, state, told = Week(nr, files=7), {}, []
        w.night(0, "r1", words=room)
        w.night(1, verdict="ABORTED", words="anchor collapse 0.41 of 104")
        for d, tag in ((2, "r4"), (3, "r5"), (4, "r6"), (5, "r7")):
            w.night(d, tag, words=room + (more if d == 4 else ""))
        for d in range(6):
            calls, state = nr.to_call(w.facts(at(d))["findings"], state, at(d))
            told += [c.what for c in calls if c.id.startswith("behind")]
            if d == 4:      # what the lost night died of is told the day before
                state["repeat:anchor collapse of"] = {"print": ["x"], "at": at(4).isoformat(timespec="minutes"), "seen": at(4).isoformat(timespec="minutes")}
        ok(any("r3" in x for x in told) == want, f"a list lost {'for a reason nobody was told of: a call' if want else 'for a reason the other call names: none'} ({told})")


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
    # left out once, and no night of the week is left for it: the next week measures it again, so it is a line
    w = Week(nr, files=7)
    for n, tag in enumerate(("r1", "r3", "r4", "r5", "r6", "r7")):
        w.night(n, tag, words=floor if n == 1 else "ok")
    w.night(6, verdict="OK", words="retake 2026-03-07-x: ok", tag=None)
    f = w.facts(at(6))
    ok(not [x.id for x in f["findings"] if x.person and x.id.startswith(("behind", "passed"))] and any("p1: this week will end without r2: left out: the phone would go below" in x for x in f["stopped"]),
       "left out once, and the week ends without it: a line with the reason, nobody is called")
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
    f = w.facts(at(6))
    ok(not [x.id for x in f["findings"] if x.person and x.id.startswith(("behind", "passed"))] and any("p1: this week will end without r2: left out: the phone would go below" in x for x in f["stopped"]),
       "the same when it was left out on the first night and not planned again")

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
    clock, git = [0.0], []

    def hang(cmd, timeout, **k):
        if "ls-tree" in cmd or "ls-files" in cmd:       # not a question of Probes: gone_runs has a limit of its own, and asks once
            git.append(timeout)
            raise nr.subprocess.TimeoutExpired(cmd, timeout)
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
        ok(clock[0] == 50 and len(live.silent) == 11, "all questions together get 50 seconds, then none is asked")
        ok(git == [5], f"git hangs: five seconds, once, for what the last commit has of the runs ({git})")
    nr.job.gone_runs._SILENT.clear()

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

    def limits(*codes, beside=""):
        """The findings after a week each of these exit codes of r1's run; a run takes 3 h, a stopped one 6."""
        w = Week(nr)
        for back, code in zip(range(len(codes) - 1, -1, -1), codes):
            t = at(-7 * back, "02:00")
            w.log("p1", t, f"$ gtimeout --kill-after=60 {18000 if back else 21600} ./bench matrix {f1} --campaign c")
            if beside:
                w.write(f"logs/dashboard-job/{t:%F}-p1.log", f"=== llama.cpp/cpu m/x short-chat beside={beside} ({t:%H:%M:%S})\n", "a")
            w.log("p1", t + (6 if code == 124 else 3) * H, f"bench matrix exit {code}")
        w.night(1, "r2")
        return {i: x for i, x in w.calls(at(1)).items() if i.startswith("limit:")}
    got = {name: limits(*codes) for name, codes in {"once": (0, 124), "twice": (0, 124, 124), "whole since": (124, 124, 0), "never whole": (124, 124)}.items()}
    ok({n: list(x) for n, x in got.items()} == {"once": [], "twice": ["limit:p1:r1"], "whole since": [], "never whole": ["limit:p1:r1"]}
       and "ended list r1 2 times running: its last whole run took 3h00m, the run that was ended last had 6h00m" in got["twice"]["limit:p1:r1"].what
       and "no whole run of it is on record" in got["never whole"]["limit:p1:r1"].what and "schedule.json" in got["twice"]["limit:p1:r1"].step,
       f"its own limit ended it twice running: a person, with its last length and the limit; not after one, and not after a whole run ({got})")
    got = limits(0, 124, 124, beside="b9")
    ok(not got, f"ended twice running with the lines of a newer release in it: nobody is called, it runs without them ({got})")


def together_cases(nr):
    """What is measured again together with the engine it is compared with stands in the phone's line, by name."""
    pair = ["android litert-lm litert-community/Qwen3-0.6B short-chat backend=cpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm",
            "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file=Qwen3-0.6B-Q4_K_M.gguf"]
    alone = "android litert-lm m/r1 short-chat backend=cpu file=r1.litertlm"
    name = "Qwen 3 0.6B short-chat on the CPU (LiteRT-LM and llama.cpp)"

    def line(rows, retakes=(), then=None):
        w = Week(nr)
        w.write("matrices/dashboard-text-v1-android-r1.cells", "".join(f"{r}\n" for r in (*pair, alone)))
        w.session("p1", "r1", at(1, "02:10"), at(1, "05:00"), not_run=[nr.job.not_run.entry(r, r, "no-number", "no number") for r in rows])
        if then:
            w.session("p1", "rerun-once", at(2, "02:10"), at(2, "03:00"), cells="logs/dashboard-job/rerun-2026-03-04-p1-once.cells", carries=then)
        if retakes:
            w.write("logs/dashboard-job/retakes.json", json.dumps({"retakes": [dict({"id": f"r{i}", "device": "p1", "status": "pending"}, **e) for i, e in enumerate(retakes)]}))
        return next(words for k, _, words in w.facts(at(2))["verdicts"] if k == "p1")
    said = f"again, all engines in one run: {name}"
    got = line([pair[0]])
    ok(said in got, f"one engine's row has no number: the line says that both run again ({got})")
    ok(line(pair).count(name) == 1, "both rows have none: once")
    got = line([alone])
    ok("all engines in one run" not in got, f"a row that no other engine stands beside: nothing of it ({got})")
    ok("all engines in one run" not in line([pair[0]], then=[pair[0]]), "after the run that took it: gone")
    drop = "Gemma 4 E2B long-context-1024-gen256 on the CPU (llama.cpp and LiteRT-LM)"
    got = line([pair[1]], [{"together": drop}, {"together": name}, {"together": "gone", "status": "done"}, {"together": "elsewhere", "device": "p2"}, {}])
    ok(f"{said}, {drop}" in got and "gone" not in got and "elsewhere" not in got and got.count(name) == 1, f"with the second runs for a drop in speed, each once ({got})")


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
    one = next(n for n in os.listdir(os.path.join(w.root, "results", "raw")) if "-r1-" in n)
    held, cut, never = nr.held_rows, ("litert-lm-cpu", "m/x", "short-chat", "v9.9.9"), ("litert-lm-gpu", "m/y", "short-chat")
    of_it = held.Dir(one, {}, [], [{"group": g, "name": (*g[:3], n), "have": g is cut} for n, g in enumerate((cut, never))])
    w.write(f"results/raw/{one}/{held.WITHHELD}", held.withheld_text({cut: "a reply that was cut"}))
    with mock.patch.object(held, "read_dir", lambda top, name, files, screens=None: of_it):
        lines = sheet(w)[0][:2]
        ok(lines == ["p1 r1: kept, 12 of 13 rows, on main; kept back: litert-lm-cpu m/x short-chat at v9.9.9", "p1 r2: kept, all 18 rows, on main"], f"a row was kept back: not all of them are on main ({lines})")
        w.write(f"results/raw/{one}/{held.WITHHELD}", held.withheld_text({cut: "a reply that was cut", never: "no record"}))
        whole_one = open(os.path.join(w.root, "results", "raw", one, "SESSION.json")).read()
        w.write(f"results/raw/{one}/SESSION.json", json.dumps({**json.loads(whole_one), "cells_with_records": 12}))
        less = sheet(w)[0][0]
        ok(less.startswith("p1 r1: kept, 11 of 13 rows, ") and less.endswith("on main; kept back: litert-lm-cpu m/x short-chat at v9.9.9, litert-lm-gpu m/y short-chat"),
           f"a row without a record stands in the list too: it is named, and not taken off twice ({less})")
        w.write(f"results/raw/{one}/SESSION.json", whole_one)
    with mock.patch.object(held, "read_dir", lambda top, name, files, screens=None: of_it):
        w.write(f"results/raw/{one}/SESSION.json", json.dumps({**json.loads(whole_one), "not_in_this_commit": 3}))
        ok(sheet(w)[0][0].startswith("p1 r1: kept, 10 of 13 rows, on main; kept back: "), f"SESSION.json says that more rows are out than the list names: its number counts ({sheet(w)[0][0]})")
        w.write(f"results/raw/{one}/SESSION.json", whole_one)
    with mock.patch.object(held, "read_dir", mock.Mock(side_effect=OSError("gone"))):
        w.write(f"results/raw/{one}/SESSION.json", json.dumps({**json.loads(whole_one), "not_in_this_commit": 2}))
        ok(sheet(w)[0][0].startswith("p1 r1: kept, 11 of 13 rows, on main"), "... also where the records cannot be read")
        w.write(f"results/raw/{one}/SESSION.json", whole_one)
        ok(sheet(w)[0][0].startswith("p1 r1: kept, not all of its 13 rows, on main; kept back: "), "how many of them had a record cannot be read: no number is made up")
    ok(any("12 of 13 rows, on main; kept back" in x for x in nr.night_lines(lines, False)), "... and it is said above the fold")
    os.remove(os.path.join(w.root, "results", "raw", one, nr.held_rows.WITHHELD))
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
    w.post(at(0, "04:00"), [n], check="", push="", note="busy: another post holds logs/dashboard-job/.post.lock (pid 7)")
    parts, calls, _ = sheet(w, at(0, "20:00"))
    ok(not calls and parts == ["p1 r1: kept, whole, not on main yet; next: nothing, the next firing posts it by itself"], f"... nor for one that found another post at work ({parts}; {list(calls)})")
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
    for how, (got, p) in (("it took too long", asked()), ("no time was left for it", asked("", spent=nr.LOOK_S)), ("it ended with an error", asked("", code=1))):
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


def clone_cases(nr):
    """The check in a clone of somebody else: the nights are not its own."""
    top, home = (os.path.join(nr.ROOT, x) for x in ("theirs", "home"))
    os.makedirs(os.path.join(home, "Library", "LaunchAgents"), exist_ok=True)
    for name in ("scripts", "ops/dashboard-v1", "ops/autopilot"):
        shutil.copytree(os.path.join(REPO, name), os.path.join(top, name), ignore=lambda d, names: [n for n in names if n == "__pycache__" or n.endswith("local.json")])
    for name in ("android", "models", "matrices", "methodology"):
        os.symlink(os.path.join(REPO, name), os.path.join(top, name))

    def run(*argv):
        p = subprocess.run([sys.executable, os.path.join(top, "scripts", "night_report_guard.py"), *argv], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, HOME=home, PYTHONDONTWRITEBYTECODE="1"), cwd=top)
        return p.returncode, p.stdout + p.stderr
    for argv in ((), ("--print-only",), ("--if-missed",)):
        rc, said = run(*argv)
        ok(rc == 0 and said.startswith("The nights belong to the machine of this repository's owner; in your clone they are off, and that is right.") and not re.search(r"a person|Type|switch", said)
           and not os.path.exists(os.path.join(top, "logs")), f"a clone without settings{' '.join(('', *argv))}: whose nights they are, no command, exit 0, no file ({rc}: {said[:300]!r})")
    for path in ("theirs/ops/local-paths.json", "theirs/ops/autopilot/switch.local.json", "theirs/logs/dashboard-job/morning/local-paths.json", "theirs/logs/dashboard-job/ledger.tsv",
                 f"home/Library/LaunchAgents/{LABEL}.p1.plist", "home/Library/LaunchAgents/com.edge-llm-bench.morning-check.plist"):
        path = os.path.join(nr.ROOT, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{}")
        rc, said = run("--print-only")
        ok("in your clone" not in said and re.search(r"nobody is needed|a person is needed|nobody was told|failed", said), f"{os.path.relpath(path, nr.ROOT)} is there: the check is made ({said[:80]!r})")
        os.remove(path)


def renewal_cases(nr):
    import night_report_guard as guard
    from pathlib import Path

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return at(4)

    today = at(4).date()
    began = time.monotonic()
    subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, 'scripts'); import dashboard_post"], cwd=REPO, check=True)
    limit = 2 + 3 * (time.monotonic() - began)       # a busy computer needs more than two seconds to load the post's code
    for outcome in ("off", "success", "failure", "hang"):
        w = Week(nr)
        probes = nr.Probes(w.save())
        w.write("ops/autopilot/switch.local.json", json.dumps({"renew_lines": outcome != "off"}))
        sheet = Path(w.saved(f"{today}.md"))
        last = Path(w.saved("last.json"))
        events = Path(w.root, "events")
        run = subprocess.run
        limits = []

        def check(cmd, **kwargs):
            if cmd[1] != guard.CHECK:
                return run(cmd, **kwargs)
            limits.append(kwargs["timeout"])
            return subprocess.CompletedProcess(cmd, nr.main(cmd[2:]), stderr="")

        def mark(word):
            with events.open("a") as out:
                out.write(word + " ")
            return True, ""

        worker = f"""
import sys
sys.path.insert(0, "scripts")
import dashboard_post as post, dashboard_job as job, time, subprocess
from pathlib import Path
def count(*args):
    assert Path({str(sheet)!r}).exists() and Path({str(last)!r}).exists()
    with open({str(events)!r}, 'a') as out:
        out.write('renew ')
    if '{outcome}' == 'hang':
        subprocess.Popen([sys.executable, '-c', "import time; open('child', 'w').close(); time.sleep({limit}); open('escaped', 'w').close()"], cwd={w.root!r})
        time.sleep({10 * limit})
    if '{outcome}' == 'failure':
        raise RuntimeError('count stopped')
    return 'new lines'
job.host_gate_env = lambda: {{}}
post.post_lines = count
"""
        with mock.patch.object(datetime, "datetime", Clock), mock.patch.object(subprocess, "run", check), \
                mock.patch.object(nr, "Probes", return_value=probes), \
                mock.patch.object(nr, "send_heartbeat", lambda: mark("beat")), mock.patch.object(nr, "call_out", lambda _: mark("call")), \
                mock.patch.object(nr.job, "morning_lines", lambda *a, **k: (outcome != "off" and mark("early")) and ""), \
                mock.patch.multiple(guard, ROOT=w.root, MORNING=nr.MORNING, LOGS=nr.job.LOG_DIR,
                                    create=True, RENEW=worker + getattr(guard, "RENEW", ""), RENEW_S=limit):
            code = guard.main([])
            guard.renew_lines()
            report = json.loads(last.read_text())
            report.pop("seconds")
            if outcome == "off":
                baseline = (sheet.read_text(), report, code)
                ok(events.read_text() == "call beat " and report["called"] > 0, "the ordinary morning calls and starts the heartbeat")
                continue
            text = sheet.read_text()
            ok(events.read_text() == "call beat renew " and limits == [guard.LIMIT_S] and not Path(w.saved("FAILED")).exists()
               and (text.startswith(baseline[0]) and (report, code) == baseline[1:]),
               f"{outcome}: the whole morning before the renewal, with its own limit and exit code ({events.read_text()})")
            words = dict(success="new lines", failure="count stopped", hang="timed out")[outcome]
            ok(words in text.splitlines()[-1], f"{outcome}: the last line says {words}")
            guard.main([])
            guard.renew_lines()
            ok(events.read_text().count("renew") == 1 and words in sheet.read_text().splitlines()[-1], "the second sheet keeps the line and starts no second renewal")
    time.sleep(limit + .1)
    ok(Path(w.root, "child").exists() and not Path(w.root, "escaped").exists(), "the child of a hung renewal ended too")
    w.write(f"logs/dashboard-job/lines-{at(3):%F}.txt", "")
    ok("did not finish" in w.main_run(at(4), "--print-only")[1], "the guard itself died with the count still running")
    for days in (1, 2, 3):
        w.write(f"logs/dashboard-job/lines-{at(4-days):%F}.txt", "Line renewal failed. Still waiting.")
        facts = w.facts(at(4))
        ok("Still waiting." in nr.render(facts, [], {}, at(4)) and
           any(f.person and "renewal" in f.what for f in facts["findings"]) == (days == 3),
           f"the next sheet carries yesterday's line, a finding after three failures ({days})")


def guard_cases(nr):
    """scripts/night_report_guard.py: a check that does not start. The scripts are this checkout's own, one of them broken at a time."""
    top = tempfile.mkdtemp(prefix="guarded-")       # a folder of its own: a heartbeat that the guard leaves running may still write there while the next case empties the common one

    def morning(break_=None, *argv, call="cat >> called.txt", fresh=True, text=None):
        """One start of the check with the script `break_` broken -> (exit code, what it said, the calls so far)."""
        if fresh:
            shutil.rmtree(top, ignore_errors=True)
            os.makedirs(os.path.join(top, "ops"))
            for name in ("android", "models", "methodology"):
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
    shutil.rmtree(top, ignore_errors=True)
    for d in (failed, os.path.join(top, "ops")):
        os.makedirs(d)
    rc, said, called = morning("night_report.py", fresh=False)
    ok(rc == 1 and called.count("a person is needed (1)") == 1 and "SyntaxError" in called and "and morning/FAILED was not written" in called, "FAILED cannot be written and the check does not load: a person all the same")
    guard = nr.importlib.import_module("night_report_guard")
    morning("night_report.py", text="import time\ntime.sleep(60)\n")
    got = []
    with mock.patch.multiple(guard, ROOT=top, CHECK=os.path.join(top, "scripts", "night_report.py"), MORNING=os.path.dirname(failed), LIMIT_S=0.5, call=lambda why, now: got.append(why), send_heartbeat=lambda: None):
        ok(guard.main([]) == 1 and got == ["not over after 0.5 s"], "a start that hangs is cut, and a person hears of it")
    for path in ("bench", "ops/dashboard-v1/com.edge-llm-bench.morning-check.plist.template"):
        ok("night_report_guard.py" in open(os.path.join(REPO, path)).read(), f"{path} starts the check through it")
    shutil.rmtree(top, ignore_errors=True)
    # a part of the check that does not load costs its own words, not the sheet
    w = Week(nr, files=2)
    w.night(0, "r1")
    with mock.patch.dict(nr.BROKEN, {}), mock.patch.object(nr.importlib, "import_module", side_effect=SyntaxError("invalid syntax")):
        ok(nr.optional("held_rows") is None and starts(w.calls(at(0)), "part") and "scripts/held_rows.py does not load" in w.calls(at(0))["part:held_rows"].what,
           "a part that does not load: the sheet is made without it, and a person is told")
    ok(nr.optional("no_such_part") is None and "no_such_part" not in nr.BROKEN, "a part this checkout does not have yet is none that is broken")


def iphone_app_cases(nr):
    """A week from the build, independent of how often the phone was there."""
    import build_ios_apps
    from pathlib import Path
    w = Week(nr, iphone=True)
    w.schedule["devices"]["p2"]["beside"] = dict(cells="matrices/ios-a.cells", sittings=2)
    folder = Path(w.root) / ".build/ios-apps"
    before = w.facts(at(0))["versions"]
    w.write(".build/ios-apps/p2.json", '{"app":"weekly.app"}')
    ok(w.facts(at(0))["versions"] == before, "the versions block stays the same without an app number")
    old, new = "20260101.1", "20260101.2"
    w.write(".build/ios-apps/p2.json", json.dumps(dict(number=old)))
    for number, tag in ((old, "v0.19.0"), (new, "v0.22.0")):
        app = dict(number=number, commit="c", code={}, xcode="x", sdk="s", built=at(0).isoformat(),
                   beside=None if number == old else f"litert-lm={tag}", engines={"litert-lm": tag}, stamps={"litert-lm": tag})
        w.write(f".build/ios-apps/{number}/APP.json", json.dumps(app))
        build_ios_apps.enter(folder, app)
    def report(day, state):
        facts = w.facts(at(day))
        lines = [line for line in facts["versions"] if "first run" in line]
        calls, state = nr.to_call([f for f in facts["findings"] if f.id.startswith("iphone-app:")], state, at(day))
        return " ".join(lines), len(calls), state
    words, calls, state = report(6, {})
    ok(not calls and new in words and f"since {at(0):%Y-%m-%d}" in words, "the line names the app and when it was built")
    _, calls, state = report(7, state)
    ok(calls == 1 and not report(15, state)[1], "the seventh day calls once, even after another week")
    w.write("results/raw/test-iphone-beside-m/compare.json", json.dumps(dict(kind="two apps on one iPhone", old=old, new=new)))
    w.write(".build/ios-apps/p2.due", json.dumps({"llama.cpp": dict(commit="c", release="llama.cpp=b99999", failed=True, why="compile")}))
    words, calls, state = report(16, state)
    ok("no app waits" in words and calls == 1 and not report(25, state)[1], "a first run ends the wait and a stopped build calls once")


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


CASES = {case.__name__: case for case in (week_cases, computer_release_cases, machine_repeat_cases, machine_cases, forecast_now_cases, for_now_case, beside_cases, held_repeat_cases, firing_cases, gone_list_cases, cause_cases, main_cases, page_off_cases, public_files_cases, record_findings_cases, retry_cases, asked_programs_cases, switch_cases, for_ever_cases, own_turn_cases, too_long_cases, shared_firing_cases, held_row_cases, later_post_cases, versions_block_cases, upstream_cases, follow_cases, newer_cases, one_event_cases, standing_cases, no_room_cases, unread_cases, silent_cases, pair_cases, closing_cases, own_lists_cases, one_cause_cases, left_out_cases, new_lists_cases, missing_setup_cases, release_cases, release_watch_cases, untold_cases, program_cases, phone_cases, call_cases, call_deadline_cases, sheet_cases, job_cases, second_firing_cases, cut_night_cases, clone_cases, guard_cases, renewal_cases, unanswered_cases, under_way_cases, other_runs_cases, one_state_cases, join_cases, count_cases, besides_cases, typed_cases, cloud_cases, stands_once_cases, passed_cases, cut_list_cases, together_cases, left_row_cases, failed_run_cases, young_cut_cases, cloud_import_cases, iphone_app_cases, weekly_mail_cases, weekly_mail_state_cases, unread_weekly_mail_cases)}


def main(names):
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        os.environ["BENCH_NOTICES_LOG"] = os.path.join(tmp, "release-notices.log")  # never this computer's own
        for name in ("scripts", "android", "models", "methodology"):
            os.symlink(os.path.join(REPO, name), os.path.join(tmp, name))
        sys.path.insert(0, os.path.join(tmp, "scripts"))
        sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != HERE]
        import night_report as nr
        assert nr.ROOT == tmp == nr.job.ROOT, (nr.ROOT, nr.job.ROOT)
        nr.load_sessions = (lambda real: lambda *a, **k: {n: Record(d) for n, d in real(*a, **k).items()})(nr.load_sessions)
        for name in names:
            case = CASES[name]
            print(f"-- {case.__name__}")
            case(nr)
        print(f"-- {record_names.__name__}")      # of every part: each has read names that no other one did
        record_names(nr, "--jobs" in sys.argv or any(name in sys.argv for name in names))
        p = subprocess.run([sys.executable, os.path.join(tmp, "scripts", "night_report.py"), "--at", "2026-03-02 08:30"], capture_output=True, text=True)
        ok(p.returncode == 2 and "go together" in p.stderr, "--at without the answers of that time is refused")
    print(f"{len(FAILED)} failed" if FAILED else "all passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(lambda args: args or CASES, main))
