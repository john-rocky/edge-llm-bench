#!/usr/bin/env python3
"""How far apart two numbers have to lie before they count as different: one width for each kind of device, processor and number.

The widths stand in methodology/widths.tsv, each with the count behind it. Every place that needs one asks here:

    width("android", "litert-lm-gpu", "prefill_tps")     -> 30.0      the runtime as device-runs.csv writes it, or its processor ("GPU")
    said("linux", "CPU", "decode_tps")                   -> "5 %, not measured yet"

A place without a line of its own has 5 %. The count holds one model file against itself: the launches of one program, version, file, task and
context on one device in one session, dealt out in turn (the 1st, 3rd, 5th ... against the 2nd, 4th, 6th ...), as two files that run in turns are.
The move of a set is the larger of the two middle values over the smaller one, in percent. A set needs four launches that
the pages count, and a launch gives one number, whatever passes it made. On the GPU of an Android phone and on the Windows PC a launch that built the engine's file cache is in the count too
(WITH_THE_BUILDER; the column with_the_launch_that_built_the_cache), because few sets would be left without it. The short chat has a prompt of 19
tokens and is counted apart.

    python3 scripts/widths.py          prints the table with the counts from results/summary/device-runs.csv; the widths stay as they are
"""
import collections
import csv
import functools
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIDTHS_TSV = os.path.join(ROOT, "methodology", "widths.tsv")
ELSEWHERE = 5.0        # %, for a place without a line
KIND = {"mac": "Mac", "ios": "iPhone", "android": "Android", "windows": "Windows PC", "linux": "Linux PC"}
NUMBER = {"decode_tps": "reply speed", "prefill_tps": "prompt speed", "ttft_ms": "time to the first word"}
PLACES = ("CPU", "GPU", "NPU", "integrated GPU")
WITH_THE_BUILDER = (("Android", "GPU"), ("Windows PC", "CPU"), ("Windows PC", "GPU"))
SET = ("platform", "device", "runtime", "model_id", "model_file", "model_sha256", "task", "context_tokens", "engine_version", "engine_artifact", "campaign")
DEVICES = (("SM-S942Q", "Galaxy S26"), ("Mac16,9", "Mac Studio (M4 Max)"), ("iPhone18,1", "iPhone 17 Pro"), ("iPhone19,2", "iPhone 18 Pro"))


@functools.lru_cache(maxsize=None)
def lines(path=WIDTHS_TSV):
    """{(kind of device, processor, number): its line of the file}"""
    with open(path, newline="", encoding="utf-8") as fh:
        return {(r["device_kind"], r["processor"], r["number"]): r for r in csv.DictReader(fh, delimiter="\t")}


def line(platform, runtime, metric):
    place = runtime
    if runtime not in PLACES:
        from changed import processor
        place = processor(platform, runtime)
    at = [(KIND.get(platform, platform), p, NUMBER[metric]) for p in (place, place.split()[-1])]       # an integrated GPU has the line of the GPU
    return next((lines()[k] for k in at if k in lines()), None)


def width(platform, runtime, metric):
    """The width in percent. platform and metric as device-runs.csv writes them."""
    found = line(platform, runtime, metric)
    return float(found["width_percent"]) if found else ELSEWHERE


def said(platform, runtime, metric):
    """The width in words, with what a page has to add where nobody has measured it."""
    found = line(platform, runtime, metric)
    return f"{width(platform, runtime, metric):g} %" + ("" if found and int(found["sets"]) else ", not measured yet")


# ---------------------------------------------------------------- the count

def move(values):
    """How far one half of the launches lies from the other, in percent."""
    one, two = statistics.median(values[::2]), statistics.median(values[1::2])
    return (max(one, two) / min(one, two) - 1) * 100


def launches(rows):
    """The passes of each launch, in time order. On a Mac, an iPhone and Linux a cold pass begins a launch, or every pass is one where the program is started
    anew for each; elsewhere the passes of a launch have one start time."""
    out, began = [], None
    for r in sorted(rows, key=lambda r: (r["timestamp"], int(r.get("launch_pass") or 0))):
        when = (r["source"], r["timestamp"])
        if r["platform"] in ("mac", "ios", "linux") and not r["runtime"].startswith("executorch"):
            new = began is None or r["cold_run"] == "True"
        else:
            new = when != began
        if new:
            out.append([])
        out[-1].append(r)
        began = when
    return out


def sets(rows):
    """One dict for each number of each set of four launches or more."""
    import regression_watch as watch
    from changed import processor, runtime
    from render_leaderboard import arm_row
    groups = collections.defaultdict(list)
    for r in rows:
        if r["timestamp"] and r["engine_version"]:
            at = (KIND.get(r["platform"], r["platform"]), processor(r["platform"], r["runtime"]))
            groups[tuple(r[k] or "" for k in SET)].append(dict(r, first_ever="") if at in WITH_THE_BUILDER else r)
    for key, some in groups.items():
        if len(started := launches(some)) < 4:
            continue
        at = dict(zip(SET, key))
        regime = watch.headline(at["platform"], at["task"], arm_row(some))[0]
        values = collections.defaultdict(list)
        for one in started:
            a = arm_row(one)
            same, decode, _, _ = watch.headline(at["platform"], at["task"], a)
            if same == regime:
                for metric, value in (("decode_tps", decode), ("prefill_tps", a["prefill"]), ("ttft_ms", a["ttft"])):
                    if value:
                        values[metric].append(float(value))
        for metric, vs in values.items():
            if len(vs) >= 4:
                yield {"device_kind": KIND.get(at["platform"], at["platform"]), "processor": processor(at["platform"], at["runtime"]), "number": NUMBER[metric], "move": round(move(vs), 1),
                       "runtime": runtime(at["runtime"]) or at["runtime"], "short": at["task"] == "short-chat" or "-20x" in at["task"], "file": at["model_file"].split("/")[-1], "device": next((w for d, w in DEVICES if at["device"].startswith(d)), at["device"]),
                       "day": started[0][0]["timestamp"][:10], "launches": " against ".join(", ".join(f"{v:.4g}" for v in half) for half in (vs[::2], vs[1::2]))}


def counted(found, old):
    """The lines of the file with their counts made anew from the sets; the widths of `old`."""
    for key, was in old.items():
        mine = [x for x in found if (x["device_kind"], x["processor"], x["number"]) == key]
        some, short = ([x for x in mine if x["short"] is side] for side in (False, True))
        top = max(some, key=lambda x: (x["move"], x["day"], x["file"]), default={})
        yield {**was, "sets": len(some), "sets_past_the_width": sum(x["move"] > float(was["width_percent"]) for x in some), "measured_on": ", ".join(sorted({x["device"] for x in some})),
               "with_the_launch_that_built_the_cache": "yes" if some and key[:2] in WITH_THE_BUILDER else "",
               "runtimes": ", ".join(sorted({x["runtime"] for x in some})), "model_files": len({x["file"] for x in some}), "days": len({x["day"] for x in some}), "largest_percent": top.get("move", ""),
               **{f"largest_{k}": top.get(k, "") for k in ("file", "device", "day", "launches")},
               "short_chat_sets": len(short), "short_chat_largest_percent": max((x["move"] for x in short), default="")}


def main():
    with open(os.path.join(ROOT, "results", "summary", "device-runs.csv"), newline="", encoding="utf-8") as fh:
        rows = list(counted(list(sets(csv.DictReader(fh))), lines()))
    out = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), delimiter="\t", lineterminator="\n")
    out.writeheader()
    out.writerows(rows)


if __name__ == "__main__":
    main()
