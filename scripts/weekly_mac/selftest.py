#!/usr/bin/env python3
"""Exercise the weekly Mac wrappers with a local Git origin and fake host tools."""
import argparse
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent

# Only used on test hosts without jq. Fail on any query outside the fixture's
# supported expressions. With jq installed, the selftest uses real jq.
FAKE_JQ = r'''import json, sys
from pathlib import Path
args = sys.argv[1:]
if args[0] == '-rs':
    if args[1:3] == ['--arg', 'd']:
        day, query, path = args[3:]
        assert 'from_entries' in query and 'group_by(.)' in query and 'failed' in query, query
    else:
        day = None
        query, path = args[1:]
        assert 'WEEKLY_MAC_HOURS=' in query or 'from_entries' in query and 'queued|running' in query, query
    adds, states, hours, parts = {}, {}, {}, {}
    for line in Path(path).read_text().splitlines():
        rec = json.loads(line)
        if rec['rec'] == 'add':
            adds[rec['id']] = rec['label']
            hours[rec['id']] = [w[17:] for w in rec.get('cmd', []) if w.startswith('WEEKLY_MAC_HOURS=')]
            cmd = rec.get('cmd') or []
            if 'dashboard-job' in cmd and '--part' in cmd and cmd[cmd.index('dashboard-job') + 1] == 'm4max':
                parts[rec['id']] = 'weekly-mac-part-' + cmd[cmd.index('--part') + 1]
        elif rec['rec'] == 'state':
            states[rec['id']] = rec['state']
    if 'WEEKLY_MAC_HOURS=' in query:
        for key, label in adds.items():
            for h in hours[key] if states.get(key, 'queued') in ('queued', 'running') else ():
                print(key, label, h, states.get(key, 'queued'))
    elif day is None:
        for key, label in adds.items():
            if states.get(key, 'queued') in ('queued', 'running'):
                print(label)
                if key in parts:
                    print(parts[key])
    else:
        failures = {}
        for key, label in adds.items():
            if f'-{day}-' in key and states.get(key) == 'failed':
                failures[label] = failures.get(label, 0) + 1
        for label, count in sorted(failures.items()):
            if count >= 2:
                print(label)
elif args[:3] == ['-r', '--arg', 't']:
    tag, query, *files = args[3:]
    prefix = '.devices.m4max | (.parts // []) + (.monthly // []) | .[] | select(.tag == $t) | '
    assert query.startswith(prefix), query
    prop = query[len(prefix):]
    schedule = json.loads(Path(files[0]).read_text()) if files else json.load(sys.stdin)
    for part in schedule['devices']['m4max']['parts'] + schedule['devices']['m4max'].get('monthly', []):
        if part['tag'] != tag:
            continue
        if prop == '.rungs // [] | .[]':
            for rung in part.get('rungs', []):
                print(rung)
        elif prop == '[.mem_gb // 24, 24] | max':
            print(max(part.get('mem_gb', 24), 24))
        elif prop in ('.cells', '.expected_hours'):
            print(part.get(prop[1:], 'null'))
        else:
            raise AssertionError(query)
elif args == ['-r', '[.devices.m4max.queue.mem_gb // 24, 24] | max']:
    print(max(json.load(sys.stdin)['devices']['m4max'].get('queue', {}).get('mem_gb', 24), 24))
elif args == ['-r', '.devices.m4max.queue.number // empty']:
    print(json.load(sys.stdin)['devices']['m4max'].get('queue', {}).get('number') or '')
elif args[0] == '-r' and args[1:] in (['.devices.m4max.parts // [] | .[].tag'], ['.devices.m4max.monthly // [] | .[].tag']):
    print(*(p['tag'] for p in json.load(sys.stdin)['devices']['m4max'].get(args[1].split()[0].split('.')[-1], [])), sep='\n')
else:
    assert args[0] == '-r' and len(args) == 3, args
    query, path = args[1:]
    data = json.loads(Path(path).read_text())
    if query == '.ended // ""':
        print(data.get('ended') or '')
    elif query == '.admitted':
        print(json.dumps(data.get('admitted')))
    elif query == '.anchors':
        print(data['anchors'])
    elif query == '.devices.m4max.env.BENCH_EXTRA_CATALOG // empty':
        print(data['devices']['m4max']['env']['BENCH_EXTRA_CATALOG'])
    elif query == r'"\(.cells) \(.admitted)"':
        print(data['cells'], json.dumps(data['admitted']))
    else:
        raise AssertionError(query)
'''


def write(path, contents, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")
    if executable:
        path.chmod(0o755)


def git(cwd, env, *args):
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def run(env, script, *args, expected=0, **overrides):
    scripts = Path(env["WEEKLY_MAC_WORKTREE"]) / "scripts/weekly_mac"
    actual_env = {**env, **overrides}
    cwd = Path(env["TEST_ROOT"])
    result = subprocess.run(["bash", str(scripts / script), *args],
                            env=actual_env, cwd=cwd, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert result.returncode == expected, (script, result.returncode, result.stdout)
    assert not list((cwd / actual_env["TMPDIR"]).glob("weekly-mac-*")), "temporary wrapper copy leaked"
    return result.stdout


def firing_entry(n, *args, label="dashboard-m4max-week", device="m4max"):
    """A queue record as dashboard_job.py queue_sittings leaves it."""
    return {"rec": "add", "id": f"dashboard-m4max-20261221-02000{n}-1", "label": label,
            "cmd": [sys.executable, "/checkout/bench", "dashboard-job", device, "--once", *args]}


def two_queues(root, env, dry_env):
    """The weekly stacker and the job's shared firing put the same parts (a in rungs, b, c) into one queue."""
    queue = Path(env["WEEKLY_MAC_QUEUE_FILE"])
    before = queue.read_text()

    def stacker(*records):
        queue.write_text("".join(json.dumps(r) + "\n" for r in records))
        return [ln.split()[2] for ln in run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1").splitlines()]
    everything = ["weekly-mac-rung-a-r1", "weekly-mac-rung-a-r2", "weekly-mac-part-b", "weekly-mac-part-c"]
    part_a = firing_entry(1, "--part", "a", "--no-retake")
    state = {"rec": "state", "id": part_a["id"]}
    cases = {
        "an empty queue": (stacker(), everything),
        "the firing's part a waits": (stacker(part_a), everything[2:]),
        "it runs": (stacker(part_a, dict(state, state="running")), everything[2:]),
        "it ended and a is still open: held by the check, or cut": (stacker(part_a, dict(state, state="done")), everything),
        "it failed": (stacker(part_a, dict(state, state="failed")), everything),
        "a retake sitting names no part": (stacker(firing_entry(2, "--retake-only")), everything),
        "another device's part": (stacker(firing_entry(3, "--part", "b", device="desk")), everything),
        "another program's --part": (stacker({"rec": "add", "id": "9", "label": "x", "cmd": ["bash", "x.sh", "--part", "b"]}), everything)}
    for name, (got, want) in cases.items():
        assert got == want, (name, got, want)
    print("PASS stack beside the shared firing: its part, whole or in rungs, is left out while it waits or runs, and only then")

    # Both programs, one queue file, in both orders: every open part is there once, none twice, none missing.
    sys.path.insert(0, str(SCRIPTS.parent))
    import dashboard_job as dj
    tools = root / "queue tools"
    tools.mkdir()
    write(tools / "band_queue.py", f'''import json, sys
path = {str(queue)!r}
recs = [json.loads(ln) for ln in open(path)]
if sys.argv[1] == "status": print("running: none")
elif sys.argv[1] == "list": print(json.dumps([r for r in recs if r["rec"] == "add"]))
elif sys.argv[1] == "number":
    if not any(r["id"] == sys.argv[2] for r in recs): sys.exit("no such entry")
    with open(path, "a") as fh: print(json.dumps({{"rec": "number", "id": sys.argv[2], "number": int(sys.argv[3])}}), file=fh)
else:
    a = sys.argv[1:]
    entry = a[a.index("--lane") + 1] + "-20261221-020000-1"
    with open(path, "a") as fh:
        print(json.dumps({{"rec": "add", "id": entry, "label": a[a.index("--label") + 1], "hold_max": a[a.index("--hold-max") + 1],
                          "cmd": a[a.index("--") + 1:]}}), file=fh)
    print(entry)
''')
    schedule = json.loads((root / "origin/ops/dashboard-v1/schedule.json").read_text())
    schedule["devices"]["m4max"].update(platform="mac", display="Mac", queue={"lane": "dashboard-m4max", "mem_gb": 1})

    def firing():
        had = len(queue.read_text().splitlines())
        said = dj.queue_sittings(schedule, [{"key": "m4max", "state": "queue", "todo": ["a", "b", "c"], "retakes": 0}])["m4max"]
        new = [json.loads(ln)["cmd"] for ln in queue.read_text().splitlines()[had:]]
        return [c[c.index("--part") + 1] for c in new], said
    tools_before, dj.log = os.environ.get("BENCH_QUIET_TOOLS"), lambda *a: None
    os.environ["BENCH_QUIET_TOOLS"] = str(tools)
    try:
        queue.write_text("")
        first, _ = firing()
        rest = stacker(*map(json.loads, queue.read_text().splitlines()))
        assert (first, rest) == (["a"], everything[2:]), (first, rest)
        stacked = [{"rec": "add", "id": str(n), "label": x} for n, x in enumerate(everything)]
        for there, want in ((stacked, []), (stacked[:3], ["c"]), (stacked[1:2] + stacked[3:], ["b"]), (stacked[2:], ["a"])):
            queue.write_text("".join(json.dumps(r) + "\n" for r in there))
            got, said = firing()
            assert got == want, (there, got, said)
            assert stacker(*map(json.loads, queue.read_text().splitlines())) == (["weekly-mac-rung-a-r1"] if there == stacked[1:2] + stacked[3:] else []), there
        # A release uses the same two entrances, even when no part of the week is open.
        queue.write_text("")
        dev = schedule["devices"]["m4max"]
        dev["release_sitting"] = {"hours": 1, "a_week": 3, "numbers": [1, 2]}
        part = dict(tag="release", expected_hours=1, beside_minutes=51, number=1)
        request = dict(key="m4max", state="queue", todo=["release", "a"], release=part, retakes=1)
        dj.LOG_DIR = str(root)
        said = dj.queue_sittings(schedule, [request])["m4max"]
        add, given = map(json.loads, queue.read_text().splitlines())
        assert add["cmd"][-3:] == ["--part", "release", "--no-retake"] and add["hold_max"] == "4500", add
        assert given == {"rec": "number", "id": add["id"], "number": 1} and said == f"entered the timing queue: {add['id']}, number 1", (given, said)
        assert "without its number 1: no such entry" in dj.give_number([sys.executable, str(tools / "band_queue.py")], "desk", "desk-20261221-020000-7", 1)
        assert dj.give_number([], "desk", "an entry of another-20261221-020000-7", 1).endswith("the queue named no entry")
        dev["queue"]["number"] = 4
        for more in (dict(todo=["a", "release"]), dict(todo=["release"], release=dict(part, number=None))):
            queue.write_text("")
            dj.queue_sittings(schedule, [dict(request, **more)])
            assert json.loads(queue.read_text().splitlines()[-1])["number"] == 4, (more, queue.read_text())
        del dev["queue"]["number"]
        pending = dict(WEEKLY_MAC_DRY="1", TEST_PENDING="release, a")
        out = run(dry_env, "stack.sh", **pending)
        assert [s.split()[2] for s in out.splitlines()] == everything[:2], out
        label = "weekly-mac-part-release"
        queue.write_text(json.dumps({"rec": "add", "label": label, "id": "1"}) + "\n")
        said = dj.queue_sittings(schedule, [dict(request, todo=["release"])])
        assert label in said["m4max"] and len(queue.read_text().splitlines()) == 1, said
        queue.write_text("")
        first = run(dry_env, "stack.sh", **pending).splitlines()
        last = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_PENDING="a, release").splitlines()
        assert first[0] == last[-1] == f"would queue {label} hold_max 4500" and first[1:] == last[:-1] and len(first) == 3, (first, last)
        print(*first, sep="\n")
        run(env, "stack.sh", TEST_PENDING="release")
        added, given = map(json.loads, (root / "adds.jsonl").read_text().splitlines())
        assert added[added.index("--mem-need") + 1] == "48", added
        assert added[-1] == "release" and label in added and "4500" in added and given == ["number", "fixture-queue-20261221-090000-1", "2"], (added, given)
        (root / "adds.jsonl").unlink()
        out = run(dry_env, "part.sh", "release", **pending)
        assert "would run: dashboard_job.py m4max --once --part release --no-retake" in out, out
        assert json.loads((root / "prefetch.jsonl").read_text().splitlines()[-1])[0] == "logs/dashboard-job/release-2026-12-21-m4max.cells"
        (root / "prefetch.jsonl").unlink()
        assert "nothing to do" in run(dry_env, "part.sh", "release", WEEKLY_MAC_DRY="1")
        print("PASS a release goes in once from either side, in order, and the part checks again before starting")
    finally:
        os.environ.pop("BENCH_QUIET_TOOLS")
        if tools_before is not None:
            os.environ["BENCH_QUIET_TOOLS"] = tools_before
    queue.write_text(before)
    print("PASS both programs on one queue, in both orders: every open part once")


def folder_of(worktree, day, cells, suffix):
    """The folder that the job itself gives the sitting that part.sh starts for a rung on a day: --once --cells <file> --suffix <tag>."""
    sys.path.insert(0, str(SCRIPTS.parent))
    import dashboard_job as dj

    class Date(datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 12, day)
    said = []
    dev = {"platform": "mac", "display": "Mac", "identifier": "Mac"}
    clock = SimpleNamespace(**{**vars(datetime), "date": Date})
    with mock.patch.object(dj, "ROOT", str(worktree)), mock.patch.object(dj, "datetime", clock), mock.patch.object(dj, "log", said.append), \
            mock.patch.object(dj, "run_matrix", return_value=0), mock.patch.dict(dj.PREFLIGHT, {"mac": lambda *a: {}}), contextlib.redirect_stdout(io.StringIO()):
        dj.attempt({"anchors": "matrices/anchors.cells"}, "m4max", dev, 1, argparse.Namespace(suffix=suffix, cells=cells, dry_run=True))
    base = next(m[1] for m in (re.search(r"campaign base (\S+) \[dry-run\]", str(line)) for line in said) if m)
    return worktree / dj.campaign_rel(base, "mac")


def a_newer_program(root, env, dry_env, worktree, rungs):
    """A rung whose rows the program did not know is measured again, whole and once, on a later day, when the program then knows the option."""
    queue, log = Path(env["WEEKLY_MAC_QUEUE_FILE"]), Path(env["WEEKLY_MAC_LOG"])
    before = queue.read_text()
    old, new = root / "old program", root / "new program"
    old.write_bytes(b"\0--task\0")
    new.write_bytes(b"\0--task\0--native-prompt\0")
    text = "mac litert-lm m/B native-benchmark-1024x256 native-prompt=text"
    skip = "SKIPPED litert-lm m/B native-benchmark-1024x256 native-prompt=text reason=program-without-native-prompt (x)\n"
    r1, m1 = "would queue weekly-mac-rung-a-r1 hold_max 4875", "would queue weekly-mac-part-m1 hold_max 2700"
    folders, said = [], {}
    sys.path.insert(0, str(SCRIPTS.parent))
    import dashboard_job as dj

    def measured(day, rung, program=new, admitted=True, number=True, no_file=False):
        """A sitting as the runner and the job leave it: in the folder of an earlier one the other rows are not run again, and the skip lines stay."""
        folder = folder_of(worktree, day, rungs[rung - 1], f"a-r{rung}")
        whole = not folder.exists()
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "SKIPPED.txt").open("a") as fh:
            fh.write((skip if program is old else "") + "CELL_NO_FILE mac llama.cpp org/none short-chat | none.gguf\n" * no_file)
        left = [{"row": text, "cell": "c", "why": "program-too-old", "said": "x", "again": "no"}] if skip in (folder / "SKIPPED.txt").read_text() else []
        (folder / "SESSION.json").write_text(json.dumps({"platform": "mac", "ended": f"2026-12-{day}T08:00:00", "cells": rungs[rung - 1],
                                                         "admitted": admitted, "not_run": left, "cells_expected": 3,
                                                         "cells_with_records": (3 if number and not left else 2) - no_file,
                                                         "rung_rows": [rungs[rung - 1]]}, indent=1))
        folders.append(folder)
        return whole

    def queued(day, program, **more):
        """What a start of stack.sh at night queues, with the parts that the job itself calls open; the monthly list m1 always is."""
        log.write_text("")
        part = {"tag": "a", "cells": "matrices/a.cells", "rungs": list(rungs)}
        docs = {str(f.parent.relative_to(worktree)): json.loads(f.read_text()) for f in worktree.glob("results/raw/*-dashboard-v1-m4max-*-mac/SESSION.json")}
        ran = sorted(((datetime.datetime.fromisoformat(d["ended"]), camp) for camp, d in docs.items() if d["admitted"]), reverse=True)
        with mock.patch.object(dj, "ROOT", str(worktree)), mock.patch.dict(os.environ, {"YS_BIN": str(program)}), \
                mock.patch.object(dj, "read_rung_rows", lambda path: {path}):      # the rungs here have the same rows: each stands for its own
            covered = dj.part_sessions([part], ran, {camp: d["cells"] for camp, d in docs.items()}, "matrices/week.cells")
        said["open"] = bool(dj.parts_pending([part], covered, datetime.datetime(2026, 12, 21)))
        return run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", YS_BIN=str(program), TEST_SCRIPTS=str(SCRIPTS.parent), TEST_DAY=str(day),
                   **{"TEST_PENDING": "a, m1" if said["open"] else "m1", "TEST_HOUR": "22", **more}).splitlines()
    # the second sitting: whole; the text row gave no number, and no line of the session says so; the row left out again; not admitted
    for name, second in (("whole", {}), ("without a number", {"number": False}), ("left out again", {"program": old}), ("not admitted", {"admitted": False})):
        queue.write_text("")
        measured(21, 1, old)
        measured(21, 2)
        for day, program in ((22, old), (21, new)):     # no newer program; one on the day of the first sitting
            assert queued(day, program) == [m1], (name, day, log.read_text())
            assert not said["open"], (name, day, "the part is done; the rung alone is measured once more")
        assert queued(22, new) == [m1, r1], (name, log.read_text())
        assert queued(22, new, TEST_HOUR="09") == [r1], (name, log.read_text())
        queue.write_text(json.dumps({"rec": "add", "id": "1", "label": "weekly-mac-rung-a-r1"}) + "\n")
        assert queued(22, new) == [m1], (name, log.read_text())        # it waits already
        queue.write_text("")
        assert measured(22, 1, **second), "the second sitting has a folder of its own, so every row runs in it"
        for day in (22, 23, 27):
            assert queued(day, new) == [m1] and not said["open"], (name, day, log.read_text())
        for folder in {*folders}:
            shutil.rmtree(folder)
        folders.clear()
    # a rung that lacks a file too: its part stays open, which holds back no monthly list
    measured(21, 1, old, no_file=True)
    measured(21, 2)
    assert queued(22, old) == [m1] and said["open"] and "weekly-mac-rung-a-r1 admitted this week" in log.read_text(), log.read_text()
    for folder in {*folders}:
        shutil.rmtree(folder)
    folders.clear()
    # a rung that is still to be measured goes first, and the monthly list waits for that one
    measured(21, 1, old)
    assert queued(22, new) == ["would queue weekly-mac-rung-a-r2 hold_max 2625"], log.read_text()
    assert "m1 waits: a monthly list goes when no weekly part is pending" in log.read_text(), log.read_text()
    shutil.rmtree(folders.pop())
    queue.write_text(before)
    print("PASS stack newer program: a rung whose rows the old one did not know is queued once more, on a later day, and holds back no monthly list")


def held_sessions(root, env, worktree):
    """Run the commands the queue received, including the job's pending check after the move."""
    sys.path.insert(0, str(SCRIPTS.parent))
    import dashboard_post as post
    import once_more

    raw = worktree / "results/raw"
    log = Path(env["WEEKLY_MAC_LOG"])
    write(Path(env["WEEKLY_MAC_QUEUE_FILE"]), "")
    adds = root / "adds.jsonl"
    env.update(TEST_SCRIPTS=str(SCRIPTS.parent), TEST_HOUR="22", TEST_DAY="22", TEST_PENDING="none")

    def named(day):
        said = io.StringIO()
        with mock.patch.object(once_more, "ROOT", str(worktree)), mock.patch.dict(os.environ, env), contextlib.redirect_stdout(said):
            assert once_more.main([f"2026-12-{day}"]) == 0
        return [line.split("\t")[1] for line in said.getvalue().splitlines()]

    def hold(tag, cells, day=21):
        folder = raw / f"2026-12-{day}-dashboard-v1-m4max-{tag}-mac"
        anchor = folder.with_name(folder.name[:-4] + "-anchor-mac")
        write(folder / "SESSION.json", json.dumps(dict(ended=f"2026-12-{day}T08:00:00", cells=cells, admitted=True)))
        write(anchor / "SESSION.json", "{}")
        dirs = [str(d.relative_to(worktree)) for d in (anchor, folder)]
        finding = dict(severity="HOLD", rule="cell-moved", detail="anchor speed changed")
        post.write_reviews(str(worktree), dirs, [dict(name=anchor.name, findings=[finding])],
                           {anchor.name: "HOLD", folder.name: "PASS"}, "anchor held")
        return folder, anchor

    def stack(**extra):
        write(adds, "")
        run(env, "stack.sh", **extra)
        return [json.loads(line) for line in adds.read_text().splitlines()]

    # Keep one eligible review beside each exclusion so an empty answer cannot pass.
    good, blocked = "matrices/d.cells", "matrices/b.cells"
    folder, anchor = hold("d", good)
    other, ref = hold("b", blocked)
    review = other / "REVIEW.md"
    original = review.read_text()
    answers = {"Monday": named(21)}
    review.write_text(original + "\n| HOLD | `engine-stamp` | unknown build | check |\n")
    answers["mixed rules"] = named(22)
    review.write_text(original + "\n| FAIL | `file-unknown` | other bytes | check |\n")
    answers["a failure"] = named(22)
    review.write_text("A person is checking this.\n" + original)
    answers["personal review"] = named(22)
    review.write_text(original)
    (ref / "REVIEW.md").rename(ref / "saved")
    answers["no findings"] = named(22)
    (ref / "saved").rename(ref / "REVIEW.md")
    answers["two holds"] = named(22)
    git(worktree, env, "add", str(other / "SESSION.json"))
    answers["staged"] = named(22)
    git(worktree, env, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "Post the session")
    git(worktree, env, "push", "origin", "HEAD:refs/heads/published")
    answers["later post"] = named(22)
    assert answers == {"Monday": [], "mixed rules": [good], "a failure": [good], "personal review": [good], "no findings": [good],
                       "two holds": [blocked, good], "staged": [blocked, good], "later post": [good]}, answers
    git(root / "origin", env, "merge", "--ff-only", "published")
    assert not stack(TEST_DAY="21")
    own, = stack(TEST_PENDING="c")
    assert "weekly-mac-part-c" in own and "after the week's own lists" in log.read_text()
    assert "cell-moved" in log.read_text() and "left rows out" not in log.read_text()

    for tag, cells in (("d", good), ("a-r1", "matrices/m4max-a-r1.cells"), ("m1", "matrices/month.cells"), ("c", "matrices/c.cells")):
        if tag != "d":
            folder, anchor = hold(tag, cells)
        if tag == "a-r1":
            (folder / "REVIEW.md").unlink()  # only the anchor has a review
        if tag == "m1":
            assert not stack(TEST_HOUR="09")
        (root / "held" / f"20261220-2300-{tag}").mkdir(parents=True)
        args, = stack()
        command = args[args.index("--") + 1:]
        assert "WEEKLY_MAC_ONCE_MORE=1" in command and command[-1] == tag, command
        new = folder.name.replace("2026-12-21", "2026-12-22")
        again = tag == "c"
        session = json.dumps(dict(ended="2026-12-22T22:15:00", cells=cells, admitted=True))
        result = subprocess.run(command, cwd=root, env={**env, "TEST_CAMPAIGN": new, "TEST_RESULT": session,
                                "TEST_JOB_OUTCOME": "held" if again else "success"}, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert result.returncode == (4 if again else 0), (tag, result.stdout, log.read_text())
        archive = root / "held" / f"20261222-2200-{tag}"
        assert all(not d.exists() and (archive / d.name / "SESSION.json").exists() for d in (folder, anchor))
        assert not (root / "once-more.tsv").exists()
        job = json.loads((root / "jobs.jsonl").read_text().splitlines()[-1])
        options = ["--cells", cells, "--suffix", tag, "--no-retake"] if tag == "a-r1" else ["--part", tag]
        assert job["args"] == ["m4max", "--once", *options], job
        if again:
            hold(tag, cells, 22)
            assert not named(23) and not stack(TEST_DAY="23")
            archive.rename(archive.with_name(archive.name + "x"))
            assert named(23) == [cells]
        else:
            assert f"committed and pushed: {new}" in result.stdout, result.stdout
            git(worktree, env, "cat-file", "-e", f"origin/main:results/raw/{new}/SESSION.json")
    print("PASS held sessions moved and measured once on a later day, behind weekly lists, for a part, a rung and a monthly list")


def main(root, holds=False):
    root = root.resolve()
    tools = root / "bin"
    origin = root / "origin"
    worktree = root / "job tree"
    origin.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("WEEKLY_MAC_", "_WEEKLY_MAC_", "GIT_")) and
           k not in ("BASH_ENV", "BENCH_EXTRA_CATALOG")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               PATH=f"{tools}{os.pathsep}{env['PATH']}",
               WEEKLY_MAC_WORKTREE=str(worktree), WEEKLY_MAC_LOG=str(root / "weekly.log"),
               WEEKLY_MAC_PYTHON=sys.executable,
               WEEKLY_MAC_QUEUE_CMD=shlex.join([sys.executable, str(tools / "queue command.py"), "fixed * $literal"]),
               WEEKLY_MAC_WAIT_CMD=shlex.join([sys.executable, str(tools / "wait command.py")]),
               WEEKLY_MAC_NOTIFY_CMD=str(tools / "notify command"),
               WEEKLY_MAC_QUEUE_LANE="fixture-queue", WEEKLY_MAC_QUEUE_FILE=str(root / "queue.jsonl"),
               LEG_MARK=str(tools / "mark.py"), ET_PYTHON=sys.executable,
               TEST_ROOT=str(root), TEST_FREE_GB="50", TMPDIR=str(root / "tmp"))
    Path(env["TMPDIR"]).mkdir()

    write(tools / "wait command.py", '''import os, sys
assert sys.argv[1:6] == ['--max-wait', '7200', '--poll', '30', '--'], sys.argv
os.execvp(sys.argv[6], sys.argv[6:])
''')
    write(tools / "queue command.py", '''#!/usr/bin/env python3
import json, os, sys
assert sys.argv[1] == 'fixed * $literal', sys.argv
with open(os.path.join(os.environ['TEST_ROOT'], 'adds.jsonl'), 'a') as f:
    print(json.dumps(sys.argv[2:]), file=f)
if sys.argv[2] == 'add':
    print('fixture-queue-20261221-090000-1')
if sys.argv[2] == 'withdraw' and os.environ.get('TEST_WITHDRAW_FAILS'):
    sys.exit(f'band: {sys.argv[3]} is running')
''')
    write(tools / "notify command", '''#!/usr/bin/env python3
import json, os, sys
assert len(sys.argv) == 2, sys.argv
with open(os.path.join(os.environ['TEST_ROOT'], 'notifications.jsonl'), 'a') as f:
    print(json.dumps(sys.argv[1:]), file=f)
sys.exit(int(os.environ.get('TEST_NOTIFY_STATUS', '0')))
''', True)
    write(tools / "mark.py", "# Fake capture-mark helper\n")
    write(tools / "df", '''#!/bin/bash
[ "$1 $2" = '-g /' ] || exit 91
echo 'Filesystem 1G-blocks Used Available Capacity Mounted on'
echo "disk 100 50 $TEST_FREE_GB 50% /"
''', True)
    # BSD date flags are required by the production Mac scripts. Use a fixed
    # Monday and verify the exact arguments, independent of host OS and date.
    write(tools / "date", '''#!/bin/bash
day=${TEST_DAY:-21}       # of the week that begins on Monday 21
case "$*" in
  '+%F') echo 2026-12-$day ;;
  '+%Y%m%d-%H%M') echo 202612${day}-2200 ;;
  "-j -f %F 2026-12-$day +%u") echo $((day - 20)) ;;
  "-j -v-$((day - 21))d -f %F 2026-12-$day +%F") echo 2026-12-21 ;;
  '+%F %T')
    if [ "${TEST_FAIL_START_DATE:-0}" = 1 ]; then
      counter="$TEST_ROOT/date-count"
      count=0
      [ ! -f "$counter" ] || read -r count < "$counter"
      count=$((count + 1))
      echo "$count" > "$counter"
      [ "$count" != 3 ] || exit 91
    fi
    echo '2026-12-21 09:00:00' ;;
  '+%H:%M') echo '09:00' ;;
  '+%H') echo "${TEST_HOUR:-09}" ;;
  *) exit 91 ;;
esac
''', True)
    if not shutil.which("jq", path=env["PATH"]):
        print("NOTE: jq unavailable; using a fixture-only jq substitute", flush=True)
        write(tools / "jq", "#!/usr/bin/env python3\n" + FAKE_JQ, True)

    rung1 = "matrices/m4max-a-r1.cells"
    rung2 = "matrices/m4max-a-r2.cells"
    rung3 = "matrices/m4max-a-r3.cells"
    part_a = "matrices/a.cells"
    part_b = "matrices/b.cells"
    part_c = "matrices/c.cells"
    part_d = "matrices/d.cells"
    part_e = "matrices/e.cells"
    rung_e1 = "matrices/m4max-e-r1.cells"
    rung_e2 = "matrices/m4max-e-r2.cells"
    schedule = {"anchors": "matrices/anchors.cells", "devices": {"m4max": {
        "env": {"BENCH_EXTRA_CATALOG": "models/extra-catalog.json"}, "queue": {"mem_gb": 48}, "parts": [
        {"tag": "a", "expected_hours": 2, "cells": part_a, "rungs": [rung1, rung2, rung3],
         "extra_catalog": "models/updates-pairs-catalog.json"},
        {"tag": "b", "expected_hours": 0.333333, "cells": part_b},
        {"tag": "c", "expected_hours": 1, "cells": part_c},
        {"tag": "d", "expected_hours": 1, "cells": part_d},      # the job never says that it is pending
        {"tag": "e", "expected_hours": 1, "mem_gb": 48, "cells": part_e, "rungs": [rung_e1, rung_e2]},
    ]}}}
    month = "matrices/month.cells"
    schedule["devices"]["m4max"]["monthly"] = [{"tag": "m1", "expected_hours": 0.6, "cells": month}, {"tag": "m2", "expected_hours": 0.7, "cells": month}]
    if holds:
        schedule["devices"]["m4max"]["monthly"].pop()
        schedule["devices"]["m4max"]["parts"][0]["rungs"] = [rung1]
    write(origin / month, "mac executorch model short-chat file=model.pte recipe=int4 backend=cpu\n")
    write(origin / "ops/dashboard-v1/schedule.json", json.dumps(schedule))
    cell = "mac executorch model short-chat file=model.pte recipe=int4 backend=cpu\n"
    write(origin / "matrices/anchors.cells", cell.strip() + " anchor=1\n")
    write(origin / part_a, "# comment\n\n" + cell * 4 + cell.strip() + " anchor=1\n" + cell.strip() + " exclude=fixture\n")
    write(origin / rung1, cell * 2)
    write(origin / rung2, cell)
    write(origin / rung3, cell)
    write(origin / part_b, cell.strip() + " beside=v1.2.3\n")
    write(origin / part_c, cell)
    write(origin / part_d, cell)
    in_turns = (cell.strip() + " turns=chat\n") * 2
    write(origin / part_e, in_turns + cell * 2 + cell.strip() + " turns=chat exclude=fixture\n")
    write(origin / rung_e1, in_turns)
    write(origin / rung_e2, "# Part e: a large model, expected session 40 min, with its session anchor.\n" + cell * 2)
    write(origin / "results/summary/fixture.txt", "summary\n")
    write(origin / "results/raw/2026-12-21-dashboard-v1-m4max-a-r3-mac/SESSION.json",
          json.dumps({"ended": "2026-12-21T08:00:00", "cells": rung3, "admitted": True}))
    write(origin / "scripts/dashboard_job.py", '''import json, os, subprocess, sys
from pathlib import Path
if '--dry-run' in sys.argv:
    assert sys.argv[1:] == ['m4max', '--dry-run', '--no-retake']
    if os.environ.get('TEST_CAMPAIGN'):
        import datetime
        sys.path.insert(0, os.environ['TEST_SCRIPTS'])
        import dashboard_job as dj
        dj.ROOT = os.getcwd()
        parts = dj.device_parts(json.loads(Path('ops/dashboard-v1/schedule.json').read_text())['devices']['m4max'])
        docs = {str(f.parent): json.loads(f.read_text()) for f in Path('results/raw').glob('*/SESSION.json')}
        ran = [(datetime.datetime.fromisoformat(d['ended']), name) for name, d in docs.items() if d.get('admitted') and d.get('ended')]
        covered = dj.part_sessions(parts, ran, {name: d.get('cells') for name, d in docs.items()}, 'matrices/week.cells')
        print('pending: ' + ', '.join(dj.parts_pending(parts, covered, datetime.datetime(2026, 12, 21))))
    else:
        print('pending: ' + os.environ.get('TEST_PENDING', 'a, b, c'))
    if 'release' in os.environ.get('TEST_PENDING', ''):
        path = Path('logs/dashboard-job/release-2026-12-21-m4max.cells')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('mac llama.cpp org/a short-chat\\nmac llama.cpp org/a short-chat beside=b99999\\n')
        print('release sitting:', path, '1 h, number 2')
else:
    with open(os.path.join(os.environ['TEST_ROOT'], 'jobs.jsonl'), 'a') as f:
        print(json.dumps({'args': sys.argv[1:], 'branch': os.environ['DASHBOARD_POST_FF_BRANCHES'],
                          'mark': os.environ['LEG_MARK'],
                          **({'left': Path(os.environ['BENCH_CELLS_LEFT_OUT']).read_text()}
                             if os.environ.get('BENCH_CELLS_LEFT_OUT') else {})}), file=f)
    outcome = os.environ.get('TEST_JOB_OUTCOME', 'failed')
    if outcome == 'failed':
        sys.exit(17)
    campaign = os.environ.get('TEST_CAMPAIGN', '2026-12-21-dashboard-v1-m4max-b-mac')
    anchor = campaign.removesuffix('-mac') + '-anchor-mac'
    ledger = Path('logs/dashboard-job/autopilot-ledger.tsv')
    ledger.parent.mkdir(parents=True, exist_ok=True)
    header = ('started', 'ended', 'dirs', 'check', 'bench_commit', 'summary_lines',
              'page', 'page_commit', 'push_bench', 'push_page', 'publish', 'note')
    def row(started, name, check, bench_push='pushed abc123', page_push='pushed def456'):
        return (started, '2026-12-21 09:10:00', name, check, 'abc123', '1 -> 2',
                'build 0 1s', 'def456', bench_push, page_push, 'published', 'fixture note')
    # Include a previous matching PASS and a newer unrelated post. The wrapper
    # must use the last matching row at or after the session start timestamp.
    rows = [header, row('2026-12-21 08:59:59', campaign, campaign + '=PASS')]
    if outcome != 'missing-post':
        rows.append(row('2026-12-21 09:00:00', campaign, campaign + '=PASS'))
        verdict = {'held': 'HOLD', 'failed-verdict': 'FAIL'}.get(outcome, 'PASS')
        rows.append(row('2026-12-21 09:00:00', anchor + ' ' + campaign,
                        anchor + '=' + verdict + ' ' + campaign + '=PASS',
                        'push refused: fetch failed' if outcome == 'refused-bench' else 'pushed abc123',
                        'push refused: not an ancestor' if outcome == 'refused-page' else 'pushed def456'))
    unrelated = '2026-12-21-dashboard-v1-m4max-c-mac'
    rows.append(row('2026-12-21 09:01:00', unrelated, unrelated + '=HOLD'))
    ledger.write_text(''.join('\\t'.join(r) + '\\n' for r in rows))
    if outcome == 'success':
        origin = Path(os.environ['TEST_ROOT']) / 'origin'
        result = origin / 'results/raw' / campaign / 'SESSION.json'
        result.parent.mkdir(parents=True)
        result.write_text(os.environ.get('TEST_RESULT', '{"admitted": true}'))
        subprocess.run(['git', 'add', 'results/raw/' + campaign], cwd=origin, check=True)
        subprocess.run(['git', '-c', 'user.name=Weekly Mac Selftest', '-c',
                        'user.email=fixture@example.invalid', 'commit', '-m', 'fixture result'],
                       cwd=origin, check=True)
    print('fixture job finished')
''')
    write(origin / "scripts/executorch_mac.py", '''import os, sys
assert '--dry-run' in sys.argv
if os.environ.get('BENCH_EXECUTORCH_BESIDE'):
    assert os.environ['BENCH_EXECUTORCH_TAG'] == os.environ['BENCH_EXECUTORCH_BESIDE'] == 'v1.2.3'
print('{"binarySha256": "%s"}' % ('missing' if os.environ.get('TEST_MISSING_INPUT') else 'present'))
''')
    write(origin / "scripts/prefetch_models.py", '''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
assert args[1:5] == ['--platform', 'mac', '--anchors', 'matrices/anchors.cells'], args
assert Path(args[0]).is_file()
assert os.environ['BENCH_EXTRA_CATALOG'] == os.environ.get('TEST_CALLER_CATALOG', 'models/extra-catalog.json')
with (Path(os.environ['TEST_ROOT']) / 'prefetch.jsonl').open('a') as f:
    f.write(json.dumps(args) + '\\n')
print('fixture prefetch table')
if os.environ.get('TEST_LEFT_OUT'):
    Path(args[args.index('--left-out') + 1]).write_text(os.environ['TEST_LEFT_OUT'])
sys.exit(int(os.environ.get('TEST_PREFETCH_STATUS', '0')))
''')
    write(origin / "scripts/dashboard_plan.py", (SCRIPTS.parent / "dashboard_plan.py").read_text())
    for generated in "BenchmarkApp.xcodeproj/project.pbxproj", "Sources/Info.plist":
        write(origin / "ios/BenchmarkApp" / generated, "as committed\n")
    write(origin / "scripts/mac_build.py", '''import os, sys
dry = sys.argv[2:] == ['--dry-run']
assert sys.argv[1] == 'renew' and (dry or not sys.argv[2:]), sys.argv
path = os.path.join(os.environ['TEST_ROOT'], 'program')
state = open(path).read() if os.path.exists(path) else 'new'
if state in ('old', 'fails'):
    print('it was built from other code: it ' + ('would be' if dry else 'is') + ' built again')
    if dry:
        sys.exit()
    with open(os.path.join(os.environ['TEST_ROOT'], 'builds'), 'a') as f:
        f.write('build\\n')
print({'broken': 'fixture: no project file', 'patches': 'fixture: run bootstrap.sh', 'fails': 'the build failed, see fixture'}.get(state, ''), end='')
sys.exit({'new': 0, 'old': 0, 'fails': 2, 'broken': 2, 'patches': 3}[state])
''')
    write(origin / "scripts/build_mac_beside.py", '''import os, sys
with open(os.path.join(os.environ['TEST_ROOT'], 'builds'), 'a') as f:
    f.write('beside ' + ' '.join(sys.argv[1:]) + '\\n')
sys.exit(int(os.environ.get('TEST_BESIDE_STATUS', '0')))
''')
    for name in ("stack.sh", "part.sh", "inputs_check.sh"):
        write(origin / "scripts/weekly_mac" / name, (SCRIPTS / name).read_text())
    write(origin / "scripts/weekly_mac/once_more.py", '''import os, sys
assert sys.argv[1:] == ['2026-12-' + os.environ.get('TEST_DAY', '21')], sys.argv
assert os.environ['BENCH_PREFETCH_MAX_FETCH'] == '5000000000', 'asked with the limit of the part'
if 'TEST_SCRIPTS' in os.environ:        # the real one, of the results in this checkout
    import importlib.util
    spec = importlib.util.spec_from_file_location('real', os.environ['TEST_SCRIPTS'] + '/weekly_mac/once_more.py')
    real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real)
    real.ROOT = os.getcwd()
    sys.exit(real.main(sys.argv[1:]))
print(os.environ.get('TEST_ONCE_MORE', ''), end='')
print('fixture: why there is no answer', file=sys.stderr)
sys.exit(int(os.environ.get('TEST_ONCE_MORE_STATUS', '0')))
''')
    git(origin, env, "init", "-b", "main")
    git(origin, env, "add", ".")
    git(origin, env, "-c", "user.name=Weekly Mac Selftest", "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture")
    git(root, env, "clone", str(origin), str(worktree))
    git(worktree, env, "checkout", "-b", "weekly-test")
    if holds:
        return held_sessions(root, env, worktree)
    day = "20261221"   # the fake date's day (tools/date above)
    records = [{"rec": "add", "id": "1", "label": "weekly-mac-part-c"},
               {"rec": "add", "id": "2", "label": "weekly-mac-rung-a-r2"},
               {"rec": "state", "id": "2", "state": "running"},
               # weekly-mac-part-b failed twice today: the stacker does not queue it again
               {"rec": "add", "id": f"lane-{day}-090000-1", "label": "weekly-mac-part-b"},
               {"rec": "state", "id": f"lane-{day}-090000-1", "state": "failed"},
               {"rec": "add", "id": f"lane-{day}-120000-1", "label": "weekly-mac-part-b"},
               {"rec": "state", "id": f"lane-{day}-120000-1", "state": "failed"},
               # rung a-r1 failed once today: it is queued again
               {"rec": "add", "id": f"lane-{day}-090000-2", "label": "weekly-mac-rung-a-r1"},
               {"rec": "state", "id": f"lane-{day}-090000-2", "state": "failed"}]
    write(Path(env["WEEKLY_MAC_QUEUE_FILE"]), "".join(json.dumps(r) + "\n" for r in records))

    dry_env = env.copy()
    del dry_env["WEEKLY_MAC_WAIT_CMD"]
    out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1")
    assert out.splitlines() == ["would queue weekly-mac-rung-a-r1 hold_max 4875"], out
    log = Path(env["WEEKLY_MAC_LOG"]).read_text()
    assert "weekly-mac-part-b failed twice today: not queued again" in log, log
    assert "weekly-mac-part-c already queued or running" in log, log
    assert "weekly-mac-rung-a-r2 already queued or running" in log, log
    assert "weekly-mac-rung-a-r3 admitted this week" in log, log
    assert not (root / "adds.jsonl").exists()
    print("PASS stack dry: rung/whole-part holds, queued/running and admitted skips, no wait tool or adds")
    two_queues(root, env, dry_env)
    # a rung and a part that the week counts as measured, and whose left-out rows have their files now
    once_more = f"a\t{rung3}\tr\nd\t{part_d}\tr1; r2\n"
    after = "to be measured once more after the week's own lists: a d"
    # one of the week's own lists is to be queued, waits (c), or failed twice today (b): they go first
    for own, queued in (("a, b, c", ["would queue weekly-mac-rung-a-r1 hold_max 4875"]), ("c", []), ("b", [])):
        Path(env["WEEKLY_MAC_LOG"]).write_text("")
        out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_ONCE_MORE=once_more, TEST_PENDING=own)
        assert out.splitlines() == queued and after in Path(env["WEEKLY_MAC_LOG"]).read_text(), (own, out, Path(env["WEEKLY_MAC_LOG"]).read_text())
    # ... each by itself: rungs of the week that wait or run, rungs that failed twice today, rungs and a part queued just now
    def queue(*entries):
        return "".join(json.dumps(r) + "\n" for n, (label, state) in enumerate(entries)
                       for r in ({"rec": "add", "id": f"lane-{day}-{n:06}-1", "label": label}, {"rec": "state", "id": f"lane-{day}-{n:06}-1", "state": state}))
    r1, r2 = "weekly-mac-rung-a-r1", "weekly-mac-rung-a-r2"
    for own, waits, queued in (("a", queue((r1, "queued"), (r2, "running")), []), ("a", queue(*[(r1, "failed"), (r2, "failed")] * 2), []),
                               ("a", "", [f"would queue {r1} hold_max 4875", f"would queue {r2} hold_max 2625"]), ("b", "", ["would queue weekly-mac-part-b hold_max 1500"])):
        Path(env["WEEKLY_MAC_LOG"]).write_text("")
        Path(env["WEEKLY_MAC_QUEUE_FILE"]).write_text(waits)
        out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_ONCE_MORE=once_more, TEST_PENDING=own)
        assert out.splitlines() == queued and after in Path(env["WEEKLY_MAC_LOG"]).read_text(), (own, waits, out, Path(env["WEEKLY_MAC_LOG"]).read_text())
    write(Path(env["WEEKLY_MAC_QUEUE_FILE"]), "".join(json.dumps(r) + "\n" for r in records))
    out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_ONCE_MORE=once_more, TEST_PENDING="none")
    assert out.splitlines() == ["would queue weekly-mac-rung-a-r3 hold_max 2625", "would queue weekly-mac-part-d hold_max 4500"], out
    # a monthly list, queued just now or waiting, holds none of them back
    monthly = queue(("weekly-mac-part-m1", "queued"))
    for waits, first in (("", ["would queue weekly-mac-part-m1 hold_max 2700"]), (monthly, [])):
        Path(env["WEEKLY_MAC_QUEUE_FILE"]).write_text(waits)
        out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_ONCE_MORE=once_more, TEST_PENDING="m1", TEST_HOUR="22")
        assert out.splitlines() == [*first, "would queue weekly-mac-rung-a-r3 hold_max 2625", "would queue weekly-mac-part-d hold_max 4500"], (waits, out)
    # a monthly list to be measured once more goes at night too, with its hours in the entry
    for hour, queued in (("09", []), ("22", ["would queue weekly-mac-part-m1 hold_max 2700"])):
        Path(env["WEEKLY_MAC_QUEUE_FILE"]).write_text("")
        out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_ONCE_MORE=f"m1\t{month}\tr\n", TEST_PENDING="none", TEST_HOUR=hour)
        assert out.splitlines() == queued, (hour, out)
    write(Path(env["WEEKLY_MAC_QUEUE_FILE"]), "".join(json.dumps(r) + "\n" for r in records))
    out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_ONCE_MORE=once_more, TEST_ONCE_MORE_STATUS="1", TEST_PENDING="none")
    log = Path(env["WEEKLY_MAC_LOG"]).read_text()
    assert out == "" and "cannot tell which lists left rows out" in log and "fixture: why there is no answer" in log, (out, log)
    print("PASS stack once more: a list whose left-out rows have their files is queued again behind the week's own lists; without an answer the week goes on as before")

    # the monthly lists: queued when the week's own are measured, at night, one at a time
    m1, m2 = "would queue weekly-mac-part-m1 hold_max 2700", "would queue weekly-mac-part-m2 hold_max 3150"
    waits = {state: json.dumps({"rec": "add", "id": "lane-20261221-000009-1", "label": "weekly-mac-part-m1"}) + "\n"
             + json.dumps({"rec": "state", "id": "lane-20261221-000009-1", "state": state}) + "\n" for state in ("queued", "running", "done")}
    queue_file = Path(env["WEEKLY_MAC_QUEUE_FILE"])
    before = queue_file.read_text()
    for hour, own, state, queued, says in (
            ("09", "m1, m2", "", [], "m2 waits: a monthly list is queued between the hours 22-6 only"), ("21", "m1", "", [], "between the hours 22-6 only"),
            ("22", "m1, m2", "", [m1], "m2 waits: one monthly list at a time, now weekly-mac-part-m1"), ("05", "m1", "", [m1], ""), ("06", "m1", "", [], "between the hours 22-6 only"),
            ("22", "m1, m2", "queued", [], "m2 waits: one monthly list at a time"), ("23", "m2", "running", [], "m2 waits: one monthly list at a time"), ("23", "m2", "done", [m2], ""),
            ("23", "m1", "done", [m1], "")):     # came up by day, or was not admitted: again
        Path(env["WEEKLY_MAC_LOG"]).write_text("")
        queue_file.write_text(before + waits.get(state, ""))
        out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_PENDING=own, TEST_HOUR=hour)
        assert out.splitlines() == queued and says in Path(env["WEEKLY_MAC_LOG"]).read_text(), (hour, own, state, out, Path(env["WEEKLY_MAC_LOG"]).read_text())
    queue_file.write_text(before)
    out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_PENDING="m1", TEST_HOUR="13", WEEKLY_MAC_MONTHLY_HOURS="9-17")
    assert out.splitlines() == [m1], out
    assert "is not from-to in hours" in run(dry_env, "stack.sh", expected=2, WEEKLY_MAC_DRY="1", WEEKLY_MAC_MONTHLY_HOURS="night")
    out = run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_PENDING="a, m1", TEST_HOUR="22")
    assert out.splitlines() == ["would queue weekly-mac-rung-a-r1 hold_max 4875"], out
    assert "m1 waits: a monthly list goes when no weekly part is pending" in Path(env["WEEKLY_MAC_LOG"]).read_text()
    a_newer_program(root, env, dry_env, worktree, (rung1, rung2, rung3))

    # an entry the schedule holds wrongly costs only itself, with a notice for each and exit 3
    good = json.dumps(schedule)
    parts, months = (schedule["devices"]["m4max"][x] for x in ("parts", "monthly"))
    parts[1]["expected_hours"] = "soon"
    parts[0]["rungs"][0] = "matrices/m4max-a-gone.cells"
    months[0].pop("expected_hours")
    def publish(text):
        write(origin / "ops/dashboard-v1/schedule.json", text)
        git(origin, env, "-c", "user.name=Weekly Mac Selftest", "-c", "user.email=fixture@example.invalid", "commit", "-q", "-am", "schedule")
    publish(json.dumps(schedule))
    kept = Path(env["WEEKLY_MAC_QUEUE_FILE"]).read_text()
    write(Path(env["WEEKLY_MAC_QUEUE_FILE"]), "")
    out = run(dry_env, "stack.sh", expected=3, WEEKLY_MAC_DRY="1", TEST_PENDING="a, b, c")
    assert out.splitlines() == ["would queue weekly-mac-rung-a-r2 hold_max 2625", "would queue weekly-mac-part-c hold_max 4500"], out
    out = run(dry_env, "stack.sh", expected=3, WEEKLY_MAC_DRY="1", TEST_PENDING="m1, m2", TEST_HOUR="22")
    assert out.splitlines() == ["would queue weekly-mac-part-m2 hold_max 3150"], out
    log = Path(env["WEEKLY_MAC_LOG"]).read_text()
    for text in ("LEFT OUT: part b: expected_hours 'soon' is not", "LEFT OUT: weekly-mac-rung-a-gone: matrices/m4max-a-gone.cells is not on", "LEFT OUT: part m1: expected_hours 'null' is not"):
        assert text in log, (text, log)
    publish(good)
    schedule = json.loads(good)
    write(Path(env["WEEKLY_MAC_QUEUE_FILE"]), kept)
    print("PASS stack monthly lists: queued once no weekly part is pending, at night, one at a time; an entry that cannot be queued costs only itself")

    # Also inspect real add argv using the fake queue, including the delayed job environment
    # (the queue without today's failures, so part b is queued again).
    write(Path(env["WEEKLY_MAC_QUEUE_FILE"]), "".join(json.dumps(r) + "\n" for r in records[:3]))
    # The stack makes the part's tree and disk checks before it queues anything.
    readme = worktree / "ops/dashboard-v1/schedule.json"
    readme.write_text(readme.read_text() + "\n")
    notes = root / "notifications.jsonl"
    def refused(text, **extra):
        run(env, "stack.sh", expected=3, WEEKLY_MAC_DRY="0", WEEKLY_MAC_FORCE="1", TMPDIR="tmp", **extra)
        assert text in json.loads(notes.read_text().splitlines()[-1])[0], notes.read_text()
        assert len(notes.read_text().splitlines()) == 1 and not (root / "adds.jsonl").exists()
        notes.unlink()
    refused("tracked changes in")
    git(worktree, env, "checkout", "--", "ops/dashboard-v1/schedule.json")
    refused("under 50: not queued", TEST_FREE_GB="49")
    stray = worktree / "results/summary/stray.csv"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("x\n")
    refused("files outside HEAD in")
    git(worktree, env, "add", "results/summary/stray.csv")
    refused("files outside HEAD in")
    git(worktree, env, "rm", "-q", "--cached", "results/summary/stray.csv")
    stray.unlink()
    print("PASS stack pre-queue checks: a tracked change or a disk under 50 GB queues nothing")
    run(env, "stack.sh", WEEKLY_MAC_DRY="0", WEEKLY_MAC_FORCE="1", TMPDIR="tmp")
    adds = [json.loads(line) for line in (root / "adds.jsonl").read_text().splitlines()]
    assert len(adds) == 2, adds
    for args, label, hold, tag in zip(adds, ("weekly-mac-rung-a-r1", "weekly-mac-part-b"),
                                     ("4875", "1500"), ("a-r1", "b")):
        assert args[:11] == ["add", "--lane", env["WEEKLY_MAC_QUEUE_LANE"], "--kind", "bench", "--label", label,
                             "--hold-max", hold, "--mem-need", "24"], args
        assert args[11:15] == ["--cwd", str(worktree), "--released-only",
                               "the pinned engines of environment.lock.json (weekly table)"], args
        payload = args[args.index("--") + 1:]
        assert payload[0] == "env" and payload[-3:] == ["bash", str(worktree / "scripts/weekly_mac/part.sh"), tag], payload
        assert f"WEEKLY_MAC_WORKTREE={worktree}" in payload and f"WEEKLY_MAC_LOG={env['WEEKLY_MAC_LOG']}" in payload
        assert f"WEEKLY_MAC_NOTIFY_CMD={env['WEEKLY_MAC_NOTIFY_CMD']}" in payload
        assert f"TMPDIR={env['TMPDIR']}" in payload and "WEEKLY_MAC_FORCE=1" in payload
        assert "BENCH_PREFETCH_MAX_FETCH=5000000000" in payload, payload     # the nights' limit
    assert f"WEEKLY_MAC_CELLS={rung1}" in adds[0] and "WEEKLY_MAC_PART=a" in adds[0]
    assert adds[0][adds[0].index("--note") + 1] == "stack.sh: rung of part a, 2 of 4 launches of expected_hours 2, + anchor, x 1.25"
    assert adds[1][adds[1].index("--note") + 1] == "stack.sh: expected_hours 0.333333 x 1.25"
    print("PASS stack fake queue: quoted command argv and delayed job environment including absolute TMPDIR and force")

    run(env, "stack.sh", WEEKLY_MAC_DRY="0", TEST_ONCE_MORE=once_more)
    run(env, "stack.sh", WEEKLY_MAC_DRY="0", TEST_ONCE_MORE=once_more, TEST_PENDING="none")
    more = [json.loads(line) for line in (root / "adds.jsonl").read_text().splitlines()][2:]
    marks = [(args[args.index("--label") + 1], "WEEKLY_MAC_ONCE_MORE=1" in args, "WEEKLY_MAC_FORCE=1" in args) for args in more]
    assert marks == [("weekly-mac-rung-a-r1", False, False), ("weekly-mac-part-b", False, False),
                     ("weekly-mac-rung-a-r3", True, False), ("weekly-mac-part-d", True, False)], marks
    print("PASS stack once more: such an entry is marked, and is not forced")

    out = run(env, "part.sh", "m1", WEEKLY_MAC_DRY="1", TEST_PENDING="m1")
    assert "inputs: 1 executorch lines checked, 0 missing (matrices/month.cells" in out and "would run: dashboard_job.py m4max --once --part m1" in out, out
    (root / "prefetch.jsonl").unlink()       # counted below
    # its entry carries the hours: by day it measures nothing, not even its files are asked for
    earlier = (root / "adds.jsonl").read_text()
    run(env, "stack.sh", WEEKLY_MAC_DRY="0", TEST_PENDING="m1, m2", TEST_HOUR="22")
    adds = [json.loads(line) for line in (root / "adds.jsonl").read_text()[len(earlier):].splitlines()]
    (root / "adds.jsonl").write_text(earlier)
    assert len(adds) == 1 and "WEEKLY_MAC_HOURS=22-6" in json.dumps(adds[0]) and "part.sh" in json.dumps(adds[0]), adds
    # ... and when it still waits after the night, the first run of the day takes it out: at 07:05, or at 09:10 when the Mac was off
    full = queue_file.read_text()
    row = {"rec": "add", "id": "lane-20261220-224000-7", "label": "weekly-mac-part-m1", "cmd": ["env", "A=b c", "WEEKLY_MAC_HOURS=22-6", "bash", "part.sh", "m1"]}
    for hour, state, more, taken, says in (
            ("07", None, {}, True, "weekly-mac-part-m1 taken out of the queue"), ("09", "queued", {}, True, "weekly-mac-part-m1 taken out of the queue"),
            ("07", "done", {}, False, ""), ("07", "running", {}, False, "weekly-mac-part-m1 runs outside its hours 22-6: left to its end"),
            ("07", None, {"TEST_WITHDRAW_FAILS": "1"}, True, "weekly-mac-part-m1 stays in the queue: withdraw lane-20261220-224000-7: band: lane-20261220-224000-7 is running"),
            ("07", "withdrawn", {}, False, ""), ("05", None, {}, False, ""), ("22", None, {}, False, "weekly-mac-part-m1 already queued or running")):
        Path(env["WEEKLY_MAC_LOG"]).write_text("")
        queue_file.write_text(full + json.dumps(row) + "\n" + (json.dumps({"rec": "state", "id": row["id"], "state": state}) + "\n" if state else ""))
        run(env, "stack.sh", WEEKLY_MAC_DRY="0", TEST_PENDING="m1", TEST_HOUR=hour, **more)
        said = Path(env["WEEKLY_MAC_LOG"]).read_text()
        new = [json.loads(line) for line in (root / "adds.jsonl").read_text()[len(earlier):].splitlines()]
        (root / "adds.jsonl").write_text(earlier)
        assert ([x for x in new if x[0] == "withdraw"] == [["withdraw", row["id"]]]) == taken and says in said and "FAIL" not in said, (hour, state, new, said)
        assert [x[0] for x in new if x[0] != "withdraw"] == [], (hour, state, new)
    queue_file.write_text(full + json.dumps(row) + "\n")
    assert run(dry_env, "stack.sh", WEEKLY_MAC_DRY="1", TEST_PENDING="m1", TEST_HOUR="07").splitlines() == ["would take out " + row["id"]]
    queue_file.write_text(full)
    print("PASS stack monthly lists: an entry that waited over the night is taken out by day; one that runs, or that the queue keeps, stays")
    for hour, says in (("09", "to be measured between the hours 22-6 only: nothing to do"), ("21", "nothing to do"), ("23", "would run: dashboard_job.py"), ("05", "would run: dashboard_job.py")):
        out = run(env, "part.sh", "m1", WEEKLY_MAC_DRY="1", TEST_PENDING="m1", TEST_HOUR=hour, WEEKLY_MAC_HOURS="22-6")
        assert says in out and (root / "prefetch.jsonl").exists() == ("would run" in says), (hour, out)
        (root / "prefetch.jsonl").unlink(missing_ok=True)
    # Rows in turns are launched twice (four of the part's six launches in the first list), a list that names more minutes
    # than the part's share gets them, and the queue keeps the part's own memory free.
    (root / "adds.jsonl").unlink()
    run(env, "stack.sh", WEEKLY_MAC_DRY="0", WEEKLY_MAC_FORCE="1", TMPDIR="tmp", TEST_PENDING="e")
    adds = [json.loads(line) for line in (root / "adds.jsonl").read_text().splitlines()]
    assert [(a[a.index("--label") + 1], a[a.index("--hold-max") + 1], a[a.index("--mem-need") + 1], a[a.index("--note") + 1]) for a in adds] == [
        ("weekly-mac-rung-e-r1", "3375", "48", "stack.sh: rung of part e, 4 of 6 launches of expected_hours 1, + anchor, x 1.25"),
        ("weekly-mac-rung-e-r2", "3000", "48", "stack.sh: rung of part e, its file expects 40 min, x 1.25")], adds
    print("PASS stack holds: rows in turns count twice, a list's own longer minutes win, the part's memory is asked for")

    out = run(env, "part.sh", "b", WEEKLY_MAC_DRY="1")
    assert "inputs: 1 executorch lines checked, 0 missing" in out, out
    assert "would run: dashboard_job.py m4max --once --part b" in out, out
    out = run(env, "part.sh", "a-r1", WEEKLY_MAC_DRY="1", WEEKLY_MAC_CELLS=rung1, WEEKLY_MAC_PART="a")
    assert f"would run: dashboard_job.py m4max --once --cells {rung1} --suffix a-r1 --no-retake" in out, out
    assert not (root / "jobs.jsonl").exists()
    out = run(env, "part.sh", "a-r1", WEEKLY_MAC_DRY="1", WEEKLY_MAC_CELLS=rung1, WEEKLY_MAC_PART="a",
              BENCH_EXTRA_CATALOG="models/caller.json", TEST_CALLER_CATALOG="models/caller.json")
    normalized_rung = str(worktree / "matrices/../matrices") + "/" + Path(rung1).name
    out = run(env, "part.sh", "a-r1", WEEKLY_MAC_DRY="1", WEEKLY_MAC_CELLS=normalized_rung, WEEKLY_MAC_PART="a")
    assert f"--cells {normalized_rung}" in out, out
    prefetches = root / "prefetch.jsonl"
    assert [json.loads(line) for line in prefetches.read_text().splitlines()] == [
        [part_b, "--platform", "mac", "--anchors", "matrices/anchors.cells", "--dry-run"],
        [rung1, "--platform", "mac", "--anchors", "matrices/anchors.cells", "--extra-catalog",
         "models/updates-pairs-catalog.json", "--dry-run"],
        [rung1, "--platform", "mac", "--anchors", "matrices/anchors.cells", "--dry-run"],
        [normalized_rung, "--platform", "mac", "--anchors", "matrices/anchors.cells", "--extra-catalog",
         "models/updates-pairs-catalog.json", "--dry-run"],
    ]
    assert "fixture prefetch table" in Path(env["WEEKLY_MAC_LOG"]).read_text()
    prefetch_before = prefetches.read_text()
    print("PASS part dry: whole and rung args, inputs and 50 GB boundary")

    out = run(env, "part.sh", "b", expected=3, TEST_FREE_GB="49", WEEKLY_MAC_DRY="0")
    assert "STOP: internal disk 49 GB free, under 50" in out, out
    assert not (root / "jobs.jsonl").exists()
    assert prefetches.read_text() == prefetch_before
    notifications = root / "notifications.jsonl"
    fallback = root / "notify-fallback.txt"
    part_message = "2026-12-21 09:00:00 Weekly Mac part b: Stopped before measuring: internal disk 49 GB free, under 50: not measured until it is freed"
    assert json.loads(notifications.read_text().splitlines()[-1]) == [part_message]
    assert not fallback.exists()
    print("PASS part disk guard: stopped before job, single-argument notification")

    out = run(env, "part.sh", "b", expected=3, TEST_MISSING_INPUT="1", WEEKLY_MAC_DRY="1")
    assert "STOP: inputs missing, not measured:" in out and "rc 75" in out, out
    assert not (root / "jobs.jsonl").exists()
    assert len(notifications.read_text().splitlines()) == 1
    assert not fallback.exists()
    print("PASS part inputs guard: missing runner stops job without sending a dry-run notification")

    for status in (2, 3, 4):
        out = run(env, "part.sh", "b", expected=status, TEST_PREFETCH_STATUS=str(status))
        assert f"STOP: model prefetch exited {status}" in out, out
        assert not (root / "jobs.jsonl").exists()
    assert json.loads(prefetches.read_text().splitlines()[-1])[:-1] == [
        part_b, "--platform", "mac", "--anchors", "matrices/anchors.cells", "--left-out"]
    print("PASS part prefetch: table in log, dry flag, disk guard precedes prefetch, errors stop job")

    run(env, "part.sh", "b", expected=17, WEEKLY_MAC_DRY="0")
    jobs = [json.loads(line) for line in (root / "jobs.jsonl").read_text().splitlines()]
    assert jobs == [{"args": ["m4max", "--once", "--part", "b"], "branch": "weekly-test", "mark": env["LEG_MARK"]}], jobs
    print("PASS part fake job: job args, branch export, exit status")

    built, state, generated = root / "builds", root / "program", [worktree / "ios/BenchmarkApp" / f for f in ("BenchmarkApp.xcodeproj/project.pbxproj", "Sources/Info.plist")]
    def with_program(is_, expected, **more):
        state.write_text(is_)
        built.unlink(missing_ok=True)
        said, before = len(notifications.read_text().splitlines()), len((root / "jobs.jsonl").read_text().splitlines())
        out = run(env, "part.sh", "b", expected=expected, **more)
        assert [f.read_text() for f in generated] == ["as committed\n"] * 2, generated      # else the next part stops at a tracked change
        return (out, built.read_text().count("build") if built.exists() else 0, len((root / "jobs.jsonl").read_text().splitlines()) - before,
                [json.loads(line)[0] for line in notifications.read_text().splitlines()[said:]])
    out, n, jobs, _ = with_program("old", 17)
    assert (n, jobs) == (1, 1) and "the program: it was built from other code: it is built again" in out, out
    out, n, jobs, _ = with_program("old", 0, WEEKLY_MAC_DRY="1")
    assert (n, jobs) == (0, 0) and "(dry) it was built from other code: it would be built again" in out, out
    out, n, jobs, told = with_program("fails", 3)
    assert (n, jobs, len(told)) == (1, 0, 1) and "the program is not of this checkout's code: the build failed, see fixture" in told[0], (out, told)
    for is_, words in ("broken", "fixture: no project file"), ("patches", "fixture: run bootstrap.sh"):
        out, n, jobs, told = with_program(is_, 3)
        assert (n, jobs) == (0, 0) and "the program is not of this checkout's code: " + words in told[0], out
        out, n, jobs, told = with_program(is_, 0, WEEKLY_MAC_DRY="1")
        assert (n, jobs, told) == (0, 0, []) and "(dry) would stop: the program is not of this checkout's code: " + words in out, out
    for status, words in ("0", False), ("75", True):        # the pairs' second program comes after the first one, and holds nothing up
        out, n, jobs, told = with_program("old", 17, TEST_BESIDE_STATUS=status)
        assert (n, jobs) == (1, 1) and built.read_text().splitlines() == ["build", f"beside --for {part_b}"], built.read_text()
        assert ("a second program for the pairs of this part is not there" in out) is words, out
    for f in generated:       # a build that was cut off left them so
        f.write_text("as xcodegen writes it\n")
    assert with_program("new", 17)[1:3] == (0, 1)
    state.write_text("new")
    print("PASS part program: built again when the code changed, stopped when it cannot be")

    # the rows the prefetch leaves out reach the job by a file, and the morning check by one line each
    big = "\torg/big big.gguf (8.1 GB, over the limit of this run)\n"
    left, left_log = f"llama.cpp org/big short-chat{big}llama.cpp org/big long-chat{big}mlx-lm org/two short-chat\torg/two * (2 files, 9.0 GB, the download broke off)\n", root / "left-out.log"
    run(env, "part.sh", "b", expected=17, BENCH_PREFETCH_MAX_FETCH="5000000000")
    assert "--left-out" in json.loads(prefetches.read_text().splitlines()[-1]) and not left_log.exists()
    run(env, "part.sh", "b", expected=17, BENCH_PREFETCH_MAX_FETCH="5000000000", TEST_LEFT_OUT=left)
    jobs = [json.loads(line) for line in (root / "jobs.jsonl").read_text().splitlines()]
    assert "left" not in jobs[-2] and jobs[-1]["left"] == left, jobs
    quoted = str(worktree).replace(" ", "\\ ")
    want = (f"2026-12-21 09:00:00 b left out for want of their model files: org/big big.gguf (8.1 GB, over the limit of this run), "
            "org/two * (2 files, 9.0 GB, the download broke off); rows: 3; "
            "once they are here, or can be fetched before the sitting, the list is measured again, on a later day of this week or with its next turn; "
            f"to fetch them now: cd {quoted} && BENCH_EXTRA_CATALOG=models/extra-catalog.json BENCH_PREFETCH_MAX_FETCH= ")
    assert left_log.read_text().startswith(want) and left_log.read_text().endswith(f" scripts/prefetch_models.py {part_b} --platform mac --anchors matrices/anchors.cells\n"), left_log.read_text()
    run(env, "part.sh", "b", expected=3, BENCH_PREFETCH_MAX_FETCH="5000000000", TEST_LEFT_OUT=left, TEST_PREFETCH_STATUS="3")
    assert len(left_log.read_text().splitlines()) == 2 and len((root / "jobs.jsonl").read_text().splitlines()) == len(jobs)
    # a list the week counts as measured: only as one to be measured once more, asked again now, and only when its files come
    count = lambda: len((root / "jobs.jsonl").read_text().splitlines())       # noqa: E731
    before = count()
    named = f"a\t{rung3}\tr\nd\t{part_d}\tr1; r2\n"
    for extra in ({}, {"TEST_ONCE_MORE": named}, {"WEEKLY_MAC_ONCE_MORE": "1"}, {"WEEKLY_MAC_ONCE_MORE": "1", "TEST_ONCE_MORE": f"a\t{rung3}\tr\n"}):
        assert "nothing to do" in run(env, "part.sh", "d", BENCH_PREFETCH_MAX_FETCH="5000000000", **extra) and count() == before, extra
    again = {"WEEKLY_MAC_ONCE_MORE": "1", "TEST_ONCE_MORE": named, "BENCH_PREFETCH_MAX_FETCH": "5000000000"}
    out = run(env, "part.sh", "d", expected=3, TEST_LEFT_OUT=left, **again)
    assert "and they did not come: org/big big.gguf" in out and count() == before, out
    run(env, "part.sh", "d", expected=17, **again)
    assert count() == before + 1 and json.loads((root / "jobs.jsonl").read_text().splitlines()[-1])["args"][-1] == "d"
    print("PASS part once more: asked again at its start, and not measured when a file does not come")
    tries, given_up = root / "once-more.tsv", lambda: [ln for ln in left_log.read_text().splitlines() if "left out for this week" in ln] if left_log.exists() else []
    assert tries.read_text() == f"2026-12-21 09:00:00\t{part_d}\n" * 2, "a try that stopped at the download counts"
    assert given_up() == [f"2026-12-21 09:00:00 d left out for this week: tried once more twice, without an admitted session; rows: r1; r2; they come with the list's next turn; why: {env['WEEKLY_MAC_LOG']}"]
    # ... of a rung whose part the week counts as done
    run(env, "part.sh", "a-r3", expected=17, WEEKLY_MAC_CELLS=rung3, WEEKLY_MAC_PART="a", TEST_PENDING="b, c", **again)
    assert tries.read_text().splitlines()[2:] == [f"2026-12-21 09:00:00\t{rung3}"] and len(given_up()) == 1, "a first try, and a list of its own"
    # an entry that waited over Sunday stands for the new week's own list, and is no second try; not once that is measured
    stood = {"WEEKLY_MAC_ONCE_MORE": "1", "TEST_PENDING": "a, d", "BENCH_PREFETCH_MAX_FETCH": "5000000000"}
    for tag, cells, more in (("d", part_d, {}), ("a-r1", rung1, {"WEEKLY_MAC_CELLS": rung1, "WEEKLY_MAC_PART": "a"})):
        written, begun = tries.read_text(), count()
        for day, status, runs in (("2026-12-20", 17, 1), ("2026-12-21", 0, 1)):
            session = worktree / f"results/raw/{day}-dashboard-v1-m4max-{tag}-x-mac/SESSION.json"
            session.parent.mkdir()
            session.write_text(json.dumps({"ended": f"{day} 08:00:00", "cells": cells, "admitted": True}))
            out = run(env, "part.sh", tag, expected=status, **stood, **more)
            assert count() == begun + runs and ("nothing to do" in out) == (status == 0) and tries.read_text() == written, (tag, day, out)
        for day in ("2026-12-20", "2026-12-21"):
            shutil.rmtree(worktree / f"results/raw/{day}-dashboard-v1-m4max-{tag}-x-mac")
    print("PASS part once more: an entry that waited over Sunday is measured as the new week's own list")
    # an admitted session after the start of the second try: nothing is said
    fine = worktree / "results/raw/2026-12-21-dashboard-v1-m4max-a-r3-x-mac/SESSION.json"
    fine.parent.mkdir()
    fine.write_text(json.dumps({"ended": "2026-12-21 09:30:00", "cells": rung3, "admitted": True}))
    run(env, "part.sh", "a-r3", expected=17, WEEKLY_MAC_CELLS=rung3, WEEKLY_MAC_PART="a", **again)
    assert len(tries.read_text().splitlines()) == 4 and len(given_up()) == 1, given_up()
    shutil.rmtree(fine.parent)
    left_log.unlink()
    print("PASS part once more: each try is written down, and the rows are named once after a second one that was not admitted")
    run(env, "part.sh", "b", WEEKLY_MAC_DRY="1", BENCH_PREFETCH_MAX_FETCH="5000000000")
    assert "--left-out" not in json.loads(prefetches.read_text().splitlines()[-1])
    run(env, "part.sh", "b", expected=17, TEST_LEFT_OUT=left)
    assert json.loads((root / "jobs.jsonl").read_text().splitlines()[-1])["left"] == left, "without a limit too"
    print("PASS part files that do not come: the left-out rows reach the job and left-out.log, also when the prefetch stops the part")

    jobs_before = (root / "jobs.jsonl").read_text()
    out = run(env, "part.sh", "b", expected=3, TEST_FAIL_START_DATE="1", TMPDIR="tmp")
    assert "STOP: date failed" in out, out
    run(env, "part.sh", "b", expected=1, WEEKLY_MAC_LOG=str(root))
    assert (root / "jobs.jsonl").read_text() == jobs_before
    print("PASS part startup guards: start timestamp failure and unwritable log stop before measuring")

    # Both wrappers use the same optional notification contract. Test a callback
    # that succeeds, one that returns a failure, and a genuinely unset variable.
    stack_failure = {"WEEKLY_MAC_QUEUE_FILE": str(root / "absent.jsonl")}
    run(env, "stack.sh", expected=3, **stack_failure)
    stack_message = f"2026-12-21 09:00:00 Weekly Mac stack: cannot read {root / 'absent.jsonl'}"
    assert json.loads(notifications.read_text().splitlines()[-1]) == [stack_message]
    assert not fallback.exists()
    for script, args, overrides, message in [
        ("stack.sh", (), stack_failure, stack_message),
        ("part.sh", ("b",), {"TEST_FREE_GB": "49"}, part_message),
    ]:
        run(env, script, *args, expected=3, TEST_NOTIFY_STATUS="1", **overrides)
        assert json.loads(notifications.read_text().splitlines()[-1]) == [message]
        assert fallback.read_text().splitlines()[-1] == message
        unset_notify = env.copy()
        del unset_notify["WEEKLY_MAC_NOTIFY_CMD"]
        before = notifications.read_text()
        run(unset_notify, script, *args, expected=3, **overrides)
        assert notifications.read_text() == before
        assert fallback.read_text().splitlines()[-2:] == [message, message]
    log = Path(env["WEEKLY_MAC_LOG"]).read_text()
    assert log.count("notification failed: kept in notify-fallback.txt") >= 2
    print("PASS notifications: stack and part callback success, failure and unset fallback")

    # A PASS is insufficient without the result on origin/main. Once the campaign
    # does exist upstream, stale rows, a HOLD/FAIL, and refused pushes must still fail.
    run(env, "part.sh", "b", expected=4, TEST_JOB_OUTCOME="not-pushed")
    assert "missing from origin/main" in notifications.read_text().splitlines()[-1]
    out = run(env, "part.sh", "b", TEST_JOB_OUTCOME="success")
    assert "committed and pushed: 2026-12-21-dashboard-v1-m4max-b-mac" in out, out
    for outcome, reason in [("missing-post", "no post row since"),
                            ("held", "post reported a hold or failure"),
                            ("failed-verdict", "post reported a hold or failure"),
                            ("refused-bench", "post refused a push"),
                            ("refused-page", "post refused a push")]:
        run(env, "part.sh", "b", expected=4, TEST_JOB_OUTCOME=outcome)
        assert reason in notifications.read_text().splitlines()[-1], outcome
    print("PASS part post ledger: PASS, missing/stale and unrelated rows, HOLD, FAIL, refused bench/page pushes, absent upstream campaign")

    for script, args, missing in [("stack.sh", (), "WEEKLY_MAC_QUEUE_CMD"),
                                  ("stack.sh", (), "WEEKLY_MAC_WAIT_CMD"),
                                  ("part.sh", ("b",), "WEEKLY_MAC_LOG"),
                                  ("stack.sh", (), "LEG_MARK"),
                                  ("part.sh", ("b",), "LEG_MARK")]:
        incomplete = env.copy()
        del incomplete[missing]
        out = run(incomplete, script, *args, expected=2)
        assert missing in out, out
    for script, args in [("stack.sh", ()), ("part.sh", ("b",))]:
        out = run(env, script, *args, expected=2, LEG_MARK=str(root / "missing-mark.py"))
        assert "LEG_MARK file" in out, out
    out = run(env, "stack.sh", expected=2, WEEKLY_MAC_QUEUE_CMD="'unterminated")
    assert "invalid WEEKLY_MAC_QUEUE_CMD" in out, out
    print("PASS configuration: missing env, missing LEG_MARK file, invalid command string exit 2")

    # Source the probe at every noninteractive Bash startup. It records both
    # the original invocation and the temporary script actually re-executed.
    probe = tools / "probe.sh"
    # the script a bash runs, read from its own argv: macOS's bash 3.2 gives $0 = "bash" while BASH_ENV is read
    # (the interpreter word dropped; the rest is the script path, which may hold spaces, then its arguments)
    write(probe, 'a=$(ps -ww -o args= -p $$); case "$a" in *" "*) printf "%s\\n" "${a#* }" >> "$TEST_ROOT/bash-starts.txt";; esac\n')
    for script, args in [("stack.sh", ()), ("part.sh", ("b",))]:
        source = worktree / "scripts/weekly_mac" / script
        updated = origin / "scripts/weekly_mac" / script
        replacement = "#!/bin/bash\nexit 98\n"
        write(updated, replacement)
        git(origin, env, "add", str(updated))
        git(origin, env, "-c", "user.name=Weekly Mac Selftest", "-c", "user.email=fixture@example.invalid", "commit", "-m", "replace wrapper")
        starts = root / "bash-starts.txt"
        write(starts, "")
        expected = 0 if script == "stack.sh" else 17
        prefix = f"_WEEKLY_MAC_{source.stem.upper()}"
        # An inherited marker must not make the original script eligible for cleanup.
        run(env, script, *args, expected=expected, BASH_ENV=str(probe), TMPDIR="tmp",
            **{f"{prefix}_COPY": str(source), f"{prefix}_DIR": str(source.parent)})
        assert source.read_text() == replacement, "wrapper must fast-forward during execution"
        tmp_root = os.path.realpath(env["TMPDIR"])
        def script_of(line):   # the line without the arguments the selftest passed
            return line[: -len(" " + " ".join(args))] if args and line.endswith(" " + " ".join(args)) else line
        paths = [script_of(p) for p in starts.read_text().splitlines()]
        # BASH_ENV is read by every non-interactive bash, so helpers add lines of their own:
        # look for the wrapper's own start among them, before its copy's
        assert str(source) in paths, paths
        is_copy = lambda p: os.path.realpath(os.path.dirname(os.path.dirname(p))) == tmp_root
        first_copy = next((i for i, p in enumerate(paths) if is_copy(p)), None)
        assert first_copy is not None and paths.index(str(source)) < first_copy, paths
        copies = [Path(path) for path in paths if is_copy(path)]
        assert len(copies) == 1 and copies[0].parent.name.startswith(f"weekly-mac-{source.stem}."), paths
        assert not copies[0].exists(), copies
    print("PASS self-copy: both wrappers ignore inherited markers, re-exec once, survive a real fast-forward, and remove their copies")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="weekly-mac-held-") as tmp:
        main(Path(tmp), holds=True)
    with tempfile.TemporaryDirectory(prefix="weekly-mac-selftest-") as tmp:
        main(Path(tmp))
    print("weekly Mac selftest passed")
