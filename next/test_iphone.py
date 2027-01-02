"""No phone, network or Xcode. Adapted from scripts/test_iphone_app.py's file-backed xcrun."""
import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import engines, fetch, iphone, places, read_lists, releases, run, week
from plan import plan

sys.path.insert(0, str(iphone.ROOT))
from next import choose, read, watch
from next.tests.clock_inputs import setUpModule

PHONE = r'''#!%s
import hashlib, json, os, plistlib, re, shutil, sys, time
from pathlib import Path
tool, args = Path(sys.argv[0]).name, sys.argv[1:]
file = Path(os.environ["FAKE_PHONE"])
root = file.parent
phone = json.loads(file.read_bytes())
def arg(key):
    return args[args.index(key)+1]
def save():
    file.with_suffix(".new").write_text(json.dumps(phone))
    file.with_suffix(".new").replace(file)
def answer(**data):
    Path(arg("--json-output")).write_text(json.dumps(dict(result=data)))
    save()
def no(reason):
    print("NEXT_ERROR " + reason)
    sys.exit(1)
broken = phone.get("broken")
if tool == "adb":
    assert args == ["devices"]
    print("List of devices attached")
elif tool == "security":
    sys.stdout.buffer.write(Path(arg("-i")).read_bytes())
elif tool == "git":
    if "clone" in args:
        assert "https://github.com/google-ai-edge/LiteRT-LM.git" in args
        path = Path(args[-1])
        (path / ".git").mkdir(parents=True)
        (path / "tag").write_text(arg("--branch"))
    else:
        print((Path(arg("-C")) / "tag").read_text())
elif tool == "bash":
    assert "bootstrap.sh" in args[0] and os.getenv("BOOTSTRAP_YARDSTICK_RELEASE") == "1"
elif tool == "xcodebuild" and "build" in args:
    assert "generic/platform=iOS" in args and "Release" in args
    project = Path(arg("-project"))
    source = project.parent
    yml = next(source.glob("*.yml")).read_text()
    assert "NEXT_READY" in (source/"SourcesDDP/DDPApp.swift").read_text()
    number = re.search(r'CFBundleVersion: "([\d.]+)"',yml)[1]
    app = Path(arg("-derivedDataPath"))/"Build/Products/Release-iphoneos/BenchmarkAppDDP.app"
    app.mkdir(parents=True)
    (app/"Info.plist").write_bytes(plistlib.dumps(dict(CFBundleVersion=number,CFBundleIdentifier="com.test.next")))
    (app/"BenchmarkAppDDP").write_bytes((number+phone.get("suffix","")).encode())
    if "mlx" in project.name:
        name, tag = "mlx-swift", "0.33.1"
        path = project/"project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
        path.parent.mkdir(parents=True)
        pins = [dict(identity=n, state=dict(revision=v)) for n,v in re.findall(r'github.com/ml-explore/(mlx-swift(?:-lm)?)\s+revision: (\w+)',yml)]
        if broken == "commits": pins[0]["state"]["revision"] = "0"*40
        path.write_text(json.dumps(dict(pins=pins)))
    elif "llama" in project.name:
        assert (source/"Vendored/llama.xcframework/lib").is_file()
        name, tag = "llama.cpp", (source/"Vendored/llama.xcframework.tag").read_text()
    else:
        name, tag = "litert-lm", (source/"Vendored/LiteRT-LM/tag").read_text()
    (app/"engine-pins.json").write_text(json.dumps({name: dict(version=tag)}))
    phone["built"].append(tag)
    save()
    if broken == "build": no("compile failed")
elif tool != "xcrun" or args[0] != "devicectl":
    if "dwarfdump" in args: print("UUID: abc")
else:
    args = args[1:]
    cmd = " ".join(args[:2]) if args[0] == "list" else " ".join(args[1:3])
    phone["calls"].append(cmd)
    if cmd != "list devices": assert arg("--device") == "UDID-1"
    if cmd == phone.get("fail") and phone["calls"].count("process launch") >= phone.get("after",0) and phone["failures"]:
        phone["failures"] -= 1
        save()
        if cmd == "copy from": Path(arg("--destination")).write_bytes(b"partial")
        no("Phone busy")
    if broken == "cable": no("The device is not connected.")
    version = "24B2" if broken=="update" and phone["calls"].count("process launch") >= 1 and phone.get("checked") else "24B1"
    d = dict(identifier="Core-1",hardwareProperties=dict(productType="iPhone18,1",udid="UDID-1"),
             connectionProperties=dict(transportType="localNetwork" if broken=="wifi" else "wired"),
             deviceProperties=dict(name="Ana’s phone",osVersionNumber="27.0",osBuildUpdate=version))
    if cmd == "list devices": answer(devices=[d,d] if broken=="two" else [d])
    elif cmd == "info details":
        if phone["calls"].count("process launch") >= 2: phone["checked"]=True
        answer(**d)
    elif cmd == "info lockState":
        print("passcodeRequired: " + ("true" if broken=="locked" else "false"))
    elif cmd == "info apps":
        assert arg("--bundle-id") == "com.test.next"
        path = "someone.app" if broken=="foreign" else "BenchmarkAppDDP.app"
        url = "file:///Application/"+str(phone.get("place",0))+"/"+path+"/"
        if phone.get("unlisted") and "process launch" in phone["calls"]:
            phone["unlisted"] -= 1
            save()
            answer(apps=[])
            sys.exit()
        answer(apps=[dict(bundleIdentifier="com.test.next",bundleVersion=phone.get("number"),url=url)] if "number" in phone or broken=="foreign" else [])
    elif cmd == "install app":
        if broken=="refused": no("Unable to install")
        app = Path(args[-1])
        phone["place"] = phone.get("place",0)+1
        phone["installed"] = (app/"BenchmarkAppDDP").read_text()
        phone["number"] = plistlib.loads((app/"Info.plist").read_bytes())["CFBundleVersion"]
        phone["engine"] = json.loads((app/"engine-pins.json").read_bytes())
        save()
    elif cmd.startswith("copy "):
        assert arg("--domain-type") == "appDataContainer" and arg("--domain-identifier") == "com.test.next"
        src, dst = arg("--source"),arg("--destination")
        if cmd == "copy to":
            if broken=="drop" and dst.endswith(".go"): no("Cable lost after transfer")
            assert dst.startswith("tmp/") and not (root/dst).exists()
            if not dst.endswith((".request",".go",".cancel")): phone["sent"].append(Path(src).name)
            shutil.copyfile(src,root/dst)
        else:
            assert not Path(dst).exists()
            shutil.copyfile(root/src,dst)
        save()
    elif cmd == "process launch":
        assert args[args.index("--")-1] == "com.test.next" and "--console" in args and "--terminate-existing" in args
        key = arg("--next")
        req = json.loads((root/"tmp"/(key+".request")).read_bytes())
        assert req["model"]["id"] == arg("--model")
        native = "--prompt-tokens" in args
        if native:
            assert req["prompt"] == "" and "--prompt" not in args and "--thinking" not in args
            assert ("--context" in args) == (arg("--runtime") != "mlx-swift")
        else:
            assert req["prompt"].startswith("Explain")
        save()
        sys.stdout.buffer.write(b"llama metadata \xc4\x8a\xc4\r\n")
        store = root/"Library/next"
        hashes = set(req["files"].values())
        for h in hashes:
            part = root/"tmp"/("next-"+h)
            if part.exists() and hashlib.sha256(part.read_bytes()).hexdigest()==h: part.rename(store/h)
        missing = [h for h in hashes if not (store/h).exists()]
        free = phone.get("free",1 if broken=="full" else 10**10)
        if "makeRoom" in req:
            need = req.get("keepFree",2<<30) + sum(req["makeRoom"][h] for h in missing)
            def used(p):
                note = Path(str(p)+".used")
                return (note if note.exists() else p).lstat().st_mtime
            old = [p for p in store.iterdir() if not p.suffix and p.name not in hashes and not p.is_symlink() and p.is_file() and p.stat().st_nlink==1
                   and hashlib.sha256(p.read_bytes()).hexdigest()==p.name]
            for p in sorted(old if free+sum(p.stat().st_size for p in old)>=need else [],key=used):
                if free>=need: break
                if hashlib.sha256(p.read_bytes()).hexdigest()!=p.name: continue
                size = p.stat().st_size
                if not size: continue
                p.unlink()
                print("NEXT_REMOVED",key,p.name,size,flush=True)
                free += size
        print("NEXT_READY",key,free,json.dumps(missing),flush=True)
        while not (root/"tmp"/(key+".go")).exists(): time.sleep(.01)
        for h in missing:
            p = root/"tmp"/("next-"+h)
            assert hashlib.sha256(p.read_bytes()).hexdigest()==h
            p.rename(store/h)
        for h in hashes: (store/(h+".used")).touch()
        if phone["calls"].count("process launch")==phone.get("stall"):
            (root/"waiting").touch()
            while True: time.sleep(1)
        if broken=="hot":
            print("NEXT_ERROR The phone is warm. Let it cool.")
            sys.exit(0)
        arm = arg("--runtime")
        runs = int(arg("--replies")) if "--replies" in args else 1
        def row(i):
            context = int(arg("--context")) if "--context" in args else 2048
            conditions = dict(contextTokensAllocated=(context+255)//256*256) if arm=="llama.cpp" else {}
            base = dict(task=key if broken!="stale" else "old", runtime=arm+("-cpu" if arg("--backend")=="cpu" else ""),
                        conditions=conditions,engineVersion=phone["engine"][arm]["version"],model=req["model"],
                        device=dict(modelIdentifier="iPhone18,1",appBuild=phone["number"],systemVersion="27.0"))
            if native:
                metrics = dict(coldRun=i==0,initialThermalState="nominal",finalThermalState="fair",
                               promptTokenCount=int(arg("--prompt-tokens")),generatedTokenCount=int(arg("--tokens")),
                               promptTokensPerSecond=1024,decodeTokensPerSecond=32,totalGenerationTimeSeconds=9.125)
                if arm != "litert-lm": metrics["firstTokenLatencyMS"] = 1000
                if arm != "mlx-swift": metrics.update(contextTokensConfigured=context,memoryPeakMB=456,memoryMedianMB=432)
                return dict(base,run=i+1,runs=runs,metrics=metrics,**({"promptSplit":"512+511+1" if arg("--prompt-tokens")=="1024" else arg("--prompt-tokens")} if arm=="mlx-swift" else {}))
            if arm=="llama.cpp": conditions.update(chatTemplate="jinja",thinking="template-default")
            if "--thinking" in args: conditions["thinking"] = arg("--thinking")=="true"
            return dict(base,parameters=dict(maxTokens=int(arg("--tokens"))),
                        outputSample="On-device AI runs locally.\n<<< reply 3 >>> Café",
                        metrics=dict(coldRun=i==0,stopReason="length",initialThermalState="nominal",finalThermalState="fair",
                                     promptTokenCount=20,generatedTokenCount=10,promptTokensPerSecond=100,decodeTokensPerSecond=25,
                                     firstTokenLatencyMS=219,firstTokenDecodedMS=215,memoryPeakDuringDecodeMB=456,memoryMedianMB=432,
                                     contextTokensConfigured=context,totalGenerationTimeSeconds=.61))
        rows = [row(i) for i in range(runs)]
        if broken=="no clock":
            for r in rows:
                del r["metrics"]["firstTokenDecodedMS"]
                r["metrics"].update(firstTokenLatencyMS=450,stopReason="stop")
        if broken=="memory":
            for i,r in enumerate(rows): r["metrics"]["memoryMedianMB"] = 310+30*i
        if broken=="processor": rows[-1]["runtime"] += "-cpu"
        rows[-1].update(phone.get("row",{}))
        for field in ("conditions","metrics","device"):
            rows[-1][field].update(phone.get(field,{}))
        (root/"tmp"/(key+".json")).write_text(json.dumps(rows[:-1] if broken=="short" else rows))
        sys.exit(0)
    else: no(cmd)
    save()
''' % sys.executable


class Phone(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        (root / "tmp").mkdir()
        self.store = root / "Library/next"
        self.store.mkdir(parents=True)
        self.file = root / "phone.json"
        self.phone(calls=[], built=[], sent=[])
        for name in ("adb", "git", "bash", "security", "codesign", "xcodebuild", "xcodegen", "xcrun"):
            (root / name).write_text(PHONE)
            (root / name).chmod(0o755)
        # What runs beside the tests on this computer is no launch of theirs.
        (root / "ps").write_text('#!/bin/sh\n[ "$*" = "-ax -o command=" ] || exec /bin/ps "$@"\n')
        (root / "ps").chmod(0o755)
        rights = plistlib.loads((iphone.ROOT / "ios/BenchmarkApp/BenchmarkApp.entitlements").read_bytes())
        rights.update({"application-identifier":"T.com.test.next","com.apple.developer.team-identifier":"T","get-task-allow":True})
        (root / "profile").write_bytes(plistlib.dumps(dict(Entitlements=rights, ExpirationDate=datetime.datetime(2099,1,1))))
        (root / "sign").write_text(json.dumps(dict(identity="test",profile=str(root / "profile"))))
        stack.enter_context(patch.dict(os.environ, PATH=str(root)+os.pathsep+os.environ["PATH"], BENCH_CACHE=str(root / "cache"),
                                      FAKE_PHONE=str(self.file), BENCH_MINE=str(root/"lists"), BENCH_IOS_SIGNING=str(root / "sign"), HOME=str(root)))
        stack.enter_context(patch.object(places, "LOCKS", root / "locks"))
        stack.enter_context(patch.object(fetch, "look", side_effect=AssertionError("network")))
        stack.enter_context(patch.object(releases, "request", self.request))
        stack.enter_context(patch.object(releases, "NOT_BUILT", {}))
        (root / "lists").mkdir()
        self.book = read_lists.read()
        stack.enter_context(patch.object(read_lists, "read", return_value=self.book))
        (root / "ops/dashboard-v1").mkdir(parents=True)
        (root / "ops/dashboard-v1/schedule.json").write_bytes((iphone.ROOT / "ops/dashboard-v1/schedule.json").read_bytes())
        stack.enter_context(patch.object(iphone, "ROOT", root))
        self.book["files"] = {}
        for kind in ("gguf","litertlm","mlx"):
            path = root / ("model." + kind)
            if kind == "mlx":
                path.mkdir()
                (path / "config.json").write_text("{}")
                (path / "model.safetensors").write_bytes(b"weights")
                (path / "tokenizer.json").write_text('{"token":1}')
            else: path.write_bytes(kind.encode())
            self.book["files"][kind] = dict(id=kind,kind=kind,model="qwen3-0.6b",facts=dict(bits="4"),**{"from":str(path)})
            self.book._locations["files",kind] = "files.jsonl:1"

    def now(self):
        return json.loads(self.file.read_bytes())

    def phone(self, **kw):
        self.file.write_text(json.dumps(dict(self.now() if self.file.exists() else {}, **kw)))

    def request(self, url, target=None, part=None):
        data = io.BytesIO()
        with zipfile.ZipFile(data,"w") as archive:
            archive.writestr(zipfile.ZipInfo("build-apple/llama.xcframework/lib"), b"binary")
        if target:
            target.write_bytes(data.getvalue())
            return hashlib.sha256(data.getvalue()).hexdigest()
        if "LiteRT-LM/" in url: return [dict(tag_name="v0.21.0",published_at="2026-12-01")]
        self.assertIn("ggml-org/llama.cpp/",url)
        return [dict(tag_name=tag, published_at="2026-12-01",assets=[
            dict(name=f"llama-{tag}-xcframework.zip",size=len(data.getvalue()),browser_download_url="https://example.org/a",
                 digest="sha256:"+hashlib.sha256(data.getvalue()).hexdigest())]) for tag in getattr(self,"tags",("b123","b124"))]

    def weekly_call(self, file, *args, timeout=None, said=None, **kw):
        root = self.home/"results"
        if file.name == "make.py":
            self.launches, _ = read.read(root,self.book)
            self.view, _, _ = choose.choose(self.launches,self.book,dict(inside=True))
            self.pairs = watch.watch(self.view,self.book)["pairs"]
            return
        if "--plan" in args and hasattr(self,"runner"):
            return self.runner(self.home/"run.py",*args,timeout=timeout,said=said)
        opts = ["--launches","1","--replies","4","--rest","0"] if "--plan-only" in args else []
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            status = run.main([*map(str,args),*opts])
        if said is not None: said[:] = err.getvalue().splitlines()
        if status: raise ValueError(err.getvalue().splitlines()[-1])
        return out.getvalue(), status

    def test_week(self):
        root = self.home/"results"
        (root/"orders").mkdir(parents=True)
        self.tags = []
        for tag in ("b123","b124"):
            self.tags.append(tag)
            a = SimpleNamespace(on="Core-1",results=root,page=self.home/"page",dry_run=False,end=None,
                                model=["qwen3-0.6b"],processor=["gpu"],runtime=["llama.cpp"],task=["short-chat"],fact=[])
            ans = dict(moved=False,errors=[],orders=dict(open=0,done=0,given_up=0),waiting=[],given_up=[],measured=[])
            with contextlib.ExitStack() as stack, patch.object(week,"call",self.weekly_call), releases.one_run(), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                week.tick(a,ans,[],[],[],stack)
            self.assertEqual(1,ans["orders"]["done"],ans)
            self.assertEqual([],ans["errors"])
        self.assertEqual(5,self.now()["calls"].count("process launch"))
        self.assertTrue(self.pairs)

    def weekly(self, *tasks, day=0, code=0, night=None):
        root = self.home/"results"
        start = datetime.datetime.now().astimezone().replace(hour=8,minute=0,second=0,microsecond=0) + datetime.timedelta(days=day)
        select = ["--runtime","llama.cpp","--processor","gpu","--task",*tasks] if tasks else []
        with patch.object(week,"now",return_value=start), patch.object(week,"call",self.weekly_call), \
                releases.one_run(), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            status = week.main(["--results",str(root),"--page",str(self.home/"page"),"--on","Core-1","--until","18:00",*select],night)
        lines = out.getvalue().splitlines()
        self.report = "\n".join(lines[:-1])
        self.answer = json.loads(lines[-1])
        self.assertEqual(code,status,out.getvalue())
        return [root/sid for sid in self.answer["measured"]]

    def use_runner(self):
        self.runner = week.call
        (self.home/"lists/files.jsonl").write_text(json.dumps(self.book["files"]["gguf"])+"\n")
        (self.home/"run.py").write_text(f"""import runpy, sys
sys.path.insert(0,{str(week.HERE)!r})
import iphone, releases
iphone.ROOT = iphone.Path.home()
releases.request = lambda *args: sys.exit("Unexpected download")
runpy.run_path({str(week.HERE/'run.py')!r},run_name="__main__")
""")

    def test_time_limit(self):
        self.tags = ["b123"]
        self.phone(stall=4)
        self.use_runner()
        # Let the clock reach 18:00 as soon as the third launch stalls, the fourth start of the app.
        waiting = self.home/"waiting"
        class Deadline(subprocess.Popen):
            def wait(proc,timeout=None):
                if "--plan" in proc.args and timeout and timeout>week.GRACE:
                    self.assertEqual(10*3600,timeout)
                    end = time.monotonic()+60
                    while proc.poll() is None and not waiting.exists() and time.monotonic()<end: time.sleep(.02)
                    if proc.poll() is None: raise subprocess.TimeoutExpired(proc.args,timeout)
                return super().wait(timeout)
        with patch.object(week.sp,"Popen",Deadline):
            first, = self.weekly("short-chat","native-benchmark-1024x256","native-benchmark-20x128",code=1)
        self.assertTrue(waiting.exists(),self.report)
        self.phone(stall=None)
        report = self.report
        doc = week.read(first/"plan.json")
        self.assertEqual("ios-arm64",doc["platform"])
        self.assertEqual("stopped",plan.state(first)["closed"])
        self.assertIn("time-limit",[json.loads(s)["what"] for s in (first/"events.jsonl").read_text().splitlines()])
        wanted = [x["id"] for _,x,_ in plan._order(doc["rows"])]
        saved = {p:p.read_bytes() for p in first.glob("[0-9]*.json")}
        self.assertEqual(2,len(saved))
        self.assertEqual({p.stem for p in saved},{Path(r["id"].split("#")[0]).name for r in self.launches})
        self.assertTrue(self.view["numbers"])
        self.tags.append("b124")
        rest, new = self.weekly("short-chat",day=1)
        self.assertEqual(saved,{p:p.read_bytes() for p in saved})
        self.assertEqual(doc["week"],week.read(rest/"plan.json")["week"])
        self.assertNotEqual(doc["week"],week.read(new/"plan.json")["week"])
        self.assertRegex(report,r"time limit.*1 row left")
        self.assertEqual(wanted,[week.read(p)["launch"] for f in (first,rest) for p in sorted(f.glob("[0-9]*.json"))])

    def waits(self):
        delays = []
        def sleep(seconds):
            if seconds >= 1: delays.append(seconds)
            else: time.sleep(seconds)
        clock = patch.object(iphone,"time",SimpleNamespace(sleep=sleep,monotonic=lambda:time.monotonic()+3600*len(delays)))
        clock.start()
        self.addCleanup(clock.stop)
        return delays

    def test_phone_answers_after_a_wait(self):
        waits = self.waits()
        self.measure("--release","b123")
        for cmd in ("info details","copy from"):
            with self.subTest(call=cmd):
                self.phone(calls=[],fail=cmd,after=1,failures=1)
                self.measure("--release","b123")
                calls = self.now()["calls"]
                self.assertEqual(2,calls[calls.index("process launch"):].count(cmd))
                self.assertEqual(1,calls.count("process launch"))
                self.assertEqual(1,len(self.records()))
        self.assertEqual(2,len(waits))

    def test_three_failed_copies(self):
        waits = self.waits()
        self.tags = ["b123"]
        self.book["machines"]["iPhone18,1"].update(launches=1,rest=0,replies=4)
        rule = dict(model="qwen3-0.6b",processor="gpu",task=["short-chat","native-benchmark-1024x256","native-benchmark-20x128"],runtime="llama.cpp",bits=["4"])
        self.book["nights"] = dict(test=dict(id="test",machine="kind:iPhone",days=7,trial=True,when=rule))
        self.phone(fail="copy from",after=3,failures=3)
        first, cut = self.weekly(code=1)
        self.assertEqual(5,self.now()["calls"].count("copy from"))
        self.assertEqual(2,len(waits))
        self.assertTrue(0 < waits[0] < waits[1] and sum(waits)<30)
        self.assertEqual(["done","stopped"],[plan.state(f)["closed"] for f in (first,cut)])
        self.assertEqual(1,len(list(first.glob("[0-9]*.json"))))
        self.assertFalse(list(cut.glob("[0-9]*.json")))
        self.assertEqual(3,self.now()["calls"].count("process launch"))      # nothing more on a phone that is gone
        self.assertIn("iPhone stopped answering with 1 row left",self.report)
        self.assertIn("1 row waits for the iPhone",self.report)
        rest = self.weekly(day=1)      # two orders of the same moment, in any order
        self.assertEqual(2,len(rest))
        self.assertIn(week.read(cut/"plan.json")["week"],[week.read(f/"plan.json")["week"] for f in rest])
        self.assertEqual(5,self.now()["calls"].count("process launch"))

    def test_an_app_of_somebody_else(self):
        self.tags = ["b123"]
        self.book["machines"]["iPhone18,1"].update(launches=1,rest=0,replies=4)
        rule = dict(model="qwen3-0.6b",processor="gpu",task=["short-chat","native-benchmark-1024x256"],runtime="llama.cpp",bits=["4"])
        self.book["nights"] = dict(test=dict(id="test",machine="kind:iPhone",days=7,trial=True,when=rule))
        self.phone(number="20260909.51",engine={"Other app":{}})
        sittings = self.weekly(code=1)
        self.assertEqual(1,len(sittings))      # the other row is not tried against the same app
        self.assertEqual(1,self.report.count("by hand"),self.report)
        self.assertIn("1 row waits for the iPhone",self.report)
        self.assertFalse({"install app","process launch"} & set(self.now()["calls"]))

    def test_an_app_that_was_removed(self):
        """It is nobody else's app, so the rows behind it are still measured."""
        place = iphone.IPhone("UDID-1")
        place.bundle, place.processor, place.installation = "com.test.next", "gpu", ("1","a")
        place.request = dict(model={})
        for there, said, over in ((None,"gone from the iPhone",False),(("1","b"),"Another app",True)):
            with patch.object(place,"installed",return_value=there), patch.object(place,"check"), self.assertRaisesRegex(RuntimeError,said) as caught:
                place.start(["BenchmarkAppDDP.app","--backend","gpu"],None,self.home,60)
            self.assertIs(over,iphone.over(str(caught.exception)))

    def test_a_wish_ends_with_the_phone(self):
        """The page asks for a pair once more, and the phone goes while its releases are looked up."""
        number = lambda tag: dict(release=tag,file=dict(mark="m",name="a.gguf"))
        page = self.home/"page"; page.mkdir()
        (page/"watch.json").write_text(json.dumps(dict(again=[dict(row="r",runtime="llama.cpp",new=2,olds=dict(x=1),releases=["b123","b124"])])))
        (page/"view.json").write_text(json.dumps(dict(numbers={"1":number("b123"),"2":number("b124")},rows=[
            dict(id="r",machine="iPhone18,1",model="qwen3-0.6b",task="short-chat",processor="gpu")])))
        self.book["files"]["gguf"]["mark"] = "m"
        last = dict(wanted=dict(machine="iPhone18,1",rows=[]))
        for on, why in (("Core-1",iphone.GONE),("Core-1","no such release"),(None,iphone.GONE)):
            idle, a = [], SimpleNamespace(on=on,page=page,fact=[],model=None,task=None,processor=None)
            ask = lambda: week.wished("llama.cpp",self.book["runtimes"]["llama.cpp"],last,[],0,a,[],self.book,idle,[],[])
            with patch.object(week,"belongs",return_value=True), patch.object(releases,"named",side_effect=ValueError(why)):
                if on and why==iphone.GONE: self.assertRaisesRegex(ValueError,"stopped answering",ask)
                else:
                    self.assertIsNone(ask())
                    self.assertIn(why,idle[-1])

    def test_one_app_that_fails(self):
        self.tags = ["b123"]
        self.book["machines"]["iPhone18,1"].update(launches=1,rest=0,replies=4)
        rule = dict(model="qwen3-0.6b",processor="gpu",task=["short-chat","native-benchmark-1024x256"],runtime="llama.cpp",bits=["4"])
        self.book["nights"] = dict(test=dict(id="test",machine="kind:iPhone",days=7,trial=True,when=rule))
        for cmd in ("install app","process launch"):
            with self.subTest(call=cmd):
                self.phone(calls=[],fail=cmd,failures=1)
                self.weekly(code=1)
                self.assertNotIn("stopped answering",self.report)
                self.assertTrue(self.now()["calls"].count("process launch"))
                self.assertTrue(list((self.home/"results").rglob("0001.json")))      # the other row was measured
                shutil.rmtree(self.home/"results")
                shutil.rmtree(self.home/".cache/edge-llm-bench")
                file = json.loads(self.file.read_text()); file.pop("number",None); self.file.write_text(json.dumps(file))

    def test_install_without_an_answer(self):
        self.waits()
        call = iphone.call
        def cut(*args, **kw):
            said = call(*args,**kw)
            if args[1]=="install": self.phone(fail="info apps",after=0,failures=3)
            return said
        with patch.object(iphone,"call",cut): self.measure("--release","b123",code=2)
        self.measure("--release","b123")      # the app on the phone is ours
        self.assertEqual(1,self.now()["calls"].count("install app"))
        self.assertFalse(list((self.home/".cache").rglob("*.new")))
        with patch.object(iphone,"call",cut): self.measure("--release","b124",code=2)
        self.measure("--release","b123")      # another app is asked for first
        self.assertEqual(3,self.now()["calls"].count("install app"))

    def test_somebody_elses_app_after_a_lost_answer(self):
        """The same day and count from another folder is another number, and an old number without the last part proves nothing."""
        self.measure("--release","b123")
        ours = self.now()["number"]
        self.assertRegex(ours,r"^\d{8}\.\d+\.\d{9}$")
        receipt, = (p for p in (self.home/".cache/edge-llm-bench/iphone").iterdir() if p.is_file() and not p.suffix)
        mark = receipt.read_text().split()[2]
        day = ours.rsplit(".",1)[0]
        for noted, there, mine in ((ours,ours,True),(ours,day+".1",False),(day,day,False),(day+".1",day+".1",False),(day+".123456",day+".123456",False)):
            with self.subTest(noted=noted,there=there):
                receipt.unlink(missing_ok=True)
                receipt.with_suffix(".new").write_text(f"{noted} {mark}")
                self.phone(number=there,place=self.now()["place"]+1,calls=[])
                said = self.measure("--release","b123",code=0 if mine else 2)
                self.assertEqual(not mine,"Another app" in said)
                self.assertNotIn("install app",self.now()["calls"])
        for there, mine in ((ours,True),(day,False)):
            with self.subTest(receipt=there):
                receipt.with_suffix(".new").unlink(missing_ok=True)
                url = "file:///Application/"+str(self.now()["place"])+"/BenchmarkAppDDP.app/"
                receipt.write_text(" ".join((there,hashlib.sha256(url.encode()).hexdigest(),mark)))
                self.phone(number=there,calls=[])
                said = self.measure("--release","b123",code=0 if mine else 2)
                self.assertEqual(not mine,"Another app" in said)
                self.assertNotIn("install app",self.now()["calls"])

    def test_no_second_write(self):
        waits = self.waits()
        for cmd in ("install app","copy to","process launch"):
            with self.subTest(call=cmd):
                self.phone(calls=[],fail=cmd,failures=3)
                self.measure("--release","b123",code=2)
                self.assertEqual(1,self.now()["calls"].count(cmd))
        self.assertFalse(waits)

    def stored(self, data, used):
        path = self.store/hashlib.sha256(data).hexdigest()
        path.write_bytes(data)
        os.utime(path,(1,1))
        note = Path(str(path)+".used")
        note.touch()
        os.utime(note,(used,used))
        return path

    def shards(self, free):
        self.tags = ["b123"]
        self.phone(free=free)
        first = self.home/"model-00001-of-00002.gguf"
        first.write_bytes(b"keep")
        (self.home/"model-00002-of-00002.gguf").write_bytes(b"new part")
        self.book["files"]["gguf"]["from"] = str(first)
        self.use_runner()
        return self.stored(b"keep",1)

    def models(self):
        return {p for p in self.store.iterdir() if p.suffix!=".used"}

    def scheduled(self):
        return dict(new=[],ready=[],finished=set(),end=week.now()+datetime.timedelta(days=1),make_room_on_iphone=True)

    def test_no_permission(self):
        current = self.shards(2<<30)
        old = self.stored(b"old model",2)
        self.assertIn("bytes free",self.measure("--release","b123",code=2))
        self.weekly("short-chat",code=1)
        self.assertIn("bytes free",self.report)
        self.assertEqual({current,old},self.models())
        self.assertFalse(self.now()["sent"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            run.main(["--make-room-on-iphone","--on","Core-1","--plan",str(next(self.home.rglob("plan.json")))])

    def test_a_folder_with_two_kinds(self):
        folder, app, prompt = self.home/"mixed", self.home/"test.app", self.home/"prompt"
        folder.mkdir()
        app.mkdir()
        prompt.write_text("Hi")
        for name in ("model.safetensors", "model.onnx", "model.onnx.data"): (folder/name).write_bytes(name.encode())
        (folder/"config.json").write_text("{}")
        (folder/"genai_config.json").write_text('{"model":{"decoder":{"filename":"model.onnx"}}}')
        (app/"Info.plist").write_bytes(plistlib.dumps(dict(CFBundleIdentifier="test", CFBundleVersion="20270101.1.123456789")))
        phone, mark = SimpleNamespace(check=lambda:None, device=("id","phone"), installed=lambda:("20270101.1.123456789","url"), known={}), "sha256:"+"1"*64
        (self.home/".cache/edge-llm-bench/iphone").mkdir(parents=True)
        with patch.object(iphone, "text", side_effect=["20270101.1.123456789 url "+mark, "", "", ""]):
            iphone.IPhone.stage(phone, app, {"file":folder}, prompt, mark)
        self.assertEqual({"config.json","model.safetensors"}, set(phone.request["files"]))

    def test_enough_room(self):
        self.shards((2<<30)+8)
        old = self.stored(b"old model",2)
        self.weekly("short-chat",night=self.scheduled())
        self.assertTrue(old.exists())
        self.assertNotIn("removed",self.report)

    def test_process_list(self):
        place, file = iphone.IPhone("UDID-1"), self.home/"hold"
        detail = dict(connectionProperties=dict(transportType="wired"),hardwareProperties=dict(udid="UDID-1",productType="iPhone18,1"),
                      deviceProperties=dict(osVersionNumber="27.0",osBuildUpdate="24B1"))
        place.holds = [file]
        other = "/usr/bin/devicectl device process launch --device UDID-1 a.b"
        jobs, fails = [], []
        def ps(command, **_):
            kind = "parents" if "ppid=" in command[-1] else "jobs"
            if kind in fails:
                fails.remove(kind)
                raise subprocess.TimeoutExpired("ps",10)
            return f"{os.getpid()} 1\n1 0\n" if kind == "parents" else "\n".join(jobs)
        def check(failing, during=lambda: None, running=(), owner=None, question=place.check):
            """The named lists fail; DURING is what happens while it waits."""
            fails[:], jobs[:] = failing, running
            file.write_text(json.dumps(dict(pid=owner or os.getpid())))
            with patch.object(place,"info",return_value=detail), patch.object(iphone,"call",return_value="passcodeRequired: false"), \
                 patch.object(iphone.time,"sleep",lambda s: s and during()), patch.object(iphone.sp,"check_output",side_effect=ps):
                return question()
        taken, started = lambda: file.write_text('{"pid": 99999999}'), lambda: jobs.append(other)
        for failing in (["jobs"],["parents"]):
            self.assertEqual("iPhone18,1",check(failing))
            for during in (taken,started):
                with self.assertRaisesRegex(RuntimeError,"Another benchmark"): check(failing,during)
        with self.assertRaisesRegex(RuntimeError,"Another benchmark"): check(["parents"],jobs.clear,[other])      # it was seen, and then it ended
        with self.assertRaisesRegex(RuntimeError,"Another benchmark"): check(["parents"],file.unlink,owner=99999999)
        with self.assertRaisesRegex(RuntimeError,"ps failed: TimeoutExpired"): check(["jobs"]*3)
        def facts():
            with patch.object(place,"check",return_value="iPhone18,1"): return place.facts()
        with self.assertRaisesRegex(RuntimeError,"Another benchmark"): check(["parents"],started,question=facts)

    def test_unlisted_app(self):
        self.phone(unlisted=1)
        self.measure("--release","b123","--launches","2")
        self.assertEqual(1,self.now()["calls"].count("install app"))

    def test_gone_app(self):
        self.phone(unlisted=3)
        self.assertIn("The app is gone from the iPhone",self.measure("--release","b123","--launches","2",code=2))
        self.assertEqual(0,self.now()["unlisted"])

    def test_keep_free_gb(self):
        self.shards(3_500_000_000)
        old = self.stored(b"old part",2)
        plan = self.home/"plan.json"
        plan.write_text(self.measure("--release","b123","--plan-only"))
        phone = self.book["machines"]["iPhone18,1"]
        phone["keep_free_gb"] = 3.5
        (self.home/"lists/machines.jsonl").write_text(json.dumps(phone)+"\n")      # the night's runner reads the lists itself
        self.assertIn("Need 3500000008 including 3.5 GB",self.measure("--plan",str(plan),code=2))      # an order made before
        order = json.loads(plan.read_text())
        order["machine"], order["lines"]["machine"] = "a line of then", dict(order["lines"]["machine"], id="a line of then", also=["iPhone18,1"])
        then = self.home/"then.json"
        then.write_text(json.dumps(order))
        self.assertIn("Need 3500000008 including 3.5 GB",self.measure("--plan",str(then),code=2))      # the phone had no line of its own
        self.assertIn("Need 3500000008 including 3.5 GB",self.measure("--release","b123",code=2))
        self.assertTrue(old.exists())
        self.assertFalse(self.now()["sent"])
        self.weekly("short-chat",night=self.scheduled())
        self.assertFalse(old.exists())
        self.assertEqual(["model-00002-of-00002.gguf"],self.now()["sent"])

    def test_two_gb(self):
        self.shards(2_000_000_008)
        self.book["machines"]["iPhone18,1"]["keep_free_gb"] = 2
        self.measure("--release","b123")
        self.assertEqual(["model-00002-of-00002.gguf"],self.now()["sent"])

    def test_oldest_first(self):
        current = self.shards(2<<30)
        newer = self.stored(b"last model",5)
        first = self.stored(b"first",3)
        second = self.stored(b"two",4)
        target = self.home/"outside"
        target.write_bytes(b"outside")
        link = self.store/hashlib.sha256(b"outside").hexdigest()
        link.symlink_to(target)
        os.utime(link,(2,2),follow_symlinks=False)
        partial = self.stored(b"wrong digest",2)
        partial.write_bytes(b"part")
        os.utime(partial,(2,2))
        folder, = self.weekly("short-chat",night=self.scheduled())
        self.assertIn("removed 2 files (8 bytes)",self.report)
        events = [json.loads(s) for s in (folder/"events.jsonl").read_text().splitlines()]
        launch = week.read(folder/"0001.json")["launch"]
        self.assertEqual(["removed","removed","prepared","began","ended","closed"],[e["what"] for e in events])
        self.assertEqual([dict(launch=launch,digest=p.name,bytes=n) for p, n in ((first,5),(second,3))],
                         [{k:v for k,v in e.items() if k not in ("what","at")} for e in events[:2]])
        self.assertEqual([],plan.state(folder)["notes"])
        self.assertEqual({newer,current,link,partial,self.store/hashlib.sha256(b"new part").hexdigest()},self.models())
        self.assertTrue(link.is_symlink())
        self.assertEqual(b"outside",target.read_bytes())
        self.assertEqual(1,current.stat().st_mtime)
        self.assertGreater(Path(str(current)+".used").stat().st_mtime,5)
        self.assertEqual({p.name for p in (current,newer,first,second,partial)} | {hashlib.sha256(b"new part").hexdigest()},
                         {p.stem for p in self.store.glob("*.used")})
        self.assertEqual(["model-00002-of-00002.gguf"],self.now()["sent"])

    def test_removed_before_copy_failed(self):
        self.shards(2<<30)
        old = self.stored(b"old part",2)
        names = self.home/".cache/edge-llm-bench/iphone/names.json"      # what an earlier launch from this Mac sent
        names.parent.mkdir(parents=True,exist_ok=True)
        names.write_text(json.dumps({old.name:"weights/old.gguf"}))
        self.phone(fail="copy to",after=1,failures=1)
        folder, = self.weekly("short-chat",night=self.scheduled(),code=1)
        self.assertIn("removed 1 file (8 bytes)",self.report)
        log = (folder/"events.jsonl").read_text()
        gone, began, closed = map(json.loads,log.splitlines())
        self.assertEqual(("removed","began","closed"),(gone["what"],began["what"],closed["what"]))
        self.assertEqual((began["launch"],old.name,8),(gone["launch"],gone["digest"],gone["bytes"]))
        self.assertNotIn("old.gguf",log)      # events.jsonl is published, a name can be private
        self.assertNotIn("UDID-1",log)
        self.assertEqual(3,len(json.loads(names.read_text())))      # and the two parts of this one
        self.assertFalse(self.now()["sent"])

    def test_removal_lines(self):
        phone = iphone.IPhone("UDID-1")
        seen = []
        phone.on_removed = lambda digest,size: seen.append((digest,size))
        def send(words):
            stream = io.BytesIO(("NEXT_REMOVED other bad line\nNEXT_REMOVED key "+words+"\n").encode())
            phone.send(SimpleNamespace(poll=lambda:1),stream,None,"key",60)
        for words in ("1 8","A"*64+" 8","z"*64+" 8","a"*63+" 8","a"*64+" -1","a"*64+" 1.5","a"*64+" 1 more"):
            with self.subTest(words), self.assertRaisesRegex(RuntimeError,"Invalid removal"): send(words)
        self.assertEqual(([],0,0),(seen,phone.removed,phone.removed_bytes))
        send("a"*64+" 8")
        self.assertEqual([("a"*64,8)],seen)

    def test_nothing_goes_when_all_would_not_be_enough(self):
        self.shards(1<<30)
        old = self.stored(b"old part",2)
        self.weekly("short-chat",night=self.scheduled(),code=1)
        self.assertTrue(old.exists())
        self.assertNotIn("removed",self.report)

    def test_still_full(self):
        current = self.shards((2<<30)-1)
        old = self.stored(b"old par",2)
        broken = self.stored(b"long enough",2)
        broken.write_bytes(b"not what it was")
        linked = self.stored(b"linked",3)
        os.link(linked,self.home/"other")
        folder = self.store/("a"*64)
        folder.mkdir()
        self.weekly("short-chat",night=self.scheduled(),code=1)
        self.assertIn("bytes free",self.report)
        self.assertNotIn("removed",self.report)      # a file that changed cannot go, and the others alone are not enough
        self.assertEqual({current,old,broken,linked,folder},self.models())
        self.assertFalse(self.now()["sent"])

    def measure(self, *args, name="Ana’s phone", runtime="llama.cpp", task="short-chat", code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = run.main(["--into",str(self.home/"results"),"--on",name,"--runtime",runtime,*([] if "--processor" in args else ["--processor","gpu"]),
                               "--task",task,"--rest","0","--launches","1",*args])
        self.assertEqual(status,code,err.getvalue()+out.getvalue())
        return err.getvalue()+out.getvalue()

    def records(self):
        folder = max((self.home/"results").iterdir(),key=lambda d:d.stat().st_mtime_ns)
        return [json.loads(p.read_bytes()) for p in sorted(folder.glob("[0-9]*.json"))]

    def numbers(self):
        launches, _ = read.read(self.home/"results",self.book)
        view, _, _ = choose.choose(launches,self.book,dict(inside=True))
        return {n["conditions"]["reply"]:n["values"] for n in view["numbers"].values()}

    def test_native(self):
        task = "native-benchmark-1024x256"
        for runtime, tag, cpu in (("litert-lm","v0.21.0","cpu"), ("llama.cpp","b123","gpu"), ("mlx-swift","0.33.1","gpu")):
            with self.subTest(runtime=runtime):
                self.measure("--release",tag,"--processor",cpu,"--replies","3",runtime=runtime,task=task)
                record, = self.records()
                self.assertEqual((task,tag,cpu,None),(record["task"],record["release"],record["processor"],record["reply"]))
                self.assertEqual(["first","later","later"],[p["role"] for p in record["passes"]])
                self.assertEqual(None if runtime=="mlx-swift" else 2048,record["context"])
                for p in record["passes"]:
                    self.assertTrue(p["counts"])
                    self.assertEqual((1024,256,dict(end_ms=9125)),(p["prompt_tokens"],p["reply_tokens"],p["outside"]))
                    values = p["values"]
                    if runtime=="litert-lm":
                        for k in ("ttft_ms","prefill_tps","decode_tps"): self.assertEqual("estimate",values[k]["how"])
                        self.assertEqual(1031.25,values["ttft_ms"]["v"])
                        self.assertAlmostEqual(1024/1.03125,values["prefill_tps"]["v"])
                    else:
                        self.assertEqual(dict(v=1000,how="timed"),values["ttft_ms"])
                        self.assertEqual(dict(v=1024,how="timed"),values["prefill_tps"])
                    self.assertAlmostEqual(32*255/256 if runtime=="mlx-swift" else 32,values["decode_tps"]["v"])
                    self.assertEqual("512+511+1" if runtime=="mlx-swift" else None,p.get("prompt_split"))
                    if runtime=="mlx-swift":
                        self.assertNotIn("memory_mb",values)
                        self.assertNotIn("memory_steady_mb",values)
                    else:
                        self.assertEqual((456,432),(values["memory_mb"]["v"],values["memory_steady_mb"]["v"]))
        self.assertEqual(6,self.now()["calls"].count("process launch"))

    def test_native_refusals(self):
        clean = dict(broken="",metrics={},conditions={},row={},device={})
        for change in (dict(metrics=dict(promptTokenCount=1023)),dict(metrics=dict(generatedTokenCount=255)),
                       dict(broken="short"),dict(broken="processor"),dict(row=dict(run=1)),dict(row=dict(engineVersion="b124")),
                       dict(metrics=dict(contextTokensConfigured=2048)),dict(conditions=dict(contextTokensAllocated=4096)),
                       dict(device=dict(appBuild="1")),dict(device=dict(modelIdentifier="iPhone19,2"))):
            with self.subTest(change=change):
                self.phone(**dict(clean,**change))
                self.measure("--release","b123","--fact","context=2100",task="native-benchmark-1024x256",code=1)
                self.assertFalse(self.records())

    def test_prompt_split(self):
        for split in (None,"512+511","512 511 1","",1024,"1025+-1","1_024","0+1024"):
            self.phone(row=dict(promptSplit=split))
            self.measure("--release","0.33.1",runtime="mlx-swift",task="native-benchmark-1024x256",code=1)
            self.assertFalse(self.records(),split)

    def test_native_saved(self):
        for runtime, tag in (("litert-lm","v0.21.0"), ("llama.cpp","b123"), ("mlx-swift","0.33.1")):
            with self.subTest(runtime=runtime):
                self.measure("--release",tag,runtime=runtime,task="native-benchmark-1024x256")
                record, = self.records()
                self.assertTrue(self.numbers())
                path, = (self.home/"results").rglob("0001.json")
                for change in (dict(reply_tokens=255),dict(prompt_tokens=1023),dict(outside=None),dict(prompt_split="12+123")):
                    path.write_text(json.dumps(dict(record,passes=[dict(p,**change) for p in record["passes"]])))
                    self.assertFalse(self.numbers(),change)
                shutil.rmtree(self.home/"results")

    def test_swift_numbers(self):
        self.measure("--release","0.33.1",runtime="mlx-swift")
        record, = self.records()
        self.assertEqual({"first":22.5,"later":22.5},{k:v["decode_tps"]["v"] for k,v in self.numbers().items()})
        path, = (self.home/"results").rglob("0001.json")
        for change in (dict(commits={}),dict(way=dict(record["way"],program="replies")),
                       dict(kind="Mac"),dict(system="macOS 27.0"),dict(settings=dict(sampler="random")),
                       dict(machine="Mac16,9"),dict(machine="m4max")):
            path.write_text(json.dumps(dict(record,**change)))
            self.assertFalse(self.numbers(), change)

    def test_conditions(self):
        facts = "--fact","context=672","thinking=false"
        self.measure(*facts)
        record, = self.records()
        self.assertEqual((672,768,False,"gpu"),(record["asked_context"],record["context"],record["conditions"]["thinking"],record["processor"]))
        self.assertNotIn("processor not proven",str(record["notes"]))
        for change in (dict(chatTemplate="bare"),dict(thinking="template-default"),dict(thinking=None),
                       dict(thinking=True),dict(contextTokensAllocated=None),dict(contextTokensAllocated=1024)):
            self.phone(conditions=change)
            self.measure(*facts,code=1)
            self.assertFalse(self.records())
        self.phone(conditions={},broken="processor")
        self.measure(*facts,code=1)
        for value in (None,2048):
            self.phone(broken="",metrics=dict(contextTokensConfigured=value))
            self.measure(*facts,runtime="litert-lm",code=1)
        self.phone(metrics={},conditions=dict(thinking=None))
        self.measure("--release","0.33.1","--fact","thinking=false",runtime="mlx-swift",code=1)

    def test_first_text_is_not_a_token_clock(self):
        self.phone(broken="no clock")
        self.measure(runtime="litert-lm")
        for p in self.records()[0]["passes"]:
            self.assertAlmostEqual(25,p["values"]["decode_tps"]["v"])
            for key in ("prefill_tps","decode_tps","ttft_ms"):
                self.assertEqual("estimate",p["values"][key]["how"])

    def test_memory_by_pass(self):
        self.phone(broken="memory")
        self.measure("--replies","5")
        self.assertEqual([310,340,370,400,430],[p["values"]["memory_steady_mb"]["v"] for p in self.records()[0]["passes"]])
        self.assertEqual({"first":310,"later":370},{k:v["memory_steady_mb"]["v"] for k,v in self.numbers().items()})

    def test_hold(self):
        file = self.home/"hold"
        self.assertFalse(iphone.held(file))
        for pid in (os.getpid(), str(os.getppid())):       # taken for this run
            file.write_text(json.dumps(dict(pid=pid)))
            self.assertFalse(iphone.held(file))
        child = subprocess.Popen([sys.executable,"-c","import sys;sys.stdin.read()"],stdin=subprocess.PIPE)
        self.addCleanup(child.communicate)
        for text in ("", "{}", "[]", "pid 1", '{"pid":%d.5}' % os.getpid(), '{"pid":1e309}', '{"pid":true}', '{"pid":"%s"}' % ("1"*5000), "["*100000, '{"pid":null}', '{"pid":1}', '{"pid":0}', json.dumps(dict(pid=child.pid))):
            file.write_text(text)
            self.assertTrue(iphone.held(file),text)
        place = iphone.IPhone("UDID-1")
        place.holds.append(file)
        with self.assertRaisesRegex(RuntimeError,"Another benchmark"): place.check()
        file.write_text(json.dumps(dict(pid=os.getpid())))
        self.assertEqual("iPhone18,1",place.check())

    def test_launch_elsewhere(self):
        mine, other = "00001111-0000000000000001", "00001111-0000000000000002"
        place = iphone.IPhone(mine)
        detail = dict(deviceProperties=dict(osVersionNumber="27.0",osBuildUpdate="24B1"),connectionProperties=dict(transportType="wired"),
                      hardwareProperties=dict(udid=mine,productType="iPhone18,1"))
        launch = "/usr/bin/devicectl device process launch --console --device %s com.example.app"
        for jobs, busy in (("", False), (launch % other, False), (launch % mine, True), (launch % "Core-1", True),
                           ("xcrun " + launch % mine.lower(), True), ("grep " + launch % mine, False),
                           ("bash scripts/bench_matrix_iphone.sh", True), ("/x/Python.app/Contents/MacOS/Python -I -B /x/scripts/iphone_app.py --list", True),
                           ("/x/scripts/iphone_beside.py 1", True), ("vim scripts/iphone_app.py", False),
                           ("bash -eo pipefail scripts/bench_matrix_iphone.sh run m.cells", True), ("python3 scripts/test_iphone_beside.py", False),
                           ("bash -c f=scripts/bench_matrix_iphone.sh && git log -p -- $f | less", False),
                           ("/bin/zsh -c git show main:scripts/bench_matrix_iphone.sh | grep devicectl", False),
                           ("grep -n hold scripts/bench_matrix_iphone.sh scripts/iphone_app.py", False),
                           (launch % other + "\n" + launch % mine, True),
                           (launch % mine + " -- --device " + other, True), (launch % other + " -- --device " + mine, False),
                           ("/Library/Developer/PrivateFrameworks/CoreDevice.framework/Versions/A/Resources/bin/devicectl device process launch -d " + mine + " a.b", True),
                           ("/usr/bin/grep " + launch % mine, False),
                           ((launch % mine).replace(" device"," --timeout 60 device",1), True),
                           ("/bin/zsh -c /Applications/Xcode.app/Contents/Developer" + launch % mine, False),
                           (launch % other + " --log-output /tmp/run-d log", False)):
            with patch.object(place,"info",return_value=detail), patch.object(iphone,"call",return_value="passcodeRequired: false"), \
                 patch.object(iphone.sp,"check_output",return_value=jobs+"\n"):
                if busy:
                    with self.assertRaisesRegex(RuntimeError,"Another benchmark"): place.check()
                else: self.assertEqual("iPhone18,1",place.check())

    def test_same_app_name(self):
        self.phone(number="20260909.51",engine={"Other app":{}})
        self.assertIn("Another app",self.measure(code=2))
        self.assertNotIn("install app",self.now()["calls"])

    def test_missing_receipt(self):
        self.measure("--release","b123")
        receipt, = (p for p in (self.home/".cache/edge-llm-bench/iphone").iterdir() if not p.suffix)
        receipt.rename(self.home/"old")
        message = self.measure("--release","b123",code=2)
        for words in ("who installed", "by hand", "start again", "profile", "different bundle ID"):
            self.assertIn(words,message)
        self.assertNotIn("--again",message)
        self.assertEqual(1,self.now()["calls"].count("install app"))

    def test_same_number(self):
        self.measure("--release","b123")
        first = self.records()[0]
        self.phone(suffix="B")
        with patch.dict(os.environ,BENCH_CACHE=str(self.home/"another")):
            self.measure("--release","b123","--launches","2")
        self.assertNotEqual(first["program_mark"],self.records()[0]["program_mark"])
        other = self.now()["number"]
        self.assertEqual(other+"B",self.now()["installed"])
        self.assertEqual(2,self.now()["calls"].count("install app"))
        self.phone(place=99)
        self.assertIn("Another app",self.measure(code=2))
        self.assertEqual(2,self.now()["calls"].count("install app"))

    def test_start_after_an_install_is_owed_to_a_later_run(self):
        self.phone(fail="process launch",after=0,failures=3)
        self.measure("--release","b123",code=2)
        self.phone(calls=[],failures=0)
        self.measure("--release","b123")
        self.assertEqual((0,2),tuple(self.now()["calls"].count(c) for c in ("install app","process launch")))
        self.assertIn("does not count"," ".join(self.records()[0]["notes"]))
        self.phone(calls=[])
        self.measure("--release","b123")      # this installation has answered
        self.assertEqual(1,self.now()["calls"].count("process launch"))
        self.assertNotIn("does not count"," ".join(self.records()[0]["notes"]))

    def test_rest_comes_after_the_start_that_does_not_count(self):
        sleep = run.time.sleep
        rests = []
        with patch.object(run.time,"sleep",lambda s: rests.append(s) if s>=7 else sleep(s)):
            self.measure("--release","b123","b124","--launches","2","--rest","7")
        self.assertEqual([7]*4,rests)

    def test_start_after_an_install_on_a_warm_phone(self):
        sleep, rests = run.time.sleep, []
        def rest(s):
            if s<7: return sleep(s)
            rests.append(s)
            self.phone(broken="")
        self.phone(broken="hot")
        with patch.object(run.time,"sleep",rest): self.measure("--release","b123","--launches","1","--rest","7")
        self.assertEqual([7,7],rests)      # one to cool, and the full one before the launch that counts
        self.assertEqual(3,self.now()["calls"].count("process launch"))
        self.assertEqual(1,len(self.records()))

    def test_start_after_an_install_fails(self):
        self.phone(fail="process launch",after=0,failures=3)
        self.measure("--release","b123",code=2)
        folder, = (self.home/"results").iterdir()
        events = [json.loads(s)["what"] for s in (folder/"events.jsonl").read_text().splitlines()]
        self.assertEqual(1,events.count("began"))
        self.assertNotIn("ended",events)
        self.assertFalse(self.records())

    def test_private_signing(self):
        path = self.home/"plan.json"
        path.write_text(self.measure("--plan-only","--release","b123"))
        with patch.object(releases,"fetch",side_effect=ValueError("Private Team on Ana’s phone")):
            self.assertIn("Private Team on Ana’s phone",self.measure("--plan",str(path),code=1))
        profile = self.home/"profile"
        data = plistlib.loads(profile.read_bytes())
        data.update(ExpirationDate=datetime.datetime(2020,1,1),Name="Private Signing Name")
        profile.write_bytes(plistlib.dumps(data))
        root = self.home/"results"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(1,run.main(["--plan",str(path),"--on","Ana’s phone","--into",str(root)]))
        self.assertIn(data["Name"],err.getvalue())
        self.assertIn("left-out",next(root.rglob("events.jsonl")).read_text())
        for file in root.rglob("*"):
            if file.is_file():
                for private in (data["Name"],"Private Team","Ana","UDID-1","com.test.next"):
                    self.assertNotIn(private.encode(),file.read_bytes(),file)

    def test_turns(self):
        self.measure("--release","b123","b124","--launches","2")
        records = self.records()
        self.assertEqual(["b123","b124","b124","b123"], [r["release"] for r in records])
        self.assertEqual(2,len(set(r["program_mark"] for r in records)))
        self.assertEqual(3,self.now()["calls"].count("install app"))
        self.assertEqual(7,self.now()["calls"].count("process launch"))      # one more after each install
        folder = max((self.home/"results").iterdir(),key=lambda d:d.stat().st_mtime_ns)
        events = [json.loads(s) for s in (folder/"events.jsonl").read_text().splitlines()]
        self.assertEqual([1,1,0,1],[sum(e["what"]=="prepared" and e["launch"]==r["launch"] for e in events) for r in records])
        self.assertEqual([1,1,0,1],[sum("does not count" in n for n in r["notes"]) for r in records])
        for r in records:
            self.assertEqual(("iPhone","iPhone18,1","iOS 27.0 (24B1)"), (r["kind"],r["machine"],r["way"]["system"]))
            self.assertEqual(0,r["reply_wait"])      # a record without it is of an app that waited
            self.assertEqual(["nominal","fair"],[r["state"][k]["thermal"] for k in ("before","after")])
            self.assertEqual(2,len(r["passes"]))
            for p in r["passes"]:
                self.assertIn("Café",p["reply"])
                self.assertEqual([22.5,100,219,456,432,610],[p["values"][k]["v"] for k in
                                 ("decode_tps","prefill_tps","ttft_ms","memory_mb","memory_steady_mb","total_ms")])
            self.assertNotIn("UDID-1",str(r))
        self.measure("--release","b123",name="Core-1")
        self.assertEqual(records[0]["unit"],self.records()[0]["unit"])
        self.assertEqual(["model.gguf"],self.now()["sent"])
        self.assertEqual(["b123","b124"],self.now()["built"])

    def test_packages(self):
        self.measure("--release","0.33.1",runtime="mlx-swift",name="UDID-1")
        record, = self.records()
        self.assertEqual(record["commits"],self.book["packages"]["mlx-swift","0.33.1"]["commits"])
        self.assertEqual("mlx",record["runtime"])
        self.assertCountEqual(["config.json","model.safetensors","tokenizer.json"],self.now()["sent"])
        self.measure("--processor","cpu","--replies","1",runtime="litert-lm")
        record, = self.records()
        self.assertEqual("v0.21.0",record["release"])
        self.assertEqual(215,record["passes"][0]["values"]["ttft_ms"]["v"])

    def test_build(self):
        self.phone(broken="build")
        entry = engines.on(self.book["runtimes"]["litert-lm"],iphone.PLATFORM)
        with contextlib.redirect_stderr(io.StringIO()), releases.one_run():
            for n in range(4):
                releases.NOT_BUILT.clear()
                with self.assertRaisesRegex(releases.BadRelease,"three attempts" if n>=2 else "build.log"):
                    releases.fetch(entry,"v0.21.0",iphone.PLATFORM)
            self.assertEqual(3,len(self.now()["built"]))
            self.phone(broken="")
            self.assertTrue((releases.fetch(entry,"v0.21.0",iphone.PLATFORM,again=True)/".ready").exists())

    def test_wrong_commit(self):
        self.phone(broken="commits")
        self.assertIn("build.log",self.measure("--release","0.33.1",runtime="mlx-swift",code=1))
        self.assertNotIn("install app",self.now()["calls"])
        self.assertFalse(list(self.home.rglob(".ready")))

    def test_preflight(self):
        for fault, message in (("locked","Unlock"),("two","Several"),("wifi","Connect"),("cable","Connect")):
            self.phone(broken=fault)
            self.assertIn(message,self.measure(code=2))
        self.phone(broken="")
        lock = self.home/"logs/dashboard-job/.job.lock.iphone17pro"
        lock.parent.mkdir(parents=True,exist_ok=True)
        with places.locked(lock): self.assertIn("Another benchmark",self.measure(code=2))
        self.assertNotIn("install app",self.now()["calls"])

    def test_refusals(self):
        for fault, message in (("foreign","Another app"),("refused","failed"),("full","bytes free"),("hot","warm")):
            self.phone(broken=fault)
            self.assertIn(message,self.measure(code=2))
            if fault=="full": self.assertFalse(self.now()["sent"])
        for fault in ("short","stale"):
            self.phone(broken=fault)
            self.measure(code=1)
            self.assertFalse(self.records())

    def test_resume(self):
        self.phone(broken="drop")
        self.measure("--release","b123",code=2)
        folder, = (self.home/"results").iterdir()
        self.assertEqual(["model.gguf"],self.now()["sent"])
        self.assertFalse(self.records())
        self.phone(broken="")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            status = run.main(["--again",str(folder),"--on","UDID-1"])
        self.assertEqual(0,status,err.getvalue())
        self.assertEqual(["model.gguf"],self.now()["sent"])
        self.assertEqual(1,len(self.records()))

    def test_update(self):
        self.phone(broken="update")
        self.assertIn("comparison is void", self.measure("--release","b123","b124",code=2))
        folder, = (self.home/"results").iterdir()
        self.assertEqual("open",plan.state(folder)["groups"]["g1"]["state"])
        self.assertEqual(1,len(self.records()))

    def test_dry(self):
        self.assertIn("BenchmarkAppDDP.app",self.measure("--dry-run",name="My iPhone"))
        self.assertEqual([],self.now()["calls"])


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import in_parts
    sys.exit(in_parts.main())
