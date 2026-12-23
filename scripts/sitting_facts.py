"""Do the records of one Mac or iPhone sitting belong to it, and to each other? What SESSION.json says the sitting was (device,
start, end, the cells it was asked for) beside what its records say. scripts/session_check.py holds a sitting for each finding:
every one of these errors ends as a number, or as an older number that stands again, and no field of a single record shows it.
"""
import collections
import datetime
import json
import re
import statistics

from render_leaderboard import headline_state

# SESSION.json has the local time without a zone: no zone is further than this from UTC
ZONE = datetime.timedelta(hours=14)
# how much longer than the sitting its records may span: a native import is stamped after the sitting's last cell
SLACK = datetime.timedelta(minutes=30)
APPLE = ("mac", "ios", "iphone")
# How many times a number may be its cell's last one on the same build, up or down. Of 992 pairs of neighbouring sittings of one
# cell and build in this repository 13 numbers lie further apart, in 8 of 151 sittings (2026-12-23).
MOVED = 1.25
# A row's number is read from three passes after a launch's first one. A cell is asked for four in all unless its line says runs=N
PASSES, COUNTED = 4, 3
# session_provenance.txt (bench_matrix_mac.sh): the Core AI folder a cell loads and the hash its export gave itself. A record names
# the model id alone.
BUNDLE = re.compile(r"^core-ai bundle (\S+): .*?\bmain\.hash=([0-9a-f]{64})\b", re.M)


def _time(text):
    try:
        t = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def _name(r):
    return f"{r.get('runtime')} {(r.get('model') or {}).get('id')} {r.get('task')}"


def _context(r):
    value = (r.get("metrics") or {}).get("contextTokensConfigured")
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def device_facts(session, recs):
    want = session.get("device_identifier")
    others = collections.Counter(d for r in recs if (d := (r.get("device") or {}).get("modelIdentifier")) and want and d != want)
    out = [f"{n} records say {d}, the sitting ran on {want}" for d, n in sorted(others.items())]
    # the runners in Python write the chip's name; the identifier alone does not tell two Macs with one name apart
    display = session.get("device_display") or ""
    chips = collections.Counter(c for r in recs if (c := (r.get("device") or {}).get("chip")))
    out += [f"{n} records say {c}, the sitting ran on {display}" for c, n in sorted(chips.items())
            if re.search(r"\(M\d", display) and c.removeprefix("Apple ") != re.search(r"\((M\d[^)]*)\)", display)[1]]
    return [("another-device", text) for text in out]


def time_facts(session, recs):
    start, end = _time(session.get("started")), _time(session.get("ended"))
    times = sorted(t for r in recs if (t := _time(r.get("timestamp"))))
    if not (start and end and times):
        return []
    if times[0] < start - ZONE or times[-1] > end + ZONE:
        return [("sitting-time", f"records from {times[0]:%Y-%m-%d %H:%M} to {times[-1]:%Y-%m-%d %H:%M} UTC, the sitting ran from "
                                 f"{session['started']} to {session['ended']} (local time)")]
    if times[-1] - times[0] > end - start + SLACK:
        return [("sitting-time", f"the records span {times[-1] - times[0]}, the sitting took {end - start}")]
    return []


def pass_facts(recs):
    out, cells = [], collections.defaultdict(list)
    for r in recs:
        cells[r.get("runtime"), (r.get("model") or {}).get("id"), r.get("task"), _context(r), r.get("engineVersion")].append(r)
    launches = []
    for rs in cells.values():
        # equal rates alone say nothing: ExecuTorch counts whole milliseconds. Every number and the time besides do
        same = collections.Counter(json.dumps([r.get("timestamp"), r.get("metrics")], sort_keys=True, default=str) for r in rs)
        if (twice := max(same.values())) > 1:
            out.append(("same-pass-twice", f"{_name(rs[0])}: one pass is in the sitting {twice} times under different ids"))
        if not any((r.get("metrics") or {}).get("coldRun") for r in rs):
            out.append(("no-first-pass", f"{_name(rs[0])}: no record is marked as the first pass of a launch, so one that is "
                                         "none may count"))
        current = None
        for r in sorted((r for r in rs if _time(r.get("timestamp"))), key=lambda r: _time(r["timestamp"])):
            t = _time(r["timestamp"])
            if current is None or (r.get("metrics") or {}).get("coldRun"):
                launches.append(current := [t, t, id(rs), _name(r), []])
            current[1] = t
            current[4].append(None if (r.get("metrics") or {}).get("coldRun") else (r.get("metrics") or {}).get("decodeTokensPerSecond"))
        speeds = [statistics.median(v) for x in launches if x[2] == id(rs) and (v := [v for v in x[4] if isinstance(v, (int, float)) and v > 0])]
        if speeds and max(speeds) > MOVED * min(speeds):
            out.append(("launches-apart", f"{_name(rs[0])}: its launches gave {' and '.join(f'{v:.1f}' for v in speeds)} tokens a second; "
                                          "is one of them a failed try?"))
    launches.sort(key=lambda x: x[:2])
    for one, other in zip(launches, launches[1:]):
        if other[0] < one[1] and one[2] != other[2]:
            out.append(("launches-overlap", f"{other[3]} started while {one[3]} was running"))
    return out


def count_facts(recs, asked):
    """asked: {(runtime, model id, task): how many passes the cells file asks for}. With too few, the row keeps an older sitting's
    number, or shows this one in no order."""
    out, later = [], collections.Counter()
    for r in recs:
        later[r.get("runtime"), (r.get("model") or {}).get("id"), r.get("task")] += (r.get("metrics") or {}).get("coldRun") is False
    for key, passes in asked.items():
        if passes >= PASSES and key in later and later[key] < COUNTED:
            out.append(("too-few-passes", f"{' '.join(map(str, key))}: {later[key]} passes after a launch's first one, a number needs {COUNTED}"))
    return out


def context_facts(recs, asked):
    """asked: {(runtime, model id, task): the contexts the cells file asks for}. A record of another context goes to no row of
    the page, and the row's older number stands again."""
    out = []
    for (runtime, model, task), contexts in asked.items():
        got = collections.Counter(_context(r) for r in recs if (r.get("runtime"), (r.get("model") or {}).get("id"), r.get("task"))
                                  == (runtime, model, task) and _context(r) is not None)
        if off := {c: n for c, n in got.items() if c not in contexts}:
            out.append(("context-off", f"{runtime} {model} {task}: asked for {' or '.join(map(str, sorted(contexts)))} tokens of "
                                       f"context, ran with {', '.join(f'{c} x{n}' for c, n in sorted(off.items()))}"))
    return out


def moved(plat, task, mine, before):
    """[(what, now, before)] of the numbers of one cell further than MOVED from those of its last sitting on the same build;
    both are arm_row results. A run on another processor than its row's, a prompt answered from a cache, a compiled copy of an
    older model: no field of a record shows them, and each is a number that the same engine and file did not give before. Up
    counts as down does. The some 20 tokens of the short chat give no steady prompt speed."""
    if headline_state(plat, task, mine) != headline_state(plat, task, before):
        return []
    reply = "warm" if mine["warm"] and before["warm"] else "cold_median"
    what = [("reply speed", reply)] + ([] if task == "short-chat" else [("prompt speed", "prefill"), ("time to the first token", "ttft")])
    return [(word, mine[key], before[key]) for word, key in what if mine[key] and before[key]
            and max(mine[key] / before[key], before[key] / mine[key]) > MOVED]


def bundles(text):
    """{Core AI model id: the hashes of the exports that a sitting's session_provenance.txt names for it}."""
    out = collections.defaultdict(set)
    for model, digest in BUNDLE.findall(text or ""):
        out[model].add(digest)
    return dict(out)


def bundle_facts(mine, earlier):
    """[("another-bundle", what)]. mine: bundles() of a sitting; earlier: [(name, bundles())] of the sittings before it, newest first.
    A folder that holds another export under the same id is another model under the old one's name."""
    out = []
    for model, digests in sorted(mine.items()):
        name, last = next(((name, theirs[model]) for name, theirs in earlier if model in theirs), ("", digests))
        if len(digests) > 1:
            out.append(("another-bundle", f"{model}: this sitting loaded {len(digests)} exports, {', '.join(sorted(d[:12] for d in digests))}"))
        elif not digests <= last:
            out.append(("another-bundle", f"{model}: this sitting loaded the export {min(digests)[:12]}, {name} had {', '.join(sorted(d[:12] for d in last))}"))
    return out


def facts(session, recs, cells=()):
    """[(rule, what is wrong)] of a Mac or iPhone sitting; recs: its records, cells: render_dashboard.load_cells of its file."""
    session = session or {}
    if (session.get("platform") or "") not in APPLE or not recs:
        return []
    contexts, passes = collections.defaultdict(set), {}
    for c in cells:
        key = c.get("base_arm") or c["arm"], c["model_id"], c["task"]
        if c["context_tokens"]:
            contexts[key].add(int(c["context_tokens"]))
        passes[key] = min(int(c["opts"].get("runs") or PASSES), passes.get(key, PASSES))
    return (device_facts(session, recs) + time_facts(session, recs) + pass_facts(recs) + count_facts(recs, passes)
            + context_facts(recs, contexts))
