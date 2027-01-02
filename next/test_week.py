"""Integration tests. Each garden has its own clock, lists, programs and disk."""
import concurrent.futures
import datetime
import json
import os
from pathlib import Path
import random
import shlex
import signal
import collections
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from plan import plan

HERE = Path(__file__).resolve().parent
START = '''
import datetime, os
class Clock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(float(os.environ['NOW']), tz)
datetime.datetime = Clock
import week, sys, json, time
def told():     # a limit is short only where a stand-in is told to outlast it. A busy machine starts slowly, and that is no fault
    global rules
    rules = json.loads(os.environ.get("RULES","{}"))
    week.GRACE = .15 if os.name=="nt" or rules.get("deaf") else 50
    week.NET = 2 if rules.get("hang") else 50
class Popen(week.sp.Popen):     # what is left of the day is over once the runner stands still, not before it could begin
    def __init__(self, args, **kw):
        self.stands = "--plan" in args and "delay" in rules
        if self.stands and os.path.exists("standing"): os.remove("standing")
        super().__init__(args, **kw)
    def wait(self, timeout=None):
        if timeout and self.stands:
            self.stands = False
            while self.poll() is None and not os.path.exists("standing"): time.sleep(.005)
            if self.poll() is None:
                with open("trace","a") as f: print("limit",round(timeout,3),file=f)
                raise week.sp.TimeoutExpired(self.args,timeout)
        return super().wait(timeout)
week.sp.Popen = Popen
told()
def audit(event, args):
    if event == 'open' and args[1] and str(args[0]).endswith('0001.json'):
        with open('reads','a') as f: f.write('r')
sys.addaudithook(audit)
if sys.argv[1:]!=["--history"]: sys.exit(week.main())
for line in sys.stdin:
    argv, env = json.loads(line)
    os.environ.update(env)
    told()
    sys.argv[1:] = argv
    for name in ("read_lists","fetch","releases"): sys.modules.pop(name,None)
    print("exit",week.main(),flush=True)
'''
LISTS = '''
import json, os
from pathlib import Path
cfg = json.loads(os.environ.get("RULES","{}"))
def trace(*args):
    with open("trace", "a") as f:
        print(*args, file=f)
def layers(*args): raise AssertionError('engines.py reads no list here')
def release_id(lists, runtime): return runtime
def release_of(lists, runtime, text):
    return (text[:-4],"fast") if text.endswith("-fast") else (text.lstrip("v"),None)
class Lists(dict):
    def files_for(self,runtime,model=None):
        return [x for x in self["files"].values() if x["model"]==model or model is None]
def read():
    if cfg.get("bad"): raise ValueError("mine/lists/files.jsonl:4: broken")
    engines = {}
    for name in cfg["names"]:
        e = dict(id=name, label=name, kinds=["test"], processors={"core":[]}, run=["{program}"], reads={})
        if "local" not in cfg:
            e["releases"] = "github:example/" + name
        prog = cfg.get("local", dict(program="engine", archive="{release}.tar"))
        e["programs"] = {p: prog for p in cfg.get("platforms",
            ["linux-x64","mac-arm64","mac-x64","linux-arm64","windows-x64","windows-arm64","android-arm64"])}
        engines[name] = e
    files = {str(i): dict(id=str(i), mark=None if cfg.get("unmarked") else "name:"+str(i), model="fruit", kind="test", **{"from": "here"})
             for i in range(cfg["groups"])}
    return Lists(runtimes=engines, files=files, tasks={"test":{}} if cfg.get("known") else {}, models={"fruit":{}} if cfg.get("known") else {},
                 releases={("pear",k):dict(order=v) for k,v in cfg.get("listed",{}).items()}, facts={"threads":{},"context":{}}, machine={"id":"bench"})
'''
RELEASES = '''
from read_lists import *
import hashlib
from collections import namedtuple
Release = namedtuple("Release", "name order day early there")
def mark(path, folder, own=False): return "sha256:"+hashlib.sha256(Path(path).read_bytes()).hexdigest()
def known(entry, limit=10, platform=None, builds=(None,)):
    trace("known", entry["id"])
    if cfg.get("hang"):
        import time
        time.sleep(60)
    if cfg.get("down"): raise OSError("network is down")
    return [Release(name, None if cfg.get("unranked") else [int(name.lstrip("v").split("-")[0])], "2026-11-11",
                    "rc" in name, name not in cfg.get("empty",[])) for name in cfg["tags"]]
def named(entry, name): return None if name.lstrip("v") in cfg.get("unnamed",[]) else name
def fetch(entry, release, platform):
    trace("archive", entry["id"], release, platform)
    assert platform in entry["programs"]
    if cfg.get("full") == entry["id"]: raise OSError(28,"No space left on device")
    if cfg.get("archive") == release: raise OSError("archive not ready")
    return Path(".")
def program_of(entry, folder, platform): return folder / "engine"
def spent(entry, platform): return {}
def stopped(entry, cause, platform): return None
'''
FETCH = '''
from read_lists import *
def planned(entry, mark): return dict(entry, mark=mark)
def shortage(error): return "The disk is full" if getattr(error,"errno",None)==28 else None
def fetch(entry):
    trace("file", entry["id"])
    with open("marks","a") as f: print(entry["mark"],file=f)
    if cfg.get("slow") and entry["id"]=="0":
        import time
        Path("running").touch()
        try: time.sleep(60)
        except KeyboardInterrupt: raise ValueError("no answer")       # as the real one words every failure
    if cfg.get("down") and not Path("cached").exists(): raise OSError("network is down")
    if cfg.get("missing") == entry["id"]: raise OSError("waiting for file " + entry["id"])
    Path("have-"+entry["id"]).touch()
    return {"file": Path("here")}
'''
LOCK = '''
import os, sys, time
def take(path):
    f = open(path,"a+b")
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return f
def machine():      # the real lock; the stream is given back too, because a forked engine has to close it
    import places
    lock = places.hold("here")
    lock.__enter__()
    lock.close = lock.gen.gi_frame.f_locals["stream"].close
    return lock
if __name__ == "__main__":
    held = machine()
    print("ready", flush=True)
    time.sleep(20)
'''
ENGINE = '''
# Inherit both output descriptors even if the runner disappears.
import os, signal, time, sys
from machine import take
def note(what):
    with open("engines","a") as f:
        print(what,os.getpid(),time.monotonic_ns(),file=f)
try:
    live = take("engine.lock")
except OSError:
    note("overlap")
    raise
if os.path.exists("engines"):
    with open("engines") as f: last = f.readlines()[-1].split()
    if last[0]=="begin":
        with open("engines","a") as f: print("dead",last[1],time.monotonic_ns(),file=f)
note("begin")
def stop(*args):
    note("end")
    sys.exit()
signal.signal(signal.SIGTERM, stop)
open(sys.argv[1],"w").close()
until = time.monotonic()+60
while time.monotonic() < until:
    time.sleep(.005)
note("leaked")
stop()
'''
RUN = '''
import json, os
LAUNCH = ()
def launch_settings(*given): return {}
def find_again(doc, book):
    rules = json.loads(os.environ["RULES"]); gone = rules.get("gone", {})
    if "local" in rules:
        for entry in doc["lines"]["runtimes"].values(): entry["programs"] = {k: rules["local"] for k in entry["programs"]}
    if "replaced" in rules:
        import releases
        return {} if doc["rows"][0]["asked"]["program_mark"]==releases.mark(rules["local"]["program"],None) else {"pear":rules["replaced"]}
    return gone
if __name__ == "__main__":
    exec(compile(open("next/runner.py").read(), "next/runner.py", "exec"))
'''
RUNNER = '''
from read_lists import *
import sys
from datetime import datetime, timezone
args = sys.argv[1:]
def arg(k): return args[args.index(k)+1]
def stamp(offset=0):
    return datetime.fromtimestamp(float(os.environ["NOW"])+offset, timezone.utc).isoformat()
trace("run", *args)
if "--plan-only" in args:
    name = arg("--runtime")
    tags = []
    if "--release" in args:
        for v in args[args.index("--release")+1:]:
            if v.startswith("--"): break
            tags.append(v)
    tags = ["v"+t.lstrip("v") if t.lstrip("v").isdigit() else t for t in tags] or [None if "local" in cfg else cfg["tags"][0]]
    if "v0" in tags: sys.exit("No release named v0")
    if cfg.get("forget"): tags = tags[-1:]
    lines = read(); lines.pop("releases",None)
    if cfg.get("check"):
        lines["runtimes"]["check"] = {"programs": {k: {"program":"check"} for k in lines["runtimes"][name]["programs"]}}
    assert name in lines["runtimes"]
    rows, base, at = [], [], 0
    facts = dict(x.split("=") for x in args[args.index("--fact")+1:] if "=" in x) if "--fact" in args else {}
    for i in range(-int(cfg.get("base", False)), cfg["groups"]):
        if i >= 0 and "--file" in args and str(i) not in " ".join(args).split("--file ")[1].split(" --")[0].split(): continue
        group = []
        for tag in tags if i >= 0 else tags[:1]:
            if [str(i),tag] in cfg.get("cannot",[]):
                print("pear "+str(tag)+" does not support the thinking option.\\nTo fetch: nothing",file=sys.stderr); continue
            rid = "r" + str(len(rows))
            if i < 0: base.append(rid)
            asked = dict(runtime=name, release=tag, model="fruit", file=str(max(0,i)),
                         file_mark=("name:" if cfg.get("named") and not Path("have-"+str(max(0,i))).exists() else "sha256:")+"fruit", processor="core", task="test" if i >= 0 else "check",
                         prompt_mark="name:p", tokens=2, conditions=dict(reply="first"), settings=facts)
            if cfg.get("replies"): asked.update(replies=cfg["replies"],conditions={})       # one launch, a first reply and later ones
            if i < 0 and cfg.get("check"): asked.update(runtime="check",release=None,program_mark=cfg["check"])
            elif "local" in cfg:
                import releases
                asked["program_mark"] = releases.mark(cfg["local"]["program"],None)
            if cfg.get("mixed"): asked["program_mark"] = "sha256:one"
            g = cfg.get("together",{}).get(str(i)) or cfg.get("group","g"+str(i)) + (tag if cfg.get("split") else "")
            group.append(dict(id=rid, asked=asked, group=g, launches=[], **({"rest":cfg["rest"]} if "rest" in cfg else {}),
                              wants=dict(numbers=["rate"],answer=True)))
            rows.append(group[-1])
        for j in range(cfg.get("counts",{}).get(str(i),cfg["turns"]) if i >= 0 else 1):
            for r in group[::(-1)**j]:
                at += 1
                r["launches"].append(dict(id=r["id"]+"."+str(j), at=at, passes=1))
    print(json.dumps(dict(form=2, sitting="proposal", made=stamp(), why="try", rows=rows, base=base,
                          machine="bench", lines=lines, limit=cfg.get("limit",60) or None)))
    sys.exit()
import machine, time, signal
# A module-level reference keeps the file open until the process actually exits.
held = machine.machine()
from plan import plan
doc = json.loads(Path(arg("--plan")).read_bytes())
if "--results" in args: sys.exit("use --into")
root = Path(arg("--into"))
sid = "s%03d" % len(list(root.glob("s*/plan.json")))
folder = root / sid
doc.update(sitting=sid, made=stamp(cfg.get("long",0)*Path("died").exists()-cfg.get("skew",0)))
if cfg.get("change"): doc["rows"][-1]["asked"]["processor"] = "other"
if cfg.get("before"): os._exit(9)
if cfg.get("refuse"):
    print("cannot start",file=sys.stderr)
    sys.exit(2)
assert "error" not in plan.make(folder, doc)
trace("measure", sid)
ready = "ready-"+sid
if os.name=="posix":
    # This runner is single-threaded. Fork a real engine with the inherited output
    # descriptors, but drop the machine lock so a dead runner cannot hide a leak.
    pid = os.fork()
    if pid==0:
        held.close()
        os.setsid()         # as places.Here.start does: the runner's group does not hold it
        sys.argv = ["next/engine.py",ready]
        import engine
        os._exit(1)
    def finish(force=False):
        os.kill(pid,signal.SIGKILL if force else signal.SIGTERM)
        os.waitpid(pid,0)
else:
    import subprocess
    child = subprocess.Popen([sys.executable,"-S","next/engine.py",ready])
    def finish(force=False):
        child.kill() if force else child.terminate()
        child.wait(timeout=1)
for _ in range(10000):
    if Path(ready).exists(): break
    time.sleep(.005)
else: sys.exit("engine failed to start")
def stop(*_):
    Path("stopped").write_text("asked")
    os._exit(130)
signal.signal(signal.SIGTERM, signal.SIG_IGN if cfg.get("deaf") else stop)
if cfg.get("engine"):
    finish(True)
    sys.exit(1)
if cfg.get("orphan"):
    Path("running").touch()
    time.sleep(60)
if cfg.get("pause"):
    Path("running").touch()
    for _ in range(12000):
        if Path("resume").exists(): break
        time.sleep(.005)
def event(**kw):
    assert "error" not in plan.append(folder, kw)
if cfg.get("kill") == 0: os._exit(9)
elapsed, bad = 0, False
for n, x, row in sorted((x["at"],x,r) for r in doc["rows"] for x in r["launches"]):
    a, lid = row["asked"], x["id"]
    event(what="began", launch=lid, at=stamp(elapsed))
    if cfg.get("delay") == n:
        Path("standing").touch()
        time.sleep(60)
    if cfg.get("kill") == n:
        if os.name == "nt": os._exit(9)
        os.kill(os.getpid(), 9)
    elapsed += cfg.get("times",{}).get(str(n)) or cfg.get("seconds", 4)
    broken = "no reply" if cfg.get("short") == n and not (cfg.get("luck") and Path("died").exists()) else None
    if broken: Path("died").touch()
    if cfg.get("crowd") == n: broken = "Other programs"
    bad |= bool(broken)
    rec = dict(a, form=1, id=sid+"/"+lid, set=sid, launch=lid, start=stamp(), machine="bench",
               unit="0123456789", system="test", asked_processor="core", asked_tokens=a["tokens"], program="engine",
               program_mark=a.get("program_mark") or a["release"], order=None, release_day=None, own_build="local" in cfg,
               file=dict(id=a["file"],mark=a["file_mark"],name="fruit",repository="",revision="",
                         path="here",bytes=1,public=True,bits="8"), draft=None, context=None,
               passes=[dict(n=1,role="first",counts=True,prompt_tokens=1,reply_tokens=2,
                            values={"rate":{"v":2.3,"how":"timed"}})], broken=broken,
               notes=[], purpose="cell", state=dict(before={},after={}), command=["engine"],
               exit=0,reply="OK")
    filename = "%04d.json" % n
    (folder / filename).write_text(json.dumps(rec))
    event(what="ended", launch=lid, at=stamp(elapsed), exit=0, how="crowded" if broken == "Other programs" else "finished", records=[filename])
finish()
event(what="closed", how="done", at=stamp(elapsed))
sys.exit(int(bad))
'''
MAKE = '''
import json, sys, os
args = sys.argv
assert args[1] == "--records" and args[3] == "--out" and os.path.isdir(args[2])
with open("trace","a") as f: print("make",args[4],file=f)
os.makedirs(args[4], exist_ok=True)
dest = os.path.join(args[4], "index.html")
with open(dest+".part","w") as f: f.write(os.environ["NOW"])
if os.environ.get("FAIL"): sys.exit("page jammed")
for old in os.listdir(args[4]):      # the page folder is replaced whole
    if not old.endswith(".part"): os.remove(os.path.join(args[4], old))
os.replace(dest+".part",dest)
rules = json.loads(os.environ["RULES"])
rows, numbers, again = [], {}, []
for n, w in enumerate(rules.get("wishes",[]), 1):       # what one more set could decide: [runtime, old, new, file, machine]
    rows.append(dict(id="r%d" % n, machine=w[4], processor="core", model="fruit", task="test"))
    for i, tag in ((2*n-1,w[1]),(2*n+w[8] if w[8:] else 2*n,w[2])):        # w[8] offsets the result ID when a measurement is repeated.
        numbers[str(i)] = dict(id=i, runtime=w[0], release=tag.lstrip("v"), label="release "+tag, file=dict(mark="sha256:fruit" if rules.get("unmarked") else "name:"+w[3]),
                               context=512, conditions=dict(reply=w[5] if w[5:] else "first"), settings=dict(threads=4,colour="red"))
    again.append(dict(row="r%d" % n, runtime=w[0], new=2*n+w[8] if w[8:] else 2*n, olds=dict(rate=2*n-1), file_changed=False,
                      releases=["release "+w[1],"release "+w[2]], why="could decide",
                      **(dict(nights=w[6],after=w[7]) if w[6:] else {})))
measures, pairs = [dict(id="rate",label="Reply",unit="tokens/s"), dict(id="start",label="First token",unit="ms")], []
for n, (name, old, new, a, b, call, measure) in enumerate(rules.get("speeds",[]), 1):       # what the page compares
    rows.append(dict(id="s%d" % n, machine="bench", processor="core", model="fruit%d" % n, task="test"))
    for i, tag, v in ((1000+2*n,old,a),(1001+2*n,new,b)):
        sitting = max(s for s in os.listdir(args[2]) if s.startswith("s"))
        numbers[str(i)] = dict(id=i, session=sitting, way=dict(runner="next/run.py"),
                               runtime=name, release=tag.lstrip("v"), values={measure:dict(v=v)})
    pairs.append(dict(row="s%d" % n, runtime=name, measure=measure, old=1000+2*n, new=1001+2*n, call=call, pct=100*(b/a-1)))
with open(os.path.join(args[4], "view.json"),"w") as f: json.dump(dict(rows=rows,numbers=numbers,measures=measures), f)
if not os.environ.get("NOWATCH"):
    change = dict(row="r1", runtime="pear", measure="rate", way="slower", percent=12, word="slower",
                  facts=dict(machine="bench", processor="core", task="chat", model="fruit", releases=["v1","v2"]))
    with open(os.path.join(args[4], "watch.json"),"w") as f:
        json.dump(dict(changes=[dict(change, runtime="fig"), change], new=[1] if os.environ.get("MOVE") else [], again=again, pairs=pairs), f)
if os.environ.get("DIFFER"):
    print("2 rows left out.", file=sys.stderr)
'''

WAIT = 55       # seconds: longer than a busy machine needs, shorter than a stand-in that hangs

def read(path):
    return json.loads(path.read_bytes())

class Garden(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="week test ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        code = self.home / "next"
        code.mkdir()
        shutil.copytree(HERE / "plan", code / "plan")
        for name in ("week.py", "engines.py", "places.py"): shutil.copy(HERE / name, code)
        for name, body in dict(start=START, read_lists=LISTS, releases=RELEASES, fetch=FETCH,
                               run=RUN, runner=RUNNER, engine=ENGINE, machine=LOCK, make=MAKE,
                               iphone="def find(name): return None").items():
            (code / (name+".py")).write_text(body)
        self.now = datetime.datetime(2026, 11, 1, 12).timestamp()
        self.rules = dict(names=["pear"], tags=["v1"], groups=1, turns=2)
        self.results = self.home / "records"
        self.page = self.home / "page/index.html"

    def environment(self, **changes):
        return dict(HOME=str(self.home), USERPROFILE=str(self.home), NOW=str(self.now), RULES=json.dumps(dict(self.rules, **changes)),
                   DIFFER="1" if changes.get("differ") else "", NOWATCH="1" if changes.get("nowatch") else "",
                   FAIL="1" if changes.get("fail") else "", MOVE="1" if changes.get("move") else "",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")

    def start(self, *args, **changes):
        env = dict(os.environ, **self.environment(**changes))
        return subprocess.Popen([sys.executable, "-B", "-S", "next/start.py", "--results", "records",
                                 "--page", "page", *args], cwd=self.home, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def go(self, *args, code=0, **changes):
        proc = self.start(*args, **changes)
        self.out, err = proc.communicate(timeout=WAIT)
        self.assertIn(proc.returncode, (code,) if isinstance(code,int) else code, self.out+err)
        lines = self.out.splitlines()
        self.assertTrue(1 <= len(lines) <= 13, self.out)
        self.msg = "\n".join(lines[:-1])
        self.answer = json.loads(lines[-1])
        self.assertEqual(set("form orders measured waiting given_up moved page errors".split()), set(self.answer))
        self.assertEqual(self.answer["form"], 1)
        self.now += 1
        return self.answer

    def orders(self):
        return [read(p) for p in sorted((self.results / "orders").glob("*.json"))]

    def seats(self):
        return sorted(p.parent for p in self.results.glob("s*/plan.json"))

    def trace(self):
        return (self.home / "trace").read_text().splitlines()

    def counts(self, done=0, pending=0, lost=0):
        self.assertEqual(self.answer["orders"], dict(done=done, open=pending, given_up=lost), self.out)

    def comparison(self, tags):
        self.assertEqual(self.orders()[-1]["cause"], dict(runtime="pear", old=tags[0], new=tags[1],
            rank=None if tags[1].startswith("sha256:") else [int(tags[1][1:])]))
        folder = self.seats()[-1]
        self.assertEqual([read(f)["release"] for f in sorted(folder.glob("0*.json"))], tags + tags[::-1])
        self.assertEqual(plan.state(folder)["groups"]["g0"]["state"], "whole")

    def running(self, **changes):
        (self.home/"running").unlink(missing_ok=True)
        p = self.start(**changes)
        until = time.monotonic()+WAIT
        while time.monotonic()<until:
            if (self.home/"running").exists(): return p
            if p.poll() is not None: break
            time.sleep(.005)
        p.kill()
        self.fail(p.communicate(timeout=WAIT))

    def engines_stopped(self):
        log = self.home/"engines"
        if not log.exists(): return
        with (self.home/"engine.lock").open("a+b") as f:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.fail("live engine")
            events = log.read_text().splitlines()
            if events[-1].startswith("begin"):
                # SIGKILL cannot write. The exclusive lock proves an upper bound on its end.
                with log.open("a") as out:
                    print("dead", events[-1].split()[1], time.monotonic_ns(), file=out)
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines)%2,0,lines)
        end = 0
        for begin, done in zip(lines[::2],lines[1::2]):
            kind, pid, at = begin.split()
            what, other, when = done.split()
            self.assertEqual((kind, pid), ("begin",other), lines)
            self.assertIn(what, ("end","dead"), lines)
            self.assertLessEqual(end, int(at))
            self.assertLessEqual(int(at), int(when))
            end = int(when)
            if sys.platform=="linux":
                try: os.waitpid(int(pid), os.WNOHANG)
                except ChildProcessError: pass

class Cases(Garden):
    def test_mlx(self):
        """Only a settled set that pip accepts can get an order."""
        from unittest.mock import patch
        from types import SimpleNamespace
        import releases, week
        mine = patch.dict(os.environ,BENCH_MINE=str(self.home/"lists"))
        mine.start()
        self.addCleanup(mine.stop)
        entry = read(HERE/"lists/runtimes/mlx.json")
        pages = {"mlx": {"0.32.3": "09-29T00:14", "0.32.4": "10-14T21:15", "0.32.5": "11-25T05:32", "0.33.0": "12-18T07:27"},
                 "mlx-lm": {"0.32.0": "10-01T04:44", "0.32.1": "10-15T21:22", "0.32.2": "10-16T02:49",
                            "0.32.3": "10-17T00:30", "0.33.1": "12-22T09:00", "0.34rc1": "12-23T12:00"}}
        def request(url, **kw):
            return dict(releases={v:[dict(filename="a.whl", url="", upload_time_iso_8601="2026-"+t+":00Z", yanked=v=="0.32.2")]
                                  for v,t in pages[url.split("/")[-2]].items() if t[:5]<=day})
        def fetch(entry, release, platform, again=False):
            name = release.name
            if name in refused: raise releases.BadRelease(f"mlx {name} and mlx-lm 0.32.3 cannot be installed together")
        def plan(cmd, *args):
            return dict(rows=[dict(id="r",asked=dict(release=cmd[-1]))],base=[]),[],[]
        for day,refused,new in (("10-16", [], "0.32.3"), ("10-17", [], "0.32.4"), ("11-27", [], "0.32.4"), ("11-28", [], "0.32.5"),
                                ("12-20", [], "0.32.5"), ("12-21", [], "0.33.0"), ("12-31", [], "0.33.0"),
                                ("12-31", ["0.33.0"], "0.32.5"), ("12-31", pages["mlx"], None)):
            now = datetime.datetime.fromisoformat("2026-"+day).replace(tzinfo=datetime.timezone.utc).timestamp()
            with self.subTest(day,refused=refused), patch.object(releases,"request",request), patch.object(releases,"time",lambda:now), \
                    patch.object(releases,"fetch",fetch), patch.object(week,"machine"), patch.object(week,"planned",plan), patch.object(week,"validate"):
                waiting,say = [],[]
                o = week.discover("mlx",entry,None,[],0,[],{},[],SimpleNamespace(on=None,dry_run=False,results=self.results),"mac-arm64",waiting,[None],None,say)
                self.assertEqual(new, o and o["cause"]["new"])
                if refused:
                    self.assertIn("mlx: mlx 0.33.0 and mlx-lm 0.32.3 cannot be installed together", say)
                if not new:
                    self.assertEqual([dict(what="mlx",why="none of its releases can be installed here")],waiting)
                    continue
                self.assertEqual(new=="0.32.4", any("mlx-lm 0.32.2" in s and "withdrawn" in s for s in say))
                late = {"0.32.3":"0.32.2 of 2026-10-16","0.32.4":"0.32.3 of 2026-10-17"}.get(new)
                if day=="12-31": late = "0.33.1 of 2026-12-22"
                self.assertEqual(bool(late), any("came after" in s for s in say))
                if late: self.assertTrue(any(f"mlx-lm {late} came after {new}" in s for s in say),say)

    def test_first(self):
        a = self.go(names=["pear","nut"], tags=["v2","v1"], move=True, code=10)
        self.assertEqual(a["measured"], ["s000","s001"])
        self.assertTrue(a["moved"])
        self.assertIn("slower by 12", self.msg)
        self.assertEqual(len(self.orders()), 2)
        self.counts(done=2)
        for order in self.orders():
            self.assertEqual(order["cause"]["new"], "v2")
            self.assertIsNone(order["cause"]["old"])
            self.assertEqual(len(order["wanted"]["rows"]),1)
            self.assertEqual(plan.owed(order["wanted"],self.seats())["g0"]["state"],"done")
        self.assertTrue(self.page.exists())
        self.assertTrue(a["page"])
        self.assertEqual(a.get("errors"),[])
        self.assertIn("make page",self.trace())

    def test_nothing(self):
        self.rules["names"] = ["pear","nut"]
        self.go()
        original = self.page.read_bytes()
        a = self.go()
        self.assertFalse(a["measured"])
        self.assertEqual(len(self.orders()),2)
        self.assertEqual(len(self.seats()),2)
        self.assertNotEqual(self.page.read_bytes(), original)
        for name in self.rules["names"]:
            self.assertEqual(sum(name in line for line in self.msg.splitlines()),1)

    def test_upgrade(self):
        self.go()
        self.go(tags=["v2","v1"])
        self.comparison(["v1","v2"])
        self.counts(done=1)

    def test_skipped(self):
        self.go()
        self.go(tags=["v3","v2","v1"])
        self.comparison(["v1","v3"])
        self.assertIn("v2", self.msg)

    def test_double(self):
        p = self.start(pause=True)
        try:
            until = time.monotonic()+WAIT
            while time.monotonic()<until and not (self.home / "running").exists(): time.sleep(.01)
            self.assertTrue((self.home / "running").exists())
            before = self.snapshot()
            self.go()
            self.assertIn("since", self.msg)
            self.assertEqual(self.snapshot(), before)
        finally:
            (self.home / "resume").touch()
            output = p.communicate(timeout=WAIT)
        self.assertEqual(p.returncode, 0, output)
        self.assertEqual(len(self.seats()),1)

    def snapshot(self):
        return {p:(p.stat().st_mtime_ns,p.read_bytes()) for p in self.results.rglob("*") if p.is_file()}

    def pair(self):
        o = self.orders()[-1]
        return o["cause"]["old"],o["cause"]["new"]

    def test_what_one_more_set_could_decide(self):
        self.go(groups=3)
        wishes = [["pear","v1","v2","1","bench"],["pear","v1","v2","2","bench"],
                  ["pear","v1","v2","0","another"],["fig","v1","v2","0","bench"]]
        self.go(groups=3,tags=["v2","v1"],wishes=wishes)
        self.assertEqual(len(self.orders()),2)
        self.go(groups=3,tags=["v2","v1"],wishes=wishes)
        order = self.orders()[-1]
        self.assertEqual((len(self.orders()),self.pair()),(3,("v1","v2")))
        rows = order["wanted"]["rows"]
        self.assertEqual(sorted((r["asked"]["file"],r["asked"]["release"]) for r in rows),
                         [("1","v1"),("1","v2"),("2","v1"),("2","v2")])
        self.assertEqual([r["asked"]["settings"] for r in rows],[dict(threads="4",context="512")]*4)
        self.assertEqual(sorted(x["at"] for r in rows for x in r["launches"]),list(range(1,9)))
        self.assertEqual(self.answer["orders"],dict(done=1,open=0,given_up=0))
        self.go(groups=3,tags=["v2","v1"],wishes=wishes)      # the wish still stands there: once in 28 days
        self.assertEqual((len(self.orders()),self.answer["measured"]),(3,[]))
        self.now += 29*86400
        self.go(groups=3,tags=["v2","v1"],wishes=wishes)      # first the newest release again, alone
        self.assertEqual(self.pair(),(None,"v2"))
        self.go(groups=3,tags=["v2","v1"],wishes=wishes)
        self.assertEqual(self.pair(),("v1","v2"))

    def test_schedule_a_second_night_once_and_never_a_third(self):
        self.go(); self.go(tags=["v2","v1"])
        at = lambda hours: datetime.datetime.fromtimestamp(self.now+hours*3600,datetime.timezone.utc).isoformat()
        wish = lambda nights,after: [["pear","v1","v2","0","bench","first",nights,after]]
        def sets(nights,after=None):
            before = len(self.seats())
            self.go(tags=["v2","v1"],wishes=wish(nights,after))         # Write the request for another measurement to the page data.
            self.go(tags=["v2","v1"],wishes=wish(nights,after)); return len(self.seats())-before
        self.assertEqual(sets(0),1)
        self.assertEqual(sets(0),0)             # the same night is not asked twice
        soon = at(9)
        self.assertEqual(sets(1,soon),0)        # it would still count as the first night
        self.assertIn("once more after "+soon,self.msg)
        self.now += 10*3600
        self.assertEqual(sets(1,soon),1)
        self.now += 13*3600
        self.assertEqual(sets(2,at(-1)),0)

    def test_a_new_result_id_does_not_duplicate_a_remeasurement_request(self):
        self.go(); self.go(tags=["v2","v1"])
        for nights,number,sets in ((0,0,1),(0,100,0),(1,100,1),(1,200,0)):
            before = len(self.seats())
            for _ in range(2): self.go(tags=["v2","v1"],wishes=[["pear","v1","v2","0","bench","first",nights,None,number]])
            self.assertEqual(len(self.seats())-before,sets,(nights,number))

    def test_no_wish_of_a_page_that_is_older_than_the_last_set(self):
        wish = [["pear","v1","v2","0","bench"]]
        self.go(); self.go(tags=["v2","v1"],kill=2,wishes=wish,code=1)          # its page asks for what is measured next
        self.go(tags=["v2","v1"],wishes=wish)
        self.assertEqual((2,1),(len(self.orders()),len(self.answer["measured"])))
        self.go(tags=["v2","v1"],wishes=wish); self.assertEqual(3,len(self.orders()))   # the new page still asks

    def test_which_pair_comes_first(self):
        tags,wishes = ["v3","v2","v1"],[["pear",*x,"0","bench"] for x in (("v1","v2"),("v1","v3"),("v2","v3"))]
        self.go(tags=tags,wishes=wishes)
        for pair in (("v2","v3"),("v1","v3"),("v1","v2")):
            self.go(tags=tags,wishes=wishes)
            self.assertEqual(self.pair(),pair)
        self.go(tags=tags,wishes=wishes)
        self.assertFalse(self.answer["measured"])
        self.go(tags=["v4",*tags],wishes=wishes)              # laid beside the newest, not beside what was measured last
        self.assertEqual(self.pair(),("v3","v4"))

    def test_a_wish_that_cannot_be_ordered(self):
        self.go()
        self.rules.update(tags=["v1"])      # the last one asks for a reply that the runner does not time
        for wishes in ([["pear","v1","v2","7","bench"]],[["pear","v0","v1","0","bench"]],[["pear","v1","v2-fast","0","bench"]],
                       [["pear","v1","v2","0","bench","later"]]):
            self.go(wishes=wishes)
            self.go(wishes=wishes)
            self.assertEqual((len(self.orders()),self.answer["errors"]),(1,[]))
            self.assertIn("once more",self.msg)

    def test_one_release_in_two_spellings(self):
        self.go(tags=["v1"])
        self.go(tags=["1"])                 # the publisher leaves the v away from now on
        self.assertEqual((len(self.orders()),self.answer["measured"]),(1,[]))
        self.go(tags=["2","1"])
        self.assertEqual(len(self.orders()),2)
        self.assertNotIn("outside known releases",self.msg)

    def test_wishes_that_the_runner_cannot_answer_are_counted(self):
        self.go(groups=2)
        wishes = [["pear","v1","v2",f,"bench",reply] for f in "01" for reply in ("first","later")]
        self.go(groups=2,wishes=wishes)
        self.go(groups=2,wishes=wishes)
        self.assertEqual(len(self.orders()[-1]["cause"]["again"]),2)
        self.assertIn("pear: 2 not once more, run.py cannot measure fruit test core",self.msg)

    def test_one_bad_wish_stops_no_other(self):
        self.go()
        wishes = [["pear","v0","v3","0","bench"],["pear","v1","v2","0","bench"]]
        self.go(wishes=wishes)
        self.go(wishes=wishes)
        self.assertEqual((self.pair(),self.answer["errors"]),(("v1","v2"),[]))

    def test_kill_five(self):
        self.rules.update(groups=3, turns=4)
        self.go(kill=5,code=1)
        self.go()
        a,b = self.seats()
        self.assertEqual(plan.state(a)["closed"],"abandoned")
        self.assertEqual(set(plan.state(b)["groups"]), {"g1","g2"})
        self.counts(done=1)

    def test_before_launch(self):
        self.go(before=True,code=1)
        self.assertFalse(self.seats())
        self.assertEqual(len(self.orders()),1)
        self.go()
        self.assertEqual(len(self.orders()),1)
        self.assertEqual(plan.owed(self.orders()[0]["wanted"],self.seats())["g0"]["tries"],0)
        self.counts(done=1)

    def test_cut_twice(self):
        self.rules.update(groups=2,turns=1,limit=.01)
        self.now += 59.5
        self.go("--until","12:01",delay=2,code=1)
        self.now += 86400+59
        self.go("--until","12:02",delay=1,deaf=True,code=1)
        a = self.go(code=(0,1))
        self.counts(lost=1)
        self.assertIn("no end", a["given_up"][0]["why"])
        self.assertEqual(len(self.seats()),2)
        self.assertEqual(set(plan.state(self.seats()[1])["groups"]), {"g1"})

    def test_unavailable(self):
        for i in range(5):
            self.go(base=True, archive="v1", code=1)
            self.counts(pending=1)
            self.assertIn("archive not ready", str(self.answer["waiting"]))
            self.assertFalse(self.seats())
        self.assertEqual(len(self.orders()),1)
        self.go()
        self.counts(done=1)

    def test_a_file_that_is_not_there_yet(self):
        for i in range(5):          # nothing else to measure: no order, asked again at every start
            self.go(missing="0", code=1)
            self.assertFalse(self.orders())
            self.assertEqual([("pear 0","waiting for file 0")], [(w["what"],w["why"]) for w in self.answer["waiting"]])
        self.go(groups=2, turns=2, missing="1", code=1)     # the other file is measured, this one is said
        self.assertEqual(["0"]*1, [r["asked"]["file"] for r in self.orders()[0]["wanted"]["rows"]])
        self.assertIn("pear 1: waiting for file 1", self.msg)
        self.counts(done=1)

    def test_an_order_names_the_content(self):
        self.go(named=True)
        self.assertEqual({"sha256:fruit"}, {r["asked"]["file_mark"] for r in self.orders()[0]["wanted"]["rows"]})
        self.counts(done=1)

    def test_early_releases_and_releases_without_files(self):
        self.go(tags=["v3-rc1","v2","v1"], empty=["v2"])
        self.assertEqual(self.orders()[-1]["cause"]["new"], "v1")
        self.assertIn("v2 has no files for", self.msg)
        self.go(tags=["v3-rc1","v2","v1"])
        self.comparison(["v1","v2"])

    def test_a_file_that_no_list_names_any_more(self):
        self.go(groups=2, archive="v1", code=1)
        why = "0 was measured from fruit, a file of this computer, and no line of the lists names it now. Add it again"
        self.go(groups=2, gone={"0": why}, code=1)
        self.assertEqual([why], [w["why"] for w in self.answer["waiting"]])
        self.assertEqual(["1"], [r["asked"]["file"] for r in read(self.seats()[0]/"plan.json")["rows"]])

    def test_a_plan_without_a_limit(self):
        self.go("--until","12:01",limit=0,code=1)       # run.py writes null: 300 seconds a launch
        self.assertIn("shortest needs 600s",str(self.answer["waiting"]))
        self.assertFalse(self.answer["errors"])

    def test_a_wish_for_a_file_whose_list_has_no_mark(self):
        self.go(unmarked=True)
        self.go(unmarked=True,wishes=[["pear","v1","v2","0","bench"]])
        self.go(unmarked=True,wishes=[["pear","v1","v2","0","bench"]])
        self.assertEqual(self.orders()[-1]["cause"]["again"][0][3],"0",self.out)

    def test_full(self):
        self.go(names=["nut","pear"],full="nut",code=1)
        self.assertEqual([dict(what="nut",why="The disk is full")],self.answer["waiting"])
        self.assertFalse(self.answer["errors"])
        self.counts(done=1,pending=1)
        self.assertEqual(read(self.seats()[0]/"plan.json")["rows"][0]["asked"]["runtime"],"pear")

    def test_offline(self):
        self.rules.update(names=["pear","nut"])
        self.go(archive="v1",code=1)
        (self.home/"cached").touch()
        self.go(down=True,code=1)
        self.counts(done=2)
        self.assertEqual(self.msg.count("network is down"),1)

    def test_too_late(self):
        self.go("--until","12:01",groups=2, counts={"0":4}, code=1)
        self.assertFalse(self.seats())
        self.assertIn("120",self.msg)
        self.assertIn("too late today",str(self.answer["waiting"]))

    def test_damage(self):
        (self.results/"alien").mkdir(parents=True)
        (self.results/"torn").mkdir()
        (self.results/"torn/plan.json").write_text("{")
        (self.results/"orders").mkdir()
        (self.results/"orders/bad.json").write_text("{}")
        self.go(code=(0,1))
        for bad in ["alien","torn","bad.json"]:
            self.assertIn(bad,self.msg)
        self.counts(done=1)

    def test_retired(self):
        self.go(archive="v1",code=1)
        self.go(names=[])
        self.counts(done=1)
        self.assertIn("pear",read(self.seats()[0]/"plan.json")["lines"]["runtimes"])

    def test_short(self):
        """A launch that dies twice in one day is owed, and no third try follows that day."""
        self.go(short=1,code=1)
        self.counts(pending=1)
        self.assertEqual(len(self.seats()),2)
        self.assertEqual(self.answer["waiting"][0]["why"],"no reply")
        self.go()
        self.counts(done=1)
        self.assertEqual(len(self.seats()),3)

    def test_a_launch_that_died_is_measured_again_the_same_day(self):
        """Once, after everything else. The first try stays on record, and nothing is owed any more."""
        self.go(short=1,luck=True)
        self.counts(done=1)
        first,second = sorted(self.seats(),key=lambda f: (f/"plan.json").stat().st_mtime_ns)
        self.assertEqual(["short","whole"],[max(r["state"] for r in plan.state(f)["rows"].values()) for f in (first,second)])
        self.assertIn("was measured again after a launch had died",self.msg)

    def test_a_second_try_is_no_second_night(self):
        """A start that goes on over noon reaches another evening, and there it gives up nothing that one start alone has tried."""
        self.now -= 3600        # eleven
        self.go(short=1,long=7200,code=1)
        self.assertEqual(len(self.seats()),2)
        self.counts(pending=1)
        self.now += 7*86400
        (self.home/"died").unlink()
        self.go(short=1,code=1)
        self.counts(lost=1)

    def test_second_tries_bring_the_end_no_nearer(self):
        """Six tries are six starts. Each day one launch dies once, and the window holds a few of the rows."""
        self.rules.update(groups=8)
        for day in range(3):
            self.go("--until","12:04",short=1,luck=True,seconds=10,code=1)
            self.assertEqual(len(self.seats()),2*day+2)
            self.counts(pending=1)
            (self.home/"died").unlink()
            self.now += 86400

    def test_no_second_try_on_a_busy_machine(self):
        """Other programs stood in its way, and a second try would only meet them again."""
        self.go(crowd=1,code=1)
        self.assertEqual(len(self.seats()),1)
        self.counts(pending=1)

    def test_no_second_try_without_time(self):
        """What is said stays the launch that died, not the time that is missing."""
        self.go("--until","12:03",short=2,seconds=100,code=1)       # it took more than the three minutes
        self.assertEqual(len(self.seats()),1)
        self.assertEqual(self.answer["waiting"][0]["why"],"no reply")

    def test_make_failed(self):
        self.go()
        old = self.page.read_bytes()
        self.rules.update(tags=["v2","v1"])
        self.go(fail=True,code=1)
        self.assertIn("page jammed",self.msg)
        self.assertEqual(self.page.read_bytes(),old)
        self.assertEqual(len(self.seats()),2)
        self.go()
        self.assertNotEqual(self.page.read_bytes(),old)
        self.assertFalse(self.answer["measured"])

    def six(self, **fault):
        for _ in range(6):
            self.go(code=1, **fault)
        self.go(code=(0,1))
        self.assertEqual(len(self.seats()),6)
        self.engines_stopped()
        self.counts(lost=1)
        self.assertIn("6", str(self.answer["given_up"]))

    def test_base_kills(self):
        self.six(base=True,kill=1)

    def test_changed_row(self):
        self.six(change=True)

    def test_daily(self):
        self.rules.update(groups=3,turns=1)
        self.go("--until","12:02",code=1)
        self.now += 86400
        self.go("--until","12:02",tags=["v2","v1"],code=1)
        self.assertEqual(len(self.orders()),1)
        self.now += 86400
        self.go(tags=["v3","v2","v1"])
        self.assertEqual([o["cause"]["new"] for o in self.orders()],["v1","v3"])
        self.assertEqual(self.orders()[1]["cause"]["old"],"v1")
        self.assertEqual([read(s/"plan.json")["week"] for s in self.seats()],
                         [self.orders()[0]["id"]]*3+[self.orders()[1]["id"]])

    def test_supersede(self):
        self.go(archive="v1",code=1)
        self.go(archive="v1",tags=["v2","v1"])
        self.go(tags=["v2","v1"])
        self.assertEqual(len(self.seats()),1)
        self.assertEqual(self.orders()[-1]["cause"]["new"],"v2")
        self.counts(done=1)

    def test_incomplete_plan(self):
        self.go()
        for fault in ("forget","split"):
            with self.subTest(fault=fault):
                self.go(tags=["v2","v1"],code=1,**{fault:True})
                self.assertEqual(len(self.orders()),1)
                self.assertEqual(len(self.seats()),1)
                self.assertIn("release", self.msg)

    def test_what_one_release_cannot_do_is_left_out_with_its_reason(self):
        self.go(groups=3)
        self.go("--dry-run",groups=3,tags=["v2","v1"],cannot=[["1","v1"]])
        self.assertIn("pear fruit test core is left out",self.msg)
        self.go(groups=3,tags=["v2","v1"],cannot=[["1","v1"]])
        self.assertIn("is left out, no row for release v1: pear v1 does not support the thinking option.",self.msg)
        order = self.orders()[-1]
        self.assertEqual({"0","2"},{r["asked"]["file"] for r in order["wanted"]["rows"]})
        self.assertEqual(["pear v1 does not support the thinking option.","To fetch: nothing"],order["said"])
        self.counts(done=1)

    def test_withdrawn(self):
        self.go(tags=["v2"])
        self.go(tags=["v1"])
        self.assertEqual(len(self.seats()),1)
        self.assertIn("v2",self.msg)
        self.assertIn("v1",self.msg)

    def test_replaced(self):
        p = self.home/"bin"
        p.write_bytes(b"1")
        self.rules.update(local={"program":str(p)})
        self.go(before=True,code=1)
        p.write_bytes(b"2")
        self.go()
        self.assertEqual(len(self.orders()),2)
        self.assertEqual(len(self.seats()),1)
        self.counts(done=1)

    def test_pipes(self):
        start = time.monotonic()
        self.go(names=["pear","nut"],kill=1,code=1)
        self.assertLess(time.monotonic()-start,WAIT)
        self.engines_stopped()
        self.assertEqual(len(self.seats()),2)
        self.assertEqual(len((self.home/"engines").read_text().splitlines()),4)

    @unittest.skipIf(os.name=="nt","Unix watcher")
    def test_installer_ends_with_the_week(self):
        (self.home/"next/start.py").write_text('import week\nweek.call("next/engine.py","running","--night","2026-12-01")')
        p = self.running()
        p.kill()
        p.communicate(timeout=WAIT)
        for _ in range(500):
            try: return self.engines_stopped()
            except AssertionError: time.sleep(.01)
        os.kill(int((self.home/"engines").read_text().split()[1]),9)
        self.fail("installer still running")

    @unittest.skipIf(os.name=="nt","Unix signal")
    def test_terminate(self):
        p = self.running(pause=True,deaf=True)
        p.terminate()
        out,err = p.communicate(timeout=WAIT)
        self.assertFalse((self.home/"resume").exists())
        self.engines_stopped()
        self.assertTrue(out,err)
        self.assertEqual(json.loads(out.splitlines()[-1])["form"],1)
        self.go()
        self.assertEqual(plan.state(self.seats()[0])["closed"],"abandoned")
        self.counts(done=1)

    def test_past(self):
        self.go()
        self.rules.update(tags=["v2","v1"])
        for _ in range(2):      # two starts in one night are one try
            self.go(short=1,code=1)
            self.counts(pending=1)
        self.now += 86400
        self.go(short=1,code=1)
        self.counts(lost=1)
        self.go(tags=["v3","v2","v1"],move=True,code=10)
        self.counts(done=1)
        self.assertFalse(self.answer["given_up"])
        self.assertEqual(self.orders()[-1]["cause"]["old"],"v1")

    def test_a_page_with_omissions(self):
        self.go()
        old = self.page.read_bytes()
        self.rules.update(tags=["v2","v1"])
        a = self.go(differ=True,move=True,code=10)
        self.assertEqual(a["errors"], [])
        self.assertNotEqual(self.page.read_bytes(),old)
        self.assertEqual((a["page"],a["moved"],len(a["measured"])),("page",True,1))
        self.assertEqual(self.go()["errors"],[])

    def test_what_moved_comes_from_this_page(self):
        self.assertIs(self.go()["moved"],False)
        self.assertIs(self.go(move=True)["moved"],True)
        said = self.msg.splitlines()[0]
        for word in ("pear","slower","12","rate","bench","core","chat","fruit","v1","v2"): self.assertIn(word,said)
        self.assertNotIn("fig",self.msg)
        self.assertIsNone(self.go(fail=True,move=True,code=1)["moved"])     # the file of the last start lies there still
        self.assertIsNone(self.go(nowatch=True)["moved"])

    def test_the_speeds_of_two_releases_are_one_line(self):
        self.go()
        self.assertIn("pear v1: first release here, no earlier run to compare",self.msg.splitlines()[0])
        self.go()
        self.assertNotIn("first release here",self.msg)       # nothing was measured
        pears = lambda *calls: [["pear","v1","v2",44.71,54.3,c,m] for c,m in calls]
        self.go(tags=["v2","v1"],speeds=[["fig","v1","v2",1,2,"faster","rate"],["pear","v0","v2",1,2,"faster","rate"],
                                         *pears(("open","rate"),("faster","rate"),("slower","start"))])
        self.assertEqual(self.msg.splitlines()[0],"pear v1 -> v2: 44.7 -> 54.3 tokens/s, 21 percent faster "
                                                  "(Reply, fruit4, test, core; 1 more in watch.json)")
        self.go(tags=["v3","v2","v1"],speeds=[["pear","v2","v3",143.6,140.2,"small","rate"]])
        self.assertIn("pear v2 -> v3: 144 -> 140 tokens/s, too small a move to report",self.msg)
        self.go(tags=["v4","v3"],speeds=[["pear","v3","v4",19,22,"open","rate"],["pear","v3","v4",10,30,"open","rate"]])
        self.assertIn("pear v3 -> v4: 19 -> 22 tokens/s, not decided",self.msg)
        self.go(tags=["v5","v4"])
        self.assertIn("pear v4 -> v5: no usable comparison for these releases on this machine",self.msg)
        self.now += 29*86400
        self.go(tags=["v5","v4"])
        self.assertIn("pear v5: measured again, alone",self.msg)

    def test_help_says_what_each_argument_does(self):
        out = subprocess.run([sys.executable,"-B",HERE/"week.py","--help"],stdout=subprocess.PIPE,text=True,check=True).stdout
        for word in "model runtime task processor fact on until clock results page dry-run".split():
            self.assertRegex(" ".join(out.split("\n\n",1)[1].split()),rf"--{word}( [^-]|$)")
        self.assertIn("exit code:",out)

    def test_hung(self):
        self.go(archive="v1",code=1)
        start = time.monotonic()
        self.go(hang=True,code=1)
        self.assertLess(time.monotonic()-start,WAIT)
        self.assertEqual(self.trace().count("known pear"),2)
        self.assertLess(self.trace().index("measure s000"),len(self.trace())-1-self.trace()[::-1].index("known pear"))
        self.counts(done=1)

class Findings(Garden):
    def test_runner_contract(self):
        self.go()
        self.assertTrue(any("--into records" in line for line in self.trace()))
        self.counts(done=1)

    def test_expired_short(self):
        self.go(archive="v1",code=1)
        self.now += 30*86400
        self.go(short=1,code=1)
        self.assertEqual(len(self.seats()),2)
        self.assertEqual({read(f/"plan.json")["week"] for f in self.seats()},{self.orders()[-1]["id"]})
        self.counts(pending=1)

    def test_direct(self):
        self.go()
        self.go()
        self.assertEqual([line for line in self.trace() if line.startswith("make ")],["make page"]*2)

    def test_local_base(self):
        import hashlib
        (self.home/"check").write_bytes(b"check")
        self.go(base=True,check="sha256:"+hashlib.sha256(b"check").hexdigest())
        self.counts(done=1)

    def test_window(self):
        self.go()
        self.go(tags=["v12","v11","v10"])
        self.assertIn("v11",self.msg)
        self.assertIn("v10",self.msg)
        self.assertIn("v1 ",self.msg)
        self.assertIn("known",self.msg)

    def test_unknown_and_skew(self):
        self.go(kill=1,code=1)
        folder = self.seats()[0]
        path = folder/"plan.json"
        path.write_text(json.dumps(dict(read(path),week="unknown")))
        self.go(skew=1000)
        self.assertIsNone(plan.state(folder)["closed"])
        self.go()
        self.assertEqual(len(self.seats()),2)
        self.counts(done=1)

    def test_linear(self):
        for i in range(1,6): self.go(tags=["v"+str(i)])
        path = self.home/"reads"
        path.write_text("")
        self.go("--until","12:48",tags=["v5"])
        self.assertLessEqual(path.stat().st_size,2*len(self.seats()))

    def test_dry_recovery(self):
        self.go(kill=1,code=1)
        before = self.trace()
        self.go("--dry-run",missing="0")
        self.assertIn("if its files can be had",self.msg)
        self.assertIsNone(plan.state(self.seats()[0])["closed"])
        self.assertFalse(any(x.startswith(("measure","file","archive")) for x in self.trace()[len(before):]))

    def test_unknown_runtime(self):
        self.go("--runtime","no-such",code=2)
        self.assertIn("no-such",self.msg)

    def test_error_group(self):
        self.go(group="error")
        self.counts(done=1)

    def test_mismatch(self):
        self.go()
        path = next((self.results/"orders").glob("*.json"))
        order = read(path)
        order["cause"]["new"] = "v2"
        path.write_text(json.dumps(order))
        self.go(tags=["v2"],code=1)
        self.assertIn(path.name,self.msg)
        self.assertEqual(len(self.orders()),2)
        self.counts(done=1)

    def test_broken_lists(self):
        self.go(bad=True,code=2)
        self.assertIn("files.jsonl:4",str(self.answer["errors"]))
        self.assertIn(self.out.strip(),(self.results/"orders/answers.txt").read_text())

    def test_priority(self):
        a = self.go(names=["r"+str(i) for i in range(13)],missing="0",code=1)
        self.assertEqual(len(a["waiting"]),13)
        self.assertIn("waiting for file",self.msg.splitlines()[0])
        self.assertRegex(self.msg.splitlines()[-1],r"[0-9]+ more")

    def test_write_failure(self):
        (self.results/"orders/answers.txt").mkdir(parents=True)
        self.go(code=1)
        self.assertIn("answers.txt",str(self.answer["errors"]))

    def test_real_lock(self):
        p = self.running(pause=True)
        try:
            self.go("--results","other")
            self.assertIn("another run is measuring",self.msg)
            self.assertFalse(list((self.home/"other").glob("*/plan.json")))
        finally:
            (self.home/"resume").touch()
            p.communicate(timeout=WAIT)
        self.assertEqual(p.returncode,0)
        self.engines_stopped()

class More(Garden):
    @unittest.skipIf(os.name=="nt","Unix signal")
    def test_interrupt(self):
        p = self.running(pause=True)
        p.send_signal(signal.SIGINT)
        out,err = p.communicate(timeout=WAIT)
        self.assertTrue((self.home/"stopped").exists(),out+err)
        self.engines_stopped()
        self.go()
        self.counts(done=1)


    @unittest.skipIf(os.name=="nt","SIGTERM on Unix")
    def test_deadline(self):
        self.now += 59.5
        self.go("--until","12:01",delay=1,limit=.01,code=1)
        self.assertTrue((self.home/"stopped").exists(),"runner was not asked first")
        self.assertIn("limit 0.5",self.trace())        # what was left of the day
        self.assertIn("time limit",self.msg)
        self.engines_stopped()

    def test_answers_are_kept(self):
        self.go()
        self.go(missing="0",tags=["v2","v1"],code=1)
        kept = (self.results/"orders/answers.txt").read_text()
        self.assertEqual(kept.count('{"form": 1'),2)
        self.assertIn(self.msg.splitlines()[-1],kept)
        self.go("--dry-run",code=(0,1))
        self.assertEqual(kept,(self.results/"orders/answers.txt").read_text())

    def test_cannot_start(self):
        self.go(refuse=True,code=1)
        self.assertFalse(self.seats())
        self.assertIn("cannot start",self.msg)
        before = self.orders()
        self.go()
        self.assertEqual(before,self.orders())
        self.counts(done=1)

    def test_unrelated(self):
        self.go(kill=1,code=1)
        old = self.seats()[0]
        doc = read(old/"plan.json")
        doc.pop("week")
        (old/"plan.json").write_text(json.dumps(doc))
        self.go()
        self.assertIsNone(plan.state(old)["closed"])
        self.assertEqual(len(self.seats()),2)

    def test_oldest(self):
        self.go(archive="v1",code=1)
        self.go(names=["nut"],archive="v1",code=1)
        self.go(names=[])
        names = [read(f/"plan.json")["rows"][0]["asked"]["runtime"] for f in self.seats()]
        self.assertEqual(names,["pear","nut"])

    def test_partial(self):
        self.rules.update(groups=3)
        self.go(missing="1",code=1)
        self.assertEqual(set(plan.state(self.seats()[0])["groups"]),{"g0","g2"})
        self.assertEqual(self.orders()[0]["cause"]["without"],["1"])
        self.go(missing="1",code=1)         # still not there: said, no second order
        self.assertEqual(len(self.orders()),1)
        self.go()
        self.assertEqual(set(plan.state(self.seats()[1])["groups"]),{"g1"})
        self.assertNotIn("without",self.orders()[1]["cause"])
        self.go()
        self.assertEqual(len(self.orders()),2)
        self.go(tags=["v2","v1"])           # the next release is compared on all of them
        self.assertEqual(len(self.orders()[-1]["wanted"]["rows"]),6)

    def test_dry_final_attempt(self):
        self.go(kill=1,code=1)
        self.now += 86400
        self.go(kill=1,code=1)
        before = {p:p.read_bytes() for p in self.results.rglob("*") if p.is_file()}
        self.go("--dry-run",code=(0,1))
        self.counts(lost=1)
        self.assertNotIn("would measure",self.msg)
        self.assertEqual(before,{p:p.read_bytes() for p in self.results.rglob("*") if p.is_file()})

    def test_unranked(self):
        self.rules.update(unranked=True)
        self.go()
        self.go(tags=["v2","v1"])
        self.assertIsNone(self.orders()[-1]["cause"]["rank"])
        self.assertEqual(self.orders()[-1]["cause"]["old"],"v1")
        self.go()
        self.assertEqual(len(self.orders()),2)

    def test_unsuitable(self):
        self.go("--processor","unavailable")
        self.assertFalse(self.orders())
        self.assertNotIn("known pear",self.trace())
        self.go("--model","vegetable")
        self.assertFalse(self.orders())

    def test_machine(self):
        self.go(kill=1,code=1)
        with subprocess.Popen([sys.executable,"next/machine.py"],cwd=self.home,env=dict(os.environ,**self.environment()),
                              stdout=subprocess.PIPE, text=True) as runner:
            try:
                self.assertEqual(runner.stdout.readline(),"ready\n")
                self.go()
                self.assertIn("another run is measuring",self.msg)
                self.assertIsNone(plan.state(self.seats()[0])["closed"])
            finally:
                runner.terminate()

    def test_old_and_new(self):
        self.go(archive="v1",code=1)
        self.go(names=["nut"],archive="v1", tags=["v2"],code=1)
        self.counts(done=1,pending=1)
        self.go(names=[])
        self.counts(done=2)

    def test_local(self):
        path = self.home / "binary"
        path.write_bytes(b"one")
        self.rules.update(local=dict(program=str(path)))
        self.go()
        self.go()
        self.counts(done=1)
        new = self.home / "new"
        new.write_bytes(b"two")
        self.rules.update(local=dict(program=str(new)))
        self.go()
        self.counts(done=1)
        pair = self.orders()[-1]["cause"]
        self.assertIsNone(pair["old"])         # the old program cannot be told apart by its path: the new one alone
        self.assertTrue(pair["new"].startswith("sha256:"))
        self.assertEqual(len(self.seats()),2)
        new.write_bytes(b"three")
        self.go()
        self.assertIsNone(self.orders()[-1]["cause"]["old"])

    def test_dry_and_selection(self):
        self.rules.update(names=["pear","nut"])
        self.go("--dry-run","--model","fruit","--runtime","nut","--task","test",
                "--processor","core","--fact","fresh=yes","--on","A")
        self.assertFalse(self.results.exists())
        self.assertIn("nut",self.msg)
        self.assertNotIn("pear",self.msg)
        for arg in ["--model fruit","--task test","--processor core","--fact fresh=yes","--on A"]:
            self.assertIn(arg," ".join(self.trace()))
        self.assertFalse(self.page.exists())

    def test_invalid(self):
        p = self.start(bad=True)
        out,err = p.communicate(timeout=WAIT)
        self.assertEqual(p.returncode,2)
        self.assertIn("files.jsonl:4",out+err)
        for args in [("--until","24:60"),("--clock","Someday 13:00"),("--fact","wrong")]:
            p = self.start(*args)
            output = p.communicate(timeout=WAIT)
            self.assertEqual(p.returncode,2,output)

    def test_horizon(self):
        self.rules.update(groups=1)
        self.go(archive="v1",code=1)
        self.now += 27*86400
        self.go(archive="v1",code=1)
        self.counts(pending=1)
        self.now += 2*86400
        self.go(archive="v1",code=(0,1))
        self.assertEqual((len(self.orders()),self.seats()),(2,[]))

    def test_refresh(self):
        self.go()
        self.now += 27*86400
        self.go()
        self.counts(done=1)
        self.now += 2*86400
        self.go()
        self.counts(done=1)
        self.assertEqual(len(self.seats()),2)

    def test_fit(self):
        self.rules.update(groups=3,base=True)
        self.go("--until","12:06",code=1)
        self.assertEqual(set(plan.state(self.seats()[0])["groups"]),{"g-1","g0","g1"})
        self.go()
        self.counts(done=1)

    def test_the_rests_before_the_launches_count(self):
        self.go(short=2,seconds=5,rest=120,code=1)
        self.go("--until","12:03",rest=120,code=1)          # two launches of 5 seconds, each after two minutes
        self.assertEqual(len(self.seats()),2); self.assertIn("shortest needs 250s",str(self.answer["waiting"]))
        self.go("--until","12:06",rest=120)
        self.counts(done=1)

    def test_what_a_launch_took(self):
        self.go(short=2,seconds=5,code=1)
        self.go("--until","12:01")
        self.counts(done=1)

    def test_median(self):
        self.rules.update(turns=3)
        self.go(short=3,times={"1":2,"2":25,"3":25},code=1)
        self.go("--until","12:01",code=1)       # 3 times 25 seconds do not fit, 3 times 2 would
        self.assertEqual(len(self.seats()),2)

    def test_the_watch_is_not_started_here(self):
        (self.home/"next/watch.py").write_text("import sys; sys.exit('started twice')")
        self.assertEqual(self.go()["errors"],[])

    def test_clock(self):
        p = self.start("--clock","Sun 03:00","--model","pink pear")
        out, err = p.communicate(timeout=WAIT)
        self.assertEqual(p.returncode,0,err)
        from xml.sax.saxutils import escape
        me = subprocess.check_output([sys.executable,"-S","-c","import sys; print(sys.executable)"],text=True).strip()
        args = [me,str(self.home/"next/week.py"),"--results","records","--page","page",
                "--model","pink pear"]
        cron = "0 3 * * 0 cd " + shlex.quote(str(self.home)) + " && " + shlex.join(args)
        items = "\n".join("\t\t<string>"+escape(a)+"</string>" for a in args)
        launchd = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>edge-llm-bench.week</string>
	<key>WorkingDirectory</key>
	<string>{escape(str(self.home))}</string>
	<key>ProgramArguments</key>
	<array>
{items}
	</array>
	<key>StartCalendarInterval</key>
	<dict>
		<key>Weekday</key>
		<integer>0</integer>
		<key>Hour</key>
		<integer>3</integer>
		<key>Minute</key>
		<integer>0</integer>
	</dict>
</dict>
</plist>'''
        me, rest, home = ("'" + text.replace("'","''") + "'" for text in (args[0], subprocess.list2cmdline(args[1:]), str(self.home)))
        win = ("Register-ScheduledTask edge-llm-bench.week -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 03:00) "
               f"-Action (New-ScheduledTaskAction {me} {rest} {home})")
        self.assertEqual(out,cron+"\n"+launchd+"\n"+win+"\n")
        self.assertFalse(self.results.exists())


class Read(Garden):
    wish = [["pear","v1","v2","0","bench"]]

    def test_a_build_of_this_computer_is_no_release(self):
        self.go()
        self.go(tags=["v2","v1"],mixed=True)
        self.assertEqual(len(self.orders()),1)
        self.assertIn("has no release",self.msg)

    def test_a_group_goes_whole_and_comes_back_whole(self):
        self.rules.update(groups=3,together={"0":"g0","1":"g0"})
        self.go(missing="1",code=1)
        self.assertEqual(self.orders()[0]["cause"]["without"],["0","1"])
        self.go(); self.go()
        files = [{r["asked"]["file"] for r in o["wanted"]["rows"]} for o in self.orders()]
        self.assertEqual(files,[{"2"},{"0","1"}])

    def test_what_was_left_out_waits_until_all_of_it_is_there(self):
        self.rules.update(groups=3,together={"0":"g0","1":"g0"})
        self.go(missing="1",code=1)
        for _ in range(2): self.go(missing="1",together={},code=1)     # one of the two could go alone now
        self.assertEqual(len(self.orders()),1)
        self.go()
        self.assertEqual((len(self.orders()),len(self.seats())),(2,2))

    def test_an_older_release_takes_no_place_of_a_newer_one_that_waits(self):
        self.go()
        self.go(tags=["v3","v2","v1"],archive="v3",code=1)
        self.go(tags=["v3","v2","v1"],archive="v3",empty=["v3"],code=1)
        self.assertEqual([o["cause"]["new"] for o in self.orders()],["v1","v3"])
        self.go(tags=["v3","v2","v1"])
        self.comparison(["v1","v3"])

    def test_a_wish_for_the_first_reply_and_one_for_the_later_are_one_order(self):
        wishes = [["pear","v1","v2","0","bench",reply] for reply in ("first","later")]
        for _ in range(3): self.go(replies=5,wishes=wishes)
        o = self.orders()[-1]
        self.assertEqual((len(self.orders()),len(o["cause"].get("again",[])),len(o["wanted"]["rows"])),(2,2,2))
        self.assertNotIn("cannot measure",self.msg)

    def test_no_order_without_its_base(self):
        self.go(groups=2,base=True,missing="0",code=1)
        self.assertEqual(self.orders(),[])

    def test_what_was_left_out_is_ordered_once(self):
        self.rules.update(groups=2)
        self.go(missing="1",code=1)
        for _ in range(3): self.go("--until","12:01",counts={"1":40},code=(0,1))
        self.assertEqual(len(self.orders()),2)
        self.go()
        self.assertIn("pear v1: started a run for the previously missing files",self.msg)
        self.counts(done=1)

    def test_a_wish_takes_no_place_of_an_order_that_waits(self):
        self.go(wishes=self.wish)
        self.go(tags=["v3","v1"],archive="v3",wishes=self.wish,code=1)
        self.go(tags=["v3","v1"],archive="v3",wishes=self.wish,code=1)
        self.assertEqual([o["cause"]["new"] for o in self.orders()],["v1","v3"])
        for _ in range(2): self.go(tags=["v3","v1"],wishes=self.wish)       # the wish comes with the next start, from its page
        self.assertEqual([read(f/"plan.json")["rows"][-1]["asked"]["release"] for f in self.seats()],["v1","v3","v2"])

    def test_a_wish_is_measured_as_it_was_asked(self):
        for wishes,args,word in (([["pear","v1","v1","0","bench"]],[],"one release"),(self.wish,["--fact","threads=8"],"")):
            with self.subTest(word=word):
                for _ in range(3): self.go(*args,wishes=wishes)
                self.assertEqual([o["cause"].get("again") for o in self.orders()],[None])
                self.assertIn(word,self.msg)

    def test_a_pair_that_is_not_there_makes_room(self):
        wishes = [["pear","v8","v9","0","bench"],*self.wish]
        for _ in range(3): self.go(unnamed=["9"],wishes=wishes)
        o = self.orders()[-1]["cause"]
        self.assertEqual((o["old"],o["new"]),("v1","v2"))

    def test_no_release_has_files(self):
        self.go(tags=["v2","v1"],empty=["v2","v1"],code=1)
        self.assertEqual(self.orders(),[])
        self.assertIn("v2, v1 has no files",str(self.answer["waiting"]))

    def test_the_content_of_the_plan_is_fetched(self):
        self.go()
        self.assertEqual((self.home/"marks").read_text().split()[-1],"sha256:fruit")

    def test_a_saved_order_tells_no_result(self):
        self.go(archive="v1",code=1)
        p = next((self.results/"orders").glob("*.json"))
        for debt in ({"g0":{"state":"done"}},None):
            p.write_text(json.dumps(dict(read(p),debt=debt)))
            self.go(archive="v1",code=1)
            self.counts(pending=1)

    def test_a_program_that_was_replaced_by_another_file(self):
        for n in "ab": (self.home/n).write_text(n)
        self.go("--until","12:01",local={"program":"a"},counts={"0":40},code=1)
        self.go(local={"program":"b"},replaced="a is gone",code=(0,1))
        self.assertEqual(len(self.orders()),2)
        self.assertEqual(len(self.seats()),1)

    def test_a_runtime_that_left_the_lists_is_finished(self):
        self.go(names=["pear","nut"],archive="v1",code=1)
        self.go("--runtime","pear",names=["nut"])
        self.assertEqual(len(self.seats()),2)
        self.go("--runtime","fig",names=["nut"],code=2)

    def test_a_listed_order_goes_before_the_name(self):
        self.go(tags=["v3","v2"],listed={"v3":[1],"v2":[2]})
        self.assertEqual(self.orders()[0]["cause"]["new"],"v2")

    @unittest.skipIf(os.name=="nt","Unix signal")
    def test_a_stop_while_a_file_comes(self):
        p = self.running(slow=True,groups=2)
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=WAIT)
        self.assertEqual((self.trace().count("file 0"),self.trace().count("file 1")),(1,0))
        self.assertEqual(self.orders(),[])

    def test_words_that_no_list_knows(self):
        for k in ("runtime","model","task"): self.go("--"+k,"fig",known=True,code=2)

class HistoryGarden(Garden):
    """A fresh disk per seed. Amortize startup, still run the real main, locks and subprocesses."""
    proc = None
    def tick(self, *args, kill_week=False, **changes):
        if not self.proc:
            self.proc = subprocess.Popen([sys.executable,"-B","-S","next/start.py","--history"],
                env=dict(os.environ, **self.environment()), cwd=self.home,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.addCleanup(self.proc.communicate,timeout=WAIT)
        argv = ["--results","records","--page","page",*args]
        print(json.dumps([argv,self.environment(**changes)]),file=self.proc.stdin,flush=True)
        self.now += 1
        if kill_week:
            for _ in range(4000):      # a busy computer may need long to begin
                if (self.home/"running").exists(): break
                time.sleep(.005)
            self.assertTrue((self.home/"running").exists())
            self.proc.kill()
            self.proc.wait(timeout=WAIT)
            self.proc = None
            return
        out = []
        for line in self.proc.stdout:
            if line.startswith("exit "):
                self.assertIn(int(line.split()[-1]),(0,1),out)
                self.engines_stopped()
                return json.loads(out[-1])
            out.append(line)
        self.fail(out)

def history(seed):
    g = HistoryGarden()
    g.setUp()
    try:
        rng = random.Random(seed)
        g.rules.update(groups=rng.randint(1,3),turns=rng.randint(1,2),base=rng.choice([True,False]))
        shocks = ["engine","week","runner"]
        rng.shuffle(shocks)
        changes = {"engine":dict(engine=True), "week":dict(kill_week=True,orphan=True),
                   "runner":dict(kill=rng.randint(1,g.rules["turns"]*g.rules["groups"]))}
        for how in shocks:
            prior = len(g.seats())
            g.tick(**changes[how])
            g.assertEqual(len(g.seats()),prior+1)
            if how=="week":
                # SIGKILL delivery to the group can race the test's lock probe.
                for _ in range(6000):
                    try: g.engines_stopped()
                    except AssertionError: time.sleep(.005)
                    else: break
                g.engines_stopped()
            if rng.random()<.5: g.rules["tags"].insert(0,"v"+str(len(g.rules["tags"])+1))
        g.rules["tags"].insert(0,"v"+str(len(g.rules["tags"])+1))
        g.tick("--until","12:%02d"%rng.randint(1,7),missing=str(rng.randrange(g.rules["groups"])),
               kill=rng.choice([None,None,1]),change=rng.random()<.2)
        for _ in range(8):
            a = g.tick()
            if not a["orders"]["open"] and not a["measured"] and not a["errors"]: break
        else: g.fail(a)
        g.assertTrue(g.orders())
        g.assertEqual(a["orders"]["done"]+a["orders"]["given_up"],1)
        seats, latest = collections.defaultdict(list), {}
        for folder in g.seats():
            g.assertTrue(plan.state(folder)["closed"])
            seats[read(folder/"plan.json")["week"]].append(folder)
        for o in g.orders():
            latest[o["cause"]["runtime"]] = o
            g.assertLessEqual(len(seats[o["id"]]),6)
        g.assertEqual(latest["pear"]["cause"]["new"],g.rules["tags"][0])
        for o in latest.values():
            owned = seats[o["id"]]
            debt = plan.owed(o["wanted"],owned)
            g.assertTrue(owned)
            for d in debt.values():
                if len(owned)<6: g.assertIn(d["state"],("done","given-up"))
                if d["state"]=="given-up": g.assertEqual(d["tries"],2)
        g.engines_stopped()
    except Exception as exc:
        raise AssertionError(f"history {seed}, {g.rules}") from exc
    finally:
        g.doCleanups()

class Histories(unittest.TestCase):
    @unittest.skipIf(os.name=="nt","POSIX watcher")
    def test_watcher_cannot_start(self):
        import week
        from unittest.mock import Mock, patch
        child = Mock(pid=123)
        with patch.object(week.sp,"Popen",side_effect=[child,OSError("no watcher")]), \
                patch.object(os,"killpg") as kill, patch.object(week,"sweep") as sweep:
            with self.assertRaisesRegex(OSError,"no watcher"): week.call("releases.py","--night","2026-12-01")
        kill.assert_called_once_with(child.pid,9)
        child.wait.assert_called_once_with()
        sweep.assert_called_once()

    def test_hundred(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(history, range(100)))


class Story(unittest.TestCase):
    """Run the weekly pipeline with the stand-in engine and its local release catalog."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="week story ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve(); self.tree = self.home/"tree"; self.tree.mkdir()
        for name in ("next","scripts","prompts","devices","methodology"):
            shutil.copytree(HERE.parent/name,self.tree/name,ignore=shutil.ignore_patterns("__pycache__","*.png"))
        shutil.copytree(HERE.parent/"android/bench",self.tree/"android/bench",ignore=shutil.ignore_patterns("__pycache__"))
        self.mine = self.tree/"mine/lists"; (self.mine/"runtimes").mkdir(parents=True)
        # Keep the advertised GitHub release source valid in the lists. Resolve
        # only this fixture's publisher to its local catalog in the copied tree.
        local = (self.home/"rel/releases.json").as_uri()
        source = 'value = entry["releases"]'
        for name,before,after in (("releases.py",source,source+f'\n    if value == "github:example/standin": value = {local!r}'),
                ("run.py",'WAIT, DOWNLOAD = 5, ','WAIT, DOWNLOAD = 0, ')):
            text = (self.tree/"next"/name).read_text(encoding="utf8")
            self.assertEqual(text.count(before),1,before)
            (self.tree/"next"/name).write_text(text.replace(before,after),encoding="utf8")
        self.env = {k:v for k,v in os.environ.items() if k=="BENCH_TEST_COMPILED" or not k.startswith(("STANDIN_","BENCH_","GITHUB_","GH_"))}
        self.env.update(HOME=str(self.home),USERPROFILE=str(self.home),BENCH_CACHE=str(self.home/"cache"),HF_HOME=str(self.home/"hub"),
                        PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1")
        self.python("next/standin/engine.py","--make-model",self.home/"model","--bits","4","--megabytes","1")
        sys.path.insert(0,str(HERE)); import releases
        self.platform = releases.platform_here()
        self.engine = dict(id="standin",label="Stand-in",kinds=["example"],releases="github:example/standin",processors=dict(cpu=[]),
            programs={self.platform:dict(program="engine.py",archive="example-engine-{release}-"+self.platform+
                                         (".zip" if self.platform.startswith(("mac","win")) else ".tar.gz"))},
            version=dict(run=[sys.executable,"-B","{program}","--version"],read=r"(\S+)\s*$"),
            run=[sys.executable,"-B","{program}","-m","{file}","-f","{prompt_file}","-n","{tokens}"],
            reads=dict(decode_tps="reply eval time.*[(]([0-9.]+) tokens",reply="stdout"))
        self.put(self.engine)
        (self.mine/"models.jsonl").write_text('{"id":"example-2b","label":"Example 2B"}\n')
        self.line = json.dumps(dict(id="m4",model="example-2b",kind="example",facts=dict(bits="4"),**{"from":str(self.home/"model")}))+"\n"
        (self.mine/"files.jsonl").write_text(self.line)

    def put(self, entry): (self.mine/"runtimes"/(entry["id"]+".json")).write_text(json.dumps(entry))
    def python(self, *args): return subprocess.run([sys.executable,"-B",*map(str,args)],cwd=self.tree,env=self.env,check=True,timeout=60,
                                                   stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    def release(self, name, *more):
        self.python("next/standin/release.py",name,self.home/"rel",*more)
    def start(self, *args, runtime="standin"):
        return subprocess.Popen([sys.executable,"-B","next/week.py","--runtime",runtime,"--task","short-chat",*args],cwd=self.tree,
                                env=self.env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    def week(self, *args, code=0, **more):
        p = self.start(*args,**more); out,err = p.communicate(timeout=90)
        self.assertIn(p.returncode,(code,) if isinstance(code,int) else code,out+err)
        self.answer = json.loads(out.splitlines()[-1]); self.said = out
        self.orders = [read(f) for f in sorted((self.tree/"mine/results/orders").glob("*.json"))]
        self.seats = [f.parent for f in (self.tree/"mine/results").glob("*/plan.json")]
        self.last = self.orders[-1]["cause"]
        return {d["state"] for d in plan.owed(self.orders[-1]["wanted"],self.seats).values()}

    def test_story(self):
        self.release("v1")
        self.assertEqual({"done"},self.week())
        self.assertEqual((None,"v1",1,1),(self.last["old"],self.last["new"],len(self.orders),len(self.seats)))
        self.assertTrue((self.tree/"mine/page/index.html").is_file())
        self.assertTrue(all(r["asked"]["file_mark"].startswith("sha256:") for r in self.orders[0]["wanted"]["rows"]))
        self.week(); self.assertEqual((1,1),(len(self.orders),len(self.seats)))         # nothing new
        self.release("v2","--faster","33")
        self.assertEqual({"done"},self.week())
        self.assertEqual(("v1","v2"),(self.last["old"],self.last["new"]))
        rows = {r["asked"]["release"]:[x["at"] for x in r["launches"]] for r in self.orders[-1]["wanted"]["rows"]}
        self.assertEqual({"v1":[1,4,5],"v2":[2,3,6]},rows)                          # in turns
        if os.name=="posix":        # the runner dies in the middle
            self.release("v3"); self.env.update(STANDIN_TROUBLE="hang@3",STANDIN_COUNT=str(self.home/"count")); p = self.start()
            while p.poll() is None:         # the third launch hangs, so the second is the last however slow this computer is
                new = [f for f in (self.tree/"mine/results").glob("*/0002.json") if f.parent not in self.seats]
                if new: break
                time.sleep(.01)
            del self.env["STANDIN_TROUBLE"]
            listed = subprocess.run(["ps","-axo","pid=,ppid=,args="],stdout=subprocess.PIPE,text=True).stdout.splitlines()
            runner = [int(x.split()[0]) for x in listed if x.split()[1]==str(p.pid) and "--plan" in x]
            os.kill(runner[0],signal.SIGKILL); out,_ = p.communicate(timeout=60)
            self.assertIn("run.py was ended by signal 9",out); self.assertEqual(p.returncode,1)
            self.assertEqual({"done"},self.week()); self.assertEqual(4,len(self.seats))
            self.assertEqual("abandoned",plan.state(new[0].parent)["closed"])
        orders = len(self.orders)
        self.release("v4","--missing",self.platform); self.week()                   # named, its files not there yet
        self.assertEqual(orders,len(self.orders)); self.assertIn("v4 has no files for "+self.platform,self.said)
        self.release("v5-rc1","--prerelease"); self.week(); self.assertEqual(orders,len(self.orders))
        # Give the nearest launches a measured duration that will not fit in a minute.
        for folder in self.seats:
            path = folder / "events.jsonl"
            events = [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]
            delay = datetime.timedelta()
            for e in events:
                if e["what"]=="ended": delay += datetime.timedelta(seconds=15)
                e["at"] = (datetime.datetime.fromisoformat(e["at"].replace("Z","+00:00"))+delay).isoformat()
            path.write_text("".join(json.dumps(e)+"\n" for e in events),encoding="utf8")
        self.release("v4"); self.assertEqual({"owed"},self.week("--until",(datetime.datetime.now()+
            datetime.timedelta(minutes=1)).strftime("%H:%M"),code=1))
        self.assertIn("too late today",str(self.answer["waiting"])); self.assertFalse(self.answer["errors"])
        (self.mine/"files.jsonl").write_text(self.line.replace("m4","other"))         # no line names its file any more
        self.week(code=1); self.assertIn("no line of the lists names it now",str(self.answer["waiting"]))
        (self.mine/"files.jsonl").write_text(self.line)
        self.assertEqual({"done"},self.week()); self.assertEqual("v4",self.last["new"])

    def later(self, hours):     # what was measured so far was measured that much earlier
        import re
        form = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")
        def earlier(m): return (datetime.datetime.fromisoformat(m[0].replace("Z","+00:00"))-datetime.timedelta(hours=hours)).isoformat()
        for f in (self.tree/"mine/results").rglob("*.json*"): f.write_text(form.sub(earlier,f.read_text(encoding="utf8")),encoding="utf8")

    def test_two_nights(self):
        """Confirm a slowdown in first replies on two nights. Schedule the second measurement automatically and stop after confirmation."""
        def wishes(): return [(e["nights"],e["olds"].keys()) for e in read(self.tree/"mine/page/watch.json")["again"]]
        self.release("v1"); self.week(); self.later(30)
        self.release("v2","--faster","-30")
        self.python("next/run.py","--runtime","standin","--task","short-chat","--release","v2"); self.later(30)     # by hand, alone
        self.week()
        self.assertEqual(("v1","v2",2),(self.last["old"],self.last["new"],len(self.orders)))
        self.assertEqual([1],[n for n,_ in wishes()],self.said)                    # The first weekly run pairing v1 and v2 counts as night one.
        self.week(); self.assertEqual(2,len(self.orders)); self.assertIn("once more after",self.said)
        self.later(30); self.week()                                                 # Rebuild the page after moving saved timestamps back 30 hours.
        self.assertEqual(2,len(self.orders)); self.week(code=(0,10)); self.assertEqual((3,True),(len(self.orders),"again" in self.last),self.said)
        self.assertEqual([],wishes()); self.week(); self.assertEqual(3,len(self.orders)); self.later(30); self.week()
        self.week(); self.assertEqual(3,len(self.orders),self.said)
        changes = read(self.tree/"mine/page/watch.json")["changes"]
        self.assertEqual({"slower"},{c["way"] for c in changes})

    def test_own_program(self):
        own = self.home/"own.py"; text = (HERE/"standin/engine.py").read_text(encoding="utf8"); own.write_text(text,encoding="utf8")
        entry = {k:v for k,v in self.engine.items() if k not in ("releases","version")}
        self.put(dict(entry,id="own",programs={self.platform:dict(program=str(own))}))
        self.assertEqual({"done"},self.week(runtime="own")); first = self.last["new"]
        self.assertTrue(first.startswith("sha256:")); self.week(runtime="own"); self.assertEqual(1,len(self.orders))
        own.write_text(text.replace("FASTER = 0","FASTER = 20.0"),encoding="utf8")
        self.assertEqual({"done"},self.week(runtime="own"))
        self.assertEqual((2,None),(len(self.orders),self.last["old"])); self.assertNotEqual(first,self.last["new"])
        own.unlink(); self.week(runtime="own",code=1); self.assertIn("own.py is not here",self.said)


class TwoWorkers(unittest.TestSuite):
    """Two real ticks at most. Let unittest report individual failures and errors as usual."""
    def run(self, result, debug=False):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda test: test(result), self))
        return result

def load_tests(loader, suite, pattern):
    focused = TwoWorkers(test for cls in (Cases,Findings,More,Read,Story) for test in loader.loadTestsFromTestCase(cls))
    return unittest.TestSuite([focused,loader.loadTestsFromTestCase(Histories)])

def breaks():
    """Mutation run only. Write independent candidate sources, never touch the subject of a test."""
    mutations = [
        ("Cases.test_pipes", 'with suppress(OSError): os.kill(pid,9)', 'pass'),
        ("Read.test_a_wish_for_the_first_reply_and_one_for_the_later_are_one_order", 'if q.get("replies",1)>1 else', "if False else"),
        ("Read.test_what_was_left_out_waits_until_all_of_it_is_there", "or left and lost: return", ": return"),
        ("Read.test_an_older_release_takes_no_place_of_a_newer_one_that_waits", 'if wait.get("rank") and rank and', "if False and"),
        ("Read.test_a_build_of_this_computer_is_no_release", 'if "--release" in cmd and own', 'if False'),
        ("Read.test_a_group_goes_whole_and_comes_back_whole", 'if r["group"] in gone and', 'if r["asked"]["file"] in lost and'),
        ("Read.test_what_was_left_out_is_ordered_once", '("only",left),', ""),
        ("Read.test_a_wish_takes_no_place_of_an_order_that_waits", 'and status(group[-1])=="open"):', "and False):"),
        ("Read.test_a_saved_order_tells_no_result", 'if k in ("form","id","made","why","cause","wanted")', ""),
        ("Read.test_the_content_of_the_plan_is_fetched", ',mark=ask["file_mark"]', ""),
        ("Read.test_a_listed_order_goes_before_the_name", 'if line(r) else r.order', "if False else r.order"),
        ("Read.test_a_stop_while_a_file_comes", "if HALT: raise KeyboardInterrupt\n                lost", "lost"),
        ("More.test_median", "statistics.median(", "min("),
        ("More.test_horizon", "28*86400", "3000*86400"),
        ("Cases.test_first", 'ans["moved"] = bool(w["new"])', 'ans["moved"] = not w["new"]'),
        ("Cases.test_a_page_with_omissions",  'if (a.page/"watch.json").exists():', 'if False:' ),
        ("Cases.test_withdrawn", "rank>prev", "rank<prev"),
        ("Cases.test_what_one_more_set_could_decide", "(old,new,[*cell,facts]) not in held", "True"),
        ("Cases.test_what_one_more_set_could_decide", 'or row["machine"]!=last["wanted"]["machine"]', "or False"),
        ("Cases.test_which_pair_comes_first", "sorted(pairs.items(),reverse=True)", "sorted(pairs.items())"),
        ("Cases.test_which_pair_comes_first", '"again" not in o["cause"] and ', "True and "),
        ("Cases.test_incomplete_plan", "else pair==tags", "else pair<=tags"),
        ("Cases.test_kill_five", 'how="abandoned"', 'how="done"'),
        ("Cases.test_changed_row", "len(fs)>=6", "len(fs)>=7"),
        ("Cases.test_unavailable", 'blocked[r["id"]] = str(exc)', "pass"),
        ("Cases.test_too_late", "left<=base", "left<=base-1000"),
        ("More.test_what_a_launch_took", "if dt>=0", "if False"),
        ("Cases.test_a_plan_without_a_limit", 'w.get("limit") or 300', 'w.get("limit") or 200'),
        ("More.test_partial", "if k in lists[\"files\"]]", "if False]"),
        ("Cases.test_early_releases_and_releases_without_files", "if early or not r.early", "if True"),
        ("More.test_machine", 'if not dry: machine(hold,a.on)\n        for p in store', 'pass\n        for p in store'),
        ("More.test_refresh", "28*86400", "35*86400"),
        ("Findings.test_direct", "if not dry:\n        try:", "if ans['measured']:\n        try:"),
        ("Cases.test_double", 'except Busy as exc: say.append(str(exc))',
                              'except Busy as exc: say.append(str(exc)); keep = True'),
        ("More.test_deadline", "else signal.SIGTERM", "else signal.SIGKILL") if os.name!="nt" else
        ("Cases.test_what_moved_comes_from_this_page",'if (a.page/"watch.json").exists():','if False:'),
    ]
    original = (HERE/"week.py").read_text(encoding="utf8")
    def one(mutation):
        name,before,after = mutation
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            shutil.copytree(HERE/"plan",dest/"plan")
            for f in (__file__,HERE/"engines.py",HERE/"places.py",HERE.parent/"scripts/in_parts.py"): shutil.copy(f,dest)
            if original.count(before)!=1: raise AssertionError(before)
            edited = original.replace(before,after)
            compile(edited,"week.py","exec")
            (dest/"week.py").write_text(edited,encoding="utf8")
            proc = subprocess.run([sys.executable,"-B","test_week.py",name],cwd=dest,
                                  text=True,capture_output=True,timeout=60)
            if proc.returncode!=1 or "AssertionError" not in proc.stderr or "ERROR:" in proc.stderr or \
                    "FAILED (failures=" not in proc.stderr:
                raise AssertionError((name,proc.stderr))
            print("red",name,before.splitlines()[0],"->",(after or "nothing").splitlines()[0])
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool: list(pool.map(one,mutations))

if __name__ == "__main__":
    if sys.platform=="linux":
        import ctypes
        ctypes.CDLL(None).prctl(36,1,0,0,0)  # reap orphaned stand-in engines
    if sys.argv[1:]==["--breaks"]: breaks()
    else:
        sys.path.insert(0, str(HERE.parent / "scripts"))
        import in_parts
        sys.exit(in_parts.main())
