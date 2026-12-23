#!/usr/bin/env python3
"""Exercise the weekly Mac wrappers with a local Git origin and fake host tools."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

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
        elif prop in ('.cells', '.expected_hours'):
            print(part.get(prop[1:], 'null'))
        else:
            raise AssertionError(query)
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
else:
    a = sys.argv[1:]
    with open(path, "a") as fh:
        print(json.dumps({{"rec": "add", "id": a[a.index("--lane") + 1] + "-20261221-020000-1", "label": a[a.index("--label") + 1],
                          "cmd": a[a.index("--") + 1:]}}), file=fh)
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
    finally:
        os.environ.pop("BENCH_QUIET_TOOLS")
        if tools_before is not None:
            os.environ["BENCH_QUIET_TOOLS"] = tools_before
    queue.write_text(before)
    print("PASS both programs on one queue, in both orders: every open part once")


def main(root):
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
case "$*" in
  '+%F') echo 2026-12-21 ;;
  '-j -f %F 2026-12-21 +%u') echo 1 ;;
  '-j -v-0d -f %F 2026-12-21 +%F') echo 2026-12-21 ;;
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
    schedule = {"anchors": "matrices/anchors.cells", "devices": {"m4max": {
        "env": {"BENCH_EXTRA_CATALOG": "models/extra-catalog.json"}, "parts": [
        {"tag": "a", "expected_hours": 2, "cells": part_a, "rungs": [rung1, rung2, rung3],
         "extra_catalog": "models/updates-pairs-catalog.json"},
        {"tag": "b", "expected_hours": 0.333333, "cells": part_b},
        {"tag": "c", "expected_hours": 1, "cells": part_c},
    ]}}}
    month = "matrices/month.cells"
    schedule["devices"]["m4max"]["monthly"] = [{"tag": "m1", "expected_hours": 0.6, "cells": month}, {"tag": "m2", "expected_hours": 0.7, "cells": month}]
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
    write(origin / "results/summary/fixture.txt", "summary\n")
    write(origin / "results/raw/2026-12-21-dashboard-v1-m4max-a-r3-mac/SESSION.json",
          json.dumps({"ended": "2026-12-21T08:00:00", "cells": rung3, "admitted": True}))
    write(origin / "scripts/dashboard_job.py", '''import json, os, subprocess, sys
from pathlib import Path
if '--dry-run' in sys.argv:
    assert sys.argv[1:] == ['m4max', '--dry-run', '--no-retake']
    print('pending: ' + os.environ.get('TEST_PENDING', 'a, b, c'))
else:
    with open(os.path.join(os.environ['TEST_ROOT'], 'jobs.jsonl'), 'a') as f:
        print(json.dumps({'args': sys.argv[1:], 'branch': os.environ['DASHBOARD_POST_FF_BRANCHES'],
                          'mark': os.environ['LEG_MARK'],
                          **({'left': Path(os.environ['BENCH_CELLS_LEFT_OUT']).read_text()}
                             if os.environ.get('BENCH_CELLS_LEFT_OUT') else {})}), file=f)
    outcome = os.environ.get('TEST_JOB_OUTCOME', 'failed')
    if outcome == 'failed':
        sys.exit(17)
    campaign = '2026-12-21-dashboard-v1-m4max-b-mac'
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
        result.write_text('{"admitted": true}')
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
    for name in ("stack.sh", "part.sh", "inputs_check.sh"):
        write(origin / "scripts/weekly_mac" / name, (SCRIPTS / name).read_text())
    git(origin, env, "init", "-b", "main")
    git(origin, env, "add", ".")
    git(origin, env, "-c", "user.name=Weekly Mac Selftest", "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture")
    git(root, env, "clone", str(origin), str(worktree))
    git(worktree, env, "checkout", "-b", "weekly-test")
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
    assert adds[0][adds[0].index("--note") + 1] == "stack.sh: rung of part a, 2 of 4 lines of expected_hours 2, + anchor, x 1.25"
    assert adds[1][adds[1].index("--note") + 1] == "stack.sh: expected_hours 0.333333 x 1.25"
    print("PASS stack fake queue: quoted command argv and delayed job environment including absolute TMPDIR and force")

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
    assert json.loads(prefetches.read_text().splitlines()[-1]) == [
        part_b, "--platform", "mac", "--anchors", "matrices/anchors.cells"]
    print("PASS part prefetch: table in log, dry flag, disk guard precedes prefetch, errors stop job")

    run(env, "part.sh", "b", expected=17, WEEKLY_MAC_DRY="0")
    jobs = [json.loads(line) for line in (root / "jobs.jsonl").read_text().splitlines()]
    assert jobs == [{"args": ["m4max", "--once", "--part", "b"], "branch": "weekly-test", "mark": env["LEG_MARK"]}], jobs
    print("PASS part fake job: job args, branch export, exit status")

    # a download limit: the rows the prefetch leaves out reach the job by a file, and the morning check by one line each
    big = "\torg/big big.gguf (8.1 GB)\n"
    left, left_log = f"llama.cpp org/big short-chat{big}llama.cpp org/big long-chat{big}mlx-lm org/two short-chat\torg/two (2 files, 9.0 GB)\n", root / "left-out.log"
    run(env, "part.sh", "b", expected=17, BENCH_PREFETCH_MAX_FETCH="5000000000")
    assert "--left-out" in json.loads(prefetches.read_text().splitlines()[-1]) and not left_log.exists()
    run(env, "part.sh", "b", expected=17, BENCH_PREFETCH_MAX_FETCH="5000000000", TEST_LEFT_OUT=left)
    jobs = [json.loads(line) for line in (root / "jobs.jsonl").read_text().splitlines()]
    assert "left" not in jobs[-2] and jobs[-1]["left"] == left, jobs
    quoted = str(worktree).replace(" ", "\\ ")
    want = (f"2026-12-21 09:00:00 b left out for want of their model files: org/big big.gguf (8.1 GB), org/two (2 files, 9.0 GB); rows: 3; "
            f"to fetch them: cd {quoted} && BENCH_EXTRA_CATALOG=models/extra-catalog.json BENCH_PREFETCH_MAX_FETCH= ")
    assert left_log.read_text().startswith(want) and left_log.read_text().endswith(f" scripts/prefetch_models.py {part_b} --platform mac --anchors matrices/anchors.cells\n"), left_log.read_text()
    run(env, "part.sh", "b", expected=3, BENCH_PREFETCH_MAX_FETCH="5000000000", TEST_LEFT_OUT=left, TEST_PREFETCH_STATUS="3")
    assert len(left_log.read_text().splitlines()) == 2 and len((root / "jobs.jsonl").read_text().splitlines()) == len(jobs)
    run(env, "part.sh", "b", WEEKLY_MAC_DRY="1", BENCH_PREFETCH_MAX_FETCH="5000000000")
    assert "--left-out" not in json.loads(prefetches.read_text().splitlines()[-1])
    print("PASS part download limit: the left-out rows reach the job and left-out.log, also when the prefetch stops the part")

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
    with tempfile.TemporaryDirectory(prefix="weekly-mac-selftest-") as tmp:
        main(Path(tmp))
    print("weekly Mac selftest passed")
