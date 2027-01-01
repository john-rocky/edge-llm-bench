#!/usr/bin/env python3
"""Post made-up sittings through the command, with two local bare origins."""
import contextlib
import csv
import datetime
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

import dashboard_job as job
import dashboard_post as post
import held_rows_selftest as fixture
import other_repository as other
import session_check
import switches
import version_trigger
from dashboard_post_selftest import new_repo, sh, commit_paths, remote_main

DEVICES = {key: dict(identifier=key.upper(), display=key.title(), platform="android") for key in ("orchid", "fern")}


def git(folder, *args):
    return sh(str(folder), "git", *args)


class Week:
    def __init__(self, tmp, name, split=True, bench=None):
        self.b = bench if bench is not None else fixture.Bench(tmp, name)
        self.top = Path(self.b.top)
        self.dest = Path(tmp, name + "-runs")
        self.remote = str(self.dest) + ".git"
        new_repo(str(self.dest), self.remote)
        (self.dest / "README").write_text("Runs\n")
        commit_paths(str(self.dest), "Start", "README")
        self.start = self.b.head()
        self.switch = self.top / other.LOCAL
        self.switch.parent.mkdir(exist_ok=True, parents=True)
        schedule = self.top / "ops/dashboard-v1/schedule.json"
        schedule.parent.mkdir(exist_ok=True)
        schedule.write_text(json.dumps(dict(devices=DEVICES)))
        self.setting = dict(push_bench=True, held_rows=True)
        if split:
            self.setting["other_repository"] = dict(path=str(self.dest), devices=["orchid"])
        self.write()

    def write(self):
        self.switch.write_text(json.dumps(self.setting))

    def sitting(self, day, key="orchid", **kw):
        dirs = fixture.sitting(self.b.top, f"2026-11-{day:02}", **kw)
        out = []
        for rel in dirs:
            path = self.top / rel
            session = json.loads((path / "SESSION.json").read_text())
            new = rel.replace(session["device_key"], key)
            path = path.rename(self.top / new)
            for f in path.rglob("*.json"):
                f.write_text(f.read_text().replace(session["device_identifier"], key.upper())
                             .replace(session["device_display"], key.title()).replace(session["device_key"], key))
            out.append(new)
        return out

    def run(self, *args, code=0):
        p = subprocess.run([sys.executable, fixture.POST, *args], cwd=self.top, text=True, capture_output=True)
        assert p.returncode == code, p.stdout + p.stderr
        return p.stdout

    def clean(self):
        for sha in git(self.b.remote, "rev-list", f"{self.start}..main").splitlines():
            assert "orchid" not in git(self.b.remote, "show", "-s", "--format=%B", sha).lower()
            assert not sh(self.b.remote, "git", "grep", "-i", "orchid", sha, check=False)
        assert not git(self.dest, "status", "--porcelain")


def first(tmp):
    w = Week(tmp, "first")
    dirs = w.sitting(1)
    (w.top / ".git/info/exclude").write_text("/results/raw/*orchid*\n")
    w.run(*dirs)
    assert w.b.head() == w.start
    assert remote_main(w.remote) == git(w.dest, "rev-parse", "HEAD")
    assert "results/summary" not in git(w.dest, "log", "-1", "--format=%B")
    assert "ORCHID" in (w.dest / other.SUMMARY).read_text()
    assert "red: stub red" in w.b.ledger()[-1]["note"]
    history = other.red_tree(w.top, w.top, dirs, tmp)
    assert (history / other.SUMMARY).read_text().splitlines() == (w.dest / other.SUMMARY).read_text().splitlines()
    assert (w.top / other.SUMMARY).read_bytes() == (w.dest / other.SUMMARY).read_bytes()
    w.clean()


def job_here(w):
    return mock.patch.multiple(job, ROOT=w.b.top, LOG_DIR=str(w.top / post.LOG_REL), SWITCH=str(w.top / switches.SWITCH_REL),
                               SUMMARY_CSV=str(w.top / other.SUMMARY), SCHEDULE=str(w.top / "ops/dashboard-v1/schedule.json"))


def configuration(tmp):
    w = Week(tmp, "switch")
    twin = Path(tmp, "tree")
    git(w.top, "worktree", "add", "-q", "--detach", str(twin))
    for path, devices, word in [(w.dest, [], "nonempty"), (w.dest, ["fern", "fern"], "twice"),
                                (w.dest, ["lost"], "unknown"), (tmp, ["fern"], "checkout"),
                                (w.top / "ops", ["fern"], "inside"), (twin, ["fern"], "worktree")]:
        r = other.Route(w.top, dict(path=str(path), devices=devices))
        assert word in r.lost, r.lost
        assert bool(r.error) == (path == w.dest), (path, r.error, r.broken)
    # a place that cannot take them: these runs wait, the others go out as ever
    git(w.dest, "remote", "set-url", "--push", "origin", Path(w.b.remote).as_uri())
    sw = switches.read(str(w.top / switches.SWITCH_REL))
    assert "origin" in sw.values["other_repository"]["broken"] and sw.values["push_bench"] and not sw.state, sw
    p = subprocess.run([sys.executable, str(Path(fixture.POST).with_name("switches.py")), "--checkout", str(w.top)], text=True, capture_output=True)
    assert "NOT USABLE" in p.stdout or "not a checkout of the bench" in p.stderr, p.stdout + p.stderr
    mine = w.sitting(1)
    w.run(*mine, code=1)
    assert w.b.head() == w.start and len(w.b.ledger()) == 1 and "origin" in w.b.ledger()[-1]["note"]
    with job_here(w):
        assert job.owed_posts("orchid")
    w.run(*mine, *w.sitting(1, "fern"), code=1)
    assert w.b.head() != w.start and "FERN" in git(w.top, "show", "HEAD:" + other.SUMMARY)
    git(w.dest, "remote", "set-url", "--delete", "--push", "origin", ".*")
    w.run(*mine)
    assert remote_main(w.remote) == git(w.dest, "rev-parse", "HEAD") and (w.dest / mine[0]).is_dir()
    # nobody knows whose runs a wrong name means: everything is off
    w.setting["other_repository"]["devices"] = ["lost"]
    w.write()
    other._routes.clear()       # a process reads its own file once
    sw = switches.read(str(w.top / switches.SWITCH_REL))
    assert "unknown" in sw.state and sw.values == switches.OFF, sw
    before = w.b.head()
    w.run(*w.sitting(2, "fern"), code=1)
    assert w.b.head() == before
    w.clean()


def trial(tmp):
    w = Week(tmp, "trial")
    mine, theirs = w.sitting(1), w.sitting(1, "fern")
    with job_here(w):
        for key, dirs in (("orchid", mine), ("fern", theirs)):
            job.note_posts(key, [(dirs, [])])
            assert job.owed_posts(key)
        for rel in mine + theirs:
            path = w.top / rel / "SESSION.json"
            path.write_text(json.dumps(dict(json.loads(path.read_text()), trial=True)))
        assert job.owed_posts("orchid") and not job.owed_posts("fern")
    w.run(*mine, *theirs)
    assert w.b.head() == w.start == git(w.b.remote, "rev-parse", "main")
    assert remote_main(w.remote) == git(w.dest, "rev-parse", "HEAD") and all((w.dest / rel).is_dir() for rel in mine)
    assert "a trial, which is not published here" in w.b.ledger()[-1]["note"]
    with job_here(w):
        assert not job.owed_posts("orchid")
        for on in (False, True):
            with mock.patch.object(job, "TRIAL", on):
                job.write_session(theirs[0], {"admitted": True})
            assert ("trial" in json.loads((w.top / theirs[0] / "SESSION.json").read_text())) == on
    w.clean()


def identity(tmp):
    w = Week(tmp, "identity")
    r = other.route(w.b.top)
    path = w.top / "results/raw/day-orchid-run"
    path.mkdir(parents=True)
    assert r.owns(path)
    (path / "SESSION.json").write_text('{"device_key":"fern"}')
    assert not r.owns(path)
    record = path / "run.jsonl"
    record.write_text('{"device":"FERN"}\n{"device":{"modelIdentifier":"ORCHID"}}\n')
    assert r.owns(path)
    git(w.top, "add", str(record))
    tree = git(w.top, "write-tree")
    record.write_text("{}")
    assert "not published here" in other.guard(w.b.top, "HEAD", tree)
    why = post.make_index_commit(w.b.top, str(w.top / ".git/index"), w.start, "absent")[1]
    assert "not published here" in why
    # a table that is there already: no row more of such a device
    table = w.top / other.SUMMARY
    head = table.read_text().splitlines()[0].split(",")
    line = lambda campaign: ",".join(dict(device="ORCHID", campaign=campaign, source=campaign + "/a").get(k, "") for k in head)        # noqa: E731
    trees = []
    for campaigns in (["old"], ["old", "new"], ["old"]):
        table.write_text("\n".join([",".join(head), *map(line, campaigns)]) + "\n")
        git(w.top, "add", other.SUMMARY)
        trees.append(git(w.top, "write-tree"))
    git(w.top, "reset", "-q", "--", other.SUMMARY)
    git(w.top, "checkout", "-q", "--", other.SUMMARY)
    assert "gets a row" in other.guard(w.b.top, trees[0], trees[1])
    assert other.guard(w.b.top, trees[1], trees[2]) is None and other.guard(w.b.top, trees[0], trees[2]) is None
    path = "results/summary/own-past.json"
    cell = {"platform": "mac", "device": "ORCHID", "runtime": "mlx-swift", "model_id": "fake/ma",
            "task": "short-chat", "runs": ["first", "second"], "no": [[1, 0, 0, 0, 0]]}
    doc = {"schema": "own-past.v1", "metrics": [["prefill_tps"]], "reasons": ["the file changed"], "cells": [cell]}
    original = staged_tree(w, path, json.dumps(doc))
    doc["metrics"].insert(0, ["decode_tps"])
    doc["reasons"].insert(0, "the prompt changed")
    cell["no"] = [[1, 0, 0, 1, 1]]
    moved = staged_tree(w, path, json.dumps(doc))
    assert other.guard(w.b.top, original, moved) is None
    cell["runs"].append("third")
    more = staged_tree(w, path, json.dumps(doc))
    assert "gets a line" in (other.guard(w.b.top, moved, more) or "")
    cell["runs"].pop()
    doc["cells"].append(dict(cell, model_id="fake/mb"))
    new = staged_tree(w, path, json.dumps(doc))
    assert "gets a line" in (other.guard(w.b.top, moved, new) or "")
    git(w.top, "checkout", "-q", "HEAD", "--", path)
    git(w.top, "add", str(record))
    w.run("--left")
    assert w.b.head() == w.start
    git(w.top, "commit", "-qm", "results waiting")
    w.run("--left", code=1)
    assert remote_main(w.b.remote) == w.start


def failures(tmp):
    w = Week(tmp, "retry")
    dirs = w.sitting(1)
    with job_here(w):
        job._write_owed("orchid", [dict(dirs=dirs, tries=job.POST_TRIES, extra=[])])
        with mock.patch.object(job, "post_sitting") as attempt:
            job.post_owed("orchid")
            attempt.assert_not_called()
        job._write_owed("orchid", [])
        dirty = w.dest / "untracked"
        dirty.write_text("keep")
        w.run(*dirs, code=1)
        assert "dirty" in w.b.ledger()[-1]["note"] and dirty.read_text() == "keep"
        dirty.unlink()
        git(w.dest, "switch", "-q", "--detach")
        w.run(*dirs, code=1)
        git(w.dest, "switch", "-q", "main")
        away = w.dest.rename(w.dest.with_suffix(".away"))
        w.run(*dirs, code=1)
        away.rename(w.dest)
        assert len(w.b.ledger()) == 3 and job.owed_posts("orchid")
        refused = Path(w.remote, "hooks/pre-receive")
        refused.write_text("#!/bin/sh\nexit 1\n")
        refused.chmod(0o755)
        w.run(*dirs, code=1)
        assert job.owed_posts("orchid") and w.b.head() == w.start
        assert all((w.top / d).is_dir() and (w.dest / d).is_dir() for d in dirs)
        refused.unlink()
        # A second writer advances the remote after the refused push.
        peer = str(Path(tmp, "peer"))
        sh(tmp, "git", "clone", "-qb", "main", w.remote, peer)
        Path(peer, "note").write_text("keep")
        git(peer, "config", "user.name", "test")
        git(peer, "config", "user.email", "test@example.com")
        commit_paths(peer, "A note", "note")
        job.post_owed("orchid")
        assert not job.owed_posts("orchid") and (w.dest / "note").read_text() == "keep"
        assert remote_main(w.remote) == git(w.dest, "rev-parse", "HEAD")
        git(peer, "pull", "-q", "--ff-only", "origin", "main")
        Path(peer, "note").write_text("a later change")
        commit_paths(peer, "A later note", "note")
        ahead = remote_main(w.remote)
        w.run(*w.sitting(2))
        assert git(w.dest, "rev-parse", "HEAD^") == ahead
        assert (w.dest / "note").read_text() == "a later change"
    w.clean()


def rows_back(tmp):
    w = Week(tmp, "held")
    w.run(*w.sitting(1))
    dirs = w.sitting(8, speeds={fixture.A: 60})
    w.run(*dirs)
    row, = w.b.held()
    assert row["status"] == "again"
    assert (w.top / dirs[-1] / "REVIEW.md").exists()
    assert all((w.top / f).exists() and not (w.dest / f).exists() for f in row["sittings"][0]["files"])
    command = """import os, sys
sys.path.insert(0, sys.argv.pop(1))
import dashboard_post as post
post.ROOT = os.getcwd()
sys.exit(post.main())
"""
    p = subprocess.run([sys.executable, "-c", command, os.path.dirname(fixture.POST),
                        "--let-out", row["id"], "--why", "checked again"], cwd=w.top, text=True, capture_output=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert all((w.dest / f).exists() for f in row["sittings"][0]["files"])
    assert w.b.held()[0]["status"] == "out"
    assert w.b.head() == w.start
    w.clean()


def choices(w):
    with job_here(w):
        schedule = dict(devices=DEVICES, cells=fixture.CELLS)
        rows = job.load_rows()
        admitted = {r["campaign"]: True for r in rows}
        sessions = job.device_sessions(schedule, rows, admitted)
        monday = datetime.datetime(2026, 11, 2).astimezone()
        return sessions, {key: job.plan_left(schedule, dev, sessions[key], dict.fromkeys(admitted, fixture.CELLS),
                                              monday, {}, now=monday, can={}) for key, dev in DEVICES.items()}


def fire(w, tag, key, dirs):
    """Hand the measured parts to the job as the runner does at the end of a sitting."""
    dev, args = DEVICES[key], SimpleNamespace(dry_run=False, only=None if tag == "shared" else key)
    after = []
    with job_here(w), mock.patch.multiple(job, _AFTER=after, _LOCKS={".post.lock." + key: True}), \
            mock.patch.object(job, "phone_gate_env", return_value={}), mock.patch.object(job, "log"), \
            mock.patch.object(job, "attempt", return_value=(0, "done", dirs[-1], dirs)), \
            mock.patch.multiple(job, after_phone=mock.DEFAULT, ledger=mock.DEFAULT, open_log=mock.DEFAULT,
                                device_lock=lambda key: None, _unlock=mock.DEFAULT):
        job.owe_post(key, args, job.EXIT_OK, dirs)
        if tag == "day":
            job.take_owed(key, dev, args)
        elif tag == "retake":
            with mock.patch.object(job, "retake_file", return_value=(fixture.CELLS, tag, [])), \
                    mock.patch.object(job.regression_watch, "profile_plan", return_value=(None, "")), \
                    mock.patch.object(job.regression_watch, "finish_retakes"):
                assert job.retake_group({}, key, dev, args, [dict(id="one")], None) == 0
        elif tag == "gap":
            import gap_fill
            book = SimpleNamespace(dj=job, schedule={}, rows=lambda items: [])
            with mock.patch.object(gap_fill, "new_list", return_value=(fixture.CELLS, 1)), \
                    mock.patch.object(gap_fill, "gap_args", return_value=args):
                assert gap_fill.sit(book, key, dev, args, [], datetime.datetime.now()) == (0, True)
        elif tag in ("repeat", "first-day"):
            import repeat_moved as repeat
            with mock.patch.object(repeat, "write_list", return_value=fixture.CELLS), \
                    mock.patch.object(repeat, "sitting_args", return_value=args), \
                    mock.patch.object(job, "PhoneNow", return_value=SimpleNamespace(sizes={})):
                kind = repeat.DAY if tag == "first-day" else repeat.KIND
                assert repeat.sit(job, {}, key, dev, args, [], 60, dirs[-1].split("/")[2][:10], None, kind)[4]
        else:
            job.leave_post(key, dev, args, job.EXIT_OK, dirs)
        assert after
        for _, _, send in after:
            send()
        assert not job.owed_posts(key), (key, tag, w.b.ledger()[-1])
        assert w.b.ledger()[-1]["bench_commit"]


def week(tmp):
    a, b = Week(tmp, "split"), Week(tmp, "together", False)
    for day, tag in enumerate(("own", "shared", "day", "gap", "retake", "repeat", "first-day"), 2):
        dirs = a.sitting(day, tag=tag)
        if day in (2, 5, 8):
            dirs.extend(a.sitting(day, "fern", tag=tag))
        for d in dirs:
            shutil.copytree(a.top / d, b.top / d)
        for key in DEVICES:
            mine = [d for d in dirs if key in d]
            if mine:
                fire(a, tag, key, mine)
                fire(b, tag, key, mine)
        assert choices(a) == choices(b), tag
        for file in (a.top / "results/summary").iterdir():
            assert file.read_bytes() == (b.top / "results/summary" / file.name).read_bytes(), (tag, file)
    assert "ORCHID" not in git(a.top, "show", "HEAD:" + other.SUMMARY)
    assert "FERN" not in (a.dest / other.SUMMARY).read_text()
    with job_here(a):
        before = choices(a)
        git(a.top, "checkout", "HEAD", "--", "results/summary")
        assert choices(a) == before
        job.summary_again()
        assert (a.top / other.SUMMARY).read_bytes() == (b.top / other.SUMMARY).read_bytes()
    a.run(*a.sitting(9), *a.sitting(9, "fern"))
    assert len(a.b.ledger()) == len(b.b.ledger()) + 2
    a.clean()


def imports(tmp):
    import cloud_week_import_selftest as cloud
    top = Path(cloud.checkout(tmp))
    folder = Path(cloud.make(str(Path(tmp, "incoming")), list(cloud.MADE)[1]))
    unit = json.loads((folder / "SESSION.json").read_text())["device"]
    dest = Path(tmp, "peer")
    new_repo(str(dest), str(dest) + ".git")
    schedule = top / "ops/dashboard-v1/schedule.json"
    schedule.write_text(json.dumps(dict(devices={"flower": dict(platform="ddp", ddp_id=unit, identifier="FLOWER")})))
    (top / other.LOCAL).write_text(json.dumps(dict(other_repository=dict(devices=["flower"], path=str(dest)))))
    before = git(top, "rev-parse", "HEAD")
    code, _, text = cloud.call(str(top), str(folder))
    assert not code and git(top, "rev-parse", "HEAD") == before, text
    assert (dest / "results/raw" / folder.name / "SESSION.json").exists()
    assert not other.owed(top, "results/raw/" + folder.name, False)


def readers(tmp):
    import night_report as night
    import release_road
    import run_lines
    import week_news

    w = Week(tmp, "read")
    d = w.sitting(2)[1]
    w.run(*[str(p) for p in (w.top / "results/raw").iterdir()])
    name = os.path.basename(d)
    with job_here(w), mock.patch.object(night, "ROOT", w.b.top):
        probes = night.Probes()
        probes.run = lambda cmd: git(w.top, *cmd[1:])
        assert probes.on_main([name]) == {name}
        assert name in job.tracked_campaign_dirs()
        day = datetime.datetime(2026, 11, 2)
        session = json.loads((w.top / d / "SESSION.json").read_text())
        plan = dict(orchid=dict(tags={session["cells"]: "night"}))
        lines, _ = night.parts_of(day, day, [], {name: dict(session, at=day)}, w.b.ledger(), plan, {}, {},
                                  {name}, {}, [], [])
        assert "in the other repository" in lines[0], lines
        with mock.patch.object(probes, "on_main", return_value=set()):
            missing, _ = night.held_now(dict(devices=DEVICES, cells=fixture.CELLS), day, {name: dict(session, at=day)},
                                        [], w.b.ledger(), probes)
            assert "other repository" in missing[0]["why"] and "dashboard_post.py" in missing[0]["step"], missing
        now = datetime.datetime(2026, 11, 3, 9)
        with mock.patch.object(job, "register_devices"), mock.patch.object(job.device_ids, "merge"):
            nights = run_lines.Nights("2026-11-01", now)
            assert set(nights.schedule["devices"]) == {"fern"}
            assert not nights.line("2026-11-02", "lab phone")
        calls = []
        with mock.patch.object(night, "local_keys"), mock.patch.object(job, "local_path", return_value="call"), \
                mock.patch.object(subprocess, "run", side_effect=lambda *a, **k: calls.append(k["input"]) or SimpleNamespace(returncode=0)):
            night.call_out("Orchid " + str(w.dest))
        assert calls and "Orchid" in calls[0], "it goes to the person of this computer"
    for run, device in (("0001", "orchid"), ("0002", "fern")):
        path = Path(tmp, "state", run)
        path.mkdir(parents=True)
        (path / "claim.json").write_text(json.dumps(dict(kind="first", epoch=1, devices=[device])))
        (path / "line.tsv").write_text(run)
    facts = {}
    with mock.patch.object(week_news, "ROOT", w.b.top):
        week_news.collect(week_news.Folder(tmp), 2, facts)
    assert facts["lines"] == ["0002"]
    # Read the remote even when the working copy says something different.
    version = "v0.22.0"
    failures = w.dest / "results/summary/beside-failures.csv"
    failures.write_text("day,campaign,device,platform,runtime,beside_version\n"
                        f"2026-11-02,{d},ORCHID,android,litert-lm-cpu,{version}\n")
    (w.dest / d / "app-path-android/FAILURES.txt").write_text(f"lost beside={version}\n")
    commit_paths(str(w.dest), "One failure", "results")
    failures.write_text("")
    with mock.patch.object(sys, "path", list(sys.path)):
        road = release_road.Road(w.b.top)
    rel = SimpleNamespace(version=version, runtime="litert-lm", state={}, step=lambda _: dict(at="2026-11-01"),
                          request=dict(platforms={"android": dict(twins=1)}, pinned="v9.1.0",
                                       beside=dict(phones={"orchid": dict(display="Orchid", lines=1)})),
                          request_dir=tmp, save=lambda **kw: None)
    tip = w.b.head()
    assert road.vt is version_trigger
    assert [road.reason("a row is slower", by) for by in ("a person", "the first nights")] == ["taken out with the drop command", "the first nights"]
    assert "ORCHID" in road.show(tip, other.SUMMARY)
    assert road.show(tip, f"{d}/app-path-android/FAILURES.txt") == f"lost beside={version}\n"
    assert road.rows(tip)[0]["device"] == "ORCHID" and road.admitted(tip, d)
    assert road.nights(rel, tip)["orchid"] == [("2026-11-02", name, 0, 1)]
    road.no_room(rel, tip)
    assert len(road.failures(rel, tip)) == 1
    assert not road.numbers(rel, tip)["whole"]
    assert "Orchid" in Path(tmp, "NUMBERS.md").read_text(), "a file of this computer"
    export = Path(tmp, "export.py")
    export.write_text("""from pathlib import Path
import sys
bench = Path(sys.argv[-1])
assert not (bench / 'ops/autopilot/switch.local.json').exists()
assert not any((bench / 'results/raw').glob('*orchid*'))
Path(sys.argv[2], 'sample').write_bytes((bench / 'results/summary/device-runs.csv').read_bytes())
""")
    road.paths["version_exporter"] = str(export)
    road.export_on, road.dry, road.sw["push_page"] = True, False, True
    road._page = dict(takes=True, repo=tmp)
    with mock.patch.object(road, "gap"):
        road.export()
    assert "ORCHID" not in Path(tmp, "sample").read_text()


def held_again(tmp):
    w = Week(tmp, "again")
    stopped, waiting = w.sitting(2), w.sitting(3)
    yesterday = datetime.datetime.now() - datetime.timedelta(days=1)
    for d in stopped:
        (w.top / d / post.REVIEW).write_text(post.REVIEW_MARK + "\n")
    post.write_ledger(w.b.top, dict(started=post.held.now_text(yesterday), dirs=" ".join(map(os.path.basename, stopped)),
                                    note=post.HOOK_STOPS + "wait"))
    read = {os.path.basename(d): post.held.read_dir(w.b.top, os.path.basename(d), []) for d in waiting}
    post.held.save(w.b.top, [dict(post.held.sitting_entry(read, ["wait"], now=yesterday), always=True, sound=True)])
    w.run(*w.sitting(4, "fern"))
    assert all((w.dest / d / "SESSION.json").is_file() for d in stopped + waiting)
    assert not any((w.dest / d / post.REVIEW).exists() for d in stopped)
    assert w.b.held()[0]["status"] == "out"
    w.clean()


def message(tmp):
    w = Week(tmp, "word")
    dirs = w.sitting(3)
    for d in dirs:
        path = w.top / d / "SESSION.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), device_display="Orchid 25%")))
    before = remote_main(w.remote)
    w.run(*dirs, code=1)
    assert "percentage" in w.b.ledger()[-1]["note"] and remote_main(w.remote) == before
    w.clean()


def lab(tmp):
    w = Week(tmp, "lab")
    dirs = w.sitting(3)
    key, dev = "orchid", dict(DEVICES["orchid"], platform="ddp")
    with job_here(w), mock.patch.object(job, "ddp_sitting", return_value=(0, "done", dirs[-1], dirs)), \
            mock.patch.object(job, "pins_taken"), mock.patch.object(job, "ledger"):
        assert job.ddp_slot({}, key, dev, SimpleNamespace(dry_run=False)) == 0
        assert not job.owed_posts(key)
    assert (w.dest / dirs[-1] / "SESSION.json").is_file()
    w.clean()


def left(tmp):
    w = Week(tmp, "left")
    dirs = w.sitting(1)
    w.setting["push_bench"] = False
    w.write()
    w.run(*dirs)
    assert not other.owed(w.top, dirs[0], False) and other.owed(w.top, dirs[0], True)
    w.setting["push_bench"] = True
    w.write()
    w.run("--left")
    assert not other.owed(w.top, dirs[0], True)
    assert w.b.head() == w.start
    w.clean()


def recovery(tmp):
    w = Week(tmp, "recover")
    git(w.dest, "remote", "remove", "origin")
    dirs = w.sitting(2)
    user = "testaccount"
    (w.top / dirs[-1] / "log.txt").write_text("/Users/" + user + "/work")
    w.run(*dirs, "--user", user)
    assert (w.dest / dirs[-1] / "log.txt").read_text() == "/Users/USER/work"
    assert not other.owed(w.top, dirs[-1], True)
    old, new = git(w.dest, "rev-parse", "HEAD^"), git(w.dest, "rev-parse", "HEAD")
    journal = w.dest / ".git/dashboard-post.pending"
    journal.write_text(old + " " + new)
    (w.dest / dirs[-1] / "SESSION.json").unlink()
    w.run(*dirs)
    assert not journal.exists() and (w.dest / dirs[-1] / "SESSION.json").is_file()
    assert git(w.dest, "rev-parse", "HEAD") == new
    guard = w.dest / ".git/hooks/pre-commit"
    guard.write_text("#!/bin/sh\necho 'no space left' >&2\nexit 1\n")
    guard.chmod(0o755)
    next_dirs = w.sitting(3)
    w.run(*next_dirs, code=1)
    assert "no space left" in w.b.ledger()[-1]["note"] and not (w.dest / next_dirs[0]).exists()
    guard.unlink()
    w.run(*next_dirs)
    assert w.b.head() == w.start
    w.clean()


class ShortWeek(Week):
    def __init__(self, tmp, name, split=True, small=False):
        bench = None
        if small:
            top = str(Path(tmp, name))
            remote = top + ".git"
            new_repo(top, remote)
            Path(top, "README").write_text("Bench\n")
            commit_paths(top, "Start", "README")
            bench = SimpleNamespace(top=top, remote=remote, head=lambda: git(top, "rev-parse", "HEAD"))
        with mock.patch.multiple(fixture, PIN="v0.22.0", NEW="v9.1.0", write=self.write_fixture):
            super().__init__(tmp, name, split, bench)

    write_file = staticmethod(fixture.write)

    @staticmethod
    def write_fixture(path, text, mode="w"):
        if str(path).endswith(".json"):
            text = text.replace('"b100"', '"b99999"')
        ShortWeek.write_file(path, text, mode)

    def sitting(self, day, key="orchid", **kw):
        with mock.patch.multiple(fixture, PIN="v0.22.0", NEW="v9.1.0", write=self.write_fixture):
            return super().sitting(day, key, rows=(fixture.A,), **kw)

    def split(self):
        self.setting["other_repository"] = dict(path=str(self.dest), devices=["orchid"])
        self.write()

    def stop(self, *devices):
        path = self.top / "devices/unpublished.tsv"
        path.parent.mkdir(exist_ok=True)
        path.write_text("Device\n" + "\n".join(devices) + "\n")


def ignored_sittings(tmp):
    """An ignored sitting goes to the other repository and the job can still read it."""
    w = ShortWeek(tmp, "ignored")
    dirs = w.sitting(1)
    with (w.top / ".gitignore").open("a") as out:
        out.write("/results/raw/**/*orchid*/\n/results/raw/**/pulled/\n")
    file = w.top / dirs[-1] / "pulled/dump"
    file.parent.mkdir()
    file.write_text("leave here")
    assert git(w.top, "check-ignore", dirs[0])
    w.run(*dirs)
    assert all((w.dest / d / "SESSION.json").is_file() for d in dirs)
    assert not (w.dest / file.relative_to(w.top)).exists()
    git(w.top, "restore", "--", "results/summary")
    with job_here(w):
        assert {r["campaign"] for r in job.load_rows()} == set(dirs)
    assert remote_main(w.b.remote) == w.start


def destination_branch(tmp):
    """A sitting waits when the other checkout is on a branch other than main."""
    w = ShortWeek(tmp, "branch", small=True)
    git(w.dest, "switch", "-qc", "draft")
    dirs = w.sitting(1)
    _, why = check_history(w, dirs)
    assert "must be on main" in why, why
    assert not git(w.remote, "branch", "--list", "draft")
    with job_here(w):
        assert job.owed_posts("orchid")


def check_history(w, dirs):
    rows, notes = [], []

    def checked(top, dirs, sw, args, row, tmp, said, *rest):
        rows.extend(other.history(top, []))
        notes.extend(said)
        return 0

    args = SimpleNamespace(dry_run=False, user="testaccount", allow_subset=False)
    with mock.patch.object(post, "post_checked", side_effect=checked):
        try:
            post.post(w.b.top, dirs, w.setting, args, {}, None)
        except ValueError as error:
            notes.append(str(error))
    return rows, "; ".join(notes)


def history_without_table(tmp):
    """The other repository asks for a rebuild when its table is gone but its runs remain."""
    w = ShortWeek(tmp, "missing", small=True)
    dirs = w.sitting(1)
    file = w.dest / dirs[0] / "SESSION.json"
    file.parent.mkdir(parents=True)
    file.write_text('{"device_key":"orchid"}\n')
    commit_paths(str(w.dest), "Leave only the runs", dirs[0])
    _, why = check_history(w, dirs)
    assert "history is missing its table" in why, why


def first_tables(tmp):
    """The command writes the tables that a post builds, for a checkout that has its runs and no table yet."""
    w = ShortWeek(tmp, "tables")
    w.run(*w.sitting(1))
    want = {p.name: p.read_bytes() for p in (w.dest / "results/summary").iterdir()}
    assert "device-runs.csv" in want
    git(w.dest, "rm", "-rq", "results/summary")
    git(w.dest, "commit", "-qm", "Leave only the runs")
    subprocess.run([sys.executable, str(w.top / "scripts/other_repository.py"), str(w.dest)], check=True, capture_output=True)
    assert {p.name: p.read_bytes() for p in (w.dest / "results/summary").iterdir()} == want


def first_sitting_history(tmp):
    """An uncommitted local table supplies no history for the first post to the other repository."""
    w = ShortWeek(tmp, "first-history", small=True)
    first, second = w.sitting(1), w.sitting(8, speeds={fixture.A: 60})
    staged_tree(w, other.SUMMARY, f"device,campaign\nORCHID,{first[-1]}\n")
    rows, why = check_history(w, second)
    assert not rows and "no history in the other repository" in why, (rows, why)


def history_at_origin(tmp):
    """The checker sees an earlier sitting on the other origin even when the checkout is behind."""
    w = ShortWeek(tmp, "earlier", small=True)
    first, second = w.sitting(1), w.sitting(8, speeds={fixture.A: 60})
    file = w.dest / other.SUMMARY
    file.parent.mkdir(parents=True)
    file.write_text(f"device,campaign\nORCHID,{first[-1]}\n")
    commit_paths(str(w.dest), "Earlier sitting", other.SUMMARY)
    git(w.dest, "reset", "-q", "--hard", "HEAD^")
    git(w.dest, "update-ref", "refs/remotes/origin/main", "HEAD")
    rows, why = check_history(w, second)
    assert [row["campaign"] for row in rows] == [first[-1]], why
    assert "history checked against both repositories" in why


def ordinary_ignored_file(tmp):
    """An ordinary sitting still respects the checkout's local Git exclusions."""
    w = ShortWeek(tmp, "ordinary", small=True)
    rel = w.sitting(1, "fern")[-1]
    (w.top / ".git/info/exclude").write_text("local-note\n")
    path = w.top / rel / "local-note"
    path.write_text("keep here")
    files = post.files_of(w.b.top, rel)
    assert files and path.relative_to(w.top).as_posix() not in files


def device_in_message(tmp):
    """The post refuses a message that names a device sent elsewhere."""
    w = ShortWeek(tmp, "message", small=True)
    staged_tree(w, "results/raw/ordinary/SESSION.json", '{"device_key":"fern"}\n')
    message = Path(tmp, "message.txt")
    message.write_text("Fern sitting after Orchid\n")
    commit, why = post.make_index_commit(w.b.top, str(w.top / ".git/index"), w.start, str(message))
    assert commit is None and "message names a device" in why, why


def staged_tree(w, path, text):
    file = w.top / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    git(w.top, "add", "--", path)
    return git(w.top, "write-tree")


def changed_record(tmp):
    """A changed record in an ordinary sitting cannot name a device sent elsewhere."""
    w = ShortWeek(tmp, "changed", small=True)
    path = "results/raw/ordinary/SESSION.json"
    staged_tree(w, path, '{"device_key":"fern"}\n')
    git(w.top, "commit", "-qm", "Ordinary sitting")
    tree = staged_tree(w, path, '{"device_key":"orchid"}\n')
    assert path in (other.guard(w.b.top, "HEAD", tree) or "")


def replayed_message(tmp):
    """A replay into a new parent checks the message that it would commit."""
    w = ShortWeek(tmp, "replay", small=True)
    base = w.start
    staged_tree(w, "results/raw/ordinary/SESSION.json", '{"device_key":"fern"}\n')
    git(w.top, "commit", "-qm", "Orchid sitting")
    commits = [(w.b.head(), "Orchid sitting", "")]
    git(w.top, "switch", "-qc", "advance", base)
    staged_tree(w, "news", "A note\n")
    git(w.top, "commit", "-qm", "A note")
    with mock.patch.object(post, "rebuild_summary", return_value=(1, 1)):
        replay, why = post.replay(w.b.top, base, commits, commits, w.b.head(), str(Path(tmp, "replay-tree")))
    assert replay is None and "message names a device" in why


def changed_table_row(tmp):
    """Changing an existing row of a device sent elsewhere counts as adding a row."""
    w = ShortWeek(tmp, "table", small=True)
    path = other.SUMMARY
    prior = staged_tree(w, path, "device,campaign,source,task\nORCHID,one,one/a,short-chat\n")
    tree = staged_tree(w, path, "device,campaign,source,task\nORCHID,one,one/a,other-task\n")
    assert "gets a row" in (other.guard(w.b.top, prior, tree) or "")


def local_stop_and_route(tmp):
    """The local stop holds an ordinary sitting while the routed device can still post elsewhere."""
    w = ShortWeek(tmp, "two-settings", small=True)
    w.stop("Fern", "Orchid")
    away, ordinary = w.sitting(2), w.sitting(1, "fern")
    admitted = []

    def checked(top, dirs, sw, args, row, tmp, notes, user, busy, branch, did):
        admitted.extend(dirs)
        assert did["away"]
        return 0

    args = SimpleNamespace(dry_run=True, user="testaccount", allow_subset=False)
    with mock.patch.object(post, "post_checked", side_effect=checked):
        try:
            post.post(w.b.top, ordinary + away, w.setting, args, {}, tmp)
        except post.Usage as error:
            assert ordinary[0] in str(error)
        else:
            assert False, "the local stop did not hold the ordinary sitting"
    assert admitted == away


def archived_record(tmp):
    """A record in an archived attempts file is checked for its device."""
    w = ShortWeek(tmp, "archive", small=True)
    path = "results/raw/ordinary/old.ndjson.attempt1"
    tree = staged_tree(w, path, json.dumps([dict(device_identifier="ORCHID")]) + "\n")
    assert path in (other.guard(w.b.top, "HEAD", tree) or "")


def named_table(tmp):
    """A table whose filename names a device sent elsewhere is refused."""
    w = ShortWeek(tmp, "named", small=True)
    path = "results/raw/ordinary/orchid-time.csv"
    tree = staged_tree(w, path, "day\nMonday\n")
    assert path in (other.guard(w.b.top, "HEAD", tree) or "")


def busy_post(tmp):
    """An import that finds the post lock held stays on the device's list of posts to try again."""
    w = ShortWeek(tmp, "busy", small=True)
    dirs = w.sitting(1)
    lock, _ = post.take_lock(w.b.top, 0)
    with lock:
        w.run("--lock-timeout", "0", *dirs, code=1)
    with job_here(w):
        assert job.owed_posts("orchid")


def saved_sittings(w):
    sittings = []
    for day, key in ((1, "orchid"), (2, "fern")):
        path = f"results/raw/day-{key}/SESSION.json"
        staged_tree(w, path, json.dumps(dict(device_key=key)))
        git(w.top, "commit", "-qm", f"results day {day} {key}; text check 1/1; cpu-capped counted 0/1; "
            "FAILURES: none; results/summary rebuild deferred to the final replay commit")
        sittings.append(path)
    w.split()
    return sittings


def left_after_routing(tmp):
    """A retry sends the ordinary sitting and keeps the newly routed sitting due elsewhere."""
    w = ShortWeek(tmp, "routed", False, small=True)
    first, second = saved_sittings(w)

    def rebuilt(top, index, tree, head):
        Path(tree).mkdir()
        return 1, 1

    with mock.patch.object(post, "rebuild_summary", side_effect=rebuilt):
        sent = post.push_left(w.b.top, dict(push_bench=True, page_repo=None), {})
    assert sent and git(w.b.remote, "ls-tree", "main", second)
    assert not git(w.b.remote, "ls-tree", "main", first)
    with job_here(w):
        assert job.owed_posts("orchid")


def left_after_local_stop(tmp):
    """A retry keeps both a newly stopped sitting and a newly routed sitting off main."""
    w = ShortWeek(tmp, "stopped", False, small=True)
    first, _ = saved_sittings(w)
    w.stop("Fern")
    sent = post.push_left(w.b.top, dict(push_bench=True, page_repo=None), {})
    with job_here(w):
        assert job.owed_posts("orchid")
    assert sent is False and remote_main(w.b.remote) == w.start
    assert not git(w.b.remote, "ls-tree", "main", first)


def empty_history_table(tmp):
    """A table with only headings warns when the other repository already has runs."""
    w = ShortWeek(tmp, "headings", small=True)
    first, second = w.sitting(1), w.sitting(8, speeds={fixture.A: 60})
    session = w.dest / first[0] / "SESSION.json"
    session.parent.mkdir(parents=True)
    session.write_text('{"device_key":"orchid"}\n')
    table = w.dest / other.SUMMARY
    table.parent.mkdir(parents=True)
    table.write_text("device,campaign\n")
    commit_paths(str(w.dest), "Keep only the headings", first[0], other.SUMMARY)
    _, why = check_history(w, second)
    assert "missing from the other repository's history table" in why, why


def refused_sitting(tmp):
    """A refused routed sitting stays due even when holding rows is disabled."""
    w = ShortWeek(tmp, "refused", small=True)
    w.setting["held_rows"] = False
    w.write()
    dirs = w.sitting(1)
    results = [dict(name=Path(d).name, findings=[]) for d in dirs]

    def refuse(top, dirs, sw, args, row, tmp, notes, results, waived, branch, rows, hold_git, hold_message, did):
        return hold_message("the generated message carries a standing word")

    args = SimpleNamespace(dry_run=False, again=True, user="testaccount", allow_subset=False)
    with mock.patch.object(post, "check", return_value={"dirs": results}), mock.patch.object(post, "main_allow_list"), \
            mock.patch.object(post, "post_commit", side_effect=refuse):
        assert post.post(w.b.top, dirs, w.setting, args, {}, tmp) == 1
    with job_here(w):
        assert job.owed_posts("orchid")


def public_post(tmp):
    """Without a routing key an ordinary sitting makes one commit with its message and files."""
    w = ShortWeek(tmp, "public", False)
    dirs = w.sitting(1, "fern")
    raw = {p.relative_to(w.top).as_posix() for d in dirs for p in (w.top / d).rglob("*") if p.is_file()}
    with mock.patch.dict(os.environ, {"TZ": "Asia/Tokyo"}):
        w.run(*dirs)
    head = remote_main(w.b.remote)
    assert w.b.head() == head and git(w.top, "rev-parse", "HEAD^") == w.start
    assert w.b.message() == (
        "results 2026-11-01 Fern (FERN), litert-lm-cpu: v0.22.0, llama.cpp: b99999: "
        "2/2 configurations of `matrices/t.cells` in one dashboard-job run 02:00–03:00 JST "
        "(anchor admitted: anchor nominal, first session on this device; thermal nominal); "
        "text check 9/9; cpu-capped counted 0/9, past the limit of 0; FAILURES: none; "
        "results/summary rebuilt from the git index (1 -> 10 lines)"
    )
    changed = set(git(w.b.remote, "diff-tree", "--no-commit-id", "--name-only", "-r", head).splitlines())
    assert changed == raw | {other.SUMMARY, "results/summary/README.md", "results/summary/own-past.json"}
    table = csv.DictReader(git(w.b.remote, "show", f"{head}:{other.SUMMARY}").splitlines())
    assert {row["source"] for row in table if row["device"] == "FERN"} == {f for f in raw if f.endswith(".json") and not f.endswith("/SESSION.json")}
    assert git(w.remote, "rev-list", "--count", "main") == "1"
    w.stop("Moss")
    message = Path(tmp, "message.txt")
    message.write_text("A sitting of Moss\n")
    commit, why = post.make_index_commit(w.b.top, str(w.top / ".git/index"), w.start, str(message))
    assert commit is None and "message names a device" in why, why


def publication_guard(tmp):
    """The guard reads device identities, publication text and messages with either setting."""
    w = ShortWeek(tmp, "guard", False, small=True)
    w.stop("pixel8a")
    raw = "results/raw/ordinary/"
    staged_tree(w, raw + "engine.log", "The image has pixels.\n")
    staged_tree(w, raw + "plan.json", '{"exclude-on": "pixel8a:does-not-fit"}\n')
    staged_tree(w, raw + "SESSION.json", '{"device_key": "fern"}\n')
    staged_tree(w, "results/summary/notes.md", "Ordinary sitting\n")
    good = staged_tree(w, raw + "notes.md", "pixel8a is not in this list.\n")
    for split in (False, True):
        if split:
            w.split()
        other._routes.pop(w.b.top, None)
        git(w.top, "read-tree", good)
        assert other.guard(w.b.top, good, staged_tree(w, raw + "notes.md", "pixel8a is not in this list.\nFern ran on Monday.\n")) is None
        for path, text in (
                (raw + "SESSION.json", '{"device_key": "pixel8a"}\n'),
                (raw + "SESSION.json", '{"device_identifier": "pixel8a"}\n'),
                (raw + "attempts.ndjson.attempt1", '{"device_key": "fern"}\n{"device_key": "pixel8a"}\n'),
                (raw + "attempts.ndjson.attempt1", '{"device_key": "fern"}\n[{"device_key": "pixel8a"}]\n'),
                (raw + "notes.md", "pixel8a is not in this list.\npixel8a ran on Monday.\n"),
                ("results/summary/phones.csv", "device,day\npixel8a,Monday\n"),
                ("results/summary/notes.md", "Ordinary sitting\npixel8a ran on Monday.\n")):
            git(w.top, "read-tree", good)
            tree = staged_tree(w, path, text)
            assert path in (other.guard(w.b.top, good, tree) or ""), (split, path)
        git(w.top, "read-tree", good)
        more = staged_tree(w, raw + "notes.md", "pixel8a is not in this list.\nFern ran on Monday.\n")
        assert "message" in (other.guard(w.b.top, good, more, "A sitting of pixel8a") or ""), split
        git(w.top, "read-tree", good)
        lists = staged_tree(w, "matrices/weekly.cells", "a line more\n")
        assert other.guard(w.b.top, good, lists, "Weekly lists\n\nPhone: pixel8a\n") is None, split


def phone_list(w):
    w.stop("Mote 6a\telm\tm6a", "Mote 7\treed", "Mote 14 Ultra\tkestrel\tm14u\tKX-774", "Mote")


def phone_post(tmp):
    w = ShortWeek(tmp, "post", False, small=True)
    phone_list(w)
    return w


def build_fingerprint(tmp):
    w = phone_post(tmp)
    path = "results/raw/day/provenance.txt"
    value = "acme/elm/elm:16/BP1A.1/99:user/release-keys"
    for line in ("ro.build.fingerprint: " + value, f"[ro.build.fingerprint]: [{value}]", "Build.FINGERPRINT: " + value):
        why = other.guard(w.top, w.start, staged_tree(w, path, "build\n" + line))
        assert path + ":2" in (why or "") and "elm" not in why, line


def failed_unit(tmp):
    w = phone_post(tmp)
    path = "results/raw/day/FAILURES.txt"
    tree = staged_tree(w, path, "job ddp=elm-34 session=one result=FAILED")
    assert path + ":1" in (other.guard(w.top, w.start, tree) or "")


def model_files(tmp):
    w = phone_post(tmp)
    staged_tree(w, "results/answer-check/day/litert-lm__org_Kestrel-7B_q4.json", "{}")
    tree = staged_tree(w, "scripts/mote_shuffle.py", "")
    assert other.guard(w.top, w.start, tree) is None
    tree = staged_tree(w, "results/answer-check/day/mote6a.json", "{}")
    assert "file name" in (other.guard(w.top, w.start, tree) or "")


def model_in_log(tmp):
    w = phone_post(tmp)
    path = "results/raw/day/run.log"
    text = '{"model": "kestrel-7b"}\nloading model: kestrel-7b-q4.gguf\n'
    assert other.guard(w.top, w.start, staged_tree(w, path, text)) is None
    assert path + ":3" in (other.guard(w.top, w.start, staged_tree(w, path, text + "Build.MODEL: kestrel")) or "")


def moved_line(tmp):
    w = phone_post(tmp)
    line = "ran on Mote 6a\n"
    old = staged_tree(w, "results/raw/before/run.log", line)
    git(w.top, "read-tree", w.start)
    moved = staged_tree(w, "results/raw/after/run.log", line)
    assert other.guard(w.top, old, moved) is None
    twice = staged_tree(w, "second.log", line)
    assert "second.log:1" in (other.guard(w.top, old, twice) or "")


def new_run_same_phone(tmp):
    w = phone_post(tmp)
    record = dict(device=dict(modelIdentifier="Mote 6a", product="elm"), runs=1)
    old = staged_tree(w, "results/raw/old/a.json", json.dumps(record, indent=2))
    git(w.top, "read-tree", w.start)
    path = "results/raw/new/a.json"
    record["runs"] = 2
    tree = staged_tree(w, path, json.dumps(record, indent=2))
    assert path + ":3" in (other.guard(w.top, old, tree) or "")


def text_after_nul(tmp):
    w = phone_post(tmp)
    path = "results/raw/day/run.log"
    tree = staged_tree(w, path, "\0\nro.product.device: elm\n")
    assert path + ":2" in (other.guard(w.top, w.start, tree) or "")


def named_result_paths(tmp):
    w = phone_post(tmp)
    for path in ("results/regression-reports/2027-01-04-elm-android.md", "results/answer-check/2027-01-04-elm/run.json"):
        git(w.top, "read-tree", w.start)
        tree = staged_tree(w, path, "{}")
        assert path.replace("elm", "[redacted]") + ":1" in (other.guard(w.top, w.start, tree) or "")


def device_beside_unusual_cell(tmp):
    w = phone_post(tmp)
    for path, mark, cell in (("results/long.csv", ",", "x" * (csv.field_size_limit() + 1)), ("results/short.tsv", "\t", "x\ry")):
        git(w.top, "read-tree", w.start)
        tree = staged_tree(w, path, f"device{mark}answer\nelm{mark}{cell}\n")
        assert path + ":2" in (other.guard(w.top, w.start, tree) or "")


def missing_blob(tmp):
    w = phone_post(tmp)
    git(w.top, "update-index", "--add", "--cacheinfo", "100644", "a" * 40, "results/raw/day/log")
    tree = git(w.top, "write-tree", "--missing-ok")
    for before, after in ((w.start, tree), (tree, staged_tree(w, "results/raw/day/log", "Fern"))):
        try:
            other.guard(w.top, before, after, "Results")
        except ValueError as e:
            assert "git could not read" in str(e), e
        else:
            raise AssertionError("a missing file went unchecked")


def dated_campaign(tmp):
    w = phone_post(tmp)
    path = "results/raw/day/note"
    name = "2027-01-04-cloud-week-elm-34-android"
    tree = staged_tree(w, path, "Fern")
    assert "message:1" in (other.guard(w.top, w.start, tree, "Results of " + name) or "")
    for text in (json.dumps(dict(campaign=name)), f"read results/raw/{name}/plan"):
        assert path + ":1" in (other.guard(w.top, w.start, staged_tree(w, path, text)) or "")


def excluded_device(tmp):
    w = phone_post(tmp)
    path = "results/raw/day/plan.json"
    plan = dict(excludeOn="mote6a:memory")
    assert other.guard(w.top, w.start, staged_tree(w, path, json.dumps(plan))) is None
    plan["on"] = "Mote 6a"
    assert path + ":1" in (other.guard(w.top, w.start, staged_tree(w, path, json.dumps(plan))) or "")


def packed_bytes(tmp):
    w = phone_post(tmp)
    path = "results/raw/day/data.gz"
    data = "\0m6a\0m14u\0"
    assert other.guard(w.top, w.start, staged_tree(w, path, data)) is None
    assert path + ":2" in (other.guard(w.top, w.start, staged_tree(w, path, data + "\nMote 7")) or "")


def unusual_lines(tmp):
    w = phone_post(tmp)
    for path, cell in (("results/long.csv", "x" * (csv.field_size_limit() + 1)), ("results/short.tsv", "x\ry")):
        text = "answer\nmotes " + cell
        assert other.guard(w.top, w.start, staged_tree(w, path, text)) is None
        assert path + ":2" in (other.guard(w.top, w.start, staged_tree(w, path, text + " Mote 6a")) or "")
        git(w.top, "read-tree", w.start)
    path = "results/note"
    text = "motes " + "1.2-" * 7500 + "\n" + json.dumps(json.dumps("first\nMote 6a"))
    assert path + ":2" in (other.guard(w.top, w.start, staged_tree(w, path, text)) or "")


def list_edit(tmp):
    w = phone_post(tmp)
    path = "devices/unpublished.tsv"
    old = staged_tree(w, path, "Device\nMote 7\treed\nMote\n")
    phone_list(w)
    git(w.top, "add", path)
    tree = staged_tree(w, "results/note", "Fern")
    assert other.guard(w.top, old, tree) is None
    assert "results/note:1" in (other.guard(w.top, old, staged_tree(w, "results/note", "Mote 6a")) or "")


def only_deletions(tmp):
    w = phone_post(tmp)
    old = staged_tree(w, "results/raw/old/run.log", "Mote 6a")
    assert other.guard(w.top, old, w.start, "Remove Mote 6a") is None


def added_phones(tmp):
    """Each proposed tree has its own finding. The working files no longer say it."""
    w = ShortWeek(tmp, "added", False, small=True)
    phone_list(w)
    raw = "results/raw/ordinary/"
    message = Path(tmp, "message.txt")
    missed = []
    for name, body in (
            ("note.log", "measured on Mote 6a"),
            ("x.TXT", "MOTE-6A"),
            ("no-ending", "mote6a"),
            ("answers.json", '{"response":"on Mote 14 Ultra"}'),
            ("attempts.ndjson", r'{"extra":"m\u006fte14ultra"}'),
            ("table.tsv", "today\tm6a"),
            ("about.md", "KX-774"),
            ("queue", "ready on M14U"),
            ("ddp/plan.json", '{"targets":["Mote_14_Ultra"]}'),
            ("matrix.cells", "exclude-on=m6a:memory device=Mote-14-Ultra"),
            ("other/list.cells", "# Ran Mote 6a"),
            ("other/tests.py", "# Measured on Mote 6a"),
            ("scripts/test_sample.py", 'self.assertEqual(device, "Mote 6a")'),
            ("ddp/plan-1.json", '{"exclude-on":"m6a:memory","on":"Mote 6a"}'),
            ("SESSION.json", '{"list":"exclude-on=m6a:memory","device_key":"elm"}'),
            ("debug", "ro.product.vendor.device=kestrel"),
            ("properties", "[ro.product.name]: [elm]"),
            ("info", "Build.MODEL: ELM"),
            ("usb", "serial device product:fern model:Fern device:kestrel transport_id:2"),
            ("env", "device_key=elm"),
            ("line", "ro.product.device=elm"),
            ("build", "maker/elm/elm:16/ABC/123:user/release-keys"),
            ("fingerprint.json", r'{"build":"maker\/elm\/elm:16\/ABC/123:user/release-keys"}'),
            ("escaped", r'{"line":"exclude-on=m6a:memory\nMote\u00206a"}'),
            ("meta.json", '{"device":{"modelIdentifier":"Mote"}}'),
            ("unknown", r'{"device_identifier":"kestr\u0065l"}'),
            ("box.ndjson.1", '[{"deviceName":"ELM"}]'),
            ("capture", b"\xff\x00Mote-6a\x00\xfe"),
            ("elm.txt", ""),
            ("day-kestrel/notes", ""),
            ("Mote-14-Ultra/run", ""),
            ("results/summary/notes", "Mote6a"),
            ("other/news", "+++ Mote6a"),
            ("other/m6a.log", ""),
            (None, "Sitting on Mote 14 Ultra")):
        git(w.top, "read-tree", "HEAD")
        staged_tree(w, raw + "good", "Fern\n")
        message.write_text("Fern\n\n" + ("Public" if name else body))
        path = "message"
        if name:
            path = name if name.startswith(("other/", "results/", "scripts/")) else raw + name
            file = w.top / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"one\ntwo\n" + (body if isinstance(body, bytes) else body.encode()))
            git(w.top, "add", "--", path)
            file.write_text("safe")
        sha, why = post.make_index_commit(w.b.top, str(w.top / ".git/index"), w.start, message)
        location = path + ":3" if body else ("other/" if path.startswith("other/") else raw)
        if (sha or location not in why or (not body and ":1" not in why)
                or any(word in why.lower() for word in ("mote", "m6a", "kestrel", "elm", "m14u", "kx-774"))):
            missed.append((name, why))
    assert w.b.head() == remote_main(w.b.remote) == w.start
    assert not missed, missed


def ordinary_words(tmp):
    w = ShortWeek(tmp, "words", False, small=True)
    phone_list(w)
    raw = "results/raw/ordinary/"
    row = "test exclude-on=mote14ultra,m6a:memory;elm:short more=1"
    staged_tree(w, "matrices/weekly.cells", row)
    staged_tree(w, raw + "plan/list", row)
    staged_tree(w, raw + "SESSION.json", json.dumps(dict(device_key="fern", plan=[row])))
    staged_tree(w, raw + "ddp/plan-1.json", '{"exclude-on":"m6a:mote6a-not-enough-space"}')
    staged_tree(w, raw + "engine.log", "max buffer size (motes): 123\nmote changes\n")
    staged_tree(w, raw + "time.log", "There are 6a and 14 motes. Mote 14. Mote6ax. Mote 700. Elm trees.\n")
    staged_tree(w, raw + "answer.json", '{"device":"fern","response":"A kestrel in the elm. Motes."}')
    tree = staged_tree(w, raw + "note.md", "A mote of dust. An elm. Some motes.\n")
    assert other.guard(w.top, w.start, tree, "A kestrel in an elm") is None


def list_comments(tmp):
    w = ShortWeek(tmp, "lists", False, small=True)
    phone_list(w)
    staged_tree(w, "results/answer-check/report", "Fern\n")
    path = "matrices/weekly.cells"
    header = "# GENERATED by scripts/model_list.py\n"
    for comment in ("# --- Tiny w8: no rows, mote6a: the largest file is 8 GB, over this device's 4 GB",
                    "# GB of files and CPU weight caches: mote6a 7.9 of 10."):
        tree = staged_tree(w, path, header + comment)
        assert other.guard(w.top, w.start, tree) is None
        tree = staged_tree(w, path, header + comment + "\n# Mote 6a ran\n")
        assert path + ":3" in (other.guard(w.top, w.start, tree) or "")
        tree = staged_tree(w, path, header + comment + " (Mote 6a ran)")
        assert path + ":2" in (other.guard(w.top, w.start, tree) or "")


def test_examples(tmp):
    w = ShortWeek(tmp, "examples", False, small=True)
    phone_list(w)
    for folder in ("trials", "school-maths"):
        git(w.top, "read-tree", w.start)
        path = f"results/{folder}/example"
        staged_tree(w, path, "Fern\n")
        tree = staged_tree(w, "scripts/test_own_place.py", 'self.assertEqual(device, "Mote 6a")')
        assert other.guard(w.top, w.start, tree) is None
        tree = staged_tree(w, path, "Fern\nMote 6a\n")
        assert path + ":2" in (other.guard(w.top, w.start, tree) or "")
        staged_tree(w, path, "Fern\n")
        tree = staged_tree(w, "scripts/test_sample.py", "Mote 6a")
        assert "scripts/test_sample.py:1" in (other.guard(w.top, w.start, tree) or "")


def old_lines(tmp):
    w = ShortWeek(tmp, "old-lines", False, small=True)
    phone_list(w)
    for name in ("notes", "runs.jsonl", "capture.bin"):
        path = "results/raw/ordinary/" + name
        line = '{"device":"elm","note":"Mote 6a"}\n'
        if name.endswith(".bin"):
            line = "\0" + line
        old = staged_tree(w, path, line + "first\n")
        allowed = staged_tree(w, path, line + '{"device":"Fern","note":"An elm"}\n')
        assert other.guard(w.top, old, allowed) is None
        more = staged_tree(w, path, "first\n" + line + "ordinary\n")
        assert other.guard(w.top, old, more) is None
        twice = staged_tree(w, path, "first\n" + line + "ordinary\n" + line)
        assert path + ":4" in (other.guard(w.top, more, twice) or "")
        assert other.guard(w.top, twice, old) is None
    git(w.top, "commit", "-qm", "Post\n\nMote 6a")
    assert "message:3" in (other.guard(w.top, w.start, w.b.head()) or "")


def identity_fields(tmp):
    w = ShortWeek(tmp, "fields", False, small=True)
    phone_list(w)
    for path, data, n in (
            ("results/raw/file", '{\n  "response":"an elm",\n  "device":{"brand":"Mote"}\n}', 3),
            ("results/raw/run.json", '{\n  "device": {\n    "brand": "Mote"\n  }\n}', 3),
            ("results/raw/log", '{\n  "deviceName":\n    "elm"\n}', 3),
            ("results/raw/dates.tsv", "day\tphone\nMonday\tkestrel\n", 2),
            (other.SUMMARY, "campaign,device,task\nrun,elm,short\n", 2)):
        git(w.top, "read-tree", "HEAD")
        why = other.guard(w.top, w.start, staged_tree(w, path, data))
        assert f"{path}:{n}" in (why or ""), (path, why)


def summary_lines(tmp):
    w = ShortWeek(tmp, "summary", False, small=True)
    phone_list(w)
    path = "results/summary/own-past.json"
    cell = dict(platform="mac", device="Mote 6a", runtime="x", model_id="y", task="z", runs=["one"], no=[[1, 0]])
    doc = dict(cells=[cell], metrics=[["first"]])
    old = staged_tree(w, path, json.dumps(doc))
    cell["no"] = [[1, 1]]
    doc["metrics"].insert(0, ["second"])
    moved = staged_tree(w, path, json.dumps(doc))
    assert other.guard(w.top, old, moved) is None
    cell["runs"].append("two")
    assert path + ":1" in (other.guard(w.top, moved, staged_tree(w, path, json.dumps(doc))) or "")
    assert path + ":2" in (other.guard(w.top, moved, staged_tree(w, path, "broken\nMote6a\n")) or "")


def summary_from_older_run(tmp):
    """The first appearance in the summary counts even when the record was committed earlier."""
    w = ShortWeek(tmp, "older", False)
    dirs = w.sitting(2, "fern")
    record = json.loads(next((w.top / dirs[0]).rglob("*run1.json")).read_text())
    record["id"] = "earlier"
    record["device"]["modelIdentifier"] = "KX-774"
    path = "results/raw/earlier/app-path-android/one.json"
    staged_tree(w, path, json.dumps(record))
    commit_paths(w.b.top, "An older measurement", path)
    head = w.b.head()
    phone_list(w)
    w.run(*dirs, code=1)
    note = w.b.ledger()[-1]["note"]
    assert w.b.head() == remote_main(w.b.remote) == head
    assert "results/summary/" in note and "KX-774" not in note, note


def waiting_log(tmp):
    w = ShortWeek(tmp, "later", False, small=True)
    path = "results/raw/ordinary/note.log"
    staged_tree(w, path, "Fern\nMote 6a\n")
    git(w.top, "commit", "-qm", "results Monday; text check 1/1; FAILURES: none; results/summary rebuild deferred to the final replay commit")
    phone_list(w)
    row = {}
    assert post.push_left(w.b.top, dict(push_bench=True, page_repo=None), row) is False
    assert remote_main(w.b.remote) == w.start
    assert path + ":2" in row["note"] and "Mote" not in row["note"], row


def builders_see_new_folders(tmp):
    """Other tables see every tracked top-level folder added to the checkout except results."""
    w = ShortWeek(tmp, "builders", small=True)
    for path in ("scripts/build", "models/registry", "results/summary/readme", "environment.lock.json"):
        staged_tree(w, path, "An input\n")
    git(w.top, "commit", "-qm", "Store the inputs")
    names = set(git(w.top, "ls-tree", "-d", "--name-only", "HEAD").splitlines()) - {"results"}
    for later in (False, True):
        if later:
            staged_tree(w, "new-inputs/plan", "Another input\n")
            git(w.top, "commit", "-qm", "Add another input folder")
            names.add("new-inputs")
        tree = Path(tmp, "tree-later" if later else "tree")
        tree.mkdir()
        (tree / "results").mkdir()
        other.link_code(w.top, tree)
        assert {p.name for p in tree.iterdir() if p.is_symlink()} == names | {"environment.lock.json"}
        assert all((tree / name).resolve() == w.top / name for name in names)
        assert (tree / "results").is_dir() and not (tree / "results").is_symlink()


def files_inside_ignored_sitting(tmp):
    """Lifting the Git exclusion for a sitting keeps the exclusions inside it."""
    w = ShortWeek(tmp, "files", small=True)
    rel = "results/raw/one[orchid]"
    path = w.top / rel
    path.mkdir(parents=True)
    (path / "SESSION.json").write_text("{}\n")
    (path / "readme").write_text("Keep this\n")
    (path / "scratch.log").write_text("Leave this\n")
    with (w.top / ".gitignore").open("a") as out:
        out.write("/results/raw/one*/\n*.log\n")
    assert git(w.top, "check-ignore", rel)
    assert set(other.files(w.top, rel)) == {rel + "/SESSION.json", rel + "/readme"}


def slow_other_push(tmp):
    """A slow push to the other origin uses a short deadline and leaves the post lock free."""
    w = ShortWeek(tmp, "slow")
    waiting = Path(tmp, "wait-for-push")
    waiting.touch()
    hook = Path(w.remote, "hooks/pre-receive")
    hook.write_text(f'#!/bin/sh\nwhile test -e "{waiting}"; do sleep 0.02; done\nexit 1\n')
    hook.chmod(0o755)
    dirs = w.sitting(1)
    real_git = other.git
    limits = []

    def capped(folder, *args, **kw):
        if args[0] == "push":
            limits.append(kw.get("timeout", float("inf")))
            kw["timeout"] = 1
        return real_git(folder, *args, **kw)

    try:
        with mock.patch.object(other, "git", capped), mock.patch.object(post, "ROOT", w.b.top), \
                contextlib.redirect_stdout(io.StringIO()):
            assert post.main([str(w.top / d) for d in dirs]) == 1
        assert limits and max(limits) < 30, limits
        assert "TimeoutExpired" in w.b.ledger()[-1]["note"], w.b.ledger()[-1]["note"]
        lock, _ = post.take_lock(w.b.top, 0)
        assert lock is not None
        with lock:
            assert remote_main(w.remote) == git(w.dest, "rev-parse", "HEAD^")
    finally:
        waiting.unlink()


def ordinary_with_broken_destination(tmp):
    """The check of an ordinary sitting reads only its own history even when the other checkout has trouble."""
    w = ShortWeek(tmp, "trouble", small=True)
    rel = w.sitting(1, "fern")[-1]

    def read():
        other._routes.pop(w.b.top, None)
        repo = session_check.repo_of(str(w.top / rel), {})
        assert not repo.history() and not repo.tracked_dirs()

    away = w.dest.rename(w.dest.with_suffix(".away"))
    read()
    away.rename(w.dest)
    dirty = w.dest / "note"
    dirty.write_text("A local change\n")
    read()
    dirty.unlink()
    git(w.dest, "switch", "-qc", "draft")
    read()
    git(w.dest, "switch", "-q", "main")
    starting = git(w.dest, "rev-parse", "HEAD")
    (w.dest / "README").write_text("The origin's change\n")
    commit_paths(str(w.dest), "The origin's change", "README")
    git(w.dest, "reset", "-q", "--hard", starting)
    (w.dest / "README").write_text("The checkout's change\n")
    git(w.dest, "commit", "-qam", "The checkout's change")
    read()
    git(w.dest, "reset", "-q", "--hard", "origin/main")
    for path, body in ((Path(w.remote, "hooks/pre-receive"), "exit 1\n"),
                       (w.dest / ".git/hooks/pre-commit", "echo 'No space left on device' >&2\nexit 1\n")):
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
        read()
        path.unlink()
    lock = w.dest / ".git/index.lock"
    lock.touch()
    read()
    lock.unlink()
    table = w.dest / other.SUMMARY
    read()
    table.parent.mkdir(parents=True)
    table.write_text("device,campaign\nORCHID," + "a" * (csv.field_size_limit() + 1) + "\n")
    commit_paths(str(w.dest), "Partial table", other.SUMMARY)
    read()


if __name__ == "__main__":
    for case in (configuration, trial, identity, first, failures, rows_back, week, readers, imports, recovery, held_again, left, message, lab,
                 ignored_sittings, destination_branch, history_without_table, first_tables, first_sitting_history, history_at_origin,
                 ordinary_ignored_file, device_in_message, changed_record, replayed_message, changed_table_row,
                 local_stop_and_route, archived_record, named_table, busy_post, left_after_routing, left_after_local_stop,
                 empty_history_table, refused_sitting, public_post, publication_guard, builders_see_new_folders,
                 files_inside_ignored_sitting, slow_other_push, ordinary_with_broken_destination,
                 build_fingerprint, failed_unit, model_files, model_in_log, moved_line, missing_blob, dated_campaign,
                 new_run_same_phone, text_after_nul, named_result_paths, device_beside_unusual_cell,
                 excluded_device, packed_bytes, unusual_lines, list_edit, only_deletions,
                 added_phones, ordinary_words, list_comments, test_examples, old_lines, identity_fields, summary_lines,
                 summary_from_older_run, waiting_log):
        if len(sys.argv) == 1 or case.__name__ in sys.argv:
            print(case.__name__, flush=True)
            with tempfile.TemporaryDirectory() as tmp:
                case(tmp)
