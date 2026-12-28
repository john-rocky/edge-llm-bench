"""Do the records of one Mac or iPhone sitting belong to it, and to each other? What SESSION.json says the sitting was (device,
start, end, the cells it was asked for) beside what its records say. scripts/session_check.py holds a sitting for each finding:
every one of these errors ends as a number, or as an older number that stands again, and no field of a single record shows it.
Those in MARKS it only says: there a number is missing or less sure, and none is wrong.
"""
import collections
import datetime
import json
import re
import statistics

from render_leaderboard import arm_row, headline_state, program_rows, text_fail_flags

# SESSION.json has the local time without a zone: no zone is further than this from UTC
ZONE = datetime.timedelta(hours=14)
# how much longer than the sitting its records may span: a native import is stamped after the sitting's last cell
SLACK = datetime.timedelta(minutes=30)
APPLE = ("mac", "ios", "iphone")
MARKS = frozenset({"too-few-passes", "no-first-pass", "sitting-span"})
# Limit the ratio between neighbouring sittings of the same cell and build in either direction.
MOVED = 1.25
# Use changed.place_limit on Android phones. Clamp the threshold between MOVED's percentage and PHONE_MOVED.
PHONE_MOVED = 50.0


def phone_moved(limit):
    """The swing in percent that a phone's number must pass to be marked, from what its place does by itself."""
    return min(max(limit, (MOVED - 1) * 100), PHONE_MOVED)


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
        # one cell over that long is one number made of two tries; another cell at another hour is a number of its own
        cells = collections.defaultdict(list)
        for r in recs:
            if t := _time(r.get("timestamp")):
                cells[_name(r), _context(r), r.get("engineVersion")].append(t)
        for (name, *_), ts in cells.items():
            if max(ts) - min(ts) > end - start + SLACK:
                return [("sitting-time", f"{name}: its records span {max(ts) - min(ts)}, the sitting took {end - start}")]
        return [("sitting-span", f"the records span {times[-1] - times[0]}, the sitting took {end - start}")]
    return []


def pass_facts(recs, *, on_apart=None):
    """With on_apart, send it the detail and the cell's records instead of returning launches-apart."""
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
            # of three passes the middle one is never the first; of two it is half of the number, of one all of it
            out.append(("no-first-pass" if len(rs) >= COUNTED else "first-pass-counts",
                        f"{_name(rs[0])}: no record is marked as the first pass of a launch, so one that is none may count"))
        current = None
        for r in sorted((r for r in rs if _time(r.get("timestamp"))), key=lambda r: _time(r["timestamp"])):
            t = _time(r["timestamp"])
            if current is None or (r.get("metrics") or {}).get("coldRun"):
                launches.append(current := [t, t, id(rs), _name(r), []])
            current[1] = t
            current[4].append(None if (r.get("metrics") or {}).get("coldRun") else (r.get("metrics") or {}).get("decodeTokensPerSecond"))
        speeds = [statistics.median(v) for x in launches if x[2] == id(rs) and (v := [v for v in x[4] if isinstance(v, (int, float)) and v > 0])]
        if speeds and max(speeds) > MOVED * min(speeds):
            detail = (f"{_name(rs[0])}: its launches gave {' and '.join(f'{v:.1f}' for v in speeds)} tokens a second; "
                      "is one of them a failed try?")
            if on_apart is None:
                out.append(("launches-apart", detail))
            else:
                on_apart(detail, rs)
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


def context_facts(recs, asked, free=()):
    """asked: {(runtime, model id, task): the contexts the cells file asks for}. A record of another context goes to no row of
    the page, and the row's older number stands again. free: the keys that also have a line which asks for none, as a list's anchor does
    beside the line that asks for 2,048 tokens: there every context that is asked for has to have its records, and the others are that line's."""
    out = []
    for (runtime, model, task), contexts in asked.items():
        got = collections.Counter(_context(r) for r in recs if (r.get("runtime"), (r.get("model") or {}).get("id"), r.get("task"))
                                  == (runtime, model, task) and _context(r) is not None)
        if (runtime, model, task) in free and contexts <= set(got):
            continue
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


def by_heat(what, now, before, mine, earlier):
    """Whether the earlier number of moved() is the low one because its phone was hot. mine, earlier: the summary's rows of the
    cell in the two sittings; each pass has the heat it began and ended at. The other way round it is the new number that is
    wrong, and a phone that is slower although it is cool has another reason. One pass of the hot sitting, before the heat, came
    near the new number: where none did, something else made it, as a prompt answered from a cache. A pass whose reply failed the
    text check is in no number and is not asked. What is not known explains nothing."""
    mine, earlier = ([r for r in rows if not text_fail_flags(r)] for rows in (mine, earlier))
    first = what == "time to the first token"
    column = {"reply speed": "decode_tps", "prompt speed": "prefill_tps"}.get(what, "ttft_ms")
    heat = [{r.get(end) or "" for r in rows for end in ("thermal_initial", "thermal_final")} for rows in (mine, earlier)]
    passes = [v for r in earlier if (v := float(r.get(column) or 0)) > 0]
    near = any(v <= now * MOVED if first else v * MOVED >= now for v in passes)
    return (now < before if first else now > before) and heat[0] == {"nominal"} and bool(heat[1] - {"nominal", ""}) and near


SPEED = {"reply speed": "decode_tps", "prompt speed": "prefill_tps", "time to the first token": "ttft_ms"}


def moved_alike(plat, task, mine, before):
    """[(what, now, before, what else changed)]: moved() for the summary rows of the two sittings. What the bench itself changed between them is held
    against no number (same_way). An update of the device's system is, with the update beside it: a run on another processor or a prompt from a cache
    looks the same after one, and an update does not explain it."""
    import same_way
    from regression_watch import point_of
    mine, before = program_rows(mine), program_rows(before)
    found = moved(plat, task, arm_row(mine), arm_row(before))
    old, new = (point_of(before), point_of(mine)) if found else (None, None)

    out = []
    for what, now, then in found:
        note = same_way.step_note(old, new, SPEED[what]) or {}
        system = note["said"] if note.get("kind") in same_way.WAITS else ""
        if not [why for why in same_way.changes(old, new, SPEED[what]) if why != system]:
            out.append((what, now, then, same_way.system_words(old, new) if same_way.same_system(old, new) == "no" else ""))
    return out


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


def facts(session, recs, cells=(), *, on_apart=None):
    """[(rule, what is wrong)] of a Mac or iPhone sitting; recs: its records, cells: render_dashboard.load_cells of its file."""
    session = session or {}
    if (session.get("platform") or "") not in APPLE or not recs:
        return []
    contexts, free, passes = collections.defaultdict(set), set(), {}
    for c in cells:
        key = c.get("base_arm") or c["arm"], c["model_id"], c["task"]
        # the context of the list, not c["context_tokens"]: the tables can keep a row at its older one for a while (context-was=)
        context = str(c["opts"].get("context-tokens") or c["context_tokens"])
        if context.isdigit():
            contexts[key].add(int(context))
        else:
            free.add(key)
        passes[key] = min(int(c["opts"].get("runs") or PASSES), passes.get(key, PASSES))
    return (device_facts(session, recs) + time_facts(session, recs) + pass_facts(recs, on_apart=on_apart)
            + count_facts(recs, passes) + context_facts(recs, contexts, free))
