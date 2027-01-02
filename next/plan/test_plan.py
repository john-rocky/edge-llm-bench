"""Run the independent plan fixtures and replays serially."""
import itertools
import json
import math
import random
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))
from next.plan import plan

STAMP = "2026-12-29T12:00:00Z"


def spec(order, groups="", width=1, sid="first", base=""):
    rows = {}
    for at, name in enumerate(order, 1):
        group = next((g for g in groups.split() if name in g), name)
        asked = dict(key=name, future=[1, {"x": 0}], runtime="engine", release="v2", file="f",
                     file_mark="sha:f", model="m", task="chat", prompt_mark="sha:p", tokens=128,
                     processor="cpu", settings={})
        row = rows.setdefault(name, dict(id=name, asked=asked,
                                         wants=dict(numbers=["speed"], answer=True), group=group, launches=[]))
        row["launches"].append(dict(id=name + str(len(row["launches"])+1), at=at, passes=width))
    return dict(form=2, sitting=sid, made=STAMP, machine="m", why="test", rows=list(rows.values()), base=list(base))


def event(what, launch=None, **data):
    if launch:
        data["launch"] = launch
    return dict(what=what, at=STAMP, **data)


def record(sid, lid, count=1, **edits):
    item = dict(form=1, id=f"{sid}/{lid}", set=sid, launch=lid, runtime="engine", release="v2",
                file={"id": "f", "mark": "sha:f"}, model="m", task="chat", prompt_mark="sha:p", asked_tokens=128,
                broken=None, reply="yes", passes=[
                    dict(n=i, counts=True, values={"speed": {"v": 2.5, "how": "timed"}})
                    for i in range(1, count+1)])
    item.update(edits)
    return item


def sequence(doc):
    return [(r, p) for _, r, p in sorted((x["at"], r["id"], x["passes"])
            for r in doc["rows"] for x in r["launches"])]


class Sitting(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def start(self, doc):
        folder = self.root / doc["sitting"]
        self.assertEqual(plan.make(folder, doc), doc)
        return folder

    def send(self, folder, *events):
        for e in events:
            self.assertEqual(plan.append(folder, e), e)

    def finish(self, f, lid, count=1, how="ok", **edits):
        name = lid + ".json"
        (f / name).write_text(json.dumps(record(f.name, lid, count, **edits)))
        self.send(f, event("began", lid), event("ended", lid, records=[name], exit=int(how != "ok"), how=how))

    def omit(self, f, lid, never=False, why="no-file"):
        self.send(f, event("left-out", lid, code="unknown", why=why, never=never))

    def close(self, f):
        self.send(f, event("closed", how="abandoned"))

    def test_unrelated_object_has_no_id(self):
        d = spec("a")
        f = self.start(d)
        real = record(f.name, "a1")
        path = f / "0001.jsonl"
        other = {"id": real["id"] + "#1", "comment": "unrelated"}
        path.write_text("\n".join(map(json.dumps, [other, real])))
        self.send(f, event("ended", "a1", records=[path.name], how="ok", exit=0))
        score = plan.state(f)
        self.assertIn(path.name, str(score["notes"]))
        self.assertEqual(score["rows"]["a"]["good"], 1)
        self.assertEqual(plan.owed(d, [f])["a"]["state"], "done")
        path.write_text(json.dumps(other))
        self.close(f)
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 0)
        self.assertEqual(sequence(plan.again(d, [f])), [("a", 1)])

    def test_required_request_facts(self):
        for key in "runtime release file file_mark model task prompt_mark tokens processor settings".split():
            with self.subTest(key=key):
                d = spec("abba", "ab", sid=key)
                d["lines"] = {"task": {"prompt_mark": "v2", "tokens": 256}}
                del d["rows"][0]["asked"][key]
                self.assertIn("error", plan.make(self.root / key, d))
                self.assertIn("error", plan.owed(d, []))
                d["rows"][0]["asked"][key] = None
                self.start(d)        # what nobody knows is written down as null

    def test_matching_record(self):
        d = spec("a")
        f = self.start(d)
        self.finish(f, "a1")
        self.close(f)
        for key in ("form", "runtime", "release", "model", "task", "prompt_mark", "file"):
            for missing in (True, False):
                with self.subTest(key=key, missing=missing):
                    rec = record(f.name, "a1")
                    old = rec.pop(key)
                    if not missing:
                        rec[key] = {"id": "f", "mark": "different"} if key == "file" else "different"
                    (f / "a1.json").write_text(json.dumps(rec))
                    row = plan.state(f)["rows"]["a"]
                    self.assertEqual(row["good"], 0)
                    self.assertIn("file_mark" if key == "file" else key, row["why"])
                    self.assertIn("sha:f" if key == "file" else str(old), row["why"])
                    self.assertIn("missing" if missing else "different", row["why"])
                    self.assertEqual(plan.owed(d, [f])["a"]["state"], "owed")

        (f / "a1.json").write_text(json.dumps(record(f.name, "a1", file={"id": "f"}, release="v1")))
        why = plan.state(f)["rows"]["a"]["why"]
        self.assertEqual(why, "the record says release v1, the plan v2; the record says file_mark missing, the plan sha:f")

    def test_a_name_or_a_revision_does_not_prove_the_content(self):
        for asked, made, name, good in [("name:org/f", "sha:1", "f", 0), ("rev:org/f@1", "sha:1", "f", 0), ("sha:1", "sha:1", "f", 1),
                                        ("sha:1", "sha:2", "f", 0), ("name:org/f", "name:org/g", "f", 0),
                                        ("name:org/f", "sha:1", "g", 0), ("name:org/f", None, "f", 0), ("name:org/f", "1", "f", 0), (None, "sha:1", "f", 0), (None, "sha:1", "g", 0)]:
            with self.subTest(asked=asked, made=made, name=name):
                self.root = Path(tempfile.mkdtemp(dir=self.root))
                d = spec("a")
                d["rows"][0]["asked"].update(file="f", file_mark=asked)
                f = self.start(d)
                self.finish(f, "a1", file={"id": name, "mark": made})
                self.assertEqual(plan.state(f)["rows"]["a"]["good"], good)

    def test_a_reply_of_another_length_was_not_asked_for(self):
        for told, why in [(128, "all passes present"), (64, "the record says tokens 64, the plan 128"),
                          (None, "the record says tokens None, the plan 128"), ("gone", "the record says tokens missing, the plan 128")]:
            with self.subTest(told=told):
                self.root = Path(tempfile.mkdtemp(dir=self.root))
                d = spec("aa")
                f = self.start(d)
                self.finish(f, "a1")
                rec = record(f.name, "a2", asked_tokens=told)
                if told == "gone":
                    del rec["asked_tokens"]
                self.finish(f, "a2")
                (f / "a2.json").write_text(json.dumps(rec))
                row = plan.state(f)["rows"]["a"]
                self.assertEqual((row["good"], row["asked"], row["why"]), (2 if told == 128 else 1, 2, why))

    def test_a_preparation_is_neither_a_begin_nor_an_end(self):
        good = dict(exit=0, how="ok", began=STAMP)
        for told in (good, dict(good, exit=1, how="crashed")):
            self.root = Path(tempfile.mkdtemp(dir=self.root))
            f = self.start(spec("ab", "ab"))
            before = plan.state(f), plan.owed(spec("ab", "ab"), [f])
            self.assertEqual(plan.append(f, event("prepared", "a1", **told))["what"], "prepared")
            self.assertEqual((plan.state(f), plan.owed(spec("ab", "ab"), [f])), before)
            self.finish(f, "a1")
            plan.append(f, event("prepared", "b1", **told))
            self.assertEqual({k: v["state"] for k, v in plan.state(f)["rows"].items()}, dict(a="whole", b="not-reached"))
            self.finish(f, "b1")
            self.close(f)
            now = plan.state(f)
            self.assertEqual((now["groups"]["ab"]["state"], now["notes"]), ("whole", []))
        for wrong in (dict(good, exit=None), dict(good, how=""), dict(good, began=None), {"exit": 0, "how": "ok"}):
            with self.subTest(wrong=wrong):
                self.assertIn("error", plan.append(f, event("prepared", "a1", **wrong)))
        self.assertIn("error", plan.append(f, event("prepared", "nobody", **good)))

    def test_removal_does_not_count_as_a_launch(self):
        d = spec("ab")
        f = self.start(d)
        before = plan.state(f), plan.owed(d, [f])
        good = dict(digest="a"*64, bytes=123)
        self.send(f, event("removed", "a1", **good), event("removed", "b1", **good))
        self.assertEqual((plan.state(f), plan.owed(d, [f])), before)
        self.finish(f, "a1")
        self.omit(f, "b1", never=True)
        self.close(f)
        self.assertEqual("done", plan.owed(d, [f])["a"]["state"])
        self.assertEqual("given-up", plan.owed(d, [f])["b"]["state"])
        self.assertEqual([], plan.state(f)["notes"])
        for change in (dict(launch="unknown"), dict(digest="A"*64), dict(digest="a"*63), dict(bytes=-1),
                       dict(bytes=1.5), dict(bytes=True)):
            with self.subTest(change=change):
                self.assertIn("error", plan.append(f, dict(event("removed", "a1", **good), **change)))

    def test_a_program_of_ones_own_is_told_apart_by_its_content(self):
        d = spec("a")
        d["rows"][0]["asked"].update(release=None, program_mark="sha256:1")
        for i, (mark, good) in enumerate([("sha256:1", 1), ("sha256:2", 0), (None, 0)]):
            f = self.start(dict(d, sitting=f"s{i}"))
            self.finish(f, "a1", release=None, program_mark=mark)
            self.assertEqual(plan.state(f)["rows"]["a"]["good"], good)
        later = json.loads(json.dumps(d))
        later["rows"][0]["asked"]["program_mark"] = "sha256:2"
        self.assertEqual(plan.owed(d, [self.root / "s0"])["a"]["state"], "done")
        self.assertEqual(plan.owed(later, [self.root / "s0"])["a"]["state"], "owed")

    def test_all_reasons_in_launch_order(self):
        d = spec("aaab", "ab")
        d["rows"][0]["launches"].reverse()
        f = self.start(d)
        self.finish(f, "a2", 0, broken="no memory")
        self.finish(f, "a1", passes=[dict(n=n, counts=False, why=w) for n, w in
                                     enumerate(["built cache", "failed answer", "built cache"], 1)])
        self.omit(f, "a3", why="Drive missing.")
        self.finish(f, "b1", 0, broken="another row")
        self.close(f)
        why = "built cache; failed answer; no memory; Drive missing."
        score = plan.state(f)
        self.assertEqual(score["rows"]["a"]["why"], why)
        self.assertIn("failed answer", score["notes"])
        self.assertEqual(score["groups"]["ab"]["why"], why)
        self.assertEqual(plan.owed(d, [f])["ab"]["why"], why)

    def test_between_counted_passes(self):
        f = self.start(spec("a", width=2))
        passes = record(f.name, "a1", 3)["passes"]
        passes[1].update(counts=False, why="built cache")
        self.finish(f, "a1", passes=passes)
        got = plan.state(f)
        self.assertEqual(got["rows"]["a"]["good"], 2)
        self.assertIn("built cache", got["notes"])

    def test_latest_by_made(self):
        d = spec("a")
        for kind in ("fail", "never", "done", "busy", "gap"):
            with self.subTest(kind=kind):
                paths = []
                for sid, made, why in [("z", "2026-12-29T13:00:00+02:00", "no gpu"),
                                       ("a", "2026-12-29T12:00:00Z", "no disk")]:
                    f = self.start(dict(d, sitting=sid+kind, made=made))
                    paths.append(f)
                    if kind == "done":
                        self.finish(f, "a1")
                    elif kind == "fail":
                        self.finish(f, "a1", 0, broken=why)
                    elif kind != "busy":
                        self.omit(f, "a1", never=kind == "never", why=why)
                    if kind != "busy":
                        self.close(f)
                got = plan.owed(d, paths)["a"]
                self.assertEqual(got, plan.owed(d, reversed(paths))["a"])
                self.assertEqual(got["by"], "a"+kind)
                if kind in ("never", "fail", "gap"):
                    self.assertEqual(got["why"], "no disk")

    def test_empty_lines(self):
        f = self.start(spec("a"))
        (f / "events.jsonl").write_text("\n\n{}\n\n" + json.dumps(event("closed", how="done")))
        got = plan.state(f)
        self.assertEqual(got["closed"], "done")
        self.assertEqual(len(got["notes"]), 1)
        self.assertIn("events.jsonl line 3", got["notes"][0])

    def test_again_copies_lines_and_extras(self):
        d = spec("zaxba", "ab", base="z")
        d["lines"] = {"tasks": [{"id": "chat", "prompt": "keep this"}]}
        d["rows"][1]["launches"][0]["extra"] = [42]
        old = deepcopy(d)
        retry = plan.again(d, [], cannot=["x"])
        self.assertEqual(retry.get("lines"), d["lines"])
        self.assertEqual(retry["rows"][1]["launches"][0]["extra"], [42])
        retry["lines"]["tasks"].clear()
        self.assertEqual(d, old)
        self.assertEqual(sequence(retry), [(r, 1) for r in "zaba"])

    def test_file_name_beside_a_file_entry(self):
        d = spec("a")
        d["lines"] = dict(files=dict(f="model.gguf", g=dict(id="g", first_on=["other"])))
        for doc in (plan.make(self.root, d), plan.again(d, [])):
            self.assertNotIn("error", doc)
            self.assertEqual(doc["lines"]["files"], dict(f="model.gguf", g=dict(id="g")))
        self.assertIn("first_on", d["lines"]["files"]["g"])

    def test_plans_without_a_map_of_files(self):
        for n, lines in enumerate((dict(files={}, machine="desk"), dict(files=["model.gguf"]))):
            d = dict(spec("a"), lines=lines)
            for doc in (plan.make(self.root / str(n), d), plan.again(d, [])):
                self.assertNotIn("error", doc)
                self.assertEqual(lines, doc["lines"])

    def test_numeric_identity(self):
        d = spec("a")
        d["rows"][0]["asked"]["future"] = 1
        f = self.start(d)
        self.finish(f, "a1")
        for value, expected in [(1, "done"), (1.0, "owed"), (True, "owed"), ("1", "owed")]:
            d["rows"][0]["asked"]["future"] = value
            self.assertEqual(plan.owed(d, [f])["a"]["state"], expected)
        for bad in (True, 1.0, 42):
            (f / "a1.json").write_text(json.dumps(record(f.name, "a1", form=bad)))
            self.assertEqual(plan.state(f)["rows"]["a"]["good"], 0)

    def test_float_literals_and_wider_text(self):
        for literal, rounded in [("1e-400", 0.0), ("0.10000000000000001", 0.1)]:
            d = spec("a", sid=literal)
            asked = d["rows"][0]["asked"]
            asked["future"] = json.loads(literal)
            f = self.start(d)
            self.finish(f, "a1")
            asked["future"] = rounded
            self.assertEqual(plan.owed(d, [f])["a"]["state"], "done")
            asked["future"] = literal
            self.assertEqual(plan.owed(d, [f])["a"]["state"], "owed")
            path = f / "a1.json"
            path.write_text(path.read_text().replace("2.5", literal))
            self.assertEqual(plan.state(f)["rows"]["a"]["good"], int(rounded > 0))

    def test_nights_beside_other_work_use_up_no_try(self):
        d = spec("abab", "ab")
        def night(sid, ends, last="done"):
            f = self.start(dict(d, sitting=sid))
            for lid, how in ends.items():
                bad = dict(broken="Other programs") if how == "crowded" else {}
                self.finish(f, lid, count=int(how in ("ok", "crowded")), how=how, **bad)
            self.send(f, event("closed", how=last))
            return f
        ask = lambda *folders: plan.owed(d, folders)["ab"]
        loud = [night(f"loud{i}", dict(a1="crowded", b1="ok", a2="ok", b2="ok")) for i in range(3)]
        self.assertEqual((ask(*loud)["state"], ask(*loud)["tries"]), ("owed", 0))
        self.assertEqual(sequence(plan.again(d, loud)), sequence(d))
        cut = night("cut", dict(a1="crowded"), "abandoned")
        self.assertEqual(ask(*loud, cut)["tries"], 0)
        bad = [night(f"bad{i}", dict(a1="timeout", b1="ok", a2="ok", b2="ok")) for i in range(2)]
        self.assertEqual(ask(*bad)["state"], "given-up")
        both = [night(f"both{i}", dict(a1="crowded", b1="timeout", a2="ok", b2="ok")) for i in range(2)]
        self.assertEqual(ask(*both)["state"], "given-up")       # other work excuses no failure of its own
        self.assertEqual(ask(*loud, bad[0])["tries"], 1)

    def test_request_changes_split_success_and_exhaustion(self):
        d = spec("abba", "ab")
        d["lines"] = {"chat": {"tokens": 128, "prompt_mark": "sha:p"}}
        whole = self.start(d)
        for lid in ("a1", "b1", "b2", "a2"):
            self.finish(whole, lid)
        changed = deepcopy(d)
        changed["rows"][0]["asked"]["tokens"] = 256
        self.assertEqual(plan.owed(changed, [whole])["ab"]["state"], "busy")  # b still overlaps
        self.close(whole)
        failures = [self.start(dict(d, sitting=str(i))) for i in range(2)]
        for f in failures:
            self.send(f, event("began", "a1"))
            self.close(f)
        d["lines"]["chat"].update(prompt_mark="sha:q", tokens=256)
        self.assertEqual(plan.owed(d, [whole])["ab"]["state"], "done")
        self.assertEqual(plan.owed(d, failures)["ab"]["state"], "given-up")
        for key, value in [("prompt_mark", "sha:q"), ("tokens", 256), ("file_mark", "sha:g")]:
            changed = deepcopy(d)
            changed["rows"][0]["asked"][key] = value
            for paths in [[whole], failures]:
                debt = plan.owed(changed, paths)["ab"]
                self.assertEqual((debt["state"], debt["tries"]), ("owed", 0))
                self.assertEqual(sequence(plan.again(changed, paths)), sequence(d))

    def test_missing_is_different_from_null(self):
        d = spec("a")
        d["rows"][0]["asked"]["prompt_mark"] = None
        f = self.start(d)
        self.finish(f, "a1", prompt_mark=None)
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 1)
        rec = record(f.name, "a1")
        del rec["prompt_mark"]
        (f / "a1.json").write_text(json.dumps(rec))
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 0)

    def test_nonlaunch_beside_valid_record(self):
        f = self.start(spec("a"))
        good = record(f.name, "a1")
        path = f / "another.json"
        self.send(f, event("ended", "a1", records=["a.json", path.name], how="ok", exit=0))
        (f / "a.json").write_text(json.dumps(good))
        for bad in [dict(good, form=42), dict(good, passes=None), {"id": good["id"] + "#1"}]:
            path.write_text(json.dumps(bad))
            got = plan.state(f)
            self.assertEqual(got["rows"]["a"]["good"], 1)
            self.assertIn(path.name, str(got["notes"]))

    def test_each_pass_tells_its_own_reply(self):
        def sitting(name, change=lambda passes: None, reply="yes"):
            doc = spec("aa", sid=name, width=4)
            f = self.start(doc)
            for launch in ("a1", "a2"):
                passes = [dict(n=n, role="first" if n == 1 else "later", counts=True, reply="yes",
                               values={"speed": {"v": 2.5, "how": "timed"}}) for n in range(1, 5)]
                passes.append(dict(passes[-1], n=5, counts=False, wanted=False, why="Not counted by plan"))
                if launch == "a2": change(passes)
                self.finish(f, launch, passes=passes, reply=reply)
            self.send(f, event("closed", how="done"))
            return plan.state(f)["rows"]["a"]

        self.assertEqual(sitting("good"), dict(asked=8, good=8, state="whole", why="all passes present"))
        row = sitting("third-empty", lambda ps: ps[2].update(reply=None))
        self.assertEqual((row["good"], row["state"]), (7, "short"))
        self.assertIn("missing answer", row["why"])
        self.assertNotIn("by plan", row["why"])
        # the launch's one reply is no answer of a pass where the others tell their own
        row = sitting("not-told", lambda ps: ps[1].pop("reply"))
        self.assertEqual((row["good"], row["state"]), (7, "short"))
        # one that should have counted and did not is a gap, and its reason is said
        row = sitting("failed", lambda ps: ps[1].update(counts=False, why="the reply repeats itself"))
        self.assertEqual((row["good"], row["state"]), (7, "short"))
        self.assertIn("the reply repeats itself", row["why"])

    def test_mixed_and_missing_reply(self):
        f = self.start(spec("a"))
        passes = [dict(n=1, counts=False, why="built cache"), dict(n=2, counts=True)]
        self.finish(f, "a1", passes=passes)
        rec = record(f.name, "a1", passes=passes)
        del rec["reply"]
        (f / "a1.json").write_text(json.dumps(rec))
        score = plan.state(f)
        self.assertEqual(score["rows"]["a"]["why"], "built cache; missing or invalid speed; missing answer")
        self.assertIn("built cache", score["notes"])
        passes[1]["values"] = {"speed": {"v": 3}}
        (f / "a1.json").write_text(json.dumps(rec))
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 0)
        passes[1]["reply"] = "its own"      # A pass can supply its own reply when the launch has none.
        (f / "a1.json").write_text(json.dumps(rec))
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 1)

    def test_pass_id_uses_n_and_budget_uses_counted_order(self):
        f = self.start(spec("ab"))
        passes = record(f.name, "a1", 3)["passes"]
        passes[0].update(counts=False, why="warming up")
        self.finish(f, "a1", id="shared", passes=passes)
        self.finish(f, "b1", id="shared", passes=[dict(n=2, counts=False, why="failed answer")])
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 0)
        (f / "b1.json").write_text(json.dumps(record(f.name, "b1", id="distinct")))
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 1)
        passes[1]["values"] = {}
        (f / "a1.json").write_text(json.dumps(record(f.name, "a1", passes=passes)))
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 0)

    def test_recovery_names_bad_plan_in_every_answer(self):
        d = spec("abcd")
        f = self.start(d)
        self.finish(f, "a1")
        self.omit(f, "b1", True)
        self.close(f)
        other = self.start(spec("c", sid="live"))
        lost = self.start(dict(d, sitting="lost"))
        self.assertEqual(plan.owed(d, [lost])["d"]["state"], "busy")
        (lost / "plan.json").write_text("{")
        debt = plan.owed(d, [f, other, lost])
        self.assertEqual([debt[k]["state"] for k in "abcd"], ["done", "given-up", "busy", "owed"])
        self.assertTrue(all("lost cannot be read" in v["why"] for v in debt.values()))
        self.assertEqual(sequence(plan.again(d, [f, other, lost])), [("d", 1)])

    def test_end_without_begin_costs_nothing(self):
        d = spec("a")
        paths = []
        for sid in ("one", "two"):
            f = self.start(dict(d, sitting=sid))
            self.send(f, event("ended", "a1", records=[], how="crash", exit=1))
            self.close(f)
            paths.append(f)
        debt = plan.owed(d, paths)["a"]
        self.assertEqual((debt["state"], debt["tries"]), ("owed", 0))

    def test_duplicate_anywhere_and_shared_file(self):
        # A duplicate ID invalidates row a even when the duplicate belongs to an unrelated cache record.
        d = spec("ab", "ab")
        f = self.start(d)
        a, b = [record(f.name, lid, 1) for lid in ("a1", "b1")]
        path = f / "all.jsonl"
        path.write_text("\n".join(map(json.dumps, [a, dict(b, id=a["id"], set="foreign",
                    passes=[dict(n=1, counts=False, why="built cache")])])))
        self.send(f, event("ended", "a1", how="ok", exit=0, records=["all.jsonl"]))
        self.finish(f, "b1")
        self.assertEqual([r["good"] for r in plan.state(f)["rows"].values()], [0, 1])
        (f / "b1.json").write_text(json.dumps(dict(b, id=a["id"])))
        self.assertEqual(plan.state(f)["rows"]["b"]["good"], 0)
        g = self.start(dict(d, sitting="shared"))
        (g / path.name).write_text("\n".join(json.dumps(dict(r, set=g.name)) for r in (a, b)))
        for lid in ("a1", "b1"):
            self.send(g, event("ended", lid, how="ok", exit=0, records=[path.name, "./all.jsonl"]))
        self.assertEqual(plan.owed(d, [g])["ab"]["state"], "done")

    def test_one_session_must_complete_the_whole_group(self):
        # Rows a and b must finish in one group. An incomplete group abc or two separate groups cannot satisfy ab.
        d = spec("ab", "ab")
        f = self.start(spec("abc", "abc"))
        g = self.start(spec("ab", sid="split"))
        for h in (f, g):
            self.finish(h, "a1")
            self.finish(h, "b1")
            self.close(h)
        self.assertEqual(plan.owed(d, [g, f])["ab"]["state"], "owed")
        h = self.start(spec("abc", "abc", sid="complete"))
        for lid in ("a1", "b1", "c1"):
            self.finish(h, lid)
        self.assertEqual(plan.owed(d, [g, f, h])["ab"]["by"], "complete")

    def test_base_independent_and_local(self):
        # Each comparison needs its own successful machine check.
        self.assertIn("error", plan.make(self.root, spec("za", "za", base="z")))
        d = spec("za", base="z")
        f = self.start(d)
        self.finish(f, "z1")
        self.close(f)
        retry = plan.again(d, [f])
        self.assertEqual(sequence(retry), [("z", 1), ("a", 1)])
        g = self.start(retry)
        self.finish(g, "z1", 0, "crash")
        self.finish(g, "a1")
        self.close(g)
        self.assertEqual(plan.state(g)["base"], "open")
        self.assertEqual(plan.owed(d, [f, g])["a"]["state"], "owed")
        self.assertIn("crash", plan.state(g)["groups"]["a"]["why"])

    def test_every_list_that_holds_the_comparison_shares_its_tries(self):
        d = spec("abba", "ab")
        f = self.start(d)
        for lid in ("a1", "b1", "a2"):
            self.finish(f, lid)
        self.finish(f, "b2", 0, "timeout")
        self.close(f)
        self.assertEqual(plan.owed(d, [f, f])["ab"]["tries"], 1)
        parent = spec("xwyyxw", "xyw", sid="parent")         # the same turns of a and b, with a third row between them
        parent["made"] = "2026-12-29T13:00:00Z"
        for row, key in zip(parent["rows"], "awb"):
            row["asked"]["key"] = key
        g = self.start(parent)
        self.finish(g, "x1", 0, "timeout")
        self.close(g)
        for order in itertools.permutations([f, g]):
            self.assertEqual(plan.owed(d, order)["ab"],
                             dict(state="given-up", tries=2, why="timeout; launch 2 not reached", by="parent"))
            self.assertEqual(plan.again(d, order), {"why": "nothing owed"})
            self.assertEqual(plan.owed(d, order, 3)["ab"]["state"], "owed")
            self.assertEqual(plan.owed(parent, order)["xyw"]["tries"], 1)      # the first sitting did not hold all three

    def test_what_is_the_same_comparison(self):
        d = spec("zabba", "ab", base="z")
        def edit(what, order="zabba"):
            e = spec(order, "ab", sid=what, base="z")
            if what == "machine":
                e["machine"] = "another"
            elif what == "base":
                e["base"], e["rows"] = [], [r for r in e["rows"] if r["id"] != "z"]
                for at, x in enumerate(sorted((x for r in e["rows"] for x in r["launches"]), key=lambda x: x["at"]), 1):
                    x["at"] = at
            elif what in ("numbers", "answer"):
                for r in e["rows"]:
                    r["wants"][what] = {"numbers": [], "answer": False}[what]
            elif what == "future":
                e["rows"][1]["asked"]["future"] = [1, {"x": 1}]
            elif what == "same":
                for r in e["rows"]:
                    r["id"] += "-renamed"
                    r["group"] = {"ab": "another"}.get(r["group"], r["group"])
                e["base"] = ["z-renamed"]
            return e
        cases = [edit(w) for w in ("machine", "base", "numbers", "answer", "future", "same")] + [edit("turns", "zaabb")]
        for good in (True, False):
            for doc in cases:
                with self.subTest(what=doc["sitting"], good=good):
                    doc = dict(doc, sitting=f"{doc['sitting']}-{good}")
                    f = self.start(doc)
                    for r in doc["rows"]:
                        for x in r["launches"]:
                            self.finish(f, x["id"], int(good or r["id"][0] == "z"))
                    self.close(f)
                    got = plan.owed(d, [f])["ab"]
                    same = doc["sitting"].startswith("same")
                    self.assertEqual((got["state"], got["tries"]),
                                     ("done" if same and good else "owed", int(same and not good)))

    def test_a_check_that_cannot_start_holds_all(self):
        d = spec("zab", "ab", base="z")
        self.assertEqual(plan.again(d, [], cannot=["z"]), {"why": "what is owed cannot start now"})

    def test_a_cut_between_the_rows_uses_the_tries(self):
        d, folders = spec("ab", "ab"), []
        for i in range(2):
            f = self.start(dict(d, sitting=str(i)))
            self.finish(f, "a1")
            self.close(f)
            folders.append(f)
        self.assertEqual(plan.owed(d, folders)["ab"]["state"], "given-up")
        self.assertIn("not reached", plan.owed(d, folders)["ab"]["why"])

    def test_no_half_of_a_plan(self):
        folder = self.root / "torn"
        folder.mkdir()
        (folder / "plan.json.part").write_text("{")
        (folder / "events.jsonl").touch()
        self.assertEqual(plan.owed(spec("a"), [folder])["a"]["why"], "not measured yet")

    def test_kill_after_each_event(self):
        # Replay every log prefix. A begin alone earns no result but costs a try when the session closes.
        d = spec("abba", "ab")
        events = []
        for lid in ["a1", "b1", "b2", "a2"]:
            events.extend([event("began", lid), event("ended", lid, how="ok", exit=0, records=["all.jsonl"])])
        events.append(event("closed", how="done"))
        for n in range(len(events)+1):
            f = self.start(dict(d, sitting=f"s{n}"))
            (f / "all.jsonl").write_text("\n".join(json.dumps(record(f.name, lid, 1))
                                                   for lid in ["a1", "b1", "b2", "a2"]))
            self.send(f, *events[:n])
            self.assertEqual(sum(r["good"] for r in plan.state(f)["rows"].values()), n//2)
            self.assertEqual(plan.owed(d, [f])["ab"]["state"], "done" if n >= 8 else "busy")
            self.assertNotIn("rows", plan.again(d, [f]))
            self.close(f)
            self.assertEqual(plan.owed(d, [f])["ab"]["tries"], int(0 < n < 8))
            if n < 8:
                self.assertEqual(sequence(plan.again(d, [f])), sequence(d))
        self.assertEqual(plan.state(f)["closed"], "done")

    def test_writer_killed_at_each_boundary(self):
        # Stop a real writer before it can prepare another line, including after an omission.
        d = spec("ab")
        events = [event("began", "a1"), event("ended", "a1", exit=1, how="crash", records=["a.json"]),
                  event("left-out", "b1", code="busy", why="later", never=False),
                  event("closed", how="done")]
        answers = [("busy", "busy", "not-reached"), ("done", "busy", "not-reached"),
                   ("done", "busy", "left-out"), ("done", "owed", "left-out")]
        writer = """
from next.plan import plan
import json, sys
for e in json.loads(sys.argv[2]):
    if plan.append(sys.argv[1], e) != e:
        raise RuntimeError("append failed")
print("written", flush=True)
sys.stdin.readline()
"""
        for n, (a, b, status) in enumerate(answers, 1):
            f = self.start(dict(d, sitting="writer" + str(n)))
            (f / "a.json").write_text(json.dumps(record(f.name, "a1", 1)))
            command = [sys.executable, "-B", "-c", writer, str(f), json.dumps(events[:n])]
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=ROOT) as child:
                try:
                    self.assertEqual(child.stdout.readline().strip(), b"written")
                finally:
                    child.kill()
                    child.wait()
            debt = plan.owed(d, [f])
            self.assertEqual((debt["a"]["state"], debt["b"]["state"]), (a, b))
            self.assertEqual(plan.state(f)["rows"]["b"]["state"], status)

    def test_cut_four_way_and_interleaved_order(self):
        # Row a completed six of eight passes, so retry all four rows in its group and the base check.
        d = spec("zaxbcddcba", "abcd", 4, base="z")
        f = self.start(d)
        for r in d["rows"]:
            for x in r["launches"]:
                self.finish(f, x["id"], 2 if x["id"] == "a2" else 4, "timeout")
        self.close(f)
        self.assertEqual([v["good"] for v in plan.state(f)["rows"].values()], [4, 6, 4, 8, 8, 8])
        self.assertEqual(sequence(plan.again(d, [f])), [(k, 4) for k in "zabcddcba"])

    def test_separate_successes_and_later_complete_comparison(self):
        d = spec("ab", "ab")
        folders = []
        for k in "ab":
            f = self.start(dict(d, sitting=k))
            self.finish(f, k+"1")
            self.finish(f, ("a" if k == "b" else "b")+"1", 0, "timeout")
            self.close(f)
            folders.append(f)
        self.assertEqual(plan.owed(d, folders)["ab"]["state"], "given-up")
        self.assertEqual(plan.owed(d, folders)["ab"]["tries"], 2)
        g = self.start(dict(d, sitting="later"))
        for k in "ab":
            self.finish(g, k+"1")
        for order in itertools.permutations(folders + [g]):
            self.assertEqual(plan.owed(d, order, tries=1)["ab"]["state"], "done")

    def test_a_row_that_the_chip_cannot_run_is_no_gap_of_its_group(self):
        why = "llama.cpp's gpu needs an Adreno, this phone has a Tensor G3"
        def left(f, lid, code="chip", never=True):
            self.send(f, event("left-out", lid, code=code, why=why, never=never))
        def sitting(name, *steps, base=""):
            f = self.start(spec("zabab" if base else "abab", "ab", sid=name, base=base))
            if base: self.finish(f, "z1")
            for step in steps: step(f)
            self.send(f, event("closed", how="done"))
            return f
        ours = [lambda f: self.finish(f, "a1"), lambda f: self.finish(f, "a2")]
        out = [lambda f: left(f, "b1"), lambda f: left(f, "b2")]
        ask = lambda *folders: plan.owed(spec("abab", "ab", sid="wanted"), folders)["ab"]

        f = sitting("one-left", *ours, *out)
        self.assertEqual(plan.state(f)["groups"]["ab"], dict(state="whole", why=why))
        self.assertEqual(plan.state(f)["rows"]["b"]["state"], "left-out")
        self.assertEqual((ask(f)["state"], ask(f)["by"]), ("done", "one-left"))
        self.assertIn("why", plan.again(spec("abab", "ab", sid="wanted"), [f]))

        f = sitting("short", ours[0], *out)         # what is missing is the other row's
        self.assertEqual(plan.state(f)["groups"]["ab"]["state"], "open")
        self.assertNotIn(why, plan.state(f)["groups"]["ab"]["why"])
        self.assertEqual(ask(f)["state"], "owed")

        f = sitting("none-left", lambda f: left(f, "a1"), lambda f: left(f, "a2"), *out)
        self.assertEqual(plan.state(f)["groups"]["ab"], dict(state="open", why=why))
        self.assertEqual((ask(f)["state"], ask(f)["why"]), ("given-up", why))

        # another word, or an answer that may change, is what it was
        f = sitting("other", *ours, lambda f: left(f, "b1", "no-file"), lambda f: left(f, "b2", "no-file"))
        self.assertEqual((plan.state(f)["groups"]["ab"]["state"], ask(f)["state"]), ("open", "given-up"))
        f = sitting("later", *ours, lambda f: left(f, "b1", never=False), lambda f: left(f, "b2", never=False))
        self.assertEqual((plan.state(f)["groups"]["ab"]["state"], ask(f)["state"]), ("open", "owed"))
        # a row that did run was not kept out by the chip
        f = sitting("ran", *ours, lambda f: self.finish(f, "b1"), out[1])
        self.assertEqual((plan.state(f)["groups"]["ab"]["state"], ask(f)["state"]), ("open", "given-up"))

    def test_a_row_whose_program_cannot_load_the_file(self):
        """The rows beside it are whole without it. Alone, or as one of two releases that are held against each other, it is given up at once."""
        why = "mlx-lm 0.32.2 cannot load this model: Model type new not supported."
        def sitting(name, *ours, both=False, changed=None):
            doc = spec("abab", "ab", sid=name)
            if changed: doc["rows"][1]["asked"].update(changed)
            f = self.start(doc)
            for lid in ours: self.finish(f, lid)
            for row in "ab" if both else "b":
                self.send(f, event("began", row + "1"), event("ended", row + "1", exit=1, how="cannot_load", why=why, records=[]),
                          event("left-out", row + "2", code="cannot_load", why=why, never=True))
            self.send(f, event("closed", how="done"))
            return f
        ask = lambda f, **changed: plan.owed(dict(plan._read(Path(f))[0], sitting="wanted"), [f])["ab"]
        f = sitting("beside", "a1", "a2")
        state = plan.state(f)
        self.assertEqual((state["groups"]["ab"], state["rows"]["b"]["state"], state["unread"], state["notes"]), (dict(state="whole", why=why), "short", {"b": why}, []))
        self.assertEqual(ask(f)["state"], "done")
        self.assertEqual(ask(sitting("short", "a1"))["state"], "owed")      # the other row still misses a launch
        f = sitting("alone", both=True)
        self.assertEqual((plan.state(f)["groups"]["ab"]["state"], ask(f)["state"], ask(f)["why"]), ("open", "given-up", why))
        other = dict(release="another release")
        f = sitting("releases", "a1", "a2", changed=other)
        self.assertEqual((plan.state(f)["groups"]["ab"]["state"], ask(f)["state"], ask(f)["why"]), ("open", "given-up", why))

    def test_what_is_owed_beside_a_row_that_the_chip_cannot_run(self):
        wanted = spec("abab", "ab", sid="wanted")
        def sitting(doc, cpu):
            f = self.start(doc)
            for row in doc["rows"]:
                for launch in row["launches"]:
                    if row["id"] == "b": self.send(f, event("left-out", launch["id"], code="chip", why="no Adreno here", never=True))
                    elif launch["id"] in cpu: self.finish(f, launch["id"])
            self.send(f, event("closed", how="done"))
            return f
        first = sitting(spec("abab", "ab", sid="first"), ["a1"])
        self.assertEqual(plan.owed(wanted, [first])["ab"]["state"], "owed")
        more = plan.again(wanted, [first])          # the whole group in its order, the row of the chip too: the same comparison
        self.assertEqual(sequence(more), sequence(wanted))
        self.assertEqual([r["asked"] for r in more["rows"]], [r["asked"] for r in wanted["rows"]])
        second = sitting(more, ["a1", "a2"])        # the runner says once more what the chip cannot run, and starts nothing for it
        self.assertEqual(plan.state(second)["groups"]["ab"], dict(state="whole", why="no Adreno here"))
        owed = plan.owed(wanted, [first, second])["ab"]
        self.assertEqual((owed["state"], owed["by"]), ("done", more["sitting"]))
        self.assertEqual(plan.again(wanted, [first, second]), {"why": "nothing owed"})

    def test_a_check_that_the_chip_cannot_run_ends_every_group(self):
        f = self.start(spec("za", sid="base", base="z"))
        self.send(f, event("left-out", "z1", code="chip", why="no such chip", never=True))
        self.finish(f, "a1")
        self.send(f, event("closed", how="done"))
        self.assertEqual(plan.state(f)["groups"]["a"]["state"], "open")
        self.assertEqual(plan.owed(spec("za", sid="wanted", base="z"), [f])["a"]["state"], "given-up")

    def test_base_never_and_payload_owed(self):
        # Base groups are judged independently. A new sitting must always carry its checks.
        d = spec("za", base="z")
        f = self.start(d)
        self.omit(f, "z1", True)
        self.close(f)
        self.assertEqual({g: v["state"] for g, v in plan.owed(d, [f]).items()}, {"a": "given-up"})
        self.assertEqual(plan.again(d, [f]), {"why": "nothing owed"})

    def test_the_record_of_a_whole_launch(self):
        whole = record("0", "a1", 3)["passes"]
        whole[0].update(counts=False, why="it built a cache")
        cases = [({}, "whole", 2, ""), ({"broken": "The program ended with 139"}, "short", 0, "ended with 139"),
                 ({"set": "old"}, "short", 0, ""), ({"reply": ""}, "short", 0, "answer"), ({"reply": None}, "short", 0, "answer"),
                 ({"passes": whole[:2]}, "short", 1, "it built a cache"), ({"passes": whole[1:] + whole[1:]}, "short", 0, ""),
                 ({"passes": None}, "short", 0, ""), ({"passes": [{}]}, "short", 0, ""),
                 ({"passes": [dict(p, values={}) for p in whole[1:]]}, "short", 0, "speed"),
                 ({"passes": [dict(p, values={"speed": {"v": 0}}) for p in whole[1:]]}, "short", 0, "speed")]
        for i, (edits, state, good, why) in enumerate(cases):
            with self.subTest(edits=edits):
                f = self.start(spec("a", width=2, sid=str(i)))
                (f / "0001.json").write_text(json.dumps(dict(record(str(i), "a1", passes=whole), **edits)))
                self.send(f, event("began", "a1"), event("ended", "a1", records=["0001.json"], exit=0, how="ok"))
                got = plan.state(f)
                self.assertEqual((got["rows"]["a"]["state"], got["rows"]["a"]["good"]), (state, good))
                self.assertIn(why, got["rows"]["a"]["why"])

    def launches(self, edits, order="ab", width=1):
        """Sitting "s": each launch writes the runner's record of a whole launch, changed as told."""
        f = self.start(spec(order, width=width, sid="s"))
        for lid in [x["id"] for r in spec(order)["rows"] for x in r["launches"]]:
            self.finish(f, lid, width, **edits.get(lid, {}))
        return f

    def test_a_damaged_pass_hides_no_id(self):
        good = dict(n=1, counts=True, values={"speed": {"v": 2.5}})
        for i, passes in enumerate([[good], [good, {}], [good, {"n": 2, "counts": True, "values": {"speed": {}}}], [good, None]]):
            with self.subTest(i=i):
                self.root = Path(tempfile.mkdtemp(dir=self.root))
                rows = plan.state(self.launches({"a1": {"id": "same"}, "b1": {"id": "same", "passes": passes}}))["rows"]
                self.assertEqual((rows["a"]["good"], rows["b"]["good"]), (0, 0))

    def test_no_id_is_made_up_and_no_value_stops_the_rest(self):
        good = dict(n=1, counts=True, values={"speed": {"v": 2.5}})
        edits = [{"id": None}, {"id": ""}, {"passes": [dict(good, n=None)]}, {"passes": 7}, {"passes": []}]
        edits += [{"passes": [dict(good, values={"speed": {"v": v}})]} for v in (-1, 0, True, "3", None)]
        for edit in edits:
            with self.subTest(edit=edit):
                self.root = Path(tempfile.mkdtemp(dir=self.root))
                rows = plan.state(self.launches({"a1": edit}))["rows"]
                self.assertEqual((rows["a"]["good"], rows["b"]["good"]), (0, 1))
        self.root = Path(tempfile.mkdtemp(dir=self.root))
        rows = plan.state(self.launches({"a1": {"passes": [dict(good, values={"speed": {"v": 10 ** 400}})]}}))["rows"]
        self.assertEqual([rows[k]["good"] for k in "ab"], [1, 1])

    def test_the_words_of_the_runner_come_back(self):
        f = self.launches({"a1": {"broken": "no memory", "passes": []}, "b1": {"broken": "it stopped", "reply": None}})
        rows = plan.state(f)["rows"]
        self.assertEqual("no memory", rows["a"]["why"])
        self.assertEqual("it stopped", rows["b"]["why"])

    def test_a_check_that_never_works_ends_every_group(self):
        d = spec("zxab", "ab", base="z")
        first = plan.again(d, [], cannot=iter(["a"]))
        self.assertEqual(sequence(first), [("z", 1), ("x", 1)])
        f = self.start(first)
        self.omit(f, "z1", True)
        self.close(f)
        self.assertEqual({v["state"] for v in plan.owed(d, [f]).values()}, {"given-up"})
        self.assertEqual(plan.again(d, [], cannot=iter(["z"])), {"why": "what is owed cannot start now"})

    def test_failing_base_uses_the_tries(self):
        d = spec("za", base="z")
        folders = []
        for i in range(2):
            f = self.start(dict(d, sitting=str(i)))
            self.finish(f, "z1", 0, "crash")
            self.finish(f, "a1")
            self.close(f)
            folders.append(f)
            got = plan.owed(d, folders)["a"]
            self.assertEqual((got["state"], got["tries"]), (("owed", 1), ("given-up", 2))[i])
        self.assertIn("crash", got["why"])

    def test_what_cannot_start_now_waits(self):
        d = spec("zabc", "bc", base="z")
        self.assertEqual(sequence(plan.again(d, [], cannot=["b"])), [("z", 1), ("a", 1)])
        self.assertEqual(plan.again(d, [], cannot=["a", "c"]), {"why": "what is owed cannot start now"})
        self.assertEqual(plan.owed(d, [])["bc"]["state"], "owed")

    def test_one_broken_folder_stops_nothing(self):
        d = spec("ab")
        f = self.start(d)
        self.finish(f, "a1")
        self.close(f)
        broken = self.root / "broken"
        broken.mkdir()
        (broken / "plan.json").write_text("{")
        got = plan.owed(d, [broken, f])
        self.assertEqual({g: v["state"] for g, v in got.items()}, {"a": "done", "b": "owed"})
        self.assertTrue(all("broken cannot be read" in v["why"] for v in got.values()))

    def test_busy_precedence_no_attempt_for_admission(self):
        d = spec("ab", "ab")
        folders = [self.start(dict(d, sitting=str(i))) for i in range(3)]
        a, b, c = folders
        self.close(a)
        self.close(b)
        self.assertEqual(plan.owed(d, [a, b])["ab"]["tries"], 0)
        self.omit(c, "a1", True, "never available")
        for paths in itertools.permutations(folders):
            self.assertEqual(plan.owed(d, paths)["ab"]["state"], "busy")
        self.close(c)
        self.assertEqual(plan.owed(d, folders)["ab"]["state"], "given-up")

    def test_journal_recovery_and_first_end(self):
        # Broken bytes and bad event shapes each consume one line only.
        d = spec("ab")
        f = self.start(d)
        log = f / "events.jsonl"
        log.unlink()
        self.assertIn("events.jsonl", str(plan.state(f)["notes"]))
        self.send(f, event("began", "a1"))
        with log.open("ab") as out:
            out.write(b'{}\n\xff\n{"unfinished"')
        self.finish(f, "a1", how="stopped")
        self.send(f, event("ended", "a1", records=[], exit=1, how="other"))
        self.omit(f, "b1")
        self.close(f)
        score = plan.state(f)
        for i in (2, 3, 4):
            self.assertIn(f"events.jsonl line {i}", str(score["notes"]))
        self.assertEqual(score["rows"]["a"]["good"], 1)
        self.assertEqual(sequence(plan.again(d, [f])), [("b", 1)])

    def test_fresh_folder_and_binding(self):
        # Ignore launches from a previous measurement session.
        d = spec("ab")
        (self.root / "old.json").touch()
        self.assertIn("error", plan.make(self.root, d))
        f = self.start(d)
        self.assertIn("error", plan.make(f, d))
        self.finish(f, "a1", set="old")
        self.finish(f, "b1", launch="a1")
        self.assertEqual([x["good"] for x in plan.state(f)["rows"].values()], [0, 0])

    def test_only_requested_outputs(self):
        d = spec("a")
        d["rows"][0]["wants"] = dict(numbers=[], answer=False)
        f = self.start(d)
        rec = record(f.name, "a1", passes=[dict(counts=True, n=1)])
        del rec["reply"]
        (f / "a.json").write_text(json.dumps(rec))
        self.send(f, event("ended", "a1", records=["a.json"], how="ok", exit=0))
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 1)
        self.close(f)
        self.assertEqual(plan.owed(spec("a"), [f])["a"]["state"], "owed")

    def test_bad_passes_and_broken_files(self):
        f = self.start(spec("a"))
        path = f / "a1.jsonl"
        self.send(f, event("ended", "a1", records=[path.name], how="ok", exit=0))
        rec = record(f.name, "a1")
        good = rec["passes"][0]
        bad = [dict(good, counts=1), dict(good, n=True), dict(good, n=[]),
               dict(good, values=None), dict(good, values={"speed": 3})]
        bad.extend(dict(good, values={"speed": {"v": v}}) for v in [math.nan, math.inf])
        for item in bad:
            path.write_text(json.dumps(dict(rec, passes=[item])))
            self.assertEqual(plan.state(f)["rows"]["a"]["good"], 0, item)
        path.write_text(json.dumps(rec) + "\n" + json.dumps(dict(rec, id="other")))
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 0)
        path.write_bytes(b"\xff\nnull\n" + json.dumps(rec).encode())
        self.assertEqual(plan.state(f)["rows"]["a"]["good"], 1)
        path.unlink()
        self.assertIn(path.name, str(plan.state(f)["notes"]))
        (f / "plan.json").write_bytes(b"\xff")
        for result in [plan.state(f), plan.append(f, {}), plan.make(None, None), plan.owed(None, None)]:
            self.assertIn("error", result)

    def test_cache_and_comparison_even_on_normal_exit(self):
        # Two of the six passes for row b built the cache. Only four count, so retry the group.
        d = spec("aabbcc", "abc", 3)
        f = self.start(d)
        for lid in ["a1", "a2", "b1", "b2", "c1", "c2"]:
            passes = record(f.name, lid, 3)["passes"]
            if lid.startswith("b"):
                passes[1].update(counts=False, why="built cache")
            self.finish(f, lid, passes=passes)
        self.close(f)
        self.assertEqual(plan.state(f)["rows"]["b"]["good"], 4)
        self.assertIn("cache", plan.state(f)["groups"]["abc"]["why"])
        self.assertEqual(sequence(plan.again(d, [f])), sequence(d))

    def test_mixed_omissions_and_beside_release(self):
        # Row p is complete and can be skipped. Omitting unavailable row c does not use a retry.
        d = spec("zabcp", "ab", base="z")
        f = self.start(d)
        self.finish(f, "z1")
        self.finish(f, "p1")
        self.finish(f, "a1", 0)
        self.omit(f, "c1")
        self.close(f)
        again = plan.again(d, [f])
        self.assertEqual(sequence(again), [(k, 1) for k in "zabc"])
        self.assertEqual([x["at"] for r in again["rows"] for x in r["launches"]], [1, 2, 3, 4])
        g = self.start(again)
        for lid in ["z1", "a1", "b1"]:
            self.finish(g, lid)
        self.omit(g, "c1")
        self.close(g)
        self.assertEqual(sequence(plan.again(d, [f, g])), [("z", 1), ("c", 1)])
        self.assertEqual(plan.owed(d, [f, g])["c"]["tries"], 0)

    def test_asked_and_budgets_are_exact(self):
        d = spec("abba", "ab", 2)
        f = self.start(spec("ab", "ab", 4))
        for lid in ["a1", "b1"]:
            self.finish(f, lid, 4)
        self.assertEqual(plan.owed(d, [f])["ab"]["state"], "owed")
        for field, value in [("asked", d["rows"][1]["asked"]), ("launches", []), ("wants", {})]:
            broken = deepcopy(d)
            broken["rows"][0][field] = value
            self.assertIn("error", plan.make(self.root, broken))
        self.assertEqual(plan.again(d, [])["rows"], d["rows"])

    def test_commands(self):
        def call(cmd, *args, code=0, direct=False):
            program = [str(Path(__file__).with_name("__main__.py").resolve())] if direct else ["-m", "next.plan"]
            p = subprocess.run([sys.executable, "-B", *program, cmd, *args], text=True, capture_output=True,
                               cwd=self.root if direct else ROOT)
            self.assertEqual(p.returncode, code, p.stderr + p.stdout)
            self.assertEqual(len(p.stdout.splitlines()), 1)
            return json.loads(p.stdout)
        f = self.root / "shell"
        call("wrong", f, code=2)
        call("make", f, "{", code=2)
        self.assertIn("error", call("state", f, direct=True))
        call("make", f, json.dumps(spec("ab")))
        call("began", f, '{"launch":"a1"}')
        call("ended", f, '{"launch":"a1","exit":1,"how":"crash","records":[]}')
        call("left-out", f, '{"launch":"b1","code":"other","why":"x","never":false}')
        call("closed", f, '{"how":"done"}', direct=True)
        self.assertEqual(call("state", f)["closed"], "done")
        self.assertEqual(call("owed", f, "--tries", "1", f)["a"]["state"], "given-up")
        self.assertEqual(sequence(call("again", f / "plan.json", f, direct=True)), [("a", 1), ("b", 1)])


def reference(doc, events, files):
    """Enumerate every requested slot and search the raw files for its witness."""
    terminals = {}
    for e in events:
        if e["what"] in ("ended", "left-out") and e["launch"] not in terminals:
            terminals[e["launch"]] = e
    named = {name for e in terminals.values() for name in e.get("records", [])}
    ids = [(r["id"], p["n"]) for name in named for r in files[name]
           if type(r.get("form")) is int and r["form"] == 1
           for p in r["passes"] if type(p.get("n")) is int and p["n"] > 0]

    def matches(r, request):
        if type(r.get("form")) is not int or r["form"] != 1:
            return False
        for key in ["model", "task", "prompt_mark", "runtime", "release"]:
            if key not in r or repr(r[key]) != repr(request[key]):
                return False
        return r["file"]["mark"] == request["file_mark"] and not r["broken"]

    result = {}
    for row in doc["rows"]:
        total = good = 0
        omitted = reached = began = never = False
        for x in row["launches"]:
            lid = x["id"]
            end = terminals.get(lid, {})
            started = any(e["what"] == "began" and e["launch"] == lid for e in events)
            began |= started
            never |= end.get("never", False)
            omitted |= end.get("what") == "left-out"
            reached |= end.get("what") == "ended" or started and not end
            for i in range(1, x["passes"] + 1):
                total += 1
                candidates = []
                for name in set(end.get("records", [])):
                    for r in files[name]:
                        if r["set"] != doc["sitting"] or r["launch"] != lid or not matches(r, row["asked"]):
                            continue
                        counted = [p for p in r["passes"] if p.get("counts") is True]
                        if len(counted) >= i:
                            candidates.append((r, counted[i-1]))
                if len(candidates) != 1:
                    continue
                r, p = candidates[0]
                if ids.count((r["id"], p.get("n"))) != 1:
                    continue
                if row["wants"]["answer"] and not (r.get("reply") or "").strip():
                    continue
                values = [p.get("values", {}).get(k, {}).get("v") for k in row["wants"]["numbers"]]
                if all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in values):
                    good += 1
        status = "whole" if good == total else "short" if reached else "left-out" if omitted else "not-reached"
        result[row["id"]] = (total, good, status, began, never)
    base = all(result[r][2] == "whole" for r in doc["base"])
    groups = {r["group"]: base and all(result[m["id"]][2] == "whole" for m in doc["rows"]
                                       if m["group"] == r["group"]) for r in doc["rows"]}
    closed = next((e["how"] for e in events if e["what"] == "closed"), None)
    return result, groups, base, closed


def reference_debt(wanted, history, limit):
    """Written without a look at the program: walk through each order place by place and compare what stands there."""
    def text(row):
        widths = [x["passes"] for x in sorted(row["launches"], key=lambda x: x["at"])]
        return repr((sorted(row["asked"].items(), key=str), sorted(row["wants"]["numbers"]), row["wants"]["answer"], widths))

    def walk(rows):
        turns = {x["at"]: text(r) for r in rows for x in r["launches"]}
        return [turns[at] for at in sorted(turns)]

    def place(doc):
        return doc["machine"], sorted(text(r) for r in doc["rows"] if r["id"] in doc["base"])

    answer = {}
    for group in {r["group"] for r in wanted["rows"] if r["id"] not in wanted["base"]}:
        want = walk([r for r in wanted["rows"] if r["group"] == group])
        done, busy, permanent, failures, holds = [], [], [], [], []
        for d, (scores, groups, _, closed) in history:
            if place(d) != place(wanted):
                continue
            shared = [r for r in d["rows"] if text(r) in want]
            if any(scores[b][4] for b in d["base"]) or any(scores[r["id"]][4] for r in shared):
                permanent.append(d)
            if shared and closed is None:
                busy.append(d)
            for g in groups:
                if walk([r for r in shared if r["group"] == g]) == want:
                    holds.append(d)
                    if groups[g]:
                        done.append(d)
                    elif closed and any(scores[r["id"]][3] for r in shared):
                        failures.append(d)
        stops = permanent + (failures if len(failures) >= limit else [])
        for state, choices in [("done", done), ("busy", busy), ("given-up", stops), ("owed", holds)]:
            if choices or state == "owed":
                # Generated timestamps are UTC to whole seconds and distinct.
                by = max(choices, key=lambda d: d["made"])["sitting"] if choices else None
                answer[group] = state, len(failures), by
                break
    return answer


def random_history(rng, wanted, number, draws):
    doc = deepcopy(wanted)
    doc["sitting"] = str(number)
    doc["made"] = f"2026-12-29T12:00:{10-number:02d}Z"
    doc["rows"] = [r for r in doc["rows"] if r["id"] in doc["base"] or rng.random() < .85] or doc["rows"]
    order = [x for r in doc["rows"] for x in r["launches"]]
    order.sort(key=lambda x: x["at"])
    if not rng.randrange(3):
        rng.shuffle(order)
    if not rng.randrange(8):
        doc["machine"] = "another"
    if doc["base"] and not rng.randrange(8):
        doc["base"] = []
    if not rng.randrange(8):
        rng.choice(doc["rows"])["wants"]["answer"] = bool(rng.randrange(2))
    for i, launch in enumerate(order, 1):
        launch["at"] = i
        if rng.random() < .03:
            launch["passes"] += 1
    events, files = [], {"a.jsonl": [], "b.jsonl": []}
    for r in doc["rows"]:
        if r["id"] not in doc["base"]:
            r["id"] += "local"
            if rng.randrange(4) == 0:
                r["group"] = "shared"
        for x in r["launches"]:
            lid = x["id"]
            action = rng.choice(["none", "begin", "skip"] + ["end"] * rng.choice([5, 60]))
            if action == "none":
                continue
            if action == "skip":
                events.append(event("left-out", lid, code="new", why="later", never=not rng.randrange(4)))
                continue
            if rng.randrange(5) or action == "begin":
                events.append(event("began", lid))
            if action == "begin":
                continue
            name = rng.choice(list(files))
            events.append(event("ended", lid, records=[name], how="crash", exit=1))
            if not rng.randrange(5):
                events.append(event("ended", lid, records=[], how="ok", exit=0))
            rec = record(doc["sitting"], lid, x["passes"])
            passes = rec["passes"]
            kind = rng.choice(["release", "broken", "multiple", "foreign", "equal", "zero", "no reply",
                               "short", "no n", "boolean", "no counts", "missing", "other file"] + ["good"] * 32)
            draws[kind] += 1
            if kind == "release":
                rec["release"] = "v1"
            elif kind == "broken":
                rec["broken"] = "out of memory"
            elif kind == "multiple":
                files[name].append(dict(rec, id=lid + "-second", passes=passes[:1]))
            elif kind == "foreign":
                rec["set"] = "old"
            elif kind == "equal":
                files[name].append(dict(rec, set="old"))
            elif kind == "zero":
                passes[0]["values"]["speed"]["v"] = 0
            elif kind == "no reply":
                del rec["reply"]
            elif kind == "short":
                passes.pop()
            elif kind == "no n":
                del passes[0]["n"]
            elif kind == "boolean":
                passes[0]["values"]["speed"]["v"] = True
            elif kind == "no counts":
                del passes[0]["counts"]
            elif kind == "missing":
                del rec["prompt_mark"]
            elif kind == "other file":
                name = "b.jsonl" if name == "a.jsonl" else "a.jsonl"
            if len(passes) > 1 and not rng.randrange(3):
                passes.insert(rng.randrange(1, len(passes)), dict(counts=False, why="warming up"))
                for n, item in enumerate(passes, 1):
                    item["n"] = n
                draws["between"] += 1
            files[name].append(rec)
    if events:
        events.append(rng.choice(events))
    if rng.randrange(4):
        events.append(event("closed", how="stopped"))
    return doc, events, files


class RandomCases(unittest.TestCase):
    def test_thousand(self):
        rng, seen, draws = random.Random(29122026), Counter(), Counter()
        for case in range(1000):
            names = "abcd"[:rng.randint(1, 4)]
            order = names + "".join(rng.sample(names, rng.randint(0, len(names))))
            wanted = spec(order, rng.choice(["", "bc", "bcd"]), rng.randint(1, 3),
                          base=rng.choice(["a", ""]))
            for row in wanted["rows"]:
                row["wants"] = dict(numbers=rng.choice([[], ["speed"]]), answer=bool(rng.randrange(2)))
            histories = [random_history(rng, wanted, n, draws) for n in range(rng.randint(1, 3))]
            limit = rng.randint(1, 3)
            expected = [(d, reference(d, events, files)) for d, events, files in histories]
            debt = reference_debt(wanted, expected, limit)
            seen.update(v[0] for v in debt.values())
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                folders = []
                for (doc, events, files), (_, ref) in zip(histories, expected):
                    folder = Path(tmp) / doc["sitting"]
                    folders.append(folder)
                    folder.mkdir()
                    (folder / "plan.json").write_text(json.dumps(doc))
                    (folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
                    for filename, values in files.items():
                        (folder / filename).write_text("\n".join(map(json.dumps, values)))
                    rows, groups, base, closed = ref
                    score = plan.state(folder)
                    self.assertEqual(score["closed"], closed)
                    self.assertEqual(score["base"], "whole" if base else "open")
                    self.assertEqual({k: (r["asked"], r["good"], r["state"]) for k, r in score["rows"].items()},
                                     {k: v[:3] for k, v in rows.items()})
                    self.assertEqual({k: v["state"] == "whole" for k, v in score["groups"].items()}, groups)
                actual = plan.owed(wanted, folders, limit)
                self.assertEqual({k: (v["state"], v["tries"], v["by"]) for k, v in actual.items()}, debt)
                repeat = plan.again(wanted, folders, limit)
                ids = {r["id"] for r in wanted["rows"] if debt.get(r["group"], ("",))[0] == "owed"}
                if not ids:
                    self.assertEqual(repeat, {"why": "nothing owed"})
                else:
                    ids.update(wanted["base"])
                    self.assertEqual(sequence(repeat), [v for v in sequence(wanted) if v[0] in ids])
                    self.assertNotEqual(repeat["sitting"], wanted["sitting"])
                    self.assertEqual(sorted(x["at"] for r in repeat["rows"] for x in r["launches"]),
                                     list(range(1, len(sequence(repeat))+1)))
        for kind in ("release", "between", "broken", "multiple", "foreign", "equal"):
            self.assertGreater(draws[kind], 50, draws)
        self.assertTrue(all(seen[k] > 80 for k in ("done", "busy", "owed", "given-up")), seen)


if __name__ == "__main__":
    unittest.main()
