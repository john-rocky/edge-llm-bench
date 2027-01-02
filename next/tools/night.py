"""Update the clone, wait if asked, run week.py and optionally send finished sittings."""
import argparse, getpass, hashlib, io, json, os, platform, re, shlex, subprocess as sp, sys, tempfile
from contextlib import contextmanager, redirect_stdout, redirect_stderr, suppress
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from importlib import import_module
from pathlib import Path
from time import sleep

ROOT = Path(__file__).resolve().parents[2]
RAW = "results/raw/"
# llama-server begins each line with minutes.seconds.milliseconds.microseconds: 10.13.062.366 I is its eleventh minute, not a computer.
NETWORK = re.compile(r"""(?imx)(?!^\d+\.[0-5]\d\.\d{3}\.\d{3}[ ][DEIW][ ])(?<![\w.:])(?:(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|169\.254)\.\d{1,3}\.\d{1,3}(?![\w.])
    |(?:f[cd][0-9a-f]{2}|fe80)::?[0-9a-f]{1,4}:[0-9a-f:]+|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?![\w:]))""")
MESSAGE = "Add weekly measurements"
LATE = re.compile("stopped at the time limit|too late today|not enough time today")      # week.py and nights.py on work that this night was too short for. A launch has a time limit of its own
HERE = ROOT/"next"
sys.path[:0] = [str(HERE),str(ROOT),str(ROOT/"scripts")]

def git(*args, index=None, data=b"", ok=(0,)):
    env = dict(os.environ,GIT_TERMINAL_PROMPT="0",GIT_NO_REPLACE_OBJECTS="1",LC_ALL="C")
    for k in ("GIT_DIR","GIT_WORK_TREE","GIT_INDEX_FILE","GIT_PREFIX"): env.pop(k,None)
    if index: env["GIT_INDEX_FILE"] = str(index)
    p = sp.run(["git",*args],input=data,capture_output=True,env=env,timeout=120)
    if p.returncode not in ok:
        if args[0]=="hook": raise ValueError(f"Check the {args[3]} hook")
        if "commit-tree" in args: raise ValueError("Cannot commit. Check your Git name and email")
        if args[0] in ("fetch","push"): raise ValueError(f"git {args[0]} failed. Check the network and Git access")
        raise ValueError("Cannot update the clone. Check git status")
    return p.stdout.decode(errors="replace").rstrip("\n")

def hook(name,*args,index):
    if tuple(map(int,re.findall(r"\d+",git("version"))[:2]))>=(2,36): git("hook","run","--ignore-missing",name,*args,index=index)
    elif Path(git("rev-parse","--git-path","hooks/"+name)).exists(): raise ValueError(f"Update Git to 2.36 or newer. It runs your {name} hook")

def upstream():
    head = git("symbolic-ref","-q","HEAD")
    remote,ref,track = git("for-each-ref","--format=%(upstream:remotename) %(upstream:remoteref) %(upstream)",head).split(" ")
    if remote in ("",".") or not ref.startswith("refs/heads/") or not track.startswith("refs/remotes/"):
        raise ValueError("No remote branch. Set the upstream with git branch -u")
    return remote,ref,track

def fetch(remote,ref,track):
    git("fetch","--no-tags","--no-prune","--no-recurse-submodules","--no-write-fetch-head",remote,ref)
    return git("rev-parse",track)

def ground(tip,remote,ref):
    """The commit that the next one goes on. Some clones fetch from one repository and push to another, such as a fork. Records that wait
    there are not on the branch yet, and a commit beside them would be refused. So it goes on top of them."""
    place = git("remote","get-url","--push","--all",remote).splitlines()
    if len(place)!=1 or place==git("remote","get-url","--all",remote).splitlines() or not git("ls-remote",place[0],ref): return tip
    git("fetch","--no-tags","--no-recurse-submodules","--no-write-fetch-head",place[0],"+"+ref+":refs/night/there")
    there = git("rev-parse","refs/night/there")
    waiting = git("rev-list",tip+".."+there).split()
    if not all(map(records,waiting)): raise ValueError("The repository for git push has commits that are not records. Bring them into the branch first")
    return there if waiting else tip

def records(commit):
    """Made by this program: new files of finished sittings and nothing else."""
    lines = git("diff-tree","-r","--no-commit-id","--name-status",commit).splitlines()
    return bool(lines) and git("log","-1","--format=%s",commit).strip()==MESSAGE and all(s.startswith("A\t"+RAW) and "/" in s[len(RAW)+2:] for s in lines)

def advance(tip,branch):
    if git("-c","core.fileMode=false","status","--porcelain","--untracked-files=normal") or upstream()!=branch:      # a copy from a Windows disk can be marked as a program
        return "Local changes. Using this copy. Check git status"
    if git("rev-parse","HEAD")!=tip:
        ahead = git("rev-list",tip+"..HEAD").split()
        if not all(map(records,ahead)): return "Local commits. Check git status"
        # The branch can hold what we sent in a commit of its own. Ours goes then. mine/ keeps the sittings, and the ref whatever else was in it.
        if ahead:
            git("update-ref","refs/night/"+ahead[0],ahead[0])
            git("reset","-q","--keep",git("merge-base",tip,"HEAD"))
        git("-c","merge.autoStash=false","merge","--ff-only","--no-overwrite-ignore",tip)
    return "Using "+tip[:10]

def borrowed(module,name):
    """One thing of the clone's code, before the clone is updated. What it loads does not stay, or the night would mix old and new code."""
    already = set(sys.modules)
    found = getattr(import_module(module),name)
    for new in set(sys.modules)-already:
        # A folder without __init__.py, such as plan, has no file of its own. It would hand out the old module that it keeps.
        places = [getattr(sys.modules[new],"__file__",None) or os.devnull,*getattr(sys.modules[new],"__path__",())]
        if any(Path(p).is_relative_to(ROOT) for p in places): del sys.modules[new]
    return found

def wait(command,end,*,once=False):
    left = end.timestamp()-datetime.now().timestamp()
    if left<=0: return False
    if command is None: return True
    windows = os.name=="nt"
    if not command.strip(): raise ValueError("Give a command with --wait-with")
    if windows: windows_job = borrowed("week","windows_job")
    with sp.Popen(command if windows else shlex.split(command),stdin=sp.DEVNULL,stdout=sp.DEVNULL,
                  stderr=sp.DEVNULL,start_new_session=not windows) as p:
        if windows: close = windows_job(p)
        try: code = p.wait(min(left,10) if once else left)
        except sp.TimeoutExpired: return False
        finally:
            if windows: close()
            else:
                with suppress(ProcessLookupError): os.killpg(p.pid,9)
        if code: raise ValueError(f"Wait command exited {code}. Check --wait-with")
    return datetime.now().timestamp()<end.timestamp()

def ready(command,end):
    # Between orders the command has at most ten seconds.
    try: return wait(command,end,once=True)
    except (OSError,ValueError,sp.TimeoutExpired): return False

PROBE = """import sys
from contextlib import ExitStack
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import week
try:
    with ExitStack() as stack:
        week.lock(stack,Path(sys.argv[2])/"orders/lock")
        week.machine(stack,sys.argv[3])
except week.Busy as exc: sys.exit(f"Busy. Try tomorrow. {exc}")"""
def places_of(args):
    p = argparse.ArgumentParser(add_help=False,allow_abbrev=False)
    p.add_argument("--results",default="mine/results")
    p.add_argument("--on",default="")
    return p.parse_known_args(args)[0]

def busy(args):
    """A running measurement keeps the files that it began with."""
    a = places_of(args)
    said = sp.run([sys.executable,"-B","-c",PROBE,str(HERE),a.results,a.on],stdin=sp.DEVNULL,capture_output=True).stderr.decode(errors="replace").strip()
    return said if said.startswith("Busy.") else None

def locks():
    return Path.home()/".cache/edge-llm-bench/locks"

def mark(args): return hashlib.sha256((places_of(args).on or "here").encode()).hexdigest()[:10]

def taken(stream):
    """Lock an open file until it is closed. True: another program has it."""
    stream.seek(0)
    try:
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError: return True
    return False

def held(args):
    """The same locks as busy(), without the half second of a new Python, which would take its time from the measurement."""
    for path in (Path(places_of(args).results)/"orders/lock",locks()/(mark(args)+".lock")):
        with suppress(FileNotFoundError), path.open("r+b",buffering=0) as stream:
            if taken(stream): return True
    return False

@contextmanager
def only_night(args):
    """One night at a time for a machine, from its wait to its end. The code is not updated yet, so nothing of it is imported here."""
    locks().mkdir(parents=True,exist_ok=True)
    with (locks()/(mark(args)+".night")).open("a+b",buffering=0) as stream:      # not .lock: those are the measurements themselves
        yield "Busy. Try tomorrow. Another night is waiting or measuring on this machine" if taken(stream) else None

def begin(command,end,args,say):
    """Wait until the command has answered and no other measurement runs. Returns why this night cannot start."""
    why = None
    while wait(command,end):
        now = busy(args)
        if not now: return None
        if not why: say("Another measurement is running. Waiting for its end")
        why = now
        while True:
            sleep(max(0,min(10,end.timestamp()-datetime.now().timestamp())))
            if datetime.now().timestamp()>=end.timestamp() or not held(args): break
    return why or "Time ran out. Try again tomorrow"

def common(name,shared):
    """A word that the benchmark itself uses, such as studio or runner, names no computer."""
    rx = re.compile(r"(?i)(?<![\w-])"+re.escape(name)+r"(?![\w-])")
    return name.lower() in shared or any(rx.search(p.read_text(encoding="utf-8",errors="replace")) for p in HERE.rglob("*") if p.suffix in (".py",".jsonl",".md") and not p.name.startswith("test_"))

def checks(machines):
    import places
    from next.tools import rules
    from next.read.records import OTHER_PRIVATE, PRIVATE
    from next.check.plain import PRIVATE as page
    forms = rules.name_forms(getpass.getuser())+rules.device_forms()+rules.app_forms()
    # The name of this computer, unless the record has to say it: some are called like their model.
    own = platform.node().split(".")[0]
    if len(own)>3 and not any(own.lower() in m.lower() for m in machines) and not common(own,places.SHARED): forms.append((re.compile(r"(?i)(?<![\w-])"+re.escape(own)+r"(?![\w-])"),own))
    return [("home folder or serial number",page),("network address",NETWORK),("private text",PRIVATE),("private address or .local name",OTHER_PRIVATE),
            *rules.SECRET_RES,*(("private name or device id",rx) for rx,_ in forms)]

class LocalTask(Exception):
    """The whole sitting stays local if any task falls outside --send-task."""

def files(folder,patterns,tables,send_tasks=()):
    from next.tools import rules
    from next import read
    for p in sorted(folder.iterdir()):
        low = p.name.lower()
        if low in (".ds_store","desktop.ini","thumbs.db"): continue     # left by looking into the folder
        if p.is_symlink() or low.startswith(".git") or low.endswith(rules.WEIGHT_TRACE_EXT) or low=="perf.data":
            raise ValueError(f"{p.name} is a link, Git file, model or trace")
        if any(rx.search(p.name) for _,rx in patterns): raise ValueError("private file name")
        if p.is_dir():
            yield from files(p,patterns,tables,send_tasks)
            continue
        if not p.is_file() or p.stat().st_nlink!=1 or p.stat().st_size>rules.BIG_FILE_BYTES:
            raise ValueError(f"{p.name} is large or not a plain file")
        data = p.read_bytes()
        if b"\0" in data or data[:4] in rules.BINARY_MAGIC: raise ValueError(f"{p.name} is binary")
        text = data.decode(errors="replace")      # a reply can end inside a character
        if "logcat" in low:
            from android.ddp.scrub import scrub_text
            if scrub_text(text)[0]!=text or any(rx.search(text) for rx,_ in rules.LOGCAT_FORMS):
                raise ValueError(f"{p.name} contains network details")
        # A JSON escape can hide a name from a search of the raw text.
        lines = [text] if low.endswith(".json") else text.splitlines() if low.endswith(".jsonl") else []
        rows = [json.loads(line) for line in lines if line.strip()]
        text += "\n"+str(rows)
        for why,rx in patterns:
            if rx.search(text): raise ValueError(f"{p.name} contains a {why}")
        for row in rows:
            if not isinstance(row,dict): continue
            if tables["devices"].get(row.get("machine"),{}).get("public") is False:
                raise ValueError(f"{p.name} names a private machine")
            # The record alone is asked here. The page asks the notes of its sitting too.
            alone = dict(session={"system_builds":()},way=row.get("way"))
            if not read.public_names(row,{},row.get("settings",{}),tables,**alone) or "passes" in row and not read.publishable(row,{}):
                raise ValueError(f"{p.name} has private fields or a test system")
            if send_tasks:
                tasks = [r["asked"]["task"] for r in row["rows"]] if low=="plan.json" else []
                if "passes" in row: tasks.append(row["task"])
                for task in tasks:
                    if not any(fnmatchcase(task,pat) for pat in send_tasks):
                        raise LocalTask(task)
        yield p,data

def snapshot(folder,order,patterns,tables,index,send_tasks=()):
    if folder.is_symlink(): raise ValueError("linked sitting")
    items = {p.relative_to(folder).as_posix():data for p,data in files(folder,patterns,tables,send_tasks)}
    doc,c = json.loads(items["plan.json"]),order["cause"]
    machine = doc["machine"]
    if doc["week"]!=order["id"] or machine!=order["wanted"]["machine"]: raise ValueError("wrong order")
    if doc["lines"]["machine"].get("public") is False: raise ValueError("private machine")
    if not any(json.loads(s)["what"]=="closed" for s in items["events.jsonl"].decode().splitlines()): raise ValueError("it is still open")
    name = "-".join((doc["made"][:10],"week",machine,c["runtime"],c["new"]))
    base = RAW+re.sub(r"[^\w.,+-]+","-",name).rstrip(".")
    paths = "".join(base+"/"+k+"\0" for k in items)
    if git("check-ignore","--no-index","-z","--stdin",data=paths.encode(),ok=(0,1)):
        raise ValueError("Git ignores a file here")
    # Hash the bytes checked, without checkout filters or a second read.
    git("read-tree","--empty",index=index)
    entries = "".join(f"100644 {git('hash-object','-w','--stdin',data=v)}\t{k}\0" for k,v in items.items())
    git("update-index","-z","--index-info",index=index,data=entries.encode())
    return base,git("write-tree",index=index)

def ever(*tips):
    """Every folder of records that the branch has held, also those withdrawn since. Only trees are read: with --find-object git
    would fetch the files of every commit, one commit at a time, into a clone made without them. Without --full-history git leaves out
    the side of a merge on which a set came and went."""
    lines = git("log","--full-history","--format=","--raw","-t","--no-abbrev","--no-renames",*tips,"--",RAW).splitlines()
    return {oid for s in lines if s.startswith(":") for oid in s.split("\t",1)[0].split()[2:4]}

def publish(ready,branch,tip,hold,send_tasks=(),log=print):
    import other_repository, read_lists
    from next.read.tables import index as tables_of
    patterns,tables = checks({o["wanted"]["machine"] for _,o in ready}),tables_of(read_lists.read())
    with tempfile.TemporaryDirectory() as temp:
        index,msg = Path(temp)/"index",Path(temp)/"message"
        msg.write_bytes(MESSAGE.encode()+b"\n")      # Windows would end the title with CR LF
        batch,book = {},Path("mine/sent.txt")
        before = set(book.read_text(encoding="utf-8").splitlines()) if book.exists() else set()
        sent = []
        def remember(path,local):
            if local in before: return
            with book.open("a",encoding="utf-8") as f: print(local,file=f)
            before.add(local)
            if path: sent.append(path[len(RAW):])
        for folder,order in sorted(ready):
            try:
                batch[snapshot(folder,order,patterns,tables,index,send_tasks)] = folder.name
            except LocalTask as task:
                if folder.name not in before: log(f"{folder.name} kept here. Task {task} does not match --send-task.")
            except (ValueError,OSError,KeyError,TypeError,AttributeError) as exc: hold(f"{folder.name} held. Check {exc}")
        if not batch: return []
        for attempt in range(5):
            if attempt or not tip: tip = fetch(*branch)
            # Build on the fetched commit alone, even if HEAD holds somebody's unfinished work.
            try: on = ground(tip,*branch[:2])
            except ValueError:      # the branch may have moved on since the night began, and the other repository with it
                if attempt==4: raise
                continue
            rows = [(s.split("\t",1)[1],s.split("\t",1)[0].split()[-1]) for x in dict.fromkeys((on,tip)) for s in git("ls-tree","-z",x,"--",RAW).split("\0") if s]
            taken,remote = {path for path,_ in rows},{oid:path for path,oid in rows}
            tree,pending,held = on,[],None
            plan = lambda oid: git("rev-parse",oid+":plan.json")
            for (base,oid),local in batch.items():
                if oid in remote:
                    remember(remote[oid],local)
                    continue
                if any(p.startswith(base) and plan(there)==plan(oid) for p,there in rows):
                    hold(f"{local} changed after it was sent. The public copy stays")
                    continue
                if local in before: continue        # withdrawn from the branch since
                if held is None: held = ever(on,tip)
                if oid in held:
                    remember(None,local)            # withdrawn before we knew that it had arrived
                    continue
                path,n = base,1
                while path in taken:
                    n += 1
                    path = f"{base}-{n}"
                git("read-tree",tree,index=index)
                # Neither read-tree --prefix nor a plain write-tree: both would fetch every file of the branch into a clone made without them.
                lines = "".join(s.replace("\t","\t"+path+"/",1)+"\0" for s in git("ls-tree","-r","-z",oid).split("\0") if s)
                git("update-index","-z","--index-info",index=index,data=lines.encode())
                after = git("write-tree","--missing-ok",index=index)
                why = other_repository.guard(ROOT,tree,after,MESSAGE)
                if not why:
                    try: hook("pre-commit",index=index)
                    except ValueError as exc: why = str(exc)
                    else: why = why or git("write-tree","--missing-ok",index=index)!=after and "The pre-commit hook changed the files"
                if why: hold(f"{local} held. {why}")
                else:
                    tree = after
                    taken.add(path)
                    rows.append((path,oid))
                    pending.append((path,local))
            if not pending: return sent
            hook("commit-msg","--",msg,index=index)
            commit = git("-c","user.useConfigOnly=true","commit-tree",tree,"-p",on,"-F",msg)
            try: git("push","--no-follow-tags",branch[0],commit+":"+branch[1])
            except ValueError:
                if attempt==4: raise
                continue
            for path,local in pending: remember(path,local)
            if on!=tip: return sent         # the clone stays on the branch, which may have newer code
            try: advance(commit,branch)
            except (OSError,ValueError,sp.TimeoutExpired): hold("Sent. Check git status before updating this copy")
            return sent

def options(argv,clock=False):
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument("--until",required=True)
    parser.add_argument("--at",required=clock,help="scheduled start for a night across midnight")
    parser.add_argument("--wait-with",metavar="COMMAND",
                        help="Wait for exit 0 before the first order. While time remains and the machine still answers, "
                             "check once after each attempted order (possibly several rows) for up to ten seconds "
                             "or the time left, whichever is shorter.")
    parser.add_argument("--set",action="append",default=[],metavar="NAME=VALUE",help="an environment variable of this night")
    parser.add_argument("--send",action="store_true",help="publish finished sittings")
    parser.add_argument("--send-task",action="extend",nargs="+",default=[],metavar="PATTERN",
                        help="with --send, publish only sittings where every task matches a listed shell pattern")
    parser.add_argument("--make-room-on-iphone",action="store_true",help="let the app remove old model files when space is short")
    a,args = parser.parse_known_args([x for x in (sys.argv[1:] if argv is None else argv) if x!="--"])
    for t in (a.until,a.at or "00:00"):
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",t): parser.error("Use HH:MM")
    if a.at==a.until: parser.error("--at and --until are the same time")
    if not all(re.match(r"\w+=",s) for s in a.set): parser.error("Use --set NAME=VALUE")
    return a,args

def main(argv=None):
    a,args = options(argv)
    os.environ.update(s.split("=",1) for s in a.set)
    now = datetime.now()
    end = datetime.combine(now.date(),datetime.strptime(a.until,"%H:%M").time())
    if a.at and a.at>a.until and now.strftime("%H:%M")>=a.at: end += timedelta(days=1)
    if not a.at and now-end>timedelta(hours=12): end += timedelta(days=1)      # as in week.py: from 23:30 until 05:00
    over = f"Time ran out at {a.until}, before the start at {now:%H:%M}" if end<=now else None
    log = Path("mine/logs")/f"{now.date()}.log"
    log.parent.mkdir(parents=True,exist_ok=True)
    night = dict(new=[],ready=[],finished=set(),end=end.astimezone(),make_room_on_iphone=a.make_room_on_iphone)
    notes,errors,sent,measured = [],[],[],[]
    answer = {}
    def hold(text):
        if text not in errors: errors.append(text)
    def step(label,*words):
        lines = [" ".join(x.split())[:180] for x in words]
        print(label,*lines[:12],sep="\n",file=out,flush=True)
    branch = tip = None
    with log.open("a",encoding="utf-8") as out, only_night(args) as other:
        print(f"\nStart {now:%Y-%m-%d %H:%M}, until {end:%Y-%m-%d %H:%M}",file=out)
        late = None
        try: why = other or begin(a.wait_with,end,args,lambda text: step("Wait",text))
        except (OSError,ValueError,sp.TimeoutExpired) as exc:
            why = None
            late = str(exc)+". Retry tomorrow"
        if why and why.startswith("Busy."):
            step("Send",why)
            print(why)
            return 0
        if not late and not why: step("Wait","Ready" if a.wait_with else "None requested")
        try:
            # Nothing was waited for to its end: a measurement may still run, and it keeps its files.
            if (late or why) and (now := busy(args)): raise ValueError(now.removeprefix("Busy. Try tomorrow. "))
            branch = upstream()
            tip = fetch(*branch)
            update = advance(tip,branch)
            if not update.startswith("Using"): notes.append(update)
        except (ValueError,OSError,sp.TimeoutExpired) as exc:
            update = f"{exc}. Using this copy"
            notes.append(update)
        step("Update",update)
        try:
            if late: hold(late)
            elif why: hold(over or why)
            else:
                if a.wait_with: night["check"] = lambda: ready(a.wait_with,end)
                import week
                if a.send and branch and tip:
                    try:
                        from next.tools import second_evening
                        again = second_evening.put_aside(git,branch[0],tip,Path(places_of(args).results),datetime.now().astimezone())
                    except Exception as exc: again = [f"Nothing is put aside: {type(exc).__name__}"]      # whatever the page holds, the night measures
                    if again: step("Again",*again)
                output = io.StringIO()
                with redirect_stdout(output),redirect_stderr(output):
                    try: code = week.main([*args,"--until",a.until],night)
                    except SystemExit as exc: code = exc.code
                answer = night.get("answer",{})
                lines = output.getvalue().splitlines()
                step("Week",*(lines[:-1] if answer else lines))
                measured = [s for s in answer.get("measured",[]) if any(f.name==s for f in night["finished"])]
                if "busy" in night: notes.append("Busy. Try tomorrow. "+night["busy"])
                for why in answer.get("errors",[]):
                    (notes if "time limit" in why else errors).append(why)
                for key in ("waiting","given_up"):
                    for row in answer.get(key,[]):
                        (notes if key=="waiting" else errors).append(f"{row['what']} {row['why']}")
                if code==2: hold(f"Check the weekly options and lists in {log}")
                if not answer.get("measured") and "--dry-run" not in args and any(LATE.search(x) for x in notes): hold("Time ran out before anything was measured")
                if night["ready"]:
                    if not a.send: notes.append("Local only. Use --send to publish")
                    elif not branch: hold("Set an upstream before sending")
                    else: sent = publish(night["ready"],branch,tip,hold,a.send_task,lambda text: print(text,file=out))
        except (OSError,ValueError,sp.TimeoutExpired) as exc: hold(str(exc)+". Retry tomorrow")
        def list_of(xs): return ", ".join(xs) or "none"
        notices = "".join(note.rstrip(".")+". " for note in answer.get("notes",[]))
        summary = " ".join(f"{notices}New {list_of(night['new'])}. Measured {list_of(measured)}. Sent {list_of(sent)}. Waiting {list_of(errors+notes)}.".split())
        step("Send",*errors,*notes)
        print(summary[:1200],file=out)
        print(summary)
    return int(bool(errors))

if __name__=="__main__": os.chdir(ROOT); sys.exit(main())
