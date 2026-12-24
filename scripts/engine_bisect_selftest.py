#!/usr/bin/env python3
"""scripts/engine_bisect.py end to end without a device, a build or a network.

  python3 scripts/engine_bisect_selftest.py      # exit 0 = every check passed

(a) the in-process git reader against git itself, on a temporary repo built here: packed objects
    with offset deltas, loose objects, a lightweight and an annotated tag, a merge on the first-parent
    line; (b) the procedure's step choice: the boundary for every position in ranges of 1-70 commits
    within ceil(log2(commits)) judged probes, and with skips within that plus one per skip;
(c) whole bisects over the temporary repo with a fake build (sha -> built / failed) and a fake route
    (sha -> the records and raw logs a DDP probe leaves: an answer, decode rates, the GPU lines):
    the text verdict for a fix and for a regression, a speed verdict sent on to the
    walk (engine_bisect_walk_selftest.py), build and run skips, an inconclusive
    boundary, the stops (an endpoint, three failed builds, the session cap, a route refusal, the adb
    route), a resume, the shape of bisect.json, BISECT.md and the two issue drafts (no forbidden
    word, no home path); (d) --dry-run with every subprocess and socket call made to fail; (e) what is
    paid: the real DDP route with a stand-in for run_ddp.py, the search killed while a session runs, a
    session over its limit, one the service ended. Temporary dirs only: nothing in the repo is written
    (BENCH_RAW_ROOT points at one).
"""
import argparse
import glob
import hashlib
import io
import json
import math
import os
import random
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import redirect_stdout
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine_bisect as eb  # noqa: E402

FAILED = []
PASSED = [0]


def check(name, cond, detail=""):
    if cond:
        PASSED[0] += 1
        print(f"PASS {name}")
    else:
        FAILED.append(name)
        print(f"FAIL {name}" + (f": {detail}" if detail else ""))


def git(repo, *argv, env=None):
    e = dict(os.environ, GIT_AUTHOR_NAME="Bisect Test", GIT_AUTHOR_EMAIL="t@example.com",
             GIT_COMMITTER_NAME="Bisect Test", GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_NOSYSTEM="1",
             HOME=repo, **(env or {}))
    return subprocess.run(["git", "-C", repo, *argv], check=True, capture_output=True, text=True, env=e).stdout.strip()


def pointer(oid, size):
    return f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {size}\n"


def make_repo(root, n=40, bumps=(0, 14, 29)):
    """A linear history of n+1 commits (0..n) on main, with WORKSPACE's LITERT_REF and the GPU
    accelerator's LFS pointer moving at the commits in bumps, a big file edited in every commit (so
    the repack writes deltas), a side-branch merge at commit 20 (first-parent line stays linear in
    numbering), tags v-old (lightweight, commit 0) and v-new (annotated, commit n). Commits after 34
    stay loose. -> (path, [sha of commit 0..n])."""
    repo = os.path.join(root, "clone")
    os.makedirs(repo)
    git(repo, "init", "-q", "-b", "main")
    big = [f"line {i} " + "x" * 60 for i in range(400)]
    shas = []
    ref = "0" * 40
    for i in range(n + 1):
        if i in bumps:
            ref = hashlib.sha1(f"litert{i}".encode()).hexdigest()
        oid = hashlib.sha256(f"gpu{ref}".encode()).hexdigest()
        os.makedirs(os.path.join(repo, "prebuilt", "android_arm64"), exist_ok=True)
        with open(os.path.join(repo, "WORKSPACE"), "w") as fh:
            fh.write(f'workspace(name = "t")\nLITERT_REF = "{ref}"\nTENSORFLOW_REF = "{"9" * 40}"\n')
        with open(os.path.join(repo, "prebuilt", "android_arm64", "libLiteRtGpuAccelerator.so"), "w") as fh:
            fh.write(pointer(oid, 3000000 + i))
        with open(os.path.join(repo, "prebuilt", "android_arm64", "libwebgpu_dawn.so"), "w") as fh:
            fh.write(pointer(hashlib.sha256(b"dawn").hexdigest(), 19000000))
        big[i % len(big)] = f"line {i} edited " + "y" * 50
        with open(os.path.join(repo, "big.txt"), "w") as fh:
            fh.write("\n".join(big) + "\n")
        if i == 20:
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", f"commit {i}: before the merge")
            git(repo, "checkout", "-q", "-b", "side", "HEAD~1")
            with open(os.path.join(repo, "side.txt"), "w") as fh:
                fh.write("side\n")
            git(repo, "add", "side.txt")
            git(repo, "commit", "-q", "-m", "side work")
            git(repo, "checkout", "-q", "main")
            git(repo, "merge", "-q", "--no-ff", "-m", f"commit {i}: merge side", "side")
        else:
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", f"commit {i}: change {i}",
                env={"GIT_AUTHOR_DATE": f"2026-08-{1 + i // 2:02d}T10:{i % 60:02d}:00-07:00"})
        shas.append(git(repo, "rev-parse", "HEAD"))
        if i == 34:
            git(repo, "repack", "-adq", "--depth=50", "--window=50")
    git(repo, "tag", "v-old", shas[0])
    git(repo, "tag", "-a", "-m", "new", "v-new", shas[n])
    return repo, shas


# ---------------------------------------------------------------- (a) the reader

def test_reader(repo, shas):
    r = eb.GitRepo(repo)
    check("reader: packs present", len(r.packs) >= 1)
    check("reader: loose objects present", any(os.path.isdir(os.path.join(repo, ".git", "objects", d))
                                               for d in os.listdir(os.path.join(repo, ".git", "objects"))
                                               if len(d) == 2))
    for ref in ("HEAD", "v-old", "v-new", "main", "side", shas[5][:7], shas[37][:10], shas[12]):
        want = git(repo, "rev-parse", ref + "^{commit}")
        check(f"reader: resolve {ref[:12]}", r.resolve(ref) == want, f"{r.resolve(ref)} != {want}")
    want = git(repo, "rev-list", "--reverse", "--first-parent", f"{shas[0]}..{shas[-1]}").split()
    got = r.first_parent_path(shas[0], shas[-1])
    check("reader: first-parent range = git rev-list --first-parent", got == want, f"{len(got or [])} vs {len(want)}")
    check("reader: no path backwards", r.first_parent_path(shas[-1], shas[0]) is None)
    for i in (0, 20, 33, 38):
        c = r.commit(shas[i])
        subj = git(repo, "log", "-1", "--format=%s", shas[i])
        date = git(repo, "log", "-1", "--format=%ad", "--date=short", shas[i])
        check(f"reader: commit {i} subject and date", (c["subject"], c["date"]) == (subj, date),
              f"{c['subject']!r} {c['date']} vs {subj!r} {date}")
        check(f"reader: commit {i} WORKSPACE blob", r.blob(shas[i], "WORKSPACE").decode() ==
              git(repo, "show", f"{shas[i]}:WORKSPACE") + "\n")
    check("reader: merge has two parents", len(r.commit(shas[20])["parents"]) == 2)
    diff = git(repo, "diff", "--name-only", shas[13], shas[14]).split()
    check("reader: changed paths = git diff --name-only", r.changed_paths(shas[13], shas[14]) == sorted(diff),
          f"{r.changed_paths(shas[13], shas[14])} vs {diff}")
    so = eb.so_set(r, shas[14])
    check("reader: LFS pointer oid", so[eb.GPU_SO][0] == hashlib.sha256(
        f"gpu{hashlib.sha1(b'litert14').hexdigest()}".encode()).hexdigest())
    try:
        r.resolve("ffffffff")
        check("reader: unknown sha refused", False)
    except eb.GitError:
        check("reader: unknown sha refused", True)
    # base 11 bytes, result 7: copy 5 bytes from offset 6 ("world"), insert "!!"
    check("reader: apply_delta copy + insert", eb.apply_delta(b"hello world", bytes([11, 7, 0x91, 6, 5, 2]) + b"!!") == b"world!!")


# ---------------------------------------------------------------- (b) the step choice

def run_steps(n, answer, skips=()):
    """Bisect positions 0..n for the boundary `answer` (first new-state index) with the skipped
    positions; -> (outcome, value, judged, skipped probes)."""
    states = {0: "old", n: "new"}
    judged = skipped = 0
    while True:
        step, value = eb.next_step(n, states)
        if step != "probe":
            return step, value, judged, skipped
        if value in skips:
            states[value] = "skip"
            skipped += 1
        else:
            states[value] = "new" if value >= answer else "old"
            judged += 1


def test_steps():
    worst = 0
    ok = True
    for n in range(1, 71):
        bound = math.ceil(math.log2(n)) if n > 1 else 0
        for answer in range(1, n + 1):
            step, value, judged, _ = run_steps(n, answer)
            worst = max(worst, judged - bound)
            ok = ok and step == "found" and value == answer and judged <= bound
    check("steps: every boundary of 1-70 commits found within ceil(log2 n) probes", ok and worst <= 0)
    rnd = random.Random(7)
    ok, inconclusive = True, 0
    for _ in range(3000):
        n = rnd.randint(2, 200)
        answer = rnd.randint(1, n)
        skips = set(rnd.sample(range(1, n), min(n - 1, rnd.randint(0, 6))))
        step, value, judged, skipped = run_steps(n, answer, skips)
        bound = math.ceil(math.log2(n))
        if step == "found":
            ok = ok and value == answer
        else:
            inconclusive += 1
            ok = ok and answer in value and all(i in skips or i == max(value) for i in value)
        ok = ok and judged <= bound and judged + skipped <= bound + len(skips)
    check(f"steps: 3000 random ranges with skips: right or inconclusive around skips ({inconclusive}), "
          "probes <= ceil(log2 n) + skips", ok)
    check("steps: first probe of 152 = commit 76 (git bisect's cd3ef227)", eb.next_step(152, {0: "old", 152: "new"}) == ("probe", 76))


# ---------------------------------------------------------------- fakes

GOOD_TEXT = "On-device AI means that the smart things you use, like your phone, use their own computer power."
BAD_TEXT = '</think>\n\nThe word "explain" means to provide a clear and logical description of something.'
GPU_OK = ("INFO: [gpu_registry.cc:127] Attempting to load GPU accelerator(libLiteRtGpuAccelerator.so).\n"
          "INFO: [accelerator_registry.cc:54] RegisterAccelerator: ptr=0xb400007, name=LiteRT GPU\n"
          "INFO: [gpu_registry.cc:135] Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered.\n"
          "VERBOSE: Replacing 994 out of 994 node(s) with delegate (LITERT_CL) node, yielding 1 partitions for subgraph 0 (prefill_128).\n"
          "VERBOSE: Replacing 936 out of 936 node(s) with delegate (LITERT_CL) node, yielding 1 partitions for subgraph 2 (decode).\n")
# the 2026-09-17 cd3ef227 probe's lines: the accelerator refused, engine creation failed
GPU_REFUSED = ("INFO: [gpu_registry.cc:101] Attempting to load GPU accelerator(libLiteRtGpuAccelerator.so).\n"
               "WARNING: [gpu_registry.cc:131] GPU accelerator could not be loaded and registered.\n"
               "INFO: [accelerator_registry.cc:54] RegisterAccelerator: ptr=0xb400007, name=CpuAccelerator\n")


MODEL_SHA = "2eeffef7" + "0" * 56


def tool_sha(sha):
    return hashlib.sha256(f"tool{sha}".encode()).hexdigest()


def fake_files(sha):
    """The SHA256SUMS of the fake build of a commit."""
    return {"litert_lm_main": tool_sha(sha), "litert_lm_advanced_main": tool_sha("adv" + sha),
            eb.GPU_SO: hashlib.sha256(sha.encode()).hexdigest()}


class FakeBuilder:
    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def command(self, sha):
        return {"LITERTLM_REF": sha}, ["bash", "fake-build"]

    def build(self, sha, label, log_path):
        self.calls.append(sha)
        with open(log_path, "w") as fh:
            fh.write(f"fake build of {sha}\n")
        if sha in self.fail:
            return {"result": "failed", "seconds": 1, "exit": 1, "tail": "fake failure"}
        return {"result": "built", "seconds": 2, "files": fake_files(sha)}


class FakeRoute:
    """behave(sha) -> {answer, decode: [run 1, run 2, ...], gpu: GPU_OK | GPU_REFUSED, exit, error, engine,
    artifact, unit: {file: sha256} -> a DDP provenance.txt with those on-unit hashes}."""

    def __init__(self, shas, behave, model_sha=None):
        self.by9 = {s[:9]: s for s in shas}
        self.behave, self.sessions, self.model_sha = behave, [], model_sha

    def check(self):
        pass

    def check_row(self, *args):
        # the real route's preflight returns the planned job; its model push is what every record must name
        return {"push": [{"kind": "model", "sha256": self.model_sha}]} if self.model_sha else None

    def command(self, cells, probe_name, label, probes_root, bin_dir, resume=None):
        return {}, ["fake-route", label]

    def run(self, cells, probe_dir, probe_name, label, bin_dir, log_path):
        sha = self.by9[label[len("main-"):]]
        b = self.behave(sha)
        with open(log_path, "w") as fh:
            fh.write(f"fake route {label}\n")
        if b.get("error"):
            return {"created": False, "error": "POST answered 403: PERMISSION_DENIED (fake)"}
        self.sessions.append(sha)
        out = os.path.join(probe_dir, "app-path-android")
        os.makedirs(out, exist_ok=True)
        exec_dir = f"ddp/session-fake{len(self.sessions):02d}/j01-gpu-Qwen3-1-7B-short-chat/execution-1"
        if b.get("unit") is not None:
            ddp_out = os.path.join(probe_dir, exec_dir, "artifacts", "data", "local", "tmp", "llmbench", "ddp-out")
            os.makedirs(ddp_out)
            with open(os.path.join(ddp_out, "provenance.txt"), "w") as fh:
                fh.write("ro.product.model: SM-S942U1\nsha256:\n" + "".join(
                    f"{v}  /data/local/tmp/llmbench/{k}\n" for k, v in b["unit"].items()))
        for i, decode in enumerate(b.get("decode") or [30.0], 1):
            stem = f"litert-lm-gpu_litert-community_Qwen3-1.7B_short-chat_2026-10-18T10-{len(self.sessions):02d}-0{i}_run{i}"
            console = (f"===ENGINE_OUTPUT===\n{b.get('gpu', GPU_OK)}input_prompt: Explain what on-device AI means in simple terms.\n"
                       f"INFO: Loaded OpenCL library with dlopen.\n\n\n{b.get('answer', GOOD_TEXT)}\n\nBenchmarkInfo:\n"
                       f"    Decode Speed: {decode} tokens/sec.\nEXIT_CODE={b.get('exit', 0)}\n")
            with open(os.path.join(out, stem + ".log"), "w") as fh:
                fh.write(console)
            rec = {"schemaVersion": 1, "id": hashlib.md5(f"{sha}{i}".encode()).hexdigest(), "runtime": "litert-lm-gpu",
                   "engineVersion": b.get("engine", label), "engineArtifact": b.get("artifact", tool_sha(sha)),
                   "model": {"id": "litert-community/Qwen3-1.7B", "quantization": "INT4 (dynamic, block-32 weights)",
                             "file": "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm", "sha256": b.get("model", MODEL_SHA)},
                   "task": "short-chat", "timestamp": f"2026-10-18T10:{len(self.sessions):02d}:0{i}Z",
                   "device": {"modelIdentifier": "SM-S942U1", "systemName": "Android", "systemVersion": "16",
                              "soc": "SM8850", "ddp": {"deviceId": "m1q-36", "serial": "FAKE0001",
                                                       "buildFingerprint": "samsung/m1quew/m1q:16/BP4A.251205.006/X:user/release-keys"}},
                   "conditions": {"exitCode": b.get("exit", 0), "engineCommand": "./litert_lm_main --backend=gpu --model_path=m"},
                   "metrics": {"decodeTokensPerSecond": decode, "promptTokensPerSecond": 80.0, "coldRun": True,
                               "harnessStamp": "fake", **({"firstEver": True} if i == 1 else {})},
                   "provenance": {"rawLog": stem + ".log", "harness": "fake",
                                  **({"ddpSessionDir": exec_dir} if b.get("unit") is not None else {})}}
            with open(os.path.join(out, stem + ".json"), "w") as fh:
                json.dump(rec, fh)
        return {"created": True, "session": f"session-fake{len(self.sessions):02d}", "operation": "op",
                "result": "PASSED", "seconds": 3, "finished": True}


def bisect(raw, repo, args, builder, route):
    """main() with BENCH_RAW_ROOT = raw, its stdout captured. -> (exit code, stdout)."""
    os.environ["BENCH_RAW_ROOT"] = raw
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = eb.main(["--src", repo] + args, builder=builder, route=route)
    return code, buf.getvalue()


def text_args(cells, good, bad, campaign, extra=()):
    return ["--good", good, "--bad", bad, "--cells", cells, "--row", "short-chat backend=gpu",
            "--verdict", "text:contains=on-device ai", "--route", "ddp:m1q-36", "--campaign", campaign, *extra]


# ---------------------------------------------------------------- (c) whole bisects

def test_bisects(root, repo, shas):
    cells = os.path.join(root, "t.cells")
    with open(cells, "w") as fh:
        fh.write("# fixture\nandroid llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=q.gguf\n"
                 "android litert-lm litert-community/Qwen3-1.7B short-chat backend=gpu "
                 "file=Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm\n")
    raw = os.path.join(root, "raw")
    # every commit of the line (the merge's first parent included), the fakes keyed by it
    first_parent = [shas[0]] + eb.GitRepo(repo).first_parent_path(shas[0], shas[-1])
    shas = first_parent
    count = len(first_parent) - 1
    bound = math.ceil(math.log2(count))

    def fix_at(k, **extra):
        return lambda s: dict({"answer": GOOD_TEXT if first_parent.index(s) >= k else BAD_TEXT}, **extra)

    # 1. a fix (the bad build is the older): the first good commit
    k = 23
    route = FakeRoute(shas, fix_at(k))
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "fix"), FakeBuilder(), route)
    st = json.load(open(os.path.join(raw, "fix", "bisect.json")))
    res = st["result"]
    check("fix: exit 0, first good = the planted commit", code == 0 and res.get("firstGood", {}).get("sha") == first_parent[k],
          out[-400:])
    check("fix: last bad = its parent", res.get("lastBad", {}).get("sha") == first_parent[k - 1])
    check(f"fix: sessions <= 2 + ceil(log2 {count})", res["sessions"] <= 2 + bound, str(res["sessions"]))
    check("fix: the bad endpoint ran first", st["probes"][0]["sha"] == shas[0] and st["probes"][0]["verdict"] == "bad")
    check("fix: BISECT_DONE line", re.search(r"^BISECT_DONE status=found first-good=" + first_parent[k], out, re.M) is not None)
    keys = {"tool", "schema", "campaign", "key", "started", "updated", "finished", "args", "row", "rowSource",
            "verdictRule", "src", "range", "probes", "result"}
    check("bisect.json: top-level keys", keys <= set(st), str(keys - set(st)))
    pkeys = {"n", "role", "index", "sha", "date", "subject", "label", "dir", "litertRef", "gpuSoSha256", "build",
             "session", "verdict", "reason", "answerHead", "evidence", "runs", "started", "finished"}
    check("bisect.json: probe keys", all(pkeys <= set(p) for p in st["probes"]),
          str([sorted(pkeys - set(p)) for p in st["probes"]][:2]))
    check("bisect.json: range", st["range"]["search"] == "first-good" and st["range"]["count"] == count
          and st["range"]["maxProbes"] == bound and st["range"]["merges"] == 1)
    check("bisect.json: result totals", all(isinstance(res.get(x), int) for x in ("sessions", "builds", "totalSeconds")))
    check("bisect.json: evidence paths exist", all(os.path.isfile(os.path.join(raw, "fix", e))
                                                   for p in st["probes"] for e in p["evidence"]))
    check("bisect.json: LITERT_REF per probe from WORKSPACE", all(
        p["litertRef"] == eb.workspace_refs(eb.GitRepo(repo), p["sha"])["LITERT_REF"] for p in st["probes"]))
    md = open(os.path.join(raw, "fix", "BISECT.md")).read()
    check("BISECT.md: range, procedure, probes, result, limits", all(h in md for h in (
        "## Range", "## Procedure", "## Probes", "## Result", "## Limits")) and first_parent[k] in md)
    for lang in ("en", "ja"):
        text = open(os.path.join(raw, "fix", f"ISSUE.{lang}.md")).read()
        user = os.path.basename(os.path.expanduser("~"))
        bad_words = [w for w in (os.path.expanduser("~"), "/Users/", "/home/") if w.lower() in text.lower()]
        if len(user) > 3 and re.search(rf"\b{re.escape(user)}\b", text):
            bad_words.append("the user name")
        check(f"ISSUE.{lang}.md: boundary commit, its parent, no forbidden word",
              first_parent[k] in text and first_parent[k - 1] in text and not bad_words, str(bad_words))
    check(".gitignore: unscrubbed logcats out", "**/ddp-raw/" in open(os.path.join(raw, "fix", ".gitignore")).read())

    # 2. a regression (the good build is the older): the first bad commit
    k = 9
    route = FakeRoute(shas, lambda s: {"answer": BAD_TEXT if first_parent.index(s) >= k else GOOD_TEXT})
    code, out = bisect(raw, repo, text_args(cells, "v-old", "v-new", "regression"), FakeBuilder(), route)
    res = json.load(open(os.path.join(raw, "regression", "bisect.json")))["result"]
    check("regression: first bad = the planted commit", code == 0 and res.get("firstBad", {}).get("sha") == first_parent[k])

    # 3. a speed verdict goes to the walk in turns (scripts/engine_bisect_walk_selftest.py), never one commit a session
    code, out = bisect(raw, repo, ["--good", "v-old", "--bad", "v-new", "--cells", cells, "--row", "3",
                                   "--verdict", "speed:decode<=-5%", "--route", "nowhere:x", "--campaign", "speed"], FakeBuilder(), None)
    check("speed: sent to the walk, whose route is checked first", code == 2 and "--route ddp:<id> or adb:<key>" in out
          and not os.path.exists(os.path.join(raw, "speed")), out[-300:])

    # 4. skips: failed builds and refused accelerators off the boundary still find it
    k = 23
    fail = {first_parent[i] for i in (19, 20)}
    refused = {first_parent[i] for i in (27, 28, 29)}
    route = FakeRoute(shas, lambda s: dict(fix_at(k)(s), **({"gpu": GPU_REFUSED, "exit": 134} if s in refused else {})))
    builder = FakeBuilder(fail)
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "skips"), builder, route)
    st = json.load(open(os.path.join(raw, "skips", "bisect.json")))
    skipped = [p for p in st["probes"] if p["verdict"] == "skip"]
    bisect_probes = [p for p in st["probes"] if p["role"] == "bisect"]
    check("skips: boundary found past skipped commits", code == 0 and st["result"].get("firstGood", {}).get("sha") == first_parent[k],
          out[-300:])
    check("skips: probes <= ceil(log2 n) + skips", len(bisect_probes) <= bound + len(skipped),
          f"{len(bisect_probes)} > {bound} + {len(skipped)}")
    check("skips: a refused accelerator is a skip, not a bad", all(p["verdict"] == "skip" for p in st["probes"]
                                                                   if p["sha"] in refused))
    check("skips: a failed build costs no session", st["result"]["sessions"] == len(route.sessions)
          and all(s not in fail for s in route.sessions))

    # 5. the boundary commit itself cannot be built: inconclusive, the candidates named
    k = 23
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "inconclusive"),
                       FakeBuilder({first_parent[k]}), FakeRoute(shas, fix_at(k)))
    res = json.load(open(os.path.join(raw, "inconclusive", "bisect.json")))["result"]
    cands = [c["sha"] for c in res.get("candidates", [])]
    check("inconclusive: exit 1, candidates = the skipped commit and the next judged one",
          code == 1 and cands == [first_parent[k], first_parent[k + 1]], f"{code} {cands}")

    # 6. stops
    route = FakeRoute(shas, lambda s: {"answer": GOOD_TEXT})
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "stop-endpoint"), FakeBuilder(), route)
    check("stop: the bad endpoint answers good -> exit 3 after one session", code == 3 and len(route.sessions) == 1
          and "BISECT_STOP exit=3" in out)
    builder = FakeBuilder(set(first_parent[1:-1]))
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "stop-builds"), builder, FakeRoute(shas, fix_at(23)))
    check("stop: three failed builds in a row -> exit 4", code == 4 and len(builder.calls) == 2 + 3)
    route = FakeRoute(shas, fix_at(23))
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "stop-sessions", ["--max-sessions", "3"]),
                       FakeBuilder(), route)
    check("stop: --max-sessions 3 -> exit 5, 3 sessions", code == 5 and len(route.sessions) == 3)
    # 7. resume: the same campaign with a higher cap keeps the judged probes
    route2 = FakeRoute(shas, fix_at(23))
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "stop-sessions", ["--max-sessions", "12"]),
                       FakeBuilder(), route2)
    st = json.load(open(os.path.join(raw, "stop-sessions", "bisect.json")))
    check("resume: finishes, no judged commit probed twice", code == 0 and not set(route.sessions) & set(route2.sessions)
          and st["result"].get("firstGood", {}).get("sha") == first_parent[23])
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "stop-sessions", ["--runs", "2"]),
                       FakeBuilder(), FakeRoute(shas, fix_at(23)))
    check("resume: another bisect in the same dir is refused", code == 2 and "another bisect" in out)
    route = FakeRoute(shas, lambda s: {"error": True})
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "stop-route"), FakeBuilder(), route)
    check("stop: the route refuses -> exit 6 with its output", code == 6 and "PERMISSION_DENIED" in out)
    route = FakeRoute(shas, lambda s: dict(fix_at(23)(s), artifact="f" * 64))
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "stop-witness"), FakeBuilder(), route)
    check("stop: another engine on the unit is a skip (endpoint -> exit 3)", code == 3 and "not a tool of the build" in out)
    # the unit's provenance.txt decides when it is there: a .so-only commit leaves the record's witness
    # "unknown" (another label holds the binary) and is still the build's own engine
    route = FakeRoute(shas, lambda s: dict(fix_at(23)(s), unit=fake_files(s),
                                           engine="unknown (on-device main-x litert_lm_main with lib "
                                                  "libLiteRtGpuAccelerator.so unmatched in android/engine-pins.json)"))
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "witness-unit"), FakeBuilder(), route)
    res = json.load(open(os.path.join(raw, "witness-unit", "bisect.json")))["result"]
    check("engine check: provenance.txt matching the build passes over an 'unknown' witness",
          code == 0 and res.get("firstGood", {}).get("sha") == shas[23], out[-300:])
    route = FakeRoute(shas, lambda s: dict(fix_at(23)(s), unit=dict(fake_files(s), **{eb.GPU_SO: "e" * 64})))
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "witness-so"), FakeBuilder(), route)
    check("engine check: another accelerator .so on the unit is a skip (endpoint -> exit 3)",
          code == 3 and f"the unit's {eb.GPU_SO} is eeeeeeeeeeee" in out, out[-300:])
    # a pinned model revision: the row option reaches row.cells, bisect.json and the drafts, the note BISECT.md;
    # a record naming another model file than the route planned is a skip
    note = os.path.join(root, "note.md")
    with open(note, "w") as fh:
        fh.write("The row pins the model file: the Hub's newer file drops the user turn on these engines.\n")
    rev = "73fbc3fe8271c162a603ee66f6e7ed25b6211195"
    route = FakeRoute(shas, fix_at(23), model_sha=MODEL_SHA)
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "pinned", ["--row-option", f"revision={rev}",
                                                                               "--note", note]), FakeBuilder(), route)
    st = json.load(open(os.path.join(raw, "pinned", "bisect.json")))
    cells_text = open(os.path.join(raw, "pinned", "row.cells")).read()
    check("row option: revision= in row.cells and bisect.json, the model checked, boundary found",
          code == 0 and f"revision={rev}" in cells_text and f"revision={rev}" in st["row"]
          and st.get("modelSha256") == MODEL_SHA and st["result"].get("firstGood", {}).get("sha") == shas[23], out[-300:])
    check("note: in bisect.json and BISECT.md", "drops the user turn" in (st.get("note") or "")
          and "## Note" in open(os.path.join(raw, "pinned", "BISECT.md")).read())
    check("issue drafts: the model's Hub revision named", all(rev[:12] in open(os.path.join(raw, "pinned", f"ISSUE.{x}.md")).read()
                                                            for x in ("en", "ja")))
    route = FakeRoute(shas, lambda s: dict(fix_at(23)(s), model="2a72330b" + "0" * 56), model_sha=MODEL_SHA)
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "model-moved"), FakeBuilder(), route)
    check("model check: a unit that ran another model file is a skip (endpoint -> exit 3)",
          code == 3 and "the unit's model is 2a72330b0000" in out, out[-300:])
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "bad-option", ["--row-option", "runs=2"]),
                       FakeBuilder(), FakeRoute(shas, fix_at(23)))
    check("usage: --row-option runs= is refused (that is --runs)", code == 2 and "--row-option" in out)
    code, out = bisect(raw, repo, ["--good", "v-new", "--bad", "v-old", "--cells", cells, "--row", "short-chat backend=gpu",
                                   "--verdict", "text:contains=on-device ai", "--route", "adb:FAKE0001", "--campaign", "adb"],
                       FakeBuilder(), None)
    check("adb route: named, not wired -> exit 2", code == 2 and "not implemented" in out)
    code, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "bad-spec") [:-6] + [
        "--verdict", "speed:decode>=5%", "--route", "ddp:m1q-36", "--campaign", "bad-spec"], FakeBuilder(), None)
    check("usage: a malformed verdict -> exit 2", code == 2)
    return cells


# ---------------------------------------------------------------- (d) the dry run

class Blocked(Exception):
    pass


def test_dry_run(root, repo, cells):
    calls = []

    def refuse(*a, **k):  # recorded too: a caller may swallow the exception
        calls.append(repr(a[:1])[:80])
        raise Blocked(f"called: {a[:1]}")
    saved = (subprocess.run, subprocess.Popen, subprocess.check_output, subprocess.call,
             urllib.request.urlopen, socket.create_connection, socket.socket.connect)
    raw = os.path.join(root, "raw-dry")
    os.environ["BENCH_RAW_ROOT"] = raw
    subprocess.run = subprocess.Popen = subprocess.check_output = subprocess.call = refuse
    urllib.request.urlopen = socket.create_connection = refuse
    socket.socket.connect = refuse
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            code = eb.main(["--src", repo, "--good", "v-new", "--bad", "v-old", "--cells", cells, "--row", "3",
                            "--verdict", "text:contains=on-device ai", "--route", "ddp:m1q-36", "--campaign", "dry",
                            "--dry-run"])
        err = None
    except Blocked as exc:
        code, err = None, str(exc)
    finally:
        (subprocess.run, subprocess.Popen, subprocess.check_output, subprocess.call,
         urllib.request.urlopen, socket.create_connection, socket.socket.connect) = saved
    out = buf.getvalue()
    check("dry run: exit 0 with no subprocess and no socket", code == 0 and err is None and not calls,
          err or "; ".join(calls) or out[-400:])
    check("dry run: range, first probes, build and run commands, the route's plan", all(s in out for s in (
        "commits: ", "probe 1 (endpoint", "probe 3 (bisect", "build: LITERTLM_REF=", "run: BENCH_RAW_ROOT=",
        "route plan (run_ddp.plan in process): 1 job")), out[:600])
    check("dry run: nothing written", not os.path.exists(raw))


def test_answers():
    log = ("INFO: [environment.cc:36] x\ninput_prompt: Explain what on-device AI means in simple terms.\n"
           "INFO: Loaded OpenCL library with dlopen.\nI0000 00:00:1792142803.990618   22948 delegate_kernel.cc:329] y\n"
           "\n\n" + BAD_TEXT + "\n\nBenchmarkInfo:\n  Init Phases (7):\n")
    ans = eb.extract_answer(log)
    check("answer: the reply after input_prompt:, log lines and the prompt out", ans == BAD_TEXT and
          "on-device ai" not in ans.lower(), repr(ans))
    check("answer: no input_prompt: line -> none", eb.extract_answer("F0000 crash\nEXIT_CODE=134\n") is None)
    g = eb.gpu_lines(GPU_REFUSED)
    check("gpu: 'could not be loaded and registered' is not registered", not g["registered"] and g["total"] == 0)
    g = eb.gpu_lines(GPU_OK)
    check("gpu: registered, 2 of 2 partitions full", g["registered"] and g["full"] == g["total"] == 2
          and "LiteRT GPU" in g["accelerators"])


STALE_LOG = """ERROR: /private/var/tmp/_bazel_USER/b8acf263/external/sentencepiece/BUILD.bazel:23:11: Compiling src/word_model.cc failed: undeclared inclusion(s) in rule '@@sentencepiece//:sentencepiece_processor':
this rule is missing dependency declarations for the following files included by 'src/word_model.cc':
  'bazel-out/arm64-v8a-opt/bin/external/sentencepiece/sentencepiece_model.pb.h'
Use --verbose_failures to see the command lines of failed build steps.
"""


class ScriptBuilder(eb.Builder):
    """The real Builder with a stand-in for the build script: it fails with bazel's undeclared-inclusion
    error while the stale header sits in the fake output tree, else writes the build's SHA256SUMS."""

    def __init__(self, src, bin_dir, script):
        super().__init__(src, bin_dir)
        self.script = script

    def command(self, sha):
        return {"LITERTLM_REF": sha, "FAKE_BIN": self.bin_dir}, ["bash", self.script]


def test_scrub():
    line = f"ERROR: /private/var/tmp/_bazel_{eb.USER}/b8acf263/external/x {eb.HOME}/.cache/y {eb.USER}x"
    check("scrub: the home dir as ~, the user name as USER inside _bazel_<user>, a longer word kept",
          eb.scrub_text(line) == f"ERROR: /private/var/tmp/_bazel_USER/b8acf263/external/x ~/.cache/y {eb.USER}x"
          if len(eb.USER) > 2 else True, eb.scrub_text(line))


def test_stale_retry(root):
    check("stale: the error's generated header found", eb.stale_outputs(STALE_LOG) ==
          ["bazel-out/arm64-v8a-opt/bin/external/sentencepiece/sentencepiece_model.pb.h"])
    check("stale: no undeclared inclusion, nothing named", eb.stale_outputs(STALE_LOG.replace("undeclared", "unused")) == [])
    src = os.path.join(root, "build-src")
    out = os.path.join(root, "output-base", "bazel-out")
    header = os.path.join(out, "arm64-v8a-opt", "bin", "external", "sentencepiece", "sentencepiece_model.pb.h")
    source = os.path.join(src, "runtime", "keep.h")
    for path in (header, source):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("// generated\n")
    os.symlink(out, os.path.join(src, "bazel-out"))
    script = os.path.join(root, "fake-build.sh")
    with open(script, "w") as fh:
        fh.write(f"""#!/usr/bin/env bash
if [ -f '{header}' ]; then
  cat <<'LOG'
{STALE_LOG}LOG
  exit 1
fi
if [ -n "$FAIL_HARD" ]; then echo "ERROR: something else"; exit 1; fi
mkdir -p "$FAKE_BIN/main-${{LITERTLM_REF:0:9}}"
echo "$(printf '%064d' 1)  litert_lm_main" > "$FAKE_BIN/main-${{LITERTLM_REF:0:9}}/SHA256SUMS"
""")
    bin_dir = os.path.join(root, "build-bin")
    b = ScriptBuilder(src, bin_dir, script)
    log = os.path.join(root, "build.log")
    res = b.build("a" * 40, "main-aaaaaaaaa", log)
    text = open(log).read()
    check("stale: removed through the clone's bazel-out link, retried once, built",
          res["result"] == "built" and res.get("staleRemoved") == eb.stale_outputs(STALE_LOG) and not os.path.exists(header)
          and "removed 1 stale generated file(s)" in text and "the retry ended with exit 0" in text, json.dumps(res)[:300])
    check("stale: a source file is never touched", os.path.isfile(source))
    os.environ["FAIL_HARD"] = "1"
    try:
        res = b.build("b" * 40, "main-bbbbbbbbb", log)
    finally:
        os.environ.pop("FAIL_HARD")
    check("stale: another failure is not retried", res["result"] == "failed" and "staleRemoved" not in res
          and open(log).read().count("$ ") == 1)


def test_resume_retries_builds(root, repo, shas, cells):
    raw = os.path.join(root, "raw")
    first_parent = [shas[0]] + eb.GitRepo(repo).first_parent_path(shas[0], shas[-1])
    fix = lambda s: {"answer": GOOD_TEXT if first_parent.index(s) >= 23 else BAD_TEXT}
    route = FakeRoute(first_parent, fix)
    code, _ = bisect(raw, repo, text_args(cells, "v-new", "v-old", "retry-builds"),
                     FakeBuilder(set(first_parent[1:-1])), route)
    route2 = FakeRoute(first_parent, fix)
    code2, out = bisect(raw, repo, text_args(cells, "v-new", "v-old", "retry-builds"), FakeBuilder(), route2)
    st = json.load(open(os.path.join(raw, "retry-builds", "bisect.json")))
    sup = [p for p in st["probes"] if p.get("superseded")]
    check("resume: the failed builds are tried again, their old lines superseded, the endpoints not rerun",
          code == 4 and code2 == 0 and len(sup) == 3 and all(p["verdict"] == "skip" for p in sup)
          and st["result"].get("firstGood", {}).get("sha") == first_parent[23]
          and not set(route2.sessions) & {first_parent[0], first_parent[-1]}, out[-300:])
    check("BISECT.md: superseded lines marked", "superseded" in open(os.path.join(raw, "retry-builds", "BISECT.md")).read())


# ---------------------------------------------------------------- (e) what is paid

# run_ddp.py's place: one session a call, its answers stored as run_ddp.py stores them (without the project's name). Files in
# FAKE_LAB steer it: runs = the session of that number runs on until the file is gone; ends = that one ends in an error;
# lost = it ends well and its files do not come; nothing = its job left no record, which run_ddp.py writes into FAILURES.txt
FAKE_DDP = """
import argparse, os, sys, time
sys.path.insert(0, DDP)
import run_ddp
opt = lambda k: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else None
lab, name, names = os.environ["FAKE_LAB"], opt("--campaign"), argparse.Namespace(project="my-lab", bucket="gs://my-lab-files")
ddp, log = os.path.join(os.environ["BENCH_RAW_ROOT"], name, "ddp"), os.path.join(lab, "log")
os.makedirs(ddp, exist_ok=True)
op = {"name": "projects/my-lab/locations/global/operations/" + name,
      "metadata": {"target": "projects/my-lab/locations/global/sessions/" + name}}
def note(word):
    with open(log, "a") as fh:
        fh.write(word + " " + name + "\\n")
def told(what):
    path = os.path.join(lab, what)
    return os.path.isfile(path) and open(path).read() == str(open(log).read().count("POST "))
if opt("--resume"):
    if not opt("--resume").endswith("/operations/" + name):
        sys.exit("not a session of this plan")
    note("TAKEN")
else:
    run_ddp.store(os.path.join(ddp, "operation-create-1.json"), op, names)
    note("POST")
while told("runs"):
    run_ddp.store(os.path.join(ddp, "operation-1.json"), op, names)
    time.sleep(0.02)
if told("ends"):
    run_ddp.store(os.path.join(ddp, "operation-1.json"), dict(op, done=True, error={"code": 13}), names)
    sys.exit("operation error")
run_ddp.store(os.path.join(ddp, "operation-1.json"), dict(op, done=True, response={"sessionReport": {"result": {"resultType": "PASSED"}}}), names)
if told("lost"):
    sys.exit("storage cp: connection reset")
if told("nothing"):
    out = os.path.join(os.path.dirname(ddp), "app-path-android")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "FAILURES.txt"), "a") as fh:
        fh.write("cell session=s job=j no-job-report\\n")
    sys.exit(1)
time.sleep(0.2 if opt("--resume") else 0)  # its files are fetched
"""


class Killed(BaseException):
    """The search is killed: it writes nothing more, and the run_ddp.py it started works on."""


class Lab(eb.DdpRoute):
    """The real route with FAKE_DDP; a session that ended leaves the records FakeRoute writes."""

    def __init__(self, fake, limit=60):
        super().__init__("m1q-36", argparse.Namespace(job_timeout=600, session_timeout=limit, project="my-lab", bucket=None, endpoint="http://lab"))
        self.fake = fake

    def check(self):
        pass

    def check_row(self, *args):
        return None

    def run(self, cells, probe_dir, probe_name, label, bin_dir, log_path):
        out = super().run(cells, probe_dir, probe_name, label, bin_dir, log_path)
        if out.get("finished") and out.get("exit") == 0:
            self.fake.run(cells, probe_dir, probe_name, label, bin_dir, log_path + ".fake")
        return out


def test_paid_sessions(root, repo, shas, cells):
    import run_ddp
    raw, line = os.path.join(root, "raw"), [shas[0]] + eb.GitRepo(repo).first_parent_path(shas[0], shas[-1])
    stand_in, real_sleep = os.path.join(root, "fake_ddp.py"), time.sleep
    with open(stand_in, "w") as fh:
        fh.write(FAKE_DDP.replace("DDP)", repr(os.path.dirname(eb.RUN_DDP)) + ")", 1))

    class Search:
        """One search in a lab of its own, started as often as asked."""

        def __init__(self, name):
            self.name, self.lab, self.answer, self.asked, self.half = name, os.path.join(root, "lab-" + name), 200, [], False
            os.makedirs(self.lab)

        def tell(self, what, number=None):
            path = os.path.join(self.lab, what)
            if number is None:
                os.remove(path)
            else:
                with open(path, "w") as fh:
                    fh.write(str(number))

        def log(self, word):
            path = os.path.join(self.lab, "log")
            return [x.split()[1] for x in open(path) if x.startswith(word)] if os.path.isfile(path) else []

        def start(self, sleep=None, limit=60):
            """-> (exit code, what it printed); None for a code = killed."""
            def rest(method, url, body=None, again=None):
                self.asked.append(url)
                for f in glob.glob(os.path.join(raw, self.name, "probes", "*", "ddp", "operation-1.json")) if self.half else []:
                    with open(f, "w") as fh:        # run_ddp.py was ended while it wrote the service's answer
                        fh.write('{"name": "proj')
                    self.half = f
                return self.answer, {}
            route = Lab(FakeRoute(line, lambda s: {"answer": GOOD_TEXT if line.index(s) >= 23 else BAD_TEXT}), limit)
            with patch.object(eb, "RUN_DDP", stand_in), patch.object(eb, "POLL_S", 0.05), patch.object(run_ddp, "rest", rest), \
                 patch.dict(os.environ, FAKE_LAB=self.lab), patch.object(eb.time, "sleep", sleep or real_sleep):
                try:
                    return bisect(raw, repo, text_args(cells, "v-new", "v-old", self.name), FakeBuilder(), route)
                except Killed:
                    return None, ""

        def state(self):
            with open(os.path.join(raw, self.name, "bisect.json")) as fh:
                return json.load(fh)

        def probe(self, number):
            return self.state()["probes"][number - 1]

    # the search is killed while its third session runs; the run_ddp.py it started is still at work when the search is started again
    s = Search("killed")
    s.tell("runs", 3)

    def kill_in_third(seconds):
        real_sleep(seconds)
        if len(s.log("POST")) == 3:
            raise Killed()
    killed = s.start(kill_in_third)
    third = s.probe(3)
    waits = []

    def session_ends(seconds):
        waits.append(1)
        if len(waits) == 3:  # until here the session ran on; it was started long ago when the search takes it up
            os.utime(os.path.join(raw, "killed", third["dir"], "ddp", "operation-create-1.json"), (time.time() - 86400,) * 2)
            s.tell("runs")
        real_sleep(seconds)
    code, out = s.start(session_ends)
    res, posts = s.state()["result"], s.log("POST")
    check("killed while a session runs: taken up again, no commit is paid for twice", killed[0] is None and code == 0
          and len(posts) == len({x.rsplit("-", 1)[1] for x in posts}) and s.log("TAKEN") == [os.path.basename(third["dir"])]
          and res.get("firstGood", {}).get("sha") == line[23], f"{code} {posts} {s.log('TAKEN')} {out[-300:]}")
    check("killed while a session runs: the record counts every session that was paid", res.get("sessions") == len(posts)
          and all((p.get("session") or {}).get("created") for p in s.state()["probes"]), f"{res.get('sessions')} of {len(posts)}")
    check("a run_ddp.py that outlived its search is waited for, never doubled", "still at work" in out and len(waits) >= 3, out[:600])
    check("a session taken up a day later is not over its limit: its files are fetched", not s.asked and s.probe(3).get("verdict"), str(s.asked))

    # killed before the session was started: nothing is paid yet, so the commit gets its session
    s = Search("early")

    def kill_early(seconds):
        raise Killed()
    with patch.object(eb.subprocess, "Popen", lambda *a, **k: argparse.Namespace(poll=lambda: None)):
        s.start(kill_early)
    kept = [open(path).read() for path in glob.glob(os.path.join(raw, s.name, "probes", "*", "run.log"))]
    check("the log that a killed search leaves names no Cloud project", len(kept) == 1 and "--project $PROJECT " in kept[0]
          and "my-lab" not in kept[0], str(kept)[-600:])
    code, out = s.start()
    check("killed before its session was started: one is started, and counted once", code == 0 and not s.log("TAKEN")
          and s.state()["result"]["sessions"] == len(s.log("POST")), f"{code} {len(s.log('POST'))} {out[-300:]}")

    # over --session-timeout: cancelled by its real name; the commit then gets a new session, and both count
    s = Search("over")
    s.tell("runs", 1)
    code, out = s.start(limit=0.3)
    name = os.path.basename(s.probe(1)["dir"])
    check("a session over its limit is cancelled under the project's name", code == 7 and s.asked ==
          [f"http://lab/projects/my-lab/locations/global/sessions/{name}:cancel"] and "cancelled" in s.probe(1)["reason"], f"{code} {s.asked}")
    s.tell("runs")
    code, out = s.start()
    posts = s.log("POST")
    check("a cancelled session is not taken up: a new one is started, both are counted", code == 0 and not s.log("TAKEN")
          and len(posts) == s.state()["result"]["sessions"] and len({x.rsplit("-", 1)[1] for x in posts}) == len(posts) - 1, f"{code} {posts}")

    # the service refuses the cancel: that is said, and the session, which may run on, is taken up
    s = Search("refused")
    s.tell("runs", 1)
    s.answer = 403
    code, out = s.start(limit=0.3)
    check("a cancel the service refuses is not called one", code == 7 and "may run on" in s.probe(1)["reason"] and "may run on" in out, s.probe(1)["reason"])
    s.tell("runs")
    code, out = s.start()
    check("a session that was not cancelled is taken up", code == 0 and len(s.log("TAKEN")) == 1
          and len(s.log("POST")) == s.state()["result"]["sessions"], f"{code} {s.log('TAKEN')} {out[-300:]}")

    # the service ended the session in an error: nothing is left to take up, and it does not hold the search for good
    s = Search("broken")
    s.tell("ends", 2)
    code, out = s.start()
    s.tell("ends")
    code2, out2 = s.start()
    check("a session the service ended in an error is counted and not taken up at the next start", code == 6 and code2 == 0
          and len(s.log("TAKEN")) == 1 and len(s.log("POST")) == s.state()["result"]["sessions"], f"{code} {code2} {s.log('TAKEN')} {out2[-300:]}")

    # the session ended well and only its files did not come: it is asked for them again, never replaced by another session
    s = Search("lost")
    s.tell("lost", 2)
    code, out = s.start()
    s.tell("lost")
    code2, out2 = s.start()
    check("a session whose files did not come is fetched again, not paid for again", code == 6 and code2 == 0 and len(s.log("TAKEN")) == 2
          and "files did not come" in out and len(s.log("POST")) == s.state()["result"]["sessions"]
          and all(p["verdict"] in ("good", "bad") for p in s.state()["probes"]), f"{code} {code2} {s.log('POST')} {s.log('TAKEN')} {out[-400:]}")

    # over its limit, ended while the service's answer was being written: half a file is no answer yet, and no reason to stop
    s = Search("half-answer")
    s.tell("runs", 1)
    s.answer, s.half = 403, True
    try:
        code, out = s.start(limit=0.3)
        s.tell("runs")
        code2, out2 = s.start()
    except ValueError as exc:
        code, code2, out2 = repr(exc), None, ""
    check("a session ended while its answer was written is taken up again, not paid for again", code == 7 and code2 == 0 and s.half is not True and len(s.log("TAKEN")) == 1
          and len(s.log("POST")) == s.state()["result"]["sessions"], f"{code} {code2} {s.half} {s.log('POST')} {s.log('TAKEN')} {out2[-300:]}")

    # killed in the middle of writing its own record: the next start reads the last whole one
    s, writes, dump = Search("half-written"), [0], json.dump

    def broken_off(data, fh, **kw):
        writes[0] += os.path.basename(getattr(fh, "name", "")).startswith("bisect.json")
        if writes[0] == 6:
            writes[0] += 1
            fh.write('{"half')
            raise Killed
        return dump(data, fh, **kw)
    with patch.object(json, "dump", broken_off):
        code, _ = s.start()
    try:
        code2, out2 = s.start()
    except ValueError as exc:
        code2, out2 = repr(exc), ""
    check("killed while it writes its own record: the same command goes on, and no session is paid for twice", code is None and code2 == 0
          and len(s.log("POST")) == s.state()["result"]["sessions"], f"{code} {code2} {out2[-300:]}")

    # the files came and hold no record (the job's time limit, a unit that went away): asking again brings nothing, the search goes on
    s = Search("nothing")
    s.tell("nothing", 3)
    code, out = s.start()
    check("a session whose job left no record is skipped, and the search goes on", code == 0 and s.probe(3)["verdict"] == "skip"
          and not s.log("TAKEN") and len(s.log("POST")) == s.state()["result"]["sessions"], f"{code} {s.log('POST')} {s.log('TAKEN')} {out[-400:]}")


def main():
    with tempfile.TemporaryDirectory() as root:
        repo, shas = make_repo(root)
        test_reader(repo, shas)
        test_steps()
        test_answers()
        cells = test_bisects(root, repo, shas)
        test_dry_run(root, repo, cells)
        test_scrub()
        test_stale_retry(root)
        test_resume_retries_builds(root, repo, shas, cells)
        test_paid_sessions(root, repo, shas, cells)
    print(f"\n{PASSED[0]} checks passed, {len(FAILED)} failed" + (f": {', '.join(FAILED)}" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
