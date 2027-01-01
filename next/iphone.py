"""One BenchmarkApp launch on a USB iPhone. Only the app can tell free space and heat."""
from contextlib import ExitStack, suppress
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess as sp
import tempfile
import time
import uuid

import fetch
from places import Done, hold, locked, replace_note, system_text, text

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = "ios-arm64"
LOST = "Connect and unlock the iPhone. Check xcrun devicectl list devices."
BUSY = "Another benchmark holds the iPhone. Wait until it ends."


class UnverifiedApp(RuntimeError):
    retry = False

    def __init__(self):
        super().__init__("iphone.py:1: Another app may use this bundle ID. This Mac cannot verify who installed the app. "
                         "Remove the app from the iPhone by hand and start again, or sign with another profile that uses a different bundle ID.")


def call(*args, timeout=60, result=False):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "answer.json"
        command = ["xcrun", "devicectl", *args]
        if result: command.extend(["--json-output", path])
        try:
            said = sp.check_output(command, timeout=timeout, stdin=sp.DEVNULL, stderr=sp.STDOUT)
            return json.loads(path.read_bytes())["result"] if result else said.decode(errors="replace")
        except (OSError, sp.SubprocessError, ValueError, KeyError, TypeError):
            raise RuntimeError(f"devicectl {' '.join(args[:2])} failed. {LOST}") from None


def looks_like_iphone(name):
    return (re.fullmatch(r"[a-f\d]{8}-(?:[a-f\d]{16}|(?:[a-f\d]{4}-){3}[a-f\d]{12})", name, re.I)
            or "iphone" in name.lower() or name.startswith("ios:") or " " in name)


def find(name):
    """Match a displayed name, CoreDevice identifier or hardware UDID."""
    apple = looks_like_iphone(name)
    if not apple and not shutil.which("xcrun"): return
    try:
        devices = call("list", "devices", result=True)["devices"]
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


def unit(udid):
    return sha256(udid.encode()).hexdigest()[:10]


def state(heat):
    if heat not in ("nominal", "fair", "serious", "critical"): raise ValueError("Missing iPhone thermal state")
    return dict(thermal=heat, warm=None if heat == "nominal" else f"iPhone heat is {heat}.", others=False)


def results(rows, key, args, number, model, version, machine):
    """Check every pass against this launch before handing any of them to engines.reads."""
    if not isinstance(rows, list) or len(rows) != int(args.get("--replies", 1)):
        raise ValueError("The app did not return every reply")
    runtime = args["--runtime"]
    arm = runtime + ("-cpu" if args["--backend"] == "cpu" else "")
    default = "template-default" if runtime == "llama.cpp" else None
    thinking = {"true": True, "false": False, None: default}[args.get("--thinking")]
    context = None
    out = bytearray()
    for i, row in enumerate(rows, 1):
        m, device = row["metrics"], row["device"]
        if (row["task"] != key or row["runtime"] != arm or row["engineVersion"] != args["--release"]
                or device["modelIdentifier"] != machine or device["appBuild"] != number or device["systemVersion"] != version
                or row["model"]["id"] != model or row["parameters"]["maxTokens"] != int(args["--tokens"])
                or m["coldRun"] is not (i == 1) or m["stopReason"] not in ("length", "stop")
                or not isinstance(row["outputSample"], str)
                or type(m["generatedTokenCount"]) is not int or type(m["promptTokenCount"]) is not int):
            raise ValueError("The app returned a different or failed run")
        conditions = row.get("conditions", {})
        configured = m["contextTokensConfigured"]
        allocated = conditions.get("contextTokensAllocated") if runtime == "llama.cpp" else configured
        if (type(configured) is not int or configured <= 0 or type(allocated) is not int or allocated < configured
                or "--context" in args and configured != int(args["--context"])
                or context and context != (configured, allocated)):
            raise ValueError("The app did not confirm the context")
        context = configured, allocated
        if runtime == "llama.cpp" and conditions.get("chatTemplate") not in ("jinja", "builtin"):
            raise ValueError("The app did not use a chat template")
        said = conditions.get("thinking")
        if type(said) is not type(thinking) or said != thinking:
            raise ValueError("The app did not confirm the thinking setting")
        state(m["finalThermalState"])
        if m["initialThermalState"] != "nominal": raise RuntimeError("The iPhone is warm. Let it cool.")
        for k in ("promptTokenCount", "generatedTokenCount", "promptTokensPerSecond", "decodeTokensPerSecond",
                  "firstTokenLatencyMS", "totalGenerationTimeSeconds", "memoryPeakDuringDecodeMB"):
            if type(m[k]) not in (int, float) or not 0 < m[k] < math.inf: raise ValueError(f"Invalid {k} from the app")
        row["total_ms"] = m["totalGenerationTimeSeconds"] * 1000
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
        out.extend(f"<<< reply {i} >>>\n{json.dumps(row, allow_nan=False)}\n".encode())
    return bytes(out), state(rows[0]["metrics"]["initialThermalState"]), state(m["finalThermalState"])


class IPhone:
    platform = PLATFORM

    def __init__(self, udid):
        self.device = ["--device", udid]
        self.stack = ExitStack()
        self.system, self.holds, self.identity = None, [], None
        self.after = None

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
        try:
            jobs = sp.check_output(["ps", "-ax", "-o", "command="], text=True, errors="replace", timeout=10)
        except (OSError, sp.SubprocessError):
            raise RuntimeError("Cannot check for another benchmark.") from None
        if any(p.exists() for p in self.holds) or re.search(r"bench_matrix_iphone\.sh|iphone_(beside|app)\.py", jobs):
            raise RuntimeError(BUSY)
        return hw["productType"]

    def idle(self):
        apps = call("device", "info", "processes", *self.device)
        if "BenchmarkApp" in apps: raise RuntimeError(BUSY)
        if not re.search(r"(?m)^\s*\d+\s+/", apps): raise RuntimeError("Cannot check running iPhone apps.")

    def facts(self):
        machine = self.check()
        if self.identity: return self.identity
        self.idle()
        devices = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_bytes())["devices"]
        for key, d in devices.items():
            if d.get("platform") != "iphone" or d.get("identifier") != machine: continue
            locks = ROOT / "logs/dashboard-job"
            locks.mkdir(parents=True, exist_ok=True)
            try: self.stack.enter_context(locked(locks / (".job.lock." + key), wait=False))
            except ValueError: raise RuntimeError(BUSY) from None
            self.holds.extend(Path(p).expanduser() for p in [d.get("hold"), *d.get("hold_also_check", [])] if p)
            self.holds.append(Path(os.getenv("BENCH_IOS_APPS", ROOT / ".build/ios-apps")) / (key + ".open"))
        if any(p.exists() for p in self.holds): raise RuntimeError(BUSY)
        self.identity = dict(machine=machine, unit=unit(self.device[1]), system=self.system)
        return self.identity

    def installed(self):
        apps = self.info("apps", "--bundle-id", self.bundle)["apps"]
        for a in apps:
            if a["bundleIdentifier"] == self.bundle:
                if not a["url"].rstrip("/").endswith("/BenchmarkAppDDP.app"): raise UnverifiedApp()
                return str(a["bundleVersion"]), sha256(a["url"].encode()).hexdigest()

    def stage(self, app, local, prompt, mark):
        self.check()
        self.idle()
        info = plistlib.loads((app / "Info.plist").read_bytes())
        self.bundle, self.number = info["CFBundleIdentifier"], info["CFBundleVersion"]
        # iOS gives each installation its own URL. Build numbers can repeat across caches.
        key = sha256((self.device[1] + "\0" + self.bundle).encode()).hexdigest()
        receipt = Path.home() / ".cache/edge-llm-bench/iphone" / key
        there = self.installed()
        saved = text(receipt).split()
        if there and (len(saved) != 3 or tuple(saved[:2]) != there or not re.fullmatch("sha256:[a-f0-9]{64}", saved[2])):
            raise UnverifiedApp()
        if not there or there[0] != self.number or saved[2] != mark:
            receipt.parent.mkdir(parents=True, exist_ok=True)
            call("device", "install", "app", *self.device, app, timeout=300)
            installed = self.installed()
            if not installed or installed == there or installed[0] != self.number:
                raise RuntimeError("The iPhone has the wrong app after install.")
            replace_note(receipt, " ".join((*installed, mark)))
            there = installed
        self.installation = there
        path = local["file"]
        if set(local) != {"file"}: raise ValueError("Use a model without separate companions on iPhone")
        base, weights, side = fetch._members(path)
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
        return dict(file=model, prompt_file=prompt.name)

    def state(self):
        if self.after is not None:
            after, self.after = self.after, None
            return after
        self.check()
        self.idle()
        self.before = {}
        return self.before

    def copy(self, direction, source, destination, timeout=60):
        call("device", "copy", direction, *self.device, "--domain-type", "appDataContainer",
             "--domain-identifier", self.bundle, "--source", source, "--destination", destination, timeout=timeout)

    def send(self, proc, reader, path, key, limit):
        """The app reports free bytes and missing hashes on stdout, before loading a model."""
        end = time.monotonic() + min(limit, 120)
        while proc.poll() is None:
            if time.monotonic() > end: raise RuntimeError("The app did not start in time.")
            pos, line = reader.tell(), reader.readline()
            if not line.endswith(b"\n"):
                reader.seek(pos)
                time.sleep(.1)
            elif line.startswith(f"NEXT_READY {key} ".encode()):
                _, _, free, missing = line.split(maxsplit=3)
                needed = {h:self.files[h] for h in json.loads(missing)}
                size = sum(p.stat().st_size for p in needed.values()) + (2 << 30)
                if int(free) < size: raise RuntimeError(f"The iPhone has {int(free)} bytes free. Need {size} including 2 GiB.")
                for h, file in needed.items(): self.copy("to", file, "tmp/next-" + h, 3600)
                self.copy("to", path, "tmp/" + key + ".go")
                return

    def start(self, argv, environment, folder, limit):
        if environment or argv[0] != "BenchmarkAppDDP.app": raise ValueError("Remove the environment or prefix for iPhone")
        words = [a for a in argv[1:] if a != "--no-warmup"]
        args = dict(zip(words[::2], words[1::2]))
        if args["--backend"] != self.processor: raise ValueError("The iPhone command names another processor")
        if self.installed() != self.installation: raise UnverifiedApp()
        model = self.request["model"]
        if "--thinking" in args: model["chatTemplateThinking"] = args["--thinking"] == "true"
        key = str(uuid.uuid4())
        target = "tmp/" + key
        cmd = ["xcrun", "devicectl", "device", "process", "launch", "--console", *self.device,
               self.bundle, "--", *argv[1:], "--next", key]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "request"
            path.write_text(json.dumps(self.request))
            self.copy("to", path, target + ".request")
            log = Path(tmp) / "console"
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
            return Done(0, out, b"", started, [], ended, False, None)
