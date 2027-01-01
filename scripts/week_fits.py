#!/usr/bin/env python3
"""Check a recurring dashboard schedule and its optional temporary lists. Paths are checkout-relative.

--start asks only what the job itself refuses when it starts: one such line costs every device its night, so CI is red for it.
"""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import datetime
import json
from pathlib import Path
import sys
from types import GeneratorType

import dashboard_job as job

DATA = Path(__file__).parent / "testdata"
LENGTHS = DATA / "phone-week.json"
ROOM = DATA / "nights/room.json"
NATIVE = DATA / "native-row-seconds.json"
PROTOCOL = "matrices/dashboard-protocol1024-v1-android.cells"


def attempt(problems, check, *args):
    """Keep earlier findings and go on to the next independent question."""
    try:
        result = check(*args)
        if isinstance(result, GeneratorType):
            problems.extend(result)
        return result
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, OverflowError) as exc:
        problems.append(f"{getattr(check, '__name__', 'schedule')}: {exc}")


def startup(schedule, problems):
    # As in main, with no private device IDs or probes of this machine.
    attempt(problems, job.device_ids.merge, schedule["devices"], {})
    attempt(problems, job.register_devices, schedule)
    attempt(problems, job.check_parts, schedule)
    schedule, gone = attempt(problems, job.without_gone, schedule) or (schedule, {})
    problems.extend(f"{k}: {job.gone_words(files)}" for k, files in gone.items())
    for check in (job.check_extra_catalogs, job.check_release_by, job.check_slots):
        attempt(problems, check, schedule)
    before = len(problems)
    attempt(problems, job.check_for_now, schedule)
    if len(problems) != before:
        schedule.pop("for_now", None)  # cannot construct the temporary plan
    job.SEND_LIMIT = attempt(problems, job.check_send_limit, schedule.get("pc_send_limit"))
    job.NO_SEND = attempt(problems, job.check_no_send, schedule.get("no_send_window"))
    return schedule


def coverage(schedule, key, dev):
    split = [dict(e, tag=job.run_tag(e["cells"], {})) for e in dev.get("split") or []]
    for field, entries in (("parts", job.device_parts(dev)), ("split", split)):
        if not entries:
            continue
        # parts_problem identifies a device by display. Isolate even two unnamed devices.
        own = dict(schedule, devices={key: dev})
        problem = job.parts_problem(own, dev if field == "parts" else dict(dev, parts=split, monthly=[]))
        if problem:
            yield f"{key} {field}: {problem}"
        if len({e["cells"] for e in entries}) != len(entries):
            yield f"{key} {field}: same file twice"
        if dev["platform"] in job.HOST_RUNNERS or not schedule.get("cells"):
            continue
        token = job.PLATFORM_TOKEN[dev["platform"]]
        prefix = f"{Path(schedule['cells']).stem}-{token}-"
        files = [Path(e["cells"]).stem for e in entries]
        if prefix + "t" in files and (files[0] != prefix + "t" or entries[0]["tag"] != "t"):
            yield f"{key} {field}: run the {token} t list first"


def firings(schedule, key, dev):
    platform = dev["platform"]
    host = platform in job.HOST_RUNNERS
    if dev.get("release_by") and not (host or platform in job.FIRING_PLATFORMS and dev.get("hold")):
        yield f"{key}: release_by needs a phone hold or a dedicated host"
    if dev.get("auto") is False:
        return
    times = job.slot_times(schedule, key if host or platform in job.FIRING_PLATFORMS else None)
    if not times:
        yield f"{key}: no firing"
    if host:
        if len({t.split()[0] for t in times}) != len(times):
            yield f"{key}: two firings on the same weekday"
        for hours in dev.get("clear_hours", []):
            day = hours.get("weekday")
            if day and not any(t.startswith(day + " ") and hours["from"] <= t[4:] < hours["until"] for t in times):
                yield f"{key}: no firing in {day} clear_hours"
        if times and job.RELEASE_BY_RE.fullmatch(str(dev.get("release_by"))):
            room = sum((job._minutes(dev["release_by"]) - job._minutes(t[4:])) % 1440 for t in times)
            if sum(e.get("expected_hours", 0) for e in dev.get("parts", [])) * 60 > room:
                yield f"{key}: weekday firings too short for the parts"


def android_rows(key, cells):
    return [r for r in cells if r["platform"] == "android" and not r["exclude"] and key not in r["exclude_on"]]


def model(row):
    file = row["opts"].get("file", "")
    return job.side_by_side._names().model_name(file.split("/")[0] if "/" in file else row["model_id"], file)


def protocol(key, dev):
    extras = dev.get("extra_cells", [])
    native = [e for e in extras if e.get("tag", "").startswith("native-")]
    weekly = [e for e in extras if e.get("every_week")]
    if native != extras[:len(native)] or weekly != extras[:len(weekly)]:
        yield f"{key}: protocol lists must come first"
    have = set()
    for e in extras:
        if e not in native and not e.get("tag", "").startswith("tracked"):
            continue
        for r in android_rows(key, job.load_cells(Path(job.ROOT, e["cells"]))):
            if r["anchor"] or "beside" in r["opts"]:
                continue
            if e in native and r["task"] != "native-benchmark-1024x256":
                yield f"{key} {e['tag']}: wrong protocol task {r['task']}"
            have.add((r["arm"], model(r), r["task"]))
    if native or any(Path(e["cells"]).name.startswith("dashboard-text-v1-android-") for e in dev.get("split", [])):
        for r in android_rows(key, job.load_cells(Path(job.ROOT, PROTOCOL))):
            if not r["anchor"] and "beside" not in r["opts"] and (r["arm"], model(r), r["task"]) not in have:
                yield f"{key}: missing protocol row {r['arm']} {model(r)} {r['task']}"


def missing_engines(rows):
    """A session anchor can supply the other short-chat measurement."""
    groups = defaultdict(list)
    for r in rows:
        _, processor, _ = job.side_by_side._names().runtime_of("android", r.get("base_arm", r["arm"]))
        groups[model(r), r["task"], processor].append(r)
    for (name, task, backend), group in groups.items():
        sides = {(r["runtime"], r["opts"].get("engine-build")) for r in group}
        if len(sides) > 1 or all(r["anchor"] for r in group):
            continue
        # A plain LiteRT GPU measurement can run alone. A build comparison cannot.
        if backend == "GPU" and all(r["runtime"] == "litert-lm" and "beside" not in r["opts"] for r in group):
            continue
        yield f"{name} {task} {backend} needs both engines or two distinct builds"


def partners(tag, rows, temporary):
    def counts(suffix):
        return Counter((arm[:-4], name, task) for arm, name, _, task in rows if arm.endswith(suffix))
    gpu = counts("-gpu")
    for pair, n in counts("-npu").items():
        if (tag.startswith("npu1k-") and gpu[pair] != n) or (temporary and gpu[pair]):
            yield f"{' '.join(pair)}: {n} NPU vs {gpu[pair]} GPU partners" + (" in temporary list" if temporary else "")


def lists(key, dev, change):
    """Read unfiltered entries, including waiting lists and halves moved out of the set."""
    before = job.week_before(dev, change)
    for plan in (dev, before) if "week" in change else (dev,):
        tags = [job.run_tag(e["cells"], {}) for e in plan.get("split", [])]
        tags.extend(job.run_tag(e["cells"], {e["cells"]: e}) for e in plan.get("extra_cells", []))
        for tag, count in Counter(tags).items():
            if count > 1:
                yield f"{key}: duplicate tag {tag} in split or extra_cells"
    old = job.tagged_lists(before)
    own = {e["tag"]: e for e in change.get("first", []) if isinstance(e, dict)}
    rows, monthly = {}, {e["tag"]: e for e in dev.get("monthly", [])}
    for plan in (job.tagged_lists(dev), old, own, monthly):
        for tag, entry in plan.items():
            path = entry["cells"]
            if path in rows:
                continue
            where = f"{key} {tag} ({path})"
            try:
                cells = job.load_cells(Path(job.ROOT, path))
                here = android_rows(key, cells)
            except (OSError, ValueError) as exc:
                yield f"{where}: {exc}"
                continue
            rows[path] = [(r["arm"], r["opts"].get("file", r["model_id"]), r["opts"].get("engine-build", ""), r["task"])
                          for r in here if not r["anchor"] and "beside" not in r["opts"]]
            if not any(not r["anchor"] for r in here):
                yield f"{where}: no payload row runs on this phone"
            if not here or not here[0]["anchor"] or not cells[0]["anchor"]:
                yield f"{where}: first row is not an anchor"
            yield from (f"{where}: {p}" for p in partners(tag, rows[path], plan is own))
            if plan is own:
                yield from (f"{where}: {p}" for p in missing_engines(here))
            retry = (entry.get("env") or {}).get("GATE_RETRY")
            if retry not in (None, "0") and job.side_by_side.in_turns(Path(job.ROOT, path), key):
                yield f"{where}: GATE_RETRY must be off for comparisons"

    for tag in job.for_now_rests(change):
        if tag in change.get("rests", {}):
            continue
        replacements = [e for e in own.values() if tag in e.get("instead_of", []) and not job.for_now_waits(e)]
        kept = set().union(*(rows.get(e["cells"], set()) for e in replacements))
        names = ", ".join(e["tag"] for e in replacements)
        for row in sorted(set(rows.get(old[tag]["cells"], [])) - kept):
            yield f"{key} {tag}: resting list loses {' '.join(filter(None, row))} in {names}"


def native_seconds(key, path, known):
    """Hours in the schedule cover the pin alone, including rests and both llama-bench launches."""
    runner = job.phone_campaign()
    rows = android_rows(key, job.load_cells(Path(job.ROOT, path)))
    total, before = 0, runner.own_rest(rows[0])
    payload = [r for r in rows if not r["anchor"] and "beside" not in r["opts"]]
    for _, _, _, r in runner.payload_schedule(payload):
        name = f"{runner.arm_of(r)} {r['opts'].get('file')}"
        if name not in known:
            return None
        total += known[name]["seconds"] + runner.rest_before(r, before)[0]
        if r["runtime"] == "llama.cpp":
            total += runner.launch_cooldown(r)
        before = runner.own_rest(r)
    return total


def process_limit(key, dev, part, plan, seconds):
    limit = job.list_limit(dev, part, plan)
    need = job.LIMIT_SHARE * seconds
    if limit < need:
        yield f"{key} {part.tag} ({part.cells}): time limit {limit / 3600:g} h needs at least {need / 3600:.2f} h"


def limits(schedule, key, dev, stages, known, unknown):
    # At the start of the week every split is pending and shares the same device timeout.
    plan = job.payload_plan(schedule, dev, argparse.Namespace(cells=None), {"window_halves": True})
    entries = {e["cells"]: e for e in job.dashboard_plan.plan_entries(dev)}
    for part in plan:
        path, tag = part.cells, part.tag
        entry = entries.get(path, dev)
        seconds = (stages.get("matrix|" + path) or [0])[0]
        stated = 3600 * float(entry.get("expected_hours", 0))
        # Logs can include retries and extra passes. The native row calculation does not.
        minimum = seconds / 2
        if known and tag.startswith("native-"):
            native = native_seconds(key, path, known)
            if native is None:
                unknown.add(key)
            minimum = max(minimum, 0.98 * (native or 0))
        if "expected_hours" in entry and stated < minimum:
            yield f"{key} {tag}: expected_hours {stated / 3600:g} below {minimum / 3600:.2f} h"
        yield from process_limit(key, dev, part, plan, seconds or stated)


def android_week(schedule, key, lengths, room, unknown):
    """Only the pins must fit. Extra releases take turns in the time left."""
    history = {"launches": {}, "leads": {}, "by_day": room.get("by_day", []), **lengths}
    week = job.hold_eta.PhoneWeek(schedule, key, history, root=job.ROOT)
    tasks = {job.hold_eta._kind(label.split("|")[0])[0] for label in history["launches"]}
    known, needs = [], []
    for run in week.runs:
        pinned = [r for r in run.rows or () if not r.beside]
        if run.expected or history["stages"].get(run.key) or any(
                job.hold_eta._kind(r.label)[0] in tasks for r in pinned if not r.anchor):
            known.append(run.tag)
            needs.append(week.need(run.with_rows(pinned)))
        else:
            unknown.add(key)
    # turns assigns even a lone impossible run a day. Ask fill directly for leftovers.
    late = [known[i] for i in week._week(week._runs(needs))[2]]
    if late or (len(known) == len(week.runs) and week.nights(needs) > 7):
        yield f"{key}: cannot fit in seven nights and daytime hours: {', '.join(late) or 'later rotation'}"


def iphone_week(schedule, key, dev, stages, unknown):
    times = job.slot_times(schedule, key)
    starts = [datetime.datetime.strptime(t, "%H:%M") for t in times]
    starts = [t for t in starts if not job.outside_window(dev, t)]
    if times and not starts:
        yield f"{key}: all firings outside auto_window"
    slots = (t + datetime.timedelta(days=day) for day in range(7) for t in starts)
    idle = datetime.timedelta(hours=float(dev.get("auto_idle_hours", 0)))
    ready = datetime.datetime.min
    anchor = (stages.get("matrix|" + schedule.get("anchors", "")) or [0])[0]
    for p in job.device_parts(dev):
        hours = p.get("expected_hours", dev.get("expected_hours", 0))
        took = (stages.get("matrix|" + p["cells"]) or [0])[0]
        if not took:
            unknown.add(key)
        elif hours * 3600 < took - 180:
            yield f"{key} {p['tag']}: expected_hours {hours} below recorded {took / 3600:.2f} h"
        part = job.Part(p["cells"], 0, p["tag"], job.WHOLE)
        yield from process_limit(key, dev, part, [part], took or hours * 3600)
        duration = datetime.timedelta(seconds=max(hours * 3600, took) + anchor)

        def fits(start):
            deadline = job.release_deadline(dev, start)
            return not deadline or start + duration + datetime.timedelta(seconds=job.hold_eta.GATE_RESERVE_S) <= deadline

        if starts and not any(map(fits, starts)):
            yield f"{key} {p['tag']}: cannot finish by release_by {dev['release_by']}"
        elif starts and p.get("every") != "month":
            # One part per firing, in order. Take the earliest usable slot to leave the most room for the rest.
            start = next((t for t in slots if t >= ready and fits(t)), None)
            if start is None:
                yield f"{key}: more weekly parts than usable firings"
            else:
                ready = start + duration + idle


def staging(schedule, key, plans, room, sizes):
    def footprint(entry):
        if "min_free_gb" in entry:
            return entry["min_free_gb"]
        rows = android_rows(key, job.load_cells(Path(job.ROOT, entry["cells"])))
        files = {(r["model_id"] + "/" + r["opts"].get("file", "")).replace("/", "_") for r in rows}
        return sum(sizes.get(f, 0) for f in files) / 1e9

    size = max((footprint(e) for d in plans for e in job.tagged_lists(d).values()), default=0)
    dev = plans[0]
    if "free_gb" in room and (job.free_floor_gb(dev) or 0) + size > room["free_gb"]:
        yield f"{key}: free_floor_gib {dev.get('free_floor_gib', 0)} leaves no room for {size:g} GB"
    win = schedule.get("evening_send")
    if win:
        start = datetime.datetime.strptime(win["from"], "%H:%M")
        end = job.evening_window(win, start)
        seconds = (min(end, job.no_send_start(start) or end) - start).total_seconds() if end else 0
        if not seconds or job.no_send_until(start) or seconds * job.send_pace(key) < size * 1e9:
            yield f"{key}: evening_send cannot stage {size:g} GB with no_send_window and pc_send_limit"


def week_problems(schedule, look=None):
    """One finding per problem. A gap in timing history is informational only. look: which questions (all of them, or refused)."""
    if not isinstance(schedule, dict) or not isinstance(schedule.get("devices"), dict):
        return ["schedule needs a devices object"]
    state = job.KNOWN_DEVICES, job.PHONE_MODELS, job.SEND_LIMIT, job.NO_SEND
    job.KNOWN_DEVICES, job.PHONE_MODELS, job.SEND_LIMIT, job.NO_SEND = {}, {}, None, None
    try:
        return (look or inspect_week)(deepcopy(schedule))
    finally:
        job.KNOWN_DEVICES, job.PHONE_MODELS, job.SEND_LIMIT, job.NO_SEND = state


def both_plans(schedule, problems):
    """The schedule as it is and as it is during its change (None without one), each asked as the job asks when it starts."""
    standing = startup(schedule, problems)
    during = attempt(problems, job.standing_or_changed, standing, datetime.datetime.min) if standing.get("for_now") else None
    if during:
        startup(during, problems)
    return standing, during


def refused(schedule):
    problems = []
    both_plans(schedule, problems)
    return list(dict.fromkeys(problems))


def monthly_lists(schedule):
    def has_pair(rows):
        engines = defaultdict(set)
        for r in rows:
            if r["platform"] == "android" and not r["anchor"]:
                engines[model(r), r["task"], r["opts"].get("backend", "cpu"), r["context_tokens"]].add(r["runtime"])
        return any({"litert-lm", "llama.cpp"} <= pair for pair in engines.values())

    named = {(key, Path(job.ROOT, entry["cells"])) for key, dev in schedule["devices"].items()
             for entry in dev.get("monthly", [])}
    folder = Path(job.ROOT, schedule["cells"]).parent if schedule.get("cells") else Path(job.ROOT, "matrices")
    phones = [key for key, dev in schedule["devices"].items() if dev.get("platform") == "android"]
    prefix = "dashboard-longctx-v2-"
    for path in sorted(folder.glob(prefix + "*.cells")):
        key = max((k for k in phones if path.stem.startswith(f"{prefix}android-{k}-")), key=len, default=None)
        if key is None:
            yield f"{folder.name}/{path.name}: unknown Android phone for monthly list"
            continue
        if (key, path) in named:
            continue
        # A list waits only while no context has both engines on this phone.
        cells = job.load_cells(path)
        if not has_pair(cells):
            yield f"{key} {folder.name}/{path.name}: monthly list has no engine pair"
        elif has_pair(android_rows(key, cells)):
            yield f"{key} {folder.name}/{path.name}: no monthly entry"


def inspect_week(schedule):
    problems, unknown = [], set()
    standing, during = both_plans(schedule, problems)
    attempt(problems, monthly_lists, schedule)
    data = json.loads(LENGTHS.read_text())
    rooms, native = json.loads(ROOM.read_text()), json.loads(NATIVE.read_text())["phones"]
    for key, dev in schedule["devices"].items():
        attempt(problems, coverage, schedule, key, dev)
        attempt(problems, firings, schedule, key, dev)
        if not isinstance(dev, dict) or dev.get("platform") not in job.FIRING_PLATFORMS:
            continue
        history, room = data["lengths"].get(key, {}), rooms.get(key, {})
        stages = history.get("stages", {})
        if not stages and dev.get("auto") is not False:
            unknown.add(key)
        if dev["platform"] == "iphone":
            attempt(problems, iphone_week, schedule, key, dev, stages, unknown)
            continue
        change = standing["for_now"]["devices"].get(key, {}) if during else {}
        attempt(problems, lists, key, dev, change)
        attempt(problems, protocol, key, dev)
        plans = [dev, during["devices"][key]] if change else [dev]
        for plan in plans:
            attempt(problems, limits, schedule, key, plan, stages, native.get(key), unknown)
        attempt(problems, staging, schedule, key, plans, room, data.get("sizes", {}))
        if stages and dev.get("auto") is not False and job.RELEASE_BY_RE.fullmatch(str(dev.get("release_by"))):
            attempt(problems, android_week, schedule, key, history, room, unknown)
    for key in sorted(unknown):
        print(f"{key}: no length on record", file=sys.stderr)
    return list(dict.fromkeys(problems))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schedule", nargs="?", type=Path, default=Path(job.SCHEDULE))
    parser.add_argument("--start", action="store_true", help="only what the job refuses when it starts")
    args = parser.parse_args()
    try:
        problems = week_problems(json.loads(args.schedule.read_text(encoding="utf-8")), refused if args.start else None)
    except (OSError, ValueError) as exc:
        problems = [str(exc)]
    for problem in problems:
        print(problem)
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
