"""The Windows PC `./bench compare` runs on: what it is, what it is doing, and how the engines are treated on it.

windows/pc_state.ps1 reads the PC. Nothing here changes a setting. Two requests to Windows end with the comparison: the
PC does not go to sleep, and an engine's process is not slowed down to save power while its window is in the back.
"""
import contextlib
import ctypes
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import program_names

SCRIPT = Path(__file__).resolve().parents[1] / "windows" / "pc_state.ps1"
# The lines of windows/run_job.ps1's gate, and how long each start waits for them. What one start does not need, a later
# one may use, and what it takes too much, the next one lacks: 24 starts wait about six minutes at most. After its wait a
# start runs all the same, and the report does not count it.
QUIET_CPU_PERCENT = 25
QUIET_GPU_PERCENT = 10
QUIET_WAIT_SECONDS = 15
# What Windows calls some programs, and what a person calls them. None: Windows' own work, which nobody can close.
KNOWN_AS = {"vmmemWSL": "WSL", "vmmem": "a virtual machine", "MsMpEng": "the virus scanner", "System": None,
            "Memory Compression": None, "Registry": None}
# Windows writes the names of its power plans in its own language; these are the plans every Windows has.
PLANS = {"381b4222-f694-41f0-9685-ff5bb260df2e": "Balanced",
         "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": "High performance",
         "a1841308-3541-4fab-bc81-f71556f20b4a": "Power saver",
         "e9a42b02-d5df-448d-aa00-03f14749eb61": "Ultimate Performance"}
MODES = {"961cc777-2547-4f9d-8174-7d86181b8a7a": "Best power efficiency",
         "00000000-0000-0000-0000-000000000000": "Balanced",
         "3af9b8d9-7c97-431d-ad78-34a8bfea439f": "Better performance",
         "ded574b5-45a0-4f42-8737-46345c09c238": "Best performance"}
SAVING = ("Power saver", "Best power efficiency")


def powershell(what, timeout=90):
    """One read of pc_state.ps1 (facts, load), or {} when PowerShell does not run here or does not answer."""
    program = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        ran = subprocess.run([str(program), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                              str(SCRIPT), "-Read", what], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=timeout, encoding="utf-8", errors="replace")
        read = json.loads(ran.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}
    return read if isinstance(read, dict) else {}


def here():
    """Whether this is a Windows PC."""
    return sys.platform == "win32"


# ---------- what the PC is ----------

def driver(gpu):
    """The driver's version as its maker writes it: Windows calls NVIDIA's 591.74 32.0.15.9174."""
    version = gpu.get("driver") or "unknown"
    digits = version.replace(".", "")
    if "nvidia" in (gpu.get("name") or "").lower() and re.fullmatch(r"\d+(\.\d+){3}", version) and len(digits) >= 5:
        return f"{digits[-5:-2]}.{digits[-2:]}"
    return version


def real_gpus(facts):
    """The PC's GPUs without Windows' own stand-ins for one (Basic Display, Remote Display, Hyper-V)."""
    return [gpu for gpu in facts.get("gpus") or [] if gpu.get("name") and "microsoft" not in gpu["name"].lower()]


def power(facts):
    """(plan, mode) as Windows' English settings name them; None for one that was not read."""
    read = facts.get("power") or {}
    return PLANS.get(read.get("planId"), read.get("plan")), MODES.get(read.get("modeId"), read.get("modeId"))


def describe(facts):
    """The lines of the report that say what was measured on."""
    read = facts.get("power") or {}
    plan, mode = power(facts)
    memory = facts.get("memoryBytes")
    cores = f" ({facts['cores']} cores)" if facts.get("cores") else ""
    level = f", battery {read['batteryLevel']} %" if read.get("batteryLevel") is not None else ""
    return [f"PC: {facts.get('model') or 'unknown model'}",
            f"Windows: {facts.get('os') or 'unknown version'}",
            f"CPU: {facts.get('cpu') or 'unknown'}{cores}",
            "GPU: " + (", ".join(f"{gpu['name']} (driver {driver(gpu)})" for gpu in real_gpus(facts)) or "none found"),
            f"Memory: {f'{memory / 2**30:.0f} GB' if memory else 'unknown'}",
            f"Power: {read.get('source') or 'unknown'}{level}; plan: {plan or 'unknown'}; mode: {mode or 'unknown'}"]


def warnings(facts):
    """What of the PC's own settings makes its numbers low. They stay as they are: the person changes them."""
    found = []
    if (facts.get("power") or {}).get("source") == "battery":
        found.append("This PC runs on its battery, and Windows slows the processor and the GPU down on battery. "
                     "Plug it in and measure again.")
    saving = [name for name in power(facts) if name in SAVING]
    if saving:
        found.append(f"Windows is set to save power ({', '.join(saving)}). For the PC's full speed choose another "
                     "power mode in Settings > System > Power, then measure again.")
    return found


def device(facts):
    """The records' device block."""
    read = facts.get("power") or {}
    plan, mode = power(facts)
    states = {"battery": "discharging", "plugged in": "ac", "no battery": "none"}
    return {"systemName": "Windows", "systemVersion": facts.get("os"),
            "modelIdentifier": facts.get("model") or "Windows PC", "chip": facts.get("cpu"),
            "physicalCores": facts.get("cores"), "processorCount": facts.get("logicalProcessors"),
            "gpu": [gpu["name"] for gpu in real_gpus(facts)],
            "gpuDriver": [driver(gpu) for gpu in real_gpus(facts)],
            "physicalMemoryMB": (facts.get("memoryBytes") or 0) // 2**20,
            "batteryState": states.get(read.get("source"), "unknown"), "batteryLevel": read.get("batteryLevel"),
            "powerPlan": plan, "powerMode": mode}


class _Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (name, ctypes.c_uint64) for name in ("total", "available", "total_page", "available_page", "total_virtual",
                                             "available_virtual", "available_extended")]


def memory():
    """(this PC's memory, what is free of it), in bytes."""
    state = _Memory(length=ctypes.sizeof(_Memory))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
        raise OSError("Windows did not say how much memory this PC has")
    return state.total, state.available


# ---------- before and after a start ----------

class QuietGate:
    """Holds each start back until the PC is quiet: QUIET_WAIT_SECONDS a start, and what the starts before it left."""

    def __init__(self, read=powershell, seconds=QUIET_WAIT_SECONDS, sleep=time.sleep, clock=time.monotonic):
        self.read, self.seconds, self.left, self.sleep, self.clock = read, seconds, 0, sleep, clock
        self.beside, self.patience, self.in_vain = None, 0, False

    def for_an_order(self, beside, patience):
        """The next start may take `patience` seconds more on a quiet PC, until other programs take less than `beside` % of its processor:
        from there on the report may not say which engine is faster. A PC that did not get so quiet once is not waited for again."""
        self.beside, self.patience = beside, 0 if self.in_vain else patience

    def wait(self):
        """What the records keep of the PC right before the start; quiet is None when it could not be read."""
        told, asked = False, self.clock()
        self.left += self.seconds
        while True:
            began = self.clock()
            load = self.read("load")
            cpu, gpu = load.get("cpuPercent"), load.get("gpuPercent")
            quiet = None if cpu is None else cpu < QUIET_CPU_PERCENT and (gpu is None or gpu < QUIET_GPU_PERCENT)
            if quiet and self.patience and self.beside is not None and cpu >= self.beside:
                if self.clock() - asked < self.patience:
                    if told != "beside":
                        print(f"  waiting: other programs take {cpu:.1f} % of the processor{by_whom(load)}. From {self.beside:.1f} % on the report may "
                              f"not say which engine is faster. It waits {self.patience} seconds for less, then it measures all the same.",
                              flush=True)
                        told = "beside"
                    self.sleep(5)
                    continue
                self.in_vain = True
            if quiet is not False or self.left <= 0:
                if quiet is False:
                    print(f"  still busy ({busy_text(load)}): this start runs, and the report will not count it. "
                          "To begin again, press Ctrl-C and close programs first.", flush=True)
                programs = load.get("programs") or []      # the screen names each; a record names Windows' own programs only
                names = program_names.hide([(program["name"], program.get("percent")) for program in programs])
                return {"quiet": quiet, "cpuPercent": cpu, "gpuPercent": gpu,
                        "programs": [dict(program, name=name) for program, (name, _) in zip(programs, names)],
                        "at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
            if not told:
                print(f"  waiting: the PC is busy ({busy_text(load)})", flush=True)
                told = True
            self.sleep(5)
            self.left -= self.clock() - began

    def after(self):
        """What the GPU does once the engine has ended: a game or a video that began in between is still there. The read
        takes three seconds, and nothing of the engine is left by then."""
        gpu = self.read("load").get("gpuPercent")
        return {"quiet": None if gpu is None else gpu < QUIET_GPU_PERCENT, "gpuPercent": gpu}


def busy_text(load):
    text = f"processor {load.get('cpuPercent') or 0:.0f} %"
    if load.get("gpuPercent") is not None:
        text += f", GPU {load['gpuPercent']:.0f} %"
    return text + by_whom(load)


def by_whom(load):
    names = [KNOWN_AS.get(program["name"], program["name"]) for program in load.get("programs") or []]
    return f"; most by {', '.join(name or 'Windows itself' for name in dict.fromkeys(names))}" if names else ""


def cores(percent, facts):
    """A share of the PC's processor in cores, as the records of the other computers say it; None when either is not known."""
    threads = facts.get("logicalProcessors")
    return None if percent is None or not threads else round(percent / 100 * threads, 3)


# ---------- while an engine runs ----------

def processor_times(process=None):
    """(all processor time of the PC, what of it was used, what the process used) since each began, in 100 ns units, or
    None when Windows does not say. Without a process: this one."""
    if sys.platform != "win32":
        return None
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] * 5
    kernel.GetSystemTimes.argtypes = [ctypes.c_void_p] * 3
    idle, system, user, began, ended, own_system, own_user = (ctypes.c_uint64() for _ in range(7))
    handle = kernel.GetCurrentProcess() if process is None else int(process._handle)
    if not (kernel.GetSystemTimes(*map(ctypes.byref, (idle, system, user)))
            and kernel.GetProcessTimes(handle, *map(ctypes.byref, (began, ended, own_system, own_user)))):
        return None
    everything = system.value + user.value  # Windows counts the idle time as system time
    return everything, everything - idle.value, own_system.value + own_user.value


def others(first, last):
    """For the records: the share of the PC's processor that programs other than the engine took between two reads of
    processor_times, and whether that is quiet."""
    if first is None or last is None or last[0] <= first[0]:
        return {"quiet": None, "othersCpuPercent": None}
    everything, used, own = (new - old for new, old in zip(last, first))
    share = round(100 * max(used - own, 0) / everything, 1)
    return {"quiet": share < QUIET_CPU_PERCENT, "othersCpuPercent": share}


def busy(conditions):
    """Why a start is no measurement: in words what kept the PC busy before it, during its counted pass or after it. ""
    when the PC was quiet, None when nobody could tell."""
    before, during, after = (conditions.get(name) or {} for name in ("hostBefore", "hostDuring", "hostAfter"))
    found = []
    if before.get("quiet") is False:
        found.append(f"before it started ({busy_text(before)})")
    if during.get("quiet") is False:
        found.append(f"while it ran (other programs took {during['othersCpuPercent']:.0f} % of the processor)")
    if after.get("quiet") is False:
        found.append(f"when it had ended (GPU {after['gpuPercent']:.0f} %)")
    if found:
        return " and ".join(found)
    # a record from before hostDuring has the first read only; one that has it and could not read it is not known to be quiet
    return "" if (during if "hostDuring" in conditions else before).get("quiet") else None


class _Throttling(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("control", ctypes.c_uint32), ("state", ctypes.c_uint32)]


def full_speed(process):
    """Take Windows' power throttling off the engine's process, as run_job.ps1 does (High QoS): Windows gives a program
    whose window is not in front slower cores. -> "high", or what Windows answered."""
    if sys.platform != "win32":
        return "not Windows"
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    state = _Throttling(version=1, control=1, state=0)  # 1: PROCESS_POWER_THROTTLING_EXECUTION_SPEED
    if kernel.SetProcessInformation(int(process._handle), 4, ctypes.byref(state), ctypes.sizeof(state)):
        return "high"
    return f"not set (Windows error {ctypes.get_last_error()})"


@contextlib.contextmanager
def awake():
    """The PC does not go to sleep inside the block. The screen may still switch off."""
    if sys.platform != "win32":
        yield
        return
    continuous, system_required = 0x80000000, 0x1
    keep = ctypes.windll.kernel32.SetThreadExecutionState
    keep.argtypes = [ctypes.c_uint32]
    keep(continuous | system_required)
    try:
        yield
    finally:
        keep(continuous)
