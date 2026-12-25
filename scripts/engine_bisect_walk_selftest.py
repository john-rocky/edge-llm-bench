#!/usr/bin/env python3
"""./bench bisect for a slower speed, end to end without a phone, a build or a network.

  python3 scripts/engine_bisect_walk_selftest.py [judge answers early undecided limits unit routes host command noise]   # exit 0 = all passed

Two small repositories are made here, an engine with release branches and a library it pins, and a made-up phone whose
speed follows from the commits that are in a build: so the right answer of every walk is known. Checked: the walk names
the planted commit in the library, in the engine, behind an operator; it says so when the drop does not come back, is
the state of the caches or our own build; it keeps a second cause apart; it names no commit when it cannot tell; it goes
on after a break; how often noise makes it name a wrong commit; then the phone script, the routes, the build host and
the dry run. Every number is made up.
"""
import argparse
import fcntl
import glob
import io
import json
import math
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine_bisect as eb  # noqa: E402
from engine_bisect_lib import builds, digest_falls, judge, launches, report, routes, sources, walk  # noqa: E402
from cloud_week import settings as cloud_settings  # noqa: E402
import run_ddp  # noqa: E402

FAILED, PASSED = [], [0]
ROW = "android litert-lm test/Model-1B long-context-1024-gen256 backend=cpu file=model.litertlm context-tokens=2048"
KLEIDI = "a" * 40


def check(name, cond, detail=""):
    PASSED[0] += bool(cond)
    if not cond:
        FAILED.append(name)
    print(("PASS " if cond else "FAIL ") + name + (f": {detail}" if detail and not cond else ""), flush=True)


def git(repo, *argv):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="T",
               GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_NOSYSTEM="1", HOME=repo)
    return subprocess.run(["git", "-C", repo, *argv], check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(repo, subject, **files):
    for name, text in files.items():
        with open(os.path.join(repo, name.replace("__", ".")), "w", encoding="utf-8") as fh:
            fh.write(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", subject)
    return git(repo, "rev-parse", "HEAD")


def archive(name, sha):
    return f'http_archive(\n    name = "{name}",\n    strip_prefix = "{name}-{sha}",\n    urls = ["https://example.com/{sha}.zip"],\n)\n'


def workspace(xnn, note):
    return (f'# {note}\nLITERT_REF = "{"b" * 40}"\nTENSORFLOW_REF = "{"c" * 40}"\n' + archive("XNNPACK", xnn)
            + archive("KleidiAI", KLEIDI) + "tf_workspace3()\n")


class World:
    """An engine line e[0..40] and a library line x[0..60]. The engine's pin moves at e[8], e[20] and e[32]; releases
    v1.0.0 (e5), v1.1.0 (e14), v1.2.0 (e26) and v1.3.0 (e38), each with a commit of its own on a branch; v1.1.1 is a
    fix release that pins an older library than v1.0.0."""

    def __init__(self, root):
        self.lib, self.eng = os.path.join(root, "XNNPACK"), os.path.join(root, "LiteRT-LM")
        for d in (self.lib, self.eng):
            os.makedirs(d)
            git(d, "init", "-q", "-b", "main")
        self.x = [commit(self.lib, "Speed up fully-connected" if i in (37, 44, 50) else f"Library change {i}", src__c=f"int v = {i};\n",
                         MODULE__bazel=archive("KleidiAI", KLEIDI), **({"product__c": f"void fully_connected_{i}() {{}}\n"} if i in (37, 44, 50) else {}))
                  for i in range(61)]
        pin, self.e, self.tag = 10, [], {}
        for i in range(41):
            pin = {8: 25, 20: 40, 32: 55}.get(i, pin)
            self.e.append(commit(self.eng, f"Engine change {i}", WORKSPACE=workspace(self.x[pin], f"tree {i}")))
        for tag, base, old in (("v1.0.0", 5, None), ("v1.1.0", 14, None), ("v1.1.1", 14, 4), ("v1.2.0", 26, None),
                               ("v1.3.0", 38, None)):
            git(self.eng, "checkout", "-q", "-b", f"branch-{tag}", self.e[base])
            with open(os.path.join(self.eng, "WORKSPACE"), encoding="utf-8") as fh:
                text = fh.read() if old is None else workspace(self.x[old], tag)
            self.tag[tag] = commit(self.eng, f"Release {tag}", WORKSPACE=text + f"# {tag}\n")
        git(self.eng, "checkout", "-q", "main")
        self.sources = sources.Sources({"litert_lm": self.eng, "XNNPACK": self.lib})
        self.memo = {}

    def inside(self, name, sha):
        if (name, sha) not in self.memo:
            self.memo[name, sha] = set(git(self.eng if name == "litert_lm" else self.lib, "rev-list", sha).split())
        return self.memo[name, sha]

    def parts(self, facts):
        """The commits in a build."""
        s = facts.get("spec") or builds.spec(facts["commit"])
        lib = s["use"].get("XNNPACK") or self.sources.pins(s["ref"])["XNNPACK"]["commit"]
        return (self.inside("litert_lm", s["ref"]) | self.inside("XNNPACK", lib)) - set(s["drop"].values())

    def registry(self, root, clang=None):
        pins, facts = {}, ["\t".join(builds.FACT_FIELDS)]
        for tag, sha in self.tag.items():
            pins[tag] = {"litert_lm_advanced_main_sha256": tag, "so_files": {}, "built": f"here (commit {sha})"}
            facts.append("\t".join((tag, tag, sha, "", (clang or {}).get(tag, "20.0.0"), "", "", "")))
        paths = [os.path.join(root, n) for n in ("pins.json", "index.json", "facts.tsv")]
        with open(paths[0], "w", encoding="utf-8") as fh:
            json.dump({"litert-lm": pins}, fh)
        with open(paths[2], "w", encoding="utf-8") as fh:
            fh.write("\n".join(facts) + "\n")
        return builds.Registry([], *paths)


class Phone(routes.Phone):
    """Launches made up from the commits in a build: every commit of slow costs its share, a session has its own unit
    speed and drift, a launch its noise; late = the share of launches that come out a quarter slower; builds with a
    library commit of wild come out anywhere. files=True writes them as the phone script does and reads them back."""

    def __init__(self, world, slow, noise=0.03, seed=1, recipe=None, cache=None, files=False, late=0.0, wild=(), keeps=False, billed=False,
                 whole=False, lasting=0.0, by=(0.6, 1.7), lucky=False):
        self.world, self.slow, self.noise, self.files, self.late, self.wild = world, slow, noise, files, late, set(wild)
        self.billed = billed
        self.keeps = keeps  # a build with a commit taken out stays as slow as it was
        self.lucky = lucky  # the first session with a commit taken out reads that build as fast, whatever it is
        self.by = by  # how low and how high the launches of wild come out
        self.whole = whole  # the builds of wild are fast or slow for a whole session, not launch by launch
        self.lasting = lasting  # every build is faster or slower for a whole session, by a normal spread of this size
        self.recipe, self.cache = recipe or {}, cache or {}
        self.random, self.name, self.count, self.asked = random.Random(seed), "ddp:made-up", 0, []
        self.case = {"backend": "cpu"}

    absent = ()  # published builds that are neither here nor there as an archive

    def within_reach(self, arm):
        return arm["label"] not in self.absent

    def speed(self, arm):
        inside = self.world.parts(arm)
        if self.keeps:
            inside |= set((arm.get("spec") or {}).get("drop", {}).values())
        v = 500.0
        for sha, part in self.slow.items():
            v *= 1 - part if sha in inside else 1
        return v * self.recipe.get(arm["label"], 1.0)

    def log(self, value, cache):
        line = {"built": "XNNPack weight cache: written to 'm.cache'",
                "loaded": "XNNPack weight cache loaded from 'm.cache'"}[cache]
        return (f"INFO: {line}\nBenchmarkInfo:\n  Prefill Turn 1: Processed 1123 tokens in 2s duration.\n"
                f"    Prefill Speed: {value:.2f} tokens/sec.\n  Decode Turn 1: Processed 64 tokens in 2s duration.\n"
                f"    Decode Speed: {value / 20:.2f} tokens/sec.\n")

    def sessions(self, question, arms, order, fresh, again, out):
        self.count += 1
        self.asked.append((question, [a["label"] for a in arms]))
        true = {a["label"]: self.speed(a) for a in arms}
        unit, drift = self.random.uniform(0.8, 1.2), self.random.uniform(-0.01, 0.01)
        wild = {a["label"] for a in arms if self.wild & set((a.get("spec") or {}).get("use", {}).values())}

        turn = {a: 0 for a in wild}
        stays = {a["label"]: (self.random.choice(self.by) if self.whole and a["label"] in wild else 1)
                 * (math.exp(self.random.gauss(0, self.lasting)) if self.lasting else 1) for a in arms}

        if self.lucky and any("without" in x for x in stays):
            stays.update({x: 500.0 / true[x] for x in stays if "without" in x})
            self.lucky = False

        def spread(label):
            if label not in wild or self.whole:
                return stays[label]
            turn[label] += 1  # high and low in turns: at random all launches of one session would agree now and then
            return self.by[turn[label] % 2]
        rows = []
        for n, leg in enumerate(routes.legs_of(order), 1):
            kind, label = leg.split(":", 1)
            state = "built" if kind == "w" or fresh else self.cache.get(label, "loaded")
            faster = 1.3 if state == "built" and self.cache else 1
            if self.random.random() < self.late:  # a launch the phone gave fewer cores
                faster *= 0.75
            rows.append((n, kind, label, state, true[label] * unit * faster * math.exp(drift * n + self.random.gauss(0, self.noise)) * spread(label)))
        if not self.files:
            made = [{"n": n, "arm": a, "kind": k, "source": f"{n:02d}-{k}-{a}.txt", "start": None, "exit": 0, "modelSha": "f",
                     "passes": [{"promptTokensPerSecond": v, "decodeTokensPerSecond": v / 20, "promptTokenCount": 1123,
                                 "generatedTokenCount": 64}],
                     "state": {"cache": s, "kernels": "xnnpack"}} for n, k, a, s, v in rows]
            return [{"id": f"s{self.count}", "folder": "", "device": "Phone X", "launches": made}]
        os.makedirs(out)
        with open(os.path.join(out, "unit.txt"), "w", encoding="utf-8") as fh:
            fh.write("device: Phone X\nmodel_sha256: f\n")
        for n, k, a, s, v in rows:
            with open(os.path.join(out, f"{n:02d}-{k}-{a}.txt"), "w", encoding="utf-8") as fh:
                fh.write(f"LEG {n} {k} {a} 1790000000\nEXIT 0\n===OUT===\n{self.log(v, s)}")
        return self.session_of(out)


class Maker:
    """The build host: everything builds but what is in broken; what is in stuck cannot be taken out."""

    def __init__(self, world, broken=(), stuck=()):
        self.world, self.broken, self.stuck, self.made = world, set(broken), set(stuck), []

    def make(self, s):
        self.made.append(builds.label_of(s))
        if self.broken & ({s["ref"]} | set(s["use"].values())) or self.stuck & set(s["drop"].values()):
            return {"result": "failed", "why": "made to fail"}
        return {"result": "built", "folder": None, "clang": "21.0.0", "ndk": "r"}


def case(**more):
    return {"name": "t", "alert": None, "good": "v1.0.0", "bad": "v1.3.0", "row": ROW, "rowSource": "t.cells:1",
            "model": "test/Model-1B", "task": "long-context-1024-gen256", "metric": "prefill", "pass": 1, "backend": "cpu",
            "drop": None, "operator": None, "decided": True, "go": False, **more}


def go(world, root, phone, folder=None, maker=None, clang=None, limit=40, say=lambda *_: None, **more):
    made = maker or Maker(world)
    w = walk.Walk(case(**more), world.registry(root, clang), world.sources, phone, made, folder, limit, 40, 2, say)
    return w.run(), w, made


def test_answers(world, root):
    for k in (11, 24, 25, 26, 40, 41, 54, 55):
        res, w, _ = go(world, root, Phone(world, {world.x[k]: 0.25}, seed=k))
        check(f"library commit {k}: named, and shown by taking it out", res["status"] == "commit" and res["proven"]
              and res["point"]["sha"] == world.x[k] and res["line"] == "XNNPACK", res["words"])
    check("the fix release with the older library is left out of the search", "v1.1.1" in w.state.get("offTheWay", {}))
    asked = [q for q, _ in w.route.asked]
    check("releases before commits, commits before the proof", asked[1].startswith("Between which releases")
          and asked[-2].endswith("is the speed back?") and asked[-1].endswith("is the speed back once more?"), str(asked))
    want = sources.ALIASES["fully-connected"]
    check("operator names: the short form inside a function name counts, a longer word does not", all(
        re.search(want, t, re.I) for t in ("run_fc_inner(", "FC", "xnn_node_type_fully_connected", "FullyConnected"))
        and not re.search(want, "fcntl connected", re.I))
    check("no session holds more than three builds", all(len(a) <= 3 for _, a in w.route.asked))
    for k in (6, 13, 21, 33, 37):
        res, w, _ = go(world, root, Phone(world, {world.e[k]: 0.25}, seed=k))
        check(f"engine commit {k}: named, and shown by taking it out", res["status"] == "commit" and res["proven"]
              and res["point"]["sha"] == world.e[k] and res["line"] == "litert_lm", res["words"])
    res, w, made = go(world, root, Phone(world, {world.x[44]: 0.3}), operator="fully-connected")
    check("operator: the commit that touches it is tried by taking it out right after the releases, with no search", res["status"] == "commit"
          and res["proven"] and res["point"]["sha"] == world.x[44] and w.route.count == 5 and len(made.made) == 4, str(w.route.asked))
    res, w, _ = go(world, root, Phone(world, {world.x[47]: 0.3}), operator="fully-connected")
    check("operator: when neither is it, the search goes on and finds the commit", res["status"] == "commit"
          and res["point"]["sha"] == world.x[47], res["words"])
    res, w, _ = go(world, root, Phone(world, {world.x[47]: 0.3}, lucky=True), operator="fully-connected")
    check("a proof that one session shows and a second does not: the commit is not named, the walk goes on to the right one", res["status"] == "commit"
          and res["point"]["sha"] == world.x[47] and any(world.x[50][:9] in q and "once more" in q for q, _ in w.route.asked), res["words"])
    for k, small in enumerate((0.05, 0.08, 0.08), 1):  # both touch the operator, the newer is tried first and is slower too
        res, w, _ = go(world, root, Phone(world, {world.x[44]: 0.25, world.x[50]: small}, noise=0.02, seed=k), operator="fully-connected")
        title = report.draft_md(w.state).split("\n\n")[0] if res["status"] == "commit" else ""
        check(f"operator, two commits slower by 25 and {100 * small:.0f} %: the large one is named, the small one is called a part of the drop",
              res["status"] == "commit" and res["proven"] and res["point"]["sha"] == world.x[44] and world.x[44][:9] in title
              and not any(world.x[50][:9] in p and "the cause" not in p for p in w.state["parts"]), f"{res['words']} {w.state['parts']}")
    check("the part is written down with its size, apart from what is not known", any(world.x[50][:9] in p for p in w.state["parts"])
          and "## Smaller parts of the drop" in report.bisect_md(w.state) and not any(world.x[50][:9] in o for o in w.state["open"]), str(w.state["parts"]))
    folder = os.path.join(root, "thirds")
    res, w, _ = go(world, root, Phone(world, {world.x[20]: 0.12, world.x[33]: 0.12, world.x[50]: 0.12}, noise=0.01), folder)
    report.write(w.state, folder)
    check("three commits with a third each: none is named, the largest step is said, no draft is written", res["status"] == "parts"
          and not os.path.exists(os.path.join(folder, "DRAFT.md")) and "none" not in res["words"] and "no one commit" in res["words"], res["words"])
    res, w, _ = go(world, root, Phone(world, {world.x[30]: 0.3}, keeps=True))
    check("taking the commit out does not bring the speed back: it is not named", res["status"] == "candidate"
          and "It is not named" in res["words"] and res["commits"][0]["sha"] == world.x[30], res["words"])
    res, w, _ = go(world, root, Phone(world, {world.x[30]: 0.3, world.x[50]: 0.12}, noise=0.015))
    check("two causes: the larger is named, the other is said to be open", res["status"] == "commit"
          and res["point"]["sha"] == world.x[30]
          and any("another part of the drop" in o or "a second part" in o for o in w.state["open"]), f"{res['words']} {w.state['open']}")


def test_early_ends(world, root):
    res, _, made = go(world, root, Phone(world, {}), drop=0.25)
    check("no slower build: said after sessions of the two builds only, nothing built", res["status"] == "not-reproduced"
          and not made.made, res["words"])
    res, _, made = go(world, root, Phone(world, {}, cache={"v1.0.0": "built"}, noise=0.01), drop=0.25)
    check("caches built in every launch of one version only: the run's state, not the version", res["status"] == "run-state"
          and not made.made and "caches" in res["words"], res["words"])
    res, _, made = go(world, root, Phone(world, {}, cache={"v1.3.0": "built"}, recipe={"v1.3.0": 1.045}, noise=0.01))
    check("the newer version is faster, the caches in two states: there is no drop, and none is explained", res["status"] == "not-reproduced"
          and res["words"].startswith("there is no drop, it is a rise: v1.3.0 against v1.0.0 +") and "caches" not in res["words"] and not made.made
          and report.HEAD["not-reproduced"] == "No drop was found", res["words"])
    # the first session, its caches in two states, shows no fall for sure; with the state alike the newer version is faster
    for word, drop in (("smaller", 0.25), ("unclear", None)):
        res, w, _ = go(world, root, Phone(world, {}, cache={"v1.0.0": "built"}, recipe={"v1.3.0": 1.26}), drop=drop)
        check(f"caches in two states, a first session that is {word}: no drop was seen, and none is explained", w.state["steps"][0]["word"] == word
              and res["status"] == "not-reproduced" and res["words"].startswith("there is no drop, it is a rise: v1.3.0 against v1.0.0 +") and "caches" not in res["words"],
              f"{w.state['steps'][0]['answer']} | {res['words']}")

    class Mixed(Phone):
        """In the first session one launch of each version in `built` builds its caches, and something passing slows the newer version."""
        built = ("v1.0.0", "v1.3.0")

        def sessions(self, *a):
            got = super().sessions(*a)
            for label in ("v1.0.0", "v1.3.0") if self.count == 1 else ():
                mine = [x for x in got[0]["launches"] if x["arm"] == label and x["kind"] == "m"]
                mine[0]["state"]["cache"] = "built" if label in self.built else "loaded"
                for x in mine if label == "v1.3.0" else ():
                    x["passes"][0] = {k: v * 0.7 if k.endswith("PerSecond") else v for k, v in x["passes"][0].items()}
            return got
    phone = Mixed(world, {}, noise=0.01)
    res, w, made = go(world, root, phone, drop=0.25)
    check("the caches in the same states on both sides: a drop that does not come back is not put down to them", w.state["steps"][0]["word"] == "back"
          and phone.count == 2 and res["status"] == "undecided" and "do not agree" in res["words"] and "not a slower build" not in res["words"]
          and not made.made, f"{w.state['steps'][0]['answer']} | {res['status']}: {res['words']}")
    phone = Mixed(world, {}, noise=0.01)
    phone.built = ("v1.3.0",)
    res, _, _ = go(world, root, phone, drop=0.25)
    check("... on one side only: it is", res["status"] == "run-state" and "caches, not a slower build" in res["words"], f"{res['status']}: {res['words']}")

    # no fall is seen, and one that scripts/changed.py would call after a second night is not excluded
    def answered(first, then, drop, clang=None):
        """The walk with these answers of its first two questions: (word, log difference, margin)."""
        cache = first[0] == "back" and not clang
        states = [{"arm": a, "kind": "m", "value": 1, "state": {"cache": s}} for a, s in (("v1.0.0", "built"), ("v1.3.0", "loaded"))]
        seen = argparse.Namespace(unlike=[("cache", "in two states")] if cache else [], step={"launches": states})
        answers = iter([(*first, seen), (*then, argparse.Namespace(unlike=[]))] if then else [(*first, seen)])
        with patch.object(walk.Walk, "pair", lambda *a: next(answers)):
            res, _, made = go(world, root, Phone(world, {}), drop=drop, clang=clang)
        return res["status"], res["words"]
    other = {"v1.3.0": "21.0.0"}
    for name, asked, status, words in (
            ("a fall of up to 4.4 % is possible, no alert", (("gone", 0.015, 0.03), None, None), "undecided", "too small to decide in one session"),
            ("the same, an alert of 4 %", (("gone", 0.015, 0.03), None, 0.04), "undecided", "too small to decide in one session"),
            ("the same, an alert of 26 %", (("gone", 0.015, 0.03), None, 0.3), "not-reproduced", "so a fall of up to 4.4 % is possible"),
            ("a fall of up to 2.5 %", (("gone", 0.005, 0.02), None, None), "not-reproduced", "there is no drop: v1.3.0 against v1.0.0 -0.5 %"),
            ("a drop of 4 %, and up to 4.4 % of it left with the caches alike", (("back", 0.045, 0.02), ("gone", 0.015, 0.03), None), "undecided", "too small to decide"),
            ("a drop of 14 %, and up to 11.3 % of it left with the caches alike", (("back", 0.15, 0.02), ("smaller", 0.02, 0.1), 0.3), "undecided", "spread too much"),
            ("a drop of 26 %, and up to 4.4 % of it left with the caches alike", (("back", 0.3, 0.02), ("gone", 0.015, 0.03), None), "run-state", "most of the drop is"),
            ("a drop of 26 %, and nothing of it left with the caches alike", (("back", 0.3, 0.02), ("gone", 0.0, 0.02), None), "run-state", "the drop is"),
            ("a drop of 4 %, and up to 4.4 % of it left built one way", (("back", 0.045, 0.02), ("gone", 0.015, 0.03), None, other), "undecided", "too small to decide"),
            ("a drop of 26 %, and up to 4.4 % of it left built one way", (("back", 0.3, 0.02), ("gone", 0.015, 0.03), None, other), "own-build", ": most of the drop comes"),
            ("a drop of 26 %, and nothing of it left built one way", (("back", 0.3, 0.02), ("gone", 0.0, 0.02), None, other), "own-build", ": the drop comes")):
        got = answered(*asked)
        check(f"{name}: {status}", got[0] == status and words in got[1], str(got))
    said = []
    for k in range(1, 9):
        res, _, _ = go(world, root, Phone(world, {world.x[30]: 0.08}, seed=k), drop=0.36, limit=3)
        said.append(res["words"])
    check("a fall of 8 % where the alert said 30 %: never 'there is no drop'", not any("there is no drop" in x for x in said), str(said))
    res, w, _ = go(world, root, Phone(world, {world.x[30]: 0.12}, recipe={"v1.3.0": 0.75}, noise=0.015), clang={"v1.3.0": "21.0.0"})
    check("two thirds of the drop are our own build: said, and the commit of the rest is found", res["status"] == "commit"
          and res["point"]["sha"] == world.x[30] and any("most of the drop is our own build" in o for o in w.state["open"])
          and "built one way" in report.draft_md(w.state), res["words"])
    res, _, made = go(world, root, Phone(world, {}, recipe={"v1.3.0": 0.75}), clang={"v1.3.0": "21.0.0"})
    check("another compiler, and the drop gone when both are built one way: our own build", res["status"] == "own-build"
          and len(made.made) == 2, res["words"])
    res, w, _ = go(world, root, Phone(world, {world.x[30]: 0.25}), clang={"v1.3.0": "21.0.0"})
    check("another compiler, but the drop stays with both built one way: ruled out, the commit found", res["status"] == "commit"
          and any(a == "our own build" and "one way" in b for a, b in w.state["ruledOut"]), res["words"])
    world.tag["v1.1.0-1209"] = world.tag["v1.1.0"]
    ask, both = "One source, the two recipes", {"v1.3.0": "21.0.0", "v1.1.0-1209": "21.0.0"}
    phone = Phone(world, {world.x[30]: 0.25})
    res, w, _ = go(world, root, phone, clang=both)
    check("one version was built with both compilers: that pair rules our own build out in one session", res["status"] == "commit"
          and any(ask in q and set(x) == {"v1.1.0", "v1.1.0-1209"} for q, x in phone.asked) and not any("built one way" in q for q, _ in phone.asked)
          and any(a == "our own build" and "one source built both ways" in b for a, b in w.state["ruledOut"]), f"{res['words']} {phone.asked[:3]}")
    phone, said = Phone(world, {world.x[30]: 0.25}), []
    phone.absent = ("v1.1.0-1209",)
    res, w, _ = go(world, root, phone, clang=both, say=said.append)
    check("... one build of the pair is neither here nor published: said, and both versions are built one way instead", res["status"] == "commit"
          and not any(ask in q for q, _ in phone.asked) and any("built one way" in q for q, _ in phone.asked)
          and any("v1.1.0-1209 is neither here nor published" in x for x in said), f"{res['words']} {phone.asked[:3]}")
    del world.tag["v1.1.0-1209"]
    real = [routes.Phone().within_reach({"label": "v1", "folder": f, "archive": a}) for f, a in ((None, None), ("/x", None), (None, {"url": "u"}))]
    check("a phone gets a build that has a folder here or a published archive", real == [False, True, True], str(real))
    res, _, _ = go(world, root, Phone(world, {world.x[30]: 0.05}, noise=0.12), drop=0.05)
    check("too much noise for a small drop: no commit is named",
          res["status"] in ("undecided", "stopped", "narrowed", "not-reproduced"), res["words"])


def test_home(world, root):
    """The record can become public: it names nobody's home folder, and a search still goes on from it."""
    home, slow = os.path.join(root, "somebody"), {world.x[30]: 0.25}
    folder, broken = os.path.join(home, "raw", "a"), os.path.join(home, "raw", "b")

    class Kept(Maker):
        def make(self, s):
            return dict(super().make(s), folder=os.path.join(home, "builds", builds.label_of(s)))

    class Lost(Maker):
        def make(self, s):
            raise builds.BuildError(f"{home}/bin/v1: another build")

    def texts(where):
        out = {}
        for name in ("bisect.json", "BISECT.md", "DRAFT.md"):
            if os.path.isfile(os.path.join(where, name)):
                with open(os.path.join(where, name), encoding="utf-8") as fh:
                    out[name] = fh.read()
        return out
    with patch.dict(os.environ, {"HOME": home}):
        res, w, made = go(world, root, Phone(world, slow), folder, Kept(world))
        report.write(w.state, folder)
        got = texts(folder)
        check("the record of a search names no home folder", res["status"] == "commit" and len(got) == 3 and not any(home in t for t in got.values())
              and '"folder": "~/builds/own-' in got["bisect.json"], f"{res['status']} {[n for n, t in got.items() if home in t]}")
        for older in (False, True):
            if older:       # a record with the path written out
                with open(os.path.join(folder, "bisect.json"), "w", encoding="utf-8") as fh:
                    fh.write(got["bisect.json"].replace("~/", home + "/"))
            phone = Phone(world, slow)
            res2, w2, again = go(world, root, phone, folder, Kept(world))
            check(f"... {'a record with the path written out' if older else 'read again'}: nothing is measured or built twice, the builds are found where they lie",
                  phone.count == 0 and not again.made and res2["words"] == res["words"]
                  and {k: b["folder"] for k, b in w2.state["builds"].items()} == {k: b["folder"] for k, b in w.state["builds"].items()}, f"{phone.count} {again.made}")
        res, w, _ = go(world, root, Phone(world, slow), broken, Lost(world))
        report.write(w.state, broken)
        got = texts(broken)
        check("... nor does the line of a search that stopped", res["status"] == "stopped" and not any(home in t for t in got.values())
              and all("~/bin/v1: another build" in t for t in got.values()), f"{res} {[n for n, t in got.items() if home in t]}")

    class Linux:
        start = forget = staticmethod(lambda s: None)

        def __init__(self, code, tail):
            self.state = lambda s: (code, tail)
    tail = routes.Host(Linux(1, "ERROR: see /home/other/work/a.log and /Users/other/b.log"), root, poll=0).make(builds.spec("a" * 40))["tail"]
    check("... nor the end of a failed build on another machine", "other" not in tail and "~/work/a.log" in tail and "~/b.log" in tail, tail)
    ends = [routes.Host(Linux(1, "/home/other/a " + "y" * n), root, poll=0).make(builds.spec("a" * 40))["tail"] for n in range(1470, 1510)]
    check("... wherever that end is cut", all(set(t) <= set("~/a y") for t in ends), str([t[:16] for t in ends if not set(t) <= set("~/a y")]))
    refused = os.path.join(root, "refused")
    res, w, _ = go(world, root, Phone(world, slow), refused, routes.Host(Linux(2, "== x\nERROR: /home/other/work/src is a clone of its own, not made here"), root, poll=0))
    report.write(w.state, refused)
    got = texts(refused)
    check("... nor the line of a build that was refused for its folder", res["status"] == "stopped" and len(got) == 2
          and all("~/work/src is a clone of its own" in t and "other" not in t for t in got.values()), f"{res}")

    def fails(at):
        """The build machine with ssh or scp failing at the call number at."""
        left = [at]

        def runner(argv, **kw):
            left[0] -= 1
            return subprocess.CompletedProcess(argv, 255 if left[0] == 0 else 0, "", "ssh: connect to host 10.1.2.3 port 22: refused\nother@box: /home/other/x: denied")
        return builds.LinuxBuilder("other@box", "/w", "/ndk", runner=runner)
    said = []
    for call in (lambda: fails(1).start(builds.spec("a" * 40)), lambda: fails(2).start(builds.spec("a" * 40)), lambda: fails(1).bring(builds.spec("a" * 40), os.path.join(root, "into"))):
        try:
            said.append(f"no error: {call()}")
        except builds.BuildError as exc:
            said.append(str(exc))
    check("... nor an error of ssh or scp: no name, no machine, no address", all("denied" in t and "~/x" in t and not re.search(r"other|box|10\.1", t) for t in said), str(said))
    alias = builds.LinuxBuilder("box5", "/w", "/ndk")
    told = [str(alias.error("build host", x)) for x in (
        "ann@192.168.7.9: Permission denied (publickey).", "ssh: connect to host build7.example.com port 22: Connection refused",
        "ssh: Could not resolve hostname build7.example.com: Name or service not known", "Connection closed by 2001:db8::7 port 22", "Connection reset by 10.0.0.9 port 22")]
    check("... also when the machine is an alias, and ssh names the user and the machine behind it", all("<" in t and not re.search(r"ann|build7|example|2001|\d+\.\d+\.", t) for t in told)
          and "Permission denied (publickey)." in told[0] and "port 22: Connection refused" in told[1], str(told))
    plain = ("kex_exchange_identification: read: Connection reset by peer", "Connection closed by remote host")
    check("... and an error that names nobody stays as it is", [str(alias.error("copying x", x)) for x in plain] == [f"copying x: {x}" for x in plain])
    os.makedirs(os.path.join(root, "var", "home", "ann"))
    real = os.path.realpath(os.path.join(root, "var", "home", "ann"))     # the temporary folder may itself be reached by a link
    os.symlink(os.path.join(root, "var", "home"), os.path.join(root, "home"))
    with patch.dict(os.environ, {"HOME": os.path.join(root, "home", "ann")}):
        h = os.environ["HOME"]
        pairs = ((f"{h}/x", "~/x"), (f"{real}/x", "~/x"), (f"/mnt{h}/x", f"/mnt{h}/x"), (f"{h}a/x", f"{h}a/x"), (f"{h}.old/x", f"{h}.old/x"), (f"in {h}. Then", "in ~. Then"),
                 ({"a": [f"one\n{h}/x", 1, None]}, {"a": ["one\n~/x", 1, None]}))
        bad = [(x, builds.public(x)) for x, want in pairs if builds.public(x) != want]
    check("the home folder is found by both of its names, at the start of a line and before a full stop, and nothing else is taken for it", not bad, str(bad))


def test_undecided(world, root):
    """Before scripts/changed.py has called a change: the tool's own number and what costs nothing, no build, no billed session."""
    slow, said = {world.x[30]: 0.25}, []
    res, w, made = go(world, root, Phone(world, slow, billed=True), decided=False, drop=0.2)
    check("not decided: no billed session is started, the reason and the switch are said", res["status"] == "stopped" and res.get("stop") == "word"
          and w.route.count == 0 and not made.made and "not decided yet" in res["words"] and "--go" in res["words"], res["words"])
    folder = os.path.join(root, "undecided")
    res, w, made = go(world, root, Phone(world, slow), folder, decided=False, say=said.append)
    report.write(w.state, folder)
    text = "\n".join(said) + report.bisect_md(w.state)
    check("not decided, a phone that costs nothing: it goes on to the releases, and stops before the first build", res.get("stop") == "word"
          and w.route.count >= 3 and not made.made and "a build" in res["words"], f"{res} {w.route.count} {made.made}")
    check("not decided: X % lower in this session, not decided yet; nowhere slow, slower or regression", re.search(
          r"v1\.3\.0 against v1\.0\.0: -\d+\.\d % \(margin \d+\.\d\), \d+\.\d % lower in this session, not decided yet", text)
          and report.UNDECIDED in text and not re.search(r"\bslow|regression", text, re.I), text[:1500])
    for more, title in (({"decided": False, "go": True}, "in these sessions, not decided yet"), ({"decided": True}, " lowers the CPU prompt speed of ")):
        res, w, made = go(world, root, Phone(world, slow, billed=True), **more)
        draft = report.draft_md(w.state) if res["status"] == "commit" else ""
        who = "a person's word" if more.get("go") else "decided"
        check(f"{who}: builds and billed sessions start, and the draft says only what is decided",
              res["status"] == "commit" and made.made and title in draft.split("\n\n")[0] and (report.UNDECIDED in draft) == ("go" in more), res["words"] + draft[:400])
    folder, phone = os.path.join(root, "called-later"), Phone(world, slow, files=True)
    drafts = []
    for more in ({"decided": False, "go": True}, {"decided": True}, {"decided": False, "go": True}):
        res, w, _ = go(world, root, phone, folder, **more)
        drafts.append((report.UNDECIDED in report.bisect_md(w.state), report.UNDECIDED in report.draft_md(w.state)))
    check("a search taken up again says of the change what is known now, not at its first start", drafts == [(True, True), (False, False), (True, True)], str(drafts))


def test_limits(world, root):
    maker = Maker(world, {world.x[29], world.x[30]})
    res, w, _ = go(world, root, Phone(world, {world.x[30]: 0.3}), maker=maker)
    named = [p["sha"] for p in res.get("commits", ())]
    check("commits that do not build: the candidates are listed, none is accused", res["status"] == "narrowed"
          and world.x[30] in named and len(named) > 1, res["words"])
    res, w, _ = go(world, root, Phone(world, {world.x[30]: 0.3}, wild={world.x[29], world.x[30], world.x[31]}))
    check("three builds around the commit whose launches come out anywhere: enough launches decide, and the proof does not hang on them",
          res["status"] == "commit" and res["proven"] and res["point"]["sha"] == world.x[30], res["words"])
    res, w, _ = go(world, root, Phone(world, {world.x[36]: 0.3}, wild={world.x[33]}))
    check("one such build before the commit: it is left out and the search goes on to the right one", res["status"] == "commit"
          and res["point"]["sha"] == world.x[36], res["words"])
    res, w, _ = go(world, root, Phone(world, {world.x[36]: 0.3}, wild={world.x[33]}, by=(0.15, 6.0)))
    check("a build no number of launches can judge does not stop the walk while the two ends still show the drop", res["status"] == "commit"
          and res["point"]["sha"] == world.x[36], res["words"])
    w = walk.Walk(case(), world.registry(root), world.sources, Phone(world, {}), None, None, say=lambda *_: None)
    w.place = lambda _q, _lo, mid, _hi, _first=None: ("unclear" if mid["label"] in blind else "after" if int(mid["label"]) < 6 else "before", {})
    found = []
    for blind in ((), ("4",), ("5",), ("6",), ("5", "6"), ("7", "2")):
        found.append(w.search("?", list(range(9)), lambda i: {"label": str(i)}, str))
    check("search: a build that is not clear moves neither end", found == [(5, 6, []), (5, 6, []), (4, 6, [5]), (5, 7, [6]), (4, 7, [5, 6]),
                                                                          (5, 6, [])], str(found))
    folder = os.path.join(root, "stuck")
    res, w, _ = go(world, root, Phone(world, {world.x[30]: 0.3}), maker=Maker(world, stuck={world.x[30]}), folder=folder)
    check("a commit that does not come out: a candidate with the reason, not named as the cause", res["status"] == "candidate"
          and res["commits"][0]["sha"] == world.x[30] and "not come out cleanly" in res["words"] and "not named as the cause" in res["words"], res["words"])
    if res["status"] == "candidate":
        report.write(w.state, folder)
        check("a candidate: no draft is written", not os.path.exists(os.path.join(folder, "DRAFT.md")))
    folder = os.path.join(root, "resume")
    phone = Phone(world, {world.x[30]: 0.3}, files=True)
    res, _, first = go(world, root, phone, folder, limit=3)
    check("--max-sessions stops the walk with its record kept", res["status"] == "stopped" and res["stop"] == "sessions"
          and phone.count == 3, str(res))
    there = go(world, root, Phone(world, {world.x[30]: 0.3}), limit=1)[0]["words"]
    unclear = go(world, root, Phone(world, {}, noise=0.02), limit=1)[0]["words"]
    check("one session: the last line names the next question: another one when the drop is there, the first again when it is not clear",
          there.endswith("the next question is: Between which releases?") and "the next question is: Does the drop come back" in unclear,
          f"{there} | {unclear}")
    with open(os.path.join(folder, "bisect.json"), encoding="utf-8") as fh:
        before = json.load(fh)["steps"]
    res, w, second = go(world, root, phone, folder)
    with open(os.path.join(folder, "bisect.json"), encoding="utf-8") as fh:
        after = json.load(fh)["steps"]
    measured = [s for s in after if s.get("launches")]
    check("resumed: the steps on record are read, not measured or built again, and answer as before", res["status"] == "commit"
          and res["point"]["sha"] == world.x[30] and [s["answer"] for s in after[:len(before)]] == [s["answer"] for s in before]
          and phone.count == len(measured) and not set(first.made) & set(second.made), res["words"])
    raw = glob.glob(os.path.join(folder, "sessions", "*", "*.txt"))
    check("every launch's log is kept, and its number is in the record", len(raw) > 60
          and all(x["value"] for s in measured for x in s["launches"]))
    report.write(w.state, folder)
    text = []
    for name in ("BISECT.md", "DRAFT.md"):
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            text.append(fh.read())
    wanted = (world.x[30], "never sends it", "git -C ../XNNPACK revert", "## Ruled out", "## Not known", "## Numbers")
    check("BISECT.md has every step; DRAFT.md the commit, the numbers, how to repeat, what was ruled out, what is not known",
          all(f"### {s['n']}. " in text[0] for s in after) and all(t in text[1] for t in wanted), text[1])
    try:
        go(world, root, phone, folder, metric="decode")
        check("another walk does not write over this one", False)
    except walk.Halt as h:
        check("another walk does not write over this one", h.key == "usage")
    replay = routes.Replay([os.path.join(folder, "sessions")], case())
    res = walk.Walk(case(), world.registry(root), world.sources, replay, None, None, 40, say=lambda *_: None).run()
    check("replay of those records walks to the same commit, with nothing measured or built", res["status"] == "commit"
          and res["point"]["sha"] == world.x[30], res["words"])
    parts = sorted(glob.glob(os.path.join(folder, "sessions", "*")))
    res = walk.Walk(case(), world.registry(root), world.sources, routes.Replay(parts[:-1], case()), None, None, 40, say=lambda *_: None).run()
    free = walk.Walk(case(decided=False), world.registry(root), world.sources, routes.Replay(parts[:-1], case()), None, None, 40, say=lambda *_: None).run()
    check("replay: what is on disk is read although nothing is decided yet", (free["status"], free["words"]) == (res["status"], res["words"]), free["words"])
    check("replay: the session that was the proof is not its own second one", res["status"] == "waiting" and "no second session" in res["words"], res["words"])
    late = os.path.join(root, "late", "01")
    os.makedirs(late)
    order = ["v1.0.0", "v1.3.0", "v1.3.0", "v1.0.0", "v1.0.0", "v1.3.0", "v1.2.0", "v1.2.0", "v1.2.0"]
    for n, a in enumerate(order, 1):
        with open(os.path.join(late, f"{n:02d}-m-{a}.txt"), "w", encoding="utf-8") as fh:
            fh.write(f"EXIT 0\n===OUT===\n{phone.log((500 if a == 'v1.0.0' else 350) * (1 + n * (n % 3) / 900), 'loaded')}")
    w = walk.Walk(case(), world.registry(root), world.sources, routes.Replay([late], case()), None, None, say=lambda *_: None)
    res = w.run()
    check("a third build launched three times at the end is not compared; the replay says which session it needs",
          res["status"] == "waiting" and len(res["needs"]) == 3 and w.state["steps"][0].get("word") == "back"
          and sum(1 for s in w.state["steps"] if s.get("launches")) == 1, str(res))


def test_noise(world, root):
    """How often is a wrong commit named, with launches that spread as on a real phone?"""
    rng = random.Random(7)
    for late, walks in ((0.0, 60), (0.1, 60)):
        wrong, right, none, unproven = 0, 0, 0, 0
        for i in range(walks):
            k, part, noise = rng.randrange(11, 56), rng.choice((0.1, 0.15, 0.25, 0.35)), rng.choice((0.02, 0.03, 0.05))
            res, _, _ = go(world, root, Phone(world, {world.x[k]: part}, noise, seed=1000 + i, late=late))
            if res["status"] != "commit":
                none += 1
            elif res["point"]["sha"] == world.x[k]:
                right += 1
            elif res["proven"]:
                wrong += 1
            else:
                unproven += 1
        print(f"  {walks} walks, drops of 10 to 35 %, noise 2 to 5 %, {late:.0%} of the launches a quarter slower: right {right}, no "
              f"commit named {none}, wrong and not shown {unproven}, wrong and called shown {wrong}")
        check(f"noise ({late:.0%} slow launches): no wrong commit is ever called shown", wrong == 0)
        check(f"noise ({late:.0%} slow launches): a wrong commit is rare even without the proof", unproven <= 3)
        check(f"noise ({late:.0%} slow launches): the walk still gets somewhere", right >= (45 if not late else 20))
    named, wrong = 0, []
    for k in range(18):  # builds beside the commit that are fast or slow for a whole session lead the search astray: then nothing may be named
        at = rng.randrange(26, 40)
        stuck = {world.x[at + n] for n in (-1, 0, 1)} if k % 3 == 0 else ()
        res, _, _ = go(world, root, Phone(world, {world.x[at]: 0.3}, seed=k, wild={world.x[at + n] for n in (-1, 0, 1)}, whole=True), maker=Maker(world, stuck=stuck))
        named += res["status"] == "commit"
        wrong += [k] if res["status"] == "commit" and res["point"]["sha"] != world.x[at] else []
    print(f"  18 walks with builds that are fast or slow for a whole session: right {named - len(wrong)}, wrong {len(wrong)}")
    check("builds that are fast or slow for a whole session: never a wrong commit named", not wrong, str(wrong))
    order, false = judge.turns(["A", "B"], 2), 0
    for _ in range(1000):  # as Walk.pair asks: up to three sessions, their differences taken together
        fits = []
        for _ in range(walk.REPEATS):
            fits.append(judge.fit([(a, math.exp(rng.gauss(0, 0.03) + 0.002 * n)) for n, a in enumerate(order)]).pool([(f.s2, f.df) for f in fits]))
            word = judge.returned(judge.Together(fits), "A", "B", 0.1)[0]
            if word != "unclear":
                break
        false += word == "back"
    print(f"  two equal builds, asked 1000 times: {false} read as slower")
    check("noise: two equal builds are read as slower in about 1 % of the cases at most", false <= 18)


def test_judge():
    order = judge.turns(["A", "B", "C"], 2)
    late = ["A", "B", "B", "A", "A", "B", "C", "C", "C"]
    check("in turns: every pair of a session made by turns(); not a build launched after the others, nor one launched once",
          all(judge.in_turns(order, x, y) for x, y in (("A", "B"), ("A", "C"), ("B", "C"))) and judge.in_turns(late, "A", "B")
          and not judge.in_turns(late, "A", "C") and not judge.in_turns(["A", "B", "A"], "A", "B"))
    word = {x: judge.returned(judge.fit([(a, {"A": 100, "B": b}[a] * (1 + e * (-1) ** (n // 2))) for n, a in enumerate(judge.turns(["A", "B"], 2))]), "A", "B", 0.36)[0]
            for x, b, e in (("same", 100, 0.002), ("five", 95, 0.025), ("faster", 130, 0.01), ("alert", 70, 0.02))}
    check("does the drop come back: gone, smaller than the alert, faster, back", word == {"same": "gone", "five": "smaller", "faster": "gone", "alert": "back"}, str(word))
    check("t quantiles", abs(judge.t_quantile(0.99, 8) - 3.3554) < 1e-3 and abs(judge.t_quantile(0.95, 3) - 3.1824) < 1e-3)
    order = judge.turns(["A", "B", "C"], 2)
    check("turns: each build equally often, each pair in turns", all(order.count(a) == 4 for a in "ABC")
          and all(judge.in_turns(order, a, b) for a, b in ("AB", "BC", "AC")), str(order))
    rng = random.Random(3)
    fits = [judge.fit([(a, {"A": 100, "B": 95}[a] * unit * math.exp(rng.gauss(0, 0.03))) for a in judge.turns(["A", "B"], 2)]) for unit in (1, 3)]
    d, m = judge.Together(fits).diff("A", "B")
    check("two sessions of one question: the differences are averaged, the speeds never meet", m < min(f.diff("A", "B")[1] for f in fits)
          and abs(d - 0.05) < 0.03, f"{d} {m}")
    f = judge.fit([(a, {"A": 100, "B": 80}[a] * math.exp(0.05 * n)) for n, a in enumerate(judge.turns(["A", "B"], 2))])
    check("a straight drift does not move the difference", abs(judge.pct(f.diff("A", "B")[0]) + 20) < 0.01)


def script(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o755)


def test_unit(root):
    """android/ddp/turns_unit.sh with a folder in the phone's place."""
    dev, stubs, freq = (os.path.join(root, n) for n in ("dev", "stubs", "cpufreq/policy0"))
    os.makedirs(stubs)
    os.makedirs(freq)
    for name in ("scaling_max_freq", "cpuinfo_max_freq"):
        script(os.path.join(freq, name), "1000\n")
    for name in ("getprop", "dumpsys"):
        script(os.path.join(stubs, name), "#!/bin/sh\necho Fake\n")
    for a, speed in (("v1", 100), ("own-x", 80)):
        os.makedirs(os.path.join(dev, a))
        script(os.path.join(dev, a, builds.TOOL), f"""#!/bin/sh
M=${{1#--model_path=}}
if [ -f "$M.cache" ]; then echo "XNNPack weight cache loaded from x"
else echo "XNNPack weight cache: written to x"; echo c > "$M.cache"; fi
echo "BenchmarkInfo:"; echo "  Prefill Turn 1: Processed 7 tokens in 1s"; echo "    Prefill Speed: {speed}.0 tokens/sec"
""")
    model = os.path.join(root, "m.litertlm")
    script(model, "model")

    def unit(out, *more):
        argv = ["sh", routes.WRAPPER, f"--output_dir={out}", f"--root={dev}", f"--model={model}", "--cool=0", "--timeout=20", *more,
                "--command=@DIR@/litert_lm_advanced_main --model_path=@MODEL@ --backend=cpu"]
        env = dict(os.environ, PATH=stubs + os.pathsep + os.environ["PATH"], CPUFREQ_DIR=os.path.dirname(freq))
        return subprocess.run(argv, env=env).returncode
    order = judge.turns(["v1", "own-x"], 1)
    legs = "--legs=" + ",".join(routes.legs_of(order))
    out = os.path.join(root, "unit-out")
    check("unit: exit 0", unit(out, legs) == 0)
    s, = launches.turn_sessions(out, "cpu")
    got = launches.measured(s)
    check("unit: the launches in turns, each with its own number and its caches loaded", [x["arm"] for x in got] == order
          and [launches.value(x, "prefill", 1) for x in got] == [100.0 if a == "v1" else 80.0 for a in order]
          and {x["state"]["cache"] for x in got} == {"loaded"} and [x["kind"] for x in s["launches"][:2]] == ["w", "w"],
          str(s["launches"][:3]))
    out = os.path.join(root, "unit-fresh")
    unit(out, "--fresh=1", legs)
    check("unit --fresh=1: the caches are built in every launch",
          {x["state"]["cache"] for x in launches.measured(launches.turn_sessions(out, "cpu")[0])} == {"built"})
    with open(model, encoding="utf-8") as fh:
        check("unit: the model itself is never removed", fh.read() == "model")
    out = os.path.join(root, "unit-bad")
    code = unit(out, "--legs=m:v1", "--what=1")
    with open(os.path.join(out, "progress.txt"), encoding="utf-8") as fh:
        check("unit: a wrong argument starts nothing and is said", code == 0 and "not started" in fh.read()
              and not launches.turn_sessions(out, "cpu"))


class FakeRow(routes.Row):
    def __init__(self, model, prompt):
        self.job = {"binname": builds.TOOL, "modelDevice": model, "mask": "", "estimate": {"elapsedSeconds": 1}, "push": [],
                    "command": f"./{builds.TOOL} --backend=cpu --model_path={model} --input_prompt_file={prompt}"}
        self.entry, self.cool = {"cpucapWait": 0}, 0


class FakeJob:
    """The parts of scripts/dashboard_job.py the attached phone's route uses."""
    Busy, NotReady = type("Busy", (Exception,), {}), type("NotReady", (Exception,), {})
    holds, held, no_hold = [], False, False
    at_release = staticmethod(lambda: None)     # what a test wants to know at the moment the phone goes back

    @staticmethod
    def missing_id(dev):
        return None

    @staticmethod
    def release_deadline(dev, start, override=None):
        return None

    @classmethod
    def check_holds(cls, dev, dry):
        if cls.held:
            raise cls.Busy("held by another job")

    @classmethod
    def hold_acquire(cls, schedule, dev):
        if cls.no_hold:
            return None
        cls.holds.append("taken")
        return "h"

    @classmethod
    def hold_release(cls, h):
        cls.at_release()
        cls.holds.append("released")


def test_fetch():
    """A model file that is not here is downloaded before a session, and the plan is read again: its sha256 is known only then."""
    import run_ddp
    here, asked = [None], []

    def plan(text, device):
        return {"jobs": [{"binname": builds.TOOL, "cell": {"model_id": "a/b", "opts": {"file": "m.litertlm", "revision": "c0"}},
                          "push": [{"kind": "model", "local": here[0], "sha256": here[0] and "f"}]}], "skips": [], "device": {}}

    def download(*what):
        asked.append(what)
        here[0] = "/m"
    row = routes.Row("a row", "x", plan)
    with patch.object(run_ddp, "model_file", download), redirect_stdout(io.StringIO()) as said:
        row.fetch("local")
        row.fetch("sha256")
    check("a model file that is not here is downloaded once, said, and the plan knows it", asked == [("a/b", "m.litertlm", False, "c0")]
          and row.push()[0]["sha256"] == "f" and "a/b m.litertlm is not on this computer" in said.getvalue(), f"{asked} {said.getvalue()}")
    here[0] = None
    with patch.object(run_ddp, "model_file", side_effect=SystemExit("a/b m.litertlm: download failed: no network")), redirect_stdout(io.StringIO()):
        try:
            routes.Row("a row", "x", plan).fetch("sha256")
            check("... a download that fails ends the search with its reason", False)
        except walk.Halt as h:
            check("... a download that fails ends the search with its reason", "no network" in h.words, h.words)


def test_routes(root):
    test_fetch()
    row = FakeRow("/data/local/tmp/llmbench/models/m.litertlm", "/p.txt")
    row.job["push"] = [{"kind": "model", "name": "m", "local": None, "bytes": 1, "sha256": "f", "device": "/m", "object": "o/m"},
                       {"kind": "engine", "name": "old", "object": "o/old"}]
    ddp = routes.Ddp("m1q-36", case(), row, root)
    names = ["v1.0.0", "own-lm-1", "v1.3.0"]
    p = ddp.plan([{"label": a} for a in names], judge.turns(names, 2), True, "t",
                 {a: ("", {builds.TOOL: a, "libx.so": "s"}) for a in names})
    job, = p["jobs"]
    check("ddp: one job on one unit: every build in a folder of its own, the row's model, no other engine", len(job["push"]) == 7
          and {f["device"] for f in job["push"][1:]}
          == {f"{routes.DEVICE_ROOT}/{a}/{f}" for a in names for f in (builds.TOOL, "libx.so")}, str(job["push"]))
    check("ddp: the command comes last and names no build", job["args"][-1] == f"--command=@DIR@/{builds.TOOL} --backend=cpu "
          "--model_path=@MODEL@ --input_prompt_file=/p.txt" and "--fresh=1" in job["args"] and p["launches"] == 15, str(job["args"]))
    body = ddp.d.request_body("t", p["jobs"], "gs://b")["sessionConfig"]["jobConfigs"][0]
    check("ddp: the request is the runner's own form", body["action"]["androidNativeBinary"]["args"] == job["args"])

    def halts(what):
        try:
            what()
        except walk.Halt as h:
            return h
        return None
    row.job["estimate"]["elapsedSeconds"] = 900
    h = halts(lambda: ddp.plan([{"label": a} for a in names], judge.turns(names, 2), True, "t", {a: ("", {}) for a in names}))
    check("ddp: a session longer than a job may take is not started", h and h.key == "route" and "a job may take" in h.words)
    row.job["estimate"]["elapsedSeconds"] = 1
    row.job["estimate"]["elapsedSeconds"], row.cool = 22, 300  # a row that asks for five minutes of rest after each launch
    fits = [ddp.rounds(3, asked, None) for asked in (2, 6)]
    def too_long(rounds):
        return halts(lambda: ddp.plan([{"label": a} for a in names], judge.turns(names, rounds), True, "t", {a: ("", {}) for a in names}))
    check("ddp: a repeat gets as many rounds as one job can hold", fits == [2, 4] and ddp.rounds(2, 6, None) == 6
          and not too_long(fits[1]) and too_long(5), str(fits))
    row.job["estimate"]["elapsedSeconds"], row.cool = 1, 0
    # a session that was started is paid for: a walk that broke off takes it up again and starts no second one
    engines = []
    for a in ("v1", "own-x"):
        d = os.path.join(root, "dev", a)
        script(os.path.join(d, "SHA256SUMS"), f"{builds.sha256_file(os.path.join(d, builds.TOOL))}  {builds.TOOL}\n")
        engines.append({"label": a, "folder": d})
    started, uploads, out = [], [], os.path.join(root, "walk", "sessions", "02")

    def run_session(s, folder, args, operation=None):
        started.append(operation)
        if operation is None:
            ddp.d.store(os.path.join(folder, "ddp", "operation-create-1.json"), {"name": "projects/p-one/operations/7"}, args)
            raise SystemExit("the connection dropped")
        shutil.copytree(os.path.join(root, "unit-out"), os.path.join(folder, "pulled"))
    ddp.project, ddp.bucket = "p-one", "gs://p-one-files"
    with patch.object(ddp.d, "run_session", run_session), patch.object(ddp.d, "ensure_uploaded", lambda *a: uploads.append(1)):
        first = halts(lambda: ddp.sessions("q", engines, judge.turns(["v1", "own-x"], 1), False, 0, out))
        ddp.max_dollars = 0.01      # what is started is paid for: taking it up costs nothing more
        second = halts(lambda: ddp.sessions("q", engines, judge.turns(["v1", "own-x"], 1), False, 0, out))
        after = halts(lambda: ddp.sessions("the next one", engines, judge.turns(["v1", "own-x"], 1), False, 0, os.path.join(root, "walk", "sessions", "09")))
    whole = ddp.worst({"executionTimeout": 6 * 11 + routes.START_S + 600})
    following = ddp.worst({"executionTimeout": ddp.longest(6, ddp.leg(os.path.join(root, "walk", "sessions", "09")))})  # by the launches of the first
    check("ddp: a session of which no report tells the minutes counts with the most it can cost, and one that passes the limit is not started",
          after and after.key == "dollars" and f"{whole:.2f} dollars spent, and the next session can take it to {whole + following:.2f}, past the limit of 0.01 " in after.words
          and after.words.endswith("The next question is: the next one")
          and not os.path.exists(os.path.join(root, "walk", "sessions", "09")), str(after and after.words))
    ddp.max_dollars = routes.MAX_DOLLARS
    check("ddp: a started session is taken up again, never paid for twice", first and not second and started == [None, "projects/p-one/operations/7"]
          and len(uploads) == 1, str(started))
    kept = "".join(open(os.path.join(out, "ddp", f), encoding="utf-8").read() for f in ("request-1.json", "operation-create-1.json"))
    check("ddp: what is stored of a session names neither the project nor the bucket", "p-one" not in kept and "$PROJECT" in kept and "$BUCKET" in kept)
    beside = os.path.join(root, "none", "01")
    os.makedirs(os.path.join(root, "clock", "01"))
    for n in (1, 2, 3):
        script(os.path.join(root, "clock", "01", f"{n:02d}-m-v1.txt"), f"LEG {n} m v1 {1790000000 + 20 * n}\nEXIT 0\nBenchmarkInfo:\n")
    row.job["estimate"]["elapsedSeconds"] = 600
    check("ddp: after a first session the next is planned with the time its launches took", ddp.leg(beside) == 610
          and ddp.leg(os.path.join(root, "clock", "02")) == 35, f"{ddp.leg(beside)} {ddp.leg(os.path.join(root, 'clock', '02'))}")
    row.job["estimate"]["elapsedSeconds"] = 1
    # one that the service ended in an error has nothing to take up: the next start asks for a new one, each start for one
    answers, posts, gone = [], [], os.path.join(root, "walk", "sessions", "03")

    def errors(s, folder, args, operation=None):
        if operation is None:
            posts.append(1)
            ddp.d.write_json(os.path.join(folder, "ddp", "operation-create-1.json"), {"name": f"operations/{len(posts)}"})
        answer = answers.pop(0)
        ddp.d.write_json(os.path.join(folder, "ddp", "operation-1.json"), answer)
        if answer.get("error"):
            raise SystemExit(f"session 1: operation error {answer['error']}")
        shutil.copytree(os.path.join(root, "unit-out"), os.path.join(folder, "pulled"))
    failed = {"name": "o", "done": True, "error": {"code": 14, "message": "no unit is free"}}
    with patch.object(ddp.d, "run_session", errors), patch.object(ddp.d, "ensure_uploaded", lambda *a: None):
        answers += [failed, failed, {"error": {"code": 401}}, {"name": "o", "done": True}]
        got = [halts(lambda: ddp.sessions("q", engines, judge.turns(["v1", "own-x"], 1), False, 0, gone)) for _ in range(4)]
    check("ddp: a session the service ended in an error is followed by a new one at the next start, one a start", len(posts) == 3
          and [bool(h and "the same command asks for a new session" in h.words) for h in got] == [True, True, False, False]
          and got[2] and not got[3], f"{len(posts)} {[h and h.words for h in got]}")
    check("ddp: ... and what it left stays beside", sorted(os.listdir(gone)) == ["ddp", "ddp-error-1", "ddp-error-2", "pulled"], str(sorted(os.listdir(gone))))
    records = os.path.join(root, "bench", "results", "raw", "c", "app-path-android")
    os.makedirs(records)
    for n, (version, seconds) in enumerate((("v1.0.0", 14.2), ("v1.3.0", 22.4), ("v0.9.0", 300))):
        ddp.d.write_json(os.path.join(records, f"stem_{n}.json"), {"engineVersion": version, "conditions": {"elapsedSeconds": seconds},
                                                                  "device": {"modelIdentifier": "Phone X"}})
    job = {"cell": {"runtime": "litert-lm", "model_id": "test/Model-1B", "task": "t", "opts": {"backend": "cpu", "file": "m"}}, "stem": "stem",
           "expectSeconds": [7.5, 9.0]}
    with patch.object(ddp.d, "ROOT", os.path.join(root, "bench")), \
         patch.object(eb.DdpRoute, "plan", lambda *_a, **_k: {"jobs": [dict(job, estimate={"elapsedSeconds": 600})], "device": {"identifier": "Phone X"}}):
        read = [eb.ddp_plan(argparse.Namespace(job_timeout=1, session_timeout=1, project=None, bucket=None, endpoint=None), v)(ROW, "m1q-36")
                ["jobs"][0]["estimate"] for v in (["v1.0.0", "v1.3.0"], ["v7.0.0"])]
        job["stem"] = "never ran here"
        read.append(eb.ddp_plan(argparse.Namespace(job_timeout=1, session_timeout=1, project=None, bucket=None, endpoint=None), ["v1.0.0"])(ROW, "m1q-36")
                    ["jobs"][0]["estimate"])
    check("ddp: a launch is planned with what the row took at these versions, else at any version, else what the phone's speeds give, "
          "and a record of one pass counts twice where the row makes two", [r["elapsedSeconds"] for r in read] == [44.8, 600, 16.5]
          and "v1.0.0 or v1.3.0" in read[0]["basis"], str(read))
    real = eb.ddp_plan(argparse.Namespace(job_timeout=1800, session_timeout=3600, project=None, bucket=None, endpoint=None), ["v0.0.0"])(
        "android litert-lm litert-community/Qwen3-0.6B native-benchmark-1024x256 backend=cpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        " context-tokens=2048 runs=1", "m1q-36")["jobs"][0]
    check("ddp: a row of the lists goes through run_ddp's own plan", real["estimate"]["elapsedSeconds"] > 1 and real["estimate"]["basis"], str(real["estimate"]))
    at = [{"arm": a, "kind": "m", "passes": [{"generatedTokenCount": 64}], "state": {"kernels": "x", "ceiling": [c]}} for a, c in (("A", 4700), ("B", 3400), ("A", 4700), ("B", 3400))]
    said = launches.remarks({"launches": at}, ["A", "B"], 1)
    check("a CPU clock ceiling that differs between the builds is said", len(said) == 1 and "4700" in said[0] and "3400" in said[0]
          and not launches.remarks({"launches": at[::2]}, ["A", "B"], 1), str(said))

    # the attached phone: adb played by the shell, the phone by a folder
    fake = os.path.join(root, "adb-bin")
    os.makedirs(fake)
    script(os.path.join(fake, "adb"), f"""#!/bin/bash
cd {root}; shift 2
case "$1" in shell) shift; exec sh -c "$*" ;; push) cp "$2" "$3" ;; pull) cp -r "$2" "$3" ;; esac
""")
    saved = routes.DEVICE_ROOT, routes.DEVICE_OUT, time.sleep, dict(os.environ)
    routes.DEVICE_ROOT, routes.DEVICE_OUT = os.path.join(root, "phone", "turns"), os.path.join(root, "phone", "out")
    os.environ.update(PATH=os.pathsep.join([fake, os.path.join(root, "stubs"), os.environ["PATH"]]), CPUFREQ_DIR=os.path.join(root, "cpufreq"))
    time.sleep = lambda s, real=time.sleep: real(min(s, 0.5))
    adb = object.__new__(routes.Adb)
    adb.j, adb.key, adb.case, adb.dev, adb.schedule, adb.release_by, adb.name = FakeJob, "x", case(), {"serial": "S"}, {}, None, "adb:x"
    adb.row, adb.bin_dir = FakeRow(os.path.join(root, "m.litertlm"), "/p.txt"), root
    sets = []
    for a in ("v1", "own-x"):
        d = os.path.join(root, "dev", a)
        script(os.path.join(d, "SHA256SUMS"), f"{builds.sha256_file(os.path.join(d, builds.TOOL))}  {builds.TOOL}\n")
        sets.append({"label": a, "folder": d})
    order = judge.turns(["v1", "own-x"], 1)
    said = report.takes(case(), adb, argparse.Namespace(turns=2))       # 11 s a launch here, 2 of them write the caches
    check("adb: what a session takes is said: the launches, the minutes, and that it takes the phone", "v1.0.0 and v1.3.0 in turns: 10 launches, about 7 minutes. It takes the phone x:" in said
          and "Ctrl-C stops the session and gives the phone back" in said, said)
    try:
        s, = adb.sessions("q", sets, order, False, 0, os.path.join(root, "adb-out"))
        check("adb: hold taken and given back, the launches came back in turns, nothing of ours stays on the phone",
              FakeJob.holds == ["taken", "released"] and [x["arm"] for x in launches.measured(s)] == order
              and not os.path.exists(routes.DEVICE_ROOT) and not os.path.exists(routes.DEVICE_OUT), str(FakeJob.holds))
        FakeJob.held = True
        try:
            adb.sessions("q", sets, order, False, 0, os.path.join(root, "adb-busy"))
            check("adb: a held phone is left alone", False)
        except walk.Halt as h:
            check("adb: a held phone is left alone", "held by another" in h.words and len(FakeJob.holds) == 2)
        FakeJob.held = False
        # a computer without a hold program: the lock of every other command on this phone, free again afterwards
        os.environ["BENCH_LOCK_DIR"] = root
        lock, taken = os.path.join(root, "edge-llm-bench-android-S.lock"), []
        FakeJob.no_hold, sessions = True, len(FakeJob.holds)
        with open(lock, "w") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            try:
                adb.sessions("q", sets, order, False, 0, os.path.join(root, "adb-locked"))
                check("adb, no hold program: a phone another command drives is left alone", False)
            except walk.Halt as h:
                check("adb, no hold program: a phone another command drives is left alone", "another driver is on phone x" in h.words, h.words)
        s, = adb.sessions("q", sets, order, False, 0, os.path.join(root, "adb-no-hold"))
        with open(lock, "w") as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                taken.append("free")
            except OSError:
                pass
        check("adb, no hold program: the launches run under the lock, and it is free afterwards",
              [x["arm"] for x in launches.measured(s)] == order and taken == ["free"] and len(FakeJob.holds) == sessions, f"{taken} {FakeJob.holds}")
        FakeJob.no_hold = False
        test_phone_goes_back(root, adb, sets, order)
    finally:
        routes.DEVICE_ROOT, routes.DEVICE_OUT, time.sleep = saved[:3]
        os.environ.clear()
        os.environ.update(saved[3])


def test_phone_goes_back(root, adb, sets, order):
    """The attached phone is given back only when nothing of the session runs on it any more."""
    on_phone, silent = os.path.join(root, "phone") + os.sep, os.path.join(root, "silent")
    token, progress, sleep = os.path.join(routes.DEVICE_OUT, "token"), os.path.join(routes.DEVICE_OUT, "progress.txt"), time.sleep
    answered = subprocess.run

    def ask_phone(argv, **kw):
        """A question that the phone leaves open is over at once, as after its whole time; every other one gets its answer, however
        busy this computer is. slow = the next question for the progress is left open; deaf = the next one what runs; silent = all."""
        if argv[0] == "adb":
            assert 0 < kw["timeout"] <= 1800, argv
            for name, what in (("silent", ""), ("slow", "progress.txt"), ("deaf", "ps -A")):
                if what in argv[-1] and os.path.exists(os.path.join(root, name)):
                    if name != "silent":
                        os.remove(os.path.join(root, name))
                    raise subprocess.TimeoutExpired(argv, kw["timeout"])
        return answered(argv, **kw)

    def working():
        said = subprocess.run(["ps", "-A", "-o", "pid,args"], capture_output=True, text=True).stdout
        return [x.strip() for x in said.splitlines() if on_phone in x]

    def launched():
        return os.path.isfile(progress) and " launch 1 " in open(progress, encoding="utf-8").read()

    def session(name, on_sleep=None, keep=False, **patches):
        """-> (what came of it, what ran on the phone when it went back, what was printed)."""
        seen, said = [], io.StringIO()
        # the rest after a launch: the time in which nobody sees an engine on the phone. Long where the session is ended in it.
        adb.row.cool = 30 if on_sleep else 2
        FakeJob.holds.clear()
        FakeJob.at_release = staticmethod(lambda: seen.append(working()))

        def nap(seconds):
            if on_sleep and seconds >= 1:       # subprocess sleeps too, for parts of a second, while it waits for adb
                on_sleep()
            sleep(seconds)
        with patch.object(time, "sleep", nap), patch.object(subprocess, "run", ask_phone), \
                patch.multiple(routes, **{"START_S": routes.START_S, **patches}), redirect_stdout(said):
            try:
                got = adb.sessions("q", sets, order, False, 0, os.path.join(root, name))
            except (KeyboardInterrupt, SystemExit, walk.Halt, subprocess.TimeoutExpired) as exc:
                got = exc
        FakeJob.at_release = staticmethod(lambda: None)
        for _ in range(600):    # nothing is carried into the next case
            for x in working():
                subprocess.run(["kill", "-9", x.split()[0]], stderr=subprocess.DEVNULL)
            if not working():
                break
            sleep(0.1)
        if os.path.isfile(progress) and not keep:
            os.remove(progress)
        return got, seen, said.getvalue()

    def whole(got):
        return isinstance(got, list) and [x["arm"] for x in launches.measured(got[0])] == order

    script(os.path.join(root, "slow"), "")
    got, seen, _ = session("adb-slow")
    check("adb: one answer that is late ends nothing: the session comes back whole", whole(got) and seen == [[]] and not os.path.exists(os.path.join(root, "slow")),
          f"{got!r} {seen}")

    pressed = []

    def ctrl_c():
        if launched() and not pressed:
            pressed.append(1)
            raise KeyboardInterrupt
    got, seen, said = session("adb-ctrl-c", ctrl_c)
    check("adb: Ctrl-C between two launches stops the script on the phone before the phone goes back", isinstance(got, KeyboardInterrupt)
          and seen == [[]] and FakeJob.holds == ["taken", "released"] and "stopping" in said, f"{got!r} {seen} {said}")
    check("adb: a session that was stopped is not taken for one that still runs", not os.path.exists(token))
    got, seen, _ = session("adb-after")
    check("adb: the next search measures it again from the start", whole(got) and seen == [[]], f"{got!r} {seen}")

    got, seen, _ = session("adb-late", START_S=-10 ** 6)
    check("adb: a session over its time is stopped before the phone goes back", isinstance(got, walk.Halt) and got.key == "timeout" and seen == [[]], f"{got!r} {seen}")

    naps = []

    def silence():
        """The phone stops answering just when the search is ended, and answers again a while later."""
        if not naps and launched():
            script(silent, "")
            naps.append(list(FakeJob.holds))
            raise KeyboardInterrupt
        if naps:
            naps.append(list(FakeJob.holds))
            if len(naps) == 4:
                os.remove(silent)
    got, seen, said = session("adb-silent", silence)
    check("adb: a phone that does not answer stays held, which is said, until its script is stopped", seen == [[]] and len(naps) >= 4
          and all(h == ["taken"] for h in naps) and FakeJob.holds == ["taken", "released"] and "stays held" in said, f"{naps} {seen} {said}")

    def gone():
        if not os.path.exists(silent) and launched():
            script(silent, "")
            raise KeyboardInterrupt
    with patch.object(adb, "own_end", lambda *_: time.time() + 4, create=True):
        t0 = time.time()
        got, seen, said = session("adb-gone", gone)
    os.remove(silent)
    check("adb: a phone that never answers again is held until its script has ended by itself", FakeJob.holds == ["taken", "released"]
          and time.time() - t0 > 4 and "never answered" in said, f"{got!r} {FakeJob.holds} {time.time() - t0:.1f} {said}")

    # a search that was killed hard: its hold is gone, its script measures on
    left = subprocess.Popen(["sh", os.path.join(root, "phone", "out", "turns_unit.sh"), f"--output_dir={routes.DEVICE_OUT}", f"--root={routes.DEVICE_ROOT}",
                             f"--model={adb.row.job['modelDevice']}", "--cool=60", "--legs=" + ",".join(["m:v1"] * 9), "--command=@DIR@/x @MODEL@"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    script(os.path.join(root, "deaf"), "")      # and the first question whether one runs gets no answer: that is not a no
    got, seen, said = session("adb-orphan")
    check("adb: the script of a search that was killed is stopped before its files are deleted", whole(got) and left.wait(timeout=60) != 0 and "stopping" in said
          and not os.path.exists(os.path.join(root, "deaf")), f"{got!r} {said}")

    ask = adb.adb
    for when, number in (("while it is asked whether such a script runs", 1), ("while it is being stopped", 2)):
        left = subprocess.Popen(["sh", "-c", "trap '' TERM; while :; do sleep 1; done", os.path.join(routes.DEVICE_OUT, "turns_unit.sh")])
        naps.clear()

        def ctrl_c_then(*argv, **kw):
            if "ps -A" in argv[-1]:
                naps.append(1)
                if len(naps) == number:
                    raise KeyboardInterrupt
            return ask(*argv, **kw)
        with patch.object(adb, "adb", ctrl_c_then):
            got, seen, said = session(f"adb-orphan-{number}")
        check(f"adb: Ctrl-C {when}: it is stopped all the same, then the phone goes back", isinstance(got, KeyboardInterrupt)
              and seen == [[]] and left.wait(timeout=60) != 0, f"{got!r} {seen} {said}")

    # a session of this search waits on the phone, and the cable is loose at the first question of the next start
    def without(word, calls):
        def answer(*argv, **kw):
            calls.append(" ".join(argv))
            if word in calls[-1]:
                raise walk.Halt("route", "device not found")
            return ask(*argv, **kw)
        return patch.object(adb, "adb", answer)
    calls = []
    with without("pull", []):
        first = session("adb-own", keep=True)[0]
    with without("/token 2>", []):
        second = session("adb-own", keep=True)[0]
    with without("no such word", calls):
        third, seen, said = session("adb-own")
    check("adb: a loose cable at the first question loses no session that waits on the phone", isinstance(first, walk.Halt) and isinstance(second, walk.Halt)
          and whole(third) and not any("nohup" in c for c in calls), f"{first!r} {second!r} {third!r} {seen} {said}")

    def term():
        if launched() and len(pressed) == 1:
            pressed.append(1)
            os.kill(os.getpid(), signal.SIGTERM)
    was = signal.getsignal(signal.SIGTERM)
    got, seen, said = session("adb-term", term)
    check("adb: a search that is told to end (TERM) stops the script on the phone first", isinstance(got, SystemExit) and seen == [[]]
          and signal.getsignal(signal.SIGTERM) == was, f"{got!r} {seen} {said}")


def test_build_folder(root):
    """android/scripts/build_litert_lm_step.sh itself, up to its first download: whose folder it cleans."""
    work, ndk, home = (os.path.join(root, n) for n in ("bw", "ndk", "theirs"))
    store, src = os.path.join(work, "libs", "litert_lm.git"), os.path.join(work, "src")
    for d in (home, ndk, os.path.join(root, "nolfs")):
        os.makedirs(d)
    script(os.path.join(ndk, "source.properties"), "Pkg.Revision = 29.0.1\n")
    script(os.path.join(root, "nolfs", "git-lfs"), "#!/bin/sh\nexit 1\n")     # the build ends here, before any network
    # a git from before 2.31 (Ubuntu 20.04 has 2.25) takes --path-format for a word of no meaning and prints it back
    script(os.path.join(root, "nolfs", "git"), f"""#!/bin/bash
a=(); for x in "$@"; do case "$x" in --path-format=*) x=--not-an-option;; esac; a+=("$x"); done
exec {shutil.which("git")} "${{a[@]}}"
""")
    git(home, "init", "-q")
    script(os.path.join(home, "a.txt"), "one\n")
    git(home, "add", "a.txt")
    git(home, "commit", "-q", "-m", "one")
    sha = git(home, "rev-parse", "HEAD")
    subprocess.run(["git", "clone", "-q", "--bare", home, store], check=True)
    subprocess.run(["git", "clone", "-q", home, src], check=True)
    script(os.path.join(src, "a.txt"), "a day of work\n")
    script(os.path.join(src, "new.txt"), "more of it\n")

    def step():
        r = subprocess.run(["bash", builds.STEP_SCRIPT, "--work", work, "--ndk", ndk, "--label", "own-1", "--ref", sha], capture_output=True, text=True,
                           env=dict(os.environ, PATH=os.path.join(root, "nolfs") + os.pathsep + os.environ["PATH"]))
        return r.returncode, r.stderr
    code, said = step()
    with open(os.path.join(src, "a.txt"), encoding="utf-8") as fh:
        check("build: a clone of somebody's in the work folder is refused by name and keeps every change", code == 2 and src in said
              and fh.read() == "a day of work\n" and os.path.isfile(os.path.join(src, "new.txt")), f"{code} {said}")
    os.rename(src, src + "-moved")
    first = step()[0]
    script(os.path.join(src, "a.txt"), "left by a build\n")
    second = step()[0]
    with open(os.path.join(src, "a.txt"), encoding="utf-8") as fh:
        check("build: the folder this script made is used again and cleaned, with an old git too", first == second == 1 and fh.read() == "one\n", f"{first} {second}")


def published(root, label, text):
    """A build in <root>/their bin and as a published archive -> (its sha256, the index row, the folder of the builds)."""
    bins, dl = os.path.join(root, "their bin"), os.path.join(root, "dl", f"android-{label}")
    folder = os.path.join(bins, label)
    os.makedirs(folder)
    os.makedirs(dl)
    script(os.path.join(folder, builds.TOOL), text)
    sha = builds.sha256_file(os.path.join(folder, builds.TOOL))
    script(os.path.join(folder, "SHA256SUMS"), f"{sha}  {builds.TOOL}\n")
    tar = os.path.join(dl, f"{label}.tar.gz")
    with tarfile.open(tar, "w:gz") as t:
        t.add(folder, arcname=label)
    return sha, {"tag": f"android-{label}", "archives": [{"name": f"{label}.tar.gz", "sha256": builds.sha256_file(tar), "bytes": os.path.getsize(tar)}]}, bins


def wrong_folder(world, root):
    """A registry whose folder of v1.2.0 holds other bytes than android/engine-pins.json names."""
    reg = world.registry(root)
    want, row, bins = published(root, "v1.2.0", "the pinned build")
    reg.pins["v1.2.0"][f"{builds.TOOL}_sha256"] = want
    reg.index = {"latest": {"android-arm64": {"v1.2.0": {"standard": {"tag": row["tag"], "archives": ["v1.2.0.tar.gz"]}}}}, "releases": [row]}
    tool = os.path.join(bins, "v1.2.0", builds.TOOL)
    script(tool, "another build of it")
    reg.folders = [bins]
    return reg, tool, want, builds.sha256_file(tool)


def test_wrong_folder(world, root):
    """A person must see which folder, which build is in it, which one was expected, and what to do; the way named has to work."""
    root = os.path.join(root, "wrong")
    os.makedirs(root)
    reg, tool, want, have = wrong_folder(world, root)

    def said():
        try:
            return str(reg.facts("v1.2.0"))
        except builds.BuildError as exc:
            return str(exc)
    words = said()
    check("build: a folder that is not the pinned build: the folder, the version, what it holds, what was expected", os.path.dirname(tool) in words
          and "v1.2.0" in words and have[:12] in words and want[:12] in words, words)
    reg.pins["v1.2.0-1209"] = {f"{builds.TOOL}_sha256": have}
    check("... and which build that is, when it is a known one", "v1.2.0-1209" in said(), said())
    m = re.search(r" with BENCH_ANDROID_BIN_DIR=(\S+) in front", words)
    own = os.path.join(root, "own")
    with patch.object(builds, "DOWNLOAD", os.path.join(root, "dl")), patch.object(builds.urllib.request, "urlopen", lambda url, timeout=0: open(url, "rb")):
        fresh = builds.Registry([own], *(os.path.join(root, n) for n in ("pins.json", "index.json", "facts.tsv")))
        fresh.pins, fresh.index = reg.pins, reg.index
        folder, files = routes.engine_files(fresh.facts("v1.2.0"), own)
    check("... the way out that it names: with a folder of its own the pinned build is fetched, checked and used", m and m.group(1).startswith("~/.cache/")
          and files == {builds.TOOL: want} and fresh.facts("v1.2.0")["folder"] == folder == os.path.join(own, "v1.2.0"), f"{m} {files} {folder}")
    with open(tool, encoding="utf-8") as fh:
        check("... and the folder that others may measure from is as it was", fh.read() == "another build of it")
    reg.index = {}
    check("... no published archive: it does not promise to fetch one", "no published archive" in said() and "is fetched" not in said(), said())
    pairs = [(a["label"], b["label"]) for a, b, _ in builds.same_source_pairs(world.registry(root), "cpu")]
    reg.known = {}
    try:
        got = builds.same_source_pairs(reg, "cpu", ("v1.0.0", "v1.3.0"))
    except builds.BuildError as exc:
        got = str(exc)
    check("a wrong folder of a version that nobody measures makes no pair and stops nothing", got == [] and pairs == [], f"{got} {pairs}")


def test_host(root):
    """The build host with a script in the place of the build script."""
    step = os.path.join(root, "step.sh")
    script(step, f"""A="$*"
while [ $# -gt 0 ]; do case "$1" in --work) W=$2;; --label) L=$2;; esac; shift; done
echo "$A" >> "$W/calls"; sleep 1
case "$L" in *without*) exit 3;; esac
[ -e "$W/theirs" ] && {{ echo "ERROR: $W/src is not ours"; exit 2; }}
mkdir -p "$W/builds/$L"; cd "$W/builds/$L"
echo x > {builds.TOOL}; echo y > libA.so; sha256sum {builds.TOOL} libA.so > SHA256SUMS; echo ndk=r > BUILD_INFO
""")
    saved, builds.STEP_SCRIPT, own, builds.clang_of = builds.STEP_SCRIPT, step, builds.clang_of, lambda p: "21.0.0"
    work = os.path.join(root, "host")
    try:
        host = routes.Host(builds.LinuxBuilder(None, work, "/ndk", 4), os.path.join(root, "own"), poll=0.2, say=lambda *_: None)
        s = builds.spec("1" * 40, {"XNNPACK": "2" * 40, "KleidiAI": "3" * 40})
        host.linux.start(s)
        got = host.make(s)
        with open(os.path.join(work, "calls"), encoding="utf-8") as fh:
            calls = fh.read().splitlines()
        check("host: a build asked for twice runs once, and is copied here and checked", got["result"] == "built" and len(calls) == 1
              and os.path.isfile(os.path.join(got["folder"], builds.TOOL)) and f"--use XNNPACK={'2' * 40}" in calls[0], str((got, calls)))
        got = host.make(builds.spec("1" * 40, {"XNNPACK": "2" * 40}, {"XNNPACK": "4" * 40}))
        check("host: a commit that does not come out cleanly is said", got["result"] == "failed" and "cleanly" in got["why"], str(got))
        all_of = [s, builds.spec("1" * 40), builds.spec("1" * 40, dict(s["use"], KleidiAI="6" * 40)), builds.spec("1" * 40, s["use"], {"XNNPACK": "4" * 40}), builds.spec("1" * 40, gpu="static"),
                  builds.spec("5" * 40)]
        check("host: two builds never share a name", len({builds.label_of(x) for x in all_of}) == 6)

        cut = [0]

        def copy_breaks_off(argv, **kw):
            """The first copy loses the connection after the program, before its library."""
            if argv[0] != "cp" or cut[0]:
                return subprocess.run(argv, **kw)
            cut[0] += 1
            for name in ("SHA256SUMS", "BUILD_INFO", builds.TOOL):
                shutil.copy(os.path.join(argv[2], name), argv[3])
            return subprocess.CompletedProcess(argv, 1, "", "lost connection")

        def said(call):
            try:
                return str(call())
            except builds.BuildError as exc:
                return f"BuildError: {exc}"
        host.linux.runner, b = copy_breaks_off, builds.spec("b" * 40)
        first = said(lambda: host.make(b))
        host.linux.runner = subprocess.run
        again = said(lambda: host.make(b))
        check("host: a copy that broke off is no build: it is made again at the next start", first.startswith("BuildError") and "lost connection" in first
              and "'result': 'built'" in again and os.path.isfile(os.path.join(root, "own", builds.label_of(b), "libA.so")), f"{first} | {again}")
        folder = os.path.join(root, "own", builds.label_of(b))
        os.path.exists(os.path.join(folder, "libA.so")) and os.remove(os.path.join(folder, "libA.so"))
        first = said(lambda: host.make(b))
        os.remove(os.path.join(folder, "SHA256SUMS"))
        try:
            again = said(lambda: builds.checked_files(folder))
        except OSError as exc:
            again = repr(exc)
        check("host: a build folder without one of its files is refused by name", all(x.startswith("BuildError") and folder in x for x in (first, again))
              and "libA.so" in first and "SHA256SUMS" in again, f"{first} | {again}")
        script(os.path.join(work, "theirs"), "")
        try:
            refused = str(host.make(builds.spec("e" * 40)))
        except walk.Halt as h:
            refused = f"halt {h.key}: {h.words}"
        os.remove(os.path.join(work, "theirs"))
        check("host: a folder the build script refuses ends the walk with its words, and is no verdict on the commit",
              refused.startswith("halt usage") and "is not ours" in refused and host.make(builds.spec("e" * 40))["result"] == "built", refused)
    finally:
        builds.STEP_SCRIPT, builds.clang_of = saved, own


def test_command(world, root):
    """The command line: an alert's id, a cells line, the dry run, the exit codes."""
    raw, requests = os.path.join(root, "raw"), os.path.join(root, "requests.json")
    entry = {"row": ROW, "cells_file": "t.cells", "line": 1, "good": "v1.0.0", "bad": "v1.3.0", "route": "ddp:m1q-36"}
    with open(requests, "w", encoding="utf-8") as fh:
        json.dump({"requests": [dict(entry, id="2026-01-01-x", metric="prefill_tps", pct=-24.0),
                                dict(entry, id="2026-01-02-mem", metric="mem_peak_mb", pct=-9.0)]}, fh)
    cells = os.path.join(root, "t.cells")
    with open(cells, "w", encoding="utf-8") as fh:
        fh.write("# head\n" + ROW + "  # note\n")
    os.environ["BENCH_RAW_ROOT"] = raw

    def run(*argv, phone=None):
        out = io.StringIO()
        parts = {"registry": world.registry(root), "sources": world.sources, "route": phone, "builder": Maker(world)}
        with redirect_stdout(out):
            code = eb.main([*argv, "--requests", requests], parts=parts)
        return code, out.getvalue()
    slow = {world.x[30]: 0.25}
    os.makedirs(os.path.join(root, "early"))
    reg = wrong_folder(world, os.path.join(root, "early"))[0]
    for more in ([], ["--dry-run"]):
        phone, out = Phone(world, slow, files=True), io.StringIO()
        with redirect_stdout(out):
            code = eb.main(["2026-01-01-x", "--campaign", "early", "--go", *more, "--requests", requests],
                           parts={"registry": reg, "sources": world.sources, "route": phone, "builder": Maker(world)})
        check(f"a release on the way whose folder holds another build: said before the first session{' and in --dry-run' if more else ''}, exit 2", code == 2
              and phone.count == 0 and "BENCH_ANDROID_BIN_DIR=" in out.getvalue(), f"{code} {phone.count} {out.getvalue()[-400:]}")
    code, out = run("2026-01-01-x", "--campaign", "a", "--max-sessions", "30", "--go", phone=Phone(world, slow, files=True))
    with open(os.path.join(raw, "a", "bisect.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    check("an alert's id is enough: versions, row, metric and drop come from it; exit 0", code == 0
          and st["case"]["alert"] == "2026-01-01-x" and abs(judge.pct(st["case"]["drop"]) + 24) < 1e-9
          and st["result"]["point"]["sha"] == world.x[30] and "BISECT_DONE status=commit" in out, out[-300:])
    ends = ["--good", "v1.0.0", "--bad", "v1.3.0"]
    code, out = run(f"{cells}:2", *ends, "--metric", "prefill", "--campaign", "b", phone=Phone(world, {}, files=True, noise=0.005))
    check("<cells file>:<line> with --good and --bad; no drop: exit 8", code == 8 and "there is no drop: " in out, out[-300:])
    code, out = run(f"{cells}:2", *ends, "--metric", "prefill", "--campaign", "b2", phone=Phone(world, {}, files=True))
    check("... launches that spread more: a fall of up to 3.8 % is possible, exit 1", code == 1 and "of up to 3.8 % is possible): too small to decide" in out
          and "--turns 6 with a new --campaign" in out, out[-400:])
    phone = Phone(world, {}, files=True, noise=0.01)
    code, out = run(f"{cells}:2", *ends, "--metric", "prefill", "--campaign", "b2", "--turns", "6", phone=phone)
    code2, out2 = run(f"{cells}:2", *ends, "--metric", "prefill", "--campaign", "b3", "--turns", "6", phone=phone)
    check("... the way out that it names: a new --campaign with --turns 6 measures again and decides; the old campaign only reads", code == 1 and code2 == 8
          and phone.count == 1 and "there is no drop: " in out2, f"{code} {code2} {phone.count} {out2[-300:]}")
    code, out = run(*ends, "--cells", cells, "--row", "2", "--verdict", "speed:prefill<=-5%", "--route", "ddp:m1q-36", "--campaign", "c",
                    "--max-sessions", "1", phone=Phone(world, slow, files=True))
    check("the older form with a speed verdict goes the same way; the session limit: exit 5", code == 5, out[-300:])
    for argv, words in ((["nothing"], "neither"), (["2026-01-02-mem"], "--metric"), ([f"{cells}:2", "--metric", "decode"], "--good and --bad")):
        code, out = run(*argv, phone=Phone(world, slow))
        check(f"usage: {os.path.basename(argv[0])} -> exit 2 with the reason", code == 2 and words in out, out[-300:])
    code, out = run(f"{cells}:2", "--good", "v1.3.0", "--bad", "v1.3.0", "--metric", "prefill", phone=Phone(world, slow))
    check("the same version twice: refused before any session", code == 2 and "no change between them" in out, out[-300:])
    for more in ([], ["--dry-run"]):
        phone, out = Phone(world, slow, files=True), io.StringIO()
        with redirect_stdout(out):
            try:
                code = eb.main([f"{cells}:2", "--good", "a" * 40, "--bad", "b" * 40, "--metric", "prefill", "--go", *more],
                               parts={"registry": world.registry(root), "sources": sources.Sources(), "route": phone, "builder": Maker(world)})
            except sources.Unknown as exc:
                code = f"traceback: {exc}"
        check(f"two commits and no clone to read them from{' (--dry-run)' if more else ''}: the reason, and the option that names the clone", code == (6 if more else 2)
              and phone.count == 0 and "--src" in out.getvalue(), f"{code} {out.getvalue()[-300:]}")
    code, out = run(f"{cells}:2", "--good", "v1.0.0", "--bad", "v9.9.0", "--metric", "prefill", "--dry-run", phone=routes.Nothing("ddp:m1q-36"))
    check("--dry-run names the missing version and how to get it", code == 6 and
          "v9.9.0: no litert-lm entry in android/engine-pins.json (there are " in out and
          "); `git pull` gets the newer ones" in out, f"{code} {out[-300:]}")
    world.tag["v1.3.1"] = world.tag["v1.3.0"]
    for more in ((), ("--dry-run",)):
        code, out = run(f"{cells}:2", "--good", "v1.3.0", "--bad", "v1.3.1", "--metric", "prefill", "--campaign", "g", *more, phone=Phone(world, slow))
        check(f"two versions built from one commit{' (--dry-run)' if more else ''}: refused before any session", code == 2 and "are one source" in out, f"{code} {out[-300:]}")
    del world.tag["v1.3.1"]
    code, out = run("2026-01-01-x", "--campaign", "h", phone=Phone(world, slow, files=True))
    check("an alert that scripts/changed.py has not called: exit 1 before the first build", code == 1 and "not decided yet" in out
          and "BISECT_DONE status=stopped" in out, f"{code} {out[-300:]}")

    def fall(metric, pct, **more):
        side = lambda v: {"value": 1.0, "version": v, "day": "2026-01-02", "sitting": "s", "runs": 4}  # noqa: E731
        return {"device": "X", "device_name": "Phone X", "processor": "CPU", "model": "Model 1B", "task": "long", "runtime": "LiteRT-LM", "metric": metric,
                "direction": "slower", "before": side("v1.0.0"), "now": side("v1.3.0"), "change_pct": pct, "measured": "side by side",
                "cell": {"list": "t.cells", "line": 9, "row": ROW}, **more}
    found = os.path.join(root, "changes.json")

    def changes(cells, still_open=(), schema="bench-changes.v1", **more):
        with open(found, "w", encoding="utf-8") as fh:
            json.dump({"schema": schema, "cells": cells, "open": still_open, **more}, fh)
    other = [fall("prefill_tps", -30.0, runtime="llama.cpp"), fall("decode_tps", 12.0, direction="faster"), fall("mem_peak_mb", -9.0)]
    kept_changes = ([*other, fall("prefill_tps", -24.0), fall("decode_tps", -21.0, measured="on different days")],
                    [fall("prefill_tps", -23.0, direction="lower"), fall("decode_tps", -8.0, direction="lower", cell=None)])
    changes(*kept_changes)
    code, out = run(found, phone=Phone(world, slow))
    check("changes.json with several falls: none is picked, they are listed with their numbers, only the decided one is called slower", code == 2
          and "lists 4 falls" in out and "1. Model 1B, long, prefill, Phone X CPU, v1.0.0 -> v1.3.0: 24.0 % slower" in out and out.count("slower") == 1
          and out.count("lower, not decided yet") == 3 and "llama" not in out.replace(found, ""), f"{code} {out}")
    check("... with the list and the line of each: one row can stand in two lists, for two phones", out.count("(t.cells:9)") == 3
          and out.count("(its row is not named)") == 1, out)
    check("... and what is left out is said", "Not listed" not in out, out)
    changes([*kept_changes[0], fall("mem_peak_mb", 18.5, worse=True)], kept_changes[1])
    code, out = run(found, phone=Phone(world, slow))
    check("... more memory: not in the list, and said so", code == 2 and "lists 4 falls" in out and "Not listed: LiteRT-LM needed more memory in 1 row." in out, out)
    changes([fall("mem_peak_mb", 18.5, worse=True)])
    code, out = run(found, phone=Phone(world, slow))
    check("... more memory only", code == 2 and "fell\nNot listed" in out and "./bench memory" in out, out)
    changes(*kept_changes)
    not_on = ROW + " exclude-on=pixel8a:too-big-for-its-memory"

    def on(route):
        try:
            return eb.for_phone(not_on, *route.split(":"))
        except eb.Stop as h:
            return str(h.args)
    check("a row that one phone does not run is searched on the others, and refused with its reason on that one", on("ddp:m1q-36") == on("adb:s26") == ROW
          and all("pixel8a" in on(r) and "too-big" in on(r) and on(r) != not_on for r in ("ddp:akita-35", "adb:pixel8a")), str([on("ddp:m1q-36"), on("adb:pixel8a")]))
    changes([fall("prefill_tps", -24.0, cell={"list": "t.cells", "line": 9, "row": not_on})])
    code, out = run(found, "--campaign", "not-on", "--max-sessions", "1", phone=Phone(world, slow, files=True))
    check("... from a changes.json too", code == 5 and "the next question is" in out, f"{code} {out[-400:]}")
    changes(*kept_changes)
    for k, more in enumerate((("--metric", "decode"), ("--good", "v1.1.0", "--bad", "v1.2.0"))):
        phone = Phone(world, slow, files=True, billed=True)
        code, out = run(found + ":1", "--campaign", f"pair{k}", *more, phone=phone)
        check(f"a fall that is called, asked with {more[0]}: another pair or speed is not decided, nothing is billed", code == 1 and phone.count == 0
              and "not decided yet" in out, f"{code} {phone.count} {out[-600:]}")
    code, out = run(found + ":1", "--campaign", "i", "--max-sessions", "30", phone=Phone(world, slow, files=True))
    with open(os.path.join(raw, "i", "bisect.json"), encoding="utf-8") as fh:
        st = json.load(fh)["case"]
    check("changes.json:1, decided: the row, the versions, the speed and the size come from it, and the search runs to the commit", code == 0 and st["row"].startswith(ROW)
          and (st["good"], st["bad"], st["metric"], st["alert"], st["rowSource"]) == ("v1.0.0", "v1.3.0", "prefill", "changes.json:1", "t.cells:9")
          and abs(judge.pct(st["drop"]) + 24) < 1e-9, f"{code} {st} {out[-300:]}")
    for n, words in ((2, "measured on different days"), (3, "still open")):
        code, out = run(f"{found}:{n}", "--campaign", f"j{n}", phone=Phone(world, slow, files=True))
        check(f"changes.json:{n}, {words}: not decided, exit 1 before the first build", code == 1 and "not decided yet" in out and "build own-" not in out, f"{code} {out[-300:]}")
    changes([fall("prefill_tps", -24.0, own_build="mine")])
    code, out = run(found, phone=Phone(world, slow))
    check("changes.json, a build of one's own against a release: no releases to search, said", code == 2 and "build of your own (mine)" in out, f"{code} {out}")
    changes([fall("prefill_tps", -24.0, direction="lower")])
    check("changes.json, side by side but not called slower: not decided", eb.listed_fall(found, None)[2]["decided"] is False)
    for engine, good in (("v1.0.0-pregpu", "v1.0.0-pregpu"), ("a" * 40, "v1.0.0"), (None, "v1.0.0")):
        got = fall("prefill_tps", -24.0)
        got["before"]["engine"] = engine
        changes([got])
        check(f"changes.json: the recorded name {(engine or 'none')[:13]} is read as {good}", eb.listed_fall(found, None)[2]["good"] == good)
    changes(*kept_changes)
    code, out = run(found + ":4", phone=Phone(world, slow))
    check("changes.json without the row: said, never guessed", code == 2 and "not guessed" in out, f"{code} {out}")
    code, out = run(found + ":5", phone=Phone(world, slow))
    check("changes.json, a number that is not there: the list", code == 2 and "lists 4 falls" in out, f"{code} {out}")
    changes([fall("prefill_tps", -24.0)])
    code, out = run(found, "--dry-run", "--campaign", "k", phone=routes.Nothing("ddp:m1q-36"))
    check("changes.json with one fall needs no number", code == 0 and "t.cells:9" in out and "not decided" not in out, f"{code} {out[-400:]}")
    changes([], still=[fall("prefill_tps", -24.0)])         # an earlier run called it, and the last one still shows it
    code, out = run(found, "--dry-run", "--campaign", "k", phone=routes.Nothing("ddp:m1q-36"))
    check("changes.json, a fall that stands in `still` only: found, and decided", code == 0 and "t.cells:9" in out and "not decided" not in out, f"{code} {out[-400:]}")
    changes([], still=[fall("prefill_tps", -24.0, direction="lower", measured="on different days")])
    check("... measured on different days: found, not decided", eb.listed_fall(found, None)[2]["decided"] is False)
    changes([fall("prefill_tps", -24.0)], [fall("prefill_tps", -23.0, direction="lower")], still=[fall("decode_tps", -21.0)])
    code, out = run(found, phone=Phone(world, slow))
    check("... beside others: its place is after the new ones and before the open ones", code == 2 and "2. Model 1B, long, decode, Phone X CPU, v1.0.0 -> v1.3.0: "
          "21.0 % slower" in out and "3. Model 1B, long, prefill, Phone X CPU, v1.0.0 -> v1.3.0: 23.0 % lower, not decided yet" in out, f"{code} {out}")
    changes([fall("prefill_tps", -24.0, cell={"list": "t.cells", "line": 9, "row": ROW + " pair=two-files beside=v1.3.0"})])
    code, out = run(found, "--dry-run", "--campaign", "k", phone=routes.Nothing("ddp:m1q-36"))
    check("a row of a pair is searched alone", code == 0 and "file=model.litertlm" in out and "pair=" not in out and "beside=" not in out, out[:400])
    changes([fall("prefill_tps", -24.0)])
    asked, kept_cat = [], run_ddp.gcloud
    with open(found, encoding="utf-8") as fh:
        there = fh.read()

    def cat(argv, check=True):
        asked.append(argv)
        if "gone" in argv[-1]:
            raise SystemExit("gcloud storage cat: exit 1: not there")
        return types.SimpleNamespace(stdout=there, returncode=0)
    run_ddp.gcloud = cat
    try:
        code, out = run("gs://a-bucket/page/0007.json:1", "--dry-run", "--campaign", "k", phone=routes.Nothing("ddp:m1q-36"))
        check("a changes.json in a bucket: read there, the file of that run", code == 0 and "t.cells:9" in out
              and asked == [["storage", "cat", "gs://a-bucket/page/0007.json"]], f"{code} {asked} {out[-300:]}")
        code, out = run("gs://a-bucket/page/gone.json:1", "--dry-run", phone=routes.Nothing("ddp:m1q-36"))
        check("... that cannot be read: one sentence with the reason", code == 2 and "gone.json cannot be read" in out and "not there" in out, f"{code} {out}")
    finally:
        run_ddp.gcloud = kept_cat
    lab_row = FakeRow("/m.litertlm", "/p.txt")
    lab_row.job["estimate"].update(elapsedSeconds=80, basis="made up")
    lab = routes.Ddp("m1q-36", case(), lab_row, root)
    minutes = round((10 * (80 + lab_row.cool + 10) + 300) / 60)
    price = cloud_settings.price_of({"dollars_per_minute": None}, time.time())
    worst = (10 * (80 + lab_row.cool + 10) + routes.START_S + 600) / 60 + 3     # its launches and 25 minutes, then the service ends it; 3 for the files
    first = (f"billed to your Cloud project: a session of two builds takes about {minutes} minutes of the phone, about {minutes * price:.2f} dollars at Google's list price of "
             f"{price:g} dollars a minute, and never more than {worst * price:.2f}")
    said = []

    def started(*_a, **_k):
        said.append("a billed session")
        raise walk.Halt("route", "stopped by the test")
    lab.sessions = started
    code, out = run(found, "--campaign", "money", "--max-sessions", "4", phone=lab)
    enough = int((20 - worst * price) / (minutes * price)) + 1
    check("a called change, a cloud phone: the first lines name the price and the limit, before the first session", said == ["a billed session"]
          and out.splitlines()[0].endswith(f"] {first}") and out.splitlines()[1].partition("] ")[2] == "the search stops before it costs more than 20 dollars "
          f"(--max-dollars), about {enough} sessions like this one", out[:700])
    posts, bills = [], {}

    class Billed(routes.Ddp):
        """The real route up to the service: every session is billed until its time limit and the files are through, the launches are made up."""
        def sessions(self, *a):
            self.asked = a
            return super().sessions(*a)

        def session_of(self, out):
            return Phone(world, slow).sessions(*self.asked)

    def to_the_limit(s, folder, args, operation=None):
        seconds = s["jobs"][0]["executionTimeout"] + 180
        posts.append(folder)
        bills[folder] = seconds / 60 * price
        run_ddp.write_json(os.path.join(folder, "ddp", "operation-create-1.json"), {"name": "operations/1"})
        run_ddp.write_json(os.path.join(folder, "ddp", "session-1.json"), {"sessionReport": {"jobReports": [{"billingReport": {"physicalDeviceDuration": f"{seconds}s"}}]}})
    kept_ddp = {n: getattr(run_ddp, n) for n in ("run_session", "ensure_uploaded")}
    run_ddp.run_session, run_ddp.ensure_uploaded = to_the_limit, lambda *a: None
    kept_files, routes.engine_files = routes.engine_files, lambda arm, bin_dir: ("", {builds.TOOL: "x"})
    try:
        for limit, ends in ((20, 5), (40, 5), (500, 0)):
            before = len(posts)
            billed_row = FakeRow("/m.litertlm", "/p.txt")
            billed_row.job["estimate"].update(elapsedSeconds=80, basis="made up")
            code, out = run(found, "--campaign", "dear", "--max-sessions", "40", "--max-builds", "40", *(("--max-dollars", str(limit)) if limit != 20 else ()),
                            phone=Billed("m1q-36", case(), billed_row, root, project="p", bucket="gs://b", max_dollars=float(limit)))
            spent = sum(bills.values())
            check(f"a search whose sessions all run to their time limit stays under {limit} dollars" + (", and stops with what it has cost" if ends else " and finds the commit"),
                  code == ends and len(posts) > before and spent <= limit and len(posts) == len(bills)
                  and (not ends or re.search(rf"stopped: {spent:.2f} dollars spent, and the next session can take it to (\d+\.\d\d), past the limit of {limit} \(--max-dollars\)\. "
                                    "Nothing more is started\\. A person decides ", out) and not re.search(r"--max-dollars \d", out)
                       and "BISECT_DONE status=stopped exit=5" in out), f"{code} {spent:.2f} {len(posts)} {out[-500:]}")
        code, out = run(found, "--campaign", "dear-plan", "--dry-run", phone=Billed("m1q-36", case(), billed_row, root, project="p", bucket="gs://b", max_dollars=5.0))
        forecast = next((i for i, x in enumerate(out.splitlines()) if "expected: " in x), None)
        check("a forecast above the limit in dollars: the limit stands beside it, and no higher one", forecast is not None
              and "that can pass the limit of 5 dollars (--max-dollars)" in out.splitlines()[forecast + 1] and not re.search(r"--max-dollars \d", out), out[-900:])
    finally:
        routes.engine_files = kept_files
        for name, what in kept_ddp.items():
            setattr(run_ddp, name, what)
    small = routes.Ddp("m1q-36", case(), lab_row, root, max_dollars=1.0)
    lines = []
    report.money(small, argparse.Namespace(turns=2), lines.append)
    check("a limit below one session: said at the start", lines[1] == "no session starts: the limit of 1 dollars (--max-dollars) is below that", str(lines))
    with redirect_stdout(io.StringIO()) as said_:
        code = eb.main(["--good", "a", "--bad", "b", "--cells", "c", "--row", "1", "--verdict", "text:contains=x", "--route", "ddp:m1q-36", "--max-dollars", "5"])
    check("a search for a changed answer has no limit in dollars: said, not passed over", code == 2 and "--max-sessions" in said_.getvalue(), said_.getvalue())
    for wrong in ("0", "-3", "nan", "inf", "1e400"):
        with redirect_stdout(io.StringIO()):
            code, out = run(found, "--max-dollars", wrong, "--dry-run", phone=routes.Nothing("ddp:m1q-36"))
        check(f"--max-dollars {wrong}: refused", code == 2 and "--max-dollars" in out, out[:200])
    lab_row.job["push"] = []
    code, out = run(found, "--campaign", "money", "--dry-run", phone=lab)
    check("... and --dry-run shows the same lines", len(said) == 1 and out.splitlines()[0] == first and " dollars)" in out, out[-900:])
    code, out = run(found, "--campaign", "free", "--max-sessions", "1", phone=Phone(world, slow, files=True))
    check("a phone that nobody bills: no price", "dollars" not in out and "billed to" not in out, out[:400])
    ten = [{"label": a} for a in ("v1.0.0", "v1.3.0")]
    for cool, elapsed, want in ((5, 12, 11), (30, 20, 15), (45, 20, 18), (300, 20, 60)):
        lab_row.cool, lab_row.job["estimate"]["elapsedSeconds"] = cool, elapsed
        real = lab.plan(ten, judge.turns(["v1.0.0", "v1.3.0"], 2), False, "t", {a["label"]: ("", {}) for a in ten})
        check(f"the minutes that the text of a digest names, rests of {cool} s: the ones of the first session", digest_falls.minutes(f"{ROW} cooldown={cool}") == want
              and abs(real["minutes"] - want) <= 1 and real["launches"] == digest_falls.LAUNCHES, f"{real['minutes']} {digest_falls.minutes(f'{ROW} cooldown={cool}')}")
    check("a row that names no rest: the walk's own", digest_falls.minutes("android litert-lm m t backend=cpu") == digest_falls.minutes(f"x cooldown={routes.COOL_S}"))
    check("the phone of a number: its route, none for a phone that no list of phones names", [digest_falls.route_of(d) for d in (
        "SM-S942U1 (DDP m1q-36)", "SM-S942Q", "X (DDP nobody-1)", "iPhone19,2", "")] == ["ddp:m1q-36", "adb:s26", "", "", ""])
    home = os.path.expanduser("~")
    check("a path as a person types it: from the checkout, from the home folder, else whole", [digest_falls.typed(p) for p in (
        os.path.join(eb.ROOT, "results", "a.json"), os.path.join(os.path.dirname(home), os.path.basename(home), "no such", "a.json"), "/no-such/a.json")]
        == ["results/a.json", "~/'no such/a.json'", "/no-such/a.json"], str(digest_falls.typed(os.path.join(home, "no such", "a.json"))))
    changes([], [fall("prefill_tps", -24.0)])
    code, out = run(found, "--dry-run", "--campaign", "k", phone=routes.Nothing("ddp:m1q-36"))
    check("--dry-run of an open change: the whole plan, and that it needs a decision or --go", code == 0 and "expected: " in out and "or with --go" in out, f"{code} {out[-400:]}")
    changes([fall("prefill_tps", -24.0, cell={"list": "m.cells", "line": 2, "row": "mac litert-lm test/Model-1B long backend=cpu"})])
    code, out = run(found, phone=Phone(world, slow))
    check("changes.json, a row of a Mac: refused", code == 2 and "Android" in out, f"{code} {out}")
    for schema, falls in (("another.v1", [fall("prefill_tps", -24.0)]), ("bench-changes.v1", other)):
        changes(falls, schema=schema)
        code, out = run(found, phone=Phone(world, slow))
        check(f"changes.json {'of another form' if falls != other else 'without a fall of LiteRT-LM'}: refused with the reason", code == 2
              and ("not a changes.json" in out or "fell" in out), f"{code} {out}")
    code, out = run("my.cells:2", "--good", "v1.0.0", "--bad", "v1.3.0", "--metric", "prefill", phone=Phone(world, slow))
    check("a cells file that is not there: one sentence that says where it was looked for", code == 2 and "reason=usage: my.cells: no such file" in out
          and eb.scrub_text(os.path.join(os.getcwd(), "my.cells")) in out and "Traceback" not in out, f"{code} {out}")
    before = sorted(glob.glob(os.path.join(root, "**"), recursive=True))

    def refuse(*_a, **_k):
        raise AssertionError("a dry run opened a connection")
    kept, socket.socket.connect = socket.socket.connect, refuse
    try:
        code, out = run("2026-01-01-x", "--dry-run", "--campaign", "d", "--operator", "fully-connected", phone=routes.Nothing("ddp:m1q-36"))
    finally:
        socket.socket.connect = kept
    wanted = ("Does the drop come back", "releases on the way: v1.0.0, v1.1.0, v1.2.0, v1.3.0", world.x[44][:9], "expected: ", "the limits are --max-sessions 10")
    check("--dry-run: the first session, the releases on the way, the commits to try, the limits; nothing written, no connection made",
          code == 0 and all(t in out for t in wanted) and sorted(glob.glob(os.path.join(root, "**"), recursive=True)) == before, out)
    del os.environ["BENCH_RAW_ROOT"]
    pins = world.sources.pins
    world.sources.pins = lambda ref: {**pins(ref), "XNNPACK": {"commit": None, "from": "made unreadable"}}
    try:
        code, out = run("2026-01-01-x", "--dry-run", "--campaign", "e", "--operator", "fully-connected", phone=routes.Nothing("ddp:m1q-36"))
    finally:
        del world.sources.pins
    check("--dry-run with a library's commits unread: the plan says so and goes on", code == 0
          and "XNNPACK: its commits could not be read" in out and "expected: " in out, out[-400:])
    world.sources.pins = lambda ref: {**pins(ref), **({"XNNPACK": {"commit": None, "from": "no network"}} if ref == world.tag["v1.2.0"] else {})}
    try:
        code, out = run("2026-01-01-x", "--dry-run", "--campaign", "f", phone=routes.Nothing("ddp:m1q-36"))
    finally:
        del world.sources.pins
    check("--dry-run: a release whose library cannot be read is left out, and the plan says so", code == 0
          and "v1.2.0 is left out: its XNNPACK commit could not be read (no network)" in out and "way: v1.0.0, v1.1.0, v1.3.0" in out, out[-600:])


def no_network(url, *_a, **_k):
    raise urllib.error.URLError(f"the selftest reads nothing from the network: {url}")


def test_records(world, root):
    """The bench's own records as sessions: a phone is told by serialSha256, the only thing a record says about which phone it was."""
    folder, phone = os.path.join(root, "two-phones"), Phone(world, {})
    os.makedirs(folder)
    for n in range(8):
        unit, label = (("aa", "v1.0.0"), ("bb", "v1.3.0"))[n % 2]
        script(os.path.join(folder, f"x{n}"), phone.log(500.0 if n % 2 else 400.0, "loaded"))
        script(os.path.join(folder, f"x{n}_run1.json"), json.dumps({
            "runtime": "litert-lm-cpu", "engineVersion": label, "model": {"id": "test/Model-1B", "sha256": "f"}, "task": "t", "metrics": {}, "conditions": {},
            "timestamp": f"2026-01-02T03:{n:02d}:00Z", "device": {"modelIdentifier": "SM-X", "systemVersion": "16", "serialSha256": unit}}))
    got = [{x["arm"] for x in s["launches"]} for s in launches.campaign_sessions([folder], "cpu")]
    check("records: launches of two phones of one model are two sessions, never two builds on one phone", got == [{"v1.0.0"}, {"v1.3.0"}], str(got))


def main():
    urllib.request.urlopen = no_network
    root = tempfile.mkdtemp(prefix="walk-selftest-")
    try:
        world = World(root)
        tests = {"judge": lambda: (test_judge(), test_records(world, root)), "answers": lambda: test_answers(world, root), "early": lambda: test_early_ends(world, root),
                 "undecided": lambda: test_undecided(world, root),
                 "limits": lambda: test_limits(world, root), "unit": lambda: test_unit(root), "routes": lambda: test_routes(root),
                 "host": lambda: (test_wrong_folder(world, root), test_build_folder(root), test_host(root)), "command": lambda: (test_home(world, root), test_command(world, root)), "noise": lambda: test_noise(world, root)}
        for name in sys.argv[1:] or tests:  # routes needs the folders unit makes
            tests[name]()
    finally:
        shutil.rmtree(root)
    print(f"\nengine_bisect walk selftest: {PASSED[0]} passed, {len(FAILED)} failed" + (f": {FAILED}" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
