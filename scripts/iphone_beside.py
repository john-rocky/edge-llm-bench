#!/usr/bin/env python3
"""An engine's new version beside the pinned one on the iPhone, in one run (docs/dashboard-cells-v1.md, "Two apps on the iPhone").

The phone holds one of the bench's apps at a time (scripts/iphone_app.py), and two installs cost less than one per row: the whole
short list runs in four blocks, pinned new new pinned. Every row so gets the order old new new old, as a pair on the Mac, and is
closed by the same rules (scripts/mac_beside.py): each launch passes the gate, the two launches of one version agree, and nothing but
the engine differs in the records.

  iphone_beside.py plan --new NUMBER --cells FILE --until HH:MM [--old NUMBER]                 # the rows that fit, and their time
  iphone_beside.py sit  --new NUMBER --cells FILE --until HH:MM --device UDID --campaign NAME  # measure them; the phone is held already
  iphone_beside.py close --campaign NAME                                                       # the pairs once more from what lies there

NUMBER is an app of scripts/build_ios_apps.py; the pinned one is the week's app, or --old. FILE is an ordinary list of iPhone rows
(matrices/README.md). With --wanted N only rows short of N pairs run, fewest pairs first. As many run as end before --until with both
installs, their waits and the way back. All four blocks or none: a row counts only when the last block is in.

The campaign folder, results/raw/<NAME>:

  compare.json           what ran when, and the mark of a comparison: the summary takes no number from this folder
  blocks/1-old ...       one folder of scripts/bench_matrix_iphone.sh per block
  beside_pairs.json      per row: the four launches with their numbers, both apps, what differs (the Mac's form)
  BESIDE.txt             one line per row, PAIR or REFUSED with the reason

In the weekly job (`morning`): after the day's list of the iPhone, when the phone's entry in ops/dashboard-v1/schedule.json has
"beside": {"cells": FILE, "until": "HH:MM", "sittings": N}, the newest app of each engine that was built beside the week's app gets one
sitting, until each of its rows has N pairs.

Exit 0: every row that ran has its pair and any --wanted target is met for the whole list; 1: not every one, and the week's app is on the phone; 3: the week's app is NOT on the phone,
the next run brings it back first; 4: a program fault after the sitting began (see compare.json); 75: nothing was begun.
"""
import argparse
import contextlib
import datetime
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from bench_common import atomic_write, plain_arm
import build_ios_apps
import iphone_app
import iphone_store
import mac_beside
import mac_build
import phone_line
from mac_beside import Refused
from validate_cells import drafter_pair, iphone_drafter_args, sampler_of

ROOT = Path(__file__).resolve().parents[1]
RUNNER = "scripts/bench_matrix_iphone.sh"
KIND = "two apps on one iPhone"     # compare.json of such a sitting
BLOCKS = ("old", "new", "new", "old")
WAITS, LOST, FAULT = 75, 3, 4
TWICE, WEEK = 2, 7      # mornings in a row without a run, until a person is called: with time for it, and without
COOLDOWN = 100        # the runner's own rest before a row without cooldown=
RUNS = 4              # and its runs in a launch
RUN_S, LOAD_S = 8, 40  # one run, and the start of a launch with the copy of its records: 7 s a run for the slowest of 2026-12-23
#                        (Gemma 4 E4B, 1K prompt), 85 s for the longest launch of the small models with all of it (2026-11-07)
WARM_S = 20           # a launch that counts for nothing
SWAP_S = 30           # an install with its first launch: 10 s on 2026-12-23
BACK_S = 150          # the way back with a second try
ENGINES = ("litert-lm", "llama.cpp", "mlx-swift")
SAID = (*ENGINES, "mlx-swift-lm")
ARM_OF = {"litert-lm": "litert-lm-cpu", "llama.cpp": "llama.cpp-cpu"}   # the name the app's records have for a row with backend=cpu


class Ended(Exception):
    """The sitting cannot go on: why."""


class Stopped(BaseException):
    """A stop signal. The way back still runs."""


def log(text):
    print(f"iphone_beside: {time.strftime('%H:%M:%S')} {text}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- the two apps

def pair_of(old, new):
    """(the engine that differs, the differences as sentences) of two APP.json, or Refused when the pair says nothing."""
    if old.get("beside") or not new.get("beside"):
        raise Refused("not-a-pair", f"the first app is {old.get('beside') or 'pinned'} and the second {new.get('beside') or 'pinned'}")
    runtime = new["beside"].split("=", 1)[0]
    other = [name for name in ("commit", "code", "xcode", "sdk") if old.get(name) is None or old.get(name) != new.get(name)]
    if other:
        raise Refused("other-app", f"the two apps differ in {', '.join(other)}: build both from one commit with one Xcode")
    moved = {name for name in SAID if old["engines"].get(name) != new["engines"].get(name)}
    allowed = {"mlx-swift", "mlx-swift-lm"} if runtime == "mlx-swift" else {runtime}
    if runtime not in moved or moved - allowed:
        raise Refused("other-engines", f"the two apps differ in {', '.join(sorted(moved)) or 'no engine'}, and the pair is about {runtime}")
    if old["stamps"].get(runtime) == new["stamps"].get(runtime):
        raise Refused("same-stamp", f"the records of both apps would name {runtime} {old['stamps'].get(runtime)}")
    return runtime, [f"mlx-swift-lm moves with it: {old['engines']['mlx-swift-lm'][:9]} -> {new['engines']['mlx-swift-lm'][:9]}"
                     for _ in [0] if "mlx-swift-lm" in moved and runtime == "mlx-swift"]


# ---------------------------------------------------------------- the rows and their time

class Row:
    """One iPhone line of a cells file."""

    def __init__(self, line):
        platform, self.runtime, self.model, self.task, *options = line.split()
        self.line, self.opts = line, dict(o.split("=", 1) for o in options)
        self.cooldown, self.runs = int(self.opts.get("cooldown", COOLDOWN)), int(self.opts.get("runs", RUNS))
        self.arm = ARM_OF.get(self.runtime, self.runtime) if self.opts.get("backend") == "cpu" else self.runtime
        self.pair = None
        if mode := self.opts.get("drafter"):
            self.pair = drafter_pair(platform, self.runtime, self.model, self.task, self.opts)
            self.arm += f"-drafter-{mode}"

    @property
    def name(self):
        pick = self.opts.get("sampler")
        return f"{self.arm} {self.model} {self.task}" + (f" sampler={pick}" if pick else "")

    @property
    def slug(self):
        return self.name.replace("/", "_").replace(".", "_").replace(" ", "_").replace("sampler=", "sampler-")

    @property
    def seconds(self):
        return self.cooldown + LOAD_S + self.runs * RUN_S

    def warm_up(self):
        """The launch that builds this model's caches: one run of the short chat, with the row's context and backend."""
        flags = {"context-tokens": "--context-tokens", "backend": {"litert-lm": "--litert-backend", "llama.cpp": "--llama-backend"}.get(self.runtime)}
        if self.runtime == "litert-lm":
            flags["sampler"] = "--litert-sampler"
        more = [word for key, flag in flags.items() if flag and self.opts.get(key) for word in (flag, self.opts[key])]
        return ("--yardstick-autorun", "--runtime", self.runtime, "--model-id", self.model, "--task", "short-chat", "--runs", "1", *more,
                *iphone_drafter_args(self.runtime, self.opts))


def rows_of(cells, runtime):
    """The rows of the engine, each measured thing once. An anchor row is no part of a pair."""
    return rows_in(Path(cells).read_text(encoding="utf-8"), runtime)


def rows_in(text, runtime):
    """The same short list from a commit on the release road."""
    rows, seen = [], set()
    for line in text.splitlines():
        words = line.split("#")[0].split()
        if len(words) < 4 or words[0] != "ios" or words[1] != runtime:
            continue
        row = Row(" ".join(words))
        if row.opts.keys() & {"exclude", "manual", "anchor"} or row.task.startswith("native-benchmark-") or row.name in seen:
            continue
        seen.add(row.name)
        rows.append(row)
    return rows


def warm_rows(rows):
    """One row per model and backend."""
    return list({(row.arm, row.model): row for row in reversed(rows)}.values())[::-1]


def block_s(rows):
    """A block without its swap: the launches that count for nothing, then every row with the rest before it."""
    return WARM_S * (1 + len(warm_rows(rows))) + sum(row.seconds for row in rows)


def rest_s(rows, block, home, wait=None):
    """Everything from the start of block `block` (0 to 3) to the end of the way back, with `wait` seconds before each install,
    by default the longest wait. `home`: the week's app is the pinned one of the pair, so that the first swap and the way back
    need no install."""
    wait = iphone_app.SWAP_WAIT_S if wait is None else wait
    swaps = sum(1 for n in range(block, 4) if swap_at(n, home))
    return swaps * (SWAP_S + wait) + (4 - block) * block_s(rows) + BACK_S


def swap_at(block, home):
    return (block == 0 and not home) or (block > 0 and BLOCKS[block] != BLOCKS[block - 1])


def fitting(rows, seconds, home):
    """The rows that all four blocks have time for, in the order of the list: a long one that does not fit is passed over."""
    chosen = []
    for row in rows:
        if row in chosen:
            continue
        group = [r for r in rows if r.pair == row.pair] if row.pair else [row]
        if row.pair and len(group) < 2:
            continue
        if rest_s(chosen + group, 0, home) <= seconds:
            chosen.extend(group)
    return chosen


def enough(rows, seconds):
    """Whether so many seconds are worth a sitting of these rows: two of them fit, or the only one."""
    return bool(rows) and len(fitting(rows, seconds, True)) >= min(2, len(rows))


def on_the_phone(rows, cells, dev, extra=None):
    """(rows whose model is there, {name: why} of the others): nothing is downloaded inside a sitting."""
    items = {(i.runtime, i.model): i for i in iphone_store.items_of(cells, extra)}
    try:
        store = iphone_store.Store(iphone_store.read_files(dev, iphone_app.deadline.get()))
    except iphone_store.Unread as exc:
        raise Ended(f"the phone does not tell its files: {exc}") from exc
    lacks = {(i.runtime, i.model) for i in iphone_store.lacks(store, items.values())}
    return ([row for row in rows if (row.runtime, row.model) not in lacks],
            {row.name: "its model is not on the phone" for row in rows if (row.runtime, row.model) in lacks})


# ---------------------------------------------------------------- one block

def runner(root, rows_file, campaign, device, app_id, deadline, end):
    """One call of the iPhone runner into results/raw/<campaign>, ended at `end`. Its exit code; 124 when it was ended."""
    if time.time() >= end:
        raise Ended("no time is left for the runner")
    env = {**os.environ, "BENCH_UDID": device, "APP": app_id, "CAMPAIGN": campaign, "BENCH_GATE_DEADLINE": str(int(deadline))}
    run = phone_line.Run(["bash", str(root / RUNNER), "run", str(rows_file)], cwd=root, env=env)
    try:
        run.go()
        return run.p.wait(timeout=max(end - time.time(), 0))
    except subprocess.TimeoutExpired:
        return 124
    finally:
        # Even after bash exits, a launch or a group of gtimeout's own can still be using the phone.
        left = run.stop(grace=7, wait=2)        # in all less than the ten seconds after which the job ends this program by force
        if left:
            raise Ended(f"the runner still has processes after KILL: {left}")


def records_of(folder):
    out = []
    for path in sorted((folder / "device-jsonl").glob("*.json")):
        try:
            out.append((path, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as exc:
            raise Ended(f"{path.name} cannot be read ({type(exc).__name__})") from exc
    return out


def other_versions(folder, said):
    """What a block's records say of another app or another version than `said` (APP.json), in words; '' when all are right."""
    wrong = set()
    for _, record in records_of(folder):
        number, version = mac_beside.field(record, "device.appBuild"), record.get("engineVersion")
        runtime = plain_arm(str(record.get("runtime"))).removesuffix("-cpu")      # both halves of a pair run on one engine
        if number != said["number"]:
            wrong.add(f"app {number}, not {said['number']}")
        if version != said["stamps"].get(runtime):
            wrong.add(f"{runtime} {version}, not {said['stamps'].get(runtime)}")
    return "; ".join(sorted(wrong))


# ---------------------------------------------------------------- the pairs

def folder_of(out, n):
    return out / "blocks" / f"{n + 1}-{BLOCKS[n]}"


def launch_of(row, folder):
    """The row's records of one block: the newest launch's."""
    mine = [(p, r) for p, r in records_of(folder) if r.get("runtime") == row.arm and mac_beside.field(r, "model.id") == row.model
            and r.get("task") == row.task and (not row.opts.get("sampler") or sampler_of(r) == row.opts["sampler"])]
    return sorted((r for _, r in mine), key=lambda r: r["timestamp"])[-row.runs:]


def gate(rows, runs):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "launch.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return mac_beside.gate(path, runs) if rows else "no records"


def judge(launches, old, new, runtime, runs):
    """Apply the same gates and agreement limits at close and again to the records about to be posted."""
    for n, (side, _, rows) in enumerate(launches, 1):
        word = gate(rows, runs)
        if word != "OK":
            raise Refused("launch-failed", f"launch {n} of 4 ({side}) says {word}")
    was_rows, now_rows = ([r for s, _, rows in launches if s == side for r in rows] for side in ("old", "new"))
    differences = mac_beside.compare_records(SimpleNamespace(tag=new["stamps"][runtime]), was_rows, now_rows, old["stamps"][runtime])
    drift = {}
    for side in ("old", "new"):
        its = [mac_beside.numbers(rows) for s, _, rows in launches if s == side]
        drift[side] = {name: mac_beside.widest([launch[name] for launch in its]) for name in mac_beside.NUMBERS}
        if drift[side]["decode"] is None or abs(drift[side]["decode"]) > mac_beside.DRIFT_PCT:
            raise Refused("drift", f"the {'pinned' if side == 'old' else 'new'} version itself gave "
                                   f"{', '.join(format(launch['decode'] or 0, '.1f') for launch in its)} tok/s in its launches")
    return was_rows, now_rows, differences, drift


def pair(row, out, old, new, runtime):
    """The entry of a pair that counts, or Refused."""
    launches = [(side, folder_of(out, n), launch_of(row, folder_of(out, n))) for n, side in enumerate(BLOCKS)]
    for n, (side, folder, _) in enumerate(launches, 1):
        wrong = other_versions(folder, old if side == "old" else new)
        if wrong:
            raise Refused("other-stamp", f"block {n} ({side}) names {wrong}")
    was_rows, now_rows, differences, drift = judge(launches, old, new, runtime, row.runs)
    was, now = mac_beside.numbers(was_rows), mac_beside.numbers(now_rows)
    return {"counts": True, "pinned": old["engines"][runtime], "order": list(BLOCKS),
            "launches": [{"side": side, "folder": str(folder.relative_to(out)), "started": rows[0]["timestamp"],
                          "ids": [r.get("id") for r in rows], **mac_beside.numbers(rows)} for side, folder, rows in launches],
            "old": was, "new": now, "changePct": {name: mac_beside.pct(was[name], now[name]) for name in mac_beside.NUMBERS},
            "driftPct": drift, "differences": differences}


def close(out, old, new, rows, left=None):
    """Every row's word into beside_pairs.json and BESIDE.txt. How many count."""
    runtime, notes = pair_of(old, new)
    tag, counted = new["beside"].split("=", 1)[1], 0
    apps = {side: {key: app.get(key) for key in ("number", "commit", "code", "xcode", "sdk", "engines", "stamps", "beside", "binaries", "mlx_commits", "program_sha256")}
            for side, app in (("old", old), ("new", new))}
    for note in notes:
        mac_beside.tell(out, f"NOTE {runtime} beside={tag}: {note}")
    for name, why in (left or {}).items():
        mac_beside.tell(out, f"LEFT OUT {name} beside={tag}: {why}")
    for row in rows:
        args = SimpleNamespace(out=out, runtime=row.arm, model=row.model, task=row.task, slug=row.slug, tag=tag)
        try:
            entry = pair(row, out, old, new, runtime)
        except (Refused, Ended) as exc:
            mac_beside.refuse(args, *(exc.args if len(exc.args) == 2 else ("launch-failed", str(exc))))
            continue
        entry["differences"] = notes + entry["differences"]
        mac_beside.keep(out, mac_beside.pair_entry(args, platform="ios", programs=apps, **entry))
        counted += 1
        was, now, drift = entry["old"], entry["new"], entry["driftPct"]
        for text in entry["differences"]:
            mac_beside.tell(out, f"NOTE {row.name} beside={tag}: {text}")
        mac_beside.tell(out, f"PAIR {mac_beside.name_of(args)}: decode {was['decode']:.1f} -> {now['decode']:.1f} tok/s "
                             f"({entry['changePct']['decode']:+.1f} %; between a version's own launches: {drift['old']['decode']:+.1f} % "
                             f"and {drift['new']['decode']:+.1f} %), {' '.join(BLOCKS)}, {was['warmRuns']} and {now['warmRuns']} warm runs")
    return counted


def failure(out, row, tag):
    """What the new release itself failed at, with the identity of a good pinned run but none of its numbers."""
    import beside_failures
    import build_summary
    old = launch_of(row, folder_of(out, 0))
    if gate(old, row.runs) != "OK":
        return None
    def summary(record):
        return build_summary.device_row(str(out / "record.json"), record, {}, campaign=out.name) or {}
    pinned = summary(old[-1])
    if not beside_failures.counts(pinned):
        return None
    for n in (1, 2):
        runs = launch_of(row, folder_of(out, n))
        if not runs or any(r.get("engineVersion") != tag for r in runs):
            continue
        why = next((w for r in runs if (w := beside_failures.of_record(summary(r)))), None)
        if gate(runs, row.runs).startswith("DEGENERATE"):
            why = beside_failures.WHAT[beside_failures.TEXT]
        if why:
            return dict(what=why, beside_version=tag, tries="1", backend=row.opts.get("backend", "gpu"),
                        **{k: pinned[k] for k in beside_failures.IDENTITY})


def checked_pairs(entries, items, cells, spec):
    """Match both apps to the short list and account for every capture before admitting a sitting without an anchor."""
    import beside_failures
    records = {r["id"]: (path, r) for path, r in items}
    asked = {(c["arm"], c["model_id"], c["task"]): c for c in cells if c["platform"] == "ios" and not c["anchor"]}
    if not entries or len(records) != len(items):
        raise ValueError("no complete pair")
    for entry in entries:
        old, new = (entry["programs"][side] for side in ("old", "new"))
        engine, _ = pair_of(old, new)
        key = entry["runtime"], entry["model"], entry["task"]
        cell = asked.pop(key, None)
        tag = entry["tag"]
        if not cell or cell["runtime"] != engine or not entry["counts"] or spec != new["beside"] or spec != f"{engine}={tag}":
            raise ValueError(f"the short list and the apps do not claim {key} beside {tag}")
        if new["engines"][engine] != tag or new["stamps"][engine] != tag or old["engines"][engine] != entry["pinned"]:
            raise ValueError(f"the apps do not name the versions of {key}")
        if [a["side"] for a in entry["launches"]] != list(BLOCKS):
            raise ValueError("the launches are not pinned, new, new, pinned")
        launches = []
        for launch in entry["launches"]:
            side = launch["side"]
            app = old if side == "old" else new
            rows = []
            for ident in launch["ids"]:
                path, r = records.pop(ident)
                if (beside_failures.beside_of(dict(source=path)) != ("" if side == "old" else tag)
                        or (r["runtime"], r["model"]["id"], r["task"]) != key or r["device"]["appBuild"] != app["number"]):
                    raise ValueError(f"another app or row in {os.path.basename(path)}")
                rows.append(r)
            if len(rows) != int(cell["opts"].get("runs", RUNS)):
                raise ValueError("incomplete launch")
            launches.append((side, None, rows))
        judge(launches, old, new, engine, len(launches[0][2]))
    if records:
        raise ValueError("records outside the pairs")


def session_name(day, key, engine, tag):
    return f"{day}-dashboard-v1-{key}-beside-{engine}-{tag}-ios"


def named(root, key):
    """The phone's name and model in the job's schedule, as every other session carries them; nothing for a phone that is not in it."""
    try:
        dev = json.loads((root / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8"))["devices"][key]
        return dict(device_display=dev["display"], device_identifier=dev["identifier"])
    except (OSError, ValueError, KeyError):
        return {}


def session(out, said, rows):
    """Publish only complete pairs, by the ids close judged. Stage under compare.json until the last byte is there."""
    engine, tag = said["beside"].split("=")
    key, start = said["phone"], said["blocks"][0]["began"]
    name = session_name(start[:10], key, engine, tag)
    target = out.parent / name
    if target.exists():
        return
    entries = mac_beside.read_json(out / "beside_pairs.json", {})["pairs"]
    pairs = [p for p in entries if p["counts"]]
    refused = {p["slug"] for p in entries if not p["counts"]}
    failures = [f for row in rows if row.slug in refused and (f := failure(out, row, tag))]
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        folder = Path(tmp) / name
        records = folder / "device-jsonl"
        records.mkdir(parents=True)
        for n, side in enumerate(BLOCKS):
            paths = {r["id"]: p for p, r in records_of(folder_of(out, n))}
            for pair in pairs:
                for ident in pair["launches"][n]["ids"]:
                    source = paths[ident]
                    dest = records / (source.name if side == "old" else f"{source.stem}__beside{tag}.json")
                    if dest.exists():
                        raise Ended(f"two records named {dest.name}")
                    shutil.copyfile(source, dest)
        shutil.copyfile(out / "BESIDE.txt", folder / "BESIDE.txt")
        reason = "Every row stands between two launches of the pinned version that agree."
        info = dict(schema="dashboard-job-session.v1", job="dashboard-v1", phase="payload", platform="iphone",
                    device_key=key, **named(out.parents[2], key), campaign=f"results/raw/{name}", cells=said["cells"], beside=said["beside"],
                    admitted=True, reason=reason, own_anchor=reason, cells_expected=len(pairs), cells_with_records=len(pairs),
                    started=start.replace("T", " "), ended=stamp().replace("T", " "), verdict="COMPLETED", runner_exit=0)
        if failures:
            info["beside_failures"] = failures
        iphone_app.Shelf.write(folder / "beside_pairs.json", dict(schema=1, pairs=pairs))
        iphone_app.Shelf.write(folder / "SESSION.json", info)
        folder.rename(target)


# ---------------------------------------------------------------- the sitting

@contextlib.contextmanager
def stoppable():
    """A stop signal ends what runs, once. What it yields is called before the way back, which no signal ends."""
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

    def deaf():
        for one in signals:
            signal.signal(one, signal.SIG_IGN)

    def stop(number, _frame):
        deaf()
        raise Stopped(f"signal {number}")
    before = {one: signal.signal(one, stop) for one in signals}
    try:
        yield deaf
    finally:
        for one, was in before.items():
            signal.signal(one, was)


def blocks(out, said, old, new, rows, runtime, shelf, args, until, sleep=time.sleep):
    """The four blocks. Ended when one of them leaves the pairs without a chance; the way back is the caller's."""
    home = is_home(shelf, old)
    rows_file = out / "rows.cells"
    rows_file.write_text("".join(row.line + "\n" for row in rows), encoding="utf-8")
    for n, side in enumerate(BLOCKS):
        app = old if side == "old" else new
        entry = {"side": side, "app": app["number"], "began": stamp()}
        if not n and entry["began"][:10] != os.environ.get("BENCH_BESIDE_DAY", entry["began"][:10]):
            raise Ended("the day of the planned post has passed")
        said["blocks"].append(entry)
        note(out, said)
        if time.time() + rest_s(rows, n, home, wait=0) > until:
            raise Ended(f"block {n + 1} of 4 and what follows would not end by {time.strftime('%H:%M', time.localtime(until))}")
        end = until - BACK_S        # nothing on the phone but the way back uses the time after it
        with iphone_app.by(end):
            there = iphone_app.put(shelf, args.device, app["number"], args.app_id, f"beside {new['beside']}")
            entry["installed"] = stamp()
            if there["number"] != app["number"]:
                raise Ended(f"the phone has the app {there['number']}")
            if not swap_at(n, home):
                iphone_app.launch(args.device, args.app_id)
            for row in warm_rows(rows):
                iphone_app.launch(args.device, args.app_id, row.warm_up())
            sleep(iphone_app.seconds(rows[0].cooldown))      # the runner rests before every row but its first
        entry["measured"] = stamp()
        later = rest_s(rows, n + 1, home) if n < 3 else BACK_S
        entry["exit"] = args.runner(args.root, rows_file, f"{args.campaign}/blocks/{n + 1}-{side}", args.device, args.app_id,
                                    until - later, end)
        entry["ended"] = stamp()
        note(out, said)
        lost = folder_of(out, n) / "DEVICE_LOST.txt"
        if entry["exit"] or lost.exists():
            words = lost.read_text(encoding="utf-8").strip() if lost.exists() else f"the runner ended with {entry['exit']}"
            raise Ended(f"block {n + 1} of 4: {words}")
        wrong = other_versions(folder_of(out, n), app)
        if wrong:
            raise Ended(f"block {n + 1} of 4 names {wrong}")


def stamp():
    return datetime.datetime.now().isoformat(timespec="seconds")


def is_home(shelf, old):
    return (shelf.weekly() or {}).get("number") == old["number"]


def note(out, said):
    with atomic_write(out / "compare.json", "w") as stream:
        json.dump(said, stream, indent=1)
        stream.write("\n")


def sit(args, sleep=time.sleep):
    """One sitting -> the exit code. The phone is held by the caller, and nobody else uses it."""
    until = clock(args.until)
    with iphone_app.by(until):
        return sitting(args, iphone_app.Shelf(args.phone, args.root), until, sleep)


def sitting(args, shelf, until, sleep):
    """sit() while every call to the phone ends by UNTIL."""
    try:
        why = iphone_app.settle(shelf, args.device, args.app_id)
        if why:
            log(f"nothing is begun: {why}")
            return LOST
        out = args.root / "results/raw" / args.campaign
        if out.exists():
            raise Refused("campaign-taken", f"{out} belongs to another run")
        old, new, runtime, rows = chosen(args, shelf)
        rows, left = on_the_phone(rows, args.cells, {"udid": args.device, "app": args.app_id}, os.environ.get("BENCH_EXTRA_CATALOG"))
        fit = fitting(rows, until - time.time(), is_home(shelf, old))
        left.update({row.name: "no time for its four launches" for row in rows if row not in fit})
        if not fit:
            log(f"nothing is begun: no row fits before {args.until}: {left}")
            return WAITS
    except (Refused, Ended, iphone_app.Phone, build_ios_apps.Stop) as exc:
        log(f"nothing is begun: {': '.join(map(str, exc.args))}")
        return WAITS
    said = {"schema": 1, "kind": KIND, "beside": new["beside"], "old": old["number"], "new": new["number"],
            "phone": args.phone, "cells": os.path.relpath(args.cells, args.root), "until": args.until, "rows": [row.line for row in fit], "blocks": []}
    out.mkdir(parents=True)
    code, untold = 0, ""

    def fault(exc):
        words = f"{type(exc).__name__}: {' '.join(str(exc).split())}"[:200]
        said.setdefault("fault", words)
        log(words)
        note(out, said)
        return LOST if code == LOST else FAULT

    with stoppable() as deaf:
        try:
            with iphone_app.away(shelf, args.device, args.app_id, before=deaf) as way:
                try:
                    note(out, said)
                    log(f"{new['beside']} beside {old['engines'][runtime]}: {len(fit)} rows, " + ", ".join(row.name for row in fit))
                    blocks(out, said, old, new, fit, runtime, shelf, args, until, sleep)
                except (Ended, iphone_app.Phone) as exc:
                    said["ended"], code = str(exc), 1
                    log(f"the sitting ends here: {exc}")
                except Exception as exc:
                    code = fault(exc)
        except Stopped as exc:
            said["ended"], code = str(exc), 1
            log(f"stopped by {exc}")
        except Exception as exc:
            if not isinstance(exc, iphone_app.Phone):
                fault(exc)
            said["back"], code = str(exc), LOST
            log(str(exc))
        else:
            untold = way.get("untold", "")
    if shelf.open() is not None:
        code = LOST
    said["week_app_back"] = stamp() if code != LOST else None
    if untold:
        said["untold"], code = untold, code or 1
    try:
        note(out, said)
        if code != LOST and time.time() < until:
            iphone_app.drop_old_caches(shelf, args.device, args.app_id)
    except Exception as exc:
        code = fault(exc)
    try:
        counted = close(out, old, new, fit, left)
        if counted:
            session(out, said, fit)
    except Exception as exc:
        return fault(exc)
    log(f"{counted} of {len(fit)} rows have their pair")
    if code or counted != len(fit):
        return code or 1
    if getattr(args, "wanted", None) is None:
        return 0
    try:
        have, _ = pairs_of(args.root, old["number"], new["number"])
        return 1 if missing_rows(args.cells, runtime, have, args.wanted) else 0
    except Exception as exc:
        return fault(exc)


def clock(text):
    """The HH:MM that lies nearest as epoch seconds: one that passed less than half a day ago has passed."""
    now = datetime.datetime.now()
    hour, minute = map(int, text.split(":"))
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    days = 1 if now - at > datetime.timedelta(hours=12) else -1 if at - now > datetime.timedelta(hours=12) else 0
    return (at + datetime.timedelta(days=days)).timestamp()


def missing_rows(cells, runtime, have, wanted):
    """The next morning starts with the rows that earlier mornings had the least time for."""
    def count(row):
        return have.get(row.slug, 0)
    return sorted((r for r in rows_of(cells, runtime) if wanted is None or count(r) < wanted), key=count)


def chosen(args, shelf):
    number = args.old or (shelf.weekly() or {}).get("number")
    if not number:
        raise Refused("no-number", "the week's app has no number: name the pinned app with --old")
    old, new = (build_ios_apps.app_of(n, args.root)[1] for n in (number, args.new))
    runtime, _ = pair_of(old, new)
    have, _ = pairs_of(args.root, old["number"], new["number"])
    return old, new, runtime, missing_rows(args.cells, runtime, have, getattr(args, "wanted", None))


def plan(args):
    shelf = iphone_app.Shelf(args.phone, args.root)
    old, new, runtime, rows = chosen(args, shelf)
    home, seconds = is_home(shelf, old), clock(args.until) - time.time()
    fit = fitting(rows, seconds, home)
    print(f"{runtime} {old['engines'][runtime]} ({old['number']}) and {new['engines'][runtime]} ({new['number']}), blocks {' '.join(BLOCKS)}, "
          f"{sum(swap_at(n, home) for n in range(4)) + (not home)} installs")
    for row in rows:
        print(f"  {'runs     ' if row in fit else 'no time  '} {row.name}: {4 * row.seconds / 60:.0f} min")
    print(f"at most {rest_s(fit, 0, home) / 60:.0f} min with every wait at its longest, {seconds / 60:.0f} min until {args.until}")
    return 0


def close_again(args):
    out = args.root / "results/raw" / args.campaign
    said = json.loads((out / "compare.json").read_text(encoding="utf-8"))
    old, new = (build_ios_apps.app_of(said[side], args.root)[1] for side in ("old", "new"))
    rows = [Row(line) for line in said["rows"]]
    counted = close(out, old, new, rows)
    if counted and said.get("phone"):
        session(out, said, rows)
    print(f"{counted} of {len(rows)} rows have their pair")
    return 0 if counted == len(rows) else 1


# ---------------------------------------------------------------- in the weekly job

def pairs_of(root, old, new):
    """({slug: pairs that count}, sittings) of these two apps so far."""
    return pair_history(root, old, new)[:2]


def pair_history(root, old, new):
    """The counts, all sittings for the order of the apps, and consecutive sittings without a counting pair."""
    have, sittings, empty = {}, 0, 0
    for path in sorted(Path(root).glob("results/raw/*-iphone-beside-*/compare.json")):
        said = mac_beside.read_json(path, {})
        if (said.get("kind"), said.get("old"), said.get("new")) != (KIND, old, new):
            continue
        sittings += 1
        empty += 1
        pairs = mac_beside.read_json(path.with_name("beside_pairs.json"), {}).get("pairs", [])
        if said.get("phone"):
            # A stop after close but before session leaves an attempt without publishable pairs.
            if not said.get("blocks"):
                continue
            engine, tag = said["beside"].split("=", 1)
            name = session_name(said["blocks"][0]["began"][:10], said["phone"], engine, tag)
            folder = path.parent.parent / name
            if mac_beside.read_json(folder / "SESSION.json", {}).get("admitted") is not True:
                continue
            ready = mac_beside.read_json(folder / "beside_pairs.json", {}).get("pairs", [])
            pairs = [p for p in pairs if p in ready]
        for entry in pairs:
            have[entry["slug"]] = have.get(entry["slug"], 0) + bool(entry.get("counts"))
            if entry.get("counts"):
                empty = 0
    return have, sittings, empty


def alternatives(root, old):
    """Apps on the shelf that can run beside OLD, oldest first."""
    for line in build_ios_apps.table(build_ios_apps.apps_folder(root)):
        try:
            new = build_ios_apps.app_of(line["number"], root)[1]
            pair_of(old, new)
            yield new
        except (Refused, build_ios_apps.Stop):
            continue            # the week's app itself, one of another week, one that is gone


def due(root, shelf, cells, wanted, gone=None):
    """[(number, runtime, rows)]: the newest app of each engine beside the week's app, with the rows that lack a pair, the one
    with the fewest sittings first. After twice the wanted number in a row without a pair, an app goes into `gone`."""
    weekly, newest = shelf.weekly() or {}, {}
    if not weekly.get("number"):
        return []
    old = build_ios_apps.app_of(weekly["number"], root)[1]
    for new in alternatives(root, old):
        newest[new["beside"].split("=")[0]] = new["number"]
    out = []
    for runtime, number in newest.items():
        have, sittings, empty = pair_history(root, weekly["number"], number)
        rows = missing_rows(cells, runtime, have, wanted)
        if rows and empty < 2 * wanted:
            out.append((sittings, number, runtime, rows))
        elif rows and gone is not None:
            gone.append((weekly["number"], number, runtime, empty, len(rows)))
    return [entry[1:] for entry in sorted(out, key=lambda e: e[:2])]


def left_out(shelf, gone):
    """In words, once for each: the apps that do not run again although rows of theirs lack pairs."""
    path = shelf.path.with_suffix(".left")
    told = shelf.read(path) or {}
    new = [g for g in gone if f"{g[1]} beside {g[0]}" not in told]
    if new:
        shelf.write(path, {**told, **{f"{number} beside {old}": stamp() for old, number, *_ in new}})
    return "; ".join(f"{number} ({runtime}) does not run beside {old} again: {sittings} runs in a row without a pair, and {rows} of its rows still lack pairs, "
                     f"by a person: read BESIDE.txt in results/raw/*-iphone-beside-{runtime}-*" for old, number, runtime, sittings, rows in new)


def waits(root, dev, key):
    """Whether an app is due on this phone."""
    said, root = dev["beside"], Path(root)
    return bool(due(root, iphone_app.Shelf(key, root), root / said["cells"], said["sittings"]))


def week_order(dev, key, parts, begins, may_wait, root=ROOT):
    """`parts`, what is left of an iPhone's week in its order, with the shortest where it serves another version. The phone makes one
    part a morning, and only a short one leaves the time for another version behind it (morning). While one waits, that part goes
    first: the version is measured the next morning. While none waits, it goes last, so that a version that comes later in the week still
    finds it, unless may_wait(part) is False. `begins`: when the phone's firing starts, "HH:MM"."""
    said, root = dev["beside"], Path(root)
    cells = root / said["cells"]
    waiting = [rows for _, _, rows in due(root, iphone_app.Shelf(key, root), cells, said["sittings"])]
    (hour, minute), (until_h, until_m) = (map(int, text.split(":")) for text in (begins, said["until"]))
    room = 60 * ((60 * (until_h - hour) + until_m - minute) % 1440)
    short = [p for p in parts if any(enough(rows, room - 3600 * p["expected_hours"])
                                     for rows in waiting or [rows_of(cells, runtime) for runtime in ENGINES])]
    if not short:
        return parts
    one = min(short, key=lambda p: p["expected_hours"])
    others = [p for p in parts if p is not one]
    return [one, *others] if waiting else [*others, one] if may_wait(one) else parts


def idle(shelf, number, begun, mornings):
    """'' or, once, that an app that is due did not begin on any of the last mornings, and there were at least so many of them.
    A run that begins ends the count. The number on the shelf is below 0 from that word on, so that it is not said again."""
    path = shelf.path.with_suffix(".left")
    told, name = shelf.read(path) or {}, f"{number} did not begin"
    was = told.get(name, 0)
    n = 0 if begun else was - 1 if was < 0 else was + 1
    call = n >= mornings
    if n != was:
        shelf.write(path, {**told, name: -n if call else n})
    return f"; for {n} mornings in a row, by a person: read the phone's log of the day in logs/dashboard-job" if call else ""


def morning(job, schedule, key, now=None, args=None):
    """After the iPhone's list of the day, with the phone given back: one sitting of what is due, if at least two of its rows
    (or its only one) fit before `until`. In words what came of it, None when nothing was to do. It changes nothing for the
    day's list, whose results are complete before it begins. `job`: scripts/dashboard_job.py."""
    dev = schedule["devices"][key]
    said, root = dev.get("beside"), Path(job.ROOT)
    if dev.get("platform") != "iphone" or not said:
        return None
    now, shelf, cells, gone = now or time.time(), iphone_app.Shelf(key, root), root / said["cells"], []
    waiting = due(root, shelf, cells, said["sittings"], gone)
    args = args or SimpleNamespace(dry_run=False)
    planned = []

    def plan_post(folder):
        if job.owe_post(key, args, 0, [folder]) is False:
            raise OSError(f"could not record the post of {folder}")
        planned.append(folder)

    word = pairs_of_the_morning(job, schedule, key, root, cells, waiting, now, plan_post)
    posts = [folder for folder in planned if (root / folder / "SESSION.json").is_file()]
    if posts:
        job.owe_post(key, args, 0, posts)       # again: another post can have written the list anew meanwhile
        job.leave_post(key, dev, args, 0, posts)
        job.after_phone()
    return "; ".join(filter(None, (word, left_out(shelf, gone)))) or None


def pairs_of_the_morning(job, schedule, key, root, cells, waiting, now, plan_post):
    dev = schedule["devices"][key]
    said = dev["beside"]
    until = clock(said["until"])
    left = until - now
    pick = next((entry for entry in waiting if enough(entry[2], left)), None)
    if not waiting:
        return None
    shelf = iphone_app.Shelf(key, root)
    if not pick:
        return (f"another version waits for a morning with more time ({', '.join(n for n, _, _ in waiting)}; {left / 60:.0f} min until {said['until']})"
                + idle(shelf, waiting[0][0], False, WEEK))

    def measure(hold):
        version = build_ios_apps.app_of(pick[0], root)[1]["beside"].split("=", 1)[1]
        day = time.strftime("%F", time.localtime(now))
        name = f"{day}-iphone-beside-{pick[1]}-{version}-{key}"
        folder = "results/raw/" + session_name(day, key, pick[1], version)
        if (root / folder).exists():
            return None
        env = {**os.environ, **job.device_env(dev), **job.phone_gate_env(dev, SimpleNamespace(dry_run=False)), "BENCH_BESIDE_UNTIL": str(until),
               "BENCH_BESIDE_DAY": day}
        plan_post(folder)       # owed before the first record: a stop behind the last one leaves it to the next firing
        code = job.run_on_phone(hold, [sys.executable, str(Path(__file__).resolve()), "sit", "--new", pick[0], "--cells", str(cells), "--until", said["until"],
                                       "--wanted", str(said["sittings"]), "--device", dev["udid"], "--app-id", dev["app"],
                                       "--phone", key, "--root", str(root), "--campaign", name],
                                env=env, timeout=max(0, until - time.time()) + BACK_S)
        if shelf.open() is not None:        # ended by force on its way back, or the phone took too long
            code = LOST
        word = {0: "every row has its pair", 1: "not every row has its pair", WAITS: "nothing was begun",
                LOST: "THE WEEK'S APP IS NOT ON THE PHONE. The next run brings it back first; sooner, with the cable in and the phone "
                      f"unlocked, by a person: python3 scripts/iphone_app.py back --phone {key}"}
        if code == FAULT:
            fault = mac_beside.read_json(root / "results/raw" / name / "compare.json", {}).get("fault", "see log")
            word[FAULT] = f"ended by a fault of the program ({fault}), by a person: less logs/dashboard-job/{day}-auto.log logs/dashboard-job/{day}-{key}.log"
        # a run that began has its folder, whatever the program gave back; one that broke before it has not begun
        begun = code == LOST or (root / "results/raw" / name).exists()
        return f"{name}: {word.get(code, f'ended with {code}')}" + idle(shelf, pick[0], begun, TWICE)

    # A refused hold costs a minute. A hold lost during measurement ends the sitting.
    why = "too little time left for the pair"
    while enough(pick[2], until - time.time()):
        if job.device_lock(key):
            why = "a sitting is running on the phone"
        else:
            hold = None
            try:
                hold = job.hold_acquire(schedule, dev, until=datetime.datetime.fromtimestamp(until))
                if hold is None:
                    why = "the phone cannot be held on this computer: no app is changed on it"
                    break
                if not enough(pick[2], until - time.time()):
                    why = "too little time left for the pair"
                    break
                return measure(hold)
            except (job.Busy, job.NotReady) as exc:
                if hold is not None:
                    return str(exc)
                why = str(exc)
            finally:
                try:
                    job.hold_release(hold)
                finally:
                    job._unlock(f".job.lock.{key}")
        if not enough(pick[2], until - time.time() - 60):
            break
        time.sleep(60)
    return why + idle(shelf, pick[0], False, TWICE)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("plan", "sit", "close"))
    parser.add_argument("--new")
    parser.add_argument("--old")
    parser.add_argument("--wanted", type=int, help="pairs per row wanted by the weekly job")
    parser.add_argument("--cells", type=Path)
    parser.add_argument("--until", help="HH:MM: the week's app is back by then")
    parser.add_argument("--device")
    parser.add_argument("--campaign")
    parser.add_argument("--phone", default="iphone18pro", help="the phone's key in ops/dashboard-v1/schedule.json")
    parser.add_argument("--app-id", default=iphone_app.APP)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--swap-wait", type=int, default=iphone_app.SWAP_WAIT_S, metavar="S",
                        help="how long an install may wait for a measurement of this computer (0 when none runs)")
    args = parser.parse_args(argv)
    needs = {"plan": ("new", "cells", "until"), "sit": ("new", "cells", "until", "device", "campaign"), "close": ("campaign",)}[args.command]
    missing = [name for name in needs if not getattr(args, name)]
    if missing:
        parser.error(f"{args.command} needs --{' --'.join(missing)}")
    args.root, args.runner, iphone_app.SWAP_WAIT_S = args.root.resolve(), runner, args.swap_wait
    try:
        return {"plan": plan, "sit": sit, "close": close_again}[args.command](args)
    except (Refused, build_ios_apps.Stop, ValueError) as exc:
        log(": ".join(map(str, exc.args)))
        return WAITS


if __name__ == "__main__":
    sys.exit(main())
