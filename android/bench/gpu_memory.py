"""The GPU memory of a GPU launch's engine process, read beside run_cell.py's VmRSS / VmHWM
sampler (methodology/android.md "GPU memory and VmRSS"). On a lab phone android/ddp/ddp_cell.sh runs
the same text (TICK, its GPU_TICK).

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
  - any other driver: not measured, so the record has no memoryGpuNotInResidentMB.

So memoryPeakGpuMB is never added to memoryPeakResidentMB; memoryGpuNotInResidentMB is.

A read costs a process start or two, and the total stays put while an engine decodes (Gemma 4 E2B on
LiteRT-LM's GPU path, read every 0.1 s on 2026-11-20: flat on the Galaxy S26, within 0.4 % on the
Pixel 8a). So a read is made only when the engine's VmSize has moved by STEP_KB since the last one
("change") and once more on the first quiet look after that ("settled"), CHANGE_LIMIT and READ_LIMIT
at most. Each read prints its start and end; the record keeps how many were good, failed or were left
out at the limit, and their total time (conditions.gpuMemory).

A number needs a good settled read with no failed or left-out one after it in the launch; without
that the record has the reason in its place.

The reads are off unless BENCH_GPU_MEMORY=1: what they cost a launch's speed has not been measured.
"""
import os

BACKENDS = ("gpu", "vulkan")
# BENCH_GPU_MEMORY when it is not set: "1" reads, anything else does not
DEFAULT = "0"
# a launch's figures: a record of each of its iterations keeps them, like the resident ones
METRICS = ("memoryPeakGpuMB", "memoryGpuNotInResidentMB")
STEP_KB = 4096
# reads of one launch: made while VmSize moves, and in all (the rest are for the quiet looks)
CHANGE_LIMIT, READ_LIMIT = 30, 40
# the end of run_cell.sampler_shell's loop body, where the reads go in
LOOP_END = "sleep 0.5; done; "
MIB = 1024 * 1024

# Shell builtins on a quiet look; no process is started.
TICK = (
    '[ -n "$gk" ] || { gv=0; gs=0; gi=0; ge=; gk=gpuservice; [ -e /sys/class/kgsl/kgsl-3d0 ] && gk=kgsl; '
    'gq() { gn=; { while read -r gx gy gz; do [ "$gx" = VmSize: ] && { gn=$gy; break; }; done '
    '</proc/$epid/status; } 2>/dev/null; }; }; '
    f'gr=; gq; if [ -n "$gn" ]; then gd=$((gn-gv)); if [ ${{gd#-}} -ge {STEP_KB} ]; then gv=$gn; gs=1; gr=change; '
    'elif [ $gs = 1 ]; then gs=0; gr=settled; fi; fi; '
    # at the limit: a line for each read left out (memory given back is no reason for one)
    f'case $gr in change) gl={CHANGE_LIMIT};; *) gl={READ_LIMIT};; esac; if [ -n "$gr" ] && [ $gi -ge $gl ]; then '
    '[ $gr = change ] && [ $gd -lt 0 ] || echo "GPUMEM $gi $gr skipped"; gr=; fi; '
    'if [ -n "$gr" ]; then gi=$((gi+1)); g="GPUMEM $gi $gr"; echo "$g start $gk ${EPOCHREALTIME:--}"; '
    # Adreno: the phone's total as a check, then size and resident part of the process's mappings (kB)
    'if [ $gk = kgsl ]; then ga=; { read -r ga </sys/class/kgsl/kgsl/page_alloc; } 2>/dev/null; '
    'echo "$g phone ${ga:--}"; if { read -r gx </proc/$epid/smaps; } 2>/dev/null; then '
    'grep -F -A 6 kgsl-3d0 /proc/$epid/smaps 2>/dev/null | '
    'awk -v g="$g" \'$1=="Size:"{s+=$2} $1=="Rss:"{r+=$2} END{printf "%s mapped %.0f %.0f\\n",g,s,r}\'; '
    'else echo "$g said /proc/<pid>/smaps cannot be read"; fi; '
    # the others: the GPU service's totals (bytes); -t 2: a service that hangs costs 2 s, not 10
    'else dumpsys -t 2 gpu --gpumem 2>&1 </dev/null | while read -r gw gx gy gz; do case "$gw $gx" in '
    '"Global total:") echo "$g phone $gy";; "Proc $epid") echo "$g proc $gz";; '
    '"Proc "*|"Memory snapshot"|" ") ;; *) echo "$g said $gw $gx $gy $gz";; esac; done; fi; '
    # once settled: the dma-bufs the process holds (each inode once; no line when no fd could be read), the
    # device node it has mapped, and for a DRM node, which several drivers have, the driver's name
    'if [ $gr = settled ]; then cat /proc/$epid/fdinfo/* 2>/dev/null | awk -v g="$g" '
    '\'$1=="pos:"{i="fd" NR} $1=="ino:"{i=$2} $1=="size:"{s=$2} '
    '$1=="exp_name:"{if(!(i in n)){n[i]=1;t+=s}} END{if(NR)printf "%s dmabuf %.0f\\n",g,t}\'; '
    '[ $gk = kgsl ] || { gx=$(grep -m 1 -o -E \'/dev/(mali|dri/renderD)\' /proc/$epid/maps 2>/dev/null); '
    'case $gx in */renderD) [ -n "$ge" ] || ge=$(getprop ro.hardware.egl 2>/dev/null);; esac; echo "$g node $gx $ge"; }; fi; '
    # a read of a process that has just ended is no failed one
    'gq; [ -n "$gn" ] || echo "$g gone"; echo "$g end ${EPOCHREALTIME:--}"; fi; ')

COUNTERS = {"gpuservice": "dumpsys-gpu-gpumem", "kgsl": "kgsl-mappings"}
BASIS = {
    "gpuservice": ("dumpsys gpu --gpumem, the line of the engine's process: the GPU driver's own total through the "
                   "gpu_mem_total tracepoint, imported dma-bufs included"),
    "kgsl": ("the size of the engine process's kgsl-3d0 mappings in /proc/<engine pid>/smaps (OpenCL and Vulkan "
             "memory is mapped when it is allocated), plus the dma-bufs it holds (fdinfo)"),
}
READS = (f"; read when the process's VmSize had moved by {STEP_KB} kB since the last read (looked at every 0.5 s, "
         f"{CHANGE_LIMIT} reads at most) and once more on the next quiet look; memoryPeakGpuMB = the largest good read, so "
         "a peak shorter than 0.5 s, or one at a failed or left-out read, can be missed; memoryGpuNotInResidentMB = of the "
         "good quiet read the launch stayed at longest, the part VmRSS / VmHWM do not hold (Mali: the dma-bufs; Adreno: the "
         "mappings less their Rss; PowerVR: all of it); bytes / 2^20")

_state = {"on": False, "absent": None}


def wanted(backend):
    """Whether a launch on this backend is read: a GPU backend, and BENCH_GPU_MEMORY=1."""
    return backend in BACKENDS and os.environ.get("BENCH_GPU_MEMORY", DEFAULT) == "1"


def start(backend, read=None):
    """Before a cell's launches: whether they are read. read = the answer of the time they were planned, for records
    made later (android/ddp/record.py); None: now."""
    _state.update(on=backend in BACKENDS, absent=None)
    if _state["on"] and not (wanted(backend) if read is None else read):
        _state["absent"] = "switched off (BENCH_GPU_MEMORY=1 reads it)"


def with_reads(shell):
    """run_cell.sampler_shell's string with the reads in its loop; any other launch's as it is."""
    if not _state["on"] or _state["absent"]:
        return shell
    if shell.count(LOOP_END) != 1:
        _state["absent"] = "the sampler's loop has another form than gpu_memory.py expects"
        return shell
    return shell.replace(LOOP_END, TICK + LOOP_END)


def launches(console):
    """The console's reads in order, a list per launch (llama-bench: two launches in one console). A read:
    {"kind", "by", "t0", "t1", "phone", "proc", "mapped", "rss", "dmabuf", "node", "egl", "said", "gone", "ticks"},
    sizes in bytes, only what it printed; ticks = the sampler's VmRSS reads until the next one (how long the launch
    stayed there). A read left out at the limit: {"kind", "skipped", "ticks"}."""
    out, current, engine_output, headed = [[]], None, False, False
    for line in console.splitlines():
        word = line.split()
        if line.startswith("===LAUNCH "):
            if headed:
                out.append([])
            current, engine_output, headed = None, False, True
        elif line.startswith("===ENGINE_OUTPUT==="):
            current, engine_output = None, True
        elif engine_output:
            continue
        elif word[:1] == ["VmRSS:"] and current:
            current["ticks"] += 1
        elif word[:1] == ["GPUMEM"] and len(word) >= 4:
            key, values = word[3], word[4:]
            if key == "start" and len(values) == 2:
                current = {"kind": word[2], "by": values[0], "t0": number(values[1]), "ticks": 0, "said": []}
                out[-1].append(current)
            elif key == "skipped":
                current = {"kind": word[2], "skipped": True, "ticks": 0}
                out[-1].append(current)
            elif current is None:
                continue
            elif key == "end":
                current["t1"] = number(values[0]) if values else None
            elif key in ("phone", "proc", "dmabuf") and values and number(values[0]) is not None:
                current[key] = current.get(key, 0) + int(number(values[0]))
            elif key == "mapped" and len(values) == 2:
                current["mapped"], current["rss"] = (int(v) * 1024 for v in values)
            elif key == "node" and values and values[0].startswith("/"):
                current["node"], current["egl"] = values[0], " ".join(values[1:])
            elif key == "gone":
                current["gone"] = True
            elif key == "said":
                current["said"].append(" ".join(values))
    return out


def number(text):
    try:
        return float(text)
    except ValueError:
        return None


def found(read):
    """The GPU memory a read found, bytes (0: the counter answered and has none for the process); None: it failed, or
    it was left out."""
    if read.get("skipped"):
        return None
    if read["by"] == "kgsl":
        # the mappings do not hold the dma-bufs: a quiet read without them is half a read
        return None if read["kind"] == "settled" and "dmabuf" not in read else read.get("mapped")
    if "proc" in read:
        return read["proc"]
    return 0 if "phone" in read and not read["said"] else None


def no_number(launch):
    """Why one launch's reads give no number; None when they do."""
    if not launch:
        return "no read: the engine ended before the sampler's first look, or its process was not found"
    good = [r for r in launch if found(r) is not None]
    if len(good) == len(launch) and not any(found(r) for r in good):
        return ("the engine's process has no kgsl-3d0 mapping" if launch[0]["by"] == "kgsl"
                else "dumpsys gpu --gpumem gave no total for the engine's process")
    last = max((n for n, r in enumerate(launch) if r["kind"] == "settled" and found(r)), default=None)
    if last is not None and all(found(r) is not None for r in launch[last:]):
        return None
    left_out = sum(bool(r.get("skipped")) for r in launch)
    failed = len(launch) - len(good) - left_out
    said = next((s for r in launch if found(r) is None for s in r.get("said", ())), None)
    parts = [f"{len(good)} good"]
    if failed:
        parts.append(f"{failed} failed" + (f" ({said[:120]})" if said else ""))
    if left_out:
        parts.append(f"{left_out} left out at the limit of {CHANGE_LIMIT} while VmSize moves and {READ_LIMIT} in all")
    return (("no good read while the engine's memory stood still" if last is None
             else "no good read after the engine's memory had moved again") + ": " + ", ".join(parts))


def summary(console):
    """-> (metrics, conditions.gpuMemory, provenance.gpuMemoryBasis or None) of one record's console."""
    if _state["absent"]:
        return {}, {"absent": _state["absent"]}, None
    printed = launches(console)
    made = [r for launch in printed for r in launch if not r.get("skipped")]
    # a process that ended during a read has nothing to report: not a failed read
    kept = [[r for r in launch if not (r.get("gone") and not found(r))] for launch in printed]
    reads = [r for launch in kept for r in launch]
    cond = {}
    if made:
        by = made[0]["by"]
        good = [r for r in reads if found(r) is not None]
        left_out = sum(bool(r.get("skipped")) for r in reads)
        cond = {"counter": COUNTERS.get(by, by),
                "reads": {**{kind: sum(r["kind"] == kind for r in good) for kind in ("change", "settled")},
                          "failed": len(reads) - len(good) - left_out, "leftOut": left_out}}
        if all(r.get("t0") and r.get("t1") for r in made):
            cond["readSeconds"] = round(sum(r["t1"] - r["t0"] for r in made), 2)
    why = next((w for w in map(no_number, kept) if w), None)
    if why:
        return {}, {**cond, "absent": why}, None
    steady = max((r for r in good if r["kind"] == "settled" and found(r)), key=lambda r: r["ticks"])
    # dma-bufs are in the GPU service's total already; the KGSL mappings do not hold them
    extra = steady["dmabuf"] if by == "kgsl" else 0
    metrics = {"memoryPeakGpuMB": (max(found(r) for r in good) + extra) / MIB}
    total = found(steady) + extra
    cond["driver"] = name = driver(steady)
    cond["steadyMB"] = round(total / MIB, 2)
    if "dmabuf" in steady:
        cond["dmabufMB"] = round(steady["dmabuf"] / MIB, 2)
    if steady.get("phone"):
        cond["wholePhoneMB"] = round(steady["phone"] / MIB, 2)
    inside, why = in_resident(name, steady)
    if inside is not None and not 0 <= inside <= total:
        inside, why = None, "the process's dma-bufs are larger than its GPU total"
    if inside is None:
        cond["notInResidentAbsent"] = why
    else:
        cond["inResidentMB"] = round(inside / MIB, 2)
        metrics["memoryGpuNotInResidentMB"] = (total - inside) / MIB
    return metrics, cond, BASIS.get(by, by) + READS


def driver(read):
    """The GPU driver of a settled read. /dev/mali* is kbase's own node; a DRM render node is any driver's, so there
    the phone's ro.hardware.egl names it (powervr on the Pixel 11 Pro, devices/pixel-11-pro.md)."""
    if read["by"] == "kgsl":
        return "kgsl"
    node, egl = read.get("node"), read.get("egl", "")
    if node == "/dev/mali":
        return "mali"
    if node == "/dev/dri/renderD" and egl.lower() == "powervr":
        return "powervr"
    return f"not known ({node or 'no GPU device node mapped'}{f', ro.hardware.egl {egl}' if egl else ''})"


def in_resident(name, read):
    """-> (the bytes of a settled read that VmRSS / VmHWM hold too, None), or (None, why it is not known)."""
    if name == "kgsl":
        return read["rss"], None
    if name == "powervr":
        return 0, None
    if name != "mali":
        return None, "how much of it VmRSS holds has not been measured on this GPU driver"
    if "dmabuf" not in read:
        return None, "the process's dma-bufs could not be read"
    return read["proc"] - read["dmabuf"], None


def into_record(rec, console):
    """Adds the reads of a GPU launch's console to its record; a CPU or NPU record stays as it is."""
    if not _state["on"]:
        return
    metrics, cond, basis = summary(console)
    rec["metrics"].update(metrics)
    rec["conditions"]["gpuMemory"] = cond
    if basis:
        rec["provenance"]["gpuMemoryBasis"] = basis
