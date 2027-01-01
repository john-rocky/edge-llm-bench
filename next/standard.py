"""Choose the comparison for a place and check the completed rows before moving it."""
import json
from collections import defaultdict
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path

if __package__:
    from . import engines, read_lists
else:
    import engines, read_lists


def day(when=None):
    """The day that this computer's clock shows, as in a record."""
    return (when or datetime.now()).date().isoformat()


def night(when):
    """Until noon a sitting belongs to the evening before."""
    return (when - timedelta(hours=12)).date()


def check_release(lists, row, entry=None, *, offline=False):
    """Consult the publisher only on insertion or before measuring, never on a page build."""
    name, tag = row["runtime"], row["release"]
    if entry is None:
        entry = read_lists.program_entry(lists["runtimes"], row)
        machine = row["machine"]
        kind = lists.get("machines", {}).get(machine, {}).get("kind") or machine.removeprefix("kind:")
        host = next((h for h in entry.get("programs", {}) if read_lists.KINDS.get(h.split("-")[0]) == kind), None)
        if host: entry = engines.on(entry, host)
    listed = lists.get("releases", {}).get((entry.get("runtime", name), tag))
    if listed and listed.get("order", ()) is not None: return
    if (entry["id"], read_lists.release_text(tag)) in lists.get("packages", {}): return
    where = f"{name} on {row['machine']}"
    if entry.get("releases"):
        if offline: return
        import releases
        try:
            if releases.named(entry, tag): return
        except Exception as exc:
            raise ValueError(f"{where}: cannot verify release {tag!r}: {exc}") from exc
    raise ValueError(f"{where}: unknown release {tag!r}.")


def _check(lists, row, days, offline):
    """Check one move against earlier lines for the same place in this file."""
    if extra := row.keys() - (read_lists._KNOWN["standards"] - {"out"}):
        raise ValueError(f"unknown field {min(extra)!r}.")
    name, machine = row["runtime"], row["machine"]
    if name not in lists.get("runtimes", {}): raise ValueError(f"unknown runtime {name!r}.")
    if machine not in ("*", *lists.get("machines", {}), *("kind:" + k for k in read_lists.MACHINES)):
        raise ValueError(f"unknown machine {machine!r}.")
    if "processor" in row and row["processor"] not in lists.get("processors", {}):
        raise ValueError(f"unknown processor {row['processor']!r}.")
    since = row.get("since", "")
    if since in days:
        raise ValueError(f"two standards for {name} on {machine} {since or 'from the beginning'}.")
    if since:
        if not days: raise ValueError("omit since on the first line for this place.")
        try:
            if date.fromisoformat(since).isoformat() != since: raise ValueError
        except ValueError:
            raise ValueError("give since as YYYY-MM-DD.") from None
    check_release(lists, row, offline=offline)
    release = read_lists.release_of(lists, name, row["release"])[0]
    before = max((d for d in days if d < since), default=None)
    if days.get(before) == release:
        raise ValueError(f"{row['release']} is already the standard on {machine}.")
    days[since] = release


def history(lists):
    """Visit each file in line order. An overlay can replace a key in its old slot."""
    yield from getattr(lists, "bad_standards", ())
    rows, seen = [], {}
    standards = lists.get("standards", {})
    for key, row in standards.items() if isinstance(standards, dict) else enumerate(standards):
        if not hasattr(lists, "where"):
            yield 0, row, None
            continue
        at = lists.where("standards", key)
        path, n = at.rsplit(":", 1)
        layer = lists._folders.index(Path(path).parent)
        rows.append((-layer, int(n), at, key[:4], row))
    for priority, _, at, scope, row in sorted(rows):
        # A personal history hides the shared start, but its dated moves may still be in the dict.
        owner, days = seen.setdefault(scope, (priority, {}))
        if owner != priority: continue
        try:
            _check(lists, row, days, offline=True)
            yield -priority, row, None
        except ValueError as exc:
            yield -priority, row, f"{at}: {exc}"


def for_place(lists, runtime, machine, today=None, processor=None, program=None, kind=None, lines=None):
    """The effective line, or None before adoption. A faulty place has no fallback."""
    today = today or day()
    kind = lists.get("machines", {}).get(machine, {}).get("kind") or kind
    names = (runtime, program) if program and engines.runtime_of(lists, program) == runtime else (runtime,)
    best, line, fault = (), None, None
    for layer, row, error in history(lists) if lines is None else lines:
        if row.get("runtime") not in names or not read_lists.is_here(row, machine, kind, processor): continue
        if row.get("program", program) != program: continue
        since = row.get("since", "")
        if not error and since > today: continue
        rank = (layer, row.get("machine") == machine, row.get("machine") != "*",
                ("processor" in row) + ("program" in row or row.get("runtime") != runtime), bool(error), "" if error else since)
        if rank >= best:
            best, line, fault = rank, row, error
    if fault: raise ValueError(fault)
    return line


def add(lists, row, *, previous=None, dry=False):
    """Recheck the file under the same folder lock as other list edits."""
    from week import one
    folders = lists._folders
    if not isinstance(row, dict): raise ValueError("Give a JSON object.")
    read_lists._fields(row, dict.fromkeys(("runtime", "machine", "release", *row), str))
    key = read_lists.key_of("standards", row)
    read_lists._check_key("standards", key)
    folder = folders[-1]
    if previous:
        old = read_lists.key_of("standards", previous)
        folder = Path(lists.where("standards", old).rsplit(":", 1)[0]).parent
    with nullcontext() if dry else read_lists._locked(folder):
        book = lists if dry else read_lists.read(*folders)
        name, machine, processor, program, since = key
        if previous:
            current = for_place(book, name, machine, since, processor or None, program or None)
            if current != previous or book.where("standards", old) != lists.where("standards", old):
                raise ValueError(f"{name} on {machine}: the standard changed. Check again.")
        days = {r.get("since", ""): one(book, name, r["release"]) for layer, r, error in history(book)
                if not error and folders[layer] == folder and read_lists.key_of("standards", r)[:4] == key[:4]}
        _check(book, row, days, offline=False)
        if dry: return "standards"
        path = folder / "standards.jsonl"
        data = path.read_bytes() if path.exists() else b""
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        if data and not data.endswith((b"\r", b"\n")): data += b"\n"
        read_lists._replace(path, data + line.encode())
        return f"{path}:{len(data.splitlines()) + 1}"


def advance(lists, previous, release, today):
    add(lists, dict(previous, release=release, since=today), previous=previous)


def judge(lists,line,orders,scores,view,watch,name=None):
    from week import one, place
    name,host,old = name or line["runtime"],line["machine"],line["release"]
    key = lambda t: one(lists,name,t)
    before = place(lists,name,old)
    candidates = defaultdict(list)
    for o in orders:
        c = o["cause"]
        if c["runtime"]!=name or key(c["old"])!=key(old): continue
        if host not in ("*",o["wanted"]["machine"]) and not host.startswith("kind:"): continue
        rank = tuple(c["rank"] or place(lists,name,c["new"]))
        if before and rank>before and key(c["new"])!=key(old):
            candidates[rank,key(c["new"])].append(o)
    reason = None
    for candidate in sorted(candidates,reverse=True):
        group = candidates[candidate]
        new = group[0]["cause"]["new"]
        count,why = comparison(lists,name,old,new,group,scores,view,watch)
        if not why:
            rows = "row" if count==1 else "rows"
            return new,f"{name} {new} is the standard on {host} from today: 2 nights, {count} {rows}, none slower"
        if not reason: reason = f"{name} {new} on {host}: {why}"
    return None,reason


def common(days):
    """Dates on which every row passed."""
    return set.intersection(*days.values()) if days else set()


def comparison(lists,name,old,new,group,scores,view,watch):
    """A missing count means the sitting lacks a usable comparison. Zero can be a veto."""
    from week import belongs, one
    expected,days = {},defaultdict(set)
    fields = ("machine","model","task","processor")
    def slot(row,mark,settings):
        return (*(row[k] for k in fields),mark,settings.get("build"))
    missing = {f for o in group for f in o["cause"].get("without",[])}
    for o in group:
        missing.difference_update(o["cause"].get("only",[]))
        w = o["wanted"]
        for r in w["rows"]:
            q = r["asked"]
            if r["id"] in w["base"] or q["release"]!=o["cause"]["old"]: continue
            debt = o["debt"][r["group"]]
            sid = debt["by"]
            cell = slot(dict(q,machine=w["machine"]),q["file_mark"],q["settings"])
            where = " ".join(cell[1:4])+" "+q["file"]
            if debt["state"]!="done":
                state = scores.get(sid,{}).get("rows",{}).get(r["id"],{})
                if state.get("state")=="whole": return 0,"broken on "+where
                if debt["state"]=="given-up" and state and not state["good"]: continue
                return 0,"unfinished on "+where
            expected[sid,cell] = where
    if missing: return 0,"missing file "+min(missing)
    if not expected: return 0,"no rows ran"

    nums = view["numbers"]
    rows = {r["id"]:r for r in view["rows"]}
    old,new = one(lists,name,old),one(lists,name,new)
    def release(i): return one(lists,name,nums[str(i)]["release"])
    slower = {(p["to"],p["measure"]) for p in watch["changes"] if p["way"]=="slower" and release(p["from"])==old}
    again = {p["new"] for p in watch["again"] if any(release(i)==old for i in p["olds"].values())}
    seen,paired,unsure = set(),set(),set()
    for p in watch["pairs"]:
        a,b = (nums[str(p[k])] for k in ("old","new"))
        if not belongs(lists,name,p["runtime"],(a,b)): continue
        if release(p["old"])!=old or release(p["new"])!=new: continue
        row,m = rows[p["row"]],p["measure"]
        cell = slot(row,a["file"]["mark"],a.get("settings",{}))
        entry = a["session"],cell
        if entry not in expected or b["session"]!=a["session"]: continue
        where = f"{expected[entry]} ({p['row']}, {m})"
        if p["call"]=="slower" or (p["new"],m) in slower: return 0,"slower on "+where
        if p["new"] in again: return 0,"watch asks again on "+where
        if any(n.get("checked") is False or not n["values"].get(m,{}).get("v") for n in (a,b)):
            return 0,"broken on "+where
        if m!="memory_mb" and (not p.get("in_turns") or a["day"]!=b["day"]): return None,"not in turns on "+where
        if m not in ("prefill_tps","decode_tps"):
            unsure.add(p["old"])
            continue
        seen.add(entry)
        paired.add(p["old"])
        days[cell,p["row"]].add(b["day"])
    # One launch can give two rows, for the first reply and the later ones.
    for row in rows.values():
        for runtime,cell in row.get("cells",{}).items():
            for i in cell["all"]:
                a = nums[str(i)]
                if i in paired or not belongs(lists,name,runtime,[a]) or release(i)!=old: continue
                entry = a["session"],slot(row,a["file"]["mark"],a.get("settings",{}))
                if entry in expected: return None,f"{'missing numbers' if i in unsure else 'broken'} on {expected[entry]} ({row['id']})"
    for entry,where in expected.items():
        if entry not in seen: return None,"missing numbers on "+where
    together = common(days)
    if not together: return 0,"no night when all rows passed"
    if len(together)<2: return 0,"one more night with all rows"
    return len(days),None
