#!/usr/bin/env python3
"""Mac ExecuTorch cells: the ExecuTorch tag's own runner library of the model's family, all runs of a cell as passes
of one process, schema-v1 JSONL (docs/executorch-arm-v1.md).

  python3 scripts/executorch_mac.py --model-id own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048 \\
      --file Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte --recipe et1.5.1-xnnpack-8da4w-g128-emb8 \\
      --backend xnnpack --task short-chat --runs 4 --output results/raw/<campaign>/<cell>.jsonl

One launch makes the N runs, as the other Mac programs do: run 1 is cold, the first pass of a fresh process, and runs 2..N
are its passes 2..N, on the loaded model, each from an empty cache. The makers' programs make one pass; the bench's own over
the same library make several (android/executorch/: et_llama_passes for llama_main, Qwen 3; et_gemma4_passes for
gemma4_e2e_runner, Gemma 4; parsers.executorch_runner_for, checked against the recipe.json). Where
environment.lock.json pins that program for the backend and the folder of the runners holds it, a cell of several runs takes
it. Without one of the two, or with ET_LAUNCH_PER_RUN=1, every run is a launch of llama_main, runs 2..N with --warmup: the
same prompt once, unmeasured, before the measured pass; harnessStamp says which of the two it was. gemma4_e2e_runner
has no such option and then takes --runs 1. A cell of one run is always the maker's program. The program comes from
--runner-dir (default .build/executorch-<tag>[-<backend>]/, copied from the ExecuTorch tree's cmake-out). Inputs
(.pte, recipe.json, tokenizer, the prompt the runner reads) are staged under ET_MODEL_DIR and
checked by parsers.executorch_inputs. Memory = os.wait4's ru_maxrss of the runner process
(bytes on macOS) / 2^20 = MiB, model load included: one value for all runs of a launch.

The thread count is the library's own (16 on the Mac Studio (M4 Max)) unless --cpu-threads or ET_CPU_THREADS names one.

Exit: 0 = every run ok, 1 = a run failed (its record stays), 75 = the cell's inputs are not
staged (nothing ran), 2 = usage.
"""
from engine_settings import settings
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid

from mac_host_busy import before_launch, between, busy_others, gpu_before_launch, gpu_between, gpu_moment, judge, moment
import program_names

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "android" / "bench"))
import parsers  # noqa: E402

STAMP = "executorch-mac-v1-2026-10-08"
PASSES_STAMP = STAMP + "+passes"  # runs 2..N are passes of one process, not launches with a warm-up
TAG = os.environ.get("BENCH_EXECUTORCH_TAG", "v1.6.0")
BACKENDS = ("xnnpack", "mlx", "metal", "coreml")
TASKS = ("short-chat", "long-context-1024-gen256")
RSS_BASIS = ("os.wait4 of the runner process: ru_maxrss (bytes on macOS) / 2^20 = MiB; the "
             "process lifetime resident high-water, model load included")
EXIT_NOT_STAGED = 75


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def host_snapshot():
    """load, CPU speed limit (pmset), processes above 20 % CPU — read as
    scripts/vl_response_mac.py reads them (disclose-hw-state); never assumed idle."""
    therm = sh(["pmset", "-g", "therm"])
    m = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", therm)
    limit = int(m.group(1)) if m else None
    try:
        others = busy_others()
    except (OSError, subprocess.SubprocessError, ValueError):
        others = None
    return {"loadAverage": list(os.getloadavg()), "cpuSpeedLimit": limit, "others": others,
            "thermal": "nominal" if (limit is None or limit >= 100) else f"throttled(cpu_speed_limit={limit})"}


def device_info():
    mem = sh(["sysctl", "-n", "hw.memsize"])
    return {"systemName": "macOS", "modelIdentifier": sh(["sysctl", "-n", "hw.model"]),
            "chip": sh(["sysctl", "-n", "machdep.cpu.brand_string"]),
            "systemVersion": f"Version {sh(['sw_vers', '-productVersion'])} (Build {sh(['sw_vers', '-buildVersion'])})",
            "processorCount": int(sh(["sysctl", "-n", "hw.ncpu"]) or 0),
            "physicalMemoryMB": int(mem) // (1024 * 1024) if mem.isdigit() else None,
            "batteryState": "unknown", "buildConfiguration": "Release"}


BESIDE_VERIFIED = None  # (sha256, tag) once main() checked a beside= run's binary against its own entry


def runner_directory(backend):
    """The folder of this backend's runners. A beside= line runs the tag's own build dir only (ET_MAC_RUNNER_DIR names
    the pinned runners)."""
    named = None if os.environ.get("BENCH_EXECUTORCH_BESIDE") else os.environ.get("ET_MAC_RUNNER_DIR")
    return Path(named or REPO / ".build" / f"executorch-{TAG}{'' if backend == 'xnnpack' else '-' + backend}")


def witness(runner, binary_sha, backend="xnnpack"):
    """engineVersion = the tag whose environment.lock.json entry holds this binary's sha256:
    arms.executorch.mac.binaries for the XNNPACK builds, arms.executorch.mac.backends.<backend>
    .binaries for another delegate's build — the observed build, never the newest pin. A beside=
    run's binary, checked in main() against its tag's own BENCH_EXTRA_PINS entry, stamps that tag."""
    if BESIDE_VERIFIED and BESIDE_VERIFIED[0] == binary_sha:
        return BESIDE_VERIFIED[1]
    where = "arms.executorch.mac" + ("" if backend == "xnnpack" else f".backends.{backend}")
    tag = None
    try:
        lock = json.loads((REPO / "environment.lock.json").read_text())
        arm = lock["arms"]["executorch"]
        tag = arm["tag"]
        mac = arm["mac"] if backend == "xnnpack" else arm["mac"]["backends"][backend]
        entry = mac["binaries"][runner]
        if entry.get("sha256") == binary_sha:
            return arm["tag"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    extra = extra_pins_witness(runner, binary_sha, backend, tag)
    if extra:
        return extra
    return f"unknown (mac {runner} sha unmatched in environment.lock.json {where})"


def extra_pins_witness(runner, binary_sha, backend, pinned_tag):
    """The label of BENCH_EXTRA_PINS's executorch section (the second registry another harness's
    builds are registered in; android/bench/run_cell.load_pins) whose mac_<runner>[_<backend>]_sha256
    is this binary's sha256, else None. Add-only, as load_pins: a label equal to the lock's
    pinned tag refuses (the extra registry never redefines the pin)."""
    path = os.environ.get("BENCH_EXTRA_PINS")
    if not path:
        return None
    with open(path) as fh:
        extra = json.load(fh)
    field = f"mac_{runner}_sha256" if backend == "xnnpack" else f"mac_{runner}_{backend}_sha256"
    for label, entry in (extra.get("executorch") or {}).items():
        if label == pinned_tag:
            raise SystemExit(f"BENCH_EXTRA_PINS {path}: executorch {label!r} is the pinned tag "
                             "(the extra registry only adds labels)")
        if isinstance(entry, dict) and entry.get(field) == binary_sha:
            return entry.get("engine_version", label)
    return None


def pinned_sha(program, backend):
    """The sha256 environment.lock.json pins for this program and backend, or None (no extra labels)."""
    try:
        mac = json.loads((REPO / "environment.lock.json").read_text())["arms"]["executorch"]["mac"]
        return (mac if backend == "xnnpack" else mac["backends"][backend])["binaries"][program].get("sha256")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def program_of(runner, runs, backend, folder=None):
    """The program of a cell: the bench's several-pass program over the runner's library where the lock pins one and the folder of
    the runners holds it, else the maker's, a launch per run."""
    several = parsers.EXECUTORCH_PASS_PROGRAMS[runner]
    if (runs > 1 and os.environ.get("ET_LAUNCH_PER_RUN") != "1" and pinned_sha(several, backend)
            and (Path(folder or runner_directory(backend)) / several).is_file()):
        return several
    return runner


def runner_command(binary, inputs, budget, warm, passes=1, threads=None):
    """The runner's argv: llama_main reads the rendered prompt file; gemma4_e2e_runner takes
    the unrendered prompt as --prompt and applies its own turn template."""
    return settings("executorch", binary, inputs, budget, warm, passes, threads).args


def split_passes(inputs, stdout, stderr, budget, context_tokens, passes):
    """[(the parsed report of a pass, the flags of the launch, when the pass ended)] of a launch, one per run asked for; a pass
    that did not come has an empty report and no time. The Mac's release build prints no log, so nothing in it says how full the cache was."""
    if passes == 1:
        return [(parsers.parse_executorch(stdout, stderr, inputs["promptText"]) if inputs["runner"] == "llama_main"
                 else parsers.parse_gemma4_runner(stdout, stderr), [], None)]
    _, checks, read, _ = parsers.executorch_two_pass_results(stdout, stderr, inputs["runner"], inputs["promptText"],
                                                             context_tokens, budget, passes, logged=False)
    empty = split_passes(inputs, "", "", budget, context_tokens, 1)[0][0]
    return [({**one["parsed"], "metrics": one["metrics"]}, checks["protocolFlags"], one["endedAt"]) for one in read] \
        + [(empty, checks["protocolFlags"], None)] * (passes - len(read))


def shown_command(cmd, inputs):
    """The command for a record or a log; the name of the prompt file stands for a prompt given as an argument."""
    return shlex.join(c if c != inputs["promptText"] else f"<{inputs['prompt']}>" for c in cmd)


def launch(cmd, stdout_path, stderr_path, timeout):
    """One runner process, stdout and stderr to files -> (exit code, ru_maxrss bytes, wall s,
    timed out, {conditions key: what other programs used}). os.wait4 reaps exactly this child, so its rusage is this run's alone."""
    load, gpu, gpu_first = before_launch(), gpu_before_launch(), gpu_moment()
    with open(stdout_path, "wb") as out, open(stderr_path, "wb") as err:
        t0, first = time.monotonic(), moment(own=0)
        proc = subprocess.Popen(cmd, stdout=out, stderr=err, stdin=subprocess.DEVNULL)
    fired = threading.Event()

    def kill():
        fired.set()
        proc.kill()
    timer = threading.Timer(timeout, kill)
    timer.start()
    _, status, usage = os.wait4(proc.pid, 0)
    during = between(first, moment(own=usage.ru_utime + usage.ru_stime))
    timer.cancel()
    wall = time.monotonic() - t0
    proc.returncode = os.waitstatus_to_exitcode(status)  # reaped here, not by Popen
    beside = gpu_between(gpu_first, gpu_moment())
    host = {"hostLoad": {**load, **({"launch": during} if during else {})}, "hostGpu": {**gpu, **({"launch": beside} if beside else {})}}
    return proc.returncode, usage.ru_maxrss, wall, fired.is_set(), {key: read for key, read in host.items() if read}


def build_record(args, inputs, index, cold, stdout, stderr, exit_code, maxrss_bytes, wall,
                 before, after, device, cmd, binary_sha, logs, one_pass=None, threads=None):
    """One run's schema-v1 record from the runner's output (also the conversion of a stored
    launch: the selftest feeds it a stored stdout). one_pass = the run's part of a launch of several (split_passes)."""
    budget = task_budget(args.task)
    program, stamp = (parsers.EXECUTORCH_PASS_PROGRAMS[inputs["runner"]], PASSES_STAMP) if one_pass else (inputs["runner"], STAMP)
    named = getattr(args, "cpu_threads", None)
    if named and args.backend == "xnnpack":
        stamp += f"+threads-{named}"
    parsed, launch_flags, ended = one_pass or split_passes(inputs, stdout, stderr, budget, args.context_tokens, 1)[0]
    fields = parsers.executorch_record_fields(parsed, inputs, budget, args.context_tokens)
    if one_pass:    # the parser names the maker's program, whose warm run is another launch
        fields["provenance"]["definitions"] = parsers.EXECUTORCH_DEFINITIONS[program]
    text = fields["text"] or ""
    verdict = dict(parsers.text_integrity(text),
                   method="the runner's generated text (parsers: textExtraction) + lexical screen; full text retained")
    flags = list(dict.fromkeys(launch_flags + fields["flags"] + verdict["flags"]))
    if exit_code != 0:
        flags.append(f"engine-exit-{exit_code}")
    metrics = {**fields["metrics"], "coldRun": cold, "harnessStamp": stamp,
               "initialThermalState": before["thermal"], "finalThermalState": after["thermal"]}
    if isinstance(maxrss_bytes, int) and maxrss_bytes > 0:
        metrics["memoryPeakResidentMB"] = maxrss_bytes / 2 ** 20
    logged = fields["conditions"].get("cpuThreads")   # the runner's own line; llama_main of the XNNPACK build prints none
    conditions = {**fields["conditions"], **({"threads": logged, "threadsChosenBy": "engine"} if logged else {}),
                  "warm": not cold, "regime": "cold" if cold else "warm",
                  "thermalInitial": before["thermal"], "thermalFinal": after["thermal"],
                  "loadAverage": before["loadAverage"][0], "loadAverages": before["loadAverage"],
                  "cpuSpeedLimit": before["cpuSpeedLimit"],
                  "exitCode": exit_code, "launchWallSeconds": round(wall, 3), "runIndex": index,
                  "textCheck": verdict,
                  "textOutputSHA256": hashlib.sha256(text.encode()).hexdigest()}
    if threads:
        conditions.update(cpuThreads=threads, cpuThreadsPolicy=f"--cpu_threads {threads}")
    if before["others"] is not None:
        conditions["busyOthers"] = before["others"]
    version = prompt_version(args.task)
    if version:
        conditions["promptVersion"] = version
    if flags:
        conditions["protocolFlags"] = flags
    rel = (lambda p: os.path.relpath(p, REPO) if str(p).startswith(str(REPO)) else str(p))
    rec = {"schemaVersion": 1, "id": str(uuid.uuid4()),
           "timestamp": dt.datetime.fromtimestamp(ended or time.time(), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "runtime": f"executorch-{args.backend}",
           "engineVersion": witness(program, binary_sha, args.backend),
           "engineArtifact": f"{program} sha256:{binary_sha}",
           "model": {"id": args.model_id, **fields["model"]},
           "task": args.task, "device": device, "conditions": conditions, "metrics": metrics,
           "harnessStamp": stamp, "decodedText": text, "outputSample": text[:200],
           "provenance": {**{k: v for k, v in fields["provenance"].items() if v is not None}, "harness": "scripts/executorch_mac.py",
                          "rawLog": rel(logs["log"]), "stdoutLog": rel(logs["stdout"]),
                          "stderrLog": rel(logs["stderr"]), "campaign": rel(args.campaign_dir),
                          "command": shown_command(cmd, inputs),
                          "rssBasis": RSS_BASIS, "hostBefore": before, "hostAfter": after},
           "status": "ok" if exit_code == 0 and not flags and "decodeTokensPerSecond" in metrics else "failed"}
    return rec


def validate(rec):
    """schema/result.v1.json when jsonschema is importable (the ExecuTorch export venv has
    it; the system python may not) -> None, or the reason it was not checked."""
    try:
        from jsonschema import Draft7Validator, FormatChecker
    except ImportError:
        return "jsonschema not importable: record written without schema validation"
    schema = json.loads((REPO / "schema" / "result.v1.json").read_text())
    Draft7Validator(schema, format_checker=FormatChecker()).validate(rec)
    return None


def task_budget(task):
    budgets = dict(line.split() for line in (REPO / "prompts" / "text" / "budgets.tsv").read_text().splitlines()
                   if line.strip() and not line.startswith("#"))
    return int(budgets[task])


def prompt_version(task):
    """The version of a task's prompt text (prompts/text/versions.tsv, scripts/gen_task_prompts.py
    VERSIONS) for the record's conditions.promptVersion; None for a task without one. A llama_main
    prompt rendered from another text of the task is refused before (parsers.executorch_inputs)."""
    versions = dict(line.split("\t") for line in (REPO / "prompts" / "text" / "versions.tsv").read_text().splitlines()
                    if line.strip())
    return versions.get(task)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--file", required=True, help="the .pte, relative to ET_MODEL_DIR")
    ap.add_argument("--recipe", required=True, help="the cells' recipe= alias (parsers.EXECUTORCH_RECIPES)")
    ap.add_argument("--backend", required=True, choices=BACKENDS)
    ap.add_argument("--task", required=True, choices=TASKS)
    ap.add_argument("--context-tokens", type=int, help="the cells' context-tokens= (checked against the export)")
    ap.add_argument("--runs", type=int, default=4)
    ap.add_argument("--pause", type=float, default=30, help="seconds between the launches of a cell")
    ap.add_argument("--cpu-threads", type=int,
                    help="the runner's --cpu_threads (default: ET_CPU_THREADS, else the library's own count)")
    ap.add_argument("--timeout", type=int, default=1800, help="seconds for one run; a launch of N runs has N times as many")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--campaign-dir", type=Path)
    ap.add_argument("--model-dir", type=Path,
                    default=Path(os.environ.get("ET_MODEL_DIR", REPO / "models" / "executorch")))
    ap.add_argument("--runner-dir", type=Path, default=None,
                    help="directory holding llama_main / gemma4_e2e_runner "
                         "(default: ET_MAC_RUNNER_DIR, else .build/executorch-<tag>[-<backend>])")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    threads = args.cpu_threads
    if threads is None and (env_threads := os.environ.get("ET_CPU_THREADS")):
        # A matrix row without threads= can still inherit this override and keeps its original stamp.
        try:
            threads = int(env_threads)
        except ValueError:
            ap.error(f"argument --cpu-threads: invalid int value: {env_threads!r}")
    if args.runs < 1 or args.pause < 0 or args.timeout < 1 or (threads or 1) < 1:
        ap.error("runs, timeout and threads must be positive, pause nonnegative")
    args.output = args.output.resolve()
    args.campaign_dir = (args.campaign_dir or args.output.parent).resolve()
    program_names.log_beside(args.campaign_dir)
    runner_dir = args.runner_dir or runner_directory(args.backend)
    try:
        inputs = parsers.executorch_inputs(str(args.model_dir), args.file, args.task, args.recipe, str(REPO))
    except ValueError as e:
        print(f"NOT STAGED executorch {args.model_id} {args.task}: {e}", file=sys.stderr)
        return EXIT_NOT_STAGED
    program = program_of(inputs["runner"], args.runs, args.backend, runner_dir)
    several = parsers.EXECUTORCH_PASS_PROGRAMS[inputs["runner"]]
    if args.runs > 1 and program != several and os.environ.get("ET_LAUNCH_PER_RUN") != "1" and pinned_sha(several, args.backend):
        print(f"executorch {args.model_id} {args.task}: {runner_dir} does not hold {several}, so every run is a launch of {program} "
              "(docs/executorch-arm-v1.md says how to build it)", file=sys.stderr)
    if program == "gemma4_e2e_runner" and args.runs > 1:
        ap.error("gemma4_e2e_runner has no warmup: no warm runs (--runs 1; environment.lock.json pins no et_gemma4_passes, or "
                 f"{runner_dir} does not hold it)")
    binary = runner_dir / program
    # The runs of each launch: all of them in one, or one each.
    launches = [range(1, args.runs + 1)] if program != inputs["runner"] else [range(n, n + 1) for n in range(1, args.runs + 1)]
    budget = task_budget(args.task)
    if args.dry_run:
        for runs in launches:
            index = runs[0]
            cmd = runner_command(binary, inputs, budget, index > 1, len(runs), threads)
            print(json.dumps({"run": index, "runsInThisLaunch": len(runs), "regime": "cold" if index == 1 else "warm",
                              "pauseBefore": args.pause if index > 1 else 0, "command": shown_command(cmd, inputs),
                              "runner": program, "binary": str(binary),
                              "binarySha256": sha256(binary) if binary.is_file() else "missing",
                              "quantization": inputs["label"], "contextTokens": inputs["contextTokens"],
                              "promptSha256": inputs["promptSha256"], "output": str(args.output)},
                             ensure_ascii=False))
        return 0
    if not binary.is_file():
        print(f"NOT STAGED executorch runner {binary} (copy it from the ExecuTorch tree's cmake-out; "
              "docs/executorch-arm-v1.md)", file=sys.stderr)
        return EXIT_NOT_STAGED
    binary_sha = sha256(binary)
    beside = os.environ.get("BENCH_EXECUTORCH_BESIDE")
    if beside:
        # a beside= line (scripts/bench_matrix_mac.sh): its records must stamp exactly this release, so
        # the runner's sha256 must be the one BENCH_EXTRA_PINS registers for it; anything else would
        # stamp the pin or "unknown" and land in the pinned row's cell. Nothing runs.
        # The tag's own entry only (never another label's), and never the pin's binary.
        field = f"mac_{program}_sha256" if args.backend == "xnnpack" else f"mac_{program}_{args.backend}_sha256"
        want = None
        try:
            with open(os.environ["BENCH_EXTRA_PINS"]) as fh:
                entry = (json.load(fh).get("executorch") or {}).get(beside)
            if isinstance(entry, dict) and entry.get("engine_version", beside) == beside:
                want = entry.get(field)
        except (KeyError, OSError, ValueError):
            pass
        pin_sha = pinned_sha(program, args.backend)
        if beside != TAG or not want or want != binary_sha or not pin_sha or binary_sha == pin_sha:
            print(f"NOT STAGED executorch beside={beside}: {binary} (sha256 {binary_sha}) is not the "
                  f"runner BENCH_EXTRA_PINS registers under {beside}.{field} ({want!r}), or it is the pin's "
                  f"(lock {pin_sha!r}); tag {TAG}", file=sys.stderr)
            return EXIT_NOT_STAGED
        global BESIDE_VERIFIED
        BESIDE_VERIFIED = (binary_sha, beside)
    device = device_info()
    logs_dir = args.campaign_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    ok = True
    retry, rest = False, float(os.getenv("BENCH_BUSY_COOL", args.pause))
    while launches:
        runs, passed = launches[0], True
        if retry or runs[0] > 1:
            time.sleep(rest if retry else args.pause)
        plan = settings("executorch", binary, inputs, budget, runs[0] > 1, len(runs), threads)
        cmd = plan.args
        stem = f"{args.output.stem}_{uuid.uuid4().hex[:12]}_run{runs[0]}" + (f"-{runs[-1]}" if len(runs) > 1 else "")
        logs = {"stdout": logs_dir / f"{stem}.stdout.txt", "stderr": logs_dir / f"{stem}.stderr.txt",
                "log": logs_dir / f"{stem}.log"}
        before = host_snapshot()
        exit_code, maxrss, wall, timed_out, host = launch(cmd, logs["stdout"], logs["stderr"], args.timeout * len(runs))
        after = host_snapshot()
        stdout = logs["stdout"].read_text(encoding="utf-8", errors="replace")
        stderr = logs["stderr"].read_text(encoding="utf-8", errors="replace")
        with logs["log"].open("w", encoding="utf-8") as fh:
            fh.write(f"# executorch {args.model_id} {args.task} run {runs[0]}"
                     + (f" to {runs[-1]} in one process" if len(runs) > 1 else f" ({'cold' if runs[0] == 1 else 'warm'})")
                     + f"\n# command: {shown_command(cmd, inputs)}\n# exit {exit_code} wall {wall:.3f}s "
                     f"ru_maxrss {maxrss}\n===== stdout =====\n{stdout}\n===== stderr =====\n{stderr}")
        for index, part in zip(runs, split_passes(inputs, stdout, stderr, budget, args.context_tokens, len(runs))):
            rec = build_record(args, inputs, index, index == 1, stdout, stderr, exit_code, maxrss, wall, before, after,
                               device, cmd, binary_sha, logs, part if len(runs) > 1 else None, threads)
            rec["conditions"].update(host, engineSettings=plan.record)
            if timed_out:
                rec["conditions"].setdefault("protocolFlags", []).append("timeout")
                rec["status"] = "failed"
            unchecked = validate(rec)
            if unchecked:
                print(f"WARNING {unchecked}", file=sys.stderr)
            with args.output.open("a", encoding="utf-8") as fh:
                if index == runs[0]:
                    offset = fh.tell()
                fh.write(json.dumps(rec, ensure_ascii=False, allow_nan=False) + "\n")
            m = rec["metrics"]
            print(f"{rec['status'].upper()} run {index}/{args.runs} {rec['conditions']['regime']}: exit={exit_code} "
                  f"prompt={m.get('promptTokenCount')} gen={m.get('generatedTokenCount')} "
                  f"decode={m.get('decodeTokensPerSecond')} rss_mib={m.get('memoryPeakResidentMB')} "
                  f"text={rec['conditions']['textCheck']['status']}", flush=True)
            passed = passed and rec["status"] == "ok"
        retry = "BENCH_BUSY_FROM" in os.environ and judge(args.output, offset, args.campaign_dir, not retry, rest + wall)
        if not retry:
            launches.pop(0)
            ok = ok and passed
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
