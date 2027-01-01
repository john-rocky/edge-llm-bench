"""Every scheduled cell that the night takes over keeps its file."""
import itertools, json, re, sys, unittest
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
import engines, nights, read_lists, week

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "scripts"))
import dashboard_plan, measured_files, prefetch_models, validate_cells, version_pins
from cloud_week import this_mac


CHAT, LONG, NATIVE = "short-chat", "long-context-1024-gen256", "native-benchmark-1024x256"


def exceptions():
    """Only these cells can stay on the old clocks."""
    out = {}
    def add(devices, processors, tasks, files):
        out.update(dict.fromkeys(itertools.product(devices,processors,tasks,files),reason))

    reason = "The iPhone file limit is 3,376,000,000 bytes."
    add(["iphone18pro"], ["gpu"], [CHAT,LONG], ["gemma-4-e4b-it/gguf/Q4_K_XL", "gemma-4-e4b-it/litertlm/gemma-4-E4B-it"])
    add(["iphone18pro"], ["gpu"], [CHAT,LONG], ["gemma-4-e2b-it/mlx/gemma-4-e2b-it-4bit",
                                               "gemma-4-e2b-it/mlx/gemma-4-e2b-it-qat-OptiQ-4bit",
                                               "gemma-4-e4b-it/mlx/gemma-4-e4b-it-4bit"])
    reason = "This ExecuTorch export has no listed size."
    add(["s26"], ["cpu"], [CHAT,LONG], ["gemma-4-e2b-it/pte/gemma-4-E2B-it-ET1.5.1-xnnpack-8da4w-emb8-ctx2048"])
    reason = "The Android bench still supplies these files pending its device-specific selections."
    pixels, galaxy = ["pixel8a","pixel11pro"], ["s26"]
    all_tasks = [CHAT,LONG,NATIVE]
    small, middle, large, gemma, newer = [m+"/gguf/Q4_K_M" for m in ("qwen3-0.6b","qwen3-1.7b","qwen3-4b","gemma-4-e2b-it","qwen3.5-0.8b")]
    add(pixels, ["cpu"], all_tasks, [small,middle,newer])
    add(["pixel8a"], ["cpu"], [NATIVE], [gemma])
    add(["pixel11pro"], ["cpu"], all_tasks, [large])
    add(galaxy, ["cpu"], [CHAT], [small])
    add(galaxy, ["cpu"], all_tasks, [gemma,newer,"lfm3-1.7b/gguf/Q4_0-bartowski"])
    add(galaxy, ["gpu","npu"], [CHAT,NATIVE], [small,middle,large,gemma])
    add(pixels, ["gpu"], all_tasks, ["lfm3-1.7b/litertlm/LFM3-1.7B_mixed_int4_gpu_ekv2048"])
    add(galaxy, ["gpu"], [LONG], ["lfm3-omni-2b/litertlm/LFM3-Omni-2B_int8_gpu"])
    add(["s26","pixel11pro"], ["gpu"], [LONG], ["minicpm-v-4.7-1b/litertlm/MiniCPM-V-4.7-1B-VL_int8_gpu_composite_v0200",
                                              "minitranslator-2b/litertlm/MiniTranslator-2B_int8_v0200"])
    add(pixels+galaxy, ["gpu"], [LONG], ["hy-mt3-1.8b/litertlm/Hy-MT3-1.8B_int8_gpu_composite_v0200",
                                       "lfm3-vl-2b/litertlm/LFM3-VL-2B_int4_gpu_composite_v0210",
                                       "minicpm-ocr-1.0/litertlm/MiniCPM-OCR-1.0-VL_int8_gpu_composite_v0200",
                                       "xiaomi-ocr-0/litertlm/Xiaomi-OCR-0_int8_gpu_composite_litert-lm-0.20.1"])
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
                if rule["days"] in (7,28):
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
        weekly, row = check("Q4_K_M",7)
        other, extra = check("Q4_K_XL",28)
        self.assertNotEqual(weekly,other)
        self.assertFalse(extra.trials)
        trial = row.plan("llama.cpp")
        self.assertEqual([model+"Q4_K_M"]*2, [r["asked"]["file"] for r in trial["rows"]])
        row.trials.clear()
        today = date.today()
        def due(latest):
            jobs,_,_ = nights.due({weekly:row,other:extra},[],None,{},latest,today,[other,None],[],[])
            return [k for _,k,_,_ in jobs]
        self.assertEqual([weekly,other],due({}))
        self.assertEqual([weekly],due({other:today}))
        self.assertEqual([other],due({weekly:today,other:today-timedelta(days=28)}))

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
        tags = {name:{"0.33.0":None, "0.33.1":None} for name in ("mlx","mlx-swift")}
        for machine in ("Mac16,9","Mac17,14","another Mac"):
            facts, host = dict(machine=machine), "mac-arm64"
            _,rules = nights.here(self.book,facts,host)
            rows = nights.table(self.book,facts,host,rules,tags,[])
            by_task = defaultdict(lambda: defaultdict(set))
            seen = set()
            for row in rows.values():
                for (name,_,file),(_,r) in row.cells.items():
                    q = r["asked"]
                    key = q["model"],q["conditions"]["bits"],q["task"]
                    self.assertNotIn((key,name,file),seen)
                    seen.add((key,name,file))
                    by_task[key][row.days].add(name)
                    if row.days == 28: self.assertTrue(row.shared)
            trial = by_task.pop(("qwen3-0.6b","4",CHAT))
            self.assertEqual(trial[7],set(tags))       # a second file of one of them may have its own turn
            self.assertEqual([set(tags)],[set(row.trials) for row in rows.values() if row.trials])
            if machine == "another Mac":
                self.assertEqual(by_task["qwen3-1.7b","4",LONG],{7:set(tags)})
                self.assertEqual(by_task["gemma-4-e2b-it","4",NATIVE],{7:{"mlx-swift"}})
                continue
            for key,turns in by_task.items():
                with self.subTest(machine=machine,task=key):
                    self.assertEqual(len(turns[7]),1)
                    # The other package has its turn where the page has a number of it, and a second file of the weekly one too.
                    self.assertLessEqual(turns[28],set(tags))
            self.assertEqual(by_task["gemma-4-e2b-it","4",NATIVE][7],{"mlx-swift"})
            self.assertEqual(by_task["qwen3-1.7b","4",LONG],{7:{"mlx"},28:{"mlx-swift"}})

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
