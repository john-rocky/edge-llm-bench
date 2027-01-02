"""Every scheduled cell that the night takes over keeps its file."""
import itertools, json, re, sys, unittest
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
import engines, nights, read_lists, week

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "scripts"))
import dashboard_plan, measured_files, prefetch_models, published_devices, validate_cells, version_pins
from cloud_week import this_mac


CHAT, LONG, NATIVE = "short-chat", "long-context-1024-gen256", "native-benchmark-1024x256"


def exceptions():
    """Only these cells can stay on the old clocks."""
    out = {}
    def add(devices, processors, tasks, files):
        out.update(dict.fromkeys(itertools.product(devices,processors,tasks,files),reason))

    reason = "The iPhone file limit is 3,600,000,000 bytes."
    add(["iphone18pro"], ["gpu"], [CHAT,LONG], ["gemma-4-e4b-it/gguf/Q4_K_XL"])
    add(["iphone18pro"], ["gpu"], [CHAT,LONG], ["gemma-4-e2b-it/mlx/gemma-4-e2b-it-qat-OptiQ-4bit",
                                               "gemma-4-e4b-it/mlx/gemma-4-e4b-it-4bit"])
    return out


def cells(schedule, device, system, catalog, files):
    d = schedule["devices"][device]
    if d.get("own_rounds"):
        anchor, items, _ = this_mac.read_list(this_mac.mac_list.CELLS)
        for item in items:
            for line in item.rows:
                _, runtime, model, task, opts = validate_cells.parse_line(line)
                if "exclude" not in opts:
                    yield runtime, task, opts, files["sha256:" + item.planned[runtime,model]]
        if anchor:
            _, runtime, _, task, opts = validate_cells.parse_line(anchor)
            yield runtime, task, opts, files["sha256:" + next(i.anchor["sha256"] for i in items if i.anchor)]
        return
    paths = [e["cells"] for e in dashboard_plan.plan_entries(d)]
    if d.get("parts"): paths.extend(e["cells"] for e in d.get("monthly",[]))
    if not paths: return
    if system in ("mac","ios","android"): paths.append(schedule["anchors"])
    if "beside" in d: paths.append(d["beside"]["cells"])
    for path in paths:
        for line in (ROOT / path).read_text(encoding="utf-8").splitlines():
            line = line.partition("#")[0].strip()
            if not line or line.split()[0] != system: continue
            _, runtime, model, task, opts = validate_cells.parse_line(line)
            if "exclude" in opts or opts.get("manual") == "1": continue
            if "exclude-on" in opts and device in validate_cells.parse_exclude_on(opts["exclude-on"]): continue
            entry = catalog.get((runtime,model), {}) if system in ("mac","ios") else {}
            repo = entry.get("hfRepoId", model)
            name = opts.get("file") or entry.get("primaryFile", "")
            rev = opts.get("revision")
            pin = measured_files.content_at(repo,name or None,rev) if rev else measured_files.recorded(repo,name or "config.json")
            rev = rev or (pin or {}).get("revision")
            marks = [f"sha256:{(pin or {}).get('sha256')}", f"rev:{repo}@{rev}/{name}", f"name:{repo}/{name}", "name:"+model]
            file = next((files[m.rstrip("/")] for m in marks if m.rstrip("/") in files), None)
            if not file: raise ValueError(f"{path}: no file for {line}")
            yield runtime, task, opts, file


def processor(system, opts):
    backend = opts.get("adapter") or opts.get("backend", "gpu" if system in ("mac","ios") else "cpu")
    return {"xnnpack":"cpu","mlx":"gpu","webgpu":"gpu","cuda":"gpu","ane":"npu"}.get(backend,backend)


def runtime(book, name):
    return {"mlx":"mlx-lm", "mlx-swift":"mlx-swift"}.get(name, engines.runtime_of(book,name))


class NightFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = read_lists.read(ROOT / "next/lists")
        cls.schedule = week.read(ROOT / "ops/dashboard-v1/schedule.json")

    def test_scheduled_files(self):
        book, files, left = self.book, {}, exceptions()
        self.assertFalse(book.faults)
        for f in book["files"].values():
            for mark in [f.get("mark"), "name:"+f["from"].removeprefix("hf:"), *f.get("also",[])]:
                if mark: files.setdefault(mark.rstrip("/"),f)
        catalog = prefetch_models.catalogs(ROOT / "models/extra-catalog.json")
        pins, lock = version_pins.on_disk(ROOT)
        for device,d in self.schedule["devices"].items():
            system = d["platform"].replace("iphone","ios")
            host = system + ("-x64" if system in ("linux","windows") else "-arm64")
            machine = d["identifier"]
            if machine == "Mac16,9": continue     # No longer measured at night. The M5 Max took its rows.
            old, releases = defaultdict(set), defaultdict(set)
            for rt,task,opts,f in cells(self.schedule,device,system,catalog,files):
                route = rt,processor(system,opts),task,f["model"],f.get("facts",{}).get("bits")
                old[route].add(f["id"])
                tag = version_pins.registry_pin(system,rt,pins,lock)[0]
                if rt == "mlx-swift": tag = lock["arms"]["mlx-swift-lm"][system]["mlx_swift"]
                if system == "android": tag = pins["android_pins"][rt]
                releases[rt].add(opts.get("beside") or opts.get("engine-build","").split("-")[0] or tag)
            if not old: continue
            local = book["machines"][machine]
            if published_devices.pattern().search(machine): continue     # These lists name no first file for this machine.
            chip = re.search(r"\bSM\d+\b",local.get("about",""))
            facts = dict(machine=machine,chip=local.get("chip") or (chip and chip[0]))
            _,rules = nights.here(book,facts,host)
            tags, programs = {}, defaultdict(set)
            for name,entry in book["runtimes"].items():
                rt = runtime(book,name)
                if host not in entry.get("programs",{}) or entry.get("runner") or not releases[rt]: continue
                tag = max(releases[rt],key=lambda t:week.place(book,name,t))
                tags[name] = {tag:None}
                for p,build in engines.ways(entry,host):
                    if not engines.held(engines.on(entry,host,build),host,p): programs[rt,p].add(name)
            plan = defaultdict(set)
            for rule,_,r in nights.plans(book,facts,host,rules,tags,[]):
                q = r["asked"]
                if rule["days"] in (7,14,28):
                    plan[runtime(book,q["runtime"]),q["processor"],q["task"],q["model"],q["conditions"]["bits"]].add(q["file"])
            self.assertTrue(old.keys() & plan.keys(), device)
            for route,expected in old.items():
                rt,p,task,model,bits = route
                if not any(engines.matches(rule["when"],dict(processor=p,task=task,model=model,bits=bits,runtime=name))
                           for name in programs[rt,p] for rule in rules): continue
                with self.subTest(machine=machine,cell=route):
                    for file in expected - plan[route]:
                        self.assertTrue(left.pop((device,p,task,file),None), f"{file} missing from {plan[route]}")
        self.assertFalse(left, "Remove obsolete exceptions")

    def test_file_has_its_own_turn(self):
        machine = self.schedule["devices"]["linux-cpu"]["identifier"]
        facts, host = dict(machine=machine,cores=8), "linux-x64"
        _,rules = nights.here(self.book,facts,host)
        tags = {"llama.cpp":{"b14000":None,"b14001":None}}
        rows = nights.table(self.book,facts,host,rules,tags,[])
        # Both Qwen files share the weekly comparison. Gemma still has a separate turn.
        pair = {"qwen3-0.6b/gguf/"+f for f in ("Q4_K_M","Q4_0")}
        for task in (CHAT,NATIVE):
            key = read_lists.row_id(machine,"cpu","qwen3-0.6b",task,dict(bits="4"))
            self.assertEqual(7,rows[key].days)
            self.assertEqual(pair,{f for _,_,f in rows[key].cells})
        model = "gemma-4-e4b-it/gguf/"
        def check(file, days):
            [(key,row)] = [(k,row) for k,row in rows.items() for (_,_,f),(_,r) in row.cells.items()
                           if f == model+file and r["asked"]["task"] == CHAT]
            self.assertEqual(days,row.days)
            self.assertEqual({f for _,_,f in row.cells},{model+file})
            q = row.plan()["rows"][0]["asked"]
            self.assertEqual(key,nights.key(self.book,machine,q,rules))
            return key,row
        weekly, row = check("Q4_K_XL",7)
        other, extra = check("Q4_K_M",28)
        self.assertNotEqual(weekly,other)
        self.assertFalse(extra.trials)
        trial = row.plan("llama.cpp")
        self.assertEqual([model+"Q4_K_XL"]*2, [r["asked"]["file"] for r in trial["rows"]])
        row.trials.clear()
        today = date.today()
        def due(latest):
            jobs,_,_ = nights.due({weekly:row,other:extra},[],None,{},latest,today,[other,None],[],[])
            return [k for _,k,_,_ in jobs]
        self.assertEqual([weekly,other],due({}))
        self.assertEqual([weekly],due({other:today}))
        self.assertEqual([other],due({weekly:today,other:today-timedelta(days=28)}))
        # A release reaches the file that goes first before the other one: the page shows the newest release.
        def order(key, row, tag):
            [(doc,r)] = row.cells.values()
            return dict(cause=dict(row=key),wanted=dict(doc,rows=[dict(r,asked=dict(r["asked"],release=tag))]))
        def waits(latest, *orders, state="done", view=None):
            return nights.early(self.book,{weekly:row,other:extra},orders,lambda o:state,view,latest,today)
        tag = next(iter(extra.tags["llama.cpp"]))
        for latest,orders,state,expected in (({},[],"done",set()),({weekly:today},[],"done",{other}),({weekly:today},[order(weekly,row,"b1")],"done",{other}),
                ({weekly:today},[order(weekly,row,tag)],"done",set()),({weekly:today},[order(weekly,row,tag)],"given_up",set()),({weekly:today},[order(weekly,row,tag)],"open",{other}),
                ({weekly:today},[order(other,extra,tag)],"done",{other}),
                ({weekly:today-timedelta(days=55)},[],"done",{other}),({weekly:today-timedelta(days=56)},[],"done",set())):
            self.assertEqual(expected,waits(latest,*orders,state=state),(latest,orders and orders[0]["cause"],state))
        numbers = {"1":dict(runtime="llama.cpp",program="llama.cpp",release=tag,file=dict(mark=self.book["files"][model+"Q4_K_XL"]["mark"])),
                   "2":dict(runtime="llama.cpp",program="llama.cpp",release=tag,file=dict(mark=self.book["files"][model+"Q4_K_M"]["mark"]))}
        for shown,expected in ((1,set()),(2,{other})):
            self.assertEqual(expected,waits({weekly:today},view=dict(rows=[dict(id=weekly,cells={"llama.cpp":dict(all=[shown])})],numbers=numbers)))
        last = {weekly:today,other:today-timedelta(days=30)}
        jobs,_,late = nights.due({weekly:row,other:extra},[],None,{},last,today,[],[],[],behind={other})
        self.assertEqual(([],1),(jobs,late))

    def test_same_file_on_two_clocks(self):
        machine, host = "Mac16,9", "mac-arm64"
        file = "qwen3.5-0.8b/mlx/Qwen3.5-0.8B-4bit"
        tags = {name:{"0.33.0":None, "0.33.1":None} for name in ("mlx","mlx-swift")}
        when = dict(model="qwen3.5-0.8b", processor="gpu", task=LONG, bits="4")
        for slow, weekly in (("mlx","mlx-swift"), ("mlx-swift","mlx")):
            rules = [self.book["nights"]["mac-trial"], dict(id="both", when=when, days=7),
                     dict(id="other", when=dict(when, runtime=slow, file=file), days=28)]
            rows = nights.table(self.book,dict(machine=machine),host,rules,tags,[])
            turns = {}
            for key,row in rows.items():
                for (name,_,f),(_,r) in row.cells.items():
                    if f != file: continue
                    self.assertNotIn(name,turns)
                    self.assertEqual(key,nights.key(self.book,machine,r["asked"],rules))
                    turns[name] = row.days,key
            self.assertEqual({weekly:7, slow:28},{name:d for name,(d,_) in turns.items()})
            self.assertEqual(rows[turns[slow][1]].shared,turns[weekly][1])

    def test_mac_mlx_nights(self):
        """Both MLX packages stand beside the others. A second file of one of them has a turn of its own every 28 days."""
        tags = {name:{"0.33.0":None, "0.33.1":None} for name in ("mlx","mlx-swift")}
        for machine in ("Mac17,14","another Mac"):
            facts, host = dict(machine=machine), "mac-arm64"
            _,rules = nights.here(self.book,facts,host)
            rows = nights.table(self.book,facts,host,rules,tags,[])
            by_task = defaultdict(lambda: defaultdict(set))
            seen, late = set(), []
            for row in rows.values():
                for (name,_,file),(_,r) in row.cells.items():
                    q = r["asked"]
                    key = q["model"],q["conditions"]["bits"],q["task"]
                    self.assertNotIn((key,name,file),seen)
                    seen.add((key,name,file))
                    by_task[key][row.days].add(name)
                    if row.days == 28: late.append((key,row))
            for key,row in late:
                if by_task[key].keys() - {28}: self.assertTrue(row.shared)
            self.assertEqual([set(tags)]*2,[set(row.trials) for row in rows.values() if row.trials])      # a short and a long question
            for model,task,names in (("qwen3-0.6b",CHAT,set(tags)),("qwen3-1.7b",LONG,set(tags)),("gemma-4-e2b-it",NATIVE,set(tags))):
                with self.subTest(machine=machine,model=model): self.assertEqual(names,by_task[model,"4",task][7])

    def test_every_processor_has_its_trial(self):
        """A machine has one standard for all processors that it measures a program on. One that no trial compares would keep every new release from becoming it."""
        systems = {"Mac":"mac-arm64","Android":"android-arm64","Windows":"windows-x64","Linux":"linux-x64","iPhone":"ios-arm64"}
        def missing(book, *names):
            out = []
            for name in names or [k for k in book["machines"] if "DDP" not in k]:
                host, facts = systems[book["machines"][name]["kind"]], dict(machine=name,cores=8,memory_mb=65536)
                # Programs without a trial anywhere here keep their release: the night says so.
                tags = {k:{"1.0.0":None} for k,e in book["runtimes"].items() if host in e.get("programs",{}) and not e.get("runner") and not e.get("optional")
                        and "onnx" not in e["kinds"]}
                asked, compared = defaultdict(set), set()
                for rule,_,r in nights.plans(book,facts,host,nights.here(book,facts,host)[1],tags,[]):
                    place = r["asked"]["runtime"],r["asked"]["processor"]
                    asked[place].add(rule["id"])
                    if rule.get("trial"): compared.add(place)
                out += [(name,*place,sorted(rules)) for place,rules in sorted(asked.items()) if place not in compared]
            return out
        self.assertEqual([],missing(self.book))
        slip = dict(id="slip",machine="kind:Android",when=dict(model="qwen3-0.6b",processor=["cpu","gpu"],task=CHAT,bits="4"),days=28)
        with patch.dict(self.book["nights"],slip=slip):
            other = next(k for k,m in self.book["machines"].items() if m["kind"]=="Android" and k!="SM-S942Q" and "DDP" not in k)
            self.assertEqual([(other,"llama.cpp","gpu",["slip"])],missing(self.book,other,"SM-S942Q"))

    def test_unknown_file(self):
        folder = ROOT / "next/lists"
        path = folder / "nights.jsonl"
        rule = dict(self.book["nights"]["linux-counts"])
        rule.update(when=dict(rule["when"],file="no-such-file"),days=28)
        book = read_lists.read(folder,_changes={path:json.dumps(rule).encode()})
        self.assertNotIn(rule["id"],book["nights"])
        self.assertIn("unknown file 'no-such-file'",book.faults[0])


if __name__ == "__main__":
    unittest.main()
