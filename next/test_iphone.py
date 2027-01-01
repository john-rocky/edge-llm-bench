"""No phone, network or Xcode. Adapted from scripts/test_iphone_app.py's file-backed xcrun."""
import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import engines, fetch, iphone, places, read_lists, releases, run, week
from plan import plan

sys.path.insert(0, str(iphone.ROOT))
from next import choose, read, watch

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
    if broken == "cable": no("The device is not connected.")
    version = "24B2" if broken=="update" and phone["calls"].count("process launch") >= 1 and phone.get("checked") else "24B1"
    d = dict(identifier="Core-1",hardwareProperties=dict(productType="iPhone18,1",udid="UDID-1"),
             connectionProperties=dict(transportType="localNetwork" if broken=="wifi" else "wired"),
             deviceProperties=dict(name="Ana’s phone",osVersionNumber="27.0",osBuildUpdate=version))
    if cmd == "list devices": answer(devices=[d,d] if broken=="two" else [d])
    elif cmd == "info details":
        if "process launch" in phone["calls"]: phone["checked"]=True
        answer(**d)
    elif cmd == "info lockState":
        print("passcodeRequired: " + ("true" if broken=="locked" else "false"))
    elif cmd == "info processes":
        print("  321 /Application/BenchmarkApp.app/BenchmarkApp" if broken=="busy" else "  123 /sbin/launchd")
    elif cmd == "info apps":
        assert arg("--bundle-id") == "com.test.next"
        path = "someone.app" if broken=="foreign" else "BenchmarkAppDDP.app"
        url = "file:///Application/"+str(phone.get("place",0))+"/"+path+"/"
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
            shutil.copyfile(root/src,dst)
        save()
    elif cmd == "process launch":
        assert args[args.index("--")-1] == "com.test.next" and "--console" in args and "--terminate-existing" not in args
        key = arg("--next")
        req = json.loads((root/"tmp"/(key+".request")).read_bytes())
        assert req["model"]["id"] == arg("--model") and req["prompt"].startswith("Explain")
        save()
        sys.stdout.buffer.write(b"llama metadata \xc4\x8a\xc4\r\n")
        hashes = set(req["files"].values())
        for h in hashes:
            part = root/"tmp"/("next-"+h)
            if part.exists() and hashlib.sha256(part.read_bytes()).hexdigest()==h: part.rename(root/h)
        missing = [h for h in hashes if not (root/h).exists()]
        print("NEXT_READY",key,1 if broken=="full" else 10**10,json.dumps(missing),flush=True)
        while not (root/"tmp"/(key+".go")).exists(): time.sleep(.01)
        for h in missing:
            p = root/"tmp"/("next-"+h)
            assert hashlib.sha256(p.read_bytes()).hexdigest()==h
            p.rename(root/h)
        if broken=="hot":
            print("NEXT_ERROR The phone is warm. Let it cool.")
            sys.exit(0)
        arm = arg("--runtime")
        def row(i):
            context = int(arg("--context")) if "--context" in args else 2048
            conditions = dict(chatTemplate="jinja",thinking="template-default",contextTokensAllocated=(context+255)//256*256) if arm=="llama.cpp" else {}
            if "--thinking" in args: conditions["thinking"] = arg("--thinking")=="true"
            return dict(task=key if broken!="stale" else "old", runtime=arm+("-cpu" if arg("--backend")=="cpu" else ""),
                        conditions=conditions,
                        engineVersion=phone["engine"][arm]["version"],model=req["model"],parameters=dict(maxTokens=int(arg("--tokens"))),
                        device=dict(modelIdentifier="iPhone18,1",appBuild=phone["number"],systemVersion="27.0"),
                        outputSample="On-device AI runs locally.\n<<< reply 3 >>> Café",
                        metrics=dict(coldRun=i==0,stopReason="length",initialThermalState="nominal",finalThermalState="fair",
                                     promptTokenCount=20,generatedTokenCount=10,promptTokensPerSecond=100,decodeTokensPerSecond=25,
                                     firstTokenLatencyMS=219,firstTokenDecodedMS=215,memoryPeakDuringDecodeMB=456,memoryMedianMB=432,
                                     contextTokensConfigured=context,totalGenerationTimeSeconds=.61))
        rows = [row(i) for i in range(int(arg("--replies")) if "--replies" in args else 1)]
        if broken=="no clock":
            for r in rows:
                del r["metrics"]["firstTokenDecodedMS"]
                r["metrics"].update(firstTokenLatencyMS=450,stopReason="stop")
        if broken=="memory":
            for i,r in enumerate(rows): r["metrics"]["memoryMedianMB"] = 310+30*i
        if broken=="processor": rows[-1]["runtime"] += "-cpu"
        for field in ("conditions","metrics"):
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
        self.file = root / "phone.json"
        self.phone(calls=[], built=[], sent=[])
        for name in ("adb", "git", "bash", "security", "codesign", "xcodebuild", "xcodegen", "xcrun"):
            (root / name).write_text(PHONE)
            (root / name).chmod(0o755)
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

    def test_week(self):
        root = self.home/"results"
        (root/"orders").mkdir(parents=True)
        def call(file, *args, **kw):
            if file.name == "make.py":
                launches, _ = read.read(root,self.book)
                view, _, _ = choose.choose(launches,self.book,dict(inside=True))
                self.pairs = watch.watch(view,self.book)["pairs"]
                return
            opts = ["--launches","1","--replies","4","--rest","0"] if "--plan-only" in args else []
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                status = run.main([*map(str,args),*opts])
            if status: raise ValueError(err.getvalue())
            return out.getvalue(), status
        self.tags = []
        for tag in ("b123","b124"):
            self.tags.append(tag)
            a = SimpleNamespace(on="Core-1",results=root,page=self.home/"page",dry_run=False,end=None,
                                model=["qwen3-0.6b"],processor=["gpu"],runtime=["llama.cpp"],task=["short-chat"],fact=[])
            ans = dict(moved=False,errors=[],orders=dict(open=0,done=0,given_up=0),waiting=[],given_up=[],measured=[])
            with contextlib.ExitStack() as stack, patch.object(week,"call",call), releases.one_run(), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                week.tick(a,ans,[],[],[],stack)
            self.assertEqual(1,ans["orders"]["done"],ans)
            self.assertEqual([],ans["errors"])
        self.assertEqual(3,self.now()["calls"].count("process launch"))
        self.assertTrue(self.pairs)

    def measure(self, *args, name="Ana’s phone", runtime="llama.cpp", code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = run.main(["--into",str(self.home/"results"),"--on",name,"--runtime",runtime,*([] if "--processor" in args else ["--processor","gpu"]),
                               "--task","short-chat","--rest","0","--launches","1",*args])
        self.assertEqual(status,code,err.getvalue()+out.getvalue())
        return err.getvalue()+out.getvalue()

    def records(self):
        folder = max((self.home/"results").iterdir(),key=lambda d:d.stat().st_mtime_ns)
        return [json.loads(p.read_bytes()) for p in sorted(folder.glob("[0-9]*.json"))]

    def numbers(self):
        launches, _ = read.read(self.home/"results",self.book)
        view, _, _ = choose.choose(launches,self.book,dict(inside=True))
        return {n["conditions"]["reply"]:n["values"] for n in view["numbers"].values()}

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

    def test_same_app_name(self):
        self.phone(number="20260909.51",engine={"Other app":{}})
        self.assertIn("Another app",self.measure(code=2))
        self.assertNotIn("install app",self.now()["calls"])

    def test_missing_receipt(self):
        self.measure("--release","b123")
        receipt, = (self.home/".cache/edge-llm-bench/iphone").iterdir()
        receipt.rename(self.home/"old")
        message = self.measure("--release","b123",code=2)
        for words in ("who installed", "by hand", "start again", "profile", "different bundle ID"):
            self.assertIn(words,message)
        self.assertNotIn("--again",message)
        self.assertEqual(1,self.now()["calls"].count("install app"))

    def test_same_number(self):
        self.measure("--release","b123")
        first = self.records()[0]
        number = self.now()["number"]
        self.phone(suffix="B")
        with patch.dict(os.environ,BENCH_CACHE=str(self.home/"another")):
            self.measure("--release","b123","--launches","2")
        self.assertNotEqual(first["program_mark"],self.records()[0]["program_mark"])
        self.assertEqual(number+"B", self.now()["installed"])
        self.assertEqual(2,self.now()["calls"].count("install app"))
        self.phone(place=99)
        self.assertIn("Another app",self.measure(code=2))
        self.assertEqual(2,self.now()["calls"].count("install app"))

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
        self.assertEqual(4,self.now()["calls"].count("process launch"))
        for r in records:
            self.assertEqual(("iPhone","iPhone18,1","iOS 27.0 (24B1)"), (r["kind"],r["machine"],r["way"]["system"]))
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
        for fault, message in (("locked","Unlock"),("two","Several"),("wifi","Connect"),("cable","Connect"),("busy","Another benchmark")):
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
    unittest.main()
