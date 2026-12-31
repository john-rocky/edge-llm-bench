"""Publish a set of next/run.py launches in the schemaVersion 1 format."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile

STATES = {"first": "first pass", "later": "after a full pass", "after start-up": "after a start-up run"}
# the kinds of the list `machines`, and the first words of a system
PLATFORMS = {"android": "android", "iphone": "ios", "ios": "ios", "ipados": "ios", "mac": "mac", "macos": "mac",
             "linux": "linux", "windows": "windows"}
METRICS = {"decode_tps": "decodeTokensPerSecond", "prefill_tps": "promptTokensPerSecond",
           "ttft_ms": "firstTokenLatencyMS"}
MAPPED = set("id machine maker_name kind system runtime processor task start release program_mark file launch exit context".split())


def encode(obj, indent=None):
    text = json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=indent, allow_nan=False)
    for c in "\x85\u2028\u2029":      # The legacy reader would split a line at this character.
        text = text.replace(c, f"\\u{ord(c):04x}")
    return (text + "\n").encode()


def holds_home(text):
    """Whether a record's text names the home folder of this computer."""
    home = re.escape(json.dumps(str(Path.home()), ensure_ascii=False)[1:-1])
    return re.search(home + r"(?![\w.-])", text, re.I if os.name == "nt" else 0)


# An absolute place of at least two parts: not the middle of a longer one and no address; right after a switch of one letter it is one.
START = r"(?:(?<![\w.~…}>/\\-])|(?<=^-\w)|(?<=[\s\"'=,]-\w))"
ABSOLUTE = r"(?:[A-Za-z]:[/\\]+|\\\\+|/)[^\s\"'<>|/\\]+[/\\]"
REST = r"[^\s\"'<>|]*"
PHONE = START + r"/data/local/tmp(?![\w.-])[^\s\"'<>|:;,]*"


def without_places(r):
    """The record as others get it: a place of this computer is only its last name, one in the repository begins there, and those of
    a phone stay as they are. In a reply only the places that the command names are changed: the rest are the model's own words."""
    from places import each_text

    root = re.compile(START + r"[/\\]+".join(map(re.escape, re.split(r"[/\\]+", str(Path(__file__).resolve().parents[1])))) + r"[/\\]+",
                      re.I if os.name == "nt" else 0)
    folders = set()

    def last(place):
        return "…/" + re.split(r"[/\\]+", place.rstrip("/\\"))[-1]

    def word(text):      # a word of the command may be one place with spaces in it
        text = root.sub("", text)
        found = re.fullmatch(rf"(-\w|--?[\w-]+=)?((?:{ABSOLUTE}|(?:[A-Za-z]:[/\\]+|\\\\+)[^/\\]+[/\\]).*)", text)
        if not found or re.match(PHONE, found[2]):
            return text
        folders.add(re.split(r"[/\\]+[^/\\]*$", found[2].rstrip("/\\"))[0])
        return (found[1] or "") + last(found[2])

    def shorten(either):
        pattern = re.compile(f"({PHONE})|{either}")
        return lambda text: pattern.sub(lambda m: m[0] if m[1] else last(m[0]), root.sub("", text))

    r = dict(r, command=each_text(r["command"], word)) if r.get("command") else r
    known = [START + re.escape(f) + r"[/\\]" + REST for f in sorted(folders, key=len, reverse=True)]
    told, everywhere = shorten("|".join(known or ["(?!)"])), shorten("|".join([*known, START + ABSOLUTE + REST]))

    def clean(value):
        if isinstance(value, dict):
            return {k: each_text(v, told) if k == "reply" else clean(v) for k, v in value.items()}
        return [clean(v) for v in value] if isinstance(value, list) else each_text(value, everywhere)

    return clean(r)


def name_of(names, runtime, platform, processor, r):
    """Return the legacy runtime name from the most specific rule that matches the program and settings."""
    said = {"program": r.get("program"), **(r.get("settings") or {})}
    fit = [e for e in names if (e["runtime"], e["platform"], e["processor"]) == (runtime, platform, processor)
           and all(said.get(k) == v for k, v in e.get("when", {}).items())]
    if fit:
        return max(fit, key=lambda e: len(e.get("when", {})))["name"]
    return f"{runtime}-{processor}" if processor else runtime


def utc(start):
    # Keep the original fraction outside datetime, including digits beyond microseconds.
    fraction = re.search(r"\.\d+", start)
    digits = fraction.group() if fraction else ""
    stamp = datetime.strptime(start.replace(digits, ""), "%Y-%m-%dT%H:%M:%S%z")
    return stamp.astimezone(timezone.utc).replace(tzinfo=None).isoformat() + digits + "Z"


def launch_reason(lists, r):
    from read_lists import column_of

    if r.get("broken"):
        return r["broken"]
    for field in ("start", "runtime", "task", "release", "file"):
        if not r.get(field):
            return "the record does not say its " + field
    column = column_of(lists, r.get("conditions") or {}, r["runtime"], r.get("machine"))
    # a draft model never passes for a usual run, whatever a list calls usual
    drafted = {"draft"} if r.get("draft") or (r.get("conditions") or {}).get("draft") else set()
    extra = sorted(set(column.facts) - {"bits", "reply"} | drafted)
    if extra:
        return "this form has no place for: " + ", ".join(extra)


def device_of(text):
    """Convert the system description from places.system_text into fields that scripts/device_system.py can read.
    Windows needs a systemVersion like Windows 11 10.0.26200.9711. Linux and Android use systemBuild."""
    found = re.fullmatch(r"(\S+)(?: (.*?))??(?: \(([^()]*)\))?", text or "", re.S)
    if not found:
        return {}
    name, version, build = found.groups()
    if name in ("Linux", "Android"):
        return dict(systemName=name, systemVersion=version, systemBuild=build)
    if build:
        version = f"{version or ''} 10.0.{build}" if name == "Windows" else f"{version or ''} ({build})"
    if name == "Windows" and version:
        version = f"Windows {version.strip()}"
    return dict(systemName=name, systemVersion=version and version.strip())


def timed(measure):
    if not measure or measure.get("how") != "timed":
        return False
    v = measure.get("v")
    return (type(v) is int or (type(v) is float and math.isfinite(v))) and v > 0


def fields(**values):
    return {k: v for k, v in values.items() if v not in (None, "")}


def machine_ids(shipped):
    """Map each machine name in the list to the ID used in legacy records."""
    lines = shipped.get("machines", {}).values()
    return {name: line["id"] for line in lines for name in line.get("also", [])} | {line["id"]: line["id"] for line in lines}


def public_machine(ids, r):
    """The name under which a machine goes out: its maker's, or the id of its line in the repository's list. None: the only name is
    one that somebody gave it at home, and that one stays there."""
    maker = r.get("maker_name")
    return ids.get(maker, maker) if maker else ids.get(r.get("machine"))


def row(lists, ids, r, p, ident, speeds, last, under):
    device = device_of(r.get("system"))
    machine = public_machine(ids, r)
    word = r.get("kind") or lists.get("machines", {}).get(r.get("machine"), {}).get("kind") or device.get("systemName")
    platform = PLATFORMS.get(word.lower(), word) if word else None
    runtime, processor = r["runtime"], r.get("processor")
    name = name_of(lists.get("today_names", {}).values(), runtime, platform, processor, r)
    file = r["file"]
    repo, mark = file.get("repository"), file.get("mark") or ""
    model = fields(id=repo or r.get("model"), hfRepoId=repo, file=file.get("name"), bytes=file.get("bytes"),
                   quantization=file.get("bits") or "not told",
                   sha256=mark[7:] if re.fullmatch("sha256:[0-9a-fA-F]{64}", mark) else None)
    role = p.get("role")
    outside = any(m.get("how") == "outside" for m in p["values"].values() if m)
    metrics = fields(promptTokenCount=p.get("prompt_tokens"), generatedTokenCount=p.get("reply_tokens"),
                     coldRun=role == "first" if role else None,
                     harnessStamp="next-run-1" + ("+outside-clock" if outside else ""))
    metrics.update({METRICS[k]: v for k, v in speeds.items()})
    conditions = fields(passState=STATES.get(role), iterationIndex=p["n"], launchID=r.get("launch"),
                        countedPass=last if last > 1 else None,      # Repeat the last pass number so legacy readers can group the passes of a launch.
                        exitCode=r.get("exit"), contextTokens=r.get("context"),
                        next={"launch": {k: v for k, v in r.items() if k != "machine"} | fields(machine=machine), "pass": p})
    sample = p["reply"] if "reply" in p else r.get("reply") if last == 1 else None
    unused = r.keys() - MAPPED
    if not repo:
        unused.discard("model")
    if sample is not None:
        unused.discard("reply")
    under.update(unused)
    under.update("values." + k for k in p["values"].keys() - speeds.keys())
    return fields(schemaVersion=1, id=ident, platform=platform, runtime=name, task=r["task"],
                  timestamp=utc(r["start"]), engineVersion=r["release"], engineArtifact=r.get("program_mark"),
                  modelRevision=file.get("revision"), model=model, metrics=metrics, conditions=conditions,
                  device=fields(modelIdentifier=machine, **device),
                  outputSample=sample[:200] if sample is not None else None, provenance={"harness": "next/run.py"})


def export(folder, out, lists, shipped):
    ids = machine_ids(shipped)
    report = dict(form=1, launches=0, passes=0, written=0, left_out=[], files={})
    files, seen, under, nameless = {}, set(), set(), []
    sources = (f for f in folder.iterdir() if re.fullmatch(r"[0-9]+\.json", f.name))
    for source in sorted(sources, key=lambda f: (int(f.stem), f.name)):
        r = json.loads(source.read_text(encoding="utf-8"), parse_constant=lambda _: None)
        if not isinstance(r, dict) or type(r.get("form")) is not int or r["form"] != 1:
            continue
        if holds_home(json.dumps(r, ensure_ascii=False)):
            raise ValueError("home folder in " + source.name)
        r = without_places(r)
        if report.setdefault("set", r["set"]) != r["set"]:
            raise ValueError("mixed sets")
        passes = r.pop("passes", None) or []
        report["launches"] += 1
        report["passes"] += len(passes)
        reason = launch_reason(lists, r)
        if reason:
            report["left_out"].append({"source": source.name, "pass": None, "why": reason})
        lines = []
        for p in sorted(passes, key=lambda p: p["n"]):
            ident = f"{r['id']}#{p['n']}"
            if ident in seen:
                raise ValueError("duplicate pass id " + ident)
            seen.add(ident)
            if reason:
                continue
            if not p["counts"]:
                report["left_out"].append({"source": source.name, "pass": p["n"], "why": p["why"]})
                continue
            speeds = {k: m["v"] for k, m in (p.get("values") or {}).items() if k in METRICS and timed(m)}
            if "decode_tps" in speeds or "prefill_tps" in speeds:
                lines.append(encode(row(lists, ids, r, p, ident, speeds, max(x["n"] for x in passes), under)))
            else:
                report["left_out"].append({"source": source.name, "pass": p["n"], "why": "no timed speed"})
        if lines:
            name = source.with_suffix(".jsonl").name
            files[name] = b"".join(lines)
            report["files"][name] = sha256(files[name]).hexdigest()
            report["written"] += len(lines)
            if not public_machine(ids, r):
                nameless.append(source.name)

    label = report.get("set")
    if not label or Path(label).name != label or label.startswith("."):
        raise ValueError("no records or invalid set name")
    target = out / label
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    report["under_next"] = sorted(under)
    files["EXPORT.json"] = encode(report, indent=1)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out, prefix=".") as tmp:
        for name, data in files.items():
            (Path(tmp) / name).write_bytes(data)
        os.chmod(tmp, 0o755)      # a temporary folder is closed to everybody else
        Path(tmp).rename(target)
    if nameless:
        print("written without a machine, for the record has no maker's name and next/lists/machines.jsonl does not have the machine: "
              + ", ".join(nameless), file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--lists", action="append", default=[])
    args = parser.parse_args()
    try:
        from read_lists import layers, read
        export(args.set, args.out, read(*layers(*args.lists)), read(layers()[0]))
    except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        parser.error(str(exc))
