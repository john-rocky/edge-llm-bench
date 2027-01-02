"""One sitting per table row. Only a trial separates a runtime from its neighbours."""
import io, json, os, sys, tempfile
from collections import Counter, defaultdict
from contextlib import redirect_stderr
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import product, zip_longest
from pathlib import Path
import add, engines, read_lists, run, standard
from places import replace_note, single

SPLIT = 14      # nights after which a comparison that is not through gives way to a newer release


def here(book, facts, host):
    machine = run.machine_of(book, facts.get("machine", host))
    kind = machine.get("kind") or run.KINDS[host.split("-")[0]]
    rules = [r for r in book["nights"].values() if machine["id"] not in r.get("except_machines", ())
             and {machine["id"], "kind:" + kind}.intersection(engines.choices(r["machine"]))]
    return machine, rules


def programs(book, rules, host, facts=None, say=None, report=None, skip=()):
    """Defer defaults that depend on a release until the publishers answer."""
    tags = {name:{...:None} for name,e in book["runtimes"].items()
            if host in e.get("programs", {}) and not e.get("runner") and name not in skip}
    builds = defaultdict(set)
    for _, _, row in plans(book, facts or {}, host, rules, tags, say if say is not None else [], report=report):
        q = row["asked"]
        builds[q["runtime"]].add((q["processor"],q["settings"].get("build")))
    return builds


def separate(rules, q):
    """Does this file have its own turn instead of joining the shared sitting?"""
    for rule in rules:
        when = rule["when"]
        if "file" not in when or q["file"] not in engines.choices(when["file"]): continue
        if engines.matches(when, dict(q, bits=q["conditions"].get("bits"), build=q["settings"].get("build"))):
            if q["release"] is ... or engines.in_range(when, q["release"]): return True
    return False


def key(book, machine, q, rules=()):
    # A launch with several replies supplies both columns.
    cond = {k:v for k,v in q["conditions"].items() if k != "reply"}
    facts = read_lists.column_of(book, cond, q["runtime"], machine).facts
    if separate(rules, q): facts = dict(facts, file=q["file"])
    return read_lists.row_id(machine, q["processor"], q["model"], q["task"], facts)


@dataclass
class Row:
    days: int
    cells: dict = field(default_factory=dict)
    trials: dict = field(default_factory=dict)
    tags: dict = field(default_factory=dict)
    guests: set = field(default_factory=set)        # cells of files that stand beside the one that goes first, by `beside_on`
    shared: str = None
    after_failure: list = field(default_factory=list)
    added: bool = False        # the line of a model that add.py wrote
    unread: dict = field(default_factory=dict)      # cells that the row is without for now, because their program cannot load the file

    def pair(self, slot):
        return slot if isinstance(slot,tuple) else (slot,*self.tags[slot])

    def plan(self, trial=None, skip=()):
        items = self.trials[trial] if trial else self.cells
        if trial and len(self.tags[trial]) == 2 and (why := difference(items, self.tags[trial])):
            raise ValueError(why)
        lines, days, rows = {}, {}, []
        for doc, row in items.values():
            q, source = row["asked"], doc["lines"]
            if skip and (q["runtime"],build_of(doc,q)) in skip: continue
            for table, name in (("runtimes","runtime"), ("files","file"), ("models","model"), ("tasks","task")):
                k = q[name]
                for part in (table, table + "_at"):
                    if k in source.get(part, {}):
                        value = source[part][k]
                        if part == "runtimes" and "by_file" in value:
                            value = engines.for_plan(value, [source["files"][q["file"]]])
                        engines.merge(lines.setdefault(part, {}), k, value, part)
            days.setdefault(q["runtime"], {})[q["release"]] = doc["days"][q["runtime"]][q["release"]]
            rows.append(dict(row, asked=q.copy(), id=f"r{len(rows)+1}", group="g1", launches=[]))
        if not rows: return
        run.order(rows, len(row["launches"]))
        lines.update(machine=source["machine"], facts=source["facts"])
        return dict(doc, lines=lines, days=days, rows=rows)


def unplanned(book, host, machine, rule, names, tags, rows, reasons, gaps, report=None, rules=(), large=()):
    """A rule can ask for several rows even when the runner can make only one. Nobody waits for a file that is too large for this machine."""
    when = rule["when"]
    kind = machine.get("kind") or run.KINDS[host.split("-")[0]]
    planned = defaultdict(set)
    for r in rows:
        q = r["asked"]
        planned[q["runtime"],q["release"],q["processor"],q["task"]].add(q["file"])
    for name in names:
        entry = engines.on(book["runtimes"][name],host)
        processors = {p for p,b in engines.ways(entry,host) if engines.matches(when,dict(processor=p,build=b))
                      and run.on_this_chip(entry,host,b,p,machine.get("chip"))[0]}
        for cpu,model,bits in product(processors,engines.choices(when["model"]),engines.choices(when.get("bits"))):
            files = [f for f in book["files"].values() if f["model"]==model and engines.accepts(entry,f,host)
                     and not f.get("helper") and (not bits or f.get("facts",{}).get("bits")==bits)]
            if "file" in when:
                named = set(engines.choices(when["file"]))
                wanted = named.intersection(f["id"] for f in files)
                if report: wanted.update(named-book["files"].keys())
            else:
                wanted = run.first_of_each(files,machine["id"],kind,cpu,name,listed=True)
                wanted = {i for i in wanted if not read_lists.stands_beside(book["files"][i],machine["id"],kind,cpu,name)} or wanted
            if not wanted and "runtime" not in when: continue
            for tag,task in product(tags[name],engines.choices(when["task"])):
                if tag is not ... and not engines.in_range(when,tag): continue
                missing = wanted-planned[name,tag,cpu,task]
                if missing and "file" not in when:
                    q = dict(runtime=name,processor=cpu,model=model,task=task,release=tag,conditions=dict(bits=bits),settings={})
                    missing = {f for f in missing if not separate(rules,dict(q,file=f))}
                if wanted and not missing: continue
                why = next((s for k in (task,*sorted(missing),model,name) for s in reasons if k in s),
                           "no matching file or program")
                what = f"{rule['id']} {model} {cpu} {task} {bits or '?'} bit"
                if gaps is not None: gaps[name,tag,cpu,bool(wanted)].add(f"{what}: {why}")
                missing = {f for f in missing if (cpu,f) not in large}
                if report and missing:
                    if book["tasks"].get(task,{}).get("family")=="native" and not entry.get("native"): continue
                    report(name,cpu,task,missing,rule["days"],what,why)


def within(limit, doc, mine, notice):
    """A row of the page (model, width, processor) goes only when its smallest file of a known size is above the limit."""
    if not limit: return doc["rows"]
    def row(r): return r["asked"]["model"], r["asked"]["conditions"]["bits"], r["asked"]["processor"]
    sizes = defaultdict(list)
    for r in doc["rows"]:
        if mine(r["asked"]) and (size := add.file_size(doc["lines"]["files"][r["asked"]["file"]])): sizes[row(r)].append(size)
    gone = {k: min(v) for k, v in sizes.items() if min(v) > limit}
    for (model, bits, cpu), size in gone.items():
        text = f"Skipping {model} {bits} bit on {cpu} (smallest file {size} bytes, limit {limit} bytes)."
        notice(text)
        print(text, file=sys.stderr)
    return [r for r in doc["rows"] if row(r) not in gone]


def plans(book, facts, host, rules, tags, say, catalogs=None, gaps=None, report=None, apart=None):
    """Use the runner's file choices, chip checks, defaults and grouping before joining rules."""
    def notice(text):
        if text not in say: say.append(text)
    local = run.machine_of(book, facts.get("machine",host))
    for rule in rules:
        when = rule["when"]
        names = [name for name in book["runtimes"] if name in tags and engines.matches(when, dict(runtime=name))]
        if not names: continue
        def mine(q):
            return ("file" in when or not separate(rules, q)) and (q["release"] is ... or engines.in_range(when, q["release"]))
        a = run.preview(runtime=names, when=when, notice=notice, file=engines.choices(when.get("file", [])),
                        **{k:engines.choices(when[k]) for k in ("processor","model","task")})
        machine = local
        if "set" in rule:
            machine = dict(machine, defaults=[*machine.get("defaults", []), dict(set=rule["set"])])
        with redirect_stderr(io.StringIO()) as messages:
            try:
                _, doc = run.make_plan(a, facts, host, book, tags, machine, catalogs)
            except run.SelectionError as exc:
                why = str(exc).splitlines()[0]
                if why not in say: notice(rule["id"] + " skipped: " + why)
                print(exc,file=messages)
                doc = None
            large = set()
            if doc and local["id"] not in engines.choices(rule.get("machine", "*")):
                found, doc["rows"] = doc["rows"], within(local.get("max_file_bytes"), doc, mine, notice)
                large = {id(r) for r in found} - {id(r) for r in doc["rows"]}
                large = {(r["asked"]["processor"],r["asked"]["file"]) for r in found if id(r) in large}
        if (gaps is not None and rule.get("trial")) or (report and messages.tell()):
            machine = dict(local,chip=local.get("chip") or facts.get("chip"))
            unplanned(book,host,machine,rule,names,tags,doc["rows"] if doc else [],messages.getvalue().splitlines(),gaps,report,rules,large)
        if not doc: continue
        doc["lines"]["machine"] = local
        for r in doc["rows"]:
            if mine(r["asked"]): yield rule, doc, r
            elif apart is not None and rule.get("trial") and (r["asked"]["release"] is ... or engines.in_range(when, r["asked"]["release"])):
                apart.add(r["asked"]["runtime"])


def fastest(book,view,cell,name):
    """Follow the page's choice of Decode speed, including which program supplied it."""
    import week
    try:
        i = cell["show"]["fastest"]["decode_tps"]
        n = view["numbers"][str(i)]
        if i not in cell["all"] or not week.belongs(book,name,n["runtime"],[n]): return
        f = book.file_of(n["file"]["mark"])
        if f and f == book["files"].get(f["id"]): return f
    except (KeyError,TypeError):
        return


def table(book, facts, host, rules, tags, say, places=None, needed=None, catalogs=None, omitted=None, gaps=None, view=None):
    rows, trials, apart = {}, set(), set()
    page = {r["id"]:r["cells"] for r in view["rows"]} if view else {}
    for rule, doc, r in plans(book, facts, host, rules, tags, say, catalogs, gaps, apart=apart):
        q = r["asked"]
        name, tag, build = q["runtime"], q["release"], build_of(doc,q)
        own = (name,build) in tags
        releases = tags[name] if places is None else places.get((name,q["processor"],build), {})
        if own: releases = tags[name,build]
        # A missing archive still counts. For a challenger, first check for a row of the standard below.
        if needed is not None and rule.get("trial") and not own and (len(releases)!=2 or tag!=next(reversed(releases))):
            needed[name,tag].add((q["processor"],build))
        # A bad standard can hide the only trial without invalidating the list.
        if rule.get("trial") and (not releases or tag in releases): trials.add(name)
        if tag not in releases: continue
        base = tag == next(iter(releases))
        if not base and not rule.get("trial"): continue
        k = key(book, doc["machine"], q, (rule,))
        row = rows.setdefault(k, Row(rule["days"]))
        row.added |= rule["id"].startswith("new-")
        if "file" in rule["when"]: row.shared = key(book,doc["machine"],q)
        if name not in row.tags or not own and len(row.tags[name])<2: row.tags[name] = releases
        cell = name, build, q["file"]
        where = doc["lines"]["machine"]
        if read_lists.stands_beside(book["files"].get(q["file"],{}),doc["machine"],where.get("kind") or run.KINDS[host.split("-")[0]],q["processor"],name):
            row.guests.add(cell)
        if base:
            row.days = min(row.days, rule["days"])
            row.cells[cell] = doc, r
        if rule.get("trial") and not own and len(releases)==2:
            slot = name if len(tags[name])==2 else (name,*releases)
            row.tags[slot] = releases
            items = row.trials.setdefault(slot, {})
            items[cell,tag] = doc, r
            if k not in page or "file" in rule["when"]: continue
            f = fastest(book,view,page[k].get(engines.runtime_of(book,name)),name)
            if not f or f["model"]!=q["model"] or ((name,build,f["id"]),tag) in items: continue
            kind = doc["lines"]["machine"].get("kind") or run.KINDS[host.split("-")[0]]
            if not run.file_fits(f,doc["machine"],kind,q["processor"],name) or separate(rules,dict(q,file=f["id"])): continue
            # Replan the extra file under the same rule, for this comparison alone.
            when = dict(rule["when"],file=f["id"],runtime=name,processor=q["processor"],task=q["task"])
            for _,w,x in plans(book,facts,host,[dict(rule,when=when)],{name:{tag:releases[tag]}},[],catalogs):
                other = x["asked"]
                if build_of(w,other)==build and key(book,w["machine"],other)==k:
                    items[(name,build,f["id"]),tag] = w,x
    # A release waits for no file that stands beside another one, not even for the page's fastest.
    for k,row in rows.items():
        row.guests = {c for c in row.guests if any(o[:2]==c[:2] and o not in row.guests for o in row.cells)}
        for items in row.trials.values():
            for cell,tag in [i for i in items if i[0] in row.guests]: del items[cell,tag]
            items.update(zip(items,run.common_replies(items.values())))
    # A listed file may be unreadable. A rule with no matching file in the list is still invalid on its own.
    trials.update(n for n,_,_,listed in gaps or () if listed)
    missing = {n for row in rows.values() for n,_,_ in row.cells}-trials
    for name in sorted(missing):
        # An ONNX file says which program can read it, so a slip in one line can take the trial away. So can a turn of its own. The other rows stay.
        # A rule from before an optional program need not name it.
        if "onnx" in book["runtimes"][name]["kinds"] or book["runtimes"][name].get("optional") or name in apart:
            missing.remove(name)
            why = f"{name}: no trial row, so its release stays"
            if name in apart: why += ". The file of its trial has a turn of its own"
            if why not in say: say.append(why)
    if missing: raise ValueError("nights.jsonl: no trial row for "+", ".join(sorted(missing)))
    for row in rows.values():
        for trial,items in list(row.trials.items()):
            name,old,new = row.pair(trial)
            if any(tag==old for _,tag in items):
                if needed is not None:
                    for ((_,build,_),tag),(_,r) in items.items():
                        if tag==new: needed[name,new].add((r["asked"]["processor"],build))
                continue
            # A row that starts with the challenger has no standard to run beside it.
            del row.trials[trial]
            if omitted is not None:
                for _,r in items.values():
                    q = r["asked"]
                    omitted[name,new,q["processor"]].add(label_of(q))
    return {k:v for k,v in rows.items() if v.cells}


def not_asked(q, night, days, why, tonight=False):
    """What the log says of a file that this release of a program cannot load, with the day from which it is asked again. Without days that is the turn of its row."""
    again = "on "+(night+timedelta(days=-(-days*7//10))).isoformat() if days else "at the next turn of its row"     # a row has its turn from 70% of its days on
    return dict(what=f"{q['model']} in {q['runtime']}",why=f"{'measured nothing' if tonight else 'not asked'}, {why} Asked again with the next release, or {again}",deferred=True)


def without_unread(rows, unread, today, omitted, waiting):
    """Leave out the files that a program could not load, until its next release or until the turn of their row comes again. Each is named every night.
    unread: {(program, release, file): (night, the sentence)}
    Gives {row: {file: what to say}} of the files whose day has come. The row has its turn later when another program of it was measured since."""
    said,come = {},defaultdict(dict)
    for k,row in list(rows.items()):
        for cell,(w,r) in list(row.cells.items()):
            q = r["asked"]
            night,why = unread.get((q["runtime"],q["release"],q["file"]),(None,None))
            if not night: continue
            # No release can be held against one that does not load the file, also on the night that asks it again.
            for trial,items in list(row.trials.items()):
                name,old,new = row.pair(trial)
                if name!=cell[0]: continue
                items.pop((cell,old),None); items.pop((cell,new),None)
                if not items:
                    del row.trials[trial]
                    omitted[name,new,q["processor"]].add(label_of(q))
            if (today-night).days*10 >= row.days*7:
                come[k][q["runtime"],q["release"],q["file"]] = not_asked(q,night,None,why)
                continue
            row.unread[cell] = row.cells.pop(cell)
            row.guests = {c for c in row.guests if any(o[:2]==c[:2] and o not in row.guests for o in row.cells)}
            key = q["model"],q["runtime"],q["release"],why
            said[key] = min(said.get(key,(row.days,q,night)),(row.days,q,night),key=lambda one: one[0])
        if not row.cells: del rows[k]
    for (*_,why),(days,q,night) in said.items():
        if (note := not_asked(q,night,days,why)) not in waiting: waiting.append(note)
    return come


def left_alone(book, rules, machine, view):
    """What the page shows side by side on one day while the nightly list measures a part of it. The next day with two of the others empties the column of the rest, and with one of them alone the row stays on its old day."""
    found = {}
    for row in (view or {}).get("rows",()):
        shown = {n:next(iter(c["show"]["day"].values()),None) for n,c in row["cells"].items() if "day" in c.get("show",{})} if row["machine"]==machine else {}
        for i in shown.values():
            q = view["numbers"].get(str(i),{}).get("conditions",{})
            here = {k:v for k,v in dict(model=row["model"],processor=row["processor"],task=row["task"],bits=q.get("bits")).items() if v is not None}
            fits = [r["when"] for r in rules if engines.matches(r["when"],here)]
            if not fits or any("runtime" not in w for w in fits): continue
            listed = {engines.runtime_of(book,n) for w in fits for n in engines.choices(w["runtime"])}
            if rest := shown.keys()-listed: found.setdefault(label_of(dict(here,conditions=dict(bits=here.get("bits")))),set()).update(rest)
    return [f"{what}: the page shows {' and '.join(sorted(rest))} on the same day as the rest, and the nightly list leaves it out" for what,rest in sorted(found.items())]


def unavailable(gaps,name,tags,cpus):
    return {why for (n,t,p,_),reasons in gaps.items() if n==name and t in tags and (not cpus or p in cpus)
            for why in reasons}


def selected_trials(book, name, group, host, facts, cpus, left_out):
    """Check a selection against the trials here, without the command line filters."""
    _,rules = here(book,facts,host)
    old,new = (group[0]["cause"][k] for k in ("old","new"))
    omitted,gaps = defaultdict(set),defaultdict(set)
    rows = table(book,facts,host,rules,{name:{old:None,new:None}},[],omitted=omitted,gaps=gaps)
    for (_,_,cpu),labels in omitted.items():
        if not cpus or cpu in cpus: left_out.update(labels)
    asked = {item for o in group for item in ordered(o["wanted"])}
    trials = set()
    missing = unavailable(gaps,name,(old,new),cpus)
    for k,row in rows.items():
        cells = row.trials.get(name,{})
        for (_,tag),(w,r) in cells.items():
            q = r["asked"]
            if cpus and q["processor"] not in cpus: continue
            trials.add(k)
            if (tag,launch(w,r)) not in asked: missing.add(label_of(q))
        if k in trials and (why := difference(cells,(old,new))): missing.add(why)
    return trials,sorted(missing)


def came(k, row, latest):
    """The programs of a row that have a new file beside one that was measured: their files run in turns, and the row waits for no age."""
    files = defaultdict(set)
    for n,b,f in row.cells: files[n,b].add((k,n,b,f) in latest)
    return {c[:2] for c in row.guests & row.cells.keys() if len(files[c[:2]])==2}


def without_idle(rows, orders, status, dates, scores, today, say):
    """A file beside another one that alone kept a sitting from being whole rests for four weeks. The others go on without it."""
    for o in orders:
        c = o["cause"]
        row = rows.get(c.get("row"))
        if c["old"] or not row or not row.guests or status(o)!="given_up" or (today-dates.get(o["id"],evening(o))).days>=28: continue
        good = {r for v in scores.values() if v.get("week")==o["id"] for r,s in v.get("rows",{}).items() if s.get("good")}
        cells = {r["id"]:(q["runtime"],build_of(o["wanted"],q),q["file"]) for r in o["wanted"]["rows"] for q in [r["asked"]]}
        bad = {cell for r,cell in cells.items() if r not in good}
        if bad and bad<=row.guests:
            for cell in bad & row.cells.keys():
                del row.cells[cell]
                say.append(f"{cell[2]} gave no number beside the other files and rests for four weeks: {label(o['wanted'])}")


def variant(entry, host, build):
    """The build, or None for the companion that comes with an Android release."""
    spec = engines.on(entry, host, build)["programs"][host]
    return engines.variant_settings(spec.get("program"), dict(build=build)).get("build")


def build_of(doc, q):
    return variant(doc["lines"]["runtimes"][q["runtime"]], doc["platform"], q["settings"].get("build"))


def launch(doc,r):
    """The runner's request, the inputs it uses and the way it starts a launch, apart from the release."""
    import fetch
    from plan import plan
    q,lines,host = r["asked"],doc["lines"],doc["platform"]
    cpu,settings = q["processor"],q["settings"]
    task = lines["tasks"][q["task"]]
    entry = engines.for_task(engines.on(lines["runtimes"][q["runtime"]],host,settings.get("build")),task)
    program = entry["programs"][host]
    f = lines["files"][q["file"]]
    # Saved plans shorten local paths and replace weak file marks with the digest of the bytes.
    def source(path): return Path(path).name if run.of_this_computer(path) else path
    # Programs that share a plan share the line of the model. Its chat template is an input only of the program that reads it.
    model = dict(lines.get("models",{}).get(q["model"]) or {})
    if not engines.chat_places(entry,cpu,settings,q.get("replies",1)): model.pop("chat",None)
    mark = q["file_mark"]
    if not (mark or "").startswith("sha256:") or f.get("mark_of") and mark==f.get("mark"):
        mark = fetch.content_of(f)
    conditions = q["conditions"]
    # A program without a setting for the context runs the same whatever length the plan names.
    if run.asked_context(entry,settings) is None: conditions = dict(conditions,context="usual")
    # A program of one's own gets its digest only when it runs, and a saved plan gives its path without the folder.
    asked = dict(q,release=None,program_mark=None,file_mark=mark,conditions=conditions,settings=engines.variant_settings(program.get("program"),settings))
    inputs = [source(f["from"]),f.get("revision"),f.get("kind"),f.get("mark_of"),f.get("folder_mark"),
              {k:source(v) for k,v in f.get("with",{}).items()},model,
              task.get("prompt_tokens"),task.get("says"),doc.get("rest"),source(program.get("program") or ""),
              None if "before" in settings else lines["machine"].get("before"),engines.arguments_for(entry,cpu),
              engines.environment(entry,program,cpu,settings),
              {k:engines.words_for(entry,k,v) for k,v in asked["settings"].items()},
              entry.get("replies",{}).get("add") if q.get("replies") else None,engines.start_asked(doc,q)]
    return plan._identity(dict(r,asked=asked)),json.dumps(inputs,sort_keys=True)


def ordered(doc):
    return {(r["asked"]["release"],launch(doc,r)) for r in doc["rows"] if r["id"] not in doc["base"]}


def selection(book,name,group,host,facts,cpus,overrides=(),by_model=False):
    """Replan the files of a selection with today's defaults."""
    rows = [r["asked"] for o in group for r in o["wanted"]["rows"] if r["id"] not in o["wanted"]["base"]]
    values = lambda k: list(dict.fromkeys(q[k] for q in rows))
    a = run.preview(runtime=[name],fact=overrides or [],processor=cpus or [],task=values("task"))
    if by_model:
        a.model,a.processor = values("model"),values("processor")
    else: a.file = values("file")
    with redirect_stderr(io.StringIO()):
        return run.make_plan(a,facts,host,book,{name:dict.fromkeys(values("release"))})[1]


def current_selection(book,host,facts,o,overrides):
    """Check a saved comparison before using it as a retry or counting its passes."""
    w,c = o["wanted"],o["cause"]
    if not c["old"] or "platform" not in w: return True
    # A model selection can gain a file. A partial download or a request from the watch names specific files.
    by_model = not (c.get("only") or c.get("without") or c.get("again"))
    try: today = selection(book,c["runtime"],[o],host,facts,[],overrides,by_model)
    except run.SelectionError: return False
    def files(doc): return {r["asked"]["file"] for r in doc["rows"] if r["id"] not in doc["base"]}
    return w.get("unit")==today.get("unit") and files(w)==files(today) and ordered(w)<=ordered(today)


def difference(cells, tags):
    old, new = tags
    for cell in {cell for cell,_ in cells}:
        if (cell, old) not in cells or (cell, new) not in cells:
            return "The releases cannot use the same files and builds."
        before,after = (cells[cell,t] for t in (old,new))
        if before[1]["asked"].get("file_mark") != after[1]["asked"].get("file_mark"):
            return "The two releases need different files."
        if launch(*before)!=launch(*after):
            return "The launch settings or environment variables differ between releases."


def exhausted(group,dates):
    """Two nights without comparable numbers give the next release its turn."""
    import week
    missed = defaultdict(set)
    for o in group:
        if o.get("gap"):
            days = missed[o["cause"]["row"]]
            days.add(dates[o["id"]])
            if len(days)>=week.TRIES: return o


def repeat(group, old, status, dates, key, review, scores=None):
    """Keep the current challenger until the trial finishes or gives way."""
    if not old: return
    tried,latest,pair = [],set(),None
    for o in reversed(group):
        c = o["cause"]
        if "row" not in c or key(c["old"])!=key(old): continue
        if not pair: pair = c["new"]
        if key(c["new"])!=key(pair): continue
        state = status(o)
        if state=="given_up" and c["row"] not in latest: return
        if state!="done": continue
        tried.append(o)
        latest.add(c["row"])
    if not tried or scores and standard.wrong_answer(tried,scores): return
    days = len({dates[o["id"]] for o in tried})
    if len(tried)>len(latest):
        review(pair,tried)
        # From here this release needs two more good runs, as many as a newer one.
        if exhausted(tried,dates) or any(o.get("beaten") for o in tried): return
    if days<SPLIT: return pair
    for o in tried: o["split"] = True


def versions(book, host, name, builds, old, orders, today, dry, say, waiting, cache, entry=None, repeat=None, together=(), catalogs=None):
    """First the standard (or last measured release), then at most one challenger."""
    import week, releases
    entry = entry or engines.on(book["runtimes"][name], host)
    source = entry.get("releases")
    key = lambda t: week.one(book,name,t)
    if not source and "version" not in entry: return {None:None}
    def published(some):
        lookup = name,frozenset(some)
        # Android asks for named releases only. Another standard of the same night can need others.
        named = {key(t) for t in (old,repeat) if t and releases.android_driver(entry["programs"][host])}
        if lookup not in cache or not named <= {key(r.name) for r in cache[lookup]}:
            cache[lookup] = (releases.installed_finals(entry,host) if entry.get("optional") else
                             week.published(entry,host,some,book,dry,lambda why: say.append(f"{name}: {why}"),(old,repeat)))
        return cache[lookup]
    def stopped(tag):
        for build in builds:
            if why := week.stopped(entry,host,build,tag): return why
    try:
        if old and (why := stopped(old)):
            waiting.append(dict(what=name,why=why))
            return {}
        known = published(builds)
        early = not source or isinstance(source, dict) and source.get("early")
        def usable(r):
            return r.there and (early or not r.early) and not stopped(r.name)
        if driver := releases.android_driver(entry["programs"][host]):
            installed = releases.android_installed(entry,host,book["packages"])
            for r in known:
                if r.there: break
                if r.why: say.append(f"{name}: {r.why}")
            if old and not any(r.there and key(r.name)==key(old) for r in known):
                # What is installed here can be measured without its archive.
                here = next((r for r in installed if key(r.name)==key(old)),None) or releases.requested(known,key(old))
                known = [*(r for r in known if key(r.name)!=key(old)),here]
            if catalogs is not None:      # a row takes the companion of its release from here, also of one that is only installed
                found = {r.name:r for r in catalogs.get(name,())}
                found.update((r.name,r) for r in known if r.there or r.name not in found)
                catalogs[name] = list(found.values())
        live = [r for r in known if usable(r)]
        if entry.get("optional"):
            if not live: return {}
            if old and not any(key(r.name)==key(old) for r in live): old = None
        for r in known:
            if r.there: break
            if r.state == "unbuilt":
                if not live:
                    waiting.append(dict(what=name,why=r.why))
                    return {}
                say.append(f"{name}: {r.why}")
                break
        if old and any(r.state=="unbuilt" and key(r.name)==key(old) for r in known): old = None
        if not old and not live and "python" in entry["programs"][host]:
            here = (releases.describe(t) for t in run.fetched(entry,host))
            live = [r for r in here if usable(r) and all(releases.is_here(engines.on(entry,host,b),r.name,host) for b in builds)]
        if driver:
            if live and not dry:
                aim = next((r for r in live if key(r.name)==key(repeat)),live[0])
                missing = next((r for r in live if (r is aim or key(r.name)==key(old)) and r.name not in {i.name for i in installed}),None)
                if missing:
                    try: driver.compiler(missing.name)
                    except ValueError as why:
                        waiting.append(dict(what=name,why=str(why)))
                        live = installed
                        if not live or old and not any(key(old)==key(r.name) for r in live): return {}
        gone = next((r.name for r in known if old and not r.there and key(r.name)==key(old)),None)
        if old and (gone or not live) and all(releases.is_here(engines.on(entry,host,b),gone or old,host) for b in builds):
            if not live: return {old:None}      # what is installed here can be measured without its archive
            gone = None
        if gone or not live:
            why = f"{old} has no files" if live else "no release has files"
            waiting.append(dict(what=name,why=f"{why} for {host}"))
            return {}
        rank = lambda r: week.release_order(book,name,r) or []
        old = old if old and source else max(live,key=rank).name
        prev = next((r for r in live if key(r.name)==key(old)),None)
        # A stopped standard still has its publisher's spelling in the build folder.
        if prev: old = prev.name
        else: old = next((r.name for r in known if key(r.name)==key(old)),old)
        day = lambda r: getattr(r,"display_day",None) or r.day
        tags = {old: day(prev) if prev else None}
        before = rank(prev) if prev else list(week.place(book,name,old))
        if len(together)>1:
            shared = set.intersection(*({r.name for r in published({b}) if r.there} for b in together))
            live = [r for r in live if r.name in shared and rank(r)>before] or live
        top = next((r for r in live if key(r.name)==key(repeat)),max(live,key=rank))
        if not source or key(old)==key(top.name): return tags
        if not before or rank(top)<=before:
            say.append(f"{name}: cannot confirm that {top.name} follows {old}")
            return tags
        starts, available = {}, {r.name for r in live}
        for o in orders:
            c = o["cause"]
            if len(together)>1 and c["new"]!=old and c["new"] not in available: continue
            # The days between trials do not hold back the release after one that gives way.
            if c["old"] and not o.get("beaten") and not week.withdrawn(book,name,c["new"]): starts.setdefault(c["new"], evening(o))
        new = top.name
        if starts and key(new)!=key(repeat):
            recent = max(starts,key=starts.get)
            if (today-starts[recent]).days < entry.get("every",0) and key(new)!=key(recent):
                say.append(f"{name} {new} waits between trials")
                if key(recent)==key(old): return tags
                if not any(key(o["cause"]["old"])==key(old) and o["cause"]["new"]==recent for o in orders): return tags
                top = next((r for r in live if key(r.name)==key(recent)),None)
                if not top: return tags
        tags[top.name] = day(top)
        return tags
    except releases.BadAnswer as exc:
        if not any(w["why"]==str(exc) for w in waiting):
            waiting.append(dict(what=name,why=str(exc)))
        return {}
    except Exception as exc:
        waiting.append(dict(what=name,why=str(exc) or "release check timed out"))
        if isinstance(exc, read_lists.BrokenList) or engines.android_driver(entry["programs"][host]):
            return next(({t:None} for t in ([old] if old else run.fetched(entry,host))
                         if t and all(releases.is_here(engines.on(entry,host,b),t,host) for b in builds)),{})
        # A local program cannot borrow a release from an earlier run.
        return {old:None} if source else {}


def evening(doc):
    from plan import plan
    return standard.night(plan._made(doc))


def parts(w):
    """The programs and builds that a plan asks for."""
    return {(r["asked"]["runtime"],build_of(w,r["asked"])) for r in w["rows"] if r["id"] not in w["base"]}


def turns(orders, status, latest, dates):
    """The last night on which each row was asked for with all its programs at once. Only then do its numbers stand side by side, so a
    comparison of one program's releases, a program timed alone and a later retry leave the turn of the row where it was."""
    known, out = defaultdict(set), {}
    for k,n,b in (key for key in latest if len(key)==3): known[k].add((n,b))
    for o in orders:
        c = o["cause"]
        # A sitting that used up its tries counts too. Otherwise a program that always fails would ask for its row every night.
        if "row" not in c or status(o) not in ({"done"} if c["old"] else {"done","given_up"}): continue
        if c.get("whole") or parts(o["wanted"])>=known[c["row"]]:
            when = dates.get(o["id"],evening(o))      # the night it was measured, which can be later than the night it was asked for
            out[c["row"]] = max(when,out.get(c["row"],when))
    return out


def label(w):
    return label_of(w["rows"][0]["asked"])


def label_of(q):
    return f"{q['model']} {q['processor']} {q['task']} {q['conditions'].get('bits','?')} bit"


def archive_row(w,r,entry,f,folder=None):
    """Use the replies the installed program can give, leaving the prediction alone."""
    q = r["asked"]
    engine,count = run.file_program(entry,f,q["release"],w["lines"]["machine"].get("replies"),w["platform"],folder)
    return r if engine is entry else run.with_replies(r,engine,count)


def current(row,o,given_up=False):
    """Whether an order holds what its row asks for today. One that was given up may also hold files that their program cannot load."""
    import releases
    c = o["cause"]
    def today(w,r):
        q,lines,host = r["asked"],w["lines"],w["platform"]
        entry,f = lines["runtimes"][q["runtime"]],lines["files"][q["file"]]
        if engines.file_rule(entry,f) and q["release"] and releases.is_here(entry,q["release"],host):
            folder = releases.slot(entry,q["release"],host)/"program"
            r = archive_row(w,r,entry,f,folder)
        return w,r
    def cells(items):
        try: live = [today(w,r) for w,r in items]
        except (OSError,ValueError): return set()
        return {(r["asked"]["release"],launch(w,r)) for w,r in run.common_replies(live)}
    saved = ordered(o["wanted"])
    if c["old"]:
        pair = c["runtime"],c["old"],c["new"]
        return saved==cells(row.trials.get(pair,row.trials.get(c["runtime"],{})).values())
    return saved<=cells([*row.cells.values(),*(row.unread.values() if given_up else ())])


def refused(o, scores):
    """Whether an order was given up for nothing but files that their program cannot load. Each of them waits for its own day, see without_unread."""
    left = [(r["id"],d["by"]) for r in o["wanted"]["rows"] if (d := o["debt"][r["group"]])["state"]!="done"]
    return not o["cause"]["old"] and bool(left) and all(k in scores.get(sid,{}).get("unread",()) for k,sid in left)


ADDED = 2      # so many models that add.py wrote share the half of a night that new rows have. The next ones follow when no row of these can run


def early(book, rows, orders, status, view, latest, today):
    """The rows that wait for the file in front of theirs: it has been measured here, but not with the release that they would take.
    The page shows the newest release, so it would show the slower file until the other one has its turn. One that had none for two
    turns of the slower file, as it cannot be fetched any more, is waited for no longer."""
    import week
    had = {(o["cause"]["row"],q["runtime"],week.one(book,q["runtime"],q["release"]))
           for o in orders if "row" in o["cause"] and status(o) in ("done","given_up") for q in (r["asked"] for r in o["wanted"]["rows"])}
    page = {r["id"]:r["cells"] for r in view["rows"]} if view else {}
    for k in {row.shared for row in rows.values()} & rows.keys() & page.keys():
        for name,_,file in rows[k].cells:
            for i in (page[k].get(engines.runtime_of(book,name)) or {}).get("all",()):
                n = view["numbers"][str(i)]
                f = book.file_of(n["file"].get("mark")) if week.belongs(book,name,n["runtime"],[n]) else None
                if f and f["id"]==file: had.add((k,name,week.one(book,name,n["release"])))
    def waits(row):
        both = {n for n,_,_ in row.cells} & {n for n,_,_ in rows[row.shared].cells}
        return any((row.shared,n,week.one(book,n,next(iter(row.tags[n])))) not in had for n in both)
    return {k for k,row in rows.items() if row.shared in rows and row.shared!=k and row.shared in latest and (today-latest[row.shared]).days<2*row.days and waits(row)}


def due(rows, orders, status, dates, latest, today, saved, failed, waiting, scope=id, scores=None, now=None, review=None, seen=(), behind=()):
    """Keep the repeat of a comparison on its original files and settings."""
    import standard
    opened, trials, stopped, busy = [], defaultdict(list), {}, set()
    for o in orders:
        c, state = o["cause"], status(o)
        k = c.get("row")
        if k is not None and (k not in rows or not current(rows[k],o,state=="given_up")): continue
        job = (k,c["runtime"],c["old"],c["new"]) if c["old"] else k
        if state=="open":
            opened.append(("open",k,None,o))
            busy.add(job)
        elif k in rows:
            if state=="given_up":
                if not (scores and refused(o,scores)) and (today-dates.get(o["id"],evening(o))).days < rows[k].days: stopped[job] = o
            elif c["old"]:
                trials[job].append(o)
    new, tests, rest, expected = [], [], [], defaultdict(dict)
    for k,row in rows.items():
        for name in row.trials:
            tags = row.tags[name]
            if len(tags)==2:
                done = trials[(k,*row.pair(name))]
                expected[scope(tags)][k,next(iter(tags))] = done
    complete = set()
    for s,jobs in expected.items():
        group = [o for done in jobs.values() for o in done]
        if scores and standard.wrong_answer(group,scores):
            complete.add(s)
            continue
        if review and group: review(s,group,trials={k for k,_ in jobs})
        if exhausted(group,dates): complete.add(s)
    for k,row in rows.items():
        if k in stopped:
            failed.append(dict(what=label(stopped[k]["wanted"]),why="failed, waiting for its next turn"))
        elif k not in busy:
            if k not in latest:
                if k not in behind: new.append(("new",k,None,None))
            else:
                age = (today-latest[k]).days / row.days
                if age >= .7: rest.append((age,("age",k,None,None)))
        tags = row.tags
        for name, cells in row.trials.items():
            if len(tags[name])<2 or scope(tags[name]) in complete: continue
            job = (k,*row.pair(name))
            done = trials[job]
            if job in busy or any(o.get("passed") for o in done): continue
            if job in stopped:
                failed.append(dict(what=stopped[job]["why"],why="failed, waiting for its next turn"))
                continue
            if scores and standard.too_soon(done,scores,now): continue
            # Keep a successful first sitting on its own. If it fails, try both releases tonight.
            first = k not in stopped and k not in latest and (k,job[1]) not in seen
            if not first and k in busy: continue
            if not done and (why := difference(cells,tags[name])):
                if not first: waiting.append(dict(what=job[1]+" "+label(row.plan()),why=why))
                continue
            if first: row.after_failure.append(name)
            else: tests.append((len(done),("trial",k,name,done[0] if done else None)))
    # After the first night one row of each model without a number goes first, the model added last before the others.
    model = lambda job: next(iter(rows[job[1]].cells.values()))[1]["asked"]["model"]
    known, added = {r["asked"]["model"] for o in orders if status(o)=="done" for r in o["wanted"]["rows"][:1]}, []
    # A model that was added to the lists and that this computer has measured nothing of comes before that, with every row: the short question first, the long text last.
    # On the very first night the order of the lists stands.
    fresh = [job for job in new if rows[job[1]].added]
    here = fresh and known | {model((None,k)) for k in rows.keys() & (set(latest) | {k for k,_ in seen})}
    if here and (names := list(dict.fromkeys(model(job) for job in reversed(fresh) if model(job) not in here))):
        def turn(job):
            w,r = next(iter(rows[job[1]].cells.values()))
            q = r["asked"]
            family = w["lines"]["tasks"][q["task"]].get("family")
            place = names.index(q["model"])
            return place//ADDED, ("short","native","long").index(family) if family in ("short","native","long") else 3, float(q["conditions"].get("bits") or 99), place
        added = sorted((job for job in fresh if model(job) in names),key=turn)
        new = [job for job in new if job not in added]
    if known:
        firsts = {model(job):job for job in reversed(new) if model(job) not in known}
        new = list(firsts.values())+[job for job in new if job is not firsts.get(model(job))]
        needed = [job for job in new if rows[job[1]].trials]
        new = [job for pair in zip_longest(needed,[job for job in new if job not in needed]) for job in pair if job]
    new = added+new
    # Comparisons of releases, the first runs that they need, and the other new rows take turns: a long list holds up none of them.
    tests = [job for _,job in sorted(tests,key=lambda item:item[0])]      # the row with the fewest runs behind it first
    jobs = [job for pair in zip_longest(tests,new) for job in pair if job]+[job for _,job in sorted(rest,key=lambda item:-item[0]) if job[1] not in behind]
    queue = saved.get("queue",[]) if isinstance(saved,dict) else [saved]
    for held in queue:
        if not held: continue
        if isinstance(held[1],list): held[1] = tuple(held[1])
        for i,job in enumerate(jobs):
            if held==list(job[1:3]):
                jobs.pop(i)
                opened.append(("held",*job[1:]))
                break
    # Even a held file waits behind its shared row when both are due.
    jobs = opened+jobs
    due_here = {k for _,k,_,_ in jobs if k in rows}
    jobs.sort(key=lambda job: job[1] in rows and rows[job[1]].shared in due_here)
    return jobs, expected, sum(age>1 for age,_ in rest)


class Unavailable(ValueError):
    def __init__(self, runtime, build, why, failed=False):
        self.runtime, self.build, self.failed = runtime, build, failed
        super().__init__(f"{runtime}: {why}")


def room(doc, a, clean=None):
    """Count uncached files once, including companions and unfinished downloads."""
    import fetch, releases, week
    dry = a.dry_run
    files, sizes, details = {}, {}, {}
    if clean and not dry and os.getenv("BENCH_KEEP_FILES")!="1":
        for key,mark in dict.fromkeys((r["asked"]["file"],r["asked"].get("file_mark") or "") for r in doc["rows"]):
            f = doc["lines"]["files"][key]
            a.summary += fetch.renew(f,a.named)     # the copy under the name alone, which an order of a line without a digest uses too
            if mark.startswith("sha256:"): a.summary += fetch.renew(fetch.planned(f,mark),a.named)
    if dry:
        for f in doc["lines"]["files"].values():
            for item in fetch._entries(f).values():
                path,url = fetch._locate(item,{})
                if url: files[path] = url, item.get("bytes")
        files = run.costs(files,sizes,float("inf"))
    elif not doc["rows"]:
        for f in doc["lines"]["files"].values():
            files.update(fetch.needed(f,details))
        files = run.costs(files,sizes,run.DOWNLOAD)
    else:
        host = doc["platform"]
        for r in doc["rows"]:
            q = r["asked"]
            e = engines.on(doc["lines"]["runtimes"][q["runtime"]],host,q["settings"].get("build"))
            try:
                week.build_time(a,e,host,q["release"])
                needed = fetch.needed(doc["lines"]["files"][q["file"]],details)
                if not e.get("optional"): needed.update(releases.needed(e,q["release"],host))
                files.update(run.costs(needed,sizes,run.DOWNLOAD))
            except (OSError, ValueError) as why:
                if fetch.shortage(why): raise
                raise Unavailable(q["runtime"], build_of(doc,q), why) from why
    size = sum(files.values())
    def weight(key):
        f = doc["lines"]["files"][key]
        if n := fetch.weight_size(f): return n
        path,_ = fetch._locate(f,{})
        if path.exists(): return fetch.size_of(path,f.get("kind"))
        if dry: return 0
        return sizes[path] + fetch.offset_of(path,None)
    kept = run.kept_space(doc,weight)
    if size or kept:
        root = fetch._root().resolve()
        folder = next(p for p in (root,*root.parents) if p.is_dir())
        tmp = Path(tempfile.gettempdir())
        if kept and tmp.stat().st_dev != folder.stat().st_dev:
            fetch._room(tmp/"sitting",0,kept=kept)
            kept = 0
        if not (size or kept): return
        try:
            fetch._room(folder/"downloads",size,kept=kept)
        except fetch.NoRoom as shortage:
            if dry or not clean or os.getenv("BENCH_KEEP_FILES")=="1": raise
            try: removed = clean(shortage.missing)
            except (OSError,ValueError,RuntimeError): removed = None
            if not removed: raise
            a.summary.append(removed)
            fetch._room(folder/"downloads",size,kept=kept)


def phone_build(spec):
    """A program to have before the sitting is promised: built here for a phone, or MLX Swift fetched on a Mac without Xcode."""
    import releases
    return engines.android_driver(spec) or releases.is_app(spec) or bool(releases.mlx_swift(spec) and releases.cannot_build(spec))


def build_here(doc, a):
    """Build what a phone needs, and fetch the MLX Swift program of a Mac without Xcode, before the sitting is promised. Where that fails, the other programs go on without it."""
    import fetch, releases, week
    host, todo = doc["platform"], {}
    for q in (r["asked"] for r in doc["rows"]):
        e = engines.on(doc["lines"]["runtimes"][q["runtime"]],host,q["settings"].get("build"))
        if phone_build(e["programs"][host]) and not releases.is_here(e,q["release"],host):
            todo[q["runtime"],build_of(doc,q),q["release"]] = e
    if not todo: return
    with week.ExitStack() as hold:
        week.machine(hold,a.on)
        for (name,build,tag),e in todo.items():
            try: week.build_time(a,e,host,tag)
            except ValueError as why: raise Unavailable(name, build, why) from why
            try: releases.fetch(e,tag,host)
            except (OSError, ValueError) as why:
                if fetch.shortage(why): raise
                raise Unavailable(name, build, why, failed=not releases.mlx_swift(e["programs"][host])) from why


def without_absent(row, w, a, waiting, clean=None):
    """Fetch the files that stand beside others first. One that cannot be had leaves the row for tonight, before anything waits for it."""
    import fetch, week
    lost = False
    own = {q["file"] for q in (r["asked"] for r in w["rows"]) if (q["runtime"],build_of(w,q),q["file"]) not in row.guests}
    for r in w["rows"]:
        q = r["asked"]
        cell = q["runtime"],build_of(w,q),q["file"]
        if cell not in row.guests or cell not in row.cells: continue
        f,mark = w["lines"]["files"][q["file"]],q["file_mark"] or ""
        try:
            with week.ExitStack() as hold:
                week.machine(hold,a.on)
                # With all that the sitting keeps on the disk, or this file would take the room of the others.
                some = own|{q["file"]}
                rows,lines = [x for x in w["rows"] if x["asked"]["file"] in some],dict(w["lines"],files={k:v for k,v in w["lines"]["files"].items() if k in some})
                while True:
                    try:
                        room(dict(w,rows=rows,lines=lines),a,clean)
                        break
                    except Unavailable as why:      # a program is missing, not this file: the check of the whole sitting deals with it
                        rows = [x for x in rows if (x["asked"]["runtime"],build_of(w,x["asked"]))!=(why.runtime,why.build)]
                fetch.fetch(fetch.planned(f,mark) if mark.startswith("sha256:") else f)
                own.add(q["file"])
        except week.Busy: raise
        except (OSError,ValueError,RuntimeError) as why:
            if week.HALT: raise KeyboardInterrupt
            del row.cells[cell]
            waiting.append(dict(what=q["file"],why=f"cannot be had, the other files are measured without it: {why}"))
            lost = True
    return lost


def prepare(w):
    """Pin only the selected files. The saved order must name the same bytes as its sitting."""
    import fetch, week
    lines, host = w["lines"], w["platform"]
    for i,r in enumerate(w["rows"]):
        q = r["asked"]
        f = lines["files"][q["file"]]
        entry = engines.on(lines["runtimes"][q["runtime"]],host,q["settings"].get("build"))
        try:
            if not (q["file_mark"] or "").startswith("sha256:") or f.get("mark_of"):
                q["file_mark"] = fetch.mark_of(fetch.fetch(f)["file"], kind=f["kind"])
            elif len(lines["runtimes"]) > 1 or engines.file_rule(entry,f):
                fetch.fetch(f)     # A known digest does not say whether the file and its companions are there.
            if not engines.COMES.intersection(entry["programs"][host]):
                q["program_mark"] = week.own_mark(entry,host)
            elif "by_file" in entry:
                w["rows"][i] = archive_row(w,r,entry,f)
        except (OSError, ValueError) as why:
            if fetch.shortage(why): raise
            raise Unavailable(q["runtime"], build_of(w,q), why) from why
    w["rows"] = [r for _,r in run.common_replies([(w,r) for r in w["rows"]])]
    return run.for_others(w)


def saved_queue(path, say):
    """Read the rows held for tonight, including the old single-row form."""
    import math, week
    try:
        if not single(path).exists(): return {},path
        state = week.read(path)
        if isinstance(state,list): state = dict(queue=[state] if state else [])
        if not isinstance(state,dict) or not state or state.keys()-{"queue","windows"}: raise ValueError
        queue,windows = state.get("queue",[]),state.get("windows",{})
        if not isinstance(queue,list) or not isinstance(windows,dict): raise ValueError
        for held in queue:
            if not isinstance(held,list) or len(held)!=2 or not isinstance(held[0],str): raise ValueError
            name = held[1]
            if name is not None and not isinstance(name,str):
                if not isinstance(name,list) or len(name)!=3 or not all(isinstance(t,str) for t in name): raise ValueError
        for day,w in windows.items():
            int(day)
            if type(w["seconds"]) not in (int,float) or not math.isfinite(w["seconds"]): raise ValueError
            if not isinstance(w["late"],list) or not all(isinstance(i,str) for i in w["late"]): raise ValueError
        return state,path
    except (OSError,ValueError,TypeError,KeyError,OverflowError) as exc:
        if isinstance(exc,json.JSONDecodeError) and (not exc.doc or exc.doc.startswith('{"queue": [') and exc.pos==len(exc.doc)):
            say.append(f"{path} was cut. The rows that waited in it are due again.")
            return {},path
        say.append(f"{path} cannot be used. The rows that waited in it are due again.")
        return {},None


def recent(book,host,rules,name,cpus,today,measured):
    """Keep a processor or build that disappeared until its measured row is due again."""
    entry = book["runtimes"][name]
    ways = {(p,variant(entry,host,b)) for p,b in engines.ways(engines.on(entry,host),host)}
    required = set()
    for (p,b,model,task,bits),when in measured.items():
        if cpus and p not in cpus: continue
        days = 28
        if (p,b) not in ways:
            row = dict(runtime=name,processor=p,build=b,model=model,task=task,bits=bits)
            days = min((r["days"] for r in rules if engines.matches(r["when"],row)),default=0)
        if (today-when).days<days: required.add((p,b))
    return required


def follow(a, book, facts, host, rules, jobs, orders, status, dates, latest, times, saved, start, ans, say, retire=None, scores=None, view=None, watch=None, unread=None):
    """Plan all the releases together, then judge each standard on its own trial rows."""
    import releases, week
    today = standard.night(a.start)
    valid = {(name,cpu) for name,_,_,cpus in jobs for cpu in cpus or [None]}
    def allowed(o):
        # A saved sitting can also contain a program whose standard is now broken.
        return all((q["runtime"],None) in valid or (q["runtime"],q["processor"]) in valid
                   for q in (r["asked"] for r in o["wanted"]["rows"] if r["id"] not in o["wanted"]["base"]))
    previous = sorted((o for _,group,_,_ in jobs for o in group if allowed(o)),key=lambda o:week.stamp(o["made"]))
    def review(scope,group,line=None,trials=None):
        if not view: return
        name,new,cpus = scope
        line = line if line is not None else scopes[scope] or {}
        standard.comparison(book,name,line.get("release"),new,group,scores,view,watch,
                            past=scores,since=line.get("since",""),cpus=cpus,
                            trials=trials or {o["cause"]["row"] for o in group})
    # Also the sittings with an earlier standard: when a program moves to another release, a row keeps its turn, a file its rest, and the other programs the release that they had.
    made = {o["id"]:o for group in (*orders.values(),previous) for o in group}.values()
    last, cache, places, tags, scopes = {}, {}, {}, {}, {}
    for o in made:
        c = o["cause"]
        if c["old"] and "row" in c or status(o)!="done": continue
        when = dates[o["id"]],week.stamp(o["made"])
        for r in o["wanted"]["rows"]:
            q = r["asked"]
            if r["id"] in o["wanted"]["base"] or c["old"] and q["release"]!=c["new"]: continue
            place = q["runtime"],q["processor"],build_of(o["wanted"],q)
            if place not in last or when>last[place][0]: last[place] = when,q["release"]
    def report(name,cpu,task,files,days,what,why):
        # A missing input can remove the only row before release discovery.
        if (name,None) not in valid and (name,cpu) not in valid: return
        if all((last := latest.get((name,cpu,task,f))) and (today-last).days/days < .7 for f in files): return
        item = dict(what=what,why=why,deferred=True)
        if item not in ans["waiting"]: ans["waiting"].append(item)
    local = getattr(a,"local",{})
    builds = programs(book,rules,host,facts,say,report,{n for n,here in local.items() if not here})
    for name,here in local.items():
        cache[name,frozenset([None])] = here
    needed, spelled, together, gone, catalogs = defaultdict(set), defaultdict(set), {}, {}, {}
    with releases.one_run():     # every build of an engine asks the same publisher
        for name,group,line,cpus in jobs:
            if name not in builds: continue
            entry = engines.on(book["runtimes"][name],host)
            spec = entry["programs"][host]
            if "built_from" in spec and (why := releases.cannot_run(spec)):      # the other programs of its rows are measured without it
                ans["waiting"].append(dict(what=name,why=why))
                continue
            tags.setdefault(name,{})
            kind = lambda b: variant(book["runtimes"][name],host,b)
            processors = defaultdict(list)
            for p,b in engines.ways(entry,host):
                if (p,b) in builds[name] and (not cpus or p in cpus): processors[b].append(p)
            for some,teller in run.tellers(entry,host,processors):
                for b in some:
                    old = line["release"] if line else max(last.get((name,p,kind(b)),((),None)) for p in processors[b])[1]
                    choices = versions(book,host,name,{b},old,orders[name],today,a.dry_run,say,ans["waiting"],cache,teller,
                                       repeat([o for o in group if not week.withdrawn(book,name,o["cause"]["new"])],old,status,dates,lambda t: week.one(book,name,t),
                                              lambda new,tried: review((name,new,cpus),tried,line or {}),scores),some,catalogs)
                    if "releases" not in teller:
                        tags[name,kind(b)] = choices
                        continue
                    if None in choices and ans["waiting"] and ans["waiting"][-1]["what"]==name:
                        ans["waiting"][-1]["why"] += ". No release of it is known here yet, so its rows wait"
                    if None in choices and len(processors)>1: continue
                    tags[name].update(choices)
                    if len(choices)==2:
                        if left := next((o for o in reversed(group) if o.get("split") and o["cause"]["new"] not in choices),None):
                            gone[left["cause"]["new"]] = dict(what=left["why"],why=f"{SPLIT} nights without two runs for every row")
                        elif left := next((o for o in reversed(group) if o.get("beaten") and o["cause"]["new"] not in choices),None):
                            note = f"{name} {left['cause']['new']} was slower in two runs on {left['beaten']}. {next(reversed(choices))} takes its turn"
                            if note not in ans.setdefault("notes",[]): ans["notes"].append(note)
                        scope = together[id(choices)] = name,next(reversed(choices)),tuple(cpus or ())
                        scopes[scope] = line
                    spelled[name,kind(b)].add(b)
                    for cpu in processors[b]: places[name,cpu,kind(b)] = choices
            if not tags[name] and not any(k[0]==name for k in tags if isinstance(k,tuple)): del tags[name]
    ans["given_up"].extend(gone.values())
    omitted,gaps = defaultdict(set),defaultdict(set)
    rows = table(book,facts,host,rules,tags,say,places,needed,catalogs,omitted,gaps,view)
    come = without_unread(rows,unread,today,omitted,ans["waiting"]) if unread else {}
    try: alone = left_alone(book,rules,run.machine_of(book,facts.get("machine",host))["id"],view)
    except Exception as exc: alone = [f"The nightly list was not held against the page: {exc!r}"]      # a notice stops no night
    if alone: ans.setdefault("notes",[]).extend(alone)
    without_idle(rows,made,status,dates,scores or {},today,say)
    whole = turns(made,status,latest,dates)
    # A row whose programs were only ever timed in separate sittings is due now.
    oldest = {k:whole.get(k) or min(today-timedelta(days=row.days),*(latest[k,n,b] for n,b,_ in row.cells)) for k,row in rows.items()
              if all((k,n,b) in latest for n,b,_ in row.cells) and not came(k,row,latest)}
    seen = {(k,n) for k,row in rows.items() for n in {n for n,_,_ in row.cells} if all((k,m,b) in latest for m,b,_ in row.cells if m==n)}
    state,saved = saved_queue(saved,say)
    pending,expected,late = due(rows,previous,status,dates,oldest,today,state,ans["given_up"],ans["waiting"],
                                lambda tags:together[id(tags)],scores,a.start,review,seen,early(book,rows,made,status,view,oldest,today))
    # A file that has its turn tonight, in whatever row, is told of once it was asked.
    tonight = {tuple(r["asked"][x] for x in ("runtime","release","file")) for kind,k,_,o in pending if kind!="trial"
               for r in (o["wanted"]["rows"] if o else [r for _,r in rows[k].cells.values()])}
    for files in come.values():
        for place,note in files.items():
            if place not in tonight and not any(x["what"]==note["what"] for x in ans["waiting"]): ans["waiting"].append(note)
    def opened():
        yield from getattr(a,"other_orders",())
        for group in orders.values():
            for o in group:
                if status(o)=="open": yield o["wanted"]
    schedule(a,book,host,rows,pending,late,times,saved,start,ans,state.get("windows",{}),latest,retire,scores,opened,whole)
    # A cleared cache can stop the next trial, but the page can still judge the last one.
    checks = {scope:(line,rows,expected[scope].keys(),None) for scope,line in scopes.items()}
    for name,group,line,cpus in jobs:
        if name not in local: continue
        c = next((o["cause"] for o in reversed(group) if "row" in o["cause"] and o["cause"]["old"] and status(o)=="done"),None)
        if not c or {c["old"],c["new"]} <= {r.name for r in local[name]}: continue
        scope = name,c["new"],tuple(cpus or ())
        if scope in scopes: continue
        pair = dict.fromkeys((c["old"],c["new"]))
        past = table(book,facts,host,rules,{name:pair},[],needed=needed,
                     omitted=omitted,gaps=gaps,view=view)
        checks[scope] = line,past,{(k,c["old"]) for k,row in past.items() if name in row.trials},pair
    comparisons = []
    for (name,new,cpus),(line,rows,keys,pair) in checks.items():
        releases_here = pair or {tag for (n,p,b),choices in places.items() if n==name and new in choices for tag in choices}
        if absent := unavailable(gaps,name,releases_here,cpus):
            note = f"{name} {new} waits for " + ", ".join(sorted(absent))
            ans.setdefault("notes",[]).append(note)
            say.append(note)
            continue
        required = {(p,b) for p,b in needed[name,new] if not cpus or p in cpus}
        # A build that this computer measured, for whatever row, counts too while the list has rows for it or its last run is no four weeks old.
        entry = book["runtimes"][name]
        listed = {(r["asked"]["processor"],b) for row in rows.values() for (n,b,_),(_,r) in row.cells.items() if n==name}
        ways = {(p,variant(entry,host,b)) for p,b in engines.ways(engines.on(entry,host),host)}
        required |= {way for way in ways if (not cpus or way[0] in cpus)
                     and (when := latest.get((way[0],name,way[1]))) and (way in listed or (today-when).days<28)}
        missing = [b or "default" for _,b in required if name not in local and spelled[name,b] and not any(r.name==new and r.there
                   for s in spelled[name,b] for r in cache.get((name,frozenset([s])),()))]
        if missing:
            ans["waiting"].append(dict(what=name,why=f"{new} has no files for {host} ({', '.join(missing)})"))
        if missing or not keys: continue
        job = lambda o: (o["cause"].get("row"),o["cause"]["old"])
        group = [o for o in orders[name] if job(o) in keys and o["cause"]["new"]==new and status(o)=="done" and
                 current(rows[o["cause"]["row"]],o) and (not line or standard.day(week.plan._made(o))>=line.get("since",""))]
        if left := keys-{job(o) for o in group}:
            if scores and (why := standard.wrong_answer(group,scores)):
                say.append(f"{name} {new}: {why}")
                continue
            if lost := exhausted(group,dates):
                rest = ", ".join(sorted({label(rows[k].plan()) for k,_ in left}))
                ans["given_up"].append(dict(what=lost["why"],why=f'{week.TRIES} nights: {lost["gap"]}. Not measured: {rest}'))
            continue
        def left_out(processors):
            return {text for (n,t,p),labels in omitted.items() if (n,t)==(name,new) and
                    (not processors or p in processors) for text in labels}
        if line:
            comparisons.append((name,group,line,(required,cpus,left_out(cpus))))
        else:
            machine = group[0]["wanted"]["machine"]
            if machine not in book["machines"]: machine = "kind:"+run.KINDS[host.split("-")[0]]
            line = dict(runtime=name,machine=machine,release=None)
            entry = book["runtimes"][name]
            # Named only where a program counts its releases by itself, as the next night looks for it. Android's does not.
            if entry.get("counted_apart") and (program := engines.counted_by(entry,entry["programs"][host])): line["program"] = program
            for cpu in cpus or [None]:
                part = [o for o in group if not cpu or o["wanted"]["rows"][0]["asked"]["processor"]==cpu]
                if part:
                    ways = {(p,b) for p,b in required if not cpu or p==cpu}
                    processors = (cpu,) if cpu else ()
                    comparisons.append((name,part,dict(line,processor=cpu) if cpu else line,
                                        (ways,processors,left_out(processors))))
    return comparisons


class Window:
    def __init__(self,total):
        self.left, self.half, self.later = total, total/2, 0
        self.extra, self.age_waits, self.queue, self.back, self.compared = None, False, [], [], False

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

    def excess(self,reason,k,name,cost,prior=None):
        """New rows have half of the night. The rest of them comes after the due rows. On a short night one comparison is
        longer than that half: the first of a night goes whenever it fits, so a new release never waits for the rows that grew old."""
        if self.extra is None or reason not in ("trial","new") or cost<=self.half: return False
        if reason=="trial" and not self.compared and cost<=self.left: return False
        self.extra.append((reason,k,name,prior))
        return True

    def fits(self,reason,k,name,cost,prior=None):
        if self.excess(reason,k,name,cost,prior): return False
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
        self.compared |= reason=="trial"


def failures(o,scores,ans):
    """Look at the individual runs even when their comparison is incomplete."""
    w,c = o["wanted"],o["cause"]
    broken, good = {}, set()
    for r in w["rows"]:
        q = r["asked"]
        sid = o["debt"][r["group"]]["by"]
        if sid not in ans["measured"]: continue
        result = scores[sid]["rows"][r["id"]]
        cell = q["runtime"],build_of(w,q),q["file"]
        if not c["old"] and r["id"] in scores[sid].get("unread",()): continue     # a start of another release tells nothing more of this one
        if result.get("state")=="short" and (not c["old"] or q["release"]==c["old"]): broken[cell] = q
        if result.get("state")=="whole" and not result.get("missed") and q["release"]==c["new"]: good.add(cell)
    if not c["old"]: return set(broken)
    for cell in broken:
        if cell not in good: continue
        name,build,file = cell
        where = " ".join(filter(None,(label_of(broken[cell]),file,build)))
        o.setdefault("notes",[]).append(f"Only {name} {c['new']} completed {where}, so {c['old']} stays the standard unless you add a line for {c['new']} to standards.jsonl.")
        ans.setdefault("notes",[]).append(o["notes"][-1])
    return set()


def schedule(a, book, host, rows, jobs, late, times, saved, start, ans, windows=None, latest=None, retire=None, scores=None, opened=None, whole=None):
    import fetch, releases, week
    waiting = ans["waiting"]
    total = max(0,(a.end-a.start).total_seconds())
    today = standard.night(a.start)
    latest, whole, parted = dict(latest or {}), dict(whole or {}), set()
    age = lambda d: today.toordinal()-int(d)
    keep = max([7]+[row.days for row in rows.values()])
    windows = {d:w for d,w in (windows or {}).items() if age(d)<keep}
    tonight = windows.setdefault(str(today.toordinal()),dict(seconds=0,late=[]))
    scheduled = (a.end-a.start.replace(second=0,microsecond=0)).total_seconds()
    tonight["seconds"] = max(scheduled,tonight["seconds"])
    longest = max(w["seconds"] for d,w in windows.items() if age(d)<7)
    window, measured, first, untried = Window(total), False, [], []
    failed, spare, unmet = set(), [], {}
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
    pending_rows = Counter(k for _,k,_,_ in jobs)
    answers = {}
    def clean(missing):
        needed, named = [], run.handed_over(book)
        def protect(w,r):
            q = r["asked"]
            f = w["lines"]["files"][q["file"]]
            needed.append(f)
            if q.get("file_mark"): needed.append(fetch.planned(f,q["file_mark"]))
        for i,row in rows.items():
            if pending_rows[i]:
                for cells in (row.cells,*row.trials.values()):
                    for w,r in cells.values(): protect(w,r)
        orders = opened() if opened else (o["wanted"] for reason,_,_,o in jobs if reason=="open")
        for w in (doc,*orders):
            named.extend(run.handed_over(w["lines"]))
            for r in w["rows"]: protect(w,r)
        return fetch.make_room(missing,book["files"].values(),needed,named,answers)
    retries = Counter(k for reason,k,_,o in jobs if reason=="open" and not o["cause"]["old"])
    def part(k,w,r): return k,r["asked"]["runtime"],build_of(w,r["asked"])
    def after_retry(k):
        retries[k] -= 1
        if not retries[k]: returned.append(("held",k,None,None))
    def report(what,exc):
        if isinstance(exc,Unavailable) and exc.failed:
            if str(exc) not in ans["errors"]: ans["errors"].append(str(exc))
        else: waiting.append(dict(what=what,why=fetch.shortage(exc) or str(exc)))
    def shared(row,skip):
        # A program whose build is known to be lost must not take time away from its neighbours.
        for (n,b,_),(_,r) in row.cells.items():
            tag = r["asked"]["release"]
            if not tag or (n,b) in skip: continue
            e = engines.on(book["runtimes"][n],host,b)
            if not phone_build(e["programs"][host]): continue
            if releases.slot(e,tag,host) not in releases.NOT_BUILT:      # else it was said when it failed tonight
                if not (why := releases.stopped(e,dict(old=None,new=tag),host)): continue
                report(n,Unavailable(n,b,why,failed=not releases.mlx_swift(e["programs"][host])))
            skip.add((n,b))
        return row.plan(skip=skip)
    cost = lambda w,minimum=False: sum(week.cost(w,r,times,minimum) for r in w["rows"])
    need = sum(cost(row.plan())/row.days for row in rows.values()) / max(1,total)
    a.named = run.handed_over(book)
    summary = a.summary = [f"{len(rows)} rows need {need:.0%} of the night" + (". The list is long" if need>.6 else ""),
               f"Due: {count['open']} open, {count['held']} held, {count['new']} new, {count['trial']} trial, {count['age']} by age ({late} late)"]
    pending, returned, first_turn = turns(), [], week.now()
    while (job := returned.pop(0) if returned else next(pending,None)):
        reason,k,name,prior = job
        stopped = getattr(a,"stopped",False)
        if stopped and reason=="open": continue      # the next scan puts open retries first
        if getattr(a,"gone",False):      # an iPhone that stopped answering is asked no more
            untried.append([k,name])
            continue
        retry = reason=="open" and k in rows and not prior["cause"]["old"]
        if retry and any(latest.get(part(k,prior["wanted"],r))==today for r in prior["wanted"]["rows"]):
            # A saved group goes whole. Plan its remaining programs after the other retries.
            if retire: retire(prior,"already measured tonight")
            if prior["cause"].get("whole"):      # what is left of it stands for the whole sitting
                parted.add(k)
                whole[k] = today
            after_retry(k)
            continue
        if prior: w = prior["wanted"]
        else:
            row = rows[k]
            # When its turn has come, a row goes with all its programs, whatever was timed since. Between two turns only what is missing goes.
            entire = k not in whole or (today-whole[k]).days/row.days >= .7
            def recent():
                if entire: return set()
                return {(n,b) for n,b,_ in row.cells if (k,n,b) in latest and (today-latest[k,n,b]).days/row.days < .7}-came(k,row,latest)
            skip = recent()
            # After a failed trial, keep the full comparison if no other row is waiting.
            if k in failed and all(job[1]==k for job in jobs): skip.clear()
            w = row.plan(name) if name else shared(row,skip)
            if not w: continue
        tags = rows[k].tags if reason!="open" else {}
        runtime = w["rows"][0]["asked"]["runtime"]
        if retry and cost(w)>total and any((r["asked"]["runtime"],build_of(w,r["asked"]),r["asked"]["file"]) in rows[k].guests for r in w["rows"]):
            if retire: retire(prior,"fits no night with the files beside it")
            after_retry(k)
            continue
        if not prior and not name and cost(w)>total and rows[k].guests & rows[k].cells.keys():
            rows[k].cells = {c:v for c,v in rows[k].cells.items() if c not in rows[k].guests}
            skip |= recent()
            w = row.plan(skip=skip)
            if not w: continue
            waiting.append(dict(what=label(w),why="fits no night with the files beside it, so it is measured without them"))
            runtime = w["rows"][0]["asked"]["runtime"]
        title = label(w) + (" "+runtime+" "+" to ".join(tags[name]) if name else "")
        if not prior and any(None in tags[n] and {"releases","version"} & engines.on(book["runtimes"][n],host).keys()
                             for n in (r["asked"]["runtime"] for r in w["rows"])): continue
        if stopped:
            if window.excess(reason,k,name,cost(w),prior): continue
            if not window.queue: window.queue.append([k,name])
            break
        seconds = cost(w)
        began = week.now()
        left = (a.end-began).total_seconds()
        window.left = min(window.left,left) if a.dry_run else left      # what a sitting really took, not what was expected
        days = rows[k].days if k in rows else 7
        pause = max(7,days)
        if reason=="open" and any(age(d)<pause and prior["id"] in day["late"] for d,day in windows.items()):
            wait = "seven nights" if pause==7 else f"{pause} days"
            waiting.append(dict(what=title,why=f"ran out of time, will try again after {wait}"))
            continue
        again = any(job is other for other in spare)
        limit = window.left if again else total
        timing = seconds>limit
        if timing and (minimum := cost(w,minimum=True)) >= (longest if reason=="held" else total):
            waiting.append(dict(what=title,why=f"fits no night, needs {seconds:.0f}s"))
            continue
        if timing:
            if seconds>total and not prior and not name and all(
                    (p := part(k,w,r)) in latest and (today-latest[p]).days<days for r in w["rows"]): continue
            if scheduled+60<longest:
                if reason!="open" and not window.queue: window.queue.append([k,name])
                waiting.append(dict(what=title,why="waiting for the longest window to time it"))
                continue
            if (again or reason in ("held","open")) and minimum<window.left: seconds = window.left
        if reason=="trial": unmet[k,name] = runtime+" "+" to ".join(tags[name])
        if not window.fits(reason,k,name,seconds,prior):
            if not (again or measured) and (window.extra or [None])[-1]!=job: spare.append(job)
            elif reason=="open": waiting.append(dict(what=title,why="too late today"))
            continue
        unmet.pop((k,name),None)
        try:
            doc = w
            if retry and not a.dry_run and without_absent(rows[k],w,a,waiting,clean):
                if retire: retire(prior,"a file beside the others cannot be had")
                after_retry(k)
                continue
            if prior:
                doc = json.loads(json.dumps(w))
                run.find_again(doc,book)
            else:
                if not name and not a.dry_run and without_absent(rows[k],w,a,waiting,clean):
                    skip |= recent()
                    w = row.plan(skip=skip)
                    if not w: continue
                    runtime,title,seconds = w["rows"][0]["asked"]["runtime"],label(w),cost(w)
                doc = w
            while True:
                try:
                    room(doc,a,clean)
                    if not a.dry_run:
                        build_here(doc,a)
                        if not prior:
                            with week.ExitStack() as hold:
                                week.machine(hold,a.on)
                                w = prepare(w)
                    break
                except Unavailable as why:
                    if week.HALT: raise KeyboardInterrupt      # a download tells the stop as an error of its own
                    # Only a fresh shared sitting may continue with fewer programs.
                    if prior or name: raise
                    skip.add((why.runtime,why.build))
                    w = doc = row.plan(skip=skip)
                    if not w: raise
                    report(why.runtime,why)
                    runtime,title,seconds = w["rows"][0]["asked"]["runtime"],label(w),cost(w)
                    timing = seconds>limit
            if reason=="open": o = prior
            else:
                q = w["rows"][0]["asked"]
                old,new = tags[name] if name else (None,q.get("program_mark") or q["release"] or "local")
                cause = dict(runtime=runtime,new=new,old=old,rank=list(week.place(book,runtime,new)),row=k)
                if prior: cause["again"] = []
                elif not name and (entire or k in parted) and not any(getattr(a,x,None) for x in ("runtime","model","task","processor","fact")): cause["whole"] = True
                o = week.order(cause,title,w,[]) if not a.dry_run else None
            if len(first)<3: first.append(title)
            # A download can take the time that a row had. Then it waits for the next night, and the rows behind it have their turn.
            if o: o.update(timing=timing,days=days)
            ran = week.now()
            finished = a.dry_run or start(o,reason=="open")
            if o and o.get("space"): continue
            if finished:
                pending_rows[k] -= 1
                measured = True
                for r in w["rows"]:
                    for cell in (part(k,w,r),(*part(k,w,r),r["asked"]["file"])): latest[cell] = today
                # A comparison of the only program of a row is its turn as well.
                if (o["cause"] if o else cause).get("whole") or k in rows and parts(w)>={(n,b) for n,b,_ in rows[k].cells}: whole[k] = today
                if retry: after_retry(k)
            else:
                failed.add(k)
                if k in rows and scores:
                    broken = failures(o,scores,ans)
                    for trial in rows[k].after_failure:
                        if any(cell in broken for cell,_ in rows[k].trials[trial]):
                            returned.append(("trial",k,trial,None))
                # Downloads and other rows took less than a tenth of the night before it, so no night gives it much more. Without "left" nothing was started.
                if timing and "left" in o and (ran-first_turn).total_seconds()*10<total and o["ended"]>=a.end:
                    tonight["late"].append(o["id"])
        except week.Busy: raise
        except (ValueError,OSError,RuntimeError) as exc:
            report(title,exc)
            if reason=="open" and fetch.shortage(exc) and "orders" in ans: ans["orders"]["open"] += 1
            if retry and isinstance(exc,Unavailable) and exc.failed:
                if retire: retire(prior,str(exc))
                after_retry(k)
            if host=="ios-arm64":
                import iphone
                a.gone = iphone.over(str(exc))
            continue
        window.take(reason,seconds if a.dry_run else (week.now()-began).total_seconds())
    if first: summary.append("First: "+", ".join(first))
    if untried: summary.append(f"{(n := len({k for k,_ in untried}))} {'row waits' if n==1 else 'rows wait'} for the iPhone")
    if window.later:
        next_up = label(rows[window.held[0]].plan()) if window.held else ""
        if next_up and tuple(window.held) not in unmet: waiting.append(dict(what=next_up,why="not enough time today",deferred=True))
        # A new release that had no turn is named, however many rows of it wait.
        for what,n in Counter(unmet.values()).items(): waiting.append(dict(what=f"{what} in {n} row{'s'*(n>1)}",why="not enough time today",deferred=True))
        summary.append(f"{window.later} wait for more time."+(" Next: "+next_up if next_up else ""))
    elif window.left>0 and not getattr(a,"gone",False) and not waiting and not ans["given_up"] and not count["open"] and count["age"]+count["new"]<len(rows): summary.append("Finished early. No other row has reached 70% of its days.")
    if not a.dry_run and saved is not None:
        # After a phone that went silent the next night begins with the row that was next.
        replace_note(saved,json.dumps(dict(queue=window.queue or untried[:1],windows=windows)))
