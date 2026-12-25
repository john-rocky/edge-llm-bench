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
