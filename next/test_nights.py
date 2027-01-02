"""Short nights with the local publishers, clocks and engines of test_source."""
import errno
import hashlib, io, json, os, shutil, sys, unittest
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout, suppress
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import add, fetch, find_files, nights, read_lists, releases, run, standard, test_source, week
from tools import second_evening
from test_releases import executorch, response
from test_source import MAC, CHAT, SWIFT
from next.tests.clock_inputs import setUpModule

REQUEST = releases.request
LONG = "long-context-1024-gen256"
MODEL = "qwen3-0.6b"
GPU = "executorch-mlx"
GEMMA = "gemma-4-e2b-it"

def rule(machine="kind:Mac", **when):
    return dict(id="test", machine=machine, days=7, trial=True,
                when=dict(dict(model=MODEL, processor="gpu", task=CHAT, bits=["4"]), **when))


def inventory(root):
    return sorted((p.relative_to(root), s.st_size, s.st_ino)
                  for p in root.rglob("*") if p.is_symlink() or not p.is_dir() for s in [p.lstat()])


class Space(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.model = self.root / "model"
        self.model.write_bytes(b"weights")
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.args = SimpleNamespace(dry_run=False)
        q = dict(runtime="one",file="model",file_mark=None,processor="cpu",task=CHAT,release="1",settings={})
        lines = dict(tasks={CHAT:{}},files={"model":{"from":str(self.model)}},
                     runtimes={"one":dict(run=["{programs}/litert_lm_replies.py"]), "two":dict(run=["plain"])})
        self.doc = dict(keep_litert=True,platform=MAC,lines=lines,
                        rows=[dict(asked=r) for r in (q,q,dict(q,release="2"),dict(q,runtime="two"))])
        self.disk = SimpleNamespace(free=5_000_000_014)
        self.downloads = {}
        for change in (patch.dict(os.environ,BENCH_CACHE=str(self.cache),BENCH_KEEP_FREE="41",BENCH_KEEP_FILES=""),
                       patch.object(week,"build_time"), patch.object(releases,"needed",return_value=self.downloads),
                       patch.object(shutil,"disk_usage",return_value=self.disk)):
            change.start()
            self.addCleanup(change.stop)

    def test_room_for_files_without_rows(self):
        self.doc["rows"] = []
        self.doc["lines"]["files"] = {k:{"from":"https://example.org/"+k,"bytes":7} for k in ("old","new")}
        self.disk.free = 41_000_000_013
        with self.assertRaises(fetch.NoRoom): nights.room(self.doc,self.args)
        self.disk.free += 1
        nights.room(self.doc,self.args)

    def test_sitting_folders(self):
        before = inventory(self.root)
        nights.room(self.doc,self.args)
        self.disk.free -= 1
        with self.assertRaises(ValueError): nights.room(self.doc,self.args)
        self.doc["keep_litert"] = False
        nights.room(self.doc,self.args)
        self.doc["keep_litert"] = True
        self.downloads[self.cache/"program"] = None, 10
        with patch.dict(os.environ,BENCH_KEEP_FREE="1"):
            self.disk.free = 1_000_000_023
            with self.assertRaises(ValueError): nights.room(self.doc,self.args)
            self.disk.free += 1
            nights.room(self.doc,self.args)
        self.disk.free = 41_000_000_009
        with self.assertRaises(ValueError): nights.room(self.doc,self.args)
        self.disk.free += 1
        nights.room(self.doc,self.args)
        self.assertEqual(before,inventory(self.root))

    def test_a_changed_copy_goes_aside_first(self):
        """It is fetched again, so its bytes count. A preview, a room without the night's cleaning and BENCH_KEEP_FILES leave it where it is."""
        calls = []
        needed = fetch.needed
        with patch.object(fetch,"renew",side_effect=lambda f,named: calls.append(("aside",*named)) or ["It comes again."]), \
                patch.object(fetch,"needed",side_effect=lambda *a: calls.append("count") or needed(*a)):
            self.args.summary,self.args.named = [],["mine"]
            nights.room(self.doc,self.args)
            with patch.dict(os.environ,BENCH_KEEP_FILES="1"): nights.room(self.doc,self.args,lambda missing: None)
            with patch.object(self.args,"dry_run",True): nights.room(self.doc,self.args,lambda missing: None)
            self.assertNotIn(("aside","mine"),calls)
            calls.clear()
            nights.room(self.doc,self.args,lambda missing: None)
        self.assertEqual((("aside","mine"),["It comes again."]),(calls[0],list(dict.fromkeys(self.args.summary))))

    def test_an_order_of_a_line_without_a_digest(self):
        """It knows the content of its file since the night that made it. The copy lies under the name alone, and there it goes aside."""
        line = {"from":"https://example.org/a.bin","bytes":7}
        path = fetch._slot(line["from"],"main") / "a.bin"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"weights")
        fetch._remember(path,fetch._stamp(path))
        self.doc["lines"]["files"] = {"model":line}
        for r in self.doc["rows"]: r["asked"]["file_mark"] = fetch.mark_of(path)
        path.write_bytes(b"cut")
        self.disk.free = 10**11
        self.args.summary,self.args.named = [],[]
        nights.room(self.doc,self.args,lambda missing: None)
        self.assertEqual((1,b"cut"),(len(self.args.summary),path.with_name("a.bin.changed").read_bytes()))

    def test_an_order_of_a_line_with_a_digest(self):
        """Its copy lies under its digest, and there it goes aside."""
        line = {"from":"https://example.org/a.bin","mark":"sha256:"+"0"*64,"bytes":7}
        path = fetch._slot(line["from"],"main",line["mark"]) / "a.bin"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"weights")
        fetch._remember(path,fetch._stamp(path))
        self.doc["lines"]["files"] = {"model":dict(line,mark="name:a.bin")}
        for r in self.doc["rows"]: r["asked"]["file_mark"] = line["mark"]
        path.write_bytes(b"cut")
        self.disk.free = 10**11
        self.args.summary,self.args.named = [],[]
        nights.room(self.doc,self.args,lambda missing: None)
        self.assertEqual((1,b"cut"),(len(self.args.summary),path.with_name("a.bin.changed").read_bytes()))

    def test_a_night_hands_over_what_people_name(self):
        """A model of somebody's own list that lies in the cache is no download to put aside."""
        a = SimpleNamespace(on=None,dry_run=True,start=week.now(),end=week.now()+timedelta(hours=1))
        book = dict(files={"mine":{"from":str(self.root/"a.bin")}},runtimes={},tasks={})
        nights.schedule(a,book,MAC,{},[],0,{},None,None,dict(waiting=[],given_up=[]))
        self.assertEqual([str(self.root/"a.bin")],[str(p) for p in a.named])

    def test_other_disk(self):
        before = inventory(self.root)
        self.downloads[self.cache/"program"] = None, 10
        other = self.root / "other"
        def disk(p):
            return self.disk if p == other else SimpleNamespace(free=41_000_000_010)
        with patch("tempfile.gettempdir",return_value=str(other)), patch("shutil.disk_usage",side_effect=disk), \
                patch.object(Path,"stat",autospec=True,side_effect=lambda p,*a,**kw:
                             SimpleNamespace(st_dev=-1) if p==other else os.stat(p,*a,**kw)):
            nights.room(self.doc,self.args)
            self.disk.free -= 1
            with self.assertRaises(ValueError): nights.room(self.doc,self.args)
        self.assertEqual(before,inventory(self.root))


class Added(unittest.TestCase):
    """Made-up rows: which of them come first when a model has just been added to the lists."""
    FAMILIES = {CHAT:"short",LONG:"long","counts":"native"}

    def order(self, rows, added=(), done=(), latest=(), seen=()):
        """rows: (model, task, bits) as the list has them. added: the models whose line add.py wrote. done: those that a finished order of this computer measured."""
        table = {}
        for job in rows:
            model,task,bits = job
            q = dict(model=model,task=task,conditions=dict(bits=bits),runtime="mlx",release="1",processor="gpu",file=model)
            row = table[job] = nights.Row(7,added=model in added)
            row.cells["mlx",None,model] = dict(lines=dict(tasks={k:dict(family=f) for k,f in self.FAMILIES.items()})),dict(asked=q)
        orders = [dict(id=m,made="2026-12-01T00:00:00Z",cause=dict(old=None,new="1",runtime="mlx"),wanted=dict(rows=[dict(asked=dict(model=m))])) for m in done]
        jobs,_,_ = nights.due(table,orders,lambda o:"done",{},{k:date(2026,12,2) for k in latest},date(2026,12,2),{},[],[],seen={(k,"mlx") for k in seen})
        return [k for _,k,_,_ in jobs]

    def test_every_row_of_it_and_the_short_question_first(self):
        old = [("a",CHAT,"4"),("a",LONG,"4"),("b",CHAT,"4")]
        new = [("n",LONG,"8"),("n",LONG,"4"),("n","counts","4"),("n",CHAT,"8"),("n",CHAT,"4")]
        first = [("n",CHAT,"4"),("n",CHAT,"8"),("n","counts","4"),("n",LONG,"4"),("n",LONG,"8")]
        self.assertEqual(first+old,self.order(old+new,"n",done=("a","b")))
        self.assertEqual(old+new,self.order(old+new,"n"))       # on the very first night the order of the lists stands

    def test_two_models_on_one_night(self):
        """The two that were added last take turns. The one before them follows, so two whose files cannot be had hold up no third."""
        rows = [("a",CHAT,"4"),("a",LONG,"4")]+[(m,task,"4") for m in "lmn" for task in (LONG,CHAT)]
        got = self.order(rows,"lmn",done=("a",))
        self.assertEqual([("n",CHAT,"4"),("m",CHAT,"4"),("n",LONG,"4"),("m",LONG,"4"),("l",CHAT,"4"),("l",LONG,"4"),("a",CHAT,"4"),("a",LONG,"4")],got)

    def test_one_that_was_measured_here_waits_like_the_others(self):
        rows = [("a",CHAT,"4"),("n",LONG,"4"),("n",CHAT,"4")]
        self.assertEqual(rows,self.order(rows,"n",done=("a","n")))
        self.assertEqual(rows,self.order(rows,"n",seen=[("n",CHAT,"4")]))
        self.assertEqual([("a",CHAT,"4"),("n",LONG,"4")],self.order(rows,"n",latest=[("n",CHAT,"4")]))

    def test_an_old_line_is_none(self):
        """A model of a longer list that this computer never came to."""
        rows = [("a",CHAT,"4"),("n",LONG,"4"),("n",CHAT,"4")]
        self.assertEqual(rows,self.order(rows))


class LeftAlone(unittest.TestCase):
    """A made-up page and list, so that no new record and no new line of the real ones turns this red."""
    def said(self, when, shown=("one","two"), row=None, **rule):
        cell = lambda i: dict(all=[i],show=dict(day=dict(decode_tps=i)))
        view = dict(numbers={str(i):dict(conditions=dict(bits="4",reply="later")) for i in (1,2,3)},
                    rows=[dict(dict(machine="M",model="small",processor="gpu",task=CHAT,condition="4bit",
                                    cells={n:cell(i) for i,n in enumerate(("one","two","three"),1)}),**(row or {}))])
        for n,c in view["rows"][0]["cells"].items():
            if n not in shown: c["show"] = dict(fastest=c["show"]["day"])
        book = dict(runtimes={"two-cuda":dict(runtime="two")})
        rules = [dict(when=dict(dict(model=["small","large"],processor=["cpu","gpu"],task=CHAT,bits="4"),**w),**rule) for w in when]
        return nights.left_alone(book,rules,"M",view)

    def test_named(self):
        said, = self.said([dict(runtime="one")])
        self.assertEqual(said,f"small gpu {CHAT} 4 bit: the page shows two on the same day as the rest, and the nightly list leaves it out")

    def test_nothing_to_say(self):
        for what,when,more in (("both",[dict(runtime=["one","two"])],{}),("in two lines",[dict(runtime="one"),dict(runtime="two-cuda")],{}),
                               ("a line for every program",[dict()],{}),("no line for this row",[dict(runtime="one",model="large")],{}),
                               ("shown on an older day alone",[dict(runtime="one")],dict(shown=("one",))),
                               ("another machine",[dict(runtime="one")],dict(row=dict(machine="N")))):
            with self.subTest(what): self.assertEqual([],self.said(when,**more))

    def test_each_row_once(self):
        """A row and the one with its first replies are the same hole."""
        cell = lambda i: dict(all=[i],show=dict(day=dict(decode_tps=i)))
        row = dict(machine="M",model="small",processor="gpu",task=CHAT,cells=dict(one=cell(1),two=cell(2)))
        view = dict(rows=[dict(row,condition="4bit"),dict(row,condition="4bit+first")],numbers={k:dict(conditions=dict(bits="4")) for k in "12"})
        self.assertEqual(1,len(nights.left_alone(dict(runtimes={}),[dict(when=dict(runtime="one"))],"M",view)))
        self.assertEqual([],nights.left_alone(dict(runtimes={}),[],"M",None))


class OldDownloads(unittest.TestCase):
    def exercise(self,case,short=6,remove=()):
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory())).resolve()
            cache = root/"cache"
            stack.enter_context(patch.dict(os.environ,BENCH_CACHE=str(cache),BENCH_KEEP_FREE="5",
                                          BENCH_KEEP_FILES="1" if case=="keep" else ""))
            stack.enter_context(patch.object(run.places,"LOCKS",root/"locks"))
            with fetch.hold_all(): pass
            program = cache/"releases"/"program"
            program.parent.mkdir(parents=True)
            program.write_bytes(b"program")
            files, slots = {}, {}
            for i,key in enumerate(("current","old","next","last")):
                src = "hf:example/model/"+key
                if key=="old" and case=="root": src = "hf:example/model/"
                if key=="old" and case in ("folder","missing member","unfinished folder"): src += "/"
                files[key] = {"from":src,"bytes":6}
                slot = slots[key] = fetch._slot(src,"main")
                with fetch._lock(slot):
                    path = slot/("model" if src=="hf:example/model/" else key)
                    if src.endswith("/"): path = path/"weights"
                    path.parent.mkdir(parents=True)
                    path.write_bytes(b"" if case=="empty" and key=="old" else b"weight")
                    fetch._remember(path,fetch._stamp(path))
                    if src.endswith("/") and case!="unfinished folder": fetch._remember(path.parent)
            old = slots["old"]/"old"
            if case=="stranger": (old.parent/"other").write_bytes(b"letter")
            if case=="changed": old.write_bytes(b"changed")
            if case=="put aside": (old.parent/"old.changed").write_bytes(b"somebody's")
            if case=="replaced":
                copy = root/"new"
                copy.write_bytes(old.read_bytes())
                os.replace(copy,old)
            if case=="link": (old.parent/"link").symlink_to(program)
            if case=="hard link": os.link(old,root/"also")
            if case=="half":
                part = old.with_suffix(".part")
                part.write_bytes(b"some")
                fetch._remember(part,fetch._stamp(part))
            if case=="locked": stack.enter_context(fetch._lock(old.parent))
            if case=="named": files["mine"] = {"from":str(old.parent)}
            if case=="companion": files["current"]["with"] = {"draft":files["old"]["from"]}
            if case=="busy": stack.enter_context(fetch.hold_all())
            for i,p in enumerate(slots.values()): os.utime(p,(10+i,10+i))
            before = inventory(root)
            def disk(path):
                if case=="other order" and not starts: return SimpleNamespace(free=10**12)
                return SimpleNamespace(free=5*10**9+6*sum((not p.exists() or [x.suffix for x in p.iterdir()]==[".changed"]) and not (k=="old" and case=="empty") for k,p in slots.items()))
            def answer(url,**kw):
                if "/tree/" in url:
                    self.assertFalse(kw.get("head"))
                    member = "weights" if case=="root" else "old/weights"
                    return json.dumps([] if case=="missing member" else [dict(type="file",path=member,size=6)])
                self.assertTrue(kw["head"])
                if url.endswith("/old"):
                    if case=="404": raise ValueError("HTTP 404")
                    if case=="timeout": raise TimeoutError()
                    if case=="empty": return 0
                return 6
            asks = stack.enter_context(patch.object(fetch,"look",side_effect=answer))
            stack.enter_context(patch.object(shutil,"disk_usage",side_effect=disk))
            book = dict(files=files,runtimes={"one":dict(programs={MAC:{}})},tasks={CHAT:{}})
            def row(key):
                lines = dict(book,files={key:files[key]},machine={},facts={})
                doc = dict(platform=MAC,lines=lines,days={"one":{"1":None}})
                q = dict(runtime="one",file=key,model=key,task=CHAT,processor="cpu",settings={},conditions={},release="1")
                return nights.Row(7,{("one",None,key):(doc,dict(asked=q,launches=[{}]))},tags={"one":{"1":None}})
            rows = {"first":row("current")}
            jobs = [("new","first",None,None)]
            if case=="later":
                rows["later"] = row("old")
                jobs.append(("new","later",None,None))
            if case=="open":
                prior = dict(id="order",cause=dict(old=None),wanted=row("old").plan())
                jobs.append(("open","other",None,prior))
            opened = None
            if case=="other order":
                # An order that is open, but has no turn tonight, needs a file when the second row of the night lacks room.
                opened = lambda: [row("old").plan()]
                rows = {"before":row("last"),**rows}
                jobs.insert(0,("new","before",None,None))
            for module,name,value in ((fetch,"needed",{}),(releases,"needed",{program:(None,short)}),
                                      (week,"cost",1),(week,"build_time",None),(week,"place",[]),(week,"order",{}),
                                      (nights,"build_here",None),(nights,"prepare",row("current").plan()),(run,"find_again",{})):
                stack.enter_context(patch.object(module,name,return_value=value))
            now = week.now()
            a = SimpleNamespace(on=None,dry_run=case=="dry",start=now,end=now+timedelta(hours=1))
            ans, starts = dict(waiting=[],given_up=[]), []
            def start(*args):
                starts.append(args)
                return True
            nights.schedule(a,book,MAC,rows,jobs,0,{},None,start,ans,opened=opened)
            gone = [slots[k].relative_to(root) for k in remove]
            self.assertEqual([x for x in before if x[0].suffix==".changed" or not any(p in x[0].parents for p in gone)],inventory(root))
            self.assertEqual(len(starts),len(jobs) if remove or not short else 0,ans)
            if remove:
                line, = [s for s in a.summary if slots[remove[0]].name in s]
                for k in remove: self.assertIn(slots[k].name,line)
                self.assertIn(fetch.units(6*len(remove)),line)
            urls = [call.args[0] for call in asks.call_args_list]
            self.assertEqual(len(set(urls)),len(urls))
            if case in ("404","timeout","missing member","folder"): self.assertEqual(len(urls),1+int(case!="folder"))
            if case=="too small": self.assertTrue(urls)
            if case in ("enough","keep","dry","busy"): self.assertFalse(urls)

    def test_oldest_first(self):
        self.exercise("enough",0)
        self.exercise("two",7,("old","next"))
        self.exercise("folder",6,("old",))
        self.exercise("root",6,("old",))
        self.exercise("put aside",6,("old",))

    def test_nothing_if_too_small(self):
        self.exercise("too small",19)

    def test_leave_whole_slots(self):
        for case in ("stranger","changed","replaced","link","hard link","half","unfinished folder","later",
                     "open","other order","locked","named","companion","404","timeout","missing member","empty"):
            with self.subTest(case): self.exercise(case,remove=("next",))

    def test_when_to_clean(self):
        for case in ("keep","dry","busy","night"):
            with self.subTest(case): self.exercise(case,remove=("old",) if case=="night" else ())


class Night(unittest.TestCase):
    def setUp(self):
        lab = self.lab = test_source.Weeks()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        self.book, self.root = lab.book, lab.root / "results"
        # A test that wants the short start before each launch asks for it.
        self.book["platforms"] = {k:r for k,r in self.book["platforms"].items() if r["setting"]!="start_before"}
        self.book._folders = (*self.book._folders,lab.root)
        self.book["nights"] = {"test":rule()}
        self.tags = lambda plan: [(r["asked"]["runtime"],r["asked"]["release"]) for r in plan["rows"]]
        self.tick = 0
        def stamp():
            self.tick += 1
            return (lab.clock()+timedelta(seconds=self.tick)).isoformat()
        lab.stack.enter_context(patch.object(run, "now", stamp))

    def night(self, day, *args, error=False, at="12:00", stop=False, night=None):
        self.lab.now = f"2026-12-{day:02}T{at}:00Z"
        night = dict(new=[],finished=set(),end=self.lab.clock()+timedelta(minutes=66),check=lambda:False) if stop else night
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            code = week.main(["--results",str(self.root),"--page",str(self.lab.root/"page"),*args],night)
        self.code, self.said = code, out.getvalue()
        self.answer = json.loads(self.said.splitlines()[-1])
        if error is not None: self.assertIn(code,(1,2) if error else (0,10),self.said)
        return [week.read(self.root / sid / "plan.json") for sid in self.answer["measured"]]

    def tried(self, plans):
        """A launch that died is measured once more the same day: the same order with the same rows. What the next night makes of it hangs on the last try."""
        self.assertIn(len(plans),(1,2),self.said)
        self.assertEqual([[r["asked"] for r in plans[-1]["rows"]]]*len(plans),[[r["asked"] for r in p["rows"]] for p in plans])
        self.assertEqual(1,len({p["week"] for p in plans}))
        return plans[-1]

    def standards(self, *lines):
        (self.lab.root/"standards.jsonl").write_text("".join(json.dumps(line)+"\n" for line in lines))
        self.reload()

    def reload(self):
        book = self.lab.read(self.lab.root)
        self.book["standards"] = book["standards"]
        self.book.bad_standards = book.bad_standards
        self.book._locations.update(book._locations)

    def publish(self):
        tags = []
        def request(url, **kw):
            page = self.lab.request(url, **kw)
            if url.endswith("/mlx/json"):
                for tag in tags: page["releases"][tag] = page["releases"]["0.32.5"]
            return page
        self.lab.stack.enter_context(patch.object(releases,"request",request))
        return tags

    def mac_packages(self, other="mlx"):
        lab = self.lab
        shipped = lab.read(test_source.HERE / "lists")
        self.book["runtimes"] = {k:shipped["runtimes"][k] for k in (other,GPU)}
        self.book["nights"] = shipped["nights"]
        self.book["files"] = {k:f for k,f in shipped["files"].items() if f["kind"]=="pte"}
        tokenizer = lab.root / "tokenizer.json"
        tokenizer.write_bytes(b"{}")
        for f in self.book["files"].values():
            path = lab.root / Path(f["from"]).name
            path.write_bytes(path.name.encode())
            f.update(mark=fetch.mark_of(path), bytes=path.stat().st_size)
        if other=="mlx":
            self.book["files"][lab.file["id"]] = lab.file
            self.book["nights"] = {"test":rule(task=[CHAT,LONG])}
        def model(f, **kw):
            if f["kind"]=="mlx": return dict(file=lab.model)
            return dict(file=lab.root / Path(f["from"]).name, tokenizer=tokenizer)
        files = {}
        rows = []
        def request(url, *args, **kw):
            if "pypi.org" in url: return lab.request(url, **kw)
            return test_source.REQUEST(url, *args, **kw)
        api = "https://api.github.com/repos/john-rocky/edge-llm-bench/releases?per_page=100"
        def github(req, timeout):
            return response(rows if req.full_url==api else files[req.full_url])
        stats = (test_source.HERE / "testdata/executorch-stats.txt").read_bytes().split(b"\n",1)[1]
        def launch(command, env, folder, limit):
            program = Path(command[0])
            if program.name=="python": return lab.launch(command, env, folder, limit)
            backend = program.read_bytes().decode()
            if "gemma-4-" in Path(command[2]).name:
                self.assertEqual(["--tokenizer_path",str(tokenizer),"--prompt"], command[3:6])
                prompts = [test_source.HERE.parent / self.book["tasks"][task]["prompt"] for task in (CHAT, LONG)]
                self.assertIn(command[6].encode(), [p.read_bytes() for p in prompts])
                report = (test_source.HERE / "testdata/executorch-report.txt").read_bytes()
                reply = b"A phone can use AI offline to translate words and recognise faces.\n"
                if program.name == "gemma4_e2e_runner":
                    self.assertNotIn("--passes", command)
                    out, err = reply, report
                else:
                    self.assertEqual("et_gemma4_passes", program.name)
                    self.assertEqual(["--passes","2"], command[-2:])
                    def passes(body):
                        return b"".join(f"ET_PASS pass={n} passes=2 rest_s=0 process_started_at=1.000\n".encode() + body +
                                        f"ET_PASS_END pass={n} started_at=2.000 first_token_at=6.240 ended_at=44.790 "
                                        "prompt_tokens=1106 generated_tokens=256 prefill_ms=4240.000 generation_ms=38550.000\n".encode()
                                        for n in (1,2)) + b"ET_PASSES_END passes=2\n"
                    out, err = passes(reply), passes(report)
                return run.places.Done(0, out, err, 1, [(len(out),2)], 100, False, None)
            self.assertEqual("et_llama_passes" if "--passes" in command else "llama_main", program.name)
            self.assertIn("-"+backend+"-", Path(command[2]).name)
            self.assertEqual(str(tokenizer), command[4])
            out = Path(command[6]).read_bytes() + stats
            err = b""
            if backend=="mlx":
                self.assertEqual(b"metal", program.with_name("mlx.metallib").read_bytes())
                err = b"Metadata: get_max_context_len = 2048\n"
            if "--passes" in command:
                count = int(command[command.index("--passes")+1])
                out = out.split(b"\nI 00:")[0] + b"\n"
                out = b"".join(f"ET_PASS pass={n} passes={count} rest_s=0 process_started_at=1.000\n".encode() + out +
                               f"ET_PASS_END pass={n} started_at=1798489817.490 first_token_at=1798489817.536 ended_at=1798489819.702\n".encode()
                               for n in range(1,count+1)) + f"ET_PASSES_END passes={count}\n".encode()
            return run.places.Done(0, out, err, 1, [(len(out),2)], 30, False, None)
        def call(file,*args,**kw):
            if file.name!="releases.py": return lab.call(file,*args,**kw)
            self.assertTrue(lab.placed)
            self.assertTrue(list(self.root.glob("*/0001.json")))
            self.assertTrue(0 < kw["timeout"] <= 120)
            self.assertFalse(self.night(lab.clock().day))    # a second start while the first still holds the orders
            self.assertIn("since",self.said)
            if self.slow: raise week.TimeLimit("releases.py stopped at the time limit")
            with patch.object(sys,"argv",[str(file),*args]), redirect_stderr(io.StringIO()) as err:
                if releases.main(): raise ValueError(err.getvalue().strip())
        self.slow = False
        lab.stack.enter_context(patch.object(week,"call",call))
        lab.stack.enter_context(patch.object(releases,"request",request))
        lab.stack.enter_context(patch.object(releases,"urlopen",side_effect=github))
        lab.stack.enter_context(patch.object(fetch,"fetch",model))
        lab.stack.enter_context(patch.object(run.Here,"start",side_effect=launch))
        return files, rows

    def test_a_notice_stops_no_night(self):
        with patch.object(nights,"left_alone",side_effect=TypeError("no column")): self.assertEqual(1,len(self.night(1)))
        self.assertEqual(["The nightly list was not held against the page: TypeError('no column')"],self.answer["notes"])

    def test_completed_nights_survive_an_empty_cache(self):
        files, rows = self.mac_packages()
        self.book["runtimes"]["executorch"] = week.read(test_source.HERE/"lists/runtimes/executorch.json")
        self.assertEqual([[("mlx","0.32.5")]]*2,[self.tags(w) for w in self.night(1)])
        rows.append(executorch(files,"mlx"))
        self.assertEqual([[("mlx","0.32.5")]]*2,[self.tags(w) for w in self.night(6)])
        first = self.night(7)
        self.assertEqual([[(GPU,"v1.7.0")]]*2,[self.tags(w) for w in first])
        rows.append(executorch(files,"mlx",tag="v1.8.0"))
        shared = self.night(12)
        self.assertEqual([2,2],[len(w["rows"]) for w in shared])
        hold = self.lab.root/"standards.hold"
        hold.touch()
        trial = self.night(13)+self.night(14)
        self.assertEqual([[(GPU,"v1.7.0"),(GPU,"v1.8.0")]]*4,[self.tags(w) for w in trial])
        hold.unlink()
        self.assertFalse(self.night(15))
        self.assertIn(GPU+" v1.8.0 waits for",self.said)
        shutil.rmtree(releases.cache())
        night = dict(new=[],finished=set(),end=self.lab.clock()+timedelta(days=1,hours=4))
        releases.urlopen.reset_mock()
        self.assertFalse(self.night(15,night=night))
        releases.urlopen.assert_not_called()
        self.assertIn(GPU+" v1.8.0 waits for",self.said)
        self.assertNotIn("is the standard",self.said)
        # Both exports are here now, but the one that was missing has its own turn.
        exports = self.book.files_for(GPU,MODEL)
        own, = [f for f in exports if not run.can_be_had(f)]
        own["from"] = str(self.lab.root/Path(own["from"]).name)
        for f in exports: f["first_on"] = [dict(machine="Mac16,9")]
        self.book["nights"]["own"] = dict(rule(runtime=GPU,file=own["id"],task=[CHAT,LONG]),id="own",trial=False)
        self.assertFalse(self.night(15,night=night))
        releases.urlopen.assert_not_called()
        self.assertEqual({w["sitting"] for w in first+shared+trial},
                         {p.name for p,o in night["ready"] if GPU in o["wanted"]["days"]})
        self.assertIn("v1.8.0 is the standard",self.said)

    def test_install_only_after_a_measurement_and_page(self):
        files, rows = self.mac_packages()
        call = week.call
        self.book["nights"]["test"] = rule()
        def no_page(file,*args,**kw):
            if file.name=="make.py": raise ValueError("the page failed")
            return call(file,*args,**kw)
        with patch.object(run,"wait_for",side_effect=KeyboardInterrupt), patch.object(week,"call",wraps=call) as calls:
            self.assertTrue(self.night(1,error=True))
            self.assertFalse(any(args[0].name=="releases.py" for args,kw in calls.call_args_list))
        with patch.object(week,"call",no_page): self.assertTrue(self.night(1,error=True))
        releases.urlopen.assert_not_called()
        rows.append(executorch(files,"mlx"))
        self.book["nights"]["test"] = rule(task=[CHAT,LONG])
        self.night(1)
        self.assertTrue(releases.installed_finals(self.book["runtimes"][GPU],MAC))

    def test_private_page_failure_skips_installation(self):
        self.mac_packages()
        self.book["machines"]["Mac16,9"]["public"] = False
        self.book["nights"]["test"] = rule()
        def damaged(file,*args,**kw):
            if file.name=="make.py": raise ValueError("the page failed")
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"call",side_effect=damaged) as calls:
            self.assertTrue(self.night(1,error=True))
        self.assertEqual(["the page failed"],self.answer["errors"])
        self.assertFalse(any(args[0].name=="releases.py" for args,kw in calls.call_args_list))

    def test_optional_choices(self):
        files, rows = self.mac_packages()
        lab, entries = self.lab, self.book["runtimes"]
        entry = entries[GPU]
        self.book["tasks"] = {CHAT:self.book["tasks"][CHAT]}
        self.book["files"] = {k:f for k,f in self.book["files"].items() if f["model"]==MODEL}
        self.book["nights"]["test"] = rule()
        self.book["machines"]["Mac16,9"]["launches"] = 1
        args = ["--model",MODEL,"--processor","gpu","--task",CHAT]
        def hand(*words):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(0,run.main([*words,"--into",str(self.root)]),err.getvalue())
            return out.getvalue()
        def week_run(*words):
            shutil.rmtree(self.root,ignore_errors=True)
            lab.commands.clear()
            docs = self.night(1,*words)
            commands = [[Path(t).name if str(t).endswith(".txt") else str(t).replace(str(releases.cache()),"CACHE") for t in cmd] for cmd in lab.commands]
            return self.code,commands,[self.tags(doc) for doc in docs]
        with patch.dict(entries):
            del entries[GPU]
            before = week_run()
        self.assertTrue(before[1])
        for state in ("nothing","early","damaged","final","older"):
            for service in ("up","down","slow"):
                with self.subTest(state=state,service=service), patch.dict(os.environ,BENCH_CACHE=str(lab.root/state/service)):
                    rows[:] = [dict(executorch(files,"mlx"),prerelease=state=="early")]
                    if state!="nothing":
                        folder = releases.fetch(entry,"v1.7.0",MAC)
                        if state=="damaged": (folder/"mlx.metallib").write_bytes(b"")
                    rows[0]["prerelease"] = False
                    if state=="older": rows.append(executorch(files,"mlx",tag="v1.8.0"))
                    have = state in ("final","older")
                    self.slow = service=="slow"
                    with patch.object(releases,"urlopen",side_effect=OSError("offline") if service=="down" else releases.urlopen) as get:
                        week_run("--dry-run")
                        for dry in ([],["--dry-run"]):
                            plan = lab.root/"saved.json"
                            plan.write_text(hand(*args,*dry,"--plan-only"))
                            self.assertEqual(have,GPU in week.read(plan)["days"])
                            hand("--plan",str(plan))
                        if have:
                            library = folder/"mlx.metallib"
                            library.write_bytes(b"")
                            hand("--plan",str(plan))
                            library.write_bytes(b"metal")
                        hand(*args)
                        for selectors in (args,[]):
                            with patch.dict(self.book):
                                del self.book["nights"]
                                tags = week_run(*selectors)[2]
                                self.assertEqual(have,any(n==GPU for pairs in tags for n,_ in pairs))
                        get.assert_not_called()
                        measured = week_run()
                        if not have: self.assertEqual(before,measured)
                        else: self.assertIn((GPU,"v1.7.0"),measured[2][0])
                        self.assertEqual(service!="up",bool(self.answer.get("notes")),self.said)
                        installed = releases.installed_finals(entry,MAC)
                        self.assertEqual(have or service=="up",bool(installed))
                        if state=="older": self.assertEqual("v1.8.0" if service=="up" else "v1.7.0",installed[0].name)

    def test_optional_repair(self):
        files, rows = self.mac_packages()
        rows.append(executorch(files,"mlx"))
        with patch.object(fetch,"available",lambda source,*args: self.lab.root/Path(source).name), patch.object(releases,"urlopen",side_effect=OSError()):
            for flag in ("--runtime","--try"):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                    self.assertNotEqual(0,run.main([flag,GPU,"--into",str(self.root)]))
                self.assertIn("Cannot read https://api.github.com",err.getvalue())
        rows[0]["assets"][0]["digest"] = "0"*64
        for day,why in ((1,"SHA-256"),(6,"mlx.metallib"),(11,"mlx.metallib"),(16,None)):
            self.assertEqual([[("mlx","0.32.5")]]*2,[self.tags(doc) for doc in self.night(day)])
            if why: self.assertIn(why,self.said)
            rows[0] = executorch(files,"mlx",b"metal" if day==11 else None)
            releases.urlopen.reset_mock()
            if day<16:
                self.assertFalse(self.night(day+1))
                releases.urlopen.assert_not_called()
        self.assertEqual(2,len(self.night(17)))

    def test_executorch_before_and_after_the_first_gpu_release(self):
        lab = self.lab
        files, rows = self.mac_packages("executorch")
        rows.extend(executorch(files, backend) for backend in ("xnnpack","mlx"))
        row = dict(runtime="executorch",machine="kind:Mac",processor="gpu",release="v1.7.0")
        with patch.object(releases,"request",return_value=rows[:1]), self.assertRaises(ValueError): standard.check_release(self.book,row)
        with patch.object(releases,"request",return_value=rows[1:]): standard.check_release(self.book,row)
        self.standards(dict(runtime="executorch",machine="kind:Mac",release="v1.7.0"))
        cpu = self.book["nights"]["mac-cpu"]
        self.book["nights"]["mac-cpu"] = dict(cpu,machine="kind:Mac",when=dict(cpu["when"],model=[MODEL,"qwen3-1.7b","qwen3-4b"]))
        first = self.night(1)
        self.assertEqual([("executorch","v1.7.0")]*6, [pair for doc in first for pair in self.tags(doc)])
        self.assertEqual({2},{r["asked"].get("replies",1) for w in first for r in w["rows"]})
        self.assertFalse(self.answer["waiting"] or self.answer["errors"] or self.answer["given_up"])
        self.assertFalse(self.night(1))
        second = self.night(2)
        self.assertEqual([("executorch-mlx","v1.7.0")]*6, [pair for doc in second for pair in self.tags(doc)])
        self.assertEqual(6,self.answer["orders"]["done"])
        record = week.read(self.root / second[0]["sitting"] / "0001.json")
        self.assertEqual(("executorch","executorch-mlx","v1.7.0","gpu"),
                         (record["runtime"],record["program"],record["release"],record["processor"]))
        self.assertEqual("mlx",record["settings"]["backend"])
        self.assertEqual(2048,record["context"])
        self.assertGreater(len(record["passes"]),1)
        self.assertEqual(58.6334,record["passes"][0]["values"]["decode_tps"]["v"])
        seen = set()
        for row in lab.placed["rows"]:
            number = row["cells"]["executorch"]["show"]["newest"]["decode_tps"]
            n = lab.placed["numbers"][str(number)]
            self.assertEqual("v1.7.0",n["release"])
            self.assertEqual({"cpu":"llama_main","gpu":"executorch-mlx"}[row["processor"]],n["program"])
            seen.add((row["processor"],row["model"],row["task"]))
        self.assertEqual({(cpu,m,t) for cpu in ("cpu","gpu") for m in (MODEL,"qwen3-1.7b","qwen3-4b") for t in (CHAT,LONG)},seen)

    def test_gemma_program_across_releases(self):
        files, rows = self.mac_packages("executorch")
        self.book["nights"] = {"test":rule(model=[MODEL,GEMMA],runtime="executorch",processor="cpu",task=LONG)}
        records = []
        for day, tag in ((1,"v1.6.0"), (9,"v1.7.0")):
            rows.append(executorch(files,"xnnpack",tag=tag))
            self.standards(dict(runtime="executorch",machine="kind:Mac",release=tag))
            docs = self.night(day)
            doc, = [w for w in docs if w["rows"][0]["asked"]["model"]==GEMMA]
            record = week.read(self.root / doc["sitting"] / "0001.json")
            self.assertEqual((tag,"executorch","gemma4_e2e_runner"), (record["release"],record["runtime"],record["program"]))
            self.assertEqual(record["program"],record["way"]["program"])
            self.assertEqual(1 if day==1 else 2,len(record["passes"]))
            self.assertTrue(all(p["counts"] for p in record["passes"]))
            row = next(r for r in self.lab.placed["rows"] if r["model"]==GEMMA)
            number = row["cells"]["executorch"]["show"]["newest"]["decode_tps"]
            self.assertEqual("gemma4_e2e_runner",self.lab.placed["numbers"][str(number)]["program"])
            records.append(dict(record,watch=dict(way=record["way"])))
        self.assertTrue(run.engines.same_program(*records))
        self.assertNotEqual(records[0]["program_mark"],records[1]["program_mark"])
        self.assertFalse(run.engines.same_program(records[0],dict(records[1],program="llama_main")))

    def test_qwen_without_passes(self):
        files, rows = self.mac_packages("executorch")
        rows.append(executorch(files,"xnnpack",omit="et_llama_passes"))
        self.book["nights"] = {"test":rule(runtime="executorch",processor="cpu")}
        args = ["--runtime","executorch","--model",MODEL,"--task",CHAT,"--processor","cpu"]
        for how in ("direct","week","night"):
            self.root = self.lab.root / how
            with self.subTest(how), patch.dict(os.environ,BENCH_CACHE=str(self.lab.root/(how+"-cache"))):
                if how=="direct":
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                        self.assertEqual(0,run.main([*args,"--into",str(self.root)]),err.getvalue())
                else:
                    self.night(1,*(args if how=="week" else []))
                    self.assertEqual(1,self.answer["orders"]["done"],self.said)
                record = week.read(next(self.root.glob("*/0001.json")))
                self.assertEqual("llama_main",Path(record["command"][0]).name)
                p, = record["passes"]
                self.assertTrue(p["counts"] and p["role"]=="first")
                home = releases.slot(self.book["runtimes"]["executorch"],"v1.7.0",MAC)
                self.assertEqual(b"",(home/"tries").read_bytes())

    def test_qwen_later_reply_without_passes(self):
        files, rows = self.mac_packages("executorch")
        rows.append(executorch(files,"xnnpack",omit="et_llama_passes"))
        args = ["--runtime","executorch","--model",MODEL,"--task",CHAT,"--processor","cpu","--fact","reply=later"]
        for how in ("direct","here","week","week here"):       # the archive comes with the first run, then it is here
            self.root = self.lab.root / how
            with self.subTest(how), patch.dict(os.environ,BENCH_CACHE=str(self.lab.root/("cache-"+how.split()[0].replace("here","direct")))):
                if how.startswith("week"):
                    with patch.object(run,"say") as say: self.night(1,*args,error=None)
                    said = json.dumps(self.answer["errors"])
                    self.assertNotIn("cannot give 'later'",str(say.mock_calls))       # the answer says it
                else:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                        self.assertEqual(2,run.main([*args,"--into",str(self.root)]))
                    said = err.getvalue()
                self.assertEqual(1,said.count("cannot give 'later'"),said)
                self.assertFalse(list(self.root.glob("*/*.json")))

    def test_check_of_passes_leaves_others(self):
        entry = json.loads(Path(run.__file__).with_name("lists").joinpath("runtimes/executorch.json").read_text())
        q = dict(runtime="executorch",file="f",release="v1.7.0",replies=2,settings={},conditions={})
        doc = dict(platform=MAC,lines=dict(runtimes={"executorch":entry},files={"f":{"from":"Qwen3.pte"}}),
                   rows=[dict(id="r1",asked=q,launches=[dict(id="r1.1")])])
        for error,lost,left,calls in ((OSError(errno.ENOSPC,"full"),(),0,1), (ValueError("no archive"),(),1,1), (None,("f",),0,0)):
            with self.subTest(str(error)), patch.object(run,"file_program",side_effect=error) as look, redirect_stderr(io.StringIO()):
                off = {}
                self.assertFalse(run.check_passes(doc,off,lost=lost))
                self.assertEqual((left,calls),(len(off),look.call_count))

    def test_refusals_are_told_once(self):
        """Each is said once when other launches go on and after a stop by hand. When nothing is left, the error says it."""
        entry = json.loads(Path(run.__file__).with_name("lists").joinpath("runtimes/executorch.json").read_text())
        one, two = ("llama_main",1), ("et_llama_passes",2)
        for answers,end,told in (((one,one,two),None,2), ((one,one,KeyboardInterrupt()),KeyboardInterrupt,2), ((one,one,one),run.NoSuchReply,0)):
            doc = dict(platform=MAC,lines=dict(runtimes={"executorch":entry},files={"f":{"from":"Qwen3.pte"}}),rows=[
                dict(id=f"r{i}",asked=dict(runtime="executorch",file="f",release=f"v1.{i}.0",replies=2,settings={},conditions={}),launches=[dict(id=f"r{i}.1")]) for i in range(3)])
            with self.subTest(end), patch.object(run,"file_program",side_effect=answers), \
                 patch.object(run,"reply_roles",lambda engine,count: ("first","later")[:count]), patch.object(run,"say") as say:
                if end:
                    with self.assertRaises(end): run.check_passes(doc,{},["reply=later"])
                else: run.check_passes(doc,{},["reply=later"])
                self.assertEqual(told,len([c for c in say.mock_calls if "cannot give 'later'" in str(c)]))
        with patch.object(run,"file_program",side_effect=(one,KeyboardInterrupt())), patch.object(run,"reply_roles",return_value=("first",)), \
             patch.object(run,"say",side_effect=BrokenPipeError), self.assertRaises(KeyboardInterrupt):
            run.check_passes(doc,{},["reply=later"])
        with patch.object(run,"file_program",side_effect=(one,one,two)), patch.object(run,"reply_roles",lambda engine,count: ("first","later")[:count]), \
             patch.object(run,"say",side_effect=BrokenPipeError), self.assertRaises(BrokenPipeError):
            run.check_passes(doc,{},["reply=later"])

    def test_qwen_upgrade(self):
        files, rows = self.mac_packages("executorch")
        self.book["nights"] = {"test":rule(runtime="executorch",processor="cpu")}
        rows.extend(executorch(files,"xnnpack",tag=t) for t in ("v1.7.0","v1.6.0"))
        self.standards(dict(runtime="executorch",machine="kind:Mac",release="v1.6.0"))
        self.night(1)
        for day in (2,3):
            trial, = self.night(day)
            self.assertEqual(["first","first"],[r["asked"]["conditions"]["reply"] for r in trial["rows"]])
        self.assertIn("v1.7.0 is the standard",self.said)
        self.reload()
        self.assertFalse(self.night(4))
        doc, = self.night(10)
        record = week.read(self.root / doc["sitting"] / "0001.json")
        self.assertEqual(("v1.7.0","llama_main"),(record["release"],record["program"]))
        self.assertEqual(["first","later"],[p["role"] for p in record["passes"] if p["counts"]])

    def two_builds(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.book["runtimes"]["mlx"]["programs"][MAC].update(build="vulkan",builds=dict(cuda={}))
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))

    def test_a_night_that_goes_by_an_old_list_says_so(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        url = "https://pypi.org/pypi/mlx/json"
        kept = releases.cache()/"answers"/(hashlib.sha256(url.encode()).hexdigest()[:16]+".json")
        asked = lambda address, **kw: REQUEST(address) if address==url else self.lab.request(address,**kw)
        with patch.object(releases,"request",asked), patch.object(releases,"urlopen",side_effect=OSError):
            self.night(1,error=True)
            self.assertIn(f"Cannot read {url} after three tries",str(self.answer))
            self.assertNotIn("is used",str(self.answer))
            releases.keep(kept,self.lab.request(url))
            self.night(2,error=True)
            first = self.answer["waiting"][0]
            self.assertEqual("New releases of mlx",first["what"])
            self.assertRegex(first["why"],r"Its answer of \d{4}-\d\d-\d\d \d\d:\d\d is used$")
            self.assertEqual(0,self.said.splitlines().index("waiting New releases of mlx: "+first["why"]))
            self.assertEqual(1,self.said.splitlines().count("waiting New releases of mlx: "+first["why"]))
            self.assertTrue(self.answer["measured"])
            with patch.object(nights,"schedule",side_effect=ValueError("bad note")):       # a night that ends early says it too
                self.night(3,error=True)
            self.assertEqual("New releases of mlx",self.answer["waiting"][0]["what"])
        self.night(4)
        self.assertFalse(self.answer["waiting"])

    def slower_python(self,release):
        launch = run.launch
        def slow(place,doc,q,*args):
            def start(*cmd):
                result = self.lab.launch(*cmd)
                return result._replace(out=result.out.replace(b'"decode_tps": 100',b'"decode_tps": 55'))
            if q["runtime"]!="mlx" or q["release"]!=release: return launch(place,doc,q,*args)
            with patch.object(place,"start",start): return launch(place,doc,q,*args)
        return patch.object(run,"launch",slow)

    def test_shared_standard_after_loss(self):
        start = dict(runtime="mlx",machine="kind:Mac",release="0.33.0")
        self.standards(start)
        self.publish().append("0.33.1")
        self.night(24)
        with self.slower_python("0.33.1"):
            for day in (25,26): self.night(day)
        self.assertIn("slower on",self.said)
        self.reload()
        self.assertEqual([start,dict(start,program=SWIFT,release="0.33.1")],list(self.book["standards"].values()))
        trial, = self.night(27)
        self.assertEqual([("mlx","0.33.0"),("mlx","0.33.1")],self.tags(trial))

    def test_shared_standard_two_candidates(self):
        start = dict(runtime="mlx",machine="kind:Mac",release="0.33.0")
        self.standards(start)
        self.publish().append("0.33.2")
        for day in (24,25,26): self.night(day)
        self.reload()
        self.assertCountEqual([start,dict(start,program="mlx-lm",release="0.33.2"),
                               dict(start,program=SWIFT,release="0.33.1")],list(self.book["standards"].values()))
        again, = self.night(31)
        self.assertEqual([("mlx","0.33.2"),(SWIFT,"0.33.1")],self.tags(again))

    def two_tasks(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))

    def long_loss(self):
        self.two_tasks()
        self.night(1)
        with self.slower_python("0.32.5"), patch.object(week,"call",self.one_per_window):
            trial, = self.night(2,"--until","13:06")
        self.assertEqual(LONG,trial["rows"][0]["asked"]["task"])
        self.assertIn("slower",[p["call"] for p in self.lab.watch["pairs"]])

    def test_missing_prompt_waits_only_when_due(self):
        self.book["nights"] = dict(test=rule(runtime="mlx"),
                                   regular=dict(rule(runtime="mlx",task=LONG),trial=False,id="regular"))
        self.assertEqual(2,len(self.night(1)))
        with patch.dict(self.book["tasks"][LONG],prompt="missing.txt"):
            self.night(2)
            self.assertFalse(self.answer["waiting"])
            self.assertEqual(1,len(self.night(8)))
            item, = self.answer["waiting"]
            self.assertIn(LONG,item["what"])
            self.assertIn("missing.txt",item["why"])
            self.assertNotIn("No other row",self.said)
        doc, = self.night(9)
        self.assertEqual(LONG,doc["rows"][0]["asked"]["task"])

    def test_missing_only_file_and_helper(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        with patch.dict(self.lab.file,{"from":str(self.lab.root/"absent")}):
            self.night(1)
            item, = self.answer["waiting"]
            self.assertIn(CHAT,item["what"])
            self.assertIn("absent",item["why"])
            self.lab.file["helper"] = True
            self.night(2)
            self.assertFalse(self.answer["waiting"])

    def test_a_file_above_the_limit_is_not_waited_for(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        self.lab.file["bytes"] = 101
        self.book["machines"]["Mac16,9"]["max_file_bytes"] = 100
        with patch.dict(self.book["tasks"][LONG],prompt="missing.txt"): self.night(1,"--dry-run")
        self.assertEqual([],self.answer["waiting"])

    def test_missing_input_in_a_partial_rule(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        with patch.dict(self.book["tasks"][LONG],prompt="missing.txt"):
            self.night(1,"--dry-run")
            item, = self.answer["waiting"]
            self.assertIn(LONG,item["what"])
            self.assertIn("missing.txt",item["why"])
            self.book["nights"]["own"] = dict(rule(runtime="mlx",task=LONG,file=self.lab.file["id"]),
                                               id="own",days=28,trial=False)
            self.night(1,"--dry-run")
            item, = self.answer["waiting"]
            self.assertIn("own",item["what"])
            del self.book["nights"]["own"]
        self.book["nights"]["test"] = rule(runtime="mlx",file="absent")
        self.night(2,"--dry-run")
        item, = self.answer["waiting"]
        self.assertIn(CHAT,item["what"])
        self.assertIn("absent",item["why"])

    def test_unreadable_trial_still_counts(self):
        self.long_loss()
        self.night(2,at="16:00")
        with patch.dict(self.book["tasks"][LONG],prompt="missing.txt"):
            self.night(3)
            self.assertNotIn("is the standard",self.said)
            self.assertIn(LONG,self.said)
            self.assertIn("missing prompt",self.said)
            self.book["nights"]["test"] = rule(runtime="mlx")
            self.night(4,"--dry-run")
            self.assertIn("is the standard",self.said)

    def test_only_trial_unavailable(self):
        self.trial()
        self.book["nights"] = dict(test=rule(runtime="mlx",task=LONG),
                                   regular=dict(rule(runtime="mlx"),trial=False,id="regular"))
        with patch.dict(self.book["tasks"][LONG],prompt="missing.txt"):
            self.assertTrue(self.night(1))
            self.assertFalse(self.answer["errors"])
            self.assertIn(LONG,self.said)
            self.assertIn("missing prompt",self.said)

    def test_unavailable_trial_with_selectors(self):
        self.two_tasks()
        self.night(1,*self.selected)
        with patch.dict(self.book["tasks"][LONG],prompt="missing.txt"):
            self.night(2,*self.selected)
        self.assertNotIn("is the standard",self.said)
        self.assertIn(LONG,self.said)
        self.assertIn("missing prompt",self.said)

    def test_missing_file_beside_another_of_the_same_width(self):
        self.trial()
        self.night(1)
        self.night(2)
        f = self.lab.file
        f["first_on"] = [dict(machine="Mac16,9")]
        self.book["files"]["second"] = dict(f,id="second",**{"from":str(self.lab.root/"missing")})
        self.night(3)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("second",self.said)
        self.assertIn(CHAT,self.said)

    def test_a_recent_build_removed_from_the_runtime(self):
        self.two_builds()
        self.night(1)
        del self.book["runtimes"]["mlx"]["programs"][MAC]["builds"]
        for day in (2,3): self.night(day)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("cuda",self.said)
        self.night(8,"--dry-run")
        self.assertIn("is the standard",self.said)

    def test_long_loss_needs_long_passes(self):
        self.long_loss()
        for day in (3,4): self.night(day,"--runtime","mlx","--task",CHAT)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("slower on",self.said)
        # When only chat is a trial, its two passes still suffice for this build.
        with patch.dict(self.book["nights"],test=rule(runtime="mlx")):
            self.night(4,"--runtime","mlx","--task",CHAT,"--dry-run")
            self.assertIn("is the standard",self.said)
        for day in (5,6):
            self.night(day)
            self.assertEqual(day==6,"is the standard" in self.said)

    def test_failed_standard_names_row(self):
        self.two_tasks()
        with self.broken("0.32.4",LONG):
            for day in (1,2,3,4): self.night(day,"--runtime","mlx","--task",CHAT,LONG,error=True)
        self.assertNotIn("is the standard",self.said)
        self.assertIn(LONG,self.said)
        for day in (5,6):
            self.assertTrue(self.night(day,"--runtime","mlx","--task",CHAT,LONG))
            self.assertEqual(day==6,"is the standard" in self.said)

    def recover_selection(self,release):
        self.two_tasks()
        self.night(1,*self.selected,LONG,at="01:50")
        with self.broken(release,LONG):
            for day in (1,2): self.night(day,*self.selected,LONG,at="12:20",error=True)
        self.assertNotIn("is the standard",self.said)
        trial, = self.night(3,*self.selected,LONG)
        self.assertIn(LONG,{r["asked"]["task"] for r in trial["rows"]})
        self.assertIn("0.32.5 is the standard",self.said)

    def test_selected_standard_recovers(self):
        self.recover_selection("0.32.4")

    def test_selected_challenger_recovers(self):
        self.recover_selection("0.32.5")

    def test_a_launch_that_died_has_one_more_try_after_the_others(self):
        """Its group goes whole when every other row had its turn, and the first try stays on record. A launch that dies again is owed to the next night."""
        self.book["nights"] = dict(short=dict(rule(runtime="mlx"),trial=False),long=rule(runtime="mlx",task=LONG))
        launch = run.launch
        for day,deaths in ((1,1),(9,2)):
            died = []
            def fail(place,doc,q,*args):
                if q["task"]!=CHAT or doc["sitting"] in died or len(died)>=deaths: return launch(place,doc,q,*args)
                died.append(doc["sitting"])
                with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
            with self.subTest(deaths=deaths), patch.object(run,"launch",fail):
                tasks = [{r["asked"]["task"] for r in w["rows"]} for w in self.night(day,error=deaths>1)]
                self.assertEqual(2,tasks.count({CHAT}))
                self.assertEqual({CHAT},tasks[-1])
                self.assertIn({LONG},tasks[:-1])
                self.assertEqual((deaths-1,deaths==1),(self.answer["orders"]["open"],not self.answer["errors"]),self.said)
        self.assertIn({CHAT},[{r["asked"]["task"] for r in w["rows"]} for w in self.night(10)])
        self.assertEqual(0,self.answer["orders"]["open"])

    def test_candidate_alone_names_row(self):
        self.two_tasks()
        self.book["nights"] = dict(short=rule(runtime="mlx"),long=rule(runtime="mlx",task=LONG,**{"from":"0.32.5"}))
        for day in (1,2,3): self.night(day)
        self.assertIn("0.32.5 is the standard",self.said)
        self.assertIn(LONG,self.said)
        self.assertIn("left out",self.said)

    def test_selected_task_cannot_move_both(self):
        self.two_tasks()
        for day in (1,2):
            self.assertTrue(self.night(day,"--runtime","mlx","--task",CHAT))
            self.assertTrue(self.lab.watch["pairs"])
        self.assertNotIn("is the standard",self.said)
        self.assertEqual(1,len((self.lab.root/"standards.jsonl").read_text().splitlines()))

    def test_rest_after_two_passes(self):
        self.two_tasks()
        self.night(1)
        self.night(2)
        with patch.object(week,"call",self.one_per_window):
            first, = self.night(3,"--until","13:06")
        remaining = self.night(4)
        self.assertEqual(len(remaining),1)
        last, = remaining
        self.assertNotEqual(first["rows"][0]["asked"]["task"],last["rows"][0]["asked"]["task"])
        self.assertIn("0.32.5 is the standard",self.said)

    def test_private_move_from_a_shared_history(self):
        self.book["machines"]["Mac16,9"]["public"] = False
        first = dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.3")
        self.standards(first,dict(first,since="2026-11-20",release="0.32.4"))
        shared, mine = self.lab.root/"standards.jsonl", self.lab.root/"mine"
        self.book._folders += (mine,)
        before = shared.read_bytes()
        for day in (1,2): self.night(day,"--runtime","mlx","--model",MODEL,"--task",CHAT)
        self.assertEqual(before,shared.read_bytes())
        book = self.lab.read(*self.book._folders)
        for day,release,since in (("2026-11-19","0.32.3",None),("2026-12-01","0.32.4","2026-11-20"),("2026-12-02","0.32.5","2026-12-02")):
            row = standard.for_place(book,"mlx","Mac16,9",day,program="mlx-lm")
            self.assertEqual(("Mac16,9",release,since),(row["machine"],row["release"],row.get("since")))
        self.assertEqual("0.32.4",standard.for_place(book,"mlx","Mac17,14","2026-12-02",program="mlx-lm")["release"])

    def test_private_move_when_the_page_fails(self):
        self.book["machines"]["Mac16,9"]["public"] = False
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        def damaged(file,*args,**kw):
            if file.name=="make.py": raise ValueError("index.html changed")
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"call",damaged): self.night(3,error=True)
        self.assertEqual(["index.html changed"],self.answer["errors"])
        self.assertIn("0.32.6 is the standard",self.said)
        self.assertEqual("0.32.6",week.read(self.lab.root/"standards.jsonl")["release"])

    def test_private_trial_after_a_cut_build(self):
        self.book["machines"]["Mac16,9"]["public"] = False
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with self.estimates(): self.night(2)
        def cut(file,*args,**kw):
            if file.name=="make.py": raise ValueError("the page failed")
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"call",cut): self.assertTrue(self.night(3,error=True))
        # Only the estimates are missing speeds. Two gaps would end the trial.
        self.assertFalse(self.night(4,"--dry-run"))
        self.assertIn("1 trial",self.said)
        self.assertIn("one more run",self.said)
        self.assertNotIn("missing numbers",self.said)
        self.assertFalse((self.lab.root/"standards.jsonl").exists())
        self.assertTrue(self.night(4))
        self.assertEqual("0.32.6",week.read(self.lab.root/"standards.jsonl")["release"])
        self.assertFalse(self.lab.view["numbers"])

    def slowdown(self,old):
        launch = run.launch
        def slow(place,doc,q,*args):
            def start(*cmd):
                result = self.lab.launch(*cmd)
                return result._replace(out=result.out.replace(b'"decode_tps": 100',b'"decode_tps": 60'))
            if q["release"]==old: return launch(place,doc,q,*args)
            with patch.object(place,"start",start): return launch(place,doc,q,*args)
        return patch.object(run,"launch",slow)

    def test_private_wish_and_change(self):
        self.book["machines"]["Mac16,9"]["public"] = False
        args = ("--runtime","mlx","--model",MODEL,"--task",CHAT)
        tags = self.publish()
        self.night(1,*args)
        tags.append("0.32.6")
        with self.slowdown("0.32.5"):
            self.night(2,*args)
            self.assertTrue(self.answer["moved"])
            self.assertIn("100 -> 60",self.said)
            self.assertNotIn("more in watch.json",self.said)
            self.assertFalse(self.lab.watch["again"])
            (self.lab.root/"page/watch.json").unlink()
            self.assertTrue(self.night(3,*args),self.said)
            self.assertIn("once more",self.said)
            self.assertTrue(self.answer["moved"])
            self.assertIn("slower by",self.said)
            self.assertFalse(self.night(4,*args))
            self.assertFalse(self.answer["moved"])

    def test_loss_in_the_other_kind_of_run(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        by_hand = ("--runtime","mlx","--model",MODEL,"--task",CHAT)
        for nightly_loss in (True,False):
            with self.subTest(nightly_loss=nightly_loss):
                first,other = (by_hand,()) if nightly_loss else ((),by_hand)
                shutil.rmtree(self.root,ignore_errors=True)
                self.night(1,*first)
                with self.slowdown("0.32.4"): self.night(2,*other)
                self.assertIn("slower",[p["call"] for p in self.lab.watch["pairs"]])
                self.night(3,*first)
                self.assertNotIn("is the standard",self.said)
                if nightly_loss: continue      # a list typed by hand is not measured a third time
                self.night(4)
                self.assertIn("0.32.5 is the standard",self.said)
                self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))

    def test_selector_does_not_decide_for_another_build(self):
        self.two_builds()
        args = ("--runtime","mlx","--model",MODEL,"--task",CHAT)
        first, = self.night(1,*args,"--fact","build=vulkan")
        second, = self.night(2,*args,"--processor","gpu")
        for doc in (first,second):
            self.assertEqual({"vulkan"},{r["asked"]["settings"]["build"] for r in doc["rows"]})
        self.assertEqual(1,len((self.lab.root/"standards.jsonl").read_text().splitlines()))
        self.assertIn("cuda",self.said)
        self.book["runtimes"]["mlx"]["defaults"] = [dict(when={"from":"0.32.4"},set=dict(build="vulkan"))]
        self.night(3,*args,"--processor","gpu")
        self.assertIn("0.32.5 is the standard",self.said)

    def test_selectors_compare_both_builds(self):
        self.two_builds()
        for day in (1,2):
            self.night(day,"--runtime","mlx","--model",MODEL,"--task",CHAT,"--processor","gpu")
        self.assertIn("0.32.5 is the standard",self.said)

    def test_a_build_that_returns_is_measured(self):
        self.two_builds()
        self.standards()
        programs = self.book["runtimes"]["mlx"]["programs"][MAC]
        builds = programs.pop("builds")
        asked = lambda docs: {r["asked"]["settings"].get("build") for doc in docs for r in doc["rows"]}
        self.assertEqual({"vulkan"},asked(self.night(1)))
        programs["builds"] = builds
        self.assertIn("cuda",asked(self.night(2)))
        self.assertFalse(self.night(3))

    def test_a_build_without_a_trial_of_its_own(self):
        self.two_builds()
        self.book["nights"] = {"test":rule(runtime="mlx",build=["vulkan"]),"two":dict(rule(runtime="mlx",build=["cuda"]),id="two",trial=False)}
        for day in (1,2,3): self.night(day)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)
        shutil.rmtree(self.root)
        self.standards()
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        for day in (2,3): self.night(day)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)

    def test_a_processor_without_a_trial_of_its_own(self):
        # One standard holds for every processor: two good runs on one of them say nothing about the other.
        entry = self.book["runtimes"]["mlx"]
        entry["processors"] = dict(entry["processors"],cpu=entry["processors"]["gpu"])
        other = dict(rule(runtime="mlx"),id="two",trial=False)
        self.book["nights"] = {"test":rule(runtime="mlx",processor="cpu"),"two":other}
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        for day in (1,2,3): self.night(day)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for default on gpu",self.said)
        other["trial"] = True
        for day in (4,5): self.night(day)
        self.assertIn("0.32.5 is the standard",self.said)

    def test_a_build_that_rested_for_four_weeks(self):
        # CUDA has rows, but the comparisons never took it along: no gap between two nights lets the standard move.
        self.two_builds()
        self.book["nights"] = {"test":rule(runtime="mlx",build=["vulkan"]),"two":dict(rule(runtime="mlx",build=["cuda"]),id="two",trial=False)}
        for day in (1,2,30,31): self.night(day)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)

    def test_a_build_that_a_person_measured(self):
        # run.py leaves results without an order. They make the row of CUDA fresh, so it still counts.
        self.two_builds()
        self.book["nights"] = {"test":rule(runtime="mlx",build=["vulkan"]),"two":dict(rule(runtime="mlx",build=["cuda"]),id="two",trial=False)}
        self.night(1)
        for order in (self.root/"orders").glob("*.json"): order.unlink()
        for day in (2,3): self.night(day)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)
        del self.book["nights"]["two"]                # no row any more, and still no four weeks
        self.night(4)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)
        for day in (29,30): self.night(day)
        self.assertIn("is the standard",self.said)

    def test_comparisons_take_turns(self):
        # Three rows and time for one a night: the third one gets its turn as well.
        for name in ("other",):
            for table,line in (("models",dict(self.book["models"][MODEL],id=name)),("files",dict(self.lab.file,id=name+"/file",model=name))):
                self.book[table][line["id"]] = line
                self.book._locations[table,line["id"]] = f"{table}.jsonl:1"
        self.book["nights"]["test"] = rule(runtime="mlx",model=[MODEL,"other"],task=[CHAT,LONG])
        del self.book["nights"]["test"]["when"]["bits"]
        tags = self.publish()
        self.assertEqual(4,len(self.night(1)))
        tags.append("0.32.6")
        with patch.object(week,"call",self.one_per_window):
            seen = [nights.label(self.night(day,"--until","13:06")[0]) for day in range(2,10)]
        self.assertEqual([2]*4,[seen.count(row) for row in {*seen}])
        self.assertIn("0.32.6 is the standard",self.said)

    def test_a_build_that_ended_with_a_release(self):
        self.two_builds()
        self.book["nights"]["test"] = rule(runtime="mlx",build=["vulkan","cuda"])
        self.night(1)                                 # both builds of 0.32.4
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.5"))
        self.book["nights"]["test"]["when"]["build"] = ["vulkan"]
        self.book["nights"]["two"] = dict(rule(runtime="mlx",build=["cuda"],through="0.32.4"),id="two",trial=False)
        self.publish().append("0.32.6")
        for day in (2,3,4): self.night(day)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)
        for day in (29,30,31): self.night(day)
        self.assertIn("is the standard",self.said)

    def test_a_file_that_came_between_two_good_nights(self):
        # The passes of a file that the row no longer takes count for nothing.
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        f = self.book["files"].pop(self.lab.file["id"])
        self.book["files"]["other"] = dict(f,id="other",mark="sha256:"+"e"*64)
        self.book._locations["files","other"] = "files.jsonl:1"
        with patch.object(nights,"prepare",lambda w: w): self.night(3,error=True)
        self.assertNotIn("is the standard",self.said)

    def test_a_build_that_came_on_the_deciding_night(self):
        self.two_builds()
        self.book["nights"]["test"] = rule(runtime="mlx",build=["vulkan"])
        for day in (1,2): self.night(day)
        self.book["nights"]["two"] = dict(rule(runtime="mlx",build=["cuda"]),id="two",trial=False)
        self.night(3)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)

    def test_a_build_that_came_on_the_deciding_night_beside_one_that_failed(self):
        self.two_builds()
        self.book["nights"]["test"] = rule(runtime="mlx",build=["vulkan"])
        for day in (1,2): self.night(day)
        self.book["nights"]["two"] = dict(rule(runtime="mlx",task=LONG),id="two",trial=False)
        launch = run.launch
        def partial(place,doc,q,*args):
            if q["settings"]["build"]=="cuda" or q["task"]!=LONG: return launch(place,doc,q,*args)
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
        with patch.object(run,"launch",partial): self.night(3,error=True)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)

    def test_a_build_measured_beside_one_that_failed(self):
        # The list has no rows for CUDA any more, but it was measured here, if only in a sitting that is not whole.
        self.two_builds()
        launch = run.launch
        def partial(place,doc,q,*args):
            if q["settings"]["build"]=="cuda": return launch(place,doc,q,*args)
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
        with patch.object(run,"launch",partial): self.night(1,error=True)
        self.book["nights"]["test"] = rule(runtime="mlx",build=["vulkan"])
        for day in (2,3,4): self.night(day)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)

    def test_a_build_that_ran_in_comparisons_only(self):
        # Both builds were compared and the standard moved. The next release has no file for CUDA.
        self.two_builds()
        tags = self.publish()
        for day in (1,2,3): self.night(day)
        self.assertIn("0.32.5 is the standard",self.said)
        self.book["nights"]["test"] = rule(runtime="mlx",build=["vulkan"])
        self.book["nights"]["two"] = dict(rule(runtime="mlx",build=["cuda"],days=14),id="two",trial=False)
        self.reload()
        tags.append("0.32.6")
        for day in (4,5,6): self.night(day)
        self.assertNotIn("0.32.6 is the standard",self.said)
        self.assertIn("missing comparison for cuda",self.said)

    def test_two_trial_nights_four_weeks_apart(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        self.night(31)
        self.assertIn("0.32.6 is the standard",self.said)
        self.assertFalse(self.answer["given_up"])

    def test_default_build_for_both_releases(self):
        self.two_builds()
        self.book["runtimes"]["mlx"]["defaults"] = [dict(when={"from":"0.32.4"},set=dict(build="vulkan"))]
        for day in (1,2,3): self.night(day)
        self.assertIn("0.32.5 is the standard",self.said)

    def test_first_standard_from_two_last_releases(self):
        self.two_builds()
        self.standards()
        tags = self.publish()
        args = ("--runtime","mlx","--model",MODEL,"--task",CHAT,"--fact")
        self.night(1,*args,"build=vulkan")
        tags.append("0.32.6")
        self.night(2,*args,"build=cuda")
        tags.append("0.32.8")
        # The two builds were timed on two nights, so their row goes whole too, before the first comparison.
        for day,sittings in ((3,3),(4,2)): self.assertEqual(sittings,len(self.night(day)))
        self.assertIn("0.32.8 is the standard",self.said)

    def test_loss_in_a_failed_sitting(self):
        self.two_builds()
        for day in (1,2): self.night(day)
        launch = run.launch
        def partial(place,doc,q,*args):
            def slow(*cmd):
                result = self.lab.launch(*cmd)
                if q["settings"]["build"]=="cuda": return result._replace(exit=1)
                return result._replace(out=result.out.replace(b'"decode_tps": 100',b'"decode_tps": 60'))
            if q["release"]=="0.32.4": return launch(place,doc,q,*args)
            with patch.object(place,"start",slow): return launch(place,doc,q,*args)
        with patch.object(run,"launch",partial): self.night(3,error=True)
        self.assertIn("slower",[p["call"] for p in self.lab.watch["pairs"]])
        self.night(4)
        self.assertIn("slower on",self.said)
        self.assertNotIn("is the standard",self.said)
        self.night(5)
        self.assertIn("0.32.5 is the standard",self.said)

    def test_age_of_both_programs(self):
        tags = self.publish()
        del self.lab.pages[SWIFT]["0.33.1"]
        refresh = []
        for day in range(1,12):
            if day%2==0: tags.append(f"0.32.{5+day//2}")
            plans = self.night(day)
            if day>=3: self.reload()
            for w in plans:
                if (SWIFT,"0.33.0") in self.tags(w):
                    refresh.append(day)
                    self.assertIn("mlx",dict(self.tags(w)))      # both, though a comparison timed MLX on most of these nights
        self.assertEqual([1,6,11],refresh)

    def one_per_window(self,file,*args,**kw):
        result = self.lab.call(file,*args,**kw)
        if "--plan" in args: self.lab.now = (self.lab.clock()+timedelta(minutes=66)).isoformat()
        return result

    def test_trial_before_a_held_refresh(self):
        tags = self.publish()
        self.night(1,"--until","13:06")
        tags.append("0.32.6")
        with patch.object(week,"call",self.one_per_window):
            trial, = self.night(6,"--until","13:06")
        self.assertIn(("mlx","0.32.5"),self.tags(trial))
        refresh, = self.night(6,"--until","13:06")
        self.assertIn("1 held",self.said)
        # The numbers of a row come from one run. MLX goes again, though the comparison timed it on this night.
        self.assertEqual([("mlx","0.32.5"),(SWIFT,"0.33.0")],self.tags(refresh))

    def test_a_row_goes_whole_after_a_night_in_which_one_failed(self):
        del self.lab.pages[SWIFT]["0.33.1"]
        tags = self.publish()
        both = {("mlx","0.32.5"),(SWIFT,"0.33.0")}
        first, = self.night(1)
        self.assertEqual(both,set(self.tags(first)))
        with self.broken("0.33.0",CHAT): self.night(6,error=True)
        whole = []
        for day in range(7,20):
            if day in (8,13): tags.append(f"0.32.{day}")      # a new release times MLX alone in between
            for w in self.night(day):
                if {name for name,_ in self.tags(w)}=={"mlx",SWIFT}: whole.append(day)
        self.assertEqual(7,whole[0])
        self.assertEqual([7,12,17],whole)

    def test_check_after_a_trial_that_also_refreshed_the_row(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.book["nights"]["long"] = dict(rule(runtime="mlx",task=LONG),trial=False)
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        trial, = self.night(8,stop=True,error=True)
        self.assertIn(("mlx","0.32.6"),self.tags(trial))
        first, second = self.night(9)
        self.assertEqual([LONG,CHAT],[w["rows"][0]["asked"]["task"] for w in (first,second)])

    def broken(self, release, task):
        launch = run.launch
        def fail(place,doc,q,*args):
            if (q["release"],q["task"])!=(release,task): return launch(place,doc,q,*args)
            def bad(*cmd): return self.lab.launch(*cmd)._replace(exit=1)
            with patch.object(place,"start",bad):
                return launch(place,doc,q,*args)
        return patch.object(run,"launch",fail)

    def cannot_load(self, *releases_):
        """mlx-lm of these releases ends before a reply, in its own words."""
        launch = run.launch
        def fail(place,doc,q,*args):
            if q["runtime"]!="mlx" or q["release"] not in releases_: return launch(place,doc,q,*args)
            self.starts.append(q["release"])
            words = b"ValueError: Model type qwen9 not supported.\n"
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1,out=b"",err=words,pieces=[])):
                return launch(place,doc,q,*args)
        self.starts = []
        self.book["runtimes"]["mlx"]["cannot_load"] = "Model type .+ not supported"
        return patch.object(run,"launch",fail)

    def test_a_file_that_the_program_cannot_load(self):
        """One start tells it. The other program of the row is measured, the night has not failed, and each night names the file until it is asked again."""
        why = "mlx-lm 0.32.2 cannot load this model: Model type qwen9 not supported. Asked again with the next release, or on 2026-12-"
        programs = lambda plans: [{t for t,_ in self.tags(w)} for w in plans]
        both = [{"mlx",SWIFT}]
        with self.cannot_load("0.32.5"):
            for day,asked,again in ((1,both,"06"),(2,[],"06"),(5,[],"06"),(6,both,"11"),(7,[],"11")):
                with self.subTest(day=day):
                    self.starts.clear()
                    self.assertEqual(asked,programs(self.night(day)))
                    self.assertEqual(["0.32.5"]*bool(asked),self.starts)
                    self.assertEqual([dict(what="qwen3-0.6b in mlx",why=("measured nothing, " if asked else "not asked, ")+why+again,deferred=True)],self.answer["waiting"])
                    self.assertEqual([],self.answer["given_up"]+self.answer["errors"])
        # By its day the program can load it: it is measured with its row again, and nothing is said.
        plans = self.night(11)
        self.assertIn(("mlx","0.32.5"),{t for w in plans for t in self.tags(w)})
        self.assertEqual([],self.answer["waiting"])

    def test_a_file_that_the_same_release_loaded_before(self):
        """Its last word counts. The night names the file, and so do the next ones, until it is asked again."""
        why = "mlx-lm 0.32.2 cannot load this model: Model type qwen9 not supported. Asked again with the next release, or on 2026-12-11"
        self.night(1)
        with self.cannot_load("0.32.5"):
            for day,said in ((6,"measured nothing, "),(7,"not asked, "),(10,"not asked, ")):
                with self.subTest(day=day):
                    self.starts.clear()
                    self.night(day)
                    self.assertEqual(["0.32.5"]*(day==6),self.starts)
                    self.assertEqual([dict(what="qwen3-0.6b in mlx",why=said+why,deferred=True)],self.answer["waiting"])
        self.assertIn(("mlx","0.32.5"),{t for w in self.night(11) for t in self.tags(w)})
        self.assertEqual([],self.answer["waiting"])

    def test_another_program_of_the_row_is_refused_for_good(self):
        """The night that learns that a file cannot be loaded still says that the other program failed."""
        with self.cannot_load("0.32.5"):
            launch = run.launch
            def refuse(place,doc,q,*args):
                if q["runtime"]==SWIFT: raise run.phone.Refused("This phone refuses the program.")
                return launch(place,doc,q,*args)
            with patch.object(run,"launch",refuse): self.night(1,error=True)
        self.assertEqual(["This phone refuses the program."],[x["why"] for x in self.answer["given_up"]])
        self.assertEqual(["qwen3-0.6b in mlx"],[x["what"] for x in self.answer["waiting"]])

    def test_the_nights_after_a_refusal_still_name_it(self):
        """The row stands without the file that cannot be loaded. The order that was given up had both programs and is still the last word about the other one."""
        for first in (1,6):
            with self.subTest(first=first), self.cannot_load("0.32.5"):
                launch = run.launch
                def refuse(place,doc,q,*args):
                    if q["runtime"]==SWIFT: raise run.phone.Refused("This phone refuses the program.")
                    return launch(place,doc,q,*args)
                if first>1: self.night(first-5)
                with patch.object(run,"launch",refuse): self.night(first,error=True)
                for day in (first+1,first+3):
                    self.starts.clear()
                    self.assertEqual([],self.night(day,error=True))
                    self.assertEqual(["failed, waiting for its next turn"],[x["why"] for x in self.answer["given_up"]])
                    self.assertEqual((["qwen3-0.6b in mlx"],[]),([x["what"] for x in self.answer["waiting"]],self.starts))
            self.tearDown(); self.setUp()

    def test_the_turn_of_the_row_comes_after_the_day_of_the_file(self):
        """A program refuses a file when two of its releases are compared, and two nights later the row is measured without it. So the day of the file comes two nights
        before the turn of the row, and each of these nights names the file."""
        refuses = {"mlx"}
        launch = run.launch
        def change(place,doc,q,*args):
            if q["runtime"] not in refuses: return launch(place,doc,q,*args)
            words = b"ValueError: Model type qwen9 not supported.\n"
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1,out=b"",err=words,pieces=[])): return launch(place,doc,q,*args)
        for name in ("mlx",SWIFT): self.book["runtimes"][name]["cannot_load"] = "Model type .+ not supported"
        said = lambda: [(x["what"],x["why"].split(", or ")[1]) for x in self.answer["waiting"] if " in " in x["what"]]
        with patch.object(run,"launch",change):
            self.night(1); self.night(7)
            refuses.add(SWIFT)
            self.night(10,error=True)
            refuses.discard("mlx")
            self.assertEqual([{"mlx"}],[{t for t,_ in self.tags(w)} for w in self.night(12)])
            for day,again in ((14,"on 2026-12-15"),(15,"at the next turn of its row"),(16,"at the next turn of its row")):
                with self.subTest(day=day):
                    self.assertEqual([],self.night(day))
                    self.assertEqual([("qwen3-0.6b in "+SWIFT,again)],said())
            self.assertEqual([{"mlx",SWIFT}],[{t for t,_ in self.tags(w)} for w in self.night(17)][:1])

    def test_a_file_that_one_of_its_rows_asks_tonight(self):
        """Two questions are two rows. The one that failed waits for its turn, the other one asks the file again: the night says what came of that, and nothing else."""
        self.book["nights"]["test"] = rule(runtime=["mlx",SWIFT],task=[CHAT,LONG])
        with self.cannot_load("0.32.5"):
            launch = run.launch
            def refuse(place,doc,q,*args):
                if (q["runtime"],q["task"])==(SWIFT,LONG): raise run.phone.Refused("This phone refuses the program.")
                return launch(place,doc,q,*args)
            with patch.object(run,"launch",refuse): self.night(1,error=True)
            self.starts.clear()
            self.night(6,error=True)
        self.assertEqual(["0.32.5"],self.starts)
        self.assertEqual(["measured nothing"],[x["why"].split(",")[0] for x in self.answer["waiting"]])

    def test_a_disturbed_launch_beside_a_file_that_cannot_be_loaded(self):
        """Only a launch that died gives its group a second try on the same day."""
        with self.cannot_load("0.32.5"):
            launch = run.launch
            def disturbed(place,doc,q,*args):
                result = launch(place,doc,q,*args)
                if q["runtime"]==SWIFT: result[0].update(broken="Other programs took part of the processor.",crowded=True)
                return result
            with patch.object(run,"launch",disturbed): plans = self.night(1,error=True)
        self.assertEqual([1,1],[len(plans),len(self.starts)])

    def test_another_program_of_the_row_died(self):
        """It has its second try of the day with its whole group. The file that cannot be loaded is a part of that, and the night names it once."""
        died = []
        with self.cannot_load("0.32.5"):
            launch = run.launch
            def fail(place,doc,q,*args):
                if q["runtime"]!=SWIFT or died: return launch(place,doc,q,*args)
                died.append(doc["sitting"])
                with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
            with patch.object(run,"launch",fail): plans = self.night(1)
        self.assertEqual(1,len(died))
        self.assertEqual([2,2],[len(plans),len(self.starts)])
        self.assertEqual(["qwen3-0.6b in mlx"],[x["what"] for x in self.answer["waiting"]])
        self.assertEqual([],self.answer["given_up"]+self.answer["errors"])

    def test_the_next_release_can_load_the_file(self):
        """It is asked with the release that becomes the standard, long before the turn of its row. Until then no release is held against the one that cannot."""
        line = lambda tag: dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release=tag)
        self.standards(line("0.32.4"))
        with self.cannot_load("0.32.4"):
            for day,asked in ((1,1),(2,0),(6,1)):
                with self.subTest(day=day):
                    self.starts.clear()
                    plans = self.night(day)
                    self.assertEqual([["0.32.4"]]*asked,[[tag for t,tag in self.tags(w) if t=="mlx"] for w in plans])
                    self.assertEqual(["0.32.4"]*asked,self.starts)
            self.standards(line("0.32.5"))
            plan, = self.night(7)
            self.assertEqual([("mlx","0.32.5")],self.tags(plan))      # the rest of the row was measured the night before
            self.assertEqual(3,sum(len(r["launches"]) for r in plan["rows"]))
            self.assertEqual([],self.answer["waiting"])

    def test_a_night_that_asks_the_file_again(self):
        """It asks the row, and compares no release with the one that did not load the file the last time."""
        today, cell, pair = date(2026,12,6), ("mlx",None,"gpu"), ("mlx","1","2")
        for night,rows_left,trials_left,said in ((1,1,0,0),(2,0,0,1),(None,1,1,0)):
            with self.subTest(night=night):
                asked = dict(model=MODEL,runtime="mlx",release="1",file="f",processor="gpu",task=CHAT,conditions={})
                row = SimpleNamespace(days=7,guests=set(),unread={},cells={cell:(None,dict(asked=asked))},trials={pair:{(cell,"1"):1,(cell,"2"):2}},pair=lambda trial: trial)
                rows, waiting = {"k":row}, []
                nights.without_unread(rows,{("mlx","1","f"):(date(2026,12,night),"no.")} if night else {},today,nights.defaultdict(set),waiting)
                self.assertEqual((rows_left,trials_left,said),(len(rows),len(row.trials),len(waiting)))

    def test_the_only_program_of_a_row_cannot_load_the_file(self):
        """Its comparison with the new release is not brought forward for it, as it is for a row that failed."""
        self.trial()
        with self.cannot_load("0.32.4"):
            for day,asked in ((1,1),(2,0),(5,0),(6,1),(7,0)):
                with self.subTest(day=day):
                    self.starts.clear()
                    self.assertEqual([[("mlx","0.32.4")]]*asked,[self.tags(w) for w in self.night(day)])
                    self.assertEqual(["0.32.4"]*asked,self.starts)
                    self.assertEqual((1,[]),(len(self.answer["waiting"]),self.answer["given_up"]))
        # The program can load it by its day. From then on its releases are compared on it as on every other row.
        self.assertEqual([[("mlx","0.32.4")]],[self.tags(w) for w in self.night(11)])
        self.assertEqual([[("mlx","0.32.4"),("mlx","0.32.5")]],[self.tags(w) for w in self.night(12)])

    def test_a_new_release_that_cannot_load_the_file(self):
        """That is a loss of the new release. Its comparison fails as before, and the standard is measured as before."""
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        with self.cannot_load("0.32.5"):
            self.night(1)
            plans = self.night(2,error=None)
            self.assertIn([("mlx","0.32.4"),("mlx","0.32.5")],[self.tags(w) for w in plans])
            self.assertEqual(1,self.code)
            self.assertEqual(["0.32.5"],self.starts)
            self.assertIn("mlx-lm 0.32.2 cannot load",str(self.answer["given_up"]))
            self.night(3,error=None)
            self.assertNotIn("not asked",str(self.answer["waiting"]))

    def test_failed_trial_leaves_refresh_due(self):
        self.night(6)
        with self.broken("0.33.1",CHAT):
            for day in (10,11,12,18,19,26,27):
                plans = self.night(day,error=True)
                tags = [t for w in plans for t in self.tags(w)]
                self.assertEqual(day!=12,(SWIFT,"0.33.1") in tags)
                shared = any({t for t,_ in self.tags(w)}=={"mlx",SWIFT} for w in plans)
                self.assertEqual(day in (11,18,26),shared)

    def test_only_the_new_release_runs(self):
        self.trial()
        with self.broken("0.32.4",CHAT):
            for day in (1,2):
                plans = self.night(day,error=True)
                trial = self.tried([w for w in plans if len(w["rows"])==2])
                self.assertEqual([("mlx","0.32.4"),("mlx","0.32.5")],self.tags(trial))
                note, = self.answer["notes"]
                for word in ("0.32.4","0.32.5",CHAT,"standards.jsonl"): self.assertIn(word,note)
            for day in (3,7): self.assertFalse(self.night(day,error=True))
        self.assertEqual("0.32.4",week.read(self.lab.root/"standards.jsonl")["release"])

    def test_a_release_after_the_standard_stopped(self):
        self.trial("0.32.5")
        tags = self.publish()
        with self.broken("0.32.5",CHAT):
            for day in (1,2): self.night(day,error=True)
            self.assertFalse(self.night(3,error=True))
            tags.append("0.32.6")
            for day in (4,5):
                pair = self.tried(self.night(day,error=True))
                self.assertEqual([("mlx","0.32.5"),("mlx","0.32.6")],self.tags(pair))
            self.assertFalse(self.night(6,error=True))
            tags.append("0.32.7")
            pair = self.tried(self.night(7,error=True))
            self.assertEqual([("mlx","0.32.5"),("mlx","0.32.7")],self.tags(pair))

    def test_daily_releases(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        for day in range(2,13):
            tags.append(f"0.32.{day+4}")
            doc, = self.night(day)
            self.assertEqual(tags[-1-day%2],self.tags(doc)[1][1])
            if day%2:
                self.assertIn(tags[-2]+" is the standard",self.said)
                self.reload()

    def test_a_hold_on_the_standards(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        line = dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4")
        self.standards(line)
        hold = self.lab.root/"standards.hold"
        hold.touch()
        for day in (1,2,3,4):
            self.night(day)
            self.assertNotIn("is the standard",self.said)
        self.assertIn(f"two good runs, but {hold} keeps the standard",self.said)
        self.assertEqual([line],[json.loads(x) for x in (self.lab.root/"standards.jsonl").read_text().splitlines()])
        hold.unlink()
        self.night(5)
        self.assertIn("0.32.5 is the standard",self.said)

    def six_hours(self, first, soon, late):
        # Two runs around noon or midnight are not enough. A morning and an afternoon are, on whatever date.
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        self.night(1)
        doc, = self.night(*first[:1],at=first[1])
        self.assertEqual({"0.32.4","0.32.5"},{r["asked"]["release"] for r in doc["rows"]})
        self.assertFalse(self.night(soon[0],at=soon[1]))
        self.assertNotIn("is the standard",self.said)
        self.night(late[0],at=late[1])
        self.assertIn("0.32.5 is the standard",self.said)

    def trial(self,tag="0.32.4"):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release=tag))

    selected = "--runtime","mlx","--model",MODEL,"--task",CHAT

    def drop(self,tag="0.32.5"):
        launch = run.launch
        def slow(place,doc,q,*args):
            def start(*cmd):
                result = self.lab.launch(*cmd)
                return result._replace(out=result.out.replace(b'"decode_tps": 100',b'"decode_tps": 90',1))
            if q["release"]!=tag: return launch(place,doc,q,*args)
            with patch.object(place,"start",start): return launch(place,doc,q,*args)
        return patch.object(run,"launch",slow)

    def test_loss_before_noon_between_selections(self):
        self.trial()
        self.night(1,*self.selected,at="01:50")
        with self.slower_python("0.32.5"): self.night(1,at="03:00")
        self.night(1,*self.selected,at="12:20")
        self.assertNotIn("is the standard",self.said)

    def test_loss_against_another_standard(self):
        self.trial("0.32.5")
        self.publish().append("0.32.6")
        self.night(1,at="01:00")
        self.night(1,at="01:50")
        self.trial()
        with self.slower_python("0.32.6"): self.night(1,*self.selected,at="03:00")
        self.trial("0.32.5")
        self.night(1,at="12:20")
        self.assertNotIn("is the standard",self.said)
        self.night(1,at="23:50")
        self.assertIn("0.32.6 is the standard",self.said)

    def test_first_reply_recovers(self):
        self.trial()
        self.night(1,at="01:50")
        with self.drop():
            self.night(1,at="03:00")
            self.night(1,at="12:20")
        self.night(1,at="23:50")
        self.assertNotIn("is the standard",self.said)
        self.night(2)
        self.assertIn("0.32.5 is the standard",self.said)
        self.assertIn("after the last loss",self.said)

    def moved(self):
        self.trial()
        for at in ("01:50","03:00","12:20"): self.night(1,at=at)
        self.assertIn("0.32.5 is the standard",self.said)
        self.reload()
        self.publish().append("0.32.6")

    def test_first_reply_asked_again(self):
        self.moved()
        with self.drop("0.32.6"): self.night(2,at="12:20")
        self.assertTrue(self.lab.watch["again"])
        self.night(2,at="23:50")
        self.assertNotIn("is the standard",self.said)
        self.night(3)
        self.assertIn("0.32.6 is the standard",self.said)

    def test_first_reply_lost_on_second_run(self):
        self.moved()
        self.night(2,at="12:20")
        with self.drop("0.32.6"): self.night(2,at="23:50")
        self.assertTrue(self.lab.watch["again"])
        self.assertTrue(self.night(3))
        self.assertNotIn("is the standard",self.said)
        self.night(4)
        self.assertIn("0.32.6 is the standard",self.said)

    def test_clock_set_back_on_retry(self):
        self.trial()
        self.night(1,at="01:00")
        self.night(1,at="12:20")
        with self.broken("0.32.5",CHAT): self.night(1,at="23:50",error=True)
        self.night(1,at="03:00")
        self.assertNotIn("is the standard",self.said)
        self.night(2)
        self.assertIn("0.32.5 is the standard",self.said)

    def test_start_of_the_successful_retry(self):
        self.trial()
        self.night(1,at="01:00")
        self.night(1,at="01:50")
        with self.broken("0.32.5",CHAT): self.night(1,at="12:20",error=True)
        self.night(1,at="03:00")
        self.assertNotIn("is the standard",self.said)
        self.assertTrue(self.night(2))
        self.assertIn("0.32.5 is the standard",self.said)

    def test_selection_across_noon(self):
        self.trial()
        self.night(1,*self.selected,at="11:55")
        self.assertFalse(self.night(1,*self.selected,at="12:20"))
        self.assertTrue(self.night(1,*self.selected,at="23:50"))
        self.assertIn("0.32.5 is the standard",self.said)

    def test_move_before_noon(self):
        self.trial()
        for day,at in ((1,"03:00"),(1,"12:20"),(2,"01:50")): self.night(day,at=at)
        self.assertIn("0.32.5 is the standard",self.said)
        self.reload()
        self.publish().append("0.32.6")
        self.assertTrue(self.night(2,at="03:00"))
        self.assertFalse(self.night(2,at="04:20"))
        self.assertTrue(self.night(2,at="12:20"))
        self.assertNotIn("is the standard",self.said)
        self.assertFalse(self.night(2,at="23:50"))
        self.assertFalse(self.night(3,at="01:50"))
        self.assertIn("0.32.6 is the standard",self.said)

    def test_changed_bytes(self):
        self.trial()
        self.night(1,at="01:50")
        self.night(1,at="03:00")
        other = self.lab.root/"other"
        other.write_bytes(b"another")
        mark = self.lab.file["mark"] = fetch.mark_of(other)
        self.book._marks[mark] = self.lab.file
        with patch.object(fetch,"fetch",lambda f,**kw: dict(file=other if f["mark"]==mark else self.lab.model)):
            trial, = self.night(1,at="12:20")
            self.assertNotIn("is the standard",self.said)
            self.assertEqual({mark},{r["asked"]["file_mark"] for r in trial["rows"]})
            self.night(1,at="23:50")
        self.assertIn("0.32.5 is the standard",self.said)

    def test_trial_uses_todays_plan(self):
        self.trial()
        machine = self.book["machines"]["Mac16,9"]
        machine["replies"] = 1
        self.night(1)
        self.night(2)
        machine["replies"] = 5
        doc, = self.night(3)
        self.assertNotIn("is the standard",self.said)
        self.assertEqual({5},{r["asked"]["replies"] for r in doc["rows"]})
        self.book["nights"]["test"]["set"] = dict(environment=dict(MLX_SDPA_D512_MIN_KL="1000000"))
        doc, = self.night(4)
        self.assertNotIn("is the standard",self.said)
        self.assertTrue(all("MLX_SDPA_D512_MIN_KL" in r["asked"]["settings"] for r in doc["rows"]))
        self.lab.file["about"] = "Some more detail."
        machine["note"] = "A note."
        self.night(5)
        self.assertIn("is the standard",self.said)

    def test_unmarked_revision_needs_two_runs(self):
        self.trial()
        f = self.lab.file
        del f["mark"]
        f["revision"] = "a"*40
        self.night(1)
        self.night(2)
        f["revision"] = "b"*40
        doc, = self.night(3)
        self.assertNotIn("is the standard",self.said)
        self.assertEqual(f["revision"],doc["lines"]["files"][f["id"]]["revision"])
        self.night(4)
        self.assertIn("is the standard",self.said)

    def test_selected_trial_after_a_change_of_replies(self):
        self.trial()
        self.night(1,*self.selected)
        self.book["machines"]["Mac16,9"]["replies"] = 2
        doc, = self.night(2,*self.selected)
        self.assertNotIn("is the standard",self.said)
        self.assertEqual({2},{r["asked"]["replies"] for r in doc["rows"]})
        self.night(3,*self.selected)
        self.assertIn("is the standard",self.said)

    def off_topic(self,reply=2,both=False,times=1):
        launch = run.launch
        def answer(place,doc,q,*args):
            def start(*cmd):
                result = self.lab.launch(*cmd)
                lines = result.out.splitlines(keepends=True)
                lines[lines.index(f"<<< reply {reply} >>>\n".encode())+2] = b" ".join([b"The large old capital of France on the Seine is Rome."]*times)+b"\n"
                out = b"".join(lines)
                *pieces,(size,at) = result.pieces
                return result._replace(out=out,pieces=[*pieces,(size+max(0,len(out)-len(result.out)),at)])
            if not both and q["release"]!="0.32.5": return launch(place,doc,q,*args)
            with patch.object(place,"start",start): return launch(place,doc,q,*args)
        return patch.object(run,"launch",answer)

    def test_wrong_answer_waits_for_review(self):
        self.trial()
        self.night(1)
        with self.off_topic(): self.night(2)
        self.assertIn("wrong answer",self.said)
        for day in (3,4):
            self.assertFalse(self.night(day))
            self.assertIn("wrong answer",self.said)
            self.assertIn(CHAT,self.said)
            self.assertNotIn("is the standard",self.said)
        self.publish().append("0.32.6")
        trial, = self.night(5)
        self.assertIn(("mlx","0.32.6"),self.tags(trial))

    def test_a_wrong_answer_that_repeats_itself_waits_for_review(self):
        self.trial()
        self.night(1)
        for day in (2,3,4):
            with self.off_topic(times=12): self.night(day)
            self.assertIn("wrong answer",self.said)
            self.assertNotIn("is the standard",self.said)

    def test_a_wrong_answer_beside_a_build_that_failed(self):
        # The other build fails that night, and the next night would be good. The miss still waits for a person.
        self.two_builds()
        self.night(1)
        launch = run.launch
        def half(place,doc,q,*args):
            if q["release"]!="0.32.5" or q["settings"]["build"]!="cuda": return launch(place,doc,q,*args)
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
        with patch.object(run,"launch",half), self.off_topic(): self.night(2,error=True)
        for day in (3,4,5):
            self.night(day)
            self.assertIn("wrong answer",self.said)
            self.assertNotIn("is the standard",self.said)

    def test_selected_wrong_answer_waits_for_review(self):
        self.trial()
        with self.off_topic(1): self.night(1,*self.selected)
        self.assertFalse(self.night(2,*self.selected))
        self.assertIn("wrong answer",self.said)
        self.assertNotIn("is the standard",self.said)

    def test_shared_and_uncounted_misses_do_not_stop_a_trial(self):
        self.trial()
        self.night(1)
        with self.off_topic(both=True): self.night(2)
        with self.off_topic(5): self.night(3)
        self.assertIn("is the standard",self.said)

    def test_replacement_gets_two_turns(self):
        self.trial()
        self.night(1,at="01:50")
        self.night(1,at="03:00")
        f = self.book["files"].pop(self.lab.file["id"])
        self.book["files"]["other"] = dict(f,id="other")
        self.book._locations["files","other"] = "files.jsonl:1"
        self.night(1,at="12:20")
        self.assertNotIn("is the standard",self.said)
        self.publish().append("0.32.6")
        trial, = self.night(1,at="23:50")
        self.assertIn(("mlx","0.32.5"),self.tags(trial))
        self.assertIn("0.32.5 is the standard",self.said)

    def test_rebuild_before_scheduling(self):
        self.trial()
        self.night(1,at="01:50")
        self.night(1,at="03:00")
        def failed(file,*args,**kw):
            if file.name=="make.py": raise ValueError("the page failed")
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"call",failed): self.night(1,at="12:20",error=True)
        self.assertFalse(self.night(1,at="23:50"))
        self.assertIn("0.32.5 is the standard",self.said)

    def test_watch_veto_survives_the_next_page(self):
        for loss in (False,True):
            with self.subTest(loss=loss):
                self.trial()
                shutil.rmtree(self.root,ignore_errors=True)
                self.night(1,at="01:50")
                self.night(1,at="03:00")
                def veto(file,*args,**kw):
                    result = self.lab.call(file,*args,**kw)
                    if file.name=="make.py":
                        view,w = self.lab.view,self.lab.watch
                        sid = max(n["session"] for n in view["numbers"].values())
                        p = next(p for p in w["pairs"] if p["in_turns"] and view["numbers"][str(p["new"])]["session"]==sid)
                        if loss:
                            w["changes"].append(dict(p,way="slower",to=p["new"],**{"from":p["old"]}))
                        else: view["numbers"][str(p["new"])]["checked"] = False
                        for name,data in (("watch",w),("view",view)):
                            (self.lab.root/"page"/(name+".json")).write_text(json.dumps(data))
                    return result
                with patch.object(week,"call",veto): self.night(1,at="12:20")
                self.assertNotIn("is the standard",self.said)
                self.assertTrue(self.night(1,at="23:50"))
                self.assertEqual(not loss,"is the standard" in self.said)
                if loss:
                    self.assertTrue(self.night(2))
                    self.assertIn("is the standard",self.said)

    def test_one_launch_still_needs_that_build(self):
        self.two_builds()
        launch = run.launch
        def partial(place,doc,q,*args):
            if q["settings"]["build"]!="cuda": return launch(place,doc,q,*args)
            if not seen:
                seen.append(q)
                return launch(place,doc,q,*args)
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)):
                return launch(place,doc,q,*args)
        for day in (1,3):
            with self.subTest(day=day):
                seen = []
                shutil.rmtree(self.root,ignore_errors=True)
                self.book["nights"] = dict(test=rule(runtime="mlx",build="vulkan"))
                for d in range(1,day): self.night(d)
                self.book["nights"]["other"] = dict(rule(runtime="mlx",task=LONG,build="cuda"),id="other",trial=False)
                with patch.object(run,"launch",partial): docs = self.night(day,error=True)
                long = [w for w in docs if w["rows"][0]["asked"]["task"]==LONG]
                self.tried(long)
                doc = long[0]          # the one good launch is in the first try
                state, = week.plan.state(self.root/doc["sitting"])["rows"].values()
                self.assertEqual((4,12),(state["good"],state["asked"]))
                del self.book["nights"]["other"]
                for d in range(day+1,4): self.night(d)
                self.assertNotIn("is the standard",self.said)
                self.assertIn("missing comparison for cuda",self.said)
                self.assertIn("28 days",self.said)

    def test_an_added_file_needs_two_turns(self):
        self.added_file()

    def test_trial_also_takes_the_file_shown_in_fastest(self):
        self.trial()
        self.night(1)
        first = self.lab.file
        first.pop("first_on",None)
        other = self.lab.root/"other"
        other.write_bytes(b"another")
        mark = fetch.mark_of(other)
        self.book["files"]["listed"] = self.book._marks[mark] = dict(first,id="listed",mark=mark,first_on=[dict(machine="Mac16,9")])
        self.book._locations["files","listed"] = "files.jsonl:2"
        def plan(*more):
            row, = [row for row in nights.table(self.book,self.lab.facts,MAC,[rule(runtime="mlx"),*more],
                                                {"mlx":{"0.32.4":None,"0.32.5":None}},[],view=self.lab.view).values() if row.trials]
            self.assertEqual(["listed"],list(row.plan()["lines"]["files"]))
            return set(row.plan("mlx")["lines"]["files"])
        self.assertEqual({"listed",first["id"]},plan())
        with patch.dict(first,made_for=[dict(processor="cpu")]): self.assertEqual({"listed"},plan())
        alone = dict(rule(runtime="mlx"),trial=False)
        alone["when"] = dict(alone["when"],file=first["id"])
        self.assertEqual({"listed"},plan(alone))      # a turn of its own keeps it out of the trial
        for n in self.lab.view["numbers"].values(): n["program"] = SWIFT
        self.assertEqual({"listed"},plan())
        with patch.object(fetch,"fetch",lambda f,**kw: dict(file=other if f["id"]=="listed" else self.lab.model)):
            trial, = self.night(2)
        self.assertCountEqual([(f,t) for f in (first["id"],"listed") for t in ("0.32.4","0.32.5")],
                              [(r["asked"]["file"],r["asked"]["release"]) for r in trial["rows"]])

    def test_selected_model_gains_a_file(self):
        self.added_file(*self.selected)

    def added_file(self,*args):
        self.trial()
        if not args: self.night(1,at="01:50")
        self.night(1,*args,at="03:00")
        f = self.lab.file
        f["first_on"] = [dict(machine="Mac16,9")]
        other = self.lab.root/"other"
        other.write_bytes(b"another")
        mark = fetch.mark_of(other)
        self.book["files"]["other"] = self.book._marks[mark] = dict(f,id="other",mark=mark)
        self.book._locations["files","other"] = "files.jsonl:1"
        with patch.object(fetch,"fetch",lambda f,**kw: dict(file=other if f["id"]=="other" else self.lab.model)):
            for at in ("12:20","23:50"):
                trial, = self.night(1,*args,at=at)
                self.assertEqual({f["id"],"other"},{r["asked"]["file"] for r in trial["rows"]})
                self.assertEqual(at=="23:50","is the standard" in self.said)

    def test_only_the_row_missing_speeds_returns(self):
        self.two_tasks()
        self.night(1,at="01:50")
        self.night(1,at="03:00")
        launch = run.launch
        def estimate(place,doc,q,*args):
            if q["task"]!=CHAT: return launch(place,doc,q,*args)
            with self.estimates(): return launch(place,doc,q,*args)
        with patch.object(run,"launch",estimate): self.night(1,at="12:20")
        trial, = self.night(1,at="23:50")
        self.assertEqual(CHAT,trial["rows"][0]["asked"]["task"])
        self.assertIn("0.32.5 is the standard",self.said)

    def test_two_runs_around_noon(self): self.six_hours((2,"02:50"),(2,"03:10"),(2,"13:20"))
    def test_two_runs_around_midnight(self): self.six_hours((2,"23:50"),(3,"00:10"),(3,"05:51"))

    def test_a_comparison_later_in_the_night_of_the_first_run(self):
        # The first run of a row does not hold its comparison back to the next night.
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        first, = self.night(1,at="01:00")
        second, = self.night(1,at="02:00")
        self.assertEqual([1,2],[len({r["asked"]["release"] for r in doc["rows"]}) for doc in (first,second)])
        self.assertFalse(self.night(1,at="03:00"))
        self.night(1,at="09:00")
        self.assertIn("0.32.5 is the standard",self.said)

    def test_daily_releases_and_a_standard_spelled_another_way(self):
        # The second night belongs to the release of the first, also when the list writes the standard with a "v".
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="v0.32.4"))
        tags = self.publish()
        self.night(1)
        for day in (2,3):
            tags.append(f"0.32.{day+4}")
            self.night(day)
        self.assertIn(tags[0]+" is the standard",self.said)

    def test_trial_split_over_two_dates(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with patch.object(week,"call",self.one_per_window):
            first, = self.night(2,"--until","13:06")
            second, = self.night(3,"--until","13:06")
        self.assertNotEqual(first["rows"][0]["asked"]["task"],second["rows"][0]["asked"]["task"])
        tags.append("0.32.8")
        self.assertEqual(["0.32.6"]*2,[self.tags(w)[1][1] for w in self.night(4)])

    def test_split_trial_gives_way(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with patch.object(week,"call",self.one_per_window), patch.object(nights,"SPLIT",3):
            for day in range(2,5):
                if day==4: tags.append("0.32.8")
                doc, = self.night(day,"--until","13:06")
                self.assertIn(("mlx","0.32.6"),self.tags(doc))
            doc, = self.night(5,"--until","13:06",error=True)
        self.assertIn("0.32.6",self.answer["given_up"][0]["what"])
        self.assertIn(("mlx","0.32.8"),self.tags(doc))
        self.assertFalse((self.lab.root/"standards.jsonl").exists())

    def test_a_slower_release_gives_way_to_a_newer_one(self):
        """Two slower runs are enough to know it. A newer release needs as many good runs from there, so it gets the next night."""
        self.gives_way()

    def test_a_slower_release_gives_way_between_spaced_trials(self):
        self.book["runtimes"]["mlx"]["every"] = 7
        self.gives_way()

    def gives_way(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with self.slower_python("0.32.6"):
            self.night(2)
            tags.append("0.32.8")
            doc, = self.night(3)                # one slower run can be the machine's
            self.assertIn(("mlx","0.32.6"),self.tags(doc))
            self.assertFalse(self.answer.get("notes"))
            doc, = self.night(4)
            self.assertEqual({("mlx","0.32.5"),("mlx","0.32.8")},set(self.tags(doc)))
            self.assertIn("mlx 0.32.6 was slower in two runs on ",self.answer["notes"][0])
            self.assertIn("0.32.8 takes its turn",self.answer["notes"][0])
            self.night(5)
        self.assertFalse(self.answer["given_up"])
        self.assertFalse(self.answer.get("notes"))
        self.assertIn("0.32.8 is the standard",self.said)

    def test_a_slower_release_goes_on_without_a_newer_one(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with self.slower_python("0.32.6"):
            for day in (2,3,4): self.assertIn(("mlx","0.32.6"),self.tags(self.night(day)[0]))
        self.assertFalse(self.answer.get("notes"))
        for day in (5,6): self.night(day)       # the machine was busy on those nights
        self.assertIn("0.32.6 is the standard",self.said)

    def test_a_good_run_after_two_slower_ones_keeps_the_turn(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with self.slower_python("0.32.6"): self.night(2), self.night(3)
        self.night(4)
        tags.append("0.32.8")
        doc, = self.night(5)
        self.assertIn(("mlx","0.32.6"),self.tags(doc))
        self.assertIn("0.32.6 is the standard",self.said)

    def test_a_release_called_none_makes_room(self):
        """A line of `releases` with no order ends its trial, also after a comparison. The releases after it are tried."""
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        self.book.setdefault("releases",{})["mlx","v0.32.6"] = dict(runtime="mlx",release="v0.32.6",order=None)     # another spelling of the same release
        self.assertNotIn("0.32.6",[tag for w in self.night(3) for _,tag in self.tags(w)])
        tags.append("0.32.8")
        for day in (4,5): self.assertIn(("mlx","0.32.8"),[t for w in self.night(day) for t in self.tags(w)])
        self.assertIn("0.32.8 is the standard",self.said)
        # A runtime that starts a trial only every seven days does not time the withdrawn release until then.
        self.reload()
        self.book["runtimes"]["mlx"]["every"] = 7
        tags.append("0.32.9")
        self.night(12)
        self.book.setdefault("releases",{})["mlx","0.32.9"] = dict(runtime="mlx",release="0.32.9",order=None)
        tags.append("0.33.2")
        self.assertIn(("mlx","0.33.2"),[t for w in self.night(13) for t in self.tags(w)])

    def test_preview_of_a_row_with_one_runtime(self):
        """Its comparison is its turn, so the preview names it once, as the night itself asks for it once."""
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(8,"--dry-run")
        first, = [l for l in self.said.splitlines() if l.startswith("First: ")]
        self.assertEqual("First: qwen3-0.6b gpu short-chat 4 bit mlx 0.32.5 to 0.32.6",first)
        self.assertEqual(1,len(self.night(8)))

    def test_split_trial_goes_on_without_a_newer_release(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with patch.object(week,"call",self.one_per_window), patch.object(nights,"SPLIT",3):
            for day in range(2,6): self.night(day,"--until","13:06")
        self.assertFalse(self.answer["given_up"])
        self.assertIn("0.32.6 is the standard",self.said)

    def test_only_the_build_that_came_is_measured(self):
        self.two_builds()
        self.standards()
        programs = self.book["runtimes"]["mlx"]["programs"][MAC]
        builds = programs.pop("builds")
        self.night(1)
        programs["builds"] = builds
        doc, = self.night(2)
        self.assertEqual({"cuda"},{r["asked"]["settings"].get("build") for r in doc["rows"]})

    def beside(self):
        path = self.lab.root/"another-model"
        path.write_bytes(b"another content")
        new = dict(self.lab.file,id="new",mark=fetch.mark_of(path),bytes=path.stat().st_size,beside_on=[{"machine":"kind:Mac","processor":"gpu"}],**{"from":str(path)})
        for name in ("also","revision"): new.pop(name,None)
        self.book["files"]["new"] = self.book._marks[new["mark"]] = new
        self.book._locations["files","new"] = "files.jsonl:1"
        real = fetch.fetch
        self.lab.stack.enter_context(patch.object(fetch,"fetch",lambda f,*args,**kw: dict(file=path) if f["id"]=="new" else real(f,*args,**kw)))

    def test_a_new_file_that_never_starts_holds_up_nothing(self):
        # It is tried on two nights in four weeks. The file that the row had is measured as before, and its releases go on.
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        self.beside()
        launch, ran = run.launch, []
        def fail(place,doc,q,*args):
            ran.append((int(self.lab.now[8:10]),q["file"],q["release"]))
            if q["file"]!="new": return launch(place,doc,q,*args)
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
        with patch.object(run,"launch",fail), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            for day in range(2,20):
                if day==3: tags.append("0.32.6")
                self.lab.now = f"2026-12-{day:02}T12:00:00Z"
                week.main(["--results",str(self.root),"--page",str(self.lab.root/"page")])
        self.assertIn("0.32.6 is the standard",out.getvalue())
        self.assertEqual({2,3},{day for day,file,_ in ran if file=="new"})
        self.assertEqual({"0.32.5"},{tag for _,file,tag in ran if file=="new"})
        self.assertLessEqual(2,len({day for day,file,tag in ran if file!="new" and tag=="0.32.6"}))
        self.assertTrue(any(day>8 for day,file,_ in ran if file!="new"))

    def test_a_file_rests_on_when_the_standard_moves(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.5"))
        tags = self.publish()
        self.night(1)
        self.beside()
        launch, ran = run.launch, []
        def fail(place,doc,q,*args):
            ran.append((int(self.lab.now[8:10]),q["file"],q["release"]))
            if q["file"]!="new": return launch(place,doc,q,*args)
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
        with patch.object(run,"launch",fail):
            for day in range(2,12):
                if day==3: tags.append("0.32.6")
                self.nights_([day])
                self.reload()
        self.assertIn("0.32.6",(self.lab.root/"standards.jsonl").read_text())
        self.assertIn("0.32.6",{tag for day,_,tag in ran if day>5})
        self.assertEqual({2,3},{day for day,file,_ in ran if file=="new"})

    def test_room_is_made_for_a_file_beside_another_one(self):
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        self.beside()
        real, kept = nights.room, []
        def room(doc,a,clean=None):
            if clean: clean(1)
            return real(doc,a,clean)
        def make_room(missing,files,needed,named,answers):
            kept.append({f["id"] for f in needed})
            return []
        with patch.object(nights,"room",room), patch.object(fetch,"make_room",make_room): self.nights_([1])
        self.assertEqual(2,len(kept))       # for that file first, then for the sitting
        self.assertTrue(all(ids=={"new",self.lab.file["id"]} for ids in kept),kept)

    def test_a_new_file_that_cannot_be_had_holds_up_nothing(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        self.beside()
        real, launch, ran, gone = fetch.fetch, run.launch, [], [True]
        def get(f,*args,**kw):
            if f["id"]=="new" and gone[0]: raise ValueError("404")
            return real(f,*args,**kw)
        def note(place,doc,q,*args):
            ran.append((int(self.lab.now[8:10]),q["file"],q["release"]))
            return launch(place,doc,q,*args)
        def nights_(days):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                for day in days:
                    self.lab.now = f"2026-12-{day:02}T12:00:00Z"
                    week.main(["--results",str(self.root),"--page",str(self.lab.root/"page")])
            return out.getvalue()
        with patch.object(fetch,"fetch",get), patch.object(run,"launch",note):
            self.assertIn("cannot be had",nights_([2]))
            self.assertEqual([],ran)        # the file that the row had was measured yesterday
            tags.append("0.32.6")
            self.assertIn("0.32.6 is the standard",nights_(range(3,12)))
            self.assertFalse([x for x in ran if x[1]=="new"])
            # An order of an earlier night whose file is gone by now: the row is planned again without it.
            gone[0] = False
            with patch.object(run,"launch",lambda place,doc,q,*args: (_ for _ in ()).throw(ValueError("stopped"))): nights_([12])
            gone[0] = True
            ran.clear()
            nights_(range(13,22))
        self.assertTrue([x for x in ran if x[1]!="new"])

    def nights_(self, days, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            for day in days:
                self.lab.now = f"2026-12-{day:02}T12:00:00Z"
                week.main(["--results",str(self.root),"--page",str(self.lab.root/"page"),*args])
        return out.getvalue()

    def faster(self, place, doc, q, *args, launch=run.launch):
        """The file beside the other one decodes half again as fast."""
        def start(*cmd):
            done = self.lab.launch(*cmd)
            if q["file"]!="new": return done
            lines = done.out.decode().splitlines()
            for i,line in enumerate(lines):
                if line.startswith("{"):
                    d = json.loads(line)
                    d.update(decode_tps=150)
                    d["outside"]["end_ms"] = end = d["prompt_tokens"]+(d["reply_tokens"]-1)*1000/150+1
                    if "last_text_ms" in d["outside"]: d["outside"]["last_text_ms"] = end-1
                    lines[i] = json.dumps(d)
            return done._replace(out=("\n".join(lines)+"\n").encode())
        with patch.object(place,"start",start): return launch(place,doc,q,*args)

    def test_a_missing_program_hides_no_file_that_cannot_be_had(self):
        # One program of the row has no archive tonight and the file beside the others is gone: the other program still measures the file that was there.
        self.book["nights"]["test"] = rule()
        self.publish()
        self.night(1)
        self.beside()
        real, needed, launch, ran = fetch.fetch, releases.needed, run.launch, []
        def get(f,*args,**kw):
            if f["id"]=="new": raise ValueError("404")
            return real(f,*args,**kw)
        def archive(e,release,host):
            if release.startswith("0.33"): raise ValueError("no archive")
            return needed(e,release,host)
        def note(place,doc,q,*args):
            ran.append((int(self.lab.now[8:10]),q["file"],q["runtime"]))
            return launch(place,doc,q,*args)
        with patch.object(fetch,"fetch",get), patch.object(releases,"needed",archive), patch.object(run,"launch",note): self.nights_(range(2,8))
        self.assertEqual({(6,self.lab.file["id"],"mlx")},set(ran))

    def test_a_new_release_waits_for_no_file_beside_another_one(self):
        # Not even for the page's fastest: it may be gone between the first night of a comparison and the second.
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        self.beside()
        self.book["files"]["new"]["from"] = self.lab.file["from"]+"-new"       # the page names no file of this computer
        ran = []
        def note(place,doc,q,*args):
            ran.append((q["file"],q["release"]))
            return self.faster(place,doc,q,*args)
        with patch.object(run,"launch",note):
            self.nights_([2,3,4])
            self.assertIn(("new","0.32.5"),ran)
            tags.append("0.32.6")
            self.assertIn("0.32.6 is the standard",self.nights_([5,6,7]))
        self.assertNotIn(("new","0.32.6"),ran)

    def test_a_program_without_a_standard_when_another_one_moves(self):
        """Its next release is compared with the one that it had, also after another program of the row has a new standard."""
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.5"))
        tags = self.publish()
        self.nights_(range(1,7))
        tags.append("0.32.6")
        self.assertIn("mlx 0.32.6 is the standard",self.nights_([7,8]))
        self.reload()
        self.assertIn("mlx-swift 0.33.1 is the standard",self.nights_(range(9,13)))

    def test_only_the_file_beside_the_other_one_rests(self):
        # When the file that the row had gave no number either, neither of them is at fault.
        new, old = [("mlx",None,name) for name in ("new","old")]
        for good,left in (({"old"},[old]),(set(),[new,old]),({"new"},[new,old])):
            row = nights.Row(7,{new:0,old:0},guests={new})
            order = dict(id="w",cause=dict(row="row",old=False),
                         wanted=dict(rows=[dict(id=name,asked=dict(runtime="mlx",file=name,settings={})) for name in ("new","old")]))
            scores = {"s":dict(week="w",rows={name:dict(good=name in good) for name in ("new","old")})}
            with patch.object(nights,"build_of",return_value=None), patch.object(nights,"label",return_value="a row"), patch.object(nights,"evening",return_value=date(2026,12,1)):
                nights.without_idle({"row":row},[order],lambda o: "given_up",{},scores,date(2026,12,3),[])
            self.assertEqual(left,list(row.cells),good)

    def test_a_night_too_short_for_two_files(self):
        # The row fits alone. The file beside it does not take its place for good.
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        self.beside()
        launch, ran = run.launch, []
        def slow(place,doc,q,*args):
            ran.append((int(self.lab.now[8:10]),q["file"]))
            def start(*cmd):
                self.lab.now = (self.lab.clock()+timedelta(seconds=1200)).isoformat()
                return self.lab.launch(*cmd)
            with patch.object(place,"start",start): return launch(place,doc,q,*args)
        with patch.object(run,"launch",slow): said = self.nights_(range(1,15),"--until","14:00")
        self.assertIn("measured without them",said)
        self.assertTrue([day for day,file in ran if day>7 and file!="new"],ran)

    def test_a_slow_file_that_the_end_of_the_night_cut_off(self):
        # Its order stays open and would fit no night any more. The file that the row had is measured, and its releases go on.
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        self.beside()
        class Cut(BaseException): pass
        call, launch, end, ran = week.call, run.launch, [None], []
        def limited(file,*args,**kw):
            if "--plan" not in args: return call(file,*args,**kw)
            end[0] = self.lab.clock()+timedelta(seconds=kw["timeout"])
            try: return call(file,*args,**kw)
            except Cut: raise week.TimeLimit("run.py stopped at the time limit") from None
        def slow(place,doc,q,*args):
            ran.append((int(self.lab.now[8:10]),q["file"]))
            def start(*cmd):
                then = self.lab.clock()+timedelta(seconds=3000 if q["file"]=="new" else 300)
                self.lab.now = min(then,end[0]).isoformat()
                if then>end[0]: raise Cut
                return self.lab.launch(*cmd)
            with patch.object(place,"start",start): return launch(place,doc,q,*args)
        with patch.object(week,"call",limited), patch.object(run,"launch",slow):
            self.nights_([2,3,4,5,6],"--until","14:00")
            self.assertIn((2,"new"),ran)
            tags.append("0.32.6")
            said = self.nights_(range(7,13),"--until","14:00")
        self.assertTrue([day for day,file in ran if day>2 and file!="new"],ran)
        self.assertIn("0.32.6 is the standard",said)
        self.assertFalse([day for day,file in ran if day>3 and file=="new"],ran)

    def test_an_order_whose_other_file_cannot_even_be_listed(self):
        # The sitting stopped halfway and then the repository went away: the row is planned again the same night.
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        self.beside()
        launch, needed, real, ran, gone = run.launch, fetch.needed, fetch.fetch, [], [False]
        def lost(get):
            def got(f,*args,**kw):
                if f["id"]=="new" and gone[0]: raise ValueError("404 repository")
                return get(f,*args,**kw)
            return got
        def go(place,doc,q,*args):
            ran.append(q["file"])
            if q["file"]!="new": return launch(place,doc,q,*args)
            with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
        with patch.object(run,"launch",go), patch.object(fetch,"needed",lost(needed)), patch.object(fetch,"fetch",lost(real)):
            self.nights_([1])
            self.assertIn("new",ran)
            gone[0] = True
            ran.clear()
            self.assertIn("cannot be had",self.nights_([2]))
            self.nights_([3,4,5,6,7,8])
        self.assertTrue(ran)
        self.assertNotIn("new",ran)

    def test_a_release_does_not_wait_for_a_file_that_cannot_be_planned(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        self.beside()
        self.book["files"]["new"]["from"] = str(self.lab.root/"not-there")
        tags.append("0.32.6")
        self.assertIn("0.32.6 is the standard",self.nights_(range(2,9)))

    def test_room_for_one_of_two_files(self):
        # Without room for both, the file that the row had gets it.
        new, old = [("mlx",None,name) for name in ("new","old")]
        w = dict(rows=[dict(asked=dict(runtime="mlx",file=name,file_mark=None,settings={})) for name in ("new","old")],
                 lines=dict(files={name:dict(id=name) for name in ("new","old")}))
        row, waiting, got = nights.Row(7,{new:0,old:0},guests={new}), [], []
        def room(doc,a,clean):
            # What the programs keep on the disk counts too, and files that no row needs may go for it.
            self.assertEqual((["new","old"],"clean"),(sorted(r["asked"]["file"] for r in doc["rows"]),clean))
            if len(doc["lines"]["files"])>1: raise ValueError("no room")
        with patch.object(nights,"room",room), patch.object(week,"machine"), patch.object(nights,"build_of",return_value=None), \
                patch.object(fetch,"fetch",got.append):
            self.assertTrue(nights.without_absent(row,w,SimpleNamespace(on=None),waiting,"clean"))
        self.assertEqual(([old],[],"new"),(list(row.cells),got,waiting[0]["what"]))

    def test_two_files_that_both_go_first(self):
        # Only a file beside another one makes a measured row new again.
        cells = {("mlx",None,name):0 for name in ("a","b")}
        latest = {("row","mlx",None):1,("row","mlx",None,"a"):1}
        self.assertFalse(nights.came("row",nights.Row(7,cells),latest))
        self.assertEqual({("mlx",None)},nights.came("row",nights.Row(7,cells,guests={("mlx",None,"b")}),latest))

    def test_the_rest_of_a_stopped_sitting_with_two_files(self):
        # Files in turns are one comparison, as two runtimes are: it is measured again as a whole, once.
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        self.night(1)
        self.beside()
        launch, ran = run.launch, []
        def once(bad):
            def fail(place,doc,q,*args):
                ran.append(q["file"])
                if not bad or q["file"]!="new": return launch(place,doc,q,*args)
                with patch.object(place,"start",lambda *cmd: self.lab.launch(*cmd)._replace(exit=1)): return launch(place,doc,q,*args)
            return patch.object(run,"launch",fail)
        with once(True): self.night(2,error=True)
        self.assertEqual({"new",self.lab.file["id"]},set(ran))
        ran.clear()
        with once(False): self.night(3)
        self.assertEqual({"new":3,self.lab.file["id"]:3},{f:ran.count(f) for f in set(ran)})
        self.assertFalse(self.night(4))

    def test_a_file_that_came_to_a_measured_row(self):
        # It waits for no age, and runs in turns with the file that the row had. The night after, nothing is due.
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        self.night(1)
        self.assertFalse(self.night(2))
        old = self.lab.file
        self.beside()
        doc, = self.night(3)
        self.assertEqual({"new",old["id"]},{r["asked"]["file"] for r in doc["rows"]})
        self.assertFalse(self.night(4))

    def test_a_new_release_and_a_new_model_get_their_turn(self):
        # After the first night neither waits until every row of a long list was measured once.
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.book["nights"]["rest"] = dict(rule(runtime="mlx",task=LONG),id="rest",trial=False)
        for table,line in (("models",dict(self.book["models"][MODEL],id="new")),("files",dict(self.lab.file,id="new/file",model="new")),
                           ("nights",dict(rule(runtime="mlx",model="new",task=[CHAT,LONG]),id="new-new-mac",trial=False))):
            self.book[table][line["id"]] = line
            self.book._locations[table,line["id"]] = f"{table}.jsonl:1"
        self.night(2,"--dry-run")
        self.assertIn(f"First: {MODEL} gpu {CHAT} 4 bit mlx 0.32.5 to 0.32.6, new gpu {CHAT} 4 bit, new gpu {LONG} 4 bit\n",self.said)
        self.assertIn("3 new, 1 trial",self.said)
        self.book["nights"]["other"] = dict(rule(runtime="mlx",model="new",task=CHAT,bits=["4"]),id="other")      # its comparison needs a first run
        self.night(2,"--dry-run")
        self.assertIn(f"mlx 0.32.5 to 0.32.6, new gpu {CHAT} 4 bit, new gpu {LONG} 4 bit",self.said)

    def test_given_up_releases_the_next_trial(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        with self.broken("0.32.6",CHAT):
            for day in (3,4): self.night(day,error=True)
        tags.append("0.32.7")
        doc, = self.night(5)
        self.assertIn(("mlx","0.32.7"),self.tags(doc))

    def estimates(self,room=None,every=1):
        """The launches give only an estimate of their speeds, or one launch in so many does. With room its two ends are known, so far apart."""
        measure,launches = run.measure,[]
        def estimate(*args,**kw):
            result = measure(*args,**kw)
            launches.append(1)
            for p in result["passes"]:
                p["values"]["memory_mb"] = dict(v=100,how="timed")
                if len(launches)%every: continue
                for m in ("decode_tps","prefill_tps"):
                    v = p["values"][m]
                    v.update(how="estimate",**(dict(low=v["v"],high=v["v"]*room) if room else {}))
            return result
        return patch.object(run,"measure",estimate)

    def test_trial_replaces_a_night_without_speeds(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        first, = self.night(2)
        with self.estimates(): self.night(3)
        self.assertIn("missing numbers",self.said)
        tags.append("0.32.7")
        again, = self.night(4)
        self.assertEqual(self.tags(first),self.tags(again))
        self.assertIn("0.32.6 is the standard",self.said)

    def two_nights_of_estimates(self,**kw):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with self.estimates(**kw): return [self.night(day,error=None) and self.said for day in (2,3)]

    def test_an_estimate_between_two_near_ends_is_compared(self):
        """Where one launch in three is such an estimate, a night would otherwise hold too few timed launches of each release."""
        for said in self.two_nights_of_estimates(room=1.04,every=3): self.assertNotIn("missing numbers",said)
        self.assertIn("0.32.6 is the standard",said)

    def test_an_estimate_cannot_hide_a_loss(self):
        """Both releases look alike. The older one can be 4 percent faster than that and the newer one 4 percent slower."""
        launch,measure,now = run.launch,run.measure,[None]
        def begin(place,doc,q,*args):
            now[0] = q["release"]
            return launch(place,doc,q,*args)
        def estimate(*args,**kw):
            result = measure(*args,**kw)
            for p in result["passes"]:
                p["values"]["memory_mb"] = dict(v=100,how="timed")
                for v in (p["values"][m] for m in ("decode_tps","prefill_tps")):
                    v.update(how="estimate",**(dict(low=v["v"]/1.04,high=v["v"]) if now[0]=="0.32.6" else dict(low=v["v"],high=v["v"]*1.04)))
            return result
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with patch.object(run,"launch",begin),patch.object(run,"measure",estimate):
            for day in (2,3): self.night(day,error=None)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("an estimate can hide a loss",self.said)

    def test_an_estimate_between_two_far_ends_is_not(self):
        for said in self.two_nights_of_estimates(room=1.06): self.assertIn("missing numbers",said)
        self.assertNotIn("is the standard",said)

    def test_missing_numbers_name_the_release_that_was_not_timed(self):
        said,_ = self.two_nights_of_estimates()
        self.assertRegex(said,"missing numbers on .*, only an estimate of a speed from 0.32.5 and 0.32.6")

    def with_reply_wait(self):
        delay = dict(machine="kind:Mac",setting="reply_wait",value=.2)
        return patch.dict(self.book["platforms"], {read_lists.key_of("platforms",delay):delay})

    def test_refresh_after_a_reply_wait(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        with self.with_reply_wait():
            self.assertEqual(len(self.night(1)),2)
            self.assertFalse(self.night(2))
        again = self.night(2)
        self.assertEqual({doc["rows"][0]["asked"]["task"] for doc in again},{CHAT,LONG})
        self.assertFalse(any("reply_wait" in doc for doc in again))
        self.assertFalse(self.night(3))

    def test_an_open_comparison_keeps_both_releases_without_the_pause(self):
        ask = "--runtime","mlx","--task",CHAT,"--processor","gpu"
        tags = self.publish()
        with self.with_reply_wait():
            old, = self.night(1,*ask)
            tags.append("0.32.6")
            self.night(2,*ask,"--until","12:01",error=True)          # too late for it today: the order waits
            self.assertEqual(self.answer["orders"]["open"],1)
        new, = self.night(3,*ask)
        self.assertEqual((old.get("reply_wait"),new.get("reply_wait")),(.2,None))
        self.assertEqual(set(self.tags(new)),{("mlx","0.32.5"),("mlx","0.32.6")})
        self.assertEqual(self.answer["orders"]["open"],0)

    def test_trial_after_a_reply_wait(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with self.with_reply_wait():
            waited, = self.night(2)
        self.assertEqual(waited["reply_wait"], .2)
        self.assertIn("one more run",self.said)
        for day in (3,4):
            again, = self.night(day)
            self.assertNotIn("reply_wait",again)
            self.assertEqual(self.tags(again),self.tags(waited))
            self.assertEqual("0.32.6 is the standard" in self.said,day==4)

    def test_an_open_trial_of_the_list_keeps_both_releases_without_the_pause(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        with self.with_reply_wait():
            self.night(1)
            tags.append("0.32.6")
            old, = self.night(2)
        shutil.rmtree(self.root/old["sitting"])      # its launches are owed again
        new = self.night(3)
        self.assertEqual([doc["week"] for doc in new if len({t for _,t in self.tags(doc)})==2],[old["week"]])
        self.assertFalse(any("reply_wait" in doc for doc in new))

    def test_a_trial_counts_only_nights_that_start_the_same_way(self):
        before = dict(machine="kind:Mac",setting="start_before",value="same")
        for name,change in (("wait",self.with_reply_wait),("start",lambda: patch.dict(self.book["platforms"],{read_lists.key_of("platforms",before):before}))):
            with self.subTest(name):
                self.setUp()
                self.book["nights"]["test"] = rule(runtime="mlx")
                tags = self.publish()
                self.night(1)
                tags.append("0.32.6")
                self.night(2)
                with change():
                    for day,judged in ((3,False),(4,True)):
                        self.night(day)
                        self.assertEqual("0.32.6 is the standard" in self.said,judged)

    def test_a_finished_run_is_sent_after_the_lists_drop_its_pause(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.publish()
        with self.with_reply_wait(): first, = self.night(1)
        self.lab.now = "2026-12-02T12:00:00Z"
        night = dict(new=[],ready=[],finished=set(),end=self.lab.clock()+timedelta(minutes=400))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            week.main(["--results",str(self.root),"--page",str(self.lab.root/"page")],night)
        waits = [json.loads((f/"plan.json").read_text()).get("reply_wait") for f,_ in night["ready"]]
        self.assertEqual(sorted(waits,key=str),[.2,None])
        self.assertIn(first["sitting"],[f.name for f,_ in night["ready"]])

    def test_a_release_out_on_the_day_that_the_pause_goes_is_compared(self):
        ask = "--runtime","mlx","--task",CHAT,"--processor","gpu"
        for args in ((),ask):
            with self.subTest(args):
                self.setUp()
                self.book["nights"]["test"] = rule(runtime="mlx")
                tags = self.publish()
                with self.with_reply_wait(): self.night(1,*args)
                tags.append("0.32.6")
                docs = [*self.night(2,*args),*self.night(3,*args)]          # the nightly list measures the row anew first
                self.assertIn({("mlx","0.32.5"),("mlx","0.32.6")},[set(self.tags(doc)) for doc in docs])
                self.assertFalse(any("reply_wait" in doc for doc in docs))

    def test_the_last_release_with_the_pause_is_the_one_to_compare_with(self):
        ask = "--runtime","mlx","--task",CHAT,"--processor","gpu"
        tags = self.publish()
        with self.with_reply_wait():
            self.night(1,*ask)
            for day,tag in enumerate(("0.32.6","0.32.7","0.32.8"),2):
                tags.append(tag)
                self.night(day,*ask)
        tags.append("0.32.9")
        doc, = self.night(5,*ask)
        self.assertEqual(set(self.tags(doc)),{("mlx","0.32.8"),("mlx","0.32.9")})

    def owed_order(self, before, after):
        """An order is made under one list and measured under another. It keeps its place and starts as the second list asks."""
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        with before: first, = self.night(1)
        shutil.rmtree(self.root/first["sitting"])      # its launches are owed again
        with after: again, = self.night(2)
        self.assertEqual((again["week"],self.tags(again)),(first["week"],self.tags(first)))
        with after: self.assertFalse(self.night(3))
        return first,again

    def test_an_open_order_loses_a_pause_that_the_lists_dropped(self):
        first,again = self.owed_order(self.with_reply_wait(),nullcontext())
        self.assertEqual((first.get("reply_wait"),again.get("reply_wait")),(.2,None))

    def test_an_open_order_takes_a_setting_that_it_never_had(self):
        before = dict(machine="kind:Mac",setting="start_before",value="same")
        first,again = self.owed_order(nullcontext(),patch.dict(self.book["platforms"],{read_lists.key_of("platforms",before):before}))
        self.assertEqual((first.get("start_before"),again.get("start_before")),(None,"same"))

    def test_an_open_order_with_another_setting_is_made_anew(self):
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        first, = self.night(1)
        shutil.rmtree(self.root/first["sitting"])
        self.book["nights"]["test"]["set"] = dict(environment=dict(MLX_TEST="1"))
        again, = self.night(2)
        self.assertEqual([r["asked"]["settings"].get("MLX_TEST") for doc in (first,again) for r in doc["rows"]],[None,"1"])
        self.assertNotEqual(again["week"],first["week"])
        self.assertFalse(self.night(3))

    def test_half_an_order_from_before_a_change_is_measured_in_full(self):
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        with self.with_reply_wait():
            with patch.object(self.lab,"launch",side_effect=self.lab.launch) as launch: first, = self.night(1)
        events = self.root/first["sitting"]/"events.jsonl"
        kept = [e for e in map(json.loads,events.read_text().splitlines()) if e.get("launch")!=first["rows"][0]["launches"][-1]["id"]]
        events.write_text("".join(json.dumps(e)+"\n" for e in kept))
        again, = self.night(2)
        self.assertEqual(again["week"],first["week"]); self.assertNotIn("reply_wait",again)
        self.assertEqual(len(again["rows"][0]["launches"]),3)
        self.assertFalse(self.night(3))

    def lose_the_last_launches(self, doc):
        """The last launch of each row never ended, as in a night that was cut off."""
        events, lost = self.root/doc["sitting"]/"events.jsonl", {r["launches"][-1]["id"] for r in doc["rows"]}
        events.write_text("".join(line+"\n" for line in events.read_text().splitlines() if json.loads(line).get("launch") not in lost))

    def test_a_trial_cut_off_before_and_after_a_change_goes_on(self):
        """What started the old way fills no place of the half night after it, and is no try of its own."""
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        with self.with_reply_wait():
            self.night(1)
            tags.append("0.32.6")
            doc, = [doc for doc in self.night(2) if len(set(self.tags(doc)))==2]
            self.lose_the_last_launches(doc)
        for doc in self.night(3): self.lose_the_last_launches(doc)
        for day in (4,5):
            self.night(day)
            self.assertFalse(self.answer["given_up"])
            self.assertEqual("0.32.6 is the standard" in self.said,day==5)

    def test_half_a_run_is_sent_once_its_order_is_complete(self):
        self.book["nights"]["test"] = rule(runtime="mlx",trial=False)
        self.publish()
        with self.with_reply_wait(): first, = self.night(1)
        self.lose_the_last_launches(first)
        for day,minutes,sent in ((2,1,False),(3,400,True)):        # the first of these nights has no room for the order
            self.lab.now = f"2026-12-{day:02}T12:00:00Z"
            night = dict(new=[],ready=[],finished=set(),end=self.lab.clock()+timedelta(minutes=minutes))
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                week.main(["--results",str(self.root),"--page",str(self.lab.root/"page")],night)
            self.assertEqual(first["sitting"] in [f.name for f,_ in night["ready"]],sent)

    def test_trial_gives_up_after_two_nights_without_speeds(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with self.estimates():
            self.night(2)
            self.assertFalse(self.night(2))
            self.night(3,error=True)
        self.assertIn("missing numbers",self.answer["given_up"][0]["why"])
        self.assertFalse(self.night(4,error=True))
        tags.append("0.32.7")
        doc, = self.night(5)
        self.assertIn(("mlx","0.32.7"),self.tags(doc))

    def test_trial_gives_up_before_every_row_had_its_turn(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        cost = week.cost
        with patch.object(week,"cost",lambda w,r,*args: 9999 if r["asked"]["task"]==LONG else cost(w,r,*args)):
            with self.estimates():
                for day in (2,3):
                    doc, = self.night(day,"--until","13:06",error=True)
                    self.assertEqual({CHAT},{r["asked"]["task"] for r in doc["rows"]})
                    self.assertIn("fits no night",self.said)
        self.night(4,error=True)
        why, = (x["why"] for x in self.answer["given_up"])
        self.assertIn("missing numbers",why)
        self.assertIn(LONG,why)

    def test_unmatched_page_parts(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        self.night(1)
        self.night(2)
        page = self.lab.root/"page"
        for day,name in ((3,"view.json"),(4,"watch.json")):
            (page/".next-make.outputs").write_text("x")
            path = page/name
            doc = week.read(path)
            if name=="watch.json": del doc["pairs"][0]["old"]
            else: doc["numbers"].clear()
            path.write_text(json.dumps(doc))
            with self.subTest(name=name):
                self.night(day)
                self.assertIn("damaged",self.said)
                self.assertTrue(any(week.read(p/name)==doc for p in page.parent.glob("page-damaged-*")))
                self.assertTrue(week.page(page)[1]["pairs"])
                self.reload()

    def test_a_cut_page_stops_no_night(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        pages = {name:(self.lab.root/"page"/name).read_text() for name in ("watch.json","view.json")}
        for name,text in pages.items():
            short = json.loads(text)
            short.pop("again" if name=="watch.json" else "rows")
            for cut in (text[:40],"{}","[]",json.dumps(short)):
                (self.lab.root/"page"/name).write_text(cut)
                with self.subTest(name=name,cut=cut[:9]): self.assertIn("1 trial",(self.night(3,"--dry-run",error=True),self.said)[1])
        self.assertTrue(self.night(3))
        self.assertIn("0.32.6 is the standard",self.said)

    def test_a_cut_page_is_kept_beside_the_new_one(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.night(1)
        page = self.lab.root/"page"
        (page/".next-make.outputs").write_text("x")
        self.night(2)
        self.assertFalse(list(page.parent.glob("page-damaged-*")))
        (page/"watch.json").write_text("{")
        self.night(9)
        old, = page.parent.glob("page-damaged-*")
        self.assertEqual((old/"watch.json").read_text(),"{")
        self.assertTrue(week.read(page/"watch.json"))
        self.assertIn("damaged",self.said)

    def test_a_copied_page_is_kept_beside_the_new_one(self):
        """make.py knows its files by more than their content, so it refuses a copy of them. The night then makes the page anew and measures.
        Any other folder that make.py refuses is somebody's own, and stays."""
        refused = "output: folders.json changed since .next-make.outputs was written. --out must be a folder of its own"
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.night(1)
        page = self.lab.root/"page"
        (page/".next-make.outputs").write_text("x")
        (page/"note").write_text("old")
        said = refused
        def once(file,*args,**kw):
            if file.name=="make.py" and (page/"note").exists(): raise ValueError(said)
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"call",once):
            beside = page.with_name(".next-make-page.before")
            for day,said in ((2,"output: unexpected 'note'. --out must be a folder of its own"),
                             (3,f"output: cannot recover {page} because {beside} is incomplete because folders.json changed since .next-make.outputs was written.")):
                with self.subTest(said=said):
                    self.night(day,error=True)
                    self.assertFalse(list(page.parent.glob("page-damaged-*")))
                    self.assertTrue((page/"note").exists())
            said = refused
            self.night(9)
        old, = page.parent.glob("page-damaged-*")
        self.assertEqual((old/"note").read_text(),"old")
        self.assertTrue(week.read(page/"watch.json"))
        self.assertIn("perhaps a copy",self.said)

    def test_a_log_that_is_a_link(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.night(1)
        log, other = self.root/"orders"/"answers.txt", self.lab.root/"own.txt"
        for link in (os.symlink,os.link):
            other.write_text("mine")
            log.unlink()
            link(other,log)
            self.night(2,error=True)
            self.assertEqual(other.read_text(),"mine")
            self.assertIn("is a link",self.said)

    def test_a_slow_night_whose_page_failed(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        launch = run.launch
        def slow(place,doc,q,*args):
            def start(*cmd):
                result = self.lab.launch(*cmd)
                return result._replace(out=result.out.replace(b'"decode_tps": 100',b'"decode_tps": 27'))
            if q["release"]!="0.32.6": return launch(place,doc,q,*args)
            with patch.object(place,"start",start): return launch(place,doc,q,*args)
        def no_page(file,*args,**kw):
            if file.name=="make.py": raise ValueError("the page failed")
            return self.lab.call(file,*args,**kw)
        with patch.object(run,"launch",slow), patch.object(week,"call",no_page): self.assertTrue(self.night(3,error=True))
        self.night(4)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("slower on",self.said)

    def test_two_whole_trial_nights(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        self.night(1)
        with self.broken("0.32.5",LONG):
            for day in (2,3):
                plans = self.night(day,error=True)
                self.assertEqual({CHAT,LONG},{w["rows"][0]["asked"]["task"] for w in plans if len(w["rows"])==2})
                self.assertNotIn("is the standard",self.said)
        for day in (10,11):
            plans = self.night(day)
            # Short chat passed twice. Only its ordinary refresh is due on the tenth.
            self.assertEqual([LONG],[w["rows"][0]["asked"]["task"] for w in plans if len(w["rows"])==2])
            self.assertEqual([CHAT] if day==10 else [],[w["rows"][0]["asked"]["task"] for w in plans if len(w["rows"])==1])
            self.assertEqual(day==11,"0.32.5 is the standard" in self.said)

    def test_files_beside_the_notes_of_a_night(self):
        store, order, others = self.root/"orders", week.order, []
        self.night(1)
        queue, = store.glob("next-*")
        def reserve(*args):
            o = order(*args)
            others.append(store/(o["made"].replace(":","")+"-"+o["id"]+".part"))
            others[-1].write_text("keep")
            return o
        others.append(queue.with_suffix(".part"))
        others[0].write_text("keep")
        with patch.object(week,"order",reserve): self.assertTrue(self.night(30))
        self.assertLess(1,len(others))
        self.assertEqual(["keep"]*len(others),[p.read_text() for p in others])

    def test_notes_that_somebody_else_wrote(self):
        self.night(1)
        theirs = self.lab.root/"theirs"
        queue, = (self.root/"orders").glob("next-*")
        for file,text in ((self.root/"orders/lock","keep"),(self.root/"orders/lock",None),(queue,None)):
            with self.subTest(file=file.name,link=text is None):
                before = file.read_bytes()
                file.unlink()
                theirs.write_text(text or '{"queue": []}')
                if text: file.write_text(text)
                else: file.symlink_to(theirs)
                if file==queue:
                    self.assertTrue(self.night(15))
                    self.assertIn(str(queue),self.said)
                else:
                    self.assertFalse(self.night(30,error=True))
                    self.assertIn("Move it away",self.said)
                self.assertEqual(text or '{"queue": []}',file.read_text())
                self.assertEqual(text is None,file.is_symlink())
                file.unlink()
                file.write_bytes(before)
        self.assertTrue(self.night(30))

    def test_cut_lock(self):
        lock = self.root/"orders/lock"
        lock.parent.mkdir(parents=True)
        for text,ours in ((" wee",True),(" week ",True),(" week 23",True),(" week mine",False),("week",False)):
            with self.subTest(text=text):
                lock.write_text(text)
                with week.ExitStack() as stack:
                    if ours:
                        week.lock(stack,lock)
                        self.assertEqual(f" week {os.getpid()}",lock.read_text())
                    else:
                        with self.assertRaisesRegex(ValueError,"holds something else"): week.lock(stack,lock)
                        self.assertEqual(text,lock.read_text())

    def test_bad_queue_or_window(self):
        self.night(1)
        queue, = (self.root/"orders").glob("next-*")
        for day,state in ((8,dict(queue=[["row"]])),(15,dict(windows={str(date(2026,12,15).toordinal()):dict(late=[])}))):
            with self.subTest(state=state):
                queue.write_text(json.dumps(state))
                self.assertTrue(self.night(day))
                self.assertEqual(self.said.count(str(queue)),1)
                self.assertEqual(week.read(queue),state)

    def test_bad_saved_trial(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        self.night(1)
        self.night(2)
        path = next(p for p in (self.root/"orders").glob("*.json") if week.read(p)["cause"]["old"])
        order = week.read(path)
        del order["wanted"]["lines"]["runtimes"]
        path.write_text(json.dumps(order))
        self.assertTrue(self.night(3,error=True))
        self.assertEqual(len(self.answer["errors"]),1)
        self.assertIn(str(path),self.answer["errors"][0])
        self.assertEqual(order,week.read(path))

    def test_a_cut_queue_stops_no_night(self):
        self.night(1)
        queue, = (self.root/"orders").glob("next-*")
        for text in ("",'{"queue": [['):
            queue.write_text(text)
            self.assertTrue(self.night(30 if text else 15))
            self.assertIn("was cut",self.said)
            self.assertTrue(week.read(queue))

    def test_a_silent_publisher_of_a_new_program(self):
        # The programs of a row are measured beside each other, so the row waits for the release of each, and says so.
        request = self.lab.request
        def silent(url,**kw):
            if "mlx-swift" in url: raise OSError("no answer")
            return request(url,**kw)
        with patch.object(releases,"request",silent): self.assertFalse(self.night(1,error=True))
        self.assertIn("mlx-swift: no answer. No release of it is known here yet, so its rows wait",self.said)
        doc, = self.night(2)
        self.assertEqual(2,len(self.tags(doc)))

    def test_an_end_after_midnight(self):
        for start,until,measured in (("23:30","05:00",True),("06:00","05:00",False)):
            self.lab.now = f"2026-12-03T{start}:00Z"
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                week.main(["--results",str(self.root/until/start),"--page",str(self.lab.root/"page"),"--until",until])
            self.assertEqual(measured,bool(json.loads(out.getvalue().splitlines()[-1])["measured"]),start)

    def test_rules_and_two_machines(self):
        self.book["nights"] = dict(a=rule(runtime="mlx"), b=dict(rule("Mac16,9",runtime=SWIFT),days=3))
        for machine, days, count in (("Mac16,9",3,2),("Mac17,14",7,1)):
            facts = dict(machine=machine)
            _, rules = nights.here(self.book,facts,MAC)
            tags = {name:{"v1":None} for name in nights.programs(self.book,rules,MAC)}
            row, = nights.table(self.book,facts,MAC,rules,tags,[]).values()
            self.assertEqual((days,count),(row.days,len(row.cells)))
        self.book["nights"]["b"]["trial"] = False
        self.night(4,"--dry-run",error=True)
        self.assertIn("no trial row",self.said)

    def test_a_program_that_cannot_be_built_here(self):
        with patch.object(releases,"cannot_build",return_value="Xcode 27 is not here"):
            doc, = self.night(6,error=True)
            self.assertEqual([("mlx","0.32.5")],self.tags(doc))
            self.assertIn("Xcode 27 is not here",self.said)
            self.assertIn("pack mlx-swift",self.said)
            self.assertIn("take FILE.tar.gz --sha256",self.said)

    def test_newer_swift_not_built_here(self):
        self.lab.fetch("0.33.0")
        self.book["nights"]["test"] = rule(task=[CHAT,LONG,test_source.NATIVE])
        with patch.object(releases,"tools",side_effect=ValueError("Install Xcode.")):
            self.night(24,"--dry-run")
            self.assertIn("pack mlx-swift 0.33.1",self.said)
            self.assertFalse(self.lab.commands)
            plans = self.night(24)
            self.assertIn("take FILE.tar.gz --sha256",self.said)
            self.assertEqual({CHAT,LONG,test_source.NATIVE},
                             {r["asked"]["task"] for doc in plans for r in doc["rows"] if r["asked"]["runtime"]==SWIFT})
            self.assertEqual({("mlx","0.33.0"),(SWIFT,"0.33.0")},{tag for doc in plans for tag in self.tags(doc)})
            self.assertFalse(self.answer["given_up"])
            self.assertFalse(releases.slot(self.lab.entry,"0.33.1",MAC).exists())

    def run_only(self,file,*args,**kw):
        if file.name=="run.py": return self.lab.call(file,*args,**kw)

    def test_one_long_wait(self):
        self.lab.stack.enter_context(patch.object(week,"call",self.run_only))
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        def wait(place,a):
            a.waited["busy_timeout"] = True
            return {}, []
        with patch.object(run,"wait_for",wait):
            for day in (1,8):
                self.assertEqual([run.WAIT,.5],[w["wait"] for w in self.night(day)])
        self.assertEqual([run.WAIT,run.WAIT],[w["wait"] for w in self.night(15)])

    def test_interrupted_wait(self):
        self.lab.stack.enter_context(patch.object(week,"call",self.run_only))
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        stopped, append = [], run.plan.append
        def wait(place,a):
            if stopped: return {}, []
            a.waited["busy_timeout"] = True
            raise KeyboardInterrupt
        def legacy(folder,event):
            if event.get("how")=="stopped":
                stopped.append(event)
                event = dict(event,busy_timeout=True)
            return append(folder,event)
        with patch.object(run,"wait_for",wait), patch.object(run.plan,"append",legacy):
            first, second = self.night(1,error=True)
        self.assertNotIn("busy_timeout",stopped[0])
        self.assertEqual(run.WAIT,second["wait"])

    def test_bad_build_in_a_retry(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        with self.broken("0.32.5",CHAT): self.night(1,error=True)
        path, = (self.root/"orders").glob("*.json")
        order = week.read(path)
        for build in ([], "missing"):
            order["wanted"]["rows"][0]["asked"]["settings"]["build"] = build
            path.write_text(json.dumps(order))
            with self.subTest(build=build):
                self.night(2,"--dry-run",error=True)
                self.assertIn("First:",self.said)
                self.assertIn(str(path),self.answer["errors"][0])

    def test_helper_replaced_before_retry(self):
        self.lab.stack.enter_context(patch.object(week,"call",self.run_only))
        self.book["nights"]["test"] = rule(runtime="mlx")
        with self.broken("0.32.5",CHAT):
            first = self.tried(self.night(1,error=True))
        old = self.lab.file
        self.book["files"]["other"] = dict(old,id="other")
        self.book._locations["files","other"] = "files.jsonl:2"
        old["helper"] = True
        with patch.object(fetch,"fetch",wraps=fetch.fetch) as get:
            new, = self.night(2,error=True)
        self.assertIn("helper",self.answer["given_up"][0]["why"])
        self.assertNotEqual(first["week"],new["week"])
        self.assertEqual({"other"},{c.args[0]["id"] for c in get.call_args_list})
        del old["helper"]
        self.assertFalse(self.night(3))

    def test_return_after_retry(self):
        self.lab.stack.enter_context(patch.object(week,"call",self.run_only))
        with patch.object(releases,"cannot_build",return_value="No Swift tools"), self.broken("0.32.5",CHAT):
            first = self.tried(self.night(1,error=True))
        self.book["nights"]["long"] = dict(rule(task=LONG),trial=False)
        plans = self.night(2)
        self.assertEqual(3,len(plans))
        retry, returned, other = plans
        self.assertEqual(first["week"],retry["week"])
        self.assertNotEqual(first["week"],returned["week"])
        self.assertEqual([("mlx","0.32.5")],self.tags(retry))
        self.assertEqual([(SWIFT,"0.33.0")],self.tags(returned))
        self.assertEqual(CHAT,returned["rows"][0]["asked"]["task"])
        self.assertEqual(LONG,other["rows"][0]["asked"]["task"])
        self.assertFalse(self.night(3))

    def test_check_after_a_retry_with_more_to_measure(self):
        with patch.object(releases,"cannot_build",return_value="No Swift tools"), self.broken("0.32.5",CHAT):
            first = self.tried(self.night(1,error=True))
        self.book["nights"]["long"] = dict(rule(task=LONG),trial=False)
        retry, = self.night(2,stop=True,error=True)
        self.assertEqual(first["week"],retry["week"])
        returned, other = self.night(3)
        self.assertEqual([(SWIFT,"0.33.0")],self.tags(returned))
        self.assertEqual(LONG,other["rows"][0]["asked"]["task"])

    def test_return_needs_time(self):
        def late(file,*args,**kw):
            if "--plan" in args: return self.one_per_window(file,*args,**kw)
        with patch.object(week,"call",self.run_only):
            with patch.object(releases,"cannot_build",return_value="No Swift tools"), self.broken("0.32.5",CHAT):
                first = self.tried(self.night(1,error=True))
            with patch.object(week,"call",late):
                retry, = self.night(2,"--until","13:06")
            self.assertEqual(first["week"],retry["week"])
            self.assertIn("1 wait for more time",self.said)
            returned, = self.night(3)
            self.assertEqual([(SWIFT,"0.33.0")],self.tags(returned))

    def overlapping(self):
        self.lab.stack.enter_context(patch.object(week,"call",self.run_only))
        with self.broken("0.32.5",CHAT):
            joint = self.tried(self.night(1,error=True))
            self.book["nights"]["test"] = rule(runtime="mlx")
            single = self.tried(self.night(2,error=True))
        self.assertNotEqual(joint["week"],single["week"])
        self.book["nights"]["test"] = rule()
        return joint, single

    def test_overlapping_retries(self):
        joint, _ = self.overlapping()
        plans = self.night(3)
        self.assertEqual([joint["week"]],[w["week"] for w in plans])
        self.assertEqual(2,len(self.tags(plans[0])))
        self.assertFalse(self.night(4))

    def test_joint_retry_after_single(self):
        _, single = self.overlapping()
        due = nights.due
        def reverse(*args):
            jobs, expected, late = due(*args)
            return jobs[::-1],expected,late
        with patch.object(nights,"due",reverse):
            first, rest = self.night(3)
        self.assertEqual(single["week"],first["week"])
        self.assertEqual([(SWIFT,"0.33.0")],self.tags(rest))
        self.assertFalse(self.night(4))

    def test_two_retries_of_one_row(self):
        self.lab.stack.enter_context(patch.object(week,"call",self.run_only))
        opened = []
        for day,name,tag in ((1,"mlx","0.32.5"),(2,SWIFT,"0.33.0")):
            self.book["nights"]["test"] = rule(runtime=name)
            with self.broken(tag,CHAT):
                first = self.tried(self.night(day,error=True))
            opened.append(first["week"])
        self.book["nights"]["test"] = rule()
        plans = self.night(3)
        self.assertEqual(opened,[w["week"] for w in plans])
        self.assertEqual([[("mlx","0.32.5")],[(SWIFT,"0.33.0")]],[self.tags(w) for w in plans])

    def test_first_trial_and_age(self):
        self.book["nights"]["old"] = dict(rule(task=LONG),trial=False)
        self.assertFalse(self.night(6,"--dry-run"))
        self.assertFalse(self.root.exists())
        self.assertIn("2 new",self.said)
        for doc in self.night(6):
            self.assertEqual([("mlx","0.32.5"),(SWIFT,"0.33.0")],self.tags(doc))
            self.assertEqual(1,len({r["group"] for r in doc["rows"]}))
        self.assertEqual(2,len(self.answer["measured"]))
        self.assertFalse(self.night(7))
        self.assertIn("70%",self.said)
        trial, = self.night(10)
        self.assertEqual([(SWIFT,"0.33.0"),(SWIFT,"0.33.1")],self.tags(trial))
        self.assertEqual(CHAT,trial["rows"][0]["asked"]["task"])
        again, chat, old = self.night(11)
        self.assertEqual(self.tags(trial),self.tags(again))
        self.assertIn(("mlx","0.32.5"),self.tags(chat))
        self.assertEqual(LONG,old["rows"][0]["asked"]["task"])
        self.assertEqual(2,len(old["rows"]))
        self.assertIn("0.33.1 is the standard",self.said)
        self.standards(week.read(self.lab.root/"standards.jsonl"))
        long, = [w for w in self.night(16) if w["rows"][0]["asked"]["task"]==LONG]
        self.assertIn((SWIFT,"0.33.1"),self.tags(long))

    def test_a_sitting_that_was_put_aside_comes_first(self):
        """The page waits for a second evening of it (tools/second_evening.py). Its order is open again, before a new release and the other rows."""
        self.book["nights"]["old"] = dict(rule(task=LONG),trial=False)
        long = next(w for w in self.night(6) if w["rows"][0]["asked"]["task"]==LONG)
        self.assertFalse(self.night(7))
        folder, = (p.parent for p in self.root.glob("*/plan.json") if week.read(p)["week"]==long["week"])
        aside = self.root.with_name("aside")
        aside.mkdir()
        folder.rename(aside/folder.name)
        first, *others = self.night(10)
        self.assertEqual((long["week"],self.tags(long)),(first["week"],self.tags(first)))
        self.assertEqual([[(SWIFT,"0.33.0"),(SWIFT,"0.33.1")]],[self.tags(w) for w in others])
        self.assertFalse((self.root/folder.name).exists())

    def test_a_comparison_of_two_releases_is_not_put_aside(self):
        """The next nights repeat it by themselves, as long as its first sitting is there."""
        standard, *_ = self.night(6)
        compared, = self.night(10)
        self.assertEqual([(SWIFT,"0.33.0"),(SWIFT,"0.33.1")],self.tags(compared))
        orders = self.root/"orders"
        for plan,day,moves in ((standard,6,True),(compared,10,False)):
            folder, = (p.parent for p in self.root.glob("*/plan.json") if week.read(p)["week"]==plan["week"])
            def asked(tonight): return second_evening.here(lambda *args,**kw: "the same",None,self.root,dict(set="a-week",sitting=folder.name),f"2026-12-{tonight:02}")
            self.assertEqual((None,folder if moves else None),(asked(day),asked(day+1)))
            away = orders.rename(self.root.with_name("orders-away"))
            self.assertIsNone(asked(day+1))      # nobody can say what it was for
            away.rename(orders)
        again, *_ = self.night(11)
        self.assertEqual(self.tags(compared),self.tags(again))
        order, = orders.glob(f"*-{compared['week']}.json")
        asked_for = json.loads(order.read_text())
        del asked_for["cause"]["row"]      # a comparison that a clock with its own options asked for has only the nights that it is asked again
        order.write_text(json.dumps(asked_for))
        self.assertEqual(folder,asked(11))

    def test_standard_per_place(self):
        self.book["runtimes"]["mlx"]["processors"]["cpu"] = []
        self.book["nights"]["test"] = rule(processor=["cpu","gpu"])
        gpu = dict(runtime="mlx",machine="kind:Mac",processor="gpu",program="mlx-lm",release="0.32.4")
        swift = dict(runtime="mlx",machine="Mac16,9",program=SWIFT,release="0.33.0")
        self.standards(gpu,swift)
        plans = self.night(10)
        tags = {w["rows"][0]["asked"]["processor"]:self.tags(w) for w in plans}
        self.assertEqual({"cpu":[("mlx","0.32.5")],"gpu":[("mlx","0.32.4"),(SWIFT,"0.33.0")]},tags)

    def test_bad_standard_leaves_other_places(self):
        self.book["runtimes"]["mlx"]["processors"]["cpu"] = []
        self.book["nights"]["cpu"] = dict(rule(processor="cpu"),trial=False)
        gpu = dict(runtime="mlx",machine="kind:Mac",processor="gpu",program="mlx-lm",release="0.32.5")
        self.standards(gpu,gpu)
        plans = self.night(6,error=True)
        self.assertIn("standards.jsonl:2: two standards",self.said)
        self.assertEqual({("cpu","mlx"),("gpu",SWIFT)},
                         {(q["processor"],q["runtime"]) for doc in plans for q in (r["asked"] for r in doc["rows"])})

    def test_missing_standard_release(self):
        self.standards(dict(runtime="mlx",machine="kind:Mac",program=SWIFT))
        plan, = self.night(6,error=True)
        self.assertIn("standards.jsonl:1: missing release",self.said)
        self.assertEqual([("mlx","0.32.5")],self.tags(plan))

    def test_incomplete_release_list(self):
        published = week.published
        def ask(entry,*args):
            if entry["id"]==SWIFT: raise ValueError("publisher unavailable")
            return published(entry,*args)
        with patch.object(week,"published",side_effect=ask), patch.object(fetch,"fetch",side_effect=AssertionError):
            self.assertFalse(self.night(6,error=True))
            self.assertIn("publisher unavailable",self.said)
        doc, = self.night(7)
        self.assertEqual(2,len(self.tags(doc)))

    def test_three_nights_short_of_space(self):
        self.book["runtimes"]["mlx"]["run"][1] = "{programs}/litert_lm_replies.py"
        disk = SimpleNamespace(free=6*10**9)
        def late(file,*args,**kw):
            if "--plan" in args: disk.free = 3_750_000_007
            return self.lab.call(file,*args,**kw)
        with patch.dict(os.environ,BENCH_KEEP_FREE="5"), patch.object(shutil,"disk_usage",return_value=disk):
            with patch.object(week,"call",late):
                self.assertFalse(self.night(1,error=True))
            self.assertFalse(self.lab.commands)
            self.assertEqual(self.answer["orders"]["open"],1)
            self.assertIn("1.25 GB",self.answer["waiting"][0]["why"])
            order, = map(week.read,(self.root/"orders").glob("*.json"))
            seat, = [p.parent for p in self.root.glob("*/plan.json")]
            self.assertEqual(["closed"],[json.loads(s)["what"] for s in (seat/"events.jsonl").read_text().splitlines()])
            self.book["nights"]["other"] = dict(rule(runtime=SWIFT,task=LONG),trial=False)
            other, = self.night(2,error=True)
            self.assertEqual(LONG,other["rows"][0]["asked"]["task"])
            waiting, = self.answer["waiting"]
            self.assertIn(CHAT,waiting["what"])
            self.assertIn("1.25 GB",waiting["why"])
            self.assertEqual(len(self.lab.commands),len(other["rows"][0]["launches"]))
            self.assertEqual(self.answer["orders"]["open"],1)
            self.assertEqual(0,week.plan.owed(order["wanted"],[seat])["g1"]["tries"])
            self.assertEqual(2,len(week.plan.again(order["wanted"],[seat])["rows"]))
            disk.free = 6*10**9
            done, = self.night(3)
            self.assertEqual(order["id"],done["week"])
            self.assertEqual([("mlx","0.32.5"),(SWIFT,"0.33.0")],self.tags(done))
            self.assertEqual(1,self.answer["orders"]["done"])

    def test_disk_fills_after_a_launch(self):
        self.book["runtimes"][SWIFT]["run"].append("{programs}/litert_lm_replies.py")
        disk = SimpleNamespace(free=6*10**9)
        def first(*args):
            disk.free = 4*10**9
            return self.lab.launch(*args)
        with patch.dict(os.environ,BENCH_KEEP_FREE="5"), patch.object(shutil,"disk_usage",return_value=disk), \
                patch.object(run.Here,"start",side_effect=first):
            self.night(1,error=True)
        self.assertEqual(1,len(self.lab.commands))
        order, = map(week.read,(self.root/"orders").glob("*.json"))
        seat, = [p.parent for p in self.root.glob("*/plan.json")]
        self.assertEqual("stopped",week.plan.state(seat)["closed"])
        debt = week.plan.owed(order["wanted"],[seat],tries=1)["g1"]
        self.assertEqual(("owed",0),(debt["state"],debt["tries"]))
        self.assertEqual(2,len(week.plan.again(order["wanted"],[seat],tries=1)["rows"]))
        retry, = self.night(2)
        self.assertEqual(order["id"],retry["week"])
        self.assertEqual(2,len(self.tags(retry)))

    def test_no_order_until_room(self):
        self.book["runtimes"]["mlx"]["run"][1] = "{programs}/litert_lm_replies.py"
        with patch.dict(os.environ,BENCH_KEEP_FREE="5"), patch.object(shutil,"disk_usage",return_value=SimpleNamespace(free=4_000_000_007)):
            self.assertFalse(self.night(1,error=True))
            self.assertIn("1 GB",self.answer["waiting"][0]["why"])
            self.assertFalse(list((self.root/"orders").glob("*.json")))
            self.assertFalse(self.lab.commands)
        doc, = self.night(2)
        self.assertEqual(2,len(self.tags(doc)))

    def test_cleanup_in_the_nightly_list(self):
        source = "https://example.org/older"
        self.book["files"]["older"] = dict(id="older",model="other",kind="mlx",bytes=3,**{"from":source})
        slot = fetch._slot(source,"main")
        with fetch._lock(slot):
            slot.mkdir(parents=True)
            path = slot/"older"
            path.write_bytes(b"old")
            fetch._remember(path,fetch._stamp(path))
        before = inventory(slot)
        def disk(p):
            return SimpleNamespace(free=5*10**9+(0 if path.exists() else 3))
        with patch.dict(os.environ,BENCH_KEEP_FREE="5",BENCH_KEEP_FILES=""), patch.object(shutil,"disk_usage",disk), \
                patch.object(fetch,"look",return_value=3) as ask, \
                patch.object(fetch,"needed",return_value={self.lab.model:(None,3)}):
            self.night(1,"--dry-run",error=None)
            self.night(1,"--runtime","mlx","--model",MODEL,"--task",CHAT,error=None)
            self.assertEqual(before,inventory(slot))
            ask.assert_not_called()
            self.assertTrue(self.night(2),self.said)
            self.assertEqual([],inventory(slot))
            self.assertEqual(1,len([s for s in self.said.splitlines() if slot.name in s]))
            self.assertEqual(ask.call_count,1)

    def test_time_and_disk(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        with patch.object(fetch,"fetch",side_effect=AssertionError("too soon")):
            self.assertFalse(self.night(3,"--until","12:01",error=True))
            self.assertIn("fits no night",self.said)
            self.assertIn("list is long",self.said)
            with patch.object(fetch,"_room",side_effect=ValueError("disk is full")), patch.object(fetch,"needed",return_value={Path("f"):("url",5)}):
                self.assertFalse(self.night(4,error=True))
                self.assertIn("disk is full",self.said)
        measure = run.measure
        def slow(*args,**kw):
            self.lab.now = (self.lab.clock()+timedelta(seconds=300)).isoformat()
            return measure(*args,**kw)
        with patch.object(week,"seconds",return_value=300), patch.object(run,"measure",slow):
            first, = self.night(5,"--until","12:24")
        self.assertIn("1 wait",self.said)
        second, = self.night(6,"--until","12:24")
        self.assertIn("1 held",self.said)
        self.assertNotEqual(first["rows"][0]["asked"]["task"],second["rows"][0]["asked"]["task"])

    def test_chat_after_long_context(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        measure = run.measure
        def slow(*args,**kw):
            self.lab.now = (self.lab.clock()+timedelta(minutes=66)).isoformat()
            return measure(*args,**kw)
        with patch.object(run,"measure",slow): self.night(1)
        self.book["nights"]["test"] = rule()
        chat, = self.night(2,"--until","13:06")
        self.assertEqual(6,sum(len(r["launches"]) for r in chat["rows"]))
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        self.assertFalse(self.night(6,"--until","13:06",error=True))
        self.assertIn("fits no night",self.said)

    def test_first_launcher_fails(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        def fail(file,*args,**kw):
            if "--plan" in args and self.lab.clock().second==0:
                self.lab.now = (self.lab.clock()+timedelta(seconds=1)).isoformat()
                raise ValueError("could not start")
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"guess",return_value=1500), patch.object(week,"call",fail):
            doc, = self.night(1,"--until","13:06",error=True)
        self.assertIn("could not start",self.said)
        self.assertEqual(CHAT,doc["rows"][0]["asked"]["task"])

    def test_a_trial_without_a_file(self):
        """Another rule can measure the program, but its trial asks for weights that it has not got."""
        self.book["nights"] = dict(trial=rule(runtime="mlx",bits="8"),regular=dict(rule(runtime="mlx"),trial=False))
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        self.assertFalse(self.night(1,error=True))
        self.assertIn("no trial row for mlx",self.said)

    def test_a_trial_whose_file_has_a_turn_of_its_own(self):
        alone = dict(rule(runtime="mlx"),trial=False)
        alone["when"] = dict(alone["when"],file=self.lab.file["id"])
        self.book["nights"] = dict(trial=rule(),alone=alone)
        plans = self.night(1)
        self.assertEqual({"mlx",SWIFT},{name for w in plans for name,_ in self.tags(w)})
        self.assertIn("mlx: no trial row, so its release stays. The file of its trial has a turn of its own",self.said)
        # A slip in the trial's own range is still told as what it is.
        self.book["nights"]["trial"]["when"]["from"] = "9.0"
        self.assertFalse(self.night(2,error=True))
        self.assertIn("nights.jsonl: no trial row for",self.said)

    def test_stopped_archive_leaves_the_other_build_and_runtime(self):
        entry = self.book["runtimes"]["mlx"]
        entry["programs"][MAC].update(python=["mlx"],build="vulkan",builds=dict(cuda={}))
        self.standards(dict(runtime="mlx",machine="kind:Mac",release="0.32.5"),
                       dict(runtime="mlx",machine="kind:Mac",program=SWIFT,release="0.33.0"))
        home = releases.slot(run.engines.on(entry,MAC,"cuda"),"0.32.5",MAC)
        install = releases.install
        def broken(e,spec,tag,folder,*args,**kw):
            if folder==home: raise releases.BadRelease("cannot be unpacked")
            return install(e,spec,tag,folder,*args,**kw)
        with patch.object(releases,"install",broken):
            for day in (1,2,3): self.assertFalse(self.night(day,error=True))
        order, = (self.root/"orders").glob("*.json")
        plans = self.night(4,error=True)
        self.assertEqual(1,len(plans),self.said)
        doc, = plans
        self.assertIn("retired",week.read(order))
        self.assertEqual({("mlx","vulkan"),(SWIFT,None)},
                         {(q["runtime"],q["settings"].get("build")) for q in (r["asked"] for r in doc["rows"])})
        self.assertIn("cuda",str(self.answer["waiting"]))
        failed = self.lab.clock().timestamp() - 6 * 86400
        os.utime(home/"tries", (failed,failed))
        recovered, = self.night(5)
        self.assertEqual(["cuda"],[r["asked"]["settings"].get("build") for r in recovered["rows"]])
        self.assertEqual(b"", (home/"tries").read_bytes())

    def test_stopped_archive_keeps_the_order_of_a_person(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        def late(file,*args,**kw):
            if "--plan" not in args: return self.lab.call(file,*args,**kw)
            raise ValueError("could not start")
        with patch.object(week,"call",late): self.night(1,"--runtime","mlx",error=None)
        order, = (self.root/"orders").glob("*.json")
        self.assertNotIn("row",week.read(order)["cause"])
        tries = [releases.slot(self.book["runtimes"]["mlx"],r["asked"]["release"],MAC)/"tries" for r in week.read(order)["wanted"]["rows"]]
        for path in tries: path.write_bytes(b"...")
        self.assertNotIn(week.read(order)["id"],[w["week"] for w in self.night(2,error=None)])
        self.assertNotIn("retired",week.read(order))
        for path in tries: path.write_bytes(b"")
        self.assertIn(week.read(order)["id"],[w["week"] for w in self.night(3,error=None)])

    def test_a_program_that_never_installs(self):
        """It holds back its own numbers, not the comparison of the releases of another program in its row."""
        original = releases.needed
        def needed(entry,*args):
            if entry["id"]==SWIFT: raise ValueError("archive unavailable")
            return original(entry,*args)
        tags = self.publish()
        with patch.object(releases,"needed",needed):
            doc, = self.night(1,error=True)
            self.assertEqual([("mlx","0.32.5")],self.tags(doc))
            tags.append("0.32.6")
            doc, = self.night(2,error=True)
            self.assertEqual({("mlx","0.32.5"),("mlx","0.32.6")},set(self.tags(doc)),self.said)

    def test_an_optional_program_without_a_trial(self):
        """A rule from before the program does not name it. The other rows stay, and so does its release."""
        self.book["nights"] = dict(trial=rule(runtime=SWIFT),regular=dict(rule(runtime=["mlx",SWIFT]),trial=False))
        _, rules = nights.here(self.book,dict(machine="Mac16,9"),MAC)
        tags = {name:{"v1":None} for name in nights.programs(self.book,rules,MAC)}
        with self.assertRaisesRegex(ValueError,"no trial row for mlx"): nights.table(self.book,dict(machine="Mac16,9"),MAC,rules,tags,[])
        self.book["runtimes"]["mlx"]["optional"] = True
        said = []
        self.assertTrue(nights.table(self.book,dict(machine="Mac16,9"),MAC,rules,tags,said))
        self.assertEqual(["mlx: no trial row, so its release stays"],said)

    def test_the_rest_of_a_sitting(self):
        """What remains when one program cannot be fetched is a plan of its own."""
        for n,(bad,left) in enumerate((("mlx",SWIFT),(SWIFT,"mlx"))):
            if n:
                self.doCleanups()
                self.setUp()
            original, missed = releases.needed, []
            def needed(entry,*args):
                if entry["id"]==bad:
                    missed.append(bad)
                    raise ValueError("archive unavailable")
                return original(entry,*args)
            with self.subTest(bad=bad), patch.object(releases,"needed",needed):
                doc, = self.night(1,error=True)
                self.assertEqual([left],[name for name,_ in self.tags(doc)],self.said)
                self.assertTrue(missed)
                self.assertNotIn("wrong row",self.said)

    def test_a_row_that_fits_goes_first(self):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(minutes=5)).isoformat()
            return published(*args)
        # Three launches of the long text may take 63 of the 66 minutes, and the release check took five.
        with patch.object(week,"published",slow), patch.object(week,"guess",lambda w,q:1260 if q["task"]==LONG else 20):
            self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
            self.book["nights"]["chat"] = rule(runtime="mlx")
            doc = self.night(1,"--until","13:06")[0]
            self.assertEqual(CHAT,doc["rows"][0]["asked"]["task"])
            del self.book["nights"]["chat"]
            doc, = self.night(12,"--until","13:06")
            self.assertEqual(LONG,doc["rows"][0]["asked"]["task"])
            self.assertNotIn("wait for more time",self.said)

    def test_a_download_takes_the_time_of_a_row(self):
        fetched, slow = fetch.fetch, [5]
        def fetching(*args,**kw):
            if slow: self.lab.now = (self.lab.clock()+timedelta(minutes=slow.pop())).isoformat()
            return fetched(*args,**kw)
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        with patch.object(week,"guess",lambda w,q:1260 if q["task"]==LONG else 20):
            def late(file,*args,**kw):
                if "--plan" not in args: return self.lab.call(file,*args,**kw)
                raise ValueError("could not start")
            with patch.object(week,"call",late): self.night(1,"--until","13:06",error=True)
            # The open row is the first one: 63 of the 66 minutes by its guess. Its files take five.
            self.book["nights"]["chat"] = rule(runtime="mlx")
            with patch.object(fetch,"fetch",fetching): plans = self.night(2,"--until","13:06",error=True)
            self.assertFalse(slow)
            self.assertEqual([CHAT],[w["rows"][0]["asked"]["task"] for w in plans])
            self.assertIn("too late today",self.said)
            # It is tried again on the next night, not after seven.
            self.assertEqual(LONG,self.night(3,"--until","13:06")[0]["rows"][0]["asked"]["task"])

    def test_a_third_start_has_to_fit_as_well(self):
        fetched, slow = fetch.fetch, []
        def fetching(*args,**kw):
            if slow: self.lab.now = (self.lab.clock()+timedelta(minutes=slow.pop())).isoformat()
            return fetched(*args,**kw)
        def stopped(*args): raise KeyboardInterrupt
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        with patch.object(week,"guess",lambda w,q:1260 if q["task"]==LONG else 20):
            with patch.object(test_source.places.Here,"start",stopped):
                for _ in range(2): self.night(1,"--until","13:06",error=True)       # two starts in one night are one try
            self.book["nights"]["chat"] = rule(runtime="mlx")
            slow.append(5)
            with patch.object(fetch,"fetch",fetching): plans = self.night(2,"--until","13:06",error=True)
            self.assertFalse(slow)
            self.assertEqual([CHAT],[w["rows"][0]["asked"]["task"] for w in plans])
            self.assertIn("too late today",self.said)

    def halted(self, *args):
        """What a download does with the signal: it stops and tells it as an error of its own."""
        with suppress(KeyboardInterrupt): week.halt()
        raise ValueError("/model interrupted. Run the same command to resume.")

    def test_a_stop_while_a_file_comes(self):
        """The rows behind it do not start, and no other file is asked for."""
        self.book["nights"] = {"chat":rule(runtime="mlx"),"long":rule(runtime="mlx",task=LONG)}
        del self.lab.file["mark"]       # its bytes are not known before the sitting is planned
        fetched, asked = fetch.fetch, []
        def fetching(*args,**kw):
            asked.append(args)
            return self.halted() if len(asked)==1 else fetched(*args,**kw)
        with patch.object(week,"HALT",[]), patch.object(fetch,"fetch",fetching): self.assertFalse(self.night(1,error=True))
        self.assertEqual((1,["stopped"]),(len(asked),self.answer["errors"]))
        self.assertEqual(2,len(self.night(2)))

    def test_a_stop_while_a_file_beside_another_comes(self):
        w = dict(rows=[dict(asked=dict(runtime="mlx",file="new",file_mark=None,settings={}))],lines=dict(files={"new":dict(id="new")}))
        row = nights.Row(7,{("mlx",None,"new"):0},guests={("mlx",None,"new")})
        with patch.object(week,"HALT",[]), patch.object(nights,"room"), patch.object(week,"machine"), patch.object(nights,"build_of",return_value=None), \
                patch.object(fetch,"fetch",self.halted), self.assertRaises(KeyboardInterrupt):
            nights.without_absent(row,w,SimpleNamespace(on=None),[])

    def test_a_download_as_long_as_the_window_is_no_try(self):
        fetched, slow = fetch.fetch, [66]
        def fetching(*args,**kw):
            if slow: self.lab.now = (self.lab.clock()+timedelta(minutes=slow.pop())).isoformat()
            return fetched(*args,**kw)
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        with patch.object(week,"guess",return_value=1530):      # more than the window by its guess: the row has a turn to be timed
            with patch.object(fetch,"fetch",fetching): self.assertFalse(self.night(1,"--until","13:06",error=True))
            self.assertFalse(slow)
            self.assertEqual(LONG,self.night(2,"--until","13:06")[0]["rows"][0]["asked"]["task"])

    def test_short_rows_before_a_try_over_the_window(self):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(minutes=5)).isoformat()
            return published(*args)
        minutes = {LONG:75,CHAT:1}
        with patch.object(week,"published",slow), patch.object(week,"guess",lambda w,q:20*minutes[q["task"]]):
            self.book["nights"]["test"] = rule(runtime="mlx",task=[LONG,CHAT])
            self.assertEqual(CHAT,self.night(1,"--until","13:06")[0]["rows"][0]["asked"]["task"])

    def test_held_timing_before_daily_chat(self):
        self.book["nights"] = dict(chat=dict(rule(runtime="mlx"),days=1),
                                   long=dict(rule(runtime="mlx",task=LONG),id="long",days=10,trial=False))
        def cost(w,r,times,minimum=False):
            return 60 if r["asked"]["task"]==CHAT else 3000 if minimum else 7200
        def tasks(day,end="13:06",**kw):
            return [w["rows"][0]["asked"]["task"] for w in self.night(day,"--until",end,**kw)]
        with patch.object(week,"cost",cost):
            self.assertEqual([CHAT],tasks(1))
            waiting = self.answer["waiting"]
            self.assertEqual([CHAT],tasks(2,"12:45",error=True))
            self.assertEqual([LONG,CHAT],tasks(3))
            self.assertEqual([CHAT],tasks(10))
            self.assertTrue(any(LONG in w["what"] and "time" in w["why"] for w in waiting))

    def test_held_timing_timeout_uses_row_days(self):
        self.book["nights"]["test"] = dict(rule(runtime="mlx"),days=10)
        attempts = []
        def late(file,*args,**kw):
            if "--plan" not in args: return self.lab.call(file,*args,**kw)
            attempts.append((self.lab.clock().day,kw["timeout"]))
            self.lab.now = (self.lab.clock()+timedelta(seconds=kw["timeout"])).isoformat()
            raise week.TimeLimit("run.py stopped at the time limit")
        with patch.object(week,"guess",return_value=1500), patch.object(week,"call",late):
            for day in (1,8,11): self.night(day,"--until","13:06",error=True)
        self.assertEqual([(1,3960),(11,3960)],attempts)

    def test_row_that_never_ends_leaves_the_other_nights_alone(self):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(seconds=61)).isoformat()
            return published(*args)
        def cost(w,r,times,minimum=False):
            return 60 if r["asked"]["task"]==CHAT else 3000 if minimum else 7200
        cut = []
        def call(file,*args,**kw):
            if "--plan" in args and week.read(Path(args[args.index("--plan")+1]))["rows"][0]["asked"]["task"]==LONG:
                cut.append(self.lab.clock().day)
                self.lab.now = (self.lab.clock()+timedelta(seconds=kw["timeout"])).isoformat()
                raise week.TimeLimit("run.py stopped at the time limit")
            return self.lab.call(file,*args,**kw)
        self.book["nights"] = {k:dict(rule(runtime="mlx",task=t),id=k,days=1,trial=k=="chat") for k,t in (("chat",CHAT),("long",LONG))}
        with patch.object(week,"published",slow), patch.object(week,"cost",cost), patch.object(week,"call",call):
            short = [day for day in range(1,13) if any(w["rows"][0]["asked"]["task"]==CHAT for w in self.night(day,"--until","13:06",error=None))]
        self.assertEqual(7,cut[1]-cut[0],cut)
        self.assertEqual(set(range(1,13))-set(cut),set(short))

    def test_when_a_row_that_was_cut_is_tried_again(self):
        """A row that fits the night waits for its own number of days only after it had nearly the whole night and was cut at the end of it."""
        def cost(w,r,times,minimum=False):
            return 60 if r["asked"]["task"]==CHAT else 600 if minimum else 3000 if spent==2800 else 7200
        real = nights.room
        for spent,ends,days,download in ((2800,True,[1,2],False),(2800,True,[1,2],True),(20,True,[1],False),(20,True,[1],True),(20,False,[1,2],False)):
            with self.subTest(spent=spent,ends=ends,download=download):
                self.doCleanups(); self.setUp()
                tried = []
                def call(file,*args,**kw):
                    if "--plan" not in args: return self.lab.call(file,*args,**kw)
                    if week.read(Path(args[args.index("--plan")+1]))["rows"][0]["asked"]["task"]==CHAT:
                        self.lab.now = (self.lab.clock()+timedelta(seconds=spent)).isoformat()
                        raise ValueError("the program exited with code 1")
                    tried.append(self.lab.clock().day)
                    self.lab.now = (self.lab.clock()+timedelta(seconds=kw["timeout"] if ends else 100)).isoformat()
                    raise week.TimeLimit("run.py stopped at the time limit") if ends else ValueError("the program exited with code 1")
                def room(doc,*args):
                    if download and doc["rows"][0]["asked"]["task"]==CHAT:
                        self.lab.now = (self.lab.clock()+timedelta(seconds=spent)).isoformat()
                        raise ValueError("the download stopped")
                    return real(doc,*args)
                self.book["nights"] = {k:dict(rule(runtime="mlx",task=t),id=k,days=d,trial=k=="chat") for k,t,d in (("chat",CHAT,1),("long",LONG,28))}
                with patch.object(week,"cost",cost), patch.object(week,"call",call), patch.object(nights,"room",room):
                    for day in (1,2): self.night(day,"--until","13:06",error=None)
                self.assertEqual(days,tried)

    def test_a_row_over_half_of_the_night_comes_back(self, chat=35):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(minutes=5)).isoformat()
            return published(*args)
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        self.assertEqual(1,len(self.night(1,"--until","13:06")))
        # A refresh of 63 minutes, 62 at least, and a new row of more than half of the night, with 61 minutes left.
        def cost(w,r,times,minimum=False):
            return 60*{LONG:62 if minimum else 63,CHAT:1 if minimum else chat}[r["asked"]["task"]]
        with patch.object(week,"published",slow), patch.object(week,"cost",cost):
            self.book["nights"]["test"] = rule(runtime="mlx",task=[LONG,CHAT])
            doc, = self.night(12,"--until","13:06")
            self.assertEqual(CHAT,doc["rows"][0]["asked"]["task"])
            self.assertIn("1 wait",self.said)

    def test_neither_row_fits_by_its_guess(self):
        self.test_a_row_over_half_of_the_night_comes_back(62)

    def test_the_second_long_row_is_held(self):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(minutes=5)).isoformat()
            return published(*args)
        with patch.object(week,"published",slow), patch.object(week,"guess",return_value=1260):
            self.book["nights"]["test"] = rule(runtime="mlx",task=[LONG,CHAT])
            first, = self.night(1,"--until","13:06")
            self.assertIn("1 wait",self.said)
            second, = self.night(2,"--until","13:06")
            self.assertIn("1 held",self.said)
        self.assertNotEqual(first["rows"][0]["asked"]["task"],second["rows"][0]["asked"]["task"])

    def test_first_timing_in_longest_window(self):
        self.book["nights"] = {}
        self.night(1,"--until","13:06")
        self.book["nights"]["test"] = rule(runtime="mlx")
        attempts = []
        def late(file,*args,**kw):
            if "--plan" not in args: return self.lab.call(file,*args,**kw)
            attempts.append(self.lab.clock().day)
            self.lab.now = (self.lab.clock()+timedelta(seconds=kw["timeout"])).isoformat()
            raise ValueError("run.py stopped at the time limit")
        with patch.object(week,"guess",return_value=1500):
            with patch.object(week,"call",late):
                self.night(2,"--until","12:45",error=True)
                for day in (3,3,4,9): self.night(day,"--until","13:06",error=True)
            self.assertEqual([3],attempts)
            self.assertEqual(1,len(self.night(10,"--until","13:06")))

    def test_check_at_the_time_limit(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        def late(file,*args,**kw):
            if "--plan" not in args: return self.lab.call(file,*args,**kw)
            self.lab.now = (self.lab.clock()+timedelta(seconds=kw["timeout"])).isoformat()
            raise week.TimeLimit("run.py stopped at the time limit")
        with patch.object(week,"guess",return_value=1500):
            with patch.object(week,"call",late): self.night(3,stop=True,error=True)
            self.assertIn("Machine not ready",self.said)
            self.assertFalse(self.night(4,"--until","13:06",error=True))
            self.assertIn("will try again after seven nights",self.said)

    def test_each_run_removes_only_its_own_plan(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        other = self.root/"orders/run.part"
        other.parent.mkdir(parents=True)
        other.write_text("keep")
        paths = []
        def start(file,*args,**kw):
            if "--plan" in args:
                paths.append(args[args.index("--plan")+1])
                if len(paths)==1: raise ValueError("cannot start")
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"call",start):
            self.night(1,error=True)
            self.assertTrue(self.night(2))
        self.assertTrue(other.exists())
        self.assertEqual("keep",other.read_text())
        self.assertEqual(2,len(set(paths)))
        for path in paths:
            self.assertEqual(other.parent,path.parent)
            self.assertFalse(path.exists())

    def test_timeout_of_one_plan(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        def late(file,*args,**kw):
            if "--plan" not in args: return self.lab.call(file,*args,**kw)
            self.lab.now = (self.lab.clock()+timedelta(seconds=kw["timeout"])).isoformat()
            raise ValueError("run.py stopped at the time limit")
        with patch.object(week,"call",late): self.night(1,"--until","13:06",error=True)
        self.assertEqual(1,len(self.night(2,"--until","13:06")))
        tags.append("0.32.6")
        with patch.object(week,"seconds",lambda *a,minimum=False:30 if minimum else 1500):
            with patch.object(week,"call",late): self.night(3,"--until","13:06",error=True)
            tags.append("0.32.7")
            doc, = self.night(4,"--until","13:06")
        self.assertIn(("mlx","0.32.7"),self.tags(doc))

    def test_late_start(self):
        self.book["nights"] = {}
        self.night(1,"--until","13:06")
        self.book["nights"]["test"] = rule(runtime="mlx")
        for delay in (1,60):
            with patch.object(week,"now",lambda:self.lab.clock()+timedelta(seconds=delay)), \
                    patch.object(week,"guess",return_value=1500):
                self.night(2,"--until","13:06","--dry-run")
                self.assertIn("First: "+MODEL,self.said)

    def test_window_needs_both_rests(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        before = dict(machine="kind:Mac",setting="start_before",value="same")
        self.book["machines"]["Mac16,9"]["rest"] = 38           # three of them alone fit in two minutes, with the brief ones they do not
        with patch.dict(self.book["platforms"], {read_lists.key_of("platforms",before):before}):
            self.assertFalse(self.night(1, "--until", "12:02", error=True))
            self.assertIn("fits no night", self.said)
            self.assertFalse(self.lab.commands)
            doc, = self.night(2, "--until", "12:07")
            self.assertEqual(doc["start_before"], "same")
            self.assertEqual(len(self.lab.commands), 6)
            self.assertLessEqual(sum(week.cost(doc, r, {}) for r in doc["rows"]), 420)

    def test_exactly_one_window(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        with patch.object(week,"seconds",return_value=1320):
            self.night(1,"--until","13:06","--dry-run")
            self.assertIn("First: "+MODEL,self.said)
            self.assertEqual(1,len(self.night(1,"--until","13:06")))
            self.assertFalse(self.night(2,"--until","13:06"))

    def test_open_row_follows_both_standards(self):
        self.book["nights"]["long"] = dict(rule(task=LONG),trial=False)
        self.night(6)
        self.night(10)
        with self.broken("0.33.0",LONG):
            plans = self.night(11,error=True)
        old = self.tried([w for w in plans if w["rows"][0]["asked"]["task"]==LONG])
        self.assertIn("0.33.1 is the standard",self.said)
        self.reload()
        new, = self.night(12)
        self.assertEqual([("mlx","0.32.5"),(SWIFT,"0.33.1")],self.tags(new))
        self.assertNotEqual(old["week"],new["week"])
        self.assertEqual(old,week.read(self.root/old["sitting"]/"plan.json"))
        self.assertFalse(self.night(13))

    def test_last_completed_with_selectors(self):
        self.lab.week("12-05","mlx")
        self.lab.week("12-24","mlx")
        self.assertEqual("0.33.0",self.lab.orders[0]["new"])
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.publish().append("0.34.0")
        trial, = self.night(25)
        self.assertEqual([("mlx","0.33.0"),("mlx","0.34.0")],self.tags(trial))

    def test_failed(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        with patch.object(run,"measure",side_effect=ValueError("no reply")):
            self.night(4,error=True)
            self.night(5,error=True)
            self.assertIn("1 open",self.said)
        self.assertFalse(self.night(11,error=True))
        self.assertIn("failed",self.said)
        self.assertEqual(1,len(self.night(12)))

    def test_failed_until_standard_changes(self):
        self.book["nights"]["test"] = rule(runtime=SWIFT)
        self.standards(dict(runtime=SWIFT,machine="kind:Mac",release="0.33.0"))
        with patch.object(run,"measure",side_effect=ValueError("no reply")):
            for day in (6,7): self.night(day,error=True)
        self.assertFalse(self.night(8,error=True))
        self.standards(dict(runtime=SWIFT,machine="kind:Mac",release="0.33.1"))
        doc, = self.night(10)
        self.assertEqual([(SWIFT,"0.33.1")],self.tags(doc))

    def test_added_between_nights(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.night(4)
        lab = self.lab
        found = SimpleNamespace(model_entry=dict(id="new",label="New",base="example/New"),others=[],left_out=[],
            taken=[dict(kind="mlx",facts=dict(bits="4"),mark=self.lab.file["mark"],bytes=7,**{"from":"hf:example/New-4bit/"})])
        with patch.object(read_lists,"read",lab.read), patch.object(find_files,"find",return_value=found), \
                patch.object(sys,"argv",["add.py","model","example/New","--only","mlx"]), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            add.main(add.arguments())
            book = lab.read()
        for table in ("models","files","nights"):
            for line in (lab.root/(table+".jsonl")).read_text().splitlines():
                entry = json.loads(line)
                self.book[table][entry["id"]] = entry
                self.book._locations[table,entry["id"]] = book.where(table,entry["id"])
        self.assertEqual(28,self.book["nights"]["new-new-mac"]["days"])
        self.book["runtimes"].pop(SWIFT)
        docs = self.night(5)
        self.assertEqual({("new",CHAT),("new",LONG),("new",test_source.NATIVE)},
                         {(q["model"],q["task"]) for doc in docs for q in (r["asked"] for r in doc["rows"])})

    def test_repeat_spelled_another_way(self):
        live = [releases.describe(t) for t in ("1","2","3")]
        with patch.object(week,"published",return_value=live):
            chosen = nights.versions(self.book,MAC,"mlx",{None},"v1",[],date(2026,12,1),True,[],[],{},repeat="v2")
        self.assertEqual(["1","2"],list(chosen))

    def test_trial_spacing(self):
        import releases
        self.book["runtimes"]["mlx"]["every"] = 7
        old = dict(made="2026-12-01T14:00:00Z",cause=dict(old="v1",new="v2"))
        def offered(day):
            return list(nights.versions(self.book, MAC, "mlx", {None}, "v1", [old],
                        date(2026,12,day), True, [], [], {}))
        live = [releases.describe(v)._replace(there=True) for v in ("v1","v2","v3")]
        with patch.object(week,"published",return_value=live):
            self.assertEqual(["v1","v2"],offered(7))
            self.assertEqual(["v1","v3"],offered(8))
            live[1] = live[1]._replace(there=False)
            self.assertEqual(["v1"],offered(7))
            del live[1]
            self.assertEqual(["v1"],offered(7))
            self.assertEqual(["v1","v3"],offered(8))

    def test_trial_needs_the_same_settings(self):
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        self.book["nights"] = dict(old=dict(rule(runtime="mlx",through="0.32.4"),
                                            set=dict(environment=dict(MLX_SDPA_D512_MIN_KL="1000000"))),
                                   new=rule(runtime="mlx",**{"from":"0.32.5"}))
        doc, = self.night(5)
        self.assertEqual([("mlx","0.32.4")],self.tags(doc))
        self.assertFalse(self.night(6,error=True))
        self.assertIn("settings",self.said)
        self.assertFalse(self.lab.watch["pairs"])
        self.book["nights"]["new"]["set"] = self.book["nights"]["old"]["set"]
        pair, = self.night(7)
        self.assertEqual([("mlx","0.32.4"),("mlx","0.32.5")],self.tags(pair))

    def test_local_versions(self):
        engine = self.book["runtimes"]["mlx"]
        del engine["releases"]
        self.book["nights"]["test"] = rule(runtime="mlx")
        def program(version):
            path = self.lab.root / version
            path.write_text(f"print('{version}')")
            return str(path)
        engine.update(version=dict(run=[sys.executable,"{program}"],read="([0-9.]+)"),
                      programs={MAC:dict(program=program("1.0"),build="a",builds=dict(b=dict(program=program("2.0"))))})
        def launch(command,*args):
            done = self.lab.launch(command,*args)
            if command[0].endswith("2.0"):
                return done._replace(out=done.out.replace(b'"decode_tps": 100',b'"decode_tps": 200'))
            return done
        with patch.object(releases,"word",wraps=releases.word) as ask, patch.object(run.Here,"start",side_effect=launch):
            self.night(5)
        self.assertEqual({("1.0",100),("2.0",200)}, {(n["release"],n["values"]["decode_tps"]["v"])
                         for n in self.lab.view["numbers"].values()})
        self.assertEqual(2,ask.call_count)
        self.assertFalse(self.night(6))


class Hosted(Night):
    """A Mac without Xcode, one whole night: GitHub's own Mac built the MLX Swift program, and getting it can fail."""
    def hosted(self):
        self.lab.now = "2026-12-24T12:00:00Z"
        home, self.packed = self.lab.fetch("0.33.1"), self.lab.root/"hosted.tar.gz"
        releases.pack(self.lab.entry,"0.33.1",MAC,self.packed); shutil.rmtree(home.parent)
        name = releases.hosted_name(self.lab.entry["programs"][MAC],"0.33.1"); request, self.fault = self.lab.request, None
        def ask(url,target=None,**kw):
            if "/mlx-swift-programs" in url:
                return dict(assets=[dict(name=name,state="uploaded",browser_download_url="https://files.example/"+name,
                                         digest="sha256:"+hashlib.sha256(self.packed.read_bytes()).hexdigest())])
            if url.startswith("https://files.example/"):
                if self.fault == "network": raise ValueError("Cannot read the file after three tries")
                data = self.packed.read_bytes()
                if self.fault == "bytes": data = data[:-1]+b"?"
                target.write_bytes(data); return hashlib.sha256(data).hexdigest()
            return request(url,target,**kw) if target else request(url,**kw)
        for part,value in (("request",ask),("tools",Mock(side_effect=ValueError("Install Xcode.")))):
            self.lab.stack.enter_context(patch.object(releases,part,value))

    def measured(self, day, *args, **kw):
        releases.NOT_BUILT.clear()
        return {name for w in self.night(day,*args,**kw) for name,_ in self.tags(w)}

    def stops_no_other(self, fault):
        self.hosted(); self.fault = fault
        self.assertEqual({"mlx"},self.measured(24,error=True))       # something waits
        self.assertIn(SWIFT,[w["what"] for w in self.answer["waiting"]]); self.assertEqual([],self.answer["errors"])
        self.assertNotIn(SWIFT,self.measured(25,error=True))
        self.fault = None
        self.assertIn(SWIFT,self.measured(26))

    def test_a_fetch_that_breaks_off_stops_no_other_program(self): self.stops_no_other("network")
    def test_a_file_with_other_bytes_stops_no_other_program(self): self.stops_no_other("bytes")

    def test_a_program_to_fetch_needs_no_time_for_a_build(self):
        self.hosted()
        self.assertEqual({"mlx",SWIFT},self.measured(24,"--until","12:30"))

for _name in [n for n in dir(Night) if n.startswith("test_")]: setattr(Hosted,_name,None)      # the nights themselves ran above


class Windows(unittest.TestCase):
    def setUp(self):
        self.book = read_lists.read(Path(__file__).with_name("lists"))
        self.rule = rule("kind:Windows",runtime="llama.cpp")
        self.line = dict(runtime="llama.cpp",machine="kind:Windows",processor="gpu",release="b14000")
        self.orders, self.dates, self.latest, self.catalog = [], {}, {}, {}
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.saved = Path(tmp.name)/"next"
        self.publish("b14000")
        self.night()

    def publish(self,tag,builds=("vulkan","cuda")):
        files = [("llama-"+tag+"-bin-win-vulkan-x64.zip",)] if "vulkan" in builds else []
        if "cuda" in builds: files += [(f"llama-{tag}-bin-win-cuda-13.4-x64.zip",),("cudart-llama-bin-win-cuda-13.4-x64.zip",)]
        self.catalog[tag] = releases.describe(tag),files

    def night(self,hours=4,each=0):
        """A night of so many hours in which each group of runs takes `each` of them."""
        now = week.now().replace(hour=18)+timedelta(days=len(self.dates))
        clock = [now]
        a = run.preview(start=now,end=now+timedelta(hours=hours),dry_run=False,on=None,page=self.saved)
        ans = dict(waiting=[],given_up=[])
        jobs = [("llama.cpp",self.orders,self.line,["gpu"])]
        ran = set()
        def start(o,opened):
            clock[0] += timedelta(hours=each)
            self.orders.append(o)
            self.dates[o["id"]] = now.date()
            for r in o["wanted"]["rows"]:
                q = r["asked"]
                ran.add((q["settings"]["build"],q["release"]))
                for k in (o["cause"]["row"],q["processor"]): self.latest[k,"llama.cpp",q["settings"]["build"]] = now.date()
            return True
        with patch.object(releases,"catalog",return_value=self.catalog), patch.object(week,"now",side_effect=lambda: clock[0]), \
                patch.object(nights,"room"), patch.object(week,"machine"):
            self.comparisons = nights.follow(a,self.book,dict(machine="Windows laptop"),"windows-x64",[self.rule],jobs,
                {"llama.cpp":self.orders},lambda o:"done",self.dates,self.latest,{},self.saved,start,ans,[])
        self.waiting = ans["waiting"]
        return ran

    def test_partial_release_is_overtaken(self):
        self.publish("b14001",["vulkan"])
        self.assertIn(("vulkan","b14001"),self.night())
        self.publish("b14002")
        self.assertEqual({(b,t) for b in ("vulkan","cuda") for t in ("b14000","b14002")},self.night())

    def test_newest_in_common(self):
        for tag in ("b14001","b14002"): self.publish(tag)
        self.publish("b14003",["cuda"])
        self.publish("b14004",["vulkan"])
        self.assertEqual({(b,t) for b in ("vulkan","cuda") for t in ("b14000","b14002")},self.night())

    def test_a_build_that_the_new_release_leaves_out(self):
        self.publish("b14001",["vulkan"])
        self.book["runtimes"]["llama.cpp"]["defaults"] = [dict(when={"from":"b14001"},set=dict(build="vulkan"))]
        for _ in range(3): self.night()
        self.assertFalse(self.comparisons)
        self.assertIn("cuda",self.waiting[-1]["why"])

    def test_separate_trials(self):
        self.publish("b14001",["cuda"])
        self.publish("b14002",["vulkan"])
        for _ in range(2):
            self.assertEqual({("cuda","b14000"),("cuda","b14001"),("vulkan","b14000"),("vulkan","b14002")},self.night())
            self.assertFalse(self.comparisons)

    def test_a_release_that_had_no_turn_is_named(self):
        self.publish("b14001",["cuda"])
        self.publish("b14002",["vulkan"])
        self.assertEqual({("vulkan","b14000"),("vulkan","b14002")},self.night(hours=.25,each=.2))
        self.assertIn(dict(what="llama.cpp b14000 to b14001 in 1 row",why="not enough time today",deferred=True),self.waiting)
        self.assertLess({("cuda","b14000"),("cuda","b14001")},self.night())
        self.assertFalse([w for w in self.waiting if "time" in w["why"]])


class Plans(unittest.TestCase):
    def setUp(self):
        self.book = read_lists.read(Path(__file__).with_name("lists"))

    def test_a_saved_sitting_is_the_one_of_its_row(self):
        """A program that needs the chat template written out shares its plan with others that do not. The saved plan is still the row's own."""
        book = read_lists.read(Path(__file__).with_name("lists"))
        for machine,host,name in (("Mac17,14","mac-arm64","executorch"),("SM-S942Q","android-arm64","executorch")):
            facts = dict(machine=machine,cores=8,chip=book["machines"][machine].get("chip"))
            rules = [dict(r,when=dict(r["when"],processor="cpu")) for r in nights.here(book,facts,host)[1] if "cpu" in str(r["when"].get("processor")) and "qwen3-" in str(r["when"]["model"])]
            tags = {n:{"1.0.0":None} for n,e in book["runtimes"].items() if host in e.get("programs",{}) and not e.get("runner")}
            rows = nights.table(book,facts,host,rules,tags,[])
            shared = {k:row for k,row in rows.items() if len(names := {n for n,_,_ in row.cells})>1 and name in names}
            self.assertTrue(shared,machine)
            for k,row in shared.items():
                saved = json.loads(json.dumps(row.plan()))
                with self.subTest(machine=machine,row=saved["rows"][0]["asked"]["model"]):
                    o = dict(wanted=saved,cause=dict(runtime=name,old=None,new="1.0.0",row=k))
                    self.assertTrue(nights.current(row,o))
                    for model in saved["lines"]["models"].values():
                        if "chat" in model: model["chat"] = "another template"
                    self.assertEqual(saved["rows"][0]["asked"]["model"]==GEMMA,nights.current(row,o))      # Gemma's own program writes the template itself

    def test_two_cpu_programs_in_one_plan(self):
        larger = self.book["nights"]["android-larger"]
        for host, machine in ((MAC,"Mac17,14"),(MAC,"Mac16,9"),("android-arm64","SM-S942Q")):
            rule = dict(larger,id="mac-cpu",machine=machine,set=dict(context=2048)) if host==MAC else larger
            tags = {"executorch":dict.fromkeys(["v1.5.1","v1.6.0","v1.7.0"])}
            planned = list(nights.plans(self.book,dict(machine=machine),host,[rule],tags,[]))
            self.assertEqual(12,len(planned))
            doc = json.loads(json.dumps(run.for_others(planned[0][1])))
            self.assertFalse(run.find_again(doc, self.book))
            self.assertEqual(["executorch"],list(doc["lines"]["runtimes"]))
            for row in doc["rows"]:
                q = row["asked"]
                self.assertEqual(2048,q["conditions"]["context"])
                self.assertNotIn("context",q["settings"])
                gemma = q["model"]==GEMMA
                two = q["release"]=="v1.7.0"
                self.assertEqual(2 if two else 1,q.get("replies",1))
                self.assertEqual({q.get("replies",1)}, {l["passes"] for l in row["launches"]})
                with redirect_stdout(io.StringIO()) as out:
                    run.launch(SimpleNamespace(), doc, q, None, Path("question.txt"), run.preview(), None, None)
                cmd = json.loads(out.getvalue())
                file = doc["lines"]["files"][q["file"]]
                if gemma: program = "et_gemma4_passes" if two else "gemma4_e2e_runner"
                else: program = "et_llama_passes" if two else "llama_main"
                self.assertEqual(program,Path(cmd[0]).name)
                self.assertEqual(["--model_path",file["from"],"--tokenizer_path",file["with"]["tokenizer"]],cmd[1:5])
                if gemma:
                    self.assertEqual(["--prompt",doc["lines"]["tasks"][q["task"]]["text"]],cmd[5:7])
                else:
                    self.assertEqual("--prompt_file",cmd[5])
                self.assertEqual(["--temperature","0","--max_new_tokens",str(q["tokens"]),"--cpu_threads","8"] +
                                 (["--passes","2"] if two else []),cmd[7:])

    def test_gemma_alone_needs_its_files_before_the_order(self):
        line = rule(model=GEMMA,processor="cpu",runtime="executorch")
        tags = {"executorch":{"v1.6.0":None}}
        _, doc, _ = next(nights.plans(self.book,dict(machine="Mac16,9"),MAC,[line],tags,[]))
        with patch.object(releases,"fetch"), patch.object(releases,"program_problem",return_value=None), \
                patch.object(fetch,"fetch",side_effect=ValueError("HTTP 404")) as get:
            with self.assertRaisesRegex(nights.Unavailable,"404"): nights.prepare(doc)
            self.assertIn("tokenizer",get.call_args.args[0]["with"])

    def test_gemma_retry_follows_the_archive(self):
        line = rule(model=GEMMA,processor="cpu",runtime="executorch")
        with TemporaryDirectory() as tmp, patch.dict(os.environ,BENCH_CACHE=tmp), patch.object(fetch,"fetch"):
            for tag,binary in (("v1.7.0","gemma4_e2e_runner"),("v1.6.0","et_gemma4_passes")):
                folder = releases.slot(self.book["runtimes"]["executorch"],tag,MAC)/"program"
                folder.mkdir(parents=True)
                (folder/".ready").touch()
                (folder/binary).write_bytes(b"program")
                (folder/binary).chmod(0o755)
                tags = {"executorch":{tag:None}}
                row, = nights.table(self.book,dict(machine="Mac16,9"),MAC,[line],tags,[]).values()
                saved = nights.prepare(row.plan())
                order = dict(wanted=saved,cause=dict(old=None))
                with self.subTest(tag):
                    self.assertTrue(nights.current(row,order))
                    saved["rows"][0]["asked"]["tokens"] += 1
                    self.assertFalse(nights.current(row,order))

    def test_gemma_replies_follow_the_archive(self):
        line = rule(model=GEMMA,processor="cpu",runtime="executorch")
        with TemporaryDirectory() as tmp, patch.object(releases,"fetch",return_value=Path(tmp)), patch.object(fetch,"fetch"):
            for tag, binary, count in (("v1.7.0","gemma4_e2e_runner",1), ("v1.6.0","et_gemma4_passes",2)):
                path = Path(tmp) / binary
                path.write_bytes(b"program")
                path.chmod(0o755)
                tags = {"executorch":{tag:None}}
                _, doc, _ = next(nights.plans(self.book,dict(machine="Mac16,9"),MAC,[line],tags,[]))
                other = Path(tmp) / "et_gemma4_passes"
                if count==1: other.touch(mode=0o755)
                saved = json.loads(json.dumps(nights.prepare(doc)))
                self.assertEqual(count,saved["rows"][0]["asked"].get("replies",1))
                if count==1:
                    other.write_bytes(b"passes")
                    other.chmod(0o644)
                    self.assertNotIn("replies",nights.prepare(doc)["rows"][0]["asked"])
                    other.unlink()
                path.unlink()
                saved = run.plan.again(saved,[])
                for row in saved["rows"]:
                    q = row["asked"]
                    self.assertEqual(count,q.get("replies",1))
                    self.assertEqual({count},{l["passes"] for l in row["launches"]})
                    self.assertEqual(count==1,"reply" in q["conditions"])
                    engine = run.engines.for_row(saved["lines"], MAC, q)
                    self.assertEqual(binary,engine["programs"][MAC]["program"])
                with self.assertRaisesRegex(nights.Unavailable, "lacks gemma4_e2e_runner"):
                    nights.prepare(doc)
            (Path(tmp)/"gemma4_e2e_runner").touch(mode=0o755)
            with self.assertRaisesRegex(nights.Unavailable, "nonempty executable"):
                nights.prepare(doc)

    def test_gemma_unavailable_on_the_phone(self):
        host, facts, now = "android-arm64", dict(machine="SM-S942Q"), week.now()
        line = dict(self.book["nights"]["android-larger"],trial=True)
        tags = {name:{"v1.7.0":None} for name in line["when"]["runtime"]}
        a = run.preview(start=now,end=now+timedelta(hours=6),dry_run=False,on="phone")
        for missing in ("archive","program","tokenizer","pte"):
            rows = nights.table(self.book,facts,host,[line],tags,[])
            k = next(k for k,row in rows.items() if nights.label(row.plan()).startswith(GEMMA))
            answer, started = dict(waiting=[],given_up=[]), []
            def needed(f, details):
                return {Path("tokenizer"):("url",None)} if missing=="tokenizer" and f["kind"]=="pte" else {}
            def get(f):
                if missing=="pte" and f["kind"]=="pte": raise ValueError("HTTP 404")
                return {}
            with self.subTest(missing), TemporaryDirectory() as folder, patch.object(week,"machine"), \
                    patch.object(fetch,"needed",needed), patch.object(fetch,"look",side_effect=ValueError("HTTP 404")), \
                    patch.object(fetch,"fetch",get), patch.object(releases,"needed",return_value={}), \
                    patch.object(releases,"fetch",return_value=Path(folder),side_effect=OSError("download") if missing=="archive" else None):
                if missing=="pte":
                    (Path(folder)/"gemma4_e2e_runner").write_bytes(b"program")
                    (Path(folder)/"gemma4_e2e_runner").chmod(0o755)
                nights.schedule(a,self.book,host,rows,[("new",k,None,None)],0,{},Path(folder)/"next",
                                lambda o,opened:started.append(o) or True,answer)
                self.assertEqual([{"litert-lm","llama.cpp"}],[set(o["wanted"]["lines"]["runtimes"]) for o in started],answer)
                self.assertEqual(["executorch"],[w["what"] for w in answer["waiting"]])
                if missing in ("tokenizer","pte"): self.assertIn("404",answer["waiting"][0]["why"])

    def test_join_keeps_both_programs(self):
        tags = {"executorch":{"v1.7.0":None}}
        def plan(model):
            line = rule(model=model,processor="cpu",runtime="executorch")
            return next(nights.plans(self.book,dict(machine="Mac17,14"),MAC,[line],tags,[]))[1]
        for models in ((GEMMA,MODEL),(MODEL,GEMMA)):
            doc = week.join([plan(m) for m in models])
            for row in doc["rows"]:
                q = row["asked"]
                engine = run.engines.for_row(doc["lines"], MAC, q)
                self.assertEqual("et_gemma4_passes" if q["model"]==GEMMA else "et_llama_passes",engine["programs"][MAC]["program"])

    def test_qwen_trial_uses_the_replies_both_releases_give(self):
        line = rule(processor="cpu",runtime="executorch")
        tags = {"executorch":dict.fromkeys(("v1.6.0","v1.7.0"))}
        row, = nights.table(self.book,dict(machine="Mac17,14"),MAC,[line],tags,[]).values()
        with TemporaryDirectory() as tmp, patch.dict(os.environ,BENCH_CACHE=tmp), patch.object(fetch,"fetch"):
            for tag in tags["executorch"]:
                folder = releases.slot(self.book["runtimes"]["executorch"],tag,MAC)/"program"
                folder.mkdir(parents=True)
                (folder/".ready").touch()
                for binary in ("llama_main","et_llama_passes"):
                    (folder/binary).write_bytes(b"program")
                    (folder/binary).chmod(0o755)
            def trial(count):
                doc = nights.prepare(row.plan("executorch"))
                self.assertEqual([count,count],[r["asked"].get("replies",1) for r in doc["rows"]])
                self.assertTrue(nights.current(row,dict(wanted=doc,cause=dict(runtime="executorch",old="v1.6.0",new="v1.7.0"))))
            trial(2)
            (folder/"et_llama_passes").chmod(0o644)
            trial(1)
            self.assertEqual(2,nights.prepare(row.plan())["rows"][0]["asked"]["replies"])

    def test_program_and_count_must_match_the_order(self):
        for model,wrong,count in ((MODEL,"gemma4_e2e_runner",2),(MODEL,"llama_main",1),(GEMMA,"llama_main",2),(GEMMA,"gemma4_e2e_runner",1)):
            a = run.preview(model=[model],runtime=["executorch"],task=[CHAT],launches=1)
            _, doc = run.make_plan(a,{},MAC,self.book,{"executorch":{"v1.7.0":None}})
            row, = doc["rows"]
            lid, q = row["launches"][0]["id"], row["asked"]
            record = dict(q,form=1,id="test",launch=lid,set=doc["sitting"],program=wrong,asked_replies=count,
                          file=dict(id=q["file"],mark=q["file_mark"]),asked_tokens=q["tokens"],reply="yes",
                          passes=[dict(n=n+1,counts=True,values=dict(decode_tps=dict(v=2))) for n in range(q.get("replies",1))])
            with self.subTest(model=model,program=wrong), TemporaryDirectory() as folder:
                run.told(run.plan.make(folder,doc))
                (Path(folder)/"1.json").write_text(json.dumps(record))
                for event in (dict(what="began",launch=lid),dict(what="ended",launch=lid,how="ok",exit=0,records=["1.json"]),
                              dict(what="closed",how="done")):
                    run.told(run.plan.append(folder,dict(event,at=doc["made"])))
                self.assertEqual(0,run.plan.state(folder)["rows"][row["id"]]["good"])
                self.assertIn("rows",run.plan.again(doc,[folder]))
                record.update(program="llama_main" if model==MODEL else "gemma4_e2e_runner",asked_replies=len(record["passes"]))
                (Path(folder)/"1.json").write_text(json.dumps(record))
                self.assertEqual(len(record["passes"]),run.plan.state(folder)["rows"][row["id"]]["good"])

    def test_linux_executorch_has_no_gemma_program(self):
        tags = {"executorch":{"v1.7.0":None}}
        a = run.preview(runtime=["executorch"],task=[CHAT])
        with redirect_stderr(io.StringIO()):
            _, doc = run.make_plan(a,{},"linux-x64",self.book,tags)
        models = {r["asked"]["model"] for r in doc["rows"]}
        self.assertIn(MODEL,models)
        self.assertNotIn(GEMMA,models)
        a.file = [self.book.files_for("executorch",GEMMA)[0]["id"]]
        _, old = run.make_plan(a,{},MAC,self.book,tags)
        self.assertTrue(run.saved_problem(dict(old,platform="linux-x64"),self.book,old["rows"][0]["asked"]))
        a.trial = "executorch"
        with self.assertRaises(run.SelectionError): run.make_plan(a,{},"linux-x64",self.book,tags)

    def test_executorch_uses_the_model_of_a_named_file(self):
        tags = {name:{"v1.7.0":None} for name in ("executorch",GPU)}
        def plan(model, leaf, runtime="executorch"):
            f = self.book.files_for("executorch",model)[0]
            f["from"] = "hf:org/dir/"+leaf
            a = run.preview(runtime=[runtime],file=[f["id"]],task=[CHAT])
            return run.make_plan(a,{},MAC,self.book,tags)[1]
        doc = plan(GEMMA,"new.pte")
        engine = run.engines.for_row(doc["lines"], MAC, doc["rows"][0]["asked"])
        self.assertEqual("et_gemma4_passes",engine["programs"][MAC]["program"])
        with self.assertRaises(run.SelectionError): plan(MODEL,"Gemma4.pte")
        with self.assertRaises(run.SelectionError): plan(GEMMA,"Gemma4-mlx-new.pte",GPU)

    def test_executorch_exports(self):
        for name, backend in (("executorch","xnnpack"),("executorch-mlx","mlx")):
            files = self.book.files_for(name,MODEL)
            self.assertTrue(files)
            for f in files:
                self.assertIn("-"+backend+"-",Path(f["from"]).name)
                self.assertEqual([name],[e["id"] for e in self.book.runtimes_for(f)])
            for host in ([MAC] if backend=="mlx" else [MAC,"android-arm64"]):
                args = run.preview(runtime=[name],model=[MODEL],task=[CHAT],all_files=True)
                with redirect_stderr(io.StringIO()):
                    _,doc = run.make_plan(args,{},host,self.book)
                self.assertTrue(doc["rows"])
                self.assertTrue(all(r["asked"]["file"] in {f["id"] for f in files} for r in doc["rows"]))
                doc = json.loads(json.dumps(doc))
                q = doc["rows"][0]["asked"]
                doc["lines"]["runtimes"][name].pop("file_names", None)  # a plan from before the name check
                file = doc["lines"]["files"][q["file"]]
                for leaf, names in (("mine.pte",["executorch"]),("a-mlx-4.pte",[GPU]),("a-mlx-xnnpack-4.pte",["executorch",GPU])):
                    file["from"] = f"hf:org/dir-{backend}-file/{leaf}"
                    self.assertEqual(name in names,run.saved_problem(doc,self.book,q) is None)
                    self.assertEqual(names,[e["id"] for e in self.book.runtimes_for(file)])

    def test_gpu_release_order(self):
        old,new = "v1.7.0","v1.8.0"
        cache = {(GPU,frozenset([None])):list(map(releases.describe,(new,old)))}
        self.book["releases"] = {("executorch",new):dict(order=None)}
        tags = nights.versions(self.book,MAC,GPU,{None},old,[],date.today(),True,[],[],cache)
        self.assertEqual([old,new],list(tags))
        self.book["releases"][GPU,new] = dict(order=[2])
        self.assertEqual((2,),week.place(self.book,GPU,new))

    def test_gpu_export_has_no_cpu_gap(self):
        from collections import defaultdict
        gaps = defaultdict(set)
        self.book["files"] = {k:f for k,f in self.book["files"].items() if "revision" in f}
        rows = nights.table(self.book,dict(machine="Mac16,9"),MAC,[rule(runtime=GPU)],
                            {GPU:{"v1.7.0":None,"v1.8.0":None}},[],gaps=gaps)
        row, = rows.values()
        self.assertIn("-mlx-",next(iter(row.cells))[2])
        self.assertFalse(gaps)

    def test_fastest_after_a_cache_clear(self):
        book, facts = self.book, dict(machine="Mac16,9")
        first, fast = book.files_for(GPU,MODEL)
        book["files"] = {f["id"]:f for f in (first,fast)}
        first["from"] = "hf:example/model/first-mlx-4.pte"
        old,new = "v1.7.0","v1.8.0"
        rules = [rule(runtime=GPU),rule(runtime=GPU,task=LONG,**{"from":new})]
        tags = {GPU:dict.fromkeys((old,new))}
        k, = nights.table(book,facts,MAC,rules,tags,[])
        cell = dict(all=[1],show=dict(fastest=dict(decode_tps=1)))
        view = dict(rows=[dict(id=k,cells=dict(executorch=cell))],
                    numbers={"1":dict(runtime="executorch",program=GPU,file=fast)})
        row = nights.table(book,facts,MAC,rules,tags,[],view=view)[k]
        plan = row.plan(GPU)
        self.assertEqual(4,len(plan["rows"]))
        group = [week.order(dict(runtime=GPU,old=old,new=new,row=k,rank=[1,8]),"trial",plan,[])]
        a = run.preview(start=week.now(),local={GPU:[]})
        with patch.object(nights,"schedule"):
            checks = nights.follow(a,book,facts,MAC,rules,[(GPU,group,dict(release=old),None)],{GPU:group},
                                   lambda o:"done",{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[],view=view)
        self.assertEqual(1,len(checks))
        self.assertIn(LONG,next(iter(checks[0][3][2])))

    def test_the_rest_without_what_is_done(self):
        names = ["llama.cpp","mlx",SWIFT]
        book, started, now = self.book, [], week.now()
        tags = {name:{tag:None} for name,tag in zip(names,("b14000","0.32.5","0.33.0"))}
        rows = nights.table(book,dict(machine="Mac16,9"),MAC,[rule(runtime=names)],tags,[])
        key, row = max(rows.items(),key=lambda pair:len(pair[1].cells))
        first, failed, fresh = dict.fromkeys(n for n,_,_ in row.cells)
        expected = [(n,f) for n,_,f in row.cells if n==first]
        build = next(b for n,b,_ in row.cells if n==fresh)
        def needed(entry,*args):
            if entry["id"]==failed: raise ValueError("archive unavailable")
            return {}
        args, answer = run.preview(start=now,end=now+timedelta(hours=4),dry_run=False,on=None), dict(waiting=[],given_up=[])
        with TemporaryDirectory() as folder, patch.object(fetch,"needed",return_value={}), patch.object(releases,"needed",needed), \
                patch.object(week,"build_time"), patch.object(week,"machine"), patch.object(nights,"prepare",lambda w:w):
            nights.schedule(args,book,MAC,rows,[("age",key,None,None)],0,{},Path(folder)/"next",lambda o,opened:started.append(o) or True,
                            answer,latest={(key,fresh,build):standard.night(now)},whole={key:standard.night(now)})
        self.assertEqual([expected],[[(r["asked"]["runtime"],r["asked"]["file"]) for r in o["wanted"]["rows"]] for o in started],answer)

    def test_selected_trials_after_separating_files(self):
        for machine,host,name in (("AMD Ryzen 7 5800X 8-Core Processor","linux-x64","llama.cpp"),
                                  ("Mac16,9",MAC,SWIFT),("iPhone19,2","ios-arm64",SWIFT)):
            with self.subTest(machine=machine):
                facts = dict(machine=machine,cores=8)
                _,rules = nights.here(self.book,facts,host)
                old,new = ("0.33.0","0.33.1") if name==SWIFT else ("b14000","b14001")
                rows = nights.table(self.book,facts,host,rules,{name:{old:None,new:None}},[])
                trials = {k for k,row in rows.items() if name in row.trials}
                self.assertTrue(trials)
                group = [dict(cause=dict(old=old,new=new),wanted=rows[k].plan(name)) for k in trials]
                self.assertEqual((trials,[]),nights.selected_trials(self.book,name,group,host,facts,[],set()))

    def test_shipped_commands(self):
        def commands(doc, row):
            with redirect_stdout(io.StringIO()) as out:
                run.launch(SimpleNamespace(), doc, row["asked"], None, Path("question.txt"), a, None, None)
            return out.getvalue()
        for machine in self.book["machines"].values():
            system = next(s for s,kind in run.KINDS.items() if kind == machine["kind"])
            host = system + ("-x64" if system in ("windows","linux") else "-arm64")
            facts = dict(machine=machine["id"], cores=8)
            _, rules = nights.here(self.book,facts,host)
            if not rules: continue
            a = run.preview(on="phone" if system in ("ios","android") else None)
            tags = {name:dict.fromkeys(("b14000","b14001") if name=="llama.cpp" else ("v1.0","v1.1"))
                    for name,e in self.book["runtimes"].items() if host in e.get("programs",{}) and not e.get("runner")}
            rows = nights.table(self.book,facts,host,rules,tags,[])
            self.assertTrue(rows)
            for key,row in rows.items():
                for trial,items in [(None,row.cells),*row.trials.items()]:
                    with self.subTest(machine=machine["id"], row=key, trial=trial):
                        before = [commands(doc,r) for doc,r in items.values()]
                        joined = row.plan(trial)
                        self.assertEqual(before,[commands(joined,r) for r in joined["rows"]])

    def test_linux_executorch(self):
        host, facts = "linux-x64", dict(machine="linux-x64", cores=8)
        _, rules = nights.here(self.book, facts, host)
        tags = {"executorch":{"v1.7.0":None, "v1.8.0":None}}
        row, = nights.table(self.book, facts, host, rules, tags, []).values()
        trial = row.plan("executorch")["rows"]
        self.assertEqual(row.days, 7)
        self.assertEqual({r["asked"]["release"] for r in trial}, set(tags["executorch"]))
        for r in trial:
            q = r["asked"]
            self.assertEqual((q["model"], q["task"], q["processor"], q["settings"]["threads"]), (MODEL, CHAT, "cpu", 6))
            self.assertIn("xnnpack", q["file"])
        entry = self.book["runtimes"]["executorch"]
        page = [dict(tag_name=f"{system}-executorch-v1.7.0", assets=[dict(name=f"executorch-v1.7.0-{platform}-xnnpack.tar.gz")])
                for system,platform in (("android","android-arm64"), ("macos","macos-arm64"), ("linux",host))]
        page.append(dict(tag_name="macos-executorch-v1.7.0-mlx", assets=[dict(name="mlx.tar.gz")]))
        with patch.object(releases, "request", return_value=page):
            _, files = releases.catalog(entry)["v1.7.0"]
        self.assertEqual(len(files), 3)
        for platform in ("android-arm64", "mac-arm64", host):
            archive, = releases.archives(entry["programs"][platform], "v1.7.0", files)
            self.assertIn(platform.replace("mac-", "macos-"), archive[0])
        self.assertNotIn("linux-arm64", entry["programs"])

    def test_native_text_and_engine_tokens(self):
        host, facts = "linux-x64", dict(machine="linux-x64",cores=8)
        self.book["facts"]["prompt"]["usual"] = "text"
        tags = {name:{"v1":None} for name in ("llama.cpp","litert-lm")}
        rules = [rule("kind:Linux",processor="cpu",task=test_source.NATIVE,runtime=name) for name in tags]
        row, = nights.table(self.book,facts,host,rules,tags,[]).values()
        for _ in range(2):
            doc = row.plan()
            self.assertEqual(run.native_text(1024),doc["lines"]["tasks"][test_source.NATIVE]["text"])
            row.cells = dict(reversed(list(row.cells.items())))

    def test_conflicting_lines(self):
        for table in ("models","runtimes","files","tasks"):
            row = nights.Row(7)
            for tag in ("v1","v2"):
                q = dict(model="m",file="m",runtime="m",task="m",release=tag,settings={})
                lines = dict(machine={},facts={},**{table:{"m":dict(label=tag)}})
                row.cells[tag] = dict(lines=lines,days={"m":{tag:None}}), dict(asked=q,launches=[{}])
            with self.subTest(table=table), self.assertRaisesRegex(ValueError,table):
                row.plan()

    def test_windows_archives(self):
        host, facts = "windows-x64", dict(machine="Windows laptop")
        _, rules = nights.here(self.book,facts,host)
        catalog = {tag:(releases.describe(tag),[(f"llama-{tag}-bin-win-{build}-x64.zip",)])
                   for tag,build in (("b14000","cpu"),("b14001","vulkan"))}
        def offered(line):
            jobs = [("llama.cpp",[],line,None)]
            with patch.object(releases,"catalog",return_value=catalog), patch.object(nights,"schedule") as schedule:
                nights.follow(run.preview(start=week.now(),page=Path("no_page")),self.book,facts,host,rules,jobs,{"llama.cpp":[]},
                              None,{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[])
            rows = schedule.call_args.args[3]
            return {(b,r["asked"]["release"]) for row in rows.values() for (_,b,_),(_,r) in row.cells.items()}
        self.assertEqual({("cpu","b14000"),("vulkan","b14001")},offered(None))
        self.assertEqual({("cpu","b14000")},offered(dict(release="b14000")))

    def test_cut_release_cache(self):
        host, facts = "linux-x64", dict(machine="a server")
        _, rules = nights.here(self.book,facts,host)
        names = ("llama.cpp","litert-lm")
        jobs = [(name,[],None,None) for name in names]
        now = week.now()
        a = run.preview(start=now,end=now+timedelta(hours=4),dry_run=True)
        with TemporaryDirectory() as folder, patch.dict(os.environ,BENCH_CACHE=folder):
            with patch.object(releases,"urlopen",return_value=io.BytesIO(b"[]")):
                releases.known(self.book["runtimes"]["llama.cpp"])
            path, = (Path(folder)/"answers").glob("*.json")
            with patch.object(releases,"urlopen",return_value=io.BytesIO(
                    b'{"releases":{"0.21.0":[{"filename":"a.whl","url":""}]}}')):
                releases.known(self.book["runtimes"]["litert-lm"])
            for text in ("[","["*10000+"]"*10000):
                path.write_text(text)
                ans = dict(waiting=[],given_up=[])
                with patch.object(releases,"urlopen",side_effect=OSError), redirect_stderr(io.StringIO()):
                    nights.follow(a,self.book,facts,host,rules,jobs,dict.fromkeys(names,[]),None,{},{},{},
                                  Path(folder)/"next",None,ans,[])
                self.assertTrue(any(line.startswith("First:") for line in a.summary),a.summary)
                self.assertEqual(str(ans["waiting"]).count(str(path)),1)
                self.assertEqual(text,path.read_text())

    def test_an_installed_release_without_its_archive(self):
        host, facts = "linux-x64", dict(machine="PowerEdge R720")
        _, rules = nights.here(self.book,facts,host)
        catalog = {"b14001":(releases.describe("b14001"),[("llama-b14001-bin-ubuntu-x64.tar.gz",)]),"b14000":(releases.describe("b14000"),[])}
        for held,tags in ((True,{"b14000","b14001"}),(False,set())):
            with patch.object(releases,"catalog",return_value=catalog), patch.object(releases,"is_here",return_value=held), \
                    patch.object(nights,"schedule") as schedule:
                nights.follow(run.preview(start=week.now(),page=Path("no_page")),self.book,facts,host,rules,[("llama.cpp",[],dict(release="b14000"),None)],{"llama.cpp":[]},
                              None,{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[])
            found = {tag for row in schedule.call_args.args[3].values() for tag in row.tags.get("llama.cpp",())}
            self.assertEqual(tags,found)

    def test_one_build_is_installed(self):
        host, facts = "windows-x64", dict(machine="Windows laptop")
        _, rules = nights.here(self.book,facts,host)
        new = [(f"llama-b14001-bin-win-{build}-x64.zip",) for build in ("cpu","vulkan")]
        catalog = {"b14001":(releases.describe("b14001"),new),"b14000":(releases.describe("b14000"),[])}
        for held in ("cpu","vulkan"):
            with patch.object(releases,"catalog",return_value=catalog), patch.object(nights,"schedule") as schedule, \
                    patch.object(releases,"is_here",lambda entry,name,host:entry["programs"][host].get("build")==held):
                nights.follow(run.preview(start=week.now(),page=Path("no_page")),self.book,facts,host,rules,[("llama.cpp",[],dict(release="b14000"),None)],{"llama.cpp":[]},
                              None,{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[])
            found = {(b,r["asked"]["release"]) for row in schedule.call_args.args[3].values() for (_,b,_),(_,r) in row.cells.items()}
            self.assertEqual({(held,"b14000")},found)

    def test_one_answer_for_every_build(self):
        entry = self.book["runtimes"]["llama.cpp"]
        page = [dict(tag_name="b14000",published_at="2027-01-01T00:00:00Z",assets=[])]
        with patch.object(releases,"request",return_value=page) as asked, releases.one_run():
            for build in ("cpu","vulkan"): week.published(run.engines.on(entry,"windows-x64",build),"windows-x64",{build},self.book,True,print)
        self.assertEqual(1,asked.call_count)

    def test_phone_archives(self):
        host, facts = "android-arm64", dict(machine="Pixel 8a")
        _, rules = nights.here(self.book,facts,host)
        catalog = {tag:(releases.describe(tag),[(f"llama-{tag}-bin-android-arm64{suffix}.tar.gz",) for suffix in files])
                   for tag,files in (("b14000",["","-snapdragon"]),("b14001",["-snapdragon"]))}
        jobs = [("llama.cpp",[],dict(release="b14000"),None)]
        with patch.object(releases,"catalog",return_value=catalog), patch.object(nights,"schedule") as schedule:
            nights.follow(run.preview(start=week.now(),page=Path("no_page")),self.book,facts,host,rules,jobs,{"llama.cpp":[]},
                          None,{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[])
        rows = schedule.call_args.args[3]
        self.assertTrue(rows)
        for row in rows.values():
            self.assertEqual(["b14000","b14001"],list(row.tags["llama.cpp"]))

    def test_added_phone_files(self):
        host, facts = "android-arm64", dict(machine="phone")
        for _,line in add.new_nights(self.book,[], "gemma-4-e4b-it"):
            self.book["nights"][line["id"]] = line
        _, rules = nights.here(self.book,facts,host)
        tags = {name:{"v1":None} for name in ("llama.cpp","litert-lm")}
        say = []
        rows = nights.table(self.book,facts,host,rules,tags,say)
        files = [self.book["files"][f] for row in rows.values() for _,_,f in row.cells
                 if self.book["files"][f]["model"]=="gemma-4-e4b-it"]
        self.assertEqual({"4"}, {f["facts"]["bits"] for f in files})
        self.assertLessEqual(max(f["bytes"] for f in files),4_535_463_776)
        self.assertEqual(1," ".join(say).count("4535463776"))

    def test_android_gpu_file(self):
        book = self.book
        gguf = book["files"][MODEL+"/gguf/Q4_0"]
        lite = book["files"][MODEL+"/litertlm/Qwen3-0.6B_dynamic_wi4b32_afp32"]
        lite["made_for"] = [dict(processor="gpu")]
        book["files"] = {f["id"]:f for f in (gguf, lite)}
        book["nights"] = {}
        rules = [r for _,r in add.new_nights(book, [], MODEL) if r["machine"]=="kind:Android"]
        # No rule compares the releases of these two here, so each gets one, on the first processor that it can use.
        self.assertEqual([("cpu",["llama.cpp"]),("gpu",["litert-lm"])], [(r["when"]["processor"],r["when"]["runtime"]) for r in rules if r.get("trial")])
        tags = {name:{...:None} for name in ("llama.cpp","litert-lm")}
        rows = nights.plans(book, dict(machine="phone",chip="Exynos 2600"), "android-arm64", [r for r in rules if not r.get("trial")], tags, [])
        self.assertEqual({("cpu","llama.cpp"),("gpu","litert-lm")},
                         {(r["asked"]["processor"],r["asked"]["runtime"]) for _,_,r in rows})

    def test_android_processors(self):
        cpu = dict(model="tiny",kind="litertlm",facts=dict(bits="4"),bytes=100,made_for=[dict(processor="cpu")])
        gpu = dict(cpu,facts=dict(bits="8"),made_for=[dict(processor="gpu")])
        def choices(*files):
            rows = [("files",f) for f in files]
            when, = (r["when"] for _,r in add.new_nights(self.book,rows) if r["id"]=="new-tiny-android")
            return when["processor"], when["bits"]
        self.assertEqual((["cpu","gpu"],["4","8"]),choices(gpu,cpu,dict(gpu,bytes=5_000_000_000)))
        self.assertEqual(("gpu",["8"]),choices(gpu))
        self.assertEqual(("cpu",["4"]),choices(cpu))

    def test_a_new_model_keeps_no_standard(self):
        """A phone has one standard for all its processors. A new model asks a program for a processor only where a rule compares its releases on it."""
        book = read_lists.read()
        one = dict(model="tiny",facts=dict(bits="4"),bytes=100)
        files = [("files",dict(one,kind="gguf",id="g")),("files",dict(one,kind="litertlm",id="l"))]
        with redirect_stderr(io.StringIO()) as said:
            rows = {r["id"]:r for _,r in add.new_nights(book,files) if r["id"].startswith("new-tiny-android")}
        self.assertEqual({"new-tiny-android":("kind:Android","cpu",None),"new-tiny-android-gpu":("kind:Android","gpu",["litert-lm"]),
                          "new-tiny-android-gpu-SM-S942Q":("SM-S942Q","gpu",["llama.cpp"])},
                         {k:(r["machine"],r["when"]["processor"],r["when"].get("runtime")) for k,r in rows.items()})
        self.assertIn("llama.cpp is asked for on the gpu of SM-S942Q only",said.getvalue())
        self.assertNotIn("litert-lm",said.getvalue())

    def test_android_npu_only(self):
        self.book["nights"] = {}
        file = dict(model="tiny",kind="gguf",facts=dict(bits="4"),bytes=100,made_for=[dict(processor="npu")])
        rules = add.new_nights(self.book,[("files",file)])
        self.assertEqual([("new-tiny-android","npu"),("new-tiny-android-trial","npu")],
                         [(r["id"],r["when"]["processor"]) for _,r in rules if r["machine"]=="kind:Android"])

    def test_mac_file_limit(self):
        book, say = self.book, []
        book["machines"]["Mac17,14"]["max_file_bytes"] = 13_000_000_000
        book["models"]["large"] = dict(id="large",label="Large")
        book["files"] = {}
        for kind in ("gguf","litertlm"):
            key = "large/model."+kind
            book["files"][key] = {"id":key,"model":"large","kind":kind,"from":"hf:example/"+key,
                                  "facts":dict(bits="4"),"bytes":18_000_000_000}
            book._locations["files",key] = "files.jsonl:1"
        tags = {name:{...:None} for name in ("llama.cpp","litert-lm")}
        def planned(machine, line):
            rows = nights.plans(book,dict(machine=machine),MAC,[line],tags,say)
            return sorted(r["asked"]["file"] for _,_,r in rows)
        files = sorted(book["files"])
        by_kind = rule("kind:Mac",model="large")
        self.assertEqual(files,planned("Mac17,14",rule("Mac17,14",model="large")))
        self.assertEqual(files,planned("Mac16,9",by_kind))
        self.assertEqual([],planned("Mac17,14",by_kind))
        self.assertEqual(["Skipping large 4 bit on gpu (smallest file 18000000000 bytes, limit 13000000000 bytes)."],say)
        for f in book["files"].values(): del f["bytes"]
        self.assertEqual(files,planned("Mac17,14",by_kind))      # the list does not say that they are too large

    def test_phone_file_limit(self):
        book, host, facts = self.book, "android-arm64", dict(machine="SM-S942Q")
        book["machines"]["SM-S942Q"]["max_file_bytes"] = 1_000_000_000
        file = book["files"][MODEL+"/litertlm/Qwen3-0.6B_dynamic_wi4b32_afp32"]
        file["bytes"] = 1_000_000_001
        book["files"] = {file["id"]:file}
        tags, say = {"litert-lm":{...:None}}, []
        kind = rule("kind:Android", processor="cpu")
        named = rule("SM-S942Q", processor="cpu")
        rows = nights.plans(book,facts,host,[kind,kind,named],tags,say)
        self.assertEqual([named],[line for line,_,_ in rows])
        self.assertEqual([f"Skipping {MODEL} 4 bit on cpu (smallest file 1000000001 bytes, limit 1000000000 bytes)."],say)
        with redirect_stderr(io.StringIO()):
            run.make_plan(run.preview(model=[MODEL],task=[CHAT]),facts,host,book,tags)
        file["bytes"] = 4_535_463_777
        book["machines"]["SM-S942Q"]["max_file_bytes"] = 5_000_000_000
        self.assertFalse(list(nights.plans(book,facts,host,[kind,named],tags,[])))

    def test_split_gguf_phone_limit(self):
        book, facts = self.book, dict(machine="SM-S942Q")
        file = book["files"][MODEL+"/gguf/Q4_0"]
        book["files"] = {file["id"]:file}
        with TemporaryDirectory() as folder:
            first = Path(folder)/"model-00001-of-00002.gguf"
            first.write_bytes(b"one")
            first.with_name("model-00002-of-00002.gguf").write_bytes(b"two!")
            file.update({"from":str(first),"bytes":3})
            rules = [rule("kind:Android",processor="cpu")]
            for limit, count in ((6,0),(7,1)):
                book["machines"]["SM-S942Q"]["max_file_bytes"] = limit
                rows = nights.plans(book,facts,"android-arm64",rules,{"llama.cpp":{...:None}},[])
                self.assertEqual(count,len(list(rows)))


class FileLimit(unittest.TestCase):
    def setUp(self):
        book = self.book = read_lists.read(Path(__file__).with_name("lists"))
        book["machines"]["Mac17,14"]["max_file_bytes"] = 100
        self.gguf = book["files"][MODEL+"/gguf/Q4_0"]
        self.other = book["files"][MODEL+"/gguf/Q4_K_M"]
        self.lite = book["files"][MODEL+"/litertlm/Qwen3-0.6B_dynamic_wi4b32_afp32"]
        book["files"] = {f["id"]:f for f in (self.gguf,self.lite)}
        self.gguf["bytes"], self.lite["bytes"] = 100, 102
        self.say = []

    def planned(self, *rules):
        tags = {name:{...:None} for name in ("llama.cpp","litert-lm")}
        rows = nights.plans(self.book,dict(machine="Mac17,14"),MAC,rules or [rule()],tags,self.say)
        return sorted(r["asked"]["file"] for _,_,r in rows)

    def test_two_percent_over(self):
        self.gguf["made_for"] = [dict(processor="gpu")]
        self.assertEqual(sorted(self.book["files"]),self.planned(rule(processor=["gpu","cpu"])))
        self.assertEqual([f"Skipping {MODEL} 4 bit on cpu (smallest file 102 bytes, limit 100 bytes)."],self.say)

    def test_smallest_over(self):
        self.gguf["bytes"] = 103
        self.assertEqual([],self.planned(rule(task=[CHAT,LONG])))
        self.assertEqual([f"Skipping {MODEL} 4 bit on gpu (smallest file 102 bytes, limit 100 bytes)."],self.say)

    def test_unknown_size(self):
        del self.gguf["bytes"]
        self.assertEqual([],self.planned())
        del self.lite["bytes"]
        self.assertEqual(sorted(self.book["files"]),self.planned())

    def test_named_machine(self):
        named = rule(["kind:Mac","Mac17,14"],runtime="litert-lm")
        self.assertEqual(sorted([self.gguf["id"],self.lite["id"],self.lite["id"]]),self.planned(rule(),named))
        self.assertEqual([],self.say)

    def test_no_substitute(self):
        self.gguf["bytes"], self.other["bytes"] = 101, 99
        self.book["files"][self.other["id"]] = self.other
        self.assertEqual([],self.planned())
        self.lite["bytes"] = 100
        self.assertEqual(sorted([self.gguf["id"],self.lite["id"]]),self.planned())


class Clock(unittest.TestCase):
    def test_phone_rules_need_a_primary(self):
        book = read_lists.read()
        helper = book["files"]["gemma-4-e4b-it/gguf/mtp-gemma-4-E4B-it"]
        files = [("files",dict(helper,model="new"))]
        def phones():
            return {r["machine"]:r["when"]["bits"] for _,r in add.new_nights(book,files)
                    if r["machine"] in ("kind:Android","kind:iPhone")}
        self.assertEqual({},phones())
        files.append(("files",dict(model="new",kind="gguf",facts=dict(bits="4"),bytes=100)))
        self.assertEqual({"kind:Android":["4"],"kind:iPhone":["4"]},phones())

    def test_local_phone_rules(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"model.gguf"
            path.write_bytes(b"abc")
            f = {"from":str(path),"model":"new","kind":"gguf","facts":dict(bits="4")}
            rules = {r["machine"] for _,r in add.new_nights(read_lists.read(),[("files",f)])}
            self.assertTrue({"kind:Android","kind:iPhone"} <= rules)

    def test_the_library_of_a_release_is_no_build_to_skip(self):
        """What an Android program measured tonight is left out, whatever library its release came with."""
        book = read_lists.read()
        name, tag = "onnxruntime-genai", "0.21.0"
        book["packages"][name+"-android", tag] = dict(packages={name:tag, "onnxruntime-android":"1.33.0"})
        tags = {name:{tag:None}, "llama.cpp":{"b12345":None}}
        trial = book["nights"]["android-trial"]
        trial["when"].update(runtime=[name, "llama.cpp"])
        rows = nights.table(book, dict(machine="phone"), "android-arm64", [trial], tags, [])
        row, = (r for r in rows.values() if name in {n for n,_,_ in r.cells})
        names = lambda w: {r["asked"]["runtime"] for r in w["rows"]}
        self.assertEqual({name, "llama.cpp"}, names(row.plan()))
        self.assertEqual({"llama.cpp"}, names(row.plan(None, {(name, None)})))

    def test_trial_build_not_offered(self):
        book, say = read_lists.read(), []
        name, tag = "onnxruntime-genai", "0.21.0"
        book["packages"][name+"-android", tag] = dict(packages={name:tag, "onnxruntime-android":"1.33.0"})
        trial = book["nights"]["android-trial"]
        trial["when"].update(runtime=name, build="ort1.32.0")
        rules = [trial, book["nights"]["android-onnx"], rule("kind:Android", processor="cpu", runtime="llama.cpp")]
        tags = {name:{tag:None}, "llama.cpp":{"b12345":None, "b12346":None}}
        rows = nights.table(book, dict(machine="phone"), "android-arm64", rules, tags, say)
        self.assertIn("llama.cpp", {rt for row in rows.values() for rt in row.trials})
        self.assertFalse(any(name in row.trials for row in rows.values()))
        self.assertIn("android-trial", " ".join(say))

    def test_phone_sizes(self):
        book = read_lists.read()
        def rules(size):
            files = [("files",dict(model="new",kind="gguf",facts=dict(bits=b),bytes=n)) for b,n in (("4",size),("8",2*size))]
            return {r["machine"]:r["when"]["bits"] for _,r in add.new_nights(book,files)}
        small = rules(2_000_000_000)
        self.assertEqual(["4"],small["kind:iPhone"])
        self.assertEqual(["4","8"],small["kind:Android"])
        for size in (0,5_000_000_000):
            self.assertEqual({"kind:Mac","kind:Windows","kind:Linux"},set(rules(size)))

    def test_nearest_measurement(self):
        q = dict(runtime="one",file="a",processor="cpu",task=CHAT,settings={})
        make = lambda q: dict(asked=q,wants=dict(numbers=[],answer=False),launches=[])
        doc = dict(machine="desk",unit="first",lines=dict(files={"a":dict(bytes=55),"b":dict(bytes=55)}))
        times = {key:[1,5,45] for key in week.neighbours(doc,make(q))}
        self.assertEqual(5,week.seconds(doc,make(dict(q,task=LONG)),times))
        self.assertEqual(5,week.seconds(doc,make(dict(q,file="b",runtime="two")),times))
        self.assertAlmostEqual(30,week.seconds(dict(doc,unit="second"),make(q),times),places=3)

    def test_time_of_this_build(self):
        q = dict(runtime="one",file="a",processor="gpu",task=CHAT,settings=dict(build="cuda"))
        row = dict(asked=q,wants=dict(numbers=[],answer=False),launches=[])
        doc = dict(machine="desk",rest=30,lines=dict(files={"a":dict(bytes=55)}))
        times = {key:[1500] for key in week.neighbours(doc,row)}
        times[week.pace_of(doc,q)] = [.01]
        self.assertEqual(1530,week.seconds(doc,row,times,minimum=True))
        for change in (dict(runtime="two"),dict(processor="cpu"),dict(settings=dict(build="vulkan"))):
            other = dict(row,asked=dict(q,**change))
            self.assertEqual(30,week.seconds(doc,other,times,minimum=True))
            self.assertEqual(30+week.guess(doc,q),week.seconds(doc,other,times))

    def test_guess_follows_this_computer(self):
        q = dict(file="a",task="t",tokens=256,replies=5,processor="gpu",runtime="rt",settings={})
        doc = dict(machine="box",lines=dict(files={"a":dict(bytes=1.6e10),"b":dict(bytes=4e8)},tasks={"t":dict(prompt_tokens=1024)}),rows=[])
        row,slow = (dict(asked=dict(q,processor=p),wants=dict(numbers=[],answer=None),launches=[]) for p in ("gpu","cpu"))
        full,times = week.guess(doc,q),{}
        self.assertEqual(full,week.seconds(doc,row,times))
        times[week.pace_of(doc,q)] = [.05,.1]
        self.assertAlmostEqual(full*.2,week.seconds(doc,row,times))
        self.assertEqual(full,week.seconds(doc,slow,times))
        times[week.pace_of(doc,q)].append(3)
        self.assertEqual(full,week.seconds(doc,row,times))

    def test_first_guess(self):
        task = dict(prompt_tokens=1024)
        def guess(size,**q): return week.guess(dict(lines=dict(files={"a":dict(bytes=size)},tasks={"t":task})),dict(dict(file="a",task="t",tokens=256),**q))
        self.assertEqual(300,guess(None))
        small,large = guess(4e8),guess(1.6e10)
        self.assertTrue(30<small<45,small)
        self.assertTrue(250<large<400,large)
        self.assertLess(small,guess(4e8,replies=3))

    def test_first_night(self):
        rows = {k:nights.Row(7) for k in range(120)}
        jobs,_,_ = nights.due(rows,[],None,{},{},date.today(),None,[],[])
        for launches, count in ((1,105),(3,35)):
            window, measured = nights.Window(210), []
            for reason,k,name,_ in window.order(jobs):
                if window.fits(reason,k,name,2*launches):
                    window.take(reason,2*launches)
                    measured.append(k)
            self.assertEqual(list(range(count)),measured)
            self.assertEqual((0,120-count,[count,None]),(window.left,window.later,window.held))

    def test_age_before_the_rest(self):
        jobs = [(why,k,None,None) for k,why in enumerate(("new","new","trial","trial","age"))]
        window, measured = nights.Window(8), []
        for job in window.order(jobs):
            if window.fits(*job[:3],2):
                window.take(job[0],2)
                measured.append(job[1])
        self.assertEqual([0,1,2,4],measured)        # the first comparison of a night goes, however much of its half is left
        self.assertEqual([3,None],window.held)

    def test_a_comparison_on_a_short_night(self):
        """It is longer than half of the night, and every row of the list is due. A second one waits for them, and one that fits no night does too."""
        def night(total,*costs):
            jobs = [(why,k,None,None) for k,(why,_) in enumerate(costs)]
            window, measured = nights.Window(total), []
            for reason,k,name,_ in window.order(jobs):
                if window.fits(reason,k,name,costs[k][1]):
                    window.take(reason,costs[k][1])
                    measured.append(k)
            return measured
        self.assertEqual([0,2],night(6,("trial",4),("trial",1),("age",2),("age",2)))
        self.assertEqual([0,2,1],night(7,("trial",4),("trial",1),("age",2)))
        self.assertEqual([1,2],night(6,("trial",7),("age",3),("age",3)))
        self.assertEqual([1],night(6,("new",4),("age",3)))      # a new row has no such right

    def test_long_row_keeps_its_place(self):
        first = date(2026,1,1)
        rows = {k:nights.Row(7,trials={"one":{}}) for k in range(7)}
        rows[LONG] = nights.Row(7)
        last, held, ran = dict.fromkeys(rows,first-timedelta(days=10)), None, []
        for day in range(60):
            today = first+timedelta(days=day)
            for row in rows.values(): row.tags = {"one":["a",str(day)]}
            for _ in range(3):
                jobs,_,_ = nights.due(rows,[],None,{},last,today,held,[],[])
                window = nights.Window(66)
                for reason,k,name,_ in window.order(jobs):
                    if last[k]==today: continue
                    cost = 28 if name else 55
                    if window.fits(reason,k,name,cost):
                        window.take(reason,cost)
                        last[k] = today
                        if k==LONG: ran.append(day)
                held = dict(queue=window.queue)
        self.assertTrue(all(any(day<=n<day+7 for n in ran) for day in range(54)),ran)

    def test_long_new_row_among_overdue_rows(self):
        today = date(2026,1,1)
        rows = {k:nights.Row(7) for k in range(10)}
        last = dict.fromkeys(rows,today-timedelta(days=10))
        rows[LONG] = nights.Row(7)
        held = None
        for _ in range(3):
            jobs,_,_ = nights.due(rows,[],None,{},last,today,held,[],[])
            window = nights.Window(66)
            for reason,k,name,_ in window.order(jobs):
                cost = 55 if k==LONG else 28
                if window.fits(reason,k,name,cost):
                    window.take(reason,cost)
                    last[k] = today
            held = dict(queue=window.queue)
        self.assertIn(LONG,last)

    def test_ninety_nights(self):
        # Each engine or release in a row costs 2.1 minutes. Offer a batch of twelve pairs each week.
        rows, first = {}, date(2026,1,1)
        def add(count,days):
            for _ in range(count):
                row = rows[len(rows)] = nights.Row(days)
                row.cells["one",None,"f"] = None
                if len(rows)<=12: row.trials["one"] = {}
        add(110,7)
        add(60,28)
        last = dict.fromkeys(rows,first-timedelta(days=1))
        worst = {7:0,28:0}
        held = None
        for n in range(90):
            today = first+timedelta(days=n)
            if n in (20,27,34): add(6,28)
            tags = {"one":["a","b"] if n%7==0 else ["a"]}
            for row in rows.values(): row.tags = tags
            jobs,_,_ = nights.due(rows,[],None,{},last,today,held,[],[])
            window = nights.Window(270)
            for job in window.order(jobs):
                reason,k,name,_ = job
                if last.get(k)==today: continue
                cost = 2.1*(2 if name else 3)
                if window.fits(reason,k,name,cost):
                    window.take(reason,cost)
                    last[k] = today
            held = window.held
            if n>=14:
                for k,row in rows.items():
                    worst[row.days] = max(worst[row.days], (today-last[k]).days)
        self.assertEqual({7:6,28:23},worst)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import in_parts
    sys.exit(in_parts.main())
