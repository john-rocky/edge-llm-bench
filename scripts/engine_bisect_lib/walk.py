"""The walk from a speed alert to the change behind it (./bench bisect, scripts/engine_bisect.py).

Cheap questions first, each of which can end the walk:
  1. does the drop come back when the two builds are launched in turns on one device?
  2. is it the version, or the way we built it (NDK, compiler, where the GPU accelerator comes from)?
  3. which libraries does each release compile, and which of them moved?
Then the search: over the releases on the way (published archives, nothing to build), then the library against the rest
of the tree, then over single commits. A commit is called the cause only after the slow version was built once more with
that one commit taken out and measured in turns with the slow and the fast one. With --operator, once the
releases have narrowed it, the few commits that touch the operator are tried that way before any search.

Every step is kept in bisect.json with its launches, so a walk that broke off goes on where it was: the walk is run
again from the top and a step on record is read, not measured. Nothing here compares two sessions.
"""
import datetime
import json
import math
import os
import re

import changed

from . import builds, judge, launches
from .sources import Unknown

SUSPECTS = 4        # at most this many commits are tried one by one before the search
OWN_SHARE = 0.25    # our own building is ruled out when its effect, margin included, is below this share of the drop
REPEATS = 3         # sessions of one question before it is left open
LIBRARIES = {"cpu": ("XNNPACK",), "gpu": ("litert",)}  # the ones the build script can put another commit of in place
WORDS = {"after": "the speed changes between the middle and the newer build", "both": "it changes on both sides",
         "before": "the speed changes between the older and the middle build", "unclear": "this session cannot tell",
         "void": "the two ends do not show the drop here"}


class Ended(Exception):
    """The walk has its answer. status: commit | merge | narrowed | not-reproduced | run-state | own-build | undecided."""

    def __init__(self, status, words, **more):
        super().__init__(words)
        self.status, self.words, self.more = status, words, more


class Needs(Exception):
    """The route has no such session (a replay whose records end here, or a dry run)."""

    def __init__(self, question, labels, words=""):
        super().__init__(f"{question} needs a session with {', '.join(labels)} in turns{words and ': ' + words}")
        self.question, self.labels = question, labels


class Halt(Exception):
    """A limit or a failure: the walk stops and can go on later. key = an exit code of engine_bisect.EXIT."""

    def __init__(self, key, words):
        super().__init__(words)
        self.key, self.words = key, words


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


class Seen:
    """One session read for some of its builds. The drift and the noise are read from all of them."""

    def __init__(self, step, arms, metric, noise):
        self.step, self.arms = step, arms
        # a launch keeps its place among all launches of the session, counted or not: the drift runs over all of them
        at = {x["n"]: (x["arm"], x["value"] if x["kind"] == "m" else None) for x in step["launches"]}
        rows = [at.get(n, ("", None)) for n in range(1, max(at) + 1)]
        self.order = [a if v else None for a, v in rows]
        self.unlike = [tuple(x) for x in step["unlike"]]
        self.late = [(a, b) for i, a in enumerate(arms) for b in arms[i + 1:] if not judge.in_turns(self.order, a, b)]
        self.fit = None
        if not self.late:
            try:
                self.fit = judge.fit(rows).pool(noise)
            except ValueError as exc:
                self.why = str(exc)
        else:
            self.why = "not in turns: " + ", ".join(f"{a} and {b}" for a, b in self.late)
        if self.fit and any(a not in self.fit.arms for a in arms):
            self.fit, self.why = None, "a build gave no number"
        self.rows, self.noise = rows, noise

    def alone(self, a, b):
        """The same session read from the launches of these two builds only -> Fit, or None. For a session in which a third
        build is all over the place: its spread says nothing about these two."""
        try:
            f = judge.fit([(x, v if x in (a, b) else None) for x, v in self.rows]).pool(self.noise)
        except ValueError:
            return None
        return f if a in f.arms and b in f.arms else None

    def diff(self, a, b):
        return self.fit.diff(a, b)


class Walk:
    def __init__(self, case, registry, sources, route, builder, folder, max_sessions=12, max_builds=16, rounds=2, say=print):
        self.case, self.registry, self.sources, self.route, self.builder = case, registry, sources, route, builder
        self.dir, self.max_sessions, self.max_builds, self.rounds, self.say = folder, max_sessions, max_builds, rounds, say
        self.facts, self.fresh, self.drop = {}, False, case.get("drop")
        self.here = None  # the part of the drop between the two ends the search stands at, once it follows only a part
        self.state = {"tool": "scripts/engine_bisect.py", "schema": 2, "key": self.key(), "case": case, "started": now(),
                      "steps": [], "builds": {}, "ruledOut": [], "open": [], "notes": [], "parts": [], "oneWay": False, "result": {"status": "running"}}

    # ------------------------------------------------------------ the record

    def key(self):
        return {k: self.case.get(k) for k in ("good", "bad", "row", "metric", "pass", "backend")} | {"route": self.route.name}

    def path(self):
        return os.path.join(self.dir, "bisect.json")

    def load(self):
        if self.dir and os.path.isfile(self.path()):
            with open(self.path(), encoding="utf-8") as fh:
                old = json.load(fh)
            if builds.public(old.get("key")) != builds.public(self.key()):
                raise Halt("usage", f"{self.path()} holds another walk ({json.dumps(old.get('key'))}): give a new --campaign")
            self.state = dict(old, case=self.case)      # whether the change is decided can differ from the first start
            for b in self.state["builds"].values():
                b["folder"] = b.get("folder") and os.path.expanduser(b["folder"])       # save() wrote it with ~
        # what follows from the steps is worked out again from them, never carried over
        self.state.update(ruledOut=[], open=[], notes=[], parts=[], oneWay=False, result={"status": "running"})

    def save(self):
        if self.dir:
            self.state["updated"] = now()
            os.makedirs(self.dir, exist_ok=True)
            with open(self.path() + ".part", "w", encoding="utf-8") as fh:
                fh.write(json.dumps(builds.public(self.state), indent=1, ensure_ascii=False) + "\n")
            os.replace(self.path() + ".part", self.path())

    def rule_out(self, what, why):
        self.state["ruledOut"].append([what, why])
        self.say(f"  ruled out: {what} ({why})")

    def leave_open(self, words):
        if words not in self.state["open"]:
            self.state["open"].append(words)
            self.say(f"  open: {words}")

    def step(self, question, key):
        return next((s for s in self.state["steps"] if s["question"] == question and s["key"] == key), None)

    # ------------------------------------------------------------ builds

    def gpu(self):
        """The search builds carry the GPU accelerator the way the slow version does."""
        bad = self.facts.get(self.case["bad"]) or {}
        return "static" if self.case["backend"] == "gpu" and bad.get("gpu") == "compiled into the tool" else "none"

    def version(self, label):
        """A published version, or a commit of ours to build (an alert can name main-<sha>)."""
        if label not in self.registry.pins and re.fullmatch(r"(main-)?[0-9a-f]{7,40}", label):
            made = self.own(self.sources.commit("litert_lm", label.removeprefix("main-"))["sha"])
            if not made:
                raise Halt("builds", f"{label} does not build here")
            return made
        return self.published(label)

    def published(self, label):
        if label not in self.facts:
            f = self.facts[label] = self.registry.facts(label)
            m = builds.LABEL.match(label)
            if not f["commit"] and m:  # a tag can move after the build, so this is said
                try:
                    f["commit"] = self.sources.commit("litert_lm", m.group(1))["sha"]
                    self.leave_open(f"{label}: its build record names no commit, the tag's commit of today is taken ({f['commit'][:9]})")
                except Unknown:
                    pass
        return self.facts[label]

    def own(self, commit, use=None, drop=None):
        """A build of ours for the search -> facts, or None when the tree does not build that way."""
        s = builds.spec(commit, use, drop, self.gpu())
        label = builds.label_of(s)
        if label in self.facts:
            return self.facts[label]
        seen = self.state["builds"].get(label)
        if seen and seen["result"] == "failed":
            return None
        if not seen:
            if sum(1 for b in self.state["builds"].values() if b["result"] == "built") >= self.max_builds:
                raise Halt("builds", f"{self.max_builds} builds made (--max-builds) and no answer yet")
            got = self.route.stand_in(s)
            if not got:
                self.may("a build")
                got = self.builder.make(s)
            self.state["builds"][label] = {"spec": s, "at": now(), **got}
            self.save()
            self.say(f"  build {label}: {got['result']}{' (' + got['why'] + ')' if got.get('why') else ''}")
            if got["result"] == "failed":
                return None
        kept = self.state["builds"][label]
        self.facts[label] = {"label": label, "own": True, "spec": s, "commit": commit, "folder": kept.get("folder"),
                             "clang": kept.get("clang"), "ndk": kept.get("ndk"), "gpu": s["gpu"], "note": kept.get("note")}
        return self.facts[label]

    def may(self, what):
        """A build or a billed session. Whether a version changed a number is decided by scripts/changed.py alone; before it has,
        only a person's word (--go) spends anything. Records, free sessions and public source files need neither."""
        if not self.case.get("decided") and not self.case.get("go"):
            raise Halt("word", f"not decided yet, and the next step is {what}. It starts when scripts/changed.py has called the change "
                               "(give its changes.json as the target), or on a person's word: --go")

    # ------------------------------------------------------------ one question, one session

    def measure(self, question, arms, again=0, rounds=None):
        """The builds in turns on one device -> Seen. A step on record is read, not measured."""
        labels = [a["label"] for a in arms]
        key = {"arms": labels, "fresh": self.fresh, "again": again}
        step = self.step(question, key)
        if step is None:
            if sum(1 for s in self.state["steps"] if s.get("launches")) >= self.max_sessions:
                raise Halt("sessions", f"{self.max_sessions} session{'s' * (self.max_sessions > 1)} run (--max-sessions); the next question is: {question}")
            if self.route.billed:
                self.may("a billed session")
            n = len(self.state["steps"]) + 1
            self.say(f"{n}. {question}\n  in turns: {', '.join(labels)}")
            out = os.path.join(self.dir, "sessions", f"{n:02d}") if self.dir else None
            rounds = self.route.rounds(len(arms), rounds or self.rounds, out)
            got = self.route.sessions(question, arms, judge.turns(labels, rounds), self.fresh, again, out)
            made = []
            for session in got:
                # every build of the session, asked about or not: they all tell of its drift and its noise
                rows = [{"n": x["n"], "arm": x["arm"], "kind": x["kind"], "tokens": launches.tokens(x, self.case["pass"]),
                         "value": launches.value(x, self.case["metric"], self.case["pass"]),
                         "state": x["state"], "exit": x["exit"], "source": self.short(x["source"])}
                        for x in session["launches"]]
                made.append({"session": session["id"], "device": session["device"], "launches": rows,
                             "unlike": launches.unlike(session, labels, self.case["pass"], self.case["metric"]),
                             "remarks": launches.remarks(session, labels, self.case["pass"])})
            step = {"n": n, "question": question, "key": key, "at": now(), **made[0], "also": made[1:]}
            self.state["steps"].append(step)
        # the noise of the sessions before this one only: a resumed walk must read every step as it was read at first
        noise = [tuple(s["noise"]) for s in self.state["steps"]
                 if s["n"] < step["n"] and s.get("noise") and s.get("device") == step["device"]]
        seen = Seen(step, labels, self.case["metric"], noise)
        if seen.fit:
            step["noise"] = [seen.fit.s2, seen.fit.df]
            step["levels"] = {a: round(seen.fit.level(a), 2) for a in labels}
        self.save()
        return seen

    def short(self, path):
        for base in (self.dir, self.route.base):
            if base and os.path.abspath(path).startswith(os.path.abspath(base) + os.sep):
                return os.path.relpath(path, base)
        return os.path.basename(path)

    def answer(self, seen, words, **more):
        seen.step.update(answer=words, **more)
        self.save()
        self.say(f"  {words}")

    def pair(self, question, a, b, floor=None):
        """Two builds in turns until the answer is clear -> (word, d, margin, Seen)."""
        rounds, clean = None, []
        for again in range(REPEATS):
            seen = self.measure(question, [a, b], again, rounds)
            if not seen.fit:
                self.answer(seen, seen.why)
                continue
            clean += [] if seen.unlike else [seen.fit]
            word, d, m = judge.returned(judge.Together(clean or [seen.fit]), a["label"], b["label"], floor or self.drop)
            words = f"{b['label']} against {a['label']}: {judge.pct(d):+.1f} % (margin {100 * m:.1f})"
            if d > m and not self.case.get("decided"):
                words += f", {-judge.pct(d):.1f} % lower in {'these sessions' if len(clean) > 1 else 'this session'}, not decided yet"
            words += f", {len(clean)} sessions taken together" if len(clean) > 1 else ""
            words += self.others(seen, a["label"], b["label"])
            self.answer(seen, words, word=word, diffs=[[a["label"], b["label"], d, m]])
            if word != "unclear" or seen.unlike:
                return word, d, m, seen
            need = judge.launches_needed(seen.fit, max(abs(d), 0.05))
            rounds = min(6, max(self.rounds + 1, math.ceil((need or 12) / 2)))
        return "unclear", None, None, seen

    def others(self, seen, a, b):
        """The same two builds in further sessions of a replay: said beside the answer, never pooled into it."""
        out = []
        for other in seen.step.get("also", ()):
            o = Seen(other, [a, b], self.case["metric"], [])
            if o.fit and not o.unlike:
                d, m = o.diff(a, b)
                out.append(f"{judge.pct(d):+.1f} % ({100 * m:.1f})")
        return f"; other sessions with both: {', '.join(out)}" if out else ""

    def place(self, question, low, mid, high, first=None):
        """first = the drop its two ends must show again (half of it at least): the whole one unless the search follows a part.
        Where does the speed change? -> (word, facts). Asked again with more launches while it is not clear."""
        rounds, clean, read = None, [], []
        for again in range(REPEATS):
            seen = self.measure(question, [low, mid, high], again, rounds)
            if not seen.fit or seen.unlike:
                self.answer(seen, seen.why if not seen.fit else "; ".join(w for _, w in seen.unlike), word="unclear")
                continue
            la, lm, lh = low["label"], mid["label"], high["label"]
            clean.append(seen.fit)
            read.append(seen)
            word, f = judge.place(judge.Together(clean), la, lm, lh, first or self.drop)
            words = (f"older to middle {judge.pct(f['lowMid']):+.1f} % (margin {100 * f['lowMidMargin']:.1f}), middle to newer "
                     f"{judge.pct(f['midHigh']):+.1f} % ({100 * f['midHighMargin']:.1f}): {WORDS[word]}")
            words += f", {len(clean)} sessions taken together" if len(clean) > 1 else ""
            self.answer(seen, words, word=word,
                        diffs=[[la, lm, f["lowMid"], f["lowMidMargin"]], [lm, lh, f["midHigh"], f["midHighMargin"]],
                               [la, lh, f["whole"], f["wholeMargin"]]])
            if word not in ("unclear", "void"):
                return word, f
            need = judge.launches_needed(seen.fit, self.drop or 0.1)
            rounds = min(6, max(self.rounds + 1, math.ceil((need or 12) / 2)))
        if read and word == "void":
            ends = [s.alone(la, lh) for s in read]
            if all(ends):
                d, m = judge.Together(ends).diff(la, lh)
                if d > m and d >= judge.CONTROL * (first or self.drop or d):
                    # the two ends are as they were; it is the middle build whose launches agree with nothing. Its spread
                    # is left out of the noise that later sessions are read with
                    for s, f in zip(read, ends):
                        s.step["noise"] = [f.s2, f.df]
                    self.say(f"  {lm} cannot be judged: its launches spread too much, while the two ends show the drop ({judge.pct(d):+.1f} %)")
                    return "unclear", None
        return word if seen.fit and not seen.unlike else "unclear", None

    # ------------------------------------------------------------ the cheap questions

    def returns(self, good, bad):
        question = "Does the drop come back in turns on one device?"
        word, d, m, seen = self.pair(question, good, bad)
        first = word
        kinds = {k: w for k, w in seen.unlike}
        if "work" in kinds or "file" in kinds:
            raise Ended("run-state", "the two builds did not do the same work: " + "; ".join(kinds.values()))
        if "cache" in kinds:
            self.state["notes"].append("the first session compares no builds, its caches were in two states: " + kinds["cache"])
            self.fresh = True
            states = [sorted(str(x["state"].get("cache")) for x in seen.step["launches"] if x["arm"] == b["label"] and x["kind"] == "m" and x["value"])
                      for b in (good, bad)]
            word, d2, m2, seen = self.pair("The same, with the engine's caches in one state for both", good, bad)
            if seen.unlike:
                raise Ended("run-state", "no session with the caches in one state for both builds: " + kinds["cache"])
            if word in ("gone", "smaller") and first == "back":  # the first session showed a drop, so there is one to explain
                if states[0] == states[1]:
                    raise Ended("undecided", f"two readings do not agree: {judge.pct(d):+.1f} % (margin {100 * m:.1f}) at first, "
                                             f"{self.at_most(d2, m2)} with the engine's caches in one state. The caches do not explain it, both "
                                             f"builds had them in the same states at first too ({self.MORE})")
                if self.hides(d2, m2) and d2 + m2 >= 0.5 * d:
                    raise Ended("undecided", f"{judge.pct(d):+.1f} % (margin {100 * m:.1f}) at first, {self.at_most(d2, m2)} with the engine's caches "
                                             f"in one state: {self.SMALL if d2 + m2 < judge.GONE else 'the launches spread too much to decide'}")
                raise Ended("run-state", f"{'most of the drop' if self.hides(d2, m2) else 'the drop'} is the state of the engine's caches, not a "
                                         f"slower build: {kinds['cache']}. With the state alike the builds differ by {self.at_most(d2, m2)}",
                            stateDrop=d, sameState=[d2, m2])
            d, m = d2, m2
        if word in ("gone", "smaller"):
            if not self.hides(d, m):
                raise Ended("not-reproduced", self.no_drop(good, bad, d, m))
            if not self.drop or d + m >= 0.5 * self.drop:
                raise Ended("undecided", f"no fall was seen in turns on one device: {bad['label']} against {good['label']} {self.at_most(d, m)}: {self.SMALL}")
            raise Ended("not-reproduced", f"in turns on one device the two builds differ by {self.at_most(d, m)}: whatever fall there is, it "
                                          f"is smaller than the alert's {judge.pct(self.drop):+.1f} % ({self.MORE})")
        if word != "back":
            raise Ended("undecided", "the launches spread too much to say whether the drop comes back")
        if self.drop and d < 0.5 * self.drop:
            self.state["notes"].append(f"the fall is {judge.pct(d):+.1f} % here, the alert said {judge.pct(self.drop):+.1f} %")
        self.drop = d
        return seen

    @staticmethod
    def no_drop(good, bad, d, m):
        return (f"there is no drop{', it is a rise' if d < -m else ''}: {bad['label']} against {good['label']} {judge.pct(d):+.1f} % "
                f"(margin {100 * m:.1f}) in turns on one device")

    # the same command, and the same campaign with other --turns, only read the first session again
    MORE = "more launches would show it: --turns 6 with a new --campaign"
    SMALL = f"too small to decide in one session (scripts/changed.py: a fall of more than {changed.MORE_NIGHTS:.0f} % counts when two nights show it; {MORE})"

    @staticmethod
    def hides(d, m):
        """No fall was seen, and one that scripts/changed.py would call after a second night can still be there."""
        return d >= -m and -judge.pct(d + m) >= changed.MORE_NIGHTS

    def at_most(self, d, m):
        """A difference in words, with the largest fall it leaves room for when no fall was seen."""
        return f"{judge.pct(d):+.1f} % (margin {100 * m:.1f}" + (f", so a fall of up to {-judge.pct(d + m):.1f} % is possible)" if self.hides(d, m) else ")")

    def recipe(self, good, bad):
        """Our own building: on record, then with one source in the two recipes, then with both versions in one recipe."""
        diff = builds.recipe_differences(good, bad, self.case["backend"])
        if diff == []:
            return self.rule_out("our own build", f"both made with NDK {good['ndk'] or 'of the same compiler'}, clang {good['clang']}")
        self.say("our own build: " + ("; ".join(diff) if diff else "the compiler of one build is not on record"))
        for a, b, _ in builds.same_source_pairs(self.registry, self.case["backend"], (good["label"], bad["label"])) if diff else ():
            if builds.same_recipe(b, good, self.case["backend"]) and builds.same_recipe(a, bad, self.case["backend"]):
                a, b = b, a
            elif not (builds.same_recipe(a, good, self.case["backend"]) and builds.same_recipe(b, bad, self.case["backend"])):
                continue
            gone = [f["label"] for f in (a, b) if not self.route.replay and not self.route.within_reach(f)]
            if gone:
                self.say(f"  {a['label']} and {b['label']} are one source built both ways, but {gone[0]} is neither here nor published: passed over")
                continue
            try:
                word, d, m, _ = self.pair("Does our own building change the speed? One source, the two recipes", a, b, 2 * OWN_SHARE * self.drop)
            except Needs:
                break
            if d is None:
                break
            if abs(d) + m < OWN_SHARE * self.drop:
                return self.rule_out("our own build", f"{a['label']} and {b['label']} are one source built both ways: "
                                                      f"{judge.pct(d):+.1f} % (margin {100 * m:.1f})")
            break
        a, b = (self.own(f["commit"]) if f["commit"] else None for f in (good, bad))
        if not a or not b:
            return self.leave_open("our own build is not ruled out: one of the versions does not build with one recipe for both")
        try:
            word, d, m, _ = self.pair("Does the drop come back with both versions built one way?", a, b)
        except Needs as n:
            if not self.route.replay:
                raise
            return self.leave_open(f"our own build is not ruled out by these records: {n}")
        if word in ("gone", "smaller"):
            if self.hides(d, m) and d + m >= 0.5 * self.drop:
                raise Ended("undecided", f"{judge.pct(self.drop):+.1f} % as published, {self.at_most(d, m)} with both versions built one way: {self.SMALL}")
            raise Ended("own-build", f"built the same way the two versions differ by {self.at_most(d, m)}: {'most of the' if self.hides(d, m) else 'the'} drop "
                                     f"comes from how we built them ({'; '.join(diff or ['recipe not on record'])})")
        if word == "back" and d + m < self.drop:
            self.leave_open(f"{'most' if d < judge.SIDE * self.drop else 'a part'} of the drop is our own build ({'; '.join(diff or ['recipe not on record'])}): built one way the versions "
                            f"differ by {judge.pct(d):+.1f} %, published by {judge.pct(self.drop):+.1f} %. The walk goes on with what is left")
            self.drop, self.state["oneWay"] = d, True
            return None
        if word == "back":
            return self.rule_out("our own build", f"both versions built one way: {judge.pct(d):+.1f} % (margin {100 * m:.1f})")
        self.leave_open("our own build is not ruled out: that session was not clear")

    def pins(self, a, b):
        """{library: (old, new)} of the libraries that moved; the table goes into the record."""
        question, key = "Which libraries does each version compile?", {"arms": [a["label"], b["label"]]}
        pa, pb = self.sources.pins(a["commit"]), self.sources.pins(b["commit"])
        step = self.step(question, key)
        if step is None:
            step = {"n": len(self.state["steps"]) + 1, "question": question, "key": key, "at": now(),
                    "pins": {n: [pa[n]["commit"], pb[n]["commit"], pa[n]["from"], pb[n]["from"]] for n in pa}}
            self.state["steps"].append(step)
            self.say(f"{step['n']}. {question} {a['label']} ({a['commit'][:9]}), {b['label']} ({b['commit'][:9]})")
        moved, words = {}, []
        for name in pa:
            x, y = pa[name]["commit"], pb[name]["commit"]
            if not x or not y:
                self.leave_open(f"{name}: commit not read ({pa[name]['from'] if not x else pb[name]['from']})")
            elif x == y:
                self.rule_out(name, f"{a['label']} and {b['label']} compile the same commit {x[:9]}")
            else:
                moved[name] = (x, y)
                words.append(f"{name} {x[:9]} -> {y[:9]}")
        step["answer"] = "moved: " + (", ".join(words) or "none")
        self.say("  " + step["answer"])
        self.save()
        return moved

    # ------------------------------------------------------------ the search

    def libs_of(self, facts):
        return self.sources.pins(facts["commit"])

    def with_library(self, tree, name, commit, beside=None):
        """The tree with that commit of the library; XNNPACK brings the KleidiAI it was written against (or beside)."""
        return self.own(tree, self.use_of(name, commit, beside))

    def use_of(self, name, commit, beside=None):
        return {name: commit, **({"KleidiAI": beside or self.sources.companion(commit)} if name == "XNNPACK" else {})}

    def without(self, bad, name, commit):
        if name == "litert_lm":
            return self.own(bad["commit"], drop={name: commit})
        return self.own(bad["commit"], self.own_pins(bad, name), {name: commit})

    def own_pins(self, facts, name):
        """A tree's own commit of a library, named, so that a commit can be taken out of it."""
        pins = self.libs_of(facts)
        return self.use_of(name, pins[name]["commit"], pins["KleidiAI"]["commit"])

    def on_the_way(self, good, bad):
        """The published versions between the two whose libraries lie between theirs. A release branch can pin an older
        library than both ends: its speed says nothing about the way from one to the other."""
        labels = self.registry.labels(good["label"], bad["label"])
        if len(labels) < 3:
            return labels
        ends, keep = (self.libs_of(good), self.libs_of(bad)), []
        for label in labels[1:-1]:
            f = self.published(label)
            why, unread = None if f["commit"] else "its commit is not on record", not f["commit"]
            for name in LIBRARIES[self.case["backend"]] if not why else ():
                a, b, x = (p[name]["commit"] for p in (*ends, self.libs_of(f)))
                if not (a and b and x):
                    why, unread = f"its {name} commit could not be read ({self.libs_of(f)[name]['from']})", True
                elif x not in {p["sha"] for p in self.sources.line(name, a, b)}:
                    why = f"its {name} {x[:9]} does not lie between {a[:9]} and {b[:9]}"
            if why:
                self.say(f"  {label} " + (f"is left out: {why}" if unread else f"is not on the way: {why}"))
                if unread:
                    self.leave_open(f"{label} would be a step between the two, and is left out: {why}")
                self.state.setdefault("offTheWay", {})[label] = why
            else:
                keep.append(label)
        return [labels[0]] + keep + [labels[-1]]

    def search(self, question, items, get, name):
        """Between which two neighbours of items does the speed change? items[0] is fast and items[-1] slow. get(i) ->
        facts of the build, or None; name(i) -> its label, without building it. The middle first, as git bisect does,
        with the ones that cannot be judged left out. -> (low index, high index, skipped indices between them)."""
        lo, hi, skip = 0, len(items) - 1, set()
        while True:
            rest = [i for i in range(lo + 1, hi) if i not in skip]
            if not rest:
                return lo, hi, sorted(i for i in skip if lo < i < hi)
            ends = get(lo), get(hi)
            if not all(ends):
                raise Halt("builds", "an end of the search does not build")
            prefer = [i for i in rest if self.route.has([name(lo), name(i), name(hi)])] if self.route.replay else rest
            if not prefer:
                raise Needs(question, [name(lo), name(rest[len(rest) // 2]), name(hi)])
            mid = prefer[len(prefer) // 2]
            arm = get(mid)
            if not arm:
                skip.add(mid)
                continue
            word, f = self.place(question, ends[0], arm, ends[1], self.here)
            if word == "void":
                raise Halt("endpoint", "the two ends of the search no longer show the drop, however often they are measured: "
                                       f"{ends[0]['label']} and {ends[1]['label']}")
            if word == "unclear":
                skip.add(mid)
                continue
            if word == "both":
                small, side = min((f["lowMid"], (lo, mid)), (f["midHigh"], (mid, hi)))
                self.leave_open(f"a second part of the drop, {judge.pct(small):+.1f} %, lies between {name(side[0])} and "
                                f"{name(side[1])}: a walk of its own")
                word = "after" if f["midHigh"] >= f["lowMid"] else "before"
                self.here = max(f["midHigh"], f["lowMid"])
            lo, hi = (mid, hi) if word == "after" else (lo, mid)

    def releases(self, good, bad):
        labels = self.on_the_way(good, bad)
        if len(labels) < 3:
            return good, bad
        self.say(f"releases on the way: {', '.join(labels)}")
        if self.state["oneWay"]:  # the published builds differ by our own building too: these are built one way
            commits = [self.published(x)["commit"] for x in labels]
            lo, hi, _ = self.search("Between which releases, all built one way?", labels, lambda i: self.own(commits[i]),
                                    lambda i: builds.label_of(builds.spec(commits[i], gpu=self.gpu())))
        else:
            lo, hi, _ = self.search("Between which releases?", labels, lambda i: self.published(labels[i]), lambda i: labels[i])
        return self.published(labels[lo]), self.published(labels[hi])

    def library_or_tree(self, low, high):
        """The slow tree with the fast one's library -> ("tree" | library, fast end, slow end), both of our own builds."""
        a, b = self.own(low["commit"]), self.own(high["commit"])
        if not a or not b:
            raise Halt("builds", f"{(low if not a else high)['label']} does not build here")
        pl, ph = self.libs_of(low), self.libs_of(high)
        for name in LIBRARIES[self.case["backend"]]:
            old, new = pl[name]["commit"], ph[name]["commit"]
            if not old or not new or old == new:
                continue
            beside = (pl if name == "XNNPACK" else {}).get("KleidiAI", {}).get("commit")
            cross = self.with_library(high["commit"], name, old, beside)
            if cross:
                word, f = self.place(f"Is it {name} or the rest of the tree? The newer tree with the older one's {name}", a, cross, b, self.here)
                if word in ("after", "both"):
                    if word == "both" and f["midHigh"] < f["lowMid"]:  # the larger part is the tree's: on with the whole builds
                        self.leave_open(f"{judge.pct(f['midHigh']):+.1f} % of the drop is {name}'s: a walk of its own")
                        return "tree", a, b
                    if word == "both":
                        self.leave_open(f"{judge.pct(f['lowMid']):+.1f} % of the drop is not {name}'s: a walk of its own")
                        self.here = f["midHigh"]
                    return name, cross, b
            else:
                beside = (ph if name == "XNNPACK" else {}).get("KleidiAI", {}).get("commit")
                cross = self.with_library(low["commit"], name, new, beside)
                if not cross:
                    self.leave_open(f"{name} against the rest of the tree: neither tree builds with the other's {name}")
                    continue
                word, f = self.place(f"Is it {name} or the rest of the tree? The older tree with the newer one's {name}", a, cross, b, self.here)
                if word == "both" and f["lowMid"] < f["midHigh"]:
                    self.leave_open(f"{judge.pct(f['lowMid']):+.1f} % of the drop is {name}'s: a walk of its own")
                    return "tree", a, b
                if word in ("before", "both"):
                    self.here = f["lowMid"] if word == "both" else self.here
                    self.leave_open(f"the {name} commits are searched in the older tree: the newer one does not build with the old {name}")
                    return name, a, cross
            if word == "before" or word == "after":
                self.rule_out(name, "putting the other version's in place does not move the speed")
            else:
                self.leave_open(f"{name} against the rest of the tree was not clear")
        return "tree", a, b

    def commits(self, low, high, depth=0):
        """The one commit between two builds of ours that differ in one line of history -> (line name, point, low, high)."""
        name, a, b = self.library_or_tree(low, high)
        if name == "tree":
            line = self.sources.line("litert_lm", a["commit"], b["commit"])
            where = "litert_lm"

            def get(i):
                return {0: a, len(line) - 1: b}.get(i) or self.own(line[i]["sha"])

            def spec(i):
                return builds.spec(line[i]["sha"], gpu=self.gpu())
        else:
            where, tree = name, b["commit"]
            old = a["spec"]["use"].get(name) or self.libs_of(a)[name]["commit"]
            new = b["spec"]["use"].get(name) or self.libs_of(b)[name]["commit"]
            line = self.sources.line(name, old, new)

            def get(i):
                return {0: a, len(line) - 1: b}.get(i) or self.with_library(tree, name, line[i]["sha"])

            def spec(i):
                return builds.spec(tree, self.use_of(name, line[i]["sha"]), gpu=self.gpu())
            a, b = (self.alike_end(f, tree, name, line[i]["sha"]) for f, i in ((a, 0), (b, -1)))
        self.say(f"{where}: {len(line) - 1} commits between the two")
        lo, hi, skipped = self.search(f"Which commit of {where}?", line, get,
                                      lambda i: {0: a, len(line) - 1: b}[i]["label"] if i in (0, len(line) - 1) else builds.label_of(spec(i)))
        if hi - lo > 1:
            raise Ended("narrowed", f"the change lies among {hi - lo} commits of {where} that could not be judged one by one",
                        line=where, commits=line[lo + 1:hi + 1])
        if where == "litert_lm" and depth == 0:
            moved = {n for n in LIBRARIES[self.case["backend"]]
                     if self.libs_of(get(lo))[n]["commit"] != self.libs_of(get(hi))[n]["commit"]}
            if moved:
                self.say(f"  that commit moves {', '.join(sorted(moved))}: on into the library")
                self.state["through"] = line[hi]
                return self.commits(get(lo), get(hi), 1)
        return where, line[hi], get(lo), get(hi)

    def alike_end(self, end, tree, name, commit):
        """An end of a library's line made as the builds between are: with the KleidiAI that XNNPACK commit was written
        against. Two neighbours then differ by one commit and by nothing else, at the ends of the line too."""
        if name != "XNNPACK" or (end["spec"]["use"].get("KleidiAI") or self.libs_of(end)["KleidiAI"]["commit"]) == self.sources.companion(commit):
            return end
        made = self.with_library(tree, name, commit)
        if not made:
            self.leave_open(f"{end['label']} has another KleidiAI than its XNNPACK was written against, and does not build with that one")
        return made or end

    # ------------------------------------------------------------ one commit taken out

    def suspects(self, low, high, moved):
        """The commits between the two builds' pins whose code touches the operator, the ones that name it in the subject
        first, newest first. More than SUSPECTS: only those, and none when they are too many as well (a search is shorter
        then). A replay takes the ones its records hold a session for."""
        pl, ph, out = self.libs_of(low), self.libs_of(high), []
        for name in [n for n in LIBRARIES[self.case["backend"]] if n in moved and pl[n]["commit"] != ph[n]["commit"]]:
            line = self.sources.line(name, pl[name]["commit"], ph[name]["commit"])
            self.say(f"{name} {pl[name]['commit'][:9]} -> {ph[name]['commit'][:9]}: reading what its {len(line) - 1} commits change "
                     "(minutes the first time, when the clone fetches file contents on demand)")
            hits = self.sources.touching(name, [p for p in line if (p["step"] or {}).get("in")], self.case["operator"])
            self.say(f"  {len(hits)} touch '{self.case['operator']}', {sum(h['named'] for h in hits)} name it in the subject")
            self.state["touching"] = self.state.get("touching", {}) | {name: hits}
            out += [(name, h) for h in reversed(hits)]
        if self.route.replay:
            good, bad = (builds.label_of(builds.spec(self.facts[self.case[k]]["commit"], gpu=self.gpu())) for k in ("good", "bad"))
            return [(n, h) for n, h in out if self.route.has([good, self.name_without(self.facts[self.case["bad"]], n, h["sha"]), bad])]
        out.sort(key=lambda x: not x[1]["named"])
        if len(out) > SUSPECTS:
            out = [(n, h) for n, h in out if h["named"]]
        if len(out) > SUSPECTS:
            self.say(f"  {len(out)} are too many to try one by one: on with the search")
            return []
        return out

    def name_without(self, bad, name, commit):
        use = {} if name == "litert_lm" else self.own_pins(bad, name)
        return builds.label_of(builds.spec(bad["commit"], use, {name: commit}, self.gpu()))

    def take_out(self, good, bad, name, point):
        """The slow version without that one commit, in turns with the slow and the fast one. -> facts of the answer, or
        None when it cannot be asked."""
        a, b = self.own(good["commit"]), self.own(bad["commit"])
        mid = self.without(bad, name, point["sha"])
        if not (a and b and mid):
            return None
        def held(word, f):
            return f["midHigh"] / f["whole"] if word in ("after", "both") else 0.0
        question = f"{bad['label']} without {name} {point['sha'][:9]}: is the speed back"
        word, f = self.place(question + "?", a, mid, b)
        out = {"word": word, "facts": f, "arms": [a["label"], mid["label"], b["label"]], "note": mid.get("note"), "share": held(word, f)}
        out["cause"] = out["share"] >= judge.SIDE
        if out["cause"]:
            # a build can be fast for one whole session, and its launches do not show it: no commit is named on one session.
            # In a replay the second one has to be another session of the records
            self.route.skip = {s["session"] for s in self.state["steps"] if s["question"] == question + "?" and s.get("session")}
            try:
                word, g = self.place(question + " once more?", a, mid, b)
            finally:
                self.route.skip = set()
            if held(word, g) >= judge.SIDE:
                out.update(word=word, facts=g, share=held(word, g), first=f)
            else:
                out.update(word="unclear", share=0.0, cause=False, why="one session said that the speed is back, a second one did not")
        return out

    def part(self, name, point, d, whole):
        """A commit that is slower, but holds less than half of the drop: written down, never named as the cause."""
        words = f"{name} {point['sha'][:9]} (\"{point['subject']}\") holds {judge.pct(d):+.1f} % of the drop of {judge.pct(whole):+.1f} %: a part, not the cause"
        if words not in self.state["parts"]:
            self.state["parts"].append(words)
            self.say(f"  {words}")

    def found(self, good, bad, name, point, ends=None, out=None):
        """The end of the walk. A commit is named only when the slow version without it is fast again, by at least half of the
        drop. The session that led the search to it is not enough: a build that is slow for a whole session, by chance or for a
        reason of its own, leads the search to a commit beside it."""
        step = point["step"] or {}
        inside = self.sources.inside(name, point["sha"]) if step.get("in") else []
        out = out or (self.take_out(good, bad, name, point) if step.get("in") else None)
        text = f"{name} {point['sha']} ({point['date']}, {point['subject']})"
        more = {"line": name, "takeOut": out, "neighbours": [e["label"] for e in ends] if ends else None}
        if not out or out["word"] in ("unclear", "void"):
            why = ("the commit was taken out on the way, not brought in" if "out" in step else "it does not come out cleanly there" if not out
                   else out.get("why") or "that session was not clear")
            raise Ended("candidate", f"the search ended at {text}. It was not shown in {bad['label']} itself: {why}. It is a candidate, not named as "
                        "the cause", commits=[point], **more)
        if out["word"] == "before":
            raise Ended("candidate", f"the search ended at {text}, but {bad['label']} with it taken out has the same speed as before: it is not the cause, or "
                        "something later is a cause as well. It is not named", commits=[point], **more)
        f = out["facts"]
        if not out["cause"]:
            self.part(name, point, f["midHigh"], f["whole"])
            raise Ended("parts", f"no one commit was found that holds half of the drop of {judge.pct(f['whole']):+.1f} %; the largest step on the way is "
                        f"{judge.pct(f['midHigh']):+.1f} % at {text}", commits=[point], **more)
        if out["word"] == "both":
            self.leave_open(f"{judge.pct(f['lowMid']):+.1f} % of {judge.pct(f['whole']):+.1f} % stay without this commit: another part of the drop")
        raise Ended("commit" if len(inside) < 2 else "merge", text, point=point, inside=inside, proven=True, **more)

    # ------------------------------------------------------------ the whole way

    def run(self):
        self.load()
        try:
            self.go()
        except Ended as end:
            self.state["result"] = {"status": end.status, "words": end.words, "drop": self.drop, **end.more}
        except Needs as n:
            self.state["result"] = {"status": "waiting", "words": str(n), "drop": self.drop, "needs": n.labels}
        except Halt as h:
            self.state["result"] = {"status": "stopped", "stop": h.key, "words": h.words, "drop": self.drop}
        except (Unknown, builds.BuildError) as exc:
            self.state["result"] = {"status": "stopped", "stop": "route", "words": str(exc), "drop": self.drop}
        self.save()
        self.say(f"{self.state['result']['status']}: {self.state['result']['words']}")
        return self.state["result"]

    def go(self):
        good, bad = self.version(self.case["good"]), self.version(self.case["bad"])
        if good["label"] == bad["label"] or (good["commit"] and good["commit"] == bad["commit"]):
            raise Halt("usage", f"{good['label']} and {bad['label']} are one source" + (f" ({good['commit'][:9]})" if good["commit"] else "")
                       + ": there is no change between them to look for")
        self.returns(good, bad)
        self.recipe(good, bad)
        for f in (good, bad):
            if not f["commit"]:
                raise Halt("usage", f"{f['label']}: the commit it was built from is not on record")
        moved = self.pins(good, bad)
        try:
            low, high = self.releases(good, bad)
        except Needs as n:
            if not self.route.replay or not self.case.get("operator"):
                raise
            self.state["notes"].append(f"not narrowed by releases first: {n}")
            low, high = good, bad
        if self.case.get("operator"):
            for name, point in self.suspects(low, high, moved):
                out = self.take_out(good, bad, name, point)
                if out and out["cause"]:
                    self.found(good, bad, name, point, out=out)
                if out and out["share"]:
                    self.part(name, point, out["facts"]["midHigh"], out["facts"]["whole"])
                    continue
                self.say(f"  {name} {point['sha'][:9]}: " + ("does not come out of the newer version cleanly" if not out else "not the cause"
                                                               if out["word"] == "before" else "not clear"))
        name, point, a, b = self.commits(low, high)
        self.found(good, bad, name, point, (a, b))
