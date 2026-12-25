#!/usr/bin/env python3
"""Device- and network-free selftest of the switches (scripts/switches.py, CI): what a checkout sends out, publishes and spends.

  python3 scripts/switches_selftest.py [--tree DIR]     # exit 0 = pass; --tree: another checkout's code under this test

1. a fresh clone. This checkout's code, committed to a made-up public repository (a local bare remote), is cloned the way a
   stranger clones it. In its home folder there is a page repository at the path the committed switch once named, with a
   remote and a publish script of its own; gcloud and the Device Run client are stand-ins that write down every call.
   `./bench autopilot` runs to its end in the clone: no session, no push, no page, no publication, no call of the cloud.
   The nightly job's cloud slot starts nothing there either. A sitting measured there is committed, stays, and both ledgers
   say why.
2. the same clone with a switch.local.json: the session runs, the bench commit and the page are pushed, the page is published.
3. a worktree of that checkout, and a clone of it: neither has the file, neither sends anything.
4. an own file at fault (broken JSON, an unknown key, a value of the wrong kind): everything off and one line that says so.
5. the printout, --own's exit codes, and the committed file: everything off, no path in it, the own file ignored by git.
"""
import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "scripts"))
import autopilot_selftest as auto  # noqa: E402 — its stand-ins for `bench matrix --ddp`, the summary, the table, the red points
import dashboard_post as dp  # noqa: E402
import session_check  # noqa: E402
import dashboard_post_selftest as posts  # noqa: E402 — its page repository: build.py, the checks, publish_gcs.sh

NO_FILE = "not sent out: this checkout has no switch.local.json"
REL = "ops/autopilot/switch.local.json"
_fails, _checks = [], [0]

# the Device Run client's stand-in, in the clone's android/ddp/run_ddp.py: autopilot_selftest's fake `bench` with the
# arguments bench hands run_ddp.py; a run that is not a dry run is a line in the cloud's log
CLIENT = '''#!/usr/bin/env python3
import os, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
a = sys.argv[1:]
camp = a[a.index("--campaign") + 1].removesuffix("-android")
if "--dry-run" not in a:
    open(os.environ["CLOUD_LOG"], "a").write("session " + " ".join(a) + "\\n")
sys.exit(subprocess.call([sys.executable, os.path.join(ROOT, "fake-client.py"), "matrix", a[0], "--ddp", a[a.index("--device") + 1],
                          "--campaign", camp] + (["--dry-run"] if "--dry-run" in a else [])))
'''
# scripts/doctor.py's cloud check asks gcloud for its sign-in and wants the engine files; here it asks the stand-in gcloud
DOCTOR = '''import subprocess
OK, FAIL, SKIP = "OK", "FAIL", "SKIP"
_RESULTS = []
def check_ddp(required):
    rc = subprocess.run(["gcloud", "auth", "print-access-token"], stdout=subprocess.DEVNULL).returncode
    _RESULTS.append((FAIL if rc else OK, "gcloud sign-in", ""))
'''
GCLOUD = "#!/bin/sh\necho \"gcloud $*\" >> \"$CLOUD_LOG\"\n"


def ok(cond, msg):
    _checks[0] += 1
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, mode)


def read(path):
    try:
        with open(path) as fh:
            return fh.read()
    except FileNotFoundError:
        return ""


def rows(path):
    lines = [ln.split("\t") for ln in read(path).splitlines()]
    return [dict(zip(lines[0], ln)) for ln in lines[1:]]


class World:
    """The made-up public repository, its clones, the page repository and the cloud."""

    def __init__(self, tree):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="switches-selftest-"))
        self.home, self.cloud = self.at("home"), self.at("cloud.txt")
        self.page, self.page_remote = os.path.join(self.home, "code", "page-repo"), self.at("page.git")
        self.published, self.public = self.at("published.txt"), self.at("public.git")
        for name, text in (("gcloud", GCLOUD), ("timeout", auto.FAKE_TIMEOUT)):
            write(self.at("bin", name), text, 0o755)
        write(os.path.join(self.home, ".gitconfig"), "[user]\n\tname = selftest\n\temail = selftest@example.com\n"
                                                     "[commit]\n\tgpgsign = false\n[init]\n\tdefaultBranch = main\n")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "BENCH_", "DASHBOARD_POST_"))}
        self.env.update(HOME=self.home, CLOUD_LOG=self.cloud, FAKE_RED_LOG=self.at("red.txt"), STUB_MARKER=self.published,
                        PATH=os.pathsep.join([self.at("bin"), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))
        # nobody listens there: what asks for the newest releases gets a refusal at once, whatever this computer reaches
        self.env.update({name: "http://127.0.0.1:9" for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")}, no_proxy="", NO_PROXY="")
        # a clone's programs are compiled at their first start and kept, also where the caller asks for no bytecode
        self.env.pop("PYTHONDONTWRITEBYTECODE", None)
        self.make_public(tree)
        self.make_page()

    def at(self, *parts):
        return os.path.join(self.tmp, *parts)

    def sh(self, cwd, *cmd):
        p = subprocess.run(cmd, cwd=cwd, env=self.env, capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)} in {cwd}: exit {p.returncode}\n{p.stdout}{p.stderr}")
        return p.stdout.strip()

    def make_public(self, tree):
        src = self.at("src")
        os.makedirs(src)
        for name in (".gitignore", "bench", "environment.lock.json", "scripts", "ops", "matrices", "models", "devices",
                     "prompts", "schema", "methodology", "android/bench", "android/ddp", "android/engine-pins.json"):
            a, b = os.path.join(tree, name), os.path.join(src, name)
            if os.path.isdir(a):
                shutil.copytree(a, b, ignore=shutil.ignore_patterns("__pycache__", os.path.basename(REL), "local-paths.json"))
            elif os.path.exists(a):
                os.makedirs(os.path.dirname(b), exist_ok=True)
                shutil.copy2(a, b)
        write(os.path.join(src, "scripts", "build_summary_real.py"), read(os.path.join(src, "scripts", "build_summary.py")))
        pinned = json.loads(read(os.path.join(src, "android", "engine-pins.json")))["android_pins"]["litert-lm"]
        write(os.path.join(src, "fake-client.py"), auto.FAKE_BENCH.replace("__PYTHON__", sys.executable)
              .replace("__ON_TASK__", repr(auto.ON_TASK)).replace("v0.18.0", pinned), 0o755)
        write(os.path.join(src, "android", "ddp", "run_ddp.py"), CLIENT)
        write(os.path.join(src, "android", "ddp", "devices.json"), json.dumps(
            {"fake-35": {"scheduleKey": "pix", "display": "Fake 8a", "product": "fakeakita"}}))
        write(os.path.join(src, "scripts", "doctor.py"), DOCTOR)
        # the summary, the table and the red points of the fake records; the job imports the real builder for its helpers
        stub = auto.STUB_BUILD_SUMMARY.replace("#!/usr/bin/env python3\n", "")
        write(os.path.join(src, "scripts", "build_summary.py"),
              "if __name__ != '__main__':\n    from build_summary_real import *\n    from build_summary_real import cpu_cap_drop_of\n"
              "else:\n" + "".join(f"    {ln}\n" if ln else "\n" for ln in stub.splitlines()))
        for name, stub in (("render_dashboard", auto.STUB_RENDER), ("regression_watch", auto.STUB_RED.replace(
                '"compare": None', '"compare": {"equal": True, "red": {"page": 1, "bench": 1}} if "--compare" in a else None')),
                           ("render_leaderboard", "print('the leaderboard')\n")):
            real = os.path.join(src, "scripts", f"{name}.py")
            write(os.path.join(src, "scripts", f"{name}_real.py"), read(real))
            body = stub.replace("#!/usr/bin/env python3\n", "")
            write(real, f"if __name__ != '__main__':\n    import importlib, sys\n    sys.modules[__name__] = importlib.import_module('{name}_real')\n"
                        "else:\n" + "".join(f"    {ln}\n" if ln else "\n" for ln in body.splitlines()))
        row = "android litert-lm litert-community/Qwen3-1.7B short-chat backend=gpu file=Qwen3-1.7B.litertlm runs=2\n"
        write(os.path.join(src, "matrices", "ddp-first-run.cells"), row)
        unit = {"platform": "ddp", "display": "Fake 8a (DDP fake-35)", "identifier": "Fake 8a (DDP fake-35)", "ddp_id": "fake-35",
                "cells": "matrices/ddp-first-run.cells"}
        schedule = json.loads(read(os.path.join(src, "ops", "dashboard-v1", "schedule.json")))
        schedule["devices"] = {"pix-ddp": unit}
        for key in ("slots", "evening_send", "for_now"):       # for_now names the real phones
            schedule.pop(key, None)
        write(os.path.join(src, "ops", "dashboard-v1", "schedule.json"), json.dumps(schedule))
        self.sh(src, sys.executable, "scripts/build_summary.py")
        self.sh(src, "git", "init", "-q", "-b", "main")
        self.sh(src, "git", "add", "-A")
        self.sh(src, "git", "commit", "-qm", "the public repository")
        self.sh(self.tmp, "git", "clone", "-q", "--bare", src, self.public)

    def make_page(self):
        write(os.path.join(self.page, "build.py"), posts.STUB_PAGE_BUILD)
        for c in dp.PAGE_CHECKS:
            write(os.path.join(self.page, c), posts.STUB_CHECK)
        write(os.path.join(self.page, "tools", "publish_gcs.sh"), f"#!/bin/bash\necho published >> '{self.published}'\n")
        for n in dp.PAGE_DATA:
            write(os.path.join(self.page, "dist", n), "old\n")
        self.sh(self.page, "git", "init", "-q", "-b", "main")
        self.sh(self.page, "git", "add", "-A")
        self.sh(self.page, "git", "commit", "-qm", "the page")
        self.sh(self.tmp, "git", "clone", "-q", "--bare", self.page, self.page_remote)
        self.sh(self.page, "git", "remote", "add", "origin", self.page_remote)
        self.sh(self.page, "git", "fetch", "-q", "origin")

    def clone(self, name, source=None):
        self.sh(self.tmp, "git", "clone", "-q", source or self.public, self.at(name))
        return self.at(name)

    def outside(self):
        """What the world outside the checkouts has seen."""
        return {"public repository": self.sh(self.public, "git", "for-each-ref", "--format=%(refname) %(objectname)"),
                "page repository": self.sh(self.page_remote, "git", "for-each-ref", "--format=%(refname) %(objectname)"),
                "publication": read(self.published), "cloud": read(self.cloud)}

    def bench(self, top, *args):
        p = subprocess.run([sys.executable, os.path.join(top, "bench"), *args], cwd=top, env=self.env, capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr


def changed(before, after):
    return [k for k in before if before[k] != after[k]]


def tail(out, n=6):
    return " | ".join(out.strip().splitlines()[-n:])[-700:]


def measured(w, top, suffix):
    """A sitting whose records lie in the checkout, handed to the post (a phone of the person's own measured it: no cloud) ->
    (exit, output, the post's ledger row)."""
    camp = f"2026-12-01-dashboard-v1-pix-ddp-fake-35{suffix}"
    env = dict(w.env)
    subprocess.run([sys.executable, os.path.join(top, "fake-client.py"), "matrix", "matrices/ddp-first-run.cells", "--ddp", "fake-35",
                    "--campaign", camp], cwd=top, env=env, check=True, capture_output=True)
    rel = f"results/raw/{camp}-android"
    write(os.path.join(top, "logs", "dashboard-job", f"2026-12-01-pix-ddp{suffix}.log"), f"$ bench matrix --campaign {camp}\n")
    write(os.path.join(top, rel, "SESSION.json"), json.dumps({
        "schema": "dashboard-job-session.v1", "job": session_check.JOB, "campaign": rel, "phase": "payload", "cells": "matrices/ddp-first-run.cells", "device_key": "pix-ddp",
        "device_display": "Fake 8a (DDP fake-35)", "device_identifier": "Fake 8a (DDP fake-35)", "platform": "ddp", "attempt": 1,
        "started": "2026-12-01 02:00:00", "ended": "2026-12-01 02:30:00", "admitted": True, "verdict": "COMPLETED",
        "reason": "ddp lab unit: no session anchor; each run carries its cap marks and the text check", "anchor": None,
        "runner_exit": 0, "cells_expected": 1, "cells_with_records": 1,
        "ddp": {"id": "fake-35", "sessions": ["session-fake0001"], "jobs": 1, "device_minutes": 6.0, "results": {"PASSED": 1}}}))
    return posted(w, top, rel)


def posted(w, top, rel):
    """One run of the post on this dir -> (exit, output, its ledger row)."""
    p = subprocess.run([sys.executable, os.path.join(top, "scripts", "dashboard_post.py"), rel], cwd=top, env=w.env,
                       capture_output=True, text=True)
    led = rows(os.path.join(top, "logs", "dashboard-job", "autopilot-ledger.tsv"))
    return p.returncode, p.stdout + p.stderr, (led or [{}])[-1]


RUN = ("autopilot", "--ddp", "fake-35", "--project", "a-strangers-project", "--bucket", "gs://a-strangers-bucket")
ALL_ON = {"push_bench": True, "push_page": True, "publish": True, "page_repo": "~/code/page-repo",
          "ddp_weekly": True, "ddp_max_sessions": 2}


def check_clones(w, tree):
    job_ledger = ("logs", "dashboard-job", "ledger.tsv")

    print("--- 1. a fresh clone sends nothing out, publishes nothing, spends nothing")
    mine = w.clone("fresh")
    before = w.outside()
    code, out = w.bench(mine, *RUN)
    seen = changed(before, w.outside())
    ended = "=== autopilot: Fake 8a (DDP fake-35)" in out and "\nrequests  " in out       # its closing screen: no crash on the way
    ok(ended and not seen, f"`./bench autopilot` ran to its end (exit {code}, its closing screen {'printed' if ended else 'MISSING'}): "
                           f"reached outside: {', '.join(seen) or 'nothing'}")
    ok(code == 2 and "ddp_max_sessions is 0: no Device Run session starts from this checkout (this checkout has no switch.local.json"
       in out.split("=== autopilot: Fake 8a")[-1], f"it says why, on its one screen too (exit {code}: {tail(out)})")
    code, out = w.bench(mine, "dashboard-job", "auto", "--once")
    seen = changed(before, w.outside())
    ok(not seen and "ddp_weekly is not true (this checkout has no switch.local.json)" in out + read(w.at(
        "fresh", "logs", "dashboard-job", sorted([f for f in os.listdir(w.at("fresh", "logs", "dashboard-job")) if f.endswith("-auto.log")] or ["-"])[-1])),
       f"the nightly job starts no cloud session and its log says why (exit {code}; reached: {', '.join(seen) or 'nothing'})")
    p = subprocess.run([sys.executable, os.path.join(mine, "scripts", "night_report.py"), "--print-only"], cwd=mine, env=w.env, capture_output=True, text=True)
    seen = changed(before, w.outside())
    ok(p.stdout.strip() and not seen, f"the morning check, which that job starts beside itself, asks no cloud either (exit {p.returncode}; reached: {', '.join(seen) or 'nothing'})")
    head = w.sh(mine, "git", "rev-parse", "HEAD")
    code, out, row = measured(w, mine, "")
    seen = changed(before, w.outside())
    ok(not seen, "a sitting measured in the clone: the post sends nothing out" + (f"; reached: {', '.join(seen)}" if seen else ""))
    ok(code == 0 and w.sh(mine, "git", "rev-parse", "HEAD~1") == head and row.get("push_bench", "").startswith("would push bench"),
       f"the results are kept: checked and committed in the clone (exit {code}: {tail(out, 3)})")
    ok(NO_FILE in row.get("note", "").split("; "), f"the post's ledger line says it ({row.get('note')})")
    ok(f"publish off, page repo none ({NO_FILE})" in out, "the log says why the switches are off, not only that they are")
    code, out, row = posted(w, mine, "results/raw/2026-12-01-dashboard-v1-pix-ddp-fake-35-android")
    ok(code == 0 and changed(before, w.outside()) == [] and "nothing to commit" in row.get("note", "") and NO_FILE in row["note"].split("; "),
       f"the same dir posted again: nothing to commit, and the line still says that it stayed (exit {code}; {row.get('note')})")

    print("--- 2. the same clone with its owner's switch.local.json: everything goes out")
    write(os.path.join(mine, REL), json.dumps({"ddp_max_sessions": 2}))
    before = w.outside()
    code, out = w.bench(mine, *RUN, "--suffix", "cloud")
    ok(code == 0 and changed(before, w.outside()) == ["cloud"] and "session " in w.outside()["cloud"],
       f"only cloud sessions allowed: the session runs, its result stays (exit {code}, reached: {changed(before, w.outside())}; {tail(out, 3)})")
    led = rows(os.path.join(mine, *job_ledger))
    words = "ok; not sent out: switch.local.json leaves push_bench off"
    ok(led and led[-1].get("reason") == words, f"the job's ledger line says it stayed ({led[-1].get('reason') if led else 'no line'})")
    write(os.path.join(mine, REL), json.dumps(ALL_ON))
    before = w.outside()
    code, out = w.bench(mine, *RUN, "--suffix", "all")
    seen = changed(before, w.outside())
    ok(code == 0 and seen == list(before), f"all on: the public repository, the page repository, the publication and the cloud were reached "
                                          f"(exit {code}, reached: {seen}; {tail(out)})")
    ok(w.sh(w.public, "git", "rev-parse", "main") == w.sh(mine, "git", "rev-parse", "HEAD"), "the public main is the clone's commit")
    led = rows(os.path.join(mine, *job_ledger))
    row = (rows(os.path.join(mine, "logs", "dashboard-job", "autopilot-ledger.tsv")) or [{}])[-1]
    ok(led and led[-1]["reason"] == "ok" and "not sent out" not in row.get("note", "not sent out"),
       f"the two ledgers have no such words then ({led[-1]['reason'] if led else 'no line'}; {row.get('note')})")

    print("--- 3. a worktree and a clone of the checkout that has the file")
    w.sh(mine, "git", "worktree", "add", "-q", "-b", "another", w.at("worktree"))
    w.clone("second", mine)
    for name in ("worktree", "second"):
        top, before = w.at(name), w.outside()
        main0 = w.sh(mine, "git", "rev-parse", "main")
        code, out = w.bench(top, *RUN, "--suffix", name)
        code2, out2, row = measured(w, top, f"-{name}")
        seen = changed(before, w.outside())
        ok(not os.path.exists(os.path.join(top, REL)) and not seen and w.sh(mine, "git", "rev-parse", "main") == main0 and code == 2
           and code2 == 0 and NO_FILE in row.get("note", "").split("; "),
           f"the {name}: nothing went out (exits {code}, {code2}; reached: {', '.join(seen) or 'nothing'}; {row.get('note')})")

    print("--- 4. the printout and the committed file")
    code, out = w.bench(w.at("second"), "autopilot", "--switches")
    ok(code == 0 and out.count("  off   switch.json") == 8 and "page_repo         none  set by no file" in out
       and out.rstrip().endswith("this checkout has no switch.local.json"), f"a fresh clone's switches, each with its file ({tail(out, 9)})")
    write(os.path.join(mine, REL), json.dumps({k: v for k, v in ALL_ON.items() if not k.startswith("ddp")}))
    code, out = w.bench(mine, "autopilot", "--switches")
    ok(code == 0 and "push_bench        on    switch.local.json" in out and "ddp_weekly        off   switch.json" in out,
       f"each value names the file that set it ({tail(out, 9)})")
    want = "push_bench,push_page,publish,page_repo"
    for top, keys, rc in ((mine, want, 0), (mine, want + ",ddp_weekly", 1), (w.at("second"), want, 1), (mine, "push_benhc", 2), (w.tmp, want, 2)):
        p = subprocess.run([sys.executable, os.path.join(tree, "scripts", "switches.py"), "--checkout", top, "--own", keys],
                           env=w.env, capture_output=True, text=True)
        ok(p.returncode == rc, f"--checkout {os.path.basename(top)} --own {keys}: exit {p.returncode}, wanted {rc}")
    # a checkout from before the committed file was off: its own file is what counts for --own
    write(os.path.join(w.at("second"), "ops", "autopilot", "switch.json"), json.dumps(ALL_ON))
    p = subprocess.run([sys.executable, os.path.join(tree, "scripts", "switches.py"), "--checkout", w.at("second"), "--own", want],
                       env=w.env, capture_output=True, text=True)
    ok(p.returncode == 1 and "MISSING" in p.stdout, f"on by the committed file only: --own says missing (exit {p.returncode})")
    committed = json.loads(read(os.path.join(tree, "ops", "autopilot", "switch.json")))
    ok(committed == {"push_bench": False, "push_page": False, "publish": False, "held_rows": False, "ddp_weekly": False, "ddp_max_sessions": 0,
                     "beside_auto": False, "export_versions": False, "repeat_minutes": 0, "first_night_minutes": 0,
                     "first_day_minutes": 0, "renew_lines": False},
       f"the committed switch.json: everything off, no path ({committed})")
    ok(subprocess.run(["git", "check-ignore", "-q", REL], cwd=w.at("second"), env=w.env).returncode == 0, f"git ignores {REL}")


def check_faults(w, tree, start):
    print("--- 5. an own file at fault turns everything off and says so")
    mine, whole = w.clone("fresh"), json.dumps(ALL_ON)
    for n, (what, text, why) in list(enumerate((
            ("broken JSON", whole[:-9], "is not valid ("), ("an empty file", "", "is not valid ("), ("a list", "[true]", "not a JSON object"),
            ("an unknown key", json.dumps(dict(ALL_ON, push_benhc=True)), "unknown key push_benhc"),
            ("the word \"true\"", json.dumps(dict(ALL_ON, publish="true")), "publish is \"true\""),
            ("a 1", json.dumps(dict(ALL_ON, push_page=1)), "push_page is 1"),
            ("a cap that is no number", json.dumps(dict(ALL_ON, ddp_max_sessions=True)), "ddp_max_sessions is true"),
            ("a page repo that is no path", json.dumps(dict(ALL_ON, page_repo=True)), "page_repo is true"))))[start::2]:
        write(os.path.join(mine, REL), text)
        before = w.outside()
        code, out = w.bench(mine, *RUN, "--suffix", f"fault{n}")
        code2, out2, row = measured(w, mine, f"-fault{n}")
        seen, lines = changed(before, w.outside()), [ln for ln in w.bench(mine, "autopilot", "--switches")[1].splitlines() if "is not valid" in ln]
        ok(not seen and code == 2 and code2 == 0 and len(lines) == 1 and why in lines[0] and lines[0].endswith("everything is off")
           and f"not sent out: {lines[0]}" in row.get("note", ""),
           f"{what}: exits {code}, {code2}; reached: {', '.join(seen) or 'nothing'}; {lines}; {row.get('note')}")


PARTS = {"clones": check_clones, "faults 1": lambda w, tree: check_faults(w, tree, 0), "faults 2": lambda w, tree: check_faults(w, tree, 1)}


def run_part(name, tree):
    p = subprocess.run([sys.executable, os.path.abspath(__file__), "--tree", tree, "--part", name],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return p.returncode, p.stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", default=HERE)
    ap.add_argument("--part", choices=PARTS)
    args = ap.parse_args()
    tree = os.path.abspath(args.tree)
    if not args.part:   # each part has a public repository, a page and a cloud of its own, so they run side by side
        checks, red = 0, []
        with concurrent.futures.ThreadPoolExecutor(len(PARTS)) as pool:
            for name, (rc, said) in zip(PARTS, pool.map(lambda part: run_part(part, tree), PARTS)):
                print(said, end="", flush=True)
                checks += len(re.findall(r"^  (?:ok  |FAIL) ", said, re.M))
                red += [name] if rc or not said.endswith(" checks)\n") else []
        print(f"\nfailed: {', '.join(red)}" if red else f"\nswitches selftest OK ({checks} checks)")
        return 1 if red else 0
    w = World(tree)
    PARTS[args.part](w, tree)
    if _fails:
        print(f"\n{len(_fails)} of {_checks[0]} checks failed; temp dir kept: {w.tmp}")
        return 1
    shutil.rmtree(w.tmp)
    print(f"part OK ({_checks[0]} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
