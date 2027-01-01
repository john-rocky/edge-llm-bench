#!/usr/bin/env python3
"""Selftest of the rows a dashboard sitting keeps back (scripts/held_rows.py) and of the two scripts that ask it:
the checker's per-release prompt speed and prompt count (scripts/session_check.py), and the post step
(scripts/dashboard_post.py), end to end in temporary git checkouts with a local bare remote and the repo's own summary
builder. Synthetic records; no device, no network, no page.

  python3 scripts/held_rows_selftest.py [part]     part: plan, checker, mac-speed, post, whole, looks, beside, again, owed, edges, waits, moves (default: all)
"""
import argparse
import collections
import copy
import csv
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import held_rows as held  # noqa: E402
from record_truth import RULES  # noqa: E402
from session_check import REPLY_RULES  # noqa: E402
from dashboard_post_selftest import STUB_JOB, STUB_RED, commit_paths, new_repo, remote_main, sh, write  # noqa: E402

POST = os.path.join(ROOT, "scripts", "dashboard_post.py")
CHECKER = os.path.join(ROOT, "scripts", "session_check.py")
PIN, NEW = "v1.0.0", "v1.1.0"
CELLS = "matrices/t.cells"
ON_TASK = ("On-device AI means the model runs on your phone itself instead of a cloud server, so it works offline, "
           "answers quickly and keeps your private data local on the device.")
A, B, C, D = (("litert-lm-cpu", f"fake/m{x}", "short-chat") for x in "abcd")
G1, G2, G3 = (("litert-lm-gpu", f"fake/m{x}", "short-chat") for x in "abc")
ALL = (A, B, C, D, G1, G2, G3)
_fails = []


def ok(cond, msg):
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


# ---------------------------------------------------------------- synthetic sittings of a phone

def cells_text(rows=ALL, beside=()):
    out = ["android llama.cpp fake/anchor/Q4 short-chat anchor=1"]
    for arm, model, task in rows:
        out.append(f"android litert-lm {model} {task} backend={arm.rsplit('-', 1)[1]}")
        if (arm, model, task) in beside:
            out.append(f"android litert-lm {model} {task} backend={arm.rsplit('-', 1)[1]} beside={NEW} engine-build={NEW}")
    return "\n".join(out) + "\n"


def put_record(d, row, i, when, engine, prefill, tag="", text="PASS", prompt=190, sha=None, code=0, dead=False, capped=False, cut=False):
    arm, model, task = row
    stem = f"{arm}_{model.replace('/', '_')}_{task}" + (f"__beside{tag}" if tag else "")
    base = f"{stem}_{when:%Y-%m-%dT%H-%M-%S}_run{i}"
    rec = {"schemaVersion": 1, "id": str(uuid.uuid4()), "runtime": arm, "engineVersion": engine, "model": {
               "id": model, "file": model.split("/")[1] + ".litertlm", "sha256": sha or (model.encode().hex() * 8)[:64]},
           "task": task, "timestamp": (when + datetime.timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "device": {"modelIdentifier": "SM-S942Q", "systemName": "Android"}, "parameters": {"maxTokens": 128},
           "metrics": {"decodeTokensPerSecond": 20.0, "promptTokensPerSecond": prefill, "promptTokenCount": prompt,
                       "generatedTokenCount": 128 if cut else 40, "coldRun": True},
           "conditions": {"textCheck": {"status": text, "flags": [] if text == "PASS" else ["repetition"]}, "exitCode": code},
           "provenance": {"modelShaSource": "device", "rawLog": base + ".log"}}
    if dead:        # it left no speed and no reply
        rec["metrics"] = {"coldRun": True, "initialThermalState": "nominal", "memoryPeakResidentMB": 2100.0}
        del rec["conditions"]["textCheck"]
    if capped:
        rec["conditions"].update(cpuMaxFreqMHz={"policy0": {"min": 1650, "hw": 3000}}, protocolFlags=[*(rec["conditions"].get("protocolFlags") or []), "cpu-capped"])
    elif arm == "litert-lm-cpu":        # a free clock at the start and all through
        rec["conditions"]["cpuMaxFreqMHz"] = {"policy0": {"min": 3000, "start": 3000, "hw": 3000}}
    if arm == "litert-lm-gpu":
        rec["conditions"].update(gpuAccelerator="prebuilt-dynamic", gpuAcceleratorLine="Dynamically loaded")
    write(os.path.join(d, "app-path-android", base + ".json"), json.dumps(rec, indent=1))
    write(os.path.join(d, "app-path-android", base + ".log"), "engine\n" + (ON_TASK if code == 0 else ON_TASK[:70]) + "\n")


def session(top, name, day, phase, **over):
    s = {"schema": "dashboard-job-session.v1", "job": "dashboard-v1", "phase": phase, "campaign": f"results/raw/{name}",
         "device_key": "s26", "device_display": "Galaxy S26", "device_identifier": "SM-S942Q", "platform": "android",
         "attempt": 1, "started": f"{day} 02:00:00", "ended": f"{day} 03:00:00", "admitted": True,
         "verdict": "ADMITTED" if phase == "anchor" else "COMPLETED", "reason": "anchor nominal, first session on this device",
         "runner_exit": 0, "anchor": {"regime": "cold", "anchors": [
             {"cell": "llama.cpp fake/anchor/Q4 short-chat", "primary": True, "median": 20.0, "n": 3, "thermal": ["nominal"],
              "reference": None}]}}
    if phase == "payload":
        s.update(anchor_phase=f"results/raw/{name.replace('-android', '-anchor-android')}", cells=CELLS)
    s.update(over)
    write(os.path.join(top, "results", "raw", name, "SESSION.json"), json.dumps(s, indent=1))


def sitting(top, day, speeds=None, tag="", rows=ALL, text=(), prompt=None, missing=(), anchor_fails=None, anchor_n=1, exits=None,
            failures=(), left=(), short=(), notes=(), dead=(), capped=(), cut=(), **over):
    """A sitting of `day` -> its dirs (anchor phase first). `speeds`: {row or (row, NEW): prompt speed} (100 otherwise; a
    release's row only when named), `text`: rows whose replies fail, `prompt`: {row: token count}, `missing`: rows
    without records, `anchor_fails`: a FAILURES.txt line of the anchor phase, which has `anchor_n` launches of the anchor row
    when the line is that row's, `exits`: {row: exit code}, `failures` and
    `left`: the payload's lines of FAILURES.txt and SKIPPED.txt, `short`: rows with a launch too few, `notes`: other files
    the runner left, `dead`: rows whose launches left no speed and no reply, `capped`: rows run under a lowered CPU clock,
    `cut`: rows whose replies are far shorter than their count of tokens."""
    speeds, prompt, exits = speeds or {}, prompt or {}, exits or {}
    name = f"{day}-dashboard-v1-s26{'-' + tag if tag else ''}-android"
    anchor = name.replace("-android", "-anchor-android")
    raw = os.path.join(top, "results", "raw")
    when = datetime.datetime.strptime(day + " 02:10", "%Y-%m-%d %H:%M")
    beside = [r for r in rows if (r, NEW) in speeds]
    session(top, anchor, day, "anchor")
    lost = 3 - anchor_n if anchor_fails and "fake/anchor" in anchor_fails else 0
    if lost:
        p = os.path.join(raw, anchor, "SESSION.json")
        with open(p) as fh:
            doc = json.load(fh)
        doc["anchor"]["anchors"][0]["n"] = anchor_n
        write(p, json.dumps(doc, indent=1))
    for d in (anchor, name):
        for i in (1, 2, 3)[:3 - lost if d == anchor else 3]:
            put_record(os.path.join(raw, d), ("llama.cpp", "fake/anchor/Q4", "short-chat"), i, when, "b100", 50.0)
    if anchor_fails:
        write(os.path.join(raw, anchor, "FAILURES.txt"), anchor_fails + "\n")
    # as run_cell.py runs them: a round over all rows, every second round backwards, a release right beside its pinned row
    order = [x for r in rows for x in ((r, r, PIN, ""), (r, (r, NEW), NEW, NEW)) if not x[3] or r in beside]
    n = 1 + len(order)
    for i in (1, 2, 3):
        for r, key, eng, t in order if i % 2 else order[::-1]:
            when += datetime.timedelta(minutes=1)
            if key in missing or (i == 3 and key in short):
                continue
            put_record(os.path.join(raw, name), r, i, when, eng, speeds.get(key, 100.0), t,
                       "FAIL" if key in text else "PASS", prompt.get(key, 190), code=exits.get(key, 0), dead=key in dead, capped=key in capped,
                       cut=key in cut)
    for f, lines in (("FAILURES.txt", failures), ("SKIPPED.txt", left), *((x, ["stopped"]) for x in notes)):
        if lines:
            write(os.path.join(raw, name, "app-path-android", f), "\n".join(lines) + "\n")
    write(os.path.join(top, CELLS), cells_text(rows, beside))
    session(top, name, day, "payload", cells_expected=n, cells_with_records=n - len(missing), **over)
    return [f"results/raw/{anchor}", f"results/raw/{name}"]


def with_imports(script):
    """`script` and every script of this checkout that it imports, those of the imported ones too."""
    out, todo = [], [script]
    for f in todo:
        if f not in out:
            out.append(f)
            with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
                names = re.findall(r"^ *(?:from|import) (\w+)", fh.read(), re.M)
            todo += [g for n in names for g in (f"scripts/{n}.py", f"android/bench/{n}.py", f"android/ddp/{n}.py", f"scripts/history_page/{n}.py") if os.path.exists(os.path.join(ROOT, g))]
    return out


class Bench:
    """A bench checkout with a bare remote, the repo's own summary builder and its own registries."""

    def __init__(self, tmp, name):
        self.top, self.remote = os.path.join(tmp, name), os.path.join(tmp, name + ".git")
        new_repo(self.top, self.remote)
        write(os.path.join(self.top, ".gitignore"), "/logs/\n__pycache__/\n")
        for f in (*with_imports("scripts/build_summary.py"), "methodology/first-steps.tsv", "methodology/widths.tsv", "devices/unpublished.tsv"):
            os.makedirs(os.path.dirname(os.path.join(self.top, f)), exist_ok=True)
            shutil.copy(os.path.join(ROOT, f), os.path.join(self.top, f))
        shutil.copytree(os.path.join(ROOT, "prompts", "text"), os.path.join(self.top, "prompts", "text"))
        # a stand-in as the command that the post starts; the summary builder's tables import the real one by the same name
        write(os.path.join(tmp, "stub_red.py"), STUB_RED)
        write(os.path.join(self.top, "scripts", "dashboard_job.py"), STUB_JOB)
        real = os.path.join(ROOT, "scripts", "regression_watch.py")
        write(os.path.join(self.top, "scripts", "regression_watch.py"),
              f"import runpy\nif __name__ == '__main__':\n    runpy.run_path({os.path.join(tmp, 'stub_red.py')!r}, run_name='__main__')\nelse:\n    exec(compile(open({real!r}).read(), {real!r}, 'exec'))\n")
        write(os.path.join(self.top, "android", "engine-pins.json"),
              json.dumps({"android_pins": {"litert-lm": PIN, "llama.cpp": "b100"}}))
        write(os.path.join(self.top, "environment.lock.json"),
              json.dumps({"arms": {"litert-lm": {"default_tag": PIN}, "llama.cpp": {"tag": "b100"}}}))
        write(os.path.join(self.top, "ops", "session-check", "allow-list.tsv"), "# rule\tdir\tmatch\tcommit\treason\n")
        write(os.path.join(self.top, CELLS), cells_text())
        os.makedirs(os.path.join(self.top, "results", "summary"))
        sh(self.top, sys.executable, "scripts/build_summary.py")
        commit_paths(self.top, "initial", ".gitignore", "scripts", "methodology", "devices/unpublished.tsv", "android", "prompts", "environment.lock.json", "ops", "matrices",
                     "results/summary")
        self.switch = {}
        for on in (True, False):
            self.switch[on] = os.path.join(tmp, f"{name}-switch-{on}.json")
            write(self.switch[on], json.dumps({"push_bench": True, "push_page": False, "publish": False, "held_rows": on}))

    def twin(self, tmp, name):
        """This checkout and its remote once more: what several cases begin with is made once."""
        b = copy.copy(self)
        b.top, b.remote = os.path.join(tmp, name), os.path.join(tmp, name + ".git")
        shutil.copytree(self.top, b.top, symlinks=True)
        shutil.copytree(self.remote, b.remote)
        sh(b.top, "git", "remote", "set-url", "origin", b.remote)
        sh(b.top, "git", "status", "--porcelain")       # git's index knows the copied files again
        return b

    def run(self, *args, on=True):
        time.sleep(1.05)        # the state and the ledger count whole seconds: two posts of one second are one to them
        p = subprocess.run([sys.executable, POST, *args, "--switch", self.switch[on]], cwd=self.top, capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        return p.returncode, p.stdout + p.stderr

    def word(self, *args):
        """The script called in this process as if it were this checkout's own (the commands act on the script's checkout)."""
        import contextlib
        import io
        import dashboard_post as dp
        old, buf = dp.ROOT, io.StringIO()
        dp.ROOT = self.top
        try:
            with contextlib.redirect_stdout(buf):
                return dp.main([*args, "--switch", self.switch[True]]), buf.getvalue()
        finally:
            dp.ROOT = old

    def post(self, dirs, *args, on=True):
        return self.run(*[os.path.join(self.top, d) for d in dirs], *args, on=on)

    def head(self):
        return sh(self.top, "git", "rev-parse", "HEAD")

    def tree(self, rev="HEAD"):
        return set(sh(self.top, "git", "ls-tree", "-r", "--name-only", rev).splitlines())

    def message(self):
        return sh(self.top, "git", "show", "-s", "--format=%B", "HEAD")

    def numbers(self, row, tag=""):
        """The (campaign day, prompt speed) pairs of a row in HEAD's summary."""
        out = collections.OrderedDict()
        for r in csv.DictReader(sh(self.top, "git", "show", "HEAD:results/summary/device-runs.csv").splitlines()):
            if (r["runtime"], r["model_id"], r["task"]) == row and ("__beside" in r["source"]) == bool(tag):
                out[(r["campaign"].split("/")[-1][:10], float(r["prefill_tps"]))] = True
        return list(out)

    def ledger(self):
        with open(os.path.join(self.top, "logs", "dashboard-job", "autopilot-ledger.tsv")) as fh:
            return list(csv.DictReader(fh, delimiter="\t"))

    def held(self):
        return held.load(self.top)

    def session(self, d, rev="HEAD"):
        """(rows with records, rows asked for, rows that are not in the commit) by the SESSION.json that `rev` has."""
        s = json.loads(sh(self.top, "git", "show", f"{rev}:{d}/SESSION.json"))
        return s.get("cells_with_records"), s.get("cells_expected"), s.get(held.NOT_HERE)

    def counted(self, d):
        """session() of the SESSION.json on the disk."""
        with open(os.path.join(self.top, d, "SESSION.json")) as fh:
            s = json.load(fh)
        return s.get("cells_with_records"), s.get("cells_expected"), s.get(held.NOT_HERE)

    def public_check(self, tmp, dirs, without=None):
        """(what the check finds in these dirs in a clone of the remote's main, its notes); `without`: the files there with this word in
        their names are taken away first."""
        clone = os.path.join(tempfile.mkdtemp(dir=tmp), "clone")
        sh(tmp, "git", "clone", "-q", "-b", "main", self.remote, clone)
        for f in sh(clone, "git", "ls-files", "--", *dirs).splitlines():
            if without and without in f:
                os.remove(os.path.join(clone, f))
        r = check(clone, dirs)
        return [f["rule"] for f in r["findings"]], r["notes"]

    def named(self, d):
        """The rows a campaign dir's WITHHELD.txt names, as HEAD has it."""
        p = subprocess.run(["git", "show", f"HEAD:{d}/{held.WITHHELD}"], cwd=self.top, capture_output=True, text=True)
        return [ln for ln in p.stdout.splitlines() if not ln.startswith("#")] if p.returncode == 0 else None


# ---------------------------------------------------------------- the checker

def check(top, dirs):
    out = os.path.join(tempfile.mkdtemp(dir=os.path.dirname(top)), "check.json")
    p = subprocess.run([sys.executable, CHECKER, *[os.path.join(top, d) for d in dirs], "--json", out, "-q", "--user", "",
                        "--allow-list", os.path.join(top, "ops", "session-check", "allow-list.tsv")],
                       cwd=top, capture_output=True, text=True)
    if not os.path.exists(out):
        raise RuntimeError(p.stdout + p.stderr)
    with open(out) as fh:
        return json.load(fh)["dirs"][-1]


def found(r):
    return sorted((f["rule"], "beside" if any("__beside" in x for x in f.get("records") or ()) else "pinned")
                  for f in r["findings"] if not f["allowed_by"])


def checker_cases(tmp):
    top = os.path.join(tmp, "retry")
    _, rel = sitting(top, "2026-11-02", rows=(A,))
    path = os.path.join(top, rel)
    files = os.path.join(path, "app-path-android")
    first = "litert-lm-cpu_fake_ma_short-chat_2026-11-02T01-00-00_run1.json.attempt1"
    standing = next(n for n in os.listdir(files) if n.startswith("litert-lm-cpu_") and n.endswith(".json"))
    with open(os.path.join(files, standing)) as fh:
        record = json.load(fh)
    record.update(id="first", timestamp="2026-11-02T01:00:00Z")
    write(os.path.join(files, first), json.dumps(record))
    write(os.path.join(files, "session_provenance.txt"), "gate retry litert-lm-cpu fake/ma short-chat verdict=COLLAPSE 40\n")
    candidates = [rel + "/app-path-android/" + f for f in os.listdir(files)]
    name = os.path.basename(path)
    read = held.read_dir(top, name, candidates)
    ok(len([m for m in read.members if m["group"] == A]) == 4 and
       next(c["launches"] for c in read.cells if c["group"] == A) == 3 and
       rel + "/app-path-android/" + first in held.held_files(read, {A}, {A}),
       "held rows carry both attempts while the plan counts the three launches of the repeat")
    with open(os.path.join(files, standing)) as fh:
        record["id"] = json.load(fh)["id"]
    write(os.path.join(files, first), json.dumps(record))
    logs = [file.split(".json")[0] + "_logcat.txt" for file in (first, standing)]
    for log in logs:
        write(os.path.join(files, log), "log")
        candidates.append(rel + "/app-path-android/" + log)
    retry = held.read_dir(top, name, candidates)
    records = ["app-path-android/" + file for file in (first, standing)]
    finding = dict(rule="prefill-drop", severity="HOLD", detail="slow", records=records)
    plan = held.plan([dict(name=name, findings=[finding])], {name: retry})
    ok(len(plan.rows) == 1 and len([m for m in retry.members if m["group"] == A]) == 3 and
       all(rel + "/app-path-android/" + file in plan.rows[0].files[name] for file in (first, standing, *logs)),
       "a hold keeps both files and logs when two attempts share one record ID")
    ok(next(c["launches"] for c in retry.cells if c["group"] == A) == 3,
       "even a record ID shared by both attempts leaves the final attempt's plan count alone")


    print("--- the checker: a release measured beside the pinned one has its own prompt speed")
    b = Bench(tmp, "releases")
    b.post(sitting(b.top, "2026-11-01"))
    slow = sitting(b.top, "2026-11-08", {(A, NEW): 60.0})
    r = check(b.top, slow)
    ok(found(r) == [] and r["verdict"] == "PASS" and len(r["release_slower"]) == 1,
       f"a new release two fifths slower in turns with the pinned row, which reads as usual: a note, no finding ({found(r)})")
    warm = sitting(b.top, "2026-11-09", {A: 76.0, (A, NEW): 72.0})
    r = check(b.top, warm)
    ok(found(r) == [("prefill-drop", "beside")] and "is down too, 24.0 % below" in r["findings"][0]["detail"] and not r["release_slower"],
       f"both a quarter down: the phone, the release's row is a finding ({found(r)})")
    both = sitting(b.top, "2026-11-10", {A: 62.0, (A, NEW): 58.0})
    r = check(b.top, both)
    ok(found(r) == [("prefill-drop", "beside"), ("prefill-drop", "pinned")], f"the pinned row and the release both down: two findings ({found(r)})")
    for d in slow + warm + both:
        shutil.rmtree(os.path.join(b.top, d))
    # a sitting that holds the pinned row at 100 and the release at 200
    fast = sitting(b.top, "2026-11-15", {(A, NEW): 200.0})
    code, out = b.post(fast)
    ok(code == 0, f"a release twice as fast beside the pinned row goes out (exit {code})")
    r = check(b.top, sitting(b.top, "2026-11-22"))
    ok(found(r) == [], f"the week after, the pinned row at its usual speed: no finding ({found(r)})")
    r = check(b.top, sitting(b.top, "2026-11-23", {A: 70.0}))
    ok(found(r) == [("prefill-drop", "pinned")] and " 30.0 % below 100.0 " in r["findings"][0]["detail"],
       f"the pinned row really falls: compared with its own build's 100, not the pool of both ({found(r)})")
    r = check(b.top, sitting(b.top, "2026-11-24", {(A, NEW): 90.0}))
    ok(found(r) == [("prefill-drop", "beside")], f"the release falls against its own earlier reading: a finding on its row ({found(r)})")
    print("--- the checker: the prompt count of the newest admitted sitting")
    b = Bench(tmp, "counts")
    for day in ("2026-11-01", "2026-11-02", "2026-11-03"):
        b.post(sitting(b.top, day, rows=(A,)))
    write(os.path.join(b.top, "ops", "session-check", "allow-list.tsv"),
          "prompt-tokens\t2026-11-04-*\tprompt 23 x3\t0123abcd\tthe template changed\n")
    code, _ = b.post(sitting(b.top, "2026-11-04", rows=(A,), prompt={A: 23}))
    ok(code == 0 and check(b.top, sitting(b.top, "2026-11-05", rows=(A,), prompt={A: 23}))["verdict"] == "PASS",
       "23 tokens let in once by an allow-list line: the next sitting's 23 pass though most rows read 19")
    r = check(b.top, sitting(b.top, "2026-11-06", rows=(A,), prompt={A: 12}))
    ok(found(r) == [("prompt-tokens", "pinned")], f"12 tokens, neither count: a finding ({found(r)})")
    print("--- the checker: what a record says beside its speed")
    w = sitting(b.top, "2026-11-07", rows=(A,), prompt={A: 23})[-1]
    app = os.path.join(b.top, w, "app-path-android")
    one, two, three = (os.path.join(app, f) for f in sorted(os.listdir(app)) if f.startswith("litert") and f.endswith(".json"))
    with open(one) as fh:
        rec = json.load(fh)
    rec["metrics"]["firstEver"] = True
    write(one, json.dumps(rec))
    rec["metrics"].update(firstEver=False, coldRun=False, promptTokensPerSecond=900.0)      # the launch's second pass
    write(one.replace(".json", "_iter2.json"), json.dumps({**rec, "id": str(uuid.uuid4())}))
    d = held.read_dir(b.top, os.path.basename(w), [])
    first = [m["row"]["first_ever"] for m in d.members if m["group"] == A]
    ok(first.count("True") == 2 and len(first) == 4 and held.prompt_speed([m["row"] for m in d.members if m["group"] == A]) == 100.0,
       f"a launch that built the engine's cache: none of its passes is in a row's reading, as on the page ({first})")
    with open(two) as fh:
        rec = json.load(fh)
    write(two, json.dumps({**rec, "decodedText": "!!!!!!!!!!!!!!!!"}))
    f = [f for f in check(b.top, [w.replace("-android", "-anchor-android"), w])["findings"] if f["rule"] == "text-fail"]
    ok(len(f) == 1 and f[0].get("records") and all("litert-lm-cpu" in x for x in f[0]["records"]),
       f"a broken reply that the runner's own check passed: a finding that names its row ({[x.get('records') for x in f]})")


# ---------------------------------------------------------------- plan and settle, without a checkout

def made(name, rows, phase="payload", cells=None, short=(), files=(), **over):
    """A held.Dir of `rows`: {group: prompt speed}; `short`: rows with a launch too few, `files`: what else lies in it."""
    members = [{"group": g, "key": (*g[:3], g[3] if len(g) > 3 else ""), "build": NEW if len(g) > 3 else PIN, "raw_log": None,
                "record": "app-path-android/" + "_".join(g).replace("/", "_") + "_2026-11-01T00-00-00_run1.json", "row": v}
               for g, v in rows.items()]
    s = {"phase": phase, "device_key": "s26", "platform": "android", "cells": CELLS,
         "anchor": {"anchors": [{"cell": "llama.cpp fake/anchor short-chat", "primary": True}]}, **over}
    return held.Dir(name, s, members, [{"group": g, "text": " ".join(g), "have": g in rows, "runs": 3, "launches": 3 - (g in short)}
                                       for g in (cells or rows)], [m["record"] for m in members] + list(files))


def finding(rule, d, *groups, severity="HOLD", detail=None):
    return {"rule": rule, "severity": severity, "detail": detail or rule,
            "records": [m["record"] for m in d.members if m["group"] in groups]}


def plan_cases():
    print("--- plan: which rows stay, and when the whole sitting does")
    # DOWN: a reply off the prompt is the model's answer, no sign that the release does not work
    lost = [r for r in REPLY_RULES if not (r in held.PERSON and r in held.WORDS and (r in held.DOWN or r == "reply-off-task"))]
    ok(REPLY_RULES and not lost, f"every rule the checker has for a reply is known here: PERSON, WORDS, DOWN (missing: {lost})")
    ok({*held.TRUTH, "reply-cut", "reply-count"} == set(RULES), f"and every rule of a record that cannot be true ({sorted({*held.TRUTH, 'reply-cut', 'reply-count'} ^ set(RULES))})")
    anchor = ("llama.cpp", "fake/anchor", "short-chat")
    new = (*A, NEW)
    d = made("d1", {anchor: 50, A: 60, new: 58, B: 100, C: 100, D: 100, G1: 100})

    def plan(*findings, d=d):
        return held.plan([{"name": d.name, "findings": list(findings)}], {d.name: d})

    for rule in ("launches-apart", "cell-moved"):
        p = plan(finding(rule, d, A))
        ok(not p.whole and len(p.rows) == 1 and p.rows[0].groups == {A, new} and p.rows[0].repeat,
           f"{rule} on the pinned row holds the pair for another measurement")
        p = plan(finding(rule, d, new))
        ok(held.beside_only(p) and len(p.rows) == 1 and p.rows[0].groups == {new} and p.rows[0].repeat,
           f"{rule} on the release holds only that release")
        p = plan(finding(rule, d, anchor))
        ok(not p.rows and any("admission" in why for why in p.whole), f"{rule} on the anchor holds the sitting for admission")
        p = plan(*(finding(rule, d, g) for g in (A, B, B)))
        ok(not p.whole and {r.group for r in p.rows} == {A, B}, f"{rule} twice on one row and once on another holds two rows")
        p = plan(*(finding(rule, d, g) for g in (A, B, G1)))
        ok(not p.rows and any("3 rows" in why and "device" in why for why in p.whole), f"{rule} on three rows across runtimes holds the sitting")
    ok(plan(finding("speed-time", d, A)).whole, "the original speed-time rule still holds the whole sitting")
    p = plan(finding("speed-clock", d, *d.groups))
    ok(any("6 rows of 6" in why for why in p.whole), "the timing count excludes the anchor on both sides")
    p = plan(finding("speed-clock", d, A), finding("speed-clock", d, B), finding("cell-moved", d, B))
    ok(not p.whole and len(p.rows) == 2, "two timing rules on the same row count it once")
    p = plan(finding("speed-clock", d, A, new), finding("cell-moved", d, G1))
    ok(p.whole and not p.rows, "both rows of one clock finding, including the release, count with other timing findings")
    for n, whole in ((3, False), (4, True)):      # of twelve measured rows
        wide = made("wide", {held.row_group("mlx-swift", f"fake/r{i}", "short-chat"): 50 for i in range(12)}, platform="mac")
        for rule in ("launches-apart", "speed-clock"):
            p = plan(*(finding(rule, wide, g) for g in sorted(wide.groups)[:n]), d=wide)
            ok(bool(p.whole) is whole and len(p.rows) == (0 if whole else n), f"{n} {rule} rows of twelve: {'the whole sitting' if whole else 'those rows'}")
    other = made("d2", {A: 60, G1: 100})
    first = {"name": d.name, "findings": [finding("launches-apart", d, A), finding("cell-moved", d, new)]}
    last = {"name": other.name, "findings": [finding("cell-moved", other, A)]}
    both = {d.name: d, other.name: other}
    p = held.plan([first, last], both)
    ok(not p.whole and len(p.rows) == 1 and p.rows[0].groups == {A, new}, "both rules on one pinned row count it once across dirs")
    last["findings"].append(finding("cell-moved", other, G1))
    p = held.plan([first, last], both)
    ok(not p.rows and any("3 rows" in why and "device" in why for why in p.whole), "both rules together count the release before pairing")

    for admitted, n, goes in ((True, 2, True), (True, 1, False), (True, None, False), (False, 2, False)):
        x = made("dx", {anchor: 50}, phase="anchor", admitted=admitted,
                 anchor={"anchors": [{"cell": "llama.cpp fake/anchor short-chat", "primary": True, "n": n}]})
        p = plan(finding("failures", x, anchor, detail="FAIL llama.cpp fake/anchor short-chat rc=1"), d=x)
        ok(bool(p.anchor) == goes and bool(p.whole) != goes and not held.beside_only(p),
           f"a launch of the anchor row failed, {n} good ones, admitted {admitted}: {'goes on with the switch, held without it' if goes else 'held whole'}")
    p = plan(finding("prefill-drop", d, A))
    ok(not p.whole and [r.group for r in p.rows] == [A] and p.rows[0].partners == {new} and len(p.rows[0].files["d1"]) == 2,
       "a pinned row held: the release measured beside it stays too, nothing else")
    for rule in (*held.MODEL_FILE, "speed-clock"):
        p = plan(finding(rule, d, A))
        ok(not p.whole and [r.group for r in p.rows] == [A] and p.rows[0].partners == {new} and not p.rows[0].repeat,
           f"{rule} holds its row and the release measured beside it for a decision")
        ok(plan(finding(rule, d)).whole and plan(finding(rule, d, anchor)).whole,
           f"{rule} holds the sitting when it names no row or the admission row")
    import night_report
    from unittest.mock import patch
    words = "the runs took 10.01 times as long as their speeds imply (wallSeconds median, limit 2 plus 0.1 s)"
    p = plan(finding("speed-clock", d, A, detail=words))
    with tempfile.TemporaryDirectory() as top:
        now = datetime.datetime.now()
        entry = held.row_entry(p.rows[0], {d.name: d}, sum, now, bool)
        held.save(top, [entry])
        listed, _ = night_report.held_list(now, top)
        ok(len(listed) == 1 and words in listed[0]["why"] and "--let-out" in listed[0]["step"] and "--keep-back" in listed[0]["then"],
           "the morning report gives the clock ratio and limit beside the decision")
        dp = night_report.dashboard_post
        with patch.object(dp, "rev", side_effect=lambda top, path: version if path == "HEAD:scripts/record_truth.py" else "same"):
            for rule in ("speed-clock", "speed-time"):
                version = "old"
                before = dp.looked_mark(top, {"rules": [rule]})
                version = "new"
                ok(before != dp.looked_mark(top, {"rules": [rule]}), f"a change of {rule} asks for another look")
    # a doubt about one reply: its row alone, also where the row is the anchor's and where the run has none
    for row in (A, anchor):
        p = plan(finding("reply-cut", d, row))
        ok(not p.whole and [r.group for r in p.rows] == [row] and not p.rows[0].repeat, f"a reply that may be cut keeps back {' '.join(row)} alone ({p.whole})")
    # a token count that is wrong makes the decode speed wrong: the anchor's row carries the run
    p = plan(finding("reply-count", d, A))
    ok(not p.whole and [r.group for r in p.rows] == [A], f"a token count that does not fit its reply keeps back its row ({p.whole})")
    p = plan(finding("reply-count", d, anchor))
    ok(p.whole and not p.rows, f"on the anchor's row it holds the run whole ({[r.group for r in p.rows]})")
    own = made("dw", {A: 60, B: 100, C: 100}, platform="linux", anchor=None, own_anchor="its first rows read the same at its end")
    for rule in ("text-fail", "flagged-text", "reply-empty", "reply-loop", "reply-off-task", "reply-cut"):
        named = finding("flagged", own, detail=f"{' '.join(B)} DEGENERATE 3 of 3") if rule == "flagged-text" else finding(rule, own, B)
        p = plan(named, d=own)
        ok(not p.whole and [r.group for r in p.rows] == [B], f"{rule} in a run that is its own measure: that row alone ({p.whole})")
    for rule in ("prefill-drop", "reply-count"):
        p = plan(finding(rule, own, B), d=own)
        ok(p.whole and not p.rows, f"{rule} holds such a run whole: a doubt about a speed, and nobody knows which rows its admission rests on")
    for rule in ("new-form", "row-unknown"):
        p = plan(finding(rule, own, B), d=own)
        ok(not p.whole and [r.group for r in p.rows] == [B] and plan(finding(rule, d, anchor)).whole,
           f"{rule} keeps back the runs that are written that way, also in a set without an anchor row; on the anchor's row it holds the run whole ({p.whole})")
    p = plan(finding("speed-log", d, A))
    ok(p.whole and not p.rows, "a record that does not agree with its log holds the run whole, as before")
    p = plan(finding("text-fail", d, new))
    ok(not p.whole and [r.group for r in p.rows] == [new] and not p.rows[0].partners and not p.rows[0].repeat
       and len(p.rows[0].files["d1"]) == 1, "the release's text broken: its row alone stays, a person's; the pinned row goes out")
    for rule in ("prompt-newtag", "invalid-decode", "model-sha-source", "gen-budget", "engine-stamp"):
        p = plan(finding(rule, d, new))
        ok(not p.whole and [r.group for r in p.rows] == [new] and not p.rows[0].repeat, f"{rule} on the release's row: that row alone")
    p = plan(finding("engine-stamp", d, A, new))
    ok(p.whole and not p.rows, "engine-stamp with a pinned row in it: the whole sitting")
    p = plan(finding("prefill-drop", d, A), finding("prefill-drop", d, new))
    ok(len(p.rows) == 1 and p.rows[0].groups == {A, new} and len(p.rows[0].fell) == 2, "both down: one held row, the pair")
    p = plan(*[finding("prefill-drop", d, g) for g in (A, B, C)])
    ok(p.whole and "3 rows of litert-lm-cpu" in p.whole[0], f"three rows of one build down: the whole sitting ({p.whole})")
    p = plan(*[finding("prefill-drop", d, g) for g in (A, B, G1)])
    ok(not p.whole and len(p.rows) == 3, "two CPU rows and one GPU row: rows")
    d2 = made("d2", {anchor: 50, **{g: 100 for g in (A, B, C)}, **{(*g, NEW): 50 for g in (A, B, C)}})
    p = plan(*[finding("prefill-drop", d2, (*g, NEW)) for g in (A, B, C)], d=d2)
    ok(not p.whole and len(p.rows) == 3 and all(len(r.group) == 4 for r in p.rows),
       "three rows of the release down, the pinned ones hold: the release's rows, not the sitting")
    for rule in ("failures", "text-fail", "reply-empty", "reply-loop", "invalid-decode"):
        p = plan(*[finding(rule, d2, (*g, NEW), detail=f"FAIL {' '.join(g)} backend=cpu beside={NEW} rc=1") for g in (A, B, C)], d=d2)
        ok(not p.whole and len(p.rows) == 3 and all(r.down and len(r.group) == 4 for r in p.rows), f"{rule} on three rows of the release: the release failed, no pinned row stays with it")
    p = plan(finding("prefill-drop", d, anchor))
    ok(p.whole, "the row the admission rests on: the whole sitting")
    p = plan(finding("prefill-drop", d, A), finding("gpu-accelerator-static", d, G1, severity="FAIL"))
    ok(p.whole and not p.rows, "a FAIL beside it: the whole sitting")
    p = plan(finding("text-fail", d, A, severity="FAIL"))
    ok(p.whole and not p.rows, "a FAIL that names one row: still the whole sitting")
    p = plan(finding("a-rule-of-tomorrow", d, A))
    ok(p.whole and not p.rows, "a rule that is in neither list, naming one row: the whole sitting")
    lab = made("lab", {A: 60, B: 100, C: 100}, platform="ddp", anchor=None)
    p = plan(finding("prefill-drop", lab, A), d=lab)
    ok(not p.whole and [r.group for r in p.rows] == [A], "a DDP unit's sitting has no anchor: one row down is a row")
    p = plan(*[finding("prefill-drop", lab, g) for g in (A, B, C)], d=lab)
    ok(p.whole, "three rows of one build down there: the whole sitting")
    none = made("none", {A: 60, B: 100}, anchor=None)
    ok(plan(finding("prefill-drop", none, A), d=none).whole, "a phone's sitting that names no anchor: the whole sitting")
    p = plan(finding("raw-log-missing", d))
    ok(p.whole, "a finding about no row: the whole sitting")
    p = plan(finding("prefill-drop", d))
    ok(p.whole, "a row finding that names no record of the dir: the whole sitting")
    p = plan({"rule": "failures", "severity": "HOLD", "detail": f"FAIL litert-lm fake/mb short-chat beside={NEW} rc=1 (cell records in the dir: 0)"})
    ok([r.group for r in p.rows] == [("litert-lm", "fake/mb", "short-chat", NEW)], "a failure line that names the release: that row")
    p = plan({"rule": "failures", "severity": "HOLD", "detail": "FAIL litert-lm fake/mb short-chat rc=1 (cell records in the dir: 3)"})
    ok([r.group for r in p.rows] == [B], "a failure line with the bare runtime: the backend's row")
    p = plan(finding("gpu-accelerator-static", d, new, severity="FAIL"))
    ok(not p.whole and [r.group for r in p.rows] == [new] and not p.rows[0].repeat and held.beside_only(p), "a FAIL about the release's row alone: that row")
    p = plan(finding("text-fail", d, A, new))
    ok(not p.whole and not held.beside_only(p), "a finding about the pair: a pinned row is held, the switch decides")
    none = made("d1", {anchor: 50, A: 60, new: 58, B: 100}, anchor=None)
    ok(not plan(finding("text-fail", none, new), d=none).whole, "the release's row, in a sitting that names no anchor: a row all the same")

    def exit1(lines=(f"litert-lm-cpu fake/ma short-chat beside={NEW} rc=1",), **kw):
        x = made("e", {anchor: 50, A: 100, new: 58, B: 100}, **{"runner_exit": 1, "verdict": "COMPLETED", **kw})
        return plan(finding("runner-exit", x), *[{"rule": "failures", "severity": "HOLD", "detail": ln} for ln in lines], d=x).whole
    ok(not exit1(), "the runner ended with 1, every failed launch is the release's, the pinned rows are whole: rows")
    for why, kw in (("no failed launch is named", {"lines": ()}), ("one is a pinned row's", {"lines": ("litert-lm-cpu fake/mb short-chat rc=1",)}),
                    ("a pinned row lacks a launch", {"short": (B,)}), ("a stop note", {"files": ("app-path-android/SITTING_STOP.txt",)}),
                    ("another code", {"runner_exit": 2}), ("the session was cut", {"verdict": "TIMEOUT"})):
        ok(exit1(**kw), f"the runner ended badly and {why}: the whole sitting")
    ok(not exit1(short=(new,)), "only the release lacks a launch: rows")
    some = made("d3", {anchor: 50, A: 100}, cells=[anchor, A, B], cells_expected=3, cells_with_records=2)
    p = plan({"rule": "partial", "severity": "HOLD", "detail": "2 of 3"}, d=some)
    ok([r.group for r in p.rows] == [B] and not p.rows[0].files, "a row without records: named, nothing to keep out")
    twin = made("d3", {anchor: 50, A: 100}, cells=[anchor, A, B, B], cells_expected=3, cells_with_records=2)
    for c in twin.cells:
        c["name"] = c["group"]
    ok(twin.missing() == [B], "two files of one repository without a record: one name, as the job counts them")
    odd = made("d3", {anchor: 50, A: 100}, cells=[anchor, A, B], cells_expected=4, cells_with_records=2)
    ok(plan({"rule": "partial", "severity": "HOLD", "detail": "2 of 4"}, d=odd).whole, "the count and the rows disagree: the whole sitting")
    log = made("d4", {anchor: 50, A: 60, B: 100})
    for m in log.members[1:]:
        m["raw_log"] = "shared.txt"
    log.files.append("shared.txt")
    p = held.plan([{"name": "d4", "findings": [finding("prefill-drop", log, A)]}], {"d4": log})
    ok(p.rows[0].files["d4"] == ["results/raw/d4/" + log.members[1]["record"]], "a log two rows share goes out with the row that goes out")

    files = [f"a/litert-lm-cpu_fake_ma_short-chat_2026-11-01T00-00-00_run1{x}" for x in (".json", ".log", "_logcat.txt", "0.json", "0.log")]
    ok(held.record_files(files[0], files) == set(files[:3]), "a launch's files: the record, its log, its logcat; not run 10's")
    files = ["litert-lm_fake_m_short-chat.jsonl", "litert-lm_fake_m_short-chat_gpu.jsonl", "console_litert-lm_fake_m_short-chat.txt"]
    ok(held.record_files(files[0], files) == {files[0], files[2]}, "a Mac row's files: not those of the row whose name goes on")

    loop, uneven = (plan(finding("flagged", d, detail=f"{' '.join(A)} {word}")).rows for word in ("DEGENERATE 3 of 3", "LEVEL 20"))
    ok([(r.group, r.rules, r.repeat) for r in loop + uneven] == [(A, ["flagged-text"], False), (A, ["flagged"], True)],
       "a reply that repeats itself waits for a decision; a speed that did not settle is measured again")
    npu = ("litert-lm-npu", *A[1:])
    p = plan(finding("failures", d, detail="litert-lm fake/ma short-chat rc=1"), d=made("npu", {anchor: 50, A: 100, npu: 100}))
    ok([r.group for r in p.rows] == [A], "a failure line with the bare runtime is not the side build's")
    late = [(*g, NEW) for g in (A, B, C)]
    cut = made("cut", {anchor: 50, **{g: 100 for g in (A, B, C, D)}, (*D, NEW): 100}, cells=[A, B, C, D, *late, (*D, NEW)], cells_expected=8, cells_with_records=5)
    p = plan({"rule": "partial", "severity": "HOLD", "detail": "5 of 8"}, d=cut)
    ok(not p.whole and {r.group for r in p.rows} == set(late) and not any(r.down for r in p.rows) and all(r.repeat for r in p.rows),
       f"three rows of the release never started: that says nothing against the release, its fourth row goes out ({[r.group for r in p.rows]})")
    ids = [held.entry_id("2026-11-08-dashboard-v1-s26-android", (A[0], x, A[2])) for x in ("fake/ma", "other/ma")]
    entries = []
    for x in ("fake/m-a", "fake/m_a", "fake/m-a"):
        held.put(entries, {"id": held.entry_id("n", (A[0], x, A[2])), "group": [A[0], x, A[2]], "status": "person", "since": "s"})
    ok(len(set(ids)) == 2 and [e["group"][1] for e in entries] == ["fake/m-a", "fake/m_a"] and len({e["id"] for e in entries}) == 2,
       f"two owners' models of one name are two rows, and so are two names that make one id ({ids}, {[e['id'] for e in entries]})")

    slower = [held.release_entries([{"name": d.name, "release_slower": [{"detail": "x", "records": finding("", d, new)["records"], **more}]}], {d.name: d})
              for more in ({}, {"measure": "first token", "repeat": True}, {"repeat": False})]
    ok([[(tuple(e["group"]), e["kind"], e["status"], "first token" in e["why"]) for e in x] for x in slower]
       == [[(new, "release", "again", False)], [(new, "release", "again", True)], []],
       "a release the checker lists as slower is measured once more, unless the entry says that no repeat is needed")
    two = [{"id": "r", "kind": "row", "status": "person", "sittings": [{"dir": "w1", "files": ["results/raw/w1/a"]}, {"dir": "w2", "files": ["results/raw/w2/a"]}]}]
    ok(not held.close_committed(two, {"results/raw/w3/a"}) and held.close_committed(two, {"results/raw/w1/a"}) and two[0]["status"] == "person"
       and [x["dir"] for x in two[0]["sittings"]] == ["w2"] and held.close_committed(two, {"results/raw/w2/a"}) and two[0]["status"] == "out",
       f"one of two readings is in HEAD: the other goes on waiting, and once it is there nothing does ({two})")

    print("--- settle: what the next reading of a held row means")
    number, counted = (lambda v: v[0] or None), (lambda v: v[0] is not None)      # 0: a decode speed and no prompt speed
    t0, t1 = datetime.datetime(2026, 11, 1), datetime.datetime(2026, 11, 8)

    def second(before, after, falls=(), rule="prefill-drop", others=(), entry=None):
        w1 = made("w1", {anchor: 50, **before})
        p1 = held.plan([{"name": "w1", "findings": [finding(rule, w1, g, detail=" ".join(g)) for g in before]}], {"w1": w1})
        entries = list(others) + [dict(held.row_entry(r, {"w1": w1}, number, t0, counted), **(entry or {})) for r in p1.rows]
        w2 = made("w2", {anchor: 50, **after})
        p2 = held.plan([{"name": "w2", "findings": [finding(rule, w2, g) for g in falls]}], {"w2": w2})
        return [v.what for v in held.settle(entries, "s26", p2, {"w2": w2}, number, t1, counted)], entries

    for rule in ("launches-apart", "cell-moved"):
        ok(second({A: 60}, {A: 60}, rule=rule)[0] == ["new"], f"{rule} then clean, only the new reading stands")
        ok(second({A: 60}, {A: 60}, (A,), rule=rule)[0] == ["person"], f"{rule} again at the same speed needs a person")

    ok(second({A: 60}, {A: 63}, (A,))[0] == ["both"], "60 and then 63, both far below the last run: both go out")
    ok(second({A: 60}, {A: 40}, (A,))[0] == ["person"], "60 and then 40: a person")
    speed, gave = (lambda rows: rows[0]["v"]), (lambda rows: True)
    for n, want in (("2", "both"), ("", "person")):
        w1, w2 = made("w1", {A: {"v": 60, "counted_pass": "2"}}), made("w2", {A: {"v": 61, "counted_pass": n}})
        p1, p2 = (held.plan([{"name": w.name, "findings": [finding("prefill-drop", w, A)]}], {w.name: w}) for w in (w1, w2))
        got = [v.what for v in held.settle([held.row_entry(r, {"w1": w1}, speed, t0, gave) for r in p1.rows], "s26", p2, {"w2": w2}, speed, t1, gave)]
        ok(got == [want], f"60 from second passes and then 61 from {'second' if n else 'first'} passes: {want} ({got})")
    ok(second({A: 60}, {A: 99})[0] == ["new"], "60 and then 99: the 99 stands, the 60 is set aside")
    ok(second({A: 60}, {B: 99})[0] == [], "a sitting without the row says nothing about it")
    ok(second({A: 60}, {A: None})[0] == second({A: 60}, {A: 0})[0] == second({A: 0}, {A: None}, rule="failures")[0] == [],
       "a run that gave no number where the held reading has one says nothing about it either, whatever it was held for")
    ok(second({A: None}, {A: None}, rule="failures")[0] == second({A: None}, {A: 99}, rule="failures")[0] == ["new"],
       "the held run left no number itself: the later one stands, with a number or without")
    ok(second({A: 60}, {A: 99}, rule="text-fail")[0] == [], "broken text, then clean: still a person's, a repeat settles nothing")
    ok(second({A: 60}, {A: 61}, (A,), rule="model-sha-source")[0] == ["person"], "a person's row held again: it joins the first")
    back = dict(second({A: 60}, {A: 99})[1][0], id="old", status="back", ended="2026-10-25 03:00:00",
                sittings=[{"dir": "w0", "files": [], "readings": [], "details": []}])
    ok(second({A: 60}, {A: 99}, others=[back])[0] == ["person"], "low every other time, twice in a month: two speeds, a person")
    ok(second({A: 60}, {A: 99}, others=[dict(back, ended="2026-09-01 03:00:00")])[0] == ["new"], "the last time months ago: set aside again")
    wait = [dict(second({g: 60}, {g: 99})[1][0], id=f"w{i}", sittings=[{"dir": f"x{i}", "files": [], "readings": [], "details": []}])
            for i, g in enumerate((B, C))]
    ok(second({A: 60}, {A: 60}, (A,), others=wait)[0] == ["person"],
       "the same reading twice while two more rows of that build wait on this phone: the build or the phone, a person")
    ok(second({A: 60}, {A: 60}, (A,), others=wait[:1])[0] == ["both"], "one more row waiting: both go out")
    new_entry = {"kind": "release", "status": "again"}
    ok(second({new: 60}, {new: 60}, entry=new_entry)[0] == ["seen"], "a slower release seen a second time: closed")


# ---------------------------------------------------------------- the post step

def not_here_cases(tmp):
    print("--- SESSION.json says how many rows of the run its commit does not hold")
    for text in ('{\n "a": 1,\n "b": [\n  2\n ]\n}', '{\n "a": 1\n}\n', '{"a": 1}'):
        with_1 = held.with_not_here(text, 1)
        ok(json.loads(with_1) == dict(json.loads(text), not_in_this_commit=1) and held.with_not_here(with_1, 2) == held.with_not_here(text, 2)
           and json.loads(held.with_not_here(with_1, 0)) == json.loads(text) and (text[1] != "\n" or held.with_not_here(with_1, 0) == text), f"{text!r}: in, changed and out again")
    b = Bench(tmp, "not-here")
    b.post(sitting(b.top, "2026-11-01"))
    w = sitting(b.top, "2026-11-08", missing=(A,))
    code, out = b.post(w)
    ok(code == 0 and b.session(w[1]) == (7, 8, 1) and "7/8 configurations" in b.message() and [e["status"] for e in b.held()] == ["again"],
       f"a row without a record: it is to be measured again, and the public file says that it is not there (exit {code}; {b.session(w[1])}; {b.message()[:150]})")
    found_, said = b.public_check(tmp, w)
    ok("partial" not in found_ and any("1 of the others are not in this commit" in x for x in said), f"the check of the public data misses nothing ({found_}; {said})")
    found_, _ = b.public_check(tmp, w, without="litert-lm-cpu_fake_mb_")
    ok("partial" in found_, f"two rows are not there and the number covers one: a row is missing ({found_})")
    sha = b.head()
    code, out = b.post(w)
    ok(code == 0 and b.head() == sha and [e["status"] for e in b.held()] == ["again"], f"the post step's own check goes on missing it (exit {code}; {[e['status'] for e in b.held()]})")
    c = Bench(tmp, "not-here-two")
    c.post(sitting(c.top, "2026-11-01"))
    w = sitting(c.top, "2026-11-08", {A: 60.0})
    c.post(w)
    doc = json.loads(sh(c.top, "git", "show", f"HEAD:{w[1]}/SESSION.json"))
    write(os.path.join(c.top, w[1], "SESSION.json"), json.dumps(dict(doc, cells_with_records=7), indent=1))
    for f in [f for f in sh(c.top, "git", "ls-files", "--", w[1]).splitlines() if "litert-lm-cpu_fake_mb_" in f]:
        sh(c.top, "git", "rm", "-q", f)
    commit_paths(c.top, "one row never ran", w[1] + "/SESSION.json")
    sh(c.top, "git", "push", "-q", "origin", "HEAD:main")
    found_, said = c.public_check(tmp, w)
    ok("partial" in found_, f"one row left out with its records, another that never ran: the number covers the first alone ({found_}; {said})")


def model_file_cases(tmp):
    print("--- the post: doubts about model files")
    b = Bench(tmp, "model-files")

    def bad_names(dirs, *models):
        originals = {}
        for d in dirs:
            app = os.path.join(b.top, d, "app-path-android")
            for name in sorted(os.listdir(app)):
                if name.endswith(".log") and any(f"_fake_{model}_" in name for model in models):
                    path = os.path.join(app, name)
                    with open(path) as fh:
                        originals[path] = fh.read()
                    write(path, "model: other.litertlm\n" + originals[path])
        return originals

    w = sitting(b.top, "2026-11-01", rows=(A, B, C))
    originals = bad_names(w, "ma")
    code, out = b.post(w)
    words = "the engine's log opened other.litertlm, the row names ma.litertlm"
    public = "the model file does not match the name in the row"
    with open(os.path.join(b.top, w[1], "REVIEW.md")) as fh:
        review = fh.read()
    listing = held.listing(b.top)
    ok(code == 0 and not b.numbers(A) and b.numbers(B) and b.numbers(C) and len(listing) == 1
       and listing[0]["person"] and "fake/ma" in listing[0]["what"] and words in listing[0]["why"]
       and "| `file-name` |" in review and words in review
       and b.named(w[1]) == [f"litert-lm-cpu fake/ma short-chat: {public}"] and public in b.message()
       and "other.litertlm" not in b.message(), f"one wrong model name keeps only its row, with the finding in the review (exit {code})")
    for path, original in originals.items():
        write(path, original)
    registry = "models/file-bits.json"
    write(os.path.join(b.top, registry), "{}\n")
    commit_paths(b.top, "Update the model file registry", registry)
    next_post = sitting(b.top, "2026-11-02", rows=(D,), tag="x", cells="matrices/other.cells")
    code, out = b.post(next_post)
    ok(code == 0 and b.numbers(A) == [("2026-11-01", 100.0)] and not held.listing(b.top) and not b.named(w[1]),
       f"once its finding clears, the old row goes in with the next post (exit {code})")

    for day, bad, missing, want in (("2026-11-03", ("ma", "mb", "mc"), (), 1),
                                    ("2026-11-04", ("anchor",), (), 1),
                                    ("2026-11-05", ("ma",), (B,), 0)):
        w = sitting(b.top, day, rows=(A, B, C), missing=missing)
        bad_names(w, *bad)
        code, out = b.post(w)
        ok(code == want and (f"{w[1]}/SESSION.json" in b.tree()) == (want == 0)
           and (want or ({tuple(e["group"]) for e in b.held() if e["kind"] == "row" and e["status"] in held.OPEN}
                         == {A, B} and (day, 100.0) in b.numbers(C) and (day, 100.0) not in b.numbers(A))),
           f"model file findings on {', '.join(bad)}, missing {len(missing)}: exit {code}, expected {want}")


def mac_speed_cases(tmp):
    from dashboard_job import mac_capture_name
    from dashboard_post_selftest import at, cell_file, mac_record, session as mac_session
    from session_check import cells_of

    b = Bench(tmp, "mac-speed")
    day = "2026-11-08"
    anchor, payload = [f"results/raw/{day}-dashboard-v1-m4max{part}-mac" for part in ("-anchor", "")]
    a, d = (os.path.join(b.top, path) for path in (anchor, payload))
    mac_session(a, "anchor", day)
    cell_file(a, "mlx-swift", "mlx-community/Qwen3-0.6B-4bit", PIN)
    mac_session(d, "payload", day, os.path.basename(a), cells=CELLS, cells_expected=5, cells_with_records=5)
    row = "mlx-swift fake/long long-context-1024-gen256"
    pair = "mac executorch fake/pair short-chat backend=mlx file=a.pte recipe=r"
    text = f"""mac mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1
mac {row}
mac mlx-swift fake/chat short-chat
{pair}
{pair} beside={NEW}
"""
    write(os.path.join(b.top, CELLS), text)
    write(os.path.join(b.top, "ops/beside-pins.json"), json.dumps({"executorch": {NEW: {"engine_version": NEW}}}))
    commit_paths(b.top, "Mac rows", CELLS, "ops/beside-pins.json")
    cells = cells_of(text, CELLS)
    files = [mac_capture_name(c) for c in cells]
    for apart in (3, 4, 1):
        for i, c in enumerate(cells):
            records = []
            for j in range(7):
                rec = mac_record(c.get("base_arm", c["arm"]), c["model_id"], c["opts"].get("beside", PIN), j,
                                 timestamp=at(d, i * 7 + j), task=c["task"])
                rec["metrics"].update(coldRun=j in (0, 4), decodeTokensPerSecond=32 if i == apart and j < 4 else 55)
                records.append(json.dumps(rec))
            write(os.path.join(d, files[i]), "\n".join(records) + "\n")
        result = check(b.top, [anchor, payload])
        directory = held.read_dir(b.top, result["name"], [])
        p = held.plan([result], {result["name"]: directory})
        want = {files[3], files[4]} if apart == 3 else {files[apart]}
        ok(result["verdict"] == "HOLD" and [(f["rule"], f.get("records")) for f in result["findings"]] == [("launches-apart", [files[apart]])]
           and {os.path.basename(f) for r in p.rows for f in r.files[directory.name]} == want,
           f"launches-apart names only {files[apart]} and holds {sorted(want)} ({found(result)})")
    code, out = b.post([anchor, payload])
    why = "reply speeds varied between launches"
    summary = csv.DictReader(sh(b.top, "git", "show", "HEAD:results/summary/device-runs.csv").splitlines())
    rows = [r for r in summary if r["campaign"] == payload]
    ok(code == 0 and b.session(payload) == (5, 5, 1) and len(rows) == 28 and all(r["model_id"] != "fake/long" for r in rows)
       and {f for f in files if f"{payload}/{f}" in b.tree()} == set(files) - {files[1]}
       and b.named(payload) == [f"{row}: {why}"] and f"held back: {row} ({why})" in b.message()
       and [e["status"] for e in b.held()] == ["again"], f"Mac post of five rows and 35 runs names one held row and commits four (exit {code})")
    if code:
        print(out[-1200:])


def post_cases(tmp):
    print("--- the post: sound rows go out, held ones stay on disk and are named")
    b = Bench(tmp, "rows")
    b.post(sitting(b.top, "2026-11-01"))
    h0 = b.head()
    w2 = sitting(b.top, "2026-11-08", {A: 60.0})
    with open(os.path.join(b.top, w2[1], "SESSION.json")) as fh:
        ran = fh.read()
    code, out = b.post(w2, on=False)
    note = b.ledger()[-1]["note"]
    ok(code == 1 and b.head() == h0 and not b.held() and "a sitting is committed whole or not at all" in note
       and "held_rows (off): 7 of 8 rows would have gone out, back: litert-lm-cpu fake/ma short-chat" in note,
       f"switch off: nothing goes out, the ledger says what would have (exit {code}; {note[-170:]})")
    code, out = b.post(w2, "--dry-run")
    ok(code == 0 and b.head() == h0 and not b.held() and not os.path.exists(os.path.join(b.top, w2[1], held.WITHHELD))
       and "held back: litert-lm-cpu fake/ma short-chat" in out, f"a dry run says it and writes nothing (exit {code})")
    code, out = b.post(w2)
    mine = {f for f in sh(b.top, "git", "ls-files", "-o", "--exclude-standard").splitlines()}
    row_files = {f for f in mine if "litert-lm-cpu_fake_ma_" in f}
    ok(code == 0 and b.head() != h0 and remote_main(b.remote) == b.head(), f"switch on: committed and pushed (exit {code})")
    ok(len(row_files) == 6 and mine == row_files | {f"{w2[1]}/REVIEW.md"} and not any("cpu_fake_ma_" in f and "11-08" in f for f in b.tree()),
       f"the held row's three records and three logs and the findings are on disk and not in the commit ({len(mine)} files left out)")
    ok(b.numbers(A) == [("2026-11-01", 100.0)] and b.numbers(B) == [("2026-11-01", 100.0), ("2026-11-08", 100.0)],
       f"the summary holds the other rows' new numbers, not the held one ({b.numbers(A)}, {b.numbers(B)})")
    ok(b.named(w2[1]) == ["litert-lm-cpu fake/ma short-chat: prompt speed far below its last run"], f"WITHHELD.txt names it ({b.named(w2[1])})")
    msg = b.message()
    ok("; held back: litert-lm-cpu fake/ma short-chat (prompt speed far below its last run)" in msg, f"so does the message ({msg[-330:]})")
    ok("7/8 configurations of `matrices/t.cells`" in msg, f"which counts the rows it holds, not the measured ones ({msg[:170]})")
    ok(b.session(w2[1]) == (8, 8, 1) and b.session(w2[0])[2] is None, f"the run's file keeps its counts and says how many rows are not in the commit ({b.session(w2[1])})")
    e = b.held()
    ok(len(e) == 1 and e[0]["status"] == "again" and e[0]["rows"] == ["android litert-lm fake/ma short-chat backend=cpu"]
       and e[0]["commit"] == b.head() and "held back: litert-lm-cpu fake/ma" in b.ledger()[-1]["note"],
       "the state has it to be measured again, the ledger says so")
    sha = b.head()
    code, out = b.post(w2)
    ok(code == 0 and b.head() == sha and len(b.held()) == 1, f"the same dirs again: nothing to commit, the row stays back (exit {code})")
    code, out = b.post(w2, on=False)
    ok(b.head() == sha and b.numbers(A) == [("2026-11-01", 100.0)], "the same dirs with the switch off: still not in")

    w3 = sitting(b.top, "2026-11-15", {A: 62.0})
    code, out = b.post(w3)
    ok(code == 0 and b.numbers(A) == [("2026-11-01", 100.0), ("2026-11-08", 60.0), ("2026-11-15", 62.0)]
       and b.named(w2[1]) is None and b.named(w3[1]) is None and b.held()[0]["status"] == "out" and len(b.held()) == 1,
       f"the same speed a second time: both readings go in, no name is left ({b.numbers(A)}, {b.held()[0]['status']})")
    ok("; held back before and in now: litert-lm-cpu fake/ma short-chat of 2026-11-08-dashboard-v1-s26-android" in b.message() and "8/8 configurations" in b.message(), "the message says so")
    ok([b.session(w[1]) for w in (w2, w3)] == [(8, 8, None)] * 2 and sh(b.top, "git", "show", f"HEAD:{w2[1]}/SESSION.json").strip() == ran.strip(), "the run's file is again as the run left it")

    w4 = sitting(b.top, "2026-11-22", {B: 60.0})
    b.post(w4)
    w5 = sitting(b.top, "2026-11-29")
    code, out = b.post(w5)
    ok(code == 0 and b.numbers(B)[-1] == ("2026-11-29", 100.0) and ("2026-11-22", 60.0) not in b.numbers(B)
       and b.held()[-1]["status"] == "back" and b.named(w4[1]) == ["litert-lm-cpu fake/mb short-chat: prompt speed far below its last run"],
       "clean the second time: the new number stands, the low one is set aside and stays named")
    code, out = b.post(w4)
    ok(("2026-11-22", 60.0) not in b.numbers(B), "the old dirs posted again: what was set aside stays out")

    first = b.held()[-1]
    with open(os.path.join(b.top, "ops", "session-check", "allow-list.tsv"), "a") as fh:
        fh.write("prefill-drop\t2026-11-22-*\t*\t0123abcd\tboth speeds are the row's\n")
    commit_paths(b.top, "allow", "ops")
    code, out = b.post(w4, on=False)
    ok(code == 0 and ("2026-11-22", 60.0) not in b.numbers(B), f"set aside, the check passes now, the switch off: it still stays out (exit {code})")
    code, out = b.word("--let-out", first["id"], "--why", "both speeds are real")
    ok(code == 0 and ("2026-11-22", 60.0) in b.numbers(B) and next(x for x in b.held() if x["id"] == first["id"])["status"] == "out",
       f"--let-out brings back what the job set aside (exit {code})")

    n = len(b.held())
    sha = b.head()
    code, out = b.post(w2)
    ok(code == 0 and b.head() == sha and len(b.held()) == n and not held.listing(b.top) and b.named(w2[1]) is None,
       f"dirs whose held row went in are posted again: nothing is held anew (exit {code}; {len(b.held())} of {n} entries)")
    gone = sitting(b.top, "2026-11-30", missing=(D,))
    b.post(gone)
    b.post(gone)
    ok([(e["group"][1], e["status"]) for e in b.held()[n:]] == [("fake/md", "again")], "a row without a record, posted twice: one entry")
    e = b.held()[n]
    b.word("--keep-back", e["id"], "--why", "the phone was full")
    b.post(gone)
    ok([(x["id"], x["status"]) for x in b.held()[n:]] == [(e["id"], "back")] and not held.listing(b.top),
       "closed by hand, its dirs are posted again: it does not come back")
    held.save(b.top, b.held()[:n])
    b.post(gone)
    ok(len(b.held()) == n + 1, "the state was lost: the row is named again")

    print("--- the post: rows that wait for a decision by hand, and the two commands")
    w6 = sitting(b.top, "2026-12-01", {C: 100.0}, text=(C,))
    code, out = b.post(w6)
    e = b.held()[-1]
    ok(code == 0 and e["status"] == "person" and "2026-12-01" not in [d for d, _ in b.numbers(C)] and b.numbers(D)[-1][0] == "2026-12-01",
       "a row whose replies fail the text check: a person's at once, the others go out")
    listed = [x for x in held.listing(b.top) if x["id"] == e["id"]]
    ok(listed and listed[0]["person"] and f"--let-out {e['id']} --why" in listed[0]["step"] and f"--keep-back {e['id']}" in listed[0]["step"],
       "it is listed with the two commands")
    code, out = b.run("--let-out", e["id"])
    ok(code == 2, f"a word without a reason is refused (exit {code})")

    word = b.word
    code, out = word("--held")
    ok(code == 0 and e["id"] in out, f"--held prints it (exit {code})")
    code, out = word("--let-out", e["id"], "--why", "a made-up reason")
    got = next(x for x in b.held() if x["id"] == e["id"])
    ok(code == 0 and got["status"] == "out" and "let out by hand: " in b.ledger()[-1]["note"] and "a made-up reason" in b.ledger()[-1]["note"] and "a made-up reason" not in b.message()
       and any("fake_mc_" in f and "12-01" in f for f in b.tree()), f"let out: its records go in, the reason stays in the ledger (exit {code}; {got['status']})")
    w7 = sitting(b.top, "2026-12-02", text=(D,))
    b.post(w7)
    e = b.held()[-1]
    sha = b.head()
    code, out = word("--keep-back", e["id"], "--why", "a loop")
    ok(code == 0 and b.held()[-1]["status"] == "back" and b.head() == sha and not [x for x in held.listing(b.top) if x["id"] == e["id"]],
       "kept back: closed for good, no commit, no longer listed")


def speed_time_case(tmp):
    import night_report
    b = Bench(tmp, "speed-time")
    dirs = sitting(b.top, "2026-11-01", rows=(A, B))
    app = os.path.join(b.top, dirs[1], "app-path-android")
    path = next(os.path.join(app, f) for f in os.listdir(app) if "_fake_ma_" in f and f.endswith(".json"))
    with open(path) as fh:
        rec = json.load(fh)
    rec["conditions"]["elapsedSeconds"] = 0.1
    write(path, json.dumps(rec))
    code, _ = b.post(dirs)
    listed, _ = night_report.held_list(datetime.datetime.now(), b.top)
    ok(code == 1 and len(listed) == 1 and listed[0]["kind"] == "sitting" and "speed-time" in listed[0]["why"]
       and "take 3.9 s, but the whole run took 0.1 s" in listed[0]["why"],
       "a speed-time hold keeps the sitting and gives both times in the morning")
    for cut, person, what in (((A,), True, "a row held with its pinned one"), ((), False, "a finding about a release")):
        b = Bench(tmp, "speed-time-" + ("paired" if person else "beside"))
        dirs = sitting(b.top, "2026-11-01", rows=(A, B), speeds={(A, NEW): 100.0}, cut=cut)
        app = os.path.join(b.top, dirs[1], "app-path-android")
        path = next(os.path.join(app, f) for f in sorted(os.listdir(app)) if "_fake_ma_" in f and "__beside" in f and f.endswith(".json"))
        with open(path) as fh:
            rec = json.load(fh)
        rec["conditions"]["elapsedSeconds"] = 0.1
        write(path, json.dumps(rec))
        b.post(dirs)
        listed, _ = night_report.held_list(datetime.datetime.now(), b.top)
        ok(len(listed) == 1 and listed[0]["person"] == person and "take 3.9 s, but the whole run took 0.1 s" in listed[0]["why"],
           f"the morning gives both times of a speed-time hold: {what}")


def whole_cases(tmp):
    speed_time_case(tmp)
    print("--- the post: a whole sitting that is held, and what lets it go")
    b = Bench(tmp, "whole")
    b.post(sitting(b.top, "2026-11-01"))
    w2 = sitting(b.top, "2026-11-08", {A: 60.0, B: 60.0, C: 60.0})
    code, out = b.post(w2)
    ok(code == 1 and b.held()[-1]["kind"] == "sitting" and "3 rows of litert-lm-cpu" in b.ledger()[-1]["note"]
       and os.path.exists(os.path.join(b.top, w2[1], "REVIEW.md")), f"three rows of one build down: held whole, remembered (exit {code})")
    n = len(b.ledger())
    w3 = sitting(b.top, "2026-11-09", tag="b")
    session_path = os.path.join(b.top, w3[1], "SESSION.json")
    doc = json.load(open(session_path))
    write(session_path, json.dumps(dict(doc, cells="matrices/other.cells")))
    write(os.path.join(b.top, "matrices", "other.cells"), cells_text())
    code, out = b.post(w3)
    ok(code == 0 and len(b.ledger()) == n + 1 and b.held()[-1]["status"] == "person", "the next post looks at it again: still held, no second ledger line")
    other = os.path.join(tmp, "whole-other")
    sh(tmp, "git", "clone", "-q", "-b", "main", b.remote, other)
    for k, v in (("user.email", "o@example.com"), ("user.name", "o"), ("commit.gpgsign", "false")):
        sh(other, "git", "config", k, v)
    with open(os.path.join(other, "ops", "session-check", "allow-list.tsv"), "a") as fh:
        fh.write("prefill-drop\t2026-11-08-*\t*\t0123abcd\ta made-up reason\n")
    commit_paths(other, "allow", "ops")
    w4 = sitting(b.top, "2026-11-10", tag="b2")
    doc = json.load(open(os.path.join(b.top, w4[1], "SESSION.json")))
    write(os.path.join(b.top, w4[1], "SESSION.json"), json.dumps(dict(doc, cells="matrices/other.cells")))
    code, out = b.post(w4)
    ok(b.held()[-1]["status"] == "out" and b.numbers(A).count(("2026-11-08", 60.0)) == 1 and "goes out now" in b.ledger()[-1]["note"],
       f"a line pushed by another checkout lets it out at the next post, with its own ledger line ({b.held()[-1]['status']})")

    b = Bench(tmp, "once")
    b.post(sitting(b.top, "2026-11-01"))
    b.post(sitting(b.top, "2026-11-08", {A: 60.0, B: 60.0, C: 60.0}))
    import dashboard_post as dp
    moves, real = [], dp.fast_forward
    try:
        dp.fast_forward = lambda *a, **k: moves.append(a) or real(*a, **k)
        with open(os.path.join(b.top, "ops", "session-check", "allow-list.tsv"), "a") as fh:
            fh.write("prefill-drop\t2026-11-08-*\t*\t0123abcd\ta made-up reason\n")
        commit_paths(b.top, "allow", "ops")
        later = sitting(b.top, "2026-11-10", tag="b", cells="matrices/other.cells")       # another list: it does not replace the held one
        write(os.path.join(b.top, "matrices", "other.cells"), cells_text())
        code, out = b.word(*[os.path.join(b.top, d) for d in later])
    finally:
        dp.fast_forward = real
    ok(code == 0 and b.held()[-1]["status"] == "out" and len(moves) == 1,
       f"the second look at an older sitting lets it out and does not move the checkout again (exit {code}, {len(moves)} moves)")

    b = Bench(tmp, "since")
    b.post(sitting(b.top, "2026-11-01"))
    w2 = sitting(b.top, "2026-11-08", {A: 60.0, B: 60.0, C: 60.0})
    b.post(w2)
    code, out = b.post(sitting(b.top, "2026-11-09"))
    e = b.held()[-1]
    with open(os.path.join(b.top, "ops", "session-check", "allow-list.tsv"), "a") as fh:
        fh.write("prefill-drop\t2026-11-*\t*\t0123abcd\ta wide line for another day\n")
    commit_paths(b.top, "allow", "ops")
    b.post(sitting(b.top, "2026-11-10"))
    ok(e["status"] == "back" and "measured again in 2026-11-09" in e["ended_why"] and ("2026-11-08", 60.0) not in b.numbers(A),
       f"measured again since over the same rows: set aside, a wide line weeks later cannot let it out ({e['status']})")

    print("--- the post: a row that waits for a person, and the allow-list line that ends it")
    b = Bench(tmp, "line")
    b.post(sitting(b.top, "2026-11-01"))
    b.post(sitting(b.top, "2026-11-08", {A: 60.0}))
    b.post(sitting(b.top, "2026-11-15", {A: 40.0}))
    e = b.held()
    ok(len(e) == 1 and e[0]["status"] == "person" and len(e[0]["sittings"]) == 2 and b.numbers(A) == [("2026-11-01", 100.0)],
       "low twice at two speeds: one entry with both readings, a person's")
    n = len(b.ledger())
    b.post(sitting(b.top, "2026-11-16", tag="x", rows=(D,)))
    ok(len(b.ledger()) == n + 1 and len(b.held()) == 1, "a later post without news about it: nothing is said again")
    with open(os.path.join(b.top, "ops", "session-check", "allow-list.tsv"), "a") as fh:
        fh.write("prefill-drop\t2026-11-15-*\t*\t0123abcd\ta made-up reason\n")
    commit_paths(b.top, "allow", "ops")
    b.post(sitting(b.top, "2026-11-17", tag="x", rows=(D,)))
    got = {x["sittings"][0]["dir"][:10]: x["status"] for x in b.held()}
    ok(b.numbers(A) == [("2026-11-01", 100.0), ("2026-11-15", 40.0)] and got == {"2026-11-08": "person", "2026-11-15": "out"}
       and "goes out now" in b.ledger()[-1]["note"] and [x["id"] for x in held.listing(b.top)] == ["2026-11-08-s26-litert-lm-cpu-fake-ma-short-chat"],
       f"a line for the second reading lets that one out after the next post; the first, about which nothing was said, stays ({got})")
    b.post(sitting(b.top, "2026-11-18", tag="y", rows=(D,), missing=(D,)))
    x = held.listing(b.top)[-1]
    held.save(b.top, [dict(e, status="person") for e in b.held()])
    x = held.listing(b.top)[-1]
    ok("--keep-back" in x["step"] and "--let-out" not in x["step"] and b.word("--let-out", x["id"], "--why", "w")[0] == 2,
       "a row without any reading: only to be closed, there is nothing to let out")


def look_cases(tmp):
    print("--- the post: main's allow-list counts from its push on")
    b = Bench(tmp, "allow")
    b.post(sitting(b.top, "2026-11-01"))
    other = os.path.join(tmp, "allow-other")
    sh(tmp, "git", "clone", "-q", "-b", "main", b.remote, other)
    for k, v in (("user.email", "o@example.com"), ("user.name", "o"), ("commit.gpgsign", "false")):
        sh(other, "git", "config", k, v)

    def push_line(glob):
        sh(other, "git", "pull", "-q", "--ff-only")
        with open(os.path.join(other, "ops", "session-check", "allow-list.tsv"), "a") as fh:
            fh.write(f"prefill-drop\t{glob}\t*\t0123abcd\tthe row's real speed\n")
        commit_paths(other, "allow", "ops")
    push_line("2026-11-08-*")
    code, out = b.post(sitting(b.top, "2026-11-08", {A: 60.0}), on=False)
    ok(code == 0 and b.numbers(A)[-1] == ("2026-11-08", 60.0), f"a line on main the checkout had not taken yet: read before the check (exit {code})")
    push_line("2026-11-09-*")
    write(os.path.join(b.top, "own.txt"), "x\n")
    sh(b.top, "git", "add", "own.txt")
    sh(b.top, "git", "commit", "-q", "-m", "a local commit: no fast-forward")
    code, out = b.post(sitting(b.top, "2026-11-09", {B: 60.0}), on=False)
    ok("allow-list: read from origin/main" in out and any("2026-11-09" in x for x in b.tree()), "the checkout cannot be moved: main's lines are read all the same")

    print("--- the post: an older row goes out behind it, and nobody looks for a drop there")
    from unittest import mock
    import dashboard_post as dp
    whole = Bench(tmp, "unseen")
    first = sitting(whole.top, "2026-11-01")
    whole.post(first)
    whole.post(sitting(whole.top, "2026-11-08", {A: 60.0}))
    with open(os.path.join(whole.top, "ops", "session-check", "allow-list.tsv"), "a") as fh:
        fh.write("prefill-drop\t2026-11-08-*\t*\t0123abcd\tthe row's real speed\n")
    commit_paths(whole.top, "a line", "ops")
    sh(whole.top, "git", "push", "-q", "origin", "HEAD:main")
    b, c = whole.twin(tmp, "unseen-check"), whole.twin(tmp, "unseen-cut")
    with mock.patch.dict(os.environ, FAKE_RED="broken"):
        code, out = b.post(first)
    own, older = b.ledger()[-2:]
    ok(code == dp.UNSEEN and not own["bench_commit"] and older["bench_commit"] == b.head() and "goes out now" in older["note"] and "red: error" in older["note"]
       and f"{dp.NO_DROPS}: regression_watch.py exit 1" in out.strip().splitlines()[-1], f"its check ends with an error: the post's exit says it, though its own sitting was there before (exit {code}: {older['note'][-160:]})")
    with mock.patch.object(dp, "push_bench", side_effect=OSError("disk full")):
        code, out = c.word(*[os.path.join(c.top, d) for d in first])
    older = c.ledger()[-1]
    ok(code == dp.UNSEEN and older["bench_commit"] == c.head() and older["dirs"].startswith("2026-11-08-"),
       f"it breaks off behind its commit: the ledger has its line all the same, and the next post looks into it (exit {code}: {older})")

    d, days = Bench(tmp, "unseen-behind"), ("2026-11-08", "2026-11-15", "2026-11-22")
    d.post(sitting(d.top, "2026-11-01"))
    early, late, after = (sitting(d.top, day) for day in days)
    with mock.patch.dict(os.environ, FAKE_RED="broken"):
        d.post(early)
    with mock.patch.object(dp, "publish", side_effect=OSError("disk full")):
        code, out = d.word(*[os.path.join(d.top, x) for x in late])
    note, last = d.ledger()[-1]["note"], out.strip().splitlines()[-1]
    ok(code == 1 and dp.NO_DROPS not in last and note.endswith("; error: OSError: disk full") and note.count("red: ") == 2 and note.count("earlier posts, red: ") == 1
       and "red: error" not in note and not dp.unanswered(d.top),
       f"a step behind the check breaks off: what the check answered stays written, for the posts before it too (exit {code}: {note[-300:]})")
    d.post(after)
    ok("earlier posts" not in d.ledger()[-1]["note"] and "red: " in d.ledger()[-1]["note"], f"and the next post asks for its own sitting alone ({d.ledger()[-1]['note'][-200:]})")

    print("--- the post: the last look, and a state that does not read")
    import dashboard_post as dp
    t = os.path.join(tmp, "leak")
    write(os.path.join(t, "results", "summary", "device-runs.csv"), "source,campaign,runtime,model_id,task\n"
          "results/raw/c1/x.json,results/raw/c1,litert-lm-cpu,fake/ma,short-chat\nresults/raw/c1/y.json,results/raw/c1,litert-lm-cpu,fake/mb,short-chat\n")
    ok(len(dp.held_in_summary(t, "", {"c1": (set(), {A})})) == 1 and len(dp.held_in_summary(t, "", {"c1": ({"results/raw/c1/y.json"}, {})})) == 1
       and dp.held_in_summary(t, "", {"c2": (set(), {A})}) == []
       and dp.held_in_summary(t, "source\nresults/raw/c1/x.json\n", {"c1": (set(), {A})}) == [],
       "a held row found in the rebuilt summary is named, by its file or by its row; HEAD's own rows are not")
    b = Bench(tmp, "looks")
    b.post(sitting(b.top, "2026-11-01"))
    w2, sha, real = sitting(b.top, "2026-11-08", {A: 60.0}), b.head(), held.held_files
    try:
        held.held_files = lambda *a: []         # as if the rule that finds a row's files missed them all
        code, out = b.word(*[os.path.join(b.top, d) for d in w2])
    finally:
        held.held_files = real
    ok(code == 1 and b.head() == sha and "a row that stays back is in the rebuilt summary" in b.ledger()[-1]["note"],
       f"a held row still in the rebuilt summary: nothing is committed (exit {code})")
    hook = os.path.join(b.top, ".git", "hooks", "commit-msg")
    write(hook, "#!/bin/sh\nexit 1\n")
    os.chmod(hook, 0o755)
    write(held.state_path(b.top), json.dumps({"held": []}))
    code, out = b.post(w2)
    ok(code == 1 and b.head() == sha and [(e["kind"], e["status"]) for e in b.held()] == [("sitting", "person")]
       and not os.path.exists(os.path.join(b.top, w2[1], held.WITHHELD)) and b.counted(w2[1]) == (8, 8, None),
       f"git refuses the commit: the sitting is held whole, no row, no name and no number is left behind (exit {code}; {[e['kind'] for e in b.held()]}; {b.counted(w2[1])})")
    refused = b.twin(tmp, "refused")
    refused.post(sitting(refused.top, "2026-11-09"))
    ok([e["status"] for e in refused.held()] == ["person", "person"] and os.path.exists(os.path.join(refused.top, w2[1], "REVIEW.md")),
       "looked at again and refused again: its REVIEW.md is still there")
    os.remove(hook)
    b.post(sitting(b.top, "2026-11-09"))
    ok([(e["kind"], e["status"]) for e in b.held()] == [("sitting", "out"), ("row", "again")]
       and [d for d, _ in b.numbers(B)] == ["2026-11-01", "2026-11-08", "2026-11-09"],
       f"it goes out by itself after the next post, though a later sitting has the same rows, its held row still back ({[(e['kind'], e['status']) for e in b.held()]})")
    b = Bench(tmp, "state")
    b.post(sitting(b.top, "2026-11-01"))
    write(held.state_path(b.top), "{ not json")
    sha = b.head()
    code, out = b.post(sitting(b.top, "2026-11-08"))
    ok(code == 1 and b.head() == sha and "JSONDecodeError" in b.ledger()[-1]["note"], f"the state does not read: nothing is committed (exit {code})")

    b = Bench(tmp, "flags")
    mark = dp.looked_mark(b.top, {})
    with open(os.path.join(b.top, "scripts", "run_flags.py"), "a") as fh:
        fh.write("# a line for a new flag\n")
    commit_paths(b.top, "a flag's line", "scripts")
    ok(dp.looked_mark(b.top, {}) != mark and "unknown-flag" in dp.WAITS,
       "a sitting that an unknown run flag holds is looked at again once the flag has its line, and a later one does not replace it")

    print("--- the post: a second anchor row without records is a missing row, not the sitting")
    b = Bench(tmp, "anchor")
    b.post(sitting(b.top, "2026-11-01"))
    code, out = b.post(sitting(b.top, "2026-11-08", anchor_fails="FAIL litert-lm fake/other short-chat rc=1"))
    ok(code == 0 and b.numbers(A)[-1][0] == "2026-11-08" and b.held()[-1]["group"] == ["litert-lm", "fake/other", "short-chat"], f"the payload goes out, the row is named (exit {code})")
    code, out = b.post(sitting(b.top, "2026-11-09", anchor_fails="FAIL llama.cpp fake/anchor/Q4 short-chat rc=1"))
    ok(code == 1 and b.held()[-1]["kind"] == "sitting", f"the row the admission rests on: held whole (exit {code})")
    line = "FAIL llama.cpp fake/anchor/Q4 short-chat rc=1"
    for name, kw in (("lost", {}), ("lost-text", dict(text=[A])), ("lost-off", {}), ("lost-off-clean", dict(speeds={}))):
        c = b.twin(tmp, "whole-anchor-" + name)
        w = sitting(c.top, "2026-11-10", **{"speeds": {B: 60.0}, "anchor_fails": line, "anchor_n": 2, **kw})
        code, out = c.post(w, on="off" not in name)
        note, there = [x["note"] for x in c.ledger() if x["dirs"].startswith("2026-11-10")][0], {r for r in ALL if "2026-11-10" in {d for d, _ in c.numbers(r)}}
        kept = {B} | set(kw.get("text", ()))
        if "off" in name:
            ok(code == 1 and not there, f"the same with the switch off{', nothing else found' * ('clean' in name)}: held whole, as before (exit {code})")
        else:
            ok(code == 0 and there == set(ALL) - kept and "admitted on the 2 others" in note and any("anchor" in f and "2026-11-10" in f for f in c.tree()),
               f"it lost one launch and the job admitted the run on the two others: only the rows with a finding of their own stay ({sorted(set(ALL) - there)}, {note[:150]})")

    print("--- the post: a slower release, and a throttled phone")
    clean = Bench(tmp, "slower")
    clean.post(sitting(clean.top, "2026-11-01"))
    on_main = lambda b, tag="": {r for r in ALL for d, _ in b.numbers(r, tag) if d == "2026-11-08"}  # noqa: E731
    for on in (False, True):
        b = clean.twin(tmp, f"slower-{on}")
        code, out = b.post(sitting(b.top, "2026-11-08", {(A, NEW): 60.0, (B, NEW): 100.0}), on=on)
        ok(code == 0 and on_main(b) == set(ALL) and on_main(b, NEW) == {A, B} and b.numbers(A, NEW) == [("2026-11-08", 60.0)]
           and not held.listing(b.top) and b.named("results/raw/2026-11-08-dashboard-v1-s26-android") is None,
           f"the release really is slower, the switch {'on' if on else 'off'}: a note, every row goes out, nothing is held (exit {code})")
        ok(b.held() == [], "the pinned row reads as always: nothing asks for another night")
    b = clean.twin(tmp, "slower-repeat")
    code, out = b.post(sitting(b.top, "2026-11-08", {A: 93.0, (A, NEW): 60.0}))
    e = b.held()
    ok(code == 0 and on_main(b, NEW) == {A} and [x["kind"] for x in e] == ["release"] and e[0]["rows"] == ["android litert-lm fake/ma short-chat backend=cpu",
                                                                  f"android litert-lm fake/ma short-chat backend=cpu beside={NEW} engine-build={NEW}"],
       f"the pinned row was a little down as well: both go out, and with the switch on the pair is planned once more ({[x['kind'] for x in e]})")
    code, out = b.post(sitting(b.top, "2026-11-09", {(A, NEW): 61.0}))
    ok(code == 0 and [x["status"] for x in b.held()] == ["out"], "seen in a second sitting: done, not planned a third time")
    for on in (False, True):
        b = clean.twin(tmp, f"warm-{on}")
        code, out = b.post(sitting(b.top, "2026-11-08", {A: 76.0, (A, NEW): 72.0, (B, NEW): 100.0}), on=on)
        ok(code == 0 and on_main(b) == set(ALL) and on_main(b, NEW) == {B} and [(x["group"][3:], x["status"]) for x in b.held()] == [([NEW], "again")],
           f"the phone is a quarter down on one pair, the switch {'on' if on else 'off'}: the release's row is held, every other row goes out (exit {code})")
    hot = {A: 60.0, (A, NEW): 57.0, (B, NEW): 100.0}
    b = clean.twin(tmp, "hot")
    dirs = sitting(b.top, "2026-11-08", hot)
    code, out = b.post(dirs, on=False)
    ok(code == 1 and not on_main(b), f"two fifths down, the pinned row too, the switch off: the sitting is held whole (exit {code})")
    code, out = b.post(dirs)
    ok(code == 0 and on_main(b) == set(ALL) - {A} and on_main(b, NEW) == {B} and [x["status"] for x in b.held()] == ["again"],
       f"the switch on: that pair is held, every other row goes out (exit {code}, {[x['status'] for x in b.held()]})")
    b = clean.twin(tmp, "hot-all")
    code, out = b.post(sitting(b.top, "2026-11-08", {**{r: 60.0 for r in ALL}, (A, NEW): 57.0}))
    ok(code == 1 and not on_main(b) and [x["kind"] for x in b.held()] == ["sitting"], f"every row two fifths down: the phone, held whole (exit {code})")


# ---------------------------------------------------------------- a release beside the pinned one, the switch off

def beside_cases(tmp):
    print("--- a sick release beside the pinned one, the switch off")
    new = [(r, NEW) for r in ALL]
    fine = {k: 100.0 for k in new}
    line = lambda r, rc=1: f"{' '.join(r)} beside={NEW} context-tokens=default file=auto rc={rc}"
    cpu = [(r, NEW) for r in (A, B, C, D)]
    crash = dict(speeds=fine, text=cpu, exits={k: 139 for k in cpu}, failures=[line(r) for r, _ in cpu for _ in range(3)])

    def rows_of(b, tag=""):
        return {r for r in ALL for d, _ in b.numbers(r, tag) if d == b.day}

    clean = Bench(tmp, "clean")
    ok(clean.post(sitting(clean.top, "2026-11-01"), on=False)[0] == 0, "a clean sitting on main, which every case below begins with")

    def post(name, day="2026-11-08", on=False, **kw):
        b = clean.twin(tmp, name) if isinstance(name, str) else name
        b.day = day
        b.dirs = sitting(b.top, day, **kw)
        b.code, b.out = b.post(b.dirs, on=on)
        b.note = b.ledger()[-1]["note"]
        return b

    b = post("crash", **crash)
    ok(b.code == 0 and rows_of(b) == set(ALL) and not rows_of(b, NEW), f"it crashes: every pinned row on main, none of the release (exit {b.code})")
    ok(f"beside {NEW}: 7 lines held, exit 139" in b.note, f"the ledger names it, the count and the code ({b.note[:200]})")
    ok(f"held back: beside {NEW} (7 lines, exit 139)" in b.message() and len(b.named(b.dirs[1]) or []) == 7, "so do the message and WITHHELD.txt")
    review = os.path.join(b.top, b.dirs[1], "REVIEW.md")
    text = open(review).read() if os.path.exists(review) else ""
    ok("rows held back" in text and "rc=1" in text and "text-fail" in text and not os.path.exists(os.path.join(b.top, b.dirs[0], "REVIEW.md"))
       and not any("REVIEW" in f for f in b.tree()), "the findings lie in the dir's REVIEW.md, not in the commit")
    ok(len([f for f in os.listdir(os.path.join(b.top, b.dirs[1], "app-path-android")) if "__beside" in f]) == 42, "the release's 42 files are on disk")
    ok({e["status"] for e in b.held()} == {"back"} and not held.listing(b.top) and not held.again_rows(b.top), "nothing waits for a decision and nothing is measured out of turn")
    sha = b.head()
    code, out = b.post(b.dirs, on=False)
    ok(code == 0 and b.head() == sha and len(b.held()) == 7 and os.path.exists(review), "the same dirs again: nothing new")
    post(b, "2026-11-09", speeds=fine)
    ok(b.code == 0 and rows_of(b, NEW) == set(ALL) and b.numbers(A, NEW) == [("2026-11-09", 100.0)], "the next run is sound: its rows go in, the sick ones stay out")

    b = post("dead", speeds=fine, dead=cpu, exits={k: 134 for k in cpu}, failures=crash["failures"])
    ok(b.code == 0 and rows_of(b) == set(ALL) and not rows_of(b, NEW) and f"beside {NEW}: 7 lines held, exit 134" in b.note,
       f"its launches die and leave no speed and no reply: the same ({b.note[:120]})")
    b = post("exit1", runner_exit=1, **crash)
    ok(b.code == 0 and rows_of(b) == set(ALL) and not rows_of(b, NEW), f"the runner ended with 1 for the release's launches alone: the same ({b.note[:120]})")
    for name, why, kw in (("exit1-short", "a pinned row lacks a launch", dict(runner_exit=1, short=[(B, "")])),
                          ("exit1-stop", "the runner left a stop note", dict(runner_exit=1, notes=["SITTING_STOP.txt"])),
                          ("exit2", "another code", dict(runner_exit=2)),
                          ("exit1-cut", "the session did not end by itself", dict(runner_exit=1, verdict="TIMEOUT"))):
        kw = {**crash, **kw}
        kw["short"] = [k for k in kw.get("short", ())] and [B]
        b = post(name, **kw)
        ok(b.code == 1 and not rows_of(b) and not b.held(), f"{why}: held whole, as before (exit {b.code})")
    b = post("mixed", **dict(crash, failures=crash["failures"] + [" ".join(A) + " rc=1"]))
    ok(b.code == 1 and not rows_of(b) and "held_rows (off)" in b.note, "a pinned row failed too: held whole while the switch is off")
    b = post("bare", **dict(crash, left=[f"CELL_LEFT_OUT {' '.join(A)} cause=crashed"]))
    ok(b.code == 1 and not rows_of(b), "a line left out that names no release: held whole")

    b = post("nonsense", speeds=fine, text=cpu, failures=[line(r) for r, _ in cpu])
    ok(b.code == 0 and rows_of(b) == set(ALL) and not rows_of(b, NEW)
       and f"beside {NEW}: 7 lines held, a run failed and the reply failed the text check" in b.note, f"it answers nonsense: the same, in its words ({b.note[:160]})")
    b = post("one", speeds=fine, text=[(A, NEW)], failures=[line(A)])
    ok(b.code == 0 and rows_of(b) == set(ALL) and rows_of(b, NEW) == set(ALL) - {A} and f"beside {NEW}: 1 line held, " in b.note
       and [e["status"] for e in b.held()] == ["person"], "one model fails alone: its row stays, the release's others go in")
    c = post("cut", speeds=fine, cut=[(A, NEW)])
    ok(c.code == 0 and rows_of(c) == set(ALL) and rows_of(c, NEW) == set(ALL) - {A} and f"beside {NEW}: 1 line held, {held.WORDS['reply-count']}" in c.note
       and [e["status"] for e in c.held()] == ["person"], f"a reply of the release is far shorter than its count: its row stays, every pinned row goes in (exit {c.code}: {c.note[:200]})")
    c = post("cut-and-crash", **dict(crash, cut=cpu))
    ok(c.code == 0 and rows_of(c) == set(ALL) and not rows_of(c, NEW), f"it crashes with its replies cut: every pinned row on main, none of the release (exit {c.code})")
    c = post("cut-pinned", speeds=fine, cut=[A])
    ok(c.code == 1 and not rows_of(c) and "reply-count" in c.note, "a pinned row's reply is: held whole while the switch is off")
    import night_report
    sheet = lambda b, days=0: night_report.held_list(datetime.datetime.now() + datetime.timedelta(days=days), b.top)[0]  # noqa: E731
    got = [sheet(b), sheet(b, 1), sheet(b, 20)]
    skipped = night_report.held_list(datetime.datetime.now() + datetime.timedelta(days=2), b.top, datetime.datetime.now() - datetime.timedelta(hours=1))[0]
    ok(skipped == got[0], f"after a morning without a sheet the next one says it ({skipped})")
    ok([[x["person"] for x in xs] for xs in got] == [[False], [], []] and " ".join(A) in got[0][0]["what"] and NEW in got[0][0]["what"]
       and got[0][0]["next"] == f"a finding about {NEW}: it stays out, nobody is asked", f"the morning check says it once, with the model, and calls nobody ({got})")

    more = f" launches=1 build={NEW}", f" since=2026-11-01 launches=0 build={NEW}-pregpu", f" limit=300 launches=1 build={NEW} regime=warm"
    left = [f"CELL_LEFT_OUT {' '.join(r)} beside={NEW} cause=crashed exit=139{more[i % 3]}" for i, r in enumerate(ALL)]
    three = [(r, NEW) for r in (A, B, C)]
    gone = [(r, NEW) for r in (D, G1, G2, G3)]
    b = post("left", speeds=fine, text=three, failures=[line(r) for r, _ in three], left=left, missing=gone)
    ok(b.code == 0 and rows_of(b) == set(ALL) and not rows_of(b, NEW) and f"beside {NEW}: 7 lines held, 4 of them not run, exit 139" in b.note
       and len(b.named(b.dirs[1])) == 3, f"left out after three crashes: its rows without a record are not missing ones ({b.note[:80]})")
    got = [sheet(b), sheet(b, 1)]
    ok(len(got[0]) == 1 and "7 lines" in got[0][0]["what"] and "exit 139" in got[0][0]["why"] and not got[0][0]["person"] and not got[1] and not held.listing(b.top),
       f"a release that failed as a whole: one line in the sheet of that morning ({got})")
    b = post("left-sound", speeds=fine, left=left[:1])
    ok(b.code == 0 and rows_of(b) == set(ALL) and not rows_of(b, NEW), "left out part way with sound records: all of the release stays out")
    b = post("left-two", speeds={(A, NEW): 100.0, (B, NEW): 100.0}, left=left[:1])
    ok(b.code == 0 and rows_of(b) == set(ALL) and not rows_of(b, NEW) and [e["status"] for e in b.held()] == ["back"] * 2 and not held.listing(b.top),
       f"a release of two rows, one left out: the release is down all the same, nothing waits for a decision ({[e['status'] for e in b.held()]})")
    b = post("never", speeds=fine, missing=new, left=[ln.replace("crashed exit=139", "not-on-the-phone") for ln in left])
    ok(b.code == 0 and rows_of(b) == set(ALL) and not b.held() and "beside" not in b.note, "never on the phone: a note of the checker, nothing is held")
    b = post("left-and-missing", speeds=fine, missing=[*new, D], left=[ln.replace("crashed exit=139", "not-on-the-phone") for ln in left])
    ok(b.code == 1 and not rows_of(b), "a pinned row is missing beside them: it is not hidden")

    b = post("asked", speeds=fine, prompt={(A, NEW): 23})
    first = b.held()
    ok(b.code == 0 and rows_of(b, NEW) == set(ALL) - {A} and [e["status"] for e in first] == ["person"] and len(held.listing(b.top)) == 1,
       f"another prompt length on one row of the release: that row ({[(e['rules'], e['status']) for e in first]})")
    x = held.listing(b.top, datetime.datetime.now() + datetime.timedelta(days=20))[0]
    ok(x["finding"] == NEW and not x["person"] and f"--let-out {first[0]['id']} --why" in x["step"] and f"--keep-back {first[0]['id']} --why" in x["step"],
       f"--held names it as long as it is open, with both commands ({x})")
    c = post("asked-pinned", on=True, speeds=fine, prompt={A: 23})
    rows = sheet(c)
    ok([(x["person"], x["kind"]) for x in rows] == [(True, "row")] and f"--let-out {rows[0]['id']} --why" in rows[0]["step"]
       and f"--keep-back {rows[0]['id']} --why" in rows[0]["then"], f"the same on a pinned row is a person's: the morning check reads it with both commands ({rows})")
    with open(os.path.join(b.top, "ops", "session-check", "allow-list.tsv"), "a") as fh:
        fh.write("prompt-newtag\t2026-11-08-*\t*\t0123abcd\tthe release's template\nprompt-tokens\t2026-11-08-*\t*\t0123abcd\tthe release's template\n")
    commit_paths(b.top, "a line", "ops")
    sh(b.top, "git", "push", "-q", "origin", "HEAD:main")
    b.post(sitting(b.top, "2026-11-09", speeds=fine), on=False)
    ok([e["status"] for e in b.held()] == ["out"] and (b.day, 100.0) in b.numbers(A, NEW), "a line on main lets it out at the next post, the switch still off")
    b = post("waits", speeds={**fine, (A, NEW): 100.0}, failures=[line(A)])
    ok([(e["status"], e.get("rerun")) for e in b.held()] == [("again", False)] and not held.again_rows(b.top), "a lost run of the release: not measured out of turn while the switch is off")
    post(b, "2026-11-09", speeds=fine)
    ok([e["status"] for e in b.held()] == ["back"] and rows_of(b, NEW) == set(ALL), "its next weekly run decides it")
    b = post("two-speeds", speeds={**fine, (A, NEW): 40.0})
    held.save(b.top, [dict(e, since="2026-11-08 05:00:00") for e in b.held()])
    post(b, "2026-11-09", speeds={**fine, (A, NEW): 20.0})
    got = sheet(b)
    ok([e["status"] for e in b.held()] == ["person"] and len(got) == 1 and "reads another speed" in b.held()[0]["why"] and not got[0]["person"],
       f"slow twice at two speeds: the sheet after the second run says it, days after the first ({[e['status'] for e in b.held()]}, {got})")
    b = post("waits-sick", speeds=fine, failures=[line(A)])
    post(b, "2026-11-09", **crash)
    ok(b.code == 0 and rows_of(b) == set(ALL) and [e["status"] for e in b.held()][0] == "again" and not held.listing(b.top)[0]["person"],
       "a row waits and the release goes down in the next run: that says nothing about the row, which still waits for its next run")

    b = post("both-on", on=True, **dict(crash, speeds={**fine, A: 60.0}))
    st = {tuple(e["group"]): e["status"] for e in b.held()}
    ok(b.code == 0 and rows_of(b) == set(ALL) - {A} and st.get(A) == "again" and st.get((*A, NEW)) == "back",
       f"switch on, a pinned row low beside the sick release: it is measured again, the release's fault is not its own ({st.get(A)}, {st.get((*A, NEW))})")


# ---------------------------------------------------------------- the job's side

def again_cases(tmp):
    print("--- the job: held rows are measured again and keep the week open")
    import dashboard_job as job
    top = os.path.join(tmp, "job")
    now = datetime.datetime.now()
    row = lambda x, n=1, **k: {"id": x, "kind": "row", "status": "again", "platform": "android", "device": "s26", "group": ["a", f"f/{x}", "t"],
                              "sittings": [{"dir": "c1", "files": [], "readings": [], "details": []}], "why": "w",
                              "campaign": "results/raw/c1", "cells_file": CELLS, "rows": [f"{x}{i}" for i in range(n)],
                              "since": held.now_text(now), **k}
    write(os.path.join(top, CELLS), "a0\na1\nb0  # a comment\nb1\nc0\nd0\n")
    got = lambda *e: (held.save(top, list(e)), held.again_rows(top))[1]
    for rule in ("launches-apart", "cell-moved"):
        d = made("phone", {A: 60, (*A, NEW): 70, B: 80}, platform="iphone")
        for c, text in zip(d.cells, ("a0", "a1", "b0")):
            c["text"] = text
        p = held.plan([{"name": d.name, "findings": [finding(rule, d, A)]}], {d.name: d})
        due = got(*(held.row_entry(r, {d.name: d}, sum, counted=bool) for r in p.rows))
        ok(due == {"results/raw/phone": {"rows": ["a0", "a1"], "catalog": None}}, f"{rule} asks for the pair again")
    ok(got(row("a"), row("b")) == {"results/raw/c1": {"rows": ["a0", "b0"], "catalog": None}}, "two held rows of one sitting")
    ok(got(row("a", 2), row("b", 2), row("c"))["results/raw/c1"]["rows"] == ["a0", "a1", "c0"], "three rows a device at most, a pair never split")
    ok(got(row("a", device="x"), row("b", device="y", campaign="results/raw/c2")).keys() == {"results/raw/c1", "results/raw/c2"}, "the limit is a device's own")
    ok(not got(row("a", since="2026-01-01 00:00:00")), "one that waited too long is not measured by itself any more")
    ok(not got(row("a", platform="mac")) and not got(row("a", status="person")) and not got(row("a", status="out")), "the Mac, a person's row, a row that is out: none")
    ok(not got(row("zz")), "a row that has left its cells file is not measured")
    earlier = held.now_text(now - datetime.timedelta(days=1))
    ok(got(row("b", kind="release", since=earlier), *[row(x) for x in "acd"])["results/raw/c1"]["rows"] == ["a0", "c0", "d0"],
       "a held row comes before a release that is only looked at once more")
    x = held.listing(top)
    ok(all("measured again at the device's next sitting" == y["next"] and not y["step"] for y in x) and len(x) == 3, "the list says so, without a command")
    held.save(top, [row("a", since="2026-01-01 00:00:00")])
    x = held.listing(top)
    ok(x[0]["person"] and "not settled in 14 days" in x[0]["why"], "one that waited too long is a person's")
    write(held.state_path(top), "[]")
    ok(held.again_rows(top) == {}, "a state that does not read stops no sitting")
    old = job.ROOT
    try:
        job.ROOT = top
        held.save(top, [row("a"), row("b", campaign="results/raw/c2"), row("b", device="t", id="t|b")])
        write(os.path.join(top, "results", "raw", "c1", "SESSION.json"), json.dumps({"gate_deferred": [{"row": "a0"}, {"row": "c0"}], "rows_missing": ["b0", "d0"]}))
        gate = job.load_session_gate()
        ok(sorted(gate["results/raw/c1"]["deferred"]) == ["a0", "b0", "c0"] and gate["results/raw/c1"]["missing"] == ["d0"]
           and gate["results/raw/c2"] == {"deferred": ["b0"], "carries": [], "missing": []},
           f"the job reads them beside the deferred rows and those without a number, one row once ({gate})")
        monday = datetime.datetime(2026, 12, 21).astimezone()
        left = job.week_rerun([(monday + datetime.timedelta(hours=1), "results/raw/c1")], {"results/raw/c1": CELLS}, monday, gate)
        ok(sorted(left) == ["a0", "b0", "c0", "d0"], f"and measures each of them once ({left})")
        sessions = [(monday + datetime.timedelta(hours=5), "results/raw/c2")]
        left = job.week_rerun(sessions, {"results/raw/c2": CELLS}, monday, gate)
        ok(left == ["b0"], f"so the device's week is not done while one waits ({left})")
        gate["results/raw/c3"] = {"deferred": [], "carries": ["b0"]}
        sessions.append((monday + datetime.timedelta(hours=9), "results/raw/c3"))
        ok(job.week_rerun(sessions, {"results/raw/c2": CELLS, "results/raw/c3": "logs/r.cells"}, monday, gate) == [], "and is once a sitting took it")
    finally:
        job.ROOT = old


def killed_post(b, dirs, when):
    """A post with the switch on that is killed `when` ("before" or "after") its commit -> its return code."""
    code = ("import os, sys\nsys.path.insert(0, sys.argv.pop(1))\nimport dashboard_post as dp\nreal = dp.commit_index\n"
            "def commit(*a):\n    if sys.argv[-1] == 'after':\n        real(*a)\n    os.kill(os.getpid(), 9)\n"
            "dp.commit_index = commit\ndp.main(sys.argv[1:-1])")
    return subprocess.run([sys.executable, "-c", code, os.path.join(ROOT, "scripts"), *[os.path.join(b.top, d) for d in dirs],
                           "--switch", b.switch[True], when], cwd=b.top, capture_output=True, text=True).returncode


def allow(b, *lines):
    """Lines for the allow-list, committed."""
    with open(os.path.join(b.top, "ops", "session-check", "allow-list.tsv"), "a") as fh:
        fh.write("".join(f"{x}\t0123abcd\ta made-up reason\n" for x in lines))
    commit_paths(b.top, "allow", "ops")


def owed_cases(tmp):
    print("--- the job: a sitting that still owes its post and one that is held are two things")
    from unittest import mock
    import dashboard_job as job
    import dashboard_post as dp
    first = Bench(tmp, "owed")
    first.post(sitting(first.top, "2026-11-01"))

    def owes(b, dirs=None):
        """What the job would post again on this checkout; `dirs`: note that their post is to come, first."""
        with (mock.patch.object(job, "ROOT", b.top), mock.patch.object(job, "SWITCH", b.switch[True]),
              mock.patch.object(job, "LOG_DIR", os.path.join(b.top, "logs", "dashboard-job"))):
            if dirs:
                job.owe_post("s26", argparse.Namespace(dry_run=False), job.EXIT_OK, dirs)
            return [o["dirs"] for o in job.owed_posts("s26")]

    b = first.twin(tmp, "owed-killed")
    w2, sha = sitting(b.top, "2026-11-08", {A: 60.0}), b.head()
    noted = owes(b, w2)
    rc = killed_post(b, w2, "before")
    ok(rc == -9 and b.head() == sha and [(e["kind"], e["status"]) for e in b.held()] == [("row", "again")] and noted == owes(b) == [w2],
       f"a post that is killed before its commit has named the row it keeps back, and the sitting still owes its post (rc {rc}, {owes(b)})")
    code, out = b.post(w2)
    ok(code == 0 and owes(b) == [] and b.numbers(A) == [("2026-11-01", 100.0)] and b.numbers(B)[-1] == ("2026-11-08", 100.0)
       and [(e["status"], len(e["sittings"])) for e in b.held()] == [("again", 1)],
       f"posted again: the sound rows go out, the held one is not its own second reading ({[(e['status'], len(e['sittings'])) for e in b.held()]}, {b.numbers(A)})")

    b = first.twin(tmp, "owed-push")
    w2, sha = sitting(b.top, "2026-11-08", {A: 60.0}), b.head()
    noted = owes(b, w2)
    os.rename(b.remote, b.remote + ".away")
    code, out = b.post(w2)
    waits = owes(b)
    os.rename(b.remote + ".away", b.remote)
    ok(noted == waits == [w2] and b.head() != sha and os.path.exists(os.path.join(b.top, w2[1], "REVIEW.md")),
       f"committed without its low row and not pushed: the REVIEW.md that names the row is no person's, its post is still owed (exit {code}, {waits})")
    code, out = b.post(w2)
    ok(code == 0 and owes(b) == [] and remote_main(b.remote) == b.head() and [(e["kind"], e["status"]) for e in b.held()] == [("row", "again")],
       f"posted again it goes out, the row stays held (exit {code}, {owes(b)})")

    for on, kw in ((True, dict(speeds={A: 60.0})), (False, dict(speeds={(A, NEW): 100.0}, text=[(A, NEW)]))):
        for person in (False, True):
            b = first.twin(tmp, f"left-{on}-{person}")
            w2, sha = sitting(b.top, "2026-11-08", **kw), b.head()
            os.rename(b.remote, b.remote + ".away")
            b.post(w2, on=on)
            os.rename(b.remote + ".away", b.remote)
            if person:
                write(os.path.join(b.top, w2[1], "REVIEW.md"), "read the replies first\n")
            went = b.head() != sha and remote_main(b.remote) == sha
            code, out = b.post(sitting(b.top, "2026-11-15", anchor_fails="FAIL llama.cpp fake/anchor/Q4 short-chat rc=1", anchor_n=1), on=on)
            ok(went and code == 1 and remote_main(b.remote) == (sha if person else b.head()) and [e["kind"] for e in b.held()] == ["row", *["sitting"] * on],
               f"a run committed without one row whose push failed, switch {'on' if on else 'off'}: the next post, which is held, "
               + ("leaves it here, a person put a REVIEW.md into it" if person else "sends it, the row stays held"))

    b = first.twin(tmp, "owed-message")
    w2, sha = sitting(b.top, "2026-11-08"), b.head()
    noted = owes(b, w2)
    with mock.patch.object(dp, "commit_message", lambda *a, **k: "one row is faster\n"):
        code, out = b.word(*[os.path.join(b.top, d) for d in w2])
    e = b.held()
    ok(noted == [w2] and code == 1 and b.head() == sha and [(x["kind"], x["status"]) for x in e] == [("sitting", "person")]
       and not os.path.exists(os.path.join(b.top, w2[1], "REVIEW.md")) and owes(b) == [],
       f"a sitting held for its commit message has no REVIEW.md: it is held, and the job does not post it as owed ({owes(b)})")
    code, out = b.word("--keep-back", e[-1]["id"], "--why", "w")
    ok(code == 0 and b.held()[-1]["status"] == "back" and owes(b) == [], f"nor once --keep-back has closed it ({owes(b)})")
    write(held.state_path(b.top), "{ not json")
    ok(owes(b) == [w2], "a state that does not read hides no sitting that owes its post")

    b = first.twin(tmp, "owed-late")
    w2 = sitting(b.top, "2026-11-08")
    owes(b, w2)
    b.post(sitting(b.top, "2026-11-15", {A: 60.0}))
    before = [e["status"] for e in b.held()]
    code, out = b.post(w2)
    ok(code == 0 and before == [e["status"] for e in b.held()] == ["again"] and ("2026-11-08", 100.0) in b.numbers(A) and owes(b) == [],
       f"an older sitting whose post comes late goes in, and its clean reading does not settle the row held since the newer one ({[e['status'] for e in b.held()]})")
    b.post(sitting(b.top, "2026-11-22"))
    ok([e["status"] for e in b.held()] == ["back"], "the next measurement does")


def edge_cases(tmp):
    from unittest import mock
    import dashboard_post as dp
    print("--- the post: two rows whose models have one name under two owners")
    b = Bench(tmp, "owners")
    twins = [("litert-lm-cpu", f"{x}/ma", "short-chat") for x in ("fake", "other")]
    b.post(sitting(b.top, "2026-11-01", rows=(*twins, D)))
    w2, sha = sitting(b.top, "2026-11-08", {twins[0]: 50.0, twins[1]: 40.0}, rows=(*twins, D)), b.head()
    lost = b.twin(tmp, "owners-lost")
    with mock.patch.object(held, "put", lambda entries, entry: entry):
        code, out = lost.word(*[os.path.join(lost.top, d) for d in w2])
    ok(code == 1 and lost.head() == sha, f"a row that has to stay back and is not in the state: nothing is committed (exit {code})")
    code, out = b.post(w2)
    ok(code == 0 and [b.numbers(x) for x in twins] == [[("2026-11-01", 100.0)]] * 2 and b.numbers(D)[-1] == ("2026-11-08", 100.0),
       f"both low: both stay back ({[b.numbers(x) for x in twins]})")
    ok(len({e["id"] for e in b.held()}) == 2 and [x.split(":")[0] for x in b.named(w2[1]) or []] == [" ".join(x) for x in twins]
       and all(" ".join(x) in b.ledger()[-1]["note"] for x in twins), f"and both are named, in the list, the folder and the ledger ({b.named(w2[1])})")

    print("--- the post: a night is judged by the list it ran")
    clean = Bench(tmp, "list")
    clean.post(sitting(clean.top, "2026-11-01", rows=(A, B, C)))

    def list_of(b, day, rows, beside=()):
        """The list as main had it from `day` on."""
        write(os.path.join(b.top, CELLS), cells_text(rows, beside))
        sh(b.top, "git", "add", CELLS)
        when = {f"GIT_{x}_DATE": f"{day}T00:00:00Z" for x in ("AUTHOR", "COMMITTER")}
        subprocess.run(["git", "commit", "-q", "-m", f"the list of {day}"], cwd=b.top, env=dict(os.environ, **when), check=True)
        sh(b.top, "git", "push", "-q", "origin", "main")
    b = clean.twin(tmp, "list-row")
    list_of(b, "2026-11-07", (A, B, C), (A, B))
    code, out = b.post(sitting(b.top, "2026-11-08", {(A, NEW): 100.0, (B, NEW): 100.0}, rows=(A, B, C), text=[(A, NEW)]), on=False)
    ok(code == 0 and b.numbers(B, NEW) == [("2026-11-08", 100.0)] and [e["status"] for e in b.held()] == ["person"], "a release's row waits for a decision, the rest is on main")
    list_of(b, "2026-11-12", (A, B, C))
    code, out = b.post(sitting(b.top, "2026-11-15", rows=(A, B, C)))
    ok(code == 0 and [(e["kind"], e["status"]) for e in b.held()] == [("row", "person")],
       f"the release's lines leave the list, another night is posted: the row waits as before, its night is not held anew ({[(e['kind'], e['status']) for e in b.held()]})")
    code, out = b.word("--let-out", b.held()[0]["id"], "--why", "w")
    ok(code == 0 and b.numbers(A, NEW) == [("2026-11-08", 100.0)] and not held.listing(b.top) and b.ledger()[-1]["note"].startswith("let out by hand: "),
       f"the command that was printed for it lets it out (exit {code}; {b.ledger()[-1]['note'][:160]})")
    b = clean.twin(tmp, "list-whole")
    list_of(b, "2026-11-07", (A, B, C), (A,))
    b.post(sitting(b.top, "2026-11-08", {A: 60.0, B: 60.0, C: 60.0, (A, NEW): 100.0}, rows=(A, B, C)))
    list_of(b, "2026-11-12", (A, B, C))
    allow(b, "prefill-drop\t2026-11-08-*\t*")
    b.post(sitting(b.top, "2026-11-15", rows=(D,), tag="x", cells="matrices/other.cells"))
    ok([(e["kind"], e["status"]) for e in b.held()] == [("sitting", "out")] and ("2026-11-08", 60.0) in b.numbers(A) and b.numbers(A, NEW) == [("2026-11-08", 100.0)],
       f"a night held whole goes out by itself after its line, though the release's lines have left the list ({[(e['kind'], e['status']) for e in b.held()]})")
    b = clean.twin(tmp, "list-late")
    list_of(b, "2026-11-07", (A, B, C))
    w2 = sitting(b.top, "2026-11-08", {(A, NEW): 100.0}, rows=(A, B, C))
    list_of(b, "2026-11-09", (A, B, C), (A,))
    code, out = b.post(w2, on=False)
    ok(code == 0 and b.numbers(A, NEW) == [("2026-11-08", 100.0)], f"a list that was committed after the night began is the one it ran (exit {code})")
    b = clean.twin(tmp, "in-head")
    w2 = sitting(b.top, "2026-11-08", rows=(A, B, C), text=[A])
    b.post(w2)
    write(os.path.join(b.top, w2[1], "FAILURES.txt"), "the runner broke off\n")
    code, out = b.post(w2)
    ok(code == 1 and [(e["kind"], e["status"]) for e in b.held()] == [("row", "person")],
       f"a night whose good rows are on main is posted again and does not pass: it is not held whole beside its row (exit {code}, {[(e['kind'], e['status']) for e in b.held()]})")
    b = clean.twin(tmp, "let-out-fails")
    b.post(sitting(b.top, "2026-11-08", rows=(A, B, C), text=[A]))
    e = b.held()[-1]
    with mock.patch.object(dp, "commit_message", lambda *a, **k: "one row is faster\n"):
        code, out = b.word("--let-out", e["id"], "--why", "w")
    ok(code == 1 and "let out by hand" not in b.ledger()[-1]["note"] and b.ledger()[-1]["note"].startswith("not let out: "), f"nothing went out: the ledger does not say so ({b.ledger()[-1]['note'][:120]})")

    print("--- the post: a second run that gave no number")
    b = clean.twin(tmp, "no-number")
    b.post(sitting(b.top, "2026-11-08", {A: 60.0}, rows=(A, B, C)))
    code, out = b.post(sitting(b.top, "2026-11-15", {A: 58.0}, rows=(A, B, C), capped=(A,)))
    ok(code == 0 and [e["status"] for e in b.held()] == ["again"], f"its CPU clock was held down: the row goes on waiting ({[(e['status'], e.get('ended_why')) for e in b.held()]})")

    print("--- the post: a post killed between its commit and its state, and files that are gone")
    b = clean.twin(tmp, "killed-after")
    w2 = sitting(b.top, "2026-11-08", {A: 60.0}, rows=(A, B, C))
    b.post(w2)
    w3, sha = sitting(b.top, "2026-11-15", {A: 62.0}, rows=(A, B, C)), b.head()
    rc = killed_post(b, w3, "after")
    ok(rc == -9 and b.head() != sha and [e["status"] for e in b.held()] == ["again"], f"the commit holds both readings, the state still says that the row waits (rc {rc})")
    b.post(w3)
    b.post(sitting(b.top, "2026-11-16", rows=(D,), tag="x"))
    ok([e["status"] for e in b.held()] == ["out"] and [v for _, v in b.numbers(A)] == [100.0, 60.0, 62.0] and b.named(w2[1]) is None and b.named(w3[1]) is None,
       f"the next post sees that the data is in: no name is written ({[e['status'] for e in b.held()]}, {b.named(w2[1])}, {b.named(w3[1])})")
    b = clean.twin(tmp, "taken-back")
    w2 = sitting(b.top, "2026-11-08", {A: 60.0}, rows=(A, B, C))
    b.post(w2)
    held.save(b.top, [dict(e, status="out") for e in b.held()])
    code, out = b.post(w2)
    ok(code == 0 and b.numbers(A) == [("2026-11-01", 100.0)] and [e["status"] for e in b.held()] == ["out", "again"],
       f"a row that went in once, and the commit was taken back: posted again, it is held anew (exit {code}, {[e['status'] for e in b.held()]})")
    b = clean.twin(tmp, "gone")
    w2 = sitting(b.top, "2026-11-08", {A: 60.0}, rows=(A, B, C))
    b.post(w2)
    refused = b.twin(tmp, "gone-word")
    for x in (b, refused):
        for f in x.held()[0]["sittings"][0]["files"]:
            os.remove(os.path.join(x.top, f))
    code, out = b.post(sitting(b.top, "2026-11-15", {A: 62.0}, rows=(A, B, C)))
    ok(code == 0 and b.numbers(A) == [("2026-11-01", 100.0), ("2026-11-15", 62.0)] and "in now" not in b.message()
       and b.named(w2[1]) == ["litert-lm-cpu fake/ma short-chat: prompt speed far below its last run"] and [e["status"] for e in b.held()] == ["back"],
       f"the same speed twice, the first files are gone from the disk: the second goes in, the first stays named ({b.message()[-160:].strip()})")
    code, out = refused.word("--let-out", refused.held()[0]["id"], "--why", "w")
    ok(code == 2 and "not on this disk" in refused.ledger()[-1]["note"], f"nor can they be let out by hand (exit {code})")


def wait_cases(tmp):
    from unittest import mock
    import dashboard_post as dp
    first = Bench(tmp, "waiting")
    first.post(sitting(first.top, "2026-11-01"))
    low = {A: 60.0, B: 60.0, C: 60.0}
    other = dict(rows=(D,), tag="x", cells="matrices/other.cells")      # another list: it does not replace a night

    print("--- the second look: which nights, and for how long")
    b = first.twin(tmp, "waits-message")
    w2 = sitting(b.top, "2026-11-08")
    with mock.patch.object(dp, "commit_message", lambda *a, **k: "one row is faster\n"):
        b.word(*[os.path.join(b.top, d) for d in w2])
    write(os.path.join(b.top, "scripts", "dashboard_post.py"), "# the message is written right now\n")
    commit_paths(b.top, "the program", "scripts")
    for on in (True, False):
        x = b.twin(tmp, f"waits-message-{on}")
        x.post(sitting(x.top, "2026-11-09"), on=on)
        ok([e["status"] for e in x.held()] == ["out"] and [d for d, _ in x.numbers(A)] == ["2026-11-01", "2026-11-08", "2026-11-09"],
           f"nothing was wrong with its data: a later run of its list does not replace it, it goes out by itself, the switch {'on' if on else 'off'} again ({[(e['status'], e.get('ended_why')) for e in x.held()]})")
    b = first.twin(tmp, "waits-half")
    w2 = sitting(b.top, "2026-11-08")
    b.post(w2[1:])
    b.post(sitting(b.top, "2026-11-09"))
    before = [e["status"] for e in b.held()]
    code, out = b.post(w2)
    ok(before == ["person"] and code == 0 and "2026-11-08" in [d for d, _ in b.numbers(A)],
       f"posted without its anchor phase: a later run of its list does not replace it either, it goes out with the other half ({before}, exit {code})")
    b = first.twin(tmp, "waits-admitted")
    entry = {"dirs": ["2026-11-08-dashboard-v1-s26-android"], "device": "s26", "cells_file": CELLS, "started": "2026-11-08 02:00:00"}
    seen = []
    for admitted in (False, True):
        session(b.top, "2026-11-09-dashboard-v1-s26-android", "2026-11-09", "payload", cells=CELLS, admitted=admitted)
        commit_paths(b.top, f"admitted {admitted}", "results/raw")
        seen.append(dp.measured_since(b.top, entry))
    ok(seen == [None, "2026-11-09-dashboard-v1-s26-android"], f"only an admitted run replaces a night ({seen})")
    b = first.twin(tmp, "waits-long")
    b.post(sitting(b.top, "2026-11-08", low))
    allow(b, "prefill-drop\t2026-11-08-*\t*")
    for days, want in ((20, "person"), (5, "out")):
        x = b.twin(tmp, f"waits-{days}")
        held.save(x.top, [dict(e, since=held.now_text(datetime.datetime.now() - datetime.timedelta(days=days))) for e in x.held()])
        x.post(sitting(x.top, "2026-11-09", **other))
        ok([e["status"] for e in x.held()] == [want], f"held for {days} days, its line is there: {want} ({[e['status'] for e in x.held()]})")
    x = b.twin(tmp, "waits-by-hand")
    commit_paths(x.top, "by hand", "results/raw/2026-11-08-dashboard-v1-s26-android", "results/raw/2026-11-08-dashboard-v1-s26-anchor-android")
    held.save(x.top, [dict(e, looked={}, since=held.now_text(datetime.datetime.now() - datetime.timedelta(days=20))) for e in x.held()])
    x.post(sitting(x.top, "2026-11-09", **other))
    ok([e["status"] for e in x.held()] == ["out"] and not held.listing(x.top), f"committed by hand: it is not held any more ({[e['status'] for e in x.held()]})")
    x = b.twin(tmp, "waits-by-hand-off")
    commit_paths(x.top, "by hand", "results/raw/2026-11-08-dashboard-v1-s26-android", "results/raw/2026-11-08-dashboard-v1-s26-anchor-android")
    held.save(x.top, [dict(e, looked={}, since=held.now_text(datetime.datetime.now() - datetime.timedelta(days=20))) for e in x.held()])
    code, out = x.post(sitting(x.top, "2026-11-09", {D: 60.0}, **other), on=False)
    ok(code == 1 and [e["status"] for e in x.held()] == ["out"], f"the same when the next run is held itself, the switch off (exit {code}, {[e['status'] for e in x.held()]})")

    print("--- the second look: what it costs")
    b = first.twin(tmp, "waits-cost")
    b.post(sitting(b.top, "2026-11-08", {A: 60.0}))
    allow(b, "prefill-drop\t2025-01-01-*\t*")
    built, real = [], dp.build_tree
    with mock.patch.object(dp, "build_tree", lambda *a, **k: built.append(a) or real(*a, **k)):
        code, out = b.word(*[os.path.join(b.top, d) for d in sitting(b.top, "2026-11-09", **other)])
    ok(code == 0 and "looked at again" in out and len(built) == 1 and [e["status"] for e in b.held()] == ["again"],
       f"a night whose row still waits is checked again, and no summary is built for it ({len(built)} built)")
    b = first.twin(tmp, "waits-limit")
    b.post(sitting(b.top, "2026-11-08", low))
    allow(b, "prefill-drop\t2026-11-08-*\t*")
    with mock.patch.object(dp, "LOOK_MAX_S", -1):
        b.word(*[os.path.join(b.top, d) for d in sitting(b.top, "2026-11-09", **other)])
    before = [e["status"] for e in b.held()]
    b.post(sitting(b.top, "2026-11-10", **other))
    ok((before, [e["status"] for e in b.held()]) == (["person"], ["out"]), f"the time for looking is over: the next post goes on with it ({before}, {[e['status'] for e in b.held()]})")


def pushed(b, name, files, at="2026-11-07T22:00:00Z"):
    """A commit of the time `at`, made in another clone and pushed to main: {path: text}."""
    other = os.path.join(os.path.dirname(b.top), name)
    sh(b.top, "git", "clone", "-q", "-b", "main", b.remote, other)
    for f, text in files.items():
        write(os.path.join(other, f), text)
    sh(other, "git", "add", "--", *files)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_COMMITTER_DATE": at, "GIT_AUTHOR_DATE": at}
    subprocess.run(["git", "-c", "user.name=o", "-c", "user.email=o@example.com", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "moved"],
                   cwd=other, env=env, check=True)
    sh(other, "git", "push", "-q", "origin", "HEAD:main")


def stamped(b, dirs, engine):
    """The pinned rows of these dirs ran on another build."""
    for d in dirs:
        for f in sorted(os.listdir(os.path.join(b.top, d, "app-path-android"))):
            p = os.path.join(b.top, d, "app-path-android", f)
            if f.startswith("litert-lm") and f.endswith(".json"):
                with open(p) as fh:
                    doc = json.load(fh)
                write(p, json.dumps(dict(doc, engineVersion=engine), indent=1))


def move_cases(tmp):
    print("--- the post: main moved shortly before the run, which was measured from the checkout as it was")
    first = Bench(tmp, "moves")
    write(os.path.join(first.top, CELLS), cells_text(ALL, ALL))
    commit_paths(first.top, "lines beside the pin", CELLS)
    first.post(sitting(first.top, "2026-11-01", {(r, NEW): 100.0 for r in ALL}), on=False)
    pins = {"android/engine-pins.json": json.dumps({"android_pins": {"litert-lm": NEW, "llama.cpp": "b100"}}),
            "environment.lock.json": json.dumps({"arms": {"litert-lm": {"default_tag": NEW}, "llama.cpp": {"tag": "b100"}}})}
    checks = lambda out: len(re.findall(r"check: PASS \d+ +HOLD", out))  # noqa: E731
    on_main = lambda b, tag="": {r for r in ALL for d, _ in b.numbers(r, tag) if d == "2026-11-08"}  # noqa: E731
    new = {(r, NEW): 100.0 for r in ALL}
    for on in (False, True):
        for what, files in (("pin", pins), ("list", {CELLS: cells_text()})):
            b = first.twin(tmp, f"moves-{what}-{on}")
            w = sitting(b.top, "2026-11-08", new)
            pushed(b, f"moves-{what}-{on}-other", files)
            code, out = b.post(w, on=on)
            ok(code == 0 and on_main(b) == on_main(b, NEW) == set(ALL) and "fast-forwarded main" in b.ledger()[-1]["note"] and checks(out) == 1 and not b.held(),
               f"the {what} moved: the run is judged by the one it had, then the checkout moves, the switch {'on' if on else 'off'} (exit {code}, {checks(out)} checks)")
    for what, files in (("pin", pins), ("list", {CELLS: cells_text()})):
        b = first.twin(tmp, f"moves-{what}-row")
        w = sitting(b.top, "2026-11-08", {**new, A: 60.0})
        pushed(b, f"moves-{what}-row-other", files)
        code, out = b.post(w)
        ok(code == 0 and on_main(b) == on_main(b, NEW) == set(ALL) - {A} and [(e["kind"], e["status"]) for e in b.held()] == [("row", "again")] and checks(out) == 2,
           f"and one row is low: that row alone stays back, the check after the move finds no less (exit {code}, {checks(out)} checks, {[(e['kind'], e['status']) for e in b.held()]})")
    for engine, want in ((NEW, 0), ("v9.9.9", 1)):
        b = first.twin(tmp, f"moves-engine-{want}")
        w = sitting(b.top, "2026-11-08")
        stamped(b, w, engine)
        pushed(b, f"moves-engine-{want}-other", pins)
        code, out = b.post(w, on=False)
        ok(code == want and checks(out) == 2 and on_main(b) == (set() if want else set(ALL)) and ("engine-stamp" in b.ledger()[-1]["note"]) == bool(want),
           f"the engine on the phone is {'none that either commit pins: held' if want else 'the one main pins by now, the checkout did not yet: it goes out at once'} "
           f"(exit {code}, {checks(out)} checks, {b.ledger()[-1]['note'][-150:]})")

    from unittest import mock
    import dashboard_post as dp
    b = first.twin(tmp, "moves-broken")
    w = sitting(b.top, "2026-11-08")
    stamped(b, w, NEW)
    pushed(b, "moves-broken-other", pins)
    real, asked = dp.check, []

    def once(*a, **k):
        asked.append(a)
        if len(asked) == 2:
            raise dp.Usage("the checker does not start")
        return real(*a, **k)
    with mock.patch.object(dp, "check", once):
        code, out = b.word(*[os.path.join(b.top, d) for d in w])
    ok(code == 1 and "engine-stamp" in b.ledger()[-1]["note"] and [e["kind"] for e in b.held()] == ["sitting"] and "the first counts" in out,
       f"the check after the move breaks off: the first one stands (exit {code}, {b.ledger()[-1]['note'][-120:]})")

    print("--- the post: a row that the anchor phase measured too, its files in two dirs")
    first = Bench(tmp, "phases")

    def both(b, day, speed):
        w = sitting(b.top, day, {A: speed})
        for i in (1, 2, 3):
            put_record(os.path.join(b.top, w[0]), A, i, datetime.datetime.fromisoformat(f"{day}T01:40:00") + datetime.timedelta(minutes=2 * i), PIN, speed)
        return w
    other = dict(rows=(D,), tag="x", cells="matrices/other.cells")
    first.post(both(first, "2026-11-01", 100.0))
    w1 = both(first, "2026-11-08", 60.0)
    first.post(w1)
    ok([len({f.split("/")[2] for f in x["files"]}) for e in first.held() for x in e["sittings"]] == [2], "held with the files of both")
    b = first.twin(tmp, "phases-hand")
    commit_paths(b.top, "by hand", *w1)
    codes = [b.post(sitting(b.top, day, **other))[0] for day in ("2026-11-10", "2026-11-12")]
    ok(codes == [0, 0] and [e["status"] for e in b.held()] == ["out"], f"committed by hand: closed, and the next runs go out ({codes}, {[e['status'] for e in b.held()]})")
    b = first.twin(tmp, "phases-killed")
    w2 = both(b, "2026-11-15", 61.0)
    killed_post(b, w2, "after")
    code, out = b.post(sitting(b.top, "2026-11-17", **other))
    ok(code == 0 and [e["status"] for e in b.held()] == ["out"] and not held.listing(b.top) and [s for _, s in b.numbers(A)] == [100.0, 60.0, 61.0],
       f"both readings went in and the post was killed after its commit: the next one closes it (exit {code}, {[e['status'] for e in b.held()]}, {b.numbers(A)})")


def stopped_cases(tmp):
    print("--- the post: a commit that the pre-push hook stops goes off the branch again, and its rows wait as they did before")
    b = Bench(tmp, "stopped")
    b.post(sitting(b.top, "2026-11-01"))
    w2 = sitting(b.top, "2026-11-08", {A: 60.0})
    b.post(w2)
    waits, h2, name = b.held(), b.head(), b.named(w2[1])
    ruled, hook = os.path.join(tmp, "stopped.words"), os.path.join(b.top, ".git", "hooks", "pre-push")
    # `pass`: how often it lets everything through first: once = it is asked before the commit and stops only the push
    write(hook, f"#!/bin/sh\nn=$(cat {ruled}.pass)\n[ $n -gt 0 ] && {{ echo $((n - 1)) > {ruled}.pass; exit 0; }}\nwhile read -r l new r old; do\n"
          f"  git diff $old $new -- results/raw | grep '^+' | grep -qf {ruled} && {{ echo 'stopped: one line'; exit 1; }}\ndone\nexit 0\n")
    os.chmod(hook, 0o755)

    def night(day, speeds, word="", passes=0, **kw):
        write(ruled + ".pass", f"{passes}\n")
        w = sitting(b.top, day, speeds, **kw)
        write(os.path.join(b.top, w[1], "notes.txt"), word + "\n")
        code, out = b.post(w)
        return w, code, b.ledger()[-1]["note"]

    def there(*sittings):
        """Which of these sittings origin's main holds."""
        held_ = b.tree(remote_main(b.remote))
        return [f"{w[1]}/SESSION.json" in held_ for w in sittings]
    text = lambda w: open(os.path.join(b.top, w[1], held.WITHHELD)).read() if os.path.exists(os.path.join(b.top, w[1], held.WITHHELD)) else None  # noqa: E731
    names = lambda t: [ln for ln in (t or "").splitlines() if not ln.startswith("#")]  # noqa: E731
    write(ruled, "red\n")
    w0, code, note = night("2026-11-14", {A: 62.0}, "red", passes=1)
    ok(code == 1 and b.head() == h2 and b.held() == waits and os.path.exists(os.path.join(b.top, w0[1], "REVIEW.md")),
       f"a sitting without a bad row of its own is stopped at the push: the older row waits on, its REVIEW.md stays (exit {code})")
    w3, code, note = night("2026-11-15", {A: 62.0, B: 60.0}, "red", passes=1)
    ok(code == 1 and b.head() == h2 and "is off main again" in note and "in now, held before" not in note and "held back" not in note,
       f"stopped at the push: off main again, and the ledger names no row as in or back (exit {code}; {note[-150:]})")
    ok(b.held() == waits and names(text(w2)) == name and text(w3) is None and os.path.exists(os.path.join(b.top, w3[1], "REVIEW.md")),
       f"the older sitting's row waits as before, the stopped sitting names none of its own ({[(e['group'][1], e['status']) for e in b.held()]}, {names(text(w2))}, {names(text(w3))})")
    ok(b.counted(w2[1]) == b.session(w2[1]) == (8, 8, 1) and b.counted(w3[1]) == (8, 8, None), f"and so do their numbers ({b.counted(w2[1])}, {b.session(w2[1])}, {b.counted(w3[1])})")
    w4, code, note = night("2026-11-22", {A: 61.0})
    ok(code == 0 and there(w3, w4) == [False, True] and b.numbers(A) == [("2026-11-01", 100.0), ("2026-11-08", 60.0), ("2026-11-22", 61.0)]
       and [e["status"] for e in b.held()] == ["out"] and not any("11-15" in f for f in b.tree()),
       f"the next sitting settles it, and no file of the stopped one goes along (exit {code}; {b.numbers(A)}; {[e['status'] for e in b.held()]})")
    write(ruled, "blue\n")
    code, out = b.post(w3)
    ok(code == 0 and there(w3) == [True] and ("2026-11-15", 60.0) not in b.numbers(B) and b.named(w3[1]) == ["litert-lm-cpu fake/mb short-chat: prompt speed far below its last run"]
       and [(e["group"][1], e["status"]) for e in b.held()] == [("fake/ma", "out"), ("fake/mb", "again")],
       f"once the hook lets it through its sound rows go out and its own bad one is held (exit {code}; {b.numbers(B)}; {[(e['group'][1], e['status']) for e in b.held()]})")
    ok(b.session(w2[1]) == (8, 8, None) and b.session(w3[1]) == (8, 8, 1), f"each run's file says it ({b.session(w2[1])}, {b.session(w3[1])})")

    # its commit waits for a remote that is away; then the hook learns a word of it, and the next post takes it off
    waits = b.held()
    os.rename(b.remote, b.remote + ".away")
    w5, code5, note = night("2026-11-29", {B: 61.0}, "green")
    inside = [(e["group"][1], e["status"]) for e in b.held()]
    os.rename(b.remote + ".away", b.remote)
    write(ruled, "green\n")
    w6, code, note = night("2026-12-06", {D: 60.0})
    ok(code5 == 1 and inside == [("fake/ma", "out"), ("fake/mb", "out")] and code == 0 and there(w5, w6) == [False, True],
       f"a commit nobody has is stopped by a later rule: off again before the next one ({code5}, {inside}, {code}, {there(w5, w6)})")
    ok([(e["group"][1], e["status"]) for e in b.held()] == [("fake/ma", "out"), ("fake/mb", "back"), ("fake/md", "again")] and b.held()[0] == waits[0]
       and [d for d, _ in b.numbers(B)] == ["2026-11-01", "2026-11-08", "2026-11-22", "2026-12-06"],
       f"the row it had let out waited again, and the next sitting, clean there, set it aside ({[(e['group'][1], e['status']) for e in b.held()]}; {b.numbers(B)})")

    # the same, and main moved meanwhile: the waiting commit is made again on it, then the hook stops it at that push
    waits = b.held()
    os.rename(b.remote, b.remote + ".away")
    w7, code7, _ = night("2026-12-13", {D: 60.5}, "yellow")
    inside = b.held()[2]["status"]
    os.rename(b.remote + ".away", b.remote)
    pushed(b, "stopped-other", {"scripts/other.py": "# another change\n"})
    write(ruled, "yellow\n")
    w8, code, note = night("2026-12-20", {}, passes=2, rows=tuple(r for r in ALL if r != D))
    ok((code7, inside) == (1, "out") and there(w7, w8) == [False, True] and b.held() == waits and [d for d, _ in b.numbers(D)][-1] == "2026-11-22",
       f"a commit that was made again on a newer main is stopped: its row waits again too ({code7}, {inside}, {there(w7, w8)}, "
       f"{[(e['group'][1], e['status'], len(e['sittings'])) for e in b.held()]}, {b.numbers(D)})")

    old = [{"id": "a", "status": "again"}, {"id": "b", "status": "again"}, {"id": "c", "status": "again"}]
    new = [{"id": "a", "status": "out"}, {"id": "b2", "status": "out"}, {"id": "c", "status": "again"}, {"id": "d", "status": "again"}, {"id": "e", "status": "again"}]
    step = held.step(old, new)
    ok(held.without_step(new, step) == [old[0], old[2], old[1]], "the state without one step: an entry it renamed has its name again, its own are gone")
    by_hand = [dict(e, status="back") if e["id"] == "d" else e for e in new]
    ok(held.without_step(by_hand, step) == [old[0], old[2], by_hand[3], old[1]], "what was decided by hand after it stays")



def main():
    part = sys.argv[1] if len(sys.argv) > 1 else "all"
    tmp = tempfile.mkdtemp(prefix="held-rows-selftest-")
    if part in ("all", "plan"):
        plan_cases()
    if part in ("all", "checker"):
        checker_cases(tmp)
    if part in ("all", "mac-speed"):
        mac_speed_cases(tmp)
    if part in ("all", "post"):
        post_cases(tmp)
        model_file_cases(tmp)
    if part in ("all", "not-here"):
        not_here_cases(tmp)
    if part in ("all", "whole"):
        whole_cases(tmp)
    if part in ("all", "looks"):
        look_cases(tmp)
    if part in ("all", "beside"):
        beside_cases(tmp)
    if part in ("all", "again"):
        again_cases(tmp)
    if part in ("all", "owed"):
        owed_cases(tmp)
    if part in ("all", "edges"):
        edge_cases(tmp)
    if part in ("all", "waits"):
        wait_cases(tmp)
    if part in ("all", "moves"):
        move_cases(tmp)
    if part in ("all", "stopped"):
        stopped_cases(tmp)
    if _fails:
        print(f"\nFAIL: {len(_fails)} (kept: {tmp})")
        return 1
    shutil.rmtree(tmp, ignore_errors=True)
    print("\nselftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
