"""Only the four scheduler programs stand in. Read back the actual jobs and files."""
from contextlib import ExitStack, redirect_stdout, redirect_stderr
import io, os, plistlib, shlex, subprocess as sp, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import clock

OTHER = b"MAILTO=somebody\n5 4 * * * other-program\n"
ARGS = ["--model","with a space","--fact","style=a'b%$x&y","--results","mine/two words"]

class Clock(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="my home ")))
        self.tasks,self.table,self.calls = {},OTHER,[]
        self.manager,self.linger,self.cron = True,b"yes",True
        stack.enter_context(patch.object(clock,"FAULTS",self.home/"logs/clock.txt"))
        stack.enter_context(patch.dict(os.environ,HOME=str(self.home),USERPROFILE=str(self.home),XDG_CONFIG_HOME="",
                                       BENCH_CACHE="",BENCH_MINE="",BENCH_KEEP_FREE="",BENCH_KEEP_FILES="",BENCH_SWIFT_RESOLVE="",BENCH_IOS_SIGNING="",BENCH_IOS_APPS="",HF_HOME="",ANDROID_NDK_HOME=""))
        stack.enter_context(patch.object(clock.os,"getuid",return_value=42,create=True))
        stack.enter_context(patch.object(clock.shutil,"which",side_effect=lambda name:name))
        stack.enter_context(patch.object(clock.sp,"run",self.scheduler))
        stack.enter_context(patch.object(sys,"executable",str(self.home/"my python")))
        self.args = [sys.executable,str(clock.NIGHT),"--at","02:30","--until","07:00",
                     "--send","--wait-with","quiet --once","--",*ARGS]
        self.posix = ["/usr/bin/env","PATH="+os.environ["PATH"],*self.args]      # as it was when the clock was set

    def test_settings_of_the_shell(self):
        with patch.dict(os.environ,BENCH_CACHE="~/my cache",ANDROID_NDK_HOME="~/ndk",BENCH_KEEP_FREE="68",BENCH_KEEP_FILES="1",BENCH_IOS_SIGNING="~/sign.json",HF_TOKEN="hf_x"):
            said = list(clock.settings())
        self.assertEqual(["--set",f"BENCH_CACHE={self.home/'my cache'}","--set",f"ANDROID_NDK_HOME={self.home/'ndk'}",
                          "--set","BENCH_KEEP_FREE=68","--set","BENCH_KEEP_FILES=1","--set",f"BENCH_IOS_SIGNING={self.home/'sign.json'}"],said)
        from next.tools.night import options
        self.assertEqual(said[1::2],options([*said,"--at","02:30","--until","07:00"],clock=True)[0].set)

    def scheduler(self,cmd,input,capture_output):
        tool,*args = cmd
        self.calls.append(cmd)
        out,code = b"",0
        if tool=="systemctl":
            self.assertEqual("--user",args[0])
            if not self.manager: code = 1
            elif args[1] in ("enable","disable"):
                self.assertEqual("--now",args[2])
                if args[1]=="enable": self.tasks[args[3]] = True
                else: del self.tasks[args[3]]
            else: self.assertIn(args[1],("show-environment","daemon-reload"))
        elif tool=="loginctl":
            self.assertEqual(["show-user","42","-p","Linger"],args)
            out = b"Linger="+self.linger+b"\n"
        elif tool=="crontab" and not self.cron:
            return sp.CompletedProcess(cmd,1,b"",b"You (ann) are not allowed to use this program (crontab)\n")
        elif tool=="launchctl":
            if args[0]=="bootstrap":
                self.assertEqual("gui/42",args[1])
                doc = plistlib.loads(Path(args[2]).read_bytes())
                label = "gui/42/"+doc["Label"]
                self.assertNotIn(label,self.tasks)
                self.tasks[label] = doc
            elif args[0]=="print":
                doc = self.tasks.get(args[1])
                out,code = "\n".join(doc["ProgramArguments"] if doc else []).encode(),int(not doc)
            elif args[0]=="bootout": del self.tasks[args[1]]
            else: self.fail(args)
        elif tool=="schtasks":
            key = args[args.index("/TN")+1]
            if args[0]=="/Create":
                self.assertIn("/F",args)
                doc = ElementTree.parse(args[args.index("/XML")+1])
                value = lambda tag: doc.findtext(".//{*}"+tag)
                self.assertEqual("S-1-5-21-7",value("UserId"))
                if value("LogonType")=="S4U" and not self.admin: return sp.CompletedProcess(cmd,1,b"",b"Access is denied.")
                self.assertEqual("S4U" if self.admin else "InteractiveToken",value("LogonType"))
                self.assertEqual("LeastPrivilege",value("RunLevel"))
                self.assertEqual("1",value("DaysInterval"))
                self.assertEqual(sys.executable,value("Command"))
                self.assertEqual(sp.list2cmdline([*self.args[1:3],value("StartBoundary")[11:16],*self.args[4:]]),value("Arguments"))
                self.tasks[key] = value("StartBoundary")+" "+value("Arguments")
            elif args[0]=="/Query":
                out = self.tasks.get(key,"").encode()
                code = int(not out)
            elif args[0]=="/Delete": del self.tasks[key]
            else: self.fail(args)
        elif tool=="whoami": out = b'"a pc\\some one","S-1-5-21-7"\r\n'
        elif tool=="crontab":
            if args==["-l"]: out = self.table
            elif args==["-"]: self.table = input
            else: self.fail(args)
        else: self.fail(cmd)
        return sp.CompletedProcess(cmd,code,out,b"")

    def call(self,*args):
        with redirect_stdout(io.StringIO()) as out,redirect_stderr(out):
            self.assertEqual(0,clock.main(list(args)),out.getvalue())
        return out.getvalue()

    def play(self,platform):
        with patch.object(sys,"platform",platform):
            for at in ("04:15","02:30"):
                self.told = self.call("on","--at",at,"--until","07:00","--send","--wait-with","quiet --once","--",*ARGS)
            text = self.call("show")
            self.assertIn("night.py",text)
            self.assertIn("07:00",text)
            if self.manager: self.assertEqual(1,len(self.tasks))
            yield text
            for _ in range(2): self.call("off")
            self.assertIn("Off",self.call("show"))
            self.assertFalse(self.tasks)
            self.assertEqual(OTHER,self.table)
            self.assertFalse([p for p in self.home.rglob("*") if p.is_file()])

    def test_launchd(self):
        for _ in self.play("darwin"):
            doc, = self.tasks.values()
            self.assertIn("After a restart, sign in",self.told)
            self.assertEqual(dict(Hour=2,Minute=30),doc["StartCalendarInterval"])
            self.assertEqual(self.posix,doc["ProgramArguments"])
            self.assertEqual(str(clock.FAULTS),doc["StandardErrorPath"])

    def test_iphone_permission(self):
        with patch.object(sys,"platform","darwin"):
            for flags in (["--make-room-on-iphone"],[]):
                self.call("on","--at","02:30","--until","07:00",*flags,"--","--on","phone")
                doc, = self.tasks.values()
                self.assertEqual([*flags,"--","--on","phone"],doc["ProgramArguments"][8:])

    def test_systemd(self):
        for text in self.play("linux"):
            self.assertIn("OnCalendar=*-*-* 02:30:00",text)
            self.assertIn("WantedBy=timers.target",text)
            words = text.split("ExecStart=")[1].strip()
            self.assertIn("%%$$",words)
            self.assertEqual(self.posix,shlex.split(words.replace("%%","%").replace("$$","$")))

    def test_systemd_without_crontab_or_signed_out(self):
        self.cron = False
        for _ in self.play("linux"): self.assertNotIn("signed in",self.told)
        self.linger = b"no"
        for _ in self.play("linux"): self.assertIn("loginctl enable-linger",self.told)
        self.manager = False
        with patch.object(sys,"platform","linux"),redirect_stderr(io.StringIO()) as said:
            self.assertEqual(1,clock.main(["on","--at","02:30","--until","07:00"]))
        self.assertIn("Cannot read crontab",said.getvalue())

    def test_cron(self):
        self.manager = False
        for text in self.play("linux"):
            self.assertEqual(1,self.table.count(b"night.py"))
            self.assertIn(r"\%",text)
            self.assertTrue(text.startswith("30 2 * * * "))
            self.assertEqual(self.posix,shlex.split(text.split(maxsplit=5)[5].split(" >/dev")[0].replace(r"\%","%")))

    def test_windows(self):
        for self.admin in (True,False):
            for text in self.play("win32"):
                self.assertIn("T02:30:00",text)
                self.assertEqual(not self.admin,"while you are signed in" in self.told)

    def test_only_its_own(self):
        """Somebody else's cron line, an agent whose file has gone."""
        self.manager = False
        self.table = theirs = b"0 1 * * * archive-logs # edge-llm-bench.night\n"
        with patch.object(sys,"platform","linux"):
            self.call("on","--at","04:15","--until","07:00","--",*ARGS)
            self.assertIn(theirs,self.table)
            self.manager = True
            self.call("on","--at","04:15","--until","07:00","--",*ARGS)
            self.assertEqual(theirs,self.table)
            self.call("off")
        with patch.object(sys,"platform","darwin"):
            self.call("on","--at","04:15","--until","07:00","--",*ARGS)
            (self.home/"Library/LaunchAgents"/(clock.NAME+".plist")).unlink()
            self.call("off")
        self.assertFalse(self.tasks)

    def refused(self, platform):
        """Neither on nor off touches an entry that somebody wrote under the same name."""
        before = {p:(p.is_symlink(),p.read_bytes()) for p in self.home.rglob("*") if p.is_file()},dict(self.tasks),self.table
        for args in (["off"],["on","--at","04:15","--until","07:00","--",*ARGS]):
            with patch.object(sys,"platform",platform),redirect_stderr(io.StringIO()) as said: self.assertEqual(1,clock.main(args))
            self.assertIn(clock.NAME,said.getvalue())
            self.assertIn("not written by clock.py",said.getvalue())
            self.assertEqual(before,({p:(p.is_symlink(),p.read_bytes()) for p in self.home.rglob("*") if p.is_file()},self.tasks,self.table))

    def test_an_entry_of_the_same_name(self):
        folder = self.home/".config/systemd/user"; folder.mkdir(parents=True)
        service,timer = (folder/(clock.NAME+s) for s in (".service",".timer"))
        other = self.home/"backup.service"
        service.write_text(f"[Service]\nNice=10\nExecStart=/usr/bin/python3 {clock.NIGHT} --until 07:00\n"); self.refused("linux")
        service.write_text("[Service]\nType=oneshot\nExecStart=/home/me/my-night.py --until 07:00\n"); self.refused("linux")
        service.rename(other); service.symlink_to(other); self.refused("linux")
        service.unlink(); timer.write_text("[Timer]\nOnCalendar=weekly\n"); self.refused("linux")
        timer.unlink(); other.unlink()
        folder = self.home/"Library/LaunchAgents"; folder.mkdir(parents=True)
        file,doc = folder/(clock.NAME+".plist"),dict(Label=clock.NAME,ProgramArguments=["/bin/my-backup"],RunAtLoad=True)
        file.write_bytes(plistlib.dumps(doc)); self.refused("darwin")
        file.write_text("not a list"); self.refused("darwin")
        file.unlink(); self.tasks["gui/42/"+clock.NAME] = doc; self.refused("darwin")
        self.tasks = {clock.NAME:"2000-01-01T04:15:00 my-backup"}; self.refused("win32")

    def test_an_entry_from_before(self):
        """Written out as the first version of this file left them, for a clock that was set then."""
        words = ("/usr/bin/env","PATH=/usr/bin:/bin","/usr/bin/python3","/home/ann/bench/next/tools/night.py","--set","BENCH_KEEP_FREE=92",
                 "--at","03:00","--until","03:40","--wait-with","sh -c 'until [ -e /dev/shm/quiet ]; do sleep 5; done'")
        self.admin = True
        folder = self.home/".config/systemd/user"; folder.mkdir(parents=True)
        files = {".service":"[Service]\nType=oneshot\nExecStart="+" ".join('"%s"' % w for w in words)+"\n",
                 ".timer":"[Timer]\nOnCalendar=*-*-* 03:00:00\n[Install]\nWantedBy=timers.target\n"}
        agents = self.home/"Library/LaunchAgents"; agents.mkdir(parents=True)
        agent = dict(Label=clock.NAME,ProgramArguments=list(words),StandardErrorPath="/home/ann/bench/mine/logs/clock.txt",
                     StartCalendarInterval=dict(Hour=3,Minute=0))
        task = "2000-01-01T03:00:00 "+sp.list2cmdline(words[3:])
        line = b"0 3 * * * "+shlex.join(words).encode()+b" >/dev/null 2>>/home/ann/clock.txt # edge-llm-bench.night\n"
        for action in ["off"],["on","--at","04:15","--until","07:00",*self.args[6:]]:
            for s,text in files.items(): (folder/(clock.NAME+s)).write_text(text)
            self.tasks = {clock.NAME+".timer":True}
            with patch.object(sys,"platform","linux"): self.call(*action)
            self.assertEqual(action[0]=="on",(folder/(clock.NAME+".timer")).exists())
            self.assertFalse([p for p in folder.iterdir() if "/home/ann" in p.read_text()])
            (agents/(clock.NAME+".plist")).write_bytes(plistlib.dumps(agent)); self.tasks = {"gui/42/"+clock.NAME:agent}
            with patch.object(sys,"platform","darwin"): self.call(*action)
            self.assertNotIn(agent,self.tasks.values())
            self.tasks = {clock.NAME:task}
            with patch.object(sys,"platform","win32"): self.call(*action)
            self.assertNotIn(task,self.tasks.values())
            self.tasks,self.manager,self.table = {},False,OTHER+line
            for p in folder.iterdir(): p.unlink()
            with patch.object(sys,"platform","linux"): self.call(*action)
            self.assertNotIn(line,self.table)
            self.manager = True

    def test_bad_time(self):
        for at in ("02:60","24:00","2:00","07:00"):
            with self.assertRaises(SystemExit),redirect_stderr(io.StringIO()):
                clock.main(["on","--at",at,"--until","07:00"])
        self.assertFalse(self.calls)

if __name__ == "__main__": unittest.main()
