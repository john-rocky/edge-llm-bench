"""Contract 1–3 black-box tests. Each mutation starts with the same good renderer.

Use --short for the correct page and one mistake from each of twelve families.
The full suite also checks the real page when the two sides are joined.
"""
import copy
import json
import os
import re
from pathlib import Path
import contextlib
import io
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

if __package__:
    from . import check_drawn as checker
else:
    import check_drawn as checker

CHECK = Path(__file__).with_name("check_drawn.py").resolve()


@contextlib.contextmanager
def installed_contract(words):
    """Adapt the integration checks to pages with the older star caption or without a green threshold label."""
    def groups(cat, state):
        return {i: c for i, c in enumerate(cat.changes)
                if checker.matches(cat.rows[c["row"]], state)}, {}

    def plain_bracket(grid, cell, runtime, link):
        grid.report.same("plain bracket", list(cell.inside("a")), [], None, runtime)

    with contextlib.ExitStack() as stack:
        if words.get("star") == "more in Details":
            stack.enter_context(patch.dict(checker.MEANING, star="more in Details"))
        if "greenWithin" not in words:
            stack.enter_context(patch.object(checker, "change_groups", groups))
            stack.enter_context(patch.object(checker, "elsewhere_target", lambda cat: None))
            stack.enter_context(patch.object(checker.Grid, "unsettled_link", plain_bracket))
        yield


def setUpModule():
    if not (os.environ.get("NODE") or shutil.which("node")):
        raise unittest.SkipTest("Node draws the page: put it on PATH or name it in NODE")


def ordered(view):
    """The original fixtures and sample files describe the page with orders."""
    return dict(view, orders=True)


def fixture(extended=False):
    def choices(*pairs):
        return [dict(id=k, label=v) for k, v in pairs]

    measures = choices(("rate", "Speed"), ("wait", "Delay"), ("size", "Size"))
    for m in measures:
        m.update(unit="items", better="high" if m["id"] == "rate" else "low",
                 digits=[[99.95, 0], [9.995, 1], [0, 2]])
    measures[1]["digits"] = 0
    views = choices(("latest", "Latest"), ("fast", "Quick"), ("same", "Same day"))
    views[2]["one_day"] = True
    numbers = {}

    def add(i, runtime, speed, delay, date="2026-12-27"):
        def value(n):
            return dict(v=n, low=n-0.8, high=n+1.3)

        numbers[str(i)] = dict(
            runtime=runtime, release=f"v1.{i}", day=date, session="run " + str(i), runs=7,
            file=dict(name=f"weights-{i}.bin", bits="4 (embedding 8)",
                      link=f"https://example.org/file/{i}", mark="sha256:abc"),
            draft=None, context=2048, settings=dict(threads=4), answers="48 right",
            values=dict(rate=value(speed), wait=dict(value(delay), how="estimate"), size=value(9.999)),
            command=f"run --id {i} && echo 'ok'", source=f"https://example.org/run/{i}",
            notes=[f"Warm on run {i}"], temperature=dict(max="quite hot", sensor=i))

    add(12, "b", 10.25, 2340)
    add(15, "b", 99.96, 2350, "2025-11-02")
    add(16, "b", 1.125, 3801, "2024-06-05")
    add(31, "a", 9.875, 411.5, "2026-12-20")
    add(41, "a", 82.24, 108.1, "2026-12-25")
    add(51, "b", 34.18, 123)
    add(61, "c", 9.995, 171)
    numbers["12"].update(draft=dict(name="Tiny", link="https://example.org/draft", bits=6),
                         settings=dict(threads=4, sampler="greedy"),
                         known=dict(bits="list", draft="name"),
                         sources=["https://example.org/a", "https://example.org/b"])
    numbers["15"].update(known=dict(bits="list"), draft="Small")
    del numbers["16"]["values"]["wait"]
    for v in views:
        v["about"] = "About " + v["label"]

    def cell(ref, best=()):
        return dict(all=[ref], show={v["id"]: {m["id"]: ref for m in measures[:3]} for v in views},
                    best={v["id"]: list(best) for v in views})

    first = cell(12, ("rate", "size"))
    first["all"] += [15, 16]
    first["history"] = [12, 15, 16]
    first["best_in"] = {"ab": {"latest": ["wait"]}}
    first["show"]["fast"]["rate"] = 15
    first["beside"] = {"fast": ["older release", "warm test"],
                       "latest": [{"text": "a cooler run is faster", "measure": "wait"}]}
    numbers["31"]["release"] = "build 0123456789abcdef0123456789abcdef01234567"
    numbers["41"]["release"] = "engine 1.0 + kernels 2.0 + shaders 3.0"
    numbers["16"]["release"] = "v1.16-release-candidate"
    first["best"]["same"].append("wait")
    second = cell(31, ("wait", "size"))
    del second["show"]["same"], second["best"]["same"]
    second["why"] = {"same": "No run <that day> & no retry"}
    all_best = ("rate", "wait", "size")

    def row(i, model, condition, cells, day="2026-12-27"):
        return dict(id=i, machine="desk", processor="cpu", task="text", model=model,
                    condition=condition, cells=cells, day=day)

    data = dict(contract=3, title="Device tests", legend="Green means fast",
                made=dict(at="2027-01-03T12:00:00Z", source="fixture", link="https://example.org/"),
                measures=measures, views=views,
                machines=choices(("desk", "Desk"), ("phone", "Phone"), ("empty", "Empty")),
                processors=choices(("cpu", "CPU"), ("gpu", "GPU")), tasks=choices(("text", "Text")),
                models=choices(("zed", "Zed & <pro>"), ("alpha", "Alpha")),
                conditions=choices(("q", "Quantized"), ("d", "Draft")),
                runtimes=choices(("b", "Bolt"), ("a", "Arc"), ("c", "Core"), ("unused", "Unused")),
                rows=[row("r3", "alpha", "d", {"b": cell(51, all_best),
                                              "a": dict(all=[], why={"*": "Never tried"})}),
                      row("r2", "zed", "d", {"a": cell(41, all_best)}, "2026-12-25"),
                      row("r1", "zed", "q", {"a": second, "b": first})],
                numbers=numbers,
                notes=[dict(title="Method", text="Use <b>literal</b> & </script> here")],
                left_out=[dict(what="Broken job", why="Too hot", source="https://example.org/one"),
                          dict(what="Earlier job", why="Too cold", source="https://example.org/two")])
    data = ordered(data)
    data["conditions"][1]["listed"] = False
    data["rows"][-1]["open"] = {"latest": ["Too few runs", "Different days"], "fast": ["Old result"]}
    data["rows"].extend([row("r4", "alpha", "q", {"c": cell(61)}),
                         dict(row("r5", "zed", "q", {"b": cell(51)}), machine="phone", processor="gpu")])
    data["compares"] = [dict(id="all", label="Everything"),
                        dict(id="ab", label="Bolt v Arc", runtimes=["b", "a"]),
                        dict(id="bc", label="Bolt v Core", runtimes=["b", "c"]),
                        dict(id="cx", label="Unavailable", runtimes=["c", "unused"])]
    data["changes"] = [
        {"row": "r1", "runtime": "b", "measure": "rate", "from": 15, "to": 12,
         "way": "slower", "percent": 89.7},
        {"row": "r1", "runtime": "b", "measure": "wait", "from": 15, "to": 12,
         "way": "faster", "percent": 9.96}]
    data["left_out"][1].update(machine="desk", model="alpha")
    data["left_out"].append(dict(what="Lost run", why="No battery", machine="phone", processor="gpu",
                                 task="text", model="zed"))
    data["together"] = [dict(id="both", label="Speed and delay", measures=["rate", "wait"])]
    data["measures"].append(dict(id="absent", label="Never measured", unit="s", better="low", digits=0))
    data["conditions"][1]["label"] = "Draft with special kernels and an unusual extra setting"
    data["models"].extend(choices(("beta", "Beta"), ("hidden", "Another")))
    add(71, "b", 34.18, 3012)
    data["rows"].insert(0, row("r6", "beta", "q", {"b": cell(71)}))
    quiet = dict(all=[61], why={"*": {"rate": "No speed", "wait": "No delay", "size": "No size"}})
    data["rows"].append(row("r7", "hidden", "q", {"c": quiet}))
    data["rows"][-2]["cells"] = {"a": cell(41), "unused": dict(all=[], why={"*": "The weights need more memory than this phone leaves to one program"})}
    data["rows"][-2]["day"] = "2026-12-25"
    data["rows"].append(dict(row("r8", "alpha", "q", {"a": cell(31)}, "2026-12-20"),
                             machine="phone", processor="gpu"))
    numbers["41"]["values"] = {"rate": numbers["41"]["values"]["rate"]}
    numbers["31"]["values"] = {"rate": numbers["31"]["values"]["rate"]}
    for r in data["rows"]:
        for t, c in r["cells"].items():
            c.setdefault("why", {}).setdefault("*", {})
            if isinstance(c["why"]["*"], dict):
                c["why"]["*"]["absent"] = "Not in the file"
            if t == "a" and c["all"]:
                for mode in c["show"]:
                    c["show"][mode] = {"rate": c["all"][0]}
                    c["best"][mode] = []
                c["why"]["*"].update(wait="Delay not recorded", size="Size unknown")
        if r["id"] == "r1":
            r.update(day={"same": "2026-12-27"}, coverage={"same": [1, 2]})
    second["why"]["latest"] = {"size": "Not weighed"}
    first["beside"]["latest"].insert(0, "experimental")
    first["beside"]["fast"].append(dict(text="Limited run", holds=["rate"]))
    numbers["12"]["values"]["rate"]["low"] = None
    numbers["12"]["values"]["wait"]["high"] = None
    numbers["12"].update(words=["Unverified"], settings=dict(threads=4, sampler=dict(mode="greedy", seed=None)),
                         observer="A long, precise account of the test. " * 7 + "Final detail.")
    numbers["15"].update(source="records/run-15.txt", command=None)
    data["left_out"][0]["launches"] = 4
    for r in data["rows"]:
        if r["id"] in ("r3", "r4"):
            r["cells"]["unused"] = dict(all=[], why={"*": {"r3": "Never tried", "r4": "It stopped"}[r["id"]]})
    numbers["51"]["file"]["mark"] = "sha256:" + "0123456789abcdef" * 4
    numbers["61"]["values"]["size"] = dict(v=9.999, low=9.999, high=9.999)
    data["models"][2]["label"] = "Beta in a file that has no short name of its own"
    data["differs"] = [dict(text="The counts differed", row="r1", runtime="a", measure="rate", view="fast"),
                       dict(text="Check the last decimal", runtime="c")]
    if not extended:
        return data

    data["machines"][0]["kind"] = "Desktop"
    data["links"] = [dict(label="Older", link="https://example.org/older"),
                     dict(label="New & old", link="https://example.org/new")]
    data["notes"][0]["link"] = "https://example.org/how"
    data["notes"] += [dict(title="Unsafe", text="Plain text", link="http://example.org"),
                      dict(title="Cool desk", text="Fan cooled", table=dict(kind=["Desktop"], one_day=False))]
    data["differs"].append(dict(text="Another count", row="r1", runtime="a"))
    data["left_out"].append(dict(what="Idle machine", why="Another kind", machine="empty", task="text", launches=0))
    data["runtimes"].append(dict(id="z", label="Zinc", listed=False))
    numbers["12"].update(label="Bolt stable release long uncut", records=9)
    numbers["15"].update(label="Preview 15")
    numbers["16"].update(draft=dict(layers=6))
    numbers["51"].update(draft=dict(name="", count=3))
    numbers["51"]["values"]["rate"].update(low=None, high=None)
    numbers["51"]["values"]["wait"].update(low=161, high=189)
    data["left_out"][0]["runtime"] = "c"
    data["changes"][0].update(word="more memory", variant="build: metal", shown=False)
    data["changes"].append(dict(data["changes"][1], way="slower", **{"from": 12, "to": 15}))
    data["unordered"] = [dict(runtime="b", numbers=2, of=8), dict(runtime="c", numbers=1, of=1324)]
    data["conditions"] += [dict(id="reply", label="First reply", under="q"),
                           dict(id="other", label="Other reply", under="ordinary"),
                           dict(id="ordinary", label="Usual")]
    data["models"].insert(0, dict(id="solo", label="Solo"))
    data["models"].append(dict(id="pair", label="Twin"))
    data["tasks"].append(dict(id="photo", label="Photo"))
    add(81, "z", 8, 201)
    add(82, "a", 39, 193)
    add(83, "a", 25, 167, "2026-12-19")
    numbers["83"]["release"] = numbers["82"]["release"]
    add(84, "a", 46, 111, "2026-12-18")
    numbers["84"]["release"] = numbers["82"]["release"]
    numbers["84"]["file"] = numbers["82"]["file"]
    add(85, "a", 12, 405)
    numbers["85"]["label"] = "Test build"
    second["all"].append(85)
    twin = row("r9", "pair", "q", {"b": cell(71), "a": cell(82)})
    twin["cells"]["a"]["all"] += [83, 84]
    twin["gap"] = {"all": {"latest": {"rate": dict(to=83, pct=36.72), "wait": dict(to=84, pct=-96.31474)}}}
    main = next(r for r in data["rows"] if r["id"] == "r1")
    main["gap"] = {"all": {"latest": {"rate": dict(to=85, pct=-14.58333)}},
                   "ab": {"latest": {"rate": dict(to=31, pct=3.797468)}}}
    data["rows"] += [
        twin, row("r10", "zed", "reply", {"b": cell(12)}),
        row("r11", "solo", "reply", {"b": cell(51)}),
        row("r12", "pair", "other", {"a": cell(82), "b": cell(51)}),
        row("r13", "pair", "reply", {"a": cell(82), "b": cell(71), "z": cell(81)}),
        dict(row("r14", "alpha", "q", {"unused": cell(86)}), task="photo")]
    add(86, "unused", 20, 72)
    data["rows"][-2]["coverage"] = {"same": [2, 2]}
    zinc = data["rows"][-2]["cells"]["z"]
    zinc["why"] = {"*": "Not part of this measurement"}
    for mode in zinc["show"]:
        zinc["show"][mode] = {"rate": 81}
    data["rows"].append(row("r15", "alpha", "other", {"c": cell(61)}))
    data["changes"].append({"row": "r1", "runtime": "a", "measure": "rate",
                             "from": 31, "to": 85, "way": "faster", "percent": 21.5})
    twin["gap"]["all"]["fast"] = {"wait": dict(to=84, pct=-96.31474)}
    first["beside"]["latest"] += [
        dict(text="Not measured in turns", head=True, holds=["rate"]),
        dict(text="Not checked", details=True),
        dict(text="Answers: 3; Core: 7; low; Arc: 9", head=True),
        dict(text="Score: 8; Core: 4", head=True),
        dict(text="Tolerance of twenty percent", short="Noise", head=True, holds=["rate"]),
        dict(text="Core: another setup is faster", short="Core: faster", head=True, holds=["rate"])]
    second["beside"] = {"latest": [dict(text="Bolt: Not measured in turns", head=True, holds=["rate"]),
                                    dict(text="Tolerance of ten percent", short="Noise", head=True, holds=["rate"])]}
    twin["cells"]["b"]["beside"] = {"latest": [dict(text="Private detail", details=True), dict(text="Test only", holds=["rate"])]}
    # A name can stand anywhere in a word; the first one is the one that it speaks of. One label can begin another.
    data["runtimes"].append(dict(id="d", label="Arc-X"))
    second["beside"]["latest"] += ["Better but unseen: Core 99", "Arc reads what Core writes", "Core-like settings"]
    second["beside_in"] = {"ab": {"latest": [dict(text="Answers: 3; Bolt: 5", head=True), dict(text="Weighed twice", measure="rate")]}}
    main["refused"] = {"all": {"latest": {"wait": ["Bolt and Arc: another clock", "Bolt and Core: too few"]}},
                       "ab": {"fast": {"rate": ["Bolt and Arc: too few"]}}}
    data["rows"].append(row("r16", "solo", "other", {"a": cell(82), "b": cell(71)}))
    return data


def plain_table():
    """Same printed speeds on either side of the boundary, with stale order data."""
    data = fixture()
    del data["orders"]
    for k in ("legend", "left_out", "notes", "differs"):
        data.pop(k)
    data["views"] = data["views"][:2]
    data["measures"] = [dict(id="decode_tps", label="Decode", unit="tokens/s", better="high", digits=1),
                        data["measures"][1]]
    data["together"][0]["measures"] = ["decode_tps", "wait"]
    data["rows"], data["numbers"], data["models"] = [], {}, []
    data["runtimes"][2]["listed"] = False

    def line(name, *speeds, uncoloured=(), machine="desk", processor="cpu", condition="q"):
        cells = {}
        data["models"].append(dict(id=name, label=name.title()))
        row = dict(id=name, machine=machine, processor=processor, task="text",
                   model=name, condition=condition, cells=cells)
        data["rows"].append(row)
        for t, speed in zip("bac", speeds):
            ref = len(data["numbers"]) + 1
            num = dict(runtime=t, release="v1", day="2026-12-27",
                       values=dict(decode_tps=dict(v=speed), wait=dict(v=10)))
            if t in uncoloured:
                num["uncoloured"] = ["passes"]
            data["numbers"][str(ref)] = num
            cells[t] = dict(all=[ref], show={v["id"]: dict.fromkeys(num["values"], ref)
                                             for v in data["views"]})
        return row

    edge = line("edge", 10, 9.5, 9.499)
    line("single", 10)
    line("blocked", 9.9, 10, uncoloured=["a"])
    line("tied", 10, 10, uncoloured=["a"])
    line("excluded", 10, 9.8, uncoloured=["a"], condition="d")
    line("pair", 10, 9.7, 12, machine="phone", processor="gpu")
    # The latest winner is absent in the other view. The runner-up now wins.
    del edge["cells"]["b"]["show"]["fast"]["decode_tps"]
    edge["cells"]["b"]["why"] = {"fast": {"decode_tps": "No reading"}}
    edge["cells"]["b"].update(best={"latest": ["wait"]}, best_in={"ab": {"latest": ["wait"]}},
                              beside_in={"ab": {"latest": ["Pair only"]}})
    edge.update(gap={"all": {"latest": {"decode_tps": dict(to=2, pct=5.26)}}},
                refused={"ab": {"latest": {"wait": ["Different clocks"]}}},
                open={"latest": ["Different days"]}, undecided={"fast": ["Too close"]})
    data["widths"] = [dict(machine="desk", processor="cpu", task="text", measure="decode_tps", percent=9)]
    data["changes"] = [dict(row="edge", runtime="b", measure="decode_tps", way="faster",
                            percent=5.26, to=1, **{"from": 2})]
    data["unsettled"] = [dict(data["changes"][0], changed="file")]
    data["unordered"] = [dict(runtime="b", numbers=1, of=2)]
    data["compared"] = [dict(runtime="b", release="v1", measures={"decode_tps": {"of": 1}})]
    return data


def few():
    """Few lines: a folded one with two runtimes below single ones, a table without a drawn line, a model of one runtime on another machine, and nothing left out but what was never started."""
    view = fixture(True)

    def cell(ref, *beside):
        return dict(all=[ref], show={v["id"]: {"rate": ref} for v in view["views"]}, beside={"latest": list(beside)},
                    why={"*": {m["id"]: "Not timed" for m in view["measures"] if m["id"] != "rate"}})

    def line(i, machine, model, condition, **cells):
        return dict(id=i, machine=machine, processor="cpu", task="text", model=model, condition=condition, cells=cells, day="2026-12-27")

    view["machines"] = [dict(id=m, label=m.title(), kind="Desktop") for m in ("desk", "phone", "bench", "away")]
    view["rows"] = [
        line("n1", "desk", "zed", "q", b=cell(12, dict(text="Dual-Core settings")), a=cell(31)),
        line("n2", "desk", "alpha", "ordinary", b=cell(51, dict(text="Not measured in turns", head=True, holds=["rate"]))),
        line("n3", "desk", "alpha", "q", a=cell(41)),
        line("n4", "desk", "alpha", "d", b=cell(71), a=cell(82)),
        *(line("n5" + c, "phone", "beta", c, b=cell(15)) for c in ("q", "ordinary", "reply", "d")),
        line("n6", "bench", "solo", "q", c=dict(all=[61], why={"*": "No speed"})),
        line("n7", "phone", "zed", "q", a=cell(31))]
    view["left_out"] = [dict(what="Idle machine", why="Another kind", machine="away", task="text", launches=0)]
    view["changes"], view["differs"], view["unordered"] = [], [], []
    return view


def replacement():
    data = fixture()
    data["machines"][1]["behind"] = "desk"
    data["models"] = [dict(id=str(i), label=f"Model {i}") for i in range(7)]
    data["views"] = data["views"][:2]
    data["measures"] = data["measures"][:1]
    data["numbers"] = {k: dict(n, values=dict(rate=n["values"]["rate"]))
                       for k, n in data["numbers"].items() if k in ("12", "31")}
    data["compares"] = data["compares"][:2]
    data["together"], data["changes"], data["differs"], data["left_out"] = [], [], [], []

    def row(machine, i, t, condition="q"):
        ref = 12 if t == "b" else 31
        show = dict(latest=dict(rate=ref), fast=dict(rate=ref))
        if machine == "phone" and not i:
            del show["fast"]
        cell = dict(all=[ref], show=show, why={"*": "No other run"})
        return dict(id=machine + str(i), machine=machine, processor="cpu", task="text",
                    model=str(i), condition=condition, cells={t: cell})

    data["rows"] = [row("desk", 0, "b"), row("desk", 1, "a"), row("phone", 0, "a", "d")]
    data["rows"][1]["cells"]["b"] = dict(why={"*": "It stopped"})
    data["rows"].extend(row("phone", i, "b") for i in range(1, 7))
    missing = {str(i): ["b"] for i in reversed(range(1, 7))}
    data["not_yet"] = [dict(machine="desk", processor="cpu", task="text", at="phone",
                            views=dict(latest=dict(missing, **{"0": ["a"]}), fast=missing))]
    return data


WORDS = dict(dash="—", missing="not listed", noBoth="No line with both", runs="Runs", shown="In the table above",
             left="Left out", copy="Copy", record="Record", title="Speeds", unlisted="not compared",
             greenWithin="green to about", ofTheBest="behind the best", elsewhere="more with other choices",
             noneHere="none with these choices", engineClock="by the engine's own clock", launchesClock="using the median across launches", star="measured with a caveat, see Details",
             fields=dict(session="Run session", known="Read from a name", sources="Records", records="Records"))
POLICY = """<head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"></head>"""


# Standalone renderer. It uses JS number and date formatting and does not
# share code with the checker or consume any precomputed expectations.
PAGE = r"""
const esc = s => String(s).replaceAll('&','&amp;').replaceAll('<','&lt;')
                          .replaceAll('>','&gt;').replaceAll('"','&quot;');
const formats=[];
function fmt(n,m) {
  const d=Array.isArray(m.digits)?m.digits.find(([size])=>Math.abs(n)>=size)[1]:m.digits;
  const f=formats[d]??=new Intl.NumberFormat("en-US",{minimumFractionDigits:d,maximumFractionDigits:d});
  return f.format(n);
}
const dates={};
function brief(text,most=26) {
  const short=text.replace(/[0-9a-f]{20,}/gi,x=>x.slice(0,9));
  return short.length>most?short.slice(0,most-1)+'…':short;
}
function date(n,v) {
  if(dates[n.day]) return dates[n.day];
  return dates[n.day]=new Date(n.day).toLocaleDateString('en-US',{
    timeZone:'UTC',month:'short',day:'numeric',
    year:Math.abs(new Date(v.made.at.slice(0,10))-new Date(n.day.slice(0,10)))<300*864e5?undefined:'numeric'
  });
}
const axes=['machine','processor','task'];
const fit=(r,s,rows)=>axes.every(k=>!r[k]||s[k]==='*'||r[k]===s[k]||rows&&!rows.some(x=>x[k]===r[k]));
const fold=x=>x.toLowerCase().replace(/[\s._-]/g,'');
const tag=(name,text)=>'<'+name+'>'+text+'</'+name+'>';
function choices(v,input) {
  let s={find:'',sort:'',by:'',open:[],others:false,changes:false,left:false,...input}, rows=v.rows, lists={};
  function choose(k,list) {
    lists[k]=list;
    if(!list.some(x=>x.id===s[k])) s[k]=list[0]?.id||'';
  }
  for(const k of axes) {
    const present=new Set(rows.map(r=>r[k]));
    let list=v[k+'s'].filter(x=>present.has(x.id));
    if(k!=='task'&&list.length>1) list.unshift({id:'*',label:'All'});
    choose(k,list);
    if(s[k]!=='*') rows=rows.filter(r=>r[k]===s[k]);
  }
  const offered=new Set(), used=new Set();
  for(const r of rows) for(const [t,c] of Object.entries(r.cells)) for(const id of c.all) {
    used.add(t);
    for(const mid in v.numbers[id].values) offered.add(mid);
  }
  const single=v.measures.filter(x=>offered.has(x.id));
  const groups=(v.together||[]).filter(x=>x.measures.some(id=>offered.has(id)));
  choose('measure',[...groups,...single]);
  choose('view',v.views);
  const has=id=>used.has(id);
  choose('compare',(v.compares||[]).filter(c=>!c.runtimes||c.runtimes.every(has)));
  const pair=lists.compare.find(x=>x.id===s.compare)?.runtimes;
  const ids=groups.find(g=>g.id===s.measure)?.measures||[s.measure];
  const ms=ids.map(id=>single.find(m=>m.id===id)).filter(Boolean);
  if(s.sort==='*') {
    const gaps=ms.filter(m=>rows.some(r=>r.gap?.[s.compare]?.[s.view]?.[m.id]));
    if(!gaps.length) s.sort='';
    else if(!gaps.some(m=>m.id===s.by)) s.by=gaps[0].id;
  } else if(!used.has(s.sort)||!ms.length) s.sort='';
  if(!s.sort) s.by='';
  else if(!ms.some(m=>m.id===s.by)) s.by=ms[0].id;
  return {s,lists,rows,pair,ms};
}
function draw(v,input,w) {
  let out='';
  out+='<header>';
  const {s,lists,rows,pair,ms}=choices(v,input);
  const get=(k,id)=>v[k+'s'].find(x=>x.id===id), label=(k,id)=>esc(get(k,id).label);
  const all=axes.some(k=>s[k]==='*'), one=get('view',s.view).one_day;
  const found=id=>!id||fold(get('model',id).label).includes(fold(s.find));
  out+=tag('h1',esc(v.title||w.title))+tag('p','Updated '+date({day:v.made.at.slice(0,10)},v)+' · '+
    (v.made.link?'<a href="'+esc(v.made.link)+'">'+esc(v.made.source)+'</a>':esc(v.made.source)));
  out+=(v.links||[]).map((x,i)=>'<a data-link="'+i+'" href="'+esc(x.link)+'">'+esc(x.label)+'</a>').join('');
  out+='<button data-theme-button>Dark</button></header>';
  let checked='';
  if(v.differs?.length) {
    const named=v.differs.filter(d=>d.row&&d.runtime);
    const cells=new Set(named.map(d=>JSON.stringify([d.row,d.runtime]))).size;
    const free=v.differs.length-named.length;
    const count=(n,x)=>n?n+' '+x+(n===1?'':'s'):'';
    const total=[count(cells,'cell'),count(free,cells?'other place':'place')].filter(Boolean).join(' and ');
    const summary='Checked by a second program, which got another answer in '+total;
    out+='<p data-differs-count>'+summary+'</p>';
    checked='<details class="differs" data-differs><summary>'+summary+'</summary>';
    v.differs.forEach((d,i)=>{
      const r=v.rows.find(r=>r.id===d.row);
      const names=r?['machine','processor','model','condition'].map(k=>label(k,r[k])):[];
      for(const k of ['runtime','measure','view']) if(d[k]) names.push(label(k,d[k]));
      checked+='<li data-differ="'+i+'">'+names.join(' ')+' '+esc(d.text)+'</li>';
    });
    checked+='</details>';
  }
  for (const [k,list] of Object.entries(lists)) {
    if(k==='compare'&&!(v.compares?.length>1)) continue;
    out+=tag('label',k[0].toUpperCase()+k.slice(1));
    if(k==='processor') out+='<select name="processor">';
    for (const x of list) {
      let active=x.id===s[k], data=' data-set="'+k+':'+x.id+'"';
      if(x.about) data+=' title="'+esc(x.about)+'"';
      out+=k==='processor' ? '<option value="'+esc(x.id)+'"'+data+(active?' selected':'')+'>'+esc(x.label)+'</option>'
        : '<button'+data+' aria-pressed="'+active+'">'+esc(x.label+(k==='measure'&&x.unit?' ('+x.unit+')':''))+'</button>';
    }
    if(k==='processor') out+='</select>';
  }
  out+='Find model <input type="search" name="find" value="'+esc(s.find)+'">';
  const sentence=[get('view',s.view).about,v.legend||''].filter(Boolean).join(' · ');
  if(sentence) checked='<p class="about">'+esc(sentence)+'</p>'+checked;
  const tally={}, away=[]; let buttons='';
  [...v.changes||[],...v.unsettled||[]].forEach((c,i)=>{
    const r=v.rows.find(x=>x.id===c.row);
    const here=rows.includes(r)&&found(r.model)&&(!pair||pair.includes(c.runtime));
    const pending=i>=(v.changes||[]).length;
    if(here) {
      const counts=tally[c.runtime]??={slower:0,faster:0,pending:0};
      counts[pending?'pending':c.way]++;
    }
    const names=(here?(all?['machine','processor']:[]):axes).concat('model','condition').map(k=>label(k,r[k]));
    const values=[c.from,c.to].map((id,j)=>{
      let n=v.numbers[id];
      const value=(j?c.to_value:c.from_value)??n.values[c.measure].v;
      return fmt(value,get('measure',c.measure))+' ('+esc(n.label||n.release)+')';
    });
    let line='<button data-change="'+i+'">'+names.join(' · ')+' · '+[label('runtime',c.runtime),esc(c.variant||''),label('measure',c.measure),values.join(' → ')+(c.clock?' '+(c.clock==='engine'?w.engineClock:w.launchesClock):'')+' ·',
      c.percent.toFixed(c.percent<9.95?1:0)+'%',esc(c.word||c.way)].join(' ')+(c.shown===false?', the table shows another build, file or setting':'');
    if(pending) line+=' · not settled'+({file:': the file changed too',settings:': a setting changed too',
                                         unsure:': '+w.fileUnsure}[c.changed]||'');
    else if(c.in_turns===false) line+=' · not measured in turns: measurements of different days';
    const small=pending?[...c.what||[],c.why].filter(Boolean):[];
    if(small.length) line+='<small data-what>'+small.map(esc).join(' · ')+'</small>';
    line+='</button>';
    if(here) buttons+=line;
    else away.push(line);
  });
  const toggle=(k,x)=>'<button data-set="'+k+':1" aria-expanded="'+!!s[k]+'">'+x+'</button>';
  const counts=v.runtimes.filter(t=>tally[t.id]).map(t=>{
    const {slower:slow,faster:fast,pending}=tally[t.id];
    return esc(t.label)+': '+[slow&&slow+' worse',fast&&fast+' better',pending&&pending+' worse, not settled'].filter(Boolean).join(', ');
  });
  const builds=(v.unordered||[]).filter(u=>!pair||pair.includes(u.runtime)).map(u=>
    u.numbers+' of '+u.of.toLocaleString('en-US')+' numbers of '+label('runtime',u.runtime));
  const unordered=builds.length?tag('p','Not compared with an earlier build: '+builds.join(', ')+'. These builds have no release number.'):'';
  let changes='';
  if(buttons) changes=toggle('changes','Changes · '+counts.join(' · '))+(s.changes?buttons:'');
  else if(away.length) changes=tag('p','Changes · '+w.noneHere);
  if(away.length) changes+='<button data-set="changes:all" aria-pressed="'+(s.changes==='all')+'">'+
    away.length+' '+w.elsewhere+'</button>'+(s.changes==='all'?away.join(''):'');
  if(buttons&&s.changes) changes+=unordered;
  if(changes) changes='<section class="changes">'+changes+'</section>';
  const ref=(c,m)=>c?.show?.[s.view]?.[m.id];
  function why(c,m) {
    if(!c) return w.missing;
    for(const k of [s.view,'*']) {
      const x=c.why?.[k];
      if(typeof x==='string') return x;
      if(x?.[m.id]) return x[m.id];
    }
  }
  const tail=x=>x.labels?.length?': '+x.labels.map(y=>'"'+y+'"').join(' / '):'';
  const who=x=>v.runtimes.find(t=>x.startsWith(t.label+': '));
  const speaks=x=>v.runtimes.map(t=>({t,i:` ${x} `.search(new RegExp('[^A-Za-z0-9_-]'+t.label.replace(/[.+]/g,'\\$&')+'[^A-Za-z0-9_-]'))}))
    .filter(y=>y.i>=0).sort((y,z)=>y.i-z.i)[0]?.t;
  function trimWord(x) {
    if(!pair) return x;
    let include=true, named=false, retained=false;
    const keep=x.split('; ').filter(part=>{
      const t=speaks(part);
      if(t) {named=true; include=pair.includes( t.id ); retained||=include}
      return include;
    });
    return named&&!retained?'':keep.join('; ');
  }
  const words=(c,m)=>[...(c.beside?.[s.view]||[]),...(pair&&c.beside_in?.[s.compare]?.[s.view]||[])].filter(x=>!x.measure||x.measure===m.id)
    .map(x=>({...(typeof x==='string'?{}:x),text:trimWord(x.text??x)})).filter(x=>x.text);
  let marks, descriptions, extrasAt, daysAt, usual, starred;
  const sup=codes=>codes.length?tag('sup',codes.sort((a,b)=>a.length-b.length||(a<b?-1:1)).join(',')):'';
  const commonest=list=>list.reduce((best,x)=>list.filter(y=>y===x).length>list.filter(y=>y===best).length?x:best,'');
  const shortName=n=>n.label||brief(n.release);
  function survey(lines,rt) {
    marks=new Map(); descriptions={}; extrasAt={}; usual={}; daysAt={}; starred=false;
    const items=[], releases={}, times={};
    for(const r of lines) for(const m of ms) for(const t of rt) {
      const n=v.numbers[ref(r.cells[t.id],m)];
      if(!n) continue;
      const key=[r.id,t.id,m.id];
      items.push({key,r,t,m});
      descriptions[key]=[];
      extrasAt[key]=[];
      (releases[[t.id,m.id]]??=[]).push(shortName(n));
      (times[r.id]??=[]).push(n.began??n.day);
    }
    for(const [k,list] of Object.entries(releases)) usual[k]=commonest(list);
    for(const [k,list] of Object.entries(times)) {
      if(one) list.sort();
      const shown=one?new Set([list[0],list[list.length-1]]):[commonest(list)];
      daysAt[k]=Array.from(shown,day=>date({day},v)).join('–');
    }
    for(const {key,r,t,m} of items) {
      for(const x of words(r.cells[t.id],m).filter(x=>!x.details)) {
        const name=x.short?trimWord(x.short):x.text;
        const speaker=who(name);
        const other=speaker&&[r.id,speaker.id,m.id];
        const move=other&&descriptions[other];
        const caption=move?name.slice(speaker.label.length+2):name;
        descriptions[move?other:key].push({caption,x,letter:x.letter||x.holds?.indexOf(m.id)>=0});
      }
    }
    for(const {key,t,r,m} of items) {
      const own=words(r.cells[t.id],m).map(x=>x.text+tail(x));
      for(const {caption,x,letter} of descriptions[key]) {
        if(!own.some(text=>t.label+': '+text===x.text+tail(x))) extrasAt[key].push(x.text+tail(x));
        if(!letter) { starred=true; continue }
        let i=marks.size+1, code='';
        while(i) {i--; code=String.fromCharCode(97+i%26)+code; i=Math.floor(i/26)}
        if(!marks.has(caption)) marks.set(caption,{code,texts:new Set(),labels:new Set()});
        const entry=marks.get(caption);
        entry.texts.add(x.text);
        for(const y of x.labels||[]) entry.labels.add(y);
      }
    }
  }
  function legend() {
    const lines=[...marks].map(([name,m])=>[name+tail({labels:[...m.labels]}),m]).map(([text,{code,texts}])=>
      '<p data-mark="'+code+'" title="'+esc([...texts].join(' · '))+'">'+sup([code])+' '+esc(text)+'</p>');
    if(starred) lines.push('<p data-stars><sup>*</sup> '+esc(w.star)+'</p>');
    return lines.length?'<div data-said>'+lines.join('')+'</div>':'';
  }
  function place(r,t,m) {
    let a='<td data-row="'+r.id+'" data-runtime="'+t.id+'" data-measure="'+m.id+'"', c=r.cells[t.id];
    let id=ref(c,m);
    if(id==null) return a+' data-why title="'+esc(why(c,m))+'">'+w.dash+'</td>';
    let n=v.numbers[id], val=n.values[m.id], green=(pair?c.best_in?.[s.compare]:c.best)?.[s.view]?.includes(m.id);
    const key=[r.id,t.id,m.id], notes=descriptions[key]||[];
    const codes=[...new Set(notes.filter(o=>o.letter).map(o=>marks.get(o.caption).code))];
    const star=notes.some(o=>!o.letter)?'<button data-star="'+r.id+'" aria-label="'+esc(w.star)+'">*</button>':'';
    const release=n.label||brief(n.release), stamp=one?'':date(n,v);
    let tiny=[release===usual[[t.id,m.id]]?'':release,stamp===daysAt[r.id]?'':stamp].filter(Boolean);
    let whole=[n.release,one ?'':date(n,v),...new Set([...words(c,m).map(x=>x.text+tail(x)),...(extrasAt[key]||[])])].filter(Boolean).join(' · ');
    const small=tiny.length?tag('small',tiny.map(x=>tag('span',esc(x))).join('<span class="dot"> · </span>')):'';
    return a+' data-number="'+id+'" title="'+esc(whole)+'"><div><span class="n'+(green?' best':'')+'"><b class="v">'+fmt(val.v,m)+
      '</b></span><span class="m">'+sup(codes)+star+'</span>'+small+'</div></td>';
  }
  function about(r,t,c) {
    const texts=new Map(), reasons=new Map();
    function add(map,x,m) {
      if(!map.has(x)) map.set(x,[]);
      map.get(x).push(m.label);
    }
    for(const m of ms) if(ref(c,m)!=null) {
      for(const x of words(c,m)) add(texts,x.text+tail(x),m);
    } else add(reasons,why(c,m),m);
    const order=[...(c?.beside?.[s.view]||[]),...(pair&&c?.beside_in?.[s.compare]?.[s.view]||[])].filter(x=>ms.some(m=>ref(c,m)!=null&&(!x.measure||m.id===x.measure)))
      .map(x=>trimWord(x.text??x)+tail(x));
    const sorted=[...texts].sort(([x],[y])=>order.indexOf(x)-order.indexOf(y));
    const items=[...sorted,...reasons].map(([x,names])=>(names.length<ms.length?names.join(', ')+': ':'')+x);
    return items.length?'<li data-about="'+r.id+' '+t.id+'">'+esc(t.label)+': '+esc(items.join(' · '))+'</li>':'';
  }
  function history(c,r,t,m) {
    const points=(c.history||[]).filter(i=>v.numbers[i].values[m.id]).reverse();
    if(points.length<2) return '';
    const val=i=>v.numbers[i].values[m.id].v, max=Math.max(...points.map(val))||1;
    return '<figure>'+esc(t.label)+' '+esc(m.label)+'<svg viewBox="0 0 300 120" data-history="'+r.id+' '+t.id+' '+m.id+'">'+
      '<line x1="0" x2="300" y1="100" y2="100"/><polyline points="'+
      points.map((id,j)=>(40+j*80)+','+(100-80*val(id)/max)).join(' ')+'"></polyline>'+points.map((id,j)=>{
        const x=40+j*80, y=100-80*val(id)/max;
        return '<circle data-number="'+id+'" cx="'+x+'" cy="'+y+'"/>'+
          '<text x="'+x+'" y="'+(y-5)+'">'+fmt(val(id),m)+'</text>'+
          '<text x="'+x+'" y="115">'+esc(v.numbers[id].label||brief(v.numbers[id].release,12))+'</text><title>'+esc(v.numbers[id].release)+'</title>';
      }).join('')+'</svg></figure>';
  }
  const long40=(x,most=40)=>x.length>most?'<b title="'+esc(x)+'">'+esc(x.slice(0,most-1))+'…</b>':esc(x);
  const link=(url,text)=>url?'<a href="'+esc(url)+'">'+esc(text)+'</a>':esc(text||'');
  const short=x=>x.length>24?'<i title="'+esc(x)+'">'+esc(x.slice(0,23))+'…</i>':esc(x);
  const record=source=>source?.startsWith('https://')?link(source,w.record):esc(source||'');
  const obj=(o,prefix='')=>Object.entries(o||{}).map(([k,x])=>x&&typeof x==='object'&&!Array.isArray(x)
    ?obj(x,prefix+k+'.'):prefix+k+' '+(x??w.dash)).join(', ');
  const long=text=>text.length>160?'<details><summary>'+esc(text.slice(0,80))+'…</summary>'+esc(text)+'</details>':esc(text);
  function extras(n) {
    let {runtime,release,label,day,values,runs,answers,file,draft,context,settings,notes,words,command,source,...extra}=n;
    const lines=Object.entries(extra).map(([k,x])=>{
      if(k==='sources') x=x.length;
      if(k==='known') {
        x=Object.keys(x).filter(a=>x[a]==='name').join(', ');
        if(!x) return '';
      }
      return tag('div',esc(w.fields[k]||k)+': '+long(x&&typeof x==='object'?obj(x):String(x??w.dash)));
    }).filter(Boolean);
    return lines.length?'<details><summary>'+lines.length+' fields</summary>'+lines.join('')+'</details>':w.dash;
  }
  function details(r,rt,width) {
    const cols=v.measures.filter(x=>rt.some(t=>r.cells[t.id]?.all.some(id=>v.numbers[id].values[x.id])));
    const chosen=ms.filter(m=>cols.includes(m)), restCols=cols.filter(m=>!ms.includes(m));
    let info='';
    const heads=['Runtime','Release','Day',...chosen.map(x=>x.label),'Runs','Answers','File',
                 'Bits','Command','Settings','Context','Draft','Notes',...restCols.map(x=>x.label),'More','Record'];
    const records=rt.flatMap(t=>(r.cells[t.id]?.all||[]).map(id=>v.numbers[id]));
    const optional={Runs:n=>n.runs,Answers:n=>n.answers,File:n=>n.file,Bits:n=>n.file?.bits,
      Command:n=>n.command,Settings:n=>Object.keys(n.settings||{}).length,Context:n=>n.context,
      Draft:n=>n.draft,Notes:n=>n.notes?.length||n.words?.length,More:n=>extras(n)!==w.dash,Record:n=>n.source};
    const keep=(_,i)=>!optional[heads[i]]||records.some(optional[heads[i]]);
    let more='<table><thead><tr>'+heads.filter(keep).map(h=>tag('th',esc(h))).join('')+'</tr></thead><tbody>', pics='';
    for(const t of rt) {
      let c=r.cells[t.id];
      info+=about(r,t,c);
      if(c) for(const m of ms) pics+=history(c,r,t,m);
      for(const id of c?.all||[]) {
        const n=v.numbers[id], on=v.measures.filter(x=>c.show?.[s.view]?.[x.id]===id);
        more+='<tr data-more-of="'+r.id+'" data-number="'+id+'" data-shown="'+on.map(x=>x.id).join(' ')+'">';
        const fields=[link(t.link,t.label)+(on.length?' '+(on.length===Object.keys(n.values).length?w.shown:w.shown+' · '+on.map(x=>esc(x.label)).join(', ')):''),(n.label?tag('div',esc(n.label)):'')+esc(n.release),date(n,v)];
        const metric=x=>{
          const y=n.values[x.id];
          let range=y&&(y.low!=null||y.high!=null)?(y.low==null?'up to '+fmt(y.high,x):y.high==null?'from '+fmt(y.low,x):
            fmt(y.low,x)+'–'+fmt(y.high,x)):'';
          if(y&&range===fmt(y.v,x)+'–'+fmt(y.v,x)) range='';
          return y?fmt(y.v,x)+(range?' ('+range+')':''):'';
        };
        fields.push(...chosen.map(metric));
        let draft=esc(n.draft??w.dash);
        if(n.draft&&typeof n.draft==='object') {
          let {name,link:url,...rest}=n.draft;
          draft=(name?link(url,name):'')+' '+esc(obj(rest));
        }
        const file=n.file||{};
        fields.push(n.runs??'',esc(n.answers||''),link(file.link,file.name)+' '+short(file.mark||''),
          esc(file.bits||''),n.command?'<code>'+esc(n.command)+'</code><button data-copy>'+w.copy+'</button>':'not recorded',
          esc(obj(n.settings)),n.context??'',draft,esc([...(n.words||[]),...(n.notes||[])].join(' ')),
          ...restCols.map(metric),extras(n),record(n.source));
        more+=fields.filter(keep).map(f=>tag('td',f)).join('')+'</tr>';
      }
    }
    const notes=r.open?.[s.view]||[];
    const names=[get('model',r.model).label,get('condition',r.condition).label].filter(x=>x.length>40);
    return '<tr data-details="'+r.id+'"><td colspan="'+width+'">'+
      names.map(x=>'<p data-whole>'+esc(x)+'</p>').join('')+
      (info?'About the numbers shown<ul>'+info+'</ul>':'')+pics+more+'</tbody></table>'+
      (records.some(n=>n.command)?'':'No command was recorded for these numbers.')+
      (notes.length?'Not compared '+notes.map(esc).join(' '):'')+'</td></tr>';
  }
  const own=pair?.[0]||v.runtimes[0].id;
  const gap=(r,m)=>r.gap?.[s.compare]?.[s.view]?.[m.id];
  function distance(r,m,rt) {
    const g=gap(r,m), self=r.cells[own];
    const start='<td data-gap="'+r.id+'" data-by="'+(m.id)+'"';
    if(!g) {
      const kept=r.refused?.[s.compare]?.[s.view]?.[m.id];
      return start+(kept?' title="'+esc(kept.join(' · '))+'">not compared':'> '+w.dash)+'</td>';
    }
    const rival=v.numbers[g.to], t=rival.runtime, current=v.numbers[ref(r.cells[t],m)];
    const val=n=>fmt(n.values[m.id].v,m), rel=n=>n.label||brief(n.release);
    let amount=val(rival), name=get('runtime',t).label;
    const source=rows.find(x=>x.cells[t]?.all.includes(g.to));
    let line='';
    if(!r.cells[t]?.all.includes(g.to)) amount+=line=', '+get('condition',source.condition).label;
    else if(current&&val(current)===amount) amount='';
    else if(current) {
      const release=rel(rival)!==rel(current), file=current.file?.name!==rival.file?.name;
      if(release) amount=rel(rival)+': '+amount;
      if(file||!release) amount+=', '+(file?'other file':date(rival,v));
    }
    const tie=g.pct<0&&(pair?self.best_in?.[s.compare]:self.best)?.[s.view]?.includes( m.id );
    const title=name+' '+rival.release+' · '+date(rival,v)+' · '+val(rival)+line+(tie?' · counted as the same':'');
    const p=Math.abs(g.pct), pct=p<0.05?'0%':(g.pct>0?'+':'−')+fmt(p,{digits:p<9.95?1:0})+'%';
    return start+' data-to="'+g.to+'" title="'+esc(title)+'">'+tag('b',pct)+tag('small',esc(name+' '+amount))+'</td>';
  }
  const apart=[];
  let alone=0;
  for(const a of v.machines) for(const b of v.processors) {
    const pool=rows.filter(r=>r.machine===a.id&&r.processor===b.id);
    const part=pool.filter(r=>found(r.model)&&(!pair||pair.some(id=>r.cells[id]?.all.length)));
    if(!part.length) continue;
    const allowed=v.runtimes.filter(t=>!pair||pair.includes(t.id));
    const has=(r,id,m)=>ref(r.cells[id],m)!=null;
    const both=r=>ms.some(m=>pair.every(id=>has(r,id,m)));
    const some=(r,t)=>ms.some(m=>has(r,t.id,m));
    const baseFold=r=>get('condition',r.condition).listed===false||(pair?!both(r):!allowed.some(t=>some(r,t)));
    const normal=part.filter(r=>!get('condition',r.condition).under&&!baseFold(r));
    function folded(r) {
      if(baseFold(r)) return true;
      const under=get('condition',r.condition).under;
      if(!under) return false;
      const usual=normal.filter(x=>x.model===r.model);
      const here=allowed.filter(t=>some(r,t));
      return (here.length===1||usual.some(x=>x.condition===under))&&
        here.every(t=>ms.every(m=>!has(r,t.id,m)||usual.some(x=>has(x,t.id,m))));
    }
    const hidden=part.filter(r=>folded(r)&&!s.open.includes(r.id)).length;
    const present=part.filter(r=>!folded(r)||s.others||s.open.includes(r.id));
    if(pair&&!present.length) {
      apart.push('<span data-apart="'+a.id+' '+b.id+'">'+[a,b].map(x=>esc(x.label)).join(' · ')+'</span>');
      alone+=part.length;
      continue;
    }
    const beforeSearch=pool.filter(r=>(!pair||pair.some(t=>r.cells[t]?.all.length))&&
      (s.others||s.open.includes(r.id)||!folded(r)));
    const full=allowed.filter(t=>beforeSearch.some(r=>r.cells[t.id]?.all.length));
    const rt=allowed.filter(t=>beforeSearch.some(r=>some(r,t)));
    if(!rt.length) rt.push(...full);
    const empty=allowed.filter(t=>!rt.includes(t)&&pool.some(r=>r.cells[t.id])&&!pool.some(r=>some(r,t)));
    const gaps=ms.filter(m=>present.some(r=>gap(r,m)));
    const width=present.length?1+ms.length*rt.length+gaps.length:1;
    const rank=(r,k)=>v[k+'s'].findIndex(x=>x.id===r[k]);
    present.sort((x,y)=>rank(x,'model')-rank(y,'model')||rank(x,'condition')-rank(y,'condition'));
    survey(present,rt);
    const green=present.some(r=>rt.some(t=>ms.some(m=>{
      const c=r.cells[t.id];
      return has(r,t.id,m)&&(pair ? c.best_in?.[s.compare] : c.best)?.[s.view]?.indexOf(m.id)>=0;
    })));
    const key=green?'<small class="key"><b class="n best">best, or too close to call</b></small>':'';
    const paired=new Set(part.filter(r=>!baseFold(r)&&ms.some(m=>allowed.filter(t=>has(r,t.id,m)).length>1)).map(r=>r.model));
    if(!s.sort) present.sort((x,y)=>paired.has(y.model)-paired.has(x.model));
    if(s.sort==='*') {
      const score=r=>gap(r,get('measure',s.by))?.pct??Infinity;
      present.sort((x,y)=>score(x)-score(y));
    }
    if(rt.some(t=>t.id===s.sort)) {
      const by=get('measure',s.by);
      const value=r=>v.numbers[ref(r.cells[s.sort],by)]?.values[by.id].v;
      present.sort((x,y)=>value(x)==null?(value(y)==null?0:1):value(y)==null?-1:
        (value(x)-value(y))*(by.better==='low'?1:-1));
    }
    out+='<table data-part="'+a.id+' '+b.id+'"><thead><tr><th rowspan="'+(present.length?2:1)+'">'+esc(a.label)+' · '+esc(b.label)+key+'</th>';
    if(present.length) {
      for(const m of ms) {
        out+='<th data-group="'+m.id+'"'+(m.about?' title="'+esc(m.about)+'"':'')+' colspan="'+(rt.length+Number(gaps.includes(m)))+'">'+esc(m.label)+' <small>'+esc(m.unit)+'</small>';
        const widthEntry=v.widths?.find(x=>x.measure===m.id&&x.machine===a.id&&x.processor===b.id&&x.task===s.task);
        if(green&&m.between!==false&&widthEntry) {
          const p=widthEntry.percent, d=100*p/(100+p);
          out+='<small data-width>'+w.greenWithin+' '+fmt(d,{digits:d>=9.95||d<0.05?0:1})+'% '+w.ofTheBest+'</small>';
        }
        out+='</th>';
      }
      out+='</tr><tr>';
      for(const m of ms) {
        for(const t of rt) out+='<th><button data-sort="'+t.id+'" data-by="'+m.id+
        '" title="'+(t.listed===false?'not compared':'')+'" aria-pressed="'+(s.sort===t.id&&s.by===m.id)+'">'+'<span class="rt'+(t===v.runtimes[0]?' home':'')+'">'+
        t.label.split(' ').map(word=>tag('span',esc(word))).join(' ')+'</span></button><small>'+esc(usual[[t.id,m.id]]||'')+'</small></th>';
        if(gaps.includes(m)) out+='<th><button data-sort="*" data-by="'+(m.id)+'" aria-pressed="'+(s.sort==='*'&&s.by===m.id)+
          '" title="'+label('runtime',own)+' ahead (+) or behind (−) · Sort furthest behind first">'+
          label('runtime',own)+' vs '+(pair?label('runtime',pair[1]):'best other')+'</button></th>';
      }
    }
    out+='</tr></thead>';
    let footnotes='';
    (v.notes||[]).forEach((n,i)=>{
      if(present.length&&n.table?.kind.includes(a.kind)&&n.table.one_day===!!one)
        footnotes+='<p data-note="'+i+'">'+esc( n.text )+'</p>';
    });
    out+='<tbody>';
    let last;
    const lonely=present.every(r=>paired.has(r.model)||ms.every(m=>allowed.filter(t=>has(r,t.id,m)).length<2));
    for(const r of present) {
      const model=get('model',r.model), cond=get('condition',r.condition), expanded=s.open.includes(r.id);
      const iso=typeof r.day==='string'?r.day:r.day?.[s.view], cov=r.coverage?.[s.view];
      if(lonely&&!s.sort&&paired.has(last)&&!paired.has(r.model)) out+='<tr data-alone><td colspan="'+width+'">One runtime per line</td></tr>';
      const type=last!==model.id?'strong':'span';
      const when=daysAt[r.id]||(one&&iso?date({day:iso},v):'');
      const coverage=one&&cov?' · '+cov.join(' of ')+' runtimes':'';
      out+='<tr data-line="'+r.id+'"><th scope="row"><'+type+' data-model>'+(model.link?link(model.link,model.label):long40(model.label))+'</'+type+'> '+long40(cond.label)+
        (cond.listed===false?tag('small',w.unlisted):'')+
        (when||coverage?tag('small',(when||'')+coverage):'')+
        '<button data-open="'+r.id+'" aria-expanded="'+expanded+'">'+(expanded?'Hide':'Details')+'</button></th>';
      last=model.id;
      for(const m of ms) {
        for(const t of rt) out+=place(r,t,m);
        if(gaps.includes(m)) out+=distance(r,m,rt);
      }
      out+='</tr>';
      if(expanded) out+=details(r,full,width);
    }
    out+='</tbody>';
    if(hidden||empty.length) out+='<tfoot><tr><td colspan="'+width+'">';
    if(hidden) out+='<button data-folded="'+hidden+'" aria-pressed="'+s.others+'">'+
      (s.others?'Hide '+hidden:hidden+' more')+(hidden===1?' line':' lines')+
      ' (other conditions, or no number in this view)</button>';
    const because=t=>{
      const populated=pool.filter(r=>r.cells[t.id]?.all.length);
      const said=new Set((populated.length?populated:pool.filter(r=>r.cells[t.id])).flatMap(r=>ms.map(m=>{
        for(const x of [r.cells[t.id].why?.[s.view],r.cells[t.id].why?.['*']]) {
          if(typeof x==='string') return x;
          if(x?.[m.id]) return x[m.id];
        }
        return '';
      })));
      const [only]=said;
      if(said.size!==1||!only) return '';
      return ' '+(only.length>60?'<b title="'+esc(only)+'">('+esc(only.slice(0,59))+'…)</b>':'('+esc(only)+')');
    };
    const tasks=new Set(empty.map(t=>v.tasks.find(task=>v.rows.some(x=>x.machine===a.id&&x.processor===b.id&&
      x.task===task.id&&some(x,t)))).filter(Boolean));
    const see=v.tasks.filter(task=>tasks.has(task)).map(task=>'<button data-task="'+task.id+'">'+esc(task.label)+'</button>').join(' · ');
    if(empty.length) out+=tag('p','No numbers here: '+empty.map(t=>esc(t.label)+because(t)).join(', ')+(see?'. See '+see:''));
    if(hidden||empty.length) out+='</td></tr></tfoot>';
    out+='</table>'+legend()+footnotes+checked;
    checked='';
  }
  if(apart.length) out+='<button data-folded="'+alone+'" aria-pressed="false">'+w.noBoth+': '+apart.join(', ')+' ('+alone+(alone===1?' line':' lines')+')</button>';
  if(s.find&&!rows.some(r=>found(r.model)&&(!pair||pair.some(t=>r.cells[t]?.all.length)))) {
    const links=[];
    for(const a of v.machines ) for(const b of v.processors) for(const task of v.tasks) {
      const target={machine:a.id,processor:b.id,task:task.id};
      if(v.rows.some(r=>fit(r,target)&&found(r.model)&&Object.entries(r.cells).some(([t,c])=>
          ms.some(m=>ref(c,m)!=null)))) {
        const stays=!pair||v.rows.some(r=>fit(r,target)&&found(r.model)&&ms.some(m=>pair.every(t=>ref(r.cells[t],m)!=null)));
        const url=address(v,choices(v,{...s,...target,others:true,compare:stays?s.compare:'all'}).s);
        links.push('<a data-place href="'+esc(url||'#')+'">'+[a,b,task].map(x=>esc(x.label)).join(' · ')+(stays?'':' ('+esc(get('compare','all').label)+')')+'</a>');
      }
    }
    out+=links.length?'Not in this table. See '+links.slice(0,6).join(', ')+
      (links.length>6?' and '+(links.length-6)+' more':''):v.rows.some(r=>found(r.model))?'This model has no number for this view and measure.':'No table has a model of this name.';
  }
  out+=checked;
  if(v.compared?.length) {
    const cols = v.measures.filter(m=>v.compared.some(e=>e.measures[m.id]));
    out+='<section class="compared">'+tag('h2',w.newReleases)+tag('p',w.newReleasesAbout);
    out+='<table data-compared><thead><tr>'+tag('th',w.newestRelease)+cols.map(m=>tag('th',esc(m.label))).join('')+'</tr></thead><tbody>';
    for(const entry of v.compared) {
      const rt=get('runtime',entry.runtime);
      out+='<tr><th><span class="rt'+(rt.id===v.runtimes[0].id?' home':'')+'">'+rt.label.split(/\s+/).map(x=>tag('span',esc(x))).join(' ')+'</span> ';
      const nums=Object.values(v.numbers).filter(n=>n.runtime===rt.id&&n.release===entry.release);
      out+=esc(nums[0]?.label||entry.release);
      if(nums.length) out+='<small data-since>first measured '+date({day:nums.map(n=>n.began||n.day).sort()[0]},v)+'</small>';
      out+='</th>';
      for(const m of cols) {
        const c=entry.measures[m.id];
        if(!c) {out+='<td>—</td>';continue}
        const n=c.of-c.apart-c.alone, loss=m.worse||'slower';
        out+='<td>'+n+' of '+c.of+' compared';
        if(n) out+=': '+c.worse+' '+loss+', '+c.better+' '+(m.improved||'faster');
        if(c.little) out+=', '+c.little+' about the same';
        if(c.open) out+=', '+c.open+' undecided';
        if(c.open_worse) out+=' ('+c.open_worse+' of them more than 5% '+loss+')';
        if(c.apart+c.alone) {
          out+='<small>Not compared: ';
          if(c.apart) {
            out+=c.apart+' measured in another way or with another file';
            const again=c.again+' of them more than 5% '+loss+', not settled';
            if(c.again) out+=' ('+(v.unsettled?.length?'<a data-unsettled href="'+esc(address(v,{...s,changes:'all'}))+'">'+again+'</a>':again)+')';
            if(c.alone) out+=', ';
          }
          if(c.alone) out+=c.alone+' with no older number';
          out+='.</small>';
        }
        out+='</td>';
      }
      out+='</tr>';
    }
    out+='</tbody></table></section>';
  }
  out+=changes+'<footer>';
  for(const n of v.notes||[]) if(!n.table) out+='<h3>'+link(n.link?.startsWith('https:')?n.link:null,n.title)+'</h3><p>'+esc(n.text)+'</p>';
  if(!buttons) out+=unordered;
  const left=(v.left_out||[]).map((x,i)=>({...x,i})).filter(x=>fit(x,s,v.rows)&&found(x.model)&&(!pair||!x.runtime||pair.includes(x.runtime)));
  const launches=left.reduce((a,x)=>a+(x.launches??1),0);
  if(left.length) out+=toggle('left',w.left+(launches?' ('+launches+')':''));
  const reasons=new Map();
  if(s.left) for(const n of left) {
    if(!reasons.has(n.why)) reasons.set(n.why,{caption:esc(n.why),sum:0,items:''});
    const reason=reasons.get(n.why);
    reason.sum+=n.launches??1;
    reason.items+='<li data-left="'+n.i+'">'+esc(n.what)+
      (n.launches>=2?' ('+n.launches+' launches)':'')+' '+record(n.source)+'</li>';
  }
  [...reasons.values()].sort((a,b)=>b.sum-a.sum).forEach(({caption,sum,items},i)=>{
    out+='<details data-why="'+i+'"><summary>'+caption+(sum?' ('+sum+(sum===1?' launch':' launches')+')':'')+'</summary><ul>'+items+'</ul></details>';
  });
  out+='</footer>';
  return out;
}
function address(v,s) {
  const d=choices(v,{}).s, {lists,ms}=choices(v,s), p=new URLSearchParams();
  for(const k in s) {
    if(k==='by') { if(s.by&&s.by!==ms[0].id) p.set('by',s.by); continue }
    if(String(s[k])!==String(d[k])||(lists[k]?.length&&s[k]!==lists[k][0].id))
      p.set(k,s[k]===true?'1':String(s[k]));
  }
  return p.size?'#'+p:'';
}
function readAddress(v,url) {
  const p=new URLSearchParams(url.slice(1));
  if(p.has('compare')) p.set('compare',p.get('compare').replace(',','~'));
  const {s}=choices(v,Object.fromEntries(p));
  for(const k of ['changes','left','others']) s[k]=p.get(k)==='1';
  if(p.get('changes')==='all') s.changes='all';
  s.open=(p.get('open')||'').split(',').filter(id=>v.rows.some(r=>r.id===id&&fit(r,s)));
  return s;
}
module.exports={draw,address,readAddress};
"""


# Each replacement changes just one feature. The third item checks that a
# specific diagnostic, not merely a nonzero process status, resulted.
MUTATIONS = {
    "exchange runtime values": ("fmt(val.v,m)", "fmt(v.numbers[id===12?51:id===51?12:id].values[m.id].v,m)", "b.v"),
    "round down": ("fmt(val.v,m)", "(id===51?'34.1':fmt(val.v,m))", "b.v"),
    "extra green": ("green?' best'", "true?' best'", "best"),
    "missing green": ("green?' best'", "false?' best'", "best"),
    "green for another measure": ("includes(m.id)", "includes('wait')", "best"),
    "missing line": ("for(const r of present)", "for(const r of present.slice(1))", "table lines"),
    "duplicate line": ("for(const r of present)", "for(const r of present.concat(present.slice(0,1)))", "table lines"),
    "reversed runtimes": ("const rt=allowed.filter", "const rt=allowed.slice().reverse().filter", "data-runtime"),
    "other view": ("let id=ref(c,m)", "let id=c?.show?.latest?.[m.id]", "data-number"),
    "other day": ("one?'':date(n,v)", "one?'':date(v.numbers[31],v)", "small release, day"),
    "invented estimate": ("stamp].filter(Boolean)", "stamp,val.how==='estimate'?'estimate':''].filter(Boolean)", "small release, day, beside"),
    "dash for sentence": ("esc(why(c,m))", "w.dash", "why title"),
    "missing detail": ("const n=v.numbers[id], on", "if(id===16) continue; const n=v.numbers[id], on", "detail 16 count"),
    "unknown field": (",extras(n),", ",'',", "unknown field"),
    "left out": ("of left)", "of left.slice(0,1))", "data-left lines"),
    "thousands": ("return f.format(n);", "return f.format(n).replaceAll(',', '');", "b.v"),
    "tie down": ("fmt(val.v,m)", "(val.v===10.25?'10.2':fmt(val.v,m))", "b.v"),
    "wrong year": ("one?'':date(n,v)", "one?'':date(n,v).replace('2025','2026')", "small release, day"),
    "raw HTML": ("esc(n.text)", "n.text", "notes[0].text"),
    "empty choice": ("filter(x=>present.has(x.id))", "filter(x=>k==='machine'||present.has(x.id))", "machine choices"),
    "wrong pressed": ("active=x.id===s[k]", "active=x.id!==s[k]", "pressed"),
    "lost address view": ("return p.size", "p.delete('view'); return p.size", "address"),
    "short columns": ("for(const t of rt) out+=place", "for(const t of rt.slice(1)) out+=place", "places in line"),
    "empty": ("return out;", "return '';", "0 places compared"),
    "wrong row": ("a='<td data-row=\"'+r.id", "a='<td data-row=\"'+String(999)", "data-row"),
    "no beside": ("notes.some(o=>!o.letter)", "false", "place button"),
    "words of another measure": ("!x.measure||x.measure===m.id", "true", "place title"),
    "wrong release": ("release=n.label||brief(n.release)", "release='v0.0'", "small release"),
    "whole release": ("release=n.label||brief(n.release)", "release=n.release", "small release"),
    "release without its title": ("esc(whole)", "''", "place title"),
    "digits cut short": ("x.slice(0,9)", "x.slice(0,7)", "small release"),
    "wrong one day heading": ("const when=daysAt[r.id]", "const when=one?'':daysAt[r.id]", "line day"),
    "dash before the words": ("w.dash+'</td>'", "w.dash+esc(why(c,m))+'</td>'", "empty place"),
    "missing detail mark": ("on=v.measures.filter(x=>c.show?.[s.view]?.[x.id]===id)", "on=[]", "data-shown"),
    "extra detail mark": ("on=v.measures.filter(x=>c.show?.[s.view]?.[x.id]===id)", "on=v.measures", "data-shown"),
    "mark without its words": ("w.shown+' · '", "''", "mark"),
    "detail settings": ("esc(obj(n.settings))", "''", "settings"),
    "detail context": ("n.context??'',draft", "4096,draft", "context"),
    "bad range": ("'–'+fmt(y.high,x)", "'–12345'", "detail 12 size"),
    "detail runs": ("n.runs??'',esc", "1001,esc", "detail 12 runs"),
    "detail file": ("link(file.link,file.name)", "'other.bin'", "detail 12 file"),
    "detail bits": ("esc(file.bits||'')", "'8'", "detail 12 bits"),
    "no command": ("esc(n.command)", "''", "detail 12 command"),
    "no number note": ("...(n.notes||[])", "...[]", "detail 12 note"),
    "bad model heading": ("long40(model.label)", "'missing'", "model heading"),
    "wrong runtime headings": ("t.label.split(' ')", "['Another']", "runtime headings"),
    "lost open ids": ("return p.size", "p.delete('open'); return p.size", "address"),
    "unselected option": ("active?' selected'", "false?' selected'", "processor pressed"),
    # Contract 2
    "drop All": ("list.unshift({id:'*',label:'All'})", "void 0", "machine choices"),
    "missing heading": ("<table data-part=", "<table data-other=", "data-part tables"),
    "wrong heading": ("esc(a.label)+' · '", "'wrong · '", "data-part label"),
    "line in wrong part": ("const part=pool.filter", "const part=rows.filter", "table lines"),
    "repeat model": ("last!==model.id?", "true?", "model heading"),
    "removed layout": ("out+=tag('h1'", "out+='<button data-set=\"layout:columns\"></button>'+tag('h1'", "layout control"),
    "pair winner lost when sorted": ("pair?c.best_in?.[s.compare]", "pair&&!s.sort?c.best_in?.[s.compare]", "best_in"),
    "source of the page lost": ("esc(v.made.source)+", "", "made saw"),
    "wrong pair winner": ("pair?c.best_in?.[s.compare]", "pair?c.best", "best_in"),
    "use pair for first": (":c.best)?.", ":c.best_in?.ab)?.", "best saw"),
    "empty compare": ("c.runtimes.every(has)", "true", "compare choices"),
    "extra pair column": ("pair.includes(t.id)", "true", "places in line"),
    "extra pair row": ("pair.some(id=>r.cells[id]?.all.length)", "true", "table lines"),
    "change release order": ("esc(n.label||n.release)+')'", "esc(v.numbers[id===c.from?c.to:c.from].release)+')'", "change 0 releases"),
    "change values": ("fmt(value,get('measure'", "fmt(0,get('measure'", "change 0 values"),
    "change percent": ("c.percent.toFixed", "(20).toFixed", "change 0 percent"),
    "change percent before rounding": ("c.percent<9.95", "c.percent<10", "change 1 percent"),
    "change measure": ("label('measure',c.measure),", "", "change 0 measure"),
    "change without an arrow": ("values.join(' → ')", "values.join(' ')", "change 0 values"),
    "change direction": ("'%',esc(c.word||c.way)", "'%','faster'", "change 0 way"),
    "change condition": ("concat('model','condition')", "concat('model')", "change 0 condition"),
    "change machine": ("all?['machine','processor']", "all?['processor']", "change 0 machine"),
    "change processor": ("all?['machine','processor']", "all?['machine']", "change 0 processor"),
    "change order": ("s.changes?buttons", "s.changes?buttons.match(/<button.*?<\\/button>/g).reverse().join('')", "data-change lines"),
    "change count": ("slow+' worse", "(slow+1)+' worse", "changes counts"),
    "change summary closed": ("if(buttons)", "if(buttons&&s.changes)", "changes counts"),
    "change list closed": ("s.changes?buttons", "true?buttons", "data-change lines"),
    "change model": ("concat('model','condition')", "concat('condition')", "change 0 model"),
    "change runtime": ("label('runtime',c.runtime)", "'other'", "change 0 runtime"),
    "column position": ("'Context','Draft'", "'Draft','Context'", "detail headings"),
    "condition column": ("'Release','Day'", "'Release','Condition','Day'", "detail headings"),
    "draft object": ("esc(obj(rest))", "''", "detail 12 draft"),
    "draft link": ("link(url,name)", "name", "draft link"),
    "draft string": ("esc(n.draft??w.dash)", "w.dash", "detail 15 draft"),
    "file mark": ("short(file.mark||'')", "''", "detail 12 file"),
    "session": ("let {runtime,release", "let {session,runtime,release", "unknown field session"),
    "sources": ("x=x.length", "x=x.length+1", "sources count"),
    "known list": ("x[a]==='name'", "true", "known bits"),
    "no known name": ("x[a]==='name'", "false", "unknown field known"),
    "raw field": ("w.fields[k]||k", "k", "unknown field session"),
    "shown wrong label": ("on.map(x=>esc(x.label))", "on.map(x=>'Other')", "mark"),
    "shown extra label": ("on.map(x=>esc(x.label))", "on.map(x=>esc(x.label)).concat('Size')", "mark"),
    "sources list": ("x=x.length", "x=x.join(', ')", "sources count"),
    "missing record link": ("record(n.source));", "w.record);", "source link"),
    "missing history": ("points.length<2", "true", "data-history pictures"),
    "history without series": ("c.history||[]", "c.history||[15,16]", "data-history pictures"),
    "history runtime": ("'<figure>'+esc(t.label)", "'<figure>'", "history runtime"),
    "history backwards": (".reverse();", ";", "history points"),
    "history point": ("y=100-80", "y=(id===15?110:100)-80", "height / zero scale"),
    "history origin": ("y=100-80", "y=90-80", "height / zero scale"),
    "history label": ("fmt(val(id),m)", "'42.0'", "history value"),
    "history short release": ("esc(v.numbers[id].label||brief(v.numbers[id].release,12))", "esc(v.numbers[id].release.slice(0,2))", "history release"),
    "history collision": ('y="115"', 'y="\'+(y-5)+\'"', "history overlapping texts"),
    "open order": ("notes.map(esc)", "notes.slice().reverse().map(esc)", "open sentences"),
    "open another view": ("r.open?.[s.view]||[]", "[...(r.open?.[s.view]||[]),'Old result']", "open other view"),
    "listed false": ("cond.listed===false", "false", "unlisted"),
    "left closed": ("if(s.left)", "if(true)", "data-left lines"),
    "left count": ("+launches+", "+(launches+1)+", "left_out count"),
    "left other machine": ("filter(x=>fit(x,s,v.rows)&&", "filter(x=>", "data-left lines"),
    "left search": ("fit(x,s,v.rows)&&found(x.model)", "fit(x,s,v.rows)", "left_out count"),
    "left order": ("(a,b)=>b.sum-a.sum", "(a,b)=>a.sum-b.sum", "data-left lines"),
    "left why": ("esc(n.why)", "'different'", "left_out[0].why"),
    "left what": ("esc(n.what)", "'different'", "left_out[0].what"),
    "title": ("v.title||w.title", "w.title", "title saw"),
    "legend": ("v.legend||''", "''", "legend saw"),
    "about": ("get('view',s.view).about", "v.views[0].about", "view about"),
    "query writer": ("p.size?'#'", "p.size?'?'", "address fragment"),
    "default parameter": ("return p.size", "p.set('task',s.task); return p.size", "address parameters"),
    "lost left": ("return p.size", "p.delete('left'); return p.size", "address parameters"),
    "lost changes": ("return p.size", "p.delete('changes'); return p.size", "address parameters"),
    "all read as open": ("s.changes='all';", "s.changes=true;", "changes saw"),
    "all written as open": ("return p.size", "if(s.changes==='all') p.set('changes','1'); return p.size",
                            "address parameters"),
    "lost star": ("return s;\n}", "if(!p.has('machine')) s.machine=v.machines[0].id; return s;\n}", "address"),
    "picture without the whole release": ("<title>'+esc(v.numbers[id].release)", "<title>'+esc('')", "history release title"),
    "drop hidden": ("s.open=(p.", "s.open=s.find?[]:(p.", "open saw"),
    "retain foreign": ("r.id===id&&fit(r,s)", "r.id===id", "open saw"),
    "unidentified value": ('<b class="v', '<b class="other', "b.v"),
    # Contract 3
    "All last": ("list.unshift(", "list.push(", "machine choices"),
    "processor independent of machine": ("const present=new Set(rows.map", "const present=new Set(v.rows.map", "processor choices"),
    "extra unmeasured choice": ("single=v.measures.filter(x=>offered.has(x.id))", "single=v.measures", "measure choices"),
    "together last": ("[...groups,...single]", "[...single,...groups]", "measure choices"),
    "first draw ignores defaults": ("choices(v,input);", "choices(v,Object.keys(input).length?input:{view:'fast'});", "view pressed"),
    "missing table": ("if(!part.length)", "if(a.id==='phone'||!part.length)", "data-part tables"),
    "exchanged tables": ("for(const a of v.machines)", "for(const a of v.machines.slice().reverse())", "data-part tables"),
    "foreign runtime": ("rt=allowed.filter(t=>beforeSearch.some", "rt=allowed.filter(t=>rows.some", "runtime headings data-by"),
    "numberless column": ("rt=allowed.filter(t=>beforeSearch.some(r=>some(r,t)))", "rt=allowed.filter(t=>pool.some(r=>r.cells[t.id]))", "runtime headings data-by"),
    "no runtimes named below": ("if(empty.length) out+=", "if(false) out+=", "no numbers runtimes"),
    "wrong name below": ("empty.map(t=>esc(t.label)+because(t))", "empty.map(t=>'Core')", "no numbers runtimes"),
    "measure group id": ("data-group=\"'+m.id", "data-group=\"'+s.measure", "data-group headings"),
    "group without unit": ("esc(m.unit)", "''", "group unit"),
    "group without label": ("esc(m.label)+' <small>'+esc(m.unit)", "'<small>'+esc(m.unit)", "group label"),
    "wrong sort measure": ("data-by=\"'+m.id", "data-by=\"'+ms[0].id", "runtime headings data-by"),
    "line id": ("data-line=\"'+r.id", "data-line=\"'+r.model", "table lines"),
    "detail state": ("aria-expanded=\"'+expanded", "aria-expanded=\"'+(!expanded)", "details button"),
    "short condition": ("long40(cond.label)", "'<b title=\"'+esc(cond.label)+'\">'+esc(cond.label.slice(0,31))+'…</b>'", "condition heading"),
    "wrong coverage": ("cov.join(' of ')", "'2 of 2'", "coverage"),
    "data measure": ("data-measure=\"'+m.id", "data-measure=\"'+s.measure", "data-measure"),
    "second group uses first values": ("fmt(val.v,m)", "fmt(n.values[ms[0].id]?.v??val.v,m)", "b.v"),
    "letter missing": ("+sup(codes)+star", "+''+star", "value letters"),
    "letter without words": ("+sup(codes)+star", "+sup(codes.length?codes:['x'])+star", "value letters"),
    "obsolete place button": ("+sup(codes)+star", "+sup(codes)+star+'<button>*</button>'", "place button"),
    "short title": ("whole=[n.release", "whole=[brief(n.release)", "place title"),
    "extra text": ("stamp].filter(Boolean)", "stamp,'more'].filter(Boolean)", "small release, day, beside"),
    "other measure reason": ("esc(why(c,m))", "esc(why(c,{id:'size'}))", "why title"),
    "data why absent": (" data-why title=", " title=", "data-why"),
    "folded line visible": ("!folded(r)||s.others", "true||s.others", "table lines"),
    "no-value row not folded": ("(pair?!both(r):!allowed.some(t=>some(r,t)))", "(pair?!both(r):false)", "folded count"),
    "a line with one of the two": ("pair.every(id=>has", "pair.some(id=>has", "data-part tables"),
    "table without both drawn": ("if(pair&&!present.length) {", "if(false) {", "data-part tables"),
    "tables without both not named": ("if(apart.length) out+=", "if(false) out+=", "tables only named"),
    "lines without both counted wrong": ("alone+=part.length", "alone+=1+part.length", "lines without both"),
    "short mark without the whole": ("'<i title=\"'+esc(x)", "'<i title=\"'+esc(x.slice(0,9))", "whole mark"),
    "short name without the whole": ("'<b title=\"'+esc(x)", "'<b title=\"'+esc(x.slice(0,9))", "whole name in a title"),
    "name cut too early": ("esc(x.slice(0,most-1))+'…</b>'", "esc(x.slice(0,most-11))+'…</b>'", "model heading"),
    "range that says the value again": ("range===fmt(y.v,x)+'–'+fmt(y.v,x)", "false", "no range that says the value again"),
    "fields counted wrong": ("lines.length+' fields</summary>'", "(lines.length+1)+' fields</summary>'", "more count"),
    "folded count ignores search": ("hidden=part.filter", "hidden=(s.find?pool:part).filter", "folded count"),
    "folded count with an opened line": ("folded(r)&&!s.open.includes(r.id)", "folded(r)", "folded count"),
    "reason of no numbers lost": ("esc(t.label)+because(t)", "esc(t.label)", "no numbers reason"),
    "reason of one place for all": ("said.size!==1||!only", "!only", "no numbers reason"),
    "long reason without the whole": ("'<b title=\"'+esc(only)+'\">('", "'<b>('", "no numbers reason whole in a title"),
    "cut name nowhere whole": ("'<p data-whole>'", "'<p>'", "whole names in the details"),
    "year of a day near the page's": ("Math.abs(new Date(v.made.at.slice(0,10))-new Date(n.day.slice(0,10)))<300*864e5",
                                      "n.day.slice(0,4)==v.made.at.slice(0,4)", "small release, day"),
    "others loses a line": ("!folded(r)||s.others", "!folded(r)||(s.others&&r.id!=='r3')", "table lines"),
    "folded state": ("aria-pressed=\"'+s.others", "aria-pressed=\"'+(!s.others)", "folded pressed"),
    "fold control absent": ("if(hidden) out+=", "if(false) out+=", "folded buttons"),
    "missing folded details": ("if(expanded) out+=", "if(expanded&&!folded(r)) out+=", "table lines"),
    "search ignores punctuation only": ("includes(fold(s.find))", "includes(s.find)", "data-part tables"),
    "wrong details origin": ("data-details=\"'+r.id", "data-details=\"'+r.condition", "table lines"),
    "pictures after numbers": ("+pics+more+'</tbody></table>'", "+more+'</tbody></table>'+pics", "detail parts order"),
    "about wrong runtime": ("data-about=\"'+r.id+' '+t.id", "data-about=\"'+r.id+' '+r.id", "about runtimes"),
    "about no reason": ("else add(reasons,why(c,m),m);", "else if(t.id!=='a') add(reasons,why(c,m),m);", "about runtimes"),
    "about other measure": ("...sorted,...reasons", "...sorted,...reasons,['a cooler run is faster',[]]", "about words and reasons"),
    "about other view": ("items.join(' · ')", "items.join(' · ')+' · older release'", "about words and reasons"),
    "about missing measure label": ("names.length<ms.length?", "false?", "about words and reasons"),
    "about sentence cut": ("add(reasons,why(c,m),m)", "add(reasons,'No reason',m)", "about words and reasons"),
    "second picture missing": ("for(const m of ms) pics", "for(const m of ms.slice(0,1)) pics", "data-history pictures"),
    "picture missing measure": ("esc(m.label)+'<svg", "''+'<svg", "history measure"),
    "detail column with no number": ("const cols=v.measures.filter(", "const cols=v.measures; void v.measures.filter(", "detail headings"),
    "from for up to": ("'up to '+fmt", "'from '+fmt", "detail 12 rate"),
    "up to for from": ("'from '+fmt", "'up to '+fmt", "detail 12 wait"),
    "nested value lost": ("obj(x,prefix+k+'.')", "''", "detail 12 settings"),
    "nested prefix lost": ("obj(x,prefix+k+'.')", "obj(x)", "detail 12 settings"),
    "null shown literally": ("prefix+k+' '+(x??w.dash)", "prefix+k+' '+(x??'null')", "detail 12 settings"),
    "null command": ("</button>':'not recorded',", "</button>':'null',", "detail 15 command"),
    "long text cut for good": ("</summary>'+esc(text)", "</summary>'+esc(text.slice(0,80))", "unknown field observer"),
    "path as link": ("source?.startsWith('https://')", "source", "detail 15 source link or path"),
    "notes before words": ("...(n.words||[]),...(n.notes||[])", "...(n.notes||[]),...(n.words||[])", "detail 12 note"),
    "shown limited to group": ("on=v.measures.filter", "on=ms.filter", "data-shown"),
    "sort by first measure": ("const by=get('measure',s.by)", "const by=ms[0]", "table lines sorted by wait"),
    "sort equal backwards": ("(value(x)-value(y))*(by.better==='low'?1:-1)", "(value(x)-value(y))*(by.better==='low'?1:-1)||-1", "table lines sorted"),
    "sort absent runtime": ("if(rt.some(t=>t.id===s.sort))", "if(s.sort&&!rt.some(t=>t.id===s.sort)) present.reverse(); else if(s.sort)", "table lines sorted"),
    "sort two buttons": ("s.sort===t.id&&s.by===m.id", "s.sort===t.id", "active sort"),
    "sort no button": ("s.sort===t.id&&s.by===m.id", "false", "active sort"),
    "differs count": ("v.differs.length-named.length", "v.differs.length+1-named.length", "differs count"),
    "differs missing line": ("v.differs.forEach", "v.differs.slice(1).forEach", "data-differ lines"),
    "differs view": ("['runtime','measure','view']", "['runtime','measure']", "differ 0 view"),
    "differs model": ("['machine','processor','model','condition']", "['machine','processor','condition']", "differ 0 model"),
    "differs text": ("esc(d.text)", "'wrong'", "differ 0 text"),
    "left launches": ("a+(x.launches??1)", "a+1", "left_out count"),
    "left individual launches": ("n.launches>=2?", "false?", "left_out[0].launches"),
    "address others": ("return p.size", "p.delete('others'); return p.size", "address parameters"),
    "address by missing": ("p.set('by',s.by)", "void 0", "address parameters"),
    "address by default": ("s.by&&s.by!==ms[0].id", "s.by", "address parameters"),
    "wrong sort on read": ("return s;\n}", "s.by=''; return s;\n}", "by saw"),
    "wrong others on read": ("['changes','left','others']", "['changes','left']", "others saw"),
}


ADDITIONS = {
    # Check short release labels and full release names in cells, tooltips, history, details and changes.
    "cut label": ("release=n.label||", "release=n.label?.slice(0,9)||", "small release"),
    "label title": ("whole=[n.release", "whole=[n.label||n.release", "place title"),
    "label history": ("v.numbers[id].label||brief", "brief", "history release"),
    "label hidden in More": ("release,label,day", "release,day", "more extra lines"),
    "label replaces release": ("+esc(n.release),date", "+esc(n.label||n.release),date", "detail 12 release"),
    "label in changes": ("esc(n.label||n.release)+')'", "esc(n.release)+')'", "change 0 releases"),
    # Check the wording of each change and the counts for each runtime.
    "memory slower": ("esc(c.word||c.way)", "c.way", "change 0 word"),
    "better for worse": ("slow+' worse'", "slow+' better'", "changes counts"),
    "anonymous changes": ("esc(t.label)+': '+[slow", "''+[slow", "changes counts"),
    # Count and list omitted launches only for the selected runtimes.
    "third counted": ("const launches=left.reduce", "const launches=(pair?v.left_out:left).reduce", "left_out count"),
    "third listed": ("if(s.left) for(const n of left)", "if(s.left) for(const n of (pair?[...left,{...v.left_out[0],i:0}]:left))", "data-left lines"),
    # Check percentage gaps, sorting and the sort parameters in the URL.
    "gap sign": ("g.pct>0?'+':'−'", "g.pct>0?'':''", "gap percentage"),
    "gap base": ("Math.abs(g.pct)", "Math.abs(g.pct/(1+g.pct/100))", "gap percentage"),
    "gap rival": ('data-to="\'+g.to', 'data-to="\'+999', "gap rival"),
    "gap column always": ("ms.filter(m=>present.some(r=>gap(r,m)))", "ms", "data-sort and gaps"),
    "gap first name": ("label('runtime',own)+' vs '", "'vs '", "gap heading"),
    "gap pair name": ("pair?label('runtime',pair[1])", "pair?'Other'", "gap heading"),
    "gap release": ("amount=rel(rival)+': '+amount", "amount=amount", "gap caption"),
    "gap file": ("?'other file':date", "?'same file':date", "gap caption"),
    "gap day": ("'other file':date(rival,v)", "'other file':'unknown'", "gap caption"),
    "gap tied": ("tie?' · counted", "false?' · counted", "gap title"),
    "gap reversed": ("score(x)-score(y)", "score(y)-score(x)", "table lines sorted"),
    "gap address": ("return p.size", "if(s.sort==='*') p.delete('sort'); return p.size", "address parameters"),
    "gap fallback": ("if(!gaps.some(m=>m.id===s.by))", "if(false)", "by saw"),
    "gap lost on read": ("return s;\n}", "if(s.sort==='*') s.sort=''; return s;\n}", "sort saw"),
    # Check when the 'under' field folds a row and how folded rows are counted.
    "first reply shown": ("if(!under) return false", "if(under||!under) return false", "table lines"),
    "only runtime lost": ("if(!under) return false", "if(!under) return false; if(r.id==='r13') return true", "table lines"),
    "usual absent": ("here.length===1||usual.some(x=>x.condition===under)", "true", "table lines"),
    "exempt single": ("here.length===1||usual.some", "false||usual.some", "folded count"),
    "ignore others": ("!folded(r)||s.others", "!folded(r)||(s.others&&r.id!=='r10')", "table lines"),
    "first reply counted": ("folded(r)&&!s.open", "folded(r)&&r.id!=='r10'&&!s.open", "folded count"),
    # Check header links, missing range endpoints and the records field.
    "missing link": ("(v.links||[]).map", "(v.links||[]).slice(1).map", "head links"),
    "wrong link": ("esc(x.link)", "esc('https://example.org/bad')", "head links"),
    "unknown from": ("if(y&&range===", "if(y?.low===null&&y.high===null) range='from null'; if(y&&range===", "detail 51 rate without range"),
    "unknown zero": ("if(y&&range===", "if(y?.low===null&&y.high===null) range='0–0'; if(y&&range===", "detail 51 rate without range"),
    "raw records": ("w.fields[k]||k", "k==='records'?k:w.fields[k]||k", "unknown field records"),
    "lost records": ("if(k==='sources')", "if(k==='records') return ''; if(k==='sources')", "unknown field records"),
    # Check build variants, counts of differences, unlisted runtimes and links in notes.
    "variant missing": ("esc(c.variant||'')", "''", "change 0 variant"),
    "variant shown": ("c.shown===false", "false", "change 0 word and shown"),
    "unordered count": ("u.numbers+' of '", "(1+u.numbers)+' of '", "unordered sentence"),
    "unordered closed": ("if(buttons&&s.changes)", "if(buttons)", "unordered count"),
    "unordered foot": ("if(!buttons) out+=unordered", "if(false) out+=unordered", "unordered count"),
    "duplicate difference cell": ("count(cells,'cell')", "count(named.length,'cell')", "differs count"),
    "other difference omitted": ("count(free,cells?", "count(0,cells?", "differs count"),
    "unlisted heading": ("t.listed===false?", "false?", "unlisted runtime title"),
    "unlisted counts": ("cov.join(' of ')", "(r.id==='r13'?'3 of 3':cov.join(' of '))", "coverage"),
    "unsafe link": ("n.link?.startsWith('https:')", "n.link", "notes[1] link"),
    "note unlinked": ("n.link?.startsWith('https:')", "false", "notes[0] link"),
    # Check the legend, superscript letters and explanations for the selected pair of runtimes.
    "head twice": ("+legend()+footnotes", "+legend()+legend()+footnotes", "data-said count"),
    "wrong first letter": ("i=marks.size+1", "i=marks.size+2", "value letters"),
    "extra letter": ("+sup(codes)+star", "+sup([...codes,'x'])+star", "value letters"),
    "third inside a word": ("const t=speaks(part)", "const t=who(part)", "title"),
    "last name in a word": ("sort((y,z)=>y.i-z.i)", "sort((y,z)=>z.i-y.i)", "title"),
    "words of the pair lost": ("...(pair&&c.beside_in", "...(false&&c.beside_in", "title"),
    "words of the pair everywhere": ("...(pair&&c.beside_in?.[s.compare]", "...(c.beside_in?.ab", "title"),
    "refusal unsaid": ("const kept=r.refused?.[s.compare]", "const kept=null&&r.refused?.[s.compare]", "gap empty"),
    "refusal without a reason": ("title=\"'+esc(kept.join(' · '))", "title=\"'+esc(kept[0])", "gap reasons"),
    "refusal for another reason": ("title=\"'+esc(kept.join(' · '))", "title=\"'+esc((r.open?.[s.view]||[]).join(' · '))", "gap reasons"),
    "known model unknown": ("v.rows.some(r=>found(r.model))?'This", "false?'This", "search sentence"),
    "left nowhere offered": ("||rows&&!rows.some(x=>x[k]===r[k])", "", "left"),
    "letters turned round": ("a<b?-1:1", "a<b?1:-1", "value letters"),
    "unnamed other": ("move?name.slice(speaker.label.length+2):name", "speaker?name.slice(speaker.label.length+2):name", "data-mark text"),
    "letter before name": ("sup([code])+' '+esc(text)", "esc(text)+' '+sup([code])", "data-mark text"),
    "other in head again": ("move?name.slice(speaker.label.length+2):name", "name", "value letters"),
    # Check table notes, unnamed drafts, model order and links to other tasks.
    "note both views": ("&&n.table.one_day===!!one", "", "table notes"),
    "note also at foot": ("if(!n.table) out+=", "if(true) out+=", "table note at foot"),
    "draft invented name": ("name?link(url,name):''", "name?link(url,name):'Unknown'", "draft without name"),
    "draft fields lost": ("esc(obj(rest))", "(name?esc(obj(rest)):'')", "draft without name"),
    "solo first": ("paired.has(y.model)-paired.has(x.model)", "paired.has(x.model)-paired.has(y.model)", "table lines"),
    "no divider": ("if(lonely&&!s.sort&&paired.has(last)", "if(false&&paired.has(last)", "table lines"),
    "wrong next task": ('data-task="\'+task.id', 'data-task="\'+s.task', "no numbers task buttons"),
    "missing next task": ("see?'. See '+see", "false?'. See '+see", "no numbers task buttons"),
    # Check notes in Details, clauses about other runtimes and which value each note describes.
    "detail outside title": ("...words(c,m).map", "...words(c,m).filter(x=>!x.details).map", "place title"),
    "detail below": ("filter(x=>!x.details)", "filter(x=>true)", "place button"),
    "detail missing": ("of words(c,m)) add(texts", "of words(c,m).filter(x=>!x.details)) add(texts", "about words"),
    "third after semicolon": ("include=pair.includes( t.id )", "include=true", "place title"),
    "surviving clause lost": ("return include;", "return include&&!named;", "place title"),
    "owner omitted": ("descriptions[move?other:key]", "descriptions[key]", "value letters"),
    "owner swapped": ("const speaker=who(name)", "const speaker=who(name)?t:null", "value letters"),
    # Check estimates outside the range, detail columns, search links, short captions and hidden columns.
    "estimate dropped": ("return y?fmt(y.v,x)", "return y&&y.v!==123?fmt(y.v,x)", "detail 51 wait"),
    "outside bounds dropped": ("if(y&&range===", "if(y?.v===123) range=''; if(y&&range===", "detail 51 wait"),
    "all measures first": ("...chosen.map(x=>x.label)", "...cols.map(x=>x.label)", "detail headings"),
    "command last": ("'Bits','Command','Settings'", "'Bits','Settings','Command'", "detail headings"),
    "search order": ("links.slice(0,6)", "links.slice(0,6).reverse()", "search places"),
    "wrong destination": ("esc(url||'#')", "'#task=photo&machine=phone'", "search address"),
    "lost search links": ("links.slice(0,6)", "links.slice(0,0)", "search places"),
    "wrong nowhere": ("No table has a model of this name.", "No results.", "search sentence"),
    "long caption": ("+' '+esc(text)+'</p>'", "+' '+esc([...texts][0])+'</p>'", "data-mark text"),
    "second wording lost": ("[...texts].join(' \u00b7 ')", "[...texts].slice(0,1).join(' \u00b7 ')", "letter title"),
    "short in title": ("...words(c,m).map(x=>x.text+tail(x))", "...words(c,m).map(x=>(x.short||x.text)+tail(x))", "place title"),
    "short named below": ("const name=x.short?trimWord(x.short):x.text", "const name=x.short&&who(x.short)?x.text:x.short?trimWord(x.short):x.text", "data-mark text"),
    "all dash column": ("rt=allowed.filter(t=>beforeSearch.some(r=>some(r,t)))", "rt=[...full]", "runtime headings data-by"),
    "other measurements unmentioned": ("!rt.includes(t)&&pool.some", "!rt.includes(t)&&!full.includes(t)&&pool.some", "no numbers runtimes"),
    "other numbers lost": ("out+=details(r,full,width)", "out+=details(r,rt,width)", "detail order"),
    "orphan word": ("named&&!retained?'':", "false?'':", "place title"),
}
SMOKE = {"round down", "group without unit", "missing green", "no beside", "wrong release",
         "other day", "change values", "folded line visible", "gap sign", "history backwards",
         "missing detail", "lost address view"}
SHORT = "--short" in sys.argv


# What the big table cannot show stands in the small one of few().
FEW = {
    "name inside a name": ("'[^A-Za-z0-9_-]'+t.label", "'.'+t.label", "title"),
    "alone above two": ("if(lonely&&!s.sort", "if(!s.sort", "table lines"),
    "note above no line": ("if(present.length&&n.table?", "if(n.table?", "table notes"),
    "pair kept in vain": ("compare:stays?s.compare:'all'", "compare:s.compare", "search comparison"),
    "reset unsaid": ("(stays?'':' ('+esc(get('compare','all').label)+')')", "''", "search places"),
    "left without launch hidden": ("if(left.length) out+=toggle('left'", "if(launches) out+=toggle('left'", "left toggle"),
    "left zero counted": ("(launches?' ('+launches+')':'')", "' ('+launches+')'", "left_out caption"),
    "left zero reason counted": ("(sum?' ('+sum+(sum===1?' launch':' launches')+')':'')", "' ('+sum+(sum===1?' launch':' launches')+')'", "why and launch count"),
    "lost inline letter": ("filter(x=>!x.details)", "filter(x=>x.head)", "place button"),
}


def stalled_inspection(job):
    checker.time.sleep(15)


class PrintedTest(unittest.TestCase):
    def test_a_name_that_another_one_begins_with(self):
        packages = {"runner-extra": "0.20.0", "runner": "1.32.0", "runner-extra-web": "0.6.0"}
        line = ": " + ", ".join(f"{k} {v}" for k, v in packages.items())
        self.assertTrue(checker.shows_value(line, packages, "—"))
        self.assertFalse(checker.shows_value(line, dict(packages, runner="0.20.0"), "—"))

    def test_heading_uses_shown_prompt_clocks(self):
        for orders in (True, False):
            view = dict(fixture(), orders=orders)
            view["measures"].append(dict(id="ttft_ms", label="Token", digits=0,
                                         first_text=dict(label="Text"), mixed_clocks=dict(label="Either")))
            view["numbers"]["71"]["first_text"] = True
            row = view["rows"][0]
            row["cells"] = {"b": dict(all=[71, 41], show=dict(latest=dict(ttft_ms=71), fast=dict(rate=41)))}
            cat = checker.Catalogue(view)
            self.assertEqual(cat.clock_measures([row])["ttft_ms"]["label"], "Text")
            row["cells"]["b"]["show"]["fast"]["prefill_tps"] = 41
            self.assertEqual(cat.clock_measures([row])["ttft_ms"]["label"], "Either")

    def test_steps(self):
        measure = dict(id="rate", digits=[[99.95, 0], [9.995, 1], [0, 2]])
        cases = ((9.994, "9.99"), (9.995, "10.0"), (99.94, "99.9"),
                 (99.95, "100"), (999.95, "1,000"), (0, "0.00"),
                 (-9.995, "-10.0"), (1234.5, "1,235"))
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(checker.printed(value, measure), (expected,))

    def test_fixed_digits(self):
        self.assertEqual(checker.printed(1234.5, dict(id="rate", digits=2)), ("1,234.50",))
        self.assertEqual(checker.printed(0, dict(id="rate", digits=100)), ("0." + "0" * 100,))

    def test_other_steps(self):
        measure = dict(id="rate", digits=[[10.01, 4], [0, 2]])
        for value, expected in ((10.009, "10.01"), (1234.5, "1,234.5000")):
            with self.subTest(value=value):
                self.assertEqual(checker.printed(value, measure), (expected,))

    def test_faults_name_the_measure(self):
        invalid = ({}, {"digits": None}, {"digits": True}, {"digits": "2"},
                   {"digits": 1.5}, {"digits": -1}, {"digits": 101},
                   {"digits": []}, {"digits": [[2], [0, 2]]},
                   {"digits": [["2", 1], [0, 2]]}, {"digits": [[2, 1]]},
                   {"digits": [[-1, 1], [0, 2]]},
                   {"digits": [[1, 1], [2, 1], [0, 2]]},
                   {"digits": [[1, 1], [1, 2], [0, 3]]},
                   *({"digits": [[0, count]]} for count in (True, "2", 1.5, -1, 101)))
        for fields in invalid:
            with self.subTest(fields=fields):
                data = fixture()
                data["measures"].append(dict(id="unused", label="Unused", **fields))
                with self.assertRaisesRegex(ValueError, "unused.*digits"):
                    checker.Catalogue(data)


class SameDay(unittest.TestCase):
    def setUp(self):
        view = self.view = plain_table()
        view["views"] = fixture()["views"]
        view["views"][0]["pick"] = "newest"
        # The second line keeps Bolt's column in the table.
        view["rows"] = view["rows"][:2]
        for row in view["rows"]:
            row["day"] = "2026-12-27"
            for cell in row["cells"].values():
                cell["show"]["same"] = cell["show"]["latest"].copy()
        self.row = view["rows"][0]
        bolt = self.row["cells"]["b"]
        del bolt["show"]["same"]
        bolt["why"]["same"] = "Not measured that day"
        self.numbers = {t: view["numbers"][str(cell["all"][0])] for t, cell in self.row["cells"].items()}
        self.numbers["b"]["values"]["decode_tps"]["v"] = 12
        self.numbers["b"]["values"]["wait"]["v"] = 1234.5
        self.words = json.loads(CHECK.with_name("words.json").read_bytes())

    def test_present_and_absent(self):
        for core, bolt, reasons, green in (
                (99, 120, {}, ""), (99, 103, {}, "ac"), (97.85, 103, {}, "ac"),
                (97.8499, 103, {}, "a"), (99, 101, {"a": "passes"}, ""),
                (99, 98, {}, "ac"), (99, 101, {"b": "passes"}, ""),
                (99, 99, {"b": "unchecked"}, "ac"), (99, 100, {"b": "unchecked"}, ""),
                (95, 103, {"c": "unchecked"}, "")):
            with self.subTest(core=core, bolt=bolt, reasons=reasons):
                for t, speed in (("a", 100), ("c", core), ("b", bolt)):
                    num = self.numbers[t]
                    num["values"]["decode_tps"]["v"] = speed
                    num["uncoloured"] = [reasons[t]] if t in reasons else []
                cat = checker.Catalogue(self.view)
                self.assertEqual(checker.green_runtimes(cat, self.row, "same", "bac"), set(green))
                self.assertEqual(checker.green_runtimes(cat, self.row, "same", "ab"), set())

    def test_absent_without_column(self):
        self.view["rows"] = [self.row]
        self.view["compares"].append(dict(id="ac", label="Arc v Core", runtimes=["a", "c"]))
        for choice, green in (("all", 0), ("ac", 2)):
            with self.subTest(compare=choice):
                html = self.draw(view="same", colour=True, measure="decode_tps", compare=choice)
                self.assertNotIn('data-sort="b"', html)
                self.assertEqual(html.count('class="n best"'), green)
                report = self.inspect(html)
                self.assertEqual(report.count, 0, report.first)
        marks = checker.census(checker.Catalogue(self.view))["marks"]
        self.assertEqual({(t, c) for _, t, v, _, c in marks if v == "same"}, {("a", "ac"), ("c", "ac")})

    def test_folding(self):
        self.view["rows"][1]["condition"] = "d"
        self.numbers["b"]["values"]["decode_tps"]["v"] = 10
        for others in (False, True):
            with self.subTest(others=others):
                html = self.draw(view="same", colour=True, measure="decode_tps", others=others)
                self.assertEqual('data-sort="b"' in html, others)
                report = self.inspect(html)
                self.assertEqual(report.count, 0, report.first)
                self.assertEqual(report.asked["marks"], {("edge", "a", "same", "decode_tps", "all")})

    def test_switch_starts(self):
        latest, fast, same = self.view["views"]
        self.view["views"] = [latest, same, fast]
        self.view["rows"] = [self.row]
        # Delay keeps Bolt in the two-measure table, but not in Decode alone.
        bolt = self.row["cells"]["b"]
        for shown in ({}, {"wait": bolt["all"][0]}):
            with self.subTest(shown=shown):
                bolt["show"]["same"] = shown
                cat = checker.Catalogue(self.view)
                self.assertFalse(any(v == "same" for _, _, v, _, _ in checker.census(cat)["marks"]))
                _, start = checker.switch_starts(cat)
                self.assertEqual(start["view"], "fast")

    def test_first_newest_outside_same_day(self):
        latest, fast, same = self.view["views"]
        same["pick"] = fast["pick"] = "newest"
        self.view["views"] = [same, latest, fast]
        self.assertEqual(checker.green_runtimes(checker.Catalogue(self.view), self.row, "same", "bac"), set())
        report = self.inspect(self.draw(view="same", colour=True))
        self.assertEqual(report.count, 0, report.first)
        del latest["pick"], fast["pick"]
        self.assertEqual(checker.green_runtimes(checker.Catalogue(self.view), self.row, "same", "bac"), set("ac"))
        report = self.inspect(self.draw(view="same", colour=True))
        self.assertEqual(report.count, 0, report.first)

    def draw(self, **choices):
        cat = checker.Catalogue(self.view)
        checker.worker_init(cat, self.words)
        self.state = dict(cat.default, **choices)
        with tempfile.TemporaryFile() as output:
            checker.run_node(CHECK.parent, self.view, self.words, [self.state], [], output)
            return json.loads(output.readline())

    def inspect(self, html):
        return checker.inspect_state((self.state, json.dumps(html)))

    def test_wrong_greens(self):
        self.view["rows"] = [self.row]
        for mode, old, new in (("same", "n", "n best"), ("fast", "n best", "n")):
            with self.subTest(view=mode):
                html = self.draw(view=mode, colour=True, measure="decode_tps")
                report = self.inspect(html)
                self.assertEqual(report.count, 0, report.first)
                wrong = html.replace(f'class="{old}"><b class="v">9.5', f'class="{new}"><b class="v">9.5')
                report = self.inspect(wrong)
                self.assertEqual(report.kinds["green number"], 2, report.first)

    def test_old_title(self):
        for colour in (False, True):
            with self.subTest(colour=colour):
                html = self.draw(view="same", colour=colour, measure="both")
                report = self.inspect(html)
                self.assertEqual(report.count, 0, report.first)
                wrong = re.sub(r'title="Not measured that day[^"]*"', 'title="Not measured that day"', html)
                report = self.inspect(wrong)
                self.assertEqual(report.kinds, {"why title": 2})
                for value in ("12.0 tokens/s", "1,235 items"):
                    self.assertIn("Not measured that day. Latest: " + value + ".", " ".join(report.first))

    def test_title_full_stop(self):
        self.row["cells"]["b"]["why"]["same"] = "Not measured that day."
        html = self.draw(view="same", colour=False, measure="both")
        report = self.inspect(html)
        self.assertEqual(report.count, 0, report.first)
        wrong = html.replace("that day. Latest:", "that day.. Latest:")
        self.assertEqual(self.inspect(wrong).kinds, {"why title": 2})

    def test_less_green(self):
        html = self.draw(view="same", colour=True, measure="decode_tps")
        why = self.words["lessGreen"].format(view="Latest")
        line = f"<p data-less>{why}: Edge Quantized: Bolt, 12.0 tokens/s</p>"
        box = f"<div data-said>{line}</div>"
        self.assertIn(box, html)
        report = self.inspect(html)
        self.assertEqual(report.count, 0, report.first)
        required = checker.census(checker.Catalogue(self.view))
        self.assertEqual(required["less green"], {("edge", "b", "same", "all")})
        self.assertEqual(report.asked["less green"], required["less green"])
        missing = self.inspect(html.replace(box, ""))
        self.assertIn("data-less count", missing.kinds)
        self.assertIn("less green 0/1", checker.coverage(missing, required))
        for old, new in (("Bolt,", "Arc,"), ("12.0", "12.1"),
                         ("</p>", "; Single Quantized: Bolt, 10.0 tokens/s</p>")):
            with self.subTest(change=new):
                wrong = html.replace(line, line.replace(old, new))
                self.assertIn("data-less text", self.inspect(wrong).kinds)
        self.assertIn("data-less count", self.inspect(html + line).kinds)
        for view, colour, measure in (("same", False, "decode_tps"), ("same", True, "wait"),
                                      ("latest", True, "decode_tps")):
            with self.subTest(view=view, colour=colour, measure=measure):
                html = self.draw(view=view, colour=colour, measure=measure)
                self.assertEqual(self.inspect(html).count, 0)
                self.assertIn("data-less count", self.inspect(html + box).kinds)

    def test_less_tie(self):
        # Echo comes first, but only Bolt rules out green.
        self.numbers["b"]["values"]["decode_tps"]["v"] = 9.5
        self.view["numbers"]["0"] = dict(self.numbers["b"], runtime="e")
        self.numbers["b"]["uncoloured"] = ["unchecked"]
        self.view["runtimes"].insert(0, dict(id="e", label="Echo"))
        self.row["cells"]["e"] = dict(all=[0], show={"latest": {"decode_tps": 0}},
                                      why={"*": "Not measured that day"})
        html = self.draw(view="same", colour=True, measure="decode_tps")
        self.assertIn(f"Edge Quantized: Bolt, 9.5 tokens/s ({self.words['plainToo']})</p>", html)
        report = self.inspect(html)
        self.assertEqual(report.count, 0, report.first)
        self.assertEqual(report.asked["less green"], {("edge", "b", "same", "all")})
        self.assertEqual(checker.census(checker.Catalogue(self.view))["less green"], report.asked["less green"])
        wrong = html.replace("Bolt, 9.5", "Echo, 9.5")
        self.assertIn("data-less text", self.inspect(wrong).kinds)

    def test_plain_too(self):
        self.view["views"][0]["label"] = "Latest $$ {view}"
        bolt = self.numbers["b"]
        bolt["uncoloured"] = ["estimate"]
        suffix = f" ({self.words['plainToo']})"
        # Arc's 9.5 is on the first edge and just outside the second.
        for speed, wanted, wrong in ((10, suffix, ""), (10.001, "", suffix)):
            with self.subTest(speed=speed):
                bolt["values"]["decode_tps"].update(v=speed, how="estimate")
                html = self.draw(view="same", colour=True, measure="decode_tps")
                self.assertIn("in Latest $$ {view} that matches", html)
                end = "Bolt, 10.0 tokens/s (estimate)"
                self.assertIn(end + wanted + "</p>", html)
                report = self.inspect(html)
                self.assertEqual(report.count, 0, report.first)
                changed = html.replace(end + wanted, end + wrong)
                self.assertEqual(self.inspect(changed).kinds, {"data-less text": 1})

    def test_less_order_and_fold(self):
        # Sorting by Bolt puts Pair first. Only Edge has a star.
        pair = plain_table()["rows"][-1]
        pair.update(machine="desk", processor="cpu", condition="d", day=self.row["day"])
        self.view["conditions"][1]["label"] = "Draft"
        self.view["rows"] = [pair, self.row]
        for t in ("a", "b"):
            cell = pair["cells"][t]
            cell["show"]["same"] = cell["show"]["latest"]
        pair["cells"]["c"]["why"] = {"same": "Not measured that day"}
        self.numbers["c"]["uncoloured"] = ["passes"]
        edge = "Edge Quantized: Bolt, 12.0 tokens/s"
        other = "Pair Draft: Core, 12.0 tokens/s"
        for others in (False, True):
            with self.subTest(others=others):
                html = self.draw(view="same", colour=True, measure="decode_tps", sort="b", by="decode_tps",
                                 others=others)
                report = self.inspect(html)
                self.assertEqual(report.count, 0, report.first)
                self.assertIn(edge + ("; " + other if others else "") + "</p>", html)
                wrong = re.sub(r"(<p data-stars>.*?</p>)(<p data-less>.*?</p>)", r"\2\1", html)
                self.assertIn("said paragraph", self.inspect(wrong).kinds)
        wrong = html.replace(edge + "; " + other, other + "; " + edge)
        self.assertIn("data-less text", self.inspect(wrong).kinds)

    def test_estimate(self):
        bolt = self.numbers["b"]
        bolt["uncoloured"] = ["estimate"]
        for value in bolt["values"].values():
            value["how"] = "estimate"
        html = self.draw(view="same", colour=True, measure="both")
        report = self.inspect(html)
        self.assertEqual(report.count, 0, report.first)
        self.assertIn("Bolt, 12.0 tokens/s (estimate)</p>", html)
        wrong = self.inspect(html.replace(" (estimate)", ""))
        self.assertEqual(wrong.kinds, {"why title": 2, "data-less text": 1})

    def test_old_words(self):
        shorter = re.sub(r"(?<= checked), and where .*", ".", self.words["aboutColour"])
        for key, text in (("aboutColour", shorter), ("lessGreen", "faster in {view}"), ("plainToo", "always plain"),
                          ("lessGreenFaster", "faster elsewhere")):
            with self.subTest(key=key), patch.dict(self.words, {key: text}):
                report = self.inspect(self.draw(view="latest", colour=True))
                self.assertEqual(report.kinds, {"meaning of " + key: 1})


class FasterSet(unittest.TestCase):
    """A word that tells of a faster set of runs takes the green of the other runtimes."""
    draw, inspect = SameDay.draw, SameDay.inspect

    def setUp(self):
        view = self.view = plain_table()
        view["views"] = fixture()["views"]
        view["views"][0]["pick"] = "newest"
        view["rows"] = view["rows"][:1]
        self.row = view["rows"][0]
        self.cells = self.row["cells"]
        for cell in self.cells.values():
            cell["show"]["same"] = cell["show"]["latest"].copy()
        self.words = json.loads(CHECK.with_name("words.json").read_bytes())
        self.speeds(b=100, a=99, c=98)              # Bolt, Arc and Core, in the order of the runtimes

    def speeds(self, **speeds):
        for t, speed in speeds.items():
            self.view["numbers"][str(self.cells[t]["all"][0])]["values"]["decode_tps"]["v"] = speed

    def tell(self, t, speed, mode="latest", **fields):
        """A word beside the runtime's reply speed, about another set of runs with this speed."""
        ref = len(self.view["numbers"]) + 1
        number = copy.deepcopy(self.view["numbers"][str(self.cells[t]["all"][0])])
        number["values"]["decode_tps"]["v"] = speed
        self.view["numbers"][str(ref)] = dict(number, **fields)
        self.cells[t]["all"].append(ref)
        self.cells[t].setdefault("beside", {}).setdefault(mode, []).append(dict(
            text=f"decoded faster in another set of runs: {speed} tokens/s", measure="decode_tps", number=ref))

    def drawn(self, **choices):
        """The page, once the checker has found nothing, its green runtimes and the line below the table."""
        html = self.draw(**dict(dict(view="latest", colour=True, measure="decode_tps"), **choices))
        report = self.inspect(html)
        self.assertEqual(report.count, 0, report.first)
        green = {e.ancestor("td").attrs["data-runtime"] for e in checker.Document(html).best}
        return html, green, re.findall(r"<p data-less>(.*?)</p>", html), report

    def shows(self, green, named=None, **choices):
        _, got, line, _ = self.drawn(**choices)
        self.assertEqual(got, set(green))
        want = [f"{self.words['lessGreenFaster']}: Edge Quantized: {named} tokens/s"] if named else []
        self.assertEqual(line, want)

    def test_five_percent(self):
        self.tell("b", 104)
        for speed, green, named in ((98.8, "bac", None), (98.7999, "bc", "Bolt, 104.0")):
            with self.subTest(speed=speed):
                self.speeds(a=speed, c=99)
                self.shows(green, named)

    def test_own_runtime_keeps_green_and_none_is_given(self):
        self.tell("c", 130)
        self.shows("c", "Core, 130.0")
        self.speeds(c=90)
        self.shows("", "Core, 130.0")

    def test_two_words_in_a_row(self):
        for words, named in (((("b", 110), ("a", 120)), "Arc, 120.0"), ((("b", 120), ("a", 110)), "Bolt, 120.0"),
                             ((("b", 120), ("a", 120)), "Bolt, 120.0"), ((("a", 120), ("b", 120)), "Bolt, 120.0")):
            with self.subTest(words=words):
                self.setUp()
                for t, speed in words:
                    self.tell(t, speed)
                self.shows("", named)

    def test_only_a_word_that_took_green_is_named(self):
        self.speeds(a=90, c=89)
        self.tell("b", 130)                         # beside the only green one
        self.shows("b")
        self.tell("a", 110)
        self.shows("", "Arc, 110.0")

    def test_a_number_with_reasons_takes_too(self):
        self.tell("c", 130, uncoloured=["passes"])
        self.shows("c", "Core, 130.0")

    def test_only_chosen_and_shown_speeds(self):
        self.tell("c", 130)
        self.shows("ba", compare="ab")
        del self.cells["c"]["show"]["latest"]["decode_tps"]
        self.cells["c"]["why"] = {"latest": {"decode_tps": "No reading"}}
        self.shows("ba")

    def test_another_view_of_several_days(self):
        self.tell("a", 130, mode="fast")
        self.shows("a", "Arc, 130.0", view="fast")
        self.shows("bac")

    def test_one_day_view_as_before(self):
        # Core has no speed for the day, so the row loses green in the one-day way alone.
        del self.cells["c"]["show"]["same"]["decode_tps"]
        self.cells["c"]["why"] = {"same": {"decode_tps": "Not measured that day"}}
        self.speeds(c=105)
        before = self.drawn(view="same")[1:3]
        self.assertEqual(before[0], {"b"})
        self.assertIn(self.words["lessGreen"].format(view="Latest"), before[1][0])
        self.tell("a", 130, mode="same")
        self.assertEqual(self.drawn(view="same")[1:3], before)

    def test_broken_pages(self):
        self.tell("c", 130)
        html, _, (line,), report = self.drawn()
        claim = "edge", "c", "latest", "all"
        self.assertEqual(report.asked["less green"], {claim})
        self.assertIn(claim, checker.census(checker.Catalogue(self.view))["less green"])
        old = 'class="n"><b class="v">99.0'
        self.assertEqual(html.count(old), 1)
        still = self.inspect(html.replace(old, old.replace('"n"', '"n best"')))
        self.assertIn("green number", still.kinds, still.first)
        box = f"<p data-less>{line}</p>"
        self.assertIn(box, html)
        self.assertIn("data-less count", self.inspect(html.replace(box, "")).kinds)
        day = self.words["lessGreen"].format(view="Latest")
        for old, new in (("Core, 130.0", "Bolt, 130.0"), ("130.0", "130.1"), (self.words["lessGreenFaster"], day)):
            with self.subTest(change=new):
                self.assertIn("data-less text", self.inspect(html.replace(line, line.replace(old, new))).kinds)


class DecodeStars(unittest.TestCase):
    def draw(self, colour, stars, number, *, note=None, caption=None, bolt="9.4"):
        """Bolt is slower and unchecked. Arc has the number under test."""
        view = plain_table()
        row = next(r for r in view["rows"] if r["id"] == "blocked")
        view["rows"] = [row]
        view["made"].pop("link")
        view["views"][0].pop("about")
        slower = dict(uncoloured=["unchecked"], words=["answers not checked"])
        view["numbers"][str(row["cells"]["b"]["all"][0])]["values"]["decode_tps"]["v"] = float(bolt)
        for t, fields in (("b", slower), ("a", number)):
            speed = view["numbers"][str(row["cells"][t]["all"][0])]
            speed.pop("uncoloured", None)
            speed.update(fields)
        notes = note if isinstance(note, list) else [note] if note else []
        if notes:
            row["cells"]["a"]["beside"] = {"latest": notes}
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        report = checker.Report(buffered=True)
        cat = checker.Catalogue(view)
        report.state = dict(cat.default, colour=colour, measure="decode_tps")
        switch = words["noColour"] + " " + words["aboutColour"] if colour else words["colour"]
        label = "measured with a caveat, see Details"
        star = f'<button data-star="blocked" aria-label="{label}">*</button>'
        headers = cells = said = ""
        for t, name, speed in (("b", "Bolt", bolt), ("a", "Arc", "10.0")):
            ref = row["cells"][t]["all"][0]
            headers += (f'<th><button data-sort="{t}" data-by="decode_tps" aria-pressed="false" '
                        f'title="{name} · Sort by this column"><span class="rt"><span>{name}</span></span>'
                        '</button><small>v1</small></th>')
            title = "v1 · Dec 27"
            mark = star if t in stars else ""
            if t == "a" and notes:
                title += "".join(" · " + note["text"] for note in notes)
                letters = [note["text"] for note in notes if note.get("letter")]
                codes = "ab"[:len(letters)]
                if codes:
                    mark = f'<sup>{",".join(codes)}</sup>' + mark
                for code, text in zip(codes, letters):
                    said += f'<p data-mark="{code}" title="{text}"><sup>{code}</sup> {text}</p>'
            best = " best" if colour and t == "a" and number.get("checked") else ""
            cells += (f'<td data-row="blocked" data-runtime="{t}" data-measure="decode_tps" '
                      f'data-number="{ref}" title="{title}"><div><span class="n{best}">'
                      f'<b class="v">{speed}</b></span><span class="m">{mark}</span></div></td>')
        if caption is None:
            caption = bool(stars)
        if caption:
            said += f'<p data-stars><sup>*</sup> {label}</p>'
        if said:
            said = f'<div data-said>{said}</div>'
        doc = checker.Document(f"""
            <h1>Device tests</h1>Updated Jan 3 · fixture <button data-theme-button>Dark</button>
            Machine Processor Task Measure View Find model {switch}
            <table data-part="desk cpu"><thead><tr><th rowspan="2">Desk · CPU</th>
            <th data-group="decode_tps" colspan="2">Decode tokens/s</th></tr>
            <tr>{headers}</tr></thead><tbody><tr data-line="blocked"><th scope="row"><div>
            <strong data-model title="Blocked">Blocked</strong><span title="Quantized">Quantized</span>
            <small>Dec 27</small><button data-open="blocked" aria-expanded="false">Details</button>
            </div></th>{cells}</tr></tbody></table>{said}<footer></footer>""")
        checker.Grid(report, cat, words).check(doc)
        self.assertEqual(report.places, 2)
        return report

    def test_marks_with_and_without_colour(self):
        for name, number, off, on in (
                ("unchecked", dict(uncoloured=["unchecked"]), "", "ba"),
                ("few passes", dict(uncoloured=["unchecked", "passes"]), "a", "ba"),
                ("estimate", dict(uncoloured=["unchecked", "estimate"]), "a", "ba"),
                ("broken reply", dict(uncoloured=["answers", "unchecked"], words=["answers not checked"]), "a", "ba"),
                ("failed", dict(uncoloured=["answers"], checked=False), "a", "ba"),
                ("right", dict(checked=True), "", "b")):
            for colour, stars in ((False, off), (True, on)):
                with self.subTest(case=name, colour=colour):
                    report = self.draw(colour, stars, number)
                    self.assertEqual(report.count, 0, report.first)

    def test_no_green_beside_answers_that_wait(self):
        """The drawing has green at Arc. That is right only while Bolt is more than 5% slower."""
        for bolt, faults in (("9.9", 1), ("9.5", 1), ("9.4", 0)):
            with self.subTest(bolt=bolt):
                report = self.draw(True, "b", dict(checked=True), bolt=bolt)
                self.assertEqual(report.count > 0, bool(faults), report.first)
                if faults:
                    self.assertRegex("\n".join(report.first), "runtime=a .*green number saw")

    def test_extra_star_with_colour_off(self):
        off, on = [self.draw(colour, "b", dict(checked=True)) for colour in (False, True)]
        self.assertRegex("\n".join(off.first), "runtime=b .*place button saw")
        self.assertEqual(on.count, 0, on.first)

    def test_missing_star_with_colour_on(self):
        off, on = [self.draw(colour, "", dict(checked=True)) for colour in (False, True)]
        self.assertRegex("\n".join(on.first), "runtime=b .*place button saw")
        self.assertEqual(off.count, 0, off.first)

    def test_other_reasons_need_a_star_in_both_states(self):
        for reasons in (["answers"], ["passes"], ["estimate"], ["unchecked", "passes"], ["unchecked", "estimate"]):
            for colour in (False, True):
                with self.subTest(reasons=reasons, colour=colour):
                    report = self.draw(colour, "b" if colour else "", dict(uncoloured=reasons))
                    self.assertRegex("\n".join(report.first), "runtime=a .*place button saw")

    def test_caption_only_with_a_star(self):
        for colour in (False, True):
            with self.subTest(colour=colour):
                report = self.draw(colour, "b" if colour else "", dict(checked=True), caption=not colour)
                self.assertIn("data-stars count", report.kinds)

    def test_unchecked_with_its_own_mark(self):
        for letter, off, on in ((False, "a", "ba"), (True, "", "b")):
            for colour, stars in ((False, off), (True, on)):
                with self.subTest(letter=letter, colour=colour):
                    report = self.draw(colour, stars, dict(uncoloured=["unchecked"]),
                                       note=dict(text="Warm", letter=letter))
                    self.assertEqual(report.count, 0, report.first)

    def test_ground_and_bits(self):
        file = dict(text="Another file", head=True, letter=True, ground="Faster elsewhere")
        bits = dict(text="Different bits", head=True, letter=True)
        for reasons, notes, star in ((["passes"], [file], "a"), (["unchecked", "passes"], [file], "a"),
                                     (["unchecked"], [file], ""), (["passes"], [bits], ""),
                                     (["passes"], [file, bits], ""), (["passes"], [bits, file], "")):
            for colour in (False, True):
                with self.subTest(reasons=reasons, notes=notes, colour=colour):
                    stars = ("b" if colour else "") + star
                    report = self.draw(colour, stars, dict(uncoloured=reasons), note=notes)
                    self.assertEqual(report.count, 0, report.first)
        missing = self.draw(False, "", dict(uncoloured=["passes"]), note=file)
        self.assertIn("place button", missing.kinds)
        self.assertIn("data-stars count", missing.kinds)


class DrawnGround(unittest.TestCase):
    text = "another public file may decode faster and was not timed in this task: a Q4_0 file"
    first = "on the Mac Studio (M4 Max) it was up to 1.10 times as fast"
    second = "on the laptop it was up to 1.06 times as fast"

    def setUp(self):
        self.draw([self.text] * 3, self.text, self.text)

    def draw(self, texts, title, caption):
        view = plain_table()
        view["made"].pop("link")
        view["views"][0].pop("about")
        rows = {r["id"]: r for r in view["rows"]}
        view["rows"] = []
        body = ""
        lines = (("single", "10.0", self.first), ("blocked", "9.9", self.second), ("tied", "10.0", None))
        for text, (rid, speed, ground) in zip(texts, lines):
            row = rows[rid]
            view["rows"].append(row)
            cell = row["cells"]["b"]
            row["cells"] = {"b": cell}
            ref, = cell["all"]
            word = dict(text=text, head=True, letter=True, measure="decode_tps")
            if ground:
                word["ground"] = ground
            cell["beside"] = {"latest": [word]}
            detail = text + (f" ({ground})" if ground else "")
            body += f"""
                <tr data-line="{rid}"><th scope="row"><div>
                <strong data-model title="{rid.title()}">{rid.title()}</strong>
                <span title="Quantized">Quantized</span><small>Dec 27</small>
                <button data-open="{rid}" aria-expanded="true">Hide</button></div></th>
                <td data-row="{rid}" data-runtime="b" data-measure="decode_tps" data-number="{ref}"
                title="v1 · Dec 27 · {text}"><div><span class="n"><b class="v">{speed}</b></span>
                <span class="m"><sup>a</sup></span></div></td></tr>
                <tr data-details="{rid}"><td colspan="2">About the numbers shown
                <ul><li data-about="{rid} b">Bolt: {detail}</li></ul>
                <table><thead><tr><th>Runtime</th><th>Release</th><th>Day</th><th>Decode</th><th>Delay</th></tr></thead>
                <tbody><tr data-more-of="{rid}" data-number="{ref}" data-shown="decode_tps wait">
                <td>Bolt In the table above</td><td>v1</td><td>Dec 27</td><td>{speed}</td><td>10</td></tr></tbody>
                </table>No command was recorded for these numbers.</td></tr>"""
        self.cat = checker.Catalogue(view)
        self.page = f"""
            <h1>Device tests</h1>Updated Jan 3 · fixture <button data-theme-button>Dark</button>
            Machine Processor Task Measure View Find model Colour the fastest
            <table data-part="desk cpu"><thead><tr><th rowspan="2">Desk · CPU</th>
            <th data-group="decode_tps">Decode tokens/s</th></tr>
            <tr><th><button data-sort="b" data-by="decode_tps" aria-pressed="false"
            title="Bolt · Sort by this column"><span class="rt"><span>Bolt</span></span></button>
            <small>v1</small></th></tr></thead><tbody>{body}</tbody></table>
            <div data-said><p data-mark="a" title="{title}"><sup>a</sup> {caption}</p></div><footer></footer>"""

    def check(self, before="", after="", fault=None, row=None):
        page = self.page.replace(before, after, 1)
        if fault:
            self.assertNotEqual(page, self.page)
        report = checker.Report(buffered=True)
        report.state = dict(self.cat.default, measure="decode_tps", open=list(self.cat.rows))
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        checker.Grid(report, self.cat, words).check(checker.Document(page))
        self.assertEqual(report.kinds, {fault: 1} if fault else {}, report.first)
        if row:
            self.assertEqual(report.findings[0]["row"], row)

    def test_one_letter_and_line_for_three_rows(self):
        self.check()

    def test_other_rows_speed_below_table(self):
        prefix = "decoded faster in another set of runs: "
        texts = [prefix + "15.0 tokens/s with one", prefix + "12.0 tokens/s with two"]
        self.draw(texts, " · ".join(texts),
                  prefix + "Single Quantized 15.0 tokens/s with one, Blocked Quantized 12.0 tokens/s with two")
        self.check()
        self.check("Blocked Quantized 12.0", "Blocked Quantized 15.0", "data-mark text")

    def test_missing_ground(self):
        self.check(f" ({self.first})", "", "about words and reasons", "single")

    def test_other_rows_ground(self):
        self.check(self.second, self.first, "about words and reasons", "blocked")

    def test_ground_without_brackets(self):
        self.check(f"({self.first})", self.first, "about words and reasons", "single")

    def test_empty_brackets(self):
        for brackets in ("()", "( )", "[]"):
            with self.subTest(brackets=brackets):
                self.check(self.text + "</li>", f"{self.text} {brackets}</li>", "about words and reasons", "tied")

    def test_unpaired_brackets(self):
        whole = f"{self.text} ({self.first})"
        self.check(whole, f"[{whole}]")
        for brackets in (")", "(]", "(", "([)]"):
            with self.subTest(brackets=brackets):
                self.check(f"({self.first})", f"({self.first}){brackets}", "about words and reasons", "single")

    def test_long_gap(self):
        report = checker.Report(buffered=True)
        report.state = dict(self.cat.default, measure="decode_tps")
        grid = checker.Grid(report, self.cat, {})
        line = checker.Document("<li>Bolt: " + "." * 4000 + "!</li>").tags["li"][0]
        start = time.process_time()
        grid.about(line, self.cat.rows["tied"], "b", [(".", {"decode_tps"})])
        self.assertLess(time.process_time() - start, 0.1)
        self.assertEqual(report.kinds, {"about words and reasons": 1})

    def test_number_points_at_another_ground(self):
        self.page = self.page.replace(f"({self.second})", f'<span id="other">({self.second})</span>')
        self.page = self.page.replace('class="v">10.0', 'class="v" id="own">10.0', 1)
        for attr in ("aria-describedby", "aria-labelledby", "aria-details"):
            with self.subTest(attr=attr):
                self.check('<span class="n"', f'<span class="n" {attr}="own"')
                self.check('<td data-row', f'<td {attr}="own other" data-row', "accessible label", "single")
                self.check('<b class="v"', f'<b class="v" {attr}="other"', "accessible label", "single")

    def test_image_below_table(self):
        self.check("</p>", '<img alt=""></p>')
        self.check("</p>", f'<img alt="{self.first}"></p>', "image alt")

    def test_ground_below_table(self):
        self.check("</p>", f" ({self.first})</p>", "data-mark text")

    def test_ground_in_letter_title(self):
        self.check('"><sup>a</sup> ', f' ({self.first})"><sup>a</sup> ', "letter title")

    def test_ground_beside_number(self):
        self.check(self.text + '">', self.text + f' ({self.first})">', "place title", "single")


def folded_view(view):
    """Write each shared value once, keeping the spelling of numbers and flags."""
    def place(table, value):
        return table.setdefault(json.dumps(value), len(table))

    ids = list(view["numbers"])
    columns = {}
    for i, number in enumerate(view["numbers"].values()):
        for field, value in number.items():
            if field not in columns:
                columns[field] = {}, [-1] * len(ids)
            table, places = columns[field]
            places[i] = place(table, value)
    fields = {k: [list(map(json.loads, table)), places] for k, (table, places) in columns.items()}
    notes = {}
    rows = []
    for row in view["rows"]:
        cells = {}
        for runtime, cell in row["cells"].items():
            if cell.get("beside"):
                cell = dict(cell, beside={v: place(notes, items) for v, items in cell["beside"].items()})
            cells[runtime] = cell
        rows.append(dict(row, cells=cells))
    return dict(view, numbers=dict(ids=ids, fields=fields), rows=rows, beside=list(map(json.loads, notes)))


class DrawnTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        samples = tempfile.TemporaryDirectory()
        cls.addClassCleanup(samples.cleanup)
        cls.samples = Path(samples.name)
        for file in CHECK.with_name("samples").glob("*.json"):
            data = ordered(json.loads(file.read_bytes()))
            (cls.samples / file.name).write_text(json.dumps(data), encoding="utf-8")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.view = fixture()

    def plain_draw(self, page, words):
        with tempfile.TemporaryFile() as output:
            checker.run_node(page, self.view, words, [{}], [], output)
            return json.loads(output.readline())

    def run_page(self, source=PAGE, embedded=None, args=(), status=0, env=None, head=POLICY, labels=WORDS,
                 extra_css="", original=None):
        data = folded_view(self.view) if embedded is None else embedded
        inline = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
        words = json.dumps(labels, separators=(",", ":")).replace("<", r"\u003c")
        style = CHECK.with_name("page.css").read_text() + extra_css
        (self.folder / "page.js").write_text(original or source, encoding="utf-8")
        # All machines in these small fixtures fit before the comparison, changes or foot.
        drawn = self.plain_draw(self.folder, labels)
        main = re.split(r'<section class="(?:compared|changes)">|<footer>', drawn, 1)[0]
        head = head.replace("</head>", f"<style>{style}</style></head>")
        for file, text in {
                "page.js": source, "words.json": words, "page.css": style,
                "view.json": json.dumps(self.view),
                "index.html": f'<html data-early>{head}<body><main>{main}</main><script>{source}</script>'
                              f'<script type="application/json" id="view">{inline}</script>'
                              f'<script type="application/json" id="words">{words}</script></body></html>'}.items():
            (self.folder / file).write_text(text, encoding="utf-8")
        result = subprocess.run([sys.executable, str(CHECK), "--page", str(self.folder),
                                 "--dist", str(self.folder), *args],
                                text=True, capture_output=True, timeout=600, env=env)
        output = result.stdout
        self.assertEqual(result.returncode, status, result.stderr + output)
        self.assertRegex(output, r"\n\d+ places compared\n$")
        self.assertLessEqual(len(output.splitlines()), 44 if "--browser" in args else 43)
        return output

    def check_installed(self, timeout):
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        args = [str(CHECK), "--dist", str(self.folder)]
        if words.get("star") == "more in Details" or "greenWithin" not in words:
            with installed_contract(words), patch.object(sys, "argv", args), \
                    patch.object(checker, "RUN_SECONDS", timeout), contextlib.redirect_stdout(io.StringIO()) as log:
                code = checker.main()
            return code, log.getvalue()
        result = subprocess.run([sys.executable, "-B", *args], text=True, capture_output=True, timeout=timeout)
        return result.returncode, result.stdout

    def withheld_page(self, data=None, **options):
        view = data or json.loads(CHECK.with_name("samples").joinpath("40-withheld.json").read_bytes())
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        cat = checker.Catalogue(view)
        checker.worker_init(cat, words)
        state = dict(cat.default, **options)
        with tempfile.TemporaryFile() as output:
            checker.run_node(CHECK.parent, view, words, [state], [], output)
            line = output.readline()
        result = checker.inspect_state((state, line))
        self.assertEqual(result.count, 0, result.first)
        return cat, result, json.loads(line)

    def apart_tables(self):
        samples = CHECK.with_name("samples")
        under = json.loads((samples / "12-withheld.json").read_bytes())
        # The only speed for this model is under the condition left out.
        under["withheld_of"]["newest"] = 3
        under["rows"][1]["cells"]["litert-lm"].update(
            show={"newest": {"decode_tps": 7}}, why={"fastest": "Not shown."})
        single = json.loads((samples / "40-withheld.json").read_bytes())
        # Leave Reed with one speed. Lark matches every pair but supplies no choice.
        for data in (under, single):
            reed = next(r for r in data["rows"] if r["id"] == "r2")
            reed["cells"] = {"mlx": reed["cells"]["mlx"]}
            del data["numbers"]["5"], data["numbers"]["6"]
        single["rows"][2]["cells"] = {}
        del single["numbers"]["7"]
        return under, single

    def test_withheld_apart(self):
        under, single = self.apart_tables()
        for mode, line in (("newest", "r1"), ("day", "r3")):
            with self.subTest(view=mode):
                _, report, html = self.withheld_page(under, view=mode)
                self.assertEqual(report.asked["withheld"], {(mode, line)})
                self.assertEqual("data-alone" in html, mode == "day")
                if mode == "newest":
                    self.assertIn(("r3", "litert-lm", mode, "decode_tps", ""), report.asked["numbers"])
        for options in ({}, dict(view="fastest"), dict(find="Lark"), dict(compare="mlx~litert-lm"),
                        dict(others=True), dict(sort="mlx", by="decode_tps")):
            with self.subTest(options=options):
                cat, _, html = self.withheld_page(single, **options)
                if not options:
                    self.assertEqual(cat.options(checker.key(cat.default))[0]["compare"], ["all", "mlx~litert-lm"])
                    self.assertIn("#sort=llama-cpp", [case["read"] for case in checker.address_cases(cat)])
                    self.assertEqual(re.findall(r'data-differ="(\d+)"', html), ["1"])
                    self.assertEqual(re.findall(r'data-sort="([^"]+)"', html), ["mlx"])
                if options.get("view") == "fastest":
                    self.assertRegex(html, r'data-withheld="r3".*?<tr data-alone>.*?data-line="r2"')
        single["differs"].pop()
        single["rows"][1]["cells"]["litert-lm"] = {"why": {"*": "No run."}}
        self.withheld_page(single)

    def test_withheld_apart_faults(self):
        under, single = self.apart_tables()
        self.plant([('<tr data-withheld="r3">.*?</tr>', "", "withheld missing line")], under, view="day")
        divider = '<tr data-alone><td colspan="3">One runtime per line</td></tr>'
        self.plant([
            ('<tr data-line="r3">.*?</tr>', "", "table lines"),
            ('<tr data-line="r2">', divider + r'\g<0>', "table lines"),
        ], under)
        self.plant([
            ('data-folded="1"', 'data-folded="2"', "folded count"),
            ('</table></div>', r'\g<0><p data-note="0">A dash means no speed is shown.</p>', "table notes"),
        ], single, compare="mlx~litert-lm")
        option = '<option data-set="compare:mlx~llama-cpp" value="mlx~llama-cpp">MLX and llama.cpp</option>'
        self.plant([
            ('</tr></thead>', '<th><button data-sort="litert-lm" data-by="decode_tps">LiteRT-LM</button></th>'
             r'\g<0>', "runtime headings data-by"),
            ('(<select name="compare".*?)</select>', r'\1' + option + '</select>', "compare choices"),
            ('<li data-differ="1">', r'<li data-differ="0">The speed differs.</li>\g<0>', "data-differ lines"),
            ('data-differ="1"', 'data-differ="0"', "data-differ lines"),
            ('1 place</p>', '1 cell and 1 other place</p>', "data-differs-count text"),
        ], single)
        for mode, key, count, pronoun in (("fastest", "withheldOne", "1", "It"),
                                          ("newest", "withheldMany", "{n}", "Each")):
            old = f"An automatic check left {count} of {{N}} rows out of this view. {pronoun} is marked in its place."
            self.plant([('(<p data-left-out>).*?</p>', r'\1' + old.format(n=2, N=3) + '</p>',
                         "withheld summary")], single, view=mode)
            self.check_words_copy(key, old)

    def withheld_ways(self):
        data = json.loads(CHECK.with_name("samples").joinpath("40-withheld.json").read_bytes())
        qwen, reed, lark = data["rows"]
        data["tasks"].extend([dict(id="other", label="Other"), dict(id="bare", label="Bare")])
        reed["task"] = "other"  # Start the search here, with every pair available.
        # On the folded Qwen line LiteRT-LM has only Wait. Its Decode is on the left-out line.
        data["measures"].append(dict(id="wait", label="Wait", unit="ms", better="low", digits=1))
        data["together"] = [dict(id="both", label="Speed and wait", measures=["decode_tps", "wait"])]
        data["numbers"]["4"]["values"]["wait"] = {"v": 2}
        cells = {}
        for ref, t in enumerate(("mlx", "llama-cpp", "litert-lm"), 8):
            mid = "wait" if t == "litert-lm" else "decode_tps"
            data["numbers"][str(ref)] = dict(data["numbers"]["4"], runtime=t, values={mid: {"v": ref}})
            cells[t] = dict(all=[ref], show={"newest": {mid: ref}})
        data["rows"].append(dict(qwen, id="r4", condition="8bit", cells=cells))
        # Lark also has a place with no stored number. A folded line gives it a foot.
        data["rows"].extend([dict(lark, id="r5", task="bare", cells={}),
                             dict(lark, id="r6", task="bare", condition="4bit", cells={})])
        data["withheld"].append(dict(view="newest", row="r5", since="2026-12-30"))
        data["withheld_of"]["newest"] = 5
        for row in data["rows"]:
            for cell in row["cells"].values():
                cell.setdefault("why", {}).setdefault("*", "No run.")
        return data

    def test_withheld_ways(self):
        data = self.withheld_ways()
        for model in ("Qwen", "Lark"):
            for pair in ("all", "mlx~llama-cpp", "mlx~litert-lm", "llama-cpp~litert-lm"):
                with self.subTest(model=model, pair=pair):
                    self.withheld_page(data, task="other", find=model, compare=pair)
        for options in ({}, dict(others=True, measure="decode_tps"), dict(task="bare", measure="wait"),
                        dict(task="bare", view="day", measure="")):
            with self.subTest(options=options):
                self.withheld_page(data, **options)
        cat = checker.Catalogue(data)
        bare = {(s["view"], s["measure"]) for s, _ in checker.jobs(cat) if s["task"] == "bare"}
        self.assertEqual(bare, {("newest", "both"), ("newest", "decode_tps"), ("newest", "wait"),
                                ("fastest", ""), ("day", "")})
        self.assertFalse(any(c["state"]["sort"] for c in checker.address_cases(cat) if c["state"]["task"] == "bare"))

    def test_withheld_ways_faults(self):
        data = self.withheld_ways()
        self.plant([
            ("&amp;others=1", "", "search address folded"),
            ("#find=Qwen", "#compare=mlx%7Elitert-lm&amp;find=Qwen", "search comparison"),
        ], data, task="other", find="Qwen", compare="mlx~litert-lm")
        self.plant([("find=Lark", "find=Lark&amp;others=1", "search address folded")],
                   data, task="other", find="Lark", compare="mlx~llama-cpp")
        self.plant([
            ("<small>No numbers here: .*?</small>", "", "no numbers runtimes"),
            (r"LiteRT-LM \(No run.\)", "LiteRT-LM", "table footer text no numbers reason"),
        ], data, others=True, measure="decode_tps")
        self.plant([
            ("</thead>", '<tr><th><button data-sort="mlx" data-by="wait">MLX</button></th></tr></thead>',
             "runtime headings data-by"),
            ('<th colspan="2">', "<th>", "colspan at cell 1"),
            ('<td colspan="1">', "<td>", "withheld colspan"),
            ('<td colspan="2">', "<td>", "colspan at cell 1"),
            ('<option data-set="measure:decode_tps".*?</option>', "", "measure choices"),
        ], data, task="bare", measure="wait")

    def test_withheld_alone(self):
        data = self.withheld_ways()
        # With r4 folded, MLX borrows a heading and llama.cpp does not.
        # Unfolding the pair gives both their own columns, even without Wait.
        for options in (dict(measure="wait"), dict(measure="decode_tps", compare="mlx~litert-lm"),
                        dict(measure="wait", compare="mlx~llama-cpp", others=True),
                        dict(task="bare", measure="wait", open=["r6"])):
            with self.subTest(options=options):
                self.withheld_page(data, **options)

    def test_withheld_alone_after_a_search(self):
        """The search leaves a withheld line alone. The lines of the other models still say why a runtime has no number."""
        data = json.loads(CHECK.with_name("samples").joinpath("40-withheld.json").read_bytes())
        for cell in data["rows"][1]["cells"].values():
            del cell["show"]["newest"]
            cell["why"] = {"newest": "No run today."}
        self.withheld_page(data, find="Lark", others=True)

    def test_withheld_alone_faults(self):
        data = self.withheld_ways()
        self.plant([
            (r"MLX \(No run\.\), ", "", "no numbers runtimes"),
            (r"MLX \(No run\.\)", "MLX", "table footer text no numbers reason"),
        ], data, measure="wait")
        self.plant([("No numbers here: ", "No numbers here: MLX, ", "table footer text no numbers reason")],
                   data, measure="decode_tps", others=True)
        self.plant([
            ('<td></td>', '', "grid cells"),
            ('<td></td>', '<td>1</td>', "empty cell"),
            ('(<tr data-details="r6"><td colspan=")2"', r'\g<1>1"', "colspan at cell 1"),
        ], data, task="bare", measure="wait", open=["r6"])

    def test_withheld(self):
        report = checker.Report(buffered=True)
        cases = [
            (("r1", "r3"), dict(open=["r1", "r2"], others=True)),
            (("r1", "r3"), dict(sort="mlx", by="decode_tps")),
            (("r3",), dict(find="L.a_r-K")),
            ((), dict(find="R.e_e-d")),
            ((), dict(find="absent")),
            (("r3",), dict(view="fastest", open=["r1"])),
            ((), dict(view="day", open=["r3"])),
        ]
        for mode, lines in [("newest", ("r1", "r3")), ("fastest", ("r3",)), ("day", ())]:
            for pair in ("all", "mlx~llama-cpp", "mlx~litert-lm", "llama-cpp~litert-lm"):
                shown = tuple(i for i in lines if i != "r3" or pair != "llama-cpp~litert-lm")
                cases.append((shown, dict(view=mode, compare=pair, others=True, colour=True)))
        for lines, options in cases:
            with self.subTest(options=options):
                cat, result, _ = self.withheld_page(**options)
                self.assertEqual(result.asked["withheld"], {(result.state["view"], i) for i in lines})
                if result.state["sort"]:
                    self.assertEqual(result.places, 5)
                report.merge(result)
        wanted = {("newest", "r1"), ("newest", "r3"), ("fastest", "r3")}
        required = checker.census(cat)
        self.assertEqual(required["withheld"], wanted)
        self.assertIn("withheld 3/3", checker.coverage(report, required))
        self.assertEqual(report.count, 0, report.first)
        report.asked["withheld"].remove(("fastest", "r3"))
        self.assertIn("withheld 2/3", checker.coverage(report, required))
        self.assertIn("coverage withheld", report.examples)
        states = [s for s, _ in checker.jobs(cat)]
        for mode, rid in wanted:
            label = "Qwen3-4B" if rid == "r1" else "Lark_2.0B"
            here = [s for s in states if s["view"] == mode and s["compare"] == "all"]
            self.assertTrue(any(s["find"] == label for s in here))
            self.assertTrue(any(checker.fold(s["find"]) not in checker.fold(label) for s in here))
        self.assertTrue(any(s["view"] != "newest" and "r1" in s["open"] for s in states))
        # Move Lark out of this table on each axis. The summary still counts it.
        for axis in checker.AXES:
            data = copy.deepcopy(cat.source)
            data[axis + "s"].append(dict(id="other", label="Other"))
            data["rows"][2][axis] = "other"
            _, local, _ = self.withheld_page(data, **{axis: data["rows"][0][axis]})
            self.assertEqual(local.asked["withheld"], {("newest", "r1")})
        # A row with no numbers of its own belongs to every runtime.
        spare = copy.deepcopy(cat.source)
        spare["rows"][2]["cells"] = {}
        del spare["numbers"]["7"]
        for axis in ("machine", "processor"):
            spare[axis + "s"].append(dict(id="other", label="Other"))
            spare["rows"][2][axis] = "other"
        # The other table supplies the pair only when both machines are selected.
        lost, local, _ = self.withheld_page(spare, compare="llama-cpp~litert-lm", find="Lark")
        self.assertEqual(local.asked["withheld"], {("newest", "r3")})
        axes = {k: spare["rows"][2][k] for k in checker.AXES}
        self.assertEqual(lost.options(checker.key(axes))[0]["compare"], ["all"])
        self.withheld_page(spare, view="day", measure="", **axes)
        self.assertTrue(any(checker.key(s) == checker.key(axes) and s["find"] == "Lark_2.0B"
                            for s, _ in checker.jobs(lost)))
        self.assertTrue(list(checker.browser_states(lost)))
        # In a one-day view the left-out line has no day in its heading.
        data = json.loads((self.samples / "12-withheld.json").read_bytes())
        for others in (False, True):
            _, local, _ = self.withheld_page(data, view="day", others=others)
            self.assertEqual(local.asked["withheld"], {("day", "r3")})
        whole = copy.deepcopy(cat.source)
        whole["withheld_of"]["newest"] = 2
        self.assertEqual(checker.census(checker.Catalogue(whole))["withheld"], {("fastest", "r3")})
        for options in ({}, dict(find="absent"), dict(view="fastest", open=["r1"])):
            self.withheld_page(whole, **options)

    def test_withheld_faults(self):
        order = dict(sort="mlx", by="decode_tps")
        cat, _, html = self.withheld_page(**order)
        _, _, other = self.withheld_page(view="day")
        totals = re.search(r'<p data-left-out="totals">.*?</p>', other)[0]
        line = r'(<tr data-withheld="r1">.*?</tr>)'
        notice = r'(<p data-left-out>.*?</p>)'
        cell = r'(<td colspan="3">)'
        self.plant([
            (line, "", "withheld missing line"),
            (cell + r'<div>[^<]+', r'\1<div>', "withheld sentence"),
            ("Jan 1", "Jan 2", "withheld day"),
            ('data-withheld="r1"', 'data-withheld="r2"', "withheld without entry"),
            (line, r'\1\1', "withheld duplicate"),
            (cell, r'\1<b class="v">37.0</b>', "withheld number"),
            (cell, r'\1<button></button>', "withheld button"),
            (cell, r'\1<sup>a</sup>', "withheld mark"),
            (cell, r'\1<span data-star="r1">*</span>', "withheld mark"),
            (cell, r'<td colspan="3" class="best">', "withheld colour"),
            (cell, r'<td colspan="2">', "withheld colspan"),
            ('>Qwen3-4B<', '>Reed 1B<', "model heading"),
            ('<footer>', '<footer><i data-number="3"></i>', "withheld number elsewhere"),
            ('<footer>', '<footer><div data-details="r1"></div>', "withheld opened"),
            (notice, "", "withheld missing summary"),
            (notice, r'\1\1', "withheld summary count"),
            (notice + r'(.*?</table></div>)', r'\2\1', "page text"),
            (r'(data-left-out>.*?)2', r'\g<1>1', "withheld n"),
            (r'(data-left-out>.*?)3', r'\g<1>4', "withheld N"),
            (r'(<tr data-line="r2">.*?</tr>)' + line, r'\2\1', "withheld before number"),
            (r'<p data-left-out="list">.*?</p>', "", "withheld parts"),
            ('<div class="scroll">', totals + r'\g<0>', "withheld parts"),
            ("Jan 2[.]", "Jan 3.", "withheld part text"),
        ], cat.source, **order)
        extra = re.search(r'<tr data-withheld="r3">.*?</tr>', html)[0].replace('colspan="3"', 'colspan="2"')
        self.plant([("</tbody>", extra + "</tbody>", "withheld runtimes")],
                   cat.source, compare="llama-cpp~litert-lm")
        count = re.search(notice, html)[0]
        self.plant([('<div class="scroll">', count + r'\g<0>', "withheld unexpected summary")],
                   json.loads((self.samples / "09-best.json").read_bytes()))
        self.plant([(" The rows are not affected.", "", "withheld part text")], cat.source, view="day")
        whole = copy.deepcopy(cat.source)
        whole["withheld_of"]["newest"] = 2
        table = re.search(r'<div class="scroll">.*?</table></div>', html)[0]
        self.plant([("<footer>", table + "<footer>", "data-part tables"),
                    ("<footer>", count + "<footer>", "withheld unexpected summary"),
                    ("Jan 2 did", "Jan 3 did", "withheld view text")], whole)

        sample = list(checker.address_cases(cat))
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        with tempfile.TemporaryFile() as output:
            checker.run_node(CHECK.parent, cat.source, words, [], sample, output)
            answers = json.loads(output.readline())
        report = checker.Report(buffered=True)
        checker.addresses(report, sample, answers, cat)
        self.assertEqual(report.count, 0, report.first)
        i = next(i for i, case in enumerate(sample) if case["state"]["view"] == "newest"
                 and case["state"]["open"] == ["r1", "r2"] and "r1" in case["read"])
        for field in ("got", "round", "url"):
            with self.subTest(address=field):
                bad = copy.deepcopy(answers)
                if field == "url":
                    bad[i][field] = "#open=r1,r2"
                else:
                    bad[i][field]["open"].append("r1")
                report = checker.Report(buffered=True)
                checker.addresses(report, sample, bad, cat)
                self.assertIn("address parameters" if field == "url" else "open saw", " ".join(report.first))

    def test_plain(self):
        self.view = plain_table()
        source = CHECK.with_name("page.js").read_text()
        words = json.loads(CHECK.with_name("words.json").read_text())
        output = self.run_page(source, labels=words)
        self.assertIn("0 faults", output)
        self.assertIn("colour tables 4/4", output)
        old_count = len(list(checker.jobs(checker.Catalogue(ordered(self.view)))))
        self.assertLess(int(output.split()[0]), 1.3 * old_count)
        cat = checker.Catalogue(self.view)
        marks = checker.census(cat, words)["marks"]
        for mode, pair, expected in [
                ("latest", "all", {("edge", "b"), ("edge", "a"), ("excluded", "b"), ("pair", "c")}),
                ("fast", "all", {("edge", "a"), ("edge", "c"), ("excluded", "b"), ("pair", "c")}),
                ("fast", "ab", {("excluded", "b"), ("pair", "b"), ("pair", "a")})]:
            with self.subTest(view=mode, compare=pair):
                self.assertEqual({(line, t) for line, t, v, m, c in marks if (v, c) == (mode, pair)}, expected)

    def test_plain_faults(self):
        """Change only the page in a temporary directory, using states from its normal plan."""
        view = dict(plain_table(), orders=False)
        for i, speed in enumerate((100, 95, 94.999999999), 1):
            view["numbers"][str(i)]["values"]["decode_tps"]["v"] = speed
        self.plant([
            ('class="rt"', 'class="rt home"', "runtime tag"),
            ('Sort by this column', 'Sort best first', "sort title"),
            ('<b class="v"', '<b title="Winner" class="v"', "unexpected title"),
            ('<tr data-more-of', '<tr title="Winner" data-more-of', "unexpected title"),
            ('<select name=', '<select aria-label="Best first" name=', "accessible label"),
            ('<b class="v"', '<b aria-label="Winner" class="v"', "accessible label"),
            ('<span class="n', '<span style="background:var(--top)" class="n', "inline style"),
            ('<span class="n best"', '<span class="n" class="n best"', "duplicate attribute"),
            ('<button data-set="colour', '<button role="link" data-set="colour', "unexpected role"),
            ('<p class="colour">', '<p class="colour"><button data-set="rank:1"></button>', "button action"),
            ('(<span data-colour>.*?</span>)</p>', r'</p>\1', "colour placement"),
        ], view, colour=True, open=["edge"])
        # A note shared by the whole desk table moves below it. Only the
        # uncoloured Decode numbers still need a star, unless they have a letter.
        for row in view["rows"]:
            if row["machine"] != "desk":
                continue
            for cell in row["cells"].values():
                cell["beside"] = {"latest": ["Shared note"]}
            if row["id"] == "tied":
                row["cells"]["a"]["beside"]["latest"].append(
                    dict(text="Too few runs", measure="decode_tps", head=True, letter=True))
        cat = checker.Catalogue(view)
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        checker.worker_init(cat, words)
        source = CHECK.with_name("page.js").read_text()
        states = [s for s, _ in checker.jobs(cat) if s["view"] == "latest" and s["measure"] == "both"]
        on = next(s for s in states if s["compare"] == "all" and s["colour"] and s["others"])
        off = next(s for s in states if s["compare"] == "all" and not s["colour"] and "edge" in s["open"])
        pair = next(s for s in states if s["compare"] == "ab" and s["colour"] and s["machine"] == "*")

        def inspect(code, state):
            (self.folder / "page.js").write_text(code, encoding="utf-8")
            with tempfile.TemporaryFile() as output:
                checker.run_node(self.folder, view, words, [state], [], output)
                return checker.inspect_state((state, output.readline()))

        for state in (on, off, pair):
            with self.subTest(state=state):
                report = inspect(source, state)
                self.assertEqual(report.count, 0, report.first)

        unexpected = "green number saw '[True]', expected '[False]'"
        missing = re.escape("green number saw '[False]', expected '[True]'")
        missing_star = "id=blocked .*runtime=a measure=decode_tps .*place button saw"
        mistakes = [
            ("near miss", "1 + 1e-12", "1 + 1e-9", on, "id=edge .*runtime=c .*" + re.escape(unexpected)),
            ("missing star on", "small?.star", "small?.rest.size", on, missing_star),
            ("missing star off", "small?.star", "small?.rest.size", off, missing_star),
            ("missing star explanation", "if (stars) said.push", "if (false) said.push", on, "data-stars count"),
            ("condition wording", "${unusual(ctx)}", "${words.unlisted}", on, "id=excluded .*unlisted saw"),
            ("runtime wording", "rt.listed === false && unusual(ctx)", "rt.listed === false && words.unlisted",
             on, "runtime=c .*unlisted runtime title saw"),
            # On the phone, b wins among b and a. The faster c is hidden.
            ("hidden winner", "ctx.runtimes.map", "ctx.view.runtimes.map",
             pair, "id=pair .*runtime=b measure=decode_tps .*compare=ab .*" + missing),
            ("6 percent", "within: 5", "within: 6", on, "id=edge .*runtime=c measure=decode_tps .*" + re.escape(unexpected)),
            ("another measure", "measure.id === colour.measure && ctx.green", "ctx.green",
             on, "measure=wait .*" + re.escape(unexpected)),
            ("one number", "found.length < 2", "found.length < 1", on, "id=single .*" + re.escape(unexpected)),
            ("excluded fastest", "why.length && value === best", "false", on, "id=blocked .*" + re.escape(unexpected)),
            ("excluded runner-up", "=> !why.length", "=> true", on, "id=excluded .*runtime=a .*" + re.escape(unexpected)),
            ("missing winner", "({ why }) => !why.length", "({ value, why }) => value !== best && !why.length",
             on, "id=edge .*runtime=b .*" + missing),
            ("switch off", "ctx.state.colour && ", "", off, "green without switch saw"),
            ("missing sentence", "${words.aboutColour}", "", on, "colour sentence saw"),
            ("distance", 'row: ["gap", "refused"', 'row: ["refused"', off, "distance column saw"),
            ("opened line", '"refused", "open", "undecided"', '"refused", "undecided"',
             off, "id=edge .*open sentences saw")]
        for name, old, new, state, diagnostic in mistakes:
            with self.subTest(fault=name):
                self.assertEqual(source.count(old), 1)
                report = inspect(source.replace(old, new), state)
                self.assertRegex("\n".join(report.first), diagnostic)
        # The runner-up of this line, 2% behind, still waits for its answers.
        slower = next(r for r in view["rows"] if r["id"] == "excluded")["cells"]["a"]["all"][0]
        view["numbers"][str(slower)]["uncoloured"] = ["unchecked"]
        checker.worker_init(checker.Catalogue(view), words)
        self.assertEqual(inspect(source, on).count, 0)
        old = 'why.includes("unchecked") || '
        self.assertEqual(source.count(old), 1)
        self.assertRegex("\n".join(inspect(source.replace(old, ""), on).first), "id=excluded .*runtime=b .*" + re.escape(unexpected))

    def test_plain_switch(self):
        view = plain_table()
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        cat = checker.Catalogue(view)
        off, on = checker.colour_choices(cat)
        self.assertEqual(on, dict(off, colour=True))
        self.assertTrue(cat.pairs[on["compare"]])
        self.assertEqual(checker.parameters(on, cat), dict(checker.parameters(off, cat), colour="1"))
        sample = list(checker.address_cases(cat))
        with tempfile.TemporaryFile() as output:
            checker.run_node(CHECK.parent, view, words, [], sample, output)
            answers = json.loads(output.readline())
        index = next(i for i, case in enumerate(sample) if case["state"] == on)
        for field, value, diagnostic in (("url", checker.fragment(off, cat), "address parameters"),
                                         ("got", off, "colour saw"), ("got", dict(on, sort=""), "sort saw")):
            with self.subTest(field=field):
                wrong = copy.deepcopy(answers)
                wrong[index][field] = value
                report = checker.Report(buffered=True)
                checker.addresses(report, sample, wrong, cat)
                self.assertIn(diagnostic, "\n".join(report.first))
        self.plant([(re.escape(words["colour"]) + "</button>", "</button>", "colour switch"),
                    (re.escape(words["runtimeChoice"]) + '<select name="compare"', '<select name="compare"',
                     "page text")], view)
        self.plant([(re.escape(words["noColour"]) + "</button>", "</button>", "colour switch"),
                    ('data-set="colour:1" aria-pressed="true"', 'data-set="colour:1" aria-pressed="false"',
                     "colour switch")], view, colour=True)
        self.plant([("<footer>", '<button data-set="colour:1"></button><footer>', "colour switch")],
                   view, measure="wait")

        source = CHECK.with_name("page.js").read_text()
        self.view = view = dict(view, rows=view["rows"][:1])
        for old, new, diagnostic in [
                ("ctx.state.colour &&", "ctx.state.colour && ctx.state.others &&", "green number"),
                ("view.orders || !measures.some", "view.orders || !state.colour && !measures.some", "colour switch"),
                ("if (set) {", "if (set) return; if (set) {", "switch address"),
                ("[key]: !state[key]", "[key]: true", "switch address off"),
                ("[key]: !state[key]", '[key]: !state[key], sort:""', "switch address"),
                ('"", hash || "#"', '"", "#"', "switch address on"),
                ("parseHash(location.hash)", "{...parseHash(location.hash), colour:true}", "colour switch"),
                ('"1"].includes(request.colour)', '"1", "yes"].includes(request.colour)', "colour saw")]:
            with self.subTest(change=new):
                self.assertEqual(source.count(old), 1)
                output = self.run_page(source.replace(old, new), labels=words, status=1)
                self.assertIn(diagnostic, output)
        for key, text in [("runtimeChoice", "Winners"), ("aboutColour", "Green means within 50%.")]:
            with self.subTest(key=key):
                output = self.run_page(source, labels={**words, key: text}, status=1)
                self.assertIn("meaning of " + key, output)
        for css in [".records td { background:var(--top) }", '.v::after { content: "won" }',
                    "[data-colour] {display:none}", ".best {background:none}"]:
            with self.subTest(css=css):
                self.assertIn("plain style", self.run_page(source, labels=words, extra_css=css, status=1))
        for field in ("legend", "record", "view", "beside"):
            self.view = copy.deepcopy(view)
            if field == "legend":
                self.view["legend"] = "Bolt beats Arc."
            elif field == "record":
                self.view["numbers"]["1"]["values"]["decode_tps"]["how"] = "estimate"
            elif field == "view":
                self.view["views"][1].update(label="Fastest whole reply", about="Highest Decode speed.")
            else:
                self.view["rows"][0]["cells"]["a"]["beside"] = {
                    "latest": [dict(measure="decode_tps", text="not compared with a better one: Bolt 42", head=True)]}
            with self.subTest(field=field):
                self.assertIn("plain " + field, self.run_page(source, labels=words, status=1))

    def test_pair_jobs(self):
        self.view = fixture(True)
        self.view["rows"] = [r for r in self.view["rows"] if r["id"] == "r1"]
        for condition in ("s.sort==='a'", "s.sort==='*'", "s.find", "s.open.includes(r.id)"):
            with self.subTest(condition=condition):
                bad = PAGE.replace("fmt(val.v,m)", "(s.compare==='ab' && t.id==='b' && (" +
                                   condition + ")?'9999':fmt(val.v,m))")
                self.assertIn("b.v saw", self.run_page(bad, status=1))

    def test_halved_jobs(self):
        from unittest.mock import patch
        view = self.samples / "27-links.json"
        subprocess.run([sys.executable, "-B", str(CHECK.with_name("build.py")), "--view", str(view),
                        "--out", str(self.folder)], check=True, stdout=subprocess.DEVNULL)
        original = checker.jobs
        for start in range(2):
            with patch.object(checker, "jobs", lambda cat: list(original(cat))[start::2]), \
                    patch.object(sys, "argv", ["check", "--dist", str(self.folder)]), \
                    contextlib.redirect_stdout(io.StringIO()) as log:
                self.assertEqual(checker.main(), 1, log.getvalue())
                self.assertIn("coverage", log.getvalue())

    def test_a_table_without_a_line(self):
        """Every launch can have been taken out: then nothing is there to compare, and that is no fault. With a line in the table it is one."""
        from unittest.mock import patch
        view = json.loads((self.samples / "01-night.json").read_bytes())
        view.update(rows=[], numbers={})
        for name in ("changes", "best", "groups", "together", "differs", "coverage", "open"):
            view.pop(name, None)
        given = self.folder / "given.json"
        given.write_text(json.dumps(view), encoding="utf-8")
        built = subprocess.run([sys.executable, "-B", str(CHECK.with_name("build.py")), "--view", str(given), "--out", str(self.folder)], capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)

        def run():
            words = json.loads(CHECK.with_name("words.json").read_bytes())
            with installed_contract(words), patch.object(sys, "argv", ["check", "--dist", str(self.folder)]), \
                    contextlib.redirect_stdout(io.StringIO()) as log:
                return checker.main(), log.getvalue()
        code, said = run()
        self.assertEqual((code, said.splitlines()[-2:]), (0, ["0 faults", "0 places compared"]), said)
        with patch.object(checker, "check", lambda args, report: setattr(report, "lines", 1)):
            code, said = run()
        self.assertEqual(code, 1)
        self.assertIn("places compared saw 0", said.replace("'", ""))

    def test_change_packages(self):
        data = fixture(True)
        names = ["mlx 1 with mlx-lm 2", "mlx 3 with mlx-lm 4"]
        data["changes"][0].update(variant="build: metal", facts=dict(packages=names))
        self.plant([(" → ".join(names), " → ".join(reversed(names)), "change 0 text")],
                   data, changes=True, compare="ab")

    def test_change_scope_and_warning(self):
        data = fixture(True)
        data["changes"][0]["in_turns"] = False
        data["changes"][1]["in_turns"] = True
        warning = " · not measured in turns: measurements of different days"
        edits = [
            (warning, "", "change 0 word and shown"),
            ('(data-change="1"[^<]+)', r'\1' + warning, "change 1 word and shown"),
            ('(data-change="2"[^<]+)', r'\1' + warning, "change 2 word and shown"),
            (' · Arc: 1 better', '', 'changes counts'),
        ]
        self.plant(edits, data, changes=True, compare="ab")
        if "greenWithin" not in json.loads(CHECK.with_name("words.json").read_bytes()):
            self.plant(edits, data, changes=True, compare="bc")
        data["changes"] = data["changes"][-1:]
        self.plant([('<section class="changes">.*?</section>', '', 'changes counts')],
                   data, compare="ab", changes=True)

    def test_shared_outcomes(self):
        for key, wrong in (("worse", "better"), ("better", "worse"), ("slower", "faster"),
                           ("faster", "slower"), ("dash", "0"), ("greenWithin", "green if"),
                           ("ofTheBest", "of this one"), ("elsewhere", "more here"), ("noneHere", "none"),
                           ("ofThem", "of them less than 5%"), ("firstMeasured", "last measured"),
                           ("notSettled", "settled"), ("fileChanged", "a setting changed too"),
                           ("settingChanged", "the file changed too"), ("fileUnsure", "the file changed too")):
            with self.subTest(key=key):
                self.check_words_copy(key, wrong)

    def test_file_unsure(self):
        data = fixture()
        for i in ("12", "15"):
            data["numbers"][i]["file"].update(name="leaf", mark="name:leaf")
        change = data["changes"].pop(0)
        data["unsettled"] = [dict(change, changed="unsure"), dict(change, changed=None)]
        reason = ": the records do not say whether the file is the same"
        self.plant([
            (reason, "", "change 1 word and shown"),
            (reason, ": the file changed too", "change 1 word and shown"),
            (" · not settled</button>", " · not settled" + reason + "</button>", "change 2 word and shown"),
        ], data, changes=True)

    def test_unsettled(self):
        data = fixture(True)
        change = data["changes"][0]
        data["unsettled"] = [dict(change, changed=why, in_turns=False)
                             for why in ("file", "settings", None)]
        warning = " · not settled: the file changed too"
        self.plant([
            (warning, "", "change 4 word and shown"),
            (warning, " · not settled", "change 4 word and shown"),
            (warning, " · not measured in turns: measurements of different days", "change 4 word and shown"),
            ("a setting changed too", "the file changed too", "change 5 word and shown"),
            ('(data-change="6"[^<]*)not settled</button>', r'\1not settled: a setting changed too</button>',
             "change 6 word and shown"),
            ("2 worse, 1 better, 3 worse, not settled", "5 worse, 1 better", "changes counts"),
            ("3 worse, not settled", "2 worse, not settled", "changes counts"),
            ('data-change="4"', 'data-change="0"', 'data-change lines'),
            ('<button data-change="5">.*?</button>', '', 'data-change lines'),
        ], data, changes=True, compare="bc")
        # A filtered-out change still occupies its original index.
        data["changes"] = [dict(change, row="r5")]
        self.plant([('data-change="1"', 'data-change="0"', 'data-change lines'),
                    ('3 worse, not settled', '3 worse', 'changes counts')],
                   data, machine="desk", processor="cpu", changes=True)
        del data["changes"]
        self.plant([('3 worse, not settled', '3 worse', 'changes counts')], data)

    def test_change_interactions(self):
        data = fixture(True)
        data["unsettled"] = [dict(data["changes"][0], row="r9", runtime="a", changed="file",
                                  **{"from": 84, "to": 82})]
        cat = checker.Catalogue(data)
        states = list(checker.interaction_states(cat))
        targets = list(checker.change_targets(cat))
        self.assertEqual([(i, line) for i, s, line in targets if s["changes"] is True], [(0, "r1"), (4, "r9")])
        self.assertTrue(any(s["changes"] == "all" for _, s, _ in targets))
        for i, state, line in targets:
            self.assertIn(state, states)
            self.assertTrue(any(s["changes"] and s["open"] == [line] for s in states), line)
            script = """
const addEventListener = (name, f) => f();
const document = {querySelector: selector => ({click: () => console.log(selector)})};
""" + checker.change_click(i)
            selector = subprocess.check_output([os.environ.get("NODE") or "node", "--single-threaded",
                                                "--v8-pool-size=1", "-e", script], text=True)
            self.assertEqual(selector.strip(), f'button[data-change="{i}"]')

    def test_elsewhere_states(self):
        cat = checker.Catalogue(self.other_changes())
        work = [s for s, _ in checker.jobs(cat)]
        states = [s for s in checker.interaction_states(cat) if s["changes"] == "all"]
        self.assertTrue(states)
        self.assertTrue(all(s in work for s in states))
        self.assertTrue(any(s["machine"] == "desk" and not s["find"] and not s["open"] for s in states))
        self.assertTrue(any(s["open"] and not s["find"] for s in states))
        cases = list(checker.address_cases(cat))
        self.assertTrue(any("changes=all" in c["read"] and c["state"] in states for c in cases))
        for state in states:
            self.plant([], cat.view, standin=True, **state)
        i, start, line = checker.elsewhere_target(cat)
        end = checker.change_destination(cat, i, start)
        self.assertIn(end, states)
        self.assertTrue(all(start[k] != end[k] == cat.rows[line][k] for k in checker.AXES))
        self.assertEqual((end["find"], end["open"]), ("", [line]))
        start = dict(cat.default, changes="all", compare="bc", find="z-e.d")
        end = checker.change_destination(cat, 1, start)
        self.assertEqual((end["machine"], end["processor"], end["compare"], end["find"]),
                         ("*", "*", "all", "z-e.d"))

    def other_changes(self):
        data = fixture(True)
        rows = {r["id"]: r for r in data["rows"]}
        rows["r5"]["cells"]["a"]["all"].append(31)
        rows["r14"]["cells"]["unused"]["all"].append(87)
        data["numbers"]["87"] = dict(data["numbers"]["86"], release="older",
                                     values=dict(rate=dict(v=40)))
        first, second = data["changes"][:2]
        phone = dict(first, row="r5", runtime="a", way="faster", percent=20, clock="launches",
                     **{"from": 31, "to": 41}, from_value=10.25, to_value=12.3)
        photo = dict(first, row="r14", runtime="unused", percent=50, **{"from": 87, "to": 86})
        data["changes"] = [first, phone, second, photo]
        data["unsettled"] = [
            dict(first, changed="file", what=["weights & size", "new path"], percent=50,
                 from_value=8.125, to_value=4.0625),
            dict(phone, changed=None, what=["new clock"], why="One night cannot judge it.", clock="engine", way="slower", percent=50, from_value=40, to_value=20)]
        return data

    def test_elsewhere(self):
        data = self.other_changes()
        more = r'<button data-set="changes:all" aria-pressed="false">3 more with other choices</button>'
        for opened in (False, True):
            self.plant([
                (more, "", "elsewhere button"),
                (more, more.replace("3 more", "6 more"), "elsewhere count"),
                (more, more.replace("false", "true"), "elsewhere pressed"),
                (more, more + more, "elsewhere button"),
            ], data, standin=True, machine="desk", processor="cpu", changes=opened)
        self.plant([
            ('changes:1" aria-expanded="true"', 'changes:1" aria-expanded="false"', 'changes expanded'),
            ('changes:all" aria-pressed="true"', 'changes:all" aria-pressed="false"', 'elsewhere pressed'),
            ('3 more with other', '6 more with other', 'elsewhere count'),
            ('Phone · GPU · Text · ', 'GPU · Text · ', 'change 1 place'),
            ('Phone · GPU · Text · ', 'Phone · Text · ', 'change 1 place'),
            ('Phone · GPU · Text · ', 'Phone · GPU · ', 'change 1 place'),
            ('Phone · GPU · Text · ', 'Desk · CPU · Photo · ', 'change 1 place'),
            ('Desk · CPU · Photo · ', 'Desk · CPU · Text · ', 'change 3 place'),
            ('(<button data-change="0">.*?</button>)(.*?changes:all.*?</button>)', r'\1\2\1', 'data-change lines'),
            ('data-change="1"', 'data-change="0"', 'data-change lines'),
            ('data-change="5"', 'data-change="2"', 'data-change lines'),
            ('(<button data-set="changes:all".*?</button>)(<button data-change="1".*?</button>)',
             r'\2\1', 'page text'),
            (r'10.3 \(build', '9.88 (build', 'change 1 values'),
            (r'12.3 \(engine', '82.2 (engine', 'change 1 values'),
            (r'8.13 \(Preview 15\)', '100 (Preview 15)', 'change 4 values'),
            (r'4.06 \(Bolt stable', '10.3 (Bolt stable', 'change 4 values'),
            (' · new path', '', 'change 4 what'),
            (' · new path(.*?new clock)', r'\1 · new path', 'change 4 what'),
            ('(<small data-what>.*?</small>)(</button>)', r'\2\1', 'change 4 what'),
            ('data-what', 'data-other', 'change 4 what'),
            ('new clock', 'new path', 'change 5 what'),
            (' · One night cannot judge it.', '', 'change 5 what'),
            ("(new clock) · (One night cannot judge it.)", r'\2 · \1', 'change 5 what'),
            (" by the engine's own clock", '', 'change 5 clock'),
            (" by the engine's own clock", " by the engine's clock", 'change 5 clock'),
            (" using the median across launches", " by the engine's own clock", 'change 1 clock'),
            (r'(data-change="0">.*?→[^·]*?) ·', r"\1 by the engine's own clock ·", 'change 0 clock'),
        ], data, standin=True, machine="desk", processor="cpu", changes="all")
        self.plant([('<footer>', more+'<footer>', 'elsewhere button')], fixture(), standin=True)
        del data["unsettled"][1]["what"]          # a line can have a reason and nothing else in small type
        self.plant([('<small data-what>One night cannot judge it.</small>', '', 'change 5 what')], data, standin=True, machine="desk", processor="cpu", changes="all")

    def test_none_here(self):
        data = fixture(True)
        heading = "Changes · none with these choices"
        for option in (dict(find="Alpha"), dict(machine="phone", processor="gpu"), dict(task="photo")):
            self.plant([
                (heading, "Changes", "changes counts"),
                (heading, "<button>"+heading+"</button>", "changes heading"),
                ("4 more with other", "3 more with other", "elsewhere count"),
                ('data-change="3"', 'data-change="0"', 'data-change lines'),
            ], data, standin=True, changes="all", **option)
        self.plant([("1 more with other", "4 more with other", "elsewhere count"),
                    ('data-change="3">Desk · CPU · Text · ', 'data-change="3">', 'change 3 place')],
                   data, standin=True, compare="bc", changes="all")

    def test_open_worse_and_link(self):
        data = fixture(True)
        counts = dict(of=20, worse=1, better=2, little=1, open=11, apart=2, alone=3, again=2, open_worse=3)
        data["measures"][1]["worse"] = "more time"
        data["compared"] = [dict(runtime="b", release="v1.12",
                                 measures=dict(rate=dict(counts, again=0, open_worse=0), wait=counts))]
        # Without a list there is nothing to lead to: the words stand, a link would be a fault.
        self.plant([(r'\((2 of them more than 5% more time, not settled)\)', r'(<a data-unsettled href="#changes=all">\1</a>)', 'unsettled link')], data, standin=True)
        data["unsettled"] = [dict(data["changes"][0], changed=None, way="slower", percent=50, from_value=40, to_value=20)]
        self.plant([
            (r' \(3 of them more than 5% more time\)', '', 'compared cell'),
            ('11 undecided<small>', '11 undecided (0 of them more than 5% slower)<small>', 'compared cell'),
            (r'11 undecided \(3', '14 undecided (3', 'compared cell'),
            ('15 of 20 compared', '18 of 20 compared', 'compared cell'),
            ('3 of them more than 5% more time', '3 of them more than 5% slower', 'compared cell'),
            (r'<a data-unsettled [^>]+>(.*?)</a>', r'\1', 'unsettled link'),
            ('data-unsettled', 'data-other', 'unsettled link'),
            ('(2 of them more than 5% more time), not settled</a>', r'\1</a>, not settled', 'unsettled link'),
            ('changes=all', 'changes=1', 'unsettled address'),
            ('href="#[^"]*changes=all[^"]*"', 'href="#changes=all"', 'unsettled address'),
            ('changes=all', 'changes=all&amp;changes=all', 'unsettled address'),
        ], data, standin=True, find="Zed", compare="ab", open=["r1"], changes=True)

    def test_change_sign(self):
        self.view = json.loads((self.samples / "16-changes.json").read_bytes())
        self.view["changes"][0]["way"] = "faster"
        self.view["measures"][0].update(worse="slower", improved="slower")
        output = self.run_page(status=1)
        self.assertIn("change 0 direction", output)
        self.assertIn("outcomes decode_tps", output)

    def check_words_copy(self, key, wrong):
        words = json.loads(CHECK.with_name("words.json").read_text())
        words.update(WORDS)
        words[key] = wrong
        report = checker.Report(buffered=True)
        cat = checker.Catalogue(fixture(True))
        state = dict(cat.default, changes=True, open=["r1"])
        (self.folder/"page.js").write_text(PAGE)
        with tempfile.TemporaryFile() as output:
            checker.run_node(self.folder, cat.view, words, [state], [], output)
            checker.worker_init(cat, words)
            report.merge(checker.inspect_state((state, output.readline())))
        self.assertIn("meaning of " + key, report.examples)

    def test_native_selection(self):
        self.plant([
            ('<option data-set="view:fast"', '<option label="Latest" data-set="view:fast"', 'view fast label'),
            ('value="fast"', 'value="Quick"', 'view fast value'),
            ('name="view"', 'name="task"', 'view select'),
            ('value="Zed"', 'value=""', 'find input'),
            ('name="find"', 'name="view"', 'find input'),
            ('(<select name="view"[^>]+>)', r'\1<option selected>Other</option>', 'extra option'),
        ], view="fast", find="Zed")

    def test_column_population(self):
        self.view["compares"][1]["runtimes"].reverse()
        changed = PAGE.replace("const empty=allowed", """
          if(pair) for(const list of [rt,full]) list.sort((a,b)=>pair.indexOf(a.id)-pair.indexOf(b.id));
          const empty=allowed""")
        self.assertIn("runtime headings data-by", self.run_page(changed, status=1))
        self.plant([('(<button data-sort="a".*?</button>)', '', 'runtime headings data-by')],
                   find="Beta", others=True)

    def test_written_gap(self):
        data = fixture(True)
        row = next(r for r in data["rows"] if r["id"] == "r1")
        data["numbers"]["12"]["values"]["rate"]["v"] = 133918
        data["numbers"]["31"]["values"]["rate"]["v"] = 121799
        data["changes"] = []
        row["gap"]["ab"]["latest"]["rate"]["pct"] = 9.95
        self.plant([(r"\+10%", "+9.9%", "gap percentage")], data,
                   measure="rate", compare="ab", sort="*", by="rate")

    def test_long_uncertain(self):
        data = fixture(True)
        row = next(r for r in data["rows"] if r["id"] == "r1")
        row["undecided"] = {"latest": ["Unclear " * 22 + "last"]}
        self.plant([("Unclear last", "Unclear wrong", "open sentences"),
                    ("<summary>Unclear .*?…", "<summary>Unclear…", "folded preview")],
                   data, open=["r1"])

    def test_repeated_notes(self):
        data = fixture(True)
        data["notes"][2]["text"] = "Battery"
        data["notes"] += [dict(title="Release notes", text="Battery charging " + i,
                               link="https://example.org/" + i) for i in ("first", "second")]
        self.plant([("example.org/second", "example.org/first", "notes[4] link"),
                    ("Battery charging first", "Battery charging next", "notes[3].text")], data)

    def test_dash_search(self):
        data = fixture(True)
        for model in data["models"]:
            if model["id"] in ("zed", "alpha"):
                model["label"] = "Qwen‑3" if model["id"] == "zed" else "Qwen3"
        self.plant([('data-line="r1"', 'data-line="lost"', "table lines")], data, find="Qwen3")

    def test_faults_reach_the_program_that_asked(self):
        """Faults and totals go to stdout. With stderr redirected, only --progress should add progress reports to this test run."""
        view = self.samples / "32-variant.json"
        subprocess.run([sys.executable, "-B", str(CHECK.with_name("build.py")), "--view", str(view), "--out", str(self.folder)], check=True, stdout=subprocess.DEVNULL)
        page = self.folder / "index.html"
        page.write_text(page.read_text(encoding="utf-8").replace('"star":"measured with a caveat, see Details"', '"star":"planted"'), encoding="utf-8")
        for more in ((), ("--progress",)):
            done = subprocess.run([sys.executable, "-B", str(CHECK), "--dist", str(self.folder), *more], capture_output=True, encoding="utf-8")
            self.assertEqual(done.returncode, 1, done.stderr[-300:])
            self.assertRegex(done.stdout, r"index.html words saw [^\0]*\n[1-9]\d* faults\n\d+ places compared\n$")
            self.assertEqual("Node portion 2" in done.stderr, bool(more))
            if not more:
                self.assertEqual(done.stderr, "")

    def test_portion_deadlines(self):
        from unittest.mock import patch
        view = self.samples / "27-links.json"
        subprocess.run([sys.executable, "-B", str(CHECK.with_name("build.py")), "--view", str(view),
                        "--out", str(self.folder)], check=True, stdout=subprocess.DEVNULL)
        source = CHECK.with_name("page.js").read_text()
        for name in ("words.json", "page.css"):
            (self.folder/name).write_bytes(CHECK.with_name(name).read_bytes())
        marker = self.folder/"attempts"

        def run(*extra):
            args = ["check", "--page", str(self.folder), "--dist", str(self.folder), *extra]
            with patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()) as log:
                code = checker.main()
            return code, log.getvalue()

        def stalled(cmd, *, timeout, input=None, capture_output=False, **kwargs):
            # Node reads the whole request before it loads the page. Give it
            # that input at launch so we can see each attempt before timing it.
            before = marker.stat().st_size if marker.exists() else 0
            if capture_output:
                kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            with tempfile.TemporaryFile() as request:
                if input is not None:
                    request.write(input)
                    request.seek(0)
                with subprocess.Popen(cmd, stdin=request, **kwargs) as child:
                    try:
                        until = time.monotonic() + 120
                        while not marker.exists() or marker.stat().st_size == before:
                            self.assertIsNone(child.poll(), "program exited before it stalled")
                            self.assertLess(time.monotonic(), until, "program did not start")
                            time.sleep(.01)
                        self.assertGreater(timeout, 0)
                        self.assertLessEqual(timeout, .4)
                        out, err = child.communicate(timeout=timeout)
                        return subprocess.CompletedProcess(cmd, child.returncode, out, err)
                    finally:
                        if child.poll() is None:
                            child.kill()
                            child.communicate()

        stall = "require('fs').appendFileSync(__dirname+'/attempts','x');while(true){}"
        (self.folder/"page.js").write_text(source + "\n" + stall)
        with patch.object(checker, "PORTION_SECONDS", .4), patch.object(subprocess, "run", stalled):
            code, out = run()
            self.assertEqual(code, 2)
            self.assertIn("Node portion 1", out)
            self.assertIn("TimeoutExpired", out)
            self.assertEqual(marker.read_text(), "xx")
        (self.folder/"page.js").write_text(source)
        with patch.object(checker, "INSPECT_SECONDS", .1), \
                patch.object(checker, "inspect_state", stalled_inspection):
            for workers in ("1", "2"):
                code, out = run("--jobs", workers)
                self.assertEqual(code, 2)
                self.assertIn("inspection timed out at draw 1", out)
        program = self.folder/"browser"
        program.write_text(f"#!/usr/bin/env python3\nimport time\nwith open({str(marker)!r}, 'a') as f: f.write('b')\ntime.sleep(30)\n")
        program.chmod(0o755)
        # Only the browser stalls. Node must finish drawing its reference page first.
        execute, seconds, real_run = checker.execute, checker.PORTION_SECONDS, subprocess.run

        def draw(*args):
            with patch.object(checker, "PORTION_SECONDS", seconds), patch.object(subprocess, "run", real_run):
                return execute(*args)

        with patch.object(checker, "execute", draw), patch.object(checker, "PORTION_SECONDS", .4), \
                patch.object(subprocess, "run", stalled):
            code, out = run("--browser", str(program))
            self.assertEqual(code, 2)
            self.assertIn("browser portion 1", out)
            self.assertIn("seconds reached", out)
            self.assertEqual(marker.read_text(), "xxbb")

    def test_portions_at_once(self):
        """Several processes find the same faults, in the same order, and one that dies is no clean page."""
        from unittest.mock import patch
        subprocess.run([sys.executable, "-B", str(CHECK.with_name("build.py")), "--view", str(self.samples / "32-variant.json"),
                        "--out", str(self.folder)], check=True, stdout=subprocess.DEVNULL)
        for name in ("words.json", "page.css", "page.js"):
            (self.folder/name).write_bytes(CHECK.with_name(name).read_bytes())

        def run(*extra):
            args = ["check", "--page", str(self.folder), "--dist", str(self.folder), *extra]
            with patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()) as log:
                return checker.main(), log.getvalue()

        whole = run("--findings")
        self.assertEqual(json.loads(whole[1].splitlines()[-1]), {"ran": True, "findings": []})
        self.assertEqual(run("--findings", "--jobs", "3"), whole)
        page = self.folder/"page.js"
        source = page.read_text(encoding="utf-8")
        # Node ends the process that called it. Python starts a new process in three ways, and only one of them keeps what this test changes in memory.
        page.write_text('process.kill(process.ppid, "SIGKILL");\n' + source, encoding="utf-8")
        code, out = run("--findings", "--jobs", "2")
        self.assertEqual((code, '"ran"' in out), (2, False), out)
        self.assertIn("BrokenProcessPool", out)
        self.assertEqual(source.count("return value.toFixed(digits);"), 1)
        page.write_text(source.replace("return value.toFixed(digits);", "return value.toFixed(digits) + '0';"), encoding="utf-8")
        broken = run("--findings")
        self.assertGreater(len(json.loads(broken[1].splitlines()[-1])["findings"]), 100)
        self.assertEqual(run("--findings", "--jobs", "4"), broken)
        self.assertEqual(run("--jobs", "4")[0], 1)

    def test_partial_draw_retry(self):
        self.view = json.loads((self.samples / "27-links.json").read_bytes())
        crash = """
          const fs=require('fs'), marker=__dirname+'/started';
          if(!fs.existsSync(marker)) {
            fs.writeFileSync(marker,'first try');
            fs.writeSync(1,'incomplete');
            process.exit(17);
          }
        """
        output = self.run_page(crash + PAGE, original=PAGE)
        self.assertIn("numbers 1/1", output)
        self.assertEqual((self.folder/"started").read_text(), "first try")

    def test_computed_paint(self):
        src = checker.PROBE
        predicate = src[src.index("function paint("):src.index("function bothThemes")]
        script = predicate + r"""
const getComputedStyle=e=>e;
function cell(light,win,ground,overrides={}) {
  const bg=light?'rgb(255, 255, 255)':'rgb(17, 26, 46)';
  const green=light?'rgb(205, 235, 214)':'rgb(20, 73, 42)';
  const color=light?'rgb(20, 32, 49)':'rgb(255, 255, 255)';
  const base={opacity:'1',filter:'none',backgroundImage:'none'};
  const td={...base,backgroundColor:bg};
  const box={...base,parentElement:td,backgroundColor:ground?green:bg};
  const digit={...base,parentElement:box,color,webkitTextFillColor:color,fontWeight:win?'700':'400',
               backgroundColor:'rgba(0, 0, 0, 0)',...overrides};
  return paint(digit,light?'light':'dark');
}
console.log(JSON.stringify([true,false].map(t=>[
  cell(t,true,true),cell(t,false,false),cell(t,false,true),cell(t,true,false),
  cell(t,true,true,{color:'transparent'}),cell(t,true,true,{backgroundImage:'linear-gradient(...)'})
])));
"""
        result = subprocess.check_output([os.environ.get("NODE") or "node", "--single-threaded",
                                          "--v8-pool-size=1", "-e", script])
        for cases in json.loads(result):
            self.assertEqual(cases[:2], ["best", "normal"])
            for bad in cases[2:]:
                self.assertNotIn(bad, cases[:2])

    def test_overhang(self):
        cases = self.probe("""
          probe({left:-27,neighbor:-32}), probe({left:-1,neighbor:-2}),
          probe({left:-27.1,neighbor:-32}), probe({left:-10,neighbor:-10}),
          probe({left:-12,neighbor:-10}), probe({left:-2,neighbor:-8,cut:true}),
          probe({left:-2,neighbor:-8,clear:true}), probe({left:-1,neighbor:-2,head:true}),
          probe({inside:true})
        """)
        self.assertEqual(cases[:2], [[], []])
        for issues in cases[2:-1]:
            self.assertIn("small type cut", issues)
        self.assertIn("small type overlap", cases[-1])

    def test_fractional_marks(self):
        cases = self.probe("""
          layout([{cells:[{marks:'26px',room:26,need:26.5,x:65}]}]),
          layout([{cells:[{marks:'26px',room:26,need:26.51,x:65}]}]),
          layout([{cells:[{marks:'26px',room:26,need:25,x:65}]}])
        """)
        self.assertEqual(cases[0], [])
        self.assertIn("marks width", cases[1])
        self.assertEqual(cases[2], [])

    def test_painted_gap_and_legend(self):
        src = checker.PROBE
        probe = src[src.index("function fits("):src.index("function smallType(")]
        script = probe + r"""
const root={dataset:{theme:'light'}}, problems=[];
const getComputedStyle=e=>e, visible=()=>true;
const button={click:()=>root.dataset.theme=root.dataset.theme==='light'?'dark':'light'};
const box={left:0,right:80,top:0,bottom:15};
const runs=e=>[[e,[box]]];
const document={querySelector:()=>button,querySelectorAll:s=>s.includes('.about')?[element]:[]};
let element;
function check(about,cut,clear) {
  problems.length=0;
  element={matches:()=>about,closest:()=>null,textContent:about?'Newest only':'−20%',
    get color() {
      if(clear) return 'rgba(0, 0, 0, 0)';
      const light=root.dataset.theme==='light';
      return about?(light?'rgb(74, 89, 109)':'rgb(191, 203, 223)'):
        (light?'rgb(20, 32, 49)':'rgb(255, 255, 255)');
    },
    get webkitTextFillColor(){return this.color},
    overflowX:'hidden',overflowY:'visible',getBoundingClientRect:()=>({...box,right:cut?30:80})};
  bothThemes();
  return problems.map(p=>p[0]);
}
console.log(JSON.stringify([check(true),check(false),check(true,true),check(false,false,true)]));
"""
        output = subprocess.check_output([os.environ.get("NODE") or "node", "--single-threaded",
                                          "--v8-pool-size=1", "-e", script])
        bad = ["painted text light", "painted text dark"]
        self.assertEqual(json.loads(output), [[], [], bad, bad])

    def test_links_and_actions(self):
        data = fixture(True)
        model = next(m for m in data["models"] if m["id"] == "zed")
        model["link"] = "https://example.org/model"
        data["runtimes"][0]["link"] = "https://example.org/bolt"
        data["measures"][0]["about"] = "Tokens after the first"
        data["left_out"][0]["source"] = "records/log.txt"
        self.plant([
            ('href="https://example.org/model"', 'href="https://example.org/other"', "model link"),
            ('href="https://example.org/bolt"', '', "runtime link"),
            ('href="https://example.org/"', '', "made link"),
            ('<button data-copy', '<button data-wrong', "copy action"),
            ('<button data-star', '<button disabled data-star', "disabled button"),
            ('<button data-open', '<button aria-disabled="true" data-open', "disabled button"),
            ('<button data-sort', '<button disabled data-sort', "disabled button"),
            ('<summary>Path</summary><span class="path">records/log.txt',
             '<summary>not recorded</summary><span class="path">records/log.txt', 'path summary'),
            ('title="Tokens after the first"', 'title="Latest"', 'measure rate title'),
            ('(<th data-group="rate"[^>]+)title="Tokens after the first"', r'\1title="Latest"', 'group title'),
            ('(<button data-folded=".*?">)Hide [^<]+', r'\g<1>1 more lines', 'folded text'),
            ('<details class="differs"', '<details open class="differs"', "differs closed"),
        ], data, open=["r1"], left=True, others=True)

    def test_cut_name(self):
        self.plant([('Beta in a file that has no short name o…',
                     'Beta in a file that has no short name of its own', "model heading")])

    def test_plotted_series(self):
        self.plant([
            ('<polyline points="[^"]+"></polyline>', '', 'history series'),
            ('(<polyline points="[^"]+"></polyline>)', r'\1\1', 'history series'),
            (r'(<polyline points="[\d.]+,)[\d.]+', r'\g<1>15', 'history vertices'),
            ('(<polyline points="[^"]+"></polyline>)', r'\1<path d="M1 1L4 2"></path>', 'history series'),
        ], open=["r1"])

    def test_shared_explanations(self):
        for key, wrong in (("green", "statistically significant lead"), ("upTo", "from"),
                           ("updated", "Published"), ("differs", "confirmed the result in"),
                           ("newReleasesAbout", "Only the selected processor and task")):
            with self.subTest(key=key):
                self.check_words_copy(key, wrong)

    def test_setting_value_repeats_a_key(self):
        data = fixture(True)
        data["numbers"]["12"]["settings"] = dict(cpuKernels="ynnpack", ynnpack="on")
        self.plant([("ynnpack on", "ynnpack off", "detail 12 settings")], data, open=["r1"])

    def test_details_in_list_order(self):
        data = fixture(True)
        data["compares"][1]["runtimes"].reverse()
        self.plant([(r'(<tr data-more-of="r1"[^>]+data-number="12".*?</tr>)(.*?)'
                     r'(<tr data-more-of="r1"[^>]+data-number="31".*?</tr>)',
                     r'\3\2\1', 'detail order')],
                   data, compare="ab", view="same", measure="wait", others=True, open=["r1"])

    def test_coverage_counts_inspected_keys(self):
        cat = checker.Catalogue(fixture(True))
        words = json.loads(CHECK.with_name("words.json").read_text())
        checker.worker_init(cat, words)
        work = list(checker.coverage_states(cat))
        report = checker.Report(buffered=True)
        with installed_contract(words), tempfile.TemporaryFile() as output:
            checker.run_node(CHECK.parent, cat.view, words, work, [], output)
            for state in work:
                line = output.readline()
                result = checker.inspect_state((state, line))
                report.merge(result)
                report.merge(result)
        required = checker.census(cat)
        counts = checker.coverage(report, required)
        self.assertEqual(report.count, 0, report.first)
        self.assertIn("numbers 385/385", counts)
        self.assertIn("distances 5/5", counts)
        self.assertIn("opened lines 16/16", counts)
        for kind in ("numbers", "marks", "distances", "letters", "opened lines"):
            report.asked[kind].pop()
            checker.coverage(report, required)
            self.assertIn("coverage " + kind, report.examples)

    def test_right(self):
        for self.view in fixture(True), few():
            self.assertRegex(self.run_page(), r"\n0 faults\n[1-9]\d+ places compared")

    def plant(self, edits, data=None, *, standin=False, **options):
        """Mutate actual draw output, one edit at a time, retaining its input."""
        page = CHECK.parent
        words = json.loads((page / "words.json").read_bytes())
        if standin:
            page = self.folder
            (page / "page.js").write_text(PAGE)
            words.update(WORDS)
        cat = checker.Catalogue(data or fixture(True))
        state = dict(cat.default, **options)
        with tempfile.TemporaryFile() as output:
            checker.run_node(page, cat.source, words, [state], [], output)
            html = json.loads(output.readline())

        def verify(text):
            report = checker.Report()
            report.state = state
            with installed_contract(words), contextlib.redirect_stdout(io.StringIO()) as log:
                doc = checker.Document(text)
                checker.controls(report, doc, cat, words)
                checker.Grid(report, cat, words).check(doc)
            return log.getvalue()

        baseline = verify(html)
        with self.subTest(page="original", options=options):
            self.assertEqual(baseline, "")
        for pattern, replacement, message in edits:
            with self.subTest(edit=pattern, replacement=replacement):
                bad = re.sub(pattern, replacement, html, count=1)
                self.assertNotEqual(bad, html)
                result = verify(bad)
                self.assertNotIn(message, baseline)
                self.assertIn(message, result)

    def test_optional_columns(self):
        data = fixture(True)
        for n in data["numbers"].values():
            n.pop("command", None)
            n.pop("draft", None)
        self.plant([
            (r'(>Context</th>)', r'\1<th>Draft</th>', 'detail headings'),
            (r'No command was recorded for these numbers\.', '', 'missing command sentence'),
            (r'(<div class="records"[^>]*><table [^>]*width:)\d+', r'\g<1>999', 'detail table width')
        ], data, open=["r1"])
        self.plant([('>not recorded</td>', '>—</td>', 'detail 15 command')], open=["r1"])

    def test_zero_estimate_bound(self):
        data = fixture(True)
        data["numbers"]["12"]["values"]["rate"].update(how="estimate", low=0, high=8181)
        self.plant([("up to 8,181", "0.00–8,181", "detail 12 rate")], data, open=["r1"])

    def test_full_mark(self):
        self.plant([("In the table above</small>", "In the table above · Speed</small>", "detail 12 mark")],
                   open=["r1"])

    def test_runs_and_passes(self):
        data = fixture(True)
        data["numbers"]["12"]["passes"] = 1
        self.plant([("7 · 1 pass", "7 · 1 passes", "detail 12 runs"),
                    ("<div>Records: 9", "<div>passes: 1</div><div>Records: 9", "more extra lines")],
                   data, open=["r1"])

    def test_bit_shares(self):
        data = fixture(True)
        data["numbers"]["12"]["file"]["bits"] = "2 bit 0.0255, 4 bit 0.9745; 4.4 bits per weight"
        self.plant([("2.6% 2 bit", "2% 2 bit", "detail 12 bits"),
                    ("width:170px", "width:100px", "detail column widths")], data, open=["r1"])

    def test_left_reasons(self):
        data = fixture(True)
        data["left_out"].append(dict(what="Another job", why="Too hot", launches=2))
        self.plant([
            ("Too hot \\(6 launches\\)", "Too hot (5 launches)", "why and launch count"),
            ('(<details data-why="0">.*?</details>)', r'\1\1', 'left_out reason folds'),
            ('<li data-left="0">.*?</li>', '', 'left_out reason members'),
            ('Too cold', 'Too hot', 'why and launch count'),
        ], data, left=True)

    def test_other_build(self):
        self.plant([("the table shows another build, file or setting", "not the number shown",
                     "change 0 word and shown")], changes=True)

    def test_scroll_cues(self):
        css = CHECK.with_name("page.css").read_text()
        for old, new, fault in [("pointer-events: none", "pointer-events: auto", "scroll cue before"),
                                ("animation-direction: reverse", "", "scroll cue direction after")]:
            with contextlib.redirect_stdout(io.StringIO()) as log:
                checker.scroll_cues(checker.Report(), css.replace(old, new))
            self.assertIn(fault, log.getvalue())

    def test_sort_cues(self):
        self.plant([('aria-sort="descending"', '', 'sort cue direction')], sort="b", by="rate")
        css = CHECK.with_name("page.css").read_text()
        with contextlib.redirect_stdout(io.StringIO()) as log:
            checker.sort_cues(checker.Report(), css.replace("↓", "↑").replace('"↕" / ""', '"↕"'))
        self.assertIn("sort cue descending", log.getvalue())
        self.assertIn("sort cue idle", log.getvalue())

    def test_explicit_letters(self):
        data = fixture(True)
        cells = next(r["cells"] for r in data["rows"] if r["id"] == "r1")
        cells["b"]["beside"]["latest"] = [
            dict(text="bits as labelled", short="labelled bits", head=True, letter=True),
            dict(text="25% 2 bit", measure="rate", head=True, letter=True)]
        cells["a"]["beside"]["latest"] = []
        cells["a"]["beside_in"]["ab"]["latest"] = [
            dict(text="Bolt: mixed weights", measure="rate", head=True, letter=True)]
        star = '<button data-star="r1" aria-label="' + WORDS["star"] + '">*</button>'
        self.plant([
            ('<sup>a,b</sup>', '', 'value letters'),
            ('<sup>a,b</sup>', star, 'place button'),
            ('<sup>a,b</sup>', '<sup>a</sup>', 'value letters'),
            ('<sup>a</sup></span>', '<sup>a,b</sup></span>', 'value letters'),
            (' · bits as labelled · 25% 2 bit', ' · 25% 2 bit', 'place title'),
            ('<p data-mark="a".*?</p>', '', 'data-mark count'),
            ('<sup>b</sup> 25% 2 bit', '<sup>b</sup> labelled bits', 'data-mark text'),
            ('data-mark="b"( title="25% 2 bit"><sup>)b', r'data-mark="a"\1a', 'said paragraph'),
            ('title="bits as labelled"', 'title="labelled bits"', 'letter title'),
            (r'class="n best"><b class="v">10\.3', 'class="n"><b class="v">10.3', 'best saw'),
            ('−15%', '0%', 'gap percentage'),
            ('(<tr data-line="r1">.*?</tr>)(<tr data-line="r4">.*?</tr>)', r'\2\1', 'table lines sorted'),
        ], data, standin=True, sort="b", by="rate")
        self.plant([
            ('<sup>a,b,c</sup>(.*?data-runtime="a".*?<span class="m">)', r'<sup>a,b</sup>\1<sup>c</sup>',
             'value letters'),
            (' · Bolt: mixed weights"', '"', 'place title'),
            ('<sup>c</sup> mixed weights', '<sup>c</sup> Bolt: mixed weights', 'data-mark text'),
        ], data, standin=True, compare="ab", open=["r1"])
        claims = checker.census(checker.Catalogue(data))["letters"]
        self.assertEqual({(t, m, name) for r, t, v, m, pair, name in claims
                          if (r, v, pair) == ("r1", "latest", "ab")},
                         {("b", "rate", "labelled bits"), ("b", "wait", "labelled bits"),
                          ("b", "size", "labelled bits"), ("b", "rate", "25% 2 bit"),
                          ("b", "rate", "mixed weights")})

    def test_labels(self):
        data = fixture(True)
        word = "bits as labelled, not read from the file"
        # Quotation marks, markup, both separators, a number after a colon and a runtime's name are all label.
        hard = '4" <QAT> & co; Core: 12'
        cells = {r["id"]: r["cells"] for r in data["rows"]}

        def entry(text, *labels):
            return dict(text=text, measure="rate", head=True, letter=True, labels=list(labels))

        cells["r1"]["b"]["beside"]["latest"] = [entry(word, "Q4_K_M", hard)]
        # This one stands at Bolt's number and brings one label that is there already.
        cells["r1"]["a"]["beside"]["latest"] = [entry("Bolt: " + word, "Q4_K_M", "4-bit QAT")]
        cells["r9"]["b"]["beside"]["latest"] = [entry(word, "other file")]
        below = r'(<p data-mark="a".*?)'
        self.plant([
            (below + ' / &quot;4-bit QAT&quot;', r'\1', 'data-mark text'),
            (below + '(&quot;4-bit QAT&quot;) / (&quot;other file&quot;)', r'\1\3 / \2', 'data-mark text'),
            ('(&quot;other file&quot;)</p>', r'\1 / &quot;Q4_K_M&quot;</p>', 'data-mark text'),
            ('(&quot;other file)&quot;</p>', r'\1</p>', 'data-mark text'),
            (': &quot;other file&quot;">', '">', 'place title'),
            ('4&quot; &lt;QAT', '4 &lt;QAT', 'place title'),
            ('(<li data-about="r9 b">[^<]*?): &quot;other file&quot;', r'\1', 'about words'),
            ('(<li data-about="r9 b">[^<]*&quot;other file)&quot;', r'\1', 'about words'),
        ], data, standin=True, sort="b", by="rate", open=["r9"])
        self.plant([
            (r'; Core: 12(?=&quot;)', '', 'place title'),
            (below + '; Core: 12', r'\1', 'data-mark text'),
        ], data, standin=True, compare="ab")

    def test_labelled_word_within_another(self):
        data = fixture(True)
        word = "bits as labelled, not read from the file"
        for r in data["rows"]:
            for c in r["cells"].values():
                c.pop("beside", None)
                c.pop("beside_in", None)
        cell = next(r for r in data["rows"] if r["id"] == "r9")["cells"]["b"]
        # Core has no number in r9, so the word about it stands at Bolt's number, with the name.
        cell["beside"] = {"latest": [dict(text=text, measure="rate", head=True, letter=True, labels=[label])
                                     for text, label in ((word, "Q4_K_M"), ("Core: " + word, "4-bit QAT"))]}
        self.plant([
            ('<sup>a,b</sup>', '<sup>b</sup>', 'value letters'),
            ('(<sup>a</sup> ' + word + '): &quot;Q4_K_M&quot;', r'\1', 'data-mark text'),
            ('&quot;Q4_K_M&quot;(</p>.*?)&quot;4-bit QAT&quot;(</p>)',
             r'&quot;4-bit QAT&quot;\1&quot;Q4_K_M&quot;\2', 'data-mark text'),
        ], data, standin=True, measure="rate")

    def test_frequent_letter(self):
        data = fixture()
        data.update(rows=[], models=[], changes=[], differs=[], left_out=[])
        for i in range(8):
            data["models"].append(dict(id=str(i), label=f"Model {i}"))
            word = dict(text="mixed file" if i < 6 else "ordinary note", head=True, letter=i < 6)
            cell = dict(all=[12], show={"latest": dict(rate=12)}, beside={"latest": [word]})
            data["rows"].append(dict(id=f"x{i}", model=str(i), condition="q", cells={"b": cell},
                                     machine="desk", processor="cpu", task="text"))
        self.plant([
            ('<p data-mark="a".*?</p>', '<p data-common>mixed file (6 of 8 numbers)</p>', 'data-common count'),
            ('<sup>a</sup></span>', '</span>', 'value letters'),
            ('data-star="x6"', 'data-star="x0"', 'place button'),
        ], data, standin=True, measure="rate")

    def test_caveat_star(self):
        self.plant([
            ('aria-label="measured with a caveat, see Details"', 'aria-label="more in Details"', 'place button'),
            ('</sup> measured with a caveat, see Details', '</sup> more in Details', 'data-stars text'),
        ], standin=True)
        self.check_words_copy("star", "more in Details")

    def test_beside_letters(self):
        self.plant([
            (r'<p data-mark="a"[^>]*>.*?</p>', '', 'data-mark count'),
            ('<sup>a,b,c</sup>', '<sup>b,c</sup>', 'value letters'),
            ('data-mark="a"', 'data-mark="z"', 'said paragraph'),
            ('<sup>a,b,c</sup>', '<sup>a</sup><sup>b,c</sup>', 'value letters'),
            ('<sup>a,b,c</sup>', '<sup>ab,c</sup>', 'value letters'),
            ('<p data-mark="a"', '<p hidden data-mark="a"', 'hidden p'),
            ('<sup>a,b,c</sup>', '<sup>b,a,c</sup>', 'value letters'),
            ('<sup>a,b,c</sup>', '<sup>a,b,c,c</sup>', 'value letters'),
            ('<sup>a,b,c</sup>', '<sup>a,b,c,z</sup>', 'value letters'),
            ('<sup>b</sup> Noise', '<sup>b</sup> Tolerance of ten percent', 'data-mark text'),
            ('(<p data-mark="b" title=")Tolerance of twenty percent · ', r'\1', 'letter title'),
            ('(<p data-mark="a" title=")[^"]+', r'\1Nobody said this', 'letter title'),
            ('(<sup>a</sup>) Not measured in turns(</p>.*?<sup>b</sup>) Noise',
             r'\1 Noise\2 Not measured in turns', 'data-mark text'),
            ('(<p data-mark="a".*?</p>)(<p data-mark="b".*?</p>)', r'\2\1', 'said paragraph'),
        ], sort="b", by="rate")

    def test_page_head(self):
        data = fixture(True)
        data["made"]["at"] = "2026-12-30T00:01:00+09:00"
        self.plant([
            ("Updated Dec 30", "Updated Dec 29", "page head"),
            ("Updated ", "", "page head"),
            (r"Updated Dec 30 · (<a .*?</a>)", r"\1 · Dec 30", "page head"),
            ("Dec 30 · ", "Dec 30 / ", "page head"),
            ('href="https://example.org/"', 'href="https://example.org/wrong"', "made link"),
            ('(<a href="https://example.org/">)fixture</a>', r"\1</a>fixture", "made link"),
        ], data)
        del data["made"]["link"]
        data["differs"] = []
        self.plant([
            ("fixture", '<a href="https://example.org/">fixture</a>', "made link"),
            ("</header>", "</header><p data-differs-count></p>", "data-differs-count lines"),
        ], data)

    def test_differs_count(self):
        count = r'(<p data-differs-count>.*?</p>)'
        self.plant([
            (count, "", "data-differs-count lines"),
            (count, r"\1\1", "data-differs-count lines"),
            ("<p data-differs-count>", "<div data-differs-count>", "data-differs-count lines"),
            ("1 cell and 1 other place", "2 cells and 1 other place", "data-differs-count text"),
            ("<p data-differs-count>", "<p data-differs-count>More ", "data-differs-count text"),
            ("</header>" + count, r"\1</header>", "data-differs-count position"),
            (count + '(<div class="controls">)', r"\2\1", "data-differs-count position"),
            (count + r'([\s\S]*?)(<details class="differs".*?</details>)', r"\1\3\2", "differs position"),
            ("<p data-differs-count>", "<p data-differs-count><ul></ul>", "data-differs-count contents"),
        ])
        self.plant([(count, "", "data-differs-count lines")], find="no match")

    def test_differs_position(self):
        self.plant([(r'(<details class="differs" data-differs>.*?</details>)([\s\S]*)', r'\2\1', 'differs position'),
                    ('<summary>Checked by a second program', '<summary>Unclear', 'differs count')])
        self.plant([], find="no match")

    def test_letters_after_name(self):
        self.plant([
            ('<sup>a,b,c</sup>(.*?<span class="m">)<sup>b</sup>',
             r'<sup>b,c</sup>\1<sup>a,b</sup>', 'value letters'),
            (' · Bolt: Not measured in turns">', '">', 'letter title'),
            (' · Bolt: Not measured in turns · Tolerance', ' · Tolerance', 'place title'),
            ('<sup>c</sup> Core: faster', '<sup>c</sup> faster', 'data-mark text'),
            ('<sup>b</sup><button', '<sup>b</sup><small data-of="b">Bolt<sup>a</sup></small><button',
             'place text order'),
        ])

    def test_transferred_titles(self):
        data = fixture(True)
        row = next(r for r in data["rows"] if r["id"] == "r1")
        row["cells"]["a"]["beside"]["latest"].extend([
            dict(text="Bolt: new 1", head=True, short="Bolt: different", holds=["rate"]),
            dict(text="Bolt: new 2", head=True, short="Bolt: different", holds=["rate"]),
            "Bolt: warning"])
        self.plant([
            (" · Bolt: new 1", "", "place title"),
            (" · Bolt: new 2", " · Bolt: different", "place title"),
            (" · Bolt: warning", "", "place title"),
            (" · Bolt: new 1", " · Bolt: Not measured in turns · Bolt: new 1", "place title"),
        ], data)

    def test_new_heads(self):
        data = fixture(True)
        data["runtimes"][3]["label"] = "One More"
        data["runtimes"][4]["label"] = "Blue Zinc"
        self.plant([
            ('Desk · CPU<small', 'Phone · CPU<small', 'data-part label'),
            ('<small class="key">.*?</small>', '', 'green key'),
            ('best, or too close to call', 'best', 'green key'),
            ('<b class="n best">', '<b class="n">', 'green key markup'),
            ('Phone · GPU</th>', 'Phone · GPU<small class="key">best</small></th>', 'green key'),
            ('class="rt home"', 'class="rt"', 'runtime tag'),
            ('class="rt"', 'class="rt home"', 'runtime tag'),
            ('<span>Blue</span> <span>Zinc</span>', '<span>Blue Zinc</span>', 'runtime tag'),
            ('(<span class="rt home">.*?</span></span>)(</button>)', r'\2\1', 'runtime tag'),
            ('<small>v1.71</small>', '<small>v1.51</small>', 'column release'),
            ('<small></small>', '<small>v1.81</small>', 'column release'),
            ('<small></small>', '', 'column release'),
            ('</thead>', '<tr><th>old words</th></tr></thead>', 'head rows'),
        ], data, sort="b", by="rate")
        # Sorting puts the other of two equally frequent releases first.
        self.plant([('<small>engine 1.0 .*?</small>', '<small>build 012345678</small>', 'column release')],
                   sort="a", by="rate")
        self.plant([('<small>v1.12</small>', '<small>v1.51</small>', 'column release')], fixture(),
                   sort="b", by="rate", others=True)

    def test_line_and_cell(self):
        self.plant([
            ('<span data-model[^>]*>Solo</span>', '', 'model heading'),
            ('<span data-model([^>]*)>Solo</span>', r'<strong data-model\1>Solo</strong>', 'model heading'),
            ('<strong data-model([^>]*)>Solo</strong>', r'<span data-model\1>Solo</span>', 'model heading'),
            ('<small>Dec 27</small><button data-open', '<button data-open', 'line day'),
            ('<small>Dec 27</small><button data-open', 'Dec 27<button data-open', 'line small'),
            ('<small>Dec 27</small><button data-open', '<small>Dec 28</small><button data-open', 'line day'),
            ('(<small>Dec 27</small>)(<button data-open=.*?</button>)', r'\2\1', 'line heading text'),
            ('<span class="n">', '<span class="n best">', 'best saw'),
            ('<span class="n best">', '<span class="n">', 'best saw'),
            ('<b class="v">10.3</b>', '<b class="v">100</b>', 'b.v saw'),
            (' · Not checked · ', ' · ', 'place title'),
            (' · experimental · ', ' · made up · ', 'place title'),
            ('<span class="dot"> · </span><span class="date">Dec 20</span>', '', 'small release'),
            ('<span class="date">Dec 20</span>', '<span class="date">Dec 20</span><span class="date">Dec 20</span>', 'small release'),
            ('<span>v1.51</span>', '<span>v1.51</span><span>Dec 27</span>', 'small release'),
            ('(<b class="v">34.2</b></span><span class="m"></span>)</div>',
             r'\1<small><span>v1.71</span></small></div>', 'small release'),
        ])
        self.plant([
            ('Dec 27 · 1 of 2 runtimes', 'Dec 27 · 2 of 2 runtimes', 'coverage'),
            ('title="v1.12"', 'title="v1.12 · Dec 27"', 'place title'),
            ('<span>Bolt stable release long uncut</span>', r'\g<0><span>Dec 27</span>', 'small release'),
        ], view="same")
        self.plant([('Nov 2, 2025</small><button data-open="r1"', 'Dec 27</small><button data-open="r1"',
                     'line day')], view="fast")

    def test_star(self):
        label = json.loads(CHECK.with_name("words.json").read_bytes())["star"]
        star = rf'<button data-star="r1" aria-label="{label}">\*</button>'
        self.plant([
            (star, '', 'place button'),
            (star, r'\g<0>\g<0>', 'place button'),
            ('data-star="r1"', 'data-star="r9"', 'place button'),
            (f'aria-label="{label}"', 'aria-label="Other"', 'place button'),
            (r'(<sup>a,b,c</sup>)(' + star + ')', r'\2\1', 'place markup'),
            ('<sup>d</sup></span>', f'<button data-star="r9" aria-label="{label}">*</button></span>',
             'value letters'),
            ('<p data-stars>.*?</p>', '', 'data-stars count'),
            ('(<p data-mark="d".*?</p>)(<p data-stars>.*?</p>)', r'\2\1', 'said paragraph'),
            (rf'<sup>\*</sup> {label}', '<sup>*</sup> Wrong', 'data-stars text'),
            ('(<li data-about="r1 b">.*?)Not checked', r'\1', 'about words'),
        ], open=["r1"])

    def test_compact_distance(self):
        self.plant([
            ('data-to="31"', 'data-to="85"', 'gap rival'),
            ('<small>Arc</small>', '<small>Arc 9.88</small>', 'gap caption'),
            ('<small>Arc</small>', '<small>Bolt</small>', 'gap caption'),
            (r'<b>\+3.8%</b>', '<b>−3.8%</b>', 'gap percentage'),
        ], compare="ab")
        self.plant([
            ('<small>Arc Test build: 12.0, other file</small>', '<small>Arc</small>', 'gap caption'),
            ('<small>Arc 25.0, other file</small>', '<small>Arc 25.0</small>', 'gap caption'),
            ('<small>Arc 111, Dec 18</small>', '<small>Arc 111</small>', 'gap caption'),
        ])

    def test_gap_release_and_file(self):
        data = fixture(True)
        both = "<small>Arc Test build: 12.0, other file</small>"
        release = "<small>Arc Test build: 12.0</small>"
        self.plant([(both, release, "gap caption")], data)
        data["numbers"]["85"]["file"].update(name=data["numbers"]["31"]["file"]["name"], mark="rev:leaf")
        self.plant([(release, both, "gap caption")], data)

    def dated(self):
        data = fixture(True)
        for ref, began in (("12", "2026-12-28"), ("31", "2026-12-21"),
                           ("15", "2025-11-03"), ("84", "2026-12-19")):
            data["numbers"][ref]["began"] = began
        return data

    def test_began_places(self):
        self.plant([
            ('Dec 28</small><button data-open="r1"', 'Dec 27</small><button data-open="r1"', 'line day'),
            ('<span class="date">Dec 21</span>', '<span class="date">Dec 20</span>', 'small release'),
            ('title="v1.12 · Dec 28', 'title="v1.12 · Dec 27', 'place title'),
            ('title="v1.71 · Dec 27', 'title="v1.71', 'place title'),
        ], self.dated())

    def test_began_frequency(self):
        # Two different comparison days can contribute to one printed date.
        data = self.dated()
        data["numbers"]["82"]["began"] = "2026-12-28"
        data["numbers"]["87"] = dict(data["numbers"]["71"], day="2026-12-28")
        row = next(r for r in data["rows"] if r["id"] == "r9")
        row["cells"]["b"]["show"]["latest"]["wait"] = 87
        row["cells"]["b"]["all"].insert(0, 87)
        self.plant([
            ('Dec 28</small><button data-open="r9"', 'Dec 27</small><button data-open="r9"', 'line day'),
        ], data)

    def test_began_same(self):
        self.plant([
            ('Dec 28 · 1 of 2 runtimes', 'Dec 27 · 1 of 2 runtimes', 'line day'),
            ('title="v1.12"', 'title="v1.12 · Dec 28"', 'place title'),
            ('<span>Bolt stable release long uncut</span>', r'\g<0><span>Dec 28</span>', 'small release'),
            ('<td>Dec 28</td>', '<td>Dec 27</td>', 'detail 12 day'),
        ], self.dated(), view="same", open=["r1"])

    def day_and_counts(self):
        data = self.dated()
        numbers = data["numbers"]
        rows = {r["id"]: r for r in data["rows"]}
        rows["r7"]["day"] = {"same": "2026-12-26"}  # No number shown.
        # Only Delay on r9 and Zinc on r13 add Dec 27 to those lines.
        numbers["87"] = dict(numbers["71"])
        bolt = rows["r9"]["cells"]["b"]
        bolt["all"].append(87)
        bolt["show"]["same"]["wait"] = 87
        for ref in ("71", "82"):
            numbers[ref]["began"] = "2026-12-28"
        numbers["12"]["passes"] = 12
        numbers["12"]["values"]["rate"].update(runs=3, passes=9)
        numbers["12"]["values"]["wait"]["passes"] = 1
        numbers["15"]["values"]["rate"]["passes"] = 9
        numbers["51"]["values"]["rate"]["runs"] = 2
        return data

    def test_day_and_counts(self):
        data = self.day_and_counts()
        self.plant([], data, view="same", others=True, open=["r1", "r3"])
        self.plant([], data, view="same", measure="rate", compare="ab", others=True)
        self.plant([], data, view="latest", measure="wait", open=["r1"])

    def test_day_and_counts_faults(self):
        data = self.day_and_counts()
        self.plant([
            ('Dec 28 · 1 of 2 runtimes', 'Dec 27 · 1 of 2 runtimes', 'line day'),
            ('Dec 27–Dec 28</small><button data-open="r9"', 'Dec 27</small><button data-open="r9"', 'line day'),
            ('Dec 27–Dec 28 · 2 of 2', 'Dec 27-Dec 28 · 2 of 2', 'line small'),
            ('Dec 26</small><button data-open="r7"', 'Dec 27</small><button data-open="r7"', 'line day'),
            ('3 · 9 passes', '7 · 12 passes', 'detail 12 rate'),
            ('<small>3 · 9 passes</small>', '', 'detail 12 rate'),
            ('<small>3 · 9 passes</small>', ' 3 · 9 passes', 'detail 12 rate'),
            (r'up to 11\.6</small>', 'up to 11.7</small>', 'detail 12 rate'),
            ('1 pass</small>', '1 passes</small>', 'detail 12 wait'),
            (r'9\.20–11\.3</small>', r'\g<0><small>7 · 12 passes</small>', 'detail 12 size'),
            ('<small>9 passes</small>', '<small>9 pass</small>', 'detail 15 rate'),
            ('<small>2</small>', '', 'detail 51 rate'),
        ], data, view="same", others=True, open=["r1", "r3"])
        self.plant([
            ('Dec 28 · 2 of 2 runtimes', 'Dec 27–Dec 28 · 2 of 2 runtimes', 'line day'),
            ('Dec 28</small><button data-open="r9"', 'Dec 27–Dec 28</small><button data-open="r9"', 'line day'),
        ], data, view="same", measure="rate", compare="ab", others=True)

    def test_began_gap(self):
        self.plant([
            ('Arc 111, Dec 19', 'Arc 111, Dec 18', 'gap caption'),
            ('Arc v1.82 · Dec 19 · 111', 'Arc v1.82 · Dec 18 · 111', 'gap title'),
        ], self.dated())

    def test_began_records(self):
        self.plant([
            ('<td>Nov 3, 2025</td>', '<td>Nov 2, 2025</td>', 'detail 15 day'),
            ('<td>Jun 5, 2024</td>', '<td></td>', 'detail 16 day'),
            ('6 fields</summary><div>Session: run 12',
             '7 fields</summary><div>began: 2026-12-28</div><div>Session: run 12', 'more extra lines'),
        ], self.dated(), open=["r1"])

    def test_held_words(self):
        data = fixture(True)
        row = next(r for r in data["rows"] if r["id"] == "r1")
        row["cells"]["b"]["beside"]["latest"] = [
            dict(text="estimate", holds=["rate"]),
            dict(text="an estimate here", holds=["rate"]),
            dict(text="here", measure="rate"),
            dict(text="private", details=True)]
        row["cells"]["a"]["beside"]["latest"] = []
        row["cells"]["a"]["beside_in"]["ab"]["latest"] = [
            dict(text="Bolt: second reason", holds=["rate"])]
        self.plant([
            ('<sup>a,b</sup>', '<sup>a,b,c</sup>', 'value letters'),
            ('<sup>a,b</sup>', '<sup>a,b</sup><button data-star="r1" aria-label="more in Details">*</button>',
             'place button'),
            ('<sup>a,b</sup>', '<sup>a</sup>', 'value letters'),
            (' · Bolt: second reason">', '">', 'place title'),
            ('<sup>b</sup> second reason', '<sup>b</sup> Bolt: second reason', 'data-mark text'),
            ('(<td data-row="r1" data-runtime="b" data-measure="wait".*?<span class="m">)<button.*?</button>',
             r'\1<sup>a</sup>', 'value letters'),
        ], data, compare="ab", open=["r1"])
        self.plant([('an estimate here">', 'an estimate here · Bolt: second reason">', 'letter title')],
                   data, measure="rate")
        row["cells"]["b"]["beside"]["latest"] = [dict(text=f"word {i:02}", holds=["rate"]) for i in range(27)]
        self.plant([('z,aa</sup>', 'z,ba</sup>', 'value letters'),
                    ('data-mark="aa"', 'data-mark="ba"', 'said paragraph')], data, measure="rate")

    def test_numeric_letter(self):
        data = fixture(True)
        for key, amount in (("r1", "11,738"), ("r9", "470.2")):
            r = next(r for r in data["rows"] if r["id"] == key)
            r["cells"]["b"]["beside"]["latest"] = [dict(text="faster: " + amount, holds=["rate"])]
            r["cells"]["a"]["beside"] = {}
        self.plant([
            ('Zed &amp; &lt;pro&gt; Quantized 11,738', 'Twin Quantized 11,738', 'data-mark text'),
            ('Twin Quantized 470.2', 'Twin Quantized 470.1', 'data-mark text'),
            ('faster: 11,738 · faster: 470.2', 'faster: 11,738', 'letter title'),
            ('(<sup>a</sup> faster: )(.*?11,738), (Twin Quantized 470.2)', r'\1\3, \2', 'data-mark text'),
        ], data, sort="b", by="rate")

    def test_common_counts(self):
        data = fixture()
        data["rows"], data["models"], data["changes"], data["differs"] = [], [], [], []
        for i in range(10):
            data["models"].append(dict(id=str(i), label=f"Model {i}"))
            cells = {}
            for t, ref in [("b", 12), ("a", 61)]:
                words = ["shared"] if i < 6 else []
                if t == "b" and i < 6:
                    words.extend(["warm", "warm", dict(text="slow", measure="rate")])
                if t == "a" and i < 5:
                    words.append(dict(text="rare", measure="wait"))
                cells[t] = dict(all=[ref], show={"latest": dict(rate=ref, wait=ref)}, beside={"latest": words})
            data["rows"].append(dict(id="x"+str(i), model=str(i), condition="q", cells=cells,
                                     machine="desk", processor="cpu", task="text"))
        data["numbers"]["61"]["runtime"] = "a"
        self.plant([
            ('shared \\(24 of 40 numbers\\)', 'shared (25 of 40 numbers)', 'data-common text'),
            ('Bolt: warm \\(12 of 20 numbers\\)', 'Bolt: warm (12 of 40 numbers)', 'data-common text'),
            ('Bolt, speed: slow', 'Bolt, delay: slow', 'data-common text'),
            ('Bolt: warm', 'Arc: warm', 'data-common text'),
            ('<p data-common>', '<p data-common>rare (5 of 10 numbers)</p><p data-common>', 'data-common count'),
            ('(<p data-stars>.*?</p>)(<p data-common>.*?</p>)', r'\2\1', 'said paragraph'),
            ('(<td data-row="x0" data-runtime="b".*?<span class="m">)',
             r'\1<button data-star="x0" aria-label="more in Details">*</button>', 'place button'),
        ], data)
        data["rows"][0]["cells"]["a"]["beside"]["latest"].append(dict(text="warm", holds=["rate"]))
        self.plant([('<p data-common>', '<p data-common>Bolt: warm (12 of 20 numbers)</p><p data-common>',
                     'data-common count')], data)

    def test_machine_note(self):
        data = self.view
        data["machines"][0]["behind"] = "phone"
        data["rows"].append(dict(data["rows"][0], id="extra", processor="gpu"))
        data["notes"].append(dict(title="Cooling", text="Fan cooled", table=dict(machine=["desk"])))
        note = '<p data-note="1">Fan cooled</p>'
        # The phone comes first, then both desk tables in a fold.
        self.plant([
            (note, '', 'table notes'),
            (note, note * 2, 'table notes'),
            ('(<p class="about">.*?)' + note, note + r'\1', 'table notes'),
            ('<footer>', '<footer><p>Fan cooled</p>', 'table note at foot'),
        ], data)
        self.plant([('(<table data-part="desk gpu".*?</table></div>)' + note, r'\1', 'table notes')],
                   data, machine="desk")
        self.plant([('<p class="about">', note + r'\g<0>', 'table notes')],
                   data, machine="phone", processor="gpu")

    def test_machine_note_choices(self):
        data = self.view
        data["machines"][0]["kind"] = "Desktop"
        data["machines"][1]["kind"] = "Mobile"
        data["machines"][2]["kind"] = "Desktop"
        data["rows"].append(dict(data["rows"][0], id="extra", machine="empty"))
        both = ["desk", "phone"]
        data["notes"] += [
            dict(title="Power", text="Plugged in", table=dict(machine=both)),
            dict(title="Cooling", text="Fan cooled", table=dict(machine=both, kind=["Desktop"])),
            dict(title="Day", text="Same day", table=dict(machine=["phone"], one_day=True)),
            dict(title="Days", text="Different days", table=dict(machine=["phone"], one_day=False)),
            dict(title="Other kind", text="No match", table=dict(machine=["phone"], kind=["Desktop"], one_day=False)),
            dict(title="Old machine", text="Retired", table=dict(machine=["gone"])),
        ]
        same = '<p data-note="3">Same day</p>'
        different = '<p data-note="4">Different days</p>'
        for mode, right, wrong in (("latest", different, same), ("same", same, different)):
            self.plant([
                ('(<p data-note="1">Plugged in</p>)(<p data-note="2">Fan cooled</p>)', r'\2\1', 'table notes'),
                ('<p data-note="1">Plugged in</p>' + right, right, 'table notes'),
                (right, wrong, 'table notes'),
                ('<p class="about">', r'<p data-note="6">Retired</p>\g<0>', 'table notes'),
            ], data, view=mode)

    def test_table_sequence(self):
        data = fixture(True)
        data["machines"][1]["kind"] = "Mobile"
        data["notes"].append(dict(text="Battery", title="Phone only",
                                  table=dict(kind=["Mobile"], one_day=False)))
        self.plant([
            ('<p data-note="2">Fan cooled', '<p data-note="3">Battery', 'table notes'),
            ('<p data-note="2">Fan cooled</p>', '', 'table notes'),
            ('(<p data-note="2">Fan cooled</p>)', r'\1\1', 'table notes'),
            ('(<div data-said>.*?</div>)(<p data-note="2">.*?</p>)', r'\2\1', 'words below table'),
            ('(<p data-note="2">.*?</p>)(<p class="about">.*?</p>)', r'\2\1', 'table notes'),
            ('(<p class="about">.*?</p>)', r'\1\1', 'legend count'),
            ('<p class="about">.*?</p>', '', 'legend count'),
            ('About Latest · Green means fast', 'Green means fast · About Latest', 'legend sentence'),
            (' data-differs>', '>', 'differs origin'),
            ('(<section class="changes">.*?</section>)(<footer>.*?</footer>)', r'\2\1', 'page text'),
            ('(<p class="about">.*?</details>)(<div class="scroll">.*?<p data-note="3">.*?</p>)',
             r'\2\1', 'about position'),
        ], data)
        self.plant([
            ('(<p role="status">.*?</p>)(<p class="about">.*?</p>)', r'\2\1', 'page text'),
            ('(<p class="about">.*?</p>)(<details class="differs".*?</details>)', r'\2\1', 'page text'),
            ('<details class="differs".*?</details>', '', 'differs fold'),
        ], data, find="nonexistent")
        self.plant([('<p class="about">', '<div data-said></div><p class="about">', 'data-said count')],
                   data, machine="phone", processor="gpu")

    def test_undecided(self):
        data = fixture(True)
        row = next(r for r in data["rows"] if r["id"] == "r1")
        row["undecided"] = {"latest": ["Unclear", "Check again"], "fast": ["Old build"]}
        self.plant([
            ('<section><h2>Compared, but not certain</h2>.*?</section>', '', 'undecided heading'),
            ('<h2>Compared, but not certain</h2>', 'Compared, but not certain', 'undecided heading'),
            ('<div>Check again</div>', '', 'open sentences'),
            ('<div>Unclear</div>', '<div>Old build</div>', 'open sentences'),
            ('(<section><h2>Not compared.*?</section>)(<section><h2>Compared,.*?</section>)',
             r'\2\1', 'open sentences'),
        ], data, open=["r1"])
        self.plant([('Old build', 'Check again', 'open sentences')], data, view="fast", open=["r1"])

    def test_widths(self):
        data = fixture(True)
        data["measures"][0]["improved"] = "faster"
        width = dict(machine="desk", processor="cpu", task="text", measure="rate", percent=25.0)
        data["widths"] = [width, dict(width, task="photo", percent=40),
                          dict(width, machine="phone", processor="gpu", percent=15)]
        line = "<small data-width>green to about 20% behind the best</small>"
        self.plant([
            (line, "", "group width"),
            (line, line.replace("20%", "25%"), "group width"),
            (line, line.replace("20%", "13%"), "group width"),
            (line, line.replace("behind the best", "faster"), "group width"),
            (line, line.replace("data-width", "data-other"), "group width"),
            (line, line + line, "group width"),
            ("<small>items</small>" + line, line + " <small>items</small>", "group text"),
            ("Delay <small>items</small>", r"\g<0>" + line, "group width"),
        ], data, standin=True)
        self.plant([("Speed <small>items</small>", r"\g<0>" + line.replace("20%", "13%"), "group width")],
                   data, standin=True, machine="phone", processor="gpu", measure="rate")
        for p, expected, wrong in [(5, "4.8", "4.7"), (30, "23", "23.1"), (10, "9.1", "10")]:
            width["percent"] = p
            self.plant([(re.escape("green to about " + expected + "%"), "green to about " + wrong + "%", "group width")],
                       data, standin=True)
        data["widths"].append(dict(width, measure="wait", percent=2.5))
        self.plant([(r"2\.4% behind the best", "2.5% behind the best", "group width")], data, standin=True, compare="ab")
        for p, expected in ((5, "4.8"), (11.05, "10"), (12.5, "11")):
            data["widths"][-1]["percent"] = p
            self.plant([(re.escape("green to about " + expected + "%"), "green to about 9.9%", "group width")],
                       data, standin=True, compare="ab")
        data["measures"][1]["between"] = False
        self.plant([("Delay <small>items</small>", r"\g<0>" + line, "group width")], data, standin=True)

    def test_only_reachable_releases(self):
        data = self.releases()
        data["rows"] = [r for r in data["rows"] if r["machine"] == "phone"]
        required = checker.census(checker.Catalogue(data))
        self.assertEqual(required["release lines"], {("b", "one", "v1.15")})
        self.assertNotIn(("releases",), required["folds"])

    def test_compared_nonzero_parts(self):
        data = fixture(True)
        counts = dict(of=6, worse=0, better=0, little=0, open=0, apart=0, alone=6)
        data["compared"] = [dict(runtime="b", release="v1.12", measures=dict(
            rate=counts, wait=dict(counts, apart=6, alone=0, again=2),
            size=dict(counts, alone=0, better=6)))]
        data["unsettled"] = [dict(data["changes"][0], changed=None, way="slower", percent=50, from_value=40, to_value=20)]
        alone = '6 with no older number'
        apart = '6 measured in another way or with another file'
        self.plant([
            (alone, '0 measured in another way or with another file, ' + alone, 'compared count'),
            (alone, '', 'compared count'),
            (r'<small>Not compared: 6 with no older number\.</small>', '', 'compared count'),
            (alone, '(2 of them more than 5% slower, not settled), ' + alone, 'compared count'),
            (apart, '', 'compared count'),
            (r'</a>\)\.', '</a>), 0 with no older number.', 'compared count'),
            (r' \(<a data-unsettled .*?</a>\)', '', 'unsettled link'),
            ('6 of 6 compared: 0 slower, 6 faster', r'\g<0><small>Not compared: .</small>', 'compared count'),
        ], data, standin=True)

    def test_compared(self):
        data = fixture(True)
        data["measures"][1].update(worse="more time", improved="less time")
        counts = dict(of=10, worse=1, better=2, little=1, open=1, apart=2, alone=3)
        # Both renderers agree on this case. Single reasons are checked on PAGE.
        none = dict(of=5, worse=0, better=0, little=0, open=0, apart=1, alone=4)
        data["compared"] = [
            dict(runtime="b", release="v1.12", measures=dict(rate=counts, wait=counts)),
            dict(runtime="a", release="one", program="cpu", measures=dict(wait=none)),
            dict(runtime="a", release="one", program="gpu", measures=dict(rate=dict(none, better=5, apart=0, alone=0)))]
        self.plant([
            ('<section class="compared">.*?</section>', '', 'compared tables'),
            ('<h2>New releases against older ones</h2>', '', 'compared heading'),
            ('(<section class="compared">.*?</section>)(<section class="changes">.*?</section>)',
             r'\2\1', 'page text'),
            ('(<table data-compared>.*?<tbody>)(<tr>.*?</tr>)(<tr>.*?</tr>)', r'\1\3\2', 'compared release'),
            ('(<table data-compared>.*?<tbody>)<tr>.*?</tr>', r'\1', 'compared rows'),
            ('Newest release</th><th scope="col">Speed', 'Newest release</th><th scope="col">Delay',
             'compared headings'),
            ('(data-compared>.*?class="rt) home', r'\1', 'runtime tag'),
            ('</span> Bolt stable release long uncut<small data-since>', '</span> v1.12<small data-since>', 'compared release'),
            ('one \\(cpu\\)</th>', 'one</th>', 'compared release'),
            ('1 slower, 2 faster', '2 slower, 1 faster', 'compared cell'),
            ('1 more time', '1 slower', 'compared cell'),
            ('2 less time', '2 faster', 'compared cell'),
            (', 1 about the same', '', 'compared cell'),
            (', 1 undecided', '', 'compared cell'),
            ('0 slower, 5 faster', '0 slower, 5 faster, 0 undecided', 'compared cell'),
            ('5 of 10 compared', '6 of 10 compared', 'compared cell'),
            ('(5 of 10 compared): ([^<]+)', r'\2<small>\1</small>', 'compared cell'),
            ('0 of 5 compared', r'\g<0>: 0 slower, 0 faster', 'compared cell'),
            ('<td>0 of 5 compared', '<td title="">0 of 5 compared', 'compared title'),
            ('<small>Not compared:', '<small title="old counts">Not compared:', 'compared title'),
            ('3 with no older number', '4 with no older number', 'compared count'),
            (', 3 with no older number', '', 'compared count'),
            ('2 measured in another way', '1 measured in another way', 'compared count'),
            ('<small>(Not compared: [^<]+)</small>', r'\1', 'compared count'),
            ('<small>Not compared: [^<]+</small>', '', 'compared count'),
            ('0 slower, 5 faster', r'\g<0><small>Not compared: 0 measured in another way or with another file, '
             '0 with no older number.</small>', 'compared count'),
            ('0 of 5 compared', '<small>0 of 5 compared</small>', 'compared count'),
            ('(data-compared>.*?)<td>—</td>', r'\1<td>0</td>', 'compared cell'),
        ], data, compare="ab", changes=True)
        self.plant([('1 slower, 2 faster', '0 slower, 0 faster', 'compared cell')],
                   data, find="nonexistent", view="same")
        self.plant([('one \\(gpu\\)</th>', 'one (cpu)</th>', 'compared release')],
                   data, machine="phone", processor="gpu", measure="rate")

    def releases(self):
        data = fixture(True)
        count = dict(of=10, worse=1, better=2, little=1, open=1, apart=2, alone=3, older=1234)
        first = dict(runtime="b", program="one", release="v1.12", machines=["desk", "empty"],
                     measures=dict(rate=count))
        data["compared"] = [
            first, dict(first, release="v1.15", machines=["phone"], measures=dict(wait=dict(count, older=0))),
            dict(first, program="two")]
        return data

    def test_release_machines(self):
        data = self.releases()
        self.plant([
            ('<small data-on>Desk, Empty</small>', '', 'compared machines'),
            ('data-on>Desk, Empty', 'data-on>Desk, Phone', 'compared machines'),
            ('data-on>Desk, Empty', 'data-on>Desk, Empty, Empty', 'compared machines'),
            ('uncut [(]one[)]', 'uncut', 'compared release'),
            ('uncut [(]two[)]', 'uncut (one)', 'compared release'),
            ('1,234 more still', '1,235 more still', 'compared count'),
            (r' 1,234 more still with an older release\.', '', 'compared count'),
            ('number. 1,234 more still', 'number.</small><small>1,234 more still', 'compared count'),
            ('<details data-compared-more>', '<details data-compared-more open>', 'compared fold open'),
            ('<summary>1 more,', '<summary>2 more,', 'compared fold summary'),
            ('<details data-compared-more>.*?</details>', '', 'compared folds'),
            ('<details data-compared-more>.*?</details>', r'\g<0>\g<0>', 'compared folds'),
            ('(data-compared-more>.*?)Preview 15', r'\1Other', 'compared release'),
            ('across all tasks and machines', 'on one machine', 'page text'),
        ], data)
        self.plant([
            ('Preview 15', 'Preview 16', 'compared release'),
            ('the tables show for this machine', 'the tables show for all machines', 'page text'),
            ('with no older number.', 'with no older number. 0 more still with an older release.', 'compared count'),
            ('<table data-compared>', '<details data-compared-more></details><table data-compared>', 'compared folds')
        ], data, machine="phone", processor="gpu", measure="rate")
        del data["compared"][1]
        self.plant([('<footer>', '<section class="compared"></section><footer>', 'extra compared section')],
                   data, machine="phone", processor="gpu", measure="rate")

    def test_compared_again(self):
        data = self.releases()
        data["measures"][0]["worse"] = "more time"
        data["compared"][0]["measures"]["rate"]["again"] = 2
        data["compared"][1]["measures"]["wait"]["again"] = 0
        bracket = r" \((?:<a [^>]+>)?2 of them more than 5% more time, not settled(?:</a>)?\)"
        self.plant([
            (bracket, "", "compared count"),
            ("2 of them", "1 of them", "compared count"),
            ("5% more time", "5% slower", "compared count"),
            ("5% more time", "10% more time", "compared count"),
            ("(data-compared-more>.*?another file),", r"\1 (0 of them more than 5% slower, not settled),", "compared count"),
        ], data)
        data["compared"][1]["measures"]["wait"]["again"] = 1
        self.plant([("1 of them more than 5% slower", "1 of them more than 5% more time", "compared count")], data)

    def test_only_older_releases(self):
        data = self.releases()
        data["compared"][0]["measures"]["rate"] = dict(
            of=0, worse=0, better=0, little=0, open=0, apart=0, alone=0, older=1)
        sentence = "<small>1 more still with an older release.</small>"
        self.plant([
            (sentence, "", "compared count"),
            (sentence, "1 more still with an older release.", "compared count"),
            ("0 of 0 compared", "0 of 1 compared", "compared cell"),
        ], data)

    def test_first_measured(self):
        data = self.releases()
        numbers = data["numbers"]
        numbers["12"]["program"] = "one"
        numbers["91"] = dict(numbers["12"], day="2026-12-25", began="2026-12-24")
        numbers["92"] = dict(numbers["12"], program="two", day="2026-12-20")
        since = "<small data-since>first measured Dec 24</small>"
        self.plant([
            (since, "", "compared since"),
            (since, since.replace("24", "25"), "compared since"),
            (since, since.replace("24", "20"), "compared since"),
            (since, since.replace("data-since", "data-other"), "compared since"),
            ("(" + since + ")(<small data-on>[^<]+</small>)", r"\2\1", "compared release"),
            ("Preview 15<small data-on>", "Preview 15" + since + "<small data-on>", "compared since"),
        ], data, find="nonexistent")
        data["compared"] = [data["compared"][0]]
        del data["compared"][0]["program"]
        self.plant([("first measured Dec 20", "first measured Dec 24", "compared since")], data)
        data["runtimes"][0]["counted_apart"] = ["two"]
        numbers["92"]["label"] = "Separate"
        data["unordered"] = [dict(runtime="b", program="two", numbers=1, of=2)]
        self.plant([("first measured Dec 24", "first measured Dec 20", "compared since"),
                    ("stable release long uncut<small data-since", "Separate<small data-since", "compared release"),
                    ("Bolt [(]two[)]", "Bolt", "unordered sentence")], data, changes=True)

    def test_machine_folds(self):
        data = fixture(True)
        data["machines"][0]["behind"] = "phone"
        data["rows"].append(dict(data["rows"][0], id="extra", processor="gpu"))
        start = '<details data-behind="desk">'
        self.plant([
            ('Desk: 2 tables', 'Desk: 1 table', 'machine fold summary'),
            ('Desk: 2 tables', 'Phone: 2 tables', 'machine fold summary'),
            (start, '<details>', 'machine folds'),
            (start, start + '<details data-behind="desk"></details>', 'machine folds'),
            (start, '<details data-behind="desk" open>', 'machine fold open'),
            ('(data-behind="desk">.*?</summary>)', r'\1</details>', 'machine fold tables'),
            ('(<div class="scroll"><table data-part="phone gpu")',
             r'<details data-behind="desk">\1', 'table machine fold'),
        ], data)
        for choice in (dict(open=["r1"]), dict(processor="cpu")):
            self.plant([('<details data-behind="desk" open>', start, 'machine fold open')], data, **choice)
        self.plant([('<div class="scroll">', start + '</details><div class="scroll">', 'machine folds')],
                   data, machine="desk")

    def test_not_yet(self):
        data = replacement()
        self.plant([
            ('and 2 more', 'and 3 more', 'not-yet sentence'),
            ('Model 0 [(]Arc[)]', 'Model 0', 'not-yet sentence'),
            ('Model 3, Model 4', 'Model 3, Model 3, Model 4', 'not-yet sentence'),
            ('Model 6: Bolt', 'Model 6: Arc', 'not-yet title'),
            ('<small data-not-yet.*?</small>', '', 'not-yet sentences'),
            ('<small data-not-yet.*?</small>', r'\g<0>\g<0>', 'not-yet sentences'),
            ('<a data-place .*?</a>', 'Phone', 'not-yet link'),
            ('machine=phone', 'machine=desk', 'not-yet address'),
            ('others=1', 'others=0', 'not-yet address'),
            ('data-why data-yet', 'data-why', 'data-yet'),
            ('not measured here yet', '—', 'empty place'),
            ('data-yet title="Not measured on this machine yet"', 'data-yet title="missing"', 'why title'),
            ('data-why title="It stopped"', 'data-why data-yet title="It stopped"', 'data-yet'),
            ('It stopped">—', 'It stopped">not measured here yet', 'empty place'),
        ], data)
        self.plant([
            ('and 1 more', 'and 2 more', 'not-yet sentence'),
            ('data-why data-yet', 'data-why', 'data-yet'),
            ('view=fast', 'view=latest', 'not-yet address'),
        ], data, view="fast")
        self.plant([
            ('Model 0: Arc', 'Model 0: Arc, Bolt', 'not-yet title'),
            ('compare=ab', 'compare=all', 'not-yet address')
        ], data, compare="ab", others=True)
        self.plant([
            ('data-not-yet', 'data-lost', 'not-yet sentences'),
            ('(data-not-yet.*?find=)Model', r'\1missing', 'not-yet address'),
        ], data, machine="desk", find="Model 6")

    def two_speeds(self):
        data = replacement()
        data["measures"].append(dict(data["measures"][0], id="read", label="Reading"))
        data["together"] = [dict(id="speeds", label="Speeds", measures=["rate", "read"])]
        for n in data["numbers"].values():
            n["values"]["read"] = dict(n["values"]["rate"])
        return data

    def test_not_yet_measures(self):
        # The line that fits the pair lacks one of the two speeds: only a folded line has it.
        data = self.two_speeds()
        row = data["rows"][3]
        other = copy.deepcopy(row)
        other.update(id="fits", condition="first")
        other["cells"]["a"] = dict(all=[31], show=dict(latest=dict(rate=31), fast=dict(rate=31)), why={"*": "No other run"})
        row["cells"]["b"]["show"] = {v: dict(rate=12, read=12) for v in ("latest", "fast")}
        data["conditions"].append(dict(id="first", label="first reply", under="q"))
        data["rows"].append(other)
        data["not_yet"][0]["views"] = {v: {"1": ["b"]} for v in ("latest", "fast")}
        self.plant([("others=1", "others=0", "not-yet address")], data, compare="ab", machine="desk", measure="speeds")

    def test_not_yet_gap(self):
        from types import SimpleNamespace
        data = self.two_speeds()
        data["models"][0]["label"] = "Model 10"
        data["not_yet"][0]["views"]["latest"].pop("0")
        desk, arc, _, match, phone = data["rows"][:5]
        desk["cells"]["a"] = match["cells"]["a"] = arc["cells"]["a"]
        phone["cells"]["a"] = dict(all=[31], why={"*": "No other run"})
        for row in (desk, phone):
            row["cells"]["b"]["show"]["latest"]["read"] = 12
            gap = dict(to=31, pct=3.797468)
            row["gap"] = {c: {"latest": dict(rate=gap, read=gap)} for c in ("all", "ab")}

        args = SimpleNamespace(page=CHECK.parent, jobs=1)
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        cat = checker.Catalogue(data)
        # Model 2 has the only gaps. The first search skips it. The pair folds its line.
        for find, compare, expected in (("Model 1", "all", (False, "", "")), ("Model", "ab", (True, "*", "read"))):
            with self.subTest(find=find):
                state = dict(cat.default, machine="desk", find=find, compare=compare, sort="*", by="read")
                report = checker.Report()
                with patch.object(checker, "check_main"):     # no file stands behind this page
                    checker.execute(args, report, cat, words, [(state, state)], [], [], None, "")
                self.assertEqual(report.count, 0, report.first)
                target, = report.destinations.values()
                self.assertEqual((target["others"], target["sort"], target["by"]), expected)

    def test_follow_notice(self):
        self.view = replacement()
        source = CHECK.with_name("page.js").read_text()
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        words["star"] = WORDS["star"]
        self.assertIn("0 faults", self.run_page(source, labels=words))
        # A direct draw of exactly the same choices still works. Only a
        # visit through the printed fragment loses the promised line.
        bad = source + """
const originalReader = module.exports.readAddress;
const originalDraw = module.exports.draw;
module.exports.readAddress = (view, url) => ({
  ...originalReader(view, url), linked:url.startsWith("#open=phone"),
  visited:url.includes("machine=phone") && url.includes("others=1")
});
module.exports.draw = (view, state, words) => {
  const html = originalDraw(view, state, words);
  if (state.linked) return html.replace('data-behind="phone" open', 'data-behind="phone"');
  return state.visited ? html.replace('data-line="phone0"', 'data-line="gone"') : html;
};
"""
        faults = self.run_page(bad, labels=words, status=1)
        self.assertIn("table lines", faults)
        self.assertIn("machine fold open", faults)

    def test_machine_coverage(self):
        from unittest.mock import patch
        data = replacement()
        data["compared"] = self.releases()["compared"]
        counts = data["compared"][1]["measures"]
        counts["rate"] = counts.pop("wait")
        view = self.folder / "source.json"
        view.write_text(json.dumps(data))
        subprocess.run([sys.executable, "-B", str(CHECK.with_name("build.py")), "--view", str(view),
                        "--out", str(self.folder)], check=True, stdout=subprocess.DEVNULL)
        coverage = checker.coverage
        kinds = ("release lines", "folds", "not-yet sentences", "yet cells")

        def drop(report, required):
            self.assertEqual(report.count, 0, report.first)
            for kind in kinds:
                self.assertEqual(report.asked[kind], required[kind])
                report.asked[kind].pop()
            return coverage(report, required)

        words = json.loads(CHECK.with_name("words.json").read_bytes())
        with installed_contract(words), patch.object(checker, "coverage", drop), \
                patch.object(sys, "argv", ["check", "--dist", str(self.folder)]), \
                contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(checker.main(), 1)
        for kind in kinds:
            self.assertIn("coverage " + kind, log.getvalue())
        self.view = data
        bad = CHECK.with_name("page.js").read_text() + r"""
const goodDraw = module.exports.draw;
module.exports.draw = (...args) => goodDraw(...args).replace(
    / data-(on|behind|compared-more|not-yet|yet)\b/g, " data-lost");
"""
        output = self.run_page(bad, labels=dict(words, star=WORDS["star"]), status=1)
        for kind in kinds:
            self.assertIn("coverage " + kind, output)

    def test_missing_processor(self):
        data = replacement()
        for r in data["rows"]:
            if r["machine"] == "phone":
                r["processor"] = "gpu"
        data["not_yet"][0].update(processor="gpu")
        self.plant([
            ('<b>GPU</b>', '<b>CPU</b>', 'page text'),
            ('processor=gpu', 'processor=cpu', 'not-yet address'),
        ], data, machine="desk", processor="*")
        self.plant([
            ('No rows match these choices.', '', 'page text'),
            ('data-not-yet', 'data-missing', 'not-yet sentences'),
        ], data, machine="desk", processor="gpu")

    def test_repeated_links(self):
        data = fixture(True)
        for link in data["links"]:
            link["at"] = ["model", "command"]
        for n in data["numbers"].values():
            n.pop("command", None)
        for at, state in (("model", dict(find="absent")), ("command", dict(open=["r1"]))):
            self.plant([
                ('data-way="0"', 'data-way="1"', at + ' ways'),
                ('<a data-way="0".*?</a>', '', at + ' ways'),
                ('<a data-way="1".*?</a>', r'\g<0>\g<0>', at + ' ways'),
                ('data-way="0" href="[^"]+"', 'data-way="0" href="https://example.org/"', at + ' ways'),
                ('</a> · <a data-way', '</a> <a data-way', at + ' way text'),
            ], data, **state)
        self.plant([('data-link="0"', 'data-way="0" data-link="0"', 'data-way count')], data)
        data["links"][1]["at"] = ["model"]
        self.plant([('Too few runs', 'Too many runs', 'open sentences')], data, open=["r1", "r9"])

    def test_exact_dates(self):
        data = fixture(True)
        row = next(r for r in data["rows"] if r["id"] == "r1")
        row["cells"]["b"]["beside"]["latest"].append("Dec 24 2025")
        row["refused"]["all"]["latest"]["wait"] = ["Dec 24 2025"]
        data["notes"][2]["text"] = "Due Dec 24 2025"
        self.plant([
            ('Dec 24 2025', 'Dec 24, 2025', 'place title'),
            ('(data-gap="r1" data-by="wait" title=")Dec 24 2025', r'\1Dec 24, 2025', 'gap reasons'),
            ('Due Dec 24 2025', 'Due Dec 24, 2025', 'table notes'),
            ('<td>Nov 2, 2025</td>', '<td>Nov 2 2025</td>', 'detail 15 day'),
        ], data, open=["r1"])
        self.plant([
            ('Nov 2, 2025</small>', 'Nov 2 2025</small>', 'line small'),
            ('v1.15 · Nov 2, 2025', 'v1.15 · Nov 2 2025', 'place title'),
        ], data, view="fast")

    def test_fault_diversity(self):
        report = checker.Report(buffered=True)
        report.state = dict(machine="desk", processor="cpu", task="text")
        for i in range(65):
            report.fault("place title", "missing", i)
        more = checker.Report(buffered=True)
        more.measure = "wait"
        more.fault("value letters", "b", "a", fixture()["rows"][0], "b")
        more.fault("column release", "early", "late")
        report.merge(more)
        with contextlib.redirect_stdout(io.StringIO()) as log:
            report.flush()
        self.assertEqual(report.count, 67)
        self.assertEqual(len(log.getvalue().splitlines()), 40)
        for word in ("place title", "value letters saw 'b', expected 'a'", "column release",
                     "machine=desk processor=cpu task=text id=r6", "runtime=b measure=wait"):
            self.assertIn(word, log.getvalue())

    def test_grid(self):
        self.plant([
            ('<td data-row=', '<td></td><td data-row=', 'places in line'),
            ('<td data-gap=', '<td colspan="2" data-gap=', 'colspan'),
            ('<th scope="row"', '<th rowspan="2" scope="row"', 'rowspan'),
            (r'(<td data-row=.*?</td>)(<td data-row=.*?</td>)', r'\2\1', 'data-runtime'),
            (r'<th scope="col">', '<th></th><th scope="col">', 'grid headings'),
            ('<tr data-more-of=([^>]+)><td>', r'<tr data-more-of=\1><td colspan="2">', 'colspan'),
        ], open=["r1"])

    def test_hidden(self):
        self.plant([
            ('<b class="v"', '<b hidden class="v"', 'hidden b'),
            ('<table data-part=', '<table hidden data-part=', 'hidden table'),
            ('<p data-note=', '<p hidden data-note=', 'hidden p'),
            ('<sup>', '<sup hidden>', 'hidden sup'),
            ('<div class="scroll"', '<div inert class="scroll"', 'hidden div'),
            ('<thead>', '<thead aria-hidden="true">', 'hidden thead'),
            *[('<tr data-line=', f'<tr style="{style}" data-line=', 'hidden tr')
              for style in ('display: none !important', 'visibility: HIDDEN', 'opacity: 0.0',
                            'content-visibility:hidden', 'transform: scale(0)')],
        ])

    def test_extra_text(self):
        self.plant([
            ('Green means', 'Green: last place. Green means', 'legend sentence'),
            ('<h2>Not compared</h2>', r'\g<0><div>LiteRT-LM and llama.cpp: different device</div>', 'open sentences'),
            ('<tr data-line=', '<tr><td>llama.cpp 105</td></tr><tr data-line=', 'llama.cpp 105'),
            ('<tr data-line=', '<tr></tr><tr data-line=', 'unexpected body row'),
            ('<div class="detail"[^>]*>', r'\g<0><p>llama.cpp won this line</p>', 'opened line text'),
            ('</footer>', '<p>All equal</p></footer>', 'All equal'),
            ('<th scope="col">', '<th scope="col">Third runtime ', 'runtime heading text'),
            ('<td>Dec 27</td>', '<td>Dec 27 yesterday</td>', 'day saw'),
            ('<td>Bolt<small>', '<td>Bolt!!!<small>', 'runtime text'),
        ], compare="ab", open=["r1"])

    def test_search_folded(self):
        view = few()
        view["rows"] = [r for r in view["rows"] if r["model"] != "beta" or r["condition"] == "d"]
        view["differs"] = [{"text": "shows 'one launch, and here one launch' , but the launches give another"}]          # its commas are its own
        source, target = checker.folded_search(checker.Catalogue(view))
        self.assertTrue(target["others"])
        self.plant([], view, **target)
        self.plant([
            ("&amp;others=1", "", "search address folded"),
            ("others=1", "others=0", "search address folded"),
            ("others=1", "open=n7", "search address folded"),
            ("find=Beta", "find=Alpha", "search address saw"),
        ], view, **source)

    def test_representative_states(self):
        data = fixture(True)
        cat = checker.Catalogue(data)
        states = [s for s, _ in checker.jobs(cat)]
        matrix = {(s["view"], s["measure"], s["compare"], s["others"]) for s in states}
        for axes, _ in cat.parts:
            offered, groups = cat.options(checker.key(axes))
            for mode in cat.modes:
                for measure in groups:
                    for cid in offered["compare"]:
                        for flag in (True, False):
                            self.assertIn((mode, measure, cid, flag), matrix)
        self.assertEqual({cat.rows[i]["condition"] for s in states for i in s["open"]},
                         {r["condition"] for r in data["rows"]})
        self.assertTrue(set(checker.runtimes(data, data["rows"])) | {"*"} <= {s["sort"] for s in states})
        # Plant only on a job the command will really issue. Exercise the
        # representative selection independently of the exhaustive small jobs.
        sample = list(checker.representative_states(cat))
        def chosen(**values):
            return next(s for s in sample if s in states and all(s[k] == v for k, v in values.items()))
        self.plant([('<span class="n">', '<span class="n best">', 'best_in saw')], data,
                   **chosen(view="fast", measure="rate", compare="ab", others=False))
        self.plant([(r'(<b class="v">)[^<]+', r'\g<1>999999', 'b.v saw')], data,
                   **chosen(view="same", measure="rate", compare="ab", others=True))
        self.plant([(r'aria-sort="descending"(><button data-sort="a"[^>]+aria-pressed=)"true"',
                     r'\1"false"', 'active sort')], data,
                   **chosen(sort="a"))
        self.plant([(r'(<tr data-details="r2">)', r'\1Unexpected', 'text outside cells')], data,
                   **chosen(open=["r2"]))

    def test_a_token_by_itself(self):
        for text, token, count in [("a1 b a1", "a1", 2), ("a1b a1_", "a1", 0), ("xa1 a1", "a1", 1), ("+3% +3%", "+3%", 2), ("1+3%", "+3%", 1), ("aaa", "aa", 0), ("a a a", "a a", 1), ("é4 4", "4", 1), ("", "a", 0), ("a", "", 0)]:
            self.assertEqual(checker.token_count(text, token), count, (text, token))

    def probe(self, expressions):
        source = checker.PROBE
        predicate = source[source.index("function smallType(cell)"):source.index("function namesInSight(table)")]
        # Exercise the probe's own table traversal up to the unrelated heading checks.
        start = source.index("for (const table of document.querySelectorAll('table[data-part]'))")
        table_loop = source[start:source.index("const seen=[];", start)]
        script = predicate + r"""
const problems=[], getComputedStyle=e=>e, visible=e=>e.on!==false;
const fits=(e,r)=>!e.cut, runs=e=>e.runs;
function thing(left,right,top,bottom,extra={}) {
  const box={left,right,top,bottom,width:right-left,height:bottom-top};
  const e={innerText:'text',textContent:'text',getBoundingClientRect:()=>box,...extra};
  e.runs=[[e,[box]]];
  return e;
}
function probe({tight=false, next=tight, gap=false, end=45, stop=90,
                show=true, cut=false, dot=!tight, missing=false, third=false, left=2, top=20,
                neighbor, clear=false, head=false, inside=false}) {
  const first=thing(left,end,top,top+10,{on:show,cut,color:clear?'rgba(0, 0, 0, 0)':'black'});
  const last=thing(next?0:50,stop,next?30:20,next?40:30);
  const small=thing(0,100,20,40,{querySelector:()=>gap?null:{on:dot},
    firstElementChild:first,lastElementChild:last,innerText:missing?'short':'text'});
  small.runs=[...first.runs,...last.runs];
  if(third) small.runs.push(...thing(0,60,40,50).runs);
  const cell=thing(0,100,0,50,{dataset:gap?{gap:'r1'}:{row:'r1'},
    querySelector:()=>null,querySelectorAll:k=>k==='small'?[small]:inside?[thing(10,30,10,23)]:[],
    closest:k=>k==='.tight'&&tight});
  problems.length=0;
  if(neighbor!=null) cell.previousElementSibling=thing(-80,neighbor,20,30,{localName:head?'th':'td'});
  smallType(cell);
  return problems.map(x=>x[0]);
}
function place({number=40, letters=[42,60,8], star=null, hidden=false, clipped=false, wrap=false}) {
  const v=thing(0,number,10,26,{cut:clipped});
  if(wrap) v.runs.push(...thing(0,12,26,38).runs);
  const symbols=[letters,star].filter(Boolean).map(([l,r,t])=>thing(l,r,t,t+11,{on:!hidden}));
  const cell=thing(0,75,0,60,{dataset:{row:'r1'},querySelector:()=>v,
    querySelectorAll:k=>k==='small'?[]:symbols,closest:()=>false});
  problems.length=0;
  smallType(cell);
  return problems.map(x=>x[0]);
}
function classes(width,column,narrow,tight,overflowX='auto') {
  const table={offsetWidth:800,dataset:{part:'x'},querySelector:()=>({offsetWidth:column})};
  const box={offsetWidth:width,scrollWidth:800,clientWidth:width,overflowX,
    classList:{contains:k=>k==='narrow'?narrow:tight}};
  problems.length=0;
  boxClasses(table,box);
  return problems.map(x=>x[0]);
}
const document={getElementById:()=>({
  textContent:JSON.stringify({numbers:{ids:['1'],fields:{
    label:[['Short'],[0]],release:[['Whole release'],[0]]}}})})};
function layout(rows,tight=false) {
  const width=1400, tall=[], namesInSight=()=>{}, wraps=()=>false;
  const table={dataset:{part:'Desk CPU'},closest:k=>k==='.tight'&&tight};
  const lines=rows.map(({two=false,h=45,cells},i)=>{
    const classes=new Set(two?['two']:[]);
    const tr=thing(0,200,0,h,{dataset:{line:'r'+i},
      classList:{contains:k=>classes.has(k),remove:k=>classes.delete(k),add:k=>classes.add(k)}});
    tr.cells=cells.map(({marks='',room=24,need=0,x=68,name=0,space=50,stack,dot,cap=100,
                        star=0,spill=0,shift=0,solo='',dayWidth=40,dayHeight=10,
                        title='Whole release · Dec 21',ellipsis='ellipsis'},j)=>{
      const start=j*100, edge=start+100;
      const v=thing(start+5,start+x,2,18);
      const end=edge-room+need+shift;
      const symbols=need?[thing(edge-room+1+shift,end-star,3,14)]:[];
      if(star) {
        const button=thing(end-star,end,3,14);
        button.runs=thing(end-star,end+spill,3,14).runs;
        symbols.push(button);
      }
      const m=thing(edge-room,edge,0,20,{children:symbols,paddingLeft:'1px',paddingRight:'0px'});
      const cell=thing(start,edge,0,h,{dataset:{row:'r'+i,runtime:'a',measure:'m'+j,number:'1'},
        title,cellIndex:j+1,parentElement:tr,getPropertyValue:k=>k==='--marks'?marks:'',
        closest:k=>k==='.tight'?tight:k==='.two'?classes.has('two'):tr,
        querySelector:k=>k==='.m'?m:v});
      function small() {
        const below=stack??(tight||classes.has('two'));
        const room=below?cap:space, span=Math.min(room,name);
        const first=thing(start,start+span,20,30,{scrollWidth:name,clientWidth:span,
          textOverflow:ellipsis,overflowX:'hidden',textContent:solo||'Short',innerText:solo||'Short'});
        const last=thing(start+(below?0:60),start+(below?40:100),below?32:20,below?42:30,
          {scrollWidth:dayWidth,clientWidth:40,scrollHeight:dayHeight,clientHeight:10});
        const line=thing(start,edge,20,42,{firstElementChild:first,lastElementChild:solo?first:last,
          querySelector:()=>solo?null:{on:dot??!below}});
        line.runs=solo?first.runs:[...first.runs,...last.runs];
        return line;
      }
      cell.querySelectorAll=k=>k==='small'?(name?[small()]:[]):symbols;
      return cell;
    });
    tr.querySelectorAll=()=>tr.cells;
    return tr;
  });
  table.querySelectorAll=k=>k==='tr[data-line]'?lines:lines.flatMap(tr=>tr.cells);
  document.querySelectorAll=()=>[table];
  problems.length=0;
  """ + table_loop + r"""
  }
  lines.forEach((tr,i)=>{
    if(tr.classList.contains('two')!==!!rows[i].two) throw Error('changed line '+i);
  });
  return problems.map(x=>x[0]).concat(tall.map(t=>'height '+t[2]));
}
console.log(JSON.stringify([""" + expressions + "]));"
        output = subprocess.check_output([os.environ.get("NODE") or "node", "--single-threaded",
                                          "--v8-pool-size=1", "-e", script])
        return json.loads(output)

    def test_column_marks(self):
        cases = self.probe("""
          layout([{cells:[{}, {marks:'38px',room:38,need:38,star:8,x:55}]},
                  {cells:[{need:12,x:68.5}, {marks:'38px',room:38,need:26,x:55}]}]),
          layout([{cells:[{marks:'25px',room:25}]}]),
          layout([{cells:[{marks:'23px',room:23}]}]),
          layout([{cells:[{marks:'26px',room:26,need:20}]}]),
          layout([{cells:[{marks:'25px',room:25}]},{cells:[{}]}]),
          layout([{cells:[{marks:'27px',room:27,need:38}]}]),
          layout([{cells:[{marks:'38px',room:38,need:29,x:55}]}]),
          layout([{cells:[{marks:'38px',room:24}]}]),
          layout([{cells:[{}]},{cells:[{x:68.51}]}]),
          layout([{cells:[{}]},{cells:[{x:67.6}]},{cells:[{x:68.4}]}]),
          layout([{cells:[{marks:'28px',room:28,need:26.8}]}]),
          layout([{cells:[{marks:'28px',room:28,need:24,shift:4}]}]),
          layout([{cells:[{need:24,star:8,spill:.4}]}])
        """)
        self.assertEqual(cases[:2], [[], []])
        for i, issue in enumerate(["marks width", "marks width", "marks inconsistent", "marks width",
                                   "marks width", "marks track", "digit alignment", "digit alignment",
                                   "marks width", "marks width", "letters beside number"], 2):
            with self.subTest(case=i):
                self.assertIn(issue, cases[i])

    def test_two_lines(self):
        cases = self.probe("""
          layout([{two:true,cells:[{name:70},{name:35}]}]),
          layout([{cells:[{name:35}]}]),
          layout([{cells:[{name:70}]}],true),
          layout([{two:true,cells:[{name:125}]}]),
          layout([{cells:[{name:70}]}]),
          layout([{two:true,cells:[{name:40}]}]),
          layout([{two:true,cells:[{name:70},{name:40,stack:false}]}]),
          layout([{two:true,cells:[{name:70,dot:true}]}]),
          layout([{two:true,cells:[{name:125,title:'Short'}]}]),
          layout([{two:true,cells:[{name:125,ellipsis:'clip'}]}]),
          layout([{two:true,cells:[{name:125,title:''}]}],true),
          layout([{cells:[{name:35,stack:true}]}]),
          layout([{two:true,cells:[{name:75,cap:60}]}]),
          layout([{cells:[{name:70,solo:'Dev 12'}]}]),
          layout([{cells:[{name:70,solo:'Dec 21'}]}])
        """)
        for i, issues in enumerate(cases[:4]):
            with self.subTest(good=i):
                self.assertEqual(issues, [])
        for i, issue in enumerate(["two", "two", "release and day", "release and day",
                                   "release title", "release ellipsis", "release title", "release and day",
                                   "release ellipsis", "two", "day cut"], 4):
            with self.subTest(case=i):
                self.assertIn(issue, cases[i])

    def test_line_budget(self):
        cases = self.probe("""
          layout([{cells:[{}],h:46},{two:true,cells:[{name:70}],h:58}]),
          layout([{cells:[{}],h:47}]),
          layout([{two:true,cells:[{name:70}],h:59}])
        """)
        self.assertEqual(cases, [[], ['height 46'], ['height 58']])

    def test_date_below_number(self):
        cases = self.probe("""
          layout([{cells:[{name:35}]}]),
          layout([{two:true,cells:[{name:125}]}]),
          layout([{cells:[{name:35,dayWidth:41}]}]),
          layout([{two:true,cells:[{name:125,dayHeight:11}]}]),
          layout([{cells:[{name:35,dayWidth:41}]}],true),
          layout([{two:true,cells:[{name:125,solo:'Dec 21, 2025'}]}])
        """)
        self.assertEqual(cases[:2], [[], []])
        for issues in cases[2:]:
            self.assertIn("day cut", issues)

    def test_small_type(self):
        cases = self.probe("""
          probe({}), probe({tight:true}), probe({gap:true,next:true,third:true}),
          probe({end:120}), probe({tight:true,stop:110}), probe({gap:true,stop:130}),
          probe({tight:true,next:false}), probe({next:true}), probe({tight:true,dot:true}),
          probe({dot:false}), probe({missing:true}), probe({third:true}), probe({tight:true,third:true}),
          probe({left:-10}), probe({top:-2}), probe({show:false}), probe({cut:true}),
          probe({gap:true,end:120}), probe({tight:true,end:120}), probe({gap:true,missing:true}),
          probe({gap:true,cut:true})
        """)
        self.assertEqual(cases[:3], [[], [], []])
        expected = (["small type cut"] * 3 + ["release and day"] * 4 +
                    ["small type missing", "small lines", "small lines"] +
                    ["small type cut"] * 6 + ["small type missing", "small type cut"])
        self.assertEqual(len(cases), 3 + len(expected))
        for i, diagnostic in enumerate(expected, 3):
            with self.subTest(case=i):
                self.assertIn(diagnostic, cases[i])

    def test_letters_of_a_number(self):
        cases = self.probe("""
          place({}),place({star:[61,70,10]}),place({letters:null,star:[49,60,10]}),
          place({letters:[2,37,29]}),place({number:62,letters:[2,14,29]}),
          place({letters:[2,12,29]}),place({letters:[42,90,8]}),place({letters:[20,55,29]}),
          place({star:[2,10,29]}),place({star:[52,70,10]}),place({hidden:true}),
          place({clipped:true}),place({wrap:true}),place({number:80,letters:null})
        """)
        self.assertEqual(cases, [[]] * 3 + [["letters beside number"]] * 8 + [["digits cut"]] * 3)

    def test_scroll_classes(self):
        cases = self.probe("""
          classes(799,100,true,false), classes(800,99,false,true),
          classes(1280,128,false,false), classes(350,80,true,true),
          classes(799,100,false,false), classes(800,99,false,false),
          classes(1280,128,true,true), classes(350,80,true,true,'hidden')
        """)
        self.assertEqual(cases, [[]] * 4 + [["narrow"], ["tight"], ["narrow", "tight"], ["narrow"]])

    def test_frame_report(self):
        page = self.folder / "probe.html"
        body = '<main>A &amp; B</main><script>const text="</iframe>"</script>'
        page.write_text(body)
        outer = checker.Document(checker.framed(page, 375).read_text())
        frame, = outer.tags["iframe"]
        child = frame.attrs["srcdoc"]
        self.assertTrue(child.endswith(body))
        start = checker.Document(child).tags["script"][0].children[0]
        transfer = outer.tags["script"][0].children[0]
        script = """
const parent={location:{hash:'#open=r1&view=fast'}}, location={href:'about:srcdoc'};
const history={replaceState:(state,title,url)=>location.hash=new URL(url).hash};
""" + start + """
const frame={contentDocument:{documentElement:{outerHTML:'<html>paint &amp; text</html>'}},
  replaceWith:el=>console.log(JSON.stringify([location.hash,el.id,el.textContent]))};
const document={querySelector:s=>s==='iframe'?frame:null,createElement:()=>({})};
const addEventListener=(event,read)=>{if(event==='load') read()};
""" + transfer
        output = subprocess.check_output([os.environ.get("NODE") or "node", "--single-threaded",
                                          "--v8-pool-size=1", "-e", script])
        self.assertEqual(json.loads(output), ["#open=r1&view=fast", "check-frame", "<html>paint &amp; text</html>"])

    def test_frame_geometry(self):
        source = checker.PROBE
        script = source[source.index("function sortSpace("):source.index("const values=[...document")]
        script += r"""
const width=375, height=930, root={}, problems=[], getComputedStyle=e=>e, visible=e=>e.on!==false;
function overflow(clientWidth,scrollWidth) {
  Object.assign(root,{clientWidth,scrollWidth});
  return pageOverflow();
}
const clips=new Map(), clip=(e,r)=>r, scrollY=0, scrollTo=()=>{};
const document={}, runs=e=>[[e,e.rects]];
function sort(left,top=3) {
  problems.length=0;
  const tag={textContent:'A B',rects:[{left:10,right:60,top:2,bottom:18},
    {left:4,right:75,top:22,bottom:38}],append:()=>{}};
  document.createElement=()=>({rects:[{left,right:left+7,top,bottom:top+10}],remove:()=>{}});
  sortSpace(tag,[],'↑');
  return problems.map(p=>p[0]);
}
function end({size=200,bar=0,extra=0,cut=0,overflowY='auto',stuck=false,on=true}={}) {
  problems.length=0;
  let pos=0;
  const box={offsetHeight:size,clientHeight:size-bar,clientTop:0,scrollHeight:size-bar+extra,
    overflowY,get scrollTop(){return pos},set scrollTop(y){if(!stuck) pos=Math.min(extra,y)},
    getBoundingClientRect:()=>({top:10})};
  const bottom=()=>10+box.scrollHeight-pos;
  const table={dataset:{part:'part'},parentElement:box,getBoundingClientRect:()=>({bottom:bottom()}),
    rows:[{}, {on,getBoundingClientRect:()=>({height:40,bottom:bottom()+cut})}]};
  lastLine(table);
  if(pos) throw Error('lost vertical position');
  return problems.map(p=>p[0]);
}
function pin({slips=false,covered=false,records=false,raised=false}={}) {
  problems.length=0;
  const box={scrollLeft:0,scrollTop:0,scrollWidth:800,clientWidth:375,clientLeft:0,
    parentElement:{closest:()=>null},classList:{contains:()=>records},
    getBoundingClientRect:()=>({left:10})};
  const first={scrollIntoView:()=>{box.scrollTop=25},
    getBoundingClientRect:()=>({left:10-(slips?box.scrollLeft:0),right:150,width:140,top:90,bottom:134}),
    contains:el=>el===first};
  const digit={getBoundingClientRect:()=>({left:110,right:140,top:92,bottom:108})};
  document.elementFromPoint=(x,y)=>raised&&x>=110&&y<108?digit:
    !covered&&box.scrollLeft&&x>10&&x<150&&y>90&&y<134?first:null;
  const row={dataset:records?{moreOf:'r1'}:{line:'r1'},cells:[first],querySelectorAll:()=>records?[]:[digit]};
  pinnedRows({parentElement:box,rows:[row]});
  if(box.scrollLeft||box.scrollTop) throw Error('lost scroll position');
  return problems.map(p=>p[0]);
}
console.log(JSON.stringify([
  sort(61),sort(60),sort(65,23),end(),end({size:930,bar:15,extra:180}),
  end({extra:1}),end({cut:3}),end({size:930,extra:24,stuck:true}),
  end({size:930,extra:24,overflowY:'hidden'}),end({on:false}),
  pin(),pin({slips:true}),pin({covered:true}),pin({records:true,covered:true}),pin({raised:true}),
  overflow(360,360),overflow(360,361),overflow(500,500)
]));
"""
        output = subprocess.check_output([os.environ.get("NODE") or "node", "--single-threaded",
                                          "--v8-pool-size=1", "-e", script])
        self.assertEqual(json.loads(output), [
            [], ["sort touches name"], ["sort touches name"], [], [],
            ["box height"], ["last line cut"], ["last line cut"], ["box height"], ["last line cut"],
            [], ["pinned column"], ["first column covered", "number over first column"],
            ["first column covered"], ["number over first column"], 0, 1, 125])

    def test_runtime_scroll(self):
        source = checker.PROBE
        # Compile the complete script too. The DOM model runs its geometry and click checks.
        script = "new Function(" + json.dumps(source.split("<script>")[1].split("</script>")[0]) + ");\n"
        script += source[source.index("function boxClasses("):source.index("function sortSpace(")]
        script += r"""
const problems=[], clips=new Map(), getComputedStyle=e=>e, visible=e=>e.on!==false;
const width=375, height=930, scrollY=0, scrollTo=()=>{}, clip=(e,r)=>r;
const runs=e=>[[e,[e.getBoundingClientRect()]]];
function check({pinned=true,sticky=true,cut=false,on=true}={}) {
  problems.length=0;
  const box={offsetWidth:375,clientWidth:375,scrollWidth:800,scrollLeft:0,
    scrollHeight:2000,clientHeight:930,scrollTop:0,overflowX:'auto',
    getBoundingClientRect:()=>({left:0}),classList:{contains:()=>true}};
  const corner={getBoundingClientRect:()=>({left:pinned?0:-box.scrollLeft,right:150})};
  const tags=[150,710].map(x=>{
    const col={getBoundingClientRect:()=>({left:x-box.scrollLeft,right:x-box.scrollLeft+90,top:30,bottom:60})};
    return {on,innerText:'Arc',textContent:'Arc',children:[{}],closest:()=>col,
      getBoundingClientRect:()=>({left:x-box.scrollLeft+5,right:x-box.scrollLeft+(cut?100:75),
                                  top:35-(sticky?0:box.scrollTop),bottom:55-(sticky?0:box.scrollTop)})};
  });
  const table={offsetWidth:800,dataset:{part:'Desk CPU'},parentElement:box,
    querySelector:()=>({offsetWidth:90}),querySelectorAll:()=>tags,scrollIntoView:()=>{},
    tHead:{position:sticky?'sticky':'static',rows:[{cells:[corner]}]}};
  namesInSight(table);
  if(box.scrollLeft||box.scrollTop) throw Error('lost scroll position');
  return problems.map(x=>x[0]);
}
function click(id) {
  problems.length=0;
  let opened=false;
  openStar({querySelector:()=>({dataset:{star:'r1'},click:()=>{opened=true}}),
    querySelectorAll:k=>k.startsWith('tr')?[{dataset:{details:opened?id:''}}]:
      [{dataset:{open:'r1'},getAttribute:()=>String(opened),click:()=>{opened=false}}]});
  return [opened,problems.map(x=>x[0])];
}
console.log(JSON.stringify([check(),check({pinned:false}),check({sticky:false}),
                            check({cut:true}),check({on:false}),click('r1'),click('r2')]));
"""
        output = subprocess.check_output([os.environ.get("NODE") or "node", "--single-threaded",
                                          "--v8-pool-size=1", "-e", script])
        good, pin, stick, cut, hidden, opened, wrong = json.loads(output)
        self.assertEqual(good, [])
        self.assertIn("pinned column", pin)
        self.assertIn("sticky head", stick)
        self.assertIn("runtime vertical", stick)
        self.assertIn("runtime horizontal", cut)
        self.assertIn("runtime missing", hidden)
        self.assertEqual(opened, [False, []])
        self.assertIn("star details", wrong[1])

    def test_mutations(self):
        # Keep each renderer independent, but avoid re-parsing hundreds of
        # unchanged pages. Try the common states first, then the rest as needed.
        for view, mistakes in [(fixture(), MUTATIONS), (fixture(True), ADDITIONS), (few(), FEW)]:
            selected = [name for name in mistakes if not SHORT or name in SMOKE]
            if not selected:
                continue
            self.view = view
            cat = checker.Catalogue(self.view)
            jobs = list(checker.jobs(cat))
            sample = list(checker.address_cases(cat))
            initial = [job for job in jobs if job[0] == cat.default or
                       (job[0]["changes"] and not job[0]["find"]) or
                       (job[0]["compare"] == "ab" and job[0]["open"])]
            rest = [job for job in jobs if job not in initial]
            good = {}

            def render(source, work, cases):
                (self.folder/"page.js").write_text(source, encoding="utf-8")
                with tempfile.TemporaryFile() as out:
                    checker.run_node(self.folder, self.view, WORDS, [arg for _, arg in work], cases, out)
                    return out.readlines()

            for name in selected:
                before, after, diagnostic = mistakes[name]
                with self.subTest(mistake=name):
                    self.assertEqual(PAGE.count(before), 1, before)
                    source = PAGE.replace(before, after)
                    if name == "empty":
                        self.assertIn(diagnostic, self.run_page(source, status=1))
                        continue
                    output = io.StringIO()
                    for i, work in enumerate((initial, rest)):
                        cases = sample if not i and diagnostic.startswith(("address", "changes saw", "open saw", "sort saw",
                                                                          "by saw", "others saw")) else []
                        if i not in good:
                            good[i] = render(PAGE, work, cases)
                        actual = render(source, work, cases)
                        with contextlib.redirect_stdout(output):
                            report = checker.Report()
                            if cases and actual[-1] != good[i][-1]:
                                checker.addresses(report, cases, json.loads(actual[-1]), cat)
                            for (state, _), html, baseline in zip(work, actual, good[i]):
                                if diagnostic in output.getvalue():
                                    break
                                if html != baseline:
                                    report.state = state
                                    doc = checker.Document(json.loads(html))
                                    checker.controls(report, doc, cat, WORDS)
                                    checker.Grid(report, cat, WORDS).check(doc)
                        if diagnostic in output.getvalue():
                            break
                    if diagnostic not in output.getvalue():
                        self.fail(f"missing {diagnostic!r} in {output.getvalue()[:400]}")

    def test_distance_inputs(self):
        # The renderer follows the supplied percentage. A checker that trusts
        # the same field would miss this change to the denominator.
        self.view = json.loads((self.samples / "30-distance.json").read_bytes())
        self.run_page()
        bad = PAGE.replace("p.get('compare').replace(',','~')", "p.get('compare')")
        self.assertIn("compare saw", self.run_page(bad, status=1))
        bad = PAGE.replace("source.condition).label", "r.condition).label")
        self.assertIn("gap caption", self.run_page(bad, status=1))
        bad = PAGE.replace("+val(rival)+line+", "+val(rival)+")
        self.assertIn("gap title", self.run_page(bad, status=1))
        self.view["rows"][0]["gap"]["all"]["newest"]["decode_tps"]["pct"] = -25
        self.assertIn("gap percentage", self.run_page(status=1))

    def test_address_where_another_choice_comes_first(self):
        # Another task offers an extra, earlier group. The opening measure
        # can still be selected there, but now needs to be explicit.
        self.view["tasks"].append(dict(id="image", label="Image"))
        self.view["together"].insert(0, dict(id="other", label="Earlier", measures=["absent", "new"]))
        self.view["measures"].append(dict(id="new", label="New", unit="s", better="low", digits=0))
        n = self.view["numbers"]["81"] = copy.deepcopy(self.view["numbers"]["71"])
        n["values"]["new"] = dict(v=4)
        row = dict(copy.deepcopy(self.view["rows"][0]), id="r9", task="image")
        c = row["cells"]["b"]
        c["all"] = [81]
        c["show"] = {v: {m: 81 for m in n["values"]} for v in c["show"]}
        self.view["rows"].append(row)
        for r in self.view["rows"]:
            for cell in r["cells"].values():
                if isinstance(cell["why"]["*"], dict):
                    cell["why"]["*"]["new"] = "No new value"
        self.run_page()
        before = "||(lists[k]?.length&&s[k]!==lists[k][0].id)"
        self.assertEqual(PAGE.count(before), 1)
        self.assertIn("address", self.run_page(PAGE.replace(before, ""), status=1))

    def test_folded_data(self):
        self.view = json.loads((self.samples / "02-releases.json").read_bytes())
        self.run_page()
        for path, value, diagnostic in [
                ("numbers.ids", ["1"], "missing number id 2"),
                ("numbers.ids", ["1", "1"], "number id 1 occurs twice"),
                ("numbers.ids", ["2", "1"], "different order"),
                ("numbers.ids", ["1", "2", "3"], "unexpected number id 3"),
                ("numbers.fields.runs.1", [0], "one place for each number id"),
                ("numbers.fields.runs.1.0", 1, "place 1 at entry 0 is outside"),
                ("numbers.fields.runs.1.0", -2, "place -2 at entry 0 is outside"),
                ("numbers.fields.runs.1.0", False, "not an integer"),
                ("numbers.fields.runs.1.0", 0.0, "not an integer"),
                ("numbers.fields.runs.1.0", -1, "data.numbers.1.runs"),
                ("numbers.fields.runs.0", [3, 3], "value at place 1 twice"),
                ("numbers.fields.runs.0", [3, 4], "unused value at place 1"),
                ("numbers.fields.release", [["2.0", "2.1"], [1, 0]], "order of first use"),
                ("numbers.fields.release.0.0", "wrong", "data.numbers.1.release"),
                ("numbers.fields.runs.0.0", 3.0, "data.numbers.1.runs"),
                ("rows.0.cells.mlx.beside.fastest", -1, "beside place -1"),
                ("rows.0.cells.mlx.beside.fastest", False, "not an integer"),
                ("beside", [["older release"], ["older release"]], "beside has the value at place 1 twice"),
                ("beside", [["older release"], ["unused"]], "beside has an unused value"),
                ("beside.0.0", "wrong", "data.rows.0.cells.mlx.beside.fastest.0"),
                ("contract", True, "data.contract")]:
            with self.subTest(path=path, value=value):
                changed = obj = folded_view(self.view)
                *keys, last = [int(k) if k.isdecimal() else k for k in path.split(".")]
                for key in keys:
                    obj = obj[key]
                obj[last] = value
                self.assertIn(diagnostic, self.run_page(embedded=changed, status=1))

    def test_different_data(self):
        changed = folded_view(self.view)
        changed["numbers"]["fields"]["runs"][0][0] = 8
        output = self.run_page(embedded=changed, status=1)
        for key in self.view["numbers"]:
            self.assertIn(f"index.html data.numbers.{key}.runs saw '8', expected '7'", output)

    def test_broken_reader(self):
        self.view = plain_table()
        source = CHECK.with_name("page.js").read_text()
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        line = "value[field] = table[places[i]];"
        self.assertEqual(source.count(line), 1)
        bad = source.replace(line, 'value[field] = field === "release" ? "wrong" : table[places[i]];')
        self.assertIn("runtime heading text", self.run_page(bad, labels=words, status=1))

    def build_machines(self, *tables, earlier=False):
        page = CHECK.parent
        self.view = view = json.loads((self.samples / "05-runtime.json").read_bytes())
        row, = view["rows"]
        view["machines"] = [dict(id=m, label=m.title()) for m in dict.fromkeys(m for m, _, _ in tables)]
        if earlier:
            view["machines"][1]["behind"] = view["machines"][0]["id"]
        view["processors"] = [dict(id=p, label=p.upper()) for p in dict.fromkeys(p for _, p, _ in tables)]
        view["models"] = [dict(id=str(i), label=f"Model {i}") for i in range(max(n for _, _, n in tables) or 1)]
        view["rows"] = [dict(row, id=f"{m}-{p}-{i}", machine=m, processor=p, model=str(i))
                        for m, p, n in tables for i in range(n)]
        if not view["rows"]:
            view["numbers"] = {}
        path = self.folder / "sample.json"
        path.write_text(json.dumps(view))
        subprocess.run([sys.executable, str(page / "build.py"), "--view", str(path), "--out", str(self.folder)],
                       check=True, stdout=subprocess.DEVNULL)
        words = json.loads((page / "words.json").read_bytes())
        return self.plain_draw(page, words)

    def check_beginnings(self, good, *mistakes):
        path = self.folder / "index.html"
        before, rest = path.read_text().split("<main>", 1)
        _, after = rest.split("</main>", 1)
        for html, reason in [(good, ""), *mistakes]:
            with self.subTest(reason=reason):
                path.write_text(before + "<main>" + html + "</main>" + after)
                code, output = self.check_installed(90)
                self.assertEqual(code, int(bool(reason)), output)
                self.assertIn(reason or "0 faults", output)
                self.assertNotIn("M" * 80, output)

    def test_first_tables_at_both_addresses(self):
        drawn = self.build_machines(("one", "gpu", 45), ("two", "gpu", 1))
        main = (self.folder / "index.html").read_text().split("<main>")[1].split("</main>")[0]
        self.assertEqual(main.count("<tr data-line="), 45)
        self.check_beginnings(main, (drawn.partition("<footer>")[0], "too many machines"))
        words = json.loads(CHECK.with_name("words.json").read_bytes())
        data = json.dumps(folded_view(self.view))
        with tempfile.TemporaryFile() as output:
            checker.run_node(CHECK.parent, self.view, words, [[""], ["#open=two-gpu-0"]], [], output,
                             script=data, main=main)
            self.assertEqual(json.loads(output.readline())["html"], drawn)
            self.assertIn('data-details="two-gpu-0"', json.loads(output.readline())["html"])

    def test_first_machines(self):
        drawn = self.build_machines(("one", "gpu", 21), ("two", "gpu", 24), ("two", "cpu", 2),
                                    ("three", "gpu", 1))
        def before(part):
            return drawn[:drawn.index('<div class="scroll"><table data-part="' + part + '"')]
        good = before("three gpu")
        self.assertEqual(good.count("<tr data-line="), 47)
        self.assertIn("<main>" + good + "</main>", (self.folder / "index.html").read_text())
        self.check_beginnings(good, (before("two gpu"), "too few machines"),
                              (before("two cpu"), "middle of a machine"),
                              (drawn.partition("<footer>")[0], "too many machines"))

    def test_first_fold(self):
        drawn = self.build_machines(("new", "gpu", 44), ("old", "gpu", 1), ("last", "gpu", 1), earlier=True)
        good = drawn[:drawn.index("</details>") + len("</details>")]
        self.assertEqual(good.count("<tr data-line="), 45)
        self.check_beginnings(good, (good.partition("<details")[0], "middle of a machine"),
                              (drawn.partition("<footer>")[0], "too many machines"))

    def test_short_beginning(self):
        drawn = self.build_machines(("one", "gpu", 2), ("two", "gpu", 1))
        good = drawn.partition("<footer>")[0]
        i = good.rindex("Model 0")
        bad = good[:i] + "M" * 200 + good[i+1:]
        self.check_beginnings(good, ("", "<main> saw 'empty'"),
                              (bad, f"differs at character {i+2}"),
                              (good.replace(" ", "  ", 1), "differs at character"),
                              (good[:good.index("</tbody>")], "middle of a table"),
                              (drawn, "content after the tables"))

    def test_without_tables(self):
        drawn = self.build_machines(("one", "gpu", 0))
        good = drawn.partition("<footer>")[0]
        self.assertIn('<p role="status">', good)
        self.check_beginnings(good, (good.partition('<p role="status">')[0], "text in place of the tables"),
                              (drawn, "content after the tables"))

    def test_assets(self):
        page = CHECK.parent
        subprocess.run([sys.executable, "-B", str(page / "build.py"), "--view",
                        str(self.samples / "39-two-compared.json"), "--out", str(self.folder)], check=True)
        index = self.folder / "index.html"
        html = index.read_text()
        for before, after, diagnostic in [
                ("", "", ""),
                (r"<script>.*?</script>", "", "script"),
                (r"<script>.*?</script>", "<script>old()</script>", "script"),
                (r"(<script>.*?</script>)(.*</script>)", r"\2\1", "script order"),
                ("</main>", "</main>extra", "extra text"),
                (" data-early>", ">", "data-early"),
                ("<style>", "<style>main{display:none}", "style"),
                ("In the table above", "Ignore this", "words")]:
            with self.subTest(asset=diagnostic):
                index.write_text(re.sub(before, after, html, count=1, flags=re.S))
                code, output = self.check_installed(60)
                self.assertEqual(code, int(bool(diagnostic)), output)
                self.assertIn("index.html " + diagnostic if diagnostic else "0 faults", output)

    def test_ways_to_other_tasks(self):
        """The tasks stand in the order of the list, whatever the order of the runtimes that have a number there."""
        view = json.loads((self.samples / "30-distance.json").read_bytes())
        first = view["rows"][0]
        view["tasks"] += [dict(id="text-2k", label="Long text"), dict(id="text-4k", label="Longer text")]
        def line(name, task, *own):
            cells = {t: copy.deepcopy(first["cells"][t]) if t in own else dict(all=[], why={"*": "Stopped"}) for t in first["cells"]}
            return dict(id=name, machine=first["machine"], processor=first["processor"], task=task, model=first["model"], condition=first["condition"], cells=cells)
        view["rows"] = [line("x1", "text-1k", "mlx"), line("x2", "text-2k", "litert-lm"), line("x3", "text-4k", "llama.cpp")]
        self.view = view
        self.run_page()
        before = "v.tasks.filter(task=>tasks.has(task))"
        self.assertEqual(PAGE.count(before), 1)
        self.assertIn("no numbers task buttons", self.run_page(PAGE.replace(before, "[...tasks]"), status=1))

    def test_stops(self):
        for name, source, env, message in (
            ("exception", PAGE.replace("let out='';", "throw Error('ouch');"), None, "ouch"),
            ("no renderer", PAGE+"\ndelete module.exports.draw;", None, "exported draw"),
            ("no node", PAGE, dict(os.environ, NODE=str(self.folder/"missing")), "FileNotFoundError"),
            ("nowhere", PAGE, dict(os.environ, NODE="", PATH=str(self.folder)), "Node is needed"),
        ):
            with self.subTest(name=name):
                self.assertIn(message, self.run_page(source, status=2, env=env, original=PAGE))

    def test_no_places(self):
        self.view.update(rows=[], changes=[])
        self.assertIn("0 places compared", self.run_page())          # no line, nothing to compare: `test_a_table_without_a_line` has both sides

    def test_no_reader(self):
        self.assertIn("address helpers", self.run_page(PAGE+"\ndelete module.exports.readAddress;", status=1))

    def test_other_interface(self):
        src = PAGE + """
module.exports.readAddress=(v,q)=>{let s=readAddress(v,q); s.open=new Set(s.open); return s};
"""
        src = src.replace("choices(v,input);", "choices(v,{open:new Set(),...input});")
        self.run_page(src.replace("s.open.includes", "s.open.has"))

    def test_equivalent_presentations(self):
        self.view["compares"][1]["runtimes"].reverse()
        source = PAGE.replace(" · </span>", " &#183; </span>")
        source = source.replace("w.shown+' · '", "w.shown+': '")
        source = source.replace("tag('div',esc(w.fields", "tag('li',esc(w.fields")
        source = source.replace('100-80*val(id)/max', '+(100-80*val(id)/max).toFixed(1)')

        self.assertIn("condition heading", self.run_page(
            source.replace("long40(cond.label)+", "esc(cond.label)+"), status=1))
        source = source.replace(
            "aria-pressed=\"'+(s.sort===t.id&&s.by===m.id)+'\"",
            "aria-sort=\"'+(s.sort===t.id&&s.by===m.id?(m.better==='low'?'ascending':'descending'):'none')+'\"")
        self.assertIn("aria-sort", source)
        self.run_page(source)

    def test_only_folded_and_partial_group(self):
        for condition in self.view["conditions"]:
            condition["listed"] = False
        self.view["together"][0]["measures"] = ["wait", "rate", "size"]
        # On the phone only the middle member is offered. On the desk
        # two different missing measures can have the very same reason.
        self.run_page()

    def test_other_machine(self):
        self.view["tasks"].append(dict(id="image", label="Image"))
        row = copy.deepcopy(self.view["rows"][0])
        row.update(id="more", machine="phone", processor="gpu", task="image")
        self.view["rows"].append(row)
        self.run_page()
        mistake = PAGE.replace("fmt(val.v,m)",
                "(s.machine==='phone' && s.task==='image' && s.measure==='size' && s.view==='same'?'0':fmt(val.v,m))")
        self.assertIn("machine=phone processor=gpu task=image", self.run_page(mistake, status=1))

    def test_contract_one_and_two(self):
        for file in sorted(self.samples.glob("*.json")):
            with self.subTest(sample=file.name):
                self.view = json.loads(file.read_text())
                if self.view["contract"] in (1, 2):
                    if self.view.get("withheld"):
                        self.run_page(CHECK.with_name("page.js").read_text(),
                                      labels=json.loads(CHECK.with_name("words.json").read_bytes()))
                    else:
                        self.run_page()

    def test_the_page_itself(self):
        # Everything above tries the check on a page made for it. Here it reads the real one.
        for file in sorted(self.samples.glob("*.json")):
            with self.subTest(sample=file.name):
                subprocess.run([sys.executable, "-B", str(CHECK.with_name("build.py")), "--view", str(file),
                                "--out", str(self.folder)], check=True, stdout=subprocess.DEVNULL)
                code, output = self.check_installed(300)
                self.assertEqual((code, output.splitlines()[-2:-1]), (0, ["0 faults"]), output[-1500:])

    def test_policy(self):
        for bad in ("", POLICY.replace("default-src", "img-src"),
                    POLICY.replace("<head>", "<head><title>test</title>")):
            with self.subTest(head=bad):
                self.assertIn("Content-Security-Policy", self.run_page(head=bad, status=1))

    def test_matching_browser(self):
        # Save draw's results by URL, then let a separate command look them
        # up based solely on the file address it actually received.
        src = PAGE.replace("return out;", r"""
  require('fs').appendFileSync(__dirname+'/snapshots', JSON.stringify([address(v,s),out])+'\n');
  return out;""")
        program = self.folder / "browser"
        program.write_text(r"""#!/usr/bin/env python3
from pathlib import Path
import json, sys
from urllib.parse import urlsplit, parse_qsl, unquote
from html import escape, unescape
import re
snapshots = Path(__file__).with_name('snapshots').read_text().splitlines()
url = urlsplit(sys.argv[-1])
query = dict(parse_qsl(url.fragment))
page = Path(unquote(url.path))
if page.name == "change.html":
    assert 'button[data-change="0"]' in page.read_text()
    assert query["changes"] in ("1", "all") and "open" not in query
    if query["changes"] == "all":
        assert query["machine"] == "phone" and query["processor"] == "gpu" and query.pop("find")
        query.update(machine="desk",processor="cpu")
    query["open"] = "r1"
size = next((arg for arg in sys.argv if arg.startswith('--window-size=')), '')
if size or url.query:
    assert page.parent != Path(__file__).parent
    assert "data-check-search" in page.read_text()
    assert "data-check-layout" in page.read_text()
    assert "getBoundingClientRect" in page.read_text()
width = None
if size:
    outer = page.read_text()
    assert outer.count('<iframe ') == 1 and 'frame.contentDocument' in outer
    width = int(re.search(r'<iframe width="(\d+)" height="930"',outer)[1])
    assert int(size.split('=')[1].split(',')[0]) >= max(width,500)
    child = unescape(re.search(r'srcdoc="([^"]+)"',outer)[1])
    assert 'parent.location.hash' in child and 'innerWidth' in child and '<main>' in child
    assert not url.query and (not query or query.get("open") or query["others"]=="1" and
                               (query.get("view")=="fast" or query.get("sort")=="a"))
    with Path(__file__).with_name('sizes').open('a') as out:
        print(width,size,file=out)
layout = dict(width=width,
              values=64,overflow=0,tall=[],overlaps=[])
with Path(__file__).with_name("urls").open("a") as out:
    print(sys.argv[-1],file=out)
Path(next(x.split('=',1)[1] for x in sys.argv if x.startswith('--log-net-log='))).write_text('{"events":[{"type":"URL_REQUEST_START_JOB","params":{"initiator":"not an origin","url":"https://example.org/self"}}]}')
for address, html in map(json.loads, snapshots):
    if dict(parse_qsl(address.lstrip('#'))) == query:
        if size:
            for cls, paint in (("n", "normal"), ("n best", "best")):
                attr = ' data-light="'+paint+'" data-dark="'+paint+'"'
                html = html.replace('<span class="'+cls+'"><b class="v">',
                                    '<span class="'+cls+'"><b class="v"'+attr+'>')
        result="<html data-check-layout='"+json.dumps(layout)+"' data-check-search='?"+url.query+"'><main>"+html+'</main></html>'
        print('<pre id="check-frame">'+escape(result)+'</pre>' if size else result)
        break
else:
    raise ValueError(query)
""", encoding="utf-8")
        program.chmod(0o755)
        args = ("--browser", str(program), "--least", "64")
        output = self.run_page(src, args=args)
        self.assertIn("64 values on the first screen", output)
        self.assertNotIn("data-check-layout", (self.folder/"index.html").read_text())
        urls = (self.folder/"urls").read_text().splitlines()
        self.assertEqual(len(urls), 33)
        self.assertIn("change.html#", urls[-2])
        self.assertIn("changes=1", urls[-2])
        self.assertIn("change.html#", urls[-1])
        self.assertIn("changes=all", urls[-1])
        self.assertTrue(urls[0].endswith("index.html"))
        self.assertIn("?key=1#", urls[6])
        for index in (7, 8, 9, 10):
            self.assertEqual(urls[index:31:4], [urls[index]] * 6)
        self.assertIn("open=", urls[8])
        self.assertIn("sort=a", urls[10])
        self.assertIn("compare=ab", urls[10])
        self.assertEqual((self.folder/"sizes").read_text().splitlines(),
                         [f"{width} --window-size={max(500,width)},930"
                          for width in (1400, 768, 741, 740, 390, 375) for _ in range(4)])
        for item in ("machine=desk", "processor=cpu", "compare=ab", "changes=1", "left=1",
                     "open=", "find=", "others=1"):
            self.assertTrue(any(item in u for u in urls))
        good = program.read_text()
        for before, after, diagnostic in (
            ('query["open"] = "r1"', 'if query["changes"] == "all": query["open"] = "r1"', 'browser change 0'),
            ('if size:\n            for cls', '''if query.get("changes") == "all":
            html = html.replace('name="find" value=""', 'name="find" value="lost"')
        if size:
            for cls''', 'find input'),
            ("values=64", "values=63", "first screen saw"),
            ("width=width,", "width=500 if width==390 else width,", "browser width saw '500', expected '390'"),
            ("overflow=0", "overflow=int('768' in size and 'sort' in query)", "sideways overflow at 768"),
            ('("n", "normal")', '("n", "best")', "browser light paint"),
            ("data-dark=\"'+paint+'\"", 'data-dark="normal"', "browser dark paint"),
            ("overflow=0", "overflow=int(width==375)", "sideways overflow at 375"),
            ("overflow=0", "overflow=int(width==740 and 'open' in query)", "sideways overflow at 740"),
            ("overflow=0", "overflow=int('1400' in size)", "sideways overflow at 1400"),
            ("tall=[]", "tall=[['r1',47]]", "line r1 height"),
            ("overlaps=[]", "overlaps=[['Arc','Bolt']]", "head text overlap"),
            ("overlaps=[]", "overlaps=[],problems=[['initial ground','black'],['letters beside number','r1'],"
             "['runtime horizontal','p1'],['runtime vertical','p2']]", "initial ground"),
        ):
            with self.subTest(mistake=diagnostic):
                program.write_text(good.replace(before, after))
                (self.folder/"snapshots").write_text("")
                result = self.run_page(src, args=args, status=1)
                self.assertIn(diagnostic, result)
                if diagnostic == "initial ground":
                    for issue in ("letters beside number", "runtime horizontal", "runtime vertical"):
                        self.assertIn(issue, result)

    def test_fake_browser(self):
        program = self.folder / "browser"
        program.write_text(r"""#!/usr/bin/env python3
import json, sys, re, html
from urllib.parse import unquote, urlsplit
from pathlib import Path
assert '--headless=new' in sys.argv and '--dump-dom' in sys.argv
assert sys.argv[-1].startswith('file:///')
def option(name):
    return Path(next(x.split('=',1)[1] for x in sys.argv if x.startswith(name+'=')))
assert not list(option('--user-data-dir').iterdir())
option('--log-net-log').write_text(json.dumps({'events':[
    {'type':'URL_REQUEST_START_JOB','params':{'url':'https://example.org/dynamic'}}]}))
page = Path(unquote(urlsplit(sys.argv[-1]).path))
width = int(re.search(r'<iframe width="(\d+)"',page.read_text())[1]) if page.name=='frame.html' else None
layout = dict(width=width,values=64,overflow=0,tall=[],overlaps=[])
result="<html data-check-layout='"+json.dumps(layout)+"' "+'data-check-search=""><main>unexpected text</main><img src="https://example.org/pixel"></html>'
print('<pre id="check-frame">'+html.escape(result)+'</pre>' if width else result)
""", encoding="utf-8")
        program.chmod(0o755)
        output = self.run_page(args=("--browser", str(program)), status=1)
        # All 33 visits fail three ways, plus the query. Only 40 faults are printed.
        self.assertIn("100 faults", output)
        self.assertEqual(output.count("browser change 0"), 1)
        self.assertEqual(output.count("unexpected text"), 13)
        self.assertIn("browser query after load", output)
        self.assertEqual(output.count("https://example.org/dynamic"), 13)
        self.assertEqual(output.count("https://example.org/pixel"), 12)




if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import in_parts
    some = dict(defaultTest=["DrawnTest.test_right", "DrawnTest.test_mutations"]) if SHORT else {}
    sys.exit(in_parts.main(argv=[word for word in sys.argv[1:] if word != "--short"], **some))
