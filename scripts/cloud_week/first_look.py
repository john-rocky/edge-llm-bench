"""A first look at a new release on the day it is there: a run of ./bench cloud-week that a release starts, not the week.

Setting "first_look" (off by default). A release of LiteRT-LM or llama.cpp above the pinned one is measured beside the
pinned one, in turns on the first Android phone of the settings, with a few rows of the weekly list: at once, and again
12 hours later for what moved, since the rule for a change (scripts/changed.py) needs two nights to be sure of a small
one. A weekly run that carries the release counts as either of the two; the other phones come with the week. In the last
36 hours before a week no look begins (week.choose), so with one or two days between runs there is none at all.

"dollars_per_release" is the purse of all looks at a release. The first may take 70 percent of it, the second what is
left; as in a week, a job that could cost more than the rest is not sent, and one that the platform never ended counts with
the most it can cost. Only jobs with both builds run: when the new one cannot be fetched, nothing is billed. A look without
a number is tried once more, from the same purse.
"""
import hashlib
import math
import os
import re
import statistics

import settings
import run_cell
from bench_common import text_prompt
from validate_cells import parse_line

# the rows of a look: this task of these models (turns= in the weekly list), with each release where it computes here
MODELS, TASK = ("gemma-4-e2b", "qwen3.5-0.8b"), "native-benchmark-1024x256"
RUNTIMES = {"litert-lm": ("cpu", "gpu"), "llama.cpp": ("cpu",)}         # a new llama.cpp for the GPU comes with the week
APART_S, DAY = 12 * 3600, 86400
TRIES, AGAIN_S = 2, 6 * 3600
FIRST_SHARE = 0.7
# rows that a look leaves out on purpose; the first is also said of a row for which the first night gave no answer
STILL, ALONE = LEFT_OUT = "the first night saw no change in it", "no new build beside it"


def run_name(runtime, tag, n):
    """The same name on every computer: the claim of this name is what makes a look happen once."""
    return "f" + hashlib.sha256(f"{runtime} {tag} {n}".encode()).hexdigest()[:6]


def second_night(ended):
    """When the night after a run may begin: 12 hours later, and on another day of the records, which count in UTC (the page
    keeps one point a day)."""
    return max(ended + APART_S, (ended // DAY + 1) * DAY)


def due(s, releases, runs, now):
    """What week.py begins: {"run": its name, "settings": what differs from the week}, or None. releases = {runtime:
    the newest release above the pinned one}, runs = {run: its claim, with its "end"}, oldest first."""
    phone = next((d for d in s["devices"] if settings.kind_of(d) == "android"), None)
    for runtime in RUNTIMES if s["first_look"] and phone else ():
        tag = releases.get(runtime)
        names = [run_name(runtime, tag, n) for n in range(1, 2 * TRIES + 1)]
        carried = {run: c for run, c in runs.items() if tag and c["releases"].get(runtime) == tag}
        if not tag or any(not c["end"] or c["end"].get("stopped") for c in carried.values()):
            continue                                    # nothing new, it is being measured, or a person stopped it
        nights = [c for c in carried.values() if c["end"]["numbers"]]
        looks = [c for run, c in carried.items() if run in names]
        only, tries, since = None, len(looks), 0
        left = s["dollars_per_release"] - sum(c["end"].get("dollars", c["limit"]) for c in looks)
        limit = min(left, FIRST_SHARE * s["dollars_per_release"])
        if nights:
            since = second_night(nights[0]["end"]["ended"])
            can = listed(s, phone, runtime)     # a week measures more than a look can repeat
            only = [name for name in (nights[0]["end"].get("moved") or {}).get(phone, []) if name in can]
            tries = sum(c["epoch"] >= since for c in looks)
            if not only or any(c["epoch"] >= since for c in nights):
                continue                                # nothing to be sure of, or the second night is there
            limit = left
        if looks:
            since = max(since, looks[-1]["end"]["ended"] + AGAIN_S)
        if tries < TRIES and now >= since and limit > 0:
            return {"run": names[len(looks)], "settings": {
                **s, "devices": [phone], "lists": {"android": settings.LISTS["android"]},
                "dollars_per_week": math.floor(limit * 100 + 1e-6) / 100, "releases": {runtime: tag},
                "only": {phone: only} if only else None}}
    return None


def alone(claim):
    """The settings a look takes instead of the week's: its own release, no other build and no other model."""
    if claim["kind"] != "release":
        return {}
    return {"look": claim["releases"], "only": claim["only"], "engines": [], "new_models": False}


def whole(p, only=None):
    """A plan of android/ddp/run_ddp.py with the jobs of a look: those with both builds in them, and in the second look
    (only = what moved on this phone) those that moved."""
    def why_not(job):
        cells = job.get("cells", [job])
        if len({"beside" in c["cell"]["opts"] for c in cells}) < 2:
            return ALONE.replace(" ", "-")          # paid for nothing
        same = only is None or key(cells[0]["arm"], cells[0]["modelDevice"], cells[0]["task"]) in only
        return "" if same else STILL.replace(" ", "-")
    jobs = [j for j in p["jobs"] if not why_not(j)]
    if not jobs:
        why = sorted({why_not(j).replace("-", " ") for j in p["jobs"]})
        raise SystemExit(f"nothing to measure, nothing billed: {', '.join(why) or 'no row for this phone'}")
    left = [(c["cell"], why_not(j), "") for j in p["jobs"] if why_not(j) for c in j.get("cells", [j])]
    return {**p, "jobs": jobs, "sessions": [s for s in p["sessions"] if not why_not(s["jobs"][0])], "skips": [*p["skips"], *left]}


def key(arm, file, task):
    """One configuration in a job and in its records: a model may have two files in one week."""
    return f"{arm} {os.path.basename(file)} {task}"


def short(rows, runtime):
    """The rows of the weekly list for a look at a release of this runtime, each in a job of its own: only the new build comes beside it."""
    out = []
    for row in rows:
        _, name, _, task, opts = parse_line(row)
        model, where = opts.get("turns"), opts.get("backend", "cpu")
        if (name, task) == (runtime, TASK) and model in MODELS and where in RUNTIMES[runtime]:
            out.append((MODELS.index(model), re.sub(r" turns=\S+", f" turns={model}-{where}" + ("-text" if opts.get("native-prompt") else ""), row)))
    return [row for _, row in sorted(out, key=lambda one: one[0])]


def listed(s, phone, runtime):
    """The rows of a look, as key() writes them."""
    with open(settings.list_of({**s, "lists": {"android": settings.LISTS["android"]}}, phone)) as fh:
        rows = [parse_line(row) for row in short([line.strip() for line in fh if line.startswith("android ")], runtime)]
    return {key(run_cell.arm_name(runtime, opts.get("backend"), native_prompt=opts.get("native-prompt")), f"{model.replace('/', '_')}_{opts['file']}", task)
            for _, _, model, task, opts in rows}


def moved(records, old, new):
    """What a second night can turn into an answer: the keys with a speed whose runs of the two builds lie apart, by more
    than the rule asks of each of two nights. old / new = {runtime: version}."""
    sides = {}
    for r in records:
        flags = [f for f in r["conditions"].get("protocolFlags") or [] if not f.startswith("cpu-capped")]
        build = r["engineVersion"].removesuffix("-snapdragon")      # llama.cpp has another file of one release for some phones
        versions = [name for name, given in (("old", old), ("new", new)) if build in given.values()]
        for speed in ("promptTokensPerSecond", "decodeTokensPerSecond"):
            if versions and not flags and r["conditions"].get("exitCode") == 0 and r["metrics"].get(speed):
                arm = r["runtime"].removesuffix("-prompt-text") + ("-prompt-text" if text_prompt(r) else "")
                name = key(arm, r["model"]["file"], r["task"])
                sides.setdefault((name, speed), {}).setdefault(versions[0], []).append(r["metrics"][speed])
    return sorted({name for (name, _), runs in sides.items() if moved_apart(*both(runs))})


def both(runs):
    """The range and median of each version's counted runs, as changed.py reads them."""
    return tuple({"median": statistics.median(v), "low": min(v), "high": max(v), "n": len(v)} if v else None
                 for v in (runs.get("old"), runs.get("new")))


def moved_apart(one, two):
    """Did the runs separate far enough for a second night to decide?"""
    import changed
    return changed.apart(one, two) and abs(changed.percent(one, two)) > changed.MORE_NIGHTS
