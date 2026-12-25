"""Schedule entry lookup shared by the dashboard job and weekly Mac wrapper."""
import datetime
import os
import re


def cells_key(path, root):
    """A cells file as part_sessions compares it: repository-relative and normalised (a session may record
    ./matrices/x.cells or an absolute path, the user part scrubbed); a path outside the repository keeps its
    form unless it is another checkout's matrices/ file (/Users/USER/code/<checkout>/matrices/...)."""
    p = os.path.normpath(path)
    if os.path.isabs(p):
        r = os.path.relpath(p, root)
        if not r.startswith(".."):
            return r
        # another checkout of this repository, as SESSION.json records it with the user part scrubbed
        m = re.match(r"^/Users/USER/code/[^/]+/(matrices/.+)$", p)
        if m:
            return m.group(1)
    return p



def turn_began(entry, monday):
    """Since when a session counts for a plan entry: the week's Monday (`monday`). For an entry of a device's "monthly" lists
    ("every": "month") the first Monday of that Monday's month: a week belongs to the month its Monday is in, so a run of
    Saturday 2 January, in the week of 28 December, is December's, and January owes its own from the 4th."""
    if entry.get("every") != "month":
        return monday
    return monday - datetime.timedelta(days=(monday.day - 1) // 7 * 7)


def plan_entries(dev):
    """The entries of the device's week. Not its "monthly" lists: only the week's models keep their room on a phone."""
    for field in ("parts", "split", "extra_cells"):
        yield from dev.get(field) or []


def scheduled_entry(dev, cells_file, root):
    key = cells_key(cells_file, root)
    for entry in [*plan_entries(dev), *(dev.get("monthly") or [])]:
        if any(key == cells_key(f, root) for f in [entry["cells"], *(entry.get("rungs") or [])]):
            return entry
    return None


# Read the temporary schedule even when the job itself cannot start.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def for_now_moment(text):
    """A moment of for_now ("YYYY-MM-DDTHH:MM", naive local)."""
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M")


def for_now_until(block):
    """The moment (naive local) from which on a firing that begins runs the standing week again."""
    return for_now_moment(block["until"])


def tagged_lists(dev):
    """{tag: entry} of a phone's standing lists: its set's storage halves, then its extra files."""
    extras = {e["cells"]: e for e in dev.get("extra_cells") or []}
    return {run_tag(e["cells"], extras): e for e in (dev.get("split") or []) + list(extras.values())}


def week_before(dev, change):
    """The phone's entry as the change of for_now finds it: with the lists of its "week" where it has one, else as it stands. A
    standing week written ahead, which begins when the change ends, leaves the lists it takes away there: the halves of the set
    (`split`), the extra files that run after those of every week (`extra_cells`), and the `timeout_hours` the halves share."""
    week = change.get("week")
    if week is None:
        return dev
    extras = dev.get("extra_cells") or []
    n = sum(bool(e.get("every_week")) for e in extras)
    return dict({k: v for k, v in dev.items() if k != "in_parts"}, split=week["split"],
                timeout_hours=week.get("timeout_hours", dev.get("timeout_hours", 6)),
                extra_cells=[*extras[:n], *(week.get("extra_cells") or []), *extras[n:]])


def for_now_waits(entry):
    """Whether an entry of for_now `first` waits: its `waits_for` names a build that no row of its cells file has as engine-build=."""
    from render_dashboard import load_cells
    build = entry.get("waits_for") if isinstance(entry, dict) else None
    return bool(build) and all(c["opts"].get("engine-build") != build for c in load_cells(os.path.join(ROOT, entry["cells"])))


def for_now_rests(change):
    """{tag of a standing list that rests while the change holds: why, in words}: the lists whose rows entries of the
    change have ("instead_of"), and those that need no run ("rests": {tag: why})."""
    has = {}
    for e in change.get("first") or []:
        for tag in (e.get("instead_of") or []) if isinstance(e, dict) and not for_now_waits(e) else []:
            has.setdefault(tag, []).append(e["tag"])
    return {**{tag: f"its rows are in {' and '.join(by)}" for tag, by in has.items()},
            **(change.get("rests") or {})}


def has_row(cells, key):
    """Whether something of a cells file is left to run on the phone `key`: False when it has rows beside the anchor's and each of
    them is kept from the phone (exclude-on=, exclude=). A file with the anchor alone, or one that is not there, counts as one
    that has: the first is written so, and the preflight names the second."""
    from render_dashboard import load_cells
    path = os.path.join(ROOT, cells)
    rows = [c for c in load_cells(path) if c["platform"] == "android" and not c["anchor"]] if os.path.isfile(path) else []
    return not rows or any(not c["exclude"] and key not in c["exclude_on"] for c in rows)


def lists_with_rows(schedule):
    """The schedule without the lists of its Android phones that have no row for the phone (has_row): such a run would measure the
    anchor row alone, or end the firing with an error, and its week would never be done. `no_row` of the phone names them. The
    schedule itself when there is none."""
    changed = {}
    for key, dev in schedule["devices"].items():
        if dev.get("platform") != "android":
            continue
        kept = {k: [e for e in dev[k] if not e.get("cells") or has_row(e["cells"], key)] for k in ("split", "extra_cells") if dev.get(k)}
        if any(len(kept[k]) < len(dev[k]) for k in kept):
            gone = [tag for tag, e in tagged_lists(dev).items() if not has_row(e["cells"], key)]
            changed[key] = dict(dev, **kept, no_row=[*dev.get("no_row", ()), *gone])
    return dict(schedule, devices={**schedule["devices"], **changed}) if changed else schedule


def schedule_at(schedule, begins):
    """standing_or_changed for a firing that begins at `begins`, less the lists that have no row for their phone."""
    return lists_with_rows(standing_or_changed(schedule, begins))


def standing_or_changed(schedule, begins):
    """The schedule for a firing that begins at `begins` (naive local): with the change of `for_now` while it holds, else
    the standing one; without the block itself, so a second call changes nothing. The time the firing begins counts, not the
    time of a step in it: a night under way is never cut. The evening step asks with the time of the night it sends for.

    A changed phone keeps the halves named in `set` (all, when it is not there), then runs the lists of `first` in their
    order, the other halves, and the standing extra files as ever; the lists that rest are out (`resting`: tag -> words).
    No list goes before them for a newer release (`named_order`: release_first)."""
    block = schedule.get("for_now")
    if not block:
        return schedule
    out = {k: v for k, v in schedule.items() if k != "for_now"}
    if begins >= for_now_until(block):
        return out
    out["devices"] = dict(schedule["devices"])
    until = f"{for_now_until(block):%m-%d %H:%M}"
    for key, change in block["devices"].items():
        dev = dict(week_before(out["devices"][key], change))
        standing, resting = tagged_lists(dev), for_now_rests(change)
        halves = [run_tag(e["cells"], {}) for e in dev.get("split") or []]
        keep = change.get("set", halves)
        first = {e if isinstance(e, str) else e["tag"]: standing[e] if isinstance(e, str) else e
                 for e in change.get("first") or [] if not for_now_waits(e)}
        for tag in halves:
            if tag not in keep and tag not in resting:
                first.setdefault(tag, standing[tag])
        dev["named_order"] = True
        waiting = {e["tag"]: e["waits_for"] for e in change.get("first") or [] if for_now_waits(e)}
        if waiting:
            dev["waiting"] = waiting
        # every_week: plan_left takes these before the others, in this order. A half among the extra files keeps the time
        # limit a half has when it runs alone (half_limit); without it it had an extra file's one hour (list_limit)
        front = [dict({"timeout_hours": float(dev.get("timeout_hours", 6))} if tag in halves else {}, **dict(e, tag=tag, every_week=True))
                 for tag, e in first.items()]
        dev["split"] = [standing[t] for t in halves if t in keep]
        dev["extra_cells"] = front + [e for tag, e in standing.items()
                                      if tag not in halves and tag not in first and tag not in resting]
        if resting:
            dev["resting"] = {tag: (until, why) for tag, why in resting.items()}
        if change.get("again"):
            dev["again"] = {standing[tag]["cells"]: (key, for_now_moment(moment)) for tag, moment in change["again"].items()}
        out["devices"][key] = dev
    return out


def run_tag(cells_file, extras):
    """A storage half's or an extra file's campaign tag: the extra entry's "tag", else the file name's
    tail (dashboard-text-v1-android-b1.cells -> b1)."""
    return ((extras[cells_file].get("tag") if cells_file in extras else None)
            or re.sub(r"^.*-android-|\.cells$", "", os.path.basename(cells_file)))
