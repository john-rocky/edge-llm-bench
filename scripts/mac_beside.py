#!/usr/bin/env python3
"""A runtime's new release beside the pinned one on the Mac, in the same session: the pair behind a beside=<tag> line of
litert-lm, llama.cpp or mlx-swift (docs/dashboard-cells-v1.md, "Two Mac programs in one session").

One yardstick holds one version of each runtime, so the other version is a second program in .build/beside/: a published
one for LiteRT-LM (`./bench setup mac --beside <tag>`), one that was built here from the pinned program's own commit
(scripts/build_mac_beside.py) for MLX, which is compiled into the program, and for llama.cpp the one built here when there
is one, else a published one. bench_matrix_mac.sh runs the
pinned line as always and then, for the beside line right after it, the second program twice and the pinned one once more:
old new new old. LiteRT-LM's GPU lines with a long prompt go on with old new (`turns`). This script decides before the launches
whether the two programs can be compared at all, and after them whether the pair counts:

  mac_beside.py fetch  --out DIR TAG [TAG ...]    # get the second programs that are not here yet
  mac_beside.py turns  --out DIR --runtime R --tag T --model M --task K --backend B   # the launches after the pinned line's
  mac_beside.py plan   --out DIR --runtime R --tag T --model M --task K --runs N --slug S --program P --pins F
  mac_beside.py refuse --out DIR --runtime R --tag T --model M --task K --why WORD --text TEXT
  mac_beside.py close  --out DIR ... (as plan)

What it leaves in the campaign folder DIR:

  <capture>_beside<tag>.jsonl   the new release's records. The file appears whole, and only for a pair that counts.
  beside/                       everything else: the pinned program's later launches, the launches of a refused pair, the
                                versions file the second program ran with. No reader of the campaigns looks in here, so
                                nothing in it can become a number of the pinned line.
  beside_pairs.json             per pair: every launch in its order with its numbers, both programs, what differs.
  BESIDE.txt                    one line per pair (PAIR or REFUSED, with the reason) and the differences (NOTE).

A refused pair changes nothing for the pinned line, whose capture was complete before the pair began.
Exit 0: go on; 75: refused, with its line in BESIDE.txt.
"""
import argparse
import datetime
import itertools
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys

from bench_common import atomic_write
import bench_setup
import mac_build
import mac_program
import run_flags

ROOT = Path(__file__).resolve().parents[1]
REFUSED = 75
LEGS = (("new", "new1"), ("new", "new2"), ("old", "old2"))  # what follows the pinned capture, in this order
MORE = (("old", "old3"), ("new", "new3"))                   # and then, where two launches a side say too little (turns)
LONG_PROMPT = 1024
RUNTIMES = ("litert-lm", "llama.cpp", "mlx-swift")
LABEL = {"litert-lm": "LiteRT-LM", "llama.cpp": "llama.cpp", "mlx-swift": "MLX Swift", "mlx-swift-lm": "mlx-swift-lm",
         "swift_wrapper": "LiteRT-LM's Swift package", "xcode": "Xcode", "sdk": "macOS SDK", "flavor": "build flavor"}
DRIFT_PCT = 5.0    # the launches of one release may differ by the bar cell_gate.py has for one launch's runs
PROMPT_PCT = 10.0  # a chat template that moved with the runtime changes the prompt by a few tokens, not by a tenth
FETCH_TRIES = 2    # the same cause twice, then pause before trying that archive again
FETCH_PAUSE = datetime.timedelta(days=7)
FETCH_SECONDS = 300
FAILED_PAIRS = 2   # after so many pairs that a launch of the new release ended, and none that counted, its program starts no more
OWN = "python3 scripts/build_mac_beside.py"  # builds the second program here, never within a session


class Refused(Exception):
    """(word, text): why this pair does not count; and "new", when a launch of the new release did not end well."""


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def slug_of(tag):
    return tag.replace(".", "_")


# ---------------------------------------------------------------- the two programs

def output_of(program, *args):
    try:
        ran = subprocess.run([str(program), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, text=True, errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return ran.stdout if ran.returncode == 0 else ""


def mlx_swift(folder, revision, root):
    """The mlx-swift version a program was built with: its Package.resolved, else this checkout's pin when the program
    has the pinned mlx-swift-lm. None when nothing says it."""
    resolved = read_json(folder / "Package.resolved", {})
    for pin in resolved.get("pins", []):
        if pin.get("identity") == "mlx-swift":
            return pin.get("state", {}).get("version")
    try:
        mac = mac_program.read_json(Path(root) / "environment.lock.json")["arms"]["mlx-swift-lm"]["mac"]
        return mac.get("mlx_swift") if revision and mac["revision"] == revision else None
    except (OSError, ValueError, KeyError):
        return None


def facts(program, pins_file, root=ROOT):
    """What a program is made of, from the files beside it and its own answers. A value nobody says is None."""
    folder = Path(program).parent
    pins = read_json(pins_file, {}) if pins_file else {}
    version = lambda engine: (pins.get(engine) or {}).get("version")
    said = dict(re.findall(r"(flavor|harness)=(\S+)", output_of(program, "version")))
    xcode, sdk = mac_build.compiler(folder)
    bundle, built = read_json(folder / "BUNDLE.json", {}), mac_build.read(program)
    lm = built.get("mlx-swift-lm") or version("mlx-swift")
    return {"litert-lm": version("litert-lm"), "llama.cpp": version("llama.cpp"),
            "mlx-swift": mlx_swift(folder, lm, root), "mlx-swift-lm": lm,
            "swift_wrapper": (pins.get("litert-lm") or {}).get("swift_wrapper") or version("litert-lm"),
            "xcode": xcode or (bundle.get("xcode") or {}).get("build"),
            "sdk": sdk, "harness": said.get("harness"), "flavor": said.get("flavor"),
            "bench_commit": bundle.get("bench_commit") or built.get("commit"),
            **{name: built.get(name) for name in ("recipe", "code", "program_sha256")}}


def model_entry(program, runtime, model):
    """The program's own catalog entry of the model, or None."""
    try:
        return next(m for m in json.loads(output_of(program, "list", "--json"))["models"].get(runtime, [])
                    if m["id"] == model)
    except (ValueError, KeyError, StopIteration, AttributeError):
        return None


def said(value):
    return "unknown" if value is None else value[:9] if re.fullmatch("[0-9a-f]{40}", value) else value


def compare_programs(runtime, tag, old, new):
    """The differences besides the runtime, as sentences; Refused when the runtime would not be the one that matters."""
    was, now = old[runtime], new[runtime]
    if now != tag:
        raise Refused("other-version", f"the second program has {LABEL[runtime]} {said(now)}")
    if was is None:
        raise Refused("pinned-version-unknown", f"nothing says which {LABEL[runtime]} the pinned program has")
    if was == now:
        raise Refused("same-version", f"both programs have {LABEL[runtime]} {now}")
    if None in (old["harness"], new["harness"]) or old["harness"] != new["harness"]:
        raise Refused("other-protocol", f"measurement code {said(old['harness'])} and {said(new['harness'])}")
    if "spm-lite" in (old["flavor"], new["flavor"]):
        raise Refused("other-flavor", "a SwiftPM build leaves runtimes out")
    built = [key for key in ("xcode", "sdk") if old[key] != new[key] or old[key] is None]
    # LiteRT-LM and llama.cpp come as their projects' release binaries; MLX is compiled into each program
    compiled = runtime == "mlx-swift"
    if compiled and built:
        raise Refused("other-compiler", "MLX is compiled with the program, and " + ", ".join(
            f"{LABEL[key]} is {said(old[key])} and {said(new[key])}" for key in built))
    if compiled or new["code"] is not None:  # a second program that was built here: from the pinned one's code, or not at all
        if None in (old["code"], new["code"]):
            raise Refused("code-unknown", f"the {'pinned' if old['code'] is None else 'second'} program does not say what "
                                          f"it was built from: run {mac_build.RECIPE}")
        differs = mac_build.differs(old, new)
        if differs:
            raise Refused("other-code", f"{'MLX is compiled with the benchmark, and the' if compiled else 'the'} two programs "
                                        f"differ in {', '.join(differs)}: run {OWN} {tag}")
    own = {"litert-lm": ("swift_wrapper",), "mlx-swift": ("mlx-swift-lm",)}.get(runtime, ())
    notes = [f"{LABEL[key]} moves with it: {said(old[key])} -> {said(new[key])}" for key in own if old[key] != new[key]]
    unused = [f"{LABEL[key]} {said(old[key])} -> {said(new[key])}" for key in RUNTIMES
              if key != runtime and old[key] != new[key]]
    if unused:
        notes.append("the second program also has another " + ", ".join(unused) + ", which this line does not run")
    notes += [f"built with another {LABEL[key]}: {said(old[key])} -> {said(new[key])}" for key in (*built, "flavor")
              if old[key] != new[key]]
    return notes


def own_program(runtime, tag, root=ROOT, pinned=None):
    """The program with this release that was built on this Mac: the newest one that fits the pinned program, else the newest
    one, whose differences the caller then says."""
    if not mac_program.registered(tag, root):
        raise Refused("not-registered", f"ops/beside-pins.json names no Mac program with {LABEL[runtime]} {tag}: run "
                                        f"{OWN} {tag} --register")
    builds = mac_program.own_builds(tag, root)
    if not builds:
        raise Refused("not-built", f"no Mac program with {LABEL[runtime]} {tag} was built here: run {OWN} {tag}")
    said = mac_build.read(pinned) if pinned else {}
    folder = next((f for f, its in builds if said and not mac_build.differs(its, said)), builds[0][0])
    broken = bench_setup.damaged(folder, mac_build.FILES)
    if broken:
        raise Refused("damaged", f"{broken} in {folder} is not as it was built: delete that folder, then run {OWN} {tag}")
    if mac_program.versions(folder / "engine-pins.json").get(runtime) != tag:  # its records take their version from there
        raise Refused("other-stamp", f"the records of the program in {folder} would not name {LABEL[runtime]} {tag}: run {OWN} {tag}")
    return folder / "yardstick", None


def second_program(runtime, tag, root=ROOT, pinned=None):
    """(the second program, the release it was published in or None): for MLX the one built here; for llama.cpp the one built
    here when the pinned program was built here too, so that both are of one kind; else `./bench setup mac --beside <tag>`,
    whole as published."""
    # The weekly command has already checked and unpacked the archive of the public index. This checkout may
    # not know it yet, and a local build of llama.cpp would be a different program.
    if named := os.environ.get("BENCH_MAC_LOOK"):
        folder, release = json.loads(named)
        return published_program(Path(folder), release, tag)
    ours = runtime in mac_program.OWN_BUILDS and mac_program.registered(tag, root) and mac_program.own_builds(tag, root)
    if runtime == "mlx-swift" or (ours and (pinned is None or mac_build.read(pinned))):
        return own_program(runtime, tag, root, pinned)
    try:
        release, archive = mac_program.beside_archive(runtime, tag, root)
    except (OSError, ValueError, KeyError) as exc:
        if runtime in mac_program.OWN_BUILDS and mac_program.registered(tag, root):
            return own_program(runtime, tag, root, pinned)
        build = f", and none was built here: run {OWN} {tag} --register" if runtime in mac_program.OWN_BUILDS else ""
        raise Refused("not-published", f"{exc}{build}") from exc
    folder = mac_program.beside_root(root) / mac_program.folder_name(archive)
    return published_program(folder, release["tag"], tag)


def published_program(folder, release, tag):
    """Check the files again before using a downloaded program."""
    again = f"{mac_program.SETUP} --beside {tag}"
    if not (folder / "yardstick").is_file():
        raise Refused("not-here", f"run {again}")
    broken = bench_setup.damaged(folder)
    if broken:
        raise Refused("damaged", f"{broken} in {folder} differs from the published archive: delete that folder, then "
                                 f"run {again}")
    return folder / "yardstick", release


def look(args, root=ROOT):
    """Everything known before a launch: (second program, facts of both, differences)."""
    program, release = second_program(args.runtime, args.tag, root, args.program)
    old = facts(args.program, args.pins, root)
    new = facts(program, program.parent / "engine-pins.json", root)
    new["release"] = release
    differences = compare_programs(args.runtime, args.tag, old, new)
    if new["code"] is not None and mac_program.registered(args.tag, root).get("program_sha256") != new["program_sha256"]:
        differences.append(f"another build than the one ops/beside-pins.json names, from {said(new['bench_commit'])}")
    ours, theirs = (model_entry(p, args.runtime, args.model) for p in (args.program, program))
    if theirs is None:
        raise Refused("model-unknown", "the second program does not list this model")
    if ours is None or ours.get("hfRepoId") != theirs.get("hfRepoId"):
        raise Refused("other-model", f"the two programs take this model from {(ours or {}).get('hfRepoId')} and "
                                     f"{theirs.get('hfRepoId')}")
    return program, old, new, differences  # which file of it ran, the records say (SAME)


# ---------------------------------------------------------------- the launches

def turns(runtime, task, backend=""):
    """(side, leg) of every launch after the pinned line's own, in their order. On the GPU (a line without backend= runs there)
    LiteRT-LM reads a long prompt at a speed that moves from launch to launch: with two launches a side a slower release shows
    from about 25 % on, with three from about 6 %. Its reply speed and llama.cpp's gain nothing from the third; for LiteRT-LM on
    the CPU and for MLX Swift it is not counted yet."""
    counts = re.match(r"native-benchmark-(\d+)x", task)
    long_prompt = int(counts[1]) >= LONG_PROMPT if counts else task.startswith("long-context-")
    return LEGS + MORE if runtime == "litert-lm" and backend != "cpu" and long_prompt else LEGS


def legs(args):
    """{leg: its file} below beside/."""
    return {leg: args.out / "beside" / f"{args.slug}_beside{slug_of(args.tag)}.{leg}.jsonl"
            for _, leg in turns(args.runtime, args.task, args.backend)}


def capture(out, slug, tag):
    return out / f"{slug}_beside{slug_of(tag)}.jsonl"


def set_aside(path):
    """An earlier attempt's file stays, under a name no launch writes to."""
    if path.exists():
        n = next(n for n in range(1, 1000) if not path.with_name(f"{path.name}.stopped{n}").exists())
        path.rename(path.with_name(f"{path.name}.stopped{n}"))


def records(path):
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]
    except (OSError, ValueError) as exc:
        raise Refused("launch-failed", f"{path.name}: {type(exc).__name__}") from exc


def gate(path, runs):
    """cell_gate.py's word on the newest launch of a file: OK, or what is wrong with it."""
    ran = subprocess.run([sys.executable, str(ROOT / "scripts" / "cell_gate.py"), "--runs", str(runs), "--jsonl",
                          str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return ran.stdout.strip() or f"exit {ran.returncode}"


def median(rows, key, warm=True):
    values = [r["metrics"][key] for r in rows if bool(r["metrics"].get("coldRun")) != warm and r["metrics"].get(key)]
    return statistics.median(values) if values else None


NUMBERS = {"decode": "decodeTokensPerSecond", "prefill": "promptTokensPerSecond", "ttftMS": "firstTokenLatencyMS",
           "peakMemoryMB": "memoryPeakTotalMB"}


def numbers(rows):
    return {**{name: median(rows, key) for name, key in NUMBERS.items()},
            "warmRuns": sum(not r["metrics"].get("coldRun") for r in rows)}


def pct(was, now):
    return round((now / was - 1) * 100, 1) if was and now is not None else None


def widest(values):
    """The largest change between two launches of one release, the later one against the earlier, in percent. None when a
    launch has no number."""
    changes = [pct(was, now) for was, now in itertools.combinations(values, 2)]
    return None if None in changes else max(changes, key=abs)


def field(record, path):
    for key in path.split("."):
        record = record.get(key) if isinstance(record, dict) else None
    return record


# what both sides' records have to agree on: anything else here would move the number too
SAME = ("runtime", "task", "model.id", "model.hfRepoId", "model.primaryFile", "modelRevision", "parameters.maxTokens",
        "parameters.temperature", "metrics.harnessStamp", "metrics.contextTokensConfigured", "conditions.promptVersion",
        "conditions.thinking", "conditions.instrument", "conditions.mlxPrefillSplit", "conditions.contextTokensAllocated",
        "device.buildConfiguration", "device.systemVersion", "device.modelIdentifier")
# what the records may say differently, for the notes
TOLD = ("model.displayName", "model.quantization", "metrics.memoryAccountingBasis", "metrics.stopReason",
        "metrics.generatedTokenCount", "conditions.flashAttn", "conditions.chatTemplate", "conditions.mlxModelClass")


def values(rows, path):
    return sorted({json.dumps(field(r, path)) for r in rows})


def compare_records(args, old, new, pinned):
    """The differences the records show, as sentences; Refused when the pair cannot count."""
    for side, rows in (("pinned", old), ("second", new)):
        flags = sorted({flag for r in rows for flag in run_flags.flags_of(r) if not run_flags.counts(flag)})
        if flags:
            raise Refused("run-ended", f"a run of the {side} program counts in no number: {', '.join(flags)}",
                          *(["new"] if side == "second" else []))
    for side, rows, want in (("pinned", old, pinned), ("second", new, args.tag)):
        stamps = {r.get("engineVersion") for r in rows}
        if stamps != {want}:
            raise Refused("other-stamp", f"the {side} program's records name {sorted(map(str, stamps))}, not {want}")
    for path in SAME:
        if values(old, path) != values(new, path):
            raise Refused("other-run", f"{path} is {', '.join(values(old, path))} and {', '.join(values(new, path))}")
    prompts = [statistics.median(field(r, "metrics.promptTokenCount") or 0 for r in rows) for rows in (old, new)]
    change = pct(*prompts)
    if change is None or abs(change) > PROMPT_PCT:
        raise Refused("other-prompt", f"the prompt has {prompts[0]:g} and {prompts[1]:g} tokens")
    notes = [f"the prompt has {prompts[0]:g} -> {prompts[1]:g} tokens"] if change else []
    return notes + [f"{path} is {', '.join(values(old, path))} -> {', '.join(values(new, path))}" for path in TOLD
                    if values(old, path) != values(new, path)]


def busy(rows):
    """The other programs that used the CPU when a launch began (mac_host_busy.py); None when its records do not say."""
    found = [field(r, "conditions.busyOthers") for r in rows]
    return None if None in found else sorted({text for texts in found for text in texts})


def other_work(launches):
    """A sentence when other programs ran beside one of the two releases and not beside the other."""
    seen = [(side, busy(rows)) for side, _, rows in launches]
    names = {"old": set(), "new": set()}
    for side, texts in seen:
        names[side] |= {None} if texts is None else {text.rsplit(":", 1)[0] for text in texts}
    if names["old"] == names["new"]:
        return []
    return [f"other programs used the CPU beside the launches ({' '.join(side for side, _ in seen)}): "
            + "; ".join("unknown" if texts is None else ", ".join(texts) or "nothing" for _, texts in seen)]


# ---------------------------------------------------------------- what the campaign keeps

def name_of(args):
    return f"{args.runtime} {args.model} {args.task} beside={args.tag}"


def tell(out, line):
    """A line of BESIDE.txt, once."""
    path = out / "BESIDE.txt"
    have = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if line not in have:
        with path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    print(line, file=sys.stderr)  # stdout is what the runner reads


def keep(out, entry):
    """The pair into beside_pairs.json, in the place of an earlier attempt at the same line."""
    path = out / "beside_pairs.json"
    key = lambda e: (e["runtime"], e["model"], e["task"], e["slug"], e["tag"])
    pairs = [e for e in read_json(path, {}).get("pairs", []) if key(e) != key(entry)]
    with atomic_write(path, "w") as stream:
        json.dump({"schema": 1, "pairs": [*pairs, entry]}, stream, indent=1, ensure_ascii=False)
        stream.write("\n")


def pair_entry(args, **more):
    return {"runtime": args.runtime, "model": args.model, "task": args.task, "slug": args.slug, "tag": args.tag, **more}


def refuse(args, word, text, side=None):
    tell(args.out, f"REFUSED {name_of(args)} reason={word} ({text})")
    if getattr(args, "slug", None):
        keep(args.out, pair_entry(args, counts=False, reason=word, detail=text, **({"failed": side} if side else {})))
    return REFUSED


def broken_off(out, runtime, tag):
    """How many pairs of this session a launch of the new release ended; none once a pair of it has counted, because
    a program that measured one model starts, and what it cannot run is another model."""
    pairs = [e for e in read_json(out / "beside_pairs.json", {}).get("pairs", []) if (e["runtime"], e["tag"]) == (runtime, tag)]
    return 0 if any(e.get("counts") for e in pairs) else sum(e.get("failed") == "new" for e in pairs)


# ---------------------------------------------------------------- the commands

def tell_turns(args):
    print(*(leg for _, leg in turns(args.runtime, args.task, args.backend)))
    return 0


def plan(args, root=ROOT):
    """Before the launches: two lines for the runner, the second program and the versions file it runs with."""
    failed = broken_off(args.out, args.runtime, args.tag)
    if failed >= FAILED_PAIRS:
        raise Refused("program-failed", f"{failed} pairs of this session ended in a failed launch of this release: its program "
                                        "is not started again in it")
    program, old, new, differences = look(args, root)
    if args.dry_run:
        order = " ".join(side for side, _ in turns(args.runtime, args.task, args.backend))
        print(f"DRY-RUN beside={args.tag}: after the pinned launch {order}; new = {program}, old = {args.program}")
        for text in differences:
            print(f"DRY-RUN beside={args.tag}: {text}")
        return 0
    pinned = args.out / f"{args.slug}.jsonl"
    word = gate(pinned, args.runs) if pinned.is_file() else "no capture"
    if word != "OK":
        raise Refused("pinned-line", f"the pinned program's own capture says {word}")
    (args.out / "beside").mkdir(exist_ok=True)
    for path in legs(args).values():
        set_aside(path)
    for text in differences:
        tell(args.out, f"NOTE {args.runtime} beside={args.tag}: {text}")
    print(program)
    print(program.parent / "engine-pins.json")
    return 0


def speeds_of(launches, runs):
    """What the launches of a refused pair gave, for its line: a release that varies or stops by itself must not hide that it
    is slower. The middle of each launch's warm runs; "none" where a launch left no such run. They count nowhere."""
    said = []
    for side, path in launches:
        try:
            rows = sorted(records(path), key=lambda r: r["timestamp"])[-runs:] if path.is_file() else []
            speed = median(rows, NUMBERS["decode"])
        except (Refused, KeyError, TypeError, AttributeError):
            speed = None
        said.append(f"{side} {speed:.1f}" if speed else f"{side} none")
    return f"decode by launch, not counted: {', '.join(said)} tok/s"


def close(args, root=ROOT):
    """After the launches: the pair counts, and the new release's capture appears whole, or it is refused."""
    _, old_facts, new_facts, differences = look(args, root)
    files = legs(args)
    order = [("old", args.out / f"{args.slug}.jsonl"),
             *((side, files[leg]) for side, leg in turns(args.runtime, args.task, args.backend))]
    launches = []
    for n, (side, path) in enumerate(order, 1):
        word = gate(path, args.runs) if path.is_file() else "no capture"
        if word != "OK":
            # a wide spread or a warm machine is no fault of the program
            ended = side == "new" and word.split()[0] not in ("SPREAD", "HOT", "COLLAPSE")
            raise Refused("launch-failed", f"launch {n} of {len(order)} ({side}) says {word}; {speeds_of(order, args.runs)}",
                          *(["new"] if ended else []))
        launches.append((side, path, sorted(records(path), key=lambda r: r["timestamp"])[-args.runs:]))
    old, new = ([r for s, _, rows in launches if s == side for r in rows] for side in ("old", "new"))
    pinned = (read_json(args.pins, {}).get(args.runtime) or {}).get("version")
    differences = differences + compare_records(args, old, new, pinned) + other_work(launches)
    starts = [rows[0]["timestamp"] for _, _, rows in launches]
    if starts != sorted(starts):
        raise Refused("other-order", f"the launches began at {', '.join(starts)}")
    drift = {}
    for side in ("old", "new"):
        its = [numbers(rows) for s, _, rows in launches if s == side]
        drift[side] = {name: widest([launch[name] for launch in its]) for name in NUMBERS}
        if drift[side]["decode"] is None or abs(drift[side]["decode"]) > DRIFT_PCT:
            raise Refused("drift", f"the {'pinned' if side == 'old' else 'new'} release itself gave "
                                   f"{', '.join(format(launch['decode'] or 0, '.1f') for launch in its)} tok/s in its launches")
    was, now = numbers(old), numbers(new)
    change = {name: pct(was[name], now[name]) for name in NUMBERS}
    target = capture(args.out, args.slug, args.tag)
    # first the entry, then the capture: whatever stops this in between leaves no capture without its pair
    keep(args.out, pair_entry(
        args, counts=True, pinned=old_facts[args.runtime], capture=target.name, order=[s for s, _, _ in launches],
        launches=[{"side": s, "file": str(p.relative_to(args.out)) if s == "old" else target.name,
                   "started": rows[0]["timestamp"], "ids": [r.get("id") for r in rows], "busyOthers": busy(rows), **numbers(rows)}
                  for s, p, rows in launches],
        old=was, new=now, changePct=change, driftPct=drift, programs={"old": old_facts, "new": new_facts},
        differences=differences))
    set_aside(target)  # a pair measured again (FORCE=1): the earlier capture stays, outside every reader's *.jsonl
    ours = [path for side, path in order if side == "new"]
    with atomic_write(target, "w") as stream:
        for path in ours:
            stream.write(path.read_text(encoding="utf-8"))
    for path in ours:
        path.unlink()  # its lines are the capture's
    for text in differences:
        tell(args.out, f"NOTE {args.runtime} beside={args.tag}: {text}")
    tell(args.out, f"PAIR {name_of(args)}: decode {was['decode']:.1f} -> {now['decode']:.1f} tok/s "
                   f"({change['decode']:+.1f} %; widest between a release's own launches: {drift['old']['decode']:+.1f} % and "
                   f"{drift['new']['decode']:+.1f} %), "
                   f"{' '.join(side for side, _ in order)}, {was['warmRuns']} and {now['warmRuns']} warm runs")
    return 0


def failed_fetches(root=ROOT):
    """{release: how fetching its program ended the last times} is in this file."""
    return mac_program.beside_root(root) / ".failed.json"


def fetch_archive(tag, root):
    release, archive = mac_program.beside_archive(mac_program.runtime_of_tag(tag), tag, root)
    return [release["tag"], archive["name"], archive["sha256"], archive["bytes"]]


def current_fetch_failure(was, archive):
    """A new archive or the end of the pause starts a new set of tries."""
    if was.get("archive") != archive:
        return {}
    try:
        until = datetime.datetime.fromisoformat(was["last"]) + FETCH_PAUSE
        return was if datetime.datetime.now() < until else {}
    except (KeyError, TypeError, ValueError):
        return {}


def fetch_wait_text(tag, was):
    if was.get("tries", 0) < FETCH_TRIES:
        return ""
    until = datetime.datetime.fromisoformat(was["last"]) + FETCH_PAUSE
    return (f"{was['tries']} tries ended the same way ({was['cause']}): a person runs {mac_program.SETUP} --beside {tag}"
            f"; automatic retry from {until:%a %m-%d %H:%M}")


def fetch_wait(tag, root=ROOT):
    """Why a known published program is waiting, or empty when it can be fetched."""
    was = read_json(failed_fetches(root), {}).get(tag, {})
    if was.get("tries", 0) < FETCH_TRIES:
        return ""
    return fetch_wait_text(tag, current_fetch_failure(was, fetch_archive(tag, root)))


def fetch(args, root=ROOT):
    """The second programs that are not here yet, each by the setup command. The same failure twice pauses retries for that archive.
    Prints how many were downloaded."""
    log = failed_fetches(root)
    failed, got = read_json(log, {}), 0
    for tag in dict.fromkeys(args.tags):
        runtime = mac_program.runtime_of_tag(tag)
        try:
            second_program(runtime, tag, root)
            failed.pop(tag, None)
            continue
        except Refused as exc:
            word, text = exc.args
        if word != "not-here":
            tell(args.out, f"NOTE {runtime} beside={tag}: its program is not here: {text}")
            continue
        archive = fetch_archive(tag, root)
        was = current_fetch_failure(failed.get(tag, {}), archive)
        wait = fetch_wait_text(tag, was)
        if not wait:
            command = [sys.executable, str(Path(root) / "scripts" / "bench_setup.py"), "mac", "--beside", tag]
            try:
                ran = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, text=True, timeout=FETCH_SECONDS)
                code, said_last = ran.returncode, (ran.stdout.strip().splitlines() or ["no output"])[-1]
            except subprocess.TimeoutExpired:
                code, said_last = 124, f"no end after {FETCH_SECONDS} s"
            if code == 0:
                got += 1
                failed.pop(tag, None)
                continue
            text = said_last
            failed[tag] = {"cause": text, "tries": was.get("tries", 0) + 1 if was.get("cause") == text else 1,
                           "archive": archive, "last": datetime.datetime.now().isoformat(timespec="seconds")}
        else:
            text = wait
        tell(args.out, f"NOTE {runtime} beside={tag}: its program is not here: {text}")
    log.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(log, "w") as stream:
        json.dump(failed, stream, indent=1)
    print(got)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "turns", "plan", "refuse", "close"):
        sub = commands.add_parser(name)
        sub.add_argument("--out", type=Path, required=True)
        if name == "fetch":
            sub.add_argument("tags", nargs="+")
            continue
        for option in ("runtime", "tag", "model", "task"):
            sub.add_argument(f"--{option}", required=True)
        sub.add_argument("--backend", default="", help="the line's backend=, empty when it has none")
        sub.add_argument("--slug", required=name in ("plan", "close"), help="the pinned line's capture name, without .jsonl")
        if name == "turns":
            continue
        if name == "refuse":
            sub.add_argument("--why", required=True)
            sub.add_argument("--text", required=True)
            continue
        sub.add_argument("--runs", type=int, required=True)
        sub.add_argument("--program", type=Path, required=True, help="the pinned program")
        sub.add_argument("--pins", default="", help="its engine-pins.json")
        sub.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "refuse":
        return refuse(args, args.why, args.text)
    try:
        return {"fetch": fetch, "turns": tell_turns, "plan": plan, "close": close}[args.command](args)
    except Refused as exc:
        if getattr(args, "dry_run", False):
            print(f"DRY-RUN REFUSED {name_of(args)} reason={exc.args[0]} ({exc.args[1]})")
            return 0
        return refuse(args, *exc.args)


if __name__ == "__main__":
    sys.exit(main())
