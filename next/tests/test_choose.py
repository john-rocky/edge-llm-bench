"""Small launch examples. Each case states its expected result before building the table."""
import ast
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta
from fractions import Fraction
from itertools import combinations, product
import json
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

NEXT = Path(__file__).resolve().parents[1]
LISTS = NEXT / "tests" / "fixtures"
sys.path.insert(0, str(NEXT.parent))
from next import output
from next.check.evidence import Evidence
from next.choose import choose, read_lists

REPLY, FIRST, TOTAL, PROMPT = "decode_tps", "ttft_ms", "total_ms", "prefill_tps"
D1, D2, D3 = "2026-02-01", "2026-02-02", "2026-02-03"


def sample(speed=None, total=None, tokens=3, counts=True, **extra):
    values = {REPLY: speed, TOTAL: total, **extra}
    return dict(n=1, counts=counts, role="later", prompt_tokens=30, reply_tokens=tokens,
                values={m: v if isinstance(v, dict) else dict(v=v, how="timed")
                        for m, v in values.items() if v is not None})


def estimate(v, low, high):
    return dict(v=v, low=low, high=high, how="estimate")


def run(i, runtime="reed", speed=10, total=100, day=D1, release=1, mark="leaf",
        bits="4", hour=1, facts=None, **changes):
    conditions = dict(bits=bits, draft=False, context="usual", reply="later")
    conditions.update(facts or {})
    launch = dict(id=i, source=[i + ".json"], machine="tulip", processor="iris",
                  model="finch", task="verse", unit="blue", system="spring",
                  set=day, start=f"{day}T{hour:02}:00:00Z", day=day, program="read",
                  runtime=runtime, release=f"r{release}" if isinstance(release, int) else release, order=[release], release_day=None,
                  file=dict(mark=mark, name=mark, public=True, bits=bits, bytes=1024),
                  conditions=conditions, settings={}, purpose="cell", context=1024, draft=None,
                  passes=[sample(speed, total)], notes=[], broken=None, command="go")
    launch.update(changes)
    return launch


def serialized(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, ensure_ascii=False).encode()


def recency(n):
    return n["day"], datetime.fromisoformat(n["start"].replace("Z", "+00:00"))


def release_key(n):
    if n.get("order") is not None:
        return 1, n["order"], recency(n)
    return 0, n.get("release_day") or n["day"], recency(n)


class Table(unittest.TestCase):
    def setUp(self):
        self.lists = read_lists.read(LISTS)

    def table(self, *launches, **options):
        made = options.pop("made", None)
        self.view, self.pairs, self.where = choose(launches, self.lists, options, made=made)
        self.rows = self.view["rows"]
        self.nums = {int(i): n for i, n in self.view["numbers"].items()}
        self.verify(launches)
        return serialized((self.view, self.pairs, self.where))

    def verify(self, launches):
        self.assertEqual(self.view["contract"], 3)
        self.assertEqual(set(self.where), {x["id"] for x in launches})
        for name in ("machines", "processors", "tasks", "models", "conditions", "runtimes", "measures"):
            catalog = self.view[name]
            ids = [line["id"] for line in catalog]
            listed = self.lists.get("columns" if name == "conditions" else name, {})
            if name == "conditions":
                cols = [read_lists.column_of(self.lists, x.get("conditions") or {}, x.get("runtime"), x.get("machine"))
                        for x in launches if isinstance(self.where[x["id"]], list)]
                extra = dict.fromkeys(c.id for c in read_lists.columns_in_order(self.lists, cols) if c.id not in listed)
                # A line with "*" gives its place to the values that it opened.
                wanted = [i for k in listed for i in ([e for e in extra if e.startswith(k + "|")] or [k])]
                self.assertEqual(ids, wanted + [e for e in extra if e not in wanted])
            else:
                self.assertEqual(ids, [k for k in listed if k in ids] + sorted(set(ids) - listed.keys()))
            self.assertTrue(all(line.get("label") for line in catalog))
        last = self.verify_launches(launches)
        measures = {m["id"]: m for m in self.view["measures"]}
        groups = self.verify_cells(last, measures)
        self.verify_pairs(groups, last, measures)

    def verify_launches(self, launches):
        counts, last = Counter(), {}
        for x in launches:
            dest = self.where[x["id"]]
            if isinstance(dest, list):
                self.assertEqual(len(dest), 1)
                n = self.nums[dest[0]]
                i = dest[0]
                if i not in last or recency(x) > recency(last[i]):
                    last[i] = x
                for field in ("runtime", "unit", "system",
                              "release", "program", "settings", "conditions", "draft", "context"):
                    expected = x.get(field)
                    if field == "release":
                        line = self.lists.get("releases", {}).get((x["runtime"], expected), {})
                        self.assertEqual(n.get("label"), line.get("label"))
                        expected = expected or "not told"
                    self.assertEqual(n.get(field), None if expected in ({}, [], "") else expected)
                self.assertEqual(n["file"]["mark"], x["file"]["mark"])
                self.assertEqual(n["session"], x["set"])
                counts.update(dest)
            else:
                self.assertIsInstance(dest, str)
                self.assertTrue(dest)
        self.assertEqual(counts, {i: n["runs"] for i, n in self.nums.items()})
        return last

    def verify_cells(self, last, measures):
        listed = {c["id"] for c in self.view["conditions"] if c["listed"]}
        order = [r["id"] for r in self.view["runtimes"]]
        groups, seen = defaultdict(list), []
        for row in self.rows:
            for field in ("machine", "processor", "model", "task", "condition"):
                self.assertIn(row[field], [line["id"] for line in self.view[field + "s"]])
            base = tuple(row[k] for k in ("machine", "processor", "model", "task"))
            self.assertTrue(any(c["all"] for c in row["cells"].values()))
            for r, cell in row["cells"].items():
                seen.extend(cell["all"])
                ns = [self.nums[i] for i in cell["all"]]
                self.assertEqual(cell["all"], sorted(cell["all"], key=lambda i: release_key(last[i]), reverse=True))
                for i, n in zip(cell["all"], ns):
                    self.assertEqual(n["runtime"], r)
                    self.assertIsInstance(i, int)
                    self.assertTrue(n["values"].keys() <= measures.keys())
                    self.assertEqual(tuple(last[i][k] for k in ("machine", "processor", "model", "task")), base)
                    col = read_lists.column_of(self.lists, n.get("conditions") or {}, r, row["machine"])
                    self.assertEqual(col.id, row["condition"])
                for spec in self.view["views"]:
                    v = spec["id"]
                    shown = cell.get("show", {}).get(v, {})
                    if not shown or shown.keys() != measures.keys():
                        why = cell["why"].get(v, cell["why"].get("*"))
                        if isinstance(why, dict): self.assertEqual(why.keys(), measures.keys() - shown.keys())
                        self.assertTrue(all(w.strip() for w in (why.values() if isinstance(why, dict) else [why])))
                    best = cell.get("best", {}).get(v, [])
                    self.assertEqual(best, [m for m in measures if m in best and m in shown])
                    if row["condition"] not in listed:
                        self.assertFalse(best)
                    for m, i in shown.items():
                        self.assertIn(i, cell["all"])
                        self.assertIn(m, measures)
                        self.assertIn(m, self.nums[i]["values"])
                        if spec.get("one_day"):
                            self.assertEqual(row["day"], self.nums[i]["day"])
                        groups[base, v, m].append((order.index(r), i, row["id"]))
        self.assertCountEqual(seen, self.nums.keys())
        return groups

    def verify_pairs(self, groups, last, measures):
        expected = []
        for (_, v, m), group in groups.items():
            group.sort(key=lambda t: t[0])
            for (r, a, row), (s, b, _) in combinations(group, 2):
                if r != s:
                    expected.append((row, v, m, a, b))
        actual = []
        for p in self.pairs:
            row, v, m, a, b = [p[f] for f in ("row", "view", "measure", "a", "b")]
            if not p.get("strongest"):
                actual.append((row, v, m, a, b))
            self.assertEqual(p["may"], not p["why"])
            self.assertEqual(p["order"] == "open", not p["may"])
            self.assertIn(p["order"], ("open", "a", "b", "same"))
            if p["may"]:
                self.verify_order(p, dict(last[a], **self.nums[a]), dict(last[b], **self.nums[b]), measures[m])
        self.assertCountEqual(actual, expected)

    def verify_order(self, p, a, b, measure):
        m = measure["id"]
        kind = self.lists["machines"].get(a["machine"], {}).get("kind", "")
        widths = self.lists["widths"]
        width = next(widths[x, y, z, t] for x in (a["machine"], "kind:" + kind, "*")
                     for y in (a["processor"], "*") for z in (m, "*")
                     for t in (a["task"], "*") if (x, y, z, t) in widths)
        def ends(n):
            value = n["values"][m]
            if "order" in value:        # orders are read from this clock
                return (value["order"]["v"],)
            return (value["low"], value["high"]) if value.get("how") == "estimate" else (value["v"],)
        for x, y in product(ends(a), ends(b)):
            if x == y:
                self.assertEqual(p["order"], "same")
                continue
            winner = "a" if (x > y) == (measure["better"] == "high") else "b"
            better, worse = (a, b) if winner == "a" else (b, a)
            limit = (1 + Fraction(str(width["percent"])) / 100) * self.allowance(better, worse, kind, m)
            gap = Fraction(str(max(x, y))) / Fraction(str(min(x, y)))
            self.assertEqual(p["order"], winner if gap > limit and abs(x-y) > width.get("least", 0) else "same")

    def allowance(self, better, worse, kind, measure):
        x, y = better.get("context"), worse.get("context")
        if x == y or not y:
            return 1
        ratio = Fraction(max(x, y), min(x, y)) if x else None
        rules = self.lists["allowances"]
        def first(runtime):
            for line in rules.values():
                if (line["runtime"] == runtime and line["machine"] in (better["machine"], "kind:" + kind, "*")
                        and line["processor"] in (better["processor"], "*") and line["measure"] in (measure, "*")
                        and (ratio is None or Fraction(str(line.get("up_to", ratio))) >= ratio)):
                    return line
        applicable = [first(n["runtime"]) for n in (better, worse)]
        lines = [r for r in applicable if r]
        self.assertTrue(lines)
        if x and x > y:
            return 1 + min(Fraction(str(r["faster"])) for r in lines) / 100
        limits = [1 + Fraction(str(r["slower"])) / 100 for r in lines if r["slower"] != "ratio"]
        cap = first("*")
        if ratio and cap and cap["slower"] == "ratio":
            limits.append(ratio * Fraction(str(cap.get("ratio_times", 1))))
        return min(limits)

    def cell(self, runtime="reed", row=0):
        return self.rows[row]["cells"][runtime]

    def shown(self, view="newest", measure=REPLY, **kw):
        return self.nums[self.cell(**kw)["show"][view][measure]]

    def words(self, view="newest", **kw):
        return self.cell(**kw).get("beside", {}).get(view, [])

    def pair(self, view="newest", measure=REPLY):
        found = [p for p in self.pairs if p["view"] == view and p["measure"] == measure]
        self.assertEqual(len(found), 1)
        return found[0]

    def winners(self, view="newest", measure=REPLY):
        return [r for row in self.rows for r, c in row["cells"].items() if measure in c.get("best", {}).get(view, [])]


class Choices(Table):
    def test_package_words(self):
        entry = self.lists["runtimes"]["reed"]
        entry["programs"] = {"linux-x64": dict(python=["reed", "read", "helper"])}
        x = run("one", order=None)
        before = self.table(x, run("two", runtime="ash"))
        x["packages"] = {"helper":"5", "other":"3", "read":"2", "reed":"1"}
        self.table(x, run("two", runtime="ash"))
        words = self.nums[self.where["one"][0]]["words"]
        self.assertEqual(words[:3], ["not a release", "with read 2", "with helper 5"])
        self.assertEqual(self.nums[self.where["one"][0]].pop("packages"), {"reed":"1", "read":"2", "helper":"5"})
        for beside in self.cell()["beside"].values():
            self.assertEqual(beside[:3], words[:3])
            del beside[1:3]
        del words[1:3]
        self.assertEqual(before, serialized((self.view, self.pairs, self.where)))

    def test_package_order(self):
        self.lists["runtimes"]["reed"]["programs"] = {"linux-x64": dict(python=["reed", "read"])}
        self.table(run("old", speed=100, packages={"reed":"1", "read":"2"}),
                   run("new", release=2, day=D2, passes=[sample(10)], packages={"reed":"2", "read":"3"}))
        words = self.words("fastest")
        self.assertEqual(words[words.index("older release")+1], "with read 2")

    def test_alone(self):
        # A solitary runtime has neither a pair nor a winner.
        self.table(run("a"))
        self.assertFalse(self.winners())
        self.assertFalse(self.pairs)
        self.assertEqual(self.shown("fastest")["answers"], "All right")

    def test_widths_of_the_page(self):
        """One entry for each table and measure, and none where two pairs of that place ask for different percents."""
        from next.output import widths
        rows = [dict(id="r1", machine="M", processor="gpu", model="a", task="t"), dict(id="r2", machine="M", processor="gpu", model="b", task="t"), dict(id="r3", machine="M", processor="cpu", model="a", task="t")]
        pair = lambda row, measure, width: dict(row=row, measure=measure, width=width)
        place = lambda processor, measure, percent: dict(machine="M", processor=processor, task="t", measure=measure, percent=percent)
        self.assertEqual(widths(rows, [pair("r1", "decode_tps", 5.0), pair("r2", "decode_tps", 5.0), pair("r3", "decode_tps", 7.0)]), [place("gpu", "decode_tps", 5.0), place("cpu", "decode_tps", 7.0)])
        self.assertEqual(widths(rows, [pair("r1", "decode_tps", 5.0), pair("r2", "decode_tps", 6.0), pair("r1", "ttft_ms", 9.0)]), [place("gpu", "ttft_ms", 9.0)])
        self.assertEqual(widths(rows, [dict(row="r1", measure="decode_tps")]), [])          # no line of the list for the place

    def test_two_releases_one_night(self):
        # r10 precedes r2 even if r2 ran later. Day uses newest too.
        self.table(run("a", release=2, hour=3), run("b", release=10), run("c", "ash"))
        self.assertEqual(self.cell()["all"], [self.where["b"][0], self.where["a"][0]])
        self.assertEqual(self.shown()["release"], "r10")
        self.assertEqual(self.shown("day")["release"], "r10")

    def test_older_faster(self):
        # r1 wins fastest, and only that view says older release.
        self.table(run("a", total=10), run("b", release=2, day=D2))
        self.assertEqual(self.shown("fastest")["release"], "r1")
        self.assertEqual(self.words("fastest"), ["older release"])
        self.assertEqual(self.words(), [dict(text="older version faster: 10", measure=TOTAL)])
        # Where the file is another one too, the release alone is not the difference.
        self.table(run("a", total=10, mark="stem"), run("b", release=2, day=D2))
        self.assertEqual(self.words(), [dict(text="older version with another file faster: 10", measure=TOTAL)])
        fast, shown = self.nums[self.cell()["show"]["fastest"][TOTAL]], self.nums[self.cell()["show"]["newest"][TOTAL]]
        for order, what in (([3], "newer version"), (None, "another build")):
            other = dict(fast, release="own", order=order, complete=True, checked=True, counted_by=None)
            self.assertTrue(output.faster(other, dict(shown, counted_by=None), TOTAL, dict(digits=[[0, 0]]), False).startswith(what + " with another file faster: "))

    def test_five_nights(self):
        # Both loose views take night five. Night two survives for day.
        nights = [run(str(i), day=f"2026-02-0{i}", total=i) for i in range(1, 6)]
        self.table(*nights, run("b", "ash", day=D2))
        for v in ("newest", "fastest"):
            self.assertEqual(self.shown(v)["source"], "5.json")
        self.assertEqual(self.shown("day")["day"], D2)
        self.assertEqual(self.rows[0]["coverage"]["day"], [2, 2])

    def test_renewed_system(self):
        # The old faster system cannot represent this variant in either view.
        self.table(run("a", total=1), run("b", day=D2, system="summer"))
        self.assertEqual([self.shown(v)["system"] for v in ("newest", "fastest")], ["summer"] * 2)

    def test_files_one_pick(self):
        # The faster total supplies both reply and prompt, even the weaker prompt.
        self.table(run("a", passes=[sample(12, 50, ttft_ms=10, prefill_tps=5)]),
                   run("b", mark="stem", passes=[sample(10, 90, ttft_ms=15, prefill_tps=20)]), run("c", "ash"))
        for v in ("newest", "fastest", "day"):
            self.assertEqual(set(self.cell()["show"][v].values()), set(self.where["a"]))

    def test_separate_by_measure(self):
        # r1 wins only reply. List selects by measure, argument restores time.
        a = run("a", passes=[sample(30, 300, ttft_ms=240)])
        b = run("b", release=2, passes=[sample(10, 210, ttft_ms=10)])
        self.lists["options"]["fastest_by"]["value"] = "measure"
        self.table(a, b)
        self.assertEqual(self.shown("fastest")["release"], "r1")
        self.assertEqual(self.shown("fastest", TOTAL)["release"], "r2")
        self.assertEqual(self.words("fastest"), [dict(text="older release", measure=REPLY)])
        self.table(a, b, fastest_by="time")
        self.assertEqual(self.shown("fastest")["release"], "r2")

    def test_common_length(self):
        # At 3 tokens the times are 210 and 120, though b actually took 220.
        a = run("a", passes=[sample(10, tokens=3, ttft_ms=10)])
        b = run("b", mark="stem", passes=[sample(20, tokens=5, ttft_ms=20)])
        self.table(a, b)
        self.assertEqual(self.shown()["source"], "b.json")
        self.assertEqual(self.shown()["values"][TOTAL]["v"], 220)
        # A task asking for one token reverses the choice.
        self.lists["tasks"]["verse"]["tokens"] = 1
        self.table(a, b)
        self.assertEqual(self.shown()["source"], "a.json")

    def test_missing_time(self):
        # A time beats none. With neither, the first available listed measure wins.
        self.table(run("a", passes=[sample(2, ttft_ms=10)]), run("b", mark="stem", day=D2, total=None))
        self.assertEqual(self.shown()["source"], "a.json")
        self.table(run("a", passes=[sample(2, prefill_tps=10)]),
                   run("b", mark="stem", passes=[sample(20, prefill_tps=5)]))
        self.assertEqual(self.shown()["source"], "a.json")

    def test_cutoff(self):
        # A later single launch cannot displace the pair.
        self.lists["machines"]["tulip"]["complete"]["*"]["launches"] = 2
        self.table(run("a"), run("b"), run("c", day=D2, total=1))
        self.assertEqual(self.shown()["runs"], 2)
        self.assertEqual(self.shown("fastest")["day"], D1)

    def test_new_release_cutoff(self):
        # r1 stays, both release warnings appear, and the faster time of r2 with its runs.
        self.lists["machines"]["tulip"]["complete"]["*"]["launches"] = 2
        self.table(run("a"), run("b"), run("c", release=2, total=1))
        self.assertEqual(self.shown()["release"], "r1")
        self.assertEqual(self.words(), ["older release", "a newer release has no complete set yet", dict(text="newer version faster: 1 (1 of 2 runs)", measure=TOTAL)])

    def test_pass_cutoff(self):
        # Processor asks for two passes. One pass can show but cannot compare.
        self.lists["machines"]["tulip"].update(launches=8, complete={"iris": {"passes": 2}})
        self.table(run("a", passes=[sample(1e308), sample(1e308)]), run("b", "ash"))
        self.assertEqual(self.shown()["passes"], 2)
        self.assertFalse(self.words())
        self.assertEqual(self.shown()["values"][REPLY]["v"], 1e308)
        self.assertEqual(self.words(runtime="ash"), ["1 of 2 passes"])
        self.assertEqual(self.pair()["why"], "too few runs")

    def test_missing_pass_names_the_numbers_clock(self):
        self.lists["machines"]["tulip"]["complete"] = {"iris": {"passes": 3}}
        self.lists["measures"][FIRST]["first_text"] = {"label": "Visible text"}
        self.lists["measures"][PROMPT]["first_text"] = {"about": "Up to visible text"}
        def passes(text):
            return [dict(sample(10, ttft_ms=20, prefill_tps=100), first_text=text) for _ in range(2)] + [sample(10)]
        self.table(run("a", passes=passes(True)), run("b", "ash", passes=passes(False)))
        for runtime, label in (("reed", "Visible text"), ("ash", "First token")):
            words = self.shown(runtime=runtime)["words"]
            self.assertIn(label + ": 2 of 3 passes", words)
            self.assertIn("Prompt: 2 of 3 passes", words)

    def test_build_with_release(self):
        # Even a complete build loses to an incomplete numbered release.
        self.lists["machines"]["tulip"]["complete"]["*"]["launches"] = 2
        self.table(run("a", order=None, release=2, total=1), run("b", order=None, release=2, total=1), run("c"))
        for v in ("newest", "fastest"):
            self.assertEqual(self.shown(v)["source"], "c.json")
        self.assertEqual(self.words(), ["1 of 2 runs"])

    def test_build_alone(self):
        # The newest build day wins newest. Fastest may still take the older build.
        self.table(run("a", order=None, release_day=D3), run("b", release=2, order=None, day=D2, total=1))
        self.assertEqual(self.shown()["source"], "a.json")
        self.assertEqual(self.shown("fastest")["source"], "b.json")
        self.assertEqual(self.words(), ["not a release", dict(text="another build faster: 1 (not a release)", measure=TOTAL)])

    def test_failed_fastest(self):
        # A failed check loses within r1, but a failed r2 can appear in newest.
        self.table(run("a"), run("b", mark="bark", total=1))
        self.assertEqual(self.shown("fastest")["source"], "a.json")
        self.assertEqual(self.shown()["source"], "a.json")
        self.table(run("b", mark="bark", release=2), run("c", "ash"))
        self.assertFalse(self.cell()["show"].get("fastest"))
        self.assertEqual(self.cell()["why"]["fastest"], "The only file failed the check of its answers")
        self.assertEqual(self.words(), ["answers failed the check"])
        self.assertEqual(self.pair()["why"], "answers failed the check")

    def test_unchecked_fastest(self):
        # Only newest may introduce an unchecked file into fastest.
        self.table(run("a", mark="moss", total=1), run("b", release=2))
        self.assertEqual(self.shown("fastest")["source"], "b.json")
        self.table(run("a", mark="moss", release=2, total=1), run("b"))
        self.assertEqual(self.words("fastest"), ["answers not checked"])
        self.assertEqual(self.shown("fastest")["source"], "a.json")

    def test_fastest_keeps_a_set_that_stepped_aside_in_newest(self):
        """A later measurement, by another program, takes the place in Newest. The faster one before it stays in Fastest, with its words, also if nobody checked its answers."""
        held = "clock ceiling fell"
        self.lists.setdefault("asides", {})[held] = dict(id=held, label=held, views=["*"])
        def picks(*launches):
            self.table(*launches, run("z", "ash"))
            return [(self.shown(v) or {}).get("source") for v in ("newest", "fastest")]
        for more, words in ((dict(mark="moss"), ["answers not checked"]), (dict(asides=[held]), [held])):
            again = lambda i, day, total, program="read": run(i, day=day, total=total, program=program, **more)
            with self.subTest(more=more):
                self.assertEqual(picks(again("a", D1, 1), again("b", D2, 10, "write")), ["b.json", "a.json"])
                self.assertEqual(self.words("fastest"), words)
                self.assertEqual(picks(again("a", D1, 1), again("b", D2, 10, "write"), again("c", D3, 5, "write")), ["c.json", "a.json"])
                self.assertEqual(picks(again("a", D1, 10), again("b", D2, 1, "write")), ["b.json", "b.json"])
        # What was not in Newest's choice before is no guest now: a failed check, an older release or a warning more.
        slow = run("b", mark="moss", day=D2, total=10, program="write")
        for other in (run("a", mark="bark", total=1), run("a", mark="moss", release=0, total=1), run("a", mark="moss", asides=[held], total=1)):
            self.assertEqual(picks(other, slow), ["b.json", "b.json"], other)

    def test_public_class(self):
        # A public file with no check precedes a newer checked file that only its maker has.
        x = run("a", release=2, total=1)
        x["file"]["public"] = False
        self.table(x, run("b", mark="moss"))
        self.assertEqual(self.shown("fastest")["source"], "b.json")
        self.table(x)
        self.assertEqual(self.words(), ["file not public"])

    def test_variant_and_purpose(self):
        # Changing program or settings creates choices. Purpose never demotes a launch.
        self.table(run("a", total=1, settings={"wind": 2}), run("b", day=D2, total=10, settings={"wind": 2}),
                   run("c", program="write", total=5),
                   run("d", settings={"wind": 3}, purpose="trial", total=3))
        self.assertEqual(self.shown()["purpose"], "trial")
        self.assertEqual(self.shown("fastest")["source"], "d.json")

    def test_newest_takes_the_later_measurement_of_a_file(self):
        """Another program measured the same release and file again, and the reply came later."""
        def newest(*launches):
            self.table(*launches, run("z", "ash"))
            return self.shown()["source"][0], self.shown("fastest")["source"][0]
        old = run("a", total=1, settings={"wind": 2, "sampler": "engine-default"})
        again = lambda **more: run("b", **{**dict(day=D2, total=10, program="write", settings={"sampler": "as the file or the engine sets it"}), **more})
        self.assertEqual(newest(old, again()), ("b", "a"))
        self.assertEqual(newest(old, again(release="1", order=[1])), ("b", "a"))     # the same release, as another program writes it
        self.assertEqual(newest(dict(old, settings={"sampler": "model file: top-k 20"}), again()), ("b", "a"))       # nobody set it: what the file says counts
        for name, shown in (("x", "b"), ("y", "a")):        # two builds without a number, of one day
            self.assertEqual(newest(dict(old, release="x", order=None, release_day=D1), again(release=name, order=None, release_day=D1))[0], shown)
        # The same day, an older release, another file, another setting or fewer runs: the quicker reply stays.
        for more in (dict(day=D1), dict(release=0), dict(mark="stem"), dict(settings={"wind": 3}), dict(settings={"sampler": "greedy"}), dict(settings={"sampler": []})):
            self.assertEqual(newest(old, again(**more)), ("a", "a"), more)
        self.assertEqual(newest(old, dict(old, id="c", source=["c.json"], hour=2), again())[0], "a")
        # What ran beside it is said and holds nothing back, as with two sets of one program.
        beside = "other programs ran beside it"
        self.lists.setdefault("asides", {})[beside] = dict(id=beside, label=beside, views=[])
        for program in ("write", old["program"]):
            self.assertEqual(newest(old, again(asides=[beside], program=program, settings=old["settings"]))[0], "b", program)
            self.assertIn(beside, self.words())
        # Of two files the quicker one still stands, each with its later measurement.
        self.assertEqual(newest(old, again(), run("d", mark="stem", total=5))[0], "d")
        self.assertEqual(newest(old, again(), run("d", mark="stem", total=20))[0], "b")

    def test_offsets_and_ties(self):
        # 16:00 UTC follows 18:00+03. Set, mark and launch id break remaining ties.
        self.table(run("a", start=D1 + "T18:00:00+03:00", set="early", total=1),
                   run("b", start=D1 + "T16:00:00Z", set="late"))
        self.assertEqual(self.shown("fastest")["session"], "late")
        self.table(run("a", set="second"), run("z", set="first", mark="stem"), run("y", set="first"))
        self.assertEqual(self.shown()["source"], "y.json")
        self.table(run("z"), run("a", system="summer"))
        self.assertEqual(self.shown()["source"], "a.json")


class Placement(Table):
    def test_group_identity(self):
        # Matching marks merge aliases. Each other change separates a number.
        alias = run("b")
        alias["file"].update(name="pretend_8bit.bin", bits="8")
        self.table(run("a"), alias, run("c", unit="red"), run("d", system="fall"),
                   run("e", context=2048), run("f", facts={"breeze": "calm"}), run("g", mark="stem"))
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(len(self.nums), 6)
        self.assertEqual(self.where["a"], self.where["b"])

    def test_medians_details(self):
        # Launch medians 6, 40, 90 give 40. A timed pass stands in an estimate with its value at both ends, and an end is made as the value is: 6, 30, 50 and 6, 50, 100.
        self.table(run("a", hour=3, passes=[sample(2), sample(6), sample(100), sample(900, counts=False)],
                       known={"bits": "list", "task": "list"}, notes=["hot", "warm"]),
                   run("b", hour=2, passes=[sample(10), sample(estimate(70, 50, 90))],
                       known={"bits": "name", "task": "record"}, source=["one", "two"], notes=["warm"]),
                   run("c", hour=1, passes=[sample(estimate(90, 50, 100), tokens=5)], command="first"))
        n = self.shown()
        self.assertEqual([n["values"][REPLY].get(k, "timed") for k in ("v", "low", "high", "how")], [40, 30, 50, "estimate"])
        self.assertEqual((n["runs"], n["passes"], n["reply_tokens"]), (3, 6, 3))
        self.assertEqual(n["known"], {"bits": "name"})
        self.assertEqual(n["records"], 4)
        self.assertNotIn("sources", n)
        self.assertEqual([n["source"], n["command"], n["notes"]], ["c.json", "first", ["warm", "hot"]])

    def test_the_second_check_reads_the_same_launches(self):
        # An estimate between two near ends gives its launch a speed. Where the chooser and the check do not agree on it, the page leaves the number out.
        timed, near, far, endless = dict(v=100, how="timed"), estimate(101, 100, 105), estimate(101, 100, 105.01), estimate(101, None, 101)
        for middle, more, prompts in ((near, (), [100, 101, 100]), (far, (), [None]*3), (endless, (), [None]*3), (dict(near, engine=105), (), [None, 105, None]),
                                      (near, [timed], [100]*3), (far, [timed], [None]*3)):
            with self.subTest(middle=middle, more=more):
                launches = [run(i, hour=h, passes=[sample(v, None, **{PROMPT: v}) for v in vs]) for h, (i, vs) in enumerate((("a", [timed]), ("b", [middle, *more]), ("c", [timed])), 1)]
                self.table(*launches)
                mine, = (n["watch"] for n in self.nums.values())
                other, = (n.data["watch"] for n in Evidence(launches, self.lists).numbers)
                self.assertEqual((mine["launches"], mine.get("own")), (other["launches"], other.get("own")))
                self.assertEqual([r["values"].get(PROMPT) for r in mine["launches"]], prompts)
                self.assertEqual([r["values"].get(REPLY) for r in mine["launches"]], [100, 100 if more else 101 if middle["low"] and middle["high"] <= 105 else None, 100])

    def test_estimate_aggregation(self):
        # Launch medians 8 and 14 give 11, and in the same way 7 and 12 the lower end, 10 and 17 the upper one.
        self.table(run("a", passes=[sample(estimate(6, 5, 8)), sample(estimate(10, 9, 12))]),
                   run("b", passes=[sample(estimate(14, 12, 17))]))
        value = self.shown()["values"][REPLY]
        self.assertEqual([value[k] for k in ("v", "low", "high", "how")], [11, 9.5, 13.5, "estimate"])

    def test_per_pass_total(self):
        # Separate passes cannot manufacture a total. Two valid totals give median 370.5.
        self.table(run("a", passes=[sample(ttft_ms=100), sample(10)]))
        self.assertNotIn(TOTAL, self.shown()["values"])
        self.assertEqual(self.cell()["why"]["newest"], "Not part of this measurement")
        self.table(run("a", passes=[sample(4, ttft_ms=1), sample(10, ttft_ms=40)]))
        self.assertEqual(self.shown()["values"][TOTAL]["v"], 370.5)

    def test_a_withheld_time_says_why(self):
        number = {"ran_on": None, "notes": ["the order is not even"]}
        line = {"says": "the order is not even", "measures": ["ttft_ms", TOTAL]}
        measures = [REPLY, "ttft_ms", TOTAL, "memory_mb"]
        reasons = output.absent({REPLY: number}, measures, (), [line, {"says": "another rule", "measures": ["memory_mb"]}])
        self.assertEqual(reasons, {"ttft_ms": line["says"], TOTAL: line["says"], "memory_mb": "Not part of this measurement"})
        self.assertEqual(output.absent({REPLY: dict(number, notes=[])}, measures, (), [line]), "Not part of this measurement")

    def test_derived_ends(self):
        # 2 more tokens at 5..20/s with 10..20 ms startup take 110..420 ms.
        self.table(run("a", passes=[sample(estimate(10, 5, 20), ttft_ms=estimate(15, 10, 20))]))
        v = self.shown()["values"][TOTAL]
        self.assertEqual([v[k] for k in ("v", "low", "high", "how")], [215, 110, 420, "estimate"])
        self.table(run("a", passes=[sample(tokens=1, ttft_ms=10)]))
        self.assertEqual(self.shown(measure=TOTAL)["values"][TOTAL]["v"], 10)

    def test_bits_and_across(self):
        # Only across permits the 8-bit result to win.
        a, b = run("a"), run("b", "ash", 20, bits="8")
        self.table(a, b)
        self.assertEqual(self.pair()["why"], "Bits: 4 beside 8")
        self.assertFalse(self.winners())
        self.table(a, b, across=["bits"])
        self.assertTrue(self.pair()["may"])
        self.assertEqual(self.winners(), ["ash"])

    def test_draft(self):
        # The wildcard lists guessing. Draft details separate both numbers and variants.
        guess = dict(name="Pip", mark="pip", most=2)
        self.table(run("a", draft=guess, facts={"draft": True}, total=1),
                   run("b", draft=dict(guess, most=4), facts={"draft": True}, day=D2),
                   run("c", "ash"), across=["bits"])
        self.assertEqual(len(self.nums), 3)
        self.assertEqual(self.shown(row=1)["draft"]["most"], 2)
        self.assertEqual(self.words(row=1), ["draft model Pip"])
        self.assertIn("Guesser", self.pair()["why"])

    def test_reply_rows(self):
        # A first reply cannot share the later row.
        self.table(run("a", facts={"reply": "first"}), run("b", "ash"))
        self.assertEqual([r["condition"] for r in self.rows], ["four", "opening"])
        self.assertIn("Turn: first beside later", self.pair()["why"])

    def test_unknown_condition(self):
        # Unlisted initially. A new line in a copy authorizes the same pair.
        a, b = run("a", facts={"light": "bright"}), run("b", "ash", facts={"light": "bright"})
        self.table(a, b)
        self.assertFalse(self.view["conditions"][-1]["listed"])
        self.assertEqual(self.pair()["why"], "this column is not in the list")
        with tempfile.TemporaryDirectory(dir=NEXT.parents[1]) as tmp:
            folder = shutil.copytree(LISTS, Path(tmp) / "lists")
            with (folder / "columns.jsonl").open("a") as f:
                print(json.dumps(dict(id="sun", label="Sun", when={"bits": "4", "light": "bright"})), file=f)
            with self.assertRaisesRegex(ValueError, "columns.jsonl:6:.*light"):
                read_lists.read(folder)
            with (folder / "facts.jsonl").open("a") as f:
                print(json.dumps(dict(id="light", label="Light", apart=True)), file=f)
            self.lists = read_lists.read(folder)
            self.table(a, b)
            self.assertEqual(self.winners(), ["reed", "ash"])

    def test_missing_fact_wildcard(self):
        # The wildcard cannot match the required missing width. Exact wins over wildcard.
        self.lists["columns"] = dict(anything=dict(id="anything", label="Any", when={"bits": "*"}),
                                     **self.lists["columns"])
        self.table(run("a", conditions={}), run("b", "ash"), run("c", "birch", bits="32"))
        by_id = {c["id"]: c for c in self.view["conditions"]}
        for row in self.rows:
            for r, cell in row["cells"].items():
                if cell["all"]:
                    col = by_id[row["condition"]]
                    self.assertEqual(col["listed"], r != "reed")
                    if r == "reed":
                        self.assertIn("not told", col["label"])
                    elif r == "ash":
                        self.assertEqual(col["id"], "four")
                    else:
                        self.assertEqual(col["id"], "anything|bits=32")

    def test_unknown_types(self):
        # The real reader treats 1 and "1" alike but keeps true and null distinct.
        self.table(*(run(str(i), facts={"light": v}) for i, v in enumerate([1, "1", True, None, "a+b"])),
                   run("other", facts={"light": "a", "b": True}))
        self.assertEqual(len(self.rows), 5)

    def test_unknown_runtime(self):
        # Unknown runtimes sort after the listed ones alphabetically and never compare.
        self.table(run("z", "sedge"), run("a", "pine"), run("b"))
        self.assertEqual([r["label"] for r in self.view["runtimes"][-2:]], ["pine", "sedge"])
        self.assertFalse(self.winners())
        self.assertIn("pine is not in the list", self.pairs[0]["why"])

    def test_unknown_machine(self):
        # A new machine inherits the global width.
        self.table(run("a", machine="island"), run("b", "ash", 20, machine="island"))
        self.assertEqual(self.view["machines"][-1]["label"], "island")
        self.assertEqual(self.winners(), ["ash"])
        self.assertIn("width of this machine not measured", self.words())

    def test_unknown_measure(self):
        # With the measures list missing, even new values stay visible under their own labels.
        del self.lists["measures"]
        self.table(run("a", passes=[sample(watts=3)], processor="wave", model="owl", task="song"))
        for k, last in dict(measures="watts", processors="wave", models="owl", tasks="song").items():
            self.assertEqual(self.view[k][-1]["label"], last)
        self.assertEqual(self.shown(measure="watts")["values"]["watts"]["v"], 3)

    def test_empty(self):
        # Empty input yields no rows. No lists still leaves unknown data visible.
        self.lists = {}
        self.table()
        self.assertEqual((self.rows, self.nums, self.pairs, self.where), ([], {}, [], {}))
        self.table(run("a"), run("b", "ash"))
        self.assertEqual(self.shown()["source"], "a.json")
        self.assertFalse(self.winners())

    def test_usuals(self):
        # Exact override of a wildcard admits two values for one runtime.
        for r, usual in [("*", "dim"), ("reed", ["bright", "orange"])]:
            self.lists["usuals"]["light", r, "*"] = dict(fact="light", runtime=r, machine="*", usual=usual)
        self.lists["facts"]["light"] = dict(id="light", label="Light", usual="off", apart=True)
        self.table(run("a", facts={"light": "orange"}), run("b", "ash", facts={"light": "orange"}))
        self.assertEqual(self.rows[0]["condition"], "four")
        self.assertEqual(len(self.rows), 2)


class Days(Table):
    def test_different_days(self):
        # Loose views compare. Adding day to apart blocks the chosen view.
        data = run("a"), run("b", "ash", 20, day=D2)
        self.table(*data)
        self.assertEqual(self.winners(), ["ash"])
        self.assertEqual(self.words(), ["another day"])
        self.assertFalse(self.words(runtime="ash"))
        self.lists["views"]["newest"]["apart"] = ["day"]
        self.table(*data)
        self.assertEqual(self.pair()["why"], "another day")
        self.assertTrue(self.pair("fastest")["may"])

    def test_units_systems(self):
        # Strict unit and build filters block a pair allowed in fastest.
        data = run("a"), run("b", "ash", 20, hour=3, unit="red", system="fall")
        self.lists["views"]["newest"]["apart"] = ["unit", "system"]
        self.table(*data)
        self.assertEqual(self.words(), ["another unit", "another system build"])
        self.assertEqual(self.pair()["why"], "another unit; another system")
        self.assertEqual(self.winners("fastest"), ["ash"])
        self.assertFalse(self.winners())
        self.assertIsNone(self.rows[0]["day"])

    def test_apart_unknown(self):
        # Two missing fields agree. A stated condition breaks the tie.
        self.lists["views"]["newest"]["apart"] = ["breeze"]
        self.table(run("a"), run("b", "ash"))
        self.assertTrue(self.pair()["may"])
        self.table(run("a"), run("b", "ash", facts={"breeze": "off"}))
        self.assertEqual(self.pair()["why"], "another breeze")

    def test_no_common_day(self):
        # Even two sets of the same runtime do not give a shared day.
        self.table(run("a"), run("b", set="morn"), run("c", "ash", day=D2))
        self.assertIsNone(self.rows[0]["day"])
        self.assertEqual(self.rows[0]["coverage"]["day"], [0, 2])
        self.assertEqual(self.cell()["why"]["day"], "No day on which two runtimes were measured together")

    def test_day_two_units(self):
        # Blue has two runtimes, red only one. Only the two on blue are shown.
        self.table(run("a"), run("b", "ash"),
                   run("d", "birch", unit="red", hour=5), run("e", "ash", day=D2, unit="green"),
                   run("f", day=D2, unit="red"))
        self.assertEqual(self.rows[0]["day"], D1)
        self.assertEqual(self.shown("day")["unit"], "blue")
        self.assertFalse(self.cell("birch")["show"].get("day"))
        self.assertEqual(self.rows[0]["coverage"]["day"], [2, 3])
        self.assertEqual(self.winners("day"), ["reed", "ash"])

    def test_day_group_tie(self):
        # Equal runtime counts favor the later group. Coverage excludes empty cells.
        self.table(run("a"), run("b", "ash"), run("c", unit="red", hour=3),
                   run("d", "ash", unit="red"), run("e", "birch", day=D2))
        self.assertEqual(self.shown("day", runtime="ash")["unit"], "red")
        self.assertEqual(self.rows[0]["coverage"]["day"], [2, 3])
        self.assertEqual(self.cell("birch")["why"]["day"], "Not measured that day")

    def test_day_across_columns(self):
        # The two rows have different dates. One-day comparisons stay on a single date.
        self.table(run("a"), run("b", "ash"), run("c", bits="8", day=D2),
                   run("d", "ash", bits="8", day=D2), across=["bits"])
        pairs = [p for p in self.pairs if p["measure"] == REPLY and p["view"] == "day"]
        self.assertEqual(len(pairs), 4)
        self.assertEqual(sum(p["may"] for p in pairs), 2)

    def test_a_comparison_of_releases_makes_no_day(self):
        """Two runtimes met on one day, and later each had its own releases compared, all on one day."""
        def day(*launches):
            self.table(*launches)
            return self.rows[0]["day"], self.rows[0]["coverage"]["day"]
        on = lambda n: (date(2026, 2, 1) + timedelta(days=n)).isoformat()
        met = [run("a"), run("b", "ash")]
        own = lambda n, *names: [run(f"{r}{n}{k}", r, day=on(n), release=k, hour=k, alone=True) for r in names for k in (2, 3)]
        self.assertEqual(day(*met, *own(1, "reed", "ash")), (D1, [2, 2]))
        self.assertEqual(day(*met, *own(35, "reed", "ash")), (D1, [2, 2]))
        self.assertEqual(day(*met, *own(36, "reed", "ash")), (on(36), [2, 2]))
        self.assertEqual(day(*own(1, "reed", "ash")), (D2, [2, 2]))          # no other day
        self.assertEqual(day(*met, *own(1, "reed"), run("c", "ash", day=D2)), (D1, [2, 2]))
        # It takes part in a day that others made, with its newer release.
        self.assertEqual(day(*met, run("c", day=D2), run("d", "ash", day=D2), *own(1, "reed")), (D2, [2, 2]))
        self.assertEqual(self.shown("day")["release"], "r3")
        # A number is such a one only if all its launches are.
        self.assertEqual(day(*met, run("c", "ash", day=D2), run("d", day=D2, alone=True), run("e", day=D2, hour=2)), (D2, [2, 2]))
        # A word that counts on this machine puts the numbers of the day that several made behind others. The day still goes before one of runs alone.
        self.lists.setdefault("asides", {})["paused"] = dict(id="paused", label="paused", views=["*"], machine=[met[0]["machine"]])
        paused = lambda n: [run(f"p{r}", r, day=on(n), asides=["paused"]) for r in ("reed", "ash", "birch")]
        for last, shown, runtimes in ((1, D1, 3), (35, D1, 3), (36, on(36), 2)):
            self.assertEqual(day(*paused(0), *own(last, "reed", "ash")), (shown, [runtimes, 3]), last)
        # An older day without the word is too old. Within the days it comes first.
        self.assertEqual(day(*met, *paused(40), *own(50, "reed", "ash"))[0], on(40))
        self.assertEqual(day(*met, *paused(5), *own(10, "reed", "ash"))[0], D1)

    def test_a_day_leaves_out_what_was_timed_again(self):
        # Reed ran in the older way with two others, and later alone in the way of today.
        old = dict(asides=["older way of measuring"])
        late, none = "Timed in an older way that day", "No day on which two runtimes were measured together"
        met = [run("b", "ash"), run("c", "birch", hour=2)]
        def reed(*launches, others=met):
            self.table(*launches, *others)
            shown = {r: self.cell(r)["show"].get("day") for r in ("reed", "ash") if r in self.rows[0]["cells"]}
            return [r for r, pick in shown.items() if pick], self.cell()["why"].get("day"), self.rows[0]["day"], self.rows[0]["coverage"]["day"]
        self.assertEqual(reed(run("a", **old), run("d", day=D2)), (["ash"], late, D1, [2, 3]))
        self.assertEqual(reed(run("a", **old), run("d", day=D2, program="write")), (["ash"], late, D1, [2, 3]))
        # Nothing of today for this file, for this program where programs are counted apart, or Newest has the older way too.
        self.assertEqual(reed(run("a", **old))[0], ["reed", "ash"])
        self.assertEqual(reed(run("a", **old), run("d", day=D2, mark="stem"))[0], ["reed", "ash"])
        self.assertEqual(reed(run("a", day=D2, release=2, **old), run("d"), others=[run("b", "ash", day=D2)])[:3], (["reed", "ash"], None, D2))
        # Another number of that day stands in, but not one that failed its check.
        self.assertEqual(reed(run("a", **old), run("e", mark="stem", hour=3), run("d", day=D2))[0], ["reed", "ash"])
        self.lists["answers"]["stem"] = dict(ok=False)
        self.assertEqual(reed(run("a", **old), run("e", mark="stem", hour=3), run("d", day=D2))[:2], (["ash"], late))
        # With fewer than two left the day before is taken, or none.
        two = [run("b", "ash", day=D2), run("f", "ash")]
        self.assertEqual(reed(run("a", day=D2, **old), run("d", day=D3), run("g", mark="twig"), others=two)[:3], (["reed", "ash"], None, D1))
        self.assertEqual(reed(run("a", **old), run("d", day=D2), others=met[:1])[:3], ([], none, None))
        self.lists["runtimes"]["reed"]["counted_apart"] = ["write"]
        self.assertEqual(reed(run("a", **old), run("d", day=D2, program="write"))[0], ["reed", "ash"])
        # Newest is the view as it stands. Here it keeps devices apart, and d has none.
        self.lists["runtimes"]["reed"].pop("counted_apart")
        newer = [run("a", **old), run("d", day=D2, unit=None, release=2)]
        self.lists["machines"]["tulip"]["several"] = True
        self.assertEqual(reed(*newer)[0], ["ash"])
        self.lists["views"]["newest"]["apart"] = ["unit"]
        self.assertEqual(reed(*newer)[0], ["reed", "ash"])
        # It is known by what it picks. Only there does a word of this line put the older way behind, whatever its id.
        kept = self.lists["views"].pop("newest")
        self.assertEqual(reed(*newer)[0], ["ash"])
        self.lists["machines"]["tulip"].pop("several")
        self.lists["views"] = {"latest": dict(kept, id="latest", apart=[]), **self.lists["views"]}
        self.lists["asides"] = {"older way of measuring": dict(id="older way of measuring", label="older way of measuring", views=["latest"], order=[{}])}
        self.assertEqual(reed(run("a", day=D2, **old), run("d"), others=[run("b", "ash", day=D2)])[:3], ([], none, None))

    def test_a_day_keeps_the_measures_that_the_older_way_left_alone(self):
        word, met = "older way of measuring the reply", [run("b", "ash"), run("c", "birch", hour=2)]
        self.lists.setdefault("asides", {})[word] = dict(id=word, label="older way of measuring", views=["*"], compare=True, alters=[REPLY, TOTAL])
        late, mine = "Timed in an older way that day", lambda *a, **kw: run(*a, passes=[sample(10, 100, prefill_tps=40, ttft_ms=12)], **kw)
        def reed(*launches, others=met):
            self.table(*launches, *others)
            return self.cell()["show"].get("day", {}), self.cell()["why"].get("day"), self.rows[0]["day"], self.rows[0]["coverage"]["day"]
        whole = reed(mine("a"))[0].keys()
        self.assertLessEqual({REPLY, PROMPT, FIRST, TOTAL}, whole)
        shown, why, day, coverage = reed(mine("a", asides=[word]), mine("d", day=D2))
        self.assertEqual((whole - {REPLY, TOTAL}, D1, [3, 3]), (shown.keys(), day, coverage))
        self.assertEqual({late}, {why[m] for m in (REPLY, TOTAL)} if isinstance(why, dict) else {why})
        self.assertIn("older way of measuring", self.words("day"))
        # The number keeps its values for the other views and for Details.
        self.assertLessEqual({REPLY, TOTAL}, self.view["numbers"][str(shown[PROMPT])]["values"].keys())
        # Nothing of today for this file: all of it stands. A second way that changed everything: nothing does.
        self.assertEqual(whole, reed(mine("a", asides=[word]))[0].keys())
        self.assertEqual(({}, late, D1, [2, 3]), reed(mine("a", asides=[word, "older way of measuring"]), mine("d", day=D2)))
        # What is left makes no day, and another number of that day goes before it.
        self.assertEqual(({}, None), reed(mine("a", asides=[word]), mine("d", day=D2), others=met[:1])[::2])
        shown = reed(mine("a", asides=[word]), mine("e", mark="stem", hour=3), mine("d", day=D2))[0]
        self.assertEqual((whole, {"stem"}), (shown.keys(), {self.view["numbers"][str(i)]["file"]["mark"] for i in shown.values()}))

    def test_badge_order(self):
        # Classification, check, estimate, differences, length, width, notes in that order.
        self.lists["machines"]["daisy"]["complete"] = {"*": {"launches": 2}}
        a = run("a", machine="daisy", order=None, mark="bark", context=1280,
                passes=[sample(estimate(10, 8, 12))], notes=["warm", "warm"])
        a["file"]["public"] = False
        self.table(a, run("b", "ash", machine="daisy", day=D2, unit="red", system="fall"))
        self.assertEqual(self.words(), ["not a release", "1 of 2 runs", "file not public",
            "answers failed the check", dict(text="estimate", measure=REPLY), "another day", "another unit", "another system build",
            "context 1,280", "width of this machine not measured"])
        self.assertEqual(self.shown()["notes"], ["warm"])


class Comparison(Table):
    def test_only_one_program_started_warmer(self):
        from next.check import stand_in
        from next.read.new import listed_asides
        self.lists["asides"] = read_lists.read(NEXT / "lists")["asides"]
        def launch(i, runtime, warm):
            x = run(i, runtime, asides=[], known={})
            state = dict(before=dict(battery_warmer=warm))
            listed_asides(x, dict(kind="Android",state=state), self.lists, by_measure=False)
            return x
        for left, right in ((True,False), (False,True), (True,True), (False,False)):
            xs = [run("first"), launch("a","reed",left), launch("b","ash",right)]
            self.table(*xs)
            for pairs in (self.pairs, stand_in.produce(xs, self.lists)[1]):
                self.assertTrue(pairs)
                for pair in pairs:
                    self.assertEqual(left == right, pair["may"])
                    if left != right: self.assertIn("battery", pair["why"])

    def test_strict_boundary(self):
        # 105 equals the limit, 106 exceeds it. Smaller times win.
        self.table(run("a", speed=105, total=106), run("b", "ash", 100, 100))
        self.assertEqual(self.pair()["order"], "same")
        self.assertEqual(self.winners(), ["reed", "ash"])
        self.assertEqual(self.pair(measure=TOTAL)["order"], "b")
        self.assertEqual(self.winners(measure=TOTAL), ["ash"])

    def test_specific_width(self):
        # The machine wildcard for measure beats a narrower kind rule.
        for machine, proc, m, w in [("tulip", "*", "*", 10), ("kind:Bud", "iris", REPLY, 1), ("tulip", "iris", TOTAL, 3)]:
            self.lists["widths"][machine, proc, m, "*"] = dict(machine=machine, processor=proc, measure=m, task="*", percent=w)
        self.table(run("a", speed=107, total=107), run("b", "ash", 100, 100))
        self.assertEqual(self.pair()["order"], "same")
        self.assertEqual(self.pair(measure=TOTAL)["order"], "b")

    def test_generic_width(self):
        # A kind without its own limit gets the general width and its warning.
        self.table(run("a", machine="daisy"), run("b", "ash", 11, machine="daisy"))
        self.assertEqual(self.pair()["order"], "b")
        self.assertEqual(self.words(), ["width of this machine not measured"])

    def test_no_width(self):
        # A present but empty list gives no width.
        self.lists["widths"].clear()
        self.table(run("a"), run("b", "ash"))
        self.assertEqual(self.pair()["why"], "no width is known")
        self.assertFalse(self.winners())

    def test_longer_ahead(self):
        # 1.05 times 1.05 gives a threshold of 110.25, so 111 wins.
        self.table(run("a", speed=111, context=2048), run("b", "ash", 100))
        self.assertEqual(self.pair()["order"], "a")
        self.assertEqual(self.words(), ["context 2,048"])

    def test_shorter_below(self):
        # 115 is below 115.5 after the 10 percent allowance.
        self.table(run("a", speed=115), run("b", "ash", 100, context=2048))
        self.assertEqual(self.pair()["order"], "same")

    def test_shorter_above(self):
        # 116 clears 115.5.
        self.table(run("a", speed=116), run("b", "ash", 100, context=2048))
        self.assertEqual(self.pair()["order"], "a")

    def test_ratio_cap(self):
        # Ratio 1.04 beats the slower factor 1.10. Limit 109.2.
        self.lists["allowances"]["context", "*", "*", "*", "*"] = dict(fact="context", runtime="*",
            machine="*", processor="*", measure="*", slower="ratio", faster=1)
        self.table(run("a", speed=110, context=100), run("b", "ash", 100, context=104))
        self.assertEqual(self.pair()["order"], "a")

    def test_independent_length(self):
        # One zero-zero runtime makes the base width enough.
        self.lists["allowances"]["1"].update(slower=0, faster=0)
        self.table(run("a", speed=106), run("b", "ash", 100, context=2048))
        self.assertEqual(self.pair()["order"], "a")

    def test_no_allowance(self):
        # Ratio four is out of range. No matching line prevents comparison.
        self.table(run("a", speed=200, context=4096), run("b", "ash", 100))
        self.assertEqual(self.pair()["why"], "whether a longer context helps has not been measured")
        self.lists["allowances"].clear()
        self.table(run("a", speed=200), run("b", "ash", 100, context=2048))
        self.assertFalse(self.pair()["may"])

    def test_missing_length(self):
        # An untold length cannot win without a measured allowance.
        del self.lists["allowances"]
        self.table(run("a", speed=106, context=None), run("b", "ash", 100))
        self.assertEqual(self.pair()["why"], "The list allowances is missing")
        self.assertEqual(self.words(), ["context not recorded"])

    def test_straddling_estimate(self):
        # An 8..14 estimate can beat or lose to 10, so no order is stated. The mark goes by the numbers shown, 11 and 10. Total is still timed.
        self.table(run("a", speed=estimate(11, 8, 14), total=90), run("b", "ash"))
        self.assertEqual([self.pair()[k] for k in ("order", "for_best", "why")], ["open", "a", "an estimate that does not decide it"])
        self.assertEqual(self.winners(), ["reed"])
        self.assertEqual(self.winners(measure=TOTAL), ["reed"])

    def test_the_clock_of_the_order_settles_an_estimate(self):
        # The ends of the estimate reach over the printed number of the other one, but orders are read from that one's second clock, and there they decide.
        for given, clock, order in ((estimate(110, 80, 140), 60, "a"), (estimate(110, 80, 140), 200, "b"), (estimate(102, 100, 106), 102, "same")):
            with self.subTest(order):
                self.table(run("a", speed=given), run("b", "ash", speed=dict(v=100, how="timed", order=clock)))
                self.assertEqual([self.pair()[k] for k in ("may", "order", "why")], [True, order, ""])

    def test_deciding_estimate(self):
        # Both endpoints clear the width. A narrow interval can also decide same.
        self.table(run("a", speed=estimate(13, 12, 14)), run("b", "ash"))
        self.assertEqual(self.pair()["order"], "a")
        self.assertEqual(self.winners(), ["reed"])
        self.table(run("a", speed=estimate(10, 9.9, 10.1)), run("b", "ash"))
        self.assertEqual(self.pair()["order"], "same")

    def test_an_estimate_takes_no_mark_with_its_end(self):
        # 100, 99 and 100 tie. That the last one could be 110 is a word beside the others, and that it could be nothing takes its own mark.
        self.table(run("a", speed=100), run("b", "ash", 99), run("c", "birch", estimate(100, 90, 110)))
        self.assertEqual(self.winners(), ["reed", "ash", "birch"])
        self.table(run("a", speed=100), run("b", "ash", 99), run("c", "birch", estimate(100, None, 110)))
        self.assertEqual(self.winners(), ["reed", "ash"])

    def test_best_scope(self):
        # Both 100 and 96 survive. 92 is behind 100 despite tying 96.
        self.table(run("a", speed=100), run("b", "ash", 96), run("c", "birch", 92))
        self.assertEqual(self.winners(), ["reed", "ash"])
        # No result earns a mark because the highest speed (100) cannot be compared with the others.
        self.table(run("a", speed=100, context=4096), run("b", "ash", 80), run("c", "birch", 60))
        self.assertFalse(self.winners())

    def test_partial_measure_order(self):
        # Two prompt values still produce a pair in every view before reply.
        self.table(run("a", passes=[sample(3)]), run("b", "ash", passes=[sample(3, prefill_tps=1)]),
                   run("c", "birch", passes=[sample(3, prefill_tps=1)]))
        self.assertEqual(self.cell("ash")["best"]["newest"], [PROMPT, REPLY])
        self.assertEqual(len(self.pairs), 12)

    def test_all_reasons(self):
        # Check that multiple reasons for blocking a comparison appear in the expected sequence below.
        self.lists["machines"]["tulip"]["complete"]["*"]["passes"] = 2
        self.lists["views"]["newest"]["apart"] = ["unit"]
        self.lists["widths"].clear()
        self.table(run("a", mark="bark"), run("b", "twiglet", bits="7", unit="red", passes=[sample(3, 40, 5)]))
        self.assertEqual(self.pair(measure=TOTAL)["why"],
            "Bits: 4 beside 7; this column is not in the list; twiglet is not in the list; "
            "too few runs; answers failed the check; another unit; replies of different length; no width is known")


class Missing(Table):
    def test_missing_lists(self):
        # Only the six comparison dependencies always block. Allowances matter on unequal lengths.
        required = {"machines", "runtimes", "facts", "columns", "measures", "widths"}
        for name in list(self.lists):
            with self.subTest(name=name):
                self.lists = read_lists.read(LISTS)
                del self.lists[name]
                self.table(run("a"), run("b", "ash"))
                self.assertEqual(self.pair()["may"], name not in required)
                if name in required:
                    self.assertIn(f"The list {name} is missing", self.pair()["why"])
                if name == "answers":
                    self.assertIn("answers not checked", self.words())
                if name == "allowances":
                    self.table(run("a"), run("b", "ash", context=2048))
                    self.assertIn("The list allowances is missing", self.pair()["why"])
                self.assertEqual([v["id"] for v in self.view["views"]], ["newest", "fastest", "day"])

    def test_missing_file(self):
        # A missing file leaves no row and has exactly its specified sentence.
        x = run("a")
        del x["file"]
        self.table(x)
        self.assertFalse(self.rows)
        self.assertEqual(self.where["a"], "The record does not say its file")

    def test_missing_fields(self):
        # Each absent field is named, even when explicitly null.
        for field in ("machine", "processor", "runtime", "file", "day", "model", "task", "passes"):
            self.table(run("x", **{field: None}))
            self.assertEqual(self.where["x"], "The record does not say its " + field)

    def test_bad_values(self):
        # No zero, negative, boolean or nonfinite value counts.
        self.table(*(run(str(i), passes=[sample(x)]) for i, x in enumerate(
            [0, -5, True, float("inf"), float("nan")])), run("x", passes=[dict(sample(1, counts=False), why="too hot")]))
        self.assertFalse(self.nums)
        self.assertEqual(self.where["x"], "No pass of it counts: too hot")

    def test_private_machine(self):
        # Private measurements leave only input destinations unless inside is true.
        x = run("a", machine="lilac")
        self.table(x)
        self.assertFalse(self.rows or self.view["left_out"])
        self.assertNotIn("lilac", serialized(self.view).decode())
        self.assertEqual(self.where["a"], "Not part of this table")
        self.table(x, inside=True)
        self.assertEqual(self.rows[0]["machine"], "lilac")

    def test_grouped_failures(self):
        # Same set and sentence form one entry. Different releases stay separate.
        self.table(run("a", broken="Stopped"), run("b", broken="Stopped"), run("c", release=2, broken="Stopped"))
        self.assertEqual([e["launches"] for e in self.view["left_out"]], [2, 1])
        self.assertFalse(self.rows)

    def test_reason_list(self):
        # The exact line overrides a general reason and a failed launch.
        self.lists["reasons"]["daisy", "iris", "ash", "*"] = dict(machine="daisy", processor="iris",
            runtime="ash", model="*", text="No luck")
        self.table(run("a", machine="daisy", model="hawk"), run("b", "ash", machine="daisy"),
                   run("c", "ash", machine="daisy", model="hawk", broken="Stopped"))
        self.assertEqual(set(self.cell("ash", 1)["why"].values()), {"Needs more room"})

    def test_reason_broken(self):
        # Newest failure precedes other-column explanation.
        self.table(run("a"), run("b", "ash", bits="8"), run("c", "ash", broken="Hot"),
                   run("d", "ash", broken="Stopped", hour=2))
        self.assertEqual(set(self.cell("ash")["why"].values()), {"Stopped"})

    def test_reason_other_column(self):
        # The other measured columns appear in list order.
        self.table(run("a"), run("b", "ash", bits="8"), run("c", "ash", facts={"reply": "first"}))
        self.assertEqual(set(self.cell("ash")["why"].values()), {"Measured only with: Eight bit, Opening turn"})

    def test_reason_never(self):
        # A different model on the same processor supplies an empty cell.
        self.table(run("a"), run("b", "ash", model="hawk"))
        self.assertEqual(set(self.cell("ash")["why"].values()), {"Not measured yet"})

    def test_input_paths(self):
        # Every file, including both sources of a single launch, gets one destination.
        a = run("a", source=["one", "two"])
        b = run("b", broken="Hot")
        self.table(a, b)
        self.assertEqual(self.where, {"a": [1], "b": "Hot"})
        self.assertEqual(self.nums[1]["records"], 2)

    def test_random_orders(self):
        # Ten permutations yield identical serialized outputs, input launches remain untouched.
        data = [run(str(i), r, 10 + i, day=d, bits=b, settings={"b": 1, "a": 2})
                for i, (r, d, b) in enumerate((r, d, b) for r in ("ash", "reed", "tree")
                                           for d in (D1, D2) for b in ("4", "8", "7"))]
        data.extend([run("bad", broken="Too hot"), run("fail", broken="No space")])
        original = deepcopy(data)
        expected = self.table(*data)
        self.assertEqual(data, original)
        for seed in range(10):
            random.Random(seed).shuffle(data)
            self.assertEqual(self.table(*data), expected)



class Boundaries(Table):
    def test_same_wildcard_value(self):
        # Both drafts are true. Only the width differs, despite one wildcard in the lists.
        self.lists["columns"]["larger"] = dict(id="larger", label="Larger", when={"bits": "8", "draft": True})
        common = dict(draft={"name": "Pip", "mark": "pip", "most": 2}, facts={"draft": True})
        self.table(run("a", **common), run("b", "ash", bits="8", **common), across=["bits"])
        self.assertEqual(self.pair()["order"], "same")

    def test_incomplete_highest(self):
        # Fastest uses r1. Complete r2 does not hide the warning about incomplete r3.
        self.lists["machines"]["tulip"]["complete"]["*"]["launches"] = 2
        self.table(run("a", total=10), run("b", total=10), run("c", release=2),
                   run("d", release=2), run("e", release=3))
        self.assertEqual(self.words("fastest"), ["older release", "a newer release has no complete set yet"])

    def test_common_length_components(self):
        # At the common length of three, 420 without two of its five tokens (220) beats 230.
        self.table(run("a", passes=[sample(10, 230, tokens=3, ttft_ms=10)]),
                   run("b", mark="stem", passes=[sample(10, 420, tokens=5, ttft_ms=20)]))
        self.assertEqual(self.shown()["source"], "b.json")

    def test_exact_ratio_endpoint(self):
        # The inclusive 1.2 ratio still has a measured allowance.
        for rule in self.lists["allowances"].values():
            rule["up_to"] = 1.2
        self.table(run("a", speed=100, context=1000), run("b", "ash", 101, context=1200))
        self.assertEqual(self.pair()["order"], "same")

    def test_low_measure_allowance(self):
        # The longer length has lower time. 110 is a tie, 111 is a win.
        self.table(run("a", total=110), run("b", "ash", total=100, context=2048))
        self.assertEqual(self.pair(measure=TOTAL)["order"], "same")
        self.table(run("a", total=111), run("b", "ash", total=100, context=2048))
        self.assertEqual(self.pair(measure=TOTAL)["order"], "b")

    def test_estimate_two_sides(self):
        # Neither interval lies safely above the other. 13 is shown against 11.
        self.table(run("a", speed=estimate(13, 12, 14)), run("b", "ash", estimate(11, 9, 13)))
        self.assertEqual(self.pair()["order"], "open")
        self.assertEqual(self.winners(), ["reed"])

    def test_estimate_word_direction(self):
        # The estimate can beat 99 by the width. At its better end it is not that far ahead of 100, which has no word about it.
        self.table(run("a", speed=100), run("b", "ash", 99), run("c", "birch", estimate(100, 89, 105)))
        self.assertEqual(self.winners(), ["reed", "ash", "birch"])
        self.assertFalse(any(p.get("veto") for p in self.pairs))
        said = {r: [w["text"] for w in c.get("beside", {}).get("newest", []) if isinstance(w, dict) and "could be" in w["text"]] for r, c in self.view["rows"][0]["cells"].items()}
        self.assertEqual([len(said[r]) for r in ("reed", "ash", "birch")], [0, 1, 1])

    def test_estimate_outside_scope(self):
        # A possible win in another column cannot veto either best in this column.
        self.table(run("a", speed=100), run("b", "ash", 99), run("c", "birch", estimate(100, 80, 120), bits="8"))
        self.assertEqual(self.winners(), ["reed", "ash"])

    def test_untold_field(self):
        # Missing agrees with null, never with a value.
        a = run("a")
        del a["system"]
        self.lists["views"]["newest"]["apart"] = ["system"]
        self.table(a, run("b", "ash", system=None))
        self.assertTrue(self.pair()["may"])
        self.table(a, run("b", "ash"))
        self.assertEqual(self.pair()["why"], "another system")

    def test_build_date_list(self):
        # A stated build day takes precedence over the date of the later set.
        self.table(run("a", "ash", order=None, day=D1, release="sprout", release_day=D2),
                   run("b", "ash", order=None, day=D3, release="bud", release_day=D1))
        self.assertEqual(self.shown(runtime="ash")["source"], "a.json")

    def test_failed_runtime_only(self):
        # A failure in a populated row has its own sentence even without other successes.
        self.table(run("a"), run("b", "ash", broken="Stopped"))
        self.assertEqual(set(self.cell("ash")["why"].values()), {"Stopped"})

    def test_more_specific_reason(self):
        # A matching machine outranks three less important selectors.
        for keys, text in [(("tulip", "*", "*", "*"), "General"), (("*", "iris", "ash", "finch"), "Exact")]:
            self.lists["reasons"][keys] = dict(zip(("machine", "processor", "runtime", "model"), keys), text=text)
        self.table(run("a"), run("b", "ash", model="hawk"))
        self.assertEqual(self.cell("ash")["why"]["*"], "General")

    def test_production_widths(self):
        # The three processor-specific margins differ from the default five.
        actual = read_lists.read(Path(read_lists.__file__).parent / "lists")
        self.assertEqual([x["apart"] for x in actual["views"].values()], [[], [], ["unit", "system"]])
        self.assertEqual({k: v["value"] for k, v in actual["options"].items() if k not in ("title", "legend", "source_base", "links")},
                         dict(across=[], fastest_by="reply", orders=False, inside=False))
        self.assertEqual(actual["widths"]["*", "*", REPLY, "*"]["percent"], 5)
        # Two runtimes have no order by memory, so no line may fit it.
        self.assertFalse([k for k in actual["widths"] if k[2] not in (REPLY, PROMPT, FIRST, TOTAL)])
        for processor, expected in [("gpu", [20, 30, 30]), ("cpu", [10, 10, 10])]:
            self.assertEqual([actual["widths"]["kind:Android", processor, m, "*"]["percent"]
                              for m in (REPLY, PROMPT, FIRST)], expected)

    def test_unknown_all_fields(self):
        # Unknown ids and absent conditions still get a number and a printable comparison.
        x = run("a", "cedar", model="dove", machine="peony", task="ode", processor="ivy")
        del x["conditions"]
        self.table(x, run("b", "ash", model="dove", machine="peony", task="ode", processor="ivy"))
        self.assertEqual(self.shown(runtime="cedar", row=1)["source"], "a.json")
        self.assertFalse(self.pair()["may"])

    def test_made_metadata(self):
        # A caller controls the whole made object. No current time is injected.
        made = dict(at="2026-03-01T00:00:00Z", source="bench", link="link")
        self.table(run("a"), made=made)
        self.assertEqual(self.view["made"], made)

    def test_derived_timed_bounds(self):
        # Timed values use their central value even when optional bounds are null.
        first = dict(v=10, how="timed", low=None, high=None)
        self.table(run("a", passes=[sample(estimate(10, 5, 20), ttft_ms=first)]))
        v = self.shown()["values"][TOTAL]
        self.assertEqual([v[k] for k in ("v", "low", "high")], [210, 110, 410])


class Integration(Table):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(dir=NEXT.parents[1])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "built"

    def lines(self, name, *rows):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"".join(serialized(row) + b"\n" for row in rows))
        return path

    def cli(self, *folders, script=NEXT / "tests/run_choose.py", status=0):
        result = subprocess.run([sys.executable, "-B", script, "--launches", self.root / "launches.jsonl",
            "--lists", *folders, "--out", self.out], cwd=self.root, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertEqual(len(result.stderr.splitlines()), 1)
            return result.stderr
        self.assertFalse(result.stderr)
        return {p.name: p.read_bytes() for p in self.out.iterdir()}

    def test_cli_sorted_bytes(self):
        # The CLI writes precisely the API result and sorted keys even with reversed input.
        data = [run("a", source=["one", "two"]), run("b", "ash"), run("c", broken="Hot")]
        path = self.lines("launches.jsonl", *data)
        self.table(*data)
        output = self.cli(LISTS)
        self.assertEqual(set(output), {"view.json", "pairs.json", "where.json", "watch-data.json"})
        watch = {i: n.pop("watch") for i, n in self.view["numbers"].items()}
        for name, value in [("view", self.view), ("pairs", self.pairs), ("where", self.where), ("watch-data", watch)]:
            raw = output[name + ".json"]
            self.assertEqual(json.loads(raw), value)
            def ordered(items):
                self.assertEqual(items, sorted(items))
                return dict(items)
            json.loads(raw, object_pairs_hook=ordered)
        path.write_bytes(b"\n".join(reversed(path.read_bytes().splitlines())))
        self.assertEqual(self.cli(LISTS), output)

    def test_overlay(self):
        # Overlay replaces in place, removes a line, adds a standalone runtime.
        self.lines("runtimes.jsonl", dict(id="reed", label="New", kinds=["twig"], runner="matrix"), dict(id="ash", out=True))
        self.lines("runtimes/pine.json", dict(id="pine", label="Pine", kinds=["twig"], runner="matrix"))
        self.lines("answers.jsonl", dict(mark="leaf", ok=False))
        self.lists = read_lists.read(LISTS, self.root)
        self.assertEqual(list(self.lists["runtimes"]), ["reed", "birch", "pine"])
        self.assertEqual(self.lists["runtimes"]["reed"]["label"], "New")
        data = [run("a"), run("b", "pine")]
        self.table(*data)
        self.assertEqual(self.pair()["why"], "answers failed the check")
        self.lines("launches.jsonl", *data)
        for n in self.nums.values():
            n.pop("watch")
        self.assertEqual(json.loads(self.cli(LISTS, self.root)["view.json"]), self.view)

    def test_duplicate(self):
        # A fatal diagnostic names the path and the line even if launches are empty.
        self.lines("launches.jsonl")
        self.lines("tasks.jsonl", dict(id="a"), dict(id="a"))
        msg = self.cli(self.root, status=1)
        self.assertIn("tasks.jsonl", msg)
        self.assertIn("2", msg)

    def test_invalid_json(self):
        # A non-JSON line stops at the actual line number.
        self.lines("launches.jsonl")
        (self.root / "widths.jsonl").write_text("\n\nbad json\n")
        msg = self.cli(self.root, status=1)
        self.assertIn("widths.jsonl", msg)
        self.assertIn("3", msg)

    def test_installed_reader(self):
        # Copy the active list reader into a temporary copy of next/.
        copy = shutil.copytree(NEXT, self.root / "next")
        shutil.copyfile(read_lists.__file__, copy / "read_lists.py")
        data = [run("a"), run("b", "ash")]
        self.lines("launches.jsonl", *data)
        self.table(*data)
        files = self.cli(LISTS, script=copy / "tests/run_choose.py")
        for n in self.nums.values():
            n.pop("watch")
        self.assertEqual(json.loads(files["view.json"]), self.view)

    def test_missing_files_cli(self):
        # An empty list directory still gives output and a zero exit.
        data = [run("a"), run("b", "ash")]
        self.lines("launches.jsonl", *data)
        (self.root / "empty").mkdir()
        self.lists = {}
        self.table(*data)
        files = self.cli(self.root / "empty")
        self.assertEqual(json.loads(files["pairs.json"]), self.pairs)

    def test_standalone_runtime_duplicate(self):
        # A standalone runtime cannot duplicate a line of the main file in its folder.
        self.lines("runtimes.jsonl", dict(id="reed", label="Reed", kinds=["twig"], runner="matrix"))
        self.lines("runtimes/reed.json", dict(id="reed", label="Other"))
        with self.assertRaisesRegex(ValueError, "reed.json.*1.*reed"):
            read_lists.read(self.root)

    def test_list_interface(self):
        # An alias resolves to its file and an exact column precedes a generated one.
        lists = self.lists
        if not hasattr(lists, "file_of"):
            self.skipTest("The installed reader exposes only the three required operations")
        file = lists.file_of("sha256:" + "2" * 64)
        self.assertEqual(file["mark"], "sha256:" + "1" * 64)
        self.assertIn(file, lists.files_for("reed", "finch"))
        self.assertIn(lists["runtimes"]["reed"], lists.runtimes_for(file))
        self.assertTrue(lists.where("machines", "tulip"))
        self.assertFalse(lists.faults)
        cols = [read_lists.column_of(lists, {"bits": x}) for x in ("6", "8", "4")]
        self.assertEqual(read_lists.columns_in_order(lists, cols), [cols[2], cols[1], cols[0]])

    def test_custom_view(self):
        # The id is just a name. The pick and apart fields define the view.
        self.lists["views"] = {"quick": dict(id="quick", label="Quick", one_day=False,
                                             pick="fastest", apart=["day"])}
        self.table(run("a", total=10), run("b", release=2), run("c", "ash", day=D2))
        self.assertEqual(self.shown("quick")["source"], "a.json")
        self.assertEqual(self.pair("quick")["why"], "another day")

    def test_left_out_list_order(self):
        # The two set names are tie breakers in alphabetical order.
        self.table(run("a", broken="Hot", set="afternoon"), run("b", broken="Hot", set="morning"))
        self.assertEqual([x["source"] for x in self.view["left_out"]], ["a.json", "b.json"])

    def test_measured_length_when_total_missing(self):
        # Short and long replies give a blocked total, but a comparable reply rate.
        self.table(run("a", passes=[sample(10, ttft_ms=10, tokens=4)]),
                   run("b", "ash", passes=[sample(20, ttft_ms=20, tokens=2)]))
        self.assertEqual(self.pair(measure=TOTAL)["why"], "replies of different length")
        self.assertEqual(self.pair()["order"], "b")

    def test_choice_has_no_catalog_names(self):
        # Scan the entire source, including comments and fallback paths.
        names = ["litert-lm", "llama.cpp", "mlx", "Qwen3.5-0.8B", "SM-S942U1", "text-1k", "gpu", "cpu",
                 "system", "unit", "blue", "spring", "wind", "threads", "kv_cache", "sha256:", "name:", "4bit", "8bit"]
        for table in ("machines", "models", "processors", "runtimes", "tasks", "facts", "columns", "files", "answers"):
            for line in self.lists[table].values():
                names.extend(line[k] for k in ("id", "label", "mark", "name") if k in line)
        source = (NEXT / "choose.py").read_text(encoding="utf-8").lower()
        for name in names:
            self.assertNotRegex(source, r"(?<!\w)" + re.escape(name.lower()) + r"(?!\w)")
        self.assertNotRegex(source, r"""['"](?:4|8|16|32)['"]""")

    def test_limits(self):
        # Source and all function bodies fit the requested limits.
        source = (NEXT / "choose.py").read_text(encoding="utf-8")
        self.assertLessEqual(len(source.splitlines()), 480)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.FunctionDef):
                self.assertLessEqual(node.end_lineno - node.lineno + 1, 40, node.name)


if __name__ == "__main__":
    unittest.main()
