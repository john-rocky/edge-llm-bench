"""Check engine entries, build one launch and read its output."""

import argparse
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import get_close_matches
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shlex
from subprocess import list2cmdline
import sys
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
PLATFORMS = "mac-arm64 mac-x64 linux-x64 linux-arm64 windows-x64 windows-arm64 android-arm64 ios-arm64".split()
OVERRIDES = "native run processors settings fixed reads replies version releases warm_up defaults cannot_load".split()
FIELDS = "id every runtime label kinds file_names by_file programs runner also release_texts counted_apart system_release no_file optional".split() + OVERRIDES    # also, release_texts: what old records write
COMES = {"archive", "python", "built_from"}
PROGRAM = ["archive", "python", "extras", "built_from", "program", "beside", "environment"]
OF_A_BUILD = PROGRAM + [k for k in OVERRIDES if k != "releases"]    # the builds of one release come from one place
PLACES = "program python programs folder file cache prompt_file prompt chat_file chat tokens prompt_tokens threads release draft tokenizer".split()
SLOT = re.compile(r"\{([\w.-]+)\}")


@dataclass
class Engines:
    entries: dict = field(default_factory=dict)
    faults: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def string(value):
    return isinstance(value, str) and bool(value.strip())


def android_driver(spec):
    """The GenAI AAR needs a second archive and a locally built executable."""
    if spec.get("archive") == "onnxruntime-genai-android-{release}.aar":
        if __package__:
            from .programs import ortgenai_android
        else:
            from programs import ortgenai_android
        return ortgenai_android


def same_program(a, b, facts=("program", "runner")):
    """The release names a program or package. The watch also records the driver and runner, when known."""
    x, y = ((n.get("watch") or {}).get("way") or {} for n in (a, b))
    return a.get("program") == b.get("program") and all(
        x[k] == y[k] for k in facts if k in x and k in y)


def variant_settings(program, settings):
    """The Android driver's companion is part of the release, not a choice of program."""
    if program == "ortgenai_run" and re.fullmatch(r"ort[0-9]+\.[0-9]+\.[0-9]+", str(settings.get("build"))):
        return {k:v for k,v in settings.items() if k != "build"}
    return settings


def settings_alike(a, b):
    """Two programs say only some of their settings. Where nobody set the sampler the file's own counts, and some programs write out what it is."""
    def unset(sampler):
        return sampler in ("engine-default", "as the file or the engine sets it") or str(sampler).startswith("model file: ")
    return all(a[k] == b[k] or k == "sampler" and unset(a[k]) and unset(b[k]) for k in a.keys() & b.keys())


def has_sets(spec):
    return len(packages(spec)) > 1 or bool(android_driver(spec))


def packages(spec):
    """The first package gives the release its name."""
    if "built_from" in spec:
        code = spec["built_from"]
        sizes = (1, 2) if isinstance(code, dict) and code.get("folder") == "iphone" else (2,)
        if not isinstance(code, dict) or not isinstance(code.get("packages"), dict) or len(code["packages"]) not in sizes:
            raise ValueError("Give built_from the engine and its companion package in that order")
        return list(code["packages"])
    names = spec.get("python", [])
    return names if isinstance(names, list) else [names]


def source_folder(name):
    if string(name) and re.fullmatch(r"[\w-][\w.-]*", name):
        folder = HERE / "programs" / name
        maker = folder / "make.py"
        if maker.is_file() and maker.resolve() == maker:
            return folder


def runtime_of(book, key):
    return book.get("runtimes", {}).get(key, {}).get("runtime", key)


def accepts(entry, file, platform=""):
    """Some exports of the same kind require different programs."""
    if file["kind"] not in entry["kinds"]: return False
    if entry.get("id") in ("executorch", "executorch-mlx"):
        name = basename(file)
        model, export = executorch_family(file.get("model", "")), executorch_family(name)
        if model and export and model != export: return False
        if (model or export) == "gemma4" and ("-mlx-" in name.lower() or platform.startswith("linux-")): return False
    return matches_file(entry, file)


def executorch_family(name):
    if re.search("gemma-?4", name, re.I): return "gemma4"
    if re.search("qwen", name, re.I): return "qwen"


def basename(file):
    path = file["from"]
    return Path(unquote(urlsplit(path).path) if path.startswith("https:") else path).name


def matches_file(rule, file):
    if "file_names" not in rule: return True
    name = basename(file)
    if rule.get("program") in ("gemma4_e2e_runner", "llama_main") and executorch_family(file.get("model", "")):
        name = file["model"]
    return bool(re.fullmatch(rule["file_names"], name))


def merge(line, key, value, where):
    if isinstance(value, dict) and isinstance(line.get(key, {}), dict):
        into = line.setdefault(key, {})
        if where=="tasks" and value.get("family")=="native" and into:
            # A program that supplies its own tokens leaves the text empty.
            if not value["text"]: value = dict(value,text=into["text"])
            if not into["text"]: into["text"] = value["text"]
        for field, part in value.items():
            merge(into, field, part, f"{where} {key}")
    elif line.setdefault(key, value) != value or type(line[key]) is not type(value):
        raise ValueError(f"The plans disagree about {where} {key}.")


def file_rule(entry, file):
    return next((rule for rule in choices(entry.get("by_file", [])) if matches_file(rule, file)), None)


def for_plan(entry, files):
    """Keep the other program in a saved plan only when one of the files uses it."""
    if "by_file" in entry and not any(file_rule(entry, f) for f in files):
        return {k:v for k,v in entry.items() if k != "by_file"}
    return entry


def for_file(entry, file, tag, several=None):
    """The program beside the usual one uses the same archive, defaults and release order."""
    other = file_rule(entry, file)
    if not other: return entry
    name = other["program"]
    own = dict(entry, run=other.get("run", entry["run"]), reads=other.get("reads", entry["reads"]))
    replies = other.get("replies")
    if replies and several is None:
        first = replies["from"]
        if isinstance(first, dict): first = first[next(iter(entry["programs"]))]
        several = release_number(tag) >= release_number(first)
    if replies and several:
        own["replies"] = replies
        name = replies["program"]
    else:
        own.pop("replies", None)
    own["programs"] = {host:dict(spec, program=name) for host,spec in entry["programs"].items()}
    return own


def for_row(lines, platform, q):
    entry = on(lines["runtimes"][q["runtime"]], platform, q["settings"].get("build"))
    if "by_file" not in entry: return entry
    return for_file(entry, lines["files"][q["file"]], q["release"], q.get("replies", 1) > 1)


def program_name(entry, path):
    # The several-pass executable repeats the same runner. Its path and digest identify the binary.
    for other in choices(entry.get("by_file", [])):
        if Path(path).name == other.get("replies", {}).get("program"):
            return other["program"]
    return next((Path(word).name for word in entry.get("run", ()) if word.startswith("{programs}/")), Path(path).name)


def counted_by(entry, spec):
    if "runtime" in entry:
        return entry["id"]
    return next((p for p in packages(spec) if p in entry.get("counted_apart", ())), None)


def package_name(name):
    return re.sub("[-_.]+", "-", name).lower()


def package_versions(pairs):
    """Keep one version per package, however the name was spelled."""
    found = {}
    for name, version in pairs:
        key = package_name(name)
        if found.setdefault(key, version) != version:
            raise ValueError(f"Both {key} {found[key]} and {key} {version} are named.")
    return found


def on(entry, platform, build=None):
    """The entry as it is on this platform, with the program of one build of the release: None = the platform's own.
    Whole fields are replaced, so another platform's switches and reads cannot leak in."""
    spec = entry.get("programs", {}).get(platform)
    if spec is None:
        return entry
    if build not in (None, spec.get("build")):
        own = spec.get("builds", {}).get(build)
        if own is None and (driver := android_driver(spec)) and string(build) and re.fullmatch("ort" + driver.FINAL, build):
            own = {}       # The release selects its library. The command stays the same.
        if own is None:
            others = [name for name in (spec.get("build"), *spec.get("builds", {})) if name]
            raise ValueError(f"{entry['id']} has no build {build} for {platform}. It has: {', '.join(others) or 'one program without a name'}")
        # A path of this computer is no part of the archive that the other builds come in.
        replace = not COMES.intersection(own) and Path(own.get("program", "")).expanduser().is_absolute()
        spec = {**{k: v for k, v in spec.items() if k != "builds" and not (replace and k in COMES)}, **own, "build": build}
    if platform == "ios-arm64":
        entry = {k:v for k,v in entry.items() if k not in ("native", "version")}
    overrides = {key: spec[key] for key in OVERRIDES if key in spec}
    return {**entry, **overrides, "programs": {platform: spec}}


def for_task(entry, task):
    if task.get("family") != "native":
        return entry
    reads = {k:v for k,v in entry["reads"].items() if k != "reply"}
    mode = entry["native"]
    if isinstance(mode, list):
        return dict(entry, run=mode, reads=reads, settings={})
    entry = {**entry, "settings":{}, "reads":reads, **mode}
    if "ios-arm64" in entry.get("programs", {}):
        # A fixed-count call has an outside clock and a peak that includes loading.
        reads.pop("total_ms", None)
        reads["memory_mb"] = {"json": "metrics.memoryPeakMB"}
        if "context" not in entry["settings"]:
            reads.pop("context_tokens", None)
    if devices := mode.get("llama_bench"):
        build = next(iter(entry["programs"].values())).get("build")
        processors = {}
        for cpu, spec in entry["processors"].items():
            device = devices.get(build, devices.get(cpu))
            if not device: raise ValueError(f"No llama-bench device for {build} on {cpu}.")
            add = [] if device == "auto" else ["--device", device, "-ngl", "0" if device == "none" else "99"]
            if device == "HTP0": add += ["-ub", "1024"]
            processors[cpu] = dict(spec, add=add, device=device, prepare=False)
            processors[cpu].pop("proof", None)   # The JSON tests prove the device.
        entry.update(processors=processors, fixed={"sampler":"n/a (llama-bench)"},
                     replies={"add":[], "anew":"Separate tests. Each decode starts at the requested prompt depth; with a rest before each, the first starts one token earlier, so the next prompt is read anew."},
                     reads={k:reads[k] for k in ("prefill_tps", "decode_tps")})
    return entry


def processors_of(entry):
    """What an engine computes on. One that another program measures has no words for it, and says it beside its names in that program's records."""
    also = entry.get("also") if entry.get("runner") else None
    elsewhere = dict.fromkeys(p for p in also.values() if isinstance(p, str)) if isinstance(also, dict) else ()
    return list(entry.get("processors") or elsewhere or ["cpu"])


def ways(entry, platform, build=None):
    """[(processor, build)]: what the platform's own program computes on, then each other build; one alone when it is named."""
    spec = entry.get("programs", {}).get(platform, {})
    names = [spec.get("build"), *spec.get("builds", {})] if build is None else [build]
    return [(processor, name) for name in names for processor in processors_of(on(entry, platform, name))]


def release_number(tag):
    """Local builds follow every numbered release, even when their names contain digits."""
    return tuple(map(int, re.findall(r"\d+", tag))) if string(tag) and re.fullmatch(r"[bv]?\d+(?:\.\d+)*", tag) else (math.inf,)


def not_after(tag, last):
    """Whether a release is the last one or an earlier one. The last one stands for all that begin like it: v0.20 for v0.20.2."""
    last = release_number(last)
    return release_number(tag)[:len(last)] <= last


def choices(value):
    return value if isinstance(value, list) else [value]


def default_error(row, runtimes=None, inherited=None, night=False):
    if "every" in row and (type(row["every"]) is not int or row["every"] < 1):
        return "every needs a positive whole number of days."
    known = row.get("settings", inherited or {})
    for field in ("programs", "builds"):
        for spec in row[field].values() if isinstance(row.get(field), dict) else ():
            if isinstance(spec, dict) and (why := default_error(spec, inherited=known)):
                return why
    rules = row.get("defaults", [])
    names = {"processor", "model", "build"} | ({"runtime"} if runtimes is not None else set())
    if night: names.update(("task", "bits", "file"))
    for rule in rules if isinstance(rules, list) else [None]:
        if not isinstance(rule, dict) or rule.keys() - {"when", "set"}:
            return f"Each defaults rule requires set and optionally accepts when. Received {rule!r}."
        when, put = rule.get("when", {}), rule.get("set", {} if night else None)
        if not isinstance(when, dict) or not isinstance(put, dict) or not put and "set" in rule:
            return "defaults needs an object for when and a nonempty set."
        for key, value in when.items():
            if key in ("from", "through"):
                if release_number(value) == (math.inf,):
                    return f"defaults needs a numbered release for {key}."
            elif key not in names or not choices(value) or not all(map(string, choices(value))):
                return f"defaults has an invalid condition {key}={value!r}."
        targets = [known] if runtimes is None else [r.get("settings", {}) for k, r in runtimes.items() if k in choices(when.get("runtime", k))]
        for key, value in put.items():
            if key == "environment":
                valid = isinstance(value, dict) and value and all(k.isidentifier() and k.isupper() and (v is None or string(v)) for k, v in value.items())
            elif key == "before":
                valid = value is None or isinstance(value, list) and value and all(map(string, value))
            elif key == "build":
                valid = value is None or string(value)
            else:
                valid = not isinstance(value, (list, dict)) and (any if night else all)(isinstance(t, dict) and t.get(key) for t in targets)
            if not valid:
                return f"defaults cannot set {key} to {value!r}."


def matches(when, here, parent=None):
    return all(here[k] in choices(when[k]) or k == "runtime" and parent in choices(when[k])
               for k in here.keys() & when.keys())


def in_range(when, tag):
    return release_number(when.get("from", "0")) <= release_number(tag) and not_after(tag, when.get("through"))


def defaults(entry, machine, processor, build, model, tag):
    """Resolve launch defaults. When tag is Ellipsis, defer settings that depend on the release."""
    here = dict(runtime=entry["id"], processor=processor, build=build, model=model)
    result = {}
    for line in (entry, machine):
        if line is machine and "threads" in machine:
            result["threads"] = machine["threads"]
        for rule in line.get("defaults", []):
            when, put = rule.get("when", {}), rule["set"]
            if not matches(when, here, entry.get("runtime")):
                continue
            if tag is ... and ("through" in when or "from" in when):
                for key in put:
                    result.pop(key, None)
            elif in_range(when, tag):
                result.update(put)
                result.update(result.pop("environment", {}))
    if result.get("before"):
        result["before"] = shlex.join(result["before"])
    return result


def windows(words):
    def quoted(word):
        text = list2cmdline([word])
        if text.startswith('"') or not re.search(r"[&|<>^()]", text):
            return text
        return '"' + text + text[len(text.rstrip("\\")):] + '"'
    return " ".join(map(quoted, words))


# one line that a person can paste into the shell of this system
join = windows if os.name == "nt" else shlex.join


def words_of(text):
    """The words that shlex.join put into one line. A backslash stands for itself, as in the paths of Windows."""
    line = shlex.shlex(text or "", posix=True)
    line.whitespace_split, line.escape, line.commenters = True, "", ""
    try:
        return list(line)
    except ValueError:
        raise ValueError(f"{text} has an open quote. Put the whole word between quotes of the other kind") from None


def faults_of(entry, place, source=""):
    """The source, when available, puts each message on its field's line."""
    faults = []

    def fault(path, message):
        offset = 0
        for key in path.split("."):
            match = re.search(re.escape(json.dumps(key)) + r"\s*:", source[offset:])
            if match:
                offset += match.end()
        line = source.count("\n", 0, offset) + 1
        where = place if re.search(r":\d+$", str(place)) else f"{place}:{line}"
        faults.append(f"{where}: {path or 'entry'}: {message}")

    def names(obj, allowed, prefix=""):
        for key in obj:
            if key not in allowed:
                near = get_close_matches(key, allowed, n=1)
                fault(prefix + key, f"did you mean {near[0]}?" if near else f"unknown field. Remove {key}.")

    def template(path, word, allowed=PLACES):
        if not string(word):
            fault(path, 'expected text, for example "{file}".')
            return
        for name in SLOT.findall(word):
            if name not in allowed:
                near = get_close_matches(name, allowed, 1) or allowed
                tip = f"Try {{{near[0]}}}." if near else "Write a plain path without the archive's top folder."
                fault(path, f"nothing fills {{{name}}}. {tip}")

    def arguments(path, words, allowed=PLACES, required=False):
        if not isinstance(words, list) or (required and not words):
            issue = "missing command" if required and words is None else "expected arguments"
            fault(path, issue + '. Try ["{program}", "{file}"].')
        else:
            for word in words:
                template(path, word, allowed)

    def platform_of(platform, spec):
        path = "programs." + platform
        if platform not in PLATFORMS:
            fault(path, 'unknown platform. Try "linux-x64".')
        program(path, spec, PROGRAM + ["build", "builds"] + OVERRIDES)
        if isinstance(spec, dict):
            if "build" in spec and not string(spec["build"]):
                fault(path + ".build", 'expected a name like "cpu".')
            for build, own in items(spec, "builds", path + "."):
                if build in ("", spec.get("build")):
                    fault(f"{path}.builds.{build}", "this name is empty or the platform's own program has it. Take another one.")
                program(f"{path}.builds.{build}", own, OF_A_BUILD, spec.get("program"))     # a build says only what differs

    def program(path, spec, allowed, inherited=None):
        if not isinstance(spec, dict):
            fault(path, 'use {"program": "/bin/example-engine"}.')
            return
        fields(spec, path + ".")
        names(spec, allowed, path + ".")
        if not string(spec.get("program", inherited)):
            fault(path + ".program", 'missing program. Try "bin/example-engine".')
        elif "program" in spec:
            template(path + ".program", spec["program"], [])
        beside = spec.get("beside", [])
        if not isinstance(beside, list) or any(not string(n) or not re.fullmatch(r"[\w-][\w.-]*", n) for n in beside):
            fault(path + ".beside", "give a list of file names beside the program.")
        if spec.get("archive") == []:
            fault(path + ".archive", 'expected a name like "example-{release}.zip".')
        for kind in ("archive", "python"):
            value = spec.get(kind, [])
            for word in value if isinstance(value, list) else [value]:
                template(path + "." + kind, word, ["release"])
        if isinstance(group := spec.get("python"), list):
            source = spec.get("releases", entry.get("releases"))
            if isinstance(source, dict): source = source.get("from")
            if (not group or any(not string(p) or not re.fullmatch(r"[\w.-]+", p) for p in group)
                    or len(set(map(package_name, group))) != len(group) or source != "pypi:" + group[0]):
                fault(path + ".python", 'name each package once, starting with the one in "releases". Try ["example", "example-tool"] with "pypi:example".')
        for name, words in items(spec, "extras", path + "."):
            if name not in packages(spec) or not isinstance(words, list) or not words or any(not string(w) or not re.fullmatch(r"[\w.-]+", w) for w in words):
                fault(f"{path}.extras.{name}", 'name the extras of a package in "python", like {"example-tool": ["cuda"]}.')
        if "built_from" in spec:
            code = spec["built_from"] if isinstance(spec["built_from"], dict) else {}
            sources = code.get("packages") if isinstance(code.get("packages"), dict) else {}
            source = spec.get("releases", entry.get("releases"))
            if isinstance(source, dict): source = source.get("from")
            product = Path(str(spec.get("program", inherited)))
            names(code, ["folder", "packages", "macos", "pinned", "hosted"], path + ".built_from.")
            if "hosted" in code and not (string(code["hosted"]) and code.get("folder") == "mlx_swift" and
                                         re.fullmatch(r"github:[\w.-]+/[\w.-]+:[\w.-]+", code["hosted"])):
                fault(path + ".built_from.hosted", 'name a release of this repository with finished MLX Swift programs, like "github:owner/repository:tag".')
            if type(code.get("pinned", False)) is not bool:
                fault(path + ".built_from.pinned", "use true or false.")
            if path == "programs.ios-arm64":
                expected = [entry.get("id")]
                if expected == ["mlx-swift"]: expected.append("mlx-swift-lm")
                valid = (code.get("folder") == "iphone" and "macos" not in code and list(sources) == expected
                         and str(product) == "BenchmarkAppDDP.app" and ("archive" in spec) == (expected == ["llama.cpp"]))
                hint = "Use the iphone folder and the engine's GitHub packages."
            else:
                valid = ("archive" not in spec and len(sources) == 2 and code.get("folder") != "iphone"
                         and source_folder(code.get("folder")) and string(code.get("macos"))
                         and re.fullmatch(r"\d+\.\d+", code["macos"]))
                hint = "Give a folder in next/programs with make.py, a macOS version and two GitHub packages starting with the release source."
            if (not valid or "python" in spec or product.is_absolute() or ".." in product.parts or str(product).startswith("~")
                    or next(iter(sources.values())) != source
                    or any(not re.fullmatch(r"[\w-][\w.-]*", k) or not re.fullmatch(r"github:[\w.-]+/[\w.-]+", str(v))
                           for k,v in sources.items())):
                fault(path + ".built_from", hint)
        for var, word in items(spec, "environment", path + "."):
            template(path + ".environment." + var, word)

    def expression(path, pattern):
        if isinstance(pattern, list):       # the first that finds something
            for n, one in enumerate(pattern):
                expression(f"{path}.{n}", one)
            if not pattern:
                fault(path, 'use a rule like "rate=([0-9.]+)", or a list of rules of which the first that finds something counts.')
            return
        if isinstance(pattern, dict):
            if "json" in pattern:
                names(pattern, ["json"], path + ".")
                if not string(pattern["json"]) or not all(pattern["json"].split(".")):
                    fault(path + ".json", 'use a field path like "timings.first_ms".')
                return
            names(pattern, ["find", "times", "plus"], path + ".")
            factor = pattern.get("times", 1)
            if type(factor) not in (int, float) or not 0 < factor < math.inf:
                fault(path + ".times", "use a positive factor like 1000.")
            if type(pattern.get("plus", 0)) not in (int, float) or not math.isfinite(pattern.get("plus", 0)):
                fault(path + ".plus", "use a number to add, like 1 for a program that does not count the first token.")
            pattern = pattern.get("find")
            path += ".find"
        regex(path, pattern, capture=True)

    def regex(path, pattern, capture=0, tip='Try "b[0-9]+".'):
        example = [tip, 'Use one group like "rate=([0-9.]+)".', 'Use two groups like "([0-9]+) tokens at ([0-9.]+)/s".'][capture]
        if not string(pattern):
            fault(path, "missing expression. " + example)
            return
        try:
            groups = re.compile(pattern).groups
        except (re.error, OverflowError, RecursionError) as exc:
            fault(path, f"invalid expression ({exc}). {example}")
        else:
            if capture and groups != capture:
                fault(path, f"expected exactly {('one group', 'two groups')[capture - 1]}, found {groups}. {example}")

    def fields(row, prefix=""):
        if "native" in row:
            path, mode = prefix + "native", row["native"]
            if isinstance(mode, dict):
                names(mode, ["run", "settings", "replies", "llama_bench", "benchmark_info"], path + ".")
                fields(mode, path + ".")
                if "run" not in mode: fault(path, "missing run.")
                if "llama_bench" in mode:
                    bench = mode["llama_bench"]
                    if not isinstance(bench, dict) or bench.get("program") not in ("llama-bench", "llama-bench.exe"):
                        fault(path, "give the program and devices for llama-bench.")
                if "benchmark_info" in mode and "replies" not in mode:
                    fault(path, "give replies to read each BenchmarkInfo.")
            else:
                arguments(path, mode, required=True)
        if "releases" in row:
            path, spec = prefix + "releases", row["releases"]
            if isinstance(spec, dict):
                names(spec, ["from", "names", "early"], path + ".")
                if "names" in spec:
                    regex(path + ".names", spec["names"])
                if type(spec.get("early", False)) is not bool:
                    fault(path + ".early", "use true or false.")
                path, spec = path + ".from", spec.get("from")
            if not string(spec) or not re.fullmatch(r"github:[^/\s]+/[^/\s]+|pypi:[\w.-]+", spec):
                fault(path, 'use "github:ORG/example-engine" or "pypi:example-engine".')
        for n, line in enumerate(row.get("release_texts", []) if isinstance(row.get("release_texts", []), list) else [None]):
            path = f"{prefix}release_texts.{n}"
            if not isinstance(line, dict) or not string(line.get("build")):
                fault(path, 'use {"names": "(b[0-9]+)-win-cuda.*", "build": "cuda"}.')
            else:
                names(line, ["names", "build"], path + ".")
                regex(path + ".names", line.get("names"), capture=True)
        if "cannot_load" in row:
            regex(prefix + "cannot_load", row["cannot_load"], tip='Give what the program says of a model that it cannot load, like "Model type .+ not supported".')
        if type(row.get("warm_up", False)) is not bool:
            fault(prefix + "warm_up", "use true or false.")
        if "replies" in row:
            path, spec = prefix + "replies", row["replies"]
            if not isinstance(spec, dict):
                fault(path, "use an object with add, each and anew.")
            else:
                allowed = ["add", "each", "anew", "only"]
                if prefix.startswith("by_file."):
                    allowed += ["program", "from", "default"]
                    if not string(spec.get("program")) or not re.fullmatch(r"[\w-][\w.-]*", spec["program"]):
                        fault(path + ".program", "give a file name beside the program.")
                    first = spec.get("from")
                    if isinstance(first, dict):
                        hosts = entry.get("programs")
                        if (not isinstance(hosts, dict) or not hosts.keys() <= first.keys() <= set(PLATFORMS)
                                or any(release_number(t) == (math.inf,) for t in first.values())):
                            fault(path + ".from", "give the first release for each platform.")
                    elif release_number(first) == (math.inf,):
                        fault(path + ".from", "give the first release with this program.")
                    if type(spec.get("default", 1)) is not int or spec.get("default", 1) < 1:
                        fault(path + ".default", "give a positive number of replies.")
                names(spec, allowed, path + ".")
                only = spec.get("only", [])
                if not isinstance(only, list) or not all(string(name) and name in row.get("settings", {}) for name in only):
                    fault(path + ".only", 'name settings of this entry, like ["rest"].')
                words = spec.get("add")
                if not isinstance(words, list) or not any(string(w) and "{value}" in w for w in words):
                    fault(path + ".add", 'use arguments with {value}, like ["--replies", "{value}"].')
                else:
                    arguments(path + ".add", words, PLACES + ["value"])
                regex(path + ".each", spec.get("each"), tip='Try "^<<< reply [0-9]+ >>>$".')
                if not string(spec.get("anew")):
                    fault(path + ".anew", 'say how each question starts afresh, for example "a new conversation each time".')
        if "version" in row:
            path, version = prefix + "version", row["version"]
            if not isinstance(version, dict):
                fault(path, 'use {"run": ["{program}", "--version"], "read": "version ([0-9.]+)"}.')
            else:
                names(version, ["run", "read"], path + ".")
                arguments(path + ".run", version.get("run"), required=True)
                regex(path + ".read", version.get("read"), capture=True)
        if not prefix or "run" in row:
            arguments(prefix + "run", row.get("run"), required=True)
        for name, rule in items(row, "reads", prefix):
            if name in ("start_to_reply_ms", "start_to_end_ms"):
                fault(prefix + "reads." + name, 'the clock outside the program gives this. Use "ttft_ms" for its own first token, "total_ms" for its own whole time.')
            if name == "first_token":
                path = prefix + "reads.first_token"
                if not isinstance(rule, dict) or not {"first", "ended"} <= rule.keys():
                    fault(path, 'use {"first": ..., "ended": ...}, the seconds from the question to the first token and to the end of the reply.')
                    continue
                names(rule, ["began", "asked", "first", "ended", "again"], path + ".")
                if "began" in rule and "asked" not in rule:
                    fault(path + ".asked", "a clock that began earlier needs the time of the question on it.")
                for part, one in rule.items():
                    regex(path + ".again", one, capture=2) if part == "again" else expression(f"{path}.{part}", one)
            elif name == "outside" and (not isinstance(rule, dict) or "json" not in rule):
                fault(prefix + "reads.outside", 'use a JSON field like {"json": "outside"} for the clock around the engine.')
            elif name == "reply" and isinstance(rule, list):
                fault(prefix + "reads.reply", 'use one rule, or "stdout". The clock follows the place of the reply.')
            elif name in ("prefill_tps", "decode_tps") and isinstance(rule, dict) and rule.keys() == {"per_ms"}:
                expression(prefix + "reads." + name + ".per_ms", rule["per_ms"])
            elif name in ("ttft_ms", "total_ms") and isinstance(rule, dict) and rule.keys() == {"sum"} and isinstance(rule["sum"], list):
                expression(prefix + "reads." + name + ".sum", rule["sum"])
            elif name != "reply" or rule != "stdout":
                expression(prefix + "reads." + name, rule)
        for name, words in items(row, "settings", prefix):
            path = prefix + "settings." + name
            if isinstance(words, dict):
                # A switch says both ways, else its default would be believed.
                both = ("on", "off") if "on" in words or "off" in words or not words else ()
                for value in {**dict.fromkeys(both), **words}:
                    arguments(f"{path}.{value}", words.get(value), PLACES + ["value"])
            else:
                arguments(path, words, PLACES + ["value"], required=True)
        if not isinstance(row.get("fixed", {}), dict):
            fault(prefix + "fixed", 'expected an object like {"sampler": "greedy"}.')
        for name, spec in items(row, "processors", prefix):
            path = prefix + "processors." + name
            if isinstance(spec, dict):
                names(spec, ["add", "proof", "prepare", "chip", "environment", "held", "seen"], path + ".")
                for where, why in items(spec, "held", path + "."):
                    if not string(why):
                        fault(f"{path}.held.{where}", "say in words why it is not measured there.")
                seen = spec.get("seen", [])
                if not isinstance(seen, list) or not all(isinstance(where, str) and where.startswith("windows-") for where in seen) or seen and name != "gpu":
                    fault(path + ".seen", 'only a GPU has it, as a list of Windows platforms like ["windows-x64"].')
                for var, word in items(spec, "environment", path + "."):
                    template(path + ".environment." + var, word)
                if type(spec.get("prepare", False)) is not bool:
                    fault(path + ".prepare", "use true or false.")
                if "proof" in spec:
                    regex(path + ".proof", spec["proof"], tip="Use words the program prints.")
                if "chip" in spec:
                    regex(path + ".chip", spec["chip"], tip='Try "^SM[0-9]", or leave it out for every chip.')
                path, spec = path + ".add", spec.get("add", [])
            arguments(path, spec)

    def items(row, key, prefix=""):
        if key not in row and (prefix or key in ("processors", "settings")):
            return ()
        obj = row.get(key)
        if isinstance(obj, dict) and (obj or key in ("settings", "environment")):
            return obj.items()
        example = {"programs": '{"linux-x64": {"program": "/bin/example-engine"}}',
                   "environment": '{"LD_LIBRARY_PATH": "{folder}"}', "settings": '{"threads": ["-t", "{value}"]}',
                   "reads": '{"reply": "stdout"}',
                   "builds": '{"cuda": {"archive": "example-{release}-cuda.zip"}}'}.get(key, '{"cpu": []}')
        fault(prefix + key, ("missing. Use " if key not in row else "expected an object like ") + example + ".")
        return ()

    if not isinstance(entry, dict):
        fault("", 'expected an object starting with {"id": "example-engine"}.')
        return faults
    if why := default_error(entry):
        fault("defaults", why)
    names(entry, FIELDS)
    for key in ("system_release", "optional"):
        if type(entry.get(key, False)) is not bool:
            fault(key, "use true or false.")
    for key, example in (("id", "example-engine"), ("label", "Example engine")):
        if not string(entry.get(key)):
            fault(key, f'missing or empty. Try "{key}": "{example}".')
    if not string(entry.get("no_file", "-")):
        fault("no_file", "say in a few words why no listed file fits this program.")
    kinds = entry.get("kinds")
    if "file_names" in entry:
        regex("file_names", entry["file_names"], tip='Try ".*[.]gguf".')
    if entry.get("by_file") == []:
        fault("by_file", "give at least one file rule.")
    for n, other in enumerate(choices(entry.get("by_file", []))):
        path = f"by_file.{n}" if isinstance(entry["by_file"], list) else "by_file"
        if not isinstance(other, dict) or not {"program", "file_names"} <= other.keys():
            fault(path, "give file_names and program.")
        else:
            program(path, other, ["file_names", "program", "run", "reads", "replies"])
            regex(path + ".file_names", other["file_names"])
            if string(other["program"]) and not re.fullmatch(r"[\w-][\w.-]*", other["program"]):
                fault(path + ".program", "give a file name beside the program.")
    if not isinstance(kinds, list) or not kinds or not all(map(string, kinds)):
        fault("kinds", 'expected a nonempty list like ["gguf"].')
    apart = entry.get("counted_apart", [])
    if not isinstance(apart, list) or not all(map(string, apart)):
        fault("counted_apart", 'expected the names of programs that count their releases by themselves, like ["mlx-lm", "mlx-swift"].')
    if entry.get("runner") == "matrix":
        return faults
    if "runner" in entry:
        fault("runner", 'use "matrix" or remove runner.')
    fields(entry)
    for platform, spec in items(entry, "programs"):
        platform_of(platform, spec)
    return faults


def load(*folders):
    if not folders:
        mine = Path(os.environ.get("BENCH_MINE", HERE.parent / "mine" / "lists"))
        folders = HERE / "lists" / "runtimes", mine / "runtimes"
    result, origins = Engines(), {}
    for folder in map(Path, folders):
        paths = [folder] if folder.is_file() else sorted(folder.glob("*.json"))
        for path in paths:
            try:
                source = path.read_text(encoding="utf-8")
                entry = json.loads(source)
            except (OSError, ValueError) as exc:
                result.faults.append(f"{path}:{getattr(exc, 'lineno', 1)}: {exc}. Use one UTF-8 JSON object.")
                continue
            faults = faults_of(entry, path, source)
            if faults:
                result.faults.extend(faults)
                continue
            key = entry["id"]
            if key in origins:
                result.notes.append(f"{path}:1: {key} replaces {origins[key]}.")
            result.entries[key] = entry
            origins[key] = path
    return result


def json_fields(rules):
    """The outermost field of every rule that reads a JSON object."""
    if isinstance(rules, dict) and "json" in rules:
        return {rules["json"].split(".")[0]}
    some = rules.values() if isinstance(rules, dict) else rules if isinstance(rules, list) else ()
    return set().union(*map(json_fields, some))


def last_object(text, wanted):
    """The last JSON object in it that has one of these fields. Some programs put a log prefix before an object, others pretty-print it."""
    decoder, found = json.JSONDecoder(), ({}, 0, 0)
    start = text.find("{")
    while start >= 0:
        try:
            one, end = decoder.raw_decode(text, start)
            if not wanted.isdisjoint(one): found = one, start, end
        except ValueError:
            end = start + 1
        start = text.find("{", end)
    return found


def json_field(value, path, missing=None):
    for part in path.split("."):
        if isinstance(value, list) and part.isdigit():
            value = value[int(part)] if int(part) < len(value) else missing
        else:
            value = value.get(part, missing) if isinstance(value, dict) else missing
    return value


def told(find, question, chat=None):
    """In the rule of a reply {prompt} stands for the question, whose lines some programs break anew when they print it again,
    and {chat} for the whole text of its chat form, letter by letter."""
    def echo(match):
        if match[1] == "chat":
            return re.escape(chat) if chat is not None else match[0]
        return r"\s*" + r"\s+".join(map(re.escape, question.split()))
    return re.sub(r"\{(prompt|chat)\}", echo, find)


def captured_replies(entry):
    return entry.get("id") == "litert-lm" and entry["programs"].keys() == {"android-arm64"} and "reply" in entry["reads"]


def gemma4(entry):
    if entry.get("id") != "executorch": return False
    spec = next(iter(entry.get("programs", {}).values()), {})
    return spec.get("program") in ("gemma4_e2e_runner", "et_gemma4_passes")


def gemma4_report(err, end=None):
    """One report per reply. The counts in the closing line must agree with it."""
    fields = re.findall(rb"(?m)^ *(=== Gemma 4 Performance Report ===|Prefill:|Generation:|TTFT:|Total:|ET_PASS_END )", err)
    expected = [b"=== Gemma 4 Performance Report ===", b"Prefill:", b"Generation:", b"TTFT:", b"Total:"]
    if end is not None: expected.append(b"ET_PASS_END ")
    if fields != expected: return False
    phases = re.findall(rb"(?m)^ +(?:Prefill|Generation): +(\d+(?:\.\d+)?) (ms|s) \(([1-9]\d*) tokens,", err)
    if len(phases) != 2: return False
    if end is None: return True
    stats = re.search(rb" prompt_tokens=(\d+) generated_tokens=(\d+) prefill_ms=(\d+(?:\.\d+)?) generation_ms=(\d+(?:\.\d+)?)$", end)
    if not stats: return False
    for i, (rounded, unit, tokens) in enumerate(phases, 1):
        # The report rounds to tenths of a millisecond or hundredths of a second.
        scale, half = (1, .05) if unit == b"ms" else (1000, 5)
        if tokens != stats[i] or abs(float(rounded) * scale - float(stats[i+2])) > half + .001: return False
    return True


def gemma4_parts(found):
    """The pass program puts the same closing lines on both streams. Only stderr holds the report."""
    parts = []
    for n, (at, out, err) in enumerate(found, 1):
        if not err.startswith(f"ET_PASS pass={n} passes={len(found)} ".encode()): return None
        reply, mark, tail = out.partition(b"\nET_PASS_END ")
        if not mark or not tail.startswith(f"pass={n} ".encode()): return None
        end, _, rest = tail.partition(b"\n")
        if not gemma4_report(err, end): return None
        last = [f"ET_PASSES_END passes={n}".encode()] if n == len(found) else []
        if rest.splitlines() != last: return None
        parts.append((at, reply + b"\n", err))
    return parts


def llama_passes(entry):
    return entry.get("replies", {}).get("program") == "et_llama_passes"


def llama_main(entry):
    return entry.get("id") == "executorch" and [s.get("program") for s in entry.get("programs", {}).values()] == ["llama_main"]


def llama_stats(line):
    """The observer prints one flat object. Never fill gaps from another line."""
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs): raise ValueError
        return obj
    if not line.startswith(b"PyTorchObserver "): return
    try:
        stats = json.loads(line.split(b" ", 1)[1], object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return
    if not isinstance(stats, dict): return
    for key in ("prefill_token_per_sec", "decode_token_per_sec"):
        # A start of a single token writes nothing after the first one. The program leaves this speed out or, when its clock moved on, says 0.
        if key == "decode_token_per_sec" and stats.get("generated_tokens") == 0 == stats.get(key, 0): continue
        speed = stats.get(key)
        if type(speed) not in (int, float) or not 0 < speed <= sys.float_info.max: return
    for key in ("prompt_tokens", "generated_tokens", "inference_start_ms", "first_token_ms", "inference_end_ms"):
        if type(stats.get(key)) is not int or not 0 <= stats[key] < 2**63: return
    if stats["prompt_tokens"] and stats["inference_start_ms"] < stats["first_token_ms"] <= stats["inference_end_ms"]:
        return stats


ET_LOG = re.compile(rb"[DIWEF] \d\d:\d\d:\d\d\.\d+ executorch:")


def llama_parts(out, err, split, chat):
    """Read only stdout. A capture can append stderr, but a log inside the reply has no safe boundary."""
    echo = (chat or "").encode()
    if not echo: return None
    if split is None:
        reply, mark, report = out.partition(b"\nPyTorchObserver ")
        if not mark or not reply.startswith(echo) or ET_LOG.search(reply): return None
        if re.search(rb"(?m)^ET_PASS", out) or b"PyTorchObserver " in report or b"PyTorchObserver " in err: return None
        observer = mark[1:] + report.split(b"\n", 1)[0]
        if llama_stats(observer): return [(0, reply.removesuffix(b"\r"), observer)]
        return None
    last = re.search(rb"(?m)^ET_PASSES_END passes=(\d+)\r?$", out)
    if not last: return None
    tail = out[last.end():].removeprefix(b"\n")
    if tail and err: return None
    err = err or tail
    marks = re.compile(rb"(?m)^ET_PASS[^\r\n]*")
    if err and marks.findall(out[:last.end()]) != marks.findall(err): return None
    if b"PyTorchObserver " in err or ET_LOG.search(out[:last.start()]): return None
    blocks = list(split(out[:last.start()]))
    if not blocks or blocks[0][1] or last[1] != str(len(blocks)).encode(): return None
    parts = []
    for n, (key, _, at, end) in enumerate(blocks, 1):
        if not key.startswith(f"ET_PASS pass={n} passes={len(blocks)} ".encode()) or not out.startswith(echo, at): return None
        stop = re.search(rb"(?m)^(?:PyTorchObserver |ET_PASS)", out[at:end])
        if not stop: return None
        report = out[at+stop.start():end].splitlines()
        if len(report) != 2: return None
        if report[0].startswith(b"ET_PASS_END "): report.reverse()
        observer, closing = report
        stats = llama_stats(observer)
        if not stats: return None
        # The runner copies these three clocks from this pass into its closing line.
        start, first, ended = (stats[k] / 1000 for k in ("inference_start_ms", "first_token_ms", "inference_end_ms"))
        expected = f"ET_PASS_END pass={n} started_at={start:.3f} first_token_at={first:.3f} ended_at={ended:.3f}"
        if closing != expected.encode(): return None
        parts.append((at, out[at:at+stop.start()].removesuffix(b"\n").removesuffix(b"\r"), observer))
    return parts


def parts(entry, out, err, question="", chat=None):
    """Each reply's byte offset in stdout for the clock, its output and its matching messages. None if the markers disagree."""
    if gemma4(entry):
        marks = re.compile(rb"^ET_PASS.*", re.M)
        if ET_LOG.search(out): return None
        if "replies" not in entry:
            if marks.search(out) or marks.search(err) or not gemma4_report(err): return None
        elif marks.findall(err) != marks.findall(out): return None
    if "replies" not in entry:
        if llama_main(entry) and chat: return llama_parts(out, err, None, chat)
        return [(0, out, err)]
    # Asked for one reply, et_llama_passes marks nothing and prints what llama_main does.
    if llama_passes(entry) and not re.search(rb"(?m)^ET_PASS", out + b"\n" + err): return llama_parts(out, err, None, chat)
    marker = re.compile(entry["replies"]["each"], re.M)

    if entry.get("benchmark_info"):
        # A median ends its own stream. Only the timestamps can order two streams.
        streams = [re.split(r"(?m)^(?:[IWEF]\d{4} .*?\] )?Aggregated BenchmarkInfo\b", s.decode("utf-8", "replace"))[0]
                   for s in (out, err)]
        streams = [(s, list(marker.finditer(s))) for s in streams]
        # A continuation before the first header belongs to the unfinished turn on the other stream.
        fixed = 0
        for (data, marks), (other, more) in (streams, streams[::-1]):
            tail = other[:more[0].start()] if more else other
            if not marks or not re.search(r"(?m)^\s*(Prefill|Decode) (Turn |Speed:)", tail): continue
            ends = [m.start() for m in marks[1:]] + [len(data)]
            gaps = [end for m, end in zip(marks, ends) if "Decode Speed:" not in data[m.end():end]]
            if len(gaps) != 1: return []
            fixed = ends.index(gaps[0]) + 1
            joined = data[:gaps[0]] + "\n" + tail + "\n" + data[gaps[0]:]
            streams = [(joined, list(marker.finditer(joined))), (other, more)]
            break
        streams = [(s, marks) for s, marks in streams if marks]
        # Through the split turn the order is known, even without a timestamp.
        both = len(streams) > 1 and len(streams[0][1]) > fixed
        pieces = []
        times = set()
        for data, marks in streams:
            for i, mark in enumerate(marks):
                if both and len(pieces) >= fixed:
                    stamp = re.match(r"[IWEF](\d{4} \d\d:\d\d:)(\d+\.\d+) ", mark[0])
                    if not stamp: return []
                    at = stamp[1], Decimal(stamp[2])
                    if at in times: return []
                    times.add(at)
                else:
                    at = i
                start = marks[i-1].end() if i else 0
                end = marks[i+1].start() if i+1 < len(marks) else len(data)
                block = re.split(r"(?m)^.*\] Creating conversation", data[mark.start():end], 1)[0]
                if any(len(re.findall(name + r" Turn \d+:", block)) != 1 for name in ("Prefill", "Decode")):
                    return []
                asked = re.findall(r"(?m)^.*\] Creating conversation.*$", data[start:mark.start()])
                pieces.append((at, "\n".join(asked[-1:] + [block]).encode()))
        prefix, pieces = pieces[:fixed], pieces[fixed:]
        pieces.sort()
        if {stamp[0][:2] for stamp in times} == {"12", "01"}:
            pieces.sort(key=lambda piece: piece[0][0][:2], reverse=True)
        return [(0, b"", block) for _, block in prefix + pieces]

    rule = entry["reads"].get("reply", "stdout")
    if isinstance(rule, str):
        rule = told(rule, question, chat)

    def split(data):
        """(the line of the mark, where it begins, where the reply begins, where it ends)
        A reply can hold a line like the program's own marks, with a made-up report before it. Nobody can tell the two apart. So every such
        line counts as a mark, and run.py counts none of the replies where there is one too many."""
        at, mark = 0, None
        for line in data.splitlines(keepends=True):
            name = line.rstrip(b"\r\n")
            start, at = at, at + len(line)
            if not marker.search(name.decode("utf-8", "replace")):
                continue
            if name.startswith(b"ORTGENAI_PASS "):
                if not mark and b"[OUTPUT BEGIN]" in data[:start]:
                    continue        # a single pass has no header
                if not data.startswith(b"ORTGENAI prompt_tokens=", at):
                    continue
                if mark and data is out:        # this program ends every reply with a mark of its own
                    stdout = data[mark[2]:start].decode("utf-8", "replace")
                    errors = messages.get(mark[0])
                    text = stdout + "\n" + (errors[0].decode("utf-8", "replace") if errors else "")
                    if answer(entry, stdout, text, question, chat)[0] is None:
                        continue
            if mark:
                yield (*mark, start)
            mark = name, start, at
        if mark:
            yield (*mark, at)

    if llama_passes(entry):
        return llama_parts(out, err, split, chat)
    messages = {}
    for key, mark, _, end in split(err):        # with the line of the mark: it can hold a time
        messages.setdefault(key, []).append(err[mark:end])
    if not captured_replies(entry):
        if found := [(at, out[at:end], messages[key].pop(0) if messages.get(key) else b"") for key, _, at, end in split(out)]:
            return gemma4_parts(found) if gemma4(entry) else found
    # Some programs print one reply after the other without a mark, and tell them apart among their messages, with each reply once more.
    # Then only the first one has a place in the output that is known.
    held = [err[mark:end] for _, mark, _, end in split(err) if isinstance(rule, str) and rule != "stdout"
            and re.search(rule, err[mark:end].decode("utf-8", "replace"), re.MULTILINE | re.DOTALL)]
    if captured_replies(entry):
        # A quoted conversation can split a capture in two, leaving just the impostor with a closing report.
        if err.count(b"] Captured model output: ") > len(held) or len(re.findall(rb"(?m)^[IWEF]\d{4} .*\] BenchmarkInfo:", err)) > len(held):
            return None
    return [(len(out), b"", part) if k else (0, out, part) for k, part in enumerate(held)]


def at_first_token(prompt, reply, read_tps, write_tps, clock):
    """What the list `measures` means by the question's speed, the first token and the reply's speed: up to the first token, and behind it.
    For an engine that reads the end of the question in the first step of its reply and parts its two clocks before that step.
    clock: seconds from the question to the first token and to the end of the reply, None where the engine does not say them. A number that
    the clocks do not settle is an estimate with a middling step, between the two ends that are sure (None: nobody knows)."""
    read, write = prompt / read_tps, reply / write_tps
    middling, most, sure = write / reply, None, 0
    if clock and not read < clock[0] <= clock[1]:
        clock = None        # no first token comes before the question was read or behind the end
    if clock:
        first, ended = clock
        most = max(first - read, 0)     # the step, and what the engine does between its two clocks
        sure = min(max(first - (ended - write), 0), most)       # so much of it lies in the reply's clock, which began no later than this
    step = sure if sure >= middling / 2 else None
    if step is None and most is not None:
        most = max(most, middling)

    def number(value, least, greatest):
        """A value for each length of the step: the settled one, or the middling one between two ends."""
        if step is not None:
            return value(step)
        ends = [None if length is None else value(length) for length in (least, greatest)]
        return {"v": value(middling), "low": ends[0], "high": ends[1]}

    found = {"prefill_tps": number(lambda length: prompt / (read + length), most, sure),
             "ttft_ms": first * 1000 if clock else {"v": (read + middling) * 1000, "low": read * 1000, "high": None}}
    if reply > 1:
        found["decode_tps"] = number(lambda length: (reply - 1) / (write - length) if length < write else None, sure, most)
    return found


def split_adds_up(split, prompt):
    """A split names the chunks in which a prompt was read, like 512+511+1."""
    return isinstance(split, str) and bool(re.fullmatch(r"[1-9][0-9]{0,8}(\+[1-9][0-9]{0,8})*", split)) and sum(map(int, split.split("+"))) == prompt


def all_from_saved(log):
    """LiteRT-LM looks for a saved file for each part of a model that goes to the GPU, and says of each whether the part came from it."""
    parts = max(map(log.count, ("external tensors are used for delegate inputs and outputs", "-based API from serialized data")))
    return 0 < parts == log.count("Initialized InferenceContext from serialized data")


def native_error(p, prompt, tokens, console=False):
    end = (p.get("outside") or {}).get("end_ms")
    if p.get("prompt_tokens") != prompt or p.get("reply_tokens") != tokens:
        return "The benchmark did not process the requested token counts."
    if "prompt_split" in p and not split_adds_up(p["prompt_split"], prompt):
        return "The chunks of the prompt do not add up to its length."
    if not console and (type(end) not in (int, float) or not 0 < end < math.inf):
        return "The benchmark did not give the call time."
    if not all((p["values"].get(k) or {}).get("v") for k in ("ttft_ms", "prefill_tps", "decode_tps")):
        return "The benchmark did not give both speeds and the first token time."


def outside_clock(value):
    if not isinstance(value, dict):
        return None
    first, last, end = (value.get(k) for k in ("first_text_ms", "last_text_ms", "end_ms"))
    texts = value.get("texts")
    if type(texts) is int and texts > 0 and all(type(t) in (int, float) for t in (first, last, end)) and 0 <= first <= last <= end < math.inf and (texts > 1 or first == last):
        return dict(first_text_ms=first, last_text_ms=last, texts=texts, end_ms=end)


def answer(entry, stdout, text, question, chat):
    """Reply, selected JSON object if any, and the span and replacement for the log without model text."""
    rule = entry["reads"].get("reply")
    if rule == "stdout":
        if gemma4(entry):
            stdout = stdout.removesuffix("\n")     # std::endl after the last token
        return stdout, None, (0, len(stdout), "")
    if isinstance(rule, dict) and "json" in rule:
        result, start, end = last_object(text, json_fields(entry["reads"]))
        value = json_field(result, rule["json"])
        # A prompt or model name can quote the same words. Keep keys and numbers for the other rules.
        clean = re.sub(r'"(?:\\.|[^"\\])*"(\s*:)?', lambda m: m[0] if m[1] else '""', text[start:end])
        return value, result, (start, end, clean)
    if rule:
        find = told(rule if isinstance(rule, str) else rule["find"], question, chat)
        match = None
        start = len(stdout) + 1 if captured_replies(entry) else 0
        for match in re.compile(find, re.MULTILINE | re.DOTALL).finditer(text, start):
            pass
        if match and match[1] is not None:
            if match.end(1) > len(stdout) and find.startswith(r"\A"):
                # The closing report was on stderr. Its marker is not part of the streamed answer.
                start = min(match.start(1), len(stdout))
                value = stdout[start:].removesuffix("\n").removesuffix("\r")
                return value, None, (start, start + len(value), "")
            return match[1], None, (*match.span(1), "")
    return None, None, (0, 0, "")


def reads(entry, out, err, question="", chat=None, log=b""):
    """What the entry finds in the output and the messages of one reply: measures, pass fields (counts and outside), the reply and notes.
    A measure is a number, or an estimate as {"v", "low", "high"}. log: the messages of the whole launch, for a clock that began before its first reply."""
    stdout = out.decode("utf-8", "replace")
    text = stdout + "\n" + err.decode("utf-8", "replace")
    measures, fields = {}, {}
    notes = [] if "reply" in entry["reads"] else ["the program does not show its reply"]
    value, result, (begin, end, keep) = answer(entry, stdout, text, question, chat)
    reply = "" if value is None else str(value)
    if llama_passes(entry) or llama_main(entry) and chat:
        reports = re.findall(rb"(?m)^PyTorchObserver [^\r\n]*", out + b"\n" + err)
        if len(reports) == 1 and (stats := llama_stats(reports[0])):
            measures = dict(prefill_tps=float(stats["prefill_token_per_sec"]), ttft_ms=float(stats["first_token_ms"] - stats["inference_start_ms"]))
            if stats.get("decode_token_per_sec"): measures["decode_tps"] = float(stats["decode_token_per_sec"])
            fields = dict(prompt_tokens=stats["prompt_tokens"], reply_tokens=stats["generated_tokens"] + 1)
        return measures, fields, reply, notes
    if gemma4(entry):
        text = err.decode("utf-8", "replace")
    elif "replies" in entry:
        start = len(stdout) if captured_replies(entry) and err else 0
        text = text[start:begin] + keep + text[end:]

    def found(rule, key, missing=None):
        """The last match and the rule that found it. Of several rules the first that finds something."""
        nonlocal result
        if isinstance(rule, list):
            return next((some for some in (found(one, key) for one in rule) if some[0] is not None), (None, {}))
        spec, value = rule if isinstance(rule, dict) else {"find": rule}, None
        if "json" in spec:
            # All JSON lookups use the last object with any requested field. Never merge objects.
            if result is None:
                result = last_object(text, json_fields(entry["reads"]))[0]
            value = json_field(result, spec["json"], missing)
        else:
            within = log.decode("utf-8", "replace") if key == "began" else text
            for match in re.finditer(spec["find"], within, re.MULTILINE):
                value = match[1]
        return value, spec

    def number(rule, key, zero=False):
        if isinstance(rule, dict) and "sum" in rule:
            parts = [number(one, key, zero=True) for one in rule["sum"]]
            total = sum(parts) if None not in parts else 0
            return total if 0 < total < math.inf else None
        value, spec = found(rule, key)
        if value is None:
            return None
        try:
            result = float(str(value).replace(",", "")) * spec.get("times", 1) + spec.get("plus", 0)
            if not math.isfinite(result) or result < 0 or result == 0 and not zero:
                raise ValueError
            return result
        except (ValueError, OverflowError):
            notes.append(f"{key}: ignored {value!r}. Expected a finite number above zero, like 1.5.")

    durations = {}
    for key, rule in entry["reads"].items():
        if key == "reply":
            continue
        elif key == "outside":
            value, _ = found(rule, key, missing=...)
            if value is ...:
                continue
            native = entry.get("native")
            if (native and (isinstance(native, list) or "reply" not in entry["reads"]) and
                    isinstance(value, dict) and value.keys() == {"end_ms"} and
                    type(value["end_ms"]) in (int, float) and 0 < value["end_ms"] < math.inf):
                fields[key] = value
            elif ("ios-arm64" in entry.get("programs", {}) and "reply" in entry["reads"] and
                  isinstance(value, dict) and value.keys() == {"first_text_ms"} and
                  type(value["first_text_ms"]) in (int, float) and 0 < value["first_text_ms"] < math.inf):
                fields[key] = value
            elif clock := outside_clock(value):
                fields[key] = clock
            else:
                notes.append("outside: ignored an invalid clock. Expected a positive count of texts and finite times in order from zero.")
        elif key == "prompt_split":
            value, _ = found(rule, key)
            if value is not None: fields[key] = value      # native_error checks it
        elif key in ("prefill_tps", "decode_tps") and isinstance(rule, dict) and "per_ms" in rule:
            durations[key] = number(rule["per_ms"], key.replace("_tps", "_ms"))
        elif key != "first_token" and (value := number(rule, key)) is not None:
            target = fields if key.endswith("_tokens") else measures
            target[key] = int(value) if target is fields and value.is_integer() else value
    for key, ms in durations.items():
        count = fields.get("prompt_tokens" if key == "prefill_tps" else "reply_tokens")
        if ms and count:
            measures[key] = count * 1000 / ms
    if rule := entry["reads"].get("first_token"):
        # The engine's own two speeds do not part at the first token, so they never stand for themselves.
        own = [fields.get("prompt_tokens"), fields.get("reply_tokens"), measures.pop("prefill_tps", None), measures.pop("decode_tps", None)]
        times = {key: number(one, key) for key, one in rule.items() if key != "again"}
        if all(own):
            asked = times.get("asked", 0)
            clock = None
            if None not in times.values():
                again = sum(int(count) / float(speed) for count, speed in re.findall(rule["again"], text, re.MULTILINE) if float(speed)) if "again" in rule else 0
                clock = times.get("began", 0) + times["first"] - asked, times["ended"] - asked - again
            measures.update(at_first_token(*own, clock))
        elif any(own):
            notes.append("The program does not say enough to tell the speeds up to the first token and behind it.")
    return measures, fields, reply, notes


def where(entry, out, err, question="", chat=None):
    """(begin, end) of the reply's bytes in standard output, from its first letter to its last. Else why there are none."""
    rule = entry["reads"].get("reply")
    if rule is None:
        return "the program does not show its reply"
    # Bytes that are no text keep their number, so a place in the text leads back to the bytes.
    stdout = out.decode("utf-8", "surrogateescape")
    if isinstance(rule, dict) and "json" in rule:
        return "the reply stands in an object that is printed when all is over"
    value, _, (begin, end, _) = answer(entry, stdout, stdout + "\n" + err.decode("utf-8", "replace"), question, chat)
    if value is None:
        return "the program does not show its reply here"
    if begin > len(stdout):     # among the messages, which have no times. The output may hold the same words
        words = value.strip()
        begin = stdout.find(words) if words else -1
        if begin < 0:
            return "the reply is not in the output but among the messages, which have no times"
        end = begin + len(words)
    text = stdout[begin:end]
    if not text.strip():
        return "the reply is empty"
    begin += len(text) - len(text.lstrip())
    size = lambda part: len(part.encode("utf-8", "surrogateescape"))
    return size(stdout[:begin]), size(stdout[:begin] + text.strip())


def messages(entry, out, err, parts, question="", chat=None):
    """Keep the banner, markers and logs between answers in both streams."""
    if "replies" not in entry or "reply" not in entry["reads"]:
        return out, err
    captured = []
    for offset, output, errors in reversed(parts or [(0, out, err)]):
        stdout = output.decode("utf-8", "surrogateescape")
        text = stdout + "\n" + errors.decode("utf-8", "surrogateescape")
        _, result, (begin, end, keep) = answer(entry, stdout, text, question, chat)
        if begin == end: continue
        if begin > len(stdout):
            clean = text[len(stdout)+1:begin] + keep + text[end:]
            err = err.replace(errors, clean.encode("utf-8", "surrogateescape"), 1)
            if result is None:
                captured.append(text[begin:end].encode("utf-8", "surrogateescape"))
        else:
            clean = stdout[:begin] + keep + stdout[end:]
            out = out[:offset] + clean.encode("utf-8", "surrogateescape") + out[offset+len(output):]
    if captured:
        words = b"".join(reversed(captured))
        if captured_replies(entry):
            # LiteRT can join replies or add whitespace. Keep only separate diagnostic lines absent from the captures.
            words = b"".join(words.split())
            out = b"\n".join(line for line in out.splitlines() if re.fullmatch(rb"(?:VERBOSE:|[IWEF]\d{4}.*) Replacing .*\)\.", line)
                             and b"".join(line.split()) not in words)
        elif out == words:
            out = b""
    return out, err


def ran_on(entry, processor, out, err):
    """True or False when the entry has a proof for this processor, else None."""
    spec = entry.get("processors", {}).get(processor)
    if isinstance(spec, dict) and "proof" in spec:
        if captured_replies(entry) and b"] Captured model output: " in err:
            # The preparation calls us with the original streams.
            turns = parts(entry, out, err)
            if turns is None: return False
            out, err = messages(entry, out, err, turns)
        # Both Swift drivers stream arbitrary model text to stdout.
        swift = entry.get("id") in ("mlx-swift", "core-ai")
        log = err if swift else out + b"\n" + err
        return bool(re.search(spec["proof"], log.decode("utf-8", "replace"), re.MULTILINE))
    return None


def chips(entry, processor):
    """The expression that the name of a chip fits when it has this processor, else None: every chip has it."""
    spec = entry.get("processors", {}).get(processor) if isinstance(entry.get("processors"), dict) else None
    return spec.get("chip") if isinstance(spec, dict) else None


def held(entry, platform, processor):
    """Return the reason this processor is disabled on this platform, or None if it is allowed."""
    spec = entry.get("processors", {}).get(processor) if isinstance(entry.get("processors"), dict) else None
    return spec.get("held", {}).get(platform) if isinstance(spec, dict) else None


def card_seen(entry, platform):
    """Whether a launch on the GPU counts here only where Windows showed on which graphics card it ran."""
    spec = entry.get("processors", {}).get("gpu")
    return isinstance(spec, dict) and platform in spec.get("seen", [])


def prepares(entry, processor):
    """Whether the program's first start with a file builds something for this processor that later starts find."""
    spec = entry.get("processors", {}).get(processor)
    return isinstance(spec, dict) and spec.get("prepare", False)


def can_wait(entry, spec, machine, q, seconds):
    """The local reply programs take --rest. Other programs must declare their own option."""
    if spec.get("built_from", {}).get("folder") == "iphone": return False      # its app never waits between replies
    if "rest" in entry.get("settings", {}):
        usual = defaults(entry, machine, q["processor"], q["settings"].get("build"), q["model"], q["release"])
        return usual.get("rest", 0) is not None and bool(words_for(entry, "rest", seconds))
    return (spec.get("built_from", {}).get("folder") in ("mlx_swift", "coreai")
            or any(word in entry["run"] for word in ("{programs}/litert_lm_replies.py", "{programs}/mlx_replies.py",
                                                     "{programs}/ortgenai_replies.py", "{programs}/llama_server_replies.py")))


@dataclass(frozen=True)
class LaunchTiming:
    keep: bool
    requested: float
    extra: float
    rest: float
    pauses: float


def launch_timing(doc, q, entry=None):
    """The runner and the night planner need the same waits and the same decision to fill a folder."""
    replies = q.get("replies", 1)
    rest = q["settings"].get("rest") or 0
    keep = doc.get("keep_litert", False)
    delay = doc.get("reply_wait", 0) if replies > 1 else 0
    extra = 0
    gaps = replies - 1
    if delay or keep or rest and doc.get("platform") == "android-arm64":
        lines, host = doc["lines"], doc["platform"]
        task = lines["tasks"][q["task"]]
        if entry is None:
            base = for_row(lines, host, q)
            entry = for_task(base, task)
        keep = keep and "{programs}/litert_lm_replies.py" in entry["run"]
        if task.get("family") == "native":
            delay = 0
            if host == "android-arm64" and entry.get("llama_bench"):
                gaps = max(2, replies)     # --delay precedes every decode, including the first
        if delay and can_wait(entry, entry["programs"][host], lines["machine"], q, rest + delay):
            extra = delay
    return LaunchTiming(keep, delay, extra, rest, gaps * (float(rest) + extra))


def start_asked(doc, q):
    """What a saved plan asks of a launch besides its command: the pause between replies, the kept files and the start before it."""
    timing = launch_timing(doc, q)
    return timing.extra, timing.keep, doc.get("start_before")


def one_token(values):
    """The start that fills the folder has a single reply and no wait between replies."""
    return dict(values, tokens=1, replies=1)


def words_for(entry, key, value):
    """The words that tell the program this value of a setting, [] where it is told by saying nothing. None: it has no words for it."""
    words = entry.get("settings", {}).get(key)
    if isinstance(words, dict):     # words for each value; "on" stands for every other one, "off" for false
        said = str(value).lower() if isinstance(value, bool) else str(value)
        if said in words:
            return words[said]
        # A switch that has no words for "off" says nothing when it is off. Values that have a name each have no "off".
        return words.get("off", [] if "on" in words else None) if said == "false" else words.get("on")
    return [] if words and str(value).lower() == "false" and not any("{value}" in word for word in words) else words


def arguments_for(entry, processor):
    added = entry.get("processors", {"cpu": []})[processor]
    return entry["run"] + (added.get("add", []) if isinstance(added, dict) else added)


def environment(entry, program, processor, settings):
    spec = entry.get("processors", {}).get(processor)
    own = spec.get("environment", {}) if isinstance(spec, dict) else {}
    return {**program.get("environment", {}), **own, **{k: v for k, v in settings.items() if k.isupper()}}


def chat_places(entry, processor, settings, replies):
    """Only the words used for this launch count, including switches and the platform's environment."""
    words = arguments_for(entry, processor)
    words.extend(v for v in environment(entry, next(iter(entry["programs"].values())), processor, settings).values() if v is not None)
    for key, value in settings.items():
        words.extend(words_for(entry, key, value) or [])
    if replies > 1 and "replies" in entry:
        words.extend(entry["replies"]["add"])
    return {name for word in words for name in SLOT.findall(word) if name in ("chat", "chat_file")}


def command(entry, folder, values, settings, processor):
    """values supplies platform, resolved program, prompt inputs and companion paths."""
    places = {"programs": HERE / "programs", **values, "python": sys.executable, "folder": str(folder)}
    origin = f"{entry['id']}.json:1"
    programs = entry["programs"]
    platform = values.get("platform", next(iter(programs)) if len(programs) == 1 else None)
    if platform not in programs:
        raise ValueError(f"{origin}: unsupported platform {platform}. Set platform to {next(iter(programs))}.")
    program = programs[platform]

    def fill(word):
        if callable(places["programs"]) and "{programs}" in word:
            helper = re.fullmatch(r"{programs}/([\w-][\w.-]*)", word)
            if not helper:
                raise ValueError(f"{origin}: give a file in next/programs, like {{programs}}/ask.sh.")
            return places["programs"](HERE / "programs" / helper[1])

        def replace(match):
            key = match[1]
            if places.get(key) is None:
                raise ValueError(f"{origin}: nothing fills {match[0]}. Supply values[{key!r}].")
            value = places[key]
            return str(value).lower() if isinstance(value, bool) else str(value)
        return SLOT.sub(replace, word)

    if "program" not in places:
        path = PureWindowsPath if platform.startswith("windows-") else PurePosixPath
        places["program"] = path(folder) / program["program"]
    processors = entry.get("processors", {"cpu": []})
    if processor not in processors:
        raise ValueError(f"{origin}: unsupported processor {processor}. Try {next(iter(processors))}.")
    argv = [fill(word) for word in arguments_for(entry, processor)]
    env = {key: fill(word) for key, word in environment(entry, program, processor, settings).items() if word is not None}
    supported = {k: words for k, words in entry.get("settings", {}).items() if words}
    for key, value in settings.items():
        if key.isupper() or value in (None, "usual"):
            continue
        if key not in supported:
            advice = "Use " + ", ".join(supported) if supported else "Remove it"
            raise ValueError(f"{origin}: unsupported setting {key}. {advice}.")
        words = words_for(entry, key, value)
        if words is None:
            raise ValueError(f"{origin}: {entry['id']} has no words for {key}={value}. It knows: {', '.join(supported[key])}")
        places["value"] = value
        argv.extend(map(fill, words))
    if "replies" in entry and values.get("replies", 1) > 1:
        places["value"] = values["replies"]
        argv.extend(map(fill, entry["replies"]["add"]))
    return argv, env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check"])
    parser.add_argument("file", nargs="?", type=Path)
    args = parser.parse_args()
    if args.file and not args.file.is_file():
        parser.error(f"{args.file}:1: no such file. Try check without a file.")
    if args.file and args.file.suffix == ".json":
        result = load(args.file)
        notes, faults = result.notes, result.faults
    else:       # the lists as every command reads them, the entries of a jsonl file among them
        import read_lists
        lists = read_lists.read(broken="keep")
        notes, faults = [n for n in lists.notes if "runtimes" in n], [f for f in lists.faults if "runtimes" in f]
        for key, row in lists.get("runtimes", {}).items():
            path, _, line = lists.where("runtimes", key).rpartition(":")
            if args.file and args.file.resolve() != Path(path).resolve():
                continue
            own = path.endswith(".json")
            faults += faults_of(row, path if own else f"{path}:{line}", Path(path).read_text(encoding="utf-8") if own else "")
    for line in notes + faults:
        print(line)
    return int(bool(faults))


if __name__ == "__main__":
    raise SystemExit(main())
