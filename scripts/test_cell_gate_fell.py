#!/usr/bin/env python3
"""cell_gate.fell / FELL: a launch whose reply fell to a small share of what the same file does on the same phone.

  python3 scripts/test_cell_gate_fell.py     # exit 0 = pass; no device, no network

testdata/cell-gate-fell.tsv: every llama.cpp launch of the phone and file pairs on which replies fell (Galaxy S26
in 2026), read from results/raw; retried captures (*.attempt1) are not among them. `fallen` = 1:
under 0.15 of the best launch of that phone and file, a fixed share, not this rule.
"""
import collections
import csv
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from cell_gate import fell  # noqa: E402

BAD = []


def ok(cond, what):
    print(("ok    " if cond else "FAIL  ") + what)
    if not cond:
        BAD.append(what)


def table():
    with open(os.path.join(HERE, "testdata", "cell-gate-fell.tsv")) as fh:
        rows = list(csv.DictReader((ln for ln in fh if not ln.startswith("#")), delimiter="\t"))
    begin = {}
    for r in rows:
        r["reply"] = float(r["reply"])
        begin[r["sitting"]] = min(begin.get(r["sitting"], "9"), r["time"])
    hits = collections.defaultdict(list)
    for r in rows:
        by_task = collections.defaultdict(list)
        for o in rows:
            if o is not r and (o["device"], o["file"]) == (r["device"], r["file"]) and \
                    (o["sitting"] == r["sitting"] or o["time"] < begin[r["sitting"]]):
                by_task[o["task"], o["context"]].append(o["reply"])
        same = by_task.pop((r["task"], r["context"]), [])
        hits[r["fallen"], fell(r["reply"], same, by_task.values()) is not None].append(r)
    n_bad, n_ok = (len(hits[f, True]) + len(hits[f, False]) for f in "10")
    ok(n_bad == 20 and len(hits["1", True]) == 20, f"{len(hits['1', True])} of {n_bad} fallen launches found")
    extra = sorted((r["device"], r["build"], r["time"][:10], r["reply"]) for r in hits["0", True])
    ok(n_ok == 152 and extra == [("Galaxy S26", "b11721", "2026-11-11", 3.6), ("Galaxy S26", "b11721", "2026-11-11", 5.4)],
       f"{len(extra)} alarms on {n_ok} others: the two neighbours of a fallen launch (Qwen3 4B, 3.6 and 5.4 tok/s "
       f"where 19 to 22 is usual) and no other: {extra}")


def record(ts, reply, task="long-context-1024-gen256", ctx=2048, cold=True, device="Phone", file="m.gguf"):
    return {"timestamp": ts, "runtime": "llama.cpp", "task": task, "model": {"id": "x/m", "file": file},
            "device": {"modelIdentifier": device}, "conditions": {"contextTokens": ctx},
            "metrics": {"decodeTokensPerSecond": reply, "coldRun": cold, "initialThermalState": "nominal"}}


def verdict(recs, history=None):
    with tempfile.TemporaryDirectory() as d:
        def write(name, rows):
            with open(os.path.join(d, name), "w") as fh:
                fh.write("".join(json.dumps(r) + "\n" for r in rows))
            return os.path.join(d, name)
        cmd = [sys.executable, os.path.join(HERE, "cell_gate.py"), "--runs", str(len(recs)),
               "--jsonl", write("cell.jsonl", recs)]
        if history is not None:
            cmd += ["--history", write("history.jsonl", history)]
        return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()


def cli():
    low = [record(f"2026-11-13T1{i}:00:00Z", v) for i, v in enumerate((0.7, 0.9, 0.8))]
    chat = [record(f"2026-10-27T1{i}:00:00Z", 11.8, "short-chat", 4096) for i in range(3)]
    ok(verdict(low) == "OK", "all launches of a capture fell, no history given: OK, as before this rule")
    ok(verdict(low, chat) == "FELL 3 6", "the same with the file's short chats as history: FELL")
    later = [dict(r, timestamp="2026-12" + r["timestamp"][7:]) for r in chat]
    ok(verdict(low, later) == "OK", "launches from after the capture are no reference")
    ok(verdict(low, [dict(r, device={"modelIdentifier": "Other"}) for r in chat]) == "OK",
       "another phone's launches are no reference")
    ok(verdict(low, [record(r["timestamp"], 11.8, "short-chat", 4096, cold=False) for r in chat]) == "OK",
       "warm passes are no reference for cold launches")
    half = [record(f"2026-11-13T1{i}:00:00Z", v) for i, v in enumerate((6.0, 6.2, 6.1))]
    ok(verdict(half, chat) == "OK", "a long input that replies at half the short chat's speed: OK")
    ok(verdict(low, []) == "OK", "an empty history: nothing to compare, OK")


def utf8():
    """Windows reads text in the code page of its language unless the program names one: records and lists are UTF-8."""
    code = ("import csv, sys; import bench_common, cell_gate, render_leaderboard\n"
            "one, table = sys.argv[1:]\n"
            "said = [bench_common._load_json(one)['reply']] + [r['reply'] for r in cell_gate.load_records(one, []) + cell_gate.load_records(None, [one])]\n"
            "assert said == ['\\u2014 \\u6771'] * 3, said\n"
            "assert render_leaderboard.load(table)[0]['device'] == '\\u2014 \\u6771'\n")
    with tempfile.TemporaryDirectory() as d:
        one, rows = os.path.join(d, "one.json"), os.path.join(d, "rows.csv")
        with open(one, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"reply": "\u2014 \u6771"}, ensure_ascii=False))
        with open(rows, "w", encoding="utf-8") as fh:
            fh.write("device\n\u2014 \u6771\n")
        # LC_ALL=C without UTF-8 mode stands in for such a Windows: ASCII alone is read there
        env = dict(os.environ, PYTHONPATH=HERE, LC_ALL="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        run = subprocess.run([sys.executable, "-c", code, one, rows], capture_output=True, text=True, env=env)
    ok(run.returncode == 0, "records and tables are read as UTF-8 whatever the computer's language " + run.stderr[-300:])


if __name__ == "__main__":
    table()
    cli()
    utf8()
    print(f"{len(BAD)} failed" if BAD else "all passed")
    sys.exit(1 if BAD else 0)
