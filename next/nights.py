"""One sitting per table row. Only a trial separates a runtime from its neighbours."""
import io, json
from collections import Counter, defaultdict
from contextlib import redirect_stderr
from dataclasses import dataclass, field
import engines, read_lists, run
from places import replace_note, single


def here(book, facts, host):
    machine = run.machine_of(book, facts.get("machine", host))
    kind = machine.get("kind") or run.KINDS[host.split("-")[0]]
    rules = [r for r in book["nights"].values() if {machine["id"], "kind:" + kind}.intersection(engines.choices(r["machine"]))]
    return machine, rules


def programs(book, rules, host, facts=None, say=None):
    """Defer defaults that depend on a release until the publishers answer."""
    tags = {name:{...:None} for name,e in book["runtimes"].items()
            if host in e.get("programs", {}) and not e.get("runner")}
    builds = defaultdict(set)
    for _, _, row in plans(book, facts or {}, host, rules, tags, say if say is not None else []):
        q = row["asked"]
        builds[q["runtime"]].add(q["settings"].get("build"))
    return builds


def key(book, machine, q):
    # A launch with several replies supplies both columns.
    cond = {k:v for k,v in q["conditions"].items() if k != "reply"}
    facts = read_lists.column_of(book, cond, q["runtime"], machine).facts
    return read_lists.row_id(machine, q["processor"], q["model"], q["task"], facts)


def merge(line, key, value, where):
    if isinstance(value, dict) and isinstance(line.get(key, {}), dict):
        into = line.setdefault(key, {})
        if where=="tasks" and value.get("family")=="native" and into:
            # A program that supplies its own tokens leaves the text empty.
            if not value["text"]: value = dict(value,text=into["text"])
            if not into["text"]: into["text"] = value["text"]
        for field, part in value.items():
            merge(into, field, part, f"{where} {key}")
    elif line.setdefault(key, value) != value or type(line[key]) is not type(value):
        raise ValueError(f"The plans disagree about {where} {key}.")


@dataclass
class Row:
    days: int
    cells: dict = field(default_factory=dict)
    trials: dict = field(default_factory=dict)
    tags: dict = field(default_factory=dict)

    def plan(self, trial=None, skip=()):
        items = self.trials[trial] if trial else self.cells
        if trial and len(self.tags[trial]) == 2 and (why := difference(items, self.tags[trial])):
            raise ValueError(why)
        lines, days, rows = {}, {}, []
        for doc, row in items.values():
            q, source = row["asked"], doc["lines"]
            if q["runtime"] in skip: continue
            for table, name in (("runtimes","runtime"), ("files","file"), ("models","model"), ("tasks","task")):
                k = q[name]
                for part in (table, table + "_at"):
                    if k in source.get(part, {}):
                        merge(lines.setdefault(part, {}), k, source[part][k], part)
            days.setdefault(q["runtime"], {})[q["release"]] = doc["days"][q["runtime"]][q["release"]]
            rows.append(dict(row, asked=q.copy(), id=f"r{len(rows)+1}", group="g1", launches=[]))
        if not rows: return
        run.order(rows, len(row["launches"]))
        lines.update(machine=source["machine"], facts=source["facts"])
        return dict(doc, lines=lines, days=days, rows=rows)


def plans(book, facts, host, rules, tags, say):
    """Use the runner's file choices, chip checks, defaults and grouping before joining rules."""
    def notice(text):
        if text not in say: say.append(text)
    local = run.machine_of(book, facts.get("machine",host))
    for rule in rules:
        when = rule["when"]
        names = [name for name in book["runtimes"] if name in tags and engines.matches(when, dict(runtime=name))]
        if not names: continue
        a = run.preview(runtime=names, when=when, notice=notice,
                        **{k:engines.choices(when[k]) for k in ("processor","model","task")})
        machine = local
        if "set" in rule:
            machine = dict(machine, defaults=[*machine.get("defaults", []), dict(set=rule["set"])])
        with redirect_stderr(io.StringIO()):
            try:
                _, doc = run.make_plan(a, facts, host, book, tags, machine)
            except run.SelectionError as exc:
                why = str(exc).splitlines()[0]
                if why not in say: notice(rule["id"] + " skipped: " + why)
                continue
        doc["lines"]["machine"] = local
        for r in doc["rows"]:
            tag = r["asked"]["release"]
            if tag is ... or engines.in_range(when, tag): yield rule, doc, r


def table(book, facts, host, rules, tags, say, places=None):
    rows, trials = {}, set()
    for rule, doc, r in plans(book, facts, host, rules, tags, say):
        q = r["asked"]
        name, tag, build = q["runtime"], q["release"], q["settings"].get("build")
        own = (name,build) in tags
        releases = tags[name] if places is None else places.get((name,q["processor"],build), {})
        if own: releases = tags[name,build]
        # A bad standard can hide the only trial without invalidating the list.
        if rule.get("trial") and (not releases or tag in releases): trials.add(name)
        if tag not in releases: continue
        base = tag == next(iter(releases))
        if not base and not rule.get("trial"): continue
        k = key(book, doc["machine"], q)
        row = rows.setdefault(k, Row(rule["days"]))
        if name not in row.tags or not own and len(row.tags[name])<2: row.tags[name] = releases
        cell = name, build, q["file"]
        if base:
            row.days = min(row.days, rule["days"])
            row.cells[cell] = doc, r
        if rule.get("trial") and not own and len(releases)==2 and releases==row.tags[name]:
            row.trials.setdefault(name, {})[cell, tag] = doc, r
    missing = {n for row in rows.values() for n,_,_ in row.cells}-trials
    if missing: raise ValueError("nights.jsonl: no trial row for "+", ".join(sorted(missing)))
    return {k:v for k,v in rows.items() if v.cells}


def difference(cells, tags):
    old, new = tags
    for cell in {cell for cell,_ in cells}:
        if (cell, old) not in cells or (cell, new) not in cells:
            return "The releases cannot use the same files and builds."
        before, after = (cells[cell,t][1]["asked"] for t in (old,new))
        if before.get("file_mark") != after.get("file_mark"):
            return "The two releases need different files."
        if dict(before, release=new) != after:
            return "The launch settings or environment variables differ between releases."


def review(book, group, dates, view, watch):
    """Keep refusals, but replace sittings that couldn't be compared."""
    import standard, week
    missed = defaultdict(set)
    for o in group:
        c = o["cause"]
        # Asked again after the page is made: the page of the night before can lack a sitting.
        count,why = standard.comparison(book,c["runtime"],c["old"],c["new"],[o],{},view,watch)
        o["gap"],o["exhausted"] = why if count is None else None,False
        if o["gap"]:
            days = missed[c["runtime"],c["old"],c["new"],c["row"]]
            days.add(dates[o["id"]])
            if len(days)>=week.TRIES: o["exhausted"] = True


def repeat(group, old, status, dates):
    """Keep the latest comparison for its second night unless it was given up."""
    import standard
    pair, passed = None, defaultdict(set)
    for o in reversed(group):
        c = o["cause"]
        if "row" not in c or not c["old"] or c["old"]!=old: continue
        if pair is None: pair = c["new"]
        if c["new"]!=pair: continue
        state = status(o)
        if o.get("exhausted") or state=="given_up" and c["row"] not in passed: return
        if state=="done":
            days = passed[c["row"]]
            if not o.get("gap"): days.add(dates[o["id"]])
    if passed and len(standard.common(passed))<2: return pair


def versions(book, host, name, builds, old, orders, today, dry, say, waiting, cache, entry=None, repeat=None):
    """First the standard (or last measured release), then at most one challenger."""
    import week, releases
    entry = entry or engines.on(book["runtimes"][name], host)
    source = entry.get("releases")
    key = lambda t: week.one(book,name,t)
    if not source and "version" not in entry: return {None:None}
    try:
        lookup = name,frozenset(builds)
        if lookup not in cache:
            cache[lookup] = week.published(entry,host,builds,book,dry,lambda why: say.append(f"{name}: {why}"))
        early = not source or isinstance(source, dict) and source.get("early")
        live = [r for r in cache[lookup] if r.there and (early or not r.early)]
        if host=="ios-arm64" or len(engines.packages(entry["programs"][host]))>1:
            live = [r for r in live if not releases.stopped(entry,dict(old=None,new=r.name),host)]
        gone = next((r.name for r in cache[lookup] if old and not r.there and key(r.name)==key(old)),None)
        if old and (gone or not live) and all(releases.is_here(engines.on(entry,host,b),gone or old,host) for b in builds):
            if not live: return {old:None}      # what is installed here can be measured without its archive
            gone = None
        if gone or not live:
            why = f"{old} has no files" if live else "no release has files"
            waiting.append(dict(what=name,why=f"{why} for {host}"))
            return {}
        rank = lambda r: week.release_order(book,name,r) or []
        top = next((r for r in live if r.name==repeat),max(live,key=rank))
        old = old if old and source else top.name
        prev = next((r for r in live if key(r.name)==key(old)),None)
        if prev: old = prev.name
        day = lambda r: getattr(r,"display_day",None) or r.day
        tags = {old: day(prev) if prev else None}
        if not source or key(old)==key(top.name): return tags
        before = rank(prev) if prev else list(week.place(book,name,old))
        if not before or rank(top)<=before:
            say.append(f"{name}: cannot confirm that {top.name} follows {old}")
            return tags
        starts = {}
        for o in orders:
            c = o["cause"]
            if c["old"]: starts.setdefault(c["new"], evening(o))
        new = top.name
        if starts and new!=repeat:
            recent = max(starts,key=starts.get)
            if (today-starts[recent]).days < entry.get("every",0) and key(new)!=key(recent):
                say.append(f"{name} {new} waits between trials")
                if key(recent)==key(old): return tags
                if not any(key(o["cause"]["old"])==key(old) and o["cause"]["new"]==recent for o in orders): return tags
                new = recent
        tags[new] = day(top) if new==top.name else None
        return tags
    except Exception as exc:
        waiting.append(dict(what=name,why=str(exc) or "release check timed out"))
        # A local program cannot borrow a release from an earlier run.
        return {old:None} if source else {}


def evening(doc):
    import standard
    from plan import plan
    return standard.night(plan._made(doc))


def label(w):
    q = w["rows"][0]["asked"]
    return f"{q['model']} {q['processor']} {q['task']} {q['conditions'].get('bits','?')} bit"


def current(row,o):
    c = o["cause"]
    if c["old"]:
        return list(row.tags.get(c["runtime"],()))==[c["old"],c["new"]]
    saved = {(q["runtime"],q["settings"].get("build"),q["release"]) for q in (r["asked"] for r in o["wanted"]["rows"])}
    return saved<={(n,b,r["asked"]["release"]) for (n,b,_),(_,r) in row.cells.items()}


def due(rows, orders, status, dates, latest, today, saved, failed, waiting):
    """Keep the repeat of a comparison on its original files and settings."""
    import standard
    opened, trials, stopped, busy = [], defaultdict(list), {}, set()
    for o in orders:
        c, state = o["cause"], status(o)
        k = c.get("row")
        if k is not None and (k not in rows or state!="done" and not current(rows[k],o)): continue
        job = (k,c["runtime"],c["old"],c["new"]) if c["old"] else k
        if state=="open":
            opened.append(("open",k,None,o))
            busy.add(job)
        elif k in rows:
            if state=="given_up":
                if (today-dates.get(o["id"],evening(o))).days < rows[k].days: stopped[job] = o
            elif c["old"]:
                trials[job].append(o)
    new, tests, rest, expected, complete = [], [], [], defaultdict(dict), set()
    for k,row in rows.items():
        for name in row.trials:
            tags = row.tags[name]
            if len(tags)==2:
                done = trials[(k,name,*tags)]
                expected[id(tags)][k] = {dates[o["id"]] for o in done if not o.get("gap")}
                if any(o.get("exhausted") for o in done): complete.add(id(tags))
    complete.update(scope for scope,days in expected.items() if len(standard.common(days))>=2)
    for k,row in rows.items():
        if k in busy: continue
        if k in stopped:
            failed.append(dict(what=label(stopped[k]["wanted"]),why="failed, waiting for its next turn"))
            continue
        if k not in latest:
            new.append(("new",k,None,None))
            continue
        age = (today-latest[k]).days / row.days
        if age >= .7: rest.append((age,("age",k,None,None)))
        tags = row.tags
        for name, cells in row.trials.items():
            if len(tags[name])<2 or id(tags[name]) in complete: continue
            old, new_tag = tags[name]
            job = k,name,old,new_tag
            if job in busy: continue
            if job in stopped:
                failed.append(dict(what=stopped[job]["why"],why="failed, waiting for its next turn"))
                continue
            done = trials[job]
            if any(dates[o["id"]]>=today for o in done): continue
            if not done and (why := difference(cells,tags[name])):
                waiting.append(dict(what=name+" "+label(row.plan()),why=why))
                continue
            tests.append(("trial",k,name,done[0] if done else None))
    jobs = new+tests+[job for _,job in sorted(rest,key=lambda item:-item[0])]
    queue = saved.get("queue",[]) if isinstance(saved,dict) else [saved]
    for held in queue:
        if not held: continue
        for i,job in enumerate(jobs):
            if held==list(job[1:3]):
                jobs.pop(i)
                opened.append(("held",*job[1:]))
                break
    return opened+jobs, expected, sum(age>1 for age,_ in rest)


def room(doc, a):
    """Count uncached files once, including companions and unfinished downloads."""
    import fetch, releases, week
    dry = a.dry_run
    files, sizes, details = {}, {}, {}
    for f in doc["lines"]["files"].values():
        if dry:
            for item in fetch._entries(f).values():
                path,url = fetch._locate(item,{})
                if url: files[path] = url, item.get("bytes")
        else: files.update(fetch.needed(f,details))
    if not dry:
        host = doc["platform"]
        for r in doc["rows"]:
            q = r["asked"]
            e = engines.on(doc["lines"]["runtimes"][q["runtime"]],host,q["settings"].get("build"))
            week.build_time(a,e,host,q["release"])
            files.update(releases.needed(e,q["release"],host))
    size = sum(run.costs(files,sizes,float("inf") if dry else run.DOWNLOAD).values())
    if size:
        root = fetch._root().resolve()
        folder = next(p for p in (root,*root.parents) if p.is_dir())
        fetch._room(folder/"downloads",size)


def prepare(w):
    """Pin only the selected files. The saved order must name the same bytes as its sitting."""
    import fetch, week
    for r in w["rows"]:
        q = r["asked"]
        f = w["lines"]["files"][q["file"]]
        if not (q["file_mark"] or "").startswith("sha256:") or f.get("mark_of"):
            q["file_mark"] = fetch.mark_of(fetch.fetch(f)["file"])
        entry = engines.on(w["lines"]["runtimes"][q["runtime"]],w["platform"],q["settings"].get("build"))
        if not engines.COMES.intersection(entry["programs"][w["platform"]]):
            q["program_mark"] = week.own_mark(entry,w["platform"])
    return run.for_others(w)


def follow(a, book, facts, host, rules, jobs, orders, status, dates, latest, times, saved, start, ans, say):
    """Plan all the releases together, then judge each standard on its own trial rows."""
    import releases, standard, week
    today = standard.night(a.start)
    valid = {(name,cpu) for name,_,_,cpus in jobs for cpu in cpus or [None]}
    def allowed(o):
        # A saved sitting can also contain a program whose standard is now broken.
        return all((q["runtime"],None) in valid or (q["runtime"],q["processor"]) in valid
                   for q in (r["asked"] for r in o["wanted"]["rows"] if r["id"] not in o["wanted"]["base"]))
    previous = sorted((o for _,group,_,_ in jobs for o in group if allowed(o)),key=lambda o:week.stamp(o["made"]))
    trials = [o for o in previous if o["cause"]["old"] and "row" in o["cause"] and status(o)=="done"]
    if trials:
        try: view, watch = (week.read(a.page/name) for name in ("view.json","watch.json"))
        except (OSError,ValueError): pass      # a page that is missing or cut is made anew after this night, and judged then
        else: review(book,trials,dates,view,watch)
    last, cache, places, tags, scopes = {}, {}, {}, {}, []
    for o in previous:
        c = o["cause"]
        if c["old"] and "row" in c or status(o)!="done": continue
        when = dates[o["id"]],week.stamp(o["made"])
        for r in o["wanted"]["rows"]:
            q = r["asked"]
            if r["id"] in o["wanted"]["base"] or c["old"] and q["release"]!=c["new"]: continue
            place = q["runtime"],q["processor"],q["settings"].get("build")
            if place not in last or when>last[place][0]: last[place] = when,q["release"]
    builds = programs(book,rules,host,facts,say)
    with releases.one_run():     # every build of an engine asks the same publisher
        for name,group,line,cpus in jobs:
            if name not in builds: continue
            entry = engines.on(book["runtimes"][name],host)
            spec = entry["programs"][host]
            if "built_from" in spec and (why := releases.cannot_build(spec)):      # the other programs of its rows are measured without it
                ans["waiting"].append(dict(what=name,why=why))
                continue
            ways = [(p,b) for p,b in engines.ways(entry,host) if b in builds[name] and (not cpus or p in cpus)]
            tags.setdefault(name,{})
            pairs = {}
            for build in dict.fromkeys(b for p,b in ways):
                processors = [p for p,b in ways if b==build]
                old = line["release"] if line else max(last.get((name,p,build),((),None)) for p in processors)[1]
                (_,teller), = run.tellers(entry,host,[build])
                choices = versions(book,host,name,{build},old,orders[name],today,a.dry_run,say,ans["waiting"],cache,teller,
                                   repeat(group,old,status,dates))
                if "releases" not in teller:
                    tags[name,build] = choices
                    continue
                if None in choices and len(builds[name])>1: continue
                tags[name].update(choices)
                if len(choices)==2: choices = pairs.setdefault(tuple(choices),choices)
                for cpu in processors: places[name,cpu,build] = choices
            scopes.extend((name,line,cpus,choices) for choices in pairs.values())
    rows = table(book,facts,host,rules,tags,say,places)
    oldest = {k:min(latest[k,n] for n,_,_ in row.cells) for k,row in rows.items()
              if all((k,n) in latest for n,_,_ in row.cells)}
    state = week.read(saved) if single(saved).exists() else {}
    if isinstance(state,list): state = dict(queue=[state])
    pending,expected,late = due(rows,previous,status,dates,oldest,today,state,ans["given_up"],ans["waiting"])
    schedule(a,book,host,rows,pending,late,times,saved,start,ans,state.get("windows",{}),latest)
    comparisons = []
    for name,line,cpus,choices in scopes:
        keys = expected[id(choices)].keys()
        if not keys: continue
        old,new = choices
        group = [o for o in orders[name] if o["cause"].get("row") in keys and
                 (o["cause"]["old"],o["cause"]["new"])==(old,new) and status(o)=="done" and
                 (not line or evening(o).isoformat()>=line.get("since",""))]
        if missing := keys-{o["cause"]["row"] for o in group}:
            if lost := next((o for o in group if o.get("exhausted")),None):
                rest = ", ".join(sorted(label(rows[k].plan()) for k in missing))
                ans["given_up"].append(dict(what=lost["why"],why=f'{week.TRIES} nights: {lost["gap"]}. Not measured: {rest}'))
            continue
        if line:
            comparisons.append((name,group,line,cpus))
        else:
            machine = group[0]["wanted"]["machine"]
            if machine not in book["machines"]: machine = "kind:"+run.KINDS[host.split("-")[0]]
            line = dict(runtime=name,machine=machine,release=old)
            entry = book["runtimes"][name]
            if entry.get("counted_apart"):
                line["program"] = engines.counted_by(entry,entry["programs"][host]) or name
            for cpu in cpus or [None]:
                part = [o for o in group if not cpu or o["wanted"]["rows"][0]["asked"]["processor"]==cpu]
                if part: comparisons.append((name,part,dict(line,processor=cpu) if cpu else line,None))
    return comparisons


class Window:
    def __init__(self,total):
        self.left, self.half, self.later = total, total/2, 0
        self.extra, self.age_waits, self.queue, self.back = None, False, [], []

    @property
    def held(self):
        return self.queue[0] if self.queue else None

    def order(self,jobs):
        # Hold the excess in list order until the due rows have had their turn.
        if any(j[0]=="age" for j in jobs): self.extra = []
        yield from jobs
        extra,self.extra = self.extra,None
        if extra:
            if self.age_waits: self.later,self.back = self.later+len(extra),extra
            else: yield from extra

    def fits(self,reason,k,name,cost,prior=None):
        if self.extra is not None and reason in ("trial","new") and cost>self.half:
            self.extra.append((reason,k,name,prior))
            return False
        if cost <= self.left: return True
        if reason=="age": self.age_waits = True
        if not self.queue and reason!="open":
            self.queue.append([k,name])
            if reason=="age" and self.extra: self.queue.append(list(self.extra[0][1:3]))
        self.later += 1
        return False

    def take(self,reason,cost):
        self.left -= cost
        if reason in ("trial","new"): self.half -= cost


def schedule(a, book, host, rows, jobs, late, times, saved, start, ans, windows=None, latest=None):
    import standard, week
    waiting = ans["waiting"]
    total = max(0,(a.end-a.start).total_seconds())
    today = standard.night(a.start)
    latest = dict(latest or {})
    windows = {d:w for d,w in (windows or {}).items() if today.toordinal()-int(d)<7}
    tonight = windows.setdefault(str(today.toordinal()),dict(seconds=0,late=[]))
    scheduled = (a.end-a.start.replace(second=0,microsecond=0)).total_seconds()
    tonight["seconds"] = max(scheduled,tonight["seconds"])
    longest = max(w["seconds"] for w in windows.values())
    window, measured, first = Window(total), False, []
    failed, spare = set(), []
    def turns():
        yield from window.order(jobs)
        # Nothing was measured. First the rows held back that fit, then those that may need less than their guess.
        for kept in (window.back,spare):
            for job in kept:
                if measured:
                    if job[0]=="open": waiting.append(dict(what=label(job[3]["wanted"]),why="too late today"))
                    elif not window.queue: window.queue.append(list(job[1:3]))
                    continue
                window.later -= 1
                window.queue = [held for held in window.queue if held!=list(job[1:3])]
                yield job
    count = Counter(job[0] for job in jobs)
    cost = lambda w,minimum=False: sum(week.cost(w,r,times,minimum) for r in w["rows"])
    need = sum(cost(row.plan())/row.days for row in rows.values()) / max(1,total)
    summary = a.summary = [f"{len(rows)} rows need {need:.0%} of the night" + (". The list is long" if need>.6 else ""),
               f"Due: {count['open']} open, {count['held']} held, {count['new']} new, {count['trial']} trial, {count['age']} by age ({late} late)"]
    for job in turns():
        reason,k,name,prior = job
        if name and latest.get((k,name))==today: continue
        if prior: w = prior["wanted"]
        else:
            row = rows[k]
            fresh = {n for n,_,_ in row.cells if (k,n) in latest and (today-latest[k,n]).days/row.days < .7}
            # After a failed trial, keep the full comparison if no other row is waiting.
            if k in failed and all(job[1]==k for job in jobs): fresh.clear()
            w = row.plan(name,() if name else fresh)
            if not w: continue
        tags = rows[k].tags if reason!="open" else {}
        title = label(w) + (" "+name+" "+" to ".join(tags[name]) if name else "")
        if not prior and any(None in tags[n] and {"releases","version"} & engines.on(book["runtimes"][n],host).keys()
                             for n in (r["asked"]["runtime"] for r in w["rows"])): continue
        seconds = cost(w)
        began = week.now()
        left = (a.end-began).total_seconds()
        window.left = min(window.left,left) if a.dry_run else left      # what a sitting really took, not what was expected
        if reason=="open" and any(prior["id"] in day["late"] for day in windows.values()):
            waiting.append(dict(what=title,why="ran out of time, will try again after seven nights"))
            continue
        again = any(job is other for other in spare)
        timing = seconds>total or again
        if timing and (minimum := cost(w,minimum=True))>=total:
            waiting.append(dict(what=title,why=f"fits no night, needs {seconds:.0f}s"))
            continue
        if timing:
            if scheduled+60<longest:
                waiting.append(dict(what=title,why="waiting for the longest window to time it"))
                continue
            if again and minimum<window.left: seconds = window.left
        if not window.fits(reason,k,name,seconds,prior):
            if not (again or measured) and (window.extra or [None])[-1]!=job: spare.append(job)
            elif reason=="open": waiting.append(dict(what=title,why="too late today"))
            continue
        try:
            if prior:
                doc = json.loads(json.dumps(w))
                run.find_again(doc,book)
            else: doc = w
            room(doc,a)
            if reason=="open": o = prior
            else:
                if not prior and not a.dry_run:
                    with week.ExitStack() as hold:
                        week.machine(hold,a.on)
                        w = prepare(w)
                q = w["rows"][0]["asked"]
                runtime = name or q["runtime"]
                old,new = tags[name] if name else (None,q.get("program_mark") or q["release"] or "local")
                cause = dict(runtime=runtime,new=new,old=old,rank=list(week.place(book,runtime,new)),row=k)
                if prior: cause["again"] = []
                o = week.order(cause,title,w,[]) if not a.dry_run else None
            if len(first)<3: first.append(title)
            # A download can take the time that a row had. Then it waits for the next night, and the rows behind it have their turn.
            if o: o["timing"] = timing
            if a.dry_run or start(o,reason=="open"):
                measured = True
                for r in w["rows"]: latest[k,r["asked"]["runtime"]] = today
            else:
                failed.add(k)
                if timing and "left" in o and o["left"]+60>=total and week.now()>=a.end:      # without "left" nothing was started
                    tonight["late"].append(o["id"])
        except week.Busy: raise
        except (ValueError,OSError,RuntimeError) as exc:
            waiting.append(dict(what=title,why=str(exc)))
            continue
        window.take(reason,seconds if a.dry_run else (week.now()-began).total_seconds())
    if first: summary.append("First: "+", ".join(first))
    if window.later:
        next_up = " Next: "+label(rows[window.held[0]].plan()) if window.held else ""
        summary.append(f"{window.later} wait for more time."+next_up)
    elif window.left>0 and not waiting and not ans["given_up"] and not count["open"] and count["age"]+count["new"]<len(rows): summary.append("Finished early. No other row has reached 70% of its days.")
    if not a.dry_run:
        replace_note(saved,json.dumps(dict(queue=window.queue,windows=windows)))
