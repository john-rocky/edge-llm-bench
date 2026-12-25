"""Rows that are compared run in one job on one lab unit, in turns: turns=<label> in a cells file.

Two units of one phone differ, so a difference between two jobs is not a result. All rows with one label become one
job, whatever their runtime, backend, build or file. A round launches each row once; every second round runs in the
reverse order (A B C, C B A, A B C), so a phone that gets warmer does not always hit the same row last. A row's
cooldown= is the rest after its launch: a short launch needs a short one. The two launches of a llama-bench run follow
each other at once, as the prompt and the reply do inside one LiteRT-LM launch.

A lab holds the clock of some phones below its maximum all the time ("clockHeld" in devices.json), and there a launch on the
CPU lowers it further. Two launches that start at different clocks cannot be compared. So on such a phone a launch on the GPU
stands between two launches on the CPU where the rows have enough of them (held_legs), and every launch on the CPU waits until the clock
is back where the lab holds it (CLOCK_WAIT). It is never at the phone's own maximum there.

The unit reads the launches from a pushed file, turns.sh (ddp_cell.sh --turns=). So a command may hold any character:
the platform's argument list cannot carry quotes or braces. A row without a label whose command has such characters
goes the same way, as a job of one row (android/ddp/run_ddp.py plan()).

The engine files of a job go as one tar per build: a job may push at most 50 files.
"""
import hashlib
import os
import re
import shlex
import string
import tarfile

LETTERS = string.ascii_lowercase
# All launches in a job share this wait budget for cooling and clock recovery, in seconds.
WAIT_TOTAL = 120
# on a phone with "clockHeld" a launch on the CPU also waits for the clock: at most CLOCK_WAIT s, and all launches of a job
# together CLOCK_WAIT_EACH s for each of them. In the stored runs of the Galaxy S26, 48 launches came two minutes or more after one
# that had lowered the clock, and had it read at their start: 47 found it back. Shorter rests are not among them
CLOCK_WAIT, CLOCK_WAIT_EACH = 120, 45
# one launch may take this many times its estimate (within the two bounds, s) before it is stopped as hung
LIMIT_FACTOR, LIMIT_MIN, LIMIT_MAX = 4, 180, 1200
# billed time beside the launches: the wrapper's reads, and per GB the unpacking and the hashing of what was pushed (the
# push itself comes before the phone's time begins: 2026-12-23, 1.8 GB, 13 s from there to the first launch)
JOB_OVERHEAD_S, PUSH_S_PER_GB = 20, 6
PUSH_LIMIT = 50


def groups(cells):
    """{label: rows} of the cells file, checked before any row is filtered for a device."""
    out = {}
    for cell in cells:
        opts = cell["opts"]
        if "turns" not in opts:
            continue
        label = opts["turns"]
        if not label:
            raise SystemExit("turns= requires a nonempty label")
        if not opts.get("file") and not opts.get("exclude"):
            raise SystemExit(f"turns={label}: every row needs file=")
        out.setdefault(label, []).append(cell)
    for label, rows in out.items():
        if len(rows) > len(LETTERS):
            raise SystemExit(f"turns={label}: {len(rows)} rows, at most {len(LETTERS)}")
        for c in rows:
            for key in ("runs", "cooldown"):
                if key in c["opts"] and not c["opts"][key].isdigit():
                    raise SystemExit(f"turns={label}: {key} must be a whole number")
            if int(c["opts"].get("runs", "3")) < 1:
                raise SystemExit(f"turns={label}: runs must be >= 1")
    return out


def first_builds(cell):
    """Does the first launch of this row build its engine's file cache? Then it does not count (record.py)."""
    runtime = cell.get("runtime", "litert-lm")
    return runtime == "litert-lm" or bool(runtime != "executorch" and cell.get("engineBuild") and cell["backend"] == "gpu"
                                          and cell.get("binname") != "llama-bench")


def legs(runs, idle=()):
    """The launches in order, [(round, row index)]; runs = each row's number of runs, idle = which rows have a first launch that
    does not count (first_builds). Those launches are the first round. The others follow in rounds, every second round of the
    job in the reverse order. A row with more launches than the others runs on alone at the end, so the launches that count stand
    side by side from the first one on: with the odd one in front, no two of them would (A | A B | B A)."""
    first = [i for i, builds in enumerate(idle) if builds]
    left = [n - (i in first) for i, n in enumerate(runs)]
    rounds = [first] * bool(first) + [[i for i, n in enumerate(left) if n > done] for done in range(max(left))]
    return [(r, i) for r, rows in enumerate(rounds, 1) for i in (rows if r % 2 else reversed(rows))]


def on_cpu(cell):
    return cell["backend"] not in ("gpu", "npu", "vulkan", "qnn")


def held_legs(cells):
    """legs() for a phone whose clock a lab holds down, from the planned rows: one task after the other, so that what is compared runs
    close together. The rounds (held_rounds) are numbered through the job."""
    tasks, out, number = {}, [], 0
    for i, cell in enumerate(cells):
        tasks.setdefault(cell["task"], []).append(i)
    for rows in tasks.values():
        for number, block in enumerate(held_rounds(cells, rows), number + 1):
            out += [(number, i) for i in block]
    return out


def rounds_of(cells, rows):
    """legs() of these rows alone -> (the launches that do not count, [the rounds after them]), as lists of row indices."""
    idle = [first_builds(cells[i]) for i in rows]
    order = legs([cells[i]["runs"] for i in rows], idle)
    rounds = [[rows[i] for r, i in order if r == n] for n in range(1, order[-1][0] + 1)]
    return (rounds[0], rounds[1:]) if any(idle) else ([], rounds)


def held_rounds(cells, rows):
    """The launches of one task, [[row index]]. Before each launch on the CPU stands a launch on the GPU, so the clock has the time of
    that launch and the rests around it to come back. Within a round of the rows on the CPU these are launches of one runtime with
    one model, so all of the round had the same before them; from round to round the runtimes take turns. Where the rows on the GPU
    have too few launches for a round, its launches follow each other. The launches that do not count come first, and those on the
    GPU that no round needs come last."""
    cpu, gpu = [i for i in rows if on_cpu(cells[i])], {}
    if not cpu:
        first, rounds = rounds_of(cells, rows)
        return [first, *rounds] if first else rounds
    for i in rows:
        if i not in cpu:
            gpu.setdefault((cells[i]["arm"], cells[i]["modelId"]), []).append(i)
    (first, rounds), idle, stock = rounds_of(cells, cpu), {}, {}
    for kind, some in gpu.items():
        idle[kind], more = rounds_of(cells, some)
        stock[kind] = idle[kind] + [i for block in more for i in block]
    left, before = {kind: len(launches) for kind, launches in stock.items()}, []
    for block in rounds:        # the runtime before the launches of each round: another one than last time if it has enough left
        able = [kind for kind in stock if left[kind] >= len(block)]
        before.append(max([kind for kind in able if [kind] != before[-1:]] or able, key=left.get, default=None))
        if before[-1]:
            left[before[-1]] -= len(block)
    feed = {}
    for kind, launches in stock.items():
        skip = min(len(idle[kind]), left[kind])     # a launch that does not count is used only when the others are too few
        first += launches[:skip]
        feed[kind] = iter(launches[skip:])
    out = [first, *([x for i in block for x in ([next(feed[kind]), i] if kind else [i])] for block, kind in zip(rounds, before)),
           [i for launches in feed.values() for i in launches]]
    return [block for block in out if block]


def token_counts(task):
    """(prompt, reply) tokens a task runs, for the time estimate."""
    if task.startswith("native-benchmark-"):
        p, d = task[len("native-benchmark-"):].split("x")
        return int(p), int(d)
    if task.startswith("long-context-"):
        parts = task.split("-")
        return int(parts[2]), next((int(x[3:]) for x in parts if x.startswith("gen") and x[3:].isdigit()), 256)
    return 64, 256


# Round planning assumptions for a 1 GB file, for a phone without speeds of its own.
DEFAULT_SPEEDS = {"litert-lm-cpu": [125, 12], "litert-lm-gpu": [400, 16], "llama.cpp": [50, 20]}


def launch_seconds(cell, arm, file_bytes, speeds, bench, iterations):
    """The estimated seconds of one run's launches, a list. speeds comes from android/ddp/devices.json or DEFAULT_SPEEDS:
    {arm: [prompt tokens/s, reply tokens/s]} for a file of 1 GB. A larger file reads more bytes per token: the rates
    fall with its size. bench = the two commands of a llama-bench run (-r says how often each test repeats, five times
    when it says nothing), None for one launch of `iterations` prompts and replies."""
    arm = arm.removesuffix("-prompt-text")
    prefill, decode = speeds.get(arm) or speeds.get(arm.rsplit("-", 1)[0]) or min(speeds.values())
    gb = max(file_bytes or 1e9, 1e8) / 1e9
    p, d = token_counts(cell["task"])
    tp, td = p / (prefill * gb ** -0.4), d / (decode * gb ** -0.6)
    load = 2 + 1.5 * gb
    if bench:       # the prompt after a warm-up prompt; the reply behind a context that is filled once
        prompts, replies = (int((re.findall(r" -r (\d+)", command) or [5])[-1]) for command in bench)
        return [load + (1 + prompts) * tp, load + tp + replies * td]
    return [load + iterations * (tp + td)]


def limit_seconds(expected):
    return min(LIMIT_MAX, max(LIMIT_MIN, round(LIMIT_FACTOR * max(expected))))


def script(cells, order):
    """turns.sh, read by ddp_cell.sh: every row's command, environment, time limit and rest, and the order."""
    lines = ["# One job of edge-llm-bench: its rows and the order of their launches (android/ddp/turns.py)",
             f"ARMS='{' '.join(LETTERS[i] for i in range(len(cells)))}'",
             f"LEGS='{' '.join(f'{r}:{LETTERS[i]}' for r, i in order)}'"]
    for i, c in enumerate(cells):
        a = LETTERS[i]
        lines += [f"# {a} = {c['cellId']}",
                  f"ARM_{a}_ENV={shlex.quote(c['env'])}",
                  f"ARM_{a}_MASK={shlex.quote(c['mask'] or 'none')}",
                  f"ARM_{a}_BIN={shlex.quote(c['binname'])}",
                  f"ARM_{a}_ERR={shlex.quote(c.get('errFile') or '')}",
                  f"ARM_{a}_LIMIT={c['perRunTimeout']}",
                  f"ARM_{a}_NEED={round(sum(c['expectSeconds']) + c['cooldown'])}",
                  f"ARM_{a}_REST={c['cooldown']}",
                  f"ARM_{a}_CMD={shlex.quote(c['command'])}",
                  f"ARM_{a}_CMD2={shlex.quote(c.get('command2') or '')}"]
    return "\n".join(lines) + "\n"


def text_push(text, name, device, inputs):
    sha = hashlib.sha256(text.encode()).hexdigest()
    return {"kind": "turns", "name": name, "local": None, "text": text, "bytes": len(text.encode()), "sha256": sha,
            "device": device, "object": f"{inputs}/turns/{sha}/{name}"}


def packs(files, dev_dir, inputs):
    """The engine entries of a push list as one tar per build -> (tar entries, the other entries). The tar's name in
    the bucket is the hash of its list of files and their sha256, so it is built only once; the unit hashes the
    unpacked files again (provenance.txt)."""
    builds, rest = {}, []
    for f in files:
        if f["kind"] == "engine" and f["device"].startswith(dev_dir + "/"):
            builds.setdefault("/".join(f["object"][len(inputs) + 1:].split("/")[1:3]), []).append(f)
        else:
            rest.append(f)
    tars = []
    for build, members in sorted(builds.items()):
        members = sorted(members, key=lambda f: f["device"])
        listing = "".join(f"{f['sha256']}  {f['device'][len(dev_dir) + 1:]}\n" for f in members)
        key = hashlib.sha256(listing.encode()).hexdigest()
        name = build.replace("/", "-") + ".tar"
        tars.append({"kind": "pack", "name": name, "local": None, "files": members, "sha256": None, "key": key,
                     "bytes": sum(f["bytes"] or 0 for f in members), "device": f"{dev_dir}/packs/{name}",
                     "object": f"{inputs}/engines/{build}/packs/{key}/{name}"})
    return tars, rest


def write_pack(entry, path, dev_dir):
    """The tar of a pack entry, the same bytes on every host."""
    with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as tar:
        for f in entry["files"]:
            info = tarfile.TarInfo(f["device"][len(dev_dir) + 1:])
            info.size, info.mode, info.mtime = os.path.getsize(f["local"]), 0o755, 0
            with open(f["local"], "rb") as fh:
                tar.addfile(info, fh)
    return path


def local_file(entry, folder, dev_dir):
    """A push entry's file on this host: its own, or the text or the tar written into folder. None = not here."""
    if entry.get("local"):
        return entry["local"]
    if "text" not in entry and "files" not in entry:
        return None
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{(entry['sha256'] or entry['key'])[:16]}-{entry['name']}")
    if "text" in entry:
        with open(path, "w") as fh:
            fh.write(entry["text"])
        return path
    return write_pack(entry, path, dev_dir)
