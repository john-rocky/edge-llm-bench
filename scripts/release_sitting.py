"""Plan one Mac sitting for pairs that would otherwise wait for their part of the week."""
import collections
import datetime
import os
import re
import tempfile
from pathlib import Path

from bench_common import atomic_write
import changed
import mac_beside
import prefetch_models
import repeat_moved

TAG = "release"
SESSIONS = 2        # the most counted sessions of a pair that a sitting is asked for: what two leave open is left to its part
Pair = collections.namedtuple("Pair", "part cell old new second")
Plan = collections.namedtuple("Plan", "first second left days")


def history(job, key, now):
    """Count even a refused sitting against the time given to releases. Only admitted pairs give numbers."""
    pairs, days = collections.defaultdict(list), set()
    for camp, s in job.session_docs().items():
        if s.get("device_key") != key:
            continue
        start = (s.get("started") or s.get("ended") or "")[:10]
        if not start or start > f"{now:%F}":
            continue
        anchor = re.search(r"-release(-r\d+)?-anchor-mac$", camp)
        if anchor or os.path.basename(s.get("cells") or "").startswith("release-"):
            if start >= f"{job.week_start(now):%F}":
                days.add(start)
        if "-anchor-" in camp:
            continue
        path = Path(job.ROOT, camp, "beside_pairs.json")
        if job.gone_runs.is_here(job.ROOT, camp):
            info = mac_beside.read_json(path, {})
        else:
            tree = job.gone_runs.tree_of(job.ROOT, camp)
            info = job.gone_runs.json_in(job.ROOT, tree, path.name, {}) if tree else {}
        for p in info.get("pairs", []):
            # The sitting day is spent, but a download or budget deferral
            # occurs before the first launch of the second program.
            if p.get("reason") in ("not-here", "no-time"):
                continue
            if p.get("counts") and not s.get("admitted"):
                continue
            ended = datetime.datetime.fromisoformat(s.get("ended") or s["started"]).astimezone().replace(tzinfo=None)
            pairs[p["slug"], p["tag"]].append((ended, p.get("counts") is True))
    return pairs, days


def coming(job, schedule, pending, now):
    """Lists the shared firings can bring within a day, one part at each turn."""
    at, soon = now, set()
    for tag in pending:
        if at is None or at - now > datetime.timedelta(days=1):
            break
        soon.add(tag)
        at = job.next_firing(job.slot_times(schedule), at)
    return soon


def due(job, schedule, key, dev, now, pending, rows, admitted):
    """The weekly two-program pairs, first by the page's tables, then in list order. left: (pair, since when, why) of those that get no
    sitting any more."""
    history_of, days = history(job, key, now)
    soon = coming(job, schedule, pending, now)
    parts = {p["cells"]: p for p in dev["parts"]}
    lines = repeat_moved.lines_of(job, schedule, dev)
    pinned = {(path, repeat_moved.slot(c)): (c, line) for path, _, c, line in lines if not c.get("base_arm")}
    tables = repeat_moved.page_tables(job)
    moved = {d.new for d in repeat_moved.due(job, schedule, key, dev, now, rows, admitted, wanted=False) if d.old}
    first, second, left, seen = [], [], [], set()
    for path, _, c, line in lines:
        tag = c["opts"].get("beside")
        old = pinned.get((path, repeat_moved.slot(c)))
        if not tag or not old or c["runtime"] not in job.MAC_BESIDE_PROGRAMS:
            continue
        slug = job.mac_capture_name(old[0]).removesuffix(".jsonl")
        if (slug, tag) in seen:
            continue
        seen.add((slug, tag))
        past = sorted(history_of[slug, tag])
        counted = [ended for ended, ok in past if ok]
        if counted and line not in moved:
            continue
        pair = Pair(parts[path], c, old[1], line, bool(counted))
        if len(counted) >= SESSIONS:        # the rows are asked about again this long after a session (repeat_moved.due)
            left.append((pair, counted[SESSIONS - 1] + datetime.timedelta(hours=changed.NEW_NIGHT), "still open after two sessions"))
            continue
        failed = []
        for ended, ok in reversed(past):
            if ok:
                break
            failed.append(ended)
        if len(failed) >= repeat_moved.TRIES:
            left.append((pair, failed[-repeat_moved.TRIES], "twice without a number"))
        elif counted:
            second.append(pair)
        elif parts[path]["tag"] not in soon:
            first.append(pair)

    def order(pair):
        task = pair.cell["task"]
        return tables.index(task) if task in tables else len(tables)
    return Plan(sorted(first, key=order), sorted(second, key=order), left, days)


def missing(job, dev, pair, programs, models):
    """Check the same program and staged or cached files as the runner, without a download. A published program that is not
    here yet is None in `programs` and no reason to wait: the sitting fetches it before its first line (mac_beside.fetch)."""
    c = pair.cell
    program = c["runtime"], c["opts"]["beside"]
    path = pair.part["cells"]
    try:
        if program not in programs:
            try:
                mac_beside.second_program(*program, root=Path(job.ROOT))
                programs[program] = ""
            except mac_beside.Refused as exc:
                word, text = exc.args
                wait = mac_beside.fetch_wait(program[1], Path(job.ROOT)) if word == "not-here" else str(text)
                programs[program] = wait or None
        if programs[program]:
            return programs[program]
        if path not in models:
            models[path] = job.mac_catalog(dev, path)
        with tempfile.TemporaryDirectory() as folder:
            pin = Path(folder, "pin.cells")
            pin.write_text(pair.old + "\n")
            row, = prefetch_models.resolve_rows(pin, "mac", models[path])
        if not prefetch_models.staged_location(row):
            cache = prefetch_models.runner_cache(row, prefetch_models.cache_dir())
            if not row.target or not prefetch_models.without_hub(row, cache, prefetch_models.offline_lists())[0]:
                return f"model file missing for {row.model}"
    except (OSError, KeyError, ValueError) as exc:
        return f"model file for {c['model_id']}: {exc}"
    return ""


def sitting(job, schedule, key, dev, now, pending, rows, admitted):
    """A part for the queue only. Allow five minutes for anchors, as for a rung, and all turns of each pair."""
    switch = dev["release_sitting"]
    plan = due(job, schedule, key, dev, now, pending, rows, admitted)
    if f"{now:%F}" in plan.days or len(plan.days) >= switch["a_week"]:
        return None
    hours = switch["hours"]
    spent, extra, room = 300, 0, hours * 3600
    chosen, programs, models, warned, costs, fetched = [], {}, {}, set(), {}, set()
    for pair in plan.first + plan.second:
        c, part = pair.cell, pair.part
        why = missing(job, dev, pair, programs, models)
        if why:
            if why not in warned:
                job.log(f"{key} release {c['opts']['beside']} waits: {job.one_line(why)}")
                warned.add(why)
            continue
        if part["tag"] not in costs:
            cells = repeat_moved.load_cells(Path(job.ROOT, part["cells"]))
            pinned = [r for r in cells if not (r["anchor"] or r["exclude"] or r.get("base_arm"))]
            text = Path(job.ROOT, part["cells"]).read_text().splitlines()
            anchors = [text[r["line"] - 1] for r in cells if r["anchor"]]
            costs[part["tag"]] = job.part_budget(dev, part) / len(pinned), job.beside_minutes(part) * 60, anchors
        seconds, limit, anchors = costs[part["tag"]]
        turns = mac_beside.turns(c["runtime"], c["task"], c["opts"].get("backend"))
        more = seconds * len(turns)
        program = c["runtime"], c["opts"]["beside"]
        download = mac_beside.FETCH_SECONDS if programs[program] is None and program not in fetched else 0
        after = spent + download + seconds
        available = int(min(room, limit, hours * 3600 - after))
        if extra + more > available or not anchors:
            continue
        chosen.append(pair)
        fetched.add(program)
        room = min(room, limit)
        spent = after
        extra += more
    if not chosen:
        return None
    _, _, anchors = costs[chosen[0].part["tag"]]
    path = Path(job.LOG_DIR, f"release-{now:%F}-{key}.cells")
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path, "w", encoding="utf-8") as out:
        for line in anchors + [line for p in chosen for line in (p.old, p.new)]:
            print(line, file=out)
    beside_seconds = int(min(room, 3600 * hours - spent))
    return dict(tag=TAG, cells=os.path.relpath(path, job.ROOT), expected_hours=hours,
                beside_minutes=beside_seconds // 60, beside_seconds=beside_seconds, first=not chosen[0].second,
                number=(switch.get("numbers") or [None, None])[chosen[0].second])
