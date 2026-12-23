"""The GPU memory of a GPU launch's engine process, read beside run_cell.py's VmRSS / VmHWM
sampler (methodology/android.md "GPU memory and VmRSS").

No single counter covers every phone, so the reads follow the GPU driver:

  - Mali (kbase) and PowerVR: `dumpsys gpu --gpumem`, line "Proc <engine pid> total". The driver
    reports each process's total through the kernel's gpu_mem_total tracepoint whenever it
    allocates, frees, imports or unimports; the imported dma-bufs are in it.
  - Adreno (KGSL): the driver reports a total for the whole phone only, and its per-process sysfs
    files are closed to the adb shell. OpenCL and Vulkan memory is mapped into the process when it is
    allocated, so the figure is the size of the kgsl-3d0 mappings in /proc/<engine pid>/smaps, plus the
    dma-bufs the process holds.

VmRSS / VmHWM hold part of it, and how much differs by driver:

  - Mali: the driver adds its own pages to VmRSS (RssFile): everything but the dma-bufs is in it.
  - Adreno: the pages the CPU has written: the Rss of the same kgsl-3d0 mappings.
  - PowerVR: none.

So memoryPeakGpuMB is never added to memoryPeakResidentMB; memoryGpuNotInResidentMB is.

A read costs a process start or two, and the total stays put while an engine decodes (Gemma 4 E2B on
LiteRT-LM's GPU path, read every 0.1 s on 2026-11-20: flat on the Galaxy S26, within 0.4 % on the
Pixel 8a). So a read is made only when the engine's VmSize has moved by STEP_KB since the last one
(every GPU allocation is mapped into the process) and once more on the first quiet tick after that.
Each read prints its start and end; the record keeps their number and total time
(conditions.gpuMemory).
BENCH_GPU_MEMORY=0 switches the reads off.
"""
import os

BACKENDS = ("gpu", "vulkan")
# a launch's figures: a record of each of its iterations keeps them, like the resident ones
METRICS = ("memoryPeakGpuMB", "memoryGpuNotInResidentMB")
STEP_KB = 4096
# the end of run_cell.sampler_shell's loop body, where the reads go in
LOOP_END = "sleep 0.5; done; "
MIB = 1024 * 1024

# Shell builtins on a quiet tick; no process is started.
TICK = (
    '[ -n "$gk" ] || { gv=0; gs=0; gi=0; gk=gpuservice; [ -e /sys/class/kgsl/kgsl-3d0 ] && gk=kgsl; }; '
    'gn=; gr=; { while read -r gx gy gz; do [ "$gx" = VmSize: ] && { gn=$gy; break; }; done '
    '</proc/$epid/status; } 2>/dev/null; '
    f'if [ -n "$gn" ]; then gd=$((gn-gv)); if [ ${{gd#-}} -ge {STEP_KB} ]; then gv=$gn; gs=1; gr=change; '
    'elif [ $gs = 1 ]; then gs=0; gr=settled; fi; fi; '
    'if [ -n "$gr" ]; then gi=$((gi+1)); g="GPUMEM $gi $gr"; echo "$g start $gk ${EPOCHREALTIME:--}"; '
    # Adreno: the phone's total as a check, then size and resident part of the process's mappings (kB)
    'if [ $gk = kgsl ]; then ga=; { read -r ga </sys/class/kgsl/kgsl/page_alloc; } 2>/dev/null; '
    'echo "$g phone ${ga:--}"; grep -F -A 6 kgsl-3d0 /proc/$epid/smaps 2>/dev/null | '
    'awk -v g="$g" \'$1=="Size:"{s+=$2} $1=="Rss:"{r+=$2} END{printf "%s mapped %.0f %.0f\\n",g,s,r}\'; '
    # the others: the GPU service's totals (bytes); -t 2: a service that hangs costs 2 s, not 10
    'else dumpsys -t 2 gpu --gpumem 2>&1 </dev/null | while read -r gw gx gy gz; do case "$gw $gx" in '
    '"Global total:") echo "$g phone $gy";; "Proc $epid") echo "$g proc $gz";; '
    '"Proc "*|"Memory snapshot"|" ") ;; *) echo "$g said $gw $gx $gy $gz";; esac; done; fi; '
    # once settled: the dma-bufs the process holds (each inode once) and which driver it is on
    'if [ $gr = settled ]; then cat /proc/$epid/fdinfo/* 2>/dev/null | awk -v g="$g" '
    '\'$1=="pos:"{i="fd" NR} $1=="ino:"{i=$2} $1=="size:"{s=$2} '
    '$1=="exp_name:"{if(!(i in n)){n[i]=1;t+=s}} END{printf "%s dmabuf %.0f\\n",g,t}\'; '
    '[ $gk = kgsl ] || echo "$g node $(grep -m 1 -o -E \'/dev/(mali|dri/renderD)\' /proc/$epid/maps 2>/dev/null)"; fi; '
    'echo "$g end ${EPOCHREALTIME:--}"; fi; ')

COUNTERS = {"gpuservice": "dumpsys-gpu-gpumem", "kgsl": "kgsl-mappings"}
BASIS = {
    "gpuservice": ("dumpsys gpu --gpumem, the line of the engine's process: the GPU driver's own total through the "
                   "gpu_mem_total tracepoint, imported dma-bufs included"),
    "kgsl": ("the size of the engine process's kgsl-3d0 mappings in /proc/<engine pid>/smaps (OpenCL and Vulkan "
             "memory is mapped when it is allocated), plus the dma-bufs it holds (fdinfo)"),
}
READS = (f"; read when the process's VmSize had moved by {STEP_KB} kB since the last read (looked at every 0.5 s) and "
         "once more on the next quiet look; memoryPeakGpuMB = the largest read, so a peak shorter than 0.5 s can be "
         "missed; memoryGpuNotInResidentMB = of the read the launch stayed at longest, the part VmRSS / VmHWM do not "
         "hold (Mali: the dma-bufs; Adreno: the mappings less their Rss; PowerVR: all of it); bytes / 2^20")

_state = {"on": False, "absent": None}


def start(backend):
    """Before a cell's launches: whether they are read (a GPU backend, BENCH_GPU_MEMORY not 0)."""
    _state.update(on=backend in BACKENDS, absent=None)
    if _state["on"] and os.environ.get("BENCH_GPU_MEMORY") == "0":
        _state["absent"] = "switched off (BENCH_GPU_MEMORY=0)"


def with_reads(shell):
    """run_cell.sampler_shell's string with the reads in its loop; any other launch's as it is."""
    if not _state["on"] or _state["absent"]:
        return shell
    if shell.count(LOOP_END) != 1:
        _state["absent"] = "the sampler's loop has another form than gpu_memory.py expects"
        return shell
    return shell.replace(LOOP_END, TICK + LOOP_END)


def reads(console):
    """The console's reads in order: {"kind", "by", "t0", "t1", "phone", "proc", "mapped", "rss", "dmabuf", "node",
    "said", "ticks"}, sizes in bytes; ticks = the sampler's VmRSS reads until the next one (how long the launch
    stayed there). Two launches' consoles in one (llama-bench) give both launches' reads."""
    out, current, engine_output = [], None, False
    for line in console.splitlines():
        word = line.split()
        if line.startswith(("===LAUNCH ", "===ENGINE_OUTPUT===")):
            current, engine_output = None, line.startswith("===ENGINE_OUTPUT===")
        elif engine_output:
            continue
        elif word[:1] == ["VmRSS:"] and current:
            current["ticks"] += 1
        elif word[:1] == ["GPUMEM"] and len(word) >= 4:
            key, values = word[3], word[4:]
            if key == "start" and len(values) == 2:
                current = {"kind": word[2], "by": values[0], "t0": number(values[1]), "ticks": 0, "said": []}
                out.append(current)
            elif current is None:
                continue
            elif key == "end":
                current["t1"] = number(values[0]) if values else None
            elif key in ("phone", "proc", "dmabuf") and values and number(values[0]) is not None:
                current[key] = current.get(key, 0) + int(number(values[0]))
            elif key == "mapped" and len(values) == 2:
                current["mapped"], current["rss"] = (int(v) * 1024 for v in values)
            elif key == "node" and values:
                current["node"] = values[0]
            elif key == "said":
                current["said"].append(" ".join(values))
    return out


def number(text):
    try:
        return float(text)
    except ValueError:
        return None


def summary(console):
    """-> (metrics, conditions.gpuMemory, provenance.gpuMemoryBasis or None) of one record's console."""
    if _state["absent"]:
        return {}, {"absent": _state["absent"]}, None
    found = reads(console)
    if not found:
        return {}, {"absent": "no read: the engine ended before the sampler's first look, or its process was not found"}, None
    by = found[0]["by"]
    cond = {"counter": COUNTERS.get(by, by),
            "reads": {kind: sum(r["kind"] == kind for r in found) for kind in ("change", "settled")}}
    if all(r.get("t0") and r.get("t1") for r in found):
        cond["readSeconds"] = round(sum(r["t1"] - r["t0"] for r in found), 2)
    pool = "mapped" if by == "kgsl" else "proc"
    seen = [r for r in found if r.get(pool)]
    if not seen:
        said = next((s for r in found for s in r["said"] if s), None)
        cond["absent"] = ("no kgsl-3d0 mapping read in the engine's smaps" if by == "kgsl"
                          else "dumpsys gpu --gpumem gave no total for the engine's process"
                          + (f" (it said: {said[:120]})" if said else ""))
        return {}, cond, None
    settled = [r for r in seen if r["kind"] == "settled"]
    steady = max(settled, key=lambda r: r["ticks"]) if settled else None
    # dma-bufs are in the GPU service's total already; the KGSL mappings do not hold them
    extra = steady.get("dmabuf", 0) if steady and by == "kgsl" else 0
    metrics = {"memoryPeakGpuMB": (max(r[pool] for r in seen) + extra) / MIB}
    if steady:
        total = steady[pool] + extra
        cond["steadyMB"] = round(total / MIB, 2)
        cond["dmabufMB"] = round(steady.get("dmabuf", 0) / MIB, 2)
        if steady.get("phone"):
            cond["wholePhoneMB"] = round(steady["phone"] / MIB, 2)
        inside = in_resident(by, steady)
        if inside is not None and 0 <= inside <= total:
            cond["inResidentMB"] = round(inside / MIB, 2)
            metrics["memoryGpuNotInResidentMB"] = (total - inside) / MIB
    return metrics, cond, BASIS.get(by, by) + READS


def in_resident(by, read):
    """The bytes of a settled read that VmRSS / VmHWM hold too; None on a driver this file has no measurement of."""
    if by == "kgsl":
        return read["rss"]
    return {"/dev/mali": read["proc"] - read.get("dmabuf", 0), "/dev/dri/renderD": 0}.get(read.get("node"))


def not_read(rec, backend, why):
    """A GPU launch's record from a runner without these reads: says so."""
    if backend in BACKENDS:
        rec["conditions"]["gpuMemory"] = {"absent": why}


def into_record(rec, console):
    """Adds the reads of a GPU launch's console to its record; a CPU or NPU record stays as it is."""
    if not _state["on"]:
        return
    metrics, cond, basis = summary(console)
    rec["metrics"].update(metrics)
    rec["conditions"]["gpuMemory"] = cond
    if basis:
        rec["provenance"]["gpuMemoryBasis"] = basis
