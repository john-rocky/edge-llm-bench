#!/usr/bin/env python3
"""Selftest of scripts/repeat_moved.py and of its places in the dashboard job: no phone, no network. The nights and weeks are the
job's own code on the benches of dashboard_job_selftest.py, with made-up measurements.

  python3 scripts/repeat_moved_selftest.py [case ...]     every case but weekdays, or the named ones
  python3 scripts/repeat_moved_selftest.py weekdays       a release landing on each day of a week, on each Android phone, with
                                                          and without repeats: the hours to its second night (an hour long)
"""
import argparse
import contextlib
import csv
import datetime
import functools
import glob
import json
import os
import pathlib
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import types
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import changed  # noqa: E402
import dashboard_job as dj  # noqa: E402
import dashboard_job_selftest as jobtest  # noqa: E402
import gap_fill as gf  # noqa: E402
import gap_fill_selftest as gaptest  # noqa: E402
import repeat_moved as rm  # noqa: E402
import switches  # noqa: E402

ok = jobtest.ok
with open(os.path.join(ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8") as _fh:
    COLUMNS = next(csv.reader(_fh))
UTC = datetime.timezone.utc


def capture(c, tag=None):
    """The name run_cell.capture_stem gives a line's records: what this rule reads of it."""
    return (f"{c.get('base_arm', c['arm'])}_{c['model_id'].replace('/', '_')}_{c['task']}" + (f"__beside{tag}" if tag else "")
            + ("__warm" if c["opts"].get("regime") == "warm" else ""))


def rows_for(c, device, campaign, at, version, decode, prefill, n=3, tag=None, spread=0.002, **more):
    """The summary rows of one line's runs in one session: `decode` and `prefill` are the medians, `at` (aware) the first run."""
    out = []
    for i in range(n):
        by = 1 + spread * (i - (n - 1) / 2)
        out.append(dict(dict.fromkeys(COLUMNS, ""), source=f"results/raw/{campaign}/app-path-android/{capture(c, tag)}_{i}.json",
                        campaign=f"results/raw/{campaign}", platform=c["platform"], device=device, runtime=c.get("base_arm", c["arm"]),
                        engine_version=version, model_id=c["model_id"], model_file=os.path.basename(c["opts"].get("file", "")),
                        task=c["task"], context_tokens=c["context_tokens"], cold_run="True", first_ever="False",
                        timestamp=(at + datetime.timedelta(minutes=2 * i)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        decode_tps=f"{decode * by:.4f}", prefill_tps=f"{prefill * by:.4f}", **more))
    return out


# ---------------------------------------------------------------- what is due

OLD = "android litert-lm m/a short-chat backend=cpu file=a.litertlm"
NEW = OLD + " engine-build=v9.1.0 beside=v9.1.0"


class Desk:
    """One phone with one weekly list in a tree of its own."""

    def __init__(self, tmp, name, *lines, device="SM-S942Q"):
        self.root = os.path.join(tmp, name)
        os.makedirs(os.path.join(self.root, "matrices"))
        self.write("matrices/week.cells", *(lines or (OLD, NEW)))
        self.write("matrices/anchors.cells", "android litert-lm m/other short-chat anchor=1 runs=3 backend=gpu file=k.litertlm", "android llama.cpp m/anchor short-chat anchor=1 runs=3 file=k.gguf",
                   "mac mlx-lm m/anchor short-chat anchor=1")
        self.dev = {"platform": "android", "display": "P", "identifier": device, "serial": "P", "release_by": "08:00",
                    "extra_cells": [{"cells": "matrices/week.cells", "tag": "w"}]}
        self.schedule = {"anchors": "matrices/anchors.cells", "cells": "matrices/week.cells", "devices": {"p": self.dev},
                         "slots": [{"at": "02:00", "device": "auto", "only": "p"}]}
        self.pin("v9.1.0")
        self.night, self.rows, self.admitted = datetime.datetime(2099, 1, 6, 2), [], {}
        dj.register_devices(self.schedule)

    def pin(self, version):
        os.makedirs(os.path.join(self.root, "android"), exist_ok=True)
        self.write("android/engine-pins.json", json.dumps({"android_pins": {"litert-lm": version}}))

    def write(self, path, *lines):
        with open(os.path.join(self.root, path), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def cell(self, i=0):
        return [c for c in rm.load_cells(os.path.join(self.root, "matrices/week.cells"))][i]

    def pair(self, day, decode=1.0, prefill=1.0, n=3, hour=0, admitted=True, tag="v9.1.0", spread=0.002):
        """One night that measured the pinned line and the release beside it, whose speeds are these shares of the pinned one's."""
        c, at = self.cell(), (self.night + datetime.timedelta(days=day, hours=hour)).astimezone()
        camp = f"{at:%F}-dashboard-v1-p-w{len(self.rows)}-android"
        self.rows += rows_for(c, self.dev["identifier"], camp, at, "v9.0.0", 100, 500, spread=spread)
        self.rows += rows_for(c, self.dev["identifier"], camp, at + datetime.timedelta(minutes=1), tag, 100 * decode, 500 * prefill,
                              n=n, tag=tag, spread=spread)
        self.records([r for r in self.rows if r["campaign"].endswith(camp)])
        self.admitted[f"results/raw/{camp}"] = admitted

    def alone(self, day, version, decode=1.0, prefill=1.0, **more):
        """One night of the pinned line, on this version."""
        at = (self.night + datetime.timedelta(days=day)).astimezone()
        camp = f"{at:%F}-dashboard-v1-p-w{len(self.rows)}-android"
        got = rows_for(self.cell(), self.dev["identifier"], camp, at, version, 100 * decode, 500 * prefill, **more)
        self.rows += got
        self.records(got)
        return got

    def records(self, rows, system=("16", "2099-01-01"), **more):
        """The files the rows come from, on this system of the phone (Android's version, its security patch; None: a record without a patch)."""
        for r in rows:
            os.makedirs(os.path.join(self.root, os.path.dirname(r["source"])), exist_ok=True)
            device = {"systemVersion": system[0], **({"securityPatch": system[1]} if system[1] else {})}
            self.write(r["source"], json.dumps({"device": device, **more}))

    def due(self, day=1, hour=0, **more):
        with mock.patch.object(dj, "ROOT", self.root):
            return rm.due(dj, self.schedule, "p", self.dev, self.night + datetime.timedelta(days=day, hours=hour), self.rows, self.admitted, **more)


def due_cases(tmp):
    print("--- what is due")
    n = iter(range(1000))

    def desk(*lines, **k):
        return Desk(tmp, f"due-{next(n)}", *lines, **k)

    def nights(*shares, day=None, **k):
        d = desk(**{a: k.pop(a) for a in ("device",) if a in k})
        for i, s in enumerate(shares):
            d.pair(i, *s, **k)
        return d.due(len(shares) if day is None else day)
    got = {what: [(x.nights, x.why) for x in nights(*s)] for what, s in {
        "loss": [(0.96, 1.0)], "rise": [(1.04, 1.0)], "prefill": [(1.0, 0.9)], "small": [(0.975, 1.02)], "none": []}.items()}
    ok(got == {"loss": [(1, "decode -4.0 %")], "rise": [(1, "decode +4.0 %")], "prefill": [(1, "prefill -10.0 %")], "small": [], "none": []},
       f"one night: 3 % and more in either direction is measured again, less is not ({got})")
    ordinary = rm.changed.place_limit
    with mock.patch.object(rm.changed, "place_limit", lambda *w: 120 if w[0] == "Example" and w[-1] == "prefill" else ordinary(*w)):
        uncertain = nights((1.0, 1.01), device="Example")
    got = [uncertain, nights((0.9, 1.0), n=2), nights((1.0, 1.0), n=2), nights((1.0, 1.0), n=0)]
    ok([[x.why for x in g] for g in got] == [["prefill +1.0 %, one night cannot judge it"], ["decode -10.0 % on fewer than 3 counted runs"], [], []],
       f"a place that one night cannot judge is measured again whatever it showed, too few runs only when they moved ({[[x.why for x in g] for g in got]})")
    got = [[(x.nights, x.why) for x in f(desk())] for f in (
        lambda d: [d.pair(0, 0.9, n=2), d.pair(1, 0.9)] and d.due(2), lambda d: [d.pair(0, 0.9, n=2), d.pair(1, 1.0)] and d.due(2),
        lambda d: [d.pair(0, 0.9, n=2), d.pair(1, 0.9, n=2)] and d.due(2), lambda d: [d.pair(0, 0.9, n=2), d.pair(1, 0.9), d.pair(2, 1.0)] and d.due(3))]
    ok(got == [[(2, "decode -10.0 %")], [], [], []],
       f"a night with too few counted runs says nothing: the next one is the first that does; three nights are the most ({got})")
    d = desk()
    d.pair(0, 0.9)
    d.pair(0, 0.9, hour=9)
    ok(not d.due(0, 11) and [x.nights for x in d.due(1)] == [1], "two sessions of one night are one night, and that night does not repeat itself")
    ok(not nights((0.9, 1.0), (0.93, 1.0)) and not nights((0.96, 1.0), (0.97, 1.0), spread=0.2),
       "two nights that say the same are enough, also when both say nothing")
    got = [[(x.nights, x.why) for x in nights(*s)] for s in ([(0.9, 1.0), (1.0, 1.0)], [(0.9, 1.0), (1.1, 1.0)], [(1.0, 1.0), (0.9, 1.0)],
                                                              [(0.9, 1.0), (1.0, 1.0), (0.9, 1.0)])]
    ok(got == [[(2, "decode -10.0 % and +0.0 %: the two nights disagree")], [(2, "decode -10.0 % and +10.0 %: the two nights disagree")], [], []],
       f"a third night only where the two disagree on what the first one asked, never a fourth ({got})")
    d = desk()
    d.pair(0, 0.9)
    d.pair(1, 0.9, admitted=False)
    ok([x.nights for x in d.due(2)] == [1], "a session that was not admitted is no night")
    d.write("matrices/week.cells", OLD)
    ok(not d.due(2), "a line that left the list is not measured again")
    d.write("matrices/week.cells", OLD, NEW + " exclude-on=p:no-room")
    ok(not d.due(2), "a line left out on this phone is not measured again")

    d = desk(OLD)
    for day, version, share in ((-14, "v9.0.0", 2.0), (-7, "v9.0.0", 1.0), (0, "v9.1.0", 0.9)):
        d.alone(day, version, share)
    got = d.due(1)
    ok([(x.nights, x.why, x.old, x.new) for x in got] == [(1, "decode -10.0 %", None, OLD)],
       f"a moved pin counts the same way, against the last night of the version before ({[(x.nights, x.why) for x in got]})")
    d.pin("v9.2.0")
    ok(not d.due(1), "a pin that has moved on since is not measured as the version before it")

    # llama.cpp has two Android files of one release. A pinned row on the one for Snapdragon chips is stamped <release>-snapdragon, a newer
    # release beside it with the release alone, and the record's engineBuild names the file that ran
    line = "android llama.cpp m/a short-chat file=a.gguf"
    chip, plain = ("b100-snapdragon", "b100-snapdragon", None, 1.0), ("b100", None, None, 1.0)
    beside, moved = ("b200", "b200-snapdragon", "b200", 0.9), ("b200-snapdragon", "b200-snapdragon", None, 0.9)

    def names(pin, *measured):
        """What is due after these nights (day, (stamp, engineBuild, release beside, speed)...), and why a moved pin is held against none."""
        d = desk(line, line + " engine-build=b200 beside=b200") if pin == "b100" else desk(line)
        d.write("android/engine-pins.json", json.dumps({"android_pins": {"llama.cpp": pin}}))
        for day, *sides in measured:
            at = (d.night + datetime.timedelta(days=day)).astimezone()
            camp = f"{at:%F}-dashboard-v1-p-w-android"
            d.admitted[f"results/raw/{camp}"] = True
            for version, build, tag, speed in sides:
                got = rows_for(d.cell(), d.dev["identifier"], camp, at, version, 100 * speed, 500, tag=tag)
                d.records(got, conditions={"engineBuild": build} if build else {})
                d.rows += got
        with mock.patch.object(dj, "ROOT", d.root):
            c = d.cell()
            said = rm.pin_nights(dj, c, rm.sessions_of(dj, d.dev, d.rows, d.admitted)[c["arm"], c["model_id"], c["task"]])[2]
        return [(x.nights, x.why) for x in d.due(max(m[0] for m in measured) + 1)], said
    one_night, other_file = [(1, "decode -10.0 %")], "the phone took another of llama.cpp's two Android files with it"
    got = {"beside": names("b100", (0, chip, beside)), "beside, its whole name": names("b100", (0, chip, (moved[0], moved[1], "b200", 0.9))),
           "a moved pin": names("b200", (-7, chip), (0, moved)), "beside, then moved": names("b200", (0, chip, beside), (7, moved)),
           "the same release": names("b100", (-7, plain), (0, chip)), "another file": names("b200", (-7, plain), (0, moved))}
    ok(got == {"beside": (one_night, ""), "beside, its whole name": (one_night, ""), "a moved pin": (one_night, ""), "beside, then moved": ([], ""),
               "the same release": ([], ""), "another file": ([], other_file)},
       f"one release has two names in the records, and only nights on the same kind of file are held against each other ({got})")
    d.pin("v9.1.0")
    d.alone(7, "v9.1.0", 0.91)
    ok(not d.due(8), "the weekly run of a moved pin that comes first is its second night")
    d = desk(OLD)
    d.pair(-3, 0.9)
    d.alone(-7, "v9.0.0")
    d.alone(0, "v9.1.0", 0.9)
    ok(not d.due(1), "the nights a release ran beside the pin count for the pin that moves to it")
    for what, was, now in (("task text", {"prompt_version": "1"}, {"prompt_version": "2"}), ("way of measuring", {"harness_stamp": "1"}, {"harness_stamp": "2"})):
        d = desk(OLD)
        d.alone(-7, "v9.0.0", **was)
        d.alone(0, "v9.1.0", 0.8, **now)
        ok(not d.due(1), f"a moved pin with another {what} is no change of the version")
    for shas, want in ((("1" * 64, "2" * 64), []), (("1" * 64, "1" * 64), [1])):
        d = desk(OLD)
        for sha, got in zip(shas, (d.alone(-7, "v9.0.0"), d.alone(0, "v9.1.0", 0.8))):
            d.records(got, model={"sha256": sha, "file": "a.litertlm"})
        ok([x.nights for x in d.due(1)] == want, f"a moved pin with {'another' if not want else 'the same'} model file: {want}")
    for what, now, want in (("a new version of Android", ("17", "2099-01-01"), "patch 2099-01-01, to 17, 2099-01-01"), ("a new security patch", ("16", "2099-01-05"), "to 16, 2099-01-05"),
                            ("a record without a patch", ("16", None), "do not name one system"), ("the same system", ("16", "2099-01-01"), "")):
        d, left = desk(OLD), []
        d.alone(-7, "v9.0.0")
        d.records(d.alone(0, "v9.1.0", 0.8), now)
        got = [[x.nights for x in d.due(1, left=left)]]
        d.pair(-3, 0.9)
        got.append([(x.nights, x.why) for x in d.due(1)])
        ok(got == ([[], [(1, "decode -10.0 %")]] if want else [[1], []]) and len(left) == bool(want) and want in "".join(left),
           f"a moved pin and {what}: the night after is held against the one before only on one system, the night of both side by side always ({got}; {left})")

    lines = [f"android litert-lm m/{m} short-chat backend=cpu file={m}.litertlm" for m in "abcd"]
    d = desk(*[ln + x for ln in lines[:3] for x in ("", " engine-build=v9.1.0 beside=v9.1.0")], lines[3])
    first = d.cell
    for i, share in ((0, 1.04), (2, 1.2), (4, 0.9)):
        d.cell = lambda _=0, i=i: first(i)
        d.pair(0, share)
    d.cell = lambda _=0: first(6)
    d.alone(-7, "v9.0.0")
    d.alone(0, "v9.1.0", 0.5)
    got = [x.name.split()[0] for x in d.due(1)]
    ok(got == ["c", "b", "a", "d"], f"first the losses that one night calls, then by size, a moved pin after the pairs ({got})")


def list_cases(tmp):
    print("--- the list of a repeat")
    d = Desk(tmp, "list", OLD, NEW, "android llama.cpp m/anchor short-chat file=k.gguf",
             "android llama.cpp m/anchor short-chat file=k.gguf engine-build=b2 beside=b2")
    d.pair(0, 0.9)
    with mock.patch.object(dj, "ROOT", d.root):
        x = d.due(1)[0]
        _, one = rm.list_text(dj, d.schedule, d.dev, [x])
        _, two = rm.list_text(dj, d.schedule, d.dev, [x._replace(nights=2)])
        same = x._replace(old=d_line(d, 2), new=d_line(d, 3))
        text, three = rm.list_text(dj, d.schedule, d.dev, [same, x._replace(catalog="models/x.json")])
    ok(one[1:] == [NEW, OLD] and two[1:] == [OLD, NEW] and one[0].startswith("android llama.cpp m/anchor"),
       f"the lines stand in the other order than the night before, byte for byte, after the anchor row ({one[1:]})")
    ok(len(three) == 4 and three[0] == same.old and "mac" not in text, f"a line of the anchor's own cell takes its place, no cell stands twice ({three})")
    path = os.path.join(tmp, "repeat-2099-01-07-p.cells")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    native = "native-benchmark-1024x256"

    def pair(runtime, model, task, more="", backend="cpu"):
        old = f"android {runtime} m/{model} {task} backend={backend}{more} file={model}.x"
        return x._replace(old=old, new=f"{old} engine-build=v9.1.0 beside=v9.1.0", catalog=None, nights=0)
    many = [pair("litert-lm", "a", "short-chat"), pair("litert-lm", "a", native), pair("litert-lm", "a", "native-benchmark-4096x256"), pair("litert-lm", "b", native, " runs=4"),
            pair("litert-lm", "c", native, " regime=warm", "gpu"), pair("litert-lm", "c", native, " regime=warm"), pair("llama.cpp", "d", native), x._replace(old=None, new=pair("litert-lm", "e", native).old)]
    with mock.patch.object(dj, "ROOT", d.root):
        alone, both = ([ln for ln in rm.list_text(dj, d.schedule, d.dev, chosen)[1][1:] if "runs=" in ln] for chosen in (many[2:], many))
        with mock.patch.object(dj.phone_runner(), "TWO_PASS", False):
            before = [ln.split()[3] for ln in rm.list_text(dj, d.schedule, d.dev, many)[1][1:] if ln.endswith("runs=4")]
    made = [[rm.one_launch_more(line) for line in (many[n].old, many[n].new)] for n in (1, 2, 5)]
    ok(both == [*made[0], many[3].old, many[3].new, *made[2]] and alone == [*made[1], many[3].old, many[3].new, *made[2]],
       f"in every list the launch that builds a cache has one in its place, on both sides: the first pair of a file in the engine's own benchmark, a warm one on the CPU too ({both})")
    ok(before == ["short-chat"] * 2 + [native] * 2, f"and the first text pair, where the runner does not count a second pass and makes none itself ({before})")
    ok(rm.is_list(path) and not rm.is_list("retake-2099-01-07-p.cells") and rm.is_campaign("results/raw/2099-01-07-dashboard-v1-s26-repeat-android")
       and rm.is_campaign("2099-01-07-dashboard-v1-s26-repeat-anchor-android") and not rm.is_campaign("2099-01-07-dashboard-v1-s26-t-android"),
       "a repeat's list and campaign are known by their names")


def wanted_cases(tmp):
    """The pairs of a new version that the phone's week had no place for: first of all, from their first night on."""
    print("--- wanted pairs of a new version")
    week = "matrices/week.cells"
    pinned = "android litert-lm m/{} short-chat backend=cpu file={}.litertlm"
    beside = pinned + " engine-build=v9.1.0 beside=v9.1.0"
    d, there, said = Desk(tmp, "wanted"), [], []

    def road(rows):
        """The module that keeps the file, with these pairs of the phone in it (an exception: a file that cannot be read)."""
        def wanted(top, phone, day):
            there.append((top, phone, day))
            if isinstance(rows, Exception):
                raise rows
            return [m if isinstance(m, dict) else {"phone": phone, "release": "v9.1.0", "until": "2099-01-20", "cells": week, "pinned": pinned.format(m, m),
                                                   "beside": beside.format(m, m), "why": "no time"} for m in rows]
        return mock.patch.dict(sys.modules, {"release_road": types.SimpleNamespace(wanted=wanted)})

    def ran(m, day, decode, n=3):
        """One night of the pair of model m/<m>, whose new version has this share of the pinned one's decode."""
        at = (d.night + datetime.timedelta(days=day)).astimezone()
        path = os.path.join(d.root, "pair.cells")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(pinned.format(m, m) + "\n")
        c, camp = rm.load_cells(path)[0], f"{at:%F}-dashboard-v1-p-repeat-android"
        d.rows += rows_for(c, d.dev["identifier"], camp, at, "v9.0.0", 100, 500, spread=0.002)
        d.rows += rows_for(c, d.dev["identifier"], camp, at + datetime.timedelta(minutes=1), "v9.1.0", 100 * decode, 500, n=n, tag="v9.1.0", spread=0.002)
        d.admitted[f"results/raw/{camp}"] = True

    def due(day, rows, **k):
        with road(rows), mock.patch.object(dj, "ROOT", d.root), mock.patch.object(dj, "log", said.append):
            return rm.due(dj, d.schedule, "p", d.dev, d.night + datetime.timedelta(days=day), d.rows, d.admitted, **k)

    def enough(day, m):
        with mock.patch.object(dj, "ROOT", d.root):
            return rm.enough(dj, d.schedule, "p", d.dev, pinned.format(m, m), beside.format(m, m), d.night + datetime.timedelta(days=day), d.rows, d.admitted)

    def short(dues):
        return [(x.new.split()[2], x.nights, x.why, x.wanted) for x in dues]
    d.pair(0, 0.8)
    got = short(due(1, ["y", "z"]))
    ok(got == [("m/y", 0, "no night yet", True), ("m/z", 0, "no night yet", True), ("m/a", 1, "decode -20.0 %", False)],
       f"a wanted pair goes before every repeat, the first wanted first ({got})")
    ok(there[-1] == (d.root, "p", datetime.date(2099, 1, 7)) and not enough(1, "y"), f"the file is asked for the phone and the day; a pair without a night has not enough ({there[-1]})")
    text, lines = "", []
    with mock.patch.object(dj, "ROOT", d.root):
        text, lines = rm.list_text(dj, d.schedule, d.dev, due(1, ["y"])[:1])
    ok(lines[1:] == [pinned.format("y", "y"), beside.format("y", "y")] and "# night 1 of" in text, f"its first night has the pinned line first, as a weekly list ({lines[1:]})")
    ran("y", 1, 0.9)
    ran("z", 1, 1.0)
    got = short(due(2, ["y", "z"]))
    ok(got == [("m/y", 1, "decode -10.0 %", True), ("m/a", 1, "decode -20.0 %", False)] and [enough(2, m) for m in "yz"] == [False, True],
       f"after a night that counts the rule for repeats holds: a wanted pair that moved stands before the rows of the week that did, one that did not has enough ({got})")
    ran("y", 2, 0.9)
    ok("m/y" not in [x[0] for x in short(due(3, ["y"]))] and enough(3, "y") and not enough(1, "y"), "two nights that say the same are enough; nights after the time asked about are not seen")
    for day in (1, 2):
        ran("x", day, 1.0, n=2)
    got = [short(due(3, ["x"]))[0], enough(3, "x")]
    ran("x", 3, 1.0, n=2)
    got += [[x[0] for x in short(due(4, ["x"]))], enough(4, "x")]
    ok(got == [("m/x", 2, "no night of it counts yet", True), False, ["m/a"], True], f"nights with too few counted runs are not enough, but the third is the last ({got})")
    ran("w", 1, 0.9)
    for day in (2, 3):
        ran("w", day, 0.9, n=2)
    ok([enough(day, "w") for day in (2, 3)] == [False, True], "one night that moved and two with too few counted runs: no fourth night, so it has enough")
    tried = [dict(x._asdict(), tries=[{"nights": x.nights, "ok": False}] * rm.TRIES) for x in due(1, ["v"])]
    got = list(rm.open_ones({"rows": {x["id"]: x for x in tried}}, due(1, ["v"]))[1].values())
    ok(len(got) == 2 and "no more are made" in got[0] and "left to the weekly run" in got[1], f"a wanted pair that gave no number is not left to a weekly run that never has it ({got})")
    before = len(said)
    got = [short(due(1, rows)) for rows in (["a"], [], OSError("gone"), ValueError("line 3"))]
    ok(got[0] == got[1] == got[2] == got[3] == [("m/a", 1, "decode -20.0 %", False)] and len(said) == before + 2 and "line 3" in said[-1],
       f"a pair that a weekly list has by now is that list's row; without a readable file the rest stands, and the log says so ({got}; {said[before:]})")
    before, bad = len(said), []
    got = short(due(1, ["v", {"cells": week, "pinned": "android litert-lm", "beside": "no such row"}, {"cells": week}, "u"], bad=bad))
    ok([x[0] for x in got] == ["m/v", "m/u", "m/a"] and len(bad) == 2 and "wanted pair 2 (no such row) cannot be read" in bad[0] and "wanted pair 3" in bad[1]
       and len(said) == before + 2, f"a pair that cannot be read costs no other one and is named ({got}; {bad})")
    with mock.patch.dict(sys.modules, {"release_road": None}), mock.patch.object(dj, "ROOT", d.root), mock.patch.object(dj, "log", said.append):
        got = short(rm.due(dj, d.schedule, "p", d.dev, d.night + datetime.timedelta(days=1), d.rows, d.admitted, bad=bad))
    ok([x[0] for x in got] == ["m/a"] and len(bad) == 2 and len(said) == before + 2, f"a checkout without the list has no wanted pairs, and says nothing of it ({got}; {said[before + 2:]})")
    def names_them(top, phone, day, bad=None):
        bad.append("WANTED-x.tsv, line 3: 5 columns, not 7")
        return [{"cells": week, "pinned": pinned.format("v", "v"), "beside": beside.format("v", "v")}]
    before, bad = len(said), []
    with mock.patch.dict(sys.modules, {"release_road": types.SimpleNamespace(wanted=names_them)}), mock.patch.object(dj, "ROOT", d.root), \
            mock.patch.object(dj, "log", said.append):
        got = short(rm.due(dj, d.schedule, "p", d.dev, d.night + datetime.timedelta(days=1), d.rows, d.admitted, bad=bad))
    ok([x[0] for x in got] == ["m/v", "m/a"] and bad == ["the list of the wanted pairs: WANTED-x.tsv, line 3: 5 columns, not 7"] and len(said) == before + 1,
       f"a line of the file that its reader could not read is named too, and costs no other pair ({got}; {bad})")
    before = len(there)
    with road(["y"]), mock.patch.object(dj, "ROOT", d.root):
        rm._OWED.clear()
        with mock.patch.object(rm, "minutes_on", lambda dj: 60), mock.patch.object(dj, "load_rows", lambda: d.rows), mock.patch.object(dj, "load_admission", lambda: d.admitted):
            got = rm.owed(dj, d.schedule, "p", dict(d.dev, first_when_due=True), (d.night + datetime.timedelta(days=0, hours=12)).date(), [])
    ok(got == {week: {"v9.1.0"}} and len(there) == before, f"a wanted pair is in no weekly list: it does not move the week's order ({got})")


def order_cases(tmp):
    """The week's order (dashboard_job.release_first) with a list that owes a second night: first in the next week, with the switch
    on and on a phone with `first_when_due` only, and the night that settles it counts among the week's nights for such lists."""
    print("--- a list that owes a second night in the order of a week")
    d, week, more = Desk(tmp, "owed"), "matrices/week.cells", "matrices/more.cells"
    d.write(more, "android litert-lm m/z short-chat backend=cpu file=z.litertlm")
    d.dev.update(extra_cells=[{"cells": more, "tag": "m"}, {"cells": week, "tag": "w"}], first_when_due=True)
    switch = os.path.join(d.root, "switch.json")
    asked = []

    def first(day, minutes=60, fresh=True):
        """What goes first in the night `day` nights after the first measurement, every session of the list having had records of the release."""
        with open(switch, "w", encoding="utf-8") as fh:
            json.dump({"repeat_minutes": minutes}, fh)
        if fresh:
            rm._OWED.clear()
        now = (d.night + datetime.timedelta(days=day)).astimezone()
        ended = {}
        for r in d.rows:
            ended[r["campaign"]] = max(ended.get(r["campaign"], changed.moment(r["timestamp"])), changed.moment(r["timestamp"]))
        load = lambda path=None: asked.append(1) or [dict(r) for r in d.rows]  # noqa: E731
        with mock.patch.multiple(dj, ROOT=d.root, LOG_DIR=d.root, SWITCH=switch, load_rows=load, load_admission=lambda: dict(d.admitted)), \
                mock.patch.object(dj, "long_lists", lambda *a: {}):
            return list(dj.release_first(d.schedule, d.dev, [more, week], sorted(((t, c) for c, t in ended.items()), reverse=True), {c: week for c in ended},
                                         {c: {"releases": ["v9.1.0"]} for c in ended}, dj.week_start(now), now).first)
    d.pair(0, 0.9)
    got = [first(0), first(7), first(7, minutes=0)]
    d.pair(7, 0.9)
    got += [first(7), first(8)]
    ok(got == [[], [week], [], [week], []],
       f"a list with a change on one night goes first until its second night, and never with the switch off ({got})")
    d.dev["first_when_due"] = False
    before, got = len(asked), first(7)
    ok(got == [] and len(asked) == before, f"a phone without `first_when_due` keeps its week's order, and nothing is read for it ({got})")
    d.dev["first_when_due"] = True
    with open(dj.SCHEDULE, encoding="utf-8") as fh:
        got = {k: v.get("first_when_due") for k, v in json.load(fh)["devices"].items() if v["platform"] == "android"}
    ok(got == {"s26": True, "pixel8a": False, "pixel11pro": True}, f"a list that is due comes first on the Galaxy S26 and the Pixel 11 Pro, not on the Pixel 8a ({got})")
    before = len(asked)
    first(9), first(9, fresh=False), first(9, fresh=False)
    ok(len(asked) - before <= 3, f"the summary is read once a night of the week, however often the order is asked ({len(asked) - before})")
    with mock.patch.object(rm, "due", side_effect=RuntimeError("boom")):
        broken = first(7)
    ok(broken == [], f"a fault in what is due leaves the week's order as it is without repeats ({broken})")
    monday = dj.week_start((d.night + datetime.timedelta(days=7)).astimezone())
    ran = [(monday + datetime.timedelta(days=i, hours=27), f"c{i}") for i in range(3)]
    with mock.patch.object(rm, "owed", lambda *a: {week: {"v9.1.0"}}), mock.patch.object(dj, "ROOT", d.root):
        got = [list(dj.release_first(d.schedule, d.dev, [more, week], ran[n - 1::-1], {c: week for _, c in ran}, {c: {"releases": ["v9.1.0"]} for _, c in ran},
                                     monday, monday + datetime.timedelta(days=3, hours=26)).first) for n in (2, 3)]
    ok(got == [[week], []], f"the nights that a list went first for what is due count among the week's {dj.RELEASE_NIGHTS} while another list waits ({got})")
    # the nights of its pairs alone are among a release's first ones, whichever lists ran in them
    noted, turns = Desk(tmp, "order-first-nights", f"# beside twins (2099-01-05): each line with beside=v9.1.0 runs the v9.1.0 release", OLD, NEW), []
    for had in ({}, {monday.date(): True}, {monday.date(): True, monday.date() + datetime.timedelta(days=1): True}):
        with mock.patch.object(rm, "first_nights", lambda *a, had=had: {"v9.1.0": had} if had else {}), mock.patch.object(rm, "owed", lambda *a: {}), \
                mock.patch.object(dj, "ROOT", noted.root):
            turns.append(list(dj.release_first(noted.schedule, noted.dev, ["matrices/week.cells"], [], {}, {}, monday, monday + datetime.timedelta(days=2, hours=26)).due))
    ok(turns == [["v9.1.0"], ["v9.1.0"], []], f"two nights of its pairs alone are a release's first nights: the one after them is a list's ({turns})")
    before = len(asked)
    first(9, minutes=0)
    ok(len(asked) == before, "with the switch off the order reads nothing")
    ok(dj.owes_release(d.schedule, "p", d.dev, week, ["v9.1.0"], None, due=["v9.1.0"]) == {"v9.1.0"}, "what is due counts though the list has numbers of that release")


def d_line(d, i):
    with open(os.path.join(d.root, "matrices/week.cells"), encoding="utf-8") as fh:
        return fh.read().split("\n")[i]


def room_cases(tmp):
    """A repeat makes no room for itself on the phone, and a run of the week may take the room of its copies."""
    print("--- the room on the phone")
    nb, now = jobtest.NightBench(tmp, dj, "repeat-room"), datetime.datetime(2099, 1, 7, 7, 30)
    x = nb.cells("y", ("m/y1", 1.0))
    mine = os.path.join(nb.base, "repeat-2099-01-07-nb.cells")
    shutil.copy(x, mine)
    nb.stage(nb.anchors, nb.a, nb.b)
    nb.phone.put("other.litertlm", nb.blob("other", 5.0))      # a copy no run of the week uses
    nb.phone.gb = 14.9      # 0.5 GB free, too little for the list
    args = argparse.Namespace(cells=mine, skip_tonight=set(), part_entry=None, week_left=None, rerun_files={}, repeat={}, one_part=True)
    with nb.on(now):
        phone = dj.PhoneNow(nb.dev)
        got = {kind: dj.part_state(nb.schedule, "nb", nb.dev, args, {}, dj.Part(mine, 0.0, "repeat", kind), phone=phone, now=now)
               for kind in (dj.REPEAT, dj.WHOLE)}
    ok(got[dj.REPEAT].word == dj.NO_SPACE and not got[dj.REPEAT].drops and got[dj.WHOLE].drops,
       f"nothing on the phone goes for a repeat ({got[dj.REPEAT].word}; any other run would drop {got[dj.WHOLE].drops})")
    with nb.on(now), dj.repeat_moved.state(dj, "nb") as mine_:
        mine_["brought"] = ["m_a1_a1.litertlm"]     # a repeat's; the open run `a` lists the same file
    with nb.on(now):
        said = {}
        for name, f, kind in (("b", nb.b, dj.HALF), ("a", nb.a, dj.HALF), ("repeat", mine, dj.REPEAT)):
            nb.phone.gb = sum(f[0] for f in nb.phone.files.values()) / 1024 / 1e6 + 0.5
            said[name] = dj.part_state(nb.schedule, "nb", nb.dev, args, {}, dj.Part(f, 0.0, name, kind), phone=dj.PhoneNow(nb.dev), now=now).drops
        nb.stage(nb.x)      # a run that the week has done: its copy would do too
        nb.phone.gb = sum(f[0] for f in nb.phone.files.values()) / 1024 / 1e6 + 0.5
        send = dj.evening_next(nb.schedule, "nb", nb.dev, [(dj.Part(nb.b, 0.0, "b", dj.HALF), 0.0)], ([nb.x], [nb.a, nb.b]), dj.NightBuilds(True, now),
                               dj.PhoneNow(nb.dev), now, now + datetime.timedelta(hours=5), now=now)[0]
        dj.repeat_moved.claimed(dj, "nb", {"m_a1_a1.litertlm"})
        after = dj.repeat_moved.brought(dj, "nb")
    ok(said["b"][:1] == ["m_a1_a1.litertlm"] and "m_a1_a1.litertlm" not in said["a"] and said["repeat"] == ["m_a1_a1.litertlm"]
       and send and send.drops == ["m_a1_a1.litertlm"] and not after,
       f"what a repeat brought goes first for any other run, though an open run lists the file, never for the run that needs it; a run of the "
       f"week that needs it owns it ({said}; evening {send and send.drops}; {after})")
    with nb.on(now):
        week = ([], [nb.a, nb.b])       # both runs are open, neither expected tonight
        got = {}
        for kind in (dj.REPEAT, dj.EXTRA):
            send, words, *_ = dj.evening_next(nb.schedule, "nb", nb.dev, [(dj.Part(mine, 0.0, "repeat", kind), 0.0)], week, dj.NightBuilds(True, now),
                                              dj.PhoneNow(nb.dev), now, now + datetime.timedelta(hours=5), now=now)
            got[kind] = send and (send.copy is not None, send.drops)
    ok(got[dj.REPEAT] is None and got[dj.EXTRA], f"the evening takes no copy an open run of the week needs for a repeat's files ({got})")
    with nb.on(now):
        dj.save_sent_ahead("nb", {"night": dj.night_of(now), "key": "nb", "sent": [{"cells": mine, "bases": ["m_y1_y1.litertlm"]}], "short": []})
        kept = [dj.kept_models(nb.schedule, "nb", nb.dev, args, dj.Part(f, 0.0, "x", kind), (), now)
                for f, kind in ((nb.b, dj.HALF), (mine, dj.REPEAT))]
        ahead = dj.sent_ahead("nb", now)
    ok(ahead and "m_y1_y1.litertlm" not in kept[0] and "m_y1_y1.litertlm" in kept[1], f"a run of the week may take the room of a repeat's copies ({ahead})")


    part = lambda f, kind: dj.Part(f, 0.0, "x", kind)  # noqa: E731
    runs = [(part(nb.a, dj.HALF), 10 * 3600.0), (part(nb.b, dj.HALF), 600.0), (part(mine, dj.REPEAT), 1800.0)]
    with nb.on(now):
        plan = [p.cells for p in dj.night_plan(runs, nb.dev, now.replace(hour=2, minute=0))]
        in_all = dj.night_seconds([(part(nb.a, dj.HALF), 3000.0, 2000.0), (part(nb.b, dj.HALF), 700.0, 600.0), (part(mine, dj.REPEAT), 1800.0, 900.0)],
                                  [part(nb.a, dj.HALF), part(nb.b, dj.HALF), part(mine, dj.REPEAT)])
    ok(plan == [nb.b, mine], f"a run too long for the night leaves its hours to the next one and to the repeat ({plan})")
    ok(in_all == 3000 + 600 + 1800, f"the week's runs of a night share one anchor phase, a repeat has its own ({in_all})")

    # every file is there, and two runs lack room: each has a turn that only makes room. b fits in no case, so what a repeat left of its model may go
    nb = jobtest.NightBench(tmp, dj, "repeat-two-rooms")
    nb.stage(nb.anchors, nb.a, nb.b, nb.x)
    left = {"old.litertlm": 5.0, "m_b1_b1.litertlm_x_mldrift_weight_cache.bin": 2.0}
    for name, gb in left.items():
        nb.phone.put(name, nb.blob(name, gb))
    nb.phone.gb = sum(f[0] for f in nb.phone.files.values()) / 1024 / 1e6 + 4
    now, needs = now.replace(hour=20, minute=31), {nb.a: 5.0, nb.b: 50.0, nb.x: 5.0}
    with nb.on(now), dj.repeat_moved.state(dj, "nb") as mine_:
        mine_["brought"] = sorted(left)
    code, sent, _ = nb.evening(now, plan=[dj.Part(nb.a, 0.0, "a", dj.HALF), dj.Part(nb.b, 0.0, "b", dj.HALF), dj.Part(nb.x, 0.0, "x", dj.EXTRA)],
                               part_takes=lambda schedule, dev, p, *a, **k: (0.0, needs[p.cells], "made up"))
    there = {nb.phone.name(x) for x in nb.phone.files}
    ok(code == 0 and not sent and not there & set(left) and "now: a, x" in nb.said.getvalue(),
       f"the evening makes room for one run after another, where both have their files ({code}; {sorted(there & set(left))} left)")


def whole_pair_cases(tmp):
    """A pair of two versions is measured with both its lines or not at all: without the new one its night would tell nothing."""
    print("--- no pair without its new line")
    nb, now = jobtest.NightBench(tmp, dj, "repeat-whole"), datetime.datetime(2099, 1, 7, 7, 30)
    x, build = nb.cells("y", ("m/y1", 1.0)), "litert-lm/v9.1.0"
    mine = os.path.join(nb.base, "repeat-2099-01-07-nb.cells")
    with open(x, encoding="utf-8") as fh:
        rows = [ln.rstrip("\n") for ln in fh if ln.strip() and not ln.startswith("#")]
    with open(mine, "w", encoding="utf-8") as fh:
        fh.write("".join(f"{ln}\n{ln} engine-build=v9.1.0 beside=v9.1.0\n" for ln in rows))
    nb.stage(nb.anchors, x)
    args = dict(cells=mine, skip_tonight=set(), part_entry=None, week_left=None, rerun_files={}, repeat={}, one_part=True)
    there, spent = {"side_build_missing": {}, "beside_missing": {}}, {"litert-lm/v9.0.9": {"over": 1900}}

    def ask(kind=dj.REPEAT, info=there, **more):
        st = dj.part_state(nb.schedule, "nb", nb.dev, argparse.Namespace(**args, **more), info, dj.Part(mine, 0.0, "x", kind), phone=dj.PhoneNow(nb.dev), now=now)
        return st.word, st.why, st.no_room
    with nb.on(now):
        used = sum(f[0] for f in nb.phone.files.values()) / 1024 / 1e6
        nb.phone.gb = 200.0
        got = {"well": ask(), "spent": ask(beside_used=spent), "sick": ask(beside_out={build: {"cause": "crashed", "exit": "139", "since": "2099-01-05"}}),
               "gone": ask(info=dict(there, beside_missing={mine: {build: ""}})), "week's": ask(kind=dj.WHOLE, beside_used=spent)}
        room = []
        for gb in range(2, 60):         # free space at which the pinned line alone has room for its cache
            nb.phone.gb = used + gb / 10
            room.append([ask(kind)[0] == dj.RUNS and not ask(kind)[2] for kind in (dj.EXTRA, dj.REPEAT)] + [ask(dj.EXTRA)[0] == dj.RUNS, ask()[0] == dj.RUNS])
        # the same in the evening: neither the build nor the room for its caches is left out of such a list
        said = {}
        for name, kind in (("pairs", dj.REPEAT), ("first", dj.FIRST), ("week's", dj.EXTRA)):
            nb.phone.gb, builds = 200.0, dj.NightBuilds(True, now, {build: {}})
            send, words, plan, _ = dj.evening_next(nb.schedule, "nb", nb.dev, [(dj.Part(mine, 0.0, "x", kind), 0.0)], None, builds, dj.PhoneNow(nb.dev),
                                                   now.replace(hour=2), now.replace(hour=5), now=now.replace(hour=1))
            said[name] = ("left out for what it did before" in words.get("x", ""), bool(plan))
    ok(got["well"][0] == got["week's"][0] == dj.RUNS and all(got[n][0] == dj.NO_BUILD for n in ("spent", "sick", "gone")),
       f"whole: a list of pairs does not start without a line beside, one of the week does ({got})")
    ok("beside v9.1.0: the 30 minutes a night has" in got["spent"][1] and "since 2099-01-05" in got["sick"][1] and "not on the phone" in got["gone"][1], "whole: the reason names the version")
    bare = [r for r in room if r[2] and not r[0]]
    ok(bare and not any(r[3] for r in bare) and all(r[1] == r[3] for r in room) and any(r[3] for r in room),
       f"whole: nor does it where only the caches of the new line have no room ({len(bare)} of {len(room)} sizes)")
    ok(said == {"pairs": (True, False), "first": (True, False), "week's": (False, True)}, f"whole: the evening sends nothing for it then ({said})")

    # by night: no try is lost, the pairs wait and the ledger says why
    tree = jobtest.released_tree(tmp, "whole-released")[0]
    free, phone = PHONES["pixel11pro"]
    night = SUNDAY + datetime.timedelta(days=3, hours=2)

    def bench(name):
        w = RepeatWeek(tmp, "whole-" + name, "pixel11pro", free, phone, tree, change=few_moved)
        at = SUNDAY + datetime.timedelta(days=2, hours=2)
        for i, (f, tag) in enumerate(w.tags.items()):
            w.done[dj.campaign_rel(f"2099-01-06-dashboard-v1-pixel11pro-{tag}", "android")] = (f, at + datetime.timedelta(minutes=i))
            with w.week_on(at):
                w.held(f)
        w.measure(next(f for f, tag in w.tags.items() if tag == "t"), "2099-01-06-dashboard-v1-pixel11pro-t-android", at)
        return w

    def rows_of(w):
        with w.week_on(night), rm.state(dj, "pixel11pro", write=False) as mine:
            return list(mine["rows"].values())
    w = bench("spent")
    with mock.patch.object(dj, "beside_used", lambda key, now=None: spent):
        w.a_night(night)
    line, kept = w.said_of()[-1]["reason"], rows_of(w)
    ok(not w.repeats and "nothing run" in line and "the 30 minutes a night has for newer releases were used up" in line
       and kept and all(e["waits"] == ["2099-01-07"] and not e["tries"] for e in kept), f"whole: used up before the sitting: none is made, and the line says why ({line[:240]}; {kept[:1]})")
    got = {}
    for name in ("fault", "way"):
        w = bench("half-" + name)
        why = "" if name == "fault" else "the 30 minutes a night has for newer releases were used up"
        with mock.patch.object(rm, "sit", lambda dj_, schedule, key, dev, args, chosen, *a, why=why: (
                dj.EXIT_ABORTED, "records for only 1 of 2 rows", "x", True, True, False, {d.id: why for d in chosen} if why else {})):
            for day in range(rm.TRIES):
                w.a_night(night + datetime.timedelta(days=day))
        got[name] = " | ".join(r["reason"] for r in w.said_of()), [len(e["tries"]) for e in rows_of(w) if e["tries"]], [len(e["waits"]) for e in rows_of(w)]
    ok(f"ended {rm.TRIES} times without a number" in got["fault"][0] and got["fault"][1] and "without a number" not in got["way"][0] and not got["way"][1]
       and "stopped without a fault of theirs and wait: the 30 minutes" in got["way"][0] and max(got["way"][2]) == rm.TRIES,
       f"whole: used up in the middle of it: that is no try of the pair ({got})")
    d = Desk(tmp, "whole-way")
    d.pair(0, 0.8)
    dues = d.due()
    left = "CELL_LEFT_OUT litert-lm-cpu m/a short-chat beside=v9.1.0 cause={} launches=1 build=v9.1.0"
    with mock.patch.object(dj, "read_session_json", lambda path: {"skipped": [left.format(path), left.format(path).replace("m/a", "m/b")]}):
        got = [rm.gave_way(dj, [cause], dues) for cause in ("budget-spent", "no-room", "crashed")]
    ok([len(x) for x in got] == [1, 1, 0] and list(got[0]) == [dues[0].id], f"whole: what the new version did itself is a try ({got})")


# ---------------------------------------------------------------- nights and weeks

class RepeatWeek(jobtest.WeekBench):
    """WeekBench whose runs leave measurements: three counted runs a line, `change(cell, night)` the newer release's share of the
    pinned one's speeds (decode, prefill). `switch`: repeat_minutes. The clock is the week's; a repeat takes what the job reckons
    for it, times `slow`. pins: {runtime: the version its pinned line runs}."""

    def __init__(self, tmp, name, key, free, there, tree=ROOT, switch=60, change=None, slow=1.0, first=0):
        self.rows, self.repeats, self.lines_of, self.change, self.slow = [], [], {}, change or (lambda c, n: (0.9, 1.0)), slow
        with open(os.path.join(ROOT, "android", "engine-pins.json"), encoding="utf-8") as fh:
            self.pins = json.load(fh)["android_pins"]
        self.lost, self.over_firing, self.envs = False, [], []
        self.switch = os.path.join(tmp, f"switch-{name}.json")
        with open(self.switch, "w", encoding="utf-8") as fh:
            json.dump({"repeat_minutes": switch, "first_night_minutes": first}, fh)
        super().__init__(tmp, dj, key, name, free, there, tree)
        self.expected = []

    def week_on(self, now, **patches):
        stack = super().week_on(now, **{"SWITCH": self.switch, "LOG_DIR": self.base, **patches})
        bare, rows = dj.load_rows(), self.rows
        stack.enter_context(mock.patch.object(dj, "load_rows", lambda path=None: [
            dict(dict.fromkeys(COLUMNS, ""), **r) for r in bare] + [dict(r) for r in rows]))
        # the measurements have no files here: a phone whose system stays the same (due_cases has the others)
        stack.enter_context(mock.patch.object(rm, "system_of", lambda dj, rows: ("16", "2099-01-01")))
        return stack

    def run(self, cells, platform, camp, env, timeout_s, dry, ddp=None, watch=None, hold=None):
        mine, begin = rm.is_list(cells), self.clock.now()
        if mine:
            stages = dj.hold_eta.plan_stages([("matrix", cells, "repeat")], self.dev, self.key, self.lengths)
            s = dj.hold_eta.Sitting(stages, self.lengths)
            need = (s.start_length(stages[0]) + rm.longer_rests(dj, os.path.join(self.base, cells))) * self.slow
            self.need[cells] = min(need, timeout_s)
        rc = super().run(cells, platform, camp, env, timeout_s, dry, ddp, watch, hold)
        name = re.sub(r"\d{4}-\d\d-\d\d", f"{begin:%F}", dj.campaign_rel(camp, platform), count=1)
        if mine:
            # WeekBench took it for a retake; a run that is stopped by its limit has no numbers
            self.took.pop("retake")
            cut = need > timeout_s
            open_ = rm.week_open(dj, self.schedule, self.key, self.dev, begin)
            if open_ and f"{begin:%H:%M}" < "05:30" < f"{self.clock.now():%H:%M}":
                self.over_firing.append(f"{begin:%a %H:%M}")
            self.repeats.append((begin, self.clock.now(), env.get("GATE_RETRY"), cut,
                                 [p.path for p in dj.part_copies(cells, self.dev) if p.path not in self.phone.files]))
            rc = 124 if cut else rc
        if cells != self.schedule["anchors"] and rc == 0 and not (mine and self.lost):
            self.measure(cells, os.path.basename(name), begin)
        return rc

    def measure(self, cells, camp, begin):
        path, built = os.path.join(self.base, cells), set()
        night = begin.date()
        for c in rm.load_cells(path):
            if c["platform"] != "android" or c["exclude"] or self.key in c["exclude_on"]:
                continue
            tag = c["opts"].get("beside")
            decode, prefill = self.change(c, night) if tag else (1.0, 1.0)
            got = rows_for(c, self.dev["identifier"], camp, begin.astimezone(), tag or self.pins.get(c["runtime"], "v1"),
                           100 * decode, 500 * prefill, int(c["opts"].get("runs", 3)), tag=tag)
            cache = (tag, c.get("base_arm"), c["model_id"], c["opts"].get("file"))
            if tag and c["runtime"] == "litert-lm" and cache not in built and c["task"].startswith("native-") and (
                    c["opts"].get("regime") != "warm" or c["opts"]["backend"] == "cpu"):
                built.add(cache)
                got[0]["first_ever"] = "True"       # in every list its first run builds the engine's cache and does not count
            self.rows += got

    def land(self, tree, day):
        """The lists of `tree` from now on, their new lines dated `day`: what a push to main brings the checkout before its next firing."""
        link, lists = os.path.join(self.base, "matrices"), os.path.join(self.base, "matrices-landed")
        shutil.rmtree(lists, ignore_errors=True)
        shutil.copytree(os.path.join(tree, "matrices"), lists)
        for path in glob.glob(os.path.join(lists, "*.cells")):
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.replace("2099-01-04", f"{day:%F}"))       # the day of jobtest.released_tree
        os.remove(link)
        os.symlink(lists, link)
        self.known.clear()      # what the lists before said (told_once)

    def seven(self, sunday, days, land=None, tree=None):
        """`days` evenings and nights from the evening of `sunday`; before the evening of day `land` the lists of `tree` come."""
        self.last, self.expected = {}, []
        for n in range(days):
            day = sunday + datetime.timedelta(days=n)
            if n == land:
                self.land(tree, day)
            self.an_evening(day.replace(hour=20, minute=30))
            for at in ((2, 0), (5, 30)):
                now = day + datetime.timedelta(days=1, hours=at[0], minutes=at[1])
                if n == 0 and at == (2, 0) or self.clock.at < now:
                    self.a_night(now)

    def nights_of(self):
        """{(arm, model, task, context, file): the starts of the nights that measured a release beside the pin}."""
        out = {}
        for r in self.rows:
            if "__beside" in r["source"]:
                out.setdefault((r["runtime"], r["model_id"], r["task"], r["context_tokens"], r["model_file"]), {}).setdefault(
                    r["campaign"], changed.moment(r["timestamp"]))
        firsts = {}
        for cell, starts in out.items():
            starts = sorted(starts.values())
            firsts[cell] = list(dict(zip(reversed(changed.nights(starts)), reversed(starts))).values())[::-1]
        return firsts

    def said_of(self, what="repeat"):
        return [r for r in self.ledger if r["device"].startswith(what)]


PHONES = {"s26": (86.2, ("t",)), "pixel8a": (42.0, ("t",)), "pixel11pro": (230.0, ("t",))}
SUNDAY = datetime.datetime(2099, 1, 4)
TEXT = ("t", "a", "a1", "a2", "b1", "b2",       # the tags of the text lists; a phone has the lists a and b whole, in two halves, or
        "qwen06", "qwen17", "e2b", "qwen4b-short", "qwen4b-long")       # with one model in each


def weekly(w):
    """When each run of the week was made, by its tag."""
    return {tag: [(a, b) for a, b, _ in runs] for tag, runs in w.took.items() if tag != "retake"}


def hours(w, landed, night):
    """The hours from `landed` to the night `night` (1: the second) of every pair that has one, sorted."""
    return sorted((n[night].astimezone().replace(tzinfo=None) - landed).total_seconds() / 3600
                  for n in w.nights_of().values() if len(n) > night)


PRUNE = dj.android_prune        # the simulated phone has one that does nothing


def wanted_night_cases(tmp):
    """Evenings and nights of a phone whose week is done, with a wanted pair: it comes before what moved, until a night of it counts."""
    print("--- the nights of a wanted pair")
    tree, _ = jobtest.released_tree(tmp, "wanted-released")
    free, there = PHONES["pixel11pro"]
    asked, pairs = [], []

    def wanted(top, phone, day):
        asked.append(phone)
        return pairs
    first = SUNDAY + datetime.timedelta(days=3, hours=2)
    # Leave room for the wanted pair at the simulated launch lengths, including the anchor.
    for switch in (120, 0):
        w = RepeatWeek(tmp, f"wanted-{switch}", "pixel11pro", free, there, tree, change=few_moved, switch=switch)
        with w.week_on(first):
            lines = rm.lines_of(dj, w.schedule, w.dev)
        beside = [(c, line) for _, _, c, line in lines if c["opts"].get("beside")]
        have, builds = {rm.slot(c) for c, _ in beside}, {c["base_arm"]: c["opts"]["engine-build"] for c, _ in beside}
        path, c, pinned = next((path, c, line) for path, _, c, line in lines if c["arm"] in builds and rm.slot(c) not in have and not c["anchor"]
                               and c["task"] == "short-chat")
        pairs[:] = [{"cells": path, "pinned": pinned, "beside": f"{pinned} engine-build={builds[c['arm']]} beside=v99.0.0"}]
        # The chosen short chat needs a repeat even if the list order changes which model comes first.
        wanted_slot = rm.slot(c)
        w.change = lambda cell, night: (0.88, 1.0) if rm.slot(cell) == wanted_slot else few_moved(cell, night)
        at = SUNDAY + datetime.timedelta(days=2, hours=2)
        for i, (f, tag) in enumerate(w.tags.items()):
            w.done[dj.campaign_rel(f"2099-01-06-dashboard-v1-pixel11pro-{tag}", "android")] = (f, at + datetime.timedelta(minutes=i))
        w.measure(next(f for f, tag in w.tags.items() if tag == "t"), "2099-01-06-dashboard-v1-pixel11pro-t-android", at)
        lists = []
        with mock.patch.dict(sys.modules, {"release_road": types.SimpleNamespace(wanted=wanted)}):
            asked.clear()
            with w.week_on(first):      # the model file of a pair that no list of the week names
                other = [{"cells": path, **{k: re.sub(r"file=\S+", "file=other.litertlm", pairs[0][k]) for k in ("pinned", "beside")}}]
                kept = []
                with mock.patch.dict(sys.modules, {"release_road": types.SimpleNamespace(wanted=lambda *a: other)}), \
                        mock.patch.object(dj, "_android_prune_files", lambda serial, keep, dry, hold=None: kept.append(any("other" in name for name in keep))):
                    PRUNE("X", w.dev, True, schedule=w.schedule)
                    with rm.state(dj, "pixel11pro") as mine:
                        mine["rows"].update({d.id: {"waits": [], "told": "", "tries": [], "long": switch} for d in rm.due(dj, w.schedule, "pixel11pro", w.dev, first) if d.wanted})
                    PRUNE("X", w.dev, True, schedule=w.schedule)
                    with rm.state(dj, "pixel11pro") as mine:
                        mine["rows"].clear()
                ok(kept == [bool(switch), False], f"wanted: the cleanup leaves the model of a pair that is still wanted on the phone, not of one that fits into no night, nor with the switch off ({kept})")
            asked.clear()
            for n in range(4):
                night = first + datetime.timedelta(days=n)
                w.an_evening(night - datetime.timedelta(hours=5, minutes=30))
                w.a_night(night)
                made = os.path.join(w.base, "logs", "dashboard-job", f"repeat-{night:%F}-pixel11pro.cells")
                made = made if os.path.exists(made) else next(iter(glob.glob(os.path.join(w.base, "**", f"repeat-{night:%F}-pixel11pro.cells"), recursive=True)), "")
                lists.append([ln.rstrip("\n") for ln in open(made, encoding="utf-8") if not ln.startswith("#")] if made else [])
            if not switch:
                ok(not any(lists) and not asked, "wanted: with the switch off nothing runs and the file is not read")
                continue
            said = [r["reason"] for r in w.said_of()]
            at_ = [[ln in (pinned, pairs[0]["beside"]) for ln in some].index(True) if pinned in some else None for some in lists]
            # a text pair: the runner makes another launch in the place of the one that builds a cache, so its first night counts
            ok(at_ == [1, 1, None, None] and [some[1:3] for some in lists[:2]] == [[pinned, pairs[0]["beside"]], [pairs[0]["beside"], pinned]],
               f"wanted: the pair is the first of its nights, the lines in turned order, and has enough after two that count ({at_}; {[len(x) for x in lists]})")
            ok("(night 1)" in said[0] and "(night 2)" in said[1] and all(not missing for *_, missing in w.repeats), f"wanted: the ledger names its nights, and its files were there ({said[:2]})")
            with w.week_on(first + datetime.timedelta(days=4)):
                enough = rm.enough(dj, w.schedule, "pixel11pro", w.dev, pinned, pairs[0]["beside"], first + datetime.timedelta(days=4))
            ok(enough, "wanted: enough() says so too")


def first_cases(tmp):
    """The pairs of a new version that no night has measured: which are due for a first night, in which order, with how many launches."""
    print("--- the pairs of a first night")

    def lines(runtime, model, task, **opts):
        old = f"android {runtime} m/{model} {task} " + " ".join(f"{k}={v}" for k, v in opts.items()) + f" file={model}{opts.get('backend', '')}.x"
        return old, f"{old} engine-build=v9.1.0 beside=v9.1.0"
    cpu, gpu = dict(backend="cpu"), dict(backend="gpu")
    rows = [*lines("litert-lm", "a", "short-chat", **cpu), *lines("litert-lm", "a", "native-benchmark-1024x256", **cpu), *lines("litert-lm", "b", "native-benchmark-1024x256", **cpu),
            *lines("litert-lm", "b", "short-chat", **gpu), *lines("litert-lm", "c", "short-chat", runs=4, **cpu), *lines("llama.cpp", "d", "long-context-1024-gen256")]
    d = Desk(tmp, "first", *rows)
    cells = rm.load_cells(os.path.join(d.root, "matrices/week.cells"))

    def ran(n, day, runs=3, camp="w"):
        """A night that measured the n-th pair of the list."""
        at, c = (d.night + datetime.timedelta(days=day)).astimezone(), cells[2 * n]
        name = f"{at:%F}-dashboard-v1-p-{camp}-android"
        d.rows += rows_for(c, d.dev["identifier"], name, at, "v9.0.0", 100, 500)
        d.rows += rows_for(c, d.dev["identifier"], name, at, "v9.1.0", 90, 500, n=runs, tag="v9.1.0")
        d.admitted[f"results/raw/{name}"] = True

    def first(day=0, **k):
        with mock.patch.object(dj, "ROOT", d.root):
            dues, of = rm.first_pairs(dj, d.schedule, "p", d.dev, d.night + datetime.timedelta(days=day), rows=d.rows, admitted=d.admitted, **k)
        return [f"{x.name.split()[0]} {x.name.split()[1].split('-')[-1]} {x.name.split()[2][:6]}" for x in dues], of, dues
    got, of, dues = first()
    ok(got == ["a cpu native", "b gpu short-", "b cpu native", "d llama.cpp long-c", "a cpu short-", "c cpu short-"] and of == {"v9.1.0": (6, 0)},
       f"first: in the order of the page's tables, and the second one is on another processor ({got}; {of})")
    ok(all(line in rows for x in dues for line in (x.old, x.new)), "first: the pairs are the lists' own lines")
    ok([rm.one_launch_more(x) for x in ("a b runs=3 c=1", "a b", "a b # runs=9", "a runs=2 # x")] == ["a b runs=4 c=1", "a b runs=4", "a b runs=4 # runs=9", "a runs=3 # x"],
       "first: a line gets its launch wherever it names them")
    ok(first(without={"matrices/week.cells"})[0] == [], "first: a list that runs in the same night brings its lines itself")
    ran(1, 0)
    ran(0, 0, runs=2)
    got, of, dues = first(day=1)
    ok(got == ["b cpu native", "b gpu short-", "d llama.cpp long-c", "a cpu short-", "c cpu short-"] and of == {"v9.1.0": (6, 1)} and "runs=" not in dues[3].new,
       f"first: a pair with a night that counts is not due, one with too few counted runs is ({got}; {of})")
    got = first()[0]
    ok("a cpu short-" not in got and "a cpu native" not in got, f"first: what this night has measured is not due in it again ({got})")
    ran(2, 1, camp="repeat-first")
    one = first(day=2)[0]
    ran(3, 2, camp="repeat-first")
    ok(len(one) == 4 and first(day=3)[0] == [], f"first: a version gets {rm.FIRST_NIGHTS} such nights on a phone, the rest comes with its lists ({one}; {first(day=3)[0]})")
    names = ["2099-01-07-dashboard-v1-s26-repeat-first-android", "2099-01-07-dashboard-v1-s26-repeat-first-r2-anchor-android", "2099-01-07-dashboard-v1-s26-repeat-android",
             "2099-01-07-dashboard-v1-s26-t-android"]
    ok([rm.is_first(n) for n in names] == [True, True, False, False] and [rm.is_campaign(n) for n in names] == [True, True, True, False]
       and rm.is_list("logs/repeat-first-2099-01-07-s26.cells") and rm.is_list("logs/repeat-2099-01-07-s26.cells"), "first: its sessions are none of the week")
    # the week's list fits behind three quarters of an hour, not behind what the sitting may take: then it brings its lines itself
    fresh = Desk(tmp, "first-more", *rows)
    for hours, want in ((5.0, []), (6.5, [1])):
        with mock.patch.multiple(dj, ROOT=fresh.root, LOG_DIR=fresh.root, load_rows=lambda: [], load_admission=dict, behind=lambda: "", log=lambda *a: None), \
                mock.patch.multiple(rm, minutes_on=lambda *a: 120, own_night=lambda dj, s, k, dev, at, dues, can=None: dues, choose=lambda dj, s, k, dev, args, dues, *a: (dues[:1], 45 * 60, {}), write_list=lambda *a: "x.cells"), \
                mock.patch.object(dj.PhoneNow, "lacks", lambda *a: []):
            got = rm.first_evening(dj, fresh.schedule, "p", fresh.dev, argparse.Namespace(), fresh.night, [(dj.Part("matrices/week.cells", 0.0, "w", dj.EXTRA), hours * 3600)], None)
            with rm.state(dj, "p", write=False) as mine:
                chose = list(mine["first"]["ids"]), mine["first"]["why"]
        ok(len(got) == len(want) == len(chose[0]) and bool(chose[1]) == (not want),
           f"first: a sitting shorter than its minutes that leaves the time for a list more leaves its lines to it ({hours} h: {len(got)} sitting, {chose})")
    # whose night it is says the week's one order (dashboard_job.release_turn)
    rows_ = [rm.Due(i, i, "a.cells", None, "", "", 0, "", (), rel, wanted, True) for i, rel, wanted in (("x", "v9.1.0", False), ("y", "b7", False), ("z", "b8", True))]
    kept = {}
    for name, turn in (("its own", dj.ReleaseTurn(due=["v9.1.0"])), ("a list's", dj.ReleaseTurn(["w"], (), ("w", 15), ["w"])), ("nobody's", dj.ReleaseTurn())):
        with mock.patch.object(dj, "release_turn", lambda *a, turn=turn: turn):
            kept[name] = [x.id for x in rm.own_night(dj, {}, "p", {}, d.night, rows_)]
    ok(kept == {"its own": ["x", "z"], "a list's": [], "nobody's": ["z"]}, f"first: a release's pairs are measured in its own night, a pair that no list has in every night that is not a list's ({kept})")
    nights = Desk(tmp, "first-nights-had", *rows)
    nights.pair(0, 0.9)
    for r in nights.rows:
        r["campaign"] = r["campaign"].replace("-p-week", "-p-repeat-first") if "-p-week" in r["campaign"] else re.sub(r"-p-[^-]+", "-p-repeat-first", r["campaign"])
    had = {}
    asked_for = dict.fromkeys(("v9.1.0", "v9.2.0"))
    for minutes, day in ((120, 1), (120, -1), (0, 1)):
        with mock.patch.multiple(dj, ROOT=nights.root, LOG_DIR=nights.root, load_rows=lambda: [dict(r) for r in nights.rows], load_admission=dict), \
                mock.patch.object(rm, "minutes_on", lambda *a, minutes=minutes: minutes):
            rm._FIRSTS.clear()
            had[minutes, day] = {rel: len(n) for rel, n in rm.first_nights(dj, nights.dev, (nights.night + datetime.timedelta(days=day)).date(), asked_for).items()}
    rm._FIRSTS.clear()
    with mock.patch.multiple(dj, ROOT=nights.root, LOG_DIR=nights.root, load_admission=dict, load_rows=lambda: [
            dict(r, engine_version=r["engine_version"].replace("v9.1.0", "v9.1.0-snapdragon")) for r in nights.rows]), mock.patch.object(rm, "minutes_on", lambda *a: 120):
        day = (nights.night + datetime.timedelta(days=1)).date()
        other = [list(rm.first_nights(dj, nights.dev, day, rels)) for rels in (("v9.1.0",), ("v9.2.0",), ())]
    rm._FIRSTS.clear()
    ok(other == [["v9.1.0"], [], []], f"first: a night counts under the release's own name, and one of a release that no list has is no list's business ({other})")
    ok(had == {(120, 1): {"v9.1.0": 1}, (120, -1): {}, (0, 1): {}}, f"first: a night of its pairs alone is one of the release's own in the week's order, from the next night on; nothing is read with the switch off ({had}; {nights.rows[0]['campaign']})")
    moved = [rm.Due(i, i, f, None, "", "", 1, "", (), "v", False, was) for i, f, was in (("x", "a.cells", True), ("y", "b.cells", True), ("z", "a.cells", False))]
    with mock.patch.object(dj, "week_files", lambda *a: ({"b.cells"}, ["a.cells"])):
        kept = [x.id for x in rm.left_to_list(dj, d.schedule, "p", d.dev, d.night, moved)]
    ok(kept == ["y", "z"], f"first: the second night of such a pair is its list's, when that still comes this week ({kept})")
    due = d.due(day=2)
    ok([x.first for x in due] == [x.name.startswith("b gpu") or "m/b" in x.id for x in due] and any(x.first for x in due), f"first: a row that moved knows that its night was a first one ({[(x.name, x.first) for x in due]})")


def night_for_cases(tmp):
    """Which new versions get a first night: a night takes hours from the week's lists, a block by day does not."""
    print("--- whose first night")

    def pair(runtime, model, backend, tag):
        old = f"android {runtime} m/{model} short-chat backend={backend} file={model}{backend}.x"
        return old, f"{old} engine-build={tag} beside={tag}"
    d = Desk(tmp, "night-for", *pair("litert-lm", "a", "cpu", "v9.1.0"), *pair("litert-lm", "b", "cpu", "v9.1.0"), *pair("litert-lm", "b", "gpu", "v9.1.0"), *pair("llama.cpp", "c", "gpu", "v9.1.0"))
    cells = rm.load_cells(os.path.join(d.root, "matrices/week.cells"))

    def ran(n, day, runs=3, camp="repeat-day"):
        at, c = (d.night + datetime.timedelta(days=day, hours=9)).astimezone(), cells[2 * n]
        name = f"{at:%F}-dashboard-v1-p-{camp}-android"
        d.rows += rows_for(c, d.dev["identifier"], name, at, "v9.0.0", 100, 500) + rows_for(c, d.dev["identifier"], name, at, "v9.1.0", 90, 500, n=runs, tag="v9.1.0")
        d.admitted[f"results/raw/{name}"] = True

    def ask(day=0):
        """The pairs of a first night, and those of a block by day."""
        with mock.patch.object(dj, "ROOT", d.root):
            return [["-".join((x.id.split()[1][2:], x.id.split()[0].split("-")[0])) for x in rm.first_pairs(
                dj, d.schedule, "p", d.dev, d.night + datetime.timedelta(days=day), rows=d.rows, admitted=d.admitted, by_day=by_day)[0]] for by_day in (False, True)]
    every = ask()
    d.dev["first_night_for"] = ["litert-lm"]
    named = ask()
    ran(0, 0, runs=2)
    cut = ask(1)
    ran(1, 1)
    lite, llama = ["a-litert", "b-litert", "b-litert"], "c-llama.cpp"
    ok(every == [[*lite, llama]] * 2 and named == [lite, [*lite, llama]], f"first: a night for the runtimes that the phone names, all of them where it names none, a block by day for each ({every}; {named})")
    ok(cut == named and ask(2) == ask(9) == [[], ["a-litert", "b-litert", llama]],
       f"first: no night for a version of which a pair was measured whole by day; one that was cut is no number yet ({cut}; {ask(2)})")


def turns_of(path):
    """The launches of each pair of a list in the order in which the runner makes them (android/bench/run_campaign.py): A the pinned line, B the
    one beside it, round by round."""
    if os.path.join(ROOT, "android", "bench") not in sys.path:
        sys.path.append(os.path.join(ROOT, "android", "bench"))
    import run_campaign
    out = {}
    for _, _, _, c in run_campaign.payload_schedule(run_campaign.parse_cells(path)[1]):
        out.setdefault((c["runtime"], c["opts"].get("backend"), c["model_id"], c["task"], c["opts"].get("file")), []).append("B" if c["opts"].get("beside") else "A")
    return ["".join(sides) for sides in out.values()]


def first_night_cases(tmp):
    """Evenings and nights of a phone on which a new version came after some lists of the week had run."""
    print("--- a first night")
    tree, plain = jobtest.released_tree(tmp, "first-released")[0], str(jobtest.pinned_tree(tmp, "first-pinned"))
    free, there = PHONES["pixel11pro"]
    evening, night = SUNDAY + datetime.timedelta(days=2, hours=20, minutes=30), SUNDAY + datetime.timedelta(days=3, hours=2)

    def bench(name, ran=lambda tag: tag in TEXT, first=180, switch=0, **k):
        w = RepeatWeek(tmp, name, "pixel11pro", free, there, plain, switch, few_moved, first=first, **k)
        at = SUNDAY + datetime.timedelta(days=1, hours=2)
        for i, (f, tag) in enumerate(w.tags.items()):
            if ran(tag):
                w.done[dj.campaign_rel(f"2099-01-05-dashboard-v1-pixel11pro-{tag}", "android")] = (f, at + datetime.timedelta(minutes=i))
        w.land(tree, evening)
        for f in w.tags:
            with w.week_on(at):
                w.held(f)
        return w

    def runs(w):
        return sorted([(a, b, tag) for tag, made in w.took.items() for a, b, _ in made] + [(a, b, "first") for a, b, *_ in w.repeats])

    def lines(w):
        return [r["reason"] for r in w.said_of()]
    w = bench("first-one")
    w.an_evening(evening)
    order = w.expected[-1][2:]      # the runs of the evening's last word
    w.a_night(night)
    got, made = runs(w), w.repeats[0]
    path = os.path.join(w.base, "logs", "dashboard-job", "x")
    path = next(iter(glob.glob(os.path.join(w.base, "**", "repeat-first-2099-01-07-pixel11pro.cells"), recursive=True)), path)
    with open(path, encoding="utf-8") as fh:
        rows = [ln for ln in fh.read().splitlines() if ln and not ln.startswith("#")][1:]
    pairs = list(zip(rows[::2], rows[1::2]))
    ok(got[0][2] == "first" and len(got) > 1 and all(a[1] <= b[0] for a, b in zip(got, got[1:])) and got[-1][1] <= night.replace(hour=8) and not made[4],
       f"first night: before the week's lists, with its files there, and the phone is back in time ({[(t, f'{a:%H:%M}-{b:%H:%M}') for a, b, t in got]})")
    ok(len(order) > 1 and order[0] == "repeat-first", f"first night: the evening plans the week's lists behind it ({order})")
    turns = turns_of(path)
    # an engine that always starts on the phone that the other one has warmed is measured on a warm phone
    ok(len(turns) == len(pairs) and set(turns) <= {"ABBAAB", "ABBAABBA"}, f"first night: the two lines of a pair take turns in who starts ({turns})")
    ok(len(pairs) >= 3 and all("beside=" not in a and "beside=v99.0.0" in b and a.split()[2:4] == b.split()[2:4] for a, b in pairs) and
       {"backend=cpu", "backend=gpu"} <= {x for a, _ in pairs[:2] for x in a.split()}, f"first night: whole pairs, the first two on two processors ({len(pairs)})")
    tonight = {f for f, tag in w.tags.items() if tag in {t for *_, t in got[1:]}}
    with w.week_on(night):
        theirs = {ln for f, _, c, ln in rm.lines_of(dj, w.schedule, w.dev) if f in tonight and c["opts"].get("beside")}
        of = rm.first_pairs(dj, w.schedule, "pixel11pro", w.dev, night + datetime.timedelta(days=1))[1]["v99.0.0"]
    ok(not theirs & {b for _, b in pairs}, "first night: no pair of a list that runs in the same night")
    ok(of[1] >= len(pairs) and re.match(rf"v99\.0\.0: first night, {len(pairs)} of {of[0]} pairs measured; the other {of[0] - len(pairs)} on the next nights or with their lists: ", lines(w)[0])
       and lines(w)[0].endswith(": ok") and len(lines(w)) == 1, f"first night: the ledger says how many of how many ({of}; {lines(w)[0][:160]})")
    before = len(w.repeats)
    w.a_night(night.replace(hour=5, minute=30))
    ok(len(w.repeats) == before and len(lines(w)) == 1, "first night: the second firing of the night makes none and says nothing")

    # pairs of the new version that no weekly list has, the repeats off: they come by the same rule, and the week keeps its lists
    w = bench("first-wanted", ran=lambda tag: True)
    with w.week_on(night):
        have = rm.lines_of(dj, w.schedule, w.dev)
        builds = {c["base_arm"]: c["opts"]["engine-build"] for _, _, c, _ in have if c["opts"].get("beside")}
        slots = {rm.slot(c) for _, _, c, _ in have if c["opts"].get("beside")}
        tables = rm.page_tables(dj)
        alone = sorted((tables.index(c["task"]), n, path, line, c["arm"]) for n, (path, _, c, line) in enumerate(have) if c["arm"] in builds
                       and c["task"] in tables and rm.slot(c) not in slots and not c["anchor"] and "engine-build" not in c["opts"])[:2]
    asked = [{"cells": path, "pinned": line, "beside": f"{line} engine-build={builds[arm]} beside=v99.0.0"} for _, _, path, line, arm in alone]
    with mock.patch.dict(sys.modules, {"release_road": types.SimpleNamespace(wanted=lambda *a: [*asked, "no pair"])}):
        with w.week_on(night):
            due = rm.first_pairs(dj, w.schedule, "pixel11pro", w.dev, night)[0]
        with w.week_on(night), rm.state(dj, "pixel11pro") as state:     # the lists' pairs have had their tries: the wanted ones are left
            for d in [d for d in due if not d.wanted]:
                rm.entry(state, d)["tries"] = [{"night": "2099-01-05", "nights": d.nights, "campaign": "x", "ok": False}] * rm.TRIES
        w.an_evening(evening)
        w.a_night(night)
        with w.week_on(night + datetime.timedelta(days=1)):
            then = rm.first_pairs(dj, w.schedule, "pixel11pro", w.dev, night + datetime.timedelta(days=1))[0]
    mine = [d for d in due if d.wanted]
    ok(len(alone) == 2 and [d.old.split(" runs=")[0] for d in mine] == [p["pinned"].split(" runs=")[0] for p in asked] and len(due) > 4
       and all(d.rank < x.rank for d in mine for x in due if x.rank[0] == d.rank[0] and not x.wanted),
       f"first night: the wanted pairs are due too, in each table of the page before those of the lists ({[d.rank for d in mine]}, {len(due)} due)")
    path = next(iter(glob.glob(os.path.join(w.base, "**", "repeat-first-2099-01-07-pixel11pro.cells"), recursive=True)), "")
    text = open(path, encoding="utf-8").read() if path else ""
    ok(w.repeats and all(d.new.split(" runs=")[0] in text and d.old.split(" runs=")[0] in text for d in mine) and not {d.id for d in mine} & {d.id for d in then}
       and runs(w)[0][2] == "first" and lines(w)[0].endswith(": ok"), f"first night: they run whole, before the week's lists, and are not asked again, with the repeats off ({lines(w)})")

    # a retake waits: a night with a later firing has room for both, the last firing is the retake's as with the switch off
    red = "android litert-lm litert-community/gemma-4-E2B-it-litert-lm long-context-1024-gen256 backend=cpu file=gemma-4-E2B-it.litertlm context-tokens=2048"
    last, saw = night.replace(hour=5, minute=30), {}
    for name, first, times in (("both", 180, (night,)), ("last", 180, (last,)), ("last, off", 0, (last,)), ("and the next", 180, (last, night + datetime.timedelta(days=1)))):
        w = bench("first-retake-" + name.replace(", ", "-").replace(" ", "-"), first=first)
        w.retake(night - datetime.timedelta(hours=10), red)
        w.measure = lambda cells, camp, begin, real=w.measure: None if "-retake-" in camp else real(cells, camp, begin)     # no session of the week
        for at in times:
            w.an_evening(at.replace(hour=20, minute=30) - datetime.timedelta(days=1))
            w.a_night(at)
        saw[name] = [(f"{a:%d %H:%M}", t) for a, _, t in runs(w)], lines(w)
    kinds = {name: [t for _, t in made] for name, (made, _) in saw.items()}
    ok(kinds["both"][0] == "first" and "retake" in kinds["both"] and all(a[:2] == "07" for a, _ in saw["both"][0]), f"first night: a retake follows it in the same night ({saw['both'][0]})")
    ok(saw["last"][0] == saw["last, off"][0] and kinds["last"][0] == "retake" and len(saw["last"][1]) == 1 and "no sitting: a retake waits" in saw["last"][1][0],
       f"first night: the night's last firing is the retake's, as without the switch ({saw['last']}; {saw['last, off'][0]})")
    ok([t for a, t in saw["and the next"][0] if a[:2] == "08"][:1] == ["first"], f"first night: it comes the night after ({saw['and the next']})")

    w = bench("first-off", first=0)
    with mock.patch.object(rm, "first_pairs", side_effect=RuntimeError("read")):
        w.an_evening(evening)
        w.a_night(night)
    ok(not w.repeats and not lines(w) and runs(w), "first night: with the switch off nothing of it is asked, and the week runs")
    plan = runs(w)

    w = bench("first-fault")
    with mock.patch.object(rm, "first_pairs", side_effect=RuntimeError("boom")):
        w.an_evening(evening)
        w.a_night(night)
    ok(not w.repeats and runs(w) == plan and len(lines(w)) == 1 and "boom" in lines(w)[0], f"first night: a fault costs the week nothing and is said once ({lines(w)})")

    w = bench("first-chosen")
    w.an_evening(evening)

    def chosen(ids=None):
        """The pairs the evening chose; `ids` of them: the choice from now on."""
        with w.week_on(night), rm.state(dj, "pixel11pro") as mine:
            mine["first"]["ids"] = mine["first"]["ids"][ids] if ids else mine["first"]["ids"]
            return mine["first"]["ids"]
    every = chosen()
    one = chosen(slice(1, 2))
    w.a_night(night)
    path = next(iter(glob.glob(os.path.join(w.base, "**", "repeat-first-2099-01-07-pixel11pro.cells"), recursive=True)), "")
    rows = [ln for ln in open(path, encoding="utf-8").read().splitlines() if ln and not ln.startswith("#")][1:] if path else []
    ok(len(every) > 2 and len(w.repeats) == 1 and len(rows) == 2, f"first night: the night measures what the evening chose and sent files for, no more ({len(rows) // 2} of {len(every)}, {len(one)} chosen)")
    with w.week_on(night), rm.state(dj, "pixel11pro") as mine:
        mine["first"]["ids"] = every
    w.a_night(night.replace(hour=5))
    ok(len(w.repeats) == 1 and len(lines(w)) == 1, f"first night: once a night, whatever is still due of it ({len(w.repeats)}; {lines(w)[1:]})")

    w = bench("first-lists", ran=lambda tag: False)
    w.an_evening(evening)
    w.a_night(night)
    w.a_night(night.replace(hour=5, minute=30))
    ok(runs(w) and len(lines(w)) <= 1, f"first night: a week that has not begun ({[t for *_, t in runs(w)]}; {lines(w)[:1]})")

    w = bench("first-no-evening")
    w.a_night(night)
    done = {f for f, tag in w.tags.items() if tag in TEXT}
    with w.week_on(night):
        with_lists = {line for f, _, c, ln in rm.lines_of(dj, w.schedule, w.dev) if f in done for line in (ln, rm.one_launch_more(ln))}
    path = next(iter(glob.glob(os.path.join(w.base, "**", "repeat-first-2099-01-07-pixel11pro.cells"), recursive=True)), "")
    rows = [ln for ln in open(path, encoding="utf-8").read().splitlines() if ln and not ln.startswith("#")][1:] if path else []
    ok(rows and set(rows) <= with_lists, f"first night: without an evening only the pairs of lists that have run this week ({len(rows)} lines)")

    w = bench("first-no-room")
    with mock.patch.object(dj, "part_state", lambda *a, **k: dj.PartState(dj.NO_SPACE, "too little room for it", [])):
        w.a_night(night)
    ok(not w.repeats and re.match(r"v99\.0\.0: first night, 0 of \d+ pairs measured; the other \d+ on .*; no sitting: too little room for it$", lines(w)[0]),
       f"first night: why there was no sitting stands in the same place ({lines(w)[:1]})")


def few_moved(c, night):
    """A release that made two models slower and left the others as they were."""
    return (0.88, 1.0) if "gemma-4-E2B" in c["model_id"] or "Qwen3-0.6B" in c["model_id"] else (1.002, 0.998)


def small_moved(c, night):
    """The same of the smallest model, whose lines every phone has in its first list."""
    return (0.88, 1.0) if "Qwen3.5-0.8B" in c["model_id"] else (1.002, 0.998)


def full_nights(ledger, landed):
    """The first pairs wait six nights for their list. The CPU pair of the other file is still due on the last three nights."""
    needs = [41] * 6 + [46] * 3
    nights = [(landed + datetime.timedelta(days=n)).date().isoformat() for n in range(2, 2 + len(needs))]
    return [r["started"][:10] for r in ledger] == nights and all(
        r["reason"].startswith("nothing run, ") and (m := re.search(rf"needs {need} minutes, (\d+) are left", r["reason"]))
        and int(m[1]) < need for r, need in zip(ledger, needs))


def room_after_the_week(tmp, tree):
    """The same phone after all the lists ran, with one night of the first pairs on record."""
    key = "s26"
    w = RepeatWeek(tmp, "room-after-week", key, *PHONES[key], tree, change=few_moved)
    at = SUNDAY + datetime.timedelta(days=2, hours=2)
    for i, (path, tag) in enumerate(w.tags.items()):
        camp = f"{at:%F}-dashboard-v1-{key}-{tag}"
        w.done[dj.campaign_rel(camp, "android")] = (path, at + datetime.timedelta(minutes=i))
        if tag == "tracked1":
            w.measure(path, camp + "-android", at)
            with w.week_on(at):
                w.held(path)
    night = at + datetime.timedelta(days=1)
    w.an_evening(night - datetime.timedelta(hours=5, minutes=30))
    w.a_night(night)
    w.a_night(night.replace(hour=5, minute=30))
    anchor = w.need[w.schedule["anchors"]]
    ok(len(w.repeats) == 1 and not w.over_firing and any(len(n) == 2 for n in w.nights_of().values())
       and all(gate == "0" and not cut and not lacks and (end - begin).total_seconds() + anchor <= 3600
               and end <= night.replace(hour=8) for begin, end, gate, cut, lacks in w.repeats),
       f"week: room after the lists for one repeat including its anchors ({w.repeats}, {w.said_of()})")


def week_cases(tmp, key, order=False):
    """Two weeks of phone `key` in which a release lands on a Thursday, with the repeats and without: the week's runs are the same to the
    minute, and what moved has its second night after days, not after the week. The repeats alone: a phone with `first_when_due`
    is asked without what is due; with `order` it is asked as it stands, a list that owes a second night goes first in the next week, and in
    these two weeks no list runs less often."""
    print(f"--- two weeks of {key} with a release beside the pin, with and without repeats" + (", in the order that they ask for" if order else ""))
    tree, _ = jobtest.released_tree(tmp, f"repeat-released-{key}-{order}")
    plain = str(jobtest.pinned_tree(tmp, f"repeat-pinned-{key}-{order}"))
    free, there = PHONES[key]
    got = {}
    for switch in (0, 60):
        w = RepeatWeek(tmp, f"thu-{key}-{switch}-{order}", key, free, there, plain, switch, few_moved)
        with contextlib.nullcontext() if order or not w.dev["first_when_due"] else mock.patch.object(rm, "owed", lambda *a: {}):
            w.seven(SUNDAY, 14, 4, tree)
        got[switch] = w
    off, on = got[0], got[60]
    landed = SUNDAY + datetime.timedelta(days=4, hours=20)
    a, b = hours(off, landed, 1), hours(on, landed, 1)
    count = [{tag: len(runs) for tag, runs in weekly(x).items()} for x in (off, on)]
    less = {tag: (n, count[1].get(tag, 0)) for tag, n in count[0].items() if count[1].get(tag, 0) < n}
    if order:
        ok(not less and on.low >= dj.free_floor_gb(on.dev), f"week: {key}: no list runs less often when a list that owes a second night goes first ({less}; "
           f"moved: { {t: ([f'{a:%d %H:%M}' for a, _ in weekly(off)[t]], [f'{a:%d %H:%M}' for a, _ in r]) for t, r in weekly(on).items() if r != weekly(off).get(t)} })")
    else:
        ok(weekly(on) == weekly(off) and on.low >= dj.free_floor_gb(on.dev), f"week: {key}: every weekly run at its minute with repeats and without them")
    minutes = [round((e - s).total_seconds() / 60) for s, e, *_ in on.repeats]
    anchor = on.need[on.schedule["anchors"]] / 60
    # a phone whose nights are full measures nothing again before the week's next run, and says each time how much time was missing;
    # a longer or a shorter list can leave a night of the S26 with room for a repeat, and then the rule of the other phones holds
    full = key == "s26" and not on.repeats
    if key == "s26" and not order:
        room_after_the_week(tmp, tree)
    ok((not on.repeats and full_nights(on.said_of(), landed) if full else on.repeats) and not off.repeats and all(f"{e:%H:%M}" <= "08:00" and gate == "0" and not cut and not lacks for _, e, gate, cut, lacks in on.repeats)
       and not on.over_firing and max(minutes, default=0) + anchor <= 60 and len({s.date() for s, *_ in on.repeats}) == len(on.repeats),
       f"week: {key}: {len(on.repeats)} repeats, one a night, at most 60 minutes with the anchor phase, over by 08:00, their files there "
       f"({[f'{s:%a %H:%M}' for s, *_ in on.repeats]}, {minutes} min and {anchor:.0f} for the anchors)")
    # with a night of repeats more pairs have a second night, or the first of them comes sooner; without one the hours are the same
    ok(b and (b == a if full else not a or (round(b[0]), -len(b)) < (round(a[0]), -len(a))) and (statistics.median(b) < 24 * 8 or (key == "s26" and len(b) >= len(a) and all(x <= y for x, y in zip(b, a)))),
       f"week: {key}: hours from the landing to a second night: without {[round(x) for x in a]}, with {[round(x) for x in b]}")
    calm = [n for cell, n in on.nights_of().items() if "gemma-4-E2B" not in cell[1] and "Qwen3-0.6B" not in cell[1]]
    print(f"  {key}: {len(on.nights_of())} pairs, {len(calm)} without a change; ledger: " + " | ".join(r["reason"][:160] for r in on.said_of()[:3]))


def weekdays(tmp):
    """The table of the report: a release on each day of the week, on each Android phone."""
    tree, _ = jobtest.released_tree(tmp, "days-released")
    plain = str(jobtest.pinned_tree(tmp, "days-pinned"))
    only = os.environ.get("REPEAT_WEEKDAYS", "s26,pixel8a,pixel11pro").split(",")
    for key in only:
        free, there = PHONES[key]
        for land in range(1, 8):
            landed = SUNDAY + datetime.timedelta(days=land, hours=20)
            if str(land) not in os.environ.get("REPEAT_DAYS", "1,2,3,4,5,6,7").split(","):
                continue
            for switch in [int(x) for x in os.environ.get("REPEAT_MINUTES", "0,45,60").split(",")]:
                w = RepeatWeek(tmp, f"day-{key}-{land}-{switch}", key, free, there, plain, switch, few_moved)
                w.seven(SUNDAY, 21, land, tree)
                seen = w.nights_of()
                moved = {c: n for c, n in seen.items() if "gemma-4-E2B" in c[1] or "Qwen3-0.6B" in c[1]}
                one = sorted((n[0].astimezone().replace(tzinfo=None) - landed).total_seconds() / 3600 for n in moved.values())
                two = sorted((n[1].astimezone().replace(tzinfo=None) - landed).total_seconds() / 3600 for n in moved.values() if len(n) > 1)
                gap = sorted((n[1] - n[0]).total_seconds() / 3600 for n in moved.values() if len(n) > 1)
                used = [(e - s).total_seconds() / 60 + w.need[w.schedule["anchors"]] / 60 for s, e, *_ in w.repeats]
                print("\t".join(["DAY", key, f"{landed:%a}", str(switch), str(len(moved)), str(len(two)),
                                 *(f"{x[0]:.0f}-{statistics.median(x):.0f}-{x[-1]:.0f}" if x else "-" for x in (one, two, gap)),
                                 str(len(w.repeats)), f"{sum(used):.0f}",
                                 json.dumps({t: [f"{a:%m-%d %H:%M}" for a, _ in r] for t, r in weekly(w).items()})]), flush=True)
                shutil.rmtree(w.base)


def night_cases(tmp):
    """Single nights after a week that is done: what a firing does with what is due."""
    print("--- single nights")
    tree, _ = jobtest.released_tree(tmp, "night-released")
    free, there = PHONES["pixel11pro"]

    def bench(name, done=True, **k):
        """A phone whose week ran with the release beside in the night of Tuesday, and is asked on Wednesday."""
        w = RepeatWeek(tmp, name, "pixel11pro", free, there, tree, **{"change": few_moved, **k})
        at = SUNDAY + datetime.timedelta(days=2, hours=2)
        for i, (f, tag) in enumerate(w.tags.items()):
            if done or tag != "qwen06":
                w.done[dj.campaign_rel(f"2099-01-06-dashboard-v1-pixel11pro-{tag}", "android")] = (f, at + datetime.timedelta(minutes=i))
        w.measure(next(f for f, tag in w.tags.items() if tag == "t"), "2099-01-06-dashboard-v1-pixel11pro-t-android", at)
        for f in w.tags:
            with w.week_on(at):
                w.held(f)
        return w
    night = SUNDAY + datetime.timedelta(days=3, hours=2)

    def lines(w):
        return [(r["verdict"], r["reason"]) for r in w.said_of()]
    w = bench("night-one", change=small_moved)       # room for one of the rows that are due
    w.a_night(night)
    w.a_night(night.replace(hour=5, minute=30))
    w.a_night(night + datetime.timedelta(days=1))
    ok(len(w.repeats) == 2 and w.repeats[0][0].date() != w.repeats[1][0].date() and any("has been made" in t for _, t in lines(w)),
       f"night: one repeat a night, the second firing of the night makes none ({[f'{s:%a %H:%M}' for s, *_ in w.repeats]}; {lines(w)[:2]})")
    ok(lines(w)[0][0] == "OK" and all(r["device"] == "repeat-pixel11pro" for r in w.said_of()), "night: its ledger line has a device column of its own")
    w = bench("night-off", switch=0)
    w.a_night(night)
    ok(not w.repeats and not w.said_of(), "night: with the switch off nothing runs and no line is written")
    w = bench("night-red")
    w.retake(night - datetime.timedelta(hours=10), "android litert-lm litert-community/gemma-4-E2B-it-litert-lm long-context-1024-gen256 "
             "backend=cpu file=gemma-4-E2B-it.litertlm context-tokens=2048")
    order, run = [], w.run
    w.run = lambda cells, *a, **k: (order.append(os.path.basename(cells).split("-")[0]), run(cells, *a, **k))[1]
    w.a_night(night)
    ok([o for o in order if o in ("retake", "repeat")] == ["retake", "repeat"], f"night: a retake goes first ({order})")
    w = bench("night-open", done=False)
    w.a_night(night)
    ok("qwen06" in w.took and w.repeats and w.took["qwen06"][0][1] <= w.repeats[0][0], f"night: a run of the week that is open goes first ({w.took.get('qwen06')}; {w.repeats}; {lines(w)})")
    w = bench("night-bad")
    with mock.patch.object(dj, "week_firing", lambda *a: (dj.EXIT_DEVICE, False)):
        w.a_night(night)
    ok(not w.repeats and "did not end well" in lines(w)[0][1], f"night: nothing after a week's part that ended badly ({lines(w)})")

    for what in ("refused", "killed"):
        w, camps = bench(f"night-{what}"), []
        run, raw = w.run, os.path.join(w.base, "results", "raw")

        def again(cells, platform, camp, *a, w=w, what=what, camps=camps, run=run, **k):
            camps.append(dj.campaign_rel(camp, platform))
            here = os.path.join(w.base, camps[-1])
            camps[-1] += " again" if os.path.isdir(here) else ""
            if what == "killed" and len(camps) == 2:
                os.makedirs(here)
                raise SystemExit("the job was killed in its run")
            return run(cells, platform, camp, *a, **k)
        w.run = again
        # the folders of the first firing stay for the second one of the night, as on the machine
        with mock.patch.object(jobtest.shutil, "rmtree", lambda *a, **k: None), mock.patch.object(jobtest.os, "makedirs", functools.partial(os.makedirs, exist_ok=True)):
            for hour, minute in ((2, 0), (5, 30)):
                off = {"admit": lambda *a, **k: (False, "the anchor is off", {})} if (what, hour) == ("refused", 2) else {}
                w.week_on = functools.partial(RepeatWeek.week_on, w, **off)
                with contextlib.suppress(SystemExit):
                    w.a_night(night.replace(hour=hour, minute=minute))
        first = 1 if what == "refused" else 2
        names = [os.path.basename(c) for c in camps]
        ok(len(names) == first + 2 and not any("again" in c for c in names) and all(rm.is_campaign(c) for c in names),
           f"night: a repeat after one of the same night that was {what} has folders of its own, and is no session of the week ({names})")

    # a fault that stays: two tries, then the rows wait for the weekly run, and the line has the cause
    def lost(*a, **k):
        raise RuntimeError("a made-up fault")
    for what, off in (("the anchor is off", {"admit": lambda *a, **k: (False, "the anchor is off", {})}), ("RuntimeError: a made-up fault", {"admit": lost})):
        w, starts = bench("night-stays-" + what[:3], switch=120), []       # both rows in one repeat
        w.week_on = functools.partial(RepeatWeek.week_on, w, **off)
        attempt = dj.attempt
        with mock.patch.object(dj, "attempt", lambda *a, **k: starts.append(1) or attempt(*a, **k)):
            for n in range(4):
                for hour, minute in ((2, 0), (5, 30)):
                    w.a_night(night + datetime.timedelta(days=n) + datetime.timedelta(hours=hour - 2, minutes=minute))
        said = [t for _, t in lines(w)]
        ok(len(starts) == 2 and all(what in t and t.startswith("started and not measured") for t in said[:2]) and sum("ended 2 times without a number" in t for t in said) == 1
           and not any("no room on" in t for t in said), f"night: a fault that stays takes the phone twice, is named, and then the rows wait for the weekly run ({len(starts)} starts; {said[:3]})")
    w, starts = bench("night-ended", switch=120), []

    def ended(*a, **k):
        starts.append(1)
        raise KeyboardInterrupt
    with mock.patch.object(dj, "attempt", ended):
        for n in range(4):
            with contextlib.suppress(KeyboardInterrupt):
                w.a_night(night + datetime.timedelta(days=n))
    ok(len(starts) == 2 and "ended without a number" in lines(w)[-1][1], f"night: a job that is ended in the middle of a repeat counts as a try, though it writes no line ({len(starts)}; {lines(w)[-1:]})")
    w, starts = bench("night-busy"), []

    def busy(*a, **k):
        starts.append(1)
        raise dj.Busy("another job has the phone")
    with mock.patch.object(dj, "attempt", busy):
        for n in range(3):
            w.a_night(night + datetime.timedelta(days=n))
    ok(len(starts) == 3 and all(t.startswith("nothing run") for _, t in lines(w)), f"night: a phone that was never taken is no try ({len(starts)}; {lines(w)[-1:]})")

    w, said = bench("night-room"), []
    no_space = lambda *a, **k: dj.PartState(dj.NO_SPACE, "too little room for it", [])  # noqa: E731
    for n in range(5):
        with mock.patch.object(dj, "part_state", no_space):
            w.a_night(night + datetime.timedelta(days=n))
            w.a_night(night + datetime.timedelta(days=n, hours=3, minutes=30))
        said.append([r for r in lines(w) if "no room on 3 nights" in r[1]])
    ok(not w.repeats and [len(s) for s in said] == [0, 0, 1, 1, 1], f"night: no room on three nights is told once, on the third ({[len(s) for s in said]}; {said[-1][:1]})")
    w = bench("night-long", switch=1, change=small_moved)       # no pair is that short
    for n in range(4):
        w.a_night(night + datetime.timedelta(days=n))
    said = [t for _, t in lines(w)]
    ok(not w.repeats and len(said) == 1 and said[0].count(rm.TOO_LONG) >= 2 and "a night's repeat has room for 1" in said[0]
       and "no repeat of them is made, left to the weekly run" in said[0],
       f"night: a row that is longer than the phone's minutes is named once with both numbers, and no later night speaks of it ({said})")
    with open(w.switch, "w", encoding="utf-8") as fh:
        json.dump({"repeat_minutes": 60}, fh)
    w.a_night(night + datetime.timedelta(days=4))
    ok(len(w.repeats) == 1, f"night: with more minutes it is measured ({lines(w)[-1:]})")
    w = bench("night-unread", switch=120)       # both rows in one repeat: the second firing has nothing to say
    with mock.patch.dict(sys.modules, {"release_road": types.SimpleNamespace(wanted=lambda *a: [{"beside": "no such row"}])}):
        for n in range(2):
            w.a_night(night + datetime.timedelta(days=n))
            w.a_night(night + datetime.timedelta(days=n, hours=3, minutes=30))
    said = ["left out: wanted pair 1 (no such row) cannot be read" in t for _, t in lines(w)]
    ok(w.repeats and said == [True, True], f"night: a wanted pair that cannot be read is in the ledger's line once a night, and the rest is measured ({lines(w)[:1]}; {said})")

    w = bench("night-stop", slow=9.0)
    for n in range(4):
        w.a_night(night + datetime.timedelta(days=n))
    tries = {}
    with open(os.path.join(w.base, rm.STATE), encoding="utf-8") as fh:
        for i, e in json.load(fh)["phones"]["pixel11pro"]["rows"].items():
            tries[i] = len(e["tries"])
    ok(w.repeats and all(cut and (e - s).total_seconds() / 60 + w.need[w.schedule["anchors"]] / 60 <= 60.1 for s, e, _, cut, _ in w.repeats)
       and max(tries.values()) == rm.TRIES and sum("ended 2 times without a number" in t for _, t in lines(w)) >= 1,
       f"night: a repeat that takes too long is stopped after 60 minutes, and a row gets {rm.TRIES} tries ({sorted(tries.values())}; {lines(w)[1]})")

    w = bench("night-held")
    w.lost = True       # made, but its records are not in the summary: its post is on hold
    for n in range(3):
        w.a_night(night + datetime.timedelta(days=n))
    with open(os.path.join(w.base, rm.STATE), encoding="utf-8") as fh:
        most = max(len(e["tries"]) for e in json.load(fh)["phones"]["pixel11pro"]["rows"].values())
    ok(most == 1, f"night: a repeat whose post is held is not made again ({most})")

    w = bench("night-broken")
    with open(os.path.join(w.base, rm.STATE), "w") as fh:
        fh.write("{")
    w.a_night(night)
    ok(w.repeats and os.path.exists(os.path.join(w.base, rm.STATE + ".unreadable")), "night: an unreadable state file is put aside and costs nothing")
    w = bench("night-fault")
    with mock.patch.object(rm, "due", side_effect=RuntimeError("boom")):
        w.a_night(night)
    ok(not w.repeats and lines(w)[0][0] == "CONFIG" and "next: python3 scripts/repeat_moved.py plan --device pixel11pro" in lines(w)[0][1],
       f"night: a fault leaves one line with the next step ({lines(w)})")


def three_nights(tmp):
    """Three nights of the schedule with its 1,024 / 256 lists still to run and a moved pin that has much to repeat."""
    print("--- the nights of the 1,024 / 256 protocol lists, with repeats waiting")
    monday = datetime.datetime(2099, 1, 5)
    for key, free, there, done in (("s26", 79.6, ("t", "qwen06", "qwen17"), ("t", "qwen06", "qwen17", "stress")), ("pixel8a", 25.0, ("t",), ()), ("pixel11pro", 250.0, ("t",), ("t",))):
        got = {}
        for switch in (0, 60):
            w = RepeatWeek(tmp, f"three-{key}-{switch}", key, free, there, jobtest.night_tree(tmp), switch)
            files = {tag: f for f, tag in w.tags.items()}
            for n, tag in enumerate(done or ("t",)):
                at = monday + datetime.timedelta(days=1 if done else -6, hours=2, minutes=n)
                pins, w.pins = w.pins, dict(w.pins, **{"litert-lm": "v0.0.1"})
                w.measure(files[tag], f"{at - datetime.timedelta(days=7):%F}-dashboard-v1-{key}-{tag}-android", at - datetime.timedelta(days=7))
                w.pins = pins
                first = len(w.rows)
                w.measure(files[tag], f"{at:%F}-dashboard-v1-{key}-{tag}-android", at)
                for r in w.rows[first:]:
                    r["decode_tps"] = f"{float(r['decode_tps']) * 0.9:.4f}"
                if done:
                    w.done[dj.campaign_rel(f"2099-01-06-dashboard-v1-{key}-{tag}", "android")] = (files[tag], at + datetime.timedelta(hours=5))
            w.seven(monday + datetime.timedelta(days=3), 3)
            got[switch] = w
        off, on = got[0], got[60]
        # where a list whose release waits for its second night goes first (first_when_due), the same lists run, in another order
        same = set(weekly(on)) == set(weekly(off)) if on.dev.get("first_when_due") else weekly(on) == weekly(off)
        ok(same and len(weekly(on)) >= 2 and on.low >= dj.free_floor_gb(on.dev) and on.said_of()
           and len({s.date() for s, *_ in on.repeats}) == len(on.repeats),
           f"three nights: {key}: every list runs at its minute ({ {t: [f'{a:%d %H:%M}' for a, _ in r] for t, r in weekly(on).items()} }; repeats "
           f"{[f'{s:%d %H:%M}' for s, *_ in on.repeats]})")


def rule_cases(tmp):
    """What a night's repeat may take: its minutes, the time that is left, the next firing's hours, the files the evening sent."""
    print("--- what a night's repeat may take")
    tree = jobtest.released_tree(tmp, "rule-released")[0]
    free, there = PHONES["pixel11pro"]
    night = SUNDAY + datetime.timedelta(days=3, hours=2)

    def bench(name, **k):
        w = RepeatWeek(tmp, "rule-" + name, "pixel11pro", free, there, tree, **{"change": few_moved, **k})
        at = SUNDAY + datetime.timedelta(days=2, hours=2)
        for i, (f, tag) in enumerate(w.tags.items()):
            w.done[dj.campaign_rel(f"2099-01-06-dashboard-v1-pixel11pro-{tag}", "android")] = (f, at + datetime.timedelta(minutes=i))
            with w.week_on(at):
                w.held(f)
        w.measure(next(f for f, tag in w.tags.items() if tag == "t"), "2099-01-06-dashboard-v1-pixel11pro-t-android", at)
        return w
    w, look = bench("time"), argparse.Namespace(only=None, release_by=None, line=True)
    with w.week_on(night):
        dues = rm.due(dj, w.schedule, w.key, w.dev, night)
        long_, short = (rm.choose(dj, w.schedule, w.key, w.dev, look, dues, left, 60) for left in (5 * 3600, 600))
        one = rm.choose(dj, w.schedule, w.key, w.dev, look, dues[:1], 5 * 3600, 180)[1]
        with mock.patch.object(rm, "longer_rests", lambda dj_, path: 777.0):
            more = rm.choose(dj, w.schedule, w.key, w.dev, look, dues[:1], 5 * 3600, 180)[1]
    ok(long_[0] and not short[0] and "10 are left" in next(iter(short[2].values()), ""),
       f"a repeat is chosen for the time that is left ({len(long_[0])} rows with five hours, {len(short[0])} with ten minutes: {next(iter(short[2].values()), '')})")
    ok(more > one + 700, f"the longer rests between launches count ({one:.0f} s, {more:.0f} s with 777 s of them)")
    rests = os.path.join(tmp, "rests.cells")
    got = []
    for second in (120, 600):
        with open(rests, "w", encoding="utf-8") as fh:
            fh.write(f"android llama.cpp m/a short-chat runs=1 cooldown=600 file=a.gguf\nandroid llama.cpp m/b short-chat runs=1 cooldown={second} file=b.gguf\n")
        got.append(rm.longer_rests(dj, rests))
    ok(got == [480, 0], f"a row rests as long as the row before it asked for ({got})")
    got = {}
    for name, opened in (("done", False), ("open", True)):
        w = bench("until-" + name)
        with mock.patch.object(rm, "week_open", lambda *a, o=opened: o), \
                mock.patch.object(rm, "sit", lambda *a, n=name: got.setdefault(n, a[-2]) and (0, "ok", "", False, False, False, {})):
            w.a_night(night)
    ok(got == {"done": w.dev["release_by"], "open": "05:28"}, f"while the week lacks a run a repeat ends before the phone's next firing ({got})")
    w = bench("turned-down")
    w.done.pop(next(c for c, (f, _) in w.done.items() if w.tags[f] != "t"))    # one list of the week is still to run
    w.dev["auto_window"] = "03:00-04:00"
    w.a_night(night)
    said = [r["reason"] for r in w.said_of()]
    ok(not w.took and not w.repeats and len(said) == 1 and dj.outside_window(w.dev, night) in said[0] != "", f"a phone outside its hours gets no repeat ({said})")
    sent, notes = {}, {}
    for switch in (0, 60):
        w = bench(f"send-{switch}", switch=switch)
        for path in [x for x in w.phone.files if "LFM3" in x or "Qwen3" in x]:
            del w.phone.files[path]
            w.phone.marks.pop(path, None)
        with w.week_on(night):
            anchors = {c.path for c in dj.part_copies(w.schedule["anchors"], w.dev)}
        before = set(w.phone.files)
        w.an_evening(night - datetime.timedelta(hours=5, minutes=30))
        sent[switch] = {w.phone.name(x) for x in set(w.phone.files) - before - anchors}
        w.a_night(night)
        with w.week_on(night):
            notes[switch] = (rm.brought(dj, w.key), {w.phone.name(x) for x in set(w.phone.files) - before - anchors}, len(w.repeats),
                             [x[2] for x in w.repeats])
    ok(not sent[0] and sent[60] and notes[60][2] == 1 and sent[60] <= notes[60][0],
       f"the evening sends the files of the night's repeat, and only with the switch ({sent}; {notes[60][2]} repeat)")
    new = {n for n in notes[60][1] if "cachebuilt" not in n and "marker" not in n}
    ok(new <= notes[60][0], f"all that a repeat left on the phone is noted ({sorted(new - notes[60][0])})")
    ok(notes[60][3] == ["0"], f"the gate's block re-runs are off in a repeat ({notes[60][3]})")


def switch_cases(tmp):
    print("--- the switch and the command")
    ok(switches.OFF["repeat_minutes"] == 0 and switches.read(os.path.join(ROOT, "ops/autopilot/switch.json")).values["repeat_minutes"] == 0
       or os.path.exists(os.path.join(ROOT, "ops/autopilot/switch.local.json")), "the switch is off as committed")
    path = os.path.join(tmp, "switch.json")
    for value, want in ((60, [60, 70, 60]), (0, [0, 0, 0])):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"repeat_minutes": value}, fh)
        with mock.patch.object(dj, "SWITCH", path):
            got = [rm.minutes_on(dj, dev) for dev in ({}, {"repeat_minutes": 70}, None)]
        ok(got == want, f"a phone's own minutes hold with the switch on, never with it off ({value}: {got})")
    import night_report
    at = datetime.datetime(2099, 1, 7, 7)
    rows = [dict(started=at, ended=at, device="repeat-s26", campaign="", verdict="NOTHING", words="nothing run, 1 due (x): no time", exit="0")]
    lines, found = night_report.other_programs({"s26": {}}, rows, at + datetime.timedelta(hours=1), at - datetime.timedelta(hours=9))
    ok(lines == ["repeat-s26: NOTHING, 07:00-07:00: nothing run, 1 due (x): no time"] and not found, f"the morning check shows the line as no fault ({lines})")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "repeat_moved.py"), "plan", "--device", "nobody"], capture_output=True, text=True)
    ok(p.returncode == 2 and "with a firing of its own" in p.stderr, "plan refuses a device without a firing of its own")


@gaptest.fixed_week
def full_night_cases(tmp):
    """The Galaxy S26 in a night with everything in it: a retake, the week's last list, which takes a quarter of an hour more than planned,
    a wanted pair and the page's open cells. Nothing takes the time of what comes before it, and the phone is free in time."""
    print("--- a night with everything in it")
    tree, _ = jobtest.released_tree(tmp, "full-released")
    free, there = PHONES["s26"]

    class Cells(gaptest.GapWeek):
        def __init__(self, tmp, job, key, name, free, there, tree=ROOT):
            super().__init__(tmp, key, name, free, there, (gaptest.ORT, gaptest.ET), not_here=("Qwen3-4B-ONNX",))

    class Full(RepeatWeek, Cells):
        def run(self, cells, *a, **k):
            begin, rc = self.clock.now(), super().run(cells, *a, **k)
            self.made = [*getattr(self, "made", []), ("anchor" if cells == self.schedule["anchors"] else "week" if cells in self.tags else "repeat" if rm.is_list(cells)
                                                      else "cells" if gf.is_list(cells) else "retake", begin, self.clock.now())]
            return rc

        def measure(self, cells, camp, begin):
            if cells in self.tags or rm.is_list(cells):     # the others' records are no session of the week
                super().measure(cells, camp, begin)
    night, at = SUNDAY + datetime.timedelta(days=3, hours=2), SUNDAY + datetime.timedelta(days=2, hours=2)
    for last in ("qwen06", "b2"):
        w = Full(tmp, f"full-{last}", "s26", free, there, tree, change=few_moved)
        w.dev["repeat_minutes"] = 120      # one pair of this list and its anchors, whatever the schedule gives the phone
        w.land(tree, SUNDAY)
        for i, (f, tag) in enumerate(w.tags.items()):
            if tag == last:
                w.need[f] += 900
            else:
                w.done[dj.campaign_rel(f"2099-01-06-dashboard-v1-s26-{tag}", "android")] = (f, at + datetime.timedelta(minutes=i))
        w.measure(next(f for f, tag in w.tags.items() if tag == "t"), "2099-01-06-dashboard-v1-s26-t-android", at)
        for f in w.tags:
            with w.week_on(at):
                w.held(f)
        with w.week_on(night):
            lines = rm.lines_of(dj, w.schedule, w.dev)
        beside = [c for _, _, c, _ in lines if c["opts"].get("beside")]
        have, builds = {rm.slot(c) for c in beside}, {c["base_arm"]: c["opts"]["engine-build"] for c in beside}
        path, c, pinned = next((path, c, line) for path, _, c, line in lines if c["arm"] in builds and rm.slot(c) not in have and not c["anchor"]
                               and c["task"] == "short-chat" and "engine-build" not in c["opts"])
        pair = {"cells": path, "pinned": pinned, "beside": f"{pinned} engine-build={builds[c['arm']]} beside=v99.0.0"}
        w.retake(night - datetime.timedelta(hours=12), pinned)
        with mock.patch.dict(sys.modules, {"release_road": types.SimpleNamespace(wanted=lambda *a: [pair])}):
            w.an_evening(night - datetime.timedelta(hours=5, minutes=30))
            w.a_night(night)
        made = [m for m in w.made if m[0] != "anchor"]
        ok([m[0] for m in made] == ["retake", "week", "repeat", "cells"] and all(a[2] <= b[1] for a, b in zip(w.made, w.made[1:]))
           and made[-1][2] <= night.replace(hour=7, minute=40),
           f"a full night ({last}): the retake, the week, the wanted pair, then the open cells, over by 07:40 ({[(k, f'{a:%H:%M}-{b:%H:%M}') for k, a, b in made]}; {[r['reason'] for r in w.said_of('')]})")


def first_day_cases(tmp):
    """The day a new version's lines came: the looks of a phone's firing by day in the hours that wait for it, and the night behind them."""
    print("--- the day a version came")
    tree, plain = jobtest.released_tree(tmp, "day-released")[0], str(jobtest.pinned_tree(tmp, "day-pinned"))
    free, there = PHONES["pixel11pro"]
    noon = SUNDAY + datetime.timedelta(days=2, hours=11, minutes=5)       # a Tuesday
    hours = {"days": list(dj.DAYS), "at": ["08:05", "11:05", "14:05"], "until": "19:45", "wait_minutes": 0, "only": "release"}
    books, asked = os.path.join(tmp, "bookings.sh"), os.path.join(tmp, "bookings.txt")
    with open(books, "w", encoding="utf-8") as fh:
        fh.write(f"#!/bin/sh\necho $1 $2\ncat {asked}\n")
    os.chmod(books, 0o755)

    def booked(*spans):
        with open(asked, "w", encoding="utf-8") as fh:
            fh.write("".join(f"{x}\n" for x in spans))
    booked()

    def bench(name, switch=180, room=None, **k):
        w = RepeatWeek(tmp, name, "pixel11pro", free, there, plain, 0, few_moved, first=180, **k)
        with open(w.switch, encoding="utf-8") as fh:
            values = json.load(fh)
        with open(w.switch, "w", encoding="utf-8") as fh:
            json.dump({**values, "first_day_minutes": switch}, fh)
        at = SUNDAY + datetime.timedelta(days=1, hours=2)
        for i, (f, tag) in enumerate(w.tags.items()):
            if tag in TEXT:
                w.done[dj.campaign_rel(f"2099-01-05-dashboard-v1-pixel11pro-{tag}", "android")] = (f, at + datetime.timedelta(minutes=i))
        for f in w.tags:
            with w.week_on(at):
                w.held(f)
        w.land(tree, noon)      # its caches are not there yet
        if room is not None:
            with w.week_on(at):
                w.phone.gb += dj.free_floor_gb(w.dev) + room - dj.PhoneNow(w.dev).free
        w.owed, w.posts = [], []
        return w

    def look(w, at=noon, came=("v99.0.0",), windows=(hours,), dry=False, books=books, **patches):
        """One firing by day at `at` -> its exit code. `came`: the versions whose lines came that day."""
        path, road = dj.local_path, types.SimpleNamespace(wanted=lambda *a: [], landed_on=lambda top, day: set(came) if day == noon.date() else set())
        args = argparse.Namespace(only="pixel11pro", cells=None, no_retake=False, dry_run=dry, post_page_out=None, part=None, no_page_commit=False, suffix=None,
                                  started_at=at, release_by=None, by_day=True, line=True)
        clock = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.sleep = w.pass_time
        with mock.patch.dict(sys.modules, {"release_road": road}), w.week_on(at, **{
                "time": clock, "day_hours": lambda schedule: {"pixel11pro": list(windows)}, "device_lock_holder": lambda k: None,
                "local_path": lambda key: books if key == "phone_bookings" else path(key), "after_phone": lambda more=False: w.posts.append(more),
                "take_owed": lambda *a: w.owed.append(at),
                "hold_acquire": lambda schedule, dev, line=None: w.join(schedule, dev, datetime.datetime.max, 0, ""), **patches}):
            return dj.day_firing(w.schedule, args)

    def said(w):
        return [(r["verdict"], r["reason"]) for r in w.ledger if "day" in r["reason"]]
    w = bench("day-one")
    ok([look(w, came=()), look(w, noon - datetime.timedelta(days=1)), look(bench("day-off", 0))] == [0, 0, 0] and not w.repeats and not said(w),
       "first day: no version came today, or the switch is off: nothing is measured and nothing said")
    ok(look(w, dry=True) == 0 and not w.repeats and not said(w), "first day: a dry run takes nothing and writes nothing")
    code = look(w)
    begin, end, *_ = w.repeats[0]
    name = " ".join(sorted({r["campaign"] for r in w.rows if "-repeat-day" in r["campaign"]}))
    ok(code == 0 and len(w.repeats) == 1 and begin >= noon and end <= noon + datetime.timedelta(hours=3) and [v for v, _ in said(w)] == ["OK"]
       and said(w)[0][1].startswith("first day: measured, ") and name, f"first day: its pairs are measured in one block, over in its minutes ({begin:%H:%M}-{end:%H:%M}; {said(w)}; {name})")
    ok(w.posts and all(w.posts), f"first day: the post waits for no gap with the firing: a later look sends what is left ({w.posts})")
    path = next(iter(glob.glob(os.path.join(w.base, "**", "repeat-day-2099-01-06-pixel11pro.cells"), recursive=True)), "")
    lines_ = [ln for ln in open(path, encoding="utf-8").read().splitlines() if ln and not ln.startswith("#")][1:] if path else []
    night = SUNDAY + datetime.timedelta(days=3, hours=2)
    with w.week_on(night):
        then, of = rm.first_pairs(dj, w.schedule, "pixel11pro", w.dev, night)
    ok(len(lines_) >= 4 and not {d.new for d in then} & set(lines_) and of["v99.0.0"][1] * 2 == len(lines_), f"first day: the night does not ask for them again ({len(lines_)} lines, {of})")
    w.an_evening(noon.replace(hour=20, minute=30))
    w.a_night(night)
    mine = [r["reason"] for r in w.said_of() if r["reason"].startswith("v99.0.0: first night")]
    ok(len(w.repeats) == 1 and not mine and w.took, f"first day: the night is the week's: the version has a number of the day on this phone ({mine}; {len(w.took)} lists)")

    w = bench("day-tries")
    codes, listed = [], []
    for h in (-3, 0, 3):
        codes.append(look(w, noon + datetime.timedelta(hours=h)))
        listed.append({os.path.basename(p): pathlib.Path(p).read_text(encoding="utf-8") for p in glob.glob(os.path.join(w.base, "**", "repeat-day-*.cells"), recursive=True)})
    ok(codes == [0] * 3 and len(w.repeats) == 2 and len(said(w)) == 2 and len(w.owed) == 2, f"first day: two blocks a day, and each later look sends the post that is owed ({len(w.repeats)}; {said(w)}; {len(w.owed)})")
    first, second = (f"repeat-day-2099-01-06-pixel11pro{x}.cells" for x in ("", "-2"))
    ok(sorted(listed[0]) == [first] and sorted(listed[-1]) == sorted([first, second]) and listed[-1][first] == listed[0][first] and listed[-1][second] != listed[0][first]
       and all(map(rm.is_list, listed[-1])), f"first day: each block has a list of its own, so the length of one says nothing of the next ({[sorted(x) for x in listed]})")

    # little room on the phone, and nothing there that the week is done with: the pairs that have it run
    rooms, done_with = {}, rm.done_with
    for more in (4.0, 2.0, 0.5):
        w = bench(f"day-room-{more:g}", room=more)
        with mock.patch.object(rm, "done_with", lambda *a: set()):
            look(w)
        path = next(iter(glob.glob(os.path.join(w.base, "**", "repeat-day-*.cells"), recursive=True)), "")
        ran = [c for c in rm.load_cells(path) if c["opts"].get("beside")] if path and w.repeats else []
        rooms[more] = [(c["model_id"].split("/")[1][:11], c["opts"]["backend"]) for c in ran], said(w)[-1][1]
    small = [("gemma-4-E2B", "gpu"), ("Qwen3.5-0.8", "cpu"), ("Qwen3.5-0.8", "gpu")]
    much, some, none = (made for made, _ in rooms.values())
    ok(much[:3] == [("gemma-4-E2B", "cpu"), *small[:2]] and some[:3] == small and ("gemma-4-E2B", "cpu") not in some and not none
       and "against the phone's floor" in rooms[0.5][1], f"first day: a phone with little room measures the pairs that have it ({rooms})")

    # no room at all, but models that only lists use which the phone has done this week: they go, and nothing else does
    w = bench("day-room-made", room=1.5)
    done = {f for f, tag in w.tags.items() if tag in TEXT}
    w.phone.files[jobtest.FakePhone.MODELS + "somebody_else_model.gguf"] = (10 ** 9, 1, "0")
    with w.week_on(noon):
        theirs = done_with(dj, w.schedule, "pixel11pro", w.dev, argparse.Namespace(cells=None), noon)
        still = dj.models_of(set(w.tags) - done, w.dev)
        # a pending retake of one of their rows: the models it needs, and what it is compared with, are not among them
        def models_in(line):
            path = os.path.join(tmp, f"one-{len(os.listdir(tmp))}.cells")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(line + "\n")
            return dj.models_of([path], w.dev)
        lines = [(f, ln.strip()) for f in sorted(done) for ln in open(os.path.join(ROOT, f), encoding="utf-8") if ln.startswith("android ") and "anchor=1" not in ln]
        home, row = next((f, ln) for f, ln in lines if models_in(ln) & theirs)
        entry = dict(dict.fromkeys(("model", "backend", "task", "identifier", "red_campaign", "line"), "x"), id="r1", row=row, cells_file=home, metrics=[])
        with mock.patch.object(dj, "retake_groups", lambda *a, **k: {None: [entry]}):
            waits = theirs - done_with(dj, w.schedule, "pixel11pro", w.dev, argparse.Namespace(cells=None), noon)
            needs, lists = models_in(row) & theirs, [n for n in os.listdir(dj.LOG_DIR) if n.startswith("rerun-")]
    ok(needs and needs <= waits and not lists, f"first day: a pending retake keeps its model, and to look for room writes no list ({sorted(needs)}; {lists})")
    had = set(w.phone.files)
    ok(look(w, dry=True) == 0 and set(w.phone.files) == had, "first day: a dry run takes no model off the phone")
    look(w)
    went = {w.phone.name(p).split("/")[0] for p in had - set(w.phone.files)}
    ok(theirs and not theirs & still and len(w.repeats) == 1 and went and all(dj.of_models(name, theirs) for name in went)
       and "somebody_else_model.gguf" not in went, f"first day: models that the week is done with make the room ({said(w)[-1:]}; {sorted(went)}; {len(theirs)})")

    # a post that takes most of an hour goes before the second block, which has the hours that are left then
    w, later = bench("day-post"), []
    look(w)
    look(w, noon + datetime.timedelta(hours=3), after_phone=lambda more=False: later.append(more) or w.pass_time(40 * 60))
    ok(len(w.repeats) == 2 and later[-1:] == [True] and w.repeats[1][0] >= noon + datetime.timedelta(hours=3, minutes=40) and w.repeats[1][1] <= noon.replace(hour=19, minute=45),
       f"first day: the second block begins behind the post of the first ({[f'{a:%H:%M}-{b:%H:%M}' for a, b, *_ in w.repeats]})")

    # where the hours of the week are open too, its lists have them, whatever becomes of a block
    of_week, both = dict(hours, at=["08:05", "11:05", "14:05"], until="15:05", wait_minutes=5), {}
    del of_week["only"]
    for name, switch, k in (("off", 0, {}), ("free", 180, {}), ("unread", 180, {"books": ""})):
        w = bench(f"day-both-{name}", switch)
        for h in (-3, 0, 3, 5):
            look(w, noon + datetime.timedelta(hours=h), windows=(of_week, hours), **k)
        both[name] = ({t: len(r) for t, r in w.took.items() if t != "repeat"}, [f"{a:%H:%M}" for a, *_ in w.repeats])
    ok(both["off"][0] and all(x[0] == both["off"][0] for x in both.values()) and [len(x[1]) for x in both.values()] == [0, 1, 0],
       f"first day: a release that came costs the week none of its lists by day, and its block comes behind them ({both})")

    kept = {}
    for name, needs in (("not needed", False), ("needed", True)):
        w, asked_ = bench("day-kept-" + name.replace(" ", "-")), []
        with mock.patch.object(dj, "kept_back_needed", lambda *a, needs=needs: asked_.append(a) or needs):
            look(w, windows=(dict(of_week, only="behind"), hours))
        kept[name] = [t for t in w.took if t != "repeat"] == [], len(w.repeats), bool(asked_)
    ok(kept == {"not needed": (True, 1, True), "needed": (False, 0, True)},
       f"first day: hours kept back for a week that is short without them are the week's when it needs them, and the block's when not ({kept})")

    w, why = bench("day-others"), {}
    for name, spans, at in (("now", ["11:00 11:30"], noon), ("odd", ["12:40"], noon), ("soon", ["11:40 13:00"], noon), ("evening", [], noon.replace(hour=19, minute=35)),
                            ("before", ["09:00 11:05", "12:40 13:00"], noon), ("late", [], noon.replace(hour=17, minute=30))):
        booked(*spans)
        w.ledger.clear()
        before = len(w.repeats)
        look(w, at)
        why[name] = (len(w.repeats) - before, said(w)[-1][1] if said(w) else "")
    booked()
    ok([n for n, _ in why.values()] == [0, 0, 0, 0, 1, 1] and "from 11:00 to 11:30" in why["now"][1] and "cannot be read" in why["odd"][1]
       and " are left" in why["soon"][1] and " are left" in why["evening"][1], f"first day: a booking keeps the phone, and so does one that cannot be read; no pair begins that has no time ({why})")
    over = [end for _, end, *_ in w.repeats]
    ok(over[0] <= noon.replace(hour=12, minute=30) and over[1] <= noon.replace(hour=19, minute=45), f"first day: a block is over before the next booking and before the hours are ({over})")
    w, why = bench("day-taken"), {}

    def busy(dev, dry, line=True):
        raise dj.Busy("another program waits: program A")
    timing = os.path.join(tmp, "timing.txt")
    for name, k in (("nobody", {"books": ""}), ("held", {"check_holds": busy}), ("behind", {"behind": lambda: "the checkout stayed behind origin/main: x"}), ("adb", {"android_state": lambda serial: None})):
        w.ledger.clear()
        look(w, **k)
        why[name] = said(w)[-1][1]
    ok(not w.repeats and all(words.startswith("first day: nothing run, ") for words in why.values()) and "program A" not in str(why), f"first day: the reasons not to begin ({why})")

    for path_ in [x for x in w.phone.files if "/engines/" in x or "gemma" in x or "Qwen" in x]:
        del w.phone.files[path_]
    with open(timing, "w", encoding="utf-8") as fh:
        fh.write("a run\n")
    w.ledger.clear()
    look(w, timing_run_file=lambda: timing)
    ok(not w.repeats and "a timing run uses this computer" in said(w)[-1][1], f"first day: nothing is sent while a timing run uses this computer ({said(w)})")
    look(w)
    ok(len(w.repeats) == 1 and not w.repeats[0][4], f"first day: else the build goes to the phone before the block ({said(w)[-1:]})")

    # a timing run that ends at 11:45: the look of 11:05 waits for it, and the block has the hours that are left then
    w, over = bench("day-timed"), noon.replace(minute=45)
    for path_ in [x for x in w.phone.files if "/engines/" in x or "gemma" in x or "Qwen" in x]:
        del w.phone.files[path_]
    with mock.patch.object(dj.adb_throttle, "TimingRun", lambda path: types.SimpleNamespace(on=lambda: dj.datetime.datetime.now() < over)):
        look(w)
    ok(len(w.repeats) == 1 and over <= w.repeats[0][0] <= over + datetime.timedelta(minutes=25) and w.repeats[0][1] <= over + datetime.timedelta(hours=3)
       and [v for v, _ in said(w)] == ["OK"], f"first day: a look waits for the end of a timing run, then measures ({[r[:2] for r in w.repeats]}; {said(w)})")
    with mock.patch.object(dj, "day_hours", lambda schedule: {"pixel11pro": [hours]}):
        ends = [rm.before_next_look(dj, w.schedule, "pixel11pro", noon.replace(hour=h), noon.replace(hour=19, minute=45)) for h in (11, 14)]
    ok([f"{e:%H:%M}" for e in ends] == ["14:03", "19:45"], f"first day: it waits up to the phone's next look by day ({ends})")

    w = bench("day-killed")
    with mock.patch.object(dj, "attempt", side_effect=KeyboardInterrupt), contextlib.suppress(KeyboardInterrupt):
        look(w)
    with w.week_on(noon), rm.state(dj, "pixel11pro", write=False) as mine:
        kept = mine["day"]
    ok(kept == {"date": "2099-01-06", "tries": 1}, f"first day: a block that was killed counts as one ({kept})")

    # the hours of a release are nobody else's: neither the evening's nor the ordinary firing's
    ordinary = dict(hours, until="12:30", wait_minutes=5)
    del ordinary["only"]

    def all_of(name, **parts):
        """Everything two days leave with the switch off: each file of the job's tree, the log, the ledger, what the phone ran and holds. With
        `parts` in the place of the first day's steps the hours that wait for a release are open too."""
        w = bench(name, 0)
        with mock.patch.multiple(rm, **parts) if parts else contextlib.nullcontext():
            for day in range(2):
                at = noon + datetime.timedelta(days=day)
                look(w, at, windows=(ordinary, hours) if parts else (ordinary,))
                w.an_evening(at.replace(hour=20, minute=30))
                w.a_night(night + datetime.timedelta(days=day))
        files = {}
        for folder, _, names in os.walk(w.base):
            for n in [n for n in names if ".lock" not in n]:        # those name a process
                path, size = os.path.join(folder, n), os.path.getsize(os.path.join(folder, n))
                with open(path, "rb") as fh:       # a stand-in of a model file has its size alone
                    files[os.path.relpath(path, w.base)] = fh.read().replace(os.fsencode(w.base), b"") if size < 1 << 22 else size
        said_ = re.sub(r"(?m)^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] ", "", w.said.getvalue()).replace(w.base, "")      # the log's own clock is the computer's
        ledger = [{k: v for k, v in row.items() if k not in ("started", "ended", "minutes")} for row in w.ledger]
        return files, said_, ledger, sorted(w.phone.files), [x[:2] for x in w.repeats], w.took
    never = mock.Mock(side_effect=AssertionError("the first day was asked"))
    one, two = all_of("day-same", booked=never, block=never), all_of("day-sane")
    differ = [n for n in one[0].keys() | two[0].keys() if one[0].get(n) != two[0].get(n)]
    differ += [name for name, a, b in zip(("the log", "the ledger", "the phone", "the repeats", "the runs"), one[1:], two[1:]) if a != b]
    ok(not differ and len(one[0]) > 5 and one[5] and not never.called,
       f"first day: with the switch off not one byte of what the job writes, says and sends is another one ({len(one[0])} files, {len(one[1])} characters, {sum(map(len, one[5].values()))} runs; differ: {differ[:5]})")
    with mock.patch.object(dj, "day_hours", lambda schedule: {"p": [hours, ordinary]}):
        ok([x[1].hour for x in dj.day_windows({}, "p", noon)] == [12] and [x[1].hour for x in dj.day_windows({}, "p", noon, "release")] == [19]
           and dj.day_window({}, "p", noon.replace(hour=15)) is None, "first day: hours that wait for a release are nobody else's")


def bookings_cases(tmp):
    """What the program that knows the phone's bookings may answer."""
    print("--- the phone's bookings")
    begin, got = SUNDAY + datetime.timedelta(hours=9), {}
    for name, text in {"free": "echo p 2099-01-04", "before": "echo p 2099-01-04; echo 08:00 09:00; echo 11:00 24:00", "now": "echo p 2099-01-04; echo 08:30 09:01",
                       "nothing": "true", "another day": "echo p 2099-01-05", "odd": "echo p 2099-01-04; echo from 9 to 10", "turned": "echo p 2099-01-04; echo 12:00 10:00",
                       "fails": "echo p 2099-01-04; exit 3"}.items():
        path = os.path.join(tmp, "book-" + name.replace(" ", "-"))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"#!/bin/sh\n{text}\n")
        os.chmod(path, 0o755)
        with mock.patch.object(dj, "local_path", lambda key, path=path: path):
            got[name] = rm.booked(dj, "p", begin)
    with mock.patch.object(dj, "local_path", lambda key: ""):
        got["none"] = rm.booked(dj, "p", begin)
    ok([n for n, (words, _) in got.items() if not words] == ["free", "before"] and got["free"][1] is None and got["before"][1] == begin.replace(hour=11)
       and got["now"][0] == "it is booked from 08:30 to 09:01", f"bookings: only a whole answer leaves the phone free ({got})")
    top = os.path.join(tmp, "road")
    for name, at, more in (("llama.cpp-b999", "2099-01-04 11:00:00", {}), ("litert-lm-v9.9.9-round2", "2099-01-04 08:00:00", {}), ("litert-lm-v9.9.8", "2099-01-03 23:59:00", {}),
                           ("litert-lm-v9.9.7", "2099-01-04 08:00:00", {"closed": "x"}), ("litert-lm-v9.9.6", None, {})):
        os.makedirs(os.path.join(top, "logs", "releases", name))
        with open(os.path.join(top, "logs", "releases", name, "STATE.json"), "w", encoding="utf-8") as fh:
            json.dump({"steps": {"landed": {"at": at}} if at else {}, **more}, fh)
    import release_road
    names = [f"results/raw/2099-01-06-dashboard-v1-p-repeat-day{x}-android" for x in ("", "-r2", "-anchor", "-r2-anchor")]
    ok(all(map(rm.is_campaign, names)), "first day: a block's records are no session of the week, whatever a killed one leaves")
    ok(release_road.landed_on(top, SUNDAY.date()) == {"b999", "v9.9.9"}, f"first day: the versions that came today ({release_road.landed_on(top, SUNDAY.date())})")



def older_cases(tmp):
    """The other direction of a pair: a previous release beside the pin."""
    import night_report
    import older_beside as ob
    import render_dashboard
    import render_leaderboard

    pin, old, sha = "v0.21.0", "v0.19.0", "a" * 64
    line = OLD + " runs=1 cooldown=180"
    other = OLD.replace("m/a ", "m/b ")
    desk = Desk(tmp, "older", NEW, OLD + " exclude-on=q:x;p:y", OLD + " context-tokens=512", line, other, device="Phone")
    os.makedirs(os.path.join(desk.root, "releases"))
    desk.write("android/engine-pins.json", json.dumps({"android_pins": {"litert-lm": pin}, "litert-lm": {old: {}}}))
    desk.write("releases/index.json", json.dumps({"latest": {"android-arm64": {old: {"standard": {"tag": old}}}}}))
    f = dict(id="first", arm="litert-lm-cpu", device_key=None, device="Phone", model_id="m/a", file="a.litertlm", context="",
             task="short-chat", metric="decode_tps", cell=None, alone=None, change_pct=-20, sha256=dict(older="b" * 64, newer=sha),
             older=dict(engine=old, value=100, sitting="before"), newer=dict(engine="v0.20.0", sitting="after", day="day two"))
    small = dict(f, id="small", model_id="m/b", change_pct=-8)
    args = argparse.Namespace(only="p", cells=None)
    ledger = []
    switch = os.path.join(desk.root, "switch.json")
    with mock.patch.multiple(dj, ROOT=desk.root, SWITCH=switch, LOG_DIR=desk.root, ledger=ledger.append), mock.patch.object(render_leaderboard, "_pin", return_value=pin):
        def ask(*falls):
            return ob.queue(dj, desk.schedule, "p", falls, {})
        got, closed = ask(small, dict(f, id="other metric", change_pct=12), f)
        ok([d.id for d, group in got] == ["first", "small"] and len(got[0][1]) == 2, "largest fall first, once per row")
        d = got[0][0]
        ok(not closed and d.old == OLD + " cooldown=180 runs=3" and d.new == d.old + f" engine-build={old} beside={old}"
           and d.release == pin, "null copy uses eligible row and current pin")
        path = rm.write_list(dj, desk.schedule, "p-older-0", desk.dev, "day", [d])
        dj.phone_runner()
        import run_campaign
        _, payload, _ = run_campaign.parse_cells(os.path.join(desk.root, path))
        ok([(i, c["opts"].get("beside")) for i, _, _, c in run_campaign.payload_schedule(payload)] ==
           [(1, None), (1, old), (2, old), (2, None), (3, None), (3, old)], "three rounds in turns")
        saved = dict(f, cell=dict(row=OLD + " runs=5", list="saved"))
        with mock.patch.object(ob, "lists", side_effect=AssertionError("saved row needs no scan")):
            ok("runs=5" in ask(saved)[0][0][0].new, "saved row keeps its longer run")
        changed_pin = ob.due(f, ob.find(f, "p", [("list", None, OLD + f" engine-build={old}")]),
                             {"android_pins": {"litert-lm": pin}, "litert-lm": {old: {}}}, {old: {"standard": {"tag": old}}})
        ok("engine-build" not in changed_pin.old, "an old list cannot override the pin")
        ok(not ask(dict(f, file="not on record"))[0] and "not on record" in ask(dict(f, file="not on record"))[1][0][1], "missing file name")
        gpu = OLD.replace("cpu", "gpu") + f" engine-build={pin}-pregpu"
        found = ob.find(dict(f, arm="litert-lm-gpu"), "p", [("list", None, gpu)])
        pins = {"android_pins": {"litert-lm": pin}, "litert-lm": {old: {}, old + "-pregpu": {}}}
        version = ob.due(f, found, pins, {old: {"pregpu": {"tag": old}}})
        ok(version and f"engine-build={pin}-pregpu" in version.old and f"engine-build={old}-pregpu" in version.new, "use the GPU builds when available")
        ok(not ob.due(f, found, pins, {}) and not ob.due(f, found, dict(pins, **{"litert-lm": {}}), {old: {"standard": {"tag": old}}}),
           "the archive and registered build are both required")
        ok(not ob.due(f, found, dict(pins, android_pins={"litert-lm": old}), {old: {"standard": {"tag": old}}}), "no pair against itself")
        with mock.patch.dict(desk.schedule["devices"], {"other": dict(desk.dev, identifier="Other")}):
            ok(ask(dict(f, device_key="other")) == ([], []), "another phone keeps its turn")
        ok(ob.queue(dj, desk.schedule, "p", [f], {"first": {"done": True}}) == ([], []), "an answered entry stays closed")
        for field, value in (("model_id", "m/c"), ("task", "long-context"), ("arm", "litert-lm-gpu"), ("file", "other")):
            ok(not ask(dict(f, **{field: value}))[0], "no match on " + field)
        for side in (0, 1):
            plans = [desk.schedule, dict(desk.schedule, devices={"p": dict(desk.dev, extra_cells=[])})]
            with mock.patch.object(dj, "schedule_at", lambda s, at: plans[0 if (at == datetime.datetime.min) == (side == 0) else 1]):
                ok(bool(ask(f)[0]), f"row only in schedule {side}")
        for why, overrides in (("back within", dict(alone=dict(value=95))), ("not on record", dict(sha256=dict(newer="not on record"))),
                               ("older build", dict(older=dict(engine="v0.20.1"))), ("llama.cpp", dict(arm="llama.cpp"))):
            ok(any(why in words for _, words in ask(dict(f, **overrides))[1]), "no pair for " + why)
        for platform, why in (("mac", "Mac"), ("ddp", "lab"), ("cloud", "rented")):
            ok(why in ob.reason(f, dict(platform=platform)), "leave out " + platform)
        ok(ob.room([]) == 3600 and ob.room([1000]) == 800 and ob.room([800, 900]) == 0, "one hour or two within half an hour")
        now = desk.night
        with mock.patch.object(ob, "night", return_value=True) as night, mock.patch.object(ob, "plan", return_value=[]) as plan:
            for on in (False, True):
                if on:
                    desk.write("switch.json", '{"older_beside": true}')
                ob.evening(dj, desk.schedule, "p", desk.dev, args, now, [])
                ob.firing(dj, desk.schedule, args)
                ok(plan.called == night.called == on, "only when switched on " + str(on))
        order = []
        with mock.patch.object(rm, "firing", lambda *a, first=False: order.append("first" if first else "repeat") or True), \
                mock.patch.object(dj, "week_firing", lambda *a: (order.append("week") or 0, True)), \
                mock.patch.object(ob, "night", lambda *a: order.append("older") or True), \
                mock.patch.object(dj.gap_fill, "firing", lambda *a: order.append("gap")):
            dj.own_sittings(desk.schedule, args)
        ok(order == ["first", "week", "repeat", "older", "gap"], "ordinary repeat keeps its turn")
        camp = "2016-01-05-dashboard-v1-p-repeat-android"
        current = rows_for(desk.cell(3), "Phone", camp, now, pin, 90, 500)
        past = rows_for(desk.cell(3), "Phone", camp, now + datetime.timedelta(minutes=1), old, 100, 500, tag=old)
        here = current[0]["campaign"]
        desk.records(current + past, model={"sha256": sha})
        before = rows_for(desk.cell(3), "Phone", "before", now, old, 100, 500)
        desk.records(before, system=("16", "patch one"))
        both = {here: current + past, "before": before}
        with mock.patch.object(changed, "verdict", wraps=changed.verdict) as judge, \
                mock.patch.object(ob.watch, "measured_beside", wraps=ob.watch.measured_beside) as pairs:
            text = ob.result(dj, d, f, both)
        ok(judge.called and pairs.called and text.startswith(f"On the present model file ({sha[:12]}), {pin} against {old}, in turns, 3 starts each:"),
           "pair with today's pin answers intermediate entry")
        ok("the model file changed on day two" in text and "security patch" in text and "patch one" in text and
           not re.search("confirm|explain|slower since", text), "file and patch changes named")
        for digest in ("", "b" * 64):
            desk.records(past[:1], model={"sha256": digest})
            ok(not ob.result(dj, d, f, both, here), "every start needs the same checksum " + digest[:1])
        desk.records(past, model={"sha256": sha})
        ok("security patch" in ob.result(dj, d, dict(f, why=["security patch changed"]), {here: current + past}), "patch noted without older records")
        desk.records(past, model={"sha256": "not on record"})
        desk.records(current, model={"sha256": "not on record"})
        ok(not ob.result(dj, d, f, both, here), "two unknown checksums never match")
        desk.records(current + past, model={"sha256": sha})
        with mock.patch.object(ob.watch, "measured_beside", return_value=[]):
            ok(not ob.result(dj, d, f, both), "the watcher has the last word")
        wrong = [dict(r, model_file="b.litertlm") for r in past]
        ok(not ob.result(dj, d, f, {here: current + wrong}), "another file cannot answer")
        ok(not ob.result(dj, d, dict(f, context="2048"), both), "another context cannot answer")
        switched = dict(f, sha256=dict(older=sha, newer="c" * 64), newer=dict(f["newer"], engine=pin))
        ok(not ob.result(dj, d, switched, both), "a pair before the file change is stale")
        day = min(r["timestamp"][:10] for r in current + past)      # the records' day, UTC
        ok("the model file changed on " + day in ob.result(dj, d, switched, both, here), "a new file in these runs is named")
        ok(not ob.result(dj, d, f, {here: current + past[:2]}), "two starts cannot answer")
        ok(not ob.result(dj, d, f, {here: current, "other": past}), "different nights cannot answer")
        desk.write(here + "/FAILURES.txt", f"litert-lm-cpu m/a short-chat file=a.litertlm beside={old} rc=69")
        ok("did not start" in ob.result(dj, d, f, {}, here), "failed load is an answer")
        ok(not dj.device_sessions(desk.schedule, current + past, {})["p"], "no weekly credit")
        ok(render_leaderboard.latest_session(past + current)[0] == current, "old side finishes last but never heads the table")
        desk.write("single.cells", OLD)
        desk.write("schedule.json", json.dumps(desk.schedule))
        summary = os.path.join(desk.root, "summary.csv")
        with open(summary, "w", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(past)
        table, _ = render_dashboard.build(os.path.join(desk.root, "single.cells"), os.path.join(desk.root, "schedule.json"), 7,
                                          now.date(), summary_csv=summary, raw_dirs=[])
        ok(table[0]["status"] == "missing", "old side alone gives the dashboard no number")
        desk.write("open-falls.json", json.dumps(dict(schema="bench-open-falls.v1", falls=[f, small])))
        with mock.patch.multiple(dj, load_rows=lambda: current + past, load_admission=lambda: {}), mock.patch.object(rm, "seconds_of", return_value=(300, path)):
            waiting = list(ob.choices(dj, desk.schedule, "p", desk.dev, args, now, True))
            ok([x[0].id for x in waiting] == ["small"], "an existing pair with the pin is never requested again")

        def choose():
            return list(ob.choices(dj, desk.schedule, "p", desk.dev, args, now, False))
        with mock.patch.multiple(dj, load_rows=lambda: [], load_admission=lambda: {}), \
                mock.patch.object(rm, "seconds_of", side_effect=lambda *a: (3481 if a[5][0].id == "small" else 3480, path)):
            ok([x[0].id for x in choose()] == ["first"] and len(ledger) == 1 and "over the 60" in ledger[0]["reason"], "reserve counts toward sixty")
            ob.reserve(dj, "p", dj.night_of(now), [f], 3600)
            with mock.patch.object(ob, "room", return_value=3600):
                ok(not choose(), "one try in a night even when time remains")
            ok(not choose() and len(ledger) == 1, "same night never retries")
            ob.finish(dj, "p", [([small], "already closed")])
            ok(len(ledger) == 1, "a second reader writes nothing")
            now += datetime.timedelta(days=1)
            ok(len(choose()) == 1, "another night gets the last try")
            ob.reserve(dj, "p", dj.night_of(now), [f], 3600)
            now += datetime.timedelta(days=1)
            ok(not choose() and not choose() and len(ledger) == 2 and "asked twice, no answer" in ledger[-1]["reason"], "two tries then one line")
            rows = [dict(device="older-p", ended=now, words=ledger[-1]["reason"])]
            ok(night_report.older_answers(rows, now) == [rows[0]["words"]] and not night_report.older_answers(rows, now + datetime.timedelta(days=1)),
               "only one morning carries exhaustion")
            ok(not night_report.older_answers(rows, now, now), "overlapping sheets never repeat exhaustion")
            ok(not night_report.older_answers([dict(rows[0], device="p")], now), "a weekly ledger line stays in its own report")

        # Two losses on a row may need different pairs, or different readings of the same pair.
        earlier = "v0.17.0"
        desk.write("android/engine-pins.json", json.dumps({"android_pins": {"litert-lm": pin}, "litert-lm": {old: {}, earlier: {}}}))
        desk.write("releases/index.json", json.dumps({"latest": {"android-arm64": {tag: {"standard": {"tag": tag}} for tag in (old, earlier)}}}))
        loss = dict(f, id="speed", change_pct=-12, newer=dict(f["newer"], value=88))
        prompt = dict(loss, id="prompt", metric="prefill_tps")
        pairs, _ = ask(loss, dict(prompt, older=dict(f["older"], engine=earlier)))
        ok(len(pairs) == 2, f"different older releases need separate pairs ({len(pairs)})")
        desk.write("open-falls.json", json.dumps(dict(schema="bench-open-falls.v1", falls=[loss, prompt])))
        with mock.patch.multiple(dj, load_rows=lambda: current + past, load_admission=lambda: {}):
            list(ob.choices(dj, desk.schedule, "p", desk.dev, args, now, False))
        ok(any("prefill_tps" in r["reason"] and "prompt" in r["reason"] for r in ledger),
           f"each answer names its own metric ({ledger[-1]['reason']})")

        # A later firing still has first claim on the phone for a weekly list.
        start = desk.night
        end = start + datetime.timedelta(hours=3)
        part = dj.Part("week", 0, "w", dj.WHOLE)
        phone = types.SimpleNamespace(lacks=lambda path: [])

        def candidates(*a):
            used = []
            for run in (d, got[1][0]):
                if ob.room(used) >= 900:
                    yield run, [f], 900, path, used

        class Clock(datetime.datetime):
            at = start

            @classmethod
            def now(cls, tz=None):
                return cls.at

        real_choices = ob.choices
        with mock.patch.object(ob, "choices", candidates), mock.patch.object(rm, "week_open", return_value=True), \
                mock.patch.object(dj.datetime, "datetime", Clock), mock.patch.object(rm, "sit", return_value=(0, "", "", True, False, False, {})) as sit, \
                mock.patch.multiple(dj, behind=lambda: "", outside_window=lambda *a: "", late_firing=lambda *a: "",
                                    next_firing=lambda *a: (start + datetime.timedelta(minutes=16)).astimezone(),
                                    release_deadline=lambda *a: end, android_state=lambda *a: "device", use_adb_server=lambda *a: None,
                                    android_side_builds_missing=lambda *a, **k: {}, PhoneNow=lambda *a: phone, load_rows=lambda: [],
                                    load_admission=lambda: {}, beside_out_before=lambda k: {}, beside_used=lambda k: {},
                                    part_state=lambda *a, **k: types.SimpleNamespace(word=dj.RUNS)):
            desk.write("open-falls.json", json.dumps(dict(schema="bench-open-falls.v1", falls=[dict(loss, id="twelve")])))
            with mock.patch.object(ob, "choices", real_choices), mock.patch.object(rm, "week_open", return_value=False), \
                    mock.patch.object(rm, "seconds_of", return_value=(18 * 60, path)):
                for minutes in (10, 50):
                    with mock.patch.object(dj, "release_deadline", return_value=start + datetime.timedelta(minutes=minutes)):
                        planned = ob.evening(dj, desk.schedule, "p", desk.dev, args, start, [])
                        ran = ob.firing(dj, desk.schedule, args)
                        ok(ran and bool(planned) == sit.called == (minutes == 50),
                           f"12 percent fall with {minutes} minutes left, 20 needed: plan {bool(planned)}, sit {sit.called}")
            sit.reset_mock()
            ok(not ob.plan(dj, desk.schedule, "p", desk.dev, args, start, [(part, 10000)]), "evening reserves weekly minutes")
            with mock.patch.object(ob, "choices") as choose:
                for serial in ("", None):
                    offline = dict(desk.dev, serial=serial)
                    if serial is None:
                        del offline["serial"]
                    ok(not ob.plan(dj, desk.schedule, "p", offline, args, start, [])
                       and ob.night(dj, dict(desk.schedule, devices={"p": offline}), args) and not choose.called,
                       "no older comparison without a serial")
            ob.night(dj, desk.schedule, args)
            ok(not sit.called, "no minute of the next weekly firing")
            with mock.patch.object(dj, "late_firing", return_value="late"), mock.patch.object(rm, "week_open", return_value=False):
                ok(ob.night(dj, desk.schedule, args) and not sit.called, "late firing keeps its hands off the phone")
            with mock.patch.object(rm, "week_open", return_value=False), mock.patch.object(ob, "reserve", return_value=1):
                ob.night(dj, desk.schedule, args)
            ok([x.args[6] for x in sit.call_args_list] == [60, 15], "second sitting has only the balance of thirty minutes")
            with mock.patch.object(rm, "week_open", return_value=False), mock.patch.object(ob, "reserve", return_value=1):
                for missing in (path, desk.schedule["anchors"]):
                    sit.reset_mock()
                    phone.lacks = lambda p: None if p == missing else []
                    ob.night(dj, desk.schedule, args)
                    ok(not sit.called, "both files must be staged " + ("anchor" if missing != path else "payload"))


CASES = {"older": older_cases, "whole": whole_pair_cases, "first-day": first_day_cases, "bookings": bookings_cases, "first": first_cases, "night-for": night_for_cases, "first-nights": first_night_cases, "full": full_night_cases, "due": due_cases, "wanted": wanted_cases, "wanted-nights": wanted_night_cases, "order": order_cases, "list": list_cases, "switch": switch_cases, "room": room_cases, "rules": rule_cases, "nights": night_cases, "three": three_nights, "weeks-s26": functools.partial(week_cases, key="s26"),
         "weeks-pixel8a": functools.partial(week_cases, key="pixel8a"), "order-s26": functools.partial(week_cases, key="s26", order=True),
         "order-pixel11pro": functools.partial(week_cases, key="pixel11pro", order=True), "weekdays": weekdays}


def names(args):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("case", nargs="*", choices=[*CASES, []], help="default: every case but weekdays")
    return ap.parse_args(args).case or [c for c in CASES if c != "weekdays"]


def main(names):
    # How far a place moves by itself is counted anew with every week's records, and which rows are due hangs on it. These made-up
    # weeks keep the counts of one day, so a new week cannot change what they expect.
    changed.MOVES = pathlib.Path(ROOT, "scripts", "testdata", "version-moves.json")
    changed._places.clear()
    changed._thin.clear()
    with tempfile.TemporaryDirectory(prefix="repeat-moved-selftest-") as tmp:
        for name in names:
            CASES[name](os.path.realpath(tmp))
    print(f"{len(jobtest._fails)} failed: {jobtest._fails}" if jobtest._fails else "all passed")
    return 1 if jobtest._fails else 0


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(names, main))
