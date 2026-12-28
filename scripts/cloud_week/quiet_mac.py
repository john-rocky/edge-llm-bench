#!/usr/bin/env python3
"""Is this Mac quiet enough to time a model, and did it stay quiet while one ran?

    python3 scripts/cloud_week/quiet_mac.py    # what it reads now, over ten seconds, and what it would wait for

macOS keeps running totals of the processor time of every process and of the time each program kept the GPU busy. They
are read before and after a launch. During one, only the GPU's list is read, every ten seconds, because macOS forgets a
program that has ended (this_mac.GPU_LOOK). Whether a launch counts is decided by what other programs used, never by the speed it gave. Nothing here stops or slows another
program, and nothing needs an administrator.
"""
import ctypes
import os
import re
import subprocess
import sys
import time
from typing import NamedTuple, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import program_names  # noqa: E402

# Where the lines come from: load tests on an M4 Max (16 cores), December 2026. Of the launches with nothing beside them
# 7 % were off by more than 1 %. With other programs at up to half a core it was the same, at one to two cores 17 %, above
# two cores 30 %. Four busy cores took 2 to 4 % off the prompt speed, and a second GPU job took 70 % off decode.
RULES = {
    "start_cpu_cores": 0.5,     # start only while other programs use less than this many cores
    "start_gpu_percent": 2,     # ... and less than this share of the GPU's time
    "start_idle_seconds": 120,  # ... and nobody touched the keyboard or the mouse for this long
    "drop_cpu_cores": 0,        # throw a launch away above this many cores; 0 = one core in eight, at least one
    "drop_gpu_percent": 5,      # ... or above this share of the GPU's time
    "drop_swapped_mb": 100,     # ... or when macOS moved more than this from memory to the disk
    "strict": 0,                # 1 = never start beside a load that stays (wait)
}
WINDOW = 30         # seconds the load is averaged over before a start
STEP = 10           # seconds between two looks while waiting
MEMORY_WAIT = 900   # seconds a model waits for other programs to give memory back
TELL = 300          # seconds of waiting for other programs after which it says which ones they are, and since when
STEADY = 0.5        # cores: a load that kept within this for TELL seconds is a service that does not go away
MOST = 1 / 4        # ... beside which a run goes on up to this share of the processor's cores, never above it. A first estimate and no
                    # measured limit: in one night's runs on one Mac with 16 cores, whose records are not published, the runs of a
                    # launch nearly always agreed beside about 3 busy cores, and less often beside 7 to 9. The two groups were
                    # other models and tasks, and nothing between was tried
SLEPT = 5           # seconds the clock may run ahead of the time awake
HELPERS = ("MTLCompilerService",)  # macOS services that work for the program we time
TICKS = 100         # processor ticks a second
UNKNOWN = -1
REST = "programs that have ended and macOS itself"      # a script that starts hundreds of programs a second is in no list


class Reading(NamedTuple):
    awake: float                # seconds, stands still while the Mac sleeps
    clock: float                # seconds, does not
    ticks: tuple                # user, system, idle, nice of all cores together
    own: float                  # processor seconds of this program and everything it started, ended or not
    cpu: dict                   # pid -> (processor seconds, program)
    gpu: dict                   # client of the GPU -> (seconds, program); empty when macOS does not say
    swapped: int                # bytes written to the swap file since the start
    available: int              # bytes of memory a program could take now
    pressure: int               # 1 = normal
    heat: int                   # 0 = nominal
    mains: bool
    low_power: bool
    idle: float                 # seconds since the last key or mouse event
    backup: bool                # Time Machine runs


class Load(NamedTuple):
    seconds: float
    cores: float                # what other programs used, on average
    gpu_percent: Optional[float]
    swapped: int
    slept: float
    programs: list              # the largest users of the processor: (program, cores), and the part that no program in the list explains
    gpu_programs: list          # ... of the GPU: (program, percent)


# ---------------------------------------------------------------- what macOS prints
def process_table(text, own_pid):
    """({pid: (processor seconds, program)} of the other programs, the pids of this program's own tree), read from
    `ps -Axo pid=,ppid=,time=,comm=`."""
    found, parents = {}, {}
    for line in text.splitlines():
        fields = line.split(None, 3)
        if len(fields) < 4:
            continue
        *hours, minutes, seconds = fields[2].replace("-", ":").split(":")
        total = float(seconds) + 60 * int(minutes) + sum(int(h) * 3600 * 24 ** i for i, h in enumerate(reversed(hours)))
        found[int(fields[0])] = (total, fields[3].rsplit("/", 1)[-1])
        parents[int(fields[0])] = int(fields[1])
    own = {own_pid}
    while more := {pid for pid, parent in parents.items() if parent in own} - own:
        own |= more
    return {pid: value for pid, value in found.items() if pid not in own}, own


def gpu_table(text, own):
    """{client: (GPU seconds, program)} of `ioreg -r -c AGXDeviceUserClient -w0`, without the pids in `own`."""
    found = {}
    for block in text.split("+-o ")[1:]:
        client = re.search(r"\bid (0x[0-9a-f]+)", block)
        owner = re.search(r'"IOUserClientCreator" = "pid (\d+), ([^"]*)"', block)
        if client and owner and int(owner[1]) not in own:
            spent = sum(map(int, re.findall(r'"accumulatedGPUTime"=(\d+)', block)))
            found[client[1]] = (spent / 1e9, owner[2])
    return found


def memory_table(text):
    """(bytes a program could take now, bytes swapped out since the start) of `vm_stat`."""
    size = int(re.search(r"page size of (\d+) bytes", text)[1])
    pages = {name: int(count) for name, count in re.findall(r'^"?([^":]+)"?:\s+(\d+)\.', text, re.M)}
    return (size * sum(pages[f"Pages {name}"] for name in ("free", "inactive", "speculative", "purgeable")),
            size * pages["Swapouts"])


# ---------------------------------------------------------------- the Mac
class Mac:
    """Reads this Mac. The tests hand in another object with the same methods."""

    def __init__(self):
        self.library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        self.library.mach_host_self.restype = ctypes.c_uint32
        self.host = self.library.mach_host_self()
        self.cores = os.cpu_count() or 1
        base = (ctypes.c_uint32 * 2)()
        self.library.mach_timebase_info(base)
        self.unit = base[0] / base[1] / 1e9  # seconds of one step of the kernel's clock

    sleep = staticmethod(time.sleep)

    @staticmethod
    def clock():
        return time.time()

    @staticmethod
    def say(*command, deadline=None):
        """What a command prints; "" when it cannot run or fails, so one missing signal never ends a night."""
        try:
            timeout = 30 if deadline is None else min(30, deadline - time.monotonic())
            if timeout <= 0:
                return ""
            return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout,
                                  env={**os.environ, "LC_ALL": "C"}).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def number(self, pattern, *command, default=UNKNOWN):
        found = re.search(pattern, self.say(*command))
        return int(found[1]) if found else default

    def ticks(self):
        values, count = (ctypes.c_uint32 * 4)(), ctypes.c_uint32(4)
        if self.library.host_statistics(ctypes.c_uint32(self.host), 3, values, ctypes.byref(count)):
            raise OSError("macOS does not say how busy the processor is")
        return tuple(values)

    def used(self, pid):
        """Processor seconds of a process of this user and of the children it has waited for. `ps` leaves those out, and an
        engine that has ended is one of them."""
        values = (ctypes.c_uint64 * 40)()  # struct rusage_info_v1, whose first two fields are a uuid
        if self.library.proc_pid_rusage(pid, 1, ctypes.byref(values)):
            return 0.0
        return (values[2] + values[3] + values[12] + values[13]) * self.unit

    def memory(self):
        return memory_table(self.say("vm_stat"))

    def gpu(self):
        """The GPU time of every other program that runs now. macOS forgets it when the program ends."""
        own = process_table(self.say("ps", "-Axo", "pid=,ppid=,time=,comm="), os.getpid())[1]
        return gpu_table(self.say("ioreg", "-r", "-c", "AGXDeviceUserClient", "-w0"), own)

    def read(self):
        available, swapped = self.memory()
        power = self.say("pmset", "-g", "batt")
        processes, own = process_table(self.say("ps", "-Axo", "pid=,ppid=,time=,comm="), os.getpid())
        return Reading(
            awake=time.monotonic(), clock=time.time(), ticks=self.ticks(),
            own=sum(map(self.used, own)), cpu=processes,
            gpu=gpu_table(self.say("ioreg", "-r", "-c", "AGXDeviceUserClient", "-w0"), own),
            swapped=swapped, available=available,
            pressure=self.number(r"(\d+)", "sysctl", "-n", "kern.memorystatus_vm_pressure_level", default=1),
            heat=self.number(r"level (\d+)", "notifyutil", "-g", "com.apple.system.thermalpressurelevel", default=0),
            mains="Battery Power" not in power.split("\n")[0],
            low_power=self.number(r"lowpowermode\s+(\d+)", "pmset", "-g", default=0) == 1,
            idle=self.number(r'"HIDIdleTime" = (\d+)', "ioreg", "-c", "IOHIDSystem", "-r", "-d", "1", "-w0",
                             default=10 ** 15) / 1e9,
            backup=self.number(r"Running = (\d+)", "tmutil", "status", default=0) == 1)


# ---------------------------------------------------------------- the decisions
def spent(before, after):
    """[(program, seconds)] of the running totals between two readings, largest first."""
    found = {}
    for key, (total, name) in after.items():
        old = before.get(key, (0.0, name))
        used = total - (old[0] if old[1] == name else 0.0)
        if used > 0:
            found[name] = found.get(name, 0.0) + used
    return sorted(found.items(), key=lambda item: -item[1])


def load(before, after):
    """What other programs used between two readings."""
    seconds = max(after.awake - before.awake, 0.001)
    user, system, _, nice = ((new - old) % 2 ** 32 for old, new in zip(before.ticks, after.ticks))
    programs = spent(before.cpu, after.cpu)
    helpers = sum(used for name, used in programs if name in HELPERS)
    others = (user + system + nice) / TICKS - (after.own - before.own) - helpers
    listed = [(name, used / seconds) for name, used in programs if name not in HELPERS]
    rest = others / seconds - sum(used for _, used in listed)
    known = bool(after.gpu)
    gpu = spent(before.gpu, after.gpu) if known else []
    return Load(seconds=seconds, cores=max(others, 0.0) / seconds,
                gpu_percent=100 * sum(used for _, used in gpu) / seconds if known else None,
                swapped=max(after.swapped - before.swapped, 0),
                slept=max((after.clock - before.clock) - (after.awake - before.awake), 0.0),
                programs=listed[:3] + [(REST, rest)] * (rest >= STEADY),
                gpu_programs=[(name, 100 * used / seconds) for name, used in gpu][:3])


def rules(settings, cores):
    """RULES with the user's own numbers in them."""
    unknown = sorted(set(settings) - set(RULES))
    if unknown:
        raise ValueError(f"the quiet rules have no {', '.join(unknown)}; there are {', '.join(RULES)}")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in settings.values()):
        raise ValueError("the quiet rules are numbers from 0 up")
    out = {**RULES, **settings}
    out["drop_cpu_cores"] = out["drop_cpu_cores"] or max(1.0, cores / 8)
    out["beside_cores"] = 0.0       # what the programs use that this run goes on beside: both lines above count from there (wait)
    out["most_cores"] = cores * MOST
    return out


def names(programs, unit, named=True):
    if os.environ.get("CI"):        # others may read that log
        programs = [(name if name == REST else program_names.mask([(name, used)])[0][0], used) for name, used in programs]
    shown = [f"{name} {used:.1f}{unit}" for name, used in programs if used >= 0.05 and named]
    return f" ({', '.join(shown)})" if shown else ""


def start_line(limits):
    """Below so many cores of other programs a launch starts."""
    return max(limits["start_cpu_cores"], limits["beside_cores"] and min(limits["beside_cores"] + STEADY, limits["most_cores"]))


def not_yet(seen, now, limits, need=0, named=True):
    """Why a launch does not start now: a list of reasons, empty when the Mac is quiet. The results are written without the
    names of the owner's programs (named=False); the log has them."""
    out = []
    if seen.cores > start_line(limits):
        out.append(f"other programs use {seen.cores:.1f} processor cores{names(seen.programs, '', named)}")
    if seen.gpu_percent is not None and seen.gpu_percent > limits["start_gpu_percent"]:
        out.append(f"other programs use {seen.gpu_percent:.0f} % of the GPU{names(seen.gpu_programs, ' %', named)}")
    if now.idle < limits["start_idle_seconds"]:
        out.append("somebody uses the keyboard or the mouse")
    if now.heat > 0:
        out.append("the Mac is hot")
    if not now.mains:
        out.append("the Mac runs on its battery")
    if now.low_power:
        out.append("Low Power Mode is on")
    if now.backup:
        out.append("Time Machine makes a backup")
    return out + short_of_memory(now, need)


def short_of_memory(now, need):
    if now.available < need:
        return [f"{now.available / 1e9:.1f} GB of memory are free and this model needs {need / 1e9:.1f} GB"]
    return ["memory is short"] if now.pressure > 1 else []


def disturbed(before, after, limits, named=True):
    """Why a launch between two readings does not count: a list of reasons, empty when it does."""
    seen = load(before, after)
    out = []
    if seen.cores > limits["drop_cpu_cores"] + limits["beside_cores"]:
        out.append(f"other programs used {seen.cores:.1f} processor cores{names(seen.programs, '', named)}")
    if seen.gpu_percent is not None and seen.gpu_percent > limits["drop_gpu_percent"]:
        out.append(f"other programs used {seen.gpu_percent:.0f} % of the GPU{names(seen.gpu_programs, ' %', named)}")
    if seen.swapped > 1e6 * limits["drop_swapped_mb"]:
        out.append(f"macOS moved {seen.swapped / 1e6:.0f} MB of memory to the disk")
    if seen.slept > SLEPT:
        out.append(f"the Mac slept for {seen.slept:.0f} s")
    if before.mains and not after.mains:
        out.append("the power cable was pulled")
    if after.low_power and not before.low_power:
        out.append("Low Power Mode went on")
    return out


class TimeUp(Exception):
    """The Mac was not quiet before the time the settings allow."""


class OnBattery(TimeUp):
    """A Mac without its power cable is not kept awake and not measured: the night ends."""


class NoMemory(Exception):
    """Other programs keep the memory this model needs."""


def wait(mac, limits, rest, need, until, say=print, tell=lambda text, goes_on: None):
    """Rest, then wait until the Mac is quiet. -> (the reading a launch starts from, the load before it). Raises TimeUp
    at the clock time `until`, OnBattery without the power cable, and NoMemory after MEMORY_WAIT seconds in which memory
    was all that was missing.

    After TELL seconds of other programs it says which ones, and since when, on the screen and with `tell`. When their processor
    load kept within STEADY for so long, it does not go away: the launch starts beside it, and so do the next ones, unless
    the rules are strict or it is more than MOST. A second program on the GPU is always waited for."""
    if mac.clock() + rest >= until:
        raise TimeUp("the hours of the settings are over")
    readings = [mac.read()]
    mac.sleep(rest)
    told, short, looks, warned = None, 0, [], False
    while True:
        readings.append(mac.read())
        now = readings[-1]
        while len(readings) > 2 and now.awake - readings[1].awake >= WINDOW:
            readings.pop(0)
        seen = load(readings[0], now)
        # a part of the load that went takes its share of both lines with it
        limits["beside_cores"] = min(limits["beside_cores"], round(seen.cores, 2)) if seen.cores > limits["start_cpu_cores"] else 0.0
        why = not_yet(seen, now, limits, need, named=False)
        others = [words for words in why if words.startswith("other programs")]
        looks = looks + [(now.awake, now.clock, seen.cores)] if others else []
        since = f", since {time.strftime('%H:%M', time.localtime(looks[0][1]))}" if looks else ""
        if not now.mains:
            raise OnBattery("this Mac runs on its battery")
        if now.clock >= until:
            raise TimeUp("the hours of the settings are over" + (f"; {'; '.join(why)}{since}" if why else ""))
        if not why:
            return now, seen
        if looks and now.awake - looks[0][0] >= TELL:
            lately = [cores for awake, _, cores in looks if awake >= now.awake - TELL]
            steady = why == others and len(why) == 1 and min(lately) > start_line(limits) and max(lately) - min(lately) <= STEADY
            much = steady and max(lately) > limits["most_cores"]
            goes_on = steady and not much and not limits["strict"]
            if goes_on or not warned:
                words = "; ".join(w for w in not_yet(seen, now, limits, need) if w.startswith("other programs")) + since
                words = words[0].upper() + words[1:] + (
                    ". That load is steady, so the run goes on beside it, and every number says so." if goes_on else
                    (". That is too much to measure beside, so the run" if much else ". The run")
                    + " waits until they are done" + ("." if until == float("inf") else
                    f", until {time.strftime('%H:%M', time.localtime(until))} at the latest."))
                say(words)
                tell(words, goes_on)
                warned = True
            if goes_on:
                limits["beside_cores"] = round(seen.cores, 2)
                return now, seen
        kinds = re.sub(r"[\d.]+", "", " ".join(why))  # the numbers change at every look
        if kinds != told:
            say(f"Waiting: {'; '.join(not_yet(seen, now, limits, need))}.")
            told = kinds
        short = short + STEP if why == short_of_memory(now, need) else 0
        if short >= MEMORY_WAIT:
            raise NoMemory(why[0])
        mac.sleep(STEP)


def record(seen, now):
    """One look at the Mac as the run's folder keeps it: how much other programs used, not which programs the owner runs."""
    return {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now.clock)), "seconds": round(seen.seconds, 1),
            "other_programs_cores": round(seen.cores, 2),
            "other_programs_gpu_percent": None if seen.gpu_percent is None else round(seen.gpu_percent, 1),
            "swapped_mb": round(seen.swapped / 1e6, 1), "available_gb": round(now.available / 1e9, 1), "heat": now.heat,
            "mains": now.mains, "low_power": now.low_power, "idle_seconds": round(now.idle)}


def main():
    if sys.platform != "darwin":
        print("This reads a Mac.", file=sys.stderr)
        return 2
    mac = Mac()
    limits = rules({}, mac.cores)
    before = mac.read()
    mac.sleep(10)
    now = mac.read()
    seen = load(before, now)
    for key, value in record(seen, now).items():
        print(f"{key}: {value}")
    why = not_yet(seen, now, limits)
    print("Quiet: a launch would start now." if not why else f"Not quiet: {'; '.join(why)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
