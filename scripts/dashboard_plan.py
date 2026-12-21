"""Schedule entry lookup shared by the dashboard job and weekly Mac wrapper."""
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



def plan_entries(dev):
    for field in ("parts", "split", "extra_cells"):
        yield from dev.get(field) or []


def scheduled_entry(dev, cells_file, root):
    key = cells_key(cells_file, root)
    for entry in plan_entries(dev):
        if any(key == cells_key(f, root) for f in [entry["cells"], *(entry.get("rungs") or [])]):
            return entry
    return None
