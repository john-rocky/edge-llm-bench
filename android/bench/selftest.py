#!/usr/bin/env python3
"""Device-free end-to-end selftest of the Android lane (CI: android-driver-selftest).

Runs run_campaign.py -> run_cell.py -> parsers against a fake `adb` whose
device state lives in a temp dir, so CI and a fresh clone verify the whole
capture path — record shape, firstEver labelling via the on-device marker,
witness stamping, capture gate + quarantine + retry, the endurance
session path (streaming turn sidecar, host-derived decay/slope/degeneracy
verdicts, failed-runs-stay), the default text check of context-prompt
launches (text-check-rule), exclude-on= per device, the llama-cli rows' thinking per
model family (Gemma 4 off, Qwen3 the template's default), a phone lost under a
running engine (the launch fails, never re-run), and the CPU frequency cap read
per run (cpu-cap-rule: the flag, the pre-launch wait, the summary columns and
arm_row's pool, a 10 % fall counted and a 30 % fall kept out by the 15 % line, a
LiteRT-LM GPU run's 33 % fall counted on an accelerator arm),
the executorch arm (the runner of the model's family on a
staged own export: inputs pushed, the runner's stderr read apart from its stdout, its stats
recomputed, the record and its summary row; BENCH_SITTING=1's pin check per runner; the Mac
writer's record from a stored launch), BENCH_SITTING=1's pin check of LiteRT-LM's flat build
against engine-pins.json android_pins (the field of the launched tool),
the parsers on LiteRT-LM v0.18.0's consoles (testdata/litert-lm: glog-prefixed
BenchmarkInfo, the reply echo, the Aggregated block read as no iteration),
the warm LiteRT-LM native-benchmark row (cells regime=warm: --num_iterations=2 appended to the
unchanged cold command, one record from iteration 2, the warmup kept beside it, a launch of one
or three iterations kept, flagged, with no rate; refused off a cpu / gpu native-benchmark row),
and the ONNX Runtime GenAI cells (a GenAI folder pushed file by
file once per campaign and removed when it ends, ortgenai_run's report parsed with
its unknown keys kept, the witness over the binary and its three libraries, the 1K
text check, the engine's socket kinds, an unregistered recipe refused) — with no
phone attached. The fake scripts ENGINE OUTPUT and
sysfs reads, never verdicts: the gate, the text screen, the cap rule and the
endurance derivations judge real records.

  python3 android/bench/selftest.py     # exit 0 = pass; temp dirs kept on failure

Captures go under the selftest's own temp dir (BENCH_RAW_ROOT), never into
results/raw — build_summary globs that tree unconditionally, so a leaked fake
row would pool into the real accumulation layer.
"""
import concurrent.futures
import csv
import glob
import hashlib
import json
import os
import py_compile
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

os.environ["BENCH_CPU_MASK"] = "f0"  # the stand-in phone is in no schedule, so it would get none

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# the form before the same-state-rule, which BENCH_TWO_PASS=0 still runs; test_two_pass.py checks the default
os.environ["BENCH_TWO_PASS"] = "0"

FAKE_ADB = '''#!/usr/bin/env python3
import os, sys


class Later:
    # a module, imported when it is first asked for: most calls need none of these
    def __init__(self, name):
        self.name = name

    def __getattr__(self, what):
        return getattr(__import__(self.name), what)


hashlib, json, re, shutil = map(Later, ("hashlib", "json", "re", "shutil"))
STATE = %(state)r
DEV = "/data/local/tmp/llmbench"
# the reply a two-iteration launch prints before each BenchmarkInfo: on task
# unless the test wrote STATE/off_task
ON_TASK = %(on_task)r
OFF_TASK = %(off_task)r
# a llama.cpp side build's llama-bench console on -dev HTP0 (the S26 smoke's, verbatim)
BENCH_HTP0 = %(bench_htp0)r
# the flat build's llama-bench on the CPU (b11721's form: its two backend lines, then the array):
# BENCH_HTP0's tests with the CPU build's fields, prefill at 500.0 t/s, generation by depth
BENCH_CPU_HEAD = ("load_backend: loaded RPC backend from " + DEV + "/libggml-rpc.so\\n"
                  "load_backend: loaded CPU backend from " + DEV + "/libggml-cpu-android_armv9.2_2.so\\n")
BENCH_CPU_FIELDS = {"build_commit": "ff5a23376", "build_number": 11721, "gpu_info": "", "backends": "CPU",
                    "devices": "auto", "n_gpu_layers": -1, "n_threads": 4}
BENCH_CPU_PP = 500.0
BENCH_CPU_TG = {0: 60.0, 1024: 45.0}
# a side build's device lines per --device, the forms of the S26 smoke's -lv 4 launches
SIDE_LINES = %(side_lines)r
# the LiteRT-LM NPU build's lines before its reply (the forms of its S26 runs)
NPU_LINES = %(npu_lines)r


def mp(p):
    return p.replace(DEV, os.path.join(STATE, "dev"))


# synthetic cpufreq policies: name, cpuinfo_max_freq (kHz), related_cpus
POLICIES = [("policy0", 1800000, "0 1 2 3"), ("policy4", 2400000, "4 5 6 7"), ("policy8", 3000000, "8")]


def probe_caps():
    """{policy: scaling_max_freq kHz} the phone holds now: STATE/cpu_probe.json while the
    test keeps a cap there, else every policy at its hardware maximum."""
    p = os.path.join(STATE, "cpu_probe.json")
    return json.load(open(p)) if os.path.exists(p) else {}


def cpu_launch():
    """This launch's sampler script (STATE/cpu_runs.json, one entry per engine launch,
    consumed like schedule.json): {"ticks": [{policy: kHz}, ...], "allowed": [list, ...]};
    no entry = the probe's caps on every tick, Cpus_allowed_list 4-7 (taskset f0)."""
    p = os.path.join(STATE, "cpu_runs.json")
    q = json.load(open(p)) if os.path.exists(p) else []
    run = q.pop(0) if q else {}
    json.dump(q, open(p, "w"))
    return run


def side_build_lines(cmd):
    """A llama.cpp side build's device lines for this launch: STATE/side_lines.json (one
    list per launch, consumed like schedule.json) while the test scripts them, else the
    lines of the device the command names. A GPU launch writes a program into the build's
    OpenCL cache dir when it holds none, as the engine does on its first launch."""
    p = os.path.join(STATE, "side_lines.json")
    q = json.load(open(p)) if os.path.exists(p) else []
    lines = q.pop(0) if q else None
    if os.path.exists(p):
        json.dump(q, open(p, "w"))
    device = re.search(r"--device (\\S+)", cmd).group(1)
    cache = re.search(r"GGML_OPENCL_KERNEL_CACHE_DIR=(\\S+)", cmd)
    if device == "GPUOpenCL" and cache:
        d = mp(cache.group(1))
        os.makedirs(d, exist_ok=True)
        if not any(f.endswith(".clbin") for f in os.listdir(d)):
            open(os.path.join(d, "0123456789abcdef.clbin"), "w").close()
    return SIDE_LINES[device] if lines is None else lines


def npu_lines():
    """The LiteRT-LM NPU build's lines for this launch: STATE/npu_lines.json (one list per
    launch, consumed like schedule.json; null = the default) while the test scripts them,
    else NPU_LINES."""
    p = os.path.join(STATE, "npu_lines.json")
    q = json.load(open(p)) if os.path.exists(p) else []
    lines = q.pop(0) if q else None
    if os.path.exists(p):
        json.dump(q, open(p, "w"))
    return NPU_LINES if lines is None else lines


def weight_cache_lines(cmd):
    """The XNNPACK weight cache lines of a LiteRT-LM CPU launch, in the form the engine prints them:
    STATE/weight_cache.json (one entry per CPU launch, consumed like schedule.json): "build" = the cache is
    not there, "loaded" = it is; no file = no lines."""
    p = os.path.join(STATE, "weight_cache.json")
    if "/litert_lm_" not in cmd or "--backend=cpu" not in cmd or not os.path.exists(p):
        return []
    q = json.load(open(p))
    state = q.pop(0) if q else "loaded"
    json.dump(q, open(p, "w"))
    cache = "'" + re.search(r"--model_path=(\\S+)", cmd).group(1) + "_1_23.xnnpack_cache'"
    if state == "loaded":
        return ["VERBOSE: XNNPack weight cache loaded from " + cache + "."]
    return ["VERBOSE: XNNPack weight cache build for " + cache + " started.",
            "VERBOSE: XNNPack weight cache: written to " + cache + "."]


def side_chat_reply(cmd):
    """The chat tool's echo of the prompt (cli-ui.h: "> " and the first 500 bytes) and its
    reply, a -lv 4 log line in the middle of it as on the phone."""
    prompt = open(mp(re.search(r" -f (\\S+)", cmd).group(1))).read()
    shown = prompt if len(prompt) <= 500 else prompt[:500] + " ... (truncated)"
    reply = OFF_TASK if os.path.exists(os.path.join(STATE, "off_task")) else ON_TASK
    head, tail = reply[:60], reply[60:]
    return ["", "> " + shown, "", "[Start thinking]", "", head,
            "0.03.650.151 I slot print_timing: id  0 | task 0 |        eval time =    1737.24 ms /   128 tokens",
            tail, ""]


def litert_side_lines(cmd):
    """A LiteRT-LM cpu / gpu side build's lines (the forms of main@b7c40ea81 on the Galaxy S26,
    2026-10-14): the backend it chose, the settings echo, the accelerators LiteRT registers on every
    launch, the three signatures' delegation (the GPU's, XNNPACK's, or YNNPACK's when the command asks
    for it), and YNNPACK's per-op lines; STATE/ynn_silent = a launch that asks for YNNPACK and shows
    none of it."""
    backend = re.search(r"--backend=(\\w+)", cmd).group(1)
    ctx = re.search(r"--max_num_tokens=(\\d+)", cmd)
    asked = "--enable_ynnpack=true" in cmd
    ynn = asked and not os.path.exists(os.path.join(STATE, "ynn_silent"))
    out = ["I0000 00:00:1792039861.215478   13129 litert_lm_lib.cc:654] Choose backend: " + backend]
    if ctx:
        out.append("max_tokens: " + ctx.group(1))
    out.append("enable_ynnpack: " + ("1" if asked else "0"))
    out += ["INFO: [accelerator_registry.cc:54] RegisterAccelerator: ptr=0xb400006f35c090c0, name=LiteRT GPU",
            "INFO: [gpu_registry.cc:138] Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered.",
            "INFO: [cpu_registry.cc:73] XNNPACK CPU accelerator registered."]
    if asked:
        out.append("INFO: [cpu_registry.cc:56] YNNPACK CPU accelerator registered.")
    delegate = "LITERT_CL" if backend == "gpu" else "YNNPackDelegate" if ynn else "TfLiteXNNPackDelegate"
    for i, sig in enumerate(("prefill_128", "prefill_1024", "decode")):
        out.append("VERBOSE: Replacing 436 out of 436 node(s) with delegate (%%s) node, yielding 1 partitions "
                   "for subgraph %%d (%%s)." %% (delegate, i, sig))
    if ynn:
        out += ["ERROR: external/litert/tflite/delegates/ynnpack/elementwise.cc:44 "
                "IsTensorSupported(input) was not true."] * 2
    return out


def et_engine(cmd):
    """An ExecuTorch runner launch (sh -c 'exec ./executorch-<tag>/<runner> ... 2>err'): the
    next STATE/et_launches.json entry's stdout to stdout and its stderr into the file the
    command sends the runner's stderr to, as on the phone. Every file the command names must
    be on the device, else the runner fails as it would there."""
    p = os.path.join(STATE, "et_launches.json")
    q = json.load(open(p)) if os.path.exists(p) else []
    launch = q.pop(0) if q else {}
    json.dump(q, open(p, "w"))
    err = re.search(r"2>(\\S+?)'", cmd).group(1)
    needed = [m.group(1) for m in re.finditer(r"--(?:model_path|tokenizer_path|prompt_file)=(\\S+)", cmd)]
    needed.append(DEV + "/" + re.search(r"exec \\./(\\S+)", cmd).group(1))
    missing = [n for n in needed if not os.path.exists(mp(n))]
    if missing or not launch:
        open(mp(err), "w").write("E 00:00:00.000001 executorch:fake] missing " + " ".join(missing) + "\\n")
        return 1
    sys.stdout.write(open(launch["stdout"]).read())
    log = open(launch["stderr"]).read()
    asked = re.search(r" --cpu_threads=(\\d+)", cmd)  # a runner logs the count it was given
    if asked:
        log = re.sub(r"(threadpool (?:with num threads =|to)) \\d+", lambda m: m.group(1) + " " + asked.group(1), log)
    open(mp(err), "w").write(log)
    return 0


def llama_bench(cmd, side):
    """llama-bench -o json as the phone prints it for this command's counts: the build's lines,
    then the array, one test per count the command asks for (-p P: P prompt tokens, -n D: D
    generated), each at -d's depth (0 without it). A side build answers with the S26 smoke's
    tests (BENCH_HTP0, their rates at any depth); the flat build with the same tests in the CPU
    build's form (BENCH_CPU_*), its generation rate BENCH_CPU_TG's for the depth."""
    i = BENCH_HTP0.index("\\n[\\n")
    head, tests = BENCH_HTP0[:i + 1], json.loads(BENCH_HTP0[i + 1:])
    if not side:
        head, tests = BENCH_CPU_HEAD, [dict(t, **BENCH_CPU_FIELDS) for t in tests]
    elif "--device GPUOpenCL" in cmd:
        tests = [dict(t, devices="GPUOpenCL") for t in tests]
    p = int(re.search(r" -p (\\d+)", cmd).group(1))
    n = int(re.search(r" -n (\\d+)", cmd).group(1))
    m = re.search(r" -d (\\d+)", cmd)
    depth = int(m.group(1)) if m else 0
    m = re.search(r" -r (\\d+)", cmd)
    reps = int(m.group(1)) if m else 5
    out = []
    if p:
        pp = dict(next(t for t in tests if t["n_gen"] == 0), n_prompt=p, n_depth=depth)
        if not side:
            pp["avg_ts"] = BENCH_CPU_PP
        out.append(pp)
    if n:
        tg = dict(next(t for t in tests if t["n_prompt"] == 0), n_gen=n, n_depth=depth)
        if not side:
            tg["avg_ts"] = BENCH_CPU_TG[depth]
        out.append(tg)
    for t in out:  # -r: the first repetitions of the smoke's five, their mean where it asks for fewer
        if reps < len(t["samples_ts"]):
            t["samples_ts"], t["samples_ns"] = t["samples_ts"][:reps], t["samples_ns"][:reps]
            if side:
                t["avg_ts"] = sum(t["samples_ts"]) / reps
        if not side:
            t["samples_ts"] = [t["avg_ts"]] * reps
    payload = json.dumps(out, indent=2)
    if "GGML_OPENCL_KERNEL_CACHE_DEBUG=1 " in cmd and "--device GPUOpenCL" in cmd:
        diagnostics = sys.stdout if " 2>&1 " in cmd else sys.stderr
        print("ggml_opencl: cache HIT  [h=1 m=0 s=0] key=904c1bd106557d52 src=5228B opts='-cl-std=CL3.0'",
              file=diagnostics, flush=True)
        first, rest = payload.split("\\n", 1)
        sys.stdout.write(head + first + "\\n")
        sys.stdout.flush()
        print("\\b-\\b\\\\ggml_opencl: fa_cache MISS ms=27 ok=1 tag=fa f32_f16 decode512 vec",
              file=diagnostics, flush=True)
        sys.stdout.write(rest + "\\n")
        sys.stdout.flush()
        if "GGML_OPENCL_FA_GMEM=1 " in cmd:
            if p:
                print("|../.ggml_opencl: fa_cache MISS ms=163 ok=1 tag=kernel_flash_attn_gmem", file=diagnostics)
            elif not os.path.exists(os.path.join(STATE, "no_gmem_decode")):
                print("ggml_opencl: fa_cache HIT ms=1 ok=1 tag=kernel_flash_attn_gmem_decode", file=diagnostics)
            else:
                print("ggml_opencl: fa_cache MISS ms=68 ok=0 tag=kernel_flash_attn_gmem_decode", file=diagnostics)
    else:
        sys.stdout.write(head + payload + "\\n")


def engine(cmd):
    with open(os.path.join(STATE, "engine_cmds"), "a") as fh:
        # the launch itself, from its cd on: what the runner reads of the phone before it is no engine
        fh.write(cmd[cmd.find("; cd ") + 2 if "; cd " in cmd else 0:].split(" >", 1)[0] + "\\n")
    sched = os.path.join(STATE, "schedule.json")
    q = json.load(open(sched))
    d = q.pop(0) if q else 20.0
    json.dump(q, open(sched, "w"))
    cpu = cpu_launch() if "CPUPOLICY" in cmd else None
    if cpu is not None:
        for name, hw, cpus in POLICIES:
            print("CPUPOLICY %%s %%d %%s" %% (name, hw, cpus))
    # the sampler's reads, only for the fields the runner's grep asks for
    # (status order: VmHWM before VmRSS); VmHWM rises 600000 -> 640000 kB
    for k, hwm in enumerate((600000, 610000, 640000)):
        if "VmHWM" in cmd:
            print("VmHWM:\\t  %%d kB" %% hwm)
        if "VmRSS" in cmd:
            print("VmRSS:\\t  520000 kB")
        if "Cpus_allowed_list" in cmd:
            allowed = (cpu or {}).get("allowed") or ["4-7"]
            print("Cpus_allowed_list:\\t" + allowed[min(k, len(allowed) - 1)])
        if cpu is not None:
            ticks = cpu.get("ticks") or [{}]
            tick = dict(probe_caps(), **ticks[min(k, len(ticks) - 1)])
            print("CPUMAX " + " ".join(str(tick.get(name, hw)) for name, hw, _ in POLICIES))
    if "SOCKET" in cmd:
        # the sampler's socket classification: one unix socket (logd on a phone)
        print("SOCKET 4242 unix")
    print("===ENGINE_OUTPUT===")
    for line in weight_cache_lines(cmd):
        print(line)
    side = DEV + "/engines/" in cmd
    if side and "/litert_lm_" in cmd and "--backend=npu" not in cmd:
        # a LiteRT-LM cpu / gpu side build: its lines, then the flat build's output below
        for line in litert_side_lines(cmd):
            print(line)
        mpath = re.search(r"--model_path=(\\S+)", cmd)
        if "--backend=gpu" in cmd and mpath:
            # as the engine does: the GPU program cache beside the model path it was given
            open(mp(mpath.group(1)) + "_1700000000_27_mldrift_program_cache.bin", "a").close()
    if (side and "/bin/llama-bench " in cmd) or "./llama-bench " in cmd:
        llama_bench(cmd, side)
    elif "./llama-cli" in cmd or (side and "/bin/llama-cli " in cmd):
        if side:
            for line in side_build_lines(cmd) + side_chat_reply(cmd):
                print(line)
        elif " -lv 4 " in cmd:
            print("0.01.288.347 I slot   operator(): id  0 | task 0 | new prompt, n_ctx_slot = 4096, n_keep = 0, task.n_tokens = 19\\n"
                  "0.02.617.260 I slot print_timing: id  0 | task 0 | prompt eval time =      95.00 ms /    19 tokens (    5.00 ms per token,   200.00 tokens per second)\\n"
                  "0.02.617.268 I slot print_timing: id  0 | task 0 |        eval time =    1302.87 ms /   128 tokens (   10.26 ms per token,    97.48 tokens per second)")
        if "--spec-type draft-mtp" in cmd and not os.path.exists(os.path.join(STATE, "idle_helper")):
            print("3.10.865.650 I slot print_timing: id  0 | task 0 | draft acceptance = 0.33333 (   10 accepted /    30 generated), mean len =  1.77")
        print("[ Prompt: 200.0 t/s | Generation: %%s t/s ]" %% d)
    elif (side and "/litert_lm_advanced_main " in cmd and "--backend=npu" in cmd
          and re.search(r"--benchmark_prefill_tokens=[1-9]", cmd)):
        # the LiteRT-LM NPU build on a native-benchmark launch (forced counts): its lines with
        # the settings echo the command asked for, no conversation and no reply, then
        # BenchmarkInfo on a glog line (v0.19.1's form on the S26) with the counts
        # STATE/npu_counts.json scripts for this launch ([prefill turns, decode turns], consumed
        # like schedule.json; null or none = the command's own counts)
        hw = "true" if "--use_hw_cache_update_for_npu=true" in cmd else "false"
        for line in npu_lines():
            print(line.replace("use_hw_cache_update_for_npu: false", "use_hw_cache_update_for_npu: " + hw))
        p = os.path.join(STATE, "npu_counts.json")
        q = json.load(open(p)) if os.path.exists(p) else []
        counts = q.pop(0) if q else None
        if os.path.exists(p):
            json.dump(q, open(p, "w"))
        pre, dec = counts or ([int(re.search(r"--benchmark_prefill_tokens=(\\d+)", cmd).group(1))],
                              [int(re.search(r"--benchmark_decode_tokens=(\\d+)", cmd).group(1))])
        print("I0000 00:00:1794008076.008980   21470 litert_lm_lib.cc:461] BenchmarkInfo:")
        print("    - Init Executor: 277.69 ms")
        print("    - Init Total: 278.78 ms")
        print("  Time to first token: 0.10 s")
        for k, n in enumerate(pre, 1):
            print("    Prefill Turn %%d: Processed %%d tokens in 92.31349ms duration." %% (k, n))
            print("      Prefill Speed: 11092.64 tokens/sec.")
        for k, n in enumerate(dec, 1):
            print("    Decode Turn %%d: Processed %%d tokens in 1.620963958s duration." %% (k, n))
            print("      Decode Speed: %%s tokens/sec." %% d)
        print("INFO: [accelerator_registry.cc:43] DestroyAccelerator: ptr=0xb400007b8f206890, name=NpuAccelerator")
    elif side and "/litert_lm_advanced_main " in cmd and "--backend=npu" in cmd:
        # the LiteRT-LM NPU build with --benchmark on the real prompt, --async=false: its
        # lines, the profile-summary warnings a benchmark launch logs before the reply (with
        # their trace blocks), the reply in one piece, then BenchmarkInfo
        reply = OFF_TASK if os.path.exists(os.path.join(STATE, "off_task")) else ON_TASK
        for line in npu_lines():
            print(line)
        print("I0000 00:00:1787447197.907884   26280 litert_lm_lib.cc:868] Running single-turn conversation")
        for stage, line_no in (("prefill", 572), ("decode", 786)):
            print("W0000 00:00:1787447197.923067   26280 tasks.cc:%%d] Failed to get %%s profile summary: "
                  "UNIMPLEMENTED: GetProfileSummary not implemented for backend: LiteRT NPU Compiled Model"
                  %% (line_no, stage))
            print("=== Source Location Trace: ===")
            print("./runtime/executor/llm_executor_base.h:233")
            print("")
        print("[thought] " + reply[:70] + "[/thought]")
        print(reply[70:])
        print("BenchmarkInfo:")
        print("  Time to first token: 0.05 s")
        print("    Prefill Turn 1: Processed 18 tokens in 9.1ms duration.")
        print("      Prefill Speed: 1978.02 tokens/sec.")
        print("    Decode Turn 1: Processed 128 tokens in 1.2s duration.")
        print("      Decode Speed: %%s tokens/sec." %% d)
        print("INFO: [accelerator_registry.cc:43] DestroyAccelerator: ptr=0xb400007b8f206890, name=NpuAccelerator")
    elif "/ortgenai-0.17.0-p2-ort1.32.0/ortgenai_run " in cmd:
        # android/ortgenai/ortgenai_run.cpp's output contract; threads= stands for a key the
        # parser does not know (kept whole in conditions.engineReport)
        budget = int(re.search(r" -g (\\d+)", cmd).group(1))
        prompt = 1338 if "long-context-1024-gen256" in cmd else 19
        print("[PROMPT BEGIN]<|im_start|>user\\nfake prompt<|im_end|>\\n<|im_start|>assistant\\n[PROMPT END]")
        print("ORTGENAI prompt_tokens=%%d gen_tokens=%%d prefill_ms=50.000 ttft_ms=50.250 "
              "decode_ms_total=1000.000 decode_tps=%%s stop=budget max_length=%%s peak_rss_kb=1328524 "
              "seq_tokens=%%d last_token=40 load_ms=1400.000 generator_ms=100.000 chat_template=model "
              "ort_version=1.32.0 threads=default"
              %% (prompt, budget, d, re.search(r" -ml (\\d+)", cmd).group(1), prompt + budget))
        print("ORTGENAI_LIBS " + " ".join(DEV + "/ortgenai-0.17.0-p2-ort1.32.0/" + n for n in
                                          ("libmat.so", "libonnxruntime-genai.so", "libonnxruntime.so")))
        print("[OUTPUT BEGIN]" + ON_TASK + "[OUTPUT END]")
    elif "/ortgenai-0.17.0-p2-ort1.32.0/model_benchmark " in cmd:
        # upstream benchmark/c v0.17.0's report of one measured iteration (-r 1 -w 0): the
        # prefill block holds one AppendTokenSequences call of -l ids, sampling one pick, and
        # generation -g - 1 forward steps; a -g of 300 stands for a generator that stopped
        # short (199 steps), as a run whose counts the driver must flag
        p = int(re.search(r" -l (\\d+)", cmd).group(1))
        g = int(re.search(r" -g (\\d+)", cmd).group(1))
        steps = g - 1 if g != 300 else 199
        print("Batch size: 1, prompt tokens: %%d, tokens to generate: %%d" %% (p, g))
        print("Model Creation Latency: 1500.25 ms")
        print("Tokenizer Creation Latency: 120.5 ms")
        print("Generator Creation Latency: 30.75 ms")
        print("First Warmup AppendTokenSequences Latency: N/A (--warmup=0)")
        for label, avg_us, tps, n, per in (("Prompt processing (time to first token)", 2000000, p / 2.0, 1, p),
                                           ("Token generation", 1e6 / d, d, steps, 1),
                                           ("Token sampling", 250, 4000, 1, 1)):
            print(label + ":")
            print("\\tavg (us):       %%s" %% avg_us)
            print("\\tavg (tokens/s): %%s" %% tps)
            print("\\tp50 (us):       %%s" %% avg_us)
            print("\\tstddev (us):    0")
            print("\\tn:              %%d * %%d token(s)" %% (n, per))
        print("E2E generation (entire generation loop):")
        print("\\tavg (ms):       9000")
        print("\\tp50 (ms):       9000")
        print("\\tstddev (ms):    0")
        print("\\tn:              1")
        print("Peak working set size: 1395864320 bytes (1.30 GB)")
    elif ("/litert_lm_advanced_main " in cmd and "--backend=npu" not in cmd and "--num_iterations=" in cmd
          and re.search(r"--benchmark_prefill_tokens=[1-9]", cmd)):
        # a LiteRT-LM cpu / gpu native-benchmark launch with --regime warm (--num_iterations=N, forced
        # counts): one BenchmarkInfo per iteration on a glog line, each with the command's counts, then
        # v0.18.0's Aggregated block (a median, never an iteration: its rates are 999.0, so a parser that
        # read it would show). Iteration k of N decodes at the schedule's value minus (N - k) and prefills
        # at 1000 + k tokens/sec, so the last iteration carries the schedule's value. STATE/warm_iterations.json
        # scripts N per launch (consumed like schedule.json; none = the command's own N).
        p = os.path.join(STATE, "warm_iterations.json")
        q = json.load(open(p)) if os.path.exists(p) else []
        n = q.pop(0) if q else None
        if os.path.exists(p):
            json.dump(q, open(p, "w"))
        n = n or int(re.search(r"--num_iterations=(\\d+)", cmd).group(1))
        pre = int(re.search(r"--benchmark_prefill_tokens=(\\d+)", cmd).group(1))
        dec = int(re.search(r"--benchmark_decode_tokens=(\\d+)", cmd).group(1))
        for k in range(1, n + 1):
            print("I0000 00:00:1794008076.008980   21470 litert_lm_lib.cc:461] BenchmarkInfo:")
            print("  Time to first token: 0.10 s")
            print("    Prefill Turn 1: Processed %%d tokens in 1s duration." %% pre)
            print("      Prefill Speed: %%d.0 tokens/sec." %% (1000 + k))
            print("    Decode Turn 1: Processed %%d tokens in 1s duration." %% dec)
            print("      Decode Speed: %%s tokens/sec." %% (d - (n - k)))
        print("I0000 00:00:1794008080.000000   21470 litert_lm_lib.cc:520] Aggregated BenchmarkInfo "
              "(median over %%d iterations):" %% n)
        print("    Prefill Turn 1: Processed %%d tokens in 1s duration." %% pre)
        print("      Prefill Speed: 999.0 tokens/sec.")
        print("    Decode Turn 1: Processed %%d tokens in 1s duration." %% dec)
        print("      Decode Speed: 999.0 tokens/sec.")
    elif "/litert_lm_advanced_main" in cmd and "--num_iterations=2" in cmd:
        # the flat build (./) and a cpu / gpu side build (its absolute path) alike
        ctx = re.search(r"--max_num_tokens=(\\d+)", cmd).group(1)
        print("max_tokens: " + ctx)
        reply = OFF_TASK if os.path.exists(os.path.join(STATE, "off_task")) else ON_TASK
        # the 1024 task's prompt is 1,339 tokens (fits ctx 2048 with the 256 budget)
        prompt = 1339 if "long-context-1024-gen256" in cmd else 1986
        for count, rate in ((256, d), (93, d + 0.25)):
            print("I0000 00:00:1.000000 1 litert_lm_lib.cc:868] Running single-turn conversation")
            print(reply)
            print("BenchmarkInfo:")
            print("Prefill Turn 1: Processed %%d tokens in 1s duration." %% prompt)
            print("Decode Turn 1: Processed %%d tokens" %% count)
            print("Time to first token: 1.2 s")
            print("Prefill Speed: %%d.0 tokens/sec" %% prompt)
            print("Decode Speed: %%s tokens/sec" %% rate)
    elif "exec ./executorch-" in cmd:
        print("EXIT_CODE=%%d" %% et_engine(cmd))
        assert "; gpu_state end; beside_mark; " in cmd and cmd.count("beside_mark;") == 1
        assert "; echo ===ENGINE_STDERR===; cat " in cmd
        print("===ENGINE_STDERR===")
        err = mp(re.search(r"===ENGINE_STDERR===; cat (\\S+)", cmd).group(1))
        sys.stdout.write(open(err).read())
        os.remove(err)
        return 0
    else:
        broken = os.path.join(STATE, "broken_engine")       # "<part of the command> <exit code>": that engine ends so and says nothing
        if os.path.exists(broken) and open(broken).read().split()[0] in cmd:
            print("EXIT_CODE=" + open(broken).read().split()[1])
            return 0
        if "/litert_lm_advanced_main " in cmd and "--input_prompt_file=" in cmd:
            print("I0000 00:00:1.000000 1 litert_lm_lib.cc:1612] Running single-turn conversation")
            print("[thought] " + ON_TASK + "[/thought]")
            print("I0000 00:00:2.000000 1 litert_lm_lib.cc:261] Captured model output: " + ON_TASK)
            print("BenchmarkInfo:")
            if "--speculative_decoding=on" in cmd and not os.path.exists(os.path.join(STATE, "idle_helper")):
                print("  Speculative Decoding (MTP):")
                print("    Acceptance rate:   55.6%% (40 of 72 drafted tokens)")
                print("    Tokens per round:  2.67 (64 emitted)")
        print("Prefill Turn 1: Processed 21 tokens in 100.00ms duration.")
        print("Decode Turn 1: Processed 128 tokens")
        print("Time to first token: 0.42 s")
        print("Prefill Speed: 210.0 tokens/sec")
        print("Decode Speed: %%s tokens/sec" %% d)
    print("EXIT_CODE=0")
    return 0


def endurance(cmd):
    # Scripted DRIVER OUTPUT (never verdicts): the host harness derives
    # decay/slope/degeneracy from these lines exactly as from a real driver.
    spec = json.load(open(os.path.join(STATE, "endurance_script.json")))
    print("ENDURANCE_LOAD " + json.dumps(spec.get("load", {"loadSeconds": 1.5})))
    for t in spec["turns"]:
        print("ENDURANCE_TURN " + json.dumps(t))
    if spec.get("session") is not None:
        print("ENDURANCE_SESSION " + json.dumps(spec["session"]))
    return spec.get("exit", 0)


def lost(flag):
    """The phone leaves the bus under this one command (STATE/<flag> set by the test,
    consumed here): adb ends with an error and no output, as when the Pixel 8a rebooted
    under a running engine (2026-10-07 15:58)."""
    p = os.path.join(STATE, flag)
    if not os.path.exists(p):
        return False
    os.remove(p)
    sys.stderr.write("adb: device offline\\n")
    return True


def shell(cmd):
    # Ignore the sha256sum probe of the driver.
    if "/litert_lm_endurance_main --backend=" in cmd:
        with open(os.path.join(STATE, "endurance_cmd"), "w") as fh:
            fh.write(cmd)
        with open(mp(DEV + "/endurance_err.txt"), "w") as fh:
            if "--backend=cpu" in cmd:
                print("enable_ynnpack: auto", file=fh)
                print("VERBOSE: Replacing 4 out of 4 node(s) with delegate (TfLiteXNNPackDelegate) node, "
                      "yielding 1 partitions for subgraph 0 (decode).", file=fh)
                print("x" * 9000, file=fh)
        return endurance(cmd)
    if cmd == "cat " + DEV + "/endurance_err.txt":
        sys.stdout.write(open(mp(cmd.split()[-1])).read())
        return 0
    if cmd.startswith("tail "):
        p = mp(cmd.split()[-1])
        if os.path.exists(p):
            sys.stdout.write(open(p).read()[-8192:])
        return 0
    if cmd.startswith("getprop"):
        print({"ro.product.model": "FakePhone",
               "ro.build.version.release": "16",
               "ro.build.version.security_patch": "2026-08-05",
               "ro.build.id": "FAKE1.260805.001",
               "ro.build.version.incremental": "4711",
               "ro.soc.model": "FakeSoC",
               "ro.product.device": "fake"}.get(cmd.split()[1], ""))
        return 0
    if "dumpsys thermalservice" in cmd:
        if lost("drop_probe"):
            return 1
        print("Thermal Status: 0")
        return 0
    if "dumpsys battery" in cmd:
        print("  level: 100\\n  status: 2\\n  USB powered: true\\n  temperature: 316")
        return 0
    if "dumpsys power" in cmd:
        # screen state; a campaign changes it by writing STATE/wakefulness
        p = os.path.join(STATE, "wakefulness")
        print("  mWakefulness=" + (open(p).read().strip() if os.path.exists(p) else "Awake"))
        return 0
    if cmd == "settings get global stay_on_while_plugged_in":
        print("0")
        return 0
    if "CPUFREQ" in cmd and "===ENGINE_OUTPUT===" not in cmd:
        # the runner's pre-launch cap probe: name, hardware maximum, cap, CPUs
        caps = probe_caps()
        for name, hw, cpus in POLICIES:
            print("CPUFREQ %%s %%d %%d %%s" %% (name, hw, caps.get(name, hw), cpus))
        return 0
    if "===ENGINE_OUTPUT===" in cmd:
        with open(os.path.join(STATE, "engine_calls"), "a") as fh:
            fh.write("engine shell\\n")
        if lost("drop_engine"):
            return 1
        return engine(cmd)
    m = cmd.startswith("if [ -e ") and re.match(r"if \\[ -e (\\S+) \\]; then sha256sum (\\S+); else echo MISSING; fi$", cmd)
    if m and m.group(1) == m.group(2):
        # run_cell.push_prompt: the prompt's hash, or MISSING (not logged: a test counts
        # only the model files' hashing in sha256sum_log)
        p = mp(m.group(1))
        if not os.path.exists(p):
            print("MISSING")
        else:
            print(hashlib.sha256(open(p, "rb").read()).hexdigest() + "  " + m.group(1))
        return 0
    if cmd.startswith("sha256sum"):
        # every device path named; a stand-in for a real engine file holds the sha256sum
        # the phone would print for it ("sha256=<hex>": the side build's pinned files)
        # (every call logged in STATE/sha256sum_log: a test counts the phone's hashing)
        with open(os.path.join(STATE, "sha256sum_log"), "a") as fh:
            fh.write(cmd + "\\n")
        status = 0
        for arg in cmd.split()[1:]:
            if not arg.startswith(DEV):
                continue
            p = mp(arg)
            if not os.path.exists(p):
                print("sha256sum: " + arg + ": No such file or directory")
                status = 1
                continue
            data = open(p, "rb").read()
            digest = data[7:71].decode() if data.startswith(b"sha256=") else hashlib.sha256(data).hexdigest()
            print(digest + "  " + arg)
        return 0 if ("|| true" in cmd or "; true" in cmd) else status
    if cmd.startswith("stat -c '%%s %%Y' "):
        # run_cell.device_file_state: size and mtime (absent file: nothing), then the
        # <file>.sha256 marker when the command cats it
        p = mp(cmd.split()[4])
        if os.path.exists(p):
            print("%%d %%d" %% (os.path.getsize(p), int(os.path.getmtime(p))))
        if "; cat " in cmd and os.path.exists(p + ".sha256"):
            sys.stdout.write(open(p + ".sha256").read())
        return 0
    if cmd.startswith("echo '") and "' > " + DEV in cmd:
        # run_cell.push_verified writes the <file>.sha256 marker
        text, path = re.match(r"echo '([^']*)' > (\\S+)$", cmd).groups()
        with open(mp(path), "w") as fh:
            fh.write(text + "\\n")
        return 0
    if cmd.startswith("stat -c %%s"):
        p = mp(cmd.split()[-1])
        if not os.path.exists(p):
            print("stat: " + p + ": No such file or directory")
            return 1
        print(os.path.getsize(p))
        return 0
    if cmd.startswith("ls ") and "echo present" in cmd:
        # every `ls <path>` of the && chain must find something (a glob may name it)
        import glob as _g
        paths = [seg.split()[1] for seg in cmd.split("&&") if seg.strip().startswith("ls ")]
        print("present" if all(_g.glob(mp(p)) for p in paths) else "absent")
        return 0
    if cmd.startswith("mkdir -p") and " && ln -sf " in cmd:
        # run_cell.side_model_path: a side build's link to the pushed model, in the build's dir
        mk, ln = cmd.split(" && ")
        os.makedirs(mp(mk.split()[-1]), exist_ok=True)
        src, dst = ln.split()[-2:]
        if os.path.lexists(mp(dst)):
            os.remove(mp(dst))
        os.symlink(mp(src), mp(dst))
        return 0
    if cmd.startswith("mkdir -p") and "touch" in cmd:
        mk, touch = cmd.split("&&")
        os.makedirs(mp(mk.split()[-1]), exist_ok=True)
        open(mp(touch.split()[-1]), "w").close()
        return 0
    if cmd.startswith("mkdir"):
        os.makedirs(mp(cmd.split()[-1]), exist_ok=True)
        return 0
    if cmd.startswith("rm -rf "):
        for path in cmd.split()[2:]:
            shutil.rmtree(mp(path), ignore_errors=True)
        return 0
    if cmd.startswith("rm -f "):
        import glob as _g
        for pat in cmd.split()[2:]:
            for p in _g.glob(mp(pat)):
                os.remove(p)
        return 0
    sys.stderr.write("fake-adb: unhandled shell: " + cmd + "\\n")
    return 1


def main(argv):
    if argv and argv[0] == "-s":
        argv = argv[2:]
    if not argv:
        return 0
    if argv[0] == "wait-for-device":
        return 0
    if argv[0] == "get-serialno":
        print("FAKESELF")
        return 0
    if argv[0] == "push":
        dst = mp(argv[2])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(argv[1], dst)
        with open(os.path.join(STATE, "push_log"), "a") as fh:
            fh.write(argv[2] + "\\n")
        print("1 file pushed")
        return 0
    if argv[0] == "shell":
        return shell(" ".join(argv[1:]))
    if argv[0] == "exec-out":  # streaming path (endurance driver)
        return shell(" ".join(argv[1:]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

# Scripted replies of the fake two-iteration engine (context-prompt cells): the
# runner's text check (parsers.text_integrity, on by default) passes the first
# and flags the second text-off-task-screen — the engine output is scripted, the
# verdict is the real screen's.
ON_TASK = ("Running on-device AI means the phone answers without a network: replies stay "
           "local, private data never leaves the handset, and the assistant keeps working "
           "offline on a plane or in a tunnel.")
OFF_TASK = ("Please share the document you want summarised and the questions you have about "
            "it, and I will answer each of them in order with short explanations.")

# A llama.cpp side build's consoles, the forms of the 2026-10-07 Galaxy S26 smoke of
# b11469-snapdragon (Qwen3 0.6B Q4_K_M): llama-bench -o json on HTP0, verbatim from its first line to the JSON's
# end — the Hexagon registry's "FASTRPC_GET_DOMAINS[0]" line comes before the array — and
# the chat tool's device lines at -lv 4 per device, timestamp prefixes included.
BENCH_HTP0 = """ggml_opencl: selected platform: 'QUALCOMM Snapdragon(TM)'

ggml_opencl: device: 'QUALCOMM Adreno(TM) 840 (OpenCL 3.0 Adreno(TM) 840)'
ggml_opencl: default device: 'QUALCOMM Adreno(TM) 840 (OpenCL 3.0 Adreno(TM) 840)'
ggml-hex: Loading driver libcdsprpc.so
ggml-hex: FASTRPC_GET_DOMAINS[0]: type 1 id 1000 name 'nsp1000' status 1 instance-id 0
ggml-hex: using CDSP domain: instance-id 0 id 1000 name 'nsp1000'
ggml-hex: Hexagon backend (experimental) : allocating new registry : ndev 1
ggml-hex: Hexagon Arch version v81, DMA64 enabled
ggml-hex: device 0: HTP0 (phys=0, virt=0, domain=nsp1000:1000)
[
  {
    "build_commit": "ad2156533",
    "build_number": 11469,
    "cpu_info": "CPU",
    "gpu_info": "QUALCOMM Adreno(TM) 840, Hexagon",
    "backends": "OpenCL,HTP",
    "model_filename": "/data/local/tmp/llmbench/models/unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf",
    "model_type": "qwen3 0.6B Q4_K - Medium",
    "model_size": 390753280,
    "model_n_params": 596049920,
    "n_batch": 2048,
    "n_ubatch": 512,
    "n_threads": 4,
    "cpu_mask": "0x0",
    "cpu_strict": false,
    "poll": 50,
    "type_k": "f16",
    "type_v": "f16",
    "n_gpu_layers": 99,
    "n_cpu_moe": 0,
    "split_mode": "layer",
    "main_gpu": 0,
    "no_kv_offload": false,
    "flash_attn": -1,
    "devices": "HTP0",
    "tensor_split": "0.00",
    "tensor_buft_overrides": "none",
    "load_mode": "auto",
    "lazy_mode": "auto",
    "embeddings": false,
    "no_op_offload": 0,
    "no_host": false,
    "repack": true,
    "fit_target": 0,
    "fit_min_ctx": 0,
    "n_prompt": 1024,
    "n_gen": 0,
    "n_depth": 0,
    "test_time": "2026-10-07T13:22:48Z",
    "avg_ns": 244490000,
    "stddev_ns": 6713945,
    "avg_ts": 4190.935295,
    "stddev_ts": 119.484661,
    "samples_ns": [ 232482552, 247277500, 247561406, 247672552, 247455990 ],
    "samples_ts": [ 4404.63, 4141.1, 4136.35, 4134.49, 4138.11 ]
  },
  {
    "build_commit": "ad2156533",
    "build_number": 11469,
    "cpu_info": "CPU",
    "gpu_info": "QUALCOMM Adreno(TM) 840, Hexagon",
    "backends": "OpenCL,HTP",
    "model_filename": "/data/local/tmp/llmbench/models/unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf",
    "model_type": "qwen3 0.6B Q4_K - Medium",
    "model_size": 390753280,
    "model_n_params": 596049920,
    "n_batch": 2048,
    "n_ubatch": 512,
    "n_threads": 4,
    "cpu_mask": "0x0",
    "cpu_strict": false,
    "poll": 50,
    "type_k": "f16",
    "type_v": "f16",
    "n_gpu_layers": 99,
    "n_cpu_moe": 0,
    "split_mode": "layer",
    "main_gpu": 0,
    "no_kv_offload": false,
    "flash_attn": -1,
    "devices": "HTP0",
    "tensor_split": "0.00",
    "tensor_buft_overrides": "none",
    "load_mode": "auto",
    "lazy_mode": "auto",
    "embeddings": false,
    "no_op_offload": 0,
    "no_host": false,
    "repack": true,
    "fit_target": 0,
    "fit_min_ctx": 0,
    "n_prompt": 0,
    "n_gen": 256,
    "n_depth": 0,
    "test_time": "2026-10-07T13:22:49Z",
    "avg_ns": 3316229592,
    "stddev_ns": 15315119,
    "avg_ts": 77.197416,
    "stddev_ts": 0.355374,
    "samples_ns": [ 3312565207, 3306181666, 3320475363, 3340468957, 3301456769 ],
    "samples_ts": [ 77.2815, 77.4307, 77.0974, 76.6359, 77.5415 ]
  }
]
"""
SIDE_LINES = {
    "HTP0": [
        "0.00.029.081 I ggml_opencl: selected platform: 'QUALCOMM Snapdragon(TM)'",
        "0.00.030.004 I ",
        "ggml_opencl: device: 'QUALCOMM Adreno(TM) 840 (OpenCL 3.0 Adreno(TM) 840)'",
        "0.00.032.064 I ggml-hex: FASTRPC_GET_DOMAINS[0]: type 1 id 1000 name 'nsp1000' status 1 instance-id 0",
        "0.00.032.096 I ggml-hex: Hexagon Arch version v81, DMA64 enabled",
        "0.00.032.097 I ggml-hex: device 0: HTP0 (phys=0, virt=0, domain=nsp1000:1000)",
        "0.00.439.366 I llama_prepare_model_devices: using device HTP0 (Hexagon) (unknown id) - 0 MiB free",
        "0.00.573.759 I load_tensors: offloaded 29/29 layers to GPU",
        "0.00.573.762 I load_tensors:          CPU model buffer size =   121.71 MiB",
        "0.00.573.763 I load_tensors:         HTP0 model buffer size =   406.58 MiB",
    ],
    "GPUOpenCL": [
        "0.00.025.781 I ggml_opencl: selected platform: 'QUALCOMM Snapdragon(TM)'",
        "0.00.026.571 I ",
        "ggml_opencl: device: 'QUALCOMM Adreno(TM) 840 (OpenCL 3.0 Adreno(TM) 840)'",
        "0.00.028.445 I ggml-hex: Hexagon Arch version v81, DMA64 enabled",
        "0.00.444.410 I llama_prepare_model_devices: using device GPUOpenCL (QUALCOMM Adreno(TM) 840) (unknown id) - 4537 MiB free",
        "0.00.546.924 I ggml_opencl: kernel cache enabled at '/data/local/tmp/llmbench/engines/b11469-snapdragon/clcache'",
        "0.18.287.803 I load_tensors: offloaded 29/29 layers to GPU",
        "0.18.287.808 I load_tensors:          CPU model buffer size =   121.71 MiB",
        "0.18.287.810 I load_tensors:       OpenCL model buffer size =   372.75 MiB",
        "0.19.671.103 I ggml_opencl: OpenCL driver: OpenCL 3.0 QUALCOMM build: 0842.19.8 Compiler E031.50.19.18",
    ],
}
# The LiteRT-LM NPU build's console before its reply: the forms of the self-built
# litert_lm_advanced_main (LiteRT-LM main of 2026-08-21) on the Galaxy S26 — the settings echo
# of its runs with the hardware KV-cache update off (2026-09-08), the registry, dispatch and
# DispatchDelegate lines of its AOT benchmark runs (2026-08-23), both on Gemma 3 270M bundles
# — with this model and the runner's engines dir in the
# paths. LiteRT logs the NPU's registration failure for every environment after the first
# one: a healthy run has it.
NPU_ENG = "/data/local/tmp/llmbench/engines/main-20260821-selfbuilt"
NPU_LINES = [
    "WARNING: All log messages before absl::InitializeLog() is called are written to STDERR",
    "I0000 00:00:1787447197.028690   26280 litert_lm_lib.cc:499] Choose backend: npu",
    "I0000 00:00:1787447197.028842   26280 litert_lm_lib.cc:652] executor_settings: backend: NPU",
    "backend_config:",
    "enable_neon_for_npu_greedy_sampling: true",
    "use_hw_masking_for_npu: true",
    "use_hw_cache_update_for_npu: false",
    "enable_npu_debug_logging: false",
    "",
    "max_tokens: 0",
    "litert_dispatch_lib_dir: " + NPU_ENG,
    "model_assets: model_path: /data/local/tmp/llmbench/models/Qwen_Qwen3-0.6B_model_qualcomm_SM8850.litertlm",
    "INFO: [environment.cc:36] Creating LiteRT environment with options",
    "INFO: [accelerator_registry.cc:54] RegisterAccelerator: ptr=0xb400007b8f206890, name=NpuAccelerator",
    "INFO: [npu_registry.cc:30] NPU accelerator registered.",
    "WARNING: [gpu_registry.cc:131] GPU accelerator could not be loaded and registered.",
    "INFO: [accelerator_registry.cc:54] RegisterAccelerator: ptr=0xb400007b8f2064d0, name=CpuAccelerator",
    "INFO: [cpu_registry.cc:75] XNNPACK CPU accelerator registered.",
    "INFO: [environment.cc:36] Creating LiteRT environment with options",
    "WARNING: [npu_registry.cc:34] NPU accelerator could not be loaded and registered: "
    "kLiteRtStatusErrorInvalidArgument.",
    'I0000 00:00:1787447197.035488   26280 llm_litert_npu_compiled_model_executor.cc:1892] Detected NPU '
    'prefill size: 128 (signature "prefill_128").',
    "INFO: [litert_dispatch.cc:159] Loading shared library: " + NPU_ENG + "/libLiteRtDispatch_Qualcomm.so",
    "INFO: [common.h:160] ",
    "",
    "+------------------------------------------+",
    "|              ::qnn::Options              |",
    "+------------------------------------------+",
    "[GENERAL]",
    "  LogLevel                 : Off(0)",
    "  BackendType              : Htp(2)",
    "VERBOSE: Replacing 1 out of 1 node(s) with delegate (DispatchDelegate) node, yielding 1 partitions "
    "for subgraph 0 (prefill_128).",
    "INFO: [context_binary_info.cc:112] Found qnn graph: qnn_partition_0",
    "INFO: [litert_dispatch_device_context.cc:248] Creating new QNN context for bytecode 0x797af997b0 "
    "(size 282300416)",
    "VERBOSE: Replacing 1 out of 1 node(s) with delegate (DispatchDelegate) node, yielding 1 partitions "
    "for subgraph 1 (decode).",
    "INFO: [litert_dispatch_device_context.cc:243] Reusing cached QNN context for bytecode 0x797af997b0 "
    "(size 282300416)",
    "I0000 00:00:1787447197.907000   26280 litert_lm_lib.cc:856] Creating conversation",
]
# what the runner keeps of them: conditions.backendRegistered of a LiteRT-LM NPU launch
NPU_REGISTERED = [
    "Choose backend: npu", "executor_settings: backend: NPU", "use_hw_cache_update_for_npu: false",
    "litert_dispatch_lib_dir: " + NPU_ENG, "RegisterAccelerator: ptr=<addr>, name=NpuAccelerator",
    "NPU accelerator registered.", "Loading shared library: " + NPU_ENG + "/libLiteRtDispatch_Qualcomm.so",
    "BackendType : Htp(2)",
    "Replacing 1 out of 1 node(s) with delegate (DispatchDelegate) node, yielding 1 partitions for "
    "subgraph 0 (prefill_128).",
    "Creating new QNN context for bytecode <addr> (size 282300416)",
    "Replacing 1 out of 1 node(s) with delegate (DispatchDelegate) node, yielding 1 partitions for "
    "subgraph 1 (decode)."]
# The key layout of a CPU llama.cpp record (no backend=) as the runner wrote it at 3d5655c,
# before the side builds: top-level keys and one level below, in order — a legacy cell, and
# a round-mode launch. The side-build wiring must not move a key of the CPU arm. Keys
# added on purpose: provenance.modelShaSource at the end (2026-10-15, push_verified),
# conditions.thinking after conditions.chatMode (2026-10-19, thinking per model family),
# conditions.cpuSetupForm and engineCommand after conditions.cpuAffinity in every record (2026-12-23, the threads), and
# conditions.engineParts after conditions.exitCode (2026-12-23, the files its CPU part came from), and
# the pair witnesses model.bytes and metrics.firstEver (device.serialSha256, present only
# under --serial, is left out by key_layout), and the battery's temperature and the wait for the
# clock ceilings after conditions.thermalRawStatusFinal (2026-12-23).
CPU_LLAMA_KEYS = {
    "legacy": "schemaVersion id runtime engineVersion engineArtifact model.id model.quantization "
              "model.file model.sha256 model.bytes task timestamp device.modelIdentifier device.systemName "
              "device.systemVersion device.securityPatch device.systemBuild device.soc device.product device.batteryLevel "
              "device.batteryState conditions.sampler conditions.cpuAffinity conditions.cpuSetupForm conditions.engineCommand conditions.cpusAllowedList "
              "conditions.cpuMaxFreqMHz conditions.memoryParts conditions.contextTokens conditions.chatMode conditions.thinking "
              "conditions.thermalRawStatus conditions.thermalRawStatusFinal "
              "conditions.batteryTemperatureInitialC conditions.batteryTemperatureFinalC conditions.clockWait "
              "conditions.screen conditions.screenSource conditions.stayOnWhilePluggedIn conditions.elapsedSeconds "
              "conditions.exitCode conditions.engineParts conditions.threads conditions.threadsChosenBy metrics.promptTokensPerSecond metrics.decodeTokensPerSecond "
              "metrics.coldRun metrics.harnessStamp metrics.initialThermalState metrics.finalThermalState "
              "metrics.memoryMedianResidentMB metrics.memoryPeakResidentMB metrics.firstEver provenance.rawLog "
              "provenance.harness provenance.rssBasis provenance.modelShaSource".split(),
    "round": "schemaVersion id runtime engineVersion engineArtifact model.id model.quantization "
             "model.file model.sha256 model.bytes task timestamp device.modelIdentifier device.systemName "
             "device.systemVersion device.securityPatch device.systemBuild device.soc device.product device.batteryLevel "
             "device.batteryState conditions.sampler conditions.cpuAffinity conditions.cpuSetupForm conditions.engineCommand conditions.cpusAllowedList "
             "conditions.cpuMaxFreqMHz conditions.memoryParts conditions.contextTokens conditions.chatMode conditions.thinking "
             "conditions.thermalRawStatus conditions.thermalRawStatusFinal "
             "conditions.batteryTemperatureInitialC conditions.batteryTemperatureFinalC conditions.clockWait "
             "conditions.screen conditions.screenSource conditions.elapsedSeconds conditions.exitCode conditions.engineParts conditions.threads conditions.threadsChosenBy "
             "conditions.roundIndex conditions.launchIndex conditions.launchID conditions.elapsedScope "
             "conditions.stateAndMemoryScope conditions.batteryLevelFinal conditions.thermalGateTimedOut "
             "conditions.thermalGateTimeoutNonNominal conditions.initialThermalNonNominal "
             "conditions.outputTokenBudget conditions.invalidDecodeCount "
             "conditions.protocolFlags conditions.iterationIndex conditions.regime "
             "metrics.promptTokensPerSecond metrics.decodeTokensPerSecond metrics.coldRun "
             "metrics.harnessStamp metrics.initialThermalState metrics.finalThermalState "
             "metrics.memoryMedianResidentMB metrics.memoryPeakResidentMB metrics.firstEver provenance.rawLog "
             "provenance.harness provenance.rssBasis provenance.modelShaSource".split(),
}
for _keys in CPU_LLAMA_KEYS.values():  # and what the command says of a second model (run_cell.GUESSING_OFF)
    _keys.insert(_keys.index("conditions.exitCode"), "conditions.speculativeDecoding")
    _keys.insert(_keys.index("conditions.iterationIndex" if "conditions.iterationIndex" in _keys else "metrics.promptTokensPerSecond"),
                 "conditions.engineSettings")


def key_layout(rec):
    """A record's keys, top level and one level below, in order ("conditions.screen")."""
    out = []
    for k, v in rec.items():
        if k == "unit":    # like serialSha256, only when the phone is known
            continue
        out += [f"{k}.{sub}" for sub in v if sub != "serialSha256"] if isinstance(v, dict) else [k]
    return out


def check_llama_layout(got, n, form, payload=()):
    """The CPU llama.cpp arm's records (n of them) keep 3d5655c's key layout: a legacy cell's (campaigns A and N, the latter
    beside side-build cells) and a round launch's (the round campaign's anchor): nothing of the side-build wiring reaches a
    row without backend=. payload: what campaign A's launches say besides, their place in the round and the rest before them; an
    anchor says none."""
    layouts, keys = [key_layout(r) for _, r in got], CPU_LLAMA_KEYS[form]
    at = keys.index("conditions.threadsChosenBy") + 1
    wanted = keys[:at] + list(payload) + keys[at:]
    ok(len(layouts) == n and all(k == wanted for k in layouts),
       f"{n} CPU llama.cpp {form} record(s): the key layout of 3d5655c (got {[k for k in layouts if k != wanted][:1]})")


_fails = []


def ok(cond, msg):
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


def run_campaign(env, cells_path):
    return subprocess.call(
        [sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"),
         cells_path], env=env)


def run_campaign_out(env, cells_path):
    """run_campaign, its output kept (and echoed) -> (exit code, output)."""
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"), cells_path],
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    sys.stdout.write(p.stdout)
    return p.returncode, p.stdout


def records(out_dir, prefix):
    files = sorted(f for f in glob.glob(os.path.join(out_dir, prefix + "*.json")))
    return [(f, json.load(open(f))) for f in files]


GPU_DYNAMIC_LINE = "INFO: [gpu_registry.cc:138] Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered."
GPU_STATIC_LINE = "INFO: [gpu_registry.cc:121] Statically linked GPU accelerator registered."


def check_hub_blob_sha():
    """run_cell.hub_blob_sha: a hub-cache LFS blob is named by its sha256 (models--*/blobs/<sha256>, reached
    through the snapshot's link); that name counts also when the blob is a link into the store all repos
    share, whose own names are another hash (blobs/<2 hex>/<name>); a small file's git-sha1 blob and a
    64-hex name outside a blobs dir (a side-loaded file) are hashed instead (None)."""
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import run_cell
    top = tempfile.mkdtemp(prefix="hub-blob-sha-")
    try:
        data = b"weights"
        sha, sha1 = hashlib.sha256(data).hexdigest(), hashlib.sha1(data).hexdigest()
        store = hashlib.sha256(b"a hash of another kind").hexdigest()
        old, new = (os.path.join(top, "hub", "models--org--" + n) for n in ("old", "new"))
        for repo in (old, new):
            os.makedirs(os.path.join(repo, "blobs"))
            os.makedirs(os.path.join(repo, "snapshots", "r1"))
        for path in (os.path.join(old, "blobs", sha), os.path.join(old, "blobs", sha1),
                     os.path.join(top, "hub", "blobs", store[:2], store), os.path.join(top, "side", sha)):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(data)
        os.symlink(os.path.join("..", "..", "blobs", sha), os.path.join(old, "snapshots", "r1", "m.gguf"))
        os.symlink(os.path.join("..", "..", "blobs", sha1), os.path.join(old, "snapshots", "r1", "config.json"))
        os.symlink(os.path.join("..", "..", "blobs", store[:2], store), os.path.join(new, "blobs", sha))
        os.symlink(os.path.join("..", "..", "blobs", sha), os.path.join(new, "snapshots", "r1", "n.gguf"))
        got = [run_cell.hub_blob_sha(p) for p in (os.path.join(old, "snapshots", "r1", "m.gguf"),
                                                  os.path.join(new, "snapshots", "r1", "n.gguf"),
                                                  os.path.join(old, "snapshots", "r1", "config.json"),
                                                  os.path.join(top, "side", sha))]
    finally:
        shutil.rmtree(top)
    ok(got == [sha, sha, None, None],
       f"hub blob sha: the name of the repo's blob is the sha256, never the name of the shared store's file it "
       f"leads to; a git-sha1 blob and a 64-hex file outside a blobs dir are hashed ({got})")


def check_gpu_accelerator_parser():
    """parsers.litert_gpu_accelerator on synthetic engine output (the forms of the Galaxy S26 logs of
    2026-10-20, 2026-10-26, 2026-11-02 and 2026-11-03): the GPU accelerator's provenance a LiteRT-LM GPU
    record carries (conditions.gpuAccelerator / gpuAcceleratorLine)."""
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import parsers
    head = "VmRSS:\t  520000 kB\n===ENGINE_OUTPUT===\n"
    attempt = "INFO: [gpu_registry.cc:130] Attempting to load GPU accelerator(libLiteRtGpuAccelerator.so)."
    cases = [
        ("dynamic", head + attempt + "\n" + GPU_DYNAMIC_LINE + "\nINFO: [cpu_registry.cc:73] XNNPACK CPU accelerator registered.",
         ("prebuilt-dynamic", GPU_DYNAMIC_LINE)),
        ("static", head + GPU_STATIC_LINE + "\n" + GPU_STATIC_LINE, ("static-source", GPU_STATIC_LINE)),
        ("neither", head + "INFO: [cpu_registry.cc:73] XNNPACK CPU accelerator registered.", ("unknown", None)),
        ("a failed load", head + attempt, ("unknown", None)),
        ("both", head + GPU_STATIC_LINE + "\n" + GPU_DYNAMIC_LINE,
         ("unknown", GPU_STATIC_LINE + " | " + GPU_DYNAMIC_LINE)),
        ("another file", head + GPU_DYNAMIC_LINE.replace("libLiteRtGpuAccelerator", "libLiteRtOpenClAccelerator"),
         ("unknown", GPU_DYNAMIC_LINE.replace("libLiteRtGpuAccelerator", "libLiteRtOpenClAccelerator"))),
        # v0.20.0-pregpu: litert-gpu 2.4.0's CL/GL accelerator, loaded after the absent libLiteRtGpuAccelerator.so
        ("the CL/GL file", head + attempt + "\n" + GPU_DYNAMIC_LINE.replace("libLiteRtGpuAccelerator", "libLiteRtClGlAccelerator"),
         ("prebuilt-dynamic", GPU_DYNAMIC_LINE.replace("libLiteRtGpuAccelerator", "libLiteRtClGlAccelerator"))),
        ("a static line before the engine output", GPU_STATIC_LINE + "\n" + head + GPU_DYNAMIC_LINE,
         ("prebuilt-dynamic", GPU_DYNAMIC_LINE)),
        ("no marker, blanks folded", "  INFO:  [gpu_registry.cc:121]   Statically linked GPU accelerator registered.  ",
         ("static-source", GPU_STATIC_LINE)),
        ("no text", "", ("unknown", None)),
    ]
    for name, text, want in cases:
        got = parsers.litert_gpu_accelerator(text)
        ok(got == want, f"gpu accelerator parser, {name}: {want} (got {got})")

    # the Windows forms of a launch's identity lines (LiteRT-LM v0.19.0 on a Core Ultra 386H + RTX 5080 Laptop)
    adapter = ("Selected adapter: NVIDIA GeForce RTX 5080 Laptop GPU, arch=blackwell, vendor=nvidia, "
               "backend=Direct3D 12, adapterType=Discrete GPU")
    lines = parsers.litert_side_lines(
        "I0000 00:00:1793876263.686542 21104 litert_lm_lib.cc:728] Choose backend: gpu\n"
        "RegisterAccelerator: ptr=000002773460AAF0, name=GPU WebGPU\n"
        "I0000 00:00:1793876268.923325 21104 environment.cc:526] " + adapter + "\n")
    ok(lines == ["Choose backend: gpu", "RegisterAccelerator: ptr=<addr>, name=GPU WebGPU", adapter],
       f"windows side lines: a pointer without 0x folds, the adapter line is kept (got {lines})")
    npu_head = ("I0000 00:00:1793876323.0 8388 litert_lm_lib.cc:728] Choose backend: npu\n"
                "RegisterAccelerator: ptr=000001C4D6DD87A0, name=NpuAccelerator\n"
                "INFO: [litert_dispatch.cc:208] Loading shared library: C:/x/LiteRtDispatch.dll\n")
    on_npu = "INFO: [invocation_context.cc:297] OpenVINO partition '(unnamed)' using device: NPU\n"
    on_cpu = on_npu.replace("device: NPU", "device: CPU")
    ok(parsers.litert_npu_registered(parsers.litert_npu_lines(npu_head + on_npu)),
       "windows npu lines: the partition on the NPU registers the launch")
    ok(not parsers.litert_npu_registered(parsers.litert_npu_lines(npu_head + on_cpu)),
       "windows npu lines: a partition on another device does not")
    ok(not parsers.litert_npu_registered(parsers.litert_npu_lines(npu_head)),
       "windows npu lines: the dispatch loaded and no partition does not")


def check_pair_witness_helpers():
    """run_cell's pure helpers behind the pair gate's witnesses: BENCH_RESERVATION's parsing,
    BENCH_ACCURACY_WITNESS's loading and lookup, llama-bench's context per launch phase."""
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import run_cell

    def refused(function, arg):
        try:
            function(arg)
        except ValueError:
            return True
        return False

    start, end = "2026-12-11T14:00:00Z", "2026-12-11T16:00:00Z"
    ok(run_cell.parse_reservation(f"{start}/{end}") == {"startedAt": start, "endedAt": end}
       and run_cell.parse_reservation(None) is None,
       "reservation: <startedAt>/<endedAt> parsed, an unset variable gives none")
    bad = ["", start, f"{start}/{end}/{end}", f"{end}/{start}", f"{start}/{start}", f"{start}/soon",
           f"2026-12-11T14:00:00+00:00/{end}", f"2026-12-11T14:00:00/{end}", f"2026-12-1T14:00:00Z/{end}",
           f"2026-13-11T14:00:00Z/{end}", f" {start}/{end}"]
    passed = [value for value in bad if not refused(run_cell.parse_reservation, value)]
    ok(not passed, f"reservation: malformed values refused (accepted: {passed})")

    top = tempfile.mkdtemp(prefix="accuracy-witness-")
    try:
        path = os.path.join(top, "accuracy.json")
        score = {"yardstick": "greedy", "score": 2, "n": 3}
        good = {"reference_model_sha256": "c" * 64, "scores": {"a" * 64: score}}

        def load(content):
            with open(path, "w") as fh:
                fh.write(content if isinstance(content, str) else json.dumps(content))
            return run_cell.load_accuracy_witness(path)

        witness = load(good)
        ok(run_cell.record_accuracy(witness, "a" * 64) == {"reference_model_sha256": "c" * 64, **score}
           and run_cell.record_accuracy(witness, "b" * 64) is None
           and run_cell.record_accuracy(None, "a" * 64) is None,
           "accuracy: the model's score with the reference sha; nothing for an unlisted model or no file")
        bad = ["not json", [], {"scores": {}}, dict(good, reference_model_sha256="c" * 63),
               dict(good, scores=[]), dict(good, scores={"short": score}),
               dict(good, scores={"a" * 64: None})]
        bad += [dict(good, scores={"a" * 64: dict(score, **change)}) for change in
                ({"yardstick": ""}, {"yardstick": 1}, {"score": "2"}, {"score": True}, {"score": 4},
                 {"score": -1}, {"n": 0, "score": 0}, {"n": 3.0})]
        passed = [content for content in bad if not refused(load, content)]
        ok(not passed, f"accuracy: malformed files refused (accepted: {passed})")
        ok(refused(run_cell.load_accuracy_witness, os.path.join(top, "absent.json")),
           "accuracy: an absent file refused")
    finally:
        shutil.rmtree(top)

    task = "native-benchmark-1024x256"
    got = [run_cell.llama_bench_context(task, phase) for phase in (None, "prefill", "decode")]
    ok(got == [1024, 1024, 1280], f"llama-bench context: max(P, D), P, P + D (got {got})")
    got = run_cell.llama_bench_context("native-benchmark-128x512")
    ok(got == 512, f"llama-bench context, both tests in one process with D > P: D (got {got})")
    ok(run_cell.LLAMA_BENCH_CONTEXT_BASIS == "llama-bench n_prompt + n_gen + n_depth (largest test)",
       "llama-bench context basis: the string every recorded llama-bench row carries, unchanged (scripts/pair.py "
       "reads it from parsers.py)")

    # --regime warm (2026-12-12): the cold native-benchmark command keeps its bytes (the literal below is the
    # command before the option existed); warm is the same command with --num_iterations=2 appended
    cold_cmd = ("./litert_lm_advanced_main --backend=gpu --model_path=/m --benchmark --benchmark_prefill_tokens=1024 "
                "--benchmark_decode_tokens=256 --async=false --max_num_tokens=2048")
    off = " --speculative_decoding=off"  # run_cell.GUESSING_OFF for both native commands
    got = [run_cell.engine_command("litert-lm", "gpu", "/m", task, None, None, None, 2048, regime=regime)[0]
           for regime in ("cold", "warm")]
    ok(got == [cold_cmd + off, cold_cmd + " --num_iterations=2" + off]
       and run_cell.engine_command("litert-lm", "gpu", "/m", task, None, None, None, 2048)[0] == cold_cmd + off,
       f"regime: cold (the default) unchanged, warm adds --num_iterations=2 (got {got})")
    side = run_cell.engine_command("litert-lm", "cpu", "/m", task, None, None, None, 2048, engine_dir="/e",
                                   ynnpack=True, regime="warm")[0]
    ok(side.endswith("--max_num_tokens=2048 --enable_ynnpack=true --num_iterations=2" + off) and side.startswith("/e/"),
       f"regime warm on a cpu side build with YNNPACK: the build's command, the flag last (got {side!r})")
    refused = []
    for runtime, backend, row in (("litert-lm", "npu", task), ("llama.cpp", "gpu", task),
                                  ("litert-lm", "gpu", "short-chat"), ("executorch", "xnnpack", "short-chat")):
        try:
            run_cell.engine_command(runtime, backend, "/m", row, "/p", 128, None, None, engine_dir="/e", regime="warm")
        except SystemExit as error:
            refused.append("--regime warm is a litert-lm native-benchmark" in str(error))
    ok(refused == [True] * 4, f"regime warm refused off a litert-lm cpu / gpu or an onnxruntime-genai or executorch native-benchmark row (got {refused})")
    stems = [run_cell.capture_stem("litert-lm", "gpu", "m/l", task, regime=regime) for regime in ("cold", "warm")]
    ok(stems == ["litert-lm-gpu_m_l_" + task, "litert-lm-gpu_m_l_" + task + "__warm"],
       f"capture stem: cold unchanged, warm apart from it (got {stems})")
    import run_campaign
    # Literal CPU defaults before ynnpack=, including the side build's cache namespace.
    native = cold_cmd.replace("--backend=gpu", "--backend=cpu")
    for name, ctx, regime, command in (
            # short-chat runs advanced_main since v0.21.0 (main stops a thinking model before it prints)
            ("short-chat", None, "cold", "./litert_lm_advanced_main --backend=cpu --model_path=/m "
             "--input_prompt_file=/p --max_output_tokens=128 --num_iterations=1 --async=false --benchmark "
             "--benchmark_prefill_tokens=0 --benchmark_decode_tokens=0 --use_session=false"),
            ("long-context-1024-gen256", 2048, "cold", "./litert_lm_advanced_main --backend=cpu --model_path=/m "
             "--input_prompt_file=/p --max_num_tokens=2048 --max_output_tokens=256 --num_iterations=2 "
             "--async=false --benchmark --benchmark_prefill_tokens=0 --benchmark_decode_tokens=0 --use_session=false"),
            (task, 2048, "cold", native), (task, 2048, "warm", native + " --num_iterations=2")):
        for tag in (None, "v0.21.0"):
            engine = f"{run_cell.ENGINES_DIR}/{tag}" if tag else None
            cmd = run_cell.engine_command("litert-lm", "cpu", "/m", name, "/p", 256 if ctx else 128, None, ctx,
                                          engine_dir=engine, regime=regime)[0]
            arm = run_cell.arm_name("litert-lm", "cpu")
            stem = run_cell.capture_stem("litert-lm", "cpu", "m/l", name, "m", ctx, regime=regime)
            extra = "__ctx2048_file" + hashlib.sha256(b"m").hexdigest() if name.startswith("long-") else ""
            marker = ".v0.21.0.sidecache" if tag else ""
            ok(cmd == (engine or ".") + command[1:] + off and arm == "litert-lm-cpu"
               and stem == "litert-lm-cpu_m_l_" + name + extra + ("__warm" if regime == "warm" else "")
               and run_cell.litert_marker("/m", arm, tag) == f"{run_cell.DEV_DIR}/markers/m.cpu{marker}.cachebuilt",
               f"default CPU command, arm, capture and marker unchanged ({tag}, {name}, {regime})")

    with tempfile.TemporaryDirectory() as out:
        for name in (stems[0] + "_2026-12-12T00-00-00_run1.json", stems[1] + "_2026-12-12T00-00-01_run1.json"):
            open(os.path.join(out, name), "w").close()
        cells = {regime: {"runtime": "litert-lm", "model_id": "m/l", "task": task,
                          "opts": {"backend": "gpu", **({"regime": "warm"} if regime == "warm" else {})}}
                 for regime in ("cold", "warm")}
        got = {regime: [os.path.basename(p) for p in run_campaign.cell_records(cell, out)]
               for regime, cell in cells.items()}
    ok(got == {"cold": [stems[0] + "_2026-12-12T00-00-00_run1.json"],
               "warm": [stems[1] + "_2026-12-12T00-00-01_run1.json"]},
       f"cell_records: a cold cell never reads the warm captures of the same cell, nor the reverse (got {got})")


# A driver asks adb a few thousand things. With this file on PYTHONPATH as sitecustomize.py the same script answers inside the
# driver's process: what subprocess.run and check_output give back is the same, and no program is started for it. Popen (the
# endurance driver's stream) and any option this does not know start the real script.
ADB_INSIDE = """import io, marshal, subprocess, sys, types

with open(%(script)r, "rb") as fh:
    CODE = marshal.loads(fh.read()[16:])
start = subprocess.run
KNOWN = {"capture_output", "stdout", "stderr", "text", "errors", "encoding", "timeout", "check"}


def run(args, **kw):
    if not (isinstance(args, list) and args and args[0] == "adb" and kw.keys() <= KNOWN and kw.get("text")
            and {kw.get("stdout"), kw.get("stderr")} <= {None, subprocess.PIPE}):
        return start(args, **kw)
    out, err = io.StringIO(), io.StringIO()
    names = {"__name__": "adb", "print": lambda *a, file=None, **k: print(*a, file=file or out, **k)}
    exec(CODE, names)
    names["sys"] = types.SimpleNamespace(stdout=out, stderr=err)
    rc = names["main"](args[1:])
    kept = [f.getvalue() if kw.get("capture_output") or kw.get(n) else None for n, f in (("stdout", out), ("stderr", err))]
    for text, own, f in zip(kept, (sys.stdout, sys.stderr), (out, err)):
        if text is None:
            own.write(f.getvalue())
            own.flush()
    if kw.get("check") and rc:
        raise subprocess.CalledProcessError(rc, args, *kept)
    return subprocess.CompletedProcess(args, rc, *kept)


subprocess.run = run
"""
_phones = []


def phone(started):
    """A made-up phone in a temp dir of its own and the environment the drivers meet it in. started: adb is a program that the
    drivers start for every command; else it answers inside them (ADB_INSIDE)."""
    tmp = tempfile.mkdtemp(prefix="android-lane-selftest-")
    _phones.append(tmp)
    state = os.path.join(tmp, "state")
    dev = os.path.join(state, "dev")
    bin_dir = os.path.join(tmp, "bin")
    raw_root = os.path.join(tmp, "raw")
    for d in (dev, bin_dir, raw_root):
        os.makedirs(d)

    # compiled once and started without site-packages
    adb = os.path.join(bin_dir, "adb")
    body = os.path.join(tmp, "fake_adb.py")
    with open(body, "w") as fh:
        fh.write(FAKE_ADB % {"state": state, "on_task": ON_TASK, "off_task": OFF_TASK,
                             "bench_htp0": BENCH_HTP0, "side_lines": SIDE_LINES, "npu_lines": NPU_LINES})
    py_compile.compile(body, body + "c", doraise=True)
    with open(adb, "w") as fh:
        fh.write(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -S {shlex.quote(body + "c")} "$@"\n')
    os.chmod(adb, 0o755)

    # fake on-device engine binaries (sha deliberately unmatched in the pins
    # registry -> the witness must stamp "unknown", never a guessed tag)
    for name in ("litert_lm_main", "litert_lm_advanced_main", "litert_lm_endurance_main", "llama-cli"):
        with open(os.path.join(dev, name), "w") as fh:
            fh.write("fake " + name)

    litert_model = os.path.join(tmp, "fake_model.litertlm")
    gguf_model = os.path.join(tmp, "fake.gguf")
    for p in (litert_model, gguf_model):
        with open(p, "w") as fh:
            fh.write("weights of " + os.path.basename(p))

    env = dict(os.environ,
               PATH=bin_dir + os.pathsep + os.environ.get("PATH", ""),
               BENCH_ANDROID_SERIAL="FAKESELF", BENCH_RAW_ROOT=raw_root,
               COOLDOWN="0", THERMAL_WAIT="5", GATE_COOLDOWN="0", CPUCAP_WAIT="1",
               BENCH_TEST_LOCK_DIR=tmp,
               PYTHONPYCACHEPREFIX=os.environ.get("PYTHONPYCACHEPREFIX") or os.path.join(tmp, "pycache"))  # compiled once, outside the tree
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    if not started:
        os.makedirs(os.path.join(tmp, "inside"))
        with open(os.path.join(tmp, "inside", "sitecustomize.py"), "w") as fh:
            fh.write(ADB_INSIDE % {"script": body + "c"})
        env["PYTHONPATH"] = os.pathsep.join(p for p in (os.path.join(tmp, "inside"), env.get("PYTHONPATH")) if p)
    env.pop("ROUNDS", None)  # inherited round mode must not alter legacy fixtures
    env.pop("BENCH_ROUND_WAKEFULNESS", None)  # nor an inherited sitting-mode screen state
    env.pop("BENCH_TEXT_CHECK", None)  # the default (on for context-prompt cells) is under test
    env.pop("BENCH_RESERVATION", None)  # nor an operator's pair witnesses
    env.pop("BENCH_ACCURACY_WITNESS", None)

    def schedule(vals):
        json.dump(vals, open(os.path.join(state, "schedule.json"), "w"))
    schedule([])
    return tmp, state, dev, raw_root, env, schedule, litert_model, gguf_model


def litert_side_build(tmp, dev, reg):
    """A made-up build of LiteRT-LM on the phone beside the flat one, and a copy of the registry that knows it."""
    sb_tag = "main-fixture-cpugpu"
    sb_eng = os.path.join(dev, "engines", sb_tag)
    sb_libs = sorted(reg["litert-lm"][reg["android_pins"]["litert-lm"]]["so_files"])
    sb_files = ["litert_lm_main", "litert_lm_advanced_main"] + sb_libs
    sb_sha = {n: hashlib.sha256(("side " + n).encode()).hexdigest() for n in sb_files}
    os.makedirs(sb_eng)
    for n in sb_files:
        with open(os.path.join(sb_eng, n), "w") as fh:
            fh.write("sha256=" + sb_sha[n])
    sb_pins = json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))
    sb_pins["litert-lm"][sb_tag] = {"litert_lm_main_sha256": sb_sha["litert_lm_main"],
                                    "litert_lm_advanced_main_sha256": sb_sha["litert_lm_advanced_main"],
                                    "so_files": {n: sb_sha[n] for n in sb_libs}}
    sb_pins_path = os.path.join(tmp, "engine-pins.side.json")
    json.dump(sb_pins, open(sb_pins_path, "w"))
    return sb_tag, sb_eng, sb_libs, sb_files, sb_sha, sb_pins, sb_pins_path


def check_captures():
    """Campaigns A to B2, every adb command a program of its own."""
    tmp, state, dev, raw_root, env, schedule, litert_model, gguf_model = phone(started=True)

    # --- campaign A: anchor (litert, 2 runs) + payload (llama, 2 rounds) ----
    cells_a = os.path.join(tmp, "a.cells")
    with open(cells_a, "w") as fh:
        fh.write(f"android litert-lm fake/model short-chat anchor=1 runs=2 "
                 f"backend=gpu file={litert_model}\n"
                 f"android llama.cpp fake/gguf short-chat runs=2 file={gguf_model}\n")
    schedule([25.0, 24.5, 20.6, 20.1])
    env["CAMPAIGN"] = "selftest-a"
    print("--- campaign A (clean capture, firstEver detection)")
    rc, out_text_a = run_campaign_out(env, cells_a)
    ok(rc == 0, f"campaign A exits 0 (got {rc})")
    builds = {r["device"].get("systemBuild") for _, r in records(os.path.join(raw_root, "selftest-a", "app-path-android"), "")}
    ok(builds == {"FAKE1.260805.001/4711"}, f"every record names the build of the phone's system ({builds})")
    ok("gate plan: re-run 0 of 1 payload cells (" in out_text_a and "gate ahead: " not in out_text_a,
       "the gate plan line names no re-run for a clean payload, and no gate ahead line comes before it "
       "(the dashboard job's release estimate reads both)")

    out_a = os.path.join(raw_root, "selftest-a", "app-path-android")
    lit = records(out_a, "litert-lm-gpu_")
    lla = records(out_a, "llama.cpp_")
    with open(os.path.join(out_a, "session_provenance.txt")) as fh:
        named = fh.readline().split()
    with open(cells_a) as fh, open(os.path.join(os.path.dirname(out_a), "list.cells")) as copy:
        ok("cells=list.cells" in named and copy.read() == fh.read(),
           f"a list from outside the checkout is named by its copy beside the records, never by its folder (got {named})")
    ok(len(lit) == 2, f"2 litert records (got {len(lit)})")
    ok(len(lla) == 2, f"2 llama records (got {len(lla)})")
    if len(lit) == 2:
        r1, r2 = lit[0][1], lit[1][1]
        ok(r1["metrics"].get("firstEver") is True, "litert run 1 labelled firstEver")
        ok(r2["metrics"].get("firstEver") is False, "litert run 2 labelled firstEver false")
        ok(r1["runtime"] == "litert-lm-gpu", "backend is part of arm identity")
        ok(str(r1["engineVersion"]).startswith("unknown"),
           "unmatched binary sha stamps 'unknown', never a guessed tag")
        want = hashlib.sha256(open(litert_model, "rb").read()).hexdigest()
        ok(r1["model"]["sha256"] == want, "model sha256 is the pushed artifact's")
        ok(r1["metrics"]["decodeTokensPerSecond"] == 25.0, "decode parsed from engine output")
        ok([(r["conditions"].get("gpuAccelerator"), r["conditions"].get("gpuAcceleratorLine")) for _, r in lit]
           == [("unknown", None)] * 2,
           "flat gpu: every record names gpuAccelerator, unknown with no line (the fake flat engine prints no "
           f"registration line) (got {[(r['conditions'].get('gpuAccelerator'), r['conditions'].get('gpuAcceleratorLine')) for _, r in lit]})")
        ok([r["conditions"].get("gpuPrograms", "absent") for _, r in lit + lla] == [None] * 2 + ["absent"] * len(lla),
           "a LiteRT-LM GPU record names gpuPrograms, null where the engine prints no line of it; a llama.cpp record does not")
        ok(all("gpuAccelerator" not in r["conditions"] for _, r in lla),
           "a llama.cpp record names no gpuAccelerator")
        ok(os.path.exists(os.path.join(out_a, r1["provenance"]["rawLog"])),
           "raw console log stored next to the record (stored-report-rule)")
    # VmHWM is read on every launch, not only under BENCH_STRICT_SMOKE (unset here)
    ok(len(lit + lla) == 4 and all(
        r["metrics"].get("memoryMedianResidentMB") == 520000 / 1024
        and r["metrics"].get("memoryPeakResidentMB") == 640000 / 1024
        and r["metrics"]["memoryPeakResidentMB"] >= r["metrics"]["memoryMedianResidentMB"]
        and "VmHWM" in r["provenance"].get("rssBasis", "") for _, r in lit + lla),
       "memoryPeakResidentMB = largest VmHWM read / 1024 >= the VmRSS median, rssBasis recorded")
    ok(all(r["conditions"]["memoryParts"]["atPeak"]["residentMB"] == round(520000 / 1024, 1) for _, r in lit + lla),
       "every arm's record says what its resident memory was made of (memoryParts)")
    ok(["depends on the GPU (methodology/android.md" in r["provenance"]["rssBasis"] for _, r in lit + lla] == [True] * 2 + [False] * 2,
       "LiteRT-LM on a phone's GPU: rssBasis says that the GPU's buffers may be missing; llama.cpp on the CPU does not")
    ok(len(lit + lla) == 4 and all(
        r["conditions"].get("screen") == "on-usb" and r["conditions"].get("screenSource") == "measured"
        and r["conditions"].get("stayOnWhilePluggedIn") == "0" for _, r in lit + lla),
       "screen read before every launch: Awake -> on-usb, screenSource measured, Stay awake setting beside it")
    if len(lla) == 2:
        ok(not any({"promptTokenCount", "generatedTokenCount"} & set(r["metrics"]) for _, r in lla),
           "without BENCH_LLAMA_LENGTHS llama-cli prints no lengths, and the record has none")
        ok(all(r["metrics"].get("firstEver") is False for _, r in lla),
           "llama.cpp never labelled firstEver (no persistent compile cache)")
        ok(lla[0][1]["metrics"]["decodeTokensPerSecond"] == 20.6, "llama bracket summary parsed")
        ok(all(" -t 4 " in r["conditions"].get("engineCommand", "") for _, r in lla)
           and all("--backend=gpu" in r["conditions"].get("engineCommand", "") for _, r in lit),
           "a short chat's record names its command too: an order on the CPU asks for the number of threads in it")
    # check 3 (its other records: campaign N's and the round campaign's)
    check_llama_layout(lla, 2, "legacy", ["conditions.roundPlace", "conditions.restBeforeLaunch"])
    marker = glob.glob(os.path.join(dev, "markers", "*.gpu.cachebuilt"))
    ok(len(marker) == 1, "on-device cache marker written after first clean run")
    ok(not os.path.exists(os.path.join(out_a, "FLAGGED.txt")), "clean capture not flagged")

    # --- a side-loaded candidate (2026-10-19): a bundle that is not on the Hub, given by its host path
    # under its own model id, is pushed as it is and recorded with that id, the label ANDROID_QUANT_LABELS
    # holds for its file name (not the Hub file's, whose name it extends) and the pushed bytes' sha256
    print("--- campaign C6 (a side-loaded candidate bundle: id, label, sha256)")
    cand = os.path.join(tmp, "cand", "Qwen3-0.6B_dynamic_wi4b32_afp32.r0805meta018.litertlm")
    os.makedirs(os.path.dirname(cand))
    with open(cand, "w") as fh:
        fh.write("weights of a re-packed candidate")
    cand_id = "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32_r0805meta018"
    cells_c6 = os.path.join(tmp, "c6.cells")
    with open(cells_c6, "w") as fh:
        fh.write(f"android litert-lm {cand_id} short-chat backend=gpu local=1 runs=1 file={cand}\n")
    schedule([31.0])
    rc = run_campaign(dict(env, CAMPAIGN="selftest-c6"), cells_c6)
    ok(rc == 0, f"campaign C6 exits 0 (got {rc})")
    c6 = records(os.path.join(raw_root, "selftest-c6", "app-path-android"), "litert-lm-gpu_")
    cand_dev = "litert-community_Qwen3-0.6B_dynamic_wi4b32_afp32_r0805meta018_" + os.path.basename(cand)
    got_c6 = [(r["model"]["id"], r["model"]["quantization"], r["model"]["file"], r["model"]["sha256"]) for _, r in c6]
    ok(got_c6 == [(cand_id, "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; 2026-08-05 graph, 0.18.0 metadata, not on the Hub)",
                   cand_dev, hashlib.sha256(open(cand, "rb").read()).hexdigest())]
       and os.path.exists(os.path.join(dev, "models", cand_dev)),
       f"candidate: one record with its id, its label, the pushed copy's name and sha256 (got {got_c6})")

    # --- drafter=on|off: a row with and without the helper model that guesses the next tokens. LiteRT-LM's helper lies in the
    # model's file, llama.cpp's is a second file that only the on row sends; a launch whose log shows none at work is flagged
    print("--- campaign C7 (one row with and without a helper model)")
    helper = os.path.join(tmp, "cand", "mtp-fake.gguf")
    with open(helper, "w") as fh:
        fh.write("weights of a helper model")
    pair = [f"android litert-lm fake/lit short-chat backend=gpu local=1 runs=1 file={litert_model} drafter=",
            f"android llama.cpp fake/gg short-chat local=1 runs=1 file={gguf_model} drafter-file={helper} drafter="]
    helper_dev = "fake_gg_mtp-fake.gguf"
    lit_did = {"where": "inside", "guessedTokens": 72, "acceptedTokens": 40, "acceptedPct": 55.6, "tokensPerRound": 2.67}
    lla_did = {"guessedTokens": 30, "acceptedTokens": 10, "acceptedPct": 33.3, "tokensPerRound": 1.77}
    helper_file = {"where": "beside", "file": "mtp-fake.gguf", "sha256": hashlib.sha256(open(helper, "rb").read()).hexdigest()}
    for name, idle in (("c7", False), ("c7-idle", True)):
        cells_c7 = os.path.join(tmp, f"{name}.cells")
        with open(cells_c7, "w") as fh:
            fh.write("".join(f"{row}{half}\n" for half in ("off", "on") for row in pair))
        if idle:
            open(os.path.join(state, "idle_helper"), "w").close()
        schedule([30.0, 31.0, 50.0, 51.0])
        rc, said = run_campaign_out(dict(env, CAMPAIGN=f"selftest-{name}"), cells_c7)
        got = {r["runtime"]: (r["conditions"].get("speculativeDecoding"), r["conditions"].get("drafter"), r["conditions"].get("protocolFlags", []))
               for _, r in records(os.path.join(raw_root, f"selftest-{name}", "app-path-android"), "l")}
        lost_it = ["drafter-did-not-run"] if idle else []
        ok(got == {"litert-lm-gpu-drafter-off": (False, None, []), "llama.cpp-drafter-off": (False, None, []),
                   "litert-lm-gpu-drafter-on": (True, None if idle else lit_did, lost_it),
                   "llama.cpp-drafter-on": (True, helper_file if idle else {**helper_file, **lla_did}, lost_it)}
           and ("drafter-did-not-run" in said) == idle and os.path.exists(os.path.join(dev, "models", helper_dev)),
           f"{name}: each record says which half it is and what the helper did{', and an idle helper is flagged' if idle else ''} (exit {rc}; got {got})")
    os.remove(os.path.join(state, "idle_helper"))

    # --- push_verified by sha256 (2026-10-15): a same-size copy whose bytes differ is pushed
    # again (the Hub's metadata-only updates of 2026-10-11 never reached the Pixel 8a under the
    # size check), the phone's sha256 is cached in <file>.sha256 by size and mtime, and the
    # record's model.sha256 is the sha checked on the phone
    print("--- push_verified (sha256 on the phone, the <file>.sha256 marker)")
    sha_model = os.path.join(tmp, "sha_model.litertlm")
    with open(sha_model, "w") as fh:
        fh.write("weights v2 of sha_model")
    sha_want = hashlib.sha256(open(sha_model, "rb").read()).hexdigest()
    sha_rel = "/data/local/tmp/llmbench/models/fake_sha_sha_model.litertlm"
    sha_dev = os.path.join(dev, "models", "fake_sha_sha_model.litertlm")
    sha_marker = sha_dev + ".sha256"
    os.makedirs(os.path.dirname(sha_dev), exist_ok=True)
    with open(sha_dev, "w") as fh:  # the old copy: the same size, other bytes, no marker
        fh.write("weights v1 of sha_model")
    with open(sha_dev + "_1788555801_23.xnnpack_cache", "w") as fh:
        fh.write("the old copy's engine cache")
    os.makedirs(os.path.join(dev, "markers"), exist_ok=True)
    open(os.path.join(dev, "markers", "fake_sha_sha_model.litertlm.cpu.cachebuilt"), "w").close()

    def sha_cell(tag):
        """One bare run_cell launch of the cell; -> (rc, records, the phone's sha256sum calls
        on the model, pushes of the model)."""
        for name in ("sha256sum_log", "push_log"):
            if os.path.exists(os.path.join(state, name)):
                os.remove(os.path.join(state, name))
        schedule([30.0])
        out = os.path.join(tmp, "sha-" + tag)
        rc = subprocess.call([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"),
                              "--runtime", "litert-lm", "--backend", "cpu", "--model-id", "fake/sha",
                              "--file", sha_model, "--task", "short-chat", "--runs", "1",
                              "--out", out, "--serial", "FAKESELF"], env=env)
        logged = lambda name: ([ln for ln in open(os.path.join(state, name)).read().splitlines() if sha_rel in ln]
                               if os.path.exists(os.path.join(state, name)) else [])
        return rc, records(out, "litert-lm-cpu_"), logged("sha256sum_log"), logged("push_log")

    def sha_marker_text():
        return open(sha_marker).read().split() if os.path.exists(sha_marker) else None

    def sha_stat():
        return [str(os.path.getsize(sha_dev)), str(int(os.path.getmtime(sha_dev)))]

    # (a) same size, other bytes, no marker: hashed, pushed again, hashed after the push
    assert os.path.getsize(sha_dev) == os.path.getsize(sha_model)
    rc, recs, hashed, pushed = sha_cell("a")
    c = recs[0][1]["conditions"] if recs else {}
    ok(c.get("ynnpackRequested") == "default" and c.get("cpuKernels") == "unknown"
       and c.get("ynnpackLines") == {"ops": 0, "partitions": 0} and c["ynnpackMode"] is None,
       "flat cpu: no echo or delegate leaves the mode and kernels unknown")
    ok(rc == 0 and pushed == [sha_rel] and len(hashed) == 2
       and open(sha_dev, "rb").read() == open(sha_model, "rb").read(),
       f"push_verified: a same-size copy with other bytes is hashed, pushed again and hashed after "
       f"(rc {rc}, pushes {len(pushed)}, sha256sum calls {len(hashed)})")
    ok(sha_marker_text() == sha_stat() + [sha_want],
       f"the push writes <file>.sha256 = size, mtime, sha256 of the copy (got {sha_marker_text()})")
    ok(not os.path.exists(sha_dev + "_1788555801_23.xnnpack_cache")
       and len(recs) == 1 and recs[0][1]["metrics"].get("firstEver") is True,
       "the re-push drops the old copy's engine cache and firstEver marker: run 1 is labelled firstEver")
    ok(len(recs) == 1 and recs[0][1]["model"]["sha256"] == sha_want
       and recs[0][1]["provenance"].get("modelShaSource") == "device",
       "the record's model.sha256 is the sha checked on the phone (= host), modelShaSource device")

    # (b) the marker matches stat: no sha256sum, no push. The operator's pair witnesses are set
    # for this launch.
    witness_file = os.path.join(tmp, "accuracy.json")
    score = {"yardstick": "greedy", "score": 2, "n": 3}
    with open(witness_file, "w") as fh:
        json.dump({"reference_model_sha256": "c" * 64, "scores": {sha_want: score}}, fh)
    env.update(BENCH_RESERVATION="2026-12-11T14:00:00Z/2026-12-11T16:00:00Z", BENCH_ACCURACY_WITNESS=witness_file)
    rc, recs, hashed, pushed = sha_cell("b")
    ok(rc == 0 and hashed == [] and pushed == [] and len(recs) == 1
       and recs[0][1]["model"]["sha256"] == sha_want and recs[0][1]["provenance"].get("modelShaSource") == "device",
       f"push_verified: a marker that matches size and mtime is trusted, no sha256sum, no push "
       f"(sha256sum calls {len(hashed)}, pushes {len(pushed)})")
    r = recs[0][1] if len(recs) == 1 else {}
    ok(r.get("model", {}).get("bytes") == os.path.getsize(sha_model)
       and r.get("device", {}).get("serialSha256") == hashlib.sha256(b"FAKESELF").hexdigest()
       and r.get("unit") == hashlib.sha256(b"FAKESELF").hexdigest()[:10]
       and "FAKESELF" not in json.dumps(r),
       "pair witnesses: model.bytes, the serial as its sha256 and never raw")
    ok(r.get("conditions", {}).get("deviceReservation")
       == {"startedAt": "2026-12-11T14:00:00Z", "endedAt": "2026-12-11T16:00:00Z"}
       and r.get("accuracy") == {"reference_model_sha256": "c" * 64, **score},
       f"pair witnesses: the reservation and the model's accuracy from the environment (got "
       f"{r.get('conditions', {}).get('deviceReservation')}, {r.get('accuracy')})")
    manifest = os.path.join(tmp, "week-files.json")
    with open(manifest, "w") as fh:
        json.dump({"fake/sha": {sha_model: {"local": sha_model, "sha256": sha_want}}}, fh)
    env["BENCH_WEEK_FILES"] = manifest
    rc, own, _, _ = sha_cell("week")
    del env["BENCH_WEEK_FILES"]
    unit = hashlib.pbkdf2_hmac("sha256", b"FAKESELF", b"edge-llm-bench unit", 1_000_000).hex()[:10]
    ok(rc == 0 and len(own) == 1 and own[0][1].get("unit") == unit and "serialSha256" not in own[0][1]["device"]
       and "FAKESELF" not in json.dumps(own[0][1]), "one's own phone has only the slow hash of the serial")
    env["BENCH_RESERVATION"] = "tomorrow"
    rc, recs_bad, _, pushed = sha_cell("bad-reservation")
    ok(rc != 0 and not recs_bad and not pushed, f"a malformed BENCH_RESERVATION stops before any record (rc {rc})")
    del env["BENCH_RESERVATION"], env["BENCH_ACCURACY_WITNESS"]

    # (c) the marker's mtime is not the file's: one sha256sum, equal -> marker rewritten, no push
    size_s, mtime_s = sha_stat()
    with open(sha_marker, "w") as fh:
        fh.write(f"{size_s} {int(mtime_s) + 1} {sha_want}\n")
    rc, recs, hashed, pushed = sha_cell("c")
    ok(rc == 0 and len(hashed) == 1 and pushed == [] and sha_marker_text() == sha_stat() + [sha_want]
       and len(recs) == 1 and recs[0][1]["model"]["sha256"] == sha_want,
       f"push_verified: a marker of another mtime -> one sha256sum, equal, the marker rewritten, no push "
       f"(sha256sum calls {len(hashed)}, pushes {len(pushed)}, marker {sha_marker_text()})")
    for f in glob.glob(sha_dev + "*") + glob.glob(os.path.join(dev, "markers", "fake_sha_*")):
        os.remove(f)

    # --- campaign B: same model again (marker persists) + collapsed round ---
    cells_b = os.path.join(tmp, "b.cells")
    with open(cells_b, "w") as fh:
        fh.write(f"android litert-lm fake/model short-chat runs=2 "
                 f"backend=gpu file={litert_model}\n")
    # rounds 1-2 produce a contended-device signature (5.0 beside 25.0 ->
    # COLLAPSE); the block retry produces a clean pair
    schedule([25.0, 5.0, 24.0, 24.8])
    env["CAMPAIGN"] = "selftest-b"
    print("--- campaign B (COLLAPSE -> quarantine -> retry once)")
    rc, out_text_b = run_campaign_out(env, cells_b)
    ok(rc == 0, f"campaign B exits 0 (got {rc})")
    plan_at = out_text_b.find("gate plan: re-run 1 of 1 payload cells (")
    ok(plan_at >= 0 and out_text_b.count("gate plan: ") == 1
       and out_text_b.find("litert-lm/gpu fake/model short-chat", plan_at) > plan_at
       and 0 <= plan_at < out_text_b.find("gate: COLLAPSE"),
       "the gate plan line names the cell to re-run by its launch label, before the re-run's own line")
    ahead_at = out_text_b.find("gate ahead: litert-lm/gpu fake/model short-chat (COLLAPSE")
    ok(out_text_b.count("gate ahead: ") == 1
       and out_text_b.find("--- round 1/2 complete") < ahead_at < out_text_b.find("--- round 2/2 complete"),
       "the gate ahead line names the cell right after its last round's launch (round 2 of 2), before the "
       "round ends")

    out_b = os.path.join(raw_root, "selftest-b", "app-path-android")
    kept = records(out_b, "litert-lm-gpu_")
    quarantined = glob.glob(os.path.join(out_b, "*.json.attempt1"))
    ok(len(kept) == 2, f"retry pair stands as the capture (got {len(kept)})")
    ok(len(quarantined) == 2, f"flagged pair quarantined as .attempt1 (got {len(quarantined)})")
    if len(kept) == 2:
        ok([r["metrics"]["decodeTokensPerSecond"] for _, r in kept] == [24.0, 24.8],
           "kept records are the retry, not the flagged pair")
        ok(all(r["metrics"].get("firstEver") is False for _, r in kept),
           "marker survives across invocations — no re-label on a warm cache")
    prov = os.path.join(out_b, "session_provenance.txt")
    ok(os.path.exists(prov) and "gate retry" in open(prov).read(),
       "block re-run disclosed in session_provenance.txt")
    ok(not os.path.exists(os.path.join(out_b, "FLAGGED.txt")),
       "clean retry leaves no FLAGGED.txt")

    # --- campaign B2: the bundle was deleted from the device (storage
    # rotation between split sessions) while its marker survived; the
    # re-push must drop the marker so run 1 is labelled firstEver again
    for f in glob.glob(os.path.join(dev, "models", "*fake_model.litertlm*")):
        os.remove(f)
    schedule([25.2, 24.9])
    env["CAMPAIGN"] = "selftest-b2"
    print("--- campaign B2 (bundle deleted on device, marker stale -> re-push relabels firstEver)")
    rc = run_campaign(env, cells_b)
    ok(rc == 0, f"campaign B2 exits 0 (got {rc})")
    out_b2 = os.path.join(raw_root, "selftest-b2", "app-path-android")
    again = records(out_b2, "litert-lm-gpu_")
    ok(len(again) == 2, f"2 records after the re-push (got {len(again)})")
    if len(again) == 2:
        ok(again[0][1]["metrics"].get("firstEver") is True,
           "run 1 after a re-push is labelled firstEver (cache rebuilt, marker invalidated)")
        ok(again[1][1]["metrics"].get("firstEver") is False, "run 2 after the re-push not labelled")


def check_comparison_gate_reference():
    import run_campaign as runner

    cell = {"runtime": "litert-lm", "model_id": "org/model", "task": "native-benchmark-1024x256",
            "opts": {"backend": "gpu", "regime": "warm"}}
    with tempfile.TemporaryDirectory() as raw:
        def capture(day, tag, purpose=None):
            folder = os.path.join(raw, f"2026-12-{day}-dashboard-v1-s26-{tag}-android")
            runs = os.path.join(folder, "app-path-android")
            os.makedirs(runs)
            if purpose:
                with open(os.path.join(folder, "compare.json"), "w") as fh:
                    json.dump({"purpose": purpose}, fh)
            stem = runner.capture_stem("litert-lm", "gpu", "org/model", cell["task"], regime="warm")
            path = os.path.join(runs, stem + "_one.json")
            with open(path, "w") as fh:
                json.dump({"device": {"modelIdentifier": "Fake"}, "engineVersion": "v0.21.0"}, fh)
            return runs, path

        _, prior = capture("20", "weekly")
        isolated, _ = capture("21", "round", "ynnpack-onoff")
        weekly, _ = capture("22", "weekly")
        ok((runner.last_sitting(cell, weekly), runner.last_sitting(cell, isolated)) == ([prior], []),
           "weekly references skip YNNPACK rounds and YNNPACK rounds take no weekly reference")


def check_gate_and_endurance():
    """Campaigns B3 to D."""
    tmp, state, dev, raw_root, env, schedule, litert_model, gguf_model = phone(started=False)

    # --- campaign B3: a collapse the slowest/median test cannot see, then a
    # uniformly slow retry.
    cells_b3 = os.path.join(tmp, "b3.cells")
    with open(cells_b3, "w") as fh:
        fh.write(f"android litert-lm fake/model short-chat runs=3 "
                 f"backend=gpu file={litert_model}\n")
    # rounds: one fast run beside two slow (median 5.0 under half of 25.0 ->
    # COLLAPSE 20); the block retry is uniformly slow (5.1 / 5.0 / 5.2 -> every
    # within-capture test passes, LEVEL 20 of the quarantined 25.0)
    schedule([25.0, 5.0, 5.0, 5.1, 5.0, 5.2])
    env["CAMPAIGN"] = "selftest-b3"
    print("--- campaign B3 (median collapsed beside one fast run -> COLLAPSE; uniformly slow retry -> LEVEL, kept + flagged)")
    rc = run_campaign(env, cells_b3)
    ok(rc == 0, f"campaign B3 exits 0 (got {rc})")
    out_b3 = os.path.join(raw_root, "selftest-b3", "app-path-android")
    kept3 = records(out_b3, "litert-lm-gpu_")
    quarantined3 = glob.glob(os.path.join(out_b3, "*.json.attempt1"))
    ok(len(kept3) == 3, f"retry triple stands as the capture (got {len(kept3)})")
    ok(len(quarantined3) == 3, f"flagged triple quarantined as .attempt1 (got {len(quarantined3)})")
    if len(kept3) == 3:
        ok([r["metrics"]["decodeTokensPerSecond"] for _, r in kept3] == [5.1, 5.0, 5.2],
           "kept records are the retry, not the flagged triple")
    flagged3 = os.path.join(out_b3, "FLAGGED.txt")
    txt3 = open(flagged3).read() if os.path.exists(flagged3) else ""
    ok("first='COLLAPSE 20'" in txt3,
       f"first capture judged COLLAPSE 20 (median 5.0 under half the fastest 25.0): {txt3.strip()!r}")
    ok("retry='LEVEL 20'" in txt3,
       "retry judged LEVEL 20 (median 5.1 of the quarantined un-collapsed 25.0), kept with the flag")

    # --- campaign B4 / B5: the gate's re-run under BENCH_GATE_DEADLINE (the dashboard job's release_by,
    # docs/dashboard-recurring-job-v1.md §11): one that would end past it is not started, its capture is
    # quarantined all the same and GATE_DEFERRED.txt names the cell and its row; a deadline far ahead re-runs
    # as campaign B did
    cells_b4 = os.path.join(tmp, "b4.cells")
    b4_row = f"android litert-lm fake/model short-chat runs=2 backend=gpu file={litert_model}"
    with open(cells_b4, "w") as fh:
        fh.write(b4_row + "  # the row as written, this comment aside\n")
    schedule([25.0, 5.0])
    env_b4 = dict(env, CAMPAIGN="selftest-b4", BENCH_GATE_DEADLINE=str(int(time.time()) - 1))
    print("--- campaign B4 (COLLAPSE, BENCH_GATE_DEADLINE passed -> quarantined, re-run deferred)")
    rc, out_text_b4 = run_campaign_out(env_b4, cells_b4)
    out_b4 = os.path.join(raw_root, "selftest-b4", "app-path-android")
    deferred_b4 = os.path.join(out_b4, "GATE_DEFERRED.txt")
    line_b4 = open(deferred_b4).read() if os.path.exists(deferred_b4) else ""
    ok(rc == 0 and "gate: COLLAPSE" in out_text_b4 and "— quarantined, re-run deferred: ~" in out_text_b4
       and "re-run once" not in out_text_b4 and out_text_b4.count("=== litert-lm/gpu fake/model short-chat") == 2,
       f"campaign B4 exits 0 (got {rc}); the gate defers the re-run past the deadline: no block launch after the "
       "two round launches")
    ok(len(records(out_b4, "litert-lm-gpu_")) == 0 and len(glob.glob(os.path.join(out_b4, "*.json.attempt1"))) == 2,
       "the deferred cell's flagged pair is quarantined as .attempt1, no record stands")
    ok(line_b4.count("\n") == 1 and line_b4.startswith("GATE_DEFERRED litert-lm-gpu fake/model short-chat ")
       and " verdict=COLLAPSE " in line_b4 and line_b4.rstrip("\n").endswith("not re-run: row=" + b4_row),
       f"GATE_DEFERRED.txt: one line, the cell, its verdict and its row as written (no comment): {line_b4.strip()[:150]}")
    ok("gate deferred" in open(os.path.join(out_b4, "session_provenance.txt")).read()
       and not os.path.exists(os.path.join(out_b4, "FLAGGED.txt")),
       "the deferral disclosed in session_provenance.txt; no FLAGGED.txt (nothing kept to flag)")
    schedule([25.0, 5.0, 24.0, 24.8])
    env_b5 = dict(env, CAMPAIGN="selftest-b5", BENCH_GATE_DEADLINE=str(int(time.time()) + 3600))
    print("--- campaign B5 (COLLAPSE, BENCH_GATE_DEADLINE an hour ahead -> re-run once, as B)")
    rc, out_text_b5 = run_campaign_out(env_b5, cells_b4)
    out_b5 = os.path.join(raw_root, "selftest-b5", "app-path-android")
    kept_b5 = records(out_b5, "litert-lm-gpu_")
    ok(rc == 0 and "re-run once" in out_text_b5 and not os.path.exists(os.path.join(out_b5, "GATE_DEFERRED.txt"))
       and [r["metrics"]["decodeTokensPerSecond"] for _, r in kept_b5] == [24.0, 24.8],
       f"campaign B5: a deadline an hour ahead leaves room, the block re-run stands as in B (exit {rc})")

    # --- campaign C: endurance session, completed --------------------------
    # Scripted driver output; the HOST derives the verdicts (decay windows,
    # resident slope, degeneracy counts, medians) — this pins that math and
    # the streaming sidecar path with no phone and no 30-minute wait.
    def turn(i, t, rate, rollover=False, degenerate=False):
        d = {"turn": i, "promptIndex": (i - 1) % 12, "startedAtSeconds": t,
             "rollover": rollover, "ttftMS": 500.0, "wallSeconds": 5.0,
             "chunkCount": 200, "prefillTokens": 30,
             "prefillTokensPerSecond": 60.0, "decodeTokens": 256,
             "decodeTokensPerSecond": rate,
             "decodeTokensPerSecondWallClock": rate * 0.9,
             "kvTokensAfterTurn": 100 * i, "residentAfterTurnMB": 1000.0 + i,
             "stopReason": "length", "degenerate": degenerate,
             "outputHead": "fake output"}
        if rollover:
            d["rolloverReason"] = "budget"
        return d

    spec_c = {
        "load": {"loadSeconds": 1.5},
        # first 300 s window: 20 tok/s; last window: 10 tok/s -> decay 50%;
        # resident 1001..1006 over turns 1..6 -> slope exactly 1.0 MB/turn
        "turns": [turn(1, 0, 20.0), turn(2, 10, 20.0), turn(3, 20, 20.0),
                  turn(4, 650, 10.0, rollover=True),
                  turn(5, 660, 10.0, degenerate=True), turn(6, 700, 10.0)],
        "session": {"status": "completed", "turnsCompleted": 6,
                    "elapsedSeconds": 705.0, "loadSeconds": 1.5,
                    "plannedMinutes": 30, "contextTokens": 1024,
                    "turnCap": 256, "residentFinalMB": 1006.0,
                    "residentPeakMB": 1010.0},
        "exit": 0,
    }
    json.dump(spec_c, open(os.path.join(state, "endurance_script.json"), "w"))
    cells_c = os.path.join(tmp, "c.cells")
    with open(cells_c, "w") as fh:
        fh.write(f"android litert-lm fake/model endurance-chat-30m runs=1 "
                 f"backend=gpu context-tokens=1024 file={litert_model}\n")
    env["CAMPAIGN"] = "selftest-c"
    with open(os.path.join(state, "wakefulness"), "w") as fh:
        fh.write("Dozing")  # screen off: recorded, not refused
    print("--- campaign C (endurance session: sidecar + derived verdicts)")
    rc = run_campaign(env, cells_c)
    ok(rc == 0, f"campaign C exits 0 (got {rc})")

    out_c = os.path.join(raw_root, "selftest-c", "app-path-android")
    erecs = records(out_c, "litert-lm-gpu_fake_model_endurance-chat-30m")
    ok(len(erecs) == 1, f"1 endurance record (got {len(erecs)})")
    ok([r.get("unit") for _, r in erecs] == [hashlib.sha256(b"FAKESELF").hexdigest()[:10]], "endurance: the phone, as its other rows name it")
    if erecs:
        _, r = erecs[0]
        e = r.get("endurance", {})
        ok(e.get("status") == "completed", "endurance.status completed")
        ok(e.get("decodeDecayPercent") == 50.0,
           f"decay derived from window medians (got {e.get('decodeDecayPercent')})")
        ok(abs(e.get("memorySlopeMBPerTurn", 0) - 1.0) < 1e-9,
           f"resident slope 1.0 MB/turn (got {e.get('memorySlopeMBPerTurn')})")
        ok(e.get("memorySlopeBasis") == "resident-vmrss",
           "slope basis disclosed as resident (no fabricated phys_footprint)")
        ok(e.get("conversationRollovers") == 1, "rollover counted")
        ok(e.get("degenerateTurnCount") == 1 and e.get("firstDegenerateTurn") == 5,
           "degeneracy flags lifted from the turn series")
        ok(r["metrics"]["decodeTokensPerSecond"] == 15.0,
           "session decode = median of per-turn engine rates")
        ok(r["metrics"].get("memoryMedianResidentMB") == 1003.5,
           "memoryMedianResidentMB = median of per-turn VmRSS")
        ok("firstEver" not in r["metrics"],
           "marker from campaign A covers endurance too (shared engine cache)")
        ok(str(r["engineVersion"]).startswith("unknown"),
           "endurance binary witness: unmatched sha stamps 'unknown'")
        ok(r["conditions"]["sampler"].startswith("topK40/topP0.9/temp0.7"),
           "driver-set protocol sampler recorded")
        ok(r["conditions"].get("screen") == "off-usb (mWakefulness=Dozing)"
           and r["conditions"].get("screenSource") == "measured",
           f"endurance: a dozing phone is stamped off-usb (got {r['conditions'].get('screen')!r})")
        sidecar = os.path.join(out_c, e.get("turnsSidecar", ""))
        ok(os.path.exists(sidecar), "turns sidecar stored beside the record")
        if os.path.exists(sidecar):
            lines = [json.loads(ln) for ln in open(sidecar) if ln.strip()]
            ok(len(lines) == 6, f"sidecar has all 6 turns (got {len(lines)})")
            ok(all(t.get("thermalState") == "nominal" for t in lines),
               "host stamps thermal state onto every turn line")
        ok(os.path.exists(os.path.join(out_c, r["provenance"]["rawLog"])),
           "endurance raw console log stored (stored-report-rule)")
    ok(not os.path.exists(os.path.join(out_c, "FLAGGED.txt")),
       "clean endurance capture not flagged")

    # The flat CPU driver's startup evidence can precede more than 8 KiB of diagnostics.
    cells_cpu = os.path.join(tmp, "endurance-cpu.cells")
    with open(cells_cpu, "w") as fh:
        fh.write(f"android litert-lm fake/model endurance-chat-30m runs=1 "
                 f"backend=cpu context-tokens=1024 file={litert_model}\n")
    rc = run_campaign(dict(env, CAMPAIGN="selftest-endurance-cpu"), cells_cpu)
    out = os.path.join(raw_root, "selftest-endurance-cpu", "app-path-android")
    rows = records(out, "litert-lm-cpu_")
    c = rows[0][1]["conditions"] if rows else {}
    cmd = open(os.path.join(state, "endurance_cmd")).read()
    ok(rc == 0 and len(rows) == 1 and rows[0][1]["runtime"] == "litert-lm-cpu"
       and "LD_LIBRARY_PATH=." in cmd and "./litert_lm_endurance_main --backend=cpu" in cmd
       and "--enable_ynnpack" not in cmd and c.get("ynnpackRequested") == "default"
       and c["ynnpackMode"] == "auto" and c.get("ynnpackLines") == {"ops": 0, "partitions": 0}
       and c.get("cpuKernels") == "xnnpack" and "backendOffReason" not in c and not c.get("protocolFlags"),
       f"CPU endurance reads the mode and XNNPACK before the last 8 KiB of stderr (got {cmd!r}, {c})")

    # --- campaign D: endurance crash mid-session (failed-runs-stay) --------
    spec_d = {
        "turns": [turn(1, 0, 22.0), turn(2, 10, 21.0)],
        "session": {"status": "crash", "turnsCompleted": 2,
                    "elapsedSeconds": 15.0, "loadSeconds": 1.5,
                    "plannedMinutes": 30, "contextTokens": 1024,
                    "turnCap": 256,
                    "failureDetail": "INTERNAL: The new rendered template "
                                     "string does not start with the previous"},
        "exit": 1,
    }
    json.dump(spec_d, open(os.path.join(state, "endurance_script.json"), "w"))
    env["CAMPAIGN"] = "selftest-d"
    print("--- campaign D (endurance crash keeps record + partial series)")
    rc = run_campaign(env, cells_c)
    ok(rc == 0, f"campaign D exits 0 (got {rc})")
    out_d = os.path.join(raw_root, "selftest-d", "app-path-android")
    drecs = records(out_d, "litert-lm-gpu_fake_model_endurance-chat-30m")
    ok(len(drecs) == 1, f"crash session still writes its record (got {len(drecs)})")
    if drecs:
        _, r = drecs[0]
        ok(r["endurance"].get("status") == "crash"
           and "rendered template" in r["endurance"].get("failureDetail", ""),
           "crash status + failure detail on the record")
        sidecar = os.path.join(out_d, r["endurance"].get("turnsSidecar", ""))
        partial = ([json.loads(ln) for ln in open(sidecar) if ln.strip()]
                   if os.path.exists(sidecar) else [])
        ok(len(partial) == 2, f"partial series kept: 2 turns on disk (got {len(partial)})")
    fails_txt = os.path.join(out_d, "FAILURES.txt")
    ok(os.path.exists(fails_txt) and "endurance-chat-30m" in open(fails_txt).read(),
       "failed session logged to FAILURES.txt")
    ok(not glob.glob(os.path.join(out_d, "*.json.attempt1")),
       "a crash session is never quarantine-retried (failed-runs-stay)")


def check_rounds():
    """The round campaign to campaign G."""
    tmp, state, dev, raw_root, env, schedule, litert_model, gguf_model = phone(started=False)

    # --- opt-in long-context round mode, same real driver / fake transport ---
    cells_round = os.path.join(tmp, "round.cells")
    with open(cells_round, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat anchor=1 file={gguf_model}\n")
        for ctx in (2304, 4096, 8192):
            fh.write(f"android litert-lm fake/model long-context-2048-gen256 backend=gpu "
                     f"context-tokens={ctx} file={litert_model}\n")
    # Wide spread would trigger a legacy retry; round mode must keep the
    # original rounds intact and leave admission undecided.
    schedule([100.0, 25.0, 25.0, 25.0, 5.0, 5.0, 5.0, 100.0])
    # sitting mode sets BENCH_ROUND_WAKEFULNESS from its per-round dumpsys read
    # (it also pins the engine sha, which the fake binaries cannot match); the
    # fake phone reads Awake, so the env value must be the one stamped
    env.update(CAMPAIGN="selftest-round", ROUNDS="2", BENCH_ROUND_WAKEFULNESS="Dozing")
    print("--- round campaign (2 iterations, reversal, anchor, gate off)")
    rc = run_campaign(env, cells_round)
    ok(rc == 0, f"round campaign exits 0 (got {rc})")
    out_round = os.path.join(raw_root, "selftest-round", "app-path-android")
    pairs = records(out_round, "litert-lm-gpu_")
    controls = records(out_round, "llama.cpp_")
    ok(len(pairs) == 12 and len(controls) == 2, "12 iteration records and 2 cold-process anchors")
    ok(all(r["conditions"]["regime"] == "cold-process" for _, r in controls), "anchor regime stays cold-process")
    check_llama_layout(controls, 2, "round")
    grouped = {}
    for _, r in pairs:
        grouped.setdefault(r["conditions"]["launchID"], []).append(r)
    ok(len(grouped) == 6, "6 engine launches produced 12 records")
    for rows in grouped.values():
        rows.sort(key=lambda r: r["conditions"]["iterationIndex"])
        ok([r["metrics"]["generatedTokenCount"] for r in rows] == [256, 93], "per-iteration counts remain separate")
        ok([r["conditions"]["regime"] for r in rows] == ["cold", "warm"], "cold/warm labels per launch")
        ok(all(r["conditions"]["batteryTemperatureInitialC"] == 31.6 for r in rows), "battery temperature is Celsius")
        ok(all(r["metrics"].get("memoryPeakResidentMB") == 640000 / 1024 for r in rows),
           "both iteration records carry the launch's VmHWM peak")
    with open(os.path.join(out_round, "launch_order.jsonl")) as fh:
        order = [json.loads(line) for line in fh]
    ok([d["cell"] for d in order[4:]] == [d["cell"] for d in order[:4]][::-1], "full order reversed, including anchor")
    ok(not glob.glob(os.path.join(out_round, "*.json.attempt1")), "round mode never block-retries wide spread")
    ok(len(pairs + controls) == 14 and all(
        r["conditions"].get("screen") == "Dozing" and r["conditions"].get("screenSource") == "env"
        for _, r in pairs + controls),
       "sitting-mode BENCH_ROUND_WAKEFULNESS wins over the per-launch read (screenSource env)")
    # text check on by default for context-prompt cells (no BENCH_TEXT_CHECK in env)
    ok(len(pairs) == 12 and all(
        r["conditions"].get("textCheck", {}).get("status") == "PASS"
        and open(os.path.join(out_round, r["provenance"]["decodedText"])).read() == ON_TASK
        for _, r in pairs),
       "context-prompt records carry textCheck PASS and their decoded text by default")
    ok(len(controls) == 2 and not any("textCheck" in r["conditions"] for _, r in controls),
       "a llama.cpp launch is not text-checked (no context-prompt path)")
    env.pop("ROUNDS")
    env.pop("BENCH_ROUND_WAKEFULNESS")

    # --- campaign E: the weekly job's shape for a 1024 cell (context-tokens=,
    # no ROUNDS, no BENCH_TEXT_CHECK) with off-task replies: text-check-rule —
    # records, texts and log stay (failed-runs-stay), flagged FAIL; the launch is
    # listed in FAILURES.txt; the gate never re-runs it (a re-run reproduces it)
    cells_e = os.path.join(tmp, "e.cells")
    with open(cells_e, "w") as fh:
        fh.write(f"android litert-lm fake/model long-context-1024-gen256 runs=2 backend=gpu "
                 f"context-tokens=2048 file={litert_model}\n")
    open(os.path.join(state, "off_task"), "w").close()
    schedule([25.0, 25.5])
    env["CAMPAIGN"] = "selftest-e"
    print("--- campaign E (weekly-path 1024 cell, off-task text -> textCheck FAIL, kept, not retried)")
    rc = run_campaign(env, cells_e)
    os.remove(os.path.join(state, "off_task"))
    ok(rc == 0, f"campaign E exits 0 (got {rc})")
    out_e = os.path.join(raw_root, "selftest-e", "app-path-android")
    erecs_e = records(out_e, "litert-lm-gpu_fake_model_long-context-1024-gen256")
    ok(len(erecs_e) == 4, f"2 launches x 2 iteration records kept (got {len(erecs_e)})")
    ok(len(erecs_e) == 4 and all(
        r["conditions"].get("textCheck", {}).get("status") == "FAIL"
        and r["conditions"]["textCheck"]["flags"] == ["text-off-task-screen"]
        and r["conditions"].get("protocolFlags") == ["text-off-task-screen"]
        and r["metrics"].get("decodeTokensPerSecond")
        and open(os.path.join(out_e, r["provenance"]["decodedText"])).read() == OFF_TASK
        for _, r in erecs_e),
       "off-task replies: textCheck FAIL text-off-task-screen (the only flag), rate and text kept")
    fails_e = os.path.join(out_e, "FAILURES.txt")
    ok(os.path.exists(fails_e) and open(fails_e).read().count("long-context-1024-gen256") == 2,
       "both text-failed launches listed in FAILURES.txt")
    ok(not glob.glob(os.path.join(out_e, "*.json.attempt1")),
       "a text-failed capture is never quarantine-retried")

    # --- campaign C: the phone's marker says "cache built" and the CPU weight cache is gone (deleted to make
    # room): the engine's own log says that it builds it again, and that launch is firstEver like the first
    # one: its prompt speed and first token are not those of a launch that loads the cache
    for f in glob.glob(os.path.join(dev, "markers", "*.cpu*.cachebuilt")):
        os.remove(f)
    cells_c = os.path.join(tmp, "cache.cells")
    with open(cells_c, "w") as fh:
        fh.write(f"android litert-lm fake/model short-chat runs=4 backend=cpu file={litert_model}\n"
                 f"android litert-lm fake/model long-context-1024-gen256 runs=1 backend=cpu "
                 f"context-tokens=2048 file={litert_model}\n"
                 f"android litert-lm fake/model long-context-1024-gen256 runs=1 backend=gpu "
                 f"context-tokens=2048 file={litert_model}\n")
    # rounds: chat, 1K cpu, 1K gpu, then chat three times; the second chat launch finds its cache gone
    json.dump(["build", "build", "build", "loaded", "loaded"], open(os.path.join(state, "weight_cache.json"), "w"))
    schedule([20.0, 21.0, 25.0, 12.0, 20.1, 20.2])
    env["CAMPAIGN"] = "selftest-cache"
    print("--- campaign C (the weight cache is gone, the marker is not: the build is labelled firstEver)")
    rc, out_text_c = run_campaign_out(env, cells_c)
    os.remove(os.path.join(state, "weight_cache.json"))
    out_c = os.path.join(raw_root, "selftest-cache", "app-path-android")
    chat_c = [r for _, r in records(out_c, "litert-lm-cpu_fake_model_short-chat")]
    ok(rc == 0 and [(r["metrics"]["decodeTokensPerSecond"], r["metrics"].get("firstEver")) for r in chat_c]
       == [(20.0, True), (12.0, True), (20.1, False), (20.2, False)],
       f"a launch that builds the weight cache again is firstEver, marker or not; one that loads it is not "
       f"(exit {rc}, got {[(r['metrics'].get('decodeTokensPerSecond'), r['metrics'].get('firstEver')) for r in chat_c]})")
    ok(out_text_c.count("weight-cache-rebuilt ") == 1 and "weight-cache-rebuilt litert-lm-cpu_fake_model_short-chat"
       in out_text_c, "the run log names the launch that built it again, and only that one")
    long_c = {be: [(r["conditions"]["iterationIndex"], r["metrics"].get("firstEver"))
                   for _, r in records(out_c, f"litert-lm-{be}_fake_model_long-context-1024-gen256")] for be in ("cpu", "gpu")}
    ok(sorted(long_c["cpu"]) == [(1, True), (2, False)],
       f"a context-prompt launch that builds the cache: iteration 1 is firstEver, iteration 2 runs warm (got {long_c})")

    # --- campaign X: exclude-on=<schedule key>:<reason> skips a row on the device
    # that key names and runs it on every other one (the Pixel 8a's 4B-class rows,
    # 2026-10-07). The serials are stand-ins in a temp device_ids.json (scripts/device_ids.py:
    # run_campaign.py merges it into ops/dashboard-v1/schedule.json, whose id fields are null);
    # the fake adb answers whatever serial is set, and the lock goes to the temp dir
    # (BENCH_LOCK_DIR), never to the real /tmp lock of a phone in use.
    ids_x = os.path.join(tmp, "device_ids.json")
    with open(ids_x, "w") as fh:
        json.dump({"pixel8a": {"serial": "SELFTEST-P8A"}, "s26": {"serial": "SELFTEST-S26"}}, fh)
    registry = json.load(open(ids_x))
    cells_x = os.path.join(tmp, "x.cells")
    with open(cells_x, "w") as fh:
        # ubatch=512, llama.cpp's own value: the plain file on every phone, whatever android/phone-settings.json says of it
        fh.write(f"android llama.cpp fake/gguf short-chat runs=1 ubatch=512 file={gguf_model}\n"
                 f"android litert-lm fake/model short-chat runs=1 backend=gpu file={litert_model} "
                 "exclude-on=pixel8a:selftest-does-not-fit\n"
                 f"android litert-lm fake/model short-chat runs=1 backend=cpu file={litert_model} "
                 "exclude-on=pixel8a:selftest-does-not-fit;s26:selftest-no-time\n")
    for key, skips in (("pixel8a", True), ("s26", False)):
        env_x = dict(env, BENCH_ANDROID_SERIAL=registry[key]["serial"], BENCH_LOCK_DIR=tmp,
                     EDGE_LLM_BENCH_DEVICE_IDS=ids_x,
                     CAMPAIGN=f"selftest-x-{key}")
        env_x.pop("BENCH_TEST_LOCK_DIR")
        schedule([21.0, 22.0])
        print(f"--- campaign X on the {key} serial (exclude-on=pixel8a: "
              f"{'skipped here' if skips else 'runs here'})")
        rc = run_campaign(env_x, cells_x)
        ok(rc == 0, f"campaign X ({key}) exits 0 (got {rc})")
        out_x = os.path.join(raw_root, f"selftest-x-{key}", "app-path-android")
        skip_txt = os.path.join(out_x, "SKIPPED.txt")
        skip_txt = open(skip_txt).read() if os.path.exists(skip_txt) else ""
        two = [ln for ln in skip_txt.splitlines() if ln.startswith("CELL_SKIP litert-lm-cpu ")]
        skip_txt = "\n".join(ln for ln in skip_txt.splitlines() if ln not in two)
        ok(two == ["CELL_SKIP litert-lm-cpu fake/model short-chat "
                   f"exclude-on={key} reason=selftest-{'does-not-fit' if skips else 'no-time'}"]
           and not records(out_x, "litert-lm-cpu_"),
           f"{key}: a row whose exclude-on names both phones is skipped here with this phone's own reason: {two}")
        lit_x, lla_x = records(out_x, "litert-lm-gpu_"), records(out_x, "llama.cpp_")
        ok(len(lla_x) == 1, f"{key}: the row without exclude-on runs (got {len(lla_x)} records)")
        if skips:
            ok(not lit_x and skip_txt.strip() == "CELL_SKIP litert-lm-gpu fake/model short-chat "
                                                   "exclude-on=pixel8a reason=selftest-does-not-fit",
               f"{key}: the exclude-on row is skipped, SKIPPED.txt names its key and reason: {skip_txt.strip()!r}")
        else:
            ok(len(lit_x) == 1 and not skip_txt,
               f"{key}: the exclude-on row runs on a device it does not name "
               f"(got {len(lit_x)} records, SKIPPED.txt {skip_txt.strip()!r})")

    # --- campaign F: the phone drops off the bus under a running engine. The engine
    # shell is never re-run (2026-10-07: a reboot mid-launch had the shell replayed on
    # the rebooted Pixel 8a, and the replay's record read as one run): that launch fails
    # with no record and is listed in FAILURES.txt, the next launch runs. A probe that
    # loses the phone is still retried, with one line in the campaign log.
    cells_f = os.path.join(tmp, "f.cells")
    with open(cells_f, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat runs=2 file={gguf_model}\n")
    calls = os.path.join(state, "engine_calls")
    if os.path.exists(calls):
        os.remove(calls)
    for flag in ("drop_probe", "drop_engine"):
        open(os.path.join(state, flag), "w").close()
    schedule([20.0, 20.5])
    env["CAMPAIGN"] = "selftest-f"
    print("--- campaign F (device lost under the first engine shell and the first probe)")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"), cells_f],
                       env=env, capture_output=True, text=True)
    print(p.stdout + p.stderr)
    out_f = os.path.join(raw_root, "selftest-f", "app-path-android")
    lla_f = records(out_f, "llama.cpp_")
    n_calls = len(open(calls).read().splitlines()) if os.path.exists(calls) else 0
    fails_f = os.path.join(out_f, "FAILURES.txt")
    fails_f = open(fails_f).read() if os.path.exists(fails_f) else ""
    retried = [ln for ln in (p.stdout + p.stderr).splitlines() if ln.startswith("adb retry after device loss: ")]
    ok(p.returncode == 0, f"campaign F exits 0 (got {p.returncode})")
    ok(n_calls == 2 and len(lla_f) == 1 and lla_f[0][1]["metrics"]["decodeTokensPerSecond"] == 20.0,
       f"the lost engine shell is not re-run: 2 engine shells for 2 launches (got {n_calls}), "
       f"1 record, the second launch's (got {[r['metrics'].get('decodeTokensPerSecond') for _, r in lla_f]})")
    ok(fails_f.strip() == "llama.cpp fake/gguf short-chat rc=1",
       f"the lost launch is listed in FAILURES.txt: {fails_f.strip()!r}")
    ok(len(retried) == 1 and "dumpsys thermalservice" in retried[0] and "ENGINE_OUTPUT" not in retried[0],
       f"the lost probe is retried, one log line naming it, none for the engine shell: {retried}")
    for flag in ("drop_probe", "drop_engine"):
        if os.path.exists(os.path.join(state, flag)):
            os.remove(os.path.join(state, flag))

    # --- campaign G: no CPU frequency cap (cpu-cap-rule). Every policy's
    # scaling_max_freq stays at its cpuinfo_max_freq through the run: no flag, and
    # the record carries each policy's lowest read beside its hardware maximum.
    cells_g = os.path.join(tmp, "g.cells")
    with open(cells_g, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat runs=2 file={gguf_model}\n")
    schedule([20.0, 20.4])
    env["CAMPAIGN"] = "selftest-g"
    print("--- campaign G (no CPU cap: no flag, the caps recorded)")
    rc = run_campaign(env, cells_g)
    ok(rc == 0, f"campaign G exits 0 (got {rc})")
    out_g = os.path.join(raw_root, "selftest-g", "app-path-android")
    lla_g = records(out_g, "llama.cpp_")
    uncapped = {"policy0": {"min": 1800, "start": 1800, "hw": 1800, "cpus": "0-3"},
                "policy4": {"min": 2400, "start": 2400, "hw": 2400, "cpus": "4-7"},
                "policy8": {"min": 3000, "start": 3000, "hw": 3000, "cpus": "8"}}
    ok(len(lla_g) == 2 and all(r["conditions"].get("cpuMaxFreqMHz") == uncapped
                               and "protocolFlags" not in r["conditions"] for _, r in lla_g),
       f"uncapped runs: cpuMaxFreqMHz = every policy's min at its hw maximum, no protocolFlags "
       f"(got {[(r['conditions'].get('cpuMaxFreqMHz'), r['conditions'].get('protocolFlags')) for _, r in lla_g]})")
    ok(len(lla_g) == 2 and all(r["conditions"].get("cpusAllowedList") == "4-7"
                               and r["conditions"].get("cpuAffinity") == "taskset f0" for _, r in lla_g),
       f"cpusAllowedList = the engine's Cpus_allowed_list read during the run, beside the launch mask "
       f"(got {[r['conditions'].get('cpusAllowedList') for _, r in lla_g]})")
    ok(not os.path.exists(os.path.join(out_g, "THERMAL_GATE.txt")), "no cap line in THERMAL_GATE.txt")


def check_caps_and_ort():
    """Campaigns H to H4 and ORT, and the summary made of them."""
    tmp, state, dev, raw_root, env, schedule, litert_model, gguf_model = phone(started=False)

    # the phone ran this model before: its cache stands, so H3's one launch is no firstEver one
    cells_before = os.path.join(tmp, "before.cells")
    with open(cells_before, "w") as fh:
        fh.write(f"android litert-lm fake/model short-chat runs=1 backend=gpu file={litert_model}\n")
    schedule([25.0])
    rc = run_campaign(dict(env, CAMPAIGN="selftest-before"), cells_before)
    ok(rc == 0, f"the campaign before H exits 0 (got {rc})")

    # --- campaign H: thermal nominal with a cap on the worker cores.
    # Launch 2 is capped on policy4: flagged cpu-capped, its record and rate kept, the
    # campaign not failed; launch 3 is capped on policy0 only, cores the engine was not
    # allowed on: no flag. Then build_summary and arm_row: the capped run is a row
    # (cpu_capped true) and counts, for it started under a free ceiling. H2: a launch that starts capped waits
    # CPUCAP_WAIT s, runs anyway and carries cpu-capped-at-start beside cpu-capped.
    sum_root = os.path.join(tmp, "sumroot")
    cells_h = os.path.join(tmp, "h.cells")
    with open(cells_h, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat runs=3 file={gguf_model}\n")
    schedule([20.0, 15.0, 19.5])
    json.dump([{}, {"ticks": [{}, {"policy4": 1440000}, {"policy4": 1600000}]},
               {"ticks": [{}, {"policy0": 1400000}, {}]}], open(os.path.join(state, "cpu_runs.json"), "w"))
    env_h = dict(env, CAMPAIGN="selftest-h", BENCH_RAW_ROOT=os.path.join(sum_root, "results", "raw"))
    print("--- campaign H (policy4 capped in run 2, policy0 in run 3 -> one cpu-capped run, counted in arm_row's pool)")
    rc = run_campaign(env_h, cells_h)
    ok(rc == 0, f"campaign H exits 0: a capped run is not a failed run (got {rc})")
    out_h = os.path.join(sum_root, "results", "raw", "selftest-h", "app-path-android")
    lla_h = records(out_h, "llama.cpp_")
    flags_h = [r["conditions"].get("protocolFlags") for _, r in lla_h]
    ok(flags_h == [None, ["cpu-capped"], None],
       f"only the run capped on the engine's cores is flagged cpu-capped (got {flags_h})")
    ok(len(lla_h) == 3
       and lla_h[1][1]["conditions"].get("cpuMaxFreqMHz", {}).get("policy4") == {"min": 1440, "start": 2400, "hw": 2400, "cpus": "4-7"}
       and lla_h[2][1]["conditions"].get("cpuMaxFreqMHz", {}).get("policy0") == {"min": 1400, "start": 1800, "hw": 1800, "cpus": "0-3"}
       and lla_h[1][1]["metrics"]["decodeTokensPerSecond"] == 15.0,
       "the capped run keeps its record and rate; each run records its policies' start and lowest cap")
    gate_h = os.path.join(out_h, "THERMAL_GATE.txt")
    gate_h = open(gate_h).read().splitlines() if os.path.exists(gate_h) else []
    ok(len(gate_h) == 1 and gate_h[0].startswith("cpu-capped llama.cpp_fake_gguf_short-chat_")
       and gate_h[0].endswith("policy4 min 1440/2400 MHz (cpus 4-7)")
       and not os.path.exists(os.path.join(out_h, "FAILURES.txt")),
       f"one THERMAL_GATE.txt line for the capped run, nothing in FAILURES.txt: {gate_h}")
    with open(os.path.join(state, "cpu_probe.json"), "w") as fh:
        json.dump({"policy4": 2160000}, fh)
    cells_h2 = os.path.join(tmp, "h2.cells")
    with open(cells_h2, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat runs=1 file={gguf_model}\n")
    schedule([4.6])
    env_h2 = dict(env_h, CAMPAIGN="selftest-h2")
    print("--- campaign H2 (the cap holds through CPUCAP_WAIT=1 s: run anyway, cpu-capped-at-start)")
    rc = run_campaign(env_h2, cells_h2)
    os.remove(os.path.join(state, "cpu_probe.json"))
    ok(rc == 0, f"campaign H2 exits 0 (got {rc})")
    out_h2 = os.path.join(sum_root, "results", "raw", "selftest-h2", "app-path-android")
    lla_h2 = records(out_h2, "llama.cpp_")
    gate_h2 = os.path.join(out_h2, "THERMAL_GATE.txt")
    gate_h2 = open(gate_h2).read() if os.path.exists(gate_h2) else ""
    ok(len(lla_h2) == 1 and all(r["conditions"].get("protocolFlags") == ["cpu-capped", "cpu-capped-at-start"]
                                for _, r in lla_h2)
       # the wait is counted in whole seconds: a busy host reads 2 s or more for the 1 s it was given
       and re.search(r"cpu cap gate timeout after [1-9]\d*s", gate_h2)
       and "ran anyway: policy4 2160/2400 MHz" in gate_h2,
       f"a launch that starts capped waits CPUCAP_WAIT, runs, carries both flags: "
       f"{[r['conditions'].get('protocolFlags') for _, r in lla_h2]} {gate_h2.splitlines()[:1]}")
    # H3: the fake engine widens its affinity mid-launch. Save the last read and
    # flag a cap on a newly allowed core outside the original launch mask.
    cells_h3 = os.path.join(tmp, "h3.cells")
    with open(cells_h3, "w") as fh:
        fh.write(f"android litert-lm fake/model short-chat runs=1 backend=gpu file={litert_model}\n")
    schedule([14.8])
    json.dump([{"allowed": ["4-7", "4-8", "4-8"], "ticks": [{}, {}, {"policy8": 2000000}]}],
              open(os.path.join(state, "cpu_runs.json"), "w"))
    env_h3 = dict(env_h, CAMPAIGN="selftest-h3")
    print("--- campaign H3 (LiteRT-LM allowed 4-7 -> 4-8, policy8 capped -> cpu-capped)")
    rc = run_campaign(env_h3, cells_h3)
    ok(rc == 0, f"campaign H3 exits 0 (got {rc})")
    lit_h3 = records(os.path.join(sum_root, "results", "raw", "selftest-h3", "app-path-android"), "litert-lm-gpu_")
    got_h3 = [(r["conditions"].get("cpusAllowedList"), r["conditions"].get("protocolFlags"),
               r["conditions"].get("cpuMaxFreqMHz", {}).get("policy8")) for _, r in lit_h3]
    ok(got_h3 == [("4-8", ["cpu-capped"], {"min": 2000, "start": 3000, "hw": 3000, "cpus": "8"})],
       f"LiteRT-LM: cpusAllowedList 4-8 (the last read), policy8 capped -> cpu-capped (got {got_h3})")
    # H4: the line (2026-10-08, render_leaderboard.CPU_CAP_MAX_DROP_PCT = 15).
    # The runner flags both drops on policy4 (10 % and 30 %). arm_row counts both runs because
    # they started with a free ceiling. The low-start case below tests exclusion.
    cells_h4 = os.path.join(tmp, "h4.cells")
    with open(cells_h4, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat runs=3 file={gguf_model}\n")
    schedule([20.0, 19.0, 12.0])
    json.dump([{}, {"ticks": [{}, {"policy4": 2160000}, {}]},
               {"ticks": [{}, {"policy4": 1680000}, {"policy4": 1900000}]}],
              open(os.path.join(state, "cpu_runs.json"), "w"))
    env_h4 = dict(env_h, CAMPAIGN="selftest-h4")
    print("--- campaign H4 (policy4 10 % below hw in run 2, 30 % in run 3 -> both flagged cpu-capped)")
    rc = run_campaign(env_h4, cells_h4)
    ok(rc == 0, f"campaign H4 exits 0 (got {rc})")
    lla_h4 = records(os.path.join(sum_root, "results", "raw", "selftest-h4", "app-path-android"), "llama.cpp_")
    got_h4 = [(r["conditions"].get("protocolFlags"),
               r["conditions"].get("cpuMaxFreqMHz", {}).get("policy4", {}).get("min")) for _, r in lla_h4]
    ok(got_h4 == [(None, 2400), (["cpu-capped"], 2160), (["cpu-capped"], 1680)],
       f"a 10 % and a 30 % fall are both flagged cpu-capped: the flag does not read the line (got {got_h4})")

    # --- campaign ORT: an ONNX Runtime GenAI cell pair (short-chat x2, 1K x1) on a GenAI
    # folder: pushed file by file once for the campaign's three launches and removed when it
    # ends, the recipe label from the registry (BENCH_ORTGENAI_RECIPES), the ORTGENAI report
    # parsed with its unknown key kept, the witness over ortgenai_run and the three libraries
    # (the fake files hold the pinned sha256sums), the 1K text check, the socket kinds.
    ort_registry = json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))
    ort_label = ort_registry["android_pins"]["onnxruntime-genai"]
    ort_pin = ort_registry["onnxruntime-genai"][ort_label]
    ort_dir = os.path.join(dev, "ortgenai-0.17.0-p2-ort1.32.0")
    os.makedirs(ort_dir)
    for name, digest in [("ortgenai_run", ort_pin["ortgenai_run_sha256"])] + list(ort_pin["so_files"].items()):
        with open(os.path.join(ort_dir, name), "w") as fh:
            fh.write("sha256=" + digest)
    ort_folder = os.path.join(tmp, "fake-ortgenai", "cpu-int4-kld-block-128")
    os.makedirs(ort_folder)
    for name in ("genai_config.json", "model.onnx", "model.onnx.data", "tokenizer.json", "chat_template.jinja"):
        with open(os.path.join(ort_folder, name), "w") as fh:
            fh.write("fake " + name * 3)
    ort_sha = hashlib.sha256(open(os.path.join(ort_folder, "model.onnx"), "rb").read()).hexdigest()
    recipes = os.path.join(tmp, "ortgenai-recipes.json")
    json.dump({"recipes": [{"model_id": "fake/ortgenai", "folder": ort_folder, "model_onnx_sha256": ort_sha,
                            "label": "int4 + int8 mixed MatMulNBits (selftest label)"}]}, open(recipes, "w"))
    cells_ort = os.path.join(tmp, "ort.cells")
    with open(cells_ort, "w") as fh:
        fh.write(f"android onnxruntime-genai fake/ortgenai short-chat runs=2 backend=cpu file={ort_folder} "
                 "context-tokens=2048\n"
                 f"android onnxruntime-genai fake/ortgenai long-context-1024-gen256 runs=1 backend=cpu "
                 f"file={ort_folder} context-tokens=2048\n")
    push_log = os.path.join(state, "push_log")
    if os.path.exists(push_log):
        os.remove(push_log)
    # interleaved rounds: short-chat run 1, the 1K run, short-chat run 2
    schedule([98.25, 43.5, 97.5])
    env_ort = dict(env_h, CAMPAIGN="selftest-ort", BENCH_ORTGENAI_RECIPES=recipes)
    env_ort.pop("BENCH_ORTGENAI_KEEP_MODEL", None)
    env_ort["BENCH_JOB_BY"] = "schedule"      # the night, which removes the folder; by hand: test_own_passes_runner.py
    print("--- campaign ORT (onnxruntime-genai: folder pushed once, report, witness, text check, sockets, removal)")
    rc = run_campaign(env_ort, cells_ort)
    ok(rc == 0, f"campaign ORT exits 0 (got {rc})")
    out_ort = os.path.join(sum_root, "results", "raw", "selftest-ort", "app-path-android")
    ort_recs = records(out_ort, "onnxruntime-genai-cpu_")
    ok(len(ort_recs) == 3, f"3 onnxruntime-genai-cpu records (got {len(ort_recs)})")
    short = [r for _, r in ort_recs if r["task"] == "short-chat"]
    long1k = [r for _, r in ort_recs if r["task"] == "long-context-1024-gen256"]
    sizes = {n: os.path.getsize(os.path.join(ort_folder, n)) for n in os.listdir(ort_folder)}
    ok(len(ort_recs) == 3 and all(
        (r["runtime"], r["engineVersion"], r["engineArtifact"])
        == ("onnxruntime-genai-cpu", ort_pin["engine_version"], ort_pin["ortgenai_run_sha256"])
        and r["model"]["quantization"] == "int4 + int8 mixed MatMulNBits (selftest label)"
        and r["model"]["file"] == ort_folder and r["model"]["sha256"] == ort_sha
        and r["model"]["bytes"] == sizes["model.onnx"] + sizes["model.onnx.data"]
        and sorted(r["model"]["files"]) == sorted(sizes) for _, r in ort_recs),
       "ORT record: arm onnxruntime-genai-cpu, the pin's engine_version (ortgenai_run + three libraries "
       "matched), the registry's label, folder, model.onnx sha, weight bytes and every file")
    ok(len(short) == 2 and [r["metrics"].get("decodeTokensPerSecond") for r in short] == [98.25, 97.5]
       and all(r["metrics"]["promptTokenCount"] == 19 and r["metrics"]["generatedTokenCount"] == 128
               and abs(r["metrics"]["promptTokensPerSecond"] - 19 / 50.0 * 1000) < 1e-9
               and r["metrics"]["firstTokenLatencyMS"] == 50.25 and r["metrics"]["stopReason"] == "length"
               and r["metrics"]["coldRun"] is True and r["metrics"].get("firstEver") is False for r in short),
       "ORT metrics: decode_tps, prompt tokens / prefill_ms, ttft_ms, budget -> length, cold, no firstEver")
    env_ort_cmd = ("LD_LIBRARY_PATH=/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0 ORT_LIB_PATH=/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0/"
                   "libonnxruntime.so ORT_DISABLE_TELEMETRY=1")
    cmds_ort = [ln for ln in (open(os.path.join(state, "engine_cmds")).read().splitlines()
                              if os.path.exists(os.path.join(state, "engine_cmds")) else [])
                if "/ortgenai-0.17.0-p2-ort1.32.0/ortgenai_run " in ln]
    ok(len(cmds_ort) == 3 and all(ln.startswith(f"cd /data/local/tmp/llmbench && {env_ort_cmd} taskset f0 "
                                                "/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0/ortgenai_run -i ") for ln in cmds_ort),
       f"ORT launch: launch_env's library path and telemetry switch, then the tool by absolute path: {cmds_ort[:1]}")
    ok(len(ort_recs) == 3 and all(
        r["conditions"]["contextTokens"] == 2048 and r["conditions"]["sampler"] == "greedy"
        and r["conditions"]["telemetry"].startswith("off: ORT_DISABLE_TELEMETRY=1")
        and r["conditions"]["chatMode"].startswith("single-turn") and r["conditions"]["threads"] == "engine default"
        and r["conditions"]["intraOpThreads"] == 4
        and r["conditions"]["threadsChosenBy"] == "engine"
        and "AppendTokenSequences" in r["conditions"]["metricDefinitions"]
        and r["conditions"]["engineReport"].get("threads") == "default"
        and r["conditions"]["engineReport"].get("max_length") == 2048
        and len(r["conditions"]["engineLibraries"]) == 3
        and r["conditions"].get("engineSockets") == {"unix": 1, "inet": 0}
        and r["conditions"]["engineCommand"].startswith("/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0/ortgenai_run -i ")
        and " -ml 2048" in r["conditions"]["engineCommand"] for _, r in ort_recs),
       "ORT conditions: context 2048, greedy, telemetry off, chat mode, threads, metric definitions, the whole "
       "engine report (unknown key kept), mapped libraries, socket kinds, the engine command")
    ok(len(long1k) == 1 and long1k[0]["conditions"].get("textCheck", {}).get("status") == "PASS"
       and long1k[0]["conditions"]["engineReport"]["prompt_tokens"] == 1338
       and open(os.path.join(out_ort, long1k[0]["provenance"]["decodedText"])).read() == ON_TASK
       and " -g 256 " in long1k[0]["conditions"]["engineCommand"],
       "ORT 1K: textCheck PASS (parsers.text_integrity), decoded text stored, budget 256")
    ok(len(short) == 2 and not any("textCheck" in r["conditions"] for r in short)
       and all(os.path.exists(os.path.join(out_ort, r["provenance"]["decodedText"])) for r in short),
       "ORT short-chat: no textCheck, decoded text stored")
    pushed = open(push_log).read().splitlines() if os.path.exists(push_log) else []
    ort_dev = os.path.join(dev, "models", "fake_ortgenai_cpu-int4-kld-block-128")
    ok(sorted(x for x in pushed if "/models/fake_ortgenai_" in x) == sorted(
        f"/data/local/tmp/llmbench/models/fake_ortgenai_cpu-int4-kld-block-128/{n}" for n in sizes),
       f"the folder is pushed file by file, once for the campaign's three launches (pushes: {pushed})")
    ok(not os.path.exists(ort_dev), "the folder is removed from the phone when the campaign ends")
    prov_ort = os.path.join(out_ort, "session_provenance.txt")
    ok(os.path.exists(prov_ort) and "kept on the phone until the campaign ends" in open(prov_ort).read(),
       "session_provenance.txt says the folder stays for the campaign")
    # a bare run_cell (no campaign): the folder leaves the phone when the invocation ends; a
    # libonnxruntime.so that is not the pinned one stamps the run "unknown" (the witness)
    os.remove(push_log)
    with open(os.path.join(ort_dir, "libonnxruntime.so"), "w") as fh:
        fh.write("another libonnxruntime build")
    schedule([97.0])
    bare_out = os.path.join(tmp, "ort-bare")
    rc = subprocess.call([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"),
                          "--runtime", "onnxruntime-genai", "--backend", "cpu", "--model-id", "fake/ortgenai",
                          "--file", ort_folder, "--task", "short-chat", "--runs", "1", "--context-tokens", "2048",
                          "--out", bare_out, "--serial", "FAKESELF"], env=env_ort)
    bare = records(bare_out, "onnxruntime-genai-cpu_")
    ok(rc == 0 and len(bare) == 1 and not os.path.exists(ort_dev)
       and len([x for x in open(push_log).read().splitlines() if "/models/fake_ortgenai_" in x]) == len(sizes),
       "bare run_cell: one record, the folder pushed and removed at exit")
    ok(len(bare) == 1 and bare[0][1]["engineVersion"] == "unknown (" + "; ".join(
        f"on-device {label} ortgenai-0.17.0-p2-ort1.32.0/ortgenai_run with lib libonnxruntime.so" for label in ort_registry["onnxruntime-genai"])
       + " unmatched in android/engine-pins.json)",
       f"a libonnxruntime.so that is not the pin's stamps 'unknown' (got {bare[0][1]['engineVersion'] if bare else None})")
    # the library of the release before the pin, beside the same tools: the library alone tells the two entries apart.
    # By hand the run is stamped with the entry it is; in a sitting it stops before the launch
    ort_before = ort_registry["onnxruntime-genai"]["0.17.0"]
    ok(ort_label != "0.17.0" and {k for k in ort_pin["so_files"] if ort_pin["so_files"][k] != ort_before["so_files"][k]}
       == {"libonnxruntime.so"} and all(ort_pin[k] == ort_before[k] for k in ("ortgenai_run_sha256", "model_benchmark_sha256")),
       f"the ONNX Runtime pin {ort_label} differs from 0.17.0 in libonnxruntime.so alone")
    with open(os.path.join(ort_dir, "libonnxruntime.so"), "w") as fh:
        fh.write("sha256=" + ort_before["so_files"]["libonnxruntime.so"])
    for sitting, want_rc in (("0", 0), ("1", 5)):
        schedule([97.0])
        before_out = os.path.join(tmp, f"ort-before-{sitting}")
        got = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"),
                              "--runtime", "onnxruntime-genai", "--backend", "cpu", "--model-id", "fake/ortgenai",
                              "--file", ort_folder, "--task", "short-chat", "--runs", "1", "--context-tokens", "2048",
                              "--out", before_out, "--serial", "FAKESELF"], env=dict(env_ort, BENCH_SITTING=sitting),
                             capture_output=True, text=True)
        stamps = [r[1]["engineVersion"] for r in records(before_out, "onnxruntime-genai-cpu_")]
        ok(got.returncode == want_rc and stamps == ([ort_before["engine_version"]] if sitting == "0" else [])
           and (sitting == "0" or f"(expected {ort_label} " in got.stdout),
           f"the library before the pin, {'in a sitting: no launch' if sitting == '1' else 'by hand: its own entry'} "
           f"(got rc {got.returncode}, {stamps}, {got.stdout[-300:]!r})")
    with open(os.path.join(ort_dir, "libonnxruntime.so"), "w") as fh:
        fh.write("sha256=" + ort_pin["so_files"]["libonnxruntime.so"])
    # a native-benchmark-<P>x<D> row: the engine's own model_benchmark (pinned sha), forced counts
    # with token ids, the record carries its own counts; a run whose logged counts are not the
    # cell's is flagged, kept, and not OK
    with open(os.path.join(ort_dir, "model_benchmark"), "w") as fh:
        fh.write("sha256=" + ort_pin["model_benchmark_sha256"])
    os.remove(push_log)
    schedule([61.5])
    native_out = os.path.join(tmp, "ort-native")
    rc = subprocess.call([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"),
                          "--runtime", "onnxruntime-genai", "--backend", "cpu", "--model-id", "fake/ortgenai",
                          "--file", ort_folder, "--task", "native-benchmark-1024x256", "--runs", "1",
                          "--context-tokens", "2048", "--out", native_out, "--serial", "FAKESELF"], env=env_ort)
    nat = records(native_out, "onnxruntime-genai-cpu_")
    nb = nat[0][1]["conditions"].get("nativeBenchmark", {}) if nat else {}
    ok(rc == 0 and len(nat) == 1
       and (nat[0][1]["engineVersion"], nat[0][1]["engineArtifact"])
       == (ort_pin["engine_version"], ort_pin["model_benchmark_sha256"])
       and nat[0][1]["metrics"]["promptTokenCount"] == 1024 and nat[0][1]["metrics"]["generatedTokenCount"] == 256
       and nat[0][1]["metrics"]["decodeTokensPerSecond"] == 61.5
       and nat[0][1]["metrics"]["promptTokensPerSecond"] == 512.0
       and abs(nat[0][1]["metrics"]["firstTokenLatencyMS"] - 2000.25) < 1e-9
       and nat[0][1]["metrics"]["loadTimeSeconds"] == 1.50025
       and (nb.get("prefillCalls"), nb.get("prefillTokensPerCall"), nb.get("sampledFromPrefill"),
            nb.get("decodeForwardSteps"), nb.get("generatedTokens"), nb.get("countsMatch")) == (1, 1024, 1, 255, 256, True)
       and "protocolFlags" not in nat[0][1]["conditions"]
       and nat[0][1]["conditions"]["engineCommand"].endswith(
           "/data/local/tmp/llmbench/ortgenai-0.17.0-p2-ort1.32.0/model_benchmark -i /data/local/tmp/llmbench/models/"
           "fake_ortgenai_cpu-int4-kld-block-128 -e cpu -l 1024 --use_random_tokens -g 256 -r 1 -w 0 -ml 2048")
       and "unreadable" in nat[0][1]["conditions"]["searchConfig"]
       and not any("/prompts/" in x for x in open(push_log).read().splitlines()),
       f"ORT native-benchmark-1024x256: model_benchmark's pin, counts 1024 / 256 from its own lines (one prefill "
       f"call, one pick + 255 steps), its rates, no prompt pushed (got rc {rc}, {nb})")
    os.remove(push_log)
    schedule([61.5])
    rc = subprocess.call([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"),
                          "--runtime", "onnxruntime-genai", "--backend", "cpu", "--model-id", "fake/ortgenai",
                          "--file", ort_folder, "--task", "native-benchmark-1024x300", "--runs", "1",
                          "--context-tokens", "2048", "--out", native_out, "--serial", "FAKESELF"], env=env_ort)
    short_nat = [r for _, r in records(native_out, "onnxruntime-genai-cpu_") if r["task"] == "native-benchmark-1024x300"]
    ok(rc != 0 and len(short_nat) == 1
       and short_nat[0]["conditions"].get("protocolFlags") == ["decode-token-count-mismatch"]
       and short_nat[0]["metrics"]["generatedTokenCount"] == 200
       and short_nat[0]["conditions"]["nativeBenchmark"]["countsMatch"] is False,
       "ORT native: a generator that stopped short of the cell's decode count is flagged and the run is not OK")
    other = os.path.join(tmp, "fake-ortgenai", "unregistered")
    shutil.copytree(ort_folder, other)
    with open(os.path.join(other, "model.onnx"), "w") as fh:
        fh.write("another graph")
    os.remove(push_log)
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"),
                        "--runtime", "onnxruntime-genai", "--backend", "cpu", "--model-id", "fake/ortgenai",
                        "--file", other, "--task", "short-chat", "--runs", "1", "--context-tokens", "2048",
                        "--out", bare_out, "--serial", "FAKESELF"], env=env_ort, capture_output=True, text=True)
    ok(p.returncode != 0 and "no recipe label" in p.stderr and "--register" in p.stderr
       and not os.path.exists(push_log),
       f"an unregistered folder is refused before any push: {p.stderr.strip().splitlines()[-1:]}")

    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from unittest.mock import patch
    import beside_failures  # noqa: E402
    import build_summary
    from render_leaderboard import arm_row
    with patch.object(build_summary, "ROOT", sum_root), \
         patch.object(build_summary, "OUT", os.path.join(sum_root, "summary")):
        os.makedirs(build_summary.OUT, exist_ok=True)
        path, _ = build_summary.build_device()
    rows_h = [r for r in csv.DictReader(open(path)) if r["campaign"] == "results/raw/selftest-h"]
    got_h = [(r.get("cpu_capped"), r.get("cpu_max_freq")) for r in rows_h]
    ok(got_h == [("false", "p0 1800/1800 p4 2400/2400 p8 3000/3000"),
                 ("true", "p0 1800/1800 p4 1440/2400 p8 3000/3000"),
                 ("false", "p0 1400/1800 p4 2400/2400 p8 3000/3000")],
       f"summary: cpu_capped false / true / false, cpu_max_freq min/hw per policy (got {got_h})")
    a = arm_row(rows_h)
    got_a = (a["cold_n"], a["cold_median"], a.get("cpu_capped_n"), a.get("cpu_read_n"))
    ok(got_a == (3, 19.5, 0, 3) and a["cpu_capped_counted_n"] == 1,
       f"arm_row: the capped run started under a free ceiling and counts (cold_n, cold_median, cpu_capped_n, "
       f"cpu_read_n = {got_a})")
    # the line: cpu_cap_drop_pct = the largest fall over the engine's policies (cpus 4-7 for
    # the masked llama.cpp runs, 4-8 for H3's LiteRT-LM run); run 3 of H fell on policy0 only,
    # outside the engine's CPUs: 0.0. H2's run started capped 10 % and stayed there
    rows_all = list(csv.DictReader(open(path)))
    got_drop = {camp: [r.get("cpu_cap_drop_pct") for r in rows_all if r["campaign"] == f"results/raw/{camp}"]
                for camp in ("selftest-h", "selftest-h2", "selftest-h3", "selftest-h4")}
    ok(got_drop == {"selftest-h": ["0.0", "40.0", "0.0"], "selftest-h2": ["10.0"],
                    "selftest-h3": ["33.3"], "selftest-h4": ["0.0", "10.0", "30.0"]},
       f"summary: cpu_cap_drop_pct per run (got {got_drop})")
    rows_h4 = [r for r in rows_all if r["campaign"] == "results/raw/selftest-h4"]
    a4 = arm_row(rows_h4)
    got_a4 = (a4["cold_n"], a4["cold_median"], a4["cpu_capped_n"], a4["cpu_capped_counted_n"], a4["cpu_read_n"])
    ok([r["cpu_capped"] for r in rows_h4] == ["false", "true", "true"] and got_a4 == (3, 19.0, 0, 2, 3),
       f"arm_row: the 10 % run and the 30 % run started under a free ceiling and count; both stay true in the summary "
       f"(cold_n, cold_median, cpu_capped_n, cpu_capped_counted_n, cpu_read_n = {got_a4})")
    # the same launches, had their ceiling been that low from the start on: the line of 15 % holds
    # (render_leaderboard.CPU_CAP_MAX_DROP_PCT), so the 40 % and the 30 % run are out, counted
    low = [arm_row([{**r, "cpu_cap_start_drop_pct": r["cpu_cap_drop_pct"]} for r in rows]) for rows in (rows_h, rows_h4)]
    got_low = [(a["cold_n"], a["cold_median"], a["cpu_capped_n"], a["cpu_capped_counted_n"], a["cpu_read_n"]) for a in low]
    ok(got_low == [(2, 19.75, 1, 0, 3), (2, 19.5, 1, 1, 3)],
       f"arm_row: a run that began under a low ceiling is out past the line, counted (cold_n, cold_median, "
       f"cpu_capped_n, cpu_capped_counted_n, cpu_read_n = {got_low})")
    # an accelerator arm (render_leaderboard.CPU_CAP_EXEMPT_ARMS, 2026-10-08):
    # H3's LiteRT-LM GPU run, its ceiling 33.3 % down (past the line), pools, counted, its fall kept
    a3 = arm_row([r for r in rows_all if r["campaign"] == "results/raw/selftest-h3"])
    got_a3 = (a3["cold_n"], a3["cold_median"], a3["cpu_capped_n"], a3["cpu_capped_counted_n"],
              a3.get("cpu_capped_counted_max_drop"))
    ok(got_a3 == (1, 14.8, 0, 1, 33.3),
       f"arm_row: an accelerator arm's run capped past the line pools, counted (cold_n, cold_median, "
       f"cpu_capped_n, cpu_capped_counted_n, cpu_capped_counted_max_drop = {got_a3})")
    rows_ort = [r for r in csv.DictReader(open(path)) if r["campaign"] == "results/raw/selftest-ort"]
    got_ort = sorted((r["runtime"], r["task"], r["context_tokens"], r["text_check"], r["cold_run"]) for r in rows_ort)
    ok(got_ort == [("onnxruntime-genai-cpu", "long-context-1024-gen256", "2048", "PASS", "True"),
                   ("onnxruntime-genai-cpu", "short-chat", "2048", "", "True"),
                   ("onnxruntime-genai-cpu", "short-chat", "2048", "", "True")],
       f"summary: the ORT rows carry the arm, context 2048, the 1K text check, cold (got {got_ort})")
    a_ort = arm_row([r for r in rows_ort if r["task"] == "short-chat"])
    ok((a_ort["cold_n"], a_ort["cold_median"], a_ort["quant"])
       == (2, 97.875, "int4 + int8 mixed MatMulNBits (selftest label)"),
       f"arm_row: the ORT short-chat cell's cold median and recipe "
       f"(got {(a_ort['cold_n'], a_ort['cold_median'], a_ort['quant'])})")


def check_side_builds():
    """llama.cpp's and LiteRT-LM's side builds on a phone's NPU and GPU (campaigns N to L4), and ExecuTorch."""
    tmp, state, dev, raw_root, env, schedule, litert_model, gguf_model = phone(started=False)
    sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
    from unittest.mock import patch
    import build_summary
    from render_leaderboard import arm_row

    # --- llama.cpp side builds (2026-10-07): the official Snapdragon asset of b11469 in
    # DEV/engines/b11469-snapdragon/{bin,lib}, run on the Hexagon NPU (llama.cpp-npu) or the
    # Adreno GPU through OpenCL (llama.cpp-gpu). The fake files hold the sha256sum the phone
    # prints for the real ones (the pin's), so the witness matches them through the registry.
    build_pins = json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))["llama.cpp"]

    def stage_llama(build):
        pin = build_pins[build]
        folder = os.path.join(dev, "engines", build)
        for sub in ("bin", "lib"):
            os.makedirs(os.path.join(folder, sub))
        files = {"bin/llama-cli": pin["llama_cli_sha256"], "bin/llama-bench": pin["llama_bench_sha256"],
                 **{f"lib/{lib}": digest for lib, digest in pin["so_files"].items()}}
        for name, digest in files.items():
            with open(os.path.join(folder, name), "w") as fh:
                fh.write("sha256=" + digest)
        return folder

    pin = build_pins["b11469-snapdragon"]
    eng = stage_llama("b11469-snapdragon")
    eng_dev = "/data/local/tmp/llmbench/engines/b11469-snapdragon"
    side_root = os.path.join(tmp, "side")
    side_raw = os.path.join(side_root, "results", "raw")
    cmds = os.path.join(state, "engine_cmds")
    npu_cell = f"short-chat runs=1 backend=npu engine-build=b11469-snapdragon file={gguf_model}"

    # check 1: an NPU chat launch and an NPU llama-bench launch beside the CPU anchor. Each
    # record is the arm llama.cpp-npu, stamped with the side build by its witness (tool and
    # libs), carries the engine's device lines (backendRegistered: the chat tool's -lv 4
    # lines; llama-bench's JSON fields) and the wrapper's settings, and is not flagged.
    cells_n = os.path.join(tmp, "n.cells")
    with open(cells_n, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat anchor=1 runs=1 file={gguf_model}\n"
                 f"android llama.cpp fake/gguf {npu_cell}\n"
                 f"android llama.cpp fake/gguf native-benchmark-1024x256 runs=1 backend=npu "
                 f"engine-build=b11469-snapdragon file={gguf_model}\n")
    if os.path.exists(cmds):
        os.remove(cmds)
    schedule([20.0, 73.1, 0.0])
    print("--- campaign N (llama.cpp-npu: chat + llama-bench on the side build, CPU anchor beside)")
    rc = run_campaign(dict(env, CAMPAIGN="selftest-n", BENCH_RAW_ROOT=side_raw), cells_n)
    ok(rc == 0, f"campaign N exits 0 (got {rc})")
    out_n = os.path.join(side_raw, "selftest-n", "app-path-android")
    npu = [r for _, r in records(out_n, "llama.cpp-npu_")]
    chat = [r for r in npu if r["task"] == "short-chat"]
    bench = [r for r in npu if r["task"] == "native-benchmark-1024x256"]
    want_lines = ["ggml_opencl: device: 'QUALCOMM Adreno(TM) 840 (OpenCL 3.0 Adreno(TM) 840)'",
                  "ggml-hex: Hexagon Arch version v81, DMA64 enabled",
                  "llama_prepare_model_devices: using device HTP0 (Hexagon) (unknown id) - 0 MiB free",
                  "load_tensors: offloaded 29/29 layers to GPU",
                  "load_tensors: CPU model buffer size = 121.71 MiB",
                  "load_tensors: HTP0 model buffer size = 406.58 MiB"]
    env_npu = (f"LD_LIBRARY_PATH={eng_dev}/lib ADSP_LIBRARY_PATH={eng_dev}/lib GGML_HEXAGON_DEVICES=HTP0 "
               f"GGML_HEXAGON_OPPOLL=1 GGML_OPENCL_KERNEL_CACHE_DIR={eng_dev}/clcache")
    if len(chat) == 1:
        r = chat[0]
        c = r["conditions"]
        ok((r["runtime"], r["engineVersion"], r["engineArtifact"])
           == ("llama.cpp-npu", "b11469-snapdragon", pin["llama_cli_sha256"]),
           f"npu chat: runtime llama.cpp-npu, engineVersion b11469-snapdragon (tool + 7 libs matched), "
           f"engineArtifact = the pinned llama-cli (got {r['runtime']}, {r['engineVersion']})")
        ok(c.get("backendRegistered") == want_lines and not c.get("protocolFlags"),
           f"npu chat: backendRegistered = the engine's HTP0 lines, prefixes off, not flagged "
           f"(got {c.get('backendRegistered')}, flags {c.get('protocolFlags')})")
        ok((c.get("engineBuild"), c.get("ggmlDevice"), c.get("threads"), c.get("flashAttn"), c.get("ubatch"),
            c.get("hexagonOpPoll"), c.get("nGpuLayers")) == ("b11469-snapdragon", "HTP0", 6, "on", 1024, 1, 99),
           "npu chat: the wrapper's settings stamped (threads 6, flash attention on, ubatch 1024, OPPOLL 1, -ngl 99)")
        cmd_c = c.get("engineCommand", "")
        ok(cmd_c.startswith(env_npu + f" {eng_dev}/bin/llama-cli -lv 4 -m ")
           and cmd_c.index("-lv 4") < cmd_c.index("--device HTP0")
           and " -t 6 -c 4096 " in cmd_c and cmd_c.endswith(" -st -ngl 99 -fa on -ub 1024 --device HTP0 --spec-type none"),
           f"npu chat: engineCommand = the side build's env + tool, -lv 4 before --device: {cmd_c!r}")
        text = open(os.path.join(out_n, r["provenance"].get("decodedText", "missing"))).read() \
            if r["provenance"].get("decodedText") else ""
        ok(c.get("textCheck", {}).get("status") == "PASS" and ON_TASK[:60] in text and ON_TASK[60:] in text
           and "print_timing" not in text,
           f"npu chat: the reply is text-checked (PASS), the -lv 4 log line taken out of it: {text!r}")
        ok(r["metrics"].get("firstEver") is False and r["metrics"].get("decodeTokensPerSecond") == 73.1
           and "the host process only" in r["provenance"]["rssBasis"],
           "npu chat: no cache build on the NPU, decode parsed, rssBasis says the HTP0 buffers are outside RSS")
    else:
        ok(False, f"one npu chat record (got {len(chat)})")
    if len(bench) == 1:
        r = bench[0]
        c = r["conditions"]
        m = r["metrics"]
        ok((r["runtime"], r["engineVersion"], r["engineArtifact"])
           == ("llama.cpp-npu", "b11469-snapdragon", pin["llama_bench_sha256"]),
           f"npu llama-bench: engineArtifact = the pinned llama-bench (got {r['engineVersion']})")
        ok((m.get("promptTokensPerSecond"), m.get("promptTokenCount"), m.get("decodeTokensPerSecond"),
            m.get("generatedTokenCount"), m.get("coldRun")) == (4404.63, 1024, 77.4307, 256, False),
           f"npu llama-bench: the S26 smoke's console parses (pp1024 and tg256 past the "
           f"FASTRPC_GET_DOMAINS[0] line), the prompt's first repetition and the generation's second (got {m})")
        ok([[len(t["samples_ts"]) for t in x["llamaBenchTests"]] for x in c["launches"]] == [[1], [2]],
           f"npu llama-bench: each launch stops at the repetition that counts, all in samples_ts (got {c['launches']})")
        ok(c.get("backendRegistered") == ['llama-bench json: {"devices": "HTP0", "backends": "OpenCL,HTP", '
                                          '"gpu_info": "QUALCOMM Adreno(TM) 840, Hexagon", "n_gpu_layers": 99, '
                                          '"flash_attn": -1, "n_ubatch": 512}']
           and "protocolFlags" not in c and "textCheck" not in c,
           f"npu llama-bench: backendRegistered = its JSON's device fields, not flagged, no text check "
           f"(got {c.get('backendRegistered')})")
        ok((c.get("contextTokens"), c.get("contextTokensBasis"))
           == (1280, "llama-bench n_prompt + n_gen + n_depth (largest test)"),
           f"npu llama-bench: contextTokens = the decode launch's 256 tokens at depth 1024, with its basis "
           f"(got {c.get('contextTokens')!r})")
        # a llama-bench run = two launches (run_cell.LLAMA_BENCH_PHASES), the wrapper's flags on both
        want_ends = (" -t 6 -p 1024 -n 0 -r 1 -o json -ngl 99 -ub 1024 --device HTP0",
                     " -t 6 -p 0 -n 256 -d 1024 -r 2 -o json -ngl 99 -ub 1024 --device HTP0")
        got = [(x.get("phase"), x.get("engineCommand", "")) for x in c.get("launches", [])]
        ok([p for p, _ in got] == ["prefill", "decode"]
           and all(cmd_l.startswith(env_npu + f" {eng_dev}/bin/llama-bench -m ") and cmd_l.endswith(end)
                   for (_, cmd_l), end in zip(got, want_ends))
           and c.get("engineCommand") == " ; ".join(cmd_l for _, cmd_l in got)
           and (c.get("flashAttn"), c.get("ubatch")) == ("auto (llama-bench default)", 1024),
           f"npu llama-bench: two launches, the wrapper's bench flags on both (-t 6, -ub 1024 on HTP, no -fa), "
           f"engineCommand = both in order: {c.get('engineCommand')!r}")
        ok([x.get("llamaBenchTests") and (x["llamaBenchTests"][0]["n_prompt"], x["llamaBenchTests"][0]["n_gen"],
                                           x["llamaBenchTests"][0]["n_depth"]) for x in c.get("launches", [])]
           == [(1024, 0, 0), (0, 256, 1024)]
           and all("cpuMaxFreqMHz" in x and "cpuCapped" in x and "cpuCappedAtStart" in x for x in c["launches"]),
           f"npu llama-bench: each launch's own test (prefill 1024; decode 256 at depth 1024) and cap reads "
           f"(got {[x.get('llamaBenchTests') for x in c.get('launches', [])]})")
    else:
        ok(False, f"one npu llama-bench record (got {len(bench)})")
    shells = open(cmds).read().splitlines() if os.path.exists(cmds) else []
    cpu_n = records(out_n, "llama.cpp_")
    ok(len(shells) == 4 and shells[0].startswith("cd /data/local/tmp/llmbench && LD_LIBRARY_PATH=. taskset f0 ./llama-cli -m ")
       and " -t 4 " in shells[0] and all(s.startswith(f"cd {eng_dev}/bin && {env_npu} taskset f0 {eng_dev}/bin/")
                                       for s in shells[1:])
       and shells[2].endswith(" -p 1024 -n 0 -r 1 -o json -ngl 99 -ub 1024 --device HTP0")
       and shells[3].endswith(" -p 0 -n 256 -d 1024 -r 2 -o json -ngl 99 -ub 1024 --device HTP0"),
       f"the CPU anchor still runs the flat pinned build (-t 4), the side build its own dir, its llama-bench "
       f"run in two launches: {shells}")

    # check 1a: where an engine is started. llama.cpp opens every libggml-cpu-*.so of its tool's folder and of the current
    # one and takes the best; with another release's part in the flat folder a side build must still find its own.
    side = "/data/local/tmp/llmbench/engines/b99999"
    fake = os.path.join(tmp, "start-dir")
    for folder, text in (("engines/b99999/bin", None), ("engines/b99999/lib", "b99999"), (".", "flat"),
                         ("engines/b99999-snapdragon/bin", None), ("engines/b99999-snapdragon/lib", "linked in")):
        os.makedirs(os.path.join(fake, folder), exist_ok=True)
        if text:
            name = "libggml-cpu.so" if "snapdragon" in folder else "libggml-cpu-android_armv9.2_2.so"
            with open(os.path.join(fake, folder, name), "w") as fh:
                fh.write(text + "\n")
        else:
            with open(os.path.join(fake, folder, "llama-cli"), "w") as fh:
                fh.write('#!/bin/sh\ncat "$(dirname "$0")"/libggml-cpu-*.so ./libggml-cpu-*.so 2>/dev/null; true\n')
            os.chmod(os.path.join(fake, folder, "llama-cli"), 0o755)

    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import run_cell

    def parts_found(engine_dir):
        shell = run_cell.sampler_shell(f"{engine_dir}/bin/llama-cli", "llama-cli", "/dev/null", run_cell.launch_env(engine_dir))
        head = shell[shell.index("; cd ") + 2:shell.index(" >/dev/null")].replace("/data/local/tmp/llmbench", fake)
        return subprocess.run(["sh", "-c", head], capture_output=True, text=True).stdout.split()

    ok(parts_found(side) == ["b99999"] and parts_found(side + "-snapdragon") == [],
       f"a llama.cpp side build finds its own CPU part and never the flat folder's: {parts_found(side)}, "
       f"{parts_found(side + '-snapdragon')} for the Snapdragon file, whose backends are linked in")
    ok([run_cell.start_dir(run_cell.launch_env(*a)) for a in ((), (f"{side}", "npu", "litert-lm"), (f"{side}", "gpu", "litert-lm"),
                                                             (None, None, "onnxruntime-genai"))] == ["/data/local/tmp/llmbench"] * 4,
       "the flat build, LiteRT-LM's side builds and ONNX Runtime GenAI start from the flat folder as before")

    # check 1b: the flat pinned build's llama-bench row (the CPU arm, cooldown=1): one run = the
    # prefill launch, the row's cooldown, the decode launch at depth 1024 (run_cell.LLAMA_BENCH_PHASES).
    # The record's prefill rate is the first launch's, its decode rate the second's (the fake's
    # generation rate is 60.0 at depth 0 and 45.0 at 1024), its harness stamp names the form
    # (+llama-bench-d1024); each launch's command, cooldown and cap reads in conditions.launches; both
    # consoles in its log, each under its launch line.
    with open(os.path.join(dev, "llama-bench"), "w") as fh:
        fh.write("fake llama-bench")
    cells_lb = os.path.join(tmp, "lb.cells")
    with open(cells_lb, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf native-benchmark-1024x256 runs=1 cooldown=1 file={gguf_model}\n")
    if os.path.exists(cmds):
        os.remove(cmds)
    print("--- campaign LB (llama.cpp flat build: a llama-bench run in two launches)")
    rc = run_campaign(dict(env, CAMPAIGN="selftest-lb", BENCH_RAW_ROOT=side_raw), cells_lb)
    ok(rc == 0, f"campaign LB exits 0 (got {rc})")
    out_lb = os.path.join(side_raw, "selftest-lb", "app-path-android")
    lb = [r for _, r in records(out_lb, "llama.cpp_")]
    shells_lb = open(cmds).read().splitlines() if os.path.exists(cmds) else []
    bench_dev = f"/data/local/tmp/llmbench/models/fake_gguf_{os.path.basename(gguf_model)}"
    want_lb = [f"./llama-bench -m {bench_dev} -t 4 -p 1024 -n 0 -r 1 -o json",
               f"./llama-bench -m {bench_dev} -t 4 -p 0 -n 256 -d 1024 -r 2 -o json"]
    ok(shells_lb == [f"cd /data/local/tmp/llmbench && LD_LIBRARY_PATH=. taskset f0 {w}" for w in want_lb],
       f"flat llama-bench: the prefill launch, then the decode launch at depth 1024, -t 4 under the mask: {shells_lb}")
    if len(lb) == 1:
        r = lb[0]
        c, m = r["conditions"], r["metrics"]
        ok((m.get("promptTokensPerSecond"), m.get("promptTokenCount"), m.get("decodeTokensPerSecond"),
            m.get("generatedTokenCount"), m.get("coldRun")) == (500.0, 1024, 45.0, 256, False),
           f"flat llama-bench: prefill from the prefill launch, decode from the decode launch at depth 1024 "
           f"(45.0, not depth 0's 60.0) (got {m})")
        ok(m.get("harnessStamp") == "2026-08-android-cli-v1+llama-bench-d1024",
           f"flat llama-bench: the record's harnessStamp names the two-launch form (got {m.get('harnessStamp')})")
        ok([(x.get("phase"), x.get("engineCommand"), x.get("cooldownBeforeSeconds")) for x in c.get("launches", [])]
           == [("prefill", want_lb[0], None), ("decode", want_lb[1], 1)]
           and all("cpuMaxFreqMHz" in x and x.get("cpuCapped") == [] and x.get("cpuCappedAtStart") is False
                   and x.get("exitCode") == 0 for x in c["launches"])
           and "engineCommand" not in c and not c.get("protocolFlags"),
           f"flat llama-bench: conditions.launches = both commands in order, the row's cooldown=1 before the "
           f"decode launch, each launch's cap reads (got {c.get('launches')})")
        log = open(os.path.join(out_lb, r["provenance"]["rawLog"])).read()
        ok(log.startswith("===LAUNCH 1/2 prefill===\n") and "\n===LAUNCH 2/2 decode===\n" in log
           and log.count("===ENGINE_OUTPUT===") == 2 and log.count("EXIT_CODE=0") == 2,
           "flat llama-bench: the record's log holds both consoles, each under its launch line")
    else:
        ok(False, f"one flat llama-bench record (got {len(lb)})")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"), cells_lb,
                        "--dry-run"], env=dict(env, ROUNDS="1"), capture_output=True, text=True)
    plan = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    shell_lb = "cd /data/local/tmp/llmbench && LD_LIBRARY_PATH=. taskset f0 "
    ok(p.returncode == 0 and len(plan) == 1
       and [(x["phase"], x["command"]) for x in plan[0].get("launches", [])]
       == [("prefill", shell_lb + want_lb[0]), ("decode", shell_lb + want_lb[1])]
       and plan[0]["command"] == shell_lb + want_lb[0] and plan[0].get("launchCooldownSeconds") == 0,
       f"--dry-run plans a llama-bench row's two launches (command = the first; round mode: COOLDOWN between "
       f"them): {plan}")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime",
                        "llama.cpp", "--model-id", "fake/gguf", "--file", gguf_model, "--task",
                        "native-benchmark-1024x256", "--runs", "1", "--out", os.path.join(tmp, "unused"),
                        "--launch-cooldown", "7", "--dry-run"], env=env, capture_output=True, text=True)
    plan = json.loads(p.stdout) if p.returncode == 0 and p.stdout.startswith("{") else {}
    ok([(x["phase"], x["command"]) for x in plan.get("launches", [])]
       == [("prefill", shell_lb + want_lb[0] + " >/data/local/tmp/llmbench/run_out.txt 2>&1 </dev/null"),
           ("decode", shell_lb + want_lb[1] + " >/data/local/tmp/llmbench/run_out.txt 2>&1 </dev/null")]
       and plan.get("command") == plan["launches"][0]["command"] and plan.get("launchCooldownSeconds") == 7,
       f"run_cell --dry-run plans the two launches and the cooldown between them: {p.stdout.strip()[:300]!r}")

    # check 2: a launch whose console does not show the cell's device — none of the device
    # lines (the b11469 chat tool at its default verbosity), another device's lines, or a
    # partial offload — is kept, flagged backend-not-registered, listed in FAILURES.txt, and
    # leaves the pool: summary backend_registered false, out of arm_row; the shown run pools.
    cells_n2 = os.path.join(tmp, "n2.cells")
    with open(cells_n2, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf {npu_cell.replace('runs=1', 'runs=4')}\n")
    partial = [ln.replace("offloaded 29/29", "offloaded 20/29") for ln in SIDE_LINES["HTP0"]]
    json.dump([[], SIDE_LINES["GPUOpenCL"], partial, None], open(os.path.join(state, "side_lines.json"), "w"))
    schedule([70.0, 88.0, 71.0, 73.0])
    print("--- campaign N2 (npu launches without the HTP0 lines: none, the GPU's, 20/29 offloaded; then a shown one)")
    rc = run_campaign(dict(env, CAMPAIGN="selftest-n2", BENCH_RAW_ROOT=side_raw), cells_n2)
    os.remove(os.path.join(state, "side_lines.json"))
    ok(rc == 0, f"campaign N2 exits 0 (got {rc})")
    out_n2 = os.path.join(side_raw, "selftest-n2", "app-path-android")
    n2 = [r for _, r in records(out_n2, "llama.cpp-npu_")]
    got_n2 = [(r["conditions"].get("protocolFlags") or None, r["metrics"].get("decodeTokensPerSecond")) for r in n2]
    ok(got_n2 == [(["backend-not-registered"], 70.0), (["backend-not-registered"], 88.0),
                  (["backend-not-registered"], 71.0), (None, 73.0)],
       f"no device lines / another device's / 20 of 29 layers: flagged backend-not-registered, record and rate "
       f"kept; the run that shows HTP0 is not flagged (got {got_n2})")
    ok(len(n2) == 4 and n2[0]["conditions"].get("backendRegistered") == []
       and any("using device GPUOpenCL" in ln for ln in n2[1]["conditions"].get("backendRegistered", [])),
       "the record carries the lines it had: none, or the other device's")
    fails_n2 = os.path.join(out_n2, "FAILURES.txt")
    fails_n2 = open(fails_n2).read().splitlines() if os.path.exists(fails_n2) else []
    ok(fails_n2 == ["llama.cpp-npu fake/gguf short-chat rc=1"] * 3,
       f"each flagged launch is a failed launch, listed under its arm: {fails_n2}")

    # GPU: the first chat launch on an empty program cache is the cache build (firstEver,
    # marker written); the next is not; a re-pushed build (cache dir emptied, marker kept)
    # builds again and is labelled again
    cells_g4 = os.path.join(tmp, "g4.cells")
    with open(cells_g4, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat runs=2 backend=gpu engine-build=b11469-snapdragon "
                 f"file={gguf_model}\n")
    schedule([88.5, 88.8])
    print("--- campaign G4 (llama.cpp-gpu: OpenCL program cache built by run 1)")
    rc = run_campaign(dict(env, CAMPAIGN="selftest-g4", BENCH_RAW_ROOT=side_raw), cells_g4)
    ok(rc == 0, f"campaign G4 exits 0 (got {rc})")
    gpu = [r for _, r in records(os.path.join(side_raw, "selftest-g4", "app-path-android"), "llama.cpp-gpu_")]
    ok([r["metrics"].get("firstEver") for r in gpu] == [True, False]
       and all(r["conditions"].get("ggmlDevice") == "GPUOpenCL" and not r["conditions"].get("protocolFlags")
               and "GGML_HEXAGON_DEVICES" not in r["conditions"]["engineCommand"] for r in gpu)
       and glob.glob(os.path.join(dev, "markers", "*.llama.cpp-gpu.*.cachebuilt")),
       f"gpu: run 1 on an empty cache is firstEver, run 2 is not, marker written, no HTP device env "
       f"(got {[r['metrics'].get('firstEver') for r in gpu]})")
    for f in glob.glob(os.path.join(eng, "clcache", "*.clbin")):
        os.remove(f)
    schedule([88.1, 88.6])
    rc = run_campaign(dict(env, CAMPAIGN="selftest-g5", BENCH_RAW_ROOT=side_raw), cells_g4)
    gpu5 = [r for _, r in records(os.path.join(side_raw, "selftest-g5", "app-path-android"), "llama.cpp-gpu_")]
    ok(rc == 0 and [r["metrics"].get("firstEver") for r in gpu5] == [True, False],
       "gpu: an emptied program cache relabels the next launch firstEver even with the marker on the device")

    # Both native launches inherit the trial setting. A missing witness in either launch fails the run.
    stage_llama("b13642-snapdragon")
    cells_fa = os.path.join(tmp, "onchip.cells")
    with open(cells_fa, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf native-benchmark-1024x256 runs=1 backend=gpu "
                 f"engine-build=b13642-snapdragon file={gguf_model} set=onchip:1\n")
    for name, value, missing in (("fa-both", "1", False), ("fa-one", "1", True), ("fa-off", "0", False)):
        if value == "0":
            with open(cells_fa) as fh:
                line = fh.read()
            with open(cells_fa, "w") as fh:
                fh.write(line.replace("onchip:1", "onchip:0+threads:6"))
        if missing:
            open(os.path.join(state, "no_gmem_decode"), "w").close()
        out_fa = os.path.join(side_raw, name, "app-path-android")
        run_campaign(dict(env, CAMPAIGN=name, BENCH_RAW_ROOT=side_raw), cells_fa)
        got = [r for _, r in records(out_fa, "llama.cpp-gpu_")]
        names = ["kernel_flash_attn_gmem"] + ([] if missing else ["kernel_flash_attn_gmem_decode"])
        settings = "onchip:0+threads:6" if value == "0" else "onchip:1"
        failures = os.path.join(out_fa, "FAILURES.txt")
        failed = open(failures).read().splitlines() if os.path.isfile(failures) else []
        wanted = (f"llama.cpp-gpu fake/gguf native-benchmark-1024x256 set={settings} "
                  f"context-tokens=default file={gguf_model} rc=1")
        conditions = got[0]["conditions"] if len(got) == 1 else {}
        ok(len(got) == 1 and conditions.get("openclFaGmem") == (names if value == "1" else None)
           and conditions.get("settings") == settings
           and conditions.get("protocolFlags", []) == (["opencl-fa-gmem-not-seen"] if missing else [])
           and failed == ([wanted] * 2 if missing else [])
           and len(glob.glob(os.path.join(out_fa, "*.json.attempt1"))) == int(missing)
           and len(conditions["launches"]) == 2
           and all(f"GGML_OPENCL_FA_GMEM={value} " in launch["engineCommand"]
                   and "GGML_OPENCL_KERNEL_CACHE_DEBUG=1 " in launch["engineCommand"]
                   and " --verbose" not in launch["engineCommand"] for launch in conditions["launches"]),
           f"llama-bench onchip: both launches receive the setting and diagnostics ({name}, failures {failed})")
        ok(len(got) == 1 and all(got[0]["metrics"].get(key) for key in ("promptTokensPerSecond", "decodeTokensPerSecond")),
           f"llama-bench onchip: both JSON measures survive the cache diagnostics ({name})")

    # the witness reads the libs: a side build whose libggml-hexagon.so is not the pin's
    # stamps 'unknown' with the lib named; a side build that is not on the device stops
    # the cell before any launch (no record, listed in FAILURES.txt)
    hexagon = os.path.join(eng, "lib", "libggml-hexagon.so")
    with open(hexagon, "w") as fh:
        fh.write("sha256=" + "0" * 64)
    cells_w = os.path.join(tmp, "w.cells")
    with open(cells_w, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf {npu_cell}\n"
                 f"android llama.cpp fake/gguf native-benchmark-1024x256 runs=1 backend=npu "
                 f"engine-build=b0-not-pushed file={gguf_model}\n")
    schedule([73.0])
    if os.path.exists(cmds):
        os.remove(cmds)
    print("--- campaign W (a lib that is not the pin's; a side build that is not on the device)")
    rc = run_campaign(dict(env, CAMPAIGN="selftest-w", BENCH_RAW_ROOT=side_raw), cells_w)
    with open(hexagon, "w") as fh:
        fh.write("sha256=" + pin["so_files"]["libggml-hexagon.so"])
    out_w = os.path.join(side_raw, "selftest-w", "app-path-android")
    w = [r for _, r in records(out_w, "llama.cpp-npu_")]
    fails_w = os.path.join(out_w, "FAILURES.txt")
    fails_w = open(fails_w).read().splitlines() if os.path.exists(fails_w) else []
    # every pin whose llama-cli matches the device's is named with its unmatched libs (b13098 and b13132
    # share the fake device's llama-cli), so the check reads the clause of the pin under test
    ok(len(w) == 1 and w[0]["engineVersion"].startswith("unknown (")
       and w[0]["engineVersion"].endswith(" unmatched in android/engine-pins.json)")
       and any("on-device b11469-snapdragon llama-cli with lib libggml-hexagon.so" + tail
               in w[0]["engineVersion"] for tail in ("; ", " unmatched in android/engine-pins.json)")),
       f"a lib off the pin stamps 'unknown' and names the lib (got {[r['engineVersion'] for r in w]})")
    ok(fails_w == ["llama.cpp-npu fake/gguf native-benchmark-1024x256 rc=1"]
       and len(open(cmds).read().splitlines()) == 1,
       f"a side build that is not on the device: no launch, no record, one FAILURES.txt line: {fails_w}")

    # the summary and the pool: backend_registered true / false / empty, and arm_row leaves
    # the false runs out (campaign N2: three flagged, one shown -> a pool of one)
    with patch.object(build_summary, "ROOT", side_root), \
         patch.object(build_summary, "OUT", os.path.join(side_root, "summary")):
        os.makedirs(build_summary.OUT, exist_ok=True)
        path, _ = build_summary.build_device()
    side_rows = list(csv.DictReader(open(path)))
    rows_n2 = [r for r in side_rows if r["campaign"] == "results/raw/selftest-n2"]
    ok([r["backend_registered"] for r in rows_n2] == ["false", "false", "false", "true"]
       and {r["backend_registered"] for r in side_rows if r["runtime"] == "llama.cpp"} == {""},
       f"summary: backend_registered false / true on the side build's runs, empty on the CPU arm's "
       f"(got {[r['backend_registered'] for r in rows_n2]})")
    a = arm_row(rows_n2) if rows_n2 else {}  # no rows = a runner that wrote no record: a FAIL, not a crash
    ok((a.get("cold_n"), a.get("cold_median"), a.get("backend_off_n")) == (1, 73.0, 3),
       f"arm_row: the three flagged runs are out of the pool, counted (cold_n, cold_median, backend_off_n = "
       f"{(a.get('cold_n'), a.get('cold_median'), a.get('backend_off_n'))})")

    # check 3 (campaign N's record; the others: campaign A's and the round campaign's)
    check_llama_layout(cpu_n, 1, "legacy")

    # check 4: thinking per model family (2026-10-19, budget-mode-rule): a Gemma 4 GGUF row, on
    # the flat build and on a side build, hands llama-cli's template enable_thinking = false as
    # one word for the phone's shell; a Qwen3 row hands nothing (the template's default). The
    # records say which (conditions.chatMode / thinking), and --dry-run plans the same lines.
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import run_cell
    think_raw = os.path.join(tmp, "think", "results", "raw")
    kwargs = "--chat-template-kwargs '{\"enable_thinking\":false}'"
    g4_dev = f"/data/local/tmp/llmbench/models/unsloth_gemma-4-E2B-it-GGUF_{os.path.basename(gguf_model)}"
    cells_t = os.path.join(tmp, "t.cells")
    with open(cells_t, "w") as fh:
        fh.write(f"android llama.cpp unsloth/gemma-4-E2B-it-GGUF short-chat runs=1 file={gguf_model}\n"
                 f"android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat runs=1 file={gguf_model}\n"
                 f"android llama.cpp unsloth/gemma-4-E2B-it-GGUF {npu_cell}\n")
    if os.path.exists(cmds):
        os.remove(cmds)
    schedule([14.1, 20.0, 73.0])
    print("--- campaign T (thinking per model family: Gemma 4 off on the flat and the side build, Qwen3 the template's)")
    rc = run_campaign(dict(env, CAMPAIGN="selftest-t", BENCH_RAW_ROOT=think_raw, BENCH_LLAMA_LENGTHS="1"), cells_t)
    ok(rc == 0, f"campaign T exits 0 (got {rc})")
    shells_t = open(cmds).read().splitlines() if os.path.exists(cmds) else []
    flat_g4 = [s for s in shells_t if f" ./llama-cli -lv 4 -m {g4_dev} " in s]
    flat_q3 = [s for s in shells_t if " ./llama-cli -lv 4 -m /data/local/tmp/llmbench/models/unsloth_Qwen3-0.6B-GGUF_" in s]
    side_g4 = [s for s in shells_t if f" {eng_dev}/bin/llama-cli -lv 4 -m {g4_dev} " in s]
    words = shlex.split(flat_g4[0]) if flat_g4 else []
    ok(len(shells_t) == 3 and len(flat_g4) == len(flat_q3) == len(side_g4) == 1
       and flat_g4[0].endswith(" --temp 0 --top-p 1 -st " + kwargs + " --spec-type none")
       and flat_q3[0].endswith(" --temp 0 --top-p 1 -st --spec-type none") and "chat-template-kwargs" not in flat_q3[0]
       and f" -st {kwargs} -ngl 99 -fa on -ub 1024 --device HTP0" in side_g4[0]
       and [w for i, w in enumerate(words[1:]) if words[i] == "--chat-template-kwargs"]
       == ['{"enable_thinking":false}'],
       f"thinking: Gemma 4 hands the template enable_thinking=false, one shell word (flat and side "
       f"build); Qwen3 hands nothing: {shells_t}")
    conds_t = {(r["runtime"], r["model"]["id"]): r["conditions"]
               for _, r in records(os.path.join(think_raw, "selftest-t", "app-path-android"), "llama.cpp")}
    got = {k: (c.get("chatMode"), c.get("thinking", "absent")) for k, c in conds_t.items()}
    off = ("single-turn, GGUF template, enable_thinking=false (-st --chat-template-kwargs)", False)
    ok(got == {("llama.cpp", "unsloth/gemma-4-E2B-it-GGUF"): off,
               ("llama.cpp", "unsloth/Qwen3-0.6B-GGUF"): ("single-turn template default (-st)", "template-default"),
               ("llama.cpp-npu", "unsloth/gemma-4-E2B-it-GGUF"): off}
       and kwargs in conds_t.get(("llama.cpp-npu", "unsloth/gemma-4-E2B-it-GGUF"), {}).get("engineCommand", ""),
       f"thinking: conditions.chatMode / thinking per family, the side build's engineCommand carries the "
       f"flag (got {got})")
    lengths = {k[1]: (m.get("promptTokenCount"), m.get("generatedTokenCount")) for k, m in
               (((r["runtime"], r["model"]["id"]), r["metrics"])
                for _, r in records(os.path.join(think_raw, "selftest-t", "app-path-android"), "llama.cpp")) if k[0] == "llama.cpp"}
    ok(lengths == {"unsloth/gemma-4-E2B-it-GGUF": (19, 128), "unsloth/Qwen3-0.6B-GGUF": (19, 128)},
       f"BENCH_LLAMA_LENGTHS=1: the lengths of the prompt and of the reply come from llama-cli's log (got {lengths})")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"), cells_t,
                        "--dry-run"], env=dict(env, ROUNDS="1"), capture_output=True, text=True)
    plan = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    ok(p.returncode == 0 and [kwargs in d.get("command", "") for d in plan] == [True, False, True],
       f"thinking: --dry-run plans the flag per family: {[d.get('command', '')[-70:] for d in plan]}")
    family = getattr(run_cell, "thinking", lambda model: "?")
    ok([family(m) for m in ("unsloth/Gemma-4-E4B-it-GGUF", "unsloth/Qwen3-1.7B-GGUF",
                            "google/gemma-3-1b-it-qat-q4_0-gguf", g4_dev, "openbmb/MiniCPM5-2B-GGUF",
                            "unsloth/Qwen3.5-9B-GGUF", "ggml-org/Qwen3.5-0.8B-GGUF")] == [False, None, None, False, True, True, False],
       "thinking: the family check reads 'gemma-4' in any case, in a model id or a device path; "
       "not Gemma 3, not Qwen3; MiniCPM5 and Qwen3.5 9B are told to think, as they do by themselves")

    # --- LiteRT-LM on the NPU (2026-10-08): a LiteRT-LM runtime build with the Qualcomm
    # dispatch and QNN libraries, flat in DEV/engines/<tag> (the skel in dsp/), an own AOT
    # bundle side-loaded by path. The build's pin is registered on the first device run, so
    # the witness reads a fixture registry here (BENCH_TEST_PINS = the real one + this tag).
    npu_tag = "main-20260821-selfbuilt"
    npu_eng = os.path.join(dev, "engines", npu_tag)
    npu_files = ["litert_lm_advanced_main", "libLiteRtDispatch_Qualcomm.so", "libGemmaModelConstraintProvider.so",
                 "libQnnHtp.so", "libQnnSystem.so", "libQnnHtpV81Stub.so", "dsp/libQnnHtpV81Skel.so"]
    npu_sha = {name: hashlib.sha256(("fixture " + name).encode()).hexdigest() for name in npu_files}
    os.makedirs(os.path.join(npu_eng, "dsp"))
    for name in npu_files:
        with open(os.path.join(npu_eng, name), "w") as fh:
            fh.write("sha256=" + npu_sha[name])
    fixture_pins = json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))
    fixture_pins["litert-lm"][npu_tag] = {"built": "compiled 2026-08-21, tested 2026-08-23",
                                          "litert_lm_advanced_main_sha256": npu_sha["litert_lm_advanced_main"],
                                          "so_files": {n: npu_sha[n] for n in npu_files[1:]}}
    pins_path = os.path.join(tmp, "engine-pins.fixture.json")
    json.dump(fixture_pins, open(pins_path, "w"))
    npu_bundle = os.path.join(tmp, "npu", "model_qualcomm_SM8850.litertlm")
    os.makedirs(os.path.dirname(npu_bundle))
    with open(npu_bundle, "w") as fh:
        fh.write("weights of an own NPU export")
    npu_cell = f"short-chat backend=npu engine-build={npu_tag} file={npu_bundle}"
    env_l = dict(env, BENCH_TEST_PINS=pins_path)
    model_l = "/data/local/tmp/llmbench/models/Qwen_Qwen3-0.6B_model_qualcomm_SM8850.litertlm"
    env_litert_npu = (f'LD_LIBRARY_PATH={NPU_ENG} '
                      f'ADSP_LIBRARY_PATH="{NPU_ENG}/dsp;/system/lib/rfsa/adsp;/vendor/lib/rfsa/adsp;/dsp"')
    cmd_litert_npu = (f"{NPU_ENG}/litert_lm_advanced_main --backend=npu --model_path={model_l} "
                      "--input_prompt_file=/data/local/tmp/llmbench/prompts/short-chat.txt --max_output_tokens=128 "
                      "--async=false --benchmark --benchmark_prefill_tokens=0 --benchmark_decode_tokens=0 "
                      f"--use_hw_cache_update_for_npu=false --litert_dispatch_lib_dir={NPU_ENG}")

    # check L1: a LiteRT-LM NPU cell's records — the arm litert-lm-npu, stamped with the build
    # by its witness (the tool and six libs, the skel under dsp/), the engine's NPU lines in
    # backendRegistered, the HW cache update off as the engine echoed it, the bundle's fixed
    # cache, the build's env and flags in engineCommand, the reply text-checked with the
    # engine's log lines taken out of it, rssBasis saying the NPU's buffers are outside RSS;
    # the first launch labelled by litert's cache marker. An export the runner cannot name by
    # its sha256 keeps quantization "unrecorded" and an unrecorded cache length.
    cells_l = os.path.join(tmp, "l.cells")
    with open(cells_l, "w") as fh:
        fh.write(f"android litert-lm Qwen/Qwen3-0.6B {npu_cell} runs=2\n")
    if os.path.exists(cmds):
        os.remove(cmds)
    schedule([66.4, 66.9])
    print("--- campaign L (litert-lm-npu: the NPU build's launch, two runs)")
    rc = run_campaign(dict(env_l, CAMPAIGN="selftest-l", BENCH_RAW_ROOT=side_raw), cells_l)
    ok(rc == 0, f"campaign L exits 0 (got {rc})")
    out_l = os.path.join(side_raw, "selftest-l", "app-path-android")
    lnpu = [r for _, r in records(out_l, "litert-lm-npu_")]
    ok([r.get("release_day") for r in lnpu] == ["2026-08-21"] * 2, "first date in the NPU build note")
    if len(lnpu) == 2:
        r = lnpu[0]
        c = r["conditions"]
        ok((r["runtime"], r["engineVersion"], r["engineArtifact"])
           == ("litert-lm-npu", npu_tag, npu_sha["litert_lm_advanced_main"]),
           f"litert npu: runtime litert-lm-npu, engineVersion {npu_tag} (tool + 6 libs matched, the skel "
           f"under dsp/), engineArtifact = the build's tool (got {r['runtime']}, {r['engineVersion']})")
        ok(c.get("backendRegistered") == NPU_REGISTERED and not c.get("protocolFlags"),
           f"litert npu: backendRegistered = the engine's NPU lines (addresses as <addr>), not flagged "
           f"(got {c.get('backendRegistered')}, flags {c.get('protocolFlags')})")
        ok((c.get("engineBuild"), c.get("hwCacheUpdateForNpu"), c.get("contextTokens"), c.get("sampler"))
           == (npu_tag, False, "aot-fixed (cache length unrecorded)", "engine-default")
           and r["model"]["quantization"] == "unrecorded (artifact name carries no quant label)",
           f"litert npu: engineBuild, hwCacheUpdateForNpu false (the engine's echo), the AOT cache, and an "
           f"unknown export unlabelled (got {c.get('engineBuild')}, {c.get('hwCacheUpdateForNpu')}, "
           f"{c.get('contextTokens')}, {r['model']['quantization']!r})")
        ok(c.get("engineCommand") == f"{env_litert_npu} {cmd_litert_npu}",
           f"litert npu: engineCommand = the build's env + advanced_main with --benchmark on the real prompt, "
           f"the HW cache update off, the build's dispatch dir: {c.get('engineCommand')!r}")
        text = open(os.path.join(out_l, r["provenance"].get("decodedText", "missing"))).read() \
            if r["provenance"].get("decodedText") else ""
        ok(c.get("textCheck", {}).get("status") == "PASS" and text.startswith("[thought] " + ON_TASK[:70])
           and ON_TASK[70:] in text and "profile summary" not in text and "Source Location" not in text,
           f"litert npu: the reply is text-checked (PASS), the engine's log lines taken out of it: {text!r}")
        m = r["metrics"]
        ok((m.get("decodeTokensPerSecond"), m.get("promptTokensPerSecond"), m.get("promptTokenCount"),
            m.get("generatedTokenCount"), m.get("firstTokenLatencyMS"), m.get("coldRun"))
           == (66.4, 1978.02, 18, 128, 50.0, True)
           and r["provenance"]["rssBasis"].endswith("the NPU's buffers (Hexagon, through the Qualcomm dispatch "
                                                    "and QNN) are not in VmRSS / VmHWM"),
           f"litert npu: BenchmarkInfo parsed, rssBasis says the NPU's buffers are outside RSS (got {m})")
        ok([x["metrics"].get("firstEver") for x in lnpu] == [True, False]
           and os.path.exists(os.path.join(dev, "markers", os.path.basename(model_l) + ".npu.cachebuilt")),
           f"litert npu: litert's cache marker: run 1 firstEver, run 2 not "
           f"(got {[x['metrics'].get('firstEver') for x in lnpu]})")
    else:
        ok(False, f"two litert-lm-npu records (got {len(lnpu)})")
    shells = open(cmds).read().splitlines() if os.path.exists(cmds) else []
    ok(len(shells) == 2 and all(s == f"cd /data/local/tmp/llmbench && {env_litert_npu} taskset f0 {cmd_litert_npu}"
                                for s in shells),
       f"litert npu: the engine shell runs the build's own dir and libs: {shells[:1]}")
    ok(not glob.glob(os.path.join(out_l, "FAILURES.txt")), "litert npu: no failed launch")

    # check L2: a launch whose lines do not show the NPU dispatch — none at all, the NPU
    # registered while nothing was dispatched to it (the model on XNNPACK), the dispatch
    # without the NPU's registration — is kept, flagged backend-not-registered, a failed launch
    # (FAILURES.txt), summary backend_registered false and out of arm_row's pool; the shown run
    # pools. A lib off the build's pin (the skel under dsp/) stamps 'unknown' and names it.
    cells_l2 = os.path.join(tmp, "l2.cells")
    with open(cells_l2, "w") as fh:
        fh.write(f"android litert-lm Qwen/Qwen3-0.6B {npu_cell} runs=4\n")
    no_dispatch = [ln for ln in NPU_LINES if "DispatchDelegate" not in ln and "QNN context" not in ln]
    no_register = [ln for ln in NPU_LINES if "name=NpuAccelerator" not in ln and "accelerator registered." not in ln]
    json.dump([[], no_dispatch, no_register, None], open(os.path.join(state, "npu_lines.json"), "w"))
    schedule([70.0, 88.0, 71.0, 73.0])
    print("--- campaign L2 (litert npu launches without the NPU lines: none, registered but not dispatched, "
          "dispatched but not registered; then a shown one)")
    rc = run_campaign(dict(env_l, CAMPAIGN="selftest-l2", BENCH_RAW_ROOT=side_raw), cells_l2)
    os.remove(os.path.join(state, "npu_lines.json"))
    ok(rc == 0, f"campaign L2 exits 0 (got {rc})")
    out_l2 = os.path.join(side_raw, "selftest-l2", "app-path-android")
    l2 = [r for _, r in records(out_l2, "litert-lm-npu_")]
    got_l2 = [(r["conditions"].get("protocolFlags") or None, r["metrics"].get("decodeTokensPerSecond")) for r in l2]
    ok(got_l2 == [(["backend-not-registered"], 70.0), (["backend-not-registered"], 88.0),
                  (["backend-not-registered"], 71.0), (None, 73.0)],
       f"no NPU lines / registered but not dispatched / dispatched but not registered: flagged "
       f"backend-not-registered, record and rate kept; the shown run is not flagged (got {got_l2})")
    ok(len(l2) == 4 and l2[0]["conditions"].get("backendRegistered") == []
       and l2[0]["conditions"].get("hwCacheUpdateForNpu") is None
       and not any("DispatchDelegate" in ln for ln in l2[1]["conditions"].get("backendRegistered", []))
       and "Choose backend: npu" in l2[1]["conditions"].get("backendRegistered", []),
       "the record carries the lines it had (none: no echo either, hwCacheUpdateForNpu null)")
    fails_l2 = os.path.join(out_l2, "FAILURES.txt")
    fails_l2 = open(fails_l2).read().splitlines() if os.path.exists(fails_l2) else []
    ok(fails_l2 == ["litert-lm-npu Qwen/Qwen3-0.6B short-chat rc=1"] * 3,
       f"each flagged launch is a failed launch, listed under its arm: {fails_l2}")
    skel = os.path.join(npu_eng, "dsp", "libQnnHtpV81Skel.so")
    with open(skel, "w") as fh:
        fh.write("sha256=" + "0" * 64)
    cells_l3 = os.path.join(tmp, "l3.cells")
    with open(cells_l3, "w") as fh:
        fh.write(f"android litert-lm Qwen/Qwen3-0.6B {npu_cell} runs=1\n")
    schedule([73.0])
    run_campaign(dict(env_l, CAMPAIGN="selftest-l3", BENCH_RAW_ROOT=side_raw), cells_l3)
    with open(skel, "w") as fh:
        fh.write("sha256=" + npu_sha["dsp/libQnnHtpV81Skel.so"])
    l3 = [r for _, r in records(os.path.join(side_raw, "selftest-l3", "app-path-android"), "litert-lm-npu_")]
    ok(len(l3) == 1 and l3[0]["engineVersion"] == f"unknown (on-device {npu_tag} litert_lm_advanced_main with lib "
                                                  "dsp/libQnnHtpV81Skel.so unmatched in android/engine-pins.json)",
       f"a skel off the build's pin stamps 'unknown' and names it (got {[r['engineVersion'] for r in l3]})")
    with patch.object(build_summary, "ROOT", side_root), \
         patch.object(build_summary, "OUT", os.path.join(side_root, "summary")):
        path, _ = build_summary.build_device()
    rows_l2 = [r for r in csv.DictReader(open(path)) if r["campaign"] == "results/raw/selftest-l2"]
    ok([r["backend_registered"] for r in rows_l2] == ["false", "false", "false", "true"]
       and {r["runtime"] for r in rows_l2} == {"litert-lm-npu"},
       f"summary: backend_registered false / true on the NPU build's runs "
       f"(got {[r['backend_registered'] for r in rows_l2]})")
    a = arm_row(rows_l2) if rows_l2 else {}
    ok((a.get("cold_n"), a.get("cold_median"), a.get("backend_off_n")) == (1, 73.0, 3),
       f"arm_row: the three flagged runs are out of the pool, counted (cold_n, cold_median, backend_off_n = "
       f"{(a.get('cold_n'), a.get('cold_median'), a.get('backend_off_n'))})")

    # check L4: a LiteRT-LM NPU native-benchmark-1024x256 cell (forced counts): advanced_main with
    # the benchmark counts and no prompt file, the HW cache update on in the command and in the
    # engine's echo; no reply, no text check; the engine's BenchmarkInfo counts are the check —
    # one prefill turn of 1,024 and one decode turn of 256 is a clean run, a prefill of 1,023 or
    # of two turns, or a decode of 255, keeps its record, flagged, a failed launch (FAILURES.txt)
    cells_l4 = os.path.join(tmp, "l4.cells")
    with open(cells_l4, "w") as fh:
        fh.write(f"android litert-lm Qwen/Qwen3-0.6B native-benchmark-1024x256 backend=npu "
                 f"engine-build={npu_tag} file={npu_bundle} runs=3\n")
    json.dump([None, [[1023], [256]], [[512, 512], [255]]], open(os.path.join(state, "npu_counts.json"), "w"))
    if os.path.exists(cmds):
        os.remove(cmds)
    schedule([157.9, 150.0, 151.0])
    print("--- campaign L4 (litert npu native-benchmark-1024x256: counts 1024 / 256, then 1023 / 256, "
          "then 512 + 512 / 255)")
    rc = run_campaign(dict(env_l, CAMPAIGN="selftest-l4", BENCH_RAW_ROOT=side_raw), cells_l4)
    os.remove(os.path.join(state, "npu_counts.json"))
    ok(rc == 0, f"campaign L4 exits 0 (got {rc})")
    out_l4 = os.path.join(side_raw, "selftest-l4", "app-path-android")
    l4 = [r for _, r in records(out_l4, "litert-lm-npu_")]
    cmd_native = (f"{NPU_ENG}/litert_lm_advanced_main --backend=npu --model_path={model_l} --benchmark "
                  "--benchmark_prefill_tokens=1024 --benchmark_decode_tokens=256 --async=false "
                  f"--use_hw_cache_update_for_npu=true --litert_dispatch_lib_dir={NPU_ENG}")
    if len(l4) == 3:
        r = l4[0]
        c = r["conditions"]
        nb = c.get("nativeBenchmark", {})
        ok((r["runtime"], r["engineVersion"], r["task"]) == ("litert-lm-npu", npu_tag, "native-benchmark-1024x256")
           and c.get("engineCommand") == f"{env_litert_npu} {cmd_native}"
           and c.get("hwCacheUpdateForNpu") is True and c.get("contextTokens") == "aot-fixed (cache length unrecorded)",
           f"litert npu native: the build's advanced_main with the forced counts, no prompt file, the HW cache "
           f"update on (command and echo), the bundle's fixed cache: {c.get('engineCommand')!r}, "
           f"{c.get('hwCacheUpdateForNpu')}")
        ok((nb.get("requestedPrefillTokens"), nb.get("requestedDecodeTokens"), nb.get("prefillTurns"),
            nb.get("loggedPrefillTokens"), nb.get("decodeTurns"), nb.get("loggedDecodeTokens"),
            nb.get("countsMatch")) == (1024, 256, 1, [1024], 1, [256], True)
           and "protocolFlags" not in c and "textCheck" not in c and "decodedText" not in r["provenance"],
           f"litert npu native: BenchmarkInfo's counts in nativeBenchmark (one prefill turn of 1024, one decode "
           f"turn of 256), no flag, no text check (got {nb}, flags {c.get('protocolFlags')})")
        m = r["metrics"]
        ok((m.get("promptTokenCount"), m.get("generatedTokenCount"), m.get("promptTokensPerSecond"),
            m.get("decodeTokensPerSecond"), m.get("firstTokenLatencyMS"), m.get("coldRun"))
           == (1024, 256, 11092.64, 157.9, 100.0, True),
           f"litert npu native: the glog-line BenchmarkInfo parsed (got {m})")
        got = [(x["conditions"].get("protocolFlags"), x["conditions"].get("nativeBenchmark", {}).get("countsMatch"))
               for x in l4]
        ok(got == [(None, True), (["prompt-token-count-mismatch"], False),
                   (["prefill-turns-not-one", "decode-token-count-mismatch"], False)],
           f"litert npu native: 1023 prefill tokens / two prefill turns and 255 decode tokens are flagged, "
           f"the records kept (got {got})")
    else:
        ok(False, f"three litert-lm-npu native records (got {len(l4)})")
    shells = open(cmds).read().splitlines() if os.path.exists(cmds) else []
    ok(len(shells) == 3 and all(s == f"cd /data/local/tmp/llmbench && {env_litert_npu} taskset f0 {cmd_native}"
                                for s in shells),
       f"litert npu native: the engine shell (got {shells[:1]})")
    fails_l4 = os.path.join(out_l4, "FAILURES.txt")
    fails_l4 = open(fails_l4).read().splitlines() if os.path.exists(fails_l4) else []
    ok(fails_l4 == ["litert-lm-npu Qwen/Qwen3-0.6B native-benchmark-1024x256 rc=1"] * 2,
       f"litert npu native: each flagged launch is a failed launch: {fails_l4}")

    # the export this arm runs is named by its sha256 (the label and the cache length its export
    # logs give); the reply extraction on the shapes of the build's real consoles
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import run_cell
    import parsers
    # (getattr: a runner without them is a FAIL line here, not a crash before the checks below)
    own = getattr(run_cell, "own_npu_bundle", None)
    label, ctx = own("f8909326639011c6123126c06c4f7d205857b1915c8b49de6844522fe5d211f2") if own else ("", None)
    ok(ctx == "aot-fixed-1024" and label.startswith("own export, NPU AOT for SM8850: int8 weights")
       and "static-range int16 activations" in label,
       f"own_npu_bundle: the Qwen3 0.6B SM8850 export -> its label and cache (got {label!r}, {ctx!r})")
    label, ctx = own("868a11d5cf85629305a8e310e5acbd1bf8024d7a8c963770e97cfbf442cca246") if own else ("", None)
    ok(ctx == "aot-fixed-2048" and "prefill 1024, cache 2048" in label
       and "static-range int16 activations" in label,
       f"own_npu_bundle: the Qwen3 0.6B SM8850 prefill-1024 export -> its label and cache (got {label!r}, {ctx!r})")
    again = own("89b441f8526cae115a3df25929ccb29bd290229160554e116ff5347411adc7f0") if own else None
    ok(again == (label, ctx), f"own_npu_bundle: the same export written again -> the same label and cache (got {again!r})")
    litert_reply = getattr(parsers, "litert_reply", lambda text: None)
    jit = ("I0000 00:00:1790871082.995872   23069 litert_lm_lib.cc:868] Running single-turn conversation\n"
           "[1] graph_prepare.cc:208::ERROR:could not create op: q::Select.exe\n"
           "[1] QnnDsp <E> validateNativeOps master op validator ElementWiseSelect_ERROR: [qnn_manager.cc:480] \n"
           "[thought] \nOkay, the user is asking what the capital of France is. I know that France has "
           "many cities, but[/thought]\n"
           "INFO: [accelerator_registry.cc:43] DestroyAccelerator: ptr=0xb4000076b6e130d0, name=CpuAccelerator\n")
    garbage = ("I0000 00:00:1790957228.031559   19740 litert_lm_lib.cc:868] Running single-turn conversation\n"
               "[1] graph_prepare.cc:1772::ERROR:Op 0x4e790000280b preparation failed with err:-1\n"
               "<?\n Philippines Philippines Philippines Philippines Philippines Philippines Philippines\n"
               "INFO: [accelerator_registry.cc:43] DestroyAccelerator: ptr=0xb400006d4380b590, name=CpuAccelerator\n")
    ok(litert_reply(jit) == ("[thought] \nOkay, the user is asking what the capital of France is. "
                             "I know that France has many cities, but[/thought]")
       and litert_reply(garbage) == "<?\n Philippines Philippines Philippines Philippines Philippines "
                                    "Philippines Philippines"
       and parsers.text_integrity(litert_reply(garbage) or "")["status"] == "FAIL"
       and litert_reply("no conversation started") == "",
       "litert_reply on the build's own consoles (no BenchmarkInfo, QNN lines, a thought channel; the "
       "HW-cache-update garbage fails the screen)")

    # what a GGUF file adds to temperature 0 stands in the record
    said = [run_cell.engine_command("llama.cpp", backend, f"/m/{name}", "short-chat", "/p", 128, None, None,
                                    engine_dir=folder)[2]
            for name in ("LiquidAI_LFM3-1.7B-GGUF_LFM3-1.7B-Q4_K_M.gguf", "unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf")
            for backend, folder in ((None, None), (None, "/e/b"), ("gpu", "/e/b13368-snapdragon"))]
    ok(said == ["greedy, repeat penalty 1.1 from the model file"] * 3 + ["greedy"] * 3,
       f"llama.cpp's sampler: LFM3 1.7B's file adds a repeat penalty, Qwen3's adds nothing (got {said})")

    # LiteRT-LM v0.18.0's consoles (android/bench/testdata/litert-lm): advanced_main prints
    # BenchmarkInfo on a glog line, echoes the reply on another and ends with an Aggregated
    # block of medians under the same labels; the parsers read the per-call blocks only
    lfx = os.path.join(ROOT, "android", "bench", "testdata", "litert-lm")
    lrd = lambda name: open(os.path.join(lfx, name), encoding="utf-8").read()
    rounded = lambda m: {k: round(v, 6) for k, v in m.items()}
    k1 = lrd("synthetic-v0.18-two.console.txt")
    its, k1_checks = parsers.context_prompt_results(k1, 2048, 256)
    ok([rounded(m) for m in its] == [
        {"firstTokenLatencyMS": 400.0, "promptTokensPerSecond": 30.0, "decodeTokensPerSecond": 32.0,
         "promptTokenCount": 9, "generatedTokenCount": 256},
        {"firstTokenLatencyMS": 350.0, "promptTokensPerSecond": 36.0, "decodeTokensPerSecond": 40.0,
         "promptTokenCount": 9, "generatedTokenCount": 240}]
       and k1_checks == {"allocationWitnessTokens": [2048], "invalidDecodeCount": 0, "protocolFlags": []},
       f"v0.18.0 synthetic prompt: two iterations from the glog-prefixed markers (the Aggregated block is not a third, "
       f"and its medians fill nothing), prefill 9 / 9, decode 256 / 240 tokens, "
       f"no flag (got {its} {k1_checks})")
    k1_texts = parsers.context_prompt_texts(k1)
    ok(len(k1_texts) == 2
       and k1_texts == ["<think>Plan A</think>First example.", "<think>Plan B</think>Second example."]
       and not any("litert_lm_lib.cc" in t or "Loaded OpenCL" in t for t in k1_texts),
       f"v0.18.0 synthetic prompt: expect one reply per iteration matching 'Captured model output', "
       f"no log line in it (got {[t[:60] + ' … ' + t[-30:] for t in k1_texts]})")
    ok(rounded(parsers.parse_litert(lrd("synthetic-v0.18-chat.console.txt"))) == {
        "firstTokenLatencyMS": 400.0, "promptTokensPerSecond": 30.0, "decodeTokensPerSecond": 32.0,
        "promptTokenCount": 9, "generatedTokenCount": 256},
       "v0.18.0 short-chat with a column-zero marker")
    # firstStepMS: the engine's own clock to the first token, past the printed (computed) time to first token
    for backend, ttft, prefill, decode, first in (("gpu", 450, 47.5, 32, 100), ("cpu", 550, 38, 16, 200)):
        log = lrd(f"synthetic-v0.21-{backend}.console.txt")
        its, checks = parsers.context_prompt_results(log, None, 128)
        reply = parsers.litert_reply(log)
        ok([rounded(m) for m in its] == [{
            "firstTokenLatencyMS": ttft, "promptTokensPerSecond": prefill, "decodeTokensPerSecond": decode,
            "promptTokenCount": 19, "generatedTokenCount": 128, "firstStepMS": first}] and not checks["protocolFlags"]
           and reply == log[log.index("[thought]"):log.index("[/thought]") + len("[/thought]")]
           and parsers.text_integrity(reply)["status"] == "PASS",
           f"v0.21.0 {backend} short-chat: Turn 1, 19/128 tokens, thought once, no log or echo ({its})")
        extra = log + "    Decode Turn 2: Processed 1 tokens in 1s duration.\n      Decode Speed: 1.0 tokens/sec.\n"
        ok(parsers.parse_litert(extra)["decodeTokensPerSecond"] == decode,
           f"v0.21.0 {backend} short-chat: a later decode speed cannot replace Turn 1")
        ok("iteration-1-output-budget-exceeded" in parsers.context_prompt_results(log, None, 127)[1]["protocolFlags"],
           f"v0.21.0 {backend} short-chat: an overrun stays flagged")
    proto = lrd("synthetic-v0.18.0-gpu-native-benchmark-1024x256.console.txt")
    per_call = {"firstTokenLatencyMS": 1250.0, "promptTokensPerSecond": 1000.0, "decodeTokensPerSecond": 25.0,
                "promptTokenCount": 1024, "generatedTokenCount": 256}
    # the block LogAggregatedMetrics prints after more than one iteration, other values
    agg = ("I0000 00:00:1792000016.600000   20000 litert_lm_lib.cc:584] Aggregated BenchmarkInfo "
           "(median of 2 iterations):\n  Time to first token: 9.99 s\n"
           "--------------------------------------------------\n"
           "    Prefill Turn 1:\n      Prefill Speed: 1.11 tokens/sec.\n"
           "    Decode Turn 1:\n      Decode Speed: 2.22 tokens/sec.\n"
           "--------------------------------------------------\n")
    ok(rounded(parsers.parse_litert(proto)) == per_call
       and rounded(parsers.parse_litert(proto.replace("EXIT_CODE=0", agg + "EXIT_CODE=0"))) == per_call
       and len(parsers.parse_litert_iterations(proto)) == 1,
       "v0.18.0 protocol (synthetic, from litert_lm_lib.cc): the per-call BenchmarkInfo's values, the "
       "same with an Aggregated block after it")
    # LiteRT-LM main@b7c40ea81 (the 2026-10-20 side build) prints two prefill turns per 1K iteration: Turn 1
    # = the prompt (1355 tokens), Turn 2 = 2 tokens after the reply (outside the TTFT); the prompt's count
    # and speed are Turn 1's (before 2026-10-20: the counts summed, the last turn's speed, 23.1 tok/s)
    k2 = lrd("s26-main-b7c40ea81-gpu-qwen3-0.6b-long-context-1024-gen256.console.txt")
    its2, k2_checks = parsers.context_prompt_results(k2, 2048, 256)
    ok([rounded(m) for m in its2] == [
        {"firstTokenLatencyMS": 720.0, "promptTokensPerSecond": 1919.14, "decodeTokensPerSecond": 65.55,
         "promptTokenCount": 1355, "generatedTokenCount": 256},
        {"firstTokenLatencyMS": 700.0, "promptTokensPerSecond": 1967.87, "decodeTokensPerSecond": 69.16,
         "promptTokenCount": 1355, "generatedTokenCount": 256}]
       and k2_checks["protocolFlags"] == [],
       f"main@b7c40ea81 1K: Prefill Turn 1's count and speed, not the second turn's (got {its2} {k2_checks})")
    # LiteRT-LM v0.19.0 (the release build, Galaxy S26, 2026-10-31): short chat runs two prefill turns too (Turn 2
    # = 148 tokens after the reply), the 1K task two per iteration (Turn 2 = 2 tokens) and an Aggregated block after
    # them, the protocol path one; the values are the stored records' (results/raw/2026-10-31-v0190-paths-s26-android)
    v19 = lambda task: lrd(f"s26-v0.19.0-gpu-qwen3-0.6b-{task}.console.txt")
    ok(rounded(parsers.parse_litert(v19("short-chat"))) == {
        "firstTokenLatencyMS": 150.0, "promptTokensPerSecond": 139.3, "decodeTokensPerSecond": 82.08,
        "promptTokenCount": 19, "generatedTokenCount": 468},
       "v0.19.0 short-chat: Prefill Turn 1 (19 tokens at 139.30 tok/s), not Turn 2 (148 at 525.64)")
    its3, k3_checks = parsers.context_prompt_results(v19("long-context-1024-gen256"), 2048, 256)
    ok([rounded(m) for m in its3] == [
        {"firstTokenLatencyMS": 1090.0, "promptTokensPerSecond": 1257.17, "decodeTokensPerSecond": 70.23,
         "promptTokenCount": 1355, "generatedTokenCount": 256},
        {"firstTokenLatencyMS": 1150.0, "promptTokensPerSecond": 1188.83, "decodeTokensPerSecond": 73.5,
         "promptTokenCount": 1355, "generatedTokenCount": 256}]
       and k3_checks == {"allocationWitnessTokens": [2048], "invalidDecodeCount": 0, "protocolFlags": []},
       f"v0.19.0 1K: two iterations, Prefill Turn 1 each, the Aggregated block no third (got {its3} {k3_checks})")
    v19p = v19("native-benchmark-1024x256")
    ok(rounded(parsers.parse_litert(v19p)) == {
        "firstTokenLatencyMS": 700.0, "promptTokensPerSecond": 1482.53, "decodeTokensPerSecond": 74.57,
        "promptTokenCount": 1024, "generatedTokenCount": 256}
       and len(parsers.parse_litert_iterations(v19p)) == 1,
       "v0.19.0 protocol: one prefill turn of 1024 tokens, one decode turn of 256")

    # the cells grammar of the side builds (validate_cells) and the runner's refusals
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import validate_cells
    grammar = [
        ("android llama.cpp m/g short-chat backend=npu engine-build=b11469-snapdragon file=x.gguf", None),
        ("android llama.cpp m/g native-benchmark-1024x256 backend=gpu engine-build=b11469-snapdragon file=x.gguf", None),
        ("android litert-lm m/l short-chat backend=npu engine-build=main-20260821-selfbuilt file=x.litertlm", None),
        ("android litert-lm m/l long-context-1024-gen256 backend=npu engine-build=main-20260821-selfbuilt "
         "file=x.litertlm context-tokens=2048 exclude=aot-cache-length-1024", None),
        ("android llama.cpp m/g short-chat backend=cpu file=x.gguf", "takes backend=npu|gpu"),
        ("android llama.cpp m/g short-chat backend=npu file=x.gguf", "go together"),
        # engine-build= alone: a CPU side build of the arm llama.cpp (e.g. one built from source)
        ("android llama.cpp m/g short-chat engine-build=src-ff5a23376725 file=x.gguf", None),
        ("android executorch own-export/q-ctx2048 short-chat backend=xnnpack local=1 file=Qwen3-0.6B-x.pte "
         "recipe=r engine-build=v1.5.1-rebuild-x", None),
        ("mac executorch own-export/q-ctx2048 short-chat backend=xnnpack local=1 file=Qwen3-0.6B-x.pte "
         "recipe=r engine-build=v1.5.1-rebuild-x", "engine-build= is read for android"),
        ("mac litert-lm m/l short-chat backend=npu", "Mac LiteRT-LM NPU needs"),
        ("ios litert-lm m/l short-chat backend=npu", "backend=npu is an android"),
        ("android litert-lm m/l short-chat backend=npu file=x.litertlm", "go together"),
        # windows: the Intel dispatch, one file per SoC, the bundle's own KV cache
        ("windows litert-lm m/l short-chat backend=npu file=x_intel_PTL.litertlm", None),
        ("windows litert-lm m/l short-chat backend=npu", "needs file="),
        ("windows litert-lm m/l short-chat backend=npu file=x_intel_PTL.litertlm context-tokens=2048",
         "no context-tokens="),
        ("windows llama.cpp m/g short-chat backend=npu file=x.gguf context-tokens=2048", "windows llama.cpp takes no"),
        # a cpu / gpu row may name a LiteRT-LM side build; ynnpack=1|0 = a cpu row on one
        ("android litert-lm m/l short-chat backend=gpu engine-build=main-20260821-selfbuilt file=x.litertlm", None),
        ("android litert-lm m/l native-benchmark-1024x256 backend=cpu engine-build=main-20260821-selfbuilt "
         "ynnpack=1 file=x.litertlm context-tokens=2048", None),
        ("android litert-lm m/l short-chat backend=gpu engine-build=main-20260821-selfbuilt ynnpack=1 "
         "file=x.litertlm", "ynnpack=1 is a backend=cpu row on a side build"),
        ("android litert-lm m/l short-chat backend=cpu ynnpack=1 file=x.litertlm",
         "ynnpack=1 is a backend=cpu row on a side build"),
        ("android litert-lm m/l short-chat backend=cpu ynnpack=0 file=x.litertlm",
         "ynnpack=0 is a backend=cpu row on a side build"),
        ("android litert-lm m/l short-chat backend=gpu engine-build=a ynnpack=0 file=x.litertlm",
         "ynnpack=0 is a backend=cpu row on a side build"),
        ("android litert-lm m/l short-chat backend=cpu engine-build=a ynnpack=auto file=x.litertlm",
         "want 1|0"),
        ("android litert-lm m/l endurance-chat-30m backend=cpu file=x.litertlm", None),
        ("android litert-lm m/l asr-rtf-librispeech-82s backend=cpu engine-build=v0.21.0 ynnpack=0 "
         "file=x.litertlm", "do not support ynnpack="),
        ("android litert-lm m/l vl-describe-catcouch-gen64 backend=cpu engine-build=v0.21.0 ynnpack=1 "
         "file=x.litertlm", "do not support ynnpack="),
        ("android litert-lm m/l endurance-chat-30m backend=cpu engine-build=a ynnpack=0 file=x.litertlm",
         "ynnpack=0 is a backend=cpu row on a side build"),
        ("android litert-lm m/l endurance-chat-30m backend=cpu engine-build=a ynnpack=1 file=x.litertlm",
         "ynnpack=1 is a backend=cpu row on a side build"),
        ("windows litert-lm m/l short-chat backend=cpu ynnpack=0 context-tokens=2048", "flags take only =1"),
        ("ios litert-lm m/l short-chat backend=cpu ynnpack=0", "flags take only =1"),
        ("mac litert-lm m/l short-chat backend=cpu ynnpack=0", "flags take only =1"),
        # mac / ios / windows: a litert-lm cpu row's --litert-ynnpack on (mac 2026-10-27: the yardstick; ios: the
        # DDP app, run_ddp_ios_lm.py --app-arg; windows: litert_lm_advanced_main_windows.exe); not gpu
        ("mac litert-lm m/l short-chat backend=cpu ynnpack=1", None),
        ("ios litert-lm m/l short-chat backend=cpu ynnpack=1", None),
        ("windows litert-lm m/l short-chat backend=cpu ynnpack=1 context-tokens=2048", None),
        ("mac litert-lm m/l short-chat backend=gpu ynnpack=1", "mac / ios / windows litert-lm backend=cpu rows only"),
        ("ios litert-lm m/l short-chat backend=gpu ynnpack=1", "mac / ios / windows litert-lm backend=cpu rows only"),
        ("windows litert-lm m/l short-chat backend=gpu ynnpack=1 context-tokens=2048", "mac / ios / windows litert-lm backend=cpu rows only"),
        ("android litert-lm m/l long-context-1024-gen256 backend=npu engine-build=main-20260821-selfbuilt "
         "file=x.litertlm context-tokens=2048", "no context-tokens="),
        ("android litert-lm m/l native-benchmark-1024x256 backend=npu engine-build=v0.19.1-qnn247 "
         "file=x.litertlm", None),
        ("android litert-lm m/l endurance-chat-30m backend=npu engine-build=v0.19.1-qnn247 "
         "file=x.litertlm", "no endurance- task"),
        ("ios litert-lm m/l short-chat backend=gpu engine-build=main-20260821-selfbuilt",
         "engine-build= is read for android llama.cpp, litert-lm and executorch rows only"),
        ("android litert-lm m/l asr-rtf-librispeech-82s backend=npu file=x.litertlm", "asr-rtf-* needs backend=cpu|gpu"),
        ("android llama.cpp m/g short-chat backend=tpu engine-build=b file=x.gguf", "want cpu|gpu|npu"),
        # regime=warm (2026-12-12): a litert-lm native-benchmark row on cpu / gpu (run_cell.py --regime warm)
        ("android litert-lm m/l native-benchmark-1024x256 backend=gpu engine-build=v0.20.2-pregpu file=x.litertlm "
         "context-tokens=2048 regime=warm", None),
        ("android litert-lm m/l native-benchmark-1024x256 backend=cpu file=x.litertlm regime=warm", None),
        ("android litert-lm m/l native-benchmark-1024x256 backend=gpu file=x.litertlm regime=cold", None),
        ("android litert-lm m/l native-benchmark-1024x256 backend=npu engine-build=v0.19.1-qnn247 "
         "file=x.litertlm regime=warm", "regime=warm is an android litert-lm native-benchmark"),
        ("android llama.cpp m/g native-benchmark-1024x256 backend=gpu engine-build=b11469-snapdragon file=x.gguf "
         "regime=warm", "regime=warm is an android litert-lm native-benchmark"),
        ("android litert-lm m/l short-chat backend=gpu file=x.litertlm regime=warm",
         "regime=warm is an android litert-lm native-benchmark"),
        ("mac litert-lm m/l native-benchmark-1024x256 backend=gpu regime=warm", "regime= is read by the Android runner"),
        ("android litert-lm m/l native-benchmark-1024x256 backend=gpu file=x.litertlm regime=hot", "want cold|warm"),
    ]
    for line, want in grammar:
        path_v = os.path.join(tmp, "grammar.cells")
        with open(path_v, "w") as fh:
            fh.write(line + "\n")
        errors, _ = validate_cells.validate_file(path_v)
        ok((not errors) if want is None else any(want in e for e in errors),
           f"validate_cells: {line.split(' file=')[0]!r} -> {'valid' if want is None else want!r} (got {errors})")
    path_v = os.path.join(tmp, "grammar.cells")
    with open(path_v, "w") as fh:
        fh.write("android llama.cpp m/g short-chat backend=npu engine-build=a file=x.gguf\n"
                 "android llama.cpp m/g short-chat backend=npu engine-build=b file=x.gguf\n")
    errors, _ = validate_cells.validate_file(path_v)
    ok(any("duplicate cell" in e for e in errors),
       f"validate_cells: one arm on two side builds in one file is a duplicate cell (got {errors})")
    with open(path_v, "w") as fh:
        fh.write("android litert-lm m/l native-benchmark-1024x256 backend=cpu engine-build=a file=x.litertlm "
                 "context-tokens=2048\n"
                 "android litert-lm m/l native-benchmark-1024x256 backend=cpu engine-build=a ynnpack=0 "
                 "file=x.litertlm context-tokens=2048\n"
                 "android litert-lm m/l native-benchmark-1024x256 backend=cpu engine-build=a ynnpack=1 "
                 "file=x.litertlm context-tokens=2048\n")
    errors, _ = validate_cells.validate_file(path_v)
    ok(not errors, f"validate_cells: default, ynnpack=0 and ynnpack=1 are three cells (got {errors})")
    with open(path_v, "w") as fh:
        fh.write("android litert-lm m/l native-benchmark-1024x256 backend=gpu file=x.litertlm context-tokens=2048\n"
                 "android litert-lm m/l native-benchmark-1024x256 backend=gpu file=x.litertlm context-tokens=2048 "
                 "regime=warm\n"
                 "android litert-lm m/l native-benchmark-1024x256 backend=gpu file=x.litertlm context-tokens=2048 "
                 "regime=cold\n")
    errors, _ = validate_cells.validate_file(path_v)
    ok(len(errors) == 1 and "duplicate cell (first at line 1)" in errors[0],
       f"validate_cells: a warm row and a cold row are two cells, regime=cold is the row without regime= "
       f"(got {errors})")
    # --catalog + BENCH_EXTRA_CATALOG: the extra catalog's ids count as catalog ids (ModelCatalog.swift
    # appends them at load); without it the same row is refused
    cat_path = os.path.join(tmp, "yardstick-list.json")
    extra_cat = os.path.join(tmp, "extra-catalog.json")
    with open(cat_path, "w") as fh:
        json.dump({"models": {"llama.cpp": [{"id": "hub/compiled"}]}}, fh)
    with open(extra_cat, "w") as fh:
        json.dump({"_doc": "x", "llama.cpp": [{"id": "other/extra-gguf"}]}, fh)
    with open(path_v, "w") as fh:
        fh.write("mac llama.cpp other/extra-gguf short-chat runs=4\n")
    saved_cat = os.environ.pop("BENCH_EXTRA_CATALOG", None)
    try:
        without = validate_cells.validate_file(path_v, validate_cells.load_catalog(cat_path))[0]
        os.environ["BENCH_EXTRA_CATALOG"] = extra_cat
        with_extra = validate_cells.validate_file(path_v, validate_cells.load_catalog(cat_path))[0]
    finally:
        os.environ.pop("BENCH_EXTRA_CATALOG", None)
        if saved_cat is not None:
            os.environ["BENCH_EXTRA_CATALOG"] = saved_cat
    ok(any("not in the llama.cpp catalog" in e for e in without) and not with_extra,
       f"validate_cells --catalog: an id of BENCH_EXTRA_CATALOG is a catalog id (without it {without}; "
       f"with it {with_extra})")

    # Side builds of every competitive arm: a source build runs beside the pinned one, by label.
    # llama.cpp CPU (engine-build= alone): the flat build's command, the side build's tools
    # and libs; ExecuTorch: the label's runner dirs; neither touches the flat DEV_DIR build.
    import run_campaign as rcmp
    def plan_of(line):
        cell = {"platform": "android", "runtime": line[0], "model_id": line[1], "task": "short-chat",
                "opts": dict(kv.split("=", 1) for kv in line[2:])}
        return rcmp.planned_command(cell)
    cmd, binary, _ = plan_of(["llama.cpp", "unsloth/Qwen3-0.6B-GGUF", "file=q.gguf",
                              "engine-build=src-ff5a23376725"])
    eng = f"{rcmp.ENGINES_DIR}/src-ff5a23376725"
    ok(binary == "llama-cli" and f"LD_LIBRARY_PATH={eng}/lib " in cmd
       and f"{eng}/bin/llama-cli -m " in cmd and " -t 4 " in cmd and "-ngl" not in cmd
       and "--device" not in cmd and "GGML_HEXAGON" not in cmd,
       f"llama.cpp CPU side build: the flat build's flags from its own bin/ and lib/ (got {cmd!r})")
    flat, _, _ = plan_of(["llama.cpp", "unsloth/Qwen3-0.6B-GGUF", "file=q.gguf"])
    ok("LD_LIBRARY_PATH=. " in flat and " ./llama-cli -m " in flat,
       f"llama.cpp CPU without engine-build= stays the flat pinned build (got {flat!r})")
    cmd, binary, _ = plan_of(["executorch", "own-export/q", "backend=vulkan", "local=1",
                              "file=Qwen3-0.6B-x.pte", "recipe=r", "engine-build=v1.5.1-rebuild-x"])
    ok(binary == "executorch-v1.5.1-rebuild-x-vulkan/llama_main"
       and "exec ./executorch-v1.5.1-rebuild-x-vulkan/llama_main " in cmd and "engines/" not in cmd,
       f"executorch engine-build=: the label's runner dir (got {binary!r}, {cmd!r})")
    _, binary, _ = plan_of(["executorch", "own-export/q", "backend=xnnpack", "local=1",
                            "file=Qwen3-0.6B-x.pte", "recipe=r"])
    et_pins = json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))
    et_tag = et_pins["android_pins"]["executorch"]
    et_runner_dir = f"executorch-{et_tag}"
    ok(binary == f"{et_runner_dir}/llama_main",
       f"executorch without engine-build=: the pinned tag's runner (got {binary!r})")

    # BENCH_EXTRA_PINS: another harness's registry adds build labels (a LiteRT-LM source build
    # this repo cannot rebuild stays out of this repo's file); it never overrides a label or touches android_pins
    import run_cell as rc_pins
    base_pins = rc_pins.load_pins()
    extra_path = os.path.join(tmp, "extra-pins.json")
    saved_extra = os.environ.get("BENCH_EXTRA_PINS")
    try:
        with open(extra_path, "w") as fh:
            json.dump({"_doc": "x", "litert-lm": {"extra-test": {"litert_lm_main_sha256": "ab"}}}, fh)
        os.environ["BENCH_EXTRA_PINS"] = extra_path
        merged = rc_pins.load_pins()
        ok(merged["litert-lm"].get("extra-test") == {"litert_lm_main_sha256": "ab"}
           and merged["android_pins"] == base_pins["android_pins"]
           and all(merged["litert-lm"][k] == v for k, v in base_pins["litert-lm"].items()),
           "BENCH_EXTRA_PINS adds a label beside the registry's, which stay as they are")
        for bad, want in (({"litert-lm": {next(iter(base_pins["litert-lm"])): {}}}, "already in"),
                          ({"android_pins": {"litert-lm": "x"}}, "not an engine section")):
            with open(extra_path, "w") as fh:
                json.dump(bad, fh)
            try:
                rc_pins.load_pins()
                got = "loaded"
            except SystemExit as e:
                got = str(e)
            ok(want in got, f"BENCH_EXTRA_PINS refuses {list(bad)[0]} ({want}; got {got[:80]})")
    finally:
        if saved_extra is None:
            os.environ.pop("BENCH_EXTRA_PINS", None)
        else:
            os.environ["BENCH_EXTRA_PINS"] = saved_extra
    for argv, want in ((["--runtime", "litert-lm", "--backend", "npu"], "pass --backend npu and --engine-build together"),
                       (["--runtime", "litert-lm", "--backend", "gpu", "--ynnpack", "--engine-build", npu_tag],
                        "--ynnpack is a litert-lm --backend cpu row on a side build"),
                       (["--runtime", "litert-lm", "--backend", "cpu", "--ynnpack"],
                        "--ynnpack is a litert-lm --backend cpu row on a side build"),
                       (["--runtime", "litert-lm", "--backend", "cpu", "--no-ynnpack"],
                        "--no-ynnpack is a litert-lm --backend cpu row on a side build"),
                       (["--runtime", "litert-lm", "--backend", "gpu", "--no-ynnpack", "--engine-build", npu_tag],
                        "--no-ynnpack is a litert-lm --backend cpu row on a side build"),
                       (["--runtime", "litert-lm", "--backend", "cpu", "--ynnpack", "--no-ynnpack",
                         "--engine-build", npu_tag], "not allowed with argument"),
                       (["--runtime", "litert-lm", "--backend", "npu", "--engine-build", npu_tag,
                         "--context-tokens", "2048"], "no --context-tokens"),
                       (["--runtime", "llama.cpp", "--backend", "cpu"], "without --backend is the CPU arm"),
                       (["--runtime", "llama.cpp", "--backend", "npu"], "pass --backend and --engine-build together"),
                       (["--runtime", "llama.cpp", "--backend", "gpu"], "pass --backend and --engine-build together")):
        # --file: a runner that let the arguments through would push the local fixture to the
        # fake phone, never ask the Hub
        p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), *argv,
                            "--model-id", "m/g", "--file", gguf_model, "--task", "short-chat", "--runs", "1",
                            "--out", os.path.join(tmp, "refused")],
                           env=env, capture_output=True, text=True)
        ok(p.returncode == 2 and want in p.stderr, f"run_cell refuses {' '.join(argv)}: {p.stderr.strip()[-110:]!r}")
    for flag in ("--ynnpack", "--no-ynnpack"):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"),
                            "--runtime", "litert-lm", "--backend", "cpu", "--engine-build", "a", flag,
                            "--model-id", "m/l", "--file", litert_model, "--task", "endurance-chat-30m",
                            "--out", os.path.join(tmp, "refused"), "--dry-run"],
                           env=env, capture_output=True, text=True)
        ok(p.returncode == 2 and "endurance-chat takes neither" in p.stderr,
           f"run_cell refuses {flag} for CPU endurance before planning a command")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime", "litert-lm",
                        "--backend", "npu", "--engine-build", npu_tag, "--model-id", "m/l", "--file", npu_bundle,
                        "--task", "short-chat", "--runs", "1", "--out", os.path.join(tmp, "refused"),
                        "--serial", "R3CX40ABCDE"], env=env_l, capture_output=True, text=True)
    ok(p.returncode == 1 and "BENCH_TEST_PINS is only for the FAKESELF selftest fixture" in p.stderr,
       f"run_cell reads a fixture registry for the FAKESELF serial only: {p.stderr.strip()[-90:]!r}")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"), cells_l,
                        "--dry-run"], env=dict(env, ROUNDS="1"), capture_output=True, text=True)
    plan = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    ok(p.returncode == 0 and len(plan) == 1
       and plan[0]["cell"].startswith("litert-lm-npu Qwen/Qwen3-0.6B short-chat context-tokens=default ")
       and plan[0]["command"] == f"cd /data/local/tmp/llmbench && {env_litert_npu} taskset f0 {cmd_litert_npu}",
       f"--dry-run plans the LiteRT-LM NPU build's env and command: {[d.get('command', '')[:100] for d in plan]}")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"), cells_n,
                        "--dry-run"], env=dict(env, ROUNDS="1"), capture_output=True, text=True)
    plan = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    ok(p.returncode == 0 and [d["cell"].split(" file=")[0] for d in plan] == [
        "llama.cpp fake/gguf short-chat context-tokens=default",
        "llama.cpp-npu fake/gguf short-chat context-tokens=default",
        "llama.cpp-npu fake/gguf native-benchmark-1024x256 context-tokens=default"]
       and plan[0]["command"].startswith("cd /data/local/tmp/llmbench && LD_LIBRARY_PATH=. taskset f0 ./llama-cli ")
       and plan[1]["command"].startswith(f"cd {eng_dev}/bin && {env_npu} taskset f0 {eng_dev}/bin/llama-cli -lv 4 "),
       f"--dry-run plans the side build's env and tool, the CPU arm's flat build: "
       f"{[d.get('command', '')[:90] for d in plan]}")

    # --- executorch: the runner of the model's family (docs/executorch-arm-v1.md). The fake
    # phone replays the Galaxy S26 smoke of 2026-10-07 (android/bench/testdata/executorch:
    # llama_main's stdout, its ET_LOG stderr); the inputs are a staged own export in miniature
    # (a stand-in .pte, its recipe.json, a tokenizer, the rendered prompts the launches read).
    import parsers
    fx = os.path.join(ROOT, "android", "bench", "testdata", "executorch")
    rd = lambda name: open(os.path.join(fx, name), encoding="utf-8").read()
    short = parsers.parse_executorch(rd("s26-short-chat.stdout.txt"), rd("s26-short-chat.stderr.txt"),
                                     rd("short-chat.qwen3-chat.txt"))
    long_ = parsers.parse_executorch(rd("s26-long-context-1024-gen256.stdout.txt"),
                                     rd("s26-long-context-1024-gen256.stderr.txt"),
                                     rd("long-context-1024-gen256.qwen3-chat.txt"))
    ms, ml = short["metrics"], long_["metrics"]
    ok((round(ms["decodeTokensPerSecond"], 1), ms["promptTokenCount"], ms["generatedTokenCount"],
        ms["firstTokenLatencyMS"], round(ml["decodeTokensPerSecond"], 1), ml["promptTokenCount"],
        ml["firstTokenLatencyMS"], short["flags"], long_["flags"]) == (124.5, 19, 127, 57, 31.2, 1338, 1921, [], []),
       f"parse_executorch: the S26 smoke's short-chat decode 124.5 tok/s (127 / 1020 ms), prompt 19, TTFT 57 ms; "
       f"1K decode 31.2, prompt 1338, TTFT 1921; rates recomputed from the stats line's ms agree with its own "
       f"(got {ms} {ml} {short['flags']} {long_['flags']})")
    ok(short["text"].startswith("<think>\nOkay, so the user is asking") and not short["text"].endswith("\n")
       and "PyTorchObserver" not in short["text"] and short["log"].get("cpuThreads") == 8
       and short["log"].get("metadata", {}).get("get_max_context_len") == 2048
       and short["log"].get("rssAfterGenerationMiB") == 1031.214844,
       f"text = stdout after the echo, cut before the stats line; the runner log: 8 threads, "
       f"get_max_context_len 2048, RSS after finishing text generation 1031.214844 MiB (got {short['log']})")
    bad = parsers.parse_executorch(rd("s26-short-chat.stdout.txt"), "", rd("long-context-1024-gen256.qwen3-chat.txt"))
    ok(bad["text"] is None and "echo-mismatch" in bad["flags"],
       f"a stdout whose echo is not the prompt gives no text, flagged echo-mismatch (got {bad['flags']})")
    g4 = parsers.parse_gemma4_runner(rd("mac-gemma-4-E2B-it-short-chat.stdout.txt"),
                                     rd("mac-gemma-4-E2B-it-short-chat.stderr.txt"))
    mg = g4["metrics"]
    ok((mg["promptTokenCount"], mg["generatedTokenCount"], round(mg["decodeTokensPerSecond"], 2),
        round(mg["promptTokensPerSecond"], 1), mg["firstTokenLatencyMS"], g4["flags"])
       == (20, 64, 46.38, 197.4, 101.3, []) and g4["text"].startswith("Imagine a smartphone")
       and g4["statsReport"].startswith("=== Gemma 4 Performance Report ===\n  Model load:"),
       f"parse_gemma4_runner: the report's counts over its printed times (64 / 1.38 s, 20 / 101.3 ms), "
       f"its own rates within the rounding (got {mg} {g4['flags']})")

    et_models = os.path.join(tmp, "etmodels")
    stem = "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048"
    os.makedirs(os.path.join(et_models, stem + ".prompts"))
    with open(os.path.join(et_models, stem + ".pte"), "w") as fh:
        fh.write("stand-in .pte of " + stem)
    with open(os.path.join(et_models, "tokenizer.json"), "w") as fh:
        fh.write('{"stand-in": "tokenizer.json"}')
    rev = "c1899de289a04d12100db370d81485cdf75e47ca"
    manifest = {"snapshot": f"/hf/models--Qwen--Qwen3-0.6B/snapshots/{rev}", "transformers": "5.0.0rc1",
                "call": "apply_chat_template([{'role': 'user', 'content': <file>}], tokenize=False, "
                        "add_generation_prompt=True)", "tasks": {}}
    for task, tokens in (("short-chat", 19), ("long-context-1024-gen256", 1338)):
        text = rd(f"{task}.qwen3-chat.txt")
        with open(os.path.join(et_models, stem + ".prompts", f"{task}.chat.txt"), "w") as fh:
            fh.write(text)
        # the stored S26 renders stand for renders of the repository prompts as they are now
        # (executorch_inputs compares sourceSha256 with prompts/text/<task>.txt)
        source = open(os.path.join(ROOT, "prompts", "text", f"{task}.txt"), "rb").read()
        manifest["tasks"][task] = {"renderedSha256": hashlib.sha256(text.encode()).hexdigest(),
                                   "hostPromptTokens": tokens, "sourceSha256": hashlib.sha256(source).hexdigest()}
    json.dump(manifest, open(os.path.join(et_models, stem + ".prompts", "prompts.json"), "w"))
    sha = lambda path: hashlib.sha256(open(path, "rb").read()).hexdigest()
    recipe = {"executorch": "1.5.1", "model_class": "qwen3_0_6b",
              "config_yaml_path": "examples/models/qwen3/config/qwen3_xnnpack_q8da4w.yaml",
              "config_yaml": ("model:\n  dtype_override: fp32\n\nquantization:\n  qmode: 8da4w\n"
                              "  embedding_quantize: 8,0\n\nexport:\n  max_seq_length: 2048\n"
                              "  max_context_length: 2048\n\nbackend:\n  xnnpack:\n    enabled: True\n"),
              "checkpoint": {"hf_repo": "Qwen/Qwen3-0.6B", "revision": rev, "snapshot": manifest["snapshot"]},
              "pte_sha256": sha(os.path.join(et_models, stem + ".pte")),
              "tokenizer": {"file": "/elsewhere/tokenizer.json",
                            "sha256": sha(os.path.join(et_models, "tokenizer.json"))}}
    json.dump(recipe, open(os.path.join(et_models, stem + ".recipe.json"), "w"))
    # the runner is on the phone by hand, as the other engines are; this one reads as the pinned
    # XNNPACK build of the current Android pin (the fake sha256sum prints the stand-in's sha)
    pinned = et_pins["executorch"][et_tag]
    os.makedirs(os.path.join(dev, et_runner_dir))
    with open(os.path.join(dev, et_runner_dir, "llama_main"), "w") as fh:
        fh.write("sha256=" + pinned["llama_main_sha256"])
    json.dump([{"stdout": os.path.join(fx, f"s26-{t}.stdout.txt"), "stderr": os.path.join(fx, f"s26-{t}.stderr.txt")}
               for t in ("short-chat", "long-context-1024-gen256")], open(os.path.join(state, "et_launches.json"), "w"))
    alias = "et1.5.1-xnnpack-8da4w-g128-emb8"
    cells_et = os.path.join(tmp, "et.cells")
    with open(cells_et, "w") as fh:
        fh.write(f"android executorch own-export/{stem} short-chat backend=xnnpack local=1 file={stem}.pte "
                 f"recipe={alias} runs=1\n"
                 f"android executorch own-export/{stem} long-context-1024-gen256 backend=xnnpack local=1 "
                 f"file={stem}.pte recipe={alias} runs=1 context-tokens=2048\n")
    env_et = dict(env, CAMPAIGN="selftest-et", ET_MODEL_DIR=et_models, BENCH_ANDROID_BIN_DIR=os.path.join(tmp, "etbin"))
    calls = os.path.join(state, "engine_calls")
    n_before = len(open(calls).read().splitlines()) if os.path.exists(calls) else 0
    print("--- campaign ET (executorch-xnnpack: the S26 smoke replayed through run_campaign -> run_cell)")
    rc = run_campaign(env_et, cells_et)
    ok(rc == 0, f"campaign ET exits 0 (got {rc})")
    out_et = os.path.join(raw_root, "selftest-et", "app-path-android")
    recs_et = records(out_et, "executorch-xnnpack_")
    ok(len(recs_et) == 2, f"2 executorch records (got {len(recs_et)})")
    by_task = {r["task"]: r for _, r in recs_et}
    if len(by_task) == 2:
        rs, rl = by_task["short-chat"], by_task["long-context-1024-gen256"]
        label = parsers.EXECUTORCH_RECIPES[alias]["label"]
        ok(all(r["runtime"] == "executorch-xnnpack" and r["engineVersion"] == et_tag
               and r["engineArtifact"] == pinned["llama_main_sha256"] and r["model"]["quantization"] == label
               and r["model"]["hfRevision"] == rev for r in (rs, rl)),
           f"record: arm executorch-xnnpack, the observed runner stamped {et_tag} by its pinned sha, "
           "model.quantization = the recipe alias's label, hfRevision from the recipe.json")
        ok(round(rs["metrics"]["decodeTokensPerSecond"], 2) == 124.51 and rs["metrics"]["promptTokenCount"] == 19
           and rs["metrics"]["firstTokenLatencyMS"] == 57 and round(rl["metrics"]["decodeTokensPerSecond"], 2) == 31.17
           and rl["metrics"]["promptTokenCount"] == 1338 and rs["metrics"]["coldRun"] is True
           and rs["metrics"]["harnessStamp"] == "2026-08-android-cli-v1+executorch-runner-stats+threads-4",
           f"metrics recomputed from the replayed stats lines (got {rs['metrics']} / {rl['metrics']})")
        ok(rs["metrics"]["memoryPeakResidentMB"] == 1031.214844 == rs["metrics"]["memoryPeakEngineReportedMB"]
           and "RSS after finishing text generation" in rs["provenance"]["rssBasis"],
           f"memoryPeakResidentMB = the runner's own ru_maxrss when the sampler's VmHWM reads are lower "
           f"(fake 625 MiB < 1031.2) (got {rs['metrics'].get('memoryPeakResidentMB')})")
        ok(all(r["conditions"].get("contextTokens") == r["conditions"].get("contextBudget") == 2048
               and r["conditions"]["contextSource"] == "runner log (Metadata: get_max_context_len)"
               and r["conditions"]["cpuThreads"] == 4 and r["conditions"]["sampler"] == parsers.EXECUTORCH_SAMPLER
               and r["conditions"]["cpuThreadsPolicy"] == "asked for: --cpu_threads=4"
               and r["conditions"]["warm"] is False and r["conditions"]["executorchRunner"] == "llama_main"
               for r in (rs, rl)),
           "conditions: the allocation the runner logged (2048), its thread pool (the 4 it was asked for), greedy, cold")
        ok(all(r["conditions"]["textCheck"]["status"] == "PASS" and not r["conditions"].get("protocolFlags")
               and r["outputSample"].startswith("<think>") for r in (rs, rl))
           and open(os.path.join(out_et, rs["provenance"]["decodedText"])).read() == short["text"],
           "the runner's text is checked (PASS), stored beside the record, its head in outputSample")
        ok(rs["provenance"]["definitions"] == parsers.EXECUTORCH_DEFINITIONS["llama_main"]
           and rs["provenance"]["statsLine"].startswith('PyTorchObserver {"prefill_token_per_sec":333.333')
           and rs["provenance"]["promptSha256"] == manifest["tasks"]["short-chat"]["renderedSha256"]
           and rs["provenance"]["recipe"] == stem + ".recipe.json",
           "provenance: the definitions verbatim, the stats line verbatim, the rendered prompt's sha256, the recipe")
        log = open(os.path.join(out_et, rs["provenance"]["rawLog"])).read()
        ok("===ENGINE_STDERR===" in log and "RSS after finishing text generation" in log.split("===ENGINE_STDERR===")[1]
           and "RSS after" not in log.split("===ENGINE_STDERR===")[0],
           "the stored log keeps the runner's stderr after ===ENGINE_STDERR===, apart from its stdout")
        ok(rl["conditions"]["engineCommand"].startswith(f"sh -c 'exec ./{et_runner_dir}/llama_main --model_path=")
           and "--temperature=0 --max_new_tokens=256 --cpu_threads=4 2>/data/local/tmp/llmbench/run_err.txt'"
           in rl["conditions"]["engineCommand"],
           f"the 1K launch's command: the runner through sh -c, its stderr to its own file "
           f"(got {rl['conditions']['engineCommand'][:120]!r})")
    model_dev = os.path.join(dev, "models", f"own-export_{stem}_{stem}")
    ok(open(model_dev + ".short-chat.prompt.txt").read() == rd("short-chat.qwen3-chat.txt")
       and os.path.exists(model_dev + ".tokenizer.json") and not os.path.exists(os.path.join(dev, "run_err.txt")),
       "the rendered prompt and the tokenizer were pushed beside the .pte; the stderr file was read and removed")
    # refusals before any launch: a recipe= the recipe.json contradicts, a runner not on the phone
    with open(cells_et, "w") as fh:
        fh.write(f"android executorch own-export/{stem} short-chat backend=xnnpack local=1 file={stem}.pte "
                 f"recipe=et1.5.1-gemma4-xnnpack-8da4w-g128-emb8 runs=1\n")
    rc_recipe = run_campaign(dict(env_et, CAMPAIGN="selftest-et-recipe"), cells_et)
    os.remove(os.path.join(dev, et_runner_dir, "llama_main"))
    with open(cells_et, "w") as fh:
        fh.write(f"android executorch own-export/{stem} short-chat backend=xnnpack local=1 file={stem}.pte "
                 f"recipe={alias} runs=1\n")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime", "executorch",
                        "--backend", "xnnpack", "--model-id", f"own-export/{stem}", "--file", f"{stem}.pte",
                        "--recipe", alias, "--task", "short-chat", "--runs", "1",
                        "--out", os.path.join(tmp, "et-nobinary")], env=env_et, capture_output=True, text=True)
    n_after = len(open(calls).read().splitlines()) if os.path.exists(calls) else 0
    ok(rc_recipe == 0 and n_after - n_before == 2
       and "FAILURES.txt" in os.listdir(os.path.join(raw_root, "selftest-et-recipe", "app-path-android"))
       and p.returncode != 0 and "is not on the device" in p.stderr
       and f"etbin/{et_runner_dir} /data/local/tmp/llmbench/" in p.stderr,
       f"a recipe= the recipe.json contradicts and a runner missing on the phone stop before any launch "
       f"(engine shells {n_after - n_before}, {p.stderr.strip()[-120:]!r})")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime", "executorch",
                        "--backend", "xnnpack", "--model-id", f"own-export/{stem}", "--file", f"{stem}.pte",
                        "--recipe", alias, "--task", "long-context-1024-gen256", "--out", os.path.join(tmp, "unused"),
                        "--dry-run"], env=dict(env_et, BENCH_CPU_MASK=""), capture_output=True, text=True)
    plan = json.loads(p.stdout) if p.returncode == 0 else {}
    ok(plan.get("command", "").startswith("cd /data/local/tmp/llmbench && LD_LIBRARY_PATH=. sh -c 'exec "
                                          f"./{et_runner_dir}/llama_main --model_path=/data/local/tmp/llmbench/models/")
       and plan.get("contextTokens") == 2048 and len(plan.get("pushes", [])) == 3
       and not os.path.exists(os.path.join(tmp, "unused")),
       f"run_cell --dry-run prints the on-device command and the inputs it would push, with no device call "
       f"(got {p.returncode} {p.stdout[:100]!r} {p.stderr[-200:]!r})")
    # BENCH_SITTING=1 (run_cell's pin check before the first launch): the runner on the phone must
    # be the tag's pinned build of that runner — <runner>_sha256 of the Android pin for XNNPACK,
    # llama_main for Qwen 3 and gemma4_e2e_runner for Gemma 4 — else rc 5 with no launch
    g4stem = "gemma-4-E2B-it-ET1.5.1-xnnpack-8da4w-emb8-ctx2048"
    g4alias = "et1.5.1-gemma4-xnnpack-8da4w-g128-emb8"
    with open(os.path.join(et_models, g4stem + ".pte"), "w") as fh:
        fh.write("stand-in .pte of " + g4stem)
    with open(os.path.join(et_models, g4stem + ".tokenizer.json"), "w") as fh:
        fh.write('{"stand-in": "gemma 4 tokenizer.json"}')
    json.dump({"executorch": "1.5.1", "exporter": {"tree_path": "examples/models/gemma4/export_gemma4.py"},
               "export_args": {"quantize": "8da4w+emb8", "max_seq_len": 2048, "variant": "e2b",
                               "no_audio": True, "no_vision": True},
               "exporter_defaults_in_effect": {"group_size": 128, "dtype": "float32", "quantize_kv_cache": False},
               "checkpoint": {"hf_repo": "google/gemma-4-E2B-it", "revision": "3e22461f65e89153144f8adb70e3b8c2cc9845a7"},
               "pte_sha256": sha(os.path.join(et_models, g4stem + ".pte")),
               "tokenizer": {"file": f"/elsewhere/{g4stem}.tokenizer.json",
                             "sha256": sha(os.path.join(et_models, g4stem + ".tokenizer.json"))}},
              open(os.path.join(et_models, g4stem + ".recipe.json"), "w"))
    for runner in ("llama_main", "gemma4_e2e_runner"):
        with open(os.path.join(dev, et_runner_dir, runner), "w") as fh:
            fh.write("sha256=" + pinned[f"{runner}_sha256"])
    # the Mac's log has no thread line; the phone build of the runner prints it first (e2e_runner.cpp)
    g4_err = os.path.join(tmp, "g4.stderr.txt")
    with open(os.path.join(fx, "mac-gemma-4-E2B-it-short-chat.stderr.txt")) as src, open(g4_err, "w") as fh:
        fh.write("I 00:00:00.000200 executorch:e2e_runner.cpp:62] Setting threadpool to 6 threads\n" + src.read())
    json.dump([{"stdout": os.path.join(fx, "s26-short-chat.stdout.txt"), "stderr": os.path.join(fx, "s26-short-chat.stderr.txt")},
               {"stdout": os.path.join(fx, "mac-gemma-4-E2B-it-short-chat.stdout.txt"), "stderr": g4_err}],
              open(os.path.join(state, "et_launches.json"), "w"))

    def sitting_cell(cell_stem, cell_alias, out):
        return subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime",
                               "executorch", "--backend", "xnnpack", "--model-id", f"own-export/{cell_stem}",
                               "--file", f"{cell_stem}.pte", "--recipe", cell_alias, "--task", "short-chat",
                               "--runs", "1", "--out", out], env=dict(env_et, BENCH_SITTING="1"),
                              capture_output=True, text=True)
    print("--- executorch under BENCH_SITTING=1 (the pin check before the first launch)")
    sit_out = os.path.join(tmp, "et-sitting")
    p_q, p_g = sitting_cell(stem, alias, sit_out), sitting_cell(g4stem, g4alias, sit_out)
    got = sorted((r["conditions"]["executorchRunner"], r["engineVersion"], r["engineArtifact"])
                 for _, r in records(sit_out, "executorch-xnnpack_"))
    ok(p_q.returncode == 0 and p_g.returncode == 0 and "PIN MISMATCH" not in p_q.stdout + p_g.stdout
       and got == sorted([("llama_main", et_tag, pinned["llama_main_sha256"]),
                          ("gemma4_e2e_runner", et_tag, pinned["gemma4_e2e_runner_sha256"])]),
       f"sitting: the pinned {et_tag} llama_main (Qwen 3) and gemma4_e2e_runner (Gemma 4) pass the pin check, "
       f"each against its own sha256, and record (rc {p_q.returncode} / {p_g.returncode}, got {got}, "
       f"{(p_q.stdout + p_g.stdout).strip()[-160:]!r})")
    with open(os.path.join(dev, et_runner_dir, "llama_main"), "w") as fh:
        fh.write("a llama_main build the registry does not pin")
    n_sit = len(open(calls).read().splitlines()) if os.path.exists(calls) else 0
    p = sitting_cell(stem, alias, os.path.join(tmp, "et-sitting-unpinned"))
    n_sit_after = len(open(calls).read().splitlines()) if os.path.exists(calls) else 0
    ok(p.returncode == 5 and f"PIN MISMATCH before launch: {et_runner_dir}/llama_main unknown" in p.stdout
       and n_sit_after == n_sit and not records(os.path.join(tmp, "et-sitting-unpinned"), "executorch-xnnpack_"),
       f"sitting: a llama_main the registry does not pin stops with rc 5 before any launch, no record "
       f"(rc {p.returncode}, engine shells {n_sit_after - n_sit}, {p.stdout.strip()[-140:]!r})")
    # --- executorch native-benchmark-<P>x<D> (et_native_bench over llama_main's components, Qwen 3):
    # token ids, no prompt file pushed; the harness's own count line is the check, and a launch
    # whose counts are not the cell's keeps its record, flagged, out of every pool
    nb_dir = os.path.join(tmp, "et-native-fixture")
    os.makedirs(nb_dir)
    nb_stats = ('PyTorchObserver {"prefill_token_per_sec":1024,"decode_token_per_sec":51,"prompt_tokens":1024,'
                '"generated_tokens":%d,"model_load_start_ms":1000,"model_load_end_ms":1500,'
                '"inference_start_ms":2000,"inference_end_ms":%d,"model_execution_start_ms":0,'
                '"model_execution_end_ms":0,"prompt_eval_end_ms":3000,"first_token_ms":3000,'
                '"aggregate_sampling_time_ms":10,"aggregate_model_execution_time_ms":0,'
                '"SCALING_FACTOR_UNITS_PER_SECOND":1000}\n')
    nb_line = ("ET_NATIVE_BENCH_%s requested_prefill=1024 requested_decode=256 prefill_tokens=1024 prefill_calls=1 "
               "prefill_chunks=1 prefill_forwards=1 sampled_from_prefill=1 decode_forward_steps=%d "
               "generated_tokens=%d token_callbacks=%d ignore_eos=1 sampler=greedy seed=0 vocab=151936 "
               "ids_head=85364,125647,54380,55707,111594,46817,106428,110531 max_seq_len=2048 "
               "max_context_len=2048 enable_dynamic_shape=1 use_kv_cache=1\n")
    with open(os.path.join(nb_dir, "ok.stdout.txt"), "w") as fh:
        fh.write(nb_stats % (255, 8000) + nb_line % ("OK", 255, 256, 255))
    with open(os.path.join(nb_dir, "warm.stdout.txt"), "w") as fh:  # the same launch with --warmup
        fh.write("ET_NATIVE_BENCH_WARMUP prefill_tokens=1024 prefill_ms=2000 decode_steps=255 decode_ms=10000\n"
                 + nb_stats % (255, 8000) + nb_line % ("OK", 255, 256, 255))
    with open(os.path.join(nb_dir, "short.stdout.txt"), "w") as fh:  # a decode cut at 200 tokens
        fh.write(nb_stats.replace('"decode_token_per_sec":51', '"decode_token_per_sec":39.8')
                 % (199, 8000) + nb_line % ("COUNT_MISMATCH", 199, 200, 199))
    with open(os.path.join(nb_dir, "stderr.txt"), "w") as fh:
        fh.write("I 00:00:00.000100 executorch:et_native_bench.cpp:98] Resetting threadpool with num threads = 6\n"
                 "I 00:00:00.300000 executorch:llm_runner_helper.cpp:137] Metadata: get_max_context_len = 2048\n"
                 "I 00:00:00.300000 executorch:llm_runner_helper.cpp:137] Metadata: enable_dynamic_shape = 1\n"
                 "I 00:00:01.500000 executorch:et_native_bench.cpp:160] RSS after loading model: 600.000000 MiB (0 if unsupported)\n"
                 "I 00:00:03.000000 executorch:et_native_bench.cpp:171] RSS after prompt prefill: 700.000000 MiB (0 if unsupported)\n"
                 "I 00:00:08.000000 executorch:et_native_bench.cpp:186] RSS after finishing text generation: 720.000000 MiB (0 if unsupported)\n")
    nb_sha = pinned.get("et_native_bench_sha256")
    ok(bool(nb_sha), f"android/engine-pins.json executorch {et_tag} pins et_native_bench_sha256")
    with open(os.path.join(dev, et_runner_dir, "et_native_bench"), "w") as fh:
        fh.write("sha256=" + str(nb_sha))
    json.dump([{"stdout": os.path.join(nb_dir, "ok.stdout.txt"), "stderr": os.path.join(nb_dir, "stderr.txt")},
               {"stdout": os.path.join(nb_dir, "short.stdout.txt"), "stderr": os.path.join(nb_dir, "stderr.txt")},
               {"stdout": os.path.join(nb_dir, "warm.stdout.txt"), "stderr": os.path.join(nb_dir, "stderr.txt")},
               {"stdout": os.path.join(nb_dir, "ok.stdout.txt"), "stderr": os.path.join(nb_dir, "stderr.txt")}],
              open(os.path.join(state, "et_launches.json"), "w"))

    def native_cell(out, *more):
        return subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime",
                               "executorch", "--backend", "xnnpack", "--model-id", f"own-export/{stem}",
                               "--file", f"{stem}.pte", "--recipe", alias, "--task", "native-benchmark-1024x256",
                               "--context-tokens", "2048", "--runs", "1", "--out", out, *more],
                              env=dict(env_et, BENCH_SITTING="1"), capture_output=True, text=True)
    print("--- executorch native-benchmark-1024x256 (et_native_bench: token ids, forced counts)")
    nb_out, nb_bad_out = os.path.join(tmp, "et-native"), os.path.join(tmp, "et-native-short")
    p_ok, p_bad = native_cell(nb_out), native_cell(nb_bad_out)
    got = records(nb_out, "executorch-xnnpack_")
    r = got[0][1] if got else {}
    c, m = r.get("conditions", {}), r.get("metrics", {})
    nb = c.get("nativeBenchmark", {})
    ok(p_ok.returncode == 0 and len(got) == 1 and r.get("engineArtifact") == nb_sha
       and r.get("engineVersion") == et_tag and c.get("executorchRunner") == "et_native_bench"
       and (nb.get("loggedPromptTokens"), nb.get("prefillCalls"), nb.get("prefillForwards"),
            nb.get("sampledFromPrefill"), nb.get("decodeForwardSteps"), nb.get("generatedTokens"),
            nb.get("countsMatch")) == (1024, 1, 1, 1, 255, 256, True)
       and (m.get("promptTokenCount"), m.get("generatedTokenCount")) == (1024, 256)
       and abs(m.get("promptTokensPerSecond", 0) - 1024.0) < 1e-6 and abs(m.get("decodeTokensPerSecond", 0) - 51.0) < 1e-6
       and m.get("firstTokenLatencyMS") == 1000 and m.get("loadTimeSeconds") == 0.5
       and nb.get("tokenIdsHead", [])[:2] == [85364, 125647] and not c.get("protocolFlags")
       and r.get("provenance", {}).get("definitions") == parsers.EXECUTORCH_DEFINITIONS["et_native_bench"]
       and "--prefill_tokens=1024 --decode_tokens=256" in open(os.path.join(state, "engine_cmds")).read()
       and not os.path.exists(model_dev + ".native-benchmark-1024x256.prompt.txt"),
       f"executorch native row: the pinned et_native_bench, 1024 ids in one prefill call and forward, 1 + 255 = 256 "
       f"tokens, the stats line's rates, no prompt pushed (rc {p_ok.returncode}, {nb}, {m}, "
       f"{p_ok.stderr.strip()[-200:]!r})")
    got = records(nb_bad_out, "executorch-xnnpack_")
    r = got[0][1] if got else {}
    ok(p_bad.returncode != 0 and len(got) == 1
       and r.get("conditions", {}).get("protocolFlags") == ["decode-token-count-mismatch"]
       and r.get("conditions", {}).get("nativeBenchmark", {}).get("countsMatch") is False
       and r.get("metrics", {}).get("generatedTokenCount") == 200,
       f"executorch native row: a launch that stopped at 200 tokens keeps its record, flagged "
       f"decode-token-count-mismatch, and the cell is not OK (rc {p_bad.returncode}, "
       f"{r.get('conditions', {}).get('protocolFlags')})")
    with open(os.path.join(dev, et_runner_dir, "et_native_warm"), "w") as fh:
        fh.write("sha256=" + str(pinned.get("et_native_warm_sha256")))
    for out, warmed in ((os.path.join(tmp, "et-native-warm"), True), (os.path.join(tmp, "et-native-no-warmup"), False)):
        p = native_cell(out, "--regime", "warm")
        got = records(out, "executorch-xnnpack_")
        r = got[0][1] if got else {}
        c, m = r.get("conditions", {}), r.get("metrics", {})
        ok(len(got) == 1 and (p.returncode == 0) == warmed and c.get("regime") == "warm" and m.get("coldRun") is False
           and c["nativeBenchmark"]["tool"].startswith("et_native_warm ")
           and c["warm"] and c["engineSettings"]["--warmup"] is True and c["engineSettings"]["--cpu_threads"] == "4"
           and (c.get("warmupIteration") or {}).get("promptTokensPerSecond") == (512 if warmed else None)
           and (c.get("protocolFlags") or []) == ([] if warmed else ["warmup-iteration-missing"])
           and r.get("engineArtifact") == pinned.get("et_native_warm_sha256") and c.get("passProgram") == "et_native_warm"
           and abs(m.get("promptTokensPerSecond", 0) - 1024.0) < 1e-6 and abs(m.get("decodeTokensPerSecond", 0) - 51.0) < 1e-6
           and re.search("et_native_warm --model_path=.* --decode_tokens=256 --warmup", open(os.path.join(state, "engine_cmds")).read()),
           f"executorch native row, regime warm: the timed pass's rates, the first pass beside them; without its line the "
           f"record is flagged (rc {p.returncode}, {c.get('regime')}, {c.get('warmupIteration')}, {c.get('protocolFlags')}, "
           f"cold {m.get('coldRun')}, {p.stderr.strip()[-200:]!r})")
    g4_native = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime",
                                "executorch", "--backend", "xnnpack", "--model-id", f"own-export/{g4stem}",
                                "--file", f"{g4stem}.pte", "--recipe", g4alias, "--task", "native-benchmark-1024x256",
                                "--runs", "1", "--out", os.path.join(tmp, "et-native-g4")],
                               env=env_et, capture_output=True, text=True)
    ok(g4_native.returncode != 0 and "Qwen 3 exports only" in g4_native.stderr
       and not records(os.path.join(tmp, "et-native-g4"), "executorch-xnnpack_"),
       f"executorch native row of a Gemma 4 export stops before any launch "
       f"(rc {g4_native.returncode}, {g4_native.stderr.strip()[-160:]!r})")
    # the summary row of an executorch record, and its pool (build_summary, arm_row)
    def iter_executorch_records(raw_dirs=None, *, with_source_key=False, exclude_comparisons=False):
        # Each fixture record comes from a campaign JSON file, with no per-file source key.
        for path, record in recs_et:
            yield (path, record, "") if with_source_key else (path, record)

    with patch.object(build_summary, "ROOT", raw_root.rsplit(os.sep + "raw", 1)[0]), \
         patch.object(build_summary, "OUT", os.path.join(tmp, "summary-et")), \
         patch.object(build_summary, "iter_device_records", iter_executorch_records):
        os.makedirs(build_summary.OUT, exist_ok=True)
        path, _ = build_summary.build_device()
    rows_et = list(csv.DictReader(open(path)))
    got = sorted((r["runtime"], r["task"], r["context_tokens"], r["text_check"], r["prompt_tokens"],
                  r["mem_resident_peak_mb"], r["quantization"] == label) for r in rows_et)
    ok(got == [("executorch-xnnpack", "long-context-1024-gen256", "2048", "PASS", "1338", "1034.859375", True),
               ("executorch-xnnpack", "short-chat", "2048", "PASS", "19", "1031.214844", True)]
       and arm_row([r for r in rows_et if r["task"] == "short-chat"])["cold_n"] == 1,
       f"summary rows: arm, allocation, text check, prompt count, peak, label; arm_row pools the cold run (got {got})")
    # the Mac writer builds the same keys from a stored launch (the r1 cold short-chat stdout)
    import executorch_mac
    from types import SimpleNamespace
    inputs = parsers.executorch_inputs(et_models, f"{stem}.pte", "short-chat", alias, ROOT)
    host = {"loadAverage": [2.0, 2.0, 2.0], "cpuSpeedLimit": None, "others": [], "thermal": "nominal"}
    mac_pin = json.load(open(os.path.join(ROOT, "environment.lock.json")))["arms"]["executorch"]
    mac_tag = mac_pin["tag"]
    mac_sha = mac_pin["mac"]["binaries"]["llama_main"]["sha256"]
    mac = executorch_mac.build_record(
        SimpleNamespace(model_id=f"own-export/{stem}", backend="xnnpack", task="short-chat", context_tokens=None,
                        campaign_dir=os.path.join(tmp, "mac")),
        inputs, 1, True, rd("mac-short-chat-cold-1.stdout.txt"), "", 0, 1256194048, 1.619, host, host,
        {"systemName": "macOS", "modelIdentifier": "Mac16,9"}, ["llama_main"], mac_sha,
        {k: os.path.join(tmp, "mac", f"x.{k}") for k in ("stdout", "stderr", "log")})
    unchecked = executorch_mac.validate(mac)
    ok(mac["runtime"] == "executorch-xnnpack" and mac["status"] == "ok" and mac["engineVersion"] == mac_tag
       and round(mac["metrics"]["decodeTokensPerSecond"], 2) == 110.63 and mac["metrics"]["memoryPeakResidentMB"] == 1198.0
       and mac["metrics"]["coldRun"] is True and mac["conditions"]["warm"] is False
       and mac["conditions"]["contextTokens"] == 2048 and mac["conditions"]["textCheck"]["status"] == "PASS"
       and mac["provenance"]["definitions"] == parsers.EXECUTORCH_DEFINITIONS["llama_main"],
       f"Mac writer: the r1 cold launch's record (decode 110.63, ru_maxrss 1198.0 MiB, {mac_tag} by the "
       f"lock's sha; schema {'validated' if not unchecked else 'not checked here: ' + unchecked})")

    # the Mac witness reads BENCH_EXTRA_PINS too (add-only, as load_pins): another harness's mac build
    # registered there (mac_<runner>[_<backend>]_sha256) is stamped with its label; a label that is
    # the lock's pinned tag refuses; an unmatched sha stays "unknown"
    saved_extra_mac = os.environ.get("BENCH_EXTRA_PINS")
    extra_mac = os.path.join(tmp, "engine-pins.extra-mac.json")
    try:
        os.environ["BENCH_EXTRA_PINS"] = extra_mac
        with open(extra_mac, "w") as fh:
            json.dump({"executorch": {"v1.5.1-src-3b606839": {
                "mac_llama_main_sha256": "a" * 64, "mac_llama_main_mlx_sha256": "b" * 64}}}, fh)
        got_x = executorch_mac.witness("llama_main", "a" * 64)
        got_m = executorch_mac.witness("llama_main", "b" * 64, backend="mlx")
        got_u = executorch_mac.witness("llama_main", "c" * 64)
        with open(extra_mac, "w") as fh:
            json.dump({"executorch": {mac_tag: {"mac_llama_main_sha256": "a" * 64}}}, fh)
        try:
            executorch_mac.witness("llama_main", "a" * 64)
            refused_pin = False
        except SystemExit:
            refused_pin = True
    finally:
        if saved_extra_mac is None:
            os.environ.pop("BENCH_EXTRA_PINS", None)
        else:
            os.environ["BENCH_EXTRA_PINS"] = saved_extra_mac
    ok(got_x == "v1.5.1-src-3b606839" and got_m == "v1.5.1-src-3b606839"
       and got_u.startswith("unknown (mac llama_main sha unmatched") and refused_pin,
       f"Mac witness + BENCH_EXTRA_PINS: xnnpack {got_x!r}, mlx {got_m!r}, unmatched {got_u!r}, "
       f"the pinned tag refused: {refused_pin}")

    # a llama_main prompt rendered from another text of the task (the 1K task's "passage above" tail,
    # sha256 f64fb515…, before 2026-10-19) is refused with the re-render command, never run
    listing = os.path.join(et_models, stem + ".prompts", "prompts.json")
    current = open(listing).read()
    stale = json.loads(current)
    stale["tasks"]["long-context-1024-gen256"]["sourceSha256"] = (
        "f64fb5151d79d1dd64bcb2adcad67ddfb6a1605a8ac1aeffd6c442d36e0ef426")
    with open(listing, "w") as fh:
        json.dump(stale, fh)
    try:
        parsers.executorch_inputs(et_models, f"{stem}.pte", "long-context-1024-gen256", alias, ROOT)
        refused = ""
    except ValueError as e:
        refused = str(e)
    with open(listing, "w") as fh:
        fh.write(current)
    ok("rendered from another prompts/text/long-context-1024-gen256.txt" in refused and "re-render:" in refused
       and "make_prompts.py" in refused,
       f"executorch_inputs refuses a render of an older task text (got {refused[:160]!r})")
    ok(parsers.executorch_inputs(et_models, f"{stem}.pte", "long-context-1024-gen256", alias, ROOT)["promptSha256"]
       == hashlib.sha256(rd("long-context-1024-gen256.qwen3-chat.txt").encode()).hexdigest(),
       "executorch_inputs takes the render again once its source is the repository prompt")

    # BENCH_EXTRA_RECIPES: another harness's recipe aliases, added at lookup time (add-only, as
    # load_pins): its alias labels the staged export; an alias already in EXECUTORCH_RECIPES, or an
    # entry without runner / executorch / label, refuses; unset = the compiled table only
    saved_recipes = os.environ.get("BENCH_EXTRA_RECIPES")
    extra_recipes = os.path.join(tmp, "executorch-recipes.extra.json")
    extra_alias = "selftest-extra-xnnpack-8da4w-emb8"
    try:
        os.environ["BENCH_EXTRA_RECIPES"] = extra_recipes
        with open(extra_recipes, "w") as fh:
            json.dump({"_doc": "x", extra_alias: {**parsers.EXECUTORCH_RECIPES[alias],
                                                  "label": "another harness's label"}}, fh)
        got_extra = parsers.executorch_inputs(et_models, f"{stem}.pte", "short-chat", extra_alias, ROOT)
        refusals = []
        for bad in ({alias: parsers.EXECUTORCH_RECIPES[alias]}, {"x-no-label": {"runner": "llama_main"}}):
            with open(extra_recipes, "w") as fh:
                json.dump(bad, fh)
            try:
                parsers.executorch_recipe_problems(alias, recipe)
                refusals.append("loaded")
            except SystemExit as e:
                refusals.append(str(e))
    finally:
        if saved_recipes is None:
            os.environ.pop("BENCH_EXTRA_RECIPES", None)
        else:
            os.environ["BENCH_EXTRA_RECIPES"] = saved_recipes
    unset = parsers.executorch_recipe_problems(extra_alias, recipe)
    ok(got_extra["label"] == "another harness's label" and got_extra["alias"] == extra_alias
       and "is already in parsers.EXECUTORCH_RECIPES" in refusals[0] and "needs runner" in refusals[1]
       and unset and "has no label" in unset[0],
       f"BENCH_EXTRA_RECIPES adds an alias (label {got_extra['label']!r}); refuses a compiled alias and an "
       f"entry without a label ({[r[:60] for r in refusals]}); unset, the alias is unknown ({unset})")

    # Check the BF16 MLX recipe's YAML settings and its delegate.
    mlx_alias, mlx_yaml = "et1.5.1-mlx-4w-g64-bf16", (
        "model:\n  use_kv_cache: true\n  dtype_override: bf16\nquantization:\n  qmode: 4w\n  group_size: 64\n"
        "backend:\n  mlx:\n    enabled: true\nexport:\n  max_context_length: 2048\n")
    mlx_recipe = {"executorch": "1.5.1", "model_class": "qwen3_0_6b",
                  "config_yaml_path": "examples/models/lfm2/config/lfm2_mlx_4w.yaml",
                  "resolved_config_yaml": mlx_yaml,
                  "export_args": {"export.max_seq_length": 2048, "export.max_context_length": 2048}}
    taken = parsers.executorch_recipe_problems(mlx_alias, mlx_recipe)
    changed = {new: parsers.executorch_recipe_problems(
                   mlx_alias, {**mlx_recipe, "resolved_config_yaml": mlx_yaml.replace(old, new)})
               for old, new in (("dtype_override: bf16", "dtype_override: fp32"), ("group_size: 64", "group_size: 128"),
                                ("qmode: 4w", "qmode: 8da4w"), ("  mlx:", "  xnnpack:"),
                                ("group_size: 64", "group_size: 64\n  embedding_quantize: 8,0"))}
    ok(taken == [] and all(len(p) == 1 for p in changed.values())
       and "does not enable the mlx backend" in changed["  xnnpack:"][0],
       f"recipe {mlx_alias}: its own export is taken ({taken}), each changed fact is refused by itself "
       f"({[p[0][:60] if p else 'taken' for p in changed.values()]})")
    crossed = {"the CPU export under the MLX alias": parsers.executorch_recipe_problems(mlx_alias, recipe),
               "the MLX export under the CPU alias": parsers.executorch_recipe_problems(alias, mlx_recipe),
               "the MLX export under the fp32 MLX alias": parsers.executorch_recipe_problems(
                   "et1.5.1-mlx-4w-g128-emb8", mlx_recipe)}
    ok(all(crossed.values()), f"no recipe takes another one's export ({ {k: len(v) for k, v in crossed.items()} } problems)")

    # the start temperature (BENCH_COOL_START_C) and the rest between two passes (BENCH_WARM_REST): in a list of several
    # engines every CPU launch waits and says so in its record, whatever the engine and outside round mode too, and no GPU
    # launch does. The stand-in phone's battery always reads 31.6 C.
    sb_tag = litert_side_build(tmp, dev, et_pins)[0]
    side = f"engine-build={sb_tag} local=1 file={litert_model} context-tokens=2048 regime=warm"
    cells_k, cells_ke = os.path.join(tmp, "k.cells"), os.path.join(tmp, "ke.cells")
    with open(cells_k, "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat runs=1 file={gguf_model}\n"
                 f"android llama.cpp fake/gguf native-benchmark-1024x256 runs=1 cooldown=0 file={gguf_model}\n"
                 f"android litert-lm fake/side native-benchmark-1024x256 runs=1 backend=cpu {side}\n"
                 f"android litert-lm fake/side native-benchmark-1024x256 runs=1 backend=gpu {side}\n")
    with open(cells_ke, "w") as fh:
        fh.write(f"android executorch own-export/{stem} short-chat backend=xnnpack local=1 file={stem}.pte "
                 f"recipe={alias} runs=1\n")
    cpu_rows = {("executorch-xnnpack", "short-chat"), ("litert-lm-cpu", "native-benchmark-1024x256"),
                ("llama.cpp", "native-benchmark-1024x256"), ("llama.cpp", "short-chat")}
    gpu_row = ("litert-lm-gpu", "native-benchmark-1024x256")
    with open(os.path.join(tmp, "k1.cells"), "w") as fh:
        fh.write(f"android llama.cpp fake/gguf short-chat runs=1 file={gguf_model}\n")

    said = {}       # {campaign: what its runs printed}

    def cool_campaign(name, lists, **switches):
        """{(arm, task): record} of these lists under these switches."""
        print(f"--- campaign {name} ({switches})")
        out = {}
        for n, (cells, base) in enumerate(lists):
            schedule([20.0, 33.0, 33.0])
            json.dump([{"stdout": os.path.join(fx, "s26-short-chat.stdout.txt"),
                        "stderr": os.path.join(fx, "s26-short-chat.stderr.txt")}],
                      open(os.path.join(state, "et_launches.json"), "w"))
            campaign = f"selftest-{name.lower()}-{n}"
            said[name] = said.get(name, "") + run_campaign_out(dict(base, CAMPAIGN=campaign, GATE_RETRY="0", **switches), cells)[1]
            for _, r in records(os.path.join(raw_root, campaign, "app-path-android"), ""):
                out[(r["runtime"], r["task"])] = r
        return out

    def passes_said(name):
        return re.findall(r"(?m)^run 1/1 .*?( passes=\d+)?$", said[name])

    def starts(recs):
        return {k: r["conditions"].get("startTemperature") for k, r in recs.items()}

    def marks(recs, flag="warm-start"):
        return {k for k, r in recs.items() if flag in (r["conditions"].get("protocolFlags") or [])}
    if os.path.exists(cmds):
        os.remove(cmds)
    warm_k = cool_campaign("K", ((cells_k, env), (cells_ke, env_et)), BENCH_COOL_START_C="30", BENCH_COOL_WAIT="1",
                           BENCH_WARM_REST="7")
    shells = open(cmds).read().splitlines() if os.path.exists(cmds) else []
    got = starts(warm_k)
    ok(set(got) == cpu_rows | {gpu_row}, f"one record of each engine's row (got {sorted(got)})")
    ok({k for k, s in got.items() if s} == cpu_rows and marks(warm_k) == cpu_rows
       and all((s["gateC"], s["startC"], s["warmStart"]) == (30.0, 31.6, True) and s["waitedSeconds"] >= 1
               for s in got.values() if s),
       f"a gate below the battery's reading: every CPU row waited, ran, is flagged warm-start and says at what "
       f"temperature it began; the GPU row did not wait and says nothing (got {got}, {sorted(marks(warm_k))})")
    two = got.get(("llama.cpp", "native-benchmark-1024x256")) or {}
    ok(len(two.get("launches", [])) == 2 and two["waitedSeconds"] >= 2
       and all("launches" not in s for k, s in got.items() if s and s is not two),
       f"a llama-bench run in two launches: both waited, each launch's own values kept (got {two})")
    rests = [s for s in shells if "--sleep_between_iterations" in s]
    lit_cpu, lit_gpu = (warm_k.get((arm, "native-benchmark-1024x256"), {}).get("metrics", {})
                        for arm in ("litert-lm-cpu", "litert-lm-gpu"))
    ok("memoryMedianResidentMB" not in lit_cpu and "memoryPeakResidentMB" in lit_cpu
       and "memoryMedianResidentMB" in lit_gpu and len(rests) == 1
       and "--backend=cpu " in rests[0] and rests[0].endswith("--num_iterations=2 --sleep_between_iterations=7s"),
       f"the rest: in LiteRT-LM's CPU command alone, no median memory over the pause on the CPU row, its peak kept, the GPU row's memory as without a rest "
       f"(got {sorted(lit_cpu)} / {sorted(lit_gpu)}, {rests})")
    ok(passes_said("K") == ["", "", " passes=2", "", ""], f"and that row's run line alone says its two iterations, for the time a list takes (got {passes_said('K')})")
    one = ((os.path.join(tmp, "k1.cells"), env),)
    late = cool_campaign("K2", one, BENCH_COOL_START_C="30", BENCH_COOL_WAIT="60", BENCH_GATE_DEADLINE=str(int(time.time()) - 1))
    ok(len(marks(late)) == len(late) == 1 and all(s["waitedSeconds"] < 50 for s in starts(late).values()),
       f"the dashboard job's deadline has passed: the launch does not wait any longer and is flagged (got {starts(late)})")
    cold = cool_campaign("K3", one, BENCH_COOL_START_C="32")
    ok(len(cold) == 1 and not marks(cold) and all((s["gateC"], s["startC"], s["warmStart"]) == (32.0, 31.6, False)
                                                  for s in starts(cold).values()),
       f"a phone that is cool enough: no flag, and the record still names the gate (got {starts(cold)})")
    warm_only = cool_campaign("K4", ((cells_k, env),), BENCH_COOL_START_C="30", BENCH_COOL_WAIT="1", BENCH_COOL_REGIME="warm")
    ok(len(warm_only) == 4 and {k for k, s in starts(warm_only).items() if s} == marks(warm_only)
       == {("litert-lm-cpu", "native-benchmark-1024x256")},
       f"BENCH_COOL_REGIME=warm: of the CPU rows only the warm one waited (got {starts(warm_only)})")
    ok(passes_said("K4") == [""] * 4, f"without BENCH_WARM_REST no run line says it (got {passes_said('K4')})")
    plain = [r for camp in ("selftest-lb", "selftest-et", "selftest-w") for root in (raw_root, side_raw)
             for _, r in records(os.path.join(root, camp, "app-path-android"), "")]
    ok(len(plain) >= 4 and not any("startTemperature" in r["conditions"] or "sleep_between_iterations" in json.dumps(r)
                                   for r in plain),
       f"without the two switches ({len(plain)} records of the campaigns above): nothing about them in a record")
    # llama.cpp's GPU line: the release's Snapdragon build runs beside the one the line names; its records say the release and the build
    new_side, gp_pins = "b99999-snapdragon", json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))
    gp_sha = {}
    for path in ("bin/llama-cli", "bin/llama-bench", *(f"lib/{lib}" for lib in pin["so_files"])):
        gp_sha[path] = hashlib.sha256(f"{new_side} {path}".encode()).hexdigest()
        os.makedirs(os.path.dirname(os.path.join(dev, "engines", new_side, path)), exist_ok=True)
        with open(os.path.join(dev, "engines", new_side, path), "w") as fh:
            fh.write("sha256=" + gp_sha[path])
    gp_pins["llama.cpp"][new_side] = {"engine_version": new_side, "llama_bench_sha256": gp_sha["bin/llama-bench"],
                                      "llama_cli_sha256": gp_sha["bin/llama-cli"], "script_settings": pin["script_settings"],
                                      "so_files": {lib: gp_sha[f"lib/{lib}"] for lib in pin["so_files"]}}
    gp_path, cells_gp = os.path.join(tmp, "engine-pins.gpu-beside.json"), os.path.join(tmp, "gpu-beside.cells")
    json.dump(gp_pins, open(gp_path, "w"))
    gp_row = f"android llama.cpp fake/gguf short-chat runs=1 backend=gpu engine-build=b11469-snapdragon file={gguf_model}"
    with open(cells_gp, "w") as fh:
        fh.write(gp_row + "\n" + gp_row.replace("b11469-snapdragon", new_side) + " beside=b99999\n")
    errors, _ = validate_cells.validate_file(cells_gp)
    schedule([88.5, 88.8])
    rc = run_campaign(dict(env, CAMPAIGN="selftest-gpu-beside", BENCH_RAW_ROOT=side_raw, BENCH_TEST_PINS=gp_path), cells_gp)
    got = sorted((r["engineVersion"], r["conditions"].get("engineBuild"), "__besideb99999_" in os.path.basename(p))
                 for p, r in records(os.path.join(side_raw, "selftest-gpu-beside", "app-path-android"), "llama.cpp-gpu_"))
    ok(not errors and rc == 0 and got == [("b11469-snapdragon", "b11469-snapdragon", False), ("b99999", new_side, True)],
       f"beside: a llama.cpp GPU line's release runs by its Snapdragon build, in a capture of its own (rc {rc}, got {got}, {errors})")


def check_pinned_builds():
    """BENCH_SITTING=1 and what an engine shows of itself: LiteRT-LM's flat and side builds (campaigns S, S2, W), llama.cpp's flat one."""
    tmp, state, dev, raw_root, env, schedule, litert_model, gguf_model = phone(started=False)
    sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
    import beside_failures
    import build_summary
    import run_campaign as rcmp
    import validate_cells
    cmds = os.path.join(state, "engine_cmds")

    # Flat prompt and native launches both witness advanced_main. The
    # pin's build passes and stamps it; another registered tag's build stops with rc 5, no launch.
    reg = json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))
    lt_tag = reg["android_pins"]["litert-lm"]
    other_tag = next(t for t, e in reg["litert-lm"].items()
                     if t != lt_tag and e.get("litert_lm_main_sha256") and e.get("litert_lm_advanced_main_sha256"))
    flat_saved = {n: open(os.path.join(dev, n)).read() for n in ("litert_lm_main", "litert_lm_advanced_main")}

    def put_flat(tag):
        for n in ("litert_lm_main", "litert_lm_advanced_main"):
            with open(os.path.join(dev, n), "w") as fh:
                fh.write("sha256=" + reg["litert-lm"][tag][n + "_sha256"])

    def litert_sitting(task, out, extra=()):
        return subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime",
                               "litert-lm", "--backend", "gpu", "--model-id", "fake/model", "--file", litert_model,
                               "--task", task, "--runs", "1", "--out", out, *extra],
                              env=dict(env, BENCH_SITTING="1"), capture_output=True, text=True)
    engine_calls = os.path.join(state, "engine_calls")
    print(f"--- litert-lm under BENCH_SITTING=1 (android_pins: {lt_tag})")
    put_flat(lt_tag)
    out_ok = os.path.join(tmp, "lt-sitting")
    p_b = litert_sitting("native-benchmark-1024x256", out_ok, ("--context-tokens", "2048"))
    p_s = litert_sitting("short-chat", out_ok)
    got = sorted((r["task"], r["engineVersion"], r["engineArtifact"]) for _, r in records(out_ok, "litert-lm-gpu_"))
    ok(p_b.returncode == 0 and "PIN MISMATCH" not in p_b.stdout
       and ("native-benchmark-1024x256", lt_tag, reg["litert-lm"][lt_tag]["litert_lm_advanced_main_sha256"]) in got,
       f"sitting: the {lt_tag} litert_lm_advanced_main (android_pins) passes the pin check on a native-benchmark row "
       f"and stamps {lt_tag} (rc {p_b.returncode}, got {got}, {p_b.stdout.strip()[-160:]!r})")
    ok(p_s.returncode == 0 and "PIN MISMATCH" not in p_s.stdout
       and ("short-chat", lt_tag, reg["litert-lm"][lt_tag]["litert_lm_advanced_main_sha256"]) in got,
       f"sitting: a short-chat row launches litert_lm_advanced_main and passes against litert_lm_advanced_main_sha256 of {lt_tag} "
       f"(rc {p_s.returncode}, got {got}, {p_s.stdout.strip()[-160:]!r})")
    chat = [r for _, r in records(out_ok, "litert-lm-gpu_") if r["task"] == "short-chat"]
    ok(len(chat) == 1 and chat[0]["conditions"]["engineCommand"].startswith("./litert_lm_advanced_main ")
       and chat[0]["conditions"]["outputTokenBudget"] == 128
       and chat[0]["conditions"]["textCheck"]["status"] == "PASS"
       and open(os.path.join(out_ok, chat[0]["provenance"]["decodedText"])).read() == "[thought] " + ON_TASK + "[/thought]",
       "flat short-chat: one record, command, cap and checked thought text")
    put_flat(other_tag)
    n_lt = len(open(engine_calls).read().splitlines()) if os.path.exists(engine_calls) else 0
    out_bad = os.path.join(tmp, "lt-sitting-other")
    p = litert_sitting("native-benchmark-1024x256", out_bad, ("--context-tokens", "2048"))
    n_lt_after = len(open(engine_calls).read().splitlines()) if os.path.exists(engine_calls) else 0
    ok(p.returncode == 5 and f"PIN MISMATCH before launch: litert_lm_advanced_main {other_tag} " in p.stdout
       and f"(expected {lt_tag} litert_lm_advanced_main_sha256 " in p.stdout
       and n_lt_after == n_lt and not records(out_bad, "litert-lm-gpu_"),
       f"sitting: the {other_tag} build on a phone pinned to {lt_tag} stops with rc 5 before any launch, the line "
       f"names the expected tag and field, no record (rc {p.returncode}, engine shells {n_lt_after - n_lt}, "
       f"{p.stdout.strip()[-200:]!r})")
    for n, text in flat_saved.items():
        with open(os.path.join(dev, n), "w") as fh:
            fh.write(text)

    # LiteRT-LM cpu / gpu side builds (2026-10-20): a build other than the flat pin, its two tools and
    # seven libraries flat in DEV/engines/<tag>, named by engine-build= on a cpu / gpu row; the flat dir
    # is never touched. The witness reads the tool and the seven libs, BENCH_SITTING=1 expects the cell's
    # tag, the commands are the flat build's by absolute path with the build's LD_LIBRARY_PATH, ynnpack=1
    # adds --enable_ynnpack=true and is an arm of its own (litert-lm-cpu-ynnpack), the build's lines go
    # to backendRegistered with YNNPACK's line counts, the cache marker names the build, and a launch whose
    # lines show another device (no YNNPACK line when asked for) is kept, flagged backend-not-registered.
    sb_tag, sb_eng, sb_libs, sb_files, sb_sha, sb_pins, sb_pins_path = litert_side_build(tmp, dev, reg)
    sb_dev = f"/data/local/tmp/llmbench/engines/{sb_tag}"
    sb_model = "/data/local/tmp/llmbench/models/fake_side_fake_model.litertlm"
    cells_s = os.path.join(tmp, "s.cells")
    with open(cells_s, "w") as fh:
        fh.write(f"android litert-lm fake/side short-chat runs=2 backend=gpu engine-build={sb_tag} local=1 "
                 f"file={litert_model}\n"
                 f"android litert-lm fake/side native-benchmark-1024x256 runs=1 backend=cpu engine-build={sb_tag} "
                 f"local=1 file={litert_model} context-tokens=2048\n"
                 f"android litert-lm fake/side native-benchmark-1024x256 runs=1 backend=cpu engine-build={sb_tag} "
                 f"ynnpack=1 local=1 file={litert_model} context-tokens=2048\n"
                 f"android litert-lm fake/side native-benchmark-1024x256 runs=1 backend=cpu engine-build={sb_tag} "
                 f"ynnpack=0 local=1 file={litert_model} context-tokens=2048\n")
    errors, _ = validate_cells.validate_file(cells_s)
    ok(not errors, f"side build cells validate (got {errors})")
    flat_before = {n: open(os.path.join(dev, n)).read() for n in ("litert_lm_main", "litert_lm_advanced_main")}
    if os.path.exists(cmds):
        os.remove(cmds)
    schedule([40.0, 41.0, 30.0, 31.0, 32.0])
    print(f"--- campaign S (LiteRT-LM cpu / gpu side build {sb_tag} under BENCH_SITTING=1: gpu short-chat x2, "
          "cpu protocol with default, ynnpack=1 and ynnpack=0)")
    env_s = dict(env, CAMPAIGN="selftest-s", BENCH_TEST_PINS=sb_pins_path, BENCH_SITTING="1")
    # a marker from before the side builds read the model through their own link (caches beside
    # the flat copy, which they no longer read): it must not count (run 1 below stays firstEver)
    os.makedirs(os.path.join(dev, "markers"), exist_ok=True)
    open(os.path.join(dev, "markers", os.path.basename(sb_model) + f".gpu.{sb_tag}.cachebuilt"), "w").close()
    rc = run_campaign(env_s, cells_s)
    ok(rc == 0, f"campaign S exits 0 (got {rc})")
    out_s = os.path.join(raw_root, "selftest-s", "app-path-android")
    gpu_s = [r for _, r in records(out_s, "litert-lm-gpu_")]
    cpu_s = [r for _, r in records(out_s, "litert-lm-cpu_")]
    ynn_s = [r for _, r in records(out_s, "litert-lm-cpu-ynnpack_")]
    xnn_s = [r for _, r in records(out_s, "litert-lm-cpu-xnnpack_")]
    x = xnn_s[0]["conditions"] if xnn_s else {}
    ok(len(xnn_s) == 1 and xnn_s[0]["runtime"] == "litert-lm-cpu-xnnpack"
       and x.get("engineCommand", "").endswith(" --enable_ynnpack=false")
       and x.get("ynnpackMode") == "0" and x.get("ynnpackRequested") == "off" and x.get("enableYnnpack") is False
       and x.get("cpuKernels") == "xnnpack" and x.get("ynnpackLines") == {"ops": 0, "partitions": 0}
       and not x.get("protocolFlags")
       and os.path.exists(os.path.join(dev, "markers", os.path.basename(sb_model) + f".cpu-xnnpack.{sb_tag}.sidecache.cachebuilt")),
       f"side cpu, ynnpack=0: explicit false, separate arm and marker (got {x})")
    for cell in rcmp.parse_cells(cells_s)[1]:
        if cell["opts"]["backend"] == "cpu":
            label = rcmp.arm_of(cell) if "ynnpack" in cell["opts"] else "litert-lm/cpu"
            ok(rcmp.launch_label(cell) == f"{label} fake/side native-benchmark-1024x256",
               f"launch label for {label}")
            paths = rcmp.cell_records(cell, out_s)
            row = json.load(open(paths[0])) if len(paths) == 1 else {}
            ok(row.get("runtime") == rcmp.arm_of(cell)
               and rcmp.planned_command(cell)[0].endswith(row["conditions"]["engineCommand"].split(" ", 1)[1]),
               f"side cpu: planned command and capture match {rcmp.cell_id(cell)}")
    gpu_lines = ["Choose backend: gpu", "enable_ynnpack: 0", "RegisterAccelerator: ptr=<addr>, name=LiteRT GPU",
                 "Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered.",
                 "XNNPACK CPU accelerator registered."] + [
        f"Replacing 436 out of 436 node(s) with delegate (LITERT_CL) node, yielding 1 partitions for subgraph {i} ({s})."
        for i, s in enumerate(("prefill_128", "prefill_1024", "decode"))]
    sb_link = f"{sb_dev}/models/{os.path.basename(sb_model)}"  # run_cell.side_model_path
    sc_cmd = (f"{sb_dev}/litert_lm_advanced_main --backend=gpu --model_path={sb_link} "
              "--input_prompt_file=/data/local/tmp/llmbench/prompts/short-chat.txt --max_output_tokens=128 "
              "--num_iterations=1 --async=false --benchmark --benchmark_prefill_tokens=0 "
              "--benchmark_decode_tokens=0 --use_session=false")
    if len(gpu_s) == 2:
        r, c = gpu_s[0], gpu_s[0]["conditions"]
        ok((r["runtime"], r["engineVersion"], r["engineArtifact"]) == ("litert-lm-gpu", sb_tag, sb_sha["litert_lm_advanced_main"]),
           f"side gpu: runtime litert-lm-gpu, engineVersion {sb_tag} (litert_lm_advanced_main + 7 libs matched in the build's "
           f"dir), passing BENCH_SITTING=1 (got {r['runtime']}, {r['engineVersion']})")
        ok(c.get("engineBuild") == sb_tag and c.get("engineCommand") == f"LD_LIBRARY_PATH={sb_dev} {sc_cmd}",
           f"side gpu: engineBuild and engineCommand = the build's env + the flat build's short-chat command by "
           f"absolute path: {c.get('engineCommand')!r}")
        ok(c.get("backendRegistered") == gpu_lines and not c.get("protocolFlags") and "enableYnnpack" not in c,
           f"side gpu: backendRegistered = the build's lines (addresses as <addr>), not flagged "
           f"(got {c.get('backendRegistered')}, flags {c.get('protocolFlags')})")
        ok(all((x["conditions"].get("gpuAccelerator"), x["conditions"].get("gpuAcceleratorLine"))
               == ("prebuilt-dynamic", GPU_DYNAMIC_LINE) for x in gpu_s),
           f"side gpu: gpuAccelerator prebuilt-dynamic with the engine's Dynamically loaded line "
           f"(got {[(x['conditions'].get('gpuAccelerator'), x['conditions'].get('gpuAcceleratorLine')) for x in gpu_s]})")
        ok([x["metrics"].get("firstEver") for x in gpu_s] == [True, False]
           and os.path.exists(os.path.join(dev, "markers", os.path.basename(sb_model) + f".gpu.{sb_tag}.sidecache.cachebuilt"))
           and r["provenance"]["rssBasis"] == gpu_s[1]["provenance"]["rssBasis"]
           and "not in VmRSS" not in r["provenance"]["rssBasis"],
           f"side gpu: the build's own cache marker (run 1 firstEver), rssBasis as the flat build's "
           f"(got {[x['metrics'].get('firstEver') for x in gpu_s]})")
    else:
        ok(False, f"two side gpu records (got {len(gpu_s)})")
    if len(cpu_s) == 1 and len(ynn_s) == 1:
        c0, c1 = cpu_s[0]["conditions"], ynn_s[0]["conditions"]
        ok("gpuAccelerator" not in c0 and "gpuAccelerator" not in c1,
           "side cpu: no gpuAccelerator on a CPU record (LiteRT registers the GPU accelerator on every "
           "launch; the CPU number does not depend on it)")
        ok((cpu_s[0]["runtime"], ynn_s[0]["runtime"]) == ("litert-lm-cpu", "litert-lm-cpu-ynnpack")
           and cpu_s[0]["engineArtifact"] == ynn_s[0]["engineArtifact"] == sb_sha["litert_lm_advanced_main"],
           f"side cpu: XNNPACK and YNNPACK are two arms of one binary (got {cpu_s[0]['runtime']}, {ynn_s[0]['runtime']})")
        ok(c0.get("enableYnnpack") is False and c0.get("ynnpackLines") == {"ops": 0, "partitions": 0}
           and c0.get("ynnpackMode") == "0" and c0.get("ynnpackRequested") == "default" and c0.get("cpuKernels") == "xnnpack"
           and "--enable_ynnpack" not in c0.get("engineCommand", "") and not c0.get("protocolFlags"),
           f"side cpu, default: no flag in the command, no YNNPACK line, not flagged (got {c0.get('ynnpackLines')}, "
           f"{c0.get('protocolFlags')})")
        ok(c1.get("enableYnnpack") is True and c1.get("ynnpackLines") == {"ops": 2, "partitions": 3}
           and c1.get("ynnpackMode") == "1" and c1.get("ynnpackRequested") == "on" and c1.get("cpuKernels") == "ynnpack"
           and c1.get("engineCommand") == (f"LD_LIBRARY_PATH={sb_dev} {sb_dev}/litert_lm_advanced_main --backend=cpu "
                                           f"--model_path={sb_link} --benchmark --benchmark_prefill_tokens=1024 "
                                           "--benchmark_decode_tokens=256 --async=false --max_num_tokens=2048 "
                                           "--enable_ynnpack=true")
           and "max_tokens: 2048" in c1.get("backendRegistered", []) and not c1.get("protocolFlags"),
           f"side cpu, ynnpack on: --enable_ynnpack=true, YNNPACK's per-op lines and partitions counted, the KV echo "
           f"kept, not flagged (got {c1.get('ynnpackLines')}, {c1.get('engineCommand')!r})")
        ok(os.path.exists(os.path.join(dev, "markers", os.path.basename(sb_model) + f".cpu-ynnpack.{sb_tag}.sidecache.cachebuilt"))
           and os.path.exists(os.path.join(dev, "markers", os.path.basename(sb_model) + f".cpu.{sb_tag}.sidecache.cachebuilt")),
           "side cpu: each arm keeps its own cache marker")
    else:
        ok(False, f"one side cpu record and one with ynnpack (got {len(cpu_s)}, {len(ynn_s)})")
    link_path = os.path.join(sb_eng, "models", os.path.basename(sb_model))
    ok(os.path.islink(link_path) and os.readlink(link_path) == os.path.join(dev, "models", os.path.basename(sb_model)),
       f"side build: the model read through a link in the build's dir to the pushed copy (its caches beside the "
       f"link, apart from the flat build's): {link_path} -> {os.readlink(link_path) if os.path.islink(link_path) else None}")
    shells = open(cmds).read().splitlines() if os.path.exists(cmds) else []
    ok(len(shells) == 5 and all(s.startswith(f"cd /data/local/tmp/llmbench && LD_LIBRARY_PATH={sb_dev} taskset f0 "
                                             f"{sb_dev}/litert_lm_") for s in shells)
       and {n: open(os.path.join(dev, n)).read() for n in ("litert_lm_main", "litert_lm_advanced_main")} == flat_before,
       f"side build: every shell runs the build's own tool and libs, the flat dir untouched: {shells[:1]}")
    sb_cache = glob.glob(link_path + "_*_mldrift_program_cache.bin")
    ok(len(sb_cache) == 1 and not glob.glob(os.path.join(dev, "models", os.path.basename(sb_model)) + "_*"),
       f"side gpu: the program cache beside the build's link, none beside the flat copy (got {sb_cache})")
    # a newer release beside the pinned rows (beside=<tag>): each row's launch follows its pinned row's in the round; on
    # the CPU it is the release's own build, on the GPU its GPU build <tag>-pregpu, both stamped with the release, the
    # build itself in conditions.engineBuild; the captures have a name of their own
    bs_pins = json.loads(json.dumps(sb_pins))
    for label in ("v9.9.0", "v9.9.0-pregpu"):
        sha = {n: hashlib.sha256(f"{label} {n}".encode()).hexdigest() for n in sb_files}
        os.makedirs(os.path.join(dev, "engines", label))
        for n in sb_files:
            with open(os.path.join(dev, "engines", label, n), "w") as fh:
                fh.write("sha256=" + sha[n])
        bs_pins["litert-lm"][label] = {"litert_lm_main_sha256": sha["litert_lm_main"], "engine_version": "v9.9.0",
                                       "litert_lm_advanced_main_sha256": sha["litert_lm_advanced_main"],
                                       "so_files": {n: sha[n] for n in sb_libs}}
    bs_pins_path = os.path.join(tmp, "engine-pins.beside.json")
    json.dump(bs_pins, open(bs_pins_path, "w"))
    cells_bs = os.path.join(tmp, "beside.cells")
    pinned = [f"android litert-lm fake/side short-chat runs=2 backend={b} engine-build={sb_tag} local=1 file={litert_model}"
              for b in ("gpu", "cpu")]
    twins = [row.replace(sb_tag, build) + " beside=v9.9.0" for row, build in zip(pinned, ("v9.9.0-pregpu", "v9.9.0"))]
    with open(cells_bs, "w") as fh:
        fh.write("\n".join([pinned[0], twins[0], pinned[1], twins[1]]) + "\n")
    errors, _ = validate_cells.validate_file(cells_bs)
    ok(not errors, f"beside: the release's GPU build on a GPU row and its own build on a CPU row validate (got {errors})")
    schedule([40.0] * 8)
    env_bs = dict(env_s, CAMPAIGN="selftest-beside", BENCH_TEST_PINS=bs_pins_path)
    rc = run_campaign(env_bs, cells_bs)
    out_bs = os.path.join(raw_root, "selftest-beside", "app-path-android")
    got = sorted((r["timestamp"], r["runtime"], r["engineVersion"], r["conditions"].get("engineBuild"), "__besidev9.9.0_" in n)
                 for n, r in ((os.path.basename(p), r) for p, r in records(out_bs, "litert-lm-")))
    one = [("litert-lm-gpu", sb_tag, sb_tag, False), ("litert-lm-gpu", "v9.9.0", "v9.9.0-pregpu", True),
           ("litert-lm-cpu", sb_tag, sb_tag, False), ("litert-lm-cpu", "v9.9.0", "v9.9.0", True)]
    ok(rc == 0 and sorted(g[1:] for g in got) == sorted(one * 2),
       f"beside: both rows of the release ran, stamped v9.9.0 with the build each ran, in captures of their own "
       f"(rc {rc}, got {[g[1:] for g in got]})")
    # a release whose engine a signal ends, or that ends with an error: its row says so in FAILURES.txt, and the summary has its line
    with open(cells_bs, "w") as fh:
        fh.write("\n".join([pinned[1], twins[1]]) + "\n")
    for code, end, word in ((139, 139, "crashed"), (1, beside_failures.NO_START, "did not start")):
        with open(os.path.join(state, "broken_engine"), "w") as fh:
            fh.write(f"engines/v9.9.0 {code}")
        schedule([40.0] * 8)
        rc = run_campaign(dict(env_bs, CAMPAIGN=f"selftest-broken-{code}"), cells_bs)
        folder = os.path.join(raw_root, f"selftest-broken-{code}")
        with open(os.path.join(folder, "app-path-android", "FAILURES.txt")) as fh:
            said = fh.read()
        rows = [build_summary.as_csv_row(build_summary.device_row(path, r, {}, campaign="x"))
                for path, r in records(os.path.join(folder, "app-path-android"), "litert-lm-cpu_")]
        found = [(r["beside_version"], r["what"]) for r in beside_failures.of_campaign(folder, "x", rows)]
        # its two launches: a row in turns with the pinned one is not run again
        ok(rc == 0 and said == f"litert-lm-cpu fake/side short-chat beside=v9.9.0 context-tokens=default file={litert_model} rc={end}\n" * 2
           and found == [("v9.9.0", word)],
           f"beside: an engine that ends with {code} is the release's own failure, and the pinned row's runs count (rc {rc}, {said!r}, {found})")
    os.remove(os.path.join(state, "broken_engine"))
    bs_pins["litert-lm"]["v9.9.0-pregpu"]["engine_version"] = "v9.8.0"
    json.dump(bs_pins, open(bs_pins_path, "w"))
    base = [sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime", "litert-lm", "--model-id", "fake/side", "--file", litert_model,
            "--task", "short-chat", "--runs", "1", "--out", os.path.join(tmp, "beside-refused"), "--beside", "v9.9.0",
            "--serial", "FAKESELF"]
    wrong = subprocess.run([*base, "--backend", "gpu", "--engine-build", "v9.9.0-pregpu"], env=env_bs, capture_output=True, text=True)
    on_cpu = subprocess.run([*base, "--backend", "cpu", "--engine-build", "v9.9.0-pregpu"], env=env_bs, capture_output=True, text=True)
    at = base.index("--beside")
    absent = subprocess.run([*base[:at], *base[at + 2:], "--backend", "gpu", "--engine-build", "v9.7.0"], env=env_bs,
                            capture_output=True, text=True)
    ok(absent.returncode != 0 and "is not on the device" in absent.stderr
       and not os.path.exists(os.path.join(dev, "engines", "v9.7.0")),
       f"a run of a side build the phone does not have stops and leaves no folder of its name there (rc {absent.returncode}, "
       f"{absent.stderr.strip()[-200:]!r})")
    ok(wrong.returncode == 5 and "PIN MISMATCH before launch: beside=v9.9.0 on v9.9.0-pregpu" in wrong.stdout
       and on_cpu.returncode == 2 and "--beside <tag> runs a side build of that release" in on_cpu.stderr,
       f"beside: a GPU build of another release does not launch, and a CPU row takes no GPU build (rc {wrong.returncode}, "
       f"{(wrong.stdout + wrong.stderr).strip()[-160:]!r}; rc {on_cpu.returncode}, {on_cpu.stderr.strip()[-160:]!r})")
    # the marker counts only while the program cache is there: a later sitting reads warm (marker
    # and cache), and a removed side dir (the marker left behind) reads firstEver again
    with open(cells_s, "w") as fh:
        fh.write(f"android litert-lm fake/side short-chat runs=1 backend=gpu engine-build={sb_tag} local=1 "
                 f"file={litert_model}\n")
    warm_cold = []
    for camp, drop in (("selftest-s3", False), ("selftest-s4", True)):
        if drop:
            shutil.rmtree(os.path.join(sb_eng, "models"))
        schedule([42.0])
        run_campaign(dict(env_s, CAMPAIGN=camp), cells_s)
        got = [r for _, r in records(os.path.join(raw_root, camp, "app-path-android"), "litert-lm-gpu_")]
        warm_cold.append([x["metrics"].get("firstEver") for x in got])
    ok(warm_cold == [[False], [True]],
       f"side gpu: marker + cache = warm, marker without the cache (side dir removed) = firstEver "
       f"(got {warm_cold})")
    open(os.path.join(state, "ynn_silent"), "w").close()
    with open(cells_s, "w") as fh:
        fh.write(f"android litert-lm fake/side native-benchmark-1024x256 runs=1 backend=cpu engine-build={sb_tag} "
                 f"ynnpack=1 local=1 file={litert_model} context-tokens=2048\n")
    schedule([29.0])
    print("--- campaign S2 (a ynnpack=1 launch that shows no YNNPACK line)")
    rc = run_campaign(dict(env_s, CAMPAIGN="selftest-s2"), cells_s)
    os.remove(os.path.join(state, "ynn_silent"))
    out_s2 = os.path.join(raw_root, "selftest-s2", "app-path-android")
    s2 = [r for _, r in records(out_s2, "litert-lm-cpu-ynnpack_")]
    fails_s2 = os.path.join(out_s2, "FAILURES.txt")
    fails_s2 = open(fails_s2).read().splitlines() if os.path.exists(fails_s2) else []
    ok(len(s2) == 1 and s2[0]["conditions"].get("protocolFlags") == ["backend-not-registered"]
       and s2[0]["conditions"].get("backendOffReason") == "no YNNPACK line"
       and s2[0]["metrics"].get("decodeTokensPerSecond") == 29.0
       and fails_s2 == ["litert-lm-cpu-ynnpack fake/side native-benchmark-1024x256 rc=1"],
       f"no YNNPACK line on a ynnpack=1 launch: kept, rate kept, flagged backend-not-registered, a failed launch "
       f"under its arm (got {[(r['conditions'].get('protocolFlags'), r['conditions'].get('backendOffReason')) for r in s2]}, "
       f"{fails_s2})")

    import parsers
    # YNNPACK without the flag: v0.21.0's settings echo says auto and the engine picks it by itself (Qwen3 0.6B on
    # the Pixel 8a, 2026-12-19), so the launch ran as asked; under any other echo it is still another arm's launch.
    part = ("VERBOSE: Replacing 1921 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 284 "
            "partitions for subgraph 2 (decode).\n")
    op = "ERROR: external/litert/tflite/delegates/ynnpack/utils.cc:559 allow_blockwise was not true.\n"
    for echo, asked, want in (("enable_ynnpack: auto\n", False, None),
                              ("enable_ynnpack: auto\n", True, None),
                              ("enable_ynnpack: 0\n", False, "2 YNNPACK lines without --enable_ynnpack"),
                              ("enable_ynnpack: false\n", False, "2 YNNPACK lines without --enable_ynnpack"),
                              ("", False, "2 YNNPACK lines without --enable_ynnpack")):
        text = "===ENGINE_OUTPUT===\nChoose backend: cpu\n" + echo + part + op
        got = parsers.litert_side_off_device(parsers.litert_side_lines(text), "cpu", asked,
                                             parsers.ynnpack_counts(text))
        ok(got == want, f"YNNPACK lines with echo {echo.strip()!r}, asked {asked}: {want!r} (got {got!r})")
    # a reply that carries such a line comes after the delegation lines and is not the engine's echo
    for echo, reply, want in (("enable_ynnpack: auto\n", "enable_ynnpack: false\n", None),
                              ("enable_ynnpack: false\n", "enable_ynnpack: auto\n",
                               "2 YNNPACK lines without --enable_ynnpack"),
                              ("", "enable_ynnpack: auto\n", "2 YNNPACK lines without --enable_ynnpack")):
        text = "===ENGINE_OUTPUT===\nChoose backend: cpu\n" + echo + part + op + reply
        got = parsers.litert_side_off_device(parsers.litert_side_lines(text), "cpu", False,
                                             parsers.ynnpack_counts(text))
        ok(got == want, f"echo {echo.strip()!r}, the reply says {reply.strip()!r}: {want!r} (got {got!r})")
    # the same with only a per-op line, or only an inner subgraph's partition, ahead of the reply
    op_line = "ERROR: external/litert/tflite/delegates/ynnpack/utils.cc:559 allow_blockwise was not true.\n"
    inner = ("VERBOSE: Replacing 3 out of 3 node(s) with delegate (YNNPackDelegate) node, yielding 1 partitions "
             "for subgraph 31 (odml.rms_norm.impl_31).\n")
    for name, shown in (("per-op", op_line), ("inner partition", inner)):
        text = "===ENGINE_OUTPUT===\nChoose backend: cpu\n" + shown + "enable_ynnpack: auto\n"
        got = parsers.litert_side_off_device(parsers.litert_side_lines(text), "cpu", False,
                                             parsers.ynnpack_counts(text))
        ok(got == "1 YNNPACK lines without --enable_ynnpack",
           f"{name} line, then a reply that says auto: flagged (got {got!r})")
    xpart = part.replace("YNNPackDelegate", "TfLiteXNNPackDelegate")
    for noise in ("with delegate (YNNPackDelegate) node\nwith delegate (TfLiteXNNPackDelegate) node\n",
                  "The engine says " + part + "See " + op, part.replace("284", "0"), xpart.replace("284", "0")):
        for request in (True, False):
            c = parsers.litert_backend_conditions(noise, "cpu", request)
            ok(c["cpuKernels"] == "unknown" and c["ynnpackLines"] == {"ops": 0, "partitions": 0}
               and ("backendOffReason" in c) == request,
               f"no delegate evidence from {noise[:50]!r}, requested {request}")
    # the engine compiles a signature when the prefill first needs it, after it has said that the conversation runs
    c = parsers.litert_backend_conditions(
        "I0000 00:00:1.0 1 litert_lm_lib.cc:1310] Running single-turn conversation\n" + part, "cpu", False)
    ok(c["cpuKernels"] == "ynnpack" and "backendOffReason" in c, "a signature compiled late counts")
    for late in (part, part.replace("VERBOSE: ", "INFO: ")):
        c = parsers.litert_backend_conditions("I0000 00:00:1.0 1 litert_lm_lib.cc:461] BenchmarkInfo:\n" + late, "cpu", False)
        ok(c["cpuKernels"] == "ynnpack" and "backendOffReason" in c, "and one compiled in a later iteration")
    c = parsers.litert_backend_conditions(xpart + "reply with delegate (YNNPackDelegate)\n", "cpu", False)
    ok(c["cpuKernels"] == "xnnpack" and "backendOffReason" not in c, "reply cannot override XNNPACK")
    for evidence, kernels in (("", "unknown"), (op, "unknown"), (op + xpart, "xnnpack"), (xpart + part, "ynnpack")):
        text = part + "===ENGINE_OUTPUT===\nenable_ynnpack: auto\n" + evidence
        for request in (None, True, False):
            c = parsers.litert_backend_conditions(text, "cpu", request)
            seen = op in evidence or part in evidence
            ok(c["ynnpackMode"] == "auto" and c["cpuKernels"] == kernels
               and ("backendOffReason" in c) == (request is not None and request != seen),
               f"CPU request {request}, echo auto, {kernels} partitions, counts {c['ynnpackLines']}")
    quiet = "===ENGINE_OUTPUT===\nChoose backend: cpu\nenable_ynnpack: auto\n"
    ok(parsers.litert_side_off_device(parsers.litert_side_lines(quiet), "cpu", False, parsers.ynnpack_counts(quiet)) is None
       and parsers.litert_side_off_device(parsers.litert_side_lines(quiet), "cpu", True, parsers.ynnpack_counts(quiet))
       == "no YNNPACK line",
       "echo auto and no YNNPACK line (a Gemma model): fine unasked, still flagged when the row asks for YNNPACK")

    # --regime warm (2026-12-12, cells regime=warm): a LiteRT-LM gpu native-benchmark row runs advanced_main with
    # --num_iterations=2 in one process; the one record per run is iteration 2's (coldRun false, firstEver false,
    # conditions.regime warm), iteration 1's rates stay in conditions.warmupIteration, and the Aggregated block
    # is no iteration. The gpu marker is removed first: a cold run would be firstEver here, the warm one is not.
    cells_w = os.path.join(tmp, "w.cells")
    with open(cells_w, "w") as fh:
        fh.write(f"android litert-lm fake/side native-benchmark-1024x256 runs=1 backend=gpu engine-build={sb_tag} "
                 f"local=1 file={litert_model} context-tokens=2048 regime=warm\n")
    errors, _ = validate_cells.validate_file(cells_w)
    ok(not errors, f"regime=warm cells validate (got {errors})")
    gpu_marker = os.path.join(dev, "markers", os.path.basename(sb_model) + f".gpu.{sb_tag}.sidecache.cachebuilt")
    if os.path.exists(gpu_marker):
        os.remove(gpu_marker)
    if os.path.exists(cmds):
        os.remove(cmds)
    schedule([33.0])
    print("--- campaign W (LiteRT-LM gpu side build, native-benchmark-1024x256 regime=warm)")
    rc = run_campaign(dict(env_s, CAMPAIGN="selftest-w"), cells_w)
    out_w = os.path.join(raw_root, "selftest-w", "app-path-android")
    w_files = records(out_w, "litert-lm-gpu_")
    shells = open(cmds).read().splitlines() if os.path.exists(cmds) else []
    ok(rc == 0 and len(w_files) == 1 and len(shells) == 1 and shells[0].endswith(
        "--async=false --max_num_tokens=2048 --num_iterations=2"),
       f"warm: one launch with --num_iterations=2 appended, one record (rc {rc}, records {len(w_files)}, {shells})")
    if len(w_files) == 1:
        path_w, r = w_files[0]
        c, m = r["conditions"], r["metrics"]
        ok(os.path.basename(path_w).startswith("litert-lm-gpu_fake_side_native-benchmark-1024x256__warm_"),
           f"warm: its captures named apart from the cold row's (got {os.path.basename(path_w)})")
        ok(m.get("coldRun") is False and m.get("firstEver") is False and c.get("regime") == "warm"
           and os.path.exists(gpu_marker),
           f"warm: coldRun false, firstEver false with no marker before the launch, conditions.regime warm, the marker "
           f"written after it (got {m.get('coldRun')}, {m.get('firstEver')}, {c.get('regime')})")
        ok((m.get("decodeTokensPerSecond"), m.get("promptTokensPerSecond"), m.get("promptTokenCount"),
            m.get("generatedTokenCount")) == (33.0, 1002.0, 1024, 256),
           f"warm: the record's metrics are iteration 2's, not the warmup's nor the Aggregated block's (got {m})")
        warmup = c.get("warmupIteration") or {}
        ok({k: warmup.get(k) for k in ("decodeTokensPerSecond", "promptTokensPerSecond", "promptTokenCount",
                                       "generatedTokenCount")}
           == {"decodeTokensPerSecond": 32.0, "promptTokensPerSecond": 1001.0, "promptTokenCount": 1024,
               "generatedTokenCount": 256},
           f"warm: iteration 1 kept in conditions.warmupIteration (got {warmup})")
        nb = c.get("nativeBenchmark") or {}
        ok(nb.get("iterationsParsed") == 2 and nb.get("measuredIteration") == 2 and nb.get("countsMatch") is True
           and nb.get("loggedPrefillTokens") == [1024] and nb.get("loggedDecodeTokens") == [256]
           and not c.get("protocolFlags"),
           f"warm: two iterations, the measured one's counts read from its own block, not flagged (got {nb}, "
           f"{c.get('protocolFlags')})")
    # a launch that prints one or three iterations: its record and log stay, flagged, with no rate, the run not OK
    for n_iter in (1, 3):
        json.dump([n_iter], open(os.path.join(state, "warm_iterations.json"), "w"))
        schedule([34.0])
        camp = f"selftest-w{n_iter}"
        rc = run_campaign(dict(env_s, CAMPAIGN=camp, GATE_RETRY="0"), cells_w)
        out_n = os.path.join(raw_root, camp, "app-path-android")
        got = records(out_n, "litert-lm-gpu_")
        fails_n = os.path.join(out_n, "FAILURES.txt")
        fails_n = open(fails_n).read().splitlines() if os.path.exists(fails_n) else []
        if len(got) == 1:
            c, m = got[0][1]["conditions"], got[0][1]["metrics"]
            ok(c.get("protocolFlags") == [f"benchmark-iteration-count-{n_iter}-expected-2"]
               and "decodeTokensPerSecond" not in m and "promptTokensPerSecond" not in m
               and m.get("coldRun") is False and (c.get("warmupIteration") or {}).get("decodeTokensPerSecond") == 34.0 - (n_iter - 1)
               and (c.get("nativeBenchmark") or {}).get("iterationsParsed") == n_iter
               and os.path.exists(os.path.join(out_n, got[0][1]["provenance"]["rawLog"]))
               and fails_n == ["litert-lm-gpu fake/side native-benchmark-1024x256 rc=1"],
               f"warm, {n_iter} iteration(s): flagged, no rate, warmup kept, log kept, a failed launch "
               f"(got {c.get('protocolFlags')}, {sorted(m)}, {fails_n})")
        else:
            ok(False, f"warm, {n_iter} iteration(s): one record (got {len(got)})")
    # the dry run plans the same command, and refuses warm off a litert-lm cpu / gpu native-benchmark row
    dry = [sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime", "litert-lm",
           "--backend", "gpu", "--engine-build", sb_tag, "--model-id", "fake/side", "--file", litert_model,
           "--task", "native-benchmark-1024x256", "--context-tokens", "2048", "--runs", "1",
           "--out", os.path.join(tmp, "unused"), "--dry-run"]
    plans = [subprocess.run(dry + extra, env=env, capture_output=True, text=True) for extra in
             ([], ["--regime", "cold"], ["--regime", "warm"])]
    try:
        p_default, p_cold, p_warm = (json.loads(p.stdout) for p in plans)
    except ValueError:
        p_default = p_cold = p_warm = {}
    ok(p_default.get("command") and p_default == p_cold and "--num_iterations" not in p_default["command"]
       and p_warm.get("command") == p_default["command"].replace(
           "--max_num_tokens=2048 >", "--max_num_tokens=2048 --num_iterations=2 >")
       and (p_warm.get("regime"), p_warm.get("iterations")) == ("warm", 2) and "regime" not in p_default,
       f"--dry-run: the cold command unchanged (the default = --regime cold), warm = it with --num_iterations=2 "
       f"({p_default.get('command', '')[-80:]!r} / {p_warm.get('command', '')[-80:]!r})")
    for wrong in (["--runtime", "llama.cpp", "--backend", "gpu", "--engine-build", "b11469-snapdragon"],
                  ["--runtime", "litert-lm", "--backend", "npu", "--engine-build", "v0.19.1-qnn247"]):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), *wrong,
                            "--model-id", "fake/side", "--file", "x", "--task", "native-benchmark-1024x256",
                            "--runs", "1", "--out", os.path.join(tmp, "unused"), "--regime", "warm", "--dry-run"],
                           env=env, capture_output=True, text=True)
        ok(p.returncode == 2 and "--regime warm is a litert-lm native-benchmark" in p.stderr and not p.stdout,
           f"run_cell refuses --regime warm on {wrong[1]} {wrong[3]} before any device call "
           f"(rc {p.returncode}, {p.stderr.strip()[-160:]!r})")

    plain = [r for _, r in records(os.path.join(raw_root, "selftest-w", "app-path-android"), "")]
    ok(plain and not any("startTemperature" in r["conditions"] or "sleep_between_iterations" in json.dumps(r) for r in plain),
       f"without BENCH_COOL_START_C and BENCH_WARM_REST ({len(plain)} records of campaign W): nothing about them in a record")

    # llama.cpp's flat build (2026-10-19): from b10903 on the CPU asset's llama-cli is a 7 KB launcher, and
    # b11721's is byte-identical to b10903's, so the witness reads the pin's so_files beside it in the flat
    # dir. The pinned build's launcher and libs stamp the pin and pass BENCH_SITTING=1; the same launcher
    # with the other pin's libs reads that pin (the libs tell the two entries apart) and stops with rc 5;
    # one lib off the pin stamps 'unknown', naming the lib.
    ll_tag = reg["android_pins"]["llama.cpp"]
    ll_pin = reg["llama.cpp"][ll_tag]
    twin = next((t for t, e in reg["llama.cpp"].items() if t != ll_tag and e.get("so_files")
                 and e.get("llama_cli_sha256") == ll_pin["llama_cli_sha256"]), None)
    ll_saved = open(os.path.join(dev, "llama-cli")).read()
    ll_libs = sorted({lib for e in reg["llama.cpp"].values() if "llama_cli_sha256" in e
                      for lib in e.get("so_files", {})})

    def put_llama(tag, off=()):
        """The flat dir as a phone holding `tag`'s llama-cli and libs; a lib named in `off` holds other bytes."""
        e = reg["llama.cpp"][tag]
        with open(os.path.join(dev, "llama-cli"), "w") as fh:
            fh.write("sha256=" + e["llama_cli_sha256"])
        for lib, digest in e.get("so_files", {}).items():
            with open(os.path.join(dev, lib), "w") as fh:
                fh.write(("a stale " + lib) if lib in off else ("sha256=" + digest))

    def llama_cell(out, sitting):
        return subprocess.run([sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"), "--runtime",
                               "llama.cpp", "--model-id", "fake/gguf", "--file", gguf_model, "--task", "short-chat",
                               "--runs", "1", "--out", out],
                              env=dict(env, BENCH_SITTING="1") if sitting else env, capture_output=True, text=True)
    print(f"--- llama.cpp's flat build: launcher + libs (android_pins: {ll_tag}; the same launcher: {twin})")
    if ll_pin.get("so_files") and twin:
        put_llama(ll_tag)
        out_ll = os.path.join(tmp, "ll-sitting")
        p = llama_cell(out_ll, True)
        got = [(r["engineVersion"], r["engineArtifact"]) for _, r in records(out_ll, "llama.cpp_")]
        ok(p.returncode == 0 and "PIN MISMATCH" not in p.stdout and got == [(ll_tag, ll_pin["llama_cli_sha256"])],
           f"sitting: {ll_tag}'s llama-cli and its {len(ll_pin['so_files'])} libs in the flat dir stamp {ll_tag} "
           f"and pass the pin check (rc {p.returncode}, got {got}, {p.stdout.strip()[-160:]!r})")
        put_llama(twin)
        n_ll = len(open(engine_calls).read().splitlines()) if os.path.exists(engine_calls) else 0
        out_tw = os.path.join(tmp, "ll-sitting-twin")
        p = llama_cell(out_tw, True)
        n_ll_after = len(open(engine_calls).read().splitlines()) if os.path.exists(engine_calls) else 0
        ok(p.returncode == 5 and f"PIN MISMATCH before launch: llama-cli {twin} " in p.stdout
           and f"(expected {ll_tag} llama_cli_sha256 " in p.stdout and n_ll_after == n_ll
           and not records(out_tw, "llama.cpp_"),
           f"sitting: the same launcher with {twin}'s libs reads {twin} and stops with rc 5 before any launch, "
           f"no record (rc {p.returncode}, engine shells {n_ll_after - n_ll}, {p.stdout.strip()[-200:]!r})")
        put_llama(ll_tag, off=("libllama.so",))
        out_off = os.path.join(tmp, "ll-bare-off")
        p = llama_cell(out_off, False)
        got = [r["engineVersion"] for _, r in records(out_off, "llama.cpp_")]
        named = f"on-device {ll_tag} llama-cli with lib libllama.so"
        ok(p.returncode == 0 and len(got) == 1 and got[0].startswith("unknown (")
           and any(named + tail in got[0] for tail in ("; ", " unmatched in android/engine-pins.json)")),
           f"one lib off the pin ({ll_tag}'s libllama.so) stamps 'unknown' and names that lib alone for {ll_tag} "
           f"(got {got})")
    else:
        ok(False, f"android_pins.llama.cpp {ll_tag} has so_files and another pin shares its launcher "
                  f"(so_files {bool(ll_pin.get('so_files'))}, twin {twin})")
    with open(os.path.join(dev, "llama-cli"), "w") as fh:
        fh.write(ll_saved)
    for lib in ll_libs:
        if os.path.exists(os.path.join(dev, lib)):
            os.remove(os.path.join(dev, lib))


PARTS = {f.__name__: f for f in (check_side_builds, check_pinned_builds, check_caps_and_ort, check_captures, check_rounds,
                                 check_gate_and_endurance, check_comparison_gate_reference)}   # the longest first


def run_part(name, env):
    p = subprocess.run([sys.executable, os.path.abspath(__file__), name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    return p.returncode, p.stdout


def main(argv):
    if argv:
        for name in argv:
            PARTS[name]()
    else:
        check_gpu_accelerator_parser()
        check_hub_blob_sha()
        check_pair_witness_helpers()
        rc = subprocess.call([sys.executable, os.path.join(ROOT, "android", "bench", "test_longctx.py")])
        ok(rc == 0, "long-context device-free unit checks")
        # every part has a phone of its own, so they run side by side; modules are compiled once for all
        with tempfile.TemporaryDirectory(prefix="android-lane-compiled-") as compiled, \
                concurrent.futures.ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            env = {**os.environ, "PYTHONPYCACHEPREFIX": compiled}
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            for name, (rc, said) in zip(PARTS, pool.map(lambda part: run_part(part, env), PARTS)):
                print(f"=== {name}\n{said}", end="", flush=True)
                ok(rc == 0, f"{name} (alone: python3 android/bench/selftest.py {name})")
    if _fails:
        print(f"\n{len(_fails)} failure(s); temp dirs kept: {' '.join(_phones)}")
        return 1
    for tmp in _phones:
        shutil.rmtree(tmp)
    print("\nselftest OK" if not argv else "part OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
