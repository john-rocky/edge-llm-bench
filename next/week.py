import argparse, ctypes, io, json, os, platform, plistlib, re, shlex, signal, socket
import shutil, statistics, subprocess as sp, sys, tempfile, uuid
from multiprocessing import TimeoutError as TooSlow
from multiprocessing.pool import ThreadPool
from threading import Event, current_thread
from collections import defaultdict
from contextlib import ExitStack, redirect_stdout, suppress
from contextvars import copy_context
from datetime import datetime, timedelta
from pathlib import Path
from plan import plan
HERE = Path(__file__).resolve().parent
GRACE, NET, WIN, HALT = 30, 60, os.name=="nt", []
TRIES = 2
ABOUT = """Check for new releases, resume unfinished measurements and build a local results page.
Without selectors, follow nights.jsonl. With selectors, compare releases or refresh after 28 days. This command does not upload results."""
ENDS = """exit code: 0 busy, no measurement or no new change, 10 measured with a new change, 1 failure or pending or abandoned work, 2 invalid command or list
The last line of a measurement report is a JSON summary."""
def halt(*_): HALT.append(1); raise KeyboardInterrupt
def sweep(mark):   # an engine has a session of its own and can outlive its runner: the mark that it inherits tells it
    if sys.platform.startswith("linux"):
        found = []
        for p in Path("/proc").glob("[0-9]*"):
            with suppress(OSError):
                if mark.encode() in (p/"environ").read_bytes().split(b"\0"): found.append(int(p.name))
    else:
        out = sp.run(["ps","-axEww","-o","pid=,command="],stdout=sp.PIPE,stderr=sp.DEVNULL).stdout
        found = [int(x.split()[0]) for x in out.splitlines() if mark.encode() in x.split()]
    for pid in found:
        if pid!=os.getpid():
            with suppress(OSError): os.kill(pid,9)
def windows_job(p):
    k = ctypes.windll.kernel32
    k.CreateJobObjectW.restype = ctypes.c_void_p
    job = ctypes.c_void_p(k.CreateJobObjectW(None,None))
    info = (ctypes.c_uint32*(36 if sys.maxsize>2**32 else 28))(0,0,0,0,8192)  # kill on close
    if not (k.SetInformationJobObject(job,9,info,ctypes.sizeof(info)) and
            k.AssignProcessToJobObject(job,ctypes.c_void_p(int(p._handle)))):
        p.kill(); k.CloseHandle(job); raise ctypes.WinError()
    return lambda: k.CloseHandle(job)
class TimeLimit(ValueError): pass
def call(*args, timeout=1800, ok=(0,), said=None, night=False):
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        env = dict(os.environ, BENCH_WEEK_RUN=uuid.uuid4().hex)
        mark = "BENCH_WEEK_RUN="+env["BENCH_WEEK_RUN"]
        if night: env["BENCH_NIGHT"] = "1"
        p = sp.Popen([sys.executable,*args],stdout=out,stderr=err,start_new_session=not WIN,creationflags=512*WIN,env=env)
        watch = not WIN and ("--plan" in args or "--night" in args)
        if WIN: close = windows_job(p)
        guard = None
        try:
            if watch:   # A separate watcher gets EOF even on SIGKILL.
                code = ("import os,sys;sys.path.insert(0,sys.argv[3]);sys.stdin.read()\n"
                        "try: os.killpg(int(sys.argv[1]),9)\n"
                        "except OSError: pass\nimport week;week.sweep(sys.argv[2])")
                guard = sp.Popen([sys.executable,"-S","-c",code,str(p.pid),mark,str(HERE)],
                                 stdin=sp.PIPE,stdout=out,stderr=sp.DEVNULL)
            p.wait(timeout)
        except (sp.TimeoutExpired, KeyboardInterrupt) as exc:
            with suppress(OSError,sp.TimeoutExpired):
                p.send_signal(signal.CTRL_BREAK_EVENT if WIN else signal.SIGTERM); p.wait(GRACE)
            if isinstance(exc,KeyboardInterrupt): raise
            raise TimeLimit(f"{Path(args[0]).name} stopped at the time limit")
        finally:
            if WIN: close()
            else:
                with suppress(ProcessLookupError): os.killpg(p.pid,9)
                if guard: guard.stdin.close(); guard.wait()
            p.wait()
            if watch: sweep(mark)
            err.seek(0); bad = err.read().decode(errors="replace").strip()
            if said is not None: said[:] = dict.fromkeys(bad.splitlines())
        out.seek(0); msg = out.read().decode(errors="replace").strip()
        if p.returncode not in ok:      # what stands before the last line is progress
            why = f"was ended by signal {-p.returncode}" if p.returncode<0 else f"exited {p.returncode}"
            said = (bad or msg).split("\n")[-1] if p.returncode>0 else ""
            raise ValueError(said or f"{Path(args[0]).name} {why}")
        return bad or msg if p.returncode else msg, p.returncode
DAYS = "Sunday Monday Tuesday Wednesday Thursday Friday Saturday".split()
def schedule(day, when, args):
    hour,minute = map(int,when.split(":")); cmd = [sys.executable,str(HERE/"week.py"),*args]
    label,index = "edge-llm-bench.week","Sun Mon Tue Wed Thu Fri Sat".split().index(day)
    print(minute, hour, "* *", index, ("cd "+shlex.quote(os.getcwd())+" && "+shlex.join(cmd)).replace("%",r"\%"))
    print(plistlib.dumps(dict(Label=label, WorkingDirectory=os.getcwd(), ProgramArguments=cmd,
          StartCalendarInterval=dict(Weekday=index, Hour=hour, Minute=minute)), sort_keys=False).decode().strip())
    said = lambda text: "'" + text.replace("'","''") + "'"     # PowerShell takes the quotes out of a line of schtasks that names C:\Program Files
    print(f"Register-ScheduledTask {label} -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek {DAYS[index]} -At {when}) "
          f"-Action (New-ScheduledTaskAction {said(cmd[0])} {said(sp.list2cmdline(cmd[1:]))} {said(os.getcwd())})")
class Busy(Exception): pass
def lock(stack, file):
    if file.is_symlink() or file.exists() and file.stat().st_nlink!=1: raise ValueError(f"{file} is a link. Move it away and retry.")
    file.parent.mkdir(parents=True,exist_ok=True)
    f = stack.enter_context(file.open("a+b")); f.seek(0)
    try:
        if WIN: import msvcrt; msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else: import fcntl; fcntl.flock(f,fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError,PermissionError):
        f.seek(1)
        raise Busy(f"{f.read().decode(errors='replace')} since {datetime.fromtimestamp(file.stat().st_mtime)}")
    stamp = f.read()
    if not (b" week ".startswith(stamp) or re.fullmatch(rb" week \d+",stamp)):
        raise ValueError(f"{file} holds something else. Move it away and retry.")
    f.truncate(0); f.write(f" week {os.getpid()}".encode()); f.flush()
def inside(root,lists,before=None):
    """Keep the extra numbers in memory. Only make.py writes the page."""
    from next import choose, read, watch
    launches,_ = read.read(root,lists)
    view,_,_ = choose.choose(launches,lists,dict(inside=True))
    return view,watch.watch(view,lists,before)
def results(a,whole=False):
    if hasattr(a,"judging"): return a.judging
    if (a.page/"watch.json").exists():
        return page(a.page,whole)
    return None,None
def page(folder,whole=True):
    view,watch = (read(folder/name) for name in ("view.json","watch.json"))
    if not whole: return view,watch
    # A complete JSON document can still refer to numbers from another page.
    try:
        numbers = view["numbers"]
        if not isinstance(numbers,dict) or not all(isinstance(part,list) for part in
                (view["rows"],watch["pairs"],watch["changes"],watch["again"],watch["new"])): raise ValueError
        if any(type(i)!=int or not 0<=i<len(watch["changes"]) for i in watch["new"]): raise ValueError
        cells = {}
        for row in view["rows"]:
            for key in ("id","machine","processor","model","task"):
                if not plan._name(row[key]): raise ValueError
            for name,cell in row["cells"].items():
                if not isinstance(cell["all"],list): raise ValueError
                ids = cells[row["id"],name] = set(cell["all"])
                for i in ids:
                    n = numbers[str(i)]
                    if n["runtime"]!=name or not isinstance(n["values"],dict): raise ValueError
                    if not isinstance(n["file"],dict) or "mark" not in n["file"]: raise ValueError
                    if not isinstance(n["conditions"],dict) or not isinstance(n.get("settings",{}),dict): raise ValueError
                    if not isinstance(n["day"],str) or not isinstance(n["session"],str): raise ValueError
                    if n["release"] is not None and not isinstance(n["release"],str): raise ValueError
        for p in watch["pairs"]:
            if not {"call","measure"}<=p.keys() or not {p["old"],p["new"]}<=cells[p["row"],p["runtime"]]:
                raise ValueError
        for p in watch["changes"]:
            if not {"way","measure"}<=p.keys() or not {p["from"],p["to"]}<=cells[p["row"],p["runtime"]]:
                raise ValueError
        for p in watch["again"]:
            if not p["olds"] or not {p["new"],*p["olds"].values()}<=cells[p["row"],p["runtime"]]:
                raise ValueError
    except (AttributeError,KeyError,TypeError,ValueError):
        raise ValueError(f"{folder} is not a whole page") from None
    return view,watch
def aside(folder,say,why="was damaged"):
    old = folder.with_name(f"{folder.name}-damaged-{now():%Y-%m-%d-%H%M%S}")
    if old.exists() or old.is_symlink(): old = old.with_name(old.name+"-"+uuid.uuid4().hex)
    folder.rename(old); say.append(f"The page {why}. It lies in {old} now, and a new one is made.")
def rebuild(root,folder,say):
    """make.py changes no page that is not as it left it. One that was cut, by a full disk for example, or that was copied here from
    another place or changed by hand, is kept beside the new one. A folder that holds anything else stays as it is."""
    listed = folder/".next-make.outputs"
    if listed.is_file():
        try: page(folder)
        except (OSError,ValueError,AttributeError): aside(folder,say)
    command = HERE/"make.py","--records",root,"--out",folder
    try: call(*command)
    except ValueError as exc:
        # " is incomplete because ": what a stopped build left beside the page is at fault, not the page.
        if f"changed since {listed.name} was written" not in str(exc) or " is incomplete because " in str(exc) or not listed.is_file(): raise
        aside(folder,say,"is not as the bench left it, perhaps a copy")
        call(*command)
def now(): return datetime.now().astimezone()
def stamp(t): return datetime.fromisoformat(t.replace("Z","+00:00")).timestamp()
def read(path): return json.loads(path.read_bytes())
def checked(d):
    if isinstance(d.get("error"),str): raise ValueError(d["error"])
    return d
def sentence(c):
    said = [x for v in c["facts"].values() for x in (v if isinstance(v,list) else [v]) if x is not None]
    what = f"needs {c['percent']:.0f} percent {'more' if c['way']=='slower' else 'less'} memory" if c["measure"].startswith("memory") else f"{c['way']} by {c['percent']:.0f} percent"
    return f"{c['runtime']} {what}, {c['measure']}: "+", ".join(map(str,said))
def shown(v): return f"{v:.0f}" if v>=99.95 else f"{v:.3g}"
def belongs(lists,name,runtime,numbers):
    entries = getattr(lists,"_optional",{}) | lists.get("runtimes",{})
    entry = entries.get(name,{})
    if entry.get("runtime",name)!=runtime: return False
    if "runtime" in entry: return all(n.get("program")==name for n in numbers)
    return not any(entries.get(n.get("program"),{}).get("runtime")==name for n in numbers)
def speed(name,o,again,watch,view,lists,sittings=()):   # Summarize the speed comparison for one measurement order run during this invocation.
    new,old = (t and t[:19] for t in (o["cause"]["new"],o["cause"]["old"]))
    if not old:
        return f"{name} {new}: "+("started a run for the previously missing files" if o["cause"].get("only") else
                                  "measured again, alone" if again else
                                  "first release here, no earlier run to compare")
    numbers,kinds,found = view["numbers"],{m["id"]:n for n,m in enumerate(view.get("measures",[]))},[]
    rows = {r["id"]:n for n,r in enumerate(view["rows"]) if r["machine"]==o["wanted"]["machine"]}
    same = lambda i,t: one(lists,name,numbers[str(i)]["release"])==one(lists,name,t)
    def measured(n):
        if n.get("session") not in sittings: return False
        if name!="mlx-swift": return True
        way = n.get("watch",{}).get("way",n.get("way",{}))
        return way.get("runner")=="next/run.py" if way else str(n.get("command","")).startswith("python3 next/run.py --runtime "+name+" ")
    for p in watch.get("pairs",[]):
        if p["measure"] not in kinds or p["row"] not in rows: continue
        if not belongs(lists,name,p["runtime"],(numbers[str(p[k])] for k in ("old","new"))): continue
        if not all(measured(numbers[str(p[k])]) for k in ("old","new")): continue
        if not (same(p["old"],o["cause"]["old"]) and same(p["new"],o["cause"]["new"])): continue
        a,b = (numbers[str(p[k])]["values"].get(p["measure"],{}).get("v") for k in ("old","new"))
        if not (a and b): continue
        sure = p["call"] in ("slower","faster")     # For the first available measure, prefer the largest confirmed change, then use page order.
        found.append((kinds[p["measure"]],not sure,-abs(p["pct"] or 0)*sure,rows[p["row"]],p["call"],a,b,p.get("packages",[])))
    if not found: return f"{name} {old} -> {new}: no usable comparison for these releases on this machine"
    at,_,move,row,way,a,b,packages = min(found); m,r = view["measures"][at],view["rows"][row]
    versions = " -> ".join(packages) if packages else f"{name} {old} -> {new}"
    more = len({f[3] for f in found if f[0]==at})-1
    said = (f"{-move:.0f} percent {way}" if way in ("slower","faster") else
            "too small a move to report" if way=="small" else "not decided")
    where = ", ".join((m["label"],r["model"],r["task"],r["processor"]))
    if more and lists.get("machines",{}).get(r["machine"],{}).get("public") is not False: where += f"; {more} more in watch.json"
    return f"{versions}: {shown(a)} -> {shown(b)} {m['unit']}, {said} ({where})"
def machine(stack, serial):   # the lock that run.py holds while it measures
    import places
    try: stack.enter_context(places.hold(serial or "here"))
    except ValueError as exc: raise Busy(str(exc)) from None
def own_mark(entry, host):
    import releases
    path = Path(entry["programs"][host]["program"]).expanduser().absolute()
    if not path.is_file(): raise ValueError(f"{entry['id']}: {path.name} is not here")
    return releases.mark(path,path.parent,True)
def validate(o):
    c,w = o["cause"],o["wanted"]
    plan._require(o["form"]==1 and all((o["id"],o["why"],w["lines"],c["runtime"],c["new"],stamp(o["made"]))),"order")
    if c["rank"] is not None and not isinstance(c["rank"],list): raise ValueError("bad rank")
    groups,tags,own = plan._validate(w)[0],{c["old"],c["new"]}-{None},c["new"].startswith("sha256:")
    if len(groups)==len(w["base"]): raise ValueError("no comparison")
    if "row" in c: plan._require(plan._name(c["row"]) and plan._name(w["platform"]), "invalid row")
    for r in w["rows"]:
        q,lines = r["asked"],w["lines"]
        plan._require(all(plan._name(q[k]) for k in ("runtime","model","task","processor","file")), "invalid saved row")
        entry = lines["runtimes"][q["runtime"]]
        plan._require(isinstance(entry,dict) and isinstance(lines["files"][q["file"]],dict)
                      and isinstance(q["settings"],dict), "invalid saved lines")
        if "platform" in w:
            plan._require(isinstance(entry["programs"][w["platform"]],dict) and isinstance(lines["machine"],dict)
                          and q["task"] in lines["tasks"] and isinstance(q["conditions"],dict), "invalid saved plan")
            if "build" in q["settings"]:
                import engines
                build = q["settings"]["build"]
                plan._require(plan._name(build),"invalid saved build")
                engines.on(entry,w["platform"],build)
    for g,rows in groups.items():
        if rows[0]["id"] in w["base"]: continue
        if "row" in c and not c["old"]:
            # The releases of the other runtimes stand in the plan itself.
            tags_here = {(q["runtime"],q.get("program_mark",q["release"])) for q in (r["asked"] for r in rows)}
            same = {(q["model"],q["task"],q["processor"]) for q in (r["asked"] for r in rows)}
            plan._require(len(groups)==len(same)==1 and (c["runtime"],c["new"]) in tags_here,"wrong row")
            continue
        pair = {r["asked"]["program_mark" if own else "release"] for r in rows}
        fits = pair<=set(c["new"].split()) if own else pair==tags
        if not fits or any(r["asked"]["runtime"]!=c["runtime"] for r in rows): raise ValueError("wrong releases in "+g)
def neighbours(doc,r,same_task=False):
    q = r["asked"]
    here = doc["machine"],doc.get("unit"),q["processor"],q["settings"].get("build")
    if doc.get("platform")=="android-arm64":
        import engines
        here += (engines.launch_timing(doc,q).pauses,)  # measured durations already include these waits
    yield here,plan._identity(r)
    yield here,q["file"],q["runtime"],q["task"]
    if not same_task:
        yield here,q["file"],q["runtime"]
        size = doc["lines"]["files"][q["file"]].get("bytes")
        if size: yield here,size,q["task"]

def guess(w,q):
    """Seconds of a launch that nobody has timed here. Reading and writing a token both touch the whole file, in bytes a second of a slow machine."""
    size,task = w["lines"]["files"][q["file"]].get("bytes"),w["lines"].get("tasks",{}).get(q["task"],{})
    if not size: return 300
    prompt = task.get("prompt_tokens") or len(task.get("text") or "")/4
    return 30+size/1e8+q.get("replies",1)*size*((q.get("tokens") or 128)/4e10+prompt/4e11)

def pace_of(w,q): return "pace",w["machine"],w.get("unit"),q["processor"],q["runtime"],q["settings"].get("build")

COOLING = 7200      # seconds; places.ready() stops waiting for a phone well before this, also when all its reasons follow each other
def gap_of(w,q): return "gap",w["machine"],w.get("unit"),q["processor"],q["task"]

def paced(w,q,times):
    """The guess, shortened to twice what the slowest launch here needed of its own guess. It never grows."""
    return guess(w,q)*min(1,2*max(times.get(pace_of(w,q)) or [1]))

def seconds(w,r,times,minimum=False):
    import engines, run
    q = r["asked"]
    pause = r.get("rest",w.get("rest")) or 0
    def short():
        return (min(pause,run.BRIEF) if w.get("start_before") else pause) + (0 if minimum else w.get("limit") or paced(w,engines.one_token(q),times))
    # Recorded durations start after the uncounted start and its rest. Before that start the rest is brief.
    # An Android phone is also given time to cool before a launch. Reserve for the slowest of the last five runs
    # with such waits: a row that the end of the night cuts is measured from its start again.
    cooling = sorted(times.get(gap_of(w,q),()))[-5:] if w.get("platform")=="android-arm64" and not minimum else []
    outside = max([pause,*(wait for _,wait in cooling)]) + (short() if w.get("start_before") else 0)
    # An iPhone can have one more, after an install: one reply, where the launch asks for all of them.
    starts = 1 + (1/q.get("replies",1) if w.get("platform")=="ios-arm64" and not minimum else 0)
    for k in neighbours(w,r,same_task=True):
        if times.get(k): return starts*statistics.median(times[k])+outside
    timing = engines.launch_timing(w,q)
    # A row shares one folder. Spread its single preparation and the following rest over its launches.
    if timing.keep: outside += short() / max(1,len(r["launches"]))
    if minimum: return timing.pauses+outside
    estimate = (w.get("limit") or paced(w,q,times))+timing.pauses
    other = next((statistics.median(times[k]) for k in neighbours(w,r) if times.get(k)),estimate)
    return starts*min(estimate,other)+outside

def durations(f,doc,times):
    rows,starts = {x["id"]:r for r in doc["rows"] for x in r["launches"]},{}
    gaps,free = defaultdict(list),None
    for e in plan._objects(f/"events.jsonl",[],plan._event):
        lid = e.get("launch")
        if e["what"]=="began":
            starts[lid] = e["at"]
            if free and doc.get("platform")=="android-arm64":
                with suppress(ValueError,KeyError,TypeError):
                    r,gap = rows[lid],stamp(e["at"])-stamp(free)
                    # A longer gap is no wait of this tool, for example a phone that was away.
                    if 0<=gap<=(r.get("rest",doc.get("rest")) or 0)+COOLING: gaps[gap_of(doc,r["asked"])].append(gap)
        elif e["what"]=="ended" and lid in starts:
            with suppress(ValueError,KeyError,TypeError):
                dt = stamp(e["at"])-stamp(starts.pop(lid))
                if dt>=0:
                    for k in neighbours(doc,rows[lid]): times[k].append(dt)
                    q = rows[lid]["asked"]
                    if doc["lines"]["files"][q["file"]].get("bytes"): times[pace_of(doc,q)].append(dt/guess(doc,q))
        free = e["at"] if e["what"]=="ended" else None      # a run that stopped and went on later did not wait in between
    for k,waits in gaps.items(): times[k].append((plan._made(doc),statistics.mean(waits)))      # a run needs the sum of its waits
def cost(w,r,times,minimum=False):
    duration = seconds(w,r,times,minimum=True) if minimum else seconds(w,r,times)
    return len(r["launches"])*duration

def fit(w,folders,cannot,times,left,window=None,timing=False,tries=2):
    rows = checked(plan.again(w,folders,tries,cannot)).get("rows",[])
    costs,base = defaultdict(float),0
    for r in rows:
        t = cost(w,r,times)
        if r["id"] in w["base"]: base += t
        else: costs[r["group"]] += t
    for group,needed in costs.items():
        if timing and needed>left:      # only a row that had its turn for this may start on its shortest time
            needed = sum(cost(w,r,times,minimum=True) for r in rows if r["group"]==group)
        left -= needed
        # Selector orders have always left time to spare. A nightly row can fill the window.
        if left<base or left==base and window is None:
            for r in rows:
                if r["group"]==group: cannot[r["id"]] = f"too late today, shortest needs {min(costs.values())+base:g}s"
def planned(cmd,lists,a,waiting,idle,say,baseline=None):   # Replan if fetching can supply a missing file digest for matching completed work.
    said,odd,name = [],[],cmd[cmd.index("--runtime")+1]
    asked = cmd[cmd.index("--release")+1:] if "--release" in cmd else []      # always the last words
    def ask():
        local = ["--installed-only"] if name in getattr(a,"local",{}) else []
        w,groups = json.loads(call(HERE/"run.py",*local,*cmd,"--plan-only",timeout=300,said=said)[0]),defaultdict(list)
        for r in w["rows"]:
            if r["id"] not in w["base"] and "program_mark" not in r["asked"]: groups[r["group"]].append(r["asked"])
        odd[:] = []
        for g,has in groups.items():        # what only one of the two releases can do is no comparison
            lost = [t for t in asked if one(lists,name,t) not in {one(lists,name,q["release"]) for q in has}]
            if not lost: continue
            why = ": ".join([f"no row for release {', '.join(lost)}",*(x for x in said if any(t in x for t in lost))])
            odd.append(" ".join([name,*(has[0][k] for k in ("model","task","processor"))])+f" is left out, {why}")
            if baseline and len(asked)==2 and asked[-1] in lost and one(lists,name,baseline)==one(lists,name,asked[0]):
                raise ValueError("broken: "+odd[-1])
            w["rows"] = [r for r in w["rows"] if r["group"]!=g]
        if odd and all(r["id"] in w["base"] for r in w["rows"]): raise ValueError(odd[0])
        return numbered(w)
    w = ask()
    if a.dry_run: say += odd; return w,[],said
    import fetch
    lost,known = {},lambda r: str(r["asked"]["file_mark"]).startswith("sha256:")
    with ExitStack() as hold:
        machine(hold,a.on)
        for k in w["lines"]["files"]:
            try: fetch.fetch(lists["files"][k])
            except Exception as exc:
                if HALT: raise KeyboardInterrupt
                lost[k] = str(exc)
        if "by_file" in w["lines"]["runtimes"][name]:
            import run
            off = {}
            run.check_passes(w,off,[x for x in cmd if x.startswith("reply=")],lost)
            lost.update({r["asked"]["file"]:off[l["id"]][2] for r in w["rows"] for l in r["launches"] if l["id"] in off})
    if any(not known(r) and r["asked"]["file"] not in lost for r in w["rows"]):
        w = ask()
    say += odd
    for r in w["rows"]:
        if not known(r): lost.setdefault(r["asked"]["file"],"nobody can tell its content")
    waiting += [dict(what=f"{name} {k}",why=why) for k,why in lost.items()]
    gone = {r["group"] for r in w["rows"] if r["asked"]["file"] in lost}
    if any(r["id"] in w["base"] and r["group"] in gone for r in w["rows"]): gone = {r["group"] for r in w["rows"]}
    own = [r["id"] for r in w["rows"] if "program_mark" in r["asked"] and r["id"] not in w["base"]]
    if "--release" in cmd and own:
        idle.append(f"{name}: a build of this computer has no release, {len(own)} rows are left out")
        w["rows"] = [r for r in w["rows"] if r["id"] not in own]
    lost = sorted({r["asked"]["file"] for r in w["rows"] if r["group"] in gone and r["id"] not in w["base"]})
    w["rows"] = [r for r in w["rows"] if r["group"] not in gone]
    return numbered(w),lost,said
def numbered(w):
    if all(r["id"] in w["base"] for r in w["rows"]): w["rows"] = []
    for at,x in enumerate(sorted((x for r in w["rows"] for x in r["launches"]),key=lambda x:x["at"]),1): x["at"] = at
    return w
def order(cause,why,w,said):     # Keep the planning messages from run.py, including the reasons for any omissions.
    o = dict(form=1,id=uuid.uuid4().hex,made=now().isoformat(),cause=cause,why=why,wanted=plan.for_machine(w),said=said)
    validate(o); return o
def join(plans):   # the rows of several plans as one plan
    import engines
    out,at = {**plans[0],"rows":[],"base":[],"lines":dict(plans[0]["lines"],runtimes={})},0
    for n,w in enumerate(plans):
        for k,v in w["lines"].items():
            if k=="runtimes": engines.merge(out["lines"],k,v,"lines")
            elif isinstance(v,dict): out["lines"][k] = {**out["lines"].get(k,{}),**v}
        for r in w["rows"]: r.update(id=f"w{n}-{r['id']}",group=f"w{n}-{r['group']}"); out["rows"].append(r)
        out["base"] += [f"w{n}-{b}" for b in w["base"]]
        for x in sorted((x for r in w["rows"] for x in r["launches"]),key=lambda x:x["at"]):
            at += 1; x.update(id=f"w{n}-{x['id']}",at=at)
    return out
def one(lists,name,text):   # one release may be written in two ways, and with its build in the text
    from read_lists import release_of
    return text and release_of(lists,name,text)[0]
def pin_order(day,line):
    return [*map(int,day.split("-")), *((line or {}).get("order") or [])]
def withdrawn(lists,name,text):
    """`"order":null` in the list `releases` says that this is no release. Its trial ends there, and a later one takes its turn."""
    from read_lists import release_id
    runtime, pins = release_id(lists,name), lists.get("packages",{})
    pin = pins.get((name,text)) or pins.get((name,one(lists,name,text)),{})
    if pin.get("state")=="pinned": return False      # its day is its place, so its line has no order
    return any(line.get("order",()) is None and r==runtime and one(lists,name,tag)==one(lists,name,text) for (r,tag),line in lists.get("releases",{}).items())
def place(lists,name,text):   # which of two releases is the later one
    from read_lists import release_id
    line = lists.get("releases",{}).get((release_id(lists,name),text))
    pins = lists.get("packages",{})
    pin = pins.get((name,text)) or pins.get((name,one(lists,name,text)),{})
    if pin.get("state")=="pinned": return tuple(pin_order(pin["day"],line))
    if line: return tuple(line.get("order") or ())
    told = re.match(r"b?(\d+(?:\.\d+)*)",one(lists,name,text))
    return tuple(map(int,told[1].split("."))) if told else ()
def spelled(lists,name,plans):   # each release as the plan writes it, which is its publisher's way
    return {one(lists,name,r["asked"]["release"]):r["asked"]["release"] for w in plans
            for r in w["rows"] if r["id"] not in w["base"]}
def iphone_over(a,exc):
    if not a.on: return False
    import iphone
    return iphone.over(str(exc))

def wished(name,entry,last,orders,cutoff,a,on,lists,idle,say,waiting,baseline=None):
    if not (last and entry.get("releases")): return
    view,watch = results(a)
    if not view: return
    import engines, releases
    from read_lists import release_of
    again,pairs = watch.get("again",[]),defaultdict(dict)
    rows,files = {r["id"]:r for r in view["rows"]},{f["mark"]:k for k,f in lists["files"].items() if f.get("mark")}
    for r in (r["asked"] for o in orders for r in o["wanted"]["rows"]):
        if r["file"] in lists["files"]: files.setdefault(r["file_mark"],r["file"])
    text = lambda t: release_of(lists,name,t)
    held = [(one(lists,name,o["cause"]["old"]),one(lists,name,o["cause"]["new"]),x)
            for o in orders if stamp(o["made"])>cutoff for x in o["cause"].get("again",[])]
    given = dict(x.split("=",1) for x in a.fact or [])
    def program(number, build=None):
        build = number.get("settings",{}).get("build") or build
        if "build" in given: return build
        default = entry.get("programs",{}).get("android-arm64",{}).get("program")
        return engines.variant_settings(number.get("program", default), dict(build=build)).get("build")
    said = lambda v: str(v).lower() if isinstance(v,bool) else str(v)
    for e in again:
        row = rows[e["row"]]
        if row["machine"]!=last["wanted"]["machine"]: continue
        if not belongs(lists,name,e["runtime"],(view["numbers"][str(i)] for i in (e["new"],*e["olds"].values()))): continue
        if any(getattr(a,k) and row[k] not in getattr(a,k) for k in ("model","task","processor")): continue
        nights,after = e.get("nights",0),e.get("after")     # two nights in turns are all that is ever asked for
        if nights>1: continue
        if after and stamp(after)>now().timestamp():
            idle.append(f"{name} {' -> '.join(e['releases'])} once more after {after}"); continue
        n = view["numbers"][str(e["new"])]; file,kind = n["file"],n.get("conditions",{})
        both = []
        for t in (n,*(view["numbers"][str(k)] for k in {*e["olds"].values()})):
            tag, build = text(t["release"])
            both.append((t["release"],tag,program(t,build)))
        (_,new,build),(_,old,_),*_ = both
        if baseline and (old!=one(lists,name,baseline) or any(one(lists,name,o["cause"]["new"])==new and
                one(lists,name,o["cause"]["old"])==old and "again" not in o["cause"] for o in orders)): continue
        why = (f"{len(both)-1} older releases" if len({x[1] for x in both[1:]})>1 else "one release" if old==new else
               " and ".join(sorted({str(x[2]) for x in both}))+" are two programs" if len({x[2] for x in both})>1 else
               f"{file.get('name')} is not in the lists" if file["mark"] not in files else "")
        if why: idle.append(f"{name} {old} -> {new} not once more, {why}"); continue
        told = {**({"context":n["context"]} if n.get("context") else {}),**{k:v for k,v in kind.items() if v!="usual"},
                **n.get("settings",{}),**({"build":build} if build else {})}
        if not build: told.pop("build",None)
        if any(k not in told or said(told[k])!=v for k,v in given.items()): continue
        facts = [f"{k}={said(v)}" for k,v in sorted(told.items())
                 if k in lists.get("facts",{}) and k not in ("reply","bits") and v not in (None,"usual")]
        cell = [row["model"],row["task"],row["processor"],files[file["mark"]],kind,file["mark"],nights]
        if (old,new,[*cell,facts]) not in held:
            pairs[(*(place(lists,name,x[0]) for x in both[:2]),new,old)].setdefault(json.dumps(facts),[]).append(cell)
    lost,o = [],None
    for (rank,_,new,old),ways in sorted(pairs.items(),reverse=True):   # the first pair that can be planned here
        plans,cells,told = [],[],[]
        for facts,some in ways.items():
            facts = json.loads(facts); picked = [w for k,vs in zip(("model","task","processor","file"),zip(*some))
                                                 for w in ("--"+k,*dict.fromkeys(vs))]
            def of(r):      # the wishes that this row answers, their content and settings too: a launch of several replies
                q = r["asked"]; want = dict(x.split("=",1) for x in facts)         # answers for the first and for the later
                mine = [q[k] for k in ("model","task","processor","file")]
                bare = lambda c: {k:v for k,v in c.items() if k!="reply"}
                kind = lambda c: bare(c)==bare(q["conditions"]) if q.get("replies",1)>1 else c==q["conditions"]
                content = lambda m: m==q["file_mark"] or not m.startswith("sha256:")
                same = program(q)==want.get("build") and \
                       all(said(q["settings"].get(k,v if k!="context" else None))==v for k,v in want.items())
                return [c for c in some if same and c[:4]==mine and kind(c[4]) and content(c[5])]
            try:
                if name in getattr(a,"local",{}): gone = [t for t in (old,new) if all(t!=one(lists,name,r.name) for r in a.local[name])]
                else: gone = [t for t in (old,new) if not (release := releases.named(entry,t)) or not getattr(release,"there",True)]
                if gone: raise ValueError(f"there is no {gone[0]}")
                w,_,said_ = planned([*on,"--runtime",name,*picked,*(["--fact",*facts] if facts else []),"--release",old,new],
                              lists,a,waiting,idle,say,baseline)
                w["rows"] = [r for r in w["rows"] if r["id"] in w["base"] or of(r)]
                got = [c for r in w["rows"] if r["id"] not in w["base"] for c in of(r)]
                cells += [[*c,facts] for c in some if c in got]
                if got: plans.append(w); told += said_
                lost += [f"{' '.join(c[:3])} with {json.dumps(c[4])}" for c in some if c not in got]
            except Exception as exc:
                if iphone_over(a,exc): raise
                idle.append(f"{name} {old} -> {new} not once more, {exc}")
        try:
            if plans:
                tags = spelled(lists,name,plans)
                o = order(dict(runtime=name,new=tags[new],rank=list(rank),old=tags[old],again=cells),
                          f"{name}: {tags[old]} -> {tags[new]} once more to check a possible regression",join(plans),told); break
        except Exception as exc:
            if iphone_over(a,exc): raise
            idle.append(f"{name} {old} -> {new} not once more, {exc}")
    if lost: say.append(f"{name}: {len(lost)} not once more, run.py cannot measure "+lost[0]+", ..."*(len(lost)>1))
    return o
def stopped(entry,host,build,tag):
    """Use the same release and build directory as the installer."""
    import engines, releases
    own = engines.on(entry,host,build)
    if tag and engines.COMES.intersection(own.get("programs",{}).get(host,{})):
        return releases.stopped(own,dict(old=None,new=tag),host)

def build_time(a,entry,host,tag):
    import releases
    spec = entry["programs"][host]
    if "built_from" in spec and getattr(a,"end",None) and (a.end-now()).total_seconds()<releases.BUILD_TIME:
        if not releases.holds(entry,spec,releases.slot(entry,tag,host)/"program",tag) and not (releases.mlx_swift(spec) and releases.cannot_build(spec)):
            raise ValueError("too late today to allow 45 minutes for a build")

def release_order(lists,name,r):
    from read_lists import release_id
    line = lists.get("releases",{}).get((release_id(lists,name),r.name))
    if getattr(r,"state",None) == "pinned":      # its day is its place, and its line in `releases` has no order
        return pin_order(r.day,line)
    if withdrawn(lists,name,r.name): return
    return line.get("order") if line else r.order       # what a list says goes before the name

def published(entry,host,builds,lists,dry,tell,also=()):
    import engines, releases
    spec = entry["programs"][host]
    several = engines.has_sets(spec)
    late = Event(); options = dict(book=lists,dry=dry,tell=tell) if several else {}
    if engines.android_driver(spec): options["names"] = ["newest",*filter(None,also)]
    with ThreadPool(1,lambda: setattr(current_thread(),"late",late)) as pool:
        # The thread shares what the publisher has answered in this run.
        try: return pool.apply_async(copy_context().run,(releases.known,entry,None,host,builds),options).get(NET)
        except TooSlow:
            late.set()
            if engines.android_driver(spec):
                here = releases.android_installed(entry,host,lists.get("packages",{}))
                if not here: raise
                releases.old_answers[entry["id"]] = "Release check timed out. Using the installed Android packages"
                tell(releases.old_answers[entry["id"]]+".")
                options["names"] = [r.name for r in here]
                return releases.known(entry,None,host,builds,**options)
            names = releases.settled(entry,lists) if "built_from" in spec else []
            if not names: raise
            releases.old_answers[entry["id"]] = "GitHub answers slowly. This start goes by the releases that the shared list has settled"
            tell(releases.old_answers[entry["id"]])
            return releases.known(entry,None,host,builds,names=names,**options)

def discover(name,entry,last,orders,cutoff,args,lists,idle,a,host,waiting,builds,status,say,baseline=None):
    import engines, releases
    old,extra,rank,source = last and last["cause"]["new"],"",None,entry.get("releases")
    if baseline: old = baseline
    key = lambda t: one(lists,name,t)
    if source:
        spec = entry["programs"][host]
        several = engines.has_sets(spec)
        def tell(why): say.append(f"{name}: {why}")
        known = getattr(a,"local",{}).get(name)
        if known is None: known = published(entry,host,builds,lists,a.dry_run,tell,(old,))
        elif old and not any(key(old)==key(r.name) for r in known): old = baseline = None
        early = isinstance(source,dict) and source.get("early")      # as run.py takes them
        known = [r for r in known if early or not r.early]
        if not known: raise ValueError(name+" has no releases")
        order_of = lambda r: release_order(lists,name,r)
        known.sort(key=lambda r: order_of(r) or [],reverse=True)
        if several:
            with ExitStack() as hold:
                if not a.dry_run: machine(hold,a.on)
                try:
                    chosen,_ = releases.first_usable(entry,known,host,tell,install=not a.dry_run,
                                                     before=lambda tag: build_time(a,entry,host,tag))
                except (ValueError, OSError) as why:
                    if "built_from" not in spec and not releases.android_driver(spec) and not isinstance(why,releases.BadRelease): raise
                    return waiting.append(dict(what=name,why=str(why)))
            top = known.index(chosen)
            for note in chosen.notes: tell(note)
            live = {key(r.name):r for r in known if r.there}
            if old and key(old) not in live:
                if any(r.state=="unbuilt" and key(r.name)==key(old) for r in known): baseline = None
                if baseline: return waiting.append(dict(what=name,why=f"standard {old} has no live files"))
                if not any(key(old)==key(r.name) for r in known): tell(f"{old} has no live files")
                last = next((o for o in reversed(orders) if "again" not in o["cause"]
                             and key(o["cause"]["new"]) in live and status(o)=="done"),None)
                old = last and last["cause"]["new"]
        else:
            top = next((n for n,r in enumerate(known) if r.there),len(known))
            if top: extra = f" ({', '.join(r.name for r in known[:top])} has no files for {host} yet)"
            if top==len(known): return waiting.append(dict(what=name,why=extra[2:-1]))
        new,rank,tags = known[top].name,order_of(known[top]),[r.name for r in known]; keys = [*map(key,tags)]
        wait = orders[-1]["cause"] if orders else {}
        if wait.get("rank") and rank and wait["rank"]>rank and "again" not in wait and status(orders[-1])=="open":
            return idle.append(f"{name} {wait['new']} waits{extra}")
        if old and key(new)!=key(old):
            if baseline:
                prev = order_of(known[keys.index(key(old))]) if key(old) in keys else list(place(lists,name,old))
                if not (prev and rank): return idle.append(f"{name}: cannot tell which release is newer")
            else: prev = last["cause"]["rank"]
            unknown = all(key(new) not in map(key,(o["cause"]["new"],o["cause"]["old"])) for o in orders)
            if not (rank>prev if rank is not None and prev is not None else unknown):
                return idle.append(f"{name} {new} not newer than {old}{extra}")
            skipped = tags[top+1:keys.index(key(old)) if key(old) in keys else None]
            if key(old) not in keys: extra += f" ({old} outside known releases)"
            if skipped: extra += " skipping "+", ".join(skipped)
    else: new = " ".join(sorted({own_mark(engines.on(entry,host,b),host) for b in builds}))
    young,left = last and stamp(last["made"])>cutoff,[]
    comparing = baseline and key(new)!=key(old)
    if young and key(new)==key(last["cause"]["new"]) and (not comparing or key(old)==key(last["cause"]["old"])):
        # Files that could not be had when its order was made.
        left = [k for k in last["cause"].get("without",[]) if k in lists["files"]]
        if not left: return idle.append(f"{name} {new[:19]}{extra}")
        old = last["cause"]["old"]
    elif not comparing and (baseline or not source or not young): old = None
    if source and several and old:
        if key(old) not in live: old = None
        else:
            for note in live[key(old)].notes: tell(note)
    same = lambda c: "again" not in c and [key(c["new"]),key(c["old"]),c.get("only",[])]==[key(new),key(old),left]
    if any(same(o["cause"]) and (comparing or stamp(o["made"])>cutoff) for o in orders): return idle.append(f"{name} {new}{extra}")
    pick = (["--file",*left] if left else [])+(["--release",*filter(None,[old,new])] if source else [])
    w,lost,said = planned([*args,"--runtime",name,*pick],lists,a,waiting,idle,say,baseline)
    if not w["rows"] or left and lost: return      # what was left out comes back whole, or waits
    if source: names = spelled(lists,name,[w]); new,old = (names.get(key(t),t) for t in (new,old))
    more = {k:v for k,v in (("only",left),("without",lost)) if v}
    return order(dict(runtime=name,new=new,rank=rank,old=old,**more),f"{name}: {old or 'alone'} -> {new}{extra}",w,said)
def second(name,line,group,status,scores,lists,view,watch,past,selector):
    import standard
    baseline = line["release"]
    key = lambda t: one(lists,name,t)
    pairs = defaultdict(list)
    for o in reversed(group):
        c = o["cause"]
        if key(c["old"])==key(baseline) and status(o)!="open" and any(d["state"] in ("done","given-up") for d in o["debt"].values()):
            pairs[key(c["new"]),tuple(c.get("only",[]))].append(o)
    for tried in pairs.values():
        if standard.wrong_answer(tried,scores): continue
        if view:
            standard.judge(lists,line,tried,scores,view,watch,name,selector=selector,past=past,cpus=selector[2])
            o = next((item for item in tried if item.get("passed") is False),None)
            if not o: continue
        else:
            o = tried[0]
            if "again" in o["cause"] and status(o)=="done": continue
        if standard.too_soon(tried,scores,now()): continue
        c = o["cause"]
        return order(dict(c,again=[]),f"{name}: {baseline} -> {c['new']} once more",o["wanted"],[])

def work(lists,host,a,orders,errors,machine=None):
    """Keep one order across processors unless their standards differ."""
    import engines, read_lists
    runtimes = lists.get("runtimes",{})
    active = lists.get("standards") or getattr(lists,"bad_standards",None)
    machines = lists.get("machines",{})
    if machine is None and (active or any(m.get("public") is False for m in machines.values())):
        import places
        if a.on:
            import iphone
            here = iphone.phone(a.on,True)
        else: here = places.Here()
        try:
            a.facts = here.facts()
            machine = read_lists.machine_id(lists,a.facts.get("machine",host))
        finally: here.release()
    a.private = machines.get(machine,{}).get("public") is False
    if active:
        import standard
        lines = list(standard.history(lists))
        errors.extend(error for _,_,error in lines if error)
        kind,day = read_lists.KINDS[host.split("-")[0]],standard.day(now())
    for name in dict.fromkeys([*runtimes,*orders]):
        group,e = orders[name],runtimes.get(name,{})
        if not active or host not in e.get("programs",{}):
            yield name,group,None,a.processor
            continue
        group = [o for o in group if o["wanted"]["machine"]==machine]
        entry = engines.on(e,host)
        spec = entry["programs"][host]
        program = engines.counted_by(entry,spec) or engines.program_name(entry,spec["program"])
        scopes = {}
        processors = dict.fromkeys(p for p,b in engines.ways(e,host))
        for cpu in processors:
            try:
                line = standard.for_place(lists,entry.get("runtime",name),machine,day,cpu,program,kind,lines)
                scopes.setdefault(line and line.get("processor"),(line,[]))[1].append(cpu)
            except ValueError: continue     # already reported with the line number
        for line,cpus in scopes.values():
            selected = [p for p in cpus if not a.processor or p in a.processor]
            if not selected: continue
            if line and name not in getattr(a,"local",{}) and (not a.runtime or name in a.runtime or group):
                try: standard.check_release(lists,line,entry)
                except Exception as exc:
                    errors.append(str(exc))
                    continue
            relevant = [o for o in group if all(r["asked"]["processor"] in cpus for r in o["wanted"]["rows"]
                                                if r["id"] not in o["wanted"]["base"])]
            if line and "since" in line:   # a rollback starts a new comparison with the same releases
                relevant = [o for o in relevant if standard.day(plan._made(o))>=line["since"]]
            yield name,relevant,line,None if len(cpus)==len(processors) else cpus

def tick(a,ans,say,idle,moved,stack,night=None):
    import read_lists, engines, fetch, releases
    from places import replace_note
    root,dry,errors,cutoff = a.results,a.dry_run,ans["errors"],now().timestamp()-28*86400
    store = root/"orders"
    arch = "arm64" if platform.machine().lower() in ("arm64","aarch64") else "x64"
    host = "android-arm64" if a.on else ("mac" if sys.platform=="darwin" else platform.system().lower())+"-"+arch
    if a.on:
        import iphone
        if device := iphone.find(a.on):
            host, a.on = iphone.PLATFORM, device
    on = ["--on",a.on] if a.on else []
    cleanup = ["--make-room-on-iphone"] if host=="ios-arm64" and night and night.get("make_room_on_iphone") else []
    paused,whose = defaultdict(list),{}      # paused: finished with a pause that the lists no longer ask for
    removed,a.gone = [],False      # gone: nothing more can be measured on the iPhone, so the rest waits for the next night
    seats,asked,times,orders,seen,fresh = {},{},defaultdict(list),defaultdict(list),set(),set()
    rules = ()      # the nightly list alone has some
    dates,scores,latest,report,evenings,past = {},{},{},[],defaultdict(list),defaultdict(set)
    measured = defaultdict(dict)
    unread,loaded = {},{}      # files that a release of a program could not load: {(program, release, file): (sitting, night, why)}, and the last sitting in which it did
    def tries(o):      # several starts in one night are one try, and a second try of one start is none, also when it is noon by then
        return TRIES+len(evenings[o["id"]])-len(set(evenings[o["id"]])-{None})
    try:
        lists = read_lists.read(); runtimes = lists.get("runtimes",{})
        for fault in getattr(lists,"faults",[]):
            if "nights.jsonl:" in fault or "every needs" in fault: raise ValueError(fault)
            if "standards.jsonl:" in fault or "packages.jsonl:" in fault or " names no runtime: " in fault: errors.append(fault)
    except Exception as exc: errors.append(str(exc)); return 2
    listed = "nights" in lists and not (a.runtime or a.model or a.task or a.processor or a.fact)
    if "nights" in lists: import nights
    if listed:
        import run, standard
        if not a.dry_run: run.left_behind()      # before anything asks how much room there is
        a.other_orders = []
        if not hasattr(a,"start"): a.start = now()
        evening = standard.night(a.start).isoformat()
        if a.end is None: a.end = a.start+timedelta(minutes=270)
        device = iphone.phone(a.on,True) if a.on else run.Here()
        try: facts = device.facts()
        finally: device.release()
        local,rules = nights.here(lists,facts,host)
        def ours(doc): return doc["machine"]==local["id"] and doc.get("unit")==facts.get("unit")

    a.local = {n:releases.installed_finals(e,host,evening if listed else None) for n,e in runtimes.items()
               if e.get("optional") and n not in (a.runtime or [])}
    def available(w):
        for q in (r["asked"] for r in w["rows"]):
            name = q["runtime"]
            if name in (a.runtime or ()): continue
            if name in a.local or w["lines"].get("runtimes",{}).get(name,{}).get("optional"):
                if not any(v.name==q["release"] for v in a.local.get(name,())): return False
        return True
    def today(doc,of=None):
        """The same plan with what the lists, or another plan, ask of every launch."""
        import run
        asked = of or run.launch_settings(lists,doc["machine"],doc.get("platform",host),lists.get("machines",{}).get(doc["machine"],{}).get("kind"))
        return {**{k:v for k,v in doc.items() if k not in run.LAUNCH},**{k:asked[k] for k in run.LAUNCH if k in asked}}
    def another(doc,of=None):
        """Would one of its rows be started another way then?"""
        other = today(doc,of)
        return any(engines.start_asked(doc,r["asked"])!=engines.start_asked(other,r["asked"]) for r in doc["rows"])
    def waited(doc,r):
        """Was this row measured with a pause between replies that the lists no longer ask for? Then it is measured anew."""
        return bool(doc.get("reply_wait")) and engines.start_asked(doc,r["asked"])[0]>0==engines.start_asked(today(doc),r["asked"])[0]

    short_wait,a.stopped = False,False
    def scan(current=None,timed_out=None):
        nonlocal short_wait
        initial = current is None
        for f in set(root.glob("*"))-seen:
            if f==store or not f.is_dir(): continue
            try:
                seen.add(f); doc = read(f/"plan.json")
                oid,sid = doc.get("week"),doc["sitting"]
                if listed and not ours(doc): continue
                past[doc["machine"]].add(sid)
                scores[sid] = dict(start=plan._made(doc),recorded=(f/"plan.json").stat().st_mtime_ns,week=oid)
                if "nights" not in lists and oid not in seats: continue
                if timed_out and oid==timed_out:
                    # Only the parent knows whether it stopped the runner for time.
                    checked(plan.append(f,dict(what="time-limit",at=now().isoformat(),why="The night reached its time limit.")))
                scores[sid].update(checked(plan.state(f,answers=bool(oid))))
                if space := scores[sid].get("space"):
                    # A disk stop counts toward neither the try limit nor the age of a measured row.
                    del scores[sid]
                    if current and oid==current["id"]: current["space"] = space
                    continue
                if not initial and host=="android-arm64":
                    import phone
                    if phone.SILENT in scores[sid]["notes"]:
                        a.stopped = True
                        errors.append(phone.SILENT)
                    if phone.ANSWERED in scores[sid]["notes"]:
                        ans.setdefault("notes",[]).append(phone.ANSWERED)
                        say.append(phone.ANSWERED)
                evening = (plan._made(doc).astimezone()-timedelta(hours=12)).date()
                if "nights" in lists:
                    made = plan._made(doc)
                    for r in doc["rows"]:
                        place = tuple(r["asked"][k] for k in ("runtime","release","file"))
                        if scores[sid]["rows"][r["id"]]["good"]: loaded[place] = max(loaded.get(place,made),made)
                        if why := scores[sid].get("unread",{}).get(r["id"]):
                            unread[place] = max(unread.get(place,(made,evening,why)),(made,evening,why))
                            continue
                        if waited(doc,r): continue
                        # A build that was measured counts on its processor, even when another build of its row failed.
                        whole = scores[sid]["groups"][r["group"]]["state"]=="whole"
                        if not whole and not scores[sid]["rows"][r["id"]]["good"]: continue
                        q = r["asked"]
                        k = nights.key(lists,doc["machine"],q,rules),q["runtime"],nights.build_of(doc,q)
                        if listed:
                            file = q["runtime"],q["processor"],q["task"],q["file"]
                            for key in (k,file,(*k,q["file"]))*whole+((q["processor"],*k[1:]),):
                                latest[key] = max(evening,latest.get(key,evening))
                        here = measured[doc["machine"],doc.get("unit"),q["runtime"]]
                        place = q["processor"],k[2],q["model"],q["task"],q["conditions"].get("bits")
                        here[place] = max(evening,here.get(place,evening))
                if a.end: durations(f,doc,times)
                if oid in seats and night is not None and scores[sid]["closed"]=="done":      # also one that no longer counts for its order is sent
                    night["finished"].add(f)
                    whose[f] = oid
                if oid not in seats or oid in asked and another(doc,asked[oid]): continue
                evenings[oid].append(None if doc.get("second_try") else evening)
                dates[oid] = max(evening,dates.get(oid,evening))
                closed = scores[sid]["closed"]; seats[oid].append(f)
                if not initial and oid==current["id"] and not a.on and closed=="done":
                    events = plan._objects(f/"events.jsonl",[],plan._event)
                    short_wait |= next((e.get("busy_timeout") is True for e in events if e["what"]=="closed"),False)
                if not initial: ans["measured"].append(doc["sitting"]); fresh.add(doc["week"])
                elif not closed:
                    if dry:
                        temp = stack.enter_context(tempfile.TemporaryDirectory())
                        f = seats[doc["week"]][-1] = shutil.copytree(f,Path(temp)/f.name)
                    checked(plan.append(f,dict(what="closed",how="abandoned",at=now().isoformat())))
            except Exception as exc: errors.append(f"{f}: {exc}")
    def status(o):
        fs = seats[o["id"]]
        if "debt" not in o: o["debt"] = checked(plan.owed(o["wanted"],fs,tries(o)))
        states = {v["state"] for v in o["debt"].values()}
        if states=={"done"}: return "done"
        w = o["wanted"]
        if not o.get("stop"):
            for q in (r["asked"] for r in w["rows"]):
                entry = w["lines"]["runtimes"][q["runtime"]]
                if why := stopped(entry,host,q["settings"].get("build"),q["release"]):
                    o["stop"] = why
                    if listed and "row" in o["cause"]: retire(o,why)      # what a person asked for waits for --again
                    break
        if len(fs)-evenings[o["id"]].count(None)>=6: o["stop"] = "6 sittings"
        if stamp(o["made"])<=cutoff: o["stop"] = "28 days old"
        return "open" if states & {"owed","busy"} and not o.get("stop") else "given_up"
    unlucky = []
    def died(o,folders):
        """A launch ended badly in a run that went to its end. Other programs that kept the machine busy are no such reason."""
        found = [scores[read(f/"plan.json")["sitting"]] for f in folders]
        return any(s["closed"]=="done" and s["rows"].get(r["id"],{}).get("state")=="short" and not s["groups"][r["group"]].get("crowded")
                   for s in found for r in o["wanted"]["rows"])
    def measure(o):
        if a.gone or a.stopped or status(o)!="open": return
        w,fs,blocked = o["wanted"],seats[o["id"]],{}
        try:
            import run
            doc = json.loads(json.dumps(w)); lost,lines = run.find_again(doc,lists),doc["lines"]
            with ExitStack() as hold:
                if not dry: machine(hold,a.on)
                for r in checked(plan.again(w,fs,tries(o))).get("rows",[]):
                    ask = r["asked"]
                    try:
                        here,build = lists["runtimes"].get(ask["runtime"]),ask["settings"].get("build")
                        own = ask.get("program_mark")
                        if own and here and own_mark(engines.on(here,host,build),host)!=own:
                            o["stop"] = "its program changed"; return
                        if why := lost.get(ask["runtime"]) or lost.get(ask["file"]): raise ValueError(why)
                        e = engines.for_row(lines,host,ask)
                        if own:
                            if own_mark(e,host)!=ask["program_mark"]: o["stop"] = "its program changed"; return
                        elif not dry and ask["runtime"] not in a.local:
                            import releases
                            build_time(a,e,host,ask["release"])
                            releases.program_of(e,releases.fetch(e,ask["release"],host),host)
                        if not dry: fetch.fetch(fetch.planned(lines["files"][ask["file"]],ask["file_mark"]))
                    except Exception as exc:
                        if HALT: raise KeyboardInterrupt
                        if space := fetch.shortage(exc):
                            o["space"] = space
                            return
                        blocked[r["id"]] = str(exc)
            if a.end:
                window = (a.end-a.start).total_seconds() if "row" in o["cause"] else None
                fit(w,fs,blocked,times,(a.end-now()).total_seconds(),window,o.get("timing",False),tries(o))
            o["cannot"] = blocked
            if listed and not dry and not o["cause"]["old"] and o["id"] in paths:
                # The row does not wait for a file that only stands beside the others. It is planned again without it.
                kind = w["lines"]["machine"].get("kind") or nights.run.KINDS[host.split("-")[0]]
                beside = {r["id"] for r in w["rows"] if read_lists.stands_beside(lists["files"].get(r["asked"]["file"],{}),w["machine"],kind,
                                                                                    r["asked"]["processor"],r["asked"]["runtime"])}
                if blocked and blocked.keys()<=beside and len(beside)<len(w["rows"]):
                    o["stop"] = "a file beside the others cannot be had"
                    retire(o,o["stop"])
                    return
            job = checked(plan.again(w,fs,tries(o),blocked))
            if "rows" not in job: return
            if o["cause"]["runtime"] in a.local: job.pop("named",None)
            if dry: say.append("would measure "+o["why"]+" if its files can be had"); return
            if short_wait: job["wait"] = .5
            if any(x is o for x in unlucky): job["second_try"] = True
            had = len(fs)
            stream = tempfile.NamedTemporaryFile("w",encoding="utf8",dir=store,suffix=".part",delete=False)
            path,said,timed_out,lost_phone = Path(stream.name),[],None,False
            try:
                with stream: json.dump(dict(job,week=o["id"]),stream)
                left = (a.end-now()).total_seconds() if a.end else None
                if listed: o["left"] = left
                try: call(HERE/"run.py","--plan",path,*on,"--into",root,*cleanup,timeout=left,said=said if cleanup else None,night=night is not None)
                except Exception as exc:
                    if isinstance(exc,TimeLimit):
                        if host in ("android-arm64","ios-arm64"): timed_out = o["id"]
                        if host=="android-arm64": a.stopped = True
                    lost_phone = iphone_over(a,exc)
                    raise
                finally:
                    if listed: o["ended"] = now()      # the check below takes its own seconds
                    removed.extend(m for s in said if (m:=re.fullmatch(r"iPhone removed (\d+) files? \((\d+) bytes\)",s)))
                    # Rescan after the attempt. Only what is still owed needs another try.
                    scan(o,timed_out); del o["debt"]
                    if died(o,fs[had:]) and o not in unlucky: unlucky.append(o)
                    if not a.stopped and not lost_phone and night and night.get("check") and not night["check"]():
                        a.stopped = True
                        ans["waiting"].append(dict(what="Machine not ready.",why="Any remaining rows wait until the next night"))
            finally: path.unlink(missing_ok=True)
        except Exception as exc:
            if o.get("space"): return
            errors.append(str(exc)); o["told"] = str(exc)
            if host=="ios-arm64":
                a.gone = iphone.over(str(exc))
                why = "stopped answering" if iphone.GONE in str(exc) else "stopped at the time limit" if "stopped at the time limit" in str(exc) else ""
                if why:
                    status(o)
                    count = sum(o["debt"].get(r["group"],{}).get("state") in ("owed","busy") for r in o["wanted"]["rows"])
                    errors[-1] = f"iPhone {why} with {count} {'row' if count==1 else 'rows'} left"
                    vars(a).setdefault("summary",[]).insert(0,errors[-1])
    paths = {}
    def retire(o,why):
        if not dry:
            path = paths[o["id"]]
            replace_note(path,json.dumps(dict(read(path),retired=why)))
    with ExitStack() as hold:
        import run
        if not dry: machine(hold,a.on)
        for p in store.glob("*.json"):
            try:
                data = read(p)
                if data.get("retired"): continue
                o = {k:v for k,v in data.items() if k in ("form","id","made","why","cause","wanted")}
                if listed and (o["wanted"].get("platform",host)!=host or not ours(o["wanted"])):
                    a.other_orders.append(o["wanted"])
                    continue
                if o["wanted"].get("platform",host)!=host: continue
                if host=="ios-arm64" and o["wanted"]["unit"]!=iphone.unit(a.on): continue
                if not listed and "row" in o["cause"]: continue
                validate(o)
                seats[o["id"]], asked[o["id"]] = [],o["wanted"]
                paths[o["id"]] = p
                orders[o["cause"]["runtime"]].append(o)
            except Exception as exc: errors.append(f"{p}: {exc}")
        scan()
        for group in orders.values():
            for o in group[:]:
                try:
                    if "platform" not in o["wanted"]: continue
                    if status(o)!="open":
                        # The nightly list still learns from it which release came last.
                        if not listed and any(waited(o["wanted"],r) for r in o["wanted"]["rows"]):
                            group.remove(o)
                            paused[o["cause"]["runtime"]].append(o)
                        continue
                    if another(o["wanted"]):
                        # An order keeps its place, but its launches start as the lists ask today. Those that started another way do not count.
                        o["wanted"] = asked[o["id"]] = today(o["wanted"])
                        seats[o["id"]] = []; evenings.pop(o["id"],None); o.pop("debt")
                        if not dry: replace_note(paths[o["id"]],json.dumps(dict(read(paths[o["id"]]),wanted=o["wanted"])))
                    doc = checked(plan.again(o["wanted"],seats[o["id"]],tries(o)))
                    if "rows" not in doc: continue
                    if not available(doc):
                        group.remove(o)
                        continue
                    run.find_again(doc,lists)
                    for r in doc["rows"]:
                        if why := run.saved_problem(doc,lists,r["asked"]):
                            ans["given_up"].append(dict(what=o["why"]+" "+r["asked"]["file"],why=why))
                            ans["orders"]["given_up"] += 1
                            retire(o,why)
                            group.remove(o)
                            break
                except (KeyError,TypeError,AttributeError,ValueError,OSError) as exc:
                    errors.append(f"{paths[o['id']]}: {exc}")
                    group.remove(o)
    try:
        for k,known in (("runtime",{*runtimes,*orders}),("model",lists.get("models")),("task",lists.get("tasks"))):
            bad = known and set(getattr(a,k) or [])-set(known)
            if bad: raise ValueError(f"unknown {k} {', '.join(sorted(bad))}")
    except Exception as exc: errors.append(str(exc)); return 2
    for group in orders.values(): group.sort(key=lambda o:stamp(o["made"]))
    jobs = list(work(lists,host,a,orders,errors,local["id"] if listed else None))
    if not listed:
        for name,group,line,_ in jobs:
            if line and any("platform" in o["wanted"] for o in group):
                import nights
                group[:] = [o for o in group if nights.current_selection(lists,host,a.facts,o,a.fact)]
    if a.private:
        # Rebuild before measuring. A cut run may have saved a sitting but no page.
        a.judging = inside(root,lists) if past else (None,None)
    def start(o,opened=False):
        if not opened:
            if not dry:
                paths[o["id"]] = p = store/(o["made"].replace(":","")+"-"+o["id"]+".json")
                replace_note(p,json.dumps({k:v for k,v in o.items() if k not in ("timing","days")}))
                if not listed: say.append(o["why"])
                if night is not None: night["new"].append(o["why"])
                orders[o["cause"]["runtime"]].append(o)
            seats[o["id"]] = []
        if listed: report.append(o)
        measure(o)
        if listed: return status(o)=="done"
    def record(view,watch):
        """Keep the order of the sittings even if this computer's clock goes back."""
        import standard
        from places import single
        path = single(store/"trial-runs")
        runs = read(path) if path.exists() else {}
        for sid in sorted(scores,key=lambda s:scores[s]["recorded"]): runs.setdefault(sid,{})
        for i,sid in enumerate(runs):
            if sid in scores: scores[sid].update(recorded=i,checks=runs[sid])
        standard.check(lists,scores,view,watch)
        if not dry: replace_note(path,json.dumps(runs))
    view = watch = None
    rebuilt = False
    judging = listed or any(line for _,_,line,_ in jobs)
    if scores and judging and a.private: view,watch = a.judging
    elif scores and judging:
        with suppress(OSError,ValueError,AttributeError): view,watch = page(a.page)
        # A previous build may have failed after the measurements were saved.
        trials = {d["by"] for _,group,_,_ in jobs for o in group if o["cause"]["old"] and status(o)=="done"
                  for d in o["debt"].values()}
        if not dry and trials and (not view and listed or view and trials-{n["session"] for n in view["numbers"].values()}):
            try:
                rebuild(root,a.page,say)
                view,watch = page(a.page)
                rebuilt = True
            except Exception as exc: errors.append(str(exc)); return 1
    if view: record(view,watch)
    def refusals():      # the last word of each release on each file: one that loaded it before can refuse it today
        return {k:(night_,why) for k,(made,night_,why) in unread.items() if k not in loaded or loaded[k]<made}
    if listed:
        saved = store/("next-"+uuid.uuid5(uuid.NAMESPACE_OID,str((local["id"],facts.get("unit")))).hex)
        try:
            jobs = nights.follow(a,lists,facts,host,rules,jobs,orders,status,dates,latest,times,saved,start,ans,say,retire,scores,view,watch,
                                 refusals())
        except ValueError as exc: errors.append(str(exc)); return 2
    else:
        for o in sorted((g[-1] for _,g,_,_ in jobs if g),key=lambda o:stamp(o["made"])): measure(o)
    for name,group,line,processors in ([] if listed else jobs):
        if a.gone or a.stopped: break
        if not a.local.get(name,True): continue
        if a.processor: processors = [p for p in a.processor if not processors or p in processors]
        e = runtimes.get(name,{})
        if (a.runtime and name not in a.runtime) or host not in e.get("programs",{}): continue
        try:
            entry = engines.on(e,host)
            options = argparse.Namespace(**{**vars(a),"processor":processors})
            args = on+[x for k in ("model","task","processor","fact") if getattr(options,k) for x in ["--"+k,*getattr(options,k)]]
            told = [x.split("=",1)[1] for x in a.fact or [] if x.startswith("build=")]
            builds = {b for p,b in engines.ways(e,host)
                      if (not processors or p in processors) and (not told or b in told or engines.android_driver(entry["programs"][host]))}
            if not builds: continue
            if told and engines.android_driver(entry["programs"][host]): builds = set(told)
            if a.model and hasattr(lists,"files_for") and not any(lists.files_for(name,m) for m in a.model): continue
            if "built_from" in entry["programs"][host]:
                import releases
                if hasattr(lists,"files_for") and not lists.files_for(name): continue
                if why := releases.cannot_run(entry["programs"][host]):
                    ans["waiting"].append(dict(what=name,why=why))
                    continue
            baseline = line and line["release"]
            if baseline and group and group[-1]["id"] in fresh: continue
            if group and (baseline or seats[group[-1]["id"]]) and status(group[-1])=="open": continue
            last = next((o for o in reversed(group) if "again" not in o["cause"] and status(o)=="done"),None)
            pending = len(ans["waiting"])
            o = baseline and second(name,line,group,status,scores,lists,view,watch,
                                    past[group[-1]["wanted"]["machine"]],(host,a.facts,processors)) if group else None
            # A release measured with the dropped pause is still the one to compare a newer one with. Without a newer one it is measured anew.
            before = max((p for p in paused[name] if "again" not in p["cause"] and status(p)=="done"),key=lambda p:stamp(p["made"]),default=None)
            if before and last and stamp(last["made"])>=stamp(before["made"]): before = None
            if not o and before: o = discover(name,entry,before,group,cutoff,args,lists,[],a,host,ans["waiting"],builds,status,say,baseline)
            if not o: o = discover(name,entry,last,group,cutoff,args,lists,idle,a,host,ans["waiting"],builds,status,say,baseline)
            if "built_from" in entry["programs"][host] and len(ans["waiting"])>pending: continue
            # a wish takes the place of no order that waits, and what this start measured is not in the page yet
            if not o and not (group and status(group[-1])=="open") and not any(x["id"] in fresh for x in group):
                o = wished(name,entry,last,group,cutoff,options,on,lists,idle,say,ans["waiting"],baseline)
            if not o or not available(o["wanted"]): continue
            if host=="ios-arm64" or engines.has_sets(entry["programs"][host]):
                import releases
                if why := releases.stopped(entry,o["cause"],host):
                    idle.append(f"{name}: {why}")
                    continue
            start(o)
            if not dry and group is not orders[name]: group.append(o)
        except Exception as exc:
            errors.append(str(exc) or name+" discovery timed out")
            a.gone = host=="ios-arm64" and iphone.over(str(exc))
    # A launch that died can have been bad luck. When everything else had its turn and time is left, its group is measured once more today. The first try stays on record.
    for o in list(unlucky):
        tonight = [e for e in evenings[o["id"]] if e]
        if a.gone or a.stopped or status(o)!="open" or tonight.count(tonight[-1])>1: continue      # an earlier start of today had its second try
        before,cannot,first = len(seats[o["id"]]),o.get("cannot"),o.pop("told",None)
        measure(o)
        if len(seats[o["id"]])==before: o["cannot"] = cannot or {}       # nothing started, so the reason is still the launch that died
        else:
            say.append(f"{o['why']} was measured again after a launch had died.")
            if status(o)=="done":
                if first in errors: errors.remove(first)
                if o.get("notes"): ans["notes"] = [n for n in ans["notes"] if n not in o["notes"]]
    if not listed: report = [g[-1] for _,g,_,_ in jobs if g and stamp(g[-1]["made"])>=cutoff]
    if removed:
        count,size = (sum(int(m[i]) for m in removed) for i in (1,2))
        a.summary = [*getattr(a,"summary",[]),f"iPhone removed {count} {'file' if count==1 else 'files'} ({size} bytes)"]
    for o in report:
        name = o["why"] if listed else o["cause"]["runtime"]
        ans["orders"][status(o)] += 1
        if o.get("space"):
            ans["waiting"].append(dict(what=name,why=o["space"]))
            continue
        new = {}
        if listed and not o["cause"]["old"]:
            for r in o["wanted"]["rows"]:
                q = r["asked"]
                when,why = refusals().get(tuple(q[k] for k in ("runtime","release","file")),(None,None))
                if when and when.isoformat()==evening:
                    new.setdefault(r["group"],[]).append(why)
                    if (note := nights.not_asked(q,when,o.get("days") or 7,why,True)) not in ans["waiting"]: ans["waiting"].append(note)
        for g,d in o["debt"].items():
            if d["state"]=="done" or d["state"]=="given-up" and d["why"] in new.get(g,()): continue
            w,c = o["wanted"],o.get("cannot",{})
            why = next((c[r["id"]] for r in w["rows"] if r["id"] in c and
                        (r["group"]==g or r["id"] in w["base"])),None)
            lost = o.get("stop") or d["state"]=="given-up"
            if dry and not lost and not why: continue
            if "--again" in o.get("stop",""): continue      # said below
            ans["given_up" if lost else "waiting"].append(dict(what=("failed " if listed and lost else "")+name+" "+o["cause"]["new"]+" "+g,
                                                            why=o.get("stop") or why or d["why"]))
    # A release that is given up is said once, with the way to have it back: the next order goes on without it.
    for name,e in runtimes.items():
        if name in a.local: continue
        if (a.runtime and name not in a.runtime) or host not in e.get("programs",{}) or e.get("optional"): continue
        import releases
        try:
            for build in dict.fromkeys(b for _,b in engines.ways(e,host)):
                for home,(tag,why) in releases.spent(engines.on(e,host,build),host).items():
                    if not any(why in text for text in errors) and not any(why in d["why"] for d in ans["given_up"]+ans["waiting"]):
                        ans["given_up"].append(dict(what=f"{name} {tag}",why=why))
                    if not dry: (home/"told").touch()
        except (OSError,ValueError) as exc: errors.append(f"{name}: {exc}")
    # Older orders can still have sittings waiting to be sent.
    if night is not None and not dry:
        known = {o["id"]:o for group in (*orders.values(),*paused.values()) for o in group}
        night["ready"] = [(f,known[i]) for f,i in whose.items() if i in known and status(known[i])!="open"]
    built = False
    try:
        if not dry and (not rebuilt or fresh):
            try:
                rebuild(root,a.page,say)
                built = True
            except (OSError,ValueError) as exc:
                if not a.private: raise
                errors.append(str(exc))
            if a.private: a.judging = inside(root,lists,a.judging[1])
        view,w = results(a)
        if view is not None:
            if scores and judging: record(view,w)
            if not dry:
                ans["moved"] = bool(w["new"])
                for name,group,_,_ in jobs:
                    for n,o in enumerate(group):
                        if not listed and o["id"] in fresh: moved.append(speed(name,o,any(seats[x["id"]] for x in group[:n]),w,
                                                                view,lists,{read(f/"plan.json")["sitting"] for f in seats[o["id"]]}))
                moved += [sentence(w["changes"][n]) for n in w["new"]]
            for name,group,line,cpus in jobs:
                if not line or not group or a.runtime and name not in a.runtime: continue
                import standard
                try:
                    for o in group: status(o)
                    builds,cpus,omitted = cpus if listed else ((),cpus,set())
                    selector = None if listed else (host,a.facts,cpus)
                    if lists.get("nights"):
                        if selector: local,rules = nights.here(lists,a.facts,host)
                        here = measured[local["id"],(a.facts if selector else facts).get("unit"),name]
                        builds = set(builds) | nights.recent(lists,host,rules,name,cpus,standard.night(a.start),here)
                    target = dict(line,machine=group[0]["wanted"]["machine"]) if a.private and group else line
                    new,why = standard.judge(lists,target,group,scores,view,w,name,builds,selector,
                                             past[group[0]["wanted"]["machine"]] if group else (),cpus,omitted)
                    if listed and (lost := nights.exhausted(group,dates)):
                        ans["given_up"].append(dict(what=lost["why"],why=f'{TRIES} nights: {lost["gap"]}'))
                        continue
                    if new and (stop := standard.held(lists)):
                        why = f"{name} {new} on {line['machine']}: two good runs, but {stop} keeps the standard"
                    elif new and line.get("since")==standard.day(now()):
                        why = f"{name} {new} passed. The standard already moved today and can move again tomorrow."
                    elif new and not dry:
                        if listed and read_lists.key_of("standards",line) not in lists.get("standards",{}):
                            standard.add(lists,dict(target,release=new),offline=name in a.local)
                        else:
                            entry = runtimes[name]
                            program = engines.counted_by(entry,entry["programs"][host])
                            standard.advance(lists,line,new,standard.day(now()),program,target["machine"],offline=name in a.local)
                    if new and omitted:
                        note = f"{name} {new} left out {', '.join(sorted(omitted))} because the standard could not run there."
                        ans.setdefault("notes",[]).append(note)
                        moved.insert(0,note)
                    if why: moved.insert(0,why)
                except Exception as exc: errors.append(str(exc))
    except Exception as exc: errors.append(str(exc))
    if listed and built and any(r["good"] for sid in ans["measured"] for r in scores[sid]["rows"].values()):
        for name in a.local:
            if host not in runtimes[name].get("programs",{}): continue
            try:
                # The page is through. Leave a minute even if the child needs its grace period.
                if not next(nights.plans(lists,facts,host,rules,{name:{...:None}},[]),None): continue
                seconds = min(120,(a.end-now()).total_seconds()-GRACE-60)
                if seconds<=0: raise ValueError("too late to check for a release tonight")
                call(HERE/"releases.py","fetch",name,"--platform",host,"--night",evening,timeout=seconds)
            except Exception as exc:
                note = f"{name}: {' '.join(str(exc).split()) or 'installation failed'}"
                ans.setdefault("notes",[]).append(note)
                a.summary.insert(0,note)
    return 1 if any(not w.get("deferred") for w in ans["waiting"]) or ans["given_up"] else 10 if ans["measured"] and ans["moved"] else 0
def old_answers():
    """What each copy of releases.py went by instead of an answer of today. The checks import it under a second name."""
    return [m.old_answers for m in map(sys.modules.get,("releases","next.releases")) if hasattr(m,"old_answers")]
def main(argv=None,night=None):
    parser = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter,description=ABOUT,epilog=ENDS)
    for key,hint,text in (("model","ID","only these models (default: all in the lists)"),
                          ("runtime","ID","only these runtimes (default: all in the lists)"),
                          ("task","ID","only these tasks (default: all)"),
                          ("processor","NAME","only these processors, such as cpu or gpu (default: all supported)"),
                          ("fact","NAME=VALUE","override default conditions, for example threads=4")):
        parser.add_argument("--"+key,nargs="+",action="extend",metavar=hint,help=text)
    for key,hint,text in (("on","SERIAL","measure this phone (default: this computer)"),
                          ("until","HH:MM","skip work unlikely to finish by this time and stop any run still in progress then"),
                          ("clock",'"DAY HH:MM"','print weekly cron, launchd and Windows scheduler entries, for example "Sun 03:00"')):
        parser.add_argument("--"+key,metavar=hint,help=text)
    for key,text in (("results","folder of all measurements and orders"),("page","folder of the page")):
        text += f" (default: mine/{key})"
        parser.add_argument("--"+key,type=Path,default="mine/"+key,metavar="FOLDER",help=text)
    parser.add_argument("--dry-run",action="store_true",help="say what would be measured and why, and measure nothing")
    a = parser.parse_args(argv)
    hm = r"(?:[01]\d|2[0-3]):[0-5]\d"
    if a.until and not re.fullmatch(hm,a.until): parser.error("expected HH:MM")
    if any(not re.fullmatch("[^=]+=.+",s) for s in a.fact or []): parser.error("expected NAME=VALUE")
    a.start = now()
    a.end = datetime.combine(a.start.date(),datetime.strptime(a.until,"%H:%M").time()).astimezone() if a.until else None
    if a.end and a.start-a.end>timedelta(hours=12): a.end += timedelta(days=1)      # from 23:30 until 05:00
    if night is not None: a.end = night["end"]
    if a.clock:
        if not re.fullmatch("(Sun|Mon|Tue|Wed|Thu|Fri|Sat) "+hm,a.clock): parser.error("bad clock")
        args = [s for s in sys.argv[1:] if s not in ("--clock",a.clock,"--clock="+a.clock)]
        return schedule(*a.clock.split(),args)
    socket.setdefaulttimeout(NET); signal.signal(signal.SIGTERM,halt); signal.signal(signal.SIGINT,halt)
    say,idle,errors,moved,keep,code = [],[],[],[],False,0
    ans = dict(form=1,orders=dict(done=0,open=0,given_up=0),measured=[],waiting=[],given_up=[],errors=errors,
               moved=None,page=None)
    for known in old_answers(): known.clear()
    with ExitStack() as stack:
        try:
            if not a.dry_run: lock(stack,a.results/"orders/lock"); keep = True
            if sys.platform=="darwin": sp.Popen(["caffeinate","-i","-w",str(os.getpid())])
            with redirect_stdout(io.StringIO()): code = tick(a,ans,say,idle,moved,stack,night)
        except Busy as exc:
            if night is not None: night["busy"] = str(exc)
            say.append(str(exc))
        except KeyboardInterrupt: errors.append("stopped")
        except Exception as exc: errors.append(str(exc))
        # Newer releases can be out there. Said first, because the line of a night is cut at its end.
        if older := {re.sub(r"^https://(?:api\.github\.com/repos|pypi\.org/pypi)/(.+?)/(?:releases|json)(?:[/?].*)?$",r"\1",at): why
                     for known in old_answers() for at,why in reversed(list(known.items()))}:       # the first reason of each
            ans["waiting"][:0] = [dict(what="New releases of "+name,why=why) for name,why in older.items()]
            a.summary = [f"waiting New releases of {', '.join(older)}: "+(why if len(older)==1 else "older lists are used") for why in [*older.values()][:1]]+getattr(a,"summary",[])
            code = code if code==2 else 1
        if (a.page/"index.html").exists(): ans["page"] = str(a.page); say.append("page "+str(a.page))
        if idle: say.append("nothing new: "+", ".join(idle))
        debt = [f"{k} {d['what']}: {d['why']}" for k in ("given_up","waiting") for d in ans[k]]
        while True:
            ans["errors"] = list(dict.fromkeys(errors))
            if errors and code!=2: code = 1
            lines = list(dict.fromkeys(" ".join(x.splitlines()) for x in getattr(a,"summary",[])+moved+ans["errors"]+debt+say))
            if len(lines)>12: lines[11:] = [f"{len(lines)-11} more"]
            lines.append(json.dumps(ans))
            if keep:
                try:
                    log = a.results/"orders/answers.txt"
                    if log.is_symlink() or log.exists() and log.stat().st_nlink!=1: raise OSError(f"{log} is a link. Move it away and retry.")
                    with log.open("a",encoding="utf8") as f: print(*lines,sep="\n",file=f)
                except OSError as exc: errors.append(str(exc)); keep = False; continue
            if night is not None: night["answer"] = ans
            print(*lines,sep="\n"); return code
if __name__=="__main__":
    sys.modules["week"] = sys.modules[__name__]
    sys.path.insert(0,str(HERE.parent))
    os.chdir(HERE.parent)
    sys.exit(main())
