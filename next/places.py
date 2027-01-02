"""The local end of a launch."""
import bisect, ctypes as c
import getpass, hashlib, itertools, json, os, platform, re, signal, socket
import statistics, subprocess, sys, tempfile, threading, time
from collections import namedtuple
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from pathlib import Path, PurePosixPath

if __package__:
    from .read_lists import layers
else:
    from read_lists import layers

# pieces = (length, time) of each piece of standard output as it came, on the clock of started and ended. gpu_others = gpu_share() around the program.
# clock_limit = the first and the lowest one while the program ran, of the cores that it could use. ran_on = (the cores that a phone let it use all the time, all its cores)
Done = namedtuple("Done", "exit out err started pieces ended killed peak_mb gpu_others samples cores note windows clock_limit busy ran_on clock_mhz cards",
                  defaults=[None, (), None, None, None, None, None, None, (), ()])
MIB = 1024 ** 2

def text(path):
    with suppress(OSError, UnicodeError):
        return Path(path).read_text(encoding="utf-8").strip()
    return ""

def ask(*command):
    with suppress(OSError, subprocess.SubprocessError):
        return subprocess.check_output(command, stderr=subprocess.DEVNULL, timeout=3,
                                       encoding="utf-8", errors="replace").strip()
    return ""

def cpu_times():
    if os.name == "nt":
        idle, kernel, user = (c.c_uint64() for _ in range(3))
        if c.windll.kernel32.GetSystemTimes(c.byref(idle), c.byref(kernel), c.byref(user)):
            return idle.value, kernel.value + user.value
    elif platform.system() == "Darwin":
        lib = c.CDLL(None)
        ticks = (c.c_uint * 4)()
        if lib.host_statistics(lib.mach_host_self(), 3, ticks, c.byref(c.c_uint(4))) == 0:
            return ticks[2], sum(ticks)
    else:
        fields = text("/proc/stat").split()[:9]
        if fields and fields[0] == "cpu" and len(fields) >= 5:
            return sum(map(int, fields[4:6])), sum(map(int, fields[1:]))

def busy():
    # A one-minute average still includes the previous launch. Two seconds also show a program that works and rests in turns.
    before = cpu_times()
    if before:
        start, own = time.monotonic(), time.process_time()
        time.sleep(2)
        after = cpu_times()
        if after and after[1] > before[1]:
            load = 1 - (after[0] - before[0]) / (after[1] - before[1])
            if os.cpu_count():
                load -= (time.process_time() - own) / (time.monotonic() - start) / os.cpu_count()
            return round(max(0, load), 3)

def gpu_users():
    """A look at who uses this computer's GPU: when, and {a program's session: the seconds that it has used so far}. Empty where the system does not say.
    A program that has ended is left out, though the system may have it a moment longer: the one that is measured starts after the first look and
    has ended before the second. On Windows it is a look at every graphics card."""
    if os.name == "nt": return card_users()
    used, table = {}, ask("ioreg", "-r", "-c", "AGXDeviceUserClient", "-w0")
    for block in table.split("+-o ")[1:] if "accumulatedGPUTime" in table else ():
        session, owner = re.search(r"\bid (0x[0-9a-f]+)", block), re.search(r'"IOUserClientCreator" = "pid (\d+)', block)
        if session and owner and running(int(owner[1])):
            used[session[1]] = sum(map(int, re.findall(r'"accumulatedGPUTime"=(\d+)', block))) / 1e9
    return time.monotonic(), used

class Counter(c.Structure):
    """One line of a table of Windows' counters (PDH_RAW_COUNTER_ITEM_W)."""
    _fields_ = [("name", c.c_wchar_p), ("status", c.c_uint32), ("time", c.c_uint32 * 2), ("first", c.c_int64), ("second", c.c_int64), ("many", c.c_uint32)]

def counters(path):
    """When, and {a name: its number} of one of Windows' counters, as the counter holds it. Empty where Windows does not answer."""
    pdh, query, counter, size, count, found = c.windll.pdh, c.c_void_p(), c.c_void_p(), c.c_uint32(), c.c_uint32(), {}
    at = time.monotonic()
    if not pdh.PdhOpenQueryW(None, None, c.byref(query)):
        if not (pdh.PdhAddEnglishCounterW(query, path, None, c.byref(counter)) or pdh.PdhCollectQueryData(query)):
            pdh.PdhGetRawCounterArrayW(counter, c.byref(size), c.byref(count), None)        # how much room the table needs
            table = c.create_string_buffer(size.value)
            if not pdh.PdhGetRawCounterArrayW(counter, c.byref(size), c.byref(count), table):
                found = {line.name: line.first for line in c.cast(table, c.POINTER(Counter))[:count.value]}
                at = time.monotonic()
        pdh.PdhCloseQuery(query)
    return at, found

def card_engines():
    """When, and {an engine of a graphics card of a Windows computer and the program on it: the seconds that it has used so far}."""
    at, used = counters(r"\GPU Engine(*)\Running Time")
    return at, {name: ticks / 1e7 for name, ticks in used.items()}

def card_users():
    """The same look on a Windows computer, at every graphics card and every program that runs."""
    at, used = card_engines()
    there = {pid: running(int(pid)) for pid in {name.split("_")[1] for name in used}}
    return at, {name: seconds for name, seconds in used.items() if there[name.split("_")[1]]}

def card_mark(name):
    """The mark that Windows gives a graphics card until it starts again (a LUID), from the name of a counter."""
    return "_".join(name.lower().partition("luid_")[2].split("_")[:2])

def cards():
    """The graphics cards that a Windows computer has now: {its mark: (its name, the MiB of memory of its own or None)}. The registry can also hold
    cards that are gone. A mark with two names has none. The renderer that Microsoft makes in software is listed with no memory."""
    import winreg
    there, found = {card_mark(name) for name in counters(r"\GPU Adapter Memory(*)\Dedicated Usage")[1]}, {}
    with suppress(OSError), winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\DirectX") as home:
        for n in range(winreg.QueryInfoKey(home)[0]):
            with suppress(OSError, TypeError, ValueError), winreg.OpenKey(home, winreg.EnumKey(home, n)) as card:
                told = {winreg.EnumValue(card, k)[0]: winreg.EnumValue(card, k)[1] for k in range(winreg.QueryInfoKey(card)[1])}
                luid, name, memory = told.get("AdapterLuid"), str(told.get("Description") or ""), told.get("DedicatedVideoMemory")
                if type(luid) is not int: continue
                mark = f"0x{luid >> 32:08x}_0x{luid & 0xffffffff:08x}"
                if mark not in there: continue
                one = name, 0 if told.get("VendorId") == 0x1414 else memory // MIB if type(memory) is int else None
                found[mark] = one if found.get(mark, one) == one else ("", None)
    return found

@contextmanager
def cards_at_work(used):
    """Look again and again at the graphics cards that a program and what it starts use on a Windows computer. Its last quarter of a second can be
    missing: Windows forgets a program that has ended. Gives {an engine of a card and the program on it: its seconds}, nothing after a look that failed."""
    seen, stop = {}, threading.Event()
    def sample():
        try:
            while not stop.wait(.25):       # one look takes 1 or 2 milliseconds
                own, (_, now) = used.programs(), card_engines()
                now = now or card_engines()[1]          # the seconds only grow, so nothing is lost when the next look sees them
                if not now: raise OSError("Windows did not answer twice.")         # its own programs always use a card
                seen.update((name, seconds) for name, seconds in now.items() if int(name.split("_")[1]) in own)
        except Exception as error:
            seen.clear()
            print(f"Could not look at the graphics cards. {error}", file=sys.stderr, flush=True)
    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try: yield seen
    finally:
        stop.set()
        thread.join()

def most_used(rows):
    return sorted(rows, key=lambda row: (-row["seconds"], -(row["memory_mb"] or 0), row["mark"]))

def by_card(seen, known):
    """[{a graphics card's mark, its name, its own memory, the seconds that its engines worked for the program}], the one that it used most first."""
    seconds = dict.fromkeys(known, 0)
    for name, used in seen.items():
        seconds[card_mark(name)] = seconds.get(card_mark(name), 0) + used
    return most_used(dict(mark=mark, name=known.get(mark, ("", None))[0], memory_mb=known.get(mark, ("", None))[1], seconds=round(used, 2)) for mark, used in seconds.items())

def add_cards(*launches):
    """by_card() of two programs that make one launch."""
    found = {}
    for row in sum(map(list, launches), []):
        one = found.setdefault(row["mark"], dict(row, seconds=0))
        one["seconds"] = round(one["seconds"] + row["seconds"], 2)
    return most_used(found.values())

def not_one_card(rows):
    """Why this launch cannot count, from by_card(), or None: one card did the work, and no other card has more memory of its own."""
    total = sum(row["seconds"] for row in rows)
    if total < .1 or not rows[0]["name"]: return "Windows did not show which graphics card the program used."
    if rows[0]["seconds"] < .95 * total:
        return "The program used more than one graphics card: " + ", ".join(f"{row['name'] or 'one without a name'} {row['seconds']:g} s" for row in rows if row["seconds"]) + "."
    for row in rows:
        if row["memory_mb"] is None: return f"Windows did not say how much memory {row['name'] or 'one of its graphics cards'} has of its own."
    if not rows[0]["memory_mb"]: return f"The program used {rows[0]['name']}, which has no memory of its own."
    largest = max(rows, key=lambda row: row["memory_mb"])
    if largest["memory_mb"] > rows[0]["memory_mb"]: return f"The program used {rows[0]['name']}, not {largest['name']}."

def card_memory():
    """Return the largest memory usage in MiB across NVIDIA cards, or zero if unavailable."""
    held = ask(os.path.join(os.environ.get("SystemRoot", ""), "System32", "nvidia-smi.exe"), "--query-gpu=memory.used", "--format=csv,noheader,nounits")
    return max(map(int, re.findall(r"^\d+$", held, re.M)), default=0)

def gpu_share(first, last):
    """The percent of the time between two looks in which others used the GPU; None where one of them saw nothing. It is the least it can have been:
    what a program used that ended in between is gone with it, and of the engines of a card, which work side by side, only the busiest counts."""
    seconds, engines = last[0] - first[0], {}
    for session, used in last[1].items():
        engine = session.partition("_luid_")[2]     # of a card of Windows; a Mac's GPU is one
        engines[engine] = engines.get(engine, 0) + max(0, used - first[1].get(session, 0))
    if first[1] and engines and seconds > 0:
        return min(100, round(100 * max(engines.values()) / seconds, 2))

def memory(free=False):
    if os.name == "nt":
        status = (c.c_uint64 * 8)(64)
        if c.windll.kernel32.GlobalMemoryStatusEx(status):
            return status[2 if free else 1] // MIB
    elif platform.system() == "Darwin":
        if not free:
            size = ask("sysctl", "-n", "hw.memsize")
            if size.isdigit():
                return int(size) // MIB
        else:
            match = re.search(r"page size of (\d+) bytes.*?Pages free:\s*(\d+)", ask("vm_stat"), re.S)
            if match:
                return int(match[1]) * int(match[2]) // MIB
    else:
        field = "MemAvailable" if free else "MemTotal"
        match = re.search(field + r":\s*(\d+) kB", text("/proc/meminfo"))
        if match:
            return int(match[1]) // 1024

def clock_limit(files):
    """Return the lowest ratio of allowed to maximum CPU frequency across core groups, rounded down to a whole percent, or None if unavailable.
    Some systems allow only the highest listed frequency by name while the boost is on, and the cores go above it on their own."""
    shares = []
    for key in files:
        most = files.get(key.replace("scaling", "cpuinfo"), "")
        if not key.endswith("scaling_max_freq") or not files[key].isdigit() or not most.strip("0").isdigit(): continue
        listed = [int(f) for f in files.get(key.replace("max_freq", "available_frequencies"), "").split() if f.strip("0").isdigit()]
        most = min([int(most), *([max(listed)] if listed and files.get("boost") == "1" else [])])
        shares.append(min(100, 100 * int(files[key]) // most))
    return min(shares) / 100 if shares else None

def power(state):
    if os.name == "nt":
        status = (c.c_ubyte * 12)()
        if c.windll.kernel32.GetSystemPowerStatus(status):
            if status[0] in (0, 1):
                state["on_power"] = bool(status[0])
            if status[2] <= 100:
                state["battery"] = status[2]
    elif platform.system() == "Darwin":
        source = ask("pmset", "-g", "batt")
        if "AC Power" in source or "Battery Power" in source:
            state["on_power"] = "AC Power" in source
        match = re.search(r"(\d+)%", source)
        if match:
            state["battery"] = int(match[1])
        therm = ask("pmset", "-g", "therm")
        if re.search(r"Thermal_Level\s*=\s*[1-9]", therm):
            state["warm"] = "The system reports a thermal warning."
        limits = [int(value) / 100 for value in re.findall(r"CPU_(?:Speed|Scheduler)_Limit\s*=\s*(\d+)", therm)]
        if limits:
            state["clock_limit"] = min(limits)
    else:
        groups = Path("/sys/devices/system/cpu/cpufreq")
        state["clock_limit"] = clock_limit({"boost": text(groups / "boost"), **{p.name + "/" + f: text(p / f) for p in groups.glob("policy*")
                                            for f in ("scaling_max_freq", "cpuinfo_max_freq", "scaling_available_frequencies")}})
        sources, battery = [], ""
        for path in Path("/sys/class/power_supply").glob("*"):
            kind = text(path / "type")
            if kind == "Battery":
                battery = text(path / "status")
                level = text(path / "capacity")
                if level.isdigit():
                    state["battery"] = int(level)
            elif kind in ("Mains", "USB", "USB_C"):
                online = text(path / "online")
                if online in ("0", "1"):
                    sources.append(online == "1")
        if sources:
            state["on_power"] = any(sources)
        elif battery in ("Charging", "Discharging"):
            state["on_power"] = battery == "Charging"

def stop(process):
    if os.name == "nt":
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.poll() is None:
        process.kill()
    process.wait()


def share():
    """How many cores' time a container or a service gives this program: the least of the limits on its group and on those above it. None: all."""
    found = []
    for _, kinds, name in (line.split(":", 2) for line in text("/proc/self/cgroup").splitlines()):
        if kinds and "cpu" not in kinds.split(","): continue
        top = Path("/sys/fs/cgroup", *["cpu"] if kinds else [])         # version 1 has a folder of its own for each kind
        group = top / name.strip("/")
        for folder in (group, *group.parents):
            if folder != top and top not in folder.parents: break
            told = [text(folder / f"cpu.cfs_{k}_us") for k in ("quota", "period")] if kinds else text(folder / "cpu.max").split()
            if len(told) == 2 and told[0].isdigit() and told[1].isdigit(): found.append(int(told[0]) / int(told[1]))
    return min(found, default=None)

def cores():
    """Select one hardware thread per core from the package with the most available cores, subject to the CPU quota. Return None if topology is unavailable."""
    packages = {}
    with suppress(AttributeError, OSError, ValueError):
        for cpu in sorted(os.sched_getaffinity(0)):
            folder = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
            package, core = (int(text(folder / k)) for k in ("physical_package_id", "core_id"))
            if min(package, core) < 0: return
            packages.setdefault(package, {}).setdefault(core, cpu)
        chosen = sorted(max(packages.values(), key=len).values())
        return chosen[:max(1, int(share() or len(chosen)))]

def ties(words):
    """Check whether a command prefix sets CPU affinity. A numactl memory policy alone leaves affinity unchanged."""
    names = {Path(word).name for word in words}
    return "taskset" in names or "numactl" in names and any(re.match("--(cpunode|physcpu)bind|-[NC]", word) for word in words)

def left_by(words):
    """Return the number of hardware threads available under this command prefix."""
    told = ask(*words, sys.executable, "-c", "import os; print(len(os.sched_getaffinity(0)))")
    return int(told) if told.isdigit() else None

def listed(cpus):
    """As the system writes such a list: 0-7 or 0,2,4,6."""
    blocks = ([cpu for _, cpu in group] for _, group in itertools.groupby(enumerate(cpus), lambda pair: pair[1] - pair[0]))
    return ",".join(str(block[0]) + (f"-{block[-1]}" if len(block) > 1 else "") for block in blocks)

def cores_of(text):
    """The cores of such a list."""
    return {cpu for block in text.split(",") if block for first, _, last in [block.partition("-")] for cpu in range(int(first), int(last or first) + 1)}

def list_of(cores):
    """Such a list of these cores."""
    runs = []
    for cpu in sorted(cores):
        if runs and cpu == runs[-1][1] + 1: runs[-1][1] = cpu
        else: runs.append([cpu, cpu])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)

def behind(argv):
    """The python.exe of a package's folder on Windows starts the real one and waits for it. Started without it, the program that is watched
    is the one that holds the model."""
    config = text(Path(argv[0]).parent.parent / "pyvenv.cfg") if os.name == "nt" else ""
    home = re.search(r"(?m)^home\s*=\s*(.+?)\s*$", config)
    program = home and Path(home[1]) / Path(argv[0]).name
    return ([str(program), *argv[1:]], {"__PYVENV_LAUNCHER__": str(argv[0])}) if program and program.is_file() else (argv, {})

class Used:
    """The processor time of a program and of everything that it starts."""
    def __init__(self, process):
        self.job = None
        if os.name == "nt":
            kernel = c.windll.kernel32
            kernel.CreateJobObjectW.restype = c.c_void_p
            self.job = kernel.CreateJobObjectW(None, None)
            if self.job and not kernel.AssignProcessToJobObject(c.c_void_p(self.job), c.c_void_p(int(process._handle))): self.close()

    def seconds(self):
        """All of it so far. Elsewhere than on Windows: of the programs that have ended. None where the system does not say."""
        if os.name != "nt": return sum(os.times()[2:4])
        times = (c.c_int64 * 6)()       # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: user and kernel time, in steps of 100 ns, and four more fields
        if self.job and c.windll.kernel32.QueryInformationJobObject(c.c_void_p(self.job), 1, times, c.sizeof(times), None): return (times[0] + times[1]) / 1e7

    def programs(self):
        """The numbers of those that run now, on Windows."""
        room = (c.c_size_t * 1025)()        # JOBOBJECT_BASIC_PROCESS_ID_LIST: two DWORDs, how many there are and how many follow, then the numbers
        if self.job and c.windll.kernel32.QueryInformationJobObject(c.c_void_p(self.job), 3, room, c.sizeof(room), None):
            return set(room[1:1 + (room[0] >> 32)])
        return set()

    def close(self):
        if self.job: c.windll.kernel32.CloseHandle(c.c_void_p(self.job))
        self.job = None

def busy_beside(before, after, own, seconds):
    """The share of all processor cores that other programs used between two looks at cpu_times(), `own` seconds of processor time left out."""
    if not before or not after or after[1] <= before[1] or own is None or seconds <= 0: return
    load = 1 - (after[0] - before[0]) / (after[1] - before[1])
    return round(max(0, load - own / seconds / os.cpu_count()), 3)

def high_power(process):
    if os.name != "nt": return
    state = (c.c_uint32 * 3)(1, 1, 0)
    with suppress(AttributeError, OSError):
        if c.windll.kernel32.SetProcessInformation(c.c_void_p(int(process._handle)), 4, state, c.sizeof(state)): return
    return "Windows could not turn off power throttling."

def resident(process):
    if os.name == "nt":
        # PROCESS_MEMORY_COUNTERS starts with two DWORDs followed by eight SIZE_Ts.
        info = (c.c_size_t * (8 + 8 // c.sizeof(c.c_size_t)))()
        if c.windll.psapi.GetProcessMemoryInfo(c.c_void_p(int(process._handle)), info, c.sizeof(info)):
            return info[-8] / MIB, info[-7] / MIB
    elif sys.platform == "darwin":
        info = (c.c_uint64 * 32)()
        if c.CDLL(None).proc_pid_rusage(process.pid, 2, info) == 0:
            # ExecuTorch reports resident size. Other Mac rows use phys_footprint (rusage_info_v2).
            return (info[8 if Path(process.args[0]).name == "llama_main" else 9] / MIB,) * 2
    else:
        status = dict(re.findall(r"(VmHWM|VmRSS):\s*(\d+) kB", text(f"/proc/{process.pid}/status")))
        if len(status) == 2: return int(status["VmHWM"]) / 1024, int(status["VmRSS"]) / 1024

@contextmanager
def monitor(process):
    readings, stop = [], threading.Event()
    # A short reply can be over in a quarter of a second. One reading takes 3 microseconds on Windows and 150 on an old Linux server.
    def sample():
        while not stop.wait(.1):
            if values := resident(process):
                readings.append((time.monotonic(), *values))
    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try: yield readings
    finally:
        stop.set()
        thread.join()

def each_cpu():
    """For each logical processor of Linux: its clock in MHz, and the ticks so far in which it worked and in all. Empty where the system does not say the clock."""
    info = text("/proc/cpuinfo")
    if not re.search(r"^flags\b.*\baperfmperf\b", info, re.M): return {}       # a virtual machine can name the clock of its model at all times
    clocks = dict(re.findall(r"^processor\s*:\s*(\d+)$(?:\n.+)*?\ncpu MHz\s*:\s*([\d.]+)", info, re.M))
    found = {}
    for name, *ticks in map(str.split, text("/proc/stat").splitlines()):
        if name[:3] == "cpu" and name[3:] in clocks and len(ticks) >= 8:
            ticks = list(map(int, ticks[:8]))
            found[int(name[3:])] = float(clocks[name[3:]]), sum(ticks) - ticks[3] - ticks[4], sum(ticks)
    return found

def clock_at_work(last, now, cpus):
    """The middle clock of those of `cpus` that worked at least nine tenths of the time between two looks. None: fewer than half of them did.
    One thread that loads the model alone has a higher clock than all of them together can have."""
    busy = [now[n][0] for n in cpus if n in now and n in last and now[n][2] > last[n][2] and (now[n][1] - last[n][1]) / (now[n][2] - last[n][2]) >= .9]
    return statistics.median(busy) if busy and 2 * len(busy) >= len(cpus) else None

@contextmanager
def clocks(cpus):
    """Once a second clock_at_work(), until the launch is over."""
    readings, stop = [], threading.Event()
    def sample():
        last = each_cpu()
        while last and not stop.wait(1):
            now = each_cpu()
            if clock := clock_at_work(last, now, cpus): readings.append(clock)
            last = now
    thread = threading.Thread(target=sample, daemon=True)
    if cpus: thread.start()
    try: yield readings
    finally:
        stop.set()
        if cpus: thread.join()

def clock_range(readings):
    """The lowest, middle and highest clock in MHz of a launch, and its mean as a share of the highest: a second at half the clock costs a launch of a minute one percent.
    Too few readings say nothing: the one taken as the work ends can show the clock of an idle processor, and that alone is never more than a tenth of ten."""
    if len(readings) < 10: return
    low, high = min(readings), max(readings)
    return dict(low=round(low), middle=round(statistics.median(readings)), high=round(high), steady=round(statistics.fmean(readings) / high, 3))

OMIT = ("LLAMA_ARG_", "GGML_", "OMP_", "GOMP_", "KMP_", "LD_", "DYLD_", "PYTHON")

class Here:
    processor, warned = None, False
    ahead = 0       # how many words of a command stand before the program's own

    def __init__(self):
        system = platform.system().lower()
        arch = platform.machine().lower()
        self.platform = ("mac" if system == "darwin" else system) + "-" + {
            "amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(arch, arch)

    def facts(self):
        machine = unit = ""
        system = platform.system(), platform.release(), platform.version()
        if os.name == "nt":
            import winreg
            # The last number moves with every monthly update, and only the registry tells it.
            system = "Windows", f"{platform.release()} {platform.version()}"
            for key, name in [(r"HARDWARE\DESCRIPTION\System\BIOS", "SystemProductName"),
                              (r"SOFTWARE\Microsoft\Cryptography", "MachineGuid"),
                              (r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "UBR")]:
                with suppress(OSError), winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
                    value = winreg.QueryValueEx(handle, name)[0]
                    if name == "MachineGuid":
                        unit = value
                    elif name == "UBR":
                        system = "Windows", f"{platform.release()} {platform.version()}.{value}"
                    else:
                        machine = value
        elif self.platform.startswith("mac-"):
            machine = ask("sysctl", "-n", "hw.model")
            system = "macOS", ask("sw_vers", "-productVersion"), ask("sw_vers", "-buildVersion")
            match = re.search(r'"IOPlatformUUID" = "([^"]+)"', ask("ioreg", "-rd1", "-c", "IOPlatformExpertDevice"))
            if match:
                unit = match[1]
        else:
            machine = text("/sys/class/dmi/id/product_name")
            if machine.lower() in ("", "system product name", "default string", "to be filled by o.e.m."):
                names = re.findall(r"^(?:model name|Hardware|Model)\s*:\s*(.+)", text("/proc/cpuinfo"), re.M)
                machine = names[0] if names else ""
            unit = text("/etc/machine-id")
        facts = dict(machine=machine, system=system_text(*system), cores=os.cpu_count(), memory_mb=memory())
        if unit:
            facts["unit"] = hashlib.sha256(unit.encode()).hexdigest()[:10]
        return {k: v for k, v in facts.items() if v}

    def state(self):
        state = dict(busy=busy(), free_mb=memory(True))
        state["others"] = state["busy"] is not None and state["busy"] > 0.5
        power(state)
        return {k: v for k, v in state.items() if v is not None}

    def put(self, path, sha=None, only=None):
        if not Path(path).exists():
            raise FileNotFoundError(path)
        return str(Path(path).absolute())

    def release(self):
        pass

    def start(self, argv, environment, folder, limit):
        out, pieces = bytearray(), []
        finished = threading.Event()

        def drain():
            with process.stdout:
                # With bufsize=0 each read returns as soon as there are bytes. Several flushes can still arrive together.
                while data := process.stdout.read(65536):
                    pieces.append((len(data), time.monotonic()))
                    out.extend(data)
            finished.set()

        env = {k: v for k, v in os.environ.items() if not k.startswith(OMIT)}
        if not self.warned and (held := os.environ.keys() - env.keys()):
            print("Ignored shell variables: " + ", ".join(sorted(held)), file=sys.stderr, flush=True)
            self.warned = True
        # Respect an explicit CPU affinity setting in the command prefix.
        tied = cores() if self.processor == "cpu" and self.platform.startswith("linux-") and not ties(argv[:self.ahead]) else None
        watched = tied or ()
        tied = listed(tied) if tied else None
        if tied: argv = ["taskset", "-c", tied, *argv]
        argv, own = behind(argv)
        # The Python client and its server have separate address spaces.
        server = any(Path(word).name == "llama_server_replies.py" for word in argv)
        with tempfile.TemporaryFile() as err, (tempfile.TemporaryDirectory() if server else nullcontext()) as tmp:
            if server: env["BENCH_SERVER_MEMORY"] = str(Path(tmp) / "memory")
            others = gpu_users()
            looks = str(self.platform).startswith("windows-") and self.processor == "gpu"
            had, mine, looked = sum(os.times()[2:4]), time.process_time(), cpu_times()
            started = time.monotonic()
            process = subprocess.Popen(argv, cwd=folder, env={**env, **environment, **own},
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                                       bufsize=0, start_new_session=os.name != "nt")
            used = Used(process)
            killed, note = False, high_power(process)
            try:
                threading.Thread(target=drain, daemon=True).start()
                with nullcontext([]) if server else monitor(process) as readings, clocks(watched) as speeds, \
                        cards_at_work(used) if looks else nullcontext({}) as seen:
                    if not finished.wait(started + limit - time.monotonic()):
                        raise subprocess.TimeoutExpired(argv, limit)
                    process.wait(timeout=max(0, started + limit - time.monotonic()))
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                killed = True
                stop(process)
                finished.wait(1)
                if isinstance(exc, KeyboardInterrupt):
                    raise
            ended, now = time.monotonic(), cpu_times()
            own = used.seconds()
            if own is not None: own += time.process_time() - mine - (had if os.name != "nt" else 0)
            used.close()
            err.seek(0)
            if server and (report := text(env["BENCH_SERVER_MEMORY"])):
                with suppress(ValueError): readings, note = json.loads(report)
            return Done(process.returncode, bytes(out), err.read(), started, pieces, ended, killed,
                        max((p for _, p, _ in readings), default=None), gpu_share(others, gpu_users()),
                        [(t, rss) for t, _, rss in readings], tied, note, [], busy=None if killed else busy_beside(looked, now, own, ended - started),
                        clock_mhz=() if killed else tuple(speeds), cards=by_card(seen, cards()) if seen and not killed else ())

def system_text(name, version, build=""):
    """One wording of a system for new and old records: its name, its version and, where it is told, its build in brackets."""
    name, version, build = (" ".join(str(x or "").split()) for x in (name, version, build))
    if name == "Windows":       # "Microsoft Windows 11 Home 10.0.26300.10251", or what Python says of itself
        number = re.search(r"\b\d+\.\d+\.(\d+)(\.\d+)?", version)
        build = build or (number[1] + number[2] if number and number[2] else "")    # Infer a Windows build from the version string only if it includes the revision.
        server = re.search(r"Server ?(\d{4})|(\d{4}) ?Server", version)
        newest = number and int(number[1]) >= 22000
        version = "Server " + (server[1] or server[2]) if server else "11" if newest else (re.findall(r"(?<![\d.])\d+(?![\d.])", version) or [""])[0]
    elif name == "Linux":       # the first word says which build of the kernel, the others say when it was made
        build = build.partition(" ")[0]
    elif inside := re.fullmatch(r"(?:Version )?([\d.]+)(?: \((?:Build )?(\w+)\))?", version):
        version, build = inside[1], build or inside[2] or ""
    return " ".join(filter(None, (name, version, build and f"({build})")))

# One place for every caller, whatever its folder for temporary files or its cache is.
LOCKS = Path.home() / ".cache/edge-llm-bench/locks"

def hold(name):
    """One run at a time on a machine."""
    if name is None: return nullcontext()
    LOCKS.mkdir(parents=True, exist_ok=True)
    return locked(LOCKS / (hashlib.sha256(name.encode()).hexdigest()[:10] + ".lock"), wait=False)

@contextmanager
def hold_all():
    """Nobody measures from this computer, neither here nor on a phone: every run reads its files again before each launch."""
    with hold("here"), ExitStack() as held:
        here = hashlib.sha256(b"here").hexdigest()[:10] + ".lock"
        for path in sorted(LOCKS.glob("*.lock")):
            if path.name != here:
                held.enter_context(locked(path, wait=False))
        yield

@contextmanager
def locked(path, wait=True, busy="run.py:1: another run is measuring on this machine. Wait until it ends"):
    """The OS releases this lock even when a run or an installation is interrupted."""
    with single(path).open("a+b", buffering=0) as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            if wait: raise
            raise ValueError(busy) from None
        yield stream

def own_name():
    """What this computer and login are called on a phone: sixteen letters made once, which tell nothing of them."""
    path = LOCKS / "name"
    LOCKS.mkdir(parents=True, exist_ok=True)
    for _ in range(20):
        with suppress(FileExistsError), path.open("x", encoding="ascii") as out:
            out.write(os.urandom(8).hex())
        if re.fullmatch("[0-9a-f]{16}", name := text(path)):
            return name
        time.sleep(.05)         # another program writes it just now
    raise RuntimeError(f"{path}:1: not the name that this program gave to this computer. Take the file away and retry.")

def running(pid):
    """Whether a program with this number runs on this computer."""
    if os.name == "nt":
        kernel = c.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype, code = c.c_void_p, c.c_ulong()
        handle = kernel.OpenProcess(0x1000, False, pid)         # only to ask for its exit code
        if not handle:
            return c.get_last_error() == 5      # it is there, and somebody else's
        told = kernel.GetExitCodeProcess(c.c_void_p(handle), c.byref(code))
        kernel.CloseHandle(c.c_void_p(handle))
        return not told or code.value == 259        # Windows's word for one that has not ended. Without an answer it may still run
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True

# Accounts that name nobody. Their words stand in replies and in the names of systems.
SHARED = {"admin", "administrator", "android", "debian", "pi", "root", "runner", "runneradmin", "shell", "ubuntu", "user"}

# What joins a record to its plan and to the lists. The names in it were given by hand.
KEYS = {"id", "mark", "set", "launch", "machine", "model", "task", "runtime", "release", "builds", "program_mark", "prompt_mark"}

def each_text(value, change):
    if isinstance(value, dict):
        return {k: each_text(v, change) for k, v in value.items()}
    if isinstance(value, list):
        return [each_text(v, change) for v in value]
    return change(value) if isinstance(value, str) else value

def no_places(value, given=()):
    """The same value without the places of this computer. given = the files, folders and programs that were handed over as paths:
    each stands there by its name alone, since the name of a folder can tell as much as a login. The folders of this program have
    fixed names, and any other place below the home folder begins with ~."""
    stands = {}
    def put(path, name):
        for form in (path, path.absolute(), path.resolve()):
            stands.setdefault(str(form), name)
    home, roots = Path.home(), [Path.home(), *Path.home().parents]
    for path in (Path(p).expanduser() for p in given):
        put(path, path.name)
        if path.absolute().parent not in roots:
            put(path.parent if path.anchor else path.absolute().parent, "")         # what a program writes beside it
    own = ("lists", "mine/lists", "cache", ""), (*layers(), os.getenv("BENCH_CACHE", "~/.cache/edge-llm-bench"), Path(__file__).resolve().parents[1])
    for name, path in [*zip(*own), ("/tmp", tempfile.gettempdir()), *([("~", home)] if home != Path(home.anchor) else [])]:
        put(Path(path).expanduser(), name)
    names = {form.lower(): name for path, name in stands.items() for form in (path, path.replace("\\", "/"), path.replace("\\", "\\\\"))}
    either = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    # The place, and what follows it up to a space or a quotation mark. In the middle of a longer place it is none, right after
    # a switch of one letter it is.
    pattern = re.compile(rf"(?:(?<![\w.~-])|(?<=^-\w)|(?<=[\s\"'=,]-\w))({either})(?![\w-])([/\\]*)([^\s\"'<>|]*)", re.I)
    def one(match):
        name, rest = names[match[1].lower()], match[3]
        if "\\" in match[1] or name not in ("", "~"):
            rest = re.sub(r"\\+", "/", rest)
        return name + ("/" if name and match[2] else "") + rest or "."
    return each_text(value, lambda text: pattern.sub(one, text))

def with_home(value):
    """What no_places() wrote with ~, for a program that does not know it."""
    return each_text(value, lambda text: re.sub(r"(?<![\w~])~(?=[/\\]|$)", lambda m: str(Path.home()), text))

def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(MIB):
            digest.update(block)
    return digest

def replace_note(path, text):
    """Replace a small file at once. The one beside it is new, so it writes into nobody else's."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.stem + '-', suffix='.tmp')
    try:
        with open(handle, 'w', encoding='utf-8') as out:
            out.write(text)
        os.replace(name, single(path))
    except BaseException:
        with suppress(OSError):
            os.unlink(name)
        raise

def single(path):
    if path.is_symlink() or path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError(f"{path} is a link or not a plain file. Move it away and retry.")
    return path

def publish(temp, path):
    try:
        os.link(temp, path)
    except OSError as error:
        if isinstance(error, FileExistsError) or os.path.lexists(path):
            raise ValueError(f"{path} is there already. Move it away and retry.") from None
        temp.rename(path)
    else:
        temp.unlink()

def local_names():
    names = [socket.gethostname(), os.environ.get("HOSTNAME"), os.environ.get("COMPUTERNAME"),
             os.environ.get("USERNAME"), os.environ.get("USER"), os.environ.get("LOGNAME")]
    with suppress(OSError, KeyError):
        names.append(getpass.getuser())
    return [s for s in names if s]

def save_record(path, record, done, serial, given=()):
    names = [s for s in local_names() if s.lower() not in SHARED]
    pattern = "|".join(map(re.escape, names))

    def clean(value):
        if isinstance(value, dict):
            return {k: v if k in KEYS else clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, str):
            value = re.sub(r"(?i)(?:[a-z]:)?[/\\](?:users|home)[/\\]+[^/\\\s]+", "~", value)
            value = re.sub(r"(?i)\bserial(?: number)?\s*[:=]\s*\S+", "serial=...", value)
            if serial:
                value = value.replace(serial, "...")
            if pattern:
                value = re.sub(r"(?<![^\W_])(?:" + pattern + r")(?![^\W_])", "...", value, flags=re.I)
        return value

    record = clean(no_places(record, given))
    record["reply"] = record["reply"] and record["reply"][:2000]
    try:
        for ending, said in ((".out.txt", done.out), (".err.txt", done.err)):
            words = said.decode("utf-8", "replace")
            told = clean(no_places(words, given))
            with path.with_suffix(ending).open("xb") as out:
                out.write(said if told == words else told.encode("utf-8"))
        temp = path.with_suffix(".tmp")
        with temp.open("x", encoding="utf-8") as out:
            json.dump(record, out, allow_nan=False)
        publish(temp, path)
    except FileExistsError as error:
        raise ValueError(f"{error.filename} is there already. Move it away and retry.") from None

BESIDE = .3     # cores. One busy core beside a program that shares each step among all cores slowed its replies by a quarter (Windows, 16 cores)

def most_beside(place):
    """The share of the processor that others may use beside a launch: a tenth of what an engine gets, which on Linux is one thread for each core.
    Beside a launch on the processor at most BESIDE there and on Windows. A Mac has other work at most times, and what one core of it costs was not counted there."""
    platform = str(place.platform)
    used = platform.startswith("linux-") and cores()
    most = .1 * len(used) / os.cpu_count() if used else .1
    if getattr(place, "processor", None) in (None, "cpu") and platform.startswith(("linux-", "windows-")): most = min(most, BESIDE / os.cpu_count())
    return max(.001, round(most, 3))      # to the digits of busy()

def too_busy(place, done):
    """Why a launch on the processor is no measurement: others used more of it meanwhile than ready() lets pass before it. None: it is one."""
    if place.processor != "cpu" or done.busy is None or not str(place.platform).startswith(("linux-", "windows-")): return
    if done.busy > most_beside(place): return f"Other programs kept {done.busy * os.cpu_count():.1f} cores busy during the launch."

def forget(place, waited, state):
    """After a launch, reset the CPU wait if the load has cleared and update the best observed clock limit."""
    if state.get("others") is False and state.get("busy", 0) < most_beside(place): waited.pop("cpu", None)
    best_so_far(waited, state)

def best_so_far(waited, state):
    """Track the highest clock limit seen after a timeout. Wait again if the limit falls below it."""
    for key in waited:
        if key[0] == "clock": waited[key] = max(waited[key], state.get("clock_limit", 0))

def ready(place, wait, waited=None, say=None, clock=time, launch=True):
    """Wait for heat, clock throttling and competing workloads to subside. Each cause has its own time limit.
    Heat and battery temperature are checked afresh. The battery reference is taken at the first launch.
    The waited dictionary records CPU and GPU load timeouts until the load clears.
    For a clock limit that stayed constant throughout the wait, it stores the highest limit seen since."""
    android = str(place.platform).startswith("android-")
    phone = android or str(place.platform).startswith("ios-")
    full = phone and place.processor in ("gpu", "npu")
    minutes = (5 if full else 20) if phone and wait else wait
    windows = str(place.platform).startswith("windows-")
    gpu = gpu_users if wait and place.processor == "gpu" and str(place.platform).startswith(("mac-", "windows-")) else None
    previous, spent, last, best, worst, whole = set(), {}, 0, 0, 1, 1 if full else .95
    top = "clock", whole        # the two limits have nothing to say to each other
    most = most_beside(place)
    if waited is None: waited = {}
    initial = waited.get("battery_c") if android and launch else None
    limits = {top: minutes, "battery": 10 if wait else 0}
    while True:
        state, reasons = place.state(), {}
        battery = state.get("battery_c")
        if initial is not None and battery is not None and battery > initial + 1.5:
            reasons["battery"] = f"Battery is at {battery:g} C, up from {initial:g} C before the first launch."
        if state.get("warm"): reasons["heat"] = state["warm"]
        if state.get("others") or place.processor and state.get("busy", 0) >= most:
            reasons["cpu"] = state.get("busy_with") or f"Other work uses {100 * state['busy']:g}% of the processor."
        if (rate := state.get("clock_limit")) is not None:
            best, worst = max(best, rate), min(worst, rate)
            best_so_far(waited, state)
            if rate < whole: reasons[top] = f"The system holds the clock of a group of cores at {rate:.0%}."
        if gpu:
            first = gpu()
            clock.sleep(min(1, 60 * wait))
            if (share := gpu_share(first, gpu()) or 0) >= 10:
                reasons["gpu"] = f"Other work uses {share:g}% of the GPU."
            elif windows and (held := card_memory()) >= 800:
                reasons["gpu"] = f"Other work holds {held} MiB of a graphics card's memory."
        if "cpu" not in reasons: waited.pop("cpu", None)
        if gpu and "gpu" not in reasons: waited.pop("gpu", None)
        now, messages, left = clock.monotonic(), {}, 0
        for key in previous:
            spent[key] = spent.get(key, 0) + now - last
        last = now
        for key, message in reasons.items():
            limit = limits.get(key, wait)
            rest = 60 * limit - spent.get(key, 0)
            if key in waited and (key != top or rate >= waited[key]):
                continue
            if rest > 0:
                left = max(left, rest)
                messages.setdefault(limit, [])
                if key not in previous: messages[limit].append(message)
            elif key not in ("heat", "battery") and (key != top or best == worst):
                waited[key] = best
                if wait and not phone and key in ("cpu", "gpu"):
                    waited["busy_timeout"] = True     # the load may clear before the sitting closes
        if not messages:
            if android and launch:
                waited.setdefault("battery_c", battery)
                if "battery" in reasons: state = dict(state, battery_warmer=True)
            if say and previous.intersection(reasons): say("Going on.")
            return state, list(reasons.values())
        if say:
            for limit, words in messages.items():
                if words: say(f"Waiting, at most {limit:g} minutes (--wait 0 goes on at once): {' '.join(words)}")
        previous = set(reasons)
        clock.sleep(max(0, min(left, 5) - bool(gpu)))

def put_program(place, folder, path, phone, own):
    if phone and not own:
        target = PurePosixPath(place.put(folder))
        return target, target / path.relative_to(folder).as_posix()
    program = place.put(path)
    return PurePosixPath(program).parent if phone else folder, program

def llama_clock(done, first, character, end, stats):
    """The time to the first text of a reply of ExecuTorch's program, or why there is none.
    The program itself times its first token, in whole milliseconds, and writes the text of each token at once.
    As many writes as tokens: each token brought text, so the first one did.
    first: where the reply begins in the output, character: where its first character ends, end: where the reply ends."""
    ends = list(itertools.accumulate(length for length, _ in done.pieces if length))
    if not ends or ends[-1] != len(done.out):
        return "the output has no complete record of arrival times"
    writes = ends[bisect.bisect_right(ends, first):bisect.bisect_right(ends, end)]
    if first not in ends or end not in ends or len(writes) != stats["generated_tokens"] + 1 or writes[0] < character:
        return "the output does not show that the first token brought text"
    return dict(first_text_ms=stats["first_token_ms"] - stats["inference_start_ms"])


def outside(done, numbers, count, reads, span):
    """Adds what only the clock out here can tell, from where the reply stands in standard output (engines.where).
    Gives the measures that stand for a number of the engine, and why there is no time of the reply."""
    numbers["start_to_end_ms"] = (done.ended - done.started) * 1000
    if done.peak_mb:
        numbers.setdefault("memory_mb", done.peak_mb)
    ends = list(itertools.accumulate(length for length, _ in done.pieces))
    if isinstance(span, str):
        if done.samples and done.pieces:
            # The phone client prints each complete answer with its marker.
            marks = [m.start() for m in re.finditer(rb"(?m)^<<< reply \d+ >>>", done.out)]
            offset = marks[len(done.windows or []) + 1:] or [len(done.out)]
            window(done, numbers, count, None, done.pieces[bisect.bisect_left(ends, offset[0])][1])
        return set(), span
    begin, end = span
    if not ends or ends[-1] < end:
        return set(), "the reply has no arrival time"
    first, last = (bisect.bisect_right(ends, at) for at in (begin, end - 1))
    begun, over = done.pieces[first][1], done.pieces[last][1]
    if done.samples: window(done, numbers, count, begun if first != last else None, over)
    if first == last and count != 1:
        return set(), "the reply came in one piece, so nobody can tell when it began"
    numbers["start_to_reply_ms"] = (begun - done.started) * 1000
    if "decode_tps" not in reads and count and count > 1 and over > begun:
        numbers["decode_tps"] = (count - 1) / (over - begun)
        return {"decode_tps"}, None
    return set(), None

def window(done, numbers, count, begun, over):
    def value(key):
        n = numbers.get(key, 0)
        return n["v"] if isinstance(n, dict) else n
    if begun is None:
        if not count or not value("decode_tps"): return
        begun = over - (count - 1) / value("decode_tps")
    start = done.started + value("load_ms") / 1000 if "load_ms" in numbers else begun - value("ttft_ms") / 1000
    windows = done.windows if done.windows is not None else []
    windows.append((start, over))
    inside = [rss for t, rss in done.samples if any(a <= t <= b for a, b in windows)]
    if len(inside) >= 3:
        numbers["memory_steady_mb"] = statistics.median(inside)
