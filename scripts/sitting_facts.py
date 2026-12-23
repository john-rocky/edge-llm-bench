"""Do the records of one Mac or iPhone sitting belong to it, and to each other? What SESSION.json says the sitting was (device,
start, end, the cells it was asked for) beside what its records say. scripts/session_check.py holds a sitting for each finding:
every one of these errors ends as a number, or as an older number that stands again, and no field of a single record shows it.
"""
import collections
import datetime
import json
import re

from render_leaderboard import headline_state

# SESSION.json has the local time without a zone: no zone is further than this from UTC
ZONE = datetime.timedelta(hours=14)
# how much longer than the sitting its records may span: a native import is stamped after the sitting's last cell
SLACK = datetime.timedelta(minutes=30)
APPLE = ("mac", "ios", "iphone")
# How many times a number may be its cell's last one on the same build, up or down. Of 992 pairs of neighbouring sittings of one
# cell and build in this repository 13 numbers lie further apart, in 8 of 151 sittings (2026-12-23).
MOVED = 1.25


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
                launches.append(current := [t, t, id(rs), _name(r)])
            current[1] = t
    launches.sort(key=lambda x: x[:2])
    for one, other in zip(launches, launches[1:]):
        if other[0] < one[1] and one[2] != other[2]:
            out.append(("launches-overlap", f"{other[3]} started while {one[3]} was running"))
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


def facts(session, recs, cells=()):
    """[(rule, what is wrong)] of a Mac or iPhone sitting; recs: its records, cells: render_dashboard.load_cells of its file."""
    session = session or {}
    if (session.get("platform") or "") not in APPLE or not recs:
        return []
    asked = collections.defaultdict(set)
    for c in cells:
        if c["context_tokens"]:
            asked[c.get("base_arm") or c["arm"], c["model_id"], c["task"]].add(int(c["context_tokens"]))
    return device_facts(session, recs) + time_facts(session, recs) + pass_facts(recs) + context_facts(recs, asked)
