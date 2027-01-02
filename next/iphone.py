"""One BenchmarkApp launch on a USB iPhone. Only the app can tell free space and heat."""
from contextlib import ExitStack, suppress
from decimal import Decimal
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid

import engines
import fetch
from places import Done, hold, locked, replace_note, system_text, text
from scripts import running_script

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = "ios-arm64"
LOST = "Connect and unlock the iPhone. Check xcrun devicectl list devices."
GONE = "The iPhone stopped answering. " + LOST      # not for an install or a launch: one app can fail on a healthy phone
BUSY = "Another benchmark holds the iPhone. Wait until it ends."
FOREIGN = "Another app may use this bundle ID."
OURS = re.compile(r"\d{8}\.[1-9]\d*\.[1-9]\d{8}", re.ASCII)      # programs/iphone/make.py ends a number in nine random digits


def over(why):
    """Whether nothing else can be measured on this phone until somebody has looked at it."""
    return GONE in why or FOREIGN in why


class UnverifiedApp(RuntimeError):
    retry = False

    def __init__(self):
        super().__init__(f"iphone.py:1: {FOREIGN} This Mac cannot verify who installed the app. "
                         "Remove the app from the iPhone by hand and start again, or sign with another profile that uses a different bundle ID.")


def call(*args, timeout=60, result=False, again=False):
    copying = args[:3] == ("device", "copy", "from")
    delays = (0, 1, 3) if copying or again or args[:2] == ("device", "info") else (0,)
    with tempfile.TemporaryDirectory() as tmp:
        for delay in delays:
            if delay: time.sleep(delay)
            # A failed call can leave a partial answer.
            path = Path(tmp) / f"answer-{delay}.json"
            command = ["xcrun", "devicectl", *args]
            if copying: command[-1] = path
            if result: command.extend(["--json-output", path])
            try:
                said = sp.check_output(command, timeout=timeout, stdin=sp.DEVNULL, stderr=sp.STDOUT)
                if copying: path.replace(args[-1])
                return json.loads(path.read_bytes())["result"] if result else said.decode(errors="replace")
            except (OSError, sp.SubprocessError, ValueError, KeyError, TypeError): pass
    raise RuntimeError(GONE if len(delays) > 1 else f"devicectl {' '.join(args[:2])} failed. {LOST}")


def looks_like_iphone(name):
    return (re.fullmatch(r"[a-f\d]{8}-(?:[a-f\d]{16}|(?:[a-f\d]{4}-){3}[a-f\d]{12})", name, re.I)
            or "iphone" in name.lower() or name.startswith("ios:") or " " in name)


def find(name):
    """Match a displayed name, CoreDevice identifier or hardware UDID."""
    apple = looks_like_iphone(name)
    if not apple and not shutil.which("xcrun"): return
    try:
        devices = call("list", "devices", result=True, again=apple)["devices"]
        matches = []
        for d in devices:
            hw, props = d.get("hardwareProperties", {}), d.get("deviceProperties", {})
            if not hw.get("productType", "").startswith("iPhone"): continue
            if name.removeprefix("ios:").casefold() in {s.casefold() for s in (props.get("name"), hw.get("udid"), d.get("identifier")) if s}:
                matches.append(hw["udid"])
    except (KeyError, TypeError, AttributeError):
        raise RuntimeError(LOST) from None
    except RuntimeError:
        if not apple and shutil.which("adb"): return
        raise
    if len(matches) > 1: raise RuntimeError("Several iPhones have that name. Give the id.")
    if matches: return matches[0]
    if apple or not shutil.which("adb"): raise RuntimeError("No matching iPhone. " + LOST)


def phone(name, planning):
    # A serial already recognised by adb needs no Apple tools.
    if looks_like_iphone(name):
        device = find(name)
    else:
        from phone import Phone
        try: return Phone(name)
        except RuntimeError as error:
            if "no matching phone" not in str(error) and "cannot start adb" not in str(error): raise
            if not (device := find(name)): raise
    place = IPhone(device)
    if device != name and not planning: place.stack.enter_context(hold(device))
    return place


class NoList(RuntimeError): pass


def processes(columns, problem):
    try: return sp.check_output(["ps", "-ax", "-o", columns], text=True, errors="replace", timeout=10)
    except (OSError, sp.SubprocessError) as error: raise NoList(f"{problem} ps failed: {type(error).__name__}.") from None


def holder(path):
    """The process that a hold names, or None without a hold. A file that cannot be read belongs to somebody else: -1."""
    try: owner = json.loads(path.read_bytes())["pid"]
    except FileNotFoundError: return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError): return -1
    return int(owner) if type(owner) in (int, str) and re.fullmatch("[0-9]{1,10}", str(owner)) else -1


def strangers(owners):
    """Whether one of these holders is no process above this one."""
    owners = {x for x in owners if x is not None}
    if not owners or -1 in owners: return bool(owners)
    problem = "Cannot check who holds the iPhone."
    table = processes("pid=,ppid=", problem)
    try: parents = {int(a): int(b) for a, b in (line.split() for line in table.splitlines())}
    except ValueError: raise RuntimeError(problem) from None
    pid = os.getpid()
    while pid > 1:
        owners.discard(pid)
        pid = parents.get(pid, 0)
    return bool(owners)


def held(path):
    return strangers([holder(path)])


def unit(udid):
    return sha256(udid.encode()).hexdigest()[:10]


def state(heat):
    if heat not in ("nominal", "fair", "serious", "critical"): raise ValueError("Missing iPhone thermal state")
    return dict(thermal=heat, warm=None if heat == "nominal" else f"iPhone heat is {heat}.", others=False)


def question_pass(row, args):
    m, runtime = row["metrics"], args["--runtime"]
    conditions = row.get("conditions", {})
    default = "template-default" if runtime == "llama.cpp" else None
    thinking = {"true": True, "false": False, None: default}[args.get("--thinking")]
    if (row["parameters"]["maxTokens"] != int(args["--tokens"]) or m["stopReason"] not in ("length", "stop")
            or not isinstance(row["outputSample"], str)):
        raise ValueError("The app returned a different or failed run")
    if runtime == "llama.cpp" and conditions.get("chatTemplate") not in ("jinja", "builtin"):
        raise ValueError("The app did not use a chat template")
    said = conditions.get("thinking")
    if type(said) is not type(thinking) or said != thinking:
        raise ValueError("The app did not confirm the thinking setting")
    row["total_ms"] = m["totalGenerationTimeSeconds"] * 1000
    if (first := m.get("firstTokenLatencyMS")) is not None:
        if type(first) not in (int, float) or not 0 < first < math.inf: raise ValueError("Invalid firstTokenLatencyMS from the app")
        row["outside"] = dict(first_text_ms=first)
    if runtime == "litert-lm":
        # First text can arrive several tokens later.
        first = m.get("firstTokenDecodedMS")
        if first is not None:
            if type(first) not in (int, float) or not 0 < first <= row["total_ms"] + 1: raise ValueError("Invalid first token time")
            row["first_s"] = first / 1000
    elif m["stopReason"] == "length":
        # BenchmarkRunner divides by the full count. The first token ended prefill.
        count = m["generatedTokenCount"]
        m["decodeTokensPerSecond"] *= (count - 1) / count


def native_pass(row, args, i, runs):
    m, runtime = row["metrics"], args["--runtime"]
    if type(row["run"]) is not int or row["run"] != i or type(row["runs"]) is not int or row["runs"] != runs:
        raise ValueError("The app returned a different sequence of passes")
    if m["promptTokenCount"] != int(args["--prompt-tokens"]) or m["generatedTokenCount"] != int(args["--tokens"]):
        raise ValueError("The app did not process the requested token counts")
    for key in ("memoryPeakMB", "memoryMedianMB"):
        if key in m and (type(m[key]) not in (int, float) or not 0 < m[key] < math.inf):
            raise ValueError(f"Invalid {key} from the app")
    row["outside"] = dict(end_ms=m["totalGenerationTimeSeconds"] * 1000)
    # As on the Mac, llama.cpp and MLX time prefill through the first pick. Only MLX counts it again
    # in the rate. LiteRT leaves the last prompt token to decode and gives a mean step and a bound,
    # so leave first_s absent for engines.at_first_token to mark the estimates.
    if runtime == "litert-lm":
        row.pop("first_s", None)
    elif runtime == "mlx-swift":
        if not engines.split_adds_up(row["promptSplit"], m["promptTokenCount"]):
            raise ValueError("The app did not say how it read the prompt")
        count = m["generatedTokenCount"]
        m["decodeTokensPerSecond"] *= (count - 1) / count


def results(rows, key, args, number, model, version, machine):
    """Check every pass against this launch before handing any of them to engines.reads."""
    if not isinstance(rows, list) or not rows or len(rows) != int(args.get("--replies", 1)):
        raise ValueError("The app did not return every reply")
    runtime = args["--runtime"]
    native = "--prompt-tokens" in args
    arm = runtime + ("-cpu" if args["--backend"] == "cpu" else "")
    required = ["promptTokenCount", "generatedTokenCount", "promptTokensPerSecond", "decodeTokensPerSecond",
                "totalGenerationTimeSeconds"]
    if native and runtime != "litert-lm": required.append("firstTokenLatencyMS")
    if not native: required.append("memoryPeakDuringDecodeMB")
    context = None
    out = bytearray()
    for i, row in enumerate(rows, 1):
        m, device = row["metrics"], row["device"]
        if (row["task"] != key or row["runtime"] != arm or row["engineVersion"] != args["--release"]
                or device["modelIdentifier"] != machine or device["appBuild"] != number or device["systemVersion"] != version
                or row["model"]["id"] != model or m["coldRun"] is not (i == 1)
                or type(m["generatedTokenCount"]) is not int or type(m["promptTokenCount"]) is not int):
            raise ValueError("The app returned a different or failed run")
        conditions = row.get("conditions", {})
        configured = m.get("contextTokensConfigured")
        allocated = conditions.get("contextTokensAllocated") if runtime == "llama.cpp" else configured
        if native and runtime == "mlx-swift":
            if "--context" in args or configured is not None or conditions.get("contextTokensAllocated") is not None:
                raise ValueError("MLX sets its own context")
        elif (type(configured) is not int or configured <= 0 or type(allocated) is not int or allocated < configured
                or native and "--context" not in args
                or "--context" in args and configured != int(args["--context"])
                or context and context != (configured, allocated)):
            raise ValueError("The app did not confirm the context")
        context = configured, allocated
        state(m["finalThermalState"])
        if m["initialThermalState"] != "nominal": raise RuntimeError("The iPhone is warm. Let it cool.")
        for k in required:
            if type(m[k]) not in (int, float) or not 0 < m[k] < math.inf: raise ValueError(f"Invalid {k} from the app")
        if native:
            native_pass(row, args, i, len(rows))
        else:
            question_pass(row, args)
        out.extend(f"<<< reply {i} >>>\n{json.dumps(row, allow_nan=False)}\n".encode())
    return bytes(out), state(rows[0]["metrics"]["initialThermalState"]), state(m["finalThermalState"])


class IPhone:
    platform = PLATFORM

    def __init__(self, udid):
        self.keep_free_gb = None
        self.device = ["--device", udid]
        self.stack = ExitStack()
        self.system, self.holds, self.identity = None, [], None
        self.after = None
        self.removed = self.removed_bytes = 0
        self.on_removed, self.known = None, {}

    def release(self):
        self.stack.close()

    def info(self, what, *args):
        return call("device", "info", what, *self.device, *args, result=True)

    def check(self):
        d = self.info("details")
        props, hw = d.get("deviceProperties", {}), d.get("hardwareProperties", {})
        if (hw.get("udid") != self.device[1] or not hw.get("productType", "").startswith("iPhone")
                or d.get("connectionProperties", {}).get("transportType") not in ("wired", "usb")):
            raise RuntimeError(LOST)
        if not props.get("osVersionNumber") or not props.get("osBuildUpdate"):
            raise RuntimeError("The iPhone gave no system version or build.")
        system = system_text("iOS", props["osVersionNumber"], props["osBuildUpdate"])
        if self.system and self.system != system:
            raise RuntimeError("iOS changed. This comparison is void. Start a new set.")
        self.system, self.version = system, props["osVersionNumber"]
        if "passcodeRequired: false" not in call("device", "info", "lockState", *self.device):
            raise RuntimeError("Unlock the iPhone and turn off Auto-Lock.")
        if self.busy(): raise RuntimeError(BUSY)
        return hw["productType"]

    def busy(self):
        """One ps that fails ends no night: all is asked again, and a holder seen before the wait still counts after it."""
        owners = set()
        for wait in (0, 1, 3):
            time.sleep(wait)
            try:
                if self.launched(): return True
                owners.update(map(holder, self.holds))
                return strangers(owners)
            except NoList as error: last = error
        raise last

    def launched(self):
        jobs = processes("command=", "Cannot check for another benchmark.")
        # iOS starts apps by itself, ours too after it ended, so an app on the phone says nothing. Its launch runs on the Mac.
        # Words after -- are the app's own. Every Xcode's devicectl becomes the one below /Library, whose path has no space.
        launches = re.findall(r"(?m)^(?:\S*/)?(?:xcrun )?(?:\S*/)?devicectl (?:-.*? )?device process launch (.*)", jobs)
        phones = [re.findall(r"(?<!\S)(?:--device[ =]|-d )(\S+)", x.split(" -- ")[0]) for x in launches]
        others = [x for x in phones if len(x) != 1 or not re.fullmatch("[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}", x[0])
                  or x[0].lower() == self.device[1].lower()]
        # The bench's older scripts, where one runs. Their names inside another command, a search or a note, are no run.
        scripts = any(running_script.runs(job, name) for job in jobs.splitlines()
                      for name in ("bench_matrix_iphone.sh", "iphone_beside.py", "iphone_app.py"))
        return bool(others) or scripts

    def facts(self):
        machine = self.check()
        if self.identity: return self.identity
        devices = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_bytes())["devices"]
        for key, d in devices.items():
            if d.get("platform") != "iphone" or d.get("identifier") != machine: continue
            locks = ROOT / "logs/dashboard-job"
            locks.mkdir(parents=True, exist_ok=True)
            try: self.stack.enter_context(locked(locks / (".job.lock." + key), wait=False))
            except ValueError: raise RuntimeError(BUSY) from None
            self.holds.extend(Path(p).expanduser() for p in [d.get("hold"), *d.get("hold_also_check", [])] if p)
            self.holds.append(Path(os.getenv("BENCH_IOS_APPS", ROOT / ".build/ios-apps")) / (key + ".open"))
        if self.busy(): raise RuntimeError(BUSY)
        self.identity = dict(machine=machine, unit=unit(self.device[1]), system=self.system)
        return self.identity

    def installed(self):
        apps = self.info("apps", "--bundle-id", self.bundle)["apps"]
        for a in apps:
            if a["bundleIdentifier"] == self.bundle:
                if not a["url"].rstrip("/").endswith("/BenchmarkAppDDP.app"): raise UnverifiedApp()
                return str(a["bundleVersion"]), sha256(a["url"].encode()).hexdigest()

    def still_installed(self):
        """For an app that should be there: one list without it is asked again, and three in a row say that it is gone."""
        for wait in (0, 1, 3):
            time.sleep(wait)
            if there := self.installed():
                if wait: print("The iPhone listed its apps without this one, then with it.", file=sys.stderr)
                return there

    def stage(self, app, local, prompt, mark, make_room=False, keep_free_gb=None):
        self.check()
        info = plistlib.loads((app / "Info.plist").read_bytes())
        self.bundle, self.number = info["CFBundleIdentifier"], info["CFBundleVersion"]
        # iOS gives each installation its own URL. An older receipt can hold an app that only shared a day and a count.
        key = sha256((self.device[1] + "\0" + self.bundle).encode()).hexdigest()
        receipt = Path.home() / ".cache/edge-llm-bench/iphone" / key
        there = self.installed()
        saved = text(receipt).split()
        began = receipt.with_suffix(".new")      # an install whose answer never came leaves this note
        if there == tuple(saved[:2]): began.unlink(missing_ok=True)
        note = text(began).split()
        if there and len(note) == 2 and note[0] == there[0] and OURS.fullmatch(note[0]) and there != tuple(saved[:2]):
            saved = [*there, note[1]]
            replace_note(receipt, " ".join(saved))
            began.unlink()
        if there and (len(saved) != 3 or tuple(saved[:2]) != there or not OURS.fullmatch(saved[0]) or not re.fullmatch("sha256:[a-f0-9]{64}", saved[2])):
            raise UnverifiedApp()
        if not there or there[0] != self.number or saved[2] != mark:
            receipt.parent.mkdir(parents=True, exist_ok=True)
            replace_note(began, " ".join((self.number, mark)))
            call("device", "install", "app", *self.device, app, timeout=300)
            installed = self.still_installed()
            if not installed or installed == there or installed[0] != self.number:
                raise RuntimeError("The iPhone has the wrong app after install.")
            replace_note(receipt, " ".join((*installed, mark)))
            began.unlink()
            there = installed
        self.installation = there
        self.started = receipt.with_suffix(".started")      # which installation has given a whole reply, also for a later run
        self.fresh = text(self.started) != there[1]
        path = local["file"]
        if set(local) != {"file"}: raise ValueError("Use a model without separate companions on iPhone")
        base, weights, side = fetch._members(path, "mlx" if path.is_dir() else None)
        files = weights + side
        self.files = {}
        names = {}
        for file in files:
            digest = fetch._sum(file)
            names[file.relative_to(base).as_posix()] = digest
            self.files[digest] = file.resolve(strict=True)   # copy the bytes behind Hub cache links
        if not files or path.is_dir() and "config.json" not in names: raise ValueError("Missing model files")
        model = "local/" + sha256(json.dumps(names, sort_keys=True).encode()).hexdigest()
        self.request = dict(files=names, prompt=prompt.read_bytes().decode(),
                            model=dict(id=model, hfRepoId=model, displayName=model, quantization="",
                                       primaryFile="" if path.is_dir() else path.name, hfFilePatterns=[]))
        # The phone knows digests alone. Every file sent from this Mac leaves its name here, for the words on the day it is removed.
        known = receipt.parent / "names.json"
        label = next((p.rsplit("--", 1)[-1] for p in path.parts if p.startswith("models--")), path.name) + " " if path.is_dir() else ""
        with suppress(ValueError, TypeError): self.known = dict(json.loads(text(known) or "{}"))
        self.known.update({digest: label + name for name, digest in names.items()})
        replace_note(known, json.dumps(self.known, sort_keys=True))
        self.reserve = "2 GiB"
        if keep_free_gb is not None:
            if type(keep_free_gb) not in (int, float) or not 2 <= keep_free_gb <= 10**6: raise ValueError("Invalid keep_free_gb")
            self.request["keepFree"] = math.ceil(Decimal(str(keep_free_gb)) * 10**9)
            self.reserve = f"{keep_free_gb} GB"
        if make_room:
            self.request["makeRoom"] = {h:p.stat().st_size for h,p in self.files.items()}
        return dict(file=model, prompt_file=prompt.name)

    def state(self):
        if self.after is not None:
            after, self.after = self.after, None
            return after
        self.check()
        self.before = {}
        return self.before

    def copy(self, direction, source, destination, timeout=60):
        call("device", "copy", direction, *self.device, "--domain-type", "appDataContainer",
             "--domain-identifier", self.bundle, "--source", source, "--destination", destination, timeout=timeout)

    def send(self, proc, reader, path, key, limit):
        """The app reports free bytes and missing hashes on stdout, before loading a model."""
        end, gone = time.monotonic() + min(limit, 120), set()
        while True:
            # A failed app may have reported removals just before it quit.
            stopped = proc.poll() is not None
            pos, line = reader.tell(), reader.readline()
            if not line.endswith(b"\n"):
                if stopped: return
                if time.monotonic() > end: raise RuntimeError("The app did not start in time.")
                reader.seek(pos)
                time.sleep(.1)
            elif line.startswith(b"NEXT_REMOVED "):
                words = line.split()
                if len(words) > 1 and words[1] != key.encode(): continue
                if (not self.on_removed or len(words) != 4 or not re.fullmatch(b"[0-9a-f]{64}", words[2])
                        or not words[3].isdigit() or not 0 < int(words[3]) < 1 << 63 or words[2] in gone):
                    raise RuntimeError("Invalid removal from the iPhone.")
                gone.add(words[2])
                size = int(words[3])
                self.on_removed(words[2].decode(), size)
                self.removed += 1
                self.removed_bytes += size
            elif line.startswith(f"NEXT_READY {key} ".encode()):
                if stopped: return
                _, _, free, missing = line.split(maxsplit=3)
                missing = json.loads(missing)
                if not isinstance(missing, list) or not all(isinstance(h, str) and h in self.files for h in missing):
                    raise RuntimeError("Invalid list of missing files from the iPhone.")
                needed = {h:self.files[h] for h in missing}
                size = sum(p.stat().st_size for p in needed.values()) + self.request.get("keepFree", 2 << 30)
                if int(free) < size: raise RuntimeError(f"The iPhone has {int(free)} bytes free. Need {size} including {self.reserve}.")
                for h, file in needed.items(): self.copy("to", file, "tmp/next-" + h, 3600)
                self.copy("to", path, "tmp/" + key + ".go")
                return

    def start(self, argv, environment, folder, limit):
        if environment or argv[0] != "BenchmarkAppDDP.app": raise ValueError("Remove the environment or prefix for iPhone")
        words = [a for a in argv[1:] if a != "--no-warmup"]
        args = dict(zip(words[::2], words[1::2]))
        if args["--backend"] != self.processor: raise ValueError("The iPhone command names another processor")
        there = self.still_installed()
        if not there: raise RuntimeError("The app is gone from the iPhone. The next run installs it again.")
        if there != self.installation: raise UnverifiedApp()
        model = self.request["model"]
        if "--thinking" in args: model["chatTemplateThinking"] = args["--thinking"] == "true"
        key = str(uuid.uuid4())
        target = "tmp/" + key
        cmd = ["xcrun", "devicectl", "device", "process", "launch", "--console", "--terminate-existing", *self.device,
               self.bundle, "--", *argv[1:], "--next", key]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "request"
            path.write_text(json.dumps(self.request))
            self.copy("to", path, target + ".request")
            log = Path(tmp) / "console"
            self.check()      # the copies took a while, and this launch ends an app of ours that runs
            started = time.monotonic()
            with log.open("wb") as stream, log.open("rb") as reader, sp.Popen(
                    cmd, stdin=sp.DEVNULL, stdout=stream, stderr=sp.STDOUT) as proc:
                try:
                    self.send(proc, reader, path, key, limit)
                    proc.wait(timeout=limit)
                    ended = time.monotonic()
                except sp.TimeoutExpired:
                    raise RuntimeError(f"The app took over {limit:g} seconds.") from None
                finally:
                    if proc.poll() is None:
                        with suppress(RuntimeError): self.copy("to", path, target + ".cancel", 5)
                        proc.terminate()
                        try: proc.wait(timeout=5)
                        except sp.TimeoutExpired: proc.kill()
            error = re.search(r"(?m)^NEXT_ERROR (.+)", log.read_text(errors="replace"))
            if proc.returncode or error:
                raise RuntimeError(error[1] if error else "The iPhone launch failed. " + LOST)
            self.check()
            result = Path(tmp) / "result.json"
            self.copy("from", target + ".json", result)
            try:
                out, before, self.after = results(json.loads(result.read_bytes()), key, args, self.number, model["id"], self.version, self.identity["machine"])
            except (TypeError, KeyError, AttributeError, IndexError, OverflowError):
                raise ValueError("The app returned an incomplete result") from None
            self.before.update(before)
            if self.fresh: replace_note(self.started, self.installation[1])
            self.fresh = False
            return Done(0, out, b"", started, [], ended, False, None)
