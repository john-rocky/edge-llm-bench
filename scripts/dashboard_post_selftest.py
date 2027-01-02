#!/usr/bin/env python3
"""Device- and network-free selftest of scripts/dashboard_post.py (CI).

Builds a temp bench checkout (git; its own stub scripts/build_summary.py, one summary row per
record file; a local bare remote) holding synthetic dashboard-job sittings that
scripts/session_check.py passes, beside another lane's staged record, an untracked campaign dir,
an untracked file and an unstaged edit; and a stub page repo (build.py writing the bench summary
into every page file, the four checks as stubs that PASS unless FAKE_PAGE_FAIL names them,
tools/publish_gcs.sh writing a marker; a local bare remote). Pins:

  (i)    the commit carries the sitting's dirs and results/summary only: the other lane's staged
         file stays staged, the untracked ones untracked, the unstaged edit unstaged
  (ii)   the message is the results commits' one line, with no word the commit-msg hook refuses
         and no percentage or standing word; a sitting whose message would carry one (an anchor
         reason with '%', 'faster', 'than') is not committed: a ledger line, exit 1, no REVIEW.md;
         the checker's text_screen.json goes into the commit and the message names its text-fail
         cells (none: 'text screen: none'); --dry-run writes no text_screen.json
  (iii)  the committed summary is the tree's own (HEAD + the dirs), and the page was built from it
  (iv)   switch off: nothing pushed, nothing published, the ledger says what would have been
  (v)    one switch on: only that push reaches its remote; a push that would carry a commit this
         step did not make is refused; publish runs on its own switch only
  (vi)   a HOLD sitting: no commit, REVIEW.md in each dir, a ledger line, exit 1
  (vii)  a merge in progress: no commit; posted again once it is gone
  (viii) the name scrub rewrites text files only; a JSON record keeps every number
  (ix)   the fast-forward before the commit, each case a checkout of its own whose origin/main a
         second clone (the Windows lane's) moved ahead: (a) 2 commits ahead, the disk summary the
         sitting's rebuild, another checkout's driver running: fast-forwarded, committed on origin's
         tip, pushed, the other lane's files as they were; (b) origin's commit changes a file the
         checkout holds an edit of, (b2) adds one where an untracked file sits: no fast-forward,
         the push refused as before, the files as they were; (c) main holds a lane's local
         commit: no fast-forward, refused as before; (d) a sitting runs from the checkout: no
         fast-forward; (e) fast-forwarded and then held: the disk summary put back byte for
         byte; (f) push_bench off: not tried; and which processes count as drivers
  (x)    a remote advance during a bench push: replay and rebuild from the index, or hold on
         a non-summary overlap; repeated advances stop after three push attempts
  (xi)   unrecognized or divergent page history: back up build-only commits and rebuild/push/publish;
         hold the chain if any commit touched a source file, even if it was later reverted
  (xii)  lock the shared page checkout across bench checkouts through publication; timeout holds
         only the page step; verify the named bench SHA before page push and publication
  (xiii) roll back a partial checkout update and a failed recovery rebuild; retry exhausted
         bench pushes with either the same sitting or a new sitting, replaying the local chain
  (xiv)  every check of the page repo runs before the publish (each tools/check_*.py and
         render_check): a check the page repo adds that fails stops the page commit, the page push
         and the publish while the bench commit is pushed; once it passes the page is published; a
         check named in tools/nightly-skip.json is not run and the ledger says so; a skip list that
         names one of the four required checks fails the page step
  (xv)   with a page host the post commits and pushes its sitting, answers its red points and ends: it
         builds no page and does not wait for the page checkout, also when the keys cannot be used
  (xvi)  origin/main moved and two posts at once, each under its job: the job whose post waits is no
         running sitting, so both are fast-forwarded, committed and pushed
  and: a page check FAIL (the bench commit stands, the page repo untouched), --allow-subset,
  --dry-run (nothing written), the lock, a post over dirs already committed; the red segment (a
  stub scripts/regression_watch.py in the commit's tree: run over the sitting's dirs and the page
  build's regression.json, an equal comparison required for the page to advance, the bench push and
  response state preserved on a page hold, --dry-run passed on) and the page's number changes
  (cells.csv statuses before and after).

The step runs about eighty times, each in a process of its own (scripts/warm_python.py: Python and the
modules of the step and of its checker are loaded once), but for the posts that overlap or run under a job and
the one that shows the script starts by itself; the cases of (ix) on, which have checkouts of their own, run
beside the others, in two processes.

  python3 scripts/dashboard_post_selftest.py     # exit 0 = pass
"""
import ast
import contextlib
import csv
import datetime
import fcntl
import getpass
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from unittest.mock import patch
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import warm_python  # noqa: E402
POST = os.path.join(ROOT, "scripts", "dashboard_post.py")
USER = getpass.getuser()
ON_TASK = ("On-device AI means the model runs on your phone itself instead of a cloud server, so it "
           "works offline, answers quickly and keeps your private data local on the device. Nothing you type has to leave it.")
OFF_TASK = ("Sure! Here is a short story about a dragon who learns to bake bread in a small village "
            "near the mountains, and the baker who teaches him patience and kindness every morning. In spring they open a shop.")
# the one-line results message (dashboard_post.commit_message)
MSG_RE = re.compile(r"^results \d{4}-\d\d-\d\d .+ \(.+\), .+: \d+/\d+ configurations of \S+ in one dashboard-job run "
                    r"\d\d:\d\d–\d\d:\d\d \S+ \(anchor admitted.+\); text check .+; cpu-capped counted "
                    r"\d+/\d+, past the limit of \d+; FAILURES: .+; results/summary rebuilt from the git index "
                    r"\(\d+ -> \d+ lines\)$")

STUB_BUILD_SUMMARY = '''#!/usr/bin/env python3
"""Stub summary builder: one row per record file under results/raw of this tree."""
import glob, os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
rows = sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, "results", "raw", "*", "*.jsonl")))
os.makedirs(os.path.join(ROOT, "results", "summary"), exist_ok=True)
with open(os.path.join(ROOT, "results", "summary", "device-runs.csv"), "w") as fh:
    fh.write("campaign,file\\n" + "".join(f"{os.path.dirname(p)},{os.path.basename(p)}\\n" for p in rows))
'''
RED_FIXTURE = '''
series = {"device": "Mac16,9", "arm": "litert-lm", "model_id": "fixture", "task": "short-chat"}
point = {"campaign": "fixture-campaign", "shown": True,
         "vs_prev": {"decode_tps": {"pct": -10, "verdict": "regression"}}}
report = {"meta": {"regression_rule": "fixture-rule"}, "series": [dict(series, points=[point])],
          "red": [dict(series, campaign=point["campaign"], metric="decode_tps", pct=-10)]}
'''
STUB_PAGE_BUILD = '''#!/usr/bin/env python3
"""Stub page build: the bench summary and a synthetic regression report."""
import argparse, json, os
ap = argparse.ArgumentParser()
ap.add_argument("--out-dir", required=True)
a = ap.parse_args()
summary = open(os.path.join(os.environ["EDGE_LLM_BENCH"], "results", "summary", "device-runs.csv")).read()
summary = os.environ.get("FAKE_PAGE_SUMMARY", summary)    # the same page from two sittings
os.makedirs(a.out_dir, exist_ok=True)
for n in ("index.html", "cells.json", "regression.json", "regression.csv", "aa.json", "aa.csv"):
    open(os.path.join(a.out_dir, n), "w").write(n + "\\n" + summary)
open(os.path.join(a.out_dir, "cells.csv"), "w").write(summary)
print("wrote", a.out_dir)
''' + RED_FIXTURE + '''
case = os.environ.get("FAKE_RED")
out = os.path.join(a.out_dir, "regression.json")
if case == "missing":
    os.remove(out)
else:
    if case == "mismatch":
        point["vs_prev"]["decode_tps"]["verdict"] = "within-spread"
    elif case == "older":
        report["meta"]["regression_rule"] = "older"
    elif case == "bad-meta":
        report["meta"] = ["unexpected metadata"]
    elif case == "list":
        report = []
    with open(out, "w") as fh:
        json.dump(report, fh)
'''
# The page repo's second count (tools/check_independent.py) by its contract alone: --dist, the bench in the environment, FAIL lines.
STUB_INDEPENDENT = '''import os, sys
assert sys.argv[1] == "--dist" and len(sys.argv) == 3 and os.path.isdir(os.environ["EDGE_LLM_BENCH"])
wrong = os.environ.get("FAKE_PAGE_FAIL") == "check_independent"
if wrong:
    print("FAIL cells: Pixel 8a, Gemma3 1B, decode: the page 12.3, the record 12.9 (results/raw/a/rec.jsonl:4)")
    print("FAIL cells: Galaxy S26, Qwen3 0.6B, decode: the page 40.1, the record 41.0 (results/raw/b/rec.jsonl:9)")
print("section | checked | wrong | unverified")
print(f"cells | 900 | {2 * wrong} | 0")
sys.exit(int(wrong))
'''
STUB_CHECK = '''#!/usr/bin/env python3
import os, sys
name = os.path.splitext(os.path.basename(__file__))[0]
dist = sys.argv[sys.argv.index("--dist") + 1]
if os.environ.get("FAKE_PAGE_FAIL") == name or not os.path.exists(os.path.join(dist, "index.html")):
    print("  FAIL stub"); print("FAIL (1)"); sys.exit(1)
if name == "render_check":
    open(os.path.join(dist, "screenshot-overview.png"), "wb").write(b"png " + open(os.path.join(dist, "index.html"), "rb").read())
print("PASS")
'''
# Only command-line calls use the fixture. The summary imports point_of from the watch.
STUB_RED = f'''#!/usr/bin/env python3
if __name__ != "__main__":
    import runpy
    globals().update(runpy.run_path({os.path.join(ROOT, "scripts", "regression_watch.py")!r}))
else:
''' + textwrap.indent('''import json, os, sys
from pathlib import Path
''' + f"sys.path.insert(0, {os.path.join(ROOT, 'scripts')!r})\n" + '''
from regression_watch import compare
''' + RED_FIXTURE + '''
a = sys.argv[1:]
names = a[a.index("--respond") + 1:a.index("--state-dir")]
case = os.environ.get("FAKE_RED")
if case == "other-file":
    report["red"][0]["file_changed"] = {"from": "a" * 64, "to": "b" * 64}
    report["red"][0]["said"] = {"worse": True}      # worse between two model files is not one of the red points
if case == "broken":
    sys.exit("regression_watch: state file unreadable: retakes.json: Expecting value")
state_dir = Path(a[a.index("--state-dir") + 1])
if case and "--dry-run" not in a:
    state = state_dir / "retakes.json"
    retakes = json.loads(state.read_text())["retakes"] if state.exists() else []
    retakes.append({"campaign": names[-1], "status": "pending"})
    state.write_text(json.dumps({"retakes": retakes}))
cmp = None
if "--compare" in a and case != "no-result":
    try:
        with open(a[a.index("--compare") + 1]) as fh:
            page = json.load(fh)
    except OSError as e:
        cmp = {"equal": False, "older_rule": False, "unreadable": str(e)}
    else:
        cmp = compare(report, page)
note = "stub red over " + " ".join(names) + (" with --dry-run" if "--dry-run" in a else "") + (
    " and --compare" if "--compare" in a else "") + " into " + state_dir.parent.name
json.dump({"red": report["red"], "compare": cmp, "respond": {"notes": [note]}}, open(a[a.index("--json") + 1], "w"))
print("stub red segment")
sys.exit(1 if cmp and not cmp["equal"] else 0)
''', '    ')
STUB_PUBLISH = '''#!/usr/bin/env bash
here="$(cd "$(dirname "$0")/.." && pwd)"
python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$here/dist/index.html" >> "$here/../published.txt"
'''

_fails = []
_warm = []      # the Python every run of the step is a fork of


STUB_NIGHTS = """import os
open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "asked.txt"), "w").write("asked")
"""


def ok(cond, msg):
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


def sh(cwd, *cmd, check=True):
    p = subprocess.run(list(cmd), cwd=cwd, capture_output=True, text=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} in {cwd}: {p.stdout}{p.stderr}")
    return p.stdout.strip()


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as fh:
        fh.write(text)


def new_repo(path, remote):
    os.makedirs(path)
    sh(path, "git", "init", "-q", "-b", "main")
    for k, v in (("user.email", "selftest@example.com"), ("user.name", "selftest"), ("commit.gpgsign", "false")):
        sh(path, "git", "config", k, v)
    sh(os.path.dirname(remote), "git", "init", "-q", "--bare", remote)
    sh(path, "git", "remote", "add", "origin", remote)


def commit_paths(path, msg, *paths):
    sh(path, "git", "add", "--", *paths)
    sh(path, "git", "commit", "-q", "-m", msg)
    sh(path, "git", "push", "-q", "origin", "main")


def remote_main(remote):
    return sh(os.path.dirname(remote), "git", "--git-dir", remote, "rev-parse", "refs/heads/main")


# ---------------------------------------------------------------- synthetic sittings

def mac_record(runtime, model, engine, i, **extra):
    rec = {"schemaVersion": 1, "id": str(uuid.uuid4()), "runtime": runtime, "engineVersion": engine,
           "model": {"id": model, "quantization": "4bit"}, "task": "short-chat",
           "timestamp": f"2026-10-01T17:0{i}:00Z",
           "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS", "buildConfiguration": "Release"},
           "parameters": {"maxTokens": 128},
           "metrics": {"decodeTokensPerSecond": 500.0 + i, "promptTokenCount": 19, "generatedTokenCount": 128,
                       "coldRun": i == 0, "initialThermalState": "nominal"},
           "outputSample": ON_TASK}
    rec.update(extra)
    return rec


def at(d, minute):
    """A time inside the sitting that session() writes for `d`: 02:00 in Japan on the dir's own day (some are of a day 40)."""
    named = re.match(r"(\d{4})-(\d\d)-(\d\d)", os.path.basename(d))
    year, month, date = map(int, named.groups()) if named else (2026, 10, 1)
    return f"{datetime.date(year, month, 1) + datetime.timedelta(days=date - 2)}T17:{minute:02d}:00Z"


def cell_file(d, runtime, model, engine, n=4, **extra):
    minute = 10 if runtime == "mlx-swift" else 20       # one cell after the other
    write(os.path.join(d, f"{runtime}_{model.replace('/', '_')}_short-chat.jsonl"),
          "".join(json.dumps(mac_record(runtime, model, engine, i, **(extra if "timestamp" in extra else {"timestamp": at(d, minute + i), **extra}))) + "\n"
                  for i in range(n)))


def session(d, phase, date, anchor_phase=None, reference=None, **over):
    s = {"schema": "dashboard-job-session.v1", "job": "dashboard-v1", "phase": phase,
         "campaign": f"results/raw/{os.path.basename(d)}", "device_key": "m4max",
         "device_display": "Mac Studio (M4 Max)", "device_identifier": "Mac16,9", "platform": "mac",
         "attempt": 1, "started": f"{date} 02:00:04", "ended": f"{date} 03:1{'0' if phase == 'anchor' else '9'}:30",
         "admitted": True, "verdict": "ADMITTED" if phase == "anchor" else "COMPLETED",
         "reason": "anchor nominal, first session on this device" if not reference
         else "anchor nominal, ratio 0.980 vs reference (v0.0.1)", "runner_exit": 0,
         "anchor": {"regime": "warm", "anchors": [
             {"cell": "mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat", "primary": True, "median": 500.0,
              "n": 3, "thermal": ["nominal"], "engine_version": "abc1234",
              "reference": {"campaign": f"results/raw/{reference}", "median": 510.0} if reference else None,
              "ratio": 0.98 if reference else None}]}}
    if phase == "payload":
        s.update(anchor_phase=f"results/raw/{anchor_phase}", cells="matrices/dashboard-text-v1.cells",
                 cells_expected=2, cells_with_records=2)
    s.update(over)
    write(os.path.join(d, "SESSION.json"), json.dumps(s, indent=1))


def sitting(raw, n, payloads=("",), reference=None, names=False, failures=False, off_task=False):
    """One sitting of day n: its anchor phase and payloads -> [results/raw/<name>, …] (anchor first);
    off_task: the payloads' LiteRT-LM replies answer another question (the text screen fails them)."""
    date = f"2026-10-{n:02d}"
    base = f"{date}-dashboard-v1-m4max"
    anchor = f"{base}-anchor-mac"
    d = os.path.join(raw, anchor)
    session(d, "anchor", date, reference=reference if isinstance(reference, str) else None)
    cell_file(d, "mlx-swift", "mlx-community/Qwen3-0.6B-4bit", "abc1234")
    out = [anchor]
    for tag in payloads:
        name = f"{base}{'-' + tag if tag else ''}-mac"
        d = os.path.join(raw, name)
        ref = reference
        if isinstance(reference, dict):
            ref = reference.get(tag)
        session(d, "payload", date, anchor_phase=anchor, reference=ref)
        cell_file(d, "mlx-swift", "mlx-community/Qwen3-0.6B-4bit", "abc1234")
        cell_file(d, "litert-lm", "litert-community/Qwen3-1.7B", "v0.0.1",
                  **({"outputSample": OFF_TASK} if off_task else {}))
        if names:
            rec = mac_record("litert-lm", "litert-community/Qwen3-1.7B", "v0.0.1", 9, timestamp=at(d, 29),
                             provenance={"command": f"/Users/{USER}/code/edge-llm-bench/.build/yardstick run",
                                         "trace": f"/private/var/tmp/_bazel_{USER}/x"})
            write(os.path.join(d, "app-path-mac", "litert-lm_extra_run9.json"), json.dumps(rec, indent=1))
            write(os.path.join(d, "console.txt"),
                  f"yardstick: /Users/{USER}/code/edge-llm-bench/.build/dd-mac/yardstick\n"
                  f"appended to /private/tmp/x/-Users-{USER}-code-edge-llm-bench/s.jsonl\n"
                  f"-rw-r--r--  1 {USER}  staff  4096 Oct  1 02:00 model.bin\n")
            write(os.path.join(d, "sampler.dat"), b"\x00\x01" + f"/Users/{USER}/bin".encode() + b"\x00", "wb")
        if failures:
            write(os.path.join(d, "FAILURES.txt"), "FAIL litert-lm litert-community/Qwen3-1.7B short-chat rc=1\n")
        out.append(name)
    return ["results/raw/" + x for x in out]


# ---------------------------------------------------------------- (ix) the fast-forward before the commit

STUB_DRIVER = "import time\ntime.sleep(600)\n"
STUB_JOB = "import sys\nsys.exit(0 if sys.argv[1:] == ['auto', '--starts'] else 'only its start is asked here')\n"


def device_id_scrub_cases(tmp):
    """The scrub of this host's device ids (scripts/device_ids.py): with a stand-in ids file, an adb serial ->
    <serial>, a UDID or CoreDevice id -> <device-id> in the dirs' text files; a JSON record keeps every other value;
    a binary file and a dry run are left as they are."""
    import dashboard_post as dp
    print("--- the device id scrub (a stand-in ids file in the temp dir)")
    top = os.path.join(tmp, "idscrub")
    os.makedirs(top)
    sh(top, "git", "init", "-q")
    ids = os.path.join(tmp, "device_ids.json")
    write(ids, json.dumps({"phone": {"serial": "FAKESERIAL01"},
                           "fone": {"udid": "00000000-FAKEUDID0000001E", "coredevice": "FAKE0000-CORE-0000-0000-DEVICE000001"}}))
    d = os.path.join("results", "raw", "idscrub")
    txt, rec, blob = (os.path.join(top, d, n) for n in ("NOTES.md", "run.json", "trace.bin"))
    write(txt, "adb -s FAKESERIAL01 shell; devicectl --device FAKE0000-CORE-0000-0000-DEVICE000001; "
               "udid 00000000-FAKEUDID0000001E\n")
    write(rec, json.dumps({"serial": "FAKESERIAL01", "tok_s": 12.5, "ok": True, "n": None,
                           "ids": ["00000000-FAKEUDID0000001E"]}))
    write(blob, b"\0FAKESERIAL01", "wb")
    before = {p: open(p, "rb").read() for p in (txt, rec, blob)}
    old_env = os.environ.get("EDGE_LLM_BENCH_DEVICE_IDS")
    os.environ["EDGE_LLM_BENCH_DEVICE_IDS"] = ids
    try:
        dry = dp.scrub(top, [d], "USER", True)
        ok(dry[:2] == (2, 5) and all(open(p, "rb").read() == b for p, b in before.items()),
           f"dry run: 2 files and 5 places counted, nothing written ({dry[:2]})")
        got = dp.scrub(top, [d], "USER", False)
        text = open(txt).read()
        ok(got[:2] == (2, 5) and text == "adb -s <serial> shell; devicectl --device <device-id>; udid <device-id>\n",
           f"a text file: <serial> and <device-id> in place of the ids ({got[:2]}; {text.strip()[:70]})")
        r = json.load(open(rec))
        ok(r == {"serial": "<serial>", "tok_s": 12.5, "ok": True, "n": None, "ids": ["<device-id>"]},
           f"a JSON record: only the id strings changed ({r})")
        ok(open(blob, "rb").read() == before[blob], "a binary file keeps its bytes")
        # a logcat's short link, built here in two parts; the same letters in a reply stay
        link = "g" + "o/some-page"
        log, reply = (os.path.join(top, d, n) for n in ("run1_logcat.txt", "run1.decoded.txt"))
        write(log, f"E Flags: not registered. See {link}. path /data/{link} car{link} http://{link}/Sub-Page\n")
        write(reply, f"See {link}\n")
        got = dp.scrub(top, [d], "USER", False)
        ok(got[:2] == (1, 2) and open(reply).read() == f"See {link}\n"
           and open(log).read() == f"E Flags: not registered. See <link>. path /data/{link} car{link} <link>\n",
           f"a logcat's short link becomes <link>; a path, a longer word and a reply keep theirs ({got[:2]})")
        # the id of our own app in a launch log and in a record; an example's id and another app's id stay
        run, rec2 = (os.path.join(top, d, n) for n in ("run2.txt", "run2.json"))
        write(run, "Launched application with com.somebody.llmbench bundle identifier. com.example.llmbench com.somebody.notes\n")
        write(rec2, json.dumps({"app": "com.somebody.asrbench", "tok_s": 7.25}))
        got = dp.scrub(top, [d], "USER", False)
        ok(got == (2, 2, []) and json.load(open(rec2)) == {"app": "com.USER.asrbench", "tok_s": 7.25} and open(run).read()
           == "Launched application with com.USER.llmbench bundle identifier. com.example.llmbench com.somebody.notes\n",
           f"our own app's id reads com.USER.<app>; an example's and another app's id stay ({got})")
        ok(dp.scrub(top, [d], "USER", False) == (0, 0, []), "a second scrub finds nothing to change")
    finally:
        if old_env is None:
            os.environ.pop("EDGE_LLM_BENCH_DEVICE_IDS", None)
        else:
            os.environ["EDGE_LLM_BENCH_DEVICE_IDS"] = old_env


def checkout_tools(tmp):
    """What the cases with checkouts of their own (POSTS) make and read them with."""
    import dashboard_post as dp
    sw_on, sw_off = os.path.join(tmp, "switch-ff-on.json"), os.path.join(tmp, "switch-ff-off.json")
    write(sw_on, json.dumps({"push_bench": True, "push_page": False, "publish": False}))
    write(sw_off, json.dumps({"push_bench": False, "push_page": False, "publish": False}))
    summary_rel = os.path.join("results", "summary", "device-runs.csv")
    windows_dir = "results/raw/2026-10-19-dashboard-v1-winpc-windows"

    def repo(name):
        b, r, w = (os.path.join(tmp, name + s) for s in ("", ".git", "-winpc"))
        new_repo(b, r)
        write(os.path.join(b, ".gitignore"), "/logs/\n")
        write(os.path.join(b, "README.md"), "bench\n")
        write(os.path.join(b, "scripts", "build_summary.py"), STUB_BUILD_SUMMARY)
        write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_JOB)
        sh(b, sys.executable, "scripts/build_summary.py")
        commit_paths(b, "initial", ".gitignore", "README.md", "scripts", "results/summary")
        sh(tmp, "git", "clone", "-q", "-b", "main", r, w)
        for k, v in (("user.email", "winpc@example.com"), ("user.name", "winpc"), ("commit.gpgsign", "false")):
            sh(w, "git", "config", k, v)
        return b, r, w, os.path.join(b, "results", "raw")

    def win_commit(w, msg, files, summary=False):
        """One commit of the Windows lane's checkout, pushed to origin main -> its sha."""
        for p, text in files.items():
            write(os.path.join(w, p), text)
        if summary:
            sh(w, sys.executable, "scripts/build_summary.py")
        sh(w, "git", "add", "--", *files, *(["results/summary"] if summary else []))
        sh(w, "git", "commit", "-q", "-m", msg)
        sh(w, "git", "push", "-q", "origin", "main")
        return sh(w, "git", "rev-parse", "HEAD")

    def windows_results(w):
        return win_commit(w, "results/raw: a Windows sitting", {windows_dir + "/rec.jsonl": "{}\n"}, summary=True)

    def post_in(b, dirs, switch, *extra, env=None):
        # LC_ALL=C: the notes quote git's own refusal, which a translated git words otherwise
        p = _warm[0].run([os.path.join(b, d) for d in dirs] + ["--switch", switch] + list(extra), cwd=b,
                         env=dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, LC_ALL="C",
                                  **(env or {})))
        return p.returncode, p.stdout + p.stderr

    def last_row(b):
        with open(os.path.join(b, "logs", "dashboard-job", "autopilot-ledger.tsv")) as fh:
            lines = fh.read().splitlines()
        return dict(zip(lines[0].split("\t"), lines[-1].split("\t")))

    def rows_of(b):
        path = os.path.join(b, "logs", "dashboard-job", "autopilot-ledger.tsv")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return list(csv.DictReader(fh, delimiter="\t"))

    def untracked(b, path):
        """The file is there, and no commit of this checkout holds it."""
        rel = os.path.relpath(path, b)
        return os.path.exists(path) and f"?? {rel}" in porcelain(b)

    def at(b, name="HEAD"):
        return sh(b, "git", "rev-parse", name)

    def porcelain(b):
        p = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=b, capture_output=True, text=True)
        return set(p.stdout.splitlines())

    def page_fixture(name, publish=True):
        root = os.path.join(tmp, name)
        page, remote = os.path.join(root, "page"), os.path.join(root, "page.git")
        new_repo(page, remote)
        write(os.path.join(page, "build.py"), STUB_PAGE_BUILD)
        for c in dp.PAGE_CHECKS:
            write(os.path.join(page, c), STUB_CHECK)
        write(os.path.join(page, "tools", "publish_gcs.sh"), STUB_PUBLISH)
        for n in dp.PAGE_DATA:
            write(os.path.join(page, "dist", n), "old\n")
        commit_paths(page, "initial page", "build.py", "tools", "dist")
        switch = os.path.join(root, "switch.json")
        write(switch, json.dumps({"push_bench": True, "push_page": True,
                                  "publish": publish, "page_repo": page}))
        return page, remote, switch, os.path.join(root, "published.txt")

    return (sw_on, sw_off, summary_rel, windows_dir, repo, win_commit, windows_results,
            post_in, last_row, rows_of, at, porcelain, untracked, page_fixture)


def review_again_cases(tmp, tools):
    import dashboard_post as dp
    print("--- the post: a whole sitting is tried again when the checks or switches change")
    _, _, _, _, repo, _, _, post_in, _, rows_of, _, _, _, _ = tools
    b, _, _, raw = repo("review-again")
    switch = os.path.join(b, dp.SWITCH_REL)
    write(switch, "{}")
    names = lambda dirs: " ".join(map(os.path.basename, dirs))  # noqa: E731
    files = lambda dirs: [os.path.join(b, d, dp.REVIEW) for d in dirs]  # noqa: E731

    fixed, waiting, hand, legacy, old = (sitting(raw, n, failures=True) for n in (1, 2, 3, 4, 10))
    for dirs in (fixed, waiting, hand, legacy, old):
        rc, _ = post_in(b, dirs, switch)
        ok(rc == 1 and all(dp.reviewed_with(b, d) == dp.review_check(b) for d in dirs),
           f"{names(dirs)} was held with the checks and switches marked (exit {rc})")
    review = files(hand)[0]
    write(review, "Review the records first.\n")
    for path in files(legacy):
        with open(path) as fh:
            first, _, rest = fh.readline(), fh.readline(), fh.read()
        write(path, first + rest)
    ledger = os.path.join(b, dp.LOG_REL, dp.LEDGER_NAME)
    with open(ledger) as fh:
        head, *lines = fh.read().splitlines()
    long_ago = (datetime.date.today() - datetime.timedelta(days=dp.held.OPEN_DAYS + 1)).isoformat()
    at = head.split("\t").index("started")
    cells = [ln.split("\t") for ln in lines]
    for c in cells:
        if names(old) in c:
            c[at] = long_ago + c[at][10:]
    write(ledger, "\n".join([head, *map("\t".join, cells)]) + "\n")

    def next_post(n):
        before = len(rows_of(b))
        dirs = sitting(raw, n)
        rc, out = post_in(b, dirs, switch)
        return rc, [r["dirs"] for r in rows_of(b)[before:]][1:], out

    rc, retried, _ = next_post(5)
    ok(rc == 0 and not retried, f"the unchanged findings are left alone ({retried})")

    # The check's new exception applies to one sitting. The other failures still hold.
    rule = os.path.join(b, dp.ALLOW_REL)
    write(rule, f"failures\t{os.path.basename(fixed[1])}\t*\t0123abcd\tthe logged run was outside this sitting\n")
    write(os.path.join(b, "scripts", "checks.py"), "# The failures check uses the new exception.\n")
    commit_paths(b, "Correct the failures check for the logged run", dp.ALLOW_REL, "scripts/checks.py")
    rc, retried, _ = next_post(6)
    ok(rc == 0 and retried == [names(d) for d in (fixed, waiting)] and all(map(os.path.exists, files(legacy) + files(old)))
       and all(not os.path.exists(p) for p in files(fixed)) and open(review).read() == "Review the records first.\n",
       f"the repaired sitting goes out, unchanged failures still hold; a handwritten review, one that names no checks and a "
       f"sitting of {dp.held.OPEN_DAYS + 1} days ago stay as they are ({retried})")
    rc, retried, _ = next_post(7)
    ok(rc == 0 and not retried, f"the same causes are not tried a second time ({retried})")

    # Break the commit for the next post too. The older holds still get their turn once for the switch change.
    write(os.path.join(b, "ops", "autopilot", "switch.local.json"), '{"push_bench": false}')
    hook = os.path.join(b, ".git", "hooks", "commit-msg")
    write(hook, "#!/bin/sh\nexit 1\n")
    os.chmod(hook, 0o755)
    rc, retried, out = next_post(8)
    ok(rc == 1 and "not committed:" in out and retried == [names(waiting)],
       f"a commit refusal still tries the earlier holds when the local switch changes ({retried})")
    rc, retried, out = next_post(9)
    ok(rc == 1 and "not committed:" in out and not retried, f"the next refusal does not start another retry ({retried})")


def ff_cases(tmp, tools):
    """(ix): dashboard_post.fast_forward, each case in a bench checkout of its own with a bare remote and
    a second clone of it (another checkout whose pushes put origin/main ahead of this one's main: a
    results commit with its summary, and a script)."""
    import dashboard_post as dp
    import night_plan
    (sw_on, sw_off, summary_rel, windows_dir, repo, win_commit, windows_results,
     post_in, last_row, rows_of, at, porcelain, untracked, page_fixture) = tools

    print("--- (ix) which processes count as a sitting or a campaign driver (dashboard_post.driver_script)")
    for args, want in (
            ("/opt/homebrew/opt/python@3.14/bin/python3.14 /x/edge-llm-bench/scripts/dashboard_job.py auto",
             "/x/edge-llm-bench/scripts/dashboard_job.py"),
            ("python3 -u scripts/dashboard_job.py s26", "scripts/dashboard_job.py"),
            ("/usr/bin/env PYTHONUNBUFFERED=1 python3 ./bench matrix matrices/a.cells", "./bench"),
            ("/x/Python.app/Contents/MacOS/Python /x/android/bench/run_campaign.py m.cells", "/x/android/bench/run_campaign.py"),
            ("/bin/bash /x/scripts/bench_matrix_mac.sh run m.cells", "/x/scripts/bench_matrix_mac.sh"),
            ("python3 ./bench doctor --platform mac", None),
            ("claude --dangerously-skip-permissions --model x python3 scripts/dashboard_job.py auto", None),
            ("/bin/zsh -lc export PATH=x; cd /x && ./bench dashboard-job auto", None),
            ("gtimeout --kill-after=60 3600 /x/bench matrix m.cells", None),
            ("python3 /x/scripts/dashboard_post_selftest.py", None),
            ("/x/Python.app/Contents/MacOS/Python scripts/dashboard_job.py m4max --dry-run --no-retake", None),
            ("python3 ./bench matrix m.cells --platform mac --dry-run", None),
            ("python3 -X dev scripts/dashboard_job.py s26", "scripts/dashboard_job.py"),
            ("bash -eo pipefail scripts/bench_matrix_mac.sh run m.cells", "scripts/bench_matrix_mac.sh"),
            ("ssh build-host cd /x && python3 edit_run_cell.py tree/android/bench/run_cell.py", None),
            ("python3 -c pass scripts/dashboard_job.py", None),
            ("/usr/bin/python3 -B scripts/dashboard_job.py auto --no-retake --leftover windows", None),
            ("python3 android/bench/run_campaign.py m.cells --leftover windows", "android/bench/run_campaign.py"),
            ("python3 ./bench dashboard-job auto --only windows", "./bench"),
            ("git add scripts/dashboard_job.py android/bench/run_cell.py", None),
            ("nohup python3 scripts/dashboard_job.py auto", None),       # its child has a line of its own
            ("", None)):
        got = dp.driver_script(args)
        ok(got == want, f"driver_script({args[:70]}…) = {got}")
    # each one by its own file, so that a name that is misspelt or gone is seen here
    root = ROOT
    files = {}
    for folder in ("scripts", "scripts/why_slow", "android/bench", "android/ddp", "android/ddp-bench", "android/scripts", "ios/ddp"):
        files.update({name: f"{folder}/{name}" for name in os.listdir(os.path.join(root, folder))})
    lost = [name for name in dp.DRIVER_SCRIPTS if dp.driver_script(f"python3 -B {files.get(name)} --x") != files.get(name, name)]
    ok(not lost and len(dp.DRIVER_SCRIPTS) == 27 and {"tts_rtf_android.py", "endurance_cell.py", "run_local.sh"} <= set(dp.DRIVER_SCRIPTS),
       f"driver_script: the scripts that measure when they are started by hand count too ({len(dp.DRIVER_SCRIPTS)}; not: {lost})")
    posts = [dp.is_post(a) for a in ("python3 /x/scripts/dashboard_post.py d", "python3 -X dev scripts/dashboard_post.py d", "vim scripts/dashboard_post.py",
                                     "python3 scripts/dashboard_post_selftest.py", "ssh build-host python3 scripts/dashboard_post.py d", "")]
    ok(posts == [True, True, False, False, False, False], f"is_post: only a process that runs dashboard_post.py ({posts})")
    blank = os.path.join(tmp, "a  bench", "dashboard_post.py")
    write(blank, "")
    ok(dp.is_post(f"python3 {blank} results/raw/d"), "is_post: a post under a path with a blank is one")

    print("--- (ix) a: origin/main 2 commits ahead, the disk summary the sitting's rebuild: fast-forward, commit, push")
    b, r, w, raw = repo("ff-a")
    h0 = at(b)
    windows_results(w)
    w2 = win_commit(w, "windows: a runner script", {"scripts/run_windows_matrix.py": "# windows\n"})
    s = sitting(raw, 20)
    # the checkout as a sitting leaves it: another job's staged record, untracked dir and unstaged edit,
    # and results/summary rebuilt on disk from every dir there (./bench matrix)
    write(os.path.join(raw, "2026-10-18-other-lane-staged-mac", "rec.jsonl"), "{}\n")
    sh(b, "git", "add", "--", "results/raw/2026-10-18-other-lane-staged-mac")
    write(os.path.join(raw, "2026-10-18-other-lane-untracked-mac", "rec.jsonl"), "{}\n")
    write(os.path.join(b, "README.md"), "bench, edited by another lane\n")
    sh(b, sys.executable, "scripts/build_summary.py")
    lane = {" M README.md", "A  results/raw/2026-10-18-other-lane-staged-mac/rec.jsonl",
            "?? results/raw/2026-10-18-other-lane-untracked-mac/rec.jsonl"}
    ok(" M results/summary/device-runs.csv" in porcelain(b) and lane <= porcelain(b),
       "a: the disk summary modified (the sitting's rebuild, as at 2026-11-07 08:06), the other lane's files there")
    foreign = os.path.join(tmp, "ff-foreign", "scripts", "dashboard_job.py")
    write(foreign, STUB_DRIVER)
    other = subprocess.Popen([sys.executable, foreign])    # another checkout's sitting: not this one's
    # and a process whose argument is not valid UTF-8: the probe reads past it (2026-12-23, it raised)
    cut = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", b"cut \xf0(off"])
    try:
        seen = dp.running_drivers(os.path.dirname(os.path.dirname(foreign))) or []
        ok([what for p, what in seen if p == other.pid] == ["scripts/dashboard_job.py"] and dp.running_drivers(b) == [],
           f"a: the probe finds the other checkout's driver there ({seen}) and none in this checkout")
        for ends in ("", "kill", "kill and wait"):      # a driver started with a relative path, and its working directory cannot be read
            near = subprocess.Popen([sys.executable, "scripts/dashboard_job.py"], cwd=os.path.dirname(os.path.dirname(foreign)))

            def unread(pid, near=near, ends=ends):
                if ends and pid == near.pid:
                    near.kill()
                    if ends == "kill":              # nobody has read its exit yet
                        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
                    else:
                        near.wait()
                return None
            with patch.object(dp, "process_cwd", unread):
                seen = [what for p, what in dp.running_drivers(b) or [] if p == near.pid]
            near.kill()
            near.wait()
            ok(seen == ([] if ends else ["scripts/dashboard_job.py (its working directory unread)"]),
               f"a: a driver whose working directory cannot be read {'has ended meanwhile: none' if ends else 'counts'} ({seen})")
        sh(b, "git", "fetch", "-q", "origin")
        rc, out = post_in(b, s, sw_on, "--dry-run")
        ok(rc == 0 and at(b) == h0 and f"would fast-forward main {h0[:8]}..{w2[:8]} (2 commits) before the commit" in out
           and " M results/summary/device-runs.csv" in porcelain(b),
           f"a: --dry-run says it would fast-forward, moves nothing (exit {rc})")
        rc, out = post_in(b, s, sw_on)
    finally:
        for p in (other, cut):
            p.kill()
            p.wait()
    row, head = last_row(b), at(b)
    phrase = f"fast-forwarded main {h0[:8]}..{w2[:8]} (2 commits) before the commit"
    ok(rc == 0 and at(b, "HEAD~1") == w2 and remote_main(r) == head,
       f"a: exit {rc}, the commit on origin's tip {w2[:8]}, pushed (another checkout's driver running)")
    ok(phrase in row["note"] and phrase in out, f"a: the ledger note and the log say '{phrase}'")
    ok(row["push_bench"] == f"pushed bench {w2[:8]}..{head[:8]} (1 commit)", f"a: the push column: {row['push_bench']}")
    summary = sh(b, "git", "show", "HEAD:results/summary/device-runs.csv")
    ok(all(d in summary for d in s) and windows_dir in summary and "other-lane" not in summary
       and open(os.path.join(b, summary_rel)).read().strip() == summary,
       "a: the committed summary holds origin's Windows rows and the sitting's, none of the other lane's; the disk reads it")
    ok(os.path.exists(os.path.join(b, "scripts", "run_windows_matrix.py")) and lane <= porcelain(b)
       and open(os.path.join(b, "README.md")).read() == "bench, edited by another lane\n",
       "a: origin's files in the working tree; the other lane's staged, untracked and edited files as they were")

    print("--- (ix) a2: a job that cannot start stays off the checkout, also after the push")
    for broken in (True, False):
        b, r, w, raw = repo(f"ff-a{int(broken)}")
        base = at(b)
        w1 = win_commit(w, "scripts: a change", {"scripts/dashboard_job.py": "import no_such_module\n"} if broken else {"scripts/other.py": "# x\n"})
        s = sitting(raw, 28)
        sh(b, sys.executable, "scripts/build_summary.py")
        rc, out = post_in(b, s, sw_on)
        row, head, sent = last_row(b), at(b), remote_main(r)
        said = "does not start here (exit 1): ModuleNotFoundError: No module named 'no_such_module'"
        ok(rc == 0 and sent == row["bench_commit"] and at(b, sent + "~1") == w1
           and all(d in sh(b, "git", "show", sent + ":" + summary_rel) for d in s)
           and at(b, "HEAD~1") == (base if broken else w1) and (sent != head) == broken
           and (all(f"{c[:8]} {said}" in row["note"] for c in (w1, sent)) if broken else "does not start" not in row["note"]),
           f"a2: exit {rc}, pushed, the checkout runs the job ({row['note'][-170:]})")

    print("--- (ix) a3: where only results differ, the move needs no trial of the job")
    b, r, w, raw = repo("ff-a3")
    head = at(b)
    for name, files, tried in (("results", {"results/raw/2026-10-01-made-up/note.txt": "x\n"}, False), ("code", {"scripts/other.py": "# x\n"}, True)):
        w1 = win_commit(w, f"{name}: a change", files)
        sh(b, "git", "fetch", "-q", "origin")
        calls, real = [], dp.start_error
        dp.start_error = lambda *a, **k: calls.append(1) or None
        try:
            said = dp.does_not_start(b, w1)
        finally:
            dp.start_error = real
        ok(said is None and bool(calls) == tried, f"a3: {name}: tried {len(calls)} times, said {said}")

    print("--- (ix) b: origin's commit changes a file the checkout holds an edit of: no fast-forward, the results go out all the same")
    b, r, w, raw = repo("ff-b")
    h0 = at(b)
    w1 = win_commit(w, "results/raw: a Windows sitting, and a README line",
                    {windows_dir + "/rec.jsonl": "{}\n", "README.md": "bench\nwindows\n"}, summary=True)
    s = sitting(raw, 21)
    write(os.path.join(b, "README.md"), "bench, edited by another lane\n")
    sh(b, sys.executable, "scripts/build_summary.py")
    rc, out = post_in(b, s, sw_on)
    row = last_row(b)
    out_there = remote_main(r)
    ok(rc == 0 and at(b, "HEAD~1") == h0 and out_there == row["bench_commit"] != at(b) and at(b, out_there + "~1") == w1
       and windows_dir not in sh(b, "git", "show", "HEAD:" + summary_rel)
       and all(d in sh(b, "git", "show", f"{out_there}:{summary_rel}") for d in [windows_dir, *s]),
       f"b: exit {rc}, the commit on the HEAD it found ({h0[:8]}), and on origin/main the same results beside the other checkout's")
    ok(f"no fast-forward of main {h0[:8]}..{w1[:8]} (1 commit): git refused it (" in row["note"] and "README.md" in row["note"]
       and row["push_bench"].startswith("pushed bench "), f"b: the note names git's refusal and the file ({row['note'][:150]})")
    ok(open(os.path.join(b, "README.md")).read() == "bench, edited by another lane\n" and " M README.md" in porcelain(b),
       "b: the other lane's edit as it was, unstaged")

    print("--- (ix) b2: origin's commit adds a file where an untracked one sits: no fast-forward")
    b, r, w, raw = repo("ff-b2")
    h0 = at(b)
    w1 = windows_results(w)
    s = sitting(raw, 22)
    write(os.path.join(b, windows_dir, "rec.jsonl"), '{"a copy": 1}\n')
    rc, out = post_in(b, s, sw_on)
    row = last_row(b)
    ok(rc == 0 and at(b, "HEAD~1") == h0 and at(b, remote_main(r) + "~1") == w1 and "untracked working tree files would be overwritten" in row["note"]
       and f"git refused it ({windows_dir}/rec.jsonl lies here in no commit and is not what {w1[:8]} brings;" in row["note"]
       and open(os.path.join(b, windows_dir, "rec.jsonl")).read() == '{"a copy": 1}\n',
       f"b2: exit {rc}, no fast-forward, the untracked file as it was, and the note names it ({row['note'][-260:]})")

    print("--- (ix) c: main holds a lane's local commit: no fast-forward, refused as before")
    b, r, w, raw = repo("ff-c")
    w1 = win_commit(w, "windows: a runner script", {"scripts/run_windows_matrix.py": "# windows\n"})
    write(os.path.join(b, "lane.txt"), "a lane's local commit\n")
    sh(b, "git", "add", "--", "lane.txt")
    sh(b, "git", "commit", "-q", "-m", "a lane's local commit, not pushed", "--", "lane.txt")
    lane_commit = at(b)
    s = sitting(raw, 23)
    rc, out = post_in(b, s, sw_on)
    row = last_row(b)
    ok(rc == 1 and at(b, "HEAD~1") == lane_commit and remote_main(r) == w1
       and f"no fast-forward of main {lane_commit[:8]}..{w1[:8]} (1 commit): main holds 1 commit origin/main lacks "
           f"(first {lane_commit[:8]}): a person merges" in row["note"]
       and row["push_bench"].startswith(f"push refused: origin/main {w1[:8]} is not an ancestor"),
       f"c: exit {rc}, the commit on the lane's, origin untouched, the note says why ({row['note'][-110:]})")

    print("--- (ix) d: a sitting runs from this checkout: no fast-forward")
    b, r, w, raw = repo("ff-d")
    h0 = at(b)
    w1 = windows_results(w)
    s = sitting(raw, 24)
    write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_DRIVER)
    drv = subprocess.Popen([sys.executable, "scripts/dashboard_job.py"], cwd=b)   # relative: read from its cwd
    try:
        cwd = dp.process_cwd(drv.pid)
        ok(cwd is not None and os.path.realpath(cwd) == os.path.realpath(b),
           f"d: the relative driver's working directory read ({cwd})")
        rc, out = post_in(b, s, sw_on)
    finally:
        drv.kill()
        drv.wait()
    row = last_row(b)
    ok(rc == 0 and at(b, "HEAD~1") == h0 and at(b, remote_main(r) + "~1") == w1
       and f"no fast-forward of main {h0[:8]}..{w1[:8]} (1 commit): a sitting or a campaign driver runs from this "
           f"checkout (pid {drv.pid}: scripts/dashboard_job.py)" in row["note"],
       f"d: exit {rc}, the commit on the HEAD it found, the note names the driver ({row['note'][-120:]})")

    print("--- (ix) d2: what a finished firing left running (--leftover) holds no post; a real sitting beside it does")
    for sits in (False, True):
        b, r, w, raw = repo(f"ff-d2 {int(sits)}")       # a checkout under a path with a blank
        h0 = at(b)
        w1 = windows_results(w)
        s = sitting(raw, 24)
        write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_DRIVER)
        run = [subprocess.Popen([sys.executable, script, "auto", *more], cwd=b) for script, *more in (
            [["scripts/dashboard_job.py", "--no-retake", "--leftover", "windows"]]
            + ([[os.path.join(b, "scripts", "dashboard_job.py"), "--only", "s26"]] if sits else []))]
        try:
            rc, out = post_in(b, s, sw_on)
        finally:
            for one in run:
                one.kill()
                one.wait()
        row = last_row(b)
        if sits:
            ok(rc == 0 and at(b, "HEAD~1") == h0 and at(b, remote_main(r) + "~1") == w1
               and f"(pid {run[1].pid}: scripts/dashboard_job.py auto --only s26)" in row["note"],
               f"d2: a sitting beside a leftover: exit {rc}, no fast-forward, the note names the sitting ({row['note'][-120:]})")
        else:
            ok(rc == 0 and at(b, "HEAD~1") == w1 and remote_main(r) == at(b),
               f"d2: a leftover alone: exit {rc}, fast-forwarded, committed and pushed ({row['note'][:120]})")

    print("--- (ix) e: fast-forwarded, then held: the disk summary put back byte for byte")
    b, r, w, raw = repo("ff-e")
    h0 = at(b)
    w1 = windows_results(w)
    s = sitting(raw, 25)
    anchor_session = os.path.join(b, s[0], "SESSION.json")
    sess = json.load(open(anchor_session))
    sess["reason"] = "anchor nominal, 3% faster than the newest session"
    write(anchor_session, json.dumps(sess, indent=1))
    sh(b, sys.executable, "scripts/build_summary.py")
    with open(os.path.join(b, summary_rel), "rb") as fh:
        disk = fh.read()
    rc, out = post_in(b, s, sw_on)
    row = last_row(b)
    with open(os.path.join(b, summary_rel), "rb") as fh:
        after = fh.read()
    ok(rc == 1 and at(b) == w1 and not row["bench_commit"] and remote_main(r) == w1
       and f"fast-forwarded main {h0[:8]}..{w1[:8]} (1 commit) before the commit" in row["note"]
       and "held: the generated message carries a percentage" in row["note"],
       f"e: exit {rc}, main at origin's tip, nothing committed, the note says both ({row['note'][:90]}…)")
    ok(after == disk and "put back the 1 results/summary file(s) set aside for the fast-forward" in out
       and " M results/summary/device-runs.csv" in porcelain(b),
       "e: the disk summary is the sitting's rebuild again, byte for byte (modified against the new HEAD)")

    print("--- (ix) e2: the disk summary staged as well: fast-forwarded and committed all the same")
    b, r, w, raw = repo("ff-e2")
    h0 = at(b)
    w1 = windows_results(w)
    s = sitting(raw, 25)
    sh(b, sys.executable, "scripts/build_summary.py")
    sh(b, "git", "add", "results/summary")
    rc, out = post_in(b, s, sw_on)
    row = last_row(b)
    ok(rc == 0 and at(b, "HEAD~1") == w1 and remote_main(r) == at(b) and not any("results/summary" in ln for ln in porcelain(b))
       and f"fast-forwarded main {h0[:8]}..{w1[:8]} (1 commit) before the commit" in row["note"],
       f"e2: exit {rc}, on origin's tip before the commit, pushed, nothing of the summary left staged ({row['note'][:120]})")

    print("--- (ix) f: push_bench off: not tried, the commit on the HEAD it found")
    b, r, w, raw = repo("ff-f")
    h0 = at(b)
    w1 = win_commit(w, "windows: a runner script", {"scripts/run_windows_matrix.py": "# windows\n"})
    s = sitting(raw, 26)
    rc, out = post_in(b, s, sw_off)
    row = last_row(b)
    ok(rc == 0 and at(b, "HEAD~1") == h0 and remote_main(r) == w1 and "fast-forward: not tried (push_bench off" in out
       and "fast-forward" not in row["note"] and row["push_bench"].startswith("would push bench"),
       f"f: exit {rc}, no fast-forward, the ledger as before ({row['push_bench'][:60]})")

    print("--- (ix) g: a job worktree's own branch: not tried unless DASHBOARD_POST_FF_BRANCHES names it")
    for named in (False, True):
        b, r, w, raw = repo(f"ff-g{int(named)}")
        sh(b, "git", "switch", "-q", "-c", "weekly-job")
        h0 = at(b)
        w1 = win_commit(w, "windows: a runner script", {"scripts/run_windows_matrix.py": "# windows\n"})
        s = sitting(raw, 27 + int(named))
        old = os.environ.get("DASHBOARD_POST_FF_BRANCHES")
        os.environ["DASHBOARD_POST_FF_BRANCHES"] = "other, weekly-job" if named else ""
        try:
            rc, out = post_in(b, s, sw_on)
        finally:
            if old is None:
                os.environ.pop("DASHBOARD_POST_FF_BRANCHES", None)
            else:
                os.environ["DASHBOARD_POST_FF_BRANCHES"] = old
        row = last_row(b)
        if named:
            ok(rc == 0 and at(b, "HEAD~1") == w1 and remote_main(r) == at(b)
               and f"fast-forwarded weekly-job {h0[:8]}..{w1[:8]} (1 commit) before the commit" in row["note"],
               f"g: named: the branch fast-forwarded, the commit on origin's tip and pushed ({row['note'][:90]})")
        else:
            ok(at(b, "HEAD~1") == h0 and remote_main(r) == w1
               and "fast-forward: not tried (the checkout is on weekly-job, not main)" in out
               and "push refused" in row["push_bench"],
               f"g: not named: not tried, the push refused as before ({row['push_bench'][:70]})")



def stopped_cases(tmp, tools):
    """What the pre-push hook stops stays here, and goes out once the hook lets it through."""
    import dashboard_post as dp
    (sw_on, sw_off, summary_rel, windows_dir, repo, win_commit, windows_results,
     post_in, last_row, rows_of, at, porcelain, untracked, page_fixture) = tools

    print("--- the pre-push hook is asked before the commit: what it stops is held by itself")
    asks = ("#!/bin/sh\nwhile read -r l new r old; do\n"
            "  git diff $old $new -- results/raw | grep -q '^+.*a stopped line' && { seq 1 90; echo 'stopped: one line'; seq 91 99; exit 1; }\ndone\nexit 0\n")
    for case in ("held", "older", "off"):
        b, r, w, raw = repo(f"asked-{case}")
        write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
        commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py")
        sh(b, "git", "push", "-q", "origin", "main")
        base = at(b)
        sw = os.path.join(tmp, f"asked-{case}.json")
        write(sw, json.dumps({"push_bench": case != "off", "push_page": False, "publish": False}))
        hook = os.path.join(b, ".git", "hooks", "pre-push")
        write(hook, asks)
        os.chmod(hook, 0o755)
        first, second = sitting(raw, 20), sitting(raw, 21)
        stopped = os.path.join(b, first[0], "notes.txt")
        write(stopped, "a stopped line\n")
        if case == "older":     # it lies in a commit already, one made while nothing was pushed
            off = os.path.join(tmp, "asked-older-off.json")
            write(off, json.dumps({"push_bench": False, "push_page": False, "publish": False}))
            post_in(b, first, off)
            remote0, first = remote_main(r), second
        rc1, _ = post_in(b, first, sw)
        row1, after1, review = last_row(b), at(b), os.path.join(b, first[0], "REVIEW.md")
        if case == "held":
            told = open(review).read() if os.path.exists(review) else ""
            rc2, _ = post_in(b, second, sw)
            ok(rc1 == 1 and after1 == base and "stopped: one line" in row1["note"] and "stopped: one line" in told
               and rc2 == 0 and remote_main(r) == at(b) != base and at(b, "HEAD^") == base,
               f"asked: the sitting it stops is held with the reason and leaves no commit, the next one is pushed "
               f"({rc1}, {row1['note'][:90]!r}; {rc2}, {last_row(b)['push_bench']})")
            os.remove(stopped)
            rc3, _ = post_in(b, first, sw)
            ok(rc3 == 0 and remote_main(r) == at(b) and not os.path.exists(review),
               f"asked: without the line the held sitting goes out ({rc3}, {last_row(b)['push_bench']})")
        elif case == "older":
            old, told = rows_of(b)[-2], os.path.join(b, os.path.dirname(stopped[len(b) + 1:]), "REVIEW.md")
            ok(rc1 == 0 and remote_main(r) == after1 and at(b, "HEAD^") == remote0 and not os.path.exists(review),
               f"asked: a line in an older commit is not this sitting's: it goes out alone ({rc1}, {row1['push_bench']})")
            ok(old["dirs"].split()[0] in stopped and "is off main again: the pre-push check stops it: stopped: one line" in old["note"]
               and "    98" in open(told).read() and untracked(b, stopped), f"asked: the older one is held, its files stay ({old['note'][:120]})")
        else:
            ok(rc1 == 0 and after1 != base, f"asked: not where nothing is pushed ({rc1}, {row1['push_bench'][:60]})")

    print("--- main moves on while a sitting runs from the checkout: what it dropped since is no new line of the results")
    b, r, w, raw = repo("asked-moved")
    write(os.path.join(b, "scripts", "old.py"), "# a stopped line\n")        # on main already
    commit_paths(b, "add a script", "scripts/old.py")
    sh(b, "git", "push", "-q", "origin", "main")
    sh(w, "git", "pull", "-q")
    h0, moved = at(b), win_commit(w, "change the script", {"scripts/old.py": "# another line\n"})
    hook = os.path.join(b, ".git", "hooks", "pre-push")
    write(hook, asks.replace(" -- results/raw", ""))
    os.chmod(hook, 0o755)
    first, second, third = (sitting(raw, day) for day in (20, 21, 22))
    write(os.path.join(b, third[0], "notes.txt"), "a stopped line\n")
    write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_DRIVER)
    drv = subprocess.Popen([sys.executable, "scripts/dashboard_job.py"], cwd=b)
    try:
        rc1, _ = post_in(b, first, sw_on)
        mine = at(b)
        rc2, _ = post_in(b, second, sw_on)
        there, both = sh(b, "git", "ls-tree", "-r", "--name-only", remote_main(r), "results/raw"), at(b)
        rc3, _ = post_in(b, third, sw_on)
    finally:
        drv.kill()
        drv.wait()
    notes = [row["note"] for row in rows_of(b)]
    ok(rc1 == rc2 == 0 and at(b, f"{mine}^") == h0 and at(b, f"{both}^") == mine and all(d + "/" in there for d in first + second)
       and sh(b, "git", "merge-base", moved, remote_main(r)) == moved and not any("off main again" in note for note in notes)
       and not any(os.path.exists(os.path.join(b, d, "REVIEW.md")) for d in first + second),
       f"moved: a commit that went out replayed stays on the branch, and nobody is asked about it ({rc1}, {rc2}, {[note[-90:] for note in notes[:2]]})")
    ok(rc3 == 1 and "stopped: one line" in notes[-1] and third[0] + "/" not in sh(b, "git", "ls-tree", "-r", "--name-only", remote_main(r), "results/raw"),
       f"moved: a line of its own is stopped as before ({rc3}, {notes[-1][:80]})")

    print("--- a commit the hook stops after all, and the held sitting tried again")
    b, r, w, raw = repo("again")
    ruled = os.path.join(tmp, "again.words")      # the lines the hook stops: they can change between two posts, and between the question and the push
    hook = os.path.join(b, ".git", "hooks", "pre-push")
    write(hook, f"#!/bin/sh\nwhile read -r l new r old; do\n  [ -e {ruled}.push ] && [ \"$l\" = \"$new\" ] && [ ! -e {ruled}.asked ] && {{ touch {ruled}.asked; exit 0; }}\n"
          f"  git diff $old $new -- results/raw | grep '^+' | grep -qf {ruled} && {{ echo 'stopped: one line'\n"
          f"    [ -e {ruled}.kill ] && {{ rm {ruled}.kill; kill -9 $(ps -o ppid= -p $PPID); }}; exit 1; }}\ndone\nexit 0\n")
    os.chmod(hook, 0o755)

    def names(s):
        return " ".join(os.path.basename(d) for d in s)

    def night(n, word=""):
        """The sitting of day n, with a line in its folder, posted as a night posts it -> (its dirs, exit code, the ledger's new lines)."""
        s = sitting(raw, n)
        write(os.path.join(b, s[0], "notes.txt"), word + "\n")
        before = len(rows_of(b))
        return s, post_in(b, s, sw_on)[0], rows_of(b)[before:]

    def yesterday():
        """Every ledger line of this checkout becomes one of the day before."""
        path = os.path.join(b, "logs", "dashboard-job", "autopilot-ledger.tsv")
        with open(path) as fh:
            text = fh.read()
        write(path, re.sub(r"(?m)^20\d\d-\d\d-\d\d", "2026-01-01", text))

    def out(*sittings):
        """Which of these sittings origin's main holds."""
        held = sh(b, "git", "--git-dir", r, "ls-tree", "-r", "--name-only", "main", "results/raw")
        return [s[0] + "/" in held for s in sittings]
    write(ruled, "red\n")
    write(ruled + ".push", "")
    base = at(b)
    one, rc, rows = night(1, "red")
    ok(rc == 1 and at(b) == base and rows[-1]["push_bench"].startswith("push failed: stopped") and "is off main again: the pre-push check stops it" in rows[-1]["note"]
       and len(rows) == 1 and untracked(b, os.path.join(b, one[0], "notes.txt")) and os.path.exists(os.path.join(b, one[0], "REVIEW.md")),
       f"again: refused at the push itself: the commit is off main again, one ledger line, the files stay ({rc}, {rows[-1]['note'][:110]})")
    os.remove(ruled + ".push")
    two, rc, rows = night(2)
    ok(rc == 0 and out(one, two) == [False, True] and len(rows) == 1, f"again: the next sitting goes out by itself, the held one is not tried twice a day ({rc}, {len(rows)} line)")
    w1 = (sh(w, "git", "pull", "-q"), win_commit(w, "another commit", {"other.txt": "x\n"}))[1]
    with open(os.path.join(b, "logs", "dashboard-job", "autopilot-ledger.tsv"), "r+") as fh:      # a try of it that waited too long for another post
        cols = fh.readline().rstrip("\n").split("\t")
        fh.seek(0, 2)
        fh.write("\t".join({"started": "2026-01-02 02:00:00", "dirs": names(one), "note": "busy: another post holds the lock"}.get(c, "") for c in cols) + "\n")
    yesterday()
    three, rc, rows = night(3)
    ok(rc == 0 and out(one, three) == [False, True] and [x["dirs"] for x in rows] == [names(three), names(one)] and "stops it" in rows[1]["note"]
       and sh(b, "git", "merge-base", "HEAD", w1) == w1, "again: the day after it is tried behind the next one, stopped once more, and main follows origin meanwhile")
    yesterday()
    write(ruled, "blue\n")
    four, rc, rows = night(4)
    ok(rc == 0 and out(one, four) == [True, True] and [x["dirs"] for x in rows] == [names(four), names(one)] and rows[1]["push_bench"].startswith("pushed")
       and not os.path.exists(os.path.join(b, one[0], "REVIEW.md")) and at(b) == remote_main(r), "again: once the hook lets it through it goes out behind the next one, by itself")
    # two sittings nobody could push (the remote away), then the hook learns a word of the older one: the younger one goes out
    os.rename(r, r + ".away")
    five, rc5, _ = night(5, "green")
    six, rc6, _ = night(6)
    os.rename(r + ".away", r)
    kept = sh(b, "git", "rev-list", "--count", f"{remote_main(r)}..HEAD")
    write(ruled, "green\n")
    seven, rc, rows = night(7)
    ok((rc5, rc6, kept) == (1, 1, "2"), f"again: a remote that is away takes no commit off main ({rc5}, {rc6}, {kept})")
    ok(rc == 0 and out(five, six, seven) == [False, True, True] and [x["dirs"] for x in rows] == [names(six), names(five), names(seven), names(six)],
       f"again: of two waiting commits only the one with the word stays back ({rc}, {out(five, six, seven)}, {[x['dirs'][:10] for x in rows]})")
    eight, review = sitting(raw, 8), os.path.join(b, five[0], "REVIEW.md")
    yesterday()
    rc, _ = post_in(b, eight, sw_on, "--alone")
    ok(rc == 0 and rows_of(b)[-1]["dirs"] == names(eight), "again: --alone tries no other")
    write(ruled, "blue\n")
    write(review, "kept back: a note of a person\n")
    yesterday()
    nine, rc, rows = night(9)
    ok(rc == 0 and out(five, nine) == [False, True] and len(rows) == 1 and open(review).read().startswith("kept back"),
       "again: a sitting whose REVIEW.md is a person's note stays back, though the hook would let it through")
    ten, rc, _ = night(10, "blue")
    write(ruled, "red\n")
    sh(b, "git", "add", "--", *ten)
    sh(b, "git", "commit", "-qm", "results by hand", "--", *ten)
    sh(b, "git", "push", "-q", "origin", "main")
    yesterday()
    eleven, rc2, rows = night(11)
    ok((rc, rc2) == (1, 0) and out(ten, eleven) == [True, True] and [x["dirs"] for x in rows] == [names(eleven)],
       f"again: a held sitting that was committed by hand is not posted again ({rc}, {rc2}, {len(rows)} line)")
    # the remote away: two nights stay here. The first one reaches it from another clone, and only then this checkout asks again
    os.rename(r, r + ".away")
    twelve, rc12, _ = night(12, "yellow")
    first = at(b)
    sh(w, "git", "fetch", "-q", b, "main")
    write(ruled, "yellow\n")
    thirteen, rc13, _ = night(13)
    kept = sh(b, "git", "rev-list", "--count", f"{first}^..HEAD")
    os.rename(r + ".away", r)
    sh(w, "git", "push", "-q", "origin", f"{first}:refs/heads/main")
    fourteen, rc, rows = night(14)
    ok((rc12, rc13, kept) == (1, 1, "2"), f"again: while origin does not answer nothing goes off main, whatever the hook says ({rc12}, {rc13}, {kept})")
    ok(rc == 0 and out(twelve, thirteen, fourteen) == [True] * 3 and len(rows) == 1 and at(b) == remote_main(r)
       and not os.path.exists(os.path.join(b, twelve[0], "REVIEW.md")),
       f"again: a commit origin has by now stays, though the hook stops its line ({rc}, {out(twelve, thirteen, fourteen)}, {rows[-1]['note'][:120]})")
    write(ruled, "black\n")
    fifteen, _, _ = night(15, "black")
    yesterday()
    write(ruled + ".kill", "")        # the second try of it is killed while the hook is asked
    _, rc, rows = night(16)
    note = os.path.exists(os.path.join(b, fifteen[0], "REVIEW.md"))
    ok(rc == 0 and len(rows) == 1 and note and not os.path.exists(ruled + ".kill"),
       f"again: a second try that is killed leaves the note, and no ledger line ({rc}, {len(rows)} line, note {note})")
    yesterday()
    write(ruled, "white\n")
    seventeen, rc, rows = night(17)
    files = sh(b, "git", "--git-dir", r, "ls-tree", "-r", "--name-only", "main", "results/raw")
    ok(rc == 0 and [x["dirs"] for x in rows] == [names(seventeen), names(fifteen)] and out(fifteen, seventeen) == [True, True]
       and f"{fifteen[0]}/notes.txt" in files and f"{fifteen[0]}/REVIEW.md" not in files and not os.path.exists(os.path.join(b, fifteen[0], "REVIEW.md")),
       f"again: it is posted again all the same, and the note is in no commit ({rc}, {len(rows)} lines)")

    print("--- a post plans no nights: the phone's next run waits for it")
    b, r, w, raw = repo("night-plan")
    write(os.path.join(b, "scripts", "gap_fill.py"), STUB_NIGHTS)
    commit_paths(b, "a maker of the night plan", "scripts/gap_fill.py")
    rc, out = post_in(b, sitting(raw, 12), sw_off)
    ok(rc == 0 and dp.results_commit(b, at(b)) and not os.path.exists(os.path.join(b, "asked.txt")),
       f"a post that commits a sitting does not start scripts/gap_fill.py (exit {rc}, {last_row(b)['note'][:120]})")


def moved_cases(tmp, tools):
    """Origin moves on while a post sends the results or the page."""
    import dashboard_post as dp
    (sw_on, sw_off, summary_rel, windows_dir, repo, win_commit, windows_results,
     post_in, last_row, rows_of, at, porcelain, untracked, page_fixture) = tools

    print("--- bench push recovery: origin advances during the commit or push")
    for case in ("disjoint", "overlap", "repeated"):
        overlap = case == "overlap"
        b, r, w, raw = repo(f"bench-recovery-{case}")
        s = sitting(raw, 20)
        write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
        commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py")
        sh(w, "git", "pull", "-q", "--ff-only", "origin", "main")
        base = at(b)
        write(os.path.join(w, windows_dir, "rec.jsonl"), "{}\n")
        if overlap:
            write(os.path.join(w, s[0], "SESSION.json"), '{"remote": true}\n')
        sh(w, sys.executable, "scripts/build_summary.py")
        sh(w, "git", "add", "results")
        sh(w, "git", "commit", "-qm", "Windows results during the bench commit")
        target = at(w)
        # The overlap case advances during the commit; the others advance after push's fetch.
        # For repeated advances make a fresh remote-only change on every push attempt.
        hook = os.path.join(b, ".git", "hooks", "pre-commit" if overlap else "pre-push")
        script = ("#!/usr/bin/env python3\nimport os, subprocess, sys\n"
                  f"repo = {w!r}\n"
                  "env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}\n"
                  "def git(*args):\n    subprocess.check_call(['git', '-C', repo, *args], env=env)\n")
        if not overlap:     # the question before the commit is no push yet: the first time the hook runs
            script += (f"asked = {hook + '.asked'!r}\n"
                       "if not os.path.exists(asked):\n    open(asked, 'w').close()\n    sys.exit(0)\n")
        if case == "repeated":
            script += ("with open(os.path.join(repo, 'remote-advance.txt'), 'a') as f:\n"
                       "    f.write('advance\\n')\n"
                       "git('add', 'remote-advance.txt')\ngit('commit', '-qm', 'another remote advance')\n")
        write(hook, script + "git('push', '-q', 'origin', 'main')\n")
        os.chmod(hook, 0o755)
        write(os.path.join(raw, "other-lane-staged", "rec.jsonl"), "{}\n")
        sh(b, "git", "add", "results/raw/other-lane-staged")
        write(os.path.join(raw, "other-lane-untracked", "rec.jsonl"), "{}\n")
        write(os.path.join(b, "README.md"), "another lane's edit\n")
        page, pr, sw, marker = page_fixture(f"bench-recovery-page-{case}")
        page_base = at(page)
        rc, out = post_in(b, s, sw)
        row = last_row(b)
        summary = sh(b, "git", "show", "HEAD:" + summary_rel)
        lane = {" M README.md", "A  results/raw/other-lane-staged/rec.jsonl",
                "?? results/raw/other-lane-untracked/rec.jsonl"}
        ok(lane <= porcelain(b), f"{case}: the unrelated local files and staging are preserved")
        if overlap:
            ok(rc == 1 and at(b, "HEAD^") == base and remote_main(r) == target
               and "bench recovery refused:" in row["note"] and s[0] + "/SESSION.json" in row["note"]
               and row["push_bench"].startswith("push refused:") and windows_dir not in summary
               and remote_main(pr) == page_base and not os.path.exists(marker),
               f"overlap: the initial commit stands, no rebase, page push or publish ({row['note'][:200]})")
        elif case == "repeated":
            ok(rc == 1 and row["note"].count("bench recovery: rebased") == 2
               and "stopped after three push attempts" in row["note"] and row["push_bench"].startswith("push failed")
               and len(sh(w, "git", "show", "HEAD:remote-advance.txt").splitlines()) == 3
               and row["bench_commit"] == at(b) and at(b, "HEAD~1") == base and row["bench_commit"] != remote_main(r)
               and remote_main(pr) == page_base and not os.path.exists(marker),
               "repeated: three attempts, two rebases, then the final local commit stands with page push and publish held")
            said = (f"remote: error: cannot lock ref 'refs/heads/main': is at {target} but expected {base}\nTo /{'long/' * 60}main.git\n"
                    f" ! [remote rejected] {target} -> main (failed to update ref)\nerror: failed to push some refs to 'main.git'\n")
            ok("rejected]" in dp.reason_lines(said) and "cannot lock ref" in dp.reason_lines(said),
               f"repeated: that the remote refused it is read however long its address is ({dp.reason_lines(said)[:90]})")
            old_bench = at(b)
            os.remove(hook)
            # each way the checkout moves waits for the one that is under way
            sh(b, "git", "fetch", "-q", "origin")
            write(dp.move_note(b), "{")
            lock, _ = dp.take_move_lock(b)
            with patch.object(dp, "MOVE_WAIT_S", 0.2):
                said = dp.mend_move(b)
            lock.close()
            ok(said and "another move of this checkout is under way" in said and at(b) == old_bench
               and dp.mend_move(b) is None and not os.path.exists(dp.move_note(b)),
               f"the mending of a cut move waits for a move that is under way ({said})")
            with patch.object(dp, "running_drivers", lambda top: [(1, "run_campaign.py")]):
                made, why = dp.bench_rebase(b, "main", old_bench, at(b, "origin/main"), os.path.join(tmp, "beside-a-sitting"))
            ok(not why and at(b, made[0] + "~1") == at(b, "origin/main") and at(b) == old_bench and lane <= porcelain(b),
               f"a recovery beside a running sitting makes the commit and leaves the checkout alone ({why})")
            next_dirs = sitting(raw, 21)
            rc, out = post_in(b, next_dirs, sw)
            row = last_row(b)
            summary = sh(b, "git", "show", "HEAD:" + summary_rel)
            ok(rc == 0 and remote_main(r) == at(b) and at(b) != old_bench
               and "bench recovery: rebased" in row["note"] and all(d in summary for d in s + next_dirs)
               and "page recovery:" in row["note"] and remote_main(pr) == at(page)
               and os.path.exists(marker) and lane <= porcelain(b),
               f"next sitting after exhausted retries replays both commits and replaces stale held page history (exit {rc})")
        else:
            ok(rc == 0 and at(b, "HEAD^") == target and remote_main(r) == row["bench_commit"] == at(b)
               and "bench recovery: rebased" in row["note"] and "rebuilt results/summary from the git index" in row["note"],
               f"disjoint: the post rebased and pushed the replacement commit (exit {rc}, {row['push_bench']})")
            ok(all(d in summary for d in s) and windows_dir in summary and "other-lane" not in summary
               and open(os.path.join(b, summary_rel)).read().strip() == summary
               and row["summary_lines"] == "2 -> 5" and "2 -> 5 lines" in sh(b, "git", "log", "-1", "--format=%s"),
               "disjoint: the rebuilt index summary includes both sittings, excludes unrelated files and updates the message")
            ok(remote_main(pr) == row["page_commit"] == at(page)
               and at(b)[:8] in sh(page, "git", "log", "-1", "--format=%s")
               and sh(page, "git", "show", "HEAD:dist/cells.csv") == summary and os.path.exists(marker)
               and row["publish"].startswith("published"),
               "disjoint: the checked, pushed and published page is from the replacement bench commit")

    print("--- page push recovery: discard build-only history, hold history with any source change")
    for source in (False, True):
        b, r, _, raw = repo(f"page-recovery-bench-{source}")
        write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
        commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py")
        page, pr, sw, marker = page_fixture(f"page-recovery-{source}", publish=not source)
        base = at(page)
        write(os.path.join(page, "dist", "index.html"), "stale build one\n")
        if source:
            write(os.path.join(page, "build.py"), STUB_PAGE_BUILD + "\n# local source change\n")
        sh(page, "git", "add", "dist", "build.py")
        sh(page, "git", "commit", "-qm", f"dist: the page from the bench at {at(b)[:8]} — stale one")
        oldest = at(page)
        write(os.path.join(page, "dist", "index.html"), "stale build two\n")
        if source:
            write(os.path.join(page, "build.py"), STUB_PAGE_BUILD)
        sh(page, "git", "add", "dist", "build.py")
        sh(page, "git", "commit", "-qm", f"dist: the page from the bench at {at(b)[:8]} — stale two")
        stale = at(page)
        write(os.path.join(page, "dist", "local-note.txt"), "untracked\n")
        s = sitting(raw, 20)
        rc, out = post_in(b, s, sw)
        row = last_row(b)
        backup = f"refs/heads/backup/page-{oldest}"
        ok(remote_main(r) == row["bench_commit"] == at(b)
           and open(os.path.join(page, "dist", "local-note.txt")).read() == "untracked\n"
           and "?? dist/local-note.txt" in porcelain(page),
           f"source={source}: the bench is pushed, unrelated untracked page file preserved")
        if source:
            ok(rc == 1 and remote_main(pr) == base and at(page, "HEAD^") == stale
               and not sh(page, "git", "rev-parse", "-q", "--verify", backup, check=False)
               and "page recovery refused: page commit " + oldest[:8] in row["note"]
               and "outside dist/" in row["note"] and row["push_page"].startswith("push refused"),
               f"source: even a reverted source change holds the entire chain ({row['push_page']})")
        else:
            ok(rc == 0 and at(page, "HEAD^") == base and remote_main(pr) == row["page_commit"] == at(page)
               and at(page, backup + "^") == stale and backup.removeprefix("refs/heads/") in row["note"]
               and "reset main to origin/main" in row["note"] and out.count("page build exit 0") == 2,
               f"build-only: stale history backed up and the page rebuilt and pushed (exit {rc})")
            ok(sh(page, "git", "show", "HEAD:dist/cells.csv") == sh(b, "git", "show", "HEAD:" + summary_rel)
               and at(b)[:8] in sh(page, "git", "log", "-1", "--format=%s")
               and row["publish"].startswith("published") and len(open(marker).read().splitlines()) == 1,
               "build-only: the new checked page names the current bench commit and is published once")


    print("--- recovery of several previous results commits and a retry of an unchanged sitting")
    for same in (False, True):
        b, r, w, raw = repo(f"multi-replay-{same}")
        first = sitting(raw, 20)
        rc, _ = post_in(b, first, sw_off)
        first_sha = at(b)
        ok(rc == 0 and first_sha != remote_main(r), "first results commit is local")
        if not same:
            second = sitting(raw, 21)
            rc, _ = post_in(b, second, sw_off)
            ok(rc == 0 and at(b, "HEAD^") == first_sha, "second results commit is local")
        target = windows_results(w)
        retry = first if same else second
        rc, out = post_in(b, retry, sw_on)
        row = last_row(b)
        commits = sh(b, "git", "rev-list", "--reverse", f"{target}..HEAD").splitlines()
        summary = sh(b, "git", "show", "HEAD:" + summary_rel)
        ok(rc == 0 and remote_main(r) == at(b) and len(commits) == (1 if same else 2)
           and "bench recovery: rebased" in row["note"] and "nothing to commit" in row["note"]
           and all(d in summary for d in first) and windows_dir in summary,
           f"same={same}: retry replays the local results chain onto the remote and pushes it (exit {rc})")
        if not same and len(commits) == 2:
            ok(all(d in summary for d in second)
               and all(any(p.startswith(d + "/") for p in dp.commit_paths_changed(b, commits[0])) for d in first)
               and all(any(p.startswith(d + "/") for p in dp.commit_paths_changed(b, commits[1])) for d in second)
               and sh(b, "git", "show", commits[0] + ":" + summary_rel) == sh(b, "git", "show", target + ":" + summary_rel),
               "both results commits replayed in order, summary rebuilt only in the final commit")


def earlier_cases(tmp, tools):
    """The results of earlier posts, and what other checkouts push between two of them."""
    import dashboard_post as dp
    import night_plan
    (sw_on, sw_off, summary_rel, windows_dir, repo, win_commit, windows_results,
     post_in, last_row, rows_of, at, porcelain, untracked, page_fixture) = tools

    print("--- the results of earlier posts go out with a post that commits nothing")
    names = lambda dirs: [os.path.basename(d) for d in dirs]     # noqa: E731

    def left(name):
        """A checkout whose first sitting's post could not push: origin was not to be reached, and had moved."""
        b, r, w, raw = repo(f"left-{name}")
        target, first = windows_results(w), sitting(raw, 20)
        os.rename(r, r + ".away")
        rc, _ = post_in(b, first, sw_on)
        os.rename(r + ".away", r)
        row = last_row(b)
        ok(rc == 1 and row["push_bench"].startswith("push refused: fetch failed") and remote_main(r) == target and at(b) == row["bench_commit"],
           f"{name}: the first post commits and cannot push ({row['push_bench'][:60]})")
        return b, r, w, raw, first

    b, r, w, raw, first = left("held")
    held = sitting(raw, 21, failures=True)
    sh(b, sys.executable, "scripts/build_summary.py")       # ./bench matrix at the end of the held sitting
    disk = open(os.path.join(b, summary_rel), "rb").read()
    rc, out = post_in(b, held, sw_on)
    row, on_main = last_row(b), sh(b, "git", "show", "origin/main:" + summary_rel)
    ok(rc == 1 and "=HOLD" in row["check"] and not row["bench_commit"] and all(os.path.exists(os.path.join(b, d, "REVIEW.md")) for d in held),
       f"held: the second sitting is held as before (exit {rc}, {row['check'][-40:]})")
    ok(remote_main(r) == at(b) and all(d in on_main for d in first) and windows_dir in on_main and not any(d in on_main for d in held),
       "held: origin/main has the first sitting's results beside the other checkout's, and nothing of the held one")
    ok(not row["push_bench"] and f"sent, of earlier posts: {', '.join(sorted(names(first)))}; pushed bench " in row["note"],
       f"held: its note names what went out, and its own push column stays empty ({row['note'][-260:]})")
    ok(open(os.path.join(b, summary_rel), "rb").read() == disk, "held: the disk summary is the held sitting's rebuild again, byte for byte")

    b, r, w, raw, first = left("busy")
    before, target = at(b), remote_main(r)
    held = sitting(raw, 21, failures=True)
    write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_DRIVER)
    run = subprocess.Popen([sys.executable, "scripts/dashboard_job.py"], cwd=b)
    try:
        rc, out = post_in(b, held, sw_on)
    finally:
        run.kill()
        run.wait()
    write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_JOB)
    row = last_row(b)
    ok(rc == 1 and at(b) == before and not row["push_bench"] and at(b, remote_main(r) + "~1") == target
       and f"sent, of earlier posts: {', '.join(sorted(names(first)))}; pushed bench " in row["note"],
       f"busy: a third sitting still runs: the first one's results go out and the checkout stays ({row['note'][-300:]})")

    b, r, w, raw, first = left("error")
    base, target, stop = at(b), remote_main(r), os.path.join(tmp, "stop-build")
    write(os.path.join(stop, "sitecustomize.py"), "import os, sys\nif 'build_summary.py' in ' '.join(sys.orig_argv) and any(\n"
          "        name.startswith('2026-10-21') for name in os.listdir('results/raw')):\n    sys.exit('one record stops the summary')\n")
    rc, out = post_in(b, sitting(raw, 21), sw_on, env={"PYTHONPATH": stop})
    row = last_row(b)
    ok(rc == 1 and "error: RuntimeError" in row["note"] and not row["bench_commit"] and remote_main(r) == at(b) != base
       and at(b, "HEAD^") == target and all(d in sh(b, "git", "show", "origin/main:" + summary_rel) for d in first),
       f"error: a post its own sitting's record stopped still sends the first one's results ({row['note'][:200]})")

    for name, posted in (("checked-again", None), ("held-by-hand", 21)):
        b, r, w, raw, first = left(name)
        before, target = at(b), remote_main(r)
        if posted:      # a person holds the first sitting; the post is another held one's
            write(os.path.join(b, first[1], "REVIEW.md"), "the phone was charging\n")
        else:           # the first sitting itself is posted again, and the check holds it now
            write(os.path.join(b, first[1], "FAILURES.txt"), "FAIL litert-lm litert-community/Qwen3-1.7B short-chat rc=1\n")
        rc, out = post_in(b, sitting(raw, posted, failures=True) if posted else first, sw_on)
        row = last_row(b)
        ok(rc == 1 and "=HOLD" in row["check"] and at(b, "HEAD^") == remote_main(r) == target and dp.written(b, "HEAD") == dp.written(b, before) and not row["push_bench"]
           and f"waiting here, of earlier posts: {', '.join(sorted(names(first)))}" in row["note"]
           and f"{names(first)[1]}: held (REVIEW.md)" in row["note"] and "a person answers REVIEW.md, then: python3 scripts/dashboard_post.py " in row["note"],
           f"{name}: a committed sitting that is held now is not sent ({row['note'][-330:]})")

    b, r, w, raw, first = left("off")
    before, target = at(b), remote_main(r)
    rc, out = post_in(b, sitting(raw, 21, failures=True), sw_off)
    row = last_row(b)
    ok(rc == 1 and (at(b), remote_main(r)) == (before, target) and not row["push_bench"] and "earlier posts" not in row["note"],
       "off: with push_bench off a held post sends nothing")

    b, r, w, raw, first = left("foreign")
    write(os.path.join(b, "README.md"), "a commit of another kind\n")
    sh(b, "git", "commit", "-qm", "somebody's own commit", "--", "README.md")
    before, target = at(b), remote_main(r)
    rc, out = post_in(b, sitting(raw, 21, failures=True), sw_on)
    row = last_row(b)
    ok(rc == 1 and (at(b), remote_main(r)) == (before, target) and "outside the linear results history" in row["note"]
       and row["note"].endswith("a person merges main and origin/main"), f"foreign: a commit no post made is not sent ({row['note'][-200:]})")

    b, r, w, raw, first = left("page")
    win_commit(w, "the regression watch", {"scripts/regression_watch.py": STUB_RED})
    page, pr, sw, marker = page_fixture("left-page-repo")
    rc, out = post_in(b, sitting(raw, 21, failures=True), sw)
    row = last_row(b)
    again = re.search(r"by hand: python3 scripts/dashboard_post\.py (\S.* --page-again)$", row["note"])
    ok(rc == 1 and remote_main(r) == at(b) and again is not None and not os.path.exists(marker),
       f"page: without a page host the line names the command that builds the page ({row['note'][-200:]})")
    rc, out = post_in(b, again.group(1).split()[:-1] if again else first, sw, "--page-again")
    ok(rc == 0 and os.path.exists(marker) and remote_main(pr) == at(page) and all(d in open(os.path.join(page, "dist", "cells.csv")).read() for d in first),
       f"page: and that command builds and publishes it with them (exit {rc}, {last_row(b)['publish'][:60]})")

    b, r, w, raw, first = left("next")
    second = sitting(raw, 21)
    rc, out = post_in(b, second, sw_on)
    row = last_row(b)
    ok(rc == 0 and remote_main(r) == at(b) and "sent, of earlier posts: " + ", ".join(sorted(names(first))) in row["note"]
       and not any(n in row["note"].split("sent, of earlier")[1] for n in names(second)),
       f"next: a post that commits names the earlier results it sends ({row['note'][-200:]})")

    print("--- a night: other checkouts push between two sittings, and what is measured here goes out at once")
    b, r, w, raw = repo("night")
    h0, folder = at(b), os.path.join(b, "logs", "dashboard-job")
    soon = datetime.datetime.now() + datetime.timedelta(minutes=30)
    made_ready = lambda *times: night_plan.write(folder, "s26", h0, None, times, soon + datetime.timedelta(hours=9))     # noqa: E731
    made_ready(soon)
    on_main = lambda: sh(b, "git", "log", "--format=%s", f"{h0}..{remote_main(r)}").splitlines()       # noqa: E731
    nights = []
    for day in (20, 21):
        others = win_commit(w, f"results/raw: another checkout's sitting {day}", {f"results/raw/other-{day}/rec.jsonl": "{}\n"}, summary=True)
        nights.append(sitting(raw, day))
        rc, out = post_in(b, nights[-1], sw_on)
        row, summary = last_row(b), sh(b, "git", "show", f"{remote_main(r)}:{summary_rel}")
        ok(rc == 0 and at(b, remote_main(r) + "~1") == others and all(d in summary for d in [f"other-{day}", *sum(nights, [])])
           and at(b, f"HEAD~{len(nights)}") == h0 and "earlier posts" not in row["note"]
           and f"made the phones ready for this commit, and s26 at {soon:%H:%M} is still to come" in row["note"],
           f"night {day}: public at once, and the checkout stays on the commit that the phones were made ready for ({row['note'][:230]})")
        sh(w, "git", "pull", "-q", "--ff-only", "origin", "main")
    stood, note = at(b), os.path.join(nights[0][0], "a-note.txt")
    for text in ("written in the night", "and once more"):
        write(os.path.join(b, note), text)
        rc, out = post_in(b, nights[0], sw_on)
        ok(rc == 0 and at(b, "HEAD~1") == stood and sh(b, "git", "show", f"{remote_main(r)}:{note}") == text,
           f"night: the same sitting again, after main took it from here: a file it already has there goes out changed ({last_row(b)['push_bench'][:200]})")
        stood = at(b)
        sh(b, "git", "fetch", "-q", "origin")
    made_ready(datetime.datetime.now() - datetime.timedelta(seconds=90))
    rc, out = post_in(b, [], sw_on, "--left")
    ok(rc == 0 and at(b) == stood and "s26 at " in out, f"night: a firing whose minute has just passed may still begin: the checkout waits for it (exit {rc})")
    made_ready(datetime.datetime.now() - datetime.timedelta(minutes=10))
    with open(os.path.join(folder, dp.ENTERING + "999999999"), "w") as entry:
        fcntl.flock(entry, fcntl.LOCK_EX)
        rc, out = post_in(b, [], sw_on, "--left")
    ok(rc == 0 and at(b) == stood and "a firing is at its beginning, and it runs on the commit" in out,
       f"night: nor does it go away under the last firing while that one is at its beginning (exit {rc})")
    nights.append(sitting(raw, 22))
    rc, out = post_in(b, nights[-1], sw_on)
    said = on_main()
    ok(rc == 0 and at(b) == remote_main(r) and len(said) == 7 and sum(x.startswith("results 2026-") for x in said) == 5
       and not night_plan.notes(folder) and porcelain(b) == set(),
       f"night: the last one's post brings the checkout to origin/main, where every sitting stands once (exit {rc}, {len(said)} commits)")

    b, r, w, raw = repo("last-is-there")
    os.rename(r, r + ".away")
    two = [sitting(raw, day) for day in (20, 21)]
    for dirs in two:
        post_in(b, dirs, sw_on, "--goes-on")
    os.rename(r + ".away", r)
    files = sh(b, "git", "ls-files", *two[1]).splitlines()
    win_commit(w, "results/raw: the second sitting by another way", {f: open(os.path.join(b, f)).read() for f in files}, summary=True)
    rc, out = post_in(b, [], sw_on, "--left")
    ok(rc == 0 and all(d in sh(b, "git", "show", f"{remote_main(r)}:{summary_rel}") for d in sum(two, []))
       and len(sh(b, "git", "log", "--format=%h", f"{remote_main(r)}", "--", *two[1]).splitlines()) == 1,
       f"night: main has the later sitting already: the earlier one goes out alone, and the summary has both ({last_row(b)['note'][-200:]})")

    print("--- a firing that has more to do keeps the checkout where it is (--goes-on)")
    for more in (["--goes-on"], []):
        b, r, w, raw = repo(f"goes-on-{len(more)}")
        h0, target, s = at(b), windows_results(w), sitting(raw, 20)
        write(os.path.join(b, "scripts", "dashboard_job.py"), "import subprocess, sys\nsys.exit(subprocess.call(sys.argv[1:]))\n")
        p = subprocess.run([sys.executable, "scripts/dashboard_job.py", sys.executable, os.path.join(ROOT, "scripts", "dashboard_post.py"),
                            "--switch", sw_on, *more, *(os.path.join(b, d) for d in s)], cwd=b, capture_output=True, text=True)
        write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_JOB)
        row = last_row(b)
        ok(p.returncode == 0 and row["push_bench"].startswith("pushed") and at(b, remote_main(r) + "~1") == target
           and at(b, "HEAD~1") == (h0 if more else target) and ("a sitting or a campaign driver runs from this checkout" in row["note"]) == bool(more),
           f"goes-on {bool(more)}: the results are public, the checkout {'stays' if more else 'moved before the commit'} ({row['note'][:160]})")

    print("--- --left: what earlier posts left here, without a sitting")
    b, r, w, raw, first = left("by-itself")
    before, lines = at(b), len(rows_of(b))
    os.rename(r, r + ".away")
    rc, out = post_in(b, [], sw_on, "--left")
    os.rename(r + ".away", r)
    row = last_row(b)
    ok(rc == 1 and at(b) == before and len(rows_of(b)) == lines + 1 and not row["dirs"] and "not pushed" not in row["push_bench"]
       and f"waiting here, of earlier posts: {', '.join(sorted(names(first)))}; push refused: fetch failed" in row["note"]
       and row["note"].endswith("the next post tries again; by hand: python3 scripts/dashboard_post.py --left"), f"left: without the origin it says what waits ({row['note'][-260:]})")
    rc, out = post_in(b, [], sw_on, "--left", "--goes-on")
    ok(rc == 0 and at(b) == before and all(d in sh(b, "git", "show", f"{remote_main(r)}:{summary_rel}") for d in first)
       and f"sent, of earlier posts: {', '.join(sorted(names(first)))}; pushed bench " in last_row(b)["note"],
       f"left: they go out, and with --goes-on the checkout stays (exit {rc}, {last_row(b)['note'][:160]})")
    lines = len(rows_of(b))
    rc, out = post_in(b, [], sw_on, "--left")
    ok(rc == 0 and at(b) == remote_main(r) and len(rows_of(b)) == lines, f"left: with nothing to send there is no line, and the checkout goes to origin/main (exit {rc})")
    for wrong in ([], ["--left", first[0]]):
        rc, out = post_in(b, [], sw_on, *wrong)
        ok(rc == 2, f"left: dirs or --left, not {'both' if wrong else 'neither'} (exit {rc})")


def waiting_cases(tmp, tools):
    """Several results commits wait here, and one of them may not go out."""
    import dashboard_post as dp
    (sw_on, sw_off, summary_rel, windows_dir, repo, win_commit, windows_results,
     post_in, last_row, rows_of, at, porcelain, untracked, page_fixture) = tools

    print("--- a sitting that is held since its commit stays, whoever posts")
    names = lambda dirs: [os.path.basename(d) for d in dirs]     # noqa: E731

    def chain(name, days=(20, 21), dirs_of=None, payloads=("",)):
        """A checkout with the results commits of these days, none sent (push_bench was off)."""
        b, r, w, raw = repo(f"chain-{name}")
        made = [sitting(raw, n, payloads=payloads) for n in days]
        for dirs in (dirs_of(made) if dirs_of else made):
            rc, _ = post_in(b, dirs, sw_off, *(["--allow-subset"] if dirs_of else []))
            ok(rc == 0, f"{name}: a results commit is local (exit {rc})")
        return b, r, w, raw, made

    def hold(b, d):
        write(os.path.join(b, d, "REVIEW.md"), "the phone was charging\n")

    def on_main(b, r):
        """(the campaign dirs origin/main holds, those its summary holds, every path of its results commits)"""
        sh(b, "git", "fetch", "-q", "origin")
        tree = set(sh(b, "git", "ls-tree", "-d", "--name-only", "origin/main", "results/raw/").split())
        csv_text = sh(b, "git", "show", "origin/main:" + summary_rel)
        touched = {"/".join(p.split("/")[:3]) for c in sh(b, "git", "rev-list", "origin/main").split() for p in dp.commit_paths_changed(b, c) if p.startswith("results/raw/")}
        return tree, {d for d in tree | touched | set(local(b)) if d in csv_text}, touched

    def local(b):
        return set(sh(b, "git", "ls-tree", "-d", "--name-only", "HEAD", "results/raw/").split())

    def mark(b, dirs):
        for d in dirs:
            path = os.path.join(b, d, "SESSION.json")
            with open(path) as fh:
                said = json.load(fh)
            write(path, json.dumps(dict(said, trial=True), indent=1))

    b, r, w, raw, (first, second) = chain("a-trial")
    mark(b, second)
    sh(b, "git", "commit", "-q", "--amend", "--no-edit", "--", *second)
    rc, out = post_in(b, [], sw_on, "--left")
    sent, theirs = set(first), sorted(map(os.path.basename, second))
    ok(on_main(b, r) == (sent, sent, sent) and local(b) == sent | set(second)
       and f"not for this repository: {', '.join(theirs)}" in last_row(b)["note"],
       f"what earlier posts left goes out without the trial between them ({last_row(b)['note'][-300:]})")
    third = sitting(raw, 22)
    rc, out = post_in(b, third, sw_on)
    sent |= set(third)
    marks = [d for d in second if not os.path.exists(os.path.join(b, d, "SESSION.json")) or os.path.exists(os.path.join(b, d, "REVIEW.md"))]
    told = [row for row in rows_of(b) if sorted(row["dirs"].split()) == theirs and "again: a trial, which is not published here" in row["note"]]
    ok(rc == 0 and on_main(b, r) == (sent, sent, sent) and local(b) == sent and not marks and len(told) == 1,
       f"the next post takes the trial's commit off the branch: its files stay, and nobody is asked about it (exit {rc}, {marks}, {told})")
    rc, out = post_in(b, second, sw_on)
    ok(rc == 0 and on_main(b, r) == (sent, sent, sent) and "a trial, which is not published here: " in last_row(b)["note"],
       f"a trial that is posted by name stays too (exit {rc}, {last_row(b)['note'][-200:]})")
    fourth, stood = sitting(raw, 23), at(b)
    mark(b, fourth)
    rc, out = post_in(b, fourth, sw_on)
    ok(rc == 0 and at(b) == stood and on_main(b, r) == (sent, sent, sent) and not last_row(b)["bench_commit"]
       and not any(os.path.exists(os.path.join(b, d, "REVIEW.md")) for d in fourth),
       f"a new trial is not committed, and nobody is asked about it (exit {rc}, {last_row(b)['note'][-200:]})")
    fifth = sitting(raw, 24)
    rc, out = post_in(b, fourth + fifth, sw_on, "--allow-subset")
    ok(rc == 2 and at(b) == stood and "post the others without it" in last_row(b)["note"], f"named beside others it stops them too (exit {rc})")

    for name in ("a-new-one", "another-is-held", "origin-moved", "a-sitting-runs"):
        b, r, w, raw, (first, second) = chain(name)
        hold(b, second[1])
        third, stood = sitting(raw, 22, failures=name == "another-is-held"), at(b)
        there = {windows_dir} if name == "origin-moved" else set()
        if there:
            windows_results(w)
        write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_DRIVER)
        run = subprocess.Popen([sys.executable, "scripts/dashboard_job.py"], cwd=b) if name == "a-sitting-runs" else None
        try:
            rc, out = post_in(b, third, sw_on)
        finally:
            if run:
                run.kill()
                run.wait()
        write(os.path.join(b, "scripts", "dashboard_job.py"), STUB_JOB)
        row, sent = last_row(b), there | set(first) | (set(third) if name != "another-is-held" else set())
        got = on_main(b, r)
        ok(got == (sent, sent, sent) and rc == (1 if name == "another-is-held" else 0),
           f"{name}: the commits before and after a held one are sent without it, their summary and their history lack it (exit {rc}, {[sorted(g ^ sent) for g in got]})")
        if run:
            ok(at(b, "HEAD^") == stood, f"{name}: the checkout stays on its own commits")
            rc, out = post_in(b, [], sw_on, "--left")
            ok(rc == 1 and on_main(b, r) == (sent, sent, sent), f"{name}: once nothing runs it goes to origin/main, and the held one stays (exit {rc})")
        ok(local(b) == sent | set(second) and at(b, "HEAD^") == remote_main(r) and all(d in sh(b, "git", "show", "HEAD:" + summary_rel) for d in sent | set(second))
           and not sh(b, "git", "status", "--porcelain", "--", *second, *first).replace(f"?? {second[1]}/REVIEW.md", "").strip(),
           f"{name}: the held one is here, one commit on top of what was sent, no file of it changed")
        ok(f"held since their commit (REVIEW.md in {names(second)[1]}): {', '.join(sorted(names(second)))}: stays on this host" in row["note"]
           and "sent, of earlier posts: " in row["note"] and not any(n in row["note"].split("sent, of earlier posts: ")[1].split(";")[0] for n in names(second)),
           f"{name}: the line names what stays and what was sent ({row['note'][-420:]})")
        if name != "a-new-one":
            continue
        fourth = sitting(raw, 23)
        rc, out = post_in(b, fourth, sw_on)
        sent |= set(fourth)
        ok(rc == 0 and on_main(b, r) == (sent, sent, sent) and at(b, "HEAD^") == remote_main(r), f"{name}: so it is with every later post (exit {rc})")
        rc, out = post_in(b, second, sw_on)
        ok(rc == 1 and on_main(b, r)[0] == sent and "a person's REVIEW.md is there; take it away, then post again" in last_row(b)["note"]
           and "the phone was charging" in open(os.path.join(b, second[1], "REVIEW.md")).read(), f"{name}: posting it while the note is there sends nothing (exit {rc})")
        os.unlink(os.path.join(b, second[1], "REVIEW.md"))
        rc, out = post_in(b, second, sw_on)
        sent |= set(second)
        ok(rc == 0 and on_main(b, r) == (sent, sent, sent) and at(b) == remote_main(r), f"{name}: once the note is gone the same command sends it (exit {rc}, {last_row(b)['note'][-160:]})")

    # a person's words stay when the check holds the same sitting, and the sitting stays with them
    b, r, w, raw, (first, second) = chain("words")
    hold(b, first[1])
    found, there = os.path.join(b, first[1], "FAILURES.txt"), remote_main(r)
    write(found, "FAIL litert-lm litert-community/Qwen3-1.7B short-chat rc=1\n")
    rc, out = post_in(b, first, sw_on)
    os.unlink(found)
    again, out = post_in(b, first, sw_on)
    note = os.path.join(b, first[1], "REVIEW.md")
    ok((rc, again) == (1, 1) and os.path.exists(note) and open(note).read() == "the phone was charging\n" and first[1] not in on_main(b, r)[0],
       f"words: a check that holds a sitting too leaves a person's REVIEW.md as it is, and nothing goes out (exit {rc}, {again})")

    # the post's own list stays with its anchor phase, an older one goes out: the column speaks of the post's own
    b, r, w, raw, (first, second) = chain("own-stays", dirs_of=lambda made: [made[0], made[1][:2]], payloads=("t", "a"))
    hold(b, second[1])
    rc, out = post_in(b, [second[2]], sw_on, "--allow-subset")
    row = last_row(b)
    ok(rc == 0 and on_main(b, r)[0] == set(first) and row["push_bench"].startswith(f"not pushed: held since their commit (REVIEW.md in {names(second)[1]}): ")
       and f"pushed bench " in row["note"] and f"sent, of earlier posts: {', '.join(sorted(names(first)))}" in row["note"]
       and row["bench_commit"] and at(b, row["bench_commit"] + "^{tree}") and second[2] in sh(b, "git", "show", "--name-only", "--format=", row["bench_commit"]),
       f"own-stays: the line of a list that stays does not say pushed, its note says what went out (exit {rc}, {row['push_bench'][:260]} | {row['note'][:300]})")

    # another checkout has changed a file of a sitting that waits: nothing can be replayed
    b, r, w, raw, (first, second) = chain("wait")
    hold(b, second[1])
    before = win_commit(w, "results/raw: a file of the same sitting", {first[0] + "/SESSION.json": '{"remote": true}\n'})
    rc, out = post_in(b, sitting(raw, 22), sw_on)
    row = last_row(b)
    ok(rc == 1 and remote_main(r) == before and row["push_bench"].startswith(f"push refused: held since their commit (REVIEW.md in {names(second)[1]})")
       and f"the others could not be sent without them (origin/main commit {before[:8]} touched {first[0]}/SESSION.json" in row["push_bench"],
       f"wait: where the others cannot be replayed, nothing is sent and the line says why (exit {rc}, {row['push_bench'][:420]})")

    # a cut between the files and HEAD while the checkout moves with a held sitting on top
    b, r, w, raw, (first, second) = chain("cut")
    hold(b, second[1])
    target, stood = windows_results(w), at(b)
    sh(b, "git", "fetch", "-q", "origin")
    dirty = porcelain(b)

    def cut(top, branch, old, new):
        sh(top, "git", "read-tree", "-m", "-u", old, new)
        raise KeyboardInterrupt
    rc, out = post_in(b, [], sw_on, "--left", "--goes-on")
    with patch.object(dp, "replace_checkout", cut), contextlib.suppress(KeyboardInterrupt):
        dp.fast_forward(b, "main", True, False)
    half = len(sh(b, "git", "diff", "--cached", "--name-only", stood).split())
    said = dp.mend_move(b)
    ok(rc == 0 and half and said is None and at(b) == stood and porcelain(b) == dirty,
       f"cut: the files that a cut move left are put back, as after a cut fast-forward ({half} files; {said}; {sorted(porcelain(b) - dirty)[:3]})")
    note, _ = dp.fast_forward(b, "main", True, False)
    ok(at(b, "HEAD^") == remote_main(r) and at(b, remote_main(r) + "~1") == target and dp.written(b, "HEAD") == dp.written(b, stood) and not os.path.exists(dp.move_note(b)),
       f"cut: and the next one goes through ({note})")

    # held since its commit, and the pins move on main before its first run while the checkout still stands on the old ones
    for noted in (True, False):
        b, r, w, raw = repo(f"chain-pins-{noted}")

        def pinned(revision, when):
            env = dict(os.environ, GIT_COMMITTER_DATE=when, GIT_AUTHOR_DATE=when)
            with patch.dict(os.environ, env):
                return win_commit(w, f"pins {revision}", {"environment.lock.json": json.dumps({"arms": {"mlx-swift-lm": {"revision": revision}}}) + "\n"})
        old = pinned("abc1234", "2026-10-01T10:00:00+00:00")
        sh(b, "git", "pull", "-q", "--ff-only", "origin", "main")
        dirs = sitting(raw, 20)
        for d in dirs if noted else ():
            path = os.path.join(b, d, "SESSION.json")
            write(path, json.dumps(dict(json.load(open(path)), pins={"commit": old, "on_main_at": "2026-10-01T14:00:00+00:00"})) + "\n")
        rc, out = post_in(b, dirs, sw_off)
        new = pinned("fff0000", "2026-10-01T15:00:00+00:00")
        ok(rc == 0 and at(b, "HEAD^") == old, f"pins {noted}: the sitting is committed by the pins it was measured with (exit {rc})")
        hold(b, dirs[1])
        post_in(b, [], sw_on, "--left")
        ok(at(b, "HEAD^") == new == remote_main(r) and local(b) == set(dirs), f"pins {noted}: the checkout goes to the new pins with the held sitting on top")
        os.unlink(os.path.join(b, dirs[1], "REVIEW.md"))
        rc, out = post_in(b, dirs, sw_on)
        row = last_row(b)
        ok(rc == 0 and remote_main(r) == at(b) and "=HOLD" not in row["check"],
           f"pins {noted}: posted again it goes out, {'by the pins it names' if noted else 'for it passed the pins before its commit'} (exit {rc}, {row['note'][:200]})")
    asked = lambda: dp.waive_pins(b, [{"name": names(dirs)[0], "findings": [{"rule": "engine-stamp"}, {"rule": "partial"}]}])      # noqa: E731
    subject, by_post = sh(b, "git", "log", "-1", "--format=%B"), asked()
    sh(b, "git", "commit", "-q", "--amend", "-m", "a folder committed by hand")
    ok(by_post == [(names(dirs)[0], ["engine-stamp"])] and asked() == [], "pins: only what a post committed was judged before its commit")
    sh(b, "git", "commit", "-q", "--amend", "-m", subject)
    write(os.path.join(b, dirs[0], "SESSION.json"), open(os.path.join(b, dirs[0], "SESSION.json")).read() + " ")
    rc, out = post_in(b, dirs, sw_on)
    ok(rc == 1 and f"{names(dirs)[0]}=HOLD" in last_row(b)["check"] and f"{names(dirs)[1]}=PASS" in last_row(b)["check"],
       f"pins: a folder that is not as it was committed is judged by the pins of its hour (exit {rc}, {last_row(b)['check']})")

    # a sitting that was judged against one that main does not have: the message does not name it
    b, r, w, raw, (first, second) = chain("reference")
    hold(b, second[1])
    for day, (seen, shown) in {22: (names(second)[1], "an earlier run"), 23: (names(first)[1], "reference " + names(first)[1])}.items():
        rc, out = post_in(b, sitting(raw, day, reference=seen), sw_on)
        said = sh(b, "git", "log", "-1", "--format=%B", remote_main(r))
        ok(rc == 0 and f"anchor admitted at ratio 0.980 to {shown}, thermal nominal" in said and names(second)[1] not in said,
           f"reference: the public message names a folder that is public, and no other (exit {rc}, {said[:330]})")

    # the held commit has the anchor phase of a list that was committed after it
    b, r, w, raw = repo("chain-anchor")
    night = sitting(raw, 20, payloads=("t", "a"))
    for dirs in (night[:2], night[2:]):
        rc, _ = post_in(b, dirs, sw_off, "--allow-subset")
        ok(rc == 0, f"anchor: a results commit is local (exit {rc})")
    hold(b, night[1])
    third = sitting(raw, 22)
    rc, out = post_in(b, third, sw_on)
    ok(rc == 0 and on_main(b, r) == (set(third),) * 3 and f"(REVIEW.md in {names(night)[1]}): {', '.join(sorted(names(night)))}: stays" in last_row(b)["note"],
       f"anchor: a list whose anchor phase stays is not sent without it (exit {rc}, {last_row(b)['note'][-300:]})")

    print("--- partial checkout failure restores the original HEAD, index and files")
    b, r, w, raw = repo("rollback")
    old = at(b)
    target = win_commit(w, "remote change", {"README.md": "remote version\n"})
    sh(b, "git", "fetch", "-q", "origin")
    original_index = sh(b, "git", "write-tree")
    original_git = dp.git

    def partial_update(repo, *args, **kwargs):
        rc, out = original_git(repo, *args, **kwargs)
        if args[:3] == ("read-tree", "-m", "-u") and rc == 0:
            return 1, "forced failure after updating the checkout"
        return rc, out

    with patch.object(dp, "git", side_effect=partial_update):
        why = dp.replace_checkout(b, "main", old, target)
    ok(why and "restored HEAD and index" in why and at(b) == old
       and sh(b, "git", "write-tree") == original_index and not porcelain(b)
       and open(os.path.join(b, "README.md")).read() == "bench\n",
       f"forced read-tree failure: {why}")

    print("--- divergent page recovery, including rollback when the rebuild fails")
    for fail in (False, True):
        b, r, _, raw = repo(f"divergent-bench-{fail}")
        write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
        commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py")
        page, pr, sw, marker = page_fixture(f"divergent-page-{fail}")
        other = os.path.join(tmp, f"other-page-{fail}")
        sh(tmp, "git", "clone", "-q", "-b", "main", pr, other)
        for k, v in (("user.email", "other@example.com"), ("user.name", "other"), ("commit.gpgsign", "false")):
            sh(other, "git", "config", k, v)
        write(os.path.join(page, "dist", "index.html"), "local build\n")
        sh(page, "git", "add", "dist")
        sh(page, "git", "commit", "-qm", f"dist: the page from the bench at {at(b)[:8]} — local")
        stale = at(page)
        backup = f"backup/page-{stale}"
        sh(page, "git", "branch", backup, stale)
        write(os.path.join(other, "build.py"), STUB_PAGE_BUILD + ("\nraise RuntimeError('forced build failure')\n" if fail else "\n# remote edit\n"))
        commit_paths(other, "page source advance", "build.py")
        target = at(other)
        rc, out = post_in(b, sitting(raw, 20), sw)
        row = last_row(b)
        backups = sh(page, "git", "branch", "--list", backup + "*").splitlines()
        ok(len(backups) == 2 and "page recovery:" in row["note"],
           f"fail={fail}: divergent build-only commits saved under a new time-suffixed backup")
        if fail:
            ok(rc == 1 and remote_main(pr) == target and at(page, "HEAD^") == stale
               and at(page) == row["page_commit"] and not porcelain(page)
               and sh(page, "git", "write-tree") == at(page, "HEAD^{tree}")
               and "restored HEAD and index" in row["note"] and not os.path.exists(marker),
               "failed recovery rebuild restores the original page checkout and suppresses publication")
        else:
            ok(rc == 0 and remote_main(pr) == at(page) and at(page, "HEAD^") == target
               and os.path.exists(marker), "divergent page rebuilt on the remote source and published")

    print("--- page remote advances during the push from a separate checkout")
    b, r, _, raw = repo("page-push-race-bench")
    write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
    commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py")
    page, pr, sw, marker = page_fixture("page-push-race")
    other = os.path.join(tmp, "page-push-race-other")
    sh(tmp, "git", "clone", "-q", "-b", "main", pr, other)
    for k, v in (("user.email", "other@example.com"), ("user.name", "other"), ("commit.gpgsign", "false")):
        sh(other, "git", "config", k, v)
    write(os.path.join(other, "build.py"), STUB_PAGE_BUILD + "\n# another checkout's source\n")
    sh(other, "git", "add", "build.py")
    sh(other, "git", "commit", "-qm", "page source advance during push")
    target = at(other)
    hook = os.path.join(page, ".git", "hooks", "pre-push")
    write(hook, "#!/usr/bin/env python3\nimport os, subprocess\n"
                f"repo = {other!r}\n"
                "env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}\n"
                "subprocess.check_call(['git', '-C', repo, 'push', '-q', 'origin', 'main'], env=env)\n")
    # The competing checkout pushes exactly once; subsequent pushes must not try to
    # move the remote back to its earlier source commit.
    with open(hook, "a") as fh:
        fh.write("os.remove(__file__)\n")
    os.chmod(hook, 0o755)
    rc, out = post_in(b, sitting(raw, 20), sw)
    row = last_row(b)
    ok(rc == 0 and remote_main(pr) == at(page) and at(page, "HEAD^") == target
       and "page recovery:" in row["note"] and out.count("page build exit 0") == 2
       and os.path.exists(marker), f"non-fast-forward during page push is recovered (exit {rc})")


def page_lock_cases(tmp, tools):
    """The page checkout two posts share, every page check before the publish, the page host, two jobs whose posts wait: each
    in checkouts of its own."""
    import dashboard_post as dp
    (sw_on, sw_off, summary_rel, windows_dir, repo, win_commit, windows_results,
     post_in, last_row, rows_of, at, porcelain, untracked, page_fixture) = tools

    print("--- shared page checkout lock across two bench checkouts")
    b, r, w, raw = repo("shared-page-bench")
    write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
    commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py")
    sh(w, "git", "pull", "-q", "--ff-only", "origin", "main")
    page, pr, sw, marker = page_fixture("shared-page")
    entered, release = marker + ".entered", marker + ".release"
    script = os.path.join(page, "tools", "publish_gcs.sh")
    write(script, f'#!/bin/bash\nif [ ! -e "{marker}" ]; then\n  touch "{entered}"\n'
                  f'  while [ ! -e "{release}" ]; do sleep 0.1; done\nfi\n' + STUB_PUBLISH)
    commit_paths(page, "publish gate fixture", "tools/publish_gcs.sh")

    def start_post(checkout, dirs):
        return subprocess.Popen([sys.executable, POST, *[os.path.join(checkout, d) for d in dirs],
                                 "--switch", sw, "--page-lock-timeout", "120"],
                                cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def wait_for(condition, seconds=120):        # a busy machine: a post alone takes more than 10 s there
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.1)
        return False

    first = start_post(b, sitting(raw, 20))
    second = None
    try:
        ready = wait_for(lambda: os.path.exists(entered))
        ok(ready, "first post reached publication while holding the page lock")
        page_first = at(page)
        bench_first = remote_main(r)
        second = start_post(w, sitting(os.path.join(w, "results", "raw"), 21))
        pushed = wait_for(lambda: remote_main(r) != bench_first)
        ok(pushed and second.poll() is None and at(page) == page_first and not os.path.exists(marker),
           "second post pushed its bench commit but waits for the first post to publish")
    finally:
        write(release, "go")
        first_out = first.communicate(timeout=180)[0]
        if second:
            second_out = second.communicate(timeout=180)[0]
    ok(first.returncode == 0 and second and second.returncode == 0 and at(page) != page_first
       and os.path.exists(marker) and len(open(marker).read().splitlines()) == 2,
       f"both posts publish in lock order (exit {first.returncode}, {second.returncode if second else '?'})")
    page_before = at(page)
    before_publish = open(marker).read()
    lock, _ = dp.take_page_lock(page, 0)
    try:
        rc, out = post_in(w, sitting(os.path.join(w, "results", "raw"), 22), sw, "--page-lock-timeout", "0.2")
        row = last_row(w)
        ok(rc == 1 and remote_main(r) == at(w) and at(page) == remote_main(pr) == page_before
           and open(marker).read() == before_publish and "timed out waiting for the page checkout lock" in row["note"],
           "page lock timeout holds only the page step, with the bench commit already pushed")
        ok("; red: " in row["note"], f"and the drops of its sitting are looked for: that needs no page ({row['note'][-160:]})")
    finally:
        lock.close()

    print("--- held page SHA is checked even after a different bench commit is pushed")
    b, r, w, raw = repo("held-page-ancestry")
    write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
    commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py")
    sh(w, "git", "pull", "-q", "--ff-only", "origin", "main")
    page, pr, sw, marker = page_fixture("held-page-ancestry-page")
    switch_off = os.path.join(tmp, "held-page-off.json")
    write(switch_off, json.dumps({"page_repo": page}))
    fixed = "same build"
    with patch.dict(os.environ, {"FAKE_PAGE_SUMMARY": fixed}):
        rc, _ = post_in(b, sitting(raw, 20), switch_off)
        held_bench, held_page = at(b), at(page)
        target = windows_results(w)
        rc, out = post_in(b, sitting(raw, 21), sw)
    row = last_row(b)
    ok(rc == 1 and remote_main(r) == at(b) and at(b) != held_bench
       and dp.git(b, "merge-base", "--is-ancestor", held_bench, at(b))[0] == 1
       and at(page) == held_page and remote_main(pr) != held_page and not os.path.exists(marker)
       and held_bench[:8] in row["push_page"] and held_bench[:8] in row["publish"],
       "a successful replayed bench push cannot release an unchanged held page naming the discarded SHA")

    print("--- (xiv) every page check runs before the publish: a failing one stops the page commit, push and publish")
    b, r, _, raw = repo("page-gate-bench")
    write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
    commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py")
    page, pr, sw, marker = page_fixture("page-gate-page")
    write(os.path.join(page, "tools", "check_page_rule.py"), STUB_CHECK)
    write(os.path.join(page, "tools", "check_needs_input.py"), "import sys\nprint('usage: --post required')\nsys.exit(2)\n")
    needs_input = {"check_needs_input.py": "reads a post's text given by --post, which the page does not hold"}
    write(os.path.join(page, "tools", "nightly-skip.json"), json.dumps(needs_input))
    commit_paths(page, "a page rule check, a check that needs input, the skip list", "tools")
    page_base, bench_base = at(page), remote_main(r)
    rc, out = post_in(b, sitting(raw, 30), sw, env={"FAKE_PAGE_FAIL": "check_page_rule"})
    row = last_row(b)
    names = [part.split()[0] for part in row["page"].split(" — ")[0].split("; ") if part and not part.startswith("skipped")]
    ok(names == ["build", "check_against_bench_dashboard", "check_regression", "check_aa", "check_page_rule", "render_check"],
       f"the checks run: the four first, then the page repo's other check_*.py, render_check last ({names})")
    ok(rc == 1 and "FAIL check_page_rule" in row["page"] and not row["page_commit"] and at(page) == page_base
       and remote_main(pr) == page_base and not os.path.exists(marker)
       and row["publish"] == "nothing to publish (no page committed by this step)"
       and remote_main(r) == row["bench_commit"] == at(b) != bench_base,
       f"a failing page check: the bench commit pushed, no page commit, no page push, nothing published "
       f"(exit {rc}; {row['page'][-60:]}; {row['publish']})")
    ok("skipped check_needs_input (reads a post's text" in row["page"] and "check_needs_input 2" not in row["page"],
       "the check the page repo's skip list names is not run, and the ledger says so with its reason")
    ok("check_independent (the page repo does not have it yet)" in row["page"], "nor is the independent count, which the page repo does not have yet: said too")
    rc, out = post_in(b, sitting(raw, 31), sw)
    row = last_row(b)
    ok(rc == 0 and "check_page_rule 0" in row["page"] and "FAIL" not in row["page"] and row["page_commit"] == at(page)
       and remote_main(pr) == at(page) and row["publish"].startswith("published") and os.path.exists(marker)
       and len(open(marker).read().splitlines()) == 1,
       f"the same check passing: the page committed, pushed and published once (exit {rc}; {row['publish'][:40]})")
    write(os.path.join(page, "tools", "nightly-skip.json"), json.dumps({"check_aa.py": "never"}))
    commit_paths(page, "a skip list naming a required check", "tools/nightly-skip.json")
    page_base = at(page)
    rc, out = post_in(b, sitting(raw, 32), sw)
    row = last_row(b)
    ok(rc == 1 and "names a required check: check_aa.py" in row["page"] and at(page) == page_base
       and len(open(marker).read().splitlines()) == 1,
       f"a skip list naming a required check: the page is not built, nothing published ({row['page'][:90]})")
    write(os.path.join(page, "tools", "nightly-skip.json"), json.dumps(needs_input))
    write(os.path.join(page, "tools", "check_independent.py"), STUB_INDEPENDENT)
    commit_paths(page, "a second count of the page", "tools/nightly-skip.json", "tools/check_independent.py")
    rc, out = post_in(b, sitting(raw, 33), sw)
    row = last_row(b)
    ok(rc == 0 and "check_independent 0 " in row["page"] and "check_independent (" not in row["page"] and row["page_commit"] == at(page) == remote_main(pr)
       and len(open(marker).read().splitlines()) == 2, f"the independent count finds nothing wrong: the page goes out (exit {rc}; {row['page'][-90:]})")
    page_base = at(page)
    rc, out = post_in(b, sitting(raw, 34), sw, env={"FAKE_PAGE_FAIL": "check_independent"})
    row = last_row(b)
    ok(rc == 1 and at(page) == page_base == remote_main(pr) and not row["page_commit"] and len(open(marker).read().splitlines()) == 2
       and remote_main(r) == at(b) == row["bench_commit"] and "check_independent: FAIL cells: Pixel 8a, " in row["note"]
       and "rec.jsonl:4)" in row["note"] and "Galaxy" not in row["note"],
       f"it finds two wrong values: the old page stays, the note names the first (exit {rc}; {row['note'][:260]})")
    write(os.path.join(page, "tools", "nightly-skip.json"), json.dumps(dict(needs_input, **{"check_independent.py": "too slow"})))
    commit_paths(page, "a skip list naming the independent count", "tools/nightly-skip.json")
    rc, out = post_in(b, sitting(raw, 35), sw)
    ok(rc == 1 and "names a required check: check_independent.py" in last_row(b)["page"] and len(open(marker).read().splitlines()) == 2,
       "no skip list leaves it out")

    print("--- (xv) with a page host the post ends after the bench push: the page is the page job's")
    b, r, w, raw = repo("page-host-bench")
    write(os.path.join(b, "scripts", "regression_watch.py"), STUB_RED)
    write(os.path.join(b, "scripts", "dashboard_job.py"), "import subprocess, sys\nif sys.argv[1:] != ['auto', '--starts']:\n    sys.exit(subprocess.run(sys.argv[1:]).returncode)\n")
    write(os.path.join(b, ".gitignore"), "/logs/\n/ops/local-paths.json\n")
    commit_paths(b, "add regression comparison fixture", "scripts/regression_watch.py", "scripts/dashboard_job.py", ".gitignore")
    page, pr, sw, marker = page_fixture("page-host-page")
    page_base, keys = at(page), os.path.join(b, "ops", "local-paths.json")
    good_keys = json.dumps({"quiet_tools": "/x", "page_host": "fakehost", "page_host_dir": "~/runs/page", "page_clone": "~/x/clone"})
    write(keys, good_keys)
    with contextlib.closing(dp.take_page_lock(page, 0)[0]):         # somebody works in the page checkout: not waited for
        dirs = sitting(raw, 1)
        rc, out = post_in(b, dirs, sw, "--page-lock-timeout", "1", env={"FAKE_RED": "respond"})
    row, retakes = last_row(b), []
    if os.path.exists(os.path.join(b, "logs", "dashboard-job", "retakes.json")):
        with open(os.path.join(b, "logs", "dashboard-job", "retakes.json")) as fh:
            retakes = [t["campaign"] for t in json.load(fh)["retakes"]]
    ok(rc == 0 and row["bench_commit"] == at(b) == remote_main(r) and row["push_bench"].startswith("pushed bench")
       and row["page"] == "left to the page job (scripts/page_job.py)" and row["push_page"] == row["publish"] == "left to the page job"
       and not row["page_commit"] and at(page) == remote_main(pr) == page_base and not os.path.exists(marker)
       and not os.path.exists(os.path.join(b, dp.PAGE_OUT_DEFAULT)),
       f"the sitting is committed and pushed, no page is built, committed or published (exit {rc}; {row['page']})")
    ok(retakes == [os.path.basename(dirs[-1])] and "red: stub red over" in row["note"] and "--compare" not in row["note"],
       f"the sitting's red points are answered as before ({row['note'][-90:]})")
    write(keys, json.dumps({"page_host": "fakehost"}))
    rc, out = post_in(b, sitting(raw, 2), sw)
    ok(rc == 0 and remote_main(r) == at(b) and "which cannot start: page_host_dir in" in last_row(b)["page"] and at(page) == page_base,
       f"keys that cannot be used: the sitting goes out, no page is built here either ({last_row(b)['page']})")
    write(keys, good_keys)
    rc, out = post_in(b, sitting(raw, 3), sw, "--dry-run")
    ok(rc == 0 and "page: left to the page job" in out, "--dry-run says so")
    head = at(b)
    rc, out = post_in(b, sitting(raw, 8), sw, "--page-again")
    ok(rc == 2 and at(b) == head and "run python3 scripts/page_job.py --again" in out, f"--page-again points to the page job, nothing is done (exit {rc})")
    said = {}
    for key in ("page_cells", "page_host", "page_host_dir", "page_clone", "page_host_quiet"):
        write(keys, json.dumps({key: "off"}))
        said[key] = dp.page_host(b)
    ok(said.pop("page_cells") == (None, None) and all(host is None and "is missing" in why for host, why in said.values()),
       f"one key of the page host is enough to leave the page to it, a key of another script says nothing of the page ({said})")
    write(keys, json.dumps({"page_cells": "off"}))
    rc, out = post_in(b, sitting(raw, 4), sw)
    row = last_row(b)
    ok(rc == 0 and row["page_commit"] and row["page_commit"] == at(page) == remote_main(pr) != page_base and os.path.exists(marker),
       f"with the switch of the gap runs alone in the file the post builds, commits and publishes the page (exit {rc}; {row['page']})")

    print("--- (xv) a check for drops that ends with an error, and the first one that works again")

    def answered():
        with open(os.path.join(b, "logs", "dashboard-job", "retakes.json")) as fh:
            return [t["campaign"] for t in json.load(fh)["retakes"]]

    def names(lot):
        return " ".join(os.path.basename(d) for d in lot)
    before, broken = answered(), [sitting(raw, 12), sitting(raw, 13)]
    for dirs in broken:
        rc, out = post_in(b, dirs, sw, env={"FAKE_RED": "broken"})
        row = last_row(b)
        last = out.strip().splitlines()[-1]
        ok(rc == dp.UNSEEN == 4 and row["bench_commit"] == at(b) == remote_main(r) and "red: error (regression_watch.py exit 1" in row["note"] and answered() == before,
           f"the results are out, the post ends with a code of its own and its note says why (exit {rc}; {row['note'][-120:]})")
        ok(f"exit 4: committed {at(b)[:8]}; {dp.NO_DROPS}: regression_watch.py exit 1: regression_watch: state file unreadable: retakes.json: Expecting value; " in last,
           f"so does its last line, in plain words ({last[-300:]})")
    dirs = sitting(raw, 15)
    rc, out = post_in(b, dirs, sw, env={"FAKE_RED": "respond"})
    note = last_row(b)["note"]
    ok(rc == 0 and re.search(r"(?:^|; )red: ", note) and re.search(rf"stub red over {re.escape(names(dirs))}(?: and --compare)? into", note) and note.count("earlier posts, ") == 1
       and f"earlier posts, red: stub red over {names(broken[0] + broken[1])} into" in note,
       f"the first check that works answers the sittings of the posts before it too (exit {rc}; {note[-420:]})")
    ok(answered() == before + [os.path.basename(lot[-1]) for lot in (dirs, broken[1])], f"each of them is written down ({answered()})")
    rc, out = post_in(b, sitting(raw, 16), sw, env={"FAKE_RED": "respond"})
    ok(rc == 0 and "earlier posts" not in last_row(b)["note"], "and the next one its own alone")
    rc, out = post_in(b, sitting(raw, 17), sw, "--dry-run", env={"FAKE_RED": "broken"})
    ok(rc == 0 and "red: error" in out, f"a dry run sends nothing out: its exit stays 0 (exit {rc})")
    # every way the check can end without an answer
    tree = os.path.join(tmp, "broken-check")
    os.makedirs(os.path.join(tree, "logs"))
    head = "import os, sys, time\nout = sys.argv[sys.argv.index('--json') + 1]\n"
    for what, body, words in (("a crash", "raise KeyError('x')", "regression_watch.py exit 1: KeyError: 'x'"),
                              ("a crash after its answer was begun", "open(out, 'w').write('{\"respond\": ')", "its output unreadable: "),
                              ("an answer of another form", "open(out, 'w').write('[]')", "its output unreadable: "),
                              ("no answer, and exit 0", "print('done')", "regression_watch.py exit 0: done"),
                              ("a kill", "os.kill(os.getpid(), 9)", "regression_watch.py exit -9: "),
                              ("words that are no text", "sys.stdout.buffer.write(b'\\xff\\xfe'); sys.exit(2)", "regression_watch.py exit 2: "),
                              ("no end", "time.sleep(60)", "regression_watch.py ran past 2 s")):
        write(os.path.join(tree, dp.RED_SCRIPT), head + body + "\n")
        # Only the sleeping stand-in is meant to run into a shortened deadline.
        limit = patch.object(dp, "RED_LIMIT_S", 2) if what == "no end" else contextlib.nullcontext()
        with limit:
            note, equal = dp.red_step(tree, tree, None, ["results/raw/x"], False, tempfile.mkdtemp(dir=tmp))
        why = dp.not_looked({"bench_commit": "abc", "note": f"scrub 1 files; {note}; push: x"})
        ok(note.startswith("red: error (") and not equal and why.startswith(words) and "push" not in why, f"{what}: nobody looked ({why})")
    with patch.object(dp.sys, "executable", os.path.join(tmp, "no-such-python")):
        note, _ = dp.red_step(tree, tree, None, ["results/raw/x"], False, tempfile.mkdtemp(dir=tmp))
    ok(dp.not_looked({"note": note}).startswith("regression_watch.py did not start: "), f"it does not start: the same ({note})")
    for line, why in (({"bench_commit": "abc", "note": "scrub 1 files; error: OSError: disk full"}, "error: OSError: disk full"),
                      ({"bench_commit": "abc", "note": ""}, "the post ended before it"), ({"bench_commit": "", "note": "held: x"}, ""),
                      ({"bench_commit": "", "note": "error: OSError: x"}, ""), ({"bench_commit": "abc", "note": "red: skipped (x)"}, ""),
                      ({"bench_commit": "abc", "note": "red: no drop"}, ""), ({"bench_commit": "abc", "note": "red: no drop; earlier posts, red: error (x)"}, "x")):
        ok(dp.not_looked(line) == why, f"a post that ended between its commit and the check counts, one that sent nothing out does not ({line}: {dp.not_looked(line)!r})")
    top, old = os.path.join(tmp, "unanswered"), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 9 * 86400))
    posts = [(old, "x-dashboard-v1-p1-a", "red: error (x)"), (None, "x-dashboard-v1-p1-b", "red: error (x)"), (None, "x-dashboard-v1-p1-c", "red: no drop"), (None, "d1 d2", "text; red: error (x)"),
             (None, "x-dashboard-v1-p1-retake-e", "red: error (x)"), (None, "f", "held: x"), (None, "g", "red: no drop; earlier posts, red: error (x)"), (None, "h", "red: skipped (x)")]
    write(os.path.join(top, dp.LOG_REL, dp.LEDGER_NAME), "started\tdirs\tnote\n" + "".join(f"{t or time.strftime('%Y-%m-%d %H:%M:%S')}\t{d}\t{note}\n" for t, d, note in posts))
    ok(dp.unanswered(top) == [["d1", "d2", "g"], ["x-dashboard-v1-p1-retake-e"]] and dp.unanswered(os.path.join(tmp, "nowhere")) == [],
       f"since the last check that worked, a second run by itself ({dp.unanswered(top)})")
    write(os.path.join(top, dp.LOG_REL, dp.LEDGER_NAME), "started\tdirs\tnote\n" + f"{old}\ta\tred: error (x)\n")
    ok(dp.unanswered(top) == [], "none that is older than seven days")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    write(os.path.join(top, dp.LOG_REL, dp.LEDGER_NAME), "started\tdirs\tbench_commit\tnote\n" + f'{now}\ta\tabc\t"x; error: OSError: x\n{now}\tb\tabc\tred: error (y)\n')
    ok(dp.unanswered(top) == [["a", "b"]], f"a post that broke off behind its commit too, and a quotation mark hides no line ({dp.unanswered(top)})")

    print("--- (xvi) a job whose post waits is no running sitting: origin/main moved, two posts at once")
    sh(w, "git", "pull", "-q", "--ff-only", "origin", "main")
    for with_keys, days in ((True, (4, 5)), (False, (6, 7))):
        if not with_keys:
            os.remove(keys)
        two = [sitting(raw, day) for day in days]
        write(os.path.join(w, "matrices", "x.txt"), f"{days}\n")
        sh(w, "git", "pull", "-q", "--ff-only", "origin", "main")
        commit_paths(w, "Model list: a row", "matrices/x.txt")
        lock, _ = dp.take_lock(b, 0)
        jobs = []
        for n, dirs in enumerate(two):
            with open(os.path.join(tmp, f"job-{n}.log"), "w") as fh:
                jobs.append(subprocess.Popen([sys.executable, os.path.join(b, "scripts", "dashboard_job.py"), sys.executable, POST,
                                              *[os.path.join(b, d) for d in dirs], "--switch", sw], cwd=b, stdout=fh, stderr=fh))
        waiting = wait_for(lambda: all(" dirs in " in open(os.path.join(tmp, f"job-{n}.log")).read() for n in (0, 1)))
        lock.close()
        codes = [wait_for(lambda: j.poll() is not None, 200) and j.returncode for j in jobs]
        for j in jobs:
            j.kill()
        with open(os.path.join(b, "logs", "dashboard-job", "autopilot-ledger.tsv")) as fh:
            notes = "".join(fh.read().splitlines(True)[-2:])
        summary = sh(b, "git", "show", "origin/main:" + summary_rel)
        ok(waiting and codes == [0, 0] and remote_main(r) == at(b) and all(d in summary for dirs in two for d in dirs)
           and "campaign driver" not in notes, f"{'with' if with_keys else 'without'} a page host: both sittings are on origin/main (exits {codes})")


# ---------------------------------------------------------------- main

# Independent copy of the public wording check. Literal names in backticks are code.
MESSAGE_WORDS = ("cell cells pin pins pinned sitting sittings round rounds gate gates line lines lane lanes "
                 "ladder ladders leg legs walk walks walked arm arms").split()
MESSAGE_EXCEPTIONS = (r"command[- ]lines?", r"(?:first|last|one|single|each|per|new|next|same|two|three|\d+)[- ]lines?",
                      r"lines?[- ](?:of \w+|numbers?|segments?|breaks?|by line|endings?)", r"line-(?:oriented|by-line)",
                      r"end of line", r"round[- ]trips?", r"round[- ]robin", r"walk[- ]?through", r"pin (?:code|number)")


def no_ranking_cases(tmp, tools):
    """What a post sends says of no runtime that it is faster than another, and a night of plain records goes out."""
    import dashboard_post as dp
    sw_on, sw_off, _, _, repo, _, _, post_in, last_row, _, at, porcelain, untracked, _ = tools
    print("--- no ranking of runtimes goes into this repository")
    table = ("| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |\n|---|---|---|---|---|---|---|\n"
             "| litert-lm | litert-community/Qwen3-0.6B | short-chat | 48.2 | 49.4 | 3 | nominal |\n"
             "| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 226.8 | 213.3 | 3 | nominal |\n")
    passes = [*table.splitlines(), "| Galaxy S26 | CPU 21, GPU 24, NPU 1 | CPU 8, GPU 12, NPU 5 | – | CPU 3 | CPU 3 | – | 2026-12-23 |",
              "| Device | LiteRT-LM | llama.cpp | MLX (Swift package) | ExecuTorch | ONNX Runtime | Core AI | Newest run |",
              "- `device-runs.csv` — 19907 per-run device records (speed / memory / energy cells)",
              "llama.cpp Qwen3-0.6B short-chat: 12 % slower than its last run", "llama.cpp was still getting faster at its last pass",
              "GATE_FAIL litert-lm-cpu litert-community/LFM3-1.7B-LiteRT native-benchmark-1024x256 first='SPREAD 5.2'",
              "2026-09-14-catalog-int4-vs-int8 litert-lm and llama.cpp", "MLX and llama.cpp: failed 3 times, no tensor of 1 x 256 (or 4x8)",
              "results 2026-12-23 Linux server (Ryzen 9 9950X), litert-lm-cpu: v0.21.0, llama.cpp: b13368", "ryzen 5800x, LiteRT-LM and llama.cpp",
              "it holds the place of the run, best read with the llama.cpp log"]
    stops = ["LiteRT-LM is faster than llama.cpp on this phone", "llama-cpp beats MLX", "On the GPU LiteRT-LM leads, ahead of MLX", "llama.cpp 1.4x LiteRT-LM", "MLX is 3 times as fast as llama.cpp",
             "MLX decodes twice as fast as llama.cpp", "## Runtimes, fastest first",
             "LiteRT-LM is 12 % above llama.cpp", "LiteRT-LM vs. MLX", "LiteRT-LM is the fastest here", "MLX is slower than all the others",
             "ExecuTorch takes second place", "| 1.4× | LiteRT-LM | llama.cpp |", "| Rank | Runtime | tok/s |", "| # | runtime |", "rank,runtime,tok_s",
             "runtime,tok_s,**winner**", "# Leaderboard", "## Runtimes ranked by speed"]
    wrong = [t for t in passes if dp.puts_in_order(t)] + [t for t in stops if not dp.puts_in_order(t)]
    ok(not wrong, f"ranking: {len(passes)} plain texts pass and {len(stops)} that order runtimes do not ({wrong or 'all as they should'})")
    head = "device\tplace\ttask\tnumber\truntime\tset_a\tset_b\tconditions\tprompt"
    row = "Phone\tGPU\tevery long task\tdecode_tps\tlitert-lm\ta-coreai-ios\tb-ios\ta run started with less than 20 % of the battery (2 pairs, 1 rows)\t"
    note = "Mac\tGPU\tLiteRT-LM, llama.cpp\ttwo sets lie 25 % and more apart, each by one launch of its four"
    said = [[t for t in lines if dp.puts_in_order(t, f)] for f in ("devices/conditions-differ.tsv", "methodology/widths.tsv")
            for lines in ([head, row, note], [head + "\twinner", row + "LiteRT-LM is faster than Core AI"])]
    ok([len(s) for s in said] == [0, 2, 0, 2] and dp.puts_in_order(row) and dp.puts_in_order(row, "results/raw/x/a.tsv"),
       f"ranking: a row of the tables made anew each day is read cell by cell, whatever columns it has; other tables as a whole ({said})")
    ok(dp.paragraphs(["LiteRT-LM is", "faster", "", "| a |", "than llama.cpp", "- one", "more"]) == ["LiteRT-LM is faster", "| a |", "than llama.cpp", "- one more"],
       "ranking: a sentence over two lines is read as one, a table's line and a list item stand alone")

    b, r, _, raw = repo("ranking")
    held_, day = [], iter(range(2, 28))

    def night(files):
        """A night with these files in the folder of its runs -> (its folders, the post's exit code)."""
        s = sitting(raw, next(day))
        for name, text in files.items():
            write(os.path.join(b, s[1], name), text)
        return s, post_in(b, s, sw_on)[0]

    write(os.path.join(b, "DASHBOARD.md"), "# Dashboard\n")
    commit_paths(b, "a file that should not be here", "DASHBOARD.md")
    write(os.path.join(b, "DASHBOARD.md"), "# LiteRT-LM is faster than llama.cpp\n")
    write(os.path.join(b, "LEADERBOARD.md"), "# LiteRT-LM is faster than llama.cpp\n")
    s, rc = night({"summary.md": table, "reply.decoded.txt": "LiteRT-LM is faster than llama.cpp.\n", "run1.log": "\udcff llama.cpp beats MLX\n".encode("utf-8", "surrogateescape").decode("latin-1"),
                   "SKIPPED.txt": "SKIPPED llama.cpp x reason=no file\n", "profiles/litert-lm-cpu_a/profile.html": "<p>one row</p>\n"})
    sent = sh(b, "git", "show", "--format=", "--name-only", "HEAD").splitlines()
    ok(rc == 0 and remote_main(r) == at(b) and not [p for p in sent if not p.startswith("results/")]
       and {s[1] + "/summary.md", s[1] + "/profiles/litert-lm-cpu_a/profile.html"} <= set(sent),
       f"ranking: a night with a table of its runs, a row's own profile and a reply that compares goes out; the two files at the top stay here ({rc}, {last_row(b)['push_bench']})")
    for what, files in (("a sentence in a note", {"NOTES.md": "On this phone LiteRT-LM was\nfaster than llama.cpp.\n"}),
                        ("a table with a rank", {"table.md": "| rank | runtime |\n|---|---|\n| 1 | mlx |\n"}),
                        ("a line of the runner's notes", {"SKIPPED.txt": "llama.cpp beats MLX\n"}), ("a second file of notes", {"NOTES-2.txt": "llama.cpp beats MLX\n"}), ("a table for programs", {"order.csv": "rank,runtime\n1,mlx\n"}),
                        ("LEADERBOARD.md in the runs' folder", {"LEADERBOARD.md": "x\n"}), ("DASHBOARD.md deeper in it", {"a/b/DASHBOARD.md": "x\n"}),
                        ("a page", {"profiles/page.html": "<p>x</p>\n"}), ("a note in capitals", {"NOTES.MD": "llama.cpp beats MLX\n"}), ("a picture", {"chart.svg": "<svg/>\n"})):
        before = at(b)
        s, rc = night(files)
        note, review = last_row(b)["note"], os.path.join(b, s[1], "REVIEW.md")
        ok(rc == 1 and at(b) == before == remote_main(r) and "the pre-push check stops it: " in note and next(iter(files)) in note
           and os.path.exists(review) and next(iter(files)) in open(review).read() and all(untracked(b, os.path.join(b, s[1], f)) for f in files),
           f"ranking: {what}: no commit, the file is named, the records stay ({rc}, {note[-170:]!r})")
        held_.append((s, files))
    s, rc = night({})
    ok(rc == 0 and remote_main(r) == at(b), f"ranking: the night after them goes out ({rc}, {last_row(b)['push_bench']})")
    os.remove(os.path.join(b, held_[0][0][1], "NOTES.md"))
    rc = post_in(b, held_[0][0], sw_on)[0]
    ok(rc == 0 and remote_main(r) == at(b), f"ranking: without that sentence its night goes out too ({rc})")

    # made while nothing was pushed, so nobody had looked
    s = sitting(raw, next(day))
    write(os.path.join(b, s[1], "NOTES.md"), "LiteRT-LM beats MLX.\n")
    post_in(b, s, sw_off)
    sha, before = at(b), remote_main(r)
    row = {}
    dp.push_bench(b, "main", sha, None, {"push_bench": True}, row, [], os.path.join(tmp, "ranking-push"))
    ok(sha != before and row["push_bench"].startswith("push refused: it puts runtimes in order") and "NOTES.md" in row["push_bench"]
       and remote_main(r) == before, f"ranking: such a commit is not pushed either ({row['push_bench'][:120]})")
    _, rc = night({})
    ok(rc == 0 and remote_main(r) == at(b) and at(b, "HEAD^") == before and untracked(b, os.path.join(b, s[1], "NOTES.md")),
       f"ranking: the next night takes it off main, its files stay ({rc})")
    write(os.path.join(b, "matrices", "a.cells"), "android llama.cpp some/model short-chat beside=b2\n")
    sh(b, "git", "add", "matrices/a.cells")
    sh(b, "git", "commit", "-q", "-m", "Lists: b2 beside the pinned version")
    said = dp.push(b, at(b), {at(b)}, True, "bench")
    ok(said.startswith("pushed bench ") and remote_main(r) == at(b), f"ranking: lines of a list that another step made go out as before ({said})")
    write(os.path.join(b, "other.txt"), "x\n")
    sh(b, "git", "add", "other.txt")
    sh(b, "git", "commit", "-q", "-m", "results by hand")
    ok("the summary alone (other.txt)" in (dp.ranks_runtimes(b, [at(b)]) or "") and "(LiteRT-LM" not in (dp.ranks_runtimes(b, [at(b)]) or ""),
       "ranking: a path outside the runs and the summary is named")
    sh(b, "git", "rm", "-q", "other.txt")
    write(os.path.join(b, "results", "summary", "once.md"), table)
    sh(b, "git", "add", "results/summary/once.md")
    sh(b, "git", "commit", "-q", "--amend", "-m", "results by hand")
    ok(dp.ranks_runtimes(b, [at(b)]) is None, "ranking: a file that an older builder wrote into the summary passes")
    write(os.path.join(b, "results", "raw", "x-mac", "a.txt"), "x\n")
    sh(b, "git", "add", "results/raw/x-mac")
    sh(b, "git", "commit", "-q", "--amend", "-m", "results: LiteRT-LM is faster than MLX")
    ok("(the message: " in (dp.ranks_runtimes(b, [at(b)]) or ""), "ranking: the message is read as well")
    ok("could not be read" in (dp.ranks_runtimes(b, ["0" * 40]) or ""), "ranking: a commit that cannot be read is not pushed")

    # a run that is added reckons numbers of older rows anew: what such a row said before is no new sentence
    def summary(*rows):
        write(os.path.join(b, "results", "summary", "device-runs.csv"), "source,runtime,decode_tps,first_step_ms,session_rejected\n" + "".join(rows))
        sh(b, "git", "add", "results/summary/device-runs.csv")
        sh(b, "git", "commit", "-q", "-m", "results: the summary rebuilt")
        return dp.ranks_runtimes(b, [at(b)]) or ""
    why = '"an operator\'s slip: llama.cpp gave 3.1 tok/s against 30.5, the litert-lm-gpu anchor (20.4 vs 20.6) was as ever"'
    first = summary(f"old/run1.json,litert-lm-gpu,20.5,73.7,{why}\n", "old/run2.json,llama.cpp,30.1,,\n")
    again = summary(f"old/run1.json,litert-lm-gpu,20.5,65.3,{why}\n", "old/run2.json,llama.cpp,30.1,12.5,\n", "new/run1.json,llama.cpp,31.0,12.6,\n")
    moved = summary("new/run1.json,llama.cpp,31.0,12.6,\n", "old/run2.json,llama.cpp,30.1,12.5,\n", f"old/run1.json,litert-lm-gpu,,65.3,{why}\n")
    ok("device-runs.csv" in first and not again and not moved,
       f"ranking: a row whose numbers alone were reckoned anew goes out with the words it had, also at another place ({first[:60]!r}, {again!r}, {moved!r})")
    other_words = summary("new/run1.json,llama.cpp,31.0,12.6,\n", "old/run2.json,llama.cpp,30.1,12.5,\n", 'old/run1.json,litert-lm-gpu,,65.3,"faster than llama.cpp"\n')
    ok("device-runs.csv" in other_words, f"ranking: a new sentence in an old row is read, with the runtime beside it ({other_words[:60]!r})")


def brought_cases(tmp, tools):
    """(ix) d: files that lie here untracked and that origin/main brings with the same bytes, as a sitting does that was measured here and
    posted from another checkout. The checkout goes over them, and they never leave the disk: the same file (inode) is there all the
    time. Nothing else is entered, committed or lost by it."""
    import dashboard_post as dp
    (sw_on, sw_off, summary_rel, windows_dir, repo, win_commit, windows_results,
     post_in, last_row, rows_of, at, porcelain, untracked, page_fixture) = tools
    theirs = "results/raw/2026-10-18-another-job-mac/rec.jsonl"

    def files(b, dirs):
        """{path: (which file on the disk, its mode, its bytes)} of all that lies in these folders."""
        found = {}
        for d in dirs:
            for folder, _, names in os.walk(os.path.join(b, d)):
                for name in names:
                    path = os.path.join(folder, name)
                    with open(path, "rb") as fh:
                        found[os.path.relpath(path, b)] = os.stat(path).st_ino, os.stat(path).st_mode, fh.read()
        return found

    def staged(b):
        return set(sh(b, "git", "diff", "--cached", "--name-only", "--no-renames").splitlines())

    def in_commit(b, name="HEAD"):
        return {p for p in sh(b, "git", "show", "--name-only", "--format=", name).splitlines() if not p.startswith("results/summary/")}

    def elsewhere(name):
        """A sitting that lies in checkout b, posted from checkout w -> (b, r, w, raw, its dirs, w's commit). In b one of its folders
        has a file that was not posted, and another job's record is staged."""
        b, r, w, raw = repo(f"brought-{name}")
        s = sitting(raw, 24)
        for d in s:
            shutil.copytree(os.path.join(b, d), os.path.join(w, d))
        rc, _ = post_in(w, s, sw_on)
        there = at(w)
        write(os.path.join(b, s[1], "mine.txt"), "not posted\n")
        write(os.path.join(b, theirs), "{}\n")
        sh(b, "git", "add", "--", theirs)
        ours = files(b, s)
        same = [p for p in in_commit(w) if p in ours and ours[p][2] == files(w, s)[p][2]]
        ok(rc == 0 and remote_main(r) == there and len(same) == len(ours) - 1 >= 4,
           f"{name}: posted from the other checkout; {len(same)} of the {len(ours)} files here are on main with the same bytes (exit {rc})")
        return b, r, w, raw, s, there

    def cut(b, how):
        """dp.fast_forward, killed where git's merge would begin (HOW: what is done there instead)."""
        run = subprocess.run

        def until(args, *more, **kw):
            if "merge" in args and "--ff-only" in args:
                how(args[-1])
                raise KeyboardInterrupt
            return run(args, *more, **kw)
        sh(b, "git", "fetch", "-q", "origin")
        with patch.object(dp.subprocess, "run", until), contextlib.suppress(KeyboardInterrupt):
            dp.fast_forward(b, "main", True, False)

    print("--- (ix) d1: a sitting measured here and posted from another checkout: the next post goes over it")
    b, r, w, raw, s, there = elsewhere("two-checkouts")
    before, h0 = files(b, s), at(b)
    third = sitting(raw, 25)
    rc, out = post_in(b, third, sw_on)
    row = last_row(b)
    now = files(b, s)
    ok(rc == 0 and at(b, "HEAD~1") == there and remote_main(r) == at(b) and f"fast-forwarded main {h0[:8]}..{there[:8]}" in row["note"],
       f"d1: exit {rc}, the commit on origin's tip, pushed ({row['note'][:200]})")
    ok(all(now.get(p) == f for p, f in before.items()) and set(now) - set(before) <= in_commit(b, there),
       f"d1: every file that lay here is the same one, none was written again (new beside them: {sorted(set(now) - set(before))})")
    ok({p for p in porcelain(b) if not p.startswith(" M results/summary")} == {f"?? {s[1]}/mine.txt", f"A  {theirs}"},
       f"d1: the file that was not posted is untracked, the other job's record staged, the rest clean ({sorted(porcelain(b))[:5]})")
    ok(in_commit(b) and all(p.startswith(tuple(third)) for p in in_commit(b)), f"d1: the post's commit holds its own sitting alone ({len(in_commit(b))} files)")

    for what in ("other bytes", "another mode"):
        print(f"--- (ix) d2: one of these files has {what} here: nothing is touched, and the note names it")
        b, r, w, raw, s, there = elsewhere(what.replace(" ", "-"))
        odd = f"{s[1]}/SESSION.json"
        if what == "other bytes":
            write(os.path.join(b, odd), "\n", "a")
        else:
            os.chmod(os.path.join(b, odd), 0o755)
        before, h0, dirty = files(b, s), at(b), porcelain(b)
        sh(b, "git", "fetch", "-q", "origin")
        asked, index_only = [], dp.index_only
        with patch.object(dp, "index_only", lambda *how: asked.append(how[1]) or index_only(*how)):
            note, saved = dp.fast_forward(b, "main", True, False)
        ok(at(b) == h0 and saved is None and not asked and files(b, s) == before and porcelain(b) == dirty and not os.path.exists(dp.move_note(b)),
           f"d2: the checkout and its files as they were, and its index not written ({sorted(porcelain(b) ^ dirty)[:3]}, {asked})")
        ok(f"git refused it ({odd} lies here in no commit and is not what {there[:8]} brings;" in note, f"d2: {note[:300]}")

    print("--- (ix) d3: git refuses for another reason: the entries go out of the index again, the files stay")
    b, r, w, raw, s, there = elsewhere("refused")
    win_commit(w, "a README line", {"README.md": "bench\nwindows\n"})
    write(os.path.join(b, "README.md"), "bench, edited by another job\n")
    before, h0, dirty = files(b, s), at(b), porcelain(b)
    note, _ = dp.fast_forward(b, "main", True, False)
    ok(at(b) == h0 and files(b, s) == before and porcelain(b) == dirty and "README.md" in note and "lies here" not in note
       and not os.path.exists(dp.move_note(b)), f"d3: all as it was ({sorted(porcelain(b) ^ dirty)[:3]}; {note[:200]})")

    print("--- (ix) d4: killed between the entries and git's move; a post commits while they are there; then the next one goes through")
    b, r, w, raw, s, there = elsewhere("killed-before")
    before = files(b, s)
    brings = set(before) - {f"{s[1]}/mine.txt"}
    cut(b, lambda target: None)
    ok(staged(b) == brings | {theirs} and os.path.exists(dp.move_note(b)) and files(b, s) == before,
       f"d4: the entries and the note of the move are left, every file is there ({len(staged(b))} entries)")
    third = sitting(raw, 25)
    rc, out = post_in(b, third, sw_off)
    ok(rc == 0 and in_commit(b) and all(p.startswith(tuple(third)) for p in in_commit(b)) and staged(b) == brings | {theirs},
       f"d4: a post's own commit holds neither the entries nor the other job's record, and leaves both ({sorted(in_commit(b))[:2]})")
    said = dp.mend_move(b)
    ok(said is None and staged(b) == {theirs} and files(b, s) == before and all(f"?? {p}" in porcelain(b) for p in before)
       and not os.path.exists(dp.move_note(b)), f"d4: the entries are taken out, also on a later HEAD, and the files are untracked again ({said})")
    rc, out = post_in(b, sitting(raw, 26), sw_on)
    row, now = last_row(b), files(b, s)
    ok(rc == 0 and at(b) == remote_main(r) and all(now.get(p) == f for p, f in before.items()) and staged(b) == {theirs}
       and dp.git(b, "merge-base", "--is-ancestor", there, "HEAD")[0] == 0,
       f"d4: the recovery replays what waited, and the checkout goes to main over the same files (exit {rc}; {row['note'][:260]})")

    print("--- (ix) d5: killed after git wrote its files and the index, before HEAD: git's own files go, those that lay here stay")
    b, r, w, raw, s, there = elsewhere("killed-after")
    tip = windows_results(w)
    before, h0, dirty = files(b, s), at(b), porcelain(b)
    cut(b, lambda target: sh(b, "git", "read-tree", "-m", "-u", h0, target))
    wrote = os.path.exists(os.path.join(b, windows_dir, "rec.jsonl"))
    said = dp.mend_move(b)
    ok(wrote and said is None and at(b) == h0 and files(b, s) == before and porcelain(b) == dirty and not os.path.exists(os.path.join(b, windows_dir, "rec.jsonl")),
       f"d5: put back whole ({said}; {sorted(porcelain(b) ^ dirty)[:3]})")
    note, _ = dp.fast_forward(b, "main", True, False)
    now = files(b, s)
    ok(at(b) == tip and all(now.get(p) == f for p, f in before.items()) and staged(b) == {theirs}, f"d5: and the next one goes through ({note})")

    print("--- (ix) d6: a file that grows between the look and its entry: all go out again, the note names it, and it blocks nothing for good")
    b, r, w, raw, s, there = elsewhere("grows")
    odd, before, dirty, h0, index_only = f"{s[1]}/SESSION.json", files(b, s), porcelain(b), at(b), dp.index_only

    def grows(top, how, paths):
        if how == "--add":
            write(os.path.join(b, odd), "one more line\n", "a")
        return index_only(top, how, paths)
    sh(b, "git", "fetch", "-q", "origin")
    with patch.object(dp, "index_only", grows):
        note, _ = dp.fast_forward(b, "main", True, False)
    now = files(b, s)
    ok(at(b) == h0 and porcelain(b) == dirty and [p for p in before if now.get(p) != before[p]] == [odd] and f"({odd} lies here in no commit" in note
       and not os.path.exists(dp.move_note(b)), f"d6: refused, no entry is left ({sorted(porcelain(b) ^ dirty)[:3]}; {note[:200]})")
    write(os.path.join(b, odd), before[odd][2], "wb")
    note, _ = dp.fast_forward(b, "main", True, False)
    ok(at(b) == there and files(b, s)[odd] == before[odd] and staged(b) == {theirs}, f"d6: with its old bytes the next one goes through ({note})")

    print("--- (ix) d7: a file of the sitting arrives while the checkout is looked at, and git refuses: it is not taken for git's own")
    b, r, w, raw, s, there = elsewhere("late")
    win_commit(w, "a README line", {"README.md": "bench\nwindows\n"})
    write(os.path.join(b, "README.md"), "bench, edited by another job\n")
    late, before, dirty, look = os.path.join(b, s[1], "SESSION.json"), files(b, s), porcelain(b), dp.brought
    os.rename(late, os.path.join(tmp, "late.json"))

    def arrives(top, added):
        os.rename(os.path.join(tmp, "late.json"), late)
        return look(top, added)
    sh(b, "git", "fetch", "-q", "origin")
    with patch.object(dp, "brought", arrives):
        note, _ = dp.fast_forward(b, "main", True, False)
    ok(files(b, s) == before and porcelain(b) == dirty and "README.md" in note, f"d7: every file is there ({sorted(set(before) - set(files(b, s)))}; {note[:160]})")

    print("--- (ix) d8: a sparse checkout that leaves results/raw out: nothing is entered, and the files stay on the disk")
    b, r, w, raw, s, there = elsewhere("sparse")
    sh(b, "git", "sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/")
    before = files(b, s)
    sh(b, "git", "fetch", "-q", "origin")
    note, _ = dp.fast_forward(b, "main", True, False)
    now = files(b, s)
    ok(len(before) >= 5 and at(b) == there and all(now.get(p) == f for p, f in before.items()), f"d8: {len(before)} files lay there, {len(now)} do ({note})")

    print("--- (ix) d9: main has this checkout's results under other hashes: the same on the recovery's way")
    b, r, w, raw = repo("brought-replayed")
    s = sitting(raw, 24)
    post_in(b, sitting(raw, 23), sw_off)
    windows_results(w)
    rc, _ = post_in(b, [], sw_on, "--left", "--goes-on")        # sent, and the checkout stays where it is
    sh(w, "git", "pull", "-q", "--ff-only", "origin", "main")
    win_commit(w, "a README line", {"README.md": "bench\nwindows\n"})
    for d in s:
        shutil.copytree(os.path.join(b, d), os.path.join(w, d))
    rc2, _ = post_in(w, s, sw_on)
    there, h0 = at(w), at(b)
    write(os.path.join(b, theirs), "{}\n")
    sh(b, "git", "add", "--", theirs)
    write(os.path.join(b, "README.md"), "bench, edited by another job\n")
    before, dirty = files(b, s), porcelain(b)
    sh(b, "git", "fetch", "-q", "origin")
    ok((rc, rc2) == (0, 0) and remote_main(r) == there and dp.git(b, "merge-base", "--is-ancestor", h0, there)[0] == 1, f"d9: HEAD is not below main (exit {rc}, {rc2})")
    note, _ = dp.fast_forward(b, "main", True, False)
    ok(at(b) == h0 and files(b, s) == before and porcelain(b) == dirty and "README.md" in note and not os.path.exists(dp.move_note(b)),
       f"d9: refused over an edit: no file is lost by the way back ({sorted(porcelain(b) ^ dirty)[:3]}; {note[:260]})")
    sh(b, "git", "checkout", "-q", "--", "README.md")
    note, _ = dp.fast_forward(b, "main", True, False)
    now = files(b, s)
    ok(at(b) == there and all(now.get(p) == f for p, f in before.items()) and staged(b) == {theirs}, f"d9: and without the edit it goes to main over the same files ({note})")


def untracked_page_file_case(tmp):
    """page_commit: an untracked dist/regression.json that differs from the build holds the page
    (`git add dist` would commit it in place of the file the red step compared); one equal to the
    build is committed as it is."""
    print("--- the page commit: an untracked dist/regression.json that differs from the build holds the page")
    import dashboard_post
    base = os.path.join(tmp, "untracked-page")
    repo, remote, out = (os.path.join(base, n) for n in ("page", "page.git", "out"))
    new_repo(repo, remote)
    write(os.path.join(repo, "dist", "index.html"), "old page\n")
    commit_paths(repo, "dist: the first page", "dist")
    for n, text in (("index.html", "new page\n"), ("cells.csv", "cell\n"), ("regression.json", '{"red": 4}\n')):
        write(os.path.join(out, n), text)
    stale = os.path.join(repo, "dist", "regression.json")
    write(stale, '{"red": 3}\n')
    head = sh(repo, "git", "rev-parse", "HEAD")
    sha, why = dashboard_post.page_commit(repo, out, lambda old, new: "dist: the page\n", base)
    ok(sha is None and "regression.json" in (why or "") and sh(repo, "git", "rev-parse", "HEAD") == head
       and open(stale).read() == '{"red": 3}\n' and open(os.path.join(repo, "dist", "index.html")).read() == "old page\n",
       f"held, nothing committed, the untracked file as it was ({why})")
    os.chmod(stale, 0)
    try:
        sha, why = dashboard_post.page_commit(repo, out, lambda old, new: "dist: the page\n", base)
    finally:
        os.chmod(stale, 0o644)
    ok(sha is None and "cannot be read" in (why or "") and sh(repo, "git", "rev-parse", "HEAD") == head,
       f"an unreadable untracked copy: held, no exception ({why})")
    os.remove(stale)
    write(os.path.join(base, "saved.json"), '{"red": 4}\n')
    os.symlink(os.path.join("..", "..", "saved.json"), stale)
    sha, why = dashboard_post.page_commit(repo, out, lambda old, new: "dist: the page\n", base)
    ok(sha is None and "link" in (why or "") and os.path.islink(stale) and sh(repo, "git", "rev-parse", "HEAD") == head,
       f"an untracked link with the build's bytes: held, the link as it was ({why})")
    os.remove(stale)
    write(stale, '{"red": 4}\n')
    sha, why = dashboard_post.page_commit(repo, out, lambda old, new: "dist: the page\n", base)
    ok(sha is not None and sh(repo, "git", "show", "HEAD:dist/regression.json") == '{"red": 4}',
       f"an untracked copy equal to the build: committed ({why})")


def message_words(text):
    scan = re.sub(r"`[^`\n]*`", " ", text)
    for phrase in MESSAGE_EXCEPTIONS:
        scan = re.sub(phrase, " ", scan, flags=re.I)
    return [w for w in MESSAGE_WORDS
            if re.search(rf"\b{w}\b", scan, 0 if w in {"arm", "arms", "pin", "pins"} else re.I)]


def public_message_case(facts):
    import dashboard_post as dp
    # Exercise copied details as well as the optional screen, retry and page clauses.
    facts = dict(facts, failures=["(gate retry) round=1", " ".join(MESSAGE_WORDS[:12])],
                 flagged=["retry"], deferred=["pending"], skipped=["one"])
    facts["screen"] = {"cells": 1, "fail": [("runtime", "model", "task", 1, 2)]}
    quoted = " ".join(MESSAGE_WORDS[12:])
    bench = dp.commit_message(facts, 1, 3, [("source", "other", quoted)])
    ok("; spread-check re-runs deferred at release_by: 1 (" in bench and "not on the phone" not in bench, "a deferred re-run")
    lacking = dp.commit_message(dict(facts, deferred=["GATE_DEFERRED c verdict=NO_TOOL engines/x is not on the phone: row=r"]), 1, 3, [])
    ok("; not run, the engine was not on the phone: 1 (" in lacking and "re-runs deferred" not in lacking,
       "a row whose engine was not on the phone is not called a re-run")
    page = dp.page_message("12345678", facts, set(), {"row"}, [("fixture", 0, 0)],
                           "rows with a number before and none now: 1")
    ok(not message_words(bench) and "(spread-check retry) pass=1" in bench, "public bench wording")
    ok(not message_words(page), "public page wording")
    details = "gate retries kept: 1 (FLAGGED.txt); past the line 2; cells.csv"
    ok(dp.public_text(details) == "spread-check retries kept: 1 (`FLAGGED.txt`); past the limit of 2; `cells.csv`",
       "quoted phrases and filenames use the public message wording")
    allowed = "ARM PIN command line two lines end of line round trip line-oriented walkthrough pin code `a.cells`"
    ok(dp.public_text(allowed) == allowed and not message_words(allowed), "literal names and permitted phrases")


def job_message_case(tmp):
    """Freeze both complete messages of the existing anchor/payload fixture."""
    import dashboard_post as dp
    dirs = sitting(os.path.join(tmp, "results/raw"), 1, names=True)
    facts = dp.sitting_facts(tmp, dirs)
    public_message_case(facts)
    import record_truth
    import sitting_facts
    # A release can carry any rule by its own name when held_rows.py has no words for it.
    rules = {*dp.held.WORDS, *dp.held.REPEAT, *dp.held.PERSON, *dp.ACTION, *record_truth.RULES,
             *sitting_facts.MARKS, "busy-launch"}
    refused = []
    for rule in sorted(rules):
        row = dp.held.Row(("runtime", "model", "task", "v2"))
        row.add(rule, None)
        tag, n, why = dp.held.release_words([dict(group=row.group, why_public=row.why())])[0]
        back = [(rule, row.why()), (f"beside {tag}", f"{dp.lines_of(n)}, {why}")]
        msg = dp.commit_message(dict(facts, rows_back=back), 1, 3, [])
        if dp.REFUSED_WORDS.search(msg) or dp.STANDING_WORDS.search(msg) or dp.public_text(row.why()) not in msg:
            refused.append(rule)
    ok(not refused, f"every held row and release passes the message check (refused {refused})")
    # a hand sitting's cells file outside the repository: its file name only, never its private folder
    for outside in ("/Users/someone/work/drafts/p8/pair-3.cells", "~/work/pair-3.cells"):
        named = dp.quote_matrix(outside)
        ok(named == "`pair-3.cells` (a cells file outside the repository)" and "/" not in named,
           f"a cells file outside the repository is named by its file name only: {named!r}")
    ok(dp.quote_matrix("matrices/x.cells (android rows)") == "`matrices/x.cells` (android rows)",
       "a repository cells file keeps its path, quoted")
    annotated = dict(facts, cells=[("matrices/vl-response-v1.cells (android rows)", 12, 12)])
    msg = dp.commit_message(annotated, 1, 4, [])
    ok("12/12 configurations of `matrices/vl-response-v1.cells` (android rows) in one" in msg,
       "matrix annotation stays outside filename backticks")
    zone = facts["start"].tzname()
    subject = "2026-10-01 Mac Studio (M4 Max) (Mac16,9)"
    expected = (f"results {subject}, litert-lm: v0.0.1, mlx-swift: abc1234: 2/2 configurations of "
                f"`matrices/dashboard-text-v1.cells` in one dashboard-job run 02:00–03:19 {zone} "
                "(anchor admitted: anchor nominal, first session on this device; thermal nominal); "
                "text check 0/0 (no run carries one); cpu-capped counted 0/13, past the limit of 0; "
                "FAILURES: none; results/summary rebuilt from the git index (1 -> 4 lines)\n")
    ok(dp.commit_message(facts, 1, 4, []) == expected, "job bench message is byte-identical")
    fell = dp.commit_message(dp.sitting_facts(tmp, dirs, [{"name": "a", "kind": "b", "fell": [{}, {}]}, {"name": "c", "kind": "b"}]), 1, 4, [])
    ok("; FAILURES: none; reply fell in 2 of 13 runs (`reply_fell.json`; they count, marked, and give no order); results/summary "
       in fell and MSG_RE.match(fell.strip()) and not dp.STANDING_WORDS.search(fell) and not message_words(fell),
       "launches whose reply fell are in the message")
    expected_page = (f"dist: the page from the bench at 12345678 — the {subject} dashboard-job run "
                     f"02:00–03:19 {zone} committed there; `cells.csv` 1 rows added, 1 removed (1 rows); "
                     "checks: check PASS\n")
    ok(dp.page_message("12345678", facts, {"a"}, {"b"}, [("check", 0, 0)]) == expected_page,
       "job page message is byte-identical")


def capped_count_case(tmp):
    """The message counts a capped run as the renderer pools it: an Android CPU run past the line counts on a
    long input, not on a short one, and not with an old release of the protocol task."""
    import dashboard_post as dp
    for task, version, want in (("native-benchmark-1024x256", "v0.21.0", (1, 0)), ("native-benchmark-1024x256", "v0.18.0", (0, 1)),
                                ("short-chat", "v0.21.0", (0, 1))):
        d = f"results/raw/capped-{task}-{version}"
        cell_file(os.path.join(tmp, d), "litert-lm-cpu", "model", version, n=1, task=task,
                  device={"modelIdentifier": "SM-S942Q", "systemName": "Android"},
                  conditions={"protocolFlags": ["cpu-capped"],
                              "cpuMaxFreqMHz": {"policy0": {"min": 100, "hw": 200}}})
        facts = dp.sitting_facts(tmp, [d])
        ok((facts["capped_in"], facts["capped_past"]) == want,
           f"a CPU run of {task} half capped: counted / past = {want} "
           f"({facts['capped_in']}, {facts['capped_past']})")


def hand_message_case(tmp):
    """A directory's name need not encode its actual record dates or device."""
    import dashboard_post as dp
    dirs = ["results/raw/first-hand", "results/raw/second-hand"]
    for d, date in zip(dirs, ["2026-12-01", "2026-12-02"]):
        # Naive timestamps, like job session times, are in the host's local zone.
        cell_file(os.path.join(tmp, d), "llama.cpp", "model", "b11721", n=1,
                  timestamp=f"{date}T12:00:00", device={"modelIdentifier": "SM-S942Q"})
    facts = dp.sitting_facts(tmp, dirs)
    public_message_case(facts)
    subject = "2026-12-01–2026-12-02 Galaxy S26 (SM-S942Q)"
    runs = "hand runs first-hand, second-hand"
    expected = (f"results {subject}, llama.cpp: b11721: {runs}; text check 0/0 (no run carries one); "
                "cpu-capped counted 0/2, past the limit of 0; FAILURES: none; "
                "results/summary rebuilt from the git index (3 -> 5 lines)\n")
    ok(dp.commit_message(facts, 3, 5, []) == expected, "hand bench message matches the records and both dirs")
    expected_page = (f"dist: the page from the bench at 12345678 — the {subject} {runs} committed there; "
                     "`cells.csv` 1 rows added, 0 removed (1 rows); checks: fixture PASS\n")
    ok(dp.page_message("12345678", facts, set(), {"row"}, [("fixture", 0, 0)]) == expected_page,
       "hand page message matches the records and both dirs")


# `ps` as a post asks for it (running_drivers): this test's own processes alone, so that a sitting or another test of the same
# scripts on this computer is none of the ones it counts. Every other call goes to the real one.
STUB_PS = """#!/bin/sh
[ "$*" = "-Ao pid=,ppid=,args=" ] || exec {ps} "$@"
{ps} "$@" | LC_ALL=C awk -v top={top} '{{ up[$1] = $2; line[NR] = $0; pid[NR] = $1 }}
END {{ for (i = 1; i <= NR; i++) {{ p = pid[i]; for (n = 0; p != top && p > 1 && n < 99; n++) p = up[p]; if (p == top) print line[i] }} }}'
"""


# Every function of cases that has to run, by the alphabet and one a line, so that two changes seldom meet in one line. One that a merge has
# lost from main() is still here, and the test then ends with 2.
MUST_RUN = """
brought_cases
capped_count_case
device_id_scrub_cases
earlier_cases
ff_cases
hand_message_case
job_message_case
moved_cases
no_ranking_cases
page_lock_cases
public_message_case
review_again_cases
stopped_cases
untracked_page_file_case
waiting_cases
""".split()


def not_as_listed(text):
    """The functions of cases in `text`, this file, that stand only there or only in MUST_RUN, or twice, or that nothing uses."""
    body = ast.parse(text).body
    here = [n.name for n in body if isinstance(n, ast.FunctionDef) and re.fullmatch(r"\w+_cases?", n.name)]
    used = {n.id for part in body for n in ast.walk(part) if isinstance(n, ast.Name)}
    return sorted(set(here) ^ set(MUST_RUN) | {n for n in here + MUST_RUN if max(here.count(n), MUST_RUN.count(n)) > 1} | set(here) - used)


def lists_hold(text):
    """What not_as_listed says when one function is lost, or only its call."""
    lost = [n for n in MUST_RUN if not_as_listed(re.sub(rf"^def {n}\(", "def other(", text, flags=re.M)) != [n]
            or not_as_listed(re.sub(rf"(?<!def )\b{n}\b", "ok", text)) != [n]]
    ok(not lost, f"each of the {len(MUST_RUN)} functions of cases is missed by its name when it or its call is lost ({lost or 'none is overlooked'})")


def local_phone(tmp):
    """The folder name says no phone here: the phone is read from the record."""
    bench = os.path.join(tmp, "local-phone")
    new_repo(bench, bench + ".git")
    sh(bench, "git", "commit", "-q", "--allow-empty", "-m", "initial")
    before = sh(bench, "git", "rev-parse", "HEAD")
    switch = os.path.join(tmp, "local-off.json")
    write(switch, json.dumps(dict(push_bench=False, push_page=False, publish=False, page_repo="")))
    folder = os.path.join(bench, "results/raw/2026-10-01-local-android")
    path = os.path.join(folder, "run.json")
    original = json.dumps({"device": {"modelIdentifier": "Pixel 9 (DDP tokay-35)"}, "metrics": {}})
    write(path, original)
    p = subprocess.run([sys.executable, POST, folder, "--switch", switch], cwd=bench, capture_output=True, text=True)
    with open(path) as fh:
        ok(p.returncode == 2 and "Results from Pixel phones are not published here." in p.stdout + p.stderr and fh.read() == original
           and sh(bench, "git", "rev-parse", "HEAD") == before and not sh(bench, "git", "ls-files"),
           "publication fails without changing the record, committing it or staging it")


def run(names):
    with open(__file__, encoding="utf-8") as fh:
        text = fh.read()
    lost = not_as_listed(text)
    if lost:
        print(f"NOT AS LISTED: {', '.join(lost)}: in this file or in MUST_RUN alone, or nothing uses it; nothing was run")
        return 2
    lists_hold(text)
    from dashboard_post import gone_files
    with tempfile.TemporaryDirectory() as folder:
        first = {"sittings": [{"files": ["first.jsonl.attempt1", "final.jsonl"]}]}
        write(os.path.join(folder, "final.jsonl"), "")
        ok(gone_files(folder, first) == ["first.jsonl.attempt1"], "a missing file from the first attempt is a missing held record")
    tmp = tempfile.mkdtemp(prefix="dashboard-post-selftest-")
    local_phone(tmp)
    write(os.path.join(tmp, "bin", "ps"), STUB_PS.format(ps=shutil.which("ps"), top=os.getpid()))
    os.chmod(os.path.join(tmp, "bin", "ps"), 0o755)
    os.environ["PATH"] = os.path.join(tmp, "bin") + os.pathsep + os.environ["PATH"]
    os.environ.pop("BENCH_BESIDE_LOG", None)        # this computer's own log says nothing of the made-up sets (test_beside_log.py)
    if any(CASES[name] in POSTS for name in names):
        _warm.append(warm_python.Warm(POST, also=[os.path.join(ROOT, "scripts", "session_check.py")], asked_once=ROOT))
        tools = checkout_tools(tmp)
    for name in names:
        case = CASES[name]
        if case in POSTS and case != main:
            case(tmp, tools)
        elif case in MESSAGES:
            case(os.path.join(tmp, MESSAGES[case]))
        else:
            case(tmp)
    if _warm:
        _warm.pop().close()

    if _fails:
        print(f"\n{len(_fails)} failure(s); temp dir kept: {tmp}")
        return 1
    shutil.rmtree(tmp)
    print("\nselftest OK")
    return 0


def main(tmp):
    bench, page = os.path.join(tmp, "bench"), os.path.join(tmp, "page")
    bench_remote, page_remote = os.path.join(tmp, "bench.git"), os.path.join(tmp, "page.git")
    raw = os.path.join(bench, "results", "raw")
    ledger_path = os.path.join(bench, "logs", "dashboard-job", "autopilot-ledger.tsv")
    marker = os.path.join(tmp, "published.txt")

    new_repo(bench, bench_remote)
    write(os.path.join(bench, ".gitignore"), "/logs/\n")
    write(os.path.join(bench, "README.md"), "bench\n")
    write(os.path.join(bench, "scripts", "build_summary.py"), STUB_BUILD_SUMMARY)
    write(os.path.join(bench, "scripts", "regression_watch.py"), STUB_RED)
    sh(bench, sys.executable, "scripts/build_summary.py")
    commit_paths(bench, "initial", ".gitignore", "README.md", "scripts", "results/summary")
    new_repo(page, page_remote)
    write(os.path.join(page, "build.py"), STUB_PAGE_BUILD)
    for c in ("check_against_bench_dashboard", "check_regression", "check_aa", "render_check"):
        write(os.path.join(page, "tools", c + ".py"), STUB_CHECK)
    write(os.path.join(page, "tools", "publish_gcs.sh"), STUB_PUBLISH)
    for n in ("index.html", "cells.csv", "cells.json", "regression.json", "regression.csv", "aa.json", "aa.csv",
              "screenshot-overview.png"):
        write(os.path.join(page, "dist", n), "old\n")
    commit_paths(page, "dist: the first page", "build.py", "tools", "dist")
    bench0, page0 = remote_main(bench_remote), remote_main(page_remote)

    switches = {}
    for name, on in (("off", ()), ("bench", ("push_bench",)), ("page", ("push_page",)),
                     ("publish", ("publish",)), ("all", ("push_bench", "push_page", "publish"))):
        sw = {k: k in on for k in ("push_bench", "push_page", "publish")}
        sw["page_repo"] = page
        switches[name] = os.path.join(tmp, f"switch-{name}.json")
        write(switches[name], json.dumps(sw))

    # another job's work in the same checkout: a staged record, an untracked campaign dir, an
    # untracked file, an unstaged edit — none of it belongs in the post's commit or summary
    write(os.path.join(raw, "2026-09-30-other-lane-staged-mac", "rec.jsonl"), "{}\n")
    sh(bench, "git", "add", "--", "results/raw/2026-09-30-other-lane-staged-mac")
    write(os.path.join(raw, "2026-09-30-other-lane-untracked-mac", "rec.jsonl"), "{}\n")
    write(os.path.join(bench, "notes-other-lane.txt"), "mine\n")
    write(os.path.join(bench, "README.md"), "bench, edited by another lane\n")

    def post(dirs, switch="off", *extra, env=None, plain=False):
        args = [os.path.join(bench, d) for d in dirs] + ["--switch", switches[switch]] + list(extra)
        env = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, **(env or {}))
        p = (subprocess.run([sys.executable, POST] + args, cwd=bench, capture_output=True, text=True, env=env) if plain
             else _warm[0].run(args, cwd=bench, env=env))
        return p.returncode, p.stdout + p.stderr

    def head():
        return sh(bench, "git", "rev-parse", "HEAD")

    def ledger():
        if not os.path.exists(ledger_path):
            return []
        with open(ledger_path) as fh:
            lines = fh.read().splitlines()
        cols = lines[0].split("\t")
        return [dict(zip(cols, ln.split("\t"))) for ln in lines[1:]]

    def committed_files(rev="HEAD"):
        return set(sh(bench, "git", "show", "--name-only", "--format=", rev).splitlines())

    def staged():
        return set(sh(bench, "git", "diff", "--cached", "--name-only").splitlines())

    def status():
        p = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=bench,
                           capture_output=True, text=True)
        return p.stdout.splitlines()     # not stripped: " M" keeps its leading space

    other_state = {"?? notes-other-lane.txt", "?? results/raw/2026-09-30-other-lane-untracked-mac/rec.jsonl",
                   " M README.md", "A  results/raw/2026-09-30-other-lane-staged-mac/rec.jsonl"}

    def others_intact(when):
        st = set(status())
        ok(other_state <= st, f"{when}: the other lane's staged record still staged, its untracked files "
                              f"untracked, its edit unstaged ({sorted(other_state - st) or 'all there'})")

    print("--- --dry-run: the plan and the message, nothing written")
    s1 = sitting(raw, 1, names=True)
    console = os.path.join(bench, s1[1], "console.txt")
    before_console = open(console).read()
    h0, lines0 = head(), ledger()
    rc, out = post(s1, "off", "--dry-run")
    ok(rc == 0 and "message: results 2026-10-01 Mac Studio (M4 Max) (Mac16,9)" in out,
       f"dry run exit {rc}, the message printed")
    ok(head() == h0 and ledger() == lines0 and open(console).read() == before_console
       and not any(os.path.exists(os.path.join(bench, d, n)) for d in s1 for n in ("REVIEW.md", "text_screen.json"))
       and "would write text_screen.json" in out,
       "dry run: HEAD, the files (no scrub), the ledger, REVIEW.md and text_screen.json untouched (the checker's "
       "--no-text-screen: 'would write')")

    print("--- (i)-(iv), (viii): a PASS sitting with the switch off")
    rec_path = os.path.join(bench, s1[1], "app-path-mac", "litert-lm_extra_run9.json")
    rec_before = json.load(open(rec_path))
    dat_path = os.path.join(bench, s1[1], "sampler.dat")
    dat_before = open(dat_path, "rb").read()
    rc, out = post(s1, "off", plain=True)
    ok(rc == 0, f"exit {rc}")
    ok(sh(bench, "git", "rev-parse", "HEAD~1") == h0, "one commit on top of the HEAD it started from")
    files = committed_files()
    want = {p for d in s1 for p in sh(bench, "git", "ls-files", "--", d).splitlines()} | {"results/summary/device-runs.csv"}
    ok(files == want and all(f.startswith(tuple(s1)) or f == "results/summary/device-runs.csv" for f in files)
       and {f"{d}/text_screen.json" for d in s1} <= files,
       f"(i) the commit carries the sitting's {len(want) - 1} files (each dir's text_screen.json among them) and "
       f"the summary, nothing else")
    others_intact("(i)")
    msg = sh(bench, "git", "log", "-1", "--format=%B").strip()
    ok("\n" not in msg and MSG_RE.match(msg) is not None, f"(ii) one line in the results commits' form: {msg[:150]}…")
    ok(not re.search(r"claude|anthropic|co-authored-by", msg, re.I), "(ii) no word the commit-msg hook refuses")
    ok("Mac Studio (M4 Max) (Mac16,9), litert-lm: v0.0.1, mlx-swift: abc1234: 2/2 configurations of "
       "`matrices/dashboard-text-v1.cells` in one dashboard-job run 02:00–03:19" in msg
       and "(anchor admitted: anchor nominal, first session on this device; thermal nominal)" in msg
       and "text check 0/0 (no run carries one); text screen: none; cpu-capped counted 0/13, past the limit of 0; "
           "FAILURES: none" in msg
       and msg.endswith("results/summary rebuilt from the git index (1 -> 4 lines)"),
       "(ii) device, arms and stamps, cells, times, admission, text check, caps, failures, summary lines")
    summary = sh(bench, "git", "show", "HEAD:results/summary/device-runs.csv")
    ok(all(d in summary for d in s1) and "other-lane" not in summary,
       "(iii) the committed summary holds the sitting's records and none of the other lane's (staged or untracked)")
    ok(open(os.path.join(bench, "results/summary/device-runs.csv")).read().strip() == summary,
       "(iii) the checkout's results/summary is the committed one")
    page_head = sh(page, "git", "log", "-1", "--format=%s")
    page_cells = sh(page, "git", "show", "HEAD:dist/cells.csv")
    ok(page_head.startswith(f"dist: the page from the bench at {head()[:8]} — the 2026-10-01 Mac Studio (M4 Max)")
       and page_head.endswith("checks: check_against_bench_dashboard, check_regression, check_aa, render_check PASS"),
       f"(iii) the page repo's commit names the bench commit: {page_head[:110]}…")
    ok(page_cells.strip() == summary and sh(page, "git", "status", "--porcelain") == "",
       "(iii) the page was built from the commit's tree (its cells = that summary); the page repo is clean")
    ok(remote_main(bench_remote) == bench0 and remote_main(page_remote) == page0 and not os.path.exists(marker),
       "(iv) switch off: neither remote moved, nothing published")
    row = ledger()[-1]
    idx = hashlib.sha256(open(os.path.join(page, "dist", "index.html"), "rb").read()).hexdigest()
    ok(row["push_bench"].startswith(f"would push bench {bench0[:8]}..{head()[:8]} (1 commit)")
       and row["push_page"].startswith("would push page ") and row["publish"] == f"would publish dist/index.html sha256 {idx}",
       f"(iv) the ledger says what would have been pushed and published: {row['push_bench']} | {row['push_page']} | {row['publish'][:40]}…")
    ok(row["bench_commit"] == head() and row["summary_lines"] == "1 -> 4" and row["page_commit"] == sh(page, "git", "rev-parse", "HEAD")
       and "=PASS" in row["check"] and all(row[k] for k in ("started", "ended", "dirs", "page")),
       "the ledger line: dirs, verdicts, bench commit, summary lines, page build + checks, page commit")
    rec_after = json.load(open(rec_path))
    ok(rec_after["metrics"] == rec_before["metrics"] and rec_after["id"] == rec_before["id"]
       and rec_after["provenance"]["command"] == "/Users/USER/code/edge-llm-bench/.build/yardstick run"
       and rec_after["provenance"]["trace"] == "/private/var/tmp/_bazel_USER/x",
       "(viii) the JSON record: every number as it was, the paths read USER")
    text = open(console).read()
    ok(all(form in text for form in ("/Users/USER/code", "-Users-USER-code", "USER  staff"))
       and f"/Users/{USER}/" not in text and f"-Users-{USER}-" not in text
       and not re.search(r"(?<![A-Za-z0-9])" + re.escape(USER) + r"\s+staff", text),
       "(viii) the text file: the path, the scratchpad form and the ls owner column read USER")
    ok(open(dat_path, "rb").read() == dat_before, "(viii) the binary file left byte for byte")

    print("--- (v) one switch on: only that push or publish")
    s2 = sitting(raw, 2, reference=os.path.basename(s1[0]))
    rc, out = post(s2, "bench")
    ok(rc == 0 and remote_main(bench_remote) == head() and remote_main(page_remote) == page0 and not os.path.exists(marker),
       f"push_bench on: the bench remote is at HEAD (both post commits), the page remote and publish untouched (exit {rc})")
    msg = sh(bench, "git", "log", "-1", "--format=%B").strip()
    ok(f"anchor admitted at ratio 0.980 to reference {os.path.basename(s1[0])}, thermal nominal; the payload's own anchor rows at 0.980" in msg,
       "the admission ratio and its reference campaign in the message")
    import dashboard_post as dp
    ok(not dp.STANDING_WORDS.search(msg) and re.search(r"message guard: no '%' and no standing word .*: OK", out),

       "no percentage and no standing word in the message, and the guard's OK line in the output")
    ok(not dp.STANDING_WORDS.search("anchor admitted at ratio 0.925 to reference example-anchor-android")
       and dp.STANDING_WORDS.search("LiteRT-LM vs llama.cpp") and dp.STANDING_WORDS.search("12 % faster"),
       "the standings guard ignores a word inside a hyphenated name (a campaign name with -vs-) and refuses it as prose")
    write(os.path.join(bench, "other-lane-commit.txt"), "x\n")
    sh(bench, "git", "add", "--", "other-lane-commit.txt")
    sh(bench, "git", "commit", "-q", "-m", "another lane's local commit", "--", "other-lane-commit.txt")
    s3 = sitting(raw, 3)
    pushed = remote_main(bench_remote)
    rc, out = post(s3, "bench")
    row = ledger()[-1]
    ok(rc == 1 and remote_main(bench_remote) == pushed and row["push_bench"].startswith("push refused")
       and "not made by this step" in row["push_bench"],
       f"push_bench on with another lane's local commit in between: refused, the remote unchanged ({row['push_bench'][:90]})")
    s3b = sitting(raw, 40)
    page_remote_now = remote_main(page_remote)
    fixed = {"FAKE_PAGE_SUMMARY": "the same page\n"}
    rc, out = post(s3b, "all", env=fixed)
    row = ledger()[-1]
    ok(rc == 1 and remote_main(bench_remote) == pushed and remote_main(page_remote) == page_remote_now
       and row["page_commit"] and row["push_page"].startswith("page push held") and not os.path.exists(marker),
       f"all on, the bench push refused: the page stays committed locally, not pushed, not published ({row['push_page']})")
    # the same build again once the bench push can go through (the other lane's commit pushed by
    # its lane): the held page commit goes out with it
    sh(bench, "git", "push", "-q", "origin", "HEAD:refs/heads/main")
    held_page = sh(page, "git", "rev-parse", "HEAD")
    rc, out = post(sitting(raw, 41), "all", env=fixed)
    row = ledger()[-1]
    ok(remote_main(page_remote) == held_page and os.path.exists(marker),
       f"the bench pushed later: the held page commit pushed and published ({row['push_page']}; {row['publish']})")
    os.remove(marker) if os.path.exists(marker) else None
    page_out_now = remote_main(page_remote)
    rc, out = post(sitting(raw, 42), "all", env=fixed)
    row = ledger()[-1]
    ok(rc == 0 and remote_main(page_remote) == page_out_now and not os.path.exists(marker)
       and row["push_page"] == "no page commit to push",
       f"the same page again, already on its remote: no page push, no publish, exit {rc} ({row['push_page']})")
    write(os.path.join(page, "NOTES.txt"), "a person's commit\n")
    commit_paths(page, "a person's note", "NOTES.txt")
    rc, out = post(sitting(raw, 43), "all", env=fixed)
    row = ledger()[-1]
    ok(rc == 0 and remote_main(page_remote) == sh(page, "git", "rev-parse", "HEAD") and not os.path.exists(marker)
       and row["push_page"] == "no page commit to push",
       f"the same page under a person's page commit: not pushed by the post, exit {rc} ({row['push_page']})")
    pushed = remote_main(bench_remote)
    s4 = sitting(raw, 4)
    rc, out = post(s4, "page")
    row = ledger()[-1]
    ok(rc == 1 and remote_main(page_remote) != sh(page, "git", "rev-parse", "HEAD")
       and remote_main(bench_remote) == pushed and "not on origin/main" in row["push_page"]
       and not os.path.exists(marker), "push_page on, push_bench off: an unpushed bench SHA holds the page push")
    s5 = sitting(raw, 5)
    page_remote_now = remote_main(page_remote)
    rc, out = post(s5, "publish")
    row = ledger()[-1]
    ok(rc == 1 and not os.path.exists(marker) and "not on origin/main" in row["publish"]
       and remote_main(page_remote) == page_remote_now and remote_main(bench_remote) == pushed,
       "publish on, push_bench off: an unpushed bench SHA holds publication")
    # Push these bench commits by hand, then publish a checked page with a reachable SHA.
    sh(bench, "git", "push", "-q", "origin", "main")
    rc, out = post(sitting(raw, 44), "all")
    idx = hashlib.sha256(open(os.path.join(page, "dist", "index.html"), "rb").read()).hexdigest()
    ok(rc == 0 and os.path.exists(marker) and open(marker).read().split() == [idx],
       "a page naming a reachable bench commit is published once")

    print("--- (vi) a HOLD sitting: nothing committed")
    h = head()
    h1 = sitting(raw, 6, failures=True)
    retakes = os.path.join(bench, "logs", "dashboard-job", "retakes.json")
    kept = open(retakes).read() if os.path.exists(retakes) else None
    write(retakes, json.dumps({"retakes": [{"id": "r1", "status": "done", "retake_campaign": h1[1], "ended": "2026-09-16 10:00:00", "attempts": [{"exit": 0, "reason": "ok"}]}]}))
    rc, out = post(h1, "off")
    row = ledger()[-1]
    entry = json.load(open(retakes))["retakes"][0]
    ok(entry["status"] == "pending" and "failures" in entry["attempts"][0]["reason"] and "; retake r1: its sitting is held (" in row["note"]
       and "measured again in the device's next session" in row["note"], f"a retake of that sitting is pending again, and the ledger line says so ({entry['status']}; {row['note'][-260:]})")
    write(retakes, kept) if kept is not None else os.remove(retakes)
    reviews = [os.path.join(bench, d, "REVIEW.md") for d in h1]
    ok(rc == 1 and head() == h and not row["bench_commit"] and "=HOLD" in row["check"] and row["note"].startswith("held:"),
       f"exit {rc}, HEAD unchanged, the ledger line says held ({row['check']})")
    ok(all(os.path.exists(p) for p in reviews) and "`failures`" in open(reviews[1]).read()
       and "read FAILURES.txt" in open(reviews[1]).read() and "HOLD" in open(reviews[0]).read(),
       "REVIEW.md in each dir: the rule id, its detail, what a person does")
    others_intact("(vi)")

    print("--- (vii) a merge in progress: nothing committed, then posted once it is gone")
    m1 = sitting(raw, 7)
    merge_head = sh(bench, "git", "rev-parse", "--git-path", "MERGE_HEAD")
    merge_head = merge_head if os.path.isabs(merge_head) else os.path.join(bench, merge_head)
    write(merge_head, head() + "\n")
    rc, out = post(m1, "off")
    row = ledger()[-1]
    ok(rc == 1 and head() == h and "MERGE_HEAD" in row["note"] and os.path.exists(os.path.join(bench, m1[0], "REVIEW.md")),
       f"MERGE_HEAD present: exit {rc}, no commit, the ledger names it, REVIEW.md written")
    os.remove(merge_head)
    rc, out = post(m1, "off")
    ok(rc == 0 and sh(bench, "git", "rev-parse", "HEAD~1") == h
       and not any(os.path.exists(os.path.join(bench, d, "REVIEW.md")) for d in m1)
       and not any(f.endswith("REVIEW.md") for f in committed_files()),
       "posted again without it: committed, the REVIEW.md it had written gone and not in the commit")

    print("--- the message guard: a percentage or a standing word in the generated message is never committed")
    g1 = sitting(raw, 13)
    anchor_session = os.path.join(bench, g1[0], "SESSION.json")
    s = json.load(open(anchor_session))
    s["reason"] = "anchor nominal, 3% faster than the newest session"
    write(anchor_session, json.dumps(s, indent=1))
    h = head()
    rc, out = post(g1, "off")
    row = ledger()[-1]
    ok(rc == 1 and head() == h and not row["bench_commit"] and "=PASS" in row["check"]
       and "a percentage or a standing word (%, faster, than)" in row["note"]
       and not any(os.path.exists(os.path.join(bench, d, "REVIEW.md")) for d in g1),
       f"every dir PASS, the message carries the anchor's reason with '%', 'faster' and 'than': exit {rc}, "
       f"HEAD unchanged, the ledger line says why, no REVIEW.md ({row['note'][:120]})")
    rc, out = post(g1, "off", "--dry-run")
    ok(rc == 1 and head() == h and "held: the generated message carries a percentage" in out,
       f"--dry-run: the same hold (exit {rc})")

    print("--- the text screen: a sitting's off-task cell is committed with its text_screen.json, named in the message")
    t1 = sitting(raw, 14, off_task=True)
    h = head()
    phrase = "text screen: 1 configuration text-fail (litert-lm litert-community/Qwen3-1.7B short-chat 4/4 runs)"
    rc, out = post(t1, "off", "--dry-run")
    ok(rc == 0 and head() == h and not any(os.path.exists(os.path.join(bench, d, "text_screen.json")) for d in t1)
       and phrase in out and "would write text_screen.json (2 cells, 1 text-fail" in out,
       f"--dry-run: PASS, no file written, the message and the checker's line say what it would carry (exit {rc})")
    rc, out = post(t1, "off")
    msg = sh(bench, "git", "log", "-1", "--format=%B").strip()
    files = committed_files()
    screen = json.loads(sh(bench, "git", "show", f"HEAD:{t1[1]}/text_screen.json"))
    ok(rc == 0 and sh(bench, "git", "rev-parse", "HEAD~1") == h and {f"{d}/text_screen.json" for d in t1} <= files
       and screen["cells"]["litert-lm litert-community/Qwen3-1.7B short-chat (v0.0.1)"]["verdict"] == "FAIL",
       f"committed: both dirs' text_screen.json in the commit, the cell FAIL in it (exit {rc})")
    ok(f"text check 0/0 (no run carries one); {phrase}; cpu-capped counted" in msg and MSG_RE.match(msg) is not None
       and not dp.STANDING_WORDS.search(msg) and re.search(r"message guard: no '%' and no standing word .*: OK", out),
       f"the message names the cell, its runs off and no percentage or standing word: {msg[:60]}…")

    print("--- no launch of a phone named its CPU part: the ledger note says so, once for both dirs")
    m2 = sitting(raw, 36)
    for path in (p for d in m2 for p in glob.glob(os.path.join(bench, d, "**", "*.json*"), recursive=True)):
        write(path, open(path).read().replace('"Mac16,9"', '"Phone 9x"'))      # the sitting is the phone's
    for i, d in enumerate(m2):
        silent = mac_record("llama.cpp", "unsloth/Qwen3-1.7B-GGUF", "b1", 0, timestamp=at(d, 40 + i),
                            conditions={"engineParts": [], "elapsedSeconds": 5.0, "protocolFlags": ["engine-part-not-said"]})
        silent.update(device={"modelIdentifier": "Phone 9x", "systemName": "Android"}, provenance={"rawLog": "silent.log", "modelShaSource": "device"})
        write(os.path.join(bench, d, "app-path-mac", "silent.json"), json.dumps(silent))
        write(os.path.join(bench, d, "app-path-mac", "silent.log"), "===ENGINE_OUTPUT===\n")
    rc, out = post(m2, "off")
    note = ledger()[-1]["note"]
    ok(rc == 0 and note.count("no llama.cpp launch on Phone 9x named its CPU part: ") == 1 and "WARN no llama.cpp launch on" in out,
       f"committed, and the note has the sentence once (exit {rc}): {note[:300]}")

    print("--- a run flag no reader knows: the sitting is committed, the ledger note names the flag and the record")
    m1 = sitting(raw, 28)
    melted = mac_record("litert-lm", "litert-community/Qwen3-1.7B", "v0.0.1", 9, timestamp=at(m1[1], 29),
                        conditions={"protocolFlags": ["engine-melted"]})
    write(os.path.join(bench, m1[1], "app-path-mac", "melted.json"), json.dumps(melted))
    h = head()
    rc, out = post(m1, "off")
    note = ledger()[-1]["note"]
    ok(rc == 0 and sh(bench, "git", "rev-parse", "HEAD~1") == h
       and f"{m1[1]}/app-path-mac/melted.json" in committed_files()
       and "run flag 'engine-melted' is not in TABLE of scripts/run_flags.py" in note
       and f"({os.path.basename(m1[1])}/app-path-mac/melted.json)" in note and "WARN run flag 'engine-melted'" in out,
       f"committed, and the note names it (exit {rc}): {note[:200]}")

    print("--- a cell without a first pass: the sitting is committed, the ledger note carries the mark in the words that the morning sheet reads")
    m3 = sitting(raw, 12)
    for path in glob.glob(os.path.join(bench, m3[1], "**", "litert-lm*.jsonl"), recursive=True):
        text = open(path).read()
        write(path, text.replace('"coldRun": true', '"coldRun": false'))
    h = head()
    rc, out = post(m3, "off")
    note = ledger()[-1]["note"]
    import night_report
    marks = night_report.MARKED.findall(note)
    ok(rc == 0 and sh(bench, "git", "rev-parse", "HEAD~1") == h and len(marks) == 1
       and marks[0].startswith(f"{os.path.basename(m3[1])}: no-first-pass: litert-lm litert-community/Qwen3-1.7B short-chat"),
       f"committed, and the note has the mark (exit {rc}): {marks or note[:200]}")

    print("--- the same flag on every run of a row that has a number: held, the ledger line says what posts it")
    import build_summary
    csv_rel = "results/summary/device-runs.csv"
    plain = open(os.path.join(bench, csv_rel)).read()
    shown = [build_summary.device_row(os.path.join(raw, "2026-09-30-dashboard-v1-x-mac", "a.jsonl"),
                                      mac_record("litert-lm", "litert-community/Qwen3-1.7B", "v0.0.1", i,
                                                 timestamp=f"2026-09-30T17:0{i}:00Z"), {},
                                      campaign="results/raw/2026-09-30-dashboard-v1-x-mac") for i in range(4)]
    with open(os.path.join(bench, csv_rel), "w", newline="") as fh:
        table = csv.DictWriter(fh, list(shown[0]))
        table.writeheader()
        table.writerows(shown)
    sh(bench, "git", "commit", "-qm", "a summary with a number", "--", csv_rel)
    m2 = sitting(raw, 29)
    cell_file(os.path.join(bench, m2[1]), "litert-lm", "litert-community/Qwen3-1.7B", "v0.0.1",
              conditions={"protocolFlags": ["engine-melted"]})
    h = head()
    rc, out = post(m2, "off")
    note = ledger()[-1]["note"]
    ok(rc == 1 and head() == h and "(rules: unknown-flag)" in note and "\n" not in note
       and note.endswith("; this sitting waits for a person: add engine-melted to TABLE in scripts/run_flags.py (TELLS = harmless, "
                         "the run counts; ENDS = bad, it does not), commit that line, then run: "
                         "python3 scripts/dashboard_post.py " + " ".join(m2)),
       f"held (exit {rc}), the note ends: …{note[-330:]}")
    write(os.path.join(bench, csv_rel), plain)
    sh(bench, "git", "commit", "-qm", "the summary as it was", "--", csv_rel)

    print("--- a page check FAIL: the bench commit stands, the page repo is left as it was")
    f1 = sitting(raw, 8)
    page_before = sh(page, "git", "rev-parse", "HEAD")
    h = head()
    rc, out = post(f1, "off", env={"FAKE_PAGE_FAIL": "check_aa"})
    row = ledger()[-1]
    ok(rc == 1 and sh(bench, "git", "rev-parse", "HEAD~1") == h and sh(page, "git", "rev-parse", "HEAD") == page_before
       and "FAIL check_aa" in row["page"] and not row["page_commit"] and sh(page, "git", "status", "--porcelain") == "",
       f"exit {rc}: bench committed, page not, the ledger says FAIL check_aa ({row['page'][:80]})")
    h = head()
    rc, out = post(f1, "off")
    ok(rc == 0 and head() == h and sh(page, "git", "rev-parse", "HEAD") == page_before,
       f"the same dirs again: nothing to commit, the page still not built (exit {rc})")
    rc, out = post(f1, "off", "--page-again")
    row = ledger()[-1]
    ok(rc == 0 and head() == h and row["bench_commit"] == h and sh(page, "git", "rev-parse", "HEAD~1") == page_before
       and row["page_commit"] == sh(page, "git", "rev-parse", "HEAD") and "nothing written" not in row["note"]
       and "in its tree" in sh(page, "git", "show", "-s", "--format=%s", "HEAD"),
       f"--page-again: no bench commit, the page built from HEAD and committed (exit {rc})")
    write(os.path.join(bench, "hand.txt"), "a fix\n")
    sh(bench, "git", "add", "--", "hand.txt")
    sh(bench, "git", "commit", "-q", "-m", "a fix by hand, not pushed", "--", "hand.txt")
    h, page_now = head(), sh(page, "git", "rev-parse", "HEAD")
    rc, out = post(f1, "off", "--page-again")
    row = ledger()[-1]
    ok(rc == 1 and head() == h and not row["bench_commit"] and sh(page, "git", "rev-parse", "HEAD") == page_now
       and "is neither" in row["note"],
       f"--page-again on a hand commit that is not on origin/main: held, no page (exit {rc})")
    sh(bench, "git", "update-ref", "refs/heads/main", "HEAD~1", h)
    sh(bench, "git", "rm", "-q", "--cached", "hand.txt")
    os.remove(os.path.join(bench, "hand.txt"))

    print("--- --allow-subset: a sitting's dirs left out are named; a payload without its anchor still holds")
    a1 = sitting(raw, 9, payloads=("x", "y"), reference={"y": "2026-10-09-dashboard-v1-m4max-x-mac"})
    anchor, x, y = a1
    h = head()
    rc, out = post([x], "off", "--allow-subset")
    ok(rc == 1 and head() == h, "a payload alone (its anchor phase neither committed nor given): held")
    rc, out = post([anchor, y], "off")
    ok(rc == 1 and head() == h, "anchor + one payload without --allow-subset: held (pair-incomplete, reference-uncommitted)")
    rc, out = post([anchor, y], "off", "--allow-subset")
    msg = sh(bench, "git", "log", "-1", "--format=%B").strip()
    files = committed_files()
    ok(rc == 0 and any(f.startswith(anchor + "/") for f in files) and any(f.startswith(y + "/") for f in files)
       and not any(f.startswith(x + "/") for f in files),
       f"with --allow-subset: the anchor and that payload committed, the other payload not (exit {rc})")
    ok("not in this commit (--allow-subset): 2026-10-09-dashboard-v1-m4max-x-mac (a payload of the same anchor "
       "phase, and the admission reference of 2026-10-09-dashboard-v1-m4max-y-mac); results/summary" in msg
       and MSG_RE.match(msg) is not None, "the message names the left-out dir and what it is to the committed ones")

    print("--- the lock: one post at a time")
    s6 = sitting(raw, 10)
    lock = open(os.path.join(bench, "logs", "dashboard-job", ".post.lock"), "a+")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    lock.seek(0); lock.truncate(); lock.write("4242"); lock.flush()
    h = head()
    rc, out = post(s6, "off", "--lock-timeout", "1")
    row = ledger()[-1]
    ok(rc == 1 and head() == h and "busy" in row["note"] and "4242" in row["note"], f"lock held: exit {rc}, {row['note']}")
    fcntl.flock(lock, fcntl.LOCK_UN); lock.close()

    print("--- dirs already committed: nothing to commit, exit 0")
    rc, out = post(s1, "off")
    ok(rc == 0 and head() == h and "nothing to commit" in ledger()[-1]["note"], f"exit {rc}: {ledger()[-1]['note']}")

    print("--- the red segment: the commit's own scripts/regression_watch.py, after the page build")
    r1 = sitting(raw, 11)
    rc, out = post(r1, "off", "--dry-run")
    ok(rc == 0 and "red: stub red over " + " ".join(os.path.basename(d) for d in r1) + " with --dry-run into logs" in out,
       "--dry-run: the red segment runs over the sitting's dirs with --dry-run, the state dir is the checkout's logs/")
    sh(bench, "git", "push", "-q", "origin", "main")
    sh(page, "git", "push", "-q", "origin", "main")
    page_before = remote_main(page_remote)
    published_before = open(marker).read()
    state = os.path.join(bench, "logs", "dashboard-job", "retakes.json")
    retakes = []
    for day, case, reason in (
        (11, "mismatch", "red: bench 1, page 0;"),
        (12, "older", "page uses the older regression rule"),
        (15, "bad-meta", "unreadable (meta must be an object)"),
        (16, "list", "unreadable (document must be an object)"),
        (17, "missing", "page regression.json unreadable"),
        (18, "no-result", "regression comparison did not establish a match"),
    ):
        dirs = r1 if day == 11 else sitting(raw, day)
        bench_before = head()
        rc, out = post(dirs, "all", env={"FAKE_RED": case})
        row = ledger()[-1]
        ok(rc == 0 and row["bench_commit"] == head() != bench_before and remote_main(bench_remote) == head()
           and row["push_bench"].startswith("pushed bench"),
           f"{case}: the bench commit and push succeed (exit {rc})")
        retakes.append({"campaign": os.path.basename(dirs[-1]), "status": "pending"})
        ok(os.path.isfile(state) and json.load(open(state))["retakes"] == retakes,
           f"{case}: the response writes a pending retake and preserves the existing ones")
        hold = "page: not published (regression comparison did not establish a match)"
        ok(not row["page_commit"] and sh(page, "git", "rev-parse", "HEAD") == remote_main(page_remote) == page_before
           and open(marker).read() == published_before and reason in row["note"]
           and row["note"].count(hold) == 1 and "and --compare into logs" in row["note"],
           f"{case}: one page hold in the ledger, no page commit, push or publish")
    rc, out = post(sitting(raw, 19), "all", env={"FAKE_RED": "other-file"})
    row = ledger()[-1]
    ok(rc == 0 and remote_main(bench_remote) == head() and row["page_commit"] == remote_main(page_remote) != page_before
       and open(marker).read().startswith(published_before)
       and len(open(marker).read().splitlines()) == len(published_before.splitlines()) + 1
       and "page and bench agree (0 red points, 0 of them worse by ./bench digest, 1 more with another model file, not called red)" in row["note"],
       "a matching rule lets the next page commit, push and publish")
    import dashboard_post as dp
    cols = "device,arm,model_id,task,context_tokens,artifact_file,decode_tps,status\n"
    before = cols + "S,a,m1,t,,f,1,measured\nS,a,m2,t,,f,1,measured\nS,a,m3,t,,f,,excluded:x\nS,a,m4,t,,f,,cpu-capped:y\n"
    after = cols + "S,a,m1,t,,f,,cpu-capped:z\nS,a,m2,t,,f,1,measured\nS,a,m3,t,,f,1,measured\nS,a,m4,t,,f,,cpu-capped:y\n"
    ok(dp.number_changes(before, after) == "rows with a number before and none now: 1 (cpu-capped 1), the reverse: 1"
       and dp.number_changes("campaign,file\nx,y\n", after) is None,
       "the page's number changes: a cell that lost its number by its new status, one that gained it; none without a status column")
    ladder = cols + "S,a,m5,t,2048,f,1,measured\nS,a,m5,t,4096,f,1,measured\nS,a,m6,t,4096,f,1,measured\n"
    later = cols + "S,a,m5,t,2048,f,1,measured\nS,a,m5,t,4096,f,,cpu-capped:y\nS,a,m6,t,,f,,text-fail:z\n"
    ok(dp.number_changes(ladder, later) == "rows with a number before and none now: 2 (cpu-capped 1, text-fail 1), the reverse: 0",
       "a cell is its context only on a ladder: a recorded context that moved (4096 -> none) is still the same cell")
    ok("rows with a number before and none now: 1 (cpu-capped 1)" in dp.page_message(
        "0" * 40, {"start": None, "display": "D", "ident": "I", "end": None}, set(), {"r"}, [],
        dp.number_changes(before, after)), "the phrase in the page commit's message")

    print("--- a DDP lab unit's sitting: the message names the platform, the pool, the units, the sessions and the caps")
    import collections as _c
    import datetime
    facts = {"display": "Galaxy S26 (DDP m1q-36)", "ident": "SM-S942U1 (DDP m1q-36)",
             "start": datetime.datetime(2026, 10, 18, 22, 30).astimezone(),
             "end": datetime.datetime(2026, 10, 18, 23, 50).astimezone(),
             "stamps": {"litert-lm-cpu": _c.Counter({"v0.18.0": 3}), "litert-lm-gpu": _c.Counter({"v0.18.0": 3})},
             "runs": 6, "text_n": 2, "text_pass": 2, "capped_in": 3, "capped_past": 3,
             "arms_in": _c.Counter({"litert-lm-gpu": 3}), "arms_past": _c.Counter({"litert-lm-cpu": 3}),
             "cells": [("matrices/dashboard-ddp-v1-android-s26.cells", 2, 2)], "anchor": None, "anchor_phase": "",
             "payload_ratios": [], "failures": [], "flagged": [], "skipped": ["CELL_SKIP x reason=y"],
             "ddp": {"id": "m1q-36", "sessions": ["session-aaaa0001", "session-bbbb0002"], "jobs": 2,
                     "device_minutes": 21.4}, "units": 2}
    msg = dp.commit_message(facts, 4537, 4591, [])
    ok(msg.startswith("results 2026-10-18 Galaxy S26 lab units on the Developer Device Platform (DDP m1q-36, "
                      "SM-S942U1, 2 units), litert-lm-cpu: v0.18.0, litert-lm-gpu: v0.18.0: 2/2 configurations of "
                      "`matrices/dashboard-ddp-v1-android-s26.cells` in one dashboard-job run ")
       and "(2 Device Run sessions session-aaaa0001, session-bbbb0002, 2 jobs, 21.4 device-min; no session anchor: "
           "a lab unit's runs carry their own cap marks and text check)" in msg
       and "cpu-capped counted 3/6 (litert-lm-gpu 3), past the limit of 3 (litert-lm-cpu 3; a lab unit starts capped: "
           "no number)" in msg and "SKIPPED: 1 lines" in msg and not dp.REFUSED_WORDS.search(msg)
       and not dp.STANDING_WORDS.search(msg), msg)
    ok("the 2026-10-18 Galaxy S26 lab units on the Developer Device Platform (DDP m1q-36, SM-S942U1, 2 units) "
       "dashboard-job run" in dp.page_message("0" * 40, facts, set(), {"r"}, []),
       "the page commit's message names the lab units the same way")

    print("--- a machine of its own: the message says what was made again and what was left out, and no phone's cap")
    pc = dict(facts, display="Windows laptop", ident="Test laptop", ddp=None, units=0, host=True, repeated=3, left_out=2,
              stamps={"litert-lm-npu": _c.Counter({"v0.21.0": 3})}, skipped=[], cells=[("matrices/w.cells", 1, 3)])
    msg = dp.commit_message(pc, 4537, 4591, [])
    ok("no session anchor: a run something else disturbed is made again, 3 here" in msg and "cpu-cap" not in msg
       and "; rows left out for a later run this week: 2 (`SESSION.json` gate_deferred)" in msg
       and not dp.REFUSED_WORDS.search(msg) and not dp.STANDING_WORDS.search(msg), msg)
    waits = os.path.join(tmp, "a-computers-commit")
    new_repo(waits, waits + ".git")
    known = []
    for name, said in (("README.md", "first"), ("results/raw/2026-10-12-dashboard-v1-laptop-windows/rec.jsonl", msg), ("scripts/x.py", msg)):
        write(os.path.join(waits, name), "{}\n")
        commit_paths(waits, said, name)
        known.append(bool(dp.results_commit(waits, "HEAD")))
    ok(known == [False, True, False], f"its commit is known as a post's own, so that one that waits here goes out with the next post ({known})")

    print("--- a DDP lab unit's job sitting: its executions' own logcat.txt stays on disk and out of the commit "
          "(the repo's .gitignore line), its runs' logcats go in")
    unit = "2026-10-12-dashboard-v1-s26-ddp-m1q-36-android"
    ud = os.path.join(raw, unit)
    exe = os.path.join(ud, "ddp", "session-fake0001", "j01-gpu-x-short-chat", "execution-fake")
    run_logcat = os.path.join(exe, "artifacts", "data", "local", "tmp", "llmbench", "ddp-out", "run1_logcat.txt")
    write(run_logcat, "10-12 13:47:01.000  1000  1100 I litert: engine loaded\n")
    write(os.path.join(exe, "logcat.txt"), "10-12 13:47:00.000  1000  1100 I ActivityManager: unit log\n")
    log_name = "litert-lm-gpu_litert-community_Qwen3-1.7B_short-chat_2026-10-12T13-47-00_run1.log"
    # a lab unit's GPU log names Google's prebuilt accelerator (session_check gpu-accelerator-static)
    write(os.path.join(ud, "app-path-android", log_name),
          "===ENGINE_OUTPUT===\nINFO: [gpu_registry.cc:138] Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) "
          "registered.\ninput_prompt: What does on-device AI mean?\n" + ON_TASK + "\nBenchmarkInfo:\n")
    for i in range(3):
        write(os.path.join(ud, "app-path-android", f"run{i + 1}.json"), json.dumps({
            "schemaVersion": 1, "id": str(uuid.uuid4()), "runtime": "litert-lm-gpu", "engineVersion": "v0.0.1",
            "model": {"id": "litert-community/Qwen3-1.7B"}, "task": "short-chat",
            "timestamp": f"2026-10-12T13:4{i}:00Z",
            "device": {"modelIdentifier": "SM-S942U1", "systemName": "Android",
                       "ddp": {"deviceId": "m1q-36", "serialSha256": hashlib.sha256(b"FAKEUNIT1").hexdigest()}},
            "metrics": {"decodeTokensPerSecond": 20.0 + i, "promptTokenCount": 19, "generatedTokenCount": 120,
                        "coldRun": True, "firstEver": i == 0},
            "conditions": {"protocolFlags": ["cpu-capped", "cpu-capped-at-start"]},
            "provenance": {"rawLog": log_name, "modelShaSource": "device"}}))
    write(os.path.join(ud, "SESSION.json"), json.dumps({
        "schema": "dashboard-job-session.v1", "job": "dashboard-v1", "phase": "payload",
        "campaign": f"results/raw/{unit}", "device_key": "s26-ddp", "device_display": "Galaxy S26 (DDP m1q-36)",
        "device_identifier": "SM-S942U1 (DDP m1q-36)", "platform": "ddp", "attempt": 1,
        "started": "2026-10-12 22:46:21", "ended": "2026-10-12 23:29:13", "admitted": True, "verdict": "COMPLETED",
        "reason": "ddp lab unit: no session anchor; each run carries its cap marks and the text check",
        "anchor": None, "runner_exit": 0, "cells": "matrices/dashboard-ddp-v1-android-s26.cells",
        "cells_expected": 1, "cells_with_records": 1,
        "ddp": {"id": "m1q-36", "sessions": ["session-fake0001"], "jobs": 1, "device_minutes": 5.8}}, indent=1))
    before = head()
    rc, out = post(["results/raw/" + unit])
    held = ledger()[-1]
    ok(rc == 1 and head() == before and held["check"] == f"{unit}=FAIL" and "logcat-unscrubbed" in held["note"],
       f"without the line: the execution's logcat.txt holds the sitting (FAIL logcat-unscrubbed), nothing committed (exit {rc})")
    rules = [ln for ln in open(os.path.join(ROOT, ".gitignore")).read().splitlines()
             if ln.startswith("results/raw/") and "/ddp/" in ln and ln.endswith("logcat.txt")]
    with open(os.path.join(bench, ".gitignore")) as fh:
        kept = fh.read()
    write(os.path.join(bench, ".gitignore"), kept + "".join(r + "\n" for r in rules))
    rc, out = post(["results/raw/" + unit])
    done = ledger()[-1]
    files = committed_files()
    rel = lambda p: os.path.relpath(p, bench)
    ok(len(rules) == 1 and rc == 0 and done["check"] == f"{unit}=PASS" and head() != before
       and rel(run_logcat) in files and rel(os.path.join(ud, "SESSION.json")) in files
       and rel(os.path.join(exe, "logcat.txt")) not in files and os.path.exists(os.path.join(exe, "logcat.txt"))
       and not os.path.exists(os.path.join(ud, "REVIEW.md")),
       f"with the repo's line ({rules}): PASS and committed; the run's logcat in the commit, the execution's "
       f"logcat.txt on disk only, the held post's REVIEW.md gone (exit {rc}, {done['check']})")
    msg = sh(bench, "git", "log", "-1", "--format=%s")
    ok(msg.startswith("results 2026-10-12 Galaxy S26 lab units on the Developer Device Platform (DDP m1q-36, SM-S942U1, "
                      "1 unit), litert-lm-gpu: v0.0.1: 1/1 configurations of `matrices/dashboard-ddp-v1-android-s26.cells`")
       and "1 Device Run session session-fake0001, 1 jobs, 5.8 device-min" in msg, msg[:160])
    write(os.path.join(bench, ".gitignore"), kept)

    print("--- usage")
    rc, out = post([os.path.join("results", "raw", "no-such-dir")], "off")
    ok(rc == 2, f"a path that is not a directory: exit 2 (got {rc})")
    others_intact("at the end")


# the order spreads the long ones over the parts that the workflow runs
POSTS = (earlier_cases, stopped_cases, waiting_cases, review_again_cases, ff_cases, moved_cases, brought_cases, page_lock_cases, no_ranking_cases, main)
MESSAGES = {job_message_case: "job-message", hand_message_case: "hand-message", capped_count_case: "capped-count"}
CASES = {case.__name__: case for case in (*POSTS, *MESSAGES, device_id_scrub_cases, untracked_page_file_case)}


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(CASES, run))
