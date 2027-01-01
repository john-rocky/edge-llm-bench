"""Run with python3 -B next/test_watch.py. Use --make-lists to regenerate the initial lists."""
import itertools
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from collections import Counter, defaultdict

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIX = HERE / "watch_test"
sys.path[:0] = [str(HERE), str(ROOT / "scripts"), str(HERE / "tools")]
if not (HERE / "read_lists.py").exists():
    sys.path.append(str(FIX))

import changed
import first_swings
import read_lists
import regression_rule as rule
import regression_watch as today

SPEED = "decode_tps"
PROMPT = "prefill_tps"
MEM = "memory_mb"
MEASURES = {"decode": SPEED, "prefill": PROMPT, "memory": MEM}
MOVES = FIX / "moves.json"      # a count that stays as it is; the public one moves with every new record


def watched():
    # Use the same measures as scripts/regression_watch.py for every runtime.
    yield dict(id="every runtime", machines="*", processors="*", tasks="*", models="*", runtimes="*",
               measures=[SPEED, PROMPT, MEM])


def ways():
    for fact in ("program", "runner"):
        yield dict(id=fact + "-differs", fact=fact, measures="*", does="cuts")

    def note(fact, when, kind, words, measures="*", **kw):
        return dict(id=fact.replace(" ", "-") + "-" + when, fact=fact, measures=measures,
                    does="notes", when=when, kind=kind, words=words, **kw)
    yield note("prompt_tokens", "below", "short prompt", "The prompt was too short ({old} and {new} tokens).",
               [PROMPT, "ttft_ms"], below=128)
    yield note("system", "differs", "system", "The system changed from {old} to {new}.", one_set=False)
    yield note("system build", "differs", "system", "The system changed from {old} to {new}.", one_set=False)      # an Android's, told by some records only
    yield note("gpu library", "unknown", "build", "The GPU library was not fully recorded.")
    yield note("gpu library", "differs", "build", "The GPU library changed from {old} to {new}.")
    yield note("builds", "differs", "build", "The build changed from {old} to {new}.", one_release=True)
    yield note("gpu programs", "differs", "programs", "The GPU programs changed from {old} to {new}.",
               [SPEED, PROMPT])
    yield dict(id="gpu-programs-memory", fact="gpu programs", measures=[MEM], does="cuts")
    yield note("gpu programs", "unknown", "programs unknown", "The record does not say whether the GPU code was compiled during the run.",
               [MEM], one_set=False)
    yield note("system", "unknown", "system unknown", "The system was not fully recorded.", one_set=False)
    memory = [MEM, "memory_steady_mb"]      # Each rule below lists the measures unaffected by a particular change. See scripts/same_way.py.
    for name, fact, free in (("first-token-clock-only-ttft", "first token clock", [SPEED, PROMPT, *memory]),
                             ("weight-cache-only-memory", "weight cache", [SPEED, PROMPT, "ttft_ms", "total_ms"]), ("cooling-only-speeds", "cooling", memory),
                             ("over-budget-only-decode", "over budget", [PROMPT, "ttft_ms", *memory]),
                             ("pass-before-not-memory", "pass before", memory), ("rest-not-memory", "rest", memory),
                             ("prompt-clock-early-only-prompt-and-ttft", "prompt clock early", [SPEED, *memory])):
        yield dict(id=name, fact=fact, measures=free, does="nothing")


def swings():
    return first_swings.lines(MOVES)


def initial():
    for generate in (watched, ways):
        path = HERE / "lists" / (generate.__name__ + ".jsonl")
        yield path, "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in generate()).encode()


if __name__ == "__main__" and sys.argv[1:] == ["--make-lists"]:
    for path, data in initial():
        path.write_bytes(data)
    sys.exit()

from watch import instant, variant_words, watch

CASES = [json.loads(line) for line in (FIX / "cases.jsonl").read_bytes().splitlines()]


def number(i, release, values, opts=None, m=SPEED, prompt=256, reply="later"):
    opts = dict(opts or {})
    values = values if isinstance(values, list) else [values] * 3
    day = f"2026-11-{opts.pop('day', i):02d}"
    launches = []
    for j, v in enumerate(values):
        second = j if opts.get("block") else 6 + j * 2 + int(not opts.get("guest"))
        launches.append(dict(id=f"{i}.{j}", start=f"{day}T14:00:{second:02d}+00:00", values={m: v}))
    way = {f: opts.pop(f) for f in ("system", "gpu programs", "gpu library") if f in opts}
    opts.pop("block", None)
    return dict(runtime="rt", release=f"v{release}", day=day, session=opts.pop("set", day), unit="u",
                file=dict(mark=opts.pop("file", "X")), draft=None, conditions=dict(reply=reply),
                settings={"threads": opts.pop("threads")} if "threads" in opts else {},
                watch=dict(order=[release] if release else None, way=way, builds=[], out=opts.pop("out", {}),
                           prompt_tokens=prompt, reply_tokens=40, launches=launches, complete={m: True}, **opts))


def fixture(rows, measure=SPEED, spread=2, prompt=256, reply="later", **opts):
    numbers = {str(i): number(i, *r, m=measure, prompt=prompt, reply=reply) for i, r in enumerate(rows, 1)}
    if opts.get("no_watch"):
        for n in numbers.values():
            n.pop("watch")

    def row(model, ids, condition):
        return dict(id=model, machine="box", processor="gpu", task="task", model=model, condition=condition,
                    cells={"rt": dict(all=ids, show=dict(newest={measure: ids[-1]}))})
    table = [row("main", list(range(1, len(rows)+1)), "test")]
    if spread is not None:
        table.append(row("peer", list(range(21, 26)), "listed"))
        for i in range(21, 26):
            numbers[str(i)] = number(i, 1, 100 if i % 2 else 100+spread, m=measure)
    return dict(numbers=numbers, rows=table, machines=[dict(id="box", kind="Android")],
                measures=[dict(id=m, better="low" if m == MEM else "high",
                               **(dict(worse="more memory", improved="less memory") if m == MEM else {}))
                          for m in (SPEED, PROMPT, MEM)],
                conditions=[dict(id="test", listed=opts.get("listed", True)), dict(id="listed")])


def setUpModule():
    """Today's functions and the lists read the same count."""
    for patch in (mock.patch.object(changed, "MOVES", MOVES), mock.patch.dict(changed._places, clear=True), mock.patch.dict(changed._thin, clear=True)):
        patch.start()
        unittest.addModuleCleanup(patch.stop)


def real_lists():
    result = read_lists.read(HERE / "lists")
    result["swings"] = {row["id"]: row for row in swings()}
    return result


def lists(unknown=False):
    result = real_lists()
    result.pop("watched")
    result["runtimes"] = {} if unknown else {"rt": dict(id="rt")}
    return result


def main_rows(doc, name="pairs"):
    return [p for p in doc[name] if p["row"] == "main"]


class WatchTests(unittest.TestCase):
    def test_package_change(self):
        from week import sentence
        v, book = fixture([[2, 100], [2, 100], [3, 90], [3, 90]]), lists()
        book["runtimes"]["rt"]["programs"] = {"mac-arm64": dict(python=["engine", "runner"])}
        before = watch(v, book)
        for n in v["numbers"].values():
            n["packages"] = dict(engine=n["release"][1:], runner="4")
        self.assertEqual(before, watch(v, book))
        for n in v["numbers"].values():
            if n["release"] == "v3": n["packages"]["runner"] = "5"
        after = watch(v, book)
        change, = after["changes"]
        self.assertEqual((change["from"], change["to"]), (2, 4))
        for text in ("engine 2 with runner 4", "engine 3 with runner 5"):
            self.assertIn(text, sentence(change))
            self.assertIn(text, str(main_rows(after)))
        del v["numbers"]["4"]
        v["rows"][0]["cells"]["rt"].update(all=[1, 2, 3], show=dict(newest={SPEED:3}))
        self.assertEqual(change["facts"]["packages"], watch(v, book)["meta"]["unsettled"][0]["facts"]["packages"])

    def test_initial_lists(self):
        for path, data in initial():
            self.assertEqual(path.read_bytes(), data)

    def test_cases(self):
        for c in CASES:
            with self.subTest(case=c["case"]):
                v = fixture(**c)
                cfg = lists(c.get("unknown"))
                doc = watch(v, cfg)
                if c.get("before"):
                    doc["changes"][0]["row"] = "different"
                    doc = watch(v, cfg, doc)
                changes = doc["changes"]
                self.assertEqual([[x["from"], x["to"], x["word"]] for x in changes], c["changes"])
                self.assertEqual(doc["new"], c.get("new", list(range(len(changes)))))
                if "percent" in c:
                    self.assertEqual(changes[0]["percent"], c["percent"])
                pairs = main_rows(doc)
                if "pair" in c:
                    a, b, expected = c["pair"]
                    matches = [p for p in pairs if (p["old"], p["new"]) == (a, b)]
                    self.assertTrue(matches, pairs)
                    self.assertEqual({k: matches[0][k] for k in expected}, expected)
                if "kind" in c:
                    self.assertEqual(pairs[0]["note"]["kind"], c["kind"])
                if "pairs" in c:
                    self.assertEqual(len(pairs), c["pairs"])
                if "points" in c:
                    self.assertEqual(doc["meta"]["points"], c["points"] + 5)
                if "breaks" in c:
                    self.assertEqual([x["number"] for x in main_rows(doc, "breaks")], c["breaks"])
                if "again" in c:
                    self.assertEqual([[x["new"], x["olds"][SPEED], x["file_changed"]]
                                      for x in main_rows(doc, "again")], c["again"])
                self.assertEqual(doc["meta"]["without_watch"], c.get("without_watch", 0))
                if c.get("shuffle"):
                    for ids in itertools.permutations(v["rows"][0]["cells"]["rt"]["all"]):
                        v["rows"][0]["cells"]["rt"]["all"] = ids
                        v["numbers"] = dict(reversed(list(v["numbers"].items())))
                        v["rows"][1]["cells"]["rt"]["all"].reverse()
                        self.assertEqual(json.dumps(doc), json.dumps(watch(v, cfg)))

    def test_exclude_sessions(self):
        # The last of four links touches itself and its immediate predecessor.
        v = fixture([[2,100],[2,102],[2,100],[2,102],[2,100]], spread=None)
        pair = main_rows(watch(v, lists()))[-1]
        self.assertEqual((pair["spread_n"], pair["spread"]), (2, None))

    def test_orders_and_builds(self):
        v = fixture([[1, 100], [2, 90]])
        a, b = [v["numbers"][k]["watch"] for k in ("1", "2")]
        b["order"] = [2, 0]
        self.assertFalse(main_rows(watch(v, lists())))
        a["order"] = [2, 0, 1]
        self.assertFalse(main_rows(watch(v, lists())))
        a["order"] = [2, 0, 0]
        self.assertEqual(len(main_rows(watch(v, lists()))), 1)
        v["numbers"]["2"]["release"] = "v1"
        b["builds"] = ["new"]
        self.assertIsNone(main_rows(watch(v, lists()))[0]["build_changed"])
        a["builds"] = ["old"]
        p = main_rows(watch(v, lists()))[0]
        self.assertEqual((p["drop"], p["call"]), ("other-build", "same"))
        a["false_stamp"] = True
        self.assertIs(main_rows(watch(v, lists()))[0]["build_changed"], False)

    def test_turns_use_instants_and_all_values(self):
        v = fixture([[2, 100, {"guest": True, "day": 2}], [3, 90]])
        a, b = [v["numbers"][k] for k in ("1", "2")]
        for j, (x, y) in enumerate(zip(a["watch"]["launches"], b["watch"]["launches"])):
            x["start"] = f"2026-11-02T14:00:0{j}+01:00"
            y["start"] = f"2026-11-02T13:00:0{j}Z"
        self.assertEqual(len(watch(v, lists())["changes"]), 1)
        b["watch"]["launches"].append(dict(id="extra", start=None, values={SPEED: 100}))
        self.assertFalse(watch(v, lists())["changes"])
        a["unit"] = "other"
        self.assertFalse(main_rows(watch(v, lists())))

    def test_selection_and_timing(self):
        v = fixture([[2, 100], [2, 100], [3, 90], [3, 90]])
        for n in v["numbers"].values():
            n["watch"]["complete"][PROMPT] = True
            for run in n["watch"]["launches"]:
                run["values"][PROMPT] = run["values"][SPEED]
        v["rows"][0]["cells"]["rt"]["show"]["newest"][PROMPT] = 4
        cfg = lists()
        line = dict(machines="*", tasks="*", models=["main", "peer"], processors=["gpu"], runtimes="*")
        cfg["watched"] = {m: dict(line, measures=[m]) for m in (SPEED, PROMPT)}
        doc = watch(v, cfg)
        self.assertEqual([c["measure"] for c in doc["changes"]], [SPEED, PROMPT])
        self.assertEqual(doc["meta"]["pairs"], 16)
        v["numbers"]["4"]["watch"]["complete"][PROMPT] = False
        v["numbers"]["4"]["values"] = {SPEED: {"v": 90, "how": "estimate"}}
        for run in v["numbers"]["4"]["watch"]["launches"]:
            del run["values"][SPEED]
        self.assertFalse(watch(v, cfg)["changes"])
        cfg["watched"] = {}
        self.assertFalse(watch(v, cfg)["pairs"])

    def test_latest_turn_has_priority(self):
        v = fixture([[2, 100], [2, 100], [3, 90], [3, 90],
                     [2, 100, {"guest": True, "day": 6}], [3, 80],
                     [2, 100, {"guest": True, "day": 8}], [3, [90,90,100]]])
        v["rows"][0]["cells"]["rt"]["show"]["newest"][SPEED] = 4
        # The latest set is inconclusive, so use the preceding set as judged() in scripts/changed.py does.
        self.assertEqual([(c["from"], c["to"]) for c in watch(v, lists())["changes"]], [(5, 6)])
        v["numbers"]["8"]["watch"]["launches"][-1]["values"][SPEED] = 91
        changes = watch(v, lists())["changes"]
        self.assertEqual([(c["from"], c["to"]) for c in changes], [(7, 8)])

    def test_every_real_pair_in_turns(self):
        """Compare the results for alternating runs with changed.judged() using changed.place_limit().
        Test the recorded pairs, swap the releases' measurements and scale the newer release's values."""
        pairs = json.loads((FIX / "turns.json").read_bytes())
        turned = []
        for p in pairs:      # the values change sides, the starts stay
            values = [[v for _, v in p[k]] for k in ("new", "old")]
            turned.append(dict(p, **{k: [[t, v[n % len(v)]] for n, (t, _) in enumerate(p[k])] for k, v in zip(("old", "new"), values)}))
        pairs += turned
        pairs += [dict(p, reply="first") for p in pairs]
        pairs += [dict(p, new=[[t, v * k] for t, v in p["new"]]) for p in pairs for k in (.4, .86, .9, .93, .95, 1.05, 1.08, 1.11, 1.16, 2.5)]
        pairs = [dict(p, machine=machine, processor=processor, task=task, runtime=runtime) for n, p in enumerate(pairs)
                 for machine, processor, task, runtime in [((p["machine"], p["processor"], p["task"], "llama.cpp"), ("Mac16,9", "gpu", "short-chat", "llama.cpp"),
                     ("Mac16,9", "gpu", "short-chat", "mlx"), ("SM-S942Q", "cpu", "short-chat", "litert-lm"), ("iPhone19,2", "gpu", "long-context-1024-gen256", "litert-lm"),
                     ("no such", "cpu", "short-chat", "mlx"), ("no such", "npu", "native-benchmark-1024x256", "mlx"))[n % 7]]]
        names = {"llama.cpp": "llama.cpp", "mlx": "MLX", "litert-lm": "LiteRT-LM"}
        rows, numbers, want, far = [], {}, {}, {}
        for i, p in enumerate(pairs):
            m, sides = p["measure"], [[v for _, v in p[k]] for k in ("old", "new")]
            old, new = (dict(median=median(v), low=min(v), high=max(v), n=len(v)) for v in sides)
            limit = changed.place_limit(p["machine"], p["processor"].upper(), names[p["runtime"]], p["task"], m.split("_")[0])
            want[str(i)] = changed.judged([(min(t for t, _ in p["old"] + p["new"]), old, new)], limit, first=p["reply"] == "first")["sign"]
            far[str(i)] = abs(changed.percent(old, new)) > changed.ONE_NIGHT
            for side, name in enumerate(("old", "new")):
                n = number(1, side + 1, sides[side], m=m, reply=p["reply"])
                for launch, (start, _) in zip(n["watch"]["launches"], p[name]):
                    launch["start"] = start
                numbers[str(2 * i + side)] = n
            rows.append(dict(id=str(i), machine=p["machine"], processor=p["processor"], task=p["task"], model=str(i), condition="c",
                             cells={p["runtime"]: dict(all=[2 * i, 2 * i + 1], show=dict(newest={m: 2 * i + 1}))}))
        doc = watch(dict(measures=[dict(id=m, better="high") for m in (SPEED, PROMPT)], conditions=[dict(id="c")], rows=rows, numbers=numbers),
                    real_lists())
        got = dict.fromkeys(want, 0)
        got.update({c["row"]: 1 if c["way"] == "faster" else -1 for c in doc["changes"]})
        self.assertEqual({-1, 0, 1}, set(want.values()))
        self.assertEqual([(i, want[i], got[i]) for i in want if want[i] != got[i]], [])
        calls = {c["row"]: c["call"] for c in doc["pairs"]}      # An undecided change is 'small' up to 5% after rounding and 'open' above that.
        told = {i: {1: "faster", -1: "slower"}.get(want[i]) or ("open" if far[i] else "small") for i in want}
        self.assertEqual({"faster", "slower", "open", "small"}, set(told.values()))
        self.assertEqual([(i, told[i], calls.get(i)) for i in want if told[i] != calls.get(i)][:9], [])

    def test_alternating_sets_match_legacy_verdict_with_comparison_days(self):
        """Compare one to four simulated sets of alternating runs with changed.verdict() in scripts/changed.py.
        Group starts by the reader's noon-to-noon comparison day in place of the legacy twelve-hour windows."""
        by_day = lambda starts: [(datetime.fromisoformat(s) - timedelta(hours=12)).date().toordinal() for s in starts]
        rng, places = random.Random(3), [("SM-S942Q", "cpu", "litert-lm", "LiteRT-LM", "android"), ("Mac16,9", "gpu", "mlx", "MLX", "mac"),
                                         ("iPhone19,2", "gpu", "llama.cpp", "llama.cpp", "ios"), ("no such", "npu", "mlx", "MLX", "windows"),
                                         ("Mac16,9", "cpu", "core-ai", "Core AI", "mac")]      # The last configuration uses the threshold shared by all runtimes.
        rows, numbers, want, kinds, cut = [], {}, {}, Counter(), Counter()
        for i in range(3000):
            (machine, processor, runtime, name, platform), m = rng.choice(places), rng.choice((SPEED, SPEED, PROMPT, MEM))
            reply, task = rng.choice(("first", "later")), rng.choice(("short-chat", "long-context-1024-gen256"))
            base, noise, at, sets, ids = rng.choice((-1, 1)) * rng.choice((0, 2, 4, 4.5, 6, 9, 14, 40)), rng.choice((.2, .5, 2, 6)), 0, [], []
            for k in range(rng.randint(1, 4)):
                at += rng.choice((1, 5, 11, 13, 20, 24, 30))      # hours from set to set
                move, start = base if rng.random() < .8 else rng.uniform(-12, 12), datetime(2026, 11, 2, tzinfo=timezone.utc) + timedelta(hours=at)
                runs = [[round(100 * f * (1 + rng.uniform(-noise, noise) / 200), 3) for _ in range(3)] for f in (1, 1 + move / 100)]
                for side, values in enumerate(runs):
                    n = number(1, side + 1, values, m=m, reply=reply)
                    n.update(day=(start - timedelta(hours=12)).date().isoformat(), session=f"set {k}")
                    for j, launch in enumerate(n["watch"]["launches"]):
                        launch["start"] = (start + timedelta(minutes=2 * j + side)).isoformat()
                    ids.append(len(numbers) + 1)
                    numbers[str(ids[-1])] = n
                sets.append((start.isoformat(), *(dict(median=median(v), low=min(v), high=max(v), n=3) for v in runs)))
            where = machine, processor.upper(), name, task, {SPEED: "decode", PROMPT: "prefill", MEM: "memory"}[m]
            as_today = changed.verdict(sets, platform, where, first=reply == "first" and m != MEM)["sign"]
            with mock.patch.object(changed, "nights", by_day):
                found = changed.verdict(sets, platform, where, first=reply == "first" and m != MEM)
            cut[as_today, found["sign"]] += as_today != found["sign"]
            sign = found["sign"] * (-1 if m == MEM else 1)
            want[str(i)] = sign and ({1: "faster", -1: "slower"}[sign], ids[2 * found["alike"][0]])
            kinds[reply, m, len(set(by_day([x[0] for x in sets]))) > 1, bool(sign), found["one_night"]] += 1
            rows.append(dict(id=str(i), machine=machine, processor=processor, task=task, model=str(i), condition="c",
                             cells={runtime: dict(all=ids, show=dict(newest={m: ids[-1]}))}))
        doc = watch(dict(measures=[dict(id=m, better="low" if m == MEM else "high") for m in (SPEED, PROMPT, MEM)], conditions=[dict(id="c")],
                         rows=rows, numbers=numbers), real_lists())
        got = {c["row"]: (c["way"], c["from"]) for c in doc["changes"]}
        self.assertEqual([(i, want[i], got.get(i, 0)) for i in want if want[i] != got.get(i, 0)][:9], [])
        for m in (SPEED, PROMPT):
            self.assertTrue(kinds["first", m, True, True, False])       # first replies that two nights settle
            self.assertFalse(kinds["first", m, False, True, True])      # and none on one night
        self.assertTrue(cut[0, 1] and cut[1, 0])      # the two edges: across noon, and more than twelve hours of one day
        calls = {(p["row"], p["old"], p["new"]): p["call"] for p in doc["pairs"]}
        whys = {(p["measure"], p["call"], p["why"].rpartition("consistently ")[2]) for p in doc["pairs"] if "consistently" in p["why"]}
        words = {(m, way): c["word"] for c in doc["changes"] for m, way in [(c["measure"], c["way"])]}
        self.assertTrue({(MEM, "slower"), (MEM, "faster")} <= {w[:2] for w in whys})
        self.assertEqual([w for w in whys if w[2] != words[w[:2]] + "."], [])      # the sentence has the word of the measure: more memory, not slower
        self.assertEqual([c for c in doc["changes"] if calls[c["row"], c["from"], c["to"]] != c["way"]][:9], [])      # the pair behind a line says the same

    def test_two_nights_are_two_days(self):
        """First-reply speeds need two distinct comparison days. Compare the noon boundary with the legacy twelve-hour rule."""
        for what, hours, days, called, today in (("three hours, across noon", (11, 14), (4, 5), True, 0), ("fifteen hours of one day", (13, 28), (5, 5), False, -1),
                                                 ("a day apart", (13, 37), (5, 6), True, -1), ("two hours of one day", (13, 15), (5, 5), False, 0)):
            with self.subTest(what):
                rows = [[r, v, {"set": f"s{k}", "day": d}] for k, d in enumerate(days) for r, v in ((2, 100), (3, 80))]
                v, starts = fixture(rows, reply="first"), []
                for k, h in enumerate(hours):
                    starts.append(datetime(2026, 11, 5, tzinfo=timezone.utc) + timedelta(hours=h))
                    for side in (1, 2):
                        for j, launch in enumerate(v["numbers"][str(2 * k + side)]["watch"]["launches"]):
                            launch["start"] = (starts[-1] + timedelta(minutes=2 * j + side)).isoformat()
                self.assertEqual([c["way"] for c in watch(v, lists())["changes"] if c["row"] == "main"], ["slower"] * called)
                old, new = (dict(median=x, low=x, high=x, n=3) for x in (100, 80))
                self.assertEqual(changed.judged([(s, old, new) for s in starts], 5, first=True)["sign"], today)

    def test_remeasurement_requests_count_completed_nights(self):
        def wish(sets, reply="first", value=90):
            """Start with a result for a different file, then alternate releases on the new file at the given hour offsets."""
            rows = [[2, 100, {"file": "W", "day": 1}]]
            for k, hours in enumerate(sets):
                rows += [[2, 100, {"set": f"s{k}", "day": 5 + (hours + 1) // 24}], [3, value, {"set": f"s{k}", "day": 5 + (hours + 1) // 24}]]
            v = fixture(rows or 0, reply=reply) if sets else fixture(rows + [[3, value, {"day": 5}]], reply=reply)
            for k, hours in enumerate(sets):
                for side in (0, 1):
                    for j, launch in enumerate(v["numbers"][str(2 + 2 * k + side)]["watch"]["launches"]):
                        launch["start"] = (datetime(2026, 11, 5, 13, tzinfo=timezone.utc) + timedelta(hours=hours, minutes=2 * j + side)).isoformat()
            v["rows"][0]["machine"], v["rows"][0]["task"] = "Mac16,9", "short-chat"
            return [(e["nights"], e["after"]) for e in main_rows(watch(v, lists()), "again")]
        self.assertEqual(wish([]), [(0, None)])
        self.assertEqual([(n, datetime.fromisoformat(at)) for n, at in wish([0])], [(1, datetime(2026, 11, 6, 12, tzinfo=timezone.utc))])
        self.assertEqual([n for n, _ in wish([0, 15])], [1])      # the same day, although 15 hours lie between
        self.assertEqual(wish([0, 24]), [])                      # The second night confirms the result.
        self.assertEqual(wish([0], reply="later", value=60), [])      # and one night, where one is enough
        self.assertTrue(datetime.fromisoformat(wish([0])[0][1]).tzinfo)
        self.assertEqual(wish([0], value=99), [])      # Similar results also resolve the comparison.

        # After a slowdown, the request stays open until a second night of alternating runs confirms the change.
        for old, changed in (({"file": "W"}, True), ({}, False)):
            for guest in (False, True):
                rows = [[2, 100, {**old, "day": 1}], [3, 90, {"day": 3}]]
                got = []
                for day in (None, 5, 7):
                    if day:
                        rows += [[2, 100, {"set": f"s{day}", "day": day, **({"guest": True} if guest else {})}], [3, 90, {"set": f"s{day}", "day": day}]]
                    v = fixture(rows, reply="first")
                    for n in v["numbers"].values():      # in turns, also where the older one is a guest
                        for j, launch in enumerate(n["watch"]["launches"]):
                            launch["start"] = f"{n['day']}T14:00:{2 * j + (n['release'] == 'v3'):02d}+00:00"
                    got.append([(e["releases"], e["file_changed"], e["nights"]) for e in main_rows(watch(v, lists()), "again")])
                self.assertEqual(got, [[(["v2", "v3"], changed, 0)], [(["v2", "v3"], changed, 1)], []])

        def wide(changed):
            v = fixture([[2, 110, {"file": "W", "day": 1}], [2, 100, {"set": "s", "day": 5}], [3, 96, {"set": "s", "day": 5}]], reply="first")
            v["numbers"]["2"]["watch"]["guest"] = True
            for i, values in changed.items():
                for launch, x in zip(v["numbers"][i]["watch"]["launches"], values):
                    launch["values"][SPEED] = x
            return [(e["nights"], bool(e["after"])) for e in main_rows(watch(v, lists()), "again")]
        self.assertEqual(wide({"2": (80, 100, 120), "3": (82, 96, 116)}), [(1, True)])      # Overlapping ranges leave the request open after one night.
        self.assertEqual(wide({"2": (80, 80.1, 80.2), "3": (96, 96.1, 96.2)}), [(1, True)])      # one night of first replies
        v = fixture([[2, 110, {"file": "W", "day": 1}], [2, 80, {"set": "s", "day": 5}], [3, 90, {"set": "s", "day": 5}]], reply="later")
        v["rows"][0]["machine"], v["rows"][0]["task"] = "Mac16,9", "short-chat"
        v["numbers"]["2"]["watch"]["guest"] = True
        self.assertFalse(main_rows(watch(v, lists()), "again"))      # faster than the older release: answered as well

    def test_remeasurement_uses_fewest_nights_and_latest_start_across_measures(self):
        """With the older release as a guest, compare both speeds, then reverse only reply speed with no prompt pair."""
        def wish(days):
            v = fixture([[2, 120, {"file": "W", "day": 1}]] + [[r, 100, {"set": f"s{k}"}] for k in (0, 1) for r in (2, 3)], reply="first")
            v["numbers"]["1"]["day"] = "2026-03-01"
            for launch in v["numbers"]["1"]["watch"]["launches"]:
                launch["values"][PROMPT] = 120
            sets = ("2026-03-07T16:00:0{}-05:00", ({SPEED: 100, PROMPT: 100}, {SPEED: 90, PROMPT: 90})),                    ("2026-03-08T04:00:0{}-04:00", ({SPEED: 100}, {SPEED: 107, PROMPT: 90}))
            for k, (at, sides) in enumerate(sets):
                for side, values in enumerate(sides):
                    n = v["numbers"][str(2 + 2 * k + side)]
                    n["day"], n["watch"]["guest"] = days[k], not side
                    for j, launch in enumerate(n["watch"]["launches"]):
                        launch.update(start=at.format(2 * j + side), values=dict(values))
            entry, = main_rows(watch(v, lists()), "again")
            self.assertEqual(entry["olds"], {SPEED: 1, PROMPT: 1})
            return entry["nights"], entry["after"]
        self.assertEqual(wish(("2026-03-07", "2026-03-08")), (1, "2026-03-09T12:00:00-04:00"))      # two nights of one measure, one of the other
        self.assertEqual(wish(("2026-03-07", "2026-03-07")), (1, "2026-03-08T12:00:00-04:00"))      # the clock of the last start, not the larger text

    def test_one_reason_for_what_is_not_settled(self):
        def why(rows, **kw):
            change = kw.pop("change", lambda v: None)
            v = fixture(rows, **kw)
            v["rows"][0]["machine"], v["rows"][0]["task"] = "Mac16,9", "short-chat"
            change(v)
            line, = watch(v, lists())["meta"]["unsettled"]
            return line["why"]
        turns = lambda old, new, day=5: [[2, old, {"set": f"s{day}", "day": day}], [3, new, {"set": f"s{day}", "day": day}]]
        self.assertEqual(why([[2, 100], [3, 90]], measure=PROMPT, prompt=19), "The prompt was too short (19 tokens in both).")
        self.assertEqual(why([[2, 100], [3, 90]], measure=PROMPT, change=lambda v: (v["numbers"]["1"]["watch"].update(prompt_tokens=21), v["numbers"]["2"]["watch"].update(
            prompt_tokens=21.0))), "The prompt was too short (21 tokens in both).")
        self.assertEqual(why([[2, 100], [3, 90]], measure=PROMPT, change=lambda v: (v["numbers"]["1"]["watch"].update(prompt_tokens=19), v["numbers"]["2"]["watch"].update(
            prompt_tokens=20.0))), "The prompt was too short (19 and 20 tokens).")
        self.assertEqual(why([[2, 100], [3, 90]], spread=None), "The usual variation between runs of the same version is unknown here.")
        self.assertEqual(why([[2, [100]], [3, [90]]], spread=None), "Too few runs to decide.")
        self.assertEqual(why([[2, 100], [3, 90]], change=lambda v: v["rows"][0].update(machine="box", task="task")), "One of the two versions was measured on one day only.")
        self.assertEqual(why(turns(100, 90), reply="first"), "In alternating runs, the change needs confirmation on a second night.")
        self.assertEqual(why(turns([80, 100, 120], [70, 90, 110])), "In alternating runs, the ranges of results for the two releases overlapped.")
        self.assertFalse([k for k, text in __import__("watch").WHY.items() if "loss" in text and k in ("within-spread", "unjudged", "unconfirmed")])

    def test_changes_identify_the_source_of_values_that_differ_from_the_table(self):
        v = fixture([[2, 102, {"set": "s", "day": 5}], [3, 120, {"set": "s", "day": 5}]], measure=MEM)
        v["rows"][0]["machine"], v["rows"][0]["task"] = "Mac16,9", "short-chat"
        for cells, said in (((102, 120), None), ((102, 104), "launches"), ((101, 120), "launches"), ((102.00001, 119.99999), None), ((102.001, 120), "launches")):
            for i, x in zip(("1", "2"), cells):
                v["numbers"][i]["values"] = {MEM: {"v": x}}
            line, = main_rows(watch(v, lists()), "changes")
            self.assertEqual((line["from_value"], line["to_value"], line.get("clock")), (102, 120, said))
        for i in ("1", "2"):
            v["numbers"][i]["watch"]["own"] = [MEM]
        self.assertEqual(main_rows(watch(v, lists()), "changes")[0]["clock"], "engine")

    def test_releases_without_a_place(self):
        v = fixture([[2, 100], [None, 90]])
        for n in v["numbers"].values():
            n["order"] = n["watch"]["order"]
        self.assertEqual(watch(v, lists())["meta"]["unordered"], [dict(runtime="rt", numbers=1, of=2)])
        v["rows"][0]["cells"]["rt"]["show"]["newest"][SPEED] = 1
        self.assertEqual(watch(v, lists())["meta"]["unordered"], [])

    def test_shared_and_separate_builds_without_a_place(self):
        v, book = fixture([[None, 90]]), lists()
        book["runtimes"]["rt"]["counted_apart"] = ["other"]
        for n in v["numbers"].values():
            n["order"] = n["watch"]["order"]
        v["numbers"]["1"]["program"] = "other"
        v["numbers"]["25"]["order"] = None
        count = dict(runtime="rt", numbers=1, of=1)
        self.assertEqual(watch(v, book)["meta"]["unordered"], [dict(count, program="other"), count])

    def test_changes_identify_the_program_counted_apart(self):
        v, book = fixture([[2, 100], [2, 100], [3, 90], [3, 90]]), lists()
        book["runtimes"]["rt"]["counted_apart"] = ["other"]
        before = watch(v, book)
        for i in range(1, 5):
            n = v["numbers"][str(i)]
            n["program"] = "other"
            n["watch"]["way"]["runner"] = "next/run.py"
        after = watch(v, book, before)
        self.assertEqual(after["changes"][0]["facts"]["program"], "other")
        self.assertEqual(after["new"], [0])

    def test_a_loss_with_another_setting_is_asked_for_again(self):
        v = fixture([[2, 100, {"threads": 6}], [3, 90, {"threads": 4}], [3, 90, {"threads": 4}]])
        entry, = main_rows(watch(v, lists()), "again")
        self.assertEqual((entry["new"], entry["olds"], entry["file_changed"]), (3, {SPEED: 1}, False))
        self.assertIn("threads: 6 before, 4 now", entry["why"])
        for launch in v["numbers"]["3"]["watch"]["launches"]:
            launch["values"][SPEED] = 96      # 4 percent are no reason
        self.assertFalse(main_rows(watch(v, lists()), "again"))

    def test_a_file_known_by_its_name_alone(self):
        """Two releases with it may have read two files of one name, unless one set measured both. Nothing is settled then, and nothing is hidden."""
        for mark in ("X", "name:a/b"):
            one = dict(file=mark)
            found = watch(fixture([[2, 100, one], [2, 100, one], [3, 80, one], [3, 80, one]]), lists())
            lost = found["meta"]["unsettled"]
            self.assertEqual(([c["way"] for c in found["changes"]], [(c["changed"], c["what"]) for c in lost]),
                             (["slower"], []) if mark == "X" else ([], [("unsure", ["file: known by its name alone, perhaps another one now"])]))
            entry, = watch(fixture([[2, 100, one], [3, 80, one]]), lists())["again"]
            self.assertEqual((entry["new"], entry["olds"], entry["file_changed"]), (2, {SPEED: 1}, mark != "X"))
            together = watch(fixture([[2, 100, dict(one, set="s", guest=True)], [3, 80, dict(one, set="s", day=1)]]), lists())
            self.assertEqual([c["way"] for c in together["changes"]], ["slower"])
            # The newer release again on the next day: what the set of both decided stands.
            again = watch(fixture([[2, 100, dict(one, set="s", guest=True)], [3, 80, dict(one, set="s", day=1)], [3, 80, dict(one, set="t", day=2)]]), lists())
            self.assertEqual(([(c["way"], c["in_turns"]) for c in again["changes"]], again["meta"]["unsettled"]), ([("slower", True)], []))
        other = fixture([[2, 100, dict(file="name:a/b")], [3, 80, dict(file="name:a/b")]])
        for i in "12":
            other["numbers"][i]["watch"]["way"]["pass before"] = i
        found = watch(other, lists())          # measured in another way too: as before, nothing is said of a loss
        self.assertEqual((found["meta"]["unsettled"], found["again"], len(main_rows(found, "breaks"))), ([], [], 1))
        later = watch(fixture([[3, 100, dict(file="name:a/b")], [3, 90, dict(file="name:a/b")]]), lists())
        self.assertFalse(later["breaks"])          # one release: nothing is said of a change between releases

    def test_a_loss_that_is_not_settled_is_counted_and_listed(self):
        def asked(v, ls=None):
            meta = watch(v, ls or lists())["meta"]
            entry, = (e for e in meta["compared"] if e["release"] == "v3")
            return entry["measures"][SPEED], [c for c in meta["unsettled"] if c["row"] == "main"]
        for new, changed in (({"file": "Y"}, "file"), ({"threads": 4}, "settings"), ({"file": "Y", "threads": 4}, "file")):
            count, (line,) = asked(fixture([[2, 100, {"threads": 6}], [3, 90, new]]))
            self.assertEqual((count["apart"], count["again"]), (1, 1))
            self.assertEqual({k: line[k] for k in ("from", "to", "way", "word", "in_turns", "changed")},
                             {"from": 1, "to": 2, "way": "slower", "word": "slower", "in_turns": False, "changed": changed})
            self.assertAlmostEqual(line["percent"], 10)
            self.assertEqual((line["facts"]["machine"], line["facts"]["releases"]), ("box", ["v2", "v3"]))
        for value in (95, 100, 120):       # 5 percent, nothing, a gain
            count, told = asked(fixture([[2, 100], [3, value, {"file": "Y"}]]))
            self.assertEqual((count["apart"], count["again"], told), (1, 0, []))
        # alike and not confirmed: `open`, not a loss of another file
        count, (line,) = asked(fixture([[2, 100], [3, 90]]))
        self.assertEqual((count["open"], count["again"], count["open_worse"], line["changed"], line["what"]), (1, 0, 1, None, []))
        self.assertTrue(line["why"])
        count, told = asked(fixture([[2, 100], [3, 110]]))
        self.assertEqual((count["open"], count["open_worse"], told), (1, 0, []))
        # Showing the older result leaves no possible loss to report for this row.
        v = fixture([[2, 100], [3, 90, {"file": "Y"}]])
        v["rows"][0]["cells"]["rt"]["show"]["newest"][SPEED] = 1
        self.assertFalse([c for c in watch(v, lists())["meta"]["unsettled"] if c["row"] == "main"])
        # another way of measuring alone is no loss of the release
        v = fixture([[2, 100], [3, 90]])
        for i, room in (("1", "768"), ("2", "2,048")):
            v["numbers"][i]["watch"]["way"] = {"room": room}
        count, told = asked(v)
        self.assertEqual((count["apart"], count["again"], told), (1, 0, []))
        # measured on two days: the release before is still the one that it is laid beside; the values are those of the cells
        v = fixture([[2, 100], [3, 90, {"file": "Y"}], [3, 90, {"file": "Y"}]])
        v["numbers"]["1"]["values"], v["numbers"]["3"]["values"] = ({SPEED: {"v": x}} for x in (100, 80))
        for i, name, way in (("1", "old.gguf", {"room": "768", "stamp": "s1"}), ("3", "new.gguf", {"room": "2,048", "stamp": "s2"})):
            v["numbers"][i]["file"]["name"] = name
            v["numbers"][i]["watch"]["way"] = way
        count, (line,) = asked(v)
        self.assertEqual((count["again"], line["from"], line["to"], line["from_value"], line["to_value"], round(line["percent"])), (1, 1, 3, 100, 80, 20))
        self.assertEqual(line["what"], ["file: old.gguf before, new.gguf now", "context length: 768 before, 2,048 now"])
        # Compare with the earlier matching file even if an intervening release used a different file.
        count, (line,) = asked(fixture([[1, 100], [2, 200, {"file": "Y"}], [3, 90]]))
        self.assertEqual((count["open_worse"], line["from"], line["changed"]), (1, 1, None))
        # Use the preceding release and prefer a measurement from the same session, even when it is a guest and another measurement is newer.
        count, (line,) = asked(fixture([[1, 200], [2, 100], [3, 90, {"file": "Y"}]]))
        self.assertEqual((line["from"], round(line["percent"])), (2, 10))
        v = fixture([[2, 120, {"set": "s", "day": 5}], [2, 100, {"set": "t", "day": 5}], [3, 90, {"file": "Y", "set": "s", "day": 5}]])
        for k, launch in enumerate(v["numbers"]["2"]["watch"]["launches"]):
            launch["start"] = f"2026-11-05T15:00:0{k}+00:00"
        for guest in ({}, {"guest": True}):
            v["numbers"]["1"]["watch"].update(guest)
            count, (line,) = asked(v)
            self.assertEqual((line["from"], round(line["percent"])), (1, 25))
        # exactly 5 percent as the numbers are written, whatever the binary fractions say
        v = fixture([[2, 1.1], [3, 1.045, {"file": "Y"}]])
        for i, x in (("1", 1.1), ("2", 1.045)):
            v["numbers"][i]["values"] = {SPEED: {"v": x}}
        self.assertEqual(asked(v)[1], [])
        # the draft model by its name
        v = fixture([[2, 100], [3, 90]])
        v["numbers"]["2"]["draft"] = {"mark": "D", "name": "draft.gguf"}
        self.assertEqual(asked(v)[1][0]["what"], ["draft model: none before, draft.gguf now"])
        for old, new, said in ((("D", "draft.gguf", 4), ("E", "draft.gguf", 4), "another version of draft.gguf now"), (("D", None, 4), ("E", None, 4), "another one now"),
                               (("D", "draft.gguf", 4), ("D", "draft.gguf", 8), "used in another way now")):
            for i, (mark, name, most) in (("1", old), ("2", new)):
                v["numbers"][i]["draft"] = {"mark": mark, "name": name, "most": most}
            self.assertEqual(asked(v)[1][0]["what"], ["draft model: " + said])
        # and where the release before was measured in another way, no older one steps in for it
        v = fixture([[1, 120], [2, 80], [3, 100]])
        v["numbers"]["2"]["watch"]["prompt_tokens"] = 400
        count, told = asked(v)
        self.assertEqual((count["apart"], count["again"], told), (1, 0, []))
        # Use the table values to determine the direction. The launch medians would indicate a rise from 102 to 110.
        v = fixture([[2, 102], [3, 110, {"file": "Y"}]], measure=MEM)
        for i, x in (("1", 102), ("2", 100)):
            v["numbers"][i]["values"] = {MEM: {"v": x}}
        self.assertFalse(watch(v, lists())["meta"]["unsettled"])
        v["numbers"]["1"]["values"], v["numbers"]["2"]["values"] = {MEM: {"v": 100}}, {MEM: {"v": 105.1}}
        self.assertEqual([round(x["percent"], 1) for x in watch(v, lists())["meta"]["unsettled"]], [5.1])
        # more memory
        line = watch(fixture([[2, 100], [3, 125, {"file": "Y"}]], measure=MEM), lists())["meta"]["unsettled"][0]
        self.assertEqual((line["word"], round(line["percent"])), ("more memory", 25))

    def test_no_loss_between_two_clocks_or_two_programs(self):
        v = fixture([[1, 100, {"file": "W"}], [2, 100], [3, 90, {"file": "Y"}]], measure=PROMPT)
        self.assertEqual(main_rows(watch(v, lists()), "again")[0]["olds"], {PROMPT: 2})
        v["numbers"]["3"]["watch"]["own"] = [PROMPT]       # the engine's own value beside timed ones
        doc = watch(v, lists())
        self.assertFalse(main_rows(doc, "again") + main_rows(doc["meta"], "unsettled"))
        v["numbers"]["1"]["watch"]["own"] = [PROMPT]       # the nearest one by the same clock
        self.assertEqual(main_rows(watch(v, lists()), "again")[0]["olds"], {PROMPT: 1})
        v, ls = fixture([[2, 100], [3, 90, {"file": "Y"}]]), lists()
        v["numbers"]["1"]["program"], v["numbers"]["2"]["program"] = "p1", "p2"
        doc = watch(v, ls)
        self.assertFalse(main_rows(doc, "again") + main_rows(doc["meta"], "unsettled"))
        ls["runtimes"]["rt"]["counted_apart"] = ["p1", "p2"]
        doc = watch(v, ls)
        self.assertFalse(main_rows(doc, "again") + main_rows(doc["meta"], "unsettled"))

    def test_a_program_outside_the_list_of_those_counted_apart(self):
        # The saved records name a program that the list does not know: its numbers stay in the table, in an entry without a program.
        v, ls = fixture([[2, 100], [3, 90]]), lists()
        plain = watch(v, ls)["meta"]["compared"]
        self.assertEqual([(e["runtime"], e.get("program"), e["release"]) for e in plain], [("rt", None, "v3")])
        ls["runtimes"]["rt"]["counted_apart"] = ["p1", "p2"]
        self.assertEqual(watch(v, ls)["meta"]["compared"], plain)
        for n in v["numbers"].values():
            n["program"] = "p1"
        self.assertEqual(watch(v, ls)["meta"]["compared"], [dict(plain[0], program="p1")])

    def test_a_variant_that_the_cell_does_not_show(self):
        # threads 4 is shown and stays; threads 6 falls. The loss is told with the word that sets it apart
        v = fixture([[2, 100, {"threads": 6}], [2, 100, {"threads": 6}], [3, 80, {"threads": 6}], [3, 80, {"threads": 6}],
                     [2, 100, {"threads": 4}], [2, 100, {"threads": 4}], [3, 90, {"threads": 4}], [3, 90, {"threads": 4}]])
        doc = watch(v, lists())
        self.assertEqual([(c["way"], c["to"], c.get("variant"), c.get("shown")) for c in doc["changes"]],
                         [("slower", 4, "threads: 6", False), ("slower", 8, None, None)])
        self.assertEqual([c["facts"].get("variant") for c in doc["changes"]], ["threads: 6", None])
        self.assertEqual(doc["meta"]["changes"], {"rt": {"slower": 2, "faster": 0}})
        self.assertEqual(watch(v, lists(), doc)["new"], [])
        ids = {(p["old"], p["new"]) for p in doc["pairs"]}
        self.assertTrue(all((c["from"], c["to"]) in ids for c in doc["changes"]))
        v["numbers"]["8"]["order"] = v["numbers"]["8"]["watch"]["order"] = None      # shown, of a build without a place
        self.assertEqual([c.get("variant") for c in watch(v, lists())["changes"]], ["threads: 6"])
        for n in ("1", "2", "3", "4"):      # a setting that is not told makes no other variant
            v["numbers"][n]["settings"] = {}
        self.assertFalse(watch(v, lists())["changes"])

    def test_the_words_of_a_variant(self):
        def n(name="a", mark="sha256:0123456789", draft=None, program="p", **settings):
            return dict(file=dict(name=name, mark=mark), draft=draft, program=program, settings=settings)
        for one, words in ((n(build="vulkan", program="q"), "build: vulkan"), (n(name="b", mark="sha256:9876543210"), "file: b"),
                           (n(mark="sha256:9876543210"), "file: 98765432"), (n(draft=dict(name="d", mark="x")), "draft: d"),
                           (n(program="q"), "program: q"), (n(np=1, cache=dict(on=True)), "cache: on true, np: 1")):
            self.assertEqual(variant_words(one, n(build="cuda", np=2, cache=dict(on=False))), words)

    def test_every_runtime_is_watched_by_one_rule(self):
        lists = {k: {i: r for i, r in enumerate(g())} for k, g in (("watched", watched), ("ways", ways), ("swings", swings))}
        v = fixture(rows=[[2, 100], [2, 100], [3, 90], [3, 90]])
        for row in v["rows"]:
            row["cells"]["other"] = row["cells"]["rt"]
        r = watch(v, {**lists, "runtimes": {"rt": {}, "other": {}, "quiet": {}}})
        self.assertEqual([c["runtime"] for c in r["changes"]], ["other", "rt"])
        self.assertEqual(r["meta"]["changes"], {"other": {"slower": 1, "faster": 0}, "quiet": {"slower": 0, "faster": 0},
                                               "rt": {"slower": 1, "faster": 0}})

    def test_all_legacy_cells_are_seen(self):
        cfg = today.load_definitions(ROOT / "ops/autopilot/regression-watch.json")
        self.assertLessEqual({MEM if m == "mem_peak_mb" else m for m in cfg["metric_keys"]}, set(next(watched())["measures"]))

    def test_the_lists_name_only_what_other_lists_have(self):
        known = real_lists()
        for field in ("machines", "processors", "models", "tasks", "runtimes", "measures"):
            if field in known:
                for line in known["watched"].values():
                    if line[field] == "*":
                        continue
                    self.assertLessEqual(set(line[field]), set(known[field]), field)
        if "machines" in known:
            kinds = {"kind:" + m["kind"] for m in known["machines"].values() if m.get("kind")}
            for line in known["swings"].values():
                self.assertIn(line["machine"], {"*", *kinds, *known["machines"]})

    def result(self, v):
        lists = {k: {i: r for i, r in enumerate(g())} for k, g in (("ways", ways), ("swings", swings))}
        return watch(v, {**lists, "runtimes": {"rt": {}}})

    def test_exactly_five_percent_from_one_old_day_is_no_change(self):
        self.assertEqual(self.result(fixture(rows=[[2, 100], [2, 110], [2, 110], [2, 110], [3, 95], [3, 95]]))["changes"], [])
        self.assertEqual(len(self.result(fixture(rows=[[2, 100], [2, 110], [2, 110], [2, 110], [3, 94], [3, 94]]))["changes"]), 1)

    def test_two_ways_to_write_one_release(self):
        v = fixture(rows=[[2, 100], [2, 100], [3, 90], [3, 90]])
        v["numbers"]["1"].update(release="v2.0.0")
        v["numbers"]["1"]["watch"]["order"] = [2, 0, 0]
        for i, order in (("2", [2, 0]), ("3", [3, 0]), ("4", [3, 0])):
            v["numbers"][i]["watch"]["order"] = order
        self.assertEqual([(c["from"], c["to"]) for c in self.result(v)["changes"]], [(2, 4)])

    def test_the_deciding_pair_is_in_pairs(self):
        r = self.result(fixture(rows=[[2, 100], [2, 100], [3, 90], [3, 90]]))
        c, = r["changes"]
        self.assertEqual([p["call"] for p in r["pairs"] if (p["old"], p["new"]) == (c["from"], c["to"])], ["slower"])

    def test_what_is_missing_stops_nothing(self):
        v = fixture(rows=[[2, 100], [2, 100], [3, 90], [3, 90]])
        v["measures"].append({"id": "strange", "label": "strange"})
        v["rows"].append(dict(v["rows"][0], id="empty", model="empty", cells={"rt": {"why": "never measured"}}))
        for n in v["numbers"].values():
            n["watch"].pop("builds")
        self.assertEqual(len(self.result(v)["changes"]), 1)

    def test_a_list_never_joins_two_settings(self):
        v = fixture(rows=[[2, 100, {"threads": 4}], [2, 100, {"threads": 4}], [3, 90, {"threads": 8}], [3, 90, {"threads": 8}]])
        loose = {"threads": dict(id="threads", fact="threads", measures="*", does="nothing")}
        self.assertEqual(watch(v, dict(ways=loose, runtimes={"rt": {}}))["changes"], [])

    def test_starts_are_ordered_to_their_last_digit(self):
        a, b, c = (f"2026-11-01T10:00:03.{f}+09:00" for f in ("000000001", "000000002", "5"))
        self.assertLess(instant(a), instant(b))
        self.assertLess(instant(b), instant(c))
        self.assertEqual(instant("2026-11-01T01:00:03.50Z"), instant(c))

    def test_a_guest_is_shown(self):
        v = fixture(rows=[[2, 100, {"set": "s", "day": 9}], [3, 90, {"set": "s", "day": 9, "guest": True}]])
        self.assertEqual([(c["from"], c["to"]) for c in self.result(v)["changes"]], [(1, 2)])

    def test_missing_lists(self):
        cfg = {"runtimes": {"rt": {}}}
        v = fixture([[2, [100,100]], [3, [60,60]]])
        doc = watch(v, cfg)
        self.assertFalse(main_rows(doc)[0]["enough"])
        self.assertEqual(len(doc["meta"]["notes"]), 3)
        for i in ("1", "2"):
            v["numbers"][i]["watch"]["way"]["system"] = i
        self.assertFalse(main_rows(watch(v, cfg)))

    def test_retake_group_and_boundary(self):
        v = fixture([[1, 100], [2, 95]], spread=12)
        doc = watch(v, lists())
        self.assertFalse(doc["again"])
        self.assertIsNone(main_rows(doc)[0]["drop"])
        for i, n in v["numbers"].items():
            for run in n["watch"]["launches"]:
                if i == "2":
                    run["values"][SPEED] = 94
                run["values"][PROMPT] = run["values"][SPEED]
        doc = watch(v, lists())
        self.assertEqual(main_rows(doc)[0]["drop"], "within-spread")
        self.assertEqual(doc["again"][0]["olds"], {SPEED: 1, PROMPT: 1})
        self.assertEqual(len(doc["again"]), 1)

    def test_draft_and_prompt(self):
        v = fixture([[1, 100], [2, 90]])
        a, b = v["numbers"]["1"], v["numbers"]["2"]
        for n in (a, b):
            n["draft"] = dict(mark="d", most=4, mode="on")
        b["watch"].update(prompt_tokens=258, reply_tokens=80)
        self.assertEqual(len(main_rows(watch(v, lists()))), 1)
        b["watch"]["prompt_tokens"] = 259
        self.assertFalse(main_rows(watch(v, lists())))
        b["watch"].update(prompt_tokens=256, reply_tokens=81)
        self.assertFalse(main_rows(watch(v, lists())))
        b["watch"]["reply_tokens"] = 40
        b["draft"]["most"] = 5
        self.assertFalse(main_rows(watch(v, lists())))

    def test_command(self):
        env = dict(os.environ, PYTHONPATH=str(FIX))
        with tempfile.TemporaryDirectory(dir=FIX) as tmp:
            path = Path(tmp)
            src, dest = path / "in.json", path / "out.json"
            def run(code=0, *args):
                p = subprocess.run([sys.executable, "-B", str(HERE / "watch.py"), "--view", str(src),
                                    "--out", str(dest), "--lists", tmp, *args], env=env,
                                   capture_output=True, text=True)
                self.assertEqual(p.returncode, code, p.stderr)
                if code:
                    self.assertNotIn("Traceback", p.stderr)
                    return p.stderr
                return json.loads(dest.read_bytes())
            run(2)
            src.write_text(json.dumps(fixture(rows=[[1, 10]], no_watch=True, spread=None)))
            meta = run()["meta"]
            self.assertEqual(meta["without_watch"], 1)
            self.assertFalse([n for n in meta["notes"] if n.startswith("The list ")])      # --lists adds a layer, it replaces none
            src.write_text(json.dumps(fixture(rows=[[2,100],[2,100],[3,90],[3,90]])))
            runtime = path / "runtimes.jsonl"
            runtime.write_text('{"id":"rt","label":"Test","kinds":["example"],"runner":"matrix"}\n')
            (path / "watched.jsonl").write_text(json.dumps(dict(id="every", **dict.fromkeys(
                ("machines", "processors", "tasks", "models", "runtimes", "measures"), "*"))) + "\n")
            doc = run(0, "--before", str(path / "missing"))
            self.assertEqual(len(doc["changes"]), 1)
            self.assertTrue(any("before" in s for s in doc["meta"]["notes"]))
            first = dest.read_bytes()
            v = json.loads(src.read_bytes())
            v["rows"].reverse()
            v["numbers"] = dict(reversed(list(v["numbers"].items())))
            src.write_text(json.dumps(v))
            run(0, "--before", str(path / "missing"))
            self.assertEqual(first, dest.read_bytes())
            doc["changes"][0]["row"] = "other"
            prior = path / "prior"
            prior.write_text(json.dumps(doc))
            self.assertEqual(run(0, "--before", str(prior))["new"], [])
            for bad in ("{}", "bad", "[]"):
                runtime.write_text('{"id":"rt"}\n' + (bad if bad != "{}" else '{"id":"rt"}'))
                self.assertIn("runtimes.jsonl:2", run(2))

    def test_functions(self):
        rng = random.Random(28042026)
        totals = Counter()
        cfg = lists()
        # Two cells at a time share a device, task and some sessions.
        for batch in range(1000):
            m = rng.choice(list(MEASURES.values()))
            metric = "mem_peak_mb" if m == MEM else m
            v = fixture([[1,1]], spread=None)
            v.update(rows=[], numbers={})
            series, expected = [], {}
            for cell in range(2):
                label = str(cell)
                points, ids = [], []
                series.append(dict(points=points, device="box", backend="GPU", platform="android", task="task"))
                v["rows"].append(dict(id=label, model=label, condition="test", machine="box", processor="gpu",
                                      task="task", cells={"rt":dict(all=ids, show={"newest":{}})}))
                sizes = [rng.randint(1, 14), rng.randint(1, 4), rng.randint(1, 4)]
                levels = [100, rng.randint(60, 140), rng.randint(50, 150)]
                releases = [k for k, n in enumerate(sizes, 1) for _ in range(n)]
                if rng.randrange(2):
                    releases.append(4)  # A new guest runs in turns with the last host.
                    levels.append(rng.randint(50, 150))
                for j, rel in enumerate(releases, 1):
                    i = 100 * cell + j
                    guest = rel == 4
                    day = j - int(guest)
                    value = levels[rel-1] + rng.randint(-6, 6)
                    values = [value + rng.randint(-4, 4) for _ in range(rng.choice([1,2,2,3,3,4]))]
                    n = number(i, rel, values, dict(day=day, guest=guest), m)
                    v["numbers"][str(i)] = n
                    ids.append(i)
                    launches = n["watch"]["launches"]
                    p = dict(engine=n["release"], campaign=n["session"] + ("-guest" if guest else ""),
                             sitting=n["session"], captured=n["day"], run_values={metric: values},
                             runs=[{"time": x["start"], metric:x["values"][m]} for x in launches],
                             vs_prev={}, **{metric:median(values)})
                    if points:
                        old = points[-1]
                        pct = today.diff_pct(p[metric], old[metric], m != MEM)
                        vp = dict(prev_campaign=old["campaign"], pct=pct, engine_changed=old["engine"] != p["engine"])
                        expected[i-1, i] = p["vs_prev"][metric] = vp
                    points.append(p)
            rule.apply_verdicts(series, [metric])
            actual = watch(v, cfg)["pairs"]
            self.assertEqual(len(actual), len(expected))
            for p in actual:
                vp = expected.pop((p["old"], p["new"]))
                want = (vp["verdict"], vp["spread"], vp["confirmed"], rule.change_verdict(vp))
                got = tuple(p[k] for k in ("drop", "spread", "confirmed", "call"))
                totals["pairs"] += 1
                totals["in set"] += p["one_set"]
                if p["why"].startswith("In alternating runs"):
                    want = want[:3] + got[3:]      # another rule: test_every_real_pair_in_turns
                for name, a, b in zip(("drop", "spread", "confirmed", "call"), want, got):
                    totals[name] += a != b
                if got != want and totals["first"] == 0:
                    first = batch, p["old"], p["new"], want, got
                    totals["first"] = 1
            self.assertFalse(expected)
        print(f"2,000 cells, {totals['pairs']:,} pairs ({totals['in set']:,} inside one set). Differences " +
              ", ".join(f"{k} {totals[k]}" for k in ("drop", "spread", "confirmed", "call")), flush=True)
        if totals["first"]:
            self.fail(f"First mismatch (batch, pair, expected, got) {first}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
