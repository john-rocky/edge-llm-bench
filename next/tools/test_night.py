"""Measure with the local MLX stand-ins, then read the result from a bare remote."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timedelta
import io, json, os, shlex, shutil, subprocess as sp, sys, tempfile, time, unittest, urllib.error
from pathlib import Path
from unittest.mock import patch

import night
import door, second_evening
import test_source, test_week, week, places

TOP = night.ROOT
REF = "refs/heads/bench/daily"
weekly_call = week.call

def git(*args,cwd=None):
    return sp.check_output(["git",*args],cwd=cwd,stderr=sp.PIPE).decode().strip()


class Rules(unittest.TestCase):
    def test_as_in_scripts(self):
        """The checks of scripts/ and these refuse the same things for as long as both are here."""
        sys.path.append(str(TOP/"scripts"))
        try: import dashboard_post, session_check
        except ImportError as why: self.skipTest(str(why))
        from next.tools import rules
        for k in ("BIG_FILE_BYTES","WEIGHT_TRACE_EXT","BINARY_MAGIC","SECRET_RES"): self.assertEqual(getattr(session_check,k),getattr(rules,k))
        self.assertEqual(dashboard_post.LOGCAT_FORMS,rules.LOGCAT_FORMS)
        self.assertEqual(dashboard_post.app_forms(),rules.app_forms())
        self.assertEqual(dashboard_post.name_forms("ann"),rules.name_forms("ann"))

class SendTasks(unittest.TestCase):
    def test_record_must_also_match(self):
        with tempfile.TemporaryDirectory() as home:
            row = dict(task="short-chat",passes=[])
            (Path(home)/"record.json").write_text(json.dumps(row))
            with self.assertRaisesRegex(night.LocalTask, "short-chat"):
                list(night.files(Path(home),[],{"devices":{}},["native-benchmark-*"]))

    def test_keep_mixed_sitting_until_next_send(self):
        ready = []
        def finish(args, state):
            self.assertNotIn("--send-task",args)
            state["ready"] = ready
            return 0
        def local(*args, **kw):
            if args[0]=="version": return "git version 2.40"
            return "tree" if args[0]=="write-tree" else ""
        with tempfile.TemporaryDirectory() as home, patch.object(night,"busy",return_value=None), \
                patch.object(night,"wait",return_value=True), patch.object(week,"main",finish), \
                patch.object(night,"upstream",return_value=("origin","ref","track")), \
                patch.object(night,"fetch",return_value="tip"), patch.object(night,"advance",return_value="Using tip"), \
                patch.object(night,"checks",return_value=[]), patch.object(night,"git",side_effect=local), \
                patch("other_repository.guard",return_value=None), redirect_stdout(io.StringIO()) as out:
            before = Path.cwd()
            os.chdir(home)
            try:
                for tag, tasks in [("1",["native-benchmark-20x128"]), ("2",["native-benchmark-20x128","short-chat"])]:
                    folder = Path("group-"+tag)
                    folder.mkdir()
                    ready.append((folder,dict(id=tag,wanted=dict(machine="desk"),cause=dict(runtime="cpu",new=tag))))
                    plan = dict(machine="desk",week=tag,made="2026-12-01",lines=dict(machine={}),
                                rows=[dict(asked=dict(task=t)) for t in tasks])
                    (folder/"plan.json").write_text(json.dumps(plan))
                    (folder/"events.jsonl").write_text('{"what":"closed"}\n')
                    (folder/"record.json").write_text(json.dumps(dict(task=tasks[0],passes=[])))
                send = ["--until","17:00","--send"]
                self.assertEqual(0,night.main([*send,"--send-task","long-context-*","native-benchmark-*"]),out.getvalue())
                sent = Path("mine/sent.txt")
                self.assertEqual(["group-1"],sent.read_text().splitlines())
                self.assertRegex(next(Path("mine/logs").glob("*.log")).read_text(),r"group-2 .*short-chat .*--send-task")
                self.assertEqual(0,night.main(send),out.getvalue())
                self.assertEqual(["group-1","group-2"],sent.read_text().splitlines())
            finally:
                os.chdir(before)


class Nights(unittest.TestCase):
    def setUp(self):
        lab = self.lab = test_source.Weeks()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        self.root = lab.root
        self.addCleanup(os.chdir,Path.cwd())
        self.one,self.two,self.remote = (self.root/name for name in ("first clone","second","public.git"))
        lab.stack.enter_context(patch.dict(os.environ, HOME=str(self.root),USERPROFILE=str(self.root),
            GIT_AUTHOR_NAME="Bench",GIT_AUTHOR_EMAIL="bench@example.invalid",GIT_COMMITTER_NAME="Bench",
            GIT_COMMITTER_EMAIL="bench@example.invalid",BENCH_SOURCE=str(TOP),GIT_CONFIG_NOSYSTEM="1",GIT_ALLOW_PROTOCOL="file"))
        self.one.mkdir()
        os.chdir(self.one)
        git("init","-q","-b","local")
        shutil.copy(TOP/".gitignore",".")
        Path("notes").write_text("first")
        git("add",".")
        git("commit","-qm","first")
        git("init","--bare","-q",self.remote)
        git("remote","add","public",self.remote)
        git("push","-q","-u","public","HEAD:"+REF)
        git("clone","-q","-b","bench/daily",self.remote,self.two)
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                return cls.fromtimestamp(lab.clock().timestamp(),tz)
        lab.stack.enter_context(patch.object(night,"datetime",Clock))

    def fire(self,day="12-04",*extra,send=True,code=0,clone=None,at="03:00"):
        clone = clone or self.one
        os.chdir(clone)
        self.lab.now = datetime.fromisoformat("2026-"+day+"T"+at+":00").astimezone().isoformat()
        self.lab.root = clone/"mine"
        args = ["--until","17:00",*(["--send"] if send else []),*extra,
                "--","--model","qwen3-0.6b","--runtime","mlx","--task",test_source.CHAT]
        with redirect_stdout(io.StringIO()) as out,redirect_stderr(out),patch.object(night,"ROOT",clone):
            result = night.main(args)
        self.log = clone/"mine/logs"/f"2026-{day}.log"
        self.said = out.getvalue().strip()
        self.assertEqual(code,result,self.said)
        self.assertEqual(1,len(self.said.splitlines()),self.said)
        return self.said

    def public(self,*args):
        return git(*args,cwd=self.remote)

    def names(self):
        return self.public("ls-tree","--name-only",REF,"--",night.RAW).splitlines()

    def seats(self):
        return sorted(p.parent for p in Path("mine/results").glob("*/plan.json"))

    def test_private_standard_and_public_sittings(self):
        private, public = "quiet-mac", self.lab.facts["machine"]
        mine = self.one/"mine/lists"
        mine.mkdir(parents=True)
        history = mine/"standards.jsonl"
        history.write_text("".join(json.dumps(dict(runtime="mlx",machine=m,release="0.32.4"))+"\n"
                                   for m in (private,public)))
        (mine/"machines.jsonl").write_text(json.dumps(dict(id=private,label="Quiet desk",kind="Mac",public=False)))
        book = self.lab.read(TOP/"next/lists",mine)
        book.update({k:self.lab.book[k] for k in ("files","runtimes","packages")})
        # This night asks a short question alone, and a selection moves the standard only with every trial row in it.
        book["nights"] = {k:r for k,r in book["nights"].items() if not r.get("trial") or r["when"]["task"]==test_source.CHAT}
        self.lab.book = book
        self.lab.stack.enter_context(patch.dict(os.environ,BENCH_MINE=str(mine)))
        def measure(file,*args,**kw):
            return (weekly_call if file.name=="make.py" else self.lab.call)(file,*args,**kw)
        self.lab.stack.enter_context(patch.object(week,"call",measure))
        # The watch needs distinct start times to see the releases taking turns.
        ticks = iter(range(1000))
        self.lab.stack.enter_context(patch.object(test_source.run,"now",
            lambda: (self.lab.clock()+timedelta(seconds=next(ticks))).isoformat()))
        def launch(*args):
            result = self.lab.launch(*args)
            return result._replace(out=result.out.replace(b'"decode_tps": 100',b'"decode_tps": 73.4'))
        def clean(text):
            for word in (private,"Quiet desk","73.4"): self.assertNotIn(word,text)
        before = self.public("rev-list","--all")
        self.lab.facts["machine"] = private
        with patch.object(places.Here,"start",side_effect=launch):
            for day in ("12-04","12-05"):
                self.fire(day,code=1)
                self.assertIn("private machine",self.said)
        self.assertEqual(before,self.public("rev-list","--all"))
        self.assertFalse(Path("mine/sent.txt").exists())
        self.assertEqual(2,len(self.seats()))
        move = json.loads(history.read_bytes().splitlines()[-1])
        self.assertEqual("0.32.5",move["release"],self.log.read_text())
        self.assertEqual(private,move["machine"])
        self.assertIn("is the standard on "+private,self.log.read_text())
        self.assertIn("73.4 -> 73.4",Path("mine/results/orders/answers.txt").read_text())
        for path in Path("mine/page").iterdir(): clean(path.read_text(encoding="utf-8"))
        view = week.read(Path("mine/page/view.json"))
        self.assertFalse(view["numbers"] or view["rows"] or view["left_out"])

        # Both sets of sittings are ready to send. Only the public ones may go.
        self.lab.facts["machine"] = public
        with patch("next.choose.choose",side_effect=AssertionError("second build on a public machine")):
            for day in ("12-04","12-05"): self.fire(day,code=1)
        for path in Path("mine/page").iterdir(): clean(path.read_text(encoding="utf-8"))
        self.assertIn(public,Path("mine/page/index.html").read_text(encoding="utf-8"))
        self.assertEqual(2,len(self.names()))
        self.assertTrue(all(public in name for name in self.names()))
        sent = Path("mine/sent.txt").read_text().splitlines()
        self.assertEqual([p.name for p in self.seats() if week.read(p/"plan.json")["machine"]==public],sent)
        for commit in self.public("rev-list","--all").splitlines():
            clean(self.public("show","-s","--format=%B",commit))
            for path in self.public("ls-tree","-r","--name-only",commit).splitlines():
                self.assertTrue(path=="notes" or path==".gitignore" or path.startswith(night.RAW),path)
                clean(path)
                clean(self.public("show",commit+":"+path))

    def test_bad_standard_stops_only_its_processor(self):
        cpu = dict(runtime="mlx",machine="kind:Mac",processor="cpu",release="0.32.5")
        (self.root/"standards.jsonl").write_text((json.dumps(cpu)+"\n")*2)
        book = self.lab.read(TOP/"next/lists",self.root)
        self.assertFalse(book.faults)
        book.update({k:self.lab.book[k] for k in ("files","runtimes","packages")})
        book["runtimes"]["mlx"]["processors"]["cpu"] = []
        with patch("read_lists.read",return_value=book):
            self.fire(send=False,code=1)
        self.assertEqual(1,self.said.count("standards.jsonl:2: two standards"),self.said)
        folder, = self.seats()
        self.assertEqual({"gpu"},{r["asked"]["processor"] for r in week.read(folder/"plan.json")["rows"]})
        self.assertEqual("done",week.plan.state(folder)["closed"])

    def test_new_then_quiet_and_public_page(self):
        self.fire()
        self.assertIn("0.32.5",self.said)
        folder, = self.seats()
        name, = self.names()
        self.assertEqual(night.RAW+"2026-12-04-week-"+week.read(folder/"plan.json")["machine"]+"-mlx-0.32.5",name)
        self.assertEqual({p.name:p.read_bytes() for p in folder.iterdir()},
                         {p.name:p.read_bytes() for p in Path(name).iterdir()})
        before = self.public("rev-parse",REF)
        self.fire("12-05")
        self.assertIn("Measured none. Sent none",self.said)
        self.assertEqual(before,self.public("rev-parse",REF))
        self.assertEqual([folder],self.seats())
        git("pull","--ff-only",cwd=self.two)
        shutil.copytree(TOP/"next",self.two/"next",ignore=shutil.ignore_patterns("__pycache__"))
        p = sp.run([sys.executable,"-B","next/make.py","--records","results/raw","--out","mine/page"],
                   cwd=self.two,capture_output=True,env={k:v for k,v in os.environ.items() if k!="BENCH_MINE"},timeout=120)
        self.assertEqual(0,p.returncode,p.stdout+p.stderr)
        view = week.read(self.two/"mine/page/view.json")
        self.assertTrue(any(row["model"]=="qwen3-0.6b" and "mlx" in row["cells"] for row in view["rows"]))
        self.assertIn("0.32.5",[n["release"] for n in view["numbers"].values()])
        self.assertIn(b"0.32.5",(self.two/"mine/page/index.html").read_bytes())

    def rival(self,word):
        (self.two/"notes").write_text(word)
        git("commit","-qam",word,cwd=self.two)
        git("push","-q",cwd=self.two)

    def test_race_twice(self):
        real,pushes = night.git,[]
        def race(*args,**kw):
            if args[0]=="push":
                pushes.append(args)
                if len(pushes)<=2: self.rival(f"edit {len(pushes)}")
            return real(*args,**kw)
        with patch.object(night,"git",race): self.fire()
        self.assertEqual(3,len(pushes))
        self.assertEqual("edit 2",self.public("show",REF+":notes"))
        self.assertEqual("4",self.public("rev-list","--count",REF))
        self.assertEqual(1,len(self.names()))

    def test_push_stops_then_catches_up(self):
        real,pushes = night.git,[]
        def busy(*args,**kw):
            if args[0]=="push":
                pushes.append(args)
                self.rival(f"edit {len(pushes)}")
            return real(*args,**kw)
        with patch.object(night,"git",busy): self.fire(code=1)
        self.assertEqual(5,len(pushes))
        self.assertFalse(self.names())
        self.fire("12-24")
        self.assertEqual(2,len(self.names()))
        self.assertEqual("7",self.public("rev-list","--count",REF))
        self.assertEqual("edit 5",Path("notes").read_text())

    def test_push_to_another_repository_where_records_still_wait(self):
        """Fetch from the public repository, push to a fork. The fork holds the records of one night when the next one ends, and the public branch has moved on."""
        fork = self.root/"fork.git"
        git("init","--bare","-q",fork)
        git("remote","set-url","--push","public",fork)
        there = lambda *args: git(*args,cwd=fork)
        names = lambda: there("ls-tree","--name-only",REF,"--",night.RAW).splitlines()
        def public(path,sitting):
            """Somebody lays a folder on the public branch."""
            git("fetch","-q",fork,REF,cwd=self.two)
            git("pull","-q","--ff-only",cwd=self.two)
            git("read-tree","-u","--prefix="+path+"/",sitting,cwd=self.two)
            git("commit","-qm","laid by hand",cwd=self.two)
            git("push","-q",cwd=self.two)
        self.fire()                         # the fork is empty
        first, = names()
        waits = there("rev-parse",REF)
        self.assertFalse(self.names())
        self.rival("newer")
        name = first.replace("12-04","12-24").replace("0.32.5","0.33.0")
        folder = self.two/name
        folder.mkdir(parents=True)
        (folder/"plan.json").write_text("{}")
        git("add","-f",folder,cwd=self.two)
        git("commit","-qm","records of another computer",cwd=self.two)
        git("push","-q",cwd=self.two)
        self.fire("12-24")
        self.assertEqual(waits,there("rev-parse",REF+"^"))
        self.assertEqual([first,name+"-2"],names())
        self.assertEqual("newer",Path("notes").read_text())
        self.assertEqual(self.public("rev-parse",REF),git("rev-parse","HEAD"))
        # The public branch takes the first one under another name. Nobody sends it again.
        public(first+"-5",there("rev-parse",REF+":"+first))
        Path("mine/sent.txt").unlink()
        last = there("rev-parse",REF)
        self.fire("12-25")
        self.assertEqual(last,there("rev-parse",REF))
        self.assertEqual(2,len(Path("mine/sent.txt").read_text().splitlines()))
        # A commit that is not ours stops the sending, and the fork stays as it is.
        other = there("commit-tree",REF+"^{tree}","-p",REF,"-m","of somebody else")
        there("update-ref",REF,other)
        Path("mine/sent.txt").unlink()
        self.assertIn("not records",self.fire("12-26",code=1))
        self.assertEqual(other,there("rev-parse",REF))
        self.assertFalse(Path("mine/sent.txt").exists())

    def test_both_repositories_move_on_during_the_night(self):
        """The night begins with the branch of its start. Code that came since is in both repositories, and it is no reason to keep the records."""
        fork = self.root/"fork.git"
        git("clone","-q","--bare",self.remote,fork)
        sending = night.publish
        def later(*args,**kw):
            self.rival("new code of "+day)
            git("push","-q",place,"HEAD:"+REF,cwd=self.two)
            return sending(*args,**kw)
        for day,place,push in ("12-04",fork,fork),("12-24",self.remote,self.remote.as_uri()):       # two repositories, then one with two addresses
            with self.subTest(push=push):
                git("remote","set-url","--push","public",push)
                with patch.object(night,"publish",later): self.fire(day)
                there = lambda *args: git(*args,cwd=place)
                self.assertEqual(1,len(there("diff-tree","-r","--name-only","--no-commit-id",REF,"--","notes",night.RAW+"*/plan.json").splitlines()))
                self.assertEqual("new code of "+day,there("show",REF+":notes"))
                self.assertEqual(night.MESSAGE,there("log","-1","--format=%s",REF))

    def test_no_network(self):
        other = self.remote.rename(self.root/"unavailable")
        self.assertIn("fetch",self.fire(code=1))
        self.assertEqual(1,len(self.seats()))
        other.rename(self.remote)
        self.assertFalse(self.names())
        self.fire("12-05")
        self.assertIn("Measured none",self.said)
        self.assertEqual(1,len(self.names()))

    def test_no_send_then_two_releases_in_one_commit(self):
        self.fire(send=False)
        self.assertIn("--send",self.said)
        self.assertFalse(self.names())
        self.fire("12-24",send=False)
        self.assertFalse(self.names())
        self.fire("12-25")
        self.assertEqual(["0.32.5","0.33.0"],[x.split("-")[-1] for x in self.names()])
        self.assertEqual("2",self.public("rev-list","--count",REF))

    def test_half_a_sitting(self):
        # After the first record the next start reaches the runner's time limit, also one that is not counted.
        # Its finally block closes as stopped.
        def cut(*args):
            if any(Path("mine/results").glob("*/0001.json")): raise RuntimeError("stopped at the time limit")
            return self.lab.launch(*args)
        with patch.object(places.Here,"start",side_effect=cut): self.fire()
        first, = self.seats()
        self.assertTrue((first/"0001.json").exists())
        self.assertEqual("stopped",week.plan.state(first)["closed"])
        self.assertIn("time limit",self.said)
        self.assertFalse(self.names())
        self.fire("12-05")
        second = self.seats()[1]
        name, = self.names()
        self.assertEqual((second/"plan.json").read_bytes(),(Path(name)/"plan.json").read_bytes())
        self.assertIn("12-05-week",name)
        self.assertEqual("stopped",week.plan.state(first)["closed"])

    def test_iphone_permission(self):
        for flags in ([],["--make-room-on-iphone"]):
            with patch.object(week,"main",return_value=0) as measure:
                self.fire("12-04",*flags,send=False)
            args, context = measure.call_args.args
            self.assertEqual(bool(flags),context["make_room_on_iphone"])
            self.assertNotIn("--make-room-on-iphone",args)

    def test_open_then_given_up(self):
        def broken(*args): return self.lab.launch(*args)._replace(exit=1)
        with patch.object(places.Here,"start",side_effect=broken):
            self.fire(code=1)
            self.assertEqual("done",week.plan.state(self.seats()[0])["closed"])
            self.assertFalse(self.names())
            self.fire("12-05",code=1)
        self.assertEqual(3,len(self.names()))       # two of the first night, and the one after which nobody tries again

    def test_two_computers_in_one_minute(self):
        # Pause one sender just before its push. Let the other finish in the meantime.
        real,pushes = night.git,[]
        def together(*args,**kw):
            if args[0]=="push":
                pushes.append(Path.cwd())
                if len(pushes)==1:
                    self.lab.facts.update(unit="9876543210")
                    with patch.dict(os.environ,HOME=str(self.two),USERPROFILE=str(self.two)): self.fire(clone=self.two)
                    os.chdir(self.one)
            return real(*args,**kw)
        with patch.object(night,"git",together): self.fire()
        self.assertEqual([self.one,self.two,self.one],pushes)
        first,second = sorted(map(Path,self.names()))
        self.assertEqual(str(first)+"-2",str(second))
        self.assertEqual({"0123456789","9876543210"},{week.read(p/"plan.json")["unit"] for p in (first,second)})
        self.fire("12-05")
        self.assertEqual(2,len(self.names()))
        self.assertEqual("3",self.public("rev-list","--count",REF))

    def test_home_holds_whole_sitting(self):
        self.fire(send=False)
        folder, = self.seats()
        record = folder/"0001.json"
        record.write_text(json.dumps(dict(week.read(record),extra="/Users/somebody/private")))
        before = record.read_bytes()
        self.fire("12-24",code=1)
        self.assertIn(folder.name,self.said)
        self.assertIn("home folder",self.said)
        self.assertNotIn("somebody",self.said)
        self.assertEqual(before,record.read_bytes())
        name, = self.names()
        self.assertIn("0.33.0",name)

    def test_python_in_a_dot_folder(self):
        self.fire(send=False)
        folder, = self.seats()
        (folder/"0001.out.txt").write_text("""~/.local/bin/python3.11 next/programs/llama_server.py
llama-server --host=127.0.0.1, loading model.local.gguf on Windows 10.0.26200.4351, adb server version (41), 12:30:59""")
        self.fire("12-05")
        self.assertEqual(1,len(self.names()))

    def test_sent_once_and_only_when_closed(self):
        self.fire(send=False)
        folder, = self.seats()
        log = folder/"events.jsonl"
        whole = log.read_text()
        publish = night.publish
        def reopened(*args):
            log.write_text("".join(s for s in whole.splitlines(True) if "closed" not in s))
            return publish(*args)
        with patch.object(night,"publish",side_effect=reopened): self.fire("12-05",code=1)
        self.assertIn("still open",self.said)
        self.assertFalse(self.names())
        log.write_text(whole)
        self.fire("12-06")
        (folder/"0001.out.txt").write_text("another line")
        self.fire("12-07",code=1)
        self.assertIn("changed after it was sent",self.said)
        self.assertEqual(1,len(self.names()))

    def test_hook_that_changes_the_files(self):
        self.fire(send=False)
        hook = self.one/".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\ngit ls-files results | head -1 | xargs git update-index --force-remove --\n")
        hook.chmod(0o755)
        self.fire("12-05",code=1)
        self.assertIn("hook changed the files",self.said)
        self.assertFalse(self.names())

    def test_logs_and_links(self):
        self.fire(send=False)
        folder, = self.seats()
        path = folder/"0001.out.txt"
        for word,reason in (("hf_"+"s"*35,"token"),("S/N: 5","serial"),("name@example.com","private"),("desk-2.local","private"),("desk.lan:80","private"),
                            ("bound to 192.168.1.20:8080","network"),("fe80::1c2f:9aff:fe3b:1","network"),("3c:22:fb:0a:9d:e1","network"),
                            ("adb -s R5CX","private"),(night.platform.node().split(".")[0]+" ready","private"),
                            ("C:\\Users\\somebody","home"),("-Users-"+night.getpass.getuser()+"-","private"),
                            ("\0","binary")):
            with self.subTest(reason=reason):
                path.write_bytes(word.encode())
                self.fire("12-05",code=1)
                self.assertIn(reason,self.said)
                self.assertFalse(self.names())
        if os.name!="nt":
            path.unlink()
            path.symlink_to(self.one/"notes")
            self.fire("12-05",code=1)
            self.assertIn("link",self.said)
            self.assertFalse(self.names())

    def test_eleventh_minute_of_a_server(self):
        """llama-server writes minutes.seconds.milliseconds.microseconds. From 10 minutes on that looks like a private address."""
        self.fire(send=False)
        folder, = self.seats()
        path = folder/"0001.out.txt"
        line = "10.13.062.366 I slot print_timing: id  0\n"
        for word in ("at 10.13.062.366 I see it\n","10.13.62.36 I see it\n","10.13.162.166:80 I\n","10.73.162.166 I\n",line+"10.0.0.5 answered\n"):
            path.write_text("0.10.062.366 I srv init\n"+word)
            self.fire("12-05",code=1)
            self.assertIn("network",self.said)
        self.assertFalse(self.names())
        path.write_text("0.10.062.366 I srv init\n"+line+"172.16.116.204 W srv  update_slots\n")
        self.fire("12-05")
        self.assertEqual(1,len(self.names()))

    def test_dirty_and_local_commit_stay_local(self):
        Path("personal").write_text("never share")
        git("add","personal")
        git("commit","-qm","local")
        Path("notes").write_text("mine")
        git("add","notes")
        Path("notes").write_text("more")
        Path("untracked").touch()
        before = git("rev-parse","HEAD"),git("write-tree"),git("status","--porcelain")
        self.rival("someone else's work")
        self.assertIn("Local changes",self.fire())
        self.assertEqual(before,(git("rev-parse","HEAD"),git("write-tree"),git("status","--porcelain")))
        self.assertEqual("more",Path("notes").read_text())
        self.assertEqual("someone else's work",self.public("show",REF+":notes"))
        self.assertNotIn("personal",self.public("ls-tree","--name-only",REF))
        self.assertEqual(1,len(self.names()))

    def again(self,*left_out):
        """The branch takes what we sent in a commit of its own, on top of new code."""
        git("pull","-q","--ff-only",cwd=self.two)
        git("reset","-q","--soft","HEAD~1",cwd=self.two)
        for path in left_out: git("rm","-rqf",path,cwd=self.two)
        (self.two/"notes").write_text("new")
        git("commit","-qam","their own commit",cwd=self.two)
        git("push","-qf",cwd=self.two)

    def test_sent_records_in_another_commit_do_not_hold_the_copy_back(self):
        self.fire()
        sent, = self.names()
        self.again()
        self.assertNotIn("Local commits",self.fire("12-05"))
        self.assertEqual(self.public("rev-parse",REF),git("rev-parse","HEAD"))
        self.assertEqual("new",Path("notes").read_text())
        self.assertEqual([sent],self.names())
        self.assertTrue(Path(sent,"plan.json").exists())
        # Somebody's own work stays, whatever its message says, and so does the copy.
        for path in ("personal",night.RAW+"README.md",night.RAW+"hand/plan.json",sent+"/plan.json"):
            before = git("rev-parse","HEAD")
            Path(path).parent.mkdir(exist_ok=True)
            Path(path).write_text("never share")
            git("add","-f",path)
            git("commit","-qm",night.MESSAGE if path!=night.RAW+"hand/plan.json" else "mine")
            own = git("rev-parse","HEAD")
            self.rival("newer than "+path)
            self.assertIn("Local commits",self.fire("12-05"))
            self.assertEqual((own,"never share"),(git("rev-parse","HEAD"),Path(path).read_text()))
            git("reset","-q","--hard",before)

    def test_records_that_somebody_brought_by_hand_can_be_had_back(self):
        brought = Path(night.RAW,"brought","plan.json")
        brought.parent.mkdir(parents=True)
        brought.write_text("of another machine")
        git("add","-f",str(brought))
        git("commit","-qm",night.MESSAGE)
        own = git("rev-parse","HEAD")
        self.rival("new")
        self.assertNotIn("Local commits",self.fire())
        self.assertEqual("new",Path("notes").read_text())
        self.assertFalse(brought.exists())
        self.assertEqual("of another machine",git("show",f"refs/night/{own}:{brought.as_posix()}"))

    def test_sent_records_that_were_left_out_stay_in_mine(self):
        self.fire()
        sent, = self.names()
        self.assertEqual(night.MESSAGE,self.public("log","-1","--format=%B",REF))
        # An older copy of this program on Windows ended the title with CR LF.
        Path("mine/title").write_bytes(night.MESSAGE.encode()+b"\r\n")
        git("commit","-q","--amend","--cleanup=verbatim","-F","mine/title")
        self.again(sent)
        self.assertNotIn("Local commits",self.fire("12-05"))
        self.assertEqual(self.public("rev-parse",REF),git("rev-parse","HEAD"))
        self.assertFalse(Path(sent).exists())
        self.assertFalse(self.names())
        self.assertEqual(1,len(self.seats()))

    @unittest.skipIf(os.name=="nt","Windows keeps no such mark")
    def test_a_file_marked_as_a_program_does_not_hold_the_copy_back(self):
        Path(".gitignore").chmod(0o755)
        self.rival("new")
        self.assertNotIn("Local changes",self.fire())
        self.assertEqual("new",Path("notes").read_text())
        self.assertEqual(0o755,Path(".gitignore").stat().st_mode&0o777)

    def page_says(self,needs,day="12-05",**more):
        """The page names the set that was sent, as door.py writes it. The clone sends to GitHub, as far as its address says."""
        folder, = self.seats()
        entry = dict(dict(set=self.names()[-1][len(night.RAW):],sitting=folder.name,kind="far",why="far",since="2026-12-04",needs=needs),**more)
        answer = json.dumps(dict(made=f"2026-{day}T00:00:00+00:00",waits=[entry],went=[])).encode()
        real,asked = night.git,[]
        def local(*args,**kw): return "https://github.com/some/bench.git" if args[:2]==("remote","get-url") else real(*args,**kw)
        def page(url,timeout):
            asked.append(url.split("?")[0])
            return io.BytesIO(answer)
        self.lab.stack.enter_context(patch.object(night,"git",local))
        self.lab.stack.enter_context(patch("urllib.request.urlopen",page))
        return folder,asked

    def test_a_second_evening(self):
        """The page waits for another evening of a set: its rows are measured again in the next night, and both sets are public."""
        self.fire()
        first, = self.names()
        sent = self.public("rev-parse",REF+":"+first)
        folder,asked = self.page_says("second evening")
        self.fire("12-05")
        self.assertEqual(["https://some.github.io/bench/waits.json"],asked)
        again, = self.seats()
        self.assertNotEqual(folder.name,again.name)
        self.assertEqual([folder.name],[p.name for p in Path("mine/aside").iterdir()])
        self.assertIn(f"Measured {again.name}",self.said)
        self.assertEqual(2,len(self.names()))
        self.assertIn("is measured again, because the page waits for a second evening",self.log.read_text())
        # The next night finds the new one there and has nothing left to do. What was sent stays, and goes no second time.
        self.fire("12-06")
        self.assertIn("Measured none. Sent none",self.said)
        self.assertEqual([again],self.seats())
        self.assertEqual([folder.name,again.name],Path("mine/sent.txt").read_text().split())
        self.assertEqual(2,len(self.names()))
        self.assertEqual(sent,self.public("rev-parse",REF+":"+first))

    def test_a_second_evening_that_is_a_week_late(self):
        """The page waits no longer than a month for it."""
        self.fire()
        for since,moves in (("2026-11-10",False),("2026-11-12",True)):      # the page of 12-12 is the 32nd and the 30th day after them
            folder,_ = self.page_says("person",day="12-11",why="far"+door.ALONE,since=since)
            self.fire("12-11")
            self.assertEqual(moves,(Path("mine/aside")/folder.name/"plan.json").is_file())
        self.assertEqual(2,len(self.names()))
        second,_ = self.page_says("person",day="12-11",why="far"+door.ALONE,set=self.names()[0][len(night.RAW):],sitting=folder.name)
        self.fire("12-12")      # the page still names the first one: it is in mine/aside, and the second one stays
        self.assertEqual([second],self.seats())
        self.assertIn("Measured none. Sent none",self.said)

    def test_nothing_is_put_aside_during_a_measurement(self):
        self.fire()
        folder,_ = self.page_says("second evening")
        tip, now = self.public("rev-parse",REF), datetime(2026,12,5,3).astimezone()
        results = Path("mine/results").resolve()
        with week.ExitStack() as stack:
            week.lock(stack,results/"orders/lock")
            said, = second_evening.put_aside(night.git,"origin",tip,results,now)
        self.assertIn("Nothing is put aside: ",said)
        self.assertEqual([folder],self.seats())
        said, = second_evening.put_aside(night.git,"origin",tip,results,now)
        self.assertIn(folder.name+" is measured again",said)
        self.assertFalse(self.seats())

    def test_another_set_that_cannot_be_repeated(self):
        """A set that was measured by hand has no order, and an order can be damaged. The page waits for such a set too: it stays, and the others move."""
        self.fire()
        folder,_ = self.page_says("second evening")
        results, real = Path("mine/results").resolve(), night.git
        other, order = results/"2026-12-04-by-hand", results/"orders"/f"x-{'0'*32}.json"
        shutil.copytree(folder,other)
        plan = json.loads((other/"plan.json").read_bytes())
        def sent(*args,**kw):      # the plan of the other set is in the repository as it is here
            return real("hash-object","--stdin",data=(other/"plan.json").read_bytes()) if args[0]=="rev-parse" and ":" in args[-1] and "by-hand" in args[-1] else real(*args,**kw)
        entry = dict(kind="far",why="far",since="2026-12-04",needs="second evening")
        answer = json.dumps(dict(made="2026-12-05T00:00:00+00:00",waits=[dict(entry,set="by-hand",sitting=other.name),dict(entry,set=self.names()[-1][len(night.RAW):],sitting=folder.name)],went=[])).encode()
        for week_of,damaged in ((None,None),("0"*32,'{"cause": '),("0"*32,"[]"),("0"*32,'{"cause": null}')):
            with self.subTest(week=week_of,order=damaged), patch("urllib.request.urlopen",lambda url,timeout: io.BytesIO(answer)):
                plan.pop("week",None)
                if week_of: plan["week"] = week_of; order.write_text(damaged)
                (other/"plan.json").write_text(json.dumps(plan))
                said, = second_evening.put_aside(sent,"origin",self.public("rev-parse",REF),results,datetime(2026,12,5,3).astimezone())
                self.assertIn(folder.name+" is measured again",said)
                self.assertTrue(other.is_dir())
                (results.with_name("aside")/folder.name).rename(folder)

    def test_what_the_page_says_moves_nothing_else(self):
        self.fire()
        for needs,more in (("person",{}),("nothing",{}),("second evening",dict(kind="first")),("second evening",dict(sitting="2026-12-04-plan-of-another")),
                           ("second evening",dict(sitting="../results")),("second evening",dict(sitting="")),("second evening",dict(set="of-another-computer"))):
            with self.subTest(needs=needs,**more):
                folder,asked = self.page_says(needs,**more)
                self.fire("12-05")
                self.assertEqual(1,len(asked))
                self.assertEqual([folder],self.seats())
                self.assertIn("Measured none. Sent none",self.said)
                self.assertFalse(Path("mine/aside").exists())
        # Without --send the sets of this computer are on no page of GitHub, and nobody asks it.
        _,asked = self.page_says("second evening")
        self.fire("12-05",send=False)
        self.assertEqual(([],[folder]),(asked,self.seats()))

    def test_no_second_evening_without_a_page_of_these_days(self):
        self.fire()
        folder,_ = self.page_says("second evening",day="12-02")
        self.fire("12-05")
        self.assertEqual([folder],self.seats())
        self.assertIn("older than two days",self.log.read_text())
        for fault,said in ((OSError("no network"),"does not answer"),(urllib.error.HTTPError("","500","","",io.BytesIO()),"gives 500"),(RuntimeError("?"),"RuntimeError")):
            with self.subTest(said), patch("urllib.request.urlopen",side_effect=fault):
                self.fire("12-05")
                self.assertEqual([folder],self.seats())
                self.assertIn(said,self.log.read_text())
        for page in (urllib.error.HTTPError("",404,"","",io.BytesIO()),[io.BytesIO(b'{"made": "2026-10-01T00:00:00+00:00", "waits": [], "went": []}')]):      # nothing waits: not a word of it
            with patch("urllib.request.urlopen",side_effect=page):
                before = self.log.read_text().count("Again")
                self.fire("12-05")
                self.assertEqual(before,self.log.read_text().count("Again"))

    def test_the_same_evening_is_no_second_one(self):
        """A night that begins again a few hours later belongs to the evening before, like the first one."""
        self.fire(at="01:00")
        folder,_ = self.page_says("second evening",day="12-04")
        self.fire(at="05:00")
        self.assertEqual([folder],self.seats())

    def test_wait_and_fast_forward(self):
        self.rival("new")
        code = 'from pathlib import Path; print("x"*10000); p=Path("mine/waited"); p.exists() or p.write_bytes(Path("notes").read_bytes())'
        cmd = [sys.executable,"-c",code]
        self.fire("12-04","--wait-with",(sp.list2cmdline if os.name=="nt" else shlex.join)(cmd))
        self.assertEqual("first",Path("mine/waited").read_text())      # the new files come after the wait, just before the measurement
        self.assertEqual("new",Path("notes").read_text())
        self.assertLess(self.log.stat().st_size,4096)
        self.assertEqual(self.said,self.log.read_text().splitlines()[-1])
        self.assertEqual(1,len(self.names()))
        self.assertEqual(1,len(list(self.log.parent.iterdir())))

    def test_wait_leaves_no_child(self):
        """Each command starts a child and ends, or has its time cut off, only after that child runs. A child that is left would do its work then."""
        quote = sp.list2cmdline if os.name=="nt" else shlex.join
        for answer,limits in (("exit(0)",(60,)),("exit(1)",(60,)),("time.sleep(60)",(1,3,9))):      # a busy computer needs longer until the child runs
            for limit in limits:
                with self.subTest(answer=answer,limit=limit):
                    began,go,late = (self.root/f"{word} {limit} {answer}" for word in ("began","go","late"))
                    until = lambda path: f"next((1 for _ in range(6000) if pathlib.Path({str(path)!r}).exists() or time.sleep(.01)), 0)"       # a minute at most, also when this test is killed
                    child = f"import time, pathlib; pathlib.Path({str(began)!r}).touch(); {until(go)}; pathlib.Path({str(late)!r}).touch()"
                    code = f"import pathlib, subprocess, sys, time; subprocess.Popen([sys.executable,'-c',{child!r}]); {until(began)}; {answer}"
                    end = self.lab.clock()+timedelta(seconds=limit)
                    self.assertEqual(answer=="exit(0)",night.ready(quote([sys.executable,"-c",code]),end))
                    ran = began.exists()
                    go.touch()
                    time.sleep(.5)
                    self.assertFalse(late.exists())
                if ran: break
            self.assertTrue(ran,answer)

    def test_wait_help(self):
        with redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            night.options(["--help"])
        readme = (TOP/"next/README.md").read_text(encoding="utf-8")
        for text in (out.getvalue(),readme.split("--wait-with",1)[1].split("\n\n",1)[0]):
            for words in ("each attempted order","several rows","time remains","machine still answers","ten seconds","time left"):
                self.assertIn(words," ".join(text.split()))

    def test_wait_timeout(self):
        cmd = [sys.executable,"-c","import time; time.sleep(60)"]
        start = time.monotonic()
        words = (sp.list2cmdline if os.name=="nt" else shlex.join)(cmd)
        self.assertFalse(night.wait(words,self.lab.clock()+timedelta(seconds=.1)))
        self.assertLess(time.monotonic()-start,30)
        self.assertIn("Time ran out at 00:01, before the start at 03:00",self.fire("12-04","--until","00:01",code=1))
        self.assertFalse(self.seats())

    def test_the_end_of_a_night_that_was_started_by_hand(self):
        """Without --at the end is read as week.py reads it: one of more than twelve hours ago is that of the next day."""
        for day,at,until,end in (("12-04","22:30","03:00","12-05 03:00"),("12-06","01:00","03:00","12-06 03:00"),("12-07","15:01","03:00","12-08 03:00"),("12-09","23:59","00:30","12-10 00:30")):
            with self.subTest(at=at):
                self.assertNotIn("Time ran out",self.fire(day,"--until",until,send=False,at=at))
                self.assertIn(f"Start 2026-{day} {at}, until 2026-{end}",self.log.read_text())
                self.assertEqual(1,len(self.seats()))      # measured in the first night, and not due again
        for at,until in (("08:00","03:00"),("15:00","03:00"),("03:00","03:00")):
            with self.subTest(at=at):
                self.assertIn(f"Time ran out at {until}, before the start at {at}",self.fire("12-10","--until",until,send=False,code=1,at=at))
        for start,at,end in (("18:30","18:30","12-12 07:00"),("23:30","23:10","12-11 07:00")):      # with --at, a start before it belongs to the night before
            with self.subTest(at=at):
                self.fire("12-11","--at",start,"--until","07:00",send=False,code=int(end<"12-12"),at=at)
                self.assertIn(f"Start 2026-12-11 {at}, until 2026-{end}",self.log.read_text())

    def test_a_night_that_was_too_short_for_anything_ends_with_1(self):
        said = self.fire("12-04","--until","03:01",send=False,code=1)
        self.assertIn("Time ran out before anything was measured",said)
        self.fire("12-04","--until","03:01","--","--dry-run",send=False)      # asked to measure nothing
        with patch.object(week,"call",side_effect=week.TimeLimit("run.py stopped at the time limit")):
            self.assertIn("Time ran out before anything was measured",self.fire("12-05",send=False,code=1))
        for other in ("The program was stopped after 60.2 seconds, its time limit.","The night reached its time limit."): self.assertFalse(night.LATE.search(other))      # a launch's own, and an earlier night's
        self.assertFalse(self.seats())
        self.fire("12-07",send=False)
        self.assertEqual(1,len(self.seats()))
        self.assertNotIn("Time ran out",self.fire("12-08","--until","03:01",send=False))      # nothing was left to measure

    def test_wait_check_after_the_last_order(self):
        # A failed check must still let the finished sitting reach the branch.
        code = 'from pathlib import Path; p=Path("mine/start"); seen=p.exists(); p.touch(); exit(int(seen))'
        words = (sp.list2cmdline if os.name=="nt" else shlex.join)([sys.executable,"-c",code])
        self.assertIn("not ready", self.fire("12-04","--wait-with",words))
        self.assertEqual(1,len(self.names()))
        self.assertEqual("done",week.plan.state(self.seats()[0])["closed"])

    def test_check_does_not_wait(self):
        quote = sp.list2cmdline if os.name=="nt" else shlex.join
        end = self.lab.clock()+timedelta(hours=1)
        start = time.monotonic()
        self.assertFalse(night.ready(quote([sys.executable,"-c","import time; time.sleep(60)"]),end))
        self.assertLess(time.monotonic()-start,40)
        self.assertFalse(night.ready(quote([str(self.root/"missing program")]),end))

    def test_device_and_system_rules(self):
        self.fire(send=False)
        folder, = self.seats()
        path = folder/"0001.json"
        record = week.read(path)
        for field,value,why in (("system","macOS 27.1 26A5000b","test system"),
                                ("device","Pixel 9","device"),("machine","iPhone19,2","private machine")):
            path.write_text(json.dumps(dict(record,**{field:value})))
            self.fire("12-05",code=1)
            self.assertIn(why,self.said)
            self.assertFalse(self.names())

    def test_other_folders_and_bad_options(self):
        self.fire("12-04","--results","mine/other results", "--page","mine/page")
        self.assertEqual(1,len(self.names()))
        self.assertFalse(self.seats())
        self.assertTrue(list(Path("mine/other results").glob("*/plan.json")))
        self.fire("12-05","--bad-option",code=1)
        self.assertIn("bad-option",self.log.read_text())

    @unittest.skipIf(os.name=="nt","shell hook")
    def test_hook_refuses_only_one(self):
        self.fire(send=False)
        hook = Path(".git/hooks/pre-commit")
        hook.write_text('#!/bin/sh\n! git diff --cached --name-only | grep "12-04-week"\n')
        hook.chmod(0o755)
        self.fire("12-24",code=1)
        self.assertIn("pre-commit",self.said)
        name, = self.names()
        self.assertIn("12-24-week",name)

    def test_no_name_for_the_commit(self):
        self.fire(send=False)
        without = {k:v for k,v in os.environ.items() if not k.startswith(("GIT_AUTHOR","GIT_COMMITTER")) and k!="EMAIL"}
        with patch.dict(os.environ,without,clear=True): self.fire("12-05",code=1)
        self.assertIn("Check your Git name and email",self.said)
        self.assertFalse(self.names())

    def test_withdrawn_stays_away(self):
        self.fire()
        self.assertEqual(1,len(self.names()))
        git("pull","-q",cwd=self.two)
        git("rm","-qr","results",cwd=self.two)
        git("commit","-qm","withdrawn",cwd=self.two)
        git("push","-q",cwd=self.two)
        self.fire("12-05")
        self.assertFalse(self.names())

    def test_withdrawn_stays_away_without_the_list_of_what_was_sent(self):
        """A clone made with --filter=blob:none has the folders of every commit. Its files would come from the remote, one commit at a time."""
        self.fire()
        git("pull","-q",cwd=self.two)
        (path,), = [self.names()]
        sent = git("rev-parse","HEAD:results/raw/"+Path(path).name,cwd=self.two)
        git("rm","-qr","results",cwd=self.two)
        git("commit","-qm","withdrawn",cwd=self.two)
        git("push","-q",cwd=self.two)
        git("config","uploadpack.allowFilter","true",cwd=self.remote)
        part = self.root/"part"
        git("clone","-q","--filter=blob:none","--no-checkout","-b","bench/daily",self.remote.as_uri(),part)
        away = self.remote.rename(self.root/"away")
        os.chdir(part)
        self.assertIn(sent,night.ever("HEAD"))
        away.rename(self.remote)
        (self.one/"mine/sent.txt").unlink()
        self.fire("12-05")
        self.assertFalse(self.names())
        self.assertIn(self.seats()[0].name,(self.one/"mine/sent.txt").read_text())

    def test_sending_fetches_no_files(self):
        """A clone made with --filter=blob:none and without the folder of the records sends its own, and the files of the others stay where they are."""
        other = self.two/night.RAW/"of-another-computer"
        other.mkdir(parents=True)
        (other/"plan.json").write_text("{}")
        git("add","-f",other,cwd=self.two)
        git("commit","-qm","records",cwd=self.two)
        git("push","-q",cwd=self.two)
        git("config","uploadpack.allowFilter","true",cwd=self.remote)
        part = self.root/"part"
        git("clone","-q","--filter=blob:none","--no-checkout","-b","bench/daily",self.remote.as_uri(),part)
        git("sparse-checkout","set","--no-cone","/*","!/results/raw/",cwd=part)
        git("checkout","-q","bench/daily",cwd=part)
        missing = lambda: [s for s in git("rev-list","--objects","--missing=print","HEAD",cwd=part).splitlines() if s.startswith("?")]
        before = missing()
        self.assertEqual(1,len(before))
        self.fire(clone=part)
        self.assertEqual(2,len(self.names()))
        self.assertEqual(before,missing())
        self.assertEqual(self.public("rev-parse",REF),git("rev-parse","HEAD"))

    def test_withdrawn_on_the_other_side_of_a_merge(self):
        """A branch takes in the main branch, on which a set came and went. Its own records are as before, so git would not look at the other side."""
        repo = self.root/"merged"
        git("init","-q","-b","main",repo)
        def commit(text,**files):
            for name,words in files.items():
                path = repo/"results/raw"/name/"plan.json"
                path.parent.mkdir(parents=True)
                path.write_text(words)
            (repo/text).write_text(text)
            git("add","-A",cwd=repo)
            git("commit","-qm",text,cwd=repo)
        commit("first",stays="1")
        git("checkout","-qb","work",cwd=repo)
        commit("a change of the program")
        git("checkout","-q","main",cwd=repo)
        commit("records",goes="2")
        sent = git("rev-parse","HEAD:results/raw/goes",cwd=repo)
        git("rm","-qr","results/raw/goes",cwd=repo)
        commit("withdrawn")
        git("checkout","-q","work",cwd=repo)
        git("merge","-q","--no-edit","main",cwd=repo)
        os.chdir(repo)
        self.assertIn(sent,night.ever("HEAD"))

    def test_one_log_and_one_try_a_night(self):
        def broken(*args): return self.lab.launch(*args)._replace(exit=1)
        with patch.object(places.Here,"start",side_effect=broken):
            for at in ("02:00","03:10","04:20"): self.fire(send=False,code=1,at=at)
        said = self.log.read_text()
        for at in ("02:00","03:10","04:20"): self.assertEqual(1,said.count("Start 2026-12-04 "+at))
        self.assertEqual(4,len(self.seats()))       # the first start measures once more what died, the later ones do not
        self.fire("12-05")
        self.assertEqual(5,len(self.seats()))
        self.assertIn("Measured",self.said)
        self.assertNotIn("Measured none",self.said)

    def test_busy_keeps_the_files_and_the_log(self):
        self.fire(send=False)
        head,first = git("rev-parse","HEAD"),self.log.read_text()
        (self.two/"notes").write_text("newer")
        git("commit","-qam","newer",cwd=self.two)
        git("push","-q",cwd=self.two)
        with week.ExitStack() as stack, self.passing() as naps:
            week.lock(stack,self.one/"mine/orders/lock")
            self.fire("12-04","--","--results","mine")
        self.assertIn("Busy. Try tomorrow.",self.said)
        self.assertGreaterEqual(sum(naps),14*3600-1)       # from 03:00 to the end of the night, and no longer
        self.assertLess(sum(naps),14*3600+60)
        self.assertEqual(head,git("rev-parse","HEAD"))
        self.assertTrue(self.log.read_text().startswith(first))

    def passing(self,then=lambda naps: None):
        """Waiting takes no time here: the clock of the test moves on instead."""
        naps = []
        def sleep(seconds):
            naps.append(max(seconds,600))
            self.lab.now = (self.lab.clock()+timedelta(seconds=naps[-1])).isoformat()
            then(naps)
        stack = week.ExitStack()
        stack.enter_context(patch.object(night,"sleep",side_effect=sleep))
        class Naps:
            def __enter__(self): stack.__enter__(); return naps
            def __exit__(self,*exc): return stack.__exit__(*exc)
        return Naps()

    def test_a_measurement_that_ends_lets_the_night_begin(self):
        self.rival("new")
        lock = week.ExitStack()
        week.lock(lock,self.one/"mine/results/orders/lock")
        seen = []
        def then(naps):
            seen.append(Path("notes").read_text())
            if len(naps)==3: lock.close()
        with self.passing(then) as naps: self.fire()
        self.assertEqual(3,len(naps))
        self.assertEqual(["first"]*3,seen)                  # the other measurement keeps its files
        self.assertEqual("new",Path("notes").read_text())
        self.assertEqual(1,len(self.names()))
        self.assertEqual(1,self.log.read_text().count("Another measurement is running"))

    def test_the_command_is_asked_again_after_the_other_measurement(self):
        lock = week.ExitStack()
        week.lock(lock,self.one/"mine/results/orders/lock")
        code = 'from pathlib import Path; p=Path("mine/asked"); p.write_text((p.read_text() if p.exists() else "")+"x")'
        words = (sp.list2cmdline if os.name=="nt" else shlex.join)([sys.executable,"-c",code])
        real,asked = night.ready,[]
        def check(*args):
            asked.append(Path("mine/asked").read_text())
            return real(*args)
        with self.passing(lambda naps: lock.close()), patch.object(night,"ready",side_effect=check):
            self.fire("12-04","--wait-with",words)
        self.assertEqual("xx",asked[0])
        self.assertEqual(1,len(self.names()))

    def test_one_night_at_a_time(self):
        with self.passing() as naps:
            for on,other in ((),("--on","serial-2")),(("--on","serial-1"),()):
                with self.subTest(on=on), night.only_night(on) as first:
                    self.assertIsNone(first)
                    with night.only_night(other) as free: self.assertIsNone(free)        # a phone and this computer
                    with night.only_night(on) as second: self.assertIn("Busy. Try tomorrow.",second)
            with night.only_night(()):
                self.assertEqual("Busy. Try tomorrow. Another night is waiting or measuring on this machine",self.fire())
            self.assertFalse(naps)
        self.assertFalse(self.seats())
        self.fire()
        self.assertEqual(1,len(self.names()))

    def test_what_was_sent_comes_back_in_another_commit(self):
        """Another computer lays the sent records on newer code upstream. The next night takes that commit, and a commit of the clone's own still stops it."""
        self.fire()
        sent, = self.names()
        sitting = git("rev-parse","HEAD:"+sent)
        os.chdir(self.two)
        Path("notes").write_text("newer")
        git("commit","-qam","newer")
        git("read-tree","-u","--prefix="+sent+"/",self.take(sitting))
        git("commit","-qm","laid again")
        git("push","-q","--force","origin","HEAD:"+REF)
        self.fire("12-05")
        self.assertIn("Using "+git("rev-parse","--short=10",self.take(REF)),self.log.read_text())
        self.assertEqual("newer",Path("notes").read_text())
        self.assertNotIn("Local commits",self.said)
        Path("notes").write_text("my own")
        git("commit","-qam","mine")
        os.chdir(self.two)
        Path("notes").write_text("newest")
        git("commit","-qam","newest")
        git("push","-q","origin","HEAD:"+REF)
        self.fire("12-06")
        self.assertIn("Local commits. Check git status",self.said)
        self.assertEqual("my own",Path("notes").read_text())

    def take(self,what):
        git("fetch","-q",str(self.remote),REF)
        return what if what!=REF else git("rev-parse","FETCH_HEAD")

    def test_nothing_old_stays_loaded_before_the_update(self):
        # A wait on Windows needs one function of week.py, and the clone is updated after that wait.
        code = """import sys; sys.path.insert(0,sys.argv[1]); import night
of_clone = lambda: {n for n,m in sys.modules.items() if any(str(p).startswith(str(night.ROOT)) for p in (getattr(m,"__file__",None),*getattr(m,"__path__",())))}
first = of_clone(); job = night.borrowed("week","windows_job")
assert callable(job) and of_clone()==first, of_clone()-first
sys.modules["week"] = None      # what stays of the old code would be found without it
from plan import plan
assert plan is sys.modules["plan.plan"], "the old plan.py"
del sys.modules["week"]
import week
assert job is not week.windows_job
night.borrowed("week","windows_job"); assert sys.modules["week"] is week"""
        done = sp.run([sys.executable,"-B","-c",code,str(Path(night.__file__).parent)],capture_output=True,text=True)
        self.assertEqual((done.returncode,done.stderr),(0,""))

    def test_the_wait_ends_when_its_command_fails(self):
        words = (sp.list2cmdline if os.name=="nt" else shlex.join)([sys.executable,"-c","exit(3)"])
        self.assertIn("Wait command exited 3. Check --wait-with. Retry tomorrow",self.fire("12-04","--wait-with",words,code=1))
        self.assertFalse(self.seats())

    def test_a_wait_without_an_end_leaves_the_files_of_a_measurement(self):
        self.rival("new")
        words = (sp.list2cmdline if os.name=="nt" else shlex.join)([sys.executable,"-c","exit(3)"])
        for why,code,change in (("Wait command exited 3",1,week.ExitStack()),("Time ran out",1,patch.object(night,"wait",return_value=False))):
            with self.subTest(why), week.ExitStack() as stack, change:
                week.lock(stack,self.one/"mine/results/orders/lock")
                self.assertIn(why,self.fire("12-04","--wait-with",words,code=code))
                self.assertEqual("first",Path("notes").read_text())
        self.fire("12-04","--wait-with",words,code=1)
        self.assertEqual("new",Path("notes").read_text())      # nobody measures, so the next night has the new files

    def test_old_git_cut_reply_and_a_plain_computer_name(self):
        self.fire(send=False)
        folder, = self.seats()
        (folder/"0001.out.txt").write_bytes("An answer on the studio 🎉".encode()[:-2])
        (folder/".DS_Store").write_bytes(b"\0")
        real = night.git
        def old(*args,**kw):
            if args[0]=="hook": raise AssertionError("no such command")
            return "git version 2.34.1" if args[0]=="version" else real(*args,**kw)
        with patch.object(night,"git",old),patch.object(night.platform,"node",lambda:"studio"):
            hook = Path(".git/hooks/pre-commit")
            hook.write_text("#!/bin/sh\nexit 0\n")
            self.fire("12-05",code=1)
            self.assertIn("2.36",self.said)
            hook.unlink()
            self.fire("12-06")
        name, = self.names()
        self.assertNotIn(".DS_Store",self.public("ls-tree","-r","--name-only",REF))
        for word,plain in (("localhost",True),("runner",True),("llama",True),("annas-studio",False),("yamada",False)):
            self.assertEqual(plain,night.common(word,places.SHARED),word)

class Deadline(unittest.TestCase):
    def test_runner_stops_and_recovers(self):
        # Use the weekly test clock. It reaches the deadline as soon as the second launch stalls.
        lab = test_week.Garden()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        git("init","-q",cwd=lab.home)
        tools = lab.home/"next/tools"
        tools.mkdir()
        shutil.copy(TOP/"next/tools/night.py",tools)
        start = test_week.START.split("if sys.argv[1:]")[0]
        (tools.parent/"start.py").write_text(start+'import runpy; runpy.run_path("next/tools/night.py",run_name="__main__")\n')
        def fire(**options):
            p = lab.start("--until","12:01",limit=.01,**options)
            out,err = p.communicate(timeout=50)
            self.assertEqual(0,p.returncode,out+err)
            return out
        lab.now += 59.5
        self.assertIn("time limit",fire(delay=2))
        self.assertIn("limit 0.5",lab.trace())
        self.assertIsNone(week.plan.state(lab.seats()[0])["closed"])
        lab.now += 86400-59.5
        self.assertIn("Measured s001",fire())
        self.assertEqual(["abandoned","done"],[week.plan.state(f)["closed"] for f in lab.seats()])
        lab.engines_stopped()

if __name__ == "__main__": unittest.main()
