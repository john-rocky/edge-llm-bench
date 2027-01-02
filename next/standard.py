"""Choose the comparison for a place and check the completed rows before moving it."""
import json
from collections import defaultdict
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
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
ENOUGH = 4                      # so many good runs decide, also when no two of them agree


def check_release(lists, row, entry=None, *, offline=False):
    """Consult the publisher only on insertion or before measuring, never on a page build."""
    name, tag = row["runtime"], row["release"]
    if entry is None:
        entry = read_lists.program_entry(lists["runtimes"], row)
        machine = row["machine"]
        kind = lists.get("machines", {}).get(machine, {}).get("kind") or machine.removeprefix("kind:")
        if "processor" in row and "program" not in row:
            choices = [e for e in lists["runtimes"].values() if e.get("runtime", e["id"]) == name
                       for h in e.get("programs", {}) if (machine == "*" or read_lists.KINDS.get(h.split("-")[0]) == kind)
                       and row["processor"] in engines.processors_of(engines.on(e, h))]
            if len(choices) == 1: entry = choices[0]
        host = next((h for h in entry.get("programs", {}) if read_lists.KINDS.get(h.split("-")[0]) == kind), None)
        if host: entry = engines.on(entry, host)
    listed = lists.get("releases", {}).get((entry["id"] if entry.get("optional") else entry.get("runtime", name), tag))
    if listed and listed.get("order", ()) is not None: return
    programs = entry.get("programs", {})
    driver = len(programs) == 1 and engines.android_driver(programs.get("android-arm64", {}))
    package = driver.SETS if driver else entry["id"]
    pair = lists.get("packages", {}).get((package, read_lists.release_text(tag)))
    if pair and (not driver or "packages" in pair): return
    where = f"{name} on {row['machine']}"
    if entry.get("releases"):
        if offline: return
        if __package__: from . import releases
        else: import releases
        try:
            if entry.get("optional") and any(releases.same(tag, r.name) for h in programs for r in releases.installed_finals(entry, h)): return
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
        name = row["runtime"]
        if name in getattr(lists, "_optional", ()) and not lists.get("runtimes", {}).get(name, {}).get("releases"): continue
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
    optional = lists.get("runtimes", {}).get(program, {}).get("optional")
    best, line, fault = (), None, None
    for layer, row, error in history(lists) if lines is None else lines:
        if row.get("runtime") not in names or not read_lists.is_here(row, machine, kind, processor, row["runtime"]): continue
        if row.get("program", program) != program: continue
        # A standard from before this program existed belongs to the original program.
        if optional and row["runtime"] != program and not ("program" in row or "processor" in row): continue
        since = row.get("since", "")
        if not error and since > today: continue
        rank = (layer, row.get("machine") == machine, row.get("machine") != "*",
                ("processor" in row) + ("program" in row or row.get("runtime") != runtime), bool(error), "" if error else since)
        if rank >= best:
            best, line, fault = rank, row, error
    if fault: raise ValueError(fault)
    return line


def add(lists, row, *, previous=None, dry=False, offline=False):
    """Recheck the file under the same folder lock as other list edits."""
    folders = lists._folders
    if not isinstance(row, dict): raise ValueError("Give a JSON object.")
    read_lists._fields(row, dict.fromkeys(("runtime", "machine", "release", *row), str))
    key = read_lists.key_of("standards", row)
    read_lists._check_key("standards", key)
    folder = folders[-1]
    if previous:
        old = read_lists.key_of("standards", previous)
        if lists.get("machines", {}).get(key[1], {}).get("public") is not False:
            folder = Path(lists.where("standards", old).rsplit(":", 1)[0]).parent
    with nullcontext() if dry else read_lists._locked(folder):
        book = lists if dry else read_lists.read(*folders)
        name, machine, processor, program, since = key
        lines = list(history(book))
        if previous:
            kind = old[1][5:] if old[1].startswith("kind:") else None
            current = for_place(book, name, machine, since, processor or None, program or None, kind, lines)
            if current != previous or book.where("standards", old) != lists.where("standards", old):
                raise ValueError(f"{name} on {machine}: the standard changed. Check again.")
        days = {r.get("since", ""): read_lists.release_of(book, name, r["release"])[0] for layer, r, error in history(book)
                if not error and folders[layer] == folder and read_lists.key_of("standards", r)[:4] == key[:4]}
        start = []
        if previous and not days and machine != old[1]:
            # The first personal line hides the shared history, including its dates.
            start = [dict(r, machine=machine) for _, r, error in lines if not error
                     and read_lists.key_of("standards", r)[:4] == old[:4] and r.get("since", "") <= old[4]]
            if program == old[3]: days = {r.get("since", ""): read_lists.release_of(book, name, r["release"])[0] for r in start}
        _check(book, row, days, offline=offline)
        if dry: return "standards"
        path = folder / "standards.jsonl"
        data = path.read_bytes() if path.exists() else b""
        line = "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in [*start, row])
        if data and not data.endswith((b"\r", b"\n")): data += b"\n"
        read_lists._replace(path, data + line.encode())
        return f"{path}:{len(data.splitlines()) + len(start) + 1}"


def held(lists):
    """The file with which a person keeps every standard of this computer where it is, or None."""
    return next((f for folder in lists._folders if (f := Path(folder)/"standards.hold").exists()),None)


def advance(lists, previous, release, today, program=None, machine=None, *, offline=False):
    row = dict(previous, machine=machine or previous["machine"], release=release, since=today)
    entry = lists["runtimes"][previous["runtime"]]
    if "program" not in previous and program in entry.get("counted_apart", ()):
        # Start a history for this program in the file that supplied the shared line.
        row["program"] = program
        del row["since"]
    add(lists, row, previous=previous, offline=offline)


def runnable(lists,name,group,host,facts,cpus):
    """Replan the selected files for this standard without a hand-picked build."""
    entry = lists["runtimes"][name]
    if not entry["programs"][host].get("builds"): return set()
    import nights
    doc = nights.selection(lists,name,group,host,facts,cpus)
    ways = {(q["processor"],q["settings"].get("build")) for q in (r["asked"] for r in doc["rows"])}
    return {(p,b) for p,b in ways if engines.COMES.intersection(engines.on(entry,host,b)["programs"][host])}


def judge(lists,line,orders,scores,view,watch,name=None,required=(),selector=None,past=(),cpus=(),omitted=None):
    from week import one, place, withdrawn
    name,host,old = name or line["runtime"],line["machine"],line["release"]
    key = lambda t: one(lists,name,t)
    before = {key(t):place(lists,name,t) for t in ([old] if old else {o["cause"]["old"] for o in orders})}
    candidates = defaultdict(list)
    for o in orders:
        c = o["cause"]
        if c["runtime"]!=name or key(c["old"]) not in before: continue
        if host not in ("*",o["wanted"]["machine"]) and not host.startswith("kind:"): continue
        if withdrawn(lists,name,c["new"]): continue
        rank = place(lists,name,c["new"]) or tuple(c["rank"] or ())     # today's lists first: an older order counted a dated release another way
        if all(before.values()) and rank>max(before.values()) and key(c["new"]) not in before:
            candidates[rank,key(c["new"])].append(o)
    reason = None
    for candidate in sorted(candidates,reverse=True):
        group = candidates[candidate]
        new = group[0]["cause"]["new"]
        trials = {o["cause"]["row"] for o in group if "row" in o["cause"]}
        left_out,missing,builds = set(),[],set(required)
        if selector:
            builds.update(runnable(lists,name,group,*selector))
            if lists.get("nights"):
                import nights
                trials,missing = nights.selected_trials(lists,name,group,*selector,left_out)
        count,why = comparison(lists,name,old,new,group,scores,view,watch,builds,past,line.get("since",""),cpus,trials)
        if missing: why = (why+". " if why else "")+"missing comparison for "+", ".join(missing)+". Run week.py without a selection to measure it"
        if not why:
            if omitted is not None: omitted.update(left_out)
            rows = "row" if count==1 else "rows"
            note = next((f". Run excluded: {o['excluded']}" for o in group if o.get("excluded")),"")
            return new,f"{name} {new} is the standard on {host} from today: two good runs per reply row after the last loss ({count} {rows})"+note
        if not reason: reason = f"{name} {new} on {host}: {why}"
    return None,reason


def trial_row(lists,name,row,number):
    """Match both reply columns on the page to the launch in the night list."""
    import nights
    return nights.key(lists,row["machine"],dict(row,runtime=name,conditions=number["conditions"]))


def too_soon(group,scores,now):
    """Wait from the sitting that filled the order, never from a failed attempt."""
    return any(now.astimezone(timezone.utc)-t<APART for o in group for d in o["debt"].values()
               if d["state"]=="done" and (t:=scores.get(d["by"],{}).get("start")))


def reliable(scores,sittings):
    """Do not credit a start later than any sitting recorded after it."""
    starts,limit = {},None
    order = sorted((s for s in scores if s in sittings),key=lambda s:scores[s].get("recorded",0))
    for sid in reversed(order):
        when = scores[sid].get("start")
        if when is not None:
            when = when.astimezone(timezone.utc)
            if limit is None or when<=limit: starts[sid] = limit = when
    return starts


SPEEDS = {"prefill_tps","decode_tps"}
MEMORY = {"memory_mb","memory_steady_mb"}      # the page names a release that needs more, and no standard waits for it
SHORT = "too few prompt tokens for a speed"      # a word of the list `asides`, beside the speed of a short prompt


def speaks(m,*numbers):
    """A prompt speed that the page does not call a speed says nothing about a release. It changes from run to run."""
    return m!="prefill_tps" or not any(SHORT in n.get("asides",()) for n in numbers)


# Words of the list `asides`: something else kept this computer busy while the number was timed.
COMPANY = {"another program used the GPU","another program used the GPU for * of the time","other programs kept the machine busy",
           "other programs ran beside it","other programs used up to * processor cores beside it"}


def disturbed(lists,n):
    import read_lists
    return any((read_lists.aside_of(lists,t) or {}).get("id") in COMPANY for t in n.get("asides",()))


def margin(lists,machines,row,m,speed):
    """The difference that the page still calls the same speed."""
    machine = machines.get(row["machine"],dict(id=row["machine"]))
    line = read_lists.width(lists.get("widths",{}),machine,row["processor"],m,row["task"])
    return max(Fraction(str(line.get("least",0))),speed*Fraction(str(line.get("percent",5)))/100)


def agree(first,second):
    """Did the newer release stand alike against the older one in both runs? Each speed holds its share of the older one and the page's margin.
    Each run may be off by its own margin, so the two can lie as far apart as both margins together."""
    both = first.keys()&second.keys()
    return bool(both) and all(abs(first[k][0]-second[k][0])<=first[k][1]+second[k][1] for k in both)


def outcome(lists,machines,row,p,a,b,changes,again):
    """What this comparison alone says, including a refusal the page may later stop showing."""
    m = p["measure"]
    x,y = (n["values"].get(m,{}).get("v") for n in (a,b))
    lost = slow = p["call"]=="slower" or (p["new"],m) in changes
    if m in SPEEDS and x and y:
        x,y = Fraction(str(x)),Fraction(str(y))
        slow = slow or x-y>margin(lists,machines,row,m,y)
        # Another program beside the older release alone can hide a loss, and beside the newer one alone it can look like one.
        if disturbed(lists,a)!=disturbed(lists,b) and slow==disturbed(lists,b): return "another program ran beside one of the two releases"
    if lost: return "slower"
    if not p.get("in_turns") or a["day"]!=b["day"]: return "not in turns"
    if not x or not y: return "missing numbers"
    if slow: return "slower"
    if m in SPEEDS:
        # An estimate hides what lies between its ends: read the older one at its best and the newer one at its worst.
        x,y = (n["values"][m].get(k) if n["values"][m].get("how")=="estimate" else n["values"][m]["v"] for n,k in ((a,"high"),(b,"low")))
        if not x or not y or Fraction(str(x))-Fraction(str(y))>margin(lists,machines,row,m,Fraction(str(y))): return "missing numbers, an estimate can hide a loss"
    # The page also asks for another run after a fall from one day to the next. Runs in turns on that day already answered that.
    # On a busy machine the launches lie far apart, and the page wants another run. A newer release that came out faster needs none for this.
    if p["new"] in again and p["call"]=="open" and not (m in SPEEDS and y>x): return "watch asks again"
    if any(n.get("checked") is False for n in (a,b)): return "broken"


def check(lists,scores,view,watch):
    """Keep refusals by sitting and comparison. Page number IDs change at each rebuild."""
    rows = {r["id"]:r for r in view["rows"]}
    machines = {**lists.get("machines",{}),**{r["id"]:r for r in view.get("machines",[])}}
    changes = {(p["to"],p["measure"]) for p in watch["changes"] if p["way"]=="slower"}
    again = {p["new"] for p in watch["again"] if any(m not in MEMORY and speaks(m,view["numbers"][str(p["new"])]) for m in p["olds"])}
    for p in watch["pairs"]:
        a,b = (view["numbers"][str(p[k])] for k in ("old","new"))
        if a["session"]!=b["session"]: continue
        if p["measure"] in MEMORY or not speaks(p["measure"],a,b):
            p["refusal"] = None
            continue
        why = outcome(lists,machines,rows[p["row"]],p,a,b,changes,again)
        saved = scores.get(b["session"],{}).get("checks",{})
        key = json.dumps([p["row"],p["runtime"],b.get("program"),b["file"]["mark"],b.get("settings",{}).get("build"),
                          a["release"],b["release"],p["measure"]])
        if why=="slower" or why and key not in saved: saved[key] = why
        p["refusal"] = saved.get(key)


def wrong_answer(group,scores):
    """A new miss beside whole replies of the older release calls for a person, also when another build or file failed that night."""
    for o in group:
        w,c = o["wanted"],o["cause"]
        ran = {d["by"] for d in o["debt"].values() if d["state"]=="done"}
        ran |= {s for s,v in scores.items() if v.get("week") and v["week"]==o.get("id")}
        for rows in (scores.get(s,{}).get("rows",{}) for s in sorted(ran)):
            if not any(r.get("missed") for r in rows.values()): continue
            import nights
            cells = defaultdict(lambda:defaultdict(list))
            for r in w["rows"]:
                if r["id"] in w["base"]: continue
                q = r["asked"]
                cell = r["group"],q["file"],q["model"],q["processor"],q["task"],nights.build_of(w,q)
                cells[cell][q["release"]].append(rows.get(r["id"],{}))
            for (_,file,model,cpu,task,build),tags in cells.items():
                old,new = tags.get(c["old"],[]),tags.get(c["new"],[])
                if any(r.get("state")!="whole" for r in old+new): continue
                if old and any(r.get("missed") for r in new) and not any(r.get("missed") for r in old):
                    where = " ".join(filter(None,(model,cpu,task,file,build)))
                    return f"wrong answer on {where}. Only {c['new']} missed the question. Check the replies before changing the standard"


def comparison(lists,name,old,new,group,scores,view,watch,required=(),past=(),since="",cpus=(),trials=()):
    """Judge each sitting once for each file and build. Both replies must be good there."""
    from week import belongs, one
    if why := wrong_answer(group,scores): return 0,why
    expected,needed = {},defaultdict(set)
    columns,latest = defaultdict(set),{}
    fields = ("machine","model","task","processor")
    def slot(row,mark,number,program=None):
        settings = engines.variant_settings(number.get("program", program), number.get("settings", {}))
        return (*(row[k] for k in fields),mark,settings.get("build"))
    missing = {f for o in group for f in o["cause"].get("without",[])}
    for o in group:
        o["gap"],o["excluded"],o["passed"],o["beaten"] = None,None,False,None
        missing.difference_update(o["cause"].get("only",[]))
        w = o["wanted"]
        spec = lists.get("runtimes", {}).get(name, {}).get("programs", {}).get(w.get("platform", "android-arm64"), {})
        for r in w["rows"]:
            q = r["asked"]
            if r["id"] in w["base"] or q["release"]!=o["cause"]["old"]: continue
            debt = o["debt"][r["group"]]
            sid = debt["by"]
            own = spec.get("builds", {}).get(q["settings"].get("build"), {})
            cell = slot(dict(q,machine=w["machine"]),q["file_mark"],q,own.get("program", spec.get("program")))
            where = " ".join(cell[1:4])+" "+q["file"]
            k = o["cause"].get("row")
            if trials and not k: k = trial_row(lists,name,dict(q,machine=cell[0]),q)
            key = cell,q["file"],one(lists,name,q["release"]),k
            needed[id(o)].add(key)
            if debt["state"]=="done":
                expected[sid,cell] = o,key,where,q
            elif debt["state"]=="given-up":
                # Either release can fail. The row still needs two passes in completed comparisons.
                columns[key] = set()
                latest[key] = (-1,"broken on "+where)
            else: return 0,"unfinished on "+where
    if missing: return 0,"missing file "+min(missing)
    if not expected and not columns: return 0,"no rows ran"

    starts = reliable(scores,set(past)|{sid for sid,_ in expected})
    nums = view["numbers"]
    rows = {r["id"]:r for r in view["rows"]}
    if any(p.get("one_set",True) and "refusal" not in p for p in watch["pairs"]): check(lists,scores,view,watch)
    new = one(lists,name,new)
    def release(i): return one(lists,name,nums[str(i)]["release"])
    losses,bad,speeds,slow = {},{},defaultdict(dict),defaultdict(dict)
    guessed = defaultdict(set)      # releases whose speed is only an estimate, which no comparison takes
    machines = {**lists.get("machines",{}),**{r["id"]:r for r in view.get("machines",[])}}
    replies,paired = defaultdict(set),defaultdict(set)
    for p in watch["pairs"]:
        i,j,m = p["old"],p["new"],p["measure"]
        a,b = nums[str(i)],nums[str(j)]
        sid = b["session"]
        if sid!=a["session"] or release(j)!=new or not belongs(lists,name,p["runtime"],(a,b)): continue
        row = rows[p["row"]]
        cell = slot(row,a["file"]["mark"],a)
        if slot(row,b["file"]["mark"],b)!=cell: continue
        entry = sid,cell
        if entry not in expected and (sid not in past or cpus and cell[3] not in cpus): continue
        if since and sid in starts and day(scores[sid]["start"])<since: continue
        where = f"{expected[entry][2] if entry in expected else row['model']} ({p['row']}, {m})"
        why = p["refusal"]
        if why=="slower":
            when = starts.get(sid)
            if when is None:
                # Even a bad clock cannot rescue passes recorded before the loss.
                index = scores.get(sid,{}).get("recorded")
                if index is None: return 0,"slower on "+where
                when = max((t for s,t in starts.items() if scores[s]["recorded"]<index),
                           default=datetime.min.replace(tzinfo=timezone.utc))
            k = trial_row(lists,name,row,a) if trials else None
            if k not in trials: k = None
            losses[k] = max(losses.get(k,()),(when,where))
            if entry in expected and sid in starts: slow[expected[entry][1][-1]][starts[sid]] = where
        if entry not in expected or release(i)!=expected[entry][1][2]: continue
        if why: bad[entry] = why+" on "+where
        if m in SPEEDS and speaks(m,a,b):
            replies[entry].add(p["row"])
            x,y = (Fraction(str(n["values"].get(m,{}).get("v") or 0)) for n in (a,b))
            if x: speeds[entry][p["row"],m] = y/x,margin(lists,machines,row,m,x)/x
        paired[i].add(m)
        paired[j].add(m)

    for row in rows.values():
        for runtime,cell in row.get("cells",{}).items():
            for i in cell["all"]:
                a = nums[str(i)]
                entry = a["session"],slot(row,a["file"]["mark"],a)
                if entry not in expected or release(i) not in (expected[entry][1][2],new) or not belongs(lists,name,runtime,[a]): continue
                if not paired[i]&SPEEDS or SPEEDS.intersection(a["values"])-paired[i]:
                    why = "missing numbers" if paired[i] else "broken"
                    bad.setdefault(entry,f"{why} on {expected[entry][2]} ({row['id']})")
                    guessed[entry].update(release(i) for m in SPEEDS-paired[i] if a["values"].get(m,{}).get("how")=="estimate")
    good,refused = defaultdict(dict),None
    for entry,(o,key,where,q) in expected.items():
        sid,cell = entry
        columns[key].update(replies[entry])
        if len(replies[entry])<1+(q.get("replies",1)>1): bad.setdefault(entry,"missing numbers on "+where)
        if guessed[entry] and bad[entry].startswith("missing numbers"): bad[entry] += f", only an estimate of a speed from {' and '.join(sorted(guessed[entry]))}"
        k = key[-1]
        loss = max(losses.get(k,()),losses.get(None,()))
        if loss and (sid not in starts or starts[sid]<=loss[0]):
            refused = "slower on "+loss[1]
        elif entry in bad:
            reason = o["excluded"] = bad[entry]
            if reason.startswith(("missing numbers","not in turns")): o["gap"] = reason
        elif sid in starts:
            good[key][starts[sid]] = speeds[entry]
        # Keep each gap for the retry limit, but describe the latest result of each row.
        if entry in bad or sid in starts:
            latest[key] = max(latest.get(key,()),(scores.get(sid,{}).get("recorded",0),bad.get(entry,"")))
    for k,runs in slow.items():
        if max(runs)-min(runs)<APART or any(key[-1]==k for key in good): continue
        for o in group:
            if o["cause"].get("row")==k: o["beaten"] = runs[max(runs)]
    passed = set()
    for key,runs in good.items():
        newest = max(runs)
        before = [t for t in runs if newest-t>=APART]
        if not before: continue
        if len(runs)>=ENOUGH or agree(runs[max(before)],runs[newest]): passed.add(key)
        else: latest[key] = latest[key][0],f"two runs that do not agree on {' '.join(key[0][1:4])} {key[1]}"
    for o in group: o["passed"] = bool(needed[id(o)]) and needed[id(o)]<=passed
    for k in losses.keys()-{key[-1] for key in columns}-{None}: return 0,"slower on "+losses[k][1]
    compared = {(cell[3],cell[-1]) for cell,*_ in columns}
    for cpu,b in required:
        if (cpu,b) not in compared: return 0,f"missing comparison for {b or 'default'} on {cpu}. A removed program counts until its row is due. Other builds count for 28 days after leaving the list"
    if left := columns.keys()-passed:
        if refused and left<=good.keys(): refused = "one more run. An earlier one was "+refused
        n = sum(max(1,len(columns[k])) for k in left)
        reason = max((latest[k] for k in left if k in latest and latest[k][1]),default=(0,None))[1]
        return 0,refused or reason or f"one more run for {n} {'row' if n==1 else 'rows'}"
    return sum(map(len,columns.values())),None
