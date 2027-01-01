"""Choose the comparison for a place and check the completed rows before moving it."""
import json
from collections import defaultdict
from contextlib import nullcontext
from datetime import date, datetime, time, timedelta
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


APART = timedelta(hours=6)      # two good runs of a comparison begin at least this far apart, whatever the date


def began(day, start=None):
    """When a run began. A record without its sitting only gives the day."""
    return start or datetime.combine(day if isinstance(day,date) else date.fromisoformat(day),time()).astimezone()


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
    programs = entry.get("programs", {})
    driver = len(programs) == 1 and engines.android_driver(programs.get("android-arm64", {}))
    package = driver.SETS if driver else entry["id"]
    pair = lists.get("packages", {}).get((package, read_lists.release_text(tag)))
    if pair and (not driver or "packages" in pair): return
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
        if row.get("runtime") not in names or not read_lists.is_here(row, machine, kind, processor, row["runtime"]): continue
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


def held(lists):
    """The file with which a person keeps every standard of this computer where it is, or None."""
    return next((f for folder in lists._folders if (f := Path(folder)/"standards.hold").exists()),None)


def advance(lists, previous, release, today):
    add(lists, dict(previous, release=release, since=today), previous=previous)


def runnable(lists,name,group,host,facts,cpus):
    """Replan the selected files for this standard without a hand-picked build."""
    entry = lists["runtimes"][name]
    if not entry["programs"][host].get("builds"): return set()
    import run
    asked = [r["asked"] for o in group for r in o["wanted"]["rows"] if r["id"] not in o["wanted"]["base"]]
    values = lambda k: list(dict.fromkeys(q[k] for q in asked))
    a = run.preview(runtime=[name],processor=cpus or [],file=values("file"),task=values("task"))
    _,doc = run.make_plan(a,facts,host,lists,{name:dict.fromkeys(values("release"))})
    ways = {(q["processor"],q["settings"].get("build")) for q in (r["asked"] for r in doc["rows"])}
    return {(p,b) for p,b in ways if engines.COMES.intersection(engines.on(entry,host,b)["programs"][host])}


def judge(lists,line,orders,scores,view,watch,name=None,required=(),selector=None,past=(),cpus=()):
    from week import one, place
    name,host,old = name or line["runtime"],line["machine"],line["release"]
    key = lambda t: one(lists,name,t)
    before = {key(t):place(lists,name,t) for t in ([old] if old else {o["cause"]["old"] for o in orders})}
    candidates = defaultdict(list)
    for o in orders:
        c = o["cause"]
        if c["runtime"]!=name or key(c["old"]) not in before: continue
        if host not in ("*",o["wanted"]["machine"]) and not host.startswith("kind:"): continue
        listed = lists.get("releases",{}).get((engines.runtime_of(lists,name),c["new"]),{})
        if listed.get("order",()) is None: continue
        rank = place(lists,name,c["new"]) or tuple(c["rank"] or ())     # today's lists first: an older order counted a dated release another way
        if all(before.values()) and rank>max(before.values()) and key(c["new"]) not in before:
            candidates[rank,key(c["new"])].append(o)
    reason = None
    for candidate in sorted(candidates,reverse=True):
        group = candidates[candidate]
        new = group[0]["cause"]["new"]
        if selector: required = runnable(lists,name,group,*selector)
        count,why = comparison(lists,name,old,new,group,scores,view,watch,required,past,line.get("since",""),cpus)
        if not why:
            rows = "row" if count==1 else "rows"
            return new,f"{name} {new} is the standard on {host} from today: 2 runs, {count} {rows}, none slower"
        if not reason: reason = f"{name} {new} on {host}: {why}"
    return None,reason


def twice(starts):
    """Two runs, far enough apart."""
    return bool(starts) and max(starts)-min(starts)>=APART


def enough(rows, after=None):
    """Every row passed twice, not always in the same runs: a short window holds only a part of the rows."""
    return bool(rows) and all(twice([t for t in starts if not after or t>after]) for starts in rows.values())


def slower(lists,name,new,machine,view,watch,cpus=(),starts={}):
    """When this computer measured the release slower, whoever asked for the run."""
    from week import belongs, one
    rows = {r["id"] for r in view["rows"] if r["machine"]==machine and (not cpus or r["processor"] in cpus)}
    for p in watch["pairs"]:
        a,b = (view["numbers"][str(p[k])] for k in ("old","new"))
        if (p["call"]=="slower" and p["row"] in rows and belongs(lists,name,p["runtime"],(a,b))
                and one(lists,name,b["release"])==one(lists,name,new)): yield began(b["day"],starts.get(b["session"]))


def comparison(lists,name,old,new,group,scores,view,watch,required=(),past=(),since="",cpus=()):
    """A missing count means the sitting lacks a usable comparison. Zero can be a veto."""
    from week import belongs, one
    expected,passes = {},defaultdict(set)
    fields = ("machine","model","task","processor")
    start = lambda number: began(number["day"],scores.get(number["session"],{}).get("start"))
    def slot(row,mark,number,program=None):
        settings = engines.variant_settings(number.get("program", program), number.get("settings", {}))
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
            spec = lists.get("runtimes", {}).get(name, {}).get("programs", {}).get(w.get("platform", "android-arm64"), {})
            own = spec.get("builds", {}).get(q["settings"].get("build"), {})
            cell = slot(dict(q,machine=w["machine"]),q["file_mark"],q,own.get("program", spec.get("program")))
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
    olds = {one(lists,name,old or o["cause"]["old"]) for o in group}
    new = one(lists,name,new)
    def release(i): return one(lists,name,nums[str(i)]["release"])
    slower = {(p["to"],p["measure"]) for p in watch["changes"] if p["way"]=="slower" and release(p["from"]) in olds}
    again = {p["new"] for p in watch["again"] if any(release(i) in olds for i in p["olds"].values())}
    seen,paired,unsure,lost = set(),defaultdict(set),set(),{}
    def build(cell): return cell[0],cell[3],cell[-1]
    for p in watch["pairs"]:
        a,b = (nums[str(p[k])] for k in ("old","new"))
        if not belongs(lists,name,p["runtime"],(a,b)): continue
        if release(p["old"]) not in olds or release(p["new"])!=new: continue
        row,m = rows[p["row"]],p["measure"]
        cell = slot(row,a["file"]["mark"],a)
        if slot(row,b["file"]["mark"],b)[-1]!=cell[-1]: continue
        entry = a["session"],cell
        if b["session"]!=a["session"]: continue
        # A loss counts from any run on this computer: a superseded plan, a failed one, one typed by hand.
        # Not one of a processor with a standard of its own.
        if entry not in expected and (a["session"] not in past or b.get("day",since)<since or cpus and cell[3] not in cpus): continue
        where = f"{expected.get(entry,row['model'])} ({p['row']}, {m})"
        if p["call"]=="slower" or (p["new"],m) in slower:
            if not b.get("day"): return 0,"slower on "+where
            lost[build(cell)] = max(lost.get(build(cell),(start(b),"")),(start(b),where))
        if entry not in expected: continue
        if p["new"] in again: return 0,"watch asks again on "+where
        if any(n.get("checked") is False or not n["values"].get(m,{}).get("v") for n in (a,b)):
            return 0,"broken on "+where
        if m!="memory_mb" and (not p.get("in_turns") or a["day"]!=b["day"]): return None,"not in turns on "+where
        if m not in ("prefill_tps","decode_tps"):
            unsure.add(p["old"])
            continue
        seen.add(entry)
        paired[p["old"]].add(m)
        passes[cell,p["row"]].add(start(b))
    # One launch can give two rows, for the first reply and the later ones.
    for row in rows.values():
        for runtime,cell in row.get("cells",{}).items():
            for i in cell["all"]:
                a = nums[str(i)]
                # The prompt speed can come from the first visible text while the engine timed nothing. Each speed of the row has to be compared.
                left = {"prefill_tps","decode_tps"}.intersection(a["values"])-paired.get(i,set())
                if i in paired and not left or not belongs(lists,name,runtime,[a]) or release(i) not in olds: continue
                entry = a["session"],slot(row,a["file"]["mark"],a)
                if entry in expected: return None,f"{'missing numbers' if i in unsure or i in paired else 'broken'} on {expected[entry]} ({row['id']})"
    for entry,where in expected.items():
        if entry not in seen: return None,"missing numbers on "+where
    compared = {build(cell) for cell,_ in passes}
    for cpu,b in required:
        if (group[0]["wanted"]["machine"],cpu,b) not in compared:
            return 0,f"missing comparison for {b or 'default'} on {cpu}"
    if lost:
        last,where = max(lost.values())
        if not lost.keys()<=compared or not enough(passes,last):
            return 0,"slower on "+where
    if left := sum(not twice(starts) for starts in passes.values()): return 0,f"one more run for {left} {'row' if left==1 else 'rows'}"
    return len(passes),None
